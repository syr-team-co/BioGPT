from pathlib import Path

import pytest
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create

from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor
from backend.services.mapcore.views import project_flow, save_presentation
from backend.services.session.mapcore_session_store import SessionStore
from backend.services.session.mapcore_chat_adapter import execute, read_files, tools
from backend.services.session import specialist_chat_progress_service as progress
from backend.services.runtime import mapcore_runner as runner


def start(live):
    root, commands = live
    aid = create(commands)["action_id"]
    bound = resolve(root)
    preview = bound.executions().preview(aid)
    run = bound.executions().confirm(
        aid,
        actor=Actor("human", "user"),
        expected_version=1,
        approval_hash=preview["approval_hash"],
        request_id="start",
    )
    return bound, aid, run["execution_run_id"]


def test_chat_generations_and_receipts_are_not_project_events(live):
    root, commands = live
    bound = resolve(root)
    sessions = SessionStore(bound)
    head = bound.store.project("p1")["head_seq"]
    a = sessions.subscription("chat1", "robin")
    b = sessions.subscription("chat1", "robin")
    assert a == b and a.specialist_id == "robin"
    assert (
        sessions.subscription("chat1", "robin", reset=True).context_generation
        != a.context_generation
    )
    with pytest.raises(ValueError):
        sessions.subscription("chat1", "someone-else")
    state = progress.new_state("test", "run1")
    progress.start_call(root, "roster:r1", state, "query_project_map", {"view": "tasks"})
    progress.finish_call(root, "roster:r1", state, {"ok": True})
    assert progress.load(root, "roster:r1")["receipts"][0]["status"] == "returned"
    assert not progress.load(root, "roster:r2")
    with pytest.raises(ValueError):
        progress.load(root, "roster:r1", "context_generation")
    assert bound.store.project("p1")["head_seq"] == head
    assert not (Path(root) / ".biolab/session_engine").exists()


def test_typed_tool_router_queries_shared_map_and_reads_inputs(live):
    root, commands = live
    create(commands)
    bound = resolve(root)
    (Path(root) / "raw.txt").write_text("real input")
    assert (
        read_files(bound, operation="read", path="/workspace/project_data/raw.txt")["content"]
        == "real input"
    )
    excerpts = read_files(bound, operation="inspect", path="raw.txt", also=[".biolab/mapcore/binding.json"])
    assert not excerpts["ok"] and "_evidence_dependencies" not in excerpts
    assert excerpts["files"][0]["excerpts"] == ["1: real input"]
    assert not excerpts["files"][1]["ok"]
    for path in ("../outside", ".biolab/mapcore/binding.json", "/etc/passwd"):
        with pytest.raises(ValueError):
            read_files(bound, operation="read", path=path)
    result = execute(
        bound,
        "query_project_map",
        {"view": "tasks"},
        specialist_id="other",
        chat_session_id="c",
        chat_run_id="r",
    )
    assert result["ok"] and "T001" in str(result)
    names = {s["function"]["name"] for s in tools([], planning=True)}
    assert names == {"query_project_map", "project_files"}


def test_canvas_reads_sql_and_layout_cannot_forge_completed(live):
    root, commands = live
    aid = create(commands)["action_id"]
    bound = resolve(root)
    save_presentation(
        bound, {"nodes": [{"id": aid, "status": "completed", "position": {"x": 5, "y": 7}}]}
    )
    before = bound.store.project("p1")["head_seq"]
    view = project_flow(bound)
    node = view["nodes"][0]
    assert node["status"] == "proposed" and node["position"]["x"] == 5
    assert bound.store.project("p1")["head_seq"] == before


def test_actual_loop_adapter_records_tools_and_review(live):
    bound, aid, rid = start(live)

    def loop(**kw):
        from backend.services.runtime.project_write_boundary import runtime_roots

        roots = runtime_roots(bound.project_path, kw["gateway_context"], "robin")
        output = (
            Path(bound.project_path)
            / roots[0].removeprefix("/workspace/project_data/")
            / "report.md"
        )
        call = {"call_id": "c1", "tool": "write_file", "args": {"path": str(output)}}
        kw["on_tool_event"]("started", call)
        output.write_text("Observed value: 42")
        kw["on_tool_event"]("completed", {**call, "exit_code": 0, "result": "Written"})
        return {"success": True, "reply": "Observed 42"}

    def review(bound, action_id, run_id, contract, paths, ids, summary):
        assert (Path(bound.project_path) / paths[0]).read_text() == "Observed value: 42"
        return bound.executions().review(
            action_id,
            run_id,
            actor=Actor("system", "observer-result-review"),
            goal_status="met",
            conclusion="Observed 42",
            artifact_ids=ids,
            request_id="review",
        )

    runner.run_one(
        bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True, reviewer=review
    )
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "completed" and action["runtime_active"] is False
    assert bound.executions().trace(aid, rid)["calls"][0]["result"] == "Written"
    assert project_flow(bound)["nodes"][0]["outputs"]
    assert not runner.candidates(bound.store)
    assert not bound.store.lowres("p1")["aims"]  # Result review is not human aim acceptance.
    from backend.services.session.mapcore_chat_results import merge_results
    from backend.services.mapcore.store import now

    messages = merge_results(bound, [], worker_id=1, roster_entry_id="r1", limit=50)
    assert len(messages) == 1 and messages[0]["content"] == "Observed 42"
    assert merge_results(bound, messages, worker_id=1, roster_entry_id="r1", limit=50) == messages
    assert not merge_results(bound, [], worker_id=1, roster_entry_id="other", limit=50)
    SessionStore(bound).write_many("chat-results:r1", {"cleared_before": now()})
    assert not merge_results(bound, [], worker_id=1, roster_entry_id="r1", limit=50)


def test_failed_loop_preserves_checkpoint_and_does_not_rerun(live):
    bound, aid, rid = start(live)
    calls = []

    def loop(**kw):
        calls.append(1)
        kw["on_tool_event"]("started", {"call_id": "uncertain", "tool": "run_shell", "args": {}})
        raise RuntimeError("provider offline")

    runner.run_one(bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True)
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "failed" and action["checkpoint_ref"]
    assert bound.executions().trace(aid, rid)["calls"][0]["status"] == "failed"
    runner.run_one(bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True)
    assert len(calls) == 1


@pytest.mark.parametrize("tampered", [False, True])
def test_verified_agent_completion_needs_no_second_model_review(live, monkeypatch, tampered):
    bound, aid, rid = start(live)
    from backend.services.shared import openai_client_service
    monkeypatch.setattr(openai_client_service, "resolve_openai_route",
                        lambda *a, **kw: pytest.fail("Do not launch a second LLM Review"))

    def loop(**kw):
        from backend.services.runtime.project_write_boundary import runtime_roots
        output = Path(bound.project_path) / runtime_roots(
            bound.project_path, kw["gateway_context"], "robin")[0].removeprefix("/workspace/project_data/") / "report.md"
        output.write_text("Observed value: 42")
        completion = kw["completion_verifier"]([str(output)])
        completion.update(status="completed", summary="Observed 42", limitations=[])
        if tampered:
            output.write_text("Changed after completion verification")
        return {"success": True, "reply": "Observed 42", "task_completion": completion}

    runner.run_one(bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True)
    action = bound.tasks().current(aid)[1]
    assert action["status"] == ("needs_attention" if tampered else "completed")
    assert not action["runtime_active"]
    if tampered:
        assert "Deliverables changed after finish_task" in action["summary"]
    else:
        assert action["summary"] == "Observed 42"
    assert not runner.candidates(bound.store)


def test_no_output_recovery_retains_actual_agent_response(live):
    bound, aid, rid = start(live)
    runner.run_one(bound.project_path, aid, rid,
        loop=lambda **kw: {"success": True, "reply": "Only inspected the directory; work has not started."},
        stop_process=lambda *a: True)
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "needs_attention"
    assert "Only inspected the directory; work has not started" in action["summary"]


def test_pause_ack_resume_then_verified_stop(live):
    bound, aid, rid = start(live)
    human = Actor("human", "u")

    def control(command):
        a = bound.tasks().current(aid)[1]
        return bound.executions().control(
            aid,
            rid,
            actor=human,
            command=command,
            expected_control_version=a["control_version"],
            request_id=command,
        )

    def loop(**kw):
        control("pause")
        assert bound.tasks().current(aid)[1]["status"] == "running"
        assert kw["should_pause"]()
        assert bound.tasks().current(aid)[1]["status"] == "paused"
        control("resume")
        assert not kw["should_pause"]()
        control("stop")
        assert kw["should_stop"]()
        assert bound.tasks().current(aid)[1]["runtime_active"]
        return {"success": True, "reply": "Racing finish must not override stop"}

    runner.run_one(bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True)
    a = bound.tasks().current(aid)[1]
    assert a["status"] == "interrupted" and not a["runtime_active"]
    assert a["checkpoint_ref"]


def test_external_deletion_generates_awareness(live):
    from backend.services.files.mapcore_reconcile import inspect_batch

    bound, aid, rid = start(live)

    def loop(**kw):
        out = Path(bound.project_path) / bound.tasks().current(aid)[1]["output_dir"] / "report.md"
        out.write_text("evidence")
        return {"success": True, "reply": "done"}

    def review(bound, aid, rid, contract, paths, ids, summary):
        return bound.executions().review(
            aid,
            rid,
            actor=Actor("system", "observer-result-review"),
            goal_status="met",
            conclusion="read",
            artifact_ids=ids,
            request_id="review",
        )

    runner.run_one(
        bound.project_path, aid, rid, loop=loop, stop_process=lambda *a: True, reviewer=review
    )
    assert inspect_batch(bound)["unavailable"] == []
    head = bound.store.project("p1")["head_seq"]
    assert inspect_batch(bound)["unavailable"] == []
    assert bound.store.project("p1")["head_seq"] == head
    for path in Path(bound.project_path).rglob("report.md"):
        path.unlink()
    assert inspect_batch(bound)["unavailable"]
    assert bound.store.project("p1")["head_seq"] > head
