from __future__ import annotations

import json
from pathlib import Path

import pytest
from flask import Flask

pytest.importorskip("flask_sqlalchemy")

from backend.routes.system_routes import system_bp
from backend.services.shared.user_settings_service import (
    _to_bool,
    build_primary_worker_context_text,
)


def _create_app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(system_bp)
    return app


def test_codex_model_selection_roundtrip_and_catalog(monkeypatch, tmp_path):
    from backend.services.shared.user_settings_service import resolve_model_route
    monkeypatch.setenv('SYRBIO_SETTINGS_PATH', str(tmp_path / 'settings.json'))
    monkeypatch.setenv('SYRBIO_SECRETS_PATH', str(tmp_path / 'secrets.json'))
    client = _create_app().test_client()
    for selected in ['gpt-5.6-terra', 'my-explicit-model-id']:
        response = client.put('/api/settings', json={'model_routes': {'worker': {
            'provider_id': 'default_openai_codex', 'model': selected, 'enabled': True}}})
        assert response.status_code == 200
        assert client.get('/api/settings').get_json()['data']['model_routes']['worker']['model'] == selected
        assert resolve_model_route('worker')['model'] == selected
    result = client.get('/api/settings/model-providers/codex-oauth/models?provider_id=default_openai_codex')
    assert result.status_code == 200
    assert result.get_json()['data']['availability_verified'] is False
    assert client.get('/api/settings/model-providers/codex-oauth/models?provider_id=missing').status_code == 400


def test_settings_get_defaults(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.get("/api/settings")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert "biolab_context_routing" in payload["data"]
    assert "biolab_token_budgets" in payload["data"]
    assert "biolab_context_strategy" in payload["data"]
    assert payload["data"]["worker_resources"]["memory_limit_gb"] == 60
    assert payload["data"]["network_proxy"]["enabled"] is False


def test_network_proxy_settings_store_url_as_secret(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    secrets_path = tmp_path / "app_secrets.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))
    monkeypatch.setenv("SYRBIO_SECRETS_PATH", str(secrets_path))

    app = _create_app()
    client = app.test_client()
    proxy_url = "http://proxy-user:proxy-pass@192.168.1.70:7890"
    resp = client.put(
        "/api/settings",
        json={
            "network_proxy": {
                "enabled": True,
                "proxy_url": proxy_url,
                "apply_to_workers": True,
                "bypass_hosts": ["custom.internal"],
            }
        },
    )

    assert resp.status_code == 200
    section = resp.get_json()["data"]["network_proxy"]
    assert section["enabled"] is True
    assert section["has_proxy_url"] is True
    assert section["proxy_url_masked"] == "http://proxy-user:****@192.168.1.70:7890"
    assert "proxy_url" not in section
    assert "custom.internal" in section["bypass_hosts"]
    assert "localhost" in section["bypass_hosts"]
    assert proxy_url not in settings_path.read_text(encoding="utf-8")
    assert proxy_url in secrets_path.read_text(encoding="utf-8")


def test_network_proxy_cannot_be_enabled_without_url(monkeypatch, tmp_path):
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(tmp_path / "app_settings.json"))
    monkeypatch.setenv("SYRBIO_SECRETS_PATH", str(tmp_path / "app_secrets.json"))
    app = _create_app()
    resp = app.test_client().put(
        "/api/settings",
        json={"network_proxy": {"enabled": True}},
    )
    assert resp.status_code == 400
    assert "proxy URL" in resp.get_json()["msg"]


def test_network_proxy_rejects_non_http_scheme(monkeypatch, tmp_path):
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(tmp_path / "app_settings.json"))
    monkeypatch.setenv("SYRBIO_SECRETS_PATH", str(tmp_path / "app_secrets.json"))
    app = _create_app()
    resp = app.test_client().put(
        "/api/settings",
        json={"network_proxy": {"enabled": True, "proxy_url": "socks5://127.0.0.1:1080"}},
    )
    assert resp.status_code == 400
    assert "http:// or https://" in resp.get_json()["msg"]


def test_network_proxy_test_endpoint_uses_draft_url(monkeypatch):
    captured = {}

    def fake_test(proxy_url):
        captured["proxy_url"] = proxy_url
        return {"ok": True, "status_code": 200, "elapsed_ms": 12}

    monkeypatch.setattr("backend.routes.system_routes.test_proxy_connection", fake_test)
    app = _create_app()
    resp = app.test_client().post(
        "/api/settings/network-proxy/test",
        json={"proxy_url": "http://127.0.0.1:7890"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["data"]["ok"] is True
    assert captured["proxy_url"] == "http://127.0.0.1:7890"


def test_settings_put_roundtrip(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    put_resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "enable_full_read": True,
                "full_read_suffixes": ["txt", ".md"],
                "force_meta_suffixes": [".h5ad"],
                "max_full_read_mb": 1.5,
                "max_full_read_tokens": 5000,
                "decode_encodings": ["utf-8", "latin-1"],
            },
            "biolab_token_budgets": {"primary_worker": 7000, "pi": 6500, "allocator": 5500, "worker": 9000},
            "biolab_context_strategy": {
                "use_structured_cards": True,
                "max_cards_per_call": 6,
                "max_card_chars": 700,
                "enable_plan_diff": True,
                "allocator_focus_nodes": 5,
            },
            "worker_resources": {
                "memory_limit_gb": 72,
            },
        },
    )
    assert put_resp.status_code == 200
    put_payload = put_resp.get_json()
    assert put_payload["code"] == 200
    routing = put_payload["data"]["biolab_context_routing"]
    assert ".txt" in routing["full_read_suffixes"]
    assert routing["max_full_read_tokens"] == 5000
    assert put_payload["data"]["biolab_token_budgets"]["primary_worker"] == 7000
    assert "pi" not in put_payload["data"]["biolab_token_budgets"]
    assert "allocator" not in put_payload["data"]["biolab_token_budgets"]
    assert put_payload["data"]["biolab_context_strategy"]["max_cards_per_call"] == 6
    assert put_payload["data"]["worker_resources"]["memory_limit_gb"] == 72

    get_resp = client.get("/api/settings")
    assert get_resp.status_code == 200
    get_payload = get_resp.get_json()
    routing_after = get_payload["data"]["biolab_context_routing"]
    assert routing_after["max_full_read_mb"] == 1.5
    assert routing_after["decode_encodings"][0] == "utf-8"
    assert get_payload["data"]["biolab_token_budgets"]["primary_worker"] == 7000
    assert get_payload["data"]["biolab_token_budgets"]["worker"] == 9000
    assert get_payload["data"]["worker_resources"]["memory_limit_gb"] == 72
    assert "allocator_focus_nodes" not in get_payload["data"]["biolab_context_strategy"]


def test_settings_boolean_coercion_defaults_non_finite_values():
    assert _to_bool(float("nan"), False) is False
    assert _to_bool(float("inf"), False) is False
    assert _to_bool(float("-inf"), True) is True


def test_settings_deduplicates_decode_encodings(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "decode_encodings": ["utf-8", "UTF-8", " latin-1 ", "latin-1", ""],
            }
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["decode_encodings"] == ["utf-8", "latin-1"]


def test_settings_splits_textarea_style_list_fields(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "full_read_suffixes": ".txt\n.md，csv;tsv",
                "decode_encodings": "utf-8\nlatin-1，utf-16;ascii",
            },
            "worker_execution_session": {
                "checkpoint_extensions": ".h5ad\r\n.rds，loom；rda",
            },
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["full_read_suffixes"] == [".txt", ".md", ".csv", ".tsv"]
    assert payload["data"]["biolab_context_routing"]["decode_encodings"] == ["utf-8", "latin-1", "utf-16", "ascii"]
    assert payload["data"]["worker_execution_session"]["checkpoint_extensions"] == [".h5ad", ".rds", ".loom", ".rda"]


def test_settings_ignores_invalid_decode_encodings(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "decode_encodings": ["not-a-real-codec", " utf-16 ", "also.invalid"],
            }
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["decode_encodings"] == ["utf-16"]


def test_settings_ignores_malformed_decode_encoding_entries(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "decode_encodings": [["latin-1"], {"codec": "utf-16"}, 1252, " utf-8 "],
            }
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["decode_encodings"] == ["utf-8"]


def test_settings_put_defaults_non_finite_numeric_values(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        data=json.dumps(
            {
                "biolab_context_routing": {
                    "max_full_read_mb": float("nan"),
                    "max_full_read_tokens": float("inf"),
                },
                "worker_execution_session": {
                    "max_checkpoints_per_session": float("inf"),
                },
            }
        ),
        content_type="application/json",
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["max_full_read_mb"] == 2.0
    assert payload["data"]["biolab_context_routing"]["max_full_read_tokens"] == 8000
    assert payload["data"]["worker_execution_session"]["max_checkpoints_per_session"] == 12


def test_settings_put_defaults_huge_float_inputs(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={"biolab_context_routing": {"max_full_read_mb": 10**1000}},
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["max_full_read_mb"] == 2.0


def test_settings_put_accepts_decimal_integer_inputs(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {"max_full_read_tokens": "5000.9"},
            "biolab_context_strategy": {"max_cards_per_call": 6.8},
            "worker_execution_session": {"max_checkpoints_per_session": "4.2"},
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["biolab_context_routing"]["max_full_read_tokens"] == 5000
    assert payload["data"]["biolab_context_strategy"]["max_cards_per_call"] == 6
    assert payload["data"]["worker_execution_session"]["max_checkpoints_per_session"] == 4


def test_settings_normalizes_execution_checkpoint_extensions(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "worker_execution_session": {
                "checkpoint_extensions": " h5ad, .RDS, rds, , CSV ",
            },
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    assert payload["data"]["worker_execution_session"]["checkpoint_extensions"] == [
        ".h5ad",
        ".rds",
        ".csv",
    ]


def test_settings_ignores_malformed_suffix_entries(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "full_read_suffixes": [
                    " txt ",
                    {"bad": "entry"},
                    ["md"],
                    None,
                    ".",
                    ".CSV",
                    "*.fastq.gz",
                    ".txt*",
                    "data/.tsv",
                    "bad suffix",
                ],
                "force_meta_suffixes": [{"bad": "entry"}, " h5ad ", ".", "*.loom", ".r?ds", "r ds"],
            },
            "worker_execution_session": {
                "checkpoint_extensions": [{"bad": "entry"}, "loom", None, ["rds"], " . ", "*.csv", r"logs\\.h5", "h 5"],
            },
        },
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["code"] == 200
    routing = payload["data"]["biolab_context_routing"]
    assert routing["full_read_suffixes"] == [".txt", ".csv", ".fastq.gz"]
    assert routing["force_meta_suffixes"] == [".h5ad", ".loom"]
    assert payload["data"]["worker_execution_session"]["checkpoint_extensions"] == [".loom", ".csv"]


def test_full_text_routing_reads_small_text(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()
    client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "enable_full_read": True,
                "full_read_suffixes": [".txt"],
                "force_meta_suffixes": [],
                "max_full_read_mb": 1,
                "max_full_read_tokens": 5000,
                "decode_encodings": ["utf-8"],
            }
        },
    )

    sample_file = tmp_path / "sample.txt"
    sample_file.write_text("hello context router", encoding="utf-8")

    output = build_primary_worker_context_text(str(sample_file))
    assert output is not None
    assert "Full Text Context" in output
    assert "hello context router" in output


def test_full_text_routing_respects_force_meta(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()
    client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "enable_full_read": True,
                "full_read_suffixes": [".txt"],
                "force_meta_suffixes": [".txt"],
                "max_full_read_mb": 1,
                "max_full_read_tokens": 5000,
                "decode_encodings": ["utf-8"],
            }
        },
    )

    sample_file = Path(tmp_path) / "sample.txt"
    sample_file.write_text("must fallback to file notes", encoding="utf-8")
    assert build_primary_worker_context_text(str(sample_file)) is None


def test_full_text_routing_reports_longest_configured_suffix(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()
    client.put(
        "/api/settings",
        json={
            "biolab_context_routing": {
                "enable_full_read": True,
                "full_read_suffixes": [".txt", ".notes.txt"],
                "force_meta_suffixes": [],
                "max_full_read_mb": 1,
                "max_full_read_tokens": 5000,
                "decode_encodings": ["utf-8"],
            }
        },
    )

    sample_file = tmp_path / "sample.notes.txt"
    sample_file.write_text("hello multipart suffix", encoding="utf-8")

    output = build_primary_worker_context_text(str(sample_file))
    assert output is not None
    assert "suffix: .notes.txt" in output


def test_settings_drops_removed_biolab_model_routes(monkeypatch, tmp_path):
    settings_path = tmp_path / "app_settings.json"
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(settings_path))

    app = _create_app()
    client = app.test_client()

    resp = client.put(
        "/api/settings",
        json={
            "model_routes": {
                "biolab_pi": {
                    "display_name": "Old PI",
                    "provider_id": "default_openai",
                    "model": "legacy-pi-model",
                    "enabled": True,
                },
                "biolab_allocator": {
                    "display_name": "Old Allocator",
                    "provider_id": "default_openai",
                    "model": "legacy-allocator-model",
                    "enabled": True,
                },
                "biolab_primary_worker": {
                    "display_name": "BioLab · Primary Worker",
                    "provider_id": "default_openai",
                    "model": "legacy-primary-worker",
                    "enabled": True,
                },
                "biolab_fast": {
                    "display_name": "BioLab · Fast Router",
                    "provider_id": "default_openai",
                    "model": "legacy-fast-model",
                    "enabled": True,
                },
                "aichat": {
                    "display_name": "Old AI Chat",
                    "provider_id": "default_openai",
                    "model": "legacy-aichat-model",
                    "enabled": True,
                },
                "workflow_pdf": {
                    "display_name": "Old Workflow PDF",
                    "provider_id": "default_openrouter",
                    "model": "legacy-workflow-model",
                    "enabled": True,
                },
                "workflow_planner": {
                    "display_name": "Old Workflow Planner",
                    "provider_id": "default_openai",
                    "model": "legacy-planner-model",
                    "enabled": True,
                },
            }
        },
    )

    assert resp.status_code == 200
    routes = resp.get_json()["data"]["model_routes"]
    assert "biolab_pi" not in routes
    assert "biolab_allocator" not in routes
    assert "biolab_primary_worker" not in routes
    assert "biolab_fast" not in routes
    assert "aichat" not in routes
    assert "workflow_pdf" not in routes
    assert "workflow_planner" not in routes
    assert routes["worker"]["display_name"] == "Worker"
