from __future__ import annotations

import hashlib
import json
import os
import re
from copy import deepcopy
from typing import Any, Callable

from backend.services.gateway.gateway_engine import GatewayEngine, worker_gateway
from backend.services.observer.observer_engine import ObserverEngine, observer_engine
from backend.services.session.domain import (
    SessionAuthorizationError,
    SessionTransitionError,
    SessionVersionConflictError,
)
from backend.services.session.session_engine import SessionEngine, session_engine

_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SAFE_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")


class ProjectRecoveryConflictError(RuntimeError):
    def __init__(self, conflicts: list[dict[str, Any]], current_recovery: dict[str, Any]):
        super().__init__("Project recovery context is stale; review the refreshed context.")
        self.conflicts = deepcopy(conflicts)
        self.current_recovery = deepcopy(current_recovery)


class ProjectRecoveryAuthorizationError(ValueError):
    pass


class ProjectRecoveryDispatchError(RuntimeError):
    def __init__(self, message: str, current_recovery: dict[str, Any] | None = None):
        super().__init__(message)
        self.current_recovery = deepcopy(current_recovery)


class ProjectSessionRecoveryService:
    """Prepare a Session-facing continuation context from Observer facts."""

    def __init__(
        self,
        *,
        observer: ObserverEngine | None = None,
        gateway: GatewayEngine | None = None,
        session: SessionEngine | None = None,
        execution_session_loader: Callable[[str, str], dict[str, Any] | None]
        | None = None,
        dispatch_command: Callable[[dict[str, Any], str], Any] | None = None,
    ) -> None:
        self.observer = observer or observer_engine
        self.gateway = gateway or worker_gateway
        self.session_engine = session or session_engine
        self.execution_session_loader = execution_session_loader
        self.dispatch_command = dispatch_command

    def build(
        self,
        project_path: str,
        *,
        project_id: str = "",
        preferred_execution_session_id: str | None = None,
    ) -> dict[str, Any]:
        resume_pack = self.observer.resume_pack(project_path, project_id=project_id)
        recovery = dict(resume_pack.get("recovery") or {})
        project_digest = deepcopy(resume_pack.get("project_digest") or {})
        recommended_action = dict(recovery.get("recommended_action") or {})
        selected_task = self._select_task(resume_pack, recommended_action)
        execution_session_id = self._select_execution_session_id(
            resume_pack,
            selected_task=selected_task,
            recommended_action=recommended_action,
            preferred_execution_session_id=preferred_execution_session_id,
        )
        execution_session = self._load_execution_session(
            project_path, execution_session_id
        )
        if execution_session is None and execution_session_id:
            execution_session = next(
                (
                    deepcopy(row)
                    for row in resume_pack.get("execution_sessions") or []
                    if str(row.get("session_id") or "") == execution_session_id
                ),
                None,
            )
        execution_session = self._compact_execution_session(execution_session)
        checkpoint = self._checkpoint_pointer(
            resume_pack=resume_pack,
            selected_task=selected_task,
            execution_session=execution_session,
        )
        binding_snapshot = self._select_binding_snapshot(
            resume_pack,
            selected_task=selected_task,
            execution_session=execution_session,
        )

        recovery_seed = json.dumps(
            {
                "pack_id": resume_pack.get("pack_id"),
                "task_id": (selected_task or {}).get("task_id"),
                "execution_session_id": execution_session_id,
                "checkpoint_id": checkpoint.get("execution_checkpoint_id"),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        recovery_id = "rec_" + hashlib.sha256(
            recovery_seed.encode("utf-8")
        ).hexdigest()[:20]
        authorization = self._build_authorization(
            recovery_id=recovery_id,
            resume_pack=resume_pack,
            selected_task=selected_task,
            execution_session=execution_session,
            checkpoint=checkpoint,
            binding_snapshot=binding_snapshot,
        )
        continuation_context = {
            "project": deepcopy(resume_pack.get("project") or {}),
            "selected_task": deepcopy(selected_task),
            "recent_decisions": deepcopy(resume_pack.get("decisions") or []),
            "recent_artifacts": deepcopy(resume_pack.get("artifacts") or []),
            "specialists": deepcopy(resume_pack.get("specialists") or []),
            "runtimes": deepcopy(resume_pack.get("runtimes") or []),
            "bindings": deepcopy(resume_pack.get("bindings") or []),
            "execution_session": deepcopy(execution_session),
            "checkpoint": deepcopy(checkpoint),
            "binding_snapshot": deepcopy(binding_snapshot),
            "recommended_action": deepcopy(recommended_action),
            "project_digest": deepcopy(project_digest),
        }
        prepared_session = self.session_engine.prepare_recovery(
            project_path,
            project_id=str(resume_pack.get("project_id") or project_id or ""),
            recovery_id=recovery_id,
            authorization_id=str(authorization.get("authorization_id") or ""),
            pack_id=str(resume_pack.get("pack_id") or ""),
            checkpoint_pointer=checkpoint,
            continuation_context=continuation_context,
            can_confirm=bool(authorization.get("can_confirm")),
        )
        logical_session = deepcopy(prepared_session.get("session") or {})
        session_checkpoint = deepcopy(prepared_session.get("checkpoint") or {})
        expected = authorization.setdefault("expected", {})
        expected["session_id"] = logical_session.get("session_id")
        expected["session_version"] = (
            (logical_session.get("pending_recovery") or {}).get(
                "prepared_session_version"
            )
            or logical_session.get("session_version")
        )
        expected["session_checkpoint_id"] = session_checkpoint.get("checkpoint_id")
        action_label = str(recommended_action.get("label") or "Inspect project state")
        return {
            "schema": "syrbiogpt.session.project-recovery.v1",
            "recovery_id": recovery_id,
            "project_id": resume_pack.get("project_id"),
            "project_path": resume_pack.get("project_path"),
            "observer_revision": resume_pack.get("observer_revision"),
            "prepared_from_pack_id": resume_pack.get("pack_id"),
            "status": recovery.get("state") or "idle",
            "summary": (
                f"Resume project from Observer revision "
                f"{int(resume_pack.get('observer_revision') or 0)}. "
                f"Next action: {action_label}."
            ),
            "requires_full_chat_history": False,
            "project_digest": project_digest,
            "recommended_action": recommended_action,
            "selected_task": selected_task,
            "execution_session": execution_session,
            "checkpoint": checkpoint,
            "session": logical_session,
            "session_checkpoint": session_checkpoint,
            "authorization": authorization,
            "continuation_context": continuation_context,
            "resume_pack": resume_pack,
        }

    @staticmethod
    def _select_binding_snapshot(
        resume_pack: dict[str, Any],
        *,
        selected_task: dict[str, Any] | None,
        execution_session: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        task = selected_task or {}
        session = execution_session or {}
        candidates = [
            dict(row)
            for row in resume_pack.get("bindings") or []
            if isinstance(row, dict)
            and str(row.get("binding_status") or "active").lower() != "revoked"
        ]
        task_gateway_session_id = str(task.get("gateway_session_id") or "").strip()
        task_binding_id = str(task.get("binding_id") or "").strip()
        specialist_instance_id = str(
            task.get("specialist_instance_id")
            or session.get("specialist_instance_id")
            or ""
        ).strip()
        worker_id = str(task.get("worker_id") or session.get("worker_id") or "").strip()

        def score(row: dict[str, Any]) -> tuple[int, int]:
            value = 0
            if task_gateway_session_id and str(row.get("session_id") or "") == task_gateway_session_id:
                value += 100
            if task_binding_id and str(row.get("binding_id") or "") == task_binding_id:
                value += 80
            if specialist_instance_id and str(row.get("specialist_instance_id") or "") == specialist_instance_id:
                value += 60
            if worker_id and str(row.get("worker_id") or "") == worker_id:
                value += 20
            return value, int(row.get("last_event_sequence") or 0)

        candidates.sort(key=score, reverse=True)
        if candidates and (score(candidates[0])[0] > 0 or len(candidates) == 1):
            return deepcopy(candidates[0])

        fallback = {
            "binding_id": task.get("binding_id"),
            "binding_version": task.get("binding_version"),
            "session_id": task.get("gateway_session_id"),
            "roster_entry_id": (
                task.get("selected_roster_entry_id") or task.get("roster_entry_id")
            ),
            "specialist_profile_id": task.get("specialist_profile_id"),
            "specialist_instance_id": specialist_instance_id or None,
            "worker_id": task.get("worker_id") or session.get("worker_id"),
            "worker_name": task.get("worker_name"),
            "worker_type": task.get("worker_type"),
            "binding_source": "observer_task_snapshot",
        }
        compact = {key: value for key, value in fallback.items() if value not in (None, "")}
        return compact or None

    @staticmethod
    def _build_authorization(
        *,
        recovery_id: str,
        resume_pack: dict[str, Any],
        selected_task: dict[str, Any] | None,
        execution_session: dict[str, Any] | None,
        checkpoint: dict[str, Any],
        binding_snapshot: dict[str, Any] | None,
    ) -> dict[str, Any]:
        task = dict(selected_task or {})
        binding = dict(binding_snapshot or {})
        session = dict(execution_session or {})
        status = str(task.get("status") or "").strip().lower()
        action_by_status = {
            "ready": "dispatch_task",
            "running": "resume_task",
            "failed": "retry_task",
            "blocked": "resume_blocked_task",
            "queued": "monitor_existing_dispatch",
            "awaiting_confirmation": "confirm_task_first",
            "proposed": "review_task_first",
            "succeeded": "review_results",
            "cancelled": "review_cancelled_task",
        }
        intended_action = action_by_status.get(status, "define_next_task")
        dispatchable = status in {"ready", "running", "failed", "blocked"}

        task_id = str(task.get("task_id") or "").strip()
        instruction = str(task.get("instruction") or "").strip()
        specialist_instance_id = str(
            binding.get("specialist_instance_id")
            or task.get("specialist_instance_id")
            or session.get("specialist_instance_id")
            or ""
        ).strip()
        worker_type = str(
            binding.get("worker_type") or task.get("worker_type") or ""
        ).strip()
        execution_session_id = str(
            checkpoint.get("execution_session_id")
            or session.get("session_id")
            or ""
        ).strip()

        blocking_reasons: list[dict[str, str]] = []
        if not dispatchable:
            blocking_reasons.append(
                {
                    "code": "action_requires_review",
                    "message": f"Task status '{status or 'unknown'}' is not directly dispatchable.",
                }
            )
        if not task_id:
            blocking_reasons.append(
                {"code": "missing_task", "message": "No recoverable task was selected."}
            )
        if dispatchable and not instruction:
            blocking_reasons.append(
                {
                    "code": "missing_instruction",
                    "message": "The selected task has no durable execution instruction.",
                }
            )
        if dispatchable and not specialist_instance_id:
            blocking_reasons.append(
                {
                    "code": "missing_specialist_binding",
                    "message": "The selected task has no durable Specialist binding.",
                }
            )
        if dispatchable and not worker_type:
            blocking_reasons.append(
                {
                    "code": "missing_specialist_type",
                    "message": "The selected binding has no Specialist type.",
                }
            )
        if status == "running" and not execution_session_id:
            blocking_reasons.append(
                {
                    "code": "missing_execution_session",
                    "message": "A running task must point to a specific execution session.",
                }
            )

        authorization_seed = json.dumps(
            {
                "recovery_id": recovery_id,
                "pack_id": resume_pack.get("pack_id"),
                "task_id": task_id,
                "task_version": task.get("task_version"),
                "intended_action": intended_action,
                "binding_id": binding.get("binding_id"),
                "binding_version": binding.get("binding_version"),
                "specialist_instance_id": specialist_instance_id,
                "execution_session_id": execution_session_id,
                "checkpoint_id": checkpoint.get("execution_checkpoint_id"),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        authorization_id = "raz_" + hashlib.sha256(
            authorization_seed.encode("utf-8")
        ).hexdigest()[:20]
        command_snapshot = {
            "task_id": task_id,
            "task_title": task.get("title"),
            "instruction": instruction,
            "worker_type": worker_type,
            "worker_name": binding.get("worker_name") or task.get("worker_name"),
            "worker_id": binding.get("worker_id") or task.get("worker_id"),
            "persona_prompt": task.get("persona_prompt"),
            "selected_roster_entry_id": (
                binding.get("roster_entry_id")
                or task.get("selected_roster_entry_id")
                or task.get("roster_entry_id")
            ),
            "specialist_profile_id": (
                binding.get("specialist_profile_id")
                or task.get("specialist_profile_id")
            ),
            "specialist_instance_id": specialist_instance_id,
            "inputs": deepcopy(task.get("inputs") or []),
            "expected_outputs": deepcopy(task.get("expected_outputs") or []),
            "output_dir": task.get("output_dir"),
            "dependencies": deepcopy(task.get("dependencies") or []),
            "execution_mode": task.get("execution_mode") or "auto",
            "execution_session_mode": task.get("execution_session_mode"),
            "execution_session_id": execution_session_id or None,
            "run_id": task.get("run_id"),
            "current_folder": resume_pack.get("project_path"),
        }
        command_snapshot = {
            key: value for key, value in command_snapshot.items() if value not in (None, "")
        }
        return {
            "schema": "syrbiogpt.session.recovery-authorization.v1",
            "authorization_id": authorization_id,
            "status": "ready_for_confirmation" if not blocking_reasons else "blocked",
            "can_confirm": not blocking_reasons,
            "intended_action": intended_action,
            "blocking_reasons": blocking_reasons,
            "expected": {
                "recovery_id": recovery_id,
                "pack_id": resume_pack.get("pack_id"),
                "observer_revision": int(resume_pack.get("observer_revision") or 0),
                "task_id": task_id or None,
                "task_version": task.get("task_version"),
                "binding_id": binding.get("binding_id"),
                "binding_version": binding.get("binding_version"),
                "specialist_instance_id": specialist_instance_id or None,
                "execution_session_id": execution_session_id or None,
                "execution_checkpoint_id": checkpoint.get("execution_checkpoint_id"),
            },
            "binding_snapshot": deepcopy(binding_snapshot),
            "checkpoint_snapshot": deepcopy(checkpoint),
            "command_snapshot": command_snapshot,
            "idempotency_key_suggestion": f"resume:{authorization_id}",
        }

    @staticmethod
    def _select_task(
        resume_pack: dict[str, Any],
        recommended_action: dict[str, Any],
    ) -> dict[str, Any] | None:
        tasks = [
            row for row in resume_pack.get("tasks") or [] if isinstance(row, dict)
        ]
        recommended_task_id = str(recommended_action.get("task_id") or "").strip()
        if recommended_task_id:
            for task in tasks:
                if str(task.get("task_id") or "") == recommended_task_id:
                    return deepcopy(task)
        return deepcopy(tasks[0]) if tasks else None

    @staticmethod
    def _select_execution_session_id(
        resume_pack: dict[str, Any],
        *,
        selected_task: dict[str, Any] | None,
        recommended_action: dict[str, Any],
        preferred_execution_session_id: str | None,
    ) -> str | None:
        preferred = str(preferred_execution_session_id or "").strip()
        if preferred:
            if not _SAFE_SESSION_ID.fullmatch(preferred):
                raise ValueError("preferred_execution_session_id is invalid")
            return preferred
        candidates = (
            (selected_task or {}).get("execution_session_id"),
            recommended_action.get("execution_session_id"),
            next(
                (
                    row.get("session_id")
                    for row in resume_pack.get("execution_sessions") or []
                    if isinstance(row, dict)
                ),
                None,
            ),
        )
        for value in candidates:
            clean = str(value or "").strip()
            if clean and _SAFE_SESSION_ID.fullmatch(clean):
                return clean
        return None

    def _load_execution_session(
        self,
        project_path: str,
        session_id: str | None,
    ) -> dict[str, Any] | None:
        if not session_id:
            return None
        loader = self.execution_session_loader
        if loader is None:
            from backend.services.biolab.worker.worker_execution_session_service import (
                build_execution_session_details,
            )

            loader = build_execution_session_details
        loaded = loader(project_path, session_id)
        return deepcopy(loaded) if isinstance(loaded, dict) else None

    @staticmethod
    def _compact_execution_session(
        execution_session: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not isinstance(execution_session, dict):
            return None
        fields = (
            "session_id",
            "task_id",
            "status",
            "worker_id",
            "worker_name",
            "worker_type",
            "specialist_instance_id",
            "language",
            "created_at",
            "updated_at",
            "steps_total",
            "steps_started",
            "steps_succeeded",
            "steps_failed",
            "checkpoints_total",
            "current_step",
            "last_step",
            "last_checkpoint",
            "resume_recommended_step",
            "health",
        )
        return {
            field: deepcopy(execution_session[field])
            for field in fields
            if field in execution_session and execution_session[field] is not None
        }

    @staticmethod
    def _checkpoint_pointer(
        *,
        resume_pack: dict[str, Any],
        selected_task: dict[str, Any] | None,
        execution_session: dict[str, Any] | None,
    ) -> dict[str, Any]:
        last_checkpoint = (
            execution_session.get("last_checkpoint")
            if isinstance(execution_session, dict)
            and isinstance(execution_session.get("last_checkpoint"), dict)
            else {}
        )
        return {
            "observer_revision": int(resume_pack.get("observer_revision") or 0),
            "observer_event_id": (
                (resume_pack.get("source") or {}).get("last_event") or {}
            ).get("event_id"),
            "resume_pack_id": resume_pack.get("pack_id"),
            "task_id": (selected_task or {}).get("task_id"),
            "task_version": (selected_task or {}).get("task_version"),
            "execution_session_id": (
                (execution_session or {}).get("session_id")
                or (selected_task or {}).get("execution_session_id")
            ),
            "execution_checkpoint_id": last_checkpoint.get("checkpoint_id"),
            "execution_checkpoint_path": (
                last_checkpoint.get("relative_path")
                or last_checkpoint.get("path")
                or last_checkpoint.get("output_path")
            ),
        }

    def confirm_and_dispatch(
        self,
        project_path: str,
        confirmation: dict[str, Any],
        *,
        project_id: str = "",
    ) -> dict[str, Any]:
        request_data = dict(confirmation or {})
        actor_id = str(request_data.get("actor_id") or "user").strip() or "user"
        reason = str(request_data.get("reason") or "").strip()
        idempotency_key = str(request_data.get("idempotency_key") or "").strip()
        if not _SAFE_IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            raise ProjectRecoveryAuthorizationError(
                "idempotency_key is required and must be a safe identifier"
            )

        required_strings = {
            "recovery_id": request_data.get("recovery_id"),
            "authorization_id": request_data.get("authorization_id"),
            "prepared_from_pack_id": request_data.get("prepared_from_pack_id")
            or request_data.get("pack_id"),
            "task_id": request_data.get("task_id"),
            "intended_action": request_data.get("intended_action"),
        }
        missing = [
            key for key, value in required_strings.items() if not str(value or "").strip()
        ]
        if missing:
            raise ProjectRecoveryAuthorizationError(
                f"Missing recovery confirmation field(s): {', '.join(missing)}"
            )
        try:
            expected_revision = int(request_data.get("observer_revision"))
            expected_task_version = int(request_data.get("expected_task_version"))
            expected_session_version = int(request_data.get("expected_session_version"))
        except (TypeError, ValueError) as exc:
            raise ProjectRecoveryAuthorizationError(
                "observer_revision, expected_task_version and "
                "expected_session_version must be integers"
            ) from exc
        if (
            expected_revision < 0
            or expected_task_version <= 0
            or expected_session_version <= 0
        ):
            raise ProjectRecoveryAuthorizationError(
                "observer_revision must be non-negative; task and Session versions "
                "must be positive"
            )

        clean_project_id = str(project_id or "").strip()
        dispatched_event_key = f"project-resume-dispatched:{idempotency_key}"
        existing = self.observer.event_by_idempotency_key(
            project_path,
            dispatched_event_key,
        )
        if existing is not None:
            payload = dict(existing.get("payload") or {})
            previous = payload.get("result")
            previous = deepcopy(previous) if isinstance(previous, dict) else {}
            previous_authorization_id = str(
                previous.get("authorization_id")
                or payload.get("authorization_id")
                or ""
            ).strip()
            if previous_authorization_id != str(
                required_strings["authorization_id"]
            ).strip():
                raise ProjectRecoveryAuthorizationError(
                    "idempotency_key was already used for another recovery authorization"
                )
            previous["reused_authorization"] = True
            return previous

        current = self.build(project_path, project_id=clean_project_id)
        authorization = dict(current.get("authorization") or {})
        expected = dict(authorization.get("expected") or {})
        conflicts = self._confirmation_conflicts(
            request_data,
            current=current,
            authorization=authorization,
            expected=expected,
            expected_revision=expected_revision,
            expected_task_version=expected_task_version,
            expected_session_version=expected_session_version,
        )
        conflicts.extend(
            self._live_binding_conflicts(
                project_path,
                authorization.get("binding_snapshot"),
            )
        )
        if conflicts:
            self._observe_resume_safely(
                stage="stale",
                project_id=str(current.get("project_id") or clean_project_id),
                project_path=project_path,
                recovery_id=str(required_strings["recovery_id"]),
                actor_id=actor_id,
                severity="warning",
                idempotency_key=(
                    f"project-resume-stale:{idempotency_key}:"
                    f"{current.get('prepared_from_pack_id')}"
                ),
                payload={
                    "authorization_id": required_strings["authorization_id"],
                    "conflicts": conflicts,
                    "expected_pack_id": required_strings["prepared_from_pack_id"],
                    "actual_pack_id": current.get("prepared_from_pack_id"),
                },
            )
            try:
                current = self.build(project_path, project_id=clean_project_id)
            except Exception:
                pass
            raise ProjectRecoveryConflictError(conflicts, current)

        if not bool(authorization.get("can_confirm")):
            reasons = authorization.get("blocking_reasons") or []
            message = "Recovery action requires review before it can be dispatched."
            if reasons and isinstance(reasons[0], dict):
                message = str(reasons[0].get("message") or message)
            raise ProjectRecoveryAuthorizationError(message)

        recovery_id = str(current.get("recovery_id") or "").strip()
        task_id = str(expected.get("task_id") or "").strip()
        session_id = str(expected.get("session_id") or "").strip()
        try:
            confirmed_session = self.session_engine.confirm_recovery(
                project_path,
                session_id,
                recovery_id=recovery_id,
                authorization_id=str(authorization.get("authorization_id") or ""),
                expected_version=expected_session_version,
                actor_id=actor_id,
                idempotency_key=idempotency_key,
                reason=reason,
            )
        except (SessionAuthorizationError, SessionTransitionError) as exc:
            raise ProjectRecoveryAuthorizationError(str(exc)) from exc
        except SessionVersionConflictError as exc:
            refreshed = self.build(project_path, project_id=clean_project_id)
            raise ProjectRecoveryConflictError(
                [
                    {
                        "field": "session_version",
                        "expected": exc.expected_version,
                        "actual": exc.actual_version,
                    }
                ],
                refreshed,
            ) from exc
        base_event_payload = {
            "authorization_id": authorization.get("authorization_id"),
            "pack_id": current.get("prepared_from_pack_id"),
            "observer_revision": current.get("observer_revision"),
            "task_id": task_id,
            "task_version": expected.get("task_version"),
            "intended_action": authorization.get("intended_action"),
            "binding_snapshot": deepcopy(authorization.get("binding_snapshot")),
            "execution_session_id": expected.get("execution_session_id"),
            "execution_checkpoint_id": expected.get("execution_checkpoint_id"),
            "reason": reason or None,
            "session_id": session_id,
            "session_version": (confirmed_session.get("session") or {}).get(
                "session_version"
            ),
        }
        self._observe_resume_safely(
            stage="requested",
            project_id=str(current.get("project_id") or clean_project_id),
            project_path=project_path,
            recovery_id=recovery_id,
            actor_id=actor_id,
            idempotency_key=f"project-resume-requested:{idempotency_key}",
            payload=base_event_payload,
        )
        self._observe_resume_safely(
            stage="confirmed",
            project_id=str(current.get("project_id") or clean_project_id),
            project_path=project_path,
            recovery_id=recovery_id,
            actor_id=actor_id,
            idempotency_key=f"project-resume-confirmed:{idempotency_key}",
            payload=base_event_payload,
        )

        command = deepcopy(authorization.get("command_snapshot") or {})
        normalized_project = os.path.normcase(os.path.abspath(str(project_path)))
        command["current_folder"] = str(project_path)
        command["recovery_id"] = recovery_id
        command["actor_id"] = actor_id
        command["correlation_id"] = recovery_id
        command["_dispatch_idempotency_key"] = (
            f"project-resume:{hashlib.sha256(normalized_project.encode('utf-8')).hexdigest()[:16]}:"
            f"{task_id}:{authorization.get('authorization_id')}"
        )
        command["_recovery_authorization"] = {
            "recovery_id": recovery_id,
            "authorization_id": authorization.get("authorization_id"),
            "idempotency_key": idempotency_key,
            "pack_id": current.get("prepared_from_pack_id"),
            "observer_revision": current.get("observer_revision"),
            "task_id": task_id,
            "task_version": expected.get("task_version"),
            "intended_action": authorization.get("intended_action"),
            "binding_snapshot": deepcopy(authorization.get("binding_snapshot")),
            "checkpoint_snapshot": deepcopy(authorization.get("checkpoint_snapshot")),
            "confirmed_by": actor_id,
            "confirmation_reason": reason or None,
        }

        try:
            dispatch = self._dispatch(command, actor_id)
            result = self._dispatch_result(
                dispatch,
                current=current,
                authorization=authorization,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            try:
                self.session_engine.record_recovery_failure(
                    project_path,
                    session_id,
                    recovery_id=recovery_id,
                    error=str(exc),
                    actor_id=actor_id,
                    idempotency_key=idempotency_key,
                )
            except Exception:
                pass
            self._observe_resume_safely(
                stage="rejected",
                project_id=str(current.get("project_id") or clean_project_id),
                project_path=project_path,
                recovery_id=recovery_id,
                actor_id=actor_id,
                severity="error",
                idempotency_key=f"project-resume-rejected:{idempotency_key}",
                payload={
                    **base_event_payload,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )
            try:
                refreshed = self.build(project_path, project_id=clean_project_id)
            except Exception:
                refreshed = current
            raise ProjectRecoveryDispatchError(str(exc), refreshed) from exc

        attached_session = self.session_engine.record_recovery_dispatch(
            project_path,
            session_id,
            recovery_id=recovery_id,
            dispatch=result,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
        )
        result["session"] = deepcopy(attached_session.get("session") or {})

        self._observe_resume_safely(
            stage="dispatched",
            project_id=str(current.get("project_id") or clean_project_id),
            project_path=project_path,
            recovery_id=recovery_id,
            actor_id=actor_id,
            idempotency_key=dispatched_event_key,
            payload={
                **base_event_payload,
                "dispatch_id": result.get("dispatch_id"),
                "reused_dispatch": result.get("reused_dispatch"),
                "result": result,
            },
        )
        try:
            result["observer_revision_after_dispatch"] = int(
                self.observer.state(project_path).get("revision") or 0
            )
        except Exception:
            result["observer_revision_after_dispatch"] = None
        return result

    @staticmethod
    def _confirmation_conflicts(
        request_data: dict[str, Any],
        *,
        current: dict[str, Any],
        authorization: dict[str, Any],
        expected: dict[str, Any],
        expected_revision: int,
        expected_task_version: int,
        expected_session_version: int,
    ) -> list[dict[str, Any]]:
        checks = (
            (
                "recovery_id",
                str(request_data.get("recovery_id") or ""),
                str(current.get("recovery_id") or ""),
            ),
            (
                "authorization_id",
                str(request_data.get("authorization_id") or ""),
                str(authorization.get("authorization_id") or ""),
            ),
            (
                "pack_id",
                str(
                    request_data.get("prepared_from_pack_id")
                    or request_data.get("pack_id")
                    or ""
                ),
                str(current.get("prepared_from_pack_id") or ""),
            ),
            ("observer_revision", expected_revision, int(current.get("observer_revision") or 0)),
            (
                "task_id",
                str(request_data.get("task_id") or ""),
                str(expected.get("task_id") or ""),
            ),
            ("task_version", expected_task_version, int(expected.get("task_version") or 0)),
            (
                "session_id",
                str(request_data.get("session_id") or ""),
                str(expected.get("session_id") or ""),
            ),
            (
                "session_version",
                expected_session_version,
                int(expected.get("session_version") or 0),
            ),
            (
                "intended_action",
                str(request_data.get("intended_action") or ""),
                str(authorization.get("intended_action") or ""),
            ),
        )
        conflicts = [
            {"field": field, "expected": supplied, "actual": actual}
            for field, supplied, actual in checks
            if supplied != actual
        ]
        optional_checks = (
            "binding_id",
            "binding_version",
            "specialist_instance_id",
            "execution_session_id",
            "execution_checkpoint_id",
        )
        for field in optional_checks:
            if field not in request_data:
                continue
            supplied = request_data.get(field)
            actual = expected.get(field)
            if str(supplied or "") != str(actual or ""):
                conflicts.append(
                    {"field": field, "expected": supplied, "actual": actual}
                )
        return conflicts

    def _observe_resume_safely(self, **kwargs: Any) -> None:
        try:
            self.observer.observe_project_resume(**kwargs)
        except Exception:
            # Once authorization has been validated, an Observer write failure
            # must not turn the Observer into an execution orchestrator.
            pass

    def _live_binding_conflicts(
        self,
        project_path: str,
        binding_snapshot: Any,
    ) -> list[dict[str, Any]]:
        snapshot = dict(binding_snapshot or {}) if isinstance(binding_snapshot, dict) else {}
        source = str(snapshot.get("source") or "").strip()
        channel_id = str(snapshot.get("channel_id") or "").strip()
        conversation_id = str(snapshot.get("conversation_id") or "").strip()
        if not (source and channel_id and conversation_id):
            return []
        try:
            current = self.gateway.current_binding(
                project_path=project_path,
                source=source,
                channel_id=channel_id,
                conversation_id=conversation_id,
            )
        except Exception as exc:
            return [
                {
                    "field": "binding_lookup",
                    "expected": "available",
                    "actual": f"unavailable: {exc}",
                }
            ]
        if current is None:
            return [
                {
                    "field": "binding_status",
                    "expected": "active",
                    "actual": "missing",
                }
            ]
        conflicts: list[dict[str, Any]] = []
        for field in (
            "binding_id",
            "binding_version",
            "specialist_instance_id",
        ):
            expected = snapshot.get(field)
            actual = current.get(field)
            if str(expected or "") != str(actual or ""):
                conflicts.append(
                    {"field": field, "expected": expected, "actual": actual}
                )
        status = str(current.get("status") or "active").strip().lower()
        if status != "active":
            conflicts.append(
                {"field": "binding_status", "expected": "active", "actual": status}
            )
        return conflicts

    def _dispatch(self, command: dict[str, Any], actor_id: str) -> Any:
        if self.dispatch_command is not None:
            return self.dispatch_command(deepcopy(command), actor_id)
        from backend.routes.worker_routes import run_worker_task_async
        from backend.services.biolab.worker.worker_task_runner_service import (
            dispatch_task,
        )

        return self.gateway.dispatch_recovery_command(
            command,
            handler=run_worker_task_async,
            dispatcher=dispatch_task,
            actor_id=actor_id,
        )

    @staticmethod
    def _dispatch_result(
        dispatch: Any,
        *,
        current: dict[str, Any],
        authorization: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        if isinstance(dispatch, dict):
            dispatch_id = str(dispatch.get("dispatch_id") or dispatch.get("id") or "").strip()
            reused = bool(dispatch.get("reused_dispatch") or dispatch.get("reused"))
            envelope = deepcopy(dispatch.get("gateway_envelope"))
            binding = deepcopy(dispatch.get("binding_snapshot") or dispatch.get("binding"))
        else:
            handle = getattr(dispatch, "handle", None)
            dispatch_id = str(getattr(handle, "id", "") or "").strip()
            reused = bool(getattr(handle, "reused", False))
            envelope_value = getattr(dispatch, "envelope", None)
            binding_value = getattr(dispatch, "binding", None)
            envelope = (
                envelope_value.to_dict()
                if hasattr(envelope_value, "to_dict")
                else deepcopy(envelope_value)
            )
            binding = (
                binding_value.to_dict()
                if hasattr(binding_value, "to_dict")
                else deepcopy(binding_value)
            )
        if not dispatch_id:
            raise RuntimeError("Gateway recovery dispatch returned no durable dispatch_id")
        envelope = envelope if isinstance(envelope, dict) else {}
        binding = binding if isinstance(binding, dict) else {}
        return {
            "schema": "syrbiogpt.session.project-recovery-dispatch.v1",
            "status": "dispatched",
            "recovery_id": current.get("recovery_id"),
            "authorization_id": authorization.get("authorization_id"),
            "idempotency_key": idempotency_key,
            "reused_authorization": False,
            "reused_dispatch": reused,
            "project_id": current.get("project_id"),
            "project_path": current.get("project_path"),
            "authorized_from_pack_id": current.get("prepared_from_pack_id"),
            "observer_revision_at_authorization": current.get("observer_revision"),
            "task_id": (authorization.get("expected") or {}).get("task_id"),
            "task_version": (authorization.get("expected") or {}).get("task_version"),
            "intended_action": authorization.get("intended_action"),
            "dispatch_id": dispatch_id,
            "gateway_message_id": envelope.get("message_id"),
            "gateway_session_id": binding.get("session_id"),
            "binding_decision_id": binding.get("decision_id"),
            "binding_snapshot": binding,
            "checkpoint_snapshot": deepcopy(authorization.get("checkpoint_snapshot")),
        }


project_session_recovery_service = ProjectSessionRecoveryService()
