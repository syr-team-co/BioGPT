"""Event-driven file awareness. No periodic project/disk reconciliation.

Linux inotify covers native writes. The Windows host bridge submits hints to
the same durable inbox for DrvFS writes that inotify cannot reliably observe.
Hints never authorize writes or prove content/identity; File Service inspects.
"""
import ctypes
import logging
import os
import select as io_select
import struct
import threading
import time
import uuid
from pathlib import Path, PurePosixPath

from sqlalchemy import select, delete
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.file_leases import overlap
from backend.services.mapcore.store import MapCoreConflict
from backend.services.session.mapcore_session_store import SessionStore
from .mapcore_content import observe
from .mapcore_filesystem import CONTROL_NAMES
from .studio_files import studio_path

log = logging.getLogger(__name__)
SCOPE = 'file-watch-inbox'


def validate_hint(path):
    if not isinstance(path, str) or not path or len(path) > 4096:
        raise ValueError('Invalid notification path')
    if path.startswith('/') or '\\' in path or ':' in path or any(
        p.startswith('.') or p in CONTROL_NAMES or p in {'node_modules', '__pycache__'}
        for p in PurePosixPath(path).parts
    ):
        raise ValueError('Invalid notification path')


def enqueue(bound, paths=None, *, origin='host'):
    if paths is not None:
        if not isinstance(paths, list) or len(paths) > 256:
            raise ValueError('Provide at most 256 changed paths')
        for path in paths:
            validate_hint(path)
        paths = [path for path in paths if not studio_path(path)]
        if not paths:
            return
    SessionStore(bound).write_many(SCOPE, {uuid.uuid4().hex: {
        'paths': paths, 'origin': origin, 'after': time.time() + 1.5,
    }})


def drain(bound):
    with bound.store.read_snapshot() as conn:
        rows = list(conn.execute(select(db.session_state).where(
            db.session_state.c.project_id == bound.project_id,
            db.session_state.c.scope == SCOPE).limit(128)).mappings())
    rows = [r for r in rows if r['payload']['after'] <= time.time()]
    if not rows:
        return
    paths = None if any(r['payload']['paths'] is None for r in rows) else sorted({p for r in rows for p in r['payload']['paths']})
    result = observe(bound.files(), paths, baseline=any(r['payload']['origin'] == 'startup' for r in rows))
    # Deferred runtime-owned paths remain queued, not misclassified as external.
    # The inbox is durable; service restart never silently acknowledges work.
    with bound.store.transaction(bound.project_id) as tx:
        for row in rows:
            tx.conn.execute(delete(db.session_state).where(
                db.session_state.c.project_id == bound.project_id,
                db.session_state.c.scope == SCOPE, db.session_state.c.key == row['key']))
        if result['deferred']:
            SessionStore(bound)._write(tx.conn, SCOPE, uuid.uuid4().hex,
                                      {'paths': result['deferred'], 'origin': 'deferred', 'after': time.time() + 10})


class NativeWatch:
    """Recursive Linux directory watch; overflow causes one recovery check."""
    def __init__(self, bound):
        self.bound, self.root = bound, Path(bound.project_path)
        libc = ctypes.CDLL(None, use_errno=True)
        self.add = libc.inotify_add_watch
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), 'Cannot create file watch')
        self.dirs, self.stopped = {}, threading.Event()
        try:
            self._add_tree(self.root)
        except BaseException:
            os.close(self.fd)
            raise
        self.thread = threading.Thread(target=self._run, daemon=True, name='mapcore-file-watch')
        self.thread.start()

    def _add_tree(self, base):
        for root, dirs, _ in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in {'node_modules', '__pycache__'}
                       and not studio_path((Path(root) / d).relative_to(self.root).as_posix())
                       and not (Path(root) / d).is_symlink()]
            # CLOSE_WRITE, MOVED_FROM/TO, CREATE, DELETE, DELETE_SELF, MOVE_SELF
            wd = self.add(self.fd, os.fsencode(root), 0x8 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800)
            if wd < 0:
                raise OSError(ctypes.get_errno(), 'Cannot watch directory')
            self.dirs[wd] = Path(root)

    def _run(self):
        pending, full, last = set(), False, 0.0
        while not self.stopped.is_set():
            try:
                ready, _, _ = io_select.select([self.fd], [], [], 0.5)
                if ready:
                    buf, offset = os.read(self.fd, 1024 * 1024), 0
                    while offset < len(buf):
                        wd, mask, cookie, length = struct.unpack_from('iIII', buf, offset)
                        name = os.fsdecode(buf[offset + 16:offset + 16 + length].split(b'\0', 1)[0])
                        offset += 16 + length
                        if mask & (0x4000 | 0x2000):  # overflow / unmount
                            full = True
                        directory = self.dirs.get(wd)
                        if directory is None or name.startswith('.') or name in CONTROL_NAMES:
                            continue
                        target = directory / name
                        if studio_path(target.relative_to(self.root).as_posix()):
                            continue
                        if mask & 0x40000000 and mask & (0x100 | 0x80):
                            self._add_tree(target)
                        relative = target.relative_to(self.root).as_posix()
                        if relative == '.' or mask & (0x400 | 0x800):
                            full = True
                        else:
                            pending.add(relative)
                        if mask & 0x8000:
                            self.dirs.pop(wd, None)
                    last = time.monotonic()
                if (full or pending) and (time.monotonic() - last > 0.5 or len(pending) >= 200):
                    enqueue(self.bound, None if full or len(pending) > 200 else sorted(pending), origin='native')
                    pending.clear()
                    full = False
            except Exception:
                log.exception('File watch interrupted; next access will revalidate files')
                try:
                    enqueue(self.bound, None, origin='watch_error')
                except Exception:
                    log.exception('Could not persist file-watch recovery request')
                self.stopped.set()  # Manager reinstalls watches after an error.

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=3)
        os.close(self.fd)


class WatchManager:
    def __init__(self):
        self.watches = {}

    def tick(self, store):
        # Querying the durable event inbox / project registry is not scanning files.
        with store.read_snapshot() as conn:
            roots = list(conn.execute(select(db.projects.c.source_path).where(db.projects.c.authority == 'mapcore')).scalars())
        for root in roots:
            try:
                bound = resolve(root)
                if root in self.watches and not self.watches[root].thread.is_alive():
                    self.watches.pop(root).close()
                if root not in self.watches:
                    self.watches[root] = NativeWatch(bound)
                    enqueue(bound, None, origin='startup')
                drain(bound)
            except (OSError, ValueError, MapCoreConflict, BlockingIOError):
                log.exception('File awareness deferred for %s; access-time checks remain active', root)
        for root in set(self.watches) - set(roots):
            self.watches.pop(root).close()

    def close(self):
        for watcher in self.watches.values():
            watcher.close()
