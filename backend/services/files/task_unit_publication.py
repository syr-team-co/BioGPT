"""Publish reviewed Task Run files into a stable Task Unit, with a durable journal.

New contracts authorize updates within a frozen Task Unit output scope. Computation only
writes its isolated working directory. SQL/file recovery never reruns the model.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.artifact_semantics import is_plan_output_placeholder
from backend.services.mapcore.events import Actor
from backend.services.mapcore.file_leases import assert_files_idle, assert_runtime_idle
from backend.services.mapcore.store import MapCoreConflict, fingerprint, now
from backend.services.session.task_unit_protocol import checked_path, publication_policy
from .mapcore_filesystem import ProjectFilesystem
from .task_publication_scope import capture_baseline, check_target, checked_destination, protected_paths

ACTOR = Actor("system", "mapcore-file-service")


def _unfulfilled_plan_output(data, action_id):
    """A historical promise is not an old file. Never hide real Run evidence.

    File reconciliation can mark a missing plan-only promise unavailable. That
    does not turn it into a delivered result; the publisher still checks the
    actual destination and preserves records containing any content evidence.
    """
    return (
        data.get("producer_action_id") == action_id
        and is_plan_output_placeholder(data)
    )


def _destination_records(service, conn, payload):
    destinations = [entry["destination"] for entry in payload["entries"]]
    records = {}
    for row in conn.execute(select(db.entities).where(
        db.entities.c.project_id == service.project_id, db.entities.c.entity_type == "artifact",
        db.entities.c.deleted.is_(False), db.entities.c.payload["path"].as_string().in_(destinations),
    )).mappings():
        if not _unfulfilled_plan_output(row["payload"], payload["action_id"]):
            records.setdefault(row["payload"]["path"], []).append(row)
    for entry in payload["entries"]:
        if not entry["before"] and records.get(entry["destination"]):
            raise MapCoreConflict("Unexpected registered result at publication destination: " + entry["destination"])
    return records


def stamp(fs, path):
    from .mapcore_content import stat_token
    if not fs.path(path, internal=True).exists():
        return None
    token = stat_token(fs.path(path, internal=True))
    cache = getattr(fs, "_publication_stamps", {})
    if path in cache and cache[path][0] == token:
        return cache[path][1]
    rows = fs.manifest(path, internal=True)
    if len(rows) != 1 or rows[0]["directory"]:
        raise ValueError("Publication changes must name individual regular files: " + path)
    if stat_token(fs.path(path, internal=True)) != token:
        raise MapCoreConflict("File changed during publication verification")
    cache[path] = (token, rows[0])
    fs._publication_stamps = cache
    return rows[0]


def same(actual, expected):
    return bool(actual and expected and all(actual.get(k) == expected.get(k) for k in ("sha256", "bytes")))


def preview_publication(store, conn, project_id, action, plan):
    fs = ProjectFilesystem(store._project(conn, project_id)["source_path"])
    policy = publication_policy(action.get("publication"))
    root = action["task_root_dir"].rstrip("/")
    fs.path(root)
    destination = root + ("/" + policy["directory"] if policy["directory"] else "")
    replace = set(policy["replace"])
    # Retain legacy replacement hints in snapshots; the frozen scope, not
    # these hints, governs new Runs. Explicit removals remain exact.
    if action.get("execution_intent") in {"rerun", "resume"} and action.get("base_execution_run_id"):
        base = store._entity(conn, project_id, "execution_run", action["action_id"] + ":" + action["base_execution_run_id"])
        if base and base["payload"].get("publication_completed"):
            for key in base["payload"].get("published_artifact_ids", []):
                artifact = store._entity(conn, project_id, "artifact", key)
                data = artifact["payload"] if artifact and not artifact["deleted"] else {}
                path = data.get("path", "")
                if data.get("availability") == "available" and not data.get("archived") and path.startswith(destination + "/"):
                    replace.add(path[len(root) + 1:])
            prior_contract = store._entity(conn, project_id, "execution_contract", action["action_id"] + ":" + action["base_execution_run_id"])
            retired = (prior_contract or {}).get("payload", {}).get("publication", {}).get("remove", [])
            policy["remove"] = [p for p in policy["remove"]
                                if root + "/" + p not in retired or fs.path(root + "/" + p).exists()]
    scope = {"mode": "task_scope", "unit_root": root, "destination": destination}
    protected = protected_paths(store, conn, project_id, action["action_id"], root)
    scope["baseline"] = capture_baseline(fs, scope, protected)
    before = {}
    for relative in sorted(set(policy["remove"])):
        checked_path(relative)
        path = root + "/" + relative
        check_target(scope, path, protected)
        value = stamp(fs, path)
        if value is None:
            raise MapCoreConflict("An approved removal no longer exists: " + path)
        before[path] = value
    for value in plan["expected_outputs"]:
        path = destination + "/" + checked_path(value)
        check_target(scope, path, protected)
        if path in {root + "/" + p for p in policy["remove"]}:
            raise ValueError("An expected output cannot also be removed")
    return {**scope,
            "replace": [root + "/" + p for p in sorted(replace)],
            "remove": [root + "/" + p for p in policy["remove"]], "before": before}


def _context(service, conn, action_id, run_id):
    task = service.tasks._record(conn, action_id)
    run = service.store._entity(conn, service.project_id, "execution_run", action_id + ":" + run_id)
    contract = service.store._entity(conn, service.project_id, "execution_contract", action_id + ":" + run_id)
    if (not run or not contract or task["payload"].get("execution_run_id") != run_id
            or run["payload"].get("runtime_active") or run["payload"]["status"] not in {"reviewing", "needs_attention"}
            or run["payload"].get("pending_review", {}).get("goal_status") != "met"):
        raise MapCoreConflict("Only this Task Unit's exited, evidence-reviewed run can publish")
    if run["payload"]["status"] == "needs_attention":
        key = "mpublish_" + fingerprint([service.project_id, action_id, run_id])[:40]
        if not service.store._entity(conn, service.project_id, "file_operation", key):
            raise MapCoreConflict("Blocked publication requires an existing journal or explicit recovery approval")
    if not contract["payload"].get("publication"):
        raise ValueError("This run has no approved Task Unit publication")
    if (contract["payload"].get("acceptance_required")
            and (run["payload"].get("acceptance_check") or {}).get("status") not in {"passed", "repaired"}):
        raise MapCoreConflict("Original-request acceptance must pass before publication")
    from backend.services.runtime.source_first_gate import require_saved_source_check
    require_saved_source_check(contract["payload"], run["payload"].get("acceptance_check") or {})
    effective = deepcopy(contract["payload"])
    recovery = run["payload"].get("publication_recovery")
    if recovery:
        if recovery["contract_hash"] != effective["approval_hash"]:
            raise MapCoreConflict("Publication recovery belongs to a different confirmed Run")
        effective["publication"] = recovery["policy"]
        effective["publication_authorized_by"] = recovery["authorized_by"]
    return task, run, effective


def publish(service, action_id, run_id):
    """Journal all changes before touching results; repeat safely after a crash."""
    key = "mpublish_" + fingerprint([service.project_id, action_id, run_id])[:40]
    with service.store.read_snapshot() as conn:
        old = service.store._entity(conn, service.project_id, "file_operation", key)
    if old:
        return execute_publication(service, key)
    with service.store.read_snapshot() as conn:
        task, run, contract = _context(service, conn, action_id, run_id)
        artifacts = [service.store._entity(conn, service.project_id, "artifact", aid)
                     for aid in run["payload"]["pending_review"]["artifact_ids"]]
        protected = protected_paths(service.store, conn, service.project_id, action_id, contract["publication"]["unit_root"])
    fs, policy = service._filesystem(), contract["publication"]
    root, working = policy["unit_root"], contract["output_dir"]
    entries, destinations = [], set()
    for artifact in artifacts:
        if not artifact or artifact["deleted"] or artifact["payload"].get("availability") != "available":
            raise MapCoreConflict("A verified publication artifact is unavailable")
        data = artifact["payload"]
        source = data["path"]
        if (not source.startswith(working + "/") or data.get("producer_execution_run_id") != run_id
                or data.get("producer_action_id") != action_id):
            raise ValueError("Publication requires verified artifacts from this exact working directory")
        relative = checked_path(source[len(working) + 1:])
        destination = policy["destination"] + "/" + relative
        check_target(policy, destination, protected)
        after = stamp(fs, source)
        if not same(after, data):
            raise MapCoreConflict("Reviewed output changed before publication: " + source)
        before = checked_destination(fs, policy, destination, stamp)
        if destination in policy["remove"] or destination in destinations:
            raise ValueError("Conflicting publication destinations")
        destinations.add(destination)
        entries.append({"source": source, "destination": destination, "before": before, "after": after,
                        "artifact_id": artifact["entity_id"], "artifact_revision": artifact["revision"]})
    for path in policy["remove"]:
        check_target(policy, path, protected)
        before = checked_destination(fs, policy, path, stamp) if policy.get("mode") == "task_scope" else stamp(fs, path)
        if before != policy["before"][path]:
            raise MapCoreConflict("Removal target changed since approval: " + path)
        entries.append({"source": None, "destination": path, "before": before, "after": None})
    backup = root + "/revisions/before_" + run_id
    for entry in entries:
        entry["backup"] = backup + "/" + entry["destination"][len(root) + 1:]
        if fs.path(entry["backup"]).exists():
            raise MapCoreConflict("Publication backup already exists")
    with service.store.transaction(service.project_id) as tx:
        _context(service, tx.conn, action_id, run_id)
        current_protected = protected_paths(service.store, tx.conn, service.project_id, action_id, root)
        for entry in entries:
            check_target(policy, entry["destination"], current_protected)
        assert_files_idle(tx.conn, service.project_id, [root])
        assert_runtime_idle(service.store, tx.conn, service.project_id, [root])
        payload = {"operation_id": key, "operation": "publish", "action_id": action_id,
                   "execution_run_id": run_id, "source": working, "destination": root,
                   "result_directory": policy["destination"], "entries": entries, "backup": backup,
                   "status": "ready", "origin": "task_execution", "requested_by": contract.get("publication_authorized_by", contract["confirmed_by"]),
                   "plan_hash": contract["approval_hash"], "entry_count": len(entries),
                   "publication_authority": run["payload"].get("publication_recovery") or {"mode": policy.get("mode", "exact_files")},
                   "bytes": sum((e["after"] or {}).get("bytes", 0) for e in entries),
                   "owner_id": task["owner_id"], "related_task_ids": [action_id], "created_at": now()}
        service._save(tx, None, payload, "file.change_approved", Actor("human", payload["requested_by"]))
    return execute_publication(service, key)


def _check_entry(fs, entry):
    source = stamp(fs, entry["source"]) if entry["source"] else None
    current = stamp(fs, entry["destination"])
    backup = stamp(fs, entry["backup"])
    if backup and not same(backup, entry["before"]):
        raise MapCoreConflict("Backup changed during publication")
    if entry["before"] and not backup:
        if current != entry["before"]:
            raise MapCoreConflict("Destination changed before backup")
    elif current and (source or not same(current, entry["after"])):
        raise MapCoreConflict("Unexpected destination during publication recovery")
    if entry["source"]:
        if source and not same(source, entry["after"]):
            raise MapCoreConflict("Staged output changed during publication")
        if not source and not same(current, entry["after"]):
            raise MapCoreConflict("Staged output is missing; cannot recover publication")


def execute_publication(service, operation_id):
    fs = service._filesystem()
    with fs.runner_lock(operation_id):
        with service.store.read_snapshot() as conn:
            row = service._record(conn, operation_id)
            payload = deepcopy(row["payload"])
            if payload["status"] == "completed":
                return service._receipt(row)
            _context(service, conn, payload["action_id"], payload["execution_run_id"])
        try:
            # Catch metadata conflicts before any rename, and recheck under the
            # SQL transaction at commit in case metadata changed in between.
            with service.store.read_snapshot() as conn:
                _destination_records(service, conn, payload)
            # Validate the whole set before the first rename. NOREPLACE and
            # verification on every retry protect external edits as well.
            for entry in payload["entries"]:
                _check_entry(fs, entry)
            for entry in payload["entries"]:
                _check_entry(fs, entry)
                if entry["before"] and not stamp(fs, entry["backup"]):
                    fs.move_no_replace(entry["destination"], entry["backup"])
                if entry["source"] and stamp(fs, entry["source"]):
                    fs.move_no_replace(entry["source"], entry["destination"])
            for entry in payload["entries"]:
                if entry["before"] and not same(stamp(fs, entry["backup"]), entry["before"]):
                    raise MapCoreConflict("Backup failed verification")
                if stamp(fs, entry["destination"]) != entry["after"]:
                    # Some filesystems change inode metadata during rename;
                    # content is the durable result identity.
                    if entry["after"] or stamp(fs, entry["destination"]):
                        if not same(stamp(fs, entry["destination"]), entry["after"]):
                            raise MapCoreConflict("Published bytes failed verification")
            return _commit(service, fs, payload)
        except Exception as exc:
            with service.store.transaction(service.project_id) as tx:
                current = service._record(tx.conn, operation_id)
                if current["payload"]["status"] != "completed":
                    attempts = int(current["payload"].get("retry_count", 0)) + 1
                    retry = not isinstance(exc, (MapCoreConflict, ValueError)) and attempts < 3
                    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=30 * 2 ** (attempts - 1))).isoformat() if retry else ""
                    service._save(tx, current, {**current["payload"], "status": "recovery_required", "error": str(exc)[:2000],
                                              "auto_retry": retry, "retry_count": attempts, "next_retry_at": retry_at},
                                  "file.recovery_required", ACTOR)
            raise


def _commit(service, fs, payload):
    from .mapcore_content import index_entry, stat_token
    aid, rid, op = payload["action_id"], payload["execution_run_id"], payload["operation_id"]
    verified = {e["destination"]: stamp(fs, e["destination"]) for e in payload["entries"]}
    with service.store.transaction(service.project_id) as tx:
        task, run, contract = _context(service, tx.conn, aid, rid)
        affected, new_ids, new_paths = [], [], []
        at_destination = _destination_records(service, tx.conn, payload)
        for entry in payload["entries"]:
            destination = entry["destination"]
            # Preserve old evidence by identity at its backed-up location.
            for old in at_destination.get(destination, []):
                value = {**old["payload"], "path": entry["backup"], "path_aliases": [], "archived": True}
                tx.put("artifact", old["entity_id"], value, expected_revision=old["revision"], actor=ACTOR,
                       event_type="artifact.moved", operation_id=op, idempotency_key=op + ":archive:" + old["entity_id"],
                       owner_id=old["owner_id"], related_task_ids=[aid])
                affected.append(old["entity_id"])
            if entry["source"]:
                artifact = service.store._entity(tx.conn, service.project_id, "artifact", entry["artifact_id"])
                if artifact["revision"] != entry["artifact_revision"]:
                    raise MapCoreConflict("Reviewed artifact identity changed")
                value = {**artifact["payload"], "path": destination, "staged": False, "verified_stamp": verified[destination]}
                tx.put("artifact", artifact["entity_id"], value, expected_revision=artifact["revision"], actor=ACTOR,
                       event_type="artifact.moved", operation_id=op, idempotency_key=op + ":publish:" + artifact["entity_id"],
                       owner_id=artifact["owner_id"], related_task_ids=[aid])
                new_ids.append(artifact["entity_id"])
                new_paths.append(destination)
            index_entry(service, tx, destination, stat_token(fs.path(destination)), operation_id=op)
            if entry["before"]:
                index_entry(service, tx, entry["backup"], stat_token(fs.path(entry["backup"])), operation_id=op)
        touched = {e["destination"] for e in payload["entries"]}
        action = service.tasks._view(tx.conn, task)[1]
        previous_files = action.get("current_result_files", action.get("output_files", []))
        current_files = sorted(set(p for p in previous_files if p not in touched) | set(new_paths))
        current_rows = tx.conn.execute(select(db.entities.c.entity_id, db.entities.c.payload).where(
            db.entities.c.project_id == service.project_id, db.entities.c.entity_type == "artifact",
            db.entities.c.deleted.is_(False), db.entities.c.payload["path"].as_string().in_(current_files),
            db.entities.c.payload["availability"].as_string() == "available",
        )).mappings()
        current_ids = [r["entity_id"] for r in current_rows if not r["payload"].get("archived") and not r["payload"].get("staged")]
        # Edges retain the same producer identity, but their live location
        # follows archived evidence rather than accidentally naming new bytes.
        edges = tx.conn.execute(select(db.entities).where(
            db.entities.c.project_id == service.project_id, db.entities.c.entity_type == "dependency",
            db.entities.c.deleted.is_(False), db.entities.c.payload["artifact_id"].as_string().in_(affected),
        )).mappings().all()
        for edge in edges:
            data = deepcopy(edge["payload"])
            artifact = service.store._entity(tx.conn, service.project_id, "artifact", data["artifact_id"])["payload"]
            data["input_ref"] = {**data.get("input_ref", {}), "path": artifact["path"], "availability": artifact["availability"]}
            tx.put("dependency", edge["entity_id"], data, expected_revision=edge["revision"], actor=ACTOR,
                   event_type="dependency.updated", operation_id=op, idempotency_key=op + ":edge:" + fingerprint(edge["entity_id"])[:32],
                   owner_id=edge["owner_id"], related_task_ids=[data["producer_id"], data["consumer_id"]])
        updated_run = {**run["payload"], "status": "reviewing", "publication_completed": True, "publication_status": "published", "publication_error": "", "publication_retry_at": "", "publication_operation_id": op,
                       "published_artifact_ids": new_ids, "output_files": new_paths, "output_dir": payload["result_directory"]}
        tx.put("execution_run", aid + ":" + rid, updated_run, expected_revision=run["revision"], actor=ACTOR,
               event_type="execution.recorded", operation_id=op, idempotency_key=op + ":run", owner_id=run["owner_id"])
        updated_task = {**task["payload"], "status": "reviewing", "publication_status": "published", "publication_error": "", "publication_retry_at": "",
                        "current_result_files": current_files, "output_files": current_files,
                        "current_result_artifact_ids": current_ids,
                        "output_dir": payload["result_directory"], "publication_operation_id": op}
        service.tasks._put_task(tx, task, updated_task, actor=ACTOR, operation=op, event="task.results_published")
        row = service._record(tx.conn, op)
        changes = [{"kind": "removed" if not e.get("source") else "replaced" if e.get("before") else "created",
                    "path": e["destination"], "backup": e.get("backup"), "artifact_id": e.get("artifact_id")}
                   for e in payload["entries"]]
        return service._save(tx, row, {**payload, "status": "completed", "error": "", "auto_retry": False, "next_retry_at": "", "affected_artifact_ids": affected + new_ids,
                                      "file_changes": changes,
                                      "finished_at": now()}, "file.change_applied", ACTOR)
