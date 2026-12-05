from __future__ import annotations

import pytest

from backend.services.observer.observer_engine import ObserverEngine
from backend.services.observer.observer_store import ProjectObserverStore
from backend.services.session.project_recovery_service import (
    ProjectRecoveryConflictError,
    ProjectSessionRecoveryService,
)


def test_session_recovery_consumes_resume_pack_and_points_to_checkpoint(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.set_project_objective(
        project_path=str(project),
        objective="Continue after an application restart",
        confirmed=True,
    )
    observer.propose_task(
        str(project),
        {"task_id": "task_active", "title": "Run the durable analysis"},
    )
    observer.transition_task(
        str(project),
        "task_active",
        status="running",
        execution_session_id="exec_active",
    )
    observer.observe_execution_session_event(
        event_type="execution.session.created",
        project_path=str(project),
        session={
            "session_id": "exec_active",
            "task_id": "task_active",
            "status": "running",
            "specialist_instance_id": "spi_active",
        },
    )

    calls = []

    def load_session(project_path: str, session_id: str):
        calls.append((project_path, session_id))
        return {
            "session_id": session_id,
            "task_id": "task_active",
            "status": "recoverable",
            "steps": [{"step_id": "step_0001", "stdout": "large raw output"}],
            "last_checkpoint": {
                "checkpoint_id": "ckpt_0004",
                "relative_path": ".biolab/checkpoints/qc.pkl",
            },
        }

    service = ProjectSessionRecoveryService(
        observer=observer,
        execution_session_loader=load_session,
    )
    recovery = service.build(str(project))

    assert recovery["schema"] == "syrbiogpt.session.project-recovery.v1"
    assert recovery["requires_full_chat_history"] is False
    assert recovery["selected_task"]["task_id"] == "task_active"
    assert recovery["execution_session"]["status"] == "recoverable"
    assert "steps" not in recovery["execution_session"]
    assert recovery["checkpoint"]["execution_checkpoint_id"] == "ckpt_0004"
    assert recovery["checkpoint"]["observer_revision"] == recovery["observer_revision"]
    assert recovery["project_digest"]["schema"] == "syrbiogpt.observer.project-digest.v1"
    assert recovery["project_digest"]["generation"]["automatic_dispatch"] is False
    assert recovery["continuation_context"]["project_digest"] == recovery["project_digest"]
    assert recovery["session"]["status"] == "suspended"
    assert recovery["authorization"]["can_confirm"] is False
    assert recovery["session_checkpoint"]["kind"] == "project_recovery"
    assert recovery["session"]["active_checkpoint_id"] == recovery["session_checkpoint"][
        "checkpoint_id"
    ]
    assert calls == [(str(project), "exec_active")]


def test_session_recovery_rejects_unsafe_preferred_session_id(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    service = ProjectSessionRecoveryService(
        observer=observer,
        execution_session_loader=lambda _project, _session: None,
    )

    with pytest.raises(ValueError, match="preferred_execution_session_id is invalid"):
        service.build(
            str(project),
            preferred_execution_session_id="../outside",
        )


def _confirmation_from_recovery(recovery: dict, *, key: str = "resume:test") -> dict:
    authorization = recovery["authorization"]
    expected = authorization["expected"]
    return {
        "recovery_id": recovery["recovery_id"],
        "authorization_id": authorization["authorization_id"],
        "prepared_from_pack_id": recovery["prepared_from_pack_id"],
        "observer_revision": recovery["observer_revision"],
        "task_id": expected["task_id"],
        "expected_task_version": expected["task_version"],
        "intended_action": authorization["intended_action"],
        "binding_id": expected.get("binding_id"),
        "binding_version": expected.get("binding_version"),
        "specialist_instance_id": expected.get("specialist_instance_id"),
        "execution_session_id": expected.get("execution_session_id"),
        "execution_checkpoint_id": expected.get("execution_checkpoint_id"),
        "session_id": expected.get("session_id"),
        "expected_session_version": expected.get("session_version"),
        "idempotency_key": key,
        "actor_id": "user-7",
        "reason": "Resume after restart",
    }


def test_recovery_confirmation_dispatches_once_and_freezes_binding_snapshot(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.propose_task(
        str(project),
        {
            "task_id": "task_resume",
            "title": "Resume analysis",
            "instruction": "Continue the durable analysis from its saved state.",
            "worker_type": "Python Analyst",
            "worker_name": "Robin",
            "worker_id": 7,
            "specialist_instance_id": "spi_resume",
            "specialist_profile_id": "sp_resume",
            "selected_roster_entry_id": "slot-resume",
        },
    )
    observer.confirm_task(
        str(project),
        "task_resume",
        expected_task_version=1,
    )
    captured: list[tuple[dict, str]] = []

    def dispatch(command: dict, actor_id: str):
        captured.append((command, actor_id))
        return {
            "dispatch_id": "dispatch-resume-1",
            "reused_dispatch": False,
            "gateway_envelope": {"message_id": "msg_resume"},
            "binding_snapshot": {
                "decision_id": "bind-decision-1",
                "session_id": "gateway-session-1",
                "specialist_instance_id": command["specialist_instance_id"],
                "binding_version": 1,
            },
        }

    service = ProjectSessionRecoveryService(
        observer=observer,
        execution_session_loader=lambda _project, _session: None,
        dispatch_command=dispatch,
    )
    recovery = service.build(str(project))

    assert recovery["authorization"]["can_confirm"] is True
    confirmation = _confirmation_from_recovery(recovery)
    first = service.confirm_and_dispatch(str(project), confirmation)
    duplicate = service.confirm_and_dispatch(str(project), confirmation)

    assert first["dispatch_id"] == "dispatch-resume-1"
    assert first["reused_authorization"] is False
    assert first["session"]["status"] == "active"
    assert first["session"]["runtime_handle"]["dispatch_id"] == "dispatch-resume-1"
    assert duplicate["dispatch_id"] == "dispatch-resume-1"
    assert duplicate["reused_authorization"] is True
    assert len(captured) == 1
    command, actor_id = captured[0]
    assert actor_id == "user-7"
    assert command["_recovery_authorization"]["binding_snapshot"][
        "specialist_instance_id"
    ] == "spi_resume"
    assert command["_dispatch_idempotency_key"].startswith("project-resume:")
    assert [
        row["event_type"]
        for row in observer.timeline(str(project))
        if row["event_type"].startswith("project.resume.")
    ] == [
        "project.resume.requested",
        "project.resume.confirmed",
        "project.resume.dispatched",
    ]


def test_recovery_confirmation_rejects_stale_observer_revision(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = ObserverEngine(store=ProjectObserverStore())
    observer.propose_task(
        str(project),
        {
            "task_id": "task_resume",
            "instruction": "Resume safely.",
            "worker_type": "Python Analyst",
            "specialist_instance_id": "spi_resume",
        },
    )
    observer.confirm_task(str(project), "task_resume", expected_task_version=1)
    dispatched = []
    service = ProjectSessionRecoveryService(
        observer=observer,
        execution_session_loader=lambda _project, _session: None,
        dispatch_command=lambda command, actor: dispatched.append((command, actor)),
    )
    recovery = service.build(str(project))
    confirmation = _confirmation_from_recovery(recovery, key="resume:stale")
    observer.record_decision(
        project_path=str(project),
        decision_id="decision_after_prepare",
        decision_type="recovery_test",
        summary="Project state changed after the card was prepared.",
    )

    with pytest.raises(ProjectRecoveryConflictError) as captured:
        service.confirm_and_dispatch(str(project), confirmation)

    assert any(
        item["field"] == "observer_revision"
        for item in captured.value.conflicts
    )
    assert dispatched == []
    assert any(
        row["event_type"] == "project.resume.stale"
        for row in observer.timeline(str(project))
    )


def test_recovery_live_binding_check_detects_rebind_even_without_observer_event(tmp_path):
    project = tmp_path / "project"
    project.mkdir()

    class Gateway:
        @staticmethod
        def current_binding(**_kwargs):
            return {
                "binding_id": "binding-1",
                "binding_version": 4,
                "specialist_instance_id": "spi-new",
                "status": "active",
            }

    service = ProjectSessionRecoveryService(gateway=Gateway())

    conflicts = service._live_binding_conflicts(
        str(project),
        {
            "source": "biolab.worker.execute_task",
            "channel_id": "biolab.task",
            "conversation_id": "task:task-one",
            "binding_id": "binding-1",
            "binding_version": 3,
            "specialist_instance_id": "spi-old",
        },
    )

    assert {item["field"] for item in conflicts} == {
        "binding_version",
        "specialist_instance_id",
    }
