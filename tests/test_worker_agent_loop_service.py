from __future__ import annotations

from types import SimpleNamespace
import pytest

from backend.services.biolab.worker import worker_agent_loop_service as agent_loop
from backend.services.biolab.worker.worker_agent_loop_service import _parse_json_action


@pytest.mark.parametrize('oauth', [True, False])
def test_completer_sends_network_progress_controls_only_to_oauth(oauth):
    captured, progress = [], []
    def create(**kw):
        captured.append(kw)
        if oauth:
            kw['_syrbiogpt_on_request_progress']({'message':'正在重试（2/2）…'})
            assert not kw['_syrbiogpt_cancel_event'].is_set()
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='done', tool_calls=None))])
    complete = agent_loop._OpenAICompleter(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
                                          'test', codex_oauth=oauth)
    assert complete([], use_tools=False, on_progress=progress.append, should_stop=lambda: False) == ('done', None)
    if oauth:
        assert progress == ['Model request: 正在重试（2/2）…']
    else:
        assert set(captured[0]) == {'model','messages'} and progress == []


def test_model_connection_failure_has_progress_but_zero_tool_calls(monkeypatch):
    import requests
    from backend.services.shared import openai_codex_oauth_service as provider
    from test_openai_codex_oauth_service import fake_transport
    sent, _ = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    complete = agent_loop._OpenAICompleter(provider.CodexOAuthChatClient(), 'test', codex_oauth=True)
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, '_execute_tool', lambda *a: pytest.fail('No analysis may start'))
    progress = []
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect', on_progress=progress.append)
    assert not result['success'] and result['termination_reason'] == 'model_request_failed'
    assert result['tool_trace'] == [] and len(sent) == 30
    assert any('Retrying (30/30)' in message for message in progress)
    assert any('Model request failed' in message for message in progress)


def test_stopping_during_model_retry_is_stopped_not_failed(monkeypatch):
    import requests
    from backend.services.shared import openai_codex_oauth_service as provider
    from test_openai_codex_oauth_service import fake_transport
    sent, _ = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    stopped = []
    def stop_during_wait(delay, signal):
        stopped.append(True)
        provider._check_cancelled(signal)
    monkeypatch.setattr(provider, '_wait_before_retry', stop_during_wait)
    complete = agent_loop._OpenAICompleter(provider.CodexOAuthChatClient(), 'test', codex_oauth=True)
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, '_execute_tool', lambda *a: pytest.fail('No tools after stop'))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect', should_stop=lambda: bool(stopped))
    assert result['stopped'] and result['termination_reason'] == 'stopped'
    assert result['tool_trace'] == [] and len(sent) == 1


def test_pausing_during_oauth_retries_can_stop_without_next_request(monkeypatch):
    import requests
    from backend.services.shared import openai_codex_oauth_service as provider
    from test_openai_codex_oauth_service import fake_transport
    sent, _ = fake_transport(monkeypatch, requests.ConnectTimeout('offline'))
    state = {'paused':False, 'stopped':False, 'acknowledged':False}
    monkeypatch.setattr(provider, '_wait_before_retry', lambda *a: state.update(paused=True))
    def pause():
        state['acknowledged'] = state['paused']
        return state['paused']
    monkeypatch.setattr(agent_loop.time, 'sleep', lambda _: state.update(stopped=True))
    complete = agent_loop._OpenAICompleter(provider.CodexOAuthChatClient(), 'test', codex_oauth=True)
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, '_execute_tool', lambda *a: pytest.fail('No tools after pause/stop'))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect',
        should_pause=pause, should_stop=lambda: state['stopped'])
    assert state['acknowledged'] and result['stopped']
    assert result['termination_reason'] == 'stopped' and len(sent) == 1


@pytest.mark.parametrize("transport", ["json", "native"])
def test_pause_after_model_response_blocks_final_and_new_tools(monkeypatch, transport):
    state = {"pause": False, "stop": False, "waited": False}
    class Completer:
        model = "test"
        provider_label = "test"
        def __call__(self, messages, *, use_tools):
            state["pause"] = True  # User clicked Pause during the model request.
            return ('{"final":"done"}' if transport == "json" else "done"), []
    def wait(_seconds):
        state.update(waited=True, stop=True)
    monkeypatch.setattr(agent_loop.time, "sleep", wait)
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [{"role": "user", "content": "test"}])
    reply, trace, stopped, _ = agent_loop._run_loop(completer=Completer(), transport=transport,
        worker_id=1, worker=None, user_message="test", roster_entry_id="r1", mode="project-execution",
        project_path="/tmp/project", ctx=object(), max_steps=2, on_progress=lambda _: None,
        on_tool_event=lambda *args: pytest.fail("No tool may start after pause/stop"),
        should_pause=lambda: state["pause"], should_stop=lambda: state["stop"])
    assert state["waited"] and stopped and trace == []
    assert reply != "done"


def test_parse_json_action_rejects_duplicated_tool_objects():
    raw = (
        '{"tool":"run_shell","args":{"command":"conda --version"}}'
        '{"tool":"run_shell","args":{"command":"conda --version"}}'
    )

    assert _parse_json_action(raw) is None


def test_parse_json_action_does_not_extract_commands_from_prose():
    raw = 'thinking... {"tool":"list_dir","args":{"path":"."}} trailing text'

    assert _parse_json_action(raw) is None


def test_json_tool_loop_returns_each_result_to_model_and_emits_user_trace(monkeypatch):
    replies = iter([
        '{"tool":"list_dir","decision_summary":"Inspect inputs.","args":{"path":"."}}',
        '{"final":"The input inventory is ready."}',
    ])
    seen_messages = []

    class Completer:
        model = "test-model"
        provider_label = "test-provider"

        def __call__(self, messages, *, use_tools):
            seen_messages.append(list(messages))
            return next(replies), None

    monkeypatch.setattr(agent_loop, "_build_messages", lambda *args, **kwargs: [{"role": "system", "content": "test"}])
    monkeypatch.setattr(agent_loop, "_execute_tool", lambda ctx, name, args: (0, "sample.csv\n"))
    events = []

    reply, trace, stopped, transport = agent_loop._run_loop(
        completer=Completer(),
        transport="json",
        worker_id=1,
        worker=None,
        user_message="inspect",
        roster_entry_id="roster_1",
        mode="project-execution",
        project_path="/tmp/project",
        ctx=object(),
        max_steps=4,
        on_progress=lambda _message: None,
        on_tool_event=lambda phase, record: events.append((phase, record)),
        should_stop=lambda: False,
    )

    assert reply == "The input inventory is ready."
    assert stopped is False
    assert transport == "json"
    assert trace[0]["tool"] == "list_dir"
    assert trace[0]["decision_summary"] == "Inspect inputs."
    assert "sample.csv" in trace[0]["result"]
    assert [phase for phase, _record in events] == ["started", "completed"]
    assert any("[tool:list_dir]" in str(item.get("content")) for item in seen_messages[-1])


def _mock_public_turn(monkeypatch, completer):
    from backend.services.specialist import skill_catalog_service
    monkeypatch.setattr(agent_loop, "resolve_openai_route", lambda *a, **kw: {})
    monkeypatch.setattr(agent_loop, "_select_transport_and_completer", lambda route: ("json", completer))
    monkeypatch.setattr(agent_loop.WorkerRuntime, "start_container", lambda *a, **kw: object())
    monkeypatch.setattr(agent_loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    monkeypatch.setattr(agent_loop, "_management_profile_publisher", lambda **kw: None)
    monkeypatch.setattr(skill_catalog_service, "load_skill_catalog", lambda **kw: [])
    monkeypatch.setattr(skill_catalog_service, "render_skill_catalog", lambda catalog: "")
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [{"role": "user", "content": "inspect"}])
    monkeypatch.setattr(agent_loop, "append_agent_session_message", lambda worker_id, message, **kw: message)
    monkeypatch.setattr(agent_loop, "load_agent_session_messages", lambda *a, **kw: [])
    monkeypatch.setattr(agent_loop, "load_agent_session_summary", lambda *a, **kw: "")
    monkeypatch.setattr(agent_loop, "agent_session_context_status", lambda *a, **kw: {})


@pytest.mark.parametrize('provider_type', ['openai_codex_oauth', 'claude_code'])
def test_public_agent_turn_binds_native_resume_to_its_own_run(monkeypatch, provider_type):
    class Complete:
        model = 'test'
        provider_label = 'test'
        request_options = {}
        def __call__(self, messages, **kwargs):
            return '{"final":"done"}', None
    complete = Complete()
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, 'resolve_openai_route', lambda *a, **kw: {'provider_type': provider_type})
    monkeypatch.setattr(agent_loop, 'append_agent_session_message',
                        lambda worker_id, message, **kw: {**message, 'id': 'current-host-turn'})
    for run in ['mapcore--run-one', 'mapcore--run-two']:
        result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect', roster_entry_id=run)
        assert result['success']
        context = complete.request_options['_syrbiogpt_session']
        assert context['scope'][2] == run and context['turn_id'] == 'current-host-turn'


def test_model_disconnect_preserves_seven_tool_results_without_replaying(monkeypatch):
    requests, executed = [], []
    def complete(messages, *, use_tools):
        requests.append(list(messages))
        if len(requests) == 8:
            raise RuntimeError("Codex OAuth request failed after 3 attempts: Response ended prematurely")
        return '{"tool":"list_dir","args":{"path":"."}}', None
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, "_execute_tool", lambda ctx, name, args: (executed.append(name) or 0, "saved.csv"))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message="检查文件", max_steps=20)
    assert result["success"] is False
    assert result["termination_reason"] == "model_request_failed"
    assert "Response ended prematurely" in result["error"]
    assert len(result["tool_trace"]) == len(executed) == 7
    assert all(call["status"] == "completed" for call in result["tool_trace"])
    assert "Preserved 7 completed tool calls" in result["reply"]
    assert len(requests) == 8


def test_invalid_tool_format_gets_error_feedback_not_blind_retry_and_executes_once(monkeypatch):
    from copy import deepcopy
    from backend.services.shared.tool_call_protocol import ToolProtocolError
    sent, executed = [], []
    def create(**kwargs):
        sent.append({'messages': deepcopy(kwargs['messages'])})
        if len(sent) == 1:
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='', tool_calls=[
                SimpleNamespace(id='c1', function=SimpleNamespace(name='list_dir', arguments='{"path":"."}'))]))])
        if len(sent) == 2:
            raise ToolProtocolError("Invalid JSON: Expecting ',' delimiter (line 1, column 583)")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='done', tool_calls=[]))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    complete = agent_loop._OpenAICompleter(client, 'test', codex_oauth=True)
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, '_select_transport_and_completer', lambda route: ('native', complete))
    monkeypatch.setattr(agent_loop, '_execute_tool', lambda *a: (executed.append(True) or 0, 'kept receipt'))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect')
    assert result['success'] and len(executed) == 1 and len(sent) == 3, result
    assert 'kept receipt' in str(sent[-1]['messages'])
    assert sent[-1]['messages'][-1]['role'] == 'developer'
    assert 'column 583' in sent[-1]['messages'][-1]['content']
    assert 'No tool from the rejected response was executed' in sent[-1]['messages'][-1]['content']
    assert sent[-2]['messages'] != sent[-1]['messages']


@pytest.mark.parametrize('transport', ['json', 'native'])
def test_persistent_format_failure_is_not_mislabeled_as_network_failure(monkeypatch, transport):
    from backend.services.shared.tool_call_protocol import ToolProtocolError
    if transport == 'native':
        def create(**kwargs): raise ToolProtocolError('Invalid arguments object')
        complete = agent_loop._OpenAICompleter(SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))), 'test', codex_oauth=True)
    else:
        def complete(messages, **kwargs): return '{bad json', None
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, '_select_transport_and_completer', lambda route: (transport, complete))
    monkeypatch.setattr(agent_loop, '_execute_tool', lambda *a: pytest.fail('No malformed call may execute'))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect')
    assert result['termination_reason'] == 'tool_response_invalid'
    assert 'invalid model tool-call response' in result['reply']
    assert 'model request failed' not in result['reply'] and result['tool_trace'] == []


def test_oauth_recovery_reuses_current_receipts_without_replaying_tool(monkeypatch):
    import requests
    from contextlib import nullcontext
    from backend.services.shared import openai_codex_oauth_service as provider
    from test_openai_codex_oauth_service import fake_transport
    fake_transport(monkeypatch, 200)
    payloads, executed = [], []
    def post(_url, **kwargs):
        payloads.append(kwargs['json'])
        if len(payloads) in (2,3):
            raise requests.ConnectTimeout('temporary outage after a tool')
        return nullcontext(SimpleNamespace(status_code=200, number=len(payloads), close=lambda: None))
    monkeypatch.setattr(provider, 'build_requests_session', lambda *_: nullcontext(SimpleNamespace(post=post)))
    monkeypatch.setattr(provider, '_parse_responses_stream', lambda response, **kw:
        ('{"tool":"list_dir","args":{"path":"."}}' if response.number == 1 else '{"final":"done"}', 'test'))
    complete = agent_loop._OpenAICompleter(provider.CodexOAuthChatClient(), 'test', codex_oauth=True)
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, '_execute_tool', lambda *a: (executed.append(1) or 0, 'saved receipt'))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message='inspect')
    assert result['success'] and len(result['tool_trace']) == len(executed) == 1
    assert len(payloads) == 4 and payloads[1] == payloads[2] == payloads[3]
    assert 'saved receipt' in str(payloads[-1])


def test_project_loop_receives_server_selected_write_roots(monkeypatch):
    captured = []
    monkeypatch.setattr(agent_loop, '_build_messages', lambda *a, **kw:
        [{'role':'system','content':'base'}, {'role':'user','content':'run'}])
    def complete(messages, **kwargs):
        captured.extend(messages)
        return '{"final":"done"}', None
    agent_loop._run_loop(completer=complete, transport='json', worker_id=1, worker=None,
        user_message='run', roster_entry_id='r', mode='project-execution', project_path='/project',
        ctx=SimpleNamespace(protect_project=True, project_write_roots=['/workspace/project_data/outputs/task/runs/002']),
        max_steps=1, on_progress=lambda *_: None, on_tool_event=lambda *_: None, should_stop=lambda:False)
    boundary = captured[0]['content']
    assert captured[0]['role'] == 'system'
    assert '/workspace/project_data/outputs/task/runs/002' in boundary
    assert 'project-level inputs/' in boundary and 'request a plan' in boundary


def test_step_limit_is_not_success(monkeypatch):
    _mock_public_turn(monkeypatch, lambda *a, **kw: ('{"tool":"list_dir","args":{}}', None))
    monkeypatch.setattr(agent_loop, "_execute_tool", lambda *a: (0, "done"))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message="inspect", max_steps=1)
    assert result["termination_reason"] == "step_limit"
    assert result["success"] is False
    assert len(result["tool_trace"]) == 1


def test_default_tool_loop_allows_fifty_calls_and_preserves_receipts(monkeypatch):
    requests, executed = [], []
    def complete(*args, **kwargs):
        requests.append(1)
        return '{"tool":"list_dir","args":{}}', None
    _mock_public_turn(monkeypatch, complete)
    monkeypatch.setattr(agent_loop, "_execute_tool", lambda *a: (executed.append(1) or 0, "saved"))
    result = agent_loop.run_worker_agent_turn(worker_id=42, worker=None, user_message="inspect")
    assert len(requests) == len(executed) == len(result["tool_trace"]) == 50
    assert result["termination_reason"] == "step_limit" and not result["success"]


def test_native_batch_does_not_exceed_tool_call_limit(monkeypatch):
    executed = []
    calls = [SimpleNamespace(id=f"call_{i}", function=SimpleNamespace(name="list_dir", arguments="{}"))
             for i in range(55)]
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [])
    monkeypatch.setattr(agent_loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    monkeypatch.setattr(agent_loop, "_execute_tool", lambda *a: (executed.append(1) or 0, "saved"))
    reply, trace, stopped, _ = agent_loop._run_loop(
        completer=lambda *a, **kw: ("", calls), transport="native", worker_id=42, worker=None,
        user_message="inspect", roster_entry_id="r", mode="project-execution", project_path="",
        ctx=object(), max_steps=50, on_progress=lambda *_: None,
        on_tool_event=lambda *_: None, should_stop=lambda: False)
    assert len(executed) == len(trace) == 50 and not stopped and not reply


def test_native_failure_after_tool_does_not_restart_in_json(monkeypatch):
    requests, executed = [], []
    def complete(messages, *, use_tools):
        requests.append(use_tools)
        if len(requests) > 1:
            raise RuntimeError("connection lost")
        return "", [SimpleNamespace(id="one", function=SimpleNamespace(name="write_file", arguments='{"path":"a.txt","content":"hello"}'))]
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [])
    monkeypatch.setattr(agent_loop, "_execute_tool", lambda *a: (executed.append(1) or 0, "written"))
    with pytest.raises(agent_loop.WorkerLoopProviderError, match="connection lost"):
        agent_loop._run_loop(completer=complete, transport="native", worker_id=42, worker=None,
            user_message="write", roster_entry_id="r", mode="project-execution", project_path="",
            ctx=object(), max_steps=5, on_progress=lambda text: None,
            on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert requests == [True, True]
    assert len(executed) == 1


def test_tool_effects_are_event_driven_without_environment_scan():
    assert agent_loop._tool_effects(
        "run_shell", {"environment_effect": "none"}, 0
    ) == {
        "environment_effect": "none",
        "environment_changed": False,
        "workspace_changed": False,
    }
    assert agent_loop._tool_effects(
        "run_shell", {"environment_effect": "changed"}, 0
    )["environment_changed"] is True
    assert agent_loop._tool_effects("run_shell", {}, 0)["environment_effect"] == "unknown"
    assert agent_loop._tool_effects(
        "run_shell", {"environment_effect": "changed"}, 1
    )["environment_changed"] is False
    assert agent_loop._tool_effects("write_file", {"path": "/workspace/TOOLS.md"}, 0) == {
        "environment_effect": "none",
        "environment_changed": False,
        "workspace_changed": True,
    }
    assert agent_loop._tool_effects("document_media", {"operation": "build_docx"}, 0) == {
        "environment_effect": "none",
        "environment_changed": False,
        "workspace_changed": True,
    }


def test_document_media_tool_uses_authoritative_project_root(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        agent_loop,
        "run_document_media_operation",
        lambda **kwargs: seen.update(kwargs) or {"valid": True, "docx": "outputs/report.docx"},
    )
    output = []
    ctx = agent_loop._ToolContext(
        container=object(),
        worker_id=1,
        pidfile=None,
        on_output=output.append,
        workdir="/workspace/project_data",
        project_path="/safe/project",
    )

    code, result = agent_loop._tool_document_media(
        ctx,
        {"operation": "build_docx", "output_docx": "/workspace/project_data/outputs/report.docx"},
    )

    assert code == 0
    assert '"valid": true' in result
    assert seen["project_root"] == "/safe/project"
    assert seen["mounted_prefix"] == "/workspace/project_data"


def test_management_tool_call_reports_profile_write_through(monkeypatch):
    class Publisher:
        @staticmethod
        def publish_changes():
            return {
                "profile_changed": True,
                "changed_paths": ["TOOLS.md"],
                "profile_updated_at": "2026-08-29T12:00:00+00:00",
            }

    monkeypatch.setitem(
        agent_loop.TOOL_REGISTRY,
        "test_profile_write",
        {
            "handler": lambda _ctx, _args: (0, "WROTE /workspace/TOOLS.md"),
            "description": "test",
            "parameters": {"type": "object", "properties": {}},
        },
    )
    ctx = agent_loop._ToolContext(
        container=object(),
        worker_id=241,
        pidfile=None,
        on_output=lambda _text: None,
        profile_publisher=Publisher(),
    )

    code, output = agent_loop._execute_tool(ctx, "test_profile_write", {})
    effects = agent_loop._tool_effects_for_context(ctx, "test_profile_write", {}, code)

    assert code == 0
    assert "PROFILE_SAVED: TOOLS.md" in output
    assert "Sync latest" in output
    assert effects["workspace_changed"] is True
    assert effects["profile_changed"] is True
    assert effects["profile_saved_paths"] == ["TOOLS.md"]


def test_summarize_tool_effects_prefers_changed_over_unknown():
    summary = agent_loop._summarize_tool_effects([
        {
            "call_id": "call_read",
            "tool": "run_shell",
            "environment_effect": "unknown",
            "environment_changed": False,
        },
        {
            "call_id": "call_install",
            "tool": "run_shell",
            "decision_summary": "Install scanpy.",
            "environment_effect": "changed",
            "environment_changed": True,
        },
    ])

    assert summary["environment_change_status"] == "changed"
    assert summary["environment_changed"] is True
    assert summary["environment_changes"] == [{
        "call_id": "call_install",
        "tool": "run_shell",
        "summary": "Install scanpy.",
    }]


def test_summarize_tool_effects_exposes_profile_change_details_without_environment_dirty():
    summary = agent_loop._summarize_tool_effects([
        {
            "call_id": "call_skill",
            "tool": "write_file",
            "workspace_changed": True,
            "profile_changed": True,
            "profile_saved_paths": ["skills/infercnv-guide/SKILL.md"],
            "profile_changes": [{
                "path": "skills/infercnv-guide/SKILL.md",
                "change": "added",
                "scope": "skills",
                "skill_id": "infercnv-guide",
            }],
            "profile_updated_at": "2026-08-29T12:00:00+00:00",
            "environment_effect": "none",
            "environment_changed": False,
        },
    ])

    assert summary["profile_changed"] is True
    assert summary["profile_saved_paths"] == ["skills/infercnv-guide/SKILL.md"]
    assert summary["profile_changes"][0]["change"] == "added"
    assert summary["environment_changed"] is False
