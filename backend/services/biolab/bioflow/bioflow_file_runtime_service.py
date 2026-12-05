from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any

from backend.services.biolab.task_identity_service import ensure_plan_task_identities
from backend.services.biolab.workspace.workflow_branch_tree_service import (
    DEFAULT_BRANCH,
    attach_run_to_branch,
    get_branch_latest_run_id,
)
from backend.services.biolab.workspace.workflow_run_bundle_service import (
    _append_jsonl_rows,
    _last_jsonl_id,
    _project_key,
    _project_path_candidates,
    _read_json,
    _runtime_index_path,
    _write_json_atomic,
    _write_jsonl_atomic,
    load_latest_run_summary,
    load_run_artifacts_bundle,
    load_run_events_bundle,
    load_run_graph_bundle,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import (
    biolab_dir,
    run_approvals_path,
    run_artifacts_path,
    run_events_path,
    run_file_path,
    run_node_runs_dir_path,
)
from backend.services.shared.plan_normalization_service import ensure_plan_worker_assignments
from backend.services.shared.plan_runtime_service import update_plan_node_runtime

RUN_STATES = {
    "READY",
    "RUNNING",
    "PAUSED",
    "WAITING_APPROVAL",
    "FAILED",
    "CANCELLED",
    "SUCCEEDED",
}
NODE_STATES = {
    "PENDING",
    "BLOCKED",
    "QUEUED",
    "RUNNING",
    "WAITING_APPROVAL",
    "SUCCEEDED",
    "FAILED",
    "SKIPPED",
    "CANCELLED",
}
GATE_NODE_TYPES = {"approval_gate", "param_gate", "quality_gate"}
TERMINAL_NODE_STATES = {"SUCCEEDED", "FAILED", "SKIPPED", "CANCELLED"}
RUN_TRANSITIONS = {
    "READY": {"RUNNING", "CANCELLED"},
    "RUNNING": {"PAUSED", "WAITING_APPROVAL", "FAILED", "CANCELLED", "SUCCEEDED"},
    "WAITING_APPROVAL": {"RUNNING", "PAUSED", "FAILED", "CANCELLED"},
    "PAUSED": {"RUNNING", "CANCELLED"},
    "FAILED": set(),
    "CANCELLED": set(),
    "SUCCEEDED": set(),
}


class ServiceResult:
    def __init__(self, ok: bool, code: int, message: str, data: dict[str, Any] | None = None):
        self.ok = ok
        self.code = code
        self.message = message
        self.data = data or {}


def _now() -> datetime:
    return datetime.now()


def _now_iso() -> str:
    return _now().isoformat()


def _deepcopy_json(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _normalize_worker_key(value: Any) -> str:
    return re.sub(r"[\s._-]+", "", str(value or "").strip().lower())


def _coerce_positive_int(value: Any) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _infer_node_type(node: dict[str, Any]) -> str:
    worker_type = str(node.get("worker_type") or "").lower()
    explicit = str(node.get("node_type") or "").lower()
    if explicit in GATE_NODE_TYPES:
        return explicit
    if worker_type in {"human", "approval", "review"}:
        return "approval_gate"
    if "approve" in worker_type:
        return "approval_gate"
    return "task"


def _safe_node_filename(node_id: str) -> str:
    safe = re.sub(r"[^\w.-]+", "_", str(node_id or "").strip()).strip("._")
    return safe or "node"


def _node_run_file(project_path: str, run_id: int, node_id: str) -> str:
    return os.path.join(run_node_runs_dir_path(project_path, run_id), f"{_safe_node_filename(node_id)}.json")


def _read_node_attempts(project_path: str, run_id: int, node_id: str) -> dict[str, Any]:
    payload = _read_json(_node_run_file(project_path, run_id, node_id))
    if isinstance(payload, dict):
        return payload
    return {"node_id": str(node_id), "latest": None, "attempts": []}


def _write_node_attempts(project_path: str, run_id: int, node_id: str, payload: dict[str, Any]) -> None:
    _write_json_atomic(_node_run_file(project_path, run_id, node_id), payload)


def _append_event(
    project_path: str,
    run_id: int,
    *,
    event_type: str,
    node_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    events_path = run_events_path(project_path, run_id)
    event = {
        "id": _last_jsonl_id(events_path) + 1,
        "run_id": int(run_id),
        "node_id": node_id,
        "event_type": str(event_type or "").upper(),
        "payload": payload or {},
        "created_at": _now_iso(),
    }
    _append_jsonl_rows(events_path, [event])
    return event


def _read_approvals(project_path: str, run_id: int) -> list[dict[str, Any]]:
    payload = _read_json(run_approvals_path(project_path, run_id))
    return payload if isinstance(payload, list) else []


def _write_approvals(project_path: str, run_id: int, approvals: list[dict[str, Any]]) -> None:
    _write_json_atomic(run_approvals_path(project_path, run_id), approvals)


def _append_artifact_rows(project_path: str, run_id: int, rows_to_add: list[dict[str, Any]]) -> None:
    artifacts_path = run_artifacts_path(project_path, run_id)
    next_id = _last_jsonl_id(artifacts_path) + 1
    rows: list[dict[str, Any]] = []
    for row in rows_to_add:
        item = dict(row)
        item["id"] = next_id
        next_id += 1
        rows.append(item)
    _append_jsonl_rows(artifacts_path, rows)


def _load_run_bundle(run_id: int) -> dict[str, Any] | None:
    payload = load_run_graph_bundle(int(run_id))
    return payload if isinstance(payload, dict) else None


def _save_run_bundle(project_path: str, run_id: int, bundle: dict[str, Any]) -> None:
    bundle.pop("_storage_project_path", None)
    bundle["synced_at"] = _now_iso()
    _write_json_atomic(run_file_path(project_path, run_id), bundle)

    index_payload = _read_json(_runtime_index_path())
    if not isinstance(index_payload, dict):
        index_payload = {}
    by_run_id = index_payload.get("by_run_id")
    latest_by_project = index_payload.get("latest_by_project")
    if not isinstance(by_run_id, dict):
        by_run_id = {}
    if not isinstance(latest_by_project, dict):
        latest_by_project = {}

    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    summary = {
        "run_id": int(run_meta.get("id") or run_id),
        "definition_id": int((bundle.get("definition") or {}).get("id") or 0) or None,
        "project_path": project_path,
        "branch_name": run_meta.get("branch_name") or DEFAULT_BRANCH,
        "parent_run_id": run_meta.get("parent_run_id"),
        "state": str(run_meta.get("state") or "").strip(),
        "created_at": run_meta.get("created_at"),
        "started_at": run_meta.get("started_at"),
        "finished_at": run_meta.get("finished_at"),
        "synced_at": bundle.get("synced_at"),
    }
    by_run_id[str(run_id)] = summary
    for candidate in _project_path_candidates(project_path):
        project_key = _project_key(candidate)
        current_latest = latest_by_project.get(project_key)
        current_latest_id = int(current_latest.get("run_id") or 0) if isinstance(current_latest, dict) else 0
        if current_latest_id <= int(run_id):
            latest_by_project[project_key] = summary
    index_payload["by_run_id"] = by_run_id
    index_payload["latest_by_project"] = latest_by_project
    _write_json_atomic(_runtime_index_path(), index_payload)


def _allocate_run_id() -> int:
    index_payload = _read_json(_runtime_index_path())
    if not isinstance(index_payload, dict):
        index_payload = {}
    by_run_id = index_payload.get("by_run_id")
    if not isinstance(by_run_id, dict):
        by_run_id = {}
    next_run_id = int(index_payload.get("next_run_id") or 0)
    if next_run_id <= 0:
        next_run_id = max([int(k) for k in by_run_id.keys() if str(k).isdigit()] + [0]) + 1
    run_id = next_run_id
    index_payload["next_run_id"] = run_id + 1
    index_payload["by_run_id"] = by_run_id
    _write_json_atomic(_runtime_index_path(), index_payload)
    return run_id


def _build_worker_bindings(plan_data: dict[str, Any]) -> list[dict[str, Any]]:
    bindings: list[dict[str, Any]] = []
    roster = plan_data.get("team_roster")
    if not isinstance(roster, list):
        return bindings
    for item in roster:
        if not isinstance(item, dict):
            continue
        worker_type = str(item.get("worker_type") or "").strip()
        if not worker_type:
            continue
        bindings.append(
            {
                "roster_entry_id": item.get("roster_entry_id"),
                "worker_type": worker_type,
                "worker_name": item.get("worker_name"),
                "worker_id": item.get("worker_id"),
                "binding_source": item.get("binding_source"),
                "persona_prompt": item.get("persona_prompt"),
            }
        )
    return bindings


def _plan_node_status_to_state(status: Any) -> str | None:
    """Map persisted plan card status into runtime node state.

    When a new task is appended to an existing plan, older cards may already be
    terminal in plan.json. If a fresh runtime run initializes every card as
    PENDING, graph polling makes completed cards look unresolved and the overall
    run never reaches a sensible terminal state after the newly-run card ends.
    """
    normalized = str(status or "").strip().lower()
    if normalized in {"success", "done", "completed", "succeeded"}:
        return "SUCCEEDED"
    if normalized in {"error", "failed", "blocked"}:
        return "FAILED"
    if normalized in {"cancelled", "canceled", "skipped"}:
        return "CANCELLED"
    if normalized in {"running", "queued"}:
        return "PENDING"
    return None


def _build_nodes_and_edges(
    plan_data: dict[str, Any],
    *,
    previous_nodes: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    previous_map = {
        str(item.get("id") or "").strip(): item
        for item in (previous_nodes or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    raw_nodes = plan_data.get("nodes")
    if not isinstance(raw_nodes, list):
        return nodes, edges

    now = _now_iso()
    for idx, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict):
            continue
        node_id = str(raw.get("id") or f"node_{idx + 1}").strip()
        prev = previous_map.get(node_id) or {}
        initial_state = str(prev.get("state") or _plan_node_status_to_state(raw.get("status")) or "PENDING").upper()
        is_initial_terminal = initial_state in TERMINAL_NODE_STATES
        node = {
            "id": node_id,
            "label": str(raw.get("label") or node_id),
            "node_type": _infer_node_type(raw),
            "worker_type": str(raw.get("worker_type") or "").strip(),
            "instruction": raw.get("instruction"),
            "inputs": raw.get("inputs") or [],
            "outputs": raw.get("outputs") or [],
            "expected_outputs": raw.get("expected_outputs") or [],
            "output_dir": raw.get("output_dir"),
            "dependencies": raw.get("dependencies") or [],
            "selected_roster_entry_id": raw.get("selected_roster_entry_id"),
            "selected_worker_id": raw.get("selected_worker_id"),
            "selected_worker_name": raw.get("selected_worker_name"),
            "binding_locked": raw.get("binding_locked"),
            "state": initial_state,
            "attempt": int(prev.get("attempt") or 1),
            "error_message": prev.get("error_message"),
            "worker_id": prev.get("worker_id") or raw.get("selected_worker_id"),
            "started_at": prev.get("started_at") or (now if is_initial_terminal else None),
            "ended_at": prev.get("ended_at") or (now if is_initial_terminal else None),
            "updated_at": prev.get("updated_at") or (now if is_initial_terminal else None),
        }
        nodes.append(node)

        for dep in (raw.get("dependencies") or []):
            dep_id = str(dep or "").strip()
            if dep_id:
                edges.append({"from": dep_id, "to": node_id, "condition": None})

    return nodes, edges


def _get_node(bundle: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    for item in (bundle.get("nodes") or []):
        if isinstance(item, dict) and str(item.get("id") or "").strip() == str(node_id).strip():
            return item
    return None


def _read_node_state_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("id") or "").strip(): item
        for item in (bundle.get("nodes") or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }


def _build_successor_map(bundle: dict[str, Any]) -> dict[str, set[str]]:
    successor_map: dict[str, set[str]] = {}
    for edge in (bundle.get("edges") or []):
        if not isinstance(edge, dict):
            continue
        from_node = str(edge.get("from") or "").strip()
        to_node = str(edge.get("to") or "").strip()
        if from_node and to_node:
            successor_map.setdefault(from_node, set()).add(to_node)
    return successor_map


def _create_initial_attempt_files(project_path: str, run_id: int, nodes: list[dict[str, Any]]) -> None:
    for node in nodes:
        state = str(node.get("state") or "PENDING").upper()
        row = {
            "attempt": int(node.get("attempt") or 1),
            "state": state,
            "worker_id": node.get("worker_id"),
            "error_message": node.get("error_message"),
            "inputs": node.get("inputs") or [],
            "outputs": (node.get("outputs") or []) if state == "SUCCEEDED" else [],
            "started_at": node.get("started_at"),
            "ended_at": node.get("ended_at"),
            "updated_at": node.get("updated_at") or _now_iso(),
        }
        payload = {"node_id": node["id"], "latest": row, "attempts": [row]}
        _write_node_attempts(project_path, run_id, node["id"], payload)


def _worker_profiles(bundle: dict[str, Any]) -> dict[str, Any]:
    profiles: dict[str, Any] = {"by_type": {}, "by_type_counts": {}, "by_entry_id": {}, "by_worker_id": {}}
    roster = ((bundle.get("definition") or {}).get("source_plan_json") or {}).get("team_roster")
    if not isinstance(roster, list):
        return profiles
    for item in roster:
        if not isinstance(item, dict):
            continue
        worker_type = _normalize_worker_key(item.get("worker_type"))
        roster_entry_id = str(item.get("roster_entry_id") or "").strip()
        worker_id = str(item.get("worker_id") or "").strip()
        if roster_entry_id:
            profiles["by_entry_id"][roster_entry_id] = item
        if worker_id and worker_id not in {"0", ""}:
            profiles["by_worker_id"][worker_id] = item
        if worker_type:
            profiles["by_type_counts"][worker_type] = int(profiles["by_type_counts"].get(worker_type) or 0) + 1
            if worker_type not in profiles["by_type"]:
                profiles["by_type"][worker_type] = item
    return profiles


def _select_worker_profile(
    profiles: dict[str, Any],
    *,
    worker_type: str,
    roster_entry_id: str,
    worker_id: int,
) -> dict[str, Any]:
    if roster_entry_id:
        profile = profiles["by_entry_id"].get(roster_entry_id)
        if isinstance(profile, dict):
            return profile
    if worker_id > 0:
        profile = profiles["by_worker_id"].get(str(worker_id))
        if isinstance(profile, dict):
            return profile

    worker_type_key = _normalize_worker_key(worker_type)
    if int(profiles.get("by_type_counts", {}).get(worker_type_key) or 0) <= 1:
        profile = profiles["by_type"].get(worker_type_key)
        if isinstance(profile, dict):
            return profile
    return {}


def _find_source_plan_node(bundle: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    definition = bundle.get("definition") if isinstance(bundle.get("definition"), dict) else {}
    source_plan = definition.get("source_plan_json") if isinstance(definition.get("source_plan_json"), dict) else {}
    raw_nodes = source_plan.get("nodes") if isinstance(source_plan.get("nodes"), list) else []
    node_id = str(node_id or "").strip()
    if not node_id:
        return None
    for raw in raw_nodes:
        if isinstance(raw, dict) and str(raw.get("id") or "").strip() == node_id:
            return raw
    return None


def _build_worker_payload(bundle: dict[str, Any], node: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    source_node = _find_source_plan_node(bundle, str(node.get("id") or "").strip()) or {}
    worker_type = str(node.get("worker_type") or source_node.get("worker_type") or "").strip()
    instruction = str(node.get("instruction") or source_node.get("instruction") or "").strip()
    if not worker_type:
        return None, f"node {node.get('id')} missing worker_type"
    if not instruction:
        return None, f"node {node.get('id')} missing instruction"

    profiles = _worker_profiles(bundle)
    selected_roster_entry_id = str(node.get("selected_roster_entry_id") or "").strip()
    selected_worker_name = str(node.get("selected_worker_name") or "").strip()
    selected_worker_id = _coerce_positive_int(node.get("selected_worker_id"))
    profile = _select_worker_profile(
        profiles,
        worker_type=worker_type,
        roster_entry_id=selected_roster_entry_id,
        worker_id=selected_worker_id,
    )

    payload = {
        "task_id": str(node.get("id") or "").strip(),
        "instruction": instruction,
        "worker_type": worker_type,
        "inputs": node.get("inputs") or source_node.get("inputs") or [],
        "current_folder": str(run_meta.get("project_path") or "").strip(),
        "persona_prompt": str(profile.get("persona_prompt") or f"You are a helpful expert in {worker_type}."),
        "execution_mode": "auto",
        "run_id": int(run_meta.get("id") or 0),
    }
    if selected_roster_entry_id:
        payload["selected_roster_entry_id"] = selected_roster_entry_id
    worker_name = selected_worker_name or str(profile.get("worker_name") or "").strip()
    if worker_name:
        payload["worker_name"] = worker_name
    worker_id = selected_worker_id or _coerce_positive_int(profile.get("worker_id"))
    if worker_id > 0:
        payload["worker_id"] = worker_id
    if node.get("output_dir"):
        payload["output_dir"] = node.get("output_dir")
    return payload, None


def create_run_from_payload(session, payload: dict[str, Any]) -> ServiceResult:
    try:
        project_path = str(payload.get("project_path") or "").strip()
        if not project_path:
            return ServiceResult(False, 400, "project_path is required")
        if not biolab_dir(project_path):
            return ServiceResult(False, 400, "project_path must be a valid project subfolder")
        plan_data = payload.get("plan")
        if plan_data is None:
            plan_data = load_plan_json(project_path)
        if not isinstance(plan_data, dict):
            return ServiceResult(False, 400, "project_path has no project plan; provide plan in payload")
        if ensure_plan_task_identities(plan_data, project_path=project_path):
            save_plan_json(project_path, plan_data)
        if session is not None:
            ensure_plan_worker_assignments(plan_data, db_session=session)

        branch_name = str(payload.get("branch_name") or DEFAULT_BRANCH).strip() or DEFAULT_BRANCH
        parent_run_id_raw = payload.get("parent_run_id")
        try:
            parent_run_id = int(parent_run_id_raw or 0) or None
        except (TypeError, ValueError):
            parent_run_id = None
        if parent_run_id is None:
            parent_run_id = get_branch_latest_run_id(project_path, branch_name)

        run_id = _allocate_run_id()
        definition_name = str(payload.get("definition_name") or "BioLab Workflow").strip()
        definition_version = str(payload.get("definition_version") or _now().strftime("v%Y%m%d%H%M%S")).strip()
        nodes, edges = _build_nodes_and_edges(plan_data)

        bundle = {
            "run": {
                "id": run_id,
                "definition_id": run_id,
                "project_path": project_path,
                "branch_name": branch_name,
                "parent_run_id": parent_run_id,
                "state": "READY",
                "created_at": _now_iso(),
                "started_at": None,
                "finished_at": None,
                "last_error": None,
            },
            "definition": {
                "id": run_id,
                "definition_name": definition_name,
                "definition_version": definition_version,
                "branch_name": branch_name,
                "source_plan_json": _deepcopy_json(plan_data),
            },
            "nodes": nodes,
            "edges": edges,
            "worker_bindings": _build_worker_bindings(plan_data),
            "synced_at": _now_iso(),
        }

        _create_initial_attempt_files(project_path, run_id, nodes)
        _write_jsonl_atomic(run_events_path(project_path, run_id), [])
        _write_jsonl_atomic(run_artifacts_path(project_path, run_id), [])
        _write_approvals(project_path, run_id, [])
        _append_event(
            project_path,
            run_id,
            event_type="RUN_CREATED",
            payload={
                "definition_id": run_id,
                "definition_version": definition_version,
                "branch_name": branch_name,
                "parent_run_id": parent_run_id,
                "node_count": len(nodes),
                "edge_count": len(edges),
            },
        )
        _save_run_bundle(project_path, run_id, bundle)
        attach_run_to_branch(
            project_path,
            run_id=run_id,
            branch_name=branch_name,
            parent_run_id=parent_run_id,
        )
        return ServiceResult(
            True,
            200,
            "run created",
            {
                "run_id": run_id,
                "definition_id": run_id,
                "definition_version": definition_version,
                "branch_name": branch_name,
                "parent_run_id": parent_run_id,
                "project_path": project_path,
                "node_count": len(nodes),
                "edge_count": len(edges),
                "state": "READY",
            },
        )
    except Exception as exc:
        return ServiceResult(False, 400, str(exc))


def get_latest_run_by_project(session, project_path: str, branch_name: str | None = None) -> ServiceResult:
    if not str(project_path or "").strip():
        return ServiceResult(False, 400, "project_path is required")
    summary = None
    branch_requested = bool(str(branch_name or "").strip())
    if branch_requested:
        branch_run_id = get_branch_latest_run_id(project_path, branch_name)
        if branch_run_id:
            bundle = load_run_graph_bundle(branch_run_id) or {}
            run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
            definition = bundle.get("definition") if isinstance(bundle.get("definition"), dict) else {}
            if run_meta:
                summary = {
                    "run_id": branch_run_id,
                    "definition_id": definition.get("id"),
                    "project_path": run_meta.get("project_path") or project_path,
                    "branch_name": run_meta.get("branch_name") or branch_name,
                    "parent_run_id": run_meta.get("parent_run_id"),
                    "state": run_meta.get("state"),
                    "created_at": run_meta.get("created_at"),
                    "started_at": run_meta.get("started_at"),
                    "finished_at": run_meta.get("finished_at"),
                    "synced_at": bundle.get("synced_at"),
                }
    if summary is None and not branch_requested:
        summary = load_latest_run_summary(project_path)
    if not isinstance(summary, dict):
        return ServiceResult(False, 404, "run not found for project")
    return ServiceResult(True, 200, "ok", summary)


def _refresh_run_state(bundle: dict[str, Any]) -> str:
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    node_states = [str(item.get("state") or "") for item in (bundle.get("nodes") or []) if isinstance(item, dict)]
    current_state = str(run_meta.get("state") or "").upper()
    if current_state == "CANCELLED":
        run_meta["state"] = "CANCELLED"
        bundle["run"] = run_meta
        return "CANCELLED"
    next_state = current_state
    if node_states:
        if any(state == "FAILED" for state in node_states):
            next_state = "FAILED"
            run_meta["last_error"] = "one or more nodes failed"
            run_meta["finished_at"] = _now_iso()
        elif all(state in {"SUCCEEDED", "SKIPPED", "CANCELLED"} for state in node_states):
            next_state = "CANCELLED" if any(state == "CANCELLED" for state in node_states) else "SUCCEEDED"
            run_meta["finished_at"] = _now_iso()
        elif any(state == "WAITING_APPROVAL" for state in node_states):
            next_state = "WAITING_APPROVAL"
        elif current_state not in {"PAUSED", "CANCELLED"}:
            next_state = "RUNNING"
    run_meta["state"] = next_state
    bundle["run"] = run_meta
    return next_state


def _evaluate_ready_nodes(bundle: dict[str, Any], project_path: str, run_id: int) -> list[str]:
    nodes = [item for item in (bundle.get("nodes") or []) if isinstance(item, dict)]
    node_map = {str(item.get("id") or "").strip(): item for item in nodes}
    predecessor_map: dict[str, set[str]] = {}
    for edge in (bundle.get("edges") or []):
        if not isinstance(edge, dict):
            continue
        to_node = str(edge.get("to") or "").strip()
        from_node = str(edge.get("from") or "").strip()
        if to_node and from_node:
            predecessor_map.setdefault(to_node, set()).add(from_node)

    approvals = _read_approvals(project_path, run_id)
    queued_nodes: list[str] = []
    for node in nodes:
        node_id = str(node.get("id") or "").strip()
        state = str(node.get("state") or "").upper()
        if state in {"RUNNING", "QUEUED", "SUCCEEDED", "FAILED", "SKIPPED", "WAITING_APPROVAL", "CANCELLED"}:
            continue

        predecessors = predecessor_map.get(node_id, set())
        all_ready = True
        for predecessor in predecessors:
            pred_node = node_map.get(predecessor)
            if not pred_node or str(pred_node.get("state") or "").upper() != "SUCCEEDED":
                all_ready = False
                break

        if not all_ready:
            if state != "BLOCKED":
                node["state"] = "BLOCKED"
                node["updated_at"] = _now_iso()
            continue

        if str(node.get("node_type") or "").lower() in GATE_NODE_TYPES:
            node["state"] = "WAITING_APPROVAL"
            node["updated_at"] = _now_iso()
            existing = next(
                (
                    item
                    for item in approvals
                    if str(item.get("node_id") or "").strip() == node_id
                    and str(item.get("status") or "").strip() == "PENDING"
                ),
                None,
            )
            if existing is None:
                next_id = max([int(item.get("id") or 0) for item in approvals] + [0]) + 1
                approvals.append(
                    {
                        "id": next_id,
                        "run_id": run_id,
                        "node_id": node_id,
                        "status": "PENDING",
                        "assignee": None,
                        "decision": None,
                        "comment": None,
                        "created_at": _now_iso(),
                        "decided_at": None,
                    }
                )
                _append_event(project_path, run_id, event_type="NODE_WAITING_APPROVAL", node_id=node_id, payload={})
            continue

        node["state"] = "QUEUED"
        node["updated_at"] = _now_iso()
        queued_nodes.append(node_id)
        _append_event(project_path, run_id, event_type="NODE_QUEUED", node_id=node_id, payload={})

    _write_approvals(project_path, run_id, approvals)
    return queued_nodes


def _dispatch_queued_nodes(bundle: dict[str, Any], project_path: str, run_id: int) -> dict[str, Any]:
    nodes = [item for item in (bundle.get("nodes") or []) if isinstance(item, dict)]
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    if str(run_meta.get("state") or "").upper() in {"PAUSED", "CANCELLED"}:
        return {"dispatched": [], "failed": [], "skipped": []}

    def _sync_plan_node_state(node_id: str, state: str, *, error_message: str | None = None) -> None:
        try:
            update_plan_node_runtime(
                None,
                None,
                project_path=project_path,
                node_id=str(node_id),
                status=_plan_status_for_node_state(state),
                error_log=error_message if str(state or "").upper() == "FAILED" else None,
                clear_error=(str(state or "").upper() != "FAILED"),
            )
        except Exception:
            pass

    try:
        from backend.routes.worker_routes import run_worker_task_async
        from backend.services.biolab.worker.worker_task_runner_service import dispatch_task

        dispatch_callable = run_worker_task_async
    except Exception as exc:
        err = f"dispatcher unavailable: {exc}"
        summary = {"dispatched": [], "failed": [], "skipped": []}
        for node in nodes:
            node_id = str(node.get("id") or "").strip()
            if str(node.get("state") or "").upper() != "QUEUED":
                continue
            node["state"] = "FAILED"
            node["error_message"] = err
            node["ended_at"] = _now_iso()
            node["updated_at"] = _now_iso()
            _append_event(project_path, run_id, event_type="NODE_DISPATCH_FAILED", node_id=node_id, payload={"error": err})
            _sync_plan_node_state(node_id, "FAILED", error_message=err)
            summary["failed"].append({"node_id": node_id, "error": err})
        return summary

    summary = {"dispatched": [], "failed": [], "skipped": []}
    for node in nodes:
        node_id = str(node.get("id") or "").strip()
        if str(node.get("state") or "").upper() != "QUEUED":
            continue
        payload, payload_error = _build_worker_payload(bundle, node)
        if payload_error:
            node["state"] = "FAILED"
            node["error_message"] = payload_error
            node["ended_at"] = _now_iso()
            node["updated_at"] = _now_iso()
            _append_event(project_path, run_id, event_type="NODE_DISPATCH_FAILED", node_id=node_id, payload={"error": payload_error})
            _sync_plan_node_state(node_id, "FAILED", error_message=payload_error)
            summary["failed"].append({"node_id": node_id, "error": payload_error})
            continue
        try:
            async_result = dispatch_task(dispatch_callable, payload)
            node["state"] = "RUNNING"
            node["updated_at"] = _now_iso()
            node["started_at"] = node.get("started_at") or _now_iso()
            node["worker_id"] = str(payload.get("worker_id") or payload.get("worker_name") or payload.get("worker_type") or "")
            node["celery_task_id"] = str(async_result.id)
            _append_event(
                project_path,
                run_id,
                event_type="NODE_DISPATCHED",
                node_id=node_id,
                payload={
                    "celery_task_id": async_result.id,
                    "worker_id": payload.get("worker_id"),
                    "worker_type": payload.get("worker_type"),
                    "worker_name": payload.get("worker_name"),
                },
            )
            _sync_plan_node_state(node_id, "RUNNING")
            summary["dispatched"].append(
                {
                    "node_id": node_id,
                    "celery_task_id": async_result.id,
                    "worker_id": payload.get("worker_id"),
                    "worker_type": payload.get("worker_type"),
                }
            )
        except Exception as exc:
            err = f"dispatch error: {exc}"
            node["state"] = "FAILED"
            node["error_message"] = err
            node["ended_at"] = _now_iso()
            node["updated_at"] = _now_iso()
            _append_event(project_path, run_id, event_type="NODE_DISPATCH_FAILED", node_id=node_id, payload={"error": err})
            _sync_plan_node_state(node_id, "FAILED", error_message=err)
            summary["failed"].append({"node_id": node_id, "error": err})
    return summary


def _close_pending_approvals(project_path: str, run_id: int) -> int:
    approvals = _read_approvals(project_path, run_id)
    closed = 0
    for ticket in approvals:
        if str(ticket.get("status") or "").strip().upper() != "PENDING":
            continue
        ticket["status"] = "CANCELLED"
        ticket["decision"] = "CANCELLED"
        ticket["decided_at"] = _now_iso()
        closed += 1
    if closed > 0:
        _write_approvals(project_path, run_id, approvals)
    return closed


def _close_pending_approvals_for_nodes(project_path: str, run_id: int, node_ids: set[str]) -> int:
    approvals = _read_approvals(project_path, run_id)
    closed = 0
    for ticket in approvals:
        ticket_node_id = str(ticket.get("node_id") or "").strip()
        if ticket_node_id not in node_ids:
            continue
        if str(ticket.get("status") or "").strip().upper() != "PENDING":
            continue
        ticket["status"] = "CANCELLED"
        ticket["decision"] = "CANCELLED"
        ticket["decided_at"] = _now_iso()
        closed += 1
    if closed > 0:
        _write_approvals(project_path, run_id, approvals)
    return closed


def _revoke_celery_task(task_id: str, *, terminate: bool) -> str | None:
    # Cooperative cancel via the durable runner registry. The request survives
    # backend restarts; hard-terminating an in-flight container command remains
    # a separate kernel/container responsibility.
    safe_task_id = str(task_id or "").strip()
    if not safe_task_id:
        return None
    try:
        from backend.services.biolab.worker.worker_task_runner_service import request_cancel

        request_cancel(safe_task_id)
        return None
    except Exception as exc:
        return str(exc)


def _cancel_active_nodes(bundle: dict[str, Any], project_path: str, run_id: int) -> dict[str, Any]:
    interrupted: list[dict[str, Any]] = []
    revoke_errors: list[dict[str, Any]] = []

    for node in [item for item in (bundle.get("nodes") or []) if isinstance(item, dict)]:
        node_id = str(node.get("id") or "").strip()
        current_state = str(node.get("state") or "").upper()
        if current_state in TERMINAL_NODE_STATES:
            continue

        celery_task_id = str(node.get("celery_task_id") or "").strip()
        terminate = current_state == "RUNNING"
        revoke_error = _revoke_celery_task(celery_task_id, terminate=terminate) if celery_task_id else None
        if revoke_error:
            revoke_errors.append({"node_id": node_id, "celery_task_id": celery_task_id, "error": revoke_error})

        node["state"] = "CANCELLED"
        node["error_message"] = "Cancelled by user"
        node["ended_at"] = _now_iso()
        node["updated_at"] = _now_iso()

        salvaged_files: list[str] = []
        try:
            salvaged_files = _salvage_cancelled_node_files(project_path, node_id, node)
        except Exception:
            pass

        _persist_node_attempt(project_path, run_id, node, outputs=salvaged_files or [])
        _append_event(
            project_path,
            run_id,
            event_type="NODE_CANCELLED",
            node_id=node_id,
            payload={
                "state_before": current_state,
                "celery_task_id": celery_task_id or None,
                "revoke_error": revoke_error,
                "salvaged_files": salvaged_files,
            },
        )
        try:
            update_plan_node_runtime(
                project_path=project_path,
                node_id=node_id,
                status="cancelled",
                error_log="Cancelled by user",
                clear_error=False,
                output_files=salvaged_files,
                append_outputs=False,
                propagate_outputs=False,
            )
        except Exception:
            pass
        interrupted.append({"node_id": node_id, "state_before": current_state, "celery_task_id": celery_task_id or None})

    return {"interrupted": interrupted, "revoke_errors": revoke_errors}


def _salvage_cancelled_node_files(project_path: str, node_id: str, node: dict[str, Any]) -> list[str]:
    """
    After a node is cancelled, collect any intermediate output files and partial
    notebook already written to disk before the worker was killed.  Returns
    relative paths (relative to project_path) suitable for update_plan_node_runtime.
    """
    salvaged: list[str] = []

    # 1. Scan the node's output directory for intermediate results
    raw_output_dir = str(node.get("output_dir") or "").strip().replace("\\", "/").strip("/")
    if not raw_output_dir:
        # Derive default: outputs/<sanitized_node_id>
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", node_id.replace("\\", "_").replace("/", "_")).strip("._-") or "node_unknown"
        raw_output_dir = f"outputs/{safe_id}"
    abs_output_dir = os.path.join(project_path, *raw_output_dir.split("/"))
    if os.path.isdir(abs_output_dir):
        try:
            for root, _, files in os.walk(abs_output_dir):
                for fname in sorted(files):
                    abs_path = os.path.join(root, fname)
                    rel_path = os.path.relpath(abs_path, project_path).replace(os.sep, "/")
                    salvaged.append(rel_path)
                    if len(salvaged) >= 100:
                        break
                if len(salvaged) >= 100:
                    break
        except Exception:
            pass

    # 2. Look for a partial notebook written incrementally by the worker
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", node_id.replace("\\", "_").replace("/", "_")).strip("._-") or "node_unknown"
    nb_fname = re.sub(r"[^\w\-]", "_", node_id)[:60] + ".ipynb"
    logs_rel = f"logs/{safe_id}"
    nb_abs = os.path.join(project_path, *logs_rel.split("/"), nb_fname)
    if os.path.isfile(nb_abs):
        nb_rel = os.path.relpath(nb_abs, project_path).replace(os.sep, "/")
        if nb_rel not in salvaged:
            salvaged.append(nb_rel)

    return salvaged


def _cancel_nodes(
    bundle: dict[str, Any],
    project_path: str,
    run_id: int,
    target_node_ids: set[str],
    *,
    root_node_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    interrupted: list[dict[str, Any]] = []
    revoke_errors: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    message = str(reason or "Cancelled by user").strip() or "Cancelled by user"

    for node in [item for item in (bundle.get("nodes") or []) if isinstance(item, dict)]:
        node_id = str(node.get("id") or "").strip()
        if node_id not in target_node_ids:
            continue
        current_state = str(node.get("state") or "").upper()
        if current_state in TERMINAL_NODE_STATES:
            skipped.append({"node_id": node_id, "state": current_state})
            continue

        celery_task_id = str(node.get("celery_task_id") or "").strip()
        terminate = current_state == "RUNNING"
        revoke_error = _revoke_celery_task(celery_task_id, terminate=terminate) if celery_task_id else None
        if revoke_error:
            revoke_errors.append({"node_id": node_id, "celery_task_id": celery_task_id, "error": revoke_error})

        node["state"] = "CANCELLED"
        node["error_message"] = message
        node["ended_at"] = _now_iso()
        node["updated_at"] = _now_iso()
        node["celery_task_id"] = None

        # Salvage: collect any intermediate output files and partial notebook produced before cancel
        salvaged_files: list[str] = []
        try:
            salvaged_files = _salvage_cancelled_node_files(project_path, node_id, node)
        except Exception:
            pass

        _persist_node_attempt(project_path, run_id, node, outputs=salvaged_files or [])
        _append_event(
            project_path,
            run_id,
            event_type="NODE_CANCELLED",
            node_id=node_id,
            payload={
                "state_before": current_state,
                "celery_task_id": celery_task_id or None,
                "revoke_error": revoke_error,
                "reason": message,
                "is_root": node_id == root_node_id,
                "salvaged_files": salvaged_files,
            },
        )
        try:
            update_plan_node_runtime(
                project_path=project_path,
                node_id=node_id,
                status="cancelled",
                error_log=message,
                clear_error=False,
                output_files=salvaged_files,
                append_outputs=False,
                propagate_outputs=False,
            )
        except Exception:
            pass
        interrupted.append({"node_id": node_id, "state_before": current_state, "celery_task_id": celery_task_id or None})

    closed_tickets = _close_pending_approvals_for_nodes(project_path, run_id, target_node_ids)
    return {
        "interrupted": interrupted,
        "revoke_errors": revoke_errors,
        "closed_tickets": closed_tickets,
        "skipped": skipped,
    }


def _persist_node_attempt(project_path: str, run_id: int, node: dict[str, Any], *, outputs: list[Any] | None = None) -> None:
    payload = _read_node_attempts(project_path, run_id, str(node.get("id") or ""))
    latest = payload.get("latest") if isinstance(payload.get("latest"), dict) else None
    attempts = payload.get("attempts") if isinstance(payload.get("attempts"), list) else []
    current_attempt = int(node.get("attempt") or 1)
    current_row = {
        "attempt": current_attempt,
        "state": str(node.get("state") or "").upper(),
        "worker_id": node.get("worker_id"),
        "celery_task_id": node.get("celery_task_id"),
        "error_message": node.get("error_message"),
        "inputs": node.get("inputs") or [],
        "outputs": outputs if outputs is not None else (latest.get("outputs") if isinstance(latest, dict) else []),
        "started_at": node.get("started_at"),
        "ended_at": node.get("ended_at"),
        "updated_at": node.get("updated_at") or _now_iso(),
    }
    replaced = False
    next_attempts: list[dict[str, Any]] = []
    for item in attempts:
        if not isinstance(item, dict):
            continue
        if int(item.get("attempt") or 0) == current_attempt:
            next_attempts.append(current_row)
            replaced = True
        else:
            next_attempts.append(item)
    if not replaced:
        next_attempts.append(current_row)
    payload["latest"] = current_row
    payload["attempts"] = next_attempts
    _write_node_attempts(project_path, run_id, str(node.get("id") or ""), payload)


def _plan_status_for_node_state(node_state: str) -> str:
    normalized = str(node_state or "").upper()
    if normalized in {"RUNNING", "QUEUED", "WAITING_APPROVAL"}:
        return "running"
    if normalized == "SUCCEEDED":
        return "success"
    if normalized == "FAILED":
        return "error"
    if normalized == "CANCELLED":
        return "cancelled"
    return "idle"


def start_run(session, run_id: int) -> ServiceResult:
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    current_state = str(run_meta.get("state") or "").upper()
    if current_state not in {"READY", "PAUSED", "WAITING_APPROVAL"}:
        return ServiceResult(False, 409, f"run cannot start from {current_state}")
    project_path = str(run_meta.get("project_path") or "").strip()
    definition = bundle.get("definition") if isinstance(bundle.get("definition"), dict) else {}
    source_plan_json = definition.get("source_plan_json")
    if isinstance(source_plan_json, dict):
        ensure_plan_worker_assignments(source_plan_json, db_session=session)
        prev_nodes = bundle.get("nodes") if isinstance(bundle.get("nodes"), list) else []
        nodes, edges = _build_nodes_and_edges(source_plan_json, previous_nodes=prev_nodes)
        bundle["nodes"] = nodes
        bundle["edges"] = edges
        bundle["worker_bindings"] = _build_worker_bindings(source_plan_json)
        definition["source_plan_json"] = _deepcopy_json(source_plan_json)
        bundle["definition"] = definition

    run_meta["state"] = "RUNNING"
    if not run_meta.get("started_at"):
        run_meta["started_at"] = _now_iso()
    run_meta["finished_at"] = None
    bundle["run"] = run_meta
    _append_event(project_path, run_id, event_type="RUN_STARTED", payload={})
    queued_nodes = _evaluate_ready_nodes(bundle, project_path, run_id)
    dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
    run_state = _refresh_run_state(bundle)
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(True, 200, "run started", {"run_id": run_id, "state": run_state, "queued_nodes": queued_nodes, "dispatch": dispatch_summary})


def set_run_state(session, run_id: int, target_state: str) -> ServiceResult:
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    current_state = str(run_meta.get("state") or "").upper()
    target = str(target_state or "").upper()
    if target not in RUN_STATES:
        return ServiceResult(False, 400, f"invalid state: {target_state}")
    if target not in RUN_TRANSITIONS.get(current_state, set()):
        return ServiceResult(False, 409, f"invalid transition: {current_state} -> {target}")
    run_meta["state"] = target
    if target in {"FAILED", "CANCELLED", "SUCCEEDED"}:
        run_meta["finished_at"] = _now_iso()
    bundle["run"] = run_meta
    project_path = str(run_meta.get("project_path") or "").strip()
    _append_event(project_path, run_id, event_type="RUN_STATE_CHANGED", payload={"state": target})
    dispatch_summary = {"dispatched": [], "failed": [], "skipped": []}
    queued_nodes: list[str] = []
    cancel_summary = {"interrupted": [], "revoke_errors": [], "closed_tickets": 0}
    if target == "CANCELLED":
        cancel_summary = _cancel_active_nodes(bundle, project_path, run_id)
        cancel_summary["closed_tickets"] = _close_pending_approvals(project_path, run_id)
    if target == "RUNNING":
        queued_nodes = _evaluate_ready_nodes(bundle, project_path, run_id)
        dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
        _refresh_run_state(bundle)
    elif target == "CANCELLED":
        _refresh_run_state(bundle)
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(
        True,
        200,
        "run state updated",
        {
            "run_id": run_id,
            "state": str(bundle["run"].get("state") or ""),
            "queued_nodes": queued_nodes,
            "dispatch": dispatch_summary,
            "cancel": cancel_summary,
        },
    )


def approve_gate(session, run_id: int, node_id: str, decision: str, assignee: str | None = None, comment: str | None = None) -> ServiceResult:
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    project_path = str(((bundle.get("run") or {}).get("project_path") or "")).strip()
    node = _get_node(bundle, node_id)
    if not isinstance(node, dict):
        return ServiceResult(False, 404, "node run not found")
    if str(node.get("state") or "").upper() != "WAITING_APPROVAL":
        return ServiceResult(False, 409, f"node is not waiting approval: {node.get('state')}")

    norm_decision = str(decision or "").upper()
    if norm_decision not in {"APPROVE", "REJECT"}:
        return ServiceResult(False, 400, "decision must be APPROVE or REJECT")

    approvals = _read_approvals(project_path, run_id)
    ticket = next(
        (
            item
            for item in approvals
            if str(item.get("node_id") or "").strip() == str(node_id).strip()
            and str(item.get("status") or "").strip() == "PENDING"
        ),
        None,
    )
    if not isinstance(ticket, dict):
        return ServiceResult(False, 404, "pending approval ticket not found")
    ticket["status"] = "APPROVED" if norm_decision == "APPROVE" else "REJECTED"
    ticket["assignee"] = assignee or ticket.get("assignee")
    ticket["decision"] = norm_decision
    ticket["comment"] = comment
    ticket["decided_at"] = _now_iso()
    _write_approvals(project_path, run_id, approvals)

    if norm_decision == "APPROVE":
        node["state"] = "SUCCEEDED"
        node["ended_at"] = _now_iso()
        node["updated_at"] = _now_iso()
        _persist_node_attempt(project_path, run_id, node)
        _append_event(project_path, run_id, event_type="NODE_APPROVED", node_id=node_id, payload={"assignee": assignee, "comment": comment})
        bundle["run"]["state"] = "RUNNING"
        queued_nodes = _evaluate_ready_nodes(bundle, project_path, run_id)
        dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
        run_state = _refresh_run_state(bundle)
        _save_run_bundle(project_path, run_id, bundle)
        return ServiceResult(True, 200, "gate approved", {"run_id": run_id, "node_id": node_id, "state": run_state, "queued_nodes": queued_nodes, "dispatch": dispatch_summary})

    node["state"] = "FAILED"
    node["error_message"] = comment or "rejected by approver"
    node["ended_at"] = _now_iso()
    node["updated_at"] = _now_iso()
    _persist_node_attempt(project_path, run_id, node)
    bundle["run"]["state"] = "FAILED"
    bundle["run"]["last_error"] = node["error_message"]
    bundle["run"]["finished_at"] = _now_iso()
    _append_event(project_path, run_id, event_type="NODE_REJECTED", node_id=node_id, payload={"assignee": assignee, "comment": comment})
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(True, 200, "gate rejected", {"run_id": run_id, "node_id": node_id, "state": bundle["run"]["state"]})


def update_node_state(
    session,
    run_id: int,
    node_id: str,
    *,
    state: str,
    worker_id: str | None = None,
    error_message: str | None = None,
    outputs: list[Any] | None = None,
    schedule_downstream: bool = True,
) -> ServiceResult:
    norm_state = str(state or "").upper()
    if norm_state not in NODE_STATES:
        return ServiceResult(False, 400, f"invalid node state: {state}")
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    node = _get_node(bundle, node_id)
    if not isinstance(node, dict):
        return ServiceResult(False, 404, "node run not found")
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    project_path = str((run_meta.get("project_path") or "")).strip()
    run_state = str(run_meta.get("state") or "").upper()
    if run_state == "CANCELLED" and norm_state != "CANCELLED":
        _append_event(
            project_path,
            run_id,
            event_type="NODE_UPDATE_IGNORED",
            node_id=node_id,
            payload={"requested_state": norm_state, "reason": "run_cancelled"},
        )
        return ServiceResult(True, 200, "ignored because run is cancelled", {"run_id": run_id, "node_id": node_id, "run_state": run_state})
    current_node_state = str(node.get("state") or "").upper()
    if current_node_state == "CANCELLED" and norm_state != "CANCELLED":
        _append_event(
            project_path,
            run_id,
            event_type="NODE_UPDATE_IGNORED",
            node_id=node_id,
            payload={"requested_state": norm_state, "reason": "node_cancelled"},
        )
        return ServiceResult(True, 200, "ignored because node is cancelled", {"run_id": run_id, "node_id": node_id, "node_state": current_node_state})

    node["state"] = norm_state
    node["worker_id"] = worker_id or node.get("worker_id")
    node["updated_at"] = _now_iso()
    if norm_state == "RUNNING" and not node.get("started_at"):
        node["started_at"] = _now_iso()
    if norm_state in TERMINAL_NODE_STATES:
        node["ended_at"] = _now_iso()
    else:
        node["ended_at"] = None
    if error_message is not None:
        node["error_message"] = str(error_message)[:2000]
    elif norm_state != "FAILED":
        node["error_message"] = None

    artifact_rows: list[dict[str, Any]] = []
    normalized_outputs: list[str] = []
    if outputs is not None and norm_state == "SUCCEEDED":
        for item in outputs:
            if isinstance(item, str):
                path = item
                meta = {}
            elif isinstance(item, dict):
                path = str(item.get("path") or "").strip()
                meta = dict(item)
            else:
                path = str(item).strip()
                meta = {}
            if not path:
                continue
            normalized_outputs.append(path)
            artifact_rows.append(
                {
                    "run_id": run_id,
                    "node_id": str(node_id),
                    "path": path,
                    "media_type": meta.get("media_type"),
                    "size_bytes": meta.get("size_bytes"),
                    "checksum": meta.get("checksum"),
                    "metadata": meta,
                    "created_at": _now_iso(),
                }
            )

    _persist_node_attempt(project_path, run_id, node, outputs=normalized_outputs if outputs is not None else None)
    _append_event(project_path, run_id, event_type=f"NODE_{norm_state}", node_id=node_id, payload={"worker_id": worker_id, "error": node.get("error_message")})
    if artifact_rows:
        _append_artifact_rows(project_path, run_id, artifact_rows)

    try:
        update_plan_node_runtime(
            session,
            None,
            project_path=project_path,
            node_id=str(node_id),
            status=_plan_status_for_node_state(norm_state),
            error_log=node.get("error_message") if norm_state == "FAILED" else None,
            clear_error=(norm_state != "FAILED"),
            output_files=normalized_outputs if outputs is not None else None,
            append_outputs=False,
            propagate_outputs=(norm_state == "SUCCEEDED"),
        )
    except Exception:
        pass

    queued_nodes: list[str] = []
    dispatch_summary = {"dispatched": [], "failed": [], "skipped": []}
    run_state = str(((bundle.get("run") or {}).get("state") or "")).upper()
    allow_dispatch = bool(schedule_downstream) and run_state not in {"PAUSED", "CANCELLED"}
    if allow_dispatch:
        if norm_state in TERMINAL_NODE_STATES:
            queued_nodes = _evaluate_ready_nodes(bundle, project_path, run_id)
            dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
        elif norm_state == "QUEUED":
            dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
    final_run_state = _refresh_run_state(bundle)
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(
        True,
        200,
        "node state updated",
        {
            "run_id": run_id,
            "node_id": node_id,
            "node_state": norm_state,
            "run_state": final_run_state,
            "queued_nodes": queued_nodes,
            "dispatch": dispatch_summary,
            "artifact_count": len(artifact_rows),
        },
    )


def record_node_dispatch_metadata(
    session,
    run_id: int,
    node_id: str,
    *,
    celery_task_id: str,
    worker_id: str | None = None,
    worker_type: str | None = None,
    worker_name: str | None = None,
) -> ServiceResult:
    """Persist Celery dispatch metadata for scheduler-managed workflow nodes."""
    celery_id = str(celery_task_id or "").strip()
    if not celery_id:
        return ServiceResult(False, 400, "celery_task_id is required")

    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    node = _get_node(bundle, node_id)
    if not isinstance(node, dict):
        return ServiceResult(False, 404, "node run not found")

    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    project_path = str(run_meta.get("project_path") or "").strip()
    if not project_path:
        return ServiceResult(False, 400, "run project_path is missing")

    now = _now_iso()
    node["state"] = "RUNNING"
    node["celery_task_id"] = celery_id
    if worker_id:
        node["worker_id"] = worker_id
    node["started_at"] = node.get("started_at") or now
    node["updated_at"] = now
    node["ended_at"] = None
    node["error_message"] = None

    run_meta["state"] = "RUNNING"
    run_meta["started_at"] = run_meta.get("started_at") or now
    run_meta["finished_at"] = None
    run_meta["last_error"] = None

    _persist_node_attempt(project_path, run_id, node)
    _append_event(
        project_path,
        run_id,
        event_type="NODE_DISPATCHED",
        node_id=str(node_id),
        payload={
            "celery_task_id": celery_id,
            "worker_id": worker_id,
            "worker_type": worker_type,
            "worker_name": worker_name,
            "source": "manual_execute_task",
        },
    )
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(True, 200, "node dispatch metadata recorded", {"run_id": run_id, "node_id": node_id})


def rerun_node(session, run_id: int, node_id: str, *, include_downstream: bool = True, reason: str | None = None) -> ServiceResult:
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    node_map = _read_node_state_map(bundle)
    target_node_id = str(node_id or "").strip()
    if target_node_id not in node_map:
        return ServiceResult(False, 404, "node not found in workflow definition")
    target_node = node_map[target_node_id]
    if str(target_node.get("state") or "").upper() in {"RUNNING", "QUEUED"}:
        return ServiceResult(False, 409, f"node is busy: {target_node.get('state')}")

    successor_map: dict[str, set[str]] = {}
    for edge in (bundle.get("edges") or []):
        if not isinstance(edge, dict):
            continue
        from_node = str(edge.get("from") or "").strip()
        to_node = str(edge.get("to") or "").strip()
        if from_node and to_node:
            successor_map.setdefault(from_node, set()).add(to_node)
    reset_set = {target_node_id}
    if include_downstream:
        stack = list(successor_map.get(target_node_id, set()))
        while stack:
            current = stack.pop()
            if current in reset_set:
                continue
            reset_set.add(current)
            stack.extend(list(successor_map.get(current, set())))

    project_path = str(((bundle.get("run") or {}).get("project_path") or "")).strip()
    approvals = _read_approvals(project_path, run_id)
    closed_tickets = 0
    for ticket in approvals:
        if str(ticket.get("node_id") or "").strip() in reset_set and str(ticket.get("status") or "").strip() == "PENDING":
            ticket["status"] = "CANCELLED"
            ticket["decision"] = "CANCELLED"
            ticket["decided_at"] = _now_iso()
            closed_tickets += 1
    _write_approvals(project_path, run_id, approvals)

    reset_attempts: dict[str, int] = {}
    for reset_node_id in reset_set:
        node = node_map.get(reset_node_id)
        if not isinstance(node, dict):
            continue
        next_attempt = int(node.get("attempt") or 1) + 1
        node["attempt"] = next_attempt
        node["state"] = "PENDING"
        node["error_message"] = None
        node["worker_id"] = None
        node["started_at"] = None
        node["ended_at"] = None
        node["updated_at"] = _now_iso()
        _persist_node_attempt(project_path, run_id, node, outputs=[])
        reset_attempts[reset_node_id] = next_attempt
        _append_event(
            project_path,
            run_id,
            event_type="NODE_RERUN_RESET",
            node_id=reset_node_id,
            payload={
                "reason": reason,
                "attempt": next_attempt,
                "include_downstream": include_downstream,
                "is_root": (reset_node_id == target_node_id),
            },
        )
        try:
            update_plan_node_runtime(
                None,
                None,
                project_path=project_path,
                node_id=reset_node_id,
                status="idle",
                clear_error=True,
                output_files=[],
                append_outputs=False,
                propagate_outputs=False,
            )
        except Exception:
            pass

    bundle["run"]["state"] = "RUNNING"
    bundle["run"]["last_error"] = None
    bundle["run"]["finished_at"] = None
    if not bundle["run"].get("started_at"):
        bundle["run"]["started_at"] = _now_iso()
    _append_event(
        project_path,
        run_id,
        event_type="RUN_RERUN_REQUESTED",
        node_id=target_node_id,
        payload={
            "node_id": target_node_id,
            "include_downstream": include_downstream,
            "reset_nodes": sorted(reset_set),
            "closed_tickets": closed_tickets,
            "reason": reason,
        },
    )
    queued_nodes = _evaluate_ready_nodes(bundle, project_path, run_id)
    dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
    run_state = _refresh_run_state(bundle)
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(
        True,
        200,
        "node rerun scheduled",
        {
            "run_id": run_id,
            "node_id": target_node_id,
            "state": run_state,
            "reset_nodes": sorted(reset_set),
            "reset_attempts": reset_attempts,
            "queued_nodes": queued_nodes,
            "dispatch": dispatch_summary,
            "closed_tickets": closed_tickets,
        },
    )


def cancel_node(session, run_id: int, node_id: str, *, include_downstream: bool = True, reason: str | None = None) -> ServiceResult:
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    node_map = _read_node_state_map(bundle)
    target_node_id = str(node_id or "").strip()
    if target_node_id not in node_map:
        return ServiceResult(False, 404, "node not found in workflow definition")

    target_node = node_map[target_node_id]
    target_state = str(target_node.get("state") or "").upper()
    if target_state in TERMINAL_NODE_STATES:
        return ServiceResult(False, 409, f"node is already terminal: {target_state}")

    successor_map = _build_successor_map(bundle)
    cancel_set = {target_node_id}
    if include_downstream:
        stack = list(successor_map.get(target_node_id, set()))
        while stack:
            current = stack.pop()
            if current in cancel_set:
                continue
            cancel_set.add(current)
            stack.extend(list(successor_map.get(current, set())))

    project_path = str(((bundle.get("run") or {}).get("project_path") or "")).strip()
    cancel_summary = _cancel_nodes(
        bundle,
        project_path,
        run_id,
        cancel_set,
        root_node_id=target_node_id,
        reason=reason,
    )
    _append_event(
        project_path,
        run_id,
        event_type="NODE_CANCEL_REQUESTED",
        node_id=target_node_id,
        payload={
            "node_id": target_node_id,
            "include_downstream": include_downstream,
            "cancelled_nodes": sorted(cancel_set),
            "reason": str(reason or "").strip() or None,
        },
    )
    queued_nodes = _evaluate_ready_nodes(bundle, project_path, run_id)
    dispatch_summary = _dispatch_queued_nodes(bundle, project_path, run_id)
    run_state = _refresh_run_state(bundle)
    _save_run_bundle(project_path, run_id, bundle)
    return ServiceResult(
        True,
        200,
        "node cancelled",
        {
            "run_id": run_id,
            "node_id": target_node_id,
            "state": run_state,
            "cancelled_nodes": sorted(cancel_set),
            "queued_nodes": queued_nodes,
            "dispatch": dispatch_summary,
            "cancel": cancel_summary,
        },
    )


def _celery_task_state(task_id: str) -> str:
    """Return the run state for a task id, or an empty string if unavailable.

    Reads the durable runner registry using the existing Celery-compatible state
    vocabulary: PENDING/STARTED/SUCCESS/FAILURE/REVOKED.
    """
    if not str(task_id or "").strip():
        return ""
    try:
        from backend.services.biolab.worker.worker_task_runner_service import get_task_state

        return str(get_task_state(task_id) or "").upper()
    except Exception:
        return ""


def _parse_iso_datetime(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def _node_recently_touched(node: dict[str, Any], *, grace_seconds: int = 180) -> bool:
    now = _now()
    for key in ("updated_at", "started_at"):
        ts = _parse_iso_datetime(node.get(key))
        if ts is not None and 0 <= (now - ts).total_seconds() <= grace_seconds:
            return True
    return False


def _cleanup_stale_running_nodes(bundle: dict[str, Any], run_id: int) -> bool:
    """
    Annotate stale RUNNING/QUEUED nodes, but never fail them just because the
    backend cannot currently prove the Celery task is alive.

    The old behavior converted these nodes to FAILED with "Task interrupted
    (server restart or worker crash)" during graph polling. That is unsafe: a
    backend restart, a transient Redis/Celery visibility gap, or file-descriptor
    pressure can hide the task from the poller while the worker container keeps
    running. Failure should come from an explicit worker result/error event, not
    from absence of liveness evidence.
    """
    run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
    run_state = str(run_meta.get("state") or "").upper()
    if run_state not in ("RUNNING", "QUEUED", "WAITING_APPROVAL"):
        return False
    project_path = str(run_meta.get("project_path") or "").strip()

    nodes = [n for n in (bundle.get("nodes") or []) if isinstance(n, dict)]
    modified = False
    for node in nodes:
        node_state = str(node.get("state") or "").upper()
        if node_state not in ("RUNNING", "QUEUED"):
            continue
        celery_task_id = str(node.get("celery_task_id") or "").strip()
        celery_state = _celery_task_state(celery_task_id)
        if celery_state in {"RECEIVED", "STARTED", "RETRY"}:
            # Task is genuinely running - leave it alone.
            return False  # At least one node is live; don't touch anything.
        if celery_state == "SUCCESS":
            # Celery task completed successfully but the run bundle hasn't been
            # updated yet (race between task callback and cleanup polling).
            # Leave this node alone — the NODE_SUCCEEDED event will arrive shortly.
            return False
        if celery_state == "PENDING" and _node_recently_touched(node, grace_seconds=600):
            # PENDING is normal immediately after dispatch while the worker has
            # not yet acknowledged the task. Treat it as alive for a bounded
            # grace window to avoid racing graph polling.
            return False
        if not celery_task_id and _node_recently_touched(node, grace_seconds=180):
            # Direct task execution records RUNNING before the async Celery id
            # may have been mirrored into the run bundle. Do not fail the run
            # during that short handoff window.
            return False  # At least one node is live; don't touch anything.
        stale_message = "Task liveness is temporarily unknown; worker may still be running."
        if node.get("stale_liveness") is not True or node.get("warning_message") != stale_message:
            node["stale_liveness"] = True
            node["warning_message"] = stale_message
            node["updated_at"] = _now_iso()
            if project_path:
                _persist_node_attempt(project_path, run_id, node)
            modified = True

    if modified and project_path:
        _save_run_bundle(project_path, run_id, bundle)
    return modified


def get_run_graph(session, run_id: int) -> ServiceResult:
    bundle = _load_run_bundle(run_id)
    if not isinstance(bundle, dict):
        return ServiceResult(False, 404, "run not found")
    _cleanup_stale_running_nodes(bundle, run_id)
    return ServiceResult(True, 200, "ok", bundle)


def get_run_artifacts(session, run_id: int, node_id: str | None = None) -> ServiceResult:
    rows = load_run_artifacts_bundle(run_id, node_id=node_id)
    if rows is None:
        return ServiceResult(False, 404, "run not found")
    return ServiceResult(True, 200, "ok", {"artifacts": rows})


def get_run_events(session, run_id: int, *, after_id: int | None = None, limit: int = 200) -> ServiceResult:
    rows = load_run_events_bundle(run_id, after_id=after_id, limit=limit)
    if rows is None:
        return ServiceResult(False, 404, "run not found")
    return ServiceResult(True, 200, "ok", {"events": rows})
