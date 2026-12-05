"""Synthetic pure-function checks; no files, model calls, or project mutations."""
from copy import deepcopy

import pytest

from backend.services.mapcore.assumption_resolution import (
    POLICY_FIELD, POLICY_VERSION, assumption_index, resolution_context, validate_resolutions,
)


def frozen(**changes):
    return {"contract_schema_version": 2, POLICY_FIELD: POLICY_VERSION,
        "source_request": "Keep all samples and report the field's documented quantity.",
        "execution_semantics": {
            "requirements": [{"text": "Keep all samples", "source_quote": "Keep all samples"}],
            "assumptions": [{"text": "The recorded quantity is an odds ratio", "check": "Read the data dictionary"}],
        }, "file_authorization": {"write": ["outputs/current"]}, **changes}


SOURCE = "Data dictionary: fraction_x is the proportion of class X among all measured units."


def proposed(contract=None, **changes):
    contract = contract or frozen()
    return {"assumption_id": assumption_index(contract)[0]["assumption_id"],
        "interpretation": "Report the documented proportion without an odds transform.",
        "reason": "The data dictionary names a proportion, not odds.",
        "constraint_check": "All samples remain included; no user-specified odds conversion is replaced.",
        "evidence": [{"ref": "call-data-dictionary", "quote": SOURCE}], **changes}


def verified(contract=None, **changes):
    contract = contract or frozen()
    return validate_resolutions(contract, [proposed(contract, **changes)], {"call-data-dictionary": SOURCE})


def test_ids_stable_under_key_order_but_bound_to_text_and_check():
    contract = frozen()
    first = assumption_index(contract)[0]
    contract["execution_semantics"]["assumptions"] = [{"check": "Read the data dictionary", "text": "The recorded quantity is an odds ratio"}]
    assert assumption_index(contract)[0] == first
    contract["execution_semantics"]["assumptions"][0]["check"] = "Inspect unit labels"
    assert assumption_index(contract)[0]["assumption_id"] != first["assumption_id"]
    contract["execution_semantics"]["assumptions"] *= 2
    assert len(assumption_index(contract)) == 1


def test_provenance_not_scientific_approval_and_no_input_mutation():
    contract = frozen()
    submission = [proposed(contract)]
    before = deepcopy((contract, submission))
    records = validate_resolutions(contract, submission, {"call-data-dictionary": SOURCE})
    assert (contract, submission) == before
    assert records[0]["authority"] == "audit_only"
    assert records[0]["provenance_status"] == "provenance_verified"
    assert records[0]["review_status"] == "pending_acceptance"
    records[0]["evidence"][0]["quote"] = "mutated"
    assert submission[0]["evidence"][0]["quote"] == SOURCE


@pytest.mark.parametrize("contract", [{}, frozen(**{POLICY_FIELD: "future"}), frozen(contract_schema_version=1)])
def test_nonempty_resolution_requires_supported_frozen_policy(contract):
    with pytest.raises(ValueError, match="does not support"):
        validate_resolutions(contract, [proposed()], {"call-data-dictionary": SOURCE})
    assert validate_resolutions(contract, [], {}) == []
    assert resolution_context(contract, []) == ""


def test_old_contract_has_no_new_surface():
    contract = frozen()
    del contract[POLICY_FIELD]
    assert assumption_index(contract) == []
    with pytest.raises(ValueError, match="does not support"):
        resolution_context(contract, verified())


@pytest.mark.parametrize("field,value", [
    ("authority", "human_approved"), ("requirements", []), ("file_authorization", {"write": ["/"]}),
    ("provenance_status", "provenance_verified"), ("review_status", "passed"),
])
def test_model_cannot_submit_authority_or_replace_contract_fields(field, value):
    with pytest.raises(ValueError, match="Invalid assumption"):
        verified(**{field: value})


def test_unknown_or_repeated_assumption_rejected():
    with pytest.raises(ValueError, match="frozen model assumption"):
        verified(assumption_id="asm_" + "0" * 24)
    with pytest.raises(ValueError, match="at most once"):
        validate_resolutions(frozen(), [proposed(), proposed()], {"call-data-dictionary": SOURCE})


@pytest.mark.parametrize("evidence", [
    [{"ref": "other-run", "quote": SOURCE}],
    [{"ref": "call-data-dictionary", "quote": "the quantity is a count"}],
    [{"ref": "call-data-dictionary", "quote": SOURCE.upper()}],
    [{"ref": "call-data-dictionary", "quote": "  "}],
    [{"ref": " ", "quote": SOURCE}],
    [{"ref": "call-data-dictionary", "quote": SOURCE}] * 2,
])
def test_missing_unmatched_blank_or_duplicate_evidence_rejected(evidence):
    with pytest.raises(ValueError):
        verified(evidence=evidence)


@pytest.mark.parametrize("field", ["interpretation", "reason", "constraint_check"])
def test_blank_or_nul_resolution_rejected(field):
    with pytest.raises(ValueError, match="blank"):
        verified(**{field: " "})
    with pytest.raises(ValueError, match="NUL"):
        verified(**{field: "x\x00y"})


def test_audit_budget_and_item_limit_are_enforced_without_truncation():
    contract = frozen()
    contract["execution_semantics"]["assumptions"] = [{"text": f"Hypothesis {i}"} for i in range(6)]
    records = []
    for row in assumption_index(contract):
        records.append(proposed(contract, assumption_id=row["assumption_id"], reason="r" * 2000,
            constraint_check="c" * 2000))
    with pytest.raises(ValueError, match="12000"):
        validate_resolutions(contract, records[:3], {"call-data-dictionary": SOURCE})
    with pytest.raises(ValueError, match="Invalid assumption resolutions"):
        validate_resolutions(contract, records, {"call-data-dictionary": SOURCE})


def test_acceptance_context_keeps_original_assumption_and_explicit_boundaries():
    contract = frozen()
    records = verified(contract)
    records[0]["decision_id"] = "server-audit-1"
    records[0]["execution_run_id"] = "run-1"
    before = deepcopy(records)
    context = resolution_context(contract, records)
    assert records == before
    assert "pending acceptance" in context
    assert "original_assumption" in context and "The recorded quantity is an odds ratio" in context
    assert SOURCE in context
    assert "NOT that its interpretation is scientifically verified" in context
    assert "return fail" in context and "confirmation needed" in context
    assert "gold answers, benchmark scores, evaluation feedback" in context
    assert "No new model review round" in context
    assert "server-audit-1" not in context


def test_acceptance_projection_rejects_self_approved_unknown_and_duplicate_records():
    records = verified()
    records[0]["review_status"] = "passed"
    with pytest.raises(ValueError, match="self-authorized"):
        resolution_context(frozen(), records)
    with pytest.raises(ValueError, match="distinct active"):
        resolution_context(frozen(), verified() * 2)
    contract = frozen()
    contract["execution_semantics"]["assumptions"] = []
    with pytest.raises(ValueError, match="distinct active"):
        resolution_context(contract, verified())


def test_provenance_validator_does_not_claim_to_decide_semantic_entailment():
    # Receipt matching alone cannot prove this false interpretation. It remains
    # pending acceptance, where original requirements and actual science matter.
    records = verified(interpretation="The unit is elephants; use an arbitrary transform.")
    assert records[0]["review_status"] == "pending_acceptance"
    assert "check whether the actual quote supports" in resolution_context(frozen(), records)
