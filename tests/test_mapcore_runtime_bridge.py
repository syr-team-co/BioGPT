"""Verify actual legacy callback adapters select SQL, not file dual writes."""

import pytest
from sqlalchemy import select
from test_mapcore_execution import HUMAN, TOKEN, confirm
from test_mapcore_planning_adapters import files
from test_mapcore_planning_adapters import live as live_fixture
from test_mapcore_routes import client
from test_mapcore_store import store as mapcore_store_fixture
from test_mapcore_task_commands import create

from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import MapCoreAuthorityError
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.runtime.mapcore_execution_bridge import MapCoreExecutionBridge, RuntimeClaim

store = mapcore_store_fixture
live = live_fixture


def setup(live):
    root, tasks = live
    execution = ExecutionCommands(tasks.store, "p1")
    receipt = confirm(execution, create(tasks))
    claim = RuntimeClaim(receipt["action_id"], receipt["execution_run_id"], "runner", TOKEN)
    bridge = MapCoreExecutionBridge(root, claim)
    bridge.reserve(capacity=2, request_id="reserve")
    session_id = tasks.current(claim.action_id)[0]["session_id"]
    return root, tasks, bridge, session_id


def callback_args(root, bridge, session_id):
    return dict(
        project_path=root,
        session_id=session_id,
        action_id=bridge.claim.action_id,
        execution_run_id=bridge.claim.execution_run_id,
        runtime_claim=bridge.claim,
    )


def test_callbacks_write_only_map_and_cannot_forge_verified_completion(live):
    root, tasks, bridge, sid = setup(live)
    before = files(root)
    args = callback_args(root, bridge, sid)
    contract = bridge.frozen_contract()
    assert contract["plan"]["title"] == "Inspect inputs"
    view = sessions.update_execution_action_status(**args, status="running", dispatch_id="proc")
    assert view["current_action"]["status"] == "running"
    call = {"call_id": "c1", "tool": "read_file", "args": {"path": "/workspace/skills/a/SKILL.md"}}
    sessions.record_execution_action_tool_event(**args, phase="started", call=call)
    sessions.record_execution_action_tool_event(
        **args,
        phase="completed",
        call={
            **call,
            "result": "read",
            "exit_code": 0,
            "skill_read": {"skill_id": "a", "path": "/workspace/skills/a/SKILL.md"},
        },
    )
    trace = bridge.executions.trace(bridge.claim.action_id, bridge.claim.execution_run_id)
    assert trace["calls"][0]["skill_read"]["skill_id"] == "a"
    bridge.on_checkpoint({"next_step": "Inspect the counts"}, event_id="checkpoint")
    with pytest.raises(ValueError, match="dedicated"):
        sessions.update_execution_action_status(
            **args, status="completed", result_digest={"goal_status": "met"}
        )
    view = sessions.update_execution_action_status(
        **args, status="reviewing", output_files=[contract["output_dir"] + "/report.md"]
    )
    assert view["current_action"]["status"] == "reviewing"
    assert view["current_action"]["output_files"] == [] and view["runtime_slots"] == []
    assert files(root) == before
    with tasks.store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None


@pytest.mark.parametrize("bad", ["session", "run", "claim", "missing"])
def test_wrong_session_run_or_private_claim_rejected_before_status_change(live, bad):
    root, tasks, bridge, sid = setup(live)
    args = callback_args(root, bridge, sid)
    if bad == "session":
        args["session_id"] = "other-session"
    elif bad == "run":
        args["execution_run_id"] = "other-run"
    elif bad == "claim":
        args["runtime_claim"] = {"owner": "runner", "token": TOKEN}
    else:
        args.pop("runtime_claim")
    before = tasks.store.project("p1")["head_seq"]
    with pytest.raises(ValueError):
        sessions.update_execution_action_status(**args, status="running", dispatch_id="wrong")
    assert tasks.store.project("p1")["head_seq"] == before
    assert tasks.current(bridge.claim.action_id)[1]["status"] == "queued"


def test_pause_callback_and_current_session_active_projection_agree(live):
    root, tasks, bridge, sid = setup(live)
    bridge.on_started("proc", event_id="start")
    r = bridge.executions.control(
        bridge.claim.action_id,
        bridge.claim.execution_run_id,
        actor=HUMAN,
        command="pause",
        expected_control_version=0,
        request_id="pause",
    )
    view = sessions.acknowledge_execution_action_pause(
        **callback_args(root, bridge, sid), pause_token=r["pause_token"]
    )
    assert view["current_action"]["status"] == "paused"
    assert bridge.claim.action_id in view["active_action_ids"]
    assert view["runtime_slots"][0]["status"] == "paused"
    assert "claim_digest" not in str(view) and TOKEN not in str(view)


def test_continuation_reads_saved_next_step_and_recent_receipts_without_files(live):
    root, tasks, bridge, sid = setup(live)
    before = files(root)
    bridge.on_started("proc", event_id="start")
    for i in range(10):
        call = {"call_id": f"c{i}", "tool": "read_file", "result": f"result{i}" + "x" * 6000}
        bridge.on_tool_call("started", call, event_id=f"start{i}")
        bridge.on_tool_call("completed", call, event_id=f"end{i}")
    bridge.on_checkpoint(
        {"next_step": "Draw figure 3", "details": "x" * 16000}, event_id="large-checkpoint"
    )
    bridge.on_exit("failed", event_id="exit")
    bridge.executions.prepare_attempt(
        bridge.claim.action_id, actor=HUMAN, expected_version=1, mode="resume", request_id="prepare"
    )
    action = tasks.current(bridge.claim.action_id)[1]
    assert action["dispatch_id"] is None and action["checkpoint_ref"] is None
    assert action["tool_call_count"] == 0 and action["started_at"] is None
    receipt = confirm(bridge.executions, action, "confirm2")
    new = MapCoreExecutionBridge(
        root, RuntimeClaim(action["action_id"], receipt["execution_run_id"], "runner2", "y" * 48)
    )
    new.reserve(capacity=2, request_id="reserve2")
    context = new.continuation_context()
    assert context["checkpoint"]["context"]["truncated"]
    assert context["checkpoint"]["context"]["next_step"] == "Draw figure 3"
    assert context["checkpoint_ref"] == new.frozen_contract()["checkpoint_ref"]
    assert [c["call_id"] for c in context["previous_trace"]["calls"]] == [
        f"c{i}" for i in range(2, 10)
    ]
    assert len(str(context)) < 17000
    original = tasks.store.get_entity(
        "p1", "execution_checkpoint", context["checkpoint_ref"]["entity_id"]
    )
    assert original["payload"]["context"]["next_step"] == "Draw figure 3"
    assert files(root) == before


def test_trace_http_pages_original_runs_without_cursor_ack(live):
    root, tasks, bridge, sid = setup(live)
    bridge.on_started("proc", event_id="start")
    for i in range(2):
        bridge.on_tool_call("started", {"call_id": f"c{i}"}, event_id=f"start{i}")
        bridge.on_tool_call("completed", {"call_id": f"c{i}", "result": "data"}, event_id=f"end{i}")
    bridge.on_exit("failed", event_id="exit")
    api = client(tasks.store)
    path = f"/api/mapcore/projects/p1/tasks/{bridge.claim.action_id}/runs/{bridge.claim.execution_run_id}/tool-calls"
    before = tasks.store.project("p1")["head_seq"]
    first = api.get(path + "?limit=1")
    assert first.status_code == 200 and first.json["data"]["next_offset"] == 1
    assert api.get(path + "?offset=1&limit=1").json["data"]["calls"][0]["call_id"] == "c1"
    assert api.get(path + "?limit=99999").status_code == 400
    assert api.post(path).status_code == 405
    assert tasks.store.project("p1")["head_seq"] == before
    with tasks.store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None


def test_legacy_dispatch_is_fenced_before_any_process_or_file_operation(live, monkeypatch):
    from backend.routes import worker_routes as routes

    root, tasks, bridge, sid = setup(live)

    def forbidden(*args, **kwargs):
        raise AssertionError("Legacy dispatcher proceeded past authority fence")

    monkeypatch.setattr(routes, "get_execution_action", forbidden)
    with pytest.raises(MapCoreAuthorityError):
        routes._dispatch_confirmed_tool_loop_action(
            current_folder=root,
            session_id=sid,
            action_id=bridge.claim.action_id,
            confirmed_session={},
            worker_record=None,
            worker_name="Robin",
        )
