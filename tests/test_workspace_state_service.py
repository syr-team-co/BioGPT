from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.services.biolab.workspace.workspace_bundle_service import (
    delete_plan_json,
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import (
    artifacts_path,
    chat_history_path,
    execution_sessions_dir_path,
    file_index_path,
    runs_path,
    worker_chat_dir_path,
)
from backend.services.biolab.workspace.workspace_state_service import (
    WorkspaceStateConflict,
    initialize_workspace_layout,
    inspect_workspace_state,
    save_workspace_document,
)


def test_workspace_layout_initializes_transactional_control_plane(tmp_path):
    project = tmp_path / "project"
    project.mkdir()

    paths = initialize_workspace_layout(str(project))

    assert Path(paths["state"]).is_file()
    assert Path(paths["manifest"]).is_file()
    for name in ("tasks", "sessions", "artifacts", "reports", "runtime", "recovery", "cache", "snapshots"):
        assert Path(paths[name]).is_dir()
    manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
    assert manifest["layout_version"] == 2
    assert manifest["control_plane"] == "state/state.json"
    assert manifest["json_policy"] == "single_authority_with_read_only_projections"
    assert inspect_workspace_state(str(project))["integrity"] == "ok"
    assert load_plan_json(str(project)) is None
    assert not (project / ".biolab" / "state" / "state.db").exists()


def test_fresh_workspace_routes_operational_files_by_lifecycle(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    initialize_workspace_layout(str(project))

    root = project / ".biolab"
    assert Path(chat_history_path(str(project))) == root / "sessions" / "chat_history.jsonl"
    assert Path(execution_sessions_dir_path(str(project))) == root / "sessions" / "execution"
    assert Path(worker_chat_dir_path(str(project))) == root / "sessions" / "worker_chat"
    assert Path(artifacts_path(str(project))) == root / "artifacts" / "index.jsonl"
    assert Path(file_index_path(str(project))) == root / "cache" / "file_index.json"
    assert Path(runs_path(str(project))) == root / "runtime" / "runs"


def test_plan_json_is_projection_and_cannot_overwrite_authority(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(str(project), {"plan_name": "Authoritative", "nodes": [{"id": "task_1"}]})

    projection = project / ".biolab" / "plan.json"
    projection.write_text('{"plan_name":"Empty shell","nodes":[]}', encoding="utf-8")

    loaded = load_plan_json(str(project))
    assert loaded is not None
    assert loaded["plan_name"] == "Authoritative"
    assert loaded["nodes"] == [{"id": "task_1"}]


def test_legacy_plan_migrates_once_then_state_remains_authoritative(tmp_path):
    project = tmp_path / "project"
    biolab = project / ".biolab"
    biolab.mkdir(parents=True)
    projection = biolab / "plan.json"
    projection.write_text('{"plan_name":"Legacy","nodes":[{"id":"old"}]}', encoding="utf-8")

    assert load_plan_json(str(project))["plan_name"] == "Legacy"
    projection.write_text('{"plan_name":"Changed outside database","nodes":[]}', encoding="utf-8")

    loaded = load_plan_json(str(project))
    assert loaded["plan_name"] == "Legacy"
    assert loaded["nodes"] == [{"id": "old"}]
    state = inspect_workspace_state(str(project))
    assert state["integrity"] == "ok"
    assert state["documents"][0]["name"] == "plan"


def test_concurrent_plan_writes_never_expose_partial_json(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(str(project), {"plan_name": "seed", "nodes": []})

    def write(index: int) -> None:
        save_plan_json(
            str(project),
            {
                "plan_name": f"plan-{index}",
                "nodes": [{"id": f"task-{index}", "payload": "x" * 4000}],
            },
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(30)))

    authority_value = load_plan_json(str(project))
    projection_value = json.loads((project / ".biolab" / "plan.json").read_text(encoding="utf-8"))
    snapshot_value = json.loads(
        (project / ".biolab" / "state" / "snapshots" / "plan.json").read_text(encoding="utf-8")
    )
    assert authority_value == projection_value == snapshot_value
    assert len(authority_value["nodes"]) == 1
    assert inspect_workspace_state(str(project))["integrity"] == "ok"


def test_document_revision_conflict_is_rejected(tmp_path):
    project = tmp_path / "project"
    project.mkdir()

    assert save_workspace_document(str(project), "demo", {"value": 1}) == 1
    with pytest.raises(WorkspaceStateConflict, match="revision conflict"):
        save_workspace_document(
            str(project),
            "demo",
            {"value": 2},
            expected_revision=0,
        )


def test_identical_document_write_is_a_revision_noop(tmp_path):
    project = tmp_path / "project"
    project.mkdir()

    assert save_workspace_document(str(project), "demo", {"value": 1}) == 1
    before = inspect_workspace_state(str(project))

    assert save_workspace_document(str(project), "demo", {"value": 1}) == 1
    after = inspect_workspace_state(str(project))

    assert after["revision"] == before["revision"]
    assert after["documents"] == before["documents"]


def test_invalid_state_recovers_from_latest_revision_snapshot(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(str(project), {"plan_name": "recoverable", "nodes": []})
    state_file = project / ".biolab" / "state" / "state.json"
    state_file.write_text('{"broken":', encoding="utf-8")

    assert load_plan_json(str(project))["plan_name"] == "recoverable"
    assert inspect_workspace_state(str(project))["integrity"] == "ok"


def test_delete_plan_clears_authority_and_projections(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(str(project), {"plan_name": "Delete me", "nodes": []})

    assert delete_plan_json(str(project)) is True
    assert load_plan_json(str(project)) is None
    assert not (project / ".biolab" / "plan.json").exists()
    assert not (project / ".biolab" / "state" / "snapshots" / "plan.json").exists()
