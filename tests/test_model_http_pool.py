from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from types import SimpleNamespace

import httpx
import pytest

from backend.services.shared import model_http_pool as pooling
from backend.services.shared.cancellable_request import CancellableRequest


class Adapter:
    api_key = "test-key-not-real"
    base_url = "https://model.test/v1"

    def __init__(self, http_client=None):
        self.http_client = http_client

    def with_options(self, *, http_client, timeout):
        return Adapter(http_client)


@pytest.fixture
def pool(monkeypatch):
    made = []
    def factory(proxy):
        client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True})),
                              event_hooks={"response": [pooling._received_response]})
        made.append((proxy, client))
        return client
    value = pooling.ModelHTTPPool(factory=factory)
    monkeypatch.setattr(pooling, "_pool", value)
    monkeypatch.setattr(pooling, "get_effective_proxy", lambda target: "")
    monkeypatch.setattr(pooling, "_start_reaper", lambda: None)
    yield value, made
    value.close()


def test_sequential_model_rounds_reuse_connection_without_extra_hooks(pool):
    value, made = pool
    adapter = Adapter()
    for _ in range(4):
        with pooling.cancellable_http_client(adapter, scope=["project", "run-1"]) as clone:
            assert clone.http_client.get(adapter.base_url).json() == {"ok": True}
            assert len(clone.http_client.event_hooks["response"]) == 1
    assert len(made) == len(value.entries) == 1
    assert not made[0][1].is_closed


def test_provider_key_and_proxy_changes_retire_previous_scope_lease(pool, monkeypatch):
    _, made = pool
    adapter = Adapter()
    for key, proxy in [("one", ""), ("two", ""), ("two", "http://proxy.test:8000")]:
        adapter.api_key = key
        monkeypatch.setattr(pooling, "get_effective_proxy", lambda target, p=proxy: p)
        with pooling.cancellable_http_client(adapter, scope="run-1"):
            pass
    assert len(made) == 3
    assert made[0][1].is_closed and made[1][1].is_closed
    assert not made[2][1].is_closed
    assert made[-1][0] == "http://proxy.test:8000"


def test_conversations_and_runs_never_share_client(pool):
    _, made = pool
    for scope in ["chat-A", "chat-B", "run-A", "run-B"]:
        with pooling.cancellable_http_client(Adapter(), scope=scope):
            pass
    assert len(made) == 4


def test_old_cancel_callbacks_cannot_close_reused_connection(pool, monkeypatch):
    callbacks, closed = [], []
    monkeypatch.setattr(pooling, "close_response", lambda response: closed.append(response))
    for _ in range(3):
        with pooling.cancellable_http_client(Adapter(), scope="same-run", register_cancel=callbacks.append) as clone:
            clone.http_client.get("https://model.test")
            for callback in callbacks[:-1]:
                callback()
    for callback in callbacks:
        callback()
    assert len(callbacks) == 3
    assert closed == []
    assert not pool[1][0][1].is_closed


def test_busy_scope_gets_private_lease_so_abandoned_request_is_not_reused(pool):
    value, made = pool
    with pooling.cancellable_http_client(Adapter(), scope="run") as first:
        with pooling.cancellable_http_client(Adapter(), scope="run") as second:
            assert first.http_client is not second.http_client
        assert second.http_client.is_closed
        assert not first.http_client.is_closed
    with pooling.cancellable_http_client(Adapter(), scope="run") as third:
        assert first.http_client is third.http_client
    assert len(made) == 2 and len(value.entries) == 1


def test_config_change_does_not_cancel_inflight_old_request(pool):
    adapter = Adapter()
    with pooling.cancellable_http_client(adapter, scope="run") as old:
        adapter.api_key = "rotated"
        with pooling.cancellable_http_client(adapter, scope="run") as current:
            assert not old.http_client.is_closed
        assert not old.http_client.is_closed
    assert old.http_client.is_closed
    assert not current.http_client.is_closed


def test_idle_ttl_and_capacity_bound_without_closing_active_requests():
    clock = [1.0]
    value = pooling.ModelHTTPPool(clock=lambda: clock[0], idle_seconds=5, max_entries=2,
                                  factory=lambda _: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    try:
        key_a, a, _ = value.acquire("A", "c", "")
        key_b, b, _ = value.acquire("B", "c", "")
        key_c, c, _ = value.acquire("C", "c", "")
        assert len(value.entries) == 2 and c.retired
        value.release(key_c, c)
        assert c.client.is_closed
        value.release(key_a, a)
        clock[0] += 6
        value.reap()
        assert a.client.is_closed and not b.client.is_closed
        assert len(value.entries) == 1
        value.release(key_b, b)
    finally:
        value.close()


def test_exception_releases_lease_and_closes_open_response(pool):
    with pytest.raises(RuntimeError):
        with pooling.cancellable_http_client(Adapter(), scope="run") as first:
            raise RuntimeError("provider rejected")
    with pooling.cancellable_http_client(Adapter(), scope="run") as second:
        assert first.http_client is second.http_client


def test_native_transport_and_doubles_without_options_are_unchanged(pool):
    native = SimpleNamespace(supports_host_controls=True)
    with pooling.cancellable_http_client(native, scope="native") as client:
        assert client is native
    assert not pool[1]


@contextmanager
def local_server():
    connected = {"/a": threading.Event(), "/b": threading.Event()}
    releases = {"/a": threading.Event(), "/b": threading.Event()}
    ports = []
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *args):
            pass
        def do_GET(self):
            ports.append(self.client_address[1])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.flush()
            if self.path in connected:
                connected[self.path].set()
                releases[self.path].wait(3)
            try:
                self.wfile.write(b"ok")
                self.wfile.flush()
            except OSError:
                pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", connected, releases, ports
    finally:
        for event in releases.values():
            event.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_cancel_one_real_stalled_http_request_does_not_cancel_another(monkeypatch):
    value = pooling.ModelHTTPPool()
    monkeypatch.setattr(pooling, "_pool", value)
    monkeypatch.setattr(pooling, "get_effective_proxy", lambda target: "")
    monkeypatch.setattr(pooling, "_start_reaper", lambda: None)
    with local_server() as (url, connected, release, _):
        adapter = Adapter()
        adapter.base_url = url
        def call(control, name):
            with pooling.cancellable_http_client(adapter, scope=name, register_cancel=control.register) as clone:
                return clone.http_client.get(url + "/" + name).text
        first = CancellableRequest().start(lambda control: call(control, "a"))
        second = CancellableRequest().start(lambda control: call(control, "b"))
        try:
            assert connected["/a"].wait(2) and connected["/b"].wait(2)
            first.cancel()
            assert first.done.wait(1), "socket cancellation must not wait for read timeout"
            assert not second.done.is_set()
            release["/b"].set()
            assert second.done.wait(2) and second.value == "ok" and second.error is None
        finally:
            for event in release.values():
                event.set()
            first.done.wait(2)
            second.done.wait(2)
            value.close()


def test_requests_sessions_reuse_real_keepalive_and_deactivate_cancel_callbacks(monkeypatch):
    value = pooling.ModelHTTPPool(factory=pooling._requests_client)
    monkeypatch.setattr(pooling, "_requests_pool", value)
    monkeypatch.setattr(pooling, "get_effective_proxy", lambda target: "")
    monkeypatch.setattr(pooling, "_start_reaper", lambda: None)
    callbacks, closed = [], []
    monkeypatch.setattr(pooling, "close_response", lambda response: closed.append(response))
    with local_server() as (url, _, _, ports):
        try:
            for _ in range(3):
                with pooling.cancellable_requests_session(url, scope="codex-run", configuration={"account": "A"},
                                                          register_cancel=callbacks.append) as session:
                    assert session.get(url + "/ready", timeout=2).text == "ok"
            assert len(set(ports)) == 1
            for callback in callbacks:
                callback()
            assert len(callbacks) == 3 and not closed
        finally:
            value.close()


def test_httpx_uses_one_real_keepalive_connection_for_multiple_rounds(monkeypatch):
    value = pooling.ModelHTTPPool()
    monkeypatch.setattr(pooling, "_pool", value)
    monkeypatch.setattr(pooling, "get_effective_proxy", lambda target: "")
    monkeypatch.setattr(pooling, "_start_reaper", lambda: None)
    with local_server() as (url, _, _, ports):
        adapter = Adapter()
        adapter.base_url = url
        try:
            for _ in range(3):
                with pooling.cancellable_http_client(adapter, scope="one-run") as clone:
                    assert clone.http_client.get(url + "/ready").text == "ok"
            assert len(ports) == 3 and len(set(ports)) == 1
        finally:
            value.close()


def test_task_model_completer_uses_reusable_client_and_keeps_original_open(pool):
    from backend.services.biolab.worker.worker_agent_loop_service import _OpenAICompleter
    seen = []
    class CompletionAdapter(Adapter):
        def with_options(self, *, http_client, timeout):
            seen.append(http_client)
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs:
                SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=None))]))))
    complete = _OpenAICompleter(CompletionAdapter(), "fake")
    assert complete([], use_tools=False) == ("done", None)
    assert complete([], use_tools=False) == ("done", None)
    assert seen[0] is seen[1] and not seen[0].is_closed


class ChatAdapter(Adapter):
    def __init__(self, http_client=None, *, url="https://model.test/v1", path="/ready", seen=None):
        self.http_client, self.base_url, self.path = http_client, url, path
        self.seen = seen if seen is not None else []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def with_options(self, *, http_client, timeout):
        self.seen.append(http_client)
        return ChatAdapter(http_client, url=self.base_url, path=self.path, seen=self.seen)

    def create(self, **kwargs):
        clone = self
        class Stream:
            def __iter__(self):
                # Deliberately deferred until iteration: the pool lease must
                # cover the whole streaming round, not only create().
                text = clone.http_client.get(clone.base_url + clone.path).text
                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=[]))])
            def close(self):
                pass
        return Stream()


def test_specialist_chat_real_wrapper_reuses_clients_across_streaming_rounds(pool):
    from backend.routes import worker_routes as chat
    adapter, callbacks = ChatAdapter(), []
    for _ in range(3):
        text, calls = chat._stream_worker_chat_completion_round(client=adapter,
            kwargs={"model": "fake", "messages": []}, cancel_event=None,
            chat_run_id="same-chat-run", register_cancel_callback=callbacks.append)
        assert "ok" in text and calls == []
    assert len(adapter.seen) == 3 and adapter.seen[0] is adapter.seen[2]
    assert len(pool[1]) == 1 and not adapter.seen[0].is_closed
    for callback in callbacks:
        callback()
    assert not adapter.seen[0].is_closed


def test_specialist_chat_native_transport_never_uses_api_pool(pool):
    from backend.routes import worker_routes as chat
    class Native(ChatAdapter):
        supports_host_controls = True
        def with_options(self, **kwargs):
            pytest.fail("native route must retain native cancellation boundary")
        def create(self, **kwargs):
            assert "_syrbiogpt_register_cancel_callback" in kwargs
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="native reply", tool_calls=[]))])
    assert chat._stream_worker_chat_completion_round(client=Native(), kwargs={"messages": []},
        cancel_event=None, chat_run_id="native-chat") == ("native reply", [])
    assert not pool[1]


def test_cancel_chat_stream_does_not_cancel_another_chat(monkeypatch):
    from backend.routes import worker_routes as chat
    value = pooling.ModelHTTPPool()
    monkeypatch.setattr(pooling, "_pool", value)
    monkeypatch.setattr(pooling, "get_effective_proxy", lambda target: "")
    monkeypatch.setattr(pooling, "_start_reaper", lambda: None)
    with local_server() as (url, connected, release, _):
        def call(control, name):
            return chat._stream_worker_chat_completion_round(client=ChatAdapter(url=url, path="/" + name),
                kwargs={"messages": []}, cancel_event=control, chat_run_id="chat-" + name,
                register_cancel_callback=control.register)
        first = CancellableRequest().start(lambda control: call(control, "a"))
        second = CancellableRequest().start(lambda control: call(control, "b"))
        try:
            assert connected["/a"].wait(2) and connected["/b"].wait(2)
            first.cancel()
            assert first.done.wait(1)
            assert isinstance(first.error, chat.SpecialistChatRunAborted)
            assert not second.done.is_set()
            release["/b"].set()
            assert second.done.wait(2) and second.value == ("ok", []) and second.error is None
        finally:
            for event in release.values():
                event.set()
            first.done.wait(2)
            second.done.wait(2)
            value.close()
