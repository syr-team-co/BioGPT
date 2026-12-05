"""Real MapCore Runner/SQL/File Service, isolated files and synthetic model turns."""

import hashlib
import json
from pathlib import Path

import pytest
from test_mapcore_planning_adapters import live as live_fixture
from test_mapcore_planning_adapters import store as store_fixture
from test_mapcore_task_commands import HUMAN, SPECIALIST, plan

from backend.services.mapcore.binding import resolve
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime import mapcore_acceptance as acceptance
from backend.services.runtime import mapcore_runner as runner

live = live_fixture
store = store_fixture


@pytest.fixture(autouse=True)
def historical_acceptance_contracts(monkeypatch):
    """Exercise contracts frozen before file-only publication became default."""
    from backend.services.runtime import file_delivery_policy
    monkeypatch.setattr(file_delivery_policy, "policy_extension", lambda **kw: {})

REQUEST = "Keep the measured count; report the answer using A or B, not a made-up option."


def create_task(live, *, source=REQUEST):
    root, tasks = live
    compact = plan(inputs=[])
    compact.pop("instruction")
    receipt = tasks.create(
        plan=compact,
        actor=SPECIALIST,
        worker_id=1,
        worker_type="analysis",
        request_id="create",
        source_request=source,
    )
    return resolve(root), receipt["action_id"]


def confirm(bound, aid):
    action = bound.tasks().current(aid)[1]
    preview = bound.executions().preview(aid)
    run = bound.executions().confirm(
        aid,
        actor=HUMAN,
        expected_version=action["version"],
        approval_hash=preview["approval_hash"],
        request_id="confirm:" + str(action["version"]),
    )
    return run["execution_run_id"]


def fake_loop(bound, *, text="measured count 137", tamper=False, no_receipt=False):
    def loop(**kw):
        from backend.services.runtime.project_write_boundary import runtime_roots

        root = runtime_roots(bound.project_path, kw["gateway_context"], "robin")[0].removeprefix(
            "/workspace/project_data/"
        )
        path = Path(bound.project_path) / root / "report.md"
        path.write_text(text)
        completion = kw["completion_verifier"]([str(path)])
        completion.update(status="completed", summary="count 137", limitations=[])
        if tamper:
            path.write_text("externally modified after finish_task")
        return {
            "success": True,
            "reply": "count 137",
            **({} if no_receipt else {"task_completion": completion}),
        }

    return loop


def patch_turns(monkeypatch, replies):
    prompts = []
    replies = iter(replies)

    def turn(bound, aid, rid, transport, prompt):
        prompts.append(prompt)
        value = next(replies)
        if isinstance(value, Exception):
            raise value
        if callable(value):
            value = value(bound, aid, rid, transport)
        return json.dumps(value) if isinstance(value, dict) else value

    monkeypatch.setattr(acceptance, "request_acceptance_turn", turn)
    return prompts


def run(bound, aid, rid, **kw):
    return runner.run_one(bound.project_path, aid, rid, stop_process=lambda *a: True, **kw)


def contract(bound, aid, rid):
    return bound.store.get_entity(bound.project_id, "execution_contract", aid + ":" + rid)[
        "payload"
    ]


def test_frozen_source_reaches_real_runner_and_does_not_follow_later_task_mutation(
    live, monkeypatch
):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    before = contract(bound, aid, rid)
    assert before["source_request"] == REQUEST and before["acceptance_required"]
    row = bound.store.get_entity(bound.project_id, "task", aid)
    bound.store.put_entity(
        bound.project_id,
        "task",
        aid,
        {**row["payload"], "source_request": "later text"},
        expected_revision=row["revision"],
        actor=SPECIALIST,
        event_type="task.status_changed",
        idempotency_key="mutate-text",
    )
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    original = fake_loop(bound)

    def loop(**kw):
        assert REQUEST in kw["user_message"] and "later text" not in kw["user_message"]
        return original(**kw)

    run(bound, aid, rid, loop=loop)
    assert len(prompts) == 1 and REQUEST in prompts[0]
    assert contract(bound, aid, rid) == before
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_numeric_answer_is_not_rejected_for_platform_appended_limitations(live, monkeypatch):
    from backend.services.session.mapcore_session_store import SessionStore

    bound, aid = create_task(live, source="Save final_answer.json with a single numeric answer and a short report.")
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    value = "0.7446808510638298"
    limitation = "VAF is an operational definition, not independent confirmation."
    display = value + "\nLimitations: " + limitation

    def loop(**kw):
        root = Path(bound.project_path) / frozen["output_dir"]
        (root / "report.md").write_text(value + "\n" + limitation)
        (root / "final_answer.json").write_text(json.dumps({"answer": float(value)}))
        receipt = kw["completion_verifier"]([str(root / "report.md"), str(root / "final_answer.json")])
        receipt.update(status="completed", summary=value, limitations=[limitation])
        return {"success": True, "reply": display, "task_completion": receipt}

    def check(_bound, _aid, _rid, transport):
        assert transport["summary"] == display  # UI/audit retains limitations.
        return {"verdict": "pass"}

    prompts = patch_turns(monkeypatch, [check])
    run(bound, aid, rid, loop=loop)
    summary_block = prompts[0].split("Unwrapped completion summary (separate from deliverable file contents):\n")[1].split("\n\nDeliverables")[0]
    assert summary_block == value
    assert limitation in prompts[0]  # Still present in the report evidence.
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    transport = SessionStore(bound).read("runtime:" + rid, "transport")
    assert transport["summary"] == display
    assert transport["task_completion"]["limitations"] == [limitation]


@pytest.mark.parametrize("files", [None, [], [{"path": "x", "content": "x"}] * 6])
def test_invalid_repair_shape_stops_without_publishing_or_losing_private_results(live, monkeypatch, files):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    prompts = patch_turns(monkeypatch, [
        {"verdict": "fixable", "repair_instruction": "Small format fix"},
        {"files": files},
    ])
    run(bound, aid, rid, loop=fake_loop(bound))
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "needs_attention"
    assert action["acceptance_check"]["detail"].startswith("acceptance_repair_invalid_files:")
    assert len(prompts) == 2
    assert (Path(bound.project_path) / frozen["output_dir"] / "report.md").read_text() == "measured count 137"
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()
    runner.run_one(bound.project_path, aid, rid, loop=lambda **kw: pytest.fail("No replay of a stopped Run"))
    assert len(prompts) == 2


def test_source_mutation_invalidates_confirmation_preview(live):
    bound, aid = create_task(live)
    preview = bound.executions().preview(aid)
    row = bound.store.get_entity(bound.project_id, "task", aid)
    bound.store.put_entity(
        bound.project_id,
        "task",
        aid,
        {**row["payload"], "source_request": "changed before confirmation"},
        expected_revision=row["revision"],
        actor=SPECIALIST,
        event_type="task.status_changed",
        idempotency_key="mutate-text",
    )
    with pytest.raises(MapCoreConflict):
        bound.executions().confirm(
            aid,
            actor=HUMAN,
            expected_version=1,
            approval_hash=preview["approval_hash"],
            request_id="stale-confirmation",
        )


@pytest.mark.parametrize(
    "reply",
    [{"verdict": "fail", "detail": "wrong format"}, RuntimeError("provider down"), "bad JSON"],
)
def test_failed_or_unavailable_acceptance_never_publishes(live, monkeypatch, reply):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    destination = Path(bound.project_path) / contract(bound, aid, rid)["result_output_dir"]
    # Existing bytes appearing after confirmation must remain untouched even on failure.
    destination.mkdir(parents=True, exist_ok=True)
    old = destination / "report.md"
    old.write_text("precious previous result")
    patch_turns(monkeypatch, [reply])
    run(bound, aid, rid, loop=fake_loop(bound))
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "needs_attention" and not action.get("publication_completed")
    assert action["acceptance_check"]["status"] in {"failed", "error"}
    assert old.read_text() == "precious previous result"
    assert not bound.store.list_entities(bound.project_id, entity_type="artifact")["items"] or all(
        r["payload"].get("availability") == "planned"
        for r in bound.store.list_entities(bound.project_id, entity_type="artifact")["items"]
    )


def test_repair_once_before_publication_refreshes_evidence_and_records_backup(live, monkeypatch):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    source = frozen["output_dir"] + "/report.md"
    destination = Path(bound.project_path) / frozen["result_output_dir"] / "report.md"

    def check_staging(_bound, _aid, _rid, _transport):
        assert not destination.exists()
        return {"verdict": "pass"}

    prompts = patch_turns(
        monkeypatch,
        [
            {
                "verdict": "fixable",
                "repair_instruction": "Format the answer as option A, retaining the measured count",
            },
            {"files": [{"path": source, "content": "A; measured count 137"}]},
            check_staging,
        ],
    )
    run(bound, aid, rid, loop=fake_loop(bound))
    assert len(prompts) == 3
    assert destination.read_text() == "A; measured count 137"
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "completed" and action["acceptance_check"]["status"] == "repaired"
    run_row = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    artifact = bound.store.get_entity(
        bound.project_id, "artifact", run_row["published_artifact_ids"][0]
    )["payload"]
    assert artifact["sha256"] == hashlib.sha256(destination.read_bytes()).hexdigest()
    repairs = [
        v["payload"]
        for v in bound.store.list_entities(bound.project_id, entity_type="file_operation")["items"]
        if v["payload"].get("operation") == "acceptance_repair"
    ]
    assert len(repairs) == 1 and repairs[0]["status"] == "completed"
    assert (Path(bound.project_path) / repairs[0]["backup"]).read_text() == "measured count 137"
    runner.run_one(bound.project_path, aid, rid, loop=lambda **kw: pytest.fail("no rerun"))
    assert len(prompts) == 3


@pytest.mark.parametrize("repair", ["outside", "symlink", "hardlink", "bad-recheck"])
def test_bad_repair_cannot_modify_existing_results_or_inputs(live, monkeypatch, repair):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    source = frozen["output_dir"] + "/report.md"
    victim = Path(bound.project_path) / "raw/input.csv"
    before = victim.read_bytes()
    original = fake_loop(bound)

    def loop(**kw):
        result = original(**kw)
        if repair in {"symlink", "hardlink"}:
            import os

            target = Path(bound.project_path) / frozen["output_dir"] / "trap.txt"
            if repair == "symlink":
                target.symlink_to(victim)
            else:
                os.link(victim, target)
        return result

    proposal = source if repair == "bad-recheck" else frozen["output_dir"] + "/trap.txt"
    if repair == "outside":
        proposal = "raw/input.csv"
    patch_turns(
        monkeypatch,
        [
            {"verdict": "fixable", "repair_instruction": "small fix"},
            {"files": [{"path": proposal, "content": "not accepted"}]},
            {"verdict": "fail"},
        ],
    )
    run(bound, aid, rid, loop=loop)
    assert victim.read_bytes() == before
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"


def test_changed_finish_task_evidence_cannot_be_blessed_by_a_passing_model(live, monkeypatch):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, rid, loop=fake_loop(bound, tamper=True))
    assert not prompts
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"


def test_old_contracts_without_source_remain_compatible_without_model_gate(live, monkeypatch):
    bound, aid = create_task(live, source=None)
    rid = confirm(bound, aid)
    monkeypatch.setattr(
        acceptance,
        "request_acceptance_turn",
        lambda *a: pytest.fail("old Run should not gain a model gate"),
    )
    run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_actual_update_failure_keeps_previous_artifacts_then_approved_retry_publishes(
    live, monkeypatch
):
    from test_task_unit_publication import change

    bound, aid = create_task(live)
    first = confirm(bound, aid)
    patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, first, loop=fake_loop(bound, text="old approved result"))
    destination = (
        Path(bound.project_path) / contract(bound, aid, first)["result_output_dir"] / "report.md"
    )
    assert destination.read_text() == "old approved result"
    tasks = bound.tasks()
    change(tasks, {"action_id": aid}, {})
    second = confirm(bound, aid)
    artifacts = {
        v["entity_id"]: v
        for v in bound.store.list_entities(bound.project_id, entity_type="artifact")["items"]
        if v["payload"].get("availability") == "available"
    }
    patch_turns(monkeypatch, [{"verdict": "fail", "detail": "does not meet the new contract"}])
    run(bound, aid, second, loop=fake_loop(bound, text="bad new result"))
    assert destination.read_text() == "old approved result"
    assert tasks.current(aid)[1]["status"] == "needs_attention"
    assert all(
        bound.store.get_entity(bound.project_id, "artifact", key) == value
        for key, value in artifacts.items()
    )
    old = tasks.current(aid)[1]
    bound.executions().prepare_attempt(
        aid, actor=HUMAN, expected_version=old["version"], mode="rerun", request_id="retry"
    )
    third = confirm(bound, aid)
    patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, third, loop=fake_loop(bound, text="approved new result"))
    assert destination.read_text() == "approved new result"
    assert any(
        (
            Path(bound.project_path)
            / bound.store.get_entity(bound.project_id, "artifact", key)["payload"]["path"]
        ).read_bytes()
        == b"old approved result"
        for key in artifacts
    )


def test_publication_recovery_reuses_saved_acceptance_without_another_model_call(live, monkeypatch):
    from backend.services.files import task_unit_publication

    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    original = task_unit_publication.publish
    monkeypatch.setattr(
        task_unit_publication, "publish", lambda *a: (_ for _ in ()).throw(BlockingIOError())
    )
    run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == "reviewing"
    monkeypatch.setattr(task_unit_publication, "publish", original)
    run(bound, aid, rid, loop=lambda **kw: pytest.fail("Never repeat computation"))
    assert len(prompts) == 1
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_interrupted_acceptance_does_not_repeat_the_repair(live, monkeypatch):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)

    def interrupted(*args):
        raise SystemExit("simulated process exit before a durable acceptance receipt")

    monkeypatch.setattr(acceptance, "request_acceptance_turn", interrupted)
    with pytest.raises(SystemExit):
        run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == "reviewing"
    monkeypatch.setattr(
        acceptance,
        "request_acceptance_turn",
        lambda *a: pytest.fail("No second acceptance attempt"),
    )
    run(bound, aid, rid, loop=lambda **kw: pytest.fail("No computation replay"))
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"


@pytest.mark.parametrize(
    "command, expected", [("stop", "interrupted"), ("cancel-run", "awaiting_confirmation")]
)
def test_cancel_during_acceptance_discards_late_reply_without_publication(
    live, monkeypatch, command, expected
):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)

    def cancel(bound, aid, rid, transport):
        action = bound.tasks().current(aid)[1]
        bound.executions().control(
            aid,
            rid,
            actor=HUMAN,
            command=command,
            expected_control_version=action["control_version"],
            request_id="cancel-during-gate",
        )
        return {"verdict": "pass"}

    patch_turns(monkeypatch, [cancel])
    run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == expected
    assert not (
        Path(bound.project_path) / contract(bound, aid, rid)["result_output_dir"] / "report.md"
    ).exists()


def test_acceptance_uses_frozen_model_binding_and_cancellable_transport(live, monkeypatch):
    from backend.services.biolab.worker import worker_agent_loop_service
    from backend.services.shared import openai_client_service

    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    calls = []

    def route(role, **kw):
        assert kw.get("binding"), "must not use the currently selected default"
        calls.append(kw["binding"])
        return {"client": object(), "model": "frozen-model", "provider_type": "openai_codex_oauth"}

    class Completer:
        def __init__(self, client, model, **kw):
            assert model == "frozen-model"

        def __call__(self, messages, *, use_tools, should_stop):
            assert use_tools is False and should_stop() is False
            return '{"verdict":"pass"}', None

    monkeypatch.setattr(openai_client_service, "resolve_openai_route", route)
    monkeypatch.setattr(worker_agent_loop_service, "_OpenAICompleter", Completer)
    run(bound, aid, rid, loop=fake_loop(bound))
    assert len(calls) == 1
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_historical_contract_is_not_backfilled_from_live_task(live, monkeypatch):
    from backend.services.mapcore.execution_commands import ExecutionCommands

    bound, aid = create_task(live)
    original = ExecutionCommands._snapshot

    def old_snapshot(self, conn, row, **options):
        snapshot = original(self, conn, row, **options)
        snapshot.pop("source_request", None)
        snapshot.pop("acceptance_required", None)
        return snapshot

    with monkeypatch.context() as history:
        history.setattr(ExecutionCommands, "_snapshot", old_snapshot)
        rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    monkeypatch.setattr(
        acceptance, "request_acceptance_turn", lambda *a: pytest.fail("Do not change an old Run")
    )
    run(bound, aid, rid, loop=fake_loop(bound))
    assert contract(bound, aid, rid) == frozen
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_output_change_after_acceptance_does_not_publish_unapproved_bytes(live, monkeypatch):
    from backend.services.files.mapcore_file_service import MapCoreFiles

    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    patch_turns(monkeypatch, [{"verdict": "pass"}])
    original = MapCoreFiles.publish_outputs

    def publish(self, action_id, run_id, **kwargs):
        (Path(bound.project_path) / frozen["output_dir"] / "report.md").write_text(
            "late external edit"
        )
        return original(self, action_id, run_id, **kwargs)

    monkeypatch.setattr(MapCoreFiles, "publish_outputs", publish)
    run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()


def test_disabled_gate_does_not_authorize_a_required_publication(live, monkeypatch):
    monkeypatch.setenv("SYRBIO_ACCEPTANCE_GATE", "0")
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    monkeypatch.setattr(
        acceptance, "request_acceptance_turn", lambda *a: pytest.fail("gate is disabled")
    )
    run(bound, aid, rid, loop=fake_loop(bound))
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "needs_attention"
    assert action["acceptance_check"]["status"] == "skipped"
    assert not (
        Path(bound.project_path) / contract(bound, aid, rid)["result_output_dir"] / "report.md"
    ).exists()


def test_repair_created_file_is_verified_registered_and_published(live, monkeypatch):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    extra = frozen["output_dir"] + "/notes.md"
    patch_turns(
        monkeypatch,
        [
            {"verdict": "fixable", "repair_instruction": "Add the missing format explanation"},
            {"files": [{"path": extra, "content": "Option A means count 137"}]},
            {"verdict": "pass"},
        ],
    )
    run(bound, aid, rid, loop=fake_loop(bound))
    action = bound.tasks().current(aid)[1]
    assert action["status"] == "completed"
    assert (
        Path(bound.project_path) / frozen["result_output_dir"] / "notes.md"
    ).read_text() == "Option A means count 137"
    receipt = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert {v["path"] for v in receipt["acceptance_check"]["verified_outputs"]} == {
        frozen["output_dir"] + "/report.md",
        extra,
    }


def test_file_service_and_review_reject_bypassing_acceptance(live):
    from test_mapcore_execution import claim, finish, start

    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    runtime = bound.executions()
    receipt = {"action_id": aid, "execution_run_id": rid}
    claim(runtime, receipt)
    start(runtime, receipt)
    frozen = contract(bound, aid, rid)
    path = frozen["output_dir"] + "/report.md"
    location = Path(bound.project_path) / path
    location.parent.mkdir(parents=True, exist_ok=True)
    location.write_text("unapproved result")
    finish(runtime, receipt, outputs=[path])
    with pytest.raises(MapCoreConflict, match="Acceptance must pass"):
        bound.files().publish_outputs(aid, rid, paths=[path], request_id="bypass-publication")
    with pytest.raises((ValueError, MapCoreConflict)):
        runtime.review(
            aid,
            rid,
            actor=acceptance.OBSERVER,
            goal_status="met",
            conclusion="Do not trust this claim",
            artifact_ids=[],
            request_id="bypass-review",
        )
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()


def test_chat_submission_and_update_freeze_their_own_verbatim_request(live, monkeypatch):
    from backend.routes import worker_routes as routes

    root, _ = live
    compact = plan(inputs=[])
    compact.pop("instruction")
    identity = dict(
        current_folder=root,
        worker_id=1,
        worker_type="analysis",
        worker_name="Robin",
        specialist_instance_id="robin",
        roster_entry_id="r1",
        gateway_context={
            "message_id": "create",
            "binding_decision": {
                "specialist_instance_id": "robin",
                "worker_id": 1,
                "session_id": "chat1",
            },
        },
    )
    created = routes._execute_worker_tool(
        **identity,
        tool_name="submit_plan",
        tool_args={"plan": compact},
        user_message=REQUEST,
        chat_run_id="create-chat",
    )
    assert created["ok"] and created["authority"] == "mapcore"
    bound, aid = resolve(root), created["action_id"]
    first = confirm(bound, aid)
    first_contract = contract(bound, aid, first)
    patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, first, loop=fake_loop(bound))
    updated_request = "Use the newly requested response format, retaining measured counts."
    updated = routes._execute_worker_tool(
        **identity,
        tool_name="project_tasks",
        user_message=updated_request,
        chat_run_id="update-chat",
        tool_args={
            "operation": "plan_change",
            "target_action_id": aid,
            "expected_target_version": bound.tasks().current(aid)[1]["version"],
            "request": "This is the model's rewrite, not the user text",
            "proposal": {
                "change_summary": "Revise report format",
                "execution_strategy": "reuse",
                "plan": {**compact, "title": "Updated report"},
            },
        },
    )
    assert updated["ok"] and updated["status"] == "plan_saved", updated
    assert not bound.tasks().current(aid)[1].get("acceptance_check")
    second = confirm(bound, aid)
    assert contract(bound, aid, second)["source_request"] == updated_request
    assert contract(bound, aid, first) == first_contract


@pytest.mark.parametrize(
    "operation, source", [("regenerate", "New user wording"), ("modify", None)]
)
def test_plan_regeneration_and_source_less_compatibility_calls(live, operation, source):
    from backend.services.specialist import task_planning_service as planning

    bound, aid = create_task(live)
    compact = plan(inputs=[], title="Revised plan")
    compact.pop("instruction")
    saved = planning.submit_proposal(
        bound.project_path,
        aid,
        specialist_instance_id="robin",
        expected_version=1,
        operation=operation,
        chat_run_id="update",
        source_request=source,
        request_text="not an authoritative original",
        proposal={
            "change_summary": "Update the plan",
            "execution_strategy": "reuse",
            "plan": compact,
        },
    )
    assert saved["ok"] and saved["status"] == "plan_saved"
    rid = confirm(bound, aid)
    assert contract(bound, aid, rid)["source_request"] == (source or REQUEST)
