from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PACKAGE_TYPES = {"python", "r", "system"}


def _text(value: Any) -> str:
    return str(value or "").strip()


@dataclass(frozen=True)
class PackageRequirement:
    package_name: str
    package_type: str = "python"
    version_spec: str = "*"
    source: str = "manifest"

    def __post_init__(self) -> None:
        if not self.package_name:
            raise ValueError("package_name is required")
        if self.package_type not in PACKAGE_TYPES:
            raise ValueError(f"Unsupported package_type: {self.package_type}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_name": self.package_name,
            "package_type": self.package_type,
            "version_spec": self.version_spec,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PackageRequirement":
        return cls(
            package_name=_text(payload.get("package_name") or payload.get("name")).lower(),
            package_type=_text(
                payload.get("package_type") or payload.get("language") or "python"
            ).lower(),
            version_spec=_text(
                payload.get("version_spec") or payload.get("version") or "*"
            )
            or "*",
            source=_text(payload.get("source") or "manifest") or "manifest",
        )


@dataclass(frozen=True)
class PackageLockEntry:
    package_name: str
    package_type: str
    version: str
    requested: str = "*"
    source: str = "runtime-observed"

    def __post_init__(self) -> None:
        if not self.package_name or not self.version:
            raise ValueError("Locked packages require package_name and exact version")
        if self.package_type not in PACKAGE_TYPES:
            raise ValueError(f"Unsupported package_type: {self.package_type}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_name": self.package_name,
            "package_type": self.package_type,
            "version": self.version,
            "requested": self.requested,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PackageLockEntry":
        return cls(
            package_name=_text(payload.get("package_name") or payload.get("name")).lower(),
            package_type=_text(
                payload.get("package_type") or payload.get("language") or "python"
            ).lower(),
            version=_text(payload.get("version")),
            requested=_text(payload.get("requested") or "*") or "*",
            source=_text(payload.get("source") or "runtime-observed")
            or "runtime-observed",
        )


@dataclass(frozen=True)
class PackageManifest:
    instance_id: str
    profile_id: str
    revision: int
    requirements: tuple[PackageRequirement, ...]
    updated_at: str | None = None
    updated_by: str | None = None
    schema: str = "syrbiogpt.specialist.package-manifest.v1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "instance_id": self.instance_id,
            "profile_id": self.profile_id,
            "revision": self.revision,
            "requirements": [item.to_dict() for item in self.requirements],
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PackageManifest":
        requirements = tuple(
            PackageRequirement.from_dict(row)
            for row in payload.get("requirements") or []
            if isinstance(row, dict)
        )
        return cls(
            instance_id=_text(payload.get("instance_id")).lower(),
            profile_id=_text(payload.get("profile_id")),
            revision=max(0, int(payload.get("revision") or 0)),
            requirements=requirements,
            updated_at=_text(payload.get("updated_at")) or None,
            updated_by=_text(payload.get("updated_by")) or None,
            schema=_text(payload.get("schema"))
            or "syrbiogpt.specialist.package-manifest.v1",
        )


@dataclass(frozen=True)
class PackageEnvironmentVersion:
    environment_version_id: str
    instance_id: str
    profile_id: str
    manifest_revision: int
    parent_environment_version_id: str | None
    image_ref: str | None
    manifest_digest: str
    lock_digest: str
    created_at: str
    created_by: str
    reason: str | None = None
    schema: str = "syrbiogpt.specialist.package-environment.v1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "environment_version_id": self.environment_version_id,
            "instance_id": self.instance_id,
            "profile_id": self.profile_id,
            "manifest_revision": self.manifest_revision,
            "parent_environment_version_id": self.parent_environment_version_id,
            "image_ref": self.image_ref,
            "manifest_digest": self.manifest_digest,
            "lock_digest": self.lock_digest,
            "created_at": self.created_at,
            "created_by": self.created_by,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PackageEnvironmentVersion":
        return cls(
            environment_version_id=_text(payload.get("environment_version_id")).lower(),
            instance_id=_text(payload.get("instance_id")).lower(),
            profile_id=_text(payload.get("profile_id")),
            manifest_revision=max(0, int(payload.get("manifest_revision") or 0)),
            parent_environment_version_id=(
                _text(payload.get("parent_environment_version_id")).lower() or None
            ),
            image_ref=_text(payload.get("image_ref")) or None,
            manifest_digest=_text(payload.get("manifest_digest")).lower(),
            lock_digest=_text(payload.get("lock_digest")).lower(),
            created_at=_text(payload.get("created_at")),
            created_by=_text(payload.get("created_by") or "system") or "system",
            reason=_text(payload.get("reason")) or None,
            schema=_text(payload.get("schema"))
            or "syrbiogpt.specialist.package-environment.v1",
        )
