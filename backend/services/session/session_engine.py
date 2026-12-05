from __future__ import annotations

import hashlib
import json
import re
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

from backend.services.session.domain import (
    SESSION_STATUSES,
    SESSION_TRANSITIONS,
    SESSION_TYPES,
    SessionAuthorizationError,
    SessionNotFoundError,
    SessionTransitionError,
    SessionVersionConflictError,
    utc_now_iso,
)
from backend.services.session.project_session_store import ProjectSessionStore

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")


class SessionEngine:
    """Own durable logical sessions; Runtime handles remain replaceable attachments."""

    def __init__(self, *, store: ProjectSessionStore | None = None) -> None:
        self.store = store or ProjectSessionStore()

    @staticmethod
    def project_session_id(project_path: str, project_id: str = "") -> str:
        normalized = str(Path(project_path).expanduser().resolve()).lower()
        stable_project_identity = str(project_id or "").strip() or normalized
        seed = f"{stable_project_identity}|project"
        return "ses_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]

    @staticmethod
    def _idempotency_key(value: str) -> str:
        clean = str(value or "").strip()
        if not _SAFE_ID.fullmatch(clean):
            raise ValueError("idempotency_key is required and must be a safe identifier")
        return clean

    @staticmethod
    def _require_session(state: dict[str, Any], session_id: str) -> dict[str, Any]:
        session = state.get("sessions", {}).get(str(session_id))
        if not isinstance(session, dict):
            raise SessionNotFoundError(session_id)
        return deepcopy(session)

    @staticmethod
    def _check_version(session: dict[str, Any], expected_version: int | None) -> None:
        if expected_version is None:
            return
        actual = int(session.get("session_version") or 0)
        if int(expected_version) != actual:
            raise SessionVersionConflictError(
                session_id=str(session.get("session_id") or ""),
                expected_version=int(expected_version),
                actual_version=actual,
            )

    @staticmethod
    def _transition(session: dict[str, Any], target_status: str) -> dict[str, Any]:
        current = str(session.get("status") or "")
        target = str(target_status or "").strip().lower()
        if target not in SESSION_STATUSES:
            raise ValueError(f"Unsupported session status: {target}")
        if target == current:
            return session
        if target not in SESSION_TRANSITIONS.get(current, set()):
            raise SessionTransitionError(
                session_id=str(session.get("session_id") or ""),
                current_status=current,
                target_status=target,
            )
        session["status"] = target
        return session

    @staticmethod
    def _bump(session: dict[str, Any]) -> dict[str, Any]:
        session["session_version"] = int(session.get("session_version") or 0) + 1
        session["updated_at"] = utc_now_iso()
        return session

    def ensure_project_session(
        self,
        project_path: str,
        *,
        project_id: str = "",
        actor_id: str = "system",
    ) -> dict[str, Any]:
        session_id = self.project_session_id(project_path, project_id)
        key = self._idempotency_key(f"open:{session_id}")
        resolved_path = str(self.store.project_root(project_path))

        def build(state: dict[str, Any]) -> dict[str, Any]:
            existing = state.get("sessions", {}).get(session_id)
            if isinstance(existing, dict):
                return {"noop": True, "result": {"session": deepcopy(existing)}}
            now = utc_now_iso()
            session = {
                "schema": "syrbiogpt.session.record.v1",
                "session_id": session_id,
                "project_id": str(project_id or "").strip() or None,
                "project_path": resolved_path,
                "session_type": "project",
                "parent_session_id": None,
                "title": "Project session",
                "status": "active",
                "session_version": 1,
                "active_checkpoint_id": None,
                "runtime_handle": None,
                "runtime_generation": 0,
                "pending_recovery": None,
                "last_error": None,
                "context": {},
                "created_by": str(actor_id or "system").strip() or "system",
                "created_at": now,
                "updated_at": now,
            }
            return {
                "event_type": "session.opened",
                "session": session,
                "result": {"session": deepcopy(session)},
            }

        self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        # Idempotency preserves the logical Session identity, but its original
        # transaction result may be older than later lifecycle events. Always
        # return the current projection so Runtime Engine never attaches with a
        # stale session_version.
        return self.get(project_path, session_id)

    def create_session(
        self,
        project_path: str,
        *,
        project_id: str = "",
        session_type: str,
        title: str = "",
        parent_session_id: str | None = None,
        context: dict[str, Any] | None = None,
        actor_id: str = "user",
        idempotency_key: str,
    ) -> dict[str, Any]:
        clean_type = str(session_type or "").strip().lower()
        if clean_type not in SESSION_TYPES:
            raise ValueError(f"Unsupported session_type: {clean_type}")
        key = self._idempotency_key(idempotency_key)
        identity = hashlib.sha256(f"{project_id}|{key}".encode("utf-8")).hexdigest()[:20]
        session_id = f"ses_{identity}"
        resolved_path = str(self.store.project_root(project_path))

        def build(state: dict[str, Any]) -> dict[str, Any]:
            if parent_session_id:
                self._require_session(state, parent_session_id)
            now = utc_now_iso()
            session = {
                "schema": "syrbiogpt.session.record.v1",
                "session_id": session_id,
                "project_id": str(project_id or "").strip() or None,
                "project_path": resolved_path,
                "session_type": clean_type,
                "parent_session_id": str(parent_session_id or "").strip() or None,
                "title": str(title or "").strip() or f"{clean_type.title()} session",
                "status": "active",
                "session_version": 1,
                "active_checkpoint_id": None,
                "runtime_handle": None,
                "runtime_generation": 0,
                "pending_recovery": None,
                "last_error": None,
                "context": deepcopy(context or {}),
                "created_by": str(actor_id or "user").strip() or "user",
                "created_at": now,
                "updated_at": now,
            }
            return {
                "event_type": "session.opened",
                "session": session,
                "result": {"session": deepcopy(session)},
            }

        self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        return self.get(project_path, session_id)

    def get(self, project_path: str, session_id: str) -> dict[str, Any]:
        session = self.store.session(project_path, session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        return session

    def list(self, project_path: str) -> list[dict[str, Any]]:
        return self.store.sessions(project_path)

    def transition(
        self,
        project_path: str,
        session_id: str,
        *,
        target_status: str,
        expected_version: int,
        actor_id: str,
        idempotency_key: str,
        reason: str = "",
    ) -> dict[str, Any]:
        key = self._idempotency_key(idempotency_key)

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            self._check_version(session, expected_version)
            previous = str(session.get("status") or "")
            self._transition(session, target_status)
            self._bump(session)
            if target_status == "closed":
                session["runtime_handle"] = None
                session["pending_recovery"] = None
            return {
                "event_type": f"session.{target_status}",
                "session": session,
                "metadata": {"previous_status": previous, "reason": reason or None},
                "result": {"session": deepcopy(session)},
            }

        result, _ = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        return deepcopy(result["session"])

    def create_checkpoint(
        self,
        project_path: str,
        session_id: str,
        *,
        expected_version: int,
        kind: str,
        reason: str,
        snapshot: dict[str, Any],
        actor_id: str,
        idempotency_key: str,
        checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        key = self._idempotency_key(idempotency_key)
        clean_checkpoint_id = str(checkpoint_id or f"scp_{uuid.uuid4().hex}").strip()
        if not _SAFE_ID.fullmatch(clean_checkpoint_id):
            raise ValueError("checkpoint_id is invalid")

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            self._check_version(session, expected_version)
            existing = state.get("checkpoints", {}).get(clean_checkpoint_id)
            if existing:
                raise SessionAuthorizationError(
                    f"Checkpoint already exists: {clean_checkpoint_id}"
                )
            self._bump(session)
            checkpoint = {
                "schema": "syrbiogpt.session.checkpoint.v1",
                "checkpoint_id": clean_checkpoint_id,
                "session_id": session_id,
                "session_version": session["session_version"],
                "kind": str(kind or "manual").strip() or "manual",
                "reason": str(reason or "").strip() or None,
                "snapshot": deepcopy(snapshot or {}),
                "created_by": str(actor_id or "user").strip() or "user",
                "created_at": utc_now_iso(),
            }
            session["active_checkpoint_id"] = clean_checkpoint_id
            return {
                "event_type": "session.checkpoint.created",
                "session": session,
                "checkpoint": checkpoint,
                "result": {"session": deepcopy(session), "checkpoint": deepcopy(checkpoint)},
            }

        result, _ = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        return result

    def checkpoints(self, project_path: str, session_id: str) -> list[dict[str, Any]]:
        self.get(project_path, session_id)
        return self.store.checkpoints(project_path, session_id)

    def attach_runtime(
        self,
        project_path: str,
        session_id: str,
        *,
        expected_version: int,
        runtime_handle: dict[str, Any],
        actor_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        key = self._idempotency_key(idempotency_key)
        supplied = deepcopy(runtime_handle or {})
        runtime_kind = str(supplied.get("runtime_kind") or "").strip()
        runtime_identity = str(
            supplied.get("runtime_id")
            or supplied.get("execution_session_id")
            or supplied.get("dispatch_id")
            or ""
        ).strip()
        if not runtime_kind or not runtime_identity:
            raise ValueError(
                "runtime_handle requires runtime_kind and a durable runtime identity"
            )

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            self._check_version(session, expected_version)
            if str(session.get("status") or "") in {"completed", "closed"}:
                raise SessionTransitionError(
                    session_id=session_id,
                    current_status=str(session.get("status") or ""),
                    target_status="active",
                )
            if str(session.get("status") or "") != "active":
                self._transition(session, "active")
            self._bump(session)
            generation = int(session.get("runtime_generation") or 0) + 1
            session["runtime_generation"] = generation
            session["runtime_handle"] = {
                "schema": "syrbiogpt.session.runtime-handle.v1",
                **supplied,
                "runtime_kind": runtime_kind,
                "generation": generation,
                "state": str(supplied.get("state") or "attached"),
                "attached_at": utc_now_iso(),
            }
            return {
                "event_type": "session.runtime.attached",
                "session": session,
                "result": {"session": deepcopy(session)},
            }

        result, _ = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        return deepcopy(result["session"])

    def detach_runtime(
        self,
        project_path: str,
        session_id: str,
        *,
        expected_version: int,
        expected_runtime_generation: int,
        actor_id: str,
        idempotency_key: str,
        reason: str = "",
    ) -> dict[str, Any]:
        key = self._idempotency_key(idempotency_key)

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            self._check_version(session, expected_version)
            actual_generation = int(session.get("runtime_generation") or 0)
            if int(expected_runtime_generation) != actual_generation:
                raise SessionAuthorizationError(
                    "Runtime generation conflict: "
                    f"expected {expected_runtime_generation}, current {actual_generation}"
                )
            previous_handle = deepcopy(session.get("runtime_handle"))
            session["runtime_handle"] = None
            if str(session.get("status") or "") == "active":
                self._transition(session, "suspended")
            self._bump(session)
            return {
                "event_type": "session.runtime.detached",
                "session": session,
                "metadata": {
                    "reason": str(reason or "").strip() or None,
                    "runtime_handle": previous_handle,
                },
                "result": {"session": deepcopy(session)},
            }

        result, _ = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        return deepcopy(result["session"])

    def prepare_recovery(
        self,
        project_path: str,
        *,
        project_id: str,
        recovery_id: str,
        authorization_id: str,
        pack_id: str,
        checkpoint_pointer: dict[str, Any],
        continuation_context: dict[str, Any],
        can_confirm: bool,
        actor_id: str = "system",
    ) -> dict[str, Any]:
        session = self.ensure_project_session(
            project_path,
            project_id=project_id,
            actor_id=actor_id,
        )
        session_id = str(session["session_id"])
        key = self._idempotency_key(f"prepare:{recovery_id}")
        checkpoint_seed = json.dumps(
            {
                "session_id": session_id,
                "recovery_id": recovery_id,
                "checkpoint": checkpoint_pointer,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        checkpoint_id = "scp_" + hashlib.sha256(
            checkpoint_seed.encode("utf-8")
        ).hexdigest()[:20]

        def build(state: dict[str, Any]) -> dict[str, Any]:
            current = self._require_session(state, session_id)
            if str(current.get("status") or "") in {"completed", "closed"}:
                raise SessionTransitionError(
                    session_id=session_id,
                    current_status=str(current.get("status") or ""),
                    target_status="awaiting_confirmation",
                )
            target = "awaiting_confirmation" if can_confirm else "suspended"
            if str(current.get("status") or "") != target:
                self._transition(current, target)
            self._bump(current)
            now = utc_now_iso()
            checkpoint = {
                "schema": "syrbiogpt.session.checkpoint.v1",
                "checkpoint_id": checkpoint_id,
                "session_id": session_id,
                "session_version": current["session_version"],
                "kind": "project_recovery",
                "reason": "Observer recovery context prepared",
                "snapshot": {
                    "recovery_id": recovery_id,
                    "authorization_id": authorization_id,
                    "pack_id": pack_id,
                    "pointer": deepcopy(checkpoint_pointer),
                    "continuation_context": deepcopy(continuation_context),
                },
                "created_by": str(actor_id or "system").strip() or "system",
                "created_at": now,
            }
            current["active_checkpoint_id"] = checkpoint_id
            current["pending_recovery"] = {
                "recovery_id": recovery_id,
                "authorization_id": authorization_id,
                "pack_id": pack_id,
                "checkpoint_id": checkpoint_id,
                "prepared_session_version": current["session_version"],
                "prepared_at": now,
                "can_confirm": bool(can_confirm),
            }
            current["context"] = {
                "observer_revision": checkpoint_pointer.get("observer_revision"),
                "task_id": checkpoint_pointer.get("task_id"),
                "execution_session_id": checkpoint_pointer.get("execution_session_id"),
            }
            return {
                "event_type": "session.recovery.prepared",
                "session": current,
                "checkpoint": checkpoint,
                "result": {
                    "session": deepcopy(current),
                    "checkpoint": deepcopy(checkpoint),
                },
            }

        result, reused = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        if reused:
            current = self.get(project_path, session_id)
            result["session"] = current
            active_checkpoint_id = str(current.get("active_checkpoint_id") or "")
            if active_checkpoint_id:
                active = next(
                    (
                        row
                        for row in self.checkpoints(project_path, session_id)
                        if str(row.get("checkpoint_id") or "") == active_checkpoint_id
                    ),
                    None,
                )
                if active is not None:
                    result["checkpoint"] = active
        result["reused"] = reused
        return result

    def confirm_recovery(
        self,
        project_path: str,
        session_id: str,
        *,
        recovery_id: str,
        authorization_id: str,
        expected_version: int,
        actor_id: str,
        idempotency_key: str,
        reason: str = "",
    ) -> dict[str, Any]:
        key = self._idempotency_key(f"confirm:{idempotency_key}")

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            self._check_version(session, expected_version)
            pending = dict(session.get("pending_recovery") or {})
            if (
                str(pending.get("recovery_id") or "") != str(recovery_id)
                or str(pending.get("authorization_id") or "") != str(authorization_id)
            ):
                raise SessionAuthorizationError(
                    "Recovery authorization does not match the Session checkpoint"
                )
            if not bool(pending.get("can_confirm")):
                raise SessionAuthorizationError("Recovery checkpoint is not confirmable")
            self._transition(session, "recovering")
            self._bump(session)
            pending["confirmed_by"] = str(actor_id or "user").strip() or "user"
            pending["confirmed_at"] = utc_now_iso()
            pending["confirmation_reason"] = str(reason or "").strip() or None
            pending["confirmed_session_version"] = session["session_version"]
            session["pending_recovery"] = pending
            session["last_error"] = None
            return {
                "event_type": "session.recovery.confirmed",
                "session": session,
                "result": {"session": deepcopy(session)},
            }

        result, reused = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        result["reused"] = reused
        return result

    def record_recovery_dispatch(
        self,
        project_path: str,
        session_id: str,
        *,
        recovery_id: str,
        dispatch: dict[str, Any],
        actor_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        key = self._idempotency_key(f"dispatch:{idempotency_key}")

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            pending = dict(session.get("pending_recovery") or {})
            if str(pending.get("recovery_id") or "") != str(recovery_id):
                raise SessionAuthorizationError("Recovery dispatch does not match the Session")
            if str(session.get("status") or "") != "active":
                self._transition(session, "active")
            self._bump(session)
            generation = int(session.get("runtime_generation") or 0) + 1
            session["runtime_generation"] = generation
            session["runtime_handle"] = {
                "schema": "syrbiogpt.session.runtime-handle.v1",
                "runtime_kind": "specialist_execution",
                "generation": generation,
                "dispatch_id": dispatch.get("dispatch_id"),
                "gateway_session_id": dispatch.get("gateway_session_id"),
                "execution_session_id": (
                    (dispatch.get("checkpoint_snapshot") or {}).get("execution_session_id")
                ),
                "binding_decision_id": dispatch.get("binding_decision_id"),
                "state": "dispatched",
                "attached_at": utc_now_iso(),
            }
            pending["dispatch_id"] = dispatch.get("dispatch_id")
            pending["dispatched_at"] = utc_now_iso()
            pending["dispatched_session_version"] = session["session_version"]
            session["pending_recovery"] = pending
            return {
                "event_type": "session.runtime.attached",
                "session": session,
                "metadata": {"recovery_id": recovery_id},
                "result": {"session": deepcopy(session)},
            }

        result, reused = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        result["reused"] = reused
        return result

    def record_recovery_failure(
        self,
        project_path: str,
        session_id: str,
        *,
        recovery_id: str,
        error: str,
        actor_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        key = self._idempotency_key(f"failure:{idempotency_key}")

        def build(state: dict[str, Any]) -> dict[str, Any]:
            session = self._require_session(state, session_id)
            if str(session.get("status") or "") == "recovering":
                self._transition(session, "suspended")
            self._bump(session)
            session["last_error"] = {
                "recovery_id": recovery_id,
                "message": str(error),
                "recorded_at": utc_now_iso(),
            }
            return {
                "event_type": "session.recovery.failed",
                "session": session,
                "result": {"session": deepcopy(session)},
            }

        result, reused = self.store.transact(
            project_path,
            idempotency_key=key,
            actor_id=actor_id,
            session_id=session_id,
            builder=build,
        )
        result["reused"] = reused
        return result


session_engine = SessionEngine()
