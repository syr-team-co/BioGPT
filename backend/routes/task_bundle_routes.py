"""File Service task files/history/update hints; never starts execution.

Canonical mount: /api/files/tasks. /api/worker/task-bundles is a compatibility
alias. Bundle and Update are internal file capabilities, not separate engines.
Preparing a plan delegates lifecycle/authorization to Session Engine.
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request, current_app
from sqlalchemy.exc import SQLAlchemyError

from backend.services.files import task_bundle_service as bundles
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.mapcore import binding as map_binding
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict
from backend.services.observer.user_action_capability import ObserverUserActionAuthorizationError

task_bundle_bp = Blueprint("task_bundles", __name__, url_prefix="/api/worker/task-bundles")


def _scope():
    from backend.routes.worker_routes import _normalize_execution_session_folder
    data = request.get_json(silent=True) or {} if request.method != "GET" else request.args.to_dict()
    project = _normalize_execution_session_folder(str(data.get("project_path") or data.get("current_folder") or ""))
    if not project:
        raise ValueError("project_path is required")
    from backend.routes.file_routes import _project_tree_target
    project = str(_project_tree_target(project)[0])
    return project, data


def _project_action(project: str, session: dict):
    from backend.routes.worker_routes import _project_execution_action_to_plan
    _project_execution_action_to_plan(project, session)


def _prepare(project: str, state: dict, data: dict, *, plan_override: dict | None = None) -> dict:
    if not state:
        raise ValueError("Task not found")
    if state.get("file_error") or state.get("deleted"):
        raise ValueError(state.get("file_error") or "Restore the task before preparing it")
    if state.get('merged_into_action_id'):
        raise ValueError(f"Task merged into {state['merged_into_action_id']}; prepare the main task instead")
    if int(data.get("expected_plan_version") or 0) != int(state["plan_version"]):
        raise ValueError("Task plan changed; refresh before preparing")
    previous = sessions.get_execution_action(project, state["session_id"], state["action_id"])
    if not previous:
        raise ValueError("Task execution session is missing")
    if data.get("expected_action_version") and int(data["expected_action_version"]) != previous["version"]:
        raise ValueError("Task changed; refresh before preparing")
    if data.get("execution_run_id") and data["execution_run_id"] != previous.get("execution_run_id"):
        raise ValueError("Execution changed; refresh before preparing")
    if previous.get("status") in bundles.BUSY:
        raise ValueError("The draft is saved; stop the active execution before preparing this version")
    resume_from = str(data.get("resume_from_execution_run_id") or "")
    if resume_from:
        bundles.history(project, state["action_id"], resume_from)
    source_plan = plan_override if plan_override is not None else state["plan"]
    intent = str(data.get("execution_intent") or ("resume" if resume_from else source_plan.get("execution_intent") or "rerun"))
    plan = {**source_plan, "execution_mode": "tool_loop", "replacement_of": {
        "action_id": state["action_id"], "task_no": state["task_no"],
        "expected_action_version": previous["version"],
    }, "execution_intent": intent,
        "base_execution_run_id": (data.get("base_execution_run_id") or resume_from or source_plan.get("base_execution_run_id")) if intent != "rerun" else None,
        "resume_from_execution_run_id": resume_from or None}
    session = sessions.propose_execution_action(
        project, worker_id=state["worker_id"], worker_type=state["worker_type"],
        specialist_instance_id=state.get("specialist_instance_id") or "",
        preferred_session_id=state["session_id"], action=plan,
    )
    _project_action(project, session)
    return sessions.build_execution_session_details(project, state["session_id"])


@task_bundle_bp.route("/<action_id>/planning", methods=["POST"])
def start_task_planning(action_id):
    from backend.services.specialist import task_planning_service as planning
    project, data = _scope()
    run = planning.start(project, action_id, data, current_app._get_current_object())
    return jsonify({"code": 200, "data": run})


@task_bundle_bp.route("/<action_id>/unit", methods=["GET"])
def read_task_unit(action_id):
    project, data = _scope()
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError("Task Unit view requires MapCore")
    return jsonify({"code": 200, "data": bound.tasks().unit_view(action_id,
                    offset=data.get("offset", 0), limit=data.get("limit", 20), run_id=data.get("run_id"))})


@task_bundle_bp.route("/<action_id>/plan", methods=["POST"])
def edit_task_plan(action_id):
    """Explicit human save edits planning only; it never starts an execution."""
    from backend.routes.observer_routes import _require_local_ui_origin
    _require_local_ui_origin()
    project, data = _scope()
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError("Direct plan editing requires MapCore")
    commands = bound.tasks()
    state, action = commands.current(action_id)
    if state.get("planning_run_id") != data.get("expected_proposal_id"):
        raise MapCoreConflict("The planning draft changed; reload before saving")
    from backend.services.mapcore.store import fingerprint
    key = data.get("request_id") or fingerprint([action_id, data])
    receipt = commands.save_plan(action_id, actor=Actor("human", "user"),
        expected_version=int(data.get("expected_action_version") or 0),
        proposal=data.get("proposal"), request_id=key, check_proposal_pointer=True,
        expected_proposal_id=data.get("expected_proposal_id"))
    # Save updates planning only. Run remains the sole execution confirmation.
    return jsonify({"code": 200, "data": receipt})


@task_bundle_bp.route("/<action_id>/references", methods=["POST"])
def attach_task_reference(action_id):
    """Bind a human-uploaded file or pasted text reference to one Task."""
    from backend.routes.observer_routes import _require_local_ui_origin
    from backend.routes.worker_routes import _normalize_execution_session_folder
    from backend.routes.file_routes import _project_tree_target
    from backend.services.files.chat_attachment_service import save_project_attachment
    from backend.services.mapcore.store import fingerprint

    _require_local_ui_origin()
    data = request.get_json(silent=True) if request.is_json else request.form
    data = data or {}
    project = _normalize_execution_session_folder(str(data.get("project_path") or ""))
    uploaded = request.files.get("file")
    pasted_text = str(data.get("text") or "").strip()
    if not project or (uploaded is None and not pasted_text):
        raise ValueError("project_path and either file or text are required")
    project = str(_project_tree_target(project)[0])
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError("Task reference upload requires MapCore")
    expected_version = int(data.get("expected_action_version") or 0)
    # Validate task state before writing the attachment; the command repeats the
    # version fence atomically when it binds the resulting descriptor.
    _state, current = bound.tasks().current(action_id)
    if current["version"] != expected_version:
        raise MapCoreConflict("Task changed; refresh before attaching the reference")
    if current.get("status") != "awaiting_confirmation" or current.get("runtime_active"):
        raise ValueError("References can only be attached before selecting Run")
    if uploaded is not None:
        reference = save_project_attachment(project_path=project, file_storage=uploaded)
    else:
        digest = fingerprint([action_id, expected_version, pasted_text])
        reference = {
            "reference_id": "text_" + digest[:20],
            "source": "pasted_text",
            "name": str(data.get("name") or "Pasted reference").strip()[:160],
            "kind": "text",
            "text": pasted_text,
        }
    receipt = bound.tasks().add_user_reference(
        action_id,
        actor=Actor("human", "user"),
        expected_version=expected_version,
        reference=reference,
        request_id=str(data.get("request_id") or fingerprint([
            action_id, expected_version, reference.get("reference_id") or reference.get("attachment_id"),
            reference.get("path") or reference.get("text"),
        ])),
    )
    return jsonify({"code": 200, "data": receipt})


@task_bundle_bp.route("/<action_id>/runs/<run_id>/publication-recovery", methods=["GET", "POST"])
def recover_task_publication(action_id, run_id):
    from backend.routes.observer_routes import _require_local_ui_origin
    project, data = _scope()
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError("Publication recovery requires MapCore")
    if request.method == "GET":
        result = bound.files().preview_publication_recovery(action_id, run_id)
    else:
        _require_local_ui_origin()
        result = bound.files().recover_publication(action_id, run_id, actor=Actor("human", "user"),
            approval_hash=data.get("approval_hash"))
    return jsonify({"code": 200, "data": result})


@task_bundle_bp.route("/<action_id>/planning-context", methods=["GET"])
def task_planning_chat_context(action_id):
    from backend.services.specialist import task_planning_service as planning
    project, data = _scope()
    context = planning.chat_context(project, action_id, data.get("operation", "modify"))
    return jsonify({"code": 200, "data": context})


@task_bundle_bp.route("/<action_id>/planning/<run_id>", methods=["GET", "DELETE"])
def task_planning_status(action_id, run_id):
    from backend.services.specialist import task_planning_service as planning
    project, _ = _scope()
    if map_binding.resolve(project):
        draft, run = (planning.discard(project, action_id, run_id) if request.method == "DELETE"
                      else planning.read(project, action_id, run_id))
        return jsonify({"code": 200, "data": {"draft": draft, "run": run, "plan_diff": planning.draft_diff(project, draft)}})
    with bundles.transaction(project):
        draft, run = planning.read(project, action_id, run_id)
        if request.method == "DELETE":
            draft, run = planning.discard(project, action_id, run_id)
    return jsonify({"code": 200, "data": {"draft": draft, "run": run, "plan_diff": planning.draft_diff(project, draft)}})


@task_bundle_bp.route("/<action_id>/planning/<run_id>/apply", methods=["POST"])
def apply_task_planning(action_id, run_id):
    from backend.services.specialist import task_planning_service as planning
    project, _ = _scope()
    bound = map_binding.resolve(project)
    if bound:
        commands = bound.tasks()
        current = commands.current(action_id)[1]
        if current['status'] in {'paused', 'stopping'}:
            from backend.routes.mapcore_live_adapter import release_paused
            release_paused(bound, action_id)
        commands.adopt(action_id, run_id, actor=Actor("human", "user"), request_id=run_id)
        state, _ = commands.current(action_id)
        return jsonify({"code": 200, "data": commands.session_view(state["session_id"], selected_action_id=action_id)})
    with bundles.transaction(project):
        draft, run = planning.read(project, action_id, run_id)
        if draft.get("status") == "applied":
            state, action = planning.current(project, action_id)
            if action["version"] != draft["applied_action_version"]:
                raise ValueError("The applied task has changed; refresh")
            planning.record_change(project, draft, "change_adopted", action_version=action["version"],
                execution_run_id=action.get("execution_run_id"), plan_version=action.get("plan_version"),
                delivery_version=action.get("delivery_version"), status=action["status"], execution_started=False)
            return jsonify({"code": 200, "data": sessions.build_execution_session_details(project, state["session_id"])})
        if draft.get("status") != "ready" or run.get("status") != "completed":
            raise ValueError("This planning draft is not ready or has been discarded")
        state, action = planning.assert_base_for_adoption(project, draft)
    # Wait outside the File Service lock: Runtime exit callbacks need that lock.
    if action.get("pause_state") == "paused":
        from backend.routes.worker_routes import _release_paused_execution
        _release_paused_execution(project, state["session_id"], action_id,
            action["execution_run_id"], action["version"])
    with bundles.transaction(project):
        draft, run = planning.read(project, action_id, run_id)
        if draft.get("status") != "ready":
            raise ValueError("Draft was discarded or accepted elsewhere; refresh")
        state, action = planning.assert_base_for_adoption(project, draft)
        # Validate/propose before publishing the portable plan. A rejected
        # proposal must not replace the previous saved draft or contract.
        plan = {**draft["proposal"]["plan"], "change_assessment": {
            **(draft["proposal"]["plan"].get("change_assessment") or {}), "proposal_id": run_id}}
        details = _prepare(project, state, {"expected_plan_version": state["plan_version"]}, plan_override=plan)
        accepted = sessions.get_execution_action(project, state["session_id"], action_id)
        planning.adopted(project, draft, accepted)
    return jsonify({"code": 200, "data": details})


@task_bundle_bp.errorhandler(ValueError)
@task_bundle_bp.errorhandler(OSError)
@task_bundle_bp.errorhandler(MapCoreConflict)
def _bad_request(exc):
    return jsonify({"code": 409, "msg": str(exc)}), 409


@task_bundle_bp.errorhandler(SQLAlchemyError)
def _storage_unavailable(exc):
    return jsonify({"code": 503, "msg": "MapCore storage unavailable; receipt not obtained. Retry the same request before submitting another plan."}), 503


@task_bundle_bp.errorhandler(ObserverUserActionAuthorizationError)
def _human_required(exc):
    return jsonify({"code": 403, "msg": str(exc)}), 403


@task_bundle_bp.route("", methods=["GET"])
def list_bundles():
    project, data = _scope()
    bound = map_binding.resolve(project)
    if bound:
        if data.get("scan") == "1":
            raise ValueError("Legacy adoption/scanning cannot mutate a MapCore project")
        rows = bound.store.list_entities(bound.project_id, entity_type="task", limit=100,
            offset=int(data.get("offset") or 0), include_deleted=True)
        from backend.services.mapcore.read_models import CardSnapshot
        commands = bound.tasks()
        tasks = []
        with bound.store.read_snapshot() as conn:
            cards = CardSnapshot.load(conn, bound.project_id, {row["entity_id"]: row for row in rows["items"]},
                                      include_deleted=True)
            for row in rows["items"]:
                state, action = commands._view(conn, row, cards=cards)
                tasks.append({**state, 'deleted': row['deleted'],
                    'merged_into_action_id': row['payload'].get('merged_into_action_id'),
                    "action_version": action["version"], "action_status": action["status"]})
        return jsonify({"code": 200, "data": {"tasks": tasks, "authority": "mapcore", "next_offset": rows["next_offset"]}})
    # Explicit project-level opening is the migration boundary, never Chat GET.
    if data.get("adopt_legacy") == "1":
        with bundles.transaction(project):
            from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json, save_plan_json
            plan = load_plan_json(project)
            adopted = {}
            for session in sessions.list_execution_sessions(project):
                changed = False
                known_ids = {a.get("action_id") for a in session.get("actions") or []}
                for node in (plan or {}).get("nodes") or []:
                    identity = node.get("action_id") or node.get("id")
                    if (node.get("type") == "execution_action" and identity not in known_ids
                            and node.get("execution_session_id") == session["session_id"]
                            and (node.get("action_status") == "completed" or node.get("status") in {"success", "succeeded", "completed"})
                            and node.get("output_dir")):
                        # Older single-current-action Sessions lost their early
                        # actions, but the server's canvas projection retains them.
                        historical = {**node, "action_id": identity, "status": "completed",
                                      "version": int(node.get("action_version") or 1),
                                      "title": node.get("title") or node.get("label"),
                                      "output_files": node.get("outputs") or [],
                                      "legacy_projection": True}
                        session = sessions._put_execution_action(session, historical, select=False)
                        known_ids.add(identity)
                        changed = True
                for action in session.get("actions") or []:
                    if bundles.can_adopt_action(project, action):
                        if not bundles.read_task(project, action["action_id"], refresh=False):
                            bundles.ensure_task(project, session, action)
                            bundles.sync_execution(project, session, action)
                        if not action.get("task_root_dir"):
                            action["task_root_dir"] = action["output_dir"]
                            action["execution_run_id"] = f"legacy_{action['action_id']}"
                            session = sessions._put_execution_action(session, action, select=False)
                            bundles.sync_execution(project, session, action)
                            changed = True
                        adopted[action["action_id"]] = action
                if changed:
                    sessions._write_json_atomic(sessions.execution_session_file_path(project, session["session_id"]), session)
            if adopted:
                # Add only identity metadata once. Opening a project must not
                # re-run dependency resolution for every historical action.
                if isinstance(plan, dict):
                    plan_changed = False
                    for node in plan.get("nodes") or []:
                        action = adopted.get(node.get("action_id") or node.get("id"))
                        if action:
                            metadata = dict(task_root_dir=action["task_root_dir"], execution_run_id=action["execution_run_id"],
                                            run_history=bundles.history(project, action["action_id"]),
                                            graph_baseline=bundles.ensure_graph_baseline(project, action["action_id"]))
                            if any(node.get(k) != v for k, v in metadata.items()):
                                node.update(metadata)
                                plan_changed = True
                    if plan_changed:
                        save_plan_json(project, plan)
    bundles.watch_project(project)
    result = bundles.reconcile(project, discover=data.get("scan") == "1", auto_discover=True)
    for state in result['tasks']:
        current = sessions.get_execution_action(project, state['session_id'], state['action_id']) or {}
        state['action_version'] = current.get('version')
        state['action_status'] = current.get('status')
    return jsonify({"code": 200, "data": result})


@task_bundle_bp.route("/updates", methods=["GET"])
def task_updates():
    project, _ = _scope()
    from backend.services.files.task_update_service import project_updates
    return jsonify({"code": 200, "data": project_updates(project)})


@task_bundle_bp.route('/merge', methods=['POST'])
def merge_tasks():
    from backend.services.session.project_task_tool_service import project_tasks
    project, data = _scope()
    result = project_tasks(project, scope_key='project', specialist_instance_id='user', operation='merge',
        **{k: data.get(k) for k in ('target_action_id', 'source_action_id', 'expected_target_version',
                                  'expected_source_version', 'reason')})
    return jsonify({'code': 200, 'data': result})


@task_bundle_bp.route("/<action_id>", methods=["GET", "PATCH"])
def task_file(action_id):
    project, data = _scope()
    if request.method == "PATCH":
        current_state = bundles.read_task(project, action_id, refresh=False)
        current = sessions.get_execution_action(project, current_state.get("session_id", ""), action_id) if current_state else None
        if current and current.get("status") in bundles.BUSY and current.get("pause_state") != "paused":
            raise ValueError("Pause the task and wait for Runtime acknowledgement before editing")
        state = bundles.save_plan(project, action_id, data.get("plan") or {}, int(data.get("expected_plan_version") or 0))
    else:
        state = bundles.read_task(project, action_id)
    if not state:
        return jsonify({"code": 404, "msg": "Task folder is not registered; refresh task folders first"}), 404
    return jsonify({"code": 200, "data": state})


@task_bundle_bp.route("/<action_id>/prepare", methods=["POST"])
def prepare_task(action_id):
    project, data = _scope()
    with bundles.transaction(project):
        state = bundles.read_task(project, action_id)
        return jsonify({"code": 200, "data": {"execution_session": _prepare(project, state, data)}})


@task_bundle_bp.route("/<action_id>/runs/<run_id>", methods=["GET"])
def read_run(action_id, run_id):
    project, _ = _scope()
    receipt = bundles.history(project, action_id, run_id)
    from backend.services.files.file_location_service import view_paths
    current_files = view_paths(project, receipt.get('output_files'))
    if current_files != (receipt.get('output_files') or []):
        # Display current links without changing the trusted historical receipt.
        receipt = {**receipt, 'recorded_output_files': receipt.get('output_files'), 'output_files': current_files,
                   'output_bundle': {'root_path': '', 'files': [{'path': p if isinstance(p, str) else p.get('path')} for p in current_files],
                                     'file_count': len(current_files), 'directories': []}}
    return jsonify({"code": 200, "data": receipt})


@task_bundle_bp.route("/<action_id>/move", methods=["POST"])
def move_task(action_id):
    project, data = _scope()
    state = bundles.relocate(project, action_id, str(data.get("destination") or ""))
    session = sessions.get_execution_session(project, state["session_id"])
    _project_action(project, session)
    return jsonify({"code": 200, "data": state})


@task_bundle_bp.route("/<action_id>/runs/<run_id>/delete", methods=["POST"])
def delete_run(action_id, run_id):
    from backend.services.files.task_run_lifecycle_service import delete_run as remove_version
    from backend.routes.worker_routes import _project_execution_action_to_plan
    project, data = _scope()
    bound = map_binding.resolve(project)
    if bound:
        from backend.routes.observer_routes import _require_local_ui_origin
        from backend.services.files.task_run_discard import discard
        _require_local_ui_origin()
        return jsonify({'code': 200, 'data': discard(bound.files(), action_id, run_id,
            actor=Actor('human', 'user'), approval_hash=str(data.get('approval_hash') or ''), historical=True)})
    result = remove_version(project, action_id, run_id,
        expected_action_version=int(data.get('expected_action_version') or 0),
        expected_plan_version=int(data.get('expected_plan_version') or 0),
        confirmation_token=str(data.get('confirmation_token') or ''))
    if result.get('needs_confirmation'):
        return jsonify({'code': 409, 'msg': result['message'], 'data': result}), 409
    session = result['execution_session']
    _project_execution_action_to_plan(project, session, action_id)
    result['execution_session'] = sessions.build_execution_session_details(project, session['session_id'])
    return jsonify({'code': 200, 'data': result})


@task_bundle_bp.route('/<action_id>/runs/<run_id>/delete-preview', methods=['GET'])
def delete_run_preview(action_id, run_id):
    from backend.services.files.task_run_discard import preview
    project, _ = _scope()
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError('Historical execution deletion requires MapCore')
    result = preview(bound.files(), action_id, run_id, historical=True)
    return jsonify({'code': 200, 'data': {k: v for k, v in result.items() if k != 'snapshot'}})


@task_bundle_bp.route("/<action_id>/runs/<run_id>/discard-preview", methods=["GET"])
def discard_run_preview(action_id, run_id):
    from backend.services.files.task_run_discard import preview
    project, _ = _scope()
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError("Run discard requires MapCore")
    result = preview(bound.files(), action_id, run_id)
    return jsonify({"code": 200, "data": {k: v for k, v in result.items() if k != 'snapshot'}})


@task_bundle_bp.route("/<action_id>/runs/<run_id>/discard", methods=["POST"])
def discard_run(action_id, run_id):
    from backend.routes.observer_routes import _require_local_ui_origin
    from backend.services.files.task_run_discard import discard
    _require_local_ui_origin()
    project, data = _scope()
    bound = map_binding.resolve(project)
    if not bound:
        raise ValueError("Run discard requires MapCore")
    return jsonify({"code": 200, "data": discard(bound.files(), action_id, run_id,
        actor=Actor("human", "user"), approval_hash=str(data.get('approval_hash') or ''))})


@task_bundle_bp.route('/<action_id>/discard-<mode>-preview', methods=['GET'])
def discard_task_version_preview(action_id, mode):
    from backend.services.files.task_version_discard import preview
    project, _ = _scope()
    bound = map_binding.resolve(project)
    if not bound or mode not in {'version', 'plan', 'results'}:
        raise ValueError('Version/Plan discard requires MapCore')
    result = preview(bound.files(), action_id, mode=mode)
    return jsonify({'code': 200, 'data': {k: v for k, v in result.items() if k != 'snapshot'}})


@task_bundle_bp.route('/<action_id>/discard-<mode>', methods=['POST'])
def discard_task_version(action_id, mode):
    from backend.routes.observer_routes import _require_local_ui_origin
    from backend.services.files.task_version_discard import discard
    _require_local_ui_origin()
    project, data = _scope()
    bound = map_binding.resolve(project)
    if not bound or mode not in {'version', 'plan', 'results'}:
        raise ValueError('Version/Plan discard requires MapCore')
    return jsonify({'code': 200, 'data': discard(bound.files(), action_id, mode=mode,
        actor=Actor('human', 'user'), approval_hash=str(data.get('approval_hash') or ''))})


@task_bundle_bp.route("/<action_id>/trash", methods=["POST"])
def trash_task(action_id):
    project, data = _scope()
    with bundles.transaction(project):
        state = bundles.delete_task(project, action_id, int(data.get("expected_action_version") or 0))
        session = sessions.get_execution_session(project, state["session_id"])
        _project_action(project, session)
        return jsonify({"code": 200, "data": state})


@task_bundle_bp.route("/<action_id>/restore", methods=["POST"])
def restore_task(action_id):
    project, _ = _scope()
    state = bundles.restore(project, action_id)
    _project_action(project, sessions.get_execution_session(project, state["session_id"]))
    return jsonify({"code": 200, "data": state})


@task_bundle_bp.route("/import", methods=["POST"])
def import_task():
    """Import a folder as a fresh, unconfirmed card; never trust imported status."""
    project, data = _scope()
    with bundles.transaction(project):
        return _import_folder(project, data)


def _import_folder(project: str, data: dict):
    source_dir = str(data.get("source_dir") or "")
    source = bundles.safe_path(project, source_dir)
    raw = bundles.read_json(source / "task_card.json")
    plan = bundles.validate_plan(raw)
    target_session = sessions.get_execution_session(project, str(data.get("execution_session_id") or ""))
    if not target_session:
        raise ValueError("Choose a Specialist execution session for this imported task")
    source_id = str(raw.get("action_id") or "")
    for existing in bundles.states(project):
        existing_root = bundles.safe_path(project, existing["root_dir"])
        if not existing.get("deleted") and (source.is_relative_to(existing_root) or existing_root.is_relative_to(source)):
            raise ValueError("This folder is already registered; import a separate copy instead")
    plan["execution_mode"] = "tool_loop"
    # Expected outputs belong to the NEW run, not to a path from the source project.
    imported_outputs = []
    for value in plan.get("expected_outputs") or []:
        parts = value.replace("\\", "/").split("/")
        category = next((i for i, part in enumerate(parts) if part in {"plots", "tables", "scripts", "objects"}), None)
        imported_outputs.append("/".join(parts[category:]) if category is not None else parts[-1])
    plan["expected_outputs"] = imported_outputs
    session = sessions.propose_execution_action(
        project, worker_id=target_session["worker_id"], worker_type=target_session["worker_type"],
        specialist_instance_id=target_session.get("specialist_instance_id") or "",
        preferred_session_id=target_session["session_id"], action=plan,
    )
    action = session["current_action"]
    state = bundles.read_task(project, action["action_id"], refresh=False)
    # Adopt the user's selected copy in place. No large artifacts are copied or moved.
    generated_root = bundles.safe_path(project, state["root_dir"])
    next_attempt = max([int(p.name) for p in (source / "runs").iterdir() if p.is_dir() and p.name.isdigit()] or [0]) + 1 if (source / "runs").is_dir() else 1
    old_output = action["output_dir"]
    new_output = f"{source_dir}/runs/{next_attempt:03d}"
    action = bundles._rewrite_paths(action, old_output, new_output)
    action.update(task_root_dir=source_dir, output_dir=new_output, runtime_output_dir=new_output, attempt_no=next_attempt)
    action["action_hash"] = sessions._execution_action_plan_hash(action)
    session = sessions._put_execution_action(session, action, select=True)
    state.update(root_dir=source_dir, plan=bundles.plan_from(action), plan_hash=bundles.plan_hash(action))
    state["imported_from"] = {"action_id": source_id, "source_dir": source_dir, "verification": "unverified"}
    bundles.write_json(bundles._store(project) / action["action_id"] / "imported_card.json", raw)
    sessions._write_json_atomic(sessions.execution_session_file_path(project, session["session_id"]), session)
    bundles._save_state(project, state)
    bundles.ensure_task(project, session, action, publish_plan=True)
    # Only the just-created empty placeholder is removed; imported results remain.
    if set(p.name for p in generated_root.iterdir()) == {"task_card.json"}:
        (generated_root / "task_card.json").unlink()
        generated_root.rmdir()
    bundles._event(project, action["action_id"], "imported", state["imported_from"])
    _project_action(project, session)
    return jsonify({"code": 200, "data": {"execution_session": sessions.build_execution_session_details(project, session["session_id"])}})
