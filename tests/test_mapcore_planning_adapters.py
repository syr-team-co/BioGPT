"""Actual existing planning entry points must neither dual-write nor fall back."""

import json
from pathlib import Path

import pytest
from flask import Flask, request
from sqlalchemy import update
from test_mapcore_migration import seed, write
from test_mapcore_store import store as mapcore_store_fixture
from test_mapcore_task_commands import create, plan, propose

from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.files import task_bundle_service as bundles
from backend.services.mapcore import binding
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import MapCoreAuthorityError
from backend.services.mapcore.migration import inventory, stage_import
from backend.services.mapcore.task_commands import TaskCommands
from backend.services.session.project_task_tool_service import project_tasks
from backend.services.specialist import task_planning_service as planning

store = mapcore_store_fixture


@pytest.fixture
def live(store, tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / 'raw').mkdir(parents=True)
    (root / 'raw/input.csv').write_text('sample,value\na,1\n')
    marker = binding.marker_path(root)
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps({"schema": "mapcore.binding.v1", "authority": "mapcore", "project_id": "p1"})
    )
    with store.engine.begin() as conn:
        conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == "p1")
            .values(authority="mapcore", source_path=str(root.resolve()))
        )
    monkeypatch.setattr(binding, "configured_store", lambda: store)
    return str(root), TaskCommands(store, "p1")


def files(root):
    return {str(p): p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}


def client(root, monkeypatch):
    from backend.routes import task_bundle_routes as routes

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(routes.task_bundle_bp, url_prefix="/api/files/tasks")
    monkeypatch.setattr(
        routes,
        "_scope",
        lambda: (
            root,
            (
                request.args.to_dict()
                if request.method == "GET"
                else request.get_json(silent=True) or {}
            ),
        ),
    )
    return app.test_client()


def test_existing_tool_and_http_proposal_round_trip_no_legacy_writes(live, monkeypatch):
    root, commands = live
    receipt = create(commands)
    action_id = receipt["action_id"]
    before_files = files(root)
    before_seq = commands.store.project("p1")["head_seq"]
    context = project_tasks(
        root,
        scope_key="roster:r1",
        specialist_instance_id="robin",
        operation="read_plan",
        target_action_id=action_id,
    )
    assert context["worker"]["worker_name"] == "Robin"
    assert commands.store.project("p1")["head_seq"] == before_seq
    result = project_tasks(
        root,
        scope_key="roster:r1",
        specialist_instance_id="robin",
        chat_run_id="chat-run",
        operation="plan_change",
        target_action_id=action_id,
        expected_target_version=1,
        proposal={
            "change_summary": "Only change colours",
            "execution_strategy": "reuse",
            "plan": plan(title="ggsci"),
        },
    )
    api = client(root, monkeypatch)
    base = f"/api/files/tasks/{action_id}/planning/{result['planning_run_id']}"
    response = api.get(base)
    assert result['status'] == 'plan_saved' and result['execution_started'] is False
    assert response.status_code == 200 and not response.json["data"]["run"]["can_apply"]
    assert response.json['data']['draft']['status'] == 'applied'
    assert (
        api.get(f"/api/files/tasks/{action_id}").json["data"]["plan"]["title"] == "ggsci"
    )
    assert api.post(base + "/apply", json={}).status_code == 409  # already saved, never adopt twice
    assert api.delete(base, json={}).status_code == 409
    assert (
        sessions.get_execution_action(root, receipt["execution_session_id"], action_id)["title"]
        == "ggsci"
    )
    assert (
        sessions.build_execution_session_details(root, receipt["execution_session_id"])["authority"]
        == "mapcore"
    )
    assert files(root) == before_files


def test_cancel_and_stale_conflicts_are_http409_not500(live, monkeypatch):
    root, commands = live
    action_id = create(commands)["action_id"]
    draft = propose(commands, action_id)
    api = client(root, monkeypatch)
    url = f"/api/files/tasks/{action_id}/planning/{draft['planning_run_id']}"
    assert api.delete(url, json={}).status_code == 200
    assert api.delete(url, json={}).status_code == 200
    assert api.post(url + "/apply", json={}).status_code == 409
    assert planning.current(root, action_id)[1]["version"] == 1
    assert api.get("/api/files/tasks").json["data"]["tasks"][0]["action_id"] == action_id
    assert api.get("/api/files/tasks?scan=1").status_code == 409


def test_gateway_submit_uses_sql_and_returns_durable_receipt(live, monkeypatch):
    from backend.routes import worker_routes as routes

    root, commands = live

    def forbidden(*args, **kwargs):
        pytest.fail("SQL plan submission called legacy writer or Runtime")

    monkeypatch.setattr(routes, "_prepare_worker_execution_action", forbidden)
    monkeypatch.setattr(routes, "_project_execution_action_to_plan", forbidden)
    monkeypatch.setattr(routes, "dispatch_task", forbidden)
    monkeypatch.setattr(routes, "confirm_execution_action", forbidden)
    context = {
        "message_id": "message1",
        "binding_decision": {
            "specialist_instance_id": "robin",
            "worker_id": 1,
            "session_id": "chat1",
        },
    }
    args = dict(
        arguments={"plan": plan()},
        folder=root,
        worker_id=1,
        worker_type="analysis",
        worker_name="Robin",
        roster_entry_id="r1",
        specialist_instance_id="robin",
        gateway_context=context,
        chat_run_id="run1",
    )
    before = files(root)
    result = routes._submit_worker_plan(**args)
    assert result["ok"] and result["authority"] == "mapcore", result
    assert routes._submit_worker_plan(**args) == result
    summary = routes._submitted_worker_plan_session(root, [result], "robin")
    assert summary["current_action"]["action_id"] == result["action_id"]
    assert (
        routes._submit_worker_plan(**{**args, "arguments": {"plan": plan(title="changed")}})[
            "status"
        ]
        == "rejected"
    )
    assert (
        routes._submit_worker_plan(**{**args, "specialist_instance_id": "other"})["status"]
        == "rejected"
    )
    assert commands.store.list_entities("p1", entity_type="task")["items"][0]["owner_id"] == "robin"
    assert files(root) == before


def test_worker_proposal_tool_keeps_chat_identity_and_skips_legacy_projection(live, monkeypatch):
    from backend.routes import worker_routes as routes

    root, commands = live
    action_id = create(commands)["action_id"]

    def forbidden(*args, **kwargs):
        pytest.fail("SQL proposal must not update the old canvas JSON")

    monkeypatch.setattr(routes, "_project_execution_action_to_plan", forbidden)
    kwargs = dict(
        tool_name="project_tasks",
        tool_args={
            "operation": "plan_change",
            "target_action_id": action_id,
            "expected_target_version": 1,
            "proposal": {
                "change_summary": "Change colours",
                "execution_strategy": "reuse",
                "plan": plan(title="ggsci"),
            },
        },
        current_folder=root,
        worker_type="analysis",
        worker_name="Robin",
        worker_id=1,
        roster_entry_id="r1",
        specialist_instance_id="robin",
        chat_run_id="chat-run",
        gateway_context={"binding_decision": {"session_id": "chat-session"}},
    )
    result = routes._execute_worker_tool(**kwargs)
    assert result["ok"] and result["authority"] == "mapcore"
    events = commands.store.changes_since("p1")["events"]
    saved = next(e for e in events if e["event_type"] == "task.proposal_saved")
    assert saved["source_chat_session_id"] == "chat-session" and saved["execution_run_id"] == ""
    kwargs["tool_args"]["proposal"]["plan"]["title"] = "different"
    rejected = routes._execute_worker_tool(**kwargs)
    assert not rejected["ok"] and rejected["status"] == "rejected"


def test_unported_runtime_file_and_legacy_writes_are_fenced(live):
    from backend.services.biolab.workspace.workspace_bundle_service import save_plan_json
    from backend.services.observer.observer_store import ProjectObserverStore

    root, commands = live
    receipt = create(commands)
    before = files(root)
    path = Path(root) / ".biolab/task_bundles/x/state.json"
    operations = [
        lambda: bundles.write_json(path, {"fake": True}),
        lambda: bundles.read_json(path),
        lambda: sessions._write_json_atomic(str(path), {}),
        lambda: sessions._read_json(str(path), {}),
        lambda: bundles.save_plan(root, receipt["action_id"], plan(), 1),
        lambda: sessions.confirm_execution_action(
            root, receipt["execution_session_id"], receipt["action_id"], expected_action_version=1
        ),
        lambda: save_plan_json(root, {"nodes": []}),
        lambda: project_tasks(
            root, scope_key="roster:r1", specialist_instance_id="robin", operation="merge"
        ),
    ]
    for operation in operations:
        with pytest.raises(MapCoreAuthorityError):
            operation()
    with pytest.raises(MapCoreAuthorityError), ProjectObserverStore._write_guard(root):
        pytest.fail("Legacy Observer lock should not be acquired")
    assert files(root) == before


@pytest.mark.parametrize("damage", ["invalid_json", "staged", "different_root", "database_down"])
def test_broken_binding_fails_closed_instead_of_reading_old_task(live, monkeypatch, damage):
    root, commands = live
    receipt = create(commands)
    if damage == "invalid_json":
        binding.marker_path(root).write_text("not json")
    elif damage == "database_down":
        from sqlalchemy.exc import OperationalError

        def down():
            raise OperationalError("password=hidden", {}, Exception("unavailable"))

        monkeypatch.setattr(binding, "configured_store", down)
    else:
        with commands.store.engine.begin() as conn:
            conn.execute(
                update(db.projects)
                .where(db.projects.c.project_id == "p1")
                .values(
                    **(
                        {"authority": "staged"}
                        if damage == "staged"
                        else {"source_path": str(Path(root).parent)}
                    )
                )
            )
    with pytest.raises(MapCoreAuthorityError, match="fallback is disabled") as error:
        planning.current(root, receipt["action_id"])
    assert "password" not in str(error.value)


def test_unmarked_projects_do_not_open_database(tmp_path, monkeypatch):
    def forbidden():
        pytest.fail("Unmarked projects must not open PostgreSQL")

    monkeypatch.setattr(binding, "configured_store", forbidden)
    assert binding.resolve(tmp_path) is None
    path = tmp_path / ".biolab/task_bundles/a/state.json"
    bundles.write_json(path, {"action_id": "a"})
    assert bundles.read_json(path) == {"action_id": "a"}


def test_migration_reserves_deleted_task_numbers_and_preserves_sources(store, tmp_path):
    root = tmp_path / "legacy"
    seed(root)
    write(root, "task_sequence.json", {"next_number": 29})
    before = files(root)
    staged = stage_import(store, inventory(str(root)))
    assert staged["next_task_number"] == 29
    with store.engine.begin() as conn:
        conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == "legacy")
            .values(authority="mapcore")
        )
    assert create(TaskCommands(store, "legacy"), inputs=[])["task_no"] == "T029"
    assert files(root) == before


def test_imported_task_can_change_using_sql_snapshots_only(store, tmp_path, monkeypatch):
    from backend.services.mapcore.events import Actor

    root = tmp_path / "legacy"
    seed(root)
    original = plan(title="Report", expected_outputs=["outputs/T011/report.md"])
    task = {
        **original,
        "action_id": "a1",
        "task_no": "T011",
        "status": "completed",
        "version": 3,
        "plan_version": 1,
        "delivery_version": 1,
        "output_dir": "outputs/T011",
        "execution_run_id": "run1",
        "output_files": ["outputs/T011/report.md"],
    }
    write(
        root,
        "sessions/execution/exec1/session.json",
        {
            "session_id": "exec1",
            "specialist_instance_id": "robin",
            "worker_id": 1,
            "worker_type": "analysis",
            "actions": [task],
            "current_action": task,
        },
    )
    write(
        root,
        "task_bundles/a1/state.json",
        {
            "action_id": "a1",
            "task_no": "T011",
            "root_dir": "outputs/T011",
            "plan_version": 1,
            "session_id": "exec1",
            "specialist_instance_id": "robin",
            "plan": original,
        },
    )
    stage_import(store, inventory(str(root)))
    contract = store.get_entity("legacy", "execution_contract", "a1:run1")
    before = files(root)
    with store.engine.begin() as conn:
        conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == "legacy")
            .values(authority="mapcore")
        )
    commands = TaskCommands(store, "legacy")

    def forbidden(*args, **kwargs):
        pytest.fail("An imported SQL task must not read its legacy source")

    monkeypatch.setattr(bundles, "read_json", forbidden)
    monkeypatch.setattr(sessions, "get_execution_session", forbidden)
    assert commands.current("a1")[1]["status"] == "completed"
    draft = propose(commands, "a1", title="Recolour")
    commands.adopt("a1", draft["planning_run_id"], actor=Actor("human", "user"), request_id="adopt")
    assert commands.current("a1")[1]["delivery_version"] == 2
    assert store.get_entity("legacy", "execution_contract", "a1:run1") == contract
    assert files(root) == before
