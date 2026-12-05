from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import project_references_path

SCHEMA_VERSION = 1
IMPORT_MODES = {"method_reference", "protocol_constraint", "comparison"}
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_LIBRARY_PATH = _PROJECT_ROOT / "instance" / "workflow_references.json"
_LOCK = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: Any, *, limit: int = 1000) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _strings(value: Any, *, limit: int = 40, item_limit: int = 400) -> list[str]:
    rows = value if isinstance(value, list) else []
    result: list[str] = []
    seen: set[str] = set()
    for item in rows:
        text = _clean(item, limit=item_limit)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _read_json(path: Path | str, fallback: dict[str, Any]) -> dict[str, Any]:
    target = Path(path)
    if not target.exists():
        return dict(fallback)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return dict(fallback)
    return payload if isinstance(payload, dict) else dict(fallback)


def _write_json_atomic(path: Path | str, payload: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _normalize_step(raw: dict[str, Any], index: int) -> dict[str, Any]:
    raw_id = _clean(raw.get("id") or f"step_{index + 1}", limit=120)
    step_id = re.sub(r"[^a-zA-Z0-9_.:-]+", "_", raw_id).strip("_") or f"step_{index + 1}"
    return {
        "id": step_id,
        "title": _clean(raw.get("title") or raw.get("label") or step_id, limit=180),
        "description": _clean(raw.get("description"), limit=700),
        "scientific_purpose": _clean(raw.get("scientific_purpose") or raw.get("objective"), limit=700),
        "depends_on": _strings(raw.get("depends_on") or raw.get("dependencies"), limit=30, item_limit=120),
        "required_inputs": _strings(raw.get("required_inputs") or raw.get("inputs"), limit=30),
        "expected_outputs": _strings(raw.get("expected_outputs") or raw.get("outputs"), limit=30),
        "method": _clean(raw.get("method") or raw.get("method_hint"), limit=900),
        "completion_criteria": _strings(raw.get("completion_criteria"), limit=20),
        "applicability_conditions": _strings(raw.get("applicability_conditions"), limit=20),
        "limitations": _strings(raw.get("limitations") or raw.get("caveats"), limit=20),
    }


def _normalize_workflow(payload: dict[str, Any]) -> dict[str, Any]:
    source_plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else payload
    raw_steps = source_plan.get("steps") if isinstance(source_plan.get("steps"), list) else []
    steps = [_normalize_step(row, index) for index, row in enumerate(raw_steps[:60]) if isinstance(row, dict)]
    valid_ids = {row["id"] for row in steps}
    for step in steps:
        step["depends_on"] = [value for value in step["depends_on"] if value in valid_ids and value != step["id"]]
    if not steps:
        raise ValueError("Workflow must contain at least one step.")
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    return {
        "title": _clean(source_plan.get("plan_name") or source_plan.get("title") or "Workflow reference", limit=180),
        "goal": _clean(source_plan.get("goal"), limit=700),
        "steps": steps,
        "source": {
            "type": _clean(source.get("type") or "workflow_canvas", limit=60),
            "path": _clean(source.get("path"), limit=500),
            "paper_title": _clean(source.get("paper_title"), limit=300),
            "citation": _clean(source.get("citation"), limit=500),
        },
        "source_figures": _strings(payload.get("source_figures"), limit=30, item_limit=500),
    }


def _snapshot_hash(workflow: dict[str, Any]) -> str:
    content = json.dumps(workflow, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def save_workflow_reference(payload: dict[str, Any]) -> dict[str, Any]:
    workflow = _normalize_workflow(payload)
    requested_id = re.sub(r"[^a-zA-Z0-9_.:-]+", "_", _clean(payload.get("workflow_id"), limit=120)).strip("_")
    with _LOCK:
        library = _read_json(_LIBRARY_PATH, {"schema_version": SCHEMA_VERSION, "revisions": []})
        revisions = [row for row in library.get("revisions") or [] if isinstance(row, dict)]
        workflow_id = requested_id or f"wf_{uuid.uuid4().hex[:12]}"
        existing = [row for row in revisions if row.get("workflow_id") == workflow_id]
        digest = _snapshot_hash(workflow)
        duplicate = next((row for row in existing if row.get("snapshot_hash") == digest), None)
        if duplicate:
            return dict(duplicate)
        version = max([int(row.get("version") or 0) for row in existing] or [0]) + 1
        now = _now()
        revision = {
            "schema_version": SCHEMA_VERSION,
            "workflow_id": workflow_id,
            "revision_id": f"{workflow_id}:v{version}",
            "version": version,
            "snapshot_hash": digest,
            **workflow,
            "created_at": now,
            "updated_at": now,
        }
        revisions.append(revision)
        library.update({"schema_version": SCHEMA_VERSION, "updated_at": now, "revisions": revisions})
        _write_json_atomic(_LIBRARY_PATH, library)
        return revision


def list_workflow_references(*, include_history: bool = False) -> list[dict[str, Any]]:
    library = _read_json(_LIBRARY_PATH, {"schema_version": SCHEMA_VERSION, "revisions": []})
    revisions = [row for row in library.get("revisions") or [] if isinstance(row, dict)]
    if include_history:
        return sorted(revisions, key=lambda row: (str(row.get("workflow_id")), -int(row.get("version") or 0)))
    latest: dict[str, dict[str, Any]] = {}
    for row in revisions:
        key = str(row.get("workflow_id") or "")
        if key and int(row.get("version") or 0) >= int(latest.get(key, {}).get("version") or 0):
            latest[key] = row
    return sorted(latest.values(), key=lambda row: str(row.get("updated_at") or ""), reverse=True)


def get_workflow_reference(workflow_id: str, version: int | None = None) -> dict[str, Any] | None:
    rows = [row for row in list_workflow_references(include_history=True) if row.get("workflow_id") == workflow_id]
    if version is not None:
        return next((dict(row) for row in rows if int(row.get("version") or 0) == int(version)), None)
    return dict(max(rows, key=lambda row: int(row.get("version") or 0))) if rows else None


def _project_registry(project_path: str) -> dict[str, Any]:
    path = project_references_path(project_path)
    return _read_json(path, {"schema_version": SCHEMA_VERSION, "references": []}) if path else {"schema_version": SCHEMA_VERSION, "references": []}


def _match_step(step: dict[str, Any], nodes: list[dict[str, Any]], *, reference_id: str = "") -> dict[str, Any]:
    title = _clean(step.get("title"), limit=180).casefold()
    step_id = str(step.get("id") or "")
    for node in nodes:
        links = node.get("reference_links") if isinstance(node.get("reference_links"), list) else []
        if any(
            isinstance(link, dict)
            and link.get("workflow_step_id") == step_id
            and (not reference_id or link.get("reference_id") == reference_id)
            for link in links
        ):
            return {"workflow_step_id": step_id, "status": "covered", "matched_task_id": node.get("id"), "reason": "The task retains explicit provenance for this reference step."}
        label = _clean(node.get("label"), limit=180).casefold()
        if title and (title == label or (len(title) >= 12 and (title in label or label in title))):
            return {"workflow_step_id": step_id, "status": "possibly_covered", "matched_task_id": node.get("id"), "reason": "The task title resembles the reference step. Manual review is required."}
    return {"workflow_step_id": step_id, "status": "candidate", "matched_task_id": "", "reason": "No explicitly matching task exists in this project yet."}


def _reference_summary(reference: dict[str, Any]) -> dict[str, Any]:
    mapping = [row for row in reference.get("applicability_mapping") or [] if isinstance(row, dict)]
    counts: dict[str, int] = {}
    for row in mapping:
        key = str(row.get("status") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return {
        "reference_id": reference.get("reference_id"),
        "workflow_id": reference.get("workflow_id"),
        "version": reference.get("version"),
        "title": reference.get("title"),
        "goal": reference.get("goal"),
        "import_mode": reference.get("import_mode"),
        "status": reference.get("status"),
        "selected_step_count": len(reference.get("selected_step_ids") or []),
        "mapping_counts": counts,
        "imported_at": reference.get("imported_at"),
        "snapshot_hash": reference.get("snapshot_hash"),
    }


def import_workflow_reference(
    project_path: str,
    *,
    workflow_id: str,
    version: int | None = None,
    selected_step_ids: list[str] | None = None,
    import_mode: str = "method_reference",
) -> tuple[dict[str, Any], dict[str, Any]]:
    if import_mode not in IMPORT_MODES:
        raise ValueError(f"Unsupported import mode: {import_mode}")
    workflow = get_workflow_reference(workflow_id, version)
    if not workflow:
        raise ValueError("Workflow reference not found.")
    all_steps = [row for row in workflow.get("steps") or [] if isinstance(row, dict)]
    valid_ids = {str(row.get("id") or "") for row in all_steps}
    selected = [str(value) for value in (selected_step_ids or []) if str(value) in valid_ids]
    if not selected:
        selected = [str(row.get("id") or "") for row in all_steps]
    steps = [row for row in all_steps if str(row.get("id") or "") in set(selected)]
    plan = load_plan_json(project_path)
    if not isinstance(plan, dict):
        raise ValueError("BioLab project plan not found.")
    nodes = [row for row in plan.get("nodes") or [] if isinstance(row, dict)]
    identity = json.dumps({"workflow_id": workflow_id, "version": workflow.get("version"), "mode": import_mode, "steps": selected}, sort_keys=True)
    reference_id = f"wref_{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:14]}"
    mapping = [_match_step(step, nodes, reference_id=reference_id) for step in steps]
    registry = _project_registry(project_path)
    references = [row for row in registry.get("references") or [] if isinstance(row, dict)]
    existing = next((row for row in references if row.get("reference_id") == reference_id), None)
    now = _now()
    reference = existing or {
        "schema_version": SCHEMA_VERSION,
        "reference_id": reference_id,
        "reference_type": "workflow",
        "workflow_id": workflow_id,
        "revision_id": workflow.get("revision_id"),
        "version": workflow.get("version"),
        "snapshot_hash": workflow.get("snapshot_hash"),
        "title": workflow.get("title"),
        "goal": workflow.get("goal"),
        "source": workflow.get("source"),
        "import_mode": import_mode,
        "status": "active",
        "selected_step_ids": selected,
        "steps": steps,
        "reference_claims": [],
        "imported_at": now,
    }
    reference["applicability_mapping"] = mapping
    reference["updated_at"] = now
    if existing:
        references = [reference if row.get("reference_id") == reference_id else row for row in references]
    else:
        references.append(reference)
    registry.update({"schema_version": SCHEMA_VERSION, "updated_at": now, "references": references})
    _write_json_atomic(project_references_path(project_path), registry)

    active = [row for row in references if row.get("status") == "active"]
    plan["workflow_references"] = {
        "schema_version": SCHEMA_VERSION,
        "reference_ids": [row.get("reference_id") for row in active],
        "count": len(active),
        "items": [_reference_summary(row) for row in active],
        "updated_at": now,
    }
    save_plan_json(project_path, plan)
    return reference, plan


def list_project_workflow_references(project_path: str, *, compact: bool = False) -> list[dict[str, Any]]:
    rows = [row for row in _project_registry(project_path).get("references") or [] if isinstance(row, dict)]
    rows.sort(key=lambda row: str(row.get("imported_at") or ""), reverse=True)
    return [_reference_summary(row) for row in rows] if compact else rows


def compact_project_workflow_references(project_path: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for reference in list_project_workflow_references(project_path):
        if reference.get("status") != "active":
            continue
        result.append(
            {
                **_reference_summary(reference),
                "steps": [
                    {
                        "id": step.get("id"),
                        "title": step.get("title"),
                        "scientific_purpose": step.get("scientific_purpose"),
                        "required_inputs": step.get("required_inputs"),
                        "expected_outputs": step.get("expected_outputs"),
                        "method": step.get("method"),
                        "applicability_conditions": step.get("applicability_conditions"),
                        "limitations": step.get("limitations"),
                    }
                    for step in (reference.get("steps") or [])[:20]
                    if isinstance(step, dict)
                ],
                "applicability_mapping": reference.get("applicability_mapping") or [],
            }
        )
    return result[:8]


def reconcile_project_workflow_reference_mappings(project_path: str) -> tuple[dict[str, Any] | None, bool]:
    plan = load_plan_json(project_path)
    if not isinstance(plan, dict):
        return None, False
    registry = _project_registry(project_path)
    references = [row for row in registry.get("references") or [] if isinstance(row, dict)]
    nodes = [row for row in plan.get("nodes") or [] if isinstance(row, dict)]
    changed = False
    for reference in references:
        steps = [row for row in reference.get("steps") or [] if isinstance(row, dict)]
        mapping = [
            _match_step(step, nodes, reference_id=str(reference.get("reference_id") or ""))
            for step in steps
        ]
        if mapping != reference.get("applicability_mapping"):
            reference["applicability_mapping"] = mapping
            reference["updated_at"] = _now()
            changed = True
    active = [row for row in references if row.get("status") == "active"]
    summary = {
        "schema_version": SCHEMA_VERSION,
        "count": len(active),
        "items": [_reference_summary(row) for row in active],
        "updated_at": registry.get("updated_at") or _now(),
    }
    current_summary = plan.get("workflow_references") if isinstance(plan.get("workflow_references"), dict) else {}
    if current_summary != summary:
        plan["workflow_references"] = {
            **summary,
            "reference_ids": [row.get("reference_id") for row in active],
        }
        changed = True
    if changed:
        now = _now()
        registry.update({"schema_version": SCHEMA_VERSION, "updated_at": now, "references": references})
        summary["updated_at"] = now
        _write_json_atomic(project_references_path(project_path), registry)
        save_plan_json(project_path, plan)
    return plan, changed
