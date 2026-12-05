from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.services.biolab.worker.worker_registry_service import list_worker_local_skills
from backend.services.shared.user_settings_service import (
    get_worker_skill_runtime_settings,
    get_worker_skill_settings,
)

SKILL_ROOT = Path(__file__).resolve().parents[3] / "skills" / "worker"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _read_skill_instructions(skill_dir: Path) -> str:
    """Load one canonical instruction body without leaking SKILL.md metadata."""
    prompt = _read_text(skill_dir / "prompt.md")
    if prompt:
        return prompt
    skill_markdown = _read_text(skill_dir / "SKILL.md")
    if not skill_markdown.startswith("---"):
        return skill_markdown
    parts = skill_markdown.split("---", 2)
    return parts[2].strip() if len(parts) == 3 else skill_markdown


def load_worker_skill_records(*, worker_id: int | None = None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    overrides = get_worker_skill_settings()
    seen_ids: set[str] = set()
    if not SKILL_ROOT.exists():
        skill_dirs: list[Path] = []
    else:
        skill_dirs = sorted(p for p in SKILL_ROOT.iterdir() if p.is_dir())

    for skill_dir in skill_dirs:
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
        if not skill_id or skill_id in seen_ids:
            continue
        seen_ids.add(skill_id)
        override = overrides.get(skill_id, {}) if skill_id else {}
        record["enabled"] = bool(override.get("enabled", record.get("enabled", True)))
        record["visible_to_worker"] = bool(override.get("visible_to_worker", record.get("visible_to_worker", True)))
        if override.get("display_name"):
            record["display_name"] = str(override.get("display_name")).strip()
        if override.get("description"):
            record["description"] = str(override.get("description")).strip()
        if override.get("category"):
            record["category"] = str(override.get("category")).strip()
        record["prompt_markdown"] = _read_skill_instructions(skill_dir)
        record["examples_markdown"] = _read_text(skill_dir / "examples.md")
        record["skill_dir"] = str(skill_dir)
        if bool(record.get("enabled", True)) and bool(record.get("visible_to_worker", True)):
            records.append(record)

    safe_worker_id = int(worker_id or 0)
    if safe_worker_id > 0:
        for record in list_worker_local_skills(safe_worker_id):
            if not isinstance(record, dict):
                continue
            skill_id = str(record.get("id") or "").strip()
            if not skill_id or skill_id in seen_ids:
                continue
            seen_ids.add(skill_id)
            if bool(record.get("enabled", True)) and bool(record.get("visible_to_worker", True)):
                records.append(record)
    return records



def _is_worker_local_skill(record: dict[str, Any]) -> bool:
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    if source:
        return True
    skill_dir = str(record.get("skill_dir") or "")
    return "/workers/" in skill_dir or "worker-local" in str(record.get("category") or "").lower()


def _skill_source_label(record: dict[str, Any]) -> str:
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    if source:
        return str(
            source.get("slug")
            or source.get("repo_url")
            or source.get("source_type")
            or "worker-local"
        ).strip() or "worker-local"
    return "built-in"


def _skill_description(record: dict[str, Any], *, limit: int = 220) -> str:
    desc = str(record.get("description") or "").replace("\n", " ").strip()
    if len(desc) > limit:
        desc = desc[:limit].rstrip() + "..."
    return desc


def _truncate_skill_markdown(text: str, *, limit: int) -> str:
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit)].rstrip() + "\n\n[... skill instructions truncated ...]"

def build_worker_openai_tools(*, worker_id: int | None = None) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for record in load_worker_skill_records(worker_id=worker_id):
        fn = record.get("function")
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        tools.append({"type": "function", "function": fn})
    return tools


def build_worker_skill_usage_prompt(
    *, worker_id: int | None = None, max_sections: int | None = None, max_chars: int | None = None,
) -> str:
    from backend.services.specialist.skill_catalog_service import catalog_from_records, render_skill_catalog
    return render_skill_catalog(catalog_from_records(load_worker_skill_records(worker_id=worker_id)))


def select_worker_reference_skill_records(
    *,
    worker_id: int | None = None,
    max_sections: int | None = None,
    max_chars: int | None = None,
) -> list[dict[str, Any]]:
    runtime_cfg = get_worker_skill_runtime_settings()
    safe_max_sections = int(max_sections or runtime_cfg.get("execution_max_sections") or 6)
    safe_max_chars = int(max_chars or runtime_cfg.get("execution_max_chars") or 4000)
    selected: list[dict[str, Any]] = []
    total_chars = 0
    for record in load_worker_skill_records(worker_id=worker_id):
        if str(record.get("type") or "").strip().lower() == "tool":
            continue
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
        section_text = "\n\n".join(parts).strip()
        if not section_text:
            continue
        if len(selected) >= max(1, safe_max_sections):
            break
        if total_chars and total_chars + len(section_text) > max(500, safe_max_chars):
            break
        item = dict(record)
        item["reference_section_text"] = section_text
        selected.append(item)
        total_chars += len(section_text)
    return selected


def build_worker_reference_skill_prompt(
    *,
    worker_id: int | None = None,
    max_sections: int | None = None,
    max_chars: int | None = None,
) -> str:
    sections = [
        str(record.get("reference_section_text") or "").strip()
        for record in select_worker_reference_skill_records(
            worker_id=worker_id,
            max_sections=max_sections,
            max_chars=max_chars,
        )
        if str(record.get("reference_section_text") or "").strip()
    ]
    if not sections:
        return ""
    return "# Worker Reference Skills\n\n" + "\n\n".join(sections)
