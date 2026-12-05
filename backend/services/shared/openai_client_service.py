from __future__ import annotations

from typing import Any, Optional

from openai import AzureOpenAI, OpenAI

from app_config import CONFIG
from backend.services.shared.network_proxy_service import build_httpx_client
from backend.services.shared.openai_codex_oauth_service import (
    create_codex_oauth_client,
)
from backend.services.shared.user_settings_service import resolve_model_route, resolve_provider_api_key


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _build_client_from_provider(
    provider_payload: dict[str, Any] | None,
    *,
    api_key_override: Optional[str] = None,
    base_url_override: Optional[str] = None,
) -> OpenAI:
    provider = provider_payload if isinstance(provider_payload, dict) else {}
    provider_type = _clean_text(provider.get("provider_type")).lower() or "openai_compatible"
    resolved_api_key = _clean_text(api_key_override) or _clean_text(provider.get("api_key"))
    resolved_base_url = _clean_text(base_url_override) or _clean_text(provider.get("base_url"))
    from .gemini_client_service import GeminiClient, is_gemini_endpoint
    # Existing custom Google connections gain the adapter without rewriting
    # saved settings, credentials, defaults or frozen Run model bindings.
    if provider_type == 'gemini' or (provider_type == 'openai_compatible' and is_gemini_endpoint(resolved_base_url)):
        return GeminiClient(api_key=resolved_api_key, base_url=resolved_base_url or None,
                            http_client=build_httpx_client(resolved_base_url))
    if provider_type == "claude_code":
        from backend.services.shared.claude_code_service import ClaudeCodeClient
        return ClaudeCodeClient(provider)
    if provider_type == "anthropic":
        from backend.services.shared.anthropic_client_service import AnthropicClient
        return AnthropicClient(api_key=resolved_api_key,
            base_url=resolved_base_url or "https://api.anthropic.com/v1",
            http_client=build_httpx_client(resolved_base_url))
    if provider_type == "azure_openai":
        api_version = _clean_text(provider.get("api_version")) or "2024-02-01"
        kwargs: dict[str, Any] = {
            "api_key": resolved_api_key,
            "azure_endpoint": resolved_base_url,
            "api_version": api_version,
            "http_client": build_httpx_client(resolved_base_url),
        }
        return AzureOpenAI(**kwargs)
    if provider_type == "openai_codex_oauth":
        return create_codex_oauth_client(provider)
    kwargs: dict[str, Any] = {
        "api_key": resolved_api_key,
        "http_client": build_httpx_client(resolved_base_url),
    }
    if resolved_base_url:
        kwargs["base_url"] = resolved_base_url
    return OpenAI(**kwargs)


def create_openai_client(
    api_key: Optional[str] = None,
    *,
    base_url: Optional[str] = None,
    role: Optional[str] = None,
) -> OpenAI:
    resolved_api_key = _clean_text(api_key)
    resolved_base_url = _clean_text(base_url)
    if role:
        route = resolve_model_route(role)
        if not resolved_api_key:
            resolved_api_key = _clean_text(route.get("api_key"))
        if not resolved_base_url:
            resolved_base_url = _clean_text(route.get("base_url"))
        return _build_client_from_provider(
            route.get("provider"),
            api_key_override=resolved_api_key,
            base_url_override=resolved_base_url,
        )
    if not resolved_api_key:
        resolved_api_key = _clean_text(CONFIG.openai_api_key)
    if not resolved_base_url:
        resolved_base_url = _clean_text(CONFIG.openai_base_url)
    return _build_client_from_provider(
        {
            "provider_type": "openai_compatible",
            "base_url": resolved_base_url,
            "api_key": resolved_api_key,
        }
    )


def create_openai_client_from_provider(
    provider_payload: dict[str, Any] | None,
    *,
    api_key_override: Optional[str] = None,
) -> OpenAI:
    return _build_client_from_provider(provider_payload, api_key_override=api_key_override)


def test_model_provider_connection(
    provider_payload: dict[str, Any] | None,
    *,
    api_key_override: Optional[str] = None,
    model: str = "",
    test_vision: bool = False,
) -> dict[str, Any]:
    from .model_provider_probe import probe_model_provider
    provider = provider_payload if isinstance(provider_payload, dict) else {}
    key = "" if provider.get("clear_api_key") else _clean_text(api_key_override if api_key_override is not None else provider.get("api_key"))
    return probe_model_provider(provider, key,
                                _clean_text(model), test_vision=test_vision)


def get_model_name_for_role(role: str, fallback_model: str = "") -> str:
    route = resolve_model_route(role)
    model_name = _clean_text(route.get("model"))
    if model_name:
        return model_name
    return _clean_text(fallback_model)


def snapshot_model_route(role: str) -> dict[str, Any]:
    """Non-secret binding for one Run. A new default never changes this record."""
    route = resolve_model_route(role)
    if not _clean_text(route.get("model")):
        raise ValueError("Select a default model before launching a Task Agent")
    fields = ("display_name", "provider_type", "provider_family", "base_url", "api_version",
              "api_key_source", "api_key_env", "oauth_auth_file", "command", "claude_config_dir")
    return {"binding_version": 1, "role_id": role, "provider_id": route["provider_id"],
            "model": route["model"], "provider": {k: route["provider"].get(k, "") for k in fields}}


def resolve_openai_route(role: str, fallback_model: str = "", *, binding: dict[str, Any] | None = None) -> dict[str, Any]:
    if binding is None:
        route = resolve_model_route(role)
    else:
        if binding.get("binding_version") != 1 or binding.get("role_id") != role or not binding.get("provider_id"):
            raise ValueError("Invalid Run model binding; no automatic provider fallback is allowed")
        provider = dict(binding["provider"])
        route = {**binding, "provider_type": provider.get("provider_type"),
                 "base_url": provider.get("base_url"), "command": provider.get("command"),
                 "api_key": resolve_provider_api_key(binding["provider_id"], provider)}
    model_name = _clean_text(route.get("model")) or _clean_text(fallback_model)
    provider = route.get("provider") if isinstance(route.get("provider"), dict) else {}
    provider_type = _clean_text(route.get("provider_type") or provider.get("provider_type")).lower() or "openai_compatible"
    # Resolve once: do not read global settings again between model and client.
    client = _build_client_from_provider(provider, api_key_override=route.get("api_key"))
    return {
        "role": role,
        "client": client,
        "model": model_name,
        "provider_id": route.get("provider_id"),
        "provider": provider,
        "provider_type": provider_type,
        "command": _clean_text(route.get("command") or provider.get("command")),
        "base_url": _clean_text(route.get("base_url")),
        "has_api_key": True if provider_type in {"openai_codex_oauth", "claude_code"} else bool(_clean_text(route.get("api_key"))),
    }
