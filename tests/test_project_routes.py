from __future__ import annotations

from flask import Flask

from backend.routes import project_routes


class FakeProjectService:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def get(self, project_path):
        self.calls.append(("get", project_path))
        return {"project_id": "prj_route", "name": "Route project"}

    def update(self, project_path, data, actor_id):
        self.calls.append(("update", project_path, data, actor_id))
        return {"project_id": "prj_route", "name": data["name"]}

    def workspace(self, project_path, timeline_limit):
        self.calls.append(("workspace", project_path, timeline_limit))
        return {"schema": "syrbiogpt.project.workspace.v2", "project": {"project_id": "prj_route"}}

    def confirm_task(self, project_path, task_id, **kwargs):
        self.calls.append(("confirm", project_path, task_id, kwargs))
        return {"task": {"task_id": task_id, "status": "ready"}}

    def decline_task(self, project_path, task_id, **kwargs):
        self.calls.append(("decline", project_path, task_id, kwargs))
        return {"task": {"task_id": task_id, "status": "cancelled"}}

    def record_decision(self, project_path, data, actor_id):
        self.calls.append(("decision", project_path, data, actor_id))
        return {"event_id": "obs_decision"}


def _client(monkeypatch):
    service = FakeProjectService()
    monkeypatch.setattr(project_routes, "_get_project_service", lambda: service)
    app = Flask(__name__)
    app.register_blueprint(project_routes.project_bp)
    return app.test_client(), service


def test_project_workspace_and_definition_routes(monkeypatch):
    client, service = _client(monkeypatch)

    loaded = client.get(
        "/api/projects/workspace",
        query_string={"project_path": "/project", "timeline_limit": 12},
    )
    updated = client.patch(
        "/api/projects/current",
        json={"project_path": "/project", "name": "Updated", "actor_id": "lead"},
    )

    assert loaded.status_code == 200
    assert loaded.get_json()["data"]["schema"] == "syrbiogpt.project.workspace.v2"
    assert updated.get_json()["data"]["name"] == "Updated"
    assert ("workspace", "/project", 12) in service.calls


def test_project_task_decision_routes(monkeypatch):
    client, service = _client(monkeypatch)

    confirmed = client.post(
        "/api/projects/tasks/task_1/confirm",
        json={"project_path": "/project", "expected_task_version": 2},
    )
    declined = client.post(
        "/api/projects/tasks/task_2/decline",
        json={"project_path": "/project", "reason": "not now"},
    )
    decided = client.post(
        "/api/projects/decisions",
        json={"project_path": "/project", "summary": "Use option A"},
    )

    assert confirmed.get_json()["data"]["task"]["status"] == "ready"
    assert declined.get_json()["data"]["task"]["status"] == "cancelled"
    assert decided.status_code == 201
    assert [call[0] for call in service.calls] == ["confirm", "decline", "decision"]


def test_project_routes_require_project_path(monkeypatch):
    client, _service = _client(monkeypatch)

    assert client.get("/api/projects/workspace").status_code == 400
    assert client.patch("/api/projects/current", json={"name": "missing"}).status_code == 400
