"""Durable SQLite-backed task registry and standalone BioLab runner.

The previous implementation launched daemon threads inside the Flask backend.
That made the web process the task controller: restarting the backend discarded
every in-flight dispatch record even though BioLab checkpoints and artifacts
were still present.

This module follows the small, durable control-plane pattern used by OpenClaw's
task registry:

- SQLite is the authoritative task state; process memory is never authoritative.
- Each mutation increments ``revision``.
- A standalone runner claims queued work with a renewable lease.
- Expired leases are re-queued so another runner can resume from BioLab's
  existing execution-session checkpoints.
- Idempotency keys prevent duplicate active dispatches.

The registry intentionally does not own scientific branching or artifacts.
Those remain in the project's ``.biolab`` state, execution sessions, and output
directories.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import signal
import socket
import sqlite3
import threading
import time
import traceback
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, ContextManager

STATE_PENDING = "PENDING"
STATE_STARTED = "STARTED"
STATE_SUCCESS = "SUCCESS"
STATE_FAILURE = "FAILURE"
STATE_REVOKED = "REVOKED"

ACTIVE_STATES = (STATE_PENDING, STATE_STARTED)
TERMINAL_STATES = (STATE_SUCCESS, STATE_FAILURE, STATE_REVOKED)

_DEFAULT_LEASE_SECONDS = 90.0
_DEFAULT_HEARTBEAT_SECONDS = 15.0
_DEFAULT_POLL_SECONDS = 1.0
_MAX_RUNS = 2000
_DB_ENV = "BIOLAB_TASK_DB_PATH"

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY_PATHS: set[str] = set()
_LOCAL_TARGETS: dict[str, Callable[[dict[str, Any]], Any]] = {}

logger = logging.getLogger(__name__)


class TaskHandle:
    """Minimal AsyncResult-compatible handle used by existing route code."""

    def __init__(self, task_id: str, *, reused: bool = False):
        self.id = task_id
        self.reused = bool(reused)


def _default_db_path() -> str:
    repository_root = Path(__file__).resolve().parents[4]
    return str(repository_root / "instance" / "biolab_task_runs.sqlite3")


def get_task_db_path() -> str:
    raw = str(os.environ.get(_DB_ENV) or "").strip()
    return os.path.abspath(os.path.expanduser(raw or _default_db_path()))


def _open_connection(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _ensure_schema(path: str | None = None) -> str:
    db_path = os.path.abspath(path or get_task_db_path())
    with _SCHEMA_LOCK:
        if db_path in _SCHEMA_READY_PATHS:
            return db_path
        conn = _open_connection(db_path)
        try:
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.OperationalError:
                # WAL can be unavailable on a small subset of mounted filesystems;
                # transactional correctness still holds with SQLite's default mode.
                pass
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS task_runs (
                    task_id TEXT PRIMARY KEY,
                    task_kind TEXT NOT NULL DEFAULT 'worker_task',
                    target TEXT NOT NULL,
                    owner_key TEXT,
                    domain_task_id TEXT,
                    generation_id TEXT,
                    parent_flow_id TEXT,
                    idempotency_key TEXT,
                    state TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    state_json TEXT,
                    result_json TEXT,
                    current_step TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    runner_id TEXT,
                    lease_id TEXT,
                    lease_expires_at REAL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    queued_at REAL NOT NULL,
                    started_at REAL,
                    heartbeat_at REAL,
                    finished_at REAL,
                    error TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_task_runs_state_queue
                    ON task_runs(state, queued_at);
                CREATE INDEX IF NOT EXISTS idx_task_runs_idempotency
                    ON task_runs(idempotency_key, state);
                CREATE INDEX IF NOT EXISTS idx_task_runs_owner
                    ON task_runs(owner_key, created_at);
                CREATE INDEX IF NOT EXISTS idx_task_runs_lease
                    ON task_runs(state, lease_expires_at);

                CREATE TABLE IF NOT EXISTS task_runner_instances (
                    runner_id TEXT PRIMARY KEY,
                    hostname TEXT,
                    pid INTEGER,
                    status TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    heartbeat_at REAL NOT NULL,
                    stopped_at REAL
                );
                """
            )
        finally:
            conn.close()
        _SCHEMA_READY_PATHS.add(db_path)
    return db_path


def _connect() -> sqlite3.Connection:
    return _open_connection(_ensure_schema())


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _json_loads(raw: Any, fallback: Any = None) -> Any:
    text = str(raw or "").strip()
    if not text:
        return fallback
    try:
        return json.loads(text)
    except Exception:
        return fallback


def _row_to_record(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    record = dict(row)
    record["cancel_requested"] = bool(record.get("cancel_requested"))
    record["payload"] = _json_loads(record.pop("payload_json", ""), {})
    record["state_json"] = _json_loads(record.get("state_json"), None)
    record["result"] = _json_loads(record.pop("result_json", ""), None)
    return record


def _callable_target(run_fn: Callable[[dict[str, Any]], Any]) -> str:
    module = str(getattr(run_fn, "__module__", "") or "").strip()
    qualname = str(getattr(run_fn, "__qualname__", "") or "").strip()
    if not module or not qualname or "<locals>" in qualname:
        raise ValueError("Durable task targets must be importable module-level callables.")
    target = f"{module}:{qualname}"
    # This cache is only a convenience for same-process tests and one-shot
    # execution. The standalone runner resolves production targets by import.
    _LOCAL_TARGETS[target] = run_fn
    return target


def _import_target(target: str) -> Callable[[dict[str, Any]], Any]:
    local = _LOCAL_TARGETS.get(target)
    if local is not None:
        return local
    module_name, separator, qualname = str(target or "").partition(":")
    if not separator or not module_name or not qualname:
        raise ValueError(f"Invalid durable task target: {target!r}")
    value: Any = importlib.import_module(module_name)
    for part in qualname.split("."):
        value = getattr(value, part)
    if not callable(value):
        raise TypeError(f"Durable task target is not callable: {target}")
    return value


def run_durable_runner_probe(payload: dict[str, Any]) -> dict[str, Any]:
    """Small importable task used for cross-process deployment validation."""
    try:
        delay_seconds = float(payload.get("delay_seconds") or 0.0)
    except (TypeError, ValueError):
        delay_seconds = 0.0
    delay_seconds = min(30.0, max(0.0, delay_seconds))
    if delay_seconds:
        time.sleep(delay_seconds)
    return {
        "ok": True,
        "probe": str(payload.get("probe") or "durable-runner"),
        "delay_seconds": delay_seconds,
    }


def _begin_immediate(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")


def _requeue_expired_locked(conn: sqlite3.Connection, now: float) -> int:
    cancelled = conn.execute(
        """
        UPDATE task_runs
        SET state = ?, revision = revision + 1, runner_id = NULL,
            lease_id = NULL, lease_expires_at = NULL, finished_at = ?,
            heartbeat_at = ?, error = COALESCE(error, 'Cancellation requested.')
        WHERE state = ? AND cancel_requested = 1
          AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
        """,
        (STATE_REVOKED, now, now, STATE_STARTED, now),
    ).rowcount
    requeued = conn.execute(
        """
        UPDATE task_runs
        SET state = ?, revision = revision + 1, runner_id = NULL,
            lease_id = NULL, lease_expires_at = NULL, queued_at = ?,
            heartbeat_at = ?, error = NULL
        WHERE state = ? AND cancel_requested = 0
          AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
        """,
        (STATE_PENDING, now, now, STATE_STARTED, now),
    ).rowcount
    return int(cancelled or 0) + int(requeued or 0)


def requeue_expired_tasks() -> int:
    conn = _connect()
    try:
        _begin_immediate(conn)
        changed = _requeue_expired_locked(conn, time.time())
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _prune_terminal_locked(conn: sqlite3.Connection) -> None:
    count = int(conn.execute("SELECT COUNT(*) FROM task_runs").fetchone()[0])
    excess = max(0, count - _MAX_RUNS)
    if excess <= 0:
        return
    placeholders = ",".join("?" for _ in TERMINAL_STATES)
    conn.execute(
        f"""
        DELETE FROM task_runs
        WHERE task_id IN (
            SELECT task_id FROM task_runs
            WHERE state IN ({placeholders})
            ORDER BY COALESCE(finished_at, created_at) ASC
            LIMIT ?
        )
        """,
        (*TERMINAL_STATES, excess),
    )


def dispatch_task(
    run_fn: Callable[[dict[str, Any]], Any],
    params: dict[str, Any],
) -> TaskHandle:
    """Persist a task for the standalone runner and return its durable ID."""
    safe_params = dict(params or {})
    idempotency_key = str(safe_params.pop("_dispatch_idempotency_key", "") or "").strip()
    target = _callable_target(run_fn)
    now = time.time()
    task_id = f"task_{uuid.uuid4().hex}"
    safe_params["_dispatch_task_id"] = task_id
    owner_key = str(
        safe_params.get("current_folder")
        or safe_params.get("project_path")
        or safe_params.get("folder")
        or ""
    ).strip()
    domain_task_id = str(safe_params.get("task_id") or "").strip()
    generation_id = str(
        safe_params.get("generation_id")
        or safe_params.get("task_generation_id")
        or safe_params.get("run_id")
        or ""
    ).strip()
    parent_flow_id = str(
        safe_params.get("parent_flow_id")
        or safe_params.get("workflow_run_id")
        or ""
    ).strip()

    conn = _connect()
    try:
        _begin_immediate(conn)
        _requeue_expired_locked(conn, now)
        if idempotency_key:
            placeholders = ",".join("?" for _ in ACTIVE_STATES)
            active = conn.execute(
                f"""
                SELECT task_id FROM task_runs
                WHERE idempotency_key = ? AND state IN ({placeholders})
                ORDER BY created_at DESC LIMIT 1
                """,
                (idempotency_key, *ACTIVE_STATES),
            ).fetchone()
            if active is not None:
                conn.commit()
                return TaskHandle(str(active["task_id"]), reused=True)

        conn.execute(
            """
            INSERT INTO task_runs (
                task_id, target, owner_key, domain_task_id, generation_id,
                parent_flow_id, idempotency_key, state, revision, payload_json,
                cancel_requested, attempts, created_at, queued_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 0, 0, ?, ?)
            """,
            (
                task_id,
                target,
                owner_key or None,
                domain_task_id or None,
                generation_id or None,
                parent_flow_id or None,
                idempotency_key or None,
                STATE_PENDING,
                _json_dumps(safe_params),
                now,
                now,
            ),
        )
        _prune_terminal_locked(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return TaskHandle(task_id, reused=False)


def get_task_record(task_id: str) -> dict[str, Any] | None:
    tid = str(task_id or "").strip()
    if not tid:
        return None
    conn = _connect()
    try:
        _begin_immediate(conn)
        _requeue_expired_locked(conn, time.time())
        row = conn.execute("SELECT * FROM task_runs WHERE task_id = ?", (tid,)).fetchone()
        conn.commit()
        return _row_to_record(row)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_task_state(task_id: str) -> str:
    record = get_task_record(task_id)
    return str((record or {}).get("state") or "")


def request_cancel(task_id: str) -> bool:
    """Request cooperative cancellation, durably across processes."""
    tid = str(task_id or "").strip()
    if not tid:
        return False
    now = time.time()
    conn = _connect()
    try:
        _begin_immediate(conn)
        _requeue_expired_locked(conn, now)
        row = conn.execute(
            "SELECT state FROM task_runs WHERE task_id = ?",
            (tid,),
        ).fetchone()
        if row is None or str(row["state"]) not in ACTIVE_STATES:
            conn.commit()
            return False
        if str(row["state"]) == STATE_PENDING:
            conn.execute(
                """
                UPDATE task_runs
                SET cancel_requested = 1, state = ?, revision = revision + 1,
                    finished_at = ?, heartbeat_at = ?,
                    error = 'Cancellation requested.'
                WHERE task_id = ?
                """,
                (STATE_REVOKED, now, now, tid),
            )
        else:
            conn.execute(
                """
                UPDATE task_runs
                SET cancel_requested = 1, revision = revision + 1,
                    heartbeat_at = ?
                WHERE task_id = ?
                """,
                (now, tid),
            )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def is_cancel_requested(task_id: str) -> bool:
    tid = str(task_id or "").strip()
    if not tid:
        return False
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT cancel_requested FROM task_runs WHERE task_id = ?",
            (tid,),
        ).fetchone()
        return bool(row and row["cancel_requested"])
    finally:
        conn.close()


def claim_next_task(
    runner_id: str,
    *,
    lease_seconds: float = _DEFAULT_LEASE_SECONDS,
) -> dict[str, Any] | None:
    """Atomically claim the oldest queued task for one runner."""
    safe_runner_id = str(runner_id or "").strip()
    if not safe_runner_id:
        raise ValueError("runner_id is required")
    lease_seconds = max(5.0, float(lease_seconds))
    now = time.time()
    lease_id = uuid.uuid4().hex
    conn = _connect()
    try:
        _begin_immediate(conn)
        _requeue_expired_locked(conn, now)
        row = conn.execute(
            """
            SELECT task_id FROM task_runs
            WHERE state = ? AND cancel_requested = 0
            ORDER BY queued_at ASC, created_at ASC
            LIMIT 1
            """,
            (STATE_PENDING,),
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        task_id = str(row["task_id"])
        updated = conn.execute(
            """
            UPDATE task_runs
            SET state = ?, revision = revision + 1, runner_id = ?,
                lease_id = ?, lease_expires_at = ?, attempts = attempts + 1,
                started_at = COALESCE(started_at, ?), heartbeat_at = ?,
                error = NULL
            WHERE task_id = ? AND state = ? AND cancel_requested = 0
            """,
            (
                STATE_STARTED,
                safe_runner_id,
                lease_id,
                now + lease_seconds,
                now,
                now,
                task_id,
                STATE_PENDING,
            ),
        ).rowcount
        if not updated:
            conn.commit()
            return None
        claimed = conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        conn.commit()
        return _row_to_record(claimed)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def heartbeat_task(
    task_id: str,
    lease_id: str,
    *,
    lease_seconds: float = _DEFAULT_LEASE_SECONDS,
) -> bool:
    now = time.time()
    conn = _connect()
    try:
        updated = conn.execute(
            """
            UPDATE task_runs
            SET heartbeat_at = ?, lease_expires_at = ?
            WHERE task_id = ? AND lease_id = ? AND state = ?
            """,
            (
                now,
                now + max(5.0, float(lease_seconds)),
                str(task_id or "").strip(),
                str(lease_id or "").strip(),
                STATE_STARTED,
            ),
        ).rowcount
        return bool(updated)
    finally:
        conn.close()


def update_task_progress(
    task_id: str,
    *,
    current_step: str | None = None,
    state_json: Any = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Revision-checked progress mutation, mirroring TaskFlow semantics."""
    tid = str(task_id or "").strip()
    if not tid:
        return {"applied": False, "reason": "not_found"}
    conn = _connect()
    try:
        _begin_immediate(conn)
        row = conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ?",
            (tid,),
        ).fetchone()
        if row is None:
            conn.commit()
            return {"applied": False, "reason": "not_found"}
        revision = int(row["revision"] or 0)
        if expected_revision is not None and revision != int(expected_revision):
            conn.commit()
            return {
                "applied": False,
                "reason": "revision_conflict",
                "current": _row_to_record(row),
            }
        conn.execute(
            """
            UPDATE task_runs
            SET current_step = ?, state_json = ?, revision = revision + 1,
                heartbeat_at = ?
            WHERE task_id = ?
            """,
            (
                str(current_step or "").strip() or None,
                None if state_json is None else _json_dumps(state_json),
                time.time(),
                tid,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ?",
            (tid,),
        ).fetchone()
        conn.commit()
        return {"applied": True, "task": _row_to_record(updated)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _mark_terminal(
    task_id: str,
    lease_id: str,
    state: str,
    *,
    result: Any = None,
    error: str | None = None,
) -> bool:
    if state not in TERMINAL_STATES:
        raise ValueError(f"Invalid terminal state: {state}")
    now = time.time()
    conn = _connect()
    try:
        updated = conn.execute(
            """
            UPDATE task_runs
            SET state = ?, revision = revision + 1, result_json = ?,
                error = ?, finished_at = ?, heartbeat_at = ?,
                lease_expires_at = NULL
            WHERE task_id = ? AND lease_id = ? AND state = ?
            """,
            (
                state,
                None if result is None else _json_dumps(result),
                str(error or "").strip() or None,
                now,
                now,
                str(task_id or "").strip(),
                str(lease_id or "").strip(),
                STATE_STARTED,
            ),
        ).rowcount
        return bool(updated)
    finally:
        conn.close()


def _register_runner(runner_id: str, status: str = "running") -> None:
    now = time.time()
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO task_runner_instances (
                runner_id, hostname, pid, status, started_at, heartbeat_at, stopped_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(runner_id) DO UPDATE SET
                hostname = excluded.hostname,
                pid = excluded.pid,
                status = excluded.status,
                started_at = excluded.started_at,
                heartbeat_at = excluded.heartbeat_at,
                stopped_at = NULL
            """,
            (runner_id, socket.gethostname(), os.getpid(), status, now, now),
        )
    finally:
        conn.close()


def _heartbeat_runner(runner_id: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE task_runner_instances
            SET status = 'running', heartbeat_at = ?, stopped_at = NULL
            WHERE runner_id = ?
            """,
            (time.time(), runner_id),
        )
    finally:
        conn.close()


def _stop_runner_record(runner_id: str) -> None:
    now = time.time()
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE task_runner_instances
            SET status = 'stopped', heartbeat_at = ?, stopped_at = ?
            WHERE runner_id = ?
            """,
            (now, now, runner_id),
        )
    finally:
        conn.close()


def runner_is_healthy(*, max_age_seconds: float = 60.0) -> bool:
    cutoff = time.time() - max(5.0, float(max_age_seconds))
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT 1 FROM task_runner_instances
            WHERE status = 'running' AND heartbeat_at >= ?
            LIMIT 1
            """,
            (cutoff,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def get_task_registry_summary() -> dict[str, Any]:
    conn = _connect()
    try:
        counts = {
            str(row["state"]): int(row["total"])
            for row in conn.execute(
                "SELECT state, COUNT(*) AS total FROM task_runs GROUP BY state"
            ).fetchall()
        }
        latest_runner = conn.execute(
            """
            SELECT runner_id, hostname, pid, status, started_at, heartbeat_at
            FROM task_runner_instances
            ORDER BY heartbeat_at DESC
            LIMIT 1
            """
        ).fetchone()
        return {
            "db_path": get_task_db_path(),
            "runner_healthy": runner_is_healthy(),
            "task_counts": counts,
            "latest_runner": dict(latest_runner) if latest_runner is not None else None,
        }
    finally:
        conn.close()


def execute_claimed_task(
    task: dict[str, Any],
    *,
    run_fn: Callable[[dict[str, Any]], Any] | None = None,
    app_context_factory: Callable[[], ContextManager[Any]] | None = None,
    lease_seconds: float = _DEFAULT_LEASE_SECONDS,
    heartbeat_seconds: float = _DEFAULT_HEARTBEAT_SECONDS,
    runner_id: str | None = None,
) -> dict[str, Any] | None:
    """Execute one claimed task while renewing its durable lease."""
    task_id = str(task.get("task_id") or "").strip()
    lease_id = str(task.get("lease_id") or "").strip()
    if not task_id or not lease_id or str(task.get("state") or "") != STATE_STARTED:
        raise ValueError("Task must be claimed before execution.")
    fn = run_fn or _import_target(str(task.get("target") or ""))
    payload = dict(task.get("payload") or {})
    payload["_dispatch_task_id"] = task_id
    heartbeat_seconds = max(1.0, float(heartbeat_seconds))
    lease_seconds = max(heartbeat_seconds * 2.0, float(lease_seconds))
    stop_heartbeat = threading.Event()

    def _heartbeat_loop() -> None:
        while not stop_heartbeat.wait(heartbeat_seconds):
            try:
                heartbeat_task(task_id, lease_id, lease_seconds=lease_seconds)
                if runner_id:
                    _heartbeat_runner(runner_id)
            except Exception:
                logger.exception("Failed to heartbeat durable task %s", task_id)

    heartbeat_thread = threading.Thread(
        target=_heartbeat_loop,
        name=f"task-lease-{task_id[:12]}",
        daemon=True,
    )
    heartbeat_thread.start()
    context = app_context_factory() if app_context_factory is not None else nullcontext()
    try:
        with context:
            result = fn(payload)
        terminal_state = STATE_REVOKED if is_cancel_requested(task_id) else STATE_SUCCESS
        _mark_terminal(task_id, lease_id, terminal_state, result=result)
    except Exception as exc:  # noqa: BLE001 - persist the failure and keep runner alive
        error_text = f"{exc}\n{traceback.format_exc(limit=30)}"
        _mark_terminal(task_id, lease_id, STATE_FAILURE, error=error_text)
        logger.exception("Durable BioLab task failed: %s", task_id)
    finally:
        stop_heartbeat.set()
        heartbeat_thread.join(timeout=max(1.0, heartbeat_seconds + 1.0))
        if runner_id:
            _heartbeat_runner(runner_id)
    return get_task_record(task_id)


def _build_runner_app():
    from backend.app_factory import create_app

    # The runner only needs Flask application context. The claimed task target
    # is imported lazily by _import_target(); registering every HTTP blueprint
    # would initialize unrelated services in a process that never serves HTTP.
    return create_app()


def run_forever(
    *,
    runner_id: str | None = None,
    poll_seconds: float = _DEFAULT_POLL_SECONDS,
    lease_seconds: float = _DEFAULT_LEASE_SECONDS,
    heartbeat_seconds: float = _DEFAULT_HEARTBEAT_SECONDS,
    stop_event: threading.Event | None = None,
) -> None:
    """Run the standalone single-concurrency BioLab controller loop."""
    runner_id = str(
        runner_id
        or os.environ.get("BIOLAB_TASK_RUNNER_ID")
        or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    ).strip()
    stop_event = stop_event or threading.Event()
    poll_seconds = max(0.1, float(poll_seconds))
    _register_runner(runner_id)
    app = _build_runner_app()
    if os.environ.get("MAPCORE_DATABASE_URL"):
        from backend.services.runtime.mapcore_runner import serve
        threading.Thread(target=serve, args=(stop_event, app.app_context),
            name="mapcore-outbox", daemon=True).start()
    logger.info("Durable BioLab runner started: %s db=%s", runner_id, get_task_db_path())
    try:
        while not stop_event.is_set():
            _heartbeat_runner(runner_id)
            task = claim_next_task(runner_id, lease_seconds=lease_seconds)
            if task is None:
                stop_event.wait(poll_seconds)
                continue
            logger.info(
                "Durable BioLab runner claimed %s domain_task=%s attempt=%s",
                task.get("task_id"),
                task.get("domain_task_id"),
                task.get("attempts"),
            )
            finished = execute_claimed_task(
                task,
                app_context_factory=app.app_context,
                lease_seconds=lease_seconds,
                heartbeat_seconds=heartbeat_seconds,
                runner_id=runner_id,
            )
            logger.info(
                "Durable BioLab runner finished %s state=%s attempt=%s",
                task.get("task_id"),
                (finished or {}).get("state"),
                task.get("attempts"),
            )
    finally:
        _stop_runner_record(runner_id)
        logger.info("Durable BioLab runner stopped: %s", runner_id)


def _reset_for_tests(path: str | None = None) -> None:
    """Reset process caches; tests should point the DB at a temporary path."""
    if path is not None:
        os.environ[_DB_ENV] = str(path)
    with _SCHEMA_LOCK:
        _SCHEMA_READY_PATHS.clear()
    _LOCAL_TARGETS.clear()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the durable BioLab task controller.")
    parser.add_argument("--once", action="store_true", help="Claim and execute at most one task.")
    parser.add_argument("--healthcheck", action="store_true", help="Check for a live runner heartbeat.")
    return parser.parse_args()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = _parse_args()
    if args.healthcheck:
        max_age = _env_float("BIOLAB_TASK_RUNNER_HEALTH_MAX_AGE_SECONDS", 60.0)
        return 0 if runner_is_healthy(max_age_seconds=max_age) else 1
    if args.once:
        runner_id = f"once:{socket.gethostname()}:{os.getpid()}"
        _register_runner(runner_id)
        try:
            task = claim_next_task(runner_id)
            if task is None:
                return 0
            app = _build_runner_app()
            execute_claimed_task(
                task,
                app_context_factory=app.app_context,
                runner_id=runner_id,
            )
            return 0 if get_task_state(str(task.get("task_id"))) != STATE_FAILURE else 1
        finally:
            _stop_runner_record(runner_id)

    stop_event = threading.Event()

    def _request_stop(signum, _frame) -> None:
        logger.info("BioLab runner received signal %s; draining current task.", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    from backend.services.runtime.native_session_reaper_service import (
        start_native_session_reaper, stop_native_session_reaper,
    )
    start_native_session_reaper()
    try:
        run_forever(
            poll_seconds=_env_float("BIOLAB_TASK_RUNNER_POLL_SECONDS", _DEFAULT_POLL_SECONDS),
            lease_seconds=_env_float("BIOLAB_TASK_LEASE_SECONDS", _DEFAULT_LEASE_SECONDS),
            heartbeat_seconds=_env_float(
                "BIOLAB_TASK_HEARTBEAT_SECONDS",
                _DEFAULT_HEARTBEAT_SECONDS,
            ),
            stop_event=stop_event,
        )
    finally:
        stop_native_session_reaper()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
