from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.files import task_bundle_service as bundles
from backend.services.files import task_merge_service as merges
from backend.services.files import file_change_service as changes
from backend.services.files import project_chat_file_service as files
from backend.services.files import file_location_service as locations
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.session.project_task_tool_service import project_tasks


@pytest.fixture
def pair(tmp_path, monkeypatch):
    from backend.services.biolab.worker import worker_task_runner_service as runner
    monkeypatch.setattr(runner, 'dispatch_task', lambda *a: SimpleNamespace(id='task_merge_test'))
    monkeypatch.setattr(files, '_audit', lambda *a: None)
    monkeypatch.setattr(bundles, '_event', lambda *a: None)
    monkeypatch.setattr(merges, 'publish', lambda *a: None)
    actions = []
    for number, status in [(42, 'failed'), (43, 'completed')]:
        session = sessions.propose_execution_action(str(tmp_path), worker_id=number, worker_type='Python',
            specialist_instance_id=f'spi_{number}', action={
                'execution_mode': 'tool_loop', 'title': f'Analysis {number}', 'instruction': 'Compute results',
                'specialist_plan': ['Read inputs', 'Compute and verify'], 'code_provenance': {'mode': 'self_written'},
                'inputs': [], 'expected_outputs': ['tables/result.csv'], 'completion_criteria': ['Result exists'],
            })
        action = session['current_action']
        session = sessions.confirm_execution_action(str(tmp_path), session['session_id'], action['action_id'],
            expected_action_version=action['version'], expected_action_hash=action['action_hash'])
        action = session['current_action']
        output = tmp_path / action['expected_outputs'][0]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(f'value\n{number}\n')
        sessions.record_execution_action_tool_event(str(tmp_path), session['session_id'], action['action_id'],
            phase='completed', call={'call_id': f'call_{number}', 'tool': 'read_file', 'result': 'checked'},
            execution_run_id=action['execution_run_id'])
        session = sessions.update_execution_action_status(str(tmp_path), session['session_id'], action['action_id'],
            status=status, execution_run_id=action['execution_run_id'], summary=f'Original {status}',
            output_files=[action['expected_outputs'][0]], result_digest={'goal_status': 'met' if status == 'completed' else 'not_met'})
        actions.append((session['session_id'], session['current_action']))
    return str(tmp_path), actions[0], actions[1]


def propose(pair):
    project, (_, target), (_, source) = pair
    return project_tasks(project, scope_key='worker:42', specialist_instance_id='spi_42', operation='merge',
        target_action_id=target['action_id'], source_action_id=source['action_id'],
        expected_target_version=target['version'], expected_source_version=source['version'], reason='用户请求归并中断与续作')


def run(project, row):
    decision = files.decide(project, 'worker:42', row['operation_id'], approve=True)
    assert decision['status'] == 'queued', decision
    return changes.run_change({'project_path': project, 'scope_key': 'worker:42', 'operation_id': row['operation_id']})


def test_real_merge_and_undo_preserve_history_provenance_and_acceptance(pair):
    from backend.services.files.output_bundle_service import build_output_bundle
    project, (sid, target), (source_sid, source) = pair
    root = Path(project)
    old_receipts = {p: p.read_bytes() for p in (root / '.biolab/task_bundles').glob('*/runs/*.json')}
    row = propose(pair)
    assert row['status'] == 'pending' and (root / source['task_root_dir']).exists()
    assert row['merge_preview']['source_action_id'] == source['action_id']
    result = run(project, row)
    assert result['status'] == 'succeeded', result
    assert not (root / source['task_root_dir']).exists()
    state = bundles.read_task(project, target['action_id'])
    assert state['merged_sources'][0]['action_id'] == source['action_id']
    assert state['merge_review_status'] == 'needs_review'
    assert bundles.read_task(project, source['action_id'])['merged_into_action_id'] == target['action_id']
    assert not bundles.read_task(project, source['action_id']).get('file_error')
    assert len(bundles.history(project, target['action_id'])) == 2
    original_source = bundles.history(project, target['action_id'], source['execution_run_id'])
    assert original_source['status'] == 'completed' and original_source['tool_calls']
    assert all(p.read_bytes() == data for p, data in old_receipts.items())
    located = locations.locate(project, source['output_files'][0])
    assert located['producer_action_id'] == source['action_id']
    assert located['producer_execution_run_id'] == source['execution_run_id']
    assert located['path'].startswith(target['task_root_dir'] + '/')
    assert (root / located['path']).read_text() == 'value\n43\n'
    output = build_output_bundle(project_path=project, root_path=target['task_root_dir'], action_id=target['action_id'])
    assert located['path'] in {f['path'] for f in output['files']}
    assert all('Duplicate task identity' not in e for e in bundles.reconcile(project, discover=True)['errors'])
    # Reading/adopting the source must never recreate its removed folder.
    bundles.ensure_task(project, sessions.get_execution_session(project, source_sid), source, publish_plan=True)
    assert not (root / source['task_root_dir']).exists()
    undo = project_tasks(project, scope_key='worker:42', specialist_instance_id='spi_42', operation='undo', operation_id=row['operation_id'])
    reverted = run(project, undo)
    assert reverted['status'] == 'succeeded', reverted
    assert (root / source['output_files'][0]).read_text() == 'value\n43\n'
    assert not bundles.read_task(project, source['action_id']).get('merged_into_action_id')
    assert not bundles.read_task(project, target['action_id']).get('merged_sources')
    assert all(p.read_bytes() == data for p, data in old_receipts.items())


def test_confirm_rejects_stale_file_or_task_version(pair):
    project, (_, target), (_, source) = pair
    row = propose(pair)
    (Path(project) / source['output_files'][0]).write_text('changed')
    assert files.decide(project, 'worker:42', row['operation_id'], approve=True)['status'] == 'stale'
    assert (Path(project) / source['task_root_dir']).exists()


def test_confirm_rejects_added_source_file(pair):
    project, _, (_, source) = pair
    row = propose(pair)
    (Path(project) / source['task_root_dir'] / 'new.txt').write_text('new')
    result = files.decide(project, 'worker:42', row['operation_id'], approve=True)
    assert result['status'] == 'stale' and 'New source files' in result['error']


def test_merge_stop_locks_tasks_then_resumes(pair, monkeypatch):
    project, (_, target), (_, source) = pair
    row = propose(pair)
    real = locations.relocate
    def stop_after_file(*args, **kwargs):
        real(*args, **kwargs)
        changes.control(project, 'worker:42', row['operation_id'], 'stop')
    monkeypatch.setattr(locations, 'relocate', stop_after_file)
    result = run(project, row)
    assert result['status'] == 'stopped', result
    with pytest.raises(ValueError, match='in progress'):
        changes.assert_no_change_in_progress(project, [source['task_root_dir']])
    assert not bundles.read_task(project, source['action_id']).get('merged_into_action_id')
    monkeypatch.setattr(locations, 'relocate', real)
    changes.control(project, 'worker:42', row['operation_id'], 'resume')
    done = changes.run_change({'project_path': project, 'scope_key': 'worker:42', 'operation_id': row['operation_id']})
    assert done['status'] == 'succeeded', done


def test_partial_merge_can_undo(pair, monkeypatch):
    project, _, (_, source) = pair
    row = propose(pair)
    real = locations.relocate
    def stop_after_file(*args, **kwargs):
        real(*args, **kwargs)
        changes.control(project, 'worker:42', row['operation_id'], 'stop')
    monkeypatch.setattr(locations, 'relocate', stop_after_file)
    assert run(project, row)['status'] == 'stopped'
    monkeypatch.setattr(locations, 'relocate', real)
    undo = files.project_files(project, scope_key='worker:42', specialist_instance_id='spi_42', operation='undo', operation_id=row['operation_id'])
    assert run(project, undo)['status'] == 'succeeded'
    assert (Path(project) / source['output_files'][0]).exists()


def test_newer_work_blocks_undo(pair):
    project, (_, target), (_, source) = pair
    row = propose(pair)
    assert run(project, row)['status'] == 'succeeded'
    located = locations.locate(project, source['output_files'][0])
    (Path(project) / located['path']).write_text('newer result')
    with pytest.raises(ValueError, match='newer'):
        project_tasks(project, scope_key='worker:42', specialist_instance_id='spi_42', operation='undo', operation_id=row['operation_id'])


def test_model_cannot_approve_or_choose_unregistered_ids(pair):
    project, _, _ = pair
    row = propose(pair)
    with pytest.raises(ValueError, match='UI'):
        project_tasks(project, scope_key='worker:42', specialist_instance_id='spi_42', operation='approve', operation_id=row['operation_id'])
    with pytest.raises(ValueError):
        files.decide(project, 'worker:43', row['operation_id'], approve=True)
    assert files.decide(project, 'project', row['operation_id'], approve=False)['status'] == 'cancelled'


def test_same_name_kept_and_source_cannot_reexecute(pair):
    project, (_, target), (sid, source) = pair
    for action in (target, source):
        (Path(project) / action['task_root_dir'] / 'report.md').write_text(action['action_id'])
    row = propose(pair)
    assert row['merge_preview']['conflict_count'] >= 1
    assert run(project, row)['status'] == 'succeeded'
    assert (Path(project) / target['task_root_dir'] / 'report.md').read_text() == target['action_id']
    with pytest.raises(ValueError, match='merged'):
        bundles.save_plan(project, source['action_id'], bundles.plan_from(source), 1)
    with pytest.raises(ValueError, match='merged'):
        bundles.trash(project, source['action_id'])


def test_merge_control_tool_names_cannot_be_confused_with_analysis_resume(pair, monkeypatch):
    from backend.services.session.project_task_tool_service import TOOL_SPEC, project_tasks
    operations = TOOL_SPEC['function']['parameters']['properties']['operation']['enum']
    assert 'resume_merge' in operations and 'stop_merge' in operations
    assert 'resume' not in operations and 'scan' not in operations
    project, _, _ = pair
    row = propose(pair)
    observed = []
    monkeypatch.setattr(changes, 'control', lambda *args: observed.append(args) or {'ok': True})
    for operation, expected in [('resume_merge', 'resume'), ('stop_merge', 'stop'), ('resume', 'resume')]:
        project_tasks(project, scope_key='worker:42', specialist_instance_id='spi_test', operation=operation, operation_id=row['operation_id'])
        assert observed[-1][-1] == expected


def test_shared_query_reports_alias_and_merged_history(pair):
    from backend.services.biolab.project_task_context_service import query_project_tasks
    project, (_, target), (_, source) = pair
    assert run(project, propose(pair))['status'] == 'succeeded'
    main = query_project_tasks(project, query=target['action_id'])['tasks'][0]
    alias = query_project_tasks(project, query=source['action_id'])['tasks'][0]
    assert main['merge_review_status'] == 'needs_review'
    assert len(main['execution_history']) == 2
    assert alias['merged_into_action_id'] == target['action_id']
    assert alias['output_files'] and all(p.startswith(target['task_root_dir']) for p in alias['output_files'])
    archived = query_project_tasks(project, query=target['action_id'], execution_run_id=source['execution_run_id'])['tasks'][0]
    assert archived['selected_execution_run_id'] == source['execution_run_id']


def test_running_consumer_and_symlink_rejected(pair):
    project, _, (_, source) = pair
    link = Path(project) / source['task_root_dir'] / 'escape'
    link.symlink_to('/tmp', target_is_directory=True)
    with pytest.raises(ValueError, match='Symbolic'):
        propose(pair)
    link.unlink()
    bundles.write_json(Path(project) / '.biolab/sessions/execution/consumer/session.json',
        {'actions': [{'action_id': 'act_consumer', 'status': 'running', 'inputs': [source['task_root_dir']]}]})
    with pytest.raises(ValueError, match='Active task'):
        propose(pair)


def test_metadata_commit_retry_is_idempotent(pair, monkeypatch):
    project, (_, target), (_, source) = pair
    row = propose(pair)
    monkeypatch.setattr(merges, 'publish', lambda *a: (_ for _ in ()).throw(ValueError('projection unavailable')))
    result = run(project, row)
    assert result['status'] == 'partial', result
    with pytest.raises(ValueError, match='in progress'):
        changes.assert_no_change_in_progress(project, [target['task_root_dir']])
    monkeypatch.setattr(merges, 'publish', lambda *a: None)
    changes.control(project, 'worker:42', row['operation_id'], 'resume')
    result = changes.run_change({'project_path': project, 'scope_key': 'worker:42', 'operation_id': row['operation_id']})
    assert result['status'] == 'succeeded', result
    assert len(bundles.history(project, target['action_id'])) == 2
    assert not (Path(project) / source['task_root_dir']).exists()


def test_view_has_one_task_without_faking_execution_success(pair):
    project, (sid, target), (_, source) = pair
    assert run(project, propose(pair))['status'] == 'succeeded'
    raw = sessions.get_execution_action(project, sid, target['action_id'])
    assert raw['status'] == 'failed'
    state = bundles.read_task(project, target['action_id'])
    view = merges.view_action(raw, state)
    assert view['status'] == 'needs_attention' and view['result_digest'] is None
    assert view['output_bundle']['root_path'] == target['task_root_dir']
    assert bundles.history(project, target['action_id'], target['execution_run_id'])['status'] == 'failed'


def test_task_draft_edit_blocks_approval(pair):
    project, (_, target), _ = pair
    row = propose(pair)
    state = bundles.read_task(project, target['action_id'])
    bundles.save_plan(project, target['action_id'], {**state['plan'], 'title': 'New objective'}, state['plan_version'])
    assert files.decide(project, 'worker:42', row['operation_id'], approve=True)['status'] == 'stale'


def test_cancelled_legacy_results_are_eligible_for_adoption(tmp_path):
    action = {'action_id': 'act_legacy', 'task_no': 'T012', 'status': 'cancelled', 'output_dir': 'outputs/T012'}
    assert not bundles.can_adopt_action(str(tmp_path), action)
    folder = tmp_path / action['output_dir']
    folder.mkdir(parents=True)
    (folder / 'report.md').write_text('Partial result')
    assert bundles.can_adopt_action(str(tmp_path), action)
    bundles.write_json(folder / 'task_card.json', {'action_id': 'act_other'})
    assert not bundles.can_adopt_action(str(tmp_path), action)
