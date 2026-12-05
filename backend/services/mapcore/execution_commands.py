"""HiRes execution lifecycle. No Docker, network, file I/O or model call in a transaction.

The Runtime adapter supplies private claims and verified process acknowledgements.
Neither a model tool nor the UI may fabricate these. Confirmation, process exit,
evidence review and human aim acceptance are four different facts.
"""

from __future__ import annotations

import hmac
import json
import uuid
from copy import deepcopy
from dataclasses import replace

from sqlalchemy import func, insert, select, update

from . import schema as db
from . import execution_semantics as semantics
from .events import Actor
from .file_leases import assert_files_idle, contract_paths
from .planning_dependencies import relative_path, resolve_inputs
from .query import public_data
from .store import (
    HiResTransaction,
    MapCoreConflict,
    canonical,
    fingerprint,
    identity,
    now,
    scrub_nul,
)
from .task_commands import TaskCommands

TERMINAL = {"completed", "needs_attention", "failed", "interrupted", "cancelled"}
HELD = {"claimed", "running", "paused", "stopping", "unknown"}


class ExecutionStartError(ValueError):
    """Actionable, public-safe start validation; not an invalid map query."""


class ExecutionCommands:
    def __init__(self, store, project_id):
        self.store, self.project_id = store, project_id
        self.tasks = TaskCommands(store, project_id)

    def _command(self, kind, actor, request_id, args, handler):
        return self.tasks._command(
            "execution." + kind, request_id, actor, args, handler, _allow_system=True
        )

    @staticmethod
    def _human(actor):
        if actor.kind != "human":
            raise ValueError("Execution approval/control requires the human adapter")

    def _dispatch(self, conn, run_id):
        return (
            conn.execute(
                select(db.dispatches).where(
                    db.dispatches.c.project_id == self.project_id, db.dispatches.c.run_id == run_id
                )
            )
            .mappings()
            .first()
        )

    def _run(self, conn, action_id, run_id):
        task = self.tasks._record(conn, action_id)
        if task["payload"].get("execution_run_id") != run_id:
            raise MapCoreConflict("Stale execution callback; this task has a different current run")
        row = self.store._entity(conn, self.project_id, "execution_run", action_id + ":" + run_id)
        if not row or row["deleted"]:
            raise ValueError("Execution run not found")
        return task, row

    def _runtime(self, conn, action_id, run_id, owner, token):
        identity(owner, "Runtime owner")
        if not isinstance(token, str) or len(token) < 32 or len(token) > 256:
            raise ValueError("A private Runtime claim is required")
        task, row = self._run(conn, action_id, run_id)
        dispatch = self._dispatch(conn, run_id)
        if (
            not dispatch
            or dispatch["runtime_owner"] != owner
            or not hmac.compare_digest(dispatch["claim_digest"], fingerprint(token))
        ):
            raise MapCoreConflict("Runtime claim does not own this execution")
        if dispatch["status"] not in HELD:
            raise MapCoreConflict("Runtime claim is no longer active")
        return task, row, dispatch

    def _dispatch_update(self, tx, run_id, **fields):
        tx.conn.execute(
            update(db.dispatches)
            .where(db.dispatches.c.project_id == self.project_id, db.dispatches.c.run_id == run_id)
            .values(**fields, updated_at=now())
        )

    def _save(self, tx, task_row, run_row, run, *, actor, operation, event="task.status_changed"):
        action_id, run_id = run["action_id"], run["execution_run_id"]
        actor = replace(actor, execution_run_id=run_id)
        fields = (
            "status",
            "execution_run_id",
            "output_dir",
            "execution_status",
            "result_status",
            "publication_status",
            "publication_error",
            "publication_retry_at",
            "runtime_active",
            "pause_state",
            "pause_token",
            "pause_requested",
            "control_version",
            "summary",
            "error",
            "output_files",
            "output_validation_warnings",
            "result_digest",
            "acceptance_check",
            "started_at",
            "finished_at",
            "dispatch_id",
            "checkpoint_ref",
            "tool_call_count",
            "contract_ref",
            "attempt_no",
            "paused_at",
            "cancel_requested",
        )
        task = {
            **task_row["payload"],
            **{k: deepcopy(run[k]) for k in fields if k in run},
            "updated_at": now(),
        }
        if isinstance(task.get("acceptance_check"), dict):
            task["acceptance_check"] = {k: task["acceptance_check"].get(k) for k in ("status", "detail")}
        if task.get("result_layout") == "task_unit":
            task["output_dir"] = run.get("result_output_dir") or task_row["payload"]["output_dir"]
            task["working_output_dir"] = run.get("working_output_dir") or run["output_dir"]
            task["output_files"] = task.get("current_result_files", [])
        if run.get("status") == "completed":
            task["last_completed"] = {
                "execution_run_id": run_id, "plan_ref": deepcopy(run.get("plan_ref")),
                "delivery_version": run.get("delivery_version"), "output_dir": run.get("output_dir"),
                "output_files": deepcopy(run.get("output_files", [])),
                "summary": run.get("summary", ""), "result_digest": deepcopy(run.get("result_digest")),
            }
        # The historical run and current-card projection commit together.
        tx.put(
            "execution_run",
            action_id + ":" + run_id,
            run,
            expected_revision=(run_row or {}).get("revision", 0),
            actor=actor,
            event_type="execution.recorded",
            operation_id=operation,
            idempotency_key=operation + ":run",
            owner_id=task_row["owner_id"],
        )
        self.tasks._put_task(tx, task_row, task, actor=actor, operation=operation, event=event)
        return {
            "ok": True,
            "action_id": action_id,
            "execution_run_id": run_id,
            "status": run["status"],
            "control_version": run.get("control_version", 0),
            "pause_state": run.get("pause_state", ""),
            "runtime_active": run.get("runtime_active", False),
        }

    def _snapshot(self, conn, task_row, *, execution_profile=None, delivery_checks=None,
                  analysis_selection_policy=None, source_fast_options=None):
        state, action = self.tasks._view(conn, task_row)
        if action["status"] != "awaiting_confirmation" or action.get("runtime_active"):
            raise ExecutionStartError("Only an inactive awaiting-confirmation plan can start. Refresh the task's current state.")
        if not action.get("plan_ref"):
            raise ExecutionStartError("Adopt the imported plan into HiRes before starting a new execution")
        tx = HiResTransaction(self.store, conn, self.project_id)
        refs, unresolved = resolve_inputs(tx, action["action_id"], state["plan"]["inputs"], expand_directories=True)
        blocked = []
        project_root = self.store._project(conn, self.project_id)["source_path"]
        for item in unresolved:
            path = relative_path(item["input"], project_root)
            if str(item["input"]).startswith("artifact://") or (path or "").startswith("outputs/"):
                blocked.append(item["input"] + ": " + item["reason"])
        if blocked:
            raise ExecutionStartError("Cannot start: resolve unavailable or ambiguous task input before confirmation:\n"
                                      + "\n".join(blocked))
        pinned = []
        for ref in refs:
            if not ref.get("artifact_id"):
                raise ExecutionStartError("Task input folder has no verified artifacts; inspect its contents first: "
                                          + str(ref.get("path") or ""))
            artifact = self.store._entity(
                conn, self.project_id, "artifact", ref.get("artifact_id") or ""
            )
            if (
                not artifact
                or artifact["deleted"]
                or artifact["payload"].get("availability") != "available"
                or artifact["payload"].get("archived")
                or artifact["payload"].get("staged")
                or (artifact["payload"].get("verified_stamp") or {}).get("directory")
            ):
                raise ExecutionStartError(
                    "Task inputs require verified artifact identities; this input has no published result yet: "
                    + str(ref.get("declared_input") or ref.get("path") or "")
                )
            pinned.append({**ref, "artifact_revision": artifact["revision"]})
        edition = state["delivery_version"]
        rows = conn.execute(
            select(db.entities.c.payload).where(
                db.entities.c.project_id == self.project_id,
                db.entities.c.entity_type == "execution_run",
                db.entities.c.payload["action_id"].as_string() == action["action_id"],
            )
        ).scalars()
        attempt = 1 + max(
            [
                0,
                *(
                    int(r.get("attempt_no") or 1)
                    for r in rows
                    if int(r.get("delivery_version") or 1) == edition
                ),
            ]
        )
        base = state["root_dir"] + (f"/revisions/v{edition}" if edition > 1 else "")
        output_dir = base if attempt == 1 else f"{base}/runs/{attempt:03d}"
        publication = None
        if action.get("result_layout") == "task_unit":
            from backend.services.files.task_unit_publication import preview_publication
            publication = preview_publication(self.store, conn, self.project_id, action, state["plan"])
            output_dir = f"{state['root_dir']}/.work/p{state['plan_version']}/a{attempt}"
        plan = deepcopy(state["plan"])
        from backend.services.session.task_reference_service import reference_snapshot
        try:
            user_references = reference_snapshot(action.get("user_references", []))
        except ValueError as exc:
            raise ExecutionStartError("Cannot start: resolve Task Reference: " + str(exc)) from exc
        resolved_paths = {r["declared_input"]: r.get("input_directory") or r["path"]
                          for r in refs if r.get("declared_input")}
        plan["inputs"] = [resolved_paths.get(value, value) for value in plan["inputs"]]
        old_root = action["output_dir"].rstrip("/") + "/"
        plan["expected_outputs"] = [
            p[len(old_root) :] for p in self.tasks._output_paths(plan, action["output_dir"])
        ]
        checkpoint_ref = None
        inherited_contract = None
        source_contract = None
        if action.get("execution_intent") == "resume":
            source = self.store._entity(
                conn,
                self.project_id,
                "execution_run",
                action["action_id"] + ":" + str(action.get("base_execution_run_id") or ""),
            )
            if (
                not source
                or source["payload"].get("runtime_active")
                or not source["payload"].get("checkpoint_ref")
            ):
                raise ExecutionStartError(
                    "Continuation requires an inactive source run and a durable checkpoint"
                )
            checkpoint_ref = source["payload"]["checkpoint_ref"]
            from .run_presentation import frozen_plan
            source_contract = frozen_plan(self.store, conn, self.project_id, source["payload"])
            if source["payload"].get("plan_ref") == action["plan_ref"]:
                inherited_contract = source_contract
        context = state.get("execution_context")
        if semantics.is_v2(plan) and context is None:
            raise ExecutionStartError("V2 Plan has no bound server execution context; save a validated Plan first")
        if context is not None:
            context = semantics.validate_context(context)
            if context["semantics"] != plan.get("execution_semantics"):
                raise ExecutionStartError("Execution semantics differ from the saved server context")
        snapshot = {
            "action_id": action["action_id"],
            "action_version": action["version"],
            "task_no": action["task_no"],
            "specialist_instance_id": action["specialist_instance_id"],
            "execution_session_id": state["session_id"],
            "plan_ref": action["plan_ref"],
            "plan": plan,
            # The human wording participates in the same approval hash as Plan.
            "source_request": (context["source_request"] if context is not None else
                               str(action.get("source_request") or "").strip()[:8000]),
            "acceptance_required": bool((context["source_request"] if context is not None else
                                         str(action.get("source_request") or "")).strip()),
            "user_references": user_references,
            "plan_version": state["plan_version"],
            "delivery_version": edition,
            "attempt_no": attempt,
            "output_dir": output_dir,
            "input_refs": pinned,
            "raw_inputs": unresolved,
            "expected_outputs": self.tasks._output_paths(plan, output_dir),
            "execution_intent": action.get("execution_intent", "rerun"),
            "checkpoint_ref": checkpoint_ref,
            "base_execution_run_id": action.get("base_execution_run_id"),
            **({"publication": publication, "result_output_dir": publication["destination"]} if publication else {}),
        }
        snapshot.update(semantics.contract_extension(context, inherited_contract=inherited_contract))
        from backend.services.runtime.execution_profile import (
            PRIOR_REQUESTS_FIELD, is_source_first_contract, profile_extension, validate_contract_profile,
        )
        try:
            snapshot.update(profile_extension(
                execution_profile=execution_profile, delivery_checks=delivery_checks,
                analysis_selection_policy=analysis_selection_policy, source_fast_options=source_fast_options,
                source_contract=source_contract, is_resume=action.get("execution_intent") == "resume"))
            if is_source_first_contract(snapshot):
                # The RC1 policy authorizes changes to *listed* assumptions only.
                # Source-first does not give the planner that veto. Leave the
                # saved Plan, its provenance and every other profile untouched.
                from .assumption_resolution import POLICY_FIELD
                snapshot.pop(POLICY_FIELD, None)
            from backend.services.runtime.analysis_request_binding import bind_request
            bind_request(snapshot, inherited_contract=source_contract if action.get("execution_intent") == "resume" else None)
            validate_contract_profile(snapshot)
            if is_source_first_contract(snapshot):
                if action.get("execution_intent") == "resume":
                    # Proof was performed before the source Run. A continuation
                    # cannot silently rebind its original/requirements to an edit.
                    if any(snapshot[key] != source_contract[key] for key in (
                            "plan_ref", "source_request", "source_request_ref", "requirement_evidence")):
                        raise ValueError("Source-first Resume cannot change the source Run's confirmed Plan or original request")
                    prior = source_contract.get(PRIOR_REQUESTS_FIELD)
                else:
                    from .source_first_provenance import require_bound_sources
                    prior = require_bound_sources(conn, self.project_id, snapshot)
                if prior:
                    snapshot[PRIOR_REQUESTS_FIELD] = deepcopy(prior)
                    validate_contract_profile(snapshot)
        except ValueError as exc:
            raise ExecutionStartError(str(exc)) from exc
        from backend.services.runtime.file_delivery_policy import policy_extension
        snapshot.update(policy_extension(
            source_contract=source_contract, is_resume=action.get("execution_intent") == "resume"))
        return snapshot

    def _checked_references(self, references):
        from backend.services.session.task_reference_service import freeze_references
        try:
            return freeze_references(self.store.project(self.project_id)["source_path"], references)
        except (OSError, ValueError) as exc:
            raise ExecutionStartError("Cannot start: resolve missing or changed Task Reference: " + str(exc)) from exc

    def preview(self, action_id, *, execution_profile=None, delivery_checks=None,
                analysis_selection_policy=None, source_fast_options=None):
        with self.store.read_snapshot() as conn:
            self.tasks._live(conn)
            snapshot = self._snapshot(conn, self.tasks._record(conn, action_id),
                                      execution_profile=execution_profile, delivery_checks=delivery_checks,
                                      analysis_selection_policy=analysis_selection_policy, source_fast_options=source_fast_options)
        self._checked_references(snapshot["user_references"])
        return {
            "snapshot": public_data(semantics.public_contract_snapshot(snapshot)),
            "approval_hash": fingerprint(snapshot),
            "execution_started": False,
        }

    def confirm(self, action_id, *, actor, expected_version, approval_hash, request_id,
                execution_profile=None, delivery_checks=None, analysis_selection_policy=None, source_fast_options=None):
        self._human(actor)
        checked_references = self._checked_references(self.tasks.current(action_id)[1].get("user_references", []))

        def apply(tx, operation):
            task = self.tasks._record(tx.conn, action_id)
            snapshot = self._snapshot(tx.conn, task, execution_profile=execution_profile,
                                      delivery_checks=delivery_checks, analysis_selection_policy=analysis_selection_policy,
                                      source_fast_options=source_fast_options)
            assert_files_idle(tx.conn, self.project_id, contract_paths(snapshot))
            if snapshot["action_version"] != int(expected_version) or not hmac.compare_digest(
                fingerprint(snapshot), str(approval_hash)
            ) or snapshot["user_references"] != checked_references:
                raise MapCoreConflict(
                    "Plan or input evidence changed; review the new confirmation preview"
                )
            run_id = "exe_" + uuid.uuid4().hex
            # Draft edges remain editable until this first confirmed Run. Freeze
            # exactly these inputs, not the inputs of an earlier saved draft.
            if not task["payload"].get("dependency_baseline_frozen", bool(task["payload"].get("execution_run_id") or task["payload"].get("prior_execution_run_id"))):
                from .planning_dependencies import sync_links
                refs, _ = resolve_inputs(tx, action_id, snapshot["plan"]["inputs"])
                sync_links(tx, task["payload"], refs, initial=True, actor=actor, operation_id=operation + ":baseline")
                task = {**task, "payload": {**task["payload"], "dependency_baseline_frozen": True}}
            contract = {
                **snapshot,
                "execution_run_id": run_id,
                "approval_hash": approval_hash,
                "confirmed_by": actor.actor_id,
                "confirmed_at": now(),
            }
            tx.put(
                "execution_contract",
                action_id + ":" + run_id,
                contract,
                expected_revision=0,
                actor=replace(actor, execution_run_id=run_id),
                event_type="execution.confirmed",
                operation_id=operation,
                idempotency_key=operation + ":contract",
                owner_id=task["owner_id"],
            )
            run = {
                "action_id": action_id,
                "execution_run_id": run_id,
                "contract_ref": {"entity_id": action_id + ":" + run_id, "revision": 1},
                "plan_ref": snapshot["plan_ref"],
                "execution_intent": snapshot["execution_intent"],
                "base_execution_run_id": snapshot["base_execution_run_id"],
                "delivery_version": snapshot["delivery_version"],
                "attempt_no": snapshot["attempt_no"],
                "execution_session_id": snapshot["execution_session_id"],
                "output_dir": snapshot["output_dir"],
                "status": "confirmed",
                "execution_status": "not_started",
                "result_status": "not_reviewed",
                "publication_status": "pending" if snapshot.get("publication") else "",
                "publication_error": "",
                "runtime_active": False,
                "control_version": 0,
                "pause_state": "",
                "pause_token": "",
                "pause_requested": False,
                "summary": "",
                "error": "",
                "output_files": [],
                "output_validation_warnings": [],
                "result_digest": None,
                "acceptance_check": None,
                "dispatch_id": None,
                "checkpoint_ref": None,
                "started_at": None,
                "finished_at": None,
                "paused_at": None,
                "tool_call_count": 0,
                "created_at": now(),
            }
            if snapshot.get("publication"):
                run.update(result_output_dir=snapshot["result_output_dir"], working_output_dir=snapshot["output_dir"])
            tx.conn.execute(
                insert(db.dispatches).values(
                    project_id=self.project_id,
                    run_id=run_id,
                    action_id=action_id,
                    specialist_id=task["owner_id"],
                    status="pending",
                    slot_units=1,
                    updated_at=now(),
                )
            )
            return {
                **self._save(tx, task, None, run, actor=actor, operation=operation),
                "approval_hash": approval_hash,
                "execution_started": False,
                "launch_key": run_id,
            }

        return self._command(
            "confirm",
            actor,
            request_id,
            {"action_id": action_id, "version": expected_version, "hash": approval_hash,
             **({"execution_profile": execution_profile} if execution_profile is not None else {}),
             **({"delivery_checks": delivery_checks} if delivery_checks is not None else {}),
             **({"source_fast_options": source_fast_options} if source_fast_options is not None else {}),
             **({"analysis_selection_policy": analysis_selection_policy} if analysis_selection_policy is not None else {})},
            apply,
        )

    def bind_model(self, action_id, run_id, *, owner, token, binding, request_id):
        """Persist a trusted Runtime selection, not credentials or a new Plan."""
        provider_fields = {"display_name", "provider_type", "provider_family", "base_url", "api_version",
                           "api_key_source", "api_key_env", "oauth_auth_file", "command", "claude_config_dir"}
        if (not isinstance(binding, dict) or set(binding) != {"binding_version", "role_id", "provider_id", "model", "provider"}
                or binding.get("binding_version") != 1 or binding.get("role_id") != "worker"
                or not binding.get("provider_id") or not isinstance(binding.get("provider"), dict)
                or not isinstance(binding.get("provider_id"), str) or not isinstance(binding.get("model"), str)
                or not binding["model"].strip()
                or not set(binding["provider"]).issubset(provider_fields)
                or any(not isinstance(value, str) for value in binding["provider"].values())):
            raise ValueError("A non-secret Runtime model binding is required")
        def apply(tx, operation):
            task, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            prior = row["payload"].get("model_binding")
            if prior is not None and canonical(prior) != canonical(binding):
                raise MapCoreConflict("A running Task Agent cannot change its provider/model binding")
            run = {**row["payload"], "model_binding": deepcopy(binding)}
            return self._save(tx, task, row, run, actor=Actor("system", owner), operation=operation)
        return self._command("bind_model", Actor("system", owner), request_id,
                             {"action_id": action_id, "run_id": run_id, "binding": binding}, apply)

    def claim(self, action_id, run_id, *, owner, token, capacity, request_id):
        identity(owner, "Runtime owner")
        if (
            not isinstance(token, str)
            or not 32 <= len(token) <= 256
            or not 1 <= int(capacity) <= 128
        ):
            raise ValueError("Trusted Runtime claim and bounded server capacity are required")

        def apply(tx, operation):
            task, row = self._run(tx.conn, action_id, run_id)
            dispatch = self._dispatch(tx.conn, run_id)
            if dispatch["status"] in HELD:
                self._runtime(tx.conn, action_id, run_id, owner, token)
                return {
                    "ok": True,
                    "action_id": action_id,
                    "execution_run_id": run_id,
                    "claimed": True,
                    "launch_key": run_id,
                    "new_claim": False,
                    "dispatch_state": dispatch["status"],
                }
            if dispatch["status"] != "pending" or row["payload"]["status"] not in {
                "confirmed",
                "queued_resources",
            }:
                raise ValueError("Execution cannot be claimed from its current state")
            self._validated_contract(tx.conn, action_id, run_id)
            used = tx.conn.scalar(
                select(func.coalesce(func.sum(db.dispatches.c.slot_units), 0)).where(
                    db.dispatches.c.project_id == self.project_id,
                    db.dispatches.c.specialist_id == task["owner_id"],
                    db.dispatches.c.status.in_(HELD),
                )
            )
            run = {
                **row["payload"],
                "status": (
                    "queued_resources" if used + dispatch["slot_units"] > capacity else "queued"
                ),
            }
            claimed = run["status"] == "queued"
            if claimed:
                run["runtime_active"] = True
                self._dispatch_update(
                    tx,
                    run_id,
                    status="claimed",
                    runtime_owner=owner,
                    claim_digest=fingerprint(token),
                )
            return {
                **self._save(tx, task, row, run, actor=Actor("system", owner), operation=operation),
                "claimed": claimed,
                "new_claim": claimed,
                "launch_key": run_id,
            }

        return self._command(
            "claim",
            Actor("system", owner),
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "claim_digest": fingerprint(token),
                "capacity": capacity,
            },
            apply,
        )

    def contract(self, action_id, run_id, *, owner, token):
        with self.store.read_snapshot() as conn:
            self.tasks._live(conn)
            _, run, dispatch = self._runtime(conn, action_id, run_id, owner, token)
            if run["payload"]["status"] not in {"queued", "running"} or dispatch["status"] not in {
                "claimed",
                "running",
            }:
                raise ValueError("Execution is not dispatchable")
            return self._validated_contract(conn, action_id, run_id)

    def _validated_contract(self, conn, action_id, run_id):
        contract = self.store._entity(
            conn, self.project_id, "execution_contract", action_id + ":" + run_id
        )
        if not contract or contract["deleted"]:
            raise MapCoreConflict("Confirmed execution contract is unavailable")
        semantics.validate_contract(contract["payload"])
        assert_files_idle(conn, self.project_id, contract_paths(contract["payload"]))
        # File Service must fence physical moves while a run holds these inputs.
        # This map check catches committed changes before the next Tool Call;
        # it is not a filesystem lock or a scan of external mutations.
        for ref in contract["payload"]["input_refs"]:
            current = self.store._entity(conn, self.project_id, "artifact", ref["artifact_id"])
            if (
                not current
                or current["deleted"]
                or current["revision"] != ref["artifact_revision"]
                or current["payload"].get("availability") != "available"
            ):
                raise MapCoreConflict(
                    "Confirmed input location or evidence changed; replan instead of silently rebinding"
                )
        return deepcopy(contract["payload"])

    def started(self, action_id, run_id, *, owner, token, dispatch_id, request_id):
        identity(dispatch_id, "dispatch_id")

        def apply(tx, operation):
            task, row, dispatch = self._runtime(tx.conn, action_id, run_id, owner, token)
            if row["payload"]["status"] != "queued" or dispatch["status"] != "claimed":
                raise ValueError("Only the claimed queued run can acknowledge process start")
            run = {
                **row["payload"],
                "status": "running",
                "execution_status": "running",
                "started_at": now(),
                "dispatch_id": dispatch_id,
            }
            self._dispatch_update(tx, run_id, status="running", dispatch_id=dispatch_id)
            return self._save(tx, task, row, run, actor=Actor("system", owner), operation=operation)

        return self._command(
            "started",
            Actor("system", owner),
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "claim_digest": fingerprint(token),
                "dispatch_id": dispatch_id,
            },
            apply,
        )

    def control(self, action_id, run_id, *, actor, command, expected_control_version, request_id, _plan_edit=False):
        if not _plan_edit:
            self._human(actor)
        elif actor.kind not in {"human", "specialist"} or command != "stop":
            raise ValueError("A plan editor may only release its paused Run")
        if command not in {"pause", "resume", "stop", "cancel-run"}:
            raise ValueError("Unsupported execution control")

        def apply(tx, operation):
            task, row = self._run(tx.conn, action_id, run_id)
            run = deepcopy(row["payload"])
            if _plan_edit:
                self.tasks._owner(task, actor)
                if run["status"] != "paused":
                    raise MapCoreConflict("Run is no longer paused; its active contract cannot be edited")
            if run["control_version"] != int(expected_control_version):
                raise MapCoreConflict("Execution control changed; refresh the task")
            dispatch = self._dispatch(tx.conn, run_id)
            if run.get('cancel_requested') and command != 'cancel-run':
                raise MapCoreConflict('Cancellation is already requested; this Run cannot resume')
            if command == "pause":
                if run["status"] != "running" or run["pause_requested"]:
                    raise ValueError("Only a running, unpaused execution can request pause")
                run.update(
                    pause_requested=True, pause_state="pausing", pause_token=uuid.uuid4().hex
                )
                event = "execution.pause_requested"
            elif command == "resume":
                if run["status"] != "paused" or dispatch["status"] != "paused":
                    raise ValueError("Wait for Runtime pause acknowledgement before resuming")
                run.update(status="running", pause_requested=False, pause_state="", pause_token="")
                self._dispatch_update(tx, run_id, status="running")
                event = "execution.resumed"
            else:
                if run["status"] not in {
                    "confirmed",
                    "queued_resources",
                    "queued",
                    "running",
                    "paused",
                    "reviewing",
                } and not (command == 'cancel-run' and run['status'] in {'interrupted', 'cancelled'} and not run.get('runtime_active')):
                    raise ValueError("Execution cannot be stopped from its current state")
                if command == 'cancel-run':
                    run.update(cancel_requested=True, cancel_requested_by=actor.actor_id)
                if run['status'] in {'interrupted', 'cancelled'}:
                    event = 'execution.cancel_requested'
                elif run["status"] == "reviewing":
                    # No computation remains, but a model review may still be
                    # waiting. Do not race a File Service publication journal.
                    assert_files_idle(tx.conn, self.project_id, [task['payload']['task_root_dir']])
                    if run.get('publication_completed'):
                        raise MapCoreConflict("Results are being finalized; wait for completion before discarding outputs")
                    run.update(status="interrupted", pause_requested=False, pause_state="", runtime_active=False,
                               finished_at=now(), summary="Result review stopped by user. Output files and Tool Call history are kept.")
                    self._dispatch_update(tx, run_id, status="finished")
                    event = "execution.stop_requested"
                elif dispatch["status"] == "pending":
                    # No owner could have launched it. Revoke a queued start atomically.
                    run.update(
                        status="interrupted",
                        execution_status="not_started",
                        runtime_active=False,
                        finished_at=now(),
                        summary="Start withdrawn by user. The Task Plan and prior results are kept.",
                    )
                    self._dispatch_update(tx, run_id, status="finished")
                    event = "execution.withdrawn"
                else:
                    run.update(status="stopping", pause_state="stopping", pause_requested=True)
                    self._dispatch_update(tx, run_id, status="stopping")
                    event = "execution.stop_requested"
            if command == 'cancel-run':
                event = 'execution.cancel_requested'
            run["control_version"] += 1
            return {
                **self._save(tx, task, row, run, actor=actor, operation=operation, event=event),
                "pause_token": run["pause_token"],
            }

        return self._command(
            "control",
            actor,
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "command": command,
                "expected_control_version": expected_control_version,
                **({"plan_edit": True} if _plan_edit else {}),
            },
            apply,
        )

    def release_for_plan(self, action_id, run_id, *, actor, expected_version, request_id):
        """Release a validated paused-plan edit without discarding any computation."""
        import time
        with self.store.read_snapshot() as conn:
            row = self.tasks._record(conn, action_id)
            self.tasks._owner(row, actor)
            action = self.tasks._view(conn, row)[1]
        if action["version"] != expected_version or action.get("execution_run_id") != run_id:
            raise MapCoreConflict("Task changed before saving its plan")
        if action["status"] == "paused":
            self.control(action_id, run_id, actor=actor, command="stop", _plan_edit=True,
                         expected_control_version=action["control_version"],
                         request_id="plan-release:" + fingerprint([action_id, run_id, request_id]))
        elif action["status"] != "stopping":
            raise MapCoreConflict("Pause the task before changing its active plan")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = self.tasks.current(action_id)[1]
            if current.get("execution_run_id") != run_id or current["version"] != expected_version:
                raise MapCoreConflict("Task changed while releasing its paused Run")
            if not current.get("runtime_active"):
                return
            time.sleep(0.25)
        raise MapCoreConflict("Waiting for paused Runtime exit. The plan has not changed; retry Save when stopped.")

    def acknowledge_pause(self, action_id, run_id, *, owner, token, pause_token, request_id):
        def apply(tx, operation):
            task, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            run = deepcopy(row["payload"])
            if (
                run["status"] != "running"
                or not run["pause_requested"]
                or not pause_token
                or run["pause_token"] != pause_token
            ):
                raise MapCoreConflict("Pause request was revoked or replaced")
            if self._active_calls(tx.conn, run_id):
                raise ValueError(
                    "A Tool Call is still active; Runtime has not reached a safe boundary"
                )
            run.update(status="paused", pause_state="paused", paused_at=now())
            self._dispatch_update(tx, run_id, status="paused")
            return self._save(
                tx,
                task,
                row,
                run,
                actor=Actor("system", owner),
                operation=operation,
                event="execution.paused",
            )

        return self._command(
            "paused",
            Actor("system", owner),
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "claim_digest": fingerprint(token),
                "pause_token": pause_token,
            },
            apply,
        )

    def _active_calls(self, conn, run_id):
        return conn.scalar(
            select(func.count())
            .select_from(db.tool_calls)
            .where(
                db.tool_calls.c.project_id == self.project_id,
                db.tool_calls.c.run_id == run_id,
                db.tool_calls.c.status == "running",
            )
        )

    def record_call(self, action_id, run_id, *, owner, token, phase, call, request_id):
        if phase not in {"started", "completed", "failed"} or not isinstance(call, dict):
            raise ValueError("Invalid Tool Call evidence")
        call_id = identity(call.get("call_id"), "call_id")
        # Binary tool output (e.g. head of an ELF file) carries \x00, which PostgreSQL
        # JSONB rejects (UntranslatableCharacter) and would kill the whole tool loop.
        call = scrub_nul(call)
        if len(canonical(call)) > 64000:
            raise ValueError(
                "Tool evidence is too large; persist a bounded result and artifact reference"
            )

        def apply(tx, operation):
            _, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            run = row["payload"]
            key = (
                (db.tool_calls.c.project_id == self.project_id)
                & (db.tool_calls.c.run_id == run_id)
                & (db.tool_calls.c.call_id == call_id)
            )
            prior = tx.conn.execute(select(db.tool_calls).where(key)).mappings().first()
            if phase == "started":
                if run["status"] != "running" or run["pause_requested"]:
                    raise ValueError("A paused/stopping execution cannot start another Tool Call")
                if prior:
                    raise MapCoreConflict("Tool Call ID already exists; never rerun a saved call")
                self._validated_contract(tx.conn, action_id, run_id)
                sequence = 1 + tx.conn.scalar(
                    select(func.coalesce(func.max(db.tool_calls.c.sequence), 0)).where(
                        db.tool_calls.c.project_id == self.project_id,
                        db.tool_calls.c.run_id == run_id,
                    )
                )
                payload = {
                    "call_id": call_id,
                    "sequence": sequence,
                    "tool": str(call.get("tool") or "unknown")[:160],
                    "args": deepcopy(call.get("args") or {}),
                    "decision_summary": str(call.get("decision_summary") or "")[:2000],
                    "status": "running",
                    "started_at": now(),
                }
                tx.conn.execute(
                    insert(db.tool_calls).values(
                        project_id=self.project_id,
                        run_id=run_id,
                        call_id=call_id,
                        sequence=sequence,
                        status="running",
                        payload=payload,
                        created_at=now(),
                        updated_at=now(),
                    )
                )
            else:
                if (
                    not prior
                    or prior["status"] != "running"
                    or run["status"] not in {"running", "stopping"}
                ):
                    raise MapCoreConflict(
                        "Tool Call is missing, terminal, or outside its active execution"
                    )
                payload = {
                    **prior["payload"],
                    "status": phase,
                    "exit_code": call.get("exit_code"),
                    "result": str(call.get("result") or "")[:32000],
                    "result_truncated": len(str(call.get("result") or "")) > 32000,
                    "completed_at": now(),
                }
                if (
                    phase == "completed"
                    and call.get("exit_code") == 0
                    and isinstance(call.get("skill_read"), dict)
                ):
                    payload["skill_read"] = public_data(call["skill_read"])
                tx.conn.execute(
                    update(db.tool_calls)
                    .where(key)
                    .values(status=phase, payload=payload, updated_at=now())
                )
            return {
                "ok": True,
                "action_id": action_id,
                "execution_run_id": run_id,
                "call_id": call_id,
                "phase": phase,
            }

        return self._command(
            "tool",
            Actor("system", owner),
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "claim_digest": fingerprint(token),
                "phase": phase,
                "call": call,
            },
            apply,
        )

    def record_execution_decision(self, action_id, run_id, *, owner, token, category,
                                  reason, evidence_refs, change, request_id):
        """Audit a delegated low-risk choice, never edit a contract or file grant."""
        if category not in semantics.ADJUSTMENTS:
            raise ValueError("Scientific scope/method changes require a newly confirmed Plan")
        if (not isinstance(reason, str) or not reason.strip() or len(reason) > 2000
                or not isinstance(change, str) or not change.strip() or len(change) > 3000):
            raise ValueError("A bounded reason and change summary are required")
        if (not isinstance(evidence_refs, list) or not 1 <= len(evidence_refs) <= 20
                or any(not isinstance(ref, str) or not ref.strip() or len(ref) > 240 for ref in evidence_refs)
                or len(set(evidence_refs)) != len(evidence_refs)):
            raise ValueError("Reference 1..20 distinct successful Tool Calls or handoff facts")
        clean = scrub_nul({"category": category, "reason": reason, "change": change,
                           "evidence_refs": evidence_refs})

        def apply(tx, operation):
            task, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            run = row["payload"]
            if run["status"] != "running" or run.get("pause_requested") or run.get("cancel_requested"):
                raise MapCoreConflict("Paused, stopping or terminal Runs cannot record new execution choices")
            contract = self._validated_contract(tx.conn, action_id, run_id)
            if not semantics.adjustment_allowed(contract, category):
                raise ValueError("This frozen contract does not delegate that adjustment category")
            known = {fact["fact_id"] for fact in contract.get("handoff_bundle", {}).get("facts", [])}
            calls = tx.conn.execute(select(db.tool_calls.c.call_id).where(
                db.tool_calls.c.project_id == self.project_id, db.tool_calls.c.run_id == run_id,
                db.tool_calls.c.status == "completed", db.tool_calls.c.payload["exit_code"].as_integer() == 0,
            )).scalars()
            known.update(calls)
            if any(ref not in known for ref in clean["evidence_refs"]):
                raise ValueError("Decision evidence is not a successful receipt or bound fact in this Run")
            decisions = deepcopy(run.get("execution_decisions", []))
            if len(decisions) >= 100:
                raise ValueError("Run execution decision audit budget exhausted")
            decision_id = "edec_" + fingerprint([action_id, run_id, request_id])[:32]
            payload = {"decision_id": decision_id, "action_id": action_id, "execution_run_id": run_id,
                       **clean, "authority": "audit_only", "contract_ref": deepcopy(run["contract_ref"]),
                       "recorded_at": now()}
            # The Run revision history audits this append without introducing
            # a new entity type or changing the frozen contract/authorization.
            tx.put("execution_run", row["entity_id"], {**run, "execution_decisions": [*decisions, payload]},
                   expected_revision=row["revision"], actor=Actor("system", owner, execution_run_id=run_id),
                   event_type="execution.recorded", operation_id=operation,
                   idempotency_key=operation + ":decision", owner_id=task["owner_id"],
                   intent="Low-risk execution choice recorded; contract and file grants unchanged: " + reason,
                   related_task_ids=[action_id])
            return {"ok": True, "decision_id": decision_id, "action_id": action_id,
                    "execution_run_id": run_id, "category": category, "authority": "audit_only",
                    "contract_unchanged": True, "file_authorization_unchanged": True}

        return self._command("decision", Actor("system", owner), request_id,
            {"action_id": action_id, "run_id": run_id, "claim_digest": fingerprint(token), **clean}, apply)

    def _assumption_records(self, conn, action_id, run_id):
        """Read only the explicitly confirmed, same-Plan Resume lineage."""
        from .assumption_resolution import POLICY_FIELD, POLICY_VERSION
        from .run_presentation import frozen_plan
        selected, seen, expected_plan = {}, set(), None
        while run_id:
            if run_id in seen or len(seen) >= 50:
                raise ValueError("Invalid or oversized assumption-resolution continuation chain")
            seen.add(run_id)
            row = self.store._entity(conn, self.project_id, "execution_run", action_id + ":" + run_id)
            if not row or row["deleted"]:
                raise ValueError("Assumption-resolution source Run is unavailable")
            run = row["payload"]
            contract = frozen_plan(self.store, conn, self.project_id, run)
            semantics.validate_contract(contract)
            if contract.get(POLICY_FIELD) != POLICY_VERSION:
                break
            if expected_plan is not None and run.get("plan_ref") != expected_plan:
                break
            expected_plan = run.get("plan_ref")
            for record in reversed(run.get("assumption_resolutions", [])):
                selected.setdefault(record["assumption_id"], deepcopy(record))
            if contract.get("execution_intent") != "resume":
                break
            run_id = contract.get("base_execution_run_id")
        records = list(selected.values())
        if len(canonical(records)) > 20000:
            raise ValueError("Assumption-resolution audit context exceeds its budget")
        return records

    def assumption_resolution_records(self, action_id, run_id):
        with self.store.read_snapshot() as conn:
            return self._assumption_records(conn, action_id, run_id)

    def record_assumption_resolutions(self, action_id, run_id, *, owner, token,
                                     resolutions, completion, request_id, handoff_freshness=None):
        """Append evidence provenance after file verification, not scientific approval.

        Only the internal finish callback supplies completion. No model tool or
        HTTP route accepts a caller-authored file receipt or private claim.
        """
        from .assumption_resolution import RESOLUTIONS_SCHEMA, validate_resolutions, resolution_context
        from jsonschema import Draft202012Validator
        error = next(Draft202012Validator(RESOLUTIONS_SCHEMA).iter_errors(resolutions), None)
        if error:
            raise ValueError("Invalid assumption resolutions: " + error.message)
        if not resolutions:
            raise ValueError("No assumption resolution was submitted")
        if (not isinstance(completion, dict) or completion.get("verified") is not True
                or completion.get("action_id") != action_id
                or completion.get("execution_run_id") != run_id
                or not completion.get("verified_outputs")):
            raise ValueError("Assumption resolution requires this Run's verified completion receipt")
        clean = deepcopy(resolutions)
        cited = {item["ref"] for record in clean for item in record["evidence"]}
        output_fingerprint = fingerprint(completion["verified_outputs"])

        def apply(tx, operation):
            task, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            run = row["payload"]
            if run["status"] != "running" or run.get("pause_requested") or run.get("cancel_requested"):
                raise MapCoreConflict("Paused, stopping or terminal Runs cannot resolve assumptions")
            contract = self._validated_contract(tx.conn, action_id, run_id)
            if not contract.get("acceptance_required"):
                raise ValueError("Assumption resolution requires original-request acceptance")
            # Only successful tool result bodies, never a model-authored command
            # or explanation echoed in the same call, can establish provenance.
            import json
            calls = tx.conn.execute(select(db.tool_calls.c.call_id, db.tool_calls.c.payload).where(
                db.tool_calls.c.project_id == self.project_id, db.tool_calls.c.run_id == run_id,
                db.tool_calls.c.call_id.in_(cited),
                db.tool_calls.c.status == "completed", db.tool_calls.c.payload["exit_code"].as_integer() == 0,
            )).all()
            sources, details = {}, {}
            for call_id, payload in calls:
                sources[call_id] = payload.get("result", "")
                arguments = canonical(payload.get("args", {}))
                details[call_id] = {"ref": call_id, "source_run_id": run_id,
                    "tool": payload.get("tool", ""), "args_excerpt": arguments[:1200],
                    "args_truncated": len(arguments) > 1200, "freshness": "observed_in_current_run"}
            freshness = {v["fact_id"]: v["freshness"] for v in (handoff_freshness or {}).get("facts", [])}
            for fact in contract.get("handoff_bundle", {}).get("facts", []):
                if fact["fact_id"] not in cited or freshness.get(fact["fact_id"]) != "current":
                    continue  # Stale/unknown handoff requires a current Run observation.
                # A frozen handoff claim is not evidence. Use its bound source
                # result/content, and retain freshness uncertainty for review.
                original = json.loads(fact["evidence_json"])
                result = original.get("result") if fact.get("evidence_status") == "tool_observed" else original.get("content")
                if result is not None:
                    sources[fact["fact_id"]] = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
                    arguments = canonical(original.get("args", {}))
                    details[fact["fact_id"]] = {"ref": fact["fact_id"], "tool": original.get("tool", "user"),
                        "args_excerpt": arguments[:1200], "args_truncated": len(arguments) > 1200,
                        "source_ref": fact["source_ref"], "freshness": "current_at_run_start"}
            # A continuation may cite only already-sealed quotes, by the exact
            # previous decision ID; never arbitrary other-Run tool identities.
            for record in self._assumption_records(tx.conn, action_id, run_id):
                sources[record["decision_id"]] = "\n".join(e["quote"] for e in record["evidence"])
                details[record["decision_id"]] = {"ref": record["decision_id"], "tool": "prior_resolution",
                    "source_run_id": record["execution_run_id"], "freshness": "historical_recheck_if_changed",
                    "source_details": record.get("source_details", [])}
            validated = validate_resolutions(contract, clean, sources)
            previous = deepcopy(run.get("assumption_resolutions", []))
            if len(previous) + len(validated) > 20:
                raise ValueError("Assumption-resolution audit budget exhausted")
            records = [{**record, "decision_id": "ares_" + fingerprint([run_id, request_id, index])[:32],
                "action_id": action_id, "execution_run_id": run_id,
                "contract_ref": deepcopy(run["contract_ref"]), "recorded_at": now(),
                "verified_outputs_fingerprint": output_fingerprint}
                for index, record in enumerate(validated)]
            for record in records:
                record["source_details"] = [deepcopy(details[ref]) for ref in dict.fromkeys(e["ref"] for e in record["evidence"])]
            if len(canonical(previous + records)) > 20000:
                raise ValueError("Assumption-resolution audit context exceeds its budget")
            active = {r["assumption_id"]: r for r in self._assumption_records(tx.conn, action_id, run_id)}
            active.update({r["assumption_id"]: r for r in records})
            resolution_context(contract, list(active.values()))  # Full acceptance budget, not just this batch.
            tx.put("execution_run", row["entity_id"], {**run, "assumption_resolutions": previous + records},
                expected_revision=row["revision"], actor=Actor("system", owner, execution_run_id=run_id),
                event_type="execution.recorded", operation_id=operation,
                idempotency_key=operation + ":assumptions", owner_id=task["owner_id"],
                intent="Evidence-backed model interpretation submitted for acceptance; contract and file grants unchanged",
                related_task_ids=[action_id])
            return {"ok": True, "action_id": action_id, "execution_run_id": run_id,
                    "decision_ids": [r["decision_id"] for r in records],
                    "authority": "audit_only", "review_status": "pending_acceptance",
                    "contract_unchanged": True, "file_authorization_unchanged": True}

        return self._command("assumption-resolution", Actor("system", owner), request_id,
            {"action_id": action_id, "run_id": run_id, "claim_digest": fingerprint(token),
             "resolutions": clean, "verified_outputs_fingerprint": output_fingerprint}, apply)

    def checkpoint(self, action_id, run_id, *, owner, token, payload, request_id):
        if not isinstance(payload, dict) or len(canonical(payload)) > 128000:
            raise ValueError("Checkpoint must be a bounded object")

        def apply(tx, operation):
            task, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            if row["payload"]["status"] not in {
                "running",
                "paused",
                "stopping",
            } or self._active_calls(tx.conn, run_id):
                raise ValueError("Save checkpoints only at a completed Tool Call boundary")
            checkpoint_id = "ckp_" + fingerprint([run_id, request_id])[:32]
            trace_count = tx.conn.scalar(
                select(func.count())
                .select_from(db.tool_calls)
                .where(
                    db.tool_calls.c.project_id == self.project_id, db.tool_calls.c.run_id == run_id
                )
            )
            tx.put(
                "execution_checkpoint",
                checkpoint_id,
                {
                    "action_id": action_id,
                    "execution_run_id": run_id,
                    "contract_ref": row["payload"]["contract_ref"],
                    "tool_call_count": trace_count,
                    "context": public_data(payload),
                    "saved_at": now(),
                },
                expected_revision=0,
                actor=Actor("system", owner, execution_run_id=run_id),
                event_type="execution.checkpoint_saved",
                idempotency_key=operation + ":checkpoint",
                operation_id=operation,
                owner_id=task["owner_id"],
            )
            run = {
                **row["payload"],
                "checkpoint_ref": {"entity_id": checkpoint_id, "revision": 1},
                "tool_call_count": trace_count,
            }
            return {
                **self._save(
                    tx,
                    task,
                    row,
                    run,
                    actor=Actor("system", owner),
                    operation=operation,
                    event="execution.checkpoint_linked",
                ),
                "checkpoint_ref": run["checkpoint_ref"],
            }

        return self._command(
            "checkpoint",
            Actor("system", owner),
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "claim_digest": fingerprint(token),
                "payload": public_data(payload),
            },
            apply,
        )

    def finish(
        self, action_id, run_id, *, owner, token, outcome, summary, reported_outputs, request_id
    ):
        if outcome not in {"succeeded", "failed", "interrupted"}:
            raise ValueError("Runtime must report succeeded, failed or interrupted")
        if (
            not isinstance(reported_outputs, list)
            or len(reported_outputs) > 1000
            or any(not isinstance(path, str) or len(path) > 4096 for path in reported_outputs)
        ):
            raise ValueError("Reported outputs must be a bounded list of paths")

        def apply(tx, operation):
            task, row, _ = self._runtime(tx.conn, action_id, run_id, owner, token)
            run = deepcopy(row["payload"])
            if run["status"] not in {
                "queued",
                "running",
                "stopping",
                "paused",
            } or self._active_calls(tx.conn, run_id):
                raise ValueError("Process exit requires all foreground Tool Calls to settle first")
            # Stop wins over a racing success callback, but a verified process
            # exit must still release its slot rather than leave it stuck.
            settled_outcome = "interrupted" if run["status"] == "stopping" else outcome
            outputs, rejected = [], []
            for value in reported_outputs:
                path = relative_path(value)
                if not path or not path.startswith(run["output_dir"].rstrip("/") + "/"):
                    rejected.append(value)
                    continue
                outputs.append(path)
            run.update(
                status="reviewing" if settled_outcome == "succeeded" else settled_outcome,
                execution_status=settled_outcome,
                reported_process_outcome=outcome,
                result_status="not_reviewed",
                runtime_active=False,
                pause_requested=False,
                pause_state="",
                pause_token="",
                summary=str(summary)[:16000],
                reported_outputs=list(dict.fromkeys(outputs)),
                output_validation_warnings=(
                    [
                        {
                            "reason": "Reported paths outside the frozen output directory were not accepted as outputs",
                            "count": len(rejected),
                            "paths": rejected[:20],
                        }
                    ]
                    if rejected
                    else []
                ),
                tool_call_count=tx.conn.scalar(
                    select(func.count())
                    .select_from(db.tool_calls)
                    .where(
                        db.tool_calls.c.project_id == self.project_id,
                        db.tool_calls.c.run_id == run_id,
                    )
                ),
                finished_at=now(),
            )
            # A path reported by an agent is NOT proof of file existence or of
            # scientific success. File Service must publish verified artifacts.
            self._dispatch_update(tx, run_id, status="finished")
            return self._save(tx, task, row, run, actor=Actor("system", owner), operation=operation)

        return self._command(
            "finish",
            Actor("system", owner),
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "claim_digest": fingerprint(token),
                "outcome": outcome,
                "summary": summary,
                "outputs": reported_outputs,
            },
            apply,
        )

    def record_acceptance(self, action_id, run_id, *, actor, check, completion=None, request_id):
        """Server-owned verdict/evidence; never a model's self-issued receipt."""
        if actor.kind != "system" or actor.actor_id != "observer-result-review":
            raise ValueError("Only the acceptance adapter may record a verdict")
        if not isinstance(check, dict) or check.get("status") not in {"passed", "repaired", "failed", "error", "skipped"}:
            raise ValueError("Invalid acceptance verdict")
        data = {"status": check["status"], "detail": str(check.get("detail") or "")[:2000]}
        if "source_review_audit" in check:
            audit = check["source_review_audit"]
            if (not isinstance(audit, dict) or audit.get("schema") != "source-review-audit-v1"
                    or audit.get("action_id") != action_id or audit.get("execution_run_id") != run_id
                    or not isinstance(audit.get("attempts"), list) or len(audit["attempts"]) > 2):
                raise ValueError("Invalid source review audit binding")
            encoded = json.dumps(audit, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode("utf-8")) > 256000:
                raise ValueError("Source review audit exceeds safe JSON bounds")
            pending = [audit]
            while pending:
                item = pending.pop()
                if isinstance(item, str) and "\x00" in item:
                    raise ValueError("NUL is not permitted in a source review audit")
                if isinstance(item, dict):
                    pending.extend(item.keys());pending.extend(item.values())
                elif isinstance(item, list):
                    pending.extend(item)
            data["source_review_audit"] = deepcopy(audit)
        if "gate_kind" in check:
            from backend.services.runtime.source_first_gate import GATE, SCOPE
            from backend.services.runtime.file_delivery_policy import GATE as FILE_GATE, SCOPE as FILE_SCOPE
            if check["gate_kind"] not in {"model-review-v1", "deterministic-delivery-v1", GATE, FILE_GATE}:
                raise ValueError("Invalid acceptance gate kind")
            data["gate_kind"] = check["gate_kind"]
            if check["gate_kind"] == FILE_GATE:
                if check.get("scope") != FILE_SCOPE or check.get("scientific_validation") is not False:
                    raise ValueError("A file-delivery check cannot claim scientific validation")
                data.update(scope=FILE_SCOPE, scientific_validation=False)
            if check["gate_kind"] == "deterministic-delivery-v1":
                if check.get("scope") != "delivery_format_only" or check.get("scientific_validation") is not False:
                    raise ValueError("A delivery-format check cannot claim scientific validation")
                data.update(scope="delivery_format_only", scientific_validation=False)
            if check["gate_kind"] == GATE:
                if check.get("scope") != SCOPE or check.get("scientific_validation") is not False:
                    raise ValueError("A source consistency check cannot certify scientific correctness")
                data.update(scope=SCOPE, scientific_validation=False)
                if "source_review" in check:
                    data["source_review"] = deepcopy(check["source_review"])
                if "source_input_evidence" in check:
                    data["source_input_evidence"] = deepcopy(check["source_input_evidence"])
        if "assumption_resolution_ids" in check:
            ids = check["assumption_resolution_ids"]
            if (not isinstance(ids, list) or len(ids) > 20
                    or any(not isinstance(v, str) or len(v) > 100 for v in ids)):
                raise ValueError("Invalid assumption-resolution acceptance identities")
            data.update(assumption_resolution_ids=deepcopy(ids),
                        assumption_resolutions_verified=check.get("assumption_resolutions_verified") is True)
        if completion:
            if (not completion.get("verified") or completion.get("action_id") != action_id
                    or completion.get("execution_run_id") != run_id):
                raise ValueError("Acceptance evidence belongs to another execution")
            data["verified_outputs"] = deepcopy(completion["verified_outputs"])
            if "source_first_receipt" in completion:
                data["source_first_receipt"] = deepcopy(completion["source_first_receipt"])
            if "analysis_selection_receipt" in completion:
                receipt = completion["analysis_selection_receipt"]
                if (not isinstance(receipt, dict) or receipt.get("schema") != "analysis-selection-receipt-v1"
                        or receipt.get("status") != "passed"
                        or receipt.get("scope") != "declared_provenance_selection_and_result_consistency_only"
                        or receipt.get("scientific_validation") is not False
                        or receipt.get("action_id") != action_id or receipt.get("execution_run_id") != run_id):
                    raise ValueError("Invalid server-bound analysis selection receipt")
                try:
                    encoded_receipt = json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode("utf-8")
                except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
                    raise ValueError("Analysis selection receipt must be finite JSON") from exc
                if len(encoded_receipt) > 32768:
                    raise ValueError("Analysis selection receipt exceeds its bounded audit format")
                pending = [receipt]
                while pending:
                    value = pending.pop()
                    if isinstance(value, str) and "\x00" in value:
                        raise ValueError("NUL is not permitted in an analysis selection receipt")
                    if isinstance(value, dict):
                        pending.extend(value.keys())
                        pending.extend(value.values())
                    elif isinstance(value, (list, tuple)):
                        pending.extend(value)
                data["analysis_selection_receipt"] = deepcopy(receipt)
        elif check["status"] in {"passed", "repaired"}:
            raise ValueError("A passing acceptance requires File Service evidence")

        def apply(tx, operation):
            task, row = self._run(tx.conn, action_id, run_id)
            if row["payload"]["status"] != "reviewing" or row["payload"].get("runtime_active"):
                raise MapCoreConflict("Acceptance requires the current exited Run awaiting review")
            records = self._assumption_records(tx.conn, action_id, run_id)
            frozen = self.store._entity(tx.conn, self.project_id, "execution_contract", action_id + ":" + run_id)
            policy = frozen["payload"] if frozen else {}
            from backend.services.runtime.file_delivery_policy import files_only, require_saved_file_check, GATE as FILE_GATE
            if data["status"] in {"passed", "repaired"} and (files_only(policy) or data.get("gate_kind") == FILE_GATE):
                require_saved_file_check(policy, data)
            from backend.services.runtime.execution_profile import is_source_first_contract
            from backend.services.runtime.source_first_gate import GATE, require_saved_source_check
            if is_source_first_contract(policy) and data["status"] in {"passed", "repaired"}:
                require_saved_source_check(policy, data)
            elif not is_source_first_contract(policy) and (
                    data.get("gate_kind") == GATE or "source_first_receipt" in data):
                raise ValueError("Source-first evidence requires its frozen execution profile")
            from backend.services.runtime.execution_profile import ANALYSIS_FIELD, validate_contract_profile
            analysis_receipt = data.get("analysis_selection_receipt")
            if ANALYSIS_FIELD in policy and data["status"] in {"passed", "repaired"}:
                if not analysis_receipt:
                    raise ValueError("Passing acceptance requires the frozen analysis selection evidence")
            if analysis_receipt:
                validate_contract_profile(policy)
                if ANALYSIS_FIELD not in policy or analysis_receipt.get("policy") != policy[ANALYSIS_FIELD]:
                    raise ValueError("Analysis selection receipt does not match the frozen policy")
                if analysis_receipt.get("evidence_schema", "analysis-selection-v1") != policy[ANALYSIS_FIELD]["version"]:
                    raise ValueError("Analysis evidence schema must match the frozen policy version")
                evidence = analysis_receipt.get("evidence")
                expected_path = policy["output_dir"].rstrip("/") + "/" + policy[ANALYSIS_FIELD]["path"]
                matched = [item for item in data.get("verified_outputs", []) if item.get("path") == expected_path]
                if (not isinstance(evidence, dict) or len(matched) != 1
                        or any(evidence.get(k) != matched[0].get(k) for k in ("path", "sha256", "bytes"))):
                    raise ValueError("Analysis selection receipt must bind the actual verified evidence file")
            if data.get("gate_kind") == "deterministic-delivery-v1":
                from backend.services.runtime.deterministic_delivery import eligible_for_delivery
                validate_contract_profile(policy)
                if not eligible_for_delivery(policy, resolutions=records):
                    raise ValueError("Deterministic acceptance requires an eligible frozen lean policy without assumption resolutions")
            if records and not files_only(policy) and data["status"] in {"passed", "repaired"} and (
                    data.get("assumption_resolutions_verified") is not True
                    or set(data.get("assumption_resolution_ids", [])) != {r["decision_id"] for r in records}):
                raise ValueError("Passing acceptance must cover every active assumption resolution")
            run = {**row["payload"], "acceptance_check": data}
            if data["status"] not in {"passed", "repaired"}:
                run.update(publication_status="blocked", publication_error="Original-request acceptance did not pass")
            if completion:
                run["reported_outputs"] = list(completion["output_paths"])
            return self._save(tx, task, row, run, actor=actor, operation=operation,
                              event="execution.acceptance_checked")

        return self._command("acceptance", actor, request_id,
            {"action_id": action_id, "run_id": run_id, "check": data}, apply)

    def review(
        self, action_id, run_id, *, actor, goal_status, conclusion, artifact_ids, request_id
    ):
        if actor.kind != "system" or actor.actor_id != "observer-result-review":
            raise ValueError("Only the evidence-review adapter may record a verified result review")
        if goal_status not in {"met", "partially_met", "not_met"} or not str(conclusion).strip():
            raise ValueError("A result-oriented conclusion and explicit goal status are required")
        if not isinstance(artifact_ids, list) or len(artifact_ids) > 1000:
            raise ValueError("Review evidence must be a bounded list of artifact identities")

        def apply(tx, operation):
            task, row = self._run(tx.conn, action_id, run_id)
            if row["payload"]["status"] != "reviewing" or row["payload"]["runtime_active"]:
                raise ValueError("Only an exited execution awaiting review can be reviewed")
            evidence = []
            for key in dict.fromkeys(artifact_ids):
                artifact = self.store._entity(tx.conn, self.project_id, "artifact", key)
                if (
                    not artifact
                    or artifact["deleted"]
                    or artifact["payload"].get("availability") != "available"
                    or artifact["payload"].get("producer_action_id") != action_id
                    or artifact["payload"].get("producer_execution_run_id") != run_id
                ):
                    raise ValueError(
                        "Review evidence must be verified output from this exact execution"
                    )
                evidence.append(
                    {
                        "artifact_id": key,
                        "revision": artifact["revision"],
                        "path": artifact["payload"]["path"],
                    }
                )
            if goal_status == "met" and not evidence:
                raise ValueError("A successful review requires verified output evidence")
            contract_row = self.store._entity(tx.conn, self.project_id, "execution_contract", action_id + ":" + run_id)
            contract = contract_row["payload"] if contract_row else {}
            check = row["payload"].get("acceptance_check")
            if (goal_status == "met" and contract.get("acceptance_required")
                    and (check or {}).get("status") not in {"passed", "repaired"}):
                raise MapCoreConflict("Original-request acceptance must pass before completion/publication")
            if contract.get("publication") and not row["payload"].get("publication_completed") and goal_status == "met":
                pending = {"goal_status": goal_status, "conclusion": str(conclusion)[:16000], "artifact_ids": artifact_ids}
                return self._save(tx, task, row, {**row["payload"], "pending_review": pending},
                                  actor=actor, operation=operation, event="execution.evidence_checked")
            run = {
                **row["payload"],
                "status": "completed" if goal_status == "met" else "needs_attention",
                "result_status": "conclusive" if goal_status == "met" else "partial",
                "summary": str(conclusion)[:16000],
                "output_files": [e["path"] for e in evidence],
                "result_digest": {
                    "goal_status": goal_status,
                    "conclusion": str(conclusion)[:16000],
                    "evidence": evidence,
                    **({"acceptance_check": {k: check[k] for k in ("status", "detail", "gate_kind", "scope", "scientific_validation") if k in check}, "acceptance_gate_blocked":
                        check.get("status") not in {"passed", "repaired"}} if check else {}),
                },
            }
            return self._save(
                tx, task, row, run, actor=actor, operation=operation, event="execution.reviewed"
            )

        return self._command(
            "review",
            actor,
            request_id,
            {
                "action_id": action_id,
                "run_id": run_id,
                "goal_status": goal_status,
                "conclusion": conclusion,
                "artifact_ids": artifact_ids,
            },
            apply,
        )

    def prepare_attempt(self, action_id, *, actor, expected_version, mode, request_id):
        self._human(actor)
        if mode not in {"resume", "rerun"}:
            raise ValueError("Choose resume or rerun")

        def apply(tx, operation):
            row = self.tasks._record(tx.conn, action_id)
            _, action = self.tasks._view(tx.conn, row)
            if (
                action["version"] != int(expected_version)
                or action["status"] not in TERMINAL
                or action.get("runtime_active")
            ):
                raise MapCoreConflict(
                    "Wait for verified Runtime exit before preparing another attempt"
                )
            old_run = self.store._entity(
                tx.conn,
                self.project_id,
                "execution_run",
                action_id + ":" + str(action.get("execution_run_id") or ""),
            )
            if not old_run:
                raise ValueError("The previous execution receipt is unavailable")
            if mode == "resume" and not old_run["payload"].get("checkpoint_ref"):
                raise ValueError(
                    "No durable checkpoint exists; inspect results before choosing rerun"
                )
            task = {
                **row["payload"],
                "status": "awaiting_confirmation",
                "version": action["version"] + 1,
                "execution_run_id": None,
                "execution_intent": mode,
                "base_execution_run_id": action["execution_run_id"],
                "runtime_active": False,
                "pause_state": "",
                "pause_requested": False,
                "pause_token": "",
                "result_status": "not_reviewed",
                "execution_status": "not_started",
                "output_files": [],
                "output_validation_warnings": [],
                "contract_ref": None,
                "checkpoint_ref": None,
                "result_digest": None,
                "dispatch_id": None,
                "started_at": None,
                "finished_at": None,
                "paused_at": None,
                "tool_call_count": 0,
                "control_version": 0,
                "attempt_no": None,
                "summary": "",
                "error": "",
            }
            if action["status"] == "completed":
                task["last_completed"] = {
                    "task_revision": row["revision"],
                    "execution_run_id": action["execution_run_id"],
                    "output_dir": action["output_dir"],
                    "output_files": action.get("output_files", []),
                }
            self.tasks._put_task(
                tx, row, task, actor=actor, operation=operation, event="execution.attempt_prepared"
            )
            return {
                "ok": True,
                "action_id": action_id,
                "version": task["version"],
                "status": "awaiting_confirmation",
                "execution_started": False,
            }

        return self._command(
            "prepare",
            actor,
            request_id,
            {"action_id": action_id, "version": expected_version, "mode": mode},
            apply,
        )

    def trace(self, action_id, run_id, *, offset=0, limit=40):
        if not 0 <= int(offset) <= 2**31 or not 1 <= int(limit) <= 100:
            raise ValueError("Invalid Tool Call history page")
        with self.store.read_snapshot() as conn:
            self.tasks._live(conn)
            run = self.store._entity(
                conn, self.project_id, "execution_run", action_id + ":" + run_id
            )
            if not run:
                raise ValueError("Execution run not found")
            calls = (
                conn.execute(
                    select(db.tool_calls.c.payload)
                    .where(
                        db.tool_calls.c.project_id == self.project_id,
                        db.tool_calls.c.run_id == run_id,
                    )
                    .order_by(db.tool_calls.c.sequence)
                    .offset(offset)
                    .limit(limit + 1)
                )
                .scalars()
                .all()
            )
            if not calls and not self._dispatch(conn, run_id):
                # Historical traces imported from server-owned run receipts,
                # never from editable task_card files.
                calls = (run["payload"].get("tool_calls") or [])[offset : offset + limit + 1]
            return {
                "action_id": action_id,
                "execution_run_id": run_id,
                "calls": public_data(calls[:limit]),
                "next_offset": offset + limit if len(calls) > limit else None,
                "checkpoint_ref": run["payload"].get("checkpoint_ref"),
            }
