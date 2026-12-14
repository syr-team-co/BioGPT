from pathlib import Path
from flask import Flask
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create

from backend.routes import worker_routes
from backend.routes.mapcore_live_adapter import install
from backend.routes.project_chat_file_routes import project_chat_files_bp
from backend.routes.task_bundle_routes import task_bundle_bp
from backend.services.mapcore.binding import resolve


def client(live, monkeypatch):
    root, _ = live
    monkeypatch.setattr(worker_routes, "_normalize_execution_session_folder", lambda p: root)
    from backend.routes import file_routes

    monkeypatch.setattr(file_routes, "_project_tree_target", lambda p: (Path(root), Path(root)))
    app = Flask(__name__)
    app.register_blueprint(worker_routes.worker_bp)
    app.register_blueprint(project_chat_files_bp)
    app.register_blueprint(task_bundle_bp)
    app.add_url_rule(
        "/api/biolab/init_context_stream",
        "biomanager.init_context_stream",
        lambda: (_ for _ in ()).throw(AssertionError("Legacy tree scan ran")),
    )
    install(app)
    return app.test_client()


def test_native_workspace_open_does_not_scan_or_write_legacy_profile(live, monkeypatch):
    root, _ = live
    bound = resolve(root)
    before = bound.store.project(bound.project_id)["head_seq"]
    response = client(live, monkeypatch).get(
        "/api/biolab/init_context_stream", query_string={"folder": root}
    )
    assert response.status_code == 200 and response.mimetype == "text/event-stream"
    assert '"type": "done"' in response.text
    assert bound.store.project(bound.project_id)["head_seq"] == before
    assert not (Path(root) / ".biolab/profile.md").exists()


def test_ui_action_poll_resolves_roster_without_session_id(live, monkeypatch):
    root, commands = live
    aid = create(commands)["action_id"]
    api = client(live, monkeypatch)
    query = {"folder": root, "worker_id": 1, "roster_entry_id": "r1"}
    response = api.get("/api/worker/execution-session/actions", query_string=query)
    assert response.status_code == 200, response.json
    session = response.json["data"]["execution_session"]
    assert session["current_action"]["action_id"] == aid
    explicit = api.get(
        "/api/worker/execution-session/actions",
        query_string={**query, "execution_session_id": session["session_id"]},
    )
    assert explicit.json["data"]["execution_session"]["session_id"] == session["session_id"]
    wrong = api.get(
        "/api/worker/execution-session/actions",
        query_string={
            **query,
            "execution_session_id": session["session_id"],
            "roster_entry_id": "other",
        },
    )
    assert wrong.status_code == 409


def test_selected_poll_returns_one_exact_card_and_checks_roster(live, monkeypatch):
    root, commands = live
    ids = [create(commands, f"task-{i}")["action_id"] for i in range(3)]
    api = client(live, monkeypatch)
    url = "/api/worker/execution-session/actions"
    query = {"folder": root, "worker_id": 1, "roster_entry_id": "r1"}
    full = api.get(url, query_string=query).json["data"]["execution_session"]
    assert len(full["actions"]) == 3
    for aid in reversed(ids):
        params = {**query, "view": "selected", "action_id": aid}
        result = api.get(url, query_string=params)
        assert result.status_code == 200
        focused = result.json["data"]["execution_session"]
        assert focused["focused"] and focused["actions"] == []
        assert focused["current_action"] == next(a for a in full["actions"] if a["action_id"] == aid)
    for invalid in ({"action_id": ""}, {"action_id": "missing"}, {"execution_session_id": "other"},
                    {"roster_entry_id": "other"}):
        assert api.get(url, query_string={**params, **invalid}).status_code == 409


def test_historical_run_never_inherits_current_resume_edge(live, monkeypatch):
    from sqlalchemy import update
    from backend.services.mapcore import schema as db
    from test_mapcore_execution import confirm

    root, tasks = live
    task = create(tasks, inputs=[])
    bound = resolve(root)
    run = confirm(bound.executions(), task)
    aid, rid = task["action_id"], run["execution_run_id"]
    with bound.store.engine.begin() as conn:
        row = bound.store._entity(conn, bound.project_id, "task", aid)
        conn.execute(update(db.entities).where(db.entities.c.project_id == bound.project_id,
            db.entities.c.entity_type == "task", db.entities.c.entity_id == aid).values(
                payload={**row["payload"], "execution_intent": "resume", "base_execution_run_id": rid}))
    api = client(live, monkeypatch)
    url = f"/api/worker/task-bundles/{aid}/runs/{rid}"
    # A native Run reads its frozen contract, not the current card.
    response = api.get(url, query_string={"project_path": root})
    assert response.status_code == 200, response.json
    assert response.json["data"]["base_execution_run_id"] is None
    assert response.json["data"]["execution_intent"] == "rerun"
    # Imported legacy Run receipts may omit both intent and contract.
    with bound.store.engine.begin() as conn:
        row = bound.store._entity(conn, bound.project_id, "execution_run", aid + ":" + rid)
        payload = {k: v for k, v in row["payload"].items() if k not in (
            "contract_ref", "execution_intent", "base_execution_run_id")}
        conn.execute(update(db.entities).where(db.entities.c.project_id == bound.project_id,
            db.entities.c.entity_type == "execution_run", db.entities.c.entity_id == aid + ":" + rid).values(payload=payload))
    response = api.get(url, query_string={"project_path": root})
    assert response.status_code == 200, response.json
    assert response.json["data"]["base_execution_run_id"] is None
    assert response.json["data"]["execution_intent"] == "rerun"


def test_ui_file_preview_approval_execute_restore(live, monkeypatch):
    root, commands = live
    aid = create(commands)["action_id"]
    api = client(live, monkeypatch)
    folder = commands.current(aid)[0]["root_dir"]
    output = Path(root) / folder
    output.mkdir(parents=True)
    (output / "report.md").write_text("evidence")
    url = "/api/worker/chat/file-operations"
    data = {"project_path": root, "scope_key": "project", "operation": "trash", "path": folder}
    assert api.post(url, json=data).status_code == 403
    preview = api.post(url, json=data, headers={"Origin": "http://localhost"}).json["data"]
    assert preview["status"] == "pending" and preview["task_change"]["action_id"] == aid
    assert preview["requested_by"]["kind"] == "human"
    assert output.exists()
    approve = api.post(
        url + "/" + preview["operation_id"] + "/decision",
        json={
            "project_path": root,
            "decision": "approve",
            "expected_revision": preview["revision"],
            "plan_hash": preview["plan_hash"],
        },
        headers={"Origin": "http://localhost"},
    )
    assert approve.json["data"]["status"] == "queued"
    bound = resolve(root)
    bound.files().execute(preview["operation_id"])
    assert not output.exists()
    listed = api.get(
        "/api/worker/task-bundles", query_string={"project_path": root, "adopt_legacy": "1"}
    )
    assert listed.status_code == 200 and listed.json["data"]["tasks"][0]["deleted"]
