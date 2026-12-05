"""Provider configuration, verification and model selection never need real keys."""
import json
from copy import deepcopy
from types import SimpleNamespace as NS

import httpx
import pytest
from flask import Flask

from backend.services.shared import model_provider_probe as probes
from backend.services.shared import openai_client_service as clients
from backend.services.shared import user_settings_service as settings
from backend.services.shared import model_http_pool as pooling
from backend.services.shared.anthropic_client_service import AnthropicClient, messages_body
from backend.services.shared.model_provider_registry import catalog, provider_family


@pytest.fixture(autouse=True)
def offline_model_connections(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Provider settings fixture attempted a real HTTP transport")
    # Client construction now also occurs in the scoped keepalive pool. Guard
    # every settings test against accidentally bypassing its synthetic wire.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected)
    pool = pooling.ModelHTTPPool(factory=unexpected)
    monkeypatch.setattr(pooling, "_pool", pool)
    monkeypatch.setattr(pooling, "_start_reaper", lambda: None)
    monkeypatch.setattr(pooling, "get_effective_proxy", lambda _: "")
    yield
    pool.close()


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(tmp_path / "settings.json"))
    monkeypatch.setenv("SYRBIO_SECRETS_PATH", str(tmp_path / "secrets.json"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return tmp_path


def api():
    from backend.routes.system_routes import system_bp
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(system_bp)
    return app.test_client()


def save_api(client, provider_id="claude"):
    return client.put("/api/settings", json={"model_providers": {provider_id: {
        "display_name": "Claude", "provider_type": "anthropic", "base_url": "https://api.anthropic.com/v1",
        "api_key_source": "secret", "api_key": "fixture-secret-do-not-return", "test_model": "fixture-model",
        "enabled": True,
    }}}).get_json()["data"]


def test_catalog_is_small_and_credentials_do_not_select_model(isolated):
    client = api()
    prior = client.get("/api/settings").get_json()["data"]["model_routes"]
    data = save_api(client)
    assert data["model_routes"] == prior
    provider = data["model_providers"]["claude"]
    assert provider["provider_family"] == "anthropic" and provider["has_api_key"]
    assert provider["test_model"] == "fixture-model"
    assert "fixture-secret-do-not-return" not in json.dumps(data)
    assert "api_key" not in provider
    presets = client.get("/api/settings/model-providers/catalog").get_json()["data"]
    assert {p["id"] for p in presets} == {"codex", "openai", "openrouter", "deepseek", "anthropic", "claude_code", "gemini", "custom",
                                         "siliconflow", "bailian", "zhipu", "moonshot"}
    assert provider_family({"provider_type": "anthropic", "provider_family": "codex"}) == "anthropic"
    assert provider_family({"base_url": "https://api.deepseek.com"}) == "deepseek"
    assert provider_family({"base_url": "https://[broken"}) == "custom"


@pytest.mark.parametrize("mode,expected", [
    ("saved", "fixture-secret-do-not-return"), ("draft", "fixture-draft"),
    ("env", "fixture-env"), ("clear", ""),
])
def test_saved_and_draft_credentials_are_resolved_before_probe(isolated, monkeypatch, mode, expected):
    client = api()
    provider = save_api(client)["model_providers"]["claude"]
    if mode == "draft":
        provider["api_key"] = expected
    elif mode == "env":
        provider.update(api_key_source="env", api_key_env="FIXTURE_ANTHROPIC_KEY")
        monkeypatch.setenv("FIXTURE_ANTHROPIC_KEY", expected)
    elif mode == "clear":
        provider.update(api_key="old-draft", clear_api_key=True)
    seen = []
    def probe(p, key, model, **kwargs):
        seen.append((key, model, kwargs))
        return {"ok": True, "requested_model": model}
    monkeypatch.setattr(probes, "probe_model_provider", probe)
    result = client.post("/api/settings/model-providers/test", json={
        "provider_id": "claude", "provider": provider, "model": "fixture-model", "test_vision": True,
    }).get_json()["data"]
    assert result["ok"] and seen == [(expected, "fixture-model", {"test_vision": True})]


def test_model_discovery_is_not_validation_or_selection(isolated, monkeypatch):
    client = api()
    data = save_api(client)
    prior = data["model_routes"]
    seen = []
    class ListClient:
        models = NS(list=lambda: NS(data=[NS(id="model-a"), NS(id="model-a"), NS(id="model-b")]))
        def close(self):
            seen.append("closed")
    monkeypatch.setattr(probes, "_client", lambda p, key: (seen.append(key) or ListClient()))
    result = client.post("/api/settings/model-providers/models", json={"provider_id": "claude"}).get_json()["data"]
    assert result["models"] == ["model-a", "model-b"] and not result["availability_verified"]
    assert seen == ["fixture-secret-do-not-return", "closed"]
    assert client.get("/api/settings").get_json()["data"]["model_routes"] == prior
    result = client.post("/api/settings/model-providers/test", json={"provider_id": "claude"}).get_json()["data"]
    assert not result["ok"] and "Select a test model" in result["error"]


def test_new_default_changes_without_rewriting_saved_api_or_codex_routes(isolated):
    assert settings.get_app_settings()['model_routes']['worker']['model'] == 'gpt-6.1-sol'
    for provider_id in ['default_openai', 'default_openai_codex']:
        settings.update_app_settings({'model_routes': {'worker': {
            'provider_id': provider_id, 'model': 'gpt-5.5', 'enabled': True}}})
        saved = settings.get_app_settings()['model_routes']['worker']
        assert saved['model'] == 'gpt-5.5' and saved['provider_id'] == provider_id


def test_codex_retirement_does_not_filter_api_key_catalog(isolated, monkeypatch):
    client = FakeClient([])
    client.models = NS(list=lambda: NS(data=[NS(id='gpt-5.5'), NS(id='gpt-6.1-sol')]))
    monkeypatch.setattr(probes, '_client', lambda *a: client)
    result = probes.discover_models({'provider_type': 'openai_compatible', 'base_url': 'https://api.openai.com/v1'}, 'fixture')
    assert result['models'] == ['gpt-5.5', 'gpt-6.1-sol']


def test_gpt55_api_key_probe_still_uses_selected_model(monkeypatch):
    client = FakeClient([text(), native_call(), text()])
    monkeypatch.setattr(probes, '_client', lambda *a: client)
    result = probes.probe_model_provider({'provider_type': 'openai_compatible', 'base_url': 'https://api.openai.com/v1'}, 'fixture', 'gpt-5.5')
    assert result['ok'] and {r['model'] for r in client.requests} == {'gpt-5.5'}


class FakeClient:
    def __init__(self, replies):
        self.replies, self.requests, self.closed = iter(replies), [], False
        self.chat = NS(completions=NS(create=self.create))
    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return NS(choices=[NS(message=reply)])
    def close(self):
        self.closed = True


def text(value="PROBE_OK"):
    return NS(content=value, tool_calls=None)


def native_call():
    return NS(content="", reasoning_content="private-provider-metadata", tool_calls=[NS(id="probe-1",
        function=NS(name="probe_echo", arguments='{"value":"PROBE_OK"}'))])


def test_real_tool_roundtrip_and_optional_image_are_separate(monkeypatch):
    client = FakeClient([text(), native_call(), text(), text("blue")])
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"provider_type": "openai_compatible", "base_url": "https://api.example.com/v1"}, "fixture-key", "model", test_vision=True)
    assert result["ok"] and result["tool_protocol"] == "native" and result["warning"]
    assert result["capabilities"] == {"authentication": "verified", "chat": "verified", "tool_calls": "verified", "vision": "failed"}
    assert client.requests[2]["messages"][-1]["tool_call_id"] == "probe-1"
    assert client.requests[2]["messages"][-2]["reasoning_content"] == "private-provider-metadata"
    assert "private-provider-metadata" not in json.dumps(result)
    assert client.requests[-1]["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert client.closed


def test_codex_json_tool_roundtrip_without_model_or_provider_switch(monkeypatch):
    client = FakeClient([text(),
                         text('{"tool":"probe_echo","args":{"value":"PROBE_OK"}}'), text('{"final":"PROBE_OK"}')])
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"provider_type": "openai_codex_oauth"}, "fixture-key", "same-model")
    assert result["ok"] and result["tool_protocol"] == "json"
    assert {r["model"] for r in client.requests} == {"same-model"}


def test_json_only_reply_is_not_misreported_as_native_tool_support(monkeypatch):
    client = FakeClient([text(), text('{"tool":"probe_echo","args":{"value":"PROBE_OK"}}')])
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"provider_type": "openai_compatible", "base_url": "https://api.example.com/v1"}, "fixture", "m")
    assert not result["ok"] and result["capabilities"]["tool_calls"] == "failed"
    assert len(client.requests) == 2


@pytest.mark.parametrize("error", [RuntimeError("connection failed"), httpx.ConnectTimeout("timeout")])
def test_network_failures_are_not_disguised_as_protocol_fallback(monkeypatch, error):
    client = FakeClient([text(), error])
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"base_url": "https://api.example.com/v1"}, "fixture-key", "model")
    assert not result["ok"] and result["capabilities"]["tool_calls"] == "failed"
    assert len(client.requests) == 2 and client.closed


def test_failed_probe_redacts_secret(monkeypatch):
    client = FakeClient([ValueError("Rejected fixture-secret-123 and Bearer hidden-token")])
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"base_url": "https://api.example.com/v1"}, "fixture-secret-123", "model")
    assert "fixture-secret-123" not in result["error"] and "hidden-token" not in result["error"]
    assert not result["ok"]


def test_anthropic_native_tools_images_and_headers():
    requests = []
    def handle(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "claude-fixture"}]})
        return httpx.Response(200, json={"id": "msg-1", "model": "claude-fixture", "content": [
            {"type": "text", "text": "Ready"},
            {"type": "tool_use", "id": "c1", "name": "read_file", "input": {"path": "report.md"}},
        ]})
    transport = httpx.Client(transport=httpx.MockTransport(handle))
    client = AnthropicClient(api_key="fixture-key", base_url="https://api.anthropic.com/v1", http_client=transport)
    completion = client.chat.completions.create(model="claude-fixture", max_tokens=42,
        messages=[{"role": "system", "content": "System rules"}, {"role": "user", "content": [
            {"type": "text", "text": "Read this image"}, {"type": "image_url", "image_url": {"url": probes._red_square()}}]}],
        tools=[{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}])
    body = json.loads(requests[0].content)
    assert str(requests[0].url) == "https://api.anthropic.com/v1/messages"
    assert requests[0].headers["x-api-key"] == "fixture-key" and requests[0].headers["anthropic-version"] == "2023-06-01"
    assert body["system"][0]["text"] == "System rules" and body["max_tokens"] == 42
    assert body["messages"][0]["content"][1]["source"]["media_type"] == "image/png"
    assert body["tools"][0]["input_schema"] == {"type": "object"}
    call = completion.choices[0].message.tool_calls[0]
    assert call.function.name == "read_file" and json.loads(call.function.arguments) == {"path": "report.md"}
    assert client.models.list().data[0].id == "claude-fixture"
    body = messages_body({"model": "claude-fixture", "messages": [
        {"role": "user", "content": "Read"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "read_file", "arguments": '{}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "File result"},
        {"role": "user", "content": "Continue"},
    ]})
    assert body["messages"][1]["content"][0]["type"] == "tool_use"
    assert body["messages"][2]["content"][0]["tool_use_id"] == "c1"
    assert body["messages"][2]["content"][1]["text"] == "Continue"
    client.close()


def test_claude_sse_is_consumed_by_existing_chat_tool_loop(monkeypatch):
    from backend.routes.worker_routes import _stream_worker_chat_completion_round
    events = [
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Read now"}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "t1", "name": "read_file", "input": {}}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"path":'}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"report.md"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
    ]
    wire = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
    transport = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=wire)))
    monkeypatch.setattr(pooling._pool, "factory", lambda _: httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=wire)),
        event_hooks={"response": [pooling._received_response]}))
    client = AnthropicClient(api_key="fixture", base_url="https://api.anthropic.com/v1", http_client=transport)
    partials = []
    content, calls = _stream_worker_chat_completion_round(client=client,
        kwargs={"model": "claude-fixture", "messages": [{"role": "user", "content": "Read"}]},
        cancel_event=None, chat_run_id="fixture", on_partial=partials.append)
    assert content == "Read now" and partials == ["Read now"]
    assert calls[0]["id"] == "t1" and json.loads(calls[0]["function"]["arguments"]) == {"path": "report.md"}
    client.close()


def test_deepseek_stream_metadata_is_not_rendered():
    from backend.routes.worker_routes import _stream_worker_chat_completion_round
    chunks = [NS(choices=[NS(delta=NS(reasoning_content="private ", content=None))]),
              NS(choices=[NS(delta=NS(reasoning_content="reasoning", content="Visible reply"))])]
    client = NS(chat=NS(completions=NS(create=lambda **kw: iter(chunks))))
    partials, metadata = [], {}
    content, _ = _stream_worker_chat_completion_round(client=client, kwargs={}, cancel_event=None,
        chat_run_id="fixture", on_partial=partials.append, assistant_metadata=metadata)
    assert content == "Visible reply" and partials == ["Visible reply"]
    assert metadata == {"reasoning_content": "private reasoning"}


def test_claude_stream_close_cancels_response_without_closing_shared_client():
    closed = []
    class Wire(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"partial"}}\n\n'
            yield b'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"never"}}\n\n'
        def close(self):
            closed.append(True)
    transport = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Wire())))
    client = AnthropicClient(api_key="fixture", base_url="https://api.anthropic.com/v1", http_client=transport)
    stream = client.chat.completions.create(model="fixture", messages=[{"role":"user","content":"Hi"}], stream=True)
    assert next(stream).choices[0].delta.content == "partial"
    stream.close()
    assert closed and list(stream) == [] and not transport.is_closed
    client.close()


def test_frozen_route_has_no_secret_and_never_rereads_default(isolated, monkeypatch):
    client = api()
    save_api(client)
    client.put("/api/settings", json={"model_routes": {"worker": {
        "provider_id": "claude", "model": "model-before", "enabled": True}}})
    frozen = clients.snapshot_model_route("worker")
    assert frozen["model"] == "model-before" and "fixture-secret-do-not-return" not in json.dumps(frozen)
    client.put("/api/settings", json={"model_routes": {"worker": {
        "provider_id": "default_openrouter", "model": "model-after", "enabled": True}}})
    captured = []
    monkeypatch.setattr(clients, "_build_client_from_provider", lambda p, **kw: captured.append((p, kw)) or "client")
    def no_global_route(*a):
        raise AssertionError("A frozen Run must not read the global model route")
    monkeypatch.setattr(clients, "resolve_model_route", no_global_route)
    route = clients.resolve_openai_route("worker", binding=frozen)
    assert route["model"] == "model-before" and route["provider_type"] == "anthropic"
    assert captured[0][1]["api_key_override"] == "fixture-secret-do-not-return"


def test_unbound_route_reads_selection_once(monkeypatch):
    seen = []
    def route(*args):
        seen.append("route")
        return {"model": "m", "provider_id": "p", "api_key": "fixture", "provider": {"provider_type": "anthropic"}}
    monkeypatch.setattr(clients, "resolve_model_route", route)
    monkeypatch.setattr(clients, "_build_client_from_provider", lambda *a, **kw: "client")
    assert clients.resolve_openai_route("worker")["model"] == "m"
    assert seen == ["route"]
