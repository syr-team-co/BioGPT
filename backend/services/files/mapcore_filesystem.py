"""Linux-host verified filesystem primitives for the gated MapCore file runner.

No shell and no overwrite/cross-device fallback. Hashes are streamed outside SQL
transactions. The runner uses a host lock as well as SQL path leases. External
writers are not trusted: unexpected content stops recovery, never overwrites it.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

CONTROL_NAMES = {"task_card.json", "contract.json", "run.json", "events.jsonl"}
MAX_ENTRIES = 10000


class FileLockBusy(BlockingIOError):
    """Only lock acquisition contention, never an error inside the operation."""

    def __init__(self, operation_id):
        super().__init__(errno.EAGAIN, f"File operation is busy: {operation_id}")
        self.operation_id = operation_id


class ProjectFilesystem:
    def __init__(self, root):
        if sys.platform != "linux":
            raise RuntimeError(
                "MapCore file verification and writes require the Linux Runtime host"
            )
        if not root or not Path(root).is_dir():
            raise ValueError("A bound project directory is required")
        self.root = Path(root).resolve()

    def path(self, relative, *, internal=False):
        if not isinstance(relative, str) or not relative or len(relative) > 4096:
            raise ValueError("Invalid file path")
        parts = PurePosixPath(relative).parts
        if (
            relative.startswith("/")
            or "\\" in relative
            or ":" in relative
            or ".." in parts
            or "." in relative.split("/")
        ):
            raise ValueError("File path must be project-relative without traversal")
        if not internal and (parts[0] != "outputs" or len(parts) < 2):
            raise ValueError("File changes only operate on ordinary project outputs")
        if not internal and any(p.startswith(".") or p in CONTROL_NAMES for p in parts):
            raise ValueError("Task control/hidden files are protected")
        value = self.root
        for part in parts:
            value = value / part
            if value.is_symlink():
                raise ValueError("Symbolic links are not supported")
        return value

    def ordinary_path(self, relative):
        """Human file editing can target inputs too, but never control/hidden state."""
        value = self.path(relative, internal=True)
        if any(p.startswith('.') or p in CONTROL_NAMES for p in PurePosixPath(relative).parts):
            raise ValueError('Project control/hidden files are protected')
        return value

    def stage_stream(self, relative, stream):
        """Exclusive, durable upload staging; never write into the destination."""
        self.path(relative, internal=True)
        with self.parent_fd(relative, create=True) as parent:
            fd = os.open(PurePosixPath(relative).name,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=parent)
            with os.fdopen(fd, 'wb') as output:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            os.fsync(parent)
        return self.manifest(relative, internal=True)[0]

    @staticmethod
    def file_identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def regular_digest(self, path, before, *, cached_digest=None):
        """A digest hit skips only streaming, never no-follow, link or identity checks."""
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Select one regular file")
        if before.st_nlink != 1:
            raise ValueError("Hard-linked files require separate inspection")
        expected = self.file_identity(before)
        with self.parent_fd(path.relative_to(self.root).as_posix()) as parent:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            if self.file_identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("File changed during verification")
            if cached_digest is None:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                cached_digest = digest.hexdigest()
        if self.file_identity(path.lstat()) != expected:
            raise ValueError("File changed during verification")
        return cached_digest

    def manifest(self, relative, *, internal=False, controls=False):
        base = self.path(relative, internal=internal)
        rows = []

        def visit(path):
            before = path.lstat()
            if stat.S_ISLNK(before.st_mode) or not (
                stat.S_ISREG(before.st_mode) or stat.S_ISDIR(before.st_mode)
            ):
                raise ValueError("Only regular files and directories may be changed")
            if (
                not controls
                and path != base
                and (path.name.startswith(".") or path.name in CONTROL_NAMES)
            ):
                raise ValueError("Folder contains protected task control/hidden files")
            if len(rows) >= MAX_ENTRIES:
                raise ValueError("Select at most 10000 entries per file change")
            row = {
                "name": path.relative_to(base).as_posix(),
                "directory": stat.S_ISDIR(before.st_mode),
                "inode": before.st_ino,
                "device": before.st_dev,
                "mtime_ns": before.st_mtime_ns,
            }
            if stat.S_ISREG(before.st_mode):
                row.update(bytes=before.st_size, sha256=self.regular_digest(path, before))
            rows.append(row)
            if row["directory"]:
                for child in sorted(path.iterdir()):
                    visit(child)
                after = path.lstat()
                if (after.st_ino, after.st_mtime_ns) != (before.st_ino, before.st_mtime_ns):
                    raise ValueError("Folder changed during verification")

        visit(base)
        return rows

    @contextmanager
    def parent_fd(self, relative, *, create=False):
        """Anchor every parent to a no-follow directory FD; reject symlink swaps."""
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in PurePosixPath(relative).parts[:-1]:
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                        os.fsync(fd)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def runner_lock(self, operation_id):
        if sys.platform != "linux":
            raise RuntimeError("MapCore file writes require the Linux Runtime host")
        import fcntl

        path = f".biolab/mapcore/file-locks/{operation_id}.lock"
        self.path(path, internal=True)
        with self.parent_fd(path, create=True) as parent:
            fd = os.open(
                PurePosixPath(path).name,
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
                dir_fd=parent,
            )
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                if exc.errno not in {errno.EAGAIN, errno.EWOULDBLOCK}:
                    raise
                raise FileLockBusy(operation_id) from exc
            yield
        finally:
            os.close(fd)

    def move_no_replace(self, source, destination):
        """One durable rename, including empty directories; never copy/delete."""
        if sys.platform != "linux":
            raise RuntimeError("MapCore file writes require the Linux Runtime host")
        self.path(source, internal=True)
        self.path(destination, internal=True)
        libc = ctypes.CDLL(None, use_errno=True)
        rename = libc.renameat2  # Fail closed if the host/filesystem lacks support.
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        with self.parent_fd(source) as src, self.parent_fd(destination, create=True) as dst:
            result = rename(
                src,
                os.fsencode(PurePosixPath(source).name),
                dst,
                os.fsencode(PurePosixPath(destination).name),
                1,
            )  # RENAME_NOREPLACE
            if result:
                error = ctypes.get_errno()
                if error not in {errno.EINVAL, errno.ENOSYS, errno.ENOTSUP}:
                    raise OSError(error, os.strerror(error))
                # DrvFS/NTFS does not implement renameat2 flags. Reserve an
                # empty directory exclusively: rename may replace only that
                # empty reservation, never existing files or a populated dir.
                # For regular files, link is an atomic no-clobber primitive.
                source_name, dest_name = PurePosixPath(source).name, PurePosixPath(destination).name
                before = os.stat(source_name, dir_fd=src, follow_symlinks=False)
                if stat.S_ISDIR(before.st_mode):
                    os.mkdir(dest_name, dir_fd=dst)
                    reserved = os.stat(dest_name, dir_fd=dst, follow_symlinks=False)
                    try:
                        current = os.stat(dest_name, dir_fd=dst, follow_symlinks=False)
                        if (current.st_dev, current.st_ino) != (reserved.st_dev, reserved.st_ino):
                            raise ValueError("Destination reservation changed")
                        os.rename(source_name, dest_name, src_dir_fd=src, dst_dir_fd=dst)
                    except Exception:
                        # Remove only our still-empty reservation, never new data.
                        current = os.stat(dest_name, dir_fd=dst, follow_symlinks=False)
                        if (current.st_dev, current.st_ino) == (reserved.st_dev, reserved.st_ino):
                            try:
                                os.rmdir(dest_name, dir_fd=dst)
                            except OSError:
                                pass
                        raise
                elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
                    os.link(
                        source_name,
                        dest_name,
                        src_dir_fd=src,
                        dst_dir_fd=dst,
                        follow_symlinks=False,
                    )
                    current = os.stat(source_name, dir_fd=src, follow_symlinks=False)
                    if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
                        raise ValueError(
                            "Source changed during no-clobber file move; inspect both links"
                        )
                    os.unlink(source_name, dir_fd=src)
                else:
                    raise ValueError("Unsupported source type for no-clobber fallback")
            os.fsync(src)
            os.fsync(dst)
