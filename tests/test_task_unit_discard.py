from pathlib import Path
import pytest
from test_mapcore_store import store
from test_mapcore_planning_adapters import live
from test_mapcore_task_commands import HUMAN, SPECIALIST
from test_task_unit_publication import new_unit, reviewed, publish, complete, change
from test_task_run_discard import discard_current
from backend.services.files.task_version_discard import preview, discard
from backend.services.mapcore.read_models import run_index
from backend.services.mapcore.store import MapCoreConflict


def first_version(live):
    root, tasks = live
    unit = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, unit, extra={'old.csv': 'old'})
    publish(files, first['action_id'], first['execution_run_id'])
    complete(runtime, first, ids)
    return unit, files, runtime, first, tasks.current(unit['action_id'])[1]


def discard_version(files, aid, mode='version'):
    p = preview(files, aid, mode=mode)
    return discard(files, aid, mode=mode, actor=HUMAN, approval_hash=p['approval_hash'])


def test_discard_version_restores_previous_result_and_hides_all_attempts(live):
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    change(tasks, unit, {'replace': ['report.md'], 'remove': ['old.csv']}, outputs=['report.md', 'new.csv'])
    _, _, failed, _, _ = reviewed(live, unit, goal='partially_met')
    current = tasks.current(aid)[1]
    runtime.prepare_attempt(aid, actor=HUMAN, expected_version=current['version'], mode='rerun', request_id='retry-v2')
    _, _, second, _, ids = reviewed(live, unit, content='v2', extra={'new.csv': 'new'})
    publish(files, aid, second['execution_run_id'])
    complete(runtime, second, ids)
    path = Path(root) / before['task_root_dir']
    (path / 'user-note.txt').write_text('keep')
    p = preview(files, aid, mode='version')
    assert p['run_count'] == 2 and p['fallback_version'] == 1
    result = discard(files, aid, mode='version', actor=HUMAN, approval_hash=p['approval_hash'])
    current = tasks.current(aid)[1]
    assert current['status'] == 'completed' and current['delivery_version'] == 1
    assert current['execution_run_id'] == first['execution_run_id'] and current['plan_ref'] == before['plan_ref']
    assert (path / 'report.md').read_text() == 'verified result'
    assert (path / 'old.csv').read_text() == 'old'
    assert (path / 'user-note.txt').read_text() == 'keep'
    assert not (path / 'new.csv').exists()
    with tasks.store.read_snapshot() as conn:
        history = {r['execution_run_id'] for r in run_index(conn, 'p1')}
    assert first['execution_run_id'] in history
    assert failed['execution_run_id'] not in history and second['execution_run_id'] not in history
    assert all(tasks.store.get_entity('p1', 'artifact', key)['payload']['availability'] == 'trashed' for key in ids)
    assert files.execute(result['operation_id'])['status'] == 'completed'
    assert discard(files, aid, mode='version', actor=HUMAN, approval_hash=p['approval_hash'])['status'] == 'completed'
    assert tasks.current(aid)[1] == current


def test_discard_unfinished_run_then_discard_plan(live):
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    change(tasks, unit, {'directory': 'addition'})
    _, _, second, _, _ = reviewed(live, unit, goal='partially_met')
    current_plan = tasks.current(aid)[1]['plan_ref']
    discard_current(files, second)
    current = tasks.current(aid)[1]
    assert current['status'] == 'awaiting_confirmation' and current['plan_ref'] == current_plan
    assert tasks.store.get_entity('p1', 'execution_run', aid + ':' + second['execution_run_id'])['deleted']
    p = preview(files, aid, mode='plan')
    assert p['file_count'] == 0 and p['fallback_version'] == 1
    discard_version(files, aid, 'plan')
    current = tasks.current(aid)[1]
    assert current['status'] == 'completed' and current['execution_run_id'] == first['execution_run_id']
    assert current['plan_ref'] == before['plan_ref']
    assert (Path(root) / current['task_root_dir'] / 'report.md').read_text() == 'verified result'


def test_discard_plan_without_running_and_same_version_rerun(live):
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    change(tasks, unit, {'directory': 'addition'})
    discard_version(files, aid, 'plan')
    assert tasks.current(aid)[1]['execution_run_id'] == first['execution_run_id']
    current = tasks.current(aid)[1]
    runtime.prepare_attempt(aid, actor=HUMAN, expected_version=current['version'], mode='rerun', request_id='same-plan')
    discard_version(files, aid, 'plan')
    assert tasks.current(aid)[1]['execution_run_id'] == first['execution_run_id']


def test_discard_first_version_keeps_editable_task_not_fake_success(live):
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    p = preview(files, unit['action_id'], mode='version')
    assert p['fallback_version'] is None
    discard_version(files, unit['action_id'])
    current = tasks.current(unit['action_id'])[1]
    assert current['status'] == 'awaiting_confirmation' and not current['execution_run_id']
    assert not current['summary'] and not current['current_result_files']
    p = preview(files, unit['action_id'], mode='plan')
    assert p['task_withdrawn'] is True and p['file_count'] == p['run_count'] == 0
    discard_version(files, unit['action_id'], 'plan')
    assert tasks.store.get_entity('p1', 'task', unit['action_id'])['deleted']
    assert tasks.store.get_entity('p1', 'execution_run', unit['action_id'] + ':' + first['execution_run_id'])


def test_reject_first_plan_archives_card_without_touching_files_or_plan(live):
    from backend.services.files.mapcore_file_service import MapCoreFiles
    from backend.services.mapcore.query import HiResQuery
    from backend.services.mapcore.execution_commands import ExecutionCommands
    from test_mapcore_execution import confirm
    root, tasks = live
    unit = new_unit(tasks)
    aid = unit['action_id']
    state, before = tasks.current(aid)
    files = MapCoreFiles(tasks.store, 'p1')
    folder = Path(root) / state['root_dir']
    folder.mkdir(parents=True)
    note = folder / 'user-note.txt'
    note.write_text('Do not delete user files when rejecting a plan')
    ref = before['plan_ref']
    original_plan = tasks.store.get_entity('p1', 'task_plan', ref['entity_id'], revision=ref['revision'])
    head = tasks.store.project('p1')['head_seq']
    p = preview(files, aid, mode='plan')
    assert p['task_withdrawn'] and p['fallback_version'] is None
    assert p['snapshot']['moves'] == [] and p['run_count'] == p['file_count'] == 0
    assert tasks.store.project('p1')['head_seq'] == head
    result = discard(files, aid, mode='plan', actor=HUMAN, approval_hash=p['approval_hash'])
    row = tasks.store.get_entity('p1', 'task', aid)
    assert row['deleted'] and row['status'] == 'rejected'
    assert row['payload']['plan_ref'] == ref
    assert tasks.store.get_entity('p1', 'task_plan', ref['entity_id'], revision=ref['revision']) == original_plan
    assert note.read_text() == 'Do not delete user files when rejecting a plan'
    query = HiResQuery(tasks.store)
    assert query.query('p1', view='tasks', query=unit['task_no'])['items'] == []
    assert query.query('p1', view='artifacts', entity_id=aid)['items'] == []
    with pytest.raises(ValueError, match='deleted'):
        confirm(ExecutionCommands(tasks.store, 'p1'), before, request='start-rejected-plan')
    head = tasks.store.project('p1')['head_seq']
    assert discard(files, aid, mode='plan', actor=HUMAN, approval_hash=p['approval_hash']) == result
    assert files.execute(result['operation_id']) == result
    assert tasks.store.project('p1')['head_seq'] == head


def test_reject_first_plan_rechecks_concurrency_and_requires_human(live):
    from backend.services.files.mapcore_file_service import MapCoreFiles
    from backend.services.mapcore.execution_commands import ExecutionCommands
    from test_mapcore_execution import confirm
    _, tasks = live
    unit = new_unit(tasks)
    files = MapCoreFiles(tasks.store, 'p1')
    p = preview(files, unit['action_id'], mode='plan')
    with pytest.raises(ValueError, match='human'):
        discard(files, unit['action_id'], mode='plan', actor=SPECIALIST, approval_hash=p['approval_hash'])
    confirm(ExecutionCommands(tasks.store, 'p1'), unit)
    with pytest.raises(MapCoreConflict):
        discard(files, unit['action_id'], mode='plan', actor=HUMAN, approval_hash=p['approval_hash'])
    assert not tasks.store.get_entity('p1', 'task', unit['action_id'])['deleted']


def test_reject_first_plan_http(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    root, tasks = live
    unit = new_unit(tasks)
    api = client(live, monkeypatch)
    base = '/api/worker/task-bundles/' + unit['action_id']
    p = api.get(base + '/discard-plan-preview', query_string={'project_path': root})
    assert p.status_code == 200 and p.json['data']['task_withdrawn'] is True
    body = {'project_path': root, 'approval_hash': p.json['data']['approval_hash']}
    assert api.post(base + '/discard-plan', json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    result = api.post(base + '/discard-plan', json=body, headers={'Origin': 'http://localhost'})
    assert result.status_code == 200, result.json
    assert tasks.store.get_entity('p1', 'task', unit['action_id'])['deleted']


@pytest.mark.parametrize('break_after', [1, 2, 3])
def test_version_with_two_published_attempts_recovers_atomically(live, monkeypatch, break_after):
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    change(tasks, unit, {'replace': ['report.md']})
    _, _, second, _, ids = reviewed(live, unit, content='v2 attempt1')
    publish(files, aid, second['execution_run_id'])
    complete(runtime, second, ids)
    current = tasks.current(aid)[1]
    runtime.prepare_attempt(aid, actor=HUMAN, expected_version=current['version'], mode='rerun', request_id='again-v2')
    _, _, third, _, ids = reviewed(live, unit, content='v2 attempt2')
    publish(files, aid, third['execution_run_id'])
    complete(runtime, third, ids)
    p = preview(files, aid, mode='version')
    original = ProjectFilesystem.move_no_replace
    calls = []
    def crash(self, source, destination):
        original(self, source, destination)
        calls.append(source)
        if len(calls) == break_after:
            raise OSError('crash after rename')
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', crash)
    with pytest.raises(OSError, match='crash'):
        discard(files, aid, mode='version', actor=HUMAN, approval_hash=p['approval_hash'])
    assert tasks.current(aid)[1]['execution_run_id'] == third['execution_run_id']
    monkeypatch.setattr(ProjectFilesystem, 'move_no_replace', original)
    discard(files, aid, mode='version', actor=HUMAN, approval_hash=p['approval_hash'])
    assert (Path(root) / before['task_root_dir'] / 'report.md').read_text() == 'verified result'
    assert tasks.current(aid)[1]['execution_run_id'] == first['execution_run_id']


def test_version_refuses_external_edits_stale_plan_and_nonhuman(live):
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    p = preview(files, aid, mode='version')
    with pytest.raises(ValueError, match='human'):
        discard(files, aid, mode='version', actor=SPECIALIST, approval_hash=p['approval_hash'])
    (Path(root) / before['task_root_dir'] / 'report.md').write_text('user edit')
    with pytest.raises(MapCoreConflict, match='changed'):
        discard(files, aid, mode='version', actor=HUMAN, approval_hash=p['approval_hash'])
    assert tasks.current(aid)[1]['execution_run_id'] == first['execution_run_id']


def test_version_http_origin_and_preview(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    change(tasks, unit, {'directory': 'addition'})
    api = client(live, monkeypatch)
    base = '/api/worker/task-bundles/' + aid
    seq = tasks.store.project('p1')['head_seq']
    p = api.get(base + '/discard-plan-preview', query_string={'project_path': root})
    assert p.status_code == 200, p.json
    assert tasks.store.project('p1')['head_seq'] == seq and 'snapshot' not in p.json['data']
    body = {'project_path': root, 'approval_hash': p.json['data']['approval_hash']}
    assert api.post(base + '/discard-plan', json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    response = api.post(base + '/discard-plan', json=body, headers={'Origin': 'http://localhost'})
    assert response.status_code == 200, response.json
    assert tasks.current(aid)[1]['execution_run_id'] == first['execution_run_id']


def test_reject_results_keeps_same_plan_and_version_then_run_can_start(live):
    root, tasks = live
    unit, files, runtime, first, before = first_version(live)
    aid = unit['action_id']
    change(tasks, unit, {'replace': ['report.md'], 'remove': ['old.csv']}, outputs=['report.md', 'new.csv'])
    _, _, second, _, ids = reviewed(live, unit, content='v2', extra={'new.csv': 'new'})
    publish(files, aid, second['execution_run_id'])
    complete(runtime, second, ids)
    state, action = tasks.current(aid)
    plan_ref, plan, edition = action['plan_ref'], state['plan'], action['delivery_version']
    result = discard_version(files, aid, 'results')
    current_state, current = tasks.current(aid)
    assert current['status'] == 'awaiting_confirmation' and current['execution_run_id'] is None
    assert current['plan_ref'] == plan_ref and current_state['plan'] == plan
    assert current['delivery_version'] == edition == 2
    assert not current['summary'] and not current['error']
    path = Path(root) / before['task_root_dir']
    assert (path / 'report.md').read_text() == 'verified result' and (path / 'old.csv').read_text() == 'old'
    assert not (path / 'new.csv').exists()
    assert not tasks.store.get_entity('p1', 'execution_run', aid + ':' + first['execution_run_id'])['deleted']
    assert tasks.store.get_entity('p1', 'execution_run', aid + ':' + second['execution_run_id'])['deleted']
    assert files.execute(result['operation_id'])['status'] == 'completed'
    from test_mapcore_execution import confirm
    next_run = confirm(runtime, current, 'run-rejected-plan')
    assert tasks.current(aid)[1]['delivery_version'] == 2 and next_run['execution_run_id'] != second['execution_run_id']


def test_failed_results_reject_back_to_same_plan_without_fabricating_success(live):
    _, tasks = live
    unit = new_unit(tasks)
    files, runtime, run, _, _ = reviewed(live, unit, goal='partially_met')
    before = tasks.current(unit['action_id'])[1]
    discard_version(files, unit['action_id'], 'results')
    current = tasks.current(unit['action_id'])[1]
    assert current['status'] == 'awaiting_confirmation' and current['plan_ref'] == before['plan_ref']
    assert current['delivery_version'] == before['delivery_version'] == 1


def test_reject_results_http_requires_human_and_preview_is_read_only(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    root, tasks = live
    unit, files, _, _, before = first_version(live)
    api = client(live, monkeypatch)
    base = '/api/worker/task-bundles/' + unit['action_id']
    head = tasks.store.project('p1')['head_seq']
    response = api.get(base + '/discard-results-preview', query_string={'project_path': root})
    assert response.status_code == 200 and tasks.store.project('p1')['head_seq'] == head
    body = {'project_path': root, 'approval_hash': response.json['data']['approval_hash']}
    assert api.post(base + '/discard-results', json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    result = api.post(base + '/discard-results', json=body, headers={'Origin': 'http://localhost'})
    assert result.status_code == 200, result.json
    current = tasks.current(unit['action_id'])[1]
    assert current['status'] == 'awaiting_confirmation' and current['plan_ref'] == before['plan_ref']
