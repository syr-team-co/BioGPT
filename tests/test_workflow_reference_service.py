from __future__ import annotations

from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.workflow import workflow_reference_service


def _workflow(title: str = "Reference workflow") -> dict:
    return {
        "workflow_id": "wf_test_reference",
        "plan": {
            "plan_name": title,
            "goal": "Validate a biological signal without treating the protocol as evidence.",
            "steps": [
                {
                    "id": "sample_qc",
                    "title": "Sample-level QC",
                    "description": "Check samples before comparison.",
                    "required_inputs": ["sample metadata", "per-cell QC"],
                    "expected_outputs": ["sample_qc.csv"],
                    "depends_on": [],
                },
                {
                    "id": "pseudobulk",
                    "title": "Pseudobulk comparison",
                    "method": "Aggregate counts by biological sample.",
                    "depends_on": ["sample_qc"],
                },
            ],
        },
        "source": {"type": "workflow_canvas"},
    }


def test_workflow_reference_versions_and_deduplicates(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(workflow_reference_service, "_LIBRARY_PATH", tmp_path / "library.json")

    first = workflow_reference_service.save_workflow_reference(_workflow())
    duplicate = workflow_reference_service.save_workflow_reference(_workflow())
    second = workflow_reference_service.save_workflow_reference(_workflow("Updated workflow"))

    assert first["version"] == 1
    assert duplicate["revision_id"] == first["revision_id"]
    assert second["version"] == 2
    assert second["snapshot_hash"] != first["snapshot_hash"]


def test_import_creates_reference_snapshot_without_mutating_findings(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(workflow_reference_service, "_LIBRARY_PATH", tmp_path / "library.json")
    project = tmp_path / "project"
    project.mkdir()
    original_ledger = {
        "schema_version": 1,
        "active_finding_id": "finding_existing",
        "finding_count": 1,
        "findings": [{"id": "finding_existing", "statement": "Existing project evidence."}],
    }
    save_plan_json(
        str(project),
        {
            "plan_name": "Project",
            "nodes": [{"id": "existing", "label": "Existing task", "status": "success"}],
            "scientific_findings": original_ledger,
        },
    )
    workflow = workflow_reference_service.save_workflow_reference(_workflow())

    reference, plan = workflow_reference_service.import_workflow_reference(
        str(project),
        workflow_id=workflow["workflow_id"],
        version=workflow["version"],
        selected_step_ids=["sample_qc"],
        import_mode="method_reference",
    )

    persisted = load_plan_json(str(project))
    assert reference["selected_step_ids"] == ["sample_qc"]
    assert reference["applicability_mapping"][0]["status"] == "candidate"
    assert plan["scientific_findings"] == original_ledger
    assert persisted["scientific_findings"] == original_ledger
    assert persisted["workflow_references"]["count"] == 1

    persisted["nodes"].append(
        {
            "id": "adapted_qc",
            "label": "Adapted QC",
            "status": "proposed",
            "reference_links": [
                {
                    "reference_id": reference["reference_id"],
                    "workflow_id": workflow["workflow_id"],
                    "workflow_step_id": "sample_qc",
                    "relation": "adapted_from",
                }
            ],
        }
    )
    save_plan_json(str(project), persisted)
    reconciled, changed = workflow_reference_service.reconcile_project_workflow_reference_mappings(
        str(project)
    )
    mapped = reconciled["workflow_references"]["items"][0]["mapping_counts"]
    assert changed is True
    assert mapped["covered"] == 1
