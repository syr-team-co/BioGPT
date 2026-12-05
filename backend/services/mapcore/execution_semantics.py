"""Opt-in v2 execution meaning. No model, filesystem, DB or permission effects.

Candidate Plan fields never contain authorization or server version choices.
Legacy Plans/contracts are returned without adding defaults or rewriting hashes.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
import re

from jsonschema import Draft202012Validator


MAX_SOURCE_CHARS = 200_000
ADJUSTMENTS = ("implementation", "environment_setup", "presentation")
MATERIAL_CHANGES = frozenset({"population", "sample_filter", "deduplication", "endpoint", "denominator",
    "unit", "statistical_model", "effect_definition", "user_method", "input_scope", "output_scope"})
_TEXT = {"type": "string", "minLength": 1, "maxLength": 1600}
SEMANTICS_SCHEMA = {"type": "object", "additionalProperties": False,
    "properties": {
        "requirements": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"text": deepcopy(_TEXT), "source_quote": {"type": "string", "minLength": 1, "maxLength": 3000}},
            "required": ["text"]}},
        "advisory_steps": {"type": "array", "maxItems": 30, "items": deepcopy(_TEXT)},
        "assumptions": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"text": deepcopy(_TEXT), "check": deepcopy(_TEXT)}, "required": ["text"]}},
        "allowed_adjustments": {"type": "array", "maxItems": 3, "uniqueItems": True,
                                "items": {"type": "string", "enum": list(ADJUSTMENTS)}}},
    "description": "Opt-in execution meaning, not authorization. Quote each user requirement exactly from the originating user request. Model hypotheses are unverified. Only low-risk implementation/environment/presentation adjustments may be delegated; changing scientific scope or user-specified methods requires a new confirmed Plan.",
}


def enabled():
    return os.getenv("BIOGPT_CONTRACT_V2", "0").strip().lower() in {"1", "true", "yes", "on"}


def is_v2(plan):
    return isinstance(plan, dict) and "execution_semantics" in plan


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def validate_semantics(value):
    error = next(Draft202012Validator(SEMANTICS_SCHEMA).iter_errors(value), None)
    if error:
        raise ValueError("Invalid execution_semantics: " + error.message)
    if "\\u0000" in json.dumps(value):
        raise ValueError("NUL is not permitted in execution semantics")
    result = deepcopy(value)
    for field in ("requirements", "advisory_steps", "assumptions", "allowed_adjustments"):
        result.setdefault(field, [])
    for row in result["requirements"]:
        if not row["text"].strip() or ("source_quote" in row and not row["source_quote"].strip()):
            raise ValueError("Execution requirements and quotes cannot be blank")
    for row in result["assumptions"]:
        if not row["text"].strip() or ("check" in row and not row["check"].strip()):
            raise ValueError("Execution assumptions and checks cannot be blank")
    if any(not v.strip() for v in result["advisory_steps"]):
        raise ValueError("Advisory steps cannot be blank")
    if len(_canonical(result)) > 30_000:
        raise ValueError("Execution semantics are too large")
    return result


def preserve_plan_fields(plan, previous=None):
    """Older clients may omit v2 fields, but cannot silently erase them."""
    result = deepcopy(plan)
    previous = previous or {}
    if is_v2(previous):
        for field in ("execution_semantics", "evidence_sources"):
            if field not in result and field in previous:
                result[field] = deepcopy(previous[field])
    if "evidence_sources" in result and not is_v2(result):
        raise ValueError("Evidence handoff requires explicit execution_semantics")
    if is_v2(result):
        result["execution_semantics"] = validate_semantics(result["execution_semantics"])
    return result


def source_request(value, *, v2=False):
    raw = str(value or "")
    if not v2:
        return raw.strip()[:8000]
    if "\x00" in raw:
        raise ValueError("NUL is not permitted in the originating request")
    if len(raw) > MAX_SOURCE_CHARS:
        raise ValueError("Original request exceeds 200000 characters; attach the full source instead of truncating it")
    return raw if raw.strip() else ""


def compile_context(plan, *, source, actor, previous=None, handoff_bundle=None,
                    project_id="", specialist_id=""):
    """Compile server provenance only; receipt resolution is performed outside SQL.

    Only gateway code may supply handoff_bundle. The model's schema accepts source
    identifiers, never this server-owned object. An unchanged requirement may
    retain its already-bound provenance when the latest request only changes style.
    """
    if not is_v2(plan):
        if handoff_bundle is not None or plan.get("evidence_sources"):
            raise ValueError("Evidence handoff requires an opt-in v2 Plan")
        return None
    if not previous and not enabled():
        raise ValueError("Execution contract v2 is disabled for new or upgraded Plans")
    if actor.kind not in {"human", "specialist"}:
        raise ValueError("Only a bound Specialist or human may propose execution semantics")
    semantics = validate_semantics(plan["execution_semantics"])
    raw = source_request(source, v2=True)
    previous = validate_context(previous) if previous else None
    old = {_canonical({k: row[k] for k in ("text", "source_quote") if k in row}): row
           for row in (previous or {}).get("requirements", [])}
    requirements = []
    for row in semantics["requirements"]:
        key = _canonical(row)
        if key in old:
            requirements.append(deepcopy(old[key]))
            continue
        quote = row.get("source_quote", "")
        if actor.kind == "specialist" and (not quote.strip() or quote not in raw):
            raise ValueError("Every new Specialist requirement needs an exact quote of the bound user request")
        if quote and quote not in raw and actor.kind != "human":
            raise ValueError("Requirement source quote does not match the originating user request")
        requirements.append({**deepcopy(row),
            "requirement_id": "req_" + _sha_text(key)[:20],
            "origin": "human_form" if actor.kind == "human" else "user_quote",
            "source_request_sha256": _sha_text(raw), "source_chat_session_id": actor.chat_session_id})
    from backend.services.session.execution_handoff_service import validate_bundle
    bundle = handoff_bundle
    candidates = plan.get("evidence_sources", [])
    if bundle is None and previous and previous.get("evidence_sources") == candidates:
        bundle = previous.get("handoff_bundle")
    if candidates and bundle is None:
        raise ValueError("Resolve evidence_sources in the bound Chat before saving this Plan")
    if bundle is not None:
        bundle = validate_bundle(bundle, project_id=project_id, specialist_id=specialist_id)
        _check_bundle_candidates(candidates, bundle)
    result = {"schema_version": 2, "semantics": semantics, "requirements": requirements,
              "source_request": raw, "source_request_sha256": _sha_text(raw),
              "evidence_sources": deepcopy(candidates)}
    # Server-owned opt-in on a newly saved Plan, never a read-time migration.
    from .assumption_resolution import POLICY_FIELD, POLICY_VERSION
    if raw.strip() and os.getenv("BIOGPT_ASSUMPTION_RESOLUTION", "1").strip().lower() in {"1", "true", "yes", "on"}:
        result[POLICY_FIELD] = POLICY_VERSION
    if bundle is not None:
        result["handoff_bundle"] = deepcopy(bundle)
    return result


def validate_context(value):
    if not isinstance(value, dict) or value.get("schema_version") != 2:
        raise ValueError("Invalid server execution context")
    from .assumption_resolution import POLICY_FIELD, POLICY_VERSION
    if POLICY_FIELD in value and value[POLICY_FIELD] != POLICY_VERSION:
        raise ValueError("Unsupported assumption resolution policy")
    if set(value) - {"schema_version", "semantics", "requirements", "source_request", "source_request_sha256", "evidence_sources", "handoff_bundle", POLICY_FIELD}:
        raise ValueError("Unexpected server execution context field")
    result = deepcopy(value)
    result["semantics"] = validate_semantics(result["semantics"])
    if not isinstance(result.get("source_request"), str):
        raise ValueError("Original request must be retained as text")
    source_request(result["source_request"], v2=True)
    if _sha_text(result["source_request"]) != result.get("source_request_sha256"):
        raise ValueError("Original request digest mismatch")
    raw_requirements = result.get("requirements")
    if not isinstance(raw_requirements, list) or len(raw_requirements) != len(result["semantics"]["requirements"]):
        raise ValueError("Requirement provenance is incomplete")
    for candidate, bound in zip(result["semantics"]["requirements"], raw_requirements):
        if (not isinstance(bound, dict)
                or set(bound) - {"text", "source_quote", "requirement_id", "origin", "source_request_sha256", "source_chat_session_id"}
                or {k: bound[k] for k in ("text", "source_quote") if k in bound} != candidate
                or bound.get("origin") not in {"user_quote", "human_form"}
                or not re.fullmatch(r"[a-f0-9]{64}", str(bound.get("source_request_sha256", "")))
                or bound.get("requirement_id") != "req_" + _sha_text(_canonical(candidate))[:20]
                or not isinstance(bound.get("source_chat_session_id"), str)):
            raise ValueError("Requirement provenance mismatch")
        if bound["origin"] == "user_quote" and (not bound.get("source_quote") or
                (bound["source_request_sha256"] == result["source_request_sha256"] and bound["source_quote"] not in result["source_request"])):
            raise ValueError("Requirement source quote is missing or mismatched")
    from backend.services.session.execution_handoff_service import EVIDENCE_SOURCES_SCHEMA
    error = next(Draft202012Validator(EVIDENCE_SOURCES_SCHEMA).iter_errors(result.get("evidence_sources")), None)
    if error:
        raise ValueError("Invalid bound evidence candidates: " + error.message)
    if "handoff_bundle" in result:
        from backend.services.session.execution_handoff_service import validate_bundle
        validate_bundle(result["handoff_bundle"])
        _check_bundle_candidates(result["evidence_sources"], result["handoff_bundle"])
    elif result["evidence_sources"]:
        raise ValueError("Evidence candidates have no compiled server bundle")
    return result


def _check_bundle_candidates(candidates, bundle):
    if len(bundle.get("facts", [])) != len(candidates):
        raise ValueError("Compiled evidence does not match the declared source candidates")
    for candidate, fact in zip(candidates, bundle["facts"]):
        # A server-resolved tool source adds the canonical Chat turn identity.
        # An omitted candidate identity is not a mismatch, an explicit one is.
        ref = fact.get("source_ref", {})
        proposed_ref = deepcopy(candidate["source_ref"])
        if proposed_ref.get("kind") == "user" and proposed_ref.get("message_id") == "current":
            # The server Chat bridge resolves this one explicit alias against
            # the current bound human message, never an arbitrary model path.
            proposed_ref.pop("message_id")
        if (candidate.get("claim") != fact.get("claim")
                or any(ref.get(k) != v for k, v in proposed_ref.items())
                or candidate.get("kind", "observation") != fact.get("kind")
                or ("value" in candidate and candidate["value"] != fact.get("value"))):
            raise ValueError("Compiled evidence differs from the declared source candidates")


def contract_extension(context, *, inherited_contract=None):
    if context is None:
        return {}
    context = validate_context(context)
    inherited = inherited_contract or {}
    if inherited and inherited.get("contract_schema_version") != 2:
        raise ValueError("A v2 continuation cannot silently reinterpret a legacy contract")
    if inherited:
        validate_contract(inherited)
        if inherited.get("execution_semantics") != context["semantics"]:
            raise ValueError("Continuation semantics differ from the source Run")
    engine = inherited.get("execution_engine_version") if inherited else (
        "shared-v1" if os.getenv("BIOGPT_AGENT_KERNEL_V2", "0").strip().lower() in {"1", "true", "yes", "on"} else "legacy")
    if engine not in {"legacy", "shared-v1"}:
        raise ValueError("Unsupported bound execution engine")
    result = {"contract_schema_version": 2, "execution_engine_version": engine,
              "tool_policy_version": inherited.get("tool_policy_version", "task-v2"),
              "context_projection_version": inherited.get("context_projection_version", "contract-v2"),
              "execution_semantics": deepcopy(context["semantics"]),
              "requirement_evidence": deepcopy(context["requirements"]),
              "source_request_ref": {"sha256": context["source_request_sha256"],
                                     "size_bytes": len(context["source_request"].encode("utf-8")), "complete": True}}
    if "handoff_bundle" in context:
        result["handoff_bundle"] = deepcopy(context["handoff_bundle"])
    from .assumption_resolution import POLICY_FIELD
    # Absence on an inherited contract is meaningful: old Resume stays old.
    policy_source = inherited if inherited else context
    if POLICY_FIELD in policy_source:
        result[POLICY_FIELD] = policy_source[POLICY_FIELD]
    return result


def validate_contract(contract):
    """Read old contracts unchanged; fail closed on unknown persisted v2 policy."""
    from backend.services.runtime.execution_profile import validate_contract_profile
    validate_contract_profile(contract)
    if "contract_schema_version" not in contract:
        return contract
    if (contract.get("contract_schema_version") != 2
            or contract.get("execution_engine_version") not in {"legacy", "shared-v1"}
            or contract.get("tool_policy_version") != "task-v2"
            or contract.get("context_projection_version") != "contract-v2"):
        raise ValueError("Unsupported frozen execution policy version")
    context = {"schema_version": 2, "semantics": contract.get("execution_semantics"),
               "requirements": contract.get("requirement_evidence"),
               "source_request": contract.get("source_request"),
               "source_request_sha256": (contract.get("source_request_ref") or {}).get("sha256"),
               "evidence_sources": contract.get("plan", {}).get("evidence_sources", [])}
    if "handoff_bundle" in contract:
        context["handoff_bundle"] = contract["handoff_bundle"]
    from .assumption_resolution import POLICY_FIELD
    if POLICY_FIELD in contract:
        context[POLICY_FIELD] = contract[POLICY_FIELD]
    context = validate_context(context)
    expected = {"sha256": context["source_request_sha256"],
                "size_bytes": len(context["source_request"].encode("utf-8")), "complete": True}
    if (contract.get("source_request_ref") != expected
            or contract.get("plan", {}).get("execution_semantics") != context["semantics"]):
        raise ValueError("Frozen execution contract provenance mismatch")
    return contract


def adjustment_allowed(contract, category):
    """Mechanical allowlist, not an LLM assertion that a scientific change is safe."""
    if contract.get("contract_schema_version") != 2 or category not in ADJUSTMENTS:
        return False
    return category in validate_semantics(contract["execution_semantics"])["allowed_adjustments"]


def policy_context(contract):
    if contract.get("contract_schema_version") != 2:
        return ""
    semantics = validate_semantics(contract["execution_semantics"])
    from .assumption_resolution import POLICY_FIELD, POLICY_VERSION, assumption_index
    if contract.get(POLICY_FIELD) == POLICY_VERSION:
        return ("\n[Confirmed execution contract v2; evidence-backed assumption resolution v1]\n"
            "The ORIGINAL REQUEST, explicit user requirements and file authorization are binding. "
            "A user_quote requirement is a planner paraphrase: the quoted user wording, not unsupported "
            "planner additions, determines its meaning. human_form requirements are explicit human choices. "
            "The planner's advisory steps and unverified assumptions are not additional user requirements. "
            "Verify only assumptions material to the answer, during the necessary data inspection, not in a separate planning round. "
            "You may resolve a listed model assumption using actual data definitions or authoritative source evidence; "
            "never override explicit user choices, expand input/output permissions, or change the research question. "
            "Do not choose definitions to match gold answers, scoring feedback or attractive results. "
            "Never silently change population or primary result definitions; document any evidence-backed model correction. "
            "If evidence cannot resolve a material ambiguity, finish as blocked and ask a specific question. "
            "When correcting an assumption, state the adopted population/quantity/units and any transformation in the report, "
            "and attach assumption_resolutions to the existing finish_task call with exact quotes from successful "
            "tool receipts and a user-constraint check. Handoff facts with stale or unknown freshness need a current "
            "Run observation; a prior decision_id exposes only its previously sealed quotes. No separate tool round is required. "
            "Receipt validation proves provenance only; the existing acceptance step checks the interpretation. "
            "Do not rewrite the frozen contract. Unlisted scientific scope/method changes still require confirmation.\n"
            + _canonical({**semantics, "requirements": contract.get("requirement_evidence", semantics["requirements"]),
                          "assumptions": assumption_index(contract)}))
    return ("\n[Confirmed execution contract v2]\n"
        "The original user request and file authorization remain authoritative. Requirements are bound user choices, "
        "not proof that model hypotheses are scientifically true. Advisory steps may be corrected ONLY within the "
        "listed low-risk adjustment categories; assumptions remain unverified until supported by evidence. "
        "Never silently change population/sample inclusion/deduplication, endpoint, denominator, units, key model, "
        "effect definition, user-specified method, inputs or output authorization. Material changes need a new "
        "confirmed Plan, unless an explicit requirement already specifies a bounded selection rule. "
        "Record reasons and evidence for implementation choices; do not rewrite this frozen contract.\n"
        + _canonical(semantics))


def handoff_summary(context):
    bundle = (context or {}).get("handoff_bundle")
    return ({"fact_count": len(bundle["facts"]), "digest": bundle["digest"]} if bundle else None)


def public_contract_snapshot(snapshot):
    """Keep preview bounded; approval_hash is over the complete private snapshot."""
    result = deepcopy(snapshot)
    if result.get("contract_schema_version") == 2 and "handoff_bundle" in result:
        bundle = result.pop("handoff_bundle")
        result["handoff_summary"] = {"fact_count": len(bundle["facts"]), "digest": bundle["digest"]}
    return result
