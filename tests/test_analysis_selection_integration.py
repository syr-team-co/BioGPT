"""Opt-in evidence in the real Run/finish/publication flow; no model or project data."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import HUMAN, SPECIALIST, plan
from test_execution_semantics import candidate
from test_mapcore_acceptance import contract, patch_turns, run
from test_lean_delivery_acceptance import prepared as prepare_legacy, artifact_loop

from backend.services.biolab.worker import worker_agent_loop_service as worker_loop
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.mapcore.binding import resolve
from backend.services.runtime import analysis_selection_verification as selection_adapter
from backend.services.runtime import mapcore_runner as runner
from backend.services.runtime import mapcore_acceptance as acceptance
from backend.services.session.mapcore_session_store import SessionStore


POLICY = {"version": "analysis-selection-v1", "path": "deliverables/analysis_selection.json",
          "answer_field": "answer"}
CHECKS = {"schema": "json-object-v1", "path": "deliverables/final_answer.json", "json_schema": {
    "type": "object", "properties": {"answer": {"type": "number"}},
    "required": ["answer"], "additionalProperties": False,
}}


@pytest.fixture(autouse=True)
def isolated_policy(monkeypatch):
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")


def prepared(live, *, checks=CHECKS, detailed=False):
    root, tasks = live
    proposal = plan(inputs=[], expected_outputs=["deliverables"])
    proposal.pop("instruction")
    assumptions = [{"text": "Synthetic records are independent", "check": "Inspect supplied row definitions"}] if detailed else []
    proposal.update(execution_semantics=candidate(requirements=[], assumptions=assumptions), completion_criteria=[])
    created = tasks.create(plan=proposal, actor=SPECIALIST, worker_id=1, worker_type="analysis",
        request_id="selection-task", source_request="Calculate the synthetic result and report it as a percentage.")
    bound = resolve(root)
    aid = created["action_id"]
    options = {"execution_profile": "lean-v1", "delivery_checks": checks, "analysis_selection_policy": POLICY}
    preview = bound.executions().preview(aid, **options)
    confirmed = bound.executions().confirm(aid, actor=HUMAN, expected_version=1,
        approval_hash=preview["approval_hash"], request_id="selection-confirm", **options)
    return bound, aid, confirmed["execution_run_id"]


def manifest():
    return {"schema": "analysis-selection-v1", "parameters": [
        {"name": "k", "value": 2, "source": "data_selected", "value_column": "effective_complexity"}],
        "analysis": {"status": "selected", "source": "data_selected", "selected_id": "m1",
            "implementation": "statsmodels.OLS", "centering": "none", "intercept": True,
            "effective_complexity": 2, "candidates_path": "deliverables/candidates.csv",
            "comparable_group": {"cohort": "all"},
            "rule": {"metric_column": "AIC", "direction": "min", "ties": "reject"}},
        "result": {"path": "deliverables/results.csv", "id_column": "candidate_id", "row_id": "m1",
            "value_column": "estimate", "unit_column": "unit", "value_type": "number",
            "source_unit": "proportion", "reported_unit": "percent", "reported_value": 25,
            "scale": 100, "offset": 0, "decimal_places": 1, "rounding": "half_even",
            "answer_path": "deliverables/final_answer.json", "answer_field": "answer"}}


def write_artifacts(bound, frozen, *, answer=25):
    root = Path(bound.project_path) / frozen["output_dir"] / "deliverables"
    root.mkdir(parents=True, exist_ok=True)
    (root / "analysis.py").write_text("estimate = 0.25\nreported_percent = estimate * 100\n")
    (root / "report.md").write_text("Synthetic example only. Selected m1; result 25 percent.\n")
    (root / "candidates.csv").write_text(
        "candidate_id,cohort,implementation,centering,intercept,effective_complexity,AIC\n"
        "m1,all,statsmodels.OLS,none,true,2,10\nm2,all,statsmodels.OLS,none,true,3,12\n")
    (root / "results.csv").write_text("candidate_id,estimate,unit\nm1,0.25,proportion\nm2,0.4,proportion\n")
    (root / "final_answer.json").write_text(json.dumps({"answer": answer}))
    (root / "analysis_selection.json").write_text(json.dumps(manifest()))
    return root


def finishing_loop(bound, aid, rid, *, answer=25, edit_after=False, strip_receipt=False):
    def loop(**kw):
        root = write_artifacts(bound, contract(bound, aid, rid), answer=answer)
        control = TaskCompletionControl(kw["completion_verifier"])
        code, response = control.finish({"status": "completed", "summary": "25 percent",
            "outputs": [str(root)], "limitations": []})
        if edit_after:
            (root / "final_answer.json").write_text('{"answer": 40}')
        receipt = deepcopy(control.receipt)
        if strip_receipt and receipt:
            receipt.pop("analysis_selection_receipt")
        return {"success": code == 0, "reply": control.result_summary(), "task_completion": receipt,
                "completion_response": response}
    return loop


def test_real_run_verifies_selection_and_publishes_with_no_extra_model(live, monkeypatch):
    bound, aid, rid = prepared(live)
    frozen = deepcopy(contract(bound, aid, rid))
    source = Path(bound.project_path) / "raw/input.csv"
    original = source.read_bytes()
    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    assert prompts == [] and source.read_bytes() == original
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    receipt = saved["acceptance_check"]["analysis_selection_receipt"]
    assert receipt["scientific_validation"] is False
    assert receipt["policy"] == POLICY and receipt["selected_id"] == "m1"
    assert receipt["action_id"] == aid and receipt["execution_run_id"] == rid
    assert receipt["result_checked"] is True
    assert contract(bound, aid, rid) == frozen
    assert json.loads((Path(bound.project_path) / frozen["result_output_dir"] /
        CHECKS["path"]).read_text())["answer"] == 25


@pytest.mark.parametrize("transport", ["json", "native"])
@pytest.mark.parametrize("initial_answer,repair,expected_requests,format_fault", [
    (25, False, 1, None), (40, True, 2, None), (40, False, 3, None),
    (25, True, 2, "question-id"), (25, True, 2, "extra-property"), (25, True, 2, "enum"),
])
def test_finish_rejection_returns_to_same_run_and_existing_retry_budget(
        live, monkeypatch, transport, initial_answer, repair, expected_requests, format_fault):
    checks = deepcopy(CHECKS)
    valid_answer = {"answer": 25}
    if format_fault == "question-id":
        checks["json_schema"]["properties"]["question_id"] = {"type": "string", "const": "synthetic"}
        checks["json_schema"]["required"].append("question_id")
        valid_answer["question_id"] = "synthetic"
    elif format_fault == "enum":
        checks["json_schema"]["properties"]["answer"]["enum"] = [25]
    bound, aid, rid = prepared(live, checks=checks)
    prompts = patch_turns(monkeypatch, [])
    requests, controls = [], []
    monkeypatch.setattr(worker_loop, "_build_messages", lambda *a, **kw: [])
    from backend.services.specialist import prompt_context_service
    monkeypatch.setattr(prompt_context_service, "load_instance_prompt_context", lambda **kw: None)
    monkeypatch.setattr(worker_loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)

    def loop(**kw):
        frozen = contract(bound, aid, rid)
        root = write_artifacts(bound, frozen, answer=initial_answer)
        if format_fault:
            bad = {**valid_answer}
            if format_fault == "question-id":
                bad["question_id"] = "different-question"
            elif format_fault == "extra-property":
                bad["not_allowed"] = "extra"
            else:
                bad["answer"] = 40
                evidence = manifest()
                evidence["result"]["reported_value"] = 40
                (root / "results.csv").write_text("candidate_id,estimate,unit\nm1,0.4,proportion\nm2,0.5,proportion\n")
                (root / "analysis_selection.json").write_text(json.dumps(evidence))
            (root / "final_answer.json").write_text(json.dumps(bad))
        control = TaskCompletionControl(kw["completion_verifier"])
        controls.append(control)
        ctx = SimpleNamespace(task_completion=control, execution_contract=frozen, protect_project=True,
            project_write_roots=[frozen["output_dir"]], execution_claim=kw["gateway_context"]["_mapcore_runtime_claim"],
            execution_run_id=rid, execution_project_id=bound.project_id, specialist_instance_id=frozen["specialist_instance_id"])

        class Complete:
            def __call__(self, messages, *, use_tools):
                requests.append(deepcopy(messages))
                if len(requests) > 1:
                    assert "Continue the SAME Run" in messages[-1]["content"]
                    assert control.receipt is None and ctx.execution_run_id == rid
                    if repair:
                        write_artifacts(bound, frozen)
                        (root / "final_answer.json").write_text(json.dumps(valid_answer))
                args = {"status": "completed", "summary": "25 percent", "outputs": [str(root)]}
                if transport == "json":
                    return json.dumps({"tool": "finish_task", "args": args}), None
                return "", [SimpleNamespace(id="finish_" + str(len(requests)),
                    function=SimpleNamespace(name="finish_task", arguments=json.dumps(args)))]

        reply, trace, stopped, _ = worker_loop._run_loop(completer=Complete(), transport=transport,
            worker_id=1, worker=None, user_message=kw["user_message"], roster_entry_id=kw["roster_entry_id"],
            mode="project-execution", project_path=bound.project_path, ctx=ctx, max_steps=5,
            on_progress=lambda _: None, on_tool_event=kw["on_tool_event"], should_stop=kw["should_stop"])
        assert len(trace) == expected_requests and not stopped
        return {"success": control.receipt is not None, "reply": reply, "task_completion": control.receipt}

    run(bound, aid, rid, loop=loop)
    assert len(requests) == expected_requests and len(controls) == 1 and prompts == []
    if initial_answer == 25 or repair:
        assert bound.tasks().current(aid)[1]["status"] == "completed"
    else:
        assert controls[0].exhausted and controls[0].receipt is None
        assert bound.tasks().current(aid)[1]["status"] != "completed"
        assert not (Path(bound.project_path) / contract(bound, aid, rid)["result_output_dir"] /
            CHECKS["path"]).exists()


@pytest.mark.parametrize("fault", ["wrong-answer", "changed-after-finish", "missing-receipt"])
def test_bad_evidence_never_publishes_or_overwrites_existing_results(live, monkeypatch, fault):
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    target = Path(bound.project_path) / frozen["result_output_dir"] / CHECKS["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"existing result stays unchanged")
    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid,
        answer=40 if fault == "wrong-answer" else 25,
        edit_after=fault == "changed-after-finish", strip_receipt=fault == "missing-receipt"))
    assert bound.tasks().current(aid)[1]["status"] != "completed" and prompts == []
    assert target.read_bytes() == b"existing result stays unchanged"


@pytest.mark.parametrize("profile", ["standard", "lean-v1"])
def test_historical_contracts_do_not_enter_new_verifier(live, monkeypatch, profile):
    bound, aid, rid = prepare_legacy(live, profile=profile)
    monkeypatch.setattr(selection_adapter, "verify_analysis_selection",
        lambda *a, **kw: pytest.fail("Old contract must not call the analysis-selection verifier"))
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}] if profile == "standard" else [])
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    assert len(prompts) == (1 if profile == "standard" else 0)


def test_each_evidence_file_is_read_once_per_check_even_with_early_shape_check(live, monkeypatch):
    bound, aid, rid = prepared(live)
    read = selection_adapter._verified_bytes
    verify = selection_adapter.verify_analysis_selection
    reads, verified = [], []

    def counted_read(files, path, receipt, **kw):
        reads.append(path)
        return read(files, path, receipt, **kw)

    def counted_verify(*args):
        start = len(reads)
        result = verify(*args)
        current = reads[start:]
        assert len(current) == len(set(current)) == 4
        verified.append(True)
        return result

    monkeypatch.setattr(selection_adapter, "_verified_bytes", counted_read)
    monkeypatch.setattr(selection_adapter, "verify_analysis_selection", counted_verify)
    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    assert verified == [True, True, True] and prompts == []


@pytest.mark.parametrize("missing_finish_receipt", [False, True])
def test_semantic_model_review_also_requires_the_finish_selection_receipt(live, monkeypatch, missing_finish_receipt):
    bound, aid, rid = prepared(live, detailed=True)
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid, strip_receipt=missing_finish_receipt))
    assert len(prompts) == (0 if missing_finish_receipt else 1)
    assert (bound.tasks().current(aid)[1]["status"] == "completed") is (not missing_finish_receipt)


def test_model_format_repair_cannot_change_the_evidenced_answer(live, monkeypatch):
    bound, aid, rid = prepared(live, detailed=True)
    frozen = contract(bound, aid, rid)
    prompts = patch_turns(monkeypatch, [
        {"verdict": "fixable", "repair_instruction": "Synthetic format repair"},
        {"files": [{"path": frozen["output_dir"] + "/deliverables/final_answer.json", "content": '{"answer":40}'}]},
        {"verdict": "pass"},
    ])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    assert len(prompts) == 3
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / CHECKS["path"]).exists()


def test_finish_tool_explains_frozen_policy_but_cannot_choose_or_disable_it():
    from test_assumption_resolution_tools import context
    ctx = context()
    ctx.execution_contract["analysis_selection_policy"] = deepcopy(POLICY)
    spec = worker_loop._context_model_tool_registry(ctx)["finish_task"]
    assert "frozen analysis-selection evidence file" in spec["description"]
    assert "analysis_selection_policy" not in spec["parameters"]["properties"]
    assert "analysis_selection_receipt" not in spec["parameters"]["properties"]
    del ctx.execution_contract["analysis_selection_policy"]
    assert "frozen analysis-selection evidence file" not in worker_loop._context_model_tool_registry(ctx)["finish_task"]["description"]


@pytest.mark.parametrize("fault", ["other-run", "false-verification", "changed-evidence", "missing-evidence"])
def test_adapter_rejects_wrong_identity_or_unverified_evidence(live, monkeypatch, fault):
    bound, aid, rid = prepared(live)
    failures = []

    def loop(**kw):
        frozen = contract(bound, aid, rid)
        root = write_artifacts(bound, frozen)
        files = bound.files()
        receipt = files.verify_run_completion(aid, rid, paths=[str(root)])
        if fault == "other-run":
            receipt["execution_run_id"] = "old-run"
        elif fault == "false-verification":
            receipt["verified"] = "true"
        elif fault == "changed-evidence":
            (root / "analysis_selection.json").write_text("{}")
        else:
            receipt["verified_outputs"] = [row for row in receipt["verified_outputs"]
                if not row["path"].endswith("/analysis_selection.json")]
        with pytest.raises(ValueError):
            selection_adapter.verify_analysis_selection(files, frozen, receipt)
        failures.append(True)
        return {"success": False, "reply": "Synthetic invalid evidence rejected"}

    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=loop)
    assert failures == [True] and prompts == []
    assert bound.tasks().current(aid)[1]["status"] != "completed"


def test_publication_recovery_reuses_bound_evidence_without_replaying_model(live, monkeypatch):
    from backend.services.files import task_unit_publication
    bound, aid, rid = prepared(live)
    original = task_unit_publication.publish
    monkeypatch.setattr(task_unit_publication, "publish", lambda *a, **kw: (_ for _ in ()).throw(BlockingIOError()))
    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == "reviewing"
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    expected = saved["acceptance_check"]["analysis_selection_receipt"]
    monkeypatch.setattr(task_unit_publication, "publish", original)
    run(bound, aid, rid, loop=lambda **kw: pytest.fail("Do not replay the completed analysis"))
    assert bound.tasks().current(aid)[1]["status"] == "completed" and prompts == []
    transport = SessionStore(bound).read("runtime:" + rid, "transport")
    assert transport["acceptance_completion"]["analysis_selection_receipt"] == expected


@pytest.mark.parametrize("fault", ["missing", "scientific", "scope", "other-run", "policy", "hash"])
def test_persisted_acceptance_rejects_missing_or_forged_selection_receipt(live, monkeypatch, fault):
    bound, aid, rid = prepared(live)
    monkeypatch.setattr(acceptance, "ensure_acceptance",
        lambda *a, **kw: (_ for _ in ()).throw(BlockingIOError("Synthetic pause before acceptance")))
    with pytest.raises(BlockingIOError):
        run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == "reviewing"
    completion = deepcopy(SessionStore(bound).read("runtime:" + rid, "transport")["task_completion"])
    receipt = completion["analysis_selection_receipt"]
    if fault == "missing":
        completion.pop("analysis_selection_receipt")
    elif fault == "scientific":
        receipt["scientific_validation"] = True
    elif fault == "scope":
        receipt["scope"] = "scientific_correctness"
    elif fault == "other-run":
        receipt["execution_run_id"] = "a-prior-run"
    elif fault == "policy":
        receipt["policy"]["path"] = "different.json"
    else:
        receipt["evidence"]["sha256"] = "0" * 64
    check = {"status": "passed", "detail": "Synthetic delivery check", "gate_kind": "deterministic-delivery-v1",
        "scope": "delivery_format_only", "scientific_validation": False}
    with pytest.raises(ValueError):
        bound.executions().record_acceptance(aid, rid, actor=acceptance.OBSERVER,
            check=check, completion=completion, request_id="forged-selection")
    stored = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert not stored.get("acceptance_check")


@pytest.mark.parametrize("actual_nul", [False, True])
def test_receipt_preserves_literal_unicode_escape_but_rejects_real_nul(live, monkeypatch, actual_nul):
    bound, aid, rid = prepared(live)
    monkeypatch.setattr(acceptance, "ensure_acceptance",
        lambda *a, **kw: (_ for _ in ()).throw(BlockingIOError("Synthetic pause before acceptance")))
    with pytest.raises(BlockingIOError):
        run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    completion = deepcopy(SessionStore(bound).read("runtime:" + rid, "transport")["task_completion"])
    text = "Actual NUL: \x00" if actual_nul else r"Documented literal escape: \u0000"
    completion["analysis_selection_receipt"]["provisional_defaults"] = [{
        "name": "synthetic_note", "status": "provisional_unvalidated", "reason": text,
        "limitation": "Test only; not scientific validation",
    }]
    check = {"status": "passed", "detail": "Synthetic delivery check", "gate_kind": "deterministic-delivery-v1",
        "scope": "delivery_format_only", "scientific_validation": False}
    before = bound.store.project(bound.project_id)["head_seq"]

    def persist():
        return bound.executions().record_acceptance(aid, rid, actor=acceptance.OBSERVER,
            check=check, completion=completion, request_id="literal-or-real-nul")

    if actual_nul:
        with pytest.raises(ValueError, match="NUL"):
            persist()
        assert bound.store.project(bound.project_id)["head_seq"] == before
        saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
        assert not saved.get("acceptance_check")
    else:
        persist()
        saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
        note = saved["acceptance_check"]["analysis_selection_receipt"]["provisional_defaults"][0]["reason"]
        assert note == text and "\x00" not in note and r"\u0000" in note


@pytest.mark.parametrize("command,expected", [("stop", "interrupted"), ("cancel-run", "awaiting_confirmation")])
def test_cancel_and_stop_keep_authority_over_late_selection_check(live, monkeypatch, command, expected):
    bound, aid, rid = prepared(live)
    original = selection_adapter.verify_analysis_selection
    checks = []

    def checked(*args, **kwargs):
        receipt = original(*args, **kwargs)
        checks.append(True)
        if len(checks) == 2:  # First publication check, after the active loop ended.
            state = bound.tasks().current(aid)[1]
            bound.executions().control(aid, rid, actor=HUMAN, command=command,
                expected_control_version=state["control_version"], request_id="selection-cancel")
        return receipt

    monkeypatch.setattr(selection_adapter, "verify_analysis_selection", checked)
    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=finishing_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == expected and prompts == []
    assert not (Path(bound.project_path) / contract(bound, aid, rid)["result_output_dir"] /
        CHECKS["path"]).exists()
