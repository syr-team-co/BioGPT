from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Iterator

from backend.services.session.domain import SessionIdempotencyConflictError, utc_now_iso

_WRITE_LOCK = threading.RLock()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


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


class ProjectSessionStore:
    """Project-local Session ledger with an automatically repaired read model."""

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
    def session_root(cls, project_path: str) -> Path:
        return cls.project_root(project_path) / ".biolab" / "session_engine"

    @classmethod
    def events_file(cls, project_path: str) -> Path:
        return cls.session_root(project_path) / "events.jsonl"

    @classmethod
    def state_file(cls, project_path: str) -> Path:
        return cls.session_root(project_path) / "state.json"

    @classmethod
    @contextmanager
    def _write_guard(cls, project_path: str) -> Iterator[None]:
        root = cls.session_root(project_path)
        root.mkdir(parents=True, exist_ok=True)
        lock_path = root / ".write.lock"
        with _WRITE_LOCK:
            with lock_path.open("a+", encoding="utf-8") as lock_handle:
                lock_backend = "thread"
                try:
                    import fcntl

                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
                    lock_backend = "fcntl"
                except (ImportError, OSError):
                    try:
                        import msvcrt

                        lock_handle.seek(0, os.SEEK_END)
                        if lock_handle.tell() == 0:
                            lock_handle.write("0")
                            lock_handle.flush()
                        lock_handle.seek(0)
                        msvcrt.locking(lock_handle.fileno(), msvcrt.LK_LOCK, 1)
                        lock_backend = "msvcrt"
                    except (ImportError, OSError):
                        lock_backend = "thread"
                try:
                    yield
                finally:
                    if lock_backend == "fcntl":
                        try:
                            import fcntl

                            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                        except (ImportError, OSError):
                            pass
                    elif lock_backend == "msvcrt":
                        try:
                            import msvcrt

                            lock_handle.seek(0)
                            msvcrt.locking(lock_handle.fileno(), msvcrt.LK_UNLCK, 1)
                        except (ImportError, OSError):
                            pass

    @staticmethod
    def _initial_state(project_path: str) -> dict[str, Any]:
        return {
            "schema": "syrbiogpt.session.state.v1",
            "project_path": str(Path(project_path).expanduser().resolve()),
            "revision": 0,
            "event_count": 0,
            "updated_at": None,
            "sessions": {},
            "checkpoints": {},
            "idempotency": {},
            "last_event": None,
        }

    @classmethod
    def _read_events(cls, project_path: str) -> list[dict[str, Any]]:
        path = cls.events_file(project_path)
        if not path.exists():
            return []
        events: list[dict[str, Any]] = []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        for line_number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"Session ledger is corrupt at line {line_number}: {exc}"
                ) from exc
            if not isinstance(event, dict):
                raise RuntimeError(f"Session ledger entry {line_number} is not an object")
            events.append(event)
        return events

    @staticmethod
    def _apply_event(state: dict[str, Any], event: dict[str, Any]) -> None:
        payload = dict(event.get("payload") or {})
        session = payload.get("session")
        if isinstance(session, dict) and str(session.get("session_id") or "").strip():
            state["sessions"][str(session["session_id"])] = deepcopy(session)
        checkpoint = payload.get("checkpoint")
        if isinstance(checkpoint, dict) and str(checkpoint.get("checkpoint_id") or "").strip():
            state["checkpoints"][str(checkpoint["checkpoint_id"])] = deepcopy(checkpoint)
        idempotency_key = str(event.get("idempotency_key") or "").strip()
        if idempotency_key:
            state["idempotency"][idempotency_key] = {
                "event_id": event.get("event_id"),
                "event_type": event.get("event_type"),
                "session_id": event.get("session_id"),
                "result": deepcopy(payload.get("result")),
            }
        state["revision"] = int(event.get("sequence") or 0)
        state["event_count"] = int(state.get("event_count") or 0) + 1
        state["updated_at"] = event.get("occurred_at")
        state["last_event"] = deepcopy(event)

    @classmethod
    def _replay(cls, project_path: str, events: list[dict[str, Any]]) -> dict[str, Any]:
        state = cls._initial_state(project_path)
        for expected_sequence, event in enumerate(events, start=1):
            actual_sequence = int(event.get("sequence") or 0)
            if actual_sequence != expected_sequence:
                raise RuntimeError(
                    "Session ledger sequence is invalid: "
                    f"expected {expected_sequence}, found {actual_sequence}"
                )
            cls._apply_event(state, event)
        return state

    @classmethod
    def _consistent_state_unlocked(cls, project_path: str) -> dict[str, Any]:
        events = cls._read_events(project_path)
        state = _read_json(cls.state_file(project_path))
        state_last_event_id = str((state.get("last_event") or {}).get("event_id") or "")
        ledger_last_event_id = str(events[-1].get("event_id") or "") if events else ""
        consistent = (
            state.get("schema") == "syrbiogpt.session.state.v1"
            and int(state.get("revision") or 0) == len(events)
            and int(state.get("event_count") or 0) == len(events)
            and state_last_event_id == ledger_last_event_id
        )
        if consistent:
            return state
        state = cls._replay(project_path, events)
        _write_json_atomic(cls.state_file(project_path), state)
        return state

    def state(self, project_path: str) -> dict[str, Any]:
        with self._write_guard(project_path):
            return deepcopy(self._consistent_state_unlocked(project_path))

    def transact(
        self,
        project_path: str,
        *,
        idempotency_key: str,
        actor_id: str,
        session_id: str | None = None,
        builder: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> tuple[dict[str, Any], bool]:
        with self._write_guard(project_path):
            state = self._consistent_state_unlocked(project_path)
            previous = state.get("idempotency", {}).get(idempotency_key)
            if isinstance(previous, dict):
                previous_session_id = str(previous.get("session_id") or "")
                if session_id and previous_session_id != str(session_id):
                    raise SessionIdempotencyConflictError(
                        "idempotency_key is already bound to Session "
                        f"{previous_session_id}"
                    )
                result = previous.get("result")
                return deepcopy(result) if isinstance(result, dict) else {}, True

            spec = dict(builder(deepcopy(state)) or {})
            if spec.get("noop"):
                result = spec.get("result")
                return deepcopy(result) if isinstance(result, dict) else {}, True
            event_type = str(spec.get("event_type") or "").strip()
            session = spec.get("session")
            if not event_type or not isinstance(session, dict):
                raise ValueError("Session transaction requires event_type and session")
            session_id = str(session.get("session_id") or "").strip()
            if not session_id:
                raise ValueError("Session transaction requires session_id")
            result = spec.get("result")
            result = deepcopy(result) if isinstance(result, dict) else {"session": deepcopy(session)}
            event = {
                "schema": "syrbiogpt.session.event.v1",
                "event_id": f"sev_{uuid.uuid4().hex}",
                "sequence": int(state.get("revision") or 0) + 1,
                "event_type": event_type,
                "session_id": session_id,
                "project_id": session.get("project_id"),
                "project_path": str(self.project_root(project_path)),
                "actor_id": str(actor_id or "system").strip() or "system",
                "idempotency_key": idempotency_key,
                "occurred_at": utc_now_iso(),
                "payload": {
                    "session": deepcopy(session),
                    "checkpoint": deepcopy(spec.get("checkpoint")),
                    "metadata": deepcopy(spec.get("metadata") or {}),
                    "result": result,
                },
            }
            events_path = self.events_file(project_path)
            events_path.parent.mkdir(parents=True, exist_ok=True)
            with events_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._apply_event(state, event)
            _write_json_atomic(self.state_file(project_path), state)
            return deepcopy(result), False

    def session(self, project_path: str, session_id: str) -> dict[str, Any] | None:
        row = self.state(project_path).get("sessions", {}).get(str(session_id))
        return deepcopy(row) if isinstance(row, dict) else None

    def sessions(self, project_path: str) -> list[dict[str, Any]]:
        rows = [deepcopy(row) for row in self.state(project_path).get("sessions", {}).values()]
        rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        return rows

    def checkpoints(self, project_path: str, session_id: str) -> list[dict[str, Any]]:
        rows = [
            deepcopy(row)
            for row in self.state(project_path).get("checkpoints", {}).values()
            if str(row.get("session_id") or "") == str(session_id)
        ]
        rows.sort(key=lambda row: int(row.get("session_version") or 0), reverse=True)
        return rows

    def events(self, project_path: str, session_id: str | None = None) -> list[dict[str, Any]]:
        rows = self._read_events(project_path)
        if session_id:
            rows = [row for row in rows if str(row.get("session_id") or "") == session_id]
        return deepcopy(rows)
