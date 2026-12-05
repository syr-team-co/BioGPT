"""Default authority for new Research Workspaces; never silently upgrade legacy data.

Called at the public project boundary, before any legacy reader/writer can
initialize metadata. Existing projects require the verified offline cutover.
The directory lock also serializes bootstrap across backend processes.
"""

import threading
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import insert, update

from . import schema as db
from .binding import MapCoreAuthorityError, is_marked, marker_path, resolve
from .cutover import atomic_json
from .events import Actor
from .store import configured_store, now

_LOCK = threading.RLock()


class LegacyMigrationRequired(MapCoreAuthorityError):
    pass


@contextmanager
def _locked(root):
    control = root / '.biolab'
    directory = control / 'mapcore'
    lock = directory / 'bootstrap.lock'
    if any(p.is_symlink() for p in (control, directory, lock)):
        raise MapCoreAuthorityError('Project authority paths cannot be symbolic links')
    directory.mkdir(parents=True, exist_ok=True)
    with _LOCK, lock.open('a+b') as handle:
        # Production backend runs on Linux, including Windows Docker hosts.
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def ensure_project(project_path):
    """Initialize only a virgin workspace. SQL failure is never a legacy opt-in."""
    root = Path(project_path).expanduser()
    if root.is_symlink() or not root.is_dir():
        raise MapCoreAuthorityError('An existing, non-symlink project directory is required')
    root = root.resolve()
    if is_marked(root):
        return resolve(root)
    with _locked(root):
        if is_marked(root):
            return resolve(root)
        # Gateway may have assigned an identity before the workspace was opened.
        # Any other stored metadata belongs to an old project, not a blank one.
        allowed = {'mapcore/bootstrap.lock', 'mapcore/binding.json.tmp',
                   'gateway/project_identity.json', 'gateway/.write.lock'}
        if any(p.is_symlink() or p.relative_to(root / '.biolab').as_posix() not in allowed
               for p in (root / '.biolab').rglob('*') if p.is_file() or p.is_symlink()):
            raise LegacyMigrationRequired(
                'This project requires verified MapCore migration before use. '
                'Existing tasks and results are preserved; legacy execution is disabled.')
        from backend.services.gateway.project_binding_store import ProjectBindingStore

        store = configured_store()  # Check availability before writing authority.
        pid = ProjectBindingStore().ensure_project_id(str(root))
        store.create_project(pid, name=root.name, source_path=str(root))
        with store.transaction(pid) as tx:
            project = store._project(tx.conn, pid)
            info = project['migration'] or {}
            if project['authority'] != 'staged' and info.get('origin') != 'new_workspace':
                raise MapCoreAuthorityError('Existing SQL project requires authority recovery')
            if project['head_seq'] and info.get('origin') != 'new_workspace':
                raise MapCoreAuthorityError('A staged legacy import cannot be initialized as a new project')
            if not info:
                tx.put('project_goal', 'overall', {'direction': '', 'milestones': []},
                       expected_revision=0, actor=Actor('system', 'project-bootstrap'),
                       event_type='entity.imported', idempotency_key='project-bootstrap:goal')
                tx.conn.execute(insert(db.task_counters).values(project_id=pid, next_number=1))
                tx.conn.execute(update(db.projects).where(db.projects.c.project_id == pid).values(
                    authority='mapcore', migration={'origin': 'new_workspace', 'created_at': now()}))
        # If interrupted here, the next request recovers the exact same SQL map.
        atomic_json(marker_path(root), {'schema': 'mapcore.binding.v1', 'authority': 'mapcore', 'project_id': pid})
        return resolve(root)


def install(app):
    from flask import jsonify, request
    from sqlalchemy.exc import SQLAlchemyError
    from .store import MapCoreNotConfigured, MapCoreConflict

    @app.before_request
    def require_project_authority():
        prefix = str(request.endpoint or '').split('.', 1)[0]
        scoped = prefix in {'workspace', 'projects', 'biomanager', 'project_flow',
                            'observer', 'mapcore', 'task_bundles', 'file_tasks', 'project_chat_files',
                            'gateway', 'session', 'runtime', 'specialist'}
        scoped = scoped or (prefix == 'worker' and request.path.startswith((
            '/api/worker/chat', '/api/worker/execution-session', '/api/worker/project-map')))
        if not scoped or request.method == 'OPTIONS':
            return None
        data = request.args if request.method == 'GET' else request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, Mapping):
            return jsonify(code=400, msg='A JSON object is required'), 400
        project = data.get('project_path') or data.get('current_folder') or data.get('folder')
        if not project:
            return None
        from backend.routes.worker_routes import _normalize_execution_session_folder
        try:
            ensure_project(_normalize_execution_session_folder(project))
        except LegacyMigrationRequired as exc:
            return jsonify(code=409, error_code='mapcore_migration_required', msg=str(exc)), 409
        except (MapCoreAuthorityError, MapCoreConflict) as exc:
            return jsonify(code=409, error_code='mapcore_authority_unavailable', msg=str(exc)), 409
        except (MapCoreNotConfigured, SQLAlchemyError, OSError):
            return jsonify(code=503, error_code='mapcore_unavailable',
                           msg='MapCore storage unavailable; no legacy fallback. Retry after restoring the service.'), 503
