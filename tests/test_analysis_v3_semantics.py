"""Bounded source quantity / recorded methodology tests, entirely synthetic."""
from copy import deepcopy
import hashlib
import json

import pytest

from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError
from backend.services.runtime.analysis_request_binding import compile_request_binding
from backend.services.runtime.analysis_v3_semantics import verify_semantics

ROOT = "outputs/synthetic/.work/p1/a1"
PRIMARY = {"path": "deliverables/results.csv", "id_column": "id", "row_id": "primary",
    "value_column": "value", "unit_column": "unit", "value_type": "number",
    "source_unit": "genes", "reported_unit": "genes", "answer_path": "deliverables/final_answer.json", "answer_field": "answer"}


def setup(source="How many genes are significant?", *, content=None):
    content = content or {"deliverables/results.csv": b"id,value,unit\nprimary,2,genes\n",
        "deliverables/members.csv": b"gene_id\ng1\ng2\n"}
    manifest = {"schema": "analysis-selection-v3", "parameters": [],
        "analysis": {"status": "not_applicable", "reason": "Synthetic exact count"}, "result": {},
        "target_evidence": [{"target_id": "target_1", "statistic_kind": "count", "result_id": "primary",
            "members": {"path": "deliverables/members.csv", "id_column": "gene_id"}}]}
    contract = {"analysis_selection_policy": {"version": "analysis-selection-v3", "mode": "full", "path": "deliverables/evidence.json"},
        "source_request": source, "analysis_request_binding": compile_request_binding(source, mode="full"),
        "output_dir": ROOT, "action_id": "a1", "execution_run_id": "r1"}
    completion = {"verified": True, "action_id": "a1", "execution_run_id": "r1", "verified_outputs": [
        {"path": ROOT + "/" + path, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
        for path, raw in content.items()]}
    receipt = {"status": "passed", "evidence_schema": "analysis-selection-v3", "scientific_validation": False,
        "action_id": "a1", "execution_run_id": "r1", "primary_result": deepcopy(PRIMARY)}
    calls = []
    def read(row, limit):
        calls.append(row["path"])
        assert limit <= 1048576
        return content[row["path"][len(ROOT) + 1:]]
    return manifest, contract, completion, receipt, read, calls


def check(fixture):
    manifest, contract, completion, receipt, read, _ = fixture
    return verify_semantics(json.dumps(manifest).encode(), contract=contract,
        completion=completion, receipt=receipt, read_verified=read)


def codes(fixture):
    with pytest.raises(AnalysisEvidenceError) as caught:
        check(fixture)
    return {row["code"] for row in caught.value.issues}


def ref(path="deliverables/secondary.csv", row="secondary"):
    return {"path": path, "id_column": "id", "row_id": row, "value_column": "value", "unit_column": "unit"}


def test_primary_count_real_members_and_receipts_not_scientific_truth():
    item = setup()
    before = deepcopy(item[:4])
    receipt = check(item)
    assert receipt["status"] == "passed"
    assert receipt["schema"] == "analysis-v3-semantics-receipt-v1"
    assert receipt["scientific_validation"] is False
    assert receipt["primary_final_answer_bound"] is True
    assert receipt["additional_final_answer_mapping_verified"] is False
    assert receipt["target_check"]["checked_targets"][0]["unique_member_count"] == 2
    assert receipt["target_check"]["checked_targets"][0]["membership_semantics_verified"] is False
    assert len(receipt["verified_files"]) == 2
    assert item[:4] == before


@pytest.mark.parametrize("value,members,valid", [("0", b"gene_id\n", True), ("1", b"gene_id\ng1\ng1\n", True),
    ("2", b"gene_id\ng1\n", False), ("0.05", b"gene_id\ng1\n", False)])
def test_actual_unique_members_and_header_only_zero(value,members,valid):
    item = setup(content={"deliverables/results.csv": f"id,value,unit\nprimary,{value},genes\n".encode(),
        "deliverables/members.csv": members})
    if valid:
        assert check(item)["target_check"]["passed"] is True
    else:
        assert codes(item) & {"TARGET_COUNT_MISMATCH", "TARGET_COUNT_NONINTEGER"}


def test_count_target_rejects_primary_pvalue_even_with_decoy_count():
    item = setup(content={"deliverables/results.csv": b"id,value,unit\nprimary,0.05,probability\n",
        "deliverables/members.csv": b"gene_id\ng1\ng2\n",
        "deliverables/secondary.csv": b"id,value,unit\nsecondary,2,genes\n"})
    item[3]["primary_result"]["source_unit"] = "probability"
    assert "TARGET_UNIT_MISMATCH" in codes(item)
    item[0]["target_evidence"][0].pop("result_id")
    item[0]["target_evidence"][0]["result_ref"] = ref()
    assert "target_primary_unbound" in codes(item)


@pytest.mark.parametrize("key,value", [("value",2),("unit","genes"),("result_id","unrelated")])
def test_model_cannot_override_primary_fields(key,value):
    item=setup()
    item[0]["target_evidence"][0][key]=value
    assert "target_reference_invalid" in codes(item)


def test_source_choice_conflict_cannot_be_cured_by_count_or_nearest():
    item=setup("How many genes are significant?\nA: 0.01\nB: 0.002\nChoose the closest numeric option.")
    assert "TARGET_SOURCE_OPTION_CONFLICT" in codes(item)


@pytest.mark.parametrize("source,mode", [("Explain the gene pattern.","unknown"),
    ("Resize this figure.","not_statistical")])
def test_unknown_and_file_tasks_have_no_extra_requirement(source,mode):
    item=setup(source)
    item[0].pop("target_evidence")
    item[3]["primary_result"]=None
    result=check(item)
    assert result["target_check"]["status"]==mode
    assert result["primary_final_answer_bound"] is False
    assert item[-1]==[]


def test_unknown_model_target_is_not_promoted_to_user_authority():
    assert "TARGET_UNCONFIRMED" in codes(setup("Explain the gene pattern."))


def test_omitted_known_goal_does_not_silently_pass():
    item=setup()
    item[0].pop("target_evidence")
    assert {"target_primary_unbound","TARGET_RESULT_MISSING"} <= codes(item)


def test_multiple_source_goals_keep_actual_primary_and_explicit_other_table():
    item=setup("How many genes are significant?\nWhat is the p-value of the comparison?", content={
        "deliverables/results.csv":b"id,value,unit\nprimary,2,genes\n",
        "deliverables/members.csv":b"gene_id\ng1\ng2\n",
        "deliverables/secondary.csv":b"id,value,unit\nsecondary,0.03,probability\n"})
    item[0]["target_evidence"].append({"target_id":"target_2","statistic_kind":"p_value","result_ref":ref()})
    result=check(item)
    assert len(result["target_check"]["checked_targets"])==2
    assert result["additional_final_answer_mapping_verified"] is False
    item[0]["target_evidence"][0].pop("result_id")
    item[0]["target_evidence"][0]["result_ref"]=ref("deliverables/results.csv","primary")
    assert "target_primary_unbound" in codes(item)


@pytest.mark.parametrize("path", ["../old/results.csv","/absolute.csv","deliverables/../x.csv","C:/x.csv","old/results.csv"])
def test_new_references_cannot_escape_current_verified_run(path):
    item=setup()
    item[0]["target_evidence"][0]["members"]["path"]=path
    assert "target_reference_invalid" in codes(item)


@pytest.mark.parametrize("mutation", ["hash","bytes","duplicate","other_run"])
def test_verified_receipt_invariants(mutation):
    item=setup()
    row=item[2]["verified_outputs"][1]
    if mutation=="hash": row["sha256"]="0"*64
    elif mutation=="bytes": row["bytes"]+=1
    elif mutation=="duplicate": item[2]["verified_outputs"].append(deepcopy(row))
    else: row["path"]=row["path"].replace("a1","a2")
    assert codes(item) & {"TARGET_EVIDENCE_INVALID", "target_reference_invalid"}


@pytest.mark.parametrize("part,key,value", [(1,"action_id","different"),(2,"execution_run_id","different"),
    (2,"verified",False),(3,"action_id","different"),(3,"status","failed"),(3,"scientific_validation",True)])
def test_trusted_context_is_required(part,key,value):
    item=setup();item[part][key]=value
    assert codes(item)=={"semantic_binding_invalid"}


def test_frozen_binding_cannot_be_replaced_by_model_policy():
    item=setup()
    item[1]["analysis_request_binding"]["targets"]["targets"][0]["statistic_kind"]="p_value"
    assert codes(item)=={"semantic_binding_invalid"}


@pytest.mark.parametrize("mode", ["format","full-invalid"])
def test_other_modes_not_silently_treated_as_full(mode):
    item=setup();item[1]["analysis_selection_policy"]["mode"]=mode
    assert codes(item)=={"semantic_binding_invalid"}


def method_fixture(*, source="Use DESeq2 and ORA to explain the pattern.", value="all observed samples"):
    item=setup(source,content={"deliverables/methods.csv": b"id,value\nfit,all observed samples\nalpha,0.05\nboolean,TRUE\nmissing,not_applicable\n"})
    item[0].pop("target_evidence")
    item[3]["primary_result"]=None
    item[0]["method_evidence"]=[{"family":"deseq2","dimensions":[{
        "name":"fit_sample_set","value":value,"actual_ref":{"path":"deliverables/methods.csv",
        "id_column":"id","row_id":"fit","value_column":"value"}}]}]
    return item


def test_recorded_scope_is_not_user_default_or_scientific_proof():
    item=method_fixture()
    result=check(item)
    method=result["method_check"]
    assert method["status"]=="checked_with_unverified_dimensions"
    assert method["executed_method_verified"] is False
    assert method["defaults_frozen"] is False
    assert method["checked_dimensions"][0]["source"]=="model_default"
    assert method["warnings"]
    assert len(result["verified_files"])==1


def test_absent_methods_warn_but_do_not_force_model_or_refit():
    item=method_fixture();item[0].pop("method_evidence")
    result=check(item)
    assert result["status"]=="passed"
    assert result["method_check"]["status"]=="unverified"
    assert len(result["method_check"]["warnings"])==7
    assert item[-1]==[]


def test_actual_method_record_disagrees_with_model_declaration():
    item=method_fixture(value="six samples")
    assert codes(item)=={"method_record_mismatch"}


def test_same_table_read_once_across_multiple_method_dimensions():
    item=method_fixture()
    dimensions=item[0]["method_evidence"][0]["dimensions"]
    dimensions.append({"name":"significance_threshold","value":0.05,
        "actual_ref":{"path":"deliverables/methods.csv","id_column":"id","row_id":"alpha","value_column":"value"}})
    result=check(item)
    assert len(result["method_check"]["checked_dimensions"])==2
    assert len(item[-1])==1


@pytest.mark.parametrize("value,row", [(True,"boolean"),(None,"missing"),(0.05,"alpha")])
def test_method_scalar_comparison_uses_actual_csv(value,row):
    item=method_fixture(value=value)
    item[0]["method_evidence"][0]["dimensions"][0]["actual_ref"]["row_id"]=row
    assert check(item)["status"]=="passed"


def test_method_parameter_reference_does_not_hide_default_value_mismatch():
    item=method_fixture(value=0.05)
    dimension=item[0]["method_evidence"][0]["dimensions"][0]
    dimension.update(name="significance_threshold",parameter_name="alpha")
    dimension["actual_ref"]["row_id"]="alpha"
    item[0]["parameters"]=[{"name":"alpha","value":0.1,"source":"model_default","reason":"synthetic"}]
    assert codes(item)=={"method_record_mismatch"}
    item[0]["parameters"][0]["value"]=0.05
    assert check(item)["status"]=="passed"


def test_source_quote_is_literal_presence_not_semantic_entailment():
    item=method_fixture()
    dimension=item[0]["method_evidence"][0]["dimensions"][0]
    dimension.update(source="user_quote",quote="Use DESeq2")
    result=check(item)
    assert result["method_check"]["checked_dimensions"][0]["source_validation"]=="exact_quote_presence_only"
    assert result["method_check"]["scientific_validation"] is False
    dimension["quote"]="Use exactly these six samples"
    assert codes(item)=={"method_record_mismatch"}


@pytest.mark.parametrize("source", ["user_explicit","verified","data_selected"])
def test_method_self_declared_authority_rejected(source):
    item=method_fixture();item[0]["method_evidence"][0]["dimensions"][0]["source"]=source
    assert codes(item)=={"method_record_mismatch"}


def test_unrelated_family_is_unverified_without_reading_declared_paths():
    item=method_fixture(source="Resize the figure.")
    item[0]["method_evidence"][0]["dimensions"][0]["actual_ref"]["path"]="old/not_owned.csv"
    result=check(item)
    assert result["method_check"]["checked_dimensions"]==[]
    assert result["method_check"]["warnings"][0]["code"]=="method_family_unverified"
    assert item[-1]==[]


def test_independent_target_and_method_errors_aggregate():
    item=setup("Using DESeq2, how many genes are significant?")
    item[0]["target_evidence"][0]["members"]["path"]="deliverables/missing.csv"
    item[0]["method_evidence"]=[{"family":"deseq2","dimensions":[{"name":"contrast","value":"A vs B",
        "actual_ref":{"path":"deliverables/missing.csv","id_column":"id","row_id":"x","value_column":"value"}}]}]
    assert {"target_reference_invalid","method_record_mismatch"} <= codes(item)


@pytest.mark.parametrize("field,value", [("target_evidence",{}),("target_evidence",[{}]*9),
    ("method_evidence",{}),("method_evidence",[{}]*5)])
def test_lists_are_bounded(field,value):
    item=setup();item[0][field]=value
    assert ("target_evidence_shape" if field=="target_evidence" else "method_evidence_shape") in codes(item)


def test_malformed_duplicate_keys_never_escape_structured_error():
    item=setup()
    with pytest.raises(AnalysisEvidenceError) as caught:
        verify_semantics(b'{"schema":1,"schema":2}',contract=item[1],completion=item[2],receipt=item[3],read_verified=item[4])
    assert caught.value.issues[0]["code"]=="semantic_binding_invalid"


@pytest.mark.parametrize("value,members,passed", [("2",b"gene_id\ng1\ng2\n",True),
    ("0",b"gene_id\n",True),("0.05",b"gene_id\ng1\n",False)])
def test_real_safe_files_adapter_uses_default_full_checker(tmp_path,value,members,passed):
    # Real safe-file adapter + real mechanical gate + default semantic import;
    # temporary synthetic files only, no fake completion hook or real service.
    from test_analysis_selection_v3 import manifest, BINDING, RUN
    from test_analysis_selection_v3_integration import fixture
    from backend.services.runtime.analysis_selection_verification import verify_analysis_selection
    document=manifest()
    document["result"].update(source_unit="genes",reported_unit="genes")
    document["target_evidence"]=[{"target_id":"target_1","statistic_kind":"count","result_id":"primary",
        "members":{"path":"deliverables/members.csv","id_column":"gene_id"}}]
    content={"deliverables/results.csv":f"id,value,unit\nestimate,{value},genes\n".encode(),
        "deliverables/members.csv":members,BINDING["path"]:json.dumps({"answer":float(value)}).encode()}
    files,contract,completed=fixture(tmp_path,mode="full",value=document,content=content)
    contract["source_request"]="How many genes are significant?"
    contract["analysis_request_binding"]=compile_request_binding(contract["source_request"],mode="full")
    if not passed:
        with pytest.raises(AnalysisEvidenceError) as caught:
            verify_analysis_selection(files,contract,completed())
        assert "TARGET_COUNT_NONINTEGER" in {row["code"] for row in caught.value.issues}
        return
    receipt=verify_analysis_selection(files,contract,completed())
    assert receipt["semantic_check"]["target_check"]["checked_targets"][0]["unique_member_count"]==int(value)
    assert RUN+"/deliverables/members.csv" in {row["path"] for row in receipt["verified_files"]}
    assert (tmp_path/RUN/"deliverables/members.csv").read_bytes()==members


def test_real_safe_files_unknown_full_does_not_require_scientific_manifest(tmp_path):
    from test_analysis_selection_v3_integration import fixture
    from backend.services.runtime.analysis_selection_verification import verify_analysis_selection
    files,contract,completed=fixture(tmp_path,mode="full")
    receipt=verify_analysis_selection(files,contract,completed())
    assert receipt["semantic_check"]["target_check"]["status"]=="unknown"
    assert receipt["semantic_check"]["method_check"]["status"]=="not_applicable"


@pytest.mark.parametrize("zero", [False,True])
def test_member_alias_is_unique_canonical_and_supports_empty_count(zero):
    item=setup(content={"deliverables/results.csv":f"id,value,unit\nprimary,{0 if zero else 2},genes\n".encode(),
        "deliverables/members.csv":b"gene_id\n" if zero else b"gene_id\ng1\ng2\n"})
    item[0]["target_evidence"][0]["members"]["path"]="members.csv"
    result=check(item)
    assert result["target_check"]["checked_targets"][0]["members"]["path"]=="deliverables/members.csv"
    assert result["normalizations"][0]["resolved"]=="deliverables/members.csv"
    assert item[0]["target_evidence"][0]["members"]["path"]=="members.csv"


def test_ambiguous_root_and_manifest_member_paths_reject():
    item=setup(content={"deliverables/results.csv":b"id,value,unit\nprimary,2,genes\n",
        "deliverables/members.csv":b"gene_id\ng1\ng2\n","members.csv":b"gene_id\ng1\ng2\n"})
    item[0]["target_evidence"][0]["members"]["path"]="members.csv"
    assert "target_reference_invalid" in codes(item)
    assert item[-1]==[]


def test_core_primary_canonical_path_is_not_resolved_a_second_time():
    item=setup(content={"deliverables/results.csv":b"id,value,unit\nprimary,2,genes\n",
        "deliverables/deliverables/results.csv":b"id,value,unit\nprimary,999,genes\n",
        "deliverables/members.csv":b"gene_id\ng1\ng2\n"})
    result=check(item)
    assert result["target_check"]["checked_targets"][0]["actual_value"]=="2"
    assert not any("deliverables/deliverables" in path for path in item[-1])


def test_method_alias_receipt_is_canonical_and_ambiguous_alias_rejected():
    item=method_fixture()
    dimension=item[0]["method_evidence"][0]["dimensions"][0]
    dimension["actual_ref"]["path"]="methods.csv"
    result=check(item)
    assert result["method_check"]["checked_dimensions"][0]["actual_ref"]["path"]=="deliverables/methods.csv"
    item[2]["verified_outputs"].append({**item[2]["verified_outputs"][0],"path":ROOT+"/methods.csv"})
    assert "method_record_mismatch" in codes(item)


def test_additional_result_alias_resolves_only_current_verified_rows():
    item=setup("How many genes are significant?\nWhat is the p-value of the comparison?",content={
        "deliverables/results.csv":b"id,value,unit\nprimary,2,genes\n",
        "deliverables/members.csv":b"gene_id\ng1\ng2\n",
        "deliverables/secondary.csv":b"id,value,unit\nsecondary,0.03,probability\n"})
    item[0]["target_evidence"].append({"target_id":"target_2","statistic_kind":"p_value","result_ref":ref("secondary.csv")})
    result=check(item)
    assert result["target_check"]["checked_targets"][1]["result_ref"]["path"]=="deliverables/secondary.csv"
    item[2]["verified_outputs"].append({**item[2]["verified_outputs"][-1],"path":ROOT+"/secondary.csv"})
    assert "target_reference_invalid" in codes(item)


def test_real_full_receipt_budget_rejects_before_finish_can_accept(tmp_path):
    from test_analysis_selection_v3 import manifest, BINDING
    from test_analysis_selection_v3_integration import fixture
    from backend.services.runtime.analysis_selection_verification import verify_analysis_selection
    from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
    # All paths and source manifests are within their own limits. Repeated
    # audit references can nevertheless exceed the final 32 KiB receipt limit.
    # That must remain an in-loop metadata issue, not a post-exit failure.
    prefix="/".join(["a"*200]*7)
    content={BINDING["path"]:b'{"answer":2}'}
    document=manifest()
    document["result"].update(path=prefix+"/r0.csv",source_unit="genes",reported_unit="genes")
    document["target_evidence"]=[]
    for number in range(4):
        path=prefix+f"/r{number}.csv"
        members=prefix+f"/m{number}.csv"
        content[path]=b"id,value,unit\nestimate,2,genes\n"
        content[members]=b"gene_id\ng1\ng2\n"
        entry={"target_id":f"target_{number+1}","statistic_kind":"count",
            "members":{"path":members,"id_column":"gene_id"}}
        if number==0:
            entry["result_id"]="primary"
        else:
            entry["result_ref"]=ref(path,"estimate")
        document["target_evidence"].append(entry)
    assert len(json.dumps(document).encode())<32768
    files,contract,completed=fixture(tmp_path,mode="full",value=document,content=content)
    contract["source_request"]="\n".join(["How many genes are significant?"]*4)
    contract["analysis_request_binding"]=compile_request_binding(contract["source_request"],mode="full")
    def verify(_):
        value=completed()
        value["analysis_selection_receipt"]=verify_analysis_selection(files,contract,value)
        return value
    control=TaskCompletionControl(verify)
    exit_code,output=control.finish({"status":"completed","summary":"Synthetic count","outputs":["deliverables"]})
    assert exit_code==1 and output["accepted"] is False
    assert "receipt_budget" in {issue["code"] for issue in output["issues"]}
    assert control.receipt is None and control.rejections==1
