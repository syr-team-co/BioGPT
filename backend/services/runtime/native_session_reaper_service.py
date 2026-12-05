"""Collect only owned native-model caches, never BioGPT execution evidence.

Host Run state is authoritative. TTL alone cannot evict a paused/interrupted
Run; an unavailable authority fails closed. Requests and collectors share locks
across processes, including while native CLI history is being flushed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from backend.services.shared import native_model_session as sessions

log = logging.getLogger(__name__)
_HASH = re.compile(r"[0-9a-f]{64}")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_START_LOCK = threading.Lock()
_STOP = threading.Event()
_THREAD = None
_CODEX_DELETE_RETRY_AT = 0


class CleanupUnsupported(RuntimeError):
    """Vendor CLI upgrade required; retain the cache instead of editing its DB."""


def _seconds(name, default):
    try:
        return max(60, int(os.getenv(name, default)))
    except (ValueError, TypeError):
        return default


def _safe(root, path):
    """Only a literal descendant; never follow symlinks, including ancestors."""
    root, path = Path(root).absolute(), Path(path).absolute()
    path.relative_to(root)
    if path.resolve() != path or root.resolve() != root:
        raise ValueError("Native cache path contains a symlink")
    return path


def _run_state(host):
    """Return (protected, last host activity). Unknown/missing records protect."""
    if host.get("kind") == "chat":
        return False, 0
    if host.get("kind") != "run" or not host.get("run_id") or not host.get("project_path"):
        return True, 0
    from sqlalchemy import select

    from backend.services.mapcore import schema as db
    from backend.services.mapcore.binding import resolve

    bound = resolve(host["project_path"])
    if bound is None:
        return True, 0
    with bound.store.read_snapshot() as conn:
        row = (
            conn.execute(
                select(db.entities.c.status, db.entities.c.payload, db.entities.c.updated_at)
                .where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "execution_run",
                    db.entities.c.payload["execution_run_id"].as_string() == host["run_id"],
                )
                .limit(1)
            )
            .mappings()
            .first()
        )
    if not row:
        return True, 0
    protected = bool(row["payload"].get("runtime_active")) or row["status"] not in {
        "completed",
        "failed",
        "needs_attention",
        "cancelled",
    }
    # Includes final publication/cancellation, not merely the last model call.
    stamp = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00")).timestamp()
    return protected, stamp


def _delete_codex(home, session_id, workdir):
    """Use the vendor lifecycle API so its rollout index is cleaned as well.

    No turn/start/model request is sent. The cwd must independently confirm
    this is a BioGPT-owned, tool-free transport thread, not a user's CLI chat.
    """
    global _CODEX_DELETE_RETRY_AT
    if time.monotonic() < _CODEX_DELETE_RETRY_AT:
        raise CleanupUnsupported("Installed Codex does not support thread/delete")
    from backend.services.shared.claude_code_service import _terminate, _write
    from backend.services.shared.codex_resume_service import Rpc, _spawn

    proc = _spawn(
        {"auth_file": str(home / "auth.json")},
        str(Path.home()),
        ("http://127.0.0.1:1/v1", "cleanup-no-model-access"),
    )
    try:
        rpc = Rpc(proc, 20, None)
        rpc.request(
            "initialize",
            {
                "clientInfo": {"name": "biogpt-cache-reaper", "version": "1.0"},
                "capabilities": {"experimentalApi": False},
            },
        )
        _write(proc, {"jsonrpc": "2.0", "method": "initialized"})
        try:
            thread = rpc.request("thread/read", {"threadId": session_id, "includeTurns": False})[
                "thread"
            ]
        except RuntimeError as exc:
            if any(
                s in str(exc).lower()
                for s in (
                    "not found",
                    "no rollout",
                    "does not exist",
                    "thread not loaded",
                )
            ):
                return
            raise
        if thread.get("id") != session_id or thread.get("cwd") != str(workdir):
            raise ValueError("Codex thread does not match its cache owner")
        try:
            rpc.request("thread/delete", {"threadId": session_id})
        except RuntimeError as exc:
            if any(
                s in str(exc).lower()
                for s in ("unknown variant", "unsupported", "method not found")
            ):
                _CODEX_DELETE_RETRY_AT = time.monotonic() + 3600
                log.info(
                    "Codex cache retained: installed CLI lacks thread/delete; no vendor DB edited"
                )
                raise CleanupUnsupported("Installed Codex does not support thread/delete") from exc
            raise
    finally:
        _terminate(proc)


def _delete_native(owner, session_id):
    if not _UUID.fullmatch(session_id):
        raise ValueError("Invalid native session id")
    home = Path(owner["home"])
    if not home.is_absolute() or home.resolve() != home:
        raise ValueError("Native home must be an absolute non-symlink directory")
    if owner["provider"] == "claude_code":
        # Claude encodes the cwd as a project directory. Do not scan other
        # projects, read credentials or remove the account configuration.
        encoded = re.sub(r"[^a-zA-Z0-9]", "-", owner["workdir"])
        project = _safe(home, home / "projects" / encoded)
        transcript = _safe(home, project / (session_id + ".jsonl"))
        transcript.unlink(missing_ok=True)
        # Native tools/subagents are disabled: unexpected sidecars are kept.
        try:
            project.rmdir()
        except OSError:
            pass
    elif owner["provider"] == "codex":
        _delete_codex(home, session_id, Path(owner["workdir"]))
    else:
        raise ValueError("Unknown native cache provider")


def _empty_workdir(path):
    """Only our transient system prompt is removable; never recursive rmtree."""
    path = _safe(sessions.work_root(), path)
    if not path.is_dir():
        return False
    prompt = _safe(path, path / "system.txt")
    prompt.unlink(missing_ok=True)
    try:
        path.rmdir()
        return True
    except OSError:
        return False


class NativeSessionReaper:
    def __init__(self):
        self.run_ttl = _seconds("NATIVE_SESSION_RUN_TTL_SECONDS", 7 * 86400)
        self.chat_ttl = _seconds("NATIVE_SESSION_CHAT_TTL_SECONDS", 30 * 86400)
        self.orphan_ttl = _seconds("NATIVE_SESSION_WORKDIR_TTL_SECONDS", 86400)

    def _cursor(self, path, now, result):
        path = _safe(sessions.ROOT, path)
        with sessions.session_lock(path.parent.name, wait=False) as acquired:
            if not acquired:
                result["busy"] += 1
                return
            if not path.is_file():
                return
            if path.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("Native cursor is too large")
            state = json.loads(path.read_text(encoding="utf-8"))
            owner = state.get("ownership") or {}
            # Older unowned cursors are not permission to scan a CLI home.
            if owner.get("provider") not in {"codex", "claude_code"} or not owner.get("host"):
                result["protected"] += 1
                return
            workdir = _safe(sessions.work_root(), sessions.work_root() / path.parent.name)
            if str(workdir) != owner.get("workdir"):
                raise ValueError("Native cwd does not match its cache scope")
            host = owner["host"]
            last = max(
                float(state.get("touched_at") or 0),
                float(state.get("updated_at") or 0),
                path.stat().st_mtime,
            )
            ttl = self.chat_ttl if host.get("kind") == "chat" else self.run_ttl
            native = state.get("native_sessions") or []
            # Also reap retired IDs left by context rewrites/rebuilds, while
            # retaining the currently resumable session until its own TTL.
            stale = now - last >= ttl
            retired = [
                s
                for s in native
                if s["id"] != state.get("session_id")
                and now - float(s["updated_at"]) >= self.run_ttl
            ]
            if not stale and not retired:
                return
            protected, activity = _run_state(host)
            if protected or (stale and now - max(last, activity) < ttl):
                result["protected"] += 1
                return
            for item in list(native) if stale else retired:
                try:
                    _delete_native(owner, item["id"])
                except CleanupUnsupported:
                    result["protected"] += 1
                    return
                native.remove(item)
                result["native_sessions"] += 1
                # Persist each receipt. A crash or later deletion failure is
                # idempotent and must not lose track of the remaining files.
                state["native_sessions"] = native
                temporary = _safe(path.parent, path.with_suffix(".tmp"))
                temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, path)
            if stale:
                result["workdirs"] += int(_empty_workdir(workdir))
                path.unlink()
                path.with_suffix(".tmp").unlink(missing_ok=True)
                # Legacy lock files from the pre-cleanup release are no
                # longer used. Never unlink the live .locks stripe files.
                (path.parent / "cursor.lock").unlink(missing_ok=True)
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
                result["scopes"] += 1

    def run_once(self, *, now=None):
        now = time.time() if now is None else now
        result = dict(native_sessions=0, scopes=0, workdirs=0, busy=0, protected=0, errors=0)
        if sessions.ROOT.is_dir():
            for directory in sessions.ROOT.iterdir():
                if not _HASH.fullmatch(directory.name):
                    continue
                try:
                    self._cursor(directory / "cursor.json", now, result)
                except Exception:
                    # A SQL/CLI outage protects the cache and retries next scan.
                    result["errors"] += 1
                    log.warning(
                        "Native cache cleanup deferred for scope %s", directory.name, exc_info=True
                    )
        # /tmp is container-local, while cursor locks/ownership are shared.
        # Run this in both backend and runner; never evict a cursor-bearing
        # paused Run here, even if its workdir has been idle for months.
        if sessions.work_root().is_dir():
            for directory in sessions.work_root().iterdir():
                if not _HASH.fullmatch(directory.name):
                    continue
                try:
                    directory = _safe(sessions.work_root(), directory)
                    with sessions.session_lock(directory.name, wait=False) as acquired:
                        if (
                            not acquired
                            or (sessions.ROOT / directory.name / "cursor.json").exists()
                        ):
                            continue
                        if now - directory.stat().st_mtime >= self.orphan_ttl:
                            result["workdirs"] += int(_empty_workdir(directory))
                except (OSError, ValueError):
                    result["errors"] += 1
        if any(result[k] for k in ("native_sessions", "scopes", "workdirs")):
            log.info("Native session cache cleanup: %s", result)
        return result


def start_native_session_reaper():
    """Internal hourly maintenance; independent of container idle reaping."""
    global _THREAD
    if os.getenv("NATIVE_SESSION_REAPER_ENABLED", "1").lower() in {"0", "false", "no", "off"}:
        return None
    with _START_LOCK:
        if _THREAD and _THREAD.is_alive():
            return _THREAD
        _STOP.clear()
        interval = _seconds("NATIVE_SESSION_REAPER_INTERVAL_SECONDS", 3600)

        def loop():
            reaper = NativeSessionReaper()
            if _STOP.wait(min(30, interval)):
                return
            while not _STOP.is_set():
                try:
                    reaper.run_once()
                except Exception:
                    log.exception("Native session cache scan failed; retrying next interval")
                if _STOP.wait(interval):
                    return

        _THREAD = threading.Thread(target=loop, daemon=True, name="native-session-reaper")
        _THREAD.start()
        return _THREAD


def stop_native_session_reaper():
    _STOP.set()
