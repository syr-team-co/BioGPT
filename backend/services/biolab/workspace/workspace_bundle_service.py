from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any

from backend.services.biolab.workspace.workspace_paths import (
    artifacts_path,
    ensure_biolab_dir,
    first_existing_path,
    legacy_profile_paths,
    memory_summary_path,
    plan_path,
    profile_path,
)
from backend.services.biolab.workspace.workspace_state_service import (
    delete_workspace_document,
    load_workspace_document,
    save_workspace_document,
)

_log = logging.getLogger(__name__)


def _path_candidates(project_path: str) -> list[str]:
    raw = str(project_path or "").strip()
    if not raw:
        return []

    candidates: list[str] = []

    def add(value: str) -> None:
        normalized = str(value or "").strip()
        if normalized and normalized not in candidates:
            candidates.append(normalized)

    add(raw)
    add(raw.replace("\\", "/"))
    add(raw.replace("/", "\\"))
    try:
        add(os.path.abspath(raw))
    except Exception:
        pass
    try:
        add(os.path.realpath(raw))
    except Exception:
        pass

    unix_match = re.match(r"^/mnt/([a-zA-Z])/(.*)$", raw.replace("\\", "/"))
    if unix_match:
        drive, rest = unix_match.groups()
        rest_win = rest.replace("/", "\\")
        add(f"{drive.upper()}:\\{rest_win}")

    win_match = re.match(r"^([a-zA-Z]):[\\/](.*)$", raw)
    if win_match:
        drive, rest = win_match.groups()
        rest_unix = rest.replace("\\", "/")
        add(f"/mnt/{drive.lower()}/{rest_unix}")

    cleaned: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        trimmed = candidate.rstrip("/\\")
        if not trimmed:
            continue
        lowered = trimmed.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        cleaned.append(trimmed)
    return cleaned


def load_plan_json(
    project_path: str,
    *,
    db_session=None,
    project_plan_model=None,
    allow_db_fallback: bool = True,
) -> dict[str, Any] | None:
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        from backend.services.mapcore.views import project_flow
        return project_flow(bound)
    path = plan_path(project_path)
    return load_workspace_document(
        project_path,
        "plan",
        legacy_path=path,
    )


def save_plan_json(project_path: str, plan_data: dict[str, Any]) -> str | None:
    from backend.services.mapcore.binding import require_legacy
    require_legacy(project_path, "Legacy task canvas write")
    if not project_path or not isinstance(plan_data, dict):
        return None
    path = plan_path(project_path)
    if not path:
        return None
    # 自动维护 updated_at 时间戳
    plan_data["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        save_workspace_document(
            project_path,
            "plan",
            plan_data,
            compatibility_paths=[path],
        )
        return path
    except Exception as exc:
        _log.error("[workspace] save_plan_json failed for %s: %s", path, exc)
        return None


def delete_plan_json(project_path: str) -> bool:
    path = plan_path(project_path)
    if not path:
        return False
    try:
        return delete_workspace_document(
            project_path,
            "plan",
            compatibility_paths=[path],
        )
    except Exception as exc:
        _log.error("[workspace] delete_plan_json failed for %s: %s", path, exc)
        return False


def load_profile_text(project_path: str) -> str:
    path = profile_path(project_path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except Exception:
            return ""

    legacy_path = first_existing_path(legacy_profile_paths(project_path))
    if legacy_path:
        try:
            with open(legacy_path, "r", encoding="utf-8") as fh:
                content = fh.read()
            if content:
                ensure_biolab_dir(project_path)
                with open(path, "w", encoding="utf-8") as out:
                    out.write(content)
            return content
        except Exception:
            return ""

    return ""


def save_profile_text(project_path: str, content: str) -> str | None:
    if not project_path:
        return None
    path = profile_path(project_path)
    if not path:
        return None
    ensure_biolab_dir(project_path)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(content or ""))
        return path
    except Exception:
        return None


def read_memory_summary(project_path: str) -> str:
    path = memory_summary_path(project_path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except Exception:
            return ""
    return ""


def write_memory_summary(project_path: str, summary: str) -> str | None:
    if not project_path:
        return None
    path = memory_summary_path(project_path)
    if not path:
        return None
    ensure_biolab_dir(project_path)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(summary or "").strip())
        return path
    except Exception:
        return None


def read_artifact_records(project_path: str, limit: int = 200) -> list[dict[str, Any]]:
    path = artifacts_path(project_path)
    if not path or not os.path.exists(path):
        return []
    safe_limit = max(1, min(int(limit or 200), 2000))
    try:
        from collections import deque

        buffer: deque[dict[str, Any]] = deque(maxlen=safe_limit)
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if isinstance(payload, dict):
                    buffer.append(payload)
        return list(buffer)
    except Exception:
        return []


def append_artifact_record(
    project_path: str,
    record: dict[str, Any],
    *,
    dedupe: bool = True,
    recent_limit: int = 200,
) -> bool:
    if not project_path or not isinstance(record, dict):
        return False
    path = artifacts_path(project_path)
    if not path:
        return False
    ensure_biolab_dir(project_path)

    if dedupe:
        try:
            recent = read_artifact_records(project_path, limit=recent_limit)
            node_id = str(record.get("node_id") or "").strip()
            outputs = record.get("outputs")
            for item in reversed(recent):
                if str(item.get("node_id") or "").strip() != node_id:
                    continue
                if item.get("outputs") == outputs:
                    return False
                break
        except Exception:
            pass

    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False
