from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, request

from backend.services.specialist.domain import SpecialistConflictError
from backend.services.specialist.specialist_system_service import specialist_system

specialist_bp = Blueprint("specialist", __name__, url_prefix="/api/specialist")


def _get_specialist_system():
    return specialist_system


def _bool_arg(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def _request_payload() -> dict[str, Any]:
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _project_path(payload: dict[str, Any] | None = None) -> str:
    body = payload or {}
    return str(
        body.get("project_path")
        or body.get("folder")
        or request.args.get("project_path")
        or request.args.get("folder")
        or ""
    ).strip()


def _error_response(exc: Exception):
    if isinstance(exc, KeyError):
        return jsonify({"code": 404, "msg": str(exc).strip("'")}), 404
    if isinstance(exc, ValueError):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    if isinstance(exc, SpecialistConflictError):
        return jsonify({"code": 409, "msg": str(exc)}), 409
    return jsonify({"code": 503, "msg": str(exc)}), 503


@specialist_bp.route("/profiles", methods=["GET"])
def list_specialist_profiles():
    try:
        limit = int(request.args.get("limit") or 500)
    except (TypeError, ValueError):
        limit = 500
    records = _get_specialist_system().list_profiles(
        saved_only=_bool_arg(request.args.get("saved_only"), True),
        limit=limit,
    )
    return jsonify({"code": 200, "msg": "ok", "data": [item.to_dict() for item in records]})


@specialist_bp.route("/profiles/<profile_id>", methods=["GET"])
def get_specialist_profile(profile_id: str):
    try:
        record = _get_specialist_system().get_profile(profile_id)
        return jsonify({"code": 200, "msg": "ok", "data": record.to_dict()})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances", methods=["POST"])
def create_specialist_instance():
    payload = _request_payload()
    try:
        record = _get_specialist_system().create_instance(
            project_path=_project_path(payload),
            profile_id=str(payload.get("profile_id") or "").strip(),
            specialist_name=(str(payload.get("specialist_name") or "").strip() or None),
            roster_entry_id=(str(payload.get("roster_entry_id") or "").strip() or None),
        )
        return jsonify({"code": 201, "msg": "created", "data": record.to_dict()}), 201
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances", methods=["GET"])
def list_specialist_instances():
    try:
        records = _get_specialist_system().list_instances(project_path=_project_path())
        return jsonify({"code": 200, "msg": "ok", "data": [item.to_dict() for item in records]})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>", methods=["GET"])
def get_specialist_instance(instance_id: str):
    try:
        record = _get_specialist_system().get_instance(
            project_path=_project_path(),
            instance_id=instance_id,
        )
        return jsonify({"code": 200, "msg": "ok", "data": record.to_dict()})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>/context", methods=["GET"])
def get_specialist_instance_context(instance_id: str):
    try:
        context = _get_specialist_system().get_instance_context(
            project_path=_project_path(),
            instance_id=instance_id,
        )
        return jsonify({"code": 200, "msg": "ok", "data": context})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>/start", methods=["POST"])
def start_specialist_instance(instance_id: str):
    payload = _request_payload()
    try:
        record = _get_specialist_system().start_instance(
            project_path=_project_path(payload),
            instance_id=instance_id,
        )
        return jsonify({"code": 200, "msg": "started", "data": record.to_dict()})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>/stop", methods=["POST"])
def stop_specialist_instance(instance_id: str):
    payload = _request_payload()
    try:
        record = _get_specialist_system().stop_instance(
            project_path=_project_path(payload),
            instance_id=instance_id,
        )
        return jsonify({"code": 200, "msg": "stopped", "data": record.to_dict()})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>/packages", methods=["GET"])
def get_specialist_package_state(instance_id: str):
    try:
        state = _get_specialist_system().get_package_state(
            project_path=_project_path(), instance_id=instance_id
        )
        return jsonify({"code": 200, "msg": "ok", "data": state})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>/packages/manifest", methods=["PUT"])
def update_specialist_package_manifest(instance_id: str):
    payload = _request_payload()
    try:
        requirements = payload.get("requirements") or []
        if not isinstance(requirements, list):
            raise ValueError("requirements must be a list")
        manifest = _get_specialist_system().update_package_manifest(
            project_path=_project_path(payload),
            instance_id=instance_id,
            requirements=requirements,
            expected_revision=int(payload.get("expected_revision") or 0),
            actor_id=str(payload.get("actor_id") or "specialist-studio").strip(),
        )
        return jsonify({"code": 200, "msg": "saved", "data": manifest.to_dict()})
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route("/instances/<instance_id>/environments", methods=["POST"])
def create_specialist_package_environment(instance_id: str):
    payload = _request_payload()
    try:
        resolved = payload.get("resolved_packages")
        if resolved is not None and not isinstance(resolved, list):
            raise ValueError("resolved_packages must be a list")
        environment, instance = _get_specialist_system().create_package_environment(
            project_path=_project_path(payload),
            instance_id=instance_id,
            actor_id=str(payload.get("actor_id") or "specialist-studio").strip(),
            image_ref=(str(payload.get("image_ref") or "").strip() or None),
            reason=(str(payload.get("reason") or "").strip() or None),
            activate=_bool_arg(payload.get("activate"), True),
            expected_binding_version=(
                int(payload["expected_binding_version"])
                if payload.get("expected_binding_version") is not None
                else None
            ),
            resolved_packages=resolved,
        )
        return jsonify(
            {
                "code": 201,
                "msg": "created",
                "data": {
                    "environment": environment.to_dict(),
                    "instance": instance.to_dict(),
                },
            }
        ), 201
    except Exception as exc:
        return _error_response(exc)


@specialist_bp.route(
    "/instances/<instance_id>/environments/<environment_id>/activate",
    methods=["POST"],
)
def activate_specialist_package_environment(instance_id: str, environment_id: str):
    payload = _request_payload()
    try:
        instance = _get_specialist_system().activate_package_environment(
            project_path=_project_path(payload),
            instance_id=instance_id,
            environment_id=environment_id,
            actor_id=str(payload.get("actor_id") or "specialist-studio").strip(),
            expected_binding_version=(
                int(payload["expected_binding_version"])
                if payload.get("expected_binding_version") is not None
                else None
            ),
            action=str(payload.get("action") or "rollback").strip(),
        )
        return jsonify({"code": 200, "msg": "activated", "data": instance.to_dict()})
    except Exception as exc:
        return _error_response(exc)
