"""Plan update -> file observation -> next Run must keep real inputs usable."""

from pathlib import Path

import pytest
from test_mapcore_planning_adapters import live
from test_mapcore_store import store
from test_mapcore_task_commands import HUMAN, SPECIALIST
from test_task_unit_publication import reviewed, complete

from backend.services.files.mapcore_content import observe, save_stream
from backend.services.files.task_unit_publication import publish
from backend.services.mapcore.execution_commands import ExecutionStartError


def updated_unit(live):
    root, tasks = live
    task = tasks.create(
        plan={"title": "Analysis", "specialist_plan": ["Analyse"],
              "inputs": [], "expected_outputs": ["tables", "report.md"]},
        actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="create",
    )
    files, runtime, run, _, ids = reviewed(live, task, extra={"tables/result.csv": "value\n1\n"})
    publish(files, run["action_id"], run["execution_run_id"])
    complete(runtime, run, ids)
    action = tasks.current(task["action_id"])[1]
    folder = action["task_root_dir"] + "/tables"
    tasks.save_plan(task["action_id"], actor=HUMAN, expected_version=action["version"],
                    request_id="v2", proposal={"plan": {
                        "title": "New figure", "specialist_plan": ["Reuse tables and plot"],
                        "inputs": [folder], "expected_outputs": ["plots"],
                    }})
    rows = tasks.store.list_entities("p1", entity_type="artifact")["items"]
    promise = next(r for r in rows if r["payload"]["path"] == folder)
    real = next(r for r in rows if r["payload"]["path"] == folder + "/result.csv")
    assert promise["payload"]["availability"] == "superseded"
    return Path(root), tasks, files, runtime, task, folder, promise, real


@pytest.mark.parametrize("baseline", [False, True])
@pytest.mark.parametrize("old_misclassification", [False, True])
def test_updated_directory_survives_observation_and_can_start(live, baseline, old_misclassification):
    root, tasks, files, runtime, task, folder, promise, real = updated_unit(live)
    if old_misclassification:
        tasks.store.put_entity(
            "p1", "artifact", promise["entity_id"],
            {**promise["payload"], "availability": "unavailable",
             "verification_issue": "File changed or is missing; result needs revalidation"},
            expected_revision=promise["revision"], actor=HUMAN,
            event_type="artifact.unavailable", idempotency_key="old-observer",
        )
        promise = tasks.store.get_entity("p1", "artifact", promise["entity_id"])
    before = (root / folder / "result.csv").read_bytes()
    observe(files, None if baseline else [folder], baseline=baseline)
    assert tasks.store.get_entity("p1", "artifact", promise["entity_id"]) == promise
    assert tasks.store.get_entity("p1", "artifact", real["entity_id"]) == real
    assert (root / folder / "result.csv").read_bytes() == before
    assert not observe(files, [folder])["changes"]
    preview = runtime.preview(task["action_id"])
    assert [r["artifact_id"] for r in preview["snapshot"]["input_refs"]] == [real["entity_id"]]
    receipt = runtime.confirm(
        task["action_id"], actor=HUMAN, expected_version=preview["snapshot"]["action_version"],
        approval_hash=preview["approval_hash"], request_id="v2-confirm",
    )
    assert receipt["execution_started"] is False  # No actual Task Agent in this test.
    assert (root / folder / "result.csv").read_bytes() == before


@pytest.mark.parametrize("change", ["modify", "delete", "managed_save"])
def test_real_child_changes_still_block_start(live, change):
    from io import BytesIO

    root, tasks, files, runtime, task, folder, promise, real = updated_unit(live)
    observe(files, [folder])
    path = root / folder / "result.csv"
    if change == "delete":
        path.unlink()
    elif change == "managed_save":
        save_stream(files, folder + "/result.csv", BytesIO(b"edited"), actor=HUMAN)
    else:
        path.write_text("edited")
    observe(files, [folder])
    assert tasks.store.get_entity("p1", "artifact", promise["entity_id"]) == promise
    assert tasks.store.get_entity("p1", "artifact", real["entity_id"])["payload"]["availability"] == "unavailable"
    with pytest.raises(ExecutionStartError):
        runtime.preview(task["action_id"])


@pytest.mark.parametrize("availability", ["planned", "superseded", "withdrawn", "unavailable"])
def test_missing_promise_stays_planning_metadata_and_cannot_start(live, availability):
    root, tasks, files, runtime, task, folder, promise, real = updated_unit(live)
    path = folder + "/never-created"
    payload = {"path": path, "producer_action_id": task["action_id"],
               "producer_plan_version": 1, "producer_execution_run_id": "",
               "availability": availability}
    tasks.store.put_entity("p1", "artifact", "missing-promise", payload, expected_revision=0,
                           actor=HUMAN, event_type="artifact.registered", idempotency_key="missing")
    before = tasks.store.get_entity("p1", "artifact", "missing-promise")
    observe(files, [path])
    assert tasks.store.get_entity("p1", "artifact", "missing-promise") == before
    assert not (root / path).exists()
    current = tasks.current(task["action_id"])[1]
    tasks.save_plan(task["action_id"], actor=HUMAN, expected_version=current["version"],
                    request_id="missing-input", proposal={"plan": {
                        "title": "Missing input", "specialist_plan": ["Use input"], "inputs": [path],
                    }})
    with pytest.raises(ExecutionStartError):
        runtime.preview(task["action_id"])
