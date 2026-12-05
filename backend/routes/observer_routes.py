from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context
from sqlalchemy.exc import SQLAlchemyError

from app_config import CONFIG
from backend.services.gateway.gateway_engine import worker_gateway
from backend.services.mapcore import binding as map_binding
from backend.services.mapcore.store import MapCoreConflict
from backend.services.observer.observer_engine import observer_engine
from backend.services.observer.observer_store import (
    ObserverEscalationVersionConflictError,
    ObserverMilestoneTransitionError,
    ObserverProjectMapVersionConflictError,
    ObserverRiskReviewVersionConflictError,
    ObserverTaskTransitionError,
    ObserverTaskVersionConflictError,
)
from backend.services.observer.user_action_capability import (
    REVIEW_CAPABILITY_HEADER,
    REVIEW_SESSION_COOKIE,
    ObserverUserActionAuthorizationError,
    observer_user_action_capabilities,
)

observer_bp = Blueprint("observer", __name__, url_prefix="/api/observer")


def _project_path_from_request() -> str:
    if request.method == "GET":
        return str(
            request.args.get("project_path") or request.args.get("folder") or ""
        ).strip()
    data = request.get_json(silent=True) or {}
    return str(data.get("project_path") or data.get("folder") or "").strip()


def _bounded_int(value, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(parsed, maximum))


def _request_data() -> dict:
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _request_bool(value, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _normalized_origin(value: str | None) -> str:
    parsed = urlsplit(str(value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _require_local_ui_origin() -> None:
    """Require the local same-origin UI boundary for human Project Map writes.

    This is a CSRF/capability boundary for the current single-user local app,
    not account-level authentication.  The trusted origins are the request host
    and the explicitly configured frontend origins.
    """

    origin = _normalized_origin(request.headers.get("Origin"))
    trusted_origins = {
        _normalized_origin(request.host_url),
        *(_normalized_origin(item) for item in CONFIG.cors_allowed_origins),
        *(
            _normalized_origin(item)
            for item in current_app.config.get("OBSERVER_USER_ACTION_ORIGINS", [])
        ),
    }
    trusted_origins.discard("")
    if not origin or origin not in trusted_origins:
        raise ObserverUserActionAuthorizationError(
            "Project Map user actions require a trusted local UI Origin"
        )
    fetch_site = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site != "same-origin":
        raise ObserverUserActionAuthorizationError(
            "Project Map user actions must come from the same-origin UI"
        )


def _browser_user_session(*, create: bool) -> tuple[str, bool]:
    session_id = str(request.cookies.get(REVIEW_SESSION_COOKIE) or "").strip()
    if observer_user_action_capabilities.valid_browser_session_id(session_id):
        return session_id, False
    if not create:
        raise ObserverUserActionAuthorizationError(
            "Load Project Map in the local UI before performing this user action"
        )
    return observer_user_action_capabilities.new_browser_session_id(), True


def _review_capabilities_for_map(
    *,
    project_path: str,
    specialist_instance_id: str,
    project_map: dict,
    browser_session_id: str,
) -> dict[str, dict]:
    map_version = int(project_map.get("map_version") or 0)
    capabilities: dict[str, dict] = {}
    for raw_milestone in list(project_map.get("milestones") or []):
        milestone = raw_milestone if isinstance(raw_milestone, dict) else {}
        if str(milestone.get("status") or "").strip().lower() != (
            "awaiting_user_acceptance"
        ):
            continue
        milestone_id = str(
            milestone.get("milestone_id") or milestone.get("id") or ""
        ).strip()
        if not milestone_id:
            continue
        actions = {}
        for action in ("accept", "reject"):
            issued = observer_user_action_capabilities.issue(
                browser_session_id=browser_session_id,
                project_path=project_path,
                specialist_instance_id=specialist_instance_id,
                milestone_id=milestone_id,
                expected_map_version=map_version,
                action=action,
            )
            actions[action] = issued.to_dict()
        capabilities[milestone_id] = {
            "milestone_id": milestone_id,
            "expected_map_version": map_version,
            "actions": actions,
        }
    return capabilities


def _expected_task_version(data: dict) -> int:
    try:
        version = int(data.get("expected_task_version") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("expected_task_version must be a positive integer") from exc
    if version <= 0:
        raise ValueError("expected_task_version must be a positive integer")
    return version


def _expected_nonnegative_version(data: dict, field: str) -> int:
    if field not in data:
        raise ValueError(f"{field} is required")
    try:
        version = int(data.get(field))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a non-negative integer") from exc
    if version < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return version


def _observer_error(exc: Exception):
    if isinstance(exc, MapCoreConflict):
        return jsonify({"code": 409, "msg": str(exc)}), 409
    if isinstance(exc, (SQLAlchemyError, map_binding.MapCoreAuthorityError)):
        return jsonify({
            "code": 503,
            "msg": "MapCore authority is unavailable; legacy fallback is disabled",
        }), 503
    if isinstance(exc, ObserverUserActionAuthorizationError):
        return jsonify({"code": 403, "msg": str(exc)}), 403
    if isinstance(exc, ObserverProjectMapVersionConflictError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "expected_map_version": exc.expected_version,
                    "actual_map_version": exc.actual_version,
                },
            }
        ), 409
    if isinstance(exc, ObserverMilestoneTransitionError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "milestone_id": exc.milestone_id,
                    "current_status": exc.current_status,
                    "action": exc.action,
                },
            }
        ), 409
    if isinstance(exc, ObserverTaskVersionConflictError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "task_id": exc.task_id,
                    "expected_task_version": exc.expected_version,
                    "actual_task_version": exc.actual_version,
                },
            }
        ), 409
    if isinstance(exc, ObserverRiskReviewVersionConflictError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "risk_id": exc.risk_id,
                    "expected_review_version": exc.expected_version,
                    "actual_review_version": exc.actual_version,
                },
            }
        ), 409
    if isinstance(exc, ObserverEscalationVersionConflictError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "escalation_id": exc.escalation_id,
                    "expected_escalation_version": exc.expected_version,
                    "actual_escalation_version": exc.actual_version,
                },
            }
        ), 409
    if isinstance(exc, ObserverTaskTransitionError):
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {
                    "task_id": exc.task_id,
                    "current_status": exc.current_status,
                    "target_status": exc.target_status,
                },
            }
        ), 409
    if isinstance(exc, ValueError):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify({"code": 500, "msg": str(exc)}), 500


@observer_bp.route("/health", methods=["GET"])
def observer_health_endpoint():
    return jsonify(
        {
            "code": 200,
            "msg": "ok",
            "data": {
                "observer": "ready",
                "ledger": "append_only",
                "projection": "replayable",
                "task_lifecycle": "ready",
                "project_state": "ready",
                "resume_pack": "ready",
                "project_digest": "ready",
                "risk_governance": "ready",
                "project_stream": "ready",
                "integrity_diagnostics": "ready",
                "recovery_drill": "ready",
                "automatic_projection_repair": "guarded",
                "schema_version": 2,
            },
        }
    )


@observer_bp.route("/diagnostics", methods=["GET"])
def observer_diagnostics_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        diagnostics = observer_engine.diagnostics(
            project_path,
            project_id=project_id,
        )
        return jsonify({"code": 200, "msg": "ok", "data": diagnostics})
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/recovery-drill", methods=["POST"])
def observer_recovery_drill_endpoint():
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    repair_projection = _request_bool(data.get("repair_projection"))
    if repair_projection and not _request_bool(data.get("confirm_repair")):
        return (
            jsonify(
                {
                    "code": 400,
                    "msg": "confirm_repair=true is required to rewrite Observer projection files",
                }
            ),
            400,
        )
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        drill = observer_engine.recovery_drill(
            project_path,
            project_id=project_id,
            repair_projection=repair_projection,
        )
        status_code = 409 if drill.get("status") == "blocked" else 200
        return (
            jsonify(
                {
                    "code": status_code,
                    "msg": (
                        "Observer recovery drill blocked by ledger integrity errors."
                        if status_code == 409
                        else "Observer recovery drill completed."
                    ),
                    "data": drill,
                }
            ),
            status_code,
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/timeline", methods=["GET"])
def observer_timeline_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    limit = _bounded_int(request.args.get("limit"), default=100, minimum=1, maximum=1000)
    after_sequence = _bounded_int(
        request.args.get("after_sequence"),
        default=0,
        minimum=0,
        maximum=2_147_483_647,
    )
    event_types = [
        item.strip()
        for item in str(request.args.get("event_type") or "").split(",")
        if item.strip()
    ]
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        events = observer_engine.timeline(
            project_path,
            limit=limit,
            after_sequence=after_sequence,
            event_types=event_types,
            session_id=request.args.get("session_id"),
            conversation_id=request.args.get("conversation_id"),
        )
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify(
        {
            "code": 200,
            "msg": "ok",
            "data": {
                "project_id": project_id,
                "events": events,
                "count": len(events),
                "next_after_sequence": (
                    int(events[-1].get("sequence") or 0)
                    if events
                    else after_sequence
                ),
            },
        }
    )


@observer_bp.route("/state", methods=["GET"])
def observer_state_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        state = observer_engine.state(project_path, project_id=project_id)
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify({"code": 200, "msg": "ok", "data": state})


@observer_bp.route("/project", methods=["GET"])
def observer_project_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        state = observer_engine.state(project_path, project_id=project_id)
        data = {
            "project_id": project_id,
            "project_path": state.get("project_path"),
            "revision": state.get("revision"),
            "updated_at": state.get("updated_at"),
            **dict(state.get("project") or {}),
            "task_status_counts": dict(state.get("task_status_counts") or {}),
        }
        return jsonify({"code": 200, "msg": "ok", "data": data})
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project-map", methods=["GET", "PUT"])
def observer_project_map_endpoint():
    data = _request_data()
    project_path = _project_path_from_request()
    specialist_instance_id = str(
        data.get("specialist_instance_id")
        or request.args.get("specialist_instance_id")
        or ""
    ).strip()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        bound = map_binding.resolve(project_path)
        if bound:
            from backend.routes.mapcore_goal_adapter import map_response

            return map_response(bound, data, specialist_instance_id)
        project_id = worker_gateway.store.ensure_project_id(project_path)
        if request.method == "PUT":
            _require_local_ui_origin()
            browser_session_id, _created = _browser_user_session(create=False)
            actor_id = observer_user_action_capabilities.actor_id_for_session(
                browser_session_id
            )
            project_map = (
                data.get("project_map")
                if isinstance(data.get("project_map"), dict)
                else data
            )
            event = observer_engine.set_project_map(
                project_path=project_path,
                specialist_instance_id=specialist_instance_id,
                direction=str(project_map.get("direction") or ""),
                phase=str(project_map.get("phase") or ""),
                milestones=(
                    list(project_map.get("milestones") or [])
                    if isinstance(project_map.get("milestones"), list)
                    else []
                ),
                current_task=str(project_map.get("current_task") or ""),
                next_step=str(project_map.get("next_step") or ""),
                expected_map_version=_expected_nonnegative_version(
                    data,
                    "expected_map_version",
                ),
                # Never trust a caller-supplied actor_id for a human UI action.
                actor_id=actor_id,
                source="observer_api.local_ui",
                idempotency_key=(
                    str(data.get("idempotency_key") or "").strip() or None
                ),
            )
        else:
            event = None

        state = observer_engine.state(project_path, project_id=project_id)
        project = dict(state.get("project") or {})
        if specialist_instance_id:
            specialist = dict(
                (state.get("specialists") or {}).get(specialist_instance_id) or {}
            )
            project_map = dict(specialist.get("project_map") or {})
        else:
            project_map = dict(project.get("project_map") or {})
        project_map.setdefault(
            "schema",
            (
                "syrbiogpt.observer.specialist-project-map.v1"
                if specialist_instance_id
                else "syrbiogpt.observer.project-map.v1"
            ),
        )
        project_map.setdefault("map_version", 0)
        project_map.setdefault("direction", "")
        project_map.setdefault("phase", "")
        project_map.setdefault("milestones", [])
        project_map.setdefault("current_task", "")
        project_map.setdefault("next_step", "")
        project_map.setdefault("specialist_instance_id", specialist_instance_id or None)
        if (
            not specialist_instance_id
            and not str(project_map.get("direction") or "").strip()
        ):
            project_map["direction"] = str(project.get("objective") or "")
        browser_session_id = ""
        browser_session_created = False
        review_capabilities: dict[str, dict] = {}
        if request.method == "GET":
            browser_session_id, browser_session_created = _browser_user_session(
                create=True
            )
            review_capabilities = _review_capabilities_for_map(
                project_path=project_path,
                specialist_instance_id=specialist_instance_id,
                project_map=project_map,
                browser_session_id=browser_session_id,
            )
        response = jsonify(
            {
                "code": 200,
                "msg": "Project Map updated." if event else "ok",
                "data": {
                    "project_id": project_id,
                    "specialist_instance_id": specialist_instance_id or None,
                    "observer_revision": state.get("revision"),
                    "project_map": project_map,
                    "event": event.to_dict() if event else None,
                    "review_capabilities": review_capabilities,
                    "user_action_security_model": (
                        "local_single_user_same_origin_ui"
                    ),
                },
            }
        )
        response.headers["Cache-Control"] = "no-store"
        if browser_session_created:
            response.set_cookie(
                REVIEW_SESSION_COOKIE,
                browser_session_id,
                httponly=True,
                secure=bool(request.is_secure),
                samesite="Strict",
                path="/api/observer/project-map",
            )
        return response
    except Exception as exc:
        return _observer_error(exc)


def _project_map_milestone_review_response(milestone_id: str, *, action: str):
    data = _request_data()
    project_path = _project_path_from_request()
    specialist_instance_id = str(data.get("specialist_instance_id") or "").strip()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        _require_local_ui_origin()
        expected_map_version = _expected_nonnegative_version(
            data,
            "expected_map_version",
        )
        browser_session_id, _created = _browser_user_session(create=False)
        actor_id = observer_user_action_capabilities.consume(
            token=str(request.headers.get(REVIEW_CAPABILITY_HEADER) or ""),
            browser_session_id=browser_session_id,
            project_path=project_path,
            specialist_instance_id=specialist_instance_id,
            milestone_id=milestone_id,
            expected_map_version=expected_map_version,
            action=action,
        )
        bound = map_binding.resolve(project_path)
        if bound:
            from backend.routes.mapcore_goal_adapter import review_response

            return review_response(
                bound, data, specialist_instance_id, milestone_id,
                action, expected_map_version, actor_id,
            )
        review = (
            observer_engine.accept_project_map_milestone
            if action == "accept"
            else observer_engine.reject_project_map_milestone
        )
        event = review(
            project_path=project_path,
            milestone_id=milestone_id,
            specialist_instance_id=specialist_instance_id,
            expected_map_version=expected_map_version,
            # Derived exclusively from the verified browser capability/session.
            actor_id=actor_id,
            reason=str(data.get("reason") or ""),
            source="observer_api.local_ui_capability",
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        state = observer_engine.state(project_path)
        if specialist_instance_id:
            specialist = dict(
                (state.get("specialists") or {}).get(specialist_instance_id) or {}
            )
            project_map = dict(specialist.get("project_map") or {})
        else:
            project_map = dict((state.get("project") or {}).get("project_map") or {})
        return jsonify(
            {
                "code": 200,
                "msg": (
                    "Milestone completion accepted."
                    if action == "accept"
                    else "Milestone completion rejected."
                ),
                "data": {
                    "event": event.to_dict(),
                    "specialist_instance_id": specialist_instance_id or None,
                    "project_map": project_map,
                },
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route(
    "/project-map/milestones/<milestone_id>/accept",
    methods=["POST"],
)
def observer_accept_project_map_milestone_endpoint(milestone_id: str):
    return _project_map_milestone_review_response(milestone_id, action="accept")


@observer_bp.route(
    "/project-map/milestones/<milestone_id>/reject",
    methods=["POST"],
)
def observer_reject_project_map_milestone_endpoint(milestone_id: str):
    return _project_map_milestone_review_response(milestone_id, action="reject")


@observer_bp.route("/resume-pack", methods=["GET"])
def observer_resume_pack_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        pack = observer_engine.resume_pack(
            project_path,
            project_id=project_id,
            max_tasks=_bounded_int(
                request.args.get("max_tasks"), default=30, minimum=1, maximum=200
            ),
            max_decisions=_bounded_int(
                request.args.get("max_decisions"),
                default=20,
                minimum=1,
                maximum=100,
            ),
            max_artifacts=_bounded_int(
                request.args.get("max_artifacts"),
                default=30,
                minimum=1,
                maximum=200,
            ),
            max_sessions=_bounded_int(
                request.args.get("max_sessions"),
                default=12,
                minimum=1,
                maximum=100,
            ),
            max_failures=_bounded_int(
                request.args.get("max_failures"),
                default=12,
                minimum=1,
                maximum=100,
            ),
        )
        return jsonify({"code": 200, "msg": "ok", "data": pack})
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/digest", methods=["GET"])
def observer_project_digest_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        digest = observer_engine.project_digest(
            project_path,
            project_id=project_id,
            max_risks=_bounded_int(
                request.args.get("max_risks"), default=50, minimum=1, maximum=200
            ),
            max_actions=_bounded_int(
                request.args.get("max_actions"), default=12, minimum=1, maximum=50
            ),
        )
        return jsonify({"code": 200, "msg": "ok", "data": digest})
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/snapshot", methods=["GET"])
def observer_project_snapshot_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        snapshot = observer_engine.project_snapshot(
            project_path,
            project_id=project_id,
            max_risks=_bounded_int(
                request.args.get("max_risks"), default=50, minimum=1, maximum=200
            ),
        )
        return jsonify({"code": 200, "msg": "ok", "data": snapshot})
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/stream", methods=["GET"])
def observer_project_stream_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
    except Exception as exc:
        return _observer_error(exc)

    header_revision = request.headers.get("Last-Event-ID")
    after_revision = _bounded_int(
        request.args.get("after_revision") or header_revision,
        default=0,
        minimum=0,
        maximum=2_147_483_647,
    )
    poll_ms = _bounded_int(
        request.args.get("poll_ms"), default=1000, minimum=250, maximum=5000
    )
    heartbeat_seconds = _bounded_int(
        request.args.get("heartbeat_seconds"),
        default=15,
        minimum=5,
        maximum=60,
    )
    once = str(request.args.get("once") or "").lower() in {"1", "true", "yes"}

    def generate():
        last_revision = after_revision
        sent_initial = False
        last_heartbeat = time.monotonic()
        try:
            while True:
                state = observer_engine.state(project_path, project_id=project_id)
                revision = int(state.get("revision") or 0)
                if not sent_initial or revision > last_revision:
                    snapshot = observer_engine.project_snapshot_from_state(state)
                    from backend.services.files.task_summary_language_service import english_task_summaries
                    snapshot = english_task_summaries(project_path, snapshot)
                    payload = {
                        "type": "observer_snapshot",
                        "data": snapshot,
                    }
                    yield (
                        f"id: {revision}\n"
                        f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    )
                    sent_initial = True
                    last_revision = max(last_revision, revision)
                    last_heartbeat = time.monotonic()
                    if once:
                        return
                now = time.monotonic()
                if now - last_heartbeat >= heartbeat_seconds:
                    yield "data: " + json.dumps(
                        {
                            "type": "heartbeat",
                            "data": {
                                "project_id": project_id,
                                "observer_revision": last_revision,
                            },
                        },
                        ensure_ascii=False,
                    ) + "\n\n"
                    last_heartbeat = now
                time.sleep(poll_ms / 1000)
        except GeneratorExit:
            return
        except Exception as exc:
            yield "data: " + json.dumps(
                {"type": "error", "message": str(exc)},
                ensure_ascii=False,
            ) + "\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@observer_bp.route("/project/risks/<risk_id>/review", methods=["POST"])
def observer_review_risk_endpoint(risk_id: str):
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        event = observer_engine.review_risk(
            project_path,
            risk_id,
            action=str(data.get("action") or ""),
            expected_review_version=_expected_nonnegative_version(
                data,
                "expected_review_version",
            ),
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
            snoozed_until=(
                str(data.get("snoozed_until") or "").strip() or None
            ),
            idempotency_key=(str(data.get("idempotency_key") or "").strip() or None),
        )
        digest = observer_engine.project_digest(project_path)
        risk = next(
            (
                item
                for item in digest.get("risks") or []
                if str((item or {}).get("risk_id") or "") == risk_id
            ),
            None,
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Risk review recorded; project health remains evidence-driven.",
                "data": {
                    "event": event.to_dict(),
                    "risk": risk,
                    "project_digest": digest,
                    "automatic_dispatch": False,
                },
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/risks/<risk_id>/escalate", methods=["POST"])
def observer_escalate_risk_endpoint(risk_id: str):
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        event = observer_engine.escalate_risk(
            project_path,
            risk_id,
            reason=str(data.get("reason") or ""),
            assigned_to=str(data.get("assigned_to") or "project_owner"),
            priority=str(data.get("priority") or "high"),
            actor_id=str(data.get("actor_id") or "user"),
            escalation_id=(str(data.get("escalation_id") or "").strip() or None),
            idempotency_key=(str(data.get("idempotency_key") or "").strip() or None),
        )
        return jsonify(
            {
                "code": 201,
                "msg": "Risk escalated for human review; no execution was dispatched.",
                "data": {
                    "event": event.to_dict(),
                    "project_digest": observer_engine.project_digest(project_path),
                    "automatic_dispatch": False,
                },
            }
        ), 201
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/escalations", methods=["GET"])
def observer_risk_escalations_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        rows = observer_engine.risk_escalations(project_path)
        return jsonify(
            {
                "code": 200,
                "msg": "ok",
                "data": {"escalations": rows, "count": len(rows)},
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/escalations/<escalation_id>/close", methods=["POST"])
def observer_close_risk_escalation_endpoint(escalation_id: str):
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        event = observer_engine.close_risk_escalation(
            project_path,
            escalation_id,
            expected_escalation_version=_expected_nonnegative_version(
                data,
                "expected_escalation_version",
            ),
            reason=str(data.get("reason") or ""),
            actor_id=str(data.get("actor_id") or "user"),
            idempotency_key=(str(data.get("idempotency_key") or "").strip() or None),
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Risk escalation closed.",
                "data": {
                    "event": event.to_dict(),
                    "escalations": observer_engine.risk_escalations(project_path),
                    "automatic_dispatch": False,
                },
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/project/objective", methods=["POST"])
def observer_project_objective_endpoint():
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        event = observer_engine.set_project_objective(
            project_path=project_path,
            objective=str(data.get("objective") or ""),
            constraints=(
                list(data.get("constraints") or [])
                if isinstance(data.get("constraints"), list)
                else []
            ),
            confirmed=bool(data.get("confirmed", False)),
            actor_id=str(data.get("actor_id") or "user"),
            source="observer_api",
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        state = observer_engine.state(project_path)
        return jsonify(
            {
                "code": 200,
                "msg": "Project objective recorded.",
                "data": {
                    "event": event.to_dict(),
                    "project": dict(state.get("project") or {}),
                },
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/tasks", methods=["GET", "POST"])
def observer_tasks_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    if request.method == "GET":
        statuses = [
            item.strip().lower()
            for item in str(request.args.get("status") or "").split(",")
            if item.strip()
        ]
        try:
            tasks = observer_engine.tasks(project_path, statuses=statuses)
            return jsonify(
                {
                    "code": 200,
                    "msg": "ok",
                    "data": {"tasks": tasks, "count": len(tasks)},
                }
            )
        except Exception as exc:
            return _observer_error(exc)

    data = _request_data()
    task = data.get("task") if isinstance(data.get("task"), dict) else data
    try:
        event = observer_engine.propose_task(
            project_path,
            task,
            actor_id=str(data.get("actor_id") or "user"),
            source="observer_api",
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        task_id = str(task.get("task_id") or task.get("id") or "").strip()
        return jsonify(
            {
                "code": 201,
                "msg": "Task proposed.",
                "data": {
                    "event": event.to_dict(),
                    "task": observer_engine.task(project_path, task_id),
                },
            }
        ), 201
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/tasks/<task_id>", methods=["GET"])
def observer_task_endpoint(task_id: str):
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        task = observer_engine.task(project_path, task_id)
        if task is None:
            return jsonify({"code": 404, "msg": "Task not found"}), 404
        return jsonify({"code": 200, "msg": "ok", "data": task})
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/tasks/<task_id>/confirm", methods=["POST"])
def observer_confirm_task_endpoint(task_id: str):
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        event = observer_engine.confirm_task(
            project_path,
            task_id,
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
            expected_task_version=_expected_task_version(data),
            source="observer_api",
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Task confirmed.",
                "data": {
                    "event": event.to_dict(),
                    "task": observer_engine.task(project_path, task_id),
                },
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/tasks/<task_id>/transition", methods=["POST"])
def observer_transition_task_endpoint(task_id: str):
    data = _request_data()
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        event = observer_engine.transition_task(
            project_path,
            task_id,
            status=str(data.get("status") or ""),
            actor_id=str(data.get("actor_id") or "user"),
            reason=str(data.get("reason") or ""),
            error=str(data.get("error") or ""),
            summary=str(data.get("summary") or ""),
            output_files=(
                list(data.get("output_files") or [])
                if isinstance(data.get("output_files"), list)
                else []
            ),
            dispatch_id=(str(data.get("dispatch_id") or "").strip() or None),
            execution_session_id=(
                str(data.get("execution_session_id") or "").strip() or None
            ),
            expected_task_version=_expected_task_version(data),
            source="observer_api",
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Task transitioned.",
                "data": {
                    "event": event.to_dict(),
                    "task": observer_engine.task(project_path, task_id),
                },
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/artifacts", methods=["GET"])
def observer_artifacts_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        artifacts = observer_engine.artifacts(project_path)
        return jsonify(
            {
                "code": 200,
                "msg": "ok",
                "data": {"artifacts": artifacts, "count": len(artifacts)},
            }
        )
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/decisions", methods=["GET", "POST"])
def observer_decisions_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    if request.method == "GET":
        try:
            decisions = observer_engine.decisions(project_path)
            return jsonify(
                {
                    "code": 200,
                    "msg": "ok",
                    "data": {"decisions": decisions, "count": len(decisions)},
                }
            )
        except Exception as exc:
            return _observer_error(exc)
    data = _request_data()
    try:
        event = observer_engine.record_decision(
            project_path=project_path,
            decision_type=str(data.get("decision_type") or "general"),
            summary=str(data.get("summary") or ""),
            rationale=str(data.get("rationale") or ""),
            actor_id=str(data.get("actor_id") or "user"),
            task_id=(str(data.get("task_id") or "").strip() or None),
            alternatives=(
                list(data.get("alternatives") or [])
                if isinstance(data.get("alternatives"), list)
                else []
            ),
            decision_id=(str(data.get("decision_id") or "").strip() or None),
            source="observer_api",
            idempotency_key=(
                str(data.get("idempotency_key") or "").strip() or None
            ),
        )
        return jsonify(
            {"code": 201, "msg": "Decision recorded.", "data": event.to_dict()}
        ), 201
    except Exception as exc:
        return _observer_error(exc)


@observer_bp.route("/rebuild", methods=["POST"])
def observer_rebuild_endpoint():
    project_path = _project_path_from_request()
    if not project_path:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        project_id = worker_gateway.store.ensure_project_id(project_path)
        state = observer_engine.rebuild(project_path, project_id=project_id)
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify(
        {
            "code": 200,
            "msg": "Observer state rebuilt from the event ledger.",
            "data": state,
        }
    )
