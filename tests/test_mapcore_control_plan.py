"""Hot control reads and compact prompt views retain authoritative contracts."""

from copy import deepcopy

import pytest
from sqlalchemy import event, update
from test_mapcore_execution import (
    HUMAN, TOKEN, checkpoint, claim, confirm, control, finish, start,
)
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create

from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.store import MapCoreConflict, canonical
from backend.services.mapcore.task_commands import TaskCommands
from backend.services.runtime import mapcore_runner as runner
from backend.services.shared.plan_context import execution_plan_view


@pytest.fixture(autouse=True)
def isolated_performance_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("BIOGPT_PERFORMANCE_DIR", str(tmp_path / "performance"))


def launched(live, **plan_changes):
    root, tasks = live
    runtime = ExecutionCommands(tasks.store, "p1")
    receipt = confirm(runtime, create(tasks, **plan_changes))
    claim(runtime, receipt)
    start(runtime, receipt)
    return tasks, runtime, receipt


def test_control_read_projects_only_lifecycle_fields_not_full_presentation(live, monkeypatch):
    tasks, _, receipt = launched(live)
    aid = receipt["action_id"]
    before = tasks.store.project("p1")["head_seq"]
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append((statement, parameters))

    def forbidden(*args, **kwargs):
        pytest.fail("Control reads must not hydrate full task/Plan/artifact records")

    monkeypatch.setattr(tasks, "_view", forbidden)
    monkeypatch.setattr(tasks.store, "_entity", forbidden)
    event.listen(tasks.store.engine, "before_cursor_execute", record)
    try:
        result = tasks.read_control(aid)
    finally:
        event.remove(tasks.store.engine, "before_cursor_execute", record)
    assert result["status"] == "running" and result["runtime_active"] is True
    assert result["execution_run_id"] == receipt["execution_run_id"]
    assert result["pause_requested"] is False and result["control_version"] == 0
    assert set(result) == {
        "action_id", "specialist_instance_id", "execution_run_id", "status",
        "execution_status", "runtime_active", "pause_state", "pause_requested",
        "pause_token", "cancel_requested", "control_version",
    }
    assert not any(kind in repr(statements) for kind in ("task_plan", "execution_contract", "artifact"))
    assert tasks.store.project("p1")["head_seq"] == before


def test_control_reads_each_pause_continue_stop_change_without_stale_cache(live):
    tasks, runtime, receipt = launched(live)
    aid, rid = receipt["action_id"], receipt["execution_run_id"]
    pausing = control(runtime, receipt, "pause", request="pause")
    assert tasks.read_control(aid)["pause_requested"] is True
    assert tasks.read_control(aid)["pause_token"] == pausing["pause_token"]
    runtime.acknowledge_pause(aid, rid, owner="runner1", token=TOKEN,
                              pause_token=pausing["pause_token"], request_id="ack")
    paused = tasks.read_control(aid)
    assert paused["status"] == "paused" and paused["runtime_active"] is True
    control(runtime, receipt, "resume", version=1, request="continue")
    resumed = tasks.read_control(aid)
    assert resumed["status"] == "running" and resumed["pause_requested"] is False
    assert resumed["execution_run_id"] == rid and resumed["pause_token"] == ""
    control(runtime, receipt, "cancel-run", version=2, request="cancel")
    stopped = tasks.read_control(aid)
    assert stopped["status"] == "stopping" and stopped["cancel_requested"] is True
    finish(runtime, receipt, outcome="succeeded")
    assert tasks.read_control(aid)["status"] == "interrupted"
    assert tasks.read_control(aid)["runtime_active"] is False


def test_control_projection_uses_three_reads_instead_of_hydrating_task_view(live):
    tasks, _, receipt = launched(live)
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(tasks.store.engine, "before_cursor_execute", record)
    try:
        tasks.current(receipt["action_id"])
        full_count = len(statements)
        statements.clear()
        tasks.read_control(receipt["action_id"])
        control_count = len(statements)
    finally:
        event.remove(tasks.store.engine, "before_cursor_execute", record)
    assert control_count == 3  # Authority, task Run pointer, current Run controls.
    assert full_count > control_count


def test_control_resume_returns_new_authoritative_run_without_old_trace(live):
    tasks, runtime, receipt = launched(live)
    aid = receipt["action_id"]
    checkpoint(runtime, receipt)
    finish(runtime, receipt, outcome="failed")
    runtime.prepare_attempt(aid, actor=HUMAN, expected_version=1, mode="resume", request_id="resume")
    new = confirm(runtime, receipt, "confirm-new")
    current = tasks.read_control(aid)
    assert current["execution_run_id"] == new["execution_run_id"] != receipt["execution_run_id"]
    assert current["status"] == "confirmed" and not current["runtime_active"]


def test_control_read_before_run_and_isolated_project_scope(live):
    _, tasks = live
    aid = create(tasks)["action_id"]
    result = tasks.read_control(aid)
    assert result["execution_run_id"] is None and result["status"] == "awaiting_confirmation"
    assert not result["pause_requested"] and not result["runtime_active"]
    with pytest.raises(MapCoreConflict):
        TaskCommands(tasks.store, "p2").read_control(aid)


@pytest.mark.parametrize("broken", ["missing_run", "wrong_run_id", "wrong_action_id", "deleted_run"])
def test_control_missing_or_corrupt_authority_fails_closed(live, broken):
    tasks, _, receipt = launched(live)
    aid, rid = receipt["action_id"], receipt["execution_run_id"]
    with tasks.store.engine.begin() as conn:
        key = (db.entities.c.project_id == "p1") & (db.entities.c.entity_type == "execution_run") & (db.entities.c.entity_id == aid + ":" + rid)
        row = tasks.store.get_entity("p1", "execution_run", aid + ":" + rid)
        payload = deepcopy(row["payload"])
        if broken == "missing_run":
            task = tasks.store.get_entity("p1", "task", aid)
            conn.execute(update(db.entities).where(
                db.entities.c.project_id == "p1", db.entities.c.entity_type == "task",
                db.entities.c.entity_id == aid,
            ).values(payload={**task["payload"], "execution_run_id": "unreachable"}))
        elif broken == "deleted_run":
            conn.execute(update(db.entities).where(key).values(deleted=True))
        else:
            payload["execution_run_id" if broken == "wrong_run_id" else "action_id"] = "wrong"
            conn.execute(update(db.entities).where(key).values(payload=payload))
    with pytest.raises(MapCoreConflict, match="control is unavailable"):
        tasks.read_control(aid)


def test_control_database_error_propagates_instead_of_reusing_last_running_state(live, monkeypatch):
    tasks, _, receipt = launched(live)
    assert tasks.read_control(receipt["action_id"])["status"] == "running"

    def unavailable():
        raise OSError("authority unavailable")

    monkeypatch.setattr(tasks.store, "read_snapshot", unavailable)
    with pytest.raises(OSError, match="authority unavailable"):
        tasks.read_control(receipt["action_id"])


@pytest.mark.parametrize("instruction", ["Read inputs\nWrite report", "Read inputs\nWrite report\nDo not substitute data", "Read inputs\nWrite report\n"])
def test_plan_projection_only_removes_exact_duplicate_and_never_mutates(instruction):
    plan = {"specialist_plan": ["Read inputs", "Write report"], "instruction": instruction,
            "code_provenance": {"references": ["refs/method.R"]}, "inputs": ["raw/input.csv"]}
    before = canonical(plan)
    compact = execution_plan_view(plan)
    assert ("instruction" not in compact) == (instruction == "Read inputs\nWrite report")
    assert compact["specialist_plan"] == plan["specialist_plan"]
    compact["code_provenance"]["references"].append("not-in-original")
    assert canonical(plan) == before


def test_plan_projection_reused_by_chat_without_modifying_saved_plan(live):
    _, tasks = live
    steps = ["Read inputs", "Write report"]
    aid = create(tasks, specialist_plan=steps, instruction="\n".join(steps))["action_id"]
    saved = canonical(tasks.current(aid)[0]["plan"])
    assert "instruction" not in tasks.chat_context(aid)["plan"]
    assert canonical(tasks.current(aid)[0]["plan"]) == saved


def test_real_runner_uses_compact_plan_while_contract_and_refs_stay_unchanged(live, monkeypatch):
    root, tasks = live
    steps = ["Read measured inputs", "Write report with measured count"]
    aid = create(tasks, specialist_plan=steps, instruction="\n".join(steps))["action_id"]
    bound = resolve(root)
    runtime = bound.executions()
    receipt = confirm(runtime, {"action_id": aid})
    rid = receipt["execution_run_id"]
    key = aid + ":" + rid
    frozen = deepcopy(bound.store.get_entity("p1", "execution_contract", key))
    calls = []

    def loop(**kw):
        prompt = kw["user_message"]
        assert '"instruction":' not in prompt and '"specialist_plan":' in prompt
        assert "Read measured inputs" in prompt and "Write report with measured count" in prompt
        def full_view_forbidden(*args, **kwargs):
            pytest.fail("Hot stop/pause polling cannot build a full task view")

        with monkeypatch.context() as patch:
            patch.setattr(TaskCommands, "current", full_view_forbidden)
            assert kw["should_stop"]() is False and kw["should_pause"]() is False
        calls.append(prompt)
        return {"success": False, "reply": "Synthetic test intentionally produces no results"}

    runner.run_one(root, aid, rid, loop=loop, stop_process=lambda *args: True)
    assert calls
    assert bound.store.get_entity("p1", "execution_contract", key) == frozen
