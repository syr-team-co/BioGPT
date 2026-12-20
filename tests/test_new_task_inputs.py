import json
import os
from pathlib import Path

import pytest
from sqlalchemy import select
from test_mapcore_planning_adapters import live as live_fixture
from test_mapcore_planning_adapters import store as store_fixture
from test_mapcore_task_commands import HUMAN, SPECIALIST, create, plan

from backend.services.mapcore import schema as db

live = live_fixture
store = store_fixture


def test_new_inputs_exist_but_own_expected_outputs_need_not(live):
    root, tasks = live
    inputs = [
        "raw/input.csv",
        "./raw",
        "/workspace/project_data/raw/input.csv",
        str(Path(root) / "raw/input.csv"),
        ".",
        "/workspace/project_data",
    ]
    output = "tables/not-created-yet.csv"
    result = create(tasks, inputs=inputs, expected_outputs=[output])
    assert result["task_no"] == "T001"
    assert not (Path(root) / result["output_dir"]).exists()
    assert tasks.current(result["action_id"])[0]["plan"]["inputs"] == inputs


def test_current_task_unit_schema_uses_same_input_gate(live):
    root, tasks = live
    proposal = {
        "title": "A new analysis",
        "specialist_plan": ["Read the input"],
        "inputs": ["raw/missing.csv"],
        "expected_outputs": ["tables/future.csv"],
    }

    def submit():
        return tasks.create(
            plan=proposal, actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="unit"
        )

    with pytest.raises(ValueError, match="raw/missing.csv"):
        submit()
    proposal["inputs"] = ["raw/input.csv"]
    receipt = submit()
    assert receipt["task_no"] == "T001"
    assert tasks.current(receipt["action_id"])[1]["result_layout"] == "task_unit"
    assert not (Path(root) / receipt["output_dir"]).exists()


def test_recorded_actual_artifact_does_not_replace_filesystem_existence(live):
    _, tasks = live
    parent = create(tasks, "parent")
    row = tasks.store.list_entities("p1", entity_type="artifact")["items"][0]
    tasks.store.put_entity(
        "p1",
        "artifact",
        row["entity_id"],
        {**row["payload"], "availability": "available"},
        expected_revision=row["revision"],
        actor=HUMAN,
        event_type="artifact.registered",
        idempotency_key="actual-metadata",
        owner_id=row["owner_id"],
    )
    with pytest.raises(ValueError, match="not a registered upstream expected output"):
        create(tasks, "child", inputs=[parent["output_dir"] + "/report.md"])


@pytest.mark.parametrize("inputs", [[], ["raw/input.csv"]])
def test_new_plan_does_not_scan_read_or_hash_file_contents(live, monkeypatch, inputs):
    from backend.services.files.mapcore_filesystem import ProjectFilesystem

    _, tasks = live

    def forbidden(*args, **kwargs):
        pytest.fail("Plan validation must not inspect file contents or directory trees")

    monkeypatch.setattr(ProjectFilesystem, "manifest", forbidden)
    monkeypatch.setattr(Path, "iterdir", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    assert create(tasks, inputs=inputs)["ok"]


def test_bad_inputs_are_atomic_and_same_turn_can_correct_and_retry(live):
    root, tasks = live
    head = tasks.store.project("p1")["head_seq"]
    missing = ["outputs/T025_guessed_title", "outputs/T026_wrong_folder/result.csv"]
    with pytest.raises(ValueError) as error:
        create(tasks, inputs=missing)
    assert all(value in str(error.value) for value in missing)
    assert "not saved" in str(error.value) and "query_project_map" in str(error.value)
    assert "project_files" in str(error.value) and "resubmit" in str(error.value)
    assert tasks.store.project("p1")["head_seq"] == head
    for table in (db.task_counters, db.command_receipts, db.entities):
        with tasks.store.engine.connect() as c:
            assert not c.execute(select(table).where(table.c.project_id == "p1")).first()
    assert not (Path(root) / "outputs").exists()
    saved = create(tasks, inputs=["raw/input.csv"])
    assert saved["task_no"] == "T001"
    # A retry of an already-saved plan returns its receipt even if an input was
    # later moved; it must not mutate history or create a duplicate task.
    (Path(root) / "raw/input.csv").unlink()
    assert create(tasks, inputs=["raw/input.csv"]) == saved


def test_exact_registered_future_outputs_and_folder_allow_planning(live):
    root, tasks = live
    parent = create(tasks, "parent", expected_outputs=["report.md", "tables/"])
    directory = parent["output_dir"]
    assert not (Path(root) / directory).exists()
    for index, path in enumerate([directory, directory + "/report.md", directory + "/tables"]):
        result = create(tasks, f"child-{index}", inputs=[path])
        assert tasks.current(result["action_id"])[1]["dependencies"] == [parent["action_id"]]
    # A task-folder prefix is NOT sufficient evidence that a specific file or
    # arbitrary child folder is promised by the upstream plan.
    with pytest.raises(ValueError, match="not a registered upstream expected output"):
        create(tasks, "typo", inputs=[directory + "/tables/guessed.csv"])
    with pytest.raises(ValueError, match="not a registered upstream expected output"):
        create(tasks, "typo", inputs=[directory + "/reports"])


@pytest.mark.parametrize("kind", ["cancelled", "completed", "outdated", "deleted"])
def test_inactive_or_outdated_promises_do_not_allow_missing_inputs(live, kind):
    _, tasks = live
    parent = create(tasks, "parent")
    row = tasks.store.get_entity("p1", "task", parent["action_id"])
    payload = dict(row["payload"])
    if kind == "outdated":
        payload["plan_version"] += 1
    else:
        payload["status"] = kind
    tasks.store.put_entity(
        "p1",
        "task",
        parent["action_id"],
        payload,
        expected_revision=row["revision"],
        actor=HUMAN,
        event_type="task.status_changed",
        idempotency_key="fixture-update",
        owner_id=row["owner_id"],
        deleted=kind == "deleted",
    )
    with pytest.raises(ValueError, match="Invalid input paths"):
        create(tasks, "child", inputs=[parent["output_dir"] + "/report.md"])


def test_new_input_cannot_be_its_own_future_output(live):
    _, tasks = live
    with pytest.raises(ValueError, match="not saved"):
        create(
            tasks, inputs=["outputs/T001_Inspect_inputs/report.md"], expected_outputs=["report.md"]
        )


def test_legacy_artifact_input_must_exist_or_be_current_promise(live):
    _, tasks = live
    create(tasks, "parent")
    artifact = tasks.store.list_entities("p1", entity_type="artifact")["items"][0]
    assert create(tasks, "child", inputs=["artifact://" + artifact["entity_id"]])["ok"]
    with pytest.raises(ValueError, match="Registered input is missing"):
        create(tasks, "missing-id", inputs=["artifact://missing"])


@pytest.mark.parametrize("kind", ["outside", "symlink", "fifo"])
def test_new_input_boundary_does_not_follow_outside_or_special_paths(live, kind):
    root, tasks = live
    if kind == "outside":
        target = Path(root).parent / "outside.csv"
        target.write_text("outside")
        path = str(target)
    elif kind == "symlink":
        (Path(root) / "raw/link.csv").symlink_to(Path(root) / "raw/input.csv")
        path = "raw/link.csv"
    else:
        os.mkfifo(Path(root) / "raw/pipe")
        path = "raw/pipe"
    with pytest.raises(ValueError, match="not saved"):
        create(tasks, inputs=[path])


def test_existing_plan_edits_are_not_subject_to_new_input_gate(live):
    _, tasks = live
    unit = create(tasks)
    for index, operation in enumerate(["modify", "regenerate"]):
        action = tasks.current(unit["action_id"])[1]
        result = tasks.save_plan(
            unit["action_id"],
            actor=SPECIALIST,
            expected_version=action["version"],
            request_id=f"edit-{index}",
            operation=operation,
            proposal={
                "plan": {
                    "title": "Existing plan",
                    "specialist_plan": ["Recheck later"],
                    "inputs": ["outputs/not-existing-yet/file.csv"],
                }
            },
        )
        assert result["ok"]


@pytest.mark.parametrize("provider", ["", "openai_codex_oauth"])
def test_chat_loop_returns_bad_inputs_and_repairs_in_same_turn(live, monkeypatch, provider):
    from test_plan_submission import context

    from backend.routes import worker_routes as routes

    root, tasks = live
    monkeypatch.setattr(routes, "_bind_execution_action_planned_skills", lambda *a, **kw: {})
    calls = []

    def submit(path):
        # Chat advertises the compact plan. Extra legacy storage fields would
        # reject both calls at schema validation before checking either input.
        return "submit_plan", {
            "plan": {
                "title": "Inspect inputs",
                "specialist_plan": ["Read inputs", "Write and verify the report"],
                "inputs": [path],
                "expected_outputs": ["report.md"],
            }
        }

    def stream(**kwargs):
        request = kwargs["kwargs"]
        calls.append(request)
        step = len(calls)
        if step == 1:
            name, args = submit("outputs/guessed/input.csv")
        elif step == 2:
            receipt = request["messages"][-1]["content"]
            assert "outputs/guessed/input.csv" in receipt and "not saved" in receipt
            assert tasks.store.list_entities("p1", entity_type="task")["items"] == []
            name, args = "project_files", {"operation": "list", "path": "raw"}
        else:
            assert step == 3 and "input.csv" in request["messages"][-1]["content"]
            name, args = submit("raw/input.csv")
        if provider:
            return json.dumps({"tool": name, "args": args}), []
        return "", [
            {
                "id": f"call-{step}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ]

    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    receipts = []
    reply = routes._run_worker_chat_completion(
        client=object(),
        model_name="test",
        messages=[{"role": "user", "content": "Prepare a new task plan"}],
        current_folder=root,
        worker_id=239,
        worker_type="test",
        worker_name="Test",
        specialist_instance_id="spi_test",
        roster_entry_id="rw_test",
        gateway_context=context(),
        chat_run_id="chr_test",
        provider_type=provider,
        plan_submissions=receipts,
    )
    assert len(calls) == 3 and len(receipts) == 2
    assert receipts[0]["status"] == "rejected" and receipts[1]["task_no"] == "T001"
    assert "Task plan saved" in reply
    assert tasks.store.list_entities("p1", entity_type="execution_run")["items"] == []
