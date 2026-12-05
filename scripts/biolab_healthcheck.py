from __future__ import annotations

import argparse
import grp
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app_config import CONFIG  # noqa: E402
from backend.services.shared.preflight_service import run_startup_preflight  # noqa: E402


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # ok | warn | error
    detail: str


def _ok(name: str, detail: str) -> CheckResult:
    return CheckResult(name, "ok", detail)


def _warn(name: str, detail: str) -> CheckResult:
    return CheckResult(name, "warn", detail)


def _error(name: str, detail: str) -> CheckResult:
    return CheckResult(name, "error", detail)


def _run(command: list[str], *, timeout: int = 8) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            command,
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError:
        return 127, f"command not found: {command[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s: {' '.join(command)}"
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, output.strip()


def _check_path_writable(path: Path, name: str) -> CheckResult:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".biolab_healthcheck_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return _ok(name, f"writable: {path}")
    except Exception as exc:
        return _error(name, f"not writable: {path} ({exc})")


def _docker_permission_hint(raw_error: str) -> str:
    socket_path = Path("/var/run/docker.sock")
    user = pwd.getpwuid(os.getuid()).pw_name
    detail = raw_error or "cannot talk to Docker daemon"
    if "permission denied" not in detail.lower() or not socket_path.exists():
        return detail
    try:
        stat_info = socket_path.stat()
        group_name = grp.getgrgid(stat_info.st_gid).gr_name
    except Exception:
        group_name = "docker"
    configured_groups = {g.gr_name for g in grp.getgrall() if user in g.gr_mem}
    effective_groups = set(os.getgroups()) | {os.getgid()}
    effective_group_names: set[str] = set()
    for gid in effective_groups:
        try:
            effective_group_names.add(grp.getgrgid(gid).gr_name)
        except Exception:
            continue
    if group_name in configured_groups and group_name not in effective_group_names:
        return (
            f"{detail}; user {user!r} is configured for group {group_name!r}, "
            "but this process has not picked up the new group yet. "
            f"Run commands via `sg {group_name} -c '...'`, or restart WSL/the OpenClaw session."
        )
    if group_name not in configured_groups and group_name not in effective_group_names:
        return (
            f"{detail}; current user {user!r} is not in socket group {group_name!r}. "
            f"Fix with: sudo usermod -aG {group_name} {user} && newgrp {group_name} "
            "(or restart WSL/the session)."
        )
    return f"{detail}; user appears to be in {group_name!r}, restart Docker daemon or the session."


def _check_docker() -> list[CheckResult]:
    results: list[CheckResult] = []
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return [_error("Docker CLI", "docker command not found")]
    results.append(_ok("Docker CLI", docker_bin))

    code, output = _run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=8)
    if code != 0:
        results.append(_error("Docker daemon", _docker_permission_hint(output)))
        return results
    results.append(_ok("Docker daemon", f"server version {output}"))

    code, output = _run(["docker", "compose", "version", "--short"], timeout=8)
    if code == 0:
        results.append(_ok("Docker Compose", output or "available"))
    else:
        results.append(_error("Docker Compose", output or "docker compose unavailable"))

    code, output = _run(["docker", "image", "inspect", "biolab-base:latest"], timeout=8)
    if code == 0:
        results.append(_ok("Worker base image", "biolab-base:latest exists"))
    else:
        results.append(
            _warn(
                "Worker base image",
                "biolab-base:latest not found; build it before running Worker tasks",
            )
        )
    return results




def _check_saved_worker_images() -> list[CheckResult]:
    try:
        from backend.services.biolab.worker.worker_registry_service import list_worker_records
    except Exception as exc:
        return [_warn("Saved worker images", f"could not load worker registry: {exc}")]

    try:
        workers = list_worker_records(saved_only=True, limit=500)
    except Exception as exc:
        return [_warn("Saved worker images", f"could not list saved workers: {exc}")]

    image_workers = [
        worker for worker in workers
        if str(getattr(worker, "docker_image_id", "") or "").strip()
    ]
    if not image_workers:
        return [_ok("Saved worker images", "no saved worker images registered; base worker route only")]

    missing: list[str] = []
    present = 0
    for worker in image_workers:
        image = str(getattr(worker, "docker_image_id", "") or "").strip()
        code, _ = _run(["docker", "image", "inspect", image], timeout=8)
        if code == 0:
            present += 1
        else:
            missing.append(f"{getattr(worker, 'id', '?')}:{image}")

    if missing:
        preview = ", ".join(missing[:5])
        if len(missing) > 5:
            preview += f", +{len(missing) - 5} more"
        return [
            _warn(
                "Saved worker images",
                f"{len(missing)}/{len(image_workers)} saved worker image(s) missing; BioLab will fall back to biolab-base:latest when possible: {preview}",
            )
        ]
    return [_ok("Saved worker images", f"{present}/{len(image_workers)} saved worker image(s) present")]

def _check_frontend() -> list[CheckResult]:
    frontend = ROOT_DIR / "front_archive"
    results: list[CheckResult] = []
    package_json = frontend / "package.json"
    if not package_json.exists():
        return [_error("Frontend package", f"missing: {package_json}")]
    results.append(_ok("Frontend package", str(package_json)))

    node_modules = frontend / "node_modules"
    vite_bin = node_modules / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")
    if vite_bin.exists():
        results.append(_ok("Frontend dependencies", "node_modules present; vite available"))
    else:
        results.append(_warn("Frontend dependencies", "node_modules/vite missing; run npm install in front_archive or use Docker build"))
    return results


def _check_ports() -> list[CheckResult]:
    results: list[CheckResult] = []
    for name, host, port in (
        ("Backend port", CONFIG.backend_host, CONFIG.backend_port),
        ("Redis port", CONFIG.redis_host, CONFIG.redis_port),
    ):
        try:
            with socket.create_connection((host, int(port)), timeout=1):
                results.append(_ok(name, f"reachable at {host}:{port}"))
        except Exception as exc:
            level = _warn if name == "Backend port" else _warn
            results.append(level(name, f"not reachable at {host}:{port} ({exc})"))
    return results


def _check_workspace(project_path: str | None) -> list[CheckResult]:
    results = [
        _check_path_writable(ROOT_DIR / "instance", "Instance directory"),
        _check_path_writable(ROOT_DIR / "logs", "Logs directory"),
        _check_path_writable(ROOT_DIR / "exports", "Exports directory"),
        _check_path_writable(ROOT_DIR / "chroma_db", "Chroma directory"),
    ]
    if project_path:
        project = Path(project_path).expanduser()
        results.append(_check_path_writable(project, "BioLab project directory"))
        results.append(_check_path_writable(project / ".biolab", "BioLab project state directory"))
    return results


def collect_checks(project_path: str | None = None, *, network: bool = False) -> list[CheckResult]:
    results: list[CheckResult] = []
    for item in run_startup_preflight(CONFIG, check_connections=network).checks:
        results.append(CheckResult(f"Startup preflight: {item.name}", item.status, item.detail))
    results.extend(_check_workspace(project_path))
    results.extend(_check_docker())
    results.extend(_check_saved_worker_images())
    results.extend(_check_frontend())
    results.extend(_check_ports())
    return results


def _print_text(results: list[CheckResult]) -> None:
    print("BioLab Golden Path Healthcheck")
    print("=" * 32)
    for item in results:
        tag = item.status.upper()
        print(f"[{tag}] {item.name}: {item.detail}")
    errors = sum(1 for item in results if item.status == "error")
    warnings = sum(1 for item in results if item.status == "warn")
    print("-" * 32)
    print(f"Summary: {errors} error(s), {warnings} warning(s), {len(results)} check(s)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check BioLab golden-path runtime prerequisites.")
    parser.add_argument("--project", help="Optional BioLab project directory to validate/create .biolab in.")
    parser.add_argument("--network", action="store_true", help="Run live Redis/network startup checks.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    args = parser.parse_args(argv)

    results = collect_checks(args.project, network=args.network)
    payload: dict[str, Any] = {
        "ok": all(item.status != "error" for item in results),
        "errors": sum(1 for item in results if item.status == "error"),
        "warnings": sum(1 for item in results if item.status == "warn"),
        "checks": [asdict(item) for item in results],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_text(results)
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
