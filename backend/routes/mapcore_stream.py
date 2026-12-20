"""SQL-head-driven canvas stream. No repair, file scan or dependency recompute."""

import json
import time

from flask import Response, stream_with_context

from backend.services.mapcore.views import project_flow
from backend.services.mapcore.read_models import call_activity_index


_LIVE = {"running", "reviewing", "stopping", "paused", "queued", "confirmed", "queued_resources"}


def _live_runs(bound):
    # Same head as the bootstrap GET. Subscribe to receipts without materializing
    # the graph a second time. The current Run, not the draft, owns status.
    from sqlalchemy import select
    from backend.services.mapcore import schema as db

    t = db.entities.alias("task")
    r = db.entities.alias("run")
    rid = t.c.payload["execution_run_id"].as_string()
    query = select(rid, t.c.payload["status"].as_string(), r.c.payload["status"].as_string()).select_from(
        t.outerjoin(r, (t.c.project_id == r.c.project_id) & (r.c.entity_type == "execution_run")
                    & (r.c.entity_id == t.c.entity_id + ":" + rid))
    ).where(t.c.project_id == bound.project_id, t.c.entity_type == "task", t.c.deleted.is_(False))
    with bound.store.read_snapshot() as conn:
        bound.tasks()._live(conn)
        return [key for key, status, current in conn.execute(query) if key and (current or status) in _LIVE]


def response(bound, *, compact=False, since=None):
    @stream_with_context
    def events():
        previous = since if compact else None
        initializing = True
        active_runs = []
        previous_activity = {}
        idle = 0
        while True:
            head = bound.store.project(bound.project_id)
            if head["authority"] != "mapcore":
                yield 'data: {"type":"error","message":"Project authority changed; reconnect"}\n\n'
                return
            if head["head_seq"] != previous:
                plan = project_flow(bound, compact=True) if compact else project_flow(bound)
                previous = plan["map_revision"]
                active_runs = [n["execution_run_id"] for n in plan["nodes"]
                               if n.get("execution_run_id") and n.get("action_status")
                               in _LIVE]
                previous_activity = {n["execution_run_id"]: n["activity"] for n in plan["nodes"]
                                     if n.get("activity") and n.get("execution_run_id") in active_runs}
                yield "data: " + json.dumps(
                    {
                        "type": "plan_update",
                        "folder": bound.project_path,
                        "plan": plan,
                        "timestamp": int(time.time() * 1000),
                    },
                    ensure_ascii=False,
                ) + "\n\n"
                idle = 0
            else:
                # Tool Call receipts deliberately do not advance the project map
                # revision. Send their bounded activity separately, not a full
                # graph/trace, and never write a map event just for UI progress.
                if initializing:
                    active_runs = _live_runs(bound)
                    yield ": synchronized\n\n"
                if active_runs:
                    with bound.store.read_snapshot() as conn:
                        activity = call_activity_index(conn, bound.project_id, active_runs)
                    if activity != previous_activity:
                        previous_activity = activity
                        yield "data: " + json.dumps({"type": "activity_update", "activity": activity}) + "\n\n"
                idle += 1
                if idle % 15 == 0:
                    yield ": keepalive\n\n"
            initializing = False
            time.sleep(1)

    return Response(
        events(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
