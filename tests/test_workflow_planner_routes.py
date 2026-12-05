from __future__ import annotations

from types import SimpleNamespace

from flask import Flask

from backend.routes import workflow_routes


def _app() -> Flask:
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(workflow_routes.workflow_bp)
    return app


def _fake_route(content: str):
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )
    completions = SimpleNamespace(create=lambda **_kwargs: completion)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return {
        "client": client,
        "model": "same-worker-model",
        "provider_id": "same-worker-provider",
    }


def test_workflow_plan_uses_shared_worker_route(monkeypatch):
    seen = {}
    content = """{
      "plan_name": "Branching analysis",
      "goal": "Compare two conditions",
      "steps": [
        {"id": "load", "title": "Load data", "description": "Read matrices", "depends_on": []},
        {"id": "qc_a", "title": "QC A", "description": "Filter A", "depends_on": ["load"]},
        {"id": "qc_b", "title": "QC B", "description": "Filter B", "depends_on": ["load"]},
        {"id": "merge", "title": "Integrate", "description": "Merge branches", "depends_on": ["qc_a", "qc_b"]}
      ]
    }"""

    def fake_resolve(role: str, fallback_model: str = ""):
        seen["role"] = role
        seen["fallback"] = fallback_model
        return _fake_route(content)

    monkeypatch.setattr(workflow_routes, "resolve_openai_route", fake_resolve)
    response = _app().test_client().post(
        "/api/workflow/plan",
        json={"userInput": "Build a branching comparison workflow"},
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["code"] == 200
    assert seen["role"] == "worker"
    assert payload["data"]["model_route"] == "worker"
    assert payload["data"]["model"] == "same-worker-model"
    assert payload["data"]["steps"][-1]["depends_on"] == ["qc_a", "qc_b"]


def test_workflow_plan_rejects_empty_request():
    response = _app().test_client().post("/api/workflow/plan", json={"userInput": ""})
    assert response.status_code == 400
    assert response.get_json()["code"] == 400


def test_normalize_plan_removes_unknown_dependencies():
    plan = workflow_routes._normalize_plan(
        {
            "steps": [
                {"id": "first", "title": "First", "depends_on": []},
                {"id": "second", "title": "Second", "depends_on": ["first", "missing"]},
            ]
        },
        "test",
    )
    assert plan["steps"][1]["depends_on"] == ["first"]


def test_workflow_reference_import_publishes_project_plan(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        workflow_routes,
        "import_workflow_reference",
        lambda folder, **kwargs: (
            {"reference_id": "wref_1", "workflow_id": kwargs["workflow_id"]},
            {"plan_name": "Project", "nodes": []},
        ),
    )
    monkeypatch.setattr(
        workflow_routes,
        "publish_plan_update",
        lambda folder, plan: seen.update({"folder": folder, "plan": plan}),
    )

    response = _app().test_client().post(
        "/api/workflow/references/import",
        json={
            "folder": "/app/files/project",
            "workflow_id": "wf_1",
            "version": 2,
            "selected_step_ids": ["qc"],
            "import_mode": "method_reference",
        },
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["reference"]["reference_id"] == "wref_1"
    assert seen["folder"] == "/app/files/project"
