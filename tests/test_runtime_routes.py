from __future__ import annotations

from types import SimpleNamespace

from flask import Flask

from backend.routes import runtime_routes
from backend.services.runtime.domain import RuntimeVersionConflictError


class FakeRuntimeEngine:
    def __init__(self) -> None:
        self.runtime = {
            "runtime_id": "rtm_route",
            "runtime_version": 3,
            "status": "running",
        }
        self.calls: list[tuple] = []
        self.store = SimpleNamespace(events=lambda _path, _runtime_id: [{"sequence": 1}])

    def list(self, project_path):
        self.calls.append(("list", project_path))
        return [self.runtime]

    def get(self, project_path, runtime_id):
        self.calls.append(("get", project_path, runtime_id))
        return self.runtime

    def start_specialist(self, **kwargs):
        self.calls.append(("start", kwargs))
        return SimpleNamespace(
            reused=False,
            to_dict=lambda: {
                "runtime": self.runtime,
                "session": {"session_id": "ses_route"},
                "specialist": {"instance_id": kwargs["instance_id"]},
                "reused": False,
            },
        )

    def stop_runtime(self, **kwargs):
        self.calls.append(("stop", kwargs))
        return {"runtime": {**self.runtime, "status": "stopped"}}

    def probe_runtime(self, **kwargs):
        self.calls.append(("probe", kwargs))
        return {**self.runtime, "health": {"status": "healthy"}}


def _client(monkeypatch):
    engine = FakeRuntimeEngine()
    monkeypatch.setattr(runtime_routes, "_get_runtime_engine", lambda: engine)
    app = Flask(__name__)
    app.register_blueprint(runtime_routes.runtime_bp)
    return app.test_client(), engine


def test_runtime_lifecycle_routes(monkeypatch):
    client, engine = _client(monkeypatch)

    started = client.post(
        "/api/runtime/specialists/spi_route/start",
        json={"project_path": "/project", "idempotency_key": "route:start"},
    )
    listed = client.get(
        "/api/runtime/runtimes", query_string={"project_path": "/project"}
    )
    probed = client.post(
        "/api/runtime/runtimes/rtm_route/probe", json={"project_path": "/project"}
    )
    stopped = client.post(
        "/api/runtime/runtimes/rtm_route/stop",
        json={"project_path": "/project", "expected_runtime_version": 3},
    )
    events = client.get(
        "/api/runtime/runtimes/rtm_route/events",
        query_string={"project_path": "/project"},
    )

    assert started.status_code == 200
    assert started.get_json()["data"]["runtime"]["runtime_id"] == "rtm_route"
    assert listed.get_json()["data"]["count"] == 1
    assert probed.get_json()["data"]["health"]["status"] == "healthy"
    assert stopped.get_json()["data"]["runtime"]["status"] == "stopped"
    assert events.get_json()["data"]["count"] == 1
    assert ("list", "/project") in engine.calls


def test_runtime_routes_require_project_path(monkeypatch):
    client, _engine = _client(monkeypatch)

    assert client.get("/api/runtime/runtimes").status_code == 400
    assert client.post("/api/runtime/runtimes/rtm_route/probe", json={}).status_code == 400


def test_runtime_stop_exposes_version_conflict(monkeypatch):
    client, engine = _client(monkeypatch)

    def conflict(**_kwargs):
        raise RuntimeVersionConflictError(
            runtime_id="rtm_route", expected_version=2, actual_version=3
        )

    engine.stop_runtime = conflict
    response = client.post(
        "/api/runtime/runtimes/rtm_route/stop",
        json={"project_path": "/project", "expected_runtime_version": 2},
    )

    assert response.status_code == 409
    assert response.get_json()["data"] == {
        "runtime_id": "rtm_route",
        "expected_version": 2,
        "actual_version": 3,
    }
