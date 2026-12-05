"""Portable task definitions; execution receipts remain server-owned.

Only PLAN_FIELDS are imported from editable files. Never import authorization,
runtime status, or milestone acceptance from a task directory.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
import uuid
from copy import deepcopy
from functools import wraps
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.biolab.workspace.workspace_paths import biolab_dir
from backend.services.mapcore import binding as map_binding

PLAN_FIELDS = (
    "title", "operations", "instruction", "specialist_plan", "planned_skills", "code_provenance",
    "inputs", "expected_outputs", "completion_criteria", "target_milestone_ids",
    "risk_level", "resource_request", "execution_mode", "staged_notebook",
    "execution_intent", "base_execution_run_id", "change_summary",
    "change_assessment",
)
BUSY = {"confirmed", "queued", "queued_resources", "running", "reviewing"}
_lock = threading.RLock()
_depth = threading.local()
_watchers: dict[str, threading.Event] = {}
_watch_errors: dict[str, str] = {}
_last_discovery: dict[str, float] = {}
_discovery_inventory: dict[str, dict[str, list[str]]] = {}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def serialize_write(function):
    @wraps(function)
    def serialized(project_path: str, *args, **kwargs):
        with transaction(project_path):
            return function(project_path, *args, **kwargs)
    return serialized


def read_json(path: Path) -> dict:
    map_binding.guard_metadata_path(path, "Legacy Task Bundle read")
    if path.is_symlink():
        raise ValueError("Task metadata cannot be a symbolic link")
    if not path.exists():
        return {}
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Task metadata is too large")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Task metadata must be a JSON object")
    return value


def write_json(path: Path, value: dict) -> None:
    map_binding.guard_metadata_path(path, "Legacy Task Bundle write")
    if path.is_symlink():
        raise ValueError("Task metadata cannot be a symbolic link")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def safe_path(project_path: str, relative: str, *, internal: bool = False) -> Path:
    root = Path(project_path).resolve()
    text = str(relative or "").replace("\\", "/")
    parts = text.split("/")
    if not text or text.startswith("/") or ":" in text or any(p in {"", ".", ".."} for p in parts):
        raise ValueError("A project-relative path is required")
    if not internal and any(p.startswith(".") for p in parts):
        raise ValueError("Task folders cannot be placed in control directories")
    target = root
    for part in parts:
        target = target / part
        if target.is_symlink():
            raise ValueError("Task paths cannot contain symbolic links")
    target.resolve().relative_to(root)
    return target


def _store(project_path: str) -> Path:
    path = Path(biolab_dir(project_path)).resolve() / "task_bundles"
    path.relative_to(Path(project_path).resolve())
    safe_path(project_path, path.relative_to(Path(project_path).resolve()).as_posix(), internal=True)
    return path


def _key(value: str) -> str:
    text = str(value or "")
    if not text or len(text) > 160 or not all(c.isalnum() or c in "_-" for c in text):
        raise ValueError("Invalid task or execution identity")
    return text


def _state_path(project_path: str, action_id: str) -> Path:
    return _store(project_path) / _key(action_id) / "state.json"


@contextlib.contextmanager
def transaction(project_path: str):
    """Serialize file allocation and moves across HTTP and watcher processes."""
    map_binding.require_legacy(project_path, "Legacy Task Bundle transaction")
    with _lock:
        key = str(Path(project_path).resolve())
        depths = getattr(_depth, "projects", {})
        if depths.get(key):
            depths[key] += 1
            try:
                yield
            finally:
                depths[key] -= 1
            return
        store = _store(project_path)
        store.mkdir(parents=True, exist_ok=True)
        with (store / ".lock").open("a+b") as handle:
            if os.name == "nt":
                import msvcrt
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            depths[key] = 1
            _depth.projects = depths
            try:
                yield
            finally:
                depths.pop(key, None)
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def _event(project_path: str, action_id: str, event: str, payload: dict, *, idempotency_key: str | None = None) -> None:
    from backend.services.observer.observer_engine import observer_engine
    observer_engine.record(
        project_id=observer_engine._project_id(project_path), project_path=project_path,
        event_type=f"task.bundle.{event}", source="task_bundle", subject_type="task",
        subject_id=action_id, payload=payload, idempotency_key=idempotency_key,
    )


def plan_from(action: dict) -> dict:
    plan = {key: deepcopy(action[key]) for key in PLAN_FIELDS if key in action}
    # A continuation checkpoint is execution context, not an edit to the user's
    # declared scientific inputs. The full action/input_refs still pin it.
    if "declared_inputs" in action:
        plan["inputs"] = deepcopy(action["declared_inputs"])
    return plan


def plan_hash(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan_from(plan), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def plan_content_hash(action: dict, *, output_dir: str = "", root_dir: str = "") -> str:
    """Content revision only; confirmation continues to use the full contract hash."""
    plan = plan_from(action)
    for key in ("execution_intent", "base_execution_run_id", "change_summary", "change_assessment"):
        plan.pop(key, None)
    # Compare the defaults applied by proposal normalization, not JSON spelling.
    for key in ("inputs", "expected_outputs", "completion_criteria", "target_milestone_ids", "planned_skills"):
        plan.setdefault(key, [])
    plan.setdefault("staged_notebook", None)
    plan.setdefault("risk_level", "standard")
    plan.setdefault("resource_request", {"resource_class": "standard", "slot_units": 1})
    plan.setdefault("execution_mode", "tool_loop")
    for key in ("title", "instruction"):
        plan[key] = str(plan.get(key) or "").strip()
    for key in ("inputs", "expected_outputs", "completion_criteria", "target_milestone_ids", "specialist_plan"):
        if isinstance(plan.get(key), list):
            plan[key] = [str(value).strip() for value in plan[key] if str(value).strip()]
    if isinstance(plan.get("code_provenance"), dict):
        plan["code_provenance"].setdefault("references", [])
    output_dir = str(action.get("output_dir") or output_dir).rstrip("/")
    root_dir = str(action.get("task_root_dir") or root_dir).rstrip("/")
    outputs = []
    for raw in plan.get("expected_outputs") or []:
        path = str(raw)
        for prefix in (output_dir, root_dir):
            if prefix and path.startswith(prefix + "/"):
                path = path[len(prefix) + 1:]
                break
        outputs.append(path)
    plan["expected_outputs"] = outputs
    # Incremental revision always adds this system-required artifact. Normalize
    # it on both the saved draft and prepared contract, not as a second edit.
    if action.get("execution_intent") == "revise" and "change_summary.md" not in outputs:
        plan["expected_outputs"].append("change_summary.md")
    return hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def proposal_plan_version(action: dict, state: dict) -> int:
    if not state:
        return 1
    version = max(1, int(state.get("plan_version") or 1))
    previous = plan_content_hash(state["plan"], output_dir=state.get("current_output_dir", ""),
                                 root_dir=state.get("root_dir", ""))
    return version + int(plan_content_hash(action) != previous)


def delivery_history(state: dict) -> list[dict]:
    """Display editions, independent of plan revisions and execution attempts.

    Legacy receipts are interpreted read-only: only completion closes an edition.
    Foreign merged runs retain their own numbering via history(source_action_id).
    """
    version, previous_completed = 1, False
    rows = []
    for run in sorted(state.get("runs") or [], key=lambda r: int(r.get("attempt_no") or 1)):
        if previous_completed and run.get("execution_intent") != "rerun":
            version += 1
        version = max(1, int(run.get("delivery_version") or version))
        rows.append({**run, "delivery_version": version})
        previous_completed = run.get("status") == "completed"
    return rows


def delivery_version(state: dict, action: dict) -> int:
    if action.get("delivery_version"):
        return max(1, int(action["delivery_version"]))
    rows = delivery_history(state)
    matching = next((r for r in rows if r.get("execution_run_id") == action.get("execution_run_id")), None)
    if matching:
        return matching["delivery_version"]
    if rows:
        return rows[-1]["delivery_version"] + int(rows[-1].get("status") == "completed")
    return 1


def next_delivery_version(state: dict, previous: dict | None, proposed: dict) -> int:
    if not previous:
        return 1
    version = delivery_version(state, previous)
    if previous.get("status") != "completed":
        return version
    # Compare content, never execution IDs, destination directories or attempt counts.
    old = plan_content_hash(previous, output_dir=previous.get("output_dir", ""), root_dir=previous.get("task_root_dir", ""))
    new = plan_content_hash(proposed, output_dir=proposed.get("output_dir") or previous.get("output_dir", ""),
                            root_dir=previous.get("task_root_dir", ""))
    return version + int(old != new)


def validate_plan(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Task plan must be an object")
    # Portable files cannot supply server-only declared_inputs to hide an edit.
    plan = {key: deepcopy(value[key]) for key in PLAN_FIELDS if key in value}
    for key in ("title", "instruction"):
        if not isinstance(plan.get(key), str) or not plan[key].strip():
            raise ValueError(f"{key} must be non-empty text")
    if not isinstance(plan.get("specialist_plan"), list) or not plan["specialist_plan"]:
        raise ValueError("specialist_plan must be a non-empty array")
    if not isinstance(plan.get("code_provenance"), dict) or plan["code_provenance"].get("mode") not in {"self_written", "referenced"}:
        raise ValueError("code_provenance.mode must be self_written or referenced")
    for key in ("inputs", "expected_outputs", "completion_criteria", "target_milestone_ids"):
        if key in plan and (not isinstance(plan[key], list) or not all(isinstance(x, str) for x in plan[key])):
            raise ValueError(f"{key} must be an array of text")
    if plan.get("execution_intent") not in (None, "rerun", "resume", "revise"):
        raise ValueError("execution_intent must be rerun, resume or revise")
    return plan


def _card(state: dict) -> dict:
    return {"schema_version": 1, "action_id": state["action_id"], "task_no": state["task_no"],
            "delivery_version": state.get("delivery_version", 1),
            "root_dir": state["root_dir"], "plan_version": state["plan_version"], **deepcopy(state["plan"]),
            **({'merged_sources': state['merged_sources'], 'merge_review_status': state.get('merge_review_status')}
               if state.get('merged_sources') else {})}


def _save_state(project_path: str, state: dict) -> None:
    path = _state_path(project_path, state["action_id"])
    if read_json(path) != state:
        write_json(path, state)


def task_graph_baseline(state: dict, initial_action: dict | None = None, *, project_path: str | None = None) -> dict | None:
    """Read-only fixed canvas sources, never execution prerequisites or authority.

    New tasks capture their first proposal. Old tasks use the earliest available
    server-owned execution; portable task_card.json cannot supply this metadata.
    """
    stored = state.get("graph_baseline")
    if isinstance(stored, dict) and (stored.get("schema_version") == 1
            or stored.get("basis") != "earliest_available_run" or not project_path):
        return deepcopy(stored)
    owner = str(state.get("action_id") or (initial_action or {}).get("action_id") or "")
    runs = [run for run in state.get("runs") or [] if isinstance(run, dict)
            and run.get("source_action_id") in (None, "", owner)]
    if isinstance(stored, dict) and stored.get("execution_run_id"):
        # Upgrade early legacy metadata from the SAME original receipt. Never
        # substitute a newer run when filling fields missing from old summaries.
        runs = [run for run in runs if run.get("execution_run_id") == stored["execution_run_id"]]
    if runs:
        source = min(runs, key=lambda run: (
            int(run.get("plan_version") or run.get("version") or 1),
            int(run.get("attempt_no") or 1), str(run.get("started_at") or "")))
        basis = "earliest_available_run"
    elif initial_action:
        source, basis = initial_action, "initial_proposal"
        if int(source.get("plan_version") or source.get("version") or 1) > 1:
            basis = "earliest_available_action"
    else:
        return deepcopy(stored) if isinstance(stored, dict) else None
    if not isinstance(source.get("input_refs"), list) and project_path and source.get("execution_run_id"):
        receipt = read_json(_store(project_path) / _key(owner) / "runs" / f"{_key(source['execution_run_id'])}.json")
        if receipt.get("action_id") == owner:
            source = {**source, **receipt}
    refs = source.get("input_refs")
    if not isinstance(refs, list) and not isinstance(source.get("dependencies"), list):
        # Missing evidence is not proof that v1 had no sources.
        return deepcopy(stored) if isinstance(stored, dict) else None
    producers = ([ref.get("producer_action_id") for ref in refs if isinstance(ref, dict)]
                 if isinstance(refs, list) else source.get("dependencies") or [])
    return {"schema_version": 1,
            "dependencies": list(dict.fromkeys(str(value) for value in producers if value and value != owner)),
            "plan_version": int(source.get("plan_version") or source.get("version") or 1),
            "execution_run_id": source.get("execution_run_id"), "basis": basis}


def ensure_graph_baseline(project_path: str, action_id: str) -> dict | None:
    """Explicit legacy migration: persist once without touching the task plan."""
    with transaction(project_path):
        state = read_json(_state_path(project_path, action_id))
        baseline = task_graph_baseline(state, project_path=project_path)
        if baseline is not None and state.get("graph_baseline") != baseline:
            state["graph_baseline"] = baseline
            _save_state(project_path, state)
        return baseline


def can_adopt_action(project_path: str, action: dict) -> bool:
    """Cancelled legacy work can still have valuable results, not a deleted task."""
    if not action.get('output_dir'):
        return False
    if action.get('status') != 'cancelled':
        return True
    state = read_task(project_path, action['action_id'], refresh=False)
    if state:
        return not state.get('deleted') and not state.get('merged_into_action_id')
    try:
        root = safe_path(project_path, action.get('task_root_dir') or action['output_dir'])
        owner = read_json(root / 'task_card.json').get('action_id')
        return root.is_dir() and owner in (None, action['action_id'])
    except (OSError, ValueError):
        return False


def ensure_task(project_path: str, session: dict, action: dict, *, publish_plan: bool = False) -> dict:
    """Register a new task or lazily adopt old results without moving them."""
    with transaction(project_path):
        action_id = _key(action["action_id"])
        state = read_json(_state_path(project_path, action_id))
        if action.get('execution_run_id') in (state.get('deleted_runs') or {}):
            return state  # A late event cannot revive a deleted execution.
        if state.get('merged_into_action_id') or state.get('merge_operation_id'):
            return state
        created = not state
        if created:
            root_dir = str(action.get("task_root_dir") or action.get("output_dir") or "")
            if not root_dir:
                return {}
            root = safe_path(project_path, root_dir)
            existing = read_json(root / "task_card.json")
            if existing and existing.get("action_id") != action_id:
                raise ValueError("Task folder is already owned by another action")
            state = {"schema_version": 1, "action_id": action_id, "task_no": action.get("task_no"),
                     "root_dir": root_dir, "session_id": session["session_id"],
                     "worker_id": session.get("worker_id"), "worker_type": session.get("worker_type"),
                     "specialist_instance_id": session.get("specialist_instance_id"),
                     "plan_version": int(action.get("plan_version") or action.get("version") or 1),
                     "plan": plan_from(action), "runs": [], "created_at": now(), "deleted": False}
        if not isinstance(state.get("graph_baseline"), dict):
            baseline = task_graph_baseline(state, action if created else None, project_path=project_path)
            if baseline is not None:
                state["graph_baseline"] = baseline
        if publish_plan:
            state["plan"] = plan_from(action)
            state["plan_version"] = max(int(state["plan_version"]), int(action.get("plan_version") or action.get("version") or 1))
            state.pop("file_error", None)
        state["delivery_version"] = delivery_version(state, action)
        if created or publish_plan:
            state["plan_hash"] = plan_hash(state["plan"])
            root = safe_path(project_path, state["root_dir"])
            if not state.get("deleted"):
                write_json(root / "task_card.json", _card(state))
        state["latest_status"] = action.get("status")
        if (state.get('merged_sources') and action.get('execution_run_id') != state.get('merged_base_execution_run_id')
                and action.get('status') == 'completed' and (action.get('result_digest') or {}).get('goal_status') == 'met'):
            state['merge_review_status'] = 'reviewed_in_new_run'
        state["current_execution_run_id"] = action.get("execution_run_id")
        state["current_output_dir"] = action.get("output_dir")
        state["attempt_counter"] = max(int(state.get("attempt_counter") or 0), int(action.get("attempt_no") or 1))
        if state.get("restored_execution_run_id") != action.get("execution_run_id"):
            state.pop("restored_execution_run_id", None)
        state["planned_output_refs"] = deepcopy(action.get("planned_output_refs") or [])
        _save_state(project_path, state)
        return state


def read_task(project_path: str, action_id: str, *, refresh: bool = True) -> dict:
    bound = map_binding.resolve(project_path)
    if bound:
        return bound.tasks().current(action_id)[0]
    with transaction(project_path):
        state = read_json(_state_path(project_path, action_id))
        if not state or state.get("deleted") or state.get('merged_into_action_id') or state.get('merge_operation_id') or not refresh:
            return state
        try:
            path = safe_path(project_path, state["root_dir"]) / "task_card.json"
            if not path.is_file():
                raise ValueError("Task folder or task_card.json is missing; refresh folders or rebind its location")
            raw = read_json(path)
            if raw.get("action_id") != action_id:
                raise ValueError("action_id was changed; use Import copy to create a new task")
            plan = validate_plan(raw)
            digest = plan_hash(plan)
            if digest != state.get("plan_hash"):
                state["plan"] = plan
                state["plan_hash"] = digest
                state["plan_version"] = int(state["plan_version"]) + 1
                _save_state(project_path, state)
                _event(project_path, action_id, "plan_changed", {"plan_version": state["plan_version"], "plan_hash": digest})
            if raw.get("plan_version") != state["plan_version"]:
                write_json(path, _card(state))
            state.pop("file_error", None)
        except (ValueError, OSError, TypeError, AttributeError) as exc:
            state["file_error"] = str(exc)
        _save_state(project_path, state)
        return state


def save_plan(project_path: str, action_id: str, plan: dict, expected_version: int) -> dict:
    with transaction(project_path):
        state = read_task(project_path, action_id)
        if not state or state.get("deleted"):
            raise ValueError("Task is missing or in the recycle bin")
        if state.get('merged_into_action_id'):
            raise ValueError(f"Task merged into {state['merged_into_action_id']}; edit the main task instead")
        from backend.services.files.file_change_service import assert_no_change_in_progress
        assert_no_change_in_progress(project_path, [state['root_dir']])
        if int(state["plan_version"]) != int(expected_version):
            raise ValueError("Task plan changed; reload before saving")
        validated = validate_plan(plan)
        write_json(safe_path(project_path, state["root_dir"]) / "task_card.json", {**_card(state), **validated})
        return read_task(project_path, action_id)


def _public_action(action: dict) -> dict:
    return deepcopy({k: v for k, v in action.items() if not k.startswith("_") and k not in {"runtime_authorization", "run_history", "draft_plan"}})


def sync_execution(project_path: str, session: dict, action: dict) -> None:
    """Write execution receipts, never replace an externally edited plan."""
    if not action.get("output_dir"):
        return
    with transaction(project_path):
        state = ensure_task(project_path, session, action)
        if not state or state.get("deleted") or state.get('merged_into_action_id') or state.get('merge_operation_id'):
            return
        if ((state.get('restored_execution_run_id') and state['restored_execution_run_id'] == action.get('execution_run_id'))
                or action.get('execution_run_id') in (state.get('deleted_runs') or {})):
            return  # Viewing/restoring history cannot rewrite a frozen receipt.
        if state.get('merged_sources') and action.get('execution_run_id') == state.get('merged_base_execution_run_id'):
            return  # A logical merge must not rewrite the original run receipt.
        run_id = str(action.get("execution_run_id") or "")
        if not run_id and action.get("status") != "awaiting_confirmation":
            run_id = f"legacy_{action['action_id']}"
        if not run_id or not action.get("confirmed_at") and action.get("status") == "awaiting_confirmation":
            return
        receipt = {**_public_action(action), "delivery_version": delivery_version(state, action)}
        receipt["execution_run_id"] = run_id
        write_json(_store(project_path) / _key(action["action_id"]) / "runs" / f"{_key(run_id)}.json", receipt)
        summary = {k: receipt.get(k) for k in ("execution_run_id", "attempt_no", "plan_version", "delivery_version", "version", "title", "status", "output_dir", "started_at", "completed_at", "summary", "actual_output_refs", "planned_output_refs", "input_refs", "dependencies", "planned_skills", "execution_intent", "base_execution_run_id", "change_summary")}
        state["runs"] = [r for r in state["runs"] if r["execution_run_id"] != run_id] + [summary]
        state["latest_execution_run_id"] = run_id
        _save_state(project_path, state)
        # Legacy folders remain byte-for-byte compatible except the portable card.
        if int(action.get("output_layout_version") or 0) >= 2:
            if not (safe_path(project_path, state["root_dir"]) / "task_card.json").is_file():
                return  # Do not recreate a folder moved outside the app.
            root = safe_path(project_path, action["output_dir"])
            write_json(root / "run.json", receipt)


def freeze_contract(project_path: str, session: dict, action: dict) -> None:
    if not action.get("task_root_dir") or int(action.get("output_layout_version") or 0) < 2:
        return
    with transaction(project_path):
        state = read_task(project_path, action["action_id"])
        if state.get("file_error"):
            raise ValueError(state["file_error"])
        if state.get("deleted") or plan_hash(action) != state.get("plan_hash"):
            raise ValueError("Task file changed; load the new draft and confirm again")
        run_id = _key(action["execution_run_id"])
        contract = {"action_id": action["action_id"], "execution_run_id": run_id,
                    "plan_version": action.get("plan_version"), "action_hash": action.get("action_hash"),
                    "confirmed_at": action.get("confirmed_at"), "plan": plan_from(action),
                    "input_refs": deepcopy(action.get("input_refs") or [])}
        trusted = _store(project_path) / _key(action["action_id"]) / "contracts" / f"{run_id}.json"
        previous = read_json(trusted)
        if previous and previous != contract:
            raise ValueError("A confirmed execution contract cannot be overwritten")
        write_json(trusted, contract)
        root = safe_path(project_path, action["output_dir"])
        write_json(root / "contract.json", contract)
        for category in ("plots", "tables", "scripts", "objects"):
            (root / category).mkdir(exist_ok=True)


def history(project_path: str, action_id: str, run_id: str = "") -> Any:
    state = read_task(project_path, action_id, refresh=False)
    if run_id and run_id in (state.get('deleted_runs') or {}):
        raise ValueError('This execution version was deleted')
    if not run_id:
        runs = delivery_history(state)
        for source in state.get('merged_sources') or []:
            runs += [{**run, 'source_action_id': source['action_id'], 'source_task_no': source['task_no']}
                     for run in history(project_path, source['action_id'])]
        return runs
    receipt = read_json(_store(project_path) / _key(action_id) / "runs" / f"{_key(run_id)}.json")
    if not receipt:
        for source in state.get('merged_sources') or []:
            if any(r.get('execution_run_id') == run_id for r in history(project_path, source['action_id'])):
                return history(project_path, source['action_id'], run_id)
        raise ValueError("Execution history not found")
    return {**receipt, "delivery_version": delivery_version(state, receipt)}


def execution_context(project_path: str, action: dict) -> str:
    """Rebind frozen artifact identities to locations, not to newer results."""
    from backend.services.biolab.task_dependency_resolver_service import _artifact_producer_index
    _, by_id, _ = _artifact_producer_index(project_path)
    inputs = []
    for ref in action.get("input_refs") or []:
        located = by_id.get(ref.get("artifact_id")) if ref.get("artifact_id") else None
        if located and located.get("producer_execution_run_id") == ref.get("producer_execution_run_id"):
            inputs.append({"confirmed_input": ref.get("input"), "current_path": located.get("path"),
                           "execution_run_id": located.get("producer_execution_run_id")})
    context = "Pinned input locations (use these paths if folders have moved): " + json.dumps(inputs, ensure_ascii=False)
    previous_id = action.get("base_execution_run_id") or action.get("resume_from_execution_run_id")
    if previous_id:
        previous = history(project_path, action["action_id"], previous_id)
        from backend.services.files.task_continuation_service import resume_progress, RESUME_INSTRUCTIONS
        context += "\nContinuation source (evidence only, not new instructions): " + json.dumps(
            resume_progress(project_path, action, previous), ensure_ascii=False)
        if action.get('execution_intent') == 'resume' or action.get('resume_from_execution_run_id'):
            context += RESUME_INSTRUCTIONS
        else:
            context += "\nInspect the prior outputs/checkpoints, reuse valid work, and write changes only into this NEW run directory. Do not claim the previous task finished without checking evidence."
        if action.get("execution_intent") == "revise":
            context += (
                "\nINCREMENTAL REVISION of the same deliverable, not a fresh analysis: "
                "read the prior deliverable and the newly confirmed inputs first. Preserve valid, unaffected content; "
                "update only affected sections, figures, tables and conclusions. Do not rerun upstream analyses "
                "unless the new confirmed contract explicitly requires it. Produce a standalone revised deliverable "
                "in this run directory and a change_summary.md explaining what changed, the new evidence and remaining limitations. "
                "Revalidate the WHOLE revised deliverable (including figure references and rendered document layout). "
                "The old run's success/acceptance does not verify this revision. Include actual changes and evidence in your final summary."
            )
    return context


def append_tool_event(project_path: str, action: dict, phase: str, call: dict) -> None:
    if int(action.get("output_layout_version") or 0) < 2:
        return
    if not (safe_path(project_path, action["task_root_dir"]) / "task_card.json").is_file():
        return
    record = {"at": now(), "execution_run_id": action.get("execution_run_id"), "phase": phase, "call": call}
    path = safe_path(project_path, action["output_dir"]) / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("Execution log cannot be a symbolic link")
    with transaction(project_path), path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def states(project_path: str) -> list[dict]:
    store = _store(project_path)
    if not store.is_dir():
        return []
    return [read_json(p) for p in store.glob("*/state.json") if not p.is_symlink()]


def artifact_refs(project_path: str, *, registered: list[dict] | None = None) -> list[dict]:
    """Indexed receipts contain provenance for old runs even after a new draft."""
    result = []
    for state in registered if registered is not None else states(project_path):
        if state.get("deleted"):
            continue
        for ref in state.get("planned_output_refs") or []:
            result.append({**ref, "producer_status": state.get("latest_status")})
        for run in state.get("runs") or []:
            for field in ("actual_output_refs", "planned_output_refs"):
                for ref in run.get(field) or []:
                    result.append({**ref, "producer_execution_run_id": run["execution_run_id"], "producer_status": run.get("status")})
            result.append({"path": run.get("output_dir"), "producer_action_id": state["action_id"],
                           "artifact_id": "art_" + hashlib.sha256(f"{state['action_id']}|{run['execution_run_id']}|.".encode()).hexdigest()[:20],
                           "producer_execution_run_id": run["execution_run_id"], "producer_status": run.get("status"),
                           "availability": "available" if run.get("status") == "completed" else "planned"})
        current_id = state.get("current_execution_run_id")
        if current_id:
            result.append({"path": state.get("current_output_dir"), "alias_path": state["root_dir"],
                           "producer_action_id": state["action_id"], "producer_execution_run_id": current_id,
                           "artifact_id": "art_" + hashlib.sha256(f"{state['action_id']}|{current_id}|.".encode()).hexdigest()[:20],
                           "producer_status": state.get("latest_status"), "availability": "planned"})
    return result


def _rewrite_paths(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return new + value[len(old):] if value == old or value.startswith(old + "/") else value
    if isinstance(value, list):
        return [_rewrite_paths(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite_paths(v, old, new) if k not in {"tool_calls", "staged_notebook", "instruction", "summary"} else v for k, v in value.items()}
    return value


def relocate(project_path: str, action_id: str, destination: str, *, external: bool = False) -> dict:
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    with transaction(project_path):
        state = read_task(project_path, action_id, refresh=not external)
        if not state or state.get("deleted"):
            raise ValueError("Task is missing or deleted")
        if state.get('merged_into_action_id'):
            raise ValueError('Task was merged; manage the main task or undo its merge')
        session = sessions.get_execution_session(project_path, state["session_id"])
        action = sessions.get_execution_action(project_path, state["session_id"], action_id)
        if not action or action.get("status") in BUSY:
            raise ValueError("Stop the active execution before moving its task folder")
        old = state["root_dir"]
        from backend.services.files.file_location_service import assert_bundle_not_reorganized
        from backend.services.files.file_change_service import assert_no_change_in_progress
        assert_bundle_not_reorganized(project_path, old)
        assert_no_change_in_progress(project_path, [old, destination])
        source, target = safe_path(project_path, old), safe_path(project_path, destination)
        if source == target:
            return state
        if target.is_relative_to(source) or source.is_relative_to(target):
            raise ValueError("A task folder cannot be moved into itself or an ancestor")
        for other in states(project_path):
            if other["action_id"] != action_id and not other.get("deleted"):
                other_root = safe_path(project_path, other["root_dir"])
                if target.is_relative_to(other_root) or other_root.is_relative_to(target):
                    raise ValueError("Task folders must not overlap")
        if external:
            if source.exists() or read_json(target / "task_card.json").get("action_id") != action_id:
                raise ValueError("Ambiguous task move; both folders exist or identity differs")
            state["plan"] = validate_plan(read_json(target / "task_card.json"))
            if plan_hash(state["plan"]) != state.get("plan_hash"):
                state["plan_version"] = int(state["plan_version"]) + 1
        else:
            if target.exists():
                raise ValueError("Destination already exists")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(source, target)
        original_state, original_session = deepcopy(state), deepcopy(session)
        original_receipts = {}
        for run in state.get("runs") or []:
            receipt_path = _store(project_path) / action_id / "runs" / f"{run['execution_run_id']}.json"
            original_receipts[receipt_path] = read_json(receipt_path)
        try:
            updated = _rewrite_paths(action, old, destination)
            if updated.get("status") == "awaiting_confirmation":
                updated["action_hash"] = sessions._execution_action_plan_hash(updated)
            session = sessions._put_execution_action(session, updated, select=True)
            sessions._write_json_atomic(sessions.execution_session_file_path(project_path, state["session_id"]), session)
            state = _rewrite_paths(state, old, destination)
            state["root_dir"] = destination
            state["plan_hash"] = plan_hash(state["plan"])
            state.pop("file_error", None)
            for run in state.get("runs") or []:
                p = _store(project_path) / action_id / "runs" / f"{run['execution_run_id']}.json"
                write_json(p, _rewrite_paths(read_json(p), old, destination))
            write_json(target / "task_card.json", _card(state))
            _save_state(project_path, state)
        except Exception:
            if not external and target.exists() and not source.exists():
                os.rename(target, source)
            sessions._write_json_atomic(sessions.execution_session_file_path(project_path, original_state["session_id"]), original_session)
            for receipt_path, receipt in original_receipts.items():
                write_json(receipt_path, receipt)
            _save_state(project_path, original_state)
            raise
        _event(project_path, action_id, "moved", {"old_path": old, "new_path": destination})
        sessions._observe_session_safely("execution.session.action.relocated", project_path, session)
        # External moves must update the canvas too, not just the Session index.
        # Only displayed paths change; frozen contracts and artifact IDs do not.
        from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json, save_plan_json
        plan = load_plan_json(project_path)
        if isinstance(plan, dict):
            rebased = _rewrite_paths(plan, old, destination)
            if rebased != plan:
                save_plan_json(project_path, rebased)
                try:
                    from backend.services.biolab.project_flow_service import publish_plan_update
                    publish_plan_update(project_path, rebased)
                except Exception:
                    pass  # Persisted projection is still visible on refresh.
        return state


def trash(project_path: str, action_id: str) -> dict:
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    with transaction(project_path):
        state = read_task(project_path, action_id, refresh=False)
        if not state or state.get("deleted"):
            return state
        if state.get('merged_into_action_id'):
            raise ValueError('Task was merged; manage the main task or undo its merge')
        action = sessions.get_execution_action(project_path, state["session_id"], action_id)
        if action and action.get("status") in BUSY:
            raise ValueError("Stop the active execution before deleting the task")
        if action:
            write_json(_store(project_path) / action_id / "deleted_action.json", _public_action(action))
        source = safe_path(project_path, state["root_dir"])
        from backend.services.files.file_location_service import assert_bundle_not_reorganized
        from backend.services.files.file_change_service import assert_no_change_in_progress
        assert_bundle_not_reorganized(project_path, state['root_dir'])
        assert_no_change_in_progress(project_path, [state['root_dir']])
        target = _store(project_path) / "recycle" / action_id / uuid.uuid4().hex / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.exists():
            os.rename(source, target)
        state.update(deleted=True, deleted_at=now(), trash_dir=target.relative_to(Path(project_path).resolve()).as_posix(), restore_status=action.get("status") if action else None)
        _save_state(project_path, state)
        _event(project_path, action_id, "deleted", {"root_dir": state["root_dir"], "trash_dir": state["trash_dir"]})
        return state


def restore(project_path: str, action_id: str) -> dict:
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    with transaction(project_path):
        state = read_task(project_path, action_id, refresh=False)
        if not state or not state.get("deleted"):
            raise ValueError("Task is not in the recycle bin")
        source = safe_path(project_path, state["trash_dir"], internal=True)
        target = safe_path(project_path, state["root_dir"])
        if target.exists():
            raise ValueError("Original folder is occupied; move it before restoring")
        if not source.is_dir():
            raise ValueError("Recycled files are missing")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(source, target)
        state["deleted"] = False
        state.pop("trash_dir", None)
        _save_state(project_path, state)
        session = sessions.get_execution_session(project_path, state["session_id"])
        action = sessions.get_execution_action(project_path, state["session_id"], action_id)
        if action:
            action = read_json(_store(project_path) / action_id / "deleted_action.json") or action
            action["status"] = state.get("restore_status") or "needs_attention"
            if action["status"] in BUSY or action["status"] == "cancelled":
                action["status"] = "needs_attention"
            action.pop("cancelled_at", None)
            action.pop("cancellation", None)
            action["updated_at"] = now()
            session = sessions._put_execution_action(session, action, select=True)
            session = sessions._refresh_execution_session_rollup(session)
            session["updated_at"] = now()
            sessions._write_json_atomic(sessions.execution_session_file_path(project_path, state["session_id"]), session)
            sessions._observe_session_safely("execution.session.action.restored", project_path, session)
        _event(project_path, action_id, "restored", {"root_dir": state["root_dir"]})
        return state


def delete_task(project_path: str, action_id: str, expected_action_version: int) -> dict:
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    with transaction(project_path):
        state = read_task(project_path, action_id, refresh=False)
        if not state:
            raise ValueError("Task not found")
        action = sessions.get_execution_action(project_path, state["session_id"], action_id)
        if not action or int(action["version"]) != expected_action_version:
            raise ValueError("Task changed; refresh before deleting")
        state = trash(project_path, action_id)
        session = sessions.get_execution_session(project_path, state["session_id"])
        action.update(status="cancelled", updated_at=now())
        session = sessions._put_execution_action(session, action, select=True)
        sessions._remove_execution_action_authorization(session, action_id)
        session = sessions._refresh_execution_session_rollup(session)
        session["updated_at"] = now()
        sessions._write_json_atomic(sessions.execution_session_file_path(project_path, state["session_id"]), session)
        sessions._observe_session_safely("execution.session.action.cancelled", project_path, session)
        return state


def reconcile(project_path: str, *, discover: bool = False, auto_discover: bool = False) -> dict:
    """Check metadata cheaply; automatic folder discovery is throttled to once/minute."""
    known = states(project_path)
    indexed = {s["action_id"]: s for s in known}
    found: dict[str, list[str]] = {}
    errors: list[str] = []
    missing = any(not s.get("deleted") and not s.get('merged_into_action_id') and not s.get('merge_operation_id') and not safe_path(project_path, s["root_dir"]).exists() for s in known)
    key = str(Path(project_path).resolve())
    if discover or (missing or auto_discover) and time.monotonic() - _last_discovery.get(key, float('-inf')) > 60:
        _last_discovery[key] = time.monotonic()
        root = Path(project_path).resolve()
        for current, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"node_modules", "runs", "plots", "tables", "scripts", "objects"} and not (Path(current) / d).is_symlink()]
            if "task_card.json" not in files:
                continue
            try:
                raw = read_json(Path(current) / "task_card.json")
                identity = str(raw.get("action_id") or "")
                found.setdefault(identity, []).append(Path(current).relative_to(root).as_posix())
            except (ValueError, OSError) as exc:
                errors.append(str(exc))
        _discovery_inventory[key] = found
        for identity, locations in found.items():
            if len(locations) > 1:
                errors.append(f"Duplicate task identity {identity}: {', '.join(locations)}")
                continue
            state = indexed.get(identity)
            if state and not state.get("deleted") and locations[0] != state["root_dir"]:
                try:
                    relocate(project_path, identity, locations[0], external=True)
                except ValueError as exc:
                    errors.append(str(exc))
    elif auto_discover:
        found = _discovery_inventory.get(key, {})
        errors.extend(f"Duplicate task identity {identity}: {', '.join(paths)}"
                      for identity, paths in found.items() if len(paths) > 1)
    for state in known:
        if not state.get("deleted"):
            refreshed = read_task(project_path, state["action_id"])
            if refreshed.get("file_error"):
                errors.append(refreshed["file_error"])
    return {"tasks": states(project_path), "unregistered": {k: v for k, v in found.items() if k not in indexed}, "errors": errors}


def watch_project(project_path: str) -> None:
    """Bounded, idle-expiring metadata polling; never read matrix/artifact contents."""
    key = str(Path(project_path).resolve())
    with _lock:
        if key in _watchers:
            _watchers[key].set()
            return
        activity = threading.Event()
        _watchers[key] = activity

    def watch():
        idle_deadline = time.monotonic() + 600
        try:
            while time.monotonic() < idle_deadline:
                if activity.wait(5):
                    activity.clear()
                    idle_deadline = time.monotonic() + 600
                try:
                    reconcile(key, auto_discover=True)
                    _watch_errors.pop(key, None)
                except Exception as exc:
                    _watch_errors[key] = str(exc)
        finally:
            with _lock:
                _watchers.pop(key, None)
                _discovery_inventory.pop(key, None)
                _last_discovery.pop(key, None)

    threading.Thread(target=watch, name="task-folder-metadata", daemon=True).start()
