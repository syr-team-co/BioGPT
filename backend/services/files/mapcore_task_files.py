"""Task + result-folder lifecycle on the same recoverable File Service journal."""

from copy import deepcopy

from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.file_leases import assert_runtime_idle
from backend.services.mapcore.store import MapCoreConflict, fingerprint

FILE_ACTOR = Actor("system", "mapcore-file-service")


def propose_task_change(
    service,
    *,
    action_id,
    operation,
    actor,
    expected_version,
    request_id,
    destination="",
    target_action_id="",
    expected_target_version=None,
):
    if operation not in {"move", "trash", "merge"}:
        raise ValueError("Choose task move, trash or merge")
    with service.store.read_snapshot() as conn:
        service.tasks._live(conn)
        row = service.tasks._record(conn, action_id)
        service.tasks._owner(row, actor)
        state, action = service.tasks._view(conn, row)
        if action["version"] != int(expected_version):
            raise MapCoreConflict("Task changed; refresh before modifying its folder")
        tasks = {action_id: deepcopy(dict(row))}
        if operation == "merge":
            if target_action_id == action_id:
                raise ValueError("A task cannot merge into itself")
            target = service.tasks._record(conn, target_action_id)
            target_state, target_action = service.tasks._view(conn, target)
            if target_action["version"] != int(expected_target_version or 0):
                raise MapCoreConflict("Merge target changed; refresh")
            if any(t.get("merged_task_ids") for t in (action, target_action)):
                raise ValueError("Restore the previous merge before changing its task membership")
            tasks[target_action_id] = deepcopy(dict(target))
            # Preserve every source filename and receipt. The preview explicitly
            # names the resulting subtree; a merge never overwrites target files.
            destination = target_state["root_dir"] + "/merged/" + action["task_no"]
        change = {
            "kind": operation,
            "action_id": action_id,
            "target_action_id": target_action_id,
            "tasks": tasks,
        }
        validate_task_change(service, conn, change)
    return service.propose(
        actor=actor,
        request_id=request_id,
        operation="trash" if operation == "trash" else "move",
        path=state["root_dir"],
        destination=destination,
        _task_change=change,
    )


def validate_task_change(service, conn, change):
    for aid, expected in change["tasks"].items():
        current = service.store._entity(conn, service.project_id, "task", aid)
        if not current or current["revision"] != expected["revision"]:
            raise MapCoreConflict("Task metadata changed since the file-operation preview")
        data = current["payload"]
        if data.get("runtime_active") or data.get("status") in {
            "confirmed",
            "queued",
            "queued_resources",
            "running",
            "paused",
            "stopping",
        }:
            raise MapCoreConflict(
                "Stop and release the task Runtime before moving or deleting its results"
            )
        root = data.get("task_root_dir") or data.get("output_dir")
        if not root:
            raise ValueError("Task has no registered result folder")
        assert_runtime_idle(service.store, conn, service.project_id, [root])


def restoring_task_change(service, previous):
    prior = previous["task_change"]
    with service.store.read_snapshot() as conn:
        tasks = {}
        for aid, before in prior["tasks"].items():
            current = service.store._entity(conn, service.project_id, "task", aid)
            if (
                not current
                or current["payload"].get("file_operation_id") != previous["operation_id"]
                or current["revision"] != before["revision"] + 1
            ):
                raise MapCoreConflict(
                    "Task advanced after that file operation; restore cannot discard newer work"
                )
            tasks[aid] = deepcopy(dict(current))
    return {
        "kind": "restore",
        "action_id": prior["action_id"],
        "target_action_id": prior.get("target_action_id", ""),
        "tasks": tasks,
        "restore_tasks": deepcopy(prior["tasks"]),
    }


def apply_task_change(service, tx, operation):
    change = operation["task_change"]
    validate_task_change(service, tx.conn, change)
    action_id, target_id = change["action_id"], change.get("target_action_id")
    for aid, row in change["tasks"].items():
        data = deepcopy(row["payload"])
        deleted = row["deleted"]
        kind = change["kind"]
        if kind == "restore":
            restored = change["restore_tasks"][aid]
            data, deleted = deepcopy(restored["payload"]), restored["deleted"]
            event = "task.restored"
        elif aid == action_id:
            if kind == "trash":
                deleted = True
                data["recycle_operation_id"] = operation["operation_id"]
                event = "task.deleted"
            else:
                old_root = data.get("task_root_dir") or data["output_dir"]
                new_root = operation["destination"]
                data["location_aliases"] = list(
                    dict.fromkeys([*data.get("location_aliases", []), old_root])
                )
                for field in ("task_root_dir", "output_dir", "working_output_dir"):
                    if field == "working_output_dir" and not data.get(field):
                        continue
                    value = data.get(field) or old_root
                    if value == old_root or value.startswith(old_root + "/"):
                        data[field] = new_root + value[len(old_root) :]
                if kind == "merge":
                    data["merged_into_action_id"] = target_id
                    deleted = True
                    event = "task.merged"
                else:
                    event = "task.location_changed"
        else:
            data["merged_task_ids"] = list(
                dict.fromkeys([*data.get("merged_task_ids", []), action_id])
            )
            event = "task.merged"
        data.update(
            version=int(row["payload"].get("version") or 1) + 1,
            file_operation_id=operation["operation_id"],
        )
        tx.put(
            "task",
            aid,
            data,
            expected_revision=row["revision"],
            actor=FILE_ACTOR,
            event_type=event,
            operation_id=operation["operation_id"],
            idempotency_key=operation["operation_id"] + ":task:" + fingerprint(aid)[:32],
            owner_id=row["owner_id"],
            display_id=row["display_id"],
            deleted=deleted,
            related_task_ids=list(change["tasks"]),
        )
    # No scientific plan/result is recomputed by a merge. The graph projection
    # collapses canonical task identities; original provenance edges stay stored.


def canonical_task(store, conn, project_id, action_id):
    seen = set()
    while action_id and action_id not in seen:
        seen.add(action_id)
        row = store._entity(conn, project_id, "task", action_id)
        if not row:
            return None
        merged = row["payload"].get("merged_into_action_id")
        if merged:
            action_id = merged
        else:
            return None if row["deleted"] else row
    return None


def task_history(store, project_id, action_id):
    with store.read_snapshot() as conn:
        return [
            dict(r["payload"])
            for r in conn.execute(
                select(db.entities.c.payload).where(
                    db.entities.c.project_id == project_id,
                    db.entities.c.entity_type == "execution_run",
                    db.entities.c.payload["action_id"].as_string() == action_id,
                    db.entities.c.deleted.is_(False),
                )
            ).mappings()
        ]
