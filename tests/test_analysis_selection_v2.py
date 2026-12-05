"""Versioned mechanical evidence compatibility; no models or benchmark inputs."""
from copy import deepcopy
import hashlib
import json

import pytest

from backend.services.runtime.analysis_selection import validate_analysis_selection


RUN = "outputs/T001/.work/p2/a1"
EVIDENCE = "deliverables/analysis_selection.json"
BINDING = {"path": "deliverables/final_answer.json", "field": "answer"}
SOURCE = "Report the actual result. A: 0.29 B: 0.34 Choose the closest numeric option."


def manifest():
    return {"schema": "analysis-selection-v2", "parameters": [],
        "analysis": {"status": "not_applicable", "reason": "Direct requested quantity, no model choice."},
        "result": {"path": "results.csv", "id_column": "id", "row_id": "m1",
            "value_column": "value", "unit_column": "unit", "value_type": "number",
            "source_unit": "units", "reported_unit": "units", "reported_value": "__reported__",
            "scale": 1, "offset": 0, "significant_figures": 3, "rounding": "half_even"}}


def data(source="1.234", answer="1.23"):
    return {"deliverables/results.csv": f"id,value,unit\nm1,{source},units\n".encode(),
            BINDING["path"]: ('{"answer":' + answer + '}').encode()}


def check(value=None, *, content=None, reported="1.23", schema="analysis-selection-v2",
          binding=BINDING, evidence_path=EVIDENCE, receipts=None, calls=None, reader=None):
    value = manifest() if value is None else value
    content = data() if content is None else content
    receipts = receipts if receipts is not None else [
        {"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for path, raw in content.items()]

    def read(receipt, maximum):
        if calls is not None:
            calls.append(receipt["path"])
        return content[receipt["path"][len(RUN) + 1:]]

    raw = json.dumps(value).replace('"__reported__"', reported).encode()
    return validate_analysis_selection(raw, source_request=SOURCE, run_dir=RUN,
        verified_outputs=receipts, read_verified=reader or read, answer_binding=binding,
        expected_schema=schema, evidence_path=evidence_path)


@pytest.mark.parametrize("source,figures,mode,expected", [
    ("0", 1, "half_even", "0"), ("-0", 15, "half_up", "0"),
    ("1.234", 3, "half_even", "1.23"), ("-1.234", 3, "half_even", "-1.23"),
    ("1.245", 3, "half_even", "1.24"), ("1.245", 3, "half_up", "1.25"),
    ("-1250", 2, "half_even", "-1200"), ("-1250", 2, "half_up", "-1300"),
    ("999.5", 3, "half_even", "1000"),
    ("1.234567891234567e308", 3, "half_even", "1.23e308"),
    ("4.56789123e-308", 3, "half_even", "4.57e-308"),
    ("-1.005e-308", 3, "half_even", "-1e-308"),
    ("-1.005e-308", 3, "half_up", "-1.01e-308"),
    ("1.234567890123456", 15, "half_up", "1.23456789012346"),
    ("72896133.2946858", 3, "half_even", "72900000"),
])
def test_significant_figures_on_bounded_actual_numbers(source, figures, mode, expected):
    value = manifest()
    value["result"].update(significant_figures=figures, rounding=mode)
    result = check(value, content=data(source, expected), reported=expected)
    assert result["result_checked"] and result["scientific_validation"] is False
    assert result["schema"] == "analysis-selection-receipt-v1"
    assert result["evidence_schema"] == "analysis-selection-v2"


@pytest.mark.parametrize("change", [
    {"significant_figures": 0}, {"significant_figures": 16}, {"significant_figures": True},
    {"significant_figures": 3.0}, {"significant_figures": "3"}, {"significant_figures": None},
    {"decimal_places": 2}, {"significant_figures": []}, {"rounding": "truncate"},
])
def test_invalid_or_both_precision_fields_fail_closed(change):
    value = manifest()
    value["result"].update(change)
    with pytest.raises(ValueError):
        check(value)


def test_missing_precision_fails_and_decimal_places_remains_supported():
    value = manifest()
    del value["result"]["significant_figures"]
    with pytest.raises(ValueError, match="exactly one"):
        check(value)
    value["result"]["decimal_places"] = 2
    assert check(value)["result_checked"]


def test_sigfig_applies_after_supported_unit_conversion():
    value = manifest()
    value["result"].update(source_unit="proportion", reported_unit="percent", scale=100,
                           significant_figures=4)
    content = data("0.000012345", "0.001234")
    content["deliverables/results.csv"] = content["deliverables/results.csv"].replace(b"units", b"proportion")
    assert check(value, content=content, reported="0.001234")["result_checked"]


def test_nearest_mapping_uses_unrounded_statistic_not_sigfig_display():
    value = manifest()
    value["result"].update(significant_figures=1, answer_mapping={"kind": "numeric_nearest",
        "choices": [{"label": "A", "value": 0.29, "quote": "A: 0.29"},
                    {"label": "B", "value": 0.34, "quote": "B: 0.34"}],
        "rule_quote": "Choose the closest numeric option."})
    assert check(value, content=data("0.33", '"B"'), reported="0.3")["answer_mapping_kind"] == "numeric_nearest"
    with pytest.raises(ValueError, match="label disagrees"):
        check(value, content=data("0.33", '"A"'), reported="0.3")


def test_frozen_binding_fill_and_path_normalization_are_auditable_without_mutating_input():
    value = manifest()
    original = deepcopy(value)
    result = check(value)
    assert value == original
    assert result["normalizations"] == [
        {"field": "result.path", "original": "results.csv", "resolved": "deliverables/results.csv",
         "reason": "unique_evidence_directory_relative_path"},
        {"field": "result.answer_path", "original": None, "resolved": BINDING["path"], "reason": "frozen_answer_binding"},
        {"field": "result.answer_field", "original": None, "resolved": "answer", "reason": "frozen_answer_binding"},
    ]


def test_explicit_correct_binding_and_exact_run_path_do_not_need_normalization():
    value = manifest()
    value["result"].update(path="deliverables/results.csv", answer_path=BINDING["path"], answer_field="answer")
    assert check(value)["normalizations"] == []


@pytest.mark.parametrize("field,bad", [
    ("answer_field", "question_id"), ("answer_field", None), ("answer_field", "answer "),
])
def test_explicit_answer_field_cannot_be_redirected(field, bad):
    value = manifest()
    value["result"][field] = bad
    with pytest.raises(ValueError, match="frozen answer"):
        check(value)


def test_explicit_unique_answer_alias_normalizes_to_frozen_target_without_mutation():
    value = manifest()
    value["result"].update(answer_path="final_answer.json", answer_field="answer")
    original = deepcopy(value)
    receipt = check(value)
    assert value == original
    assert receipt["normalizations"][-1] == {
        "field": "result.answer_path", "original": "final_answer.json",
        "resolved": BINDING["path"], "reason": "unique_evidence_directory_relative_path"}
    assert receipt["verified_files"][0]["path"] == RUN + "/" + BINDING["path"]


@pytest.mark.parametrize("alias", ["final_answer.json", BINDING["path"]])
def test_explicit_answer_alias_ambiguity_never_prefers_frozen_or_exact_match(alias):
    value, content = manifest(), data()
    value["result"]["answer_path"] = alias
    raw = content[BINDING["path"]]
    content[alias] = raw
    content["deliverables/" + alias] = raw
    with pytest.raises(ValueError, match="resolve uniquely"):
        check(value, content=content)


def test_unique_alternative_answer_file_cannot_replace_frozen_target_even_with_same_bytes():
    value, content = manifest(), data()
    value["result"]["answer_path"] = "other.json"
    content["deliverables/other.json"] = content[BINDING["path"]]
    with pytest.raises(ValueError, match="frozen answer"):
        check(value, content=content)


def test_explicit_answer_alias_must_have_a_verified_receipt():
    value, content = manifest(), data()
    value["result"]["answer_path"] = "final_answer.json"
    del content[BINDING["path"]]
    with pytest.raises(ValueError, match="resolve uniquely"):
        check(value, content=content)


@pytest.mark.parametrize("bad", [None, [BINDING["path"]], "../final_answer.json", "/final_answer.json",
                                  "./final_answer.json", "C:/final_answer.json", "a\\final_answer.json"])
def test_explicit_answer_alias_does_not_relax_path_safety(bad):
    value = manifest()
    value["result"]["answer_path"] = bad
    with pytest.raises(ValueError):
        check(value)


def test_without_frozen_binding_answer_fields_still_required_and_can_resolve_uniquely():
    value = manifest()
    with pytest.raises(ValueError):
        check(value, binding=None)
    value["result"].update(answer_path="final_answer.json", answer_field="answer")
    assert check(value, binding=None)["normalizations"][-1]["resolved"] == BINDING["path"]


@pytest.mark.parametrize("path", ["results.csv", "deliverables/results.csv"])
def test_two_matching_locations_reject_instead_of_preferring_exact(path):
    value, content = manifest(), data()
    value["result"]["path"] = path
    content[path] = content["deliverables/results.csv"]
    content["deliverables/" + path] = content["deliverables/results.csv"]
    calls = []
    with pytest.raises(ValueError, match="resolve uniquely"):
        check(value, content=content, calls=calls)
    assert calls == []


def test_evidence_in_run_root_has_one_deduplicated_candidate():
    content = {"results.csv": data()["deliverables/results.csv"], **{BINDING["path"]: data()[BINDING["path"]]}}
    assert check(content=content, evidence_path="analysis_selection.json")["result_checked"]


@pytest.mark.parametrize("bad", ["../results.csv", "/results.csv", "./results.csv", "D:/results.csv",
                                  "a//results.csv", "a\\results.csv", ".hidden/results.csv", " results.csv", "a/../results.csv"])
def test_v2_does_not_relax_ordinary_path_boundary(bad):
    value = manifest()
    value["result"]["path"] = bad
    with pytest.raises(ValueError):
        check(value)


def test_old_run_receipts_and_duplicate_receipts_never_supply_evidence():
    content = data()
    receipts = [{"path": "outputs/T001/.work/p1/a1/" + path, "bytes": len(raw),
                 "sha256": hashlib.sha256(raw).hexdigest()} for path, raw in content.items()]
    with pytest.raises(ValueError, match="resolve uniquely"):
        check(receipts=receipts)
    for receipt in receipts:
        receipt["path"] = receipt["path"].replace("/p1/a1/", "/p2/a1/")
    receipts.append(dict(receipts[0]))
    with pytest.raises(ValueError, match="Duplicate verified"):
        check(receipts=receipts)


def test_changed_bytes_fail_hash_verification_after_unique_resolution():
    with pytest.raises(ValueError, match="differ from"):
        check(reader=lambda receipt, maximum: b"changed")


def test_v2_policy_and_manifest_version_must_match_and_cannot_self_upgrade():
    with pytest.raises(ValueError, match="schema"):
        check(schema="analysis-selection-v1")
    value = manifest()
    value["schema"] = "analysis-selection-v1"
    with pytest.raises(ValueError, match="schema"):
        check(value)
    with pytest.raises(ValueError):
        check(evidence_path=None)


def test_v1_keeps_required_exact_paths_binding_and_decimal_only_shape():
    value = manifest()
    value["schema"] = "analysis-selection-v1"
    value["result"].update(path="deliverables/results.csv", answer_path=BINDING["path"], answer_field="answer")
    with pytest.raises(ValueError, match="fields"):
        check(value, schema="analysis-selection-v1")
    del value["result"]["significant_figures"]
    value["result"]["decimal_places"] = 2
    result = check(value, schema="analysis-selection-v1")
    assert "normalizations" not in result and "evidence_schema" not in result
    value["result"]["path"] = "results.csv"
    with pytest.raises(ValueError, match="current-Run receipt"):
        check(value, schema="analysis-selection-v1")
    value["result"]["path"] = "deliverables/results.csv"
    del value["result"]["answer_path"]
    with pytest.raises(ValueError, match="fields"):
        check(value, schema="analysis-selection-v1")


def test_candidate_path_and_result_path_share_canonical_cache():
    value, content, calls = manifest(), data(), []
    value["analysis"] = {"status": "selected", "source": "data_selected", "selected_id": "m1",
        "implementation": "synthetic", "centering": "none", "intercept": True, "effective_complexity": 2,
        "candidates_path": "results.csv", "comparable_group": {"cohort": "same"},
        "rule": {"metric_column": "metric", "direction": "min", "ties": "reject"}}
    value["result"].update(path="deliverables/results.csv", id_column="candidate_id")
    content["deliverables/results.csv"] = (
        "candidate_id,cohort,implementation,centering,intercept,effective_complexity,metric,value,unit\n"
        "m1,same,synthetic,none,true,2,1,1.234,units\nm2,same,synthetic,none,true,3,2,4.567,units\n").encode()
    result = check(value, content=content, calls=calls)
    assert result["candidate_rule_checked"] and len(calls) == 2
    assert result["normalizations"][0]["field"] == "analysis.candidates_path"


@pytest.mark.parametrize("shared_table", [False, True])
def test_sensitivity_references_are_normalized_hashed_and_read_only_once(shared_table):
    value, content, calls = manifest(), data(), []
    value["analysis"] = {"status": "selected", "source": "model_default", "selected_id": "m1",
        "implementation": "synthetic", "centering": "none", "intercept": None, "effective_complexity": None,
        "reason": "Synthetic primary", "limitation": "No scientific conclusion."}
    table = b"id,value,unit,answer\nm1,1.234,units,1.23\nm2,4.567,units,4.57\n"
    path = "results.csv" if shared_table else "sensitivity.csv"
    content["deliverables/" + path] = table
    content["deliverables/method.txt"] = b"The synthetic primary is m1.\n"
    value["sensitivity"] = {"path": path, "id_column": "id", "value_column": "value", "unit_column": "unit",
        "answer_column": "answer", "primary_id": "m1", "resolution": {"basis": "method_reference",
            "evidence_path": "method.txt", "quote": "The synthetic primary is m1.",
            "reason": "This is only a citation-presence test."}}
    receipt = check(value, content=content, calls=calls)
    assert receipt["sensitivity_check"]["status"] == "resolution_cited"
    assert receipt["sensitivity_check"]["scientific_validation"] is False
    assert len(calls) == len(set(calls)) == (3 if shared_table else 4)
    expected = [{"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in content.items()]
    assert receipt["verified_files"] == sorted(expected, key=lambda row: row["path"])
    fields = {item["field"] for item in receipt["normalizations"]}
    assert {"sensitivity.path", "sensitivity.resolution.evidence_path"}.issubset(fields)


def test_v1_cannot_silently_accept_the_v2_sensitivity_extension():
    value = manifest()
    value["schema"] = "analysis-selection-v1"
    value["sensitivity"] = None
    with pytest.raises(ValueError, match="manifest fields"):
        check(value, schema="analysis-selection-v1")
