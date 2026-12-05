from __future__ import annotations

import os
import re
import time
from typing import Any

from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)

INPUT_MANIFEST_SCHEMA_VERSION = 5
_DONE_STATUSES = {"success", "done", "completed", "succeeded"}
_PATH_LIKE_RE = re.compile(
    r"(^\.?\.?[/\\]|\.(?:csv|tsv|txt|json|jsonl|rds|h5ad|h5|mtx|gz|xlsx?|parquet|md|pdf|png|jpe?g|svg|ipynb|r|py)$)",
    re.IGNORECASE,
)


def _text_list(value: Any, *, limit: int = 50) -> list[str]:
    values = value if isinstance(value, list) else ([value] if str(value or "").strip() else [])
    rows: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        rows.append(text)
        if len(rows) >= limit:
            break
    return rows


def _project_data_dir(project_path: str) -> str:
    try:
        from backend.services.biolab.worker.container_runtime_service import (
            resolve_project_data_dir,
        )

        _project_root, data_dir = resolve_project_data_dir(project_path)
        if data_dir:
            return os.path.abspath(data_dir)
    except Exception:
        pass
    return os.path.abspath(project_path)


def _resolve_input_path(project_path: str, raw_path: str) -> tuple[str, bool, bool]:
    value = str(raw_path or "").strip()
    if not value:
        return "", False, False
    data_dir = _project_data_dir(project_path)
    candidates = [value] if os.path.isabs(value) else [
        os.path.join(data_dir, value),
        os.path.join(os.path.abspath(project_path), value),
    ]
    for candidate in candidates:
        normalized = os.path.abspath(candidate)
        if os.path.exists(normalized):
            return value.replace("\\", "/"), True, os.path.isdir(normalized)
    return value.replace("\\", "/"), False, False


def _looks_like_path(value: str) -> bool:
    text = str(value or "").strip()
    if text in {".", ".."} or bool(_PATH_LIKE_RE.search(text)):
        return True
    return bool(
        ("/" in text or "\\" in text)
        and not re.search(r"[\u3400-\u9fff]", text)
        and not re.search(r"\s", text)
    )


def _iter_project_files(project_path: str, *, max_files: int = 300) -> list[str]:
    data_dir = _project_data_dir(project_path)
    if not os.path.isdir(data_dir):
        return []
    rows: list[str] = []
    for root, dirs, files in os.walk(data_dir):
        dirs[:] = sorted(
            value
            for value in dirs
            if value not in {".biolab", ".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
        )
        rel_root = os.path.relpath(root, data_dir)
        depth = 0 if rel_root in {".", ""} else len(rel_root.split(os.sep))
        if depth >= 4:
            dirs[:] = []
        for filename in sorted(files):
            if filename.startswith("."):
                continue
            rows.append(os.path.relpath(os.path.join(root, filename), data_dir).replace(os.sep, "/"))
            if len(rows) >= max_files:
                return rows
    return rows


def _task_text(node: dict[str, Any]) -> str:
    return "\n".join(
        str(node.get(key) or "")
        for key in (
            "label",
            "step_name",
            "scientific_question",
            "objective",
            "instruction",
            "method_hint",
            "description",
            "reasoning",
        )
    )


def _active_finding(plan_data: dict[str, Any]) -> dict[str, Any] | None:
    ledger = plan_data.get("scientific_findings")
    if not isinstance(ledger, dict):
        return None
    active_id = str(ledger.get("active_finding_id") or "").strip()
    findings = [item for item in ledger.get("findings") or [] if isinstance(item, dict)]
    if active_id:
        return next((item for item in findings if str(item.get("id") or "") == active_id), None)
    return findings[-1] if findings else None


def _targets_scientific_finding(node: dict[str, Any]) -> bool:
    text = " ".join(
        str(node.get(key) or "")
        for key in ("id", "label", "scientific_question", "objective")
    )
    return bool(
        re.search(r"(validation|validate|review|robust|sci_navi_bsc_val|验证|复核|稳健性)", text, re.IGNORECASE)
    )


def _requirements_from_block_condition(condition: str) -> list[str]:
    text = str(condition or "").strip().rstrip("。.")
    matches = re.finditer(
        r"(?:^|且对象中|且|，|,)(?:找不到|缺少|没有(?:可用的)?|missing\s+)(.+?)(?=且对象中|且|，|,|无法|导致|$)",
        text,
        re.IGNORECASE,
    )
    return [match.group(1).strip().rstrip("或与及且") for match in matches if match.group(1).strip()]


def _dependency_output_priority(path: str, task_text: str) -> tuple[int, str]:
    normalized = str(path or "").strip()
    name = os.path.basename(normalized).lower()
    task_lower = str(task_text or "").lower()
    if normalized.lower() in task_lower or name in task_lower:
        return (0, name)
    if re.search(r"(task_summary|review_summary|report|conclusion|candidate.*evidence)", name):
        return (1, name)
    if re.search(
        r"(confound|sensitivity|top.*signal|global.*test|pairwise.*test|"
        r"annotation_table|cell_metadata|counts.*proportion|composition|"
        r"seurat.*(?:processed|final)|checkpoint)",
        name,
    ):
        return (2, name)
    if re.search(r"(diagnostic|inventory|candidate_header|session\.ipynb)", name):
        return (8, name)
    if re.search(r"\.(?:rds|h5ad|csv|tsv|txt|md|json)(?:\.gz)?$", name):
        return (3, name)
    return (5, name)


def resolve_task_input_manifest(
    project_path: str,
    node: dict[str, Any],
    *,
    plan_data: dict[str, Any] | None = None,
    freeze: bool = False,
    payload_inputs: list[str] | None = None,
) -> dict[str, Any]:
    """Resolve human input requirements into an auditable task input manifest."""
    plan = plan_data if isinstance(plan_data, dict) else load_plan_json(project_path)
    if not isinstance(plan, dict):
        plan = {"nodes": []}
    task_id = str(node.get("id") or "").strip()
    items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    def add_item(item: dict[str, Any]) -> None:
        key = (str(item.get("kind") or ""), str(item.get("path") or item.get("label") or ""))
        if not key[1] or key in seen_keys:
            return
        seen_keys.add(key)
        item["id"] = f"input_{len(items) + 1}"
        items.append(item)

    contract_requirements = _text_list(node.get("declared_inputs"))
    if not contract_requirements:
        contract_requirements = _text_list(node.get("inputs"))
    if not contract_requirements or contract_requirements == ["."]:
        for condition in _text_list(node.get("block_conditions"), limit=20):
            contract_requirements.extend(
                f"Required: {requirement}"
                for requirement in _requirements_from_block_condition(condition)
            )
    declared_inputs = _text_list(
        [*contract_requirements, *(payload_inputs or [])]
        if payload_inputs is not None
        else contract_requirements
    )
    for value in declared_inputs:
        if _looks_like_path(value):
            path, exists, is_dir = _resolve_input_path(project_path, value)
            add_item(
                {
                    "label": (
                        "Project data folder"
                        if path in {".", "./"}
                        else os.path.basename(path.rstrip("/")) or "Project data folder"
                    ),
                    "kind": "directory" if is_dir else "file",
                    "role": "analysis_input",
                    "source": "explicit",
                    "path": path,
                    "required": True,
                    "status": "found" if exists else "missing",
                    "exists": exists,
                    "reason": "Analysis input explicitly specified by the task card.",
                }
            )
        else:
            add_item(
                {
                    "label": value,
                    "kind": "data_requirement",
                    "role": "required_context",
                    "source": "task_contract",
                    "required": True,
                    "status": "declared",
                    "exists": None,
                    "reason": "A required data object declared by the task; resolved to a file or upstream artifact at execution time.",
                }
            )

    node_map = {
        str(item.get("id") or "").strip(): item
        for item in plan.get("nodes") or []
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    task_text = _task_text(node)
    declared_text = "\n".join(declared_inputs)
    dependency_ids = _text_list(node.get("dependencies"), limit=30)
    dependency_order = {dependency_id: index for index, dependency_id in enumerate(dependency_ids)}
    dependency_ids.sort(
        key=lambda dependency_id: (
            -(
                task_text.count(dependency_id)
                + declared_text.count(dependency_id) * 3
            ),
            -dependency_order.get(dependency_id, 0),
        )
    )
    for dependency_id in dependency_ids:
        dependency = node_map.get(dependency_id)
        if not dependency:
            continue
        outputs = _text_list(dependency.get("outputs"), limit=100)
        candidates = outputs or _text_list(dependency.get("expected_outputs"), limit=100)
        candidates = sorted(
            candidates,
            key=lambda path: _dependency_output_priority(path, task_text),
        )[:12]
        dependency_done = str(dependency.get("status") or "").strip().lower() in _DONE_STATUSES
        for value in candidates:
            path, exists, is_dir = _resolve_input_path(project_path, value)
            add_item(
                {
                    "label": os.path.basename(path.rstrip("/")) or path,
                    "kind": "upstream_artifact",
                    "role": "analysis_input",
                    "source": "dependency",
                    "producer_task_id": dependency_id,
                    "path": path,
                    "required": True,
                    "status": "found" if exists else ("missing" if dependency_done else "deferred"),
                    "exists": exists,
                    "reason": f"Artifact from upstream task {dependency_id}.",
                }
            )

    haystack = _task_text(node)
    haystack_lower = haystack.lower()
    for relative_path in _iter_project_files(project_path):
        basename = os.path.basename(relative_path)
        if relative_path not in haystack and relative_path.lower() not in haystack_lower and basename.lower() not in haystack_lower:
            continue
        add_item(
            {
                "label": basename,
                "kind": "file",
                "role": "analysis_input",
                "source": "task_text_inference",
                "path": relative_path,
                "required": False,
                "status": "found",
                "exists": True,
                "reason": "This project file is referenced in the task description.",
            }
        )
        if len(items) >= 50:
            break

    active_finding = _active_finding(plan)
    if active_finding and _targets_scientific_finding(node):
        finding_id = str(active_finding.get("id") or "").strip()
        statement = str(active_finding.get("statement") or active_finding.get("title") or finding_id).strip()
        add_item(
            {
                "label": statement[:180] or finding_id,
                "kind": "scientific_finding",
                "role": "target_claim",
                "source": "scientific_findings",
                "finding_id": finding_id,
                "required": True,
                "status": "found",
                "exists": True,
                "reason": "The scientific claim this task is intended to answer or validate.",
            }
        )

    runtime_items = [
        item
        for item in items
        if item.get("path") and item.get("kind") in {"file", "directory", "upstream_artifact"}
    ]
    if not runtime_items:
        _path, exists, _is_dir = _resolve_input_path(project_path, ".")
        add_item(
            {
                "label": "Project data and analysis context",
                "kind": "project_context",
                "role": "discovery_scope",
                "source": "project_workspace",
                "path": ".",
                "required": True,
                "status": "found" if exists else "missing",
                "exists": exists,
                "reason": "No single file is bound to this task. The Specialist will resolve inputs within the current project.",
            }
        )

    missing_required = [item for item in items if item.get("required") and item.get("status") == "missing"]
    deferred_required = [item for item in items if item.get("required") and item.get("status") == "deferred"]
    manifest_status = "missing" if missing_required else ("partial" if deferred_required else "ready")
    now_ms = int(time.time() * 1000)
    manifest = {
        "schema_version": INPUT_MANIFEST_SCHEMA_VERSION,
        "task_id": task_id,
        "status": manifest_status,
        "resolution_mode": "frozen" if freeze else "preview",
        "items": items[:60],
        "resolved_at": now_ms,
    }
    if freeze:
        manifest["frozen_at"] = now_ms
    return manifest


def manifest_execution_inputs(manifest: dict[str, Any] | None) -> list[str]:
    if not isinstance(manifest, dict):
        return []
    rows: list[str] = []
    for item in manifest.get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("kind") not in {"file", "directory", "upstream_artifact", "project_context"}:
            continue
        path = str(item.get("path") or "").strip()
        if path and path not in rows:
            rows.append(path)
    return rows[:50]


def freeze_task_input_manifest(
    project_path: str,
    task_id: str,
    *,
    payload_inputs: list[str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    plan = load_plan_json(project_path)
    if not isinstance(plan, dict):
        return None, None, False
    node = next(
        (
            item
            for item in plan.get("nodes") or []
            if isinstance(item, dict) and str(item.get("id") or "").strip() == str(task_id or "").strip()
        ),
        None,
    )
    if not isinstance(node, dict):
        return None, plan, False
    manifest = resolve_task_input_manifest(
        project_path,
        node,
        plan_data=plan,
        freeze=True,
        payload_inputs=payload_inputs,
    )
    node["resolved_input_manifest"] = manifest
    node["inputs"] = manifest_execution_inputs(manifest)
    node["input_contract_version"] = INPUT_MANIFEST_SCHEMA_VERSION
    save_plan_json(project_path, plan)
    return manifest, plan, True


def reconcile_task_input_manifests(project_path: str) -> tuple[dict[str, Any] | None, bool]:
    """Backfill input manifests without pretending historical tasks had a frozen snapshot."""
    plan = load_plan_json(project_path)
    if not isinstance(plan, dict):
        return None, False
    changed = False
    for node in plan.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        existing_manifest = node.get("resolved_input_manifest") if isinstance(node.get("resolved_input_manifest"), dict) else {}
        resolution_mode = str(existing_manifest.get("resolution_mode") or "").strip()
        manifest_version = int(existing_manifest.get("schema_version") or 0)
        valid_finding_ids = {
            str(item.get("id") or "").strip()
            for item in ((plan.get("scientific_findings") or {}).get("findings") or [])
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        } if isinstance(plan.get("scientific_findings"), dict) else set()
        manifest_finding_ids = {
            str(item.get("finding_id") or "").strip()
            for item in existing_manifest.get("items") or []
            if isinstance(item, dict) and str(item.get("finding_id") or "").strip()
        }
        has_invalid_finding_ref = bool(manifest_finding_ids - valid_finding_ids)
        if existing_manifest and resolution_mode == "frozen":
            continue
        if existing_manifest and manifest_version >= INPUT_MANIFEST_SCHEMA_VERSION and not has_invalid_finding_ref:
            continue
        manifest = resolve_task_input_manifest(project_path, node, plan_data=plan)
        status = str(node.get("status") or "").strip().lower()
        if status in _DONE_STATUSES:
            manifest["resolution_mode"] = "reconstructed"
            manifest["reconstruction_note"] = (
                "Reconstructed from historical task definitions, dependencies, and current artifacts; not the frozen input snapshot for that execution."
            )
        else:
            node["inputs"] = manifest_execution_inputs(manifest)
        node["resolved_input_manifest"] = manifest
        node["input_contract_version"] = INPUT_MANIFEST_SCHEMA_VERSION
        changed = True
    if changed:
        save_plan_json(project_path, plan)
    return plan, changed
