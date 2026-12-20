"""Cutover adapter for existing frontend URLs. Never falls back after binding."""

import json

from flask import Response, jsonify, request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict, fingerprint
from backend.services.files.mapcore_task_files import propose_task_change
from backend.services.observer.user_action_capability import ObserverUserActionAuthorizationError

HUMAN = Actor("human", "local-workspace-user")


def release_paused(bound, aid):
    """Wait outside SQL transactions for actual foreground exit, not a UI flag."""
    import time

    action = bound.tasks().current(aid)[1]
    if action["status"] == "paused":
        bound.executions().control(
            aid,
            action["execution_run_id"],
            actor=HUMAN,
            command="stop",
            expected_control_version=action["control_version"],
            request_id="release:"
            + action["execution_run_id"]
            + ":"
            + str(action["control_version"]),
        )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        current = bound.tasks().current(aid)[1]
        if not current.get("runtime_active"):
            return
        time.sleep(0.25)
    raise MapCoreConflict(
        "Stop requested. Runtime has not yet verified process exit; wait and retry."
    )


def file_view(receipt):
    change = receipt.get("task_change") or {}
    source = (change.get("tasks") or {}).get(change.get("action_id"), {})
    target = (change.get("tasks") or {}).get(change.get("target_action_id"), {})
    return {
        **receipt,
        "ok": True,
        "authority": "mapcore",
        "path": receipt.get("source"),
        "item_count": receipt.get("entry_count", 0),
        "undone_by": receipt.get("reversed_by"),
        "items": receipt.get('items') or [{"source": receipt.get("source"), "destination": receipt.get("destination")}],
        "status": {
            "preview": "pending",
            "ready": "queued",
            "completed": "succeeded",
            "recovery_required": "failed",
            "cancelled": "rejected",
        }.get(receipt["status"], receipt["status"]),
        "result": {
            "recoverable": receipt["status"] == "completed" and not receipt.get("reversed_by")
            and not receipt['operation'].startswith('external_')
            and receipt['operation'] not in {'mkdir', 'publish', 'discard_run'}
            and (receipt['operation'] != 'write' or bool(receipt.get('backup')))
        },
        "managed_change": True,
        **(
            {"task_recycle": {**source, "action_id": change["action_id"]}}
            if change.get("kind") == "trash"
            else {}
        ),
        **(
            {
                "merge_preview": {
                    "source_task_no": source.get("task_no"),
                    "target_task_no": target.get("task_no"),
                    "reason": "Source files are kept in a named subtree; original producer identities and execution records remain.",
                    "conflict_count": 0,
                    "affected_task_count": len(receipt.get("affected_artifact_ids") or []),
                }
            }
            if change.get("kind") == "merge"
            else {}
        ),
    }


def _session(bound, aid):
    state, _ = bound.tasks().current(aid)
    return bound.tasks().session_view(state["session_id"], selected_action_id=aid)


def _task_file(bound, aid, operation, data):
    state, action = bound.tasks().current(aid)
    receipt = propose_task_change(
        bound.files(),
        action_id=aid,
        operation=operation,
        actor=HUMAN,
        expected_version=int(
            data.get("expected_action_version") or data.get("expected_source_version") or 0
        ),
        request_id=data.get("request_id") or fingerprint([aid, operation, data]),
        destination=data.get("destination", ""),
        target_action_id=data.get("target_action_id", ""),
        expected_target_version=data.get("expected_target_version"),
    )
    # These card controls already have a user confirmation dialog. File-service
    # leases still pin the exact manifest and metadata versions before queueing.
    receipt = bound.files().approve(
        receipt["operation_id"],
        actor=HUMAN,
        expected_revision=receipt["revision"],
        plan_hash=receipt["plan_hash"],
    )
    return {
        "file_operation": file_view(receipt),
        "execution_session": _session(bound, aid),
        "message": "File change queued; the card changes after filesystem verification.",
    }


def actions(bound, data, operation):
    aid = str(data.get("action_id") or "")
    if not operation:
        # Existing UI selects by roster, not by a session ID. Resolve the
        # read-only binding from SQL and preserve the public response envelope.
        sid = str(data.get("execution_session_id") or "")
        roster = str(data.get("roster_entry_id") or "")
        specialist = str(data.get("specialist_instance_id") or "")
        worker_id = int(data.get("worker_id") or 0)
        if not (sid or roster or specialist or worker_id):
            raise ValueError("A Specialist or Execution Session identity is required")
        with bound.store.read_snapshot() as conn:
            e = db.entities.c
            query = select(db.entities).where(
                e.project_id == bound.project_id, e.entity_type == "execution_session", e.deleted.is_(False),
            )
            if data.get("view") == "selected" and aid:
                # The same Specialist may own multiple sessions. Resolve the
                # requested card first, still enforcing all identity checks below.
                task = db.entities.alias("selected_task").c
                query = query.where(e.entity_id == select(task.payload["execution_session_id"].as_string()).where(
                    task.project_id == bound.project_id, task.entity_type == "task",
                    task.entity_id == aid, task.deleted.is_(False),
                ).scalar_subquery())
            rows = conn.execute(query.order_by(e.updated_at.desc())).mappings()
            found = None
            for row in rows:
                value = {**row["payload"], **row["payload"].get("metadata", {})}
                if sid and row["entity_id"] != sid:
                    continue
                if roster and value.get("roster_entry_id") != roster:
                    continue
                if specialist and row["owner_id"] != specialist:
                    continue
                if worker_id and int(value.get("worker_id") or 0) != worker_id:
                    continue
                found = (row["entity_id"], value)
                break
        if not found:
            raise ValueError("Execution Session not found for this Specialist")
        sid, metadata = found
        cursor = None
        if data.get("view") == "selected" and data.get("after_sequence"):
            try:
                cursor = (str(data.get("known_run_id") or ""), int(data["after_sequence"]),
                          str(data.get("after_call_id") or ""))
            except (TypeError, ValueError):
                pass  # Old/invalid cursors simply read a full snapshot.
        return {
            **{
                k: metadata.get(k)
                for k in (
                    "worker_id",
                    "worker_type",
                    "worker_name",
                    "roster_entry_id",
                    "specialist_instance_id",
                )
            },
            "authority": "mapcore",
            "execution_session": bound.tasks().session_view(
                sid, selected_action_id=aid or None, selected_only=data.get("view") == "selected",
                receipt_cursor=cursor
            ),
        }
    state, action = bound.tasks().current(aid)
    if data.get("execution_session_id") != state["session_id"]:
        raise ValueError("Action belongs to another Execution Session")
    version = int(data.get("expected_action_version") or 0)
    if version != action["version"]:
        raise MapCoreConflict("Task changed; refresh before control")
    key = str(data.get("request_id") or fingerprint([aid, operation, data]))
    if operation == "confirm":
        bound.executions().confirm(
            aid,
            actor=HUMAN,
            expected_version=version,
            approval_hash=data.get("approval_hash", ""),
            request_id=key,
            execution_profile=data.get("execution_profile"),
            delivery_checks=data.get("delivery_checks"),
            analysis_selection_policy=data.get("analysis_selection_policy"),
            **({"source_fast_options": data["source_fast_options"]} if "source_fast_options" in data else {}),
        )
    elif operation == "cancel":
        return _task_file(bound, aid, "trash", data)
    elif operation in {"pause", "resume", "stop", "cancel-run", "withdraw", "release-paused"}:
        if operation == 'cancel-run' and not data.get('execution_run_id'):
            raise ValueError('An exact execution_run_id is required to cancel a Run')
        if data.get("execution_run_id") and data["execution_run_id"] != action.get(
            "execution_run_id"
        ):
            raise MapCoreConflict("Task has a different current execution")
        if "expected_control_version" not in data:
            raise ValueError("Current control version is required")
        bound.executions().control(
            aid,
            action["execution_run_id"],
            actor=HUMAN,
            command=operation if operation in {"pause", "resume", "cancel-run"} else "stop",
            expected_control_version=int(data["expected_control_version"]),
            request_id=key,
        )
        if operation == "release-paused":
            release_paused(bound, aid)
        elif operation == 'cancel-run':
            from backend.services.runtime.task_run_cancel_service import finalize
            finalize(bound, aid, action['execution_run_id'])
    else:
        raise ValueError("Unknown task control")
    return {"execution_session": _session(bound, aid), "authority": "mapcore"}


def task_api(bound, endpoint, values, data):
    aid, run_id = values.get("action_id"), values.get("run_id")
    if endpoint == "prepare_task":
        bound.executions().prepare_attempt(
            aid,
            actor=HUMAN,
            expected_version=int(data.get("expected_action_version") or 0),
            mode=data.get("execution_intent", "rerun"),
            request_id=fingerprint([aid, data]),
        )
        return {"execution_session": _session(bound, aid)}
    if endpoint == "read_run":
        row = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + run_id)
        if not row or row['deleted']:
            raise ValueError("Execution record not found")
        current = bound.tasks().current(aid)[1]
        # Only identity is shared with the live card. Missing historical fields
        # must not inherit a later Run's resume edge, status, results or Plan.
        result = {k: current.get(k) for k in (
            "action_id", "task_no", "task_number", "title", "worker_id", "worker_name",
            "worker_type", "specialist_instance_id", "roster_entry_id",
        )}
        result.update(row["payload"])
        result["authority"] = "mapcore"
        result["execution_run_id"] = run_id
        result.setdefault("execution_intent", "rerun")
        result.setdefault("base_execution_run_id", None)
        # Historical contract/plan, never the current revision's proposed work.
        ref = row["payload"].get("contract_ref")
        if ref:
            contract = bound.store.get_entity(
                bound.project_id, "execution_contract", ref["entity_id"], revision=ref["revision"]
            )
            result.update(contract["payload"]["plan"])
            result.update({k: contract["payload"].get(k) for k in (
                "execution_intent", "base_execution_run_id", "plan_version", "delivery_version",
            )})
        calls, offset = [], 0
        while True:
            page = bound.executions().trace(aid, run_id, offset=offset, limit=100)
            calls.extend(page["calls"])
            if page["next_offset"] is None:
                break
            offset = page["next_offset"]
        result["tool_calls"] = calls
        # Published replacements move old evidence to backup locations. A
        # historical record must never preview a newer file at its old name.
        if row["payload"].get("published_artifact_ids"):
            evidence = []
            for key in row["payload"]["published_artifact_ids"]:
                artifact = bound.store.get_entity(bound.project_id, "artifact", key)
                if artifact:
                    evidence.append({"artifact_id": key, "path": artifact["payload"]["path"], "revision": artifact["revision"]})
            result["output_files"] = [e["path"] for e in evidence]
            result["output_dir"] = ""
            result["output_bundle"] = None
            result["result_digest"] = {**result.get("result_digest", {}), "evidence": evidence}
        return result
    if endpoint in {"trash_task", "move_task"}:
        return _task_file(bound, aid, "trash" if endpoint == "trash_task" else "move", data)
    if endpoint == "merge_tasks":
        return file_view(
            propose_task_change(
                bound.files(),
                action_id=data.get("source_action_id"),
                operation="merge",
                actor=HUMAN,
                expected_version=int(data.get("expected_source_version") or 0),
                target_action_id=data.get("target_action_id"),
                expected_target_version=data.get("expected_target_version"),
                request_id=fingerprint(["merge", data]),
            )
        )
    if endpoint == "restore_task":
        row = bound.store.get_entity(bound.project_id, "task", aid)
        operation_id = (row or {}).get("payload", {}).get("recycle_operation_id")
        if not operation_id:
            raise ValueError("Task has no reversible recycle operation")
        preview = bound.files().propose(
            actor=HUMAN,
            operation="restore",
            request_id="restore:" + operation_id,
            undo_of=operation_id,
        )
        return file_view(
            bound.files().approve(
                preview["operation_id"],
                actor=HUMAN,
                expected_revision=preview["revision"],
                plan_hash=preview["plan_hash"],
            )
        )
    if endpoint == "task_updates":
        from backend.services.mapcore.read_models import task_updates

        if data.get("view") == "changes":
            return task_updates(bound, with_revision=True, since=data.get("since"))
        return task_updates(bound)
    return None


def files_api(bound, endpoint, values, data):
    files = bound.files()
    oid = values.get("operation_id")
    if endpoint == "recent":
        with bound.store.read_snapshot() as conn:
            rows = conn.execute(
                select(db.entities)
                .where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "file_operation",
                )
                .order_by(db.entities.c.updated_at.desc())
                .offset(max(0, int(data.get("offset") or 0)))
                .limit(20)
            ).mappings()
            return [file_view(files._receipt(row)) for row in rows]
    if endpoint == "receipt":
        return file_view(files.receipt(oid))
    if endpoint == "decision":
        if data.get("decision") == "approve":
            if not data.get("plan_hash") or data.get("expected_revision") is None:
                raise ValueError("Review the current file-change preview before approval")
            return file_view(
                files.approve(
                    oid,
                    actor=HUMAN,
                    expected_revision=int(data["expected_revision"]),
                    plan_hash=data["plan_hash"],
                )
            )
        if data.get("decision") != "reject":
            raise ValueError("Choose approve or reject")
        return file_view(files.cancel_unapplied(oid, actor=HUMAN))
    if endpoint == "control":
        if data.get("operation") == "stop":
            return file_view(files.cancel_unapplied(oid, actor=HUMAN))
        if data.get("operation") == "resume":
            return file_view(files.receipt(oid))  # Runner retries exact recovery journal.
        raise ValueError("Unsupported file control")
    operation = (
        "restore"
        if endpoint == "restore" or data.get("operation") == "undo"
        else data.get("operation")
    )
    if operation not in {"move", "trash", "restore"}:
        raise ValueError("Choose move, trash or restore; task merge is a task-level command")
    if operation in {"move", "trash"}:
        from backend.services.mapcore.planning_dependencies import relative_path

        path = relative_path(data.get("path", ""), bound.project_path)
        with bound.store.read_snapshot() as conn:
            rows = conn.execute(
                select(db.entities).where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "task",
                    db.entities.c.deleted.is_(False),
                )
            ).mappings()
            task = next((r for r in rows if r["payload"].get("task_root_dir") == path), None)
        if task:
            return file_view(
                propose_task_change(
                    files,
                    action_id=task["entity_id"],
                    operation=operation,
                    actor=HUMAN,
                    expected_version=int(task["payload"].get("version") or 1),
                    request_id=fingerprint([endpoint, oid, data]),
                    destination=data.get("destination", ""),
                )
            )
    return file_view(
        files.propose(
            actor=HUMAN,
            operation=operation,
            path=data.get("path", ""),
            destination=data.get("destination", ""),
            undo_of=oid or data.get("operation_id", ""),
            request_id=fingerprint([endpoint, oid, data]),
        )
    )


def install(app):
    from backend.services.mapcore.project_bootstrap import install as install_bootstrap
    install_bootstrap(app)

    @app.before_request
    def route_live_map():
        endpoint = str(request.endpoint or "")
        prefix, _, name = endpoint.rpartition(".")
        worker = prefix == "worker" and "/execution-session/actions" in request.path
        tasks = prefix in {"task_bundles", "file_tasks"} and name in {
            "prepare_task",
            "read_run",
            "trash_task",
            "move_task",
            "merge_tasks",
            "restore_task",
            "task_updates",
        }
        files = prefix == "project_chat_files"
        project_api = prefix == "projects"
        context_init = prefix == "biomanager" and name == "init_context_stream"
        if not (worker or tasks or files or project_api or context_init):
            return None
        data = (
            request.args.to_dict()
            if request.method == "GET"
            else request.get_json(silent=True) or {}
        )
        project = data.get("project_path") or data.get("current_folder") or data.get("folder") or ""
        from backend.routes.worker_routes import _normalize_execution_session_folder

        try:
            bound = resolve(_normalize_execution_session_folder(project)) if project else None
            if not bound:
                return None
            if context_init:
                # The live map already supplies context. Opening a workspace must
                # not recursively scan results or write a second legacy profile.
                return Response(
                    "data: " + json.dumps({"type": "done", "data": "Project Map ready."}) + "\n\n",
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                )
            if request.method != "GET":
                from backend.routes.observer_routes import _require_local_ui_origin

                _require_local_ui_origin()
            if project_api:
                from backend.services.mapcore.project_facade import workspace, update_project

                if name == "project_workspace_endpoint":
                    result = workspace(bound, overview=request.args.get("view") == "overview")
                elif name == "current_project_endpoint":
                    result = (
                        update_project(bound, data)
                        if request.method == "PATCH"
                        else workspace(bound)["project"]
                    )
                else:
                    raise ValueError("Review and control this task from its HiRes task card")
            elif worker:
                operation = request.path.split("/execution-session/actions", 1)[1].strip("/")
                result = actions(bound, data, operation)
            elif tasks:
                result = task_api(bound, name, request.view_args or {}, data)
            else:
                result = files_api(bound, name, request.view_args or {}, data)
            return jsonify({"code": 200, "data": result})
        except (ValueError, KeyError, TypeError, MapCoreConflict) as exc:
            return jsonify({"code": 409, "msg": str(exc)}), 409
        except ObserverUserActionAuthorizationError as exc:
            return jsonify({"code": 403, "msg": str(exc)}), 403
        except SQLAlchemyError:
            return (
                jsonify({"code": 503, "msg": "MapCore storage unavailable; no legacy fallback"}),
                503,
            )
