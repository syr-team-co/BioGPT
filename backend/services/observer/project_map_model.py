"""Small, deterministic Project Map views and incremental AI drafts.

Legacy phase/current_task/next_step remain readable in stored events, but are
not part of the active goal model. Completion authority stays with Observer.
"""
from copy import deepcopy


def milestone_focused(item: dict) -> bool:
    return item.get("status") != "completed" and (
        item.get("focused") is True if "focused" in item
        else item.get("status") == "in_progress"
    )


def project_map_view(source: dict | None) -> dict:
    source = source or {}
    return {
        "map_version": int(source.get("map_version") or 0),
        "direction": str(source.get("direction") or "").strip(),
        "milestones": [dict(deepcopy(item), focused=milestone_focused(item))
                       for item in source.get("milestones") or [] if isinstance(item, dict)],
    }


def merge_ai_project_map(candidate: dict, current_map: dict | None = None) -> dict:
    """Update is additive, not a replacement list. Omitted goals survive.

    A model cannot change the overall goal, erase an accepted goal, forge a
    completion claim, or assign an identity to a new goal. Users edit explicitly.
    """
    result = project_map_view(current_map)
    if not result["direction"]:
        result["direction"] = str(candidate.get("direction") or "").strip()
    milestones = result["milestones"]
    by_id = {str(item.get("milestone_id") or item.get("id")): item
             for item in milestones if item.get("milestone_id") or item.get("id")}
    key = lambda value: " ".join(str(value or "").split()).casefold()
    by_title = {key(item.get("title")): item for item in milestones}
    incoming = candidate.get("milestones") or []
    if not isinstance(incoming, list):
        raise ValueError("Project Map goals must be a list")
    for raw in incoming:
        item = raw if isinstance(raw, dict) else {"title": str(raw or "")}
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        existing = by_id.get(str(item.get("milestone_id") or item.get("id") or ""))
        if existing is None:
            existing = by_title.get(key(title))
        if existing is not None:
            if existing.get("status") in {"completed", "awaiting_user_acceptance"}:
                continue
            # Do not accidentally duplicate a different goal while renaming.
            if key(title) not in by_title or by_title[key(title)] is existing:
                by_title.pop(key(existing.get("title")), None)
                existing["title"] = title
            if item.get("status") in {"pending", "in_progress"}:
                existing["status"] = item["status"]
            if isinstance(item.get("focused"), bool):
                existing["focused"] = item["focused"]
        else:
            existing = {"title": title,
                        "status": item.get("status") if item.get("status") in {"pending", "in_progress"} else "pending",
                        "focused": item.get("focused") is True}
            milestones.append(existing)
        by_title[key(existing["title"])] = existing
    if len(milestones) > 100:
        raise ValueError("Project Map supports at most 100 goals; no goals were discarded")
    return result
