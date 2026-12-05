from __future__ import annotations

import time

from backend.services.biolab.worker import worker_task_runner_service as runner


def _sample_run(payload: dict) -> dict:
    return {"dispatch_id": str(payload.get("_dispatch_task_id") or "")}


def _configure_temp_db(monkeypatch, tmp_path) -> None:
    db_path = tmp_path / "task_runs.sqlite3"
    monkeypatch.setenv("BIOLAB_TASK_DB_PATH", str(db_path))
    runner._reset_for_tests(str(db_path))


def test_dispatch_task_reuses_active_idempotency_key(monkeypatch, tmp_path) -> None:
    _configure_temp_db(monkeypatch, tmp_path)
    params = {
        "task_id": "task_1",
        "_dispatch_idempotency_key": "project-a:task-1",
    }

    first = runner.dispatch_task(_sample_run, params)
    second = runner.dispatch_task(_sample_run, params)
    assert second.id == first.id
    assert second.reused is True
    assert runner.get_task_state(first.id) == runner.STATE_PENDING

    claimed = runner.claim_next_task("runner-a")
    assert claimed is not None
    assert claimed["task_id"] == first.id
    assert claimed["payload"]["_dispatch_task_id"] == first.id
    assert runner.get_task_state(first.id) == runner.STATE_STARTED

    active_duplicate = runner.dispatch_task(_sample_run, params)
    assert active_duplicate.id == first.id
    assert active_duplicate.reused is True

    completed = runner.execute_claimed_task(claimed, run_fn=_sample_run)
    assert completed is not None
    assert completed["state"] == runner.STATE_SUCCESS
    assert completed["result"] == {"dispatch_id": first.id}

    third = runner.dispatch_task(_sample_run, params)
    assert third.id != first.id
    assert third.reused is False


def test_expired_lease_requeues_same_durable_task(monkeypatch, tmp_path) -> None:
    _configure_temp_db(monkeypatch, tmp_path)
    dispatched = runner.dispatch_task(_sample_run, {"task_id": "task_2"})
    first_claim = runner.claim_next_task("runner-a", lease_seconds=5)
    assert first_claim is not None

    db = runner._connect()
    try:
        db.execute(
            "UPDATE task_runs SET lease_expires_at = ? WHERE task_id = ?",
            (time.time() - 1, dispatched.id),
        )
    finally:
        db.close()

    second_claim = runner.claim_next_task("runner-b", lease_seconds=5)
    assert second_claim is not None
    assert second_claim["task_id"] == dispatched.id
    assert second_claim["attempts"] == 2
    assert second_claim["lease_id"] != first_claim["lease_id"]


def test_cancel_is_durable_for_queued_and_running_tasks(monkeypatch, tmp_path) -> None:
    _configure_temp_db(monkeypatch, tmp_path)
    queued = runner.dispatch_task(_sample_run, {"task_id": "queued"})
    assert runner.request_cancel(queued.id) is True
    assert runner.is_cancel_requested(queued.id) is True
    assert runner.get_task_state(queued.id) == runner.STATE_REVOKED

    running = runner.dispatch_task(_sample_run, {"task_id": "running"})
    claimed = runner.claim_next_task("runner-a")
    assert claimed is not None
    assert runner.request_cancel(running.id) is True
    assert runner.get_task_state(running.id) == runner.STATE_STARTED
    completed = runner.execute_claimed_task(claimed, run_fn=_sample_run)
    assert completed is not None
    assert completed["state"] == runner.STATE_REVOKED


def test_progress_update_rejects_stale_revision(monkeypatch, tmp_path) -> None:
    _configure_temp_db(monkeypatch, tmp_path)
    dispatched = runner.dispatch_task(_sample_run, {"task_id": "task_3"})
    initial = runner.get_task_record(dispatched.id)
    assert initial is not None

    updated = runner.update_task_progress(
        dispatched.id,
        expected_revision=initial["revision"],
        current_step="inspect-inputs",
        state_json={"completed": []},
    )
    assert updated["applied"] is True

    stale = runner.update_task_progress(
        dispatched.id,
        expected_revision=initial["revision"],
        current_step="wrong-step",
    )
    assert stale["applied"] is False
    assert stale["reason"] == "revision_conflict"
    assert stale["current"]["current_step"] == "inspect-inputs"


def test_registry_survives_process_cache_reset(monkeypatch, tmp_path) -> None:
    _configure_temp_db(monkeypatch, tmp_path)
    dispatched = runner.dispatch_task(_sample_run, {"task_id": "persistent"})
    db_path = runner.get_task_db_path()

    runner._reset_for_tests(db_path)

    restored = runner.get_task_record(dispatched.id)
    assert restored is not None
    assert restored["state"] == runner.STATE_PENDING
    assert restored["domain_task_id"] == "persistent"
