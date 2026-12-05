"""Container launcher: project writes only in the server-selected current run.

Not a replacement for Docker isolation. Project file moves/deletions go through
the server's approved file-change service, never an LLM-supplied allow-list.
"""
import base64
from contextlib import ExitStack
import ctypes
import errno
import json
import os
import platform
import subprocess
import sys
import tempfile


"""Path-scoped metadata operations for the project execution sandbox.

Linux seccomp notifications never CONTINUE a pointer-based syscall: the trusted
supervisor pins the requested inode, checks its real location, performs the
operation itself and supplies its result. Thus changing arguments, symlinks or
working directories cannot redirect an approved operation to protected data.
This source is embedded by command_wrapper; no container-side module is needed.
"""
import array
import ctypes
import errno
import fcntl
import os
import select
import socket
import stat
import struct


class _SeccompData(ctypes.Structure):
    _fields_ = [('nr', ctypes.c_int), ('arch', ctypes.c_uint),
                ('ip', ctypes.c_ulonglong), ('args', ctypes.c_ulonglong * 6)]


class _Notification(ctypes.Structure):
    _fields_ = [('id', ctypes.c_ulonglong), ('pid', ctypes.c_uint),
                ('flags', ctypes.c_uint), ('data', _SeccompData)]


class _Response(ctypes.Structure):
    _fields_ = [('id', ctypes.c_ulonglong), ('value', ctypes.c_longlong),
                ('error', ctypes.c_int), ('flags', ctypes.c_uint)]


def _ioctl(code, obj, *, write=True):
    # seccomp NOTIF_RECV and NOTIF_SEND use _IOWR, ID_VALID uses _IOW.
    return ((3 if write else 1) << 30) | (ctypes.sizeof(obj) << 16) | (ord('!') << 8) | code


def _signed_fd(value):
    # seccomp stores arguments in 64-bit slots, but Linux fd/dirfd arguments
    # are signed 32-bit ints. libc may zero-extend AT_FDCWD (-100) to
    # 0x00000000ffffff9c; decoding it as int64 invents fd 4294967196.
    # Apply this conversion only to descriptors, never pointers/timestamps.
    return ctypes.c_int32(value).value


def _read_memory(pid, pointer, size):
    fd = os.open('/proc/' + str(pid) + '/mem', os.O_RDONLY | os.O_CLOEXEC)
    try:
        data = os.pread(fd, size, pointer)
        if len(data) != size:
            raise OSError(errno.EFAULT, 'Incomplete syscall argument')
        return data
    finally:
        os.close(fd)


def _read_path(pid, pointer):
    if not pointer:
        raise OSError(errno.EFAULT, 'Missing syscall path')
    fd = os.open('/proc/' + str(pid) + '/mem', os.O_RDONLY | os.O_CLOEXEC)
    try:
        data = bytearray()
        while len(data) < 4096:
            chunk = os.pread(fd, min(256, 4096 - len(data)), pointer + len(data))
            if not chunk:
                raise OSError(errno.EFAULT, 'Invalid syscall path')
            if b'\0' in chunk:
                return os.fsdecode(bytes(data + chunk.split(b'\0', 1)[0]))
            data.extend(chunk)
        raise OSError(errno.ENAMETOOLONG, 'Syscall path too long')
    finally:
        os.close(fd)


def _target(pid, fd, path=None):
    fd = _signed_fd(fd)
    if path is None:
        return '/proc/' + str(pid) + '/fd/' + str(fd)
    if path.startswith('/'):
        return '/proc/' + str(pid) + '/root' + path
    base = ('cwd' if fd == -100 else 'fd/' + str(fd))
    return '/proc/' + str(pid) + '/' + base + '/' + path


def _perform_metadata(notification, operations, roots):
    kind = operations[notification.data.nr]
    a, pid = notification.data.args, notification.pid
    nofollow = kind == 'lchown'
    if kind in {'fchmod', 'fchown'}:
        target, offset = _target(pid, a[0]), 1
    elif kind in {'chmod', 'chown', 'lchown', 'utime', 'utimes'}:
        target, offset = _target(pid, -100, _read_path(pid, a[0])), 1
    elif kind == 'utimensat' and not a[1]:
        target, offset = _target(pid, a[0]), 2
    else:
        path = _read_path(pid, a[1])
        flags = a[3] if kind in {'utimensat', 'fchmodat2'} else a[4] if kind == 'fchownat' else 0
        # Pin the link inode for no-follow operations. Never CONTINUE a
        # pathname syscall after inspecting it: dpkg/tar need these flags,
        # but the caller may replace its path/arguments while we inspect them.
        if flags & ~(0x100 | 0x1000) or (not path and not flags & 0x1000):
            raise OSError(errno.EPERM, 'Unsupported metadata flags')
        nofollow = bool(flags & 0x100) and bool(path)
        target, offset = _target(pid, a[0], path) if path else _target(pid, a[0]), 2
    # Metadata changes do not require read permission. O_PATH also allows us
    # to pin a symlink itself without opening its target, including dangling
    # symlinks in packages. Keep this fd until the operation has completed.
    fd = os.open(target, os.O_PATH | os.O_CLOEXEC | (os.O_NOFOLLOW if nofollow else 0))
    try:
        location = os.readlink('/proc/self/fd/' + str(fd))
        if location.endswith(' (deleted)'):
            location = location[:-10]
        if not any(location == root or location.startswith(root.rstrip('/') + '/') for root in roots):
            raise OSError(errno.EACCES, 'Protected metadata path')
        mode = os.fstat(fd).st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or nofollow and stat.S_ISLNK(mode)):
            raise OSError(errno.EPERM, 'Metadata target is not a regular file or directory')
        libc = ctypes.CDLL(None, use_errno=True)
        if 'chmod' in kind:
            if stat.S_ISLNK(mode):
                raise OSError(errno.EOPNOTSUPP, 'Symlink mode changes are unsupported')
            # fchmod rejects O_PATH fds. This magic link refers to our pinned
            # regular inode, never a caller-owned mutable pathname.
            os.chmod('/proc/self/fd/' + str(fd), a[offset])
        elif 'chown' in kind:
            result = libc.fchownat(fd, b'', ctypes.c_uint(a[offset]), ctypes.c_uint(a[offset + 1]), 0x1100)
            if result != 0:
                raise OSError(ctypes.get_errno(), 'Pinned ownership change failed')
        else:
            pointer = a[offset]
            if not pointer:
                times = None
            else:
                values = struct.unpack('qq' if kind == 'utime' else 'qqqq',
                                       _read_memory(pid, pointer, 16 if kind == 'utime' else 32))
                previous = os.fstat(fd)
                def nanos(index):
                    if kind == 'utime':
                        return values[index] * 1_000_000_000
                    seconds, fraction = values[index * 2:index * 2 + 2]
                    if kind == 'utimensat':
                        if fraction == 1073741823:
                            import time
                            return time.time_ns()
                        if fraction == 1073741822:
                            return previous.st_atime_ns if index == 0 else previous.st_mtime_ns
                    return seconds * 1_000_000_000 + fraction * (1000 if kind in {'utimes', 'futimesat'} else 1)
                times = ((ctypes.c_long * 2) * 2)(
                    (ctypes.c_long * 2)(*divmod(nanos(0), 1_000_000_000)),
                    (ctypes.c_long * 2)(*divmod(nanos(1), 1_000_000_000)))
            result = libc.utimensat(fd, b'', times, 0x1100)
            if result != 0:
                raise OSError(ctypes.get_errno(), 'Pinned timestamp change failed')
        return 0
    finally:
        os.close(fd)


def _install_filter(libc, machine):
    class Filter(ctypes.Structure):
        _fields_ = [('code', ctypes.c_ushort), ('jt', ctypes.c_ubyte), ('jf', ctypes.c_ubyte), ('k', ctypes.c_uint)]
    class Program(ctypes.Structure):
        _fields_ = [('len', ctypes.c_ushort), ('filter', ctypes.POINTER(Filter))]
    operations = ({90: 'chmod', 91: 'fchmod', 92: 'chown', 93: 'fchown', 94: 'lchown',
                   132: 'utime', 235: 'utimes', 261: 'futimesat', 268: 'fchmodat',
                   260: 'fchownat', 280: 'utimensat', 452: 'fchmodat2'} if machine == 'x86_64' else
                  {52: 'fchmod', 53: 'fchmodat', 54: 'fchownat', 55: 'fchown', 88: 'utimensat', 452: 'fchmodat2'})
    denied = ([188, 189, 190, 197, 198, 199, 165, 166, 155, 101, 310, 311, 161, 272, 308] if machine == 'x86_64' else
              [5, 6, 7, 14, 15, 16, 40, 39, 41, 117, 270, 271, 51, 97, 268])
    arch = 0xC000003E if machine == 'x86_64' else 0xC00000B7
    instructions = [Filter(0x20, 0, 0, 4), Filter(0x15, 1, 0, arch), Filter(0x06, 0, 0, 0x80000000), Filter(0x20, 0, 0, 0)]
    if machine == 'x86_64':
        instructions += [Filter(0x45, 0, 1, 0x40000000), Filter(0x06, 0, 0, 0x00050000 | errno.EPERM)]
    for number in denied:
        instructions += [Filter(0x15, 0, 1, number), Filter(0x06, 0, 0, 0x00050000 | errno.EPERM)]
    for number in operations:
        instructions += [Filter(0x15, 0, 1, number), Filter(0x06, 0, 0, 0x7FC00000)]
    instructions.append(Filter(0x06, 0, 0, 0x7FFF0000))
    filters = (Filter * len(instructions))(*instructions)
    program = Program(len(instructions), filters)
    fd = libc.syscall(317 if machine == 'x86_64' else 277, 1, 8, ctypes.byref(program))
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'Metadata protection requires seccomp notifications; refusing fallback')
    return fd, operations


def run_guarded(command, install_boundary, roots, machine, environment=None):
    """The parent is a narrow metadata broker, never an arbitrary shell runner."""
    parent, child = socket.socketpair()
    pid = os.fork()
    if pid == 0:
        parent.close()
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            install_boundary(libc)
            listener, _ = _install_filter(libc, machine)
            child.sendmsg([b'1'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [listener]))])
            os.close(listener)
            child.close()
            import subprocess
            result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', command],
                                    close_fds=True, env=environment)
            os._exit(result.returncode if result.returncode >= 0 else 128 - result.returncode)
        except Exception as exc:
            print('Project file protection: ' + str(exc), file=__import__('sys').stderr, flush=True)
            os._exit(125)
    child.close()
    listener = None
    try:
        data, ancillary, _, _ = parent.recvmsg(1, socket.CMSG_SPACE(array.array('i').itemsize))
        if data:
            for level, kind, payload in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    listener = array.array('i', payload)[0]
        if listener is None:
            return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        operations = ({90: 'chmod', 91: 'fchmod', 92: 'chown', 93: 'fchown', 94: 'lchown', 132: 'utime', 235: 'utimes',
                       261: 'futimesat', 268: 'fchmodat', 260: 'fchownat', 280: 'utimensat', 452: 'fchmodat2'}
                      if machine == 'x86_64' else {52: 'fchmod', 53: 'fchmodat', 54: 'fchownat', 55: 'fchown', 88: 'utimensat', 452: 'fchmodat2'})
        while True:
            ended, status = os.waitpid(pid, os.WNOHANG)
            if ended:
                return os.waitstatus_to_exitcode(status)
            if not select.select([listener], [], [], 0.1)[0]:
                continue
            note = _Notification()
            try:
                fcntl.ioctl(listener, _ioctl(0, note), note)
            except OSError as exc:
                if exc.errno in {errno.ENOENT, errno.EINTR}:
                    continue
                raise
            response = _Response(note.id, 0, 0, 0)
            try:
                request_id = ctypes.c_ulonglong(note.id)
                fcntl.ioctl(listener, _ioctl(2, request_id, write=False), request_id)
                response.value = _perform_metadata(note, operations, roots)
            except OSError as exc:
                if os.getenv('BIOGPT_SANDBOX_DEBUG') == '1':
                    print('Metadata supervisor: ' + str(exc), file=__import__('sys').stderr, flush=True)
                response.error = -(exc.errno or errno.EPERM)
            except Exception as exc:
                if os.getenv('BIOGPT_SANDBOX_DEBUG') == '1':
                    print('Metadata supervisor: ' + repr(exc), file=__import__('sys').stderr, flush=True)
                response.error = -errno.EPERM
            try:
                fcntl.ioctl(listener, _ioctl(1, response), response)
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    raise
    finally:
        parent.close()
        if listener is not None:
            os.close(listener)
        # A broker failure must not leave a shell running unsupervised. Normal
        # completion already reaped the child; in that case waitpid raises.
        try:
            ended, _ = os.waitpid(pid, os.WNOHANG)
            if not ended:
                import signal
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        except ChildProcessError:
            pass


def _package_environment(pins):
    environment = os.environ.copy()
    if os.geteuid() == 0 and 'APT_CONFIG' not in environment:
        # apt's _apt uid transitions make its /proc memory/fds inaccessible
        # to our unprivileged metadata broker; do not grant SYS_PTRACE or
        # bypass the broker. For this root command only, keep apt under the
        # SAME Landlock+seccomp boundary instead of dropping to _apt. Pty
        # allocation is also unavailable inside the write boundary.
        # Explicit caller config (even an empty value) and apt -o options
        # remain authoritative. No global apt config or container is changed.
        # Do not honor a caller TMPDIR pointing into protected project data:
        # this small config is created by the trusted launcher before the
        # child's write boundary exists.
        if os.path.realpath('/tmp') != '/tmp' or not os.path.isdir('/tmp'):
            raise RuntimeError('Package compatibility requires a real /tmp directory')
        config = pins.enter_context(tempfile.NamedTemporaryFile(
            mode='w', prefix='biogpt-apt-', suffix='.conf', encoding='utf-8', dir='/tmp'))
        config.write('APT::Sandbox::User "root";\nDpkg::Use-Pty "0";\n')
        config.flush()
        environment['APT_CONFIG'] = config.name
    return environment


def run_command(command, writable, pins):
    machine = platform.machine()
    libc = ctypes.CDLL(None, use_errno=True)
    if machine not in {'x86_64', 'aarch64'} or libc.syscall(444, 0, 0, 1) < 3:
        raise RuntimeError('Project write protection requires Landlock ABI 3+; refusing unsandboxed execution')
    allowed = [entry.path for entry in os.scandir('/') if entry.name not in {'workspace', 'proc', 'sys', 'dev'}]
    allowed += [entry.path for entry in os.scandir('/workspace') if entry.name != 'project_data']
    allowed += ['/dev/shm', '/dev/null', '/dev/zero', '/dev/urandom', '/dev/random']
    for path in writable:
        if not path.startswith('/workspace/project_data/outputs/') or any(p in {'.', '..'} for p in path.split('/')):
            raise ValueError('Invalid trusted runtime output path')
        if os.path.realpath(path) != path or not os.path.isdir(path):
            raise ValueError('Runtime output path must exist without symlinks')
        allowed.append(path)
    allowed = [path for path in allowed if not os.path.islink(path) and os.path.exists(path)]
    return run_guarded(command, lambda child_libc: install_boundary(child_libc, allowed, pins),
                       allowed, machine, environment=_package_environment(pins))


def install_boundary(libc, allowed, pins):
    class Ruleset(ctypes.Structure):
        _fields_ = [('handled_access_fs', ctypes.c_uint64)]
    class Rule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]
    writes = (1 << 1) | sum(1 << bit for bit in range(4, 15))
    config = Ruleset(writes)
    fd = libc.syscall(444, ctypes.byref(config), ctypes.sizeof(config), 0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'Cannot create project boundary')
    def allow(path):
        if os.path.islink(path) or not os.path.exists(path):
            return
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
        # Uncached 9p/WSL mounts may resolve a new inode after the path handle
        # closes, so a valid Landlock grant stops matching. Pin each rule's
        # dentry for the whole command, not just while installing the rule.
        pins.callback(os.close, handle)
        rights = writes if os.path.isdir(path) else (1 << 1) | (1 << 14)
        rule = Rule(rights, handle)
        if libc.syscall(445, fd, 1, ctypes.byref(rule), 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot permit runtime path: ' + path)
    try:
        # Do not grant the project parent: Landlock grants are inherited.
        for path in allowed:
            allow(path)
        if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot enforce project write boundary')
    finally:
        os.close(fd)


def main():
    command = base64.b64decode(sys.argv[1]).decode()
    writable = json.loads(base64.b64decode(sys.argv[2]))
    with ExitStack() as pins:
        code = run_command(command, writable, pins)
    raise SystemExit(code)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Project file protection: ' + str(exc), file=sys.stderr)
        sys.exit(125)
