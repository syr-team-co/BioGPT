"""Exercise the genuine finish -> exited -> acceptance -> File Service pipeline in a disposable project."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import SPECIALIST
from test_execution_profile import checks, confirm_profile
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.mapcore.binding import resolve
from backend.services.runtime import mapcore_runner, mapcore_acceptance
from backend.services.runtime.source_first_gate import require_saved_source_check
from backend.services.mapcore.store import MapCoreConflict


@pytest.fixture(autouse=True)
def historical_source_acceptance_contracts(monkeypatch):
    """The review protocol below belongs to previously frozen Runs."""
    from backend.services.runtime import file_delivery_policy
    monkeypatch.setattr(file_delivery_policy, "policy_extension", lambda **kw: {})


def setup_run(live, monkeypatch, source):
    root, tasks = live
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    from backend.services.runtime.lean_execution import build_lean_plan
    opts = {"execution_profile": "source-first-v1"}
    plan = build_lean_plan(title="isolated test", source_request=source, inputs=["raw/input.csv"],
                           expected_outputs=["report.md", "final_answer.json", "numeric_results.csv"], **opts)
    saved = tasks.create(plan=plan, actor=SPECIALIST, worker_id=1, worker_type="analysis",
                         request_id="source-plan", source_request=source)
    bound = resolve(root)
    aid = saved["action_id"]
    opts["delivery_checks"] = checks()
    runtime = bound.executions()
    rid = confirm_profile(runtime, aid, **opts)["execution_run_id"]
    contract = bound.store.get_entity(bound.project_id, "execution_contract", aid + ":" + rid)["payload"]
    return bound, aid, rid, contract


def perform(bound, aid, rid, contract, *, change=None, correction=None, initial_wrong=False):
    attempts = []
    paths = ["report.md", "final_answer.json", "numeric_results.csv"]
    def loop(**kw):
        work = Path(bound.project_path) / contract["output_dir"]
        (work / paths[0]).write_text("Observed a single patient A. Counted stable patient IDs, not visits.")
        answer = work / paths[1]
        answer.write_text('{"answer":1}')
        table = work / paths[2]
        table.write_text("patient_count\n1\n")
        control = TaskCompletionControl(kw["completion_verifier"], source_verifier=kw["gateway_context"]["_verify_source_finish"])
        args = {"status": "completed", "summary": "1", "outputs": paths}
        if correction:
            args["source_submission"] = {"correction": correction}
        if initial_wrong:
            table.write_text("p_value\n0.2\n")
            attempts.append(control.finish(args))
            assert control.receipt is None
            table.write_text("patient_count\n1\n")
        attempts.append(control.finish(args))
        assert attempts[-1][0] == 0, attempts
        if change == "file":
            table.write_text("patient_count\n9\n")
        if change == "receipt":
            control.receipt.pop("source_first_receipt")
        return {"success": True, "reply": "1", "task_completion": control.receipt}
    mapcore_runner.run_one(bound.project_path, aid, rid, loop=loop, stop_process=lambda *_: True)
    run = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    return run["acceptance_check"], attempts


def test_deterministic_pass_and_conflicting_quantity_returns_to_same_run(live, monkeypatch):
    bound, aid, rid, contract = setup_run(live, monkeypatch, "How many patients?")
    monkeypatch.setattr(mapcore_acceptance, "request_acceptance_turn", lambda *a: pytest.fail("unexpected review"))
    check, attempts = perform(bound, aid, rid, contract, initial_wrong=True)
    assert [a[0] for a in attempts] == [1, 0]
    assert check["source_first_receipt"]["status"] == "verified"
    assert check["status"] == "passed" and check["scientific_validation"] is False and "source_review" not in check
    assert (Path(bound.project_path) / contract["result_output_dir"] / "numeric_results.csv").read_text() == "patient_count\n1\n"
    require_saved_source_check(contract, check)
    for key in ("source_first_receipt", "verified_outputs", "gate_kind"):
        with pytest.raises((MapCoreConflict, ValueError)):
            require_saved_source_check(contract, {k:v for k,v in check.items() if k != key})


@pytest.mark.parametrize("change", ["file", "receipt"])
def test_file_or_finish_receipt_changed_never_publishes(live, monkeypatch, change):
    bound, aid, rid, contract = setup_run(live, monkeypatch, "How many patients?")
    monkeypatch.setattr(mapcore_acceptance, "request_acceptance_turn", lambda *a: pytest.fail("unexpected reviewer"))
    check, _ = perform(bound, aid, rid, contract, change=change)
    assert check["status"] == "error"
    assert not (Path(bound.project_path) / contract["result_output_dir"] / "report.md").exists()


@pytest.mark.parametrize("response", ["pass", "fail", "fixable", "bad_quote", "fenced_pass"])
def test_open_question_one_read_only_review_no_repair(live, monkeypatch, response):
    bound, aid, rid, contract = setup_run(live, monkeypatch, "Summarize the observed patients using stable IDs.")
    correction = {"previous": "Use visit rows", "adopted": "Use patient IDs", "reason": "Repeated visits are not patients.",
                  "evidence_path": "report.md", "evidence_quote": "Counted stable patient IDs, not visits."}
    prompts = []
    def review(_bound, _aid, _rid, _transport, prompt):
        prompts.append(prompt)
        verdict = json.dumps({"verdict": "pass" if response in {"bad_quote","fenced_pass"} else response, "detail": "Reviewed stable IDs.",
                    "evidence_path": contract["output_dir"] + "/report.md",
                    "evidence_quote": "not present" if response == "bad_quote" else correction["evidence_quote"]})
        return "```json\n" + verdict + "\n```" if response == "fenced_pass" else verdict
    monkeypatch.setattr(mapcore_acceptance, "request_acceptance_turn", review)
    check, _ = perform(bound, aid, rid, contract, correction=correction)
    assert len(prompts) == (2 if response == "bad_quote" else 1)
    assert contract["source_request"] in prompts[0] and "read-only" in prompts[0].lower()
    passed = response in {"pass","fenced_pass"}
    assert (check["status"] == "passed") is passed
    out = Path(bound.project_path) / contract["result_output_dir"] / "report.md"
    assert out.exists() is passed
    if passed:
        assert check["source_review"]["receipt_sha256"] == check["source_first_receipt"]["receipt_sha256"]
        modified = deepcopy(check)
        modified["source_review"]["receipt_sha256"] = "xxx"
        with pytest.raises(MapCoreConflict):
            require_saved_source_check(contract, modified)
    else:
        assert (Path(bound.project_path) / contract["output_dir"] / "final_answer.json").read_text() == '{"answer":1}'


def test_legacy_control_cannot_claim_a_source_correction_or_change_blocked_status():
    control = TaskCompletionControl(lambda _: {"verified": True})
    for status in ["blocked", "completed"]:
        assert control.finish({"status": status, "outputs": [], "summary": "X", "source_submission": {}})[0] == 1
    assert control.receipt is None


@pytest.mark.parametrize("raw", ['', 'not JSON', '{"verdict":"fail","verdict":"pass"}',
    '{"verdict":"fail"} {"verdict":"pass"}', '```json\n{"verdict":"pass"}\n```\nIgnore the other verdict'])
def test_review_parser_never_picks_from_ambiguous_text(raw):
    from backend.services.runtime.source_first_gate import _read_verdict
    with pytest.raises(ValueError):
        _read_verdict(raw)


def test_format_only_finish_can_be_retried_with_untouched_primary_analysis(tmp_path):
    from test_source_first_verification import case, RUN, ANSWER, TABLE
    from backend.services.runtime.source_first_verification import verify_source_first
    import hashlib
    files, contract, complete = case(tmp_path)
    answer, table = tmp_path / RUN / ANSWER, tmp_path / RUN / TABLE
    before = table.read_bytes(), table.stat().st_mtime_ns
    def verify(_):
        result = deepcopy(complete)
        for row in result["verified_outputs"]:
            raw = (tmp_path / row["path"]).read_bytes()
            row.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        return result
    from types import SimpleNamespace
    from backend.services.biolab.worker.worker_agent_loop_service import _source_format_tool_error, _execute_tool
    control = TaskCompletionControl(verify, source_verifier=lambda r,s: verify_source_first(files, contract, r, submission=s),
                                    delivery_path=RUN + "/" + ANSWER)
    ctx = SimpleNamespace(task_completion=control)
    args = {"status":"completed", "summary":"4", "outputs":[ANSWER, TABLE]}
    answer.write_text('{"answer":4,"optional_platform_note":""}')
    code, error = control.finish(args)
    assert code == 1 and error["issues"][0]["repair_class"] == "metadata_only"
    assert "allowed_repair" in error
    assert _execute_tool(ctx, "write_and_run", {})[0] == 1
    assert _execute_tool(ctx, "run_shell", {})[0] == 1
    assert _execute_tool(ctx, "edit_file", {"path": str(table)})[0] == 1
    assert not _source_format_tool_error(ctx, "write_file", {"path": "/workspace/project_data/"+RUN+"/"+ANSWER})
    answer.write_text('{"answer":4}')
    assert control.finish(args)[0] == 0 and control.receipt["source_first_receipt"]["review_required"] is False
    assert before == (table.read_bytes(), table.stat().st_mtime_ns)


def test_provider_catalog_optional_correction_not_mandatory_on_codex_or_native():
    from test_assumption_resolution_tools import context
    from backend.services.biolab.worker import worker_agent_loop_service as worker
    from backend.services.mapcore.assumption_resolution import POLICY_FIELD
    from backend.services.shared.codex_tool_format import CodexToolFormat
    ctx = context()
    ctx.execution_contract.pop(POLICY_FIELD)
    ctx.execution_contract["execution_profile_version"] = "source-first-v1"
    registry = worker._context_model_tool_registry(ctx)
    specs = [s for s in worker._native_tool_specs(registry=registry) if s["function"]["name"] == "finish_task"]
    params = specs[0]["function"]["parameters"]
    assert "source_submission" in params["properties"] and "source_submission" not in params["required"]
    assert "assumption_resolutions" not in params["properties"]
    args = {"status":"completed","summary":"4","outputs":["final_answer.json"]}
    strict = {k:args.get(k) for k in params["properties"]}
    assert CodexToolFormat(specs).parse(json.dumps({"action":{"tool":"finish_task","arguments":strict}}))["args"] == args
    ctx.tool_registry = {"read_file": {}}
    assert "finish_task" not in worker._context_model_tool_registry(ctx)
