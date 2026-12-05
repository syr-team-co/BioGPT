from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from backend.services.gateway.binding_engine import BindingResolutionError
from backend.services.gateway.domain import BindingDecision, MessageEnvelope, utc_now_iso
from backend.services.gateway.gateway_engine import GatewayEngine
from backend.services.gateway.project_binding_store import ProjectBindingStore
from backend.services.observer.domain import ObserverEvent
from backend.services.observer.observer_engine import ObserverEngine
from backend.services.observer.observer_store import (
    ObserverMilestoneTransitionError,
    ObserverProjectMapVersionConflictError,
    ObserverRiskReviewVersionConflictError,
    ObserverTaskVersionConflictError,
    ProjectObserverStore,
)


def _envelope(project, *, message_id_suffix: str = "one") -> MessageEnvelope:
    return MessageEnvelope.create(
        source="aichat",
        message_type="command.aichat.send",
        project_id="prj_observer_test",
        project_path=str(project),
        channel_id="aichat.main",
        conversation_id="aichat:7",
        actor_id="user",
        correlation_id=f"corr_{message_id_suffix}",
        payload={"chat_id": 7, "user_input": "hello"},
    )


def _decision(envelope: MessageEnvelope) -> BindingDecision:
    return BindingDecision(
        decision_id="bd_observer_test",
        message_id=envelope.message_id,
        project_id=envelope.project_id,
        project_path=envelope.project_path,
        channel_id=envelope.channel_id,
        conversation_id=envelope.conversation_id,
        session_id="gws_observer_test",
        binding_source="explicit_instance",
        decision_reason="test",
        resolution_status="resolved",
        created_at=utc_now_iso(),
        specialist_profile_id="sp_observer_test",
        specialist_instance_id="spi_7777777777777777",
        worker_id=42,
        worker_name="AI Chat Assistant",
        worker_type="ai_chat_assistant",
        binding_id="bnd_observer_test",
    )


def test_observer_ledger_projects_gateway_conversation_and_specialist(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    envelope = _envelope(project)
    decision = _decision(envelope)

    accepted = observer.observe_gateway_envelope(envelope)
    resolved = observer.observe_binding_decision(envelope, decision)

    assert accepted.sequence == 1
    assert resolved.sequence == 2
    timeline = observer.timeline(str(project))
    assert [event["event_type"] for event in timeline] == [
        "gateway.message.accepted",
        "gateway.binding.resolved",
    ]
    state = observer.state(str(project), project_id=envelope.project_id)
    assert state["revision"] == 2
    assert state["event_count"] == 2
    assert state["event_type_counts"]["gateway.message.accepted"] == 1
    assert state["gateway_sessions"]["gws_observer_test"][
        "specialist_instance_id"
    ] == "spi_7777777777777777"
    assert state["specialists"]["spi_7777777777777777"]["binding_count"] == 1
    conversation = state["conversations"]["aichat|aichat.main|aichat:7"]
    assert conversation["message_count"] == 1
    assert conversation["session_id"] == "gws_observer_test"


def test_observer_records_binding_failure_and_filters_timeline(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    envelope = _envelope(project)

    observer.observe_gateway_envelope(envelope)
    observer.observe_binding_failure(
        envelope,
        BindingResolutionError("No deterministic Specialist binding"),
    )

    failures = observer.timeline(
        str(project),
        event_types=["gateway.binding.failed"],
        conversation_id="aichat:7",
    )
    assert len(failures) == 1
    assert failures[0]["severity"] == "error"
    assert failures[0]["payload"]["error_type"] == "BindingResolutionError"
    state = observer.state(str(project), project_id=envelope.project_id)
    assert state["recent_failures"][0]["error"].startswith("No deterministic")


def test_observer_projects_runtime_and_resume_pack(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    runtime = {
        "runtime_id": "rtm_observer",
        "runtime_kind": "docker_specialist",
        "status": "running",
        "runtime_version": 3,
        "generation": 1,
        "session_id": "ses_observer",
        "specialist_instance_id": "spi_observer",
        "resource": {"container_id": "container-observer"},
        "health": {"status": "healthy", "available": True},
        "session_sync_status": "attached",
    }

    observer.record(
        event_type="runtime.running",
        project_id="prj_observer_runtime",
        project_path=str(project),
        source="runtime_engine",
        subject_type="runtime",
        subject_id=runtime["runtime_id"],
        session_id=runtime["session_id"],
        payload={"runtime": runtime},
        idempotency_key="observer:runtime:running",
    )

    state = observer.state(str(project), project_id="prj_observer_runtime")
    projected = state["runtimes"]["rtm_observer"]
    specialist = state["specialists"]["spi_observer"]
    pack = observer.resume_pack(str(project), project_id="prj_observer_runtime")
    diagnostics = observer.diagnostics(
        str(project), project_id="prj_observer_runtime"
    )

    assert projected["health"]["available"] is True
    assert specialist["active_runtime_id"] == "rtm_observer"
    assert specialist["container_id"] == "container-observer"
    assert pack["runtimes"][0]["runtime_id"] == "rtm_observer"
    assert pack["truncation"]["runtimes"] == {"included": 1, "total": 1}
    assert diagnostics["ingress_coverage"]["runtime"] is True


def test_observer_state_can_be_rebuilt_and_append_recovers_revision(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectObserverStore()
    observer = ObserverEngine(store=store)
    envelope = _envelope(project)
    observer.observe_gateway_envelope(envelope)
    observer.observe_binding_decision(envelope, _decision(envelope))

    store.state_file(str(project)).write_text("{}", encoding="utf-8")
    rebuilt = observer.rebuild(str(project), project_id=envelope.project_id)
    assert rebuilt["revision"] == 2
    assert rebuilt["event_count"] == 2

    stale = dict(rebuilt)
    stale["revision"] = 1
    stale["event_count"] = 1
    store.state_file(str(project)).write_text(
        json.dumps(stale),
        encoding="utf-8",
    )
    third = observer.observe_gateway_envelope(_envelope(project, message_id_suffix="two"))
    assert third.sequence == 3
    assert observer.state(str(project))["event_count"] == 3

    ledger_rows = [
        json.loads(line)
        for line in store.events_file(str(project)).read_text(encoding="utf-8").splitlines()
    ]
    assert [row["sequence"] for row in ledger_rows] == [1, 2, 3]


def test_gateway_emits_observer_events_for_success_and_failure(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    binding_store = ProjectBindingStore()
    observer = ObserverEngine(store=ProjectObserverStore())

    class ResolvedBindings:
        store = binding_store

        @staticmethod
        def resolve(envelope):
            return _decision(envelope)

    gateway = GatewayEngine(
        bindings=ResolvedBindings(),
        store=binding_store,
        observer=observer,
    )
    prepared = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 42,
        }
    )
    assert prepared.binding.session_id == "gws_observer_test"

    class FailedBindings:
        store = binding_store

        @staticmethod
        def resolve(_envelope):
            raise BindingResolutionError("cannot bind")

    failed_gateway = GatewayEngine(
        bindings=FailedBindings(),
        store=binding_store,
        observer=observer,
    )
    with pytest.raises(BindingResolutionError, match="cannot bind"):
        failed_gateway.prepare_aichat_command(
            {
                "chat_id": 8,
                "current_folder": str(project),
                "worker_id": 42,
            }
        )

    events = observer.timeline(str(project))
    assert [event["event_type"] for event in events] == [
        "gateway.message.accepted",
        "gateway.binding.resolved",
        "gateway.message.accepted",
        "gateway.binding.failed",
    ]


def test_observer_failure_never_blocks_gateway_dispatch(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    binding_store = ProjectBindingStore()

    class Bindings:
        store = binding_store

        @staticmethod
        def resolve(envelope):
            return _decision(envelope)

    failing_observer = SimpleNamespace(
        observe_gateway_envelope=lambda *_args: (_ for _ in ()).throw(OSError("disk")),
        observe_binding_decision=lambda *_args: (_ for _ in ()).throw(OSError("disk")),
        observe_binding_failure=lambda *_args: (_ for _ in ()).throw(OSError("disk")),
    )
    gateway = GatewayEngine(
        bindings=Bindings(),
        store=binding_store,
        observer=failing_observer,
    )

    prepared = gateway.prepare_aichat_command(
        {"chat_id": 7, "current_folder": str(project), "worker_id": 42}
    )

    assert prepared.binding.specialist_instance_id == "spi_7777777777777777"


def test_observer_serializes_concurrent_project_appends(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())

    with ThreadPoolExecutor(max_workers=8) as executor:
        events = list(
            executor.map(
                lambda index: observer.observe_gateway_envelope(
                    _envelope(project, message_id_suffix=str(index))
                ),
                range(20),
            )
        )

    assert sorted(event.sequence for event in events) == list(range(1, 21))
    assert [
        event["sequence"] for event in observer.timeline(str(project), limit=100)
    ] == list(range(1, 21))
    state = observer.state(str(project), project_id="prj_observer_test")
    assert state["event_count"] == 20
    assert state["conversations"]["aichat|aichat.main|aichat:7"][
        "message_count"
    ] == 20


def test_observer_state_read_repairs_projection_after_append_crash(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectObserverStore()
    observer = ObserverEngine(store=store)
    observer.observe_gateway_envelope(_envelope(project))

    state_path = store.state_file(str(project))
    stale = json.loads(state_path.read_text(encoding="utf-8"))
    stale["revision"] = 0
    stale["event_count"] = 0
    state_path.write_text(json.dumps(stale), encoding="utf-8")

    repaired = observer.state(str(project), project_id="prj_observer_test")

    assert repaired["revision"] == 1
    assert repaired["event_count"] == 1
    assert json.loads(state_path.read_text(encoding="utf-8"))["revision"] == 1


def test_observer_diagnostics_and_recovery_drill_repair_projection(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectObserverStore()
    observer = ObserverEngine(store=store)
    observer.observe_gateway_envelope(_envelope(project))

    tasks_path = store.tasks_file(str(project))
    tasks_payload = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks_payload["revision"] = 0
    tasks_path.write_text(json.dumps(tasks_payload), encoding="utf-8")

    diagnostics = observer.diagnostics(
        str(project),
        project_id="prj_observer_test",
    )
    dry_run = observer.recovery_drill(
        str(project),
        project_id="prj_observer_test",
    )
    repaired = observer.recovery_drill(
        str(project),
        project_id="prj_observer_test",
        repair_projection=True,
    )

    assert diagnostics["status"] == "degraded"
    assert diagnostics["ledger"]["valid"] is True
    assert diagnostics["projection"]["repair_recommended"] is True
    assert dry_run["status"] == "repair_available"
    assert dry_run["before"]["projection"]["consistent"] is False
    assert repaired["status"] == "repaired"
    assert repaired["after"]["projection"]["consistent"] is True


def test_observer_recovery_drill_blocks_on_corrupt_ledger(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectObserverStore()
    observer = ObserverEngine(store=store)
    observer.observe_gateway_envelope(_envelope(project))
    with store.events_file(str(project)).open("a", encoding="utf-8") as handle:
        handle.write("{truncated\n")

    diagnostics = observer.diagnostics(
        str(project),
        project_id="prj_observer_test",
    )
    drill = observer.recovery_drill(
        str(project),
        project_id="prj_observer_test",
        repair_projection=True,
    )

    assert diagnostics["status"] == "degraded"
    assert diagnostics["ledger"]["valid"] is False
    assert diagnostics["ledger"]["invalid_lines"][0]["line"] == 2
    assert drill["status"] == "blocked"
    assert drill["recoverable"] is False


def test_observer_projects_binding_lifecycle_and_conflicts(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    active = {
        "binding_id": "bnd_test",
        "binding_version": 2,
        "status": "active",
        "project_id": "prj_observer_test",
        "source": "aichat",
        "channel_id": "aichat.main",
        "conversation_id": "aichat:7",
        "session_id": "gws_observer_test",
        "binding_source": "manual_rebind",
        "specialist_profile_id": "sp_observer_test",
        "specialist_instance_id": "spi_7777777777777777",
        "worker_id": 42,
        "worker_name": "AI Chat Assistant",
        "worker_type": "ai_chat_assistant",
    }
    observer.observe_binding_rebound(
        project_id="prj_observer_test",
        project_path=str(project),
        result={"changed": True, "previous": None, "binding": active},
        actor_id="user-1",
        reason="Switch analyst",
    )
    revoked = {**active, "binding_version": 3, "status": "revoked"}
    observer.observe_binding_revoked(
        project_id="prj_observer_test",
        project_path=str(project),
        result={"changed": True, "previous": active, "binding": revoked},
        actor_id="user-1",
        reason="Pause conversation",
    )
    observer.observe_binding_conflict(
        project_id="prj_observer_test",
        project_path=str(project),
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
        expected_version=1,
        actual_version=3,
        actor_id="user-2",
    )

    state = observer.state(str(project), project_id="prj_observer_test")
    assert state["gateway_sessions"]["gws_observer_test"]["binding_status"] == "revoked"
    assert state["gateway_sessions"]["gws_observer_test"]["binding_version"] == 3
    assert state["conversations"]["aichat|aichat.main|aichat:7"][
        "binding_status"
    ] == "revoked"
    assert state["event_type_counts"] == {
        "binding.rebound": 1,
        "binding.revoked": 1,
        "binding.conflict": 1,
    }
    assert state["recent_failures"][-1]["actual_binding_version"] == 3


def test_observer_v2_projects_task_lifecycle_artifacts_and_project_progress(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    output = project / "results" / "summary.csv"
    output.parent.mkdir()
    output.write_text("sample,value\na,1\n", encoding="utf-8")
    observer = ObserverEngine(store=ProjectObserverStore())

    proposed = observer.propose_task(
        str(project),
        {
            "task_id": "task_qc",
            "title": "Quality control",
            "objective": "Validate sample quality",
            "user_confirmation_required": True,
            "completion_criteria": ["QC table exists"],
            "expected_outputs": ["results/summary.csv"],
        },
        idempotency_key="proposal:task_qc:v1",
    )
    duplicate = observer.propose_task(
        str(project),
        {
            "task_id": "task_qc",
            "title": "Quality control",
            "user_confirmation_required": True,
        },
        idempotency_key="proposal:task_qc:v1",
    )
    observer.confirm_task(
        str(project),
        "task_qc",
        expected_task_version=1,
        idempotency_key="confirm:task_qc:v1",
    )
    observer.transition_task(
        str(project),
        "task_qc",
        status="queued",
        dispatch_id="dispatch-7",
        idempotency_key="queue:task_qc:dispatch-7",
    )
    observer.observe_task_started(
        project_path=str(project),
        task_id="task_qc",
        execution_session_id="exec-7",
        specialist_instance_id="spi_qc",
        worker_id=7,
        idempotency_key="start:task_qc:exec-7",
    )
    observer.observe_task_result(
        project_path=str(project),
        task_id="task_qc",
        execution_session_id="exec-7",
        result={
            "status": "success",
            "summary": "QC completed",
            "output_files": ["results/summary.csv"],
        },
        idempotency_key="result:task_qc:exec-7",
    )

    assert duplicate.event_id == proposed.event_id
    state = observer.state(str(project))
    task = state["tasks"]["task_qc"]
    assert task["status"] == "succeeded"
    assert task["task_version"] == 5
    assert task["execution_session_id"] == "exec-7"
    assert task["output_files"] == ["results/summary.csv"]
    assert len(task["artifact_ids"]) == 1
    artifact = next(iter(state["artifacts"].values()))
    assert artifact["exists"] is True
    assert artifact["size_bytes"] > 0
    assert state["project"]["status"] == "completed"
    assert state["project"]["progress"]["percent"] == 100
    assert ProjectObserverStore.project_state_file(str(project)).is_file()
    assert ProjectObserverStore.tasks_file(str(project)).is_file()
    assert ProjectObserverStore.artifacts_file(str(project)).is_file()
    assert ProjectObserverStore.decisions_file(str(project)).is_file()

    rebuilt = observer.rebuild(str(project))
    assert rebuilt["tasks"]["task_qc"]["status"] == "succeeded"
    assert rebuilt["project"]["progress"]["completed"] == 1


def test_observer_task_transition_rejects_stale_version(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.propose_task(
        str(project),
        {"task_id": "task_one", "user_confirmation_required": True},
    )

    with pytest.raises(ObserverTaskVersionConflictError) as error:
        observer.confirm_task(
            str(project),
            "task_one",
            expected_task_version=2,
        )

    assert error.value.actual_version == 1
    assert observer.task(str(project), "task_one")["status"] == "awaiting_confirmation"


def test_observer_project_map_is_editable_versioned_and_replayable(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())

    event = observer.set_project_map(
        project_path=str(project),
        direction="Understand the tumor microenvironment",
        phase="Data understanding",
        milestones=[
            {"title": "Inventory samples", "status": "in_progress"},
            {"title": "Confirm sample groups", "status": "pending"},
        ],
        current_task="Confirm sample groups",
        next_step="Prepare the analysis design",
        expected_map_version=0,
        actor_id="owner",
    )

    state = observer.state(str(project))
    project_map = state["project"]["project_map"]
    assert event.event_type == "project.map.updated"
    assert project_map["map_version"] == 1
    assert project_map["direction"] == "Understand the tumor microenvironment"
    assert project_map["milestones"][0]["status"] == "in_progress"
    assert state["project"]["objective"] == project_map["direction"]
    assert state["project"]["objective_status"] == "confirmed"

    with pytest.raises(ObserverProjectMapVersionConflictError) as error:
        observer.set_project_map(
            project_path=str(project),
            direction="A stale edit",
            expected_map_version=0,
        )
    assert error.value.actual_version == 1

    rebuilt = observer.rebuild(str(project))
    assert rebuilt["project"]["project_map"] == project_map


def test_observer_project_maps_are_isolated_per_specialist_instance(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())

    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Prepare the Seurat analysis",
        current_task="Confirm sample groups",
        expected_map_version=0,
    )
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_jimmy",
        direction="Review the R environment",
        current_task="Check package versions",
        expected_map_version=0,
    )

    state = observer.state(str(project))
    robin = state["specialists"]["spec_robin"]["project_map"]
    jimmy = state["specialists"]["spec_jimmy"]["project_map"]
    assert robin["map_version"] == 1
    assert jimmy["map_version"] == 1
    assert robin["current_task"] == "Confirm sample groups"
    assert jimmy["current_task"] == "Check package versions"
    assert state["project"]["objective_status"] == "unset"

    rebuilt = observer.rebuild(str(project))
    assert rebuilt["specialists"]["spec_robin"]["project_map"] == robin
    assert rebuilt["specialists"]["spec_jimmy"]["project_map"] == jimmy


def test_specialist_project_map_review_applies_only_evidence_backed_routine_updates(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Understand the tumor microenvironment",
        phase="Data understanding",
        milestones=[
            {"milestone_id": "mil_inventory", "title": "Inventory samples"},
            {"milestone_id": "mil_groups", "title": "Confirm sample groups"},
        ],
        current_task="Inventory samples",
        next_step="Confirm sample groups",
        expected_map_version=0,
    )

    result = observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=1,
        review={
            "result": "update_required",
            "expected_map_version": 1,
            "completed_milestones": [
                {
                    "milestone_id": "mil_inventory",
                    "evidence": ["artifacts/sample_inventory.csv"],
                    "reason": "The inventory artifact contains every discovered sample.",
                },
                {
                    "milestone_id": "mil_groups",
                    "evidence": [],
                    "reason": "This must not be accepted without evidence.",
                },
            ],
            "current_task": "Confirm sample groups",
            "next_step": "Create the analysis design",
            "proposed_adjustments": [
                {
                    "field": "direction",
                    "proposal": "Focus only on immune cells",
                    "reason": "A possible narrower follow-up",
                    "evidence": ["artifacts/sample_inventory.csv"],
                }
            ],
            "reason": "Inventory is complete; grouping remains open.",
        },
        idempotency_key="review-turn-1",
    )

    assert result["result"] == "updated_with_proposal"
    assert result["map_version_after"] == 2
    state = observer.state(str(project))
    specialist = state["specialists"]["spec_robin"]
    project_map = specialist["project_map"]
    assert project_map["direction"] == "Understand the tumor microenvironment"
    assert project_map["phase"] == "Data understanding"
    assert project_map["current_task"] == "Confirm sample groups"
    assert project_map["next_step"] == "Create the analysis design"
    assert (
        project_map["milestones"][0]["status"]
        == "awaiting_user_acceptance"
    )
    completion_claim = project_map["milestones"][0]["completion_claim"]
    assert completion_claim["evidence"] == ["artifacts/sample_inventory.csv"]
    assert completion_claim["reason"] == (
        "The inventory artifact contains every discovered sample."
    )
    assert completion_claim["claimed_by"] == "specialist:spec_robin"
    assert completion_claim["claimed_at"]
    assert project_map["milestones"][1]["status"] == "pending"
    assert specialist["last_project_map_review"]["result"] == "updated_with_proposal"
    assert specialist["project_map_review_count"] == 1
    assert specialist["pending_project_map_adjustments"][0]["field"] == "direction"
    assert specialist["pending_project_map_adjustments"][0]["status"] == "pending_confirmation"

    rebuilt = observer.rebuild(str(project))
    rebuilt_specialist = rebuilt["specialists"]["spec_robin"]
    assert rebuilt_specialist["project_map"] == project_map
    assert rebuilt_specialist["last_project_map_review"] == specialist["last_project_map_review"]


def test_project_map_milestone_requires_human_acceptance_and_replays(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Understand the tumor microenvironment",
        milestones=[
            {"milestone_id": "mil_inventory", "title": "Inventory samples"},
        ],
        current_task="Inventory samples",
        expected_map_version=0,
    )

    observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=1,
        review={
            "completed_milestones": [
                {
                    "milestone_id": "mil_inventory",
                    "evidence": ["artifacts/sample_inventory.csv"],
                    "reason": "All samples are listed.",
                }
            ]
        },
        idempotency_key="claim-inventory",
    )
    claimed = observer.state(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]
    assert claimed["map_version"] == 2
    assert claimed["milestones"][0]["status"] == "awaiting_user_acceptance"
    assert any(
        event["event_type"]
        == "specialist.project_map.milestone.completion_claimed"
        for event in observer.timeline(str(project), limit=20)
    )

    accepted_event = observer.accept_project_map_milestone(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        milestone_id="mil_inventory",
        expected_map_version=2,
        actor_id="owner",
        reason="The inventory is complete and readable.",
        idempotency_key="accept-inventory",
    )
    assert (
        accepted_event.event_type
        == "specialist.project_map.milestone.completion_accepted"
    )
    accepted = observer.state(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]
    assert accepted["map_version"] == 3
    assert accepted["milestones"][0]["status"] == "completed"
    assert accepted["milestones"][0]["completion_review"]["status"] == "accepted"
    assert accepted["milestones"][0]["completion_review"]["reviewed_by"] == "owner"

    replayed = observer.rebuild(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]
    assert replayed == accepted


def test_project_map_milestone_rejection_returns_to_in_progress(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Analyze samples",
        milestones=[
            {
                "milestone_id": "mil_qc",
                "title": "Complete QC",
                "status": "in_progress",
            }
        ],
        expected_map_version=0,
    )
    observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=1,
        review={
            "completed_milestones": [
                {
                    "milestone_id": "mil_qc",
                    "evidence": ["outputs/qc.csv"],
                    "reason": "QC ran.",
                }
            ]
        },
    )

    rejected_event = observer.reject_project_map_milestone(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        milestone_id="mil_qc",
        expected_map_version=2,
        actor_id="owner",
        reason="The report is missing threshold justification.",
    )
    assert (
        rejected_event.event_type
        == "specialist.project_map.milestone.completion_rejected"
    )
    project_map = observer.state(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]
    assert project_map["map_version"] == 3
    assert project_map["milestones"][0]["status"] == "in_progress"
    completion_review = project_map["milestones"][0]["completion_review"]
    assert completion_review["status"] == "rejected"
    assert completion_review["reviewed_by"] == "owner"
    assert completion_review["reviewed_at"]
    assert completion_review["reason"] == (
        "The report is missing threshold justification."
    )


def test_specialist_cannot_grant_final_milestone_acceptance(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Analyze samples",
        milestones=[
            {
                "milestone_id": "mil_qc",
                "title": "Complete QC",
                "status": "in_progress",
            }
        ],
        expected_map_version=0,
    )
    observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=1,
        review={
            "completed_milestones": [
                {
                    "milestone_id": "mil_qc",
                    "evidence": ["outputs/qc.csv"],
                }
            ]
        },
    )

    with pytest.raises(ValueError, match="Only a user"):
        observer.accept_project_map_milestone(
            project_path=str(project),
            specialist_instance_id="spec_robin",
            milestone_id="mil_qc",
            expected_map_version=2,
            actor_id="specialist:spec_robin",
        )


def test_specialist_map_update_cannot_write_completed_directly(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())

    with pytest.raises(
        ObserverMilestoneTransitionError,
        match="set to completed by a Project Map update",
    ):
        observer.set_project_map(
            project_path=str(project),
            specialist_instance_id="spec_robin",
            direction="Analyze samples",
            milestones=[
                {
                    "milestone_id": "mil_qc",
                    "title": "Complete QC",
                    "status": "completed",
                }
            ],
            expected_map_version=0,
            actor_id="specialist:spec_robin",
        )

    assert "spec_robin" not in observer.state(str(project))["specialists"]


def test_observer_store_rejects_a_forged_completed_map_update(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Analyze samples",
        milestones=[
            {
                "milestone_id": "mil_qc",
                "title": "Complete QC",
                "status": "in_progress",
            }
        ],
        expected_map_version=0,
    )
    forged = ObserverEvent.create(
        event_type="specialist.project_map.updated",
        project_id=observer.project_id_for_path(str(project)),
        project_path=str(project),
        source="forged-test",
        subject_type="specialist_instance",
        subject_id="spec_robin",
        payload={
            "specialist_instance_id": "spec_robin",
            "actor_id": "user:forged",
            "project_map": {
                "direction": "Analyze samples",
                "milestones": [
                    {
                        "milestone_id": "mil_qc",
                        "title": "Complete QC",
                        "status": "completed",
                    }
                ],
            },
        },
    )

    with pytest.raises(ObserverMilestoneTransitionError, match="set to completed"):
        observer.store.append_project_map_event(forged, expected_map_version=1)

    project_map = observer.state(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]
    assert project_map["map_version"] == 1
    assert project_map["milestones"][0]["status"] == "in_progress"


def test_specialist_project_map_review_records_missing_and_stale_checks_without_overwrite(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Keep the approved direction",
        current_task="Inspect inputs",
        expected_map_version=0,
    )

    missing = observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        review=None,
        review_status="missing",
        expected_map_version=1,
    )
    stale = observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        review={"current_task": "Overwrite from stale context"},
        expected_map_version=0,
    )

    assert missing["result"] == "missing_review"
    assert stale["result"] == "stale_review"
    state = observer.state(str(project))
    specialist = state["specialists"]["spec_robin"]
    assert specialist["project_map"]["map_version"] == 1
    assert specialist["project_map"]["current_task"] == "Inspect inputs"
    assert specialist["project_map_review_count"] == 2
    assert specialist["last_project_map_review"]["result"] == "stale_review"


def test_specialist_review_bootstraps_an_empty_project_map_as_a_working_draft(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())

    result = observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=0,
        review={
            "result": "update_required",
            "expected_map_version": 0,
            "bootstrap_map": {
                "direction": "Characterize regional tumor microenvironment differences",
                "phase": "Data understanding and import",
                "milestones": [
                    {
                        "title": "Inventory samples and metadata",
                        "status": "completed",
                        "evidence": [],
                    },
                    {"title": "Create Seurat objects", "status": "pending"},
                    {"title": "Complete QC and integration", "status": "pending"},
                ],
                "current_task": "Inventory samples and metadata",
                "next_step": "Create Seurat objects and summarize QC metrics",
            },
            "completed_milestones": [],
            "proposed_adjustments": [],
            "reason": "The project has inputs but no Project Map yet.",
        },
        idempotency_key="bootstrap-turn-1",
    )

    assert result["result"] == "bootstrapped"
    assert result["map_version_before"] == 0
    assert result["map_version_after"] == 1
    state = observer.state(str(project))
    specialist = state["specialists"]["spec_robin"]
    project_map = specialist["project_map"]
    assert project_map["direction"] == "Characterize regional tumor microenvironment differences"
    assert project_map["phase"] == "Data understanding and import"
    assert project_map["current_task"] == "Inventory samples and metadata"
    assert len(project_map["milestones"]) == 3
    assert project_map["milestones"][0]["status"] == "pending"
    assert specialist["last_project_map_review"]["result"] == "bootstrapped"

    rebuilt = observer.rebuild(str(project))
    assert rebuilt["specialists"]["spec_robin"]["project_map"] == project_map


def test_observer_projects_execution_session_and_step_events(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    session = {
        "session_id": "exec_task",
        "task_id": "task_exec",
        "status": "idle",
        "worker_id": 4,
        "specialist_instance_id": "spi_exec",
    }
    observer.observe_execution_session_event(
        event_type="execution.session.created",
        project_path=str(project),
        session=session,
        idempotency_key="session-created:exec_task",
    )
    observer.observe_execution_step_event(
        event_type="execution.step.started",
        project_path=str(project),
        session={**session, "status": "running"},
        step={"step_id": "step_0001", "status": "running", "metadata": {}},
    )
    observer.observe_execution_step_event(
        event_type="execution.step.succeeded",
        project_path=str(project),
        session={**session, "status": "idle"},
        step={"step_id": "step_0001", "status": "success", "metadata": {}},
    )

    state = observer.state(str(project))
    execution = state["execution_sessions"]["exec_task"]
    assert execution["steps_started"] == 1
    assert execution["steps_succeeded"] == 1
    assert execution["status"] == "idle"
    assert state["tasks"]["task_exec"]["status"] == "running"


def test_resume_pack_is_deterministic_and_replayable(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_objective(
        project_path=str(project),
        objective="Maintain a durable complex project",
        constraints=["Keep an audit trail"],
        confirmed=True,
    )
    observer.propose_task(
        str(project),
        {
            "task_id": "task_resume",
            "title": "Build recovery context",
            "specialist_instance_id": "spi_recovery",
        },
    )
    observer.record_decision(
        project_path=str(project),
        decision_type="architecture",
        summary="Observer projections are the recovery source of truth",
        task_id="task_resume",
    )

    first = observer.resume_pack(str(project))
    second = observer.resume_pack(str(project))

    assert first == second
    assert first["schema"] == "syrbiogpt.observer.resume-pack.v1"
    assert first["recovery"]["state"] == "ready_to_dispatch"
    assert first["recovery"]["can_resume_without_chat_history"] is True
    assert first["recovery"]["recommended_action"]["task_id"] == "task_resume"
    assert first["project_digest"]["schema"] == "syrbiogpt.observer.project-digest.v1"
    assert first["project_digest"]["generation"]["automatic_dispatch"] is False
    assert first["tasks"][0]["status"] == "ready"
    assert first["decisions"][0]["decision_type"] == "architecture"

    observer.rebuild(str(project))
    assert observer.resume_pack(str(project)) == first


def test_resume_pack_prioritizes_actionable_tasks_before_completed_history(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_objective(
        project_path=str(project),
        objective="Recover the important task",
        confirmed=True,
    )
    for index in range(3):
        task_id = f"task_done_{index}"
        observer.propose_task(str(project), {"task_id": task_id})
        observer.transition_task(str(project), task_id, status="succeeded")
    observer.propose_task(str(project), {"task_id": "task_blocked"})
    observer.transition_task(
        str(project),
        "task_blocked",
        status="blocked",
        reason="Waiting for a dataset",
    )

    pack = observer.resume_pack(str(project), max_tasks=1)

    assert [task["task_id"] for task in pack["tasks"]] == ["task_blocked"]
    assert pack["truncation"]["tasks"] == {"included": 1, "total": 4}
    assert pack["recovery"]["recommended_action"]["action"] == "resolve_blocked_task"


def test_resume_pack_requires_observed_recovery_facts(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())

    empty = observer.resume_pack(str(project), project_id="prj_empty")
    assert empty["observer_revision"] == 0
    assert empty["recovery"]["can_resume_without_chat_history"] is False

    observer.record_decision(
        project_path=str(project),
        decision_type="scope",
        summary="Keep the recovery layer deterministic",
    )
    with_decision = observer.resume_pack(str(project))
    assert with_decision["recovery"]["can_resume_without_chat_history"] is True


def test_project_digest_is_deterministic_evidence_linked_and_read_only(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_objective(
        project_path=str(project),
        objective="Recover a durable project safely",
        confirmed=True,
    )
    observer.propose_task(
        str(project),
        {
            "task_id": "task_blocked",
            "title": "Blocked task",
            "specialist_instance_id": "spi_digest",
        },
    )
    observer.transition_task(
        str(project),
        "task_blocked",
        status="blocked",
        reason="Dataset approval is missing",
    )
    revision = observer.state(str(project))["revision"]
    event_count = len(observer.timeline(str(project)))

    first = observer.project_digest(str(project))
    second = observer.project_digest(str(project))

    assert first == second
    assert first["schema"] == "syrbiogpt.observer.project-digest.v1"
    assert first["observer_revision"] == revision
    assert first["generation"] == {
        "method": "deterministic_rules",
        "policy_version": "risk-policy.v1",
        "read_only": True,
        "automatic_dispatch": False,
    }
    blocked = next(risk for risk in first["risks"] if risk["code"] == "task_blocked")
    assert blocked["blocking"] is True
    assert blocked["evidence"][0]["subject_id"] == "task_blocked"
    assert blocked["evidence"][0]["event_sequence"] == revision
    assert blocked["recommendation"]["automatic_dispatch"] is False
    assert first["health"]["status"] == "blocked"
    assert first["health"]["recovery_readiness"] == "blocked"
    assert len(observer.timeline(str(project))) == event_count
    assert observer.state(str(project))["revision"] == revision

    observer.rebuild(str(project))
    assert observer.project_digest(str(project)) == first


def test_project_digest_detects_running_task_without_exact_session(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_objective(
        project_path=str(project),
        objective="Keep long-running work recoverable",
        confirmed=True,
    )
    observer.propose_task(
        str(project),
        {
            "task_id": "task_running",
            "specialist_instance_id": "spi_digest",
        },
    )
    observer.transition_task(str(project), "task_running", status="running")

    digest = observer.project_digest(str(project))

    risk = next(
        item
        for item in digest["risks"]
        if item["code"] == "running_task_without_observed_session"
    )
    assert risk["severity"] == "critical"
    assert risk["blocking"] is True
    assert digest["health"]["status"] == "critical"
    assert all(
        action["automatic_dispatch"] is False
        for action in digest["recommended_actions"]
    )


def test_risk_review_lifecycle_is_replayable_and_never_hides_health_signal(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_objective(
        project_path=str(project),
        objective="Keep project risk review auditable",
        confirmed=True,
    )
    observer.propose_task(
        str(project),
        {
            "task_id": "task_risk",
            "specialist_instance_id": "spi_risk",
        },
    )
    observer.transition_task(
        str(project),
        "task_risk",
        status="blocked",
        reason="External approval is missing",
    )
    initial = observer.project_digest(str(project))
    risk = next(item for item in initial["risks"] if item["code"] == "task_blocked")
    risk_id = risk["risk_id"]

    observer.review_risk(
        str(project),
        risk_id,
        action="acknowledge",
        expected_review_version=0,
        actor_id="owner",
    )
    acknowledged = observer.project_digest(str(project))
    acknowledged_risk = next(
        item for item in acknowledged["risks"] if item["risk_id"] == risk_id
    )
    assert acknowledged_risk["status"] == "acknowledged"
    assert acknowledged_risk["review"]["review_version"] == 1
    assert acknowledged["health"]["status"] == "blocked"
    assert acknowledged["health"]["blocker_count"] == initial["health"]["blocker_count"]

    with pytest.raises(ObserverRiskReviewVersionConflictError):
        observer.review_risk(
            str(project),
            risk_id,
            action="acknowledge",
            expected_review_version=0,
        )

    observer.review_risk(
        str(project),
        risk_id,
        action="snooze",
        expected_review_version=1,
        reason="Waiting for the owner meeting",
        snoozed_until="2099-01-01T00:00:00+00:00",
    )
    snoozed = observer.project_digest(str(project))
    snoozed_risk = next(item for item in snoozed["risks"] if item["risk_id"] == risk_id)
    assert snoozed_risk["status"] == "snoozed"
    assert snoozed_risk["notification_suppressed"] is True
    assert snoozed["health"]["status"] == "blocked"

    observer.review_risk(
        str(project),
        risk_id,
        action="resolve",
        expected_review_version=2,
        reason="Approval was reported as granted",
    )
    pending = observer.project_digest(str(project))
    pending_risk = next(item for item in pending["risks"] if item["risk_id"] == risk_id)
    assert pending_risk["status"] == "resolution_pending"
    assert pending_risk["review"]["health_signal_active"] is True
    assert pending["health"]["status"] == "blocked"

    observer.transition_task(
        str(project),
        "task_risk",
        status="queued",
        dispatch_id="dsp_risk",
    )
    resolved = observer.project_digest(str(project))
    assert all(item["risk_id"] != risk_id for item in resolved["risks"])
    assert resolved["governance"]["resolved_count"] == 1
    assert resolved["governance"]["resolved_risks"][0]["risk_id"] == risk_id
    assert resolved["governance"]["automatic_dispatch"] is False

    observer.rebuild(str(project))
    assert observer.project_digest(str(project)) == resolved


def test_risk_escalation_is_human_only_and_versioned(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.propose_task(
        str(project),
        {
            "task_id": "task_escalation",
            "specialist_instance_id": "spi_escalation",
        },
    )
    observer.transition_task(
        str(project),
        "task_escalation",
        status="blocked",
        reason="A human decision is required",
    )
    risk = next(
        item
        for item in observer.project_digest(str(project))["risks"]
        if item["code"] == "task_blocked"
    )
    event = observer.escalate_risk(
        str(project),
        risk["risk_id"],
        reason="Project owner must choose the external approval path",
        assigned_to="project_owner",
        priority="critical",
        escalation_id="esc_test",
    )
    assert event.event_type == "risk.escalated"
    assert event.payload["escalation"]["automatic_dispatch"] is False
    escalated = observer.project_digest(str(project))
    escalated_risk = next(
        item for item in escalated["risks"] if item["risk_id"] == risk["risk_id"]
    )
    assert escalated["governance"]["open_escalation_count"] == 1
    assert escalated_risk["escalations"][0]["escalation_id"] == "esc_test"

    observer.close_risk_escalation(
        str(project),
        "esc_test",
        expected_escalation_version=1,
        reason="Owner reviewed the escalation",
    )
    rows = observer.risk_escalations(str(project))
    assert rows[0]["status"] == "closed"
    assert rows[0]["escalation_version"] == 2
    assert observer.project_digest(str(project))["governance"]["open_escalation_count"] == 0


def test_project_snapshot_uses_one_observer_revision(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.record_decision(
        project_path=str(project),
        decision_type="scope",
        summary="Use one revision for realtime snapshots",
    )

    snapshot = observer.project_snapshot(str(project))

    assert snapshot["schema"] == "syrbiogpt.observer.project-snapshot.v1"
    assert snapshot["observer_revision"] == snapshot["project"]["revision"]
    assert snapshot["observer_revision"] == snapshot["project_digest"]["observer_revision"]
    assert snapshot["automatic_dispatch"] is False
