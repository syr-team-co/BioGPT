from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, request

from backend.services.runtime.domain import (
    RuntimeIdempotencyConflictError,
    RuntimeNotFoundError,
    RuntimeTransitionError,
    RuntimeVersionConflictError,
)
from backend.services.specialist.specialist_system_service import specialist_system

runtime_bp = Blueprint("runtime", __name__, url_prefix="/api/runtime")


def _get_runtime_engine():
    return specialist_system.runtime.engine


def _request_data() -> dict[str, Any]:
    if request.method == "GET":
        return dict(request.args)
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _project_path(data: dict[str, Any]) -> str:
    return str(data.get("project_path") or data.get("folder") or "").strip()


def _runtime_error(exc: Exception):
    if isinstance(exc, (RuntimeNotFoundError, KeyError)):
        return jsonify({"code": 404, "msg": str(exc).strip("'")}), 404
    if isinstance(exc, (RuntimeVersionConflictError, RuntimeIdempotencyConflictError)):
        data = {}
        if isinstance(exc, RuntimeVersionConflictError):
            data = {
                "runtime_id": exc.runtime_id,
                "expected_version": exc.expected_version,
                "actual_version": exc.actual_version,
            }
        return jsonify({"code": 409, "msg": str(exc), "data": data}), 409
    if isinstance(exc, RuntimeTransitionError):
        return jsonify({"code": 422, "msg": str(exc)}), 422
    if isinstance(exc, (TypeError, ValueError)):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify({"code": 503, "msg": str(exc)}), 503


@runtime_bp.route("/runtimes", methods=["GET"])
def list_runtimes():
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        rows = _get_runtime_engine().list(project_path)
        return jsonify(
            {
                "code": 200,
                "msg": "Runtimes loaded.",
                "data": {"runtimes": rows, "count": len(rows)},
            }
        )
    except Exception as exc:
        return _runtime_error(exc)


@runtime_bp.route("/runtimes/<runtime_id>", methods=["GET"])
def runtime_details(runtime_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        runtime = _get_runtime_engine().get(project_path, runtime_id)
        return jsonify({"code": 200, "msg": "Runtime loaded.", "data": runtime})
    except Exception as exc:
        return _runtime_error(exc)


@runtime_bp.route("/specialists/<instance_id>/start", methods=["POST"])
def start_specialist_runtime(instance_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        launch = _get_runtime_engine().start_specialist(
            project_path=project_path,
            instance_id=instance_id,
            project_id=str(data.get("project_id") or ""),
            actor_id=str(data.get("actor_id") or "user"),
            idempotency_key=str(data.get("idempotency_key") or ""),
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Runtime reused." if launch.reused else "Runtime started.",
                "data": launch.to_dict(),
            }
        )
    except Exception as exc:
        return _runtime_error(exc)


@runtime_bp.route("/runtimes/<runtime_id>/stop", methods=["POST"])
def stop_runtime(runtime_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        result = _get_runtime_engine().stop_runtime(
            project_path=project_path,
            runtime_id=runtime_id,
            expected_version=int(data.get("expected_runtime_version")),
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
            idempotency_key=str(data.get("idempotency_key") or ""),
        )
        return jsonify({"code": 200, "msg": "Runtime stopped.", "data": result})
    except Exception as exc:
        return _runtime_error(exc)


@runtime_bp.route("/runtimes/<runtime_id>/probe", methods=["POST"])
def probe_runtime(runtime_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        runtime = _get_runtime_engine().probe_runtime(
            project_path=project_path,
            runtime_id=runtime_id,
            actor_id=str(data.get("actor_id") or "user"),
        )
        return jsonify({"code": 200, "msg": "Runtime probed.", "data": runtime})
    except Exception as exc:
        return _runtime_error(exc)


@runtime_bp.route("/runtimes/<runtime_id>/events", methods=["GET"])
def runtime_events(runtime_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        engine = _get_runtime_engine()
        engine.get(project_path, runtime_id)
        rows = engine.store.events(project_path, runtime_id)
        return jsonify(
            {
                "code": 200,
                "msg": "Runtime events loaded.",
                "data": {"events": rows, "count": len(rows)},
            }
        )
    except Exception as exc:
        return _runtime_error(exc)
