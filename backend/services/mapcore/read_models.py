"""Small SQL read models. Full traces/contracts are loaded only on explicit zoom."""

from sqlalchemy import select, func

from . import schema as db

RUN_FIELDS = (
    "action_id",
    "execution_run_id",
    "status",
    "title",
    "attempt_no",
    "delivery_version",
    "plan_version",
    "output_dir",
    "summary",
    "started_at",
    "finished_at",
    "completed_at",
    "contract_ref",
    "input_refs",
    "result_status",
    "outputs_discarded",
)


def run_index(conn, project_id):
    rows = conn.execute(
        select(*[db.entities.c.payload[k].label(k) for k in RUN_FIELDS])
        .where(
            db.entities.c.project_id == project_id,
            db.entities.c.entity_type == "execution_run",
            db.entities.c.deleted.is_(False),
        )
        .order_by(db.entities.c.updated_at, db.entities.c.entity_id)
    ).mappings()
    return [dict(r) for r in rows]


def run_summary(run):
    return {k: v for k, v in run.items() if k not in {"input_refs", "contract_ref"}}


def call_activity_index(conn, project_id, run_ids):
    """One small activity preview per Run; never send code/results to the canvas."""
    run_ids = list(filter(None, set(run_ids)))
    if not run_ids:
        return {}
    ranked = select(
        db.tool_calls.c.run_id, db.tool_calls.c.call_id, db.tool_calls.c.sequence,
        db.tool_calls.c.status,
        db.tool_calls.c.payload["tool"].as_string().label("tool"),
        func.substr(db.tool_calls.c.payload["decision_summary"].as_string(), 1, 240).label("description"),
        db.tool_calls.c.payload["exit_code"].as_integer().label("exit_code"),
        func.row_number().over(partition_by=(db.tool_calls.c.run_id, db.tool_calls.c.status,
                                            func.coalesce(db.tool_calls.c.payload["exit_code"].as_integer(), 0) == 0),
                               order_by=db.tool_calls.c.sequence.desc()).label("rank"),
    ).where(db.tool_calls.c.project_id == project_id,
            db.tool_calls.c.run_id.in_(run_ids)).subquery()
    result = {}
    for row in conn.execute(select(ranked).where(ranked.c.rank == 1)).mappings():
        call = {k: row[k] for k in ("call_id", "sequence", "status", "tool", "description", "exit_code")}
        activity = result.setdefault(row["run_id"], {"run_id": row["run_id"]})
        if call["sequence"] > activity.get("latest_call", {}).get("sequence", 0):
            activity["latest_call"] = call
        if call["status"] == "completed" and call["exit_code"] in (None, 0):
            activity["last_completed_call"] = call
    return result


def task_updates(bound):
    """New upstream evidence is a suggestion, never automatic invalidation."""
    with bound.store.read_snapshot() as conn:
        bound.tasks()._live(conn)
        tasks = {
            r["entity_id"]: r
            for r in conn.execute(
                select(db.entities).where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "task",
                    db.entities.c.deleted.is_(False),
                )
            ).mappings()
        }
        runs = run_index(conn, bound.project_id)
        by_run = {(r["action_id"], r["execution_run_id"]): r for r in runs}
        available = set(
            conn.execute(
                select(db.entities.c.payload["producer_execution_run_id"].as_string()).where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "artifact",
                    db.entities.c.deleted.is_(False),
                    db.entities.c.payload["availability"].as_string() == "available",
                )
            ).scalars()
        )
        latest = {
            r["action_id"]: r
            for r in runs
            if r["status"] == "completed"
            and r["execution_run_id"] in available
            and r["action_id"] in tasks
        }

        def sources(run, seen=None):
            seen = set() if seen is None else seen
            key = run["action_id"], run["execution_run_id"]
            if key in seen:
                return set()
            seen.add(key)
            refs = run.get("input_refs") or []
            ref = run.get("contract_ref")
            if ref:
                contract = bound.store._entity(
                    conn,
                    bound.project_id,
                    "execution_contract",
                    ref["entity_id"],
                    revision=ref["revision"],
                )
                refs = (contract or {}).get("payload", {}).get("input_refs", refs)
            result = set()
            for item in refs:
                source = item.get("producer_action_id"), item.get("producer_execution_run_id")
                if not all(source):
                    continue  # Unknown is not silently replaced with latest.
                if source[0] == key[0] and source in by_run:
                    result.update(sources(by_run[source], seen))
                elif source[0] != key[0]:
                    result.add(source)
            return result

        result = {}
        for aid, row in tasks.items():
            action = row["payload"]
            delivered = latest.get(aid)
            consumed = sources(delivered) if delivered else set()
            candidates = []
            for producer in sorted({key[0] for key in consumed}):
                candidate = latest.get(producer)
                if candidate and (producer, candidate["execution_run_id"]) not in consumed:
                    candidates.append(
                        {
                            **run_summary(candidate),
                            "task_no": tasks[producer]["display_id"],
                            "reason": "A referenced upstream task has a newly completed result",
                        }
                    )
            hint = {
                "current_execution_run_id": action.get("execution_run_id"),
                "completed_run": run_summary(delivered) if delivered else None,
                "candidates": candidates[:8],
                "candidate_count": len(candidates),
            }
            if action.get("planning_run_id"):
                _, review = bound.tasks().read_proposal(aid, action["planning_run_id"])
                hint.update(
                    planning_run_id=action["planning_run_id"],
                    planning_status=review["proposal_status"],
                    planning_error=review.get("proposal_error"),
                    can_apply=review["can_apply"],
                )
            result[aid] = hint
        return result
