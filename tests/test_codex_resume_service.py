import json
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from backend.services.shared import codex_model_bridge as bridge
from backend.services.shared import codex_resume_service as native
from backend.services.shared import native_model_session as state
from backend.services.shared.openai_codex_oauth_service import CodexOAuthChatClient


@pytest.fixture
def cli(monkeypatch, tmp_path):
    processes = []
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state.tempfile, "gettempdir", lambda: str(tmp_path / "work"))

    @contextmanager
    def local_bridge(*args, **kwargs):
        yield "http://127.0.0.1:1/v1", "fixture"

    monkeypatch.setattr(bridge, "model_bridge", local_bridge)

    def spawn(provider, cwd, local, *, policy=None):
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).parent / "fixtures/fake_codex_app_server.py")],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=sys.platform != "win32",
        )
        processes.append(proc)
        return proc

    monkeypatch.setattr(native, "_spawn", spawn)
    yield tmp_path
    for proc in processes:
        native._terminate(proc)
        assert proc.poll() is not None


def request(model="fixture"):
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "inspect"},
        ],
        "_syrbiogpt_session": {"scope": ["project", "run"], "turn_id": "turn"},
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ],
    }


@pytest.mark.parametrize('content', ['', None])
def test_codex_route_resumes_actual_thread_and_passes_only_new_tool_output(cli, content):
    kwargs = request()
    a = CodexOAuthChatClient().chat.completions.create(**kwargs)
    call = a.choices[0].message.tool_calls[0]
    assistant = {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments},
            }
        ],
    }
    kwargs["messages"] += [
        assistant,
        {"role": "tool", "tool_call_id": call.id, "content": "TOOL_RESULT_OK"},
    ]
    # Recreate the client like a backend restart; the private cursor is durable.
    b = CodexOAuthChatClient().chat.completions.create(**kwargs)
    assert a.id == b.id and b.choices[0].message.content == "done"
    saved = json.loads(next(cli.rglob("fixture-thread.json")).read_text())
    assert len(saved["inputs"]) == 2
    assert json.loads(saved["inputs"][1][0]["text"]) == [kwargs["messages"][-1]]


def test_actual_specialist_chat_loop_resumes_after_null_tool_message(cli, monkeypatch, tmp_path):
    from backend.routes import worker_routes as chat
    from backend.services.mapcore import binding
    monkeypatch.setattr(binding, 'resolve', lambda *a, **kw: None)
    monkeypatch.setattr(chat, '_worker_chat_control_tools', lambda *a: request()['tools'])
    monkeypatch.setattr(chat, '_execute_worker_tool', lambda **kw: {'ok': True, 'content': 'TOOL_RESULT_OK'})
    monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer', 'claims': [], 'reason': 'verified'})
    answer = chat._run_worker_chat_completion(
        client=CodexOAuthChatClient(), model_name='fixture', messages=request()['messages'],
        current_folder=str(tmp_path), worker_type='R', worker_name='Robin', worker_id=239,
        provider_type='openai_codex_oauth', user_message='inspect', chat_run_id='chr_fixture')
    assert answer == 'done'
    cursor = json.loads(next(cli.rglob('cursor.json')).read_text())
    assert cursor['last_delivery']['resumed'] and cursor['last_delivery']['messages_sent'] == 1
    assert len(cursor['native_sessions']) == 1


def test_actual_task_agent_loop_resumes_tool_context(cli, monkeypatch, tmp_path):
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    complete = agent._OpenAICompleter(CodexOAuthChatClient(), 'fixture', codex_oauth=True,
        request_options={'_syrbiogpt_session': request()['_syrbiogpt_session']})
    monkeypatch.setattr(agent, '_build_messages', lambda *a, **kw: request()['messages'])
    monkeypatch.setattr(agent, '_execute_tool', lambda *a, **kw: (0, 'TOOL_RESULT_OK'))
    reply, trace, stopped, _ = agent._run_loop(completer=complete, transport='native',
        worker_id=239, worker=None, user_message='inspect', roster_entry_id='test',
        mode='project-execution', project_path=str(tmp_path), ctx=object(), max_steps=4,
        on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert reply == 'done' and len(trace) == 1 and not stopped
    cursor = json.loads(next(cli.rglob('cursor.json')).read_text())
    assert cursor['last_delivery']['resumed'] and cursor['last_delivery']['messages_sent'] == 1


@pytest.mark.parametrize('surface', ['chat', 'task-agent'])
def test_both_surfaces_send_codex_specific_format_feedback_without_replaying_tools(cli, monkeypatch, tmp_path, surface):
    from copy import deepcopy
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    from backend.routes import worker_routes as chat
    from backend.services.mapcore import binding
    client, sent, executed = CodexOAuthChatClient(), [], []
    create = client.chat.completions.create
    def capture(**kwargs):
        sent.append(deepcopy(kwargs['messages']))
        return create(**kwargs)
    client.chat.completions.create = capture
    if surface == 'chat':
        monkeypatch.setattr(binding, 'resolve', lambda *a, **kw: None)
        monkeypatch.setattr(chat, '_worker_chat_control_tools', lambda *a: request()['tools'])
        def execute(**kwargs):
            executed.append(kwargs)
            return {'ok': True, 'content': 'TOOL_RESULT_OK'}
        monkeypatch.setattr(chat, '_execute_worker_tool', execute)
        monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer', 'claims': [], 'reason': 'verified'})
        reply = chat._run_worker_chat_completion(
            client=client, model_name='format-repair', messages=request()['messages'],
            current_folder=str(tmp_path), worker_type='R', worker_name='Robin', worker_id=239,
            provider_type='openai_codex_oauth', user_message='inspect', chat_run_id='chr_repair')
    else:
        complete = agent._OpenAICompleter(client, 'format-repair', codex_oauth=True,
            request_options={'_syrbiogpt_session': request()['_syrbiogpt_session']})
        monkeypatch.setattr(agent, '_build_messages', lambda *a, **kw: request()['messages'])
        monkeypatch.setattr(agent, '_execute_tool', lambda *a, **kw: (executed.append(a) or 0, 'TOOL_RESULT_OK'))
        reply, trace, stopped, _ = agent._run_loop(completer=complete, transport='native',
            worker_id=239, worker=None, user_message='inspect', roster_entry_id='test',
            mode='project-execution', project_path=str(tmp_path), ctx=object(), max_steps=4,
            on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
        assert len(trace) == 1 and not stopped
    assert reply == 'done' and len(executed) == 1 and len(sent) == 3
    assert sent[1][-1]['role'] == 'developer'
    assert 'Invalid JSON' in sent[1][-1]['content']
    assert 'arguments as an object' in sent[1][-1]['content']
    assert 'TOOL_RESULT_OK' in str(sent[2])


def test_codex_rejects_native_execution_and_cancels_waiting_turn(cli):
    with pytest.raises(RuntimeError, match="Unexpected native"):
        native.complete({}, request("native-tool"))
    stop = threading.Event()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    before = time.monotonic()
    with pytest.raises(InterruptedError):
        native.complete({}, {**request("wait"), "_syrbiogpt_cancel_event": stop})
    assert time.monotonic() - before < 3


def test_codex_reconnect_notification_can_recover_without_replaying_host_tools(cli):
    progress = []
    result = native.complete(
        {}, {**request("retry-success"), "_syrbiogpt_on_request_progress": progress.append}
    )
    assert result.choices[0].message.tool_calls[0].function.name == "read_file"
    assert any(row["phase"] == "reconnecting" for row in progress)
    saved = json.loads(next(cli.rglob("fixture-thread.json")).read_text())
    assert len(saved["inputs"]) == 1


def test_codex_terminal_error_still_fails_after_retry_notification(cli):
    with pytest.raises(RuntimeError, match="stream exhausted"):
        native.complete({}, request("retry-failure"))


def _append_verified_result(kwargs, response):
    call = response.choices[0].message.tool_calls[0]
    kwargs["messages"].extend([
        {"role": "assistant", "content": "", "tool_calls": [{"id": call.id, "type": "function",
          "function": {"name": call.function.name, "arguments": call.function.arguments}}]},
        {"role": "tool", "tool_call_id": call.id, "content": "TOOL_RESULT_OK"},
    ])


def test_same_run_reuses_pid_and_old_cancel_cannot_kill_next_turn(cli, monkeypatch):
    processes, callbacks = [], []
    spawn = native._spawn
    def tracked(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        processes.append(proc)
        return proc
    monkeypatch.setattr(native, "_spawn", tracked)
    kwargs = {**request(), "_syrbiogpt_register_cancel_callback": callbacks.append}
    first = native.complete({}, kwargs)
    _append_verified_result(kwargs, first)
    for old_callback in list(callbacks):
        old_callback()
    second = native.complete({}, kwargs)
    assert second.choices[0].message.content == "done"
    assert len(processes) == 1 and processes[0].poll() is None


def test_changed_system_restarts_pid_but_resumes_committed_thread(cli, monkeypatch):
    processes = []
    spawn = native._spawn
    def tracked(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        processes.append(proc)
        return proc
    monkeypatch.setattr(native, "_spawn", tracked)
    kwargs = request()
    first = native.complete({}, kwargs)
    _append_verified_result(kwargs, first)
    kwargs["messages"][0] = {"role": "system", "content": "new safety rules"}
    second = native.complete({}, kwargs)
    assert first.id == second.id
    assert len(processes) == 2 and processes[0].poll() is not None


def test_bridge_cache_scope_tracks_durable_host_cursor_not_process_or_turn(cli, monkeypatch):
    scopes = []

    @contextmanager
    def local_bridge(*args, **kwargs):
        scopes.append(kwargs.get("host_scope"))
        yield "http://127.0.0.1:1/v1", "fixture"

    monkeypatch.setattr(bridge, "model_bridge", local_bridge)
    kwargs = request()
    first = native.complete({}, kwargs)
    _append_verified_result(kwargs, first)
    kwargs["messages"][0] = {"role": "system", "content": "updated safety rules"}
    second = native.complete({}, kwargs)
    other = request()
    other["_syrbiogpt_session"] = {"scope": ["project", "another-run"], "turn_id": "other-turn"}
    native.complete({}, other)
    assert first.id == second.id
    assert len(scopes) == 3 and scopes[0] == scopes[1] and scopes[0] != scopes[2]
    assert all(len(scope) == 64 and all(char in "0123456789abcdef" for char in scope) for scope in scopes)


def test_exited_pid_resumes_same_durable_thread_without_replaying_inputs(cli, monkeypatch):
    processes = []
    spawn = native._spawn
    def tracked(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        processes.append(proc)
        return proc
    monkeypatch.setattr(native, "_spawn", tracked)
    kwargs = request()
    first = native.complete({}, kwargs)
    _append_verified_result(kwargs, first)
    native._terminate(processes[0])
    second = native.complete({}, kwargs)
    assert first.id == second.id and len(processes) == 2
    saved = json.loads(next(cli.rglob("fixture-thread.json")).read_text())
    assert len(saved["inputs"]) == 2
    assert json.loads(saved["inputs"][-1][0]["text"]) == [kwargs["messages"][-1]]


def test_external_auth_generation_retires_pid_without_losing_host_history(cli, monkeypatch):
    from backend.services.shared.native_auth_generation import bump_generation
    processes = []
    spawn = native._spawn
    def tracked(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        processes.append(proc)
        return proc
    monkeypatch.setattr(native, "_spawn", tracked)
    kwargs = request()
    first = native.complete({}, kwargs)
    _append_verified_result(kwargs, first)
    bump_generation("codex", native._provider_auth_file({}).parent)
    second = native.complete({}, kwargs)
    assert first.id == second.id and len(processes) == 2
    assert processes[0].poll() is not None


def test_cli_upgrade_retires_pid_and_resumes_same_durable_thread(cli, monkeypatch):
    generation, processes = ["old-cli"], []
    monkeypatch.setattr(native, "_launch_identity", lambda _: generation[0])
    spawn = native._spawn

    def tracked(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(native, "_spawn", tracked)
    kwargs = request()
    first = native.complete({}, kwargs)
    _append_verified_result(kwargs, first)
    generation[0] = "new-cli"
    second = native.complete({}, kwargs)
    assert first.id == second.id and len(processes) == 2
    assert processes[0].poll() is not None
    saved = json.loads(next(cli.rglob("fixture-thread.json")).read_text())
    assert len(saved["inputs"]) == 2
    assert json.loads(saved["inputs"][-1][0]["text"]) == [kwargs["messages"][-1]]


def test_codex_reconnecting_turn_remains_cancellable(cli):
    stop = threading.Event()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    before = time.monotonic()
    with pytest.raises(InterruptedError):
        native.complete({}, {**request("retry-wait"), "_syrbiogpt_cancel_event": stop})
    assert time.monotonic() - before < 3


def test_reply_idle_budget_allows_longer_than_idle_when_model_keeps_progressing(cli):
    result = native.complete({}, {**request("progressing"), "timeout": 0.5})
    assert result.choices[0].message.tool_calls[0].function.name == "read_file"
    saved = json.loads(next(cli.rglob("fixture-thread.json")).read_text())
    assert len(saved["inputs"]) == 1


@pytest.mark.parametrize("model", ["wait", "heartbeat-only"])
def test_stalled_reply_and_heartbeat_only_fail_with_specific_diagnostic(cli, model):
    from backend.services.shared.model_request_budget import ModelReplyTimeout

    with pytest.raises(ModelReplyTimeout, match="no meaningful progress"):
        native.complete({}, {**request(model), "timeout": 0.5})
    state_path = next(p for p in cli.rglob("cursor.json"))
    assert json.loads(state_path.read_text())["uncertain"]


def test_codex_children_override_account_plugins_without_editing_login(monkeypatch, tmp_path):
    config = tmp_path / "config.toml"
    settings = "[features]\nplugins = true\n[skills]\ninclude_instructions = true\n"
    config.write_text(settings)
    monkeypatch.setattr(native, "_resolve_codex_command", lambda _: ["synthetic-codex"])
    monkeypatch.setattr(native.subprocess, "Popen", lambda args, **kw: (args, kw["env"]))
    args, env = native._spawn({"oauth_auth_file": str(tmp_path / "auth.json")},
                              str(tmp_path), ("http://127.0.0.1:1/v1", "fixture"))
    assert args[-1] == "app-server"
    overrides = {v for k, v in zip(args, args[1:]) if k == "-c"}
    assert {
        "features.plugins=false", "features.remote_plugin=false", "features.apps=false",
        "features.recommended_plugins=false", "features.skill_search=false",
        "features.skill_catalog_deltas=false", "features.skill_mcp_dependency_install=false",
        "skills.include_instructions=false", "skills.bundled.enabled=false",
        "features.hooks=false", "mcp_servers={}", "project_doc_max_bytes=0",
    } <= overrides
    assert env["CODEX_HOME"] == str(tmp_path)
    assert config.read_text() == settings


def test_native_stream_timeout_uses_actual_turn_idle_policy(monkeypatch, tmp_path):
    from backend.services.shared.model_request_budget import RequestPolicy
    captured={}
    class Proc:
        pass
    def popen(args, **kw):captured["args"]=args;return Proc()
    monkeypatch.setattr(native, "_resolve_codex_command", lambda _: ["synthetic-codex"])
    monkeypatch.setattr(native.subprocess, "Popen", popen)
    monkeypatch.setattr(native, "_provider_auth_file", lambda _: tmp_path/"auth.json")
    native._spawn({}, str(tmp_path), ("http://127.0.0.1:1/v1", "not-a-real-token"),
        policy=RequestPolicy(idle_seconds=42, total_seconds=900, max_attempts=2))
    assert 'model_providers.biogpt.stream_idle_timeout_ms=42000' in captured["args"]
    assert 'model_providers.biogpt.stream_idle_timeout_ms=900000' not in captured["args"]
    assert 'model_providers.biogpt.stream_max_retries=1' in captured["args"]


def test_fourth_turn_partial_reply_cannot_hang_until_outer_trial_cap(cli):
    from backend.services.shared.model_request_budget import ModelReplyTimeout
    kwargs = request("fourth-stall")
    kwargs["timeout"] = .4
    for i in range(3):
        response = native.complete({}, kwargs)
        call = response.choices[0].message.tool_calls[0]
        kwargs["messages"].extend([
            {"role":"assistant", "content":"", "tool_calls":[{"id":call.id,"type":"function",
                "function":{"name":call.function.name,"arguments":call.function.arguments}}]},
            {"role":"tool","tool_call_id":call.id,"content":f"saved receipt {i}"}])
    before = time.monotonic()
    with pytest.raises(ModelReplyTimeout, match="no meaningful progress"):
        native.complete({}, kwargs)
    assert time.monotonic() - before < 3
    cursor = json.loads(next(cli.rglob("cursor.json")).read_text())
    assert cursor["uncertain"]
    # Resume rebuilds only an uncertain native conversation, retaining the
    # host's three confirmed tool receipts instead of replaying any operation.
    native.complete({}, kwargs)
    saved = json.loads(next(cli.rglob("fixture-thread.json")).read_text())
    history = json.loads(saved["inputs"][0][0]["text"])
    assert [m["content"] for m in history if m["role"] == "tool"] == [
        "saved receipt 0", "saved receipt 1", "saved receipt 2"]


def test_watchdog_releases_caller_if_native_delta_callback_blocks(cli):
    from backend.services.biolab.worker.worker_agent_loop_service import _OpenAICompleter
    from backend.services.shared.model_request_budget import ModelReplyTimeout
    from types import SimpleNamespace
    release = threading.Event()
    kwargs = request("retry-wait")
    kwargs["timeout"] = .3
    kwargs["_syrbiogpt_on_text_delta"] = lambda *_:release.wait(5)
    complete = _OpenAICompleter(CodexOAuthChatClient(), "retry-wait", codex_oauth=True,
        request_options={k:v for k,v in kwargs.items() if k not in {"model","messages","tools"}})
    before = time.monotonic()
    try:
        with pytest.raises(ModelReplyTimeout):
            complete(kwargs["messages"], use_tools=False)
        assert time.monotonic() - before < 2
    finally:
        release.set()
