from backend.services.biolab.task_contract_service import (
    freeze_task_input_manifest,
    manifest_execution_inputs,
    reconcile_task_input_manifests,
    resolve_task_input_manifest,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)


def test_resolve_task_manifest_separates_requirement_from_upstream_artifact(tmp_path):
    project = tmp_path / "project"
    artifact = project / "outputs" / "upstream" / "table.csv"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("group,value\nTC,1\n", encoding="utf-8")
    node = {
        "id": "validation",
        "label": "Validation",
        "inputs": ["样本分组信息和上游统计结果"],
        "dependencies": ["upstream"],
        "scientific_question": "该差异是否稳健？",
    }
    plan = {
        "nodes": [
            {
                "id": "upstream",
                "status": "success",
                "outputs": ["outputs/upstream/table.csv"],
            },
            node,
        ]
    }
    save_plan_json(str(project), plan)

    manifest = resolve_task_input_manifest(str(project), node, plan_data=plan)

    kinds = {item["kind"] for item in manifest["items"]}
    assert "data_requirement" in kinds
    assert "upstream_artifact" in kinds
    upstream = next(item for item in manifest["items"] if item["kind"] == "upstream_artifact")
    assert upstream["status"] == "found"
    assert upstream["producer_task_id"] == "upstream"
    assert manifest_execution_inputs(manifest) == ["outputs/upstream/table.csv"]


def test_freeze_task_input_manifest_persists_execution_snapshot(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "scan",
                    "label": "Scan project",
                    "instruction": "discover available analysis inputs",
                    "inputs": [],
                }
            ]
        },
    )

    manifest, _plan, changed = freeze_task_input_manifest(str(project), "scan")

    assert changed is True
    assert manifest["resolution_mode"] == "frozen"
    assert manifest["frozen_at"]
    assert manifest_execution_inputs(manifest) == ["."]
    persisted = load_plan_json(str(project))["nodes"][0]
    assert persisted["inputs"] == ["."]
    assert persisted["resolved_input_manifest"]["resolution_mode"] == "frozen"


def test_reconcile_rebuilds_legacy_manifest_without_stale_finding_target(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "scientific_findings": {
                "active_finding_id": "finding_current",
                "findings": [{"id": "finding_current", "statement": "当前细胞类型注释发现需要后续分析。"}],
            },
            "nodes": [
                {
                    "id": "sci_navi_bsc_nav_001",
                    "label": "Project inventory",
                    "node_type": "planner_generated_validation_task",
                    "status": "success",
                    "inputs": ["."],
                    "block_conditions": [
                        "没有可用的 TC 上调基因列表且对象中缺少 region 标签，无法继续。"
                    ],
                    "resolved_input_manifest": {
                        "schema_version": 1,
                        "resolution_mode": "reconstructed",
                        "items": [
                            {
                                "kind": "scientific_finding",
                                "finding_id": "finding_removed",
                                "label": "stale target",
                            }
                        ],
                    },
                }
            ],
        },
    )

    plan, changed = reconcile_task_input_manifests(str(project))

    assert changed is True
    manifest = plan["nodes"][0]["resolved_input_manifest"]
    assert manifest["schema_version"] == 5
    assert manifest["resolution_mode"] == "reconstructed"
    assert all(item.get("kind") != "scientific_finding" for item in manifest["items"])
    requirements = [
        item.get("label")
        for item in manifest["items"]
        if item.get("kind") == "data_requirement"
    ]
    assert requirements == ["Required: TC 上调基因列表", "Required: region 标签"]
    assert manifest["items"][0]["label"] == "Project data folder"


def test_manifest_prioritizes_latest_direct_dependency_evidence_before_global_cap(
    tmp_path,
):
    project = tmp_path / "project"
    project.mkdir()

    def outputs(task_id: str) -> list[str]:
        rows = [f"outputs/{task_id}/diagnostic_{index:02d}.png" for index in range(28)]
        rows.extend(
            [
                f"outputs/{task_id}/{task_id}_task_summary.md",
                f"outputs/{task_id}/{task_id}_candidate_evidence.csv",
            ]
        )
        return rows

    nodes = [
        {"id": "task_001", "status": "success", "outputs": outputs("task_001")},
        {"id": "task_002", "status": "success", "outputs": outputs("task_002")},
        {"id": "task_003", "status": "success", "outputs": outputs("task_003")},
        {
            "id": "task_004",
            "status": "proposed",
            "dependencies": ["task_001", "task_002", "task_003"],
            "inputs": ["重点审阅 task_003 的候选证据和混杂敏感性结果"],
            "scientific_question": "task_003 的区域组成差异是否足以形成候选发现？",
        },
    ]
    plan = {"nodes": nodes}
    save_plan_json(str(project), plan)

    manifest = resolve_task_input_manifest(
        str(project),
        nodes[-1],
        plan_data=plan,
    )

    upstream = [
        row
        for row in manifest["items"]
        if row.get("kind") == "upstream_artifact"
    ]
    assert len(manifest["items"]) <= 60
    assert any(
        row.get("producer_task_id") == "task_003"
        and str(row.get("path") or "").endswith("task_003_task_summary.md")
        for row in upstream
    )
    assert any(
        row.get("producer_task_id") == "task_003"
        and str(row.get("path") or "").endswith("task_003_candidate_evidence.csv")
        for row in upstream
    )
    assert {row.get("producer_task_id") for row in upstream} == {
        "task_001",
        "task_002",
        "task_003",
    }
