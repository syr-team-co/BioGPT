from __future__ import annotations

import types

from flask import Flask

from backend.routes import workflow_runtime_routes


def _app() -> Flask:
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(workflow_runtime_routes.workflow_runtime_bp)
    return app


def _result(data=None, code: int = 200, message: str = "ok"):
    return types.SimpleNamespace(code=code, message=message, data=data or {}, ok=(code == 200))


def test_run_graph_endpoint_short_ttl_cache(monkeypatch):
    workflow_runtime_routes._clear_runtime_get_cache()
    calls = {"count": 0}

    def fake_get_run_graph(_session, run_id: int):
        calls["count"] += 1
        return _result({"run": {"run_id": run_id, "state": "SUCCEEDED"}, "count": calls["count"]})

    monkeypatch.setattr(workflow_runtime_routes, "get_run_graph", fake_get_run_graph)
    client = _app().test_client()

    first = client.get("/api/workflows/runs/106/graph")
    second = client.get("/api/workflows/runs/106/graph")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.headers.get("X-BioLab-Cache") == "miss"
    assert second.headers.get("X-BioLab-Cache") == "hit"
    assert calls["count"] == 1
    assert second.get_json()["data"]["count"] == 1


def test_run_mutation_clears_cached_runtime_gets(monkeypatch):
    workflow_runtime_routes._clear_runtime_get_cache()
    calls = {"graph": 0}

    def fake_get_run_graph(_session, run_id: int):
        calls["graph"] += 1
        return _result({"run": {"run_id": run_id}, "count": calls["graph"]})

    monkeypatch.setattr(workflow_runtime_routes, "get_run_graph", fake_get_run_graph)
    monkeypatch.setattr(workflow_runtime_routes, "set_run_state", lambda _session, run_id, state: _result({"run_id": run_id, "state": state}))
    client = _app().test_client()

    assert client.get("/api/workflows/runs/106/graph").headers.get("X-BioLab-Cache") == "miss"
    assert client.get("/api/workflows/runs/106/graph").headers.get("X-BioLab-Cache") == "hit"
    assert client.post("/api/workflows/runs/106/pause").status_code == 200
    after_mutation = client.get("/api/workflows/runs/106/graph")

    assert after_mutation.headers.get("X-BioLab-Cache") == "miss"
    assert calls["graph"] == 2
