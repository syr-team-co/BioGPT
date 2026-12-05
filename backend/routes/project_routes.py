from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, request

from backend.services.observer.observer_store import ObserverTaskVersionConflictError
from backend.services.project.project_service import project_service
from backend.services.project.project_store import ProjectMetadataVersionConflictError

project_bp = Blueprint("projects", __name__, url_prefix="/api/projects")


def _get_project_service():
    return project_service


def _payload() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _project_path(data: dict[str, Any] | None = None) -> str:
    body = data or {}
    return str(
        body.get("project_path")
        or body.get("folder")
        or request.args.get("project_path")
        or request.args.get("folder")
        or ""
    ).strip()


def _optional_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    return int(value)


def _error(exc: Exception):
    if isinstance(
        exc, (ProjectMetadataVersionConflictError, ObserverTaskVersionConflictError)
    ):
        data = {
            "expected_version": getattr(exc, "expected_version", None),
            "actual_version": getattr(exc, "actual_version", None),
        }
        return jsonify({"code": 409, "msg": str(exc), "data": data}), 409
    if isinstance(exc, KeyError):
        return jsonify({"code": 404, "msg": str(exc).strip("'")}), 404
    if isinstance(exc, (TypeError, ValueError)):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify({"code": 503, "msg": str(exc)}), 503


@project_bp.route("/current", methods=["GET", "PATCH"])
def current_project_endpoint():
    data = _payload() if request.method == "PATCH" else {}
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        if request.method == "PATCH":
            project = _get_project_service().update(
                project_path,
                data,
                actor_id=str(data.get("actor_id") or "user"),
            )
            return jsonify({"code": 200, "msg": "Project updated.", "data": project})
        project = _get_project_service().get(project_path)
        return jsonify({"code": 200, "msg": "Project loaded.", "data": project})
    except Exception as exc:
        return _error(exc)


@project_bp.route("/workspace", methods=["GET"])
def project_workspace_endpoint():
    project_path = _project_path()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        timeline_limit = int(request.args.get("timeline_limit") or 30)
        workspace = _get_project_service().workspace(
            project_path,
            timeline_limit=timeline_limit,
        )
        return jsonify({"code": 200, "msg": "Project workspace loaded.", "data": workspace})
    except Exception as exc:
        return _error(exc)


@project_bp.route("/tasks/<task_id>/confirm", methods=["POST"])
def confirm_project_task_endpoint(task_id: str):
    data = _payload()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        result = _get_project_service().confirm_task(
            project_path,
            task_id,
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
            expected_task_version=_optional_int(data.get("expected_task_version")),
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        return jsonify({"code": 200, "msg": "Task confirmed.", "data": result})
    except Exception as exc:
        return _error(exc)


@project_bp.route("/tasks/<task_id>/decline", methods=["POST"])
def decline_project_task_endpoint(task_id: str):
    data = _payload()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        result = _get_project_service().decline_task(
            project_path,
            task_id,
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
            expected_task_version=_optional_int(data.get("expected_task_version")),
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        return jsonify({"code": 200, "msg": "Task declined.", "data": result})
    except Exception as exc:
        return _error(exc)


@project_bp.route("/decisions", methods=["POST"])
def record_project_decision_endpoint():
    data = _payload()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        decision = _get_project_service().record_decision(
            project_path,
            data,
            actor_id=str(data.get("actor_id") or "user"),
        )
        return jsonify({"code": 201, "msg": "Decision recorded.", "data": decision}), 201
    except Exception as exc:
        return _error(exc)
