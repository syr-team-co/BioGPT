"""Real safe-file adapter and same-Run finish integration, entirely synthetic."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from test_analysis_selection_v3 import manifest, data, sensitivity, RUN, BINDING, EVIDENCE
from backend.services.files.mapcore_filesystem import ProjectFilesystem
from backend.services.runtime.analysis_request_binding import compile_request_binding
from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError
from backend.services.runtime.analysis_selection_verification import verify_analysis_selection
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl

SOURCE = "Report the result.\nA: 0.29\nB: 0.34\nChoose the closest numeric option."


def fixture(tmp_path, *, mode="format", value=None, content=None, numeric=True):
    value = manifest() if value is None else value
    content = data() if content is None else content
    content[EVIDENCE] = json.dumps(value).encode()
    source = "Report the actual numerical result." if numeric else SOURCE
    checks = {"schema": "json-object-v1", "path": BINDING["path"], "json_schema": {
        "type": "object", "properties": {"answer": {"type": "number" if numeric else "string"}},
        "required": ["answer"], "additionalProperties": False}}
    contract = {"contract_schema_version": 2, "execution_profile_version": "lean-v1",
        "source_request": source, "acceptance_required": True, "action_id": "a1", "execution_run_id": "r1",
        "output_dir": RUN, "delivery_checks": checks,
        "analysis_selection_policy": {"version": "analysis-selection-v3", "path": EVIDENCE,
            "answer_field": "answer", "mode": mode},
        "analysis_request_binding": compile_request_binding(source, mode=mode)}
    for path, raw in content.items():
        destination = tmp_path / RUN / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
    files = SimpleNamespace(_filesystem=lambda: ProjectFilesystem(tmp_path))
    def completion():
        rows = []
        for path in sorted(content):
            raw = (tmp_path / RUN / path).read_bytes()
            rows.append({"path": RUN + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        return {"verified": True, "action_id": "a1", "execution_run_id": "r1", "verified_outputs": rows,
                "output_paths": [RUN + "/deliverables"]}
    return files, contract, completion


def test_real_adapter_injects_server_choices_without_model_quotes(tmp_path):
    files, contract, completed = fixture(tmp_path, content=data(".33", '"B"'), numeric=False)
    result = verify_analysis_selection(files, contract, completed())
    assert result["answer_mapping_kind"] == "numeric_nearest"
    assert result["evidence_schema"] == "analysis-selection-v3"
    assert result["primary_result"]["path"] == "deliverables/results.csv"
    assert result["policy"]["mode"] == "format" and "semantic_check" not in result
    assert result["action_id"] == "a1" and result["execution_run_id"] == "r1"


def test_format_does_not_invoke_semantic_hook(tmp_path):
    files, contract, completed = fixture(tmp_path)
    verify_analysis_selection(files, contract, completed(), semantic_check=lambda *a, **kw: pytest.fail("format only"))


def test_full_omitted_hook_calls_default_and_receives_actual_bound_result(tmp_path, monkeypatch):
    files, contract, completed = fixture(tmp_path, mode="full")
    module = ModuleType("backend.services.runtime.analysis_v3_semantics")
    calls = []
    def semantic(raw, **kwargs):
        calls.append((raw, kwargs))
        assert kwargs["receipt"]["primary_result"]["row_id"] == "estimate"
        assert kwargs["receipt"]["primary_result"]["path"] == "deliverables/results.csv"
        assert kwargs["contract"]["analysis_selection_policy"]["mode"] == "full"
        assert kwargs["completion"]["verified"] is True
        receipt = next(row for row in kwargs["completion"]["verified_outputs"] if row["path"].endswith("/results.csv"))
        assert kwargs["read_verified"](receipt, 1048576).startswith(b"id,value,unit")
        return {"schema": "analysis-v3-semantics-receipt-v1", "status": "passed",
            "scope": "source_quantity_and_recorded_method_consistency_only", "scientific_validation": False,
            "verified_files": []}
    module.verify_semantics = semantic
    monkeypatch.setitem(sys.modules, module.__name__, module)
    result = verify_analysis_selection(files, contract, completed())
    assert len(calls) == 1 and result["semantic_check"]["status"] == "passed"


def test_full_semantic_rejection_is_before_any_completion_receipt(tmp_path):
    files, contract, completed = fixture(tmp_path, mode="full")
    def semantic(*args, **kwargs):
        raise AnalysisEvidenceError([{"code": "target_invalid", "field": "target_evidence",
            "repair_class": "verification_required", "details": "Synthetic bound target mismatch"}])
    def verifier(paths):
        result = completed()
        result["analysis_selection_receipt"] = verify_analysis_selection(files, contract, result, semantic_check=semantic)
        return result
    control = TaskCompletionControl(verifier)
    code, response = control.finish({"status": "completed", "summary": "Synthetic", "outputs": ["deliverables"]})
    assert code == 1 and control.receipt is None and control.rejections == 1
    assert response["issues"][0]["code"] == "target_invalid"
    assert response["retry_scope"] == "same_run"


def test_independent_json_shape_and_answer_errors_return_together(tmp_path):
    files, contract, completed = fixture(tmp_path, content=data(answer="99"))
    contract["delivery_checks"]["json_schema"]["properties"]["question_id"] = {"type": "string", "const": "synthetic"}
    contract["delivery_checks"]["json_schema"]["required"].append("question_id")
    with pytest.raises(AnalysisEvidenceError) as error:
        verify_analysis_selection(files, contract, completed())
    assert {"delivery_shape", "final_answer_mismatch"}.issubset({row["code"] for row in error.value.issues})


def test_same_control_repairs_metadata_only_without_replanning_or_analysis_rerun(tmp_path):
    value = manifest()
    value["result"]["reported_value"] = 99
    files, contract, completed = fixture(tmp_path, value=value)
    result_path = tmp_path / RUN / "deliverables/results.csv"
    before, stat = result_path.read_bytes(), result_path.stat()
    calls = []
    def verify(paths):
        calls.append(paths)
        result = completed()
        result["analysis_selection_receipt"] = verify_analysis_selection(files, contract, result)
        return result
    control = TaskCompletionControl(verify)
    args = {"status": "completed", "summary": "Actual result", "outputs": ["deliverables"]}
    code, response = control.finish(args)
    assert code == 1 and control.receipt is None
    assert response["issues"][0]["repair_class"] == "metadata_only"
    assert "do not rerun completed analyses" in response["repair_hint"]
    del value["result"]["reported_value"]
    (tmp_path / RUN / EVIDENCE).write_text(json.dumps(value))
    assert control.finish(args)[0] == 0
    assert len(calls) == 2 and control.rejections == 1
    assert control.receipt["execution_run_id"] == "r1"
    assert result_path.read_bytes() == before and result_path.stat().st_mtime_ns == stat.st_mtime_ns


def test_one_finish_aggregates_many_issues_but_consumes_only_one_retry(tmp_path):
    value = manifest()
    value["parameters"] = [{"name": "a", "value": 1, "source": "invalid"},
                           {"name": "b", "value": 2, "source": "invalid"}]
    value["result"]["reported_value"] = 99
    files, contract, completed = fixture(tmp_path, value=value)
    control = TaskCompletionControl(lambda _: {"verified": True,
        "analysis_selection_receipt": verify_analysis_selection(files, contract, completed())})
    args = {"status": "completed", "summary": "Synthetic", "outputs": ["deliverables"]}
    for number in range(1, 4):
        code, response = control.finish(args)
        assert code == 1 and len(response["issues"]) == 3 and control.rejections == number
    assert control.exhausted and control.receipt is None


def test_legacy_plain_value_error_response_is_unchanged():
    def verify(_):
        raise ValueError("old failure")
    control = TaskCompletionControl(verify)
    code, response = control.finish({"status": "completed", "summary": "Old", "outputs": []})
    assert code == 1 and set(response) == {"accepted", "reason"}
    assert response["reason"].startswith("Task completion was not accepted: old failure Continue the SAME Run")


def test_observation_callback_is_bound_to_actual_files_and_not_a_new_model_call(tmp_path):
    value, content = sensitivity(manifest(), data(), "2", "2")
    files, contract, completed = fixture(tmp_path, value=value, content=content)
    observed = []
    with pytest.raises(AnalysisEvidenceError, match="Computed alternatives"):
        verify_analysis_selection(files, contract, completed(), observation_sink=observed.append)
    assert len(observed) == 1 and observed[0]["answer_changed"]
    assert observed[0]["alternative_ids"] == ["alternative", "estimate"]


@pytest.mark.parametrize("fault", ["same-size-change", "symlink", "hardlink", "other-run", "duplicate"])
def test_adapter_keeps_real_file_security_guards(tmp_path, fault):
    files, contract, completed = fixture(tmp_path)
    completion = completed()
    target = tmp_path / RUN / "deliverables/results.csv"
    if fault == "same-size-change":
        target.write_bytes(target.read_bytes().replace(b"1.234", b"9.999"))
    elif fault in {"symlink", "hardlink"}:
        original = tmp_path / "original.csv"
        original.write_bytes(target.read_bytes())
        target.unlink()
        if fault == "symlink":
            target.symlink_to(original)
        else:
            os.link(original, target)
    elif fault == "other-run":
        completion["execution_run_id"] = "old"
    else:
        completion["verified_outputs"].append(deepcopy(completion["verified_outputs"][0]))
    with pytest.raises((OSError, ValueError)):
        verify_analysis_selection(files, contract, completion)


def test_snapshot_receipt_is_deterministic_and_publication_recheck_detects_changes(tmp_path):
    files, contract, completed = fixture(tmp_path)
    completion = completed()
    first = verify_analysis_selection(files, contract, completion)
    assert first == verify_analysis_selection(files, contract, completion)
    (tmp_path / RUN / "deliverables/final_answer.json").write_text('{"answer":9.99}')
    with pytest.raises(ValueError, match="differs"):
        verify_analysis_selection(files, contract, completion)


def test_no_policy_and_old_policy_ignore_new_hooks(tmp_path):
    assert verify_analysis_selection(None, {}, {}, semantic_check=False, observation_sink=False) is None
    value = manifest()
    value["schema"] = "analysis-selection-v2"
    value["result"]["reported_value"] = 1.23
    files, contract, completed = fixture(tmp_path, value=value)
    del contract["analysis_request_binding"]
    contract["analysis_selection_policy"].pop("mode")
    contract["analysis_selection_policy"]["version"] = "analysis-selection-v2"
    receipt = verify_analysis_selection(files, contract, completed(), semantic_check=False, observation_sink=False)
    assert receipt["evidence_schema"] == "analysis-selection-v2" and "semantic_check" not in receipt


@pytest.mark.parametrize("change", [{"status": "failed"}, {"scientific_validation": True},
    {"schema": "unknown"}, {"scope": "scientific_correctness"}, {"verified_files": None}])
def test_full_rejects_failed_or_overclaiming_semantic_receipts(tmp_path, change):
    files, contract, completed = fixture(tmp_path, mode="full")
    proof = {"schema": "analysis-v3-semantics-receipt-v1", "status": "passed",
        "scope": "source_quantity_and_recorded_method_consistency_only", "scientific_validation": False,
        "verified_files": []}
    with pytest.raises(ValueError):
        verify_analysis_selection(files, contract, completed(), semantic_check=lambda *a, **kw: {**proof, **change})


def test_semantic_additional_evidence_merged_only_with_current_run_hash(tmp_path):
    content = data()
    content["deliverables/targets.csv"] = b"id,group\none,requested\n"
    files, contract, completed = fixture(tmp_path, mode="full", content=content)
    completion = completed()
    target = next(row for row in completion["verified_outputs"] if row["path"].endswith("/targets.csv"))
    def checker(*a, **kw):
        assert kw["read_verified"](target, 1048576).startswith(b"id,group")
        return {"schema": "analysis-v3-semantics-receipt-v1", "status": "passed",
            "scope": "source_quantity_and_recorded_method_consistency_only", "scientific_validation": False,
            "verified_files": [target]}
    receipt = verify_analysis_selection(files, contract, completion, semantic_check=checker)
    assert target in receipt["verified_files"]
    target["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        verify_analysis_selection(files, contract, completed(), semantic_check=checker)
