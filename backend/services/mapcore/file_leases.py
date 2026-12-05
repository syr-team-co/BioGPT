"""SQL fences shared by File Service and Runtime under the project head lock."""

from sqlalchemy import select

from . import schema as db
from .planning_dependencies import relative_path
from .store import MapCoreConflict

LOCKED = {"ready", "recovery_required"}
RUNTIME_HELD = {"pending", "claimed", "running", "paused", "stopping", "unknown"}


def overlap(left, right):
    return bool(left and right) and (
        left == right
        or left.startswith(right.rstrip("/") + "/")
        or right.startswith(left.rstrip("/") + "/")
    )


def assert_files_idle(conn, project_id, paths, *, excluding=""):
    rows = conn.execute(
        select(db.entities.c.entity_id, db.entities.c.payload).where(
            db.entities.c.project_id == project_id,
            db.entities.c.entity_type == "file_operation",
            db.entities.c.status.in_(LOCKED),
            db.entities.c.deleted.is_(False),
        )
    )
    for identity, payload in rows:
        if identity != excluding and any(
            overlap(a, b) for a in paths for b in (payload["source"], payload["destination"])
        ):
            raise MapCoreConflict("A file change holds these paths; recover it before continuing")


def contract_paths(contract):
    return list(
        filter(
            None,
            [
                relative_path(contract.get("output_dir", "")),
                relative_path((contract.get("publication") or {}).get("unit_root", "")),
                *(relative_path(r.get("path", "")) for r in contract.get("input_refs", [])),
                *(relative_path(r.get("input", "")) for r in contract.get("raw_inputs", [])),
                *(relative_path(r.get("path", "")) for r in contract.get("user_references", [])),
            ],
        )
    )


def assert_runtime_idle(store, conn, project_id, paths):
    dispatches = conn.execute(
        select(db.dispatches).where(
            db.dispatches.c.project_id == project_id,
            db.dispatches.c.status.in_(RUNTIME_HELD),
        )
    ).mappings()
    for dispatch in dispatches:
        record = store._entity(
            conn, project_id, "execution_contract", dispatch["action_id"] + ":" + dispatch["run_id"]
        )
        if not record:
            raise MapCoreConflict("Runtime contract is unavailable; file changes are fenced")
        if any(overlap(a, b) for a in paths for b in contract_paths(record["payload"])):
            raise MapCoreConflict("An approved or active run uses these files; stop it first")


def assert_verification_epoch(conn, project_id, paths, since):
    """Reject managed writes that began/finished while bytes were being hashed.

    A completed move no longer holds a lease, but can still invalidate an
    in-flight verification. External writers require explicit reconciliation.
    """
    records = conn.execute(
        select(db.entities.c.entity_type, db.entities.c.payload)
        .join(
            db.changes,
            (db.changes.c.project_id == db.entities.c.project_id)
            & (db.changes.c.entity_type == db.entities.c.entity_type)
            & (db.changes.c.entity_id == db.entities.c.entity_id),
        )
        .where(
            db.changes.c.project_id == project_id,
            db.changes.c.seq > since,
            db.changes.c.event_type.in_(
                ["file.change_approved", "file.change_applied", "execution.confirmed"]
            ),
        )
    )
    for kind, payload in records:
        touched = (
            [payload["source"], payload["destination"]]
            if kind == "file_operation"
            else contract_paths(payload)
        )
        if any(overlap(a, b) for a in paths for b in touched):
            raise MapCoreConflict(
                "Managed files changed during verification; inspect the current location again"
            )
