from __future__ import annotations

import os
import re
import uuid
from collections import defaultdict
from typing import Any

from backend.services.biolab.worker.worker_registry_service import build_worker_complexity_map


def _normalize_worker_key(value: Any) -> str:
    return re.sub(r"[\s._-]+", "", str(value or "").strip().lower())


def _sanitize_worker_name(value: str) -> str:
    safe = re.sub(r"[^\w.-]+", "_", str(value or "").strip())
    return safe.strip("._") or "worker"


def _coerce_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _next_roster_entry_id(existing_ids: set[str]) -> str:
    while True:
        candidate = f"rw_{uuid.uuid4().hex[:10]}"
        if candidate not in existing_ids:
            existing_ids.add(candidate)
            return candidate


def _default_worker_name(worker_type: str, roster: list[dict[str, Any]]) -> str:
    base = f"Worker_{_sanitize_worker_name(worker_type)}"
    used = {
        str(item.get("worker_name") or "").strip().lower()
        for item in roster
        if isinstance(item, dict)
    }
    if base.lower() not in used:
        return base
    index = 2
    while True:
        candidate = f"{base}_{index}"
        if candidate.lower() not in used:
            return candidate
        index += 1


def _collect_roster(plan_data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(plan_data, dict):
        return []
    roster = plan_data.get("team_roster")
    if not isinstance(roster, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in roster:
        if not isinstance(item, dict):
            continue
        worker_type = str(item.get("worker_type") or "").strip()
        if not worker_type:
            continue
        cleaned.append(dict(item))
    return cleaned


def _find_old_roster_match(
    item: dict[str, Any],
    old_roster: list[dict[str, Any]],
    used_old_entry_ids: set[str],
) -> dict[str, Any] | None:
    target_worker_id = _coerce_int(item.get("worker_id"))
    target_type = _normalize_worker_key(item.get("worker_type"))
    target_name = str(item.get("worker_name") or "").strip().lower()

    if target_worker_id > 0:
        for old in old_roster:
            old_entry_id = str(old.get("roster_entry_id") or "").strip()
            if old_entry_id and old_entry_id in used_old_entry_ids:
                continue
            if _coerce_int(old.get("worker_id")) == target_worker_id:
                return old

    if target_type and target_name:
        for old in old_roster:
            old_entry_id = str(old.get("roster_entry_id") or "").strip()
            if old_entry_id and old_entry_id in used_old_entry_ids:
                continue
            if _normalize_worker_key(old.get("worker_type")) != target_type:
                continue
            if str(old.get("worker_name") or "").strip().lower() == target_name:
                return old
    return None


def _build_complexity_map(db_session, worker_ids: list[int]) -> dict[int, dict[str, int]]:
    del db_session
    if not worker_ids:
        return {}
    return build_worker_complexity_map(worker_ids)


def _is_worker_complex(worker_id: int, complexity_map: dict[int, dict[str, int]]) -> bool:
    if worker_id <= 0:
        return False
    stats = complexity_map.get(int(worker_id)) or {}
    package_threshold = max(20, int(os.getenv("BIOLAB_COMPLEX_WORKER_PACKAGE_THRESHOLD", "60")))
    critical_threshold = max(5, int(os.getenv("BIOLAB_COMPLEX_WORKER_CRITICAL_THRESHOLD", "15")))
    return (
        int(stats.get("package_count") or 0) >= package_threshold
        or int(stats.get("critical_count") or 0) >= critical_threshold
    )


def _normalize_roster(
    plan_data: dict[str, Any],
    existing_plan_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    roster_raw = _collect_roster(plan_data)
    old_roster = _collect_roster(existing_plan_data)

    used_ids: set[str] = set()
    used_old_entry_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for item in roster_raw:
        worker_type = str(item.get("worker_type") or "").strip()
        if not worker_type:
            continue
        next_item = dict(item)
        roster_entry_id = str(next_item.get("roster_entry_id") or "").strip()
        old_match = None
        if not roster_entry_id:
            old_match = _find_old_roster_match(next_item, old_roster, used_old_entry_ids)
            if old_match:
                roster_entry_id = str(old_match.get("roster_entry_id") or "").strip()
                if roster_entry_id:
                    used_old_entry_ids.add(roster_entry_id)
        else:
            # Also look up old_match by roster_entry_id for data restoration below
            old_match = next(
                (e for e in old_roster if isinstance(e, dict) and str(e.get("roster_entry_id") or "").strip() == roster_entry_id),
                None,
            )
        if not roster_entry_id or roster_entry_id in used_ids:
            roster_entry_id = _next_roster_entry_id(used_ids)
        else:
            used_ids.add(roster_entry_id)
        next_item["roster_entry_id"] = roster_entry_id

        worker_name = str(next_item.get("worker_name") or "").strip()
        if not worker_name:
            worker_name = _default_worker_name(worker_type, normalized)
            next_item["worker_name"] = worker_name
        persona_prompt = str(next_item.get("persona_prompt") or "").strip()
        if not persona_prompt:
            next_item["persona_prompt"] = f"You are a helpful expert in {worker_type}."

        worker_id = _coerce_int(next_item.get("worker_id"))
        if worker_id <= 0 and old_match is not None:
            # Restore worker_id from old match if LLM omitted it (LLM doesn't see worker_id in context)
            old_worker_id = _coerce_int(old_match.get("worker_id"))
            if old_worker_id > 0:
                worker_id = old_worker_id
        if worker_id > 0:
            next_item["worker_id"] = worker_id
        else:
            next_item.pop("worker_id", None)

        # Restore worker_name from old match if the LLM omitted it or changed it
        if old_match is not None:
            old_worker_name = str(old_match.get("worker_name") or "").strip()
            if old_worker_name and not str(next_item.get("worker_name") or "").strip():
                next_item["worker_name"] = old_worker_name

        binding_source = str(next_item.get("binding_source") or "").strip()
        if not binding_source:
            if old_match is not None:
                old_binding_source = str(old_match.get("binding_source") or "").strip()
                next_item["binding_source"] = old_binding_source or ("new" if worker_id <= 0 else "roster")
            else:
                next_item["binding_source"] = "new" if worker_id <= 0 else "roster"

        normalized.append(next_item)

    return normalized


def _find_roster_entry(
    roster: list[dict[str, Any]],
    *,
    roster_entry_id: str | None = None,
    worker_id: int | None = None,
    worker_type: str | None = None,
) -> dict[str, Any] | None:
    target_entry_id = str(roster_entry_id or "").strip()
    target_worker_id = int(worker_id or 0)
    target_key = _normalize_worker_key(worker_type)

    if target_entry_id:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if str(item.get("roster_entry_id") or "").strip() == target_entry_id:
                return item

    if target_worker_id > 0:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if _coerce_int(item.get("worker_id")) == target_worker_id:
                if not target_key or _normalize_worker_key(item.get("worker_type")) == target_key:
                    return item

    if target_key:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if _normalize_worker_key(item.get("worker_type")) == target_key:
                return item
    return None


def _spawn_placeholder_roster_entry(
    roster: list[dict[str, Any]],
    *,
    worker_type: str,
    roster_ids: set[str],
) -> dict[str, Any]:
    entry = {
        "roster_entry_id": _next_roster_entry_id(roster_ids),
        "worker_type": worker_type,
        "worker_name": _default_worker_name(worker_type, roster),
        "persona_prompt": f"You are a helpful expert in {worker_type}.",
        "binding_source": "new",
    }
    roster.append(entry)
    return entry


def ensure_plan_worker_assignments(
    plan_data: dict[str, Any],
    existing_plan_data: dict[str, Any] | None = None,
    *,
    db_session=None,
    skip_complexity_checks: bool = False,
) -> dict[str, int]:
    if not isinstance(plan_data, dict):
        return {"workers": 0, "bindings": 0, "spawned_workers": 0}
    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list):
        return {"workers": 0, "bindings": 0, "spawned_workers": 0}

    roster = _normalize_roster(plan_data, existing_plan_data)
    roster_ids = {
        str(item.get("roster_entry_id") or "").strip()
        for item in roster
        if isinstance(item, dict) and str(item.get("roster_entry_id") or "").strip()
    }
    complexity_map = {} if skip_complexity_checks else _build_complexity_map(
        db_session,
        [int(item.get("worker_id")) for item in roster if _coerce_int(item.get("worker_id")) > 0],
    )

    old_nodes_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(existing_plan_data, dict):
        for item in existing_plan_data.get("nodes") or []:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("id") or "").strip()
            if node_id:
                old_nodes_by_id[node_id] = item

    assignment_counts: dict[str, int] = defaultdict(int)
    bindings = 0
    spawned = 0

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id") or "").strip()
        worker_type = str(node.get("worker_type") or "").strip()
        if not worker_type:
            continue

        old_node = old_nodes_by_id.get(node_id)
        if isinstance(old_node, dict):
            if not str(node.get("selected_roster_entry_id") or "").strip() and str(old_node.get("selected_roster_entry_id") or "").strip():
                node["selected_roster_entry_id"] = old_node.get("selected_roster_entry_id")
            if _coerce_int(node.get("selected_worker_id")) <= 0 and _coerce_int(old_node.get("selected_worker_id")) > 0:
                node["selected_worker_id"] = _coerce_int(old_node.get("selected_worker_id"))
            if not str(node.get("selected_worker_name") or "").strip() and str(old_node.get("selected_worker_name") or "").strip():
                node["selected_worker_name"] = old_node.get("selected_worker_name")
            if "binding_locked" not in node and "binding_locked" in old_node:
                node["binding_locked"] = _coerce_bool(old_node.get("binding_locked"), default=False)

        candidate = _find_roster_entry(
            roster,
            roster_entry_id=str(node.get("selected_roster_entry_id") or "").strip() or None,
            worker_id=_coerce_int(node.get("selected_worker_id")) or None,
            worker_type=worker_type,
        )

        if candidate is None or _normalize_worker_key(candidate.get("worker_type")) != _normalize_worker_key(worker_type):
            node["binding_locked"] = False
            candidate = None

        same_type = [
            item for item in roster
            if _normalize_worker_key(item.get("worker_type")) == _normalize_worker_key(worker_type)
        ]
        has_bound_same_type = any(_coerce_int(item.get("worker_id")) > 0 for item in same_type)
        # All bound entries in the roster regardless of type — used as cross-type fallback
        # when the LLM used slightly different worker_type strings across turns.
        all_bound = [item for item in roster if _coerce_int(item.get("worker_id")) > 0]
        candidate_worker_id = _coerce_int(candidate.get("worker_id")) if candidate is not None else 0
        # Also reassign when candidate is unbound but there is exactly one bound worker
        # in the whole roster — handles type-string drift (e.g. scrna_qc_worker vs
        # scrna_qc_expert) where the user bound a worker under a slightly different name.
        has_sole_bound_fallback = candidate_worker_id <= 0 and not has_bound_same_type and len(all_bound) == 1
        node_status = str(node.get("status") or "").strip().lower()
        is_terminal_node = node_status in {"success", "succeeded", "completed", "error", "failed", "cancelled", "canceled"}
        should_reassign = (
            candidate is None
            or (candidate_worker_id <= 0 and has_bound_same_type)
            or has_sole_bound_fallback
            or (
                not is_terminal_node
                and not _coerce_bool(node.get("binding_locked"), False)
                and _is_worker_complex(candidate_worker_id, complexity_map)
            )
        )

        if should_reassign:
            viable = [
                item for item in same_type
                if not _is_worker_complex(_coerce_int(item.get("worker_id")), complexity_map)
            ]
            if not viable and has_sole_bound_fallback:
                # Cross-type fallback: use the sole bound worker even if its type string
                # doesn't exactly match — the user explicitly bound it for this project.
                viable = [
                    item for item in all_bound
                    if not _is_worker_complex(_coerce_int(item.get("worker_id")), complexity_map)
                ]
            if viable:
                viable.sort(key=lambda item: (assignment_counts.get(str(item.get("roster_entry_id") or ""), 0), _coerce_int(item.get("worker_id")) <= 0))
                candidate = viable[0]
            else:
                candidate = _spawn_placeholder_roster_entry(
                    roster,
                    worker_type=worker_type,
                    roster_ids=roster_ids,
                )
                spawned += 1

        candidate_entry_id = str(candidate.get("roster_entry_id") or "").strip()
        candidate_worker_id = _coerce_int(candidate.get("worker_id"))
        candidate_name = str(candidate.get("worker_name") or "").strip()

        if str(node.get("selected_roster_entry_id") or "").strip() != candidate_entry_id:
            node["selected_roster_entry_id"] = candidate_entry_id
            bindings += 1
        if candidate_worker_id > 0:
            if _coerce_int(node.get("selected_worker_id")) != candidate_worker_id:
                node["selected_worker_id"] = candidate_worker_id
                bindings += 1
        else:
            if "selected_worker_id" in node:
                node.pop("selected_worker_id", None)
                bindings += 1
        if str(node.get("selected_worker_name") or "").strip() != candidate_name:
            node["selected_worker_name"] = candidate_name
            bindings += 1
        if "binding_locked" not in node:
            node["binding_locked"] = False

        assignment_counts[candidate_entry_id] += 1

    # ── Prune orphan unbound roster entries ─────────────────────────────────
    # An "orphan" is an entry that has NO worker_id AND is not referenced by
    # any node's selected_roster_entry_id.  These accumulate when project planning
    # LLM uses a slightly different worker_type string across turns (e.g.
    # "scrna_qc_worker" vs "scrna_qc_expert"), causing bind_team to create a
    # NEW bound entry while the original unbound one is left behind.
    referenced_entry_ids: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            continue
        eid = str(node.get("selected_roster_entry_id") or "").strip()
        if eid:
            referenced_entry_ids.add(eid)

    cleaned_roster: list[dict[str, Any]] = []
    for item in roster:
        if not isinstance(item, dict):
            continue
        item_worker_id = _coerce_int(item.get("worker_id"))
        item_entry_id = str(item.get("roster_entry_id") or "").strip()
        is_bound = item_worker_id > 0
        is_referenced = item_entry_id in referenced_entry_ids
        if is_bound or is_referenced:
            cleaned_roster.append(item)
        # else: silently drop the orphan

    plan_data["team_roster"] = cleaned_roster
    return {"workers": len(cleaned_roster), "bindings": bindings, "spawned_workers": spawned}


def assign_node_to_worker(
    plan_data: dict[str, Any],
    *,
    node_id: str,
    roster_entry_id: str | None = None,
    worker_id: int | None = None,
    lock_binding: bool = True,
) -> bool:
    if not isinstance(plan_data, dict):
        return False
    nodes = plan_data.get("nodes")
    roster = plan_data.get("team_roster")
    if not isinstance(nodes, list) or not isinstance(roster, list):
        return False

    target_node = None
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if str(node.get("id") or "").strip() == str(node_id or "").strip():
            target_node = node
            break
    if target_node is None:
        return False

    # If the caller explicitly selected a roster entry or worker id, honor that
    # exact selection even when the worker_type differs from the task card.  The
    # WorkerCenter flow intentionally lets users pull any saved worker into the
    # project and bind it manually to a card.  Falling back to the node's current
    # worker_type here made cross-type selections silently resolve to the old
    # placeholder, so the API returned 200 while the UI appeared unable to select
    # the newly added worker.
    has_explicit_selection = bool(str(roster_entry_id or "").strip()) or int(worker_id or 0) > 0
    node_worker_type = str(target_node.get("worker_type") or "").strip() or None
    target_entry = _find_roster_entry(
        roster,
        roster_entry_id=roster_entry_id,
        worker_id=worker_id,
        worker_type=(None if has_explicit_selection else node_worker_type),
    )
    if target_entry is None:
        return False

    target_node["selected_roster_entry_id"] = str(target_entry.get("roster_entry_id") or "").strip()
    resolved_worker_id = _coerce_int(target_entry.get("worker_id"))
    if resolved_worker_id > 0:
        target_node["selected_worker_id"] = resolved_worker_id
    else:
        target_node.pop("selected_worker_id", None)
    target_node["selected_worker_name"] = str(target_entry.get("worker_name") or "").strip()
    target_node["worker_type"] = str(target_entry.get("worker_type") or target_node.get("worker_type") or "").strip()
    target_node["binding_locked"] = bool(lock_binding)
    return True


def normalize_plan_workers(
    plan_data: dict[str, Any],
    existing_plan_data: dict[str, Any] | None = None,
    *,
    db_session=None,
    max_workers: int = 3,
) -> dict[str, int]:
    del max_workers
    return ensure_plan_worker_assignments(
        plan_data,
        existing_plan_data,
        db_session=db_session,
    )
