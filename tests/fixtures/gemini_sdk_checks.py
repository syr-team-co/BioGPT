"""Real SDK checks, run by test_gemini_sdk_integration in an isolated process.

The legacy suite installs a DummyOpenAI globally. This fixture is collected
explicitly after importing the real SDK, with only synthetic HTTP/SSE responses.
"""
from copy import deepcopy
import json
import threading

import httpx
import pytest
from openai import APIStatusError

from backend.services.shared.gemini_client_service import (
    GeminiClient, DEFAULT_BASE_URL, compatibility_base_url, completion_options,
)
from backend.services.shared import model_provider_probe as probes, openai_client_service as clients
from backend.services.shared import model_http_pool as pooling
from backend.services.shared.tool_call_protocol import (
    ToolProtocolError, assistant_metadata, merge_provider_metadata, serialize_native_tool_call,
)

KEY = 'fixture-gemini-key-not-a-real-secret'


@pytest.fixture(autouse=True)
def isolated_connection_pool(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('SDK fixture attempted a real network transport')
    # The new pool is another HTTP construction boundary. Keep every adapter
    # assertion offline even if a future path misses its fixture injection.
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', unexpected)
    pool = pooling.ModelHTTPPool(factory=unexpected)
    monkeypatch.setattr(pooling, '_pool', pool)
    monkeypatch.setattr(pooling, '_start_reaper', lambda: None)
    monkeypatch.setattr(pooling, 'get_effective_proxy', lambda _: '')
    yield
    pool.close()


def call(identity='call1', name='probe_echo', args=None, signature=None):
    return {'id':identity, 'type':'function', 'function':{
        'name':name, 'arguments':json.dumps(args if args is not None else {'value':'PROBE_OK'})},
        'extra_content':{'google':{'thought_signature':signature or ('opaque-' + identity + '+/==')}}}


def message(content='', calls=None, **extras):
    return {'role':'assistant', 'content':content, **({'tool_calls':calls} if calls else {}), **extras}


def response(value, *, stream=False):
    base = {'id':'gemini-fixture-response', 'model':'gemini-fixture', 'created':0}
    if not stream:
        return httpx.Response(200, json={**base, 'object':'chat.completion', 'choices':[
            {'index':0, 'message':value, 'finish_reason':'tool_calls' if value.get('tool_calls') else 'stop'}]})
    chunks = []
    if value.get('extra_content'):
        chunks.append({'extra_content':value['extra_content']})
    if value.get('content'):
        chunks.append({'content':value['content']})
    for index, item in enumerate(value.get('tool_calls', [])):
        # Google's signature may arrive separately from the name/arguments.
        chunks.append({'tool_calls':[{'index':index, 'id':item['id'], 'type':'function', 'function':item['function']}]})
        chunks.append({'tool_calls':[{'index':index, 'extra_content':item['extra_content']}]})
    wire = ''.join('data: ' + json.dumps({**base, 'object':'chat.completion.chunk', 'choices':[
        {'index':0, 'delta':delta, 'finish_reason':None}]}) + '\n\n' for delta in chunks)
    wire += 'data: [DONE]\n\n'
    return httpx.Response(200, text=wire, headers={'Content-Type':'text/event-stream'})


class Wire:
    def __init__(self, *replies):
        self.replies, self.requests, self.signed = iter(replies), [], {}

    def handle(self, request):
        assert request.headers['authorization'] == 'Bearer ' + KEY
        if request.method == 'GET':
            self.requests.append({'method':'GET', 'url':str(request.url)})
            return httpx.Response(200, json={'object':'list', 'data':[
                {'id':'models/gemini-fixture', 'object':'model', 'created':0, 'owned_by':'google'},
                {'id':'gemini-vision-fixture', 'object':'model', 'created':0, 'owned_by':'google'}]})
        body = json.loads(request.content)
        self.requests.append(body)
        assert str(request.url).endswith('/v1beta/openai/chat/completions')
        for item in body['messages']:
            for tool in item.get('tool_calls', []):
                assert tool == self.signed[tool['id']], 'Signed tool payload was changed or dropped in the round trip'
        reply = next(self.replies)
        if isinstance(reply, int):
            return httpx.Response(reply, json={'error':{'message':'Synthetic Google API failure', 'code':reply}})
        for tool in reply.get('tool_calls', []):
            self.signed[tool['id']] = deepcopy(tool)
        return response(reply, stream=body.get('stream', False))

    def http(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle),
                            event_hooks={'response': [pooling._received_response]})

    def client(self):
        pooling._pool.factory = lambda _: self.http()
        return GeminiClient(api_key=KEY, http_client=self.http(), max_retries=0)


@pytest.mark.parametrize('url', [None, 'https://generativelanguage.googleapis.com',
    'https://generativelanguage.googleapis.com/v1beta', DEFAULT_BASE_URL])
def test_default_and_google_base_urls_are_normalized(url):
    assert compatibility_base_url(url) == DEFAULT_BASE_URL


@pytest.mark.parametrize('url', ['https://user:pass@example.test/v1', 'https://example.test/v1?key=secret',
    'https://example.test/v1#x', 'file:///tmp/gemini'])
def test_credentials_and_invalid_base_urls_are_rejected_without_echoing_them(url):
    with pytest.raises(ValueError) as caught:
        compatibility_base_url(url)
    assert url not in str(caught.value)


def test_gemini_request_preserves_model_choices_images_schemas_and_signed_history():
    wire = Wire(message(calls=[call()]), message('done'))
    client = wire.client()
    options = {'model':'models/gemini-fixture', 'temperature':0.7, 'reasoning_effort':'low',
        'messages':[{'role':'developer', 'content':'Follow the plan'}, {'role':'user', 'content':[
            {'type':'text', 'text':'Check this square'}, {'type':'image_url', 'image_url':{'url':probes._red_square()}}]}],
        'tools':[{'type':'function', 'function':{'name':'probe_echo', 'parameters':{
            'type':'object', 'properties':{'value':{'type':'string'}}, 'additionalProperties':False}}}]}
    before = deepcopy(options)
    first = client.chat.completions.create(**options).choices[0].message
    assert options == before, 'The adapter must not mutate retained transcripts'
    assert wire.requests[0]['model'] == 'gemini-fixture'
    assert wire.requests[0]['temperature'] == 0.7 and wire.requests[0]['reasoning_effort'] == 'low'
    assert wire.requests[0]['messages'][0]['role'] == 'system'
    assert wire.requests[0]['tools'] == options['tools']
    assert wire.requests[0]['messages'][1]['content'] == options['messages'][1]['content']
    roundtrip = {'role':'assistant', 'content':'', 'tool_calls':[serialize_native_tool_call(first.tool_calls[0])],
                 **assistant_metadata(first)}
    client.chat.completions.create(model='gemini-fixture', messages=[*options['messages'], roundtrip,
        {'role':'tool', 'tool_call_id':'call1', 'content':'actual synthetic receipt'}])
    assert client.models.list().data[0].id == 'gemini-fixture'
    assert completion_options({'model':'future-gemini', 'messages':[]}) == {'model':'future-gemini', 'messages':[]}
    client.close()


def test_provider_factory_handles_new_and_existing_custom_google_connections(monkeypatch):
    transports = []
    def http(*args):
        result = Wire().http()
        transports.append(result)
        return result
    monkeypatch.setattr(clients, 'build_httpx_client', http)
    for kind in ['gemini', 'openai_compatible']:
        client = clients.create_openai_client_from_provider({'provider_type':kind, 'api_key':KEY, 'base_url':DEFAULT_BASE_URL})
        assert isinstance(client, GeminiClient)
        client.close()
    assert all(client.is_closed for client in transports)
    with pytest.raises(ValueError, match='Google AI Studio'):
        GeminiClient(api_key='')


def test_real_probe_verifies_two_signed_tool_rounds_and_optional_image(monkeypatch):
    wire = Wire(message('PROBE_OK'), message(calls=[call()]), message(calls=[call('call2')]),
                message('PROBE_OK'), message('red'))
    monkeypatch.setattr(probes, '_client', lambda *a: wire.client())
    result = probes.probe_model_provider({'provider_type':'gemini'}, KEY, 'gemini-fixture', test_vision=True)
    assert result['ok'] and result['tool_protocol'] == 'native', result
    assert set(result['capabilities'].values()) == {'verified'}
    assert len(wire.requests) == 5
    assert all(item['max_tokens'] == 8192 for item in wire.requests)
    assert len([m for m in wire.requests[3]['messages'] if m.get('tool_calls')]) == 2
    assert 'opaque-' not in json.dumps(result) and KEY not in json.dumps(result)


def test_discovery_is_not_verification_and_does_not_choose_default(monkeypatch):
    wire = Wire()
    monkeypatch.setattr(probes, '_client', lambda *a: wire.client())
    found = probes.discover_models({'provider_type':'gemini'}, KEY)
    assert found['models'] == ['gemini-fixture', 'gemini-vision-fixture']
    assert not found['availability_verified'] and wire.requests[0]['method'] == 'GET'


def test_gemini_sdk_stream_stays_cancellable_without_closing_shared_http():
    closed = []
    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"id":"r","object":"chat.completion.chunk","created":0,"model":"gemini-fixture","choices":[{"index":0,"delta":{"content":"visible"}}]}\n\n'
            yield b'data: [DONE]\n\n'
        def close(self):
            closed.append(True)
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Stream(), headers={'Content-Type':'text/event-stream'})))
    client = GeminiClient(api_key=KEY, http_client=http, max_retries=0)
    stream = client.chat.completions.create(model='gemini-fixture', messages=[], stream=True)
    assert next(stream).choices[0].delta.content == 'visible'
    stream.close()
    assert closed and not http.is_closed
    owned = Wire().http()
    cloned = client.with_options(http_client=owned, timeout=10, max_retries=0)
    assert isinstance(cloned, GeminiClient) and cloned.verification_tool_rounds == 2
    cloned.close()
    assert owned.is_closed and not http.is_closed
    client.close()


@pytest.mark.parametrize('status', [400, 401, 403, 429, 503])
def test_gemini_errors_never_fall_back_or_change_model(status):
    wire = Wire(status)
    client = wire.client()
    with pytest.raises(APIStatusError):
        client.chat.completions.create(model='gemini-fixture', messages=[])
    assert len(wire.requests) == 1 and wire.requests[0]['model'] == 'gemini-fixture'
    client.close()


def test_signature_merge_is_exact_atomic_and_not_user_visible():
    first = call()
    saved = serialize_native_tool_call(first)
    first['extra_content']['google']['thought_signature'] = 'changed-at-source'
    assert saved['extra_content']['google']['thought_signature'] == 'opaque-call1+/=='
    merge_provider_metadata(saved, {'extra_content':{'google':{'thought_signature':'', 'other':'kept'}}})
    assert saved['extra_content']['google']['thought_signature'] == 'opaque-call1+/=='
    assert saved['extra_content']['google']['other'] == 'kept'
    for signature in ['different-signature', 123]:
        with pytest.raises(ToolProtocolError) as caught:
            merge_provider_metadata(saved, {'extra_content':{'google':{'thought_signature':signature}}})
        assert str(signature) not in str(caught.value)


def test_gemini_token_and_thinking_options_do_not_override_explicit_choices():
    options = completion_options({'model':'gemini-fixture', 'messages':[], 'max_completion_tokens':4096,
        'reasoning_effort':'high', 'extra_body':{'google':{'custom':'kept'}}})
    assert options['max_tokens'] == 4096 and 'max_completion_tokens' not in options
    assert options['extra_body'] == {'reasoning_effort':'high', 'google':{'custom':'kept'}}
    with pytest.raises(ValueError, match='Conflicting'):
        completion_options({'model':'gemini-fixture', 'max_completion_tokens':10, 'max_tokens':20})
    with pytest.raises(ValueError, match='Conflicting'):
        completion_options({'model':'gemini-fixture', 'reasoning_effort':'high', 'extra_body':{'reasoning_effort':'low'}})


def test_chat_sse_roundtrip_carries_parallel_signatures_and_message_metadata():
    from backend.routes.worker_routes import _stream_worker_chat_completion_round
    extras = {'extra_content':{'google':{'thought_signature':'opaque-message-signature'}}}
    wire = Wire(message('visible explanation', [call(), call('call2')], **extras), message('done'))
    client, metadata, partials = wire.client(), {}, []
    text, calls = _stream_worker_chat_completion_round(client=client, kwargs={'model':'gemini-fixture', 'messages':[]},
        cancel_event=None, chat_run_id='fixture', assistant_metadata=metadata, on_partial=partials.append)
    assert text == 'visible explanation' and partials == ['visible explanation']
    assert calls == [call(), call('call2')] and metadata == extras
    final, _ = _stream_worker_chat_completion_round(client=client, kwargs={'model':'gemini-fixture', 'messages':[
        {'role':'assistant', 'content':text, 'tool_calls':calls, **metadata},
        {'role':'tool', 'tool_call_id':'call1', 'content':'receipt1'},
        {'role':'tool', 'tool_call_id':'call2', 'content':'receipt2'}]}, cancel_event=None, chat_run_id='fixture')
    assert final == 'done' and 'opaque-' not in ''.join(partials)
    client.close()


def test_task_agent_uses_native_gemini_and_preserves_multi_round_tool_signatures(monkeypatch):
    from test_tool_call_transport import run_agent
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    from backend.services.shared import network_proxy_service
    wire = Wire(message(calls=[call('a', 'list_dir', {'path':'.'}), call('b', 'list_dir', {'path':'outputs'})]),
                message(calls=[call('c', 'list_dir', {'path':'tables'})]), message('done'))
    monkeypatch.setattr(network_proxy_service, 'build_httpx_client', lambda *a: wire.http())
    executed = []
    monkeypatch.setattr(agent, '_execute_tool', lambda ctx, name, args: (executed.append((name, args)) or 0, 'real receipt'))
    client = wire.client()
    route, complete = agent._select_transport_and_completer({'client':client, 'model':'gemini-fixture', 'provider_type':'gemini'})
    result = run_agent(monkeypatch, complete, route)
    assert route == 'native' and result[0] == 'done' and len(executed) == 3
    assert all(r['model'] == 'gemini-fixture' for r in wire.requests)
    assert 'opaque-' not in json.dumps(result[1])
    client.close()


def test_full_specialist_chat_uses_same_signed_native_transport(tmp_path, monkeypatch):
    from backend.routes import worker_routes as chat
    wire = Wire(message(calls=[call('a', 'read_specialist_file', {'path':'/workspace/TOOLS.md'})]),
                message(calls=[call('b', 'read_specialist_file', {'path':'/workspace/SOUL.md'})]), message('done'))
    executed = []
    monkeypatch.setattr(chat, '_execute_worker_tool', lambda **kw: executed.append(kw) or {'ok':True, 'content':'synthetic receipt'})
    monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step':'answer'})
    client = wire.client()
    result = chat._run_worker_chat_completion(client=client, model_name='gemini-fixture',
        messages=[{'role':'user', 'content':'Inspect the environment'}], user_message='Inspect the environment',
        current_folder=str(tmp_path), worker_id=1, worker_type='test', worker_name='test', roster_entry_id='fixture',
        provider_type='gemini')
    assert result == 'done' and len(executed) == 2 and len(wire.requests) == 3
    assert 'opaque-' not in result
    client.close()


def test_cancelled_chat_stream_never_executes_a_late_signed_tool():
    from backend.routes import worker_routes as chat
    wire = Wire(message('visible', calls=[call()]))
    client, cancel = wire.client(), threading.Event()
    with pytest.raises(chat.SpecialistChatRunAborted):
        chat._stream_worker_chat_completion_round(client=client, kwargs={'model':'gemini-fixture','messages':[]},
            cancel_event=cancel, chat_run_id='fixture', on_partial=lambda text: cancel.set())
    assert not client._client.is_closed(), 'Closing a stream must not close the shared client'
    client.close()


def test_saved_gemini_connection_uses_secret_store_and_frozen_run_binding(tmp_path, monkeypatch):
    from test_model_provider_settings import api
    from backend.services.shared import user_settings_service as settings
    monkeypatch.setenv('SYRBIO_SETTINGS_PATH', str(tmp_path / 'settings.json'))
    monkeypatch.setenv('SYRBIO_SECRETS_PATH', str(tmp_path / 'secrets.json'))
    wire = Wire(message('PROBE_OK'), message(calls=[call()]), message(calls=[call('call2')]), message('PROBE_OK'))
    monkeypatch.setattr(clients, 'build_httpx_client', lambda *a: wire.http())
    http = api()
    before = settings.get_app_settings()['model_routes']
    presets = http.get('/api/settings/model-providers/catalog').get_json()['data']
    preset = next(p for p in presets if p['id'] == 'gemini')
    assert preset['base_url'] == DEFAULT_BASE_URL and preset['api_key_env'] == 'GEMINI_API_KEY'
    result = http.post('/api/settings/models/verify-and-save', json={
        'model':'gemini-fixture', 'provider_id':'gemini-fixture', 'provider':{
            'display_name':'Google Gemini API', 'provider_type':'gemini', 'base_url':DEFAULT_BASE_URL,
            'api_key_source':'secret', 'api_key':KEY, 'enabled':True}})
    assert result.status_code == 200 and result.json['data']['saved'], result.json
    assert settings.get_app_settings()['model_routes'] == before, 'Saving must not switch the default'
    entry = next(m for m in result.json['data']['models'] if m['provider_id'] == 'gemini-fixture')
    assert entry['verification_status'] == 'verified'
    assert KEY not in json.dumps(result.json) and 'opaque-' not in json.dumps(result.json)
    assert KEY not in (tmp_path / 'settings.json').read_text()
    switched = http.post('/api/settings/models/' + entry['id'] + '/default')
    assert switched.status_code == 200
    frozen = clients.snapshot_model_route('worker')
    assert KEY not in json.dumps(frozen) and frozen['provider']['provider_type'] == 'gemini'
    settings.update_app_settings({'model_routes':before})
    retained = clients.resolve_openai_route('worker', binding=frozen)
    assert retained['model'] == 'gemini-fixture' and isinstance(retained['client'], GeminiClient)
    retained['client'].close()
