"""Bounded projections of new contracts; never a permission or migration layer.

No model calls or full-project scans. Only dependencies already captured by a
trusted evidence producer may be checked, outside the confirmation SQL lock.
"""
from copy import deepcopy

from backend.services.mapcore.store import canonical
from backend.services.shared.plan_context import execution_plan_view


def plan_context(contract):
    from backend.services.runtime.execution_profile import is_source_first_contract
    if is_source_first_contract(contract):
        from .source_first_context import source_first_plan_context
        return source_first_plan_context(contract)
    plan = execution_plan_view(contract["plan"])
    if contract.get("contract_schema_version") != 2:
        return canonical(plan)
    from backend.services.mapcore.execution_semantics import policy_context
    plan = deepcopy(plan)
    # Roles are declared once by policy_context, not duplicated as an apparently
    # indivisible sequence of mandatory commands. Original requirements remain.
    plan.pop("execution_semantics", None)
    plan.pop("evidence_sources", None)
    from backend.services.runtime.execution_profile import uses_compact_analysis_context
    if uses_compact_analysis_context(contract):
        from backend.services.runtime.compact_execution_context import compact_plan_view
        plan = compact_plan_view(plan, source_request=contract.get("source_request"))
    text = canonical(plan) + policy_context(contract)
    from backend.services.runtime.execution_profile import is_lean_contract
    if is_lean_contract(contract) and contract.get("delivery_checks"):
        text += ("\n[Human-confirmed delivery format]\n" + canonical(contract["delivery_checks"])
                 + "\nThis check verifies deliverable format, not scientific correctness. "
                   "Verify the analysis against actual inputs and describe limitations; do not optimize for a hidden answer.")
    if is_lean_contract(contract) and "analysis_selection_policy" in contract:
        from backend.services.runtime.analysis_selection_guidance import analysis_selection_context
        text += analysis_selection_context(contract)
    return text


def evidence_context(bound, contract):
    bundle = contract.get("handoff_bundle")
    if contract.get("contract_schema_version") != 2 or bundle is None:
        return "", None
    from backend.services.session.execution_handoff_service import (
        check_freshness, render_context, validate_bundle,
    )
    validate_bundle(bundle, project_id=bound.project_id,
                    specialist_id=contract["specialist_instance_id"])
    cached = {}

    def resolve_file(dependency):
        key = canonical(dependency)
        if key in cached:
            return cached[key]
        result = {}
        try:
            path = dependency.get("path")
            if dependency.get("artifact_id"):
                artifact = bound.store.get_entity(bound.project_id, "artifact", dependency["artifact_id"])
                if not artifact or artifact["deleted"] or artifact["payload"].get("availability") != "available":
                    return {"artifact_id": dependency["artifact_id"], "revision": -1, "sha256": "missing"}
                result.update(artifact_id=artifact["entity_id"], revision=artifact["revision"])
                actual_path = artifact["payload"].get("path")
                if path and path != actual_path:
                    return {**result, "revision": -1, "sha256": "moved"}
                path = actual_path
            if dependency.get("sha256") and path:
                # The File Service rejects links/control paths; inspect only the
                # selected regular file, never hash a whole result directory.
                fs = bound.files()._filesystem()
                target = fs.ordinary_path(path)
                if not target.is_file():
                    result["sha256"] = "missing"
                else:
                    entries = fs.manifest(path, internal=True)
                    if len(entries) == 1 and not entries[0]["directory"]:
                        result["sha256"] = entries[0]["sha256"]
        except (OSError, ValueError):
            result = None
        cached[key] = result
        return result

    # There is not yet a reliable generation for historical environment facts.
    # Missing proof is unknown, never a cache hit inferred from TOOLS.md/stat.
    assessment = check_freshness(bundle, file_resolver=resolve_file)
    text = render_context(bundle, freshness=assessment, max_chars=6000)
    text += "\nUse read_execution_evidence for this Run's source index or a paged original receipt."
    return "\n" + text, assessment
