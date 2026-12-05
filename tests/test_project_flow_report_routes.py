from __future__ import annotations

from flask import Flask

from backend.routes.project_flow_routes import project_flow_bp
from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json, save_plan_json


def _create_app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(project_flow_bp)
    return app


def _seed_plan(project_dir):
    project_path = str(project_dir)
    save_plan_json(
        project_path,
        {
            "plan_name": "Report route test",
            "plan_status": "accepted",
            "nodes": [
                {
                    "id": "qc",
                    "label": "Run QC",
                    "status": "accepted",
                    "outputs": [],
                },
                {
                    "id": "summary",
                    "label": "Summarize QC",
                    "status": "accepted",
                    "dependencies": ["qc"],
                    "inputs": ["Pending QC output"],
                    "outputs": [],
                },
            ],
        },
    )
    return project_path


def test_project_flow_report_routes_validate_required_fields():
    client = _create_app().test_client()

    for path in [
        "/api/biolab/project-flow/report_task_start",
        "/api/biolab/project-flow/report_task_failure",
        "/api/biolab/project-flow/report_task_success",
    ]:
        resp = client.post(path, json={})
        assert resp.status_code == 400
        assert resp.get_json()["code"] == 400


def test_legacy_allocator_routes_are_not_registered():
    client = _create_app().test_client()

    for method, path in [
        ("post", "/api/allocator/plan"),
        ("get", "/api/allocator/health"),
        ("post", "/api/allocator/report_task_start"),
        ("post", "/api/allocator/report_task_failure"),
        ("post", "/api/allocator/report_task_success"),
    ]:
        resp = getattr(client, method)(path, json={} if method == "post" else None)
        assert resp.status_code == 404


def test_project_flow_report_start_updates_node_runtime(tmp_path, monkeypatch):
    project_path = _seed_plan(tmp_path / "project")
    client = _create_app().test_client()
    bioflow_reports = []
    monkeypatch.setattr(
        "backend.services.biolab.project_flow_report_service.report_bioflow_node_state_by_project",
        lambda *args, **kwargs: bioflow_reports.append(kwargs) or {"ok": True},
    )

    resp = client.post(
        "/api/biolab/project-flow/report_task_start",
        json={"current_folder": project_path, "task_id": "qc"},
    )

    assert resp.status_code == 200
    assert resp.get_json()["msg"] == "Task marked as running"
    plan = load_plan_json(project_path) or {}
    qc = next(node for node in plan["nodes"] if node["id"] == "qc")
    assert qc["status"] == "running"
    assert qc["outputs"] == []
    assert plan["plan_status"] == "running"
    assert bioflow_reports[-1]["state"] == "RUNNING"


def test_project_flow_report_success_updates_outputs_and_downstream_inputs(tmp_path, monkeypatch):
    project_path = _seed_plan(tmp_path / "project")
    client = _create_app().test_client()
    bioflow_reports = []
    monkeypatch.setattr(
        "backend.services.biolab.project_flow_report_service.report_bioflow_node_state_by_project",
        lambda *args, **kwargs: bioflow_reports.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(
        "backend.routes.biomanager_routes.trigger_meta_refresh",
        lambda *args, **kwargs: None,
    )

    resp = client.post(
        "/api/biolab/project-flow/report_task_success",
        json={
            "current_folder": project_path,
            "task_id": "qc",
            "output_files": ["qc_metrics.csv", "qc_metrics.csv", "  ", "qc_plot.png"],
        },
    )

    assert resp.status_code == 200
    assert resp.get_json()["msg"] == "Plan updated to SUCCESS"
    plan = load_plan_json(project_path) or {}
    qc = next(node for node in plan["nodes"] if node["id"] == "qc")
    summary = next(node for node in plan["nodes"] if node["id"] == "summary")
    assert qc["status"] == "success"
    assert qc["outputs"] == ["qc_metrics.csv", "qc_plot.png"]
    assert summary["inputs"] == ["qc_metrics.csv", "qc_plot.png"]
    assert plan["plan_status"] == "accepted"
    assert bioflow_reports[-1]["state"] == "SUCCEEDED"
    assert bioflow_reports[-1]["outputs"] == ["qc_metrics.csv", "qc_plot.png"]


def test_project_flow_report_failure_sets_error_log(tmp_path, monkeypatch):
    project_path = _seed_plan(tmp_path / "project")
    client = _create_app().test_client()
    bioflow_reports = []
    monkeypatch.setattr(
        "backend.services.biolab.project_flow_report_service.report_bioflow_node_state_by_project",
        lambda *args, **kwargs: bioflow_reports.append(kwargs) or {"ok": True},
    )

    resp = client.post(
        "/api/biolab/project-flow/report_task_failure",
        json={"current_folder": project_path, "task_id": "qc", "error_msg": "bad input"},
    )

    assert resp.status_code == 200
    assert resp.get_json()["msg"] == "Plan marked as error."
    plan = load_plan_json(project_path) or {}
    qc = next(node for node in plan["nodes"] if node["id"] == "qc")
    assert qc["status"] == "error"
    assert qc["error_log"] == "bad input"
    assert plan["plan_status"] == "error"
    assert bioflow_reports[-1]["state"] == "FAILED"
    assert bioflow_reports[-1]["error_message"] == "bad input"
