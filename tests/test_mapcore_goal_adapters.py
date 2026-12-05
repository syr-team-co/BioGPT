from types import SimpleNamespace

import pytest
from flask import Flask
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from test_mapcore_goals import completion, reviewed_output, update
from test_mapcore_planning_adapters import files
from test_mapcore_planning_adapters import live as live_fixture
from test_mapcore_store import store as mapcore_store_fixture

from backend.routes import observer_routes as routes
from backend.services.mapcore import binding
from backend.services.mapcore import schema as db
from backend.services.mapcore.goal_commands import GoalCommands
from backend.services.observer.user_action_capability import ObserverUserActionCapabilityManager
from backend.services.session.project_goal_tool_service import project_goals

store = mapcore_store_fixture
live = live_fixture
HEADERS = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def api(live, monkeypatch):
    root, commands = live

    def forbidden(*args, **kwargs):
        raise AssertionError("MapCore goal endpoint used legacy state/files")

    monkeypatch.setattr(
        routes,
        "worker_gateway",
        SimpleNamespace(store=SimpleNamespace(ensure_project_id=forbidden)),
    )
    monkeypatch.setattr(
        routes,
        "observer_engine",
        SimpleNamespace(
            state=forbidden,
            set_project_map=forbidden,
            accept_project_map_milestone=forbidden,
            reject_project_map_milestone=forbidden,
        ),
    )
    monkeypatch.setattr(
        routes, "observer_user_action_capabilities", ObserverUserActionCapabilityManager()
    )
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(routes.observer_bp)
    return app.test_client(), root, commands, GoalCommands(commands.store, "p1")


def get(api, scope="robin"):
    client, root, _, _ = api
    return client.get(
        "/api/observer/project-map",
        query_string={"project_path": root, "specialist_instance_id": scope},
    )


def pending(api):
    _, _, commands, goals = api
    update(goals)
    reviewed_output(commands)
    completion(goals)
    response = get(api)
    assert response.status_code == 200
    data = response.json["data"]
    aim = data["project_map"]["milestones"][0]
    return (
        aim["milestone_id"],
        data["project_map"]["map_version"],
        data["review_capabilities"][aim["milestone_id"]]["actions"],
    )


def test_read_and_edit_existing_http_contract_are_sql_only(api):
    client, root, commands, goals = api
    before = files(root)
    response = get(api)
    assert response.status_code == 200 and response.json["data"]["authority"] == "mapcore"
    payload = {
        "project_path": root,
        "specialist_instance_id": "robin",
        "expected_map_version": 0,
        "actor_id": "forged-user",
        "project_map": {
            "direction": "Describe samples",
            "milestones": [{"title": "Review inputs"}],
        },
    }
    assert client.put("/api/observer/project-map", json=payload).status_code == 403
    result = client.put("/api/observer/project-map", json=payload, headers=HEADERS)
    assert result.status_code == 200
    assert client.put("/api/observer/project-map", json=payload, headers=HEADERS).status_code == 200
    assert goals.view("robin")["map_version"] == 1
    assert result.headers["Cache-Control"] == "no-store"
    event = next(
        e for e in commands.store.changes_since("p1")["events"] if e["event_type"] == "aim.updated"
    )
    assert event["actor_type"] == "human" and event["actor_id"].startswith("user-session:")
    assert event["actor_id"] != "forged-user"
    with commands.store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None
    assert files(root) == before


def test_browser_acceptance_requires_current_single_use_capability(api):
    client, root, commands, goals = api
    aim, version, capabilities = pending(api)
    payload = {
        "project_path": root,
        "specialist_instance_id": "robin",
        "expected_map_version": version,
        "actor_id": "fake-admin",
    }
    path = f"/api/observer/project-map/milestones/{aim}/accept"
    assert client.post(path, json=payload, headers=HEADERS).status_code == 403
    cap = capabilities["accept"]
    headers = {**HEADERS, cap["header_name"]: cap["token"]}
    result = client.post(path, json=payload, headers=headers)
    assert (
        result.status_code == 200
        and result.json["data"]["project_map"]["milestones"][0]["status"] == "completed"
    )
    assert client.post(path, json=payload, headers=headers).status_code == 403
    claim = goals.view("robin")["milestones"][0]
    assert claim["completion_review"]["reviewed_by"].startswith("user-session:")
    assert cap["token"] not in str(commands.store.changes_since("p1"))
    assert cap["token"] not in str(commands.store.lowres("p1", specialist_id="robin"))


@pytest.mark.parametrize("wrong", ["version", "scope", "action", "origin"])
def test_browser_capability_cannot_be_used_for_another_review(api, wrong):
    client, root, _, goals = api
    aim, version, capabilities = pending(api)
    payload = {
        "project_path": root,
        "specialist_instance_id": "robin",
        "expected_map_version": version,
    }
    headers = {**HEADERS, capabilities["accept"]["header_name"]: capabilities["accept"]["token"]}
    action = "accept"
    if wrong == "version":
        payload["expected_map_version"] += 1
    elif wrong == "scope":
        payload["specialist_instance_id"] = "someone-else"
    elif wrong == "action":
        action = "reject"
    else:
        headers["Origin"] = "https://untrusted.invalid"
    assert (
        client.post(
            f"/api/observer/project-map/milestones/{aim}/{action}", json=payload, headers=headers
        ).status_code
        == 403
    )
    assert goals.view("robin")["counts"]["completed"] == 0


def test_capability_does_not_override_optimistic_map_version(api):
    client, root, _, goals = api
    aim, version, capabilities = pending(api)
    update(goals, aims=[{"title": "Additional analysis"}], request="another-turn")
    cap = capabilities["accept"]
    response = client.post(
        f"/api/observer/project-map/milestones/{aim}/accept",
        json={
            "project_path": root,
            "specialist_instance_id": "robin",
            "expected_map_version": version,
        },
        headers={**HEADERS, cap["header_name"]: cap["token"]},
    )
    assert response.status_code == 409
    assert goals.view("robin")["counts"]["completed"] == 0


def test_database_outage_is_sanitized_and_never_falls_back(api, monkeypatch):
    _, root, _, _ = api
    before = files(root)

    def unavailable():
        raise OperationalError("private sql", {}, Exception("secret DSN"))

    monkeypatch.setattr(binding, "configured_store", unavailable)
    response = get(api)
    assert response.status_code == 503
    assert "secret" not in response.get_data(
        as_text=True
    ) and "private sql" not in response.get_data(as_text=True)
    assert files(root) == before


def test_tool_can_append_and_request_completion_but_cannot_accept(live):
    root, commands = live
    args = dict(project_path=root, specialist_instance_id="robin", chat_session_id="chat-robin")
    before = files(root)
    result = project_goals(
        **args,
        request_id="initial",
        operation="update",
        expected_map_version=0,
        direction="Inspect samples",
        milestones=[{"title": "Inspect inputs"}],
    )
    assert result["ok"] and result["map_version"] == 1
    current = project_goals(**args, request_id="read", operation="get")
    reviewed_output(commands)
    receipt = project_goals(
        **args,
        request_id="claim",
        operation="request_completion",
        expected_map_version=1,
        aim_id=current["milestones"][0]["milestone_id"],
        artifact_ids=["verified"],
        conclusion="Inventory checks all samples",
    )
    assert receipt["status"] == "awaiting_user_acceptance"
    brief = project_goals(**args, request_id="outline", operation="get")
    assert brief["map_version"] == 2 and brief["aim_total"] == 1
    assert brief["milestones"][0]["status"] == "awaiting_user_acceptance"
    assert "evidence_refs" not in str(brief) and "Inventory checks all samples" not in str(brief)
    with pytest.raises(ValueError, match="never human acceptance"):
        project_goals(**args, request_id="fake-accept", operation="accept")
    with pytest.raises(ValueError, match="identities"):
        project_goals(**{**args, "chat_session_id": ""}, request_id="fake-session", operation="get")
    assert files(root) == before


def test_tool_cannot_treat_unmarked_project_as_mapcore(tmp_path):
    with pytest.raises(ValueError, match="binding"):
        project_goals(
            str(tmp_path),
            specialist_instance_id="robin",
            chat_session_id="chat1",
            request_id="read",
            operation="get",
        )
