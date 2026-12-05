from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.services.shared.user_settings_service import get_biolab_skill_settings

# Project-control skills are kept separate from Specialist capabilities.  The
# service keeps its historical public function names for API compatibility,
# while the on-disk taxonomy now uses the clearer ``project`` scope.
SKILL_ROOT = Path(__file__).resolve().parents[3] / "skills" / "project"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def load_biolab_skill_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    overrides = get_biolab_skill_settings()
    if not SKILL_ROOT.exists():
        return records

    for skill_dir in sorted(p for p in SKILL_ROOT.iterdir() if p.is_dir()):
        skill_json_path = skill_dir / "skill.json"
        if not skill_json_path.exists():
            continue
        try:
            raw = json.loads(skill_json_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue

        record = json.loads(json.dumps(raw, ensure_ascii=False))
        skill_id = str(record.get("id") or "").strip()
        override = overrides.get(skill_id, {}) if skill_id else {}
        record["enabled"] = bool(override.get("enabled", record.get("enabled", True)))
        record["visible_to_pi"] = bool(override.get("visible_to_pi", record.get("visible_to_pi", True)))
        if override.get("display_name"):
            record["display_name"] = str(override.get("display_name")).strip()
        if override.get("description"):
            record["description"] = str(override.get("description")).strip()
        if override.get("category"):
            record["category"] = str(override.get("category")).strip()
        record["prompt_markdown"] = _read_text(skill_dir / "prompt.md")
        record["examples_markdown"] = _read_text(skill_dir / "examples.md")
        record["skill_dir"] = str(skill_dir)
        records.append(record)
    return records


def load_enabled_biolab_skill_records() -> list[dict[str, Any]]:
    enabled: list[dict[str, Any]] = []
    for record in load_biolab_skill_records():
        if not bool(record.get("enabled", True)):
            continue
        if not bool(record.get("visible_to_pi", True)):
            continue
        enabled.append(record)
    return enabled


def build_biolab_openai_tools() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for record in load_enabled_biolab_skill_records():
        fn = record.get("function")
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        tools.append({"type": "function", "function": fn})
    return tools


def build_biolab_skill_usage_prompt() -> str:
    sections: list[str] = []
    for record in load_enabled_biolab_skill_records():
        title = str(record.get("display_name") or record.get("id") or "skill").strip()
        prompt_body = str(record.get("prompt_markdown") or "").strip()
        examples = str(record.get("examples_markdown") or "").strip()
        if not prompt_body and not examples:
            continue
        parts = [f"## {title}"]
        if prompt_body:
            parts.append(prompt_body)
        if examples:
            parts.append("Examples:\n" + examples)
        sections.append("\n\n".join(parts))
    if not sections:
        return ""
    return "# BioLab Skill Playbook\n\n" + "\n\n".join(sections)
