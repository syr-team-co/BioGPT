"""Bounded external-file awareness; cursors themselves never inspect disk.

Stat fingerprints avoid rehashing large unchanged matrices. A changed/missing
path is revalidated by File Service before recording unavailability. We do not
guess a new identity from a same-named file somewhere else.
"""

from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.file_leases import assert_runtime_idle, assert_files_idle
from backend.services.mapcore.store import MapCoreConflict
from backend.services.session.mapcore_session_store import SessionStore


def inspect_batch(bound, *, limit=40):
    session = SessionStore(bound)
    progress = session.read("file-reconcile", "progress") or {}
    offset = int(progress.get("offset", 0))
    with bound.store.read_snapshot() as conn:
        rows = list(
            conn.execute(
                select(db.entities)
                .where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "artifact",
                    db.entities.c.deleted.is_(False),
                    db.entities.c.payload["availability"].as_string() == "available",
                )
                .order_by(db.entities.c.entity_id)
                .offset(offset)
                .limit(limit)
            ).mappings()
        )
    fs, changed, scanned = bound.files()._filesystem(), [], 0
    for row in rows:
        path, aid = row["payload"]["path"], row["entity_id"]
        try:
            with bound.store.read_snapshot() as conn:
                assert_files_idle(conn, bound.project_id, [path])
                assert_runtime_idle(bound.store, conn, bound.project_id, [path])
            try:
                stat = fs.path(path, internal=bool(row["payload"].get("staged"))).stat()
                token = [
                    row["revision"],
                    stat.st_dev,
                    stat.st_ino,
                    stat.st_size,
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                ]
            except (OSError, ValueError):
                token = [row["revision"], "missing"]
            previous = session.read("file-stat", aid)
            if previous != token:
                result = bound.files().revalidate_artifacts([aid])[0]
                if not result["available"]:
                    changed.append(aid)
                session.write_many("file-stat", {aid: token})
            scanned += 1
        except MapCoreConflict:
            continue  # Files/Runtime currently own these paths; next pass retries.
    session.write_many(
        "file-reconcile", {"progress": {"offset": offset + len(rows) if len(rows) == limit else 0}}
    )
    return {"scanned": scanned, "unavailable": changed}
