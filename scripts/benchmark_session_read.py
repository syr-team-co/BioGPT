"""Read-only MapCore inspection benchmark. Pass project folder(s); never prints task content."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from sqlalchemy import event, select
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve


def measure(root, repeats, focused):
    bound = resolve(root)
    if not bound:
        raise ValueError("Expected a MapCore project")
    commands = bound.tasks()
    e = db.entities.c
    with bound.store.read_snapshot() as conn:
        rows = conn.execute(select(e.entity_id, e.payload["execution_session_id"].as_string()).where(
            e.project_id == bound.project_id, e.entity_type == "task", e.deleted.is_(False)
        ).order_by(e.display_id)).all()
    # Single-card and multi-card sessions have very different cost profiles.
    counts = []
    sizes = []
    times = []
    digest = hashlib.sha256()
    focus_digest = hashlib.sha256()
    queries = 0

    def count(*_):
        nonlocal queries
        queries += 1

    event.listen(bound.store.engine, "before_cursor_execute", count)
    try:
        for aid, sid in rows:
            if not sid:
                continue
            options = {"selected_only": True} if focused else {}
            samples = []
            for _ in range(repeats + 1):
                queries = 0
                start = perf_counter()
                view = commands.session_view(sid, selected_action_id=aid, **options)
                size = len(json.dumps(view, ensure_ascii=False).encode())
                samples.append((perf_counter() - start) * 1000)
            assert view["current_action"]["action_id"] == aid
            digest.update(json.dumps(view, sort_keys=True).encode())
            focus_digest.update(json.dumps([view[k] for k in (
                "current_action", "status", "active_action_ids", "runtime_slots", "projection"
            )], sort_keys=True).encode())
            counts.append(queries)
            sizes.append(size)
            times.append(median(samples[1:]))
    finally:
        event.remove(bound.store.engine, "before_cursor_execute", count)
    if counts:
        print(json.dumps({"project": root.name, "cards": len(times), "sql_per_read": median(counts),
                          "ms_per_read": round(median(times), 2), "total_bytes": sum(sizes),
                          "fingerprint": digest.hexdigest()[:16],
                          "focus": focus_digest.hexdigest()[:16]}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", nargs="+", type=Path)
    parser.add_argument("--repeats", type=int, default=3, choices=range(1, 11))
    parser.add_argument("--focused", action="store_true")
    args = parser.parse_args()
    for project in args.projects:
        measure(project, args.repeats, args.focused)
