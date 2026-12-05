from __future__ import annotations

import importlib
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from typing import Iterable

from app_config import CONFIG, AppConfig
from backend.services.shared.user_settings_service import get_model_provider_settings


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    status: str  # ok | warn | error
    detail: str


@dataclass(frozen=True)
class PreflightReport:
    checks: tuple[PreflightCheck, ...]

    @property
    def ok(self) -> bool:
        return all(item.status != "error" for item in self.checks)

    def render_lines(self) -> list[str]:
        lines = ["--- Startup Preflight ---"]
        for item in self.checks:
            tag = item.status.upper()
            lines.append(f"[{tag}] {item.name}: {item.detail}")
        if self.ok:
            lines.append("[OK] Preflight passed.")
        else:
            lines.append("[ERROR] Preflight failed. Fix the above errors before startup.")
        return lines


def _ok(name: str, detail: str) -> PreflightCheck:
    return PreflightCheck(name=name, status="ok", detail=detail)


def _warn(name: str, detail: str) -> PreflightCheck:
    return PreflightCheck(name=name, status="warn", detail=detail)


def _error(name: str, detail: str) -> PreflightCheck:
    return PreflightCheck(name=name, status="error", detail=detail)


def _check_module(module_name: str) -> PreflightCheck:
    try:
        importlib.import_module(module_name)
        return _ok(f"dependency:{module_name}", "import succeeded")
    except Exception as e:
        return _error(f"dependency:{module_name}", f"import failed: {e}")


def _resolve_executable(command: str) -> str | None:
    raw = (command or "").strip()
    if not raw:
        return None
    try:
        parts = shlex.split(raw)
    except ValueError:
        parts = [raw]
    if not parts:
        return None
    executable = parts[0]
    if os.path.isabs(executable):
        return executable if os.path.exists(executable) else None
    return shutil.which(executable)


def _resolve_marker_command(config: AppConfig) -> str | None:
    configured = (config.marker_cmd or "").strip()
    candidates = [configured, "marker_single", "marker"] if configured else ["marker_single", "marker"]
    for candidate in candidates:
        resolved = _resolve_executable(candidate)
        if resolved:
            return resolved
    return None


def _read_python_version_from_shebang(executable: str) -> tuple[int, int, int] | None:
    try:
        with open(executable, "r", encoding="utf-8", errors="ignore") as script:
            first_line = script.readline().strip()
    except OSError:
        return None

    if not first_line.startswith("#!"):
        return None

    shebang = first_line[2:].strip()
    if not shebang:
        return None

    try:
        parts = shlex.split(shebang)
    except ValueError:
        return None
    if not parts:
        return None

    interpreter = parts[0]
    if os.path.basename(interpreter) == "env":
        if len(parts) < 2:
            return None
        interpreter = shutil.which(parts[1]) or parts[1]

    if not interpreter:
        return None

    try:
        proc = subprocess.run(
            [interpreter, "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
    except Exception:
        return None

    if proc.returncode != 0:
        return None

    match = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?\s*$", proc.stdout.strip())
    if not match:
        return None
    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3) or 0)
    return (major, minor, patch)


def _check_marker_runtime(config: AppConfig) -> PreflightCheck:
    marker_cmd = _resolve_marker_command(config)
    if not marker_cmd:
        return _warn(
            "Marker command",
            f"not found for MARKER_CMD={config.marker_cmd!r}; PDF workflow will fail",
        )

    marker_py = _read_python_version_from_shebang(marker_cmd)
    if marker_py is None:
        return _ok("Marker command", f"resolved to {marker_cmd} (python runtime unknown)")

    marker_py_text = f"{marker_py[0]}.{marker_py[1]}.{marker_py[2]}"
    if marker_py < (3, 10, 0):
        return _warn(
            "Marker runtime",
            f"{marker_cmd} uses Python {marker_py_text}; marker/surya may fail on Python <3.10",
        )

    return _ok("Marker runtime", f"{marker_cmd} uses Python {marker_py_text}")


def _check_openai_key(config: AppConfig) -> PreflightCheck:
    try:
        providers = get_model_provider_settings()
    except Exception:
        providers = {}
    enabled_count = 0
    ready_count = 0
    for provider in (providers or {}).values():
        if not isinstance(provider, dict):
            continue
        if not bool(provider.get("enabled")):
            continue
        enabled_count += 1
        if bool(provider.get("has_api_key")):
            ready_count += 1
    if ready_count > 0:
        return _ok("LLM providers", f"{ready_count}/{max(enabled_count, 1)} enabled provider(s) have API keys")
    key = (config.openai_api_key or "").strip()
    if not key:
        return _warn("LLM providers", "no enabled provider has an API key; AI routes will fail until configured")
    if not key.startswith("sk-"):
        return _warn("LLM providers", "legacy OPENAI_API_KEY configured but format looks unusual")
    return _ok("LLM providers", "legacy OPENAI_API_KEY configured")


def _check_legacy_mysql_mode(config: AppConfig) -> PreflightCheck:
    driver = str(config.mysql_driver or "").strip().lower()
    if "mysql" in driver:
        return _warn(
            "Legacy DB backend",
            "MySQL config detected, but startup no longer requires MySQL; file-based storage is primary",
        )
    return _ok("Legacy DB backend", "disabled")


def _check_redis_connection(config: AppConfig) -> PreflightCheck:
    try:
        redis = importlib.import_module("redis")
    except Exception as e:
        return _error("Redis connection", f"redis client unavailable: {e}")

    try:
        client = redis.Redis(
            host=config.redis_host,
            port=config.redis_port,
            db=config.redis_db,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        client.ping()
        return _ok("Redis connection", f"ping ok to {config.redis_host}:{config.redis_port}/{config.redis_db}")
    except Exception as e:
        return _error("Redis connection", str(e))


def _iter_checks(config: AppConfig, *, check_connections: bool) -> Iterable[PreflightCheck]:
    for module_name in ("eventlet", "openai", "redis"):
        yield _check_module(module_name)
    yield _check_marker_runtime(config)

    yield _check_openai_key(config)
    yield _check_legacy_mysql_mode(config)

    if check_connections:
        yield _check_redis_connection(config)
    else:
        yield _warn("network checks", "skipped by PRECHECK_SKIP_NETWORK=1")


def run_startup_preflight(
    config: AppConfig = CONFIG,
    *,
    check_connections: bool | None = None,
) -> PreflightReport:
    if check_connections is None:
        check_connections = os.environ.get("PRECHECK_SKIP_NETWORK", "0") != "1"
    checks = tuple(_iter_checks(config, check_connections=check_connections))
    return PreflightReport(checks=checks)
