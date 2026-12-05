from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from backend.services.gateway.domain import (
    BindingDecision,
    MessageEnvelope,
    utc_now_iso,
)

_WRITE_LOCK = threading.RLock()
_TARGET_FIELDS = (
    "roster_entry_id",
    "specialist_profile_id",
    "specialist_instance_id",
    "worker_id",
)


class BindingNotFoundError(KeyError):
    """Raised when a requested conversation binding does not exist."""


class BindingVersionConflictError(RuntimeError):
    """Raised when a lifecycle mutation targets a stale binding version."""

    def __init__(self, *, expected_version: int, actual_version: int) -> None:
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            "Binding version conflict: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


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


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


class ProjectBindingStore:
    """Project-local current bindings and append-only lifecycle/audit ledgers."""

    @staticmethod
    def project_root(project_path: str) -> Path:
        raw = str(project_path or "").strip()
        if not raw:
            raise ValueError("project_path is required")
        return Path(raw).expanduser().resolve()

    @classmethod
    def gateway_root(cls, project_path: str) -> Path:
        return cls.project_root(project_path) / ".biolab" / "gateway"

    @classmethod
    def identity_file(cls, project_path: str) -> Path:
        return cls.gateway_root(project_path) / "project_identity.json"

    @classmethod
    def bindings_file(cls, project_path: str) -> Path:
        return cls.gateway_root(project_path) / "bindings.json"

    @classmethod
    def binding_history_file(cls, project_path: str) -> Path:
        return cls.gateway_root(project_path) / "binding_history.jsonl"

    @classmethod
    def messages_file(cls, project_path: str) -> Path:
        return cls.gateway_root(project_path) / "messages.jsonl"

    @classmethod
    def decisions_file(cls, project_path: str) -> Path:
        return cls.gateway_root(project_path) / "binding_decisions.jsonl"

    @classmethod
    @contextmanager
    def _write_guard(cls, project_path: str) -> Iterator[None]:
        gateway_root = cls.gateway_root(project_path)
        gateway_root.mkdir(parents=True, exist_ok=True)
        lock_path = gateway_root / ".write.lock"
        with _WRITE_LOCK:
            with lock_path.open("a+", encoding="utf-8") as lock_handle:
                try:
                    import fcntl

                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
                except (ImportError, OSError):
                    pass
                try:
                    yield
                finally:
                    try:
                        import fcntl

                        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                    except (ImportError, OSError):
                        pass

    @staticmethod
    def _binding_id(
        *,
        project_id: str,
        source: str,
        channel_id: str,
        conversation_id: str,
    ) -> str:
        identity = "|".join([project_id, source, channel_id, conversation_id])
        return f"bnd_{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:20]}"

    @staticmethod
    def _identity_matches(
        row: dict[str, Any],
        *,
        source: str,
        channel_id: str,
        conversation_id: str,
    ) -> bool:
        return (
            str(row.get("source") or "").strip(),
            str(row.get("channel_id") or "").strip(),
            str(row.get("conversation_id") or "").strip(),
        ) == (
            str(source or "").strip(),
            str(channel_id or "").strip(),
            str(conversation_id or "").strip(),
        )

    @staticmethod
    def _same_target(left: dict[str, Any], right: dict[str, Any]) -> bool:
        return all(left.get(field) == right.get(field) for field in _TARGET_FIELDS)

    @staticmethod
    def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    @classmethod
    def _history_entry(
        cls,
        *,
        event_type: str,
        binding: dict[str, Any],
        actor_id: str,
        reason: str,
        previous: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "schema": "syrbiogpt.gateway.binding-history.v1",
            "history_event_id": f"bhe_{uuid.uuid4().hex}",
            "event_type": event_type,
            "binding_id": binding.get("binding_id"),
            "binding_version": binding.get("binding_version"),
            "status": binding.get("status"),
            "actor_id": str(actor_id or "system").strip() or "system",
            "reason": str(reason or "").strip() or None,
            "recorded_at": utc_now_iso(),
            "binding": dict(binding),
            "previous": dict(previous) if isinstance(previous, dict) else None,
        }

    @staticmethod
    def _bindings_payload(
        payload: dict[str, Any],
        *,
        project_id: str,
        rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "schema": "syrbiogpt.gateway.bindings.v2",
            "project_id": project_id,
            "revision": int(payload.get("revision") or 0) + 1,
            "bindings": rows,
        }

    def ensure_project_id(self, project_path: str) -> str:
        root = self.project_root(project_path)
        identity_path = self.identity_file(str(root))
        payload = _read_json(identity_path) if identity_path.is_file() else {}
        existing = str(payload.get("project_id") or "").strip()
        if existing:
            return existing
        normalized = str(root).replace("\\", "/").rstrip("/").lower()
        fallback = f"prj_{hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]}"
        if not root.is_dir():
            return fallback
        with self._write_guard(str(root)):
            payload = _read_json(identity_path)
            existing = str(payload.get("project_id") or "").strip()
            if existing:
                return existing
            _write_json_atomic(
                identity_path,
                {
                    "schema": "syrbiogpt.gateway.project-identity.v1",
                    "project_id": fallback,
                    "project_path": str(root),
                },
            )
        return fallback

    def _can_persist(self, project_path: str) -> bool:
        return self.project_root(project_path).is_dir()

    def list_bindings(self, project_path: str) -> list[dict[str, Any]]:
        if not self._can_persist(project_path):
            return []
        payload = _read_json(self.bindings_file(project_path))
        rows = payload.get("bindings")
        return [dict(item) for item in rows or [] if isinstance(item, dict)]

    def get_binding(
        self,
        project_path: str,
        *,
        source: str,
        channel_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        matches = [
            row
            for row in self.list_bindings(project_path)
            if self._identity_matches(
                row,
                source=source,
                channel_id=channel_id,
                conversation_id=conversation_id,
            )
        ]
        if not matches:
            return None
        matches.sort(key=lambda row: int(row.get("binding_version") or 0), reverse=True)
        return matches[0]

    def find_binding(
        self,
        project_path: str,
        *,
        source: str,
        channel_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        current = self.get_binding(
            project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
        )
        if current and str(current.get("status") or "active").strip() == "active":
            return current
        return None

    def list_binding_history(
        self,
        project_path: str,
        *,
        binding_id: str | None = None,
        source: str | None = None,
        channel_id: str | None = None,
        conversation_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if not self._can_persist(project_path):
            return []
        path = self.binding_history_file(project_path)
        if not path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        item = json.loads(raw)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if not isinstance(item, dict):
                        continue
                    binding = item.get("binding")
                    binding = binding if isinstance(binding, dict) else {}
                    if binding_id and str(item.get("binding_id") or "") != binding_id:
                        continue
                    if source and str(binding.get("source") or "") != source:
                        continue
                    if channel_id and str(binding.get("channel_id") or "") != channel_id:
                        continue
                    if (
                        conversation_id
                        and str(binding.get("conversation_id") or "") != conversation_id
                    ):
                        continue
                    rows.append(item)
        except OSError:
            return []
        safe_limit = max(1, min(int(limit or 200), 1000))
        return rows[-safe_limit:]

    def _history_contains_binding(self, project_path: str, binding_id: str) -> bool:
        return bool(
            self.list_binding_history(
                project_path,
                binding_id=binding_id,
                limit=1,
            )
        )

    def _append_imported_history_if_missing(
        self,
        project_path: str,
        binding: dict[str, Any],
    ) -> None:
        binding_id = str(binding.get("binding_id") or "").strip()
        if not binding_id or self._history_contains_binding(project_path, binding_id):
            return
        self._append_jsonl(
            self.binding_history_file(project_path),
            self._history_entry(
                event_type="binding.imported",
                binding=binding,
                actor_id="system",
                reason="Imported pre-lifecycle binding state.",
            ),
        )

    def upsert_binding(
        self,
        envelope: MessageEnvelope,
        decision: BindingDecision,
    ) -> tuple[str, int]:
        binding_id = self._binding_id(
            project_id=envelope.project_id,
            source=envelope.source,
            channel_id=envelope.channel_id,
            conversation_id=envelope.conversation_id,
        )
        if not self._can_persist(envelope.project_path):
            return binding_id, 1
        with self._write_guard(envelope.project_path):
            path = self.bindings_file(envelope.project_path)
            payload = _read_json(path)
            rows = [
                dict(item)
                for item in payload.get("bindings") or []
                if isinstance(item, dict)
            ]
            existing = next(
                (item for item in rows if str(item.get("binding_id") or "") == binding_id),
                None,
            )
            candidate_target = {
                "roster_entry_id": decision.roster_entry_id,
                "specialist_profile_id": decision.specialist_profile_id,
                "specialist_instance_id": decision.specialist_instance_id,
                "worker_id": decision.worker_id,
            }
            same_active_target = bool(
                existing
                and str(existing.get("status") or "active") == "active"
                and self._same_target(existing, candidate_target)
            )
            if same_active_target:
                self._append_imported_history_if_missing(
                    envelope.project_path,
                    existing,
                )
                version = max(1, int(existing.get("binding_version") or 1))
                record = {
                    **existing,
                    "last_resolution_source": decision.binding_source,
                    "last_resolved_at": decision.created_at,
                    "resolution_count": int(existing.get("resolution_count") or 1) + 1,
                    "updated_at": decision.created_at,
                }
                history_entries: list[dict[str, Any]] = []
            else:
                version = int((existing or {}).get("binding_version") or 0) + 1
                record = {
                    "schema": "syrbiogpt.gateway.binding.v2",
                    "binding_id": binding_id,
                    "binding_version": version,
                    "status": "active",
                    "project_id": envelope.project_id,
                    "source": envelope.source,
                    "channel_id": envelope.channel_id,
                    "conversation_id": envelope.conversation_id,
                    "session_id": decision.session_id,
                    "roster_entry_id": decision.roster_entry_id,
                    "specialist_profile_id": decision.specialist_profile_id,
                    "specialist_instance_id": decision.specialist_instance_id,
                    "worker_id": decision.worker_id,
                    "worker_name": decision.worker_name,
                    "worker_type": decision.worker_type,
                    "binding_source": decision.binding_source,
                    "last_resolution_source": decision.binding_source,
                    "resolution_count": 1,
                    "last_resolved_at": decision.created_at,
                    "updated_at": decision.created_at,
                    "created_at": str(
                        (existing or {}).get("created_at") or decision.created_at
                    ),
                }
                history_entries = []
                if existing is not None:
                    superseded = {
                        **existing,
                        "status": "superseded",
                        "superseded_at": decision.created_at,
                        "superseded_by_version": version,
                    }
                    history_entries.append(
                        self._history_entry(
                            event_type="binding.superseded",
                            binding=superseded,
                            actor_id="system",
                            reason="Resolved target changed.",
                            previous=existing,
                        )
                    )
                history_entries.append(
                    self._history_entry(
                        event_type=(
                            "binding.rebound" if existing is not None else "binding.created"
                        ),
                        binding=record,
                        actor_id="system",
                        reason=(
                            "Resolved target changed."
                            if existing is not None
                            else "Initial deterministic binding."
                        ),
                        previous=existing,
                    )
                )

            if existing is None:
                rows.append(record)
            else:
                rows = [record if item is existing else item for item in rows]
            for history_entry in history_entries:
                self._append_jsonl(
                    self.binding_history_file(envelope.project_path),
                    history_entry,
                )
            _write_json_atomic(
                path,
                self._bindings_payload(
                    payload,
                    project_id=envelope.project_id,
                    rows=rows,
                ),
            )
        return binding_id, version

    def rebind_binding(
        self,
        project_path: str,
        *,
        source: str,
        channel_id: str,
        conversation_id: str,
        target: dict[str, Any],
        expected_version: int,
        actor_id: str,
        reason: str,
    ) -> dict[str, Any]:
        if not self._can_persist(project_path):
            raise BindingNotFoundError("Project binding store is unavailable")
        with self._write_guard(project_path):
            path = self.bindings_file(project_path)
            payload = _read_json(path)
            rows = [
                dict(item)
                for item in payload.get("bindings") or []
                if isinstance(item, dict)
            ]
            current = next(
                (
                    item
                    for item in rows
                    if self._identity_matches(
                        item,
                        source=source,
                        channel_id=channel_id,
                        conversation_id=conversation_id,
                    )
                ),
                None,
            )
            if current is None:
                raise BindingNotFoundError("Conversation binding not found")
            self._append_imported_history_if_missing(project_path, current)
            actual_version = max(1, int(current.get("binding_version") or 1))
            if int(expected_version or 0) != actual_version:
                raise BindingVersionConflictError(
                    expected_version=int(expected_version or 0),
                    actual_version=actual_version,
                )
            candidate = {**current, **dict(target or {}), "status": "active"}
            same_active_target = bool(
                str(current.get("status") or "active") == "active"
                and self._same_target(current, candidate)
            )
            if same_active_target:
                return {"changed": False, "previous": current, "binding": current}

            now = utc_now_iso()
            next_version = actual_version + 1
            superseded = {
                **current,
                "status": "superseded",
                "superseded_at": now,
                "superseded_by_version": next_version,
            }
            updated = {
                **candidate,
                "schema": "syrbiogpt.gateway.binding.v2",
                "binding_version": next_version,
                "binding_source": "manual_rebind",
                "last_resolution_source": "manual_rebind",
                "last_resolved_at": now,
                "resolution_count": int(current.get("resolution_count") or 0),
                "updated_at": now,
                "created_at": current.get("created_at") or now,
                "revoked_at": None,
                "revoked_by": None,
                "revoke_reason": None,
            }
            rows = [updated if item is current else item for item in rows]
            self._append_jsonl(
                self.binding_history_file(project_path),
                self._history_entry(
                    event_type="binding.superseded",
                    binding=superseded,
                    actor_id=actor_id,
                    reason=reason or "Manual rebind.",
                    previous=current,
                ),
            )
            self._append_jsonl(
                self.binding_history_file(project_path),
                self._history_entry(
                    event_type="binding.rebound",
                    binding=updated,
                    actor_id=actor_id,
                    reason=reason or "Manual rebind.",
                    previous=current,
                ),
            )
            _write_json_atomic(
                path,
                self._bindings_payload(
                    payload,
                    project_id=str(current.get("project_id") or ""),
                    rows=rows,
                ),
            )
            return {"changed": True, "previous": current, "binding": updated}

    def revoke_binding(
        self,
        project_path: str,
        *,
        source: str,
        channel_id: str,
        conversation_id: str,
        expected_version: int,
        actor_id: str,
        reason: str,
    ) -> dict[str, Any]:
        if not self._can_persist(project_path):
            raise BindingNotFoundError("Project binding store is unavailable")
        with self._write_guard(project_path):
            path = self.bindings_file(project_path)
            payload = _read_json(path)
            rows = [
                dict(item)
                for item in payload.get("bindings") or []
                if isinstance(item, dict)
            ]
            current = next(
                (
                    item
                    for item in rows
                    if self._identity_matches(
                        item,
                        source=source,
                        channel_id=channel_id,
                        conversation_id=conversation_id,
                    )
                ),
                None,
            )
            if current is None:
                raise BindingNotFoundError("Conversation binding not found")
            self._append_imported_history_if_missing(project_path, current)
            actual_version = max(1, int(current.get("binding_version") or 1))
            if int(expected_version or 0) != actual_version:
                raise BindingVersionConflictError(
                    expected_version=int(expected_version or 0),
                    actual_version=actual_version,
                )
            if str(current.get("status") or "active") == "revoked":
                return {"changed": False, "previous": current, "binding": current}

            now = utc_now_iso()
            revoked = {
                **current,
                "schema": "syrbiogpt.gateway.binding.v2",
                "binding_version": actual_version + 1,
                "status": "revoked",
                "revoked_at": now,
                "revoked_by": str(actor_id or "user").strip() or "user",
                "revoke_reason": str(reason or "").strip() or None,
                "updated_at": now,
            }
            rows = [revoked if item is current else item for item in rows]
            self._append_jsonl(
                self.binding_history_file(project_path),
                self._history_entry(
                    event_type="binding.revoked",
                    binding=revoked,
                    actor_id=actor_id,
                    reason=reason or "Binding revoked.",
                    previous=current,
                ),
            )
            _write_json_atomic(
                path,
                self._bindings_payload(
                    payload,
                    project_id=str(current.get("project_id") or ""),
                    rows=rows,
                ),
            )
            return {"changed": True, "previous": current, "binding": revoked}

    def record_envelope(self, envelope: MessageEnvelope) -> None:
        if not self._can_persist(envelope.project_path):
            return
        with self._write_guard(envelope.project_path):
            self._append_jsonl(
                self.messages_file(envelope.project_path),
                envelope.to_dict(),
            )

    def record_decision(self, decision: BindingDecision) -> None:
        if not self._can_persist(decision.project_path):
            return
        with self._write_guard(decision.project_path):
            self._append_jsonl(
                self.decisions_file(decision.project_path),
                decision.to_dict(),
            )
