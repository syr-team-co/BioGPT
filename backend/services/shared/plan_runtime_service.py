from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

from backend.services.biolab.workspace.workspace_bundle_service import (
    append_artifact_record,
    load_plan_json,
    save_plan_json,
)


@dataclass(frozen=True)
class PlanUpdateResult:
    ok: bool
    reason: str
    updated: bool
    plan_data: dict[str, Any] | None
    added_outputs: tuple[str, ...] = ()


def _ensure_nodes(plan_data: dict[str, Any]) -> list[dict[str, Any]] | None:
    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list):
        return None
    return nodes


def _normalize_output_list(output_files: list[str] | None) -> list[str]:
    if not output_files:
        return []
    seen: set[str] = set()
    normalized: list[str] = []
    for item in output_files:
        value = str(item).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


_ERROR_STATUSES = {"error", "failed", "blocked"}
_SUCCESS_STATUSES = {"success", "succeeded", "completed", "done"}
_PLANNED_STATUSES = {"proposed", "accepted", "idle", "pending", "ready", ""}


def _compute_plan_status(nodes: list) -> str:
    """Derive overall plan status from node statuses."""
    statuses = [str(n.get("status") or "").strip().lower() for n in nodes if isinstance(n, dict)]
    if not statuses:
        return "idle"
    if "running" in statuses:
        return "running"
    if any(status in _ERROR_STATUSES for status in statuses):
        return "error"
    if all(status in _SUCCESS_STATUSES for status in statuses):
        return "success"
    if any(status == "accepted" for status in statuses):
        return "accepted"
    if all(status in _PLANNED_STATUSES for status in statuses):
        return "proposed"
    return "idle"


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

    normalized = raw.replace("\\", "/")
    if normalized.startswith("/mnt/"):
        parts = normalized.split("/", 3)
        if len(parts) >= 4 and len(parts[2]) == 1:
            win_tail = parts[3].replace("/", "\\")
            add(f"{parts[2].upper()}:\\{win_tail}")
    elif len(raw) > 2 and raw[1] == ":":
        drive = raw[0].lower()
        suffix = raw[2:].replace("\\", "/")
        if suffix and not suffix.startswith("/"):
            suffix = "/" + suffix
        add(f"/mnt/{drive}{suffix}")

    return candidates


def _merge_outputs(
    existing_outputs: list[str],
    normalized_outputs: list[str],
) -> tuple[list[str], list[str]]:
    merged_outputs = existing_outputs[:]
    added_outputs: list[str] = []
    seen = set(existing_outputs)
    for item in normalized_outputs:
        if item in seen:
            continue
        seen.add(item)
        merged_outputs.append(item)
        added_outputs.append(item)
    return merged_outputs, added_outputs


def _resolve_node_outputs(
    node: dict[str, Any],
    normalized_outputs: list[str],
    *,
    append_outputs: bool,
) -> tuple[list[str], list[str]]:
    existing_outputs = [str(item) for item in (node.get("outputs") or [])]
    if append_outputs:
        return _merge_outputs(existing_outputs, normalized_outputs)
    added_outputs = [item for item in normalized_outputs if item not in existing_outputs]
    return normalized_outputs, added_outputs


def _propagate_node_outputs(
    nodes: list[dict[str, Any]],
    node_id: str,
    propagated_files: list[str],
) -> bool:
    updated = False
    for downstream in nodes:
        deps = downstream.get("dependencies") or []
        if node_id not in deps:
            continue

        current_inputs = [str(item) for item in (downstream.get("inputs") or [])]
        to_add = [item for item in propagated_files if item not in current_inputs]
        if not to_add:
            continue

        clean_inputs = [item for item in current_inputs if "Pending" not in item]
        new_inputs = clean_inputs + to_add
        if downstream.get("inputs") != new_inputs:
            downstream["inputs"] = new_inputs
            updated = True
    return updated


def apply_node_runtime_update(
    plan_data: dict[str, Any],
    node_id: str,
    *,
    status: str | None = None,
    error_log: str | None = None,
    clear_error: bool = False,
    output_files: list[str] | None = None,
    append_outputs: bool = False,
    propagate_outputs: bool = False,
    extra_fields: dict[str, Any] | None = None,
) -> tuple[bool, list[str]]:
    nodes = _ensure_nodes(plan_data)
    if nodes is None:
        return False, []

    node = next((n for n in nodes if n.get("id") == node_id), None)
    if not node:
        return False, []

    updated = False
    added_outputs: list[str] = []

    if status is not None and node.get("status") != status:
        node["status"] = status
        updated = True

    if clear_error and node.get("error_log"):
        node["error_log"] = ""
        updated = True

    if error_log is not None:
        clipped = str(error_log)[-1000:]
        if node.get("error_log") != clipped:
            node["error_log"] = clipped
            updated = True

    normalized_outputs = _normalize_output_list(output_files)
    if output_files is not None:
        resolved_outputs, added_outputs = _resolve_node_outputs(
            node,
            normalized_outputs,
            append_outputs=append_outputs,
        )
        if node.get("outputs") != resolved_outputs:
            node["outputs"] = resolved_outputs
            updated = True

    if extra_fields:
        for key, value in extra_fields.items():
            if node.get(key) != value:
                node[key] = value
                updated = True

    if propagate_outputs and normalized_outputs:
        propagated_files = node.get("outputs") or normalized_outputs
        updated = _propagate_node_outputs(nodes, node_id, propagated_files) or updated

    # 重算全局 plan_status
    new_plan_status = _compute_plan_status(nodes)
    if plan_data.get("plan_status") != new_plan_status:
        plan_data["plan_status"] = new_plan_status
        updated = True

    return updated, added_outputs


def update_plan_node_runtime(
    db_session=None,
    project_plan_model=None,
    *,
    project_path: str,
    node_id: str,
    status: str | None = None,
    error_log: str | None = None,
    clear_error: bool = False,
    output_files: list[str] | None = None,
    append_outputs: bool = False,
    propagate_outputs: bool = False,
    extra_fields: dict[str, Any] | None = None,
) -> PlanUpdateResult:
    try:
        plan_data = load_plan_json(project_path)
        if not plan_data:
            return PlanUpdateResult(False, "plan_not_found", False, None, ())

        nodes = _ensure_nodes(plan_data)
        if nodes is None:
            return PlanUpdateResult(False, "invalid_plan_nodes", False, None, ())
        if not any(n.get("id") == node_id for n in nodes):
            return PlanUpdateResult(False, "node_not_found", False, plan_data, ())

        updated, added_outputs = apply_node_runtime_update(
            plan_data,
            node_id,
            status=status,
            error_log=error_log,
            clear_error=clear_error,
            output_files=output_files,
            append_outputs=append_outputs,
            propagate_outputs=propagate_outputs,
            extra_fields=extra_fields,
        )

        if updated:
            save_plan_json(project_path, plan_data)

            status_norm = str(status or "").strip().lower()
            if status_norm in {"success", "succeeded", "completed"}:
                node_outputs = None
                expected_outputs = None
                for node in (plan_data.get("nodes") or []):
                    if isinstance(node, dict) and str(node.get("id") or "") == str(node_id):
                        node_outputs = node.get("outputs") if isinstance(node.get("outputs"), list) else []
                        expected_outputs = (
                            node.get("expected_outputs")
                            if isinstance(node.get("expected_outputs"), list)
                            else None
                        )
                        break
                if node_outputs:
                    record = {
                        "timestamp": int(time.time() * 1000),
                        "node_id": str(node_id),
                        "status": "success",
                        "outputs": node_outputs,
                    }
                    if expected_outputs:
                        record["expected_outputs"] = expected_outputs
                    append_artifact_record(project_path, record)

        return PlanUpdateResult(True, "ok", updated, plan_data, tuple(added_outputs))
    except Exception as e:
        if db_session is not None:
            try:
                db_session.rollback()
            except Exception:
                pass
        return PlanUpdateResult(False, str(e), False, None, ())
