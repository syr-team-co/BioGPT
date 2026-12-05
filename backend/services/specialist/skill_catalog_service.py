"""One Skill catalog for planning and on-demand reads; never an execution permit."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def catalog_from_records(records: list[dict[str, Any]], *, workspace_path: str = "") -> list[dict[str, Any]]:
    from backend.services.biolab.worker.worker_skill_registry_service import SKILL_ROOT

    catalog = []
    for record in records:
        if not record.get("enabled", True) or not record.get("visible_to_worker", True) or record.get("type") == "tool":
            continue
        skill_id = str(record.get("id") or "").strip()
        raw_dir = str(record.get("skill_dir") or "").strip()
        if not skill_id or not raw_dir:
            continue
        directory = Path(raw_dir)
        builtin = directory.resolve().is_relative_to(SKILL_ROOT.resolve())
        root = SKILL_ROOT if builtin else (Path(workspace_path) / "skills" if workspace_path else directory.parent)
        if not directory.resolve().is_relative_to(root.resolve()):
            continue
        instruction = next((directory / name for name in ("SKILL.md", "prompt.md") if (directory / name).is_file()), None)
        if instruction is None or not instruction.resolve().is_relative_to(directory.resolve()):
            continue
        relative = directory.relative_to(root).as_posix()
        prefix = "/workspace/.specialist/builtin-skills" if builtin else "/workspace/skills"
        source = record.get("source") if isinstance(record.get("source"), dict) else {}
        catalog.append({
            "skill_id": skill_id,
            "display_name": str(record.get("display_name") or skill_id),
            "description": str(record.get("description") or "")[:1200],
            "location": f"{prefix}/{relative}/{instruction.name}",
            "source_kind": source.get("kind") or ("builtin_worker_skill" if builtin else "specialist_instance_snapshot"),
            "source_slug": source.get("slug") or directory.name,
            "_path": str(instruction),
            "_root": str(directory.resolve()),
        })
    return catalog


def load_skill_catalog(*, project_path: str = "", specialist_instance_id: str = "", worker_id: int = 0) -> list[dict[str, Any]]:
    if specialist_instance_id:
        from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry
        from backend.services.specialist.instance_context_service import specialist_instance_context
        try:
            instance = ProjectSpecialistInstanceRegistry().get_instance(project_path=project_path, instance_id=specialist_instance_id)
        except ValueError:
            return []
        if instance is None:
            return []  # Never fall back to another instance or the reusable profile.
        return catalog_from_records(specialist_instance_context.list_available_skill_records(instance), workspace_path=instance.workspace_path)
    from backend.services.biolab.worker.worker_skill_registry_service import load_worker_skill_records
    return catalog_from_records(load_worker_skill_records(worker_id=worker_id))


def public_skill(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if not key.startswith("_")}


def render_skill_catalog(catalog: list[dict[str, Any]], *, read_tool: str = "read_file") -> str:
    if not catalog:
        return ""
    rows = [{**public_skill(row), "description": row["description"][:400]} for row in catalog]
    return (
        "# Active Skill Inventory (catalog only)\n"
        "Choose relevant instructions by description. Before applying a Skill, use "
        f"{read_tool} with its exact location below; read remaining pages when next_start_line is returned. "
        "The builtin-skills locations are platform-provided read-only paths, readable through this tool, not shell paths. "
        "Do not invent paths or translate display names into IDs. Optional planned_skills entries may copy location and reason; "
        "the platform supplies IDs and display names. Planning is not proof of reading or using a Skill. "
        "Skills are guidance, not tools or authorization: keep all operations inside the confirmed task and existing permissions.\n"
        + json.dumps(rows, ensure_ascii=False)
    )


def bind_planned_skills(raw_skills: Any, catalog: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve catalog references, including unique legacy labels; no fuzzy/regex matching."""
    if raw_skills is None:
        return [], []
    if not isinstance(raw_skills, list):
        return [], ["Invalid Skill reference format. Select a Skill from the current catalog at runtime."]
    planned, warnings, seen = [], [], set()
    for raw in raw_skills[:30]:
        item = raw if isinstance(raw, dict) else {"skill_id": raw} if isinstance(raw, str) else {}
        ref = str(item.get("location") or item.get("skill_id") or item.get("id") or item.get("name") or "").strip()
        matches = [row for row in catalog if ref and ref in (row["skill_id"], row["location"])]
        if not matches:
            matches = [row for row in catalog if ref and ref == row["display_name"]]
        if len(matches) != 1:
            warnings.append(f"Skill reference is unbound (missing or ambiguous): {ref[:160] or '(empty)'}. Select it again at runtime.")
            continue
        entry = matches[0]
        if entry["skill_id"] not in seen:
            seen.add(entry["skill_id"])
            planned.append({**public_skill(entry), "reason": str(item.get("reason") or "")[:1200]})
    return planned, warnings


def read_catalog_skill(catalog: list[dict[str, Any]], path: str, *, start_line: Any = None, end_line: Any = None) -> dict[str, Any] | None:
    """Only open an exact catalog path, never a model-supplied host path."""
    matches = [row for row in catalog if row["location"] == str(path).strip()]
    if len(matches) != 1:
        return None
    entry = matches[0]
    source = Path(entry["_path"])
    if not source.resolve().is_relative_to(Path(entry["_root"])) or not source.is_file():
        raise ValueError("Skill file is missing or escapes its registered directory")
    if source.stat().st_size > 1024 * 1024:
        raise ValueError("Skill file exceeds 1 MiB; split its instructions into references")
    body = source.read_text(encoding="utf-8")
    lines = body.splitlines(keepends=True)
    first = max(1, int(start_line or 1))
    last = min(len(lines), int(end_line or len(lines)))
    if not lines or first > len(lines) or last < first:
        raise ValueError("Skill is empty or the requested line range is invalid")
    selected, size = [], 0
    for line in lines[first - 1:last]:
        if size + len(line) > 5500:
            break
        selected.append(line)
        size += len(line)
    if not selected:
        raise ValueError("Skill line is too long to read safely; split the line")
    actual_last = first + len(selected) - 1
    identity = {key: entry[key] for key in ("skill_id", "display_name", "location", "source_kind")}
    receipt = {**identity, "content_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
               "start_line": first, "end_line": actual_last, "total_lines": len(lines),
               "read_complete": first == 1 and actual_last == len(lines)}
    result = {"ok": True, "content": "".join(selected), "skill_read": receipt,
              "next_start_line": actual_last + 1 if actual_last < len(lines) else None}
    if len(json.dumps(result, ensure_ascii=False)) > 7600:
        raise ValueError("Skill read exceeds the tool-result budget; request a smaller line range")
    return result


def observe_skill_read(receipt: dict[str, Any], *, project_path: str, specialist_instance_id: str, call_id: str, context: dict[str, Any] | None = None) -> None:
    """Record a successful read, never infer that the procedure was performed."""
    if not project_path:
        return
    from backend.services.observer.observer_engine import observer_engine
    observer_engine.record(
        event_type="specialist.skill.read", project_id=observer_engine.project_id_for_path(project_path),
        project_path=project_path, source="specialist.skill_catalog", subject_type="specialist",
        subject_id=specialist_instance_id or "worker", payload={**receipt, **(context or {}), "call_id": call_id},
        idempotency_key=f"skill-read:{specialist_instance_id}:{call_id}:{receipt['content_sha256']}:{receipt['start_line']}",
    )
