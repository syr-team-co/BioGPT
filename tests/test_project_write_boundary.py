"""Opt-in kernel tests on native Docker storage AND the host project filesystem.

TEST_PROJECT_BOUNDARY_DOCKER=1 .venv/bin/python -m pytest -q tests/test_project_write_boundary.py
Run on the Docker host (WSL for Windows); fixtures are new temporary directories,
never an existing project, task, Specialist container, or image mutation.
"""
import json
import os
from pathlib import Path
import shlex
import tempfile

import pytest

from backend.services.runtime.project_write_boundary import command_wrapper
from backend.services.biolab.worker.worker_agent_loop_service import _b64_write_command
from backend.services.biolab.worker.specialist_quick_exec_service import _runtime_command


PROJECT = '/workspace/project_data'
CURRENT = PROJECT + '/outputs/current/runs/001'
pytestmark = pytest.mark.skipif(
    os.getenv('TEST_PROJECT_BOUNDARY_DOCKER') != '1',
    reason='Opt-in disposable Docker tests with a disposable host bind mount',
)


@pytest.fixture(params=['native', 'host-bind'])
def runtime(request):
    import docker
    client = docker.from_env()
    base = (Path(__file__).resolve().parents[1] / 'tmp').resolve()
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='project-boundary-test-', dir=base) as name:
        fixture = Path(name).resolve()
        assert fixture.parent == base and fixture.name.startswith('project-boundary-test-')
        volumes = {str(fixture): {'bind':PROJECT, 'mode':'rw'}} if request.param == 'host-bind' else {}
        container = client.containers.run(
            os.getenv('PROJECT_BOUNDARY_TEST_IMAGE', 'biolab-base:latest'), ['sleep','300'],
            detach=True, network_mode='none', entrypoint=[], volumes=volumes, user='0:0',
            nano_cpus=1_000_000_000, mem_limit='2g',
            labels={'syrbiogpt.test':'project-write-boundary'},
        )
        try:
            setup = f'''from pathlib import Path
p=Path({PROJECT!r})
for name in ('outputs/current/runs/001/scripts','outputs/current/runs/000',
             'outputs/other','inputs','.biolab'):
 (p/name).mkdir(parents=True,exist_ok=True)
for name in ('inputs/raw.txt','outputs/other/result.txt','outputs/current/runs/000/result.txt','.biolab/state.json'):
 (p/name).write_text('protected')
(p/'outputs/current/runs/001/escape').symlink_to(p/'inputs', target_is_directory=True)
(p/'facts.csv').write_text('cell,value\\nB,4\\n')
'''
            result = container.exec_run(['python3','-c',setup])
            assert result.exit_code == 0, result.output.decode()
            yield container
        finally:
            container.remove(force=True)  # Only the newly created labelled fixture.


def execute(container, command, roots=None):
    wrapped = command_wrapper(command, [CURRENT] if roots is None else roots)
    return container.exec_run(['bash','-lc',wrapped])


def test_write_and_run_uses_existing_write_boundary_and_keeps_originals(runtime, monkeypatch):
    from types import SimpleNamespace
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    def run(_ctx, command):
        result = execute(runtime, command)
        return result.exit_code, result.output.decode()
    monkeypatch.setattr(agent, '_exec_quiet', run)
    monkeypatch.setattr(agent, '_stream_shell', run)
    ctx = SimpleNamespace(specialist_instance_id='', on_output=lambda _: None)
    script = f'''from pathlib import Path
Path({CURRENT!r}, 'combined.txt').write_text('combined output')
try:
 Path({PROJECT!r}, 'inputs/raw.txt').write_text('must be blocked')
 raise AssertionError('raw input was writable')
except PermissionError:
 print('original protected')
'''
    args = {'path': CURRENT + '/scripts/combined.py', 'language': 'python',
            'executable': 'python3', 'content': script, 'environment_effect': 'none'}
    code, output = agent._tool_write_and_run(ctx, args)
    assert code == 0 and 'original protected' in json.loads(output)['execution']['output']
    assert runtime.exec_run(['cat', CURRENT + '/combined.txt']).output == b'combined output'
    assert runtime.exec_run(['cat', PROJECT + '/inputs/raw.txt']).output == b'protected'
    rejected, _ = agent._tool_write_and_run(ctx, {**args, 'path': PROJECT + '/inputs/raw.txt'})
    assert rejected != 0 and not ctx.last_script_written


def test_environment_metadata_and_shared_memory_do_not_unlock_project(runtime):
    script = f'''import os,tempfile,multiprocessing
from pathlib import Path
lock=multiprocessing.Lock()
with lock: pass
with tempfile.TemporaryDirectory() as d:
 p=Path(d)/'package-cache.txt'; p.write_text('cache')
 os.chmod(p,0o640); os.utime(p,ns=(123000000000,123000000000))
 with p.open('rb') as f:
  os.fchmod(f.fileno(),0o600)
  os.utime(f.fileno(),None)
for p in ['{PROJECT}/inputs/raw.txt','{PROJECT}/outputs/other/result.txt','{CURRENT}/escape/raw.txt']:
 before=os.stat(p)
 for op in [lambda:os.utime(p,None),lambda:os.chmod(p,0o777)]:
  try:op();raise AssertionError('Protected metadata was modified')
  except PermissionError:pass
 with open(p,'rb') as f:
  for op in [lambda:os.fchmod(f.fileno(),0o777),lambda:os.utime(f.fileno(),None)]:
   try:op();raise AssertionError('Protected fd was modified')
   except PermissionError:pass
 after=os.stat(p)
 assert before.st_mode==after.st_mode and before.st_mtime_ns==after.st_mtime_ns
print('environment metadata allowed, project metadata protected')
'''
    wrapped = command_wrapper('python3 -c ' + shlex.quote(script), [CURRENT])
    result = runtime.exec_run(['bash', '-lc', 'BIOGPT_SANDBOX_DEBUG=1 ' + wrapped])
    assert result.exit_code == 0, result.output.decode()


def test_nofollow_package_metadata_keeps_symlink_targets_protected(runtime):
    script = f'''import os,tempfile
from pathlib import Path
with tempfile.TemporaryDirectory() as folder:
 p=Path(folder)
 (p/'regular').write_text('package')
 (p/'link').symlink_to(p/'regular')
 (p/'dangling').symlink_to('not-installed-yet')
 (p/'protected-target').symlink_to('{PROJECT}/inputs/raw.txt')
 before=os.stat('{PROJECT}/inputs/raw.txt')
 # dpkg and tar use lchown / AT_SYMLINK_NOFOLLOW even for regular files.
 for name in ('regular','link','dangling','protected-target'):
  os.lchown(p/name,os.getuid(),os.getgid())
  os.utime(p/name,ns=(123000000000,123000000000),follow_symlinks=False)
 assert os.lstat(p/'link').st_mtime_ns==123000000000
 after=os.stat('{PROJECT}/inputs/raw.txt')
 assert before.st_mode==after.st_mode and before.st_mtime_ns==after.st_mtime_ns
 # Following that same symlink must NOT authorize the protected target.
 try:os.chmod(p/'protected-target',0o777);raise AssertionError('follow escaped')
 except PermissionError:pass
 # Nor does no-follow authorize metadata on a protected path.
 for path in ('{PROJECT}/inputs/raw.txt','{PROJECT}/.biolab/state.json'):
  for op in (lambda:os.lchown(path,os.getuid(),os.getgid()),
             lambda:os.utime(path,None,follow_symlinks=False)):
   try:op();raise AssertionError('protected no-follow metadata allowed')
   except PermissionError:pass
print('nofollow package metadata safe')
'''
    result = execute(runtime, 'python3 -c ' + shlex.quote(script))
    assert result.exit_code == 0, result.output.decode()


def test_real_dpkg_local_package_install_with_symlinks(runtime):
    # A real, offline .deb exercises dpkg's lchown/utimensat metadata path;
    # no registry, network, base-image change or existing project is involved.
    setup = '''from pathlib import Path
p=Path('/tmp/biogpt-boundary-deb')
(p/'DEBIAN').mkdir(parents=True)
(p/'DEBIAN/control').write_text('Package: biogpt-boundary-probe\\nVersion: 0.0.1\\nArchitecture: all\\nMaintainer: Test <test@example.org>\\nDescription: Disposable sandbox package test\\n')
(p/'DEBIAN/postinst').write_text('#!/bin/sh\\nif (printf forbidden > /workspace/project_data/inputs/raw.txt) 2>/dev/null; then exit 42; fi\\nif touch /workspace/project_data/inputs/raw.txt 2>/dev/null; then exit 43; fi\\nexit 0\\n')
(p/'DEBIAN/postinst').chmod(0o755)
lib=p/'usr/local/lib/biogpt-boundary-probe';lib.mkdir(parents=True)
(lib/'value.txt').write_text('42')
(lib/'value-link.txt').symlink_to('value.txt')
'''
    created = runtime.exec_run(['python3', '-c', setup])
    assert created.exit_code == 0, created.output.decode()
    built = runtime.exec_run(['dpkg-deb', '--build', '/tmp/biogpt-boundary-deb', '/tmp/biogpt-boundary-probe.deb'])
    assert built.exit_code == 0, built.output.decode()
    result = execute(runtime, 'dpkg --install /tmp/biogpt-boundary-probe.deb')
    assert result.exit_code == 0, result.output.decode()
    # Plain apt receives command-scoped compatibility defaults, not a shell
    # rewrite/global config. Network is disabled; only our local .deb exists.
    apt = execute(runtime, 'apt-get --reinstall -y install /tmp/biogpt-boundary-probe.deb')
    assert apt.exit_code == 0, apt.output.decode()
    assert b'Permission denied' not in apt.output, apt.output.decode()
    assert runtime.exec_run(['bash', '-c', 'find /tmp -maxdepth 1 -name "biogpt-apt-*.conf" -print']).output.strip() == b''
    assert runtime.exec_run(['cat', '/usr/local/lib/biogpt-boundary-probe/value-link.txt']).output == b'42'
    assert runtime.exec_run(['cat', PROJECT + '/inputs/raw.txt']).output == b'protected'


@pytest.mark.parametrize('user', ['0:0', '1000:1000'])
def test_package_metadata_on_unreadable_owned_files_and_empty_path_fds(runtime, user):
    script = f'''import os,tempfile,ctypes
from pathlib import Path
with tempfile.TemporaryDirectory() as folder:
 p=Path(folder)/'package-mode-zero';p.write_text('package');os.chmod(p,0)
 os.chmod(p,0o600)
 fd=os.open(p,os.O_PATH)
 try:
  libc=ctypes.CDLL(None,use_errno=True)
  assert libc.fchownat(fd,b'',os.getuid(),os.getgid(),0x1000)==0,ctypes.get_errno()
  assert libc.utimensat(fd,b'',None,0x1000)==0,ctypes.get_errno()
 finally:os.close(fd)
 fd=os.open('{PROJECT}/inputs/raw.txt',os.O_PATH)
 try:
  assert libc.fchownat(fd,b'',os.getuid(),os.getgid(),0x1000)==-1
  assert libc.utimensat(fd,b'',None,0x1000)==-1
 finally:os.close(fd)
print('pinned empty-path descriptors protected')
'''
    wrapped = command_wrapper('python3 -c ' + shlex.quote(script), [CURRENT])
    result = runtime.exec_run(['bash', '-lc', wrapped], user=user)
    assert result.exit_code == 0, result.output.decode()


def test_real_r_compilation_in_sandbox_survives_idle_stop(runtime):
    from backend.services.specialist.runtime_environment_service import prepare, inventory
    if not inventory(runtime).get('Rscript'):
        pytest.skip('Requires R image')
    preparation = prepare(runtime)
    executable = inventory(runtime)['Rscript']
    # A local package exercises R's actual build/install path, including C
    # compiler fallback and metadata syscalls; no downloads or real project.
    setup = '''from pathlib import Path
p=Path('/tmp/biogpt_boundary_probe')
(p/'src').mkdir(parents=True,exist_ok=True)
(p/'R').mkdir(exist_ok=True)
(p/'DESCRIPTION').write_text('Package: biogptBoundaryProbe\\nVersion: 0.0.1\\nTitle: Disposable Runtime Test\\nDescription: Test environment installation.\\nAuthor: Test\\nMaintainer: Test <test@example.org>\\nLicense: MIT\\n')
(p/'NAMESPACE').write_text('useDynLib(biogptBoundaryProbe)\\nexport(probe)\\n')
(p/'R/probe.R').write_text('probe <- function() .Call("boundary_probe")\\n')
(p/'src/probe.c').write_text('#include <Rinternals.h>\\nSEXP boundary_probe(void) { return ScalarInteger(42); }\\n')
'''
    assert runtime.exec_run(['python3', '-c', setup]).exit_code == 0
    result = execute(runtime, shlex.quote(executable) + ' --vanilla -e ' + shlex.quote(
        'install.packages("/tmp/biogpt_boundary_probe",repos=NULL,type="source"); stopifnot(biogptBoundaryProbe::probe()==42)'))
    assert result.exit_code == 0, preparation + '\n' + result.output.decode()
    original_id = runtime.id
    runtime.stop(timeout=5)
    runtime.start()
    assert runtime.id == original_id
    result = execute(runtime, shlex.quote(executable) + ' --vanilla -e ' + shlex.quote('stopifnot(biogptBoundaryProbe::probe()==42)'))
    assert result.exit_code == 0, result.output.decode()
    assert runtime.exec_run(['cat', PROJECT + '/inputs/raw.txt']).output == b'protected'


def test_relative_package_metadata_works_without_unlocking_project(runtime):
    # pip/setuptools use relative names for egg-info and copied build files.
    # These exercise AT_FDCWD, unlike the absolute paths in earlier tests.
    script = f'''import os,tempfile,shutil
from pathlib import Path
with tempfile.TemporaryDirectory() as folder:
 os.chdir(folder)
 Path('package.egg-info').mkdir()
 Path('source.py').write_text('value = 42\\n')
 os.utime('package.egg-info',None)
 os.utime('source.py',ns=(123000000000,123000000000))
 shutil.copy2('source.py','copy.py')
 assert os.stat('copy.py').st_mtime_ns == 123000000000
 with open('source.py','rb') as f: os.utime(f.fileno(),None)
 os.chdir('/')
os.chdir('{CURRENT}')
Path('local.egg-info').mkdir()
os.utime('local.egg-info',None)
for path in ['{PROJECT}/inputs/raw.txt','{PROJECT}/outputs/other/result.txt',
             '{PROJECT}/outputs/current/runs/000/result.txt','{PROJECT}/.biolab/state.json',
             '{CURRENT}/escape/raw.txt']:
 before=os.stat(path)
 relative=os.path.relpath(path)
 for op in [lambda:os.utime(relative,None),lambda:os.utime(relative,ns=(1,1)),
            lambda:os.chmod(relative,0o777)]:
  try:op();raise AssertionError('Protected relative metadata was modified')
  except PermissionError:pass
 fd=os.open(os.path.dirname(path),os.O_RDONLY|os.O_DIRECTORY)
 try:
  try:os.utime(os.path.basename(path),None,dir_fd=fd);raise AssertionError('Protected dir_fd metadata was modified')
  except PermissionError:pass
 finally:os.close(fd)
 after=os.stat(path)
 assert before.st_mode == after.st_mode and before.st_mtime_ns == after.st_mtime_ns
 assert Path(path).read_text() == 'protected'
print('relative package metadata allowed, protected project metadata unchanged')
'''
    result = execute(runtime, 'python3 -c ' + shlex.quote(script))
    assert result.exit_code == 0, result.output.decode()


def test_pip_build_and_install_local_source_package_in_sandbox(runtime):
    # Offline PEP 517 build: real setuptools egg_info/build_py/install, without
    # changing an existing Specialist, fetching packages or touching user data.
    setup = '''from pathlib import Path
p=Path('/tmp/biogpt-python-package-probe');p.mkdir()
(p/'pyproject.toml').write_text('[build-system]\\nrequires = ["setuptools", "wheel"]\\nbuild-backend = "setuptools.build_meta"\\n')
(p/'setup.py').write_text('from setuptools import setup\\nsetup(name="biogpt-boundary-probe",version="0.0.1",py_modules=["boundary_probe"])\\n')
(p/'boundary_probe.py').write_text('VALUE = 42\\n')
'''
    created = runtime.exec_run(['python3', '-c', setup])
    assert created.exit_code == 0, created.output.decode()
    command = (
        'python3 -m pip install --no-build-isolation --no-deps --no-index --no-cache-dir '
        '--target /tmp/biogpt-python-installed /tmp/biogpt-python-package-probe && '
        'PYTHONPATH=/tmp/biogpt-python-installed python3 -c '
        + shlex.quote('import boundary_probe; assert boundary_probe.VALUE == 42; print("package loaded")')
    )
    result = execute(runtime, command)
    assert result.exit_code == 0, result.output.decode()
    assert b'package loaded' in result.output
    assert runtime.exec_run(['cat', PROJECT + '/inputs/raw.txt']).output == b'protected'


def test_authorized_tools_and_children_write_but_other_data_stays_protected(runtime):
    # Exact write_file redirection used by every Specialist, not a mocked tool.
    result = execute(runtime, _b64_write_command(CURRENT+'/scripts/probe.py', 'print("saved")\n'))
    assert result.exit_code == 0, result.output.decode()
    script = f'''import os,json,subprocess,sys
from pathlib import Path
current=Path({CURRENT!r})
(current/'new/nested').mkdir(parents=True)
(current/'new/nested/result.txt').write_text('ok')
child='from pathlib import Path; Path('+repr(str(current/'child.txt'))+').write_text("child")'
subprocess.run([sys.executable,'-c',child],close_fds=True,check=True)
blocked={{}}
targets=['{PROJECT}/inputs/raw.txt','{PROJECT}/outputs/other/result.txt',
         '{PROJECT}/outputs/current/runs/000/result.txt','{PROJECT}/.biolab/state.json',
         '{CURRENT}/escape/raw.txt']
for p in targets:
 for op,fn in [('write',lambda:open(p,'w')),('delete',lambda:os.unlink(p)),
               ('rename',lambda:os.rename(p,str(current/'moved.txt'))),('chmod',lambda:os.chmod(p,0))]:
  try:fn();blocked[p+':'+op]='BAD'
  except OSError:blocked[p+':'+op]='blocked'
print(json.dumps(blocked))
'''
    result = execute(runtime, 'python3 -c '+shlex.quote(script))
    assert result.exit_code == 0, result.output.decode()
    assert set(json.loads(result.output).values()) == {'blocked'}
    result = execute(runtime, 'printf shell > '+CURRENT+'/shell.txt')
    assert result.exit_code == 0, result.output.decode()
    for suffix in ('scripts/probe.py','child.txt','shell.txt'):
        assert runtime.exec_run(['test','-s',CURRENT+'/'+suffix]).exit_code == 0
    for suffix in ('inputs/raw.txt','outputs/other/result.txt','outputs/current/runs/000/result.txt','.biolab/state.json'):
        assert runtime.exec_run(['cat',PROJECT+'/'+suffix]).output == b'protected'
    # No new permissive fallback; no authorization still means no project writes.
    denied = execute(runtime, 'printf denied > '+CURRENT+'/unauthorized.txt', roots=[])
    assert denied.exit_code != 0 and b'Permission denied' in denied.output
    assert execute(runtime, 'exit 17').exit_code == 17


def test_r_outputs_use_the_same_boundary_when_image_has_r(runtime):
    probe = runtime.exec_run(['python3','-c',
        'import shutil,os; print(shutil.which("Rscript") or next((p for p in '
        '["/usr/bin/Rscript","/opt/conda/bin/Rscript"] if os.access(p,os.X_OK)),""))'])
    executable = probe.output.decode().strip()
    if not executable:
        pytest.skip('This fixture image has no R; run also with PROJECT_BOUNDARY_TEST_IMAGE set to an R image')
    result = execute(runtime, shlex.quote(executable)+' --vanilla -e '+
        shlex.quote(f'writeLines("R result", "{CURRENT}/r.txt")'))
    assert result.exit_code == 0, result.output.decode()
    assert runtime.exec_run(['cat',CURRENT+'/r.txt']).output == b'R result\n'


def test_quick_exec_reads_host_files_without_relaxing_readonly_policy(runtime):
    code = f'''from pathlib import Path
import json,subprocess,sys
print(Path('{PROJECT}/facts.csv').read_text().strip())
subprocess.run([sys.executable,'-c',"from pathlib import Path; print(Path('{PROJECT}/facts.csv').read_text().strip())"],close_fds=True,check=True)
result={{}}
for label,fn in [('write',lambda:Path('{PROJECT}/facts.csv').write_text('BAD')),
                 ('control',lambda:Path('{PROJECT}/.biolab/state.json').read_text())]:
 try:fn();result[label]='BAD'
 except OSError:result[label]='blocked'
print(json.dumps(result))
'''
    wrapped = _runtime_command(language='python', code=code, timeout_seconds=15)
    result = runtime.exec_run(['bash','-lc',wrapped])
    assert result.exit_code == 0, result.output.decode()
    assert result.output.count(b'B,4') == 2
    assert set(json.loads(result.output.decode().splitlines()[-1]).values()) == {'blocked'}
    assert runtime.exec_run(['cat',PROJECT+'/facts.csv']).output == b'cell,value\nB,4\n'
