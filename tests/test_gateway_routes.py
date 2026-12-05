from __future__ import annotations

from types import SimpleNamespace

from flask import Flask

from backend.routes import gateway_routes


def _client(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(gateway_routes.gateway_bp)
    fake = SimpleNamespace(
        store=SimpleNamespace(
            ensure_project_id=lambda _path: "prj_test",
            list_bindings=lambda _path: [{"binding_id": "bnd_test"}],
        ),
        current_binding=lambda **_kwargs: {
            "binding_id": "bnd_test",
            "binding_version": 2,
            "status": "active",
        },
        binding_history=lambda **_kwargs: [{"event_type": "binding.rebound"}],
        rebind_binding=lambda **kwargs: {
            "changed": True,
            "binding": {
                "binding_id": "bnd_test",
                "binding_version": kwargs["expected_binding_version"] + 1,
                "specialist_instance_id": kwargs["specialist_instance_id"],
            },
        },
        revoke_binding=lambda **kwargs: {
            "changed": True,
            "binding": {
                "binding_id": "bnd_test",
                "binding_version": kwargs["expected_binding_version"] + 1,
                "status": "revoked",
            },
        },
    )
    monkeypatch.setattr(gateway_routes, "_get_gateway", lambda: fake)
    return app.test_client()


def test_gateway_health_and_bindings_routes(monkeypatch):
    client = _client(monkeypatch)

    health = client.get("/api/gateway/health")
    bindings = client.get("/api/gateway/bindings?project_path=/project")

    assert health.status_code == 200
    assert health.get_json()["data"]["binding_engine"] == "ready"
    assert bindings.status_code == 200
    assert bindings.get_json()["data"] == {
        "project_id": "prj_test",
        "bindings": [{"binding_id": "bnd_test"}],
    }


def test_gateway_bindings_route_requires_project(monkeypatch):
    client = _client(monkeypatch)
    response = client.get("/api/gateway/bindings")

    assert response.status_code == 400


def test_gateway_binding_lifecycle_routes(monkeypatch):
    client = _client(monkeypatch)
    identity_query = (
        "project_path=/project&source=aichat&channel_id=aichat.main"
        "&conversation_id=aichat:7"
    )

    current = client.get(f"/api/gateway/bindings/current?{identity_query}")
    history = client.get(f"/api/gateway/bindings/history?{identity_query}")
    rebind = client.post(
        "/api/gateway/bindings/rebind",
        json={
            "project_path": "/project",
            "source": "aichat",
            "channel_id": "aichat.main",
            "conversation_id": "aichat:7",
            "specialist_instance_id": "spi_7777777777777777",
            "expected_binding_version": 2,
        },
    )
    revoke = client.post(
        "/api/gateway/bindings/revoke",
        json={
            "project_path": "/project",
            "source": "aichat",
            "channel_id": "aichat.main",
            "conversation_id": "aichat:7",
            "expected_binding_version": 3,
        },
    )

    assert current.status_code == 200
    assert current.get_json()["data"]["binding_version"] == 2
    assert history.get_json()["data"]["history"][0]["event_type"] == "binding.rebound"
    assert rebind.get_json()["data"]["binding"]["binding_version"] == 3
    assert revoke.get_json()["data"]["binding"]["status"] == "revoked"


def test_gateway_rebind_reports_version_conflict(monkeypatch):
    client = _client(monkeypatch)
    gateway = gateway_routes._get_gateway()
    gateway.rebind_binding = lambda **_kwargs: (_ for _ in ()).throw(
        gateway_routes.BindingVersionConflictError(
            expected_version=1,
            actual_version=3,
        )
    )

    response = client.post(
        "/api/gateway/bindings/rebind",
        json={
            "project_path": "/project",
            "source": "aichat",
            "channel_id": "aichat.main",
            "conversation_id": "aichat:7",
            "specialist_instance_id": "spi_7777777777777777",
            "expected_binding_version": 1,
        },
    )

    assert response.status_code == 409
    assert response.get_json()["data"] == {
        "expected_binding_version": 1,
        "actual_binding_version": 3,
    }
