from __future__ import annotations

from flask import Blueprint, jsonify, request

from backend.services.gateway.gateway_engine import worker_gateway
from backend.services.session.domain import (
    SessionAuthorizationError,
    SessionIdempotencyConflictError,
    SessionNotFoundError,
    SessionTransitionError,
    SessionVersionConflictError,
)
from backend.services.session.project_recovery_service import (
    ProjectRecoveryAuthorizationError,
    ProjectRecoveryConflictError,
    ProjectRecoveryDispatchError,
    project_session_recovery_service,
)
from backend.services.session.session_engine import session_engine

session_bp = Blueprint("session", __name__, url_prefix="/api/session")


def _request_data() -> dict:
    if request.method == "GET":
        return dict(request.args)
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _project_path(data: dict) -> str:
    return str(data.get("project_path") or data.get("folder") or "").strip()


def _session_error(exc: Exception):
    if isinstance(exc, SessionNotFoundError):
        return jsonify({"code": 404, "msg": str(exc)}), 404
    if isinstance(exc, SessionVersionConflictError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "session_id": exc.session_id,
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                },
            }
        ), 409
    if isinstance(exc, SessionIdempotencyConflictError):
        return jsonify({"code": 409, "msg": str(exc)}), 409
    if isinstance(exc, (SessionTransitionError, SessionAuthorizationError)):
        return jsonify({"code": 422, "msg": str(exc)}), 422
    if isinstance(exc, (TypeError, ValueError)):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify({"code": 500, "msg": str(exc)}), 500


@session_bp.route("/project", methods=["GET", "POST"])
def project_session_endpoint():
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        session = session_engine.ensure_project_session(
            project_path,
            project_id=project_id,
            actor_id=str(data.get("actor_id") or "user"),
        )
        return jsonify({"code": 200, "msg": "Project Session ready.", "data": session})
    except Exception as exc:
        return _session_error(exc)


@session_bp.route("/sessions", methods=["GET", "POST"])
def sessions_endpoint():
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        if request.method == "GET":
            rows = session_engine.list(project_path)
            return jsonify(
                {
                    "code": 200,
                    "msg": "Sessions loaded.",
                    "data": {"sessions": rows, "count": len(rows)},
                }
            )
        project_id = worker_gateway.store.ensure_project_id(project_path)
        session = session_engine.create_session(
            project_path,
            project_id=project_id,
            session_type=str(data.get("session_type") or ""),
            title=str(data.get("title") or ""),
            parent_session_id=str(data.get("parent_session_id") or "").strip() or None,
            context=data.get("context") if isinstance(data.get("context"), dict) else {},
            actor_id=str(data.get("actor_id") or "user"),
            idempotency_key=str(data.get("idempotency_key") or ""),
        )
        return jsonify({"code": 201, "msg": "Session created.", "data": session}), 201
    except Exception as exc:
        return _session_error(exc)


@session_bp.route("/sessions/<session_id>", methods=["GET"])
def session_details_endpoint(session_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        session = session_engine.get(project_path, session_id)
        return jsonify({"code": 200, "msg": "Session loaded.", "data": session})
    except Exception as exc:
        return _session_error(exc)


@session_bp.route("/sessions/<session_id>/transition", methods=["POST"])
def session_transition_endpoint(session_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        session = session_engine.transition(
            project_path,
            session_id,
            target_status=str(data.get("target_status") or ""),
            expected_version=int(data.get("expected_session_version")),
            actor_id=str(data.get("actor_id") or "user"),
            idempotency_key=str(data.get("idempotency_key") or ""),
            reason=str(data.get("reason") or ""),
        )
        return jsonify({"code": 200, "msg": "Session transitioned.", "data": session})
    except Exception as exc:
        return _session_error(exc)


@session_bp.route("/sessions/<session_id>/checkpoints", methods=["GET", "POST"])
def session_checkpoints_endpoint(session_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        if request.method == "GET":
            rows = session_engine.checkpoints(project_path, session_id)
            return jsonify(
                {
                    "code": 200,
                    "msg": "Session checkpoints loaded.",
                    "data": {"checkpoints": rows, "count": len(rows)},
                }
            )
        result = session_engine.create_checkpoint(
            project_path,
            session_id,
            expected_version=int(data.get("expected_session_version")),
            kind=str(data.get("kind") or "manual"),
            reason=str(data.get("reason") or ""),
            snapshot=data.get("snapshot") if isinstance(data.get("snapshot"), dict) else {},
            actor_id=str(data.get("actor_id") or "user"),
            idempotency_key=str(data.get("idempotency_key") or ""),
            checkpoint_id=str(data.get("checkpoint_id") or "").strip() or None,
        )
        return jsonify(
            {"code": 201, "msg": "Session checkpoint created.", "data": result}
        ), 201
    except Exception as exc:
        return _session_error(exc)


@session_bp.route("/sessions/<session_id>/events", methods=["GET"])
def session_events_endpoint(session_id: str):
    data = _request_data()
    project_path = _project_path(data)
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        session_engine.get(project_path, session_id)
        rows = session_engine.store.events(project_path, session_id)
        return jsonify(
            {
                "code": 200,
                "msg": "Session events loaded.",
                "data": {"events": rows, "count": len(rows)},
            }
        )
    except Exception as exc:
        return _session_error(exc)


@session_bp.route("/project/resume", methods=["GET", "POST"])
def project_session_resume_endpoint():
    data = _request_data()
    project_path = str(data.get("project_path") or data.get("folder") or "").strip()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        recovery = project_session_recovery_service.build(
            project_path,
            project_id=project_id,
            preferred_execution_session_id=(
                str(data.get("execution_session_id") or "").strip() or None
            ),
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Project recovery context prepared.",
                "data": recovery,
            }
        )
    except ValueError as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    except Exception as exc:
        return jsonify({"code": 500, "msg": str(exc)}), 500


@session_bp.route("/project/resume/confirm", methods=["POST"])
def project_session_resume_confirm_endpoint():
    data = _request_data()
    project_path = str(data.get("project_path") or data.get("folder") or "").strip()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        result = project_session_recovery_service.confirm_and_dispatch(
            project_path,
            data,
            project_id=project_id,
        )
        return jsonify(
            {
                "code": 200,
                "msg": (
                    "Recovery authorization reused."
                    if result.get("reused_authorization")
                    else "Project recovery dispatched."
                ),
                "data": result,
            }
        ), 200
    except ProjectRecoveryConflictError as exc:
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "conflicts": exc.conflicts,
                    "current_recovery": exc.current_recovery,
                },
            }
        ), 409
    except ProjectRecoveryAuthorizationError as exc:
        return jsonify({"code": 422, "msg": str(exc)}), 422
    except ProjectRecoveryDispatchError as exc:
        return jsonify(
            {
                "code": 503,
                "msg": str(exc),
                "data": {"current_recovery": exc.current_recovery},
            }
        ), 503
    except Exception as exc:
        return jsonify({"code": 500, "msg": str(exc)}), 500
