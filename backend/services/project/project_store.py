from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_WRITE_LOCK = threading.RLock()
_PROJECT_ROLES = {"owner", "editor", "viewer"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _project_root(project_path: str | os.PathLike[str]) -> Path:
    raw = str(project_path or "").strip()
    if not raw:
        raise ValueError("project_path is required")
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Project directory does not exist: {root}")
    return root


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


class ProjectMetadataVersionConflictError(RuntimeError):
    def __init__(self, *, expected_version: int, actual_version: int) -> None:
        self.expected_version = int(expected_version)
        self.actual_version = int(actual_version)
        super().__init__(
            "Project metadata version conflict: "
            f"expected {self.expected_version}, actual {self.actual_version}"
        )


class ProjectStore:
    """Own only durable project metadata; execution facts stay in Observer."""

    schema = "syrbiogpt.project.metadata.v1"

    @staticmethod
    def metadata_file(project_path: str | os.PathLike[str]) -> Path:
        return _project_root(project_path) / ".biolab" / "project_service" / "project.json"

    @staticmethod
    def _normalize_members(value: Any) -> list[dict[str, str]]:
        if not isinstance(value, list):
            return []
        members: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, dict):
                continue
            user_id = str(item.get("user_id") or item.get("id") or "").strip()
            if not user_id or user_id in seen:
                continue
            role = str(item.get("role") or "viewer").strip().lower()
            if role not in _PROJECT_ROLES:
                raise ValueError(f"Unsupported project member role: {role}")
            seen.add(user_id)
            members.append(
                {
                    "user_id": user_id,
                    "display_name": str(
                        item.get("display_name") or item.get("name") or user_id
                    ).strip(),
                    "role": role,
                }
            )
        return members

    @classmethod
    def _default(cls, *, root: Path, project_id: str) -> dict[str, Any]:
        now = _utc_now_iso()
        return {
            "schema": cls.schema,
            "project_id": project_id,
            "project_path": str(root),
            "metadata_version": 1,
            "name": root.name or "Untitled project",
            "description": "",
            "service_scenario": "long_running_project",
            "domain_pack": "general",
            "tags": [],
            "members": [
                {
                    "user_id": "user",
                    "display_name": "Project Owner",
                    "role": "owner",
                }
            ],
            "created_at": now,
            "updated_at": now,
        }

    @classmethod
    def _normalize(
        cls,
        payload: dict[str, Any],
        *,
        root: Path,
        project_id: str,
    ) -> dict[str, Any]:
        default = cls._default(root=root, project_id=project_id)
        normalized = {**default, **dict(payload or {})}
        normalized["schema"] = cls.schema
        normalized["project_id"] = project_id
        normalized["project_path"] = str(root)
        normalized["metadata_version"] = max(
            1, int(normalized.get("metadata_version") or 1)
        )
        normalized["name"] = (
            str(normalized.get("name") or root.name or "Untitled project").strip()
            or "Untitled project"
        )
        normalized["description"] = str(normalized.get("description") or "").strip()
        normalized["service_scenario"] = (
            str(normalized.get("service_scenario") or "long_running_project").strip()
            or "long_running_project"
        )
        normalized["domain_pack"] = (
            str(normalized.get("domain_pack") or "general").strip() or "general"
        )
        normalized["tags"] = list(
            dict.fromkeys(
                str(item).strip()
                for item in (normalized.get("tags") or [])
                if str(item).strip()
            )
        )[:50]
        members = cls._normalize_members(normalized.get("members"))
        normalized["members"] = members or default["members"]
        return normalized

    def ensure(self, *, project_path: str, project_id: str) -> dict[str, Any]:
        clean_project_id = str(project_id or "").strip()
        if not clean_project_id:
            raise ValueError("project_id is required")
        root = _project_root(project_path)
        path = self.metadata_file(root)
        with _WRITE_LOCK:
            if path.is_file():
                try:
                    with path.open("r", encoding="utf-8") as handle:
                        payload = json.load(handle)
                    if not isinstance(payload, dict):
                        raise ValueError("Project metadata must be a JSON object")
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError(f"Project metadata is unreadable: {exc}") from exc
                return self._normalize(payload, root=root, project_id=clean_project_id)
            created = self._default(root=root, project_id=clean_project_id)
            _write_json_atomic(path, created)
            return created

    def update(
        self,
        *,
        project_path: str,
        project_id: str,
        changes: dict[str, Any],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        allowed = {
            "name",
            "description",
            "service_scenario",
            "domain_pack",
            "tags",
            "members",
        }
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ValueError(
                "Unsupported project metadata field(s): " + ", ".join(unknown)
            )
        with _WRITE_LOCK:
            current = self.ensure(project_path=project_path, project_id=project_id)
            actual_version = int(current.get("metadata_version") or 1)
            if expected_version is not None and int(expected_version) != actual_version:
                raise ProjectMetadataVersionConflictError(
                    expected_version=int(expected_version),
                    actual_version=actual_version,
                )
            merged = {
                **current,
                **dict(changes),
                "metadata_version": actual_version + 1,
                "updated_at": _utc_now_iso(),
            }
            normalized = self._normalize(
                merged,
                root=_project_root(project_path),
                project_id=project_id,
            )
            _write_json_atomic(self.metadata_file(project_path), normalized)
            return normalized
