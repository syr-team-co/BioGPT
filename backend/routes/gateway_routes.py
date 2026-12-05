from __future__ import annotations

from flask import Blueprint, jsonify, request

from backend.services.gateway.binding_engine import BindingResolutionError
from backend.services.gateway.gateway_engine import worker_gateway
from backend.services.gateway.project_binding_store import (
    BindingNotFoundError,
    BindingVersionConflictError,
)

gateway_bp = Blueprint("gateway", __name__, url_prefix="/api/gateway")


def _get_gateway():
    return worker_gateway


def _binding_identity(data) -> tuple[str, str, str, str]:
    return (
        str(data.get("project_path") or data.get("folder") or "").strip(),
        str(data.get("source") or "").strip(),
        str(data.get("channel_id") or "").strip(),
        str(data.get("conversation_id") or "").strip(),
    )


def _required_binding_identity(data):
    project_path, source, channel_id, conversation_id = _binding_identity(data)
    missing = [
        name
        for name, value in (
            ("project_path", project_path),
            ("source", source),
            ("channel_id", channel_id),
            ("conversation_id", conversation_id),
        )
        if not value
    ]
    if missing:
        raise ValueError(f"Missing required field(s): {', '.join(missing)}")
    return project_path, source, channel_id, conversation_id


def _expected_binding_version(data) -> int:
    try:
        version = int(data.get("expected_binding_version") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("expected_binding_version must be a positive integer") from exc
    if version <= 0:
        raise ValueError("expected_binding_version must be a positive integer")
    return version


def _binding_mutation_error(exc: Exception):
    if isinstance(exc, BindingVersionConflictError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "expected_binding_version": exc.expected_version,
                    "actual_binding_version": exc.actual_version,
                },
            }
        ), 409
    if isinstance(exc, BindingNotFoundError):
        message = str(exc.args[0] if exc.args else exc)
        return jsonify({"code": 404, "msg": message}), 404
    if isinstance(exc, BindingResolutionError):
        return jsonify({"code": 409, "msg": str(exc)}), 409
    if isinstance(exc, ValueError):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify({"code": 500, "msg": str(exc)}), 500


@gateway_bp.route("/health", methods=["GET"])
def gateway_health_endpoint():
    return jsonify(
        {
            "code": 200,
            "msg": "ok",
            "data": {
                "gateway": "ready",
                "binding_engine": "ready",
                "schema_version": 1,
            },
        }
    )


@gateway_bp.route("/bindings", methods=["GET"])
def list_gateway_bindings_endpoint():
    project_path = str(
        request.args.get("project_path") or request.args.get("folder") or ""
    ).strip()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        gateway = _get_gateway()
        project_id = gateway.store.ensure_project_id(project_path)
        bindings = gateway.store.list_bindings(project_path)
        return jsonify(
            {
                "code": 200,
                "msg": "ok",
                "data": {
                    "project_id": project_id,
                    "bindings": bindings,
                },
            }
        )
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400


@gateway_bp.route("/bindings/current", methods=["GET"])
def current_gateway_binding_endpoint():
    try:
        project_path, source, channel_id, conversation_id = _required_binding_identity(
            request.args
        )
        gateway = _get_gateway()
        binding = gateway.current_binding(
            project_path=project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
        )
        if binding is None:
            return jsonify({"code": 404, "msg": "Conversation binding not found"}), 404
        return jsonify({"code": 200, "msg": "ok", "data": binding}), 200
    except Exception as exc:
        return _binding_mutation_error(exc)


@gateway_bp.route("/bindings/history", methods=["GET"])
def gateway_binding_history_endpoint():
    project_path = str(
        request.args.get("project_path") or request.args.get("folder") or ""
    ).strip()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        limit = max(1, min(int(request.args.get("limit") or 200), 1000))
    except (TypeError, ValueError):
        limit = 200
    try:
        gateway = _get_gateway()
        history = gateway.binding_history(
            project_path=project_path,
            binding_id=(str(request.args.get("binding_id") or "").strip() or None),
            source=(str(request.args.get("source") or "").strip() or None),
            channel_id=(str(request.args.get("channel_id") or "").strip() or None),
            conversation_id=(
                str(request.args.get("conversation_id") or "").strip() or None
            ),
            limit=limit,
        )
        return jsonify(
            {
                "code": 200,
                "msg": "ok",
                "data": {"history": history, "count": len(history)},
            }
        ), 200
    except Exception as exc:
        return _binding_mutation_error(exc)


@gateway_bp.route("/bindings/rebind", methods=["POST"])
def rebind_gateway_binding_endpoint():
    data = request.get_json(silent=True) or {}
    try:
        project_path, source, channel_id, conversation_id = _required_binding_identity(
            data
        )
        specialist_instance_id = str(
            data.get("specialist_instance_id") or ""
        ).strip()
        if not specialist_instance_id:
            raise ValueError("specialist_instance_id is required")
        result = _get_gateway().rebind_binding(
            project_path=project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
            specialist_instance_id=specialist_instance_id,
            expected_binding_version=_expected_binding_version(data),
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
        )
        return jsonify({"code": 200, "msg": "Binding updated.", "data": result}), 200
    except Exception as exc:
        return _binding_mutation_error(exc)


@gateway_bp.route("/bindings/revoke", methods=["POST"])
def revoke_gateway_binding_endpoint():
    data = request.get_json(silent=True) or {}
    try:
        project_path, source, channel_id, conversation_id = _required_binding_identity(
            data
        )
        result = _get_gateway().revoke_binding(
            project_path=project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
            expected_binding_version=_expected_binding_version(data),
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
        )
        return jsonify({"code": 200, "msg": "Binding revoked.", "data": result}), 200
    except Exception as exc:
        return _binding_mutation_error(exc)
