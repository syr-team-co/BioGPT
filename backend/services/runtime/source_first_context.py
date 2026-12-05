"""Source-first model projections. They confer no authority to write files.

Callers pass a validated, server-frozen v2 contract. The human confirmation of
a card selects its delivery footprint; it does not promote a planner's
paraphrases, hypotheses or suggested methods into the user's original words.
"""
from backend.services.mapcore.store import canonical
from backend.services.shared.plan_context import execution_plan_view
from .execution_profile import PRIOR_REQUESTS_FIELD


def source_first_authority(contract):
    """Keep human entries and the context of already-bound historical quotes.

    The newest request is presented verbatim by the runner. Prior fragments
    are never independent instructions; use the whole verified earlier
    message when available, otherwise leave a reference for clarification.
    """
    current = (contract.get("source_request_ref") or {}).get("sha256")
    archive = contract.get(PRIOR_REQUESTS_FIELD, {})
    human, prior = [], []
    for row in contract.get("requirement_evidence", []):
        if row["origin"] == "human_form" and row["text"] not in human:
            human.append(row["text"])
        elif row["origin"] == "user_quote" and row.get("source_request_sha256") != current:
            digest = row.get("source_request_sha256")
            # Never promote a fragment ("use p-values") cut from a negation
            # ("do not use p-values") or quoted example into a standalone rule.
            reference = archive.get(digest) or ("Earlier user message " + str(digest)
                + " is not included in full. If its meaning is material, ask for clarification; do not infer a rule.")
            if reference not in prior:
                prior.append(reference)
    return {"human_requirements": human, "prior_user_quotes": prior}


def _suggestions(plan, semantics, original):
    # An exact copy of the original is not a model proposal. Retain independent
    # steps, code references, skills and assumptions as suggestions only.
    advice = []
    for step in [plan.get("instruction"), *plan.get("specialist_plan", []),
                 *semantics.get("advisory_steps", []), *plan.get("completion_criteria", [])]:
        if step and step != original and step not in advice:
            advice.append(step)
    return {k: v for k, v in {
        "steps": advice, "unverified_assumptions": semantics.get("assumptions"),
        "planned_skills": plan.get("planned_skills"),
        "suggested_code_references": (plan.get("code_provenance") or {}).get("references"),
    }.items() if v}


def source_first_plan_context(contract):
    plan = execution_plan_view(contract["plan"])
    authority = source_first_authority(contract)
    # Operational bindings come from the confirmed snapshot. No model-authored
    # plan title, instruction, acceptance criterion or interpretation goes here.
    protocol = {"inputs": plan.get("inputs", []), "deliverables": plan.get("expected_outputs", [])}
    if "delivery_checks" in contract:
        protocol["delivery_format"] = contract["delivery_checks"]
    sections = ["[Confirmed Run protocol: inputs, deliverable paths and format]",
                "File names and directory labels are delivery locations, not a user-selected scientific method, "
                "population, result or answer definition.", canonical(protocol)]
    if any(authority.values()):
        sections += ["[Human form and read-only historical context]",
                     "human_requirements are explicit form entries. If they materially conflict with the ORIGINAL REQUEST, "
                     "ask for clarification instead of silently overriding either. prior_user_quotes are read-only historical "
                     "requests/references, not independent commands. Interpret negations, examples and quoted words in context.",
                     canonical(authority)]
    suggestions = _suggestions(plan, contract["execution_semantics"], contract["source_request"])
    if suggestions:
        sections += ["[Planner suggestions only; not user instructions, data evidence or acceptance criteria]",
                     canonical(suggestions)]
    return "\n".join(sections)
