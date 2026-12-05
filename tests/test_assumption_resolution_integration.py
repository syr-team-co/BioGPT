"""Bounded assumption correction through isolated SQL and completion receipts.

Synthetic data only: no live project, model call, Docker or benchmark gold.
"""
from copy import deepcopy
from pathlib import Path

import pytest

from test_mapcore_store import store
from test_mapcore_task_commands import commands, HUMAN, SPECIALIST, plan
from test_mapcore_execution import (
    OWNER, TOKEN, checkpoint, claim, confirm, control, finish, start, tool,
)
from test_execution_semantics import candidate
from test_mapcore_planning_adapters import live
from test_mapcore_acceptance import patch_turns

from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.mapcore.assumption_resolution import POLICY_FIELD, POLICY_VERSION, assumption_index
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.store import MapCoreConflict
from backend.services.session.execution_handoff_service import compile_bundle


OBSERVATION = "Metadata dictionary: donor_id identifies the independent biological replicate."


@pytest.fixture
def runtime(commands):
    return ExecutionCommands(commands.store, "p1")


def saved_task(commands, monkeypatch, *, policy=True, compact=False, handoff=None):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_ASSUMPTION_RESOLUTION", "1" if policy else "0")
    proposed_plan = plan(inputs=[], execution_semantics=candidate())
    options = {}
    if handoff is not None:
        candidates, bundle = handoff
        proposed_plan["evidence_sources"] = candidates
        options["handoff_bundle"] = bundle
    if compact:
        proposed_plan.pop("instruction")  # Current Task Unit staging/publication layout.
    return commands.create(
        plan=proposed_plan, actor=SPECIALIST,
        worker_id=1, worker_type="analysis", request_id="resolution-task",
        source_request="Please keep all samples", **options,
    )


def frozen(commands, run):
    return commands.store.get_entity(
        "p1", "execution_contract", run["action_id"] + ":" + run["execution_run_id"],
    )


def launched(commands, runtime, monkeypatch, *, policy=True):
    run = confirm(runtime, saved_task(commands, monkeypatch, policy=policy))
    claim(runtime, run)
    start(runtime, run)
    return run


def observed(runtime, run, *, result=OBSERVATION, call_id="call1", exit_code=0):
    tool(runtime, run, "started", call_id=call_id)
    tool(runtime, run, "completed" if exit_code == 0 else "failed", call_id=call_id,
         result=result, exit_code=exit_code)


def proposed(commands, run, **changes):
    # Compute a syntactically valid candidate even for the negative old-policy
    # test; this local projection never updates the stored frozen contract.
    indexed = {**frozen(commands, run)["payload"], POLICY_FIELD: POLICY_VERSION}
    return {
        "assumption_id": assumption_index(indexed)[0]["assumption_id"],
        "interpretation": "Use donor_id for replicate summaries, retaining all supplied samples.",
        "reason": "The inspected dictionary distinguishes donor identity from sample label.",
        "evidence": [{"ref": "call1", "quote": OBSERVATION}],
        "constraint_check": "All samples remain included; this resolves the planner's unverified replicate-label hypothesis.",
        **changes,
    }


def completion(commands, run):
    path = frozen(commands, run)["payload"]["output_dir"] + "/report.md"
    return {
        "verified": True, "action_id": run["action_id"],
        "execution_run_id": run["execution_run_id"], "output_paths": [path],
        "verified_outputs": [{"path": path, "sha256": "a" * 64, "bytes": 80}],
    }


def record(commands, runtime, run, *, request="resolve", resolutions=None, receipt=None, **overrides):
    return runtime.record_assumption_resolutions(
        run["action_id"], run["execution_run_id"], owner=OWNER, token=overrides.pop("token", TOKEN),
        resolutions=resolutions if resolutions is not None else [proposed(commands, run)],
        completion=receipt if receipt is not None else completion(commands, run),
        request_id=request, **overrides,
    )


def records(runtime, run):
    return runtime.assumption_resolution_records(run["action_id"], run["execution_run_id"])


def test_new_policy_is_server_frozen_and_decision_is_idempotent_audit_only(commands, runtime, monkeypatch):
    run = launched(commands, runtime, monkeypatch)
    before = deepcopy(frozen(commands, run))
    assert before["payload"][POLICY_FIELD] == POLICY_VERSION
    observed(runtime, run)
    first = record(commands, runtime, run)
    assert record(commands, runtime, run) == first
    saved = records(runtime, run)
    assert len(saved) == 1
    assert saved[0]["authority"] == "audit_only"
    assert saved[0]["review_status"] == "pending_acceptance"
    assert saved[0]["provenance_status"] == "provenance_verified"
    assert saved[0]["evidence"][0]["quote"] == OBSERVATION
    assert saved[0]["source_details"] == [{
        "ref": "call1", "source_run_id": run["execution_run_id"], "tool": "read_file",
        "args_excerpt": '{"path":"raw/input.csv"}', "args_truncated": False,
        "freshness": "observed_in_current_run",
    }]
    assert frozen(commands, run) == before


@pytest.mark.parametrize("freshness", [None, "unknown", "stale", "current"])
def test_handoff_requires_current_server_freshness_and_preserves_actual_source(commands, runtime, monkeypatch, freshness):
    candidates = [{"claim": "The dictionary defines the replicate identifier", "kind": "data_structure",
        "source_ref": {"kind": "tool", "progress_id": "ctp_dictionary", "index": 0}}]
    original = {"tool": "read_file", "status": "returned", "args": {"path": "raw/dictionary.txt"},
                "result": {"ok": True, "text": OBSERVATION}}
    sealed = compile_bundle(candidates, project_id="p1", specialist_id="robin", chat_scope="roster:r1",
        receipt_loader=lambda scope, key: {"progress_id": "ctp_dictionary", "chat_run_id": "chat_read_dictionary",
                                          "receipts": [original]})
    run = confirm(runtime, saved_task(commands, monkeypatch, handoff=(candidates, sealed)))
    claim(runtime, run)
    start(runtime, run)
    fact = sealed["facts"][0]
    values = [proposed(commands, run, evidence=[{"ref": fact["fact_id"], "quote": OBSERVATION}])]
    assessment = None if freshness is None else {
        "bundle_digest": sealed["digest"], "facts": [{"fact_id": fact["fact_id"], "freshness": freshness}],
    }
    if freshness != "current":
        with pytest.raises(ValueError, match="successful bound receipt"):
            record(commands, runtime, run, resolutions=values, handoff_freshness=assessment)
        assert records(runtime, run) == []
    else:
        record(commands, runtime, run, resolutions=values, handoff_freshness=assessment)
        saved = records(runtime, run)[0]
        detail = saved["source_details"][0]
        assert detail["ref"] == fact["fact_id"]
        assert detail["tool"] == original["tool"]
        assert detail["args_excerpt"] == '{"path":"raw/dictionary.txt"}'
        assert detail["args_truncated"] is False
        assert detail["source_ref"] == fact["source_ref"]
        assert detail["source_ref"]["chat_run_id"] == "chat_read_dictionary"
        assert detail["freshness"] == "current_at_run_start"
        assert saved["review_status"] == "pending_acceptance"


@pytest.mark.parametrize("evidence", [
    [{"ref": "other-run-call", "quote": OBSERVATION}],
    [{"ref": "call1", "quote": "The dictionary says to discard every sample."}],
])
def test_unbound_or_fabricated_evidence_cannot_be_recorded(commands, runtime, monkeypatch, evidence):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    with pytest.raises(ValueError):
        record(commands, runtime, run, resolutions=[proposed(commands, run, evidence=evidence)])
    assert records(runtime, run) == []


def test_failed_tool_is_not_successful_scientific_evidence(commands, runtime, monkeypatch):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run, exit_code=1)
    with pytest.raises(ValueError):
        record(commands, runtime, run)
    assert records(runtime, run) == []


def test_successful_call_in_another_run_is_not_current_evidence(commands, runtime, monkeypatch):
    first = launched(commands, runtime, monkeypatch)
    observed(runtime, first)
    second_task = commands.create(
        plan=plan(inputs=[], execution_semantics=candidate()), actor=SPECIALIST,
        worker_id=1, worker_type="analysis", request_id="second-task",
        source_request="Please keep all samples",
    )
    second = confirm(runtime, second_task, "confirm-second")
    claim(runtime, second, request="claim-second")
    start(runtime, second, request="start-second")
    with pytest.raises(ValueError):
        record(commands, runtime, second)
    assert records(runtime, second) == []


def test_unknown_assumption_cannot_create_a_new_scientific_requirement(commands, runtime, monkeypatch):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    with pytest.raises(ValueError):
        record(commands, runtime, run, resolutions=[proposed(commands, run, assumption_id="asm_missing")])
    assert records(runtime, run) == []


def test_missing_private_claim_cannot_record_a_resolution(commands, runtime, monkeypatch):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    with pytest.raises(MapCoreConflict):
        record(commands, runtime, run, token="z" * 48)
    assert records(runtime, run) == []


@pytest.mark.parametrize("command", ["pause", "cancel-run"])
def test_pause_and_cancel_win_over_late_resolution_submission(commands, runtime, monkeypatch, command):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    control(runtime, run, command)
    with pytest.raises((MapCoreConflict, ValueError)):
        record(commands, runtime, run)
    assert records(runtime, run) == []


@pytest.mark.parametrize("mutation", [
    {"verified": False}, {"execution_run_id": "other-run"}, {"action_id": "other-task"},
    {"verified_outputs": []},
])
def test_resolution_requires_this_runs_verified_deliverable_receipt(commands, runtime, monkeypatch, mutation):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    receipt = {**completion(commands, run), **mutation}
    with pytest.raises(ValueError):
        record(commands, runtime, run, receipt=receipt)
    assert records(runtime, run) == []


def test_old_saved_plan_does_not_adopt_new_policy_at_confirmation(commands, runtime, monkeypatch):
    task = saved_task(commands, monkeypatch, policy=False)
    before = runtime.preview(task["action_id"])
    monkeypatch.setenv("BIOGPT_ASSUMPTION_RESOLUTION", "1")
    assert runtime.preview(task["action_id"]) == before
    run = confirm(runtime, task)
    claim(runtime, run)
    start(runtime, run)
    assert POLICY_FIELD not in frozen(commands, run)["payload"]
    observed(runtime, run)
    with pytest.raises(ValueError):
        record(commands, runtime, run)


@pytest.mark.parametrize("initial_policy", [False, True])
def test_resume_inherits_original_policy_even_when_feature_flag_changes(commands, runtime, monkeypatch, initial_policy):
    run = launched(commands, runtime, monkeypatch, policy=initial_policy)
    before = deepcopy(frozen(commands, run))
    if initial_policy:
        observed(runtime, run)
        record(commands, runtime, run)
    old_records = records(runtime, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    monkeypatch.setenv("BIOGPT_ASSUMPTION_RESOLUTION", "0" if initial_policy else "1")
    runtime.prepare_attempt(run["action_id"], actor=HUMAN, expected_version=1,
                            mode="resume", request_id="resume")
    continuation = confirm(runtime, run, "confirm-resume")
    assert frozen(commands, continuation)["payload"].get(POLICY_FIELD) == before["payload"].get(POLICY_FIELD)
    assert records(runtime, continuation) == old_records
    assert frozen(commands, run) == before


def test_rerun_does_not_inherit_prior_run_resolutions(commands, runtime, monkeypatch):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    record(commands, runtime, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    runtime.prepare_attempt(run["action_id"], actor=HUMAN, expected_version=1,
                            mode="rerun", request_id="rerun")
    fresh = confirm(runtime, run, "confirm-rerun")
    assert records(runtime, fresh) == []
    assert len(records(runtime, run)) == 1


def test_new_plan_does_not_inherit_old_definition_even_if_assumption_text_is_unchanged(commands, runtime, monkeypatch):
    run = launched(commands, runtime, monkeypatch)
    observed(runtime, run)
    record(commands, runtime, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    changed = commands.save_plan(run["action_id"], actor=SPECIALIST, expected_version=1,
        proposal={"change_summary": "Use a new presentation", "execution_strategy": "reuse",
                  "plan": plan(title="New presentation", inputs=[], execution_semantics=candidate())},
        source_request="Please keep all samples", request_id="new-plan")
    assert changed["plan_version"] == 2
    new_run = confirm(runtime, run, "confirm-new-plan")
    assert records(runtime, new_run) == []
    assert len(records(runtime, run)) == 1


def test_resume_can_cite_only_an_explicitly_inherited_decision_not_arbitrary_old_calls(commands, runtime, monkeypatch):
    first = launched(commands, runtime, monkeypatch)
    observed(runtime, first)
    record(commands, runtime, first)
    inherited = records(runtime, first)[0]
    checkpoint(runtime, first)
    finish(runtime, first, outcome="failed")
    runtime.prepare_attempt(first["action_id"], actor=HUMAN, expected_version=1,
                            mode="resume", request_id="resume")
    resumed = confirm(runtime, first, "confirm-resume")
    claim(runtime, resumed, request="claim-resume")
    start(runtime, resumed, request="start-resume")
    with pytest.raises(ValueError):
        record(commands, runtime, resumed, request="unscoped-old-call")
    permitted = proposed(commands, resumed, evidence=[{"ref": inherited["decision_id"], "quote": OBSERVATION}])
    record(commands, runtime, resumed, request="scoped-inherited-evidence", resolutions=[permitted])
    latest = records(runtime, resumed)
    assert len(latest) == 1 and latest[0]["execution_run_id"] == resumed["execution_run_id"]
    detail = latest[0]["source_details"][0]
    assert detail["ref"] == inherited["decision_id"]
    assert detail["tool"] == "prior_resolution"
    assert detail["source_run_id"] == first["execution_run_id"]
    assert detail["freshness"] == "historical_recheck_if_changed"
    assert detail["source_details"] == inherited["source_details"]
    assert records(runtime, first) == [inherited]


def finish_args(**extra):
    return {"status": "completed", "summary": "Measured donor summaries are ready.",
            "outputs": ["report.md"], **extra}


def test_finish_records_correction_after_file_verification_without_an_extra_tool_round():
    sequence = []
    values = [{"assumption_id": "asm_synthetic"}]
    verified = {"verified": True, "output_paths": ["report.md"]}

    def verify(paths):
        sequence.append("files")
        return deepcopy(verified)

    def recorder(resolutions, receipt):
        assert resolutions == values and receipt == verified
        sequence.append("audit")
        return {"ok": True, "decision_ids": ["edec_synthetic"]}

    gate = TaskCompletionControl(verify, resolution_recorder=recorder)
    code, receipt = gate.finish(finish_args(assumption_resolutions=values))
    assert code == 0 and receipt["accepted"]
    assert sequence == ["files", "audit"]
    assert gate.receipt["status"] == "completed"


def test_invalid_finish_files_do_not_append_resolution_records():
    called = []

    def missing(_paths):
        raise ValueError("Required deliverable is missing")

    gate = TaskCompletionControl(missing, resolution_recorder=lambda *args: called.append(args))
    code, receipt = gate.finish(finish_args(assumption_resolutions=[{"assumption_id": "asm_synthetic"}]))
    assert code == 1 and not receipt["accepted"]
    assert called == [] and gate.receipt is None


def test_ordinary_finish_does_not_add_a_resolution_operation():
    gate = TaskCompletionControl(lambda paths: {"verified": True, "output_paths": paths},
                                 resolution_recorder=lambda *args: pytest.fail("No extra audit for an unchanged hypothesis"))
    code, receipt = gate.finish(finish_args())
    assert code == 0 and receipt["accepted"]


def test_old_completion_surface_cannot_silently_accept_new_resolution_fields():
    gate = TaskCompletionControl(lambda paths: {"verified": True, "output_paths": paths})
    code, receipt = gate.finish(finish_args(assumption_resolutions=[{"assumption_id": "asm_synthetic"}]))
    assert code == 1 and not receipt["accepted"] and gate.receipt is None


def test_blocked_finish_cannot_claim_a_successful_resolution():
    gate = TaskCompletionControl(lambda _: pytest.fail("Blocked is not successful output verification"),
                                 resolution_recorder=lambda *args: pytest.fail("Blocked is not an adopted resolution"))
    code, receipt = gate.finish(finish_args(status="blocked", reason="The metadata is ambiguous.",
        assumption_resolutions=[{"assumption_id": "asm_synthetic"}]))
    assert code == 1 and not receipt["accepted"] and gate.receipt is None


@pytest.mark.parametrize("reply,expected", [
    ({"verdict": "pass", "assumption_resolutions_verified": True}, "completed"),
    ({"verdict": "pass"}, "needs_attention"),
    ({"verdict": "pass", "assumption_resolutions_verified": False}, "needs_attention"),
    ({"verdict": "fail", "assumption_resolutions_verified": False,
      "detail": "The inspected evidence does not resolve this interpretation."}, "needs_attention"),
])
def test_existing_acceptance_round_checks_resolution_before_publication(live, monkeypatch, reply, expected):
    from backend.services.mapcore.binding import resolve
    from backend.services.runtime import mapcore_runner

    root, tasks = live
    bound = resolve(root)
    execution = bound.executions()
    run = confirm(execution, saved_task(tasks, monkeypatch, compact=True))
    original = deepcopy(frozen(tasks, run))
    input_path = Path(root) / "raw/input.csv"
    old_bytes = input_path.read_bytes()
    prompts = patch_turns(monkeypatch, [reply])

    def loop(**kw):
        gateway = kw["gateway_context"]
        assert gateway["_execution_contract"][POLICY_FIELD] == POLICY_VERSION
        report = Path(root) / original["payload"]["output_dir"] / "report.md"
        report.write_text("All samples retained. Independent replicates summarized using donor_id.\n")
        call = {"call_id": "call1", "tool": "read_file", "args": {"path": "raw/dictionary.txt"}}
        kw["on_tool_event"]("started", call)
        kw["on_tool_event"]("completed", {**call, "exit_code": 0, "result": OBSERVATION})

        def audit(resolutions, verified):
            return gateway["_record_assumption_resolutions"](
                resolutions=resolutions, completion=verified, request_id="finish-resolution",
            )

        gate = TaskCompletionControl(kw["completion_verifier"], resolution_recorder=audit)
        code, receipt = gate.finish(finish_args(
            outputs=[str(report)], assumption_resolutions=[proposed(tasks, run)],
        ))
        assert code == 0 and receipt["accepted"]
        return {"success": True, "reply": gate.result_summary(), "task_completion": gate.receipt}

    mapcore_runner.run_one(root, run["action_id"], run["execution_run_id"],
                           loop=loop, stop_process=lambda *args: True)
    assert len(prompts) == 1  # The existing acceptance turn, no second science reviewer.
    assert OBSERVATION in prompts[0]
    assert proposed(tasks, run)["interpretation"] in prompts[0]
    assert "assumption_resolutions_verified" in prompts[0]
    assert tasks.current(run["action_id"])[1]["status"] == expected
    assert frozen(tasks, run) == original
    assert input_path.read_bytes() == old_bytes
    destination = Path(root) / original["payload"]["result_output_dir"] / "report.md"
    assert destination.exists() == (expected == "completed")
    assert len(records(execution, run)) == 1


def test_unchanged_hypothesis_needs_no_additional_review_field_or_round(live, monkeypatch):
    from backend.services.mapcore.binding import resolve
    from backend.services.runtime import mapcore_runner
    from test_mapcore_acceptance import fake_loop

    root, tasks = live
    bound = resolve(root)
    run = confirm(bound.executions(), saved_task(tasks, monkeypatch, compact=True))
    before = deepcopy(frozen(tasks, run))
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    mapcore_runner.run_one(root, run["action_id"], run["execution_run_id"],
                           loop=fake_loop(bound), stop_process=lambda *args: True)
    assert len(prompts) == 1
    assert "must additionally include assumption_resolutions_verified" not in prompts[0]
    assert tasks.current(run["action_id"])[1]["status"] == "completed"
    assert frozen(tasks, run) == before
    assert records(bound.executions(), run) == []
