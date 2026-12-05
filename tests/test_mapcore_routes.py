from flask import Flask
from sqlalchemy import select
from test_mapcore_store import put
from test_mapcore_store import store as mapcore_store_fixture

from backend.routes.mapcore_routes import mapcore_bp
from backend.services.mapcore import schema as db

store = mapcore_store_fixture


def client(store=None):
    app = Flask(__name__)
    if store:
        app.config["MAPCORE_STORE"] = store
    app.register_blueprint(mapcore_bp)
    return app.test_client()


def test_read_routes_label_staging_and_do_not_touch_cursors(store):
    put(store)
    api = client(store)
    for route in ("outline", "changes", "entities", "entities/task/t1"):
        response = api.get("/api/mapcore/projects/p1/" + route)
        assert response.status_code == 200
        assert response.json["data"]["authority"] == "staged"
        assert response.json["data"]["is_live"] is False
    with store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None
    assert store.project("p1")["head_seq"] == 1


def test_no_mutation_or_ack_routes_are_exposed(store):
    api = client(store)
    assert (
        api.post("/api/mapcore/projects/p1/entities", json={"status": "completed"}).status_code
        == 405
    )
    assert api.post("/api/mapcore/projects/p1/cursor/ack", json={"through": 500}).status_code == 404


def test_scoping_bounds_and_unconfigured_errors(store, monkeypatch):
    put(store)
    api = client(store)
    assert api.get("/api/mapcore/projects/p2/entities/task/t1").status_code == 404
    assert api.get("/api/mapcore/projects/p1/changes?since=-1").status_code == 400
    assert api.get("/api/mapcore/projects/p1/outline?limit=100000").status_code == 400
    monkeypatch.delenv("MAPCORE_DATABASE_URL", raising=False)
    assert client().get("/api/mapcore/projects/p1/outline").status_code == 503


def test_query_route_and_raw_inspection_do_not_expose_execution_secrets(store):
    put(store, payload={"title": "Task", "runtime_authorization": {"token": "NEVER-SEND"}})
    api = client(store)
    for path in (
        "query?view=tasks",
        "query?view=detail&entity_id=t1",
        "entities/task/t1",
        "changes",
    ):
        response = api.get("/api/mapcore/projects/p1/" + path)
        assert response.status_code == 200
        assert "NEVER-SEND" not in response.get_data(as_text=True)
