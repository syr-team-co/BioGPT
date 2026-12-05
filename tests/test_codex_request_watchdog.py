import json
import threading
import time
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker.worker_agent_loop_service import _OpenAICompleter
from backend.services.shared.cancellable_request import CancellableRequest
from backend.services.shared.codex_request_monitor import monitored_request
from backend.services.shared.model_request_budget import RequestBudget, RequestPolicy, ModelReplyTimeout
from backend.services.shared import performance_trace as trace


def test_watchdog_unblocks_waiter_even_when_transport_ignores_cancellation(tmp_path, monkeypatch):
    monkeypatch.setenv("BIOGPT_PERFORMANCE_DIR", str(tmp_path))
    release = threading.Event()
    controls = []

    def create(**kwargs):
        controls.append(kwargs["_syrbiogpt_request_control"])
        kwargs["_syrbiogpt_register_cancel_callback"](lambda:release.wait(4))
        budget = RequestBudget(RequestPolicy(idle_seconds=.2, total_seconds=2))
        with monitored_request(kwargs, budget):
            budget.begin_attempt();budget.connected()
            release.wait(4)  # Simulate a blocked HTTP/stdin/provider callback.
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="LATE",tool_calls=None))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    before = time.monotonic()
    try:
        with trace.trace_scope("task_agent", "watchdog-isolated-test"):
            with pytest.raises(ModelReplyTimeout):
                _OpenAICompleter(client,"fake",codex_oauth=True)([],use_tools=False)
        assert time.monotonic() - before < 2
        assert controls[0].done.is_set()
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            events = [json.loads(line) for p in tmp_path.glob("*.jsonl") for line in p.read_text().splitlines()]
            if any(e["event"] == "model.timeout" for e in events):
                break
            time.sleep(.01)
        timeout = next(e for e in events if e["event"] == "model.timeout")
        assert timeout["phase"] == "waiting_response" and timeout["attempts"] == 1
        assert timeout["idle_limit_seconds"] == .2
        assert timeout["elapsed_seconds"] >= .2
    finally:
        release.set()


def test_expired_request_ignores_late_result_and_late_error():
    release = threading.Event()
    error = ModelReplyTimeout("expected timeout")
    control = CancellableRequest().start(lambda c:(release.wait(2),"late")[1])
    assert control.expire(error)
    assert control.done.is_set() and control.error is error
    release.set()
    time.sleep(.05)
    assert control.error is error and control.value is None


def test_concurrent_termination_is_idempotent_per_owned_process(monkeypatch):
    from backend.services.shared import claude_code_service as native
    entered, release = threading.Event(), threading.Event()
    signals = []

    class Proc:
        pid = 123456789
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self,timeout):
            entered.set();release.wait(1)
            self.returncode = 0
            return 0

    original = native.os.killpg

    def kill(pid,signal):
        if pid == Proc.pid:
            signals.append(signal)
            return
        return original(pid,signal)

    monkeypatch.setattr(native.os,"killpg",kill)
    proc = Proc()
    a = threading.Thread(target=native._terminate,args=(proc,))
    b = threading.Thread(target=native._terminate,args=(proc,))
    a.start()
    try:
        assert entered.wait(1)
        b.start();time.sleep(.05)
        release.set();a.join(2);b.join(2)
        assert proc.returncode == 0 and len(signals) == 1
    finally:
        release.set();a.join(2)
        if b.ident is not None:
            b.join(2)


def test_already_exited_group_is_still_reaped_after_esrch(monkeypatch):
    from backend.services.shared import claude_code_service as native

    class Proc:
        pid = 123456788
        returncode = None
        waited = 0

        def poll(self):
            return self.returncode

        def wait(self,timeout):
            self.waited += 1;self.returncode = 0
            return 0

    original = native.os.killpg

    def gone(pid,signal):
        if pid == Proc.pid:
            raise ProcessLookupError("already exited")
        return original(pid,signal)

    monkeypatch.setattr(native.os,"killpg",gone)
    proc = Proc();native._terminate(proc)
    assert proc.waited == 1 and proc.returncode == 0


def test_total_review_deadline_is_per_call_and_invalid_values_are_rejected():
    assert RequestPolicy.from_options({"_syrbiogpt_total_timeout_seconds":12}).total_seconds == 12
    for value in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            RequestPolicy.from_options({"_syrbiogpt_total_timeout_seconds":value})


def test_cancellation_wins_over_a_late_watchdog_expiry():
    control = CancellableRequest()
    control.cancel()
    assert not control.expire(ModelReplyTimeout("late timeout"))
    assert control.error is None


def test_direct_settings_client_has_a_waiter_even_when_connect_ignores_timeout(monkeypatch):
    from contextlib import contextmanager
    from backend.services.shared import openai_codex_oauth_service as provider
    release = threading.Event()

    class Session:
        def post(self,*a,**kw):
            release.wait(4)
            raise OSError("late transport failure")

    @contextmanager
    def session(_):
        yield Session()

    monkeypatch.setattr(provider,"build_requests_session",session)
    monkeypatch.setattr(provider.CodexOAuthChatClient,"_headers",lambda _: {})
    before = time.monotonic()
    try:
        with pytest.raises(ModelReplyTimeout):
            provider.CodexOAuthChatClient().chat.completions.create(
                model="fixture",messages=[],timeout=.2,max_retries=1)
        assert time.monotonic()-before < 2
    finally:
        release.set()


@pytest.mark.parametrize("mode", ["heartbeat", "completed_keepalive", "progress"])
def test_real_sse_obeys_semantic_idle_and_stops_at_completed_without_eof(monkeypatch, mode):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import requests
    from backend.services.shared import openai_codex_oauth_service as provider
    release = threading.Event()
    requests_seen = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self,*args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            requests_seen.append(1)
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.send_header("Connection","keep-alive")
            self.end_headers()

            def emit(value):
                self.wfile.write(b"data: "+json.dumps(value).encode()+b"\n\n")
                self.wfile.flush()

            try:
                emit({"type":"response.created"})
                if mode == "progress":
                    for _ in range(8):
                        if release.wait(.08):
                            return
                        emit({"type":"response.output_text.delta","delta":"x"})
                if mode != "heartbeat":
                    emit({"type":"response.completed","response":{"status":"completed","id":"fixture",
                        "output":[{"type":"message","phase":"final_answer","content":[
                            {"type":"output_text","text":"PROBE_OK"}]}]}})
                while not release.wait(.025):
                    self.wfile.write(b": heartbeat\n\n");self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()

    def session(_):
        value = requests.Session();value.trust_env = False
        return value

    monkeypatch.setattr(provider,"_provider_base_url",lambda _:f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(provider.CodexOAuthChatClient,"_headers",lambda _: {})
    monkeypatch.setattr(provider,"build_requests_session",session)
    complete = _OpenAICompleter(provider.CodexOAuthChatClient(),"fixture",codex_oauth=True,
                               request_options={"timeout":.3,"max_retries":1})
    before = time.monotonic()
    try:
        if mode == "heartbeat":
            with pytest.raises(ModelReplyTimeout):
                complete([],use_tools=False)
        else:
            assert complete([],use_tools=False) == ("PROBE_OK",None)
        elapsed = time.monotonic()-before
        assert elapsed < 2
        if mode == "progress":
            assert elapsed > .5  # Total > idle is allowed with real progress.
        assert len(requests_seen) == 1
    finally:
        release.set();server.shutdown();server.server_close();thread.join(2)
