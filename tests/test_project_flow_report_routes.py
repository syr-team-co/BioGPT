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

