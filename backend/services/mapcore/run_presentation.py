"""Read-only, evidence-backed fields for a Run result card. No model calls."""
from copy import deepcopy

from sqlalchemy import select
from . import schema as db


def frozen_plan(store, conn, project_id, run):
    ref = run.get("contract_ref")
    if not ref:
        return {}
    row = store._entity(conn, project_id, "execution_contract", ref["entity_id"], revision=ref["revision"])
    return deepcopy(row["payload"]) if row else {}


def actual_resources(conn, project_id, run_id, plan, *, user_references=()):
    """Combine frozen user material with successful structured read receipts.

    Frozen references are provided for this Run, not proof they were adopted.
    Only successful structured reads prove a file was opened. Never substitute
    the Task's current references for the selected Run's frozen snapshot.
    """
    def normalize(path):
        return str(path or "").removeprefix("/workspace/project_data/").removeprefix("./")

    planned = {normalize(r.get("location") or r.get("locator")): r
               for r in ((plan.get("code_provenance") or {}).get("references") or []) if isinstance(r, dict)}
    skills = {normalize(s.get("location")): s
              for s in (plan.get("planned_skills") or []) if isinstance(s, dict)}
    refs, user_paths, used_skills = {}, {}, {}
    for reference in user_references or ():
        if not isinstance(reference, dict) or not reference.get("reference_id"):
            continue
        path = str(reference.get("mounted_path") or reference.get("path") or "")
        key = "file:" + normalize(path) if path else "text:" + reference["reference_id"]
        item = {
            "reference_id": reference["reference_id"], "path": path,
            "title": reference.get("name") or reference.get("original_name") or "User reference",
            "source_type": reference.get("source") or "user_reference",
            "origin": reference.get("origin") or "user",
            "provided": True, "usage_status": "provided",
        }
        for field in ("text", "purpose", "sha256", "source_message_id"):
            if field in reference:
                item[field] = deepcopy(reference[field])
        refs[key] = item
        if path:
            user_paths[normalize(path)] = key
    # Read only small call fields; large code/output payloads stay in trace storage.
    rows = conn.execute(select(
        db.tool_calls.c.call_id, db.tool_calls.c.payload["args"].label("args"),
        db.tool_calls.c.payload["exit_code"].label("exit_code"),
    ).where(db.tool_calls.c.project_id == project_id, db.tool_calls.c.run_id == run_id,
            db.tool_calls.c.status == "completed", db.tool_calls.c.payload["tool"].as_string().in_(["read_file", "read_specialist_file"]))
        .order_by(db.tool_calls.c.sequence)).mappings()
    for row in rows:
        if row["exit_code"] != 0:
            continue
        path = str((row["args"] or {}).get("path") or "")
        key = normalize(path)
        if not key:
            continue
        known = planned.get(key)
        skill = skills.get(key)
        if key in user_paths:
            item = refs[user_paths[key]]
            item.update(usage_status="read")
            item.setdefault("call_id", row["call_id"])
        if skill is not None:
            used_skills.setdefault(key, {"path": path, "skill_id": skill.get("skill_id"),
                "title": skill.get("display_name") or skill.get("skill_id") or path.split("/")[-2],
                "call_id": row["call_id"]})
            continue
        # Skill instructions are not code references. Only planned resources
        # with successful read receipts belong on this Run's result card.
        if known is None or known.get("source_type") == "skill" or path.endswith("/SKILL.md"):
            continue
        ref_key = "file:" + key
        if ref_key not in refs and len(refs) < 100:
            refs[ref_key] = {"path": path, "title": known.get("summary") or known.get("title") or "",
                             "source_type": known.get("source_type", "file"), "call_id": row["call_id"],
                             "usage_status": "read", "provided": False}
    return {"references": list(refs.values()), "skills": list(used_skills.values())}


def actual_references(conn, project_id, run_id, plan):
    return actual_resources(conn, project_id, run_id, plan)["references"]
