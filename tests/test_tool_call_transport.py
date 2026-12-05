import json
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.services.shared import openai_codex_oauth_service as oauth
from backend.services.shared.responses_tool_transport import (
    parse_stream, parse_response, ResponseNeedsContinuation, ResponseContinuationExhausted,
)
from backend.services.shared.tool_call_protocol import (
    ToolProtocolError, parse_envelope, validate_call, diagnostic, repair_message,
)
from backend.services.biolab.worker import worker_agent_loop_service as agent
from backend.routes import worker_routes as chat


def message(text, phase='final_answer', identity='m1'):
    return {'type': 'message', 'id': identity, 'role': 'assistant', 'status': 'completed',
            'phase': phase, 'content': [{'type': 'output_text', 'text': text}]}


def function(name='list_dir', args='{}', identity='call1'):
    return {'type': 'function_call', 'id': 'fc_' + identity, 'call_id': identity,
            'status': 'completed', 'name': name, 'arguments': args}


def response(*items, status='completed'):
    return {'id': 'resp_test', 'status': status, 'output': list(items)}


class Stream:
    status_code = 200
    def __init__(self, events): self.events = events
    def iter_lines(self, **kwargs):
        for event in self.events:
            yield 'data: ' + json.dumps(event)
    def close(self): pass


def stream(*items):
    return Stream([{'type': 'response.completed', 'response': response(*items)}])


def test_stream_uses_complete_item_identity_not_interleaved_or_replayed_deltas():
    events = [
        {'type': 'response.output_text.delta', 'item_id': 'commentary', 'delta': 'not a command'},
        {'type': 'response.output_text.delta', 'item_id': 'final', 'delta': '{truncated'},
        {'type': 'response.output_text.delta', 'item_id': 'final', 'delta': '{truncated'},
        {'type': 'response.completed', 'response': response(
            message('{"tool":"write_file","args":{}}', 'commentary', 'commentary'),
            message('{"final":"done"}', identity='final'))},
    ]
    deltas = []
    result = parse_stream(Stream(events), on_text_delta=lambda *v: deltas.append(v))
    assert result.text == '{"final":"done"}' and not result.tool_calls
    assert len(deltas) == 1 and 'truncated' not in str(deltas)
    assert len(result.output) == 2
    assert 'write_file' not in json.dumps(result.diagnostic)


@pytest.mark.parametrize('events', [
    [{'type': 'response.output_item.done', 'item': function()}],
    [{'type': 'response.output_text.delta', 'delta': '{"tool":"write_file","args":{}}'}],
    [{'type': 'response.incomplete', 'response': response(function(), status='incomplete')}],
    [{'type': 'response.failed', 'response': response(function(), status='failed')}],
    [{'type': 'response.completed', 'response': response(function(args='{'), status='incomplete')}],
])
def test_incomplete_stream_never_produces_an_executable_call(events):
    with pytest.raises(ToolProtocolError): parse_stream(Stream(events))


@pytest.mark.parametrize('items', [
    [message('a'), message('b', identity='m2')],
    [message('a', None), message('b', None, 'm2')],
    [function(), function()],
    [function(identity='')],
    [dict(function(), status='in_progress')],
    [message('only progress', 'commentary')],
])
def test_ambiguous_response_never_selects_first_command(items):
    with pytest.raises(ToolProtocolError): parse_response(response(*items))


@pytest.mark.parametrize('raw', [
    '{"tool":"list_dir","args":{}} trailing',
    '{"tool":"list_dir","args":{}}{"final":"done"}',
    '```json\n{"tool":"list_dir","args":{}}\n```',
    '{"tool":"list_dir","tool":"write_file","args":{}}',
    '{"tool":"list_dir","args":[]}',
    '{"tool":"list_dir","args":{},"final":"done"}',
    '{"tool":"list_dir","args":{"x":NaN}}',
])
def test_chat_and_task_agent_reject_the_same_ambiguous_json(raw):
    assert chat._parse_worker_chat_json_tool_envelope(raw) is None
    assert agent._parse_json_action(raw) is None
    with pytest.raises(ToolProtocolError): parse_envelope(raw)
    assert raw not in json.dumps(diagnostic(raw))
    repair = repair_message(raw, diagnostic(raw)['reason'])
    assert 'untrusted DATA' in repair['content']
    assert json.loads(repair['content'].split('\n', 1)[1])['invalid_response'] == raw


def test_schema_validation_rejects_names_types_missing_fields_and_sensitive_values():
    specs = agent._native_tool_specs()
    for name, args in [('unknown', '{}'), ('write_file', '{'), ('write_file', '[]'),
                       ('write_file', '{"path":"a"}'), ('write_file', {'path': 'a', 'content': ['PRIVATE']})]:
        with pytest.raises(ToolProtocolError) as caught: validate_call(name, args, specs)
        assert 'PRIVATE' not in str(caught.value)
    assert validate_call('write_file', '{"path":"a","content":"ok"}', specs)['content'] == 'ok'


def fake_oauth(monkeypatch, responses):
    """Exercise the unbound Responses API; native resume has separate CLI tests."""
    sent = []
    rows = iter(responses)
    def post(url, **kwargs):
        sent.append(deepcopy(kwargs['json']))
        return nullcontext(next(rows))
    monkeypatch.setattr(oauth, 'load_codex_oauth_credentials', lambda *_: {'access_token': 'test'})
    monkeypatch.setattr(oauth, 'build_requests_session', lambda *_: nullcontext(SimpleNamespace(post=post)))
    client = oauth.CodexOAuthChatClient()
    create = client.chat.completions.create
    def unbound(**kwargs):
        kwargs.pop('_syrbiogpt_session', None)
        return create(**kwargs)
    client.chat.completions.create = unbound
    return client, sent


def test_native_roundtrip_retains_reasoning_phase_and_call_id(monkeypatch):
    reasoning = {'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'opaque'}
    client, sent = fake_oauth(monkeypatch, [stream(reasoning, message('checking', 'commentary'), function()),
                                           stream(message('done'))])
    specs = agent._native_tool_specs()
    first = client.chat.completions.create(model='test', messages=[{'role': 'user', 'content': 'test'}], tools=specs)
    msg = first.choices[0].message
    assert msg.content == '' and msg.tool_calls[0].id == 'call1'
    from backend.services.shared.tool_call_protocol import assistant_metadata
    messages = [{'role': 'assistant', 'content': msg.content, **assistant_metadata(msg)},
                {'role': 'tool', 'tool_call_id': 'call1', 'content': 'real result'}]
    final = client.chat.completions.create(model='test', messages=messages, tools=specs)
    assert final.choices[0].message.content == 'done'
    assert sent[0]['tools'][0]['type'] == 'function' and 'function' not in sent[0]['tools'][0]
    assert sent[0]['parallel_tool_calls'] is False
    assert sent[1]['input'][:3] == msg.responses_output
    assert sent[1]['input'][-1] == {'type': 'function_call_output', 'call_id': 'call1', 'output': 'real result'}


def test_chat_native_route_uses_tools_without_json_prompt_and_preserves_metadata(tmp_path, monkeypatch):
    client, sent = fake_oauth(monkeypatch, [stream(function('read_specialist_file', '{"path":"/workspace/TOOLS.md"}')),
                                           stream(message('Read complete'))])
    executed = []
    monkeypatch.setattr(chat, '_execute_worker_tool', lambda **kw: executed.append(kw) or {'ok': True, 'content': 'real file'})
    monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer'})
    result = chat._run_worker_chat_completion(client=client, model_name='test', messages=[{'role': 'user', 'content': 'read'}],
        current_folder=str(tmp_path), worker_id=1, worker_type='test', worker_name='test', roster_entry_id='test',
        provider_type='openai_codex_oauth', user_message='read')
    assert result == 'Read complete' and len(executed) == 1
    assert 'tools' in sent[0] and 'JSON Tool Call protocol' not in sent[0]['instructions']
    assert any(i.get('type') == 'function_call_output' and i['call_id'] == 'call1' for i in sent[1]['input'])


def run_agent(monkeypatch, complete, transport='json', limit=6):
    monkeypatch.setattr(agent, '_build_messages', lambda *a, **kw: [{'role': 'user', 'content': 'inspect'}])
    monkeypatch.setattr(agent.WorkerRuntime, 'refresh_after_mutation', lambda *a, **kw: None)
    return agent._run_loop(completer=complete, transport=transport, worker_id=1, worker=None,
        user_message='inspect', roster_entry_id='r', mode='project-execution', project_path='',
        ctx=object(), max_steps=limit, on_progress=lambda *_: None, on_tool_event=lambda *a: None,
        should_stop=lambda: False)


def test_task_native_route_roundtrip_and_duplicate_call_does_not_execute_twice(monkeypatch):
    client, sent = fake_oauth(monkeypatch, [stream(function()), stream(function()), stream(message('done'))])
    route, complete = agent._select_transport_and_completer({'client': client, 'model': 'test', 'provider_type': 'openai_codex_oauth'})
    executed = []
    monkeypatch.setattr(agent, '_execute_tool', lambda *a: (executed.append(1) or 0, 'real result'))
    result = run_agent(monkeypatch, complete, route)
    assert route == 'native' and result[0] == 'done' and len(executed) == len(result[1]) == 1
    assert any(i.get('type') == 'function_call_output' for i in sent[1]['input'])


def test_task_format_repair_preserves_receipts_and_never_executes_speculative_call(monkeypatch):
    seen, executed = [], []
    replies = iter(['{"tool":"list_dir","args":{}}', '{"tool":"write_file","args":{}} prose',
                    '{"final":"done"}'])
    def complete(messages, **kw):
        seen.append(deepcopy(messages))
        return next(replies), None
    monkeypatch.setattr(agent, '_execute_tool', lambda ctx, name, args: (executed.append(name) or 0, 'real receipt'))
    result = run_agent(monkeypatch, complete)
    assert result[0] == 'done' and executed == ['list_dir']
    assert 'invalid_response' in seen[2][-1]['content']
    assert any('real receipt' in str(m.get('content')) for m in seen[2])


@pytest.mark.parametrize('transport', ['json', 'native'])
def test_task_bad_arguments_do_not_execute_defaults(monkeypatch, transport):
    replies = iter([('{"tool":"write_file","args":{"path":"a"}}', None) if transport == 'json' else
                    ('', [SimpleNamespace(id='x', function=SimpleNamespace(name='write_file', arguments='{'))]),
                    ('{"final":"done"}' if transport == 'json' else 'done', None)])
    monkeypatch.setattr(agent, '_execute_tool', lambda *a: pytest.fail('Do not execute malformed arguments'))
    result = run_agent(monkeypatch, lambda *a, **kw: next(replies), transport)
    assert result[1][0]['executed'] is False


def test_network_failure_does_not_silently_change_transport(monkeypatch):
    requests = []
    def complete(*a, **kw):
        requests.append(kw['use_tools'])
        raise RuntimeError('network timeout')
    with pytest.raises(agent.WorkerLoopProviderError): run_agent(monkeypatch, complete, 'native')
    assert requests == [True]


@pytest.mark.parametrize('output', [{}, 'bad output', [{'type': 'message', 'content': 'bad'}],
                                    [dict(function(), call_id=[])],
                                    [dict(message('x'), content=[{'type': 'output_text', 'text': []}])]])
def test_invalid_response_shape_reports_protocol_error_not_parser_crash(output):
    payload = dict(response(), output=output)
    with pytest.raises(ToolProtocolError) as caught:
        parse_stream(Stream([{'type': 'response.completed', 'response': payload}]))
    assert isinstance(caught.value.response_structure, dict)


@pytest.mark.parametrize('entry', ['chat', 'task'])
def test_native_incomplete_response_retries_without_replaying_completed_tool(tmp_path, monkeypatch, entry):
    client, sent = fake_oauth(monkeypatch, [
        stream(function('read_specialist_file', '{"path":"/workspace/TOOLS.md"}')) if entry == 'chat' else stream(function()),
        Stream([{'type': 'response.output_item.done', 'item': function('write_file')}]),
        stream(message('done')),
    ])
    executed = []
    if entry == 'chat':
        monkeypatch.setattr(chat, '_execute_worker_tool', lambda **kw: executed.append(kw) or {'ok': True, 'content': 'real receipt'})
        monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer'})
        result = chat._run_worker_chat_completion(client=client, model_name='test',
            messages=[{'role': 'user', 'content': 'inspect'}], user_message='inspect',
            current_folder=str(tmp_path), worker_id=1, worker_type='test', worker_name='test', roster_entry_id='test',
            provider_type='openai_codex_oauth')
    else:
        route, complete = agent._select_transport_and_completer({'client': client, 'model': 'test', 'provider_type': 'openai_codex_oauth'})
        monkeypatch.setattr(agent, '_execute_tool', lambda *a: (executed.append(1) or 0, 'real receipt'))
        result = run_agent(monkeypatch, complete, route)[0]
    assert result == 'done' and len(executed) == 1 and len(sent) == 3
    assert any(i.get('type') == 'function_call_output' and 'real receipt' in i['output'] for i in sent[2]['input'])
    assert not any(i.get('name') == 'write_file' for i in sent[2]['input'])


def test_task_native_protocol_retry_is_bounded(monkeypatch):
    client, sent = fake_oauth(monkeypatch, [Stream([]), Stream([])])
    route, complete = agent._select_transport_and_completer({'client': client, 'model': 'test', 'provider_type': 'openai_codex_oauth'})
    monkeypatch.setattr(agent, '_execute_tool', lambda *a: pytest.fail('No complete response'))
    with pytest.raises(agent.WorkerLoopProviderError, match='response.completed'):
        run_agent(monkeypatch, complete, route)
    assert len(sent) == 2 and sent[1]['input'][:-1] == sent[0]['input']
    assert sent[1]['input'][-1]['role'] == 'developer'
    assert 'response.completed' in sent[1]['input'][-1]['content'][0]['text']
    assert 'advertised native function tools' in sent[1]['input'][-1]['content'][0]['text']


@pytest.mark.parametrize('items', [[], [message(' ', 'final_answer')],
    [message('{"tool":"write_file","args":{"content":"PRIVATE"}}', 'commentary')],
    [{'type': 'reasoning', 'summary': [], 'encrypted_content': 'PRIVATE'}]])
def test_completed_nonaction_response_is_continuable_but_never_executable(items):
    with pytest.raises(ResponseNeedsContinuation) as caught:
        parse_stream(stream(*items))
    assert caught.value.output == items
    assert 'PRIVATE' not in json.dumps(caught.value.response_structure)


@pytest.mark.parametrize('entry', ['chat', 'task'])
def test_completed_progress_continues_without_replaying_tools(tmp_path, monkeypatch, entry):
    first_tool = function('read_specialist_file', '{"path":"/workspace/TOOLS.md"}') if entry == 'chat' else function()
    progress = message('{"tool":"write_file","args":{}}', 'commentary')
    client, sent = fake_oauth(monkeypatch, [stream(first_tool), stream(progress), stream(message('done'))])
    executed = []
    if entry == 'chat':
        monkeypatch.setattr(chat, '_execute_worker_tool', lambda **kw: executed.append(kw) or {'ok': True, 'content': 'real receipt'})
        monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer'})
        result = chat._run_worker_chat_completion(client=client, model_name='test',
            messages=[{'role': 'user', 'content': 'inspect'}], user_message='inspect',
            current_folder=str(tmp_path), worker_id=1, worker_type='test', worker_name='test', roster_entry_id='test',
            provider_type='openai_codex_oauth')
    else:
        route, complete = agent._select_transport_and_completer({'client': client, 'model': 'test', 'provider_type': 'openai_codex_oauth'})
        monkeypatch.setattr(agent, '_execute_tool', lambda *a: (executed.append(1) or 0, 'real receipt'))
        result = run_agent(monkeypatch, complete, route)[0]
    assert result == 'done' and len(executed) == 1 and len(sent) == 3
    assert sent[2]['input'][:len(sent[1]['input'])] == sent[1]['input']
    assert progress in sent[2]['input']
    assert any(i.get('type') == 'function_call_output' and 'real receipt' in i['output'] for i in sent[2]['input'])
    assert not any(i.get('name') == 'write_file' for i in sent[2]['input'])
    assert 'Do not repeat completed operations' in sent[2]['input'][-1]['content'][0]['text']


def test_nonaction_budget_independent_of_network_retry_limit(monkeypatch):
    client, sent = fake_oauth(monkeypatch, [stream(), stream(message('', None)), stream(message('done'))])
    result = client.chat.completions.create(model='test', messages=[], max_retries=1)
    assert result.choices[0].message.content == 'done' and len(sent) == 3
    assert result.choices[0].message.response_diagnostic['continuation_count'] == 2


@pytest.mark.parametrize('images', [False, True])
def test_nonaction_exhaustion_is_not_retried_by_loop_or_image_fallback(monkeypatch, images):
    client, sent = fake_oauth(monkeypatch, [stream(message('PRIVATE', 'commentary')) for _ in range(3)])
    route, complete = agent._select_transport_and_completer({'client': client, 'model': 'test', 'provider_type': 'openai_codex_oauth'})
    monkeypatch.setattr(agent, '_build_messages', lambda *a, **kw: [{'role': 'user', 'content':
        [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,fake'}}] if images else 'inspect'}])
    monkeypatch.setattr(agent, '_execute_tool', lambda *a: pytest.fail('No valid tool call'))
    with pytest.raises(agent.WorkerLoopProviderError, match='2 continuation') as caught:
        agent._run_loop(completer=complete, transport=route, worker_id=1, worker=None,
            user_message='inspect', roster_entry_id='r', mode='studio', project_path='', ctx=object(),
            max_steps=5, on_progress=lambda *_: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert len(sent) == 3 and isinstance(caught.value.__cause__, ResponseContinuationExhausted)
    diag = caught.value.response_diagnostic
    assert diag['code'] == 'no_action_after_continuation' and len(diag['responses']) == 3
    assert 'PRIVATE' not in json.dumps(diag)


def test_stop_during_nonaction_continuation_prevents_next_request(monkeypatch):
    import threading
    signal = threading.Event()
    client, sent = fake_oauth(monkeypatch, [stream(message('Checking', 'commentary'))])
    def observe(event):
        if event['phase'] == 'continuing_response':
            signal.set()
    with pytest.raises(InterruptedError):
        client.chat.completions.create(model='test', messages=[], _syrbiogpt_cancel_event=signal,
                                       _syrbiogpt_on_request_progress=observe)
    assert len(sent) == 1
