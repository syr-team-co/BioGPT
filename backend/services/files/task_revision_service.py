"""Read-only plan differences and compact revision references for task files.

These are planning differences, never proof that files changed or work ran.
No LLM, Session mutation, or additional version store is involved.
"""
from __future__ import annotations

import json
from copy import deepcopy

from backend.services.files import task_bundle_service as bundles

DIFF_FIELDS = tuple(k for k in bundles.PLAN_FIELDS if k not in {
    "execution_intent", "base_execution_run_id", "change_summary", "change_assessment", "operations"})


def proposal_view(value: dict) -> dict:
    """Translate old saved proposals in memory; never rewrite their hashes."""
    if not isinstance(value, dict):
        raise ValueError("Proposal must be an object")
    if "change_summary" in value or "execution_strategy" in value:
        return deepcopy(value)
    if value.get("scale") not in {"full", "major", "minor"}:
        raise ValueError("Proposal needs change_summary, execution_strategy and plan")
    return {"change_summary": value.get("reason", ""),
            "execution_strategy": "rebuild" if value["scale"] == "full" else "reuse",
            "plan": deepcopy(value.get("plan") or {})}


def plan_diff(before: dict, after: dict, *, root_dir="", before_output_dir="", after_output_dir="", scope_only=False) -> dict:
    if scope_only:
        return {"kind": "current_work_scope", "fields": [],
                "note": "This plan describes this round only. Earlier analysis and existing results are not removed by omission."}
    def normalized(plan, output_dir):
        plan = deepcopy(plan)
        for key in DIFF_FIELDS:
            if key in {"inputs", "expected_outputs", "completion_criteria", "target_milestone_ids", "planned_skills"}:
                plan.setdefault(key, [])
        # Expected outputs are task-relative declarations. Do not treat a new
        # revision directory alone as an entirely different set of artifacts.
        paths = []
        for raw in plan.get("expected_outputs") or []:
            text = str(raw).removeprefix("/workspace/project_data/")
            for prefix in (output_dir, root_dir):
                if prefix and text.startswith(prefix.rstrip("/") + "/"):
                    text = text[len(prefix.rstrip("/")) + 1:]
                    break
            paths.append(text)
        plan["expected_outputs"] = paths
        plan["planned_skills"] = sorted(
            (s.get("location") or s.get("skill_dir") or s.get("source_path") or s.get("skill_id") or "")
            if isinstance(s, dict) else str(s) for s in plan.get("planned_skills", []))
        return plan
    old, new = normalized(before, before_output_dir), normalized(after, after_output_dir)
    fields = []
    for key in DIFF_FIELDS:
        left, right = old.get(key), new.get(key)
        if left == right:
            continue
        row = {"field": key, "before": left, "after": right}
        if isinstance(left, list) and isinstance(right, list):
            row.update(added=[x for x in right if x not in left], removed=[x for x in left if x not in right])
        fields.append(row)
    return {"kind": "planning_difference", "fields": fields,
            "note": "Plan differences only; removed outputs do not delete historical files. Execution and result verification are separate."}


def diff_summary(diff: dict, *, offset=0) -> dict:
    """Page bounded previews; full field values remain available via version_plan."""
    fields = diff.get("fields") or []
    def preview(value):
        text = json.dumps(value, ensure_ascii=False)
        return {"text": text[:600], "truncated": len(text) > 600, "total_chars": len(text)}
    rows = []
    for row in fields[offset:offset + 3]:
        item = {"field": row["field"], "before_preview": preview(row.get("before")),
                "after_preview": preview(row.get("after"))}
        if "added" in row:
            item.update(added_count=len(row["added"]), removed_count=len(row["removed"]))
        else:
            item["changed"] = True
        rows.append(item)
    result = {"kind": "planning_difference", "fields": rows, "offset": offset, "total_fields": len(fields),
              "note": diff.get("note"), "detail_hint": "Previews may be truncated; use version_plan for full values."}
    if offset + len(rows) < len(fields):
        result["next_offset"] = offset + len(rows)
    return result


def draft_summary(project: str, state: dict, action: dict) -> dict | None:
    """Fresh validated pointer, without projection repair or entire plan injection."""
    proposal_id = state.get("planning_run_id")
    if not proposal_id:
        return None
    path = bundles._store(project) / bundles._key(action["action_id"]) / "planning" / (bundles._key(proposal_id) + ".json")
    draft = bundles.read_json(path)
    if not draft or draft.get("status") in {"applied", "discarded", "superseded"}:
        return None
    status = draft.get("status") or "unknown"
    if any(draft.get(k) != expected for k, expected in {
        "action_id": action["action_id"], "action_version": action.get("version"),
        "execution_run_id": action.get("execution_run_id"), "plan_version": state.get("plan_version"),
        "plan_hash": state.get("plan_hash"),
    }.items()):
        status = "stale"
    proposal = proposal_view(draft.get("proposal") or {})
    return {"proposal_id": proposal_id, "status": status,
            "change_summary": str(proposal.get("change_summary") or "")[:320],
            "execution_strategy": proposal.get("execution_strategy"),
            "execution_started": False, "note": "A saved draft is not an adopted plan or an execution result."}


def run_brief(run: dict) -> dict:
    result = {k: run.get(k) for k in ("execution_run_id", "delivery_version", "status", "output_dir",
        "pause_state", "plan_version", "base_execution_run_id", "source_action_id", "source_task_no")}
    result["change_summary"] = str(run.get("change_summary") or "")[:400]
    result["result_summary"] = str(run.get("summary") or "")[:400]
    return result


def query_versions(project: str, action: dict, *, view="versions", execution_run_id="",
                   compare_execution_run_id="", offset=0) -> dict:
    state = bundles.read_json(bundles._state_path(project, action["action_id"]))
    if state.get("deleted"):
        raise ValueError("Task is deleted")
    offset = max(0, int(offset))
    rows = bundles.history(project, action["action_id"]) if state else []
    current = {**action, "delivery_version": action.get("delivery_version") or bundles.delivery_version(state, action)}
    # Never let the old receipt override live status of the current execution.
    rows = [r for r in rows if r.get("execution_run_id") != current.get("execution_run_id")] + [current]
    result = {"ok": True, "view": view, "action_id": action["action_id"], "task_no": action.get("task_no"),
              "note": "Recorded planning/execution history, not scientific verification or human acceptance."}
    if view == "versions":
        newest = list(reversed(rows))
        result.update(total=len(newest), versions=[run_brief(r) for r in newest[offset:offset + 5]],
                      pending_proposal=draft_summary(project, state, action) if state else None)
        if offset + len(result["versions"]) < len(newest):
            result["next_offset"] = offset + len(result["versions"])
        return result

    def selected(run_id):
        if not run_id or run_id == current.get("execution_run_id"):
            # Current full plan comes from the same read-only Session snapshot.
            from backend.services.specialist.task_planning_service import action_snapshot
            full = action_snapshot(project, state) if state else None
            if not full:
                raise ValueError("Current plan unavailable; query an exact recorded execution_run_id")
            return full
        return bundles.history(project, action["action_id"], run_id)

    run = selected(execution_run_id)
    result["selected_execution_run_id"] = run.get("execution_run_id")
    if view == "version_plan":
        # Page the serialized document losslessly; each response remains valid
        # JSON. The model must collect all chunks before modifying a large plan.
        content = json.dumps(bundles.plan_from(run), ensure_ascii=False)
        result.update(plan_json_chunk=content[offset:offset + 4500], offset=offset, total_chars=len(content))
        if offset + 4500 < len(content):
            result["next_offset"] = offset + 4500
        result["note"] = "Collect all plan_json_chunk pages before treating this as a complete plan. Read-only; no permission to modify other Specialists' tasks."
        return result
    if view != "version_diff" or not compare_execution_run_id or not execution_run_id:
        raise ValueError("version_diff requires two exact execution_run_id references")
    other = selected(compare_execution_run_id)
    diff = plan_diff(bundles.plan_from(run), bundles.plan_from(other), root_dir=state.get("root_dir", ""),
                     before_output_dir=run.get("output_dir", ""), after_output_dir=other.get("output_dir", ""))
    result.update(compare_execution_run_id=other.get("execution_run_id"), **diff_summary(diff, offset=offset))
    return result
