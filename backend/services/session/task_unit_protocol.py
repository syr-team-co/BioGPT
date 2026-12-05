"""Compact current-work Plans; compatible decoding of historical deltas.

No status, version, output root or authorization is accepted from the model.
Publication paths are relative to the stable Task Unit root, not a Run folder.
"""
from copy import deepcopy
from pathlib import PurePosixPath

from jsonschema import Draft202012Validator

from .plan_submission_service import COMPACT_PLAN_SCHEMA, PLAN_SCHEMA, validate_submission

LIST_FIELDS = ("inputs", "expected_outputs", "completion_criteria", "specialist_plan", "target_milestone_ids")
PARTIAL = deepcopy(PLAN_SCHEMA)
PARTIAL.pop("required")
PARTIAL["minProperties"] = 1
LIST_PATCH = {"type": "object", "additionalProperties": False, "minProperties": 1,
              "properties": {k: deepcopy(PLAN_SCHEMA["properties"][k]) for k in LIST_FIELDS}}
for field in LIST_PATCH["properties"].values():
    field["minItems"] = 1
PUBLICATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "directory": {"type": "string", "description": "Final subfolder within this Task Unit, e.g. threshold_sensitivity; empty means its root. Never runs/ or revisions/."},
        "replace": {"type": "array", "maxItems": 100, "items": {"type": "string"}, "description": "Optional legacy replacement hints. New Runs can update ordinary files within their confirmed Task Unit result directory; File Service backs up replaced files automatically."},
        "remove": {"type": "array", "maxItems": 100, "items": {"type": "string"}, "description": "Exact Task Unit-relative files to retire with backups; never inferred from removed expected outputs."},
    },
}
DELTA_PROPOSAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "change_summary": {"type": "string", "minLength": 1, "maxLength": 2000},
        "execution_strategy": {"type": "string", "enum": ["reuse", "rebuild"]},
        "changes": {"type": "object", "additionalProperties": False, "minProperties": 1,
                    "properties": {"set": PARTIAL, "add": LIST_PATCH, "remove": LIST_PATCH}},
        "publication": PUBLICATION_SCHEMA,
    },
    "required": ["change_summary", "execution_strategy", "changes"],
}

# A Plan is one execution scope, not the Unit's cumulative inventory. Keep the
# old delta decoder for saved proposals, but expose only this compact protocol.
TASK_PROPOSAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "plan": deepcopy(COMPACT_PLAN_SCHEMA),
        "publication": PUBLICATION_SCHEMA,
    },
    "required": ["plan"],
}


def assemble_scope(proposal):
    compatible = deepcopy(proposal)
    if isinstance(compatible.get("plan"), dict):
        compatible["plan"].pop("operations", None)
    errors = list(Draft202012Validator(TASK_PROPOSAL_SCHEMA).iter_errors(compatible))
    if errors:
        raise ValueError("Invalid Task Plan: " + errors[0].message)
    plan = validate_submission({"plan": proposal["plan"]})
    policy = publication_policy(proposal.get("publication"))
    return {"plan": plan, "publication": policy, "scope_kind": "current_work",
            "change_summary": "\n".join(plan["specialist_plan"])[:2000], "execution_strategy": "reuse"}


def checked_path(value, *, empty=False):
    if empty and value == "":
        return ""
    if not isinstance(value, str) or not value or len(value) > 1000:
        raise ValueError("Use a nonempty Task Unit-relative path")
    parts = value.split("/")
    if (parts[0] == "outputs" or value.startswith("/") or "\\" in value or ":" in value or any(c in value for c in "*?[]")
            or any(p in {"", ".", "..", "runs", "revisions", "task_card.json", "contract.json", "run.json", "events.jsonl"}
                   or p.startswith(".") for p in parts)):
        raise ValueError("Use ordinary Task Unit-relative names, not absolute paths, runs/, revisions/ or control files")
    return str(PurePosixPath(value))


def publication_policy(value=None):
    value = deepcopy(value or {})
    errors = list(Draft202012Validator(PUBLICATION_SCHEMA).iter_errors(value))
    if errors:
        raise ValueError("Invalid result publication: " + errors[0].message)
    result = {"directory": checked_path(value.get("directory", ""), empty=True),
              "replace": list(dict.fromkeys(checked_path(p) for p in value.get("replace", []))),
              "remove": list(dict.fromkeys(checked_path(p) for p in value.get("remove", [])))}
    if set(result["replace"]) & set(result["remove"]):
        raise ValueError("A result cannot be both replaced and removed")
    return result


def checked_output_path(value):
    """Declared future directories accept a trailing slash; mutation paths do not."""
    return checked_path(value.rstrip("/"))


def assemble(proposal, previous):
    from backend.services.mapcore.store import canonical
    if len(canonical(proposal)) > 60000:
        raise ValueError("Task Unit change is too large")
    errors = list(Draft202012Validator(DELTA_PROPOSAL_SCHEMA).iter_errors(proposal))
    if errors:
        raise ValueError("Invalid Task Unit change: " + errors[0].message)
    plan = {k: deepcopy(v) for k, v in previous.items() if k in PLAN_SCHEMA["properties"]}
    # Stored Skill catalogs contain resolved display metadata; the model does
    # not have to re-emit it merely to change a plot or add an analysis.
    plan["planned_skills"] = [
        {"location": s.get("location") or s.get("skill_dir") or s.get("source_path"), "reason": s.get("reason", "")}
        for s in plan.get("planned_skills", [])
    ]
    changes = proposal["changes"]
    sets = changes.get("set", {})
    if any(k in sets for k in (*changes.get("add", {}), *changes.get("remove", {}))):
        raise ValueError("Choose set OR add/remove for each changed field")
    plan.update(deepcopy(sets))
    for field, removals in changes.get("remove", {}).items():
        if any(v not in plan.get(field, []) for v in removals):
            raise ValueError("Cannot remove an unknown item from " + field + "; read the current plan")
        plan[field] = [v for v in plan.get(field, []) if v not in removals]
    for field, additions in changes.get("add", {}).items():
        plan[field] = list(dict.fromkeys([*plan.get(field, []), *additions]))
    if any("specialist_plan" in changes.get(op, {}) for op in ("set", "add", "remove")):
        plan.pop("instruction", None)
    validated = validate_submission({"plan": plan})
    policy = publication_policy(proposal.get("publication"))
    for output in validated["expected_outputs"]:
        checked_output_path(output)
    # Distinct responsibilities: inputs identify existing project artifacts;
    # outputs name future files relative to publication.directory.
    if any(p.startswith(("runs/", "revisions/")) for p in validated["inputs"]):
        raise ValueError("Inputs must be project-relative or artifact:// IDs; keep the full existing Task Unit path")
    return {"change_summary": proposal["change_summary"], "execution_strategy": proposal["execution_strategy"],
            "plan": validated, "publication": policy, "changes": deepcopy(changes)}
