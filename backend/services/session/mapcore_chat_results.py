"""Project execution conclusions shown in the owning Chat, without dual writes."""

from datetime import datetime
from sqlalchemy import select

from backend.services.mapcore import schema as db
from .mapcore_session_store import SessionStore


def merge_results(bound, messages, *, worker_id, roster_entry_id, limit):
    scope = "chat-results:" + (roster_entry_id or str(worker_id))
    cutoff = SessionStore(bound).read(scope, "cleared_before") or ""
    with bound.store.read_snapshot() as conn:
        sessions = list(
            conn.execute(
                select(db.entities).where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "execution_session",
                )
            ).mappings()
        )
        owners = {
            r["owner_id"]
            for r in sessions
            if (
                str(
                    r["payload"].get("metadata", {}).get("roster_entry_id")
                    or r["payload"].get("roster_entry_id")
                    or ""
                )
                == roster_entry_id
                if roster_entry_id
                else r["payload"].get("worker_id") == worker_id
            )
        }
        rows = conn.execute(
            select(db.entities)
            .where(
                db.entities.c.project_id == bound.project_id,
                db.entities.c.entity_type == "execution_run",
                db.entities.c.deleted.is_(False),
                db.entities.c.owner_id.in_(owners),
                db.entities.c.status.in_(["completed", "failed", "interrupted", "needs_attention"]),
                db.entities.c.updated_at > cutoff,
                db.entities.c.payload["execution_run_id"]
                .as_string()
                .in_(
                    select(db.dispatches.c.run_id).where(
                        db.dispatches.c.project_id == bound.project_id
                    )
                ),
            )
            .order_by(db.entities.c.updated_at.desc())
            .limit(limit)
        ).mappings()
        merged = {m["id"]: m for m in messages if m.get("id")}
        for row in rows:
            run = row["payload"]
            key = "mapcore-result:" + run["execution_run_id"]
            timestamp = int(datetime.fromisoformat(row["updated_at"]).timestamp() * 1000)
            merged[key] = {
                "id": key,
                "role": "worker",
                "timestamp": timestamp,
                "content": (run.get("result_digest") or {}).get("conclusion")
                or run.get("summary")
                or run.get("error")
                or "Execution ended. Inspect the task results.",
                "message_type": "runtime",
                "runtime_stage": "done" if run["status"] == "completed" else "error",
            }
        return sorted(merged.values(), key=lambda m: m.get("timestamp", 0))[-limit:]
