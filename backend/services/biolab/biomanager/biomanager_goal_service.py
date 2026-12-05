from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any

from backend.services.biolab.workspace.workspace_paths import (
    ensure_biolab_dir,
    legacy_goal_paths,
    profile_path,
)

GOAL_FILE_NAME = "goals.md"
LEGACY_GOAL_FILE_NAMES = (".biolab_goals.md", ".bioprofile.md")
GOAL_SECTION_HEADER = "## Long-Term Goals"
DEFAULT_TITLE = "# BioLab Long-Term Goals"
GOAL_BLOCK_START = "<!-- BIOLAB_GOALS_START -->"
GOAL_BLOCK_END = "<!-- BIOLAB_GOALS_END -->"


def _goal_file_path(project_path: str) -> str:
    return profile_path(project_path)


def _find_existing_goal_file(project_path: str) -> str:
    preferred = _goal_file_path(project_path)
    if os.path.exists(preferred):
        return preferred

    for legacy_path in legacy_goal_paths(project_path):
        if os.path.exists(legacy_path):
            return legacy_path
    return preferred


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_goal_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text)
    return text[:300]


def _normalize_goals(raw_goals: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not isinstance(raw_goals, list):
        return normalized

    seen: set[str] = set()
    for idx, item in enumerate(raw_goals):
        if not isinstance(item, dict):
            continue
        text = _sanitize_goal_text(item.get("text"))
        if not text:
            continue
        dedup_key = text.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        goal_id = str(item.get("id") or f"goal_{idx + 1}")
        normalized.append(
            {
                "id": goal_id,
                "text": text,
                "completed": bool(item.get("completed", False)),
            }
        )
    return normalized


def _render_markdown(goals: list[dict[str, Any]], updated_at: str) -> str:
    lines: list[str] = [GOAL_BLOCK_START, GOAL_SECTION_HEADER, f"_Last Updated: {updated_at}_", ""]
    if goals:
        for goal in goals:
            checkbox = "x" if bool(goal.get("completed")) else " "
            lines.append(f"- [{checkbox}] {goal.get('text', '')}")
    else:
        lines.append("- [ ] Add your first long-term biological objective.")
    lines.append(GOAL_BLOCK_END)
    return "\n".join(lines)


def _parse_goals_from_markdown(content: str) -> list[dict[str, Any]]:
    if not content:
        return []
    lines = content.splitlines()
    goals: list[dict[str, Any]] = []
    in_goal_section = False
    for raw_line in lines:
        line = raw_line.strip()
        if not in_goal_section:
            if line.lower() == GOAL_SECTION_HEADER.lower():
                in_goal_section = True
            continue

        if line.startswith("## "):
            break

        match = re.match(r"^-\s*\[(?P<flag>[ xX])\]\s*(?P<text>.+)$", line)
        if not match:
            continue
        text = _sanitize_goal_text(match.group("text"))
        if not text:
            continue
        completed = match.group("flag").lower() == "x"
        goals.append(
            {
                "id": f"goal_{len(goals) + 1}",
                "text": text,
                "completed": completed,
            }
        )
    return goals


def _extract_goals_section_bounds(content: str) -> tuple[int, int] | None:
    if not content:
        return None
    start_idx = content.find(GOAL_BLOCK_START)
    end_idx = content.find(GOAL_BLOCK_END)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        end_idx = end_idx + len(GOAL_BLOCK_END)
        return start_idx, end_idx

    lines = content.splitlines()
    start_line = None
    end_line = None
    for i, raw in enumerate(lines):
        if raw.strip().lower() == GOAL_SECTION_HEADER.lower():
            start_line = i
            break
    if start_line is None:
        return None
    for j in range(start_line + 1, len(lines)):
        if lines[j].strip().startswith("## "):
            end_line = j
            break
    if end_line is None:
        end_line = len(lines)
    # Convert line indices to character span.
    prefix = "\n".join(lines[:start_line])
    block = "\n".join(lines[start_line:end_line])
    start_idx = len(prefix) + (1 if prefix else 0)
    end_idx = start_idx + len(block)
    return start_idx, end_idx


def _update_profile_with_goals(content: str, goals: list[dict[str, Any]], updated_at: str) -> str:
    block = _render_markdown(goals, updated_at)
    bounds = _extract_goals_section_bounds(content)
    if bounds is None:
        base = content.rstrip()
        if base:
            return base + "\n\n" + block + "\n"
        return block + "\n"
    start_idx, end_idx = bounds
    updated = (content[:start_idx].rstrip() + "\n\n" + block + "\n\n" + content[end_idx:].lstrip())
    return updated.strip() + "\n"


def _read_profile_content(project_path: str) -> str:
    path = profile_path(project_path)
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except Exception:
            return ""
    return ""


def clear_goal_profile(project_path: str) -> bool:
    content = _read_profile_content(project_path)
    if not content:
        return False
    bounds = _extract_goals_section_bounds(content)
    if bounds is None:
        return False
    start_idx, end_idx = bounds
    updated = (content[:start_idx].rstrip() + "\n\n" + content[end_idx:].lstrip()).strip() + "\n"
    ensure_biolab_dir(project_path)
    try:
        with open(profile_path(project_path), "w", encoding="utf-8") as fh:
            fh.write(updated)
        return True
    except Exception:
        return False


def load_goal_profile(project_path: str) -> dict[str, Any]:
    file_path = _find_existing_goal_file(project_path)
    goals: list[dict[str, Any]] = []
    updated_at = ""

    content = ""
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as fh:
            content = fh.read()
        goals = _parse_goals_from_markdown(content)
        try:
            updated_at = datetime.fromtimestamp(os.path.getmtime(file_path), tz=timezone.utc).isoformat()
        except Exception:
            updated_at = ""

    # If legacy goals exist without profile, migrate into profile.md
    if goals and file_path != profile_path(project_path):
        try:
            profile_content = _read_profile_content(project_path)
            updated_profile = _update_profile_with_goals(profile_content, goals, updated_at or _now_iso())
            ensure_biolab_dir(project_path)
            with open(profile_path(project_path), "w", encoding="utf-8") as fh:
                fh.write(updated_profile)
        except Exception:
            pass

    current_goal = next((g for g in goals if not g.get("completed")), None)
    return {
        "file_path": file_path,
        "updated_at": updated_at,
        "goals": goals,
        "current_goal": current_goal,
    }


def save_goal_profile(project_path: str, raw_goals: Any) -> dict[str, Any]:
    goals = _normalize_goals(raw_goals)
    updated_at = _now_iso()
    content = _read_profile_content(project_path)
    updated_profile = _update_profile_with_goals(content, goals, updated_at)
    target_path = _goal_file_path(project_path)
    ensure_biolab_dir(project_path)
    with open(target_path, "w", encoding="utf-8") as fh:
        fh.write(updated_profile)

    current_goal = next((g for g in goals if not g.get("completed")), None)
    return {
        "file_path": target_path,
        "updated_at": updated_at,
        "goals": goals,
        "current_goal": current_goal,
    }
