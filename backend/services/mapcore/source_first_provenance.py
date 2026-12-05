"""Opt-in admission checks against this Task's own immutable input history.

A v2 hash proves bytes have not changed, not that legacy truncated text was
ever a complete request. A human clicking Save on a model's draft is likewise
not independent evidence for the draft's unquoted scientific interpretation.
No filesystem access, new model round or mutation is needed for these checks.
"""
import hashlib

from sqlalchemy import select

from . import schema as db


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _proposal_keys(project_id, action_id):
    # Primary-key interval. Action IDs are server-issued; no wildcard matching.
    return (db.entities.c.project_id == project_id, db.entities.c.entity_type == "task_proposal",
            db.entities.c.entity_id >= action_id + ":", db.entities.c.entity_id < action_id + ";")


def require_bound_sources(conn, project_id, contract):
    aid, ref = contract["action_id"], contract["plan_ref"]
    original = contract["source_request"]
    ev = contract["requirement_evidence"]
    required = {_digest(original): {original}}
    for row in ev:
        if row["origin"] == "user_quote":
            required.setdefault(row["source_request_sha256"], set()).add(row["source_quote"])
    current_digest = _digest(original)
    earlier = {}

    def bind(digest, raw):
        if digest not in required or not isinstance(raw, str) or _digest(raw) != digest:
            return
        if not all(q in raw for q in required[digest]):
            return
        del required[digest]
        if digest != current_digest:
            # Partial quotes can invert negations, examples or quotations.
            # If the complete earlier wording will not fit the model projection,
            # retain a reference, not a selectively clipped apparent instruction.
            earlier[digest] = raw if len(raw) <= 4000 else None

    # A fresh v2 task has the exact source in both the initial Task and its
    # linked v2 Plan. An upgraded/migrated task may not have such a pair.
    v = db.versions.c
    def first(kind, entity_id, *fields, revision=1):
        return conn.execute(select(*fields).where(v.project_id == project_id, v.entity_type == kind,
            v.entity_id == entity_id, v.revision == revision)).first()
    task = first("task", aid, v.payload["source_request"].as_string(), v.payload["plan_ref"])
    initial_context = {}
    if task and isinstance(task[1], dict) and task[1].get("entity_id") == ref["entity_id"]:
        plan = first("task_plan", ref["entity_id"], v.payload["execution_context"],
                     revision=task[1]["revision"])
        initial_context = plan[0] if plan and isinstance(plan[0], dict) else {}
        if task[0] == initial_context.get("source_request") and isinstance(task[0], str):
            digest = _digest(task[0])
            if digest == initial_context.get("source_request_sha256"):
                bind(digest, task[0])
    p = db.entities.c.payload
    keys = _proposal_keys(project_id, aid)
    if required:
        # A proposal has its own source_request ONLY when the caller supplied
        # the original explicitly, not when a human edit inherited a v1 prefix.
        rows = conn.execute(select(p["execution_context"]["source_request_sha256"].as_string(),
            p["source_request"].as_string()).where(*keys,
            p["execution_context"]["source_request_sha256"].as_string().in_(required),
            p["source_request"].as_string().is_not(None)).distinct())
        for digest, raw in rows:
            bind(digest, raw)
    if required:
        raise ValueError("Source-first cannot verify the complete original request or an earlier quoted requirement. "
                         "Resubmit the full user wording in Chat or a new explicit intake; a legacy prefix is insufficient.")

    bounded, remaining = {}, 8000
    for digest, raw in sorted(earlier.items()):
        bounded[digest] = raw if raw is not None and len(raw) <= remaining else None
        remaining -= len(bounded[digest] or "")
    human = {row["requirement_id"]: row["text"] for row in ev if row["origin"] == "human_form"}
    if not human:
        return bounded
    # The editor can show a pending planner draft and older editors split/trim
    # multiline rows. Do not promote either into a human constraint just by
    # opening/saving a form. Fetch only requirement columns of this one task.
    def model_lines(rows):
        return {text.strip() for row in rows if row.get("origin") == "user_quote"
                for text in [row["text"], *row["text"].splitlines()]}
    inherited_model_text = model_lines(initial_context.get("requirements", []))
    human_saved = set()
    records = conn.execute(select(p["source"].as_string(), p["execution_context"]["requirements"])
                           .where(*keys).limit(65)).all()
    if len(records) > 64:
        raise ValueError("Source-first human edit history exceeds the bounded provenance check; restate the requirements in the original request.")
    for kind, rows in records:
        if not isinstance(rows, list):
            continue
        if kind == "specialist_chat":
            inherited_model_text.update(model_lines(rows))
        if kind == "human_edit":
            human_saved.update(row["requirement_id"] for row in rows if row["origin"] == "human_form")
    if any(rid not in human_saved or text.strip() in inherited_model_text for rid, text in human.items()):
        raise ValueError("Source-first cannot distinguish a saved planner paraphrase from an explicit human edit. "
                         "Remove the ambiguous form row and restate the intended constraint in the original request.")
    return bounded
