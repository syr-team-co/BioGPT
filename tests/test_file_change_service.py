from types import SimpleNamespace

import pytest

from backend.services.files import file_change_service as changes, file_location_service as locations
from backend.services.files import project_chat_file_service as files, task_bundle_service as bundles


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(files, '_audit', lambda *a: None)
    from backend.services.biolab.worker import worker_task_runner_service as runner
    monkeypatch.setattr(runner, 'dispatch_task', lambda *a: SimpleNamespace(id='task_test'))
    for task, status in [('T012', 'cancelled'), ('T013', 'completed')]:
        root = tmp_path / 'outputs' / task
        root.mkdir(parents=True)
        (root / 'tables').mkdir()
        (root / 'report.md').write_text(task + ' report')
        (root / 'tables' / 'data.csv').write_text(task + ',123')
        (root / 'task_card.json').write_text('{"original":true}')
        (root / 'run.json').write_text('{"original":true}')
        aid = 'act_' + task
        bundles.write_json(bundles._state_path(str(tmp_path), aid), {
            'action_id': aid, 'session_id': 'ses_' + task, 'root_dir': 'outputs/' + task, 'latest_status': status,
            'runs': [{'execution_run_id': 'run_' + task, 'output_dir': 'outputs/' + task, 'status': status,
                      'actual_output_refs': [{'artifact_id': 'art_' + task + '_' + name, 'path': f'outputs/{task}/{name}', 'producer_action_id': aid, 'availability': 'available'} for name in ['report.md', 'tables/data.csv']]}]})
        bundles.write_json(tmp_path / '.biolab/sessions/execution' / ('ses_' + task) / 'session.json', {
            'session_id': 'ses_' + task, 'actions': [{'action_id': aid, 'task_no': task, 'status': status,
            'execution_run_id': 'run_' + task, 'output_dir': 'outputs/' + task, 'output_files': [f'outputs/{task}/report.md', f'outputs/{task}/tables/data.csv']} ]})
    return str(tmp_path)


def tool(project, **args):
    return files.project_files(project, scope_key='worker:241', specialist_instance_id='spi_infer', **args)


def run(project, proposed):
    queued = files.decide(project, 'worker:241', proposed['operation_id'], approve=True)
    assert queued['status'] == 'queued', queued
    return changes.run_change({'project_path': project, 'scope_key': 'worker:241', 'operation_id': proposed['operation_id']})


def test_merge_is_real_preserves_conflicts_identity_and_reversible(project):
    from pathlib import Path
    from backend.services.files.output_bundle_service import build_output_bundle
    root = Path(project)
    before = {p: p.read_bytes() for p in root.glob('.biolab/sessions/execution/*/session.json')}
    proposal = tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')
    assert proposal['status'] == 'pending' and proposal['item_count'] == 2 and proposal['skipped_count'] == 2
    assert (root / 'outputs/T013/report.md').exists()
    result = run(project, proposal)
    assert result['status'] == 'succeeded' and result['progress']['completed'] == 2
    assert not (root / 'outputs/T013/report.md').exists()
    assert (root / 'outputs/T012/report.md').read_text() == 'T012 report'
    assert (root / 'outputs/T012/report__from_T013_1.md').read_text() == 'T013 report'
    assert (root / 'outputs/T013/task_card.json').exists()
    assert all(p.read_bytes() == value for p, value in before.items())
    located = locations.locate(project, 'outputs/T013/report.md')
    assert located['artifact_id'] == 'art_T013_report.md' and located['producer_action_id'] == 'act_T013'
    assert located['path'] == 'outputs/T012/report__from_T013_1.md'
    bundle = build_output_bundle(project_path=project, root_path='outputs/T013', action_id='act_T013')
    assert {f['path'] for f in bundle['files']} == {i['destination'] for i in result['items']}
    twelve = build_output_bundle(project_path=project, root_path='outputs/T012', action_id='act_T012')
    assert all('__from_T013_' not in f['path'] for f in twelve['files'])
    undo = tool(project, operation='undo', operation_id=result['operation_id'])
    assert undo['status'] == 'pending'
    assert run(project, undo)['status'] == 'succeeded'
    assert (root / 'outputs/T013/report.md').read_text() == 'T013 report'
    assert locations.locate(project, 'outputs/T013/report.md')['artifact_id'] == 'art_T013_report.md'
    assert all(p.read_bytes() == value for p, value in before.items())


def test_shared_query_and_dependency_locations_do_not_change_producer(project):
    from backend.services.biolab.project_task_context_service import query_project_tasks
    run(project, tool(project, operation='merge', path='outputs/T013', destination='outputs/T012'))
    shared = query_project_tasks(project, query='T013')['tasks'][0]
    assert shared['status'] == 'completed'
    assert 'outputs/T012/report__from_T013_1.md' in shared['output_files']
    by_path, by_id = {}, {}
    locations.overlay(project, by_path, by_id)
    assert by_path['outputs/T013/report.md']['path'] == 'outputs/T012/report__from_T013_1.md'
    assert by_path['outputs/T012/report__from_T013_1.md']['producer_action_id'] == 'act_T013'


def test_trash_restores_and_never_claims_task_cancelled(project):
    from pathlib import Path
    result = run(project, tool(project, operation='trash', path='outputs/T013/tables/data.csv'))
    assert result['status'] == 'succeeded'
    assert locations.locate(project, 'outputs/T013/tables/data.csv')['availability'] == 'trashed'
    state = bundles.read_json(bundles._state_path(project, 'act_T013'))
    assert state['latest_status'] == 'completed'
    assert run(project, tool(project, operation='undo', operation_id=result['operation_id']))['status'] == 'succeeded'
    assert (Path(project) / 'outputs/T013/tables/data.csv').read_text() == 'T013,123'


@pytest.mark.parametrize('empty', [False, True])
def test_directory_trash_removes_directory_and_undo_restores_empty_children(project, empty):
    from pathlib import Path
    folder = Path(project) / 'outputs/temporary_results'
    (folder / 'empty/nested').mkdir(parents=True)
    if not empty:
        (folder / 'report.md').write_text('temporary result')
    proposed = tool(project, operation='trash', path='outputs/temporary_results')
    assert proposed['remove_directory'] is True
    assert folder.is_dir()  # Preview never mutates.
    result = run(project, proposed)
    assert result['status'] == 'succeeded' and result['result']['recoverable']
    assert not folder.exists()
    restored = run(project, tool(project, operation='undo', operation_id=result['operation_id']))
    assert restored['status'] == 'succeeded'
    assert (folder / 'empty/nested').is_dir()
    if not empty:
        assert (folder / 'report.md').read_text() == 'temporary result'


def test_directory_trash_never_deletes_files_added_after_approval(project):
    from pathlib import Path
    folder = Path(project) / 'outputs/temporary_results'
    folder.mkdir()
    (folder / 'old.txt').write_text('old')
    proposed = tool(project, operation='trash', path='outputs/temporary_results')
    files.decide(project, 'worker:241', proposed['operation_id'], approve=True)
    (folder / 'new.txt').write_text('new work')
    result = changes.run_change({'project_path': project, 'scope_key': 'worker:241', 'operation_id': proposed['operation_id']})
    assert result['status'] == 'partial'
    assert (folder / 'new.txt').read_text() == 'new work'
    restored = run(project, tool(project, operation='undo', operation_id=result['operation_id']))
    assert restored['status'] == 'succeeded'
    assert (folder / 'old.txt').read_text() == 'old'


def test_directory_trash_undo_never_overwrites_recreated_directory(project):
    from pathlib import Path
    folder = Path(project) / 'outputs/temporary_results'
    folder.mkdir()
    result = run(project, tool(project, operation='trash', path='outputs/temporary_results'))
    folder.mkdir()
    (folder / 'new.txt').write_text('new work')
    with pytest.raises(ValueError, match='occupied'):
        tool(project, operation='undo', operation_id=result['operation_id'])
    assert (folder / 'new.txt').read_text() == 'new work'


def test_directory_trash_rejects_nested_task_controls(project):
    from pathlib import Path
    with pytest.raises(ValueError):
        tool(project, operation='trash', path='outputs')
    folder = Path(project) / 'outputs/group/child'
    folder.mkdir(parents=True)
    (folder / 'task_card.json').write_text('{"action_id":"unregistered"}')
    with pytest.raises(ValueError, match='task control'):
        tool(project, operation='trash', path='outputs/group')
    assert (folder / 'task_card.json').exists()


def test_stale_scope_and_model_cannot_approve(project):
    from pathlib import Path
    proposed = tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')
    with pytest.raises(ValueError):
        files.decide(project, 'worker:239', proposed['operation_id'], approve=True)
    with pytest.raises(ValueError):
        tool(project, operation='approve', operation_id=proposed['operation_id'])
    (Path(project) / 'outputs/T013/report.md').write_text('new content')
    assert files.decide(project, 'worker:241', proposed['operation_id'], approve=True)['status'] == 'stale'
    assert (Path(project) / 'outputs/T013/report.md').exists()


def test_partial_stops_resumes_and_undo_rejects_later_edit(project, monkeypatch):
    from pathlib import Path
    real_relocate = locations.relocate
    def interrupt(*args, **kw):
        real_relocate(*args, **kw)
        changes.control(project, 'worker:241', args[3], 'stop')
    monkeypatch.setattr(locations, 'relocate', interrupt)
    proposed = tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')
    result = run(project, proposed)
    assert result['status'] == 'stopped' and result['progress']['completed'] == 1
    monkeypatch.setattr(locations, 'relocate', real_relocate)
    changes.control(project, 'worker:241', proposed['operation_id'], 'resume')
    result = changes.run_change({'project_path': project, 'scope_key': 'worker:241', 'operation_id': proposed['operation_id']})
    assert result['status'] == 'succeeded' and result['progress']['completed'] == 2
    (Path(project) / result['items'][0]['destination']).write_text('later work')
    with pytest.raises(ValueError, match='changed'):
        tool(project, operation='undo', operation_id=result['operation_id'])


def test_busy_consumer_blocks_move_even_when_producer_completed(project):
    from pathlib import Path
    bundles.write_json(Path(project) / '.biolab/sessions/execution/consumer/session.json', {
        'actions': [{'task_no': 'T014', 'status': 'running', 'inputs': ['outputs/T013/report.md']}]})
    with pytest.raises(ValueError, match='Active task T014'):
        tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')


def test_pending_approval_does_not_lock_but_queued_change_does(project):
    proposed = tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')
    locations.assert_contract_locations(project, {'inputs': ['outputs/T013/report.md']})
    files.decide(project, 'worker:241', proposed['operation_id'], approve=True)
    with pytest.raises(ValueError, match='in progress'):
        locations.assert_contract_locations(project, {'inputs': ['outputs/T013/report.md']})
    changes.run_change({'project_path': project, 'scope_key': 'worker:241', 'operation_id': proposed['operation_id']})
    with pytest.raises(ValueError, match='moved'):
        locations.assert_contract_locations(project, {'inputs': ['outputs/T013/report.md']})
    locations.assert_contract_locations(project, {'inputs': ['outputs/T012/report__from_T013_1.md']})


@pytest.mark.parametrize('path,dest', [('outputs/T013', 'outputs/T013/child'), ('outputs/T013', '../outside'), ('outputs/T013/task_card.json', 'outputs/card.json')])
def test_unsafe_paths_and_controls_rejected(project, path, dest):
    with pytest.raises(ValueError):
        tool(project, operation='move', path=path, destination=dest)


def test_project_agent_loop_exposes_same_typed_tool():
    from backend.services.biolab.worker.worker_agent_loop_service import TOOL_REGISTRY
    spec = TOOL_REGISTRY['project_files']['parameters']
    assert 'merge' in spec['properties']['operation']['enum']
    assert 'approve' not in spec['properties']['operation']['enum']
    assert 'scope_key' not in spec['properties']


@pytest.mark.parametrize('phase', ['prepared', 'published', 'done'])
def test_runner_crash_recovery_does_not_repeat_or_drop_files(project, monkeypatch, phase):
    real_save = files._save
    class Crash(BaseException):
        pass
    def crash(project, row):
        real_save(project, row)
        if row.get('items') and row['items'][0].get('phase') == phase:
            raise Crash()
    proposal = tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')
    files.decide(project, 'worker:241', proposal['operation_id'], approve=True)
    monkeypatch.setattr(files, '_save', crash)
    payload = {'project_path': project, 'scope_key': 'worker:241', 'operation_id': proposal['operation_id']}
    with pytest.raises(Crash):
        changes.run_change(payload)
    monkeypatch.setattr(files, '_save', real_save)
    result = changes.run_change(payload)
    assert result['status'] == 'succeeded' and result['progress']['completed'] == 2
    assert all(r['location_revision'] == 1 for r in locations.records(project).values())


def test_directory_merge_preview_keeps_counts_when_history_uses_summary(project):
    from pathlib import Path
    for n in range(25):
        (Path(project) / 'outputs/T013' / f'file{n}.txt').write_text('test')
    proposal = tool(project, operation='merge', path='outputs/T013', destination='outputs/T012')
    assert proposal['item_count'] == 27
    recent = files.recent_operations(project, 'project')[0]
    assert recent['item_count'] == 27 and recent['next_offset'] == 20
    page = tool(project, operation='receipt', operation_id=proposal['operation_id'], offset=20)
    assert len(page['items']) == 7


@pytest.mark.skipif(__import__('os').environ.get('TEST_FILE_CHANGE_DOCKER') != '1', reason='Opt-in disposable Docker test, no project mounts')
def test_project_shell_cannot_move_delete_or_overwrite_previous_results():
    import docker
    from backend.services.runtime.project_write_boundary import command_wrapper
    client = docker.from_env()
    container = client.containers.run('biolab-base:latest', ['sleep', '120'], detach=True, network_mode='none',
        entrypoint=[], labels={'syrbiogpt.test': 'project-file-boundary'})
    try:
        setup = container.exec_run(['python3', '-c', "from pathlib import Path; p=Path('/workspace/project_data/outputs'); (p/'previous').mkdir(parents=True,exist_ok=True); (p/'current').mkdir(); (p/'previous/report.md').write_text('original')"])
        assert setup.exit_code == 0, setup.output
        script = """import os,json
p='/workspace/project_data/outputs/previous/report.md'
result={}
for name,fn in [('write',lambda:open(p,'w')),('delete',lambda:os.unlink(p)),('move',lambda:os.rename(p,p+'.new')),('chmod',lambda:os.chmod(p,0))]:
 try: fn();result[name]='BAD'
 except OSError: result[name]='blocked'
open('/workspace/project_data/outputs/current/result.txt','w').write('new result')
print(json.dumps(result))
print(open(p).read())
"""
        import shlex
        wrapped = command_wrapper('python3 -c ' + shlex.quote(script), ['/workspace/project_data/outputs/current'])
        result = container.exec_run(['bash', '-lc', wrapped])
        assert result.exit_code == 0, result.output.decode()
        assert b'BAD' not in result.output and b'original' in result.output
        assert container.exec_run(['cat', '/workspace/project_data/outputs/current/result.txt']).output == b'new result'
    finally:
        container.remove(force=True)
