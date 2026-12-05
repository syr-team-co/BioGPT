from __future__ import annotations

import os
from typing import Any

from backend.services.biolab.bioflow.bioflow_file_runtime_service import (
    ServiceResult,
    create_run_from_payload,
    start_run,
    update_node_state,
)
from backend.services.biolab.workspace.workflow_run_bundle_service import (
    load_latest_run_summary,
    load_run_graph_bundle,
)

ACTIVE_RUN_STATES = {"READY", "RUNNING", "WAITING_APPROVAL", "PAUSED"}


def _path_candidates(project_path: str) -> list[str]:
    raw = str(project_path or "").strip()
    if not raw:
        return []

    candidates: list[str] = []

    def add(value: str) -> None:
        value = str(value or "").strip()
        if value and value not in candidates:
            candidates.append(value)

    add(raw)
    add(raw.replace("\\", "/"))
    try:
        add(os.path.abspath(raw))
    except Exception:
        pass

    normalized = raw.replace("\\", "/")
    if normalized.startswith("/mnt/"):
        # /mnt/f/a/b -> F:\a\b
        parts = normalized.split("/", 3)
        if len(parts) >= 4 and len(parts[2]) == 1:
            win_tail = parts[3].replace("/", "\\")
            add(f"{parts[2].upper()}:\\{win_tail}")
    elif len(raw) > 2 and raw[1] == ":":
        # F:\a\b -> /mnt/f/a/b
        drive = raw[0].lower()
        suffix = raw[2:].replace("\\", "/")
        if suffix and not suffix.startswith("/"):
            suffix = "/" + suffix
        add(f"/mnt/{drive}{suffix}")

    return candidates


def _find_target_run_summary(project_path: str) -> dict[str, Any] | None:
    summary = load_latest_run_summary(project_path)
    return summary if isinstance(summary, dict) else None


def _service_result_to_dict(result: ServiceResult) -> dict[str, Any]:
    return {
        "ok": result.ok,
        "code": result.code,
        "message": result.message,
        "data": result.data or {},
    }


def ensure_bioflow_run_for_plan(
    session,
    *,
    project_path: str,
    plan_data: dict[str, Any],
    definition_name: str = "Project Flow",
    autostart: bool = True,
) -> dict[str, Any]:
    target_run = _find_target_run_summary(project_path)
    if target_run:
        run_id = int(target_run.get("run_id") or 0)
        run_state = str(target_run.get("state") or "").strip().upper()
        bundle = load_run_graph_bundle(run_id)
        source_plan = ((bundle or {}).get("definition") or {}).get("source_plan_json")
        if isinstance(source_plan, dict) and source_plan == (plan_data or {}):
            if autostart and run_state in {"READY", "PAUSED", "WAITING_APPROVAL"}:
                start_result = start_run(session, run_id)
                payload = _service_result_to_dict(start_result)
                payload.update({"created": False, "run_id": run_id})
                return payload
            return {
                "ok": True,
                "code": 200,
                "message": "reused active run",
                "data": {"run_id": run_id, "state": run_state},
                "created": False,
                "run_id": run_id,
            }

    create_result = create_run_from_payload(
        session,
        {
            "project_path": project_path,
            "definition_name": definition_name,
            "plan": plan_data,
        },
    )
    payload = _service_result_to_dict(create_result)
    if not create_result.ok:
        payload.update({"created": False, "run_id": None})
        return payload

    run_id = int((create_result.data or {}).get("run_id"))
    payload.update({"created": True, "run_id": run_id})

    if autostart:
        start_result = start_run(session, run_id)
        payload["start"] = _service_result_to_dict(start_result)
        if start_result.ok:
            payload["data"]["state"] = (start_result.data or {}).get("state")
    return payload


def report_bioflow_node_state_by_project(
    session,
    *,
    project_path: str,
    node_id: str,
    state: str,
    worker_id: str | None = None,
    error_message: str | None = None,
    outputs: list[Any] | None = None,
    run_id: int | None = None,
    schedule_downstream: bool = True,
) -> dict[str, Any]:
    target_run_id = int(run_id or 0) if isinstance(run_id, int) else 0
    if target_run_id <= 0:
        target_run = _find_target_run_summary(project_path)
        target_run_id = int(target_run.get("run_id") or 0) if isinstance(target_run, dict) else 0
    if target_run_id <= 0:
        return {"ok": False, "code": 404, "message": "no workflow run found for project", "data": {}}

    result = update_node_state(
        session,
        target_run_id,
        node_id,
        state=state,
        worker_id=worker_id,
        error_message=error_message,
        outputs=outputs,
        schedule_downstream=bool(schedule_downstream),
    )
    payload = _service_result_to_dict(result)
    payload["run_id"] = target_run_id
    return payload


# Backward-compatible aliases for older imports.
ensure_hybrid_run_for_plan = ensure_bioflow_run_for_plan
report_node_state_by_project = report_bioflow_node_state_by_project
