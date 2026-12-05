from __future__ import annotations

import json
import time
from copy import deepcopy

from flask import Blueprint, Response, jsonify, request, stream_with_context

from backend.services.biolab.bioflow.bioflow_file_runtime_service import (
    approve_gate,
    cancel_node,
    create_run_from_payload,
    get_latest_run_by_project,
    get_run_artifacts,
    get_run_events,
    get_run_graph,
    rerun_node,
    set_run_state,
    start_run,
    update_node_state,
)
from backend.services.biolab.workspace.workflow_branch_tree_service import (
    create_branch,
    list_branch_tree,
    load_branch_index,
)

workflow_runtime_bp = Blueprint("workflow_runtime", __name__, url_prefix="/api/workflows")


_RUNTIME_GET_CACHE: dict[tuple, tuple[float, int, str, object]] = {}
_RUNTIME_GET_CACHE_TTL_SECONDS = 0.75


def _cached_service_resp(cache_key: tuple, loader, *, ttl: float = _RUNTIME_GET_CACHE_TTL_SECONDS):
    now = time.monotonic()
    cached = _RUNTIME_GET_CACHE.get(cache_key)
    if cached and now - cached[0] <= ttl:
        _ts, code, msg, data = cached
        response, status = _resp(code, msg, deepcopy(data))
        response.headers["X-BioLab-Cache"] = "hit"
        return response, status
    result = loader()
    if result.code == 200:
        _RUNTIME_GET_CACHE[cache_key] = (now, result.code, result.message, deepcopy(result.data))
    response, status = _resp(result.code, result.message, result.data)
    response.headers["X-BioLab-Cache"] = "miss"
    return response, status


def _clear_runtime_get_cache(run_id: int | None = None) -> None:
    if run_id is None:
        _RUNTIME_GET_CACHE.clear()
        return
    stale_keys = [key for key in _RUNTIME_GET_CACHE if len(key) > 1 and key[1] == run_id]
    for key in stale_keys:
        _RUNTIME_GET_CACHE.pop(key, None)

def _resp(code: int, msg: str, data=None):
    return jsonify({"code": code, "msg": msg, "data": data}), code


def _parse_bool(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


@workflow_runtime_bp.route("/runs", methods=["POST"])
def create_run():
    payload = request.get_json(silent=True) or {}
    result = create_run_from_payload(None, payload)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/latest", methods=["GET"])
def get_latest_run_by_project_endpoint():
    project_path = request.args.get("project_path", "")
    branch_name = request.args.get("branch_name") or request.args.get("branch")
    result = get_latest_run_by_project(None, project_path, branch_name=branch_name)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/branches", methods=["GET"])
def list_branches_endpoint():
    project_path = request.args.get("project_path", "")
    if not project_path:
        return _resp(400, "project_path is required")
    return _resp(200, "ok", load_branch_index(project_path))


@workflow_runtime_bp.route("/branches", methods=["POST"])
def create_branch_endpoint():
    payload = request.get_json(silent=True) or {}
    project_path = str(payload.get("project_path") or "").strip()
    branch_name = str(payload.get("branch_name") or payload.get("name") or "").strip()
    if not project_path:
        return _resp(400, "project_path is required")
    if not branch_name:
        return _resp(400, "branch_name is required")
    from_run_id_raw = payload.get("from_run_id")
    try:
        from_run_id = int(from_run_id_raw or 0) or None
    except (TypeError, ValueError):
        from_run_id = None
    item = create_branch(
        project_path,
        branch_name=branch_name,
        from_run_id=from_run_id,
        from_branch=payload.get("from_branch"),
    )
    return _resp(200, "branch created", item)


@workflow_runtime_bp.route("/branches/tree", methods=["GET"])
def get_branch_tree_endpoint():
    project_path = request.args.get("project_path", "")
    if not project_path:
        return _resp(400, "project_path is required")
    return _resp(200, "ok", list_branch_tree(project_path))


@workflow_runtime_bp.route("/runs/<int:run_id>/start", methods=["POST"])
def start_run_endpoint(run_id: int):
    result = start_run(None, run_id)
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/pause", methods=["POST"])
def pause_run_endpoint(run_id: int):
    result = set_run_state(None, run_id, "PAUSED")
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/resume", methods=["POST"])
def resume_run_endpoint(run_id: int):
    result = set_run_state(None, run_id, "RUNNING")
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/cancel", methods=["POST"])
def cancel_run_endpoint(run_id: int):
    result = set_run_state(None, run_id, "CANCELLED")
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/approve", methods=["POST"])
def approve_gate_endpoint(run_id: int):
    payload = request.get_json(silent=True) or {}
    node_id = str(payload.get("node_id") or "").strip()
    decision = str(payload.get("decision") or "").strip()
    assignee = payload.get("assignee")
    comment = payload.get("comment")
    if not node_id:
        return _resp(400, "node_id is required")
    if not decision:
        return _resp(400, "decision is required")
    result = approve_gate(
        None,
        run_id,
        node_id,
        decision,
        assignee=assignee,
        comment=comment,
    )
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/nodes/<string:node_id>/state", methods=["POST"])
def update_node_state_endpoint(run_id: int, node_id: str):
    payload = request.get_json(silent=True) or {}
    state = payload.get("state")
    if not state:
        return _resp(400, "state is required")
    result = update_node_state(
        None,
        run_id,
        node_id,
        state=state,
        worker_id=payload.get("worker_id"),
        error_message=payload.get("error_message"),
        outputs=payload.get("outputs"),
        schedule_downstream=_parse_bool(payload.get("schedule_downstream"), True),
    )
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/nodes/<string:node_id>/rerun", methods=["POST"])
def rerun_node_endpoint(run_id: int, node_id: str):
    payload = request.get_json(silent=True) or {}
    include_downstream = _parse_bool(payload.get("include_downstream"), True)
    reason = payload.get("reason")
    result = rerun_node(
        None,
        run_id,
        node_id,
        include_downstream=include_downstream,
        reason=reason,
    )
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/nodes/<string:node_id>/cancel", methods=["POST"])
def cancel_node_endpoint(run_id: int, node_id: str):
    payload = request.get_json(silent=True) or {}
    include_downstream = _parse_bool(payload.get("include_downstream"), True)
    reason = payload.get("reason")
    result = cancel_node(
        None,
        run_id,
        node_id,
        include_downstream=include_downstream,
        reason=reason,
    )
    _clear_runtime_get_cache(run_id)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/graph", methods=["GET"])
def get_run_graph_endpoint(run_id: int):
    return _cached_service_resp(("graph", run_id), lambda: get_run_graph(None, run_id))


@workflow_runtime_bp.route("/runs/<int:run_id>/artifacts", methods=["GET"])
def get_run_artifacts_endpoint(run_id: int):
    node_id = request.args.get("node_id")
    return _cached_service_resp(("artifacts", run_id, node_id or ""), lambda: get_run_artifacts(None, run_id, node_id=node_id))


@workflow_runtime_bp.route("/runs/<int:run_id>/events", methods=["GET"])
def get_run_events_endpoint(run_id: int):
    after_id_raw = request.args.get("after_id")
    limit_raw = request.args.get("limit")
    after_id = int(after_id_raw) if after_id_raw and after_id_raw.isdigit() else None
    limit = int(limit_raw) if limit_raw and str(limit_raw).isdigit() else 200
    result = get_run_events(None, run_id, after_id=after_id, limit=limit)
    return _resp(result.code, result.message, result.data)


@workflow_runtime_bp.route("/runs/<int:run_id>/events/stream", methods=["GET"])
def get_run_events_stream_endpoint(run_id: int):
    after_id_raw = request.args.get("after_id")
    poll_ms_raw = request.args.get("poll_ms")
    heartbeat_ms_raw = request.args.get("heartbeat_ms")

    cursor = int(after_id_raw) if after_id_raw and str(after_id_raw).isdigit() else 0
    poll_ms = int(poll_ms_raw) if poll_ms_raw and str(poll_ms_raw).isdigit() else 1000
    heartbeat_ms = int(heartbeat_ms_raw) if heartbeat_ms_raw and str(heartbeat_ms_raw).isdigit() else 15000
    poll_ms = min(max(poll_ms, 200), 10000)
    heartbeat_ms = min(max(heartbeat_ms, 3000), 60000)
    @stream_with_context
    def generate():
        nonlocal cursor
        last_emit = time.time()
        connected = {
            "type": "connected",
            "run_id": run_id,
            "after_id": cursor,
            "poll_ms": poll_ms,
            "heartbeat_ms": heartbeat_ms,
        }
        yield f"data: {json.dumps(connected, ensure_ascii=False)}\n\n"

        while True:
            try:
                result = get_run_events(None, run_id, after_id=cursor, limit=500)
            except Exception as exc:
                err_payload = {"type": "error", "run_id": run_id, "message": str(exc)}
                yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                return

            if not result.ok:
                err_payload = {"type": "error", "run_id": run_id, "message": result.message}
                yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                return

            emitted = False
            for event in (result.data or {}).get("events", []):
                try:
                    cursor = max(cursor, int(event.get("id") or cursor))
                except Exception:
                    pass
                payload = {"type": "event", "run_id": run_id, "event": event}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                emitted = True
                last_emit = time.time()

            now = time.time()
            if not emitted and (now - last_emit) * 1000 >= heartbeat_ms:
                hb_payload = {"type": "heartbeat", "run_id": run_id, "after_id": cursor}
                yield f"data: {json.dumps(hb_payload, ensure_ascii=False)}\n\n"
                last_emit = now

            time.sleep(poll_ms / 1000.0)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
