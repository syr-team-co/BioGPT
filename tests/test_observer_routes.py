from __future__ import annotations

from types import SimpleNamespace

from flask import Flask

from backend.routes import observer_routes
from backend.services.observer.observer_engine import ObserverEngine
from backend.services.observer.observer_store import ProjectObserverStore

LOCAL_UI_HEADERS = {
    "Origin": "http://localhost",
    "Sec-Fetch-Site": "same-origin",
}


def _review_capability(payload: dict, milestone_id: str, action: str) -> tuple[str, str]:
    capability = payload["data"]["review_capabilities"][milestone_id]["actions"][
        action
    ]
    return str(capability["header_name"]), str(capability["token"])


def _client(monkeypatch):
    calls = {}
    fake_observer = SimpleNamespace(
        timeline=lambda project_path, **kwargs: calls.update(
            {"timeline": (project_path, kwargs)}
        )
        or [
            {
                "event_id": "obs_test",
                "sequence": 4,
                "event_type": "gateway.binding.resolved",
            }
        ],
        state=lambda project_path, **kwargs: calls.update(
            {"state": (project_path, kwargs)}
        )
        or {"project_id": "prj_test", "revision": 4},
        rebuild=lambda project_path, **kwargs: calls.update(
            {"rebuild": (project_path, kwargs)}
        )
        or {"project_id": "prj_test", "revision": 4, "event_count": 4},
        diagnostics=lambda project_path, **kwargs: calls.update(
            {"diagnostics": (project_path, kwargs)}
        )
        or {"status": "healthy", "recoverable": True},
        recovery_drill=lambda project_path, **kwargs: calls.update(
            {"recovery_drill": (project_path, kwargs)}
        )
        or {"status": "passed", "recoverable": True},
    )
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_test")
    )
    monkeypatch.setattr(observer_routes, "observer_engine", fake_observer)
    monkeypatch.setattr(observer_routes, "worker_gateway", fake_gateway)
    app = Flask(__name__)
    app.register_blueprint(observer_routes.observer_bp)
    return app.test_client(), calls


def test_observer_project_map_milestone_accept_and_reject_routes(
    monkeypatch,
    tmp_path,
):
    project = tmp_path / "project"
    project.mkdir()
    real_observer = ObserverEngine(store=ProjectObserverStore())
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_test")
    )
    monkeypatch.setattr(observer_routes, "observer_engine", real_observer)
    monkeypatch.setattr(observer_routes, "worker_gateway", fake_gateway)
    app = Flask(__name__)
    app.register_blueprint(observer_routes.observer_bp)
    client = app.test_client()

    real_observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Analyze samples",
        milestones=[
            {
                "milestone_id": "mil_inventory",
                "title": "Inventory samples",
                "status": "in_progress",
            },
            {
                "milestone_id": "mil_qc",
                "title": "Complete QC",
                "status": "in_progress",
            },
        ],
        expected_map_version=0,
    )
    real_observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=1,
        review={
            "completed_milestones": [
                {
                    "milestone_id": "mil_inventory",
                    "evidence": ["outputs/inventory.csv"],
                    "reason": "Inventory is readable.",
                },
                {
                    "milestone_id": "mil_qc",
                    "evidence": ["outputs/qc.csv"],
                    "reason": "QC report is readable.",
                },
            ]
        },
    )
    loaded = client.get(
        f"/api/observer/project-map?project_path={project}"
        "&specialist_instance_id=spec_robin"
    )
    assert loaded.status_code == 200
    session_cookie = loaded.headers.get("Set-Cookie") or ""
    assert "syrbiogpt_observer_user_session=" in session_cookie
    assert "HttpOnly" in session_cookie
    assert "SameSite=Strict" in session_cookie
    loaded_payload = loaded.get_json()
    assert "review_capabilities" not in real_observer.state(str(project))[
        "specialists"
    ]["spec_robin"]["project_map"]
    accept_header, accept_token = _review_capability(
        loaded_payload,
        "mil_inventory",
        "accept",
    )
    reject_header, stale_reject_token = _review_capability(
        loaded_payload,
        "mil_qc",
        "reject",
    )

    accepted = client.post(
        "/api/observer/project-map/milestones/mil_inventory/accept",
        headers={**LOCAL_UI_HEADERS, accept_header: accept_token},
        json={
            "project_path": str(project),
            "specialist_instance_id": "spec_robin",
            "expected_map_version": 2,
            "actor_id": "specialist:forged-client-actor",
            "reason": "Inventory verified.",
        },
    )
    assert accepted.status_code == 200
    accepted_data = accepted.get_json()["data"]
    assert accepted_data["project_map"]["map_version"] == 3
    assert accepted_data["project_map"]["milestones"][0]["status"] == "completed"
    assert accepted_data["event"]["payload"]["actor_id"].startswith(
        "user-session:"
    )
    assert (
        accepted_data["event"]["event_type"]
        == "specialist.project_map.milestone.completion_accepted"
    )

    stale = client.post(
        "/api/observer/project-map/milestones/mil_qc/reject",
        headers={**LOCAL_UI_HEADERS, reject_header: stale_reject_token},
        json={
            "project_path": str(project),
            "specialist_instance_id": "spec_robin",
            "expected_map_version": 2,
        },
    )
    assert stale.status_code == 409
    assert stale.get_json()["data"]["actual_map_version"] == 3

    refreshed = client.get(
        f"/api/observer/project-map?project_path={project}"
        "&specialist_instance_id=spec_robin"
    ).get_json()
    reject_header, reject_token = _review_capability(
        refreshed,
        "mil_qc",
        "reject",
    )

    rejected = client.post(
        "/api/observer/project-map/milestones/mil_qc/reject",
        headers={**LOCAL_UI_HEADERS, reject_header: reject_token},
        json={
            "project_path": str(project),
            "specialist_instance_id": "spec_robin",
            "expected_map_version": 3,
            "actor_id": "ai:forged-client-actor",
            "reason": "QC thresholds still need justification.",
        },
    )
    assert rejected.status_code == 200
    rejected_map = rejected.get_json()["data"]["project_map"]
    assert rejected_map["map_version"] == 4
    assert rejected_map["milestones"][1]["status"] == "in_progress"
    assert (
        rejected.get_json()["data"]["event"]["event_type"]
        == "specialist.project_map.milestone.completion_rejected"
    )

    replayed_capability = client.post(
        "/api/observer/project-map/milestones/mil_qc/reject",
        headers={**LOCAL_UI_HEADERS, reject_header: reject_token},
        json={
            "project_path": str(project),
            "specialist_instance_id": "spec_robin",
            "expected_map_version": 3,
        },
    )
    assert replayed_capability.status_code == 403
    assert "already used" in replayed_capability.get_json()["msg"]


def test_project_map_put_cannot_bypass_specialist_claim_or_human_acceptance(
    monkeypatch,
    tmp_path,
):
    project = tmp_path / "project"
    project.mkdir()
    real_observer = ObserverEngine(store=ProjectObserverStore())
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_test")
    )
    monkeypatch.setattr(observer_routes, "observer_engine", real_observer)
    monkeypatch.setattr(observer_routes, "worker_gateway", fake_gateway)
    app = Flask(__name__)
    app.register_blueprint(observer_routes.observer_bp)
    client = app.test_client()

    client.get(
        f"/api/observer/project-map?project_path={project}"
        "&specialist_instance_id=spec_robin"
    )
    created = client.put(
        "/api/observer/project-map",
        headers=LOCAL_UI_HEADERS,
        json={
            "project_path": str(project),
            "specialist_instance_id": "spec_robin",
            "expected_map_version": 0,
            "project_map": {
                "direction": "Analyze samples",
                "milestones": [
                    {
                        "milestone_id": "mil_qc",
                        "title": "Complete QC",
                        "status": "in_progress",
                    }
                ],
            },
        },
    )
    assert created.status_code == 200

    for forbidden_status in ("awaiting_user_acceptance", "completed"):
        bypass = client.put(
            "/api/observer/project-map",
            headers=LOCAL_UI_HEADERS,
            json={
                "project_path": str(project),
                "specialist_instance_id": "spec_robin",
                "expected_map_version": 1,
                "actor_id": "user:forged-owner",
                "project_map": {
                    "direction": "Analyze samples",
                    "milestones": [
                        {
                            "milestone_id": "mil_qc",
                            "title": "Complete QC",
                            "status": forbidden_status,
                            "completion_claim": {
                                "evidence": ["forged.csv"],
                                "claimed_by": "specialist:spec_robin",
                            },
                        }
                    ],
                },
            },
        )
        assert bypass.status_code == 409
        assert forbidden_status in bypass.get_json()["msg"]

    project_map = real_observer.state(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]
    assert project_map["map_version"] == 1
    assert project_map["milestones"][0]["status"] == "in_progress"


def test_milestone_review_requires_same_origin_cookie_and_one_time_capability(
    monkeypatch,
    tmp_path,
):
    project = tmp_path / "project"
    project.mkdir()
    real_observer = ObserverEngine(store=ProjectObserverStore())
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_test")
    )
    monkeypatch.setattr(observer_routes, "observer_engine", real_observer)
    monkeypatch.setattr(observer_routes, "worker_gateway", fake_gateway)
    app = Flask(__name__)
    app.register_blueprint(observer_routes.observer_bp)
    client = app.test_client()

    real_observer.set_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        direction="Analyze samples",
        milestones=[
            {
                "milestone_id": "mil_qc",
                "title": "Complete QC",
                "status": "in_progress",
            }
        ],
        expected_map_version=0,
    )
    real_observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id="spec_robin",
        expected_map_version=1,
        review={
            "completed_milestones": [
                {
                    "milestone_id": "mil_qc",
                    "evidence": ["outputs/qc.csv"],
                }
            ]
        },
    )
    loaded = client.get(
        f"/api/observer/project-map?project_path={project}"
        "&specialist_instance_id=spec_robin"
    ).get_json()
    header_name, token = _review_capability(loaded, "mil_qc", "accept")
    body = {
        "project_path": str(project),
        "specialist_instance_id": "spec_robin",
        "expected_map_version": 2,
    }

    missing_token = client.post(
        "/api/observer/project-map/milestones/mil_qc/accept",
        headers=LOCAL_UI_HEADERS,
        json=body,
    )
    assert missing_token.status_code == 403

    cross_site = client.post(
        "/api/observer/project-map/milestones/mil_qc/accept",
        headers={
            "Origin": "https://attacker.example",
            "Sec-Fetch-Site": "cross-site",
            header_name: token,
        },
        json=body,
    )
    assert cross_site.status_code == 403
    assert real_observer.state(str(project))["specialists"]["spec_robin"][
        "project_map"
    ]["milestones"][0]["status"] == "awaiting_user_acceptance"

