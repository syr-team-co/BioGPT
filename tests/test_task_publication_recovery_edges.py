"""Plan-only artifacts, publication retries and finalization share one truth."""

from contextlib import contextmanager
from pathlib import Path

import pytest
from test_mapcore_planning_adapters import live as live_fixture
from test_mapcore_store import store as store_fixture
from test_mapcore_task_commands import HUMAN
from test_task_unit_publication import change, new_unit, reviewed

from backend.services.files import task_unit_publication as publication
from backend.services.files.mapcore_filesystem import ProjectFilesystem
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.file_leases import assert_files_idle
from backend.services.mapcore.store import HiResTransaction, MapCoreConflict, fingerprint
from backend.services.runtime.mapcore_runner import _publish_task_unit, candidates, file_candidates

live = live_fixture
store = store_fixture


def setup(live, *, revised=False):
    root, tasks = live
    plan = new_unit(tasks)
    if revised:
        change(tasks, plan, {})
    files, _, run, _, ids = reviewed(live, plan, extra={"tables/result.csv": "value\n1\n"})
    aid, rid = run["action_id"], run["execution_run_id"]
    contract = tasks.store.get_entity("p1", "execution_contract", aid + ":" + rid)["payload"]
    key = "mpublish_" + fingerprint(["p1", aid, rid])[:40]
    return root, tasks, files, aid, rid, ids, contract, key


def test_unexecuted_plan_update_keeps_old_promise_and_publishes_new_run(live):
    root, tasks, files, aid, rid, ids, contract, _ = setup(live, revised=True)
    promises = [
        row
        for row in tasks.store.list_entities("p1", entity_type="artifact")["items"]
        if row["payload"].get("availability") == "superseded"
    ]
    assert promises and all(not p["payload"].get("producer_execution_run_id") for p in promises)
    bound = resolve(root)
    assert _publish_task_unit(bound, aid, rid, contract)["status"] == "completed"
    head = tasks.store.project("p1")["head_seq"]
    assert _publish_task_unit(bound, aid, rid, contract)["status"] == "completed"
    assert tasks.store.project("p1")["head_seq"] == head
    assert all(tasks.store.get_entity("p1", "artifact", p["entity_id"]) == p for p in promises)
    assert (
        Path(root) / contract["result_output_dir"] / "report.md"
    ).read_text() == "verified result"
    for key in ids:
        data = tasks.store.get_entity("p1", "artifact", key)["payload"]
        assert not data["staged"] and data["producer_execution_run_id"] == rid
    assert candidates(tasks.store) == []


@pytest.mark.parametrize("availability", ["superseded", "unavailable"])
@pytest.mark.parametrize("evidence", ["run", "hash", "size", "stamp", "foreign"])
def test_real_or_foreign_records_never_hide_behind_plan_state(live, evidence, availability):
    root, tasks, files, aid, rid, _, contract, _ = setup(live)
    data = {
        "path": contract["result_output_dir"] + "/report.md",
        "availability": availability,
        "producer_action_id": aid,
        "producer_plan_version": 1,
        "producer_execution_run_id": "",
    }
    if evidence == "run":
        data["producer_execution_run_id"] = "old-run"
    elif evidence == "hash":
        data["sha256"] = "0" * 64
    elif evidence == "size":
        data["bytes"] = 0
    elif evidence == "stamp":
        data["verified_stamp"] = {}
    else:
        data["producer_action_id"] = "other-task"
    tasks.store.put_entity(
        "p1",
        "artifact",
        "old-real-result",
        data,
        expected_revision=0,
        actor=HUMAN,
        event_type="artifact.registered",
        idempotency_key="real-result",
    )
    result = _publish_task_unit(resolve(root), aid, rid, contract)
    assert result["status"] == "needs_attention"
    assert tasks.current(aid)[1]["publication_status"] == "blocked"
    reason = "another task's files" if evidence == "foreign" else "Unexpected registered result"
    assert reason in tasks.current(aid)[1]["summary"]
    assert not (Path(root) / data["path"]).exists()
    assert (Path(root) / contract["output_dir"] / "report.md").exists()
    assert candidates(tasks.store) == []


@pytest.mark.parametrize("availability", ["planned", "superseded", "withdrawn", "unavailable"])
def test_plan_only_destination_record_does_not_block_verified_publication(live, availability):
    root, tasks, files, aid, rid, ids, contract, _ = setup(live)
    tasks.store.put_entity(
        "p1",
        "artifact",
        "old-plan-only-output",
        {
            "path": contract["result_output_dir"] + "/report.md",
            "availability": availability,
            "producer_action_id": aid,
            "producer_plan_version": 1,
            "producer_execution_run_id": "",
            "file_operation_id": "old-reconciliation",
            "verification_issue": "File changed or is missing; result needs revalidation",
        },
        expected_revision=0,
        actor=HUMAN,
        event_type="artifact.registered",
        idempotency_key="plan-only-output",
    )
    original = tasks.store.get_entity("p1", "artifact", "old-plan-only-output")
    bound = resolve(root)
    assert _publish_task_unit(bound, aid, rid, contract)["status"] == "completed"
    assert tasks.store.get_entity("p1", "artifact", "old-plan-only-output") == original
    assert (Path(root) / contract["result_output_dir"] / "report.md").read_text() == "verified result"
    assert all(not tasks.store.get_entity("p1", "artifact", key)["payload"]["staged"] for key in ids)
    head = tasks.store.project("p1")["head_seq"]
    assert _publish_task_unit(bound, aid, rid, contract)["status"] == "completed"
    assert tasks.store.project("p1")["head_seq"] == head


def test_lock_contention_does_not_overwrite_run_or_schedule_second_publisher(live, monkeypatch):
    root, tasks, files, aid, rid, _, contract, key = setup(live)
    before = tasks.current(aid)[1]
    lock = ProjectFilesystem.runner_lock

    @contextmanager
    def busy(self, operation):
        if operation == key:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        with lock(self, operation):
            yield

    monkeypatch.setattr(ProjectFilesystem, "runner_lock", busy)
    assert _publish_task_unit(resolve(root), aid, rid, contract)["status"] == "reviewing"
    assert tasks.current(aid)[1] == before
    journal = tasks.store.get_entity("p1", "file_operation", key)["payload"]
    assert journal["status"] == "ready" and not journal.get("error")
    assert file_candidates(tasks.store) == []
    assert [row["run_id"] for row in candidates(tasks.store)] == [rid]
    monkeypatch.setattr(ProjectFilesystem, "runner_lock", lock)
    assert _publish_task_unit(resolve(root), aid, rid, contract)["status"] == "completed"


def test_sql_failure_after_rename_recovers_same_run_and_same_bytes(live, monkeypatch):
    root, tasks, files, aid, rid, ids, contract, key = setup(live, revised=True)
    before = [tasks.store.get_entity("p1", "artifact", value) for value in ids]
    original = HiResTransaction.put

    def unavailable(self, kind, entity_id, payload, **kwargs):
        if kind == "execution_run" and payload.get("publication_completed"):
            raise OSError("simulated SQL outage after artifact writes")
        return original(self, kind, entity_id, payload, **kwargs)

    monkeypatch.setattr(HiResTransaction, "put", unavailable)
    assert _publish_task_unit(resolve(root), aid, rid, contract)["status"] == "reviewing"
    assert [tasks.store.get_entity("p1", "artifact", value) for value in ids] == before
    journal = tasks.store.get_entity("p1", "file_operation", key)["payload"]
    assert journal["retry_count"] == 1 and journal["auto_retry"]
    assert candidates(tasks.store) == []  # durable backoff, not a busy loop
    assert file_candidates(tasks.store) == []
    for entry in journal["entries"]:
        assert not (Path(root) / entry["source"]).exists()
        assert (Path(root) / entry["destination"]).exists()
    monkeypatch.setattr(HiResTransaction, "put", original)
    monkeypatch.setattr(
        ProjectFilesystem,
        "move_no_replace",
        lambda *a, **kw: pytest.fail("Already moved; never move twice"),
    )
    assert _publish_task_unit(resolve(root), aid, rid, contract)["status"] == "completed"
    assert tasks.current(aid)[1]["execution_run_id"] == rid
    assert tasks.current(aid)[1]["publication_error"] == ""


def test_repeated_errors_a_b_a_are_bounded_and_explicit_recovery_is_safe(live, monkeypatch):
    root, tasks, files, aid, rid, _, contract, key = setup(live)
    original = publication._commit
    bound = resolve(root)
    for i, message in enumerate(["outage A", "outage B", "outage A"]):

        def fail(*args, **kwargs):
            raise OSError(message)

        monkeypatch.setattr(publication, "_commit", fail)
        result = _publish_task_unit(bound, aid, rid, contract)
        assert result["status"] == ("reviewing" if i < 2 else "needs_attention")
        assert tasks.current(aid)[1]["publication_error"] == message
        assert candidates(tasks.store) == []
    journal = tasks.store.get_entity("p1", "file_operation", key)["payload"]
    assert journal["retry_count"] == 3 and journal["auto_retry"] is False
    # Never release path protection merely because automatic retry stopped.
    with (
        tasks.store.read_snapshot() as conn,
        pytest.raises(MapCoreConflict, match="holds these paths"),
    ):
        assert_files_idle(conn, "p1", [contract["result_output_dir"]])
    monkeypatch.setattr(publication, "_commit", original)
    assert files.execute(key)["status"] == "completed"  # explicit existing journal recovery
    assert tasks.current(aid)[1]["status"] == "reviewing"
    assert [row["run_id"] for row in candidates(tasks.store)] == [rid]
    assert _publish_task_unit(bound, aid, rid, contract)["status"] == "completed"


def test_tampered_destination_after_partial_publish_is_not_overwritten(live, monkeypatch):
    root, tasks, files, aid, rid, _, contract, key = setup(live)
    original = publication._commit

    def fail(*args, **kwargs):
        raise OSError("interrupted after rename")

    monkeypatch.setattr(publication, "_commit", fail)
    _publish_task_unit(resolve(root), aid, rid, contract)
    destination = Path(root) / contract["result_output_dir"] / "report.md"
    destination.write_text("Human edited this result")
    monkeypatch.setattr(publication, "_commit", original)
    assert _publish_task_unit(resolve(root), aid, rid, contract)["status"] == "needs_attention"
    assert destination.read_text() == "Human edited this result"
    assert not tasks.store.get_entity("p1", "file_operation", key)["payload"]["auto_retry"]
    assert candidates(tasks.store) == []
