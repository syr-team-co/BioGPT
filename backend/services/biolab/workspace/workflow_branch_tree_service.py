from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from backend.services.biolab.workspace.workflow_run_bundle_service import (
    _project_key,
    _project_path_candidates,
    _read_json,
    _runtime_index_path,
    _write_json_atomic,
    load_latest_run_summary,
    load_run_graph_bundle,
)
from backend.services.biolab.workspace.workspace_paths import ensure_biolab_dir

DEFAULT_BRANCH = "main"
BRANCH_INDEX_FILE = "branches_index.json"


def _now_iso() -> str:
    return datetime.now().isoformat()


def _normalize_branch_name(value: Any) -> str:
    name = str(value or "").strip()
    if not name:
        return DEFAULT_BRANCH
    # Keep branch names Git-like but safe for JSON keys and URLs.
    cleaned = name.replace("\\", "/").strip("/")
    parts = [part.strip() for part in cleaned.split("/") if part.strip()]
    return "/".join(parts) or DEFAULT_BRANCH


def branch_index_path(project_path: str) -> str:
    base = ensure_biolab_dir(project_path)
    return os.path.join(base, BRANCH_INDEX_FILE) if base else ""


def _empty_index() -> dict[str, Any]:
    return {"current_branch": DEFAULT_BRANCH, "branches": {}}


def load_branch_index(project_path: str) -> dict[str, Any]:
    path = branch_index_path(project_path)
    payload = _read_json(path)
    if not isinstance(payload, dict):
        payload = _empty_index()
    branches = payload.get("branches")
    if not isinstance(branches, dict):
        branches = {}
    payload["branches"] = branches
    payload["current_branch"] = _normalize_branch_name(payload.get("current_branch") or DEFAULT_BRANCH)
    if DEFAULT_BRANCH not in branches:
        now = _now_iso()
        latest = load_latest_run_summary(project_path)
        latest_run_id = int((latest or {}).get("run_id") or 0) or None
        branches[DEFAULT_BRANCH] = {
            "name": DEFAULT_BRANCH,
            "parent_branch": None,
            "base_run_id": None,
            "latest_run_id": latest_run_id,
            "created_at": now,
            "updated_at": now,
        }
    return payload


def save_branch_index(project_path: str, index_payload: dict[str, Any]) -> None:
    path = branch_index_path(project_path)
    if not path:
        return
    _write_json_atomic(path, index_payload)


def get_branch_latest_run_id(project_path: str, branch_name: Any = None) -> int | None:
    branch = _normalize_branch_name(branch_name)
    index_payload = load_branch_index(project_path)
    item = (index_payload.get("branches") or {}).get(branch)
    if not isinstance(item, dict):
        return None
    try:
        run_id = int(item.get("latest_run_id") or 0)
    except Exception:
        run_id = 0
    return run_id if run_id > 0 else None


def create_or_update_branch(
    project_path: str,
    *,
    branch_name: Any,
    latest_run_id: int | None = None,
    base_run_id: int | None = None,
    parent_branch: Any = None,
) -> dict[str, Any]:
    branch = _normalize_branch_name(branch_name)
    parent = _normalize_branch_name(parent_branch) if parent_branch else None
    index_payload = load_branch_index(project_path)
    branches = index_payload.setdefault("branches", {})
    now = _now_iso()
    existing = branches.get(branch) if isinstance(branches.get(branch), dict) else None
    item = dict(existing or {})
    item.setdefault("name", branch)
    item.setdefault("created_at", now)
    if parent is not None:
        item["parent_branch"] = parent
    else:
        item.setdefault("parent_branch", None)
    if base_run_id is not None:
        item["base_run_id"] = int(base_run_id) if int(base_run_id) > 0 else None
    else:
        item.setdefault("base_run_id", None)
    if latest_run_id is not None:
        item["latest_run_id"] = int(latest_run_id) if int(latest_run_id) > 0 else None
    else:
        item.setdefault("latest_run_id", None)
    item["updated_at"] = now
    branches[branch] = item
    if not index_payload.get("current_branch"):
        index_payload["current_branch"] = branch
    save_branch_index(project_path, index_payload)
    return item


def create_branch(
    project_path: str,
    *,
    branch_name: Any,
    from_run_id: int | None = None,
    from_branch: Any = None,
) -> dict[str, Any]:
    parent_branch = _normalize_branch_name(from_branch) if from_branch else DEFAULT_BRANCH
    base_run_id = from_run_id
    if not base_run_id and from_branch:
        base_run_id = get_branch_latest_run_id(project_path, parent_branch)
    if not base_run_id:
        latest = load_latest_run_summary(project_path)
        base_run_id = int((latest or {}).get("run_id") or 0) or None
    return create_or_update_branch(
        project_path,
        branch_name=branch_name,
        latest_run_id=base_run_id,
        base_run_id=base_run_id,
        parent_branch=parent_branch,
    )


def attach_run_to_branch(
    project_path: str,
    *,
    run_id: int,
    branch_name: Any,
    parent_run_id: int | None = None,
) -> dict[str, Any]:
    branch = _normalize_branch_name(branch_name)
    index_payload = load_branch_index(project_path)
    existing = (index_payload.get("branches") or {}).get(branch)
    base_run_id = None
    parent_branch = None
    if isinstance(existing, dict):
        base_run_id = existing.get("base_run_id")
        parent_branch = existing.get("parent_branch")
    if base_run_id is None and parent_run_id:
        base_run_id = parent_run_id
    return create_or_update_branch(
        project_path,
        branch_name=branch,
        latest_run_id=int(run_id),
        base_run_id=int(base_run_id) if base_run_id else None,
        parent_branch=parent_branch,
    )


def list_branch_tree(project_path: str) -> dict[str, Any]:
    index_payload = load_branch_index(project_path)
    branches = list((index_payload.get("branches") or {}).values())

    runtime_index = _read_json(_runtime_index_path())
    by_run_id = runtime_index.get("by_run_id") if isinstance(runtime_index, dict) else {}
    if not isinstance(by_run_id, dict):
        by_run_id = {}
    project_keys = {_project_key(candidate) for candidate in _project_path_candidates(project_path)}

    runs: list[dict[str, Any]] = []
    for run_id_text, summary in by_run_id.items():
        if not isinstance(summary, dict):
            continue
        if _project_key(summary.get("project_path")) not in project_keys:
            continue
        try:
            run_id = int(run_id_text)
        except Exception:
            continue
        bundle = load_run_graph_bundle(run_id) or {}
        run_meta = bundle.get("run") if isinstance(bundle.get("run"), dict) else {}
        definition = bundle.get("definition") if isinstance(bundle.get("definition"), dict) else {}
        runs.append(
            {
                "run_id": run_id,
                "parent_run_id": run_meta.get("parent_run_id"),
                "branch_name": run_meta.get("branch_name") or DEFAULT_BRANCH,
                "state": run_meta.get("state") or summary.get("state"),
                "created_at": run_meta.get("created_at") or summary.get("created_at"),
                "started_at": run_meta.get("started_at") or summary.get("started_at"),
                "finished_at": run_meta.get("finished_at") or summary.get("finished_at"),
                "definition_id": definition.get("id") or summary.get("definition_id"),
                "definition_version": definition.get("definition_version"),
            }
        )
    runs.sort(key=lambda item: int(item.get("run_id") or 0))
    return {
        "current_branch": index_payload.get("current_branch") or DEFAULT_BRANCH,
        "branches": branches,
        "runs": runs,
    }
