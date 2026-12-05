from __future__ import annotations

from types import SimpleNamespace

from flask import Flask

from backend.routes import session_routes
from backend.services.session.project_recovery_service import (
    ProjectRecoveryConflictError,
)
from backend.services.session.project_session_store import ProjectSessionStore
from backend.services.session.session_engine import SessionEngine


def test_project_session_resume_route(monkeypatch):
    calls = {}
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_resume")
    )
    fake_recovery = SimpleNamespace(
        build=lambda project_path, **kwargs: calls.update(
            {"build": (project_path, kwargs)}
        )
        or {
            "schema": "syrbiogpt.session.project-recovery.v1",
            "recovery_id": "rec_test",
            "observer_revision": 8,
        }
    )
    monkeypatch.setattr(session_routes, "worker_gateway", fake_gateway)
    monkeypatch.setattr(
        session_routes,
        "project_session_recovery_service",
        fake_recovery,
    )
    app = Flask(__name__)
    app.register_blueprint(session_routes.session_bp)
    client = app.test_client()

    missing = client.post("/api/session/project/resume", json={})
    response = client.post(
        "/api/session/project/resume",
        json={
            "project_path": "/project",
            "execution_session_id": "exec_preferred",
        },
    )

    assert missing.status_code == 400
    assert response.status_code == 200
    assert response.get_json()["data"]["recovery_id"] == "rec_test"
    assert calls["build"] == (
        "/project",
        {
            "project_id": "prj_resume",
            "preferred_execution_session_id": "exec_preferred",
        },
    )


def test_project_session_resume_confirm_route(monkeypatch):
    calls = {}
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_resume")
    )

    def confirm(project_path, payload, **kwargs):
        calls["confirm"] = (project_path, payload, kwargs)
        return {
            "schema": "syrbiogpt.session.project-recovery-dispatch.v1",
            "dispatch_id": "dispatch-1",
            "reused_authorization": False,
        }

    monkeypatch.setattr(session_routes, "worker_gateway", fake_gateway)
    monkeypatch.setattr(
        session_routes,
        "project_session_recovery_service",
        SimpleNamespace(confirm_and_dispatch=confirm),
    )
    app = Flask(__name__)
    app.register_blueprint(session_routes.session_bp)
    client = app.test_client()
    payload = {
        "project_path": "/project",
        "recovery_id": "rec_1",
        "authorization_id": "raz_1",
    }

    response = client.post("/api/session/project/resume/confirm", json=payload)

    assert response.status_code == 200
    assert response.get_json()["data"]["dispatch_id"] == "dispatch-1"
    assert calls["confirm"] == (
        "/project",
        payload,
        {"project_id": "prj_resume"},
    )


def test_project_session_resume_confirm_returns_refreshed_context_on_conflict(
    monkeypatch,
):
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_resume")
    )

    def conflict(*_args, **_kwargs):
        raise ProjectRecoveryConflictError(
            [{"field": "observer_revision", "expected": 7, "actual": 8}],
            {"recovery_id": "rec_fresh", "observer_revision": 9},
        )

    monkeypatch.setattr(session_routes, "worker_gateway", fake_gateway)
    monkeypatch.setattr(
        session_routes,
        "project_session_recovery_service",
        SimpleNamespace(confirm_and_dispatch=conflict),
    )
    app = Flask(__name__)
    app.register_blueprint(session_routes.session_bp)
    client = app.test_client()

    response = client.post(
        "/api/session/project/resume/confirm",
        json={"project_path": "/project"},
    )

    assert response.status_code == 409
    body = response.get_json()
    assert body["data"]["current_recovery"]["recovery_id"] == "rec_fresh"
    assert body["data"]["conflicts"][0]["field"] == "observer_revision"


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
