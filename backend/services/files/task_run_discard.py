"""Discard Run file effects or delete unsuccessful history, never its Task/audit.

The journal reserves the Task Unit before touching bytes. Recovery repeats exact
renames, and never overwrites a changed result. Older/shared legacy runs without
provable ownership are refused. Prior published files come from publication backups.
"""
from copy import deepcopy
from backend.services.mapcore.events import Actor
from backend.services.mapcore.file_leases import assert_files_idle, assert_runtime_idle
from backend.services.mapcore.store import MapCoreConflict, fingerprint, now
from .task_unit_publication import stamp, same

ACTOR = Actor("system", "mapcore-file-service")
TERMINAL = {"completed", "failed", "interrupted", "cancelled", "needs_attention"}


def _context(service, conn, aid, rid, *, historical=False):
    service.tasks._live(conn)
    task = service.tasks._record(conn, aid)
    run = service.store._entity(conn, service.project_id, "execution_run", aid + ":" + rid)
    contract = service.store._entity(conn, service.project_id, "execution_contract", aid + ":" + rid)
    if historical:
        if not run or run["deleted"] or task["payload"].get("execution_run_id") == rid:
            raise MapCoreConflict("Select an inactive historical execution to delete")
        if not run["payload"].get("outputs_discarded") and (run["payload"].get("publication_completed") or run["payload"].get("status") == "completed"):
            raise MapCoreConflict("Successful published history is retained; this control deletes unsuccessful executions only")
    elif not run or not contract or task["payload"].get("execution_run_id") != rid:
        raise MapCoreConflict("Only the current Run can be discarded; newer work must be preserved")
    if run["payload"].get("runtime_active") or run["payload"]["status"] not in TERMINAL:
        raise MapCoreConflict("Stop this run and wait for Runtime exit before discarding outputs")
    if run["payload"].get("outputs_discarded") and not historical:
        raise MapCoreConflict("This Run's outputs have already been discarded")
    return task, run, contract["payload"] if contract else {"output_dir": run["payload"].get("output_dir", "")}


def preview(service, aid, rid, *, historical=False):
    fs = service._filesystem()
    with service.store.read_snapshot() as conn:
        task, run, contract = _context(service, conn, aid, rid, historical=historical)
        root = task["payload"]["task_root_dir"]
        assert_files_idle(conn, service.project_id, [root])
        assert_runtime_idle(service.store, conn, service.project_id, [root])
        journal = service.store._entity(conn, service.project_id, "file_operation", run["payload"].get("publication_operation_id", ""))
    working = str(contract.get("output_dir") or run["payload"].get("output_dir") or "")
    # A legacy first run can share the Task's root with subsequent deliveries.
    # Never recursively delete it or guess which files belonged to this run.
    already_discarded = historical and run["payload"].get("outputs_discarded")
    if not already_discarded and not working.startswith(root + "/"):
        raise MapCoreConflict("This historical Run has no isolated output directory; use File Manager to select exact files")
    if historical and not already_discarded:
        # Validate exclusive ownership, including older imported runs. Never
        # remove a shared Task root or another execution's nested results.
        with service.store.read_snapshot() as conn:
            from sqlalchemy import select
            from backend.services.mapcore import schema as db
            others = conn.execute(select(db.entities.c.payload).where(
                db.entities.c.project_id == service.project_id, db.entities.c.entity_type == 'execution_run',
                db.entities.c.deleted.is_(False))).scalars()
            for other in others:
                other_dir = str(other.get('output_dir') or '')
                if other.get('execution_run_id') != rid and other_dir and (other_dir == working or other_dir.startswith(working + '/')):
                    raise MapCoreConflict('Historical outputs overlap another execution; select exact files in File Manager')
        if any(p == working or p.startswith(working + '/') for p in
               task['payload'].get('current_result_files', task['payload'].get('output_files', []))):
            raise MapCoreConflict('Historical outputs are still part of current results; select exact files in File Manager')
    moves = []
    key = ("mruntrash_" if historical else "mdiscard_") + fingerprint([service.project_id, aid, rid])[:40]
    trash = ".biolab/mapcore/trash/" + key
    if run["payload"].get("publication_completed") and not already_discarded:
        if not journal or journal["payload"]["status"] != "completed":
            raise MapCoreConflict("The publication journal is required to restore prior results safely")
        for entry in journal["payload"]["entries"]:
            path = entry["destination"]
            if not path.startswith(root + "/"):
                raise MapCoreConflict("Task folder moved after publication; reconcile its file history before discarding")
            current = stamp(fs, path)
            if entry["after"]:
                if not same(current, entry["after"]):
                    raise MapCoreConflict("Published result changed; refusing to discard newer bytes: " + path)
                moves.append({"source": path, "destination": trash + "/published/" + path[len(root) + 1:],
                              "stamp": current, "kind": "removed"})
            elif current:
                raise MapCoreConflict("A removed path was recreated; refusing to overwrite it: " + path)
            if entry["before"]:
                before = stamp(fs, entry["backup"])
                if not same(before, entry["before"]):
                    raise MapCoreConflict("Prior result backup changed or is missing")
                moves.append({"source": entry["backup"], "destination": path, "stamp": before, "kind": "restored"})
    if not already_discarded and fs.path(working, internal=True).exists():
        for item in fs.manifest(working, internal=True, controls=True):
            if not item["directory"]:
                moves.append({"source": working + "/" + item["name"], "destination": trash + "/working/" + item["name"],
                              "stamp": item, "kind": "removed"})
    if any(fs.path(m["destination"], internal=True).exists() for m in moves if m["kind"] == "removed"):
        raise MapCoreConflict("Discard archive already exists; recover the prior operation")
    snapshot = {"action_id": aid, "execution_run_id": rid, "task_revision": task["revision"], "run_revision": run["revision"],
                "source": root, "destination": trash, "moves": moves}
    if historical:
        snapshot['historical'] = True
    return {"snapshot": snapshot, "approval_hash": fingerprint(snapshot),
            "file_count": sum(m["kind"] == "removed" for m in moves), "restore_count": sum(m["kind"] == "restored" for m in moves)}


def discard(service, aid, rid, *, actor, approval_hash, historical=False):
    if actor.kind != "human":
        raise ValueError("Only a human may approve discarding Run outputs")
    key = ("mruntrash_" if historical else "mdiscard_") + fingerprint([service.project_id, aid, rid])[:40]
    with service.store.read_snapshot() as conn:
        existing = service.store._entity(conn, service.project_id, "file_operation", key)
    if existing:
        if existing["payload"]["plan_hash"] != approval_hash:
            raise MapCoreConflict("Discard approval differs from the saved operation")
        return execute(service, key)
    proposed = preview(service, aid, rid, historical=historical)
    if proposed["approval_hash"] != approval_hash:
        raise MapCoreConflict("Run or files changed; review a fresh discard preview")
    payload = proposed["snapshot"]
    with service.store.transaction(service.project_id) as tx:
        task, run, _ = _context(service, tx.conn, aid, rid, historical=historical)
        if task["revision"] != payload["task_revision"] or run["revision"] != payload["run_revision"]:
            raise MapCoreConflict("Task advanced during discard approval")
        assert_files_idle(tx.conn, service.project_id, [payload["source"]])
        assert_runtime_idle(service.store, tx.conn, service.project_id, [payload["source"]])
        service._save(tx, None, {**payload, "operation_id": key, "operation": "delete_run" if historical else "discard_run", "status": "ready",
            "plan_hash": approval_hash, "entry_count": len(payload["moves"]), "bytes": sum(m["stamp"]["bytes"] for m in payload["moves"]),
            "owner_id": task["owner_id"], "related_task_ids": [aid], "origin": "task_run_control",
            "requested_by": actor.actor_id, "created_at": now()}, "file.change_approved", actor)
    return execute(service, key)


def _check(fs, moves, *, focus=None, indexes=None):
    # Validate the final/intermediate state of the entire rename chain before
    # every recovery. A restored destination is only valid after its new bytes
    # have reached the archive.
    by_source, by_destination = indexes or ({m["source"]: m for m in moves}, {m["destination"]: m for m in moves})
    for move in focus if focus is not None else moves:
        source, dest = stamp(fs, move["source"]), stamp(fs, move["destination"])
        next_move = by_destination.get(move["source"])
        restored = next_move and not stamp(fs, next_move["source"]) and same(source, next_move["stamp"])
        if same(dest, move["stamp"]) and (not source or restored):
            continue
        if same(source, move["stamp"]):
            previous = by_source.get(move["destination"])
            if dest and not (previous and same(dest, previous["stamp"]) and not stamp(fs, previous["destination"])):
                raise MapCoreConflict("Discard destination was changed or occupied")
        else:
            if (source and not restored) or not same(dest, move["stamp"]):
                raise MapCoreConflict("Run files changed during discard; no newer data will be overwritten")


def execute(service, operation_id):
    fs = service._filesystem()
    with fs.runner_lock(operation_id):
        with service.store.read_snapshot() as conn:
            row = service._record(conn, operation_id)
            payload = deepcopy(row["payload"])
        if payload["status"] == "completed":
            if not payload.get('historical'):
                _reopen_legacy_plan(service, payload)
            return service._receipt(row)
        try:
            with service.store.read_snapshot() as conn:
                task, run, _ = _context(service, conn, payload["action_id"], payload["execution_run_id"], historical=payload.get('historical', False))
                if task["revision"] != payload["task_revision"] or run["revision"] != payload["run_revision"]:
                    raise MapCoreConflict("Run advanced; discard recovery cannot change newer work")
                assert_runtime_idle(service.store, conn, service.project_id, [payload["source"]])
            _check(fs, payload["moves"])
            indexes = ({m['source']: m for m in payload['moves']}, {m['destination']: m for m in payload['moves']})
            for move in payload["moves"]:
                _check(fs, payload["moves"], focus=[move], indexes=indexes)
                if not same(stamp(fs, move["destination"]), move["stamp"]):
                    fs.move_no_replace(move["source"], move["destination"])
            _check(fs, payload["moves"])
            return _commit(service, fs, payload)
        except Exception as exc:
            with service.store.transaction(service.project_id) as tx:
                row = service._record(tx.conn, operation_id)
                service._save(tx, row, {**row["payload"], "status": "recovery_required", "error": str(exc)[:2000]},
                              "file.recovery_required", ACTOR)
            raise


def _ready_plan(action, rid, contract):
    """Detach the historical Run without changing the adopted Plan or version."""
    action.update(
        status="awaiting_confirmation", version=int(action.get("version") or 1) + 1,
        execution_run_id=None, prior_execution_run_id=rid,
        execution_intent="rerun", base_execution_run_id=None,
        runtime_active=False, pause_state="", pause_requested=False, pause_token="",
        result_status="not_reviewed", execution_status="not_started",
        contract_ref=None, checkpoint_ref=None, result_digest=None, dispatch_id=None,
        started_at=None, finished_at=None, paused_at=None, attempt_no=None,
        tool_call_count=0, control_version=0, summary="", error="",
        output_validation_warnings=[],
        cancel_requested=False,
    )
    # A rerun can have derived replacement permissions not present in its
    # original Plan. Preserve exactly its confirmed publication scope for
    # the restored files, without using the discarded artifacts as inputs.
    policy = contract.get("publication")
    if policy:
        root = policy["unit_root"].rstrip("/")
        action["publication"] = {
            "directory": policy["destination"][len(root):].lstrip("/"),
            "replace": [p[len(root) + 1:] for p in policy["replace"]],
            "remove": [p[len(root) + 1:] for p in policy["remove"]],
        }
        action["output_dir"] = policy["destination"]
    if (action.get("last_completed") or {}).get("execution_run_id") == rid:
        action.pop("last_completed", None)


def _reopen_legacy_plan(service, payload):
    """Explicit completed-journal replay only; reads never repair task state.

    Old discard releases left the discarded Run attached to the current card.
    Repair that exact case without touching files or changing newer work.
    """
    aid, rid, op = payload["action_id"], payload["execution_run_id"], payload["operation_id"]
    with service.store.transaction(service.project_id) as tx:
        service.tasks._live(tx.conn)
        task = service.store._entity(tx.conn, service.project_id, "task", aid)
        if not task or task["deleted"]:
            return
        action = deepcopy(task["payload"])
        if (action.get("execution_run_id") != rid or action.get("result_status") != "discarded"
                or action.get("status") not in TERMINAL or action.get("runtime_active")):
            return
        run = service.store._entity(tx.conn, service.project_id, "execution_run", aid + ":" + rid)
        contract = service.store._entity(tx.conn, service.project_id, "execution_contract", aid + ":" + rid)
        if (not run or not contract or not run["payload"].get("outputs_discarded")
                or run["payload"].get("discard_operation_id") != op or run["payload"].get("runtime_active")
                or action.get("plan_ref") != contract["payload"].get("plan_ref")):
            return
        assert_files_idle(tx.conn, service.project_id, [action["task_root_dir"]])
        assert_runtime_idle(service.store, tx.conn, service.project_id, [action["task_root_dir"]])
        _ready_plan(action, rid, contract["payload"])
        service.tasks._put_task(tx, task, action, actor=ACTOR, operation=op + ":plan",
                               event="execution.attempt_prepared", intent="Return the discarded Run's adopted plan to ready")


def apply_file_moves(service, fs, tx, payload, task):
    """Commit exact file effects; shared by Run and whole-version rollback."""
    from .mapcore_content import index_entry, stat_token
    aid, op = payload["action_id"], payload["operation_id"]
    moved = {}
    by_path = {m["source"]: m for m in payload["moves"]}
    for row in service._rows(tx.conn, "artifact"):
        data = deepcopy(row["payload"])
        move = by_path.get(data.get("path"))
        if not move or data.get("availability") == "planned":
            continue
        data.update(path=move["destination"], path_aliases=[], archived=move["kind"] == "removed",
                    availability="trashed" if move["kind"] == "removed" else "available", file_operation_id=op)
        tx.put("artifact", row["entity_id"], data, expected_revision=row["revision"], actor=ACTOR,
               event_type="artifact.deleted" if move["kind"] == "removed" else "artifact.moved", operation_id=op,
               idempotency_key=op + ":artifact:" + fingerprint(row["entity_id"])[:32], owner_id=row["owner_id"], related_task_ids=[aid])
        moved[row["entity_id"]] = data
    for row in service._rows(tx.conn, "dependency"):
        data = deepcopy(row["payload"])
        artifact = moved.get(data.get("artifact_id"))
        if artifact:
            data["input_ref"] = {**data.get("input_ref", {}), "path": artifact["path"], "availability": artifact["availability"]}
            tx.put("dependency", row["entity_id"], data, expected_revision=row["revision"], actor=ACTOR,
                   event_type="dependency.updated", operation_id=op, idempotency_key=op + ":edge:" + fingerprint(row["entity_id"])[:32],
                   owner_id=row["owner_id"], related_task_ids=[data["producer_id"], data["consumer_id"]])
    paths = {p for m in payload["moves"] for p in (m["source"], m["destination"])}
    for path in paths:
        index_entry(service, tx, path, stat_token(fs.path(path, internal=True)), operation_id=op)
    action = task["payload"]
    previous = set(action.get("current_result_files", action.get("output_files", [])))
    current = sorted((previous - set(by_path)) | {m["destination"] for m in payload["moves"] if m["kind"] == "restored"})
    ids = [r["entity_id"] for r in service._rows(tx.conn, "artifact") if r["payload"].get("path") in current
           and r["payload"].get("availability") == "available" and not r["payload"].get("archived")]
    return moved, current, ids


def _commit(service, fs, payload):
    aid, rid, op = payload["action_id"], payload["execution_run_id"], payload["operation_id"]
    with service.store.transaction(service.project_id) as tx:
        task, run, contract = _context(service, tx.conn, aid, rid, historical=payload.get('historical', False))
        if task["revision"] != payload["task_revision"] or run["revision"] != payload["run_revision"]:
            raise MapCoreConflict("Run changed while discarding; file reservation retained")
        moved, current, ids = apply_file_moves(service, fs, tx, payload, task)
        action = deepcopy(task['payload'])
        message = "This Run's outputs were discarded. The Task Plan, Tool Call history and unrelated prior results are kept."
        value = {**run["payload"], "outputs_discarded": True, "discard_operation_id": op,
                 "status_before_discard": run["payload"]["status"], "summary_before_discard": run["payload"].get("summary"),
                 "status": "interrupted", "result_status": "discarded", "summary": message, "result_digest": None, "error": "",
                 "output_validation_warnings": [],
                 "output_files": [], "output_dir": "", "checkpoint_ref": None}
        tx.put("execution_run", aid + ":" + rid, value, expected_revision=run["revision"], actor=ACTOR,
               event_type="execution.recorded", operation_id=op, idempotency_key=op + ":run", owner_id=run["owner_id"],
               deleted=True)
        # The discarded Run is audit-only, no longer visible/current.
        # Return to the already adopted Plan atomically with cleanup;
        # changing only task.status would still expose the old Run's projection.
        if not payload.get('historical'):
            _ready_plan(action, rid, contract)
            action.update(output_files=current, current_result_files=current, current_result_artifact_ids=ids)
            service.tasks._put_task(tx, task, action, actor=ACTOR, operation=op, event="task.results_discarded")
        row = service._record(tx.conn, op)
        return service._save(tx, row, {**payload, "status": "completed", "error": "", "finished_at": now(),
            "affected_artifact_ids": list(moved), "file_changes": [{"kind": m["kind"], "path": m["source"], "destination": m["destination"]} for m in payload["moves"]]},
            "file.change_applied", ACTOR)
