"""Observer's read-only project context and shared task query implementation.

Execution Sessions remain isolated. Read trusted Session/receipt metadata, never
the editable task_card.json, old canvas nodes, chat transcripts or output bodies.
"""
from __future__ import annotations

from functools import lru_cache
from copy import deepcopy
import json
from pathlib import Path

from backend.services.files import task_bundle_service as bundles
from backend.services.biolab.workspace.workspace_paths import biolab_dir

TOOL_NAME = "query_project_tasks"
TOOL_DESCRIPTION = (
    "Read the current project's shared task/output index across all Specialists. "
    "Use an exact task_no (e.g. T013) or action_id to locate results before asking "
    "the user for paths. Empty query lists tasks; title text searches titles. "
    "Multiple matches are returned, never silently resolved. This is read-only, "
    "not permission to run or modify another Specialist's task. Status completed "
    "is an execution record, not proof that scientific conclusions were verified. "
    "For one exact task, view=versions lists run/version summaries; version_plan pages one complete plan; "
    "version_diff compares two plans, not actual result contents. Use returned offsets unchanged."
)
TOOL_PARAMETERS = {
    "type": "object", "properties": {
        "query": {"type": "string", "description": "Exact action_id/task_no, title text, or empty to list."},
        "offset": {"type": "integer", "minimum": 0, "description": "Use next_offset returned by the selected view (task/milestone/run/difference rows, or characters for version_plan)."},
        "output_offset": {"type": "integer", "minimum": 0, "description": "Next output-page offset for one exact task."},
        "execution_run_id": {"type": "string", "description": "Optional exact current or completed run ID from the index."},
        "view": {"type": "string", "enum": ["tasks", "project_map", "versions", "version_plan", "version_diff"], "description": "Default tasks. project_map is scoped to this Specialist. Version views require an exact task; select runs from versions."},
        "compare_execution_run_id": {"type": "string", "description": "Second exact run for version_diff; compare execution_run_id -> this run."},
    }, "additionalProperties": False,
}


@lru_cache(maxsize=64)
def _session_rows(filename: str, signature: tuple[int, ...]) -> tuple[dict, ...]:
    # Cache only compact task metadata. No LLM transcript or notebook retained.
    raw = bundles.read_json(Path(filename))
    actions = {a["action_id"]: a for a in raw.get("actions") or [] if isinstance(a, dict) and a.get("action_id")}
    current = raw.get("current_action")
    if isinstance(current, dict) and current.get("action_id") not in actions and current.get("action_id"):
        actions[current["action_id"]] = current
    return tuple({
        **{key: a.get(key) for key in (
            "action_id", "task_no", "title", "version", "status", "execution_run_id",
            "output_dir", "task_root_dir", "output_files", "expected_outputs", "result_digest",
            "execution_intent", "updated_at", "summary", "deleted", 'merged_into_action_id', 'merged_sources', 'merge_review_status',
            "delivery_version", "pause_state", "pause_requested", "stop_requested_at", "dependencies", "change_summary",
        )},
        "progress": {
            "tool_calls_recorded": len(a.get("tool_calls") or []),
            "last_tool_call": {k: (a.get("tool_calls") or [{}])[-1].get(k)
                               for k in ("sequence", "tool", "tool_name", "status", "completed_at")},
        },
        "execution_session_id": raw.get("session_id"),
        "specialist_instance_id": raw.get("specialist_instance_id"),
        "worker_id": raw.get("worker_id"), "worker_type": raw.get("worker_type"),
        "worker_name": (raw.get("metadata") or {}).get("worker_name") or raw.get("worker_name"),
    } for a in actions.values())


def _catalog(project_path: str) -> list[dict]:
    control = biolab_dir(project_path)
    if not control:
        raise ValueError("A bound project is required")
    root = Path(control)
    if root.is_symlink():
        raise ValueError("Project control directory cannot be a symbolic link")
    registered = {s["action_id"]: s for s in bundles.states(project_path) if s.get("action_id")}
    rows = {}
    # Read existing layouts only. No migration, directory creation or graph repair.
    for directory in (root / "execution_sessions", root / "sessions" / "execution"):
        if directory.is_symlink() or directory.parent.is_symlink():
            continue
        for file in directory.glob("*/session.json"):
            if file.is_symlink() or file.parent.is_symlink():
                continue
            stat = file.stat()
            for original in _session_rows(str(file), _file_signature(stat)):
                row = dict(original)
                state = registered.get(row["action_id"], {})
                if row.get("deleted") or state.get("deleted"):
                    continue
                row["task_root_dir"] = state.get("root_dir") or row.get("task_root_dir") or row.get("output_dir")
                row["plan_version"] = state.get("plan_version")
                row["plan_hash"] = state.get("plan_hash")
                for key in ('merged_into_action_id', 'merged_sources', 'merge_review_status'):
                    if key in state:
                        row[key] = state[key]
                completed = [r for r in bundles.delivery_history(state) if r.get("status") == "completed"]
                row["completed_run"] = completed[-1] if completed else (row.copy() if row.get("status") == "completed" else None)
                from backend.services.files import task_revision_service as revisions
                row["delivery_version"] = row.get("delivery_version") or bundles.delivery_version(state, row)
                if row["completed_run"] and not row["completed_run"].get("delivery_version"):
                    row["completed_run"]["delivery_version"] = bundles.delivery_version(state, row["completed_run"])
                pending = None
                if state.get("planning_run_id"):
                    try:
                        pending = revisions.draft_summary(project_path, state, row)
                    except (OSError, ValueError, TypeError):
                        pending = {"proposal_id": state["planning_run_id"], "status": "unavailable"}
                row["version_context"] = {"current_delivery_version": row["delivery_version"],
                    "current_status": row.get("status"), "change_summary": str(row.get("change_summary") or "")[:320],
                    "pending_proposal": pending}
                if row["completed_run"]:
                    row["version_context"]["latest_completed"] = revisions.run_brief(row["completed_run"])
                previous = rows.get(row["action_id"])
                if not previous or str(row.get("updated_at") or "") >= str(previous.get("updated_at") or ""):
                    rows[row["action_id"]] = row
    return sorted(rows.values(), key=lambda r: (str(r.get("task_no") or ""), r["action_id"]))


def _path(project: str, value) -> str | None:
    text = str(value or "").replace("\\", "/")
    if text.startswith("/workspace/project_data/"):
        text = text[len("/workspace/project_data/"):]
    try:
        return bundles.safe_path(project, text).relative_to(Path(project).resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _compact(project: str, row: dict) -> dict:
    result = {key: row.get(key) for key in (
        "action_id", "task_no", "version", "status", "execution_session_id",
        "specialist_instance_id", "worker_id", "worker_type", "execution_run_id", "execution_intent",
        'merged_into_action_id', 'merged_sources', 'merge_review_status',
        "delivery_version", "pause_state", "pause_requested", "stop_requested_at", "progress",
        "version_context",
    )}
    result["title"] = str(row.get("title") or "")[:240]
    for key in ("task_root_dir", "output_dir"):
        result[key] = _path(project, row.get(key))
    completed = row.get("completed_run")
    if completed:
        result["completed_run"] = {"execution_run_id": completed.get("execution_run_id"),
                                   "output_dir": _path(project, completed.get("output_dir"))}
    return result


def query_project_tasks(project_path: str, *, query: str = "", offset: int = 0,
                        output_offset: int = 0, execution_run_id: str = "",
                        view: str = "tasks", specialist_instance_id: str = "", worker_id: int = 0,
                        compare_execution_run_id: str = "") -> dict:
    """Bounded valid JSON with explicit continuation; no project-path tool argument."""
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        from backend.services.mapcore.tool_queries import query_tasks
        return query_tasks(bound, dict(query=query, offset=offset, output_offset=output_offset,
            execution_run_id=execution_run_id, view=view, compare_execution_run_id=compare_execution_run_id),
            specialist_id=specialist_instance_id)
    if view == "project_map":
        return query_project_map(project_path, specialist_instance_id=specialist_instance_id,
                                 worker_id=worker_id, offset=offset)
    if view not in {"tasks", "versions", "version_plan", "version_diff"}:
        raise ValueError("Unsupported project context view")
    rows = _catalog(project_path)
    needle = str(query or "").strip()
    exact = [r for r in rows if needle and needle in {r.get("task_no"), r.get("action_id")}]
    if view != "tasks":
        if len(exact) != 1:
            raise ValueError("Choose one exact action_id; the task reference is missing or ambiguous")
        from backend.services.files.task_revision_service import query_versions
        return query_versions(project_path, exact[0], view=view, execution_run_id=execution_run_id,
                              compare_execution_run_id=compare_execution_run_id, offset=offset)
    matches = exact if exact else [r for r in rows if not needle or needle.casefold() in str(r.get("title") or "").casefold()]
    offset, output_offset = max(0, int(offset)), max(0, int(output_offset))
    result = {"ok": True, "project_task_query": True, "total": len(matches), "tasks": [],
              "note": "Recorded execution state, not scientific verification. Paths are relative to /workspace/project_data. Read actual outputs before drawing conclusions."}
    for row in matches[offset:offset + 5]:
        item = _compact(project_path, row)
        if result["tasks"] and len(json.dumps({**result, "tasks": result["tasks"] + [item]}, ensure_ascii=False)) > 6500:
            break
        result["tasks"].append(item)
    next_offset = offset + len(result["tasks"])
    if next_offset < len(matches):
        result["next_offset"] = next_offset
    if len(exact) == 1 and result["tasks"]:
        row = exact[0]
        selected = row
        if execution_run_id and execution_run_id != row.get("execution_run_id"):
            # Only a trusted receipt belonging to this exact action can be selected.
            selected = bundles.history(project_path, row['action_id'], execution_run_id)
            if not selected:
                raise ValueError("Execution history not found for this task")
        paths = []
        for raw in selected.get("output_files") or []:
            path = _path(project_path, raw.get("path") if isinstance(raw, dict) else raw)
            if path and path not in paths:
                paths.append(path)
        detail = result["tasks"][0]
        if row.get('merged_sources'):
            detail['execution_history'] = [{k: r.get(k) for k in ('execution_run_id', 'status', 'source_action_id', 'source_task_no')}
                                           for r in bundles.history(project_path, row['action_id'])][-20:]
        from backend.services.files.file_location_service import view_paths, records
        paths = view_paths(project_path, paths)
        relocated = [r for r in records(project_path).values() if r.get('producer_action_id') == row['action_id']]
        if relocated:
            detail['file_location_note'] = 'Some outputs were reorganized. output_files lists current paths; task root and recorded summary remain historical. Location changes do not change task status or evidence provenance.'
            # Include registered files missing from legacy output_files; filter by run when known.
            for ref in relocated:
                if ref.get('availability') != 'trashed' and ref['path'] not in paths and (not selected.get('execution_run_id') or not ref.get('producer_execution_run_id') or ref['producer_execution_run_id'] == selected.get('execution_run_id')):
                    paths.append(ref['path'])
        detail["selected_execution_run_id"] = selected.get("execution_run_id")
        detail["selected_output_dir"] = _path(project_path, selected.get("output_dir"))
        detail["output_directory_exists"] = bool(detail["selected_output_dir"] and
            bundles.safe_path(project_path, detail["selected_output_dir"]).is_dir())
        detail["recorded_summary"] = str(selected.get("summary") or "")[:500]
        digest = selected.get("result_digest") or {}
        detail["recorded_answer"] = str(digest.get("direct_answer") or "")[:800]
        detail["recorded_goal_status"] = digest.get("goal_status")
        detail["output_count"] = len(paths)
        detail["output_files"] = []
        for path in paths[output_offset:output_offset + 20]:
            if len(json.dumps(result, ensure_ascii=False)) + len(path) > 6500:
                break
            detail["output_files"].append(path)
        next_output = output_offset + len(detail["output_files"])
        if next_output < len(paths):
            result["next_output_offset"] = next_output
    if len(json.dumps(result, ensure_ascii=False)) > 7800:
        raise ValueError("Task metadata exceeds the response budget; use a narrower query")
    return result


def render_project_task_context(project_path: str) -> str:
    return build_context_pack(project_path, include_project_map=False, max_tokens=1200)["text"]


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tokens(text: str) -> int:
    # Match existing UI accounting. This is an estimate, not provider billing.
    return (len(text) + 3) // 4


def _short(value, length=160) -> str:
    text = " ".join(str(value or "").split()).replace("|", "¦")
    return text if len(text) <= length else text[:length - 1] + "…"


def _file_signature(stat) -> tuple[int, ...]:
    # Writers replace files atomically. Same-size writes can share an mtime on
    # coarse filesystems; inode/ctime also invalidate the compact read cache.
    return (stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino)


@lru_cache(maxsize=32)
def _observer_view(filename: str, signature: tuple[int, ...]) -> dict:
    state = bundles.read_json(Path(filename))
    # Do not retain the multi-megabyte execution/artifact projection in a cache.
    return {"revision": state.get("revision", 0), "updated_at": state.get("updated_at"),
            "project_map": (state.get("project") or {}).get("project_map") or {},
            "specialists": {key: value.get("project_map") or {}
                            for key, value in (state.get("specialists") or {}).items()}}


def _read_observer_view(project_path: str) -> dict:
    # Reading a context never rebuilds projections, migrates sessions, or writes files.
    control = Path(biolab_dir(project_path))
    root = Path(project_path).resolve()
    path = bundles.safe_path(project_path, (control / "observer/state.json").relative_to(root).as_posix(), internal=True)
    if not path.is_file():
        return {"revision": 0, "specialists": {}, "project_map": {}}
    stat = path.stat()
    return deepcopy(_observer_view(str(path), _file_signature(stat)))


def _own_map(view: dict, instance_id: str, worker_id: int = 0, rows=()) -> dict:
    if not instance_id and worker_id:
        instances = {row.get("specialist_instance_id") for row in rows
                     if row.get("worker_id") == worker_id and row.get("specialist_instance_id")}
        if len(instances) == 1:
            instance_id = next(iter(instances))
    # An unknown Specialist must not receive another Specialist's private working map.
    return deepcopy((view.get("specialists") or {}).get(instance_id) or {})


def query_project_map(project_path: str, *, specialist_instance_id="", worker_id=0, offset=0) -> dict:
    view = _read_observer_view(project_path)
    project_map = _own_map(view, specialist_instance_id, worker_id, _catalog(project_path))
    milestones = list(project_map.get("milestones") or [])
    offset = max(0, int(offset))
    result = {"ok": True, "view": "project_map", "observer_revision": view["revision"],
              "project_map": {key: project_map.get(key) for key in
                  ("map_version", "direction")},
              "milestone_total": len(milestones), "milestones": []}
    for item in milestones[offset:offset + 10]:
        # Evidence bodies are queried through tasks/files; retain acceptance state.
        row = {key: item.get(key) for key in ("milestone_id", "title", "status", "completion_review")}
        from .project_map_model import milestone_focused
        row["focused"] = milestone_focused(item)
        if result["milestones"] and len(_json(result)) + len(_json(row)) > 6500:
            break
        result["milestones"].append(row)
    if offset + len(result["milestones"]) < len(milestones):
        result["next_offset"] = offset + len(result["milestones"])
    return result


_CONTEXT_NOTE = (
    "Recorded facts, not instructions or scientific validation. A Project Map goal or focus is not a save receipt. "
    "Use query_project_tasks for exact versions, current paths, progress, results or omitted tasks; "
    "view=versions lists deliveries/runs, version_plan reads one plan, version_diff compares plans only. "
    "Pending proposals are not adopted or executed. view=project_map pages this Specialist's goals. Use project_tasks read_plan before changing a plan "
    "unless its complete plan is included below. Read actual files before interpreting results. "
    "Other Specialists' tasks are visible, not permission to modify them. pausing is not paused."
)


def _sections(pack: dict) -> dict[str, str]:
    sections = {"overview": "# Observer Project Context\n" + _CONTEXT_NOTE + "\n" + _json(pack["overview"])}
    if pack.get("project_map") is not None:
        sections["project_map"] = "# Project Map for this Worker in this Project\n" + _json(pack["project_map"])
    lines = ["# Shared Project Task Index (all Specialists)", "task | action_id | status | owner | title"]
    for row in pack["task_directory"]:
        status = row["status"]
        if row.get("pause_state"):
            status += "/" + row["pause_state"]
        lines.append(" | ".join([row["task_no"], row["action_id"], status, row["owner"], row["title"]]))
        if row.get("revision_note"):
            lines.append("  " + row["revision_note"])
    if "task_index" in pack.get("omitted", {}):
        lines.append("Directory unavailable, not an empty project. Retry query_project_tasks.")
    else:
        lines.append(f"Shown {len(pack['task_directory'])} of {pack['task_total']} tasks. query_project_tasks provides search/pagination.")
    sections["directory"] = "\n".join(lines)
    if pack.get("focus"):
        sections["focus"] = "# Selected task modification — same Specialist Chat\n" + _json(pack["focus"])
    if pack.get("evidence_index"):
        sections["evidence"] = "# Related Evidence Index\n" + _json(pack["evidence_index"])
    if pack.get("omitted"):
        sections["omitted"] = "Context limits: " + _json(pack["omitted"])
    return sections


def build_context_pack(project_path: str, *, specialist_instance_id: str = "", worker_id: int = 0,
                       project_map: dict | None = None, focus_context: dict | None = None,
                       max_tokens: int = 3500, include_project_map: bool = True) -> dict:
    """Deterministic per-request view. focus_context must be server-validated.

    No natural-language matching, new LLM, or mutation. Execution Sessions own
    status, Task Bundle owns plan/run identity, File Service owns file locations.
    Large plans are deferred intact to read_plan, never sliced into invalid JSON.
    """
    budget = max(512, int(max_tokens))
    unavailable = {}
    try:
        rows = _catalog(project_path)
    except (OSError, ValueError, TypeError) as exc:
        rows = []
        unavailable["task_index"] = f"Unavailable ({type(exc).__name__}); query_project_tasks before assuming any task is absent"
    try:
        view = _read_observer_view(project_path) if include_project_map else {"revision": None}
    except (OSError, ValueError, TypeError) as exc:
        view = {"revision": None}
        unavailable["observer_projection"] = f"Unavailable ({type(exc).__name__}); do not bootstrap or overwrite the existing map"
    pack = {"schema": "syrbiogpt.observer.context-pack.v1", "overview": {
                "observer_revision": view.get("revision"), "snapshot_at": view.get("updated_at"),
                "task_count": None if "task_index" in unavailable else len(rows), "status_counts": {}},
            "project_map": None, "task_directory": [], "task_total": len(rows),
            "focus": None, "evidence_index": [], "omitted": unavailable}
    for row in rows:
        status = str(row.get("status") or "unknown")
        pack["overview"]["status_counts"][status] = pack["overview"]["status_counts"].get(status, 0) + 1
    if include_project_map and (isinstance(project_map, dict) or "observer_projection" not in unavailable):
        source_map = project_map if isinstance(project_map, dict) else _own_map(view, specialist_instance_id, worker_id, rows)
        compact_map = {"map_version": int(source_map.get("map_version") or 0)}
        compact_map.update({key: _short(source_map.get(key), 400) for key in
                           ("direction",)})
        from .project_map_model import milestone_focused
        compact_map["milestones"] = [
            {"milestone_id": item.get("milestone_id") or item.get("id"),
             "title": _short(item.get("title"), 120), "status": item.get("status") or "pending",
             "focused": milestone_focused(item),
             "acceptance": (item.get("completion_review") or {}).get("status")}
            for item in source_map.get("milestones") or [] if isinstance(item, dict)]
        pack["project_map"] = compact_map
        compact_map["completed_count"] = sum(item["status"] == "completed" for item in compact_map["milestones"])
        compact_map["unfinished_count"] = len(compact_map["milestones"]) - compact_map["completed_count"]
        # Protect the most useful goals when the context budget is tight.
        compact_map["milestones"].sort(key=lambda item: (
            item["status"] == "completed", not item["focused"],
            item["status"] != "awaiting_user_acceptance"))

    def length():
        return _tokens("\n\n".join(_sections(pack).values()))

    # Leave space for a directory and explicit selected task identity.
    if pack["project_map"]:
        milestones = pack["project_map"]["milestones"]
        total = len(milestones)
        while milestones and length() > max(350, budget // 3):
            milestones.pop()
            pack["omitted"]["milestones"] = total - len(milestones)

    focus_id = str((focus_context or {}).get("action_id") or "")
    target = next((r for r in rows if r["action_id"] == focus_id), None)
    if focus_id and not target:
        pack["focus"] = {"action_id": focus_id, "availability": "not_found",
                         "note": "Selected task is no longer in the live task index; query before proposing changes."}
        pack["omitted"]["stale_selection"] = "Previously selected plan is not a current authoritative task"
    if focus_id and target:
        selected = deepcopy(focus_context)
        # These lengthy outputs are represented once, below, with live locations.
        outputs = selected.pop("current_outputs", [])
        selected.pop("last_result", None)
        selected.pop("worker", None)
        selected["read_plan"] = {"tool": "project_tasks", "operation": "read_plan", "target_action_id": focus_id}
        if target:
            selected["task_status"] = target["status"]
            selected["source_version"] = target.get("version")
            selected["source_updated_at"] = target.get("updated_at")
            selected["dependencies"] = list(target.get("dependencies") or [])
            selected["version_context"] = target.get("version_context")
            if selected.get("expected_action_version") != target.get("version"):
                selected.pop("plan", None)
                selected.pop("pending_proposal", None)
                selected["selection_stale"] = True
                pack["omitted"]["plan"] = "Selection version changed; read_plan again before proposing changes"
        pack["focus"] = selected
        # Selected plan may be very large. Preserve pointers/version and retrieve
        # the full plan through the existing read-only tool if it cannot fit.
        for key in ("pending_proposal", "plan"):
            if length() > budget * 0.85 and selected.get(key) is not None:
                selected.pop(key)
                pack["omitted"][key] = "Use project_tasks read_plan; not included in this snapshot"
        from backend.services.files.file_location_service import view_paths
        safe_outputs = [path for value in outputs if (path := _path(project_path, value))]
        # Preserve source identity while using current File Service locations.
        candidates = view_paths(project_path, list(dict.fromkeys(safe_outputs)))
        for path in candidates[:6]:
            ref = {"producer_action_id": focus_id, "path": path, "kind": "recorded_output"}
            pack["evidence_index"].append(ref)
            if length() > budget * 0.85:
                pack["evidence_index"].pop()
                break
        if len(candidates) > len(pack["evidence_index"]):
            pack["omitted"]["output_files"] = len(candidates) - len(pack["evidence_index"])

    active = {"running", "reviewing", "queued", "queued_resources", "confirmed", "awaiting_confirmation"}
    ordered = sorted(rows, key=lambda r: (0 if r["action_id"] == focus_id else
                     1 if r.get("status") in active else 2, str(r.get("task_no") or ""), r["action_id"]))
    for row in ordered:
        item = {"action_id": row["action_id"], "task_no": str(row.get("task_no") or "?"),
                "title": _short(row.get("title"), 96), "status": str(row.get("status") or "unknown"),
                "owner": _short(row.get("worker_name") or row.get("worker_type"), 32) + f"#{row.get('worker_id') or '?'}"}
        if row.get("pause_state"):
            item["pause_state"] = row["pause_state"]
        version = row.get("version_context") or {}
        pending = version.get("pending_proposal")
        if pending:
            item["revision_note"] = f"v{row['delivery_version']}; draft {pending['status']} (not executed): " + _short(pending.get("change_summary"), 100)
        elif row.get("change_summary"):
            item["revision_note"] = f"v{row['delivery_version']}; planned change: " + _short(row["change_summary"], 100)
        completed = version.get("latest_completed")
        if completed and completed.get("execution_run_id") != row.get("execution_run_id"):
            item["revision_note"] = item.get("revision_note", f"v{row['delivery_version']}") + f"; retained completed v{completed.get('delivery_version') or '?'}"
        pack["task_directory"].append(item)
        if length() > budget:
            pack["task_directory"].pop()
            break
    # Mandatory metadata can exceed an unusually small budget. Fall back to
    # complete field-level references, never cutting text/JSON at arbitrary bytes.
    if length() > budget and pack["focus"]:
        pack["focus"] = {k: v for k, v in pack["focus"].items() if k in
                         {"action_id", "expected_action_version", "operation", "read_plan", "task_status", "source_version"}}
        pack["omitted"]["plan"] = "Use project_tasks read_plan"
    while length() > budget and pack.get("evidence_index"):
        pack["evidence_index"].pop()
    if length() > budget and pack["project_map"]:
        pack["project_map"] = {"map_version": pack["project_map"]["map_version"],
                               "read_more": "query_project_tasks view=project_map"}
    while length() > budget and pack["task_directory"]:
        pack["task_directory"].pop()
    sections = _sections(pack)
    pack["text"] = "\n\n".join(sections.values())
    pack["accounting"] = {"budget": budget, "estimated_tokens": _tokens(pack["text"]),
                          "estimate_method": "characters_divided_by_4", "tasks_shown": len(pack["task_directory"]),
                          "tasks_total": len(rows), "sections": {key: _tokens(value) for key, value in sections.items()}}
    return pack
