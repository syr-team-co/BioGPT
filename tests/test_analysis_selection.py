"""Pure evidence checks: bounded, current-Run and explicitly not scientific QA."""
from copy import deepcopy
import hashlib
import json

import pytest

from backend.services.runtime.analysis_selection import (
    MAX_CSV_BYTES, MAX_MANIFEST_BYTES, MAX_ROWS, validate_analysis_selection,
)


RUN = "outputs/T001/.work/p1/a1"
SOURCE = "Use all samples. Use alpha=0.05. Report the estimate as percent."
BINDING = {"path": "final_answer.json", "field": "answer"}


def manifest():
    return {
        "schema": "analysis-selection-v1",
        "parameters": [
            {"name": "alpha", "value": 0.05, "source": "user", "quote": "Use alpha=0.05."},
            {"name": "k", "value": 2, "source": "data_selected", "value_column": "effective_complexity"},
        ],
        "analysis": {
            "status": "selected", "source": "data_selected", "selected_id": "m1",
            "implementation": "statsmodels.OLS", "centering": "none", "intercept": True,
            "effective_complexity": 2, "candidates_path": "tables/candidates.csv",
            "comparable_group": {"cohort": "all"},
            "rule": {"metric_column": "AIC", "direction": "min", "ties": "reject"},
        },
        "result": {
            "path": "tables/results.csv", "id_column": "candidate_id", "row_id": "m1",
            "value_column": "estimate", "unit_column": "unit", "value_type": "number",
            "source_unit": "proportion", "reported_unit": "percent", "reported_value": 25,
            "scale": 100, "offset": 0, "decimal_places": 1, "rounding": "half_even",
            "answer_path": "final_answer.json", "answer_field": "answer",
        },
    }


def files():
    return {
        "tables/candidates.csv": (
            "candidate_id,cohort,implementation,centering,intercept,effective_complexity,AIC,estimate,unit\n"
            "m1,all,statsmodels.OLS,none,true,2,10,0.25,proportion\n"
            "m2,all,statsmodels.OLS,none,true,3,12,0.4,proportion\n"
        ).encode(),
        "tables/results.csv": b"candidate_id,estimate,unit\nm1,0.25,proportion\nm2,0.4,proportion\n",
        "final_answer.json": b'{"answer":25}',
    }


def run(value=None, *, source=SOURCE, data=None, binding=BINDING, receipts=None, calls=None, raw=None, reader=None):
    value, data = manifest() if value is None else value, files() if data is None else data
    receipts = receipts if receipts is not None else [
        {"path": RUN + "/" + path, "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        for path, content in data.items()]

    def read(receipt, maximum):
        if calls is not None:
            calls.append((receipt["path"], maximum))
        return data[receipt["path"][len(RUN) + 1:]]

    return validate_analysis_selection(raw or json.dumps(value).encode(), source_request=source,
        run_dir=RUN, verified_outputs=receipts, read_verified=reader or read, answer_binding=binding)


def test_table_rule_parameter_units_rounding_and_answer_are_bound():
    result = run()
    assert result["status"] == "passed" and result["scientific_validation"] is False
    assert result["selected_id"] == "m1" and result["candidate_rule_checked"] is True
    assert result["comparable_candidate_count"] == 2 and result["result_checked"] is True
    assert result["user_quote_count"] == 1 and result["provisional_defaults"] == []
    assert result["user_quote_validation"] == "exact_presence_only_not_semantic_entailment"
    assert len(result["verified_files"]) == 3


def test_same_candidate_and_result_table_is_read_only_once():
    value, calls = manifest(), []
    value["result"]["path"] = value["analysis"]["candidates_path"]
    result = run(value, calls=calls)
    assert len(calls) == len(result["verified_files"]) == 2


@pytest.mark.parametrize("direction,chosen", [("min", "m1"), ("max", "m2")])
def test_metric_not_forced_to_aic_and_direction_is_declared(direction, chosen):
    value, data = manifest(), files()
    data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",AIC,", b",cross_validation_score,")
    value["analysis"]["rule"].update(metric_column="cross_validation_score", direction=direction)
    if chosen == "m2":
        value["analysis"].update(selected_id="m2", effective_complexity=3)
        value["parameters"][1]["value"] = 3
        value["result"].update(row_id="m2", reported_value=40)
        data["final_answer.json"] = b'{"answer":40}'
    assert run(value, data=data)["selected_id"] == chosen


def test_provisional_defaults_are_visible_not_promoted_to_scientific_validation():
    value = manifest()
    value["analysis"] = {key: val for key, val in value["analysis"].items()
                         if key not in {"candidates_path", "comparable_group", "rule"}}
    value["analysis"].update(source="model_default", reason="Simple descriptive baseline.",
                             limitation="No alternative model comparison was requested or performed.")
    value["parameters"] = [{"name": "alpha", "value": 0.05, "source": "model_default",
                            "reason": "A conventional display threshold.", "limitation": "Not user-specified or preregistered."}]
    result = run(value)
    assert result["candidate_rule_checked"] is False
    assert result["scientific_validation"] is False
    assert {row["name"] for row in result["provisional_defaults"]} == {"primary_analysis", "alpha"}
    assert all(row["status"] == "provisional_unvalidated" for row in result["provisional_defaults"])


@pytest.mark.parametrize("change", [
    {"source": "preregistered"}, {"source": "user", "quote": "Pre-registered alpha=0.05"},
    {"source": "user", "quote": " "}, {"source": "model_default", "reason": "Because", "limitation": ""},
    {"source": "user", "quote": "Use alpha=0.05.", "preregistered": True},
])
def test_unproven_user_or_preregistered_claims_are_not_accepted(change):
    value = manifest()
    value["parameters"][0] = {"name": "alpha", "value": 0.05, **change}
    with pytest.raises(ValueError):
        run(value)


def test_user_selected_analysis_requires_exact_frozen_quote():
    value = manifest()
    value["analysis"] = {key: val for key, val in value["analysis"].items()
                         if key not in {"candidates_path", "comparable_group", "rule"}}
    value["analysis"].update(source="user", quote="Use all samples.")
    value["parameters"] = []
    assert run(value)["user_quote_count"] == 1
    # Presence only: the receipt deliberately does not certify interpretation.
    assert run(value)["scientific_validation"] is False
    with pytest.raises(ValueError, match="exact frozen-request"):
        run(value, source="A different original request")


def test_not_applicable_remains_visible_and_does_not_bypass_bound_answer():
    value = {"schema": "analysis-selection-v1", "parameters": [],
             "analysis": {"status": "not_applicable", "reason": "File formatting only, no analytic result."}, "result": None}
    result = run(value, data={}, binding=None)
    assert result["analysis_status"] == "not_applicable" and result["result_checked"] is False
    with pytest.raises(ValueError, match="cannot be omitted"):
        run(value)
    value["result"] = manifest()["result"]
    assert run(value)["result_checked"] is True
    value["parameters"] = [manifest()["parameters"][1]]
    with pytest.raises(ValueError, match="checked primary"):
        run(value)


@pytest.mark.parametrize("extra", [{"rule": {"metric_column": "AIC"}}, {"reason": ""}, {"source": "data_selected"}])
def test_not_applicable_cannot_hide_a_selection_rule(extra):
    value = {"schema": "analysis-selection-v1", "parameters": [],
             "analysis": {"status": "not_applicable", "reason": "No selection", **extra}, "result": None}
    with pytest.raises(ValueError):
        run(value, binding=None)


@pytest.mark.parametrize("which", ["reported", "final", "row", "unit", "source-unit", "conversion", "rounding", "binding-path", "binding-field"])
def test_result_cannot_disagree_with_actual_table_or_answer(which):
    value, data = manifest(), files()
    if which == "reported": value["result"]["reported_value"] = 26
    elif which == "final": data["final_answer.json"] = b'{"answer":26}'
    elif which == "row": value["result"]["row_id"] = "m2"
    elif which == "unit": data["tables/results.csv"] = data["tables/results.csv"].replace(b"proportion", b"odds_ratio")
    elif which == "source-unit": value["result"]["source_unit"] = "odds_ratio"
    elif which == "conversion": value["result"]["scale"] = 10
    elif which == "rounding": value["result"]["rounding"] = "runtime_default"
    elif which == "binding-path": value["result"]["answer_path"] = "different.json"
    else: value["result"]["answer_field"] = "question_id"
    with pytest.raises(ValueError):
        run(value, data=data)


@pytest.mark.parametrize("rounding,answer", [("half_even", 0.12), ("half_up", 0.13)])
def test_rounding_is_explicit_and_decimal_not_binary_float(rounding, answer):
    value, data = manifest(), files()
    data["tables/results.csv"] = data["tables/results.csv"].replace(b"m1,0.25,", b"m1,0.125,")
    value["result"].update(reported_unit="proportion", scale=1, decimal_places=2, rounding=rounding, reported_value=answer)
    data["final_answer.json"] = json.dumps({"answer": answer}).encode()
    assert run(value, data=data)["result_checked"] is True


def test_string_result_has_exact_table_and_answer_binding():
    value, data = manifest(), files()
    result = value["result"]
    for key in ("scale", "offset", "decimal_places", "rounding"):
        result.pop(key)
    result.update(value_type="string", source_unit="category", reported_unit="category", reported_value="group A")
    data["tables/results.csv"] = b"candidate_id,estimate,unit\nm1,group A,category\n"
    data["final_answer.json"] = b'{"answer":"group A"}'
    assert run(value, data=data)["result_checked"]
    data["final_answer.json"] = b'{"answer":"group B"}'
    with pytest.raises(ValueError, match="disagree"):
        run(value, data=data)


@pytest.mark.parametrize("which", ["not-best", "one-candidate", "wrong-group", "duplicate-id", "missing-meta", "wrong-implementation", "wrong-intercept", "wrong-complexity", "parameter"])
def test_candidates_need_unique_comparable_rows_and_consistent_metadata(which):
    value, data = manifest(), files()
    if which == "not-best": data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",3,12,", b",3,9,")
    elif which == "one-candidate": data["tables/candidates.csv"] = b"\n".join(data["tables/candidates.csv"].splitlines()[:2]) + b"\n"
    elif which == "wrong-group": data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b"m2,all,", b"m2,different,", 1)
    elif which == "duplicate-id": data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b"m2,", b"m1,")
    elif which == "missing-meta": data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",centering,", b",rank_name,")
    elif which == "wrong-implementation": value["analysis"]["implementation"] = "different.OLS"
    elif which == "wrong-intercept": value["analysis"]["intercept"] = False
    elif which == "wrong-complexity": value["analysis"]["effective_complexity"] = 4
    else: value["parameters"][1]["value"] = 3
    with pytest.raises(ValueError):
        run(value, data=data)


@pytest.mark.parametrize("csv_true,csv_false", [("true", "false"), ("True", "False"), ("TRUE", "FALSE"), ("TrUe", "FaLsE")])
@pytest.mark.parametrize("intercept", [True, False])
def test_csv_booleans_accept_python_r_and_case_variants_without_changing_json_types(csv_true, csv_false, intercept):
    value, data = manifest(), files()
    cell = csv_true if intercept else csv_false
    data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",true,", ("," + cell + ",").encode())
    value["analysis"]["intercept"] = intercept
    value["parameters"].append({"name": "include_intercept", "value": intercept,
                                "source": "data_selected", "value_column": "intercept"})
    assert run(value, data=data)["candidate_rule_checked"] is True
    value["analysis"]["intercept"] = not intercept
    with pytest.raises(ValueError, match="differs"):
        run(value, data=data)


@pytest.mark.parametrize("cell", ["1", "0", "yes", "no", "", " True", "false ", "NA", "None", "T", "F", "NOT_APPLICABLE"])
def test_csv_intercept_does_not_coerce_numeric_missing_padded_or_nonboolean_values(cell):
    data = files()
    data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",true,", ("," + cell + ",").encode())
    with pytest.raises(ValueError, match="CSV boolean"):
        run(data=data)


@pytest.mark.parametrize("value", [1, 0, "true", "FALSE", [], {}])
def test_json_intercept_remains_strict_even_when_csv_uses_standard_uppercase(value):
    document, data = manifest(), files()
    document["analysis"]["intercept"] = value
    data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",true,", b",TRUE,")
    with pytest.raises(ValueError, match="Intercept must be boolean"):
        run(document, data=data)


def test_tied_candidates_must_use_the_declared_tie_policy():
    value, data = manifest(), files()
    data["tables/candidates.csv"] = data["tables/candidates.csv"].replace(b",3,12,", b",3,10,")
    with pytest.raises(ValueError, match="tied"):
        run(value, data=data)
    value["analysis"]["rule"]["ties"] = "id_ascending"
    assert run(value, data=data)["selected_id"] == "m1"


@pytest.mark.parametrize("number", [b"NaN", b"Infinity", b"-Infinity", b"true", b'"25"', b"1e999999", b"0e999999"])
def test_final_numeric_answer_rejects_nonfinite_bool_string_or_extreme_number(number):
    data = files()
    data["final_answer.json"] = b'{"answer":' + number + b"}"
    with pytest.raises(ValueError):
        run(data=data)


@pytest.mark.parametrize("where", ["manifest", "answer", "header", "result-id"])
def test_duplicate_keys_headers_or_result_ids_are_ambiguous(where):
    value, data = manifest(), files()
    raw = None
    if where == "manifest": raw = json.dumps(value).replace('"schema":', '"schema":"analysis-selection-v1","schema":', 1).encode()
    elif where == "answer": data["final_answer.json"] = b'{"answer":25,"answer":26}'
    elif where == "header": data["tables/results.csv"] = b"candidate_id,estimate,estimate,unit\nm1,0.25,0.5,proportion\n"
    else: data["tables/results.csv"] += b"m1,0.6,proportion\n"
    with pytest.raises(ValueError):
        run(value, data=data, raw=raw)


@pytest.mark.parametrize("path", ["/etc/passwd", "../result.csv", "x/../result.csv", "x//r.csv", "x/.hidden", "C:/result.csv", "a\\b.csv", "x\x00.csv"])
def test_referenced_paths_cannot_escape_current_run(path):
    value = manifest()
    value["analysis"]["candidates_path"] = path
    with pytest.raises(ValueError):
        run(value)


def test_receipt_missing_duplicated_other_run_or_bytes_changed_are_rejected_before_trusting_content():
    data = files()
    original = [{"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for path, raw in data.items()]
    for receipts in (original[1:], original + [original[0]], [{**r, "path": r["path"].replace("/a1/", "/a2/")} for r in original]):
        with pytest.raises(ValueError, match="one verified current-Run"):
            run(receipts=receipts)
    with pytest.raises(ValueError, match="bytes differ"):
        run(receipts=original, reader=lambda receipt, maximum: b"not the receipt bytes")


def test_bounds_and_invalid_shapes_fail_closed_without_large_reads():
    with pytest.raises(ValueError, match="byte limit"):
        run(raw=b" " * (MAX_MANIFEST_BYTES + 1))
    calls = []
    with pytest.raises(ValueError, match="oversized"):
        run(receipts=[{"path": RUN + "/tables/candidates.csv", "bytes": MAX_CSV_BYTES + 1, "sha256": "a" * 64}], calls=calls)
    assert calls == []
    data = files()
    data["tables/candidates.csv"] = b"a\n" + b"x\n" * (MAX_ROWS + 1)
    with pytest.raises(ValueError, match="row limit"):
        run(data=data)
    for field, bad in (("direction", []), ("ties", {})):
        value = manifest()
        value["analysis"]["rule"][field] = bad
        with pytest.raises(ValueError):
            run(value)
    for field, bad in (("rounding", []), ("value_type", {}), ("decimal_places", True), ("reported_value", False)):
        value = manifest()
        value["result"][field] = bad
        with pytest.raises(ValueError):
            run(value)


def test_parameter_name_duplicate_and_self_attested_validation_flags_rejected():
    value = manifest()
    value["parameters"].append(deepcopy(value["parameters"][0]))
    with pytest.raises(ValueError, match="unique"):
        run(value)
    for key in ("validated", "scientific_validation", "preregistered"):
        value = manifest()
        value[key] = True
        with pytest.raises(ValueError, match="manifest"):
            run(value)


@pytest.mark.parametrize("where", ["reason", "name", "quote", "answer", "key", "duplicate-key"])
def test_escaped_lone_surrogates_fail_before_a_receipt_can_be_persisted(where):
    value, data = manifest(), files()
    if where == "reason":
        value["analysis"] = {"status": "not_applicable", "reason": "\ud800"}
        value["parameters"] = []
    elif where == "name": value["parameters"][0]["name"] = "\ud800"
    elif where == "quote": value["parameters"][0]["quote"] = "\udfff"
    elif where == "answer": data["final_answer.json"] = b'{"answer":"\\ud800"}'
    elif where == "duplicate-key":
        data["final_answer.json"] = b'{"answer":25,"\\ud800":1,"\\ud800":2}'
    else: value["\ud800"] = "bad key"
    with pytest.raises(ValueError, match="UTF-8"):
        run(value, data=data)


def choice_case(*, nearest=False):
    value, data = manifest(), files()
    source = SOURCE + " Options: A: 25; B: 50. Choose the closest value."
    mapping = {"kind": "numeric_nearest" if nearest else "numeric_exact", "choices": [
        {"label": "A", "value": 25, "quote": "A: 25"},
        {"label": "B", "value": 50, "quote": "B: 50"},
    ]}
    if nearest:
        mapping["rule_quote"] = "Choose the closest value."
    value["result"]["answer_mapping"] = mapping
    data["final_answer.json"] = b'{"answer":"A"}'
    return value, data, source


@pytest.mark.parametrize("nearest", [False, True])
def test_numeric_choice_mapping_keeps_real_numeric_result_and_quotes_original_options(nearest):
    value, data, source = choice_case(nearest=nearest)
    result = run(value, data=data, source=source)
    assert result["answer_mapping_kind"] == ("numeric_nearest" if nearest else "numeric_exact")
    assert result["answer_mapping_quote_count"] == (3 if nearest else 2)
    assert result["scientific_validation"] is False
    assert value["result"]["reported_value"] == 25


@pytest.mark.parametrize("mutation", ["unquoted-value", "unquoted-label", "invented-quote", "duplicate-value", "duplicate-label", "bool-value", "wrong-answer", "unmatched", "rule-shape"])
def test_mcq_mapping_does_not_allow_an_arbitrary_answer_label(mutation):
    value, data, source = choice_case()
    mapping = value["result"]["answer_mapping"]
    if mutation == "unquoted-value": mapping["choices"][0]["value"] = 26
    elif mutation == "unquoted-label": mapping["choices"][0]["label"] = "C"
    elif mutation == "invented-quote": mapping["choices"][0]["quote"] = "A: 999"
    elif mutation == "duplicate-value": mapping["choices"][1] = {"label": "B", "value": 25, "quote": "B: 25"}; source += " B: 25"
    elif mutation == "duplicate-label": mapping["choices"][1]["label"] = "A"
    elif mutation == "bool-value": mapping["choices"][0]["value"] = True
    elif mutation == "wrong-answer": data["final_answer.json"] = b'{"answer":"B"}'
    elif mutation == "rule-shape": mapping["kind"] = []
    else:
        value["result"]["reported_value"] = 30
        data["tables/results.csv"] = data["tables/results.csv"].replace(b"m1,0.25,", b"m1,0.3,")
    with pytest.raises(ValueError):
        run(value, data=data, source=source)


def test_nearest_requires_explicit_original_rule_and_rejects_equal_distance():
    value, data, source = choice_case(nearest=True)
    with pytest.raises(ValueError, match="explicit closest"):
        run(value, data=data, source=source.replace("Choose the closest value.", "Choose a value."))
    value["result"]["answer_mapping"]["rule_quote"] = "Use all samples."
    with pytest.raises(ValueError, match="explicit closest"):
        run(value, data=data, source=source)
    value["result"]["answer_mapping"]["rule_quote"] = "Choose the closest value."
    value["result"]["reported_value"] = 37.5
    data["tables/results.csv"] = data["tables/results.csv"].replace(b"m1,0.25,", b"m1,0.375,")
    with pytest.raises(ValueError, match="ties"):
        run(value, data=data, source=source)


def test_nearest_uses_unrounded_statistic_not_display_rounding_to_select_the_answer():
    value, data, _ = choice_case(nearest=True)
    source = SOURCE + " A: 0.2; B: 0.4. Choose the closest value."
    value["result"].update(
        source_unit="proportion", reported_unit="proportion", reported_value=0,
        scale=1, decimal_places=0,
        answer_mapping={"kind": "numeric_nearest", "rule_quote": "Choose the closest value.", "choices": [
            {"label": "A", "value": 0.2, "quote": "A: 0.2"},
            {"label": "B", "value": 0.4, "quote": "B: 0.4"}]})
    data["tables/results.csv"] = b"candidate_id,estimate,unit\nm1,0.33,proportion\n"
    data["final_answer.json"] = b'{"answer":"B"}'
    assert run(value, data=data, source=source)["answer_mapping_kind"] == "numeric_nearest"
    data["final_answer.json"] = b'{"answer":"A"}'
    with pytest.raises(ValueError, match="label disagrees"):
        run(value, data=data, source=source)


def test_nearest_distance_preserves_bounded_extreme_precision_instead_of_inventing_a_tie():
    value, data, _ = choice_case(nearest=True)
    source = SOURCE + " A: 1e-308; B: -1e-308. Choose the closest value."
    value["result"].update(
        source_unit="count", reported_unit="count", reported_value=1e308,
        scale=1, decimal_places=0,
        answer_mapping={"kind": "numeric_nearest", "rule_quote": "Choose the closest value.", "choices": [
            {"label": "A", "value": 1e-308, "quote": "A: 1e-308"},
            {"label": "B", "value": -1e-308, "quote": "B: -1e-308"}]})
    data["tables/results.csv"] = b"candidate_id,estimate,unit\nm1,1e308,count\n"
    assert run(value, data=data, source=source)["answer_mapping_kind"] == "numeric_nearest"


def test_string_mapping_is_exact_and_cannot_skip_the_underlying_table_value():
    value, data, source = choice_case()
    result = value["result"]
    for key in ("scale", "offset", "decimal_places", "rounding"):
        result.pop(key)
    result.update(value_type="string", source_unit="category", reported_unit="category", reported_value="positive",
        answer_mapping={"kind": "string_exact", "choices": [
            {"label": "A", "value": "positive", "quote": "A: positive"},
            {"label": "B", "value": "negative", "quote": "B: negative"}]})
    source = SOURCE + " A: positive; B: negative"
    data["tables/results.csv"] = b"candidate_id,estimate,unit\nm1,positive,category\n"
    assert run(value, data=data, source=source)["answer_mapping_kind"] == "string_exact"
    data["tables/results.csv"] = data["tables/results.csv"].replace(b"positive", b"negative")
    with pytest.raises(ValueError, match="disagree"):
        run(value, data=data, source=source)
