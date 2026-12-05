from __future__ import annotations

from backend.services.shared.network_proxy_service import (
    apply_network_proxy_to_environment,
    get_worker_proxy_environment,
    should_bypass_proxy,
)
from backend.services.shared.user_settings_service import update_app_settings


def _configure_proxy(monkeypatch, tmp_path, **overrides):
    monkeypatch.setenv("SYRBIO_SETTINGS_PATH", str(tmp_path / "app_settings.json"))
    monkeypatch.setenv("SYRBIO_SECRETS_PATH", str(tmp_path / "app_secrets.json"))
    payload = {
        "enabled": True,
        "proxy_url": "http://127.0.0.1:7890",
        "apply_to_workers": True,
        "bypass_hosts": ["localhost", "backend", ".internal.example"],
    }
    payload.update(overrides)
    update_app_settings({"network_proxy": payload})


def test_proxy_environment_is_authoritative(monkeypatch, tmp_path):
    _configure_proxy(monkeypatch, tmp_path)
    env = apply_network_proxy_to_environment(
        {"HTTP_PROXY": "http://old.invalid:8080", "OTHER": "kept"}
    )
    assert env["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert "backend" in env["NO_PROXY"]
    assert env["OTHER"] == "kept"


def test_disabled_proxy_removes_inherited_proxy(monkeypatch, tmp_path):
    _configure_proxy(monkeypatch, tmp_path, enabled=False)
    env = apply_network_proxy_to_environment(
        {"HTTP_PROXY": "http://old.invalid:8080", "https_proxy": "http://old.invalid:8080",
         "ALL_PROXY": "socks5://old.invalid:1080", "all_proxy": "socks5://old.invalid:1080"}
    )
    assert "HTTP_PROXY" not in env
    assert "https_proxy" not in env
    assert "ALL_PROXY" not in env and "all_proxy" not in env


def test_worker_proxy_can_be_disabled_independently(monkeypatch, tmp_path):
    _configure_proxy(monkeypatch, tmp_path, apply_to_workers=False)
    env = get_worker_proxy_environment(include_disabled=True)
    assert env["HTTP_PROXY"] == ""
    assert env["HTTPS_PROXY"] == ""
    assert env["ALL_PROXY"] == "" and env["all_proxy"] == ""


def test_enabled_worker_proxy_clears_legacy_all_proxy(monkeypatch, tmp_path):
    _configure_proxy(monkeypatch, tmp_path)
    env = get_worker_proxy_environment(include_disabled=True)
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert env["ALL_PROXY"] == "" and env["all_proxy"] == ""


def test_proxy_bypass_matches_local_and_domain_suffixes():
    rules = ["localhost", "127.0.0.1", ".internal.example"]
    assert should_bypass_proxy("http://localhost:5000/api", rules)
    assert should_bypass_proxy("http://service.internal.example/v1", rules)
    assert not should_bypass_proxy("https://api.openai.com/v1", rules)
