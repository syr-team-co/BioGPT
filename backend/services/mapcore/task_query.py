"""Read-only Plan/Run history from HiRes, never legacy task files or traces.

Entity revisions, internal Plan versions and displayed delivery versions are
different identities. Run selection is always scoped to the exact task/project.
"""
from copy import deepcopy

from sqlalchemy import func, select, tuple_

from . import schema as db
from .query import HiResQuery, public_data, query_page
from .store import canonical


RUN_FIELDS = (
    "execution_run_id", "status", "plan_version", "delivery_version", "attempt_no",
    "plan_ref", "contract_ref", "output_dir", "result_output_dir", "summary", "error",
    "base_execution_run_id", "started_at", "finished_at", "outputs_discarded",
)


class TaskQuery:
    def __init__(self, store, project_id):
        self.store, self.project_id = store, project_id

    def _task(self, conn, reference, revision=None):
        if not reference:
            raise ValueError("Choose one exact task entity_id or task number, e.g. query=T025")
        rows = conn.execute(select(db.entities).where(
            db.entities.c.project_id == self.project_id, db.entities.c.entity_type == "task",
            db.entities.c.deleted.is_(False),
            (db.entities.c.entity_id == reference) | (db.entities.c.display_id == reference),
        )).mappings().all()
        if len(rows) != 1 or rows[0]["payload"].get("merged_into_action_id"):
            raise ValueError("Task reference is missing, deleted, merged or ambiguous; query tasks for an exact ID")
        row = rows[0]
        if revision is not None:
            row = self.store._entity(conn, self.project_id, "task", row["entity_id"], revision=revision)
            if not row or row["deleted"]:
                raise ValueError("The selected task revision is unavailable")
        return row

    def _run(self, conn, action_id, run_id):
        row = self.store._entity(conn, self.project_id, "execution_run", action_id + ":" + run_id)
        if not row or row["deleted"] or row["payload"].get("action_id") != action_id:
            raise ValueError("Execution Run not found for this task; select an exact execution_run_id from task_versions")
        return row["payload"]

    def _plan(self, conn, task, run_id=""):
        from backend.services.files import task_bundle_service as bundles
        if run_id:
            run = self._run(conn, task["entity_id"], run_id)
            from .run_presentation import frozen_plan
            contract = frozen_plan(self.store, conn, self.project_id, run)
            if contract.get("plan"):
                return contract["plan"], run.get("plan_ref"), run
            ref = run.get("plan_ref")
        else:
            run, ref = None, task["payload"].get("plan_ref")
        if ref:
            row = self.store._entity(conn, self.project_id, "task_plan", ref["entity_id"], revision=ref["revision"])
            if row and row["payload"].get("action_id") == task["entity_id"]:
                return deepcopy(row["payload"]["plan"]), ref, run
            raise ValueError("The pinned Task Plan is unavailable; do not substitute the current plan for historical work")
        # Imported snapshots are SQL records, not a filesystem fallback.
        if run is not None:
            plan = run.get("plan") or (bundles.plan_from(run) if run.get("specialist_plan") else None)
            if not plan:
                raise ValueError("This imported Run has no recorded plan snapshot; query detail for its available evidence")
        else:
            bundle = self.store._entity(conn, self.project_id, "task_bundle", task["entity_id"])
            plan = (bundle or {}).get("payload", {}).get("plan") or bundles.plan_from(task["payload"])
        return deepcopy(plan), None, run

    def _paths(self, conn, action_id, *, run_id="", offset=0, limit=20):
        condition = [db.entities.c.project_id == self.project_id,
            db.entities.c.entity_type == "artifact", db.entities.c.deleted.is_(False),
            db.entities.c.payload["producer_action_id"].as_string() == action_id,
            db.entities.c.payload["availability"].as_string() == "available",
            db.entities.c.payload["staged"].as_boolean().is_not(True)]
        if run_id:
            condition.append(db.entities.c.payload["producer_execution_run_id"].as_string() == run_id)
        else:
            condition.append(db.entities.c.payload["archived"].as_boolean().is_not(True))
        rows = conn.execute(select(db.entities.c.entity_id,
            *[db.entities.c.payload[k].label(k) for k in (
                "path", "producer_execution_run_id", "producer_plan_version", "archived")]
        ).where(*condition).order_by(db.entities.c.entity_id).offset(offset).limit(limit + 1)).mappings().all()
        return {"outputs": [dict(r) for r in rows[:limit]],
                "next_output_offset": offset + limit if len(rows) > limit else None}

    def _history_metadata(self, conn, action_id, runs):
        # Older Runs keep Plan identity in the frozen contract rather than at
        # the Run's top level. Read only small fields from those exact revisions
        # in one bounded batch; never load traces or substitute today's plan.
        refs = {(ref["entity_id"], ref["revision"]) for run in runs
                if isinstance(ref := run.get("contract_ref"), dict)
                and isinstance(ref.get("entity_id"), str)
                and type(ref.get("revision")) is int and ref["revision"] > 0}
        if not refs:
            return
        fields = ("plan_version", "delivery_version", "plan_ref")
        contracts = conn.execute(select(db.versions.c.entity_id, db.versions.c.revision,
            *[db.versions.c.payload[k].label(k) for k in fields]).where(
                db.versions.c.project_id == self.project_id,
                db.versions.c.entity_type == "execution_contract",
                db.versions.c.deleted.is_(False),
                db.versions.c.payload["action_id"].as_string() == action_id,
                tuple_(db.versions.c.entity_id, db.versions.c.revision).in_(refs),
            )).mappings().all()
        metadata = {(row["entity_id"], row["revision"]): row for row in contracts}
        for run in runs:
            ref = run.get("contract_ref") or {}
            contract = metadata.get((ref.get("entity_id"), ref.get("revision")))
            if contract:
                for field in fields:
                    if run.get(field) is None and contract[field] is not None:
                        run[field] = deepcopy(contract[field])

    def query(self, *, view="tasks", query="", entity_id="", revision=None, offset=0,
              limit=20, output_offset=0, execution_run_id="", compare_execution_run_id=""):
        offset, limit = query_page(offset, limit)
        query_page(output_offset, limit)
        if view not in {"tasks", "versions", "task_versions", "version_plan", "version_diff"}:
            raise ValueError("Unsupported task query view; use tasks, task_versions, version_plan or version_diff")
        if compare_execution_run_id and view != "version_diff":
            raise ValueError("compare_execution_run_id is only valid for version_diff")
        if output_offset and view != "tasks":
            raise ValueError("output_offset is only valid for tasks; use offset for the selected history/plan view")
        if view == "tasks":
            result = HiResQuery(self.store).query(self.project_id, view="tasks", query=query or entity_id,
                                                offset=offset, limit=limit)
            reference = entity_id or query
            # Searches remain small directory entries; exact queries also expose
            # published paths without loading full plans or Tool Call traces.
            if len(result["items"]) == 1 and reference in {
                    result["items"][0]["entity_id"], result["items"][0]["display_id"]}:
                with self.store.read_snapshot() as conn:
                    task = self._task(conn, reference)
                    p = task["payload"]
                    run = self._run(conn, task["entity_id"], execution_run_id) if execution_run_id else None
                    result.update(task_root_dir=p.get("task_root_dir") or p.get("output_dir"),
                        output_dir=(run or {}).get("result_output_dir") or (run or {}).get("output_dir") or p.get("output_dir"),
                        selected_execution_run_id=execution_run_id or p.get("execution_run_id"),
                        **self._paths(conn, task["entity_id"], run_id=execution_run_id,
                                      offset=output_offset, limit=limit))
            elif execution_run_id or output_offset:
                raise ValueError("Run/output selection requires one exact task query, not a title search")
            return public_data(result)

        with self.store.read_snapshot() as conn:
            self.store._project(conn, self.project_id)
            task = self._task(conn, entity_id or query, revision=revision)
            result = {"ok": True, "authority": "mapcore", "project_id": self.project_id,
                "view": view, "action_id": task["entity_id"], "task_no": task["display_id"],
                "revision": task["revision"],
                "note": "Recorded Plan/Run history, not scientific verification. revision is a database snapshot; plan_version and delivery_version are separate. Staged/discarded results are not published inputs."}
            if view in {"versions", "task_versions"}:
                if execution_run_id:
                    raise ValueError("History lists Runs; use version_plan or task_unit with execution_run_id to select one")
                condition = [db.entities.c.project_id == self.project_id,
                    db.entities.c.entity_type == "execution_run", db.entities.c.deleted.is_(False),
                    db.entities.c.payload["action_id"].as_string() == task["entity_id"]]
                total = conn.scalar(select(func.count()).select_from(db.entities).where(*condition))
                rows = conn.execute(select(*[db.entities.c.payload[k].label(k) for k in RUN_FIELDS])
                    .where(*condition).order_by(
                        func.coalesce(db.entities.c.payload["delivery_version"].as_integer(),
                                      db.entities.c.payload["plan_version"].as_integer(), 0).desc(),
                        db.entities.c.payload["attempt_no"].as_integer().desc().nullslast(),
                        db.entities.c.updated_at.desc(), db.entities.c.entity_id)
                    .offset(offset).limit(limit + 1)).mappings().all()
                versions = []
                for raw in rows[:limit]:
                    row = dict(raw)
                    row["output_dir"] = row.pop("result_output_dir") or row["output_dir"]
                    for key in ("summary", "error"):
                        row[key] = str(row[key] or "")[:400]
                    versions.append(row)
                self._history_metadata(conn, task["entity_id"], versions)
                p = task["payload"]
                result.update(total=total, versions=versions, offset=offset,
                    next_offset=offset + limit if len(rows) > limit else None,
                    current_plan={k: deepcopy(p.get(k)) for k in (
                        "plan_ref", "plan_version", "delivery_version", "status", "execution_run_id")})
            elif view == "version_plan":
                plan, ref, _ = self._plan(conn, task, execution_run_id)
                content = canonical(public_data(plan))
                if offset > len(content):
                    raise ValueError("Plan offset is outside the record; use its returned next_offset")
                result.update(selected_execution_run_id=execution_run_id or None, plan_ref=ref,
                    plan_json_chunk=content[offset:offset + 4500], offset=offset, total_chars=len(content),
                    complete=offset == 0 and len(content) <= 4500,
                    next_offset=offset + 4500 if offset + 4500 < len(content) else None)
            else:
                if not execution_run_id or not compare_execution_run_id:
                    raise ValueError("version_diff requires two exact execution_run_id references from this task's history")
                from backend.services.files.task_revision_service import plan_diff, diff_summary
                before, _, left = self._plan(conn, task, execution_run_id)
                after, _, right = self._plan(conn, task, compare_execution_run_id)
                diff = plan_diff(before, after, root_dir=task["payload"].get("task_root_dir", ""),
                                 before_output_dir=left.get("output_dir", ""), after_output_dir=right.get("output_dir", ""))
                result.update(selected_execution_run_id=execution_run_id,
                              compare_execution_run_id=compare_execution_run_id, **diff_summary(diff, offset=offset))
            return public_data(result)
