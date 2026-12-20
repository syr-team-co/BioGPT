"""WSL host only. Expose a confirmed data folder, never an entire Windows drive.

Called by the Windows picker, not by an HTTP endpoint or model. The files
directory is a one-way propagation source; consumers must use rslave. Build
the bind off-tree so there is no writable interval, including during refresh.
"""
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import unicodedata


def _component_path(value):
    """Accept local drive paths only; reject NT device, ADS and alias syntax."""
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z]:\\[^:*?"<>|/\x00-\x1f]+', value):
        raise ValueError('local_drive')
    parts = value[3:].split('\\')
    if any(not p or p.startswith(('.', '$')) or p[-1] in '. ' for p in parts):
        raise ValueError('invalid_directory')
    return Path('/mnt', value[0].lower(), *parts)


def _project_name(source):
    digest = hashlib.sha256(str(source).casefold().encode()).hexdigest()[:16]
    title = unicodedata.normalize('NFC', source.name)
    title = re.sub(r'[^\w .()-]', '_', title).strip(' _.')[:48].rstrip(' .') or 'Data'
    return f'{title} - Win-{digest}'


def _validate(source, workspace):
    parts = [part.casefold() for part in source.parts]
    # /mnt/d/study is a specific folder; /mnt/d itself is not.
    if (len(parts) < 4 or parts[:2] != ['/', 'mnt'] or not re.fullmatch('[a-z]', parts[2]) or
            parts[3] in {'windows', 'windows.old', 'program files', 'program files (x86)',
                         'programdata', 'system volume information', 'recovery', 'perflogs', 'boot'} or
            (parts[3] == 'users' and len(parts) < 6) or 'appdata' in parts[3:]):
        raise ValueError('choose_data_only')
    app = Path(str(workspace).casefold())
    data = Path(str(source).casefold())
    if data.is_relative_to(app) or app.is_relative_to(data):
        raise ValueError('project_overlap')


def _directory(path):
    """Pin every component, without following a replaced parent or final link."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_RDONLY
    fd = os.open('/', flags)
    try:
        for name in path.parts[1:]:
            if name in ('..', '.'):
                raise ValueError('unsafe_path')
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _mount_info(target):
    # os.path.ismount does not recognize binds on the same NTFS volume.
    name = str(target)
    with open('/proc/self/mountinfo', encoding='utf-8') as mounts:
        for row in mounts:
            fields = row.split(' - ', 1)[0].split()
            path = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), fields[4])
            if path == name:
                return fields[5].split(','), fields[6:]
    return None


def prepare(files):
    """Make just this installation's project directory a propagation source."""
    if files.is_symlink() or not files.is_dir() or files.resolve() != files:
        raise ValueError('invalid_workspace')
    current = _mount_info(files)
    if not current:
        subprocess.run(['/usr/bin/mount', '--bind', str(files), str(files)], check=True)
    if not current or not any(tag.startswith('shared:') for tag in current[1]):
        subprocess.run(['/usr/bin/mount', '--make-shared', str(files)], check=True)


def _attach_read_only(source_fd, destination_fd):
    # Linux 5.12+, x86-64 / aarch64. Do not fall back to an rw bind + remount:
    # a shared parent could propagate a writable copy to an existing consumer.
    if platform.machine() not in ('x86_64', 'aarch64'):
        raise ValueError('unsupported_kernel')
    libc = ctypes.CDLL(None, use_errno=True)

    def call(number, *args):
        value = libc.syscall(number, *args)
        if value == -1:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return value

    # open_tree(OPEN_TREE_CLONE | AT_EMPTY_PATH | O_CLOEXEC), nonrecursive.
    tree = call(428, source_fd, b'', 1 | 0x1000 | os.O_CLOEXEC)
    try:
        # mount_setattr: RDONLY | NOSUID | NODEV | NOEXEC | NOSYMFOLLOW.
        attributes = (ctypes.c_uint64 * 4)(0x20000F, 0, 0, 0)
        call(442, tree, b'', 0x1000, ctypes.byref(attributes), ctypes.sizeof(attributes))
        # move_mount(MOVE_MOUNT_F_EMPTY_PATH | MOVE_MOUNT_T_EMPTY_PATH).
        call(429, tree, b'', destination_fd, b'', 0x04 | 0x40)
    finally:
        os.close(tree)


def attach(workspace, source, *, identity='', restoring=False):
    _validate(source, workspace)
    files = workspace / 'files'
    propagation = _mount_info(files)
    if not propagation or not any(s.startswith('shared:') for s in propagation[1]):
        raise ValueError('prepare_required')
    project = files / _project_name(source)
    raw = project / 'raw'
    src = _directory(source)
    try:
        stat = os.fstat(src)
        key = hashlib.sha256(f'{str(source).casefold()}:{stat.st_ino}'.encode()).hexdigest()
        if restoring and (identity != key or not project.is_dir()):
            raise ValueError('source_changed')
        marker = project / '.windows-input'
        if not project.exists():
            project.mkdir()
            marker.write_text(key, encoding='ascii')
            raw.mkdir()
        if (project.is_symlink() or marker.is_symlink() or not marker.is_file()
                or marker.stat().st_size != len(key) or marker.read_text(encoding='ascii') != key):
            raise ValueError('project_conflict')
        dest = _directory(raw)
        try:
            if _mount_info(raw) is None:
                if os.listdir(dest):
                    raise ValueError('project_conflict')
                _attach_read_only(src, dest)
            info = _mount_info(raw)
            if not info or not {'ro', 'nosuid', 'nodev', 'noexec', 'nosymfollow'} <= set(info[0]):
                raise ValueError('not_read_only')
            if not os.path.samestat(stat, raw.stat()):
                raise ValueError('source_changed')
            return {'name': project.name, 'identity': key}
        finally:
            os.close(dest)
    finally:
        os.close(src)


def main():
    workspace = Path(__file__).resolve().parents[1]
    if os.geteuid() or not str(workspace).startswith('/mnt/') or 'microsoft' not in platform.release().lower():
        raise ValueError('wsl_required')
    if sys.argv[1:] == ['prepare']:
        prepare(workspace / 'files')
        return {'ready': True}
    if sys.argv[1:] != ['attach']:
        raise ValueError('bad_operation')
    request = json.loads(base64.b64decode(sys.stdin.buffer.readline(65536).strip(), validate=True).decode('utf8'))
    return attach(workspace, _component_path(request['folder']),
                  identity=request.get('identity', ''), restoring=request.get('restore') is True)


if __name__ == '__main__':
    try:
        print(json.dumps(main(), ensure_ascii=True))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(json.dumps({'error': str(exc) if isinstance(exc, ValueError) else 'mount_failed'}))
        sys.exit(1)
