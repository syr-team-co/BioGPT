import json

import pytest
from test_mapcore_store import store as mapcore_store_fixture

from backend.services.mapcore.migration import inventory, stage_import
from backend.services.mapcore.store import MapCoreConflict

store = mapcore_store_fixture


def write(project, path, payload):
    target = project / ".biolab" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload), encoding="utf-8")
    return target


def seed(project):
    write(
        project,
        "observer/state.json",
        {
            "project_id": "legacy",
            "project": {"project_map": {"direction": "Deliver report"}},
            "specialists": {
                "robin": {
                    "project_map": {
                        "direction": "Write",
                        "milestones": [
                            {"milestone_id": "aim1", "title": "Manuscript", "status": "pending"}
                        ],
                    }
                }
            },
        },
    )
    task = {
        "action_id": "a1",
        "task_no": "T011",
        "title": "Report",
        "status": "completed",
        "execution_run_id": "run1",
        "output_files": ["outputs/T011/report.md"],
    }
    write(
        project,
        "sessions/execution/exec1/session.json",
        {
            "session_id": "exec1",
            "specialist_instance_id": "robin",
            "actions": [task],
            "current_action": task,
        },
    )
    write(
        project,
        "task_bundles/a1/state.json",
        {
            "action_id": "a1",
            "task_no": "T011",
            "plan_version": 1,
            "specialist_instance_id": "robin",
            "plan": {"title": "Report"},
            "runs": [task],
        },
    )
    write(
        project,
        "task_bundles/a1/contracts/run1.json",
        {"action_id": "a1", "plan": {"title": "Report"}},
    )
    write(
        project,
        "task_bundles/a1/planning/draft.json",
        {
            "action_id": "a1",
            "status": "ready",
            "proposal": {"change_summary": "Use ggsci", "plan": {"title": "Recolor"}},
        },
    )


def test_import_preserves_legacy_bytes_and_separates_task_run_draft_goal(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    before = {str(p): p.read_bytes() for p in project.rglob("*") if p.is_file()}
    snapshot = inventory(str(project))
    result = stage_import(store, snapshot)
    assert result["authority"] == "staged" and not result["cutover_ready"]
    assert store.get_entity("legacy", "task", "a1")["status"] == "completed"
    assert store.get_entity("legacy", "task_proposal", "a1:draft")["payload"]["status"] == "ready"
    assert store.get_entity("legacy", "execution_contract", "a1:run1")
    assert store.get_entity("legacy", "aim", "robin:aim1")["status"] == "pending"
    assert {str(p): p.read_bytes() for p in project.rglob("*") if p.is_file()} == before
    assert all(
        e["event_type"] == "entity.imported" and e["audience"] == "log_only"
        for e in store.changes_since("legacy")["events"]
    )
    head = store.project("legacy")["head_seq"]
    assert stage_import(store, snapshot)["already_imported"]
    assert store.project("legacy")["head_seq"] == head


def test_portable_cards_cannot_forge_task_success(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    write(project, "../outputs/T999/task_card.json", {"action_id": "forged", "status": "completed"})
    result = inventory(str(project))
    assert not any(r["entity_id"] == "forged" for r in result["records"])


def test_import_preserves_shared_project_aims_as_separate_records(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    source = project / ".biolab/observer/state.json"
    state = json.loads(source.read_text())
    state["project"]["project_map"]["milestones"] = [
        {"milestone_id": "final", "title": "Final acceptance", "status": "pending"}
    ]
    write(project, "observer/state.json", state)
    snapshot = inventory(str(project))
    stage_import(store, snapshot)
    aim = store.get_entity("legacy", "aim", "project:final")
    assert aim["payload"]["title"] == "Final acceptance" and aim["owner_id"] == ""


def test_changed_source_refuses_import(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    snapshot = inventory(str(project))
    write(
        project, "task_bundles/a1/planning/draft.json", {"action_id": "a1", "status": "discarded"}
    )
    with pytest.raises(MapCoreConflict, match="source changed"):
        stage_import(store, snapshot)


def test_tampered_inventory_refuses_import(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    snapshot = inventory(str(project))
    snapshot["records"][0]["payload"]["status"] = "completed"
    with pytest.raises(MapCoreConflict, match="trusted source"):
        stage_import(store, snapshot)


def test_tampered_project_identity_and_source_manifest_are_rejected(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    for field, value in (("project_id", "different-project"), ("source_files", {})):
        snapshot = inventory(str(project))
        snapshot[field] = value
        with pytest.raises(MapCoreConflict, match="trusted source"):
            stage_import(store, snapshot)


def test_locations_override_historical_paths_without_changing_completion(store, tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    write(
        project,
        "session_engine/project_file_ops/locations.json",
        {
            "artifacts": {
                "artifact1": {
                    "artifact_id": "artifact1",
                    "path": "organized/report.md",
                    "original_path": "outputs/T011/report.md",
                    "producer_action_id": "a1",
                    "availability": "available",
                }
            }
        },
    )
    stage_import(store, inventory(str(project)))
    assert (
        store.get_entity("legacy", "artifact", "artifact1")["payload"]["path"]
        == "organized/report.md"
    )
    assert store.get_entity("legacy", "task", "a1")["status"] == "completed"


def test_conflicting_session_sources_fail_closed(tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    write(
        project,
        "execution_sessions/exec2/session.json",
        {"session_id": "exec2", "actions": [{"action_id": "a1", "status": "failed"}]},
    )
    with pytest.raises(ValueError, match="conflicting"):
        inventory(str(project))


def test_symlink_metadata_is_rejected(tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    path = project / ".biolab/task_bundles/a1/planning/draft.json"
    path.unlink()
    path.symlink_to(project / ".biolab/observer/state.json")
    with pytest.raises(ValueError, match="symbolic"):
        inventory(str(project))


def test_path_lists_deduplicate_to_stable_artifact_identity(tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    session_path = project / ".biolab/sessions/execution/exec1/session.json"
    session = json.loads(session_path.read_text())
    ref = {
        "artifact_id": "artifact1",
        "path": "outputs/T011/report.md",
        "availability": "available",
    }
    session["actions"][0]["actual_output_refs"] = [ref]
    write(project, "sessions/execution/exec1/session.json", session)
    write(
        project,
        "session_engine/project_file_ops/locations.json",
        {
            "artifacts": {
                "artifact1": {
                    "path": "organized/report.md",
                    "original_path": ref["path"],
                    "producer_action_id": "a1",
                    "producer_execution_run_id": "run1",
                    "availability": "available",
                }
            }
        },
    )
    artifacts = [r for r in inventory(str(project))["records"] if r["entity_type"] == "artifact"]
    assert len(artifacts) == 1 and artifacts[0]["entity_id"] == "artifact1"
    assert artifacts[0]["payload"]["path"] == "organized/report.md"
    assert artifacts[0]["payload"]["availability"] == "available"


def test_same_path_in_different_runs_is_not_automatically_one_artifact(tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    session_path = project / ".biolab/sessions/execution/exec1/session.json"
    session = json.loads(session_path.read_text())
    session["actions"][0]["actual_output_refs"] = [
        {"artifact_id": "run1-artifact", "path": "outputs/T011/report.md"}
    ]
    write(project, "sessions/execution/exec1/session.json", session)
    write(
        project,
        "task_bundles/a1/runs/run2.json",
        {"action_id": "a1", "execution_run_id": "run2", "output_files": ["outputs/T011/report.md"]},
    )
    artifacts = [r for r in inventory(str(project))["records"] if r["entity_type"] == "artifact"]
    assert len(artifacts) == 2
    assert {a["payload"]["producer_execution_run_id"] for a in artifacts} == {"run1", "run2"}


def test_location_without_run_does_not_merge_two_historical_run_artifacts(tmp_path):
    project = tmp_path / "legacy"
    seed(project)
    write(
        project,
        "task_bundles/a1/runs/run2.json",
        {"action_id": "a1", "execution_run_id": "run2", "output_files": ["outputs/T011/report.md"]},
    )
    write(
        project,
        "session_engine/project_file_ops/locations.json",
        {
            "artifacts": {
                "ambiguous-location": {
                    "path": "organized/report.md",
                    "original_path": "outputs/T011/report.md",
                    "producer_action_id": "a1",
                }
            }
        },
    )
    artifacts = [r for r in inventory(str(project))["records"] if r["entity_type"] == "artifact"]
    run_artifacts = [a for a in artifacts if a["payload"].get("producer_execution_run_id")]
    assert len(run_artifacts) == 2
    assert {a["payload"]["producer_execution_run_id"] for a in run_artifacts} == {"run1", "run2"}
