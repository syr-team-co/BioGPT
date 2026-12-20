import http.client
import json
import os
import shlex
from contextlib import contextmanager
from urllib.parse import urlsplit

import pytest

from backend.services.shared import codex_model_bridge as bridge
from backend.services.shared import model_http_pool as pooling
from backend.services.shared.model_request_budget import (
    ConnectionAttemptsExhausted,
    ModelReplyTimeout,
    ModelTransportError,
    RequestBudget,
    RequestPolicy,
)


def _post(url, token, payload=None, extra_headers=None):
    parsed = urlsplit(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        conn.request(
            "POST",
            "/v1/responses",
            json.dumps(payload if payload is not None else {"model": "fixture", "input": []}),
            {"Authorization": "Bearer " + token, "Content-Type": "application/json", **(extra_headers or {})},
        )
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _network_fixture(monkeypatch, outcomes):
    import requests

    calls = []

    class Response:
        headers = {"Content-Type": "text/event-stream"}

        def __init__(self, value):
            self.status_code = value if isinstance(value, int) else 200
            self.value = value

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

        def iter_content(self, **kwargs):
            if isinstance(self.value, bytes):
                yield self.value
                return
            if self.value == "partial":
                yield b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
                raise requests.ConnectionError("secret upstream diagnostics")
            yield b'data: {"type":"response.completed"}\n\n'

    class Session:
        def post(self, url, **kwargs):
            calls.append(kwargs)
            value = outcomes.pop(0)
            if isinstance(value, Exception):
                raise value
            return Response(value)

    @contextmanager
    def network(url, **kwargs):
        yield Session()

    monkeypatch.setattr(pooling, "cancellable_requests_session", network)
    monkeypatch.setattr(bridge.CodexOAuthChatClient, "_headers", lambda _: {})
    return calls


def test_only_standalone_native_blocks_are_removed_before_forwarding(monkeypatch):
    calls = _network_fixture(monkeypatch, [200])

    def message(role, *texts):
        return {"type": "message", "role": role,
                "content": [{"type": "input_text", "text": text} for text in texts]}

    catalog = "<skills_instructions>old catalog</skills_instructions>"
    rules = "<permissions instructions>read-only</permissions instructions>"
    skill = "<skill>CLI auto-injected</skill>"
    specialist = f"BioGPT uses /workspace/skills/plot/SKILL.md, not {catalog}"
    host_input = json.dumps([{"role": "user", "content": skill}, {"role": "tool", "content": catalog}])
    image = {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
    user_input = message("user", host_input)
    user_input["content"].append(image)
    history = [
        message("developer", specialist, catalog, rules),
        message("developer", "<plugins_instructions>ignored</plugins_instructions>"),
        message("developer", "<recommended_plugins>ignored</recommended_plugins>"),
        message("user", skill, "<plugin>ignored</plugin>"),
        user_input,
        {"type": "function_call_output", "output": skill},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": catalog}]},
    ]
    with bridge.model_bridge({}, model="fixture") as endpoint:
        status, _ = _post(*endpoint, payload={"model": "fixture", "input": history, "instructions": specialist})
    assert status == 200
    body = calls[0]["json"]
    assert body["instructions"] == specialist
    assert body["input"] == [message("developer", specialist, rules), *history[4:]]


def _native_answer(index):
    action = ({"tool": "read_file", "arguments": {"path": "/workspace/skills/biogpt-only/SKILL.md"}}
              if index == 0 else {"tool": "__final__", "answer": f"answer-{index}"})
    text = json.dumps({"action": action})
    item = {"type": "message", "id": f"msg_{index}", "role": "assistant",
            "content": [{"type": "output_text", "text": text}]}
    events = [
        {"type": "response.created", "response": {"id": f"resp_{index}"}},
        {"type": "response.output_item.added", "item": {**item, "content": []}},
        {"type": "response.output_text.delta", "delta": text},
        {"type": "response.output_item.done", "item": item},
        {"type": "response.completed", "response": {"id": f"resp_{index}", "status": "completed", "output": [item]}},
    ]
    return b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)


@pytest.mark.skipif(not os.getenv("BIOGPT_TEST_CODEX_CLI"), reason="requires an explicit local Codex binary")
@pytest.mark.parametrize("legacy", [False, True])
def test_actual_codex_skill_isolation_on_start_reuse_and_resume(monkeypatch, tmp_path, legacy):
    """Real app-server and loopback bridge, synthetic SSE only, no credentials."""
    from backend.services.shared import codex_resume_service as native
    from backend.services.shared import native_model_session as state
    from backend.services.shared.native_process_pool import NativeProcessPool

    home = tmp_path / "account"
    skill = home / "skills" / "unrelated-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: unrelated-skill\ndescription: UNRELATED_CATALOG_MARKER\n---\nHOST_ONLY_BODY")
    plugin = home / "plugins/cache/test-market/test-addon/1.0.0"
    (plugin / ".codex-plugin").mkdir(parents=True)
    (plugin / ".codex-plugin/plugin.json").write_text(json.dumps({
        "name": "test-addon", "version": "1.0.0", "skills": "./skills/"
    }))
    addon_skill = plugin / "skills/addon-skill/SKILL.md"
    addon_skill.parent.mkdir(parents=True)
    addon_skill.write_text("---\nname: addon-skill\ndescription: ADDON_MARKER\n---\nUnused")
    config = home / "config.toml"
    original = ('[plugins."test-addon@test-market"]\nenabled = true\n'
                "[features]\nplugins = true\n[skills]\ninclude_instructions = true\n[skills.bundled]\nenabled = true\n")
    config.write_text(original)
    provider = {"command": shlex.quote(os.environ["BIOGPT_TEST_CODEX_CLI"]),
                "oauth_auth_file": str(home / "auth.json"), "base_url": "http://127.0.0.1:1"}
    monkeypatch.setattr(state, "ROOT", tmp_path / "cursors")
    monkeypatch.setattr(state, "work_root", lambda: tmp_path / "work")
    pool = NativeProcessPool()
    monkeypatch.setattr(native, "PROCESS_POOL", pool)
    calls = _network_fixture(monkeypatch, [_native_answer(i) for i in range(3)])
    before_filter = []
    original_filter = bridge._without_native_capabilities

    def capture(items):
        before_filter.append(json.dumps(items))
        return original_filter(items)

    monkeypatch.setattr(bridge, "_without_native_capabilities", capture)
    messages = [
        {"role": "system", "content": "Specialist: /workspace/skills/biogpt-only/SKILL.md"},
        {"role": "user", "content": "question-0"},
    ]
    tools = [{"type": "function", "function": {
        "name": "read_file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }}]
    threads = []
    isolation = native._NATIVE_SKILL_OVERRIDES
    try:
        for i in range(3):
            monkeypatch.setattr(native, "_NATIVE_SKILL_OVERRIDES", {} if legacy and not i else isolation)
            if i == 2:
                pool.discard_matching(lambda key: True)  # force disk resume
                messages.append({"role": "user", "content": "question-2 $unrelated-skill"})
            reply = native.complete(provider, {
                "model": "gpt-5.4", "messages": messages, "tools": tools, "max_retries": 1,
                "_syrbiogpt_total_timeout_seconds": 20,
                "_syrbiogpt_session": {"scope": ["isolation", "chat"], "turn_id": "b" if i == 2 else "a"},
            })
            threads.append(reply.id)
            if i == 0:
                tool = reply.choices[0].message.tool_calls[0]
                assert tool.function.name == "read_file"
                assert json.loads(tool.function.arguments) == {"path": "/workspace/skills/biogpt-only/SKILL.md"}
                messages.extend([
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": tool.id, "type": tool.type, "function": vars(tool.function)}
                    ]},
                    {"role": "tool", "tool_call_id": tool.id, "content": "BIOGPT_SKILL_RECEIPT"},
                ])
            else:
                assert reply.choices[0].message.content == f"answer-{i}"
                messages.append({"role": "assistant", "content": f"answer-{i}"})
    finally:
        pool.close()
    assert config.read_text() == original and skill.exists()
    assert len(set(threads)) == 1 and len(calls) == 3
    if legacy:
        assert "UNRELATED_CATALOG_MARKER" in before_filter[0]
        assert "ADDON_MARKER" in before_filter[0]
    else:
        assert all("<skills_instructions>" not in request for request in before_filter)
    for i, call in enumerate(calls):
        body = call["json"]
        wire = json.dumps(body)
        assert "biogpt-only/SKILL.md" in wire and "read_file" in wire
        assert "question-0" in wire
        assert wire.count("BIOGPT_SKILL_RECEIPT") == (1 if i else 0)
        if i == 2:
            assert "$unrelated-skill" in wire
        assert "<permissions instructions>" in wire
        assert "UNRELATED_CATALOG_MARKER" not in wire
        assert "ADDON_MARKER" not in wire
        assert "HOST_ONLY_BODY" not in wire
        assert "<skills_instructions>" not in wire and "<plugins_instructions>" not in wire
        assert "tools" not in body


def test_bridge_recovers_connection_errors_under_one_budget_with_same_payload(monkeypatch):
    import requests

    calls = _network_fixture(
        monkeypatch,
        [requests.ConnectTimeout("secret"), requests.exceptions.SSLError("secret"), 200],
    )
    progress = []
    budget = RequestBudget(RequestPolicy(max_attempts=3), progress=progress.append)
    monkeypatch.setattr(budget, "wait_before_retry", lambda: None)
    with bridge.model_bridge({}, model="fixture", budget=budget) as (url, token):
        status, response = _post(url, token)
    assert status == 200 and b"response.completed" in response
    assert len(calls) == budget.attempts == 3
    assert all(c["json"] == calls[0]["json"] for c in calls)
    assert all(c["timeout"] == (10, 180) for c in calls)
    assert "secret" not in json.dumps(progress)
    assert any("3/3" in event["message"] for event in progress)


def test_official_cache_hint_is_host_scoped_stable_across_turns_and_processes(monkeypatch):
    calls = _network_fixture(monkeypatch, [200, 200, 200, 200])
    with bridge.model_bridge({}, model="fixture", host_scope="run-a") as endpoint:
        assert _post(*endpoint, payload={"model": "fixture", "input": [],
                     "prompt_cache_key": "native-key-a"})[0] == 200
        endpoint.bind_turn(budget=RequestBudget())
        assert _post(*endpoint, payload={"model": "fixture", "input": [{"role": "user", "content": "result"}],
                     "prompt_cache_key": "native-key-b"})[0] == 200
    # A cold process can resume the same durable host scope without changing
    # affinity. A different Run must not inherit it even with the same model.
    with bridge.model_bridge({}, model="fixture", host_scope="run-a") as endpoint:
        assert _post(*endpoint)[0] == 200
    with bridge.model_bridge({}, model="fixture", host_scope="run-b") as endpoint:
        assert _post(*endpoint)[0] == 200
    keys = [call["json"]["prompt_cache_key"] for call in calls]
    assert keys[0] == keys[1] == keys[2] and keys[3] != keys[0]
    assert [call["headers"]["session-id"] for call in calls] == keys
    assert all(len(key) == 64 and all(char in "0123456789abcdef" for char in key) for key in keys)
    assert all("run-" not in key and "native-key" not in key for key in keys)


@pytest.mark.parametrize("base_url", [
    "https://example.test/backend-api/codex", "http://chatgpt.com/backend-api/codex",
    "https://chatgpt.com.evil.test/backend-api/codex", "https://chatgpt.com/v1",
    "https://user@chatgpt.com/backend-api/codex", "https://chatgpt.com:444/backend-api/codex",
    "https://chatgpt.com/backend-api/codex?custom=true",
])
def test_custom_endpoint_keeps_request_shape_without_cache_hint(monkeypatch, base_url):
    calls = _network_fixture(monkeypatch, [200])
    with bridge.model_bridge({"base_url": base_url}, model="fixture", host_scope="run-a") as endpoint:
        assert _post(*endpoint, payload={"model": "fixture", "input": [], "prompt_cache_key": "untrusted"},
                     extra_headers={"session_id": "untrusted", "X-Custom": "do-not-forward"})[0] == 200
    assert calls[0]["json"] == {"model": "fixture", "input": [], "store": False, "stream": True}
    assert calls[0]["headers"] == {}


@pytest.mark.parametrize("host_scope", [None, "", 12, {}, "x" * 257, "run\nnext", "run/name", "项目"])
def test_missing_or_invalid_host_scope_does_not_forward_native_cache_key(monkeypatch, host_scope):
    calls = _network_fixture(monkeypatch, [200])
    with bridge.model_bridge({}, model="fixture", host_scope=host_scope) as endpoint:
        assert _post(*endpoint, payload={"model": "fixture", "input": [], "prompt_cache_key": "untrusted"})[0] == 200
    assert "prompt_cache_key" not in calls[0]["json"]
    assert "session-id" not in calls[0]["headers"]


def test_cache_hint_separates_models():
    official = "https://chatgpt.com/backend-api/codex"
    assert bridge._prompt_cache_key(official, "run-a", "first") != bridge._prompt_cache_key(official, "run-a", "second")
    assert bridge._prompt_cache_key(official, "run-a", None) is None
    assert bridge._prompt_cache_key(official, "run-a", "x" * 129) is None


def test_cache_hint_does_not_relax_selected_model_guard(monkeypatch):
    calls = _network_fixture(monkeypatch, [])
    with bridge.model_bridge({}, model="fixture", host_scope="run-a") as endpoint:
        assert _post(*endpoint, payload={"model": "other-model", "input": [],
                     "prompt_cache_key": "native-choice"})[0] == 403
    assert not calls


def test_cache_hint_does_not_change_retries_or_forward_native_headers(monkeypatch):
    import requests
    calls = _network_fixture(monkeypatch, [requests.ConnectTimeout(), 200])
    budget = RequestBudget(RequestPolicy(max_attempts=2))
    monkeypatch.setattr(budget, "wait_before_retry", lambda: None)
    with bridge.model_bridge({}, model="fixture", host_scope="run-a", budget=budget) as endpoint:
        assert _post(*endpoint, extra_headers={"session-id": "native-session", "session_id": "native-session",
                                              "X-Request-ID": "native-id"})[0] == 200
    assert len(calls) == budget.attempts == 2
    assert calls[0]["json"] == calls[1]["json"]
    assert "prompt_cache_key" in calls[0]["json"]
    assert calls[0]["headers"] == calls[1]["headers"] == {"session-id": calls[0]["json"]["prompt_cache_key"]}


def test_cache_affinity_header_preserves_host_owned_authentication(monkeypatch):
    calls = _network_fixture(monkeypatch, [200])
    host_headers = {"Authorization": "Bearer host-fixture", "chatgpt-account-id": "host-account"}
    monkeypatch.setattr(bridge.CodexOAuthChatClient, "_headers", lambda _: host_headers)
    with bridge.model_bridge({}, model="fixture", host_scope="run-auth") as endpoint:
        assert _post(*endpoint, extra_headers={"session-id": "native-choice", "chatgpt-account-id": "native-account",
                                              "Cookie": "native-cookie", "X-Custom": "native-extra"})[0] == 200
    assert calls[0]["headers"] == {**host_headers, "session-id": calls[0]["json"]["prompt_cache_key"]}
    assert "session-id" not in host_headers  # no mutation of reusable auth dictionaries


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_temporary_http_errors_retry_before_forwarding_headers(monkeypatch, status):
    calls = _network_fixture(monkeypatch, [status, 200])
    budget = RequestBudget()
    monkeypatch.setattr(budget, "wait_before_retry", lambda: None)
    with bridge.model_bridge({}, model="fixture", budget=budget) as (url, token):
        assert _post(url, token)[0] == 200
    assert len(calls) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_authentication_and_nontransient_rejection_are_not_retried(monkeypatch, status):
    calls = _network_fixture(monkeypatch, [status])
    budget = RequestBudget()
    with bridge.model_bridge({}, model="fixture", budget=budget) as (url, token):
        assert _post(url, token)[0] == status
    assert len(calls) == budget.attempts == 1
    with pytest.raises(ModelTransportError, match=f"HTTP {status}.*Not retried"):
        budget.check()


def test_stream_reconnect_cannot_reset_or_multiply_shared_attempt_limit(monkeypatch):
    calls = _network_fixture(monkeypatch, ["partial", 200])
    budget = RequestBudget(RequestPolicy(max_attempts=2))
    with bridge.model_bridge({}, model="fixture", budget=budget, host_scope="run-reconnect") as (url, token):
        status, response = _post(url, token)
        assert status == 200 and b"partial" in response and b"response.completed" not in response
        assert _post(url, token)[0] == 200  # Native client retries the incomplete stream.
        assert _post(url, token)[0] == 504  # No third upstream request is sent.
    assert len(calls) == budget.attempts == 2
    assert calls[0]["json"]["prompt_cache_key"] == calls[1]["json"]["prompt_cache_key"]
    with pytest.raises(ConnectionAttemptsExhausted):
        budget.check()


def test_partial_stream_without_native_repost_expires_handoff_not_total_budget(monkeypatch):
    calls = _network_fixture(monkeypatch, ["partial"])
    now = [0.0]
    budget = RequestBudget(RequestPolicy(idle_seconds=180, total_seconds=900,
                                         retry_wait_seconds=30), clock=lambda: now[0])
    with bridge.model_bridge({}, model="fixture", budget=budget) as endpoint:
        status, response = _post(*endpoint)
        assert status == 200 and b"partial" in response
        assert budget.phase == "retry_wait"
        now[0] = 31
        with pytest.raises(ModelReplyTimeout, match="retry handoff stalled"):
            budget.check()
    assert len(calls) == budget.attempts == 1


def test_connect_attempt_exhaustion_has_specific_error_not_generic_timeout(monkeypatch):
    import requests

    calls = _network_fixture(monkeypatch, [requests.ConnectTimeout(), requests.ConnectTimeout()])
    budget = RequestBudget(RequestPolicy(max_attempts=2))
    monkeypatch.setattr(budget, "wait_before_retry", lambda: None)
    with bridge.model_bridge({}, model="fixture", budget=budget) as (url, token):
        status, response = _post(url, token)
        assert status == 504 and b"2/2" in response
    assert len(calls) == 2
    with pytest.raises(ConnectionAttemptsExhausted, match="connection timed out"):
        budget.check()


def test_read_timeout_is_a_stalled_reply_not_thirty_new_connection_attempts(monkeypatch):
    import requests

    calls = _network_fixture(monkeypatch, [requests.ReadTimeout()])
    budget = RequestBudget()
    with bridge.model_bridge({}, model="fixture", budget=budget) as (url, token):
        assert _post(url, token)[0] == 504
    assert len(calls) == 1
    with pytest.raises(ModelReplyTimeout, match="reply stalled"):
        budget.check()


def test_raw_urllib3_protocol_failure_is_recoverable_under_the_same_budget(monkeypatch):
    from urllib3.exceptions import ProtocolError

    calls = _network_fixture(monkeypatch, [ProtocolError("wire reset"), 200])
    budget = RequestBudget()
    monkeypatch.setattr(budget, "wait_before_retry", lambda: None)
    with bridge.model_bridge({}, model="fixture", budget=budget) as (url, token):
        assert _post(url, token)[0] == 200
    assert len(calls) == 2


def test_cancel_during_backoff_stops_before_another_upstream_attempt(monkeypatch):
    import threading

    import requests

    calls = _network_fixture(monkeypatch, [requests.ConnectTimeout()])
    stop = threading.Event()
    budget = RequestBudget(cancel=stop)
    timer = threading.Timer(0.1, stop.set)
    with bridge.model_bridge({}, model="fixture", budget=budget, host_scope="run-cancel") as (url, token):
        timer.start()
        assert _post(url, token)[0] == 502
    timer.cancel()
    assert len(calls) == 1
    with pytest.raises(InterruptedError):
        budget.check()


def test_loopback_bridge_requires_private_token_preserves_model_and_strips_native_tools(
    monkeypatch,
):
    calls = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "text/event-stream"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, **kwargs):
            yield b'data: {"type":"response.completed"}\n\n'

        def close(self):
            pass

    class Session:
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

    @contextmanager
    def network(url, **kwargs):
        yield Session()

    monkeypatch.setattr(pooling, "cancellable_requests_session", network)
    monkeypatch.setattr(
        bridge.CodexOAuthChatClient,
        "_headers",
        lambda _: {"Authorization": "Bearer upstream-fixture"},
    )
    with bridge.model_bridge({}, model="selected-model") as (url, token):
        parsed = urlsplit(url)

        def send(authorization):
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port)
            conn.request(
                "POST",
                "/v1/responses",
                json.dumps(
                    {
                        "model": "selected-model",
                        "input": [],
                        "instructions": "host rules",
                        "tools": [{"type": "function", "name": "shell"}],
                        "tool_choice": "auto",
                        "parallel_tool_calls": True,
                    }
                ),
                {"Authorization": authorization, "Content-Type": "application/json"},
            )
            response = conn.getresponse()
            result = response.status, response.read()
            conn.close()
            return result

        assert send("Bearer wrong")[0] == 403 and not calls
        status, body = send("Bearer " + token)
        assert status == 200 and b"response.completed" in body
    payload = calls[0][1]["json"]
    assert payload == {
        "model": "selected-model",
        "input": [],
        "instructions": "host rules",
        "store": False,
        "stream": True,
    }
    assert token not in json.dumps(calls)


@pytest.mark.parametrize("wire", ["plain", "gzip", "chunked"])
def test_bridge_forwards_first_sse_bytes_without_waiting_for_upstream_eof(monkeypatch, wire):
    """A proxy may dechunk SSE; the model must receive events before EOF."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import requests

    release = threading.Event()

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            if wire == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            if wire == "gzip":
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            import zlib

            compressor = zlib.compressobj(wbits=31) if wire == "gzip" else None

            def emit(data, final=False):
                if compressor:
                    data = compressor.compress(data) + compressor.flush(
                        zlib.Z_FINISH if final else zlib.Z_SYNC_FLUSH
                    )
                if wire == "chunked":
                    self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                    if final:
                        self.wfile.write(b"0\r\n\r\n")
                else:
                    self.wfile.write(data)
                self.wfile.flush()

            emit(b'data: {"type":"response.created"}\n\n')
            release.wait(3)
            emit(b'data: {"type":"response.completed"}\n\n', final=True)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        bridge, "_provider_base_url", lambda _: f"http://127.0.0.1:{upstream.server_port}"
    )
    monkeypatch.setattr(bridge.CodexOAuthChatClient, "_headers", lambda _: {})

    @contextmanager
    def network(_url, **kwargs):
        with requests.Session() as session:
            session.trust_env = False
            yield session

    monkeypatch.setattr(pooling, "cancellable_requests_session", network)
    try:
        with bridge.model_bridge({}, model="fixture") as (url, token):
            parsed = urlsplit(url)
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=0.7)
            try:
                conn.request(
                    "POST",
                    "/v1/responses",
                    json.dumps({"model": "fixture", "input": []}),
                    {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                )
                response = conn.getresponse()
                assert response.status == 200
                assert response.read(1) == b"d"
                release.set()
                assert b"response.completed" in response.read()
            finally:
                release.set()
                conn.close()
    finally:
        release.set()
        upstream.shutdown()
        upstream.server_close()
        thread.join(timeout=2)
