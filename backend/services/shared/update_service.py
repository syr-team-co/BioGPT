from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
INSTANCE_DIR = PROJECT_ROOT / "instance"
STATUS_FILE = INSTANCE_DIR / "update_status.json"
UPDATE_LOCK = threading.Lock()

RUNTIME_DIR_PREFIXES = (
    "chroma_db/",
    "exports/",
    "files/",
    "instance/",
    "logs/",
    "tmp/",
)
RUNTIME_FILE_SUFFIXES = (".log", ".heartbeat")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_git_output(value: str) -> str:
    if not value:
        return ""
    # Do not leak embedded GitHub tokens from remotes such as
    # https://ghp_xxx@github.com/owner/repo.git into Settings responses/logs.
    value = re.sub(r"https://[^\s/@:]*gh[pousr]_[^\s/@]*@github\.com", "https://***@github.com", value)
    return re.sub(r"gh[pousr]_[A-Za-z0-9_]+", "ghp_***", value)


def _run(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    try:
        return subprocess.run(
            args,
            cwd=str(PROJECT_ROOT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(
            args,
            124,
            stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
            stderr=f"Command timed out after {timeout} seconds",
        )


def _git(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    # Docker bind mounts can make Git consider /app "dubious ownership".
    # Scope the exception to this command instead of mutating global config.
    return _run(["git", "-c", f"safe.directory={PROJECT_ROOT}", *args], timeout=timeout)


def _read_status() -> dict[str, Any]:
    if not STATUS_FILE.exists():
        return {
            "state": "idle",
            "message": "No update has been started.",
            "started_at": None,
            "finished_at": None,
            "log_tail": [],
        }
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"state": "unknown", "message": "Could not read update status.", "log_tail": []}


def _write_status(status: dict[str, Any]) -> dict[str, Any]:
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    return status


def _append_log(status: dict[str, Any], line: str) -> dict[str, Any]:
    line = str(line).strip()
    if not line:
        return status
    log_tail = list(status.get("log_tail") or [])
    log_tail.append(f"[{datetime.now().strftime('%H:%M:%S')}] {line}")
    status["log_tail"] = log_tail[-80:]
    return _write_status(status)


def _is_runtime_dirty_path(path: str) -> bool:
    clean = path.strip().lstrip("/")
    if not clean:
        return True
    return clean.startswith(RUNTIME_DIR_PREFIXES) or clean.endswith(RUNTIME_FILE_SUFFIXES)


def dirty_code_paths() -> list[str]:
    proc = _git(["status", "--porcelain"], timeout=20)
    if proc.returncode != 0:
        return [f"git status failed: {_sanitize_git_output(proc.stderr.strip() or proc.stdout.strip())}"]
    paths: list[str] = []
    for raw in proc.stdout.splitlines():
        if not raw.strip():
            continue
        # Porcelain v1 path starts at col 4. Renames are represented as old -> new.
        path = raw[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        if not _is_runtime_dirty_path(path):
            paths.append(path)
    return paths


def _tracking_ref() -> str:
    configured = os.environ.get("SYRBIOGPT_UPDATE_REF", "").strip()
    if configured:
        return configured
    branch = _git(["branch", "--show-current"], timeout=10).stdout.strip()
    proc = _git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], timeout=10)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    if branch:
        same_name_remote = f"origin/{branch}"
        exists = _git(["rev-parse", "--verify", "--quiet", same_name_remote], timeout=10)
        if exists.returncode == 0:
            return same_name_remote
    return f"origin/{branch or 'main'}"


def _remote_for_tracking(tracking: str) -> str:
    if "/" in tracking:
        return tracking.split("/", 1)[0]
    return "origin"


def _short_rev(ref: str) -> str:
    proc = _git(["rev-parse", "--short", ref], timeout=10)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def get_update_info(fetch: bool = True) -> dict[str, Any]:
    tracking = _tracking_ref()
    remote = _remote_for_tracking(tracking)
    fetch_error = ""
    if fetch:
        # Keep Settings responsive. GitHub/network checks are useful, but should
        # not leave Project Update spinning for a minute on WSL/Docker hiccups.
        fetched = _git(["fetch", "--prune", remote], timeout=15)
        if fetched.returncode != 0:
            fetch_error = _sanitize_git_output(fetched.stderr.strip() or fetched.stdout.strip())

    branch = _git(["branch", "--show-current"], timeout=10).stdout.strip() or "unknown"
    current = _short_rev("HEAD")
    latest = _short_rev(tracking)
    ahead = behind = 0
    if current and latest:
        counts = _git(["rev-list", "--left-right", "--count", f"HEAD...{tracking}"], timeout=10)
        if counts.returncode == 0:
            parts = counts.stdout.strip().split()
            if len(parts) == 2:
                ahead, behind = int(parts[0]), int(parts[1])

    changelog: list[str] = []
    if behind > 0:
        log = _git(["log", "--oneline", "--no-decorate", f"HEAD..{tracking}", "-8"], timeout=10)
        if log.returncode == 0:
            changelog = [line.strip() for line in log.stdout.splitlines() if line.strip()]

    dirty_code = dirty_code_paths()
    status = _read_status()
    return {
        "branch": branch,
        "tracking": tracking,
        "current": current,
        "latest": latest,
        "ahead": ahead,
        "behind": behind,
        "has_update": behind > 0,
        "dirty_code_paths": dirty_code,
        "can_auto_update": not dirty_code,
        "changelog": changelog,
        "fetch_error": fetch_error,
        "update_status": status,
    }


def _host_project_root() -> str:
    override = os.environ.get("SYRBIOGPT_HOST_PROJECT_ROOT", "").strip()
    if override:
        return override
    mountinfo = Path("/proc/self/mountinfo")
    if mountinfo.exists():
        for line in mountinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if " /app " not in line:
                continue
            root_match = re.search(r"\s(/[^ ]*)\s/app\s", line)
            drive_match = re.search(r"-\s+9p\s+([A-Za-z]):", line)
            if root_match and drive_match:
                drive = drive_match.group(1).lower()
                root = root_match.group(1).strip("/")
                return f"/mnt/{drive}/{root}" if root else f"/mnt/{drive}"
    return str(PROJECT_ROOT)


def _run_compose_rebuild(status: dict[str, Any]) -> None:
    import docker

    host_root = _host_project_root()
    _append_log(status, f"Running Docker Compose rebuild in {host_root}.")
    client = docker.from_env()
    image = "docker:27-cli"
    try:
        client.images.pull(image)
    except Exception as exc:
        _append_log(status, f"Could not pull {image}; trying local image: {exc}")
    container_name = f"syrbiogpt-updater-{int(time.time())}"
    command = "cd /workspace && docker compose up -d --build"
    container = client.containers.run(
        image,
        command=["sh", "-lc", command],
        name=container_name,
        detach=True,
        remove=False,
        volumes={
            "/var/run/docker.sock": {"bind": "/var/run/docker.sock", "mode": "rw"},
            host_root: {"bind": "/workspace", "mode": "rw"},
        },
        environment={
            "COMPOSE_PROJECT_NAME": "syrbiogpt",
            "DOCKER_BUILDKIT": "1",
        },
    )
    result = container.wait(timeout=1800)
    logs = container.logs(stdout=True, stderr=True, tail=80).decode("utf-8", errors="replace")
    try:
        container.remove(force=True)
    except Exception:
        pass
    for line in logs.splitlines()[-30:]:
        _append_log(status, line)
    code = int(result.get("StatusCode", 1)) if isinstance(result, dict) else 1
    if code != 0:
        raise RuntimeError(f"docker compose up -d --build failed with exit code {code}")


def _update_worker() -> None:
    status = _write_status(
        {
            "state": "running",
            "message": "Updating from GitHub...",
            "started_at": _now_iso(),
            "finished_at": None,
            "log_tail": [],
        }
    )
    try:
        dirty = dirty_code_paths()
        if dirty:
            raise RuntimeError("Local code changes exist; refusing auto-update: " + ", ".join(dirty[:12]))
        info = get_update_info(fetch=True)
        if not info.get("has_update"):
            status.update({"state": "success", "message": "Already up to date.", "finished_at": _now_iso()})
            _write_status(status)
            return
        tracking = str(info.get("tracking") or _tracking_ref())
        _append_log(status, f"Fast-forwarding to {tracking} ({info.get('latest')}).")
        merged = _git(["merge", "--ff-only", tracking], timeout=180)
        if merged.returncode != 0:
            raise RuntimeError(_sanitize_git_output(merged.stderr.strip() or merged.stdout.strip()) or "git merge failed")
        _append_log(status, merged.stdout.strip() or "Git fast-forward complete.")
        _run_compose_rebuild(status)
        status.update(
            {
                "state": "success",
                "message": "Update complete. The app may reload once services finish restarting.",
                "finished_at": _now_iso(),
            }
        )
        _write_status(status)
    except Exception as exc:
        message = _sanitize_git_output(str(exc))
        status.update({"state": "error", "message": message, "finished_at": _now_iso()})
        _append_log(status, f"ERROR: {message}")
        _write_status(status)


def start_update() -> dict[str, Any]:
    with UPDATE_LOCK:
        current = _read_status()
        if current.get("state") == "running":
            return current
        thread = threading.Thread(target=_update_worker, name="syrbiogpt-auto-update", daemon=True)
        thread.start()
        return _write_status(
            {
                "state": "running",
                "message": "Update queued.",
                "started_at": _now_iso(),
                "finished_at": None,
                "log_tail": [],
            }
        )


def get_update_status() -> dict[str, Any]:
    return _read_status()
