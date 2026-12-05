"""Source-first deterministic checks on real, synthetic File Service receipts only."""
import hashlib
import json
import os
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.services.files.mapcore_filesystem import ProjectFilesystem
from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError
from backend.services.runtime.source_first_verification import (
    TABLE_LIMIT, validate_source_receipt, verify_source_first,
)

RUN = "outputs/T999/.work/p1/a1"
ANSWER = "deliverables/final_answer.json"
TABLE = "deliverables/results.csv"
DEFAULT = b"statistic_kind,unit,value\ncount,patients,4\n"


def case(tmp, *, source="How many patients?", answer=4, table=DEFAULT, extra=None, check=True):
    contract = {"contract_schema_version": 2, "acceptance_required": True, "source_request": source,
        "output_dir": RUN, "execution_profile_version": "source-first-v1", "action_id": "a1", "execution_run_id": "r1"}
    if check:
        contract["delivery_checks"] = {"schema": "json-object-v1", "path": ANSWER,
            "json_schema": {"type": "object", "properties": {"answer": {"type": "string" if isinstance(answer,str) else "number"},
                "note": {"type": "string"}}, "required": ["answer"], "additionalProperties": False}}
    data = {ANSWER: json.dumps({"answer": answer}).encode(), **({TABLE: table} if table is not None else {}), **(extra or {})}
    completion = {"action_id": "a1", "execution_run_id": "r1", "verified": True, "verified_outputs": []}
    for name, raw in data.items():
        dest = tmp / RUN / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        completion["verified_outputs"].append({"path": RUN+"/"+name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    return SimpleNamespace(_filesystem=lambda: ProjectFilesystem(tmp)), contract, completion


def test_existing_bytes_no_ids_or_optional_fields_and_repeatable(tmp_path):
    files, c, m = case(tmp_path, extra={"logs/run.log": b"ok"})
    result = verify_source_first(files,c,m)
    assert result["status"] == "verified" and result["review_required"] is False
    assert result["scientific_validation"] is False and result["primary_result"]["path"] == TABLE
    assert result["delivery_format"] == "checked" and result["target"]["unit"] == "patients"
    assert validate_source_receipt(result,c,m) == result
    m["verified_outputs"].reverse()
    assert verify_source_first(files,c,m) == result
    assert sorted(r["path"] for r in result["verified_files"]) == [RUN+"/"+ANSWER,RUN+"/"+TABLE]


@pytest.mark.parametrize(("source","answer","table","code"), [
    ("How many patients?", .2, DEFAULT, "source_domain"),
    ("How many patients?", 2, DEFAULT, "answer_mismatch"),
    ("How many patients?", 1, b"id,value,unit\np_value,1,probability\n", "source_target_changed"),
    ("How many patients?", 4, b"cell_count\n4\n", "source_target_changed"),
    ("Report the p-value.", 1, b"patient_count\n1\n", "source_target_changed"),
    ("Report the adjusted p-value.", .01, b"raw_p_value\n0.01\n", "p_value_adjustment"),
])
def test_cannot_redefine_source(source,answer,table,code,tmp_path):
    result = verify_source_first(*case(tmp_path, source=source,answer=answer,table=table))
    assert result["status"] == "contradiction" and result["issues"][0]["code"] == code


@pytest.mark.parametrize(("source","table","code"), [
    ("How many patients without diabetes?", DEFAULT, "qualified_target"),
    ("How many patients without diabetes?\nAlso report age by group.", DEFAULT, "uncovered_source"),
    ("How many patients?\nInstead, give only the p-value.", DEFAULT, "uncovered_source"),
    ("How many patients? What about the confidence interval?", DEFAULT, "uncovered_source"),
    ("What is the frequency ratio?", DEFAULT, "unbound_target"),
    ("How many patients?", b"metric,unit,value\ncount,patients,4\ncount,patients,4\n", "no_unique_measurement"),
    ("How many patients?", b"value,unit\n4,patients\n", "unknown_units"),
])
def test_no_uncertain_success(source,table,code,tmp_path):
    result = verify_source_first(*case(tmp_path, source=source,table=table))
    assert result["status"] == "unverified" and result["review_required"] and result["issues"][0]["code"] == code


def test_multiple_files_cannot_choose_by_equality_and_nonconventional_role_can_bind(tmp_path):
    check = verify_source_first(*case(tmp_path,extra={"deliverables/primary_result.csv":b"patient_count\n3\n"}))
    assert check["status"] == "unverified" and len(check["verified_files"]) == 1
    check = verify_source_first(*case(tmp_path,table=None,
        extra={"tables/clinical_counts.csv":b"role,count,unit\nsensitivity,3,patients\nprimary,4,patients\n"}))
    assert check["status"] == "verified"


def test_incidental_table_and_final_answer_unit_cannot_authorize_publication(tmp_path):
    result = verify_source_first(*case(tmp_path, table=None,
        extra={"sensitivity/results.csv": b"patient_count\n4\n"}))
    assert result["status"] == "unverified"
    result = verify_source_first(*case(tmp_path, answer=1, table=b"patient_count\n1\n", check=False,
        extra={ANSWER:b'{"answer":1,"statistic":"p_value","unit":"probability"}'}))
    assert result["status"] == "contradiction" and result["issues"][0]["code"] == "answer_target_changed"


def test_no_supplemental_manifest_or_json_schema_required(tmp_path):
    res = verify_source_first(*case(tmp_path, check=False))
    assert res["status"] == "verified" and res["delivery_format"] == "not_declared"
    res = verify_source_first(*case(tmp_path, source="Write a report.", check=False, table=None))
    assert res["status"] == "unverified" and res["review_required"]


@pytest.mark.parametrize(("source","answer","expected"),[
    ("Report the p-value.\nA: 0.2\nB: 0.6\nChoose the closest numeric option.","A","verified"),
    ("Report the p-value.\nA: 0.2\nB: 0.6\nChoose the closest numeric option.","B","contradiction"),
    ("Report the p-value.\nA: 0.2\nB: 0.6","A","unverified"),
    ("Report the p-value.\nA: 0.2\nA: 0.6","A","unverified"),
    ("How many genes?\nA: 0.2\nB: 0.6","A","unverified")])
def test_options_only_from_source(source,answer,expected,tmp_path):
    result = verify_source_first(*case(tmp_path, source=source,answer=answer,table=b"p_value\n0.3\n"))
    assert result["status"] == expected


def test_sources_and_unobserved_primary_choices_not_authenticated_by_self_report(tmp_path):
    f,c,m = case(tmp_path, extra={"audit.txt": b"flagged duplicate row A3\n"})
    correction = {"previous":"use all rows", "adopted":"deduplicate records", "reason":"duplicate row",
        "evidence_path":"audit.txt","evidence_quote":"duplicate row A3"}
    result = verify_source_first(f,c,m,submission={"correction":correction})
    assert result["review_required"] and result["correction"] == correction
    with pytest.raises(ValueError,match="quote not found"):
        verify_source_first(f,c,m,submission={"correction":{**correction,"evidence_quote":"not in file"}})
    with pytest.raises(ValueError,match="optional correction"):
        verify_source_first(f,c,m,submission={"target":"ratio"})
    c["requirement_evidence"] = [{"origin":"human_form","text":"Exclude records without consent"}]
    assert verify_source_first(f,c,m)["issues"][0]["code"] == "additional_human_constraints"


def test_unsafe_refs_fail_closed_and_format_only_error_never_demands_analysis(tmp_path):
    f,c,m = case(tmp_path)
    with pytest.raises(ValueError,match="exact Task Run"):
        verify_source_first(f,c,{**m,"execution_run_id":"another"})
    changed = deepcopy(m)
    changed["verified_outputs"][0]["path"] = "outputs/T999/old/report.json"
    with pytest.raises(ValueError,match="outside"):
        verify_source_first(f,c,changed)
    c["delivery_checks"]["json_schema"]["required"].append("note")
    with pytest.raises(AnalysisEvidenceError) as err:
        verify_source_first(f,c,m)
    assert err.value.issues[0]["repair_class"] == "metadata_only"
    assert err.value.issues[0]["field"] == ANSWER


def test_bounded_io_oversized_table_skipped_without_read(tmp_path):
    f,c,m = case(tmp_path, table=b"a"* (TABLE_LIMIT+1))
    (tmp_path/RUN/TABLE).unlink()  # Prior File Service receipt; verifier must not open this oversize table.
    result = verify_source_first(f,c,m)
    assert result["status"] == "unverified" and result["issues"][0]["code"] == "no_unique_table"


@pytest.mark.parametrize("link",["leaf","directory","hardlink","changed"])
def test_changed_bytes_links_and_directory_swaps_not_followed(tmp_path,link):
    f,c,m = case(tmp_path)
    dest = tmp_path/RUN/TABLE
    other = tmp_path/"outside.csv"
    other.write_bytes(DEFAULT)
    if link == "leaf":
        dest.unlink()
        dest.symlink_to(other)
    elif link == "hardlink":
        dest.unlink()
        os.link(other, dest)
    elif link == "directory":
        parent = dest.parent
        otherdir = tmp_path/"outside"
        parent.rename(otherdir)
        parent.symlink_to(otherdir, target_is_directory=True)
    else:
        dest.write_bytes(DEFAULT.replace(b"4",b"5"))
    with pytest.raises((OSError,ValueError)):
        verify_source_first(f,c,m)


def test_receipt_bound_to_manifest_contract_answers_and_correction(tmp_path):
    f,c,m = case(tmp_path)
    result = verify_source_first(f,c,m)
    assert verify_source_first(f,{**c,"execution_profile_version":"lean-v1"},m) is None
    for bypass in [{"receipt_sha256":"0"*64},{"status":"unverified"},{"verified_files":[]},{"review_required":True}]:
        with pytest.raises(ValueError):
            validate_source_receipt({**result, **bypass}, c,m)
    with pytest.raises(ValueError):
        validate_source_receipt(result,{**c,"source_request":"How many genes?"},m)
    extra = {**m,"verified_outputs":m["verified_outputs"]+[{"path":RUN+"/report.md","bytes":1,"sha256":"a"*64}]}
    with pytest.raises(ValueError):
        validate_source_receipt(result,c,extra)
