"""MapCore inspection and an explicitly gated human-only experimental intake.

Staged snapshots are explicitly labelled and must never masquerade as the live
legacy project. These routes are additive during the writer migration.
"""

import json

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy.exc import SQLAlchemyError

from backend.services.mapcore.binding import MapCoreAuthorityError
from backend.services.mapcore.execution_commands import ExecutionCommands, ExecutionStartError
from backend.services.mapcore.query import HiResQuery, public_data
from backend.services.mapcore.store import (
    MapCoreConflict,
    MapCoreNotConfigured,
    configured_store,
)
from backend.services.observer.user_action_capability import ObserverUserActionAuthorizationError

mapcore_bp = Blueprint("mapcore", __name__, url_prefix="/api/mapcore")


def _lean_intake_specialist(bound, worker_id, specialist_id):
    """Read existing membership only; never create, repair or migrate an instance."""
    from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry

    if not isinstance(worker_id, int) or isinstance(worker_id, bool) or worker_id <= 0:
        raise ExecutionStartError("A positive existing worker_id is required")
    if not isinstance(specialist_id, str) or not specialist_id:
        raise ExecutionStartError("An existing project Specialist instance is required")
    row = bound.store.get_entity(bound.project_id, "workspace_view", "canvas")
    roster = ((row or {}).get("payload") or {}).get("team_roster") or []
    matches = [entry for entry in roster if isinstance(entry, dict)
               and entry.get("specialist_instance_id") == specialist_id
               and str(entry.get("worker_id")) == str(worker_id)]
    if not row or row.get("deleted") or len(matches) != 1:
        raise ExecutionStartError("Choose one Specialist already bound to this project's team")
    instance = ProjectSpecialistInstanceRegistry().get_instance(
        project_path=bound.project_path, instance_id=specialist_id)
    member = matches[0]
    if (not instance or instance.legacy_worker_id != worker_id
            or not instance.roster_entry_id or instance.roster_entry_id != member.get("roster_entry_id")):
        raise ExecutionStartError("Project Specialist membership does not match the requested Worker")
    return instance, {
        "canvas_revision": row["revision"],
        "worker_id": worker_id,
        "specialist_instance_id": specialist_id,
        "roster_entry_id": instance.roster_entry_id,
    }


@mapcore_bp.post("/lean-plan")
def lean_plan():
    """Save a human's explicit minimal draft; never infer inputs or start a Run."""
    def save():
        from backend.routes.observer_routes import _require_local_ui_origin
        from backend.routes.worker_routes import _normalize_execution_session_folder
        from backend.services.mapcore.binding import resolve
        from backend.services.mapcore.events import Actor
        from backend.services.runtime.lean_execution import build_lean_plan, check_intake_profile

        _require_local_ui_origin()
        data = request.get_json(silent=True)
        profile = data.get("execution_profile", "lean-v1") if isinstance(data, dict) else "lean-v1"
        try:
            check_intake_profile(profile)
        except ValueError as exc:
            raise ExecutionStartError(str(exc)) from exc
        allowed = {"project_path", "worker_id", "specialist_instance_id", "title",
                   "source_request", "inputs", "expected_outputs", "request_id", "execution_profile"}
        if not isinstance(data, dict) or set(data) - allowed:
            raise ExecutionStartError("Lean intake accepts explicit request, input and delivery fields only")
        if (not isinstance(data.get("request_id"), str) or not data["request_id"].strip()
                or len(data["request_id"]) > 200):
            raise ExecutionStartError("A nonempty request_id of at most 200 characters is required")
        if not isinstance(data.get("project_path"), str) or not data["project_path"].strip():
            raise ExecutionStartError("A live MapCore project path is required")
        bound = resolve(_normalize_execution_session_folder(data["project_path"]))
        if not bound:
            raise ExecutionStartError("Lean intake requires a live MapCore project")
        instance, membership_guard = _lean_intake_specialist(
            bound, data.get("worker_id"), data.get("specialist_instance_id"))
        try:
            plan = build_lean_plan(source_request=data.get("source_request"), title=data.get("title"),
                                   inputs=data.get("inputs"), expected_outputs=data.get("expected_outputs"),
                                   execution_profile=profile)
        except ValueError as exc:
            raise ExecutionStartError(str(exc)) from exc
        saved = bound.tasks().create(
            plan=plan, actor=Actor("specialist", instance.instance_id, "human-lean-intake"),
            worker_id=instance.legacy_worker_id, worker_type=instance.specialist_type,
            request_id=data["request_id"], source_request=data["source_request"],
            metadata={"worker_name": instance.specialist_name, "roster_entry_id": instance.roster_entry_id,
                      "planning_origin": "explicit_lean_intake"},
            lean_membership_guard=membership_guard,
        )
        return {**saved, "planning_origin": "explicit_lean_intake", "execution_started": False}

    return _respond(save, start_check=True)


@mapcore_bp.get("/start-defaults")
def start_defaults():
    """What the UI should propose for a new Run. Selecting it still goes through start-preview and confirm."""
    from backend.services.runtime.execution_profile import start_defaults as defaults
    return jsonify({"code": 200, "data": defaults()})


@mapcore_bp.get("/start-preview")
def start_preview():
    def read():
        from backend.routes.worker_routes import _normalize_execution_session_folder
        from backend.services.mapcore.binding import resolve

        bound = resolve(_normalize_execution_session_folder(request.args.get("project_path", "")))
        if not bound:
            raise ExecutionStartError("Cannot start: no live MapCore project was found. Reopen the project and try again.")
        if not request.args.get("action_id", "").strip():
            raise ExecutionStartError("Cannot start: a task ID is required. Refresh and select the task again.")
        delivery_checks = None
        if "delivery_checks" in request.args:
            try:
                delivery_checks = json.loads(request.args["delivery_checks"])
            except (ValueError, TypeError) as exc:
                raise ExecutionStartError("Delivery checks must be valid JSON") from exc
        analysis_selection_policy = None
        if "analysis_selection_policy" in request.args:
            try:
                analysis_selection_policy = json.loads(request.args["analysis_selection_policy"])
            except (ValueError, TypeError) as exc:
                raise ExecutionStartError("Analysis selection policy must be valid JSON") from exc
        extra = {}
        if "source_fast_options" in request.args:
            try:
                extra["source_fast_options"] = json.loads(request.args["source_fast_options"])
            except (ValueError, TypeError) as exc:
                raise ExecutionStartError("Source-first experiment options must be valid JSON") from exc
        return bound.executions().preview(
            request.args.get("action_id", ""),
            execution_profile=request.args.get("execution_profile"),
            delivery_checks=delivery_checks,
            analysis_selection_policy=analysis_selection_policy,
            **extra,
        )

    return _respond(read, start_check=True)


def _store():
    return current_app.config.get("MAPCORE_STORE") or configured_store()


def _respond(operation, *, start_check=False):
    try:
        return jsonify({"code": 200, "data": public_data(operation())})
    except KeyError:
        return jsonify({"code": 404, "msg": "MapCore project or record not found"}), 404
    except MapCoreNotConfigured:
        return (
            jsonify(
                {
                    "code": 503,
                    "msg": "MapCore is not configured; existing project authority is unchanged",
                }
            ),
            503,
        )
    except MapCoreConflict as exc:
        return jsonify({"code": 409, "msg": str(exc)}), 409
    except ObserverUserActionAuthorizationError as exc:
        return jsonify({"code": 403, "msg": str(exc)}), 403
    except ExecutionStartError as exc:
        return jsonify({"code": 400, "error_code": "task_start_blocked", "msg": str(exc)}), 400
    except MapCoreAuthorityError:
        return jsonify({"code": 503, "msg": "MapCore project authority is unavailable or mismatched. Reopen the project or check backend logs."}), 503
    except (ValueError, TypeError):
        if start_check:
            current_app.logger.exception("MapCore task start validation failed")
            return jsonify({"code": 400, "error_code": "task_start_validation_failed",
                            "msg": "Unable to verify this task for Run. Check the current plan and backend logs for the cause."}), 400
        return jsonify({"code": 400, "msg": "Invalid MapCore query"}), 400
    except SQLAlchemyError:
        # Never include DSNs, credentials, raw SQL or connection errors in UI.
        return (
            jsonify({"code": 503, "msg": "MapCore database is unavailable or not initialized"}),
            503,
        )


def _int(name, default, minimum=0, maximum=200):
    value = int(request.args.get(name, default))
    if not minimum <= value <= maximum:
        raise ValueError("Query is outside its permitted range")
    return value


def _view(project_id, operation):
    store = _store()
    project = store.project(project_id)
    return {
        "authority": project["authority"],
        "is_live": project["authority"] == "mapcore",
        "source_fingerprint": (project["migration"] or {}).get("source_fingerprint"),
        "warning": (
            "Staged snapshot: not the current live project"
            if project["authority"] != "mapcore"
            else None
        ),
        **operation(store),
    }


@mapcore_bp.get("/projects/<project_id>/outline")
def outline(project_id):
    return _respond(
        lambda: _view(
            project_id,
            lambda store: store.lowres(
                project_id,
                specialist_id=request.args.get("specialist_id", ""),
                limit=_int("limit", 24, 1, 100),
            ),
        )
    )


@mapcore_bp.get("/projects/<project_id>/changes")
def changes(project_id):
    return _respond(
        lambda: _view(
            project_id,
            lambda store: store.changes_since(
                project_id, since=_int("since", 0, 0, 2**63 - 1), limit=_int("limit", 40, 1, 200)
            ),
        )
    )


@mapcore_bp.get("/projects/<project_id>/entities")
def entities(project_id):
    return _respond(
        lambda: _view(
            project_id,
            lambda store: store.list_entities(
                project_id,
                entity_type=request.args.get("type"),
                owner_id=request.args.get("owner"),
                offset=_int("offset", 0, 0, 1_000_000),
                limit=_int("limit", 30, 1, 100),
            ),
        )
    )


@mapcore_bp.get("/projects/<project_id>/entities/<entity_type>/<entity_id>")
def entity(project_id, entity_type, entity_id):
    def read(store):
        revision = _int("revision", 1, 1, 2**63 - 1) if "revision" in request.args else None
        row = store.get_entity(project_id, entity_type, entity_id, revision=revision)
        if not row:
            raise KeyError(entity_id)
        return {"entity": row}

    return _respond(lambda: _view(project_id, read))


@mapcore_bp.get("/projects/<project_id>/query")
def zoom(project_id):
    def read(store):
        return HiResQuery(store).query(
            project_id,
            specialist_id=request.args.get("specialist_id", ""),
            view=request.args.get("view", "outline"),
            query=request.args.get("query", ""),
            entity_type=request.args.get("entity_type", "task"),
            entity_id=request.args.get("entity_id", ""),
            revision=_int("revision", 1, 1, 2**63 - 1) if "revision" in request.args else None,
            offset=_int("offset", 0, 0, 2**63 - 1),
            limit=_int("limit", 20, 1, 40),
        )

    return _respond(lambda: _view(project_id, read))


@mapcore_bp.get("/projects/<project_id>/tasks/<action_id>/runs/<run_id>/tool-calls")
def tool_calls(project_id, action_id, run_id):
    return _respond(
        lambda: _view(
            project_id,
            lambda store: ExecutionCommands(store, project_id).trace(
                action_id,
                run_id,
                offset=_int("offset", 0, 0, 2**31),
                limit=_int("limit", 40, 1, 100),
            ),
        )
    )
