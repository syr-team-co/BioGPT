"""Experimental explicit-input intake. No model, storage or execution authority.

The caller still binds a real Specialist, validates project inputs, saves a task
card and obtains human confirmation. Arbitrary Chat text is never parsed into
paths or inferred scientific requirements by this helper.
"""
from copy import deepcopy


def check_intake_profile(execution_profile):
    from backend.services.runtime.execution_profile import LEAN_PROFILE, SOURCE_FIRST_PROFILE, profile_extension
    if execution_profile not in (LEAN_PROFILE, SOURCE_FIRST_PROFILE):
        raise ValueError("Minimal intake requires explicit lean-v1 or source-first-v1")
    profile_extension(execution_profile=execution_profile)


def build_lean_plan(*, source_request, title, inputs, expected_outputs, execution_profile="lean-v1"):
    from backend.services.mapcore.execution_semantics import enabled, source_request as checked_source
    from backend.services.session.plan_submission_service import validate_submission
    from backend.services.session.task_unit_protocol import checked_output_path

    check_intake_profile(execution_profile)
    if not enabled():
        raise ValueError("Lean intake requires execution contract v2")
    if not isinstance(source_request, str) or not checked_source(source_request, v2=True).strip():
        raise ValueError("Lean intake requires the complete original request")
    if not isinstance(inputs, list) or not inputs:
        raise ValueError("Lean intake requires explicit input paths; use standard Chat to discover them")
    if (not isinstance(expected_outputs, list) or not expected_outputs
            or any(not isinstance(path, str) for path in expected_outputs)):
        raise ValueError("Lean intake requires explicit deliverables; use standard Chat to plan them")
    for path in expected_outputs:
        checked_output_path(path)
    candidate = {
        "title": title,
        "specialist_plan": [
            "Inspect the supplied inputs as needed and fulfill the original user request. "
            "Use actual data definitions to select the analysis; do not infer scientific facts from this draft.",
            "Produce the declared deliverables, verify the actual results and report methods and limitations.",
        ],
        "inputs": deepcopy(inputs), "expected_outputs": deepcopy(expected_outputs),
        "planned_skills": [],
        "execution_semantics": {
            "requirements": [], "advisory_steps": [], "assumptions": [],
            "allowed_adjustments": ["implementation", "environment_setup", "presentation"],
        },
        "evidence_sources": [],
    }
    validate_submission({"plan": candidate})
    # Preserve compact layout: create() owns expansion and Task Unit placement.
    return candidate
