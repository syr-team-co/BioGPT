from __future__ import annotations

from app_config import AppConfig
from backend.services.shared.preflight_service import run_startup_preflight


def _find_check(report, name: str):
    return next(item for item in report.checks if item.name == name)


def test_preflight_marks_mysql_as_legacy_warning():
    cfg = AppConfig.from_env(
        {
            "OPENAI_API_KEY": "sk-test",
            "MYSQL_DRIVER": "mysql+pymysql",
            "MYSQL_HOST": "127.0.0.1",
            "MYSQL_PORT": "3306",
            "MYSQL_USER": "biogpt",
            "MYSQL_PASSWORD": "",
            "MYSQL_DATABASE": "biogpt",
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "6379",
            "REDIS_DB": "0",
        }
    )

    report = run_startup_preflight(cfg, check_connections=False)
    mysql_cfg = _find_check(report, "Legacy DB backend")

    assert mysql_cfg.status == "warn"
    assert "file-based storage is primary" in mysql_cfg.detail


def test_preflight_warns_when_no_llm_provider_key_is_configured(monkeypatch):
    monkeypatch.setattr(
        "backend.services.shared.preflight_service.get_model_provider_settings",
        lambda: {},
    )
    cfg = AppConfig.from_env(
        {
            "OPENAI_API_KEY": "",
            "MYSQL_DRIVER": "sqlite",
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "6379",
            "REDIS_DB": "0",
        }
    )

    report = run_startup_preflight(cfg, check_connections=False)
    llm_check = _find_check(report, "LLM providers")

    assert llm_check.status == "warn"
    assert "no enabled provider has an API key" in llm_check.detail


def test_preflight_accepts_legacy_openai_key_when_provider_settings_absent(monkeypatch):
    monkeypatch.setattr(
        "backend.services.shared.preflight_service.get_model_provider_settings",
        lambda: {},
    )
    cfg = AppConfig.from_env(
        {
            "OPENAI_API_KEY": "sk-test",
            "MYSQL_DRIVER": "sqlite",
            "REDIS_HOST": "127.0.0.1",
            "REDIS_PORT": "6379",
            "REDIS_DB": "0",
        }
    )

    report = run_startup_preflight(cfg, check_connections=False)
    llm_check = _find_check(report, "LLM providers")

    assert llm_check.status == "ok"
    assert "legacy OPENAI_API_KEY configured" in llm_check.detail
