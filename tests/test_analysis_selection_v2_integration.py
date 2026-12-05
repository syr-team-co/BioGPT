"""Frozen v2 evidence through real isolated Run files and publication gates."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import HUMAN, SPECIALIST, plan
from test_execution_semantics import candidate
from test_mapcore_acceptance import contract, patch_turns, run

from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.mapcore.binding import resolve
from backend.services.runtime.analysis_selection_verification import verify_analysis_selection


POLICY = {"version": "analysis-selection-v2", "path": "deliverables/analysis_selection.json", "answer_field": "answer"}
CHECKS = {"schema": "json-object-v1", "path": "deliverables/final_answer.json", "json_schema": {
    "type": "object", "properties": {"question_id": {"type": "string", "const": "synthetic-v2"},
                                      "answer": {"type": "number"}},
    "required": ["question_id", "answer"], "additionalProperties": False}}


@pytest.fixture(autouse=True)
def isolated_v2_policy(monkeypatch):
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")


def prepared(live):
    root, tasks = live
    proposal = plan(inputs=[], expected_outputs=["deliverables"])
    proposal.pop("instruction")
    proposal.update(execution_semantics=candidate(requirements=[], assumptions=[]), completion_criteria=[])
    created = tasks.create(plan=proposal, actor=SPECIALIST, worker_id=1, worker_type="analysis",
        request_id="v2-selection-task", source_request="Report the synthetic quantity to 3 significant figures.")
    bound = resolve(root)
    aid = created["action_id"]
    options = {"execution_profile": "lean-v1", "delivery_checks": CHECKS, "analysis_selection_policy": POLICY}
    preview = bound.executions().preview(aid, **options)
    confirmed = bound.executions().confirm(aid, actor=HUMAN, expected_version=1,
        approval_hash=preview["approval_hash"], request_id="v2-selection-confirm", **options)
    return bound, aid, confirmed["execution_run_id"]


def write_artifacts(bound, frozen):
    folder = Path(bound.project_path) / frozen["output_dir"] / "deliverables"
    folder.mkdir(parents=True, exist_ok=True)
    value = {"schema": "analysis-selection-v2", "parameters": [],
        "analysis": {"status": "not_applicable", "reason": "Direct synthetic result."},
        "result": {"path": "results.csv", "id_column": "id", "row_id": "m1",
            "value_column": "value", "unit_column": "unit", "value_type": "number",
            "source_unit": "units", "reported_unit": "units", "reported_value": 123000,
            "scale": 1, "offset": 0, "significant_figures": 3, "rounding": "half_even"}}
    (folder / "analysis.py").write_text("quantity = 123456.7\n# Report to three significant figures.\n")
    (folder / "report.md").write_text("Synthetic quantity: 123000 (3 significant figures).\n")
    (folder / "results.csv").write_text("id,value,unit\nm1,123456.7,units\n")
    (folder / "final_answer.json").write_text('{"question_id":"synthetic-v2","answer":123000}')
    (folder / "analysis_selection.json").write_text(json.dumps(value))
    return folder


@pytest.mark.parametrize("disable_new_admission", [False, True])
@pytest.mark.parametrize("explicit_answer_alias", [False, True])
def test_frozen_v2_publishes_normalized_receipt_without_extra_model_or_source_edit(
        live, monkeypatch, disable_new_admission, explicit_answer_alias):
    bound, aid, rid = prepared(live)
    frozen = deepcopy(contract(bound, aid, rid))
    if disable_new_admission:
        monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
        monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "0")
    prompts, seen = patch_turns(monkeypatch, []), {}

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        if explicit_answer_alias:
            path = folder / "analysis_selection.json"
            value = json.loads(path.read_text())
            value["result"]["answer_path"] = "final_answer.json"
            path.write_text(json.dumps(value))
        raw = (folder / "analysis_selection.json").read_bytes()
        control = TaskCompletionControl(kw["completion_verifier"])
        code, response = control.finish({"status": "completed", "summary": "123000",
                                         "outputs": [str(folder)]})
        assert code == 0, response
        assert (folder / "analysis_selection.json").read_bytes() == raw
        seen["receipt"] = deepcopy(control.receipt["analysis_selection_receipt"])
        seen["raw"] = raw
        return {"success": True, "reply": control.result_summary(), "task_completion": control.receipt}

    run(bound, aid, rid, loop=loop)
    assert prompts == [] and bound.tasks().current(aid)[1]["status"] == "completed"
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    receipt = saved["acceptance_check"]["analysis_selection_receipt"]
    assert receipt == seen["receipt"]
    assert receipt["evidence_schema"] == "analysis-selection-v2" and receipt["policy"] == POLICY
    assert len(receipt["normalizations"]) == 3 and receipt["scientific_validation"] is False
    assert receipt["sensitivity_check"]["status"] == "not_declared"
    assert contract(bound, aid, rid) == frozen
    published = Path(bound.project_path) / frozen["result_output_dir"] / POLICY["path"]
    assert published.read_bytes() == seen["raw"]


@pytest.mark.parametrize("fault", ["ambiguous-path", "wrong-explicit-answer", "wrong-precision", "wrong-json-id"])
def test_bad_v2_evidence_returns_to_same_run_and_can_be_repaired_in_place(live, monkeypatch, fault):
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    prompts = patch_turns(monkeypatch, [])

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        manifest_path = folder / "analysis_selection.json"
        value = json.loads(manifest_path.read_text())
        if fault == "ambiguous-path":
            (folder.parent / "results.csv").write_bytes((folder / "results.csv").read_bytes())
        elif fault == "wrong-explicit-answer":
            value["result"]["answer_path"] = "other.json"
            (folder / "other.json").write_bytes((folder / "final_answer.json").read_bytes())
        elif fault == "wrong-precision":
            value["result"]["decimal_places"] = 0
        else:
            (folder / "final_answer.json").write_text('{"question_id":"wrong","answer":123000}')
        manifest_path.write_text(json.dumps(value))
        control = TaskCompletionControl(kw["completion_verifier"])
        args = {"status": "completed", "summary": "123000", "outputs": [str(folder)]}
        if fault == "ambiguous-path":
            args["outputs"].append(str(folder.parent / "results.csv"))
        code, response = control.finish(args)
        assert code != 0 and "Continue the SAME Run" in response["reason"] and control.receipt is None
        if fault == "ambiguous-path":
            (folder.parent / "results.csv").unlink()
            args["outputs"] = [str(folder)]
        write_artifacts(bound, frozen)
        code, response = control.finish(args)
        assert code == 0, response
        assert control.receipt["execution_run_id"] == rid
        return {"success": True, "reply": control.result_summary(), "task_completion": control.receipt}

    run(bound, aid, rid, loop=loop)
    state = bound.tasks().current(aid)[1]
    assert prompts == [] and state["status"] == "completed", state.get("summary")


@pytest.mark.parametrize("changed", ["results.csv", "analysis_selection.json"])
def test_v2_publication_rechecks_original_hash_not_just_normalized_path(live, monkeypatch, changed):
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    prompts = patch_turns(monkeypatch, [])
    finished = []

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        control = TaskCompletionControl(kw["completion_verifier"])
        code, response = control.finish({"status": "completed", "summary": "123000", "outputs": [str(folder)]})
        assert code == 0, response
        finished.append(True)
        with (folder / changed).open("a") as stream:
            stream.write("\n")
        return {"success": True, "reply": control.result_summary(), "task_completion": control.receipt}

    run(bound, aid, rid, loop=loop)
    assert finished == [True] and prompts == [] and bound.tasks().current(aid)[1]["status"] != "completed"
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / CHECKS["path"]).exists()


@pytest.mark.parametrize("version", ["analysis-selection-v1", "analysis-selection-v3"])
def test_frozen_v2_cannot_use_manifest_of_another_version(live, monkeypatch, version):
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    patch_turns(monkeypatch, [])
    checked = []

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        path = folder / "analysis_selection.json"
        value = json.loads(path.read_text())
        value["schema"] = version
        path.write_text(json.dumps(value))
        control = TaskCompletionControl(kw["completion_verifier"])
        code, response = control.finish({"status": "completed", "summary": "123000", "outputs": [str(folder)]})
        assert code != 0 and "schema" in response["reason"] and control.receipt is None
        checked.append(True)
        return {"success": False, "reply": "Invalid evidence version", "task_completion": None}

    run(bound, aid, rid, loop=loop)
    assert checked == [True] and bound.tasks().current(aid)[1]["status"] != "completed"


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_unique_path_resolution_never_weakens_real_file_link_checks(live, monkeypatch, link_kind):
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    patch_turns(monkeypatch, [])
    checked = []

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        files = bound.files()
        completion = files.verify_run_completion(aid, rid, paths=[str(folder)])
        source, target = folder / "results.csv", folder / "other.csv"
        target.write_bytes(source.read_bytes())
        source.unlink()
        if link_kind == "symlink":
            source.symlink_to(target.name)
        else:
            source.hardlink_to(target)
        with pytest.raises((ValueError, OSError)):
            verify_analysis_selection(files, frozen, completion)
        checked.append(True)
        return {"success": False, "reply": "Rejected file link", "task_completion": None}

    run(bound, aid, rid, loop=loop)
    assert checked == [True] and bound.tasks().current(aid)[1]["status"] != "completed"


@pytest.mark.parametrize("schema", [None, "analysis-selection-v1", "analysis-selection-v3"])
def test_acceptance_persistence_requires_the_exact_frozen_v2_schema(live, monkeypatch, schema):
    from backend.services.runtime import mapcore_acceptance as acceptance
    from backend.services.session.mapcore_session_store import SessionStore

    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    patch_turns(monkeypatch, [])

    def pause_acceptance(*args, **kwargs):
        raise BlockingIOError("Synthetic pause before acceptance persistence")

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        control = TaskCompletionControl(kw["completion_verifier"])
        code, response = control.finish({"status": "completed", "summary": "123000", "outputs": [str(folder)]})
        assert code == 0, response
        return {"success": True, "reply": control.result_summary(), "task_completion": control.receipt}

    monkeypatch.setattr(acceptance, "ensure_acceptance", pause_acceptance)
    with pytest.raises(BlockingIOError):
        run(bound, aid, rid, loop=loop)
    completion = deepcopy(SessionStore(bound).read("runtime:" + rid, "transport")["task_completion"])
    receipt = completion["analysis_selection_receipt"]
    if schema is None:
        receipt.pop("evidence_schema")
    else:
        receipt["evidence_schema"] = schema
    check = {"status": "passed", "detail": "Synthetic delivery check", "gate_kind": "deterministic-delivery-v1",
             "scope": "delivery_format_only", "scientific_validation": False}
    with pytest.raises(ValueError, match="schema must match the frozen policy version"):
        bound.executions().record_acceptance(aid, rid, actor=acceptance.OBSERVER,
            check=check, completion=completion, request_id="forged-v2-schema")
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert not saved.get("acceptance_check")
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / CHECKS["path"]).exists()


@pytest.mark.parametrize("command,expected", [("stop", "interrupted"), ("cancel-run", "awaiting_confirmation")])
def test_v2_normalization_cannot_override_stop_or_cancel_at_publication(live, monkeypatch, command, expected):
    from backend.services.runtime import analysis_selection_verification as adapter

    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    original, checks = adapter.verify_analysis_selection, []
    prompts = patch_turns(monkeypatch, [])

    def checked(*args, **kwargs):
        receipt = original(*args, **kwargs)
        checks.append(True)
        if len(checks) == 2:
            state = bound.tasks().current(aid)[1]
            bound.executions().control(aid, rid, actor=HUMAN, command=command,
                expected_control_version=state["control_version"], request_id="cancel-v2-selection")
        return receipt

    def loop(**kw):
        folder = write_artifacts(bound, frozen)
        control = TaskCompletionControl(kw["completion_verifier"])
        code, response = control.finish({"status": "completed", "summary": "123000", "outputs": [str(folder)]})
        assert code == 0, response
        return {"success": True, "reply": control.result_summary(), "task_completion": control.receipt}

    monkeypatch.setattr(adapter, "verify_analysis_selection", checked)
    run(bound, aid, rid, loop=loop)
    assert len(checks) >= 2 and prompts == [] and bound.tasks().current(aid)[1]["status"] == expected
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / CHECKS["path"]).exists()
