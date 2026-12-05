"""Regress discarded-draft recovery through the real shared tool handler."""
import json
from copy import deepcopy

import pytest

from backend.routes import worker_routes as routes
from backend.services.session import specialist_chat_progress_service as progress
from backend.services.session import chat_plan_receipt_guard as guard
from backend.services.specialist import task_planning_service as planning
from backend.services.files import task_bundle_service as bundles
from backend.services.biolab.worker import worker_execution_session_service as sessions
from test_task_bundle_service import proposal
from test_task_planning_service import change
from backend.services.session.project_task_tool_service import project_tasks


SCOPE = 'worker:42'


def seed(project):
    session = proposal(project)
    action = session['current_action']
    old = progress.new_state('Change T001 to ggsci colors', 'chr_previous')
    value = {'change_summary': 'Use ggsci colors; annotations stay unchanged',
             'execution_strategy': 'reuse', 'plan': change(action)['plan']}
    args = {'operation': 'plan_change', 'target_action_id': action['action_id'],
            'expected_target_version': action['version'], 'proposal': value}
    progress.start_call(str(project), SCOPE, old, 'project_tasks', args)
    saved = planning.submit_proposal(str(project), action['action_id'],
        specialist_instance_id=session['specialist_instance_id'], expected_version=action['version'],
        proposal=value, chat_run_id='chr_previous')
    progress.finish_call(str(project), SCOPE, old, saved)
    progress.finish(str(project), SCOPE, old, 'answered', 'Old draft saved, ready for approval')
    return session, old, saved, args


def snapshot(project):
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in project.rglob('*') if p.is_file()}


def review(next_step='answer', claims=None):
    return json.dumps({'next_step': next_step, 'claims': claims or [], 'reason': 'Review latest request and current state'})


def tool(name, args, provider):
    if provider:
        return json.dumps({'tool': name, 'args': args}), []
    # A new plan save cannot reuse the earlier progress-read call ID. The host
    # correctly refuses an existing ID with different arguments.
    return '', [{'id': 'call_' + name, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]


def final(text, provider):
    return (json.dumps({'final': text}) if provider else text), []


def run(project, session, message, provider='', **kwargs):
    return routes._run_worker_chat_completion(client=object(), model_name='test',
        current_folder=str(project), worker_id=42, worker_name='Robin', worker_type='Python',
        specialist_instance_id=session['specialist_instance_id'], chat_run_id='chr_recovery',
        user_message=message, messages=[{'role': 'user', 'content': message}], provider_type=provider, **kwargs)


def test_recovered_receipt_and_context_revalidate_discarded_draft_without_writes(tmp_path):
    session, old, saved, _ = seed(tmp_path)
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    before = snapshot(tmp_path)
    result = progress.read_receipt(str(tmp_path), SCOPE, old['progress_id'])
    current = result['current_plan_states'][0]
    assert current['status'] == 'discarded' and current['can_apply'] is False
    assert current['proposal_id'] == saved['planning_run_id'] and 'NEW proposal' in current['next_step']
    assert result['receipt']['result']['status'] == 'proposal_ready', 'Do not rewrite historical facts'
    text = progress.context(str(tmp_path), SCOPE)
    assert 'discarded' in text and 'Old draft saved, ready for approval' not in text
    assert guard.saved_answer({'receipts': [{'tool': 'read_chat_progress', 'status': 'returned', 'result': result}]}) is None
    assert snapshot(tmp_path) == before
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], saved['action_id']) == session['current_action']


@pytest.mark.parametrize('status', ['ready', 'stale', 'superseded', 'applied', 'missing', 'deleted'])
def test_current_states_do_not_promote_outdated_receipts(tmp_path, status):
    session, old, saved, args = seed(tmp_path)
    aid, pid = saved['action_id'], saved['planning_run_id']
    if status == 'stale':
        proposal(tmp_path, title='Concurrent change', replacement=session['current_action'])
    elif status == 'superseded':
        value = deepcopy(args['proposal'])
        value['change_summary'] = 'Use another palette'
        planning.submit_proposal(str(tmp_path), aid, specialist_instance_id=session['specialist_instance_id'],
            expected_version=session['current_action']['version'], proposal=value)
    elif status == 'applied':
        # A recorded adopted draft remains historical, never permission to run.
        path = planning._draft_path(str(tmp_path), aid, pid)
        bundles.write_json(path, {**bundles.read_json(path), 'status': 'applied'})
    elif status == 'missing':
        planning._draft_path(str(tmp_path), aid, pid).unlink()
    elif status == 'deleted':
        path = bundles._state_path(str(tmp_path), aid)
        bundles.write_json(path, {**bundles.read_json(path), 'deleted': True})
    before = snapshot(tmp_path)
    current = progress.read_receipt(str(tmp_path), SCOPE, old['progress_id'])['current_plan_states'][0]
    assert current['status'] == status
    assert current['can_apply'] is (status == 'ready')
    assert current['execution_authorized'] is False
    assert snapshot(tmp_path) == before


def test_nested_progress_reads_recheck_live_state_and_remain_scope_isolated(tmp_path):
    _, old, saved, _ = seed(tmp_path)
    for _ in range(12):
        next_state = progress.new_state('Check old draft', 'chr_read')
        result = progress.read_receipt(str(tmp_path), SCOPE, old['progress_id'])
        progress.start_call(str(tmp_path), SCOPE, next_state, 'read_chat_progress', {'progress_id': old['progress_id'], 'index': 0})
        progress.finish_call(str(tmp_path), SCOPE, next_state, result)
        progress.finish(str(tmp_path), SCOPE, next_state, 'answered', 'Existing draft ready')
        old = next_state
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    before = snapshot(tmp_path)
    assert '"status": "discarded"' in progress.context(str(tmp_path), SCOPE)
    assert progress.read_receipt(str(tmp_path), SCOPE, old['progress_id'])['current_plan_states'][0]['status'] == 'discarded'
    assert progress.read_receipt(str(tmp_path), 'worker:other', old['progress_id'])['current_plan_states'] == []
    assert snapshot(tmp_path) == before


def test_legacy_recovery_pointer_without_status_annotation_is_revalidated(tmp_path):
    _, old, saved, _ = seed(tmp_path)
    read = progress.new_state('Read progress', 'chr_legacy')
    progress.start_call(str(tmp_path), SCOPE, read, 'read_chat_progress', {'progress_id': old['progress_id'], 'index': 0})
    progress.finish_call(str(tmp_path), SCOPE, read, {'ok': True, 'chat_progress_result': True,
        'status': 'answered', 'progress_id': old['progress_id'], 'index': 0, 'total': 1})
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    before = snapshot(tmp_path)
    assert progress.read_receipt(str(tmp_path), SCOPE, read['progress_id'])['current_plan_states'][0]['status'] == 'discarded'
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_existing_newer_ready_draft_is_not_duplicated(tmp_path, monkeypatch, provider):
    session, old, saved, args = seed(tmp_path)
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    new = planning.submit_proposal(str(tmp_path), saved['action_id'],
        specialist_instance_id=session['specialist_instance_id'], expected_version=session['current_action']['version'],
        proposal=args['proposal'])
    current = progress.current_plan_states(str(tmp_path), SCOPE, old)[0]
    assert current['status'] == 'discarded'
    assert current['latest_proposal_id'] == new['planning_run_id'] and current['latest_proposal_status'] == 'ready'
    before = snapshot(tmp_path / '.biolab/task_bundles')
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            payload = json.loads(kw['kwargs']['messages'][-1]['content'])
            assert payload['current_plan_states'][0]['latest_proposal_status'] == 'ready'
            return review(), []
        return final('已有更新的有效草案，请在原卡查看。', provider)
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('No duplicate submission'))
    assert run(tmp_path, session, 'Please use ggsci colors', provider) == '已有更新的有效草案，请在原卡查看。'
    assert snapshot(tmp_path / '.biolab/task_bundles') == before


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_discard_then_renew_request_submits_new_draft_in_same_loop(tmp_path, monkeypatch, provider):
    session, old, saved, args = seed(tmp_path)
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    main_calls, reviews, partials = [], [], []
    def stream(**kw):
        messages = kw['kwargs']['messages']
        if messages[0]['content'] == guard.REVIEW_PROMPT:
            payload = json.loads(messages[-1]['content'])
            assert payload['current_turn_saved_receipts'] == []
            assert payload['current_plan_states'][0]['status'] == 'discarded'
            reviews.append(1)
            return review('submit_change', [{'kind': 'change', 'action_id': saved['action_id']}]), []
        main_calls.append(1)
        if len(main_calls) == 1:
            assert '"status": "discarded"' in str(messages)
            return tool('read_chat_progress', {'progress_id': old['progress_id'], 'index': 0}, provider)
        if len(main_calls) == 2:
            assert 'current_plan_states' in str(messages)
            return final('The old modification draft is already ready; approve it.', provider)
        assert len(main_calls) == 3
        assert 'submit a fresh draft' in str(messages)
        return tool('project_tasks', args, provider)
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, 'dispatch_task', lambda *a, **kw: pytest.fail('No analysis execution'))
    receipts = []
    answer = run(tmp_path, session, 'Please change T001 to ggsci colors again', provider,
                 change_proposals=receipts, on_partial=partials.append)
    assert len(main_calls) == 3 and len(reviews) == 1 and len(receipts) == 1
    assert receipts[0]['planning_run_id'] != saved['planning_run_id']
    assert 'Change proposal saved' in answer and 'paused' not in answer
    assert partials == [answer], 'Do not flash the unsupported old-draft claim'
    assert bundles.read_json(planning._draft_path(str(tmp_path), saved['action_id'], saved['planning_run_id']))['status'] == 'discarded'
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], saved['action_id']) == session['current_action']


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_wrong_historical_claim_gets_corrected_without_forcing_new_plan(tmp_path, monkeypatch, provider):
    session, old, saved, _ = seed(tmp_path)
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    main_calls, checks = [], []
    before = snapshot(tmp_path / '.biolab/task_bundles')
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            checks.append(1)
            return review('revise_answer' if len(checks) == 1 else 'answer'), []
        main_calls.append(1)
        if len(main_calls) == 1:
            return final('Your old draft is ready to approve', provider)
        assert 'Only if the LATEST user requests' in str(kw['kwargs']['messages'])
        return final('旧草案已放弃，当前没有可采用的修改草案。', provider)
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('Status question must not mutate'))
    answer = run(tmp_path, session, 'Is the draft I discarded still there? Do not recreate it.', provider)
    assert answer == '旧草案已放弃，当前没有可采用的修改草案。'
    assert snapshot(tmp_path / '.biolab/task_bundles') == before


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_guard_failure_after_read_is_needs_attention_not_pause(tmp_path, monkeypatch, provider):
    session, old, saved, _ = seed(tmp_path)
    planning.discard(str(tmp_path), saved['action_id'], saved['planning_run_id'])
    main_calls = []
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            return 'invalid review JSON', []
        main_calls.append(1)
        return (tool('read_chat_progress', {'progress_id': old['progress_id'], 'index': 0}, provider)
                if len(main_calls) == 1 else final('Old draft ready', provider))
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = run(tmp_path, session, 'Please change the colors again', provider)
    assert 'was discarded' in answer and 'paused' not in answer
    assert 'No successful receipt confirms a new proposal or file change' in answer
    assert progress.load(str(tmp_path), SCOPE)['status'] == 'needs_attention'
    assert len(bundles.read_json(bundles._state_path(str(tmp_path), saved['action_id']))['runs']) == 0


def test_pause_language_requires_an_actual_pause():
    state = {'receipts': [{'tool': 'project_files', 'args': {'operation': 'read'}, 'status': 'returned', 'result': {'ok': True}}]}
    assert 'paused' not in progress.fallback(state)
    assert 'Tool processing is paused' in progress.fallback(state, paused=True)
    state['receipts'][0].update(tool='quick_exec', args={'code': 'write data'})
    assert 'Only query receipts' not in progress.fallback(state)


def test_complete_current_plan_is_not_cut_into_invalid_json(tmp_path):
    session = proposal(tmp_path, instruction='Inspect all figures carefully. ' * 220)
    action = session['current_action']
    result = project_tasks(str(tmp_path), scope_key=SCOPE,
        specialist_instance_id=session['specialist_instance_id'], operation='read_plan', target_action_id=action['action_id'])
    serialized = routes._serialize_worker_tool_result(result)
    assert len(serialized) > 4000 and json.loads(serialized) == result
    assert result['plan']['instruction'] == action['instruction']
