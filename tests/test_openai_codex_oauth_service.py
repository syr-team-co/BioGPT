from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
import threading

import pytest
import requests

from backend.services.shared.openai_codex_oauth_service import _messages_to_codex_payload
from backend.services.shared import openai_codex_oauth_service as service


def fake_transport(monkeypatch, outcome):
    sent, waits = [], []
    def post(url, **kwargs):
        sent.append(kwargs)
        if isinstance(outcome, Exception):
            raise outcome
        return nullcontext(SimpleNamespace(status_code=outcome, text='test response', close=lambda: None))
    monkeypatch.setattr(service, 'load_codex_oauth_credentials', lambda *_: {'access_token':'fake'})
    monkeypatch.setattr(service, 'build_requests_session', lambda *_: nullcontext(SimpleNamespace(post=post)))
    monkeypatch.setattr(service, '_wait_before_retry', lambda delay, event: waits.append(delay))
    monkeypatch.setattr(service, '_parse_responses_stream', lambda *a, **kw: ('pong', 'test'))
    return sent, waits


def test_connection_failure_is_bounded_visible_and_does_not_lower_model_read_timeout(monkeypatch):
    sent, waits = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    progress = []
    with pytest.raises(RuntimeError, match='after 30 attempts'):
        service.CodexOAuthChatClient().chat.completions.create(model='test', messages=[],
            _syrbiogpt_on_request_progress=progress.append)
    assert [request['timeout'] for request in sent] == [(10, 180)] * 30
    assert waits == [1.5, 3, 4.5] + [5] * 26
    assert [p['phase'] for p in progress] == ['connecting','retry_wait'] * 29 + ['connecting','failed']
    assert progress[-1]['attempt'] == progress[-1]['max_attempts'] == 30
    assert all('fake' not in p['message'] for p in progress)
    assert all('_syrbiogpt_on_request_progress' not in request['json'] for request in sent)


@pytest.mark.parametrize('status,attempts', [(400,1),(401,1),(403,1),(408,30),(429,30),(503,30)])
def test_http_errors_respect_retry_policy(monkeypatch, status, attempts):
    sent, waits = fake_transport(monkeypatch, status)
    progress = []
    with pytest.raises(RuntimeError, match=str(status)):
        service.CodexOAuthChatClient().chat.completions.create(model='test', messages=[],
            _syrbiogpt_on_request_progress=progress.append)
    assert len(sent) == attempts and len(waits) == attempts - 1
    assert progress[-1]['phase'] == 'failed'


def test_explicit_request_limits_are_honored_and_zero_never_enables_retries(monkeypatch):
    sent, waits = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    with pytest.raises(RuntimeError, match='after 1 attempts'):
        service.CodexOAuthChatClient().chat.completions.create(model='test', messages=[],
            timeout=(4,240), max_retries=0)
    assert len(sent) == 1 and sent[0]['timeout'] == (4,240) and waits == []


def test_abort_before_request_or_during_backoff_never_starts_another_attempt(monkeypatch):
    sent, _ = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    signal = threading.Event()
    client = service.CodexOAuthChatClient()
    signal.set()
    with pytest.raises(InterruptedError):
        client.chat.completions.create(model='test', messages=[], _syrbiogpt_cancel_event=signal)
    assert not sent
    signal.clear()
    def stop_backoff(delay, event):
        event.set()
        service._check_cancelled(event)
    monkeypatch.setattr(service, '_wait_before_retry', stop_backoff)
    with pytest.raises(InterruptedError):
        client.chat.completions.create(model='test', messages=[], _syrbiogpt_cancel_event=signal)
    assert len(sent) == 1


def test_retry_wait_checks_stop_without_waiting_for_whole_delay():
    class Signal:
        stopped = False
        def is_set(self): return self.stopped
        def wait(self, seconds):
            assert seconds <= 0.1
            self.stopped = True
    with pytest.raises(InterruptedError):
        service._wait_before_retry(10, Signal())


def test_progress_observer_error_does_not_replay_successful_model_request(monkeypatch):
    sent, waits = fake_transport(monkeypatch, 200)
    def broken(_): raise RuntimeError('UI disconnected')
    reply = service.CodexOAuthChatClient().chat.completions.create(model='test', messages=[],
        _syrbiogpt_on_request_progress=broken)
    assert reply.choices[0].message.content == 'pong'
    assert len(sent) == 1 and waits == []


def test_thirtieth_attempt_can_recover_without_changing_the_model_input(monkeypatch):
    sent, waits = fake_transport(monkeypatch, 200)
    real_session = service.build_requests_session
    def session(url):
        inner = real_session(url).__enter__()
        post = inner.post
        def flaky_post(url, **kwargs):
            response = post(url, **kwargs)
            if len(sent) < 30:
                raise requests.ConnectTimeout('offline')
            return response
        return nullcontext(SimpleNamespace(post=flaky_post))
    monkeypatch.setattr(service, 'build_requests_session', session)
    progress = []
    messages = [{'role':'user','content':'continue'}, {'role':'tool','content':'saved tool receipt'}]
    response = service.CodexOAuthChatClient().chat.completions.create(model='test', messages=messages,
        _syrbiogpt_on_request_progress=progress.append)
    assert response.choices[0].message.content == 'pong'
    assert len(sent) == 30 and len(waits) == 29
    assert all(row['json'] == sent[0]['json'] for row in sent)
    assert progress[-1]['phase'] == 'waiting_response' and progress[-1]['attempt'] == 30


def test_pause_hook_gates_every_attempt_and_stop_prevents_retry(monkeypatch):
    sent, waits = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    stopped = threading.Event()
    gates = []
    def wait_until_resumed():
        gates.append(len(sent))
        if len(sent) == 1:
            stopped.set()
    with pytest.raises(InterruptedError):
        service.CodexOAuthChatClient().chat.completions.create(model='test', messages=[],
            _syrbiogpt_cancel_event=stopped, _syrbiogpt_wait_until_resumed=wait_until_resumed)
    assert gates == [0,1] and len(sent) == 1 and waits == [1.5]
    assert '_syrbiogpt_wait_until_resumed' not in sent[0]['json']


def test_model_catalog_never_reads_auth_or_exposes_cached_instructions(tmp_path):
    import json
    from backend.services.shared.openai_codex_oauth_service import codex_oauth_model_catalog
    auth = tmp_path / 'auth.json'
    auth.write_text('not parsed credentials')
    (tmp_path / 'models_cache.json').write_text(json.dumps({'fetched_at': '2026-09-09', 'models': [
        {'slug': 'custom-codex-model', 'display_name': 'Custom', 'visibility': 'list', 'base_instructions': 'PRIVATE'},
        {'slug': 'hidden-internal-model', 'visibility': 'hide'},
        {'slug': 'gpt-5.4', 'visibility': 'list'},
        {'slug': 'gpt-5.5', 'visibility': 'list'},
        {'slug': 'gpt-5.3-codex-spark', 'visibility': 'list'},
    ]}))
    result = codex_oauth_model_catalog({'oauth_auth_file': str(auth)})
    assert result['availability_verified'] is False
    assert result['cache_fetched_at'] == '2026-09-09'
    assert any(row['id'] == 'custom-codex-model' for row in result['models'])
    assert not any(row['id'] in {'hidden-internal-model', 'gpt-5.4', 'gpt-5.5', 'gpt-5.3-codex-spark'} for row in result['models'])
    assert result['recommended_model'] == 'gpt-6.1-sol'
    assert 'gpt-5.5' in result['retired_models']
    assert 'PRIVATE' not in json.dumps(result)
    assert 'not parsed credentials' not in json.dumps(result)


def test_catalog_missing_or_broken_cache_still_allows_suggestions(tmp_path):
    from backend.services.shared.openai_codex_oauth_service import codex_oauth_model_catalog
    provider = {'oauth_auth_file': str(tmp_path / 'auth.json')}
    first = codex_oauth_model_catalog(provider)
    (tmp_path / 'models_cache.json').write_text('broken')
    assert codex_oauth_model_catalog(provider) == first
    assert first['models'][0]['id'] == 'gpt-6.1-sol'
    assert {'gpt-6.1-sol', 'gpt-6.1-terra', 'gpt-6-astra', 'gpt-6-luna'} <= {row['id'] for row in first['models']}
    assert not any(row['id'] in first['retired_models'] for row in first['models'])


def test_empty_model_uses_current_default_without_changing_explicit_selections(monkeypatch):
    sent, _ = fake_transport(monkeypatch, 200)
    service.CodexOAuthChatClient().chat.completions.create(model='', messages=[])
    assert sent[0]['json']['model'] == 'gpt-6.1-sol'
    service.CodexOAuthChatClient().chat.completions.create(model='custom-model', messages=[])
    assert sent[1]['json']['model'] == 'custom-model'


@pytest.mark.parametrize('model', ['gpt-5.5', 'gpt-5.4', 'gpt-5.4-mini', 'gpt-5.3-codex-spark'])
def test_retired_codex_models_fail_clearly_without_network_or_fallback(monkeypatch, model):
    from backend.services.shared.codex_model_catalog import CodexModelUnavailableError
    sent, _ = fake_transport(monkeypatch, 200)
    with pytest.raises(CodexModelUnavailableError, match='retired from Codex with ChatGPT sign-in') as error:
        service.CodexOAuthChatClient().chat.completions.create(model=model, messages=[])
    assert model in str(error.value) and 'Settings' in str(error.value)
    assert 'API-key' in str(error.value) and not sent


def test_chat_surfaces_the_retired_model_error():
    from backend.routes.worker_routes import _worker_chat_failure_message
    from backend.services.shared.codex_model_catalog import CodexModelUnavailableError, validate_codex_model
    with pytest.raises(CodexModelUnavailableError) as error:
        validate_codex_model('gpt-5.5')
    assert _worker_chat_failure_message(error.value) == str(error.value)


def test_codex_request_uses_exact_selected_model_and_test_reports_only_that_model(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from backend.services.shared import openai_codex_oauth_service as service
    sent = []
    response = SimpleNamespace(status_code=200)
    def post(url, **kwargs):
        sent.append(kwargs['json'])
        return nullcontext(response)
    monkeypatch.setattr(service, 'load_codex_oauth_credentials', lambda *_: {'access_token': 'fake', 'account_id': 'fake', 'auth_file': 'fake'})
    monkeypatch.setattr(service, 'build_requests_session', lambda *_: nullcontext(SimpleNamespace(post=post)))
    monkeypatch.setattr(service, '_parse_responses_stream', lambda *a, **kw: ('pong', 'resp_test'))
    for model in ['gpt-5.6-terra', 'custom-future-model']:
        result = service.test_codex_oauth_provider({}, model=model)
        assert result['ok'] and result['models_preview'] == [model]
        assert sent[-1]['model'] == model


def test_messages_to_codex_payload_uses_output_text_for_assistant_history():
    instructions, input_items = _messages_to_codex_payload(
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "tool", "content": "tool output"},
        ]
    )

    assert instructions == "system prompt"
    assert input_items[0] == {"role": "user", "content": [{"type": "input_text", "text": "hi"}]}
    assert input_items[1] == {"role": "assistant", "content": [{"type": "output_text", "text": "hello"}]}
    assert input_items[2] == {"role": "user", "content": [{"type": "input_text", "text": "[tool result]\ntool output"}]}


def test_messages_to_codex_payload_preserves_multimodal_user_image():
    _instructions, input_items = _messages_to_codex_payload(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "inspect this"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,YQ=="},
                    },
                ],
            }
        ]
    )

    assert input_items == [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "inspect this"},
                {"type": "input_image", "image_url": "data:image/png;base64,YQ=="},
            ],
        }
    ]
