"""A verified location change does not change the reviewed scientific bytes."""

from sqlalchemy import select

from . import schema as db


def matches_reviewed_artifact(store, conn, project_id, artifact, proof):
    if not artifact or not proof:
        return False
    current = artifact["payload"]
    if proof.get("revision") == artifact["revision"] and proof.get("path") == current.get("path"):
        return True
    old = store._entity(
        conn, project_id, "artifact", artifact["entity_id"], revision=proof.get("revision")
    )
    if (
        not old
        or old["deleted"]
        or not old["payload"].get("sha256")
        or old["payload"].get("path") != proof.get("path")
        or current.get("availability") != "available"
    ):
        return False
    location_fields = {"path", "path_aliases", "file_operation_id"}
    if {k: v for k, v in old["payload"].items() if k not in location_fields} != {
        k: v for k, v in current.items() if k not in location_fields
    }:
        return False
    operation = store._entity(
        conn, project_id, "file_operation", current.get("file_operation_id", "")
    )
    if not operation or operation["payload"].get("status") != "completed":
        return False
    event = conn.execute(
        select(db.changes.c.event_type).where(
            db.changes.c.project_id == project_id,
            db.changes.c.entity_type == "artifact",
            db.changes.c.entity_id == artifact["entity_id"],
            db.changes.c.after_revision == artifact["revision"],
            db.changes.c.actor_type == "system",
            db.changes.c.actor_id == "mapcore-file-service",
            db.changes.c.operation_id == operation["entity_id"],
        )
    ).scalar_one_or_none()
    return event == "artifact.moved"
