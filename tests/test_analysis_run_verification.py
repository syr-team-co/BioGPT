"""Real SQL + safe-files full-v3 finish/publication, with no model or services."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest
from test_analysis_comparison_journal import commands, store, runtime, flags, active
from test_analysis_selection_v3 import manifest, data, sensitivity, EVIDENCE
from test_mapcore_execution import OWNER, TOKEN
from backend.services.files.mapcore_filesystem import ProjectFilesystem
from backend.services.mapcore.analysis_comparison_journal import records
from backend.services.runtime.analysis_run_verification import verify_run_analysis
from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError


def fixture(tmp_path, runtime, active, *, changed=False):
    run, contract, _, _ = active
    value, content = sensitivity(manifest(), data(), other="2" if changed else "1.23", other_answer="2" if changed else "1.23")
    content["final_answer.json"] = content.pop("deliverables/final_answer.json")
    files = SimpleNamespace(store=runtime.store, project_id="p1", _filesystem=lambda: ProjectFilesystem(tmp_path))
    root = contract["output_dir"]
    def save():
        content[EVIDENCE] = json.dumps(value).encode()
        for path, raw in content.items():
            target = tmp_path / root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        return {"verified": True, "action_id": run["action_id"], "execution_run_id": run["execution_run_id"],
            "verified_outputs": [{"path": root + "/" + path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                                  "file_id": "synthetic-extra-field"} for path, raw in content.items()]}
    return files, contract, value, content, save


def test_full_finish_and_publication_have_identical_history_bound_receipts(tmp_path, runtime, active):
    files, contract, _, _, save = fixture(tmp_path, runtime, active)
    completion = save()
    receipt = verify_run_analysis(files, contract, completion, claim=SimpleNamespace(owner=OWNER, token=TOKEN))
    assert receipt["semantic_check"]["scientific_validation"] is False
    assert receipt["comparison_journal"]["observed_records"] == 1
    assert verify_run_analysis(files, contract, completion) == receipt
    assert verify_run_analysis(files, contract, completion, claim=SimpleNamespace(owner=OWNER, token=TOKEN)) == receipt


def test_failed_conflict_is_durable_before_same_run_retry(tmp_path, runtime, active):
    files, contract, value, _, save = fixture(tmp_path, runtime, active, changed=True)
    with pytest.raises(AnalysisEvidenceError, match="sensitivity"):
        verify_run_analysis(files, contract, save(), claim=SimpleNamespace(owner=OWNER, token=TOKEN))
    history = records(runtime, contract["action_id"], contract["execution_run_id"])
    assert len(history) == 1 and history[0]["fact"]["answer_changed"]
    del value["sensitivity"]
    with pytest.raises(AnalysisEvidenceError, match="known_comparison_omitted"):
        verify_run_analysis(files, contract, save(), claim=SimpleNamespace(owner=OWNER, token=TOKEN))
    assert records(runtime, contract["action_id"], contract["execution_run_id"]) == history


def test_publication_cannot_accept_erased_optional_comparison(tmp_path, runtime, active):
    files, contract, value, _, save = fixture(tmp_path, runtime, active)
    verify_run_analysis(files, contract, save(), claim=SimpleNamespace(owner=OWNER, token=TOKEN))
    del value["sensitivity"]
    with pytest.raises(AnalysisEvidenceError, match="known_comparison_omitted"):
        verify_run_analysis(files, contract, save())


def test_primary_error_also_reports_pending_historical_comparison(tmp_path, runtime, active):
    files, contract, value, _, save = fixture(tmp_path, runtime, active)
    verify_run_analysis(files, contract, save(), claim=SimpleNamespace(owner=OWNER, token=TOKEN))
    del value["sensitivity"]
    value["result"]["reported_value"] = 99
    with pytest.raises(AnalysisEvidenceError) as error:
        verify_run_analysis(files, contract, save(), claim=SimpleNamespace(owner=OWNER, token=TOKEN))
    assert {"reported_value", "known_comparison_unverified"}.issubset({i["code"] for i in error.value.issues})


def test_format_wrapper_does_not_access_sql_history(tmp_path, monkeypatch):
    from test_analysis_selection_v3_integration import fixture as format_fixture
    files, contract, completion = format_fixture(tmp_path)
    receipt = verify_run_analysis(files, contract, completion())
    assert "comparison_journal" not in receipt


def test_guidance_is_bounded_and_mode_specific():
    from backend.services.runtime.analysis_request_binding import compile_request_binding
    from backend.services.runtime.analysis_selection_guidance import analysis_selection_context
    source = "Using DESeq2, how many genes are significant?"
    contract = {"source_request": source, "delivery_checks": {"path": "final_answer.json"},
        "analysis_selection_policy": {"version": "analysis-selection-v3", "mode": "full", "path": "evidence.json", "answer_field": "answer"},
        "analysis_request_binding": compile_request_binding(source, mode="full")}
    text = analysis_selection_context(contract)
    assert len(text) < 6500 and "member IDs" in text and "fit" in text and "unverified warnings" in text
    contract["analysis_selection_policy"]["mode"] = "format"
    contract["analysis_request_binding"] = compile_request_binding(source, mode="format")
    text = analysis_selection_context(contract)
    assert len(text) < 4000 and "Recognized source targets" not in text


@pytest.mark.parametrize("value", [{"metadata": "x" * 32768}, {"metadata": "\x00"}, {"metadata": float("nan")},
                                   {"metadata": "\ud800"}])
def test_receipt_publication_budget_is_checked_before_finish(value):
    from backend.services.runtime.analysis_evidence_errors import check_receipt_budget
    with pytest.raises(AnalysisEvidenceError, match="receipt_budget"):
        check_receipt_budget(value)


def test_literal_unicode_sequence_is_allowed_in_receipt():
    from backend.services.runtime.analysis_evidence_errors import check_receipt_budget
    assert check_receipt_budget({"metadata": r"\u0000"}) == {"metadata": r"\u0000"}
