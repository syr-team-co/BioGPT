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


def test_observer_health_timeline_state_and_rebuild(monkeypatch):
    client, calls = _client(monkeypatch)

    health = client.get("/api/observer/health")
    timeline = client.get(
        "/api/observer/timeline"
        "?project_path=/project&limit=20&after_sequence=2"
        "&event_type=gateway.message.accepted,gateway.binding.resolved"
        "&session_id=gws_test&conversation_id=aichat:7"
    )
    state = client.get("/api/observer/state?project_path=/project")
    rebuild = client.post("/api/observer/rebuild", json={"project_path": "/project"})
    diagnostics = client.get("/api/observer/diagnostics?project_path=/project")
    drill = client.post(
        "/api/observer/recovery-drill",
        json={"project_path": "/project"},
    )

    assert health.status_code == 200
    assert health.get_json()["data"]["projection"] == "replayable"
    assert health.get_json()["data"]["risk_governance"] == "ready"
    assert health.get_json()["data"]["project_stream"] == "ready"
    assert health.get_json()["data"]["integrity_diagnostics"] == "ready"
    assert timeline.status_code == 200
    assert timeline.get_json()["data"]["next_after_sequence"] == 4
    assert calls["timeline"][1] == {
        "limit": 20,
        "after_sequence": 2,
        "event_types": [
            "gateway.message.accepted",
            "gateway.binding.resolved",
        ],
        "session_id": "gws_test",
        "conversation_id": "aichat:7",
    }
    assert state.get_json()["data"]["revision"] == 4
    assert calls["state"][1]["project_id"] == "prj_test"
    assert rebuild.get_json()["data"]["event_count"] == 4
    assert calls["rebuild"][1]["project_id"] == "prj_test"
    assert diagnostics.get_json()["data"]["status"] == "healthy"
    assert calls["diagnostics"][1]["project_id"] == "prj_test"
    assert drill.get_json()["data"]["status"] == "passed"
    assert calls["recovery_drill"][1] == {
        "project_id": "prj_test",
        "repair_projection": False,
    }


def test_observer_routes_require_project_path(monkeypatch):
    client, _calls = _client(monkeypatch)

    assert client.get("/api/observer/timeline").status_code == 400
    assert client.get("/api/observer/state").status_code == 400
    assert client.get("/api/observer/project/digest").status_code == 400
    assert client.get("/api/observer/project-map").status_code == 400
    assert (
        client.post("/api/observer/project-map/milestones/mil_x/accept", json={})
        .status_code
        == 400
    )
    assert client.get("/api/observer/project/snapshot").status_code == 400
    assert client.get("/api/observer/project/stream").status_code == 400
    assert client.get("/api/observer/diagnostics").status_code == 400
    assert client.post("/api/observer/recovery-drill", json={}).status_code == 400
    assert client.post("/api/observer/rebuild", json={}).status_code == 400


def test_observer_recovery_drill_requires_explicit_repair_confirmation(monkeypatch):
    client, calls = _client(monkeypatch)

    missing_confirmation = client.post(
        "/api/observer/recovery-drill",
        json={"project_path": "/project", "repair_projection": True},
    )
    confirmed = client.post(
        "/api/observer/recovery-drill",
        json={
            "project_path": "/project",
            "repair_projection": True,
            "confirm_repair": True,
        },
    )

    assert missing_confirmation.status_code == 400
    assert confirmed.status_code == 200
    assert calls["recovery_drill"][1]["repair_projection"] is True


def test_observer_diagnostics_and_recovery_routes_use_real_ledger(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    real_observer = ObserverEngine(store=ProjectObserverStore())
    project_id = real_observer.project_id_for_path(str(project))
    fake_gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: project_id)
    )
    monkeypatch.setattr(observer_routes, "observer_engine", real_observer)
    monkeypatch.setattr(observer_routes, "worker_gateway", fake_gateway)
    app = Flask(__name__)
    app.register_blueprint(observer_routes.observer_bp)
    client = app.test_client()
    real_observer.propose_task(
        str(project),
        {"task_id": "task_diagnostics", "title": "Audit Observer"},
    )

    diagnostics = client.get(
        f"/api/observer/diagnostics?project_path={project}"
    )
    drill = client.post(
        "/api/observer/recovery-drill",
        json={"project_path": str(project)},
    )

    assert diagnostics.status_code == 200
    assert diagnostics.get_json()["data"]["status"] == "healthy"
    assert diagnostics.get_json()["data"]["ingress_coverage"]["task"] is True
    assert drill.status_code == 200
    assert drill.get_json()["data"]["status"] == "passed"


def test_observer_task_project_and_decision_routes(monkeypatch, tmp_path):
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

    proposed = client.post(
        "/api/observer/tasks",
        json={
            "project_path": str(project),
            "task": {
                "task_id": "task_api",
                "title": "API task",
                "confirmation_required": True,
            },
        },
    )
    assert proposed.status_code == 201
    assert proposed.get_json()["data"]["task"]["status"] == "awaiting_confirmation"

    confirmed = client.post(
        "/api/observer/tasks/task_api/confirm",
        json={
            "project_path": str(project),
            "expected_task_version": 1,
            "reason": "approved",
        },
    )
    assert confirmed.status_code == 200
    assert confirmed.get_json()["data"]["task"]["status"] == "ready"

    stale = client.post(
        "/api/observer/tasks/task_api/transition",
        json={
            "project_path": str(project),
            "expected_task_version": 1,
            "status": "queued",
        },
    )
    assert stale.status_code == 409
    assert stale.get_json()["data"]["actual_task_version"] == 2

    decision = client.post(
        "/api/observer/decisions",
        json={
            "project_path": str(project),
            "decision_type": "method",
            "summary": "Use deterministic projection",
            "task_id": "task_api",
        },
    )
    assert decision.status_code == 201
    tasks = client.get(f"/api/observer/tasks?project_path={project}")
    project_state = client.get(f"/api/observer/project?project_path={project}")
    decisions = client.get(f"/api/observer/decisions?project_path={project}")
    assert tasks.get_json()["data"]["count"] == 1
    assert project_state.get_json()["data"]["task_status_counts"] == {"ready": 1}
    assert decisions.get_json()["data"]["count"] == 1

    objective = client.post(
        "/api/observer/project/objective",
        json={
            "project_path": str(project),
            "objective": "Maintain a durable complex project",
            "constraints": ["Keep an audit trail"],
            "confirmed": True,
        },
    )
    assert objective.status_code == 200
    assert objective.get_json()["data"]["project"]["objective_status"] == "confirmed"

    empty_map = client.get(f"/api/observer/project-map?project_path={project}")
    assert empty_map.status_code == 200
    assert empty_map.get_json()["data"]["project_map"]["direction"] == (
        "Maintain a durable complex project"
    )

    updated_map = client.put(
        "/api/observer/project-map",
        headers=LOCAL_UI_HEADERS,
        json={
            "project_path": str(project),
            "expected_map_version": 0,
            "actor_id": "specialist:forged-client-actor",
            "project_map": {
                "direction": "Deliver the durable project",
                "phase": "Planning",
                "milestones": [
                    {"title": "Confirm scope", "status": "in_progress"},
                    {"title": "Run analysis", "status": "pending"},
                ],
                "current_task": "Run analysis",
                "next_step": "Review evidence",
            },
        },
    )
    assert updated_map.status_code == 200
    assert updated_map.get_json()["data"]["project_map"]["map_version"] == 1
    assert updated_map.get_json()["data"]["event"]["payload"][
        "actor_id"
    ].startswith("user-session:")

    stale_map = client.put(
        "/api/observer/project-map",
        headers=LOCAL_UI_HEADERS,
        json={
            "project_path": str(project),
            "expected_map_version": 0,
            "project_map": {"direction": "Stale direction"},
        },
    )
    assert stale_map.status_code == 409
    assert stale_map.get_json()["data"]["actual_map_version"] == 1

    robin_map = client.put(
        "/api/observer/project-map",
        headers=LOCAL_UI_HEADERS,
        json={
            "project_path": str(project),
            "specialist_instance_id": "spec_robin",
            "expected_map_version": 0,
            "project_map": {
                "direction": "Prepare the Seurat analysis",
                "current_task": "Confirm sample groups",
            },
        },
    )
    assert robin_map.status_code == 200
    assert robin_map.get_json()["data"]["specialist_instance_id"] == "spec_robin"
    assert robin_map.get_json()["data"]["project_map"]["map_version"] == 1

    jimmy_map = client.get(
        f"/api/observer/project-map?project_path={project}"
        "&specialist_instance_id=spec_jimmy"
    )
    assert jimmy_map.status_code == 200
    assert jimmy_map.get_json()["data"]["project_map"]["map_version"] == 0
    assert jimmy_map.get_json()["data"]["project_map"]["direction"] == ""

    resume_pack = client.get(f"/api/observer/resume-pack?project_path={project}")
    assert resume_pack.status_code == 200
    assert resume_pack.get_json()["data"]["schema"] == "syrbiogpt.observer.resume-pack.v1"
    assert resume_pack.get_json()["data"]["recovery"]["state"] == "ready_to_dispatch"
    digest = client.get(f"/api/observer/project/digest?project_path={project}")
    assert digest.status_code == 200
    digest_data = digest.get_json()["data"]
    assert digest_data["schema"] == "syrbiogpt.observer.project-digest.v1"
    assert digest_data["generation"]["read_only"] is True
    assert digest_data["generation"]["automatic_dispatch"] is False
    assert digest_data == resume_pack.get_json()["data"]["project_digest"]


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


def test_observer_risk_governance_and_realtime_routes(monkeypatch, tmp_path):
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

    real_observer.set_project_objective(
        project_path=str(project),
        objective="Govern project risks without automatic execution",
        confirmed=True,
    )
    real_observer.propose_task(
        str(project),
        {
            "task_id": "task_route_risk",
            "specialist_instance_id": "spi_route_risk",
        },
    )
    real_observer.transition_task(
        str(project),
        "task_route_risk",
        status="blocked",
        reason="Owner approval is missing",
    )
    query = f"project_path={project}"
    digest = client.get(f"/api/observer/project/digest?{query}").get_json()["data"]
    risk = next(item for item in digest["risks"] if item["code"] == "task_blocked")

    reviewed = client.post(
        f"/api/observer/project/risks/{risk['risk_id']}/review",
        json={
            "project_path": str(project),
            "action": "acknowledge",
            "expected_review_version": 0,
            "actor_id": "owner",
        },
    )
    assert reviewed.status_code == 200
    reviewed_data = reviewed.get_json()["data"]
    assert reviewed_data["risk"]["status"] == "acknowledged"
    assert reviewed_data["project_digest"]["health"]["status"] == "blocked"
    assert reviewed_data["automatic_dispatch"] is False

    stale = client.post(
        f"/api/observer/project/risks/{risk['risk_id']}/review",
        json={
            "project_path": str(project),
            "action": "acknowledge",
            "expected_review_version": 0,
        },
    )
    assert stale.status_code == 409
    assert stale.get_json()["data"]["actual_review_version"] == 1

    escalated = client.post(
        f"/api/observer/project/risks/{risk['risk_id']}/escalate",
        json={
            "project_path": str(project),
            "reason": "A human owner must approve the external dependency",
            "assigned_to": "project_owner",
            "priority": "high",
            "escalation_id": "esc_route",
        },
    )
    assert escalated.status_code == 201
    assert escalated.get_json()["data"]["automatic_dispatch"] is False
    escalations = client.get(f"/api/observer/project/escalations?{query}")
    assert escalations.get_json()["data"]["escalations"][0]["status"] == "open"

    closed = client.post(
        "/api/observer/project/escalations/esc_route/close",
        json={
            "project_path": str(project),
            "expected_escalation_version": 1,
            "reason": "The owner reviewed it",
        },
    )
    assert closed.status_code == 200
    assert closed.get_json()["data"]["escalations"][0]["status"] == "closed"

    snapshot = client.get(f"/api/observer/project/snapshot?{query}")
    snapshot_data = snapshot.get_json()["data"]
    assert snapshot.status_code == 200
    assert snapshot_data["observer_revision"] == snapshot_data["project_digest"]["observer_revision"]

    stream = client.get(f"/api/observer/project/stream?{query}&once=1")
    body = stream.get_data(as_text=True)
    assert stream.status_code == 200
    assert stream.mimetype == "text/event-stream"
    assert "observer_snapshot" in body
    assert f"id: {snapshot_data['observer_revision']}" in body
