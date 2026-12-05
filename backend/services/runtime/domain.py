from __future__ import annotations

from datetime import datetime, timezone

RUNTIME_STATUSES = {
    "starting",
    "running",
    "degraded",
    "stopping",
    "stopped",
    "failed",
    "orphaned",
}

RUNTIME_TRANSITIONS = {
    "starting": {"running", "degraded", "stopping", "failed", "orphaned"},
    "running": {"degraded", "stopping", "failed", "orphaned"},
    "degraded": {"running", "stopping", "failed", "orphaned"},
    "stopping": {"stopped", "failed", "orphaned"},
    "failed": {"stopping", "stopped", "orphaned"},
    "orphaned": {"stopping", "stopped"},
    "stopped": set(),
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class RuntimeNotFoundError(KeyError):
    def __init__(self, runtime_id: str) -> None:
        self.runtime_id = str(runtime_id)
        super().__init__(f"Runtime not found: {self.runtime_id}")


class RuntimeVersionConflictError(RuntimeError):
    def __init__(self, *, runtime_id: str, expected_version: int, actual_version: int) -> None:
        self.runtime_id = str(runtime_id)
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            f"Runtime version conflict for {self.runtime_id}: "
            f"expected {self.expected_version}, current {self.actual_version}"
        )


class RuntimeTransitionError(RuntimeError):
    def __init__(self, *, runtime_id: str, current_status: str, target_status: str) -> None:
        self.runtime_id = str(runtime_id)
        self.current_status = str(current_status)
        self.target_status = str(target_status)
        super().__init__(
            f"Runtime {self.runtime_id} cannot transition from "
            f"{self.current_status} to {self.target_status}"
        )


class RuntimeIdempotencyConflictError(RuntimeError):
    pass
