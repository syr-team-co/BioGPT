from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from backend.services.biolab.worker.worker_registry_service import (
    RegistryWorker,
)
from backend.services.biolab.worker.worker_registry_service import (
    pick_best_global_worker as pick_best_global_worker_registry,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)


def _is_windows_abs_path(value: str) -> bool:
    text = str(value or "").strip()
    return bool(re.match(r"^[a-zA-Z]:[\\/]", text))


def _to_local_host_path(path: str) -> str:
    text = str(path or "").strip()
    match = re.match(r"^([a-zA-Z]):[\\/](.*)$", text)
    if not match:
        return text
    drive, rest = match.groups()
    rest_unix = rest.replace("\\", "/")
    return f"/mnt/{drive.lower()}/{rest_unix}"


def _normalize_folder(folder: str) -> str:
    raw = str(folder or "").strip()
    if not raw:
        return ""
    normalized = _to_local_host_path(raw) if _is_windows_abs_path(raw) else raw
    return os.path.abspath(normalized).replace("\\", "/").rstrip("/")


def _sanitize_worker_name(value: str) -> str:
    safe = re.sub(r"[^\w.-]+", "_", str(value or "").strip())
    return safe.strip("._") or "worker"


def project_scoped_worker_name(worker_type: str, project_path: str) -> str:
    base = _sanitize_worker_name(worker_type or "worker")
    norm_folder = _normalize_folder(project_path)
    if not norm_folder:
        return f"{base}@local"
    digest = hashlib.sha1(norm_folder.encode("utf-8")).hexdigest()[:10]
    return f"{base}@{digest}"


def _normalize_worker_key(value: str | None) -> str:
    return re.sub(r"[\s._-]+", "", str(value or "").strip().lower())


def _next_roster_entry_id(roster: list[dict[str, Any]]) -> str:
    existing = {
        str(item.get("roster_entry_id") or "").strip()
        for item in roster
        if isinstance(item, dict)
    }
    while True:
        candidate = f"rw_{hashlib.sha1(os.urandom(16)).hexdigest()[:10]}"
        if candidate not in existing:
            return candidate


def _find_node_binding(plan_data: dict[str, Any] | None, task_id: str | None) -> dict[str, Any] | None:
    if not isinstance(plan_data, dict):
        return None
    target_id = str(task_id or "").strip()
    if not target_id:
        return None
    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list):
        return None
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if str(node.get("id") or "").strip() != target_id:
            continue
        return node
    return None


def _find_roster_item(
    roster: list[dict[str, Any]],
    *,
    roster_entry_id: str | None = None,
    worker_id: int | str | None = None,
    worker_name: str | None = None,
    worker_type: str | None = None,
) -> dict[str, Any] | None:
    target_entry_id = str(roster_entry_id or "").strip()
    if target_entry_id:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if str(item.get("roster_entry_id") or "").strip() == target_entry_id:
                return item

    try:
        target_worker_id = int(worker_id or 0)
    except Exception:
        target_worker_id = 0
    target_type = _normalize_worker_key(worker_type)
    if target_worker_id > 0:
        for item in roster:
            if not isinstance(item, dict):
                continue
            try:
                item_worker_id = int(item.get("worker_id") or 0)
            except Exception:
                item_worker_id = 0
            if item_worker_id != target_worker_id:
                continue
            if not target_type or _normalize_worker_key(item.get("worker_type")) == target_type:
                return item

    target_name = str(worker_name or "").strip().lower()
    if target_name:
        for item in roster:
            if not isinstance(item, dict):
                continue
            item_name = str(item.get("worker_name") or "").strip().lower()
            if item_name != target_name:
                continue
            if not target_type or _normalize_worker_key(item.get("worker_type")) == target_type:
                return item

    if target_type:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if _normalize_worker_key(item.get("worker_type")) == target_type:
                return item
    return None


def find_project_roster_binding(
    *,
    project_path: str | None,
    worker_type: str,
    plan_data: dict[str, Any] | None = None,
    roster_entry_id: str | None = None,
    worker_id: int | str | None = None,
    worker_name: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any] | None:
    if plan_data is None and project_path:
        plan_data = load_plan_json(project_path)
    if not isinstance(plan_data, dict):
        return None
    roster = plan_data.get("team_roster")
    if not isinstance(roster, list):
        return None

    node_binding = _find_node_binding(plan_data, task_id)
    derived_entry_id = str(roster_entry_id or "").strip() or str((node_binding or {}).get("selected_roster_entry_id") or "").strip()
    derived_worker_id = worker_id
    if derived_worker_id in (None, "", 0, "0") and isinstance(node_binding, dict):
        derived_worker_id = node_binding.get("selected_worker_id")
    derived_worker_name = str(worker_name or "").strip() or str((node_binding or {}).get("selected_worker_name") or "").strip()
    derived_worker_type = str(worker_type or "").strip() or str((node_binding or {}).get("worker_type") or "").strip()

    return _find_roster_item(
        roster,
        roster_entry_id=derived_entry_id or None,
        worker_id=derived_worker_id,
        worker_name=derived_worker_name or None,
        worker_type=derived_worker_type or None,
    )


def pick_best_global_worker(
    session,
    *,
    worker_type: str,
    limit: int = 80,
) -> RegistryWorker | None:
    del session
    return pick_best_global_worker_registry(worker_type=worker_type, limit=limit)


def resolve_worker_name_for_project(
    *,
    worker_type: str,
    worker_name: str | None,
    worker_id: int | str | None,
    project_path: str | None,
) -> str:
    if worker_id and str(worker_id).strip() not in {"0", ""}:
        return str(worker_name or "").strip()
    name = str(worker_name or "").strip()
    if name and "@" in name:
        return name
    if not project_path:
        return name or f"Worker_{_sanitize_worker_name(worker_type)}"
    return project_scoped_worker_name(worker_type, project_path)


def ensure_plan_worker_binding(
    *,
    project_path: str,
    worker_type: str,
    worker_record: Any,
    persona_prompt: str,
    binding_source: str | None = None,
    roster_entry_id: str | None = None,
    task_id: str | None = None,
) -> bool:
    folder = str(project_path or "").strip()
    worker_type_clean = str(worker_type or "").strip()
    if not folder or not worker_type_clean or worker_record is None:
        return False

    worker_id = int(getattr(worker_record, "id", 0) or 0)
    if worker_id <= 0:
        return False

    worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() or f"Worker_{worker_type_clean}"
    persona = str(persona_prompt or "").strip() or f"You are a helpful expert in {worker_type_clean}."

    plan_data = load_plan_json(folder)
    if not isinstance(plan_data, dict):
        return False

    roster = plan_data.get("team_roster")
    if not isinstance(roster, list):
        roster = []

    changed = False
    node_binding = _find_node_binding(plan_data, task_id)
    resolved_entry_id = str(roster_entry_id or "").strip() or str((node_binding or {}).get("selected_roster_entry_id") or "").strip()

    target = _find_roster_item(
        roster,
        roster_entry_id=resolved_entry_id or None,
        worker_id=worker_id,
        worker_name=worker_name,
        worker_type=worker_type_clean,
    )

    if target is None:
        target = {
            "roster_entry_id": resolved_entry_id or _next_roster_entry_id(roster),
            "worker_type": worker_type_clean,
            "worker_name": worker_name,
            "persona_prompt": persona,
            "worker_id": worker_id,
            "binding_source": binding_source,
        }
        roster.append(target)
        changed = True
    else:
        if not str(target.get("roster_entry_id") or "").strip():
            target["roster_entry_id"] = resolved_entry_id or _next_roster_entry_id(roster)
            changed = True
        if str(target.get("worker_type") or "").strip() != worker_type_clean:
            target["worker_type"] = worker_type_clean
            changed = True
        if int(target.get("worker_id") or 0) != worker_id:
            target["worker_id"] = worker_id
            changed = True
        if str(target.get("worker_name") or "").strip() != worker_name:
            target["worker_name"] = worker_name
            changed = True
        if str(target.get("persona_prompt") or "").strip() != persona:
            target["persona_prompt"] = persona
            changed = True
        if binding_source and str(target.get("binding_source") or "").strip() != str(binding_source).strip():
            target["binding_source"] = binding_source
            changed = True

    if isinstance(node_binding, dict):
        bound_entry_id = str(target.get("roster_entry_id") or "").strip()
        if str(node_binding.get("selected_roster_entry_id") or "").strip() != bound_entry_id:
            node_binding["selected_roster_entry_id"] = bound_entry_id
            changed = True
        if int(node_binding.get("selected_worker_id") or 0) != worker_id:
            node_binding["selected_worker_id"] = worker_id
            changed = True
        if str(node_binding.get("selected_worker_name") or "").strip() != worker_name:
            node_binding["selected_worker_name"] = worker_name
            changed = True
        if str(node_binding.get("worker_type") or "").strip() != worker_type_clean:
            node_binding["worker_type"] = worker_type_clean
            changed = True

    if changed:
        plan_data["team_roster"] = roster
        save_plan_json(folder, plan_data)

    specialist_binding_added = False
    had_specialist_binding = bool(str(target.get("specialist_instance_id") or "").strip())
    try:
        from backend.services.specialist.legacy_binding_bridge_service import (
            ensure_legacy_worker_project_instance,
        )

        instance = ensure_legacy_worker_project_instance(
            project_path=folder,
            worker_record=worker_record,
            roster_entry_id=str(target.get("roster_entry_id") or "").strip() or None,
            task_id=task_id,
        )
        specialist_binding_added = bool(instance.instance_id) and not had_specialist_binding
    except Exception:
        # Compatibility rollout: legacy Worker binding remains valid even when
        # an old/corrupt project cannot materialize a Specialist instance yet.
        specialist_binding_added = False
    return changed or specialist_binding_added
