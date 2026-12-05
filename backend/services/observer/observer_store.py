from __future__ import annotations

import json
import os
import threading
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from backend.services.observer.domain import ObserverEvent

_WRITE_LOCK = threading.RLock()

_PROJECT_MAP_MUTATION_EVENTS = {
    "project.map.updated",
    "project.map.milestone.completion_accepted",
    "project.map.milestone.completion_rejected",
}
_SPECIALIST_PROJECT_MAP_MUTATION_EVENTS = {
    "specialist.project_map.updated",
    "specialist.project_map.milestone.completion_accepted",
    "specialist.project_map.milestone.completion_rejected",
}


class ObserverTaskVersionConflictError(RuntimeError):
    """Raised when a task mutation was based on a stale projection version."""

    def __init__(self, *, task_id: str, expected_version: int, actual_version: int) -> None:
        self.task_id = str(task_id)
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            f"Task version conflict for {self.task_id}: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


class ObserverProjectMapVersionConflictError(RuntimeError):
    """Raised when a Project Map edit was based on a stale projection."""

    def __init__(self, *, expected_version: int, actual_version: int) -> None:
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            "Project Map version conflict: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


class ObserverMilestoneTransitionError(RuntimeError):
    """Raised when a Project Map milestone cannot enter the requested state."""

    def __init__(
        self,
        *,
        milestone_id: str,
        current_status: str,
        action: str,
    ) -> None:
        self.milestone_id = str(milestone_id)
        self.current_status = str(current_status)
        self.action = str(action)
        super().__init__(
            f"Milestone {self.milestone_id} cannot be {self.action} "
            f"from {self.current_status or 'missing'}"
        )


class ObserverTaskTransitionError(RuntimeError):
    """Raised when a requested task transition is invalid for the current state."""

    def __init__(self, *, task_id: str, current_status: str, target_status: str) -> None:
        self.task_id = str(task_id)
        self.current_status = str(current_status)
        self.target_status = str(target_status)
        super().__init__(
            f"Task {self.task_id} cannot transition from "
            f"{self.current_status or 'missing'} to {self.target_status}"
        )


class ObserverRiskReviewVersionConflictError(RuntimeError):
    """Raised when a risk review mutation is based on stale review state."""

    def __init__(self, *, risk_id: str, expected_version: int, actual_version: int) -> None:
        self.risk_id = str(risk_id)
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            f"Risk review version conflict for {self.risk_id}: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


class ObserverEscalationVersionConflictError(RuntimeError):
    """Raised when an escalation mutation is based on stale escalation state."""

    def __init__(
        self,
        *,
        escalation_id: str,
        expected_version: int,
        actual_version: int,
    ) -> None:
        self.escalation_id = str(escalation_id)
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            f"Escalation version conflict for {self.escalation_id}: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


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


def _milestones_by_id(project_map: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("milestone_id") or item.get("id") or "").strip(): dict(item)
        for item in list(project_map.get("milestones") or [])
        if isinstance(item, dict)
        and str(item.get("milestone_id") or item.get("id") or "").strip()
    }


def _has_bound_specialist_claim(
    milestone: dict[str, Any],
    *,
    specialist_instance_id: str,
) -> bool:
    claim = milestone.get("completion_claim")
    claim = claim if isinstance(claim, dict) else {}
    evidence = [str(item).strip() for item in list(claim.get("evidence") or [])]
    evidence = [item for item in evidence if item]
    claimed_by = str(claim.get("claimed_by") or "").strip()
    if specialist_instance_id:
        valid_claimant = claimed_by == f"specialist:{specialist_instance_id}"
    else:
        valid_claimant = claimed_by.startswith("specialist:")
    return bool(evidence and valid_claimant)


def _validate_project_map_mutation(
    *,
    event: ObserverEvent,
    current_map: dict[str, Any],
) -> None:
    """Enforce the human-acceptance state machine below the HTTP/Engine layer."""

    incoming_map = event.payload.get("project_map")
    incoming_map = incoming_map if isinstance(incoming_map, dict) else {}
    current = _milestones_by_id(current_map)
    incoming = _milestones_by_id(incoming_map)
    specialist_instance_id = str(
        event.payload.get("specialist_instance_id") or ""
    ).strip()
    protected = {"awaiting_user_acceptance", "completed"}

    if event.event_type in {"project.map.updated", "specialist.project_map.updated"}:
        for milestone_id, milestone in current.items():
            if milestone.get("status") in protected and (
                milestone_id not in incoming
                or incoming[milestone_id].get("title") != milestone.get("title")
            ):
                raise ObserverMilestoneTransitionError(
                    milestone_id=milestone_id,
                    current_status=milestone["status"],
                    action="removed or renamed while completion is protected",
                )
        internal_claim = (
            event.payload.get("completion_transition_authority")
            == "specialist_review"
        )
        for milestone_id, milestone in incoming.items():
            target_status = str(milestone.get("status") or "pending").strip().lower()
            current_status = str(
                current.get(milestone_id, {}).get("status") or ""
            ).strip().lower()
            allowed_claim = (
                internal_claim
                and target_status == "awaiting_user_acceptance"
                and current_status not in protected
                and _has_bound_specialist_claim(
                    milestone,
                    specialist_instance_id=specialist_instance_id,
                )
            )
            if target_status in protected and target_status != current_status:
                if not allowed_claim:
                    raise ObserverMilestoneTransitionError(
                        milestone_id=milestone_id,
                        current_status=current_status or "missing",
                        action=f"set to {target_status} by a Project Map update",
                    )
            if current_status in protected and target_status != current_status:
                raise ObserverMilestoneTransitionError(
                    milestone_id=milestone_id,
                    current_status=current_status,
                    action=f"set to {target_status} by a Project Map update",
                )
        return

    milestone_id = str(event.subject_id or "").strip()
    before = current.get(milestone_id, {})
    after = incoming.get(milestone_id, {})
    before_status = str(before.get("status") or "").strip().lower()
    after_status = str(after.get("status") or "").strip().lower()
    if before_status != "awaiting_user_acceptance":
        raise ObserverMilestoneTransitionError(
            milestone_id=milestone_id,
            current_status=before_status or "missing",
            action="reviewed",
        )
    if event.event_type.endswith("completion_accepted"):
        actor_id = str(event.payload.get("actor_id") or "").strip().lower()
        if actor_id.startswith(("specialist:", "worker:", "assistant:", "ai:")):
            raise ObserverMilestoneTransitionError(
                milestone_id=milestone_id,
                current_status=before_status,
                action="accepted by a non-user actor",
            )
        if not _has_bound_specialist_claim(
            before,
            specialist_instance_id=specialist_instance_id,
        ):
            raise ObserverMilestoneTransitionError(
                milestone_id=milestone_id,
                current_status=before_status,
                action="accepted without a bound evidence-backed Specialist claim",
            )
        if after_status != "completed":
            raise ObserverMilestoneTransitionError(
                milestone_id=milestone_id,
                current_status=before_status,
                action=f"accepted into {after_status or 'missing'}",
            )
    elif after_status != "in_progress":
        raise ObserverMilestoneTransitionError(
            milestone_id=milestone_id,
            current_status=before_status,
            action=f"rejected into {after_status or 'missing'}",
        )


class ProjectObserverStore:
    """Append-only project ledger plus a replayable operational read model."""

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
    def observer_root(cls, project_path: str) -> Path:
        return cls.project_root(project_path) / ".biolab" / "observer"

    @classmethod
    def events_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "events.jsonl"

    @classmethod
    def state_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "state.json"

    @classmethod
    def project_state_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "project_state.json"

    @classmethod
    def tasks_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "tasks.json"

    @classmethod
    def artifacts_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "artifacts.json"

    @classmethod
    def decisions_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "decisions.json"

    @classmethod
    def risk_reviews_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "risk_reviews.json"

    @classmethod
    def risk_escalations_file(cls, project_path: str) -> Path:
        return cls.observer_root(project_path) / "risk_escalations.json"

    @classmethod
    @contextmanager
    def _write_guard(cls, project_path: str) -> Iterator[None]:
        from backend.services.mapcore.binding import require_legacy
        require_legacy(project_path, "Legacy Observer mutation")
        observer_root = cls.observer_root(project_path)
        observer_root.mkdir(parents=True, exist_ok=True)
        lock_path = observer_root / ".write.lock"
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
                        # The process-local RLock still protects single-process
                        # development. Docker/Linux and native Windows both use
                        # an inter-process lock through the branches above.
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
    def _initial_state(*, project_id: str, project_path: str) -> dict[str, Any]:
        return {
            "schema": "syrbiogpt.observer.state.v2",
            "project_id": project_id,
            "project_path": str(Path(project_path).expanduser().resolve()),
            "revision": 0,
            "event_count": 0,
            "updated_at": None,
            "last_event": None,
            "event_type_counts": {},
            "conversations": {},
            "gateway_sessions": {},
            "specialists": {},
            "runtimes": {},
            "project": {
                "status": "idle",
                "objective": None,
                "objective_status": "unset",
                "constraints": [],
                "project_map": {
                    "schema": "syrbiogpt.observer.project-map.v1",
                    "map_version": 0,
                    "direction": "",
                    "phase": "",
                    "milestones": [],
                    "current_task": "",
                    "next_step": "",
                    "updated_at": None,
                    "updated_by": None,
                },
                "active_task_ids": [],
                "next_action_task_ids": [],
                "completed_task_ids": [],
                "blocked_task_ids": [],
                "progress": {
                    "total": 0,
                    "completed": 0,
                    "failed": 0,
                    "blocked": 0,
                    "running": 0,
                    "percent": 0,
                },
            },
            "tasks": {},
            "task_status_counts": {},
            "execution_sessions": {},
            "artifacts": {},
            "artifact_producer_index": {},
            "task_bundles": {},
            "decisions": {},
            "risk_reviews": {},
            "risk_escalations": {},
            "recent_failures": [],
        }

    @classmethod
    def _normalize_state(
        cls,
        state: dict[str, Any],
        *,
        project_id: str,
        project_path: str,
    ) -> dict[str, Any]:
        initial = cls._initial_state(
            project_id=project_id or str(state.get("project_id") or ""),
            project_path=project_path,
        )
        normalized = dict(initial)
        normalized.update(dict(state or {}))
        normalized["schema"] = "syrbiogpt.observer.state.v2"
        normalized["project_id"] = str(
            normalized.get("project_id") or project_id or ""
        )
        normalized["project_path"] = str(Path(project_path).expanduser().resolve())
        for key in (
            "event_type_counts",
            "conversations",
            "gateway_sessions",
            "specialists",
            "runtimes",
            "tasks",
            "task_status_counts",
            "execution_sessions",
            "artifacts",
            "artifact_producer_index",
            "task_bundles",
            "decisions",
            "risk_reviews",
            "risk_escalations",
        ):
            if not isinstance(normalized.get(key), dict):
                normalized[key] = {}
        if not isinstance(normalized.get("recent_failures"), list):
            normalized["recent_failures"] = []
        project = dict(initial["project"])
        if isinstance(normalized.get("project"), dict):
            project.update(normalized["project"])
        progress = dict(initial["project"]["progress"])
        if isinstance(project.get("progress"), dict):
            progress.update(project["progress"])
        project["progress"] = progress
        project_map = dict(initial["project"]["project_map"])
        if isinstance(project.get("project_map"), dict):
            project_map.update(project["project_map"])
        if not isinstance(project_map.get("milestones"), list):
            project_map["milestones"] = []
        project["project_map"] = project_map
        normalized["project"] = project
        return normalized

    @staticmethod
    def _refresh_project_task_summary(state: dict[str, Any]) -> None:
        tasks = state.get("tasks") if isinstance(state.get("tasks"), dict) else {}
        counts: dict[str, int] = {}
        for task in tasks.values():
            if not isinstance(task, dict):
                continue
            status = str(task.get("status") or "proposed").strip().lower()
            counts[status] = counts.get(status, 0) + 1
        state["task_status_counts"] = counts
        project = dict(state.get("project") or {})
        active_statuses = {"queued", "running"}
        next_statuses = {"awaiting_confirmation", "ready", "failed", "blocked"}
        project["active_task_ids"] = [
            task_id
            for task_id, task in tasks.items()
            if str((task or {}).get("status") or "") in active_statuses
        ]
        project["next_action_task_ids"] = [
            task_id
            for task_id, task in tasks.items()
            if str((task or {}).get("status") or "") in next_statuses
        ]
        project["completed_task_ids"] = [
            task_id
            for task_id, task in tasks.items()
            if str((task or {}).get("status") or "") == "succeeded"
        ]
        project["blocked_task_ids"] = [
            task_id
            for task_id, task in tasks.items()
            if str((task or {}).get("status") or "") == "blocked"
        ]
        total = len(tasks)
        completed = counts.get("succeeded", 0)
        project["progress"] = {
            "total": total,
            "completed": completed,
            "failed": counts.get("failed", 0),
            "blocked": counts.get("blocked", 0),
            "running": counts.get("running", 0) + counts.get("queued", 0),
            "percent": round((completed / total) * 100) if total else 0,
        }
        if project["active_task_ids"]:
            project["status"] = "running"
        elif counts.get("blocked", 0):
            project["status"] = "blocked"
        elif total and completed == total:
            project["status"] = "completed"
        elif total:
            project["status"] = "active"
        else:
            project["status"] = "idle"
        state["project"] = project

    @staticmethod
    def _conversation_key(*, source: str, channel_id: str, conversation_id: str) -> str:
        return "|".join([source, channel_id, conversation_id])

    @classmethod
    def _project_event(
        cls,
        state: dict[str, Any],
        event: ObserverEvent,
    ) -> dict[str, Any]:
        projected = dict(state)
        counts = dict(projected.get("event_type_counts") or {})
        counts[event.event_type] = int(counts.get(event.event_type) or 0) + 1
        projected["event_type_counts"] = counts
        projected["revision"] = int(event.sequence)
        projected["event_count"] = int(projected.get("event_count") or 0) + 1
        projected["updated_at"] = event.occurred_at
        projected["last_event"] = {
            "event_id": event.event_id,
            "sequence": event.sequence,
            "event_type": event.event_type,
            "occurred_at": event.occurred_at,
            "subject_type": event.subject_type,
            "subject_id": event.subject_id,
        }

        if event.event_type == "gateway.message.accepted":
            envelope = event.payload.get("envelope")
            envelope = envelope if isinstance(envelope, dict) else {}
            source = str(envelope.get("source") or "").strip()
            channel_id = str(envelope.get("channel_id") or "").strip()
            conversation_id = str(envelope.get("conversation_id") or "").strip()
            if source and channel_id and conversation_id:
                conversations = dict(projected.get("conversations") or {})
                key = cls._conversation_key(
                    source=source,
                    channel_id=channel_id,
                    conversation_id=conversation_id,
                )
                current = dict(conversations.get(key) or {})
                current.update(
                    {
                        "source": source,
                        "channel_id": channel_id,
                        "conversation_id": conversation_id,
                        "last_message_id": envelope.get("message_id"),
                        "last_message_type": envelope.get("message_type"),
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current["message_count"] = int(current.get("message_count") or 0) + 1
                current.setdefault("created_at", event.occurred_at)
                conversations[key] = current
                projected["conversations"] = conversations

        if event.event_type == "gateway.binding.resolved":
            decision = event.payload.get("decision")
            decision = decision if isinstance(decision, dict) else {}
            session_id = str(decision.get("session_id") or event.session_id or "").strip()
            if session_id:
                sessions = dict(projected.get("gateway_sessions") or {})
                current = dict(sessions.get(session_id) or {})
                current.update(
                    {
                        "session_id": session_id,
                        "source": event.payload.get("message_source"),
                        "channel_id": decision.get("channel_id"),
                        "conversation_id": decision.get("conversation_id"),
                        "binding_id": decision.get("binding_id"),
                        "binding_version": decision.get("binding_version"),
                        "binding_source": decision.get("binding_source"),
                        "resolution_status": decision.get("resolution_status"),
                        "roster_entry_id": decision.get("roster_entry_id"),
                        "specialist_profile_id": decision.get("specialist_profile_id"),
                        "specialist_instance_id": decision.get("specialist_instance_id"),
                        "worker_id": decision.get("worker_id"),
                        "worker_name": decision.get("worker_name"),
                        "worker_type": decision.get("worker_type"),
                        "last_message_id": decision.get("message_id"),
                        "last_decision_id": decision.get("decision_id"),
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current["decision_count"] = int(current.get("decision_count") or 0) + 1
                current.setdefault("created_at", event.occurred_at)
                sessions[session_id] = current
                projected["gateway_sessions"] = sessions

                conversation_id = str(decision.get("conversation_id") or "").strip()
                channel_id = str(decision.get("channel_id") or "").strip()
                source = str(event.payload.get("message_source") or "").strip()
                if source and channel_id and conversation_id:
                    conversations = dict(projected.get("conversations") or {})
                    key = cls._conversation_key(
                        source=source,
                        channel_id=channel_id,
                        conversation_id=conversation_id,
                    )
                    conversation = dict(conversations.get(key) or {})
                    conversation.update(
                        {
                            "source": source,
                            "channel_id": channel_id,
                            "conversation_id": conversation_id,
                            "session_id": session_id,
                            "specialist_instance_id": decision.get(
                                "specialist_instance_id"
                            ),
                            "binding_source": decision.get("binding_source"),
                            "last_event_sequence": event.sequence,
                            "updated_at": event.occurred_at,
                        }
                    )
                    conversation.setdefault("message_count", 0)
                    conversation.setdefault("created_at", event.occurred_at)
                    conversations[key] = conversation
                    projected["conversations"] = conversations

                instance_id = str(decision.get("specialist_instance_id") or "").strip()
                if instance_id:
                    specialists = dict(projected.get("specialists") or {})
                    specialist = dict(specialists.get(instance_id) or {})
                    specialist.update(
                        {
                            "specialist_instance_id": instance_id,
                            "specialist_profile_id": decision.get("specialist_profile_id"),
                            "worker_id": decision.get("worker_id"),
                            "worker_name": decision.get("worker_name"),
                            "worker_type": decision.get("worker_type"),
                            "last_session_id": session_id,
                            "last_message_id": decision.get("message_id"),
                            "last_event_sequence": event.sequence,
                            "updated_at": event.occurred_at,
                        }
                    )
                    specialist["binding_count"] = int(
                        specialist.get("binding_count") or 0
                    ) + 1
                    specialist.setdefault("created_at", event.occurred_at)
                    specialists[instance_id] = specialist
                    projected["specialists"] = specialists

        if event.event_type == "gateway.binding.failed":
            failures = list(projected.get("recent_failures") or [])
            failures.append(
                {
                    "event_id": event.event_id,
                    "sequence": event.sequence,
                    "message_id": event.subject_id,
                    "conversation_id": event.conversation_id,
                    "error": event.payload.get("error"),
                    "error_type": event.payload.get("error_type"),
                    "occurred_at": event.occurred_at,
                }
            )
            projected["recent_failures"] = failures[-50:]

        if event.event_type in {"binding.rebound", "binding.revoked"}:
            binding = event.payload.get("binding")
            binding = binding if isinstance(binding, dict) else {}
            session_id = str(binding.get("session_id") or event.session_id or "").strip()
            binding_status = str(binding.get("status") or "active").strip()
            if session_id:
                sessions = dict(projected.get("gateway_sessions") or {})
                session = dict(sessions.get(session_id) or {})
                session.update(
                    {
                        "session_id": session_id,
                        "source": binding.get("source"),
                        "channel_id": binding.get("channel_id"),
                        "conversation_id": binding.get("conversation_id"),
                        "binding_id": binding.get("binding_id"),
                        "binding_version": binding.get("binding_version"),
                        "binding_source": binding.get("binding_source"),
                        "binding_status": binding_status,
                        "roster_entry_id": binding.get("roster_entry_id"),
                        "specialist_profile_id": binding.get(
                            "specialist_profile_id"
                        ),
                        "specialist_instance_id": binding.get(
                            "specialist_instance_id"
                        ),
                        "worker_id": binding.get("worker_id"),
                        "worker_name": binding.get("worker_name"),
                        "worker_type": binding.get("worker_type"),
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                session.setdefault("decision_count", 0)
                session.setdefault("created_at", event.occurred_at)
                sessions[session_id] = session
                projected["gateway_sessions"] = sessions

            source = str(binding.get("source") or "").strip()
            channel_id = str(binding.get("channel_id") or "").strip()
            conversation_id = str(binding.get("conversation_id") or "").strip()
            if source and channel_id and conversation_id:
                conversations = dict(projected.get("conversations") or {})
                key = cls._conversation_key(
                    source=source,
                    channel_id=channel_id,
                    conversation_id=conversation_id,
                )
                conversation = dict(conversations.get(key) or {})
                conversation.update(
                    {
                        "source": source,
                        "channel_id": channel_id,
                        "conversation_id": conversation_id,
                        "session_id": session_id or None,
                        "binding_id": binding.get("binding_id"),
                        "binding_version": binding.get("binding_version"),
                        "binding_status": binding_status,
                        "binding_source": binding.get("binding_source"),
                        "specialist_instance_id": binding.get(
                            "specialist_instance_id"
                        ),
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                conversation.setdefault("message_count", 0)
                conversation.setdefault("created_at", event.occurred_at)
                conversations[key] = conversation
                projected["conversations"] = conversations

            if event.event_type == "binding.rebound":
                instance_id = str(
                    binding.get("specialist_instance_id") or ""
                ).strip()
                if instance_id:
                    specialists = dict(projected.get("specialists") or {})
                    specialist = dict(specialists.get(instance_id) or {})
                    specialist.update(
                        {
                            "specialist_instance_id": instance_id,
                            "specialist_profile_id": binding.get(
                                "specialist_profile_id"
                            ),
                            "worker_id": binding.get("worker_id"),
                            "worker_name": binding.get("worker_name"),
                            "worker_type": binding.get("worker_type"),
                            "last_session_id": session_id or None,
                            "last_event_sequence": event.sequence,
                            "updated_at": event.occurred_at,
                        }
                    )
                    specialist["binding_count"] = int(
                        specialist.get("binding_count") or 0
                    ) + 1
                    specialist.setdefault("created_at", event.occurred_at)
                    specialists[instance_id] = specialist
                    projected["specialists"] = specialists

        if event.event_type == "binding.conflict":
            failures = list(projected.get("recent_failures") or [])
            failures.append(
                {
                    "event_id": event.event_id,
                    "sequence": event.sequence,
                    "conversation_id": event.conversation_id,
                    "error": "Binding version conflict",
                    "error_type": "BindingVersionConflictError",
                    "expected_binding_version": event.payload.get(
                        "expected_binding_version"
                    ),
                    "actual_binding_version": event.payload.get(
                        "actual_binding_version"
                    ),
                    "occurred_at": event.occurred_at,
                }
            )
            projected["recent_failures"] = failures[-50:]

        if event.event_type.startswith("task.bundle."):
            # Projection only: no editable task file can promote execution status.
            entries = dict(projected.get("task_bundles") or {})
            entry = dict(entries.get(event.subject_id) or {})
            entry.update(last_event=event.event_type, updated_at=event.occurred_at)
            if event.event_type == "task.bundle.moved":
                entry["root_dir"] = event.payload.get("new_path")
            elif event.event_type == "task.bundle.plan_changed":
                entry.update(plan_version=event.payload.get("plan_version"), plan_hash=event.payload.get("plan_hash"))
            elif event.event_type.startswith("task.bundle.change_"):
                # Only a compact relation. Full drafts/diffs live in File Service;
                # adopting a plan never means that execution or verification ran.
                change = {**event.payload, "event_type": event.event_type, "occurred_at": event.occurred_at}
                entry["last_change"] = change
                proposal_id = event.payload.get("proposal_id")
                if event.event_type == "task.bundle.change_proposed":
                    entry["pending_change"] = change
                elif (entry.get("pending_change") or {}).get("proposal_id") == proposal_id:
                    entry.pop("pending_change", None)
            elif event.event_type in {"task.bundle.deleted", "task.bundle.restored"}:
                entry["deleted"] = event.event_type == "task.bundle.deleted"
                entry["root_dir"] = event.payload.get("root_dir")
            elif event.event_type == "task.bundle.imported":
                entry["imported_from"] = dict(event.payload)
            elif event.event_type == "task.bundle.run_deleted":
                # The bundle service supplies only a server-owned remaining
                # receipt. This restores a delivery, never verifies a new run.
                restored = event.payload.get('restored_task')
                if isinstance(restored, dict):
                    tasks = dict(projected.get('tasks') or {})
                    task = dict(tasks.get(event.subject_id) or {'task_id': event.subject_id})
                    task.update({key: restored.get(key) for key in ('status', 'title', 'instruction', 'summary',
                        'output_dir', 'output_files', 'inputs', 'input_refs', 'dependencies', 'result_digest', 'execution_run_id')})
                    task['updated_at'] = event.occurred_at
                    tasks[event.subject_id] = task
                    projected['tasks'] = tasks
                entry['last_deleted_execution_run_id'] = event.payload.get('execution_run_id')
            entries[event.subject_id] = entry
            projected["task_bundles"] = entries

        task_status_by_event = {
            "task.proposed": "proposed",
            "task.confirmation_requested": "awaiting_confirmation",
            "task.confirmed": "ready",
            "task.queued": "queued",
            "task.started": "running",
            "task.succeeded": "succeeded",
            "task.failed": "failed",
            "task.cancelled": "cancelled",
            "task.blocked": "blocked",
            "task.retried": "queued",
        }
        if event.event_type in task_status_by_event:
            task_payload = event.payload.get("task")
            task_payload = task_payload if isinstance(task_payload, dict) else {}
            task_id = str(task_payload.get("task_id") or event.subject_id).strip()
            if task_id:
                tasks = dict(projected.get("tasks") or {})
                current = dict(tasks.get(task_id) or {})
                previous_status = str(current.get("status") or "").strip() or None
                target_status = str(
                    event.payload.get("status")
                    or task_payload.get("status")
                    or task_status_by_event[event.event_type]
                ).strip().lower()
                current.update(
                    {
                        key: value
                        for key, value in task_payload.items()
                        if value is not None
                    }
                )
                current.update(
                    {
                        "task_id": task_id,
                        "status": target_status,
                        "task_version": int(current.get("task_version") or 0) + 1,
                        "previous_status": previous_status,
                        "last_event_id": event.event_id,
                        "last_event_type": event.event_type,
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current.setdefault("created_at", event.occurred_at)
                current.setdefault("proposed_at", event.occurred_at)
                current.setdefault("dependencies", [])
                current.setdefault("completion_criteria", [])
                current.setdefault("block_conditions", [])
                current.setdefault("expected_outputs", [])
                current.setdefault("output_files", [])
                current.setdefault("artifact_ids", [])
                if event.event_type == "task.confirmation_requested":
                    current["confirmation_required"] = True
                    current["confirmation_status"] = "awaiting_confirmation"
                elif event.event_type == "task.confirmed":
                    current["confirmation_status"] = "confirmed"
                    current["confirmed_at"] = event.occurred_at
                    current["confirmed_by"] = event.payload.get("actor_id") or "user"
                elif event.event_type in {"task.queued", "task.retried"}:
                    current["queued_at"] = event.occurred_at
                    current["dispatch_id"] = event.payload.get("dispatch_id")
                    current["attempt_count"] = max(
                        1,
                        int(
                            event.payload.get("attempt")
                            or current.get("attempt_count")
                            or 1
                        ),
                    )
                    binding = event.payload.get("binding")
                    if isinstance(binding, dict):
                        current.update(
                            {
                                "binding_id": binding.get("binding_id"),
                                "binding_version": binding.get("binding_version"),
                                "specialist_profile_id": binding.get(
                                    "specialist_profile_id"
                                ),
                                "specialist_instance_id": binding.get(
                                    "specialist_instance_id"
                                ),
                                "gateway_session_id": binding.get("session_id"),
                            }
                        )
                elif event.event_type == "task.started":
                    current.setdefault("started_at", event.occurred_at)
                    current["execution_session_id"] = (
                        event.payload.get("execution_session_id")
                        or event.session_id
                        or current.get("execution_session_id")
                    )
                elif event.event_type == "task.succeeded":
                    current["finished_at"] = event.occurred_at
                    current["result_summary"] = event.payload.get("summary")
                    output_files = event.payload.get("output_files")
                    if isinstance(output_files, list):
                        current["output_files"] = list(dict.fromkeys(
                            str(item).strip()
                            for item in output_files
                            if str(item).strip()
                        ))
                    current["error"] = None
                elif event.event_type in {"task.failed", "task.blocked"}:
                    if event.event_type == "task.failed":
                        current["finished_at"] = event.occurred_at
                    current["error"] = event.payload.get("error")
                    current["blocked_reason"] = event.payload.get("reason")
                elif event.event_type == "task.cancelled":
                    current["finished_at"] = event.occurred_at
                    current["cancel_reason"] = event.payload.get("reason")
                tasks[task_id] = current
                projected["tasks"] = tasks
                cls._refresh_project_task_summary(projected)

        if event.event_type.startswith("execution.session.") or event.event_type.startswith(
            "execution.step."
        ):
            session_payload = event.payload.get("session")
            session_payload = (
                session_payload if isinstance(session_payload, dict) else {}
            )
            step_payload = event.payload.get("step")
            step_payload = step_payload if isinstance(step_payload, dict) else {}
            session_id = str(
                session_payload.get("session_id") or event.session_id or ""
            ).strip()
            if session_id:
                sessions = dict(projected.get("execution_sessions") or {})
                current_session = dict(sessions.get(session_id) or {})
                current_session.update(
                    {
                        key: value
                        for key, value in session_payload.items()
                        if value is not None
                    }
                )
                current_session.update(
                    {
                        "session_id": session_id,
                        "last_event_id": event.event_id,
                        "last_event_type": event.event_type,
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current_session.setdefault("created_at", event.occurred_at)
                if event.event_type == "execution.session.interrupted":
                    current_session["status"] = "interrupted"
                elif event.event_type == "execution.session.restarted":
                    current_session["status"] = "idle"
                    current_session["restart_count"] = int(
                        current_session.get("restart_count") or 0
                    ) + 1
                elif event.event_type == "execution.step.started":
                    current_session["status"] = "running"
                    current_session["current_step_id"] = step_payload.get("step_id")
                    current_session["steps_started"] = int(
                        current_session.get("steps_started") or 0
                    ) + 1
                elif event.event_type in {
                    "execution.step.succeeded",
                    "execution.step.failed",
                }:
                    current_session["current_step_id"] = None
                    current_session["status"] = (
                        "idle"
                        if event.event_type == "execution.step.succeeded"
                        else "error"
                    )
                    counter_key = (
                        "steps_succeeded"
                        if event.event_type == "execution.step.succeeded"
                        else "steps_failed"
                    )
                    current_session[counter_key] = int(
                        current_session.get(counter_key) or 0
                    ) + 1
                if step_payload:
                    current_session["last_step"] = dict(step_payload)
                sessions[session_id] = current_session
                projected["execution_sessions"] = sessions

                # Execution Action output contracts are the hot lookup index
                # used to derive task edges before execution starts. Keep the
                # compact projection here; the full action/tool transcript
                # remains in the Execution Session store.
                action = (
                    current_session.get("current_action")
                    if isinstance(current_session.get("current_action"), dict)
                    else {}
                )
                action_id = str(action.get("action_id") or "").strip()
                planned_refs = [
                    dict(item)
                    for item in list(action.get("planned_output_refs") or [])
                    if isinstance(item, dict)
                ]
                actual_refs = [
                    dict(item)
                    for item in list(action.get("actual_output_refs") or [])
                    if isinstance(item, dict)
                ]
                if action_id and (planned_refs or actual_refs):
                    actual_by_path = {
                        str(item.get("path") or "").replace("\\", "/").strip(): item
                        for item in actual_refs
                        if str(item.get("path") or "").strip()
                    }
                    refs_by_path = {
                        str(item.get("path") or "").replace("\\", "/").strip(): item
                        for item in planned_refs
                        if str(item.get("path") or "").strip()
                    }
                    refs_by_path.update(actual_by_path)
                    artifacts = dict(projected.get("artifacts") or {})
                    producer_index = dict(
                        projected.get("artifact_producer_index") or {}
                    )
                    terminal_available = event.event_type in {
                        "execution.session.action.completed",
                        "execution.session.action.needs_attention",
                    }
                    terminal_unavailable = event.event_type in {
                        "execution.session.action.failed",
                        "execution.session.action.cancelled",
                    }
                    for path, ref in refs_by_path.items():
                        artifact_id = str(ref.get("artifact_id") or "").strip()
                        if not artifact_id:
                            continue
                        is_actual = path in actual_by_path
                        availability = str(
                            ref.get("availability") or "planned"
                        ).strip().lower()
                        if terminal_available:
                            availability = "available" if is_actual else "missing"
                        elif (
                            event.event_type
                            == "execution.session.action.cancelled"
                            and is_actual
                        ):
                            availability = "available"
                        elif terminal_unavailable:
                            availability = "unavailable"
                        elif is_actual:
                            availability = "produced"
                        artifact = dict(artifacts.get(artifact_id) or {})
                        artifact.update(
                            {
                                "artifact_id": artifact_id,
                                "path": path,
                                "name": Path(path).name,
                                "extension": Path(path).suffix.lower(),
                                "task_id": action_id,
                                "producer_action_id": action_id,
                                "execution_session_id": session_id,
                                "availability": availability,
                                "last_event_sequence": event.sequence,
                                "updated_at": event.occurred_at,
                            }
                        )
                        artifact.setdefault("created_at", event.occurred_at)
                        artifacts[artifact_id] = artifact
                        producer_index[path] = {
                            "artifact_id": artifact_id,
                            "producer_action_id": action_id,
                            "path": path,
                            "availability": availability,
                            "execution_session_id": session_id,
                            "updated_at": event.occurred_at,
                        }
                    projected["artifacts"] = artifacts
                    projected["artifact_producer_index"] = producer_index

        if event.event_type.startswith("runtime."):
            runtime_payload = event.payload.get("runtime")
            runtime_payload = (
                runtime_payload if isinstance(runtime_payload, dict) else {}
            )
            runtime_id = str(
                runtime_payload.get("runtime_id") or event.subject_id or ""
            ).strip()
            if runtime_id:
                runtimes = dict(projected.get("runtimes") or {})
                current_runtime = dict(runtimes.get(runtime_id) or {})
                current_runtime.update(
                    {
                        key: value
                        for key, value in runtime_payload.items()
                        if value is not None
                    }
                )
                current_runtime.update(
                    {
                        "runtime_id": runtime_id,
                        "last_event_id": event.event_id,
                        "last_event_type": event.event_type,
                        "last_event_sequence": event.sequence,
                        "updated_at": runtime_payload.get("updated_at")
                        or event.occurred_at,
                    }
                )
                current_runtime.setdefault("created_at", event.occurred_at)
                runtimes[runtime_id] = current_runtime
                projected["runtimes"] = runtimes

                instance_id = str(
                    current_runtime.get("specialist_instance_id") or ""
                ).strip()
                if instance_id:
                    specialists = dict(projected.get("specialists") or {})
                    specialist = dict(
                        specialists.get(instance_id)
                        or {"specialist_instance_id": instance_id}
                    )
                    runtime_status = str(current_runtime.get("status") or "").strip()
                    specialist.update(
                        {
                            "runtime_status": runtime_status,
                            "runtime_generation": current_runtime.get("generation"),
                            "runtime_health": dict(current_runtime.get("health") or {}),
                            "container_id": (
                                current_runtime.get("resource") or {}
                            ).get("container_id"),
                            "runtime_session_id": current_runtime.get("session_id"),
                            "last_runtime_id": runtime_id,
                            "last_event_sequence": event.sequence,
                            "updated_at": event.occurred_at,
                        }
                    )
                    if runtime_status in {"starting", "running", "degraded"}:
                        specialist["active_runtime_id"] = runtime_id
                    elif specialist.get("active_runtime_id") == runtime_id:
                        specialist["active_runtime_id"] = None
                    specialist.setdefault("created_at", event.occurred_at)
                    specialists[instance_id] = specialist
                    projected["specialists"] = specialists

        if event.event_type == "artifact.registered":
            artifact = event.payload.get("artifact")
            artifact = artifact if isinstance(artifact, dict) else {}
            artifact_id = str(
                artifact.get("artifact_id") or event.subject_id
            ).strip()
            if artifact_id:
                artifacts = dict(projected.get("artifacts") or {})
                current_artifact = dict(artifacts.get(artifact_id) or {})
                current_artifact.update(artifact)
                current_artifact.update(
                    {
                        "artifact_id": artifact_id,
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current_artifact.setdefault("created_at", event.occurred_at)
                current_artifact.setdefault(
                    "producer_action_id",
                    str(current_artifact.get("task_id") or "").strip() or None,
                )
                current_artifact.setdefault(
                    "availability",
                    "available" if current_artifact.get("exists") else "missing",
                )
                artifacts[artifact_id] = current_artifact
                projected["artifacts"] = artifacts
                normalized_path = str(
                    current_artifact.get("path") or ""
                ).replace("\\", "/").strip()
                producer_action_id = str(
                    current_artifact.get("producer_action_id")
                    or current_artifact.get("task_id")
                    or ""
                ).strip()
                if normalized_path and producer_action_id:
                    producer_index = dict(
                        projected.get("artifact_producer_index") or {}
                    )
                    producer_index[normalized_path] = {
                        "artifact_id": artifact_id,
                        "producer_action_id": producer_action_id,
                        "path": normalized_path,
                        "availability": current_artifact.get("availability"),
                        "execution_session_id": current_artifact.get(
                            "execution_session_id"
                        ),
                        "updated_at": event.occurred_at,
                    }
                    projected["artifact_producer_index"] = producer_index
                task_id = str(current_artifact.get("task_id") or "").strip()
                if task_id:
                    tasks = dict(projected.get("tasks") or {})
                    task = dict(tasks.get(task_id) or {"task_id": task_id})
                    artifact_ids = list(task.get("artifact_ids") or [])
                    if artifact_id not in artifact_ids:
                        artifact_ids.append(artifact_id)
                    task["artifact_ids"] = artifact_ids
                    tasks[task_id] = task
                    projected["tasks"] = tasks

        if event.event_type == "decision.recorded":
            decision = event.payload.get("decision")
            decision = decision if isinstance(decision, dict) else {}
            decision_id = str(
                decision.get("decision_id") or event.subject_id
            ).strip()
            if decision_id:
                decisions = dict(projected.get("decisions") or {})
                current_decision = dict(decisions.get(decision_id) or {})
                current_decision.update(decision)
                current_decision.update(
                    {
                        "decision_id": decision_id,
                        "last_event_sequence": event.sequence,
                        "recorded_at": event.occurred_at,
                    }
                )
                decisions[decision_id] = current_decision
                projected["decisions"] = decisions

        if event.event_type in {
            "risk.acknowledged",
            "risk.snoozed",
            "risk.resolution_requested",
            "risk.reopened",
        }:
            review = event.payload.get("review")
            review = review if isinstance(review, dict) else {}
            risk_id = str(review.get("risk_id") or event.subject_id).strip()
            if risk_id:
                reviews = dict(projected.get("risk_reviews") or {})
                current_review = dict(reviews.get(risk_id) or {})
                current_review.update(review)
                current_review.update(
                    {
                        "risk_id": risk_id,
                        "review_version": int(current_review.get("review_version") or 0) + 1,
                        "last_event_id": event.event_id,
                        "last_event_type": event.event_type,
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current_review.setdefault("created_at", event.occurred_at)
                reviews[risk_id] = current_review
                projected["risk_reviews"] = reviews

        if event.event_type in {"risk.escalated", "risk.escalation.closed"}:
            escalation = event.payload.get("escalation")
            escalation = escalation if isinstance(escalation, dict) else {}
            escalation_id = str(
                escalation.get("escalation_id") or event.subject_id
            ).strip()
            if escalation_id:
                escalations = dict(projected.get("risk_escalations") or {})
                current_escalation = dict(escalations.get(escalation_id) or {})
                current_escalation.update(
                    {
                        key: value
                        for key, value in escalation.items()
                        if value is not None
                    }
                )
                current_escalation.update(
                    {
                        "escalation_id": escalation_id,
                        "escalation_version": int(
                            current_escalation.get("escalation_version") or 0
                        )
                        + 1,
                        "last_event_id": event.event_id,
                        "last_event_type": event.event_type,
                        "last_event_sequence": event.sequence,
                        "updated_at": event.occurred_at,
                    }
                )
                current_escalation.setdefault("created_at", event.occurred_at)
                escalations[escalation_id] = current_escalation
                projected["risk_escalations"] = escalations

        if event.event_type in {
            "project.objective.updated",
            "project.objective.confirmed",
        }:
            project = dict(projected.get("project") or {})
            project["objective"] = event.payload.get("objective")
            project["constraints"] = list(event.payload.get("constraints") or [])
            project["objective_status"] = (
                "confirmed"
                if event.event_type == "project.objective.confirmed"
                else "proposed"
            )
            project["objective_updated_at"] = event.occurred_at
            project["objective_actor_id"] = event.payload.get("actor_id")
            projected["project"] = project

        if event.event_type in _PROJECT_MAP_MUTATION_EVENTS:
            project = dict(projected.get("project") or {})
            current_map = dict(project.get("project_map") or {})
            incoming_map = event.payload.get("project_map")
            incoming_map = incoming_map if isinstance(incoming_map, dict) else {}
            current_map.update(incoming_map)
            current_map.update(
                {
                    "schema": "syrbiogpt.observer.project-map.v1",
                    "map_version": int(current_map.get("map_version") or 0) + 1,
                    "updated_at": event.occurred_at,
                    "updated_by": event.payload.get("actor_id"),
                    "last_event_id": event.event_id,
                    "last_event_sequence": event.sequence,
                }
            )
            project["project_map"] = current_map
            direction = str(current_map.get("direction") or "").strip()
            if direction:
                project["objective"] = direction
                project["objective_status"] = "confirmed"
                project["objective_updated_at"] = event.occurred_at
                project["objective_actor_id"] = event.payload.get("actor_id")
            projected["project"] = project

        if event.event_type in _SPECIALIST_PROJECT_MAP_MUTATION_EVENTS:
            instance_id = str(
                event.payload.get("specialist_instance_id") or event.subject_id or ""
            ).strip()
            if instance_id:
                specialists = dict(projected.get("specialists") or {})
                specialist = dict(specialists.get(instance_id) or {})
                current_map = dict(specialist.get("project_map") or {})
                incoming_map = event.payload.get("project_map")
                incoming_map = incoming_map if isinstance(incoming_map, dict) else {}
                current_map.update(incoming_map)
                current_map.update(
                    {
                        "schema": "syrbiogpt.observer.specialist-project-map.v1",
                        "map_version": int(current_map.get("map_version") or 0) + 1,
                        "specialist_instance_id": instance_id,
                        "updated_at": event.occurred_at,
                        "updated_by": event.payload.get("actor_id"),
                        "last_event_id": event.event_id,
                        "last_event_sequence": event.sequence,
                    }
                )
                specialist["specialist_instance_id"] = instance_id
                specialist["project_map"] = current_map
                specialist["updated_at"] = event.occurred_at
                specialist.setdefault("created_at", event.occurred_at)
                specialists[instance_id] = specialist
                projected["specialists"] = specialists

        if event.event_type == "specialist.project_map.reviewed":
            instance_id = str(
                event.payload.get("specialist_instance_id") or event.subject_id or ""
            ).strip()
            if instance_id:
                specialists = dict(projected.get("specialists") or {})
                specialist = dict(specialists.get(instance_id) or {})
                review = event.payload.get("review")
                review = review if isinstance(review, dict) else {}
                specialist["specialist_instance_id"] = instance_id
                specialist["project_map_review_count"] = int(
                    specialist.get("project_map_review_count") or 0
                ) + 1
                specialist["last_project_map_review"] = {
                    "result": event.payload.get("result"),
                    "reason": review.get("reason"),
                    "applied_changes": list(event.payload.get("applied_changes") or []),
                    "map_version_before": event.payload.get("map_version_before"),
                    "map_version_after": event.payload.get("map_version_after"),
                    "reviewed_at": event.occurred_at,
                    "event_id": event.event_id,
                }
                proposals = list(event.payload.get("proposed_adjustments") or [])
                if proposals and event.payload.get("result") in {
                    "proposal_pending",
                    "updated_with_proposal",
                }:
                    pending = list(specialist.get("pending_project_map_adjustments") or [])
                    for proposal in proposals:
                        if not isinstance(proposal, dict):
                            continue
                        pending.append(
                            {
                                **proposal,
                                "review_event_id": event.event_id,
                                "proposed_at": event.occurred_at,
                                "status": "pending_confirmation",
                            }
                        )
                    specialist["pending_project_map_adjustments"] = pending[-50:]
                specialist["updated_at"] = event.occurred_at
                specialist.setdefault("created_at", event.occurred_at)
                specialists[instance_id] = specialist
                projected["specialists"] = specialists

        if event.event_type in {"task.failed", "execution.step.failed"}:
            failures = list(projected.get("recent_failures") or [])
            failures.append(
                {
                    "event_id": event.event_id,
                    "sequence": event.sequence,
                    "task_id": (
                        event.subject_id
                        if event.subject_type == "task"
                        else event.payload.get("task_id")
                    ),
                    "session_id": event.session_id,
                    "error": event.payload.get("error"),
                    "error_type": event.event_type,
                    "occurred_at": event.occurred_at,
                }
            )
            projected["recent_failures"] = failures[-50:]

        return projected

    @staticmethod
    def _append_event(path: Path, event: ObserverEvent) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":"))
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _load_state_for_append(
        self,
        root: Path,
        *,
        project_id: str,
    ) -> tuple[dict[str, Any], list[ObserverEvent] | None]:
        state = _read_json(self.state_file(str(root)))
        existing_events: list[ObserverEvent] | None = None
        state_revision = int(state.get("revision") or 0) if state else 0
        ledger_revision = self._last_event_sequence(str(root))
        if not state or ledger_revision != state_revision:
            existing_events = self._read_events(str(root))
            state = self._initial_state(
                project_id=project_id,
                project_path=str(root),
            )
            for existing_event in existing_events:
                state = self._project_event(state, existing_event)
        return (
            self._normalize_state(
                state,
                project_id=project_id,
                project_path=str(root),
            ),
            existing_events,
        )

    def _write_projection_files(self, root: Path, state: dict[str, Any]) -> None:
        revision = int(state.get("revision") or 0)
        _write_json_atomic(self.state_file(str(root)), state)
        _write_json_atomic(
            self.project_state_file(str(root)),
            {
                "schema": "syrbiogpt.observer.project-state.v1",
                "project_id": state.get("project_id"),
                "project_path": state.get("project_path"),
                "revision": revision,
                "updated_at": state.get("updated_at"),
                **dict(state.get("project") or {}),
            },
        )
        for path, schema, key in (
            (self.tasks_file(str(root)), "syrbiogpt.observer.tasks.v1", "tasks"),
            (
                self.artifacts_file(str(root)),
                "syrbiogpt.observer.artifacts.v1",
                "artifacts",
            ),
            (
                self.decisions_file(str(root)),
                "syrbiogpt.observer.decisions.v1",
                "decisions",
            ),
            (
                self.risk_reviews_file(str(root)),
                "syrbiogpt.observer.risk-reviews.v1",
                "risk_reviews",
            ),
            (
                self.risk_escalations_file(str(root)),
                "syrbiogpt.observer.risk-escalations.v1",
                "risk_escalations",
            ),
        ):
            _write_json_atomic(
                path,
                {
                    "schema": schema,
                    "project_id": state.get("project_id"),
                    "revision": revision,
                    key: dict(state.get(key) or {}),
                },
            )

    def _append_locked(
        self,
        root: Path,
        state: dict[str, Any],
        event: ObserverEvent,
        *,
        existing_events: list[ObserverEvent] | None = None,
    ) -> ObserverEvent:
        if event.idempotency_key:
            candidates = (
                existing_events
                if existing_events is not None
                else self._read_events(str(root))
            )
            for existing in candidates:
                if existing.idempotency_key == event.idempotency_key:
                    return existing
        persisted = event.with_sequence(int(state.get("revision") or 0) + 1)
        self._append_event(self.events_file(str(root)), persisted)
        projected = self._project_event(state, persisted)
        self._write_projection_files(root, projected)
        return persisted

    def append(self, event: ObserverEvent) -> ObserverEvent:
        root = self.project_root(event.project_path)
        with self._write_guard(str(root)):
            state, existing_events = self._load_state_for_append(
                root,
                project_id=event.project_id,
            )
            return self._append_locked(
                root,
                state,
                event,
                existing_events=existing_events,
            )

    def append_task_event(
        self,
        event: ObserverEvent,
        *,
        expected_task_version: int | None = None,
        allowed_from: set[str] | None = None,
    ) -> ObserverEvent:
        root = self.project_root(event.project_path)
        with self._write_guard(str(root)):
            state, existing_events = self._load_state_for_append(
                root,
                project_id=event.project_id,
            )
            if event.idempotency_key:
                candidates = (
                    existing_events
                    if existing_events is not None
                    else self._read_events(str(root))
                )
                for existing in candidates:
                    if existing.idempotency_key == event.idempotency_key:
                        return existing
            task_id = str(event.subject_id or "").strip()
            current = dict((state.get("tasks") or {}).get(task_id) or {})
            actual_version = int(current.get("task_version") or 0)
            if (
                expected_task_version is not None
                and int(expected_task_version) != actual_version
            ):
                raise ObserverTaskVersionConflictError(
                    task_id=task_id,
                    expected_version=int(expected_task_version),
                    actual_version=actual_version,
                )
            current_status = str(current.get("status") or "").strip().lower()
            target_status = str(event.payload.get("status") or "").strip().lower()
            if allowed_from is not None and current_status not in allowed_from:
                raise ObserverTaskTransitionError(
                    task_id=task_id,
                    current_status=current_status,
                    target_status=target_status,
                )
            return self._append_locked(
                root,
                state,
                event,
                existing_events=existing_events,
            )

    def append_project_map_event(
        self,
        event: ObserverEvent,
        *,
        expected_map_version: int,
    ) -> ObserverEvent:
        root = self.project_root(event.project_path)
        with self._write_guard(str(root)):
            state, existing_events = self._load_state_for_append(
                root,
                project_id=event.project_id,
            )
            if event.idempotency_key:
                candidates = (
                    existing_events
                    if existing_events is not None
                    else self._read_events(str(root))
                )
                for existing in candidates:
                    if existing.idempotency_key == event.idempotency_key:
                        return existing
            if event.event_type in _SPECIALIST_PROJECT_MAP_MUTATION_EVENTS:
                specialists = (
                    state.get("specialists")
                    if isinstance(state.get("specialists"), dict)
                    else {}
                )
                specialist_instance_id = str(
                    event.payload.get("specialist_instance_id")
                    or event.subject_id
                    or ""
                ).strip()
                specialist = (
                    specialists.get(specialist_instance_id)
                    if isinstance(specialists.get(specialist_instance_id), dict)
                    else {}
                )
                project_map = (
                    specialist.get("project_map")
                    if isinstance(specialist.get("project_map"), dict)
                    else {}
                )
            else:
                project = (
                    state.get("project")
                    if isinstance(state.get("project"), dict)
                    else {}
                )
                project_map = (
                    project.get("project_map")
                    if isinstance(project.get("project_map"), dict)
                    else {}
                )
            actual_version = int(project_map.get("map_version") or 0)
            if int(expected_map_version) != actual_version:
                raise ObserverProjectMapVersionConflictError(
                    expected_version=int(expected_map_version),
                    actual_version=actual_version,
                )
            _validate_project_map_mutation(
                event=event,
                current_map=dict(project_map),
            )
            return self._append_locked(
                root,
                state,
                event,
                existing_events=existing_events,
            )

    def append_risk_review_event(
        self,
        event: ObserverEvent,
        *,
        expected_review_version: int,
    ) -> ObserverEvent:
        root = self.project_root(event.project_path)
        with self._write_guard(str(root)):
            state, existing_events = self._load_state_for_append(
                root,
                project_id=event.project_id,
            )
            if event.idempotency_key:
                candidates = (
                    existing_events
                    if existing_events is not None
                    else self._read_events(str(root))
                )
                for existing in candidates:
                    if existing.idempotency_key == event.idempotency_key:
                        return existing
            risk_id = str(event.subject_id or "").strip()
            current = dict((state.get("risk_reviews") or {}).get(risk_id) or {})
            actual_version = int(current.get("review_version") or 0)
            if int(expected_review_version) != actual_version:
                raise ObserverRiskReviewVersionConflictError(
                    risk_id=risk_id,
                    expected_version=int(expected_review_version),
                    actual_version=actual_version,
                )
            return self._append_locked(
                root,
                state,
                event,
                existing_events=existing_events,
            )

    def append_escalation_event(
        self,
        event: ObserverEvent,
        *,
        expected_escalation_version: int,
    ) -> ObserverEvent:
        root = self.project_root(event.project_path)
        with self._write_guard(str(root)):
            state, existing_events = self._load_state_for_append(
                root,
                project_id=event.project_id,
            )
            if event.idempotency_key:
                candidates = (
                    existing_events
                    if existing_events is not None
                    else self._read_events(str(root))
                )
                for existing in candidates:
                    if existing.idempotency_key == event.idempotency_key:
                        return existing
            escalation_id = str(event.subject_id or "").strip()
            current = dict(
                (state.get("risk_escalations") or {}).get(escalation_id) or {}
            )
            actual_version = int(current.get("escalation_version") or 0)
            if int(expected_escalation_version) != actual_version:
                raise ObserverEscalationVersionConflictError(
                    escalation_id=escalation_id,
                    expected_version=int(expected_escalation_version),
                    actual_version=actual_version,
                )
            return self._append_locked(
                root,
                state,
                event,
                existing_events=existing_events,
            )

    def _scan_events(
        self,
        project_path: str,
    ) -> tuple[list[ObserverEvent], dict[str, Any]]:
        path = self.events_file(project_path)
        if not path.is_file():
            return [], {
                "ledger_exists": False,
                "ledger_size_bytes": 0,
                "total_lines": 0,
                "blank_lines": 0,
                "invalid_lines": [],
            }
        rows: list[ObserverEvent] = []
        total_lines = 0
        blank_lines = 0
        invalid_lines: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    total_lines += 1
                    raw = line.strip()
                    if not raw:
                        blank_lines += 1
                        continue
                    try:
                        payload = json.loads(raw)
                        if not isinstance(payload, dict):
                            raise ValueError("event row must be a JSON object")
                        rows.append(ObserverEvent.from_dict(payload))
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        invalid_lines.append(
                            {
                                "line": line_number,
                                "error": str(exc)[:300],
                            }
                        )
                        continue
        except OSError as exc:
            invalid_lines.append({"line": 0, "error": str(exc)[:300]})
        rows.sort(key=lambda item: item.sequence)
        try:
            ledger_size = int(path.stat().st_size)
        except OSError:
            ledger_size = 0
        return rows, {
            "ledger_exists": True,
            "ledger_size_bytes": ledger_size,
            "total_lines": total_lines,
            "blank_lines": blank_lines,
            "invalid_lines": invalid_lines,
        }

    def _read_events(self, project_path: str) -> list[ObserverEvent]:
        rows, _scan = self._scan_events(project_path)
        return rows

    def _last_event_sequence(self, project_path: str) -> int:
        path = self.events_file(project_path)
        if not path.is_file():
            return 0
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                position = handle.tell()
                buffer = b""
                while position > 0:
                    chunk_size = min(65_536, position)
                    position -= chunk_size
                    handle.seek(position)
                    buffer = handle.read(chunk_size) + buffer
                    lines = buffer.splitlines()
                    if position > 0:
                        buffer = lines[0] if lines else buffer
                        complete_lines = lines[1:]
                    else:
                        complete_lines = lines
                    for line in reversed(complete_lines):
                        if not line.strip():
                            continue
                        try:
                            payload = json.loads(line.decode("utf-8"))
                            return int((payload or {}).get("sequence") or 0)
                        except (UnicodeDecodeError, TypeError, ValueError, json.JSONDecodeError):
                            continue
        except OSError:
            return 0
        return 0

    def list_events(
        self,
        project_path: str,
        *,
        limit: int = 100,
        after_sequence: int = 0,
        event_types: Iterable[str] | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
    ) -> list[ObserverEvent]:
        requested_types = {
            str(item or "").strip()
            for item in (event_types or [])
            if str(item or "").strip()
        }
        clean_session_id = str(session_id or "").strip()
        clean_conversation_id = str(conversation_id or "").strip()
        rows = [
            event
            for event in self._read_events(project_path)
            if event.sequence > max(0, int(after_sequence or 0))
            and (not requested_types or event.event_type in requested_types)
            and (not clean_session_id or event.session_id == clean_session_id)
            and (
                not clean_conversation_id
                or event.conversation_id == clean_conversation_id
            )
        ]
        safe_limit = max(1, min(int(limit or 100), 1000))
        if after_sequence:
            return rows[:safe_limit]
        return rows[-safe_limit:]

    def find_event_by_idempotency_key(
        self,
        project_path: str,
        idempotency_key: str,
    ) -> ObserverEvent | None:
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            return None
        for event in reversed(self._read_events(project_path)):
            if event.idempotency_key == clean_key:
                return event
        return None

    def get_state(self, project_path: str, *, project_id: str = "") -> dict[str, Any]:
        from backend.services.mapcore.binding import require_legacy
        require_legacy(project_path, "Legacy Observer state read")
        root = self.project_root(project_path)
        state = _read_json(self.state_file(str(root)))
        ledger_revision = self._last_event_sequence(str(root))
        if state and int(state.get("revision") or 0) == ledger_revision:
            return self._normalize_state(
                state,
                project_id=str(project_id or "").strip(),
                project_path=str(root),
            )
        if not state and ledger_revision == 0:
            return self._initial_state(
                project_id=str(project_id or "").strip(),
                project_path=str(root),
            )

        # A process may crash after fsync(events.jsonl) and before atomically
        # replacing every projection. Rebuild under the same inter-process
        # guard so readers never remain stuck on a stale projection.
        return self.rebuild_state(str(root), project_id=project_id)

    def rebuild_state(self, project_path: str, *, project_id: str = "") -> dict[str, Any]:
        root = self.project_root(project_path)
        with self._write_guard(str(root)):
            events = self._read_events(str(root))
            resolved_project_id = (
                str(project_id or "").strip()
                or (events[0].project_id if events else "")
            )
            state = self._initial_state(
                project_id=resolved_project_id,
                project_path=str(root),
            )
            for event in events:
                state = self._project_event(state, event)
            state = self._normalize_state(
                state,
                project_id=resolved_project_id,
                project_path=str(root),
            )
            self._write_projection_files(root, state)
        return state

    def diagnostics(self, project_path: str, *, project_id: str = "") -> dict[str, Any]:
        root = self.project_root(project_path)
        with self._write_guard(str(root)):
            events, scan = self._scan_events(str(root))
            state = _read_json(self.state_file(str(root)))
            sequences = [int(event.sequence or 0) for event in events]
            sequence_counts = Counter(sequences)
            duplicate_sequences = sorted(
                sequence for sequence, count in sequence_counts.items() if count > 1
            )
            positive_sequences = sorted({item for item in sequences if item > 0})
            ledger_revision = positive_sequences[-1] if positive_sequences else 0
            expected_sequences = set(range(1, ledger_revision + 1))
            missing_sequences = sorted(expected_sequences.difference(positive_sequences))
            invalid_sequences = sorted(item for item in sequences if item <= 0)

            event_id_counts = Counter(event.event_id for event in events)
            duplicate_event_ids = sorted(
                event_id for event_id, count in event_id_counts.items() if count > 1
            )
            idempotency_counts = Counter(
                event.idempotency_key
                for event in events
                if str(event.idempotency_key or "").strip()
            )
            duplicate_idempotency_keys = sorted(
                key for key, count in idempotency_counts.items() if count > 1
            )

            resolved_root = str(root)
            project_path_mismatches = sum(
                1
                for event in events
                if str(Path(event.project_path).expanduser().resolve()) != resolved_root
            )
            expected_project_id = str(project_id or "").strip()
            project_ids = sorted({event.project_id for event in events if event.project_id})
            project_id_mismatches = (
                sum(1 for event in events if event.project_id != expected_project_id)
                if expected_project_id
                else 0
            )

            projection_files = {
                "state": self.state_file(str(root)),
                "project_state": self.project_state_file(str(root)),
                "tasks": self.tasks_file(str(root)),
                "artifacts": self.artifacts_file(str(root)),
                "decisions": self.decisions_file(str(root)),
                "risk_reviews": self.risk_reviews_file(str(root)),
                "risk_escalations": self.risk_escalations_file(str(root)),
            }
            projection_revisions = {
                name: int(_read_json(path).get("revision") or 0)
                for name, path in projection_files.items()
            }
            projection_consistent = all(
                revision == ledger_revision
                for revision in projection_revisions.values()
            )
            state_revision = int(state.get("revision") or 0) if state else 0

            event_type_counts = Counter(event.event_type for event in events)
            source_counts = Counter(event.source for event in events)
            ingress_coverage = {
                "gateway": any(key.startswith("gateway.") for key in event_type_counts),
                "binding": any(
                    key.startswith("binding.")
                    or key.startswith("gateway.binding.")
                    for key in event_type_counts
                ),
                "task": any(key.startswith("task.") for key in event_type_counts),
                "execution_session": any(
                    key.startswith("execution.session.") for key in event_type_counts
                ),
                "execution_step": any(
                    key.startswith("execution.step.") for key in event_type_counts
                ),
                "runtime": any(
                    key.startswith("runtime.") for key in event_type_counts
                ),
            }

            ledger_valid = not any(
                (
                    scan.get("invalid_lines"),
                    duplicate_sequences,
                    missing_sequences,
                    invalid_sequences,
                    duplicate_event_ids,
                    duplicate_idempotency_keys,
                    project_path_mismatches,
                    project_id_mismatches,
                )
            )
            status = "healthy" if ledger_valid and projection_consistent else "degraded"
            return {
                "schema": "syrbiogpt.observer.diagnostics.v1",
                "status": status,
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "project_id": expected_project_id or (project_ids[0] if len(project_ids) == 1 else ""),
                "project_path": resolved_root,
                "ledger": {
                    **scan,
                    "valid_events": len(events),
                    "first_sequence": positive_sequences[0] if positive_sequences else 0,
                    "last_sequence": ledger_revision,
                    "duplicate_sequences": duplicate_sequences,
                    "missing_sequences": missing_sequences,
                    "invalid_sequences": invalid_sequences,
                    "duplicate_event_ids": duplicate_event_ids,
                    "duplicate_idempotency_keys": duplicate_idempotency_keys,
                    "project_ids": project_ids,
                    "project_id_mismatches": project_id_mismatches,
                    "project_path_mismatches": project_path_mismatches,
                    "valid": ledger_valid,
                },
                "projection": {
                    "state_revision": state_revision,
                    "ledger_revision": ledger_revision,
                    "file_revisions": projection_revisions,
                    "consistent": projection_consistent,
                    "repair_recommended": ledger_valid and not projection_consistent,
                },
                "ingress_coverage": ingress_coverage,
                "event_type_counts": dict(sorted(event_type_counts.items())),
                "source_counts": dict(sorted(source_counts.items())),
                "recoverable": ledger_valid,
                "automatic_dispatch": False,
            }

    def recovery_drill(
        self,
        project_path: str,
        *,
        project_id: str = "",
        repair_projection: bool = False,
    ) -> dict[str, Any]:
        before = self.diagnostics(project_path, project_id=project_id)
        if not bool((before.get("ledger") or {}).get("valid")):
            return {
                "schema": "syrbiogpt.observer.recovery-drill.v1",
                "status": "blocked",
                "recoverable": False,
                "repaired": False,
                "reason": "Ledger integrity checks failed; automatic projection repair is unsafe.",
                "before": before,
                "after": before,
                "automatic_dispatch": False,
            }

        root = self.project_root(project_path)
        with self._write_guard(str(root)):
            events = self._read_events(str(root))
            resolved_project_id = (
                str(project_id or "").strip()
                or (events[0].project_id if events else "")
            )
            replayed = self._initial_state(
                project_id=resolved_project_id,
                project_path=str(root),
            )
            for event in events:
                replayed = self._project_event(replayed, event)
            replayed = self._normalize_state(
                replayed,
                project_id=resolved_project_id,
                project_path=str(root),
            )
            current = _read_json(self.state_file(str(root)))
            projection_matches = bool(current) and current == replayed
            projection_consistent = bool(
                (before.get("projection") or {}).get("consistent")
            )
            repair_needed = not projection_matches or not projection_consistent
            repaired = bool(repair_projection and repair_needed)
            if repaired:
                self._write_projection_files(root, replayed)

        after = self.diagnostics(project_path, project_id=resolved_project_id)
        return {
            "schema": "syrbiogpt.observer.recovery-drill.v1",
            "status": (
                "repaired"
                if repaired
                else ("repair_available" if repair_needed else "passed")
            ),
            "recoverable": True,
            "repaired": repaired,
            "projection_matches": (projection_matches and projection_consistent) or repaired,
            "replayed_revision": int(replayed.get("revision") or 0),
            "before": before,
            "after": after,
            "automatic_dispatch": False,
        }
