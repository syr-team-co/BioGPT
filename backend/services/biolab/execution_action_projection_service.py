"""Cheap lifecycle projection and monotonic merging for Action-backed cards.

No dependency resolution, output traversal, session mutation or Observer work is
performed here. A plan read only loads the session JSONs its cards reference.
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime
from typing import Any


ACTION_LIFECYCLE_FIELDS = (
    "action_version", "action_updated_at", "action_status", "execution_status",
    "result_status", "execution_session_id", "execution_run_id", "started_at",
    "completed_at", "status", "binding_locked", "user_confirmed", "summary",
    "execution_summary", "error_log", "result_digest", "task_scientific_result",
    "output_bundle", "outputs", "evidence", "actual_output_refs", "output_dir",
    "task_root_dir", "plan_version", "delivery_version", "attempt_no",
    "output_layout_version", "tool_calls", "project_map_completion_claim",
    "pause_state", "pause_requested", "stop_requested_at", "run_history",
)
_TERMINAL = {"completed", "needs_attention", "failed", "cancelled"}
_ACTIVE = {"confirmed", "queued_resources", "queued", "running", "reviewing"}
_STATUS = {
    "awaiting_confirmation": "proposed", "confirmed": "queued",
    "queued_resources": "queued", "queued": "queued", "running": "running",
    "reviewing": "running", "completed": "success", "needs_attention": "blocked",
    "failed": "error", "cancelled": "cancelled",
}


def _time(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0.0


def _version(node: dict[str, Any]) -> int:
    try:
        return int(node.get("action_version") or 0)
    except (ValueError, TypeError):
        return 0


def preserve_newer_action_lifecycles(incoming: dict, existing: dict) -> bool:
    """Merge lifecycle fields under the workspace write lock, not graph edits."""
    by_id = {
        str(node.get("id") or ""): node
        for node in existing.get("nodes") or []
        if isinstance(node, dict) and node.get("execution_session_id")
    }
    changed = False
    for node in incoming.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        previous = by_id.get(str(node.get("id") or ""))
        if not previous or node.get("execution_session_id") != previous.get("execution_session_id"):
            continue
        previous_version, incoming_version = _version(previous), _version(node)
        older = incoming_version < previous_version
        if incoming_version == previous_version:
            older = _time(node.get("action_updated_at")) < _time(previous.get("action_updated_at"))
            same_run = node.get("execution_run_id") == previous.get("execution_run_id")
            # Timestamps have second precision in legacy sessions. A late
            # running snapshot cannot undo a terminal state of the same run.
            older = older or (
                same_run and previous.get("action_status") in _TERMINAL
                and node.get("action_status") in _ACTIVE
            )
        if not older:
            continue
        for key in ACTION_LIFECYCLE_FIELDS:
            if key in previous:
                node[key] = copy.deepcopy(previous[key])
            else:
                node.pop(key, None)
        _clear_legacy_interruption(node)
        changed = True
    if changed:
        _rollup(incoming)
    return changed


def _clear_legacy_interruption(node: dict) -> None:
    if node.get("blocked_reason") != "stale_running_execution_session_not_active":
        return
    for key in (
        "blocked_reason", "resume_required", "interruption_message",
        "reconciled_from_stale_running", "reconciliation_reason", "partial_outputs",
    ):
        node.pop(key, None)


def _rollup(plan: dict) -> None:
    statuses = {str(node.get("status") or "") for node in plan.get("nodes") or [] if isinstance(node, dict)}
    plan["plan_status"] = (
        "running" if statuses.intersection({"running", "queued"})
        else "error" if statuses.intersection({"error", "failed", "blocked"})
        else "success" if statuses and statuses.issubset({"success", "done", "completed", "succeeded"})
        else "proposed"
    )


def _scientific_result(digest: Any) -> dict | None:
    if not isinstance(digest, dict) or not digest:
        return None
    goal = str(digest.get("goal_status") or "needs_review")
    return {
        "schema_version": 6, "result_id": str(digest.get("result_id") or ""),
        "answer": str(digest.get("direct_answer") or ""),
        "direct_answer": str(digest.get("direct_answer") or ""),
        "key_observations": list(digest.get("key_observations") or [])[:8],
        "task_aim_status": goal,
        "completion_state": "complete" if goal == "met" else "partial" if goal == "partially_met" else "incomplete",
        "limitations": list(digest.get("limitations") or [])[:8],
        "evidence": [{"kind": "statement", "summary": str(item.get("claim") or ""),
                      "path": str(item.get("source") or ""), "selector": str(item.get("selector") or "")}
                     for item in list(digest.get("evidence") or [])[:12]
                     if isinstance(item, dict) and str(item.get("claim") or "").strip()],
        "artifacts": list(digest.get("artifacts") or [])[:12],
        "artifact_count": len(list(digest.get("artifacts") or [])),
        "next_action": str(digest.get("next_step") or ""),
    }


def _noncurrent_card(node: dict) -> bool:
    """Graph visibility is user/merge-owned, not inferred from an old receipt."""
    return bool(
        node.get("deleted") or node.get("hidden") or node.get("archived")
        or node.get("merged_into_action_id") or node.get("superseded_by_action_id")
        or node.get("merge_review_status") == "needs_review"
        or str(node.get("graph_state") or "").lower() in {"deleted", "hidden", "archived", "superseded"}
    )


def _result_id(value: Any) -> str:
    return str(value.get("result_id") or "") if isinstance(value, dict) else ""


def reconcile_action_lifecycles(project_path: str, plan: dict | None) -> tuple[dict | None, bool]:
    """Repair existing cards from durable Actions with one JSON read/session."""
    if not isinstance(plan, dict):
        return plan, False
    result = copy.deepcopy(plan)
    sessions: dict[str, dict] = {}
    changed = False
    for node in result.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") != "execution_action" or _noncurrent_card(node):
            continue
        session_id = str(node.get("execution_session_id") or "")
        # IDs are path components, never arbitrary paths supplied by the UI.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", session_id):
            continue
        if session_id not in sessions:
            path = os.path.join(project_path, ".biolab", "sessions", "execution", session_id, "session.json")
            if not os.path.isfile(path):
                path = os.path.join(project_path, ".biolab", "execution_sessions", session_id, "session.json")
            try:
                with open(path, encoding="utf-8") as source:
                    session = json.load(source)
                actions = list(session.get("actions") or []) if isinstance(session, dict) else []
                if not actions and isinstance(session, dict) and isinstance(session.get("current_action"), dict):
                    actions = [session["current_action"]]
                sessions[session_id] = {
                    str(action.get("action_id") or ""): action
                    for action in actions if isinstance(action, dict)
                }
            except (OSError, ValueError, TypeError):
                sessions[session_id] = {}
        action = sessions[session_id].get(str(node.get("action_id") or node.get("id") or ""))
        if not action or _noncurrent_card(action):
            continue
        status = str(action.get("status") or "")
        if status not in _STATUS:
            continue
        before = copy.deepcopy(node)
        same_execution = (
            _version(node) == _version({"action_version": action.get("version", 1)})
            and node.get("execution_run_id") == action.get("execution_run_id")
        )
        same_result = _result_id(node.get("result_digest")) == _result_id(action.get("result_digest"))
        if status in _TERMINAL and same_execution and same_result and (
            node.get("action_status") == status
            and node.get("execution_status") == action.get("execution_status")
            and node.get("result_status") == action.get("result_status")
        ):
            # Old receipts often lack timestamps, and their unreviewed chat
            # answers can differ from later Observer-reviewed presentation.
            # A matching lifecycle/result identity is not a reason to rewrite
            # summaries, outputs or visibility-affecting stop metadata.
            node["status"] = _STATUS[status]
            _clear_legacy_interruption(node)
            changed = changed or node != before
            continue
        for key in (
            "execution_status", "result_status", "execution_run_id", "started_at", "completed_at",
            "output_bundle", "actual_output_refs", "output_dir", "task_root_dir", "plan_version",
            "delivery_version", "attempt_no", "output_layout_version", "tool_calls",
            "project_map_completion_claim", "pause_state", "pause_requested",
        ):
            if key in action:
                node[key] = copy.deepcopy(action[key])
        if "stop_requested_at" in action and not (
            same_execution and node.get("action_status") == "cancelled"
        ):
            # Historically hidden cancelled cards must stay hidden even if an
            # ancillary field needs repair. New running→cancelled stops retain
            # their explicit stop timestamp and remain visible to the user.
            node["stop_requested_at"] = action["stop_requested_at"]
        node.update(
            action_version=action.get("version", 1), action_updated_at=action.get("updated_at"),
            action_status=status, status=_STATUS[status], binding_locked=status in _ACTIVE,
            user_confirmed=status != "awaiting_confirmation", error_log=action.get("error") or "",
            outputs=list(action.get("output_files") or []), evidence=list(action.get("output_files") or []),
            result_digest=copy.deepcopy(action.get("result_digest")),
        )
        if not (same_execution and same_result and before.get("action_status") in _TERMINAL):
            node.update(summary=action.get("summary") or "", execution_summary=action.get("summary") or "")
        if not (same_execution and same_result and before.get("task_scientific_result")):
            node["task_scientific_result"] = _scientific_result(action.get("result_digest"))
        _clear_legacy_interruption(node)
        changed = changed or node != before
    if changed:
        _rollup(result)
    return result, changed
