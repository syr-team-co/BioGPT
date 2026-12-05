from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.services.session.domain import (
    SessionAuthorizationError,
    SessionIdempotencyConflictError,
    SessionTransitionError,
    SessionVersionConflictError,
)
from backend.services.session.project_session_store import ProjectSessionStore
from backend.services.session.session_engine import SessionEngine


def test_project_session_lifecycle_and_checkpoint_are_durable(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectSessionStore()
    engine = SessionEngine(store=store)

    opened = engine.ensure_project_session(str(project), project_id="prj_one")
    duplicate = engine.ensure_project_session(str(project), project_id="prj_one")

    assert opened == duplicate
    assert opened["status"] == "active"
    assert opened["session_version"] == 1

    checkpoint_result = engine.create_checkpoint(
        str(project),
        opened["session_id"],
        expected_version=1,
        kind="manual",
        reason="Before changing the analysis",
        snapshot={"task_id": "task-1", "position": 4},
        actor_id="user-1",
        idempotency_key="checkpoint:one",
        checkpoint_id="scp_manual_one",
    )
    suspended = engine.transition(
        str(project),
        opened["session_id"],
        target_status="suspended",
        expected_version=2,
        actor_id="user-1",
        idempotency_key="pause:one",
        reason="Pause overnight",
    )

    assert checkpoint_result["session"]["active_checkpoint_id"] == "scp_manual_one"
    assert checkpoint_result["checkpoint"]["snapshot"]["position"] == 4
    assert suspended["status"] == "suspended"
    assert suspended["session_version"] == 3

    restarted = SessionEngine(store=ProjectSessionStore())
    reloaded = restarted.get(str(project), opened["session_id"])
    checkpoints = restarted.checkpoints(str(project), opened["session_id"])

    assert reloaded == suspended
    assert checkpoints[0]["checkpoint_id"] == "scp_manual_one"
    assert checkpoints[0]["snapshot"] == {"task_id": "task-1", "position": 4}
    assert store.state(str(project))["event_count"] == 3

    # Reopening an idempotent logical Session must return its latest projection,
    # not the version-one snapshot stored by the original open transaction.
    current = engine.ensure_project_session(str(project), project_id="prj_one")
    assert current == suspended


def test_session_rejects_stale_versions_and_invalid_transitions(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    session = engine.ensure_project_session(str(project), project_id="prj_versions")

    with pytest.raises(SessionVersionConflictError):
        engine.transition(
            str(project),
            session["session_id"],
            target_status="suspended",
            expected_version=8,
            actor_id="user",
            idempotency_key="pause:stale",
        )

    closed = engine.transition(
        str(project),
        session["session_id"],
        target_status="closed",
        expected_version=1,
        actor_id="user",
        idempotency_key="close:one",
    )
    with pytest.raises(SessionTransitionError):
        engine.transition(
            str(project),
            session["session_id"],
            target_status="active",
            expected_version=closed["session_version"],
            actor_id="user",
            idempotency_key="reopen:closed",
        )


def test_session_idempotency_and_cross_thread_writes(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    parent = engine.ensure_project_session(str(project), project_id="prj_parallel")

    def create_child(index: int):
        return engine.create_session(
            str(project),
            project_id="prj_parallel",
            session_type="specialist",
            title=f"Specialist {index}",
            parent_session_id=parent["session_id"],
            context={"index": index},
            actor_id="system",
            idempotency_key=f"child:{index}",
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        created = list(pool.map(create_child, range(12)))

    duplicate = create_child(4)
    rows = engine.list(str(project))

    assert len({row["session_id"] for row in created}) == 12
    assert duplicate == created[4]
    assert len(rows) == 13
    assert engine.store.state(str(project))["event_count"] == 13


def test_session_projection_repairs_from_ledger(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectSessionStore()
    engine = SessionEngine(store=store)
    session = engine.ensure_project_session(str(project), project_id="prj_replay")
    engine.transition(
        str(project),
        session["session_id"],
        target_status="suspended",
        expected_version=1,
        actor_id="user",
        idempotency_key="pause:replay",
    )
    store.state_file(str(project)).unlink()

    repaired = SessionEngine(store=ProjectSessionStore()).get(
        str(project), session["session_id"]
    )

    assert repaired["status"] == "suspended"
    assert repaired["session_version"] == 2
    assert store.state_file(str(project)).exists()


def test_runtime_handle_is_replaceable_and_generation_protected(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    opened = engine.ensure_project_session(str(project), project_id="prj_runtime")

    attached = engine.attach_runtime(
        str(project),
        opened["session_id"],
        expected_version=1,
        runtime_handle={
            "runtime_kind": "specialist_execution",
            "execution_session_id": "exec-one",
            "state": "running",
        },
        actor_id="runtime-engine",
        idempotency_key="runtime:attach:one",
    )

    assert attached["runtime_generation"] == 1
    assert attached["runtime_handle"]["execution_session_id"] == "exec-one"

    with pytest.raises(SessionAuthorizationError, match="Runtime generation conflict"):
        engine.detach_runtime(
            str(project),
            opened["session_id"],
            expected_version=2,
            expected_runtime_generation=0,
            actor_id="runtime-engine",
            idempotency_key="runtime:detach:stale",
        )

    detached = engine.detach_runtime(
        str(project),
        opened["session_id"],
        expected_version=2,
        expected_runtime_generation=1,
        actor_id="runtime-engine",
        idempotency_key="runtime:detach:one",
        reason="Runtime container stopped",
    )

    assert detached["status"] == "suspended"
    assert detached["runtime_handle"] is None
    assert detached["runtime_generation"] == 1


def test_idempotency_key_cannot_cross_session_scope(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    opened = engine.ensure_project_session(str(project), project_id="prj_scope")

    with pytest.raises(SessionIdempotencyConflictError):
        engine.create_session(
            str(project),
            project_id="prj_scope",
            session_type="chat",
            actor_id="user",
            idempotency_key=f"open:{opened['session_id']}",
        )


def test_failed_project_session_can_prepare_a_new_recovery(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    opened = engine.ensure_project_session(str(project), project_id="prj_retry")
    failed = engine.transition(
        str(project),
        opened["session_id"],
        target_status="failed",
        expected_version=1,
        actor_id="system",
        idempotency_key="session:failed",
    )

    prepared = engine.prepare_recovery(
        str(project),
        project_id="prj_retry",
        recovery_id="rec_retry",
        authorization_id="raz_retry",
        pack_id="rpk_retry",
        checkpoint_pointer={"observer_revision": 4, "task_id": "task_retry"},
        continuation_context={"selected_task": {"task_id": "task_retry"}},
        can_confirm=True,
    )

    assert failed["status"] == "failed"
    assert prepared["session"]["status"] == "awaiting_confirmation"
    assert prepared["session"]["session_version"] == 3
