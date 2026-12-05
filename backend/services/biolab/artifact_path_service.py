from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

_WORKSPACE_PREFIX = "/workspace/project_data/"
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _project_root(project_path: str) -> Path:
    return Path(os.path.abspath(os.path.expanduser(str(project_path or "")))).resolve()


def normalize_project_file_ref(
    project_path: str,
    value: Any,
    *,
    allowed_rel_dir: str = "",
) -> str | None:
    """Return one safe existing project-relative file reference.

    Worker/model output is untrusted metadata. A usable artifact reference must
    resolve to a regular file inside the project and, when requested, inside the
    task's output directory.
    """
    if not isinstance(value, str):
        return None
    raw = value.strip().replace("\\", "/")
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return None

    root = _project_root(project_path)
    if raw.startswith(_WORKSPACE_PREFIX):
        candidate = root.joinpath(*[part for part in raw[len(_WORKSPACE_PREFIX) :].split("/") if part])
    elif raw == _WORKSPACE_PREFIX.rstrip("/"):
        return None
    elif os.path.isabs(raw) or _WINDOWS_ABS_RE.match(raw):
        candidate = Path(raw)
    else:
        while raw.startswith("./"):
            raw = raw[2:]
        candidate = root.joinpath(*[part for part in raw.split("/") if part])

    try:
        resolved = candidate.resolve()
        rel = resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    if not resolved.is_file():
        return None

    allowed = str(allowed_rel_dir or "").strip().replace("\\", "/").strip("/")
    if allowed:
        allowed_root = root.joinpath(*[part for part in allowed.split("/") if part])
        try:
            resolved.relative_to(allowed_root.resolve())
        except (OSError, RuntimeError, ValueError):
            return None
    return rel.as_posix()


def existing_project_file_refs(
    project_path: str,
    values: Any,
    *,
    allowed_rel_dir: str = "",
    limit: int = 200,
) -> list[str]:
    rows = values if isinstance(values, (list, tuple, set)) else []
    result: list[str] = []
    seen: set[str] = set()
    for value in rows:
        normalized = normalize_project_file_ref(
            project_path,
            value,
            allowed_rel_dir=allowed_rel_dir,
        )
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
        if len(result) >= max(1, int(limit or 200)):
            break
    return result
