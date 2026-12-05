"""SQL outbox adapter for the existing Specialist Agent loop.

Runs in the durable runner, independently of browser/Flask request lifetimes.
A host flock spans the entire loop. A prior launch is NEVER rerun after restart:
first quiesce that exact foreground process group, then save an interrupted run.
The claim secret lives in private Session storage, not HiRes, prompts or UI.
"""

import logging
import os
import shlex
import threading
import uuid
from pathlib import Path

from sqlalchemy import func, select

from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import canonical, now
from backend.services.runtime.mapcore_execution_bridge import MapCoreExecutionBridge, RuntimeClaim
from backend.services.session.mapcore_session_store import SessionStore
from backend.services.shared.performance_trace import span, traced_entry, traced_span

log = logging.getLogger(__name__)


def agent_loop(**kwargs):
    from backend.services.biolab.worker.worker_agent_loop_service import run_worker_agent_turn

    return run_worker_agent_turn(**kwargs)


def quiesce(specialist_id, run_id):
    """Stop only this run's process group, and verify it is gone. Fail closed."""
    from backend.services.biolab.worker.container_runtime_service import ContainerManager
    from docker.errors import NotFound

    client = ContainerManager._get_client()
    if client is None:
        return False
    try:
        container = client.containers.get(
            ContainerManager.get_specialist_container_name(specialist_id)
        )
    except NotFound:
        return True
    if container.status != "running":
        return True
    supervisor = Path(__file__).resolve().parents[2] / "tools/mapcore_process.py"
    command = (
        "python3 -c "
        + shlex.quote(supervisor.read_text())
        + " stop "
        + shlex.quote("/tmp/mapcore_" + run_id + ".pid")
    )
    # Analysis commands inherit the container's configured user. Forcing UID0
    # here cannot inspect UID1000 /proc/environ without CAP_SYS_PTRACE and must
    # not turn a completed non-root Run into endless exit-verification retries.
    # Keep the supervisor fail-closed on genuinely unreadable candidates; no
    # new privileges, blanket PermissionError suppression, or broad PID kills.
    return container.exec_run(["bash", "--noprofile", "--norc", "-c", command]).exit_code == 0


def review_outputs(bound, action_id, run_id, contract, output_paths, artifact_ids, summary):
    from backend.services.shared.openai_client_service import resolve_openai_route
    from backend.services.biolab.worker.worker_result_review_service import review_execution_result

    transport = SessionStore(bound).read("runtime:" + run_id, "transport")
    route = resolve_openai_route("worker", fallback_model="gpt-5-mini", binding=transport.get("model_binding"))
    from types import SimpleNamespace
    from backend.services.biolab.worker.worker_agent_loop_service import _OpenAICompleter
    def stopped():
        current = bound.tasks().read_control(action_id)
        return current.get('execution_run_id') != run_id or current['status'] != 'reviewing'
    def create(*, model, messages, **kwargs):
        complete = _OpenAICompleter(route['client'], model,
            codex_oauth=route['provider_type'] in {'openai_codex_oauth', 'claude_code'}, request_options=kwargs)
        content, _ = complete(messages, use_tools=False, should_stop=stopped)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))])
    review = review_execution_result(
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        model=route["model"],
        project_path=bound.project_path,
        action_id=action_id,
        instruction=contract["plan"].get("instruction") or contract["plan"].get("title", ""),
        completion_criteria=contract["plan"].get("completion_criteria", []),
        stdout="",
        stderr="",
        proposed_summary=summary,
        output_files=output_paths,
    )
    goal = review.get("goal_status")
    goal = goal if goal in {"met", "partially_met", "not_met"} else "partially_met"
    conclusion = (
        review.get("direct_answer")
        or "Outputs retained, but evidence review did not establish completion."
    )
    if review.get("limitations"):
        conclusion += "\nLimitations: " + "; ".join(review["limitations"])
    return bound.executions().review(
        action_id,
        run_id,
        actor=Actor("system", "observer-result-review"),
        goal_status=goal,
        conclusion=conclusion,
        artifact_ids=artifact_ids,
        request_id="runtime-review:" + run_id,
    )


@traced_entry("task_agent", persistent=True)
def run_one(
    project_path, action_id, run_id, *, capacity=2, loop=None, stop_process=None, reviewer=None
):
    bound = resolve(project_path)
    if not bound:
        raise ValueError("MapCore runner requires a live binding")
    files = bound.files()
    fs = files._filesystem()
    # Host lock is independent of short SQL transactions. Other workers simply
    # skip a locked run; nobody steals its claim based on an expired heartbeat.
    with fs.runner_lock("runtime_" + run_id):
        try:
            return _run_locked(bound, action_id, run_id, capacity, loop or agent_loop,
                               stop_process or quiesce, reviewer or review_outputs)
        except Exception:
            # A Cancel can race claim/contract validation/process acknowledgement,
            # before the main loop's stop monitor exists. Never launch it again.
            current = bound.tasks().current(action_id)[1]
            if current.get('execution_run_id') != run_id or not current.get('cancel_requested'):
                raise
            if current.get('runtime_active'):
                if not (stop_process or quiesce)(current['specialist_instance_id'], run_id):
                    raise RuntimeError('Cancel is waiting for verified process exit')
                transport = SessionStore(bound).read('runtime:' + run_id, 'transport')
                bridge = MapCoreExecutionBridge(bound.project_path,
                    RuntimeClaim(action_id, run_id, transport['owner'], transport['token']))
                _settle_calls(bridge)
                bridge.on_exit('interrupted', 'Run cancelled by user.', event_id='cancel-exit:' + run_id)
            return _finish_cancel(bound, action_id, run_id, {})


def _run_locked(bound, action_id, run_id, capacity, loop, stop_process, reviewer):
    private = SessionStore(bound)
    scope = "runtime:" + run_id
    transport = private.read(scope, "transport")
    if not transport:
        transport = {
            "token": uuid.uuid4().hex + uuid.uuid4().hex,
            "owner": "mapcore-runtime",
            "phase": "prepared",
            "created_at": now(),
        }
        private.write_many(scope, {"transport": transport})
    claim = RuntimeClaim(action_id, run_id, transport["owner"], transport["token"])
    bridge = MapCoreExecutionBridge(bound.project_path, claim)
    state, action = bound.tasks().current(action_id)
    if action.get("execution_run_id") != run_id:
        return
    if action.get('cancel_requested') and not action.get('runtime_active'):
        from .task_run_cancel_service import finalize
        return finalize(bound, action_id, run_id)
    if action["status"] == "reviewing":
        return _publish_review(bound, private, scope, action_id, run_id, transport, reviewer)
    if not action.get("runtime_active") and action["status"] not in {
        "confirmed",
        "queued_resources",
    }:
        return
    receipt = bridge.reserve(
        capacity=capacity, request_id="claim:" + run_id + ":" + uuid.uuid4().hex
    )
    if not receipt.get("claimed"):
        return receipt
    recovering = transport["phase"] != "prepared"
    if recovering:
        if not stop_process(action["specialist_instance_id"], run_id):
            raise RuntimeError(
                "Prior foreground process exit could not be verified; Runtime slot retained"
            )
        _settle_calls(bridge)
        if transport["phase"] == "exited":
            receipt = bridge.on_exit(
                transport["outcome"],
                transport.get("summary", ""),
                transport.get("output_paths", []),
                event_id="exit:" + run_id,
            )
            if receipt["status"] == "reviewing":
                return _publish_review(
                    bound, private, scope, action_id, run_id, transport, reviewer
                )
            return _finish_cancel(bound, action_id, run_id, receipt)
        if action["status"] != "queued":
            bridge.on_checkpoint(
                {
                    "next_step": "Inspect saved tool receipts and outputs; runner process was interrupted."
                },
                event_id="recovery-checkpoint:" + run_id,
            )
        receipt = bridge.on_exit(
            "interrupted",
            "Runner was interrupted. Prior calls and files are retained; use checkpoint continuation.",
            event_id="recovery-exit:" + run_id,
        )
        return _finish_cancel(bound, action_id, run_id, receipt)
    from backend.services.mapcore.store import MapCoreConflict
    contract = bridge.frozen_contract()
    # Freeze at launch, before any model request. Keep the selection for review
    # and process recovery; credential material never enters HiRes or prompts.
    try:
        if not transport.get("model_binding"):
            from backend.services.shared.openai_client_service import snapshot_model_route
            transport["model_binding"] = snapshot_model_route("worker")
            private.write_many(scope, {"transport": transport})
        bound.executions().bind_model(action_id, run_id, owner=claim.owner, token=claim.token,
            binding=transport["model_binding"], request_id="model-binding:" + run_id)
    except ValueError as exc:
        return bridge.on_exit('failed', 'Model selection stopped execution: ' + str(exc),
                              event_id='model-binding-failed:' + run_id)
    from backend.services.files.mapcore_content import verify_inputs, raw_input_snapshot
    from backend.services.session.task_reference_service import runtime_reference_context
    from backend.services.runtime.execution_context import evidence_context, plan_context
    try:
        with span("run.input_verification"):
            verify_inputs(bound.files(), contract)
            initial_raw_inputs = raw_input_snapshot(bound.files(), contract)
            reference_context = runtime_reference_context(bound.project_path, contract)
            handoff_context, handoff_freshness = evidence_context(bound, contract)
    except (OSError, ValueError, MapCoreConflict) as exc:
        return bridge.on_exit('failed', 'Input verification stopped execution: ' + str(exc), event_id='input-check:' + run_id)
    continuation = bridge.continuation_context()
    transport.update(phase="launching", contract=contract, worker_id=action["worker_id"], raw_input_stat=initial_raw_inputs)
    if handoff_freshness is not None:
        transport["handoff_freshness"] = handoff_freshness
    private.write_many(scope, {"transport": transport})
    # Created after claim; never overwrite a previous attempt or follow a link.
    output = bound.files()._filesystem().path(contract["output_dir"], internal=bool(contract.get("publication")))
    output.mkdir(parents=True, exist_ok=True)
    for name in ("scripts", "tables", "plots", "objects"):
        (output / name).mkdir(exist_ok=True)
    # Current containers run analysis as uid/gid 1000. Limit chmod to freshly
    # reserved output directories; never chmod input datasets or other tasks.
    uid, gid = int(os.getenv("MAPCORE_OUTPUT_UID", "1000")), int(
        os.getenv("MAPCORE_OUTPUT_GID", "1000")
    )
    if os.geteuid() == 0:
        for path in (output, *(output / n for n in ("scripts", "tables", "plots", "objects"))):
            os.chown(path, uid, gid)
    bridge.on_started(run_id, event_id="started:" + run_id)
    done = threading.Event()
    cancelled = threading.Event()

    def stopping():
        current = bound.tasks().read_control(action_id)
        return (
            current.get("execution_run_id") != run_id
            or current["status"] == "stopping"
            or cancelled.is_set()
        )

    def paused():
        current = bound.tasks().read_control(action_id)
        if current.get("execution_run_id") != run_id:
            return False  # The stop predicate rejects the stale Run.
        if current["status"] == "running" and current.get("pause_requested"):
            token = current["pause_token"]
            bridge.on_paused(token, event_id="paused:" + token)
            return True
        return current["status"] == "paused"

    def watch():
        while not done.wait(0.5):
            try:
                if stopping():
                    cancelled.set()
                    stop_process(action["specialist_instance_id"], run_id)
                    return
            except Exception:
                # Lost authority/storage is not permission to keep executing.
                cancelled.set()
                stop_process(action["specialist_instance_id"], run_id)
                return

    monitor = threading.Thread(target=watch, daemon=True)
    monitor.start()

    def on_tool(phase, call):
        bridge.on_tool_call(
            phase, call, event_id="tool:" + run_id + ":" + call["call_id"] + ":" + phase
        )
        if phase in {"completed", "failed"}:
            bridge.on_checkpoint(
                {
                    "last_call_id": call["call_id"],
                    "next_step": "Continue after the saved tool result; check its success before selecting the next operation.",
                },
                event_id="checkpoint:" + run_id + ":" + call["call_id"],
            )

    from .execution_profile import is_source_first_contract
    source_first = is_source_first_contract(contract)
    message = (
        ("Execute the original request within the confirmed Run protocol. "
         if source_first else
         "Execute this human-confirmed contract. Requirements are binding; advisory steps and unverified assumptions have separate roles. "
         if contract.get("contract_schema_version") == 2 else "Execute only this human-confirmed frozen plan. ")
        + "Do not request another task card. "
        "Write results only under /workspace/project_data/" + contract["output_dir"] + ". "
        "Read actual results and answer the task; do not treat writing a report as completion. "
        "Do not start detached/background processes.\n" + plan_context(contract) + reference_context + handoff_context
    )
    if contract.get("source_request"):
        message += (("\n=== ORIGINAL REQUEST (verbatim; authoritative for the question, answer meaning, explicit methods, constraints and format) ===\n"
                     if source_first else "\n=== ORIGINAL REQUEST (verbatim; authoritative for constraints and output format) ===\n")
                    + contract["source_request"] + "\n=== END ORIGINAL REQUEST ===\n")
    if continuation:
        message += "\nSaved continuation:\n" + canonical(continuation)
    if contract.get("publication"):
        message += (
            "\nThis is an isolated Task Run working directory. File Service will publish reviewed files to "
            "/workspace/project_data/" + contract["result_output_dir"] + ". Do not write there yourself. "
            "Use relative figure/report links and scripts that derive output paths from their location, "
            "not hard-coded .work paths, so deliverables remain usable after publication. "
            "Only generate this change's deliverables; do not copy unrelated prior outputs. "
            + ("You may regenerate same-named deliverables within the confirmed result directory as needed by this plan. "
               "File Service verifies the Run's original destination state and backs up replaced files. "
               if contract["publication"].get("mode") == "task_scope" else
               "Existing destination files may only be replaced if listed here: " + canonical(contract["publication"]["replace"]) + ". ")
            + "File Service, not your code, performs these approved removals: "
            + canonical(contract["publication"]["remove"])
        )

    def verify_completion(paths):
        # Finish stays inside the active loop until both real-file ownership
        # and the opt-in analysis evidence pass. No second model turn/reviewer
        # is needed for the bounded consistency check.
        files = bound.files()
        completion = files.verify_run_completion(action_id, run_id, paths=paths)
        if "analysis_selection_policy" in contract:
            from .analysis_run_verification import verify_run_analysis

            completion["analysis_selection_receipt"] = verify_run_analysis(files, contract, completion, claim=claim)
        return completion

    def verify_source_finish(completion, submission):
        from .source_first_verification import verify_source_first
        return verify_source_first(bound.files(), contract, completion, submission=submission)

    def conditional_summary(completion):
        from .source_conditional_finish import verified_summary
        return verified_summary(bound.files(), contract, completion)

    try:
        result = loop(
            worker_id=action["worker_id"],
            worker=None,
            user_message=message,
            roster_entry_id="mapcore--" + run_id,
            specialist_instance_id=action["specialist_instance_id"],
            mode="project-execution",
            work_dir=bound.project_path,
            project_path=bound.project_path,
            container_workdir="/workspace/project_data",
            pidfile="/tmp/mapcore_" + run_id + ".pid",
            should_stop=stopping,
            should_pause=paused,
            on_tool_event=on_tool,
            on_progress=lambda message: log.info('MapCore model progress run=%s %s', run_id, message)
                if message.startswith(('Model request:', 'Agent loop: thinking')) else None,
            gateway_context={
                "_mapcore_runtime_claim": claim,
                "execution_action_id": action_id,
                "execution_run_id": run_id,
                "execution_session_id": state["session_id"],
                "_model_binding": transport["model_binding"],
                "_execution_engine_version": contract.get("execution_engine_version", "legacy"),
                "_execution_project_id": bound.project_id,
                "_execution_contract": contract,
                "_verify_source_finish": verify_source_finish,
                "_conditional_finish_summary": conditional_summary,
                "_execution_evidence_freshness": handoff_freshness,
                "_record_execution_decision": lambda **decision: bound.executions().record_execution_decision(
                    action_id, run_id, owner=claim.owner, token=claim.token, **decision),
                "_record_assumption_resolutions": lambda **decision: bound.executions().record_assumption_resolutions(
                    action_id, run_id, owner=claim.owner, token=claim.token,
                    handoff_freshness=handoff_freshness, **decision),
            },
            completion_verifier=verify_completion,
        )
    except Exception as exc:
        result = {"success": False, "reply": "Execution interrupted: " + str(exc)[:2000]}
    finally:
        done.set()
        monitor.join(timeout=3)
    if not stop_process(action["specialist_instance_id"], run_id):
        raise RuntimeError("Foreground process exit cannot be verified; Runtime slot retained")
    _settle_calls(bridge)
    try:
        verify_inputs(bound.files(), contract)
        if raw_input_snapshot(bound.files(), contract) != initial_raw_inputs:
            raise MapCoreConflict('Raw input metadata changed while the task was running')
    except (OSError, ValueError, MapCoreConflict) as exc:
        result = {**result, 'success': False, 'reply': 'Input changed during execution; outputs retained but not accepted. ' + str(exc)}
    bridge.on_checkpoint(
        {"next_step": result.get("reply", "")[:10000]}, event_id="final-checkpoint:" + run_id
    )
    paths = [
        p.relative_to(Path(bound.project_path)).as_posix()
        for p in output.rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and not any(part.startswith(".") for part in p.relative_to(output).parts)
    ]
    completion = result.get("task_completion")
    if completion and completion.get("status") == "completed":
        # Publish exactly the deliverables the agent read/checked and File
        # Service verified, not an unrelated temporary file found by rglob.
        paths = completion["output_paths"]
    if len(paths) > 1000:
        result = {
            **result,
            "success": False,
            "reply": "More than 1000 output files; outputs retained for explicit review.",
        }
        paths = paths[:1000]
    outcome = (
        "interrupted"
        if stopping() or result.get("stopped") or result.get("termination_reason") == "step_limit"
        else "succeeded" if result.get("success") else "failed"
    )
    transport.update(
        phase="exited", summary=result.get("reply", ""), output_paths=paths, outcome=outcome,
        task_completion=completion,
    )
    private.write_many(scope, {"transport": transport})
    receipt = bridge.on_exit(outcome, result.get("reply", ""), paths, event_id="exit:" + run_id)
    if receipt["status"] == "reviewing":
        return _publish_review(bound, private, scope, action_id, run_id, transport, reviewer)
    return _finish_cancel(bound, action_id, run_id, receipt)


def _finish_cancel(bound, action_id, run_id, receipt):
    from .task_run_cancel_service import finalize
    return finalize(bound, action_id, run_id) or receipt


def _settle_calls(bridge):
    offset = 0
    while True:
        trace = bridge.executions.trace(
            bridge.claim.action_id, bridge.claim.execution_run_id, offset=offset, limit=100
        )
        for call in trace["calls"]:
            if call["status"] == "running":
                bridge.on_tool_call(
                    "failed",
                    {
                        "call_id": call["call_id"],
                        "exit_code": None,
                        "result": "Foreground process exited without a complete tool receipt; side effects are uncertain.",
                    },
                    event_id="settle:" + bridge.claim.execution_run_id + ":" + call["call_id"],
                )
        if len(trace["calls"]) < 100:
            break
        offset += 100


@traced_span("publishing.total")
def _publish_review(bound, private, scope, action_id, run_id, transport, reviewer):
    from .mapcore_acceptance import ensure_acceptance
    try:
        accepted = ensure_acceptance(bound, private, scope, action_id, run_id, transport)
    except Exception:
        current = bound.tasks().current(action_id)[1]
        if current.get("execution_run_id") != run_id or current["status"] != "reviewing":
            return _finish_cancel(bound, action_id, run_id,
                {"status": current["status"], "execution_run_id": run_id}) if current.get("execution_run_id") == run_id else {
                    "status": current["status"], "execution_run_id": run_id}
        raise
    if not accepted:
        check = transport.get("acceptance_check") or bound.store.get_entity(
            bound.project_id, "execution_run", action_id + ":" + run_id)["payload"].get("acceptance_check", {})
        return bound.executions().review(action_id, run_id,
            actor=Actor("system", "observer-result-review"), goal_status="partially_met",
            conclusion="Outputs retained in the private Run workspace; not published. Original-request acceptance "
                + check.get("status", "failed") + ": " + check.get("detail", ""),
            artifact_ids=[], request_id="acceptance-blocked:" + run_id)
    row = bound.store.get_entity(bound.project_id, "execution_run", action_id + ":" + run_id)
    if row["payload"].get("pending_review"):
        return _publish_task_unit(bound, action_id, run_id, transport["contract"])
    if not transport.get("output_paths"):
        return bound.executions().review(
            action_id,
            run_id,
            actor=Actor("system", "observer-result-review"),
            goal_status="not_met",
            conclusion="The process exited without verifiable output artifacts. Last Task Agent response: "
                + str(transport.get("summary") or "No result summary was supplied.")[:10000],
            artifact_ids=[],
            request_id="no-outputs:" + run_id,
        )
    published = {"artifact_ids": []}
    try:
        published = bound.files().publish_outputs(
            action_id, run_id, paths=transport.get("output_paths", []), request_id="publish:" + run_id
        )
        # A receipt is idempotent, not a fresh availability check. Repair an
        # erroneous watcher invalidation only after File Service verifies the
        # original bytes. Real deletions/edits must fail the evidence gate.
        unavailable = [key for key in published["artifact_ids"]
            if bound.store.get_entity(bound.project_id, "artifact", key)["payload"].get("availability") != "available"]
        if unavailable and not all(item["available"] for item in
                bound.files().revalidate_artifacts(unavailable, restore_unavailable=True)):
            raise ValueError("Reported output content is missing or differs from the verified execution")
        completion = transport.get("acceptance_completion") or transport.get("task_completion")
        if completion and reviewer is review_outputs:
            # The Task Agent already read/checked outputs in its own loop.
            # Verify its server-issued receipt against registered real bytes,
            # without launching a second, independent LLM Review.
            if (completion.get("status") != "completed" or not completion.get("verified")
                    or completion.get("action_id") != action_id
                    or completion.get("execution_run_id") != run_id):
                raise ValueError("Completion receipt does not belong to this Task Run")
            claimed = {p["path"]: p for p in completion["verified_outputs"]}
            with bound.store.read_snapshot() as conn:
                records = [bound.store._entity(conn, bound.project_id, "artifact", key)
                           for key in published["artifact_ids"]]
            actual = {record["payload"]["path"]: record["payload"] for record in records}
            if set(claimed) != set(actual) or any(
                    any(actual[path].get(k) != stamp.get(k) for k in ("sha256", "bytes"))
                    for path, stamp in claimed.items()):
                raise ValueError("Deliverables changed after finish_task verified them")
            reviewed = bound.executions().review(
                action_id, run_id, actor=Actor("system", "observer-result-review"), goal_status="met",
                conclusion=transport["summary"], artifact_ids=published["artifact_ids"],
                request_id="verified-completion:" + run_id,
            )
        else:
            # Historical Runs and test-injected reviewers remain compatible.
            reviewed = reviewer(
                bound, action_id, run_id, transport["contract"], transport.get("output_paths", []),
                published["artifact_ids"], transport.get("summary", ""),
            )
        if reviewed.get("status") == "reviewing" and transport["contract"].get("publication"):
            return _publish_task_unit(bound, action_id, run_id, transport["contract"])
        if reviewed.get("status") == "completed":
            _request_aim_acceptance(
                bound, action_id, run_id, transport["contract"], published["artifact_ids"]
            )
        return reviewed
    except Exception as exc:
        current = bound.tasks().current(action_id)[1]
        if current.get('execution_run_id') != run_id or current['status'] != 'reviewing':
            return {"status": current['status'], "execution_run_id": run_id}
        log.exception("Result review unavailable: %s", run_id)
        # Provider retries already happen inside its adapter. Do not silently
        # keep a card running forever, or label file creation scientific success.
        evidence = []
        for key in published["artifact_ids"]:
            artifact = bound.store.get_entity(bound.project_id, "artifact", key)
            data = (artifact or {}).get("payload", {})
            if artifact and not artifact["deleted"] and data.get("availability") == "available" \
                    and data.get("producer_action_id") == action_id and data.get("producer_execution_run_id") == run_id:
                evidence.append(key)
        return bound.executions().review(
            action_id,
            run_id,
            actor=Actor("system", "observer-result-review"),
            goal_status="partially_met",
            conclusion="Execution exited, but result verification did not complete. Inspect the saved outputs before accepting completion. Reason: " + str(exc)[:2000],
            artifact_ids=evidence,
            request_id="review-unavailable:" + run_id,
        )


@traced_span("file.publish")
def _publish_task_unit(bound, action_id, run_id, contract):
    from backend.services.files.task_unit_publication import publish
    row = bound.store.get_entity(bound.project_id, "execution_run", action_id + ":" + run_id)
    if not row["payload"].get("publication_completed"):
        try:
            publish(bound.files(), action_id, run_id)
        except BlockingIOError:
            # A different recovery worker owns the publication lock. Contention
            # is not a failed publication and must not overwrite its progress.
            return {"status": "reviewing", "execution_run_id": run_id}
        except Exception as exc:
            # A durable partial publication must keep its lease and can be
            # recovered by File Service, without another model request/run.
            log.exception("Task Unit publication blocked: %s", run_id)
            from backend.services.mapcore.store import fingerprint
            key = "mpublish_" + fingerprint([bound.project_id, action_id, run_id])[:40]
            journal = bound.store.get_entity(bound.project_id, "file_operation", key)
            data = (journal or {}).get("payload", {})
            retry = bool(data.get("auto_retry"))
            status = "reviewing" if retry else "needs_attention"
            summary = ("Result publication will retry; computation is finished. " if retry else
                       "Task outputs are verified, but publication is blocked: ") + str(exc)[:2000]
            changes = {"status": status, "summary": summary,
                       "publication_status": "retrying" if retry else "blocked",
                       "publication_error": str(exc)[:2000], "publication_retry_at": data.get("next_retry_at", "")}
            with bound.store.transaction(bound.project_id) as tx:
                task, current = bound.executions()._run(tx.conn, action_id, run_id)
                if (task["payload"].get("execution_run_id") != run_id
                        or current["payload"].get("publication_completed")):
                    return {"status": current["payload"]["status"], "execution_run_id": run_id}
                if any(current["payload"].get(k) != v for k, v in changes.items()):
                    bound.executions()._save(tx, task, current, {**current["payload"], **changes},
                        actor=Actor("system", "mapcore-file-service"),
                        operation=key + ":blocked:" + fingerprint([current["revision"], changes]))
            return {"status": status, "publication_error": str(exc)}
    row = bound.store.get_entity(bound.project_id, "execution_run", action_id + ":" + run_id)
    pending = row["payload"]["pending_review"]
    conclusion = pending["conclusion"].replace(contract["output_dir"], contract["result_output_dir"])
    reviewed = bound.executions().review(action_id, run_id, actor=Actor("system", "observer-result-review"),
        goal_status="met", conclusion=conclusion, artifact_ids=row["payload"]["published_artifact_ids"],
        request_id="published-review:" + run_id)
    if reviewed["status"] == "completed":
        _request_aim_acceptance(bound, action_id, run_id, contract, row["payload"]["published_artifact_ids"])
    return reviewed


def _request_aim_acceptance(bound, action_id, run_id, contract, artifacts):
    targets = contract["plan"].get("target_milestone_ids", [])
    action = bound.tasks().current(action_id)[1]
    for target in targets:
        try:
            goal = bound.goals().view(action["specialist_instance_id"])
            aim = next(
                (
                    a
                    for a in goal["milestones"]
                    if target in {a.get("milestone_id"), a.get("map_entity_id"), a.get("id")}
                ),
                None,
            )
            if not aim or aim.get("status") not in {"pending", "in_progress"}:
                continue
            bound.goals().request_completion(
                specialist_id=action["specialist_instance_id"],
                aim_id=target,
                artifact_ids=artifacts[:50],
                conclusion=action["summary"][:6000],
                actor=Actor(
                    "specialist", action["specialist_instance_id"], execution_run_id=run_id
                ),
                expected_version=goal["map_version"],
                request_id="run-aim:" + run_id + ":" + target,
            )
        except Exception:
            # Aim edits may race. Task scientific result remains true; never
            # fabricate acceptance or overwrite a user's concurrent aim edit.
            log.exception("Aim completion request requires retry: %s", target)


def candidates(store):
    with store.read_snapshot() as conn:
        return [
            dict(r)
            for r in conn.execute(
                select(db.projects.c.source_path, db.dispatches.c.action_id, db.dispatches.c.run_id)
                .join(db.dispatches, db.dispatches.c.project_id == db.projects.c.project_id)
                .where(
                    db.projects.c.authority == "mapcore",
                    (db.dispatches.c.status != "finished")
                    | db.dispatches.c.run_id.in_(
                        select(db.entities.c.payload["execution_run_id"].as_string())
                        .where(
                            db.entities.c.project_id == db.projects.c.project_id,
                            db.entities.c.entity_type == "task",
                            ((db.entities.c.status == "reviewing")
                             & (func.coalesce(db.entities.c.payload['publication_retry_at'].as_string(), '') <= now()))
                            | (db.entities.c.payload['cancel_requested'].as_boolean() == True),
                            db.entities.c.deleted.is_(False),
                        )
                        .correlate(db.projects)
                    ),
                )
            ).mappings()
        ]


def file_candidates(store):
    """Task publications have one scheduler: run_one, not the file pool too."""
    with store.read_snapshot() as conn:
        return [dict(row) for row in conn.execute(
            select(db.projects.c.source_path, db.entities.c.entity_id)
            .join(db.entities, db.entities.c.project_id == db.projects.c.project_id)
            .where(db.projects.c.authority == "mapcore",
                   db.entities.c.entity_type == "file_operation",
                   db.entities.c.status.in_(["ready", "recovery_required"]),
                   db.entities.c.payload['operation'].as_string() != 'publish')
            .order_by(db.entities.c.updated_at).limit(50)
        ).mappings()]


def serve(stop_event, app_context_factory):
    """Bounded concurrency; SQL claims additionally enforce per-Specialist slots."""
    from concurrent.futures import ThreadPoolExecutor
    from backend.services.mapcore.store import configured_store

    capacity = max(1, int(os.getenv("MAPCORE_MAX_RUNS", "4")))
    pool = ThreadPoolExecutor(max_workers=capacity)
    file_pool = ThreadPoolExecutor(max_workers=1)
    running = {}
    file_running = {}
    reconcile_pool = ThreadPoolExecutor(max_workers=1)
    reconcile_future = None
    import time

    from backend.services.files.mapcore_watch import WatchManager
    file_watches = WatchManager()
    file_attempts = {}

    def execute(row):
        try:
            with app_context_factory():
                run_one(
                    row["source_path"],
                    row["action_id"],
                    row["run_id"],
                    capacity=max(1, int(os.getenv("MAPCORE_SPECIALIST_SLOTS", "2"))),
                )
        except BlockingIOError:
            pass  # Another runner holds the complete-loop lock.
        except Exception:
            log.exception("MapCore run needs retry/recovery: %s", row["run_id"])

    def execute_file(row):
        try:
            with app_context_factory():
                bound = resolve(row["source_path"])
                if bound:
                    bound.files().execute(row["entity_id"])
        except BlockingIOError:
            pass
        except Exception:
            log.exception("MapCore file change needs recovery: %s", row["entity_id"])

    def reconcile():
        with app_context_factory():
            file_watches.tick(configured_store())

    try:
        while not stop_event.wait(2):
            running = {k: v for k, v in running.items() if not v.done()}
            file_running = {k: v for k, v in file_running.items() if not v.done()}
            try:
                if reconcile_future is None or reconcile_future.done():
                    reconcile_future = reconcile_pool.submit(reconcile)
                for row in candidates(configured_store()):
                    if row["run_id"] not in running and len(running) < capacity:
                        running[row["run_id"]] = pool.submit(execute, row)
                if not file_running:
                    queued = file_candidates(configured_store())
                    for row in queued:
                        key = row["entity_id"]
                        if time.monotonic() - file_attempts.get(key, -60) < 30:
                            continue
                        file_attempts[key] = time.monotonic()
                        file_running[key] = file_pool.submit(execute_file, dict(row))
                        break
            except Exception:
                log.exception("MapCore outbox unavailable; no new execution dispatched")
                stop_event.wait(5)
    finally:
        pool.shutdown(wait=True)
        file_pool.shutdown(wait=True)
        reconcile_pool.shutdown(wait=True)
        file_watches.close()
