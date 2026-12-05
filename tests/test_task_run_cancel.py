from pathlib import Path
import pytest
from test_mapcore_store import store
from test_mapcore_planning_adapters import live
from test_task_unit_publication import new_unit, reviewed, publish, complete, change
from test_mapcore_execution import confirm, claim, start, finish, control, tool, OWNER, TOKEN
from backend.services.mapcore.binding import resolve
from backend.services.runtime.task_run_cancel_service import finalize
from backend.services.mapcore.store import MapCoreConflict


@pytest.mark.parametrize('stage', ['queued', 'running', 'paused', 'interrupted'])
def test_cancel_exact_run_returns_same_plan_without_touching_previous_results(live, stage):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, first, _, artifacts = reviewed(live, initial)
    publish(files, first['action_id'], first['execution_run_id'])
    complete(runtime, first, artifacts)
    change(tasks, initial, {'directory': 'additional'})
    second = confirm(runtime, initial, request='second')
    aid, rid = second['action_id'], second['execution_run_id']
    before = tasks.current(aid)[1]
    working = Path(root) / before['working_output_dir']
    working.mkdir(parents=True, exist_ok=True)
    (working / 'partial.csv').write_text('only this run')
    original = Path(root) / before['task_root_dir'] / 'report.md'
    version = 0
    if stage != 'queued':
        claim(runtime, second, request='second-claim')
        start(runtime, second, request='second-start')
        tool(runtime, second, 'started', call_id='saved-call')
        tool(runtime, second, 'completed', call_id='saved-call', exit_code=0, result='saved evidence')
    if stage == 'paused':
        pause = control(runtime, second, 'pause', request='pause-second')
        runtime.acknowledge_pause(aid, rid, owner=OWNER, token=TOKEN,
                                 pause_token=pause['pause_token'], request_id='ack-second')
        version = 1
    if stage == 'interrupted':
        finish(runtime, second, outcome='interrupted', request='interrupt-second')
    control(runtime, second, 'cancel-run', version=version, request='cancel-second')
    bound = resolve(root)
    active = stage in {'running', 'paused'}
    if active:
        assert finalize(bound, aid, rid)['status'] == 'stopping'
        assert (working / 'partial.csv').exists()
        with pytest.raises(MapCoreConflict, match='Cancellation'):
            control(runtime, second, 'resume', version=version + 1, request='cannot-resume')
        finish(runtime, second, outcome='interrupted', request='exit-second')
    assert finalize(bound, aid, rid)['status'] == 'awaiting_confirmation'
    ready = tasks.current(aid)[1]
    assert ready['plan_ref'] == before['plan_ref']
    assert ready['plan_version'] == before['plan_version']
    assert ready['delivery_version'] == before['delivery_version']
    assert ready['execution_run_id'] is None and not ready['cancel_requested']
    assert not (working / 'partial.csv').exists()
    assert original.read_text() == 'verified result'
    assert tasks.store.get_entity('p1', 'execution_run', aid + ':' + rid)['deleted']
    if stage != 'queued':
        assert runtime.trace(aid, rid)['calls'][0]['result'] == 'saved evidence'
    # A duplicate cleanup cannot withdraw a newer Run of the same Plan.
    latest = confirm(runtime, initial, request='third')
    assert finalize(bound, aid, rid)['status'] == 'awaiting_confirmation'
    assert tasks.current(aid)[1]['execution_run_id'] == latest['execution_run_id']


def test_cancel_cleanup_recovers_partial_file_journal(live, monkeypatch):
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    from backend.services.mapcore.execution_commands import ExecutionCommands
    root, tasks = live
    runtime = ExecutionCommands(tasks.store, 'p1')
    run = confirm(runtime, new_unit(tasks))
    aid, rid = run['action_id'], run['execution_run_id']
    working = Path(root) / tasks.current(aid)[1]['working_output_dir']
    working.mkdir(parents=True)
    (working / 'partial.txt').write_text('keep in trash')
    control(runtime, run, 'cancel-run')
    original = ProjectFilesystem.move_no_replace
    def crash(self, source, destination):
        original(self, source, destination)
        raise OSError('after first rename')
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', crash)
    with pytest.raises(OSError, match='first rename'):
        finalize(resolve(root), aid, rid)
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', original)
    assert finalize(resolve(root), aid, rid)['status'] == 'awaiting_confirmation'
    assert tasks.current(aid)[1]['execution_run_id'] is None


def test_cancel_http_checks_exact_identity_and_origin(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    from backend.services.mapcore.execution_commands import ExecutionCommands
    root, tasks = live
    run = confirm(ExecutionCommands(tasks.store, 'p1'), new_unit(tasks))
    state, action = tasks.current(run['action_id'])
    api = client(live, monkeypatch)
    url = '/api/worker/execution-session/actions/cancel-run'
    body = {'project_path': root, 'execution_session_id': state['session_id'],
            'action_id': run['action_id'], 'execution_run_id': run['execution_run_id'],
            'expected_action_version': action['version'], 'expected_control_version': 0}
    assert api.post(url, json=body, headers={'Origin': 'https://untrusted.example'}).status_code == 403
    wrong = {**body, 'execution_run_id': 'different-run'}
    assert api.post(url, json=wrong, headers={'Origin': 'http://localhost'}).status_code == 409
    response = api.post(url, json=body, headers={'Origin': 'http://localhost'})
    assert response.status_code == 200, response.json
    assert tasks.current(run['action_id'])[1]['status'] == 'awaiting_confirmation'


def test_finished_dispatch_with_pending_cancel_is_recovered_without_running_agent(live):
    from backend.services.mapcore.execution_commands import ExecutionCommands
    from backend.services.runtime.mapcore_runner import run_one, candidates
    root, tasks = live
    runtime = ExecutionCommands(tasks.store, 'p1')
    run = confirm(runtime, new_unit(tasks))
    aid, rid = run['action_id'], run['execution_run_id']
    claim(runtime, run)
    start(runtime, run)
    before = tasks.current(aid)[1]
    working = Path(root) / before['working_output_dir']
    working.mkdir(parents=True, exist_ok=True)
    (working / 'partial.csv').write_text('partial output')
    control(runtime, run, 'cancel-run')
    # An older runner can acknowledge process exit without doing Cancel cleanup.
    finish(runtime, run, outcome='interrupted')
    assert not tasks.current(aid)[1]['runtime_active']
    assert [item['run_id'] for item in candidates(tasks.store)] == [rid]

    def unexpected(*args, **kwargs):
        raise AssertionError('Cancel cleanup must not launch or review analysis')

    result = run_one(root, aid, rid, loop=unexpected, stop_process=unexpected, reviewer=unexpected)
    assert result['status'] == 'awaiting_confirmation'
    ready = tasks.current(aid)[1]
    assert ready['plan_ref'] == before['plan_ref']
    assert ready['plan_version'] == before['plan_version']
    assert ready['execution_run_id'] is None and not ready['cancel_requested']
    assert not (working / 'partial.csv').exists()
    assert candidates(tasks.store) == []


@pytest.mark.parametrize('race', ['after_claim', 'in_loop'])
def test_runner_finishes_cancel_without_relaunch_or_review(live, monkeypatch, race):
    from backend.services.mapcore.execution_commands import ExecutionCommands
    from backend.services.runtime.mapcore_execution_bridge import MapCoreExecutionBridge
    from backend.services.runtime.mapcore_runner import run_one, candidates
    root, tasks = live
    runtime = ExecutionCommands(tasks.store, 'p1')
    run = confirm(runtime, new_unit(tasks))
    aid, rid = run['action_id'], run['execution_run_id']
    calls = []
    def request_cancel():
        action = tasks.current(aid)[1]
        control(runtime, run, 'cancel-run', version=action['control_version'],request='request-cancel')
    if race == 'after_claim':
        original = MapCoreExecutionBridge.frozen_contract
        def race_contract(self):
            request_cancel()
            return original(self)
        monkeypatch.setattr(MapCoreExecutionBridge, 'frozen_contract', race_contract)
    def loop(**kwargs):
        calls.append('loop')
        working = Path(root) / tasks.current(aid)[1]['working_output_dir']
        (working / 'partial.txt').write_text('owned')
        request_cancel()
        assert kwargs['should_stop']()
        return {'success':False, 'stopped':True, 'reply':'cancelled'}
    def review(*args):
        raise AssertionError('Cancelled outputs must not go to result review')
    result = run_one(root, aid, rid, loop=loop, stop_process=lambda *_: True, reviewer=review)
    assert result['status'] == 'awaiting_confirmation'
    assert calls == ([] if race == 'after_claim' else ['loop'])
    assert candidates(tasks.store) == []
    assert tasks.current(aid)[1]['execution_run_id'] is None
