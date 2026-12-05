from pathlib import Path
import pytest
from test_mapcore_store import store
from test_mapcore_planning_adapters import live
from test_mapcore_task_commands import HUMAN
from test_task_unit_publication import new_unit, reviewed, publish, complete, change
from backend.services.files.task_run_discard import preview, discard
from backend.services.mapcore.store import MapCoreConflict


def discard_current(files, receipt):
    aid, rid = receipt['action_id'], receipt['execution_run_id']
    p = preview(files, aid, rid)
    return discard(files, aid, rid, actor=HUMAN, approval_hash=p['approval_hash'])


def assert_ready_plan(tasks, aid, before):
    state, action = tasks.current(aid)
    assert not state['deleted']
    assert action['status'] == 'awaiting_confirmation'
    assert action['result_status'] == 'not_reviewed'
    assert action['execution_status'] == 'not_started'
    assert action['execution_run_id'] is None
    assert not action['runtime_active'] and not action['pause_requested']
    assert not action['summary'] and not action['error']
    assert action['checkpoint_ref'] is None and action['dispatch_id'] is None
    assert action['tool_call_count'] == 0
    assert action['version'] == before['version'] + 1
    for key in ('plan_ref', 'plan_version', 'delivery_version'):
        assert action[key] == before[key]
    return action


@pytest.mark.parametrize('new_content', ['new bytes', 'verified result'])
def test_discard_restores_replaced_and_removed_files_without_deleting_task(live, new_content):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, initial, extra={'old.csv': 'old'})
    publish(files, first['action_id'], first['execution_run_id'])
    complete(runtime, first, ids)
    change(tasks, initial, {'replace': ['report.md'], 'remove': ['old.csv']}, outputs=['report.md', 'new.csv'])
    files, runtime, second, _, ids = reviewed(live, initial, content=new_content, extra={'new.csv': 'new'})
    publish(files, second['action_id'], second['execution_run_id'])
    complete(runtime, second, ids)
    unit = Path(root) / tasks.current(initial['action_id'])[0]['root_dir']
    (unit / 'user-notes.txt').write_text('keep me')
    before = tasks.current(initial['action_id'])[1]
    result = discard_current(files, second)
    assert result['status'] == 'completed'
    assert (unit / 'report.md').read_text() == 'verified result'
    assert (unit / 'old.csv').read_text() == 'old'
    assert not (unit / 'new.csv').exists()
    assert (unit / 'user-notes.txt').read_text() == 'keep me'
    action = assert_ready_plan(tasks, initial['action_id'], before)
    assert len(action['current_result_files']) == 2
    assert tasks.store.get_entity('p1', 'execution_run', second['action_id'] + ':' + second['execution_run_id'])['payload']['outputs_discarded']
    assert files.execute(result['operation_id'])['status'] == 'completed'
    assert all(tasks.store.get_entity('p1', 'artifact', key)['payload']['availability'] == 'trashed' for key in ids)
    # The next click runs the same adopted plan, including its exact replacement
    # and removal permissions; it needs neither regeneration nor another adoption.
    ready = runtime.preview(initial['action_id'])['snapshot']
    assert ready['plan_ref'] == before['plan_ref']
    assert ready['publication']['replace'] == [unit.relative_to(root).as_posix() + '/report.md']
    assert ready['publication']['remove'] == [unit.relative_to(root).as_posix() + '/old.csv']


def test_discard_refuses_changed_files_and_stale_preview(live):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, execution, _, ids = reviewed(live, initial)
    publish(files, execution['action_id'], execution['execution_run_id'])
    complete(runtime, execution, ids)
    p = preview(files, execution['action_id'], execution['execution_run_id'])
    unit = Path(root) / tasks.current(initial['action_id'])[0]['root_dir']
    (unit / 'report.md').write_text('human edit')
    with pytest.raises(MapCoreConflict, match='changed'):
        discard(files, execution['action_id'], execution['execution_run_id'], actor=HUMAN, approval_hash=p['approval_hash'])
    assert (unit / 'report.md').read_text() == 'human edit'


def test_discard_recovery_keeps_history_and_is_idempotent(live, monkeypatch):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, execution, _, ids = reviewed(live, initial, goal='partially_met', extra={'partial.txt': 'partial'})
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    move = ProjectFilesystem.move_no_replace
    moved = []
    def crash(self, source, dest):
        move(self, source, dest)
        moved.append(dest)
        if len(moved) == 1:
            raise OSError('simulated crash')
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', crash)
    before = tasks.current(initial['action_id'])[1]
    p = preview(files, execution['action_id'], execution['execution_run_id'])
    with pytest.raises(OSError, match='simulated'):
        discard(files, execution['action_id'], execution['execution_run_id'], actor=HUMAN, approval_hash=p['approval_hash'])
    assert tasks.current(initial['action_id'])[1]['execution_run_id'] == execution['execution_run_id']
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', move)
    result = discard(files, execution['action_id'], execution['execution_run_id'], actor=HUMAN, approval_hash=p['approval_hash'])
    assert result['status'] == 'completed'
    assert len(list((Path(root) / result['destination']).rglob('*.txt'))) == 1
    assert_ready_plan(tasks, initial['action_id'], before)


@pytest.mark.parametrize('break_after', [1, 2])
def test_discard_replacement_recovers_after_each_rename(live, monkeypatch, break_after):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, initial)
    publish(files, first['action_id'], first['execution_run_id'])
    complete(runtime, first, ids)
    change(tasks, initial, {'replace': ['report.md']})
    files, runtime, second, _, ids = reviewed(live, initial, content='updated')
    publish(files, second['action_id'], second['execution_run_id'])
    complete(runtime, second, ids)
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    original = ProjectFilesystem.move_no_replace
    moves = []
    def fail_after(self, source, destination):
        original(self, source, destination)
        moves.append(destination)
        if len(moves) == break_after:
            raise OSError('after rename')
    p = preview(files, second['action_id'], second['execution_run_id'])
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', fail_after)
    with pytest.raises(OSError, match='after rename'):
        discard(files, second['action_id'], second['execution_run_id'], actor=HUMAN, approval_hash=p['approval_hash'])
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', original)
    assert discard(files, second['action_id'], second['execution_run_id'], actor=HUMAN, approval_hash=p['approval_hash'])['status'] == 'completed'
    unit = Path(root) / tasks.current(initial['action_id'])[0]['root_dir']
    assert (unit / 'report.md').read_text() == 'verified result'


def test_discard_rejects_reviewing_and_old_run(live):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, initial)
    with pytest.raises(MapCoreConflict, match='Stop'):
        preview(files, first['action_id'], first['execution_run_id'])
    publish(files, first['action_id'], first['execution_run_id'])
    complete(runtime, first, ids)
    change(tasks, initial, {'directory': 'additional'})
    with pytest.raises(MapCoreConflict, match='current Run'):
        preview(files, first['action_id'], first['execution_run_id'])


def unsuccessful_history(live):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, failed, _, _ = reviewed(live, initial, goal='partially_met', extra={'partial.txt': 'retained audit'})
    failed_contract = tasks.store.get_entity('p1', 'execution_contract', initial['action_id'] + ':' + failed['execution_run_id'])['payload']
    action = tasks.current(initial['action_id'])[1]
    runtime.prepare_attempt(initial['action_id'], actor=HUMAN, expected_version=action['version'], mode='rerun', request_id='try-again')
    files, runtime, success, _, ids = reviewed(live, initial, content='latest result')
    publish(files, success['action_id'], success['execution_run_id'])
    complete(runtime, success, ids)
    return files, failed, success, failed_contract['output_dir']


def test_delete_unsuccessful_history_keeps_current_result_plan_and_audit(live):
    from backend.services.mapcore.read_models import run_index
    root, tasks = live
    files, old, success, directory = unsuccessful_history(live)
    aid, rid = old['action_id'], old['execution_run_id']
    before = tasks.current(aid)[1]
    p = preview(files, aid, rid, historical=True)
    result = discard(files, aid, rid, actor=HUMAN, approval_hash=p['approval_hash'], historical=True)
    assert result['status'] == 'completed' and result['operation'] == 'delete_run'
    assert tasks.current(aid)[1] == before
    assert (Path(root) / before['task_root_dir'] / 'report.md').read_text() == 'latest result'
    assert not (Path(root) / directory / 'partial.txt').exists()
    assert (Path(root) / result['destination'] / 'working/partial.txt').read_text() == 'retained audit'
    assert tasks.store.get_entity('p1', 'execution_run', aid + ':' + rid)['deleted']
    with tasks.store.read_snapshot() as conn:
        assert rid not in {r['execution_run_id'] for r in run_index(conn, 'p1')}
    with pytest.raises(ValueError, match='not found'):
        tasks.unit_view(aid, run_id=rid)
    assert files.execute(result['operation_id'])['status'] == 'completed'
    assert tasks.current(aid)[1] == before


@pytest.mark.parametrize('goal', ['met', 'partially_met'])
def test_delete_discarded_history_does_not_discard_newer_results(live, goal):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, old, _, old_ids = reviewed(live, initial, goal=goal)
    if goal == 'met':
        publish(files, old['action_id'], old['execution_run_id'])
        complete(runtime, old, old_ids)
    discard_current(files, old)
    files, runtime, latest, _, ids = reviewed(live, initial, content='new')
    publish(files, latest['action_id'], latest['execution_run_id'])
    complete(runtime, latest, ids)
    before = tasks.current(initial['action_id'])[1]
    assert tasks.store.get_entity('p1', 'execution_run', old['action_id'] + ':' + old['execution_run_id'])['deleted']
    with pytest.raises(MapCoreConflict, match='historical'):
        preview(files, old['action_id'], old['execution_run_id'], historical=True)
    assert tasks.current(initial['action_id'])[1] == before


def test_delete_history_rejects_current_success_and_changed_files(live):
    root, tasks = live
    files, old, success, directory = unsuccessful_history(live)
    with pytest.raises(MapCoreConflict, match='historical'):
        preview(files, success['action_id'], success['execution_run_id'], historical=True)
    p = preview(files, old['action_id'], old['execution_run_id'], historical=True)
    (Path(root) / directory / 'partial.txt').write_text('changed after preview')
    with pytest.raises(MapCoreConflict, match='changed'):
        discard(files, old['action_id'], old['execution_run_id'], actor=HUMAN, approval_hash=p['approval_hash'], historical=True)
    assert not tasks.store.get_entity('p1', 'execution_run', old['action_id'] + ':' + old['execution_run_id'])['deleted']


def test_delete_history_http_requires_origin_and_returns_exact_preview(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    root, tasks = live
    files, old, success, _ = unsuccessful_history(live)
    api = client(live, monkeypatch)
    base = '/api/worker/task-bundles/' + old['action_id'] + '/runs/' + old['execution_run_id']
    preview_response = api.get(base + '/delete-preview', query_string={'project_path': root})
    assert preview_response.status_code == 200, preview_response.json
    body = {'project_path': root, 'approval_hash': preview_response.json['data']['approval_hash']}
    assert api.post(base + '/delete', json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    response = api.post(base + '/delete', json=body, headers={'Origin': 'http://localhost'})
    assert response.status_code == 200, response.json
    assert tasks.current(old['action_id'])[1]['execution_run_id'] == success['execution_run_id']


def test_http_discard_preview_is_read_only_and_requires_human_origin(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, execution, _, ids = reviewed(live, initial, goal='partially_met')
    api = client(live, monkeypatch)
    base = '/api/worker/task-bundles/' + initial['action_id'] + '/runs/' + execution['execution_run_id']
    head = tasks.store.project('p1')['head_seq']
    response = api.get(base + '/discard-preview', query_string={'project_path': root})
    assert response.status_code == 200, response.json
    assert 'snapshot' not in response.json['data'] and tasks.store.project('p1')['head_seq'] == head
    body = {'project_path': root, 'approval_hash': response.json['data']['approval_hash']}
    assert api.post(base + '/discard', json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    response = api.post(base + '/discard', json=body, headers={'Origin': 'http://localhost'})
    assert response.status_code == 200, response.json
    assert response.json['data']['status'] == 'completed'
    assert tasks.current(initial['action_id'])[1]['status'] == 'awaiting_confirmation'
    assert tasks.current(initial['action_id'])[1]['execution_run_id'] is None


@pytest.mark.parametrize('goal', ['met', 'partially_met'])
def test_discard_then_run_keeps_plan_and_historical_receipts(live, goal):
    from test_mapcore_execution import confirm
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, initial, goal=goal)
    if goal == 'met':
        publish(files, first['action_id'], first['execution_run_id'])
        complete(runtime, first, ids)
    before = tasks.current(initial['action_id'])[1]
    result = discard_current(files, first)
    assert_ready_plan(tasks, initial['action_id'], before)
    historical = tasks.store.get_entity('p1', 'execution_run', first['action_id'] + ':' + first['execution_run_id'])['payload']
    assert historical['outputs_discarded'] and historical['result_status'] == 'discarded'
    assert historical['status_before_discard'] == before['status']
    assert historical['summary_before_discard'] == before['summary']
    assert not (Path(root) / before['task_root_dir'] / 'report.md').exists()
    second = confirm(runtime, initial, request='run-after-discard')
    assert second['execution_run_id'] != first['execution_run_id']
    contract = tasks.store.get_entity('p1', 'execution_contract', first['action_id'] + ':' + second['execution_run_id'])['payload']
    assert contract['plan_ref'] == before['plan_ref']
    assert contract['plan_version'] == before['plan_version']
    assert contract['delivery_version'] == before['delivery_version']
    assert contract['attempt_no'] == 2
    assert contract['checkpoint_ref'] is None and contract['base_execution_run_id'] is None
    # A retry of the already completed discard cannot reset this newer Run.
    assert files.execute(result['operation_id'])['status'] == 'completed'
    assert tasks.current(initial['action_id'])[1]['execution_run_id'] == second['execution_run_id']


def test_discard_rerun_preserves_derived_replacement_scope(live):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, initial)
    publish(files, first['action_id'], first['execution_run_id'])
    complete(runtime, first, ids)
    action = tasks.current(initial['action_id'])[1]
    runtime.prepare_attempt(initial['action_id'], actor=HUMAN, expected_version=action['version'], mode='rerun', request_id='rerun')
    files, runtime, second, _, ids = reviewed(live, initial, content='rerun output')
    publish(files, second['action_id'], second['execution_run_id'])
    complete(runtime, second, ids)
    before = tasks.current(initial['action_id'])[1]
    assert not before['publication']['replace']  # permission was derived at confirmation
    discard_current(files, second)
    ready = assert_ready_plan(tasks, initial['action_id'], before)
    assert ready['publication']['replace'] == ['report.md']
    files, runtime, third, _, ids = reviewed(live, initial, content='after discard')
    publish(files, third['action_id'], third['execution_run_id'])
    complete(runtime, third, ids)
    assert (Path(root) / ready['task_root_dir'] / 'report.md').read_text() == 'after discard'
    assert tasks.current(initial['action_id'])[1]['delivery_version'] == 1


@pytest.mark.parametrize('newer_work', [None, 'plan', 'runtime'])
def test_explicit_replay_repairs_legacy_discard_only(live, monkeypatch, newer_work):
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, execution, _, ids = reviewed(live, initial, goal='partially_met')
    operation = discard_current(files, execution)
    with tasks.store.transaction('p1') as tx:
        row = tasks._record(tx.conn, initial['action_id'])
        legacy = {**row['payload'], 'execution_run_id': execution['execution_run_id'],
                  'status': 'interrupted', 'result_status': 'discarded'}
        if newer_work == 'plan':
            legacy['plan_ref'] = 'newer-adopted-plan'
        if newer_work == 'runtime':
            legacy['runtime_active'] = True
        tasks._put_task(tx, row, legacy, actor=HUMAN, operation='legacy-fixture', event='task.results_discarded')
    def no_moves(*args, **kwargs):
        raise AssertionError('Completed discard repair must not touch files')
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', no_moves)
    files.execute(operation['operation_id'])
    if newer_work:
        assert tasks.store.get_entity('p1', 'task', initial['action_id'])['payload'] == legacy
    else:
        assert_ready_plan(tasks, initial['action_id'], legacy)
    head = tasks.store.project('p1')['head_seq']
    files.execute(operation['operation_id'])
    assert tasks.store.project('p1')['head_seq'] == head
