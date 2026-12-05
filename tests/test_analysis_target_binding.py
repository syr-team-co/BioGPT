"""Synthetic target binding and trusted-table checks; no model/files/services."""
from copy import deepcopy
import hashlib
import json

import pytest

from backend.services.runtime.analysis_target_binding import (
    MAX_ROWS, MAX_SOURCE_CHARS, check_target_results, compile_target_policy,
    critical_analysis_hints, parse_target_table, validate_target_policy,
)


def tables(value="2", unit="genes", ids=("g1", "g2")):
    return {
        "deliverables/results.csv": (["id","value","unit"], [{"id":"primary","value":value,"unit":unit}]),
        "deliverables/members.csv": (["gene_id"], [{"gene_id":item} for item in ids]),
    }


def result(identifier="target_1", kind="count"):
    return {"target_id":identifier,"statistic_kind":kind,
        "result_ref":{"path":"deliverables/results.csv","id_column":"id","row_id":"primary",
                      "value_column":"value","unit_column":"unit"},
        "members":{"path":"deliverables/members.csv","id_column":"gene_id"}}


def check(source="How many genes are differentially expressed?", *, data=None, values=None, explicit=None):
    data = tables() if data is None else data
    values = [result()] if values is None else values
    policy = compile_target_policy(source, explicit)
    calls = []
    def read(path):
        calls.append(path)
        return data[path]
    receipt = check_target_results(policy, source, values, read_table=read)
    return receipt, calls


@pytest.mark.parametrize("marker", ["Example:","e.g.:","Quoted:","示例：","引用："])
def test_multiline_example_target_is_not_user_authority(marker):
    policy=compile_target_policy(marker+"\nHow many genes are significant?\n\nPlease resize the figure.")
    assert policy["targets"]==[]


@pytest.mark.parametrize("example", ["Example:\nA: 0.1\nB: 0.2", "```text\nA: 0.1\nB: 0.2\n```",
    "~~~\nA: 0.1\nB: 0.2\n~~~","> A: 0.1\n> B: 0.2",'"A: 0.1"\n"B: 0.2"'])
def test_example_options_do_not_conflict_with_real_count(example):
    policy=compile_target_policy("How many genes are significant?\n"+example)
    assert len(policy["targets"])==1
    assert policy["issues"]==[]


def test_example_reset_and_unicode_anchor_preserve_exact_original_offsets():
    source="示例：\nHow many genes are significant?\n\n请统计基因的数量。\nA: 0.1\nB: 0.2"
    policy=compile_target_policy(source)
    assert len(policy["targets"])==1
    anchor=policy["targets"][0]["source_anchor"]
    assert source[anchor["start"]:anchor["end"]]=="请统计基因的数量。"
    assert [issue["code"] for issue in policy["issues"]]==["TARGET_SOURCE_OPTION_CONFLICT"]


@pytest.mark.parametrize("source,kind,unit", [
    ("How many genes are significant (p-value < .05)?", "count", "genes"),
    ("Using DESeq2 for differential expression analysis, how many genes show significant expression?", "count", "genes"),
    ("How many enriched pathways using KEGG are significant?", "count", "pathways"),
    ("What is the number of distinct patients in the cohort?", "count", "patients"),
    ("Please count the eligible samples.", "count", "samples"),
    ("有多少条通路显著？", "count", "pathways"),
    ("请统计基因的数量。", "count", "genes"),
    ("报告p值。", "p_value", "probability"),
    ("What is the p-value of the gene count?", "p_value", "probability"),
    ("Compute the adjusted p-value for the difference in counts.", "p_value", "probability"),
    ("Calculate the p-value of how many genes passed a count filter, then summarize.", "p_value", "probability"),
])
def test_narrow_grammar_not_keyword_count(source,kind,unit):
    policy=compile_target_policy(source)
    assert len(policy["targets"])==1
    target=policy["targets"][0]
    assert (target["statistic_kind"],target["unit"])==(kind,unit)
    anchor=target["source_anchor"]
    assert source[anchor["start"]:anchor["end"]]==anchor["text"]
    assert validate_target_policy(policy,source)==policy


@pytest.mark.parametrize("source", [
    "Explain the phrase 'how many genes'.", "Example: How many genes are significant?",
    "> How many genes are significant?", '"How many genes?"',
    "```text\nHow many genes are significant?\n```", "Do not count genes; summarize the report.",
    "How many genes per sample are expected?", "How many genes on average?",
    "How many genes as a percentage?", "Count the genes' p-values.",
    "How many genes and report their p-values?", "统计基因表达的p值。",
    "Count the genes and pathways.", "What is the p-value threshold?", "Report the p-value ratio.",
    "What is the p-value definition?", "Report the p-value expressed as -log10(p).",
    "Summarize the data and choose an appropriate method.",
])
def test_ambiguous_examples_negation_rates_are_not_authoritative(source):
    assert compile_target_policy(source)["mode"]=="unknown"
    assert compile_target_policy(source)["targets"]==[]


@pytest.mark.parametrize("source",["Resize figure.png to 1200 px.","Please recolor the figure.","调整图片大小。","重命名结果文件。"])
def test_non_statistical_tasks_do_not_need_statistical_evidence(source):
    policy=compile_target_policy(source)
    assert policy["mode"]=="not_statistical"
    receipt=check_target_results(policy,source,[],read_table=lambda p:pytest.fail("No table read"))
    assert receipt["passed"] and not receipt["checked_targets"]


def test_multiple_targets_and_unicode_offsets():
    source="说明：保留原始文件。\nHow many genes are significant?\nReport the p-value of the comparison."
    policy=compile_target_policy(source)
    assert [r["statistic_kind"] for r in policy["targets"]]==["count","p_value"]
    for row in policy["targets"]:
        a=row["source_anchor"];assert source[a["start"]:a["end"]]==a["text"]


def test_unknown_model_declaration_cannot_promote_itself():
    source="Please explore the data."
    receipt,_=check(source,values=[result()])
    assert not receipt["passed"] and receipt["issues"][0]["code"]=="TARGET_UNCONFIRMED"


def test_structured_explicit_only_by_callers_human_boundary():
    declarations=[{"target_id":"user_goal","statistic_kind":"count","unit":"pathways","description":"Count the selected pathways"}]
    policy=compile_target_policy("Produce the analysis.",declarations)
    assert policy["targets"][0]["authority"]=="human_structured"
    assert policy["targets"][0]["source_anchor"] is None
    declarations[0]["unit"]="genes"
    assert policy["explicit_targets"][0]["unit"]=="pathways"
    assert validate_target_policy(policy,"Produce the analysis.")==policy


@pytest.mark.parametrize("change", ["source_sha256","policy_sha256","mode","target_unit","anchor"])
def test_policy_mutation_cannot_be_validated_as_original_source(change):
    source="How many genes?";policy=compile_target_policy(source)
    if change=="target_unit":policy["targets"][0]["unit"]="probability"
    elif change=="anchor":policy["targets"][0]["source_anchor"]["start"]=1
    else:policy[change]="mutated"
    with pytest.raises(ValueError):validate_target_policy(policy,source)


def test_rehashed_model_quantity_still_fails_independent_recompile():
    source="How many genes?";policy=compile_target_policy(source)
    policy["targets"][0]["statistic_kind"]="p_value"
    without={k:v for k,v in policy.items() if k!="policy_sha256"}
    policy["policy_sha256"]=hashlib.sha256(json.dumps(without,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    with pytest.raises(ValueError):validate_target_policy(policy,source)


@pytest.mark.parametrize("source",["\x00", "\ud800", "a"*(MAX_SOURCE_CHARS+1), None, 12])
def test_invalid_source_boundaries(source):
    with pytest.raises(ValueError):compile_target_policy(source)


def test_count_options_conflict_does_not_reinterpret_target():
    source="How many pathways are enriched?\nA: 4.25E-04\nB: 1.08E-04\nC: 6.25E-07\nD: 6.46E-05"
    policy=compile_target_policy(source)
    assert policy["targets"][0]["statistic_kind"]=="count"
    assert policy["issues"][0]["code"]=="TARGET_SOURCE_OPTION_CONFLICT"
    receipt,_=check(source,data=tables(unit="pathways"))
    assert not receipt["passed"]  # Correct recorded count cannot cure inconsistent question/options.


def test_integer_options_do_not_create_false_conflict():
    assert not compile_target_policy("How many genes?\nA: 0\nB: 1\nC: 2")["issues"]


def test_count_recomputed_from_actual_ids_not_tags():
    receipt,calls=check()
    assert receipt["passed"] and receipt["checked_targets"][0]["unique_member_count"]==2
    assert receipt["scientific_validation"] is False
    assert receipt["checked_targets"][0]["membership_semantics_verified"] is False
    assert calls==["deliverables/results.csv","deliverables/members.csv"]


def test_unique_id_count_not_naive_row_count():
    receipt,_=check(data=tables(ids=("g1","g1","g2")))
    assert receipt["passed"]
    assert receipt["checked_targets"][0]["member_row_count"]==3
    assert receipt["checked_targets"][0]["unique_member_count"]==2


@pytest.mark.parametrize("value",["0.000203","-1","3"])
def test_real_numeric_value_cannot_be_made_count_by_unit_tag(value):
    receipt,_=check(data=tables(value=value))
    assert not receipt["passed"]
    assert receipt["issues"][0]["code"] in {"TARGET_COUNT_NONINTEGER","TARGET_COUNT_MISMATCH"}


def test_integer_alone_without_members_not_verified():
    value=result();del value["members"]
    receipt,_=check(values=[value])
    assert receipt["issues"][0]["code"]=="TARGET_COUNT_MEMBERS_REQUIRED"


def test_summary_rows_cannot_impersonate_member_ids():
    value=result();value["members"]={"path":"deliverables/results.csv","id_column":"id"}
    receipt,_=check(values=[value],data=tables(value="1"))
    assert not receipt["passed"] and receipt["issues"][0]["code"]=="TARGET_COUNT_MEMBERS_REQUIRED"


def test_fake_value_in_model_shape_cannot_replace_actual_result():
    value=result();value["value"]=2;value["unit"]="genes"
    receipt,_=check(values=[value],data=tables(value="0.002"))
    assert not receipt["passed"] and receipt["issues"][0]["code"]=="TARGET_RESULT_SHAPE"


def test_pvalue_goal_not_count_of_pvalues():
    source="What is the p-value of the gene count?"
    value=result(kind="p_value");del value["members"]
    receipt,_=check(source,data=tables(value="0.002",unit="p-value"),values=[value])
    assert receipt["passed"] and not receipt["scientific_validation"]


def test_count_to_pvalue_mismatch_detected_before_data_access():
    policy=compile_target_policy("How many genes?")
    r=check_target_results(policy,"How many genes?",[result(kind="p_value")],read_table=lambda p:pytest.fail("not needed"))
    assert r["issues"][0]["code"]=="TARGET_QUANTITY_MISMATCH"


@pytest.mark.parametrize("value",["NaN","Infinity","1e99999","true","", "2.3.4"])
def test_nonfinite_and_invalid_csv_value(value):
    receipt,_=check(data=tables(value=value))
    assert not receipt["passed"]


def test_wrong_actual_unit_not_overridden_by_declared_kind():
    receipt,_=check(data=tables(value="0.02",unit="probability"))
    assert receipt["issues"][0]["code"]=="TARGET_UNIT_MISMATCH"


@pytest.mark.parametrize("value",["-0.01","1.01"])
def test_pvalue_range(value):
    r=result(kind="p_value");del r["members"]
    receipt,_=check("Report the p-value.",data=tables(value=value,unit="probability"),values=[r])
    assert receipt["issues"][0]["code"]=="TARGET_PROBABILITY_RANGE"


def test_zero_count_header_only_witness():
    empty=parse_target_table(b"gene_id\n",allow_empty=True)
    data=tables(value="0");data["deliverables/members.csv"]=empty
    assert check(data=data)[0]["passed"]
    with pytest.raises(ValueError):parse_target_table(b"gene_id\n")


@pytest.mark.parametrize("raw",[b"",b"a,a\n1,2\n",b"id\n1,2\n",b"id\n\x00\n",b"\xff",b"id\n"+b"x\n"*(MAX_ROWS+1)])
def test_bad_table_bytes(raw):
    with pytest.raises(ValueError):parse_target_table(raw,allow_empty=True)


@pytest.mark.parametrize("path",["../other.csv","/absolute.csv",".work/other.csv","a\\b.csv","a//b.csv","C:/other.csv"])
def test_paths_cannot_escape_current_run(path):
    value=result();value["members"]["path"]=path
    assert not check(values=[value])[0]["passed"]


def test_empty_member_ids_are_not_silently_counted():
    assert not check(data=tables(ids=("g1","")))[0]["passed"]


def test_duplicate_result_rows_not_chosen_opportunistically():
    data=tables();data["deliverables/results.csv"][1].append({"id":"primary","value":"2","unit":"genes"})
    assert not check(data=data)[0]["passed"]


def test_shared_tables_read_once_for_multiple_targets():
    source="How many genes?\nCount the distinct genes."
    receipt,calls=check(source,values=[result(),result(identifier="target_2")])
    assert receipt["passed"] and len(receipt["checked_targets"])==2
    assert len(calls)==2


def test_hints_do_not_freeze_defaults_or_trigger_models():
    hints=critical_analysis_hints("Use DESeq2 and KEGG enrichment.")
    assert {r["code"] for r in hints}=={"DESEQ2_SCOPE","ENRICHMENT_DEFINITION"}
    assert all(r["binding"] is False for r in hints)
    assert compile_target_policy("Use DESeq2 and KEGG enrichment.")["targets"]==[]


def test_all_inputs_are_unchanged_by_check():
    source="How many genes?";policy=compile_target_policy(source);values=[result()];data=tables()
    original=deepcopy((policy,values,data))
    check_target_results(policy,source,values,read_table=data.__getitem__)
    assert (policy,values,data)==original
