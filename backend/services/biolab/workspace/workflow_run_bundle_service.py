from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.services.biolab.workspace.workspace_paths import (
    RUN_ARTIFACTS_FILE,
    RUN_EVENTS_FILE,
    RUN_FILE,
    run_events_path,
    run_file_path,
    runs_path,
)

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])


def _now_iso() -> str:
    return datetime.now().isoformat()


def _project_key(project_path: str) -> str:
    return str(project_path or "").strip().replace("\\", "/").rstrip("/").lower()


def _project_path_candidates(project_path: str) -> list[str]:
    raw = str(project_path or "").strip()
    if not raw:
        return []

    candidates: list[str] = []

    def _add(value: str) -> None:
        normalized = str(value or "").strip()
        if normalized and normalized not in candidates:
            candidates.append(normalized)

    _add(raw)
    _add(raw.replace("\\", "/"))
    _add(raw.replace("/", "\\"))
    try:
        _add(os.path.abspath(raw))
    except Exception:
        pass
    try:
        _add(os.path.realpath(raw))
    except Exception:
        pass

    normalized = raw.replace("\\", "/")
    win_match = re.match(r"^([a-zA-Z]):[\\/](.*)$", raw)
    unix_match = re.match(r"^/mnt/([a-zA-Z])/(.*)$", normalized)
    app_match = re.match(r"^/(?:app|workspace)/files(?:/(.*))?$", normalized)
    if win_match:
        drive, rest = win_match.groups()
        rest_unix = rest.replace("\\", "/")
        _add(f"/mnt/{drive.lower()}/{rest_unix}")
    elif unix_match:
        drive, rest = unix_match.groups()
        rest_windows = rest.replace("/", "\\")
        _add(f"{drive.upper()}:\\{rest_windows}")
        project_root_files = os.path.join(PROJECT_ROOT, "files").replace("\\", "/").rstrip("/")
        if normalized.lower().startswith(project_root_files.lower()):
            suffix = normalized[len(project_root_files):].lstrip("/")
            if suffix:
                _add(f"/app/files/{suffix}")
                _add(f"/workspace/files/{suffix}")
            else:
                _add("/app/files")
                _add("/workspace/files")
    elif app_match:
        suffix = str(app_match.group(1) or "").strip("/")
        host_path = os.path.join(PROJECT_ROOT, "files", *([part for part in suffix.split("/") if part] if suffix else []))
        _add(host_path)
        _add(host_path.replace("\\", "/"))

    cleaned: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = _project_key(candidate)
        if key and key not in seen:
            seen.add(key)
            cleaned.append(candidate)
    return cleaned


def _registry_root() -> str:
    path = os.path.join(PROJECT_ROOT, "instance", "biolab_registry")
    os.makedirs(path, exist_ok=True)
    return path


def _runtime_index_path() -> str:
    return os.path.join(_registry_root(), "runtime_runs_index.json")


def _write_json_atomic(path: str, payload: Any) -> None:
    if not path:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
    os.replace(tmp_path, path)


def _write_jsonl_atomic(path: str, rows: list[dict[str, Any]]) -> None:
    if not path:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp_path, path)


def _append_jsonl_rows(path: str, rows: list[dict[str, Any]]) -> None:
    """Append JSONL rows without rewriting the whole file.

    Workflow event/artifact logs can grow during long BioLab runs. Re-reading
    and atomically rewriting the full JSONL file on every append makes long
    tasks progressively slower. Appending keeps each write proportional to the
    new rows only.
    """
    if not path or not rows:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _last_jsonl_id(path: str) -> int:
    if not path or not os.path.exists(path):
        return 0
    last_id = 0
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            pos = fh.tell()
            buffer = bytearray()
            while pos > 0:
                pos -= 1
                fh.seek(pos)
                char = fh.read(1)
                if char == b"\n" and buffer:
                    break
                if char != b"\n":
                    buffer.extend(char)
            if buffer:
                line = bytes(reversed(buffer)).decode("utf-8", errors="ignore").strip()
                payload = json.loads(line)
                if isinstance(payload, dict):
                    last_id = int(payload.get("id") or 0)
    except Exception:
        rows = _read_jsonl(path)
        for row in rows:
            try:
                last_id = max(last_id, int(row.get("id") or 0))
            except Exception:
                continue
    return max(0, last_id)


def _read_json(path: str) -> Any:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _read_jsonl(path: str) -> list[dict[str, Any]]:
    if not path or not os.path.exists(path):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if isinstance(payload, dict):
                    rows.append(payload)
    except Exception:
        return []
    return rows


def _run_dir_name(run_id: int) -> str:
    try:
        safe_run_id = max(0, int(run_id))
    except Exception:
        safe_run_id = 0
    return f"run_{safe_run_id:06d}"


def _run_bundle_file_candidate(project_path: str, run_id: int, filename: str) -> str:
    base = runs_path(project_path)
    return os.path.join(base, _run_dir_name(run_id), filename) if base else ""


def _resolve_run_storage_project_path(project_path: str, run_id: int) -> str:
    for candidate in _project_path_candidates(project_path):
        candidate_file = _run_bundle_file_candidate(candidate, run_id, RUN_FILE)
        if candidate_file and os.path.exists(candidate_file):
            return candidate
    return str(project_path or "").strip()


def load_latest_run_summary(project_path: str) -> dict[str, Any] | None:
    index_payload = _read_json(_runtime_index_path())
    if not isinstance(index_payload, dict):
        return None
    latest_by_project = index_payload.get("latest_by_project")
    if not isinstance(latest_by_project, dict):
        return None
    matches: list[dict[str, Any]] = []
    for candidate in _project_path_candidates(project_path):
        summary = latest_by_project.get(_project_key(candidate))
        if isinstance(summary, dict):
            matches.append(summary)
    if not matches:
        return None
    matches.sort(key=lambda item: int(item.get("run_id") or 0), reverse=True)
    return matches[0]


def load_run_graph_bundle(run_id: int) -> dict[str, Any] | None:
    index_payload = _read_json(_runtime_index_path())
    if not isinstance(index_payload, dict):
        return None
    by_run_id = index_payload.get("by_run_id")
    if not isinstance(by_run_id, dict):
        return None
    summary = by_run_id.get(str(int(run_id)))
    if not isinstance(summary, dict):
        return None
    project_path = str(summary.get("project_path") or "").strip()
    if not project_path:
        return None
    resolved_project_path = _resolve_run_storage_project_path(project_path, int(run_id))
    payload = _read_json(_run_bundle_file_candidate(resolved_project_path, int(run_id), RUN_FILE))
    if isinstance(payload, dict):
        payload["_storage_project_path"] = resolved_project_path
        run_meta = payload.get("run")
        if isinstance(run_meta, dict):
            run_meta["project_path"] = resolved_project_path
    return payload if isinstance(payload, dict) else None


def load_run_artifacts_bundle(run_id: int, node_id: str | None = None) -> list[dict[str, Any]] | None:
    graph = load_run_graph_bundle(run_id)
    project_path = str((graph or {}).get("_storage_project_path") or ((graph or {}).get("run") or {}).get("project_path") or "").strip()
    if not project_path:
        return None
    rows = _read_jsonl(_run_bundle_file_candidate(project_path, int(run_id), RUN_ARTIFACTS_FILE))
    if node_id:
        rows = [row for row in rows if str(row.get("node_id") or "").strip() == str(node_id).strip()]
    return rows


def load_run_events_bundle(run_id: int, *, after_id: int | None = None, limit: int = 200) -> list[dict[str, Any]] | None:
    graph = load_run_graph_bundle(run_id)
    project_path = str((graph or {}).get("_storage_project_path") or ((graph or {}).get("run") or {}).get("project_path") or "").strip()
    if not project_path:
        return None
    rows = _read_jsonl(_run_bundle_file_candidate(project_path, int(run_id), RUN_EVENTS_FILE))
    if after_id is not None:
        rows = [row for row in rows if int(row.get("id") or 0) > int(after_id)]
    safe_limit = min(max(int(limit or 200), 1), 1000)
    return rows[:safe_limit]


def clear_project_run_bundles(project_path: str) -> dict[str, int]:
    target_keys = {_project_key(candidate) for candidate in _project_path_candidates(project_path)}
    index_payload = _read_json(_runtime_index_path())
    if not isinstance(index_payload, dict):
        index_payload = {}
    by_run_id = index_payload.get("by_run_id")
    latest_by_project = index_payload.get("latest_by_project")
    if not isinstance(by_run_id, dict):
        by_run_id = {}
    if not isinstance(latest_by_project, dict):
        latest_by_project = {}

    removed_run_ids: list[int] = []
    for run_id_str, summary in list(by_run_id.items()):
        if not isinstance(summary, dict):
            continue
        summary_key = _project_key(summary.get("project_path"))
        if summary_key not in target_keys:
            continue
        try:
            run_id = int(run_id_str)
        except Exception:
            continue
        removed_run_ids.append(run_id)
        by_run_id.pop(run_id_str, None)

    for project_key in list(latest_by_project.keys()):
        if project_key in target_keys:
            latest_by_project.pop(project_key, None)

    index_payload["by_run_id"] = by_run_id
    index_payload["latest_by_project"] = latest_by_project
    _write_json_atomic(_runtime_index_path(), index_payload)

    removed_dirs = 0
    for candidate in _project_path_candidates(project_path):
        runs_dir = runs_path(candidate)
        if not runs_dir or not os.path.isdir(runs_dir):
            continue
        try:
            shutil.rmtree(runs_dir)
            removed_dirs += 1
        except Exception:
            pass

    return {
        "run_count": len(removed_run_ids),
        "runs_dirs_deleted": removed_dirs,
    }


def sync_run_plan_bundle(
    project_path: str,
    plan_data: dict[str, Any],
    *,
    run_id: int | None = None,
    event_type: str | None = None,
    node_id: str | None = None,
    payload_json: dict[str, Any] | None = None,
) -> bool:
    if not isinstance(plan_data, dict):
        return False

    target_run_id = 0
    if isinstance(run_id, int) and run_id > 0:
        target_run_id = int(run_id)
    else:
        latest = load_latest_run_summary(project_path)
        if isinstance(latest, dict):
            try:
                target_run_id = int(latest.get("run_id") or 0)
            except Exception:
                target_run_id = 0
    if target_run_id <= 0:
        return False

    bundle = load_run_graph_bundle(target_run_id)
    if not isinstance(bundle, dict):
        return False

    old_nodes = bundle.get("nodes")
    old_node_map = {
        str(item.get("id") or "").strip(): item
        for item in (old_nodes or [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }

    plan_nodes = plan_data.get("nodes")
    if not isinstance(plan_nodes, list):
        plan_nodes = []

    # Safety: never let a roster-only/empty plan update erase an existing runtime
    # graph. Worker binding updates can legitimately touch only team_roster; if we
    # rewrite bundle.nodes from an empty plan here, the BioLab task cards disappear
    # after refresh.
    if not plan_nodes and old_node_map:
        source_plan = None
        definition = bundle.get("definition") if isinstance(bundle.get("definition"), dict) else {}
        if isinstance(definition, dict):
            candidate = definition.get("source_plan_json")
            if isinstance(candidate, dict) and isinstance(candidate.get("nodes"), list) and candidate.get("nodes"):
                source_plan = json.loads(json.dumps(candidate))
        if source_plan is None:
            source_plan = json.loads(json.dumps(plan_data))
            source_plan["nodes"] = [
                {
                    "id": node_id,
                    "label": item.get("label") or node_id,
                    "node_type": item.get("node_type") or "task",
                    "worker_type": item.get("worker_type") or "",
                    "instruction": item.get("instruction"),
                    "inputs": item.get("inputs") or [],
                    "outputs": item.get("outputs") or [],
                    "expected_outputs": item.get("expected_outputs") or [],
                    "output_dir": item.get("output_dir"),
                    "dependencies": item.get("dependencies") or [],
                    "selected_roster_entry_id": item.get("selected_roster_entry_id"),
                    "selected_worker_id": item.get("selected_worker_id"),
                    "selected_worker_name": item.get("selected_worker_name"),
                    "binding_locked": item.get("binding_locked"),
                }
                for node_id, item in old_node_map.items()
            ]
        if isinstance(plan_data.get("team_roster"), list):
            source_plan["team_roster"] = plan_data.get("team_roster")
        plan_data = source_plan
        plan_nodes = plan_data.get("nodes") if isinstance(plan_data.get("nodes"), list) else []

    next_nodes: list[dict[str, Any]] = []
    for raw in plan_nodes:
        if not isinstance(raw, dict):
            continue
        node_id_value = str(raw.get("id") or "").strip()
        if not node_id_value:
            continue
        prev = old_node_map.get(node_id_value) or {}
        worker_type = str(raw.get("worker_type") or "").strip()
        explicit_type = str(raw.get("node_type") or "").strip().lower()
        node_type = explicit_type or (
            "approval_gate" if worker_type.lower() in {"human", "approval", "review"} or "approve" in worker_type.lower() else "task"
        )
        next_nodes.append(
            {
                "id": node_id_value,
                "label": str(raw.get("label") or node_id_value),
                "node_type": node_type,
                "worker_type": worker_type,
                "instruction": raw.get("instruction"),
                "inputs": raw.get("inputs") or [],
                "outputs": raw.get("outputs") or [],
                "expected_outputs": raw.get("expected_outputs") or [],
                "output_dir": raw.get("output_dir"),
                "dependencies": raw.get("dependencies") or [],
                "selected_roster_entry_id": raw.get("selected_roster_entry_id"),
                "selected_worker_id": raw.get("selected_worker_id"),
                "selected_worker_name": raw.get("selected_worker_name"),
                "binding_locked": raw.get("binding_locked"),
                "state": prev.get("state", "UNKNOWN"),
                "attempt": prev.get("attempt", 0),
                "error_message": prev.get("error_message"),
            }
        )

    edges: list[dict[str, Any]] = []
    for raw in plan_nodes:
        if not isinstance(raw, dict):
            continue
        to_node = str(raw.get("id") or "").strip()
        if not to_node:
            continue
        for dep in (raw.get("dependencies") or []):
            dep_id = str(dep or "").strip()
            if not dep_id:
                continue
            edges.append({"from": dep_id, "to": to_node, "condition": None})

    roster = plan_data.get("team_roster")
    worker_bindings: list[dict[str, Any]] = []
    if isinstance(roster, list):
        for item in roster:
            if not isinstance(item, dict):
                continue
            worker_type = str(item.get("worker_type") or "").strip()
            if not worker_type:
                continue
            worker_bindings.append(
                {
                    "roster_entry_id": item.get("roster_entry_id"),
                    "worker_type": worker_type,
                    "worker_name": item.get("worker_name"),
                    "worker_id": item.get("worker_id"),
                    "binding_source": item.get("binding_source"),
                }
            )

    definition = bundle.get("definition")
    if not isinstance(definition, dict):
        definition = {}
        bundle["definition"] = definition
    definition["source_plan_json"] = json.loads(json.dumps(plan_data))
    bundle["nodes"] = next_nodes
    bundle["edges"] = edges
    bundle["worker_bindings"] = worker_bindings
    bundle["synced_at"] = _now_iso()

    if event_type:
        event_path = run_events_path(project_path, target_run_id)
        rows = _read_jsonl(event_path)
        next_event_id = max([int(row.get("id") or 0) for row in rows] + [0]) + 1
        rows.append(
            {
                "id": next_event_id,
                "run_id": target_run_id,
                "node_id": node_id,
                "event_type": event_type,
                "payload": payload_json or {},
                "created_at": _now_iso(),
            }
        )
        _write_jsonl_atomic(event_path, rows)

    _write_json_atomic(run_file_path(project_path, target_run_id), bundle)
    latest = load_latest_run_summary(project_path)
    if isinstance(latest, dict):
        latest["synced_at"] = _now_iso()
        latest["state"] = str(((bundle.get("run") or {}).get("state") or latest.get("state") or "")).strip()
        index_payload = _read_json(_runtime_index_path())
        if not isinstance(index_payload, dict):
            index_payload = {}
        by_run_id = index_payload.get("by_run_id")
        latest_by_project = index_payload.get("latest_by_project")
        if not isinstance(by_run_id, dict):
            by_run_id = {}
        if not isinstance(latest_by_project, dict):
            latest_by_project = {}
        by_run_id[str(target_run_id)] = latest
        for candidate in _project_path_candidates(project_path):
            latest_by_project[_project_key(candidate)] = latest
        index_payload["by_run_id"] = by_run_id
        index_payload["latest_by_project"] = latest_by_project
        _write_json_atomic(_runtime_index_path(), index_payload)
    return True
