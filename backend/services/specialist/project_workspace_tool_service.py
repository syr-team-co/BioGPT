from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.profile_registry_service import (
    PROFILE_WORKSPACE_FILES,
)


MAX_TEXT_BYTES = 2 * 1024 * 1024
_ROOT_ALIASES = {
    "agent.md": "AGENTS.md",
    "agents.md": "AGENTS.md",
    "soul.md": "SOUL.md",
    "tools.md": "TOOLS.md",
    "memory.md": "MEMORY.md",
    "user.md": "USER.md",
    "identity.md": "IDENTITY.md",
}


def _normalize_relative_path(value: Any) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    if raw.lower() == "/workspace":
        raw = ""
    elif raw.lower().startswith("/workspace/"):
        raw = raw[len("/workspace/"):]
    raw = raw.strip("/")
    if not raw:
        raise ValueError("path must identify one governed Specialist file")
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("path must stay inside the Specialist workspace")
    if len(parts) == 1:
        parts[0] = _ROOT_ALIASES.get(parts[0].lower(), parts[0])
    normalized = "/".join(parts)
    allowed_root_files = {name.lower() for name in PROFILE_WORKSPACE_FILES}
    if not (
        (len(parts) == 1 and parts[0].lower() in allowed_root_files)
        or (parts[0].lower() == "skills" and len(parts) >= 2)
    ):
        raise ValueError(
            "Project Chat may edit only AGENTS.md, SOUL.md, TOOLS.md, "
            "MEMORY.md, USER.md, IDENTITY.md, or files under skills/"
        )
    return normalized


def _resolve(
    *,
    project_path: str,
    specialist_instance_id: str,
    path: Any,
) -> tuple[Any, Path, str]:
    project = str(project_path or "").strip()
    instance_id = str(specialist_instance_id or "").strip()
    if not project or not instance_id:
        raise ValueError("A bound project Specialist instance is required")
    instance = ProjectSpecialistInstanceRegistry().get_instance(
        project_path=project,
        instance_id=instance_id,
    )
    if instance is None:
        raise FileNotFoundError("Project Specialist instance was not found")
    relative_path = _normalize_relative_path(path)
    root = Path(instance.workspace_path).resolve()
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("path must stay inside the Specialist workspace") from exc
    current = root
    for part in Path(relative_path).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Symbolic links are not editable from Project Chat")
    return instance, target, relative_path


def read_project_specialist_file(
    *,
    project_path: str,
    specialist_instance_id: str,
    path: Any,
) -> dict[str, Any]:
    instance, target, relative_path = _resolve(
        project_path=project_path,
        specialist_instance_id=specialist_instance_id,
        path=path,
    )
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Specialist file not found: /workspace/{relative_path}")
    raw = target.read_bytes()
    if len(raw) > MAX_TEXT_BYTES:
        raise ValueError(f"Specialist file is larger than {MAX_TEXT_BYTES} bytes")
    if b"\x00" in raw:
        raise UnicodeError("Binary Specialist files cannot be edited as text")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnicodeError("Specialist file is not UTF-8 text") from exc
    return {
        "ok": True,
        "status": "read",
        "specialist_instance_id": instance.instance_id,
        "path": relative_path,
        "mounted_path": f"/workspace/{relative_path}",
        "size_bytes": len(raw),
        "content": content,
    }


def write_project_specialist_file(
    *,
    project_path: str,
    specialist_instance_id: str,
    path: Any,
    content: Any,
) -> dict[str, Any]:
    instance, target, relative_path = _resolve(
        project_path=project_path,
        specialist_instance_id=specialist_instance_id,
        path=path,
    )
    text = str(content if content is not None else "")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_TEXT_BYTES:
        raise ValueError(f"Content is larger than {MAX_TEXT_BYTES} bytes")
    existed = target.exists()
    if existed and not target.is_file():
        raise IsADirectoryError("Specialist path is not an editable file")
    previous = target.read_bytes() if existed else None
    if previous == encoded:
        return {
            "ok": True,
            "status": "unchanged",
            "specialist_modified": False,
            "specialist_instance_id": instance.instance_id,
            "path": relative_path,
            "mounted_path": f"/workspace/{relative_path}",
            "size_bytes": len(encoded),
        }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp.{uuid.uuid4().hex[:8]}")
    try:
        temporary.write_bytes(encoded)
        os.replace(temporary, target)
    finally:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass
    return {
        "ok": True,
        "status": "saved",
        "specialist_modified": True,
        "specialist_instance_id": instance.instance_id,
        "path": relative_path,
        "mounted_path": f"/workspace/{relative_path}",
        "change": "modified" if existed else "added",
        "size_bytes": len(encoded),
    }
