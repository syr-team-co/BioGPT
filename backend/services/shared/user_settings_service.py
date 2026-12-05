from __future__ import annotations

import codecs
import errno
import json
import logging
import math
import os
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app_config import CONFIG
from backend.services.shared.codex_model_catalog import DEFAULT_CODEX_MODEL

_LOCK = threading.RLock()
_LOG = logging.getLogger(__name__)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SETTINGS_PATH_ENV = "SYRBIO_SETTINGS_PATH"
_SECRETS_PATH_ENV = "SYRBIO_SECRETS_PATH"

_DEFAULT_OPENAI_PROVIDER_ID = "default_openai"
_DEFAULT_OPENROUTER_PROVIDER_ID = "default_openrouter"
_DEFAULT_OPENAI_CODEX_PROVIDER_ID = "default_openai_codex"

_DEFAULT_PROXY_BYPASS_HOSTS = [
    "localhost",
    "127.0.0.1",
    "::1",
    "backend",
    "redis",
    "flower",
    "frontend",
    "syrbiogpt-backend-1",
    "syrbiogpt-redis-1",
    "syrbiogpt-frontend-1",
]

_LEGACY_WORKER_EXECUTION_SESSION_DEFAULT: dict[str, Any] = {
    "enabled": False,
    "default_mode": "classic",
    "allow_resume": True,
    "python_enabled": True,
    "auto_checkpoint_enabled": True,
    "checkpoint_extensions": [".h5ad", ".rds", ".loom", ".h5", ".tsv", ".csv"],
    "max_checkpoints_per_session": 12,
}


def _default_model_providers() -> dict[str, dict[str, Any]]:
    openai_base_url = str(CONFIG.openai_base_url or "").strip() or "https://api.openai.com/v1"
    openrouter_base_url = str(CONFIG.openrouter_base_url or "").strip() or "https://openrouter.ai/api/v1"
    return {
        _DEFAULT_OPENAI_PROVIDER_ID: {
            "display_name": "Default OpenAI",
            "provider_type": "openai_compatible",
            "base_url": openai_base_url,
            "api_version": "",
            "api_key_source": "env",
            "api_key_env": "OPENAI_API_KEY",
            "enabled": True,
        },
        _DEFAULT_OPENROUTER_PROVIDER_ID: {
            "display_name": "Default OpenRouter",
            "provider_type": "openai_compatible",
            "base_url": openrouter_base_url,
            "api_version": "",
            "api_key_source": "env",
            "api_key_env": "OPENROUTER_API_KEY",
            "enabled": True,
        },
        _DEFAULT_OPENAI_CODEX_PROVIDER_ID: {
            "display_name": "OpenAI Codex OAuth",
            "provider_type": "openai_codex_oauth",
            "base_url": "https://chatgpt.com/backend-api/codex",
            "api_version": "",
            "api_key_source": "none",
            "api_key_env": "",
            "command": "",
            "oauth_auth_file": "instance/codex/auth.json",
            "enabled": True,
        },
    }


def _default_model_routes() -> dict[str, dict[str, Any]]:
    return {
        "worker": {
            "display_name": "Worker",
            "provider_id": _DEFAULT_OPENAI_CODEX_PROVIDER_ID,
            "model": DEFAULT_CODEX_MODEL,
            "enabled": True,
        },
    }


def _default_biolab_memory_settings() -> dict[str, Any]:
    return {
        "global_policy": {
            "enable_memory_system": True,
        },
        "short_term": {
            "primary_worker": {
                "enabled": True,
                "enable_compaction": True,
                "recent_context_tokens": int(CONFIG.biolab_recent_context_tokens or 8000),
                "compact_trigger_tokens": int(CONFIG.biolab_compact_trigger_tokens or 6000),
                "compact_input_max_tokens": int(CONFIG.biolab_compact_input_max_tokens or 12000),
            },
            "worker_chat": {
                "enabled": True,
                "max_history_turns": 16,
            },
            "aichat": {
                "enabled": True,
                "max_history_turns": 10,
            },
        },
        "long_term": {
            "primary_worker": {
                "search_enabled": True,
                "search_results": 3,
                "write_enabled": True,
            },
            "worker": {
                "search_enabled": True,
                "search_results": 2,
                "write_enabled": True,
                "write_successes": True,
                "write_failures": True,
            },
        },
    }

DEFAULT_APP_SETTINGS: dict[str, Any] = {
    "biolab_context_routing": {
        "enable_full_read": True,
        "full_read_suffixes": [
            ".txt",
            ".md",
            ".json",
            ".yaml",
            ".yml",
            ".py",
            ".r",
            ".sh",
            ".sql",
            ".csv",
            ".tsv",
        ],
        "force_meta_suffixes": [
            ".h5ad",
            ".rds",
            ".h5",
            ".loom",
            ".bam",
            ".fastq",
            ".fastq.gz",
            ".fq",
            ".fq.gz",
            ".gz",
            ".zip",
            ".png",
            ".jpg",
            ".jpeg",
            ".pdf",
            ".tif",
            ".tiff",
        ],
        "max_full_read_mb": 2.0,
        "max_full_read_tokens": 8000,
        "decode_encodings": ["utf-8", "utf-16", "gb18030", "latin-1"],
    },
    "biolab_token_budgets": {
        "primary_worker": 8000,
        "worker": 10000,
    },
    "biolab_context_strategy": {
        "use_structured_cards": True,
        "max_cards_per_call": 8,
        "max_card_chars": 900,
        "enable_plan_diff": True,
    },
    "biolab_memory": _default_biolab_memory_settings(),
    "biolab_skills": {},
    "worker_skills": {},
    "worker_skill_runtime": {
        "chat_max_sections": 8,
        "chat_max_chars": 6000,
        "execution_max_sections": 6,
        "execution_max_chars": 4000,
        "allow_repo_install": True,
        "allow_repo_ingest": True,
    },
    "worker_repo_skill_defaults": {
        "default_repo_language": "auto",
        "description_max_chars": 160,
        "prompt_markdown_max_chars": 8000,
        "examples_markdown_max_chars": 4000,
        "include_local_skills_in_execution": True,
    },
    "worker_execution_session": {
        "enabled": True,
        "default_mode": "session",
        "allow_resume": True,
        "python_enabled": True,
        "auto_checkpoint_enabled": True,
        "checkpoint_extensions": [".h5ad", ".rds", ".loom", ".h5", ".tsv", ".csv"],
        "max_checkpoints_per_session": 12,
    },
    "worker_resources": {
        "memory_limit_gb": 60,
    },
    "network_proxy": {
        "enabled": False,
        "apply_to_workers": True,
        "bypass_hosts": _DEFAULT_PROXY_BYPASS_HOSTS,
        "has_proxy_url": False,
        "proxy_url_masked": "",
    },
    "model_providers": _default_model_providers(),
    "model_routes": _default_model_routes(),
}


def _deep_copy(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def _normalize_execution_session_section(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    out = _deep_copy(DEFAULT_APP_SETTINGS["worker_execution_session"])
    legacy = _deep_copy(_LEGACY_WORKER_EXECUTION_SESSION_DEFAULT)

    enabled = _to_bool(src.get("enabled"), bool(out["enabled"]))
    default_mode = _normalize_choice(
        src.get("default_mode"),
        {"classic", "session"},
        str(out["default_mode"]),
    )
    allow_resume = _to_bool(src.get("allow_resume"), bool(out["allow_resume"]))
    python_enabled = _to_bool(src.get("python_enabled"), bool(out["python_enabled"]))
    auto_checkpoint_enabled = _to_bool(
        src.get("auto_checkpoint_enabled"),
        bool(out["auto_checkpoint_enabled"]),
    )

    raw_checkpoint_exts = src.get("checkpoint_extensions")
    normalized_checkpoint_exts = _normalize_suffixes(raw_checkpoint_exts)
    normalized_checkpoint_exts = normalized_checkpoint_exts or list(out["checkpoint_extensions"])
    max_checkpoints = _to_int(
        src.get("max_checkpoints_per_session"),
        int(out["max_checkpoints_per_session"]),
        1,
        256,
    )

    # Auto-upgrade the exact legacy default so older installs move to session mode
    # without requiring users to manually edit settings.
    if (
        enabled == bool(legacy["enabled"])
        and default_mode == str(legacy["default_mode"])
        and allow_resume == bool(legacy["allow_resume"])
        and python_enabled == bool(legacy["python_enabled"])
        and auto_checkpoint_enabled == bool(legacy["auto_checkpoint_enabled"])
        and normalized_checkpoint_exts == list(legacy["checkpoint_extensions"])
        and max_checkpoints == int(legacy["max_checkpoints_per_session"])
    ):
        return _deep_copy(DEFAULT_APP_SETTINGS["worker_execution_session"])

    out["enabled"] = enabled
    out["default_mode"] = default_mode
    out["allow_resume"] = allow_resume
    out["python_enabled"] = python_enabled
    out["auto_checkpoint_enabled"] = auto_checkpoint_enabled
    out["checkpoint_extensions"] = normalized_checkpoint_exts
    out["max_checkpoints_per_session"] = max_checkpoints
    return out


def _settings_file_path() -> Path:
    raw = str(os.getenv(_SETTINGS_PATH_ENV, "") or "").strip()
    if raw:
        return Path(raw)
    return _PROJECT_ROOT / "instance" / "app_settings.json"


def _secrets_file_path() -> Path:
    raw = str(os.getenv(_SECRETS_PATH_ENV, "") or "").strip()
    if raw:
        return Path(raw)
    return _PROJECT_ROOT / "instance" / "app_secrets.json"


def _load_json_file(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _mask_secret(value: str) -> str:
    secret = str(value or "").strip()
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}{'*' * max(4, len(secret) - 8)}{secret[-4:]}"


def normalize_proxy_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if any(ord(ch) < 32 or ch.isspace() for ch in text):
        raise ValueError("Proxy URL must not contain spaces or control characters")
    try:
        parsed = urlsplit(text)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid proxy URL: {exc}") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Proxy URL must start with http:// or https://")
    if not parsed.hostname:
        raise ValueError("Proxy URL must include a host")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("Proxy URL must not include a path, query, or fragment")
    return text.rstrip("/")


def mask_proxy_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port:
            host = f"{host}:{parsed.port}"
        if parsed.username:
            userinfo = parsed.username
            if parsed.password is not None:
                userinfo = f"{userinfo}:****"
            host = f"{userinfo}@{host}"
        return urlunsplit((parsed.scheme, host, "", "", ""))
    except (TypeError, ValueError):
        return "configured"


def _resolve_project_path(value: str) -> Path:
    path = Path(str(value or "").strip()).expanduser()
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    return path


def _oauth_auth_file_exists(value: str) -> bool:
    if not str(value or "").strip():
        return False
    try:
        path = _resolve_project_path(value)
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _normalize_provider_id(value: Any) -> str:
    raw = str(value or "").strip().lower()
    cleaned = "".join(ch for ch in raw if ch.isalnum() or ch in {"_", "-", "."})
    return cleaned[:64]


def _normalize_role_id(value: Any) -> str:
    raw = str(value or "").strip().lower()
    cleaned = "".join(ch for ch in raw if ch.isalnum() or ch in {"_", "-", "."})
    return cleaned[:64]


def _load_secret_store() -> dict[str, Any]:
    raw = _load_json_file(_secrets_file_path(), {})
    if not isinstance(raw, dict):
        raw = {}
    providers = raw.get("model_providers")
    if not isinstance(providers, dict):
        providers = {}
    normalized_providers: dict[str, dict[str, str]] = {}
    for provider_id, payload in providers.items():
        safe_id = _normalize_provider_id(provider_id)
        if not safe_id or not isinstance(payload, dict):
            continue
        api_key = str(payload.get("api_key") or "").strip()
        if not api_key:
            continue
        normalized_providers[safe_id] = {"api_key": api_key}
    network_proxy_raw = raw.get("network_proxy")
    network_proxy = network_proxy_raw if isinstance(network_proxy_raw, dict) else {}
    proxy_url = str(network_proxy.get("proxy_url") or "").strip()
    try:
        proxy_url = normalize_proxy_url(proxy_url)
    except ValueError:
        proxy_url = ""
    return {
        "model_providers": normalized_providers,
        "network_proxy": {"proxy_url": proxy_url} if proxy_url else {},
    }


def _write_secret_store(payload: dict[str, Any]) -> None:
    path = _secrets_file_path()
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path = parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
    os.replace(str(tmp_path), str(path))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _get_provider_api_key(provider_id: str, provider_meta: dict[str, Any] | None = None) -> str:
    safe_provider_id = _normalize_provider_id(provider_id)
    if not safe_provider_id:
        return ""
    provider = provider_meta if isinstance(provider_meta, dict) else {}
    source = str(provider.get("api_key_source") or "secret").strip().lower()
    if source == "env":
        env_name = str(provider.get("api_key_env") or "").strip()
        if not env_name:
            return ""
        return str(os.getenv(env_name, "") or "").strip()
    secrets = _load_secret_store()
    provider_payload = ((secrets.get("model_providers") or {}) if isinstance(secrets, dict) else {}).get(safe_provider_id)
    if not isinstance(provider_payload, dict):
        return ""
    return str(provider_payload.get("api_key") or "").strip()


def _clear_provider_api_key(provider_id: str) -> None:
    secrets = _load_secret_store()
    providers = secrets.get("model_providers") if isinstance(secrets.get("model_providers"), dict) else {}
    providers = dict(providers or {})
    providers.pop(_normalize_provider_id(provider_id), None)
    secrets["model_providers"] = providers
    _write_secret_store(secrets)


def _set_provider_api_key(provider_id: str, api_key: str) -> None:
    safe_provider_id = _normalize_provider_id(provider_id)
    if not safe_provider_id:
        return
    secrets = _load_secret_store()
    providers = secrets.get("model_providers") if isinstance(secrets.get("model_providers"), dict) else {}
    providers = dict(providers or {})
    clean_key = str(api_key or "").strip()
    if clean_key:
        providers[safe_provider_id] = {"api_key": clean_key}
    else:
        providers.pop(safe_provider_id, None)
    secrets["model_providers"] = providers
    _write_secret_store(secrets)


def _get_network_proxy_url() -> str:
    secrets = _load_secret_store()
    section = secrets.get("network_proxy") if isinstance(secrets, dict) else {}
    if not isinstance(section, dict):
        return ""
    return str(section.get("proxy_url") or "").strip()


def _set_network_proxy_url(proxy_url: str) -> None:
    normalized = normalize_proxy_url(proxy_url)
    secrets = _load_secret_store()
    secrets["network_proxy"] = {"proxy_url": normalized} if normalized else {}
    _write_secret_store(secrets)


def _clear_network_proxy_url() -> None:
    secrets = _load_secret_store()
    secrets["network_proxy"] = {}
    _write_secret_store(secrets)


def _normalize_host_list(value: Any, fallback: list[str]) -> list[str]:
    raw_items = value if isinstance(value, list) else _split_settings_list_text(value) if isinstance(value, str) else []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        host = str(item or "").strip().lower()
        if not host or any(ch.isspace() for ch in host) or "/" in host or "\\" in host:
            continue
        if host in seen:
            continue
        seen.add(host)
        out.append(host)
    for required in _DEFAULT_PROXY_BYPASS_HOSTS:
        if required not in seen:
            seen.add(required)
            out.append(required)
    return out or list(fallback)


def _to_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value) if math.isfinite(value) else default
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _to_float(value: Any, default: float, min_value: float, max_value: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(min_value, min(max_value, parsed))


def _to_int(value: Any, default: int, min_value: int, max_value: int) -> int:
    try:
        parsed_float = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(parsed_float):
        return default
    parsed = int(parsed_float)
    return max(min_value, min(max_value, parsed))


def _normalize_suffix(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if text.startswith("*."):
        text = text[1:]
    if not text or any(ch.isspace() for ch in text) or "*" in text or "?" in text or "/" in text or "\\" in text:
        return ""
    if not text.startswith("."):
        text = f".{text}"
    if not text.strip("."):
        return ""
    return text


def _split_settings_list_text(value: str) -> list[str]:
    """Split Settings text-list fields from compact inputs or textarea-style lines."""
    text = str(value or "")
    for separator in ("，", "；", ";", "\n", "\r"):
        text = text.replace(separator, ",")
    return [part.strip() for part in text.split(",")]


def _normalize_suffixes(value: Any) -> list[str]:
    raw_items: list[Any] = []
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str):
        raw_items = _split_settings_list_text(value)

    out: list[str] = []
    seen: set[str] = set()
    for raw_item in raw_items:
        suffix = _normalize_suffix(raw_item)
        if not suffix or suffix in seen:
            continue
        seen.add(suffix)
        out.append(suffix)
    return out


def _normalize_choice(value: Any, allowed: set[str], default: str) -> str:
    text = str(value or "").strip().lower()
    return text if text in allowed else default


def _matching_suffix(file_name: str, suffixes: set[str]) -> str:
    """Return the longest configured suffix matched by file_name.

    pathlib's single suffix reports only the final segment (for example, ".gz"
    for "sample.fastq.gz"), but BioLab routing settings explicitly support
    multi-part suffixes. Prefer the longest configured match so diagnostic
    context mirrors the rule that actually routed the file.
    """
    return max((suffix for suffix in suffixes if file_name.endswith(suffix)), key=len, default="")


def _normalize_encodings(value: Any, fallback: list[str]) -> list[str]:
    items: list[str] = []
    if isinstance(value, list):
        items = [item.strip() for item in value if isinstance(item, str)]
    elif isinstance(value, str):
        items = _split_settings_list_text(value)
    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item:
            continue
        try:
            codec_name = codecs.lookup(item).name
        except LookupError:
            continue
        key = codec_name.lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(item)
    return normalized or list(fallback)


def _load_skill_defaults(*, domain: str, visibility_key: str) -> dict[str, dict[str, Any]]:
    skill_root = _PROJECT_ROOT / "backend" / "skills" / domain
    defaults: dict[str, dict[str, Any]] = {}
    if not skill_root.exists():
        return defaults

    for skill_dir in sorted(p for p in skill_root.iterdir() if p.is_dir()):
        skill_json_path = skill_dir / "skill.json"
        if not skill_json_path.exists():
            continue
        try:
            raw = json.loads(skill_json_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        skill_id = str(raw.get("id") or "").strip()
        if not skill_id:
            continue
        function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        try:
            prompt_markdown = (skill_dir / "prompt.md").read_text(encoding="utf-8").strip()
        except Exception:
            prompt_markdown = ""
        try:
            examples_markdown = (skill_dir / "examples.md").read_text(encoding="utf-8").strip()
        except Exception:
            examples_markdown = ""
        defaults[skill_id] = {
            "enabled": _to_bool(raw.get("enabled"), True),
            visibility_key: _to_bool(raw.get(visibility_key), True),
            "display_name": str(raw.get("display_name") or skill_id).strip(),
            "description": str(raw.get("description") or function.get("description") or "").strip(),
            "category": str(raw.get("category") or "").strip(),
            "type": str(raw.get("type") or "").strip(),
            "handler": str(raw.get("handler") or "").strip(),
            "function_name": str(function.get("name") or "").strip(),
            "function_schema": json.loads(json.dumps(function.get("parameters") or {}, ensure_ascii=False))
            if isinstance(function.get("parameters"), dict)
            else {},
            "prompt_markdown": prompt_markdown,
            "examples_markdown": examples_markdown,
        }
    return defaults


def _normalize_settings(raw: Any) -> dict[str, Any]:
    base = _deep_copy(DEFAULT_APP_SETTINGS)
    source = raw if isinstance(raw, dict) else {}

    biolab_raw = source.get("biolab_context_routing")
    biolab_src = biolab_raw if isinstance(biolab_raw, dict) else {}
    biolab_dst = base["biolab_context_routing"]

    biolab_dst["enable_full_read"] = _to_bool(
        biolab_src.get("enable_full_read"),
        default=bool(biolab_dst["enable_full_read"]),
    )
    biolab_dst["full_read_suffixes"] = _normalize_suffixes(
        biolab_src.get("full_read_suffixes", biolab_dst["full_read_suffixes"])
    ) or list(DEFAULT_APP_SETTINGS["biolab_context_routing"]["full_read_suffixes"])
    biolab_dst["force_meta_suffixes"] = _normalize_suffixes(
        biolab_src.get("force_meta_suffixes", biolab_dst["force_meta_suffixes"])
    ) or list(DEFAULT_APP_SETTINGS["biolab_context_routing"]["force_meta_suffixes"])
    biolab_dst["max_full_read_mb"] = _to_float(
        biolab_src.get("max_full_read_mb"),
        default=float(biolab_dst["max_full_read_mb"]),
        min_value=0.1,
        max_value=50.0,
    )
    biolab_dst["max_full_read_tokens"] = _to_int(
        biolab_src.get("max_full_read_tokens"),
        default=int(biolab_dst["max_full_read_tokens"]),
        min_value=500,
        max_value=200000,
    )
    biolab_dst["decode_encodings"] = _normalize_encodings(
        biolab_src.get("decode_encodings"),
        fallback=list(DEFAULT_APP_SETTINGS["biolab_context_routing"]["decode_encodings"]),
    )

    budget_raw = source.get("biolab_token_budgets")
    budget_src = budget_raw if isinstance(budget_raw, dict) else {}
    budget_dst = base["biolab_token_budgets"]
    for key in ("primary_worker", "worker"):
        budget_dst[key] = _to_int(
            budget_src.get(key),
            default=int(budget_dst[key]),
            min_value=1000,
            max_value=200000,
        )

    strategy_raw = source.get("biolab_context_strategy")
    strategy_src = strategy_raw if isinstance(strategy_raw, dict) else {}
    strategy_dst = base["biolab_context_strategy"]
    strategy_dst["use_structured_cards"] = _to_bool(
        strategy_src.get("use_structured_cards"),
        default=bool(strategy_dst["use_structured_cards"]),
    )
    strategy_dst["max_cards_per_call"] = _to_int(
        strategy_src.get("max_cards_per_call"),
        default=int(strategy_dst["max_cards_per_call"]),
        min_value=1,
        max_value=64,
    )
    strategy_dst["max_card_chars"] = _to_int(
        strategy_src.get("max_card_chars"),
        default=int(strategy_dst["max_card_chars"]),
        min_value=200,
        max_value=6000,
    )
    strategy_dst["enable_plan_diff"] = _to_bool(
        strategy_src.get("enable_plan_diff"),
        default=bool(strategy_dst["enable_plan_diff"]),
    )

    worker_resources_raw = source.get("worker_resources")
    worker_resources_src = worker_resources_raw if isinstance(worker_resources_raw, dict) else {}
    worker_resources_dst = base["worker_resources"]
    worker_resources_dst["memory_limit_gb"] = _to_int(
        worker_resources_src.get("memory_limit_gb"),
        default=int(worker_resources_dst["memory_limit_gb"]),
        min_value=1,
        max_value=1024,
    )

    memory_raw = source.get("biolab_memory")
    memory_src = memory_raw if isinstance(memory_raw, dict) else {}
    memory_dst = base["biolab_memory"]
    memory_global_src = memory_src.get("global_policy") if isinstance(memory_src.get("global_policy"), dict) else {}
    memory_short_src = memory_src.get("short_term") if isinstance(memory_src.get("short_term"), dict) else {}
    memory_long_src = memory_src.get("long_term") if isinstance(memory_src.get("long_term"), dict) else {}

    primary_worker_short_src = (
        memory_short_src.get("primary_worker")
        if isinstance(memory_short_src.get("primary_worker"), dict)
        else memory_short_src.get("drbio")
        if isinstance(memory_short_src.get("drbio"), dict)
        else {}
    )
    worker_chat_short_src = (
        memory_short_src.get("worker_chat") if isinstance(memory_short_src.get("worker_chat"), dict) else {}
    )
    aichat_short_src = memory_short_src.get("aichat") if isinstance(memory_short_src.get("aichat"), dict) else {}

    primary_worker_long_src = (
        memory_long_src.get("primary_worker")
        if isinstance(memory_long_src.get("primary_worker"), dict)
        else memory_long_src.get("drbio")
        if isinstance(memory_long_src.get("drbio"), dict)
        else {}
    )
    worker_long_src = memory_long_src.get("worker") if isinstance(memory_long_src.get("worker"), dict) else {}

    memory_dst["global_policy"]["enable_memory_system"] = _to_bool(
        memory_global_src.get("enable_memory_system"),
        default=bool(memory_dst["global_policy"]["enable_memory_system"]),
    )

    memory_dst["short_term"]["primary_worker"]["enabled"] = _to_bool(
        primary_worker_short_src.get("enabled"),
        default=True,
    )
    memory_dst["short_term"]["primary_worker"]["enable_compaction"] = _to_bool(
        primary_worker_short_src.get("enable_compaction"),
        default=_to_bool(
            memory_src.get("enable_context_compaction"),
            default=bool(memory_dst["short_term"]["primary_worker"]["enable_compaction"]),
        ),
    )
    memory_dst["short_term"]["primary_worker"]["recent_context_tokens"] = _to_int(
        primary_worker_short_src.get("recent_context_tokens"),
        default=_to_int(
            memory_src.get("recent_context_tokens"),
            default=int(memory_dst["short_term"]["primary_worker"]["recent_context_tokens"]),
            min_value=500,
            max_value=200000,
        ),
        min_value=500,
        max_value=200000,
    )
    memory_dst["short_term"]["primary_worker"]["compact_trigger_tokens"] = _to_int(
        primary_worker_short_src.get("compact_trigger_tokens"),
        default=_to_int(
            memory_src.get("compact_trigger_tokens"),
            default=int(memory_dst["short_term"]["primary_worker"]["compact_trigger_tokens"]),
            min_value=500,
            max_value=200000,
        ),
        min_value=500,
        max_value=200000,
    )
    memory_dst["short_term"]["primary_worker"]["compact_input_max_tokens"] = _to_int(
        primary_worker_short_src.get("compact_input_max_tokens"),
        default=_to_int(
            memory_src.get("compact_input_max_tokens"),
            default=int(memory_dst["short_term"]["primary_worker"]["compact_input_max_tokens"]),
            min_value=1000,
            max_value=200000,
        ),
        min_value=1000,
        max_value=200000,
    )

    memory_dst["short_term"]["worker_chat"]["enabled"] = _to_bool(
        worker_chat_short_src.get("enabled"),
        default=bool(memory_dst["short_term"]["worker_chat"]["enabled"]),
    )
    memory_dst["short_term"]["worker_chat"]["max_history_turns"] = _to_int(
        worker_chat_short_src.get("max_history_turns"),
        default=int(memory_dst["short_term"]["worker_chat"]["max_history_turns"]),
        min_value=0,
        max_value=64,
    )

    memory_dst["short_term"]["aichat"]["enabled"] = _to_bool(
        aichat_short_src.get("enabled"),
        default=bool(memory_dst["short_term"]["aichat"]["enabled"]),
    )
    memory_dst["short_term"]["aichat"]["max_history_turns"] = _to_int(
        aichat_short_src.get("max_history_turns"),
        default=int(memory_dst["short_term"]["aichat"]["max_history_turns"]),
        min_value=0,
        max_value=64,
    )

    memory_dst["long_term"]["primary_worker"]["search_enabled"] = _to_bool(
        primary_worker_long_src.get("search_enabled"),
        default=_to_bool(
            memory_src.get("enable_primary_worker_memory_search"),
            default=bool(memory_dst["long_term"]["primary_worker"]["search_enabled"]),
        ),
    )
    memory_dst["long_term"]["primary_worker"]["search_results"] = _to_int(
        primary_worker_long_src.get("search_results"),
        default=_to_int(
            memory_src.get("primary_worker_memory_results"),
            default=int(memory_dst["long_term"]["primary_worker"]["search_results"]),
            min_value=0,
            max_value=20,
        ),
        min_value=0,
        max_value=20,
    )
    memory_dst["long_term"]["primary_worker"]["write_enabled"] = _to_bool(
        primary_worker_long_src.get("write_enabled"),
        default=_to_bool(
            memory_src.get("enable_primary_worker_memory_write"),
            default=bool(memory_dst["long_term"]["primary_worker"]["write_enabled"]),
        ),
    )

    memory_dst["long_term"]["worker"]["search_enabled"] = _to_bool(
        worker_long_src.get("search_enabled"),
        default=_to_bool(
            memory_src.get("enable_worker_memory_recall"),
            default=bool(memory_dst["long_term"]["worker"]["search_enabled"]),
        ),
    )
    memory_dst["long_term"]["worker"]["search_results"] = _to_int(
        worker_long_src.get("search_results"),
        default=_to_int(
            memory_src.get("worker_memory_results"),
            default=int(memory_dst["long_term"]["worker"]["search_results"]),
            min_value=0,
            max_value=20,
        ),
        min_value=0,
        max_value=20,
    )
    memory_dst["long_term"]["worker"]["write_enabled"] = _to_bool(
        worker_long_src.get("write_enabled"),
        default=bool(memory_dst["long_term"]["worker"]["write_enabled"]),
    )
    memory_dst["long_term"]["worker"]["write_successes"] = _to_bool(
        worker_long_src.get("write_successes"),
        default=bool(memory_dst["long_term"]["worker"]["write_successes"]),
    )
    memory_dst["long_term"]["worker"]["write_failures"] = _to_bool(
        worker_long_src.get("write_failures"),
        default=bool(memory_dst["long_term"]["worker"]["write_failures"]),
    )

    for section_key, domain, visibility_key in (
        # Keep the persisted settings key for backward compatibility while
        # loading defaults from the renamed project-scope skill directory.
        ("biolab_skills", "project", "visible_to_pi"),
        ("worker_skills", "worker", "visible_to_worker"),
    ):
        skill_defaults = _load_skill_defaults(domain=domain, visibility_key=visibility_key)
        skills_raw = source.get(section_key)
        skills_src = skills_raw if isinstance(skills_raw, dict) else {}
        skills_dst: dict[str, Any] = {}
        for skill_id, meta in skill_defaults.items():
            skill_override = skills_src.get(skill_id)
            skill_src = skill_override if isinstance(skill_override, dict) else {}
            skills_dst[skill_id] = {
                "enabled": _to_bool(skill_src.get("enabled"), bool(meta.get("enabled", True))),
                visibility_key: _to_bool(skill_src.get(visibility_key), bool(meta.get(visibility_key, True))),
                "display_name": str(meta.get("display_name") or skill_id).strip(),
                "description": str(meta.get("description") or "").strip(),
                "category": str(meta.get("category") or "").strip(),
                "type": str(meta.get("type") or "").strip(),
                "handler": str(meta.get("handler") or "").strip(),
                "function_name": str(meta.get("function_name") or "").strip(),
                "function_schema": json.loads(json.dumps(meta.get("function_schema") or {}, ensure_ascii=False))
                if isinstance(meta.get("function_schema"), dict)
                else {},
                "prompt_markdown": str(meta.get("prompt_markdown") or "").strip(),
                "examples_markdown": str(meta.get("examples_markdown") or "").strip(),
            }
        base[section_key] = skills_dst

    worker_runtime_raw = source.get("worker_skill_runtime")
    worker_runtime_src = worker_runtime_raw if isinstance(worker_runtime_raw, dict) else {}
    worker_runtime_dst = base["worker_skill_runtime"]
    worker_runtime_dst["chat_max_sections"] = _to_int(
        worker_runtime_src.get("chat_max_sections"),
        default=int(worker_runtime_dst["chat_max_sections"]),
        min_value=1,
        max_value=32,
    )
    worker_runtime_dst["chat_max_chars"] = _to_int(
        worker_runtime_src.get("chat_max_chars"),
        default=int(worker_runtime_dst["chat_max_chars"]),
        min_value=500,
        max_value=20000,
    )
    worker_runtime_dst["execution_max_sections"] = _to_int(
        worker_runtime_src.get("execution_max_sections"),
        default=int(worker_runtime_dst["execution_max_sections"]),
        min_value=1,
        max_value=32,
    )
    worker_runtime_dst["execution_max_chars"] = _to_int(
        worker_runtime_src.get("execution_max_chars"),
        default=int(worker_runtime_dst["execution_max_chars"]),
        min_value=500,
        max_value=20000,
    )
    worker_runtime_dst["allow_repo_install"] = _to_bool(
        worker_runtime_src.get("allow_repo_install"),
        default=bool(worker_runtime_dst["allow_repo_install"]),
    )
    worker_runtime_dst["allow_repo_ingest"] = _to_bool(
        worker_runtime_src.get("allow_repo_ingest"),
        default=bool(worker_runtime_dst["allow_repo_ingest"]),
    )

    repo_skill_raw = source.get("worker_repo_skill_defaults")
    repo_skill_src = repo_skill_raw if isinstance(repo_skill_raw, dict) else {}
    repo_skill_dst = base["worker_repo_skill_defaults"]
    repo_skill_dst["default_repo_language"] = _normalize_choice(
        repo_skill_src.get("default_repo_language"),
        {"auto", "python", "r"},
        str(repo_skill_dst["default_repo_language"]),
    )
    repo_skill_dst["description_max_chars"] = _to_int(
        repo_skill_src.get("description_max_chars"),
        default=int(repo_skill_dst["description_max_chars"]),
        min_value=80,
        max_value=1000,
    )
    repo_skill_dst["prompt_markdown_max_chars"] = _to_int(
        repo_skill_src.get("prompt_markdown_max_chars"),
        default=int(repo_skill_dst["prompt_markdown_max_chars"]),
        min_value=1000,
        max_value=20000,
    )
    repo_skill_dst["examples_markdown_max_chars"] = _to_int(
        repo_skill_src.get("examples_markdown_max_chars"),
        default=int(repo_skill_dst["examples_markdown_max_chars"]),
        min_value=500,
        max_value=12000,
    )
    repo_skill_dst["include_local_skills_in_execution"] = _to_bool(
        repo_skill_src.get("include_local_skills_in_execution"),
        default=bool(repo_skill_dst["include_local_skills_in_execution"]),
    )

    execution_session_raw = source.get("worker_execution_session")
    base["worker_execution_session"] = _normalize_execution_session_section(execution_session_raw)

    proxy_raw = source.get("network_proxy")
    proxy_src = proxy_raw if isinstance(proxy_raw, dict) else {}
    proxy_dst = base["network_proxy"]
    stored_proxy_url = _get_network_proxy_url()
    proxy_dst["enabled"] = _to_bool(
        proxy_src.get("enabled"),
        default=bool(proxy_dst["enabled"]),
    )
    proxy_dst["apply_to_workers"] = _to_bool(
        proxy_src.get("apply_to_workers"),
        default=bool(proxy_dst["apply_to_workers"]),
    )
    proxy_dst["bypass_hosts"] = _normalize_host_list(
        proxy_src.get("bypass_hosts"),
        fallback=list(DEFAULT_APP_SETTINGS["network_proxy"]["bypass_hosts"]),
    )
    proxy_dst["has_proxy_url"] = bool(stored_proxy_url)
    proxy_dst["proxy_url_masked"] = mask_proxy_url(stored_proxy_url)

    provider_defaults = _deep_copy(DEFAULT_APP_SETTINGS["model_providers"])
    providers_raw = source.get("model_providers")
    providers_src = providers_raw if isinstance(providers_raw, dict) else {}
    providers_dst: dict[str, dict[str, Any]] = {}
    seen_provider_ids: set[str] = set()
    for provider_id in list(provider_defaults.keys()) + list(providers_src.keys()):
        safe_provider_id = _normalize_provider_id(provider_id)
        if safe_provider_id == "local_codex_cli":
            safe_provider_id = _DEFAULT_OPENAI_CODEX_PROVIDER_ID
        if not safe_provider_id or safe_provider_id in seen_provider_ids:
            continue
        seen_provider_ids.add(safe_provider_id)
        provider_default = provider_defaults.get(provider_id)
        if not isinstance(provider_default, dict):
            provider_default = provider_defaults.get(safe_provider_id)
        provider_src_raw = providers_src.get(provider_id)
        if not isinstance(provider_src_raw, dict):
            provider_src_raw = providers_src.get(safe_provider_id)
        provider_src = provider_src_raw if isinstance(provider_src_raw, dict) else {}
        provider_default = provider_default if isinstance(provider_default, dict) else {}
        display_name = str(
            provider_src.get("display_name")
            or provider_default.get("display_name")
            or safe_provider_id
        ).strip()
        raw_provider_type = str(provider_src.get("provider_type") or provider_default.get("provider_type") or "").strip().lower()
        if raw_provider_type == "codex_cli":
            raw_provider_type = "openai_codex_oauth"
        provider_type = _normalize_choice(
            raw_provider_type,
            {"openai_compatible", "azure_openai", "openai_codex_oauth", "anthropic", "claude_code", "gemini"},
            str(provider_default.get("provider_type") or "openai_compatible"),
        )
        # Migration guard: the built-in Codex OAuth provider must never be
        # normalized back to a plain OpenAI-compatible API-key provider. Older
        # persisted settings may have saved default_openai_codex with
        # provider_type=openai_compatible, which breaks Codex OAuth routes by
        # requiring an API key.
        if safe_provider_id == _DEFAULT_OPENAI_CODEX_PROVIDER_ID:
            provider_type = "openai_codex_oauth"
        base_url = str(provider_src.get("base_url") or provider_default.get("base_url") or "").strip()
        api_version = str(provider_src.get("api_version") or provider_default.get("api_version") or "").strip()
        api_key_source = _normalize_choice(
            provider_src.get("api_key_source"),
            {"env", "secret", "none"},
            str(provider_default.get("api_key_source") or "env"),
        )
        if provider_type in {"openai_codex_oauth", "claude_code"}:
            api_key_source = "none"
        api_key_env = str(provider_src.get("api_key_env") or provider_default.get("api_key_env") or "").strip()
        command = str(provider_src.get("command") or provider_default.get("command") or "").strip()
        oauth_auth_file = str(provider_src.get("oauth_auth_file") or provider_src.get("auth_file") or provider_default.get("oauth_auth_file") or "").strip()
        enabled = _to_bool(provider_src.get("enabled"), _to_bool(provider_default.get("enabled"), True))
        api_key = _get_provider_api_key(
            safe_provider_id,
            {
                "api_key_source": api_key_source,
                "api_key_env": api_key_env,
            },
        )
        has_auth = _oauth_auth_file_exists(oauth_auth_file) if provider_type == "openai_codex_oauth" else bool(api_key)
        providers_dst[safe_provider_id] = {
            "display_name": display_name or safe_provider_id,
            "provider_type": provider_type,
            "provider_family": str(provider_src.get("provider_family") or provider_default.get("provider_family") or "").strip(),
            "test_model": str(provider_src.get("test_model") or "").strip(),
            "base_url": base_url,
            "api_version": api_version,
            "api_key_source": api_key_source,
            "api_key_env": api_key_env,
            "command": command,
            "oauth_auth_file": oauth_auth_file,
            "claude_config_dir": str(provider_src.get("claude_config_dir") or "instance/claude-code").strip() if provider_type == "claude_code" else "",
            "enabled": enabled,
            "has_api_key": has_auth,
            "api_key_masked": _mask_secret(api_key),
        }
        from .model_provider_registry import provider_family
        providers_dst[safe_provider_id]["provider_family"] = provider_family(providers_dst[safe_provider_id])
    base["model_providers"] = providers_dst

    route_defaults = _deep_copy(DEFAULT_APP_SETTINGS["model_routes"])
    routes_raw = source.get("model_routes")
    routes_src = dict(routes_raw) if isinstance(routes_raw, dict) else {}
    # Migration: old BioLab/WorkerCenter worker route was named `biolab_worker`.
    # Keep one shared user-facing role route named `worker` and copy old settings
    # forward so existing provider/model choices are preserved.
    if "worker" not in routes_src and "biolab_worker" in routes_src:
        routes_src["worker"] = routes_src.get("biolab_worker")
    routes_src.pop("biolab_worker", None)
    routes_dst: dict[str, dict[str, Any]] = {}
    seen_route_ids: set[str] = set()
    default_provider_id = next(iter(providers_dst.keys()), _DEFAULT_OPENAI_PROVIDER_ID)
    for route_id in list(route_defaults.keys()) + list(routes_src.keys()):
        safe_route_id = _normalize_role_id(route_id)
        if safe_route_id in {"aichat", "biolab_pi", "biolab_allocator", "biolab_primary_worker", "biolab_fast", "biolab_worker", "metadata", "repo_skill", "workflow_pdf", "workflow_planner"}:
            # Drop-only migration guard: removed BioLab routes must not be re-emitted
            # from older persisted settings.
            continue
        if not safe_route_id or safe_route_id in seen_route_ids:
            continue
        seen_route_ids.add(safe_route_id)
        route_default = route_defaults.get(route_id)
        if not isinstance(route_default, dict):
            route_default = route_defaults.get(safe_route_id)
        route_src_raw = routes_src.get(route_id)
        if not isinstance(route_src_raw, dict):
            route_src_raw = routes_src.get(safe_route_id)
        route_src = route_src_raw if isinstance(route_src_raw, dict) else {}
        route_default = route_default if isinstance(route_default, dict) else {}
        raw_provider_id = route_src.get("provider_id") or route_default.get("provider_id") or default_provider_id
        if str(raw_provider_id or "").strip() == "local_codex_cli":
            raw_provider_id = _DEFAULT_OPENAI_CODEX_PROVIDER_ID
        provider_id = _normalize_provider_id(raw_provider_id) or default_provider_id
        if provider_id not in providers_dst:
            provider_id = default_provider_id
        routes_dst[safe_route_id] = {
            "display_name": str(route_src.get("display_name") or route_default.get("display_name") or safe_route_id).strip()
            or safe_route_id,
            "provider_id": provider_id,
            "model": str(route_src.get("model") or route_default.get("model") or "").strip(),
            "enabled": _to_bool(route_src.get("enabled"), _to_bool(route_default.get("enabled"), True)),
        }
    base["model_routes"] = routes_dst

    return base


def get_app_settings() -> dict[str, Any]:
    with _LOCK:
        path = _settings_file_path()
        if not path.exists():
            return _normalize_settings(DEFAULT_APP_SETTINGS)

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # A transient/malformed read must not reset proxy/model settings.
            raise ValueError("Settings file could not be read; existing configuration was not changed") from exc
        if not isinstance(raw, dict):
            raise ValueError("Settings file must contain an object; existing configuration was not changed")
        # Normalize legacy fields in memory. Reads must never write an older
        # snapshot over a concurrent Backend/Runner settings update.
        return _normalize_settings(raw)


@contextmanager
def _settings_write_guard():
    """Serialize settings + secret read/modify/write across app processes.

    Lock stable sidecar inodes, not JSON files replaced by atomic writes.
    Keep provider-map replacement semantics (including explicit removal).
    """
    with _LOCK, ExitStack() as stack:
        paths = sorted({_settings_file_path().absolute(), _secrets_file_path().absolute()})
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = stack.enter_context(path.with_name('.' + path.name + '.lock').open('a+b'))
            if os.name == 'nt':
                import msvcrt
                if handle.tell() == 0:
                    handle.write(b'0')
                    handle.flush()
                def acquire(handle=handle):
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                def release(handle=handle):
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                def acquire(handle=handle):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                def release(handle=handle):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            deadline = time.monotonic() + 10
            while True:
                try:
                    acquire()
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Settings are being saved by another process; retry shortly")
                    time.sleep(0.01)
                except OSError as exc:
                    if os.name != 'nt' or (getattr(exc, 'winerror', None) not in {33, 36}
                                          and exc.errno not in {errno.EACCES, errno.EAGAIN}):
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Settings are being saved by another process; retry shortly") from exc
                    time.sleep(0.01)
            stack.callback(release)
        yield


def _write_settings_file(path: Path, settings: dict[str, Any]) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path = parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    payload = json.dumps(settings, ensure_ascii=False, indent=2)
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(payload)
    os.replace(str(tmp_path), str(path))


def update_app_settings(patch: Any, *, _lock_held: bool = False) -> dict[str, Any]:
    """Apply a settings patch. _lock_held is for a caller already inside our write guard."""
    if not isinstance(patch, dict):
        raise ValueError("settings payload must be a JSON object")

    with (nullcontext() if _lock_held else _settings_write_guard()):
        current = get_app_settings()
        merged = _deep_copy(current)
        for key, value in patch.items():
            # A proxy toggle/cache change must not reset sibling fields.
            # Other maps retain their public replacement/removal semantics.
            merged[key] = {**merged[key], **value} if key == 'network_proxy' and isinstance(value, dict) else value
        normalized = _normalize_settings(merged)
        proxy_patch = patch.get('network_proxy')
        proxy_patch = proxy_patch if isinstance(proxy_patch, dict) else {}
        if proxy_patch:
            candidate = '' if proxy_patch.get('clear_proxy_url') else _get_network_proxy_url()
            if not proxy_patch.get('clear_proxy_url') and str(proxy_patch.get('proxy_url') or '').strip():
                candidate = normalize_proxy_url(proxy_patch['proxy_url'])
            if normalized['network_proxy']['enabled'] and not candidate:
                # Validate before altering the secret store, including clear.
                raise ValueError("Enter an HTTP/HTTPS proxy URL before enabling the proxy")
        provider_patch_raw = patch.get("model_providers")
        provider_patch = provider_patch_raw if isinstance(provider_patch_raw, dict) else {}
        for provider_id, payload in provider_patch.items():
            safe_provider_id = _normalize_provider_id(provider_id)
            if not safe_provider_id or not isinstance(payload, dict):
                continue
            target_provider = normalized.get("model_providers", {}).get(safe_provider_id)
            if not isinstance(target_provider, dict):
                continue
            source_mode = str(target_provider.get("api_key_source") or "env").strip().lower()
            if source_mode != "secret":
                if payload.get("clear_api_key") or "api_key" in payload:
                    _clear_provider_api_key(safe_provider_id)
                continue
            if payload.get("clear_api_key"):
                _clear_provider_api_key(safe_provider_id)
            elif "api_key" in payload:
                _set_provider_api_key(safe_provider_id, str(payload.get("api_key") or "").strip())
        proxy_patch_raw = patch.get("network_proxy")
        proxy_patch = proxy_patch_raw if isinstance(proxy_patch_raw, dict) else {}
        if proxy_patch:
            if proxy_patch.get("clear_proxy_url"):
                _clear_network_proxy_url()
            elif "proxy_url" in proxy_patch:
                candidate = str(proxy_patch.get("proxy_url") or "").strip()
                if candidate:
                    _set_network_proxy_url(candidate)
            proxy_section = normalized.get("network_proxy")
            if (
                isinstance(proxy_section, dict)
                and _to_bool(proxy_section.get("enabled"), False)
                and not _get_network_proxy_url()
            ):
                raise ValueError("Enter an HTTP/HTTPS proxy URL before enabling the proxy")
            normalized = _normalize_settings(normalized)
        _write_settings_file(_settings_file_path(), normalized)
        _LOG.info(
            "App settings saved sections=%s proxy_enabled=%s->%s apply_to_workers=%s->%s",
            sorted(patch), current['network_proxy']['enabled'], normalized['network_proxy']['enabled'],
            current['network_proxy']['apply_to_workers'], normalized['network_proxy']['apply_to_workers'],
        )
        return _normalize_settings(normalized)


def reset_app_settings() -> dict[str, Any]:
    with _settings_write_guard():
        normalized = _normalize_settings(DEFAULT_APP_SETTINGS)
        _write_secret_store({"model_providers": {}, "network_proxy": {}})
        _write_settings_file(_settings_file_path(), normalized)
        _LOG.warning("App settings explicitly reset to defaults")
        return normalized


def get_model_provider_settings() -> dict[str, dict[str, Any]]:
    settings = get_app_settings()
    section = settings.get("model_providers")
    if not isinstance(section, dict):
        return {}
    return json.loads(json.dumps(section, ensure_ascii=False))


def get_network_proxy_settings(*, include_secret: bool = False) -> dict[str, Any]:
    settings = get_app_settings()
    section = settings.get("network_proxy")
    if not isinstance(section, dict):
        section = _deep_copy(DEFAULT_APP_SETTINGS["network_proxy"])
    out = json.loads(json.dumps(section, ensure_ascii=False))
    if include_secret:
        out["proxy_url"] = _get_network_proxy_url()
    return out


def get_model_route_settings() -> dict[str, dict[str, Any]]:
    settings = get_app_settings()
    section = settings.get("model_routes")
    if not isinstance(section, dict):
        return {}
    return json.loads(json.dumps(section, ensure_ascii=False))


def get_model_provider_setting(provider_id: str) -> dict[str, Any]:
    providers = get_model_provider_settings()
    return providers.get(_normalize_provider_id(provider_id), {})


def resolve_provider_api_key(provider_id: str, provider: dict[str, Any]) -> str:
    """One credential resolver for probes and runtime, without returning secrets to UI.

Unsaved keys are allowed for an explicit Test. A blank draft means reuse the
saved secret or named environment variable, not an empty Authorization header.
"""
    if provider.get("clear_api_key"):
        return ""
    draft = str(provider.get("api_key") or "").strip()
    return draft or _get_provider_api_key(provider_id, provider)


def get_model_route_setting(role_id: str) -> dict[str, Any]:
    routes = get_model_route_settings()
    return routes.get(_normalize_role_id(role_id), {})


def resolve_model_route(role_id: str) -> dict[str, Any]:
    safe_role_id = _normalize_role_id(role_id)
    routes = get_model_route_settings()
    route = routes.get(safe_role_id, {})
    if not route:
        raise ValueError(f"Unknown model route: {role_id}")
    if not _to_bool(route.get("enabled"), True):
        raise ValueError(f"Model route disabled: {safe_role_id}")
    provider_id = _normalize_provider_id(route.get("provider_id"))
    providers = get_model_provider_settings()
    provider = providers.get(provider_id, {})
    if not provider:
        raise ValueError(f"Provider not found for route {safe_role_id}: {provider_id}")
    if not _to_bool(provider.get("enabled"), True):
        raise ValueError(f"Provider disabled for route {safe_role_id}: {provider_id}")
    api_key = _get_provider_api_key(provider_id, provider)
    return {
        "role_id": safe_role_id,
        "display_name": str(route.get("display_name") or safe_role_id).strip() or safe_role_id,
        "model": str(route.get("model") or "").strip(),
        "provider_id": provider_id,
        "provider": json.loads(json.dumps(provider, ensure_ascii=False)),
        "base_url": str(provider.get("base_url") or "").strip(),
        "api_version": str(provider.get("api_version") or "").strip(),
        "api_key": api_key,
        "provider_type": str(provider.get("provider_type") or "openai_compatible").strip(),
        "command": str(provider.get("command") or "").strip(),
    }


def get_biolab_context_routing_settings() -> dict[str, Any]:
    settings = get_app_settings()
    section = settings.get("biolab_context_routing")
    if not isinstance(section, dict):
        return _deep_copy(DEFAULT_APP_SETTINGS["biolab_context_routing"])
    return section


def get_biolab_token_budgets_settings() -> dict[str, int]:
    settings = get_app_settings()
    section = settings.get("biolab_token_budgets")
    if not isinstance(section, dict):
        return _deep_copy(DEFAULT_APP_SETTINGS["biolab_token_budgets"])
    out = _deep_copy(DEFAULT_APP_SETTINGS["biolab_token_budgets"])
    for key in ("primary_worker", "worker"):
        out[key] = _to_int(section.get(key), int(out[key]), 1000, 200000)
    return out


def get_biolab_context_strategy_settings() -> dict[str, Any]:
    settings = get_app_settings()
    section = settings.get("biolab_context_strategy")
    if not isinstance(section, dict):
        return _deep_copy(DEFAULT_APP_SETTINGS["biolab_context_strategy"])
    out = _deep_copy(DEFAULT_APP_SETTINGS["biolab_context_strategy"])
    out["use_structured_cards"] = _to_bool(section.get("use_structured_cards"), bool(out["use_structured_cards"]))
    out["max_cards_per_call"] = _to_int(section.get("max_cards_per_call"), int(out["max_cards_per_call"]), 1, 64)
    out["max_card_chars"] = _to_int(section.get("max_card_chars"), int(out["max_card_chars"]), 200, 6000)
    out["enable_plan_diff"] = _to_bool(section.get("enable_plan_diff"), bool(out["enable_plan_diff"]))
    return out


def get_biolab_memory_settings() -> dict[str, Any]:
    settings = get_app_settings()
    section = settings.get("biolab_memory")
    if not isinstance(section, dict):
        out = _deep_copy(DEFAULT_APP_SETTINGS["biolab_memory"])
    else:
        out = _normalize_settings({"biolab_memory": section})["biolab_memory"]

    global_enabled = _to_bool(out.get("global_policy", {}).get("enable_memory_system"), True)
    worker_chat_short = out.get("short_term", {}).get("worker_chat", {})
    aichat_short = out.get("short_term", {}).get("aichat", {})
    primary_worker_long = out.get("long_term", {}).get("primary_worker", {})
    worker_long = out.get("long_term", {}).get("worker", {})

    # Compatibility keys for existing call sites.
    out["enable_primary_worker_memory_search"] = global_enabled and _to_bool(primary_worker_long.get("search_enabled"), True)
    out["primary_worker_memory_results"] = _to_int(primary_worker_long.get("search_results"), 3, 0, 20)
    out["enable_primary_worker_memory_write"] = global_enabled and _to_bool(primary_worker_long.get("write_enabled"), True)
    out["enable_worker_memory_recall"] = global_enabled and _to_bool(worker_long.get("search_enabled"), True)
    out["worker_memory_results"] = _to_int(worker_long.get("search_results"), 2, 0, 20)
    out["enable_worker_memory_write"] = global_enabled and _to_bool(worker_long.get("write_enabled"), True)
    out["enable_worker_memory_write_successes"] = global_enabled and _to_bool(
        worker_long.get("write_successes"),
        True,
    )
    out["enable_worker_memory_write_failures"] = global_enabled and _to_bool(
        worker_long.get("write_failures"),
        True,
    )
    out["enable_worker_chat_short_term"] = global_enabled and _to_bool(worker_chat_short.get("enabled"), True)
    out["worker_chat_max_history_turns"] = _to_int(worker_chat_short.get("max_history_turns"), 16, 0, 64)
    out["enable_aichat_short_term"] = global_enabled and _to_bool(aichat_short.get("enabled"), True)
    out["aichat_max_history_turns"] = _to_int(aichat_short.get("max_history_turns"), 10, 0, 64)
    return out


def get_biolab_skill_settings() -> dict[str, dict[str, Any]]:
    settings = get_app_settings()
    section = settings.get("biolab_skills")
    if not isinstance(section, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for skill_id, value in section.items():
        if not isinstance(value, dict):
            continue
        out[str(skill_id)] = {
            "enabled": _to_bool(value.get("enabled"), True),
            "visible_to_pi": _to_bool(value.get("visible_to_pi"), True),
            "display_name": str(value.get("display_name") or skill_id).strip(),
            "description": str(value.get("description") or "").strip(),
            "category": str(value.get("category") or "").strip(),
            "type": str(value.get("type") or "").strip(),
            "handler": str(value.get("handler") or "").strip(),
            "function_name": str(value.get("function_name") or "").strip(),
            "function_schema": json.loads(json.dumps(value.get("function_schema") or {}, ensure_ascii=False))
            if isinstance(value.get("function_schema"), dict)
            else {},
            "prompt_markdown": str(value.get("prompt_markdown") or "").strip(),
            "examples_markdown": str(value.get("examples_markdown") or "").strip(),
        }
    return out


def get_worker_skill_settings() -> dict[str, dict[str, Any]]:
    settings = get_app_settings()
    section = settings.get("worker_skills")
    if not isinstance(section, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for skill_id, value in section.items():
        if not isinstance(value, dict):
            continue
        out[str(skill_id)] = {
            "enabled": _to_bool(value.get("enabled"), True),
            "visible_to_worker": _to_bool(value.get("visible_to_worker"), True),
            "display_name": str(value.get("display_name") or skill_id).strip(),
            "description": str(value.get("description") or "").strip(),
            "category": str(value.get("category") or "").strip(),
            "type": str(value.get("type") or "").strip(),
            "handler": str(value.get("handler") or "").strip(),
            "function_name": str(value.get("function_name") or "").strip(),
            "function_schema": json.loads(json.dumps(value.get("function_schema") or {}, ensure_ascii=False))
            if isinstance(value.get("function_schema"), dict)
            else {},
            "prompt_markdown": str(value.get("prompt_markdown") or "").strip(),
            "examples_markdown": str(value.get("examples_markdown") or "").strip(),
        }
    return out


def get_worker_skill_runtime_settings() -> dict[str, Any]:
    settings = get_app_settings()
    section = settings.get("worker_skill_runtime")
    if not isinstance(section, dict):
        return _deep_copy(DEFAULT_APP_SETTINGS["worker_skill_runtime"])
    out = _deep_copy(DEFAULT_APP_SETTINGS["worker_skill_runtime"])
    out["chat_max_sections"] = _to_int(section.get("chat_max_sections"), int(out["chat_max_sections"]), 1, 32)
    out["chat_max_chars"] = _to_int(section.get("chat_max_chars"), int(out["chat_max_chars"]), 500, 20000)
    out["execution_max_sections"] = _to_int(
        section.get("execution_max_sections"),
        int(out["execution_max_sections"]),
        1,
        32,
    )
    out["execution_max_chars"] = _to_int(
        section.get("execution_max_chars"),
        int(out["execution_max_chars"]),
        500,
        20000,
    )
    out["allow_repo_install"] = _to_bool(section.get("allow_repo_install"), bool(out["allow_repo_install"]))
    out["allow_repo_ingest"] = _to_bool(section.get("allow_repo_ingest"), bool(out["allow_repo_ingest"]))
    return out


def get_worker_repo_skill_defaults_settings() -> dict[str, Any]:
    settings = get_app_settings()
    section = settings.get("worker_repo_skill_defaults")
    if not isinstance(section, dict):
        return _deep_copy(DEFAULT_APP_SETTINGS["worker_repo_skill_defaults"])
    out = _deep_copy(DEFAULT_APP_SETTINGS["worker_repo_skill_defaults"])
    out["default_repo_language"] = _normalize_choice(
        section.get("default_repo_language"),
        {"auto", "python", "r"},
        str(out["default_repo_language"]),
    )
    out["description_max_chars"] = _to_int(
        section.get("description_max_chars"),
        int(out["description_max_chars"]),
        80,
        1000,
    )
    out["prompt_markdown_max_chars"] = _to_int(
        section.get("prompt_markdown_max_chars"),
        int(out["prompt_markdown_max_chars"]),
        1000,
        20000,
    )
    out["examples_markdown_max_chars"] = _to_int(
        section.get("examples_markdown_max_chars"),
        int(out["examples_markdown_max_chars"]),
        500,
        12000,
    )
    out["include_local_skills_in_execution"] = _to_bool(
        section.get("include_local_skills_in_execution"),
        bool(out["include_local_skills_in_execution"]),
    )
    return out


def get_worker_execution_session_settings() -> dict[str, Any]:
    settings = get_app_settings()
    return _normalize_execution_session_section(settings.get("worker_execution_session"))


def get_worker_resource_settings() -> dict[str, int]:
    settings = get_app_settings()
    section = settings.get("worker_resources")
    if not isinstance(section, dict):
        section = {}
    return {
        "memory_limit_gb": _to_int(
            section.get("memory_limit_gb"),
            default=int(DEFAULT_APP_SETTINGS["worker_resources"]["memory_limit_gb"]),
            min_value=1,
            max_value=1024,
        ),
    }


def build_primary_worker_context_text(file_path: str) -> str | None:
    """Return full text context if current policy routes this suffix to full read."""
    if not file_path or not os.path.isfile(file_path):
        return None

    cfg = get_biolab_context_routing_settings()
    if not _to_bool(cfg.get("enable_full_read"), True):
        return None

    normalized_path = str(file_path)
    file_name = os.path.basename(normalized_path)
    lower_name = file_name.lower()
    force_meta_suffixes = {str(item).lower() for item in cfg.get("force_meta_suffixes", []) if str(item).strip()}
    full_read_suffixes = {str(item).lower() for item in cfg.get("full_read_suffixes", []) if str(item).strip()}

    if not full_read_suffixes:
        return None

    # Support multi-part suffixes like .fastq.gz
    matched_full_suffix = _matching_suffix(lower_name, full_read_suffixes)
    matched_force_meta_suffix = _matching_suffix(lower_name, force_meta_suffixes)
    matched_full = bool(matched_full_suffix)
    matched_force_meta = bool(matched_force_meta_suffix)
    if matched_force_meta or not matched_full:
        return None

    max_mb = _to_float(cfg.get("max_full_read_mb"), 2.0, 0.1, 50.0)
    max_bytes = int(max_mb * 1024 * 1024)
    try:
        file_size = int(os.path.getsize(normalized_path))
    except Exception:
        return None
    if file_size > max_bytes:
        return None

    try:
        with open(normalized_path, "rb") as fh:
            raw_bytes = fh.read(max_bytes + 1)
    except Exception:
        return None
    if len(raw_bytes) > max_bytes:
        return None
    if b"\x00" in raw_bytes[:4096]:
        return None

    encodings = cfg.get("decode_encodings")
    encoding_list = [str(item).strip() for item in encodings] if isinstance(encodings, list) else ["utf-8"]
    encoding_list = [item for item in encoding_list if item] or ["utf-8"]

    decoded = None
    used_encoding = ""
    for encoding in encoding_list:
        try:
            decoded = raw_bytes.decode(encoding)
            used_encoding = encoding
            break
        except Exception:
            continue
    if decoded is None:
        try:
            decoded = raw_bytes.decode("utf-8", errors="replace")
            used_encoding = "utf-8(replace)"
        except Exception:
            return None

    estimated_tokens = max(1, len(decoded) // 4)
    max_tokens = _to_int(cfg.get("max_full_read_tokens"), 8000, 500, 200000)
    if estimated_tokens > max_tokens:
        return None

    return (
        "====== Full Text Context (Settings Override) ======\n"
        f"path: {normalized_path}\n"
        f"file_name: {file_name}\n"
        f"suffix: {matched_full_suffix or '(none)'}\n"
        f"size_bytes: {file_size}\n"
        f"encoding: {used_encoding}\n"
        f"estimated_tokens: {estimated_tokens}\n\n"
        f"{decoded}"
    )
