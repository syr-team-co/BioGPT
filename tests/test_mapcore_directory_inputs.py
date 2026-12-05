"""Directory promises must not hide published files during task updates."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_mapcore_routes import client
from test_mapcore_store import store as store_fixture
from test_mapcore_task_commands import commands as commands_fixture
from test_mapcore_task_commands import create, status

from backend.services.mapcore.events import Actor
from backend.services.mapcore.execution_commands import ExecutionCommands, ExecutionStartError
from backend.services.mapcore.planning_dependencies import resolve_inputs
from backend.services.mapcore.store import HiResTransaction, MapCoreConflict

store = store_fixture
commands = commands_fixture
HUMAN = Actor("human", "user")


def artifact(commands, task, name, path, *, project="p1", deleted=False, **extra):
    old = commands.store.get_entity(project, "artifact", name)
    payload = {
        "path": path,
        "availability": "available",
        "producer_action_id": task["action_id"],
        "producer_execution_run_id": "previous-run",
        **extra,
    }
    commands.store.put_entity(
        project,
        "artifact",
        name,
        payload,
        expected_revision=(old or {}).get("revision", 0),
        actor=Actor("system", "file-service"),
        event_type="artifact.registered",
        idempotency_key=f"{name}:{(old or {}).get('revision', 0)}",
        deleted=deleted,
    )
    return payload


def edit(commands, task, inputs, **extra):
    version = commands.current(task["action_id"])[1]["version"]
    return commands.save_plan(
        task["action_id"],
        actor=HUMAN,
        expected_version=version,
        request_id=f"edit:{task['action_id']}:{version}",
        proposal={
            "plan": {
                "title": "Updated plots",
                "specialist_plan": ["Reuse inputs and update plots"],
                "inputs": inputs,
                **extra,
            }
        },
    )


def resolve(commands, task, inputs, *, expand=False):
    with commands.store.read_snapshot() as conn:
        return resolve_inputs(
            HiResTransaction(commands.store, conn, "p1"),
            task["action_id"],
            inputs,
            expand_directories=expand,
        )


@pytest.mark.parametrize("self_input", [True, False])
def test_updated_directory_promises_pin_real_files_without_mutating_results(commands, self_input):
    # Modern Task Unit: expected folders stay in the same root across versions.
    source = commands.create(
        plan={
            "title": "Existing analysis",
            "specialist_plan": ["Analyse"],
            "inputs": ["raw/input.csv"],
            "expected_outputs": ["figures", "scripts", "tables", "data"],
        },
        actor=Actor("specialist", "robin"),
        worker_id=1,
        worker_type="analysis",
        request_id="source",
    )
    root = Path(commands.store.project("p1")["source_path"])
    inputs = [
        source["output_dir"] + "/" + name for name in ("figures", "scripts", "tables", "data")
    ]
    for index, directory in enumerate(inputs):
        path = directory + "/nested/result.csv"
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_bytes(b"existing result,unchanged\n")
        artifact(commands, source, f"real-{index}", path, bytes=26)
    status(commands, source["action_id"], "completed")
    edit(commands, source, inputs, expected_outputs=["figures", "scripts"])
    task = source if self_input else create(commands, "consumer", inputs=inputs)
    before = commands.store.project("p1")["head_seq"]
    before_files = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    before_artifacts = commands.store.list_entities("p1", entity_type="artifact")
    runtime = ExecutionCommands(commands.store, "p1")
    preview = runtime.preview(task["action_id"])
    snapshot = preview["snapshot"]
    assert snapshot["plan"]["inputs"] == inputs  # Not replaced by the last child file.
    assert {r["artifact_id"] for r in snapshot["input_refs"]} == {f"real-{n}" for n in range(4)}
    assert all(
        r["artifact_revision"] == 1 and r["producer_execution_run_id"] == "previous-run"
        for r in snapshot["input_refs"]
    )
    assert runtime.preview(task["action_id"])["approval_hash"] == preview["approval_hash"]
    assert commands.store.project("p1")["head_seq"] == before
    assert commands.store.list_entities("p1", entity_type="artifact") == before_artifacts
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before_files
    assert commands.store.list_entities("p1", entity_type="execution_run")["items"] == []
    # Adding a real child after preview must invalidate confirmation.
    artifact(commands, source, "added", inputs[0] + "/another.csv")
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(
            task["action_id"],
            actor=HUMAN,
            expected_version=snapshot["action_version"],
            approval_hash=preview["approval_hash"],
            request_id="stale",
        )
    current = runtime.preview(task["action_id"])
    receipt = runtime.confirm(
        task["action_id"],
        actor=HUMAN,
        expected_version=current["snapshot"]["action_version"],
        approval_hash=current["approval_hash"],
        request_id="valid",
    )
    assert receipt["execution_started"] is False
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before_files
    edges = commands.store.list_entities("p1", entity_type="dependency")["items"]
    assert not any(r["payload"]["producer_id"] == r["payload"]["consumer_id"] for r in edges)


@pytest.mark.parametrize("availability", ["planned", "superseded", "withdrawn", "unavailable"])
def test_folder_promise_can_be_resolved_by_children_but_not_by_explicit_identity(
    commands, availability
):
    task = create(commands)
    folder = task["output_dir"] + "/tables"
    artifact(
        commands,
        task,
        "promise",
        folder,
        availability=availability,
        producer_plan_version=1,
        producer_execution_run_id="",
    )
    artifact(commands, task, "real", folder + "/result.csv")
    refs, unresolved = resolve(commands, task, [folder], expand=True)
    assert not unresolved and refs[0]["artifact_id"] == "real"
    refs, unresolved = resolve(commands, task, ["artifact://promise"], expand=True)
    assert unresolved or refs[0]["availability"] == "planned"
    assert not any(r.get("artifact_id") == "real" for r in refs)


@pytest.mark.parametrize("evidence", [
    {"producer_execution_run_id": "previous-run"},
    {"sha256": "0" * 64},
    {"bytes": 0},
    {"verified_stamp": {}},
    {"archived": True},
    {"staged": True},
    {"availability": "trashed"},
    {"deleted": True},
])
def test_unavailable_record_with_real_evidence_is_not_a_directory_promise(commands, evidence):
    task = create(commands)
    folder = task["output_dir"] + "/tables"
    artifact(commands, task, "real-directory", folder, **{
        "availability": "unavailable", "producer_plan_version": 1,
        "producer_execution_run_id": "", **evidence,
    })
    artifact(commands, task, "child", folder + "/result.csv")
    refs, unresolved = resolve(commands, task, [folder], expand=True)
    assert not refs and unresolved


@pytest.mark.parametrize(
    "extra",
    [
        {"availability": "unavailable"},
        {"availability": "trashed"},
        {"availability": "superseded"},
        {"deleted": True},
        {"archived": True},
        {"staged": True},
    ],
)
def test_real_exact_file_record_is_never_bypassed_by_folder_contents(commands, extra):
    task = create(commands)
    path = task["output_dir"] + "/result.csv"
    artifact(commands, task, "real-file", path, bytes=10, **extra)
    # Inconsistent descendant data must not resurrect this unavailable file.
    artifact(commands, task, "fake-child", path + "/nested.csv")
    refs, unresolved = resolve(commands, task, [path], expand=True)
    assert not refs and unresolved


@pytest.mark.parametrize(
    "extra",
    [
        {"availability": "planned"},
        {"availability": "unavailable"},
        {"availability": "trashed"},
        {"availability": "superseded"},
        {"deleted": True},
        {"archived": True},
        {"staged": True},
        {"producer_action_id": "missing-task"},
        {"verified_stamp": {"directory": True}},
    ],
)
def test_folder_does_not_pin_unpublished_or_inactive_children(commands, extra):
    task = create(commands)
    folder = task["output_dir"] + "/tables"
    artifact(commands, task, "bad", folder + "/result.csv", **extra)
    edit(commands, task, [folder])
    with pytest.raises(ExecutionStartError, match="no verified artifacts"):
        ExecutionCommands(commands.store, "p1").preview(task["action_id"])


def test_folder_rejects_ambiguous_children_and_excludes_other_projects_and_prefixes(commands):
    task = create(commands)
    folder = task["output_dir"] + "/tables"
    artifact(commands, task, "other-project", folder + "/other.csv", project="p2")
    artifact(commands, task, "prefix-neighbor", folder + "2/result.csv")
    refs, unresolved = resolve(commands, task, [folder], expand=True)
    assert not any(r.get("artifact_id") for r in refs)
    artifact(commands, task, "a", folder + "/result.csv")
    artifact(commands, task, "b", folder + "/result.csv")
    refs, unresolved = resolve(commands, task, [folder], expand=True)
    assert not refs and "ambiguous" in unresolved[0]["reason"]


def test_deleted_producer_children_are_not_used_and_current_exact_file_wins(commands):
    source, task = create(commands, "source"), create(commands, "task")
    folder = source["output_dir"] + "/tables"
    artifact(commands, source, "child", folder + "/file.csv")
    old = commands.store.get_entity("p1", "task", source["action_id"])
    commands.store.put_entity(
        "p1",
        "task",
        source["action_id"],
        old["payload"],
        expected_revision=old["revision"],
        actor=HUMAN,
        event_type="task.deleted",
        idempotency_key="delete",
        deleted=True,
    )
    assert not resolve(commands, task, [folder], expand=True)[0]
    path = task["output_dir"] + "/result.csv"
    artifact(
        commands,
        task,
        "promise",
        path,
        availability="planned",
        producer_plan_version=2,
        producer_execution_run_id="",
    )
    artifact(commands, task, "file", path)
    refs, unresolved = resolve(commands, task, [path], expand=True)
    assert not unresolved and [r["artifact_id"] for r in refs] == ["file"]


def test_verified_directory_pins_children_and_never_empty_directory_identity(commands):
    task = create(commands)
    folder = task["output_dir"] + "/tables"
    artifact(commands, task, "directory", folder, verified_stamp={"directory": True})
    edit(commands, task, [folder])
    with pytest.raises(ExecutionStartError, match="no published result"):
        ExecutionCommands(commands.store, "p1").preview(task["action_id"])
    artifact(commands, task, "file", folder + "/result.csv")
    refs = ExecutionCommands(commands.store, "p1").preview(task["action_id"])["snapshot"][
        "input_refs"
    ]
    assert [r["artifact_id"] for r in refs] == ["file"]


@pytest.mark.parametrize("absolute", [False, True])
def test_missing_exact_output_fails_for_container_and_project_absolute_paths(commands, absolute):
    task = create(commands)
    prefix = commands.store.project("p1")["source_path"] if absolute else "/workspace/project_data"
    path = prefix + "/" + task["output_dir"] + "/gone.csv"
    artifact(commands, task, "gone", task["output_dir"] + "/gone.csv", availability="unavailable")
    edit(commands, task, [path])
    with pytest.raises(ExecutionStartError, match="gone.csv"):
        ExecutionCommands(commands.store, "p1").preview(task["action_id"])


def test_start_route_returns_actionable_error_without_leaking_unexpected_exceptions(
    commands, monkeypatch
):
    from backend.services.mapcore import binding

    task = create(commands)
    folder = task["output_dir"] + "/empty"
    edit(commands, task, [folder])
    runtime = ExecutionCommands(commands.store, "p1")
    monkeypatch.setitem(
        sys.modules,
        "backend.routes.worker_routes",
        SimpleNamespace(_normalize_execution_session_folder=lambda p: p),
    )
    monkeypatch.setattr(binding, "resolve", lambda p: SimpleNamespace(executions=lambda: runtime))
    api = client(commands.store)
    url = "/api/mapcore/start-preview?project_path=project&action_id=" + task["action_id"]
    before = commands.store.project("p1")["head_seq"]
    result = api.get(url)
    assert result.status_code == 400 and result.json["error_code"] == "task_start_blocked"
    assert folder in result.json["msg"] and "no verified artifacts" in result.json["msg"]
    assert "Invalid MapCore query" not in result.json["msg"]
    assert commands.store.project("p1")["head_seq"] == before
    assert (
        api.get("/api/mapcore/start-preview?project_path=project").json["error_code"]
        == "task_start_blocked"
    )

    def unexpected(_):
        raise TypeError("postgresql://secret-password@private-host")

    monkeypatch.setattr(runtime, "preview", unexpected)
    response = api.get(url)
    assert response.json["error_code"] == "task_start_validation_failed"
    assert "secret-password" not in response.get_data(as_text=True)
    # Query syntax errors retain their original generic/sanitized response.
    response = api.get("/api/mapcore/projects/p1/outline?limit=not-a-number")
    assert response.status_code == 400 and response.json["msg"] == "Invalid MapCore query"
