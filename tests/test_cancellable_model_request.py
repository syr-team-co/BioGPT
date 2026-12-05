from types import SimpleNamespace
import threading
import time
import pytest
from backend.services.biolab.worker.worker_agent_loop_service import _OpenAICompleter


def reply(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])


@pytest.mark.parametrize('oauth', [True, False])
def test_pause_abandons_stalled_model_and_continue_retries_same_messages(oauth):
    started, released, paused, stopped, finished = [threading.Event() for _ in range(5)]
    requests, answers = [], []
    def create(**kw):
        requests.append(kw['messages'])
        if len(requests) == 1:
            if oauth:
                kw['_syrbiogpt_register_cancel_callback'](released.set)
            started.set()
            released.wait(3)
            return reply('late reply must never execute')
        return reply('resumed')
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    complete = _OpenAICompleter(client, 'test', codex_oauth=oauth)
    messages = [{'role': 'tool', 'content': 'saved result; must not repeat the tool'}]
    acknowledged = threading.Event()
    def should_pause():
        if paused.is_set():
            acknowledged.set()
        return paused.is_set()
    def run():
        try:
            answers.append(complete(messages, use_tools=False, should_pause=should_pause, should_stop=stopped.is_set))
        finally:
            finished.set()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        assert started.wait(2)
        paused.set()
        assert acknowledged.wait(1)
        time.sleep(.3)
        assert not finished.is_set() and len(requests) == 1
        paused.clear()
        assert finished.wait(2)
        assert answers == [('resumed', None)] and requests == [messages, messages]
    finally:
        stopped.set(); released.set(); paused.clear(); thread.join(2)


def test_stop_while_waiting_does_not_accept_late_response():
    started, release, stop = [threading.Event() for _ in range(3)]
    def create(**kw):
        started.set(); release.wait(3)
        return reply('late')
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    timer = threading.Thread(target=lambda: (started.wait(2), stop.set()), daemon=True)
    timer.start()
    before = time.monotonic()
    try:
        with pytest.raises(InterruptedError):
            _OpenAICompleter(client, 'test')([], use_tools=False, should_stop=stop.is_set)
        assert time.monotonic() - before < 1
    finally:
        release.set(); timer.join(2)


def test_real_stalled_sse_socket_is_closed_on_cancel(monkeypatch):
    import requests
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from backend.services.shared import openai_codex_oauth_service as provider
    from backend.services.shared.cancellable_request import CancellableRequest
    connected, release = threading.Event(), threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.flush()
            connected.set()
            release.wait(4)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(provider, '_provider_base_url', lambda _: f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setattr(provider.CodexOAuthChatClient, '_headers', lambda _: {})
    def session(_):
        value = requests.Session(); value.trust_env = False
        return value
    monkeypatch.setattr(provider, 'build_requests_session', session)
    client = provider.CodexOAuthChatClient()
    control = CancellableRequest().start(lambda c: client.chat.completions.create(model='fake', messages=[],
        _syrbiogpt_cancel_event=c, _syrbiogpt_register_cancel_callback=c.register))
    try:
        assert connected.wait(2)
        control.cancel()
        assert control.done.wait(1), 'Cancellation must close a stalled stream, not wait for its read timeout'
        assert control.is_set()
    finally:
        release.set(); server.shutdown(); server.server_close(); thread.join(2)


def test_loop_resume_does_not_replay_completed_tool(monkeypatch):
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    from test_worker_agent_loop_service import _mock_public_turn
    from copy import deepcopy
    waiting, paused, stop, resume_observed = [threading.Event() for _ in range(4)]
    requests, executed, outputs = [], [], []
    def create(**kw):
        requests.append(deepcopy(kw['messages']))
        if len(requests) == 1:
            return reply('{"tool":"list_dir","args":{"path":"/workspace"}}')
        if len(requests) == 2:
            waiting.set()
            while not kw['_syrbiogpt_cancel_event'].is_set():
                time.sleep(.01)
            return reply('{"tool":"run_shell","args":{"command":"MUST NOT RUN"}}')
        return reply('{"final":"Done from saved result"}')
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    _mock_public_turn(monkeypatch, _OpenAICompleter(client, 'test', codex_oauth=True))
    monkeypatch.setattr(agent, '_execute_tool', lambda ctx, name, args: (executed.append(name) or 0, 'saved receipt'))
    def pause():
        if paused.is_set():
            resume_observed.set()
        return paused.is_set()
    thread = threading.Thread(target=lambda: outputs.append(agent.run_worker_agent_turn(worker_id=42,
        worker=None, user_message='inspect', should_pause=pause, should_stop=stop.is_set)), daemon=True)
    thread.start()
    try:
        assert waiting.wait(2)
        paused.set()
        assert resume_observed.wait(1)
        time.sleep(.3)
        paused.clear()
        thread.join(3)
        assert outputs and outputs[0]['success']
        assert executed == ['list_dir'] and len(outputs[0]['tool_trace']) == 1
        assert requests[1] == requests[2]
    finally:
        stop.set(); paused.clear(); thread.join(2)
