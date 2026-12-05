"""Exercise PATH resolution in a real shell, without a project or package install."""
import os
import shlex
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker.worker_runtime_service import WorkerRuntime
from backend.services.biolab.worker.container_runtime_service import ContainerManager


pytestmark = pytest.mark.skipif(os.name == 'nt' or not shutil.which('bash'), reason='POSIX shell test')


@pytest.fixture
def runtime_paths(tmp_path, monkeypatch):
    directories = {}
    for name in ('specialist', "conda path's", 'chosen-venv'):
        folder = tmp_path / name / 'bin'
        folder.mkdir(parents=True)
        directories[name] = folder
        for tool in ('python3', 'pip', 'Rscript') if name == "conda path's" else ('python3', 'pip'):
            executable = folder / tool
            executable.write_text('#!/bin/sh\nprintf "%s\\n" ' + shlex.quote(f'{name}:{tool}') + '\n')
            executable.chmod(0o755)
    state = {'tools': {
        'conda': {'available': True, 'path': str(directories["conda path's"] / 'conda')},
        'python3': {'available': True, 'path': str(directories['specialist'] / 'python3')},
    }}
    monkeypatch.setattr(WorkerRuntime, 'load_state', lambda *a, **kw: state)
    monkeypatch.setattr(WorkerRuntime, 'inspect', lambda *a, **kw: pytest.fail('Cached paths must not cause new probes'))
    container = SimpleNamespace(id='a' * 64, name='runtime-test')
    return directories, container


def shell(command, path):
    return subprocess.run([shutil.which('bash'), '--noprofile', '--norc', '-c', command],
        env={**os.environ, 'PATH': path}, capture_output=True, text=True, check=True).stdout.splitlines()


@pytest.mark.parametrize('default', ['specialist', 'chosen-venv', "conda path's"])
def test_existing_default_wins_and_missing_rscript_is_discoverable(runtime_paths, default):
    paths, container = runtime_paths
    prefix = WorkerRuntime.env_prefix(239, container=container)
    result = shell(prefix + '\npython3; pip; Rscript', str(paths[default]) + ':/usr/bin:/bin')
    assert result == [f'{default}:python3', f'{default}:pip', "conda path's:Rscript"]


def test_explicit_path_and_activation_remain_under_agent_control(runtime_paths, tmp_path):
    paths, container = runtime_paths
    activate = tmp_path / 'activate'
    activate.write_text('export PATH=' + shlex.quote(str(paths['chosen-venv'])) + ':"$PATH"\n')
    command = WorkerRuntime.apply_env_prefix(239,
        f'python3\nsource {shlex.quote(str(activate))}\npython3\n'
        + shlex.quote(str(paths["conda path's"] / 'python3')), container=container)
    assert shell(command, str(paths['specialist']) + ':/usr/bin:/bin') == [
        'specialist:python3', 'chosen-venv:python3', "conda path's:python3"]


def test_empty_path_does_not_add_current_directory(runtime_paths):
    _, container = runtime_paths
    command = WorkerRuntime.env_prefix(239, container=container) + '\nprintf "%s" "$PATH"'
    assert not shell(command, '')[0].startswith(':')


def test_streaming_and_quiet_commands_share_environment_behavior(runtime_paths, monkeypatch):
    paths, container = runtime_paths
    observed = []
    def execute(_container, command, **kwargs):
        observed.append(command)
        return 0, '\n'.join(shell(command, str(paths['specialist']) + ':/usr/bin:/bin'))
    monkeypatch.setattr(ContainerManager, 'exec_command', execute)
    monkeypatch.setattr(ContainerManager, 'exec_run_streaming', execute)
    quiet = WorkerRuntime.exec(239, 'python3; Rscript', container=container)
    code, streamed = WorkerRuntime.stream_command(container, 'python3; Rscript', 239)
    assert quiet['exit_code'] == code == 0
    assert quiet['output'] == streamed == 'specialist:python3\nconda path\'s:Rscript'
    assert observed[0] == observed[1]
