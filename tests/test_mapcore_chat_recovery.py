"""Exercise the real Chat loop with legacy files left by a MapCore cutover."""

import json
from pathlib import Path

import pytest
from test_mapcore_planning_adapters import live, store

from backend.services.files import task_bundle_service as bundles
from backend.services.mapcore.binding import MapCoreAuthorityError
from backend.services.session import specialist_chat_progress_service as progress


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_chat_plan_edit_saves_directly_and_finishes_without_extra_model_round(live, monkeypatch, provider):
    from backend.routes import worker_routes as routes
    from test_mapcore_task_commands import create
    root, tasks = live
    initial = create(tasks, inputs=[])
    args = {'operation':'plan_change', 'target_action_id':initial['action_id'], 'expected_target_version':1,
            'proposal':{'plan':{'title':'Requested color update',
                                'specialist_plan':['Use the requested palette'], 'inputs':[]}}}
    requests = []
    def stream(**kwargs):
        requests.append(kwargs)
        assert len(requests) == 1, 'A durable edit receipt must finish the turn immediately'
        if provider:
            return json.dumps({'tool':'project_tasks', 'args':args}), []
        return '', [{'id':'edit1','type':'function','function':{'name':'project_tasks','arguments':json.dumps(args)}}]
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    receipts = []
    answer = routes._run_worker_chat_completion(client=object(), model_name='test',
        messages=[{'role':'user','content':'Change the colors in this task'}], user_message='Change the colors in this task',
        current_folder=root, worker_id=1, worker_type='analysis', worker_name='Robin',
        specialist_instance_id='robin', roster_entry_id='r1', provider_type=provider,
        chat_run_id='edit-chat', gateway_context={'binding_decision':{'session_id':'chat-robin'}},
        change_proposals=receipts)
    assert len(receipts) == 1 and receipts[0]['status'] == 'plan_saved'
    assert 'Task Plan updated: T001 · v1' in answer
    assert 'select Run' in answer and 'Review changes' not in answer and 'adopting' not in answer
    assert tasks.current(initial['action_id'])[1]['title'] == 'Requested color update'
    assert tasks.store.list_entities('p1', entity_type='execution_run')['items'] == []


def legacy_receipt(root):
    path = Path(root) / '.biolab/session_engine/project_file_ops/old/operation.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        'operation_id': 'old', 'operation': 'move', 'scope_key': 'roster:r1',
        'path': 'old.txt', 'destination': 'new.txt', 'status': 'succeeded',
    }), encoding='utf-8')
    return path


def test_new_mapcore_chat_does_not_recover_fenced_legacy_file_receipts(live):
    root, _ = live
    path = legacy_receipt(root)
    before = path.read_bytes()
    assert progress.context(root, 'roster:r1') == ''
    assert path.read_bytes() == before
    # Fixing Chat must not disable the fence or revive legacy authority.
    with pytest.raises(MapCoreAuthorityError):
        bundles.read_json(path)


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
@pytest.mark.parametrize('plain_answer', [False, True])
def test_real_chat_loop_reaches_provider_after_cutover(live, monkeypatch, provider, plain_answer):
    from backend.routes import worker_routes as routes

    root, _ = live
    legacy_receipt(root)
    requests = []

    def stream(**kwargs):
        requests.append(kwargs['kwargs'])
        if len(requests) == 1:
            return (json.dumps({'final': 'Hello.'}) if provider and not plain_answer else 'Hello.'), []
        # The real receipt reviewer also uses the provider transport.
        return json.dumps({'next_step': 'answer', 'claims': [], 'reason': 'A greeting.'}), []

    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = routes._run_worker_chat_completion(
        client=object(), model_name='test',
        messages=[{'role': 'system', 'content': 'Test'}, {'role': 'user', 'content': 'hi'}],
        current_folder=root, worker_id=239, worker_name='Robin', worker_type='test',
        roster_entry_id='r1', specialist_instance_id='robin', user_message='hi',
        provider_type=provider,
    )
    assert answer == 'Hello.'
    assert len(requests) == 2
    assert not progress.load(root, 'roster:r1')  # A greeting is not a tool receipt.


def test_plain_reply_cannot_bypass_plan_save_receipt_guard(live, monkeypatch):
    from backend.routes import worker_routes as routes

    root, _ = live
    requests = []

    def stream(**kwargs):
        requests.append(kwargs['kwargs'])
        if len(requests) == 1:
            return 'I saved the new plan T099.', []
        return json.dumps({'next_step': 'submit_plan', 'claims': [],
                           'reason': 'No successful save receipt exists.'}), []

    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    # No submission tool is offered: the model must report the missing receipt,
    # not assert success and not gain a mutation route from prose.
    monkeypatch.setattr(routes, '_worker_chat_control_tools', lambda *a: [])
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('Prose is not a tool'))
    answer = routes._run_worker_chat_completion(
        client=object(), model_name='test', provider_type='openai_codex_oauth',
        messages=[{'role': 'user', 'content': 'Prepare a task plan'}],
        current_folder=root, worker_id=239, worker_name='Robin', worker_type='test',
        roster_entry_id='r1', user_message='Prepare a task plan',
    )
    assert 'No verifiable receipt' in answer
    assert 'I saved' not in answer
    assert len(requests) == 2


@pytest.mark.parametrize('invalid', [
    '{"tool":"submit_plan","args":',
    '{"tool":"submit_plan","args":{},"final":"Saved"}',
    '```json\n{"tool":"submit_plan","args":{}}\n```',
])
def test_invalid_tool_output_is_repaired_not_executed_or_shown(live, monkeypatch, invalid):
    from backend.routes import worker_routes as routes

    root, _ = live
    requests = []

    def stream(**kwargs):
        requests.append(kwargs['kwargs'])
        if len(requests) == 1:
            return invalid, []
        if len(requests) == 2:
            assert 'did not follow the JSON Tool Call protocol' in str(kwargs['kwargs']['messages'])
            return '{"final":"No operation was executed."}', []
        return json.dumps({'next_step': 'answer', 'claims': [], 'reason': 'No save claim.'}), []

    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('Invalid tool executed'))
    answer = routes._run_worker_chat_completion(
        client=object(), model_name='test', provider_type='openai_codex_oauth',
        messages=[{'role': 'user', 'content': 'hi'}], current_folder=root,
        worker_id=239, worker_name='Robin', worker_type='test', roster_entry_id='r1',
        user_message='hi',
    )
    assert answer == 'No operation was executed.'
    assert len(requests) == 3


def test_mapcore_chat_recovers_sql_progress_without_legacy_fallback(live):
    root, _ = live
    legacy_receipt(root)
    state = progress.new_state('Read report', 'chr_previous')
    progress.start_call(root, 'roster:r1', state, 'project_files', {
        'operation': 'read', 'path': 'report.md',
    })
    progress.finish_call(root, 'roster:r1', state, {
        'ok': True, 'content': 'Verified result', 'next_offset': 12000,
    })
    progress.finish(root, 'roster:r1', state, 'paused', 'Read incomplete')
    assert state['progress_id'] in progress.context(root, 'roster:r1')
    assert progress.context(root, 'roster:other') == ''
    assert progress.read_receipt(root, 'roster:r1', index=0)['receipt']['result']['content'] == 'Verified result'


def test_internal_chat_failure_does_not_blame_provider_or_expose_exception():
    from backend.routes.worker_routes import _worker_chat_failure_message

    reply = _worker_chat_failure_message(MapCoreAuthorityError('private database details'))
    assert 'internal project-state error' in reply
    assert 'private database details' not in reply
    reply = _worker_chat_failure_message(RuntimeError('private connection details'))
    assert 'Settings' not in reply and 'private connection details' not in reply


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_missing_edit_receipt_repairs_to_compact_plan_and_reads_exact_version(live, monkeypatch, provider):
    from backend.routes import worker_routes as routes
    from backend.services.session import chat_plan_receipt_guard as guard
    from test_task_unit_publication import new_unit, reviewed, publish, complete
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, previous_run, _, ids = reviewed(live, initial)
    publish(files, previous_run['action_id'], previous_run['execution_run_id'])
    complete(runtime, previous_run, ids)
    aid = initial['action_id']
    state, old_action = tasks.current(aid)
    previous_file = Path(root) / state['root_dir'] / 'report.md'
    original_bytes = previous_file.read_bytes()
    main_calls, reviews, partials, receipts = [], [], [], []

    def emit(name, args):
        if provider:
            return json.dumps({'tool': name, 'args': args}), []
        return '', [{'id': 'edit_' + str(len(main_calls)), 'type': 'function',
                     'function': {'name': name, 'arguments': json.dumps(args)}}]

    def stream(**kwargs):
        messages = kwargs['kwargs']['messages']
        if messages[0]['content'] == guard.REVIEW_PROMPT:
            reviews.append(1)
            assert 'tools' not in kwargs['kwargs']
            return json.dumps({'next_step': 'submit_change', 'claims': [], 'reason': 'No edit receipt.'}), []
        main_calls.append(1)
        if len(main_calls) == 1:
            return (json.dumps({'final': 'The new colors are ready.'}) if provider
                    else 'The new colors are ready.'), []
        if len(main_calls) == 2:
            repair = next(m['content'] for m in reversed(messages)
                          if m['role'] in {'system', 'developer'} and 'Your previous answer has NOT been shown' in m['content'])
            assert 'proposal.plan with title, specialist_plan and inputs' in repair
            assert 'with change_summary, execution_strategy and only changed fields' not in repair
            assert 'expected_action_version' in repair and 'Latest requested change' in repair
            assert 'change the palette' in repair
            return emit('project_tasks', {'operation': 'read_plan', 'target_action_id': aid})
        assert len(main_calls) == 3
        assert 'expected_action_version' in str(messages)
        read_result = progress.load(root, 'roster:r1')['receipts'][-1]['result']
        assert read_result['expected_action_version'] == old_action['version']
        return emit('project_tasks', {'operation': 'plan_change', 'target_action_id': aid,
            'expected_target_version': read_result['expected_action_version'], 'proposal': {'plan': {
                'title': 'Change only the palette', 'specialist_plan': ['Reuse results and change the plot palette'],
                'inputs': [state['root_dir'] + '/report.md']}}})

    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, 'dispatch_task', lambda *a, **kw: pytest.fail('Saving is not execution'))
    answer = routes._run_worker_chat_completion(client=object(), model_name='test',
        current_folder=root, worker_id=1, worker_type='analysis', worker_name='Robin',
        specialist_instance_id='robin', roster_entry_id='r1', provider_type=provider,
        user_message='Please modify this task: change the palette',
        messages=[{'role': 'user', 'content': 'Please modify this task: change the palette'}],
        chat_run_id='edit-repair', gateway_context={'binding_decision': {'session_id': 'chat-robin'}},
        change_proposals=receipts, on_partial=partials.append)
    assert len(main_calls) == 3 and len(reviews) == 1
    assert len(receipts) == 1 and receipts[0]['status'] == 'plan_saved'
    assert receipts[0]['delivery_version'] == 2
    assert 'Task Plan updated' in answer and 'Review changes' not in answer
    assert partials == [answer], 'A promise must not flash as a saved update'
    assert tasks.current(aid)[1]['status'] == 'awaiting_confirmation'
    assert previous_file.read_bytes() == original_bytes
    assert len(tasks.store.list_entities('p1', entity_type='execution_run')['items']) == 1


def test_zero_tool_submission_failure_has_diagnostic_without_losing_old_progress(live, monkeypatch):
    from backend.routes import worker_routes as routes
    from backend.services.session import chat_plan_receipt_guard as guard
    root, _ = live
    old = progress.new_state('Read old output', 'chr_old')
    progress.start_call(root, 'roster:r1', old, 'project_files', {'operation': 'read', 'path': 'report.md'})
    progress.finish_call(root, 'roster:r1', old, {'ok': True, 'content': 'Existing evidence'})
    progress.finish(root, 'roster:r1', old, 'answered', 'Read complete')
    diagnostics, main_calls = [], []

    def stream(**kwargs):
        if kwargs['kwargs']['messages'][0]['content'] == guard.REVIEW_PROMPT:
            return json.dumps({'next_step': 'submit_change', 'claims': [], 'reason': 'Authorized edit not submitted.'}), []
        main_calls.append(1)
        return '{"final":"I will change the palette."}', []

    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('No tool was returned'))
    answer = routes._run_worker_chat_completion(client=object(), model_name='test',
        current_folder=root, worker_id=1, worker_type='analysis', worker_name='Robin',
        specialist_instance_id='robin', roster_entry_id='r1', provider_type='openai_codex_oauth',
        user_message='Please change the palette', messages=[{'role': 'user', 'content': 'Please change the palette'}],
        chat_run_id='edit-no-call', planning_diagnostics=diagnostics)
    assert len(main_calls) == 3 and len(diagnostics) == 1
    assert diagnostics[0]['code'] == 'submission_not_called'
    assert diagnostics[0]['tool_calls'] == 0 and diagnostics[0]['repair_attempts'] == 2
    assert len(diagnostics[0]['review_trace']) == 3
    assert diagnostics[0]['review_trace'][0]['candidate_preview'] == 'I will change the palette.'
    assert 'did not call the plan-saving tool' in answer
    assert progress.load(root, 'roster:r1')['progress_id'] == old['progress_id']
    from backend.services.session.specialist_chat_run_service import SpecialistChatRunService
    service = SpecialistChatRunService(max_workers=1)
    chat = service.create(root, conversation_id='robin', worker_type='analysis')
    service.mark_running(root, chat['run_id'])
    service.complete(root, chat['run_id'], result={'content': answer, 'task_plan_diagnostic': diagnostics[0]})
    assert service.get(root, chat['run_id'])['result']['task_plan_diagnostic']['code'] == 'submission_not_called'


def test_continue_after_completed_task_repairs_format_and_ack_into_real_submission(live, monkeypatch):
    """Replay the reported failure, including the protocol-only acknowledgement."""
    from backend.routes import worker_routes as routes
    from backend.services.session import chat_plan_receipt_guard as guard
    from backend.services.shared.openai_codex_oauth_service import _messages_to_codex_payload
    from test_task_unit_publication import new_unit, reviewed, publish, complete
    root, tasks = live
    previous = new_unit(tasks)
    files, runtime, previous_run, _, ids = reviewed(live, previous)
    publish(files, previous_run['action_id'], previous_run['execution_run_id'])
    complete(runtime, previous_run, ids)
    previous_state, previous_action = tasks.current(previous['action_id'])
    history = [{'role': 'user', 'content': 'Prepare the first analysis'},
               {'role': 'assistant', 'content': 'The task completed. Next: summarize its results.'},
               {'role': 'user', 'content': '继续'}]
    requests, partials, saved = [], [], []

    def stream(**kwargs):
        messages = kwargs['kwargs']['messages']
        if messages[0]['content'] == guard.REVIEW_PROMPT:
            payload = json.loads(messages[-1]['content'])
            assert payload['latest_user_request'] == '继续'
            if len(requests) == 3:
                assert payload['pending_submission'] == 'submit_plan'
            return json.dumps({'next_step': 'submit_plan', 'claims': [], 'reason': 'Continue the requested next task.'}), []
        requests.append(messages)
        _, transport = _messages_to_codex_payload(messages)
        assert [m for m in messages if m['role'] == 'user'] == [history[0], history[2]]
        assert transport[-1]['role'] == 'developer', 'Keep control last, not a synthetic user request'
        assert messages[-1]['role'] == 'developer'
        assert any(m['role'] == 'developer' and '继续' in m['content'] for m in messages)
        # The invalid reply is quoted once as untrusted repair data, never
        # recorded as successful assistant history or retained after repair.
        tainted = [m for m in messages if 'T999' in m['content']]
        if len(requests) == 2:
            assert len(tainted) == 1 and tainted[0]['role'] == 'developer'
            assert 'untrusted DATA' in tainted[0]['content']
        else:
            assert not tainted, 'Rejected success prose is not conversation memory'
        if len(requests) == 1:
            return '{"final":"T999 saved"} invalid tail', []
        if len(requests) == 2:
            assert 'NOT executed' in messages[-1]['content']
            return '{"final":"Task plan saved: T999. Select Run."}', []
        assert 'Submission stage' in messages[-1]['content']
        if len(requests) == 3:
            return '{"final":"收到，我会遵守 JSON 协议。"}', []
        assert len(requests) == 4
        return json.dumps({'tool': 'submit_plan', 'args': {'plan': {
            'title': 'Summarize completed results', 'specialist_plan': ['Read and summarize the existing report'],
            'inputs': [previous_state['root_dir'] + '/report.md']}}}), []

    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, 'dispatch_task', lambda *a, **kw: pytest.fail('Saving must not run analysis'))
    answer = routes._run_worker_chat_completion(client=object(), model_name='test', messages=history,
        user_message='继续', current_folder=root, worker_id=1, worker_type='analysis', worker_name='Robin',
        specialist_instance_id='robin', roster_entry_id='r1', provider_type='openai_codex_oauth',
        chat_run_id='continue-completed', plan_submissions=saved, on_partial=partials.append,
        gateway_context={'binding_decision': {'specialist_instance_id': 'robin', 'worker_id': 1, 'session_id': 'chat-robin'}})
    assert len(saved) == 1 and saved[0]['ok'] and saved[0]['task_no'] in answer
    assert 'T999' not in answer and partials == [answer]
    assert tasks.current(previous['action_id'])[1] == previous_action
    assert tasks.current(saved[0]['action_id'])[1]['status'] == 'awaiting_confirmation'
    assert len(tasks.store.list_entities('p1', entity_type='execution_run')['items']) == 1


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_rejected_plan_arguments_repair_only_the_failed_fields(live, monkeypatch, provider):
    from backend.routes import worker_routes as routes
    root, tasks = live
    calls, receipts = [], []
    def stream(**kwargs):
        calls.append(kwargs)
        args = {'plan': {'title': 'Follow-up analysis'}}
        if len(calls) == 2:
            control = kwargs['kwargs']['messages'][-1]['content']
            assert 'Latest save result' in control and 'specialist_plan' in control
            assert 'Correct only the failed arguments' in control
            args['plan'].update(specialist_plan=['Summarize results'], inputs=[])
        assert len(calls) <= 2
        if provider:
            return json.dumps({'tool': 'submit_plan', 'args': args}), []
        return '', [{'id': 'save', 'function': {'name': 'submit_plan', 'arguments': json.dumps(args)}}]
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = routes._run_worker_chat_completion(client=object(), model_name='test',
        messages=[{'role': 'user', 'content': 'Prepare follow-up analysis'}], user_message='Prepare follow-up analysis',
        current_folder=root, worker_id=1, worker_type='analysis', worker_name='Robin', specialist_instance_id='robin',
        roster_entry_id='r1', provider_type=provider, chat_run_id='invalid-then-corrected', plan_submissions=receipts,
        gateway_context={'binding_decision': {'specialist_instance_id': 'robin', 'worker_id': 1, 'session_id': 'chat-robin'}})
    assert len(receipts) == 2 and not receipts[0]['ok'] and receipts[1]['ok']
    assert 'Task plan saved' in answer and len(tasks.store.list_entities('p1', entity_type='task')['items']) == 1
    assert tasks.store.list_entities('p1', entity_type='execution_run')['items'] == []


@pytest.mark.parametrize('committed', [False, True])
def test_uncertain_plan_save_reads_durable_receipt_without_replaying(live, monkeypatch, committed):
    from backend.routes import worker_routes as routes
    root, tasks = live
    original = routes._execute_worker_tool
    executed, requests, diagnostics = [], [], []
    def execute(**kwargs):
        executed.append(kwargs)
        if committed:
            original(**kwargs)
        raise RuntimeError('Response lost after storage operation')
    def stream(**kwargs):
        requests.append(kwargs)
        assert len(requests) == 1, 'Do not ask the model to replay an uncertain mutation'
        return json.dumps({'tool': 'submit_plan', 'args': {'plan': {
            'title': 'Follow-up', 'specialist_plan': ['Summarize results'], 'inputs': []}}}), []
    monkeypatch.setattr(routes, '_execute_worker_tool', execute)
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    answer = routes._run_worker_chat_completion(client=object(), model_name='test',
        messages=[{'role': 'user', 'content': 'Prepare a follow-up plan'}], user_message='Prepare a follow-up plan',
        current_folder=root, worker_id=1, worker_type='analysis', worker_name='Robin', specialist_instance_id='robin',
        roster_entry_id='r1', provider_type='openai_codex_oauth', chat_run_id='lost-receipt', planning_diagnostics=diagnostics,
        gateway_context={'binding_decision': {'specialist_instance_id': 'robin', 'worker_id': 1, 'session_id': 'chat-robin'}})
    assert len(executed) == 1
    assert len(tasks.store.list_entities('p1', entity_type='task')['items']) == int(committed)
    assert tasks.store.list_entities('p1', entity_type='execution_run')['items'] == []
    if committed:
        assert 'Task plan saved' in answer and diagnostics == []
        assert progress.load(root, 'roster:r1')['receipts'][0]['result']['receipt_recovered']
    else:
        assert 'could not be verified' in answer and diagnostics[0]['code'] == 'submission_unverified'
