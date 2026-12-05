from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

SPECIALIST_INSTANCE_STATES = {"created", "starting", "running", "stopped", "error"}


class SpecialistConflictError(RuntimeError):
    """A stale optimistic write attempted to replace newer Specialist state."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class SpecialistProfile:
    """Reusable capability template independent from a project runtime."""

    profile_id: str
    name: str
    specialist_type: str
    persona_prompt: str
    legacy_worker_id: int | None = None
    environment_version_id: str | None = None
    source_kind: str = "legacy_worker"
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProjectSpecialistInstance:
    """Stable, project-owned identity for one isolated Specialist runtime."""

    instance_id: str
    profile_id: str
    project_path: str
    workspace_path: str
    container_name: str
    specialist_name: str
    specialist_type: str
    persona_prompt: str
    roster_entry_id: str | None = None
    legacy_worker_id: int | None = None
    # Legacy launch-compatible Docker image reference.  New package lifecycle
    # code binds this to the image carried by package_environment_version_id.
    environment_version_id: str | None = None
    package_environment_version_id: str | None = None
    environment_binding_version: int = 0
    status: str = "created"
    container_id: str | None = None
    last_error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_started_at: str | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.status not in SPECIALIST_INSTANCE_STATES:
            raise ValueError(f"Unsupported Specialist instance status: {self.status}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ProjectSpecialistInstance":
        return cls(
            instance_id=str(payload.get("instance_id") or "").strip(),
            profile_id=str(payload.get("profile_id") or "").strip(),
            project_path=str(payload.get("project_path") or "").strip(),
            workspace_path=str(payload.get("workspace_path") or "").strip(),
            container_name=str(payload.get("container_name") or "").strip(),
            specialist_name=str(payload.get("specialist_name") or "").strip(),
            specialist_type=str(payload.get("specialist_type") or "").strip(),
            persona_prompt=str(payload.get("persona_prompt") or "").strip(),
            roster_entry_id=(str(payload.get("roster_entry_id") or "").strip() or None),
            legacy_worker_id=(int(payload["legacy_worker_id"]) if payload.get("legacy_worker_id") else None),
            environment_version_id=(str(payload.get("environment_version_id") or "").strip() or None),
            package_environment_version_id=(
                str(payload.get("package_environment_version_id") or "").strip() or None
            ),
            environment_binding_version=max(
                0, int(payload.get("environment_binding_version") or 0)
            ),
            status=str(payload.get("status") or "created").strip().lower(),
            container_id=(str(payload.get("container_id") or "").strip() or None),
            last_error=(str(payload.get("last_error") or "").strip() or None),
            created_at=(str(payload.get("created_at") or "").strip() or None),
            updated_at=(str(payload.get("updated_at") or "").strip() or None),
            last_started_at=(str(payload.get("last_started_at") or "").strip() or None),
            schema_version=int(payload.get("schema_version") or 1),
        )


@dataclass(frozen=True)
class SpecialistInstancePackage:
    """One package observed inside a project-owned Specialist runtime."""

    package_name: str
    package_type: str
    version_installed: str | None = None
    source: str = "runtime"
    usage_count: int = 1
    first_seen_at: str | None = None
    last_seen_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SpecialistInstancePackage":
        return cls(
            package_name=str(payload.get("package_name") or "").strip().lower(),
            package_type=str(payload.get("package_type") or "python").strip().lower(),
            version_installed=(
                str(payload.get("version_installed") or "").strip() or None
            ),
            source=str(payload.get("source") or "runtime").strip() or "runtime",
            usage_count=max(1, int(payload.get("usage_count") or 1)),
            first_seen_at=(str(payload.get("first_seen_at") or "").strip() or None),
            last_seen_at=(str(payload.get("last_seen_at") or "").strip() or None),
        )
