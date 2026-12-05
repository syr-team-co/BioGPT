from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.biolab.task_dependency_resolver_service import (
    build_output_refs,
    dependency_readiness,
    resolve_action_dependencies,
)
from backend.services.biolab.task_output_layout_service import (
    allocate_task_output_layout,
    normalize_expected_outputs,
    task_staging_output_dir,
)
from backend.services.biolab.workspace.workspace_paths import (
    biolab_dir,
    execution_session_checkpoints_dir_path,
    execution_session_dir_path,
    execution_session_file_path,
    execution_session_kernel_state_path,
    execution_session_steps_path,
    execution_sessions_dir_path,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.files import task_bundle_service as task_bundles

logger = get_logger(__name__)

_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_RUNTIME_ACTION_AUTHORIZATION_KEY = "_private_runtime_metadata"
_RUNTIME_ACTION_AUTHORIZATIONS_KEY = "_private_runtime_metadata_by_action"
_SESSION_ACTION_LOCK = task_bundles._lock
_SESSION_MIGRATION_LOCK = threading.RLock()
_SESSION_MIGRATION_CACHE: dict[str, dict[str, Any]] = {}
EXECUTION_SESSION_SCHEMA_VERSION = 2
EXECUTION_ACTION_SESSION_PROTOCOL = "execution_action_v1"
LEGACY_TASK_SESSION_PROTOCOL = "legacy_task_v1"
_ACTIVE_ACTION_STATUSES = {
    "awaiting_confirmation",
    "confirmed",
    "queued_resources",
    "queued",
    "running",
    "reviewing",
}
_TERMINAL_ACTION_STATUSES = {
    "completed",
    "needs_attention",
    "failed",
    "cancelled",
}
_RUNTIME_SLOT_ACTIVE_STATUSES = {"reserved", "running"}
_RUNTIME_OWNER_ID = f"runtime_{uuid.uuid4().hex[:16]}"


def _runtime_slot_capacity() -> int:
    try:
        return max(
            1,
            min(
                16,
                int(os.environ.get("BIOLAB_SPECIALIST_RUNTIME_SLOTS", "2") or 2),
            ),
        )
    except (TypeError, ValueError):
        return 2


def _normalize_runtime_slots(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in list(value or [])[:64] if isinstance(value, list) else []:
        if not isinstance(raw, dict):
            continue
        action_id = str(raw.get("action_id") or "").strip()
        slot_id = str(raw.get("slot_id") or "").strip()
        status = str(raw.get("status") or "reserved").strip().lower()
        if not action_id or not slot_id or action_id in seen:
            continue
        try:
            slot_units = max(1, int(raw.get("slot_units") or 1))
        except (TypeError, ValueError):
            slot_units = 1
        rows.append(
            {
                **raw,
                "slot_id": slot_id,
                "action_id": action_id,
                "status": status,
                "slot_units": slot_units,
            }
        )
        seen.add(action_id)
    return rows


def _action_slot_units(action: dict[str, Any], capacity: int) -> int:
    request = (
        dict(action.get("resource_request") or {})
        if isinstance(action.get("resource_request"), dict)
        else {}
    )
    try:
        requested = max(1, int(request.get("slot_units") or 1))
    except (TypeError, ValueError):
        requested = 1
    if bool(request.get("exclusive")) or str(action.get("risk_level") or "").lower() == "high":
        return capacity
    return min(capacity, requested)


def _normalize_execution_session_actions(
    session: dict[str, Any],
    *,
    selected_action_id: str | None = None,
) -> dict[str, Any]:
    """Migrate legacy current_action state and refresh compatibility projections."""

    normalized = dict(session or {})
    rows: list[dict[str, Any]] = []
    indexes: dict[str, int] = {}
    raw_actions = normalized.get("actions")
    iterable = raw_actions if isinstance(raw_actions, list) else []
    for raw in iterable:
        if not isinstance(raw, dict):
            continue
        action = dict(raw)
        action_id = str(action.get("action_id") or "").strip()
        if not action_id:
            continue
        if action_id in indexes:
            rows[indexes[action_id]] = action
            continue
        indexes[action_id] = len(rows)
        rows.append(action)

    legacy = normalized.get("current_action")
    if isinstance(legacy, dict):
        legacy_action = dict(legacy)
        legacy_id = str(legacy_action.get("action_id") or "").strip()
        if legacy_id:
            if legacy_id in indexes:
                # Existing code may still update the compatibility projection.
                # Prefer the copy with the newest timestamp and otherwise merge it.
                idx = indexes[legacy_id]
                canonical = rows[idx]
                canonical_time = str(canonical.get("updated_at") or "")
                legacy_time = str(legacy_action.get("updated_at") or "")
                rows[idx] = (
                    {**canonical, **legacy_action}
                    if legacy_time >= canonical_time
                    else {**legacy_action, **canonical}
                )
            else:
                indexes[legacy_id] = len(rows)
                rows.append(legacy_action)

    requested_selected = str(
        selected_action_id
        or normalized.get("selected_action_id")
        or (legacy.get("action_id") if isinstance(legacy, dict) else "")
        or ""
    ).strip()
    if requested_selected not in indexes:
        requested_selected = (
            str(rows[-1].get("action_id") or "").strip() if rows else ""
        )

    active_ids = [
        str(action.get("action_id") or "").strip()
        for action in rows
        if str(action.get("status") or "").strip().lower()
        in _ACTIVE_ACTION_STATUSES
    ]
    slots = _normalize_runtime_slots(normalized.get("runtime_slots"))
    active_id_set = set(active_ids)
    slots = [
        slot
        for slot in slots
        if slot.get("action_id") in active_id_set
        and str(slot.get("status") or "").lower() in _RUNTIME_SLOT_ACTIVE_STATUSES
    ]

    normalized["actions"] = rows
    normalized["active_action_ids"] = active_ids
    normalized["runtime_slots"] = slots
    normalized["runtime_slot_capacity"] = _runtime_slot_capacity()
    normalized["selected_action_id"] = requested_selected or None
    normalized["current_action"] = (
        dict(rows[indexes[requested_selected]]) if requested_selected in indexes else None
    )
    normalized["schema_version"] = EXECUTION_SESSION_SCHEMA_VERSION
    normalized["session_protocol"] = _infer_execution_session_protocol(normalized)
    return normalized


def _normalize_requested_session_protocol(value: Any) -> str:
    protocol = str(value or "").strip().lower()
    if protocol == EXECUTION_ACTION_SESSION_PROTOCOL:
        return EXECUTION_ACTION_SESSION_PROTOCOL
    return LEGACY_TASK_SESSION_PROTOCOL


def _infer_execution_session_protocol(session: dict[str, Any]) -> str:
    explicit = str((session or {}).get("session_protocol") or "").strip().lower()
    if explicit in {
        EXECUTION_ACTION_SESSION_PROTOCOL,
        LEGACY_TASK_SESSION_PROTOCOL,
    }:
        return explicit
    actions = (session or {}).get("actions")
    if isinstance(actions, list) and any(isinstance(item, dict) for item in actions):
        return EXECUTION_ACTION_SESSION_PROTOCOL
    current_action = (session or {}).get("current_action")
    if isinstance(current_action, dict) and str(
        current_action.get("action_id") or ""
    ).strip():
        return EXECUTION_ACTION_SESSION_PROTOCOL
    if str((session or {}).get("task_id") or "").strip().startswith("act_"):
        return EXECUTION_ACTION_SESSION_PROTOCOL
    if isinstance((session or {}).get(_RUNTIME_ACTION_AUTHORIZATION_KEY), dict):
        return EXECUTION_ACTION_SESSION_PROTOCOL
    if isinstance((session or {}).get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY), dict):
        return EXECUTION_ACTION_SESSION_PROTOCOL
    return LEGACY_TASK_SESSION_PROTOCOL


def is_execution_action_session(session: dict[str, Any] | None) -> bool:
    return bool(session) and _infer_execution_session_protocol(dict(session or {})) == (
        EXECUTION_ACTION_SESSION_PROTOCOL
    )


def _get_execution_action_from_session(
    session: dict[str, Any], action_id: str | None = None
) -> dict[str, Any] | None:
    normalized = _normalize_execution_session_actions(
        session,
        selected_action_id=action_id,
    )
    clean_action_id = str(action_id or normalized.get("selected_action_id") or "").strip()
    for action in list(normalized.get("actions") or []):
        if isinstance(action, dict) and str(action.get("action_id") or "").strip() == clean_action_id:
            return dict(action)
    return None


def _put_execution_action(
    session: dict[str, Any],
    action: dict[str, Any],
    *,
    select: bool = True,
) -> dict[str, Any]:
    action_id = str(action.get("action_id") or "").strip()
    if not action_id:
        raise ValueError("Execution action ID is missing")
    normalized = _normalize_execution_session_actions(session)
    rows = [dict(item) for item in list(normalized.get("actions") or []) if isinstance(item, dict)]
    replaced = False
    for index, existing in enumerate(rows):
        if str(existing.get("action_id") or "").strip() == action_id:
            rows[index] = dict(action)
            replaced = True
            break
    if not replaced:
        rows.append(dict(action))
    normalized["actions"] = rows
    if select:
        normalized["selected_action_id"] = action_id
        normalized["current_action"] = dict(action)
    elif str(normalized.get("selected_action_id") or "").strip() == action_id:
        normalized["current_action"] = dict(action)
    return _normalize_execution_session_actions(normalized)


def _refresh_execution_session_rollup(session: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_execution_session_actions(session)
    actions = [
        dict(action)
        for action in list(normalized.get("actions") or [])
        if isinstance(action, dict)
    ]
    statuses = {
        str(action.get("status") or "").strip().lower() for action in actions
    }
    if "running" in statuses:
        session_status = "running"
    elif "reviewing" in statuses:
        session_status = "reviewing"
    elif "queued" in statuses:
        session_status = "queued"
    elif "queued_resources" in statuses:
        session_status = "queued_resources"
    elif "confirmed" in statuses:
        session_status = "confirmed"
    elif "awaiting_confirmation" in statuses:
        session_status = "awaiting_confirmation"
    elif actions and statuses.issubset(_TERMINAL_ACTION_STATUSES):
        session_status = "idle"
    else:
        session_status = str(normalized.get("status") or "idle")
    normalized["status"] = session_status
    selected = normalized.get("current_action")
    normalized["task_id"] = (
        str(selected.get("action_id") or "").strip()
        if isinstance(selected, dict)
        else None
    ) or None
    return normalized


def _remove_execution_action_authorization(
    session: dict[str, Any], action_id: str
) -> None:
    authorizations = session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY)
    if isinstance(authorizations, dict):
        authorizations = dict(authorizations)
        authorizations.pop(str(action_id or "").strip(), None)
        if authorizations:
            session[_RUNTIME_ACTION_AUTHORIZATIONS_KEY] = authorizations
        else:
            session.pop(_RUNTIME_ACTION_AUTHORIZATIONS_KEY, None)
    legacy = session.get(_RUNTIME_ACTION_AUTHORIZATION_KEY)
    if isinstance(legacy, dict) and str(legacy.get("action_id") or "") == str(action_id or ""):
        session.pop(_RUNTIME_ACTION_AUTHORIZATION_KEY, None)


def _normalize_staged_code_paths(code: str, project_path: str) -> str:
    """Canonicalize container paths before a staged notebook is shown or hashed."""

    if not code or not project_path:
        return code
    project_name = os.path.basename(os.path.abspath(project_path)).strip()
    if not project_name:
        return code
    replacements = [
        (
            f"/workspace/project_data/project_data/files/{project_name}/",
            "/workspace/project_data/",
        ),
        (
            f"/workspace/project_data/project_data/files/{project_name}",
            "/workspace/project_data",
        ),
        ("/workspace/project_data/project_data/", "/workspace/project_data/"),
        (f"files/{project_name}/", ""),
    ]
    normalized = code
    for old, new in replacements:
        normalized = normalized.replace(old, new)
    return normalized


def _runtime_authorization_digest(
    *,
    token: str,
    session_id: str,
    action_id: str,
    action_version: int,
    notebook_hash: str,
) -> str:
    binding = "\0".join(
        [session_id, action_id, str(int(action_version)), notebook_hash]
    ).encode("utf-8")
    return hmac.new(token.encode("utf-8"), binding, hashlib.sha256).hexdigest()


def log_info(*parts) -> None:
    logger.info(to_log_message(*parts))


def log_warning(*parts) -> None:
    logger.warning(to_log_message(*parts))


def _observe_session_safely(
    event_type: str,
    project_path: str,
    session: dict[str, Any],
    *,
    reason: str = "",
) -> None:
    selected = session.get("current_action")
    if isinstance(selected, dict) and selected.get("task_root_dir"):
        task_bundles.sync_execution(project_path, session, selected)
    try:
        from backend.services.observer.observer_engine import observer_engine

        session_id = str(session.get("session_id") or "").strip()
        updated_at = str(session.get("updated_at") or "").strip()
        observable_session = dict(session)
        observable_session.pop(_RUNTIME_ACTION_AUTHORIZATION_KEY, None)
        observable_session.pop(_RUNTIME_ACTION_AUTHORIZATIONS_KEY, None)
        # Observer owns the hot project projection, not the verbose Tool Call
        # transcript or executable code. Those remain canonical in the
        # Execution Session and Details UI.
        raw_action = observable_session.get("current_action")
        if isinstance(raw_action, dict):
            observable_action = dict(raw_action)
            observable_action.pop("tool_calls", None)
            observable_action.pop("staged_notebook", None)
            observable_session["current_action"] = observable_action
        observable_session["actions"] = [
            {
                key: value
                for key, value in dict(action).items()
                if key not in {"tool_calls", "staged_notebook"}
            }
            for action in list(observable_session.get("actions") or [])
            if isinstance(action, dict)
        ]
        observer_engine.observe_execution_session_event(
            event_type=event_type,
            project_path=project_path,
            session=observable_session,
            reason=reason,
            idempotency_key=f"{event_type}:{session_id}:{updated_at}:{reason}",
        )
        if event_type == 'execution.session.action.run_deleted':
            return  # The trusted remaining delivery is projected by task.bundle.run_deleted.
        if (event_type == "execution.session.action.cancelled"
                and isinstance(raw_action, dict) and raw_action.get("cancellation_scope") == "update"):
            # The cancelled run is already recorded above (and in its receipt).
            # Cancelling an unconfirmed revision must not cancel the completed
            # logical task or invalidate the original delivery in Observer.
            return
        task_id = str(session.get("task_id") or "").strip()
        session_status = str(session.get("status") or "").strip().lower()
        if task_id and event_type == "execution.session.interrupted":
            observer_engine.transition_task(
                project_path,
                task_id,
                status="blocked",
                reason=reason or "Execution session interrupted.",
                execution_session_id=session_id,
                source="execution_session",
                idempotency_key=f"task-blocked:{task_id}:{session_id}:{updated_at}",
            )
        elif task_id and session_status == "queued":
            action = (
                session.get("current_action")
                if isinstance(session.get("current_action"), dict)
                else {}
            )
            observer_engine.transition_task(
                project_path,
                task_id,
                status="queued",
                reason="Execution session queued.",
                execution_session_id=session_id,
                task={
                    "task_id": task_id,
                    "task_no": str(action.get("task_no") or "").strip() or None,
                    "title": str(action.get("title") or task_id),
                    "instruction": str(action.get("instruction") or ""),
                    "output_dir": str(action.get("output_dir") or "").strip() or None,
                    "inputs": list(action.get("inputs") or []),
                    "input_refs": list(action.get("input_refs") or []),
                    "dependencies": list(action.get("dependencies") or []),
                    "expected_outputs": list(action.get("expected_outputs") or []),
                    "planned_output_refs": list(
                        action.get("planned_output_refs") or []
                    ),
                },
                source="execution_session",
                idempotency_key=f"task-queued:{task_id}:{session_id}:{updated_at}",
            )
        elif task_id and event_type == "execution.session.action.cancelled":
            action = (
                session.get("current_action")
                if isinstance(session.get("current_action"), dict)
                else {}
            )
            observer_engine.transition_task(
                project_path,
                task_id,
                status="cancelled",
                reason=reason or str(action.get("cancellation_reason") or "").strip(),
                summary=str(action.get("summary") or "").strip(),
                output_files=list(action.get("output_files") or []),
                execution_session_id=session_id,
                task={
                    "task_id": task_id,
                    "task_no": str(action.get("task_no") or "").strip() or None,
                    "title": str(action.get("title") or task_id),
                    "instruction": str(action.get("instruction") or ""),
                    "output_dir": str(action.get("output_dir") or "").strip() or None,
                    "inputs": list(action.get("inputs") or []),
                    "input_refs": list(action.get("input_refs") or []),
                    "dependencies": list(action.get("dependencies") or []),
                    "expected_outputs": list(action.get("expected_outputs") or []),
                    "planned_output_refs": list(
                        action.get("planned_output_refs") or []
                    ),
                    "actual_output_refs": list(
                        action.get("actual_output_refs") or []
                    ),
                },
                source="execution_session",
                idempotency_key=f"task-cancelled:{task_id}:{session_id}:{updated_at}",
            )
        elif task_id and event_type == "execution.session.action.completed":
            action = session.get("current_action") if isinstance(session.get("current_action"), dict) else {}
            observer_engine.transition_task(
                project_path,
                task_id,
                status="succeeded",
                summary=str(action.get("summary") or "").strip(),
                output_files=list(action.get("output_files") or []),
                execution_session_id=session_id,
                task={
                    "task_id": task_id,
                    "task_no": str(action.get("task_no") or "").strip() or None,
                    "output_dir": str(action.get("output_dir") or "").strip() or None,
                    "inputs": list(action.get("inputs") or []),
                    "input_refs": list(action.get("input_refs") or []),
                    "dependencies": list(action.get("dependencies") or []),
                    "expected_outputs": list(action.get("expected_outputs") or []),
                    "planned_output_refs": list(
                        action.get("planned_output_refs") or []
                    ),
                    "actual_output_refs": list(
                        action.get("actual_output_refs") or []
                    ),
                    "result_digest": (
                        dict(action.get("result_digest") or {})
                        if isinstance(action.get("result_digest"), dict)
                        else None
                    ),
                },
                source="execution_session",
                idempotency_key=f"task-succeeded:{task_id}:{session_id}:{updated_at}",
            )
        elif task_id and event_type == "execution.session.action.needs_attention":
            action = session.get("current_action") if isinstance(session.get("current_action"), dict) else {}
            digest = action.get("result_digest") if isinstance(action.get("result_digest"), dict) else {}
            limitations = [str(item).strip() for item in list(digest.get("limitations") or []) if str(item).strip()]
            observer_engine.transition_task(
                project_path,
                task_id,
                status="blocked",
                reason=(limitations[0] if limitations else "The execution succeeded, but the task goal needs review."),
                summary=str(action.get("summary") or "").strip(),
                output_files=list(action.get("output_files") or []),
                execution_session_id=session_id,
                task={"task_id": task_id, "result_digest": dict(digest)},
                source="execution_session",
                idempotency_key=f"task-needs-attention:{task_id}:{session_id}:{updated_at}",
            )
    except Exception as exc:
        log_warning("[Observer] Failed to record execution session event:", event_type, exc)


def _observe_step_safely(
    event_type: str,
    project_path: str,
    session: dict[str, Any],
    step: dict[str, Any],
) -> None:
    try:
        from backend.services.observer.observer_engine import observer_engine

        observable_session = dict(session)
        observable_session.pop(_RUNTIME_ACTION_AUTHORIZATION_KEY, None)
        observable_session.pop(_RUNTIME_ACTION_AUTHORIZATIONS_KEY, None)
        observer_engine.observe_execution_step_event(
            event_type=event_type,
            project_path=project_path,
            session=observable_session,
            step=step,
        )
    except Exception as exc:
        log_warning("[Observer] Failed to record execution step event:", event_type, exc)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _write_json_atomic(path: str, payload: Any) -> None:
    if not path:
        return
    from backend.services.mapcore.binding import guard_metadata_path
    guard_metadata_path(path, "Legacy Execution Session write")
    parent = Path(path).parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
    os.replace(tmp_path, path)


def _read_json(path: str, fallback: Any) -> Any:
    from backend.services.mapcore.binding import guard_metadata_path
    if path:
        guard_metadata_path(path, "Legacy Execution Session read")
    if not path or not os.path.exists(path):
        return fallback
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        log_warning("[ExecutionSession] Failed to read JSON:", path, exc)
        return fallback


def _execution_session_migration_marker_path(project_path: str) -> str:
    workspace_root = biolab_dir(project_path)
    if not workspace_root:
        return ""
    return os.path.join(
        workspace_root,
        "migrations",
        f"execution_sessions_v{EXECUTION_SESSION_SCHEMA_VERSION}.json",
    )


def migrate_execution_sessions_once(project_path: str) -> dict[str, Any]:
    """Persist the canonical multi-action Session schema exactly once per project.

    Older files only stored ``current_action`` and had no protocol boundary. The
    migration copies that action into ``actions``, derives active IDs/runtime
    slots, and labels each Session as canonical Action or isolated legacy task.
    It never changes action status, timestamps, steps, checkpoints, or outputs.
    """
    from backend.services.mapcore.binding import require_legacy
    require_legacy(project_path, "Legacy Execution Session migration")
    marker_path = _execution_session_migration_marker_path(project_path)
    if not marker_path:
        return {
            "schema_version": EXECUTION_SESSION_SCHEMA_VERSION,
            "status": "skipped",
            "reason": "project_path_unavailable",
        }
    project_key = os.path.normcase(os.path.abspath(str(project_path or "")))
    with _SESSION_MIGRATION_LOCK:
        cached = _SESSION_MIGRATION_CACHE.get(project_key)
        if isinstance(cached, dict):
            return dict(cached)
        marker = _read_json(marker_path, None)
        try:
            marker_version = int((marker or {}).get("schema_version") or 0)
        except (TypeError, ValueError):
            marker_version = 0
        if (
            isinstance(marker, dict)
            and marker_version >= EXECUTION_SESSION_SCHEMA_VERSION
            and str(marker.get("status") or "").strip().lower() == "completed"
        ):
            _SESSION_MIGRATION_CACHE[project_key] = dict(marker)
            return dict(marker)

        sessions_root = execution_sessions_dir_path(project_path)
        scanned = 0
        migrated = 0
        canonical = 0
        legacy = 0
        migrated_ids: list[str] = []
        if sessions_root and os.path.isdir(sessions_root):
            for child in sorted(Path(sessions_root).iterdir(), key=lambda item: item.name):
                if not child.is_dir():
                    continue
                session_file = child / "session.json"
                if not session_file.is_file():
                    continue
                payload = _read_json(str(session_file), None)
                if not isinstance(payload, dict):
                    continue
                scanned += 1
                normalized = _normalize_execution_session_actions(payload)
                if is_execution_action_session(normalized):
                    canonical += 1
                else:
                    legacy += 1
                if normalized != payload:
                    _write_json_atomic(str(session_file), normalized)
                    migrated += 1
                    migrated_ids.append(
                        str(normalized.get("session_id") or child.name)
                    )

        result = {
            "schema_version": EXECUTION_SESSION_SCHEMA_VERSION,
            "status": "completed",
            "completed_at": _utc_now(),
            "sessions_scanned": scanned,
            "sessions_migrated": migrated,
            "canonical_action_sessions": canonical,
            "legacy_task_sessions": legacy,
            "migrated_session_ids": migrated_ids,
        }
        _write_json_atomic(marker_path, result)
        _SESSION_MIGRATION_CACHE[project_key] = dict(result)
        return dict(result)


def _default_kernel_state(*, language: str = "python") -> dict[str, Any]:
    return {
        "loaded_objects": [],
        "working_dir": "/workspace/project_data",
        "language": str(language or "python").strip().lower() or "python",
        "runtime_mode": "kernel_session",
        "status": "idle",
        "updated_at": _utc_now(),
    }


def _compact_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    return {key: value for key, value in metadata.items() if value not in (None, "")}


def _normalize_text_list(
    value: Any,
    *,
    max_items: int,
    max_chars: int,
) -> list[str]:
    if isinstance(value, str):
        candidates = [value]
    elif isinstance(value, (list, tuple)):
        candidates = list(value)
    else:
        candidates = []
    rows: list[str] = []
    for item in candidates:
        text = str(item or "").strip()
        if not text:
            continue
        rows.append(text[:max_chars])
        if len(rows) >= max_items:
            break
    return rows


def _normalize_specialist_plan(value: Any) -> list[str]:
    if isinstance(value, dict):
        value = value.get("steps") or value.get("items") or value.get("plan")
    return _normalize_text_list(value, max_items=30, max_chars=1200)


def _normalize_execution_action_skills(value: Any) -> list[dict[str, Any]]:
    """Normalize planned/activated Skill bindings stored on an Action contract."""

    if not isinstance(value, (list, tuple)):
        return []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in list(value)[:30]:
        item = {"skill_id": raw} if isinstance(raw, str) else raw
        if not isinstance(item, dict):
            continue
        skill_id = str(item.get("skill_id") or item.get("id") or "").strip()
        if not skill_id or skill_id in seen:
            continue
        seen.add(skill_id)
        rows.append(
            {
                "skill_id": skill_id[:240],
                "display_name": str(
                    item.get("display_name") or item.get("name") or skill_id
                ).strip()[:500]
                or skill_id[:240],
                "reason": str(item.get("reason") or "").strip()[:1200],
                "description": str(item.get("description") or "").strip()[:1200],
                "source_kind": str(item.get("source_kind") or "").strip()[:120],
                "source_slug": str(item.get("source_slug") or "").strip()[:240],
                **({"location": str(item["location"])[:1000]} if item.get("location") else {}),
            }
        )
    return rows


def _normalize_code_provenance(value: Any) -> dict[str, Any]:
    source = dict(value or {}) if isinstance(value, dict) else {}
    mode = str(source.get("mode") or "self_written").strip().lower()
    if mode not in {"self_written", "referenced"}:
        mode = "self_written"
    references: list[dict[str, Any]] = []
    raw_references = source.get("references")
    if isinstance(raw_references, (list, tuple)):
        for raw_reference in raw_references[:30]:
            if isinstance(raw_reference, str):
                raw_reference = {"location": raw_reference}
            if not isinstance(raw_reference, dict):
                continue
            location = str(
                raw_reference.get("location")
                or raw_reference.get("path")
                or raw_reference.get("url")
                or ""
            ).strip()
            if not location:
                continue
            reference = {
                "source_type": str(
                    raw_reference.get("source_type") or raw_reference.get("type") or "file"
                ).strip()[:80]
                or "file",
                "location": location[:2000],
                "version": str(
                    raw_reference.get("version") or raw_reference.get("commit") or ""
                ).strip()[:240],
                "used_cells": _normalize_text_list(
                    raw_reference.get("used_cells"),
                    max_items=60,
                    max_chars=160,
                ),
                "summary": str(raw_reference.get("summary") or "").strip()[:1200],
            }
            references.append(reference)
    if mode == "referenced" and not references:
        raise ValueError("Referenced code provenance requires at least one reference")
    if mode == "self_written":
        references = []
    return {"mode": mode, "references": references}


def _staged_notebook_hash(*, version: int, cells: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        {"version": int(version), "cells": cells},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _execution_action_plan_hash(action: dict[str, Any]) -> str:
    """Hash the user-confirmed task contract, independent of later Tool Calls."""

    canonical = json.dumps(
        {
            "execution_mode": "tool_loop",
            **({"change_assessment": action["change_assessment"]} if action.get("change_assessment") else {}),
            **({"execution_intent": action["execution_intent"],
                "base_execution_run_id": action.get("base_execution_run_id"),
                "change_summary": action.get("change_summary", "")}
               if action.get("execution_intent") else {}),
            "output_layout_version": int(action.get("output_layout_version") or 0),
            "task_no": str(action.get("task_no") or "").strip(),
            "output_dir": str(action.get("output_dir") or "").strip(),
            "dependency_resolution_version": int(
                action.get("dependency_resolution_version") or 0
            ),
            "title": str(action.get("title") or "").strip(),
            "instruction": str(action.get("instruction") or "").strip(),
            "specialist_plan": _normalize_specialist_plan(
                action.get("specialist_plan")
            ),
            "planned_skills": _normalize_execution_action_skills(
                action.get("planned_skills")
            ),
            "code_provenance": _normalize_code_provenance(
                action.get("code_provenance")
            ),
            "inputs": _normalize_text_list(
                action.get("inputs"), max_items=50, max_chars=2000
            ),
            "input_refs": [
                dict(item)
                for item in list(action.get("input_refs") or [])[:100]
                if isinstance(item, dict)
            ],
            "dependencies": _normalize_text_list(
                action.get("dependencies"), max_items=50, max_chars=160
            ),
            "planned_output_refs": [
                dict(item)
                for item in list(action.get("planned_output_refs") or [])[:100]
                if isinstance(item, dict)
            ],
            "expected_outputs": _normalize_text_list(
                action.get("expected_outputs"), max_items=50, max_chars=2000
            ),
            "completion_criteria": _normalize_text_list(
                action.get("completion_criteria"), max_items=30, max_chars=2000
            ),
            "target_milestone_ids": _normalize_text_list(
                action.get("target_milestone_ids"), max_items=20, max_chars=160
            ),
            "risk_level": str(action.get("risk_level") or "standard")
            .strip()
            .lower(),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalize_execution_language(value: Any, *, default: str = "") -> str:
    language = str(value or default or "").strip().lower()
    if language == "py":
        language = "python"
    elif language == "rscript":
        language = "r"
    if language not in {"python", "r"}:
        raise ValueError("Execution language must be python or r")
    return language


def derive_execution_action_language(
    action: dict[str, Any],
    *,
    fallback_language: str = "python",
) -> str:
    """Resolve language from the staged notebook, never from Specialist identity."""

    staged_notebook = action.get("staged_notebook")
    if not isinstance(staged_notebook, dict):
        raise ValueError("Execution action requires staged_notebook")
    raw_cells = staged_notebook.get("cells")
    if not isinstance(raw_cells, list) or not raw_cells:
        raise ValueError("staged_notebook requires at least one executable cell")

    declared_languages: set[str] = set()
    notebook_language = str(staged_notebook.get("language") or "").strip()
    if notebook_language:
        declared_languages.add(_normalize_execution_language(notebook_language))
    for index, raw_cell in enumerate(raw_cells[:60], start=1):
        if not isinstance(raw_cell, dict):
            raise ValueError(f"staged_notebook cell {index} must be an object")
        raw_language = str(raw_cell.get("language") or "").strip()
        if raw_language:
            declared_languages.add(_normalize_execution_language(raw_language))

    if len(declared_languages) > 1:
        raise ValueError(
            "Mixed-language staged notebooks are not supported; split Python and R "
            "work into separate Execution Actions"
        )
    if declared_languages:
        return next(iter(declared_languages))
    return _normalize_execution_language(fallback_language, default="python")


def _normalize_staged_notebook(
    value: Any,
    *,
    default_language: str,
    project_path: str,
) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("staged_notebook must be an object")
    session_language = _normalize_execution_language(
        default_language,
        default="python",
    )
    try:
        version = int(value.get("version") or 1)
    except (TypeError, ValueError):
        raise ValueError("staged_notebook version must be a positive integer") from None
    if version <= 0:
        raise ValueError("staged_notebook version must be a positive integer")
    raw_cells = value.get("cells")
    if not isinstance(raw_cells, list) or not raw_cells:
        raise ValueError("staged_notebook requires at least one executable cell")
    cells: list[dict[str, Any]] = []
    seen_cell_ids: set[str] = set()
    for index, raw_cell in enumerate(raw_cells[:60], start=1):
        if not isinstance(raw_cell, dict):
            raise ValueError(f"staged_notebook cell {index} must be an object")
        purpose = str(
            raw_cell.get("purpose") or raw_cell.get("goal") or ""
        ).strip()
        code = _normalize_staged_code_paths(
            str(raw_cell.get("code") or "").rstrip(),
            project_path,
        )
        if not purpose:
            raise ValueError(f"staged_notebook cell {index} requires purpose")
        if not code.strip():
            raise ValueError(f"staged_notebook cell {index} requires code")
        cell_id = str(raw_cell.get("cell_id") or f"cell_{index:03d}").strip()[:160]
        if not cell_id or cell_id in seen_cell_ids:
            raise ValueError(f"staged_notebook cell {index} has an invalid or duplicate cell_id")
        seen_cell_ids.add(cell_id)
        language = _normalize_execution_language(
            raw_cell.get("language"),
            default=session_language,
        )
        if language != session_language:
            raise ValueError(
                f"staged_notebook cell {index} language {language} does not match "
                f"the Execution Session language {session_language}"
            )
        cells.append(
            {
                "cell_id": cell_id,
                "order": index,
                "title": str(raw_cell.get("title") or purpose).strip()[:240],
                "purpose": purpose[:1600],
                "language": language,
                "code": code,
                "expected_outputs": _normalize_text_list(
                    raw_cell.get("expected_outputs") or raw_cell.get("outputs"),
                    max_items=50,
                    max_chars=2000,
                ),
            }
        )
    notebook_hash = _staged_notebook_hash(version=version, cells=cells)
    return {
        "version": version,
        "hash": notebook_hash,
        "hash_algorithm": "sha256",
        "cells": cells,
    }


def _normalize_bounded_repair_policy(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("bounded_repair_policy must be an object")
    enabled = bool(value.get("enabled", True))
    default_allowed = ["syntax", "path", "package_call", "data_format"]
    requested_allowed = _normalize_text_list(
        value.get("allowed_changes") or default_allowed,
        max_items=20,
        max_chars=120,
    )
    allowed = [item for item in requested_allowed if item in default_allowed]
    required_reconfirmation = [
        "analysis_goal",
        "inputs",
        "primary_method",
        "expected_outputs",
        "risk_level",
    ]
    requested_reconfirmation = _normalize_text_list(
        value.get("requires_reconfirmation"),
        max_items=20,
        max_chars=120,
    )
    for field_name in requested_reconfirmation:
        if field_name not in required_reconfirmation:
            required_reconfirmation.append(field_name)
    return {
        "enabled": enabled,
        "allowed_changes": allowed if enabled else [],
        "requires_reconfirmation": required_reconfirmation,
    }


def _merge_kernel_metadata(existing: Any, updates: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(existing or {}) if isinstance(existing, dict) else {}
    if not isinstance(updates, dict):
        return merged
    for key, value in updates.items():
        if value in (None, ""):
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def _ensure_execution_session_files(project_path: str, session: dict[str, Any]) -> None:
    session_id = str((session or {}).get("session_id") or "").strip()
    if not session_id:
        return
    execution_session_dir_path(project_path, session_id)
    execution_session_checkpoints_dir_path(project_path, session_id)
    steps_path = execution_session_steps_path(project_path, session_id)
    if not os.path.exists(steps_path):
        _write_json_atomic(steps_path, [])
    kernel_state_path = execution_session_kernel_state_path(project_path, session_id)
    if not os.path.exists(kernel_state_path):
        _write_json_atomic(
            kernel_state_path,
            _default_kernel_state(language=str(session.get("language") or "python")),
        )


def _next_counter(existing: list[dict[str, Any]]) -> int:
    max_value = 0
    for row in existing:
        try:
            max_value = max(max_value, int(row.get("counter") or 0))
        except Exception:
            continue
    return max_value + 1


def _build_session_id(worker_id: int) -> str:
    safe_worker_id = max(0, int(worker_id or 0))
    return f"exec_{safe_worker_id}_{uuid.uuid4().hex[:8]}"


def _is_pid_alive_in_container(container: Any, pid: int) -> bool:
    """Check if a process PID is actually running inside a Docker container."""
    if not container or not pid:
        return False
    try:
        result = container.exec_run(f"kill -0 {pid}", demux=False)
        return result.exit_code == 0
    except Exception:
        return False


def list_execution_sessions(project_path: str) -> list[dict[str, Any]]:
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        from backend.services.mapcore.views import session_list
        return session_list(bound)
    migrate_execution_sessions_once(project_path)
    sessions_root = execution_sessions_dir_path(project_path)
    if not sessions_root:
        return []
    sessions_dir = Path(sessions_root)
    if not sessions_dir.exists():
        return []
    rows: list[dict[str, Any]] = []
    for child in sessions_dir.iterdir():
        if not child.is_dir():
            continue
        session_file = child / "session.json"
        if not session_file.exists():
            continue
        payload = _read_json(str(session_file), None)
        if isinstance(payload, dict):
            rows.append(_normalize_execution_session_actions(payload))
    rows.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return rows


def specialist_execution_runtime_activity(
    project_path: str,
    specialist_instance_id: str,
    *,
    heartbeat_stale_ms: int = 120_000,
) -> dict[str, Any]:
    """Summarize live/recent Execution Session activity for idle reaping.

    Only slots owned by this backend process and a fresh ``running`` kernel
    heartbeat count as active. Old persisted ``running`` flags cannot keep an
    abandoned Docker container alive forever after a backend restart.
    """
    target = str(specialist_instance_id or "").strip()
    latest_at = ""
    active_session_ids: list[str] = []
    session_count = 0
    now_ms = int(time.time() * 1000)
    for session in list_execution_sessions(project_path):
        if str(session.get("specialist_instance_id") or "").strip() != target:
            continue
        session_count += 1
        session_id = str(session.get("session_id") or "").strip()
        candidates = [
            str(session.get(key) or "").strip()
            for key in ("last_activity_at", "updated_at", "created_at")
        ]
        candidates.extend(
            str(action.get(key) or "").strip()
            for action in list(session.get("actions") or [])
            if isinstance(action, dict)
            for key in ("updated_at", "completed_at", "created_at")
        )
        for candidate in candidates:
            if candidate > latest_at:
                latest_at = candidate

        live_slot = any(
            str(slot.get("runtime_owner_id") or "").strip() == _RUNTIME_OWNER_ID
            and str(slot.get("status") or "").strip().lower()
            in _RUNTIME_SLOT_ACTIVE_STATUSES
            for slot in _normalize_runtime_slots(session.get("runtime_slots"))
        )
        heartbeat = _read_json(
            os.path.join(
                execution_session_dir_path(project_path, session_id),
                "runtime",
                "heartbeat.json",
            ),
            {},
        ) if session_id else {}
        try:
            heartbeat_updated_at = int((heartbeat or {}).get("updated_at") or 0)
        except (TypeError, ValueError):
            heartbeat_updated_at = 0
        heartbeat_running = bool(
            str((heartbeat or {}).get("status") or "").strip().lower() == "running"
            and heartbeat_updated_at > 0
            and now_ms - heartbeat_updated_at <= max(10_000, int(heartbeat_stale_ms))
        )
        if (live_slot or heartbeat_running) and session_id:
            active_session_ids.append(session_id)
    return {
        "active": bool(active_session_ids),
        "active_session_ids": active_session_ids,
        "has_execution_session": session_count > 0,
        "session_count": session_count,
        "last_activity_at": latest_at or None,
    }


def get_execution_session(project_path: str, session_id: str) -> dict[str, Any] | None:
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        return bound.tasks().session_view(session_id)
    migrate_execution_sessions_once(project_path)
    payload = _read_json(execution_session_file_path(project_path, session_id), None)
    if not isinstance(payload, dict):
        return None
    payload = _normalize_execution_session_actions(payload)
    _ensure_execution_session_files(project_path, payload)
    return payload


def get_latest_worker_execution_session(
    project_path: str,
    worker_id: int,
    *,
    language: str | None = None,
    specialist_instance_id: str | None = None,
    session_protocol: str | None = None,
) -> dict[str, Any] | None:
    safe_worker_id = max(0, int(worker_id or 0))
    if safe_worker_id <= 0:
        return None
    target_language = str(language or "").strip().lower()
    target_specialist_instance_id = str(specialist_instance_id or "").strip()
    target_protocol = (
        _normalize_requested_session_protocol(session_protocol)
        if str(session_protocol or "").strip()
        else ""
    )
    for row in list_execution_sessions(project_path):
        try:
            if int(row.get("worker_id") or 0) != safe_worker_id:
                continue
        except Exception:
            continue
        row_instance_id = str(row.get("specialist_instance_id") or "").strip()
        if target_specialist_instance_id:
            if row_instance_id != target_specialist_instance_id:
                continue
        elif row_instance_id:
            # A legacy Worker query must not accidentally resume one of the
            # project Specialist instance sessions that shares its worker_id.
            continue
        row_language = str(row.get("language") or "").strip().lower()
        if target_language and row_language and row_language != target_language:
            continue
        if target_protocol and _infer_execution_session_protocol(row) != target_protocol:
            continue
        return row
    return None


def list_execution_session_steps(project_path: str, session_id: str) -> list[dict[str, Any]]:
    rows = _read_json(execution_session_steps_path(project_path, session_id), [])
    return rows if isinstance(rows, list) else []


def get_execution_session_kernel_state(project_path: str, session_id: str) -> dict[str, Any]:
    payload = _read_json(execution_session_kernel_state_path(project_path, session_id), {})
    if not isinstance(payload, dict):
        payload = {}
    defaults = _default_kernel_state(language=str(payload.get("language") or "python"))
    merged = {**defaults, **payload}
    if merged != payload:
        _write_json_atomic(execution_session_kernel_state_path(project_path, session_id), merged)
    return merged


def list_execution_session_checkpoints(project_path: str, session_id: str) -> list[dict[str, Any]]:
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    rows = kernel_state.get("checkpoints")
    return rows if isinstance(rows, list) else []


def _execution_action_checkpoint_binding(
    session: dict[str, Any] | None,
) -> tuple[str, str]:
    action = (
        session.get("current_action")
        if isinstance(session, dict) and isinstance(session.get("current_action"), dict)
        else {}
    )
    action_id = str(action.get("action_id") or "").strip()
    notebook_hash = str(
        action.get("confirmed_notebook_hash") or action.get("notebook_hash") or ""
    ).strip()
    return action_id, notebook_hash


def get_latest_execution_session_checkpoint(
    project_path: str,
    session_id: str,
    *,
    action_id: str | None = None,
    notebook_hash: str | None = None,
) -> dict[str, Any] | None:
    rows = list_execution_session_checkpoints(project_path, session_id)
    if not rows:
        return None
    session = get_execution_session(project_path, session_id)
    current_action_id, current_notebook_hash = _execution_action_checkpoint_binding(
        session
    )
    expected_action_id = str(action_id or current_action_id or "").strip()
    expected_notebook_hash = str(
        notebook_hash if notebook_hash is not None else current_notebook_hash
    ).strip()
    for candidate in reversed(rows):
        if not isinstance(candidate, dict):
            continue
        if expected_action_id and str(candidate.get("action_id") or "").strip() != expected_action_id:
            continue
        if expected_notebook_hash and str(candidate.get("notebook_hash") or "").strip() != expected_notebook_hash:
            continue
        return candidate
    return None


def _clear_execution_action_recovery_state(
    project_path: str,
    session_id: str,
) -> None:
    """Drop resume/checkpoint state that belongs to the preceding action."""

    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    metadata = (
        dict(kernel_state.get("metadata") or {})
        if isinstance(kernel_state.get("metadata"), dict)
        else {}
    )
    action_scoped_keys = {
        "planned_steps",
        "plan_execution_mode",
        "confirmed_notebook_hash",
        "confirmed_notebook_frozen",
        "confirmed_staged_notebook_hash",
        "confirmed_action_id",
        "confirmed_action_version",
        "active_planned_step_index",
        "active_planned_step_title",
        "last_completed_planned_step_index",
        "last_completed_planned_step_title",
        "last_failed_planned_step_index",
        "last_failed_planned_step_title",
        "resume_recommended_step_index",
        "resume_recommended_step_title",
        "last_restored_checkpoint_path",
        "last_restored_object_name",
        "last_dispatch_step_index",
        "last_dispatch_step_title",
        "last_dispatch_status",
        "last_task_id",
        "last_output_files",
        "last_code_filename",
    }
    for key in action_scoped_keys:
        metadata.pop(key, None)
    kernel_state["metadata"] = metadata
    kernel_state["checkpoints"] = []
    kernel_state["updated_at"] = _utc_now()
    _write_json_atomic(
        execution_session_kernel_state_path(project_path, session_id),
        kernel_state,
    )


def _mark_active_step_interrupted(
    project_path: str,
    session: dict[str, Any],
    *,
    status: str,
    reason: str = "",
) -> None:
    session_id = str(session.get("session_id") or "").strip()
    current_step_id = str(session.get("current_step_id") or "").strip()
    if not session_id or not current_step_id:
        return
    rows = list_execution_session_steps(project_path, session_id)
    updated = False
    for row in rows:
        if str(row.get("step_id") or "").strip() != current_step_id:
            continue
        if str(row.get("status") or "").strip().lower() != "running":
            break
        now = _utc_now()
        row["status"] = str(status or "").strip() or "interrupted"
        row["finished_at"] = now
        if reason:
            row["error"] = str(reason)
            if not str(row.get("summary") or "").strip():
                row["summary"] = str(reason)
        updated = True
        break
    if updated:
        _write_json_atomic(execution_session_steps_path(project_path, session_id), rows)


def create_or_resume_execution_session(
    project_path: str,
    *,
    worker_id: int,
    worker_type: str,
    language: str = "python",
    task_id: str | None = None,
    container_id: str | None = None,
    container: Any = None,
    metadata: dict[str, Any] | None = None,
    allow_resume: bool = True,
    specialist_instance_id: str | None = None,
    preferred_session_id: str | None = None,
    session_protocol: str = LEGACY_TASK_SESSION_PROTOCOL,
) -> dict[str, Any]:
    safe_worker_id = max(0, int(worker_id or 0))
    lang = str(language or "python").strip().lower() or "python"
    clean_specialist_instance_id = str(specialist_instance_id or "").strip() or None
    clean_preferred_session_id = str(preferred_session_id or "").strip() or None
    requested_protocol = _normalize_requested_session_protocol(session_protocol)
    if clean_preferred_session_id and not _SAFE_SESSION_ID.fullmatch(
        clean_preferred_session_id
    ):
        raise ValueError("preferred_session_id is invalid")
    if clean_preferred_session_id and not allow_resume:
        raise ValueError("preferred_session_id requires allow_resume")
    if allow_resume:
        existing = (
            get_execution_session(project_path, clean_preferred_session_id)
            if clean_preferred_session_id
            else get_latest_worker_execution_session(
                project_path,
                safe_worker_id,
                language=lang,
                specialist_instance_id=clean_specialist_instance_id,
                session_protocol=requested_protocol,
            )
        )
        if clean_preferred_session_id:
            if existing is None:
                raise ValueError(
                    f"Preferred execution session not found: {clean_preferred_session_id}"
                )
            if int(existing.get("worker_id") or 0) != safe_worker_id:
                raise ValueError("Preferred execution session belongs to another Worker")
            existing_instance_id = str(
                existing.get("specialist_instance_id") or ""
            ).strip()
            if existing_instance_id != str(clean_specialist_instance_id or ""):
                raise ValueError(
                    "Preferred execution session belongs to another Specialist instance"
                )
            existing_language = str(existing.get("language") or "").strip().lower()
            if existing_language and existing_language != lang:
                raise ValueError("Preferred execution session language does not match")
            existing_task_id = str(existing.get("task_id") or "").strip()
            clean_task_id = str(task_id or "").strip()
            if existing_task_id and clean_task_id and existing_task_id != clean_task_id:
                raise ValueError("Preferred execution session belongs to another task")
            if str(existing.get("status") or "").lower() in {"terminated", "deleted"}:
                raise ValueError("Preferred execution session is not resumable")
            existing_protocol = _infer_execution_session_protocol(existing)
            if existing_protocol != requested_protocol:
                raise ValueError(
                    "Preferred execution session belongs to another execution protocol"
                )
        if existing and str(existing.get("status") or "").lower() not in {"terminated", "deleted"}:
            updated = dict(existing)
            existing_status = str(updated.get("status") or "").strip().lower()
            now = _utc_now()
            kernel_state_path = execution_session_kernel_state_path(project_path, str(updated.get("session_id") or ""))
            kernel_state = get_execution_session_kernel_state(project_path, str(updated.get("session_id") or ""))
            kernel_metadata = (
                dict(kernel_state.get("metadata") or {})
                if isinstance(kernel_state.get("metadata"), dict)
                else {}
            )
            raw_pid = kernel_metadata.get("server_pid")
            try:
                raw_pid_int = int(raw_pid) if raw_pid is not None else None
            except (ValueError, TypeError):
                raw_pid_int = None
            has_runtime_server = bool(raw_pid_int) and _is_pid_alive_in_container(
                container, raw_pid_int
            )
            current_step_id = str(updated.get("current_step_id") or "").strip()
            has_live_running_step = False
            if current_step_id:
                for row in list_execution_session_steps(project_path, str(updated.get("session_id") or "")):
                    if str(row.get("step_id") or "").strip() != current_step_id:
                        continue
                    has_live_running_step = str(row.get("status") or "").strip().lower() == "running"
                    break
            # Older session-mode runs and failed runs can leave behind stale
            # "running" state. If a persistent runtime server is registered, do
            # not clobber it here; otherwise normalize the session back to idle.
            should_reset_running = existing_status == "running" and (
                not has_runtime_server or not current_step_id or not has_live_running_step
            )
            if existing_status in {"error", "interrupted"} and has_runtime_server:
                updated["status"] = "idle"
                updated["current_step_id"] = None
                kernel_state["status"] = "ready"
            elif existing_status in {"error", "interrupted"} or should_reset_running:
                _mark_active_step_interrupted(
                    project_path,
                    updated,
                    status="interrupted",
                    reason=f"session resumed after stale state: {existing_status or 'unknown'}",
                )
                updated["status"] = "idle"
                updated["current_step_id"] = None
                updated["last_error"] = ""
                kernel_state["loaded_objects"] = []
                kernel_state["status"] = "idle"
            if str(updated.get("current_step_id") or "").strip() and updated["status"] != "running":
                updated["current_step_id"] = None
            if updated["status"] != "running":
                kernel_metadata.pop("active_planned_step_index", None)
                kernel_metadata.pop("active_planned_step_title", None)
            try:
                kernel_state["metadata"] = kernel_metadata
                kernel_state["updated_at"] = now
                _write_json_atomic(kernel_state_path, kernel_state)
            except Exception as exc:
                log_warning("[ExecutionSession] Failed to normalize resumed kernel state:", exc)
            updated["updated_at"] = now
            updated["last_activity_at"] = now
            if task_id:
                updated["task_id"] = str(task_id)
            if container_id:
                updated["container_id"] = str(container_id)
            if metadata:
                safe_metadata = _compact_metadata(metadata)
                merged = dict(updated.get("metadata") or {})
                merged.update(safe_metadata)
                updated["metadata"] = merged
                kernel_metadata = _merge_kernel_metadata(kernel_metadata, safe_metadata)
                kernel_state["metadata"] = kernel_metadata
                _write_json_atomic(kernel_state_path, kernel_state)
            _ensure_execution_session_files(project_path, updated)
            _write_json_atomic(
                execution_session_file_path(project_path, str(updated.get("session_id") or "")),
                updated,
            )
            _observe_session_safely(
                "execution.session.resumed",
                project_path,
                updated,
            )
            return updated

    session_id = _build_session_id(safe_worker_id)
    now = _utc_now()
    payload: dict[str, Any] = {
        "session_id": session_id,
        "worker_id": safe_worker_id,
        "specialist_instance_id": clean_specialist_instance_id,
        "worker_type": str(worker_type or "").strip(),
        "language": lang,
        "project_path": str(project_path or "").strip(),
        "task_id": str(task_id or "").strip() or None,
        "container_id": str(container_id or "").strip() or None,
        "kernel_id": None,
        "status": "idle",
        "current_step_id": None,
        "step_counter": 0,
        "checkpoint_counter": 0,
        "created_at": now,
        "updated_at": now,
        "last_activity_at": now,
        "last_error": "",
        "actions": [],
        "active_action_ids": [],
        "selected_action_id": None,
        "runtime_slots": [],
        "runtime_slot_capacity": _runtime_slot_capacity(),
        "schema_version": EXECUTION_SESSION_SCHEMA_VERSION,
        "session_protocol": requested_protocol,
        "metadata": _compact_metadata(metadata),
    }
    execution_session_dir_path(project_path, session_id)
    execution_session_checkpoints_dir_path(project_path, session_id)
    _write_json_atomic(execution_session_file_path(project_path, session_id), payload)
    _write_json_atomic(execution_session_steps_path(project_path, session_id), [])
    kernel_state = _default_kernel_state(language=lang)
    if metadata:
        safe_metadata = _compact_metadata(metadata)
        if safe_metadata:
            kernel_state["metadata"] = safe_metadata
    kernel_state["updated_at"] = now
    _write_json_atomic(execution_session_kernel_state_path(project_path, session_id), kernel_state)
    _observe_session_safely("execution.session.created", project_path, payload)
    return payload


@task_bundles.serialize_write
def propose_execution_action(
    project_path: str,
    *,
    worker_id: int,
    worker_type: str,
    specialist_instance_id: str,
    action: dict[str, Any],
    language: str | None = None,
    preferred_session_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    submission_id: str = "",
) -> dict[str, Any]:
    """Validate a task contract and bind it to its Execution Session."""
    # A transport retry must not allocate another task number or output folder.
    # This ledger is committed in the same Session write as the plan, and stays
    # server-owned when portable task files are edited or deleted.
    submission_hash = task_bundles.plan_hash(action) if submission_id else ""
    if submission_id:
        if action.get("replacement_of"):
            raise ValueError("Plan submission cannot replace an existing task")
        for existing in list_execution_sessions(project_path):
            if (existing.get("specialist_instance_id") != specialist_instance_id
                    or int(existing.get("worker_id") or 0) != int(worker_id)):
                continue
            receipt = (existing.get("plan_submissions") or {}).get(submission_id)
            if not receipt:
                continue
            if receipt.get("plan_hash") != submission_hash:
                raise ValueError("This chat turn already submitted a different plan; modify the saved plan or request a new task in another turn")
            saved = _get_execution_action_from_session(existing, receipt["action_id"])
            state = task_bundles.read_task(project_path, receipt["action_id"], refresh=False)
            if not saved or state.get("deleted") or state.get("merged_into_action_id"):
                raise ValueError("The submitted task was deleted or merged; it will not be recreated by retrying")
            return {**existing, "current_action": saved}
    title = str(action.get("title") or "").strip()
    instruction = str(action.get("instruction") or "").strip()
    # Verbatim originating user request; truncated to a bounded contract size.
    source_request = str(action.get("source_request") or "").strip()[:8000]
    if not title or not instruction:
        raise ValueError("Execution action requires title and instruction")
    risk_level = str(action.get("risk_level") or "standard").strip().lower()
    if risk_level not in {"readonly", "standard", "mutating", "high"}:
        risk_level = "standard"
    raw_target_milestone_ids = action.get("target_milestone_ids")
    if raw_target_milestone_ids is None:
        raw_target_milestone_ids = []
    if not isinstance(raw_target_milestone_ids, list):
        raise ValueError("target_milestone_ids must be an array")
    target_milestone_ids: list[str] = []
    for raw_milestone_id in raw_target_milestone_ids[:20]:
        milestone_id = str(raw_milestone_id or "").strip()
        if not milestone_id:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", milestone_id):
            raise ValueError(f"Invalid target milestone ID: {milestone_id[:80]}")
        if milestone_id not in target_milestone_ids:
            target_milestone_ids.append(milestone_id)
    raw_invalid_target_ids = action.get("invalid_target_milestone_ids")
    if not isinstance(raw_invalid_target_ids, list):
        raw_invalid_target_ids = (
            [raw_invalid_target_ids] if raw_invalid_target_ids is not None else []
        )
    invalid_target_milestone_ids = [
        str(item or "").strip()[:160]
        for item in raw_invalid_target_ids[:20]
        if str(item or "").strip()
    ]
    raw_target_milestone_snapshots = action.get("target_milestone_snapshots")
    if not isinstance(raw_target_milestone_snapshots, list):
        raw_target_milestone_snapshots = []
    target_milestone_snapshots: list[dict[str, str]] = []
    for raw_snapshot in raw_target_milestone_snapshots[:20]:
        if not isinstance(raw_snapshot, dict):
            continue
        milestone_id = str(
            raw_snapshot.get("milestone_id") or raw_snapshot.get("id") or ""
        ).strip()
        if milestone_id not in target_milestone_ids:
            continue
        if any(
            item.get("milestone_id") == milestone_id
            for item in target_milestone_snapshots
        ):
            continue
        target_milestone_snapshots.append(
            {
                "milestone_id": milestone_id,
                "title": str(raw_snapshot.get("title") or "").strip()[:500],
            }
        )
    raw_target_map_version = action.get("target_project_map_version")
    target_project_map_version: int | None = None
    if raw_target_map_version is not None:
        try:
            target_project_map_version = int(raw_target_map_version)
        except (TypeError, ValueError):
            raise ValueError("target_project_map_version must be an integer") from None
        if target_project_map_version < 0:
            raise ValueError("target_project_map_version must be non-negative")
    specialist_plan = _normalize_specialist_plan(action.get("specialist_plan"))
    if not specialist_plan:
        raise ValueError("Execution action requires non-empty specialist_plan")
    planned_skills = _normalize_execution_action_skills(action.get("planned_skills"))
    raw_code_provenance = action.get("code_provenance")
    if not isinstance(raw_code_provenance, dict):
        raise ValueError("Execution action requires code_provenance")
    provenance_mode = str(raw_code_provenance.get("mode") or "").strip().lower()
    if provenance_mode not in {"self_written", "referenced"}:
        raise ValueError(
            "Execution action code_provenance.mode must be self_written or referenced"
        )
    code_provenance = _normalize_code_provenance(raw_code_provenance)
    requested_mode = str(action.get("execution_mode") or "").strip().lower()
    execution_mode = (
        "tool_loop"
        if requested_mode == "tool_loop"
        else "frozen_notebook"
    )
    staged_notebook: dict[str, Any] | None = None
    if execution_mode == "frozen_notebook":
        action_language = derive_execution_action_language(
            action,
            fallback_language=str(language or "python"),
        )
        staged_notebook = _normalize_staged_notebook(
            action.get("staged_notebook"),
            default_language=action_language,
            project_path=project_path,
        )
        if not staged_notebook:
            raise ValueError("Execution action requires staged_notebook")
    else:
        action_language = "tool"
    if staged_notebook and code_provenance.get("mode") == "referenced":
        staged_cell_ids = {
            str(cell.get("cell_id") or "").strip()
            for cell in list(staged_notebook.get("cells") or [])
            if isinstance(cell, dict) and str(cell.get("cell_id") or "").strip()
        }
        for reference in list(code_provenance.get("references") or []):
            used_cells = set(reference.get("used_cells") or [])
            if not used_cells:
                raise ValueError("Referenced code provenance must identify used_cells")
            unknown_cells = sorted(used_cells.difference(staged_cell_ids))
            if unknown_cells:
                raise ValueError(
                    "Referenced code provenance names unknown staged cells: "
                    + ", ".join(unknown_cells)
                )
    bounded_repair_policy = (
        _normalize_bounded_repair_policy(
            action.get("bounded_repair_policy")
            if action.get("bounded_repair_policy") is not None
            else {"enabled": True}
        )
        if execution_mode == "frozen_notebook"
        else None
    )

    # The complete proposal is validated before a Session is created or resumed.
    # This prevents malformed model output from leaving an idle "ghost" Session.
    session = create_or_resume_execution_session(
        project_path,
        worker_id=worker_id,
        worker_type=worker_type,
        language=action_language,
        specialist_instance_id=specialist_instance_id,
        preferred_session_id=preferred_session_id,
        allow_resume=True,
        metadata=metadata,
        session_protocol=EXECUTION_ACTION_SESSION_PROTOCOL,
    )
    action_id = f"act_{uuid.uuid4().hex[:16]}"
    now = _utc_now()
    next_version = 1
    replacement_of: dict[str, Any] | None = None
    revision_of: dict[str, Any] | None = None
    revision_target: dict[str, Any] | None = None
    raw_replacement = action.get("replacement_of")
    if raw_replacement is not None:
        if not isinstance(raw_replacement, dict):
            raise ValueError("replacement_of must be an object")
        replacement_action_id = str(
            raw_replacement.get("action_id") or ""
        ).strip()
        replacement_task_no = str(
            raw_replacement.get("task_no") or ""
        ).strip().upper()
        try:
            replacement_version = int(
                raw_replacement.get("expected_action_version") or 0
            )
        except (TypeError, ValueError):
            replacement_version = 0
        if not replacement_action_id or not replacement_task_no or replacement_version <= 0:
            raise ValueError(
                "replacement_of requires exact action_id, task_no and expected_action_version"
            )
        replacement_target = _get_execution_action_from_session(
            session,
            replacement_action_id,
        )
        if not isinstance(replacement_target, dict):
            raise ValueError("The replacement target action does not exist in this Session")
        if task_bundles.read_task(project_path, replacement_action_id, refresh=False).get("deleted"):
            raise ValueError("Restore the deleted task before revising or continuing it")
        replacement_state = task_bundles.read_task(project_path, replacement_action_id, refresh=False)
        if replacement_state.get('merged_into_action_id'):
            raise ValueError(f"Task merged into {replacement_state['merged_into_action_id']}; use the main task")
        from backend.services.files.file_change_service import assert_no_change_in_progress
        if replacement_state.get('root_dir'):
            assert_no_change_in_progress(project_path, [replacement_state['root_dir']])
        actual_task_no = str(replacement_target.get("task_no") or "").strip().upper()
        actual_version = max(1, int(replacement_target.get("version") or 1))
        actual_status = str(replacement_target.get("status") or "").strip().lower()
        if actual_task_no != replacement_task_no:
            raise ValueError("The replacement task number does not match the target action")
        if actual_version != replacement_version:
            raise ValueError(
                "Replacement action version conflict: "
                f"expected {replacement_version}, current {actual_version}"
            )
        if actual_status == "awaiting_confirmation":
            # A proposal that has not been confirmed has no Runtime side effects.
            # Revise the same canonical card in place so the user sees T009 v2,
            # while the prior proposal remains auditable in Observer events.
            revision_target = dict(replacement_target)
            action_id = replacement_action_id
            next_version = actual_version + 1
            revision_of = {
                "action_id": replacement_action_id,
                "task_no": actual_task_no,
                "version": actual_version,
                "action_hash": str(
                    replacement_target.get("action_hash")
                    or replacement_target.get("notebook_hash")
                    or ""
                ).strip()
                or None,
                "updated_at": str(replacement_target.get("updated_at") or "").strip()
                or None,
            }
        elif actual_status not in _TERMINAL_ACTION_STATUSES:
            raise ValueError(
                "Only an awaiting-confirmation or terminal action can be revised or replaced"
            )
        else:
            replacement_of = {
                "action_id": replacement_action_id,
                "task_no": actual_task_no,
                "expected_action_version": actual_version,
                "status": actual_status,
                "output_dir": str(replacement_target.get("output_dir") or "").strip(),
                "attempt_no": max(1, int(replacement_target.get("attempt_no") or 1)),
            }
            if execution_mode == "tool_loop":
                # A rerun is another execution of the same logical card.
                task_bundles.ensure_task(project_path, session, replacement_target)
                task_bundles.sync_execution(project_path, session, replacement_target)
                revision_target = dict(replacement_target)
                action_id = replacement_action_id
                next_version = actual_version + 1
                replacement_of = None
    # Run lineage is a confirmed part of the new contract, never an append to a
    # terminal run. Validate against server-owned receipts, not portable run.json.
    intent = str(action.get("execution_intent") or ("resume" if action.get("resume_from_execution_run_id") else "rerun")).strip()
    if intent not in {"rerun", "resume", "revise"}:
        raise ValueError("execution_intent must be rerun, resume or revise")
    base_run_id = str(action.get("base_execution_run_id") or action.get("resume_from_execution_run_id") or "").strip()
    base_run = None
    change_summary = str(action.get("change_summary") or "").strip()[:8000]
    if intent in {"resume", "revise"}:
        if execution_mode != "tool_loop" or not revision_target:
            raise ValueError("Resume/revise requires an exact existing Tool Call task replacement")
        base_run_id = base_run_id or str(
            revision_target.get("base_execution_run_id") if revision_target.get("status") == "awaiting_confirmation"
            else revision_target.get("execution_run_id") or ""
        )
        if not base_run_id:
            base_run_id = str(task_bundles.read_task(project_path, action_id, refresh=False).get("latest_execution_run_id") or "")
        if not base_run_id:
            raise ValueError("No prior execution exists to reuse")
        base_run = task_bundles.history(project_path, action_id, base_run_id)
        if base_run.get("status") not in _TERMINAL_ACTION_STATUSES:
            raise ValueError("The source execution must be terminal before reuse")
        if intent == "revise" and base_run.get("status") != "completed":
            raise ValueError("Incremental revision requires a completed source; use resume for unfinished work")
        if intent == "revise" and not change_summary:
            raise ValueError("Incremental revision requires change_summary describing the requested changes")
        if not task_bundles.safe_path(project_path, base_run["output_dir"]).is_dir():
            raise ValueError("Prior outputs are missing; restore the source folder before reuse")
    elif base_run_id:
        raise ValueError("A base execution requires resume or revise intent")
    if revision_target is not None:
        output_layout = {
            "layout_version": int(revision_target.get("output_layout_version") or 1),
            "task_no": str(revision_target.get("task_no") or "").strip(),
            "output_dir": str(revision_target.get("task_root_dir") or revision_target.get("output_dir") or "").strip(),
        }
    else:
        output_layout = allocate_task_output_layout(
            project_path,
            title=title,
            preferred_task_no=(replacement_of or {}).get("task_no") or "",
        )
    task_no = str(output_layout.get("task_no") or "").strip()
    output_dir = str(output_layout.get("output_dir") or "").strip()
    task_root_dir = ""
    execution_run_id = ""
    attempt_no = int((replacement_of or {}).get("attempt_no") or 0) + 1
    if execution_mode == "tool_loop":
        task_root_dir = output_dir
        output_layout["layout_version"] = 2
        previous_attempt = int((revision_target or {}).get("attempt_no") or 1)
        is_pending_revision = bool(revision_target and revision_target.get("status") == "awaiting_confirmation")
        if revision_target and not is_pending_revision:
            previous_attempt = max(previous_attempt, int(task_bundles.read_task(project_path, action_id, refresh=False).get('attempt_counter') or 0))
        attempt_no = previous_attempt if is_pending_revision else (previous_attempt + 1 if revision_target else 1)
        output_dir = (str(revision_target.get("output_dir") or "") if is_pending_revision else "") or f"{task_root_dir}/runs/{attempt_no:03d}"
        execution_run_id = (
            str(revision_target.get("execution_run_id") or "") if is_pending_revision else ""
        ) or f"exe_{uuid.uuid4().hex[:20]}"
    runtime_output_dir = (
        task_staging_output_dir(action_id)
        if replacement_of
        else (
            str(revision_target.get("runtime_output_dir") or output_dir).strip()
            if revision_target is not None
            else output_dir
        )
    )
    if execution_mode == "tool_loop":
        runtime_output_dir = output_dir
    normalized_inputs = [
        str(item).strip()
        for item in list(action.get("inputs") or [])[:50]
        if str(item).strip()
    ]
    declared_inputs = list(normalized_inputs)
    if base_run and base_run["output_dir"] not in normalized_inputs:
        if len(normalized_inputs) >= 50:
            raise ValueError("Too many inputs to include the previous deliverable")
        normalized_inputs.insert(0, base_run["output_dir"])
    expected_values = action.get("expected_outputs")
    if task_root_dir:
        old_dir = str((revision_target or {}).get("output_dir") or "")
        expected_values = [
            str(item)[len(old_dir) + 1:] if old_dir and str(item).startswith(old_dir + "/")
            else (str(item)[len(task_root_dir) + 1:] if str(item).startswith(task_root_dir + "/") else item)
            for item in list(expected_values or [])
        ]
    normalized_expected_outputs = normalize_expected_outputs(
        expected_values,
        action_id=action_id,
        output_dir=output_dir,
    )
    if intent == "revise" and f"{output_dir}/change_summary.md" not in normalized_expected_outputs:
        normalized_expected_outputs.append(f"{output_dir}/change_summary.md")
    planned_output_refs = build_output_refs(
        project_path,
        action_id=action_id,
        output_dir=output_dir,
        paths=normalized_expected_outputs,
        availability="planned",
        allow_action_basename=True,
        execution_run_id=execution_run_id,
    )
    dependency_projection = resolve_action_dependencies(
        project_path,
        action_id=action_id,
        inputs=normalized_inputs,
    )
    if base_run:
        # The same card's older run is provenance, not a graph self-dependency.
        base_ref = build_output_refs(project_path, action_id=action_id,
            output_dir=base_run["output_dir"], paths=[base_run["output_dir"]],
            availability="produced", execution_run_id=base_run_id)[0]
        base_ref.update(input=base_run["output_dir"], kind="prior_run", availability="available")
        dependency_projection["input_refs"] = [
            base_ref if ref.get("input") == base_run["output_dir"] else ref
            for ref in dependency_projection["input_refs"]
        ]
    current_action = {
        "action_id": action_id,
        "version": next_version,
        "status": "awaiting_confirmation",
        "execution_status": "pending",
        "result_status": "not_reviewed",
        "title": title,
        "instruction": instruction,
        "source_request": source_request or None,
        "execution_mode": execution_mode,
        "output_layout_version": int(output_layout.get("layout_version") or 1),
        "task_no": task_no,
        "output_dir": output_dir,
        "task_root_dir": task_root_dir or None,
        "execution_run_id": execution_run_id or None,
        "plan_version": next_version,
        **({"execution_intent": intent, "base_execution_run_id": base_run_id or None,
            "change_summary": change_summary} if intent != "rerun" or action.get("execution_intent") else {}),
        **({"change_assessment": action["change_assessment"]} if isinstance(action.get("change_assessment"), dict) else {}),
        "resume_from_execution_run_id": base_run_id if intent == "resume" else None,
        "runtime_output_dir": runtime_output_dir,
        "attempt_no": attempt_no if execution_mode == "tool_loop" else (
            max(1, int(revision_target.get("attempt_no") or 1))
            if revision_target is not None
            else int((replacement_of or {}).get("attempt_no") or 0) + 1
        ),
        "replaces_action_id": (
            str((replacement_of or {}).get("action_id") or "").strip() or None
        ),
        "replacement_of": replacement_of,
        "revision_of": revision_of,
        "dependency_resolution_version": 1,
        "language": action_language,
        "inputs": normalized_inputs,
        "declared_inputs": declared_inputs,
        "input_refs": list(dependency_projection.get("input_refs") or []),
        "dependencies": list(dependency_projection.get("dependencies") or []),
        "unmet_dependencies": list(
            dependency_projection.get("unmet_dependencies") or []
        ),
        "dependency_status": str(
            dependency_projection.get("dependency_status") or "ready"
        ),
        "expected_outputs": normalized_expected_outputs,
        "planned_output_refs": planned_output_refs,
        "actual_output_refs": [],
        "completion_criteria": [
            str(item).strip()
            for item in list(action.get("completion_criteria") or [])[:30]
            if str(item).strip()
        ],
        "target_milestone_ids": target_milestone_ids,
        "invalid_target_milestone_ids": invalid_target_milestone_ids,
        "target_milestone_snapshots": target_milestone_snapshots,
        "target_project_map_version": target_project_map_version,
        "project_map_completion_claim": None,
        "specialist_plan": specialist_plan,
        "planned_skills": planned_skills,
        "skill_warnings": _normalize_text_list(action.get("skill_warnings"), max_items=30, max_chars=400),
        "activated_skills": [],
        "code_provenance": code_provenance,
        "staged_notebook": staged_notebook,
        "notebook_hash": (
            str(staged_notebook.get("hash") or "") if staged_notebook else None
        ),
        "bounded_repair_policy": bounded_repair_policy,
        "tool_calls": [],
        "risk_level": risk_level,
        "resource_request": (
            dict(action.get("resource_request") or {})
            if isinstance(action.get("resource_request"), dict)
            else {"resource_class": "standard", "slot_units": 1}
        ),
        "confirmation_required": True,
        "confirmation": {
            "required": True,
            "confirmed_by": None,
            "confirmed_at": None,
            "confirmed_action_version": None,
            "confirmed_notebook_hash": None,
        },
        "created_at": (
            str(revision_target.get("created_at") or now)
            if revision_target is not None
            else now
        ),
        "updated_at": now,
        "confirmed_at": None,
        "started_at": None,
        "completed_at": None,
        "dispatch_id": None,
        "output_files": [],
        "output_bundle": {
            "root_path": output_dir,
            "artifacts": [],
        },
        "notebook_path": None,
        "summary": "",
        "result_digest": None,
        "error": "",
    }
    if execution_mode == "tool_loop":
        state = task_bundles.read_task(project_path, action_id, refresh=False)
        current_action["plan_version"] = task_bundles.proposal_plan_version(current_action, state)
        # User-visible edition only advances after a finished delivery. Failed,
        # paused/stopped and unconfirmed work remains in the same edition.
        current_action["delivery_version"] = task_bundles.next_delivery_version(state, revision_target, current_action)
        # New delivery editions live together without moving legacy runs. Each
        # attempt remains isolated so failed reruns never overwrite good files.
        if current_action["delivery_version"] > 1 and not (revision_target and revision_target.get("status") == "awaiting_confirmation"):
            edition_dir = f"{task_root_dir}/revisions/v{current_action['delivery_version']}/runs/{attempt_no:03d}"
            current_action = task_bundles._rewrite_paths(current_action, output_dir, edition_dir)
            current_action["planned_output_refs"] = build_output_refs(project_path, action_id=action_id,
                output_dir=edition_dir, paths=current_action["expected_outputs"], availability="planned",
                execution_run_id=execution_run_id)
        current_action["action_hash"] = _execution_action_plan_hash(current_action)
        current_action["confirmation"]["confirmed_action_hash"] = None
    session_id = str(session.get("session_id") or "").strip()
    if not session_id:
        raise ValueError("Execution session ID is missing")
    if (
        execution_mode == "frozen_notebook"
        and not list(session.get("active_action_ids") or [])
    ):
        _clear_execution_action_recovery_state(project_path, session_id)
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id) or session
        if revision_target:
            latest = _get_execution_action_from_session(session, action_id) or {}
            if any(latest.get(key) != revision_target.get(key) for key in ("version", "status", "execution_run_id")):
                raise ValueError("Task changed while preparing; refresh before modifying")
        session = _put_execution_action(session, current_action, select=True)
        if submission_id:
            session.setdefault("plan_submissions", {})[submission_id] = {
                "action_id": action_id, "plan_hash": submission_hash,
            }
        session = _refresh_execution_session_rollup(session)
        session["current_step_id"] = None
        session["updated_at"] = now
        session["last_activity_at"] = now
        if metadata:
            merged_metadata = dict(session.get("metadata") or {})
            merged_metadata.update(_compact_metadata(metadata))
            session["metadata"] = merged_metadata
        if task_root_dir:
            task_bundles.ensure_task(project_path, session, current_action, publish_plan=True)
        _write_json_atomic(
            execution_session_file_path(project_path, session_id),
            session,
        )
    _observe_session_safely(
        (
            "execution.session.action.revised"
            if revision_target is not None
            else "execution.session.action.proposed"
        ),
        project_path,
        session,
    )
    return session


def record_execution_action_project_map_claim(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    claim: dict[str, Any],
) -> dict[str, Any]:
    """Attach the Observer claim outcome to the canonical Execution Action card."""

    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    action = _get_execution_action_from_session(session, action_id)
    if not isinstance(action, dict):
        raise ValueError("Execution action was not found")
    if not isinstance(claim, dict):
        raise ValueError("Project Map completion claim must be an object")

    now = _utc_now()
    action["project_map_completion_claim"] = dict(claim)
    action["updated_at"] = now
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id) or session
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        "execution.session.action.project_map_completion_claimed",
        project_path,
        session,
    )
    return session


@task_bundles.serialize_write
def confirm_execution_action(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    expected_action_version: int,
    expected_notebook_hash: str | None = None,
    expected_action_hash: str | None = None,
    actor_id: str = "user",
) -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    action = _get_execution_action_from_session(session, action_id)
    if not isinstance(action, dict):
        raise ValueError("Execution action was not found")
    actual_version = int(action.get("version") or 0)
    if actual_version != int(expected_action_version):
        raise ValueError(
            f"Execution action version conflict: expected {expected_action_version}, current {actual_version}"
        )
    status = str(action.get("status") or "").strip().lower()
    if status not in {"awaiting_confirmation", "confirmed"}:
        raise ValueError(f"Execution action cannot be confirmed from {status or 'unknown'}")
    readiness = dependency_readiness(project_path, action)
    from backend.services.files.file_location_service import assert_contract_locations
    assert_contract_locations(project_path, action)
    unmet_dependencies = list(readiness.get("unmet_dependencies") or [])
    if unmet_dependencies:
        raise ValueError(
            "Execution action is waiting for upstream task output(s): "
            + ", ".join(unmet_dependencies)
        )
    action["unmet_dependencies"] = []
    action["dependency_status"] = "ready"
    if not _normalize_specialist_plan(action.get("specialist_plan")):
        raise ValueError(
            "Legacy or incomplete execution action cannot be confirmed; "
            "Specialist must submit a new proposal"
        )
    if int(action.get("dependency_resolution_version") or 0) != 1:
        raise ValueError(
            "Legacy execution action has no frozen Input-Output dependency projection; "
            "Specialist must submit a new proposal"
        )
    persisted_code_provenance = action.get("code_provenance")
    if not isinstance(persisted_code_provenance, dict) or str(
        persisted_code_provenance.get("mode") or ""
    ).strip().lower() not in {"self_written", "referenced"}:
        raise ValueError(
            "Legacy or incomplete execution action cannot be confirmed; "
            "Specialist must submit a new proposal"
        )
    execution_mode = str(action.get("execution_mode") or "").strip().lower()
    is_tool_loop = execution_mode == "tool_loop"
    staged_notebook = (
        dict(action.get("staged_notebook") or {})
        if isinstance(action.get("staged_notebook"), dict)
        else {}
    )
    cells = staged_notebook.get("cells")
    staged_notebook_hash = str(staged_notebook.get("hash") or "").strip()
    persisted_notebook_hash = str(action.get("notebook_hash") or "").strip()
    actual_action_hash = ""
    if is_tool_loop:
        persisted_action_hash = str(action.get("action_hash") or "").strip()
        actual_action_hash = _execution_action_plan_hash(action)
        supplied_action_hash = str(expected_action_hash or "").strip()
        if not persisted_action_hash or persisted_action_hash != actual_action_hash:
            raise ValueError("Execution action plan integrity check failed")
        if not supplied_action_hash:
            raise ValueError("Execution action requires expected action hash")
        if supplied_action_hash != actual_action_hash:
            raise ValueError(
                "Execution action plan hash conflict: "
                f"expected {supplied_action_hash}, current {actual_action_hash}"
            )
        actual_notebook_hash = actual_action_hash
    else:
        if (
            not staged_notebook
            or not isinstance(cells, list)
            or not cells
            or not staged_notebook_hash
            or not persisted_notebook_hash
        ):
            raise ValueError(
                "Legacy or incomplete execution action has no frozen notebook; "
                "Specialist must submit a new proposal"
            )
        if staged_notebook_hash != persisted_notebook_hash:
            raise ValueError("Execution action persisted notebook hash is inconsistent")
        supplied_notebook_hash = str(expected_notebook_hash or "").strip()
        if not supplied_notebook_hash:
            raise ValueError("Execution action requires expected notebook hash")
        try:
            validated_notebook = _normalize_staged_notebook(
                staged_notebook,
                default_language=str(session.get("language") or "python"),
                project_path=project_path,
            )
        except ValueError as notebook_error:
            raise ValueError(
                "Legacy or incomplete execution action has an invalid frozen notebook; "
                "Specialist must submit a new proposal"
            ) from notebook_error
        if (
            not validated_notebook
            or str(validated_notebook.get("hash") or "") != persisted_notebook_hash
        ):
            raise ValueError("Execution action notebook integrity check failed")
        actual_notebook_hash = persisted_notebook_hash
        if supplied_notebook_hash != actual_notebook_hash:
            raise ValueError(
                "Execution action notebook hash conflict: "
                f"expected {supplied_notebook_hash}, current {actual_notebook_hash}"
            )
    now = _utc_now()
    action["status"] = "confirmed"
    action["confirmed_at"] = action.get("confirmed_at") or now
    action["confirmed_by"] = str(actor_id or "user")
    action["confirmed_notebook_hash"] = actual_notebook_hash or None
    if is_tool_loop:
        action["confirmed_action_hash"] = actual_action_hash
    confirmation = (
        dict(action.get("confirmation") or {})
        if isinstance(action.get("confirmation"), dict)
        else {}
    )
    confirmation.update(
        {
            "required": True,
            "confirmed_by": str(actor_id or "user"),
            "confirmed_at": confirmation.get("confirmed_at") or now,
            "confirmed_action_version": actual_version,
            "confirmed_notebook_hash": actual_notebook_hash or None,
        }
    )
    if is_tool_loop:
        confirmation["confirmed_action_hash"] = actual_action_hash
    action["confirmation"] = confirmation
    action["updated_at"] = now
    task_bundles.freeze_contract(project_path, session, action)
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id) or session
        session = _put_execution_action(session, action, select=True)
        authorizations = (
            dict(session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY) or {})
            if isinstance(session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY), dict)
            else {}
        )
        legacy_authorization = session.get(_RUNTIME_ACTION_AUTHORIZATION_KEY)
        if (
            isinstance(legacy_authorization, dict)
            and str(legacy_authorization.get("action_id") or "").strip()
            and str(legacy_authorization.get("action_id") or "").strip()
            not in authorizations
        ):
            authorizations[str(legacy_authorization.get("action_id") or "").strip()] = dict(
                legacy_authorization
            )
    existing_runtime_authorization = (
        dict(authorizations.get(action_id) or {})
        if isinstance(authorizations.get(action_id), dict)
        else {}
    )
    existing_authorization_token = str(
        existing_runtime_authorization.get("token") or ""
    ).strip()
    expected_existing_digest = (
        _runtime_authorization_digest(
            token=existing_authorization_token,
            session_id=session_id,
            action_id=action_id,
            action_version=actual_version,
            notebook_hash=actual_notebook_hash,
        )
        if existing_authorization_token
        else ""
    )
    authorization_matches = (
        str(existing_runtime_authorization.get("action_id") or "") == action_id
        and int(existing_runtime_authorization.get("action_version") or 0)
        == actual_version
        and str(existing_runtime_authorization.get("notebook_hash") or "")
        == actual_notebook_hash
        and bool(existing_authorization_token)
        and hmac.compare_digest(
            str(existing_runtime_authorization.get("binding_digest") or ""),
            expected_existing_digest,
        )
    )
    authorization_token = (
        existing_authorization_token
        if authorization_matches
        else f"{uuid.uuid4().hex}{uuid.uuid4().hex}"
    )
    runtime_authorization = {
        "session_id": session_id,
        "action_id": action_id,
        "action_version": actual_version,
        "notebook_hash": actual_notebook_hash,
        "token": authorization_token,
        "binding_digest": _runtime_authorization_digest(
            token=authorization_token,
            session_id=session_id,
            action_id=action_id,
            action_version=actual_version,
            notebook_hash=actual_notebook_hash,
        ),
        "issued_at": now,
    }
    with _SESSION_ACTION_LOCK:
        authorizations[action_id] = runtime_authorization
        session[_RUNTIME_ACTION_AUTHORIZATIONS_KEY] = authorizations
        # Keep the selected-action alias until legacy Runtime callers migrate.
        session[_RUNTIME_ACTION_AUTHORIZATION_KEY] = runtime_authorization
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        "execution.session.action.confirmed",
        project_path,
        session,
    )
    return session


def get_confirmed_execution_action_authorization(
    session: dict[str, Any] | None,
    action_id: str | None = None,
) -> dict[str, Any] | None:
    """Return the private Runtime capability created by server-side confirmation."""

    if not isinstance(session, dict):
        return None
    clean_action_id = str(
        action_id or session.get("selected_action_id") or ""
    ).strip()
    authorizations = session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY)
    stored = (
        authorizations.get(clean_action_id)
        if clean_action_id and isinstance(authorizations, dict)
        else session.get(_RUNTIME_ACTION_AUTHORIZATION_KEY)
    )
    if not isinstance(stored, dict):
        return None
    token = str(stored.get("token") or "").strip()
    notebook_hash = str(stored.get("notebook_hash") or "").strip()
    if not token or not notebook_hash:
        return None
    return {
        "execution_session_id": str(stored.get("session_id") or "").strip(),
        "action_id": str(stored.get("action_id") or "").strip(),
        "action_version": int(stored.get("action_version") or 0),
        "notebook_hash": notebook_hash,
    }


def verify_confirmed_execution_action(
    project_path: str,
    *,
    execution_session_id: str,
    action_id: str,
    action_version: int,
    notebook_hash: str,
) -> dict[str, Any]:
    """Verify a frozen-notebook dispatch against durable server-side state."""

    session_id = str(execution_session_id or "").strip()
    clean_action_id = str(action_id or "").strip()
    clean_notebook_hash = str(notebook_hash or "").strip()
    if not session_id or not clean_action_id or not clean_notebook_hash:
        raise ValueError("Confirmed execution authorization is incomplete")
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    action = _get_execution_action_from_session(session, clean_action_id)
    if not isinstance(action, dict):
        raise ValueError("Confirmed execution action was not found")
    actual_version = int(action.get("version") or 0)
    if actual_version != int(action_version or 0):
        raise ValueError("Confirmed execution action version mismatch")
    if str(action.get("status") or "").strip().lower() not in {
        "confirmed",
        "queued",
        "running",
    }:
        raise ValueError("Confirmed execution action is not dispatchable")

    staged_notebook = (
        dict(action.get("staged_notebook") or {})
        if isinstance(action.get("staged_notebook"), dict)
        else {}
    )
    cells = staged_notebook.get("cells")
    try:
        notebook_version = int(staged_notebook.get("version") or 1)
    except (TypeError, ValueError):
        raise ValueError("Confirmed execution notebook version is invalid") from None
    actual_notebook_hash = _staged_notebook_hash(
        version=notebook_version,
        cells=list(cells or []) if isinstance(cells, list) else [],
    )
    if actual_notebook_hash != clean_notebook_hash:
        raise ValueError("Confirmed execution notebook hash mismatch")
    if str(action.get("notebook_hash") or "").strip() != clean_notebook_hash:
        raise ValueError("Confirmed execution notebook integrity check failed")
    if str(action.get("confirmed_notebook_hash") or "").strip() != clean_notebook_hash:
        raise ValueError("Confirmed execution notebook was not approved")
    confirmation = (
        dict(action.get("confirmation") or {})
        if isinstance(action.get("confirmation"), dict)
        else {}
    )
    if int(confirmation.get("confirmed_action_version") or 0) != actual_version:
        raise ValueError("Confirmed execution action version was not approved")
    if str(confirmation.get("confirmed_notebook_hash") or "").strip() != clean_notebook_hash:
        raise ValueError("Confirmed execution notebook hash was not approved")

    authorizations = session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY)
    stored_authorization = (
        authorizations.get(clean_action_id)
        if isinstance(authorizations, dict)
        else session.get(_RUNTIME_ACTION_AUTHORIZATION_KEY)
    )
    if not isinstance(stored_authorization, dict):
        raise ValueError("Confirmed execution authorization is missing")
    expected_values = {
        "session_id": session_id,
        "action_id": clean_action_id,
        "action_version": actual_version,
        "notebook_hash": clean_notebook_hash,
    }
    for key, expected in expected_values.items():
        if str(stored_authorization.get(key) or "") != str(expected):
            raise ValueError("Confirmed execution authorization does not match the action")
    private_token = str(stored_authorization.get("token") or "").strip()
    expected_digest = (
        _runtime_authorization_digest(
            token=private_token,
            session_id=session_id,
            action_id=clean_action_id,
            action_version=actual_version,
            notebook_hash=clean_notebook_hash,
        )
        if private_token
        else ""
    )
    if not private_token or not hmac.compare_digest(
        str(stored_authorization.get("binding_digest") or ""),
        expected_digest,
    ):
        raise ValueError("Confirmed execution authorization token is invalid")
    stored_authorization["last_verified_at"] = _utc_now()
    stored_authorization["verification_count"] = (
        int(stored_authorization.get("verification_count") or 0) + 1
    )
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id) or session
        authorizations = (
            dict(session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY) or {})
            if isinstance(session.get(_RUNTIME_ACTION_AUTHORIZATIONS_KEY), dict)
            else {}
        )
        authorizations[clean_action_id] = stored_authorization
        session[_RUNTIME_ACTION_AUTHORIZATIONS_KEY] = authorizations
        if str(session.get("selected_action_id") or "") == clean_action_id:
            session[_RUNTIME_ACTION_AUTHORIZATION_KEY] = stored_authorization
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    return action


def record_execution_action_tool_event(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    phase: str,
    call: dict[str, Any],
    execution_run_id: str | None = None,
    runtime_claim: Any = None,
) -> dict[str, Any]:
    """Persist one user-facing Tool Call projection on the canonical Action."""
    from backend.services.mapcore.binding import resolve
    if resolve(project_path):
        from backend.services.runtime.mapcore_execution_bridge import callback_bridge
        bridge = callback_bridge(project_path, action_id, execution_run_id, runtime_claim, session_id=session_id)
        bridge.on_tool_call(phase, call, event_id=f"tool:{execution_run_id}:{call.get('call_id')}:{phase}")
        return bridge.executions.tasks.session_view(session_id, selected_action_id=action_id)
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    action = _get_execution_action_from_session(session, action_id)
    if not isinstance(action, dict):
        raise ValueError("Execution action was not found")
    if str(action.get("execution_mode") or "").strip().lower() != "tool_loop":
        raise ValueError("Execution action is not a Tool Call loop")
    if execution_run_id and action.get("execution_run_id") != execution_run_id:
        raise ValueError("Stale Tool Call from a previous execution")

    clean_phase = str(phase or "").strip().lower()
    if clean_phase not in {"started", "completed", "failed"}:
        raise ValueError(f"Unsupported Tool Call phase: {clean_phase or 'unknown'}")
    call_id = str(call.get("call_id") or call.get("tool_call_id") or "").strip()
    if not call_id:
        raise ValueError("Tool Call requires call_id")
    try:
        sequence = max(1, int(call.get("sequence") or 1))
    except (TypeError, ValueError):
        sequence = 1
    normalized = {
        "call_id": call_id[:160],
        "sequence": sequence,
        "tool": str(call.get("tool") or "unknown").strip()[:160] or "unknown",
        "args": (
            dict(call.get("args") or {})
            if isinstance(call.get("args"), dict)
            else {}
        ),
        "decision_summary": str(call.get("decision_summary") or "").strip()[:2000],
        "status": (
            "running"
            if clean_phase == "started"
            else ("failed" if clean_phase == "failed" else "completed")
        ),
        "exit_code": call.get("exit_code"),
        "result": str(call.get("result") or "")[:16000],
        "started_at": str(call.get("started_at") or "").strip() or None,
        "completed_at": str(call.get("completed_at") or "").strip() or None,
        **({"skill_read": dict(call["skill_read"])} if isinstance(call.get("skill_read"), dict) and clean_phase == "completed" and call.get("exit_code") == 0 else {}),
    }
    rows = [
        dict(item)
        for item in list(action.get("tool_calls") or [])[:200]
        if isinstance(item, dict)
    ]
    replaced = False
    for index, existing in enumerate(rows):
        if str(existing.get("call_id") or "") != call_id:
            continue
        rows[index] = {**existing, **normalized}
        replaced = True
        break
    if not replaced:
        rows.append(normalized)
    rows.sort(key=lambda item: (int(item.get("sequence") or 0), str(item.get("call_id") or "")))

    now = _utc_now()
    action["tool_calls"] = rows
    action["updated_at"] = now
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id) or session
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    # The canonical Tool Call loop is already persisted in the Execution
    # Session. Do not duplicate every call/result in the Observer ledger.
    task_bundles.append_tool_event(project_path, action, clean_phase, normalized)
    if clean_phase == "completed" and call.get("exit_code") == 0 and isinstance(call.get("skill_read"), dict):
        session = record_execution_action_skill_activation(
            project_path, session_id, action_id, skills=[call["skill_read"]],
            execution_run_id=execution_run_id, call_id=call_id,
        )
    return session


def record_execution_action_skill_activation(
    project_path: str, session_id: str, action_id: str, *,
    skills: list[dict[str, Any]], execution_run_id: str | None = None, call_id: str = "",
) -> dict[str, Any]:
    """Compatibility projection: only successful Tool Call reads count, never plans."""
    if not call_id or any(not row.get("content_sha256") or not row.get("location") for row in skills):
        raise ValueError("Skill activation requires a successful read receipt")
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        action = _get_execution_action_from_session(session, action_id)
        if not isinstance(action, dict) or action.get("execution_mode") != "tool_loop":
            raise ValueError("Execution action is not a Tool Call loop")
        if execution_run_id and action.get("execution_run_id") != execution_run_id:
            raise ValueError("Stale Skill read from a previous execution")
        activated = list(action.get("activated_skills") or [])
        for receipt in skills:
            normalized = _normalize_execution_action_skills([receipt])
            if not normalized:
                continue
            row = {**normalized[0], "content_sha256": receipt["content_sha256"],
                   "read_evidence": True, "read_complete": bool(receipt.get("read_complete")),
                   "call_id": call_id, "start_line": receipt.get("start_line"), "end_line": receipt.get("end_line")}
            activated = [old for old in activated if old.get("skill_id") != row["skill_id"]]
            activated.append(row)
        now = _utc_now()
        action = {**action, "activated_skills": activated, "updated_at": now}
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    # Observer records the receipt at the Agent callback; don't duplicate the ledger.
    return session


def update_execution_action_status(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    status: str,
    dispatch_id: str | None = None,
    summary: str = "",
    output_files: list[str] | None = None,
    notebook_path: str | None = None,
    result_digest: dict[str, Any] | None = None,
    error: str = "",
    execution_run_id: str | None = None,
    runtime_claim: Any = None,
    acceptance_check: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from backend.services.mapcore.binding import resolve
    if resolve(project_path):
        from backend.services.runtime.mapcore_execution_bridge import callback_bridge
        bridge = callback_bridge(project_path, action_id, execution_run_id, runtime_claim, session_id=session_id)
        event_id = f"state:{execution_run_id}:{status}"
        if status == "running":
            bridge.on_started(str(dispatch_id or ""), event_id=event_id)
        elif status in {"reviewing", "failed", "cancelled"}:
            bridge.on_exit({"reviewing": "succeeded", "failed": "failed", "cancelled": "interrupted"}[status],
                summary=summary or error, reported_outputs=output_files or [], event_id=event_id)
        else:
            raise ValueError("MapCore status requires its dedicated dispatch/control/evidence-review command")
        return bridge.executions.tasks.session_view(session_id, selected_action_id=action_id)
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    action = _get_execution_action_from_session(session, action_id)
    if not isinstance(action, dict):
        raise ValueError("Execution action was not found")
    if execution_run_id and action.get("execution_run_id") != execution_run_id:
        raise ValueError("Stale execution callback: this card has a different active run")
    clean_status = str(status or "").strip().lower()
    if clean_status not in {
        "queued_resources",
        "queued",
        "running",
        "reviewing",
        "completed",
        "needs_attention",
        "failed",
        "cancelled",
    }:
        raise ValueError(f"Unsupported execution action status: {clean_status}")
    now = _utc_now()
    action["status"] = clean_status
    action["updated_at"] = now
    execution_status_by_action_status = {
        "queued_resources": "pending",
        "queued": "pending",
        "running": "running",
        "reviewing": "succeeded",
        "completed": "succeeded",
        "needs_attention": "succeeded",
        "failed": "failed",
        "cancelled": "cancelled",
    }
    action["execution_status"] = execution_status_by_action_status[clean_status]
    if clean_status == "reviewing":
        action["result_status"] = "reviewing"
    elif clean_status in {"completed", "needs_attention"}:
        digest_for_status = (
            result_digest
            if isinstance(result_digest, dict)
            else (
                action.get("result_digest")
                if isinstance(action.get("result_digest"), dict)
                else {}
            )
        )
        digest_goal = str(digest_for_status.get("goal_status") or "").strip().lower()
        action["result_status"] = (
            "conclusive"
            if digest_goal == "met"
            else (
                "partial"
                if digest_goal == "partially_met"
                else "needs_attention"
            )
        )
    elif clean_status in {"queued_resources", "queued", "running", "failed", "cancelled"}:
        action["result_status"] = "not_reviewed"
    if dispatch_id is not None:
        action["dispatch_id"] = str(dispatch_id or "").strip() or None
    if clean_status == "running":
        action["started_at"] = action.get("started_at") or now
    if clean_status in {"completed", "needs_attention", "failed", "cancelled"}:
        action["completed_at"] = now
    if summary:
        action["summary"] = str(summary)
    if output_files is not None:
        action["output_files"] = [
            str(item).strip() for item in output_files if str(item).strip()
        ]
        action["actual_output_refs"] = build_output_refs(
            project_path,
            action_id=action_id,
            output_dir=str(action.get("output_dir") or "").strip(),
            paths=action["output_files"],
            availability="available",
            allow_action_basename=True,
            execution_run_id=str(action.get("execution_run_id") or ""),
        )
    output_bundle = (
        dict(action.get("output_bundle") or {})
        if isinstance(action.get("output_bundle"), dict)
        else {}
    )
    output_bundle["root_path"] = (
        str(output_bundle.get("root_path") or "").strip()
        or str(action.get("output_dir") or "").strip()
        or f"outputs/{action_id}"
    )
    output_bundle["artifacts"] = list(action.get("output_files") or [])
    action["output_bundle"] = output_bundle
    if notebook_path is not None:
        action["notebook_path"] = str(notebook_path or "").strip() or None
    if result_digest is not None:
        action["result_digest"] = dict(result_digest)
    if acceptance_check is not None:
        action["acceptance_check"] = dict(acceptance_check)
    if error:
        action["error"] = str(error)
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id) or session
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        session["last_error"] = str(error or "") if clean_status == "failed" else ""
        if clean_status in _TERMINAL_ACTION_STATUSES:
            _remove_execution_action_authorization(session, action_id)
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        f"execution.session.action.{clean_status}",
        project_path,
        session,
    )
    return session


def get_execution_action(
    project_path: str,
    session_id: str,
    action_id: str,
) -> dict[str, Any] | None:
    session = get_execution_session(project_path, session_id)
    return (
        _get_execution_action_from_session(session, action_id)
        if isinstance(session, dict)
        else None
    )


def resolve_execution_action_reference(
    project_path: str,
    session_id: str,
    action_reference: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve one exact Action reference without natural-language parsing.

    The caller (UI or Specialist Tool Call) supplies an exact ``action_id``,
    task number, or title.  Resolution always happens against the canonical
    Execution Session; the model is never trusted to invent an Action ID.
    """

    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    reference = str(action_reference or "").strip().casefold()
    if not reference:
        raise ValueError("Execution action reference is required")
    actions = [
        dict(item)
        for item in list(session.get("actions") or [])
        if isinstance(item, dict)
    ]
    match_fields = ("action_id", "task_no", "title")
    for field in match_fields:
        matches = [
            action
            for action in actions
            if str(action.get(field) or "").strip().casefold() == reference
        ]
        if len(matches) == 1:
            return session, matches[0]
        if len(matches) > 1:
            labels = [
                str(item.get("task_no") or item.get("action_id") or "").strip()
                for item in matches
            ]
            raise ValueError(
                "Execution action reference is ambiguous: " + ", ".join(labels)
            )
    raise ValueError(f"Execution action was not found: {action_reference}")


def cancel_execution_action(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    expected_action_version: int,
    actor_id: str,
    reason: str,
    cancel_scope: str = "task",
) -> dict[str, Any]:
    """Cancel one non-running Action while retaining its audit history."""

    clean_action_id = str(action_id or "").strip()
    clean_actor_id = str(actor_id or "").strip()
    clean_reason = str(reason or "").strip()
    if not clean_action_id:
        raise ValueError("Execution action ID is required")
    if not clean_actor_id:
        raise ValueError("Cancellation actor is required")
    if not clean_reason:
        raise ValueError("Cancellation reason is required")
    if cancel_scope not in {"task", "update"}:
        raise ValueError("Invalid cancellation scope")

    now = _utc_now()
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        action = _get_execution_action_from_session(session, clean_action_id)
        if not isinstance(action, dict):
            raise ValueError("Execution action was not found")
        actual_version = max(1, int(action.get("version") or 1))
        if actual_version != int(expected_action_version):
            raise ValueError(
                "Execution action version conflict: "
                f"expected {expected_action_version}, current {actual_version}"
            )
        current_status = str(action.get("status") or "").strip().lower()
        registered_task = task_bundles.read_task(project_path, clean_action_id, refresh=False)
        # Cancelling an update and deleting its whole card are different actions.
        # A cancelled revision can still own a live folder and completed history.
        delete_cancelled_card = (cancel_scope == "task" and bool(registered_task)
                                 and not registered_task.get("deleted"))
        if current_status == "cancelled" and not delete_cancelled_card:
            session = _refresh_execution_session_rollup(session)
            remaining_active_ids = list(session.get("active_action_ids") or [])
            selection_changed = (
                bool(remaining_active_ids)
                and str(session.get("selected_action_id") or "").strip()
                == clean_action_id
            )
            if selection_changed:
                session = _normalize_execution_session_actions(
                    session,
                    selected_action_id=str(remaining_active_ids[-1]),
                )
                session = _refresh_execution_session_rollup(session)
                session["updated_at"] = now
                session["last_activity_at"] = now
                _write_json_atomic(
                    execution_session_file_path(project_path, session_id),
                    session,
                )
            if remaining_active_ids:
                _observe_session_safely(
                    "execution.session.action.selected",
                    project_path,
                    session,
                    reason="Selected the next active Action after cancellation.",
                )
            return session
        if cancel_scope == "update":
            if (action.get("execution_intent") not in {"revise", "resume"}
                    or current_status != "awaiting_confirmation"
                    or not any(r.get("status") == "completed" for r in registered_task.get("runs") or [])):
                raise ValueError("Only an unconfirmed update with a completed original can be cancelled separately")
        elif registered_task:
            # Typed chat cancellation and canvas deletion share the folder lifecycle.
            # This also preserves the original action for a later restore.
            task_bundles.trash(project_path, clean_action_id)
        elif current_status not in {"awaiting_confirmation", "confirmed", "queued_resources"}:
            raise ValueError(
                "Execution action cannot be cancelled from "
                f"{current_status or 'unknown'}; stop a running dispatch separately"
            )

        action.update(
            {
                "status": "cancelled",
                "execution_status": "cancelled",
                "result_status": "not_reviewed",
                "updated_at": now,
                "completed_at": now,
                "cancelled_at": now,
                "cancelled_by": clean_actor_id,
                "cancellation_reason": clean_reason,
                "cancellation_scope": cancel_scope,
                "summary": clean_reason,
            }
        )
        session = _put_execution_action(session, action, select=True)
        _remove_execution_action_authorization(session, clean_action_id)
        session = _refresh_execution_session_rollup(session)
        remaining_active_ids = list(session.get("active_action_ids") or [])
        if remaining_active_ids:
            session = _normalize_execution_session_actions(
                session,
                selected_action_id=str(remaining_active_ids[-1]),
            )
            session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        session["last_error"] = ""
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)

    observable_session = dict(session)
    observable_session["selected_action_id"] = clean_action_id
    observable_session["current_action"] = dict(action)
    observable_session["task_id"] = clean_action_id
    _observe_session_safely(
        "execution.session.action.cancelled",
        project_path,
        observable_session,
        reason=clean_reason,
    )
    current_action = session.get("current_action")
    if (
        isinstance(current_action, dict)
        and str(current_action.get("action_id") or "").strip() != clean_action_id
    ):
        _observe_session_safely(
            "execution.session.action.selected",
            project_path,
            session,
            reason="Selected the next active Action after cancellation.",
        )
    return session


def stop_execution_action(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    expected_action_version: int,
    actor_id: str,
    reason: str,
    output_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stop one exact dispatched Action and retain partial outputs.

    Process interruption is owned by the route/controller.  This transition is
    the durable, idempotent reconciliation step: it terminalizes only the
    requested Action, releases only its Runtime slot, and leaves every other
    active Action untouched.
    """

    clean_action_id = str(action_id or "").strip()
    clean_actor_id = str(actor_id or "").strip()
    clean_reason = str(reason or "").strip()
    if not clean_action_id:
        raise ValueError("Execution action ID is required")
    if not clean_actor_id:
        raise ValueError("Stop actor is required")
    if not clean_reason:
        raise ValueError("Stop reason is required")

    now = _utc_now()
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        action = _get_execution_action_from_session(session, clean_action_id)
        if not isinstance(action, dict):
            raise ValueError("Execution action was not found")
        actual_version = max(1, int(action.get("version") or 1))
        if actual_version != int(expected_action_version):
            raise ValueError(
                "Execution action version conflict: "
                f"expected {expected_action_version}, current {actual_version}"
            )
        current_status = str(action.get("status") or "").strip().lower()
        if current_status not in {
            "confirmed",
            "queued_resources",
            "queued",
            "running",
            "reviewing",
            "cancelled",
        }:
            raise ValueError(
                "Execution action cannot be stopped from "
                f"{current_status or 'unknown'}"
            )

        slots = _normalize_runtime_slots(session.get("runtime_slots"))
        remaining_slots: list[dict[str, Any]] = []
        released_slot: dict[str, Any] | None = None
        for slot in slots:
            if str(slot.get("action_id") or "").strip() == clean_action_id:
                released_slot = {
                    **slot,
                    "status": "cancelled",
                    "released_at": now,
                }
            else:
                remaining_slots.append(slot)
        slot_history = [
            dict(item)
            for item in list(session.get("runtime_slot_history") or [])[-99:]
            if isinstance(item, dict)
        ]
        if released_slot:
            slot_history.append(released_slot)

        if current_status != "cancelled":
            action.update(
                {
                    "status": "cancelled",
                    "execution_status": "cancelled",
                    "result_status": "not_reviewed",
                    "updated_at": now,
                    "completed_at": now,
                    "cancelled_at": now,
                    "cancelled_by": clean_actor_id,
                    "cancellation_reason": clean_reason,
                    "stop_requested_at": now,
                    "stopped_at": now,
                    "stopped_by": clean_actor_id,
                    "stop_reason": clean_reason,
                    "summary": "Execution stopped by the user; partial outputs were retained.",
                }
            )
        if isinstance(output_bundle, dict):
            bundle = dict(output_bundle)
            action["output_bundle"] = bundle
            action["output_files"] = [
                str(item.get("path") or "").strip()
                for item in list(bundle.get("files") or [])
                if isinstance(item, dict) and str(item.get("path") or "").strip()
            ]
            action["actual_output_refs"] = build_output_refs(
                project_path,
                action_id=clean_action_id,
                output_dir=str(action.get("output_dir") or "").strip(),
                paths=action["output_files"],
                availability="available",
                allow_action_basename=True,
            )
        if released_slot:
            action["runtime_slot_released_at"] = now

        session["runtime_slots"] = remaining_slots
        session["runtime_slot_history"] = slot_history
        session = _put_execution_action(session, action, select=True)
        _remove_execution_action_authorization(session, clean_action_id)
        session = _refresh_execution_session_rollup(session)
        remaining_active_ids = list(session.get("active_action_ids") or [])
        if remaining_active_ids:
            session = _normalize_execution_session_actions(
                session,
                selected_action_id=str(remaining_active_ids[-1]),
            )
            session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        session["last_error"] = ""
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)

    observable_session = dict(session)
    observable_session["selected_action_id"] = clean_action_id
    observable_session["current_action"] = dict(action)
    observable_session["task_id"] = clean_action_id
    _observe_session_safely(
        "execution.session.action.cancelled",
        project_path,
        observable_session,
        reason=clean_reason,
    )
    current_action = session.get("current_action")
    if (
        isinstance(current_action, dict)
        and str(current_action.get("action_id") or "").strip() != clean_action_id
    ):
        _observe_session_safely(
            "execution.session.action.selected",
            project_path,
            session,
            reason="Selected the next active Action after stop.",
        )
    return session


def set_execution_action_pause(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    paused: bool,
    expected_action_version: int,
    actor_id: str,
    pause_token: str = "",
    expected_execution_run_id: str = "",
) -> dict[str, Any]:
    """Persist the cooperative pause flag for one running Tool Call Action."""
    clean_action_id = str(action_id or "").strip()
    if not clean_action_id:
        raise ValueError("Execution action ID is required")
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        action = _get_execution_action_from_session(session, clean_action_id)
        if not isinstance(action, dict):
            raise ValueError("Execution action was not found")
        if expected_execution_run_id and action.get("execution_run_id") != expected_execution_run_id:
            raise ValueError("Execution changed; refresh the task card")
        if action.get("pause_state") == "releasing":
            raise ValueError("The paused execution is being released for editing")
        actual_version = max(1, int(action.get("version") or 1))
        if actual_version != int(expected_action_version):
            raise ValueError(
                "Execution action version conflict: "
                f"expected {expected_action_version}, current {actual_version}"
            )
        status = str(action.get("status") or "").strip().lower()
        if status not in {"queued", "queued_resources", "running"}:
            raise ValueError("Only queued or running Tool Call Actions can be paused")
        now = _utc_now()
        action["pause_requested"] = bool(paused)
        action["pause_state"] = "pausing" if paused else "running"
        action["pause_token"] = (pause_token or uuid.uuid4().hex) if paused else ""
        action["pause_updated_at"] = now
        action["pause_updated_by"] = str(actor_id or "user-ui")
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        "execution.session.action.pause_requested" if paused else "execution.session.action.resumed",
        project_path,
        session,
        reason="User requested a pause at the next safe boundary." if paused else "User resumed the Tool Call loop.",
    )
    return session


def acknowledge_execution_action_pause(project_path: str, session_id: str, action_id: str,
                                       execution_run_id: str, pause_token: str, *, runtime_claim: Any = None) -> dict | None:
    """Runtime acknowledgement at a model/tool boundary, never from the UI."""
    from backend.services.mapcore.binding import resolve
    if resolve(project_path):
        from backend.services.runtime.mapcore_execution_bridge import callback_bridge
        bridge = callback_bridge(project_path, action_id, execution_run_id, runtime_claim, session_id=session_id)
        bridge.on_paused(pause_token, event_id=f"paused:{execution_run_id}:{pause_token}")
        return bridge.executions.tasks.session_view(session_id, selected_action_id=action_id)
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        action = _get_execution_action_from_session(session or {}, action_id)
        if (not action or action.get("execution_run_id") != execution_run_id
                or not pause_token or action.get("pause_token") != pause_token
                or not action.get("pause_requested") or action.get("status") != "running"):
            return None
        action.update(pause_state="paused", paused_at=_utc_now(), updated_at=_utc_now())
        session = _put_execution_action(session, action, select=False)
        session["updated_at"] = _utc_now()
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    observed = {**session, "current_action": action}
    _observe_session_safely("execution.session.action.pause_acknowledged", project_path, observed)
    return observed


def claim_paused_execution_release(project_path: str, session_id: str, action_id: str,
                                   execution_run_id: str, version: int, pause_token: str) -> None:
    """Exclude a concurrent Resume before releasing a safely paused loop."""
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        action = _get_execution_action_from_session(session or {}, action_id)
        if (not action or action.get("execution_run_id") != execution_run_id
                or action.get("version") != version or action.get("status") != "running"
                or action.get("pause_state") not in {"paused", "releasing"}
                or not pause_token or action.get("pause_token") != pause_token):
            raise ValueError("The paused execution changed; refresh before editing")
        action.update(pause_state="releasing", updated_at=_utc_now())
        session = _put_execution_action(session, action, select=False)
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)


@task_bundles.serialize_write
def withdraw_execution_action(project_path: str, session_id: str, action_id: str,
                              execution_run_id: str, expected_action_version: int) -> dict[str, Any]:
    """Revoke a queued launch, never a dispatched job or its files."""
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        action = _get_execution_action_from_session(session or {}, action_id)
        if (not action or action.get("execution_run_id") != execution_run_id
                or action.get("version") != expected_action_version):
            raise ValueError("Execution changed; refresh before withdrawing")
        if action.get("status") == "awaiting_confirmation":
            return session
        reserved = any(slot.get("action_id") == action_id for slot in session.get("runtime_slots") or [])
        if action.get("status") not in {"confirmed", "queued_resources"} or action.get("dispatch_id") or reserved:
            raise ValueError("Execution has already been dispatched; use Pause instead")
        action.update(status="cancelled", execution_status="not_started", queue_reason="",
                      summary="Start was withdrawn by the user. Execution has not begun.", launch_withdrawn_at=_utc_now(), updated_at=_utc_now())
        _remove_execution_action_authorization(session, action_id)
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = _utc_now()
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    task_bundles.sync_execution(project_path, session, action)
    # The first confirmation is immutable even if dispatch never began. Allocate
    # a fresh internal attempt for renewed consent, keeping the delivery edition.
    session = propose_execution_action(project_path, worker_id=session["worker_id"],
        worker_type=session["worker_type"], specialist_instance_id=session.get("specialist_instance_id") or "",
        preferred_session_id=session_id, action={**task_bundles.plan_from(action),
            "replacement_of": {"action_id": action_id, "task_no": action["task_no"],
                               "expected_action_version": expected_action_version}})
    _observe_session_safely("execution.session.action.launch_withdrawn", project_path, session)
    return session


def reserve_execution_runtime_slot(
    project_path: str,
    session_id: str,
    action_id: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Atomically reserve bounded Specialist capacity for one confirmed Action."""

    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        action = _get_execution_action_from_session(session, action_id)
        if not isinstance(action, dict):
            raise ValueError("Execution action was not found")
        status = str(action.get("status") or "").strip().lower()
        if status not in {"confirmed", "queued_resources", "queued", "running"}:
            raise ValueError(
                f"Execution action cannot reserve Runtime capacity from {status or 'unknown'}"
            )
        from backend.services.files.file_location_service import assert_contract_locations
        assert_contract_locations(project_path, action)
        slots = _normalize_runtime_slots(session.get("runtime_slots"))
        stale_action_ids = {
            str(slot.get("action_id") or "").strip()
            for slot in slots
            if str(slot.get("runtime_owner_id") or "").strip()
            != _RUNTIME_OWNER_ID
        }
        if stale_action_ids:
            slots = [
                slot
                for slot in slots
                if str(slot.get("action_id") or "").strip()
                not in stale_action_ids
            ]
            for stale_action_id in stale_action_ids:
                stale_action = _get_execution_action_from_session(
                    session, stale_action_id
                )
                if not isinstance(stale_action, dict):
                    continue
                if str(stale_action.get("status") or "").strip().lower() in {
                    "queued",
                    "running",
                }:
                    stale_action["status"] = "queued_resources"
                    stale_action["execution_status"] = "pending"
                    stale_action["result_status"] = "not_reviewed"
                    stale_action["dispatch_id"] = None
                    stale_action["queue_reason"] = (
                        "Runtime owner restarted; waiting to restart the confirmed Action."
                    )
                    stale_action["updated_at"] = _utc_now()
                    session = _put_execution_action(
                        session, stale_action, select=False
                    )
            session["runtime_slots"] = slots
        for slot in slots:
            if str(slot.get("action_id") or "") == str(action_id):
                return _refresh_execution_session_rollup(session), dict(slot)

        capacity = _runtime_slot_capacity()
        slot_units = _action_slot_units(action, capacity)
        used_units = sum(
            max(1, int(slot.get("slot_units") or 1))
            for slot in slots
            if str(slot.get("status") or "").lower()
            in _RUNTIME_SLOT_ACTIVE_STATUSES
        )
        now = _utc_now()
        if used_units + slot_units > capacity:
            action["status"] = "queued_resources"
            action["execution_status"] = "pending"
            action["result_status"] = "not_reviewed"
            action["queue_reason"] = (
                f"Waiting for Runtime capacity ({used_units}/{capacity} slot units in use)."
            )
            action["updated_at"] = now
            session = _put_execution_action(session, action, select=True)
            session = _refresh_execution_session_rollup(session)
            session["updated_at"] = now
            session["last_activity_at"] = now
            _write_json_atomic(
                execution_session_file_path(project_path, session_id), session
            )
            return session, None

        slot = {
            "slot_id": f"slot_{uuid.uuid4().hex[:12]}",
            "action_id": str(action_id),
            "execution_session_id": str(session_id),
            "specialist_instance_id": str(
                session.get("specialist_instance_id") or ""
            ).strip()
            or None,
            "slot_units": slot_units,
            "status": "reserved",
            "reserved_at": now,
            "started_at": None,
            "dispatch_id": None,
            "runtime_owner_id": _RUNTIME_OWNER_ID,
        }
        slots.append(slot)
        action["runtime_slot_id"] = slot["slot_id"]
        action["queue_reason"] = ""
        action["updated_at"] = now
        session["runtime_slots"] = slots
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
        return session, slot


def mark_execution_runtime_slot_running(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    dispatch_id: str,
) -> dict[str, Any]:
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        now = _utc_now()
        slots = _normalize_runtime_slots(session.get("runtime_slots"))
        found = False
        for slot in slots:
            if str(slot.get("action_id") or "") != str(action_id):
                continue
            slot["status"] = "running"
            slot["started_at"] = slot.get("started_at") or now
            slot["dispatch_id"] = str(dispatch_id or "").strip() or None
            found = True
            break
        if not found:
            raise ValueError("Execution action has no reserved Runtime slot")
        session["runtime_slots"] = slots
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
        return session


def release_execution_runtime_slot(
    project_path: str,
    session_id: str,
    action_id: str,
    *,
    status: str,
) -> dict[str, Any]:
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        now = _utc_now()
        remaining: list[dict[str, Any]] = []
        released: dict[str, Any] | None = None
        for slot in _normalize_runtime_slots(session.get("runtime_slots")):
            if str(slot.get("action_id") or "") == str(action_id):
                released = {
                    **slot,
                    "status": str(status or "released").strip().lower(),
                    "released_at": now,
                }
            else:
                remaining.append(slot)
        history = [
            dict(item)
            for item in list(session.get("runtime_slot_history") or [])[-99:]
            if isinstance(item, dict)
        ]
        if released:
            history.append(released)
        session["runtime_slots"] = remaining
        session["runtime_slot_history"] = history
        action = _get_execution_action_from_session(session, action_id)
        if isinstance(action, dict):
            action["runtime_slot_released_at"] = now
            session = _put_execution_action(session, action, select=False)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
        return session


def list_waiting_execution_actions(
    project_path: str,
    session_id: str,
) -> list[dict[str, Any]]:
    session = get_execution_session(project_path, session_id)
    if not session:
        return []
    rows = [
        dict(action)
        for action in list(session.get("actions") or [])
        if isinstance(action, dict)
        and str(action.get("status") or "").strip().lower() == "queued_resources"
    ]
    rows.sort(
        key=lambda item: (
            str(item.get("confirmed_at") or item.get("created_at") or ""),
            str(item.get("action_id") or ""),
        )
    )
    return rows


def update_execution_action_output_bundle(
    project_path: str,
    session_id: str,
    action_id: str,
    output_bundle: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(output_bundle, dict):
        raise ValueError("Execution action output bundle must be an object")
    with _SESSION_ACTION_LOCK:
        session = get_execution_session(project_path, session_id)
        if not session:
            raise ValueError(f"Execution session not found: {session_id}")
        action = _get_execution_action_from_session(session, action_id)
        if not isinstance(action, dict):
            raise ValueError("Execution action was not found")
        now = _utc_now()
        action["output_bundle"] = dict(output_bundle)
        action["updated_at"] = now
        session = _put_execution_action(session, action, select=True)
        session = _refresh_execution_session_rollup(session)
        session["updated_at"] = now
        session["last_activity_at"] = now
        _write_json_atomic(execution_session_file_path(project_path, session_id), session)
        return session


def begin_execution_step(
    project_path: str,
    session_id: str,
    *,
    title: str,
    code: str = "",
    summary: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    rows = list_execution_session_steps(project_path, session_id)
    now = _utc_now()
    stale_running = False
    for existing_row in rows:
        if str(existing_row.get("status") or "").strip().lower() != "running":
            continue
        existing_row["status"] = "interrupted"
        existing_row["finished_at"] = now
        if not str(existing_row.get("error") or "").strip():
            existing_row["error"] = "superseded by a newer execution step"
        if not str(existing_row.get("summary") or "").strip():
            existing_row["summary"] = "Interrupted because a newer execution step started"
        stale_running = True
    counter = _next_counter(rows)
    step_id = f"step_{counter:04d}"
    row = {
        "step_id": step_id,
        "counter": counter,
        "title": str(title or "").strip() or step_id,
        "status": "running",
        "attempt": 1,
        "code": str(code or ""),
        "summary": str(summary or "").strip(),
        "metadata": dict(metadata or {}),
        "started_at": now,
        "finished_at": None,
        "checkpoint_id": None,
        "error": "",
    }
    rows.append(row)
    session["status"] = "running"
    session["current_step_id"] = step_id
    session["step_counter"] = counter
    session["updated_at"] = now
    session["last_activity_at"] = now
    _write_json_atomic(execution_session_steps_path(project_path, session_id), rows)
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_step_safely(
        "execution.step.started",
        project_path,
        session,
        row,
    )
    if stale_running:
        log_warning("[ExecutionSession] Closed stale running step(s) before starting a new step:", session_id)
    return row


def _update_step_status(
    project_path: str,
    session_id: str,
    step_id: str,
    *,
    status: str,
    summary: str | None = None,
    error: str | None = None,
    checkpoint_id: str | None = None,
) -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    rows = list_execution_session_steps(project_path, session_id)
    target: dict[str, Any] | None = None
    for row in rows:
        if str(row.get("step_id") or "") == str(step_id):
            target = row
            break
    if target is None:
        raise ValueError(f"Execution step not found: {step_id}")
    now = _utc_now()
    target["status"] = status
    target["finished_at"] = now
    if summary is not None:
        target["summary"] = str(summary)
    if error is not None:
        target["error"] = str(error)
    if checkpoint_id is not None:
        target["checkpoint_id"] = str(checkpoint_id)
    session["status"] = "idle" if status == "success" else ("error" if status == "error" else status)
    session["current_step_id"] = None
    session["updated_at"] = now
    session["last_activity_at"] = now
    session["last_error"] = str(error or "") if status == "error" else ""
    _write_json_atomic(execution_session_steps_path(project_path, session_id), rows)
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_step_safely(
        "execution.step.succeeded" if status == "success" else "execution.step.failed",
        project_path,
        session,
        target,
    )
    return target


def complete_execution_step(
    project_path: str,
    session_id: str,
    step_id: str,
    *,
    summary: str = "",
    checkpoint_id: str | None = None,
) -> dict[str, Any]:
    return _update_step_status(
        project_path,
        session_id,
        step_id,
        status="success",
        summary=summary,
        checkpoint_id=checkpoint_id,
    )


def fail_execution_step(project_path: str, session_id: str, step_id: str, *, error: str, summary: str = "") -> dict[str, Any]:
    return _update_step_status(
        project_path,
        session_id,
        step_id,
        status="error",
        summary=summary,
        error=error,
    )


def record_execution_checkpoint(
    project_path: str,
    session_id: str,
    *,
    label: str,
    relative_path: str,
    metadata: dict[str, Any] | None = None,
    max_checkpoints: int | None = None,
) -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    normalized_relative_path = str(relative_path or "").replace("\\", "/").strip()
    if not normalized_relative_path:
        raise ValueError("Checkpoint path is required")
    now = _utc_now()
    next_counter = max(0, int(session.get("checkpoint_counter") or 0)) + 1
    checkpoint_id = f"ckpt_{next_counter:04d}"
    action_id, notebook_hash = _execution_action_checkpoint_binding(session)
    checkpoint_metadata = dict(metadata or {})
    if action_id:
        checkpoint_metadata["action_id"] = action_id
    if notebook_hash:
        checkpoint_metadata["notebook_hash"] = notebook_hash
    checkpoint = {
        "checkpoint_id": checkpoint_id,
        "label": str(label or "").strip() or checkpoint_id,
        "relative_path": normalized_relative_path,
        "action_id": action_id or None,
        "notebook_hash": notebook_hash or None,
        "metadata": checkpoint_metadata,
        "created_at": now,
    }
    kernel_state = _read_json(execution_session_kernel_state_path(project_path, session_id), {})
    checkpoints = kernel_state.get("checkpoints") if isinstance(kernel_state.get("checkpoints"), list) else []
    checkpoints.append(checkpoint)
    try:
        max_keep = int(max_checkpoints or 0)
    except Exception:
        max_keep = 0
    if max_keep > 0 and len(checkpoints) > max_keep:
        checkpoints = checkpoints[-max_keep:]
    kernel_state["checkpoints"] = checkpoints
    kernel_state["updated_at"] = now
    session["checkpoint_counter"] = next_counter
    session["updated_at"] = now
    session["last_activity_at"] = now
    execution_session_checkpoints_dir_path(project_path, session_id)
    _write_json_atomic(execution_session_kernel_state_path(project_path, session_id), kernel_state)
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    return checkpoint


def update_execution_session_kernel_state(
    project_path: str,
    session_id: str,
    *,
    loaded_objects: list[str] | None = None,
    working_dir: str | None = None,
    status: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    kernel_state = _read_json(execution_session_kernel_state_path(project_path, session_id), {})
    if not isinstance(kernel_state, dict):
        kernel_state = {}
    now = _utc_now()
    if loaded_objects is not None:
        kernel_state["loaded_objects"] = [str(item).strip() for item in loaded_objects if str(item).strip()]
    if working_dir is not None:
        kernel_state["working_dir"] = str(working_dir or "").strip() or "/workspace/project_data"
    if status is not None:
        kernel_state["status"] = str(status or "").strip()
    if metadata:
        kernel_state["metadata"] = _merge_kernel_metadata(kernel_state.get("metadata"), metadata)
    kernel_state["updated_at"] = now
    _write_json_atomic(execution_session_kernel_state_path(project_path, session_id), kernel_state)
    session["updated_at"] = now
    session["last_activity_at"] = now
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    return kernel_state


def _clear_dispatch_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    for key in (
        "last_dispatch_celery_id",
        "last_dispatch_requested_at",
        "last_dispatch_reason",
        "last_dispatch_step_index",
        "last_dispatch_step_title",
        "last_dispatch_status",
    ):
        metadata.pop(key, None)
    return metadata


def set_execution_session_status(
    project_path: str,
    session_id: str,
    *,
    status: str,
    last_error: str | None = None,
) -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    now = _utc_now()
    session["status"] = str(status or "").strip() or "idle"
    session["current_step_id"] = None
    session["updated_at"] = now
    session["last_activity_at"] = now
    if last_error is not None:
        session["last_error"] = str(last_error or "")
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        "execution.session.status_changed",
        project_path,
        session,
    )
    return session


def restart_execution_session(project_path: str, session_id: str, *, reason: str = "") -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    _mark_active_step_interrupted(project_path, session, status="interrupted", reason=(reason or "session restarted"))
    now = _utc_now()
    session["status"] = "idle"
    session["current_step_id"] = None
    session["updated_at"] = now
    session["last_activity_at"] = now
    session["last_error"] = ""
    metadata = dict(session.get("metadata") or {})
    if reason:
        metadata["last_restart_reason"] = str(reason)
    session["metadata"] = metadata
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    kernel_metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
    kernel_metadata.pop("active_planned_step_index", None)
    kernel_metadata.pop("active_planned_step_title", None)
    _clear_dispatch_metadata(kernel_metadata)
    kernel_state["metadata"] = kernel_metadata
    kernel_state["status"] = "idle"
    kernel_state["loaded_objects"] = []
    kernel_state["updated_at"] = now
    _write_json_atomic(execution_session_kernel_state_path(project_path, session_id), kernel_state)
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        "execution.session.restarted",
        project_path,
        session,
        reason=reason,
    )
    return session


def interrupt_execution_session(project_path: str, session_id: str, *, reason: str = "") -> dict[str, Any]:
    session = get_execution_session(project_path, session_id)
    if not session:
        raise ValueError(f"Execution session not found: {session_id}")
    _mark_active_step_interrupted(project_path, session, status="interrupted", reason=(reason or "session interrupted"))
    now = _utc_now()
    session["status"] = "interrupted"
    session["current_step_id"] = None
    session["updated_at"] = now
    session["last_activity_at"] = now
    session["last_error"] = str(reason or "")
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    kernel_metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
    kernel_metadata.pop("active_planned_step_index", None)
    kernel_metadata.pop("active_planned_step_title", None)
    _clear_dispatch_metadata(kernel_metadata)
    kernel_state["metadata"] = kernel_metadata
    kernel_state["status"] = "interrupted"
    kernel_state["updated_at"] = now
    _write_json_atomic(execution_session_kernel_state_path(project_path, session_id), kernel_state)
    _write_json_atomic(execution_session_file_path(project_path, session_id), session)
    _observe_session_safely(
        "execution.session.interrupted",
        project_path,
        session,
        reason=reason,
    )
    return session



def _latest_running_step(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in reversed(steps):
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "").strip().lower() == "running":
            return row
    return None


def build_execution_session_health(
    *,
    session: dict[str, Any],
    steps: list[dict[str, Any]],
    checkpoints: list[dict[str, Any]],
    kernel_state: dict[str, Any],
) -> dict[str, Any]:
    """Return a product-facing health state for an Execution Session.

    This avoids exposing raw Docker/Jupyter details as the primary user signal.
    Low-level diagnostics remain available in `server` and `kernel_metadata`;
    the `health` block tells the UI what the user can do next.
    """

    session_status = str(session.get("status") or "").strip().lower() or "idle"
    kernel_status = str(kernel_state.get("status") or "").strip().lower() or "idle"
    metadata = kernel_state.get("metadata") if isinstance(kernel_state.get("metadata"), dict) else {}
    try:
        server_pid = int(metadata.get("server_pid") or 0)
    except Exception:
        server_pid = 0
    has_server_pid = server_pid > 0
    running_step = _latest_running_step(steps)
    has_checkpoint = bool(checkpoints)
    last_error = str(session.get("last_error") or "").strip()

    state = "idle"
    severity = "info"
    reason = "Execution session exists but the persistent kernel is not currently active."
    user_message = "The execution session was created. Its persistent kernel will start automatically when execution begins."
    recommended_actions = ["start_kernel", "run_step", "restart_session"]

    if session_status == "running":
        if has_server_pid and running_step:
            state = "healthy"
            severity = "success"
            reason = "Session has an active runtime server and a running step."
            user_message = "The execution session is running and its kernel appears alive."
            recommended_actions = ["inspect", "interrupt"]
        else:
            state = "running_stale"
            severity = "warning"
            reason = "Session is marked running, but no live runtime server or running step is registered."
            user_message = "The session is marked as running, but runtime state may be stale. Inspect it before resuming or restarting."
            recommended_actions = ["inspect", "resume_from_checkpoint", "restart_session"] if has_checkpoint else ["inspect", "restart_session"]
    elif session_status in {"error", "interrupted"}:
        if has_checkpoint:
            state = "recoverable"
            severity = "warning"
            reason = f"Session ended with status {session_status}, but checkpoints are available."
            user_message = "The session was interrupted or failed. A checkpoint exists; try resuming from the latest one."
            recommended_actions = ["resume_from_checkpoint", "run_from_step", "restart_session"]
        else:
            state = "dead"
            severity = "error"
            reason = f"Session ended with status {session_status} and has no checkpoint."
            user_message = "The session was interrupted or failed, with no available checkpoint. Rerun the relevant steps or create a new session."
            recommended_actions = ["run_from_step", "restart_session", "new_session"]
    elif session_status == "idle":
        if has_server_pid and kernel_status in {"ready", "idle"}:
            state = "healthy"
            severity = "success"
            reason = "Session is idle and a runtime server is registered."
            user_message = "The session is idle. Its persistent kernel is available for reuse."
            recommended_actions = ["run_step", "inspect", "restart_session"]
        elif has_checkpoint:
            state = "recoverable"
            severity = "info"
            reason = "Session is idle without an active server, but checkpoints are available."
            user_message = "The session is idle. If the kernel is not running, restore a checkpoint or continue execution."
            recommended_actions = ["resume_from_checkpoint", "run_step", "restart_session"]
    elif session_status in {"terminated", "deleted"}:
        state = "dead"
        severity = "error"
        reason = f"Session is {session_status}."
        user_message = "The execution session has ended and cannot be reused. Create a new session."
        recommended_actions = ["new_session"]

    if last_error and state in {"dead", "recoverable", "running_stale"}:
        reason = f"{reason} Last error: {last_error[:500]}"

    return {
        "state": state,
        "severity": severity,
        "reason": reason,
        "user_message": user_message,
        "recommended_actions": recommended_actions,
        "signals": {
            "session_status": session_status,
            "kernel_status": kernel_status,
            "has_server_pid": has_server_pid,
            "has_running_step": bool(running_step),
            "has_checkpoint": has_checkpoint,
            "last_error": last_error or None,
        },
    }



def _recoverable_or_dead_from_health(health: dict[str, Any], *, reason: str, user_message: str) -> dict[str, Any]:
    signals = dict(health.get("signals") or {}) if isinstance(health.get("signals"), dict) else {}
    has_checkpoint = bool(signals.get("has_checkpoint"))
    out = dict(health)
    out["state"] = "recoverable" if has_checkpoint else "dead"
    out["severity"] = "warning" if has_checkpoint else "error"
    out["reason"] = reason
    out["user_message"] = user_message
    out["recommended_actions"] = (
        ["resume_from_checkpoint", "run_from_step", "restart_session"]
        if has_checkpoint
        else ["run_from_step", "restart_session", "new_session"]
    )
    out["signals"] = signals
    return out


def _parse_runtime_heartbeat(
    heartbeat: dict[str, Any] | None,
    *,
    now_ms: int,
    heartbeat_stale_ms: int,
) -> dict[str, Any]:
    if not heartbeat:
        return {
            "heartbeat_status": None,
            "heartbeat_age_ms": None,
            "heartbeat_stale": None,
        }
    try:
        heartbeat_updated_at = int(heartbeat.get("updated_at") or 0)
    except Exception:
        heartbeat_updated_at = 0
    heartbeat_age_ms = max(0, now_ms - heartbeat_updated_at) if heartbeat_updated_at > 0 else None
    return {
        "heartbeat_status": str(heartbeat.get("status") or "").strip() or None,
        "heartbeat_age_ms": heartbeat_age_ms,
        "heartbeat_stale": bool(
            heartbeat_age_ms is not None and heartbeat_age_ms > heartbeat_stale_ms
        ),
    }


def _mark_health_healthy(
    health: dict[str, Any],
    *,
    reason: str,
    user_message: str,
) -> None:
    health["state"] = "healthy"
    health["severity"] = "success"
    health["reason"] = reason
    health["user_message"] = user_message
    health["recommended_actions"] = ["run_step", "inspect", "interrupt"]


def apply_runtime_probe_to_execution_session_health(
    health: dict[str, Any],
    *,
    server_status: dict[str, Any] | None = None,
    runtime_probe: dict[str, Any] | None = None,
    runtime_error: str = "",
    heartbeat_stale_ms: int = 120_000,
) -> dict[str, Any]:
    """Overlay live runtime probe results onto static Execution Session health."""

    out = dict(health or {})
    signals = dict(out.get("signals") or {}) if isinstance(out.get("signals"), dict) else {}
    out["signals"] = signals
    now_ms = int(time.time() * 1000)

    if runtime_error:
        signals["runtime_error"] = str(runtime_error)[:1000]
        return _recoverable_or_dead_from_health(
            out,
            reason=f"Runtime probe failed: {str(runtime_error)[:500]}",
            user_message="Unable to probe the execution runtime. If the task was interrupted, restore a checkpoint or restart the session.",
        )

    if isinstance(server_status, dict):
        alive = server_status.get("alive")
        signals["runtime_server_alive"] = alive if isinstance(alive, bool) else None
        heartbeat = server_status.get("heartbeat") if isinstance(server_status.get("heartbeat"), dict) else None
        signals.update(
            _parse_runtime_heartbeat(
                heartbeat,
                now_ms=now_ms,
                heartbeat_stale_ms=heartbeat_stale_ms,
            )
        )

        if alive is False:
            return _recoverable_or_dead_from_health(
                out,
                reason="Runtime server PID is registered, but the process is not alive inside the Worker container.",
                user_message="The kernel process no longer exists. Restore a checkpoint, or restart the session and rerun the relevant steps.",
            )
        if signals.get("heartbeat_stale") is True:
            return _recoverable_or_dead_from_health(
                out,
                reason=f"Runtime heartbeat is stale ({signals.get('heartbeat_age_ms')} ms).",
                user_message="The session heartbeat timed out; its kernel may be stuck. Check the output first. If unresponsive, restore a checkpoint or restart the session.",
            )
        if alive is True:
            _mark_health_healthy(
                out,
                reason="Runtime probe confirmed the persistent kernel process is alive.",
                user_message="The runtime probe succeeded. The kernel is still alive.",
            )

    if isinstance(runtime_probe, dict):
        signals["runtime_probe_ok"] = True
        if str(runtime_probe.get("cwd") or "").strip():
            signals["runtime_cwd"] = str(runtime_probe.get("cwd") or "").strip()
        if str(runtime_probe.get("python_version") or "").strip():
            signals["python_version"] = str(runtime_probe.get("python_version") or "").strip()
        _mark_health_healthy(
            out,
            reason="Runtime probe executed successfully against the persistent kernel.",
            user_message="The session is reachable and its kernel responds to probes.",
        )

    return out


def build_execution_session_summary(
    project_path: str,
    session_id: str,
    *,
    refresh_dependencies: bool = True,
) -> dict[str, Any] | None:
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        return bound.tasks().session_view(session_id)
    session = get_execution_session(project_path, session_id)
    if not session:
        return None
    steps = list_execution_session_steps(project_path, session_id)
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    checkpoints = list_execution_session_checkpoints(project_path, session_id)
    metadata = kernel_state.get("metadata") if isinstance(kernel_state.get("metadata"), dict) else {}
    planned_steps = metadata.get("planned_steps") if isinstance(metadata.get("planned_steps"), list) else []
    last_completed_planned_step = None
    last_failed_planned_step = None
    resume_recommended_step = None
    last_dispatch = None

    active_planned_step_index: int | None = None
    try:
        raw_active_idx = metadata.get("active_planned_step_index")
        if raw_active_idx is not None and str(raw_active_idx).strip() != "":
            active_planned_step_index = int(raw_active_idx)
    except Exception:
        active_planned_step_index = None

    active_planned_step = None
    session_status = str(session.get("status") or "").strip().lower()
    if session_status == "running" and isinstance(active_planned_step_index, int) and active_planned_step_index > 0:
        candidate_idx = active_planned_step_index - 1
        if 0 <= candidate_idx < len(planned_steps):
            candidate = planned_steps[candidate_idx]
            if isinstance(candidate, dict):
                active_planned_step = {
                    "index": active_planned_step_index,
                    "title": str(candidate.get("title") or ""),
                    "goal": str(candidate.get("goal") or ""),
                }

    def _build_planned_step_snapshot(raw_index: Any, *, title_key: str) -> dict[str, Any] | None:
        try:
            index_value = int(raw_index)
        except Exception:
            return None
        if index_value <= 0:
            return None
        candidate_title = str(metadata.get(title_key) or "").strip()
        candidate_goal = ""
        candidate_idx = index_value - 1
        if 0 <= candidate_idx < len(planned_steps):
            candidate = planned_steps[candidate_idx]
            if isinstance(candidate, dict):
                candidate_title = candidate_title or str(candidate.get("title") or "").strip()
                candidate_goal = str(candidate.get("goal") or "").strip()
        if not candidate_title and not candidate_goal:
            return None
        return {
            "index": index_value,
            "title": candidate_title,
            "goal": candidate_goal,
        }

    last_completed_planned_step = _build_planned_step_snapshot(
        metadata.get("last_completed_planned_step_index"),
        title_key="last_completed_planned_step_title",
    )
    last_failed_planned_step = _build_planned_step_snapshot(
        metadata.get("last_failed_planned_step_index"),
        title_key="last_failed_planned_step_title",
    )
    resume_recommended_step = _build_planned_step_snapshot(
        metadata.get("resume_recommended_step_index"),
        title_key="resume_recommended_step_title",
    )
    last_dispatch_celery_id = str(metadata.get("last_dispatch_celery_id") or "").strip()
    last_dispatch_requested_at = str(metadata.get("last_dispatch_requested_at") or "").strip()
    if last_dispatch_celery_id or last_dispatch_requested_at:
        try:
            dispatch_step_index = int(metadata.get("last_dispatch_step_index") or 0)
        except Exception:
            dispatch_step_index = 0
        last_dispatch = {
            "celery_id": last_dispatch_celery_id or None,
            "requested_at": last_dispatch_requested_at or None,
            "reason": str(metadata.get("last_dispatch_reason") or "").strip() or None,
            "step_index": dispatch_step_index if dispatch_step_index > 0 else None,
            "step_title": str(metadata.get("last_dispatch_step_title") or "").strip() or None,
            "status": str(metadata.get("last_dispatch_status") or "").strip() or None,
        }

    last_step = steps[-1] if steps else None
    last_checkpoint = checkpoints[-1] if checkpoints else None
    if isinstance(last_checkpoint, dict):
        checkpoint_path = str(last_checkpoint.get("relative_path") or "").strip()
        if checkpoint_path and not str(last_checkpoint.get("path") or "").strip():
            last_checkpoint = {**last_checkpoint, "path": checkpoint_path}
    try:
        server_pid = int(metadata.get("server_pid") or 0)
    except Exception:
        server_pid = 0
    incremental_turn_counter = 0
    try:
        incremental_turn_counter = int(metadata.get("incremental_turn_counter") or 0)
    except Exception:
        incremental_turn_counter = 0
    last_incremental_turn = _normalize_last_incremental_turn(
        metadata.get("last_incremental_turn"),
        session_status=session_status,
        dispatch_status=str(metadata.get("last_dispatch_status") or ""),
    )
    health = build_execution_session_health(
        session=session,
        steps=steps,
        checkpoints=checkpoints,
        kernel_state=kernel_state,
    )
    session_metadata = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    replay_context = metadata.get("replay_context") if isinstance(metadata.get("replay_context"), dict) else {}
    task_id = str(
        session_metadata.get("task_id")
        or metadata.get("task_id")
        or replay_context.get("task_id")
        or ""
    ).strip()

    actions: list[dict[str, Any]] = []
    for raw_action in list(session.get("actions") or []):
        if not isinstance(raw_action, dict):
            continue
        projected_action = dict(raw_action)
        if projected_action.get("task_root_dir"):
            bundle_state = task_bundles.read_task(project_path, projected_action["action_id"])
            projected_action["delivery_version"] = task_bundles.delivery_version(bundle_state, projected_action)
            projected_action["run_history"] = [
                {k: v for k, v in run.items() if k not in {"actual_output_refs", "planned_output_refs"}}
                for run in task_bundles.history(project_path, projected_action['action_id'])
            ]
            projected_action["draft_plan_version"] = bundle_state.get("plan_version")
            projected_action["graph_baseline"] = task_bundles.task_graph_baseline(bundle_state, project_path=project_path)
            projected_action["has_pending_plan"] = bool(bundle_state.get("plan_hash") and bundle_state["plan_hash"] != task_bundles.plan_hash(projected_action))
            projected_action["task_file_error"] = bundle_state.get("file_error")
            projected_action["deleted"] = bool(bundle_state.get("deleted"))
            for key in ('merged_into_action_id', 'merged_sources', 'merge_review_status'):
                projected_action[key] = bundle_state.get(key)
            from backend.services.files.task_merge_service import view_action
            projected_action = view_action(projected_action, bundle_state)
        if refresh_dependencies:
            projected_action.update(
                dependency_readiness(project_path, projected_action)
            )
        from backend.services.files.file_location_service import view_paths
        projected_action['output_files'] = view_paths(project_path, projected_action.get('output_files'))
        if isinstance(projected_action.get('output_bundle'), dict) and 'files' in projected_action['output_bundle']:
            projected_action['output_bundle'] = {**projected_action['output_bundle'],
                'files': view_paths(project_path, projected_action['output_bundle'].get('files'))}
        actions.append(projected_action)
    selected_action_id = str(session.get("selected_action_id") or "").strip()
    current_action = next(
        (
            dict(action)
            for action in actions
            if str(action.get("action_id") or "").strip() == selected_action_id
        ),
        dict(actions[-1]) if actions else None,
    )

    return {
        "session_id": str(session.get("session_id") or ""),
        "task_id": task_id or None,
        "worker_id": int(session.get("worker_id") or 0),
        "specialist_instance_id": (
            str(session.get("specialist_instance_id") or "").strip() or None
        ),
        "worker_type": str(session.get("worker_type") or ""),
        "language": str(session.get("language") or ""),
        "schema_version": int(
            session.get("schema_version") or EXECUTION_SESSION_SCHEMA_VERSION
        ),
        "session_protocol": _infer_execution_session_protocol(session),
        "status": str(session.get("status") or ""),
        "current_step_id": session.get("current_step_id"),
        "last_activity_at": session.get("last_activity_at"),
        "last_error": str(session.get("last_error") or ""),
        "actions": actions,
        "active_action_ids": list(session.get("active_action_ids") or []),
        "selected_action_id": selected_action_id or None,
        "runtime_slots": _normalize_runtime_slots(session.get("runtime_slots")),
        "runtime_slot_capacity": int(
            session.get("runtime_slot_capacity") or _runtime_slot_capacity()
        ),
        "current_action": current_action,
        "health": health,
        "steps_total": len(steps),
        "checkpoints_total": len(checkpoints),
        "planned_steps_total": len(planned_steps),
        "planned_steps": planned_steps[:8],
        "plan_execution_mode": str(metadata.get("plan_execution_mode") or ""),
        "kernel_backend": str(metadata.get("kernel_backend") or metadata.get("server_backend") or "").strip() or None,
        "runtime_mode": str(metadata.get("runtime_mode") or "").strip() or None,
        "kernel_name": str(metadata.get("kernel_name") or "").strip() or None,
        "server": {
            "backend": str(metadata.get("server_backend") or "").strip() or None,
            "pid": (server_pid if server_pid > 0 else None),
            "runtime_dir": str(metadata.get("server_runtime_dir") or "").strip() or None,
            "log_path": str(metadata.get("server_log_path") or "").strip() or None,
        },
        "incremental_turn_counter": incremental_turn_counter if incremental_turn_counter > 0 else None,
        "last_incremental_turn": last_incremental_turn,
        "active_planned_step": active_planned_step,
        "last_completed_planned_step": last_completed_planned_step,
        "last_failed_planned_step": last_failed_planned_step,
        "resume_recommended_step": resume_recommended_step,
        "last_dispatch": last_dispatch,
        "last_step": {
            "step_id": last_step.get("step_id"),
            "title": last_step.get("title"),
            "status": last_step.get("status"),
            "summary": last_step.get("summary"),
        }
        if isinstance(last_step, dict)
        else None,
        "last_checkpoint": last_checkpoint,
    }


def _sanitize_kernel_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    out: dict[str, Any] = {}
    passthrough_keys = {
        "active_planned_step_index",
        "active_planned_step_title",
        "last_completed_planned_step_index",
        "last_completed_planned_step_title",
        "last_failed_planned_step_index",
        "last_failed_planned_step_title",
        "resume_recommended_step_index",
        "resume_recommended_step_title",
        "last_dispatch_celery_id",
        "last_dispatch_requested_at",
        "last_dispatch_reason",
        "last_dispatch_step_index",
        "last_dispatch_step_title",
        "last_dispatch_status",
        "last_restart_reason",
        "worker_name",
        "roster_entry_id",
        "created_via",
        "server_backend",
        "server_pid",
        "server_runtime_dir",
        "server_log_path",
        "incremental_turn_counter",
    }
    for key in passthrough_keys:
        if key in metadata and metadata.get(key) not in (None, ""):
            out[key] = metadata.get(key)
    planned_steps = metadata.get("planned_steps")
    if isinstance(planned_steps, list):
        out["planned_steps_total"] = len(planned_steps)
    incremental_turns = metadata.get("incremental_turns")
    if isinstance(incremental_turns, list):
        out["incremental_turns"] = [
            item
            for item in incremental_turns
            if isinstance(item, dict)
        ][-20:]
    last_incremental_turn = metadata.get("last_incremental_turn")
    if isinstance(last_incremental_turn, dict):
        out["last_incremental_turn"] = last_incremental_turn
    return out


def _normalize_last_incremental_turn(
    value: Any,
    *,
    session_status: str,
    dispatch_status: str = "",
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    turn = dict(value)
    turn_status = str(turn.get("status") or "").strip().lower()
    normalized_session = str(session_status or "").strip().lower()
    normalized_dispatch = str(dispatch_status or "").strip().lower()
    if turn_status == "running" and normalized_session != "running":
        if normalized_session in {"error", "failed"} or normalized_dispatch in {"failed", "error"}:
            turn["status"] = "error"
        elif normalized_session == "interrupted" or normalized_dispatch == "interrupted":
            turn["status"] = "interrupted"
        elif normalized_session in {"idle", "success", "completed"} or normalized_dispatch == "completed":
            turn["status"] = "completed"
    return turn


def build_execution_session_details(
    project_path: str,
    session_id: str,
    *,
    refresh_dependencies: bool = True,
) -> dict[str, Any] | None:
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        return bound.tasks().session_view(session_id)
    summary = build_execution_session_summary(
        project_path,
        session_id,
        refresh_dependencies=refresh_dependencies,
    )
    if not summary:
        return None
    session = get_execution_session(project_path, session_id)
    if not session:
        return None
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    raw_steps = list_execution_session_steps(project_path, session_id)
    raw_checkpoints = list_execution_session_checkpoints(project_path, session_id)
    loaded_objects = kernel_state.get("loaded_objects") if isinstance(kernel_state.get("loaded_objects"), list) else []
    metadata = kernel_state.get("metadata") if isinstance(kernel_state.get("metadata"), dict) else {}
    incremental_turn_counter = 0
    try:
        incremental_turn_counter = int(metadata.get("incremental_turn_counter") or 0)
    except Exception:
        incremental_turn_counter = 0
    incremental_turns = [
        row
        for row in (metadata.get("incremental_turns") or [])
        if isinstance(row, dict)
    ][-20:] if isinstance(metadata.get("incremental_turns"), list) else []
    last_incremental_turn = _normalize_last_incremental_turn(
        metadata.get("last_incremental_turn"),
        session_status=str(summary.get("status") or ""),
        dispatch_status=str(summary.get("last_dispatch", {}).get("status") if isinstance(summary.get("last_dispatch"), dict) else ""),
    )
    return {
        **summary,
        "created_at": session.get("created_at"),
        "updated_at": session.get("updated_at"),
        "working_dir": str(kernel_state.get("working_dir") or "").strip() or "/workspace/project_data",
        "runtime_mode": str(kernel_state.get("runtime_mode") or "").strip(),
        "loaded_objects": [str(item).strip() for item in loaded_objects if str(item).strip()],
        "kernel_metadata": _sanitize_kernel_metadata(metadata),
        "incremental_turn_counter": incremental_turn_counter if incremental_turn_counter > 0 else None,
        "last_incremental_turn": last_incremental_turn,
        "incremental_turns": incremental_turns,
        "steps": [
            {
                "step_id": str(row.get("step_id") or "").strip(),
                "counter": int(row.get("counter") or 0),
                "title": str(row.get("title") or "").strip(),
                "status": str(row.get("status") or "").strip(),
                "summary": str(row.get("summary") or "").strip(),
                "error": str(row.get("error") or "").strip(),
                "started_at": row.get("started_at"),
                "finished_at": row.get("finished_at"),
                "checkpoint_id": row.get("checkpoint_id"),
            }
            for row in raw_steps
            if isinstance(row, dict)
        ],
        "checkpoints": [
            {
                "checkpoint_id": str(row.get("checkpoint_id") or "").strip(),
                "label": str(row.get("label") or "").strip(),
                "path": str(row.get("path") or row.get("relative_path") or "").strip(),
                "output_path": str(row.get("output_path") or row.get("relative_path") or "").strip(),
                "created_at": row.get("created_at"),
            }
            for row in raw_checkpoints
            if isinstance(row, dict)
        ],
    }
