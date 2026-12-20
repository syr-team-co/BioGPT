"""Small SQL read models. Full traces/contracts are loaded only on explicit zoom."""

from dataclasses import dataclass

from sqlalchemy import select, func, tuple_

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


def run_index(conn, project_id, *, summary_only=False, retained_only=False, action_ids=None):
    fields = [key for key in RUN_FIELDS if not summary_only or key not in {"input_refs", "contract_ref"}]
    if retained_only:
        # Cards only need to distinguish an update with a retained result.
        fields = ("action_id", "execution_run_id", "status", "delivery_version", "plan_version",
                  "attempt_no", "result_status", "outputs_discarded")
    filters = []
    if action_ids is not None:
        if not action_ids:
            return []
        filters.append(db.entities.c.payload["action_id"].as_string().in_(action_ids))
    if retained_only:
        filters.append(db.entities.c.payload["status"].as_string() == "completed")
    rows = conn.execute(
        select(*[db.entities.c.payload[k].label(k) for k in fields])
        .where(
            db.entities.c.project_id == project_id,
            db.entities.c.entity_type == "execution_run",
            db.entities.c.deleted.is_(False),
            *filters,
        )
        .order_by(db.entities.c.updated_at, db.entities.c.entity_id)
    ).mappings()
    return [dict(r) for r in rows]


def run_summary(run):
    return {k: v for k, v in run.items() if k not in {"input_refs", "contract_ref"}}


def revision_key(ref):
    return ref["entity_id"], int(ref["revision"])


def pinned_payloads(conn, project_id, kind, refs, *, fields=None, include_deleted=True):
    """Only exact (id, revision) pairs in this snapshot. Never fall back to latest."""
    keys = list({revision_key(ref) for ref in refs if ref})
    v = db.versions.c
    columns = [v.payload[k].label(k) for k in fields] if fields else [v.payload]
    result = {}
    # Two parameters per key. Also works with older SQLite parameter limits.
    for i in range(0, len(keys), 400):
        query = select(v.entity_id, v.revision, *columns).where(
            v.project_id == project_id, v.entity_type == kind,
            tuple_(v.entity_id, v.revision).in_(keys[i:i + 400]),
        )
        if not include_deleted:
            query = query.where(v.deleted.is_(False))
        rows = conn.execute(query).mappings()
        for row in rows:
            result[row["entity_id"], row["revision"]] = (
                {k: row[k] for k in fields} if fields else row["payload"]
            )
    return result


def available_input_revisions(conn, project_id, refs, *, confirming=False):
    """Current input fences. Never reuse these across transactions or tool calls."""
    keys = list({r["artifact_id"] for r in refs if r.get("artifact_id")})
    e = db.entities.c
    columns = [e.entity_id, e.revision]
    if confirming:
        columns.extend((e.payload["archived"].label("archived"), e.payload["staged"].label("staged"),
                        e.payload["verified_stamp"]["directory"].label("directory")))
    result = {}
    for i in range(0, len(keys), 400):
        rows = conn.execute(select(*columns).where(
            e.project_id == project_id, e.entity_type == "artifact", e.deleted.is_(False),
            e.entity_id.in_(keys[i:i + 400]), e.payload["availability"].as_string() == "available",
        )).mappings()
        for row in rows:
            if confirming and (row["archived"] or row["staged"] or row["directory"]):
                continue
            result[row["entity_id"]] = row["revision"]
    return result


def current_payloads(conn, project_id, kind, ids):
    """Batch the same current-row lookups as HiResStore._entity, including tombstones."""
    keys = list(set(ids))
    e = db.entities.c
    result = {}
    for i in range(0, len(keys), 400):
        result.update(conn.execute(select(e.entity_id, e.payload).where(
            e.project_id == project_id, e.entity_type == kind,
            e.entity_id.in_(keys[i:i + 400]),
        )).all())
    return result


@dataclass(frozen=True)
class CardSnapshot:
    """Transient inputs for rendering a set of task cards in one read transaction."""

    legacy: dict
    plans: dict
    current_runs: dict
    contracts: dict
    result_paths: dict

    @classmethod
    def load(cls, conn, project_id, task_rows, result_paths=None, *, include_deleted=False):
        active = {aid: row["payload"] for aid, row in task_rows.items() if include_deleted or not row["deleted"]}
        if result_paths is None:
            # Session reads don't have the canvas artifact index. Fetch only
            # published paths explicitly referenced by these cards.
            ids = list({key for task in active.values()
                        for key in task.get("current_result_artifact_ids") or []})
            result_paths = {}
            e = db.entities.c
            for i in range(0, len(ids), 400):
                for row in conn.execute(select(e.entity_id, e.payload["path"].as_string(),
                                               e.payload["archived"], e.payload["staged"]).where(
                    e.project_id == project_id, e.entity_type == "artifact", e.deleted.is_(False),
                    e.entity_id.in_(ids[i:i + 400]), e.payload["availability"].as_string() == "available",
                )):
                    if not row[2] and not row[3]:
                        result_paths[row[0]] = row[1]
        legacy = current_payloads(conn, project_id, "task_bundle", active)
        plans = pinned_payloads(conn, project_id, "task_plan",
                                (task.get("plan_ref") for task in active.values()))
        current_runs = current_payloads(conn, project_id, "execution_run", (
            aid + ":" + task["execution_run_id"] for aid, task in active.items()
            if task.get("execution_run_id")
        ))
        contracts = pinned_payloads(conn, project_id, "execution_contract", (
            run.get("contract_ref") for run in current_runs.values()
            if run.get("status") != "awaiting_confirmation"
        ), fields=("plan", "plan_version", "delivery_version"))
        return cls(legacy, plans, current_runs, contracts, result_paths)


def session_lifecycle(conn, project_id, session_id):
    """All siblings affect resource controls, but their plans and traces don't."""
    tasks = db.entities.alias("session_tasks")
    runs = db.entities.alias("session_runs")
    t, r = tasks.c, runs.c
    rid = t.payload["execution_run_id"].as_string()
    query = select(
        t.entity_id, rid, t.payload["status"].as_string(), t.payload["runtime_active"],
        r.payload["status"].as_string(), r.payload["runtime_active"],
    ).select_from(tasks.outerjoin(runs, (
        (r.project_id == t.project_id) & (r.entity_type == "execution_run") &
        (r.entity_id == t.entity_id + ":" + rid)
    ))).where(
        t.project_id == project_id, t.entity_type == "task", t.deleted.is_(False),
        t.payload["execution_session_id"].as_string() == session_id,
    ).order_by(t.display_id)
    return [
        {"action_id": aid, "execution_run_id": run_id,
         "status": run_status if run_status is not None else status,
         "runtime_active": run_active if run_active is not None else active}
        for aid, run_id, status, active, run_status, run_active in conn.execute(query)
    ]


def attach_session_history(conn, project_id, actions, *, receipt_cursor=None):
    """Fetch summaries and current receipts in batches, preserving per-Run ordering."""
    e = db.entities.c
    c = db.tool_calls.c
    by_id = {a["action_id"]: a for a in actions}
    ids = list(by_id)
    current = {a["execution_run_id"]: a for a in actions if a.get("execution_run_id")}
    fields = [k for k in RUN_FIELDS if k not in {"input_refs", "contract_ref"}]
    for action in actions:
        action["run_history"] = []
        action["tool_calls"] = []
    for i in range(0, len(ids), 400):
        query = select(*(e.payload[k].label(k) for k in fields),
                       e.payload["tool_calls"].label("legacy_calls")).where(
            e.project_id == project_id, e.entity_type == "execution_run", e.deleted.is_(False),
            e.payload["action_id"].as_string().in_(ids[i:i + 400]),
        ).order_by(e.updated_at)
        for row in conn.execute(query).mappings():
            action = by_id[row["action_id"]]
            action["run_history"].append({key: row[key] for key in fields})
            if action.get("execution_run_id") == row["execution_run_id"]:
                action["tool_calls"] = row["legacy_calls"] or []
    # Native receipts take precedence over the legacy embedded list.
    native = {}
    run_ids = list(current)
    # A cursor is only an optimization, never an authority. Only omit a
    # contiguous, terminal prefix on this exact Run. The pending tail is mutable.
    if receipt_cursor and len(run_ids) == 1:
        run_id, after, last_id = receipt_cursor
        if run_id in current and 0 < after <= 2**31 - 1 and last_id:
            scope = (c.project_id == project_id, c.run_id == run_id)
            prefix = select(func.count()).where(
                *scope, c.sequence <= after, c.status.in_(("completed", "failed"))
            ).scalar_subquery()
            match = conn.execute(select(c.call_id).where(
                *scope, c.sequence == after, c.call_id == last_id, prefix == after
            )).first()
            if match:
                tail = conn.execute(select(c.payload).where(
                    *scope, c.sequence > after
                ).order_by(c.sequence)).scalars().all()
                current[run_id].update(tool_calls=tail, tool_calls_after=after,
                                       tool_call_count=after + len(tail))
                return
    for i in range(0, len(run_ids), 400):
        for run_id, payload in conn.execute(select(c.run_id, c.payload).where(
            c.project_id == project_id, c.run_id.in_(run_ids[i:i + 400]),
        ).order_by(c.run_id, c.sequence)):
            native.setdefault(run_id, []).append(payload)
    for run_id, calls in native.items():
        current[run_id]["tool_calls"] = calls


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


def task_updates(bound, *, with_revision=False, since=None):
    """New upstream evidence is a suggestion, never automatic invalidation."""
    with bound.store.read_snapshot() as conn:
        project = bound.tasks()._live(conn)
        token = f"{bound.project_id}:{project['head_seq']}"
        if with_revision and token == since:
            return {"revision": token, "unchanged": True}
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
                select(db.entities.c.payload["producer_execution_run_id"].as_string()).distinct().where(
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
            and not r.get("outputs_discarded") and r.get("result_status") != "discarded"
            and r["execution_run_id"] in available
            and r["action_id"] in tasks
        }

        # Follow only same-task revision chains reachable from a delivered Run.
        # Batch across tasks at each depth, without loading historical plans or traces.
        sources = {aid: set() for aid in latest}
        pending = {(aid, run["execution_run_id"]) for aid, run in latest.items()}
        seen = set()
        while pending:
            batch = pending
            seen.update(batch)
            pending = set()
            contracts = pinned_payloads(conn, bound.project_id, "execution_contract",
                (by_run[key].get("contract_ref") for key in batch), fields=("input_refs",))
            for key in batch:
                run = by_run[key]
                ref = run.get("contract_ref")
                refs = contracts.get(revision_key(ref), {}).get("input_refs") if ref else None
                if refs is None:
                    refs = run.get("input_refs") or []
                for item in refs:
                    source = item.get("producer_action_id"), item.get("producer_execution_run_id")
                    if not all(source):
                        continue  # Unknown is not silently replaced with latest.
                    if source[0] != key[0]:
                        sources[key[0]].add(source)
                    elif source in by_run and source not in seen:
                        pending.add(source)

        result = {}
        for aid, row in tasks.items():
            action = row["payload"]
            delivered = latest.get(aid)
            consumed = sources.get(aid, set())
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
        return {"revision": token, "updates": result} if with_revision else result
