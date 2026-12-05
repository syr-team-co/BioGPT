"""Synthetic v3 compatibility and bounded finish feedback; no scientific gold."""
from copy import deepcopy
import hashlib
import json

import pytest

from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError
from backend.services.runtime.analysis_selection import validate_analysis_selection

RUN = "outputs/T001/.work/p2/a1"
BINDING = {"path": "deliverables/final_answer.json", "field": "answer"}
EVIDENCE = "deliverables/analysis_selection.json"
SOURCE = "Report the result. A: 0.29 B: 0.34 Choose the closest numeric option."
OPTIONS = {"kind": "numeric_nearest", "choices": [
    {"label": "A", "value": .29, "quote": "A: 0.29"},
    {"label": "B", "value": .34, "quote": "B: 0.34"}],
    "rule_quote": "Choose the closest numeric option."}


def manifest():
    return {"schema": "analysis-selection-v3", "parameters": [],
        "analysis": {"status": "not_applicable", "reason": "Direct requested quantity."},
        "result": {"path": "results.csv", "id_column": "id", "row_id": "estimate",
            "value_column": "value", "unit_column": "unit", "value_type": "number",
            "source_unit": "units", "reported_unit": "units", "scale": 1, "offset": 0,
            "significant_figures": 3, "rounding": "half_even"}}


def data(source="1.234", answer="1.23"):
    return {"deliverables/results.csv": f"id,value,unit\nestimate,{source},units\n".encode(),
            BINDING["path"]: ('{"answer":' + answer + '}').encode()}


def check(value=None, *, content=None, receipts=None, reader=None, calls=None,
          schema="analysis-selection-v3", **options):
    value = manifest() if value is None else value
    content = data() if content is None else content
    receipts = receipts if receipts is not None else [
        {"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for path, raw in content.items()]
    def read(receipt, maximum):
        if calls is not None:
            calls.append(receipt["path"])
        return content[receipt["path"][len(RUN) + 1:]]
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return validate_analysis_selection(raw, source_request=SOURCE, run_dir=RUN,
        verified_outputs=receipts, read_verified=reader or read, answer_binding=BINDING,
        expected_schema=schema, evidence_path=EVIDENCE, **options)


def selected(value, source="model_default"):
    value["analysis"] = {"status": "selected", "selected_id": "model_a",
        "implementation": "synthetic", "centering": "none", "intercept": True,
        "effective_complexity": 2, "source": source,
        "reason": "Declared fixed example", "limitation": "Not scientific validation"}
    return value


def data_selected():
    value = selected(manifest(), "data_selected")
    del value["analysis"]["reason"], value["analysis"]["limitation"]
    value["analysis"].update(candidates_path="candidates.csv", comparable_group={"cohort": "all"},
        rule={"metric_column": "AIC", "direction": "min", "ties": "reject"})
    value["result"].update(analysis_id="model_a", analysis_id_column="candidate")
    content = data()
    content["deliverables/results.csv"] = b"id,value,unit,candidate\nestimate,1.234,units,model_a\n"
    content["deliverables/candidates.csv"] = (b"candidate_id,implementation,centering,intercept,effective_complexity,cohort,AIC\n"
        b"model_a,synthetic,none,TRUE,2,all,10\nmodel_b,synthetic,none,TRUE,3,all,12\n")
    return value, content


def sensitivity(value, content, other="1.23", other_answer="1.23"):
    value["sensitivity"] = {"path": "sensitivity.csv", "id_column": "id", "value_column": "value",
        "unit_column": "unit", "answer_column": "answer", "primary_id": "estimate"}
    content["deliverables/sensitivity.csv"] = (
        f"id,value,unit,answer\nestimate,1.234,units,1.23\nalternative,{other},units,{other_answer}\n".encode())
    return value, content


def test_derived_reported_and_paths_are_receipted_without_writing_model_bytes():
    value, content, calls = manifest(), data(), []
    original, original_content = deepcopy(value), deepcopy(content)
    receipt = check(value, content=content, calls=calls)
    assert value == original and content == original_content
    assert receipt["schema"] == "analysis-selection-receipt-v1"
    assert receipt["evidence_schema"] == "analysis-selection-v3"
    assert not receipt["scientific_validation"]
    assert len(calls) == len(set(calls)) == 2
    normalized = {item["field"]: item for item in receipt["normalizations"]}
    assert normalized["result.reported_value"]["resolved"] == "1.23"
    assert normalized["result.path"]["resolved"] == "deliverables/results.csv"


@pytest.mark.parametrize("source,figures,mode,expected", [
    ("0", 1, "half_even", "0"), ("-0", 15, "half_up", "0"),
    ("1.245", 3, "half_even", "1.24"), ("1.245", 3, "half_up", "1.25"),
    ("-1250", 2, "half_even", "-1200"), ("-1250", 2, "half_up", "-1300"),
    ("999.5", 3, "half_even", "1000"),
    ("1.234567891234567e308", 3, "half_even", "1.23e308"),
    ("4.56789123e-308", 3, "half_even", "4.57e-308"),
    ("-1.005e-308", 3, "half_even", "-1e-308"),
    ("72896133.2946858", 3, "half_even", "72900000"),
])
def test_derived_significant_figures(source, figures, mode, expected):
    value = manifest()
    value["result"].update(significant_figures=figures, rounding=mode)
    assert check(value, content=data(source, expected))["result_checked"]


def test_explicit_actual_unrounded_reported_value_normalizes_but_wrong_answer_does_not():
    value = manifest()
    value["result"]["reported_value"] = 1.234
    receipt = check(value)
    assert receipt["normalizations"][-1]["reason"] == "actual_unrounded_value_to_declared_precision"
    content = data(answer="1.234")
    original = deepcopy(content)
    with pytest.raises(AnalysisEvidenceError) as error:
        check(value, content=content)
    assert "final_answer_mismatch" in {issue["code"] for issue in error.value.issues}
    assert content == original


def test_explicit_unrelated_reported_and_wrong_final_both_reported():
    value = manifest()
    value["result"]["reported_value"] = 7
    with pytest.raises(AnalysisEvidenceError) as error:
        check(value, content=data(answer="8"))
    assert {"reported_value", "final_answer_mismatch"}.issubset({row["code"] for row in error.value.issues})


def test_no_source_unit_value_coercion_when_reported_unit_is_different():
    value, content = manifest(), data(".012345", "1.23")
    value["result"].update(source_unit="proportion", reported_unit="percent", scale=100, reported_value=.012345)
    content["deliverables/results.csv"] = content["deliverables/results.csv"].replace(b"units", b"proportion")
    with pytest.raises(AnalysisEvidenceError, match="reported_value"):
        check(value, content=content)
    value["result"]["reported_value"] = 1.2345
    assert check(value, content=content)["result_checked"]


def test_model_identity_is_not_the_result_row_identity():
    receipt = check(selected(manifest()))
    assert receipt["selected_id"] == "model_a"
    assert any(row["field"] == "result.analysis_id" and row["resolved"] == "model_a"
               for row in receipt["normalizations"])


def test_data_selected_requires_actual_explicit_candidate_to_result_mapping():
    value, content = data_selected()
    assert check(value, content=content)["candidate_rule_checked"]
    for field in ("analysis_id", "analysis_id_column"):
        wrong = deepcopy(value)
        del wrong["result"][field]
        with pytest.raises(AnalysisEvidenceError, match="result_analysis_binding"):
            check(wrong, content=content)
    for other in ("model_b", ""):
        wrong_content = deepcopy(content)
        wrong_content["deliverables/results.csv"] = wrong_content["deliverables/results.csv"].replace(b",model_a", ("," + other).encode())
        with pytest.raises(AnalysisEvidenceError, match="result_analysis_binding"):
            check(value, content=wrong_content)


def test_matching_ids_or_values_never_imply_data_selected_binding():
    value, content = data_selected()
    value["result"]["row_id"] = "model_a"
    del value["result"]["analysis_id_column"]
    content["deliverables/results.csv"] = content["deliverables/results.csv"].replace(b"estimate", b"model_a")
    with pytest.raises(AnalysisEvidenceError, match="explicit candidate-to-result"):
        check(value, content=content)


def test_server_options_omit_redundant_quotes_and_nearest_uses_unrounded_value():
    value = manifest()
    value["result"]["significant_figures"] = 1
    receipt = check(value, content=data(".33", '"B"'), frozen_options=OPTIONS)
    assert receipt["answer_mapping_kind"] == "numeric_nearest"
    assert receipt["answer_mapping_quote_count"] == 3
    with pytest.raises(AnalysisEvidenceError, match="final_answer_mismatch"):
        check(value, content=data(".33", '"A"'), frozen_options=OPTIONS)


def test_explicit_same_options_order_is_harmless_but_override_rejected():
    value = manifest()
    value["result"]["answer_mapping"] = deepcopy(OPTIONS)
    value["result"]["answer_mapping"]["choices"].reverse()
    assert check(value, content=data(".33", '"B"'), frozen_options=OPTIONS)["result_checked"]
    value["result"]["answer_mapping"]["choices"][0]["value"] = .35
    with pytest.raises(AnalysisEvidenceError, match="cannot override"):
        check(value, content=data(".33", '"B"'), frozen_options=OPTIONS)


def test_not_applicable_can_have_real_comparison_and_reads_each_file_once():
    value, content = sensitivity(manifest(), data())
    calls, observations = [], []
    receipt = check(value, content=content, calls=calls, observation_sink=observations.append)
    assert receipt["sensitivity_check"]["status"] == "stable_declared_answer"
    assert len(calls) == len(set(calls)) == 3
    assert len(observations) == 1 and observations[0]["answer_changed"] is False
    assert observations[0]["alternative_ids"] == ["alternative", "estimate"]
    assert len(receipt["verified_files"]) == 3


def test_unresolved_real_comparison_is_observed_before_rejection():
    value, content = sensitivity(manifest(), data(), "2", "2")
    observations = []
    with pytest.raises(AnalysisEvidenceError, match="Computed alternatives"):
        check(value, content=content, observation_sink=observations.append)
    assert len(observations) == 1 and observations[0]["answer_changed"] is True
    assert observations[0]["result"]["row_id"] == "estimate"


def test_unbound_or_forged_comparison_is_never_observed():
    value, content = sensitivity(manifest(), data())
    observations = []
    content["deliverables/sensitivity.csv"] = content["deliverables/sensitivity.csv"].replace(b"estimate,1.234", b"estimate,1.235")
    with pytest.raises(AnalysisEvidenceError):
        check(value, content=content, observation_sink=observations.append)
    assert observations == []


def test_actual_wrong_final_blocks_comparison_observation():
    value, content = sensitivity(manifest(), data(answer="7"))
    observations = []
    with pytest.raises(AnalysisEvidenceError) as error:
        check(value, content=content, observation_sink=observations.append)
    assert observations == []
    assert any(row["code"] == "sensitivity_blocked" and row["blocked_by"] for row in error.value.issues)


def test_independent_errors_aggregate_once_and_dependencies_are_explicit():
    value = manifest()
    value["analysis"] = {"status": "wrong"}
    value["parameters"] = [{"name": "a", "value": 1, "source": "invented"},
        {"name": "b", "value": 1, "source": "data_selected", "value_column": "x"}]
    value["result"]["reported_value"] = 99
    with pytest.raises(AnalysisEvidenceError) as error:
        check(value, content=data(answer="9"))
    codes = {issue["code"] for issue in error.value.issues}
    assert {"analysis_invalid", "parameter_invalid", "parameter_blocked", "reported_value", "final_answer_mismatch"} <= codes
    assert isinstance(error.value, ValueError)


def test_issue_payload_is_bounded_and_does_not_hide_an_error_after_limit():
    error = AnalysisEvidenceError([{"code": "bad", "details": "汉" * 1000}] * 100)
    assert len(error.issues) <= 20 and len(str(error).encode()) <= 8192
    value, content = sensitivity(manifest(), data())
    value["parameters"] = [{"name": f"p{i}", "value": 1, "source": "bad"} for i in range(24)]
    content[BINDING["path"]] = b'{"answer":9}'
    observed = []
    with pytest.raises(AnalysisEvidenceError):
        check(value, content=content, observation_sink=observed.append)
    assert not observed


@pytest.mark.parametrize("path", ["../results.csv", "/results.csv", "C:/results.csv", "./results.csv", "a\\b", ".old/results.csv"])
def test_unsafe_paths_fail_before_any_evidence_reader(path):
    value, calls = manifest(), []
    value["result"]["path"] = path
    with pytest.raises(AnalysisEvidenceError, match="evidence_security_or_shape"):
        check(value, calls=calls)
    assert calls == []


def test_ambiguous_two_base_paths_duplicate_receipts_and_wrong_run_fail():
    content = data()
    content["results.csv"] = content["deliverables/results.csv"]
    with pytest.raises(AnalysisEvidenceError, match="uniquely"):
        check(content=content)
    receipts = [{"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in data().items()]
    with pytest.raises(AnalysisEvidenceError, match="Duplicate"):
        check(receipts=receipts + [receipts[0]])
    receipts[0]["path"] = "outputs/OLD/" + "deliverables/results.csv"
    with pytest.raises(AnalysisEvidenceError, match="uniquely"):
        check(receipts=receipts)


@pytest.mark.parametrize("answer", [b'{"answer":1.23,"answer":9}', b'{"answer":NaN}', b'{"answer":"\\ud800"}', b'{"answer":"\\u0000"}'])
def test_unsafe_answer_json_fails_before_semantic_observations(answer):
    content, observed = data(), []
    content[BINDING["path"]] = answer
    with pytest.raises(AnalysisEvidenceError, match="evidence_security_or_shape"):
        check(content=content, observation_sink=observed.append)
    assert not observed


def test_hash_and_adapter_link_rejection_are_preserved():
    with pytest.raises(AnalysisEvidenceError, match="bytes differ"):
        check(reader=lambda receipt, maximum: b"changed")
    def unsafe(receipt, maximum):
        raise ValueError("Symlink rejected by safe adapter")
    with pytest.raises(AnalysisEvidenceError, match="Symlink"):
        check(reader=unsafe)


@pytest.mark.parametrize("schema", ["analysis-selection-v1", "analysis-selection-v2"])
def test_old_schemas_do_not_accept_v3_fields_or_v3_omitted_reported(schema):
    value = manifest()
    value["schema"] = schema
    value["result"].update(path="deliverables/results.csv", answer_path=BINDING["path"], answer_field="answer")
    if schema.endswith("v1"):
        del value["result"]["significant_figures"]
        value["result"]["decimal_places"] = 2
    with pytest.raises(ValueError):
        check(value, schema=schema)
    value["result"]["reported_value"] = 1.23
    assert check(value, schema=schema)["result_checked"]
    value["result"]["analysis_id"] = "m1"
    with pytest.raises(ValueError):
        check(value, schema=schema)


def test_semantic_declarations_are_reserved_and_never_certified_here():
    value = manifest()
    value["target_evidence"] = [{"claim": "unverified"}]
    value["method_evidence"] = {"claim": "unverified"}
    receipt = check(value, semantic_context={"check": lambda: pytest.fail("Not the mechanical gate")})
    assert receipt["scientific_validation"] is False
    assert "target_evidence" not in receipt and "method_evidence" not in receipt


def test_string_exact_frozen_mapping_and_absent_reported_value():
    value, content = manifest(), data()
    value["result"] = {"path": "results.csv", "id_column": "id", "row_id": "estimate",
        "value_column": "value", "unit_column": "unit", "value_type": "string",
        "source_unit": "label", "reported_unit": "label"}
    content["deliverables/results.csv"] = b"id,value,unit\nestimate,Report,label\n"
    content[BINDING["path"]] = b'{"answer":"Report"}'
    assert check(value, content=content)["result_checked"]
    content[BINDING["path"]] = b'{"answer":"wrong"}'
    with pytest.raises(AnalysisEvidenceError, match="final_answer_mismatch"):
        check(value, content=content)


@pytest.mark.parametrize("field", ["id_column", "row_id", "value_column", "unit_column",
    "value_type", "source_unit", "reported_unit", "scale", "offset", "significant_figures", "rounding"])
@pytest.mark.parametrize("malformed", [None, [], {}, True])
def test_malformed_result_fields_fail_as_value_error(field, malformed):
    value = manifest()
    value["result"][field] = malformed
    with pytest.raises(ValueError):
        check(value)


def test_sensitivity_reference_hashes_are_included_and_cache_is_shared():
    value, content = sensitivity(manifest(), data(), "2", "2")
    value["sensitivity"]["resolution"] = {"basis": "method_reference", "reason": "Declared method text",
        "quote": "Use the primary estimate", "evidence_path": "methods.txt"}
    content["deliverables/methods.txt"] = b"Use the primary estimate for this example."
    calls, observed = [], []
    result = check(value, content=content, calls=calls, observation_sink=observed.append)
    assert result["sensitivity_check"]["status"] == "resolution_cited"
    assert len(calls) == len(set(calls)) == 4
    assert {row["path"] for row in result["verified_files"]} == {RUN + "/" + path for path in content}
    assert len(observed[0]["verified_files"]) == 4


def test_wrong_reference_quote_still_preserves_verified_comparison_observation():
    value, content = sensitivity(manifest(), data(), "2", "2")
    value["sensitivity"]["resolution"] = {"basis": "user_requirement", "reason": "Unsupported assertion", "quote": "absent"}
    observed = []
    with pytest.raises(AnalysisEvidenceError, match="exact frozen-request"):
        check(value, content=content, observation_sink=observed.append)
    assert len(observed) == 1 and observed[0]["answer_changed"]


def test_not_applicable_does_not_admit_data_selected_parameters():
    value = manifest()
    value["parameters"] = [{"name": "k", "value": 2, "source": "data_selected", "value_column": "k"}]
    with pytest.raises(AnalysisEvidenceError, match="selected candidate"):
        check(value)


@pytest.mark.parametrize("field", ["target_evidence", "method_evidence", "sensitivity"])
def test_v1_remains_exact_with_new_top_level_fields(field):
    value = manifest()
    value["schema"] = "analysis-selection-v1"
    value[field] = []
    with pytest.raises(ValueError, match="manifest"):
        check(value, schema="analysis-selection-v1")


def test_repeat_verification_is_deterministic_and_changed_bytes_cannot_reuse_receipt():
    value, content = manifest(), data()
    assert check(value, content=content) == check(value, content=content)
    receipts = [{"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in content.items()]
    content["deliverables/results.csv"] = content["deliverables/results.csv"].replace(b"1.234", b"9.999")
    with pytest.raises(AnalysisEvidenceError, match="bytes differ"):
        check(value, content=content, receipts=receipts)
