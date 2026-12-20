"""HiRes-owned task planning commands; no execution or filesystem side effects.

Existing validators remain in use. Cards, Session-compatible responses and
portable definitions are read projections of task + pinned plan records.
"""

from __future__ import annotations

import uuid
from copy import deepcopy

from sqlalchemy import insert, select, update

from backend.services.files import task_bundle_service as bundles
from backend.services.session.plan_submission_service import validate_submission

from . import schema as db
from . import execution_semantics as semantics
from .planning_dependencies import relative_path, resolve_inputs, sync_links
from .query import public_data
from .read_models import CardSnapshot, attach_session_history, revision_key, session_lifecycle
from .store import MapCoreConflict, canonical, fingerprint, identity, now


class TaskCommands:
    def __init__(self, store, project_id):
        self.store, self.project_id = store, project_id

    def _live(self, conn):
        project = self.store._project(conn, self.project_id)
        if project["authority"] != "mapcore":
            raise MapCoreConflict(
                "Task commands require live MapCore authority, not a staged import"
            )
        return project

    def plan_receipt(self, kind, request_id, actor, *, action_id=None):
        """Read a committed planning receipt after a lost response; never replay a command."""
        if kind not in {'create', 'save_plan'} or actor.kind != 'specialist':
            raise ValueError('Only bound Specialist planning receipts may be recovered')
        identity(request_id, 'command request_id', 240)
        key = kind + ':' + fingerprint([actor.kind, actor.actor_id, request_id])
        with self.store.read_snapshot() as conn:
            self._live(conn)
            result = conn.execute(select(db.command_receipts.c.result).where(
                db.command_receipts.c.project_id == self.project_id,
                db.command_receipts.c.command_key == key,
            )).scalar()
            if not result:
                return None
            if action_id and result['action_id'] != action_id:
                raise MapCoreConflict('This Chat turn saved a different task; inspect its receipt')
            task = self._record(conn, result['action_id'])
            self._owner(task, actor)
            if task['payload'].get('version') != result.get('version'):
                raise MapCoreConflict('The saved task changed; inspect its current plan')
            return {**deepcopy(result), 'receipt_recovered': True}

    def _command(self, kind, request_id, actor, arguments, handler, *, _allow_system=False):
        identity(request_id, "command request_id", 240)
        if actor.kind not in (
            {"human", "specialist", "system"} if _allow_system else {"human", "specialist"}
        ):
            raise ValueError("Task planning requires a bound Specialist or human actor")
        key = kind + ":" + fingerprint([actor.kind, actor.actor_id, request_id])
        digest = fingerprint({"kind": kind, "actor": actor.__dict__, "arguments": arguments})
        with self.store.transaction(self.project_id) as tx:
            self._live(tx.conn)
            prior = (
                tx.conn.execute(
                    select(db.command_receipts).where(
                        db.command_receipts.c.project_id == self.project_id,
                        db.command_receipts.c.command_key == key,
                    )
                )
                .mappings()
                .first()
            )
            if prior:
                if prior["request_hash"] != digest:
                    raise MapCoreConflict(
                        "This request already submitted different planning content"
                    )
                receipt = deepcopy(prior["result"])
                task = self.store._entity(tx.conn, self.project_id, "task", receipt["action_id"])
                if not task or task["deleted"] or task["payload"].get("merged_into_action_id"):
                    raise MapCoreConflict(
                        "The saved task was deleted or merged; a retry cannot recreate it"
                    )
                if kind == "propose":
                    draft = self._draft(tx.conn, receipt["action_id"], receipt["planning_run_id"])[
                        "payload"
                    ]
                    if draft["status"] != "ready":
                        raise MapCoreConflict(
                            "The saved proposal is no longer current; query the task before continuing"
                        )
                    state, action = self._view(tx.conn, task)
                    self._base(state, action, draft)
                    self._editable(action, draft["operation"])
                if kind in {"adopt", "save_plan"} and task["payload"].get("version") != receipt["version"]:
                    raise MapCoreConflict("The adopted task has changed; reload its current plan")
                return receipt
            operation = "mcmd_" + fingerprint([self.project_id, key])[:40]
            if arguments.get("action_id"):
                from .file_leases import assert_files_idle

                task = self.store._entity(tx.conn, self.project_id, "task", arguments["action_id"])
                if task:
                    assert_files_idle(
                        tx.conn,
                        self.project_id,
                        [task["payload"].get("task_root_dir") or task["payload"].get("output_dir")],
                    )
            result = handler(tx, operation)
            tx.conn.execute(
                insert(db.command_receipts).values(
                    project_id=self.project_id,
                    command_key=key,
                    request_hash=digest,
                    result=result,
                    created_at=now(),
                )
            )
            return deepcopy(result)

    def _record(self, conn, action_id):
        row = self.store._entity(conn, self.project_id, "task", action_id)
        if not row or row["deleted"] or row["payload"].get("merged_into_action_id"):
            raise ValueError("Task is missing, deleted or merged")
        return row

    def _view(self, conn, row, *, cards: CardSnapshot | None = None):
        task = deepcopy(row["payload"])
        action_id = row["entity_id"]
        if cards is None:
            legacy = self.store._entity(conn, self.project_id, "task_bundle", action_id)
            fallback = (legacy or {}).get("payload", {})
        else:
            fallback = cards.legacy.get(action_id, {})
        ref = task.get("plan_ref")
        if ref:
            if cards is None:
                plan_row = self.store._entity(
                    conn, self.project_id, "task_plan", ref["entity_id"], revision=ref["revision"]
                )
                plan_payload = (plan_row or {}).get("payload")
            else:
                plan_payload = cards.plans.get(revision_key(ref))
            if plan_payload is None:
                raise MapCoreConflict("Task plan reference is unavailable")
            plan = deepcopy(plan_payload["plan"])
        else:
            # Migration compatibility: archived SQL source records only. Never
            # read or refresh portable task_card.json in MapCore mode.
            plan = deepcopy(fallback.get("plan") or bundles.plan_from(task))
        version = int(task.get("plan_version") or fallback.get("plan_version") or 1)
        root = task.get("task_root_dir") or fallback.get("root_dir") or task.get("output_dir")
        session_id = task.get("execution_session_id") or fallback.get("session_id")
        state = {
            "action_id": action_id,
            "task_no": task.get("task_no") or row["display_id"],
            "root_dir": root,
            "session_id": session_id,
            "plan": plan,
            "plan_hash": self._plan_hash(plan),
            "plan_version": version,
            "delivery_version": int(
                task.get("delivery_version") or fallback.get("delivery_version") or 1
            ),
            "planning_run_id": task.get("planning_run_id")
            or (fallback.get("planning_run_id") if not ref else None),
            "worker_id": task.get("worker_id", fallback.get("worker_id")),
            "worker_type": task.get("worker_type") or fallback.get("worker_type"),
            "specialist_instance_id": row["owner_id"],
            "deleted": False,
            "latest_status": task.get("status"),
            "current_output_dir": task.get("output_dir") or root,
            "current_execution_run_id": task.get("execution_run_id"),
            "map_revision": row["revision"],
        }
        action = {
            "authority": "mapcore",
            "project_id": self.project_id,
            **plan,
            **task,
            "action_id": action_id,
            "task_no": state["task_no"],
            "task_root_dir": root,
            "output_dir": state["current_output_dir"],
            "plan_version": version,
            "delivery_version": state["delivery_version"],
            "version": int(task.get("version") or 1),
            "execution_run_id": task.get("execution_run_id"),
            "specialist_instance_id": row["owner_id"],
        }
        if ref and plan_payload.get("execution_context") is not None:
            state["execution_context"] = deepcopy(plan_payload["execution_context"])
            summary = semantics.handoff_summary(state["execution_context"])
            if summary:
                action["handoff_summary"] = summary
        for alias in task.get("location_aliases", []):
            plan["expected_outputs"] = [
                (
                    root + path[len(alias) :]
                    if isinstance(path, str) and path.startswith(alias.rstrip("/") + "/")
                    else path
                )
                for path in plan.get("expected_outputs", [])
            ]
        action["expected_outputs"] = self._output_paths(plan, action["output_dir"])
        # Run is authoritative; top-level lifecycle fields are a compatibility
        # projection only, never a second independently editable status.
        if action.get("execution_run_id"):
            run_key = action_id + ":" + action["execution_run_id"]
            if cards is None:
                current_run = self.store._entity(conn, self.project_id, "execution_run", run_key)
                run = (current_run or {}).get("payload")
            else:
                run = cards.current_runs.get(run_key)
            if run is not None:
                # Result headings/inputs refer to the executed Plan, not a newer draft.
                if run.get("status") != "awaiting_confirmation":
                    if cards is None:
                        from .run_presentation import frozen_plan
                        contract = frozen_plan(self.store, conn, self.project_id, run)
                    else:
                        contract_ref = run.get("contract_ref")
                        contract = cards.contracts.get(revision_key(contract_ref), {}) if contract_ref else {}
                    frozen = contract.get("plan") or {}
                    for key in ("title", "inputs", "specialist_plan", "operations", "planned_skills", "code_provenance", "execution_semantics", "evidence_sources"):
                        if key in frozen:
                            action[key] = deepcopy(frozen[key])
                    for key in ("plan_version", "delivery_version"):
                        if contract.get(key) is not None:
                            action[key] = contract[key]
                for key in ("status", "execution_status", "result_status", "runtime_active", "pause_state",
                            "control_version", "pause_requested", "pause_token", "started_at", "finished_at",
                            "checkpoint_ref", "error", "summary", "result_digest", "tool_call_count"):
                    if key in run:
                        action[key] = deepcopy(run[key])
        if action.get("current_result_artifact_ids"):
            if cards is None:
                results = conn.execute(select(db.entities.c.payload).where(
                    db.entities.c.project_id == self.project_id, db.entities.c.entity_type == "artifact",
                    db.entities.c.entity_id.in_(action["current_result_artifact_ids"]), db.entities.c.deleted.is_(False),
                )).scalars()
                action["current_result_files"] = sorted({r["path"] for r in results
                    if r.get("availability") == "available" and not r.get("archived") and not r.get("staged")})
            else:
                action["current_result_files"] = sorted({cards.result_paths[aid]
                    for aid in action["current_result_artifact_ids"] if aid in cards.result_paths})
            action["output_files"] = action["current_result_files"]
        if action.get("result_layout") == "task_unit" and action.get("current_result_files"):
            action["output_bundle"] = {"root_path": root, "file_count": len(action["current_result_files"]), "files": []}
        return state, action

    def current(self, action_id):
        with self.store.read_snapshot() as conn:
            self._live(conn)
            return self._view(conn, self._record(conn, action_id))

    def read_control(self, action_id):
        """Fresh authoritative lifecycle fields, without a task presentation.

        The hot model/tool wait path must not hydrate a Plan, contract, prior
        results or artifact list merely to check Pause/Cancel. No cache or
        fallback may hide a replaced/deleted Run or an unavailable authority.
        Both reads share a snapshot, so the task's Run pointer and its controls
        cannot come from different committed states.
        """
        strings = ("status", "execution_status", "pause_state", "pause_token")
        flags = ("runtime_active", "pause_requested", "cancel_requested")
        columns = [db.entities.c.payload[key].as_string().label(key) for key in strings]
        columns += [db.entities.c.payload[key].as_boolean().label(key) for key in flags]
        columns += [db.entities.c.payload["control_version"].as_integer().label("control_version")]
        with self.store.read_snapshot() as conn:
            self._live(conn)
            task = conn.execute(select(
                db.entities.c.owner_id, db.entities.c.deleted,
                db.entities.c.payload["merged_into_action_id"].as_string().label("merged"),
                db.entities.c.payload["execution_run_id"].as_string().label("execution_run_id"),
                *columns,
            ).where(
                db.entities.c.project_id == self.project_id,
                db.entities.c.entity_type == "task",
                db.entities.c.entity_id == action_id,
            )).mappings().first()
            if not task or task["deleted"] or task["merged"]:
                raise ValueError("Task is missing, deleted or merged")
            run_id = task["execution_run_id"]
            source = task
            if run_id:
                source = conn.execute(select(
                    db.entities.c.payload["action_id"].as_string().label("action_id"),
                    db.entities.c.payload["execution_run_id"].as_string().label("execution_run_id"),
                    *columns,
                ).where(
                    db.entities.c.project_id == self.project_id,
                    db.entities.c.entity_type == "execution_run",
                    db.entities.c.entity_id == action_id + ":" + run_id,
                    db.entities.c.deleted.is_(False),
                )).mappings().first()
                if (not source or source["action_id"] != action_id
                        or source["execution_run_id"] != run_id or not source["status"]):
                    raise MapCoreConflict("Current execution control is unavailable")
            return {
                "action_id": action_id,
                "specialist_instance_id": task["owner_id"],
                "execution_run_id": run_id,
                **{key: source[key] for key in strings},
                **{key: bool(source[key]) for key in flags},
                "control_version": int(source["control_version"] or 0),
            }

    def unit_view(self, action_id, *, offset=0, limit=20, run_id=None):
        """Four-part read model; no new store, filesystem scan or model request.

        File-operation and artifact pages have independent continuation hints.
        Full execution traces remain on the existing paged Run endpoint.
        """
        from pathlib import PurePosixPath
        from sqlalchemy import or_, cast, Text
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 40:
            raise ValueError("Invalid Task Unit page")
        with self.store.read_snapshot() as conn:
            self._live(conn)
            row = self._record(conn, action_id)
            state, action = self._view(conn, row)
            selected_run = None
            if run_id:
                selected_run = self.store._entity(conn, self.project_id, "execution_run", action_id + ":" + run_id)
                if not selected_run or selected_run['deleted']:
                    raise ValueError("Execution record not found for this task")
            live = (db.entities.c.project_id == self.project_id) & db.entities.c.deleted.is_(False)
            refs = action.get("current_result_artifact_ids", [])
            artifacts = conn.execute(select(db.entities).where(live,
                db.entities.c.entity_type == "artifact",
                or_(db.entities.c.payload["producer_action_id"].as_string() == action_id,
                    db.entities.c.entity_id.in_(refs)),
                db.entities.c.payload["availability"].as_string() == "available",
                *([db.entities.c.payload["producer_execution_run_id"].as_string() == run_id] if run_id else []),
            ).order_by(db.entities.c.entity_id).offset(offset).limit(limit + 1)).mappings().all()
            roots = list(dict.fromkeys([state["root_dir"], *action.get("location_aliases", [])]))
            conditions = [db.entities.c.payload["action_id"].as_string() == action_id,
                          cast(db.entities.c.payload["related_task_ids"], Text).contains('"' + action_id + '"', autoescape=True)]
            for root in filter(None, roots):
                escaped = root.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                for field in ("source", "destination"):
                    col = db.entities.c.payload[field].as_string()
                    conditions.extend([col == root, col.like(escaped + "/%", escape="\\")])
            operations = conn.execute(select(db.entities).where(live,
                db.entities.c.entity_type == "file_operation", or_(*conditions),
                db.entities.c.status == "completed",
                *([db.entities.c.payload["execution_run_id"].as_string() == run_id] if run_id else []),
            ).order_by(db.entities.c.updated_at.desc(), db.entities.c.entity_id)
                .offset(offset).limit(limit + 1)).mappings().all()
            run = None
            if run_id or action.get("execution_run_id"):
                record = selected_run or self.store._entity(conn, self.project_id, "execution_run", action_id + ":" + action["execution_run_id"])
                if record:
                    run = {k: deepcopy(record["payload"].get(k)) for k in (
                        "execution_run_id", "plan_ref", "status", "started_at", "finished_at", "error",
                        "checkpoint_ref", "tool_call_count", "summary", "result_digest")}
                    if run_id:
                        from .run_presentation import frozen_plan, actual_resources
                        snapshot = frozen_plan(self.store, conn, self.project_id, record["payload"])
                        run["plan"] = snapshot.get("plan", {})
                        run.update(actual_resources(conn, self.project_id, run_id, run["plan"],
                            user_references=snapshot.get("user_references", [])))
            edges = conn.execute(select(db.dependencies.c.payload).where(
                db.dependencies.c.project_id == self.project_id, db.dependencies.c.consumer_id == action_id)).scalars().all()
            last = action.get("last_completed") or {}
            return public_data({
                "basic": {"id": action_id, "task_no": state["task_no"], "title": action["title"],
                          "specialist_id": row["owner_id"], "result_directory": state["root_dir"],
                          "dependencies": edges, "baseline_frozen": action.get("dependency_baseline_frozen", True)},
                "plan": {"content": deepcopy(state["plan"]), "version": state["plan_version"],
                         "delivery_version": state["delivery_version"], "confirmation": "pending" if action["status"] == "awaiting_confirmation" else "confirmed",
                         "proposal_id": state.get("planning_run_id")},
                "run": run,
                "results": {
                    "artifacts": [{"id": a["entity_id"], "name": PurePosixPath(a["payload"].get("path", "")).name,
                        "path": a["payload"].get("path"), "type": PurePosixPath(a["payload"].get("path", "")).suffix,
                        "plan_version": a["payload"].get("producer_plan_version"),
                        "run_id": a["payload"].get("producer_execution_run_id"),
                        "archived": bool(a["payload"].get("archived")), "staged": bool(a["payload"].get("staged"))}
                        for a in artifacts[:limit]],
                    "summary": ({"text": (selected_run["payload"].get("result_digest") or {}).get("conclusion") or selected_run["payload"].get("summary", ""),
                                 "run_id": run_id, "scope": "selected_run"} if selected_run else
                                {"text": last.get("summary") or (action.get("summary", "") if action["status"] == "completed" else ""),
                                 "run_id": last.get("execution_run_id"), "scope": "latest_successful_run"}),
                    "file_changes": [{"id": o["entity_id"], **{k: deepcopy(o["payload"].get(k)) for k in (
                        "operation", "source", "destination", "requested_by", "execution_run_id", "finished_at", "file_changes")}}
                        for o in operations[:limit]],
                    "next_artifacts_offset": offset + limit if len(artifacts) > limit else None,
                    "next_changes_offset": offset + limit if len(operations) > limit else None,
                },
            })

    @staticmethod
    def _owner(row, actor):
        if actor.kind == "specialist" and row["owner_id"] != actor.actor_id:
            raise ValueError("Ask the Specialist assigned to this task to modify it")

    @staticmethod
    def _output_paths(plan, root):
        if not root:
            raise ValueError("Task output location is missing")
        result = []
        for value in plan.get("expected_outputs", []):
            path = relative_path(value, allow_root_name=True)
            if path and path.startswith(root.rstrip("/") + "/"):
                result.append(path)
            elif path and not path.startswith(("outputs/", ".biolab/")):
                result.append(root.rstrip("/") + "/" + path)
            else:
                raise ValueError(
                    "Expected outputs must be relative to this task's reserved output directory"
                )
        return list(dict.fromkeys(result))

    @staticmethod
    def _editable(action, operation="modify", *, adopting=False):
        from backend.services.specialist.task_planning_service import check_editable

        if (
            action.get("runtime_active")
            and action.get("status") != "paused"
            and action.get("pause_state") != "paused"
        ):
            raise ValueError(
                "Pause the task and wait for a safe Runtime acknowledgement before editing"
            )
        check_editable(action, operation)
        if adopting and (action.get("status") in bundles.BUSY or action.get("runtime_active")):
            raise ValueError("Release the paused Runtime before adopting a changed execution plan")

    def _put_task(self, tx, row, task, *, actor, operation, event, intent=""):
        return tx.put(
            "task",
            task["action_id"],
            task,
            expected_revision=(row or {}).get("revision", 0),
            actor=actor,
            event_type=event,
            operation_id=operation,
            idempotency_key=operation + ":task",
            owner_id=task["specialist_instance_id"],
            display_id=task["task_no"],
            intent=intent,
            related_task_ids=[task["action_id"]],
        )

    @staticmethod
    def _plan_hash(plan):
        legacy = bundles.plan_hash(plan)
        if not semantics.is_v2(plan):
            return legacy
        return fingerprint({"legacy_plan_hash": legacy, "execution_semantics": plan["execution_semantics"],
                            "evidence_sources": plan.get("evidence_sources", [])})

    def _write_plan(self, tx, task, plan, *, actor, operation, execution_context=None):
        plan = deepcopy(plan)
        from backend.services.session.plan_input_paths import normalize_input_paths
        plan["inputs"] = normalize_input_paths(plan["inputs"])
        prefix = task["output_dir"].rstrip("/") + "/"
        # Output declarations are relative to the contract's run directory, not
        # hard-wired to an earlier attempt. Historical contracts remain pinned.
        plan["expected_outputs"] = [
            p[len(prefix) :] for p in self._output_paths(plan, task["output_dir"])
        ]
        for aim_id in plan.get("target_milestone_ids", []):
            aim = self.store._entity(tx.conn, self.project_id, "aim", aim_id)
            if not aim:
                aim = self.store._entity(
                    tx.conn, self.project_id, "aim", task["specialist_instance_id"] + ":" + aim_id
                )
            if (
                not aim
                or aim["deleted"]
                or aim["owner_id"] not in {"", task["specialist_instance_id"]}
            ):
                raise ValueError("Target aim is unavailable to this Specialist")
        plan_id = task["action_id"] + ":plan"
        old = self.store._entity(tx.conn, self.project_id, "task_plan", plan_id)
        refs, unresolved = resolve_inputs(tx, task["action_id"], plan["inputs"])
        payload = {
            "action_id": task["action_id"],
            "plan": deepcopy(plan),
            "plan_hash": self._plan_hash(plan),
            "input_refs": refs,
            "unresolved_inputs": unresolved,
        }
        if semantics.is_v2(plan):
            context = semantics.validate_context(execution_context)
            if context["semantics"] != plan["execution_semantics"] or context["evidence_sources"] != plan.get("evidence_sources", []):
                raise ValueError("Plan and server execution context differ")
            payload["execution_context"] = context
        elif execution_context is not None:
            raise ValueError("Legacy Plans cannot carry v2 server execution context")
        changed = tx.put(
            "task_plan",
            plan_id,
            payload,
            expected_revision=(old or {}).get("revision", 0),
            actor=actor,
            event_type="task.plan_saved",
            operation_id=operation,
            idempotency_key=operation + ":plan",
            owner_id=task["specialist_instance_id"],
        )
        revision = changed["after_revision"] if changed else old["revision"]
        task["plan_ref"] = {"entity_id": plan_id, "revision": revision}
        task["input_refs"] = refs
        task["unresolved_inputs"] = unresolved
        task["dependencies"] = sorted(
            {r["producer_action_id"] for r in refs if r["producer_action_id"] != task["action_id"]}
        )
        return refs

    def _publish_outputs(self, tx, task, plan, *, actor, operation):
        paths = self._output_paths(plan, task["output_dir"])
        existing = tx.conn.execute(
            select(db.entities).where(
                db.entities.c.project_id == self.project_id,
                db.entities.c.entity_type == "artifact",
                db.entities.c.deleted.is_(False),
            )
        ).mappings()
        for old in existing:
            payload = old["payload"]
            if (
                payload.get("producer_action_id") == task["action_id"]
                and payload.get("availability") == "planned"
                and (
                    payload.get("producer_plan_version") != task["plan_version"]
                    or payload.get("path") not in paths
                )
            ):
                tx.put(
                    "artifact",
                    old["entity_id"],
                    {**payload, "availability": "superseded"},
                    expected_revision=old["revision"],
                    actor=actor,
                    event_type="artifact.plan_superseded",
                    operation_id=operation,
                    idempotency_key=operation + ":supersede-output:" + old["entity_id"],
                    owner_id=old["owner_id"],
                    related_task_ids=[task["action_id"]],
                )
        for path in paths:
            artifact_id = "art_" + fingerprint([task["action_id"], task["plan_version"], path])[:24]
            old = self.store._entity(tx.conn, self.project_id, "artifact", artifact_id)
            if old:
                continue  # A saved plan never downgrades verified output availability.
            tx.put(
                "artifact",
                artifact_id,
                {
                    "artifact_id": artifact_id,
                    "path": path,
                    "availability": "planned",
                    "producer_action_id": task["action_id"],
                    "producer_plan_version": task["plan_version"],
                    "producer_execution_run_id": "",
                },
                expected_revision=0,
                actor=actor,
                event_type="artifact.registered",
                operation_id=operation,
                idempotency_key=operation + ":output:" + artifact_id,
                owner_id=task["specialist_instance_id"],
                related_task_ids=[task["action_id"]],
            )

    def create(self, *, plan, actor, worker_id, worker_type, request_id, metadata=None, chat_references=None, source_request=None, handoff_bundle=None, lean_membership_guard=None):
        unit_layout = isinstance(plan, dict) and "instruction" not in plan
        if actor.kind != "specialist" or int(worker_id) <= 0:
            raise ValueError("A bound Specialist must submit the plan")
        guard = None
        if lean_membership_guard is not None:
            # This capability is supplied only by the explicit human intake
            # adapter, never by a model's Plan or the legacy creation path.
            guard = deepcopy(lean_membership_guard)
            if (not isinstance(guard, dict)
                    or set(guard) != {"canvas_revision", "worker_id", "specialist_instance_id", "roster_entry_id"}
                    or actor.chat_session_id != "human-lean-intake"
                    or not isinstance(metadata, dict)
                    or metadata.get("planning_origin") != "explicit_lean_intake"
                    or type(guard["canvas_revision"]) is not int or guard["canvas_revision"] < 1
                    or type(guard["worker_id"]) is not int or guard["worker_id"] != worker_id
                    or guard["specialist_instance_id"] != actor.actor_id
                    or not isinstance(guard["roster_entry_id"], str) or not guard["roster_entry_id"]
                    or guard["roster_entry_id"] != metadata.get("roster_entry_id")):
                raise ValueError("Lean membership guard requires the trusted human intake adapter")
        clean = validate_submission({"plan": plan})
        from backend.services.session.task_reference_service import merge_references
        chat_references = merge_references([], chat_references)
        if len(canonical(clean)) > 60000:
            raise ValueError("Task plan is too large")
        clean_source_request = semantics.source_request(source_request, v2=semantics.is_v2(clean))
        execution_context = semantics.compile_context(clean, source=clean_source_request, actor=actor,
            handoff_bundle=handoff_bundle, project_id=self.project_id, specialist_id=actor.actor_id)
        arguments = {
            "plan": clean,
            "unit_layout": unit_layout,
            "worker_id": worker_id,
            "worker_type": worker_type,
            "metadata": metadata or {},
            "chat_references": chat_references,
            "source_request": clean_source_request,
        }
        if execution_context is not None:
            arguments["execution_context"] = execution_context
        if guard is not None:
            arguments["lean_membership_guard"] = guard

        def apply(tx, operation):
            from backend.services.files.task_plan_inputs import validate_new_task_inputs

            if guard is not None:
                # MapCore serializes writes per project. Check membership under
                # that same transaction, before counters, cards or receipts are
                # written, so a concurrent removal/rebind cannot pass intake.
                canvas = self.store._entity(tx.conn, self.project_id, "workspace_view", "canvas")
                roster = ((canvas or {}).get("payload") or {}).get("team_roster") or []
                members = [entry for entry in roster if isinstance(entry, dict)
                           and entry.get("specialist_instance_id") == guard["specialist_instance_id"]
                           and str(entry.get("worker_id")) == str(guard["worker_id"])]
                if (not canvas or canvas["deleted"] or canvas["revision"] != guard["canvas_revision"]
                        or len(members) != 1 or members[0].get("roster_entry_id") != guard["roster_entry_id"]):
                    raise MapCoreConflict("Project Specialist membership changed; refresh before saving the lean plan")
            validate_new_task_inputs(tx, clean["inputs"])
            counter = (
                tx.conn.execute(
                    select(db.task_counters).where(db.task_counters.c.project_id == self.project_id)
                )
                .mappings()
                .first()
            )
            if counter:
                number = counter["next_number"]
                tx.conn.execute(
                    update(db.task_counters)
                    .where(db.task_counters.c.project_id == self.project_id)
                    .values(next_number=number + 1)
                )
            else:
                labels = tx.conn.execute(
                    select(db.entities.c.display_id).where(
                        db.entities.c.project_id == self.project_id,
                        db.entities.c.entity_type.in_(["task", "task_bundle"]),
                    )
                ).scalars()
                number = (
                    max(
                        [
                            0,
                            *(
                                int(label[1:])
                                for label in labels
                                if label.startswith("T") and label[1:].isdigit()
                            ),
                        ]
                    )
                    + 1
                )
                tx.conn.execute(
                    insert(db.task_counters).values(
                        project_id=self.project_id, next_number=number + 1
                    )
                )
            from backend.services.biolab.task_output_layout_service import task_output_dir

            action_id, task_no = "act_" + uuid.uuid4().hex[:16], f"T{number:03d}"
            session_id = "ses_" + fingerprint([self.project_id, actor.actor_id, worker_id])[:24]
            root = task_output_dir(task_no, clean["title"])
            task = {
                "action_id": action_id,
                "task_no": task_no,
                "title": clean["title"],
                "status": "awaiting_confirmation",
                "version": 1,
                "plan_version": 1,
                "delivery_version": 1,
                "execution_session_id": session_id,
                "execution_run_id": None,
                "execution_mode": "tool_loop",
                "specialist_instance_id": actor.actor_id,
                "worker_id": worker_id,
                "worker_type": worker_type,
                "task_root_dir": root,
                "output_dir": root,
                "output_files": [],
                "dependency_baseline_frozen": False,
                "created_at": now(),
                "user_references": deepcopy(chat_references),
            }
            if clean_source_request:
                task["source_request"] = clean_source_request
            if unit_layout:
                from backend.services.session.task_unit_protocol import checked_output_path, publication_policy
                for path in clean["expected_outputs"]:
                    checked_output_path(path)
                task.update(result_layout="task_unit", publication=publication_policy())
            refs = self._write_plan(tx, task, clean, actor=actor, operation=operation, execution_context=execution_context)
            session = self.store._entity(tx.conn, self.project_id, "execution_session", session_id)
            if not session:
                tx.put(
                    "execution_session",
                    session_id,
                    {
                        "session_id": session_id,
                        "worker_id": worker_id,
                        "worker_type": worker_type,
                        "specialist_instance_id": actor.actor_id,
                        "metadata": deepcopy(metadata or {}),
                        "session_protocol": "execution_action_v1",
                    },
                    expected_revision=0,
                    actor=actor,
                    event_type="planning.session_bound",
                    operation_id=operation,
                    idempotency_key=operation + ":session",
                    owner_id=actor.actor_id,
                )
            self._put_task(tx, None, task, actor=actor, operation=operation, event="task.created")
            sync_links(tx, task, refs, initial=False, actor=actor, operation_id=operation)
            self._publish_outputs(tx, task, clean, actor=actor, operation=operation)
            return {
                "ok": True,
                "plan_submission_result": True,
                "status": "saved",
                "action_id": action_id,
                "task_no": task_no,
                "version": 1,
                "title": clean["title"],
                "output_dir": root,
                "execution_session_id": session_id,
                "action_status": "awaiting_confirmation",
                "execution_started_by_submission": False,
                "authority": "mapcore",
                "message": "Plan saved in HiRes for human confirmation. No execution or file creation occurred.",
            }

        return self._command("create", request_id, actor, arguments, apply)

    def chat_context(
        self, action_id, *, specialist_instance_id="", operation="modify", expected_version=None
    ):
        if operation not in {"modify", "regenerate"}:
            raise ValueError("Unsupported planning operation")
        state, action = self.current(action_id)
        if specialist_instance_id and state["specialist_instance_id"] != specialist_instance_id:
            raise ValueError("Ask the Specialist assigned to this task to modify it")
        self._editable(action, operation)
        if expected_version is not None and action["version"] != int(expected_version):
            raise MapCoreConflict("Task changed; reload the current plan")
        draft = None
        if state.get("planning_run_id"):
            draft, review = self.read_proposal(action_id, state["planning_run_id"])
            draft = draft["proposal"] if review["can_apply"] else None
        session = self.store.get_entity(self.project_id, "execution_session", state["session_id"])
        metadata = ((session or {}).get("payload") or {}).get("metadata") or {}
        from backend.services.shared.plan_context import execution_plan_view
        context_plan = execution_plan_view(state["plan"])
        if draft and draft.get("changes"):
            draft = {k: deepcopy(draft[k]) for k in ("change_summary", "execution_strategy", "changes", "publication") if k in draft}
        return {
            "action_id": action_id,
            "task_no": state["task_no"],
            "title": action["title"],
            "expected_action_version": action["version"],
            "operation": operation,
            "plan": context_plan,
            "user_references": deepcopy(action.get("user_references", [])),
            "publication": deepcopy(action.get("publication") or {}),
            "task_status": action["status"],
            "current_outputs": action.get("output_files", [])[:60],
            "last_result": str(action.get("summary") or "")[:2000],
            "pending_proposal": draft,
            "proposal_id": state.get("planning_run_id"),
            "has_executed": bool(action.get("dependency_baseline_frozen") or action.get("execution_run_id") or action.get("prior_execution_run_id")),
            "task_unit_root": state["root_dir"],
            "path_rules": {
                "inputs": "Existing project-relative paths or artifact:// IDs. Never strip the Task Unit prefix.",
                "outputs": "Names relative to publication.directory, e.g. tables/summary.csv; never runs/ or revisions/.",
                "changes": "Submit a compact proposal.plan for this round only. Existing results are not the current Plan's output checklist.",
            },
            "worker": {
                **{k: state[k] for k in ("worker_id", "worker_type", "specialist_instance_id")},
                "worker_name": metadata.get("worker_name") or state["worker_type"],
                "roster_entry_id": metadata.get("roster_entry_id"),
            },
        }

    def _draft(self, conn, action_id, proposal_id):
        row = self.store._entity(
            conn, self.project_id, "task_proposal", action_id + ":" + proposal_id
        )
        if not row or row["deleted"] or row["payload"].get("action_id") != action_id:
            raise ValueError("Task planning draft not found")
        return row

    @staticmethod
    def _base(state, action, draft):
        from backend.services.specialist.task_planning_service import _assert_base

        _assert_base(state, action, draft)

    def _validate_change(self, clean, state, action, operation):
        """Validate/normalize without writes, including before a paused Run exits."""
        clean = deepcopy(clean)
        if isinstance(clean.get("plan"), dict):
            clean["plan"] = semantics.preserve_plan_fields(clean["plan"], state["plan"])
        delta = "changes" in clean
        scoped = "plan" in clean and "change_summary" not in clean and not delta
        from backend.services.specialist.task_planning_service import validate_proposal
        if scoped:
            from backend.services.session.task_unit_protocol import assemble_scope
            assembled = assemble_scope(clean)
        elif delta:
            from backend.services.session.task_unit_protocol import assemble
            previous = deepcopy(state["plan"])
            prefix = action["output_dir"].rstrip("/") + "/"
            previous["expected_outputs"] = [p[len(prefix):] for p in self._output_paths(previous, action["output_dir"])]
            assembled = assemble(clean, previous)
        else:
            assembled = clean
        assembled = deepcopy(assembled)
        assembled["plan"] = semantics.preserve_plan_fields(assembled["plan"], state["plan"])
        validated = validate_proposal(assembled, action, operation)
        # The legacy proposal validator intentionally only knows v1 fields.
        # Restore already schema-checked optional v2 fields at the MapCore edge.
        for field in ("execution_semantics", "evidence_sources"):
            if field in assembled["plan"]:
                validated["plan"][field] = deepcopy(assembled["plan"][field])
        if delta or scoped:
            validated["publication"] = assembled["publication"]
            if delta:
                validated["changes"] = assembled["changes"]
            if scoped:
                validated["scope_kind"] = "current_work"
        # Old cards may supply their own fully-qualified output paths.
        # Convert only paths within the current delivery to relative names;
        # never let a draft target another task's output directory.
        current_root = action["output_dir"].rstrip("/") + "/"
        validated["plan"]["expected_outputs"] = [
            p[len(current_root) :]
            for p in self._output_paths(validated["plan"], action["output_dir"])
        ]
        return validated

    def save_plan(self, action_id, **arguments):
        """Save a requested edit straight to the current Plan, without executing.

        The proposal record is retained as change history, not a second approval
        gate. Validation, version fencing, plan, links and receipt commit together.
        """
        # The paused contract stays immutable. Validate before requesting its
        # release; wait outside SQL so Runtime can acknowledge process exit.
        operation = arguments.get("operation", "modify")
        if arguments["actor"].kind not in {"human", "specialist"} or operation not in {"modify", "regenerate"}:
            raise ValueError("A bound Specialist or human must save a supported plan operation")
        with self.store.read_snapshot() as conn:
            row = self._record(conn, action_id)
            state, action = self._view(conn, row)
            if action.get("runtime_active") and action["status"] in {"paused", "stopping"}:
                self._owner(row, arguments["actor"])
                if action["version"] != int(arguments["expected_version"]):
                    raise MapCoreConflict("Task changed; reload before saving")
                if arguments.get("check_proposal_pointer") and state.get("planning_run_id") != arguments.get("expected_proposal_id"):
                    raise MapCoreConflict("The planning draft changed; reload before saving")
                proposal = arguments.get("proposal")
                if not isinstance(proposal, dict):
                    raise ValueError("Submit a structured Task Plan")
                if operation == "regenerate":
                    raise ValueError("Regenerate planning is only available before execution")
                if "changes" not in proposal and "change_summary" in proposal:
                    proposal = {**proposal, "plan": validate_submission({"plan": proposal.get("plan")})}
                checked = self._validate_change(proposal, state, action, operation)
                semantics.compile_context(checked["plan"], source=(arguments.get("source_request")
                    if arguments.get("source_request") is not None else row["payload"].get("source_request", "")),
                    actor=arguments["actor"], previous=state.get("execution_context"),
                    handoff_bundle=arguments.get("handoff_bundle"), project_id=self.project_id,
                    specialist_id=row["owner_id"])
                from backend.services.session.task_reference_service import merge_references
                merge_references(action.get("user_references", []), arguments.get("chat_references"))
        if action.get("runtime_active") and action["status"] in {"paused", "stopping"}:
            from .execution_commands import ExecutionCommands
            ExecutionCommands(self.store, self.project_id).release_for_plan(
                action_id, action["execution_run_id"], actor=arguments["actor"],
                expected_version=action["version"], request_id=arguments["request_id"],
            )
        return self.submit_proposal(action_id, **arguments, apply_immediately=True)

    def add_user_reference(self, action_id, *, actor, expected_version, reference, request_id):
        """Bind one human-uploaded file to an unstarted Task Plan.

        User references are task metadata, not model-authored code provenance.
        They survive later plan revisions and are passed to the Runtime separately.
        """
        if actor.kind != "human":
            raise ValueError("Only the human task control may attach a reference")
        if not isinstance(reference, dict):
            raise ValueError("Reference descriptor is required")
        pasted_text = str(reference.get("text") or "").strip()
        if pasted_text:
            if len(pasted_text) > 30_000:
                raise ValueError("Pasted reference text is longer than 30000 characters")
            normalized = {
                "reference_id": str(reference.get("reference_id") or "").strip(),
                "source": "pasted_text",
                "name": str(reference.get("name") or "Pasted reference").strip()[:160],
                "kind": "text",
                "text": pasted_text,
            }
            if not normalized["reference_id"]:
                raise ValueError("Pasted reference identity is required")
        else:
            normalized = {
                key: deepcopy(reference.get(key))
                for key in (
                    "attachment_id", "name", "original_name", "path", "mounted_path",
                    "kind", "mime_type", "size_bytes", "sha256",
                )
                if reference.get(key) not in (None, "")
            }
            if not normalized.get("attachment_id") or not normalized.get("path") or not normalized.get("mounted_path"):
                raise ValueError("Reference descriptor is incomplete")
            normalized["reference_id"] = normalized["attachment_id"]
            normalized["source"] = "upload"

        def apply(tx, operation):
            row = self._record(tx.conn, action_id)
            state, action = self._view(tx.conn, row)
            if action["version"] != int(expected_version):
                raise MapCoreConflict("Task changed; refresh before attaching the reference")
            if action.get("status") != "awaiting_confirmation" or action.get("runtime_active"):
                raise ValueError("References can only be attached before selecting Run")
            existing = [
                deepcopy(item) for item in row["payload"].get("user_references", [])
                if isinstance(item, dict)
            ]
            existing = [
                item for item in existing
                if item.get("reference_id", item.get("attachment_id")) != normalized["reference_id"]
                and (not normalized.get("path") or item.get("path") != normalized.get("path"))
            ]
            references = [*existing, normalized]
            if len(references) > 20:
                raise ValueError("A task can have at most 20 user reference files")
            task = {
                **row["payload"],
                "user_references": references,
                "version": action["version"] + 1,
                "updated_at": now(),
            }
            self._put_task(
                tx, row, task, actor=actor, operation=operation,
                event="task.reference_attached", intent=normalized.get("name", ""),
            )
            return {
                "ok": True,
                "action_id": action_id,
                "task_no": state["task_no"],
                "version": task["version"],
                "reference": normalized,
                "user_references": references,
            }

        return self._command(
            "attach_reference", request_id, actor,
            {"action_id": action_id, "expected": expected_version, "reference": normalized},
            apply,
        )

    def submit_proposal(
        self,
        action_id,
        *,
        actor,
        expected_version,
        proposal,
        request_id,
        operation="modify",
        request_text="",
        chat_run_id="",
        check_proposal_pointer=False,
        expected_proposal_id=None,
        apply_immediately=False,
        chat_references=None,
        source_request=None,
        handoff_bundle=None,
    ):
        if actor.kind not in {"specialist", "human"} or operation not in {"modify", "regenerate"}:
            raise ValueError("A bound Specialist or human must submit a supported planning operation")
        if not isinstance(proposal, dict):
            raise ValueError("Submit change_summary, execution_strategy and the complete plan")
        delta = "changes" in proposal
        scoped = "plan" in proposal and "change_summary" not in proposal and not delta
        clean = deepcopy(proposal) if delta or scoped else {**proposal, "plan": validate_submission({"plan": proposal.get("plan")})}
        from backend.services.session.task_reference_service import merge_references
        chat_references = merge_references([], chat_references)
        # Only the server's originating message, never the model's rewritten
        # request/change_summary, may replace the wording frozen by the next Run.
        prior_state, _ = self.current(action_id)
        v2 = semantics.is_v2(clean.get("plan")) or semantics.is_v2(prior_state["plan"])
        clean_source_request = semantics.source_request(source_request, v2=v2)

        def apply(tx, operation_id):
            row = self._record(tx.conn, action_id)
            self._owner(row, actor)
            state, action = self._view(tx.conn, row)
            self._editable(action, operation)
            if check_proposal_pointer and state.get("planning_run_id") != expected_proposal_id:
                raise MapCoreConflict("The planning draft changed; reload before saving")
            if action["version"] != int(expected_version):
                raise MapCoreConflict("Task changed; reload before proposing")
            validated = self._validate_change(clean, state, action, operation)
            execution_context = semantics.compile_context(validated["plan"],
                source=(clean_source_request if source_request is not None else row["payload"].get("source_request", "")),
                actor=actor, previous=state.get("execution_context"), handoff_bundle=handoff_bundle,
                project_id=self.project_id, specialist_id=row["owner_id"])
            user_references = merge_references(row["payload"].get("user_references", []), chat_references)
            previous_id = state.get("planning_run_id")
            if previous_id:
                previous = self._draft(tx.conn, action_id, previous_id)
                if previous["payload"]["status"] == "ready":
                    tx.put(
                        "task_proposal",
                        previous["entity_id"],
                        {**previous["payload"], "status": "superseded"},
                        expected_revision=previous["revision"],
                        actor=actor,
                        event_type="task.proposal_superseded",
                        operation_id=operation_id,
                        idempotency_key=operation_id + ":supersede",
                        owner_id=row["owner_id"],
                    )
            from backend.services.files.task_revision_service import plan_diff

            proposal_id = "proposal_" + uuid.uuid4().hex
            draft = {
                "source": "human_edit" if actor.kind == "human" else "specialist_chat",
                "run_id": proposal_id,
                "action_id": action_id,
                "task_no": state["task_no"],
                "status": "ready",
                "operation": operation,
                "action_version": action["version"],
                "plan_version": state["plan_version"],
                "plan_hash": state["plan_hash"],
                "execution_run_id": action.get("execution_run_id"),
                "request": request_text[:12000],
                "proposal": validated,
                "base_plan": state["plan"],
                "base_output_dir": action["output_dir"],
                "chat_run_id": chat_run_id,
                "actor_id": actor.actor_id,
                "created_at": now(),
                "plan_diff": plan_diff(
                    state["plan"],
                    validated["plan"],
                    root_dir=state["root_dir"],
                    before_output_dir=action["output_dir"],
                    scope_only=scoped,
                ),
                "user_references": user_references,
                **({"source_request": clean_source_request} if clean_source_request else {}),
            }
            if execution_context is not None:
                draft["execution_context"] = execution_context
            tx.put(
                "task_proposal",
                action_id + ":" + proposal_id,
                draft,
                expected_revision=0,
                actor=actor,
                event_type="task.proposal_saved",
                operation_id=operation_id,
                idempotency_key=operation_id + ":draft",
                owner_id=row["owner_id"],
                intent=validated["change_summary"],
                related_task_ids=[action_id],
            )
            # Pointer update is part of this same transaction. It does not edit
            # the approved plan, increment its action version or imply a run.
            task = {**row["payload"], "planning_run_id": proposal_id}
            tx.put(
                "task",
                action_id,
                task,
                expected_revision=row["revision"],
                actor=actor,
                event_type="task.draft_linked",
                operation_id=operation_id,
                idempotency_key=operation_id + ":pointer",
                owner_id=row["owner_id"],
                display_id=row["display_id"],
            )
            if apply_immediately:
                saved = self._apply_proposal(tx, operation_id, action_id, proposal_id, actor)
                return {**saved, "status": "plan_saved", "plan_updated": True,
                        "task_no": state["task_no"], "title": validated["plan"]["title"],
                        "message": "Task Plan updated. Review it on the task card and select Run when ready. Existing results are unchanged; execution has not started."}
            return {
                "ok": True,
                "status": "proposal_ready",
                "action_id": action_id,
                "task_no": state["task_no"],
                "planning_run_id": proposal_id,
                "message": "Change proposal saved. Original plan and results are unchanged; nothing ran.",
            }

        return self._command(
            "save_plan" if apply_immediately else "propose",
            request_id,
            actor,
            {
                "action_id": action_id,
                "expected": expected_version,
                "proposal": clean,
                "operation": operation,
                "request": request_text,
                "chat_run_id": chat_run_id,
                "check_proposal_pointer": check_proposal_pointer,
                "expected_proposal_id": expected_proposal_id,
                "chat_references": chat_references,
                "source_request": clean_source_request,
                **({"handoff_bundle": handoff_bundle} if handoff_bundle is not None else {}),
            },
            apply,
        )

    def read_proposal(self, action_id, proposal_id):
        with self.store.engine.connect() as conn:
            self._live(conn)
            draft = deepcopy(self._draft(conn, action_id, proposal_id)["payload"])
            status, error = draft["status"], ""
            can_apply = False
            if status == "ready":
                try:
                    state, action = self._view(conn, self._record(conn, action_id))
                    self._base(state, action, draft)
                    self._editable(action, draft["operation"])
                    can_apply = True
                except (ValueError, MapCoreConflict) as exc:
                    status, error = "stale", str(exc)
            return draft, {
                "run_id": proposal_id,
                "status": "completed" if draft["status"] in {"ready", "applied"} else "aborted",
                "proposal_status": status,
                "can_apply": can_apply,
                "proposal_error": error,
            }

    def discard(self, action_id, proposal_id, *, actor, request_id):
        if actor.kind != "human":
            raise ValueError("Only the human task control may discard this proposal")

        def apply(tx, operation):
            self._record(tx.conn, action_id)
            row = self._draft(tx.conn, action_id, proposal_id)
            if row["payload"]["status"] == "applied":
                raise ValueError("An adopted proposal cannot be discarded as an unadopted draft")
            tx.put(
                "task_proposal",
                row["entity_id"],
                {**row["payload"], "status": "discarded"},
                expected_revision=row["revision"],
                actor=actor,
                event_type="task.proposal_discarded",
                operation_id=operation,
                idempotency_key=operation + ":discard",
                owner_id=row["owner_id"],
                related_task_ids=[action_id],
            )
            return {
                "ok": True,
                "action_id": action_id,
                "planning_run_id": proposal_id,
                "status": "discarded",
            }

        return self._command(
            "discard",
            request_id,
            actor,
            {"action_id": action_id, "proposal_id": proposal_id},
            apply,
        )

    def _apply_proposal(self, tx, operation, action_id, proposal_id, actor):
        """Apply validated planning metadata only; Run is still human-authorized."""
        row = self._record(tx.conn, action_id)
        state, action = self._view(tx.conn, row)
        draft_row = self._draft(tx.conn, action_id, proposal_id)
        draft = draft_row["payload"]
        if draft["status"] != "ready":
            raise ValueError("This proposal is no longer ready for adoption")
        self._base(state, action, draft)
        self._editable(action, draft["operation"], adopting=True)
        plan = deepcopy(draft["proposal"]["plan"])
        before_content = {k: v for k, v in state["plan"].items() if k != "execution_intent"}
        after_content = {k: v for k, v in plan.items() if k != "execution_intent"}
        changed = bundles.plan_content_hash(
            before_content, output_dir=action["output_dir"], root_dir=state["root_dir"]
        ) != bundles.plan_content_hash(after_content)
        changed = changed or any(before_content.get(k) != after_content.get(k)
                                 for k in ("execution_semantics", "evidence_sources"))
        if "execution_context" in draft:
            changed = changed or draft["execution_context"] != state.get("execution_context")
        if "publication" in draft["proposal"]:
            changed = changed or draft["proposal"]["publication"] != action.get("publication")
        if "user_references" in draft:
            changed = changed or draft["user_references"] != row["payload"].get("user_references", [])
        if "source_request" in draft:
            changed = changed or draft["source_request"] != row["payload"].get("source_request")
        edition = state["delivery_version"] + int(action["status"] in {"completed", "failed", "needs_attention"} and changed)
        # Result folders are not moved or overwritten by adopting a plan.
        unit_layout = "publication" in draft["proposal"] or action.get("result_layout") == "task_unit"
        policy = draft["proposal"].get("publication") or {"directory": "", "replace": [], "remove": []}
        output_dir = (state["root_dir"] + ("/" + policy["directory"] if policy["directory"] else "")) if unit_layout else (
            f"{state['root_dir']}/revisions/v{edition}"
            if edition != state["delivery_version"]
            else action["output_dir"]
        )
        task = {
            k: deepcopy(v) for k, v in row["payload"].items() if k not in bundles.PLAN_FIELDS
        }
        if "user_references" in draft:
            task["user_references"] = deepcopy(draft["user_references"])
        if "source_request" in draft:
            task["source_request"] = draft["source_request"]
        # No stale authorization/result may leak into the new awaiting plan.
        # Immutable map entity versions and execution contracts retain it.
        for key in (
            "confirmation",
            "action_hash",
            "dispatch_id",
            "started_at",
            "finished_at",
            "pause_state",
            "pause_requested_at",
            "runtime_slot_id",
            "actual_output_refs",
            "summary",
            "result_review",
            "error",
            "failure_kind",
            "resume_recommended_step",
            "checkpoint_ref",
            "contract_ref",
            "result_digest",
            "acceptance_check",
            "output_validation_warnings",
            "attempt_no",
            "tool_call_count",
            "control_version",
            "pause_token",
            "pause_requested",
            "paused_at",
        ):
            task.pop(key, None)
        task.update(
            action_id=action_id,
            task_no=state["task_no"],
            title=plan["title"],
            specialist_instance_id=row["owner_id"],
            execution_session_id=state["session_id"],
            task_root_dir=state["root_dir"],
            output_dir=output_dir,
            status="awaiting_confirmation",
            runtime_active=False,
            execution_status="not_started",
            result_status="not_reviewed",
            version=action["version"] + 1,
            plan_version=state["plan_version"] + int(changed),
            delivery_version=edition,
            planning_run_id=proposal_id,
            updated_at=now(),
        )
        if unit_layout:
            task.update(result_layout="task_unit", publication=deepcopy(policy))
            task.setdefault("current_result_files", deepcopy(action.get("output_files") or action.get("last_completed", {}).get("output_files", [])))
        if action["status"] != "awaiting_confirmation":
            task["prior_execution_run_id"] = action.get("execution_run_id")
            task["execution_run_id"] = None
            task["output_files"] = []
            if action["status"] == "completed":
                task["last_completed"] = {
                    "execution_run_id": action.get("execution_run_id"),
                    "output_dir": action["output_dir"],
                    "output_files": action.get("output_files", []),
                    "delivery_version": state["delivery_version"],
                    "plan_ref": action.get("plan_ref"),
                    "task_revision": row["revision"],
                    "summary": action.get("summary", ""),
                    "result_digest": deepcopy(action.get("result_digest")),
                }
        refs = self._write_plan(tx, task, plan, actor=actor, operation=operation,
                               execution_context=draft.get("execution_context"))
        self._put_task(
            tx,
            row,
            task,
            actor=actor,
            operation=operation,
            event="task.plan_updated",
            intent=draft["proposal"]["change_summary"],
        )
        sync_links(tx, task, refs, initial=False, actor=actor, operation_id=operation)
        self._publish_outputs(tx, task, plan, actor=actor, operation=operation)
        tx.put(
            "task_proposal",
            draft_row["entity_id"],
            {
                **draft,
                "status": "applied",
                "applied_action_version": task["version"],
                "applied_execution_run_id": task.get("execution_run_id"),
                "applied_at": now(),
            },
            expected_revision=draft_row["revision"],
            actor=actor,
            event_type="task.proposal_adopted",
            operation_id=operation,
            idempotency_key=operation + ":adopt",
            owner_id=row["owner_id"],
            related_task_ids=[action_id],
        )
        return {
            "ok": True,
            "action_id": action_id,
            "version": task["version"],
            "plan_version": task["plan_version"],
            "delivery_version": task["delivery_version"],
            "plan_ref": task["plan_ref"],
            "status": "awaiting_confirmation",
            "planning_run_id": proposal_id,
            "execution_started": False,
        }

    def adopt(self, action_id, proposal_id, *, actor, request_id):
        """Compatibility command for a previously saved, unapplied proposal."""
        if actor.kind != "human":
            raise ValueError("Only the human task control may adopt a plan")
        return self._command(
            "adopt", request_id, actor, {"action_id": action_id, "proposal_id": proposal_id},
            lambda tx, operation: self._apply_proposal(tx, operation, action_id, proposal_id, actor),
        )

    def session_view(self, session_id, *, selected_action_id="", selected_only=False, receipt_cursor=None):
        with self.store.read_snapshot() as conn:
            self._live(conn)
            session = self.store._entity(conn, self.project_id, "execution_session", session_id)
            if not session:
                raise ValueError("Execution Session not found")
            if selected_only and not selected_action_id:
                raise ValueError("A selected task is required")
            e = db.entities.c
            in_session = (
                e.project_id == self.project_id, e.entity_type == "task", e.deleted.is_(False),
                e.payload["execution_session_id"].as_string() == session_id,
            )
            query = select(db.entities).where(*in_session).order_by(e.display_id)
            if selected_only:
                # Never deserialize the other tasks' plans to inspect one card. The
                # EXISTS check also saves a lifecycle query on single-card sessions.
                siblings = select(e.entity_id).where(
                    *in_session, e.entity_id != selected_action_id
                ).correlate(None).exists()
                query = query.add_columns(siblings.label("has_siblings")).where(e.entity_id == selected_action_id)
            selection = conn.execute(query).mappings().all()
            if selected_only and not selection:
                raise ValueError("Selected task is not in this execution session")
            # For one card the existing primary-key path needs no batch projection.
            cards = None if len(selection) <= 1 else CardSnapshot.load(
                conn, self.project_id, {row["entity_id"]: row for row in selection}
            )
            details = [self._view(conn, row, cards=cards)[1] for row in selection]
            attach_session_history(conn, self.project_id, details,
                                   receipt_cursor=receipt_cursor if selected_only else None)
            for action in details:
                if isinstance(action.get("result_digest"), dict):
                    action["result_digest"].setdefault(
                        "direct_answer", action["result_digest"].get("conclusion", "")
                    )
            actions = (session_lifecycle(conn, self.project_id, session_id)
                       if selected_only and selection[0]["has_siblings"] else details)
            selected = next(
                (a for a in details if a["action_id"] == selected_action_id),
                details[-1] if details else None,
            )
            slots = (
                conn.execute(
                    select(
                        db.dispatches.c.run_id,
                        db.dispatches.c.action_id,
                        db.dispatches.c.status,
                        db.dispatches.c.slot_units,
                    ).where(
                        db.dispatches.c.project_id == self.project_id,
                        db.dispatches.c.action_id.in_(select(e.entity_id).where(*in_session)),
                        db.dispatches.c.status.in_(
                            ["claimed", "running", "paused", "stopping", "unknown"]
                        ),
                    )
                )
                .mappings()
                .all()
            )
            return public_data(
                {
                    **session["payload"],
                    # Session lifecycle is a read projection of its live tasks,
                    # not the historical idle value saved at session creation.
                    # Do not let a selected completed task hide another live Run.
                    "status": next(
                        (status for status in ("running", "stopping", "reviewing", "paused")
                         if any(a.get("status") == status for a in actions)),
                        "running" if any(a.get("runtime_active") for a in actions)
                        else "queued" if any(a.get("status") in {"confirmed", "queued", "queued_resources"} for a in actions)
                        else "idle",
                    ),
                    # Focused GETs send this card only once. Session state and capacity
                    # still reflect all siblings. The legacy envelope stays unchanged.
                    "actions": [] if selected_only else actions,
                    **({"selected_action_id": selected_action_id, "focused": True} if selected_only else {}),
                    "current_action": selected,
                    "active_action_ids": [
                        a["action_id"]
                        for a in actions
                        if a["status"] in bundles.BUSY or a.get("runtime_active")
                    ],
                    "authority": "mapcore",
                    "projection": (
                        "execution"
                        if any(a.get("execution_run_id") for a in actions)
                        else "planning"
                    ),
                    "runtime_slots": [dict(s) for s in slots],
                    "trace_hint": "Tool Call history is paged by action_id and execution_run_id; earlier runs are retained.",
                    "execution_controls_available": True,
                }
            )
