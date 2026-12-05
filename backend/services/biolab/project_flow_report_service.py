from __future__ import annotations

import time
from typing import Any

from backend.services.biolab.bioflow.bioflow_runtime_bridge_service import report_bioflow_node_state_by_project
from backend.services.biolab.project_flow_service import publish_plan_update
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.plan_runtime_service import update_plan_node_runtime

logger = get_logger(__name__)


def _log_info(*parts: Any) -> None:
    logger.info(to_log_message(*parts))


def _log_warning(*parts: Any) -> None:
    logger.warning(to_log_message(*parts))


def now_ms() -> int:
    return int(time.time() * 1000)


def _folder_from_payload(data: dict[str, Any]) -> str:
    return str(data.get("current_folder") or data.get("folder") or data.get("project_path") or "").strip()


def _task_id_from_payload(data: dict[str, Any]) -> str:
    return str(data.get("task_id") or data.get("node_id") or "").strip()


def _publish_if_changed(project_path: str, plan_data: dict[str, Any] | None, updated: bool) -> None:
    if updated and isinstance(plan_data, dict):
        publish_plan_update(project_path, plan_data)


def _normalize_output_files(raw_output_files: Any) -> list[str]:
    if not isinstance(raw_output_files, list):
        return []
    seen: set[str] = set()
    normalized: list[str] = []
    for item in raw_output_files:
        value = str(item).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


def _report_bioflow_node_state(
    project_path: str,
    task_id: str,
    *,
    state: str,
    outputs: list[str] | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    result = report_bioflow_node_state_by_project(
        None,
        project_path=project_path,
        node_id=task_id,
        state=state,
        outputs=outputs,
        error_message=error_message,
    )
    if not result.get("ok"):
        _log_warning(
            "[ProjectFlow][BioFlow] node update failed:",
            task_id,
            "state=",
            state,
            "reason=",
            result.get("message"),
        )
    return result


def report_task_start_payload(data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    project_path = _folder_from_payload(data)
    task_id = _task_id_from_payload(data)

    if not project_path or not task_id:
        return {"code": 400, "msg": "Missing fields"}, 400

    _log_info(f"🚀 [ProjectFlow] Task {task_id} STARTED.")

    try:
        result = update_plan_node_runtime(
            project_path=project_path,
            node_id=task_id,
            status="running",
            clear_error=True,
            output_files=[],
            append_outputs=False,
        )

        if not result.ok:
            if result.reason in ("plan_not_found", "node_not_found"):
                return {"code": 404, "msg": "Plan/Node not found"}, 404
            return {"code": 500, "msg": result.reason}, 500

        _publish_if_changed(project_path, result.plan_data, result.updated)
        _report_bioflow_node_state(project_path, task_id, state="RUNNING")

        return {"code": 200, "msg": "Task marked as running"}, 200
    except Exception as exc:
        _log_info(f"❌ [ProjectFlow Start Error] {exc}")
        return {"code": 500, "msg": str(exc)}, 500


def report_task_failure_payload(data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    project_path = _folder_from_payload(data)
    task_id = _task_id_from_payload(data)
    error_msg = str(data.get("error_msg") or data.get("error_message") or "Unknown error")

    if not project_path or not task_id:
        return {"code": 400, "msg": "Missing required fields"}, 400

    _log_info(f"🚨 [ProjectFlow] Task {task_id} reported FAILURE. Msg: {error_msg[:50]}...")

    try:
        result = update_plan_node_runtime(
            project_path=project_path,
            node_id=task_id,
            status="error",
            error_log=error_msg,
        )

        if not result.ok:
            if result.reason == "plan_not_found":
                return {"code": 404, "msg": "Plan not found"}, 404
            if result.reason == "node_not_found":
                return {"code": 404, "msg": "Node ID not found in plan"}, 404
            return {"code": 500, "msg": result.reason}, 500

        _publish_if_changed(project_path, result.plan_data, result.updated)
        _report_bioflow_node_state(
            project_path,
            task_id,
            state="FAILED",
            error_message=error_msg,
        )

        return {"code": 200, "msg": "Plan marked as error."}, 200
    except Exception as exc:
        _log_info(f"❌ [ProjectFlow Error] {exc}")
        return {"code": 500, "msg": str(exc)}, 500


def report_task_success_payload(data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    project_path = _folder_from_payload(data)
    task_id = _task_id_from_payload(data)
    output_files = _normalize_output_files(data.get("output_files", []))

    if not project_path or not task_id:
        return {"code": 400, "msg": "Missing required fields"}, 400

    _log_info(f"📨 [ProjectFlow] Received report from Task {task_id}. Files: {output_files}")

    try:
        result = update_plan_node_runtime(
            project_path=project_path,
            node_id=task_id,
            status="success",
            output_files=output_files,
            append_outputs=False,
            propagate_outputs=True,
        )

        if not result.ok:
            if result.reason == "plan_not_found":
                return {"code": 404, "msg": "Plan not found"}, 404
            if result.reason == "node_not_found":
                return {"code": 404, "msg": "Node ID not found in plan"}, 404
            return {"code": 500, "msg": result.reason}, 500

        if result.added_outputs:
            _log_info(f"✅ [Archiving] Node '{task_id}' outputs updated: {list(result.added_outputs)}")

        _publish_if_changed(project_path, result.plan_data, result.updated)
        _report_bioflow_node_state(
            project_path,
            task_id,
            state="SUCCEEDED",
            outputs=output_files,
        )

        if result.updated and result.plan_data:
            return {"code": 200, "msg": "Plan updated to SUCCESS"}, 200
        return {"code": 200, "msg": "No updates needed"}, 200
    except Exception as exc:
        _log_info(f"❌ [ProjectFlow Error] {exc}")
        return {"code": 500, "msg": str(exc)}, 500
