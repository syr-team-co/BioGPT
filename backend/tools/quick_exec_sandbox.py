"""Container-local launcher: kernel-enforced read-only files + no sockets.

Passed to the Specialist's Python interpreter; no installation or image changes.
Fail closed on kernels without Landlock/seccomp, never silently run unsandboxed.
"""
import base64
from contextlib import ExitStack
import ctypes
import errno
import os
import platform
import resource
import shutil
import subprocess
import sys


def run_command(pins):
    language, encoded, cpu_seconds, scratch = sys.argv[1:5]
    libc = ctypes.CDLL(None, use_errno=True)
    machine = platform.machine()
    if machine not in {'x86_64', 'aarch64'}:
        raise RuntimeError('Unsupported sandbox architecture; use project_files for inspection')
    abi = libc.syscall(444, 0, 0, 1)
    if abi < 3:
        raise RuntimeError('Quick Exec requires Landlock ABI 3+; use project_files instead')

    class Ruleset(ctypes.Structure):
        _fields_ = [('handled_access_fs', ctypes.c_uint64)]

    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]

    # All mutations, including truncate/rename/link, denied outside a scratch dir.
    writes = (1 << 1) | sum(1 << bit for bit in range(4, 15))
    ruleset = Ruleset(writes)
    fd = libc.syscall(444, ctypes.byref(ruleset), ctypes.sizeof(ruleset), 0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'Cannot create read-only sandbox')
    if not scratch.startswith('/tmp/specialist_quick_') or os.path.dirname(scratch) != '/tmp' or os.path.islink(scratch):
        raise RuntimeError('Invalid runtime scratch directory')
    scratch_fd = os.open(scratch, os.O_PATH | os.O_CLOEXEC)
    pins.callback(os.close, scratch_fd)
    rule = PathRule(writes, scratch_fd)
    try:
        if libc.syscall(445, fd, 1, ctypes.byref(rule), 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot add scratch permission')
        null_fd = os.open('/dev/null', os.O_PATH | os.O_CLOEXEC)
        pins.callback(os.close, null_fd)
        null_rule = PathRule((1 << 1) | (1 << 14), null_fd)
        if libc.syscall(445, fd, 1, ctypes.byref(null_rule), 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot allow the null output device')
        if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot activate read-only sandbox')
    finally:
        os.close(fd)

    # Enforce actual reads too: project data and interpreter dependencies only.
    # Static source scanning cannot distinguish '/tables/x.csv' as a suffix
    # from an absolute access, nor detect computed paths or symlink escapes.
    reads = (1 << 0) | (1 << 2) | (1 << 3)
    read_ruleset = Ruleset(reads)
    read_fd = libc.syscall(444, ctypes.byref(read_ruleset), ctypes.sizeof(read_ruleset), 0)
    if read_fd < 0:
        raise OSError(ctypes.get_errno(), 'Cannot create project read boundary')

    def allow_read(path, access=reads):
        if not os.path.exists(path):
            return
        path_fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        # As in the execution sandbox, keep 9p/WSL dentries pinned until the
        # interpreter exits. Rules must not disappear when a tool closes fds.
        pins.callback(os.close, path_fd)
        if not os.path.isdir(path):
            access &= ~(1 << 3)
        rule = PathRule(access, path_fd)
        if libc.syscall(445, read_fd, 1, ctypes.byref(rule), 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot allow dependency: ' + path)

    try:
        for path in ['/usr', '/bin', '/sbin', '/lib', '/lib64', '/opt/conda',
                     '/root/R', '/home/rstudio/R', '/etc/R', '/etc/fonts', '/etc/alternatives',
                     '/etc/ld.so.cache', '/etc/localtime', '/etc/timezone',
                     '/dev/null', '/dev/zero', '/dev/urandom', '/dev/random',
                     '/proc/self/status', '/proc/self/statm', '/proc/self/maps',
                     '/proc/meminfo', '/proc/cpuinfo']:
            allow_read(path)
        allow_read(scratch, (1 << 2) | (1 << 3))
        project = '/workspace/project_data'
        if not os.path.isdir(project):
            raise RuntimeError('Bound project mount /workspace/project_data is unavailable')
        allow_read(project, 1 << 3)  # List root; never grant reads of .biolab/Profile secrets.
        for entry in os.scandir(project):
            if not entry.name.startswith('.') and not entry.is_symlink():
                allow_read(entry.path, (1 << 2) | (1 << 3))
        if libc.syscall(446, read_fd, 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot activate project read boundary')
    finally:
        os.close(read_fd)

    class Filter(ctypes.Structure):
        _fields_ = [('code', ctypes.c_ushort), ('jt', ctypes.c_ubyte), ('jf', ctypes.c_ubyte), ('k', ctypes.c_uint32)]

    class Program(ctypes.Structure):
        _fields_ = [('len', ctypes.c_ushort), ('filter', ctypes.POINTER(Filter))]

    arch = 0xC000003E if machine == 'x86_64' else 0xC00000B7
    sockets = [41, 42, 44, 46, 53] if machine == 'x86_64' else [198, 203, 206, 211, 199]
    # Landlock does not mediate chmod/chown/timestamp/xattr mutations. Deny
    # those syscalls too, along with cross-process memory access and mounts.
    mutations = ([90, 91, 92, 93, 94, 132, 235, 261, 268, 260, 280, 188, 189, 190, 197, 198, 199,
                  452, 165, 166, 155, 101, 310, 311] if machine == 'x86_64' else
                 [52, 53, 54, 55, 88, 5, 6, 7, 14, 15, 16, 452, 40, 39, 41, 117, 270, 271])
    instructions = [Filter(0x20, 0, 0, 4), Filter(0x15, 1, 0, arch), Filter(0x06, 0, 0, 0x80000000),
                    Filter(0x20, 0, 0, 0)]
    if machine == 'x86_64':
        # Reject x32 ABI syscall numbers instead of bypassing the deny list.
        instructions += [Filter(0x45, 0, 1, 0x40000000), Filter(0x06, 0, 0, 0x00050000 | errno.EPERM)]
    for number in sockets + mutations:
        instructions += [Filter(0x15, 0, 1, number), Filter(0x06, 0, 0, 0x00050000 | errno.EPERM)]
    instructions += [Filter(0x06, 0, 0, 0x7FFF0000)]
    filters = (Filter * len(instructions))(*instructions)
    program = Program(len(instructions), filters)
    if libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'Cannot activate network restriction')

    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_seconds), int(cpu_seconds)))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024**2, 16 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ.update(TMPDIR=scratch, TMP=scratch, TEMP=scratch, PYTHONDONTWRITEBYTECODE='1',
                      OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
    code = base64.b64decode(encoded).decode('utf-8')
    executable = shutil.which({'python': 'python3', 'r': 'Rscript', 'shell': 'bash'}[language])
    if not executable and language == 'r' and os.path.isfile('/opt/conda/bin/Rscript'):
        executable = '/opt/conda/bin/Rscript'
        os.environ['PATH'] = '/opt/conda/bin:' + os.environ.get('PATH', '')
    if not executable:
        raise RuntimeError('Requested interpreter is unavailable')
    args = {'python': ['-c', code], 'r': ['--vanilla', '-e', code], 'shell': ['--noprofile', '--norc', '-c', code]}[language]
    result = subprocess.run([executable, *args], close_fds=True)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main():
    with ExitStack() as pins:
        code = run_command(pins)
    raise SystemExit(code)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Quick Exec sandbox unavailable or operation denied: ' + str(exc), file=sys.stderr)
        sys.exit(125)
