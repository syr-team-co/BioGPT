import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker import worker_agent_loop_service as agent_loop
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from test_worker_agent_loop_service import _mock_public_turn


@pytest.mark.parametrize("transport", ["json", "native"])
def test_premature_reply_continues_same_loop_without_replaying_tools(monkeypatch, tmp_path, transport):
    seen, executed, verified = [], [], []
    actions = iter([
        ("list_dir", {"path": "."}),
        (None, "If you continue, I will generate the requested outputs."),
        ("write_file", {"path": "report.md", "content": "Actual results"}),
        ("read_file", {"path": "report.md"}),
        ("finish_task", {"status": "completed", "summary": "The actual report is ready.",
                         "outputs": ["report.md"], "limitations": []}),
    ])
    def verify(paths):
        verified.append(list(paths))
        assert (tmp_path / paths[0]).read_text() == "Actual results"
        return {"verified": True, "output_paths": paths}
    control = TaskCompletionControl(verify)
    ctx = SimpleNamespace(task_completion=control)
    original = agent_loop._execute_tool
    def tool(context, name, args):
        executed.append(name)
        if name == "finish_task":
            return original(context, name, args)
        if name == "write_file":
            (tmp_path / args["path"]).write_text(args["content"])
        return 0, "real tool result"
    class Complete:
        def __call__(self, messages, *, use_tools):
            seen.append(list(messages))
            name, args = next(actions)
            if transport == "json":
                return json.dumps({"tool": name, "args": args} if name else {"final": args}), None
            if name is None:
                return args, []
            return "", [SimpleNamespace(id="call_" + name,
                function=SimpleNamespace(name=name, arguments=json.dumps(args)))]
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [{"role": "system", "content": "test"}])
    monkeypatch.setattr(agent_loop, "_execute_tool", tool)
    monkeypatch.setattr(agent_loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    reply, trace, stopped, _ = agent_loop._run_loop(completer=Complete(), transport=transport,
        worker_id=1, worker=None, user_message="Generate report", roster_entry_id="run1",
        mode="project-execution", project_path=str(tmp_path), ctx=ctx, max_steps=10,
        on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert not stopped and reply == "The actual report is ready."
    assert executed == ["list_dir", "write_file", "read_file", "finish_task"]
    assert verified == [["report.md"]]
    assert len(trace) == 4 and control.receipt["status"] == "completed"
    assert "real tool result" in str(seen[2])
    assert "SAME Run" in str(seen[2])


def test_rejected_finish_preserves_tools_and_corrects_missing_file(monkeypatch, tmp_path):
    responses = iter([
        '{"tool":"finish_task","args":{"status":"completed","summary":"Done","outputs":["report.md"]}}',
        '{"tool":"write_file","args":{"path":"report.md","content":"Actual result"}}',
        '{"tool":"finish_task","args":{"status":"completed","summary":"Actually done","outputs":["report.md"]}}',
    ])
    def verify(paths):
        if not (tmp_path / paths[0]).exists():
            raise ValueError("Claimed output is missing: report.md")
        return {"verified": True, "output_paths": paths}
    ctx = SimpleNamespace(task_completion=TaskCompletionControl(verify))
    original = agent_loop._execute_tool
    def execute(context, name, args):
        if name == "write_file":
            (tmp_path / args["path"]).write_text(args["content"])
            return 0, "Wrote report"
        return original(context, name, args)
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [])
    monkeypatch.setattr(agent_loop, "_execute_tool", execute)
    monkeypatch.setattr(agent_loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    reply, trace, _, _ = agent_loop._run_loop(completer=lambda *a, **kw: (next(responses), None),
        transport="json", worker_id=1, worker=None, user_message="Generate", roster_entry_id="r1",
        mode="project-execution", project_path=str(tmp_path), ctx=ctx, max_steps=5,
        on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert reply == "Actually done"
    assert [c["status"] for c in trace] == ["failed", "completed", "completed"]
    assert "missing" in trace[0]["result"]


@pytest.mark.parametrize("reply", [
    '{"final":"If you continue, I will generate outputs."}',
    '{"tool":"finish_task","args":{"status":"completed","summary":"Done","outputs":[]}}',
])
def test_public_turn_cannot_succeed_with_only_promise_or_missing_outputs(monkeypatch, reply):
    _mock_public_turn(monkeypatch, lambda *a, **kw: (reply, None))
    from backend.services.runtime import project_write_boundary
    monkeypatch.setattr(project_write_boundary, "runtime_roots", lambda *a: [])
    calls = []
    def verify(paths):
        calls.append(paths)
        raise ValueError("No deliverable files were supplied")
    result = agent_loop.run_worker_agent_turn(worker_id=1, worker=None,
        user_message="Generate a report", mode="project-execution", completion_verifier=verify, max_steps=50)
    assert not result["success"] and result["termination_reason"] == "completion_unverified"
    assert result["task_completion"] is None
    assert len(result["tool_trace"]) <= 3
    assert "completion could not be verified" in result["reply"]
    assert len(calls) == (3 if '"tool"' in reply else 0)


def test_blocked_run_retains_concrete_reason_without_forcing_more_execution(monkeypatch):
    response = json.dumps({"tool": "finish_task", "args": {"status": "blocked",
        "summary": "No analysis ran.", "outputs": [], "reason": "The required input object is missing."}})
    _mock_public_turn(monkeypatch, lambda *a, **kw: (response, None))
    from backend.services.runtime import project_write_boundary
    monkeypatch.setattr(project_write_boundary, "runtime_roots", lambda *a: [])
    result = agent_loop.run_worker_agent_turn(worker_id=1, worker=None,
        user_message="Generate report", mode="project-execution",
        completion_verifier=lambda _: pytest.fail("Blocked Run cannot claim successful artifacts"))
    assert not result["success"] and result["termination_reason"] == "task_blocked"
    assert "required input object is missing" in result["reply"]
    assert len(result["tool_trace"]) == 1


def test_completion_tool_is_not_added_to_normal_chat():
    assert "finish_task" not in str(agent_loop._native_tool_specs())
    assert "finish_task" not in agent_loop._json_protocol_hint()
    assert "finish_task" in str(agent_loop._native_tool_specs(include_task_completion=True))
    assert "finish_task" in agent_loop._json_protocol_hint(include_task_completion=True)


def test_native_completion_cannot_race_a_parallel_tool():
    control = TaskCompletionControl(lambda _: pytest.fail("No verification during parallel mutation"))
    ctx = SimpleNamespace(task_completion=control, task_completion_batch_allowed=False)
    code, result = agent_loop._execute_tool(ctx, "finish_task",
        {"status": "completed", "summary": "Done", "outputs": ["report.md"]})
    assert code == 1 and "alone" in result and control.receipt is None
