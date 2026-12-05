import json

import pytest

from backend.routes import worker_routes as routes
from backend.services.session import chat_plan_receipt_guard as guard
from backend.services.session import specialist_chat_progress_service as progress
from backend.services.biolab.worker import worker_execution_session_service as sessions
from test_plan_submission import plan as legacy_plan, context


def plan():
    from backend.services.session.plan_submission_service import COMPACT_PLAN_SCHEMA
    return {k: v for k, v in legacy_plan().items() if k in COMPACT_PLAN_SCHEMA['properties']}


def verdict(next_step='answer', claims=None):
    return json.dumps({'next_step': next_step, 'claims': claims or [], 'reason': 'test review'})


@pytest.mark.parametrize('wrapper', ['raw', 'final', 'fence'])
def test_review_accepts_only_known_json_presentation_wrappers(wrapper):
    text = verdict('submit_change')
    if wrapper == 'final':
        text = json.dumps({'final': text})
    elif wrapper == 'fence':
        text = '```json\n' + text + '\n```'
    assert guard.validate_review(text, {'receipts': []})['next_step'] == 'submit_change'


@pytest.mark.parametrize('text', [
    '{"tool":"submit_plan","args":{}}',
    '{"final":"{\\"tool\\":\\"submit_plan\\",\\"args\\":{}}"}',
    '{"next_step":[],"claims":[],"reason":"bad"}',
    verdict() + verdict(),
])
def test_review_wrappers_never_authorize_tools_or_accept_ambiguous_json(text):
    with pytest.raises(guard.ReviewFormatError):
        guard.validate_review(text, {'receipts': []})


def test_malformed_review_gets_one_read_only_format_repair(tmp_path, monkeypatch):
    reviews = []
    def stream(**kwargs):
        messages = kwargs['kwargs']['messages']
        if messages[0]['content'] == guard.REVIEW_PROMPT:
            reviews.append(1)
            assert 'tools' not in kwargs['kwargs']
            if len(reviews) == 1:
                return 'invalid review', []
            assert 'verdict format was invalid' in messages[-1]['content']
            return verdict(), []
        return 'Hello.', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('Review cannot execute tools'))
    assert run(tmp_path) == 'Hello.'
    assert len(reviews) == 2 and sessions.list_execution_sessions(str(tmp_path)) == []


def call(name, args):
    return {'id': 'call_plan', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


def run(tmp_path, provider='', **extra):
    return routes._run_worker_chat_completion(client=object(), model_name='test',
        messages=[{'role': 'user', 'content': 'Please prepare a new analysis'}],
        user_message='Please prepare a new analysis', current_folder=str(tmp_path), worker_id=239,
        worker_type='test', worker_name='Test', specialist_instance_id='spi_test',
        roster_entry_id='rw_test', gateway_context=context(), chat_run_id='chr_guard',
        provider_type=provider, **extra)


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_false_t019_claim_is_held_and_same_loop_submits_real_plan(tmp_path, monkeypatch, provider):
    model_rounds, reviews, partials = [], [], []
    def stream(**kw):
        request = kw['kwargs']
        assert kw['on_partial'] is None  # The false success cannot flash in the UI.
        if request['messages'][0]['content'] == guard.REVIEW_PROMPT:
            reviews.append(request)
            assert 'tools' not in request
            payload = json.loads(request['messages'][-1]['content'])
            assert payload['current_turn_saved_receipts'] == []
            return verdict('submit_plan', [{'kind': 'plan', 'action_id': ''}]), []
        model_rounds.append(request)
        if len(model_rounds) == 1:
            answer = '已保存 T019，等待你确认。'
            return (json.dumps({'final': answer}) if provider else answer), []
        if len(model_rounds) == 2:
            assert any('no successful task-plan save receipt' in m['content'] for m in request['messages'])
            return ((json.dumps({'tool': 'submit_plan', 'args': {'plan': plan()}}), []) if provider
                    else ('', [call('submit_plan', {'plan': plan()})]))
        # Even a wrong number after a real save is not displayed.
        answer = 'T999 已运行完成。'
        return (json.dumps({'final': answer}) if provider else answer), []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, 'dispatch_task', lambda *a, **kw: pytest.fail('Do not execute'))
    monkeypatch.setattr(routes, 'confirm_execution_action', lambda *a, **kw: pytest.fail('Do not confirm'))
    receipts = []
    answer = run(tmp_path, provider, plan_submissions=receipts, on_partial=partials.append)
    assert len(model_rounds) == 2 and len(reviews) == 1
    assert len(receipts) == 1 and receipts[0]['ok']
    assert receipts[0]['task_no'] in answer and 'T019' not in answer and 'T999' not in answer
    assert partials == [answer]
    stored = sessions.list_execution_sessions(str(tmp_path))
    assert len(stored) == 1 and len(stored[0]['actions']) == 1
    action = stored[0]['current_action']
    assert action['status'] == 'awaiting_confirmation' and not action['dispatch_id']
    graph = routes._load_plan_for_folder(str(tmp_path))
    assert len([n for n in graph['nodes'] if n.get('action_id') == action['action_id']]) == 1


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_repeated_empty_claim_is_bounded_and_never_creates_ghost_card(tmp_path, monkeypatch, provider):
    main_calls = []
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            return verdict('submit_plan', [{'kind': 'plan', 'action_id': 'act_invented'}]), []
        main_calls.append(1)
        answer = 'Task T019 saved.'
        return (json.dumps({'final': answer}) if provider else answer), []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = run(tmp_path, provider)
    assert len(main_calls) == 3 and 'cannot be confirmed' in answer and 'T019' not in answer
    assert sessions.list_execution_sessions(str(tmp_path)) == []


@pytest.mark.parametrize('case', ['invalid_json', 'exception', 'unexpected_tool', 'unmatched_claim'])
def test_review_fails_closed_without_tools_or_false_success(tmp_path, monkeypatch, case):
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] != guard.REVIEW_PROMPT:
            return 'T019 saved.', []
        if case == 'exception':
            raise RuntimeError('provider unavailable')
        if case == 'unexpected_tool':
            return '', [call('submit_plan', {'plan': plan()})]
        if case == 'unmatched_claim':
            return verdict('answer', [{'kind': 'plan', 'action_id': 'act_forged'}]), []
        return 'not JSON', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = run(tmp_path)
    assert 'cannot be confirmed' in answer and 'T019' not in answer
    assert sessions.list_execution_sessions(str(tmp_path)) == []


@pytest.mark.parametrize('text', ['你好', '先不要创建任务，只讨论方案', 'T018 为何取消？', '修改按钮怎么用？'])
def test_normal_conversation_does_not_force_submission(tmp_path, monkeypatch, text):
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            return verdict(), []
        return text, []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    assert run(tmp_path) == text
    assert sessions.list_execution_sessions(str(tmp_path)) == []


def test_rejected_submission_is_not_a_save_receipt(tmp_path, monkeypatch):
    rounds = []
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            payload = json.loads(kw['kwargs']['messages'][-1]['content'])
            assert not payload['current_turn_saved_receipts']
            return verdict('revise_answer', [{'kind': 'plan', 'action_id': 'act_fake'}]), []
        rounds.append(1)
        return ('', [call('submit_plan', {'plan': {'title': 'invalid'}})]) if len(rounds) == 1 else ('T019 saved', [])
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = run(tmp_path)
    assert 'T019' not in answer and 'cannot be confirmed' in answer
    assert sessions.list_execution_sessions(str(tmp_path)) == []
    assert progress.load(str(tmp_path), 'roster:rw_test')['receipts'][0]['result']['ok'] is False


def test_only_active_turn_receipts_count_and_injected_claims_cannot_grant_authority():
    state = {'receipts': []}
    payload = guard.review_payload([{'role':'assistant', 'content':'Earlier T019 saved'}],
        'hi', 'T019 saved', state, None)
    assert payload['current_turn_saved_receipts'] == []
    result = guard.validate_review(verdict('answer', [{'kind':'plan', 'action_id':'act_history'}]), state)
    assert result['next_step'] == 'revise_answer'
    assert guard.saved_answer(state) is None


def test_cancellation_stops_the_readonly_review(tmp_path, monkeypatch):
    from backend.services.session.specialist_chat_run_service import SpecialistChatRunAborted
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            raise SpecialistChatRunAborted('chr_guard')
        return 'T019 saved', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    with pytest.raises(SpecialistChatRunAborted):
        run(tmp_path)
    assert sessions.list_execution_sessions(str(tmp_path)) == []


def test_missing_change_draft_is_submitted_without_applying_original(tmp_path, monkeypatch):
    from test_task_bundle_service import proposal
    from test_task_planning_service import change
    from backend.services.specialist import task_planning_service as planning
    session = proposal(tmp_path)
    original = session['current_action']
    rounds = []
    def stream(**kw):
        if kw['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            return verdict('submit_change', [{'kind':'change', 'action_id':''}]), []
        rounds.append(1)
        if len(rounds) == 1:
            return '修改草案已保存', []
        if len(rounds) == 2:
            return '', [call('project_tasks', {'operation':'plan_change', 'target_action_id':original['action_id'],
                'expected_target_version':original['version'], 'proposal':{
                    'change_summary': 'Improve colors', 'execution_strategy': 'reuse',
                    'plan': change(original)['plan']}})]
        return '修改已执行', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    receipts = []
    answer = routes._run_worker_chat_completion(client=object(), model_name='test',
        messages=[{'role':'user','content':'Change this plot color'}], user_message='Change this plot color',
        current_folder=str(tmp_path), worker_id=42, worker_type='Python', worker_name='Test',
        specialist_instance_id=session['specialist_instance_id'], chat_run_id='chr_change',
        gateway_context={'task_plan_context':planning.chat_context(str(tmp_path), original['action_id'])},
        change_proposals=receipts)
    assert len(receipts) == 1 and receipts[0]['status'] == 'proposal_ready'
    assert 'Changes executed' not in answer and 'The original plan and results are unchanged' in answer
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], original['action_id']) == original


def test_known_save_preserves_structured_project_review(tmp_path, monkeypatch):
    rounds = []
    def stream(**kw):
        rounds.append(1)
        if len(rounds) == 1:
            return '', [call('submit_plan', {'plan':plan(), 'project_map_review':{'proposed_adjustments':[]}})]
        pytest.fail('A saved plan must not need a final model round')
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = run(tmp_path)
    assert 'T999' not in answer
    assert routes._extract_worker_chat_structured_payload(answer)['project_map_review'] == {'proposed_adjustments':[]}


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_saved_plan_finishes_immediately_with_progress_and_no_review(tmp_path, monkeypatch, provider):
    calls, stages, partials = [], [], []
    def stream(**kw):
        calls.append(kw)
        assert len(calls) == 1, 'No redundant final/review model call after save'
        args = {'plan':plan()}
        return (json.dumps({'tool':'submit_plan', 'args':args}), []) if provider else ('', [call('submit_plan', args)])
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    result = run(tmp_path, provider, on_progress=stages.append, on_partial=partials.append)
    assert 'Task plan saved' in result and partials == [result]
    assert [s['phase'] for s in stages] == ['thinking', 'tool', 'finishing']
    assert stages[1]['tool_name'] == 'submit_plan'


def test_concatenated_tool_objects_require_repair_before_any_execution(tmp_path, monkeypatch):
    called, requests = [], []
    first = {'tool':'read_specialist_file', 'args':{'path':'/workspace/TOOLS.md'}}
    speculative = {'tool':'submit_plan', 'args':{'plan':plan()}}
    def stream(**kw):
        requests.append(kw)
        if len(requests) == 1:
            return json.dumps(first) + '\n' + json.dumps(speculative), []
        messages = kw['kwargs']['messages']
        if len(requests) == 2:
            assert not called
            assert 'invalid_response' in messages[-1]['content']
            assert not any(m['role'] == 'assistant' for m in messages)
            return json.dumps(first), []
        assert next(m['content'] for m in messages if m['role'] == 'assistant') == json.dumps(first)
        assert any('[tool:read_specialist_file]' in m['content'] for m in messages)
        return json.dumps({'final':'Read the file.'}), []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step':'answer'})
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: called.append(kw['tool_name']) or {'ok':True})
    assert run(tmp_path, 'openai_codex_oauth') == 'Read the file.'
    assert called == ['read_specialist_file'] and len(requests) == 3


@pytest.mark.parametrize('text', [
    '{"final":"saved"}{"tool":"submit_plan","args":{}}',
    '{"tool":"submit_plan","args":"bad"}',
    '{"tool":"submit_plan","args":{}} not JSON',
    '{"final":{"tool":"submit_plan"}}',
])
def test_invalid_envelopes_are_not_repaired_into_mutations(text):
    assert routes._parse_worker_chat_json_tool_envelope(text) is None
