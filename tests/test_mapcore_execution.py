from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from test_mapcore_store import store as mapcore_store_fixture
from test_mapcore_task_commands import commands as planning_fixture
from test_mapcore_task_commands import create, propose

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.store import HiResTransaction, MapCoreConflict

store = mapcore_store_fixture
commands = planning_fixture
HUMAN = Actor("human", "user")
REVIEWER = Actor("system", "observer-result-review")
OWNER = "runner1"
TOKEN = "x" * 48


@pytest.fixture
def runtime(commands):
    return ExecutionCommands(commands.store, "p1")


def confirm(runtime, receipt, request="confirm"):
    action_id = receipt["action_id"]
    preview = runtime.preview(action_id)
    return runtime.confirm(
        action_id,
        actor=HUMAN,
        expected_version=preview["snapshot"]["action_version"],
        approval_hash=preview["approval_hash"],
        request_id=request,
    )


def claim(runtime, receipt, *, owner=OWNER, token=TOKEN, capacity=2, request="claim"):
    return runtime.claim(
        receipt["action_id"],
        receipt["execution_run_id"],
        owner=owner,
        token=token,
        capacity=capacity,
        request_id=request,
    )


def start(runtime, receipt, request="start"):
    return runtime.started(
        receipt["action_id"],
        receipt["execution_run_id"],
        owner=OWNER,
        token=TOKEN,
        dispatch_id="process1",
        request_id=request,
    )


def finish(runtime, receipt, *, outcome="succeeded", outputs=(), request="finish"):
    return runtime.finish(
        receipt["action_id"],
        receipt["execution_run_id"],
        owner=OWNER,
        token=TOKEN,
        outcome=outcome,
        summary="Actual process outcome",
        reported_outputs=list(outputs),
        request_id=request,
    )


def control(runtime, receipt, command, *, version=0, request="control"):
    return runtime.control(
        receipt["action_id"],
        receipt["execution_run_id"],
        actor=HUMAN,
        command=command,
        expected_control_version=version,
        request_id=request,
    )


def tool(runtime, receipt, phase, call_id="call1", **extra):
    return runtime.record_call(
        receipt["action_id"],
        receipt["execution_run_id"],
        owner=OWNER,
        token=TOKEN,
        phase=phase,
        call={"call_id": call_id, "tool": "read_file", "args": {"path": "raw/input.csv"}, **extra},
        request_id=f"{call_id}:{phase}",
    )


def checkpoint(runtime, receipt):
    return runtime.checkpoint(
        receipt["action_id"],
        receipt["execution_run_id"],
        owner=OWNER,
        token=TOKEN,
        payload={
            "completed": "Data inventory",
            "next_step": "Render the remaining plot",
            "password": "hidden",
        },
        request_id="checkpoint",
    )


def launched(commands, runtime):
    receipt = confirm(runtime, create(commands))
    claim(runtime, receipt)
    start(runtime, receipt)
    return receipt


def test_session_status_and_tool_receipts_follow_run_lifecycle_without_writes(commands, runtime):
    task = create(commands)
    sid = commands.current(task['action_id'])[0]['session_id']

    def view(expected):
        head = commands.store.project('p1')['head_seq']
        result = commands.session_view(sid, selected_action_id=task['action_id'])
        assert result['status'] == expected
        assert commands.store.project('p1')['head_seq'] == head
        return result

    view('idle')
    r = confirm(runtime, task)
    view('queued')
    claim(runtime, r)
    start(runtime, r)
    tool(runtime, r, 'started')
    assert view('running')['current_action']['tool_calls'][0]['status'] == 'running'
    tool(runtime, r, 'completed', result='Persisted result', exit_code=0)
    p = control(runtime, r, 'pause')
    view('running')  # pausing until the Runtime acknowledges a safe boundary
    runtime.acknowledge_pause(r['action_id'], r['execution_run_id'], owner=OWNER, token=TOKEN,
                              pause_token=p['pause_token'], request_id='ack')
    paused = view('paused')
    assert paused['current_action']['tool_calls'][0]['result'] == 'Persisted result'
    assert paused['active_action_ids'] == [task['action_id']]
    control(runtime, r, 'resume', version=1, request='resume')
    view('running')
    finish(runtime, r)
    view('reviewing')
    runtime.review(r['action_id'], r['execution_run_id'], actor=REVIEWER,
                   goal_status='not_met', conclusion='More work needed', artifact_ids=[], request_id='review')
    assert view('idle')['current_action']['tool_calls'][0]['result'] == 'Persisted result'


def test_selected_idle_task_does_not_hide_another_live_run(commands, runtime):
    r = launched(commands, runtime)
    other = create(commands, 'second')
    sid = commands.current(r['action_id'])[0]['session_id']
    result = commands.session_view(sid, selected_action_id=other['action_id'])
    assert result['current_action']['status'] == 'awaiting_confirmation'
    assert result['status'] == 'running'
    assert result['active_action_ids'] == [r['action_id']]
    control(runtime, r, 'stop')
    assert commands.session_view(sid)['status'] == 'stopping'
    finish(runtime, r, outcome='failed')
    assert commands.session_view(sid)['status'] == 'idle'


def test_focused_get_preserves_session_without_exposing_sibling_traces(commands, runtime):
    from types import SimpleNamespace
    from backend.routes.mapcore_live_adapter import actions

    live = launched(commands, runtime)
    tool(runtime, live, "started")
    tool(runtime, live, "completed", result="receipt of live task", exit_code=0)
    sid = commands.current(live["action_id"])[0]["session_id"]
    bound = SimpleNamespace(project_id="p1", store=commands.store, tasks=lambda: commands)
    other = create(commands, "other")
    head = commands.store.project("p1")["head_seq"]
    for receipt in (other, live):
        params = dict(worker_id=1, view="selected", action_id=receipt["action_id"])
        view = actions(bound, params, None)["execution_session"]
        full = commands.session_view(sid, selected_action_id=receipt["action_id"])
        assert len(full["actions"]) == 2
        assert view["focused"] and view["actions"] == []
        for key in ("current_action", "runtime_slots", "projection", "active_action_ids", "status"):
            assert view[key] == full[key]
        assert view["status"] == "running" and view["active_action_ids"] == [live["action_id"]]
        assert ("receipt of live task" in str(view)) == (receipt == live)
    with pytest.raises(ValueError):
        actions(bound, {**params, "worker_id": 2}, None)
    with pytest.raises(ValueError):
        actions(bound, {**params, "action_id": "unknown"}, None)
    with pytest.raises(ValueError):
        commands.session_view(sid, selected_only=True)
    assert commands.store.project("p1")["head_seq"] == head


def test_selected_receipts_skip_only_terminal_prefix_of_same_run(commands, runtime):
    from types import SimpleNamespace
    from backend.routes.mapcore_live_adapter import actions

    live = launched(commands, runtime)
    bound = SimpleNamespace(project_id="p1", store=commands.store, tasks=lambda: commands)

    def read(**overrides):
        params = dict(worker_id=1, view="selected", action_id=live["action_id"],
                      known_run_id=live["execution_run_id"], after_sequence="1", after_call_id="call1")
        return actions(bound, {**params, **overrides}, None)["execution_session"]["current_action"]

    tool(runtime, live, "started")
    assert read()["tool_calls"][0]["status"] == "running"
    tool(runtime, live, "completed", result="old receipt", exit_code=0)
    assert read()["tool_calls"] == []
    tool(runtime, live, "started", call_id="call2")
    delta = read()
    assert delta["tool_call_count"] == 2 and delta["tool_calls_after"] == 1
    assert [c["status"] for c in delta["tool_calls"]] == ["running"]
    tool(runtime, live, "completed", call_id="call2", result="new", exit_code=0)
    assert [c["result"] for c in read()["tool_calls"]] == ["new"]
    for wrong in (dict(after_call_id="unknown"), dict(known_run_id="another"),
                  dict(after_sequence="not-int"), dict(after_sequence="-1")):
        assert [c["result"] for c in read(**wrong)["tool_calls"]] == ["old receipt", "new"]


def test_session_queries_do_not_scale_per_sibling(commands, runtime):
    from sqlalchemy import event

    live = launched(commands, runtime)
    sid = commands.current(live["action_id"])[0]["session_id"]
    def reads(focused):
        counts = []
        def count(*_):
            counts.append(1)
        event.listen(commands.store.engine, "before_cursor_execute", count)
        try:
            commands.session_view(sid, selected_action_id=live["action_id"], selected_only=focused)
        finally:
            event.remove(commands.store.engine, "before_cursor_execute", count)
        return len(counts)
    assert reads(True) == reads(False)
    create(commands, "second")
    pair = reads(True), reads(False)
    for i in range(12):
        create(commands, f"more-{i}")
    assert (reads(True), reads(False)) == pair


def test_stop_during_result_review_keeps_task_and_rejects_late_completion(commands, runtime):
    receipt = launched(commands, runtime)
    finish(runtime, receipt)
    result = control(runtime, receipt, 'stop')
    assert result['status'] == 'interrupted'
    state, action = commands.current(receipt['action_id'])
    assert not state['deleted'] and action['execution_run_id'] == receipt['execution_run_id']
    with pytest.raises((ValueError, MapCoreConflict)):
        runtime.review(receipt['action_id'], receipt['execution_run_id'], actor=REVIEWER,
                       goal_status='met', conclusion='Late review', artifact_ids=[], request_id='late-review')


def test_confirmation_freezes_contract_and_is_not_execution(commands, runtime):
    task = create(commands)
    before = commands.store.project("p1")["head_seq"]
    preview = runtime.preview(task["action_id"])
    assert commands.store.project("p1")["head_seq"] == before
    r = confirm(runtime, task)
    retry = runtime.confirm(
        task["action_id"],
        actor=HUMAN,
        expected_version=1,
        approval_hash=preview["approval_hash"],
        request_id="confirm",
    )
    assert r == retry and r["execution_started"] is False
    contract = commands.store.get_entity(
        "p1", "execution_contract", task["action_id"] + ":" + r["execution_run_id"]
    )
    assert contract["payload"]["plan"]["title"] == "Inspect inputs"
    assert contract["payload"]["output_dir"] == task["output_dir"]
    assert commands.current(task["action_id"])[1]["status"] == "confirmed"
    with commands.store.engine.connect() as conn:
        dispatch = conn.execute(select(db.dispatches)).mappings().one()
        assert dispatch["status"] == "pending" and dispatch["claim_digest"] == ""
        assert conn.execute(select(db.cursors)).first() is None


def test_changed_plan_hash_or_fake_specialist_consent_is_rejected(commands, runtime):
    r = create(commands)
    preview = runtime.preview(r["action_id"])
    with pytest.raises(ValueError, match="human"):
        runtime.confirm(
            r["action_id"],
            actor=Actor("specialist", "robin"),
            expected_version=1,
            approval_hash=preview["approval_hash"],
            request_id="bad",
        )
    proposal = propose(commands, r["action_id"], title="Changed")
    commands.adopt(r["action_id"], proposal["planning_run_id"], actor=HUMAN, request_id="adopt")
    with pytest.raises(MapCoreConflict):
        runtime.confirm(
            r["action_id"],
            actor=HUMAN,
            expected_version=1,
            approval_hash=preview["approval_hash"],
            request_id="old",
        )
    assert not commands.store.list_entities("p1", entity_type="execution_contract")["items"]


def test_confirmation_failure_rolls_back_dispatch_run_contract_and_status(
    commands, runtime, monkeypatch
):
    r = create(commands)
    original = HiResTransaction._append_change

    def fail(self, record):
        if record["event_type"] == "task.status_changed":
            raise RuntimeError("failed status commit")
        return original(self, record)

    with monkeypatch.context() as patch:
        patch.setattr(HiResTransaction, "_append_change", fail)
        with pytest.raises(RuntimeError):
            confirm(runtime, r)
    assert commands.current(r["action_id"])[1]["status"] == "awaiting_confirmation"
    assert not commands.store.list_entities("p1", entity_type="execution_contract")["items"]
    with commands.store.engine.connect() as conn:
        assert conn.execute(select(db.dispatches)).first() is None


def test_runtime_claim_capacity_is_atomic_and_restart_never_steals_it(commands, runtime):
    a, b = confirm(runtime, create(commands, "a"), "a"), confirm(
        runtime, create(commands, "b"), "b"
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda r: claim(runtime, r, capacity=1, request=r["action_id"]), [a, b])
        )
    assert sum(r["claimed"] for r in results) == 1
    winner = a if results[0]["claimed"] else b
    loser = b if winner == a else a
    with pytest.raises(MapCoreConflict, match="claim"):
        claim(runtime, winner, owner="restarted-worker", token="y" * 48, request="new-owner")
    finish(runtime, winner, outcome="failed")  # Launch failure settles a claimed queued run.
    assert claim(runtime, loser, capacity=1, request="after-release")["claimed"]


def test_parallel_runs_keep_separate_frozen_contracts_and_tool_history(commands, runtime):
    a, b = confirm(runtime, create(commands, "a"), "a"), confirm(
        runtime, create(commands, "b"), "b"
    )
    for r in [a, b]:
        claim(runtime, r, request=r["action_id"])
        start(runtime, r, request=r["action_id"])
        tool(runtime, r, "started", r["action_id"])
    assert (
        len(
            commands.session_view(commands.current(a["action_id"])[0]["session_id"])[
                "runtime_slots"
            ]
        )
        == 2
    )
    assert (
        runtime.trace(a["action_id"], a["execution_run_id"])["calls"][0]["call_id"]
        == a["action_id"]
    )
    with pytest.raises(ValueError):
        runtime.trace(a["action_id"], b["execution_run_id"])


def test_pause_is_acknowledged_only_after_tool_result_and_resume_reuses_run(commands, runtime):
    r = launched(commands, runtime)
    tool(runtime, r, "started")
    p = control(runtime, r, "pause")
    assert p["status"] == "running" and p["pause_state"] == "pausing"
    kwargs = dict(owner=OWNER, token=TOKEN, pause_token=p["pause_token"], request_id="ack")
    with pytest.raises(ValueError, match="Tool Call"):
        runtime.acknowledge_pause(r["action_id"], r["execution_run_id"], **kwargs)
    with pytest.raises(ValueError):
        tool(runtime, r, "started", "call2")
    tool(runtime, r, "completed", result="read actual table", exit_code=0)
    paused = runtime.acknowledge_pause(r["action_id"], r["execution_run_id"], **kwargs)
    assert paused["status"] == "paused" and paused["runtime_active"]
    draft = propose(commands, r["action_id"], title="Adjusted")
    with pytest.raises(ValueError, match="Release"):
        commands.adopt(r["action_id"], draft["planning_run_id"], actor=HUMAN, request_id="adopt")
    resumed = control(runtime, r, "resume", version=1, request="resume")
    assert resumed["status"] == "running" and resumed["execution_run_id"] == r["execution_run_id"]
    with pytest.raises(MapCoreConflict):
        runtime.acknowledge_pause(
            r["action_id"], r["execution_run_id"], **{**kwargs, "request_id": "late-ack"}
        )


def test_stop_waits_for_exit_and_keeps_card_results_and_slot(commands, runtime):
    r = launched(commands, runtime)
    stopped = control(runtime, r, "stop")
    assert stopped["status"] == "stopping" and stopped["runtime_active"]
    with pytest.raises(MapCoreConflict):
        runtime.prepare_attempt(
            r["action_id"], actor=HUMAN, expected_version=1, mode="rerun", request_id="too-soon"
        )
    # A racing success acknowledges exit, but cannot undo the user's Stop.
    result = finish(runtime, r, outcome="succeeded")
    assert result["status"] == "interrupted" and not result["runtime_active"]
    assert commands.current(r["action_id"])[1]["status"] == "interrupted"
    assert not commands.store.get_entity("p1", "task", r["action_id"])["deleted"]
    assert (
        commands.session_view(commands.current(r["action_id"])[0]["session_id"])["runtime_slots"]
        == []
    )


def test_withdrawing_unclaimed_run_cannot_later_dispatch(commands, runtime):
    r = confirm(runtime, create(commands))
    assert control(runtime, r, "stop")["status"] == "interrupted"
    with pytest.raises(ValueError):
        claim(runtime, r)


def test_successful_process_exit_does_not_fabricate_verified_completion(commands, runtime):
    r = launched(commands, runtime)
    out = commands.current(r["action_id"])[1]["output_dir"] + "/report.md"
    result = finish(runtime, r, outputs=[out])
    assert result["status"] == "reviewing"
    assert commands.current(r["action_id"])[1]["output_files"] == []
    with pytest.raises(ValueError, match="verified"):
        runtime.review(
            r["action_id"],
            r["execution_run_id"],
            actor=REVIEWER,
            goal_status="met",
            conclusion="Success",
            artifact_ids=[],
            request_id="review",
        )
    assert all(
        row["payload"]["availability"] != "available"
        for row in commands.store.list_entities("p1", entity_type="artifact")["items"]
    )
    commands.store.put_entity(
        "p1",
        "artifact",
        "verified-report",
        {
            "artifact_id": "verified-report",
            "path": out,
            "availability": "available",
            "producer_action_id": r["action_id"],
            "producer_execution_run_id": r["execution_run_id"],
        },
        expected_revision=0,
        actor=Actor("system", "file-service"),
        event_type="artifact.registered",
        idempotency_key="verified",
        owner_id="robin",
    )
    reviewed = runtime.review(
        r["action_id"],
        r["execution_run_id"],
        actor=REVIEWER,
        goal_status="met",
        conclusion="Two groups differ in the verified table",
        artifact_ids=["verified-report"],
        request_id="review",
    )
    assert reviewed["status"] == "completed"
    assert not any(
        e["event_type"] == "aim.accepted" for e in commands.store.changes_since("p1")["events"]
    )


def test_resume_pins_checkpoint_preserves_old_trace_and_does_not_bump_edition(commands, runtime):
    r = launched(commands, runtime)
    tool(runtime, r, "started")
    tool(runtime, r, "completed", result="Inventory finished")
    cp = checkpoint(runtime, r)
    finish(runtime, r, outcome="failed")
    original_contract = commands.store.get_entity(
        "p1", "execution_contract", r["action_id"] + ":" + r["execution_run_id"]
    )
    runtime.prepare_attempt(
        r["action_id"], actor=HUMAN, expected_version=1, mode="resume", request_id="resume"
    )
    new = confirm(runtime, r, "confirm2")
    assert new["execution_run_id"] != r["execution_run_id"]
    claim(runtime, new, request="claim2")
    contract = runtime.contract(r["action_id"], new["execution_run_id"], owner=OWNER, token=TOKEN)
    assert contract["delivery_version"] == contract["plan_version"] == 1
    assert contract["attempt_no"] == 2 and contract["output_dir"].endswith("/runs/002")
    assert contract["checkpoint_ref"] == cp["checkpoint_ref"]
    assert contract["base_execution_run_id"] == r["execution_run_id"]
    assert (
        runtime.trace(r["action_id"], r["execution_run_id"])["calls"][0]["result"]
        == "Inventory finished"
    )
    with pytest.raises(MapCoreConflict, match="Stale"):
        finish(runtime, r, outcome="failed", request="late-old-callback")
    assert (
        commands.store.get_entity("p1", "execution_contract", original_contract["entity_id"])
        == original_contract
    )


def test_tool_results_and_checkpoints_are_deduplicated_and_not_in_change_feed(commands, runtime):
    r = launched(commands, runtime)
    tool(runtime, r, "started")
    before = commands.store.project("p1")["head_seq"]
    tool(runtime, r, "completed", result="UNIQUE_RAW_TABLE", exit_code=0)
    tool(runtime, r, "completed", result="UNIQUE_RAW_TABLE", exit_code=0)
    assert commands.store.project("p1")["head_seq"] == before
    assert len(runtime.trace(r["action_id"], r["execution_run_id"])["calls"]) == 1
    with pytest.raises(MapCoreConflict):
        tool(runtime, r, "completed", result="Altered")
    cp = checkpoint(runtime, r)
    assert checkpoint(runtime, r) == cp
    stored = commands.store.get_entity(
        "p1", "execution_checkpoint", cp["checkpoint_ref"]["entity_id"]
    )
    assert stored["payload"]["context"]["password"] == "[redacted]"
    assert "UNIQUE_RAW_TABLE" not in str(commands.store.changes_since("p1")["events"])


def test_input_artifact_change_invalidates_preview_and_frozen_dispatch(commands, runtime):
    upstream = create(commands, "upstream")
    path = upstream["output_dir"] + "/report.md"
    artifact = {
        "artifact_id": "actual",
        "path": path,
        "availability": "available",
        "producer_action_id": upstream["action_id"],
        "producer_execution_run_id": "upstream-run",
    }
    commands.store.put_entity(
        "p1",
        "artifact",
        "actual",
        artifact,
        expected_revision=0,
        actor=Actor("system", "file-service"),
        event_type="artifact.registered",
        idempotency_key="artifact",
        owner_id="robin",
    )
    downstream = create(commands, "downstream", inputs=[path])
    preview = runtime.preview(downstream["action_id"])
    commands.store.put_entity(
        "p1",
        "artifact",
        "actual",
        {**artifact, "size": 24},
        expected_revision=1,
        actor=Actor("system", "file-service"),
        event_type="artifact.registered",
        idempotency_key="changed",
        owner_id="robin",
    )
    with pytest.raises(MapCoreConflict):
        runtime.confirm(
            downstream["action_id"],
            actor=HUMAN,
            expected_version=1,
            approval_hash=preview["approval_hash"],
            request_id="stale",
        )
    r = confirm(runtime, downstream)
    claim(runtime, r)
    commands.store.put_entity(
        "p1",
        "artifact",
        "actual",
        {**artifact, "path": "relocated/report.md"},
        expected_revision=2,
        actor=Actor("system", "file-service"),
        event_type="artifact.moved",
        idempotency_key="moved",
        owner_id="robin",
    )
    with pytest.raises(MapCoreConflict, match="input"):
        runtime.contract(r["action_id"], r["execution_run_id"], owner=OWNER, token=TOKEN)


@pytest.mark.parametrize("invalid_input", ["outputs/unregistered/result.csv", "artifact://missing"])
def test_missing_registered_input_blocks_confirmation(commands, runtime, invalid_input):
    r = create(commands)
    # Existing-plan edits do not use the new-task input gate. Execution must
    # still independently reject missing evidence at confirmation time.
    commands.save_plan(r["action_id"], actor=HUMAN, expected_version=1,
        request_id="edit-missing-input", proposal={"plan": {
            "title": "Inspect inputs", "specialist_plan": ["Read inputs"], "inputs": [invalid_input]}})
    with pytest.raises(ValueError, match="input"):
        runtime.preview(r["action_id"])


def test_runtime_evidence_rejects_wrong_claim_and_cross_project_reads(commands, runtime):
    r = launched(commands, runtime)
    with pytest.raises(MapCoreConflict, match="claim"):
        runtime.started(
            r["action_id"],
            r["execution_run_id"],
            owner="someone-else",
            token=TOKEN,
            dispatch_id="bad",
            request_id="bad",
        )
    with pytest.raises(MapCoreConflict, match="staged"):
        ExecutionCommands(commands.store, "p2").trace(r["action_id"], r["execution_run_id"])


@pytest.mark.parametrize("operation", ["started", "finish"])
def test_process_callback_failure_rolls_back_card_and_slot_together(
    commands, runtime, monkeypatch, operation
):
    r = confirm(runtime, create(commands))
    claim(runtime, r)
    if operation == "finish":
        start(runtime, r)
    before_task = commands.current(r["action_id"])[1]
    with commands.store.engine.connect() as conn:
        before_dispatch = dict(conn.execute(select(db.dispatches)).mappings().one())
    original = HiResTransaction._append_change

    def fail(self, record):
        if record["event_type"] == "task.status_changed":
            raise RuntimeError("status storage failure")
        return original(self, record)

    monkeypatch.setattr(HiResTransaction, "_append_change", fail)
    with pytest.raises(RuntimeError, match="storage"):
        start(runtime, r) if operation == "started" else finish(runtime, r)
    assert commands.current(r["action_id"])[1] == before_task
    with commands.store.engine.connect() as conn:
        assert dict(conn.execute(select(db.dispatches)).mappings().one()) == before_dispatch


def test_retry_attempts_keep_relative_outputs_and_clear_current_evidence(commands, runtime):
    from backend.services.mapcore.task_commands import TaskCommands

    # The accepted external plan can name its own reserved root. Storage
    # normalizes it once so all later run directories use the same contract.
    a = create(commands, expected_outputs=["outputs/T001_Inspect_inputs/report.md"])
    assert commands.current(a["action_id"])[0]["plan"]["expected_outputs"] == ["report.md"]
    for i in range(1, 4):
        r = confirm(runtime, a, f"confirm{i}")
        claim(runtime, r, request=f"claim{i}")
        start(runtime, r, request=f"start{i}")
        tool(runtime, r, "started", f"call{i}")
        tool(runtime, r, "completed", f"call{i}", result="Finished this call")
        finish(runtime, r, outcome="failed", request=f"end{i}")
        current = TaskCommands(commands.store, "p1").current(a["action_id"])[1]
        assert current["delivery_version"] == current["plan_version"] == 1
        assert current["attempt_no"] == i and current["tool_call_count"] == 1
        assert current["expected_outputs"] == [current["output_dir"] + "/report.md"]
        runtime.prepare_attempt(
            a["action_id"], actor=HUMAN, expected_version=i, mode="rerun", request_id=f"prepare{i}"
        )
        next_action = commands.current(a["action_id"])[1]
        assert next_action["result_digest"] is None and next_action["contract_ref"] is None
        assert next_action["dispatch_id"] is None and next_action["tool_call_count"] == 0
        assert (
            runtime.trace(a["action_id"], r["execution_run_id"])["calls"][0]["call_id"]
            == f"call{i}"
        )


def test_stop_during_tool_requires_terminal_receipt_before_exit(commands, runtime):
    r = launched(commands, runtime)
    tool(runtime, r, "started")
    control(runtime, r, "stop")
    with pytest.raises(ValueError, match="settle"):
        finish(runtime, r, outcome="interrupted")
    tool(runtime, r, "failed", result="Process terminated by Runtime", exit_code=143)
    assert finish(runtime, r, outcome="interrupted")["status"] == "interrupted"
    assert commands.current(r["action_id"])[1]["tool_call_count"] == 1
    assert runtime.trace(r["action_id"], r["execution_run_id"])["calls"][0]["status"] == "failed"


def test_durable_checkpoint_is_immutable_and_partial_review_is_not_completion(commands, runtime):
    r = launched(commands, runtime)
    cp = checkpoint(runtime, r)
    row = commands.store.get_entity("p1", "execution_checkpoint", cp["checkpoint_ref"]["entity_id"])
    with pytest.raises(MapCoreConflict, match="immutable"):
        commands.store.put_entity(
            "p1",
            "execution_checkpoint",
            row["entity_id"],
            {**row["payload"], "context": {}},
            expected_revision=1,
            actor=Actor("system", OWNER),
            event_type="execution.checkpoint_saved",
            idempotency_key="overwrite-checkpoint",
        )
    finish(runtime, r)
    with pytest.raises(ValueError, match="review"):
        runtime.review(
            r["action_id"],
            r["execution_run_id"],
            actor=Actor("specialist", "robin"),
            goal_status="met",
            conclusion="I claim success",
            artifact_ids=[],
            request_id="model-review",
        )
    result = runtime.review(
        r["action_id"],
        r["execution_run_id"],
        actor=REVIEWER,
        goal_status="not_met",
        conclusion="No evidence for the requested comparison",
        artifact_ids=[],
        request_id="partial-review",
    )
    assert result["status"] == "needs_attention"
    event = next(
        e
        for e in commands.store.changes_since("p1")["events"]
        if e["event_type"] == "execution.reviewed"
    )
    assert event["audience"] == "project" and event["execution_run_id"] == r["execution_run_id"]


def test_invalid_reported_paths_do_not_keep_an_exited_process_occupying_a_slot(commands, runtime):
    r = launched(commands, runtime)
    valid = commands.current(r["action_id"])[1]["output_dir"] + "/report.md"
    result = finish(runtime, r, outputs=[valid, "outputs/another-task/report.md", "../../outside"])
    assert result["status"] == "reviewing" and not result["runtime_active"]
    state, action = commands.current(r["action_id"])
    assert action["output_files"] == [] and action["output_validation_warnings"][0]["count"] == 2
    run = commands.store.get_entity(
        "p1", "execution_run", r["action_id"] + ":" + r["execution_run_id"]
    )
    assert run["payload"]["reported_outputs"] == [valid]
    assert not commands.session_view(state["session_id"])["runtime_slots"]


def test_binary_tool_output_with_nul_bytes_is_scrubbed_not_fatal(commands, runtime):
    # Regression: head-ing an ELF file put \x00 into the tool result; PostgreSQL JSONB
    # rejects U+0000 (UntranslatableCharacter), killing the whole tool loop mid-task.
    r = launched(commands, runtime)
    tool(runtime, r, "started", decision_summary="inspect \x00binary\x00 header")
    saved = tool(runtime, r, "completed", result="\x7fELF\x00\x00garbage\x00tail", exit_code=0)
    assert saved["ok"]
    calls = runtime.trace(r["action_id"], r["execution_run_id"])["calls"]
    assert len(calls) == 1
    serialized = str(calls)
    assert "\x00" not in serialized
    assert "�" in serialized
    assert "garbage" in serialized
