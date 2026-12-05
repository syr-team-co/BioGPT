from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from backend.services.biolab.bioflow.bioflow_file_runtime_service import (
    create_run_from_payload,
)
from backend.services.biolab.task_identity_service import (
    ensure_node_task_identity,
    ensure_plan_task_identities,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)


def test_legacy_plan_gets_stable_human_task_numbers_without_moving_outputs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    plan = {
        "nodes": [
            {
                "id": "sci_navi_proposed_task_001_data_metadata_qc_baseline",
                "label": "数据清点与 QC 基线",
                "status": "completed",
                "outputs": [
                    "outputs/sci_navi_proposed_task_001_data_metadata_qc_baseline/qc.csv"
                ],
            },
            {
                "id": "cluster_annotation",
                "label": "标准化与细胞注释",
                "status": "proposed",
            },
        ]
    }

    assert ensure_plan_task_identities(plan, project_path=str(project)) is True
    first, second = plan["nodes"]
    assert first["task_no"] == "T001"
    assert first["task_title"] == "数据清点与 QC 基线"
    assert first["task_uid"].startswith("tsk_")
    assert (
        first["output_dir"]
        == "outputs/sci_navi_proposed_task_001_data_metadata_qc_baseline"
    )
    assert second["task_no"] == "T002"
    assert second["output_dir"] == "outputs/T002"

    identity_snapshot = [
        (node["task_uid"], node["task_no"], node["task_title"], node.get("output_dir"))
        for node in plan["nodes"]
    ]
    assert ensure_plan_task_identities(plan, project_path=str(project)) is False
    assert [
        (node["task_uid"], node["task_no"], node["task_title"], node.get("output_dir"))
        for node in plan["nodes"]
    ] == identity_snapshot


def test_concurrent_task_number_reservations_never_duplicate(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    nodes = [
        {"id": f"opaque-{index}", "label": f"Task {index}", "status": "proposed"}
        for index in range(12)
    ]

    def assign(node):
        ensure_node_task_identity(
            node,
            project_path=str(project),
            new_task=True,
        )
        return node["task_no"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        task_numbers = list(pool.map(assign, nodes))

    assert len(set(task_numbers)) == len(nodes)
    assert sorted(task_numbers) == [f"T{index:03d}" for index in range(1, 13)]


def test_workflow_run_migrates_task_identity_before_freezing_run(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "plan_name": "Workflow identity",
            "nodes": [
                {
                    "id": "legacy_long_task_id",
                    "label": "Legacy task",
                    "worker_type": "bioinformatician",
                    "instruction": "Inspect inputs.",
                    "status": "proposed",
                }
            ],
        },
    )

    result = create_run_from_payload(None, {"project_path": str(project)})

    assert result.ok is True
    migrated = load_plan_json(str(project))["nodes"][0]
    assert migrated["task_no"] == "T001"
    assert migrated["task_uid"].startswith("tsk_")
    assert migrated["output_dir"] == "outputs/T001"
