from __future__ import annotations

import json
import pytest

from flask import Flask

from backend.routes.project_flow_routes import project_flow_bp
from backend.services.biolab.worker import worker_task_runner_service as task_runner
from backend.services.biolab.worker.worker_execution_session_service import (
    create_or_resume_execution_session,
)
from backend.services.biolab.workspace.workspace_bundle_service import save_plan_json


@pytest.mark.parametrize("concurrent_graph_edit", [False, True])
def test_plan_read_repairs_completed_action_without_replaying_execution(monkeypatch, tmp_path, concurrent_graph_edit):
    from backend.routes import project_flow_routes as routes
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json

    project = str(tmp_path)
    proposed = sessions.propose_execution_action(
        project, worker_id=42, worker_type="Python Specialist", specialist_instance_id="spi_read_repair",
        action={"execution_mode": "tool_loop", "title": "Inspect inputs", "instruction": "Inspect inputs",
                "specialist_plan": ["Inspect"], "expected_outputs": ["report.md"],
                "code_provenance": {"mode": "self_written", "references": []}},
    )
    action_id = proposed["current_action"]["action_id"]
    running = sessions.update_execution_action_status(project, proposed["session_id"], action_id, status="running")
    action = running["current_action"]
    save_plan_json(project, {"nodes": [{
        "id": action_id, "type": "execution_action", "action_id": action_id,
        "execution_session_id": proposed["session_id"], "action_version": action["version"],
        "action_updated_at": action["updated_at"], "action_status": "running", "status": "idle",
        "execution_status": "running", "result_status": "not_reviewed", "summary": "Old interruption",
        "blocked_reason": "stale_running_execution_session_not_active", "resume_required": True,
        "interruption_message": "Old interruption", "dependencies": ["act_upstream"],
        "position": {"x": 123, "y": 456}, "label": "Inspect inputs",
    }]})
    sessions.update_execution_action_status(
        project, proposed["session_id"], action_id, status="completed", summary="Execution succeeded.",
        result_digest={"goal_status": "met", "direct_answer": "Inputs verified."},
    )
    # Isolate lifecycle repair from the endpoint's unrelated legacy routines.
    monkeypatch.setattr(routes, "reconcile_plan_task_dependencies", lambda folder, plan: (plan, False))
    monkeypatch.setattr(routes, "reconcile_project_finding_summary", lambda folder: (load_plan_json(folder), False))
    monkeypatch.setattr(routes, "reconcile_task_input_manifests", lambda folder: (load_plan_json(folder), False))
    monkeypatch.setattr(routes, "ensure_project_scientific_findings", lambda *args: ({}, False))
    monkeypatch.setattr(routes, "publish_plan_update", lambda *args: None)
    if concurrent_graph_edit:
        reconcile = routes.reconcile_action_lifecycles
        def reconcile_during_graph_edit(folder, plan):
            response_plan = reconcile(folder, plan)
            # Another request removes the old card and inserts a new one after
            # this GET has loaded its snapshot. Read repair must not undo it.
            save_plan_json(folder, {"nodes": [{"id": "act_new", "position": {"x": 9, "y": 10},
                                                "dependencies": ["new_upstream"]}]})
            return response_plan
        monkeypatch.setattr(routes, "reconcile_action_lifecycles", reconcile_during_graph_edit)
    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    response = app.test_client().get("/api/biolab/project-flow/plan", query_string={"folder": project})
    assert response.status_code == 200
    node = response.get_json()["data"]["nodes"][0]
    assert (node["action_status"], node["execution_status"], node["result_status"], node["status"]) == (
        "completed", "succeeded", "conclusive", "success")
    assert node["summary"] == "Execution succeeded."
    assert node["result_digest"]["direct_answer"] == "Inputs verified."
    assert node["dependencies"] == ["act_upstream"]
    assert node["position"] == {"x": 123, "y": 456}
    assert "interruption_message" not in node and "resume_required" not in node
    if concurrent_graph_edit:
        assert load_plan_json(project)["nodes"] == [{"id": "act_new", "position": {"x": 9, "y": 10},
                                                       "dependencies": ["new_upstream"]}]
    else:
        assert load_plan_json(project)["nodes"][0]["action_status"] == "running"


def test_legacy_running_reconciler_does_not_reset_action_backed_nodes(monkeypatch):
    from backend.routes import project_flow_routes as routes

    def unexpected_lookup(*args):
        raise AssertionError("Action cards must not use legacy Worker-session liveness")
    monkeypatch.setattr(routes, "_node_has_active_execution_session", unexpected_lookup)
    plan = {"nodes": [{"id": "act_running", "type": "execution_action", "execution_session_id": "exec_one",
                       "status": "running", "action_status": "running"}]}
    result, changed = routes._reconcile_stale_running_nodes("unused", plan)
    assert not changed and result == plan


def test_project_flow_plan_preserves_running_node_with_active_dispatch(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    task_db = tmp_path / "task_runs.sqlite3"
    monkeypatch.setenv("BIOLAB_TASK_DB_PATH", str(task_db))
    task_runner._reset_for_tests(str(task_db))

    dispatch = task_runner.dispatch_task(
        _durable_test_run,
        {"_dispatch_idempotency_key": f"{project}:task_1"},
    )
    claimed = task_runner.claim_next_task("test-runner")
    assert claimed is not None
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "task_1",
                    "label": "Task 1",
                    "status": "running",
                    "worker_type": "scRNAseqSeurat",
                    "selected_worker_id": 239,
                    "celery_task_id": dispatch.id,
                    "blocked_reason": "stale_running_execution_session_not_active",
                    "error_log": "stale UI marker",
                    "reconciled_from_stale_running": True,
                    "reconciliation_reason": "inactive_without_verified_completion",
                }
            ]
        },
    )

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    response = app.test_client().get(
        "/api/biolab/project-flow/plan",
        query_string={"folder": str(project)},
    )

    assert response.status_code == 200
    node = response.get_json()["data"]["nodes"][0]
    assert node["status"] == "running"
    assert "reconciled_from_stale_running" not in node
    assert "blocked_reason" not in node
    assert "error_log" not in node


def _durable_test_run(_payload: dict) -> None:
    return None


def test_project_flow_plan_backfills_edges_from_input_output_refs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    upstream_id = "act_upstream1234"
    downstream_id = "act_downstream5678"
    upstream_output = f"outputs/{upstream_id}/inventory.csv"
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": upstream_id,
                    "action_id": upstream_id,
                    "type": "execution_action",
                    "label": "Create inventory",
                    "status": "success",
                    "outputs": [upstream_output],
                },
                {
                    "id": downstream_id,
                    "action_id": downstream_id,
                    "type": "execution_action",
                    "label": "Analyze inventory",
                    "status": "proposed",
                    "inputs": [f"/workspace/project_data/{upstream_output}"],
                    "dependencies": [],
                },
            ]
        },
    )

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    response = app.test_client().get(
        "/api/biolab/project-flow/plan",
        query_string={"folder": str(project)},
    )

    assert response.status_code == 200
    nodes = response.get_json()["data"]["nodes"]
    downstream = next(node for node in nodes if node["id"] == downstream_id)
    assert downstream["dependencies"] == [upstream_id]
    assert downstream["dependency_status"] == "ready"
    assert downstream["input_refs"][0]["producer_action_id"] == upstream_id


def test_project_flow_plan_marks_stale_running_node_resumable(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "task_1",
                    "label": "Task 1",
                    "status": "running",
                    "worker_type": "scRNAseqSeurat",
                    "selected_worker_id": 239,
                }
            ]
        },
    )
    create_or_resume_execution_session(
        str(project),
        worker_id=239,
        worker_type="scRNAseqSeurat",
        language="r",
        task_id="task_1",
        allow_resume=False,
    )

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    client = app.test_client()

    resp = client.get("/api/biolab/project-flow/plan", query_string={"folder": str(project)})
    assert resp.status_code == 200
    payload = resp.get_json()
    node = payload["data"]["nodes"][0]
    assert node["status"] == "idle"
    assert node["blocked_reason"] == "stale_running_execution_session_not_active"
    assert node["resume_required"] is True
    assert "checkpoints" in node["interruption_message"]
    assert "error_log" not in node


def test_project_flow_plan_does_not_promote_legacy_task_text_into_findings(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    summary = {
        "key_biological_meaning": "发现主要 cluster 可稳定注释为尿路上皮和免疫细胞群。",
        "science_followups": ["复核中低置信 cluster。"],
        "last_task_update": {
            "task_id": "annotation",
            "task_label": "Cell type annotation",
            "new_key_biological_meaning": "发现主要 cluster 可稳定注释为尿路上皮和免疫细胞群。",
            "supporting_outputs": ["outputs/annotation/celltype_annotation_table.tsv"],
            "updated_at": 1784370000000,
        },
        "task_updates": [
            {
                "task_id": "blocked_composition",
                "task_label": "Composition",
                "new_key_biological_meaning": "本任务停止为 blocked，未进行条件间细胞组成统计检验。",
                "updated_at": 1784360000000,
            },
            {
                "task_id": "input_scan",
                "task_label": "Input scan",
                "new_key_biological_meaning": "扫描了项目文件，发现 5 个 10X 原始矩阵样本目录。",
                "updated_at": 1784365000000,
            },
        ],
        "updated_at": 1784370000000,
    }
    save_plan_json(str(project), {"nodes": [], "finding_summary": summary})

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    client = app.test_client()

    plan_resp = client.get("/api/biolab/project-flow/plan", query_string={"folder": str(project)})
    assert plan_resp.status_code == 200
    plan_data = plan_resp.get_json()["data"]
    ledger = plan_data["scientific_findings"]
    assert ledger["finding_count"] == 0
    assert ledger["active_finding_id"] == ""
    assert plan_data["finding_summary"]["key_biological_meaning"] == ""

    findings_resp = client.get(
        "/api/biolab/project-flow/scientific-findings",
        query_string={"folder": str(project)},
    )
    assert findings_resp.status_code == 200
    assert findings_resp.get_json()["data"]["findings"] == []


def test_project_flow_plan_recovers_stale_running_node_from_latest_result(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "task_1",
                    "label": "Task 1",
                    "status": "running",
                    "worker_type": "scRNAseqSeurat",
                    "selected_worker_id": 239,
                }
            ]
        },
    )
    out_dir = project / "outputs" / "task_1"
    out_dir.mkdir(parents=True)
    (out_dir / "result.tsv").write_text("x\n", encoding="utf-8")
    result_dir = project / ".biolab" / "tasks" / "task_1"
    result_dir.mkdir(parents=True)
    (result_dir / "latest_result.json").write_text(
        json.dumps(
            {
                "task_id": "task_1",
                "status": "success",
                "output_files": ["outputs/task_1/result.tsv"],
            }
        ),
        encoding="utf-8",
    )

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    client = app.test_client()

    resp = client.get("/api/biolab/project-flow/plan", query_string={"folder": str(project)})
    assert resp.status_code == 200
    node = resp.get_json()["data"]["nodes"][0]
    assert node["status"] == "success"
    assert node["outputs"] == ["outputs/task_1/result.tsv"]
    assert node["reconciliation_reason"] == "latest_result_success_outputs_verified"
    assert not (project / "logs").exists()


def test_project_flow_plan_recovers_stale_running_node_from_expected_outputs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "task_1",
                    "label": "Task 1",
                    "status": "running",
                    "worker_type": "scRNAseqSeurat",
                    "selected_worker_id": 239,
                    "expected_outputs": [
                        "cluster_marker_table.tsv",
                        "celltype_annotation_table.tsv: cluster annotations",
                    ],
                }
            ]
        },
    )
    out_dir = project / "outputs" / "task_1"
    out_dir.mkdir(parents=True)
    (out_dir / "cluster_marker_table.tsv").write_text("x\n", encoding="utf-8")
    (out_dir / "celltype_annotation_table.tsv").write_text("x\n", encoding="utf-8")

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    client = app.test_client()

    resp = client.get("/api/biolab/project-flow/plan", query_string={"folder": str(project)})
    assert resp.status_code == 200
    node = resp.get_json()["data"]["nodes"][0]
    assert node["status"] == "success"
    assert node["reconciliation_reason"] == "expected_outputs_verified_without_latest_result"
    assert set(node["outputs"]) == {
        "outputs/task_1/cluster_marker_table.tsv",
        "outputs/task_1/celltype_annotation_table.tsv",
    }


def test_project_flow_plan_removes_nonexistent_and_prose_output_refs(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    output = project / "outputs" / "T001"
    output.mkdir(parents=True)
    (output / "report.csv").write_text("x\n1\n", encoding="utf-8")
    save_plan_json(
        str(project),
        {
            "nodes": [
                {
                    "id": "task_1",
                    "task_no": "T001",
                    "status": "success",
                    "outputs": [
                        "outputs/T001/report.csv",
                        "outputs/T001/missing.csv",
                        "outputs/T001/html', 'msg_type': 'display_data'}",
                    ],
                }
            ]
        },
    )

    app = Flask(__name__)
    app.register_blueprint(project_flow_bp)
    client = app.test_client()

    resp = client.get(
        "/api/biolab/project-flow/plan",
        query_string={"folder": str(project)},
    )

    assert resp.status_code == 200
    assert resp.get_json()["data"]["nodes"][0]["outputs"] == [
        "outputs/T001/report.csv"
    ]
