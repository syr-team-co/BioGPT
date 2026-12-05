from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

CHAT_RUN_ACTIVE_STATUSES = {"queued", "running", "aborting"}
CHAT_RUN_TERMINAL_STATUSES = {"completed", "aborted", "failed"}
CHAT_RUN_STATUSES = CHAT_RUN_ACTIVE_STATUSES | CHAT_RUN_TERMINAL_STATUSES

_WRITE_LOCK = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


class SpecialistChatRunNotFoundError(KeyError):
    pass


class SpecialistChatRunConflictError(RuntimeError):
    def __init__(self, run: dict[str, Any]) -> None:
        self.run = deepcopy(run)
        super().__init__(
            "This Specialist conversation already has an active Chat Run: "
            f"{run.get('run_id')}"
        )


class SpecialistChatRunAborted(RuntimeError):
    def __init__(self, run_id: str) -> None:
        self.run_id = str(run_id)
        super().__init__(f"Specialist Chat Run was aborted: {self.run_id}")


@dataclass
class _ActiveRun:
    cancel_event: threading.Event = field(default_factory=threading.Event)
    callbacks: list[Callable[[], None]] = field(default_factory=list)
    future: Future[Any] | None = None
    partial_content: str = ""
    last_partial_persist_monotonic: float = 0.0


class SpecialistChatRunService:
    """Session-owned durable state for one cancellable Specialist chat turn.

    The project-local JSON record is the recovery/read model. Live cancellation
    handles deliberately stay in memory because model streams and foreground
    processes cannot be resumed safely after a backend restart.
    """

    def __init__(self, *, max_workers: int = 4) -> None:
        self._active: dict[str, _ActiveRun] = {}
        self._active_lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)),
            thread_name_prefix="specialist-chat-run",
        )

    @staticmethod
    def project_root(project_path: str) -> Path:
        raw = str(project_path or "").strip()
        if not raw:
            raise ValueError("project_path is required")
        root = Path(raw).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"Project directory does not exist: {root}")
        return root

    @classmethod
    def runs_root(cls, project_path: str) -> Path:
        return cls.project_root(project_path) / ".biolab" / "session_engine" / "chat_runs"

    @classmethod
    def run_path(cls, project_path: str, run_id: str) -> Path:
        clean_run_id = str(run_id or "").strip()
        if not clean_run_id.startswith("chr_") or not clean_run_id[4:].isalnum():
            raise ValueError("Invalid Specialist Chat Run ID")
        return cls.runs_root(project_path) / f"{clean_run_id}.json"

    @classmethod
    def events_path(cls, project_path: str) -> Path:
        return cls.project_root(project_path) / ".biolab" / "session_engine" / "chat_run_events.jsonl"

    def _read(self, project_path: str, run_id: str) -> dict[str, Any]:
        path = self.run_path(project_path, run_id)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise SpecialistChatRunNotFoundError(run_id) from exc
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Specialist Chat Run record is unreadable: {run_id}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"Specialist Chat Run record is invalid: {run_id}")
        return payload

    def _append_event(self, project_path: str, event_type: str, run: dict[str, Any]) -> None:
        event = {
            "schema": "syrbiogpt.session.chat-run-event.v1",
            "event_id": f"cre_{uuid.uuid4().hex}",
            "event_type": event_type,
            "run_id": run.get("run_id"),
            "conversation_id": run.get("conversation_id"),
            "gateway_session_id": run.get("gateway_session_id"),
            "status": run.get("status"),
            "occurred_at": _utc_now(),
        }
        path = self.events_path(project_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _persist(
        self,
        project_path: str,
        run: dict[str, Any],
        *,
        event_type: str,
    ) -> dict[str, Any]:
        run["updated_at"] = _utc_now()
        with _WRITE_LOCK:
            _write_json_atomic(self.run_path(project_path, str(run["run_id"])), run)
            self._append_event(project_path, event_type, run)
        self._observe(run, event_type)
        return deepcopy(run)

    @staticmethod
    def _observe(run: dict[str, Any], event_type: str) -> None:
        if event_type not in {
            "specialist.chat.run.started",
            "specialist.chat.run.completed",
            "specialist.chat.run.aborted",
            "specialist.chat.run.failed",
        }:
            return
        try:
            from backend.services.observer.observer_engine import observer_engine

            observer_engine.record(
                event_type=event_type,
                project_id=observer_engine.project_id_for_path(
                    str(run.get("project_path") or "")
                ),
                project_path=str(run.get("project_path") or ""),
                source="gateway.specialist_chat",
                subject_type="specialist_chat_run",
                subject_id=str(run.get("run_id") or ""),
                payload={
                    "run_id": run.get("run_id"),
                    "status": run.get("status"),
                    "specialist_instance_id": run.get("specialist_instance_id"),
                    "worker_id": run.get("worker_id"),
                    "abort_reason": run.get("abort_reason"),
                    "error": run.get("error"),
                },
                session_id=str(run.get("gateway_session_id") or "") or None,
                conversation_id=str(run.get("conversation_id") or "") or None,
                correlation_id=str(run.get("run_id") or "") or None,
                severity="warning" if run.get("status") in {"aborted", "failed"} else "info",
                idempotency_key=f"specialist-chat-run:{run.get('run_id')}:{run.get('status')}",
            )
        except Exception:
            pass

    def create(
        self,
        project_path: str,
        *,
        conversation_id: str,
        worker_type: str,
        worker_name: str = "",
        worker_id: int = 0,
        roster_entry_id: str = "",
        specialist_instance_id: str = "",
        request_message: str = "",
        request_attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        root = self.project_root(project_path)
        clean_conversation_id = str(conversation_id or "").strip()
        if not clean_conversation_id:
            raise ValueError("conversation_id is required")
        existing = self.find_active(str(root), conversation_id=clean_conversation_id)
        if existing is not None:
            raise SpecialistChatRunConflictError(existing)
        run_id = f"chr_{uuid.uuid4().hex}"
        now = _utc_now()
        run = {
            "schema": "syrbiogpt.session.specialist-chat-run.v1",
            "run_id": run_id,
            "project_path": str(root),
            "conversation_id": clean_conversation_id,
            "gateway_session_id": None,
            "specialist_instance_id": str(specialist_instance_id or "").strip() or None,
            "worker_id": max(0, int(worker_id or 0)) or None,
            "worker_type": str(worker_type or "").strip(),
            "worker_name": str(worker_name or "").strip() or None,
            "roster_entry_id": str(roster_entry_id or "").strip() or None,
            "status": "queued",
            "partial_content": "",
            "result": None,
            "error": None,
            "abort_reason": None,
            "abort_requested_at": None,
            "partial_message_persisted": False,
            "request_message_preview": str(request_message or "").strip()[:500],
            "request_attachments": deepcopy(request_attachments or [])[:8],
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "updated_at": now,
        }
        with self._active_lock:
            self._active[run_id] = _ActiveRun()
        return self._persist(str(root), run, event_type="specialist.chat.run.queued")

    def get(self, project_path: str, run_id: str) -> dict[str, Any]:
        run = self._read(project_path, run_id)
        with self._active_lock:
            active = self._active.get(str(run_id or ""))
            if active and active.partial_content:
                run["partial_content"] = active.partial_content
        return deepcopy(run)

    def list(self, project_path: str, *, conversation_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        root = self.runs_root(project_path)
        if not root.exists():
            return []
        rows: list[dict[str, Any]] = []
        for path in sorted(root.glob("chr_*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(row, dict):
                continue
            if conversation_id and str(row.get("conversation_id") or "") != conversation_id:
                continue
            rows.append(row)
            if len(rows) >= max(1, min(int(limit or 100), 500)):
                break
        return deepcopy(rows)

    def activity_for_specialist(
        self,
        project_path: str,
        *,
        specialist_instance_id: str,
    ) -> dict[str, Any]:
        """Summarize live and recent Chat Run activity for Runtime reclamation."""
        target = str(specialist_instance_id or "").strip()
        latest_at = ""
        active_run_ids: list[str] = []
        if not target:
            return {"active": False, "active_run_ids": [], "last_activity_at": None}
        for run in self.list(project_path, limit=500):
            if str(run.get("specialist_instance_id") or "").strip() != target:
                continue
            updated_at = str(
                run.get("updated_at")
                or run.get("finished_at")
                or run.get("started_at")
                or run.get("created_at")
                or ""
            ).strip()
            if updated_at > latest_at:
                latest_at = updated_at
            if str(run.get("status") or "").strip().lower() not in CHAT_RUN_ACTIVE_STATUSES:
                continue
            run_id = str(run.get("run_id") or "").strip()
            with self._active_lock:
                live = bool(run_id and run_id in self._active)
            if live:
                active_run_ids.append(run_id)
        return {
            "active": bool(active_run_ids),
            "active_run_ids": active_run_ids,
            "last_activity_at": latest_at or None,
        }

    def find_active(self, project_path: str, *, conversation_id: str) -> dict[str, Any] | None:
        try:
            runs = self.list(project_path, conversation_id=conversation_id, limit=20)
        except ValueError:
            # History reads retain their legacy empty-state behavior while a
            # project path is being resolved or before it has been created.
            return None
        for run in runs:
            if str(run.get("status") or "") not in CHAT_RUN_ACTIVE_STATUSES:
                continue
            run_id = str(run.get("run_id") or "")
            with self._active_lock:
                live = run_id in self._active
            if not live:
                # A persisted active state without a live handle means the
                # backend restarted. It cannot be resumed safely.
                run["status"] = "failed"
                run["error"] = "Backend restarted before this Chat Run finished."
                run["finished_at"] = _utc_now()
                self._persist(project_path, run, event_type="specialist.chat.run.failed")
                continue
            return run
        return None

    def mark_running(
        self,
        project_path: str,
        run_id: str,
        *,
        gateway_session_id: str = "",
        specialist_instance_id: str = "",
        worker_id: int = 0,
        worker_type: str = "",
        worker_name: str = "",
        roster_entry_id: str = "",
    ) -> dict[str, Any]:
        run = self._read(project_path, run_id)
        if str(run.get("status") or "") == "aborted":
            raise SpecialistChatRunAborted(run_id)
        run["status"] = "running"
        run["started_at"] = run.get("started_at") or _utc_now()
        if gateway_session_id:
            run["gateway_session_id"] = str(gateway_session_id)
        if specialist_instance_id:
            run["specialist_instance_id"] = str(specialist_instance_id)
        if int(worker_id or 0) > 0:
            run["worker_id"] = int(worker_id)
        if worker_type:
            run["worker_type"] = str(worker_type)
        if worker_name:
            run["worker_name"] = str(worker_name)
        if roster_entry_id:
            run["roster_entry_id"] = str(roster_entry_id)
        return self._persist(project_path, run, event_type="specialist.chat.run.started")

    def update_activity(self, project_path: str, run_id: str, activity: dict[str, Any]) -> dict[str, Any]:
        """Server lifecycle hints, never assistant text or completion evidence."""
        with _WRITE_LOCK:
            run = self._read(project_path, run_id)
            if str(run.get("status") or "") in CHAT_RUN_TERMINAL_STATUSES:
                return run
            value = {key: activity[key] for key in (
                "phase", "message", "tool_name", "step", "request_phase", "attempt",
                "max_attempts", "connect_timeout", "read_timeout", "elapsed_seconds",
            ) if key in activity}
            if run.get("activity") == value:
                return run
            run["activity"] = value
            return self._persist(project_path, run, event_type="specialist.chat.run.activity")

    def update_partial(self, project_path: str, run_id: str, content: str) -> dict[str, Any]:
        clean_content = str(content or "")[-100_000:]
        now = time.monotonic()
        with self._active_lock:
            active = self._active.get(str(run_id or ""))
            if active is not None:
                active.partial_content = clean_content
                should_persist = now - active.last_partial_persist_monotonic >= 0.2
                if should_persist:
                    active.last_partial_persist_monotonic = now
            else:
                should_persist = True
        if not should_persist:
            return self.get(project_path, run_id)
        with _WRITE_LOCK:
            run = self._read(project_path, run_id)
            if str(run.get("status") or "") in CHAT_RUN_TERMINAL_STATUSES:
                return run
            run["partial_content"] = clean_content
            return self._persist(
                project_path,
                run,
                event_type="specialist.chat.run.progress",
            )

    def complete(self, project_path: str, run_id: str, *, result: dict[str, Any]) -> dict[str, Any]:
        with _WRITE_LOCK:
            run = self._read(project_path, run_id)
            if str(run.get("status") or "") == "aborted" or self.is_cancel_requested(run_id):
                return self.finalize_aborted(project_path, run_id)
            failed = result.get('chat_run_status') == 'failed'
            run["status"] = "failed" if failed else "completed"
            run["result"] = deepcopy(result)
            if failed:
                run['error'] = str((result.get('tool_call_diagnostic') or result.get('task_plan_diagnostic') or {}).get('reason')
                                   or result.get('content') or 'Chat tool processing failed')[:4000]
            run["partial_content"] = str(
                (result or {}).get("content") or run.get("partial_content") or ""
            )
            run["finished_at"] = _utc_now()
            persisted = self._persist(
                project_path,
                run,
                event_type="specialist.chat.run.failed" if failed else "specialist.chat.run.completed",
            )
        self.release(run_id)
        return persisted

    def fail(self, project_path: str, run_id: str, *, error: str) -> dict[str, Any]:
        with _WRITE_LOCK:
            run = self._read(project_path, run_id)
            if str(run.get("status") or "") == "aborted" or self.is_cancel_requested(run_id):
                return self.finalize_aborted(project_path, run_id)
            with self._active_lock:
                active = self._active.get(str(run_id or ""))
                if active and active.partial_content:
                    run["partial_content"] = active.partial_content
            run["status"] = "failed"
            run["error"] = str(error or "Specialist Chat Run failed")[:4000]
            run["finished_at"] = _utc_now()
            persisted = self._persist(
                project_path,
                run,
                event_type="specialist.chat.run.failed",
            )
        self.release(run_id)
        return persisted

    def abort(self, project_path: str, run_id: str, *, reason: str = "") -> dict[str, Any]:
        with self._active_lock:
            active = self._active.get(run_id)
            callbacks = list(active.callbacks) if active else []
            if active:
                active.cancel_event.set()
            partial_content = active.partial_content if active else ""
        with _WRITE_LOCK:
            run = self._read(project_path, run_id)
            if str(run.get("status") or "") in CHAT_RUN_TERMINAL_STATUSES:
                return run
            run["status"] = "aborted"
            run["abort_reason"] = str(reason or "Stopped by user")[:1000]
            run["abort_requested_at"] = _utc_now()
            run["finished_at"] = run["abort_requested_at"]
            if partial_content:
                run["partial_content"] = partial_content
            persisted = self._persist(
                project_path,
                run,
                event_type="specialist.chat.run.aborted",
            )
        for callback in callbacks:
            try:
                callback()
            except Exception:
                pass
        return persisted

    def finalize_aborted(self, project_path: str, run_id: str) -> dict[str, Any]:
        with _WRITE_LOCK:
            run = self._read(project_path, run_id)
            with self._active_lock:
                active = self._active.get(str(run_id or ""))
                if active and active.partial_content:
                    run["partial_content"] = active.partial_content
            run["status"] = "aborted"
            run["abort_reason"] = str(run.get("abort_reason") or "Stopped by user")
            run["finished_at"] = run.get("finished_at") or _utc_now()
            persisted = self._persist(
                project_path,
                run,
                event_type="specialist.chat.run.aborted",
            )
        self.release(run_id)
        return persisted

    def mark_partial_message_persisted(self, project_path: str, run_id: str) -> dict[str, Any]:
        run = self._read(project_path, run_id)
        if run.get("partial_message_persisted"):
            return run
        run["partial_message_persisted"] = True
        return self._persist(project_path, run, event_type="specialist.chat.run.partial_persisted")

    def cancel_event(self, run_id: str) -> threading.Event | None:
        with self._active_lock:
            active = self._active.get(str(run_id or ""))
            return active.cancel_event if active else None

    def is_cancel_requested(self, run_id: str) -> bool:
        event = self.cancel_event(run_id)
        return bool(event and event.is_set())

    def add_cancel_callback(self, run_id: str, callback: Callable[[], None]) -> None:
        if not callable(callback):
            return
        call_now = False
        with self._active_lock:
            active = self._active.get(str(run_id or ""))
            if active is None:
                return
            if active.cancel_event.is_set():
                call_now = True
            else:
                active.callbacks.append(callback)
        if call_now:
            try:
                callback()
            except Exception:
                pass

    def submit(self, run_id: str, callback: Callable[[], Any]) -> Future[Any]:
        with self._active_lock:
            active = self._active.get(str(run_id or ""))
            if active is None:
                raise SpecialistChatRunNotFoundError(run_id)
            future = self._executor.submit(callback)
            active.future = future
            return future

    def release(self, run_id: str) -> None:
        with self._active_lock:
            self._active.pop(str(run_id or ""), None)


specialist_chat_run_service = SpecialistChatRunService(
    max_workers=int(os.getenv("SPECIALIST_CHAT_MAX_CONCURRENT_RUNS", "4") or 4)
)
