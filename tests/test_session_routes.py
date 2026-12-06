from __future__ import annotations

from types import SimpleNamespace

from flask import Flask

from backend.routes import session_routes
from backend.services.session.project_recovery_service import (
    ProjectRecoveryConflictError,
)
from backend.services.session.project_session_store import ProjectSessionStore
from backend.services.session.session_engine import SessionEngine


def test_session_lifecycle_routes(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_routes")
    )
    monkeypatch.setattr(session_routes, "worker_gateway", fake_gateway)
    monkeypatch.setattr(session_routes, "session_engine", engine)
    app = Flask(__name__)
    app.register_blueprint(session_routes.session_bp)
    client = app.test_client()

    opened_response = client.post(
        "/api/session/project",
        json={"project_path": str(project), "actor_id": "user"},
    )
    opened = opened_response.get_json()["data"]
    checkpoint_response = client.post(
        f"/api/session/sessions/{opened['session_id']}/checkpoints",
        json={
            "project_path": str(project),
            "expected_session_version": opened["session_version"],
            "idempotency_key": "route:checkpoint",
            "snapshot": {"position": 2},
        },
    )
    checkpoint_session = checkpoint_response.get_json()["data"]["session"]
    pause_response = client.post(
        f"/api/session/sessions/{opened['session_id']}/transition",
        json={
            "project_path": str(project),
            "target_status": "suspended",
            "expected_session_version": checkpoint_session["session_version"],
            "idempotency_key": "route:pause",
        },
    )
    list_response = client.get(
        "/api/session/sessions", query_string={"project_path": str(project)}
    )

    assert opened_response.status_code == 200
    assert checkpoint_response.status_code == 201
    assert pause_response.status_code == 200
    assert pause_response.get_json()["data"]["status"] == "suspended"
    assert list_response.get_json()["data"]["count"] == 1


def test_session_route_returns_version_conflict(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine = SessionEngine(store=ProjectSessionStore())
    opened = engine.ensure_project_session(str(project), project_id="prj_conflict")
    monkeypatch.setattr(session_routes, "session_engine", engine)
    app = Flask(__name__)
    app.register_blueprint(session_routes.session_bp)
    client = app.test_client()

    response = client.post(
        f"/api/session/sessions/{opened['session_id']}/transition",
        json={
            "project_path": str(project),
            "target_status": "suspended",
            "expected_session_version": 99,
            "idempotency_key": "route:stale",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["data"]["actual_version"] == 1
