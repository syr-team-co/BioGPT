from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class MessageEnvelope:
    """Transport-neutral message accepted by the application Gateway."""

    message_id: str
    source: str
    message_type: str
    project_id: str
    project_path: str
    channel_id: str
    conversation_id: str
    actor_id: str
    payload: dict[str, Any]
    created_at: str
    correlation_id: str | None = None
    causation_id: str | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        required = {
            "message_id": self.message_id,
            "source": self.source,
            "message_type": self.message_type,
            "project_id": self.project_id,
            "project_path": self.project_path,
            "channel_id": self.channel_id,
            "conversation_id": self.conversation_id,
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            raise ValueError(f"MessageEnvelope missing required field(s): {', '.join(missing)}")
        if not isinstance(self.payload, dict):
            raise ValueError("MessageEnvelope payload must be an object")
        object.__setattr__(self, "payload", dict(self.payload))

    @classmethod
    def create(
        cls,
        *,
        source: str,
        message_type: str,
        project_id: str,
        project_path: str,
        channel_id: str,
        conversation_id: str,
        payload: dict[str, Any],
        actor_id: str = "user",
        correlation_id: str | None = None,
        causation_id: str | None = None,
    ) -> "MessageEnvelope":
        return cls(
            message_id=f"msg_{uuid.uuid4().hex}",
            source=str(source or "").strip(),
            message_type=str(message_type or "").strip(),
            project_id=str(project_id or "").strip(),
            project_path=str(project_path or "").strip(),
            channel_id=str(channel_id or "").strip(),
            conversation_id=str(conversation_id or "").strip(),
            actor_id=str(actor_id or "user").strip() or "user",
            payload=dict(payload or {}),
            created_at=utc_now_iso(),
            correlation_id=str(correlation_id or "").strip() or None,
            causation_id=str(causation_id or "").strip() or None,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "MessageEnvelope":
        return cls(
            message_id=str(payload.get("message_id") or "").strip(),
            source=str(payload.get("source") or "").strip(),
            message_type=str(payload.get("message_type") or "").strip(),
            project_id=str(payload.get("project_id") or "").strip(),
            project_path=str(payload.get("project_path") or "").strip(),
            channel_id=str(payload.get("channel_id") or "").strip(),
            conversation_id=str(payload.get("conversation_id") or "").strip(),
            actor_id=str(payload.get("actor_id") or "user").strip() or "user",
            payload=dict(payload.get("payload") or {}),
            created_at=str(payload.get("created_at") or "").strip() or utc_now_iso(),
            correlation_id=str(payload.get("correlation_id") or "").strip() or None,
            causation_id=str(payload.get("causation_id") or "").strip() or None,
            schema_version=int(payload.get("schema_version") or 1),
        )


@dataclass(frozen=True)
class BindingDecision:
    """Auditable result of resolving one message to one logical runtime."""

    decision_id: str
    message_id: str
    project_id: str
    project_path: str
    channel_id: str
    conversation_id: str
    session_id: str
    binding_source: str
    decision_reason: str
    resolution_status: str
    created_at: str
    roster_entry_id: str | None = None
    specialist_profile_id: str | None = None
    specialist_instance_id: str | None = None
    worker_id: int | None = None
    worker_name: str | None = None
    worker_type: str | None = None
    binding_id: str | None = None
    binding_version: int = 1
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.resolution_status not in {"resolved", "legacy_compatibility"}:
            raise ValueError(
                f"Unsupported BindingDecision status: {self.resolution_status}"
            )
        if self.resolution_status == "resolved" and not self.specialist_instance_id:
            raise ValueError("Resolved BindingDecision requires specialist_instance_id")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
