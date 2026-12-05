from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timezone
from typing import Any, Iterator

from backend.services.biolab.workspace.workspace_paths import (
    ARTIFACT_INDEX_DIR,
    CACHE_DIR,
    RECOVERY_DIR,
    REPORTS_DIR,
    RUNTIME_DIR,
    SESSIONS_DIR,
    STATE_DIR,
    STATE_FILE,
    TASKS_DIR,
    WORKSPACE_LAYOUT_VERSION,
    artifact_index_dir_path,
    biolab_dir,
    cache_dir_path,
    recovery_dir_path,
    reports_dir_path,
    runtime_dir_path,
    sessions_dir_path,
    state_file_path,
    state_snapshot_path,
    state_snapshots_dir_path,
    tasks_dir_path,
    workspace_manifest_path,
)

_log = logging.getLogger(__name__)
_thread_lock = threading.RLock()
_STATE_SCHEMA_VERSION = 1
_HISTORY_LIMIT = 20
_EVENT_LIMIT = 200
_KNOWN_DOCUMENTS = {
    "plan",
    "finding_summary",
    "scientific_findings",
    "sci_navi_state",
}


class WorkspaceStateConflict(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _raw_state_file_path(project_path: str) -> str:
    root = biolab_dir(project_path)
    return os.path.join(root, STATE_DIR, STATE_FILE) if root else ""


def workspace_state_exists(project_path: str) -> bool:
    path = _raw_state_file_path(project_path)
    return bool(path and os.path.isfile(path))


def _atomic_write_json(path: str, payload: Any) -> None:
    if not path:
        raise ValueError("JSON target path is required")
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=parent,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass


@contextlib.contextmanager
def _workspace_write_lock(project_path: str) -> Iterator[None]:
    state_path = state_file_path(project_path)
    lock_dir = os.path.dirname(state_path)
    if not lock_dir:
        raise ValueError("Invalid project path")
    os.makedirs(lock_dir, exist_ok=True)
    lock_path = os.path.join(lock_dir, ".write.lock")
    with _thread_lock:
        with open(lock_path, "a+", encoding="utf-8") as lock_fh:
            try:
                import fcntl

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass
            try:
                yield
            finally:
                try:
                    import fcntl

                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                except (ImportError, OSError):
                    pass


def _checksum(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _new_state(*, allow_legacy_import: bool) -> dict[str, Any]:
    now = _utc_now()
    return {
        "schema_version": _STATE_SCHEMA_VERSION,
        "revision": 0,
        "updated_at": now,
        "documents": {},
        "migration_checked": [] if allow_legacy_import else sorted(_KNOWN_DOCUMENTS),
        "events": [],
    }


def _read_json_object(path: str) -> dict[str, Any] | None:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _valid_state(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    if int(payload.get("schema_version") or 0) != _STATE_SCHEMA_VERSION:
        return False
    if not isinstance(payload.get("documents"), dict):
        return False
    if not isinstance(payload.get("migration_checked"), list):
        return False
    if not isinstance(payload.get("events"), list):
        return False
    try:
        if int(payload.get("revision") or 0) < 0:
            return False
    except (TypeError, ValueError):
        return False
    for document in payload["documents"].values():
        if not isinstance(document, dict):
            return False
        content = document.get("payload")
        if not isinstance(content, dict):
            return False
        if str(document.get("checksum") or "") != _checksum(content):
            return False
    return True


def _history_dir(project_path: str) -> str:
    path = os.path.join(state_snapshots_dir_path(project_path), "history")
    os.makedirs(path, exist_ok=True)
    return path


def _archive_state(project_path: str, state: dict[str, Any]) -> None:
    revision = int(state.get("revision") or 0)
    history_dir = _history_dir(project_path)
    target = os.path.join(history_dir, f"state.rev{revision:08d}.json")
    if not os.path.exists(target):
        _atomic_write_json(target, state)
    history = sorted(
        path
        for path in os.listdir(history_dir)
        if path.startswith("state.rev") and path.endswith(".json")
    )
    for filename in history[:-_HISTORY_LIMIT]:
        try:
            os.unlink(os.path.join(history_dir, filename))
        except OSError:
            pass


def _read_state_with_recovery(project_path: str) -> dict[str, Any] | None:
    path = _raw_state_file_path(project_path)
    if not path or not os.path.isfile(path):
        return None
    state = _read_json_object(path)
    if _valid_state(state):
        return state
    history_dir = os.path.join(os.path.dirname(path), "snapshots", "history")
    if os.path.isdir(history_dir):
        for filename in sorted(os.listdir(history_dir), reverse=True):
            if not filename.startswith("state.rev") or not filename.endswith(".json"):
                continue
            candidate = _read_json_object(os.path.join(history_dir, filename))
            if not _valid_state(candidate):
                continue
            _log.error("[workspace-state] restoring invalid state.json from %s", filename)
            _atomic_write_json(path, candidate)
            return candidate
    _log.error("[workspace-state] state.json is invalid and has no valid recovery snapshot: %s", path)
    return None


def _manifest_payload(existing: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(existing or {})
    payload.update(
        {
            "layout_version": WORKSPACE_LAYOUT_VERSION,
            "control_plane": f"{STATE_DIR}/{STATE_FILE}",
            "json_policy": "single_authority_with_read_only_projections",
            "directories": {
                STATE_DIR: "authoritative state.json and revisioned recovery snapshots",
                TASKS_DIR: "task contracts and task-scoped metadata",
                SESSIONS_DIR: "Sci-Navi and worker session records",
                ARTIFACT_INDEX_DIR: "artifact indexes; large artifacts remain outside .biolab",
                REPORTS_DIR: "report metadata and exports",
                RUNTIME_DIR: "ephemeral heartbeats, locks, and process state",
                RECOVERY_DIR: "recoverable project-local checkpoints",
                CACHE_DIR: "rebuildable cache data",
            },
        }
    )
    payload.setdefault("created_at", _utc_now())
    return payload


def initialize_workspace_layout(
    project_path: str,
    *,
    allow_legacy_import: bool = False,
) -> dict[str, str]:
    paths = {
        "tasks": tasks_dir_path(project_path),
        "sessions": sessions_dir_path(project_path),
        "artifacts": artifact_index_dir_path(project_path),
        "reports": reports_dir_path(project_path),
        "runtime": runtime_dir_path(project_path),
        "recovery": recovery_dir_path(project_path),
        "cache": cache_dir_path(project_path),
        "snapshots": state_snapshots_dir_path(project_path),
    }
    state_path = state_file_path(project_path)
    if not state_path:
        raise ValueError("Invalid project path")
    with _workspace_write_lock(project_path):
        if not os.path.exists(state_path):
            initial_state = _new_state(allow_legacy_import=allow_legacy_import)
            _atomic_write_json(state_path, initial_state)
            _archive_state(project_path, initial_state)
        elif not _valid_state(_read_state_with_recovery(project_path)):
            raise RuntimeError(f"Invalid workspace state cannot be initialized: {state_path}")
        manifest_path = workspace_manifest_path(project_path)
        existing_manifest = _read_json_object(manifest_path)
        next_manifest = _manifest_payload(existing_manifest)
        if existing_manifest != next_manifest:
            _atomic_write_json(manifest_path, next_manifest)
    return {"state": state_path, "manifest": workspace_manifest_path(project_path), **paths}


def _read_legacy_document(path: str) -> dict[str, Any] | None:
    return _read_json_object(path)


def _mark_migration_checked(project_path: str, document_name: str) -> None:
    with _workspace_write_lock(project_path):
        state = _read_state_with_recovery(project_path)
        if not _valid_state(state):
            raise RuntimeError("Workspace state is unavailable")
        checked = {str(item) for item in state.get("migration_checked") or []}
        if document_name in checked:
            return
        _archive_state(project_path, state)
        checked.add(document_name)
        state["migration_checked"] = sorted(checked)
        state["revision"] = int(state.get("revision") or 0) + 1
        state["updated_at"] = _utc_now()
        _atomic_write_json(state_file_path(project_path), state)
        _archive_state(project_path, state)


def load_workspace_document(
    project_path: str,
    document_name: str,
    *,
    legacy_path: str = "",
) -> dict[str, Any] | None:
    state = _read_state_with_recovery(project_path)
    if state is not None:
        document = state.get("documents", {}).get(document_name)
        if isinstance(document, dict) and isinstance(document.get("payload"), dict):
            return json.loads(json.dumps(document["payload"], ensure_ascii=False))
        checked = {str(item) for item in state.get("migration_checked") or []}
        if document_name in checked:
            return None
        legacy = _read_legacy_document(legacy_path)
        if legacy is None:
            _mark_migration_checked(project_path, document_name)
            return None
        save_workspace_document(
            project_path,
            document_name,
            legacy,
            compatibility_paths=[legacy_path] if legacy_path else [],
            event_type="legacy_migration",
        )
        return legacy

    legacy = _read_legacy_document(legacy_path)
    if legacy is None:
        return None
    try:
        initialize_workspace_layout(project_path, allow_legacy_import=True)
        save_workspace_document(
            project_path,
            document_name,
            legacy,
            compatibility_paths=[legacy_path] if legacy_path else [],
            event_type="legacy_migration",
        )
    except Exception as exc:
        _log.error("[workspace-state] failed to migrate %s: %s", document_name, exc)
    return legacy


def save_workspace_document(
    project_path: str,
    document_name: str,
    payload: dict[str, Any],
    *,
    compatibility_paths: list[str] | None = None,
    event_type: str = "write",
    expected_revision: int | None = None,
) -> int:
    if not project_path or not document_name or not isinstance(payload, dict):
        raise ValueError("project_path, document_name, and object payload are required")
    if document_name == 'plan':
        from backend.services.mapcore.binding import require_legacy
        require_legacy(project_path, 'Legacy canvas write')
    initialize_workspace_layout(
        project_path,
        allow_legacy_import=event_type == "legacy_migration",
    )
    snapshot = state_snapshot_path(project_path, document_name)
    projections = [snapshot, *(compatibility_paths or [])]
    content = json.loads(json.dumps(payload, ensure_ascii=False))
    content_checksum = _checksum(content)
    now = _utc_now()

    with _workspace_write_lock(project_path):
        state = _read_state_with_recovery(project_path)
        if not _valid_state(state):
            raise RuntimeError("Workspace state is unavailable")
        existing = state["documents"].get(document_name)
        current_revision = int((existing or {}).get("revision") or 0)
        if expected_revision is not None and int(expected_revision) != current_revision:
            raise WorkspaceStateConflict(
                f"{document_name} revision conflict: expected {expected_revision}, current {current_revision}"
            )
        if document_name == "plan" and isinstance(existing, dict):
            from backend.services.biolab.execution_action_projection_service import preserve_newer_action_lifecycles

            if preserve_newer_action_lifecycles(content, existing.get("payload") or {}):
                content_checksum = _checksum(content)
                # Callers publish their supplied plan after this save. Keep
                # those events consistent with the guarded durable payload.
                payload.clear()
                payload.update(json.loads(json.dumps(content, ensure_ascii=False)))
        if isinstance(existing, dict) and str(existing.get("checksum") or "") == content_checksum:
            for projection in dict.fromkeys(path for path in projections if path):
                if _read_json_object(projection) == content:
                    continue
                try:
                    _atomic_write_json(projection, content)
                except Exception as exc:
                    _log.error("[workspace-state] projection write failed for %s: %s", projection, exc)
            return current_revision
        revision = current_revision + 1
        _archive_state(project_path, state)
        state["documents"][document_name] = {
            "revision": revision,
            "checksum": content_checksum,
            "updated_at": now,
            "payload": content,
        }
        checked = {str(item) for item in state.get("migration_checked") or []}
        checked.add(document_name)
        state["migration_checked"] = sorted(checked)
        state["revision"] = int(state.get("revision") or 0) + 1
        state["updated_at"] = now
        events = [item for item in state.get("events") or [] if isinstance(item, dict)]
        events.append(
            {
                "document_name": document_name,
                "revision": revision,
                "checksum": content_checksum,
                "event_type": event_type,
                "created_at": now,
            }
        )
        state["events"] = events[-_EVENT_LIMIT:]
        _atomic_write_json(state_file_path(project_path), state)
        _archive_state(project_path, state)

        for projection in dict.fromkeys(path for path in projections if path):
            try:
                _atomic_write_json(projection, content)
            except Exception as exc:
                _log.error("[workspace-state] projection write failed for %s: %s", projection, exc)
        return revision


def delete_workspace_document(
    project_path: str,
    document_name: str,
    *,
    compatibility_paths: list[str] | None = None,
) -> bool:
    if document_name == 'plan':
        from backend.services.mapcore.binding import require_legacy
        require_legacy(project_path, 'Legacy canvas deletion')
    deleted = False
    if workspace_state_exists(project_path):
        with _workspace_write_lock(project_path):
            state = _read_state_with_recovery(project_path)
            if not _valid_state(state):
                raise RuntimeError("Workspace state is unavailable")
            if document_name in state["documents"]:
                _archive_state(project_path, state)
                state["documents"].pop(document_name, None)
                checked = {str(item) for item in state.get("migration_checked") or []}
                checked.add(document_name)
                state["migration_checked"] = sorted(checked)
                state["revision"] = int(state.get("revision") or 0) + 1
                state["updated_at"] = _utc_now()
                events = [item for item in state.get("events") or [] if isinstance(item, dict)]
                events.append(
                    {
                        "document_name": document_name,
                        "revision": 0,
                        "checksum": "",
                        "event_type": "delete",
                        "created_at": state["updated_at"],
                    }
                )
                state["events"] = events[-_EVENT_LIMIT:]
                _atomic_write_json(state_file_path(project_path), state)
                _archive_state(project_path, state)
                deleted = True
    projection_paths = [
        state_snapshot_path(project_path, document_name),
        *(compatibility_paths or []),
    ]
    for path in dict.fromkeys(item for item in projection_paths if item):
        try:
            if os.path.isfile(path):
                os.unlink(path)
                deleted = True
        except OSError:
            pass
    return deleted


def inspect_workspace_state(project_path: str) -> dict[str, Any]:
    state_path = _raw_state_file_path(project_path)
    if not state_path or not os.path.isfile(state_path):
        return {"exists": False, "state": state_path, "documents": []}
    state = _read_state_with_recovery(project_path)
    if not _valid_state(state):
        return {
            "exists": True,
            "state": state_path,
            "integrity": "error",
            "documents": [],
        }
    documents = []
    for name, document in sorted(state["documents"].items()):
        documents.append(
            {
                "name": name,
                "revision": int(document.get("revision") or 0),
                "checksum": str(document.get("checksum") or ""),
                "updated_at": str(document.get("updated_at") or ""),
            }
        )
    return {
        "exists": True,
        "state": state_path,
        "integrity": "ok",
        "revision": int(state.get("revision") or 0),
        "documents": documents,
    }
