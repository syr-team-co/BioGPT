from __future__ import annotations

import copy

from backend.services.biolab.project_flow_service import (
    annotate_plan_worker_model,
    apply_project_flow_delta,
    build_worker_project_awareness_text,
    extract_project_flow_delta,
    normalize_project_awareness_status,
)


def test_plan_save_preserves_newer_action_lifecycle_and_allows_new_run(tmp_path):
    from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json, save_plan_json

    running = {"nodes": [{
        "id": "act_one", "type": "execution_action", "execution_session_id": "exec_one",
        "action_version": 2, "action_updated_at": "2026-09-20T02:24:40Z", "action_status": "running",
        "execution_status": "running", "result_status": "not_reviewed", "status": "running",
        "execution_run_id": "run_002", "dependencies": ["act_upstream"], "position": {"x": 1, "y": 2},
    }]}
    save_plan_json(str(tmp_path), copy.deepcopy(running))
    completed = copy.deepcopy(running)
    completed["nodes"][0].update(action_status="completed", execution_status="succeeded", result_status="conclusive",
                                 status="success", summary="Completed run 002", outputs=["outputs/run_002/report.md"])
    save_plan_json(str(tmp_path), completed)
    # Equal timestamps occur in real sessions. A stale writer can still edit
    # independent graph placement, but cannot restore the running lifecycle.
    running["nodes"][0]["position"] = {"x": 7, "y": 8}
    save_plan_json(str(tmp_path), running)
    stored = load_plan_json(str(tmp_path))["nodes"][0]
    assert stored["action_status"] == "completed"
    assert stored["summary"] == "Completed run 002"
    assert stored["position"] == {"x": 7, "y": 8}
    assert stored["dependencies"] == ["act_upstream"]
    assert running["nodes"][0] == stored  # caller's subsequent event is fresh, too
    next_run = copy.deepcopy(running)
    next_run["nodes"][0].update(action_version=3, execution_run_id="run_003", action_status="running", status="running")
    save_plan_json(str(tmp_path), next_run)
    assert load_plan_json(str(tmp_path))["nodes"][0]["execution_run_id"] == "run_003"
    save_plan_json(str(tmp_path), completed)  # delayed callback from run 002
    assert load_plan_json(str(tmp_path))["nodes"][0]["execution_run_id"] == "run_003"


def test_plan_stream_preserves_action_identity_and_freshness():
    from backend.services.biolab.project_flow_service import filter_plan_for_stream

    action_fields = {"action_id": "act_one", "execution_session_id": "exec_one", "execution_run_id": "run_002",
                     "action_version": 2, "action_updated_at": "2026-09-20T02:24:45Z", "action_status": "completed",
                     "execution_status": "succeeded", "result_status": "conclusive", "type": "execution_action"}
    result = filter_plan_for_stream({"nodes": [{"id": "act_one", "status": "success", **action_fields}]})
    assert {key: result["nodes"][0][key] for key in action_fields} == action_fields


def test_project_awareness_groups_proposed_and_done_nodes():
    text = build_worker_project_awareness_text(
        {
            "plan_name": "Demo",
            "nodes": [
                {"id": "inspect", "label": "Inspect data", "status": "success", "outputs": ["meta.csv"]},
                {"id": "qc", "label": "QC", "status": "proposed", "expected_outputs": ["QC figures"]},
            ],
        }
    )

    assert "Done with evidence" in text
    assert "inspect | Inspect data | outputs=meta.csv" in text
    assert "Proposed/transparent" in text
    assert "qc | QC | expected=QC figures" in text
    assert "proposed nodes are tentative" in text


def test_extract_project_flow_delta_strips_hidden_block():
    visible, delta = extract_project_flow_delta(
        "QC looks good.\n<project_flow_delta>{\"add_nodes\":[{\"id\":\"qc\",\"label\":\"QC\"}]}</project_flow_delta>"
    )

    assert visible == "QC looks good."
    assert delta == {"add_nodes": [{"id": "qc", "label": "QC"}]}


def test_apply_project_flow_delta_adds_proposed_nodes_and_strips_outputs():
    plan, changed = apply_project_flow_delta(
        {"plan_name": "Demo", "nodes": []},
        {
            "add_nodes": [
                {
                    "id": "qc",
                    "label": "QC",
                    "worker_type": "scrna_worker",
                    "status": "proposed",
                    "outputs": ["hallucinated.csv"],
                    "expected_outputs": ["QC plot"],
                }
            ]
        },
        worker_type="scrna_worker",
    )

    assert changed is True
    assert plan["nodes"][0]["status"] == "proposed"
    assert plan["nodes"][0]["outputs"] == []
    assert plan["nodes"][0]["expected_outputs"] == ["QC plot"]
    assert plan["plan_status"] == "proposed"


def test_apply_project_flow_delta_updates_done_node_with_evidence_outputs():
    plan, changed = apply_project_flow_delta(
        {"plan_name": "Demo", "nodes": [{"id": "qc", "label": "QC", "status": "running", "outputs": []}]},
        {
            "update_nodes": [
                {
                    "id": "qc",
                    "status": "done",
                    "outputs": ["qc_metrics.csv"],
                    "evidence": ["script exited 0"],
                    "execution_summary": "QC metrics generated",
                }
            ],
            "decisions": ["Use Seurat workflow"],
        },
    )

    assert changed is True
    node = plan["nodes"][0]
    assert node["status"] == "success"
    assert node["outputs"] == ["qc_metrics.csv"]
    assert node["evidence"] == ["script exited 0"]
    assert plan["decisions"] == ["Use Seurat workflow"]
    assert plan["plan_status"] == "success"


def test_normalize_project_awareness_status():
    assert normalize_project_awareness_status("DONE") == "done"
    assert normalize_project_awareness_status("blocked") == "blocked"
    assert normalize_project_awareness_status("idle") == "accepted"
    assert normalize_project_awareness_status("") == "proposed"


def test_apply_project_flow_delta_completes_minimal_worker_node_spec():
    plan, changed = apply_project_flow_delta(
        {"plan_name": "Demo", "nodes": []},
        {
            "add_nodes": [
                {
                    "id": "inspect_seurat_rds",
                    "label": "inspect_seurat_rds",
                    "description": "Read the Seurat RDS object and summarize assays and metadata.",
                    "worker_type": "scRNAseqSeurat",
                }
            ]
        },
    )

    assert changed is True
    node = plan["nodes"][0]
    assert node["label"] == "Inspect Seurat Rds"
    assert node["instruction"] == "Read the Seurat RDS object and summarize assays and metadata."
    assert node["expected_outputs"] == ["outputs/inspect_seurat_rds/report.md"]
    assert node["output_dir"] == "outputs/inspect_seurat_rds"


def test_apply_project_flow_delta_infers_existing_inputs_from_instruction(tmp_path):
    (tmp_path / "GSE222318_seurat.rds").write_text("placeholder", encoding="utf-8")
    (tmp_path / "浸润性BC患者基本信息.docx").write_text("placeholder", encoding="utf-8")
    (tmp_path / "unmentioned.csv").write_text("placeholder", encoding="utf-8")

    plan, changed = apply_project_flow_delta(
        {"plan_name": "Demo", "nodes": []},
        {
            "add_nodes": [
                {
                    "id": "inspect_input_data",
                    "label": "Inspect input data",
                    "instruction": "读取 GSE222318_seurat.rds 和 浸润性BC患者基本信息.docx，检查字段。",
                    "worker_type": "scRNAseqSeurat",
                }
            ]
        },
        project_path=str(tmp_path),
    )

    assert changed is True
    assert plan["nodes"][0]["inputs"] == [
        "GSE222318_seurat.rds",
        "浸润性BC患者基本信息.docx",
    ]


def test_apply_project_flow_delta_adds_only_one_new_task_card_per_delta():
    plan, changed = apply_project_flow_delta(
        {"plan_name": "Demo", "nodes": []},
        {
            "add_nodes": [
                {"id": "inspect", "label": "Inspect data"},
                {"id": "qc", "label": "Run QC"},
                {"id": "cluster", "label": "Cluster cells"},
            ],
            "next_actions": ["Run QC after inspection", "Cluster after QC"],
        },
        worker_type="scRNAseqSeurat",
    )

    assert changed is True
    assert [node["id"] for node in plan["nodes"]] == ["inspect"]
    assert plan["nodes"][0]["worker_type"] == "scRNAseqSeurat"
    assert plan["next_actions"] == ["Run QC after inspection", "Cluster after QC"]


def test_annotate_plan_worker_model_uses_current_worker_route(monkeypatch):
    monkeypatch.setattr(
        "backend.services.biolab.project_flow_service.get_model_name_for_role",
        lambda role, fallback_model="": "openrouter/auto" if role == "worker" else fallback_model,
    )

    source = {"team_roster": [{"worker_name": "Robin", "worker_type": "scRNAseqSeurat"}], "nodes": []}
    annotated = annotate_plan_worker_model(source)

    assert source["team_roster"][0].get("model") is None
    assert annotated["worker_model"] == "openrouter/auto"
    assert annotated["team_roster"][0]["model"] == "openrouter/auto"
