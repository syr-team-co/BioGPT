"""Existing local-browser goal routes backed by HiRes, not legacy Observer JSON."""

from flask import jsonify, request

from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import fingerprint


def map_response(bound, data, specialist_id):
    from backend.routes import observer_routes as security

    receipt = None
    session_id, created = "", False
    if request.method == "PUT":
        security._require_local_ui_origin()
        session_id, _ = security._browser_user_session(create=False)
        actor = Actor(
            "human", security.observer_user_action_capabilities.actor_id_for_session(session_id)
        )
        candidate = data.get("project_map") if isinstance(data.get("project_map"), dict) else data
        version = security._expected_nonnegative_version(data, "expected_map_version")
        receipt = bound.goals().update(
            specialist_id=specialist_id,
            direction=candidate.get("direction", ""),
            milestones=candidate.get("milestones", []),
            actor=actor,
            expected_version=version,
            request_id=str(data.get("idempotency_key") or "")
            or fingerprint([specialist_id, version, candidate]),
        )
    project_map = bound.goals().view(specialist_id)
    capabilities = {}
    if request.method == "GET":
        session_id, created = security._browser_user_session(create=True)
        capabilities = security._review_capabilities_for_map(
            project_path=bound.project_path,
            specialist_instance_id=specialist_id,
            project_map=project_map,
            browser_session_id=session_id,
        )
    response = jsonify(
        {
            "code": 200,
            "msg": "Project Map updated." if receipt else "ok",
            "data": {
                "authority": "mapcore",
                "project_id": bound.project_id,
                "specialist_instance_id": specialist_id or None,
                "project_map": project_map,
                "event": None,
                "command_receipt": receipt,
                "review_capabilities": capabilities,
                "user_action_security_model": "local_single_user_same_origin_ui",
            },
        }
    )
    response.headers["Cache-Control"] = "no-store"
    if created:
        response.set_cookie(
            security.REVIEW_SESSION_COOKIE,
            session_id,
            httponly=True,
            secure=bool(request.is_secure),
            samesite="Strict",
            path="/api/observer/project-map",
        )
    return response


def review_response(bound, data, specialist_id, aim_id, decision, version, actor_id):
    # Caller has already consumed the exact browser/version/aim/action capability.
    receipt = bound.goals().review(
        specialist_id=specialist_id,
        aim_id=aim_id,
        decision=decision,
        expected_version=version,
        actor=Actor("human", actor_id),
        reason=data.get("reason", ""),
        request_id=str(data.get("idempotency_key") or "")
        or fingerprint([specialist_id, aim_id, version, decision, data.get("reason", "")]),
    )
    response = jsonify(
        {
            "code": 200,
            "msg": (
                "Milestone completion accepted."
                if decision == "accept"
                else "Milestone completion rejected."
            ),
            "data": {
                "authority": "mapcore",
                "event": None,
                "command_receipt": receipt,
                "specialist_instance_id": specialist_id or None,
                "project_map": bound.goals().view(specialist_id),
            },
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response
