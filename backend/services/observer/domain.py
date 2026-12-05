from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Any

TASK_STATUSES = {
    "proposed",
    "awaiting_confirmation",
    "ready",
    "queued",
    "running",
    "succeeded",
    "failed",
    "cancelled",
    "blocked",
}

TERMINAL_TASK_STATUSES = {"succeeded", "failed", "cancelled"}

PROJECT_MAP_MILESTONE_STATUSES = {
    "pending",
    "in_progress",
    "awaiting_user_acceptance",
    "completed",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class ObserverEvent:
    """One immutable fact recorded in a project's Observer ledger."""

    event_id: str
    event_type: str
    project_id: str
    project_path: str
    source: str
    subject_type: str
    subject_id: str
    occurred_at: str
    payload: dict[str, Any]
    sequence: int = 0
    session_id: str | None = None
    conversation_id: str | None = None
    correlation_id: str | None = None
    causation_id: str | None = None
    severity: str = "info"
    idempotency_key: str | None = None
    schema_version: int = 2

    def __post_init__(self) -> None:
        required = {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "project_id": self.project_id,
            "project_path": self.project_path,
            "source": self.source,
            "subject_type": self.subject_type,
            "subject_id": self.subject_id,
            "occurred_at": self.occurred_at,
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            raise ValueError(
                f"ObserverEvent missing required field(s): {', '.join(missing)}"
            )
        if not isinstance(self.payload, dict):
            raise ValueError("ObserverEvent payload must be an object")
        if self.severity not in {"debug", "info", "warning", "error", "critical"}:
            raise ValueError(f"Unsupported ObserverEvent severity: {self.severity}")
        object.__setattr__(self, "payload", dict(self.payload))

    @classmethod
    def create(
        cls,
        *,
        event_type: str,
        project_id: str,
        project_path: str,
        source: str,
        subject_type: str,
        subject_id: str,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        severity: str = "info",
        idempotency_key: str | None = None,
    ) -> "ObserverEvent":
        return cls(
            event_id=f"obs_{uuid.uuid4().hex}",
            event_type=str(event_type or "").strip(),
            project_id=str(project_id or "").strip(),
            project_path=str(project_path or "").strip(),
            source=str(source or "").strip(),
            subject_type=str(subject_type or "").strip(),
            subject_id=str(subject_id or "").strip(),
            occurred_at=utc_now_iso(),
            payload=dict(payload or {}),
            session_id=str(session_id or "").strip() or None,
            conversation_id=str(conversation_id or "").strip() or None,
            correlation_id=str(correlation_id or "").strip() or None,
            causation_id=str(causation_id or "").strip() or None,
            severity=str(severity or "info").strip().lower() or "info",
            idempotency_key=str(idempotency_key or "").strip() or None,
        )

    def with_sequence(self, sequence: int) -> "ObserverEvent":
        return replace(self, sequence=max(1, int(sequence)))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ObserverEvent":
        return cls(
            event_id=str(payload.get("event_id") or "").strip(),
            event_type=str(payload.get("event_type") or "").strip(),
            project_id=str(payload.get("project_id") or "").strip(),
            project_path=str(payload.get("project_path") or "").strip(),
            source=str(payload.get("source") or "").strip(),
            subject_type=str(payload.get("subject_type") or "").strip(),
            subject_id=str(payload.get("subject_id") or "").strip(),
            occurred_at=str(payload.get("occurred_at") or "").strip(),
            payload=dict(payload.get("payload") or {}),
            sequence=int(payload.get("sequence") or 0),
            session_id=str(payload.get("session_id") or "").strip() or None,
            conversation_id=(
                str(payload.get("conversation_id") or "").strip() or None
            ),
            correlation_id=str(payload.get("correlation_id") or "").strip() or None,
            causation_id=str(payload.get("causation_id") or "").strip() or None,
            severity=str(payload.get("severity") or "info").strip().lower() or "info",
            idempotency_key=(
                str(payload.get("idempotency_key") or "").strip() or None
            ),
            schema_version=int(payload.get("schema_version") or 1),
        )
