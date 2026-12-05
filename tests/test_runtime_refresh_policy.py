from types import SimpleNamespace as NS

import pytest

from backend.services.biolab.worker import worker_agent_loop_service as loop


def record(tool='run_shell', effect='none', *, executed=True, code=0, **kw):
    return dict(tool=tool, args={'environment_effect': effect}, executed=executed, exit_code=code, **kw)


@pytest.mark.parametrize('tool', ['list_dir', 'read_file', 'write_file', 'edit_file', 'run_shell', 'write_and_run'])
def test_normal_work_never_forces_refresh(monkeypatch, tool):
    monkeypatch.setattr(loop.WorkerRuntime, 'refresh_after_mutation', lambda *a, **kw: pytest.fail('unnecessary probe'))
    for _ in range(10):
        loop._refresh_after_environment_effects(NS(container=object()), 1, [record(tool)], lambda _: None)


@pytest.mark.parametrize('effect', ['changed', 'unknown', None])
@pytest.mark.parametrize('code', [0, 1, 137])
def test_partial_failed_and_unknown_install_refresh_once_per_batch(monkeypatch, effect, code):
    calls = []
    monkeypatch.setattr(loop.WorkerRuntime, 'refresh_after_mutation', lambda *a, **kw: calls.append(kw['container']))
    container = object()
    loop._refresh_after_environment_effects(NS(container=container), 1,
        [record(effect=effect, code=code), record('read_file'), record(effect='changed', code=1)], lambda _: None)
    assert calls == [container]


def test_rejected_and_replayed_calls_do_not_refresh(monkeypatch):
    monkeypatch.setattr(loop.WorkerRuntime, 'refresh_after_mutation', lambda *a, **kw: pytest.fail('not executed'))
    loop._refresh_after_environment_effects(NS(container=object()), 1,
        [record(effect='changed', executed=False), record(effect='unknown', executed=False)], lambda _: None)
    loop._refresh_after_environment_effects(NS(container=object(), isolated_surface=True), 1,
        [record(effect='changed')], lambda _: None)


def test_failed_refresh_never_replays_command_or_masks_progress(monkeypatch):
    def unavailable(*a, **kw):
        raise OSError('unavailable')
    monkeypatch.setattr(loop.WorkerRuntime, 'refresh_after_mutation', unavailable)
    progress = []
    loop._refresh_after_environment_effects(NS(container=object()), 1,
        [record(effect='changed', code=1)], progress.append)
    assert len(progress) == 1 and 'before reuse' in progress[0]


def test_failed_install_is_unknown_not_clean():
    effects = loop._tool_effects('run_shell', {'environment_effect': 'changed'}, 1)
    assert effects['environment_effect'] == 'unknown'
    assert effects['environment_verification_pending']


def test_runtime_identity_invalidates_on_restart_or_launch_environment_change():
    from backend.services.biolab.worker.worker_runtime_service import _container_identity, _state_identity_matches
    container = NS(id='container', name='worker', attrs={'Image':'image', 'State':{'StartedAt':'one'},
        'Config':{'Env':['PATH=/opt/specialist/bin:/usr/bin','TOKEN=secret']}})
    saved = _container_identity(container)
    assert 'secret' not in str(saved) and _state_identity_matches(saved, container)
    container.attrs['State']['StartedAt'] = 'two'
    assert not _state_identity_matches(saved, container)
    container.attrs['State']['StartedAt'] = 'one'
    container.attrs['Config']['Env'] = ['PATH=/opt/other/bin:/usr/bin','TOKEN=secret']
    assert not _state_identity_matches(saved, container)


@pytest.mark.parametrize('transport', ['native', 'json'])
def test_actual_loop_reads_do_not_probe(monkeypatch, transport):
    import json
    replies = iter([('list_dir', {'path': '.'}), ('read_file', {'path': 'input.csv'}), None])
    class Completer:
        model = 'test'
        provider_label = 'test'
        def __call__(self, messages, *, use_tools):
            item = next(replies)
            if item is None:
                return ('done', []) if use_tools else ('{"final":"done"}', [])
            name, args = item
            return ('', [NS(id=name, function=NS(name=name, arguments=json.dumps(args)))]) if use_tools else (json.dumps({'tool': name, 'args': args}), [])
    monkeypatch.setattr(loop, '_build_messages', lambda *a, **kw: [{'role':'user', 'content':'inspect'}])
    monkeypatch.setattr(loop, '_execute_tool', lambda *a: (0, 'sample,value\na,1'))
    monkeypatch.setattr(loop.WorkerRuntime, 'refresh_after_mutation', lambda *a, **kw: pytest.fail('unnecessary probe'))
    reply, trace, stopped, _ = loop._run_loop(completer=Completer(), transport=transport,
        worker_id=1, worker=None, user_message='inspect', roster_entry_id='r', mode='project-execution',
        project_path='', ctx=NS(container=object()), max_steps=5, on_progress=lambda _: None,
        on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert reply == 'done' and len(trace) == 2 and not stopped


@pytest.fixture
def durable_runtime(tmp_path, monkeypatch):
    from backend.services.biolab.worker import worker_runtime_service as runtime

    monkeypatch.setattr(runtime, '_RUNTIME_STATE_CACHE', {})
    monkeypatch.setattr(runtime, '_worker_state_path', lambda wid: tmp_path / str(wid) / 'runtime_state.json')
    container = NS(id='a' * 64, name='worker-test', attrs={'Image': 'test-image',
        'State': {'StartedAt': 'one'}, 'Config': {'Env': ['PATH=/opt/test/bin:/usr/bin']}})
    current = {'version': 'before'}

    def inspect_tool(container, tool):
        return {'available': True, 'path': f'/opt/{current["version"]}/bin/{tool}',
                'version': current['version']}

    monkeypatch.setattr(runtime.WorkerRuntime, '_inspect_tool', inspect_tool)
    old = runtime.WorkerRuntime.inspect(1, container=container, force=True)
    return runtime, container, current, old, inspect_tool


def test_dirty_cache_survives_failed_refresh_and_precommand_probe(durable_runtime, monkeypatch):
    runtime, container, current, old, inspect_tool = durable_runtime
    with runtime.WorkerRuntime.environment_mutation(1, container=container):
        assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
        # env_prefix invokes inspect before launching the mutation command.
        # That inspection cannot clear the token while the command is active.
        precommand = runtime.WorkerRuntime.inspect(1, container=container, force=True)
        assert precommand['environment_dirty']
        assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
        current['version'] = 'after'
    monkeypatch.setattr(runtime.WorkerRuntime, '_inspect_tool',
                        lambda *a: (_ for _ in ()).throw(OSError('probe unavailable')))
    progress = []
    loop._refresh_after_environment_effects(NS(container=container), 1,
        [record(effect='changed', code=1)], progress.append)
    assert progress
    # Neither the same process nor a process reloading the state file may
    # return a pre-mutation cache after the refresh failed.
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    runtime._RUNTIME_STATE_CACHE.clear()
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    monkeypatch.setattr(runtime.WorkerRuntime, '_inspect_tool', inspect_tool)
    runtime.WorkerRuntime.refresh_after_mutation(1, container=container)
    assert runtime.WorkerRuntime.load_state(1, container=container)['tools']['python']['version'] == 'after'
    # A different process can still hold this exact old object after tokens
    # are cleared. The durable generation rejects it independently of TTL.
    runtime._RUNTIME_STATE_CACHE[(1, runtime._runtime_scope_key(old))] = old
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None


def test_concurrent_tokens_and_partial_probe_cannot_mark_environment_clean(durable_runtime):
    runtime, container, current, _old, _inspect = durable_runtime
    with runtime.WorkerRuntime.environment_mutation(1, container=container):
        with runtime.WorkerRuntime.environment_mutation(1, container=container):
            current['version'] = 'after'
        assert runtime.WorkerRuntime.refresh_after_mutation(1, container=container)['environment_dirty']
        assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    partial = runtime.WorkerRuntime.inspect(1, container=container, force=True, tools=['python'])
    assert partial['environment_dirty']
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    runtime.WorkerRuntime.refresh_after_mutation(1, container=container)
    assert runtime.WorkerRuntime.load_state(1, container=container) is not None


def test_mutation_during_inspection_prevents_stale_cache_promotion(durable_runtime, monkeypatch):
    runtime, container, current, _old, inspect_tool = durable_runtime
    first = True

    def raced_probe(container, tool):
        nonlocal first
        result = inspect_tool(container, tool)
        if first:
            first = False
            with runtime.WorkerRuntime.environment_mutation(1, container=container):
                current['version'] = 'after'
        return result

    monkeypatch.setattr(runtime.WorkerRuntime, '_inspect_tool', raced_probe)
    assert runtime.WorkerRuntime.inspect(1, container=container, force=True)['environment_dirty']
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    runtime.WorkerRuntime.refresh_after_mutation(1, container=container)
    assert runtime.WorkerRuntime.load_state(1, container=container)['tools']['python']['version'] == 'after'


def test_container_mutation_does_not_invalidate_another_container(durable_runtime):
    runtime, container, _current, old, _inspect = durable_runtime
    other = NS(id='b' * 64, name='another-container', attrs={**container.attrs})
    with runtime.WorkerRuntime.environment_mutation(1, container=other):
        assert runtime.WorkerRuntime.load_state(1, container=container) == old


def test_stop_after_first_native_tool_keeps_dirty_cache_until_resume_inspection(durable_runtime, monkeypatch):
    import json
    runtime, container, current, _old, _inspect = durable_runtime
    stopped = False
    executed = []

    class Completer:
        model = provider_label = 'test'

        def __call__(self, messages, *, use_tools):
            calls = [('install', 'run_shell', {'command': 'install-test', 'environment_effect': 'changed'}),
                     ('read', 'read_file', {'path': 'input.csv'})]
            return '', [NS(id=cid, function=NS(name=name, arguments=json.dumps(args))) for cid, name, args in calls]

    def execute(ctx, name, args):
        nonlocal stopped
        assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
        executed.append(name)
        current['version'] = 'partial'
        stopped = True
        return 1, 'partial install was interrupted'

    monkeypatch.setattr(loop, '_build_messages', lambda *a, **kw: [{'role': 'user', 'content': 'install'}])
    monkeypatch.setattr(loop, '_execute_tool', execute)
    _, trace, was_stopped, _ = loop._run_loop(completer=Completer(), transport='native',
        worker_id=1, worker=None, user_message='install', roster_entry_id='r', mode='project-execution',
        project_path='', ctx=NS(container=container), max_steps=5, on_progress=lambda _: None,
        on_tool_event=lambda *a: None, should_stop=lambda: stopped)
    assert was_stopped and len(trace) == 1 and executed == ['run_shell']
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    # Resume selects current capabilities, without replaying the install.
    assert '/opt/partial/bin' in runtime.WorkerRuntime.env_prefix(1, container=container)
    assert runtime.WorkerRuntime.load_state(1, container=container) is not None
    assert executed == ['run_shell']


def test_encoded_container_transport_failure_does_not_clear_marker(durable_runtime, monkeypatch):
    runtime, container, _current, _old, _inspect = durable_runtime
    with runtime.WorkerRuntime.environment_mutation(1, container=container):
        pass
    monkeypatch.setattr(runtime.ContainerManager, 'exec_command',
                        lambda *a, **kw: (1, '[ContainerExecError] docker connection lost'))
    monkeypatch.setattr(runtime.WorkerRuntime, '_inspect_tool', lambda container, tool:
        runtime.WorkerRuntime._probe_tool_candidate(container, tool, tool, source='path'))
    with pytest.raises(RuntimeError, match='transport failed'):
        runtime.WorkerRuntime.refresh_after_mutation(1, container=container)
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None


@pytest.mark.parametrize('crashed', [False, True])
def test_other_process_mutation_invalidates_memory_and_crash_is_not_clean(durable_runtime, crashed):
    import subprocess
    import sys

    runtime, container, current, _old, _inspect = durable_runtime
    script = '''
import os, sys
from pathlib import Path
from types import SimpleNamespace as NS
from backend.services.biolab.worker import worker_runtime_service as r
r._worker_state_path = lambda wid: Path(sys.argv[1]) / str(wid) / 'runtime_state.json'
c = NS(id='a' * 64, name='worker-test', attrs={'Image':'test-image',
    'State':{'StartedAt':'one'}, 'Config':{'Env':['PATH=/opt/test/bin:/usr/bin']}})
with r.WorkerRuntime.environment_mutation(1, container=c):
    if sys.argv[2] == 'crash':
        os._exit(23)
'''
    result = subprocess.run([sys.executable, '-c', script,
        str(runtime._worker_state_path(1).parent.parent), 'crash' if crashed else 'normal'],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == (23 if crashed else 0), result.stderr
    assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
    current['version'] = 'after'
    checked = runtime.WorkerRuntime.refresh_after_mutation(1, container=container)
    if crashed:
        # Dead host != verified exit of an orphan command in Docker. No cached
        # snapshot is promoted until the container identity changes/reconciles.
        assert checked['environment_dirty']
        assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
        container.attrs['State']['StartedAt'] = 'restarted'
        runtime.WorkerRuntime.refresh_after_mutation(1, container=container)
    assert runtime.WorkerRuntime.load_state(1, container=container)['tools']['python']['version'] == 'after'


@pytest.mark.parametrize('name', ['run_shell', 'write_and_run'])
@pytest.mark.parametrize('effect', ['none', 'changed', 'unknown'])
@pytest.mark.parametrize('cold', [False, True])
def test_real_dispatch_reuses_prepared_prefix_without_own_active_probes(
    durable_runtime, monkeypatch, name, effect, cold,
):
    import json
    runtime, container, _current, _old, _inspect = durable_runtime
    if cold:
        runtime._RUNTIME_STATE_CACHE.clear()
        runtime._worker_state_path(1).unlink()  # This fixture's temporary cache only.
        runtime._scoped_state_path(1, runtime._container_identity(container)).unlink()
    scans = []
    commands = []
    inspect = runtime.WorkerRuntime.inspect

    def counted_inspect(*args, **kw):
        scans.append(kw)
        return inspect(*args, **kw)

    def quiet(_container, command, **kw):
        commands.append(command)
        return 0, 'written'

    def stream(_container, command, **kw):
        commands.append(command)
        return 'fake-exec', iter([b'finished'])

    args = {'environment_effect': effect, **({'command': 'echo test'} if name == 'run_shell' else
        {'path': 'analysis.py', 'content': 'print(1)', 'language': 'python'})}
    replies = iter([('', [NS(id='one', function=NS(name=name, arguments=json.dumps(args)))]), ('done', [])])

    class Completer:
        model = provider_label = 'test'

        def __call__(self, messages, *, use_tools):
            return next(replies)

    monkeypatch.setattr(runtime.WorkerRuntime, 'inspect', counted_inspect)
    monkeypatch.setattr(runtime.ContainerManager, 'exec_command', quiet)
    monkeypatch.setattr(runtime.ContainerManager, 'exec_run_streaming', stream)
    monkeypatch.setattr(loop, '_inspect_exit_code', lambda _: 0)
    monkeypatch.setattr(loop, '_build_messages', lambda *a, **kw: [{'role': 'user', 'content': 'execute'}])
    ctx = loop._ToolContext(container=container, worker_id=1, pidfile=None, on_output=lambda _: None)
    reply, trace, stopped, _ = loop._run_loop(completer=Completer(), transport='native', worker_id=1,
        worker=None, user_message='execute', roster_entry_id='r', mode='project-execution', project_path='',
        ctx=ctx, max_steps=5, on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert reply == 'done' and len(trace) == 1 and not stopped
    assert len(commands) == (2 if name == 'write_and_run' else 1)
    assert all('/opt/before/bin' in command for command in commands)
    assert len(scans) == int(cold) + int(effect != 'none')
    assert runtime._MUTATION_ENV_PREFIX.get() is None


def test_alternating_containers_reuse_scoped_capabilities_and_legacy_hub_is_checked(durable_runtime, monkeypatch):
    runtime, first, _current, _old, _inspect = durable_runtime
    second = NS(id='b' * 64, name='second', attrs={**first.attrs})
    runtime.WorkerRuntime.inspect(1, container=second, force=True)
    # Also exercise a fresh reader process's disk path, not just memory hits.
    runtime._RUNTIME_STATE_CACHE.clear()
    monkeypatch.setattr(runtime.WorkerRuntime, 'inspect', lambda *a, **kw: pytest.fail('No repeated probes'))
    for _ in range(5):
        assert '/opt/before/bin' in runtime.WorkerRuntime.env_prefix(1, container=first)
        assert '/opt/before/bin' in runtime.WorkerRuntime.env_prefix(1, container=second)
    assert runtime.WorkerRuntime.load_state(1, allow_stale=True)['container_id'] == second.id
    with runtime.WorkerRuntime.environment_mutation(1, container=second):
        assert runtime.WorkerRuntime.load_state(1, allow_stale=True) is None
        assert runtime.WorkerRuntime.load_state(1, container=first, allow_stale=True) is not None


@pytest.mark.parametrize('failure', ['write_transport', 'execution_transport', 'ordinary_exit'])
def test_real_script_receipt_retains_transport_uncertainty_without_replay(durable_runtime, monkeypatch, failure):
    import json
    runtime, container, _current, _old, _inspect = durable_runtime
    commands = []

    def quiet(c, command, **kw):
        commands.append(command)
        return (1, '[ContainerExecError] Docker connection lost') if failure == 'write_transport' else (0, 'written')

    def stream(c, command, **kw):
        commands.append(command)
        output = b'[ContainerExecError] Docker connection lost' if failure == 'execution_transport' else b'ordinary failed command'
        return 'fake-exec', iter([output])

    args = {'path': 'analysis.py', 'content': 'raise RuntimeError()', 'language': 'python',
            'environment_effect': 'unknown'}
    replies = iter([('', [NS(id='one', function=NS(name='write_and_run', arguments=json.dumps(args)))]), ('done', [])])

    class Completer:
        model = provider_label = 'test'

        def __call__(self, messages, *, use_tools):
            return next(replies)

    monkeypatch.setattr(runtime.ContainerManager, 'exec_command', quiet)
    monkeypatch.setattr(runtime.ContainerManager, 'exec_run_streaming', stream)
    monkeypatch.setattr(loop, '_inspect_exit_code', lambda _: 1)
    monkeypatch.setattr(loop, '_build_messages', lambda *a, **kw: [{'role': 'user', 'content': 'execute'}])
    ctx = loop._ToolContext(container=container, worker_id=1, pidfile=None, on_output=lambda _: None)
    _, trace, stopped, _ = loop._run_loop(completer=Completer(), transport='native', worker_id=1,
        worker=None, user_message='execute', roster_entry_id='r', mode='project-execution', project_path='',
        ctx=ctx, max_steps=5, on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert len(trace) == 1 and not stopped
    assert len(commands) == (1 if failure == 'write_transport' else 2), 'Never replay a failed tool'
    if failure != 'ordinary_exit':
        assert runtime.WorkerRuntime.load_state(1, container=container, allow_stale=True) is None
        assert runtime.WorkerRuntime.refresh_after_mutation(1, container=container)['environment_dirty']
    else:
        assert runtime.WorkerRuntime.load_state(1, container=container) is not None


@pytest.mark.parametrize('name,code,output,uncertain', [
    ('run_shell', 1, '[ContainerExecError] lost', True),
    ('write_and_run', 1, "tool 'write_and_run' raised: lost", True),
    ('write_and_run', 1, '{"stage":"write","error":"[ContainerExecError] lost"}\nPROFILE_SAVE_FAILED: notice', True),
    ('write_and_run', 1, '{"execution":{"output":"prefix [ContainerExecError] plain text"}}', False),
    ('write_and_run', 0, '{"execution":{"output":"[ContainerExecError] plain text"}}', False),
    ('run_shell', 1, '{"execution":{"output":"[ContainerExecError] plain text"}}', False),
    ('write_and_run', 1, '{"other":{"output":"[ContainerExecError] plain text"}}', False),
    ('write_and_run', 1, '{malformed', False),
])
def test_transport_guard_only_unwraps_own_failed_receipt(name, code, output, uncertain):
    assert loop._tool_execution_uncertain(name, (code, output)) is uncertain
