from __future__ import annotations

import json
import os
import re
import threading
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from backend.services.specialist.domain import (
    ProjectSpecialistInstance,
    SpecialistConflictError,
    SpecialistProfile,
    utc_now_iso,
)

INSTANCE_ID_PATTERN = re.compile(r"^spi_[a-f0-9]{12,32}$")
_WRITE_LOCK = threading.RLock()
_UNSET = object()


def _project_root(project_path: str | os.PathLike[str]) -> Path:
    raw = str(project_path or "").strip()
    if not raw:
        raise ValueError("project_path is required")
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Project directory does not exist: {root}")
    return root


def _validated_instance_id(instance_id: str) -> str:
    value = str(instance_id or "").strip().lower()
    if not INSTANCE_ID_PATTERN.fullmatch(value):
        raise ValueError(f"Invalid Specialist instance ID: {instance_id}")
    return value


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp_path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


class ProjectSpecialistInstanceRegistry:
    """Project-scoped persistence for stable Specialist runtime identities."""

    @staticmethod
    def instances_root(project_path: str | os.PathLike[str]) -> Path:
        return _project_root(project_path) / ".biolab" / "specialists" / "instances"

    @classmethod
    def instance_dir(cls, project_path: str | os.PathLike[str], instance_id: str) -> Path:
        return cls.instances_root(project_path) / _validated_instance_id(instance_id)

    @classmethod
    def instance_file(cls, project_path: str | os.PathLike[str], instance_id: str) -> Path:
        return cls.instance_dir(project_path, instance_id) / "instance.json"

    @classmethod
    def workspace_dir(cls, project_path: str | os.PathLike[str], instance_id: str) -> Path:
        return cls.instance_dir(project_path, instance_id) / "workspace"

    @staticmethod
    def _new_instance_id() -> str:
        return f"spi_{uuid.uuid4().hex[:16]}"

    def create_instance(
        self,
        *,
        project_path: str,
        profile: SpecialistProfile,
        specialist_name: str | None = None,
        roster_entry_id: str | None = None,
    ) -> ProjectSpecialistInstance:
        root = _project_root(project_path)
        instances_root = self.instances_root(root)
        instances_root.mkdir(parents=True, exist_ok=True)

        with _WRITE_LOCK:
            instance_id = self._new_instance_id()
            while (instances_root / instance_id).exists():
                instance_id = self._new_instance_id()
            workspace = self.workspace_dir(root, instance_id)
            workspace.mkdir(parents=True, exist_ok=False)
            now = utc_now_iso()
            instance = ProjectSpecialistInstance(
                instance_id=instance_id,
                profile_id=profile.profile_id,
                project_path=str(root),
                workspace_path=str(workspace),
                container_name=f"specialist_{instance_id}",
                specialist_name=str(specialist_name or profile.name).strip() or profile.name,
                specialist_type=profile.specialist_type,
                persona_prompt=profile.persona_prompt,
                roster_entry_id=str(roster_entry_id or "").strip() or None,
                legacy_worker_id=profile.legacy_worker_id,
                environment_version_id=profile.environment_version_id,
                status="created",
                created_at=now,
                updated_at=now,
            )
            _write_json_atomic(self.instance_file(root, instance_id), instance.to_dict())
            return instance

    def find_instance_for_binding(
        self,
        *,
        project_path: str,
        profile_id: str,
        roster_entry_id: str | None,
    ) -> ProjectSpecialistInstance | None:
        target_profile_id = str(profile_id or "").strip()
        target_roster_entry_id = str(roster_entry_id or "").strip() or None
        for instance in self.list_instances(project_path=project_path):
            if instance.profile_id != target_profile_id:
                continue
            if instance.roster_entry_id == target_roster_entry_id:
                return instance
        return None

    def get_instance(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance | None:
        root = _project_root(project_path)
        path = self.instance_file(root, instance_id)
        if not path.is_file():
            return None
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
            if not isinstance(payload, dict):
                return None
            instance = ProjectSpecialistInstance.from_dict(payload)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None
        if Path(instance.project_path).resolve() != root:
            return None
        safe_instance_id = _validated_instance_id(instance_id)
        if instance.instance_id != safe_instance_id:
            return None
        if Path(instance.workspace_path).resolve() != self.workspace_dir(root, safe_instance_id).resolve():
            return None
        if instance.container_name != f"specialist_{safe_instance_id}":
            return None
        return instance

    def list_instances(self, *, project_path: str) -> list[ProjectSpecialistInstance]:
        root = _project_root(project_path)
        instances_root = self.instances_root(root)
        if not instances_root.is_dir():
            return []
        records: list[ProjectSpecialistInstance] = []
        for child in instances_root.iterdir():
            if not child.is_dir() or not INSTANCE_ID_PATTERN.fullmatch(child.name):
                continue
            record = self.get_instance(project_path=str(root), instance_id=child.name)
            if record is not None:
                records.append(record)
        records.sort(key=lambda item: (item.created_at or "", item.instance_id), reverse=True)
        return records

    def update_runtime_state(
        self,
        *,
        project_path: str,
        instance_id: str,
        status: str,
        container_id: str | None | object = _UNSET,
        last_error: str | None | object = _UNSET,
        mark_started: bool = False,
    ) -> ProjectSpecialistInstance:
        with _WRITE_LOCK:
            current = self.get_instance(project_path=project_path, instance_id=instance_id)
            if current is None:
                raise KeyError(f"Specialist instance not found: {instance_id}")
            changes: dict[str, Any] = {
                "status": str(status or "").strip().lower(),
                "updated_at": utc_now_iso(),
            }
            if container_id is not _UNSET:
                changes["container_id"] = str(container_id or "").strip() or None
            if last_error is not _UNSET:
                changes["last_error"] = str(last_error or "").strip() or None
            if mark_started:
                changes["last_started_at"] = utc_now_iso()
            updated = replace(current, **changes)
            _write_json_atomic(
                self.instance_file(project_path, instance_id),
                updated.to_dict(),
            )
            return updated

    def update_environment_version(
        self,
        *,
        project_path: str,
        instance_id: str,
        environment_version_id: str,
    ) -> ProjectSpecialistInstance:
        clean_version_id = str(environment_version_id or "").strip()
        if not clean_version_id:
            raise ValueError("environment_version_id is required")
        with _WRITE_LOCK:
            current = self.get_instance(
                project_path=project_path,
                instance_id=instance_id,
            )
            if current is None:
                raise KeyError(f"Specialist instance not found: {instance_id}")
            updated = replace(
                current,
                environment_version_id=clean_version_id,
                updated_at=utc_now_iso(),
            )
            _write_json_atomic(
                self.instance_file(project_path, instance_id),
                updated.to_dict(),
            )
            return updated

    def update_profile_snapshot(
        self,
        *,
        project_path: str,
        instance_id: str,
        profile: SpecialistProfile,
    ) -> ProjectSpecialistInstance:
        """Refresh Profile-owned metadata without replacing project identity."""
        with _WRITE_LOCK:
            current = self.get_instance(
                project_path=project_path,
                instance_id=instance_id,
            )
            if current is None:
                raise KeyError(f"Specialist instance not found: {instance_id}")
            if current.profile_id != profile.profile_id:
                raise ValueError("Specialist Profile does not match the project instance")
            updated = replace(
                current,
                specialist_type=profile.specialist_type,
                persona_prompt=profile.persona_prompt,
                updated_at=utc_now_iso(),
            )
            _write_json_atomic(
                self.instance_file(project_path, instance_id),
                updated.to_dict(),
            )
            return updated

    def rebind_profile(
        self,
        *,
        project_path: str,
        instance_id: str,
        profile: SpecialistProfile,
        environment_version_id: str | None = None,
    ) -> ProjectSpecialistInstance:
        """Bind an existing project workspace/runtime identity to a new reusable Profile."""
        with _WRITE_LOCK:
            current = self.get_instance(
                project_path=project_path,
                instance_id=instance_id,
            )
            if current is None:
                raise KeyError(f"Specialist instance not found: {instance_id}")
            updated = replace(
                current,
                profile_id=profile.profile_id,
                specialist_name=profile.name,
                specialist_type=profile.specialist_type,
                persona_prompt=profile.persona_prompt,
                legacy_worker_id=profile.legacy_worker_id,
                environment_version_id=(
                    str(environment_version_id or profile.environment_version_id or "").strip()
                    or None
                ),
                package_environment_version_id=None,
                environment_binding_version=current.environment_binding_version + 1,
                updated_at=utc_now_iso(),
            )
            _write_json_atomic(
                self.instance_file(project_path, instance_id),
                updated.to_dict(),
            )
            return updated

    def bind_package_environment(
        self,
        *,
        project_path: str,
        instance_id: str,
        package_environment_version_id: str,
        image_ref: str | None,
        expected_binding_version: int | None = None,
    ) -> ProjectSpecialistInstance:
        """Atomically switch the active immutable environment for an instance."""
        clean_environment_id = str(package_environment_version_id or "").strip().lower()
        if not clean_environment_id.startswith("env_"):
            raise ValueError("Invalid package_environment_version_id")
        with _WRITE_LOCK:
            current = self.get_instance(project_path=project_path, instance_id=instance_id)
            if current is None:
                raise KeyError(f"Specialist instance not found: {instance_id}")
            if (
                expected_binding_version is not None
                and current.environment_binding_version != int(expected_binding_version)
            ):
                raise SpecialistConflictError(
                    "Specialist environment binding changed; refresh before retrying"
                )
            changes: dict[str, Any] = {
                "package_environment_version_id": clean_environment_id,
                "environment_binding_version": current.environment_binding_version + 1,
                "updated_at": utc_now_iso(),
            }
            clean_image_ref = str(image_ref or "").strip() or None
            if clean_image_ref is not None:
                changes["environment_version_id"] = clean_image_ref
            updated = replace(current, **changes)
            _write_json_atomic(
                self.instance_file(project_path, instance_id), updated.to_dict()
            )
            return updated
