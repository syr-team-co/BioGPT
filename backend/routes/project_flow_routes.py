from __future__ import annotations

import json
import os
import re
import time
from copy import deepcopy
from typing import Any

from flask import Blueprint, jsonify, request

from backend.services.biolab.artifact_path_service import existing_project_file_refs
from backend.services.biolab.execution_action_projection_service import reconcile_action_lifecycles
from backend.services.biolab.project_finding_summary_service import (
    advance_finding_summary,
    reconcile_project_finding_summary,
)
from backend.services.biolab.project_flow_report_service import (
    report_task_failure_payload,
    report_task_start_payload,
    report_task_success_payload,
)
from backend.services.biolab.project_flow_service import (
    annotate_plan_worker_model,
    build_plan_stream_response,
    persist_project_flow_delta,
    publish_plan_update,
)
from backend.services.biolab.project_scientific_findings_service import (
    ensure_project_scientific_findings,
)
from backend.services.biolab.task_contract_service import reconcile_task_input_manifests
from backend.services.biolab.task_dependency_resolver_service import (
    reconcile_plan_task_dependencies,
)
from backend.services.biolab.worker.worker_execution_session_service import (
    build_execution_session_summary,
    get_latest_worker_execution_session,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import task_result_path

project_flow_bp = Blueprint(
    "project_flow",
    __name__,
    url_prefix="/api/biolab/project-flow",
)


def _folder_from_request() -> str:
    data = request.get_json(silent=True) if request.method == "POST" else None
    if isinstance(data, dict):
        return str(data.get("folder") or data.get("current_folder") or data.get("project_path") or "").strip()
    return str(request.args.get("folder") or request.args.get("current_folder") or request.args.get("project_path") or "").strip()


_OUTPUT_FILENAME_RE = re.compile(
    r"(?P<name>[\w.-]+\.(?:tsv|csv|txt|json|rds|rda|h5ad|h5|mtx|png|pdf|svg|html|htm|md|ipynb|xlsx|zip))",
    re.IGNORECASE,
)


def _task_rel_dir(task_id: Any, root: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(task_id or "").strip()).strip("._")
    return f"{root}/{clean or 'task'}"


def _project_rel_from_worker_path(path: str) -> str:
    value = str(path or "").strip().replace("\\", "/")
    prefix = "/workspace/project_data/"
    if value.startswith(prefix):
        return value[len(prefix):]
    if value.startswith("./"):
        return value[2:]
    return value.lstrip("/")


def _project_file_exists(folder: str, rel_path: str) -> bool:
    rel = _project_rel_from_worker_path(rel_path)
    if not rel or rel.startswith("../"):
        return False
    try:
        return os.path.isfile(os.path.join(folder, *rel.split("/")))
    except Exception:
        return False


def _read_task_latest_result(folder: str, task_id: str) -> dict[str, Any] | None:
    paths = [
        task_result_path(folder, task_id, ensure_parent=False),
        os.path.join(folder, *_task_rel_dir(task_id, "logs").split("/"), "latest_result.json"),
    ]
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            return payload if isinstance(payload, dict) else None
        except Exception:
            continue
    return None


def _list_task_output_files(folder: str, task_id: str) -> list[str]:
    rel_dir = _task_rel_dir(task_id, "outputs")
    abs_dir = os.path.join(folder, *rel_dir.split("/"))
    rows: list[str] = []
    if not os.path.isdir(abs_dir):
        return rows
    for root, _dirs, files in os.walk(abs_dir):
        for name in files:
            abs_path = os.path.join(root, name)
            rel = os.path.relpath(abs_path, folder).replace("\\", "/")
            rows.append(rel)
    rows.sort()
    return rows


def _expected_output_filenames(node: dict[str, Any]) -> list[str]:
    rows: list[str] = []
    for item in node.get("expected_outputs") or []:
        for match in _OUTPUT_FILENAME_RE.finditer(str(item or "")):
            name = match.group("name").strip()
            if name and name not in rows:
                rows.append(name)
    return rows


def _outputs_satisfy_expected(node: dict[str, Any], output_files: list[str]) -> bool:
    expected_names = _expected_output_filenames(node)
    if not expected_names:
        return False
    existing_names = {os.path.basename(path) for path in output_files}
    return all(name in existing_names for name in expected_names)


def _node_has_active_execution_session(folder: str, node: dict[str, Any]) -> bool:
    dispatch_task_id = str(node.get("celery_task_id") or "").strip()
    if dispatch_task_id:
        try:
            from backend.services.biolab.worker.worker_task_runner_service import get_task_state

            dispatch_state = str(get_task_state(dispatch_task_id) or "").strip().upper()
            if dispatch_state in {"PENDING", "STARTED", "RETRY"}:
                return True
        except Exception:
            pass
    try:
        worker_id = int(node.get("selected_worker_id") or node.get("worker_id") or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return False
    latest = get_latest_worker_execution_session(folder, worker_id)
    session_id = str((latest or {}).get("session_id") or "").strip()
    if not session_id:
        return False
    summary = build_execution_session_summary(folder, session_id)
    if not isinstance(summary, dict):
        return False
    task_id = str(summary.get("task_id") or "").strip()
    if task_id and task_id != str(node.get("id") or "").strip():
        return False
    session_status = str(summary.get("status") or "").strip().lower()
    last_step = summary.get("last_step") if isinstance(summary.get("last_step"), dict) else {}
    last_step_status = str((last_step or {}).get("status") or "").strip().lower()
    return session_status in {"running", "queued"} or last_step_status == "running"


def _reconcile_stale_running_nodes(folder: str, plan: dict | None) -> tuple[dict | None, bool]:
    if not folder or not isinstance(plan, dict):
        return plan, False
    nodes = plan.get("nodes")
    if not isinstance(nodes, list):
        return plan, False
    next_plan = deepcopy(plan)
    changed = False
    for node in next_plan.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if node.get("type") == "execution_action" and node.get("execution_session_id"):
            # Action lifecycle is authoritative. The legacy Worker lookup
            # deliberately excludes Specialist sessions and cannot establish
            # whether one of their concurrent Actions is still running.
            continue
        if str(node.get("status") or "").strip().lower() != "running":
            continue
        task_id = str(node.get("id") or "").strip()
        if not task_id:
            continue
        if _node_has_active_execution_session(folder, node):
            if node.get("blocked_reason") == "stale_running_execution_session_not_active":
                node.pop("blocked_reason", None)
                node.pop("error_log", None)
                node.pop("partial_outputs", None)
                node.pop("resume_required", None)
                node.pop("interruption_message", None)
                node.pop("reconciled_from_stale_running", None)
                node.pop("reconciliation_reason", None)
                changed = True
            continue

        latest_result = _read_task_latest_result(folder, task_id)
        latest_status = str((latest_result or {}).get("status") or "").strip().lower()
        latest_outputs = [
            _project_rel_from_worker_path(item)
            for item in ((latest_result or {}).get("output_files") or [])
            if str(item or "").strip()
        ]
        latest_existing = [path for path in latest_outputs if _project_file_exists(folder, path)]

        if latest_status in {"success", "succeeded", "completed", "done"} and latest_existing:
            node["status"] = "success"
            node["outputs"] = latest_existing
            node["completed_at"] = int(time.time() * 1000)
            node["reconciled_from_stale_running"] = True
            node["reconciliation_reason"] = "latest_result_success_outputs_verified"
            node.pop("blocked_reason", None)
            node.pop("error_log", None)
            changed = True
            continue

        if latest_status in {"error", "failed", "blocked"}:
            node["status"] = "error"
            if latest_existing:
                node["outputs"] = latest_existing
            error_text = str((latest_result or {}).get("error") or "").strip()
            node["error_log"] = error_text[-1000:] or "Task stopped with an error."
            node["reconciled_from_stale_running"] = True
            node["reconciliation_reason"] = "latest_result_error"
            changed = True
            continue

        discovered_outputs = _list_task_output_files(folder, task_id)
        if discovered_outputs and _outputs_satisfy_expected(node, discovered_outputs):
            node["status"] = "success"
            node["outputs"] = discovered_outputs
            node["completed_at"] = int(time.time() * 1000)
            node["reconciled_from_stale_running"] = True
            node["reconciliation_reason"] = "expected_outputs_verified_without_latest_result"
            node.pop("blocked_reason", None)
            node.pop("error_log", None)
            changed = True
            continue

        # A backend restart drops the in-process task runner, but the execution
        # session and its checkpoints remain reusable. This is an interruption,
        # not a scientific or code failure: return the card to a runnable state
        # and keep the recovery context out of the red error channel.
        node["status"] = "idle"
        node["blocked_reason"] = "stale_running_execution_session_not_active"
        node["resume_required"] = True
        node["interruption_message"] = (
            "The execution session was interrupted. Intermediate artifacts and checkpoints were preserved. Select Continue to finish the remaining steps."
        )
        node.pop("error_log", None)
        if discovered_outputs:
            node["partial_outputs"] = discovered_outputs[:50]
        node["reconciled_from_stale_running"] = True
        node["reconciliation_reason"] = "inactive_without_verified_completion"
        changed = True
    return next_plan, changed


def _reconcile_node_output_refs(folder: str, plan: dict | None) -> tuple[dict | None, bool]:
    if not folder or not isinstance(plan, dict) or not isinstance(plan.get("nodes"), list):
        return plan, False
    next_plan = deepcopy(plan)
    changed = False
    for node in next_plan.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        for field in ("outputs", "partial_outputs"):
            if not isinstance(node.get(field), list):
                continue
            verified = existing_project_file_refs(folder, node.get(field) or [])
            if verified != node.get(field):
                if verified:
                    node[field] = verified
                else:
                    node.pop(field, None)
                changed = True
    return next_plan, changed


@project_flow_bp.route("/plan", methods=["GET", "POST"])
def project_flow_plan():
    """Deterministic Project Flow plan endpoint.

    GET reads the persisted plan.json.
    POST accepts either:
      - {folder, delta}: apply a constrained project_flow_delta
      - {folder, plan}: persist a full plan object supplied by deterministic code/UI

    No LLM planning happens here; Primary Worker owns reasoning and Project Flow
    owns validation, persistence, and notification.
    """
    folder = _folder_from_request()
    if not folder:
        return jsonify({"code": 400, "msg": "Folder required", "data": None}), 400

    from backend.services.mapcore.binding import resolve
    bound = resolve(folder)
    if bound:
        from backend.services.mapcore.views import project_flow, save_presentation
        if request.method == "POST":
            from backend.routes.observer_routes import _require_local_ui_origin
            _require_local_ui_origin()
            data = request.get_json(silent=True) or {}
            if not isinstance(data.get("plan"), dict):
                return jsonify({"code": 409, "msg": "MapCore task mutations require the task command API; canvas deltas are not authority"}), 409
            save_presentation(bound, data["plan"], expected_revision=data.get("layout_revision"))
        return jsonify({"code": 200, "msg": "ok", "data": project_flow(bound)}), 200

    if request.method == "GET":
        plan = load_plan_json(folder)
        if isinstance(plan, dict):
            plan, dependencies_reconciled = reconcile_plan_task_dependencies(
                folder,
                plan,
            )
            if dependencies_reconciled and isinstance(plan, dict):
                save_plan_json(folder, plan)
                publish_plan_update(folder, plan)
            plan, reconciled = _reconcile_stale_running_nodes(folder, plan)
            if reconciled and isinstance(plan, dict):
                save_plan_json(folder, plan)
                publish_plan_update(folder, plan)
            plan, outputs_reconciled = _reconcile_node_output_refs(folder, plan)
            if outputs_reconciled and isinstance(plan, dict):
                save_plan_json(folder, plan)
                publish_plan_update(folder, plan)
            plan, summary_reconciled = reconcile_project_finding_summary(folder)
            if summary_reconciled and isinstance(plan, dict):
                publish_plan_update(folder, plan)
            plan, input_contracts_reconciled = reconcile_task_input_manifests(folder)
            if input_contracts_reconciled and isinstance(plan, dict):
                publish_plan_update(folder, plan)
            if isinstance(plan, dict):
                _ledger, findings_changed = ensure_project_scientific_findings(folder, plan)
                if findings_changed:
                    save_plan_json(folder, plan)
                    publish_plan_update(folder, plan)
            # Bounded read repair, only on the Project Flow endpoint: no
            # artifact scan, dependency rebuild, Observer call or chat hook.
            # Response-only: writing this request's full snapshot could erase
            # concurrent graph membership, layout or dependency edits.
            plan, _actions_reconciled = reconcile_action_lifecycles(folder, plan)
        display_plan = annotate_plan_worker_model(plan) if isinstance(plan, dict) else plan
        return jsonify({"code": 200, "msg": "ok", "data": display_plan or {"nodes": []}}), 200

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"code": 400, "msg": "JSON body required", "data": None}), 400

    if isinstance(data.get("delta"), dict):
        plan, changed = persist_project_flow_delta(
            folder,
            data["delta"],
            worker_type=str(data.get("worker_type") or ""),
        )
        if changed and isinstance(plan, dict):
            publish_plan_update(folder, plan)
        plan, dependencies_reconciled = reconcile_plan_task_dependencies(folder, plan)
        if dependencies_reconciled and isinstance(plan, dict):
            save_plan_json(folder, plan)
            publish_plan_update(folder, plan)
            changed = True
        display_plan = annotate_plan_worker_model(plan) if isinstance(plan, dict) else plan
        return jsonify({"code": 200, "msg": "Project Flow delta applied", "data": display_plan or {"nodes": []}, "changed": changed}), 200

    if isinstance(data.get("plan"), dict):
        plan, _dependencies_reconciled = reconcile_plan_task_dependencies(
            folder,
            data["plan"],
        )
        plan = plan if isinstance(plan, dict) else data["plan"]
        save_plan_json(folder, plan)
        publish_plan_update(folder, plan)
        display_plan = annotate_plan_worker_model(plan)
        return jsonify({"code": 200, "msg": "Project Flow plan saved", "data": display_plan, "changed": True}), 200

    return jsonify({
        "code": 400,
        "msg": "Project Flow POST requires a deterministic 'delta' or 'plan' object",
        "data": None,
    }), 400


@project_flow_bp.route("/plan/stream", methods=["GET"])
def project_flow_plan_stream():
    from backend.services.mapcore.binding import resolve
    bound = resolve(request.args.get("folder", ""))
    if bound:
        from backend.routes.mapcore_stream import response
        return response(bound)
    return build_plan_stream_response(request.args.get("folder", ""))


@project_flow_bp.route("/scientific-findings", methods=["GET"])
def project_scientific_findings():
    folder = _folder_from_request()
    if not folder:
        return jsonify({"code": 400, "msg": "Folder required", "data": None}), 400
    plan = load_plan_json(folder)
    if not isinstance(plan, dict):
        return jsonify({"code": 404, "msg": "Project plan not found", "data": None}), 404
    ledger, changed = ensure_project_scientific_findings(folder, plan)
    if changed:
        save_plan_json(folder, plan)
        publish_plan_update(folder, plan)
    return jsonify({"code": 200, "msg": "ok", "data": ledger}), 200


@project_flow_bp.route("/finding-summary/continue", methods=["POST"])
def continue_finding_summary():
    folder = _folder_from_request()
    if not folder:
        return jsonify({"code": 400, "msg": "Folder required", "data": None}), 400
    summary = advance_finding_summary(folder)
    if not isinstance(summary, dict):
        return jsonify({"code": 404, "msg": "No finding summary to continue", "data": None}), 404
    plan = load_plan_json(folder)
    if isinstance(plan, dict):
        publish_plan_update(folder, plan)
        display_plan = annotate_plan_worker_model(plan)
    else:
        display_plan = {"finding_summary": summary, "nodes": []}
    return jsonify({"code": 200, "msg": "Finding summary advanced", "data": display_plan}), 200


@project_flow_bp.route("/report_task_start", methods=["POST"])
def project_flow_report_task_start():
    payload, status = report_task_start_payload(request.get_json(silent=True) or {})
    return jsonify(payload), status


@project_flow_bp.route("/report_task_failure", methods=["POST"])
def project_flow_report_task_failure():
    payload, status = report_task_failure_payload(request.get_json(silent=True) or {})
    return jsonify(payload), status


@project_flow_bp.route("/report_task_success", methods=["POST"])
def project_flow_report_task_success():
    payload, status = report_task_success_payload(request.get_json(silent=True) or {})
    return jsonify(payload), status
