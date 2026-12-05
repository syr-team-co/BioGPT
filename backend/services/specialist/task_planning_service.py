"""Specialist-owned task change proposals. Planning is read-only, never approval.

Changes are discussed in the ordinary Specialist Chat, not a second AI session.
Drafts live beside trusted task metadata, not in the editable result directory.
"""
from __future__ import annotations

import json
from pathlib import Path
from backend.services.mapcore import binding as map_binding
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import fingerprint as map_fingerprint

from backend.services.files import task_bundle_service as bundles
from backend.services.files import task_revision_service as revisions
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.session.specialist_chat_run_service import (
    specialist_chat_run_service as jobs,
)


def _draft_path(project, action_id, run_id):
    return bundles._store(project) / bundles._key(action_id) / "planning" / (bundles._key(run_id) + ".json")


def action_snapshot(project, state, *, session_cache=None):
    """Read Session without get_execution_session's migration/file creation."""
    bound = map_binding.resolve(project)
    if bound:
        return bound.tasks().current(state["action_id"])[1]
    from backend.services.biolab.workspace import workspace_paths as paths
    if not state.get("session_id"):
        return None
    cache = session_cache if session_cache is not None else {}
    session_id = state["session_id"]
    if session_id not in cache:
        root = Path(paths.biolab_dir(project)).resolve()
        legacy = root / paths.EXECUTION_SESSIONS_DIR
        base = legacy if legacy.is_dir() else root / paths.SESSIONS_DIR / "execution"
        path = base / paths._execution_session_dir_name(session_id) / paths.EXECUTION_SESSION_FILE
        path = bundles.safe_path(project, path.relative_to(Path(project).resolve()).as_posix(), internal=True)
        session = bundles.read_json(path)
        normalized = sessions._normalize_execution_session_actions(session) if session else {}
        cache[session_id] = {action['action_id']: action for action in normalized.get('actions', [])}
    return cache[session_id].get(state["action_id"])


def current(project, action_id, *, refresh=True, session_cache=None):
    bound = map_binding.resolve(project)
    if bound:
        return bound.tasks().current(action_id)
    state = (bundles.read_task(project, action_id, refresh=True) if refresh else
             bundles.read_json(bundles._state_path(project, action_id)))
    if not state or state.get("deleted") or state.get("merged_into_action_id") or state.get("merge_operation_id"):
        raise ValueError("Task is missing, deleted or merged")
    if not refresh:
        # Match read_task's portable-plan validation without saving its refresh,
        # adopting legacy metadata, or touching results during UI polling.
        raw = bundles.read_json(bundles.safe_path(project, state["root_dir"]) / "task_card.json")
        if not raw:
            raise ValueError("Task folder or task_card.json is missing; refresh folders or rebind its location")
        if raw.get("action_id") != action_id:
            raise ValueError("action_id was changed; use Import copy to create a new task")
        digest = bundles.plan_hash(bundles.validate_plan(raw))
        if digest != state.get("plan_hash"):
            state = {**state, "plan_hash": digest, "plan_version": int(state["plan_version"]) + 1}
    elif state.get("file_error"):
        raise ValueError(state["file_error"])
    action = (sessions.get_execution_action(project, state["session_id"], action_id) if refresh else
              action_snapshot(project, state, session_cache=session_cache))
    if not action:
        raise ValueError("Task Session is missing")
    return state, action


def check_editable(action, operation):
    if action.get("status") in bundles.BUSY and action.get("pause_state") != "paused":
        raise ValueError("Pause the task and wait for it to actually stop before changing its plan")
    if operation == "regenerate" and action.get("status") != "awaiting_confirmation":
        raise ValueError("Regenerate planning is only available before execution")


def _assert_base(state, action, draft):
    if state.get("action_id") != draft.get("action_id") or action.get("action_id") != draft.get("action_id"):
        raise ValueError("Proposal belongs to a different task")
    if state.get("planning_run_id") != draft["run_id"]:
        raise ValueError("This proposal was superseded; review the latest proposal")
    # Session is authoritative for run identity, including its normalized legacy
    # IDs. The optional bundle pointer is only a projection and may be absent.
    if (action.get("version") != draft["action_version"]
            or action.get("execution_run_id") != draft["execution_run_id"]
            or state.get("plan_version") != draft["plan_version"]
            or state.get("plan_hash") != draft["plan_hash"]):
        raise ValueError("Task changed while planning; regenerate the proposal before accepting")


def assert_base(project, draft):
    state, action = current(project, draft["action_id"])
    _assert_base(state, action, draft)
    check_editable(action, draft["operation"])
    return state, action




def validate_proposal(value, previous, operation):
    compact = revisions.proposal_view(value)
    summary, strategy = compact.get("change_summary"), compact.get("execution_strategy")
    if not isinstance(summary, str) or not summary.strip() or ("execution_strategy" in value and len(summary) > 2000):
        raise ValueError("change_summary must briefly explain the changed and unchanged scope (1-2000 characters)")
    if strategy not in {"reuse", "rebuild"}:
        raise ValueError("execution_strategy must be reuse or rebuild")
    legacy = {}
    if "scale" in value and "execution_strategy" not in value:
        # Old drafts remain usable; do not ask new models to fill these lists.
        for key in ("reuse", "recompute", "add", "replace", "delete"):
            rows = value.get(key)
            if not isinstance(rows, list) or len(rows) > 80 or not all(isinstance(x, str) and len(x) <= 2000 for x in rows):
                raise ValueError(f"Specialist proposal needs a bounded {key} list")
        legacy = {k: value[k] for k in ("scale", "reason", "reuse", "recompute", "add", "replace", "delete")}
    plan = bundles.validate_plan(value.get("plan"))
    if len(json.dumps(value, ensure_ascii=False)) > 60000:
        raise ValueError("Planning proposal is too large")
    if not all(isinstance(step, str) and step.strip() for step in plan["specialist_plan"]):
        raise ValueError("Specialist plan steps must be non-empty text")
    for key in ("inputs", "expected_outputs", "completion_criteria"):
        if not isinstance(plan.get(key), list) or not all(isinstance(x, str) for x in plan[key]):
            raise ValueError(f"Plan needs a {key} list")
    from backend.services.session.plan_input_paths import normalize_input_paths
    plan["inputs"] = normalize_input_paths(plan["inputs"])
    for key in ("target_milestone_ids", "resource_request"):
        if key not in plan and key in previous:
            plan[key] = previous[key]
    # Output location, identity, intent and edition belong to Session, not the model.
    for key in ("execution_intent", "base_execution_run_id", "change_summary"):
        plan.pop(key, None)
    plan["execution_mode"] = "tool_loop"
    assessment = {**legacy, "change_summary": summary.strip(), "execution_strategy": strategy}
    plan["change_assessment"] = assessment
    plan["change_summary"] = summary.strip()
    if previous["status"] in {"completed", "failed", "needs_attention"} and strategy == "reuse":
        plan.update(execution_intent="revise", base_execution_run_id=previous["execution_run_id"])
    elif previous["status"] != "awaiting_confirmation" and strategy == "reuse":
        plan.update(execution_intent="resume", base_execution_run_id=previous["execution_run_id"])
    else:
        plan["execution_intent"] = "rerun"
    return {**assessment, "plan": plan}


def chat_context(project, action_id, operation="modify", *, expected_version=None, specialist_instance_id=""):
    bound = map_binding.resolve(project)
    if bound:
        return bound.tasks().chat_context(action_id, operation=operation,
            expected_version=expected_version, specialist_instance_id=specialist_instance_id)
    state, action = current(project, action_id)
    if operation not in {"modify", "regenerate"}:
        raise ValueError("Unsupported planning operation")
    check_editable(action, operation)
    if expected_version is not None and action["version"] != int(expected_version):
        raise ValueError("Task changed; reopen Modify to load the current plan")
    if specialist_instance_id and state.get("specialist_instance_id") != specialist_instance_id:
        raise ValueError("Ask the Specialist assigned to this task to modify it")
    session = sessions.get_execution_session(project, state["session_id"])
    metadata = session.get("metadata") or {}
    draft = bundles.read_json(_draft_path(project, action_id, state["planning_run_id"])) if state.get("planning_run_id") else {}
    pending_proposal = None
    if draft.get("status") == "ready":
        try:
            _assert_base(state, action, draft)
            pending_proposal = revisions.proposal_view(draft.get("proposal") or {})
        except (ValueError, KeyError):
            pass  # Keep stale drafts available in Review, not as the current Chat plan.
    return {"action_id": action_id, "task_no": state.get("task_no"), "title": action.get("title"),
        "expected_action_version": action["version"], "operation": operation, "plan": state["plan"],
        "task_status": action["status"], "current_outputs": action.get("output_files", [])[:60],
        "last_result": str(action.get("summary") or "")[:8000],
        "pending_proposal": pending_proposal,
        "worker": {"worker_id": state["worker_id"], "worker_type": state["worker_type"],
            "worker_name": metadata.get("worker_name") or state["worker_type"],
            "roster_entry_id": metadata.get("roster_entry_id"),
            "specialist_instance_id": state.get("specialist_instance_id")}}


def start(project, action_id, data, app):
    """Compatibility entry: dispatch a visible ordinary Chat turn, never another planner."""
    from backend.routes import worker_routes as routes
    context = chat_context(project, action_id, data.get("operation", "modify"),
                           expected_version=int(data.get("expected_action_version") or 0))
    request_text = str(data.get("request") or "").strip()[:12000]
    if not request_text and context["operation"] == "modify":
        raise ValueError("Describe the requested change in Specialist Chat")
    text = f"{'Regenerate plan' if context['operation'] == 'regenerate' else 'Modify task'} {context['task_no']}: {request_text or 'Update and save the Task Plan for the current requirements. Do not start execution; I will select Run when ready.'}"
    payload = {**context["worker"], "folder": project, "message": text,
               "task_plan_context": {k: context[k] for k in ("action_id", "expected_action_version", "operation")}}
    with app.test_request_context("/api/worker/chat/runs", method="POST", json=payload):
        response, status = routes.start_worker_chat_run_endpoint()
    result = response.get_json()
    if status != 202:
        raise ValueError(result.get("msg") or "Unable to start Specialist Chat")
    return result["data"]["run"]


def submit_proposal(project, action_id, *, specialist_instance_id, expected_version, proposal,
                    operation="modify", request_text="", chat_run_id="", chat_session_id="",
                    reference_sources=None, reference_messages=None, source_request=None, chat_scope=""):
    """Save requested planning changes; MapCore needs no separate adoption step."""
    import hashlib
    import uuid
    from backend.services.session.plan_submission_service import validate_submission
    if not specialist_instance_id:
        raise ValueError("A bound Specialist is required")
    bound = map_binding.resolve(project)
    if bound:
        from backend.services.session.task_handoff_bridge import prepare_handoff
        handoff = prepare_handoff(project, (proposal or {}).get("plan") or {},
            specialist_id=specialist_instance_id, chat_scope=chat_scope,
            chat_run_id=chat_run_id, chat_session_id=chat_session_id,
            reference_messages=reference_messages)
        from backend.services.session.task_reference_service import resolve_sources
        chat_references = resolve_sources(project, reference_sources or [], reference_messages,
                                          chat_session_id=chat_session_id)
        request_parts = [action_id, expected_version, proposal, operation, request_text]
        if source_request:
            request_parts.append(source_request)
        request_id = chat_run_id or map_fingerprint(request_parts)
        return bound.tasks().save_plan(action_id,
            actor=Actor("specialist", specialist_instance_id, chat_session_id), expected_version=expected_version,
            proposal=proposal, operation=operation, request_text=request_text,
            chat_run_id=chat_run_id, request_id=request_id, chat_references=chat_references,
            source_request=source_request, handoff_bundle=handoff)
    from backend.services.mapcore.execution_semantics import is_v2
    if is_v2((proposal or {}).get("plan")):
        raise ValueError("Execution contract v2 requires a MapCore project; no plan was saved")
    if reference_sources:
        raise ValueError("Chat reference binding requires a MapCore Task; no plan was saved")
    with bundles.transaction(project):
        state, action = current(project, action_id)
        chat_context(project, action_id, operation, expected_version=expected_version,
                     specialist_instance_id=specialist_instance_id)
        if not isinstance(proposal, dict):
            raise ValueError("Submit the complete proposal: change_summary, execution_strategy (reuse or rebuild), and plan. No background AI is called.")
        clean = dict(proposal)
        clean["plan"] = validate_submission({"plan": clean.get("plan")})
        validated = validate_proposal(clean, action, operation)
        fingerprint = hashlib.sha256(json.dumps(validated, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        previous = bundles.read_json(_draft_path(project, action_id, state["planning_run_id"])) if state.get("planning_run_id") else {}
        if (previous.get("source") == "specialist_chat" and previous.get("status") == "ready"
                and previous.get("proposal_hash") == fingerprint):
            assert_base(project, previous)
            record_change(project, previous, "change_proposed", actor_id=previous.get("actor_id") or f"specialist:{specialist_instance_id}")
            return {"ok": True, "status": "proposal_ready", "action_id": action_id,
                    "planning_run_id": previous["run_id"], "task_no": state["task_no"],
                    "message": "The same proposal is already saved for human review. Nothing ran."}
        draft_id = "proposal_" + uuid.uuid4().hex
        draft = {"source": "specialist_chat", "chat_run_id": chat_run_id, "action_id": action_id,
            "action_version": action["version"], "execution_run_id": action.get("execution_run_id"),
            "plan_version": state["plan_version"], "plan_hash": state["plan_hash"],
            "operation": operation, "request": str(request_text)[:12000], "run_id": draft_id,
            "status": "ready", "proposal": validated, "proposal_hash": fingerprint,
            "created_at": bundles.now(), "actor_id": f"specialist:{specialist_instance_id}",
            "base_plan": state["plan"], "base_output_dir": action.get("output_dir"),
            "plan_diff": revisions.plan_diff(state["plan"], validated["plan"], root_dir=state.get("root_dir", ""),
                before_output_dir=action.get("output_dir", ""))}
        bundles.write_json(_draft_path(project, action_id, draft_id), draft)
        state["planning_run_id"] = draft_id
        bundles._save_state(project, state)
        if previous.get("status") == "ready":
            bundles.write_json(_draft_path(project, action_id, previous["run_id"]),
                {**previous, "status": "superseded", "superseded_by": draft_id})
            record_change(project, previous, "change_superseded", actor_id=draft["actor_id"], superseded_by=draft_id)
        record_change(project, draft, "change_proposed", actor_id=draft["actor_id"])
    return {"ok": True, "status": "proposal_ready", "action_id": action_id,
            "planning_run_id": draft_id, "task_no": state["task_no"],
            "message": "Change proposal saved for human review on the existing task. Original plan/results are unchanged. Execution has NOT started."}


def record_change(project, draft, event, *, actor_id="user", **details):
    map_binding.require_legacy(project, "Legacy planning event recording")
    proposal = revisions.proposal_view(draft["proposal"])
    bundles._event(project, draft["action_id"], event, {
        "proposal_id": draft["run_id"], "chat_run_id": draft.get("chat_run_id"), "actor_id": actor_id,
        "base_action_version": draft["action_version"], "base_plan_version": draft["plan_version"],
        "base_execution_run_id": draft["execution_run_id"], "base_plan_hash": draft["plan_hash"],
        "change_summary": proposal["change_summary"][:2000], "execution_strategy": proposal["execution_strategy"],
        "changed_fields": [r["field"] for r in (draft.get("plan_diff") or {}).get("fields", [])],
        **details,
    }, idempotency_key=f"task-change:{draft['action_id']}:{draft['run_id']}:{event}")


def discard(project, action_id, proposal_id):
    bound = map_binding.resolve(project)
    if bound:
        bound.tasks().discard(action_id, proposal_id, actor=Actor("human", "user"), request_id=proposal_id)
        return bound.tasks().read_proposal(action_id, proposal_id)
    with bundles.transaction(project):
        draft, _ = read(project, action_id, proposal_id)
        if draft.get("status") == "applied":
            raise ValueError("An adopted proposal cannot be discarded as an unadopted draft")
        if draft.get("status") != "discarded":
            if draft.get("source") != "specialist_chat":
                jobs.abort(project, proposal_id, reason="User discarded the planning draft")
            draft = {**draft, "status": "discarded", "discarded_at": bundles.now()}
            bundles.write_json(_draft_path(project, action_id, proposal_id), draft)
        record_change(project, draft, "change_discarded")
        return read(project, action_id, proposal_id)


def assert_base_for_adoption(project, draft):
    try:
        state, action = current(project, draft["action_id"])
        _assert_base(state, action, draft)
    except ValueError as exc:
        # Reads/polls stay read-only. Record the rejected human adoption once;
        # never turn stale validation into task execution or overwrite the plan.
        record_change(project, draft, "change_invalidated", reason=str(exc)[:500])
        raise
    check_editable(action, draft["operation"])
    return state, action


def adopted(project, draft, action):
    updated = {**draft, "status": "applied", "applied_action_version": action["version"],
        "applied_execution_run_id": action.get("execution_run_id"), "applied_at": bundles.now()}
    bundles.write_json(_draft_path(project, draft["action_id"], draft["run_id"]), updated)
    record_change(project, updated, "change_adopted", action_version=action["version"],
        execution_run_id=action.get("execution_run_id"), plan_version=action.get("plan_version"),
        delivery_version=action.get("delivery_version"), status=action["status"], execution_started=False)


def draft_diff(project, draft):
    if draft.get("plan_diff"):
        return draft["plan_diff"]
    # Legacy plans are compared only when the original base can be verified.
    try:
        state, action = current(project, draft["action_id"], refresh=False)
        _assert_base(state, action, draft)
        return revisions.plan_diff(state["plan"], draft["proposal"]["plan"], root_dir=state.get("root_dir", ""),
            before_output_dir=action.get("output_dir", ""))
    except (ValueError, OSError, KeyError):
        return {"kind": "planning_difference", "fields": [], "unavailable": True,
                "note": "The original plan snapshot for this old proposal cannot be verified. No before/after comparison was generated."}


def read(project, action_id, run_id, *, session_cache=None):
    bound = map_binding.resolve(project)
    if bound:
        return bound.tasks().read_proposal(action_id, run_id)
    draft = bundles.read_json(_draft_path(project, action_id, run_id))
    if not draft:
        raise ValueError("Task planning draft not found")
    if draft.get("action_id") != action_id or draft.get("run_id") != run_id:
        raise ValueError("Planning draft identity does not match the requested task")
    if draft.get("source") == "specialist_chat":
        run = {"run_id": run_id, "chat_run_id": draft.get("chat_run_id"),
               "status": "completed" if draft.get("status") in {"ready", "applied"} else "aborted"}
    else:
        run = jobs.get(project, run_id)
    return draft, {**run, **_review(project, draft, run, session_cache=session_cache)}


def _review(project, draft, run, *, session_cache=None):
    """Read-only review metadata; approval uses the same authoritative guards."""
    status = draft.get("status")
    if status in {"applied", "discarded"}:
        return {"proposal_status": status, "can_apply": False, "proposal_error": ""}
    try:
        state, action = current(project, draft["action_id"], refresh=False, session_cache=session_cache)
        _assert_base(state, action, draft)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"proposal_status": "stale", "can_apply": False, "proposal_error": str(exc)}
    if status == "ready" and run.get("status") == "completed":
        try:
            check_editable(action, draft["operation"])
        except (ValueError, KeyError) as exc:
            return {"proposal_status": "blocked", "can_apply": False, "proposal_error": str(exc)}
        return {"proposal_status": "ready", "can_apply": True, "proposal_error": ""}
    if run.get("status") in {"queued", "running"}:
        return {"proposal_status": run["status"], "can_apply": False, "proposal_error": ""}
    return {"proposal_status": "failed", "can_apply": False,
            "proposal_error": run.get("error") or draft.get("error") or "Proposal generation did not complete; discuss it again in Specialist Chat"}


def hint(project, state):
    """Small UI read model; never projects a proposal as the approved plan."""
    return hint_details(project, state)["planning_status"]


def hint_details(project, state, *, session_cache=None):
    empty = {"planning_status": None, "planning_error": "", "planning_run_id": None}
    if not state.get("planning_run_id"):
        return empty
    try:
        draft, run = read(project, state["action_id"], state["planning_run_id"], session_cache=session_cache)
        if draft.get("status") in {"applied", "discarded"}:
            return empty
        return {"planning_status": run["proposal_status"], "planning_error": run["proposal_error"],
                "planning_run_id": state["planning_run_id"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"planning_status": "failed", "planning_error": str(exc),
                "planning_run_id": state["planning_run_id"]}
