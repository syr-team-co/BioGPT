"""Typed plan submission contract. Cards are projections, never model-authored UI."""
from __future__ import annotations

from copy import deepcopy

from jsonschema import Draft202012Validator
from .plan_input_paths import INPUT_PATH_DESCRIPTION, normalize_input_paths
from .task_reference_service import REFERENCE_SOURCES_SCHEMA
from .execution_handoff_service import EVIDENCE_SOURCES_SCHEMA
from backend.services.mapcore.execution_semantics import SEMANTICS_SCHEMA, enabled as contract_v2_enabled, preserve_plan_fields


def _strings(minimum=0, maximum=50):
    return {"type": "array", "items": {"type": "string", "minLength": 1},
            "minItems": minimum, "maxItems": maximum}


PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 300},
        "operations": {"type": "array", "minItems": 1, "maxItems": 3, "uniqueItems": True,
                       "items": {"type": "string", "enum": ["first_run", "append", "modify", "remove"]}},
        "instruction": {"type": "string", "minLength": 1, "maxLength": 30000},
        "specialist_plan": _strings(1),
        "planned_skills": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"location": {"type": "string", "minLength": 1},
                           "reason": {"type": "string"}}, "required": ["location", "reason"]}},
        "code_provenance": {"type": "object", "additionalProperties": False,
            "properties": {
                "mode": {"type": "string", "enum": ["self_written", "referenced"]},
                "references": {"type": "array", "maxItems": 30, "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "source_type": {"type": "string", "enum": ["repository", "file", "skill", "documentation"]},
                        "location": {"type": "string", "minLength": 1},
                        "version": {"type": "string"}, "summary": {"type": "string"}},
                    "required": ["source_type", "location", "summary"]}}},
            "required": ["mode", "references"]},
        "inputs": {**_strings(), "description": INPUT_PATH_DESCRIPTION}, "expected_outputs": _strings(),
        "completion_criteria": _strings(), "target_milestone_ids": _strings(0, 20),
        "risk_level": {"type": "string", "enum": ["readonly", "standard", "mutating", "high"]},
        "execution_semantics": deepcopy(SEMANTICS_SCHEMA),
        "evidence_sources": deepcopy(EVIDENCE_SOURCES_SCHEMA),
    },
    "required": ["title", "specialist_plan", "inputs"],
}
# The model sees one concise plan, not a duplicate prose instruction. The
# validator still accepts old complete plans and persisted tool receipts.
COMPACT_PLAN_SCHEMA = deepcopy(PLAN_SCHEMA)
COMPACT_PLAN_SCHEMA["properties"] = {k: v for k, v in COMPACT_PLAN_SCHEMA["properties"].items()
                                    if k in {"title", "specialist_plan", "inputs", "expected_outputs", "planned_skills", "code_provenance", "execution_semantics", "evidence_sources"}}
COMPACT_PLAN_SCHEMA["required"] = ["title", "specialist_plan", "inputs"]
COMPACT_PLAN_SCHEMA["properties"]["specialist_plan"]["description"] = (
    "Concise execution scope. Do not repeat it in another instruction field. Use only as many steps as needed. "
    "Missing required packages may be installed and load-verified as normal Run setup. Do not plan an "
    "immediate missing-package blocker unless the researcher explicitly prohibits installation."
)
COMPACT_PLAN_SCHEMA["properties"]["expected_outputs"]["description"] = (
    "Main expected output files or folders, relative to the future task result directory, "
    "e.g. report.md, tables/summary.csv or plots/. Planned deliverables, not claims of existing files. "
    "List only major outputs; use an empty list if this work has no file deliverables."
)
TOOL_SPEC = {"type": "function", "function": {
    "name": "submit_plan",
    "description": (
        "Submit a NEW task's structured plan to the bound Specialist Execution Session. "
        "The UI automatically displays this saved plan for human confirmation; this is NOT execution "
        "or a handoff to another AI. Supply title, concise steps and inputs. "
        "Include planned_skills from the available catalog. code_provenance is internal execution provenance only; "
        "never use it for the user's Task Reference attachments and never duplicate a Skill path there. "
        "For user-designated reference code/text/images/files from Chat, include reference_sources; "
        "the server attaches their originals to the task's Reference alongside the plan. "
        "Do not require the user to paste them into the task card again. "
        "Planned Skills are not claims that they have already been used. "
        "The bound Specialist is assigned by the server. "
        "List the main expected output files/folders in expected_outputs for the pre-run preview. "
        "Keep the list short; no separate acceptance list is required. "
        "Inputs may include reference code paths. Do not enumerate every auxiliary file or repeat steps as prose. "
        "Do not supply task IDs, numbers, status, "
        "output root, dependencies or authorization: the server owns those. Output file names are "
        "relative to the future task directory. Only after a successful receipt may you say the plan "
        "is saved/ready for confirmation. Do NOT output hidden execution_action tags. One new plan "
        "per chat turn; retrying returns the same plan. Existing tasks can coexist. To modify an "
        "existing task use project_tasks plan_change/regenerate_plan, not submit_plan. "
        "Greetings/questions/lightweight inspection do not need a plan. Successful submission ends "
        "this chat turn immediately; the server supplies the saved task number. Include any "
        "Project Map review/flow proposals in the optional metadata arguments, not a later reply."),
    "parameters": {"type": "object", "properties": {"plan": COMPACT_PLAN_SCHEMA,
                   "reference_sources": REFERENCE_SOURCES_SCHEMA,
                   "project_map_review": {"type": "object"},
                   "project_flow_delta": {"type": "object"}},
                   "required": ["plan"], "additionalProperties": False},
}}

_TOOL_DEFINITION = deepcopy(TOOL_SPEC)

def model_tool_spec():
    """New candidates are opt-in; persisted v2 remains decodable when disabled."""
    result = deepcopy(_TOOL_DEFINITION)
    result["function"]["parameters"]["properties"]["plan"] = deepcopy(COMPACT_PLAN_SCHEMA)
    if not contract_v2_enabled():
        properties = result["function"]["parameters"]["properties"]["plan"]["properties"]
        properties.pop("execution_semantics", None)
        properties.pop("evidence_sources", None)
    else:
        result["function"]["description"] += (
            " Prefer execution_semantics for a new v2 Plan: separate exactly quoted user requirements, "
            "advisory analysis steps, assumptions still to verify, and delegated low-risk adjustments. "
            "Use empty requirements if there is no explicit quoted requirement; never turn your own assumption "
            "into user authority. Put uncertain population/quantity/denominator/unit/model interpretations in "
            "assumptions with a concrete data/source check, not a mandatory conversion or primary-analysis rule. "
            "Do not invent ambiguity or add an extra planning round when the user and data are clear. "
            "Include only relevant evidence_sources from the provided original receipt "
            "identities, not copied output or the whole Chat. Neither field grants execution or file permissions."
        )
    return result


TOOL_SPEC = model_tool_spec()


def validate_submission(arguments):
    """Native and JSON transports share validation, including forbidden authority fields."""
    schema = deepcopy(TOOL_SPEC["function"]["parameters"])
    schema["properties"]["plan"] = PLAN_SCHEMA
    errors = sorted(Draft202012Validator(schema).iter_errors(arguments),
                    key=lambda error: str(list(error.path)))
    if errors:
        error = errors[0]
        path = ".".join(str(part) for part in error.path) or "arguments"
        raise ValueError(f"Invalid submit_plan {path}: {error.message}")
    plan = preserve_plan_fields(arguments["plan"])
    if "first_run" in plan.get("operations", []) and plan["operations"] != ["first_run"]:
        raise ValueError("first_run cannot be combined with append/modify/remove")
    # Decode old receipts, but do not carry the retired classification into new Plans.
    plan.pop("operations", None)
    plan.setdefault("expected_outputs", [])
    plan.setdefault("completion_criteria", [])
    plan.setdefault("instruction", "\n".join(plan["specialist_plan"]))
    plan.setdefault("code_provenance", {"mode": "self_written", "references": []})
    plan.setdefault("risk_level", "standard")
    for key in ("title", "instruction"):
        if not plan[key].strip():
            raise ValueError(f"submit_plan requires non-empty {key}")
    for key in ("specialist_plan", "inputs", "expected_outputs", "completion_criteria"):
        if any(not item.strip() for item in plan[key]):
            raise ValueError(f"submit_plan {key} cannot contain blank items")
    if plan["code_provenance"]["mode"] == "referenced" and not plan["code_provenance"]["references"]:
        raise ValueError("Referenced code must identify at least one real reference")
    plan["inputs"] = normalize_input_paths(plan["inputs"])
    plan["execution_mode"] = "tool_loop"
    return plan
