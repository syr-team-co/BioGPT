from __future__ import annotations

from datetime import datetime, timezone

SESSION_TYPES = {"project", "specialist", "chat"}
SESSION_STATUSES = {
    "active",
    "suspended",
    "awaiting_confirmation",
    "recovering",
    "completed",
    "failed",
    "closed",
}

SESSION_TRANSITIONS = {
    "active": {
        "suspended",
        "awaiting_confirmation",
        "completed",
        "failed",
        "closed",
    },
    "suspended": {"active", "awaiting_confirmation", "recovering", "failed", "closed"},
    "awaiting_confirmation": {"active", "suspended", "recovering", "closed"},
    "recovering": {"active", "suspended", "completed", "failed", "closed"},
    "failed": {"active", "suspended", "awaiting_confirmation", "recovering", "closed"},
    "completed": {"closed"},
    "closed": set(),
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class SessionNotFoundError(KeyError):
    def __init__(self, session_id: str) -> None:
        self.session_id = str(session_id)
        super().__init__(f"Session not found: {self.session_id}")


class SessionVersionConflictError(RuntimeError):
    def __init__(self, *, session_id: str, expected_version: int, actual_version: int) -> None:
        self.session_id = str(session_id)
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            f"Session version conflict for {self.session_id}: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


class SessionTransitionError(RuntimeError):
    def __init__(self, *, session_id: str, current_status: str, target_status: str) -> None:
        self.session_id = str(session_id)
        self.current_status = str(current_status)
        self.target_status = str(target_status)
        super().__init__(
            f"Session {self.session_id} cannot transition from "
            f"{self.current_status} to {self.target_status}"
        )


class SessionAuthorizationError(ValueError):
    pass


class SessionIdempotencyConflictError(RuntimeError):
    pass
