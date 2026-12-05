from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Iterator

from backend.services.runtime.domain import RuntimeIdempotencyConflictError, utc_now_iso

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


class ProjectRuntimeStore:
    """Append-only Runtime facts plus a replayable project-local projection."""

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
    def runtime_root(cls, project_path: str) -> Path:
        return cls.project_root(project_path) / ".biolab" / "runtime_engine"

    @classmethod
    def events_file(cls, project_path: str) -> Path:
        return cls.runtime_root(project_path) / "events.jsonl"

    @classmethod
    def state_file(cls, project_path: str) -> Path:
        return cls.runtime_root(project_path) / "state.json"

    @classmethod
    @contextmanager
    def _write_guard(cls, project_path: str) -> Iterator[None]:
        root = cls.runtime_root(project_path)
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
            "schema": "syrbiogpt.runtime.state.v1",
            "project_path": str(Path(project_path).expanduser().resolve()),
            "revision": 0,
            "event_count": 0,
            "updated_at": None,
            "runtimes": {},
            "idempotency": {},
            "last_event": None,
        }

    @classmethod
    def _read_events(cls, project_path: str) -> list[dict[str, Any]]:
        path = cls.events_file(project_path)
        if not path.exists():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        events: list[dict[str, Any]] = []
        for line_number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"Runtime ledger is corrupt at line {line_number}: {exc}"
                ) from exc
            if not isinstance(event, dict):
                raise RuntimeError(f"Runtime ledger entry {line_number} is not an object")
            events.append(event)
        return events

    @staticmethod
    def _apply_event(state: dict[str, Any], event: dict[str, Any]) -> None:
        payload = dict(event.get("payload") or {})
        runtime = payload.get("runtime")
        if isinstance(runtime, dict) and str(runtime.get("runtime_id") or "").strip():
            state["runtimes"][str(runtime["runtime_id"])] = deepcopy(runtime)
        key = str(event.get("idempotency_key") or "").strip()
        if key:
            state["idempotency"][key] = {
                "event_id": event.get("event_id"),
                "event_type": event.get("event_type"),
                "runtime_id": event.get("runtime_id"),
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
                    "Runtime ledger sequence is invalid: "
                    f"expected {expected_sequence}, found {actual_sequence}"
                )
            cls._apply_event(state, event)
        return state

    @classmethod
    def _consistent_state_unlocked(cls, project_path: str) -> dict[str, Any]:
        events = cls._read_events(project_path)
        state = _read_json(cls.state_file(project_path))
        state_last_id = str((state.get("last_event") or {}).get("event_id") or "")
        ledger_last_id = str(events[-1].get("event_id") or "") if events else ""
        consistent = (
            state.get("schema") == "syrbiogpt.runtime.state.v1"
            and int(state.get("revision") or 0) == len(events)
            and int(state.get("event_count") or 0) == len(events)
            and state_last_id == ledger_last_id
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
        runtime_id: str,
        actor_id: str,
        builder: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> tuple[dict[str, Any], bool]:
        with self._write_guard(project_path):
            state = self._consistent_state_unlocked(project_path)
            previous = state.get("idempotency", {}).get(idempotency_key)
            if isinstance(previous, dict):
                previous_runtime_id = str(previous.get("runtime_id") or "")
                if previous_runtime_id != str(runtime_id):
                    raise RuntimeIdempotencyConflictError(
                        "idempotency_key is already bound to Runtime "
                        f"{previous_runtime_id}"
                    )
                result = previous.get("result")
                return deepcopy(result) if isinstance(result, dict) else {}, True

            spec = dict(builder(deepcopy(state)) or {})
            if spec.get("noop"):
                result = spec.get("result")
                return deepcopy(result) if isinstance(result, dict) else {}, True
            event_type = str(spec.get("event_type") or "").strip()
            runtime = spec.get("runtime")
            if not event_type or not isinstance(runtime, dict):
                raise ValueError("Runtime transaction requires event_type and runtime")
            if str(runtime.get("runtime_id") or "") != str(runtime_id):
                raise ValueError("Runtime transaction changed runtime_id")
            result = spec.get("result")
            result = deepcopy(result) if isinstance(result, dict) else {"runtime": runtime}
            event_id = f"rev_{uuid.uuid4().hex}"
            result["runtime_event_id"] = event_id
            event = {
                "schema": "syrbiogpt.runtime.event.v1",
                "event_id": event_id,
                "sequence": int(state.get("revision") or 0) + 1,
                "event_type": event_type,
                "runtime_id": runtime_id,
                "session_id": runtime.get("session_id"),
                "project_id": runtime.get("project_id"),
                "project_path": str(self.project_root(project_path)),
                "actor_id": str(actor_id or "system").strip() or "system",
                "idempotency_key": idempotency_key,
                "occurred_at": utc_now_iso(),
                "payload": {
                    "runtime": deepcopy(runtime),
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

    def runtime(self, project_path: str, runtime_id: str) -> dict[str, Any] | None:
        row = self.state(project_path).get("runtimes", {}).get(str(runtime_id))
        return deepcopy(row) if isinstance(row, dict) else None

    def runtimes(self, project_path: str) -> list[dict[str, Any]]:
        rows = [deepcopy(row) for row in self.state(project_path).get("runtimes", {}).values()]
        rows.sort(
            key=lambda row: (
                int(row.get("generation") or 0),
                str(row.get("updated_at") or ""),
            ),
            reverse=True,
        )
        return rows

    def active_for_session(self, project_path: str, session_id: str) -> dict[str, Any] | None:
        for row in self.runtimes(project_path):
            if str(row.get("session_id") or "") != str(session_id):
                continue
            if str(row.get("status") or "") in {"starting", "running", "degraded"}:
                return row
        return None

    def active_for_specialist(
        self, project_path: str, specialist_instance_id: str
    ) -> dict[str, Any] | None:
        for row in self.runtimes(project_path):
            if str(row.get("specialist_instance_id") or "") != str(
                specialist_instance_id
            ):
                continue
            if str(row.get("status") or "") in {"starting", "running", "degraded"}:
                return row
        return None

    def events(self, project_path: str, runtime_id: str | None = None) -> list[dict[str, Any]]:
        rows = self._read_events(project_path)
        if runtime_id:
            rows = [row for row in rows if str(row.get("runtime_id") or "") == runtime_id]
        return deepcopy(rows)
