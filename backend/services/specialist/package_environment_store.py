from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from backend.services.specialist.domain import SpecialistConflictError, utc_now_iso
from backend.services.specialist.instance_registry_service import (
    INSTANCE_ID_PATTERN,
    _project_root,
)
from backend.services.specialist.package_domain import (
    PackageEnvironmentVersion,
    PackageLockEntry,
    PackageManifest,
)

ENVIRONMENT_ID_PATTERN = re.compile(r"^env_[a-f0-9]{20}$")
_WRITE_LOCK = threading.RLock()


def _canonical_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _digest(payload: Any) -> str:
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


class SpecialistPackageEnvironmentStore:
    """Project-owned immutable package environments and mutable bindings."""

    @staticmethod
    def root(project_path: str | os.PathLike[str]) -> Path:
        return _project_root(project_path) / ".biolab" / "specialists" / "package_system"

    @classmethod
    def instance_root(cls, project_path: str, instance_id: str) -> Path:
        clean_id = str(instance_id or "").strip().lower()
        if not INSTANCE_ID_PATTERN.fullmatch(clean_id):
            raise ValueError(f"Invalid Specialist instance ID: {instance_id}")
        return cls.root(project_path) / "instances" / clean_id

    @classmethod
    def environment_root(cls, project_path: str, environment_id: str) -> Path:
        clean_id = str(environment_id or "").strip().lower()
        if not ENVIRONMENT_ID_PATTERN.fullmatch(clean_id):
            raise ValueError(f"Invalid package environment ID: {environment_id}")
        return cls.root(project_path) / "environments" / clean_id

    def get_manifest(self, *, project_path: str, instance_id: str) -> PackageManifest | None:
        payload = _read_json(self.instance_root(project_path, instance_id) / "package-manifest.json")
        if not payload:
            return None
        manifest = PackageManifest.from_dict(payload)
        if manifest.instance_id != str(instance_id).strip().lower():
            raise ValueError("Package manifest does not belong to this instance")
        return manifest

    def save_manifest(
        self,
        *,
        project_path: str,
        manifest: PackageManifest,
        expected_revision: int,
    ) -> PackageManifest:
        with _WRITE_LOCK:
            current = self.get_manifest(
                project_path=project_path, instance_id=manifest.instance_id
            )
            actual_revision = current.revision if current is not None else 0
            if actual_revision != int(expected_revision):
                raise SpecialistConflictError(
                    f"Package manifest revision changed from {expected_revision} to {actual_revision}"
                )
            if manifest.revision != actual_revision + 1:
                raise ValueError("Package manifest revision must increment by one")
            _write_json(
                self.instance_root(project_path, manifest.instance_id)
                / "package-manifest.json",
                manifest.to_dict(),
            )
            return manifest

    def create_environment(
        self,
        *,
        project_path: str,
        instance_id: str,
        profile_id: str,
        manifest: PackageManifest,
        lock_entries: tuple[PackageLockEntry, ...],
        parent_environment_version_id: str | None,
        image_ref: str | None,
        created_by: str,
        reason: str | None,
    ) -> PackageEnvironmentVersion:
        manifest_payload = manifest.to_dict()
        lock_payload = {
            "schema": "syrbiogpt.specialist.package-lock.v1",
            "instance_id": instance_id,
            "profile_id": profile_id,
            "manifest_revision": manifest.revision,
            "packages": [item.to_dict() for item in lock_entries],
        }
        manifest_digest = _digest(manifest_payload)
        lock_digest = _digest(lock_payload)
        identity = {
            "instance_id": instance_id,
            "profile_id": profile_id,
            "parent_environment_version_id": parent_environment_version_id,
            "image_ref": image_ref,
            "manifest_digest": manifest_digest,
            "lock_digest": lock_digest,
        }
        environment_id = f"env_{_digest(identity)[:20]}"
        environment = PackageEnvironmentVersion(
            environment_version_id=environment_id,
            instance_id=instance_id,
            profile_id=profile_id,
            manifest_revision=manifest.revision,
            parent_environment_version_id=parent_environment_version_id,
            image_ref=image_ref,
            manifest_digest=manifest_digest,
            lock_digest=lock_digest,
            created_at=utc_now_iso(),
            created_by=created_by,
            reason=reason,
        )
        target = self.environment_root(project_path, environment_id)
        with _WRITE_LOCK:
            existing = self.get_environment(
                project_path=project_path, environment_id=environment_id
            )
            if existing is not None:
                return existing
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            temporary.mkdir(parents=False, exist_ok=False)
            try:
                _write_json(temporary / "environment.json", environment.to_dict())
                _write_json(temporary / "package-manifest.json", manifest_payload)
                _write_json(temporary / "package-lock.json", lock_payload)
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary, ignore_errors=True)
        return environment

    def get_environment(
        self, *, project_path: str, environment_id: str
    ) -> PackageEnvironmentVersion | None:
        root = self.environment_root(project_path, environment_id)
        payload = _read_json(root / "environment.json")
        if not payload:
            return None
        environment = PackageEnvironmentVersion.from_dict(payload)
        if environment.environment_version_id != str(environment_id).strip().lower():
            raise ValueError("Package environment identity mismatch")
        manifest_payload = _read_json(root / "package-manifest.json")
        lock_payload = _read_json(root / "package-lock.json")
        if not manifest_payload or _digest(manifest_payload) != environment.manifest_digest:
            raise ValueError("Package environment Manifest digest mismatch")
        if not lock_payload or _digest(lock_payload) != environment.lock_digest:
            raise ValueError("Package environment Lock digest mismatch")
        identity = {
            "instance_id": environment.instance_id,
            "profile_id": environment.profile_id,
            "parent_environment_version_id": environment.parent_environment_version_id,
            "image_ref": environment.image_ref,
            "manifest_digest": environment.manifest_digest,
            "lock_digest": environment.lock_digest,
        }
        if f"env_{_digest(identity)[:20]}" != environment.environment_version_id:
            raise ValueError("Package environment content-addressed ID mismatch")
        return environment

    def get_lock(self, *, project_path: str, environment_id: str) -> list[dict[str, Any]]:
        payload = _read_json(
            self.environment_root(project_path, environment_id) / "package-lock.json"
        )
        return [row for row in payload.get("packages") or [] if isinstance(row, dict)]

    def list_environments(
        self, *, project_path: str, instance_id: str
    ) -> list[PackageEnvironmentVersion]:
        environments_root = self.root(project_path) / "environments"
        if not environments_root.is_dir():
            return []
        records: list[PackageEnvironmentVersion] = []
        for child in environments_root.iterdir():
            if not child.is_dir() or not ENVIRONMENT_ID_PATTERN.fullmatch(child.name):
                continue
            record = self.get_environment(
                project_path=project_path, environment_id=child.name
            )
            if record is not None and record.instance_id == instance_id:
                records.append(record)
        records.sort(key=lambda item: (item.created_at, item.environment_version_id), reverse=True)
        return records

    def append_binding_history(
        self,
        *,
        project_path: str,
        instance_id: str,
        environment_version_id: str,
        previous_environment_version_id: str | None,
        binding_version: int,
        action: str,
        actor_id: str,
    ) -> None:
        history_path = self.instance_root(project_path, instance_id) / "binding-history.json"
        with _WRITE_LOCK:
            payload = _read_json(history_path)
            events = [row for row in payload.get("events") or [] if isinstance(row, dict)]
            events.append(
                {
                    "environment_version_id": environment_version_id,
                    "previous_environment_version_id": previous_environment_version_id,
                    "binding_version": binding_version,
                    "action": action,
                    "actor_id": actor_id,
                    "occurred_at": utc_now_iso(),
                }
            )
            _write_json(
                history_path,
                {
                    "schema": "syrbiogpt.specialist.environment-bindings.v1",
                    "instance_id": instance_id,
                    "events": events[-500:],
                },
            )

    def list_binding_history(
        self, *, project_path: str, instance_id: str
    ) -> list[dict[str, Any]]:
        payload = _read_json(
            self.instance_root(project_path, instance_id) / "binding-history.json"
        )
        return [row for row in payload.get("events") or [] if isinstance(row, dict)]
