from __future__ import annotations

import json
from pathlib import Path

from backend.services.biolab.bioflow import bioflow_file_runtime_service as bioflow
from backend.services.biolab.workspace import workspace_paths
from backend.services.biolab.workspace.workflow_run_bundle_service import (
    _last_jsonl_id,
    _read_jsonl,
)


def test_append_event_appends_without_rewriting_existing_rows(tmp_path):
    project = str(tmp_path / "project")
    run_id = 123
    events_path = Path(workspace_paths.run_events_path(project, run_id))
    events_path.parent.mkdir(parents=True, exist_ok=True)
    events_path.write_text(json.dumps({"id": 41, "event_type": "OLD"}) + "\n", encoding="utf-8")

    before = events_path.read_text(encoding="utf-8")
    event = bioflow._append_event(project, run_id, event_type="node_done", node_id="n1", payload={"x": 1})
    after = events_path.read_text(encoding="utf-8")
    rows = _read_jsonl(str(events_path))

    assert event["id"] == 42
    assert after.startswith(before)
    assert [row["id"] for row in rows] == [41, 42]
    assert rows[-1]["event_type"] == "NODE_DONE"
    assert _last_jsonl_id(str(events_path)) == 42


def test_create_run_rejects_invalid_project_root_without_empty_path_write():
    result = bioflow.create_run_from_payload(
        None,
        {
            "project_path": "/app/files",
            "plan": {"nodes": []},
        },
    )

    assert result.ok is False
    assert result.code == 400
    assert "valid project subfolder" in result.message


def test_append_artifact_rows_assigns_incremental_ids_without_mutating_input(tmp_path):
    project = str(tmp_path / "project")
    run_id = 124
    artifacts_path = Path(workspace_paths.run_artifacts_path(project, run_id))
    artifacts_path.parent.mkdir(parents=True, exist_ok=True)
    artifacts_path.write_text(json.dumps({"id": 7, "path": "old.csv"}) + "\n", encoding="utf-8")
    rows_to_add = [{"path": "a.csv"}, {"path": "b.csv"}]

    bioflow._append_artifact_rows(project, run_id, rows_to_add)
    rows = _read_jsonl(str(artifacts_path))

    assert [row["id"] for row in rows] == [7, 8, 9]
    assert [row["path"] for row in rows] == ["old.csv", "a.csv", "b.csv"]
    assert rows_to_add == [{"path": "a.csv"}, {"path": "b.csv"}]


def test_build_worker_payload_ignores_invalid_roster_worker_id():
    bundle = {
        "run": {"id": 9, "project_path": "/tmp/biolab-project"},
        "definition": {
            "source_plan_json": {
                "team_roster": [
                    {
                        "roster_entry_id": "rw_python",
                        "worker_type": "Python Analyst",
                        "worker_name": "Analyst-A",
                        "worker_id": "not-a-number",
                        "persona_prompt": "Use Python carefully.",
                    }
                ],
                "nodes": [
                    {
                        "id": "node_1",
                        "worker_type": "Python Analyst",
                        "instruction": "QC the matrix",
                        "inputs": ["matrix.h5ad"],
                    }
                ],
            }
        },
    }
    node = {
        "id": "node_1",
        "worker_type": "Python Analyst",
        "instruction": "QC the matrix",
    }

    payload, error = bioflow._build_worker_payload(bundle, node)

    assert error is None
    assert payload is not None
    assert "worker_id" not in payload
    assert payload["worker_name"] == "Analyst-A"
    assert payload["persona_prompt"] == "Use Python carefully."


def test_build_worker_payload_prefers_explicit_selected_worker_id():
    bundle = {
        "run": {"id": 10, "project_path": "/tmp/biolab-project"},
        "definition": {
            "source_plan_json": {
                "team_roster": [
                    {
                        "roster_entry_id": "rw_python",
                        "worker_type": "Python Analyst",
                        "worker_name": "Analyst-A",
                        "worker_id": 123,
                    }
                ],
                "nodes": [],
            }
        },
    }
    node = {
        "id": "node_1",
        "worker_type": "Python Analyst",
        "instruction": "QC the matrix",
        "selected_worker_id": "456",
        "selected_worker_name": "Analyst-B",
    }

    payload, error = bioflow._build_worker_payload(bundle, node)

    assert error is None
    assert payload is not None
    assert payload["worker_id"] == 456
    assert payload["worker_name"] == "Analyst-B"
