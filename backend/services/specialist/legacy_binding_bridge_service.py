from __future__ import annotations

import hashlib
import json
from typing import Any

from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.specialist.domain import ProjectSpecialistInstance
from backend.services.specialist.profile_registry_service import legacy_profile_id
from backend.services.specialist.specialist_system_service import specialist_system


def _get_specialist_system():
    return specialist_system


def _binding_roster_entry_id(project_path: str, worker_id: int, ordinal: int) -> str:
    source = f"{project_path}|{worker_id}|{ordinal}".encode("utf-8")
    return f"rw_sp_{hashlib.sha1(source).hexdigest()[:10]}"


def _positive_int(value: Any) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _find_task_node(plan_data: dict[str, Any], task_id: str | None) -> dict[str, Any] | None:
    target_task_id = str(task_id or "").strip()
    if not target_task_id:
        return None
    return next(
        (
            node
            for node in (plan_data.get("nodes") or [])
            if isinstance(node, dict) and str(node.get("id") or "").strip() == target_task_id
        ),
        None,
    )


def ensure_legacy_worker_project_instance(
    *,
    project_path: str,
    worker_record: Any,
    roster_entry_id: str | None = None,
    task_id: str | None = None,
) -> ProjectSpecialistInstance:
    """Bridge a legacy Worker roster binding to a stable Specialist instance."""
    from backend.services.mapcore.binding import resolve

    bound = resolve(project_path)
    worker_id = int(getattr(worker_record, "id", 0) or 0)
    if worker_id <= 0:
        raise ValueError("worker_record must have a positive ID")
    profile_id = legacy_profile_id(worker_id)
    worker_name = str(getattr(worker_record, "worker_name", "") or f"Specialist {worker_id}").strip()
    worker_type = str(getattr(worker_record, "worker_type", "") or "specialist").strip()
    persona_prompt = str(getattr(worker_record, "persona_prompt", "") or "").strip()

    plan_data = load_plan_json(project_path)
    plan = plan_data if isinstance(plan_data, dict) else None
    roster: list[dict[str, Any]] = []
    task_node: dict[str, Any] | None = None
    target: dict[str, Any] | None = None
    clean_roster_entry_id = str(roster_entry_id or "").strip()

    if plan is not None:
        plan_before = json.dumps(plan, ensure_ascii=False, sort_keys=True)
        raw_roster = plan.get("team_roster")
        roster = raw_roster if isinstance(raw_roster, list) else []
        task_node = _find_task_node(plan, task_id)
        if not clean_roster_entry_id and task_node is not None:
            clean_roster_entry_id = str(task_node.get("selected_roster_entry_id") or "").strip()
        if clean_roster_entry_id:
            target = next(
                (
                    item
                    for item in roster
                    if isinstance(item, dict)
                    and str(item.get("roster_entry_id") or "").strip() == clean_roster_entry_id
                ),
                None,
            )
        if target is None:
            if bound and clean_roster_entry_id:
                raise ValueError("The selected Specialist is no longer in the project team")
            matches = [item for item in roster
                       if isinstance(item, dict) and _positive_int(item.get("worker_id")) == worker_id]
            if bound and len(matches) > 1:
                raise ValueError("Choose a specific project Specialist roster entry")
            target = next(iter(matches), None)
        if bound and target is not None and _positive_int(target.get("worker_id")) != worker_id:
            raise ValueError("The selected Worker does not match the project Specialist")
        if target is None:
            target = {
                "worker_id": worker_id,
                "worker_name": worker_name,
                "worker_type": worker_type,
                "persona_prompt": persona_prompt,
                "binding_source": "specialist_bridge",
            }
            roster.append(target)
        if not clean_roster_entry_id:
            clean_roster_entry_id = str(target.get("roster_entry_id") or "").strip()
        if not clean_roster_entry_id:
            clean_roster_entry_id = _binding_roster_entry_id(project_path, worker_id, roster.index(target))
        target["roster_entry_id"] = clean_roster_entry_id

    existing_instance_id = ""
    if target is not None:
        existing_instance_id = str(target.get("specialist_instance_id") or "").strip()
    if not existing_instance_id and task_node is not None:
        existing_instance_id = str(task_node.get("selected_specialist_instance_id") or "").strip()

    instance = _get_specialist_system().ensure_instance(
        project_path=project_path,
        profile_id=profile_id,
        roster_entry_id=clean_roster_entry_id or None,
        specialist_name=worker_name,
        existing_instance_id=existing_instance_id or None,
    )

    if plan is not None and target is not None:
        target.update({
            "worker_id": worker_id,
            "worker_name": worker_name,
            "worker_type": worker_type,
            "persona_prompt": persona_prompt,
            "specialist_profile_id": instance.profile_id,
            "specialist_instance_id": instance.instance_id,
        })
        plan["team_roster"] = roster
        if task_node is not None and not bound:
            task_node.update({
                "selected_roster_entry_id": clean_roster_entry_id,
                "selected_worker_id": worker_id,
                "selected_worker_name": worker_name,
                "selected_specialist_profile_id": instance.profile_id,
                "selected_specialist_instance_id": instance.instance_id,
            })
        if json.dumps(plan, ensure_ascii=False, sort_keys=True) != plan_before:
            if bound:
                from backend.services.mapcore.views import save_team

                # A bridge updates roster identity, never historical task/run ownership.
                # The layout revision protects against a concurrent removal or rebind.
                save_team(bound, plan)
            else:
                save_plan_json(project_path, plan)
    return instance
