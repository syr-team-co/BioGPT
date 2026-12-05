"""Cheap declared-alternative checks, never speculative scientific reruns."""
from copy import deepcopy

import pytest

from test_analysis_selection_v2 import manifest, data, check
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl


def case(*, changed=True):
    value = manifest()
    value["analysis"] = {"status": "selected", "selected_id": "m1", "source": "model_default",
        "implementation": "synthetic", "centering": "none", "intercept": None,
        "effective_complexity": None, "reason": "Descriptive comparison", "limitation": "Provisional."}
    value["sensitivity"] = {"path": "sensitivity.csv", "id_column": "id", "value_column": "value",
        "unit_column": "unit", "answer_column": "answer", "primary_id": "m1"}
    content = data()
    other = "2.345,units,2.34" if changed else "1.233,units,1.23"
    content["deliverables/sensitivity.csv"] = (
        "id,value,unit,answer\nm1,1.234,units,1.23\nm2," + other + "\n").encode()
    return value, content


def resolution(value, *, basis="user_requirement"):
    value["sensitivity"]["resolution"] = {
        "basis": basis, "quote": "Report the actual result.", "reason": "Relevant original scope."}


def test_no_declared_comparison_has_no_extra_read_or_model_requirement():
    calls = []
    receipt = check(calls=calls)
    assert len(calls) == 2
    assert receipt["sensitivity_check"] == {"status": "not_declared", "scientific_validation": False}


def test_stable_answers_do_not_require_invented_selection_evidence():
    value, content = case(changed=False)
    receipt = check(value, content=content)
    assert receipt["sensitivity_check"]["status"] == "stable_declared_answer"
    assert receipt["sensitivity_check"]["answer_changed"] is False


def test_answer_changing_default_cannot_silently_claim_completion():
    value, content = case()
    with pytest.raises(ValueError, match="change the answer"):
        check(value, content=content)
    resolution(value, basis="model_default")
    with pytest.raises(ValueError, match="default reason"):
        check(value, content=content)


def test_original_citation_resolves_declaration_not_scientific_truth():
    value, content = case()
    resolution(value)
    original = deepcopy(value)
    receipt = check(value, content=content)
    assert value == original
    assert receipt["sensitivity_check"]["status"] == "resolution_cited"
    assert receipt["sensitivity_check"]["answer_changed"] is True
    assert receipt["sensitivity_check"]["quote_validation"] == "exact_presence_only_not_semantic_entailment"
    assert receipt["scientific_validation"] is False
    assert any(row["path"].endswith("/sensitivity.csv") for row in receipt["verified_files"])


@pytest.mark.parametrize("basis", ["data_definition", "method_reference"])
def test_actual_reference_is_hash_bound_and_each_file_read_once(basis):
    value, content = case()
    resolution(value, basis=basis)
    value["sensitivity"]["resolution"]["evidence_path"] = "reference.txt"
    content["deliverables/reference.txt"] = b"Source excerpt: Report the actual result.\n"
    calls = []
    receipt = check(value, content=content, calls=calls)
    assert len(calls) == len(set(calls)) == len(receipt["verified_files"]) == 4
    assert {row["field"] for row in receipt["normalizations"]} >= {
        "sensitivity.path", "sensitivity.resolution.evidence_path"}


@pytest.mark.parametrize("field,changed", [("primary_id", "m2"), ("value_column", "missing"),
    ("id_column", "value"), ("unit_column", "value"), ("path", "../old/sensitivity.csv")])
def test_invalid_comparison_bindings_fail_closed(field, changed):
    value, content = case()
    resolution(value)
    value["sensitivity"][field] = changed
    with pytest.raises(ValueError):
        check(value, content=content)


@pytest.mark.parametrize("change", [
    (b"m1,1.234", b"m1,9.234"), (b"m2,2.345", b"m1,2.345"),
    (b"2.345,units", b"2.345,other"), (b"2.345,units,2.34", b"NaN,units,2.34"),
    (b"2.345,units,2.34", b"2.345,units,1.23"),
])
def test_actual_values_units_and_derived_answers_cannot_be_faked(change):
    value, content = case()
    resolution(value)
    content["deliverables/sensitivity.csv"] = content["deliverables/sensitivity.csv"].replace(*change)
    with pytest.raises(ValueError):
        check(value, content=content)


@pytest.mark.parametrize("text", [b"Unrelated text", b"Report the actual result.\x00", b"\xff", b"x" * 16385])
def test_quote_reference_requires_bounded_actual_utf8_bytes(text):
    value, content = case()
    resolution(value, basis="data_definition")
    value["sensitivity"]["resolution"]["evidence_path"] = "reference.txt"
    content["deliverables/reference.txt"] = text
    with pytest.raises(ValueError):
        check(value, content=content)


def test_false_original_quote_and_oversized_alternative_set_are_rejected():
    value, content = case()
    resolution(value)
    value["sensitivity"]["resolution"]["quote"] = "Always use a convenient alternative."
    with pytest.raises(ValueError, match="exact frozen"):
        check(value, content=content)
    resolution(value)
    content["deliverables/sensitivity.csv"] += b"".join(
        f"m{i},1.234,units,1.23\n".encode() for i in range(3, 18))
    with pytest.raises(ValueError, match="2-16"):
        check(value, content=content)


def test_known_numeric_choice_disagreement_cannot_be_hidden_with_identical_labels():
    value, content = case()
    value["result"].update(significant_figures=1, answer_mapping={"kind": "numeric_nearest",
        "choices": [{"label": "A", "value": .29, "quote": "A: 0.29"},
                    {"label": "B", "value": .34, "quote": "B: 0.34"}],
        "rule_quote": "Choose the closest numeric option."})
    content.update(data(".33", '"B"'))
    content["deliverables/sensitivity.csv"] = b"id,value,unit,answer\nm1,.33,units,B\nm2,.29,units,B\n"
    with pytest.raises(ValueError, match="Sensitivity answer differs"):
        check(value, content=content, reported="0.3")
    content["deliverables/sensitivity.csv"] = content["deliverables/sensitivity.csv"].replace(b".29,units,B", b".29,units,A")
    with pytest.raises(ValueError, match="change the answer"):
        check(value, content=content, reported="0.3")


def test_same_run_feedback_can_repair_or_preserve_blocked_work_without_model_review():
    value, content = case()
    verified_calls = []

    def verify(_outputs):
        verified_calls.append(1)
        return {"verified": True, "analysis_selection_receipt": check(value, content=content)}

    control = TaskCompletionControl(verify)
    completed = {"status": "completed", "summary": "Actual computed results", "outputs": ["deliverables"]}
    assert control.finish(completed)[0] == 1
    assert "SAME Run" in control.last_issue or control.receipt is None
    resolution(value)
    assert control.finish(completed)[0] == 0
    assert len(verified_calls) == 2 and control.rejections == 1
    blocked = TaskCompletionControl(verify)
    assert blocked.finish({**completed, "status": "blocked", "reason": "Data cannot resolve the competing scopes."})[0] == 0
    assert len(verified_calls) == 2
    assert blocked.receipt["status"] == "blocked" and not blocked.receipt.get("verified")
