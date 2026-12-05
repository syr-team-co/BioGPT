"""Real JSON/native dispatch identities, without a model, Docker or live project."""
import json
import re
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker import worker_agent_loop_service as loop
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.mapcore.assumption_resolution import POLICY_FIELD, POLICY_VERSION, assumption_index
from backend.services.runtime.mapcore_execution_bridge import RuntimeClaim


def context():
    contract = {"contract_schema_version": 2, POLICY_FIELD: POLICY_VERSION,
        "action_id": "act_test", "specialist_instance_id": "robin",
        "execution_semantics": {"assumptions": [{"text": "Sample labels identify donors"}]}}
    ctx = SimpleNamespace(execution_contract=contract, protect_project=True, project_write_roots=["outputs/test/.work"],
        execution_claim=RuntimeClaim("act_test", "run_test", "runner", "x" * 48),
        execution_run_id="run_test", execution_project_id="p1", specialist_instance_id="robin")
    ctx.task_completion = TaskCompletionControl(lambda paths: {"verified": True, "output_paths": paths},
        resolution_recorder=lambda rows, verified: loop._record_finish_resolutions(ctx, rows, verified))
    return ctx


@pytest.mark.parametrize("transport", ["json", "native"])
def test_finish_receives_live_identity_and_can_cite_visible_real_receipt(monkeypatch, tmp_path, transport):
    ctx = context()
    observed, audits, requests = [], [], []
    quote = "donor_id identifies biological replicates"

    def audit(**kwargs):
        assert kwargs["resolutions"][0]["evidence"] == [{"ref": observed[0]["call_id"], "quote": quote}]
        assert ctx.current_tool_call_id and ctx.current_tool_call_id != observed[0]["call_id"]
        assert kwargs["request_id"].startswith("assumption-resolution:")
        audits.append(kwargs)
        return {"ok": True, "decision_ids": ["ares_one"]}

    ctx.record_assumption_resolutions = audit
    original = loop._execute_tool

    def execute(bound, name, args):
        return (0, quote) if name == "read_file" else original(bound, name, args)

    class Complete:
        def __call__(self, messages, *, use_tools):
            requests.append(messages[:])
            if len(requests) == 1:
                name, args = "read_file", {"path": "raw/dictionary.txt"}
            else:
                if transport == "json":
                    assert re.search(r"call_id=" + re.escape(observed[0]["call_id"]), messages[-1]["content"])
                else:
                    assert messages[-1]["tool_call_id"] == observed[0]["call_id"]
                name, args = "finish_task", {"status": "completed", "summary": "Donor summaries ready",
                    "outputs": ["report.md"], "assumption_resolutions": [{
                        "assumption_id": assumption_index(ctx.execution_contract)[0]["assumption_id"],
                        "interpretation": "Group by donor_id", "reason": "Dictionary distinguishes sample and donor",
                        "constraint_check": "All samples remain included",
                        "evidence": [{"ref": observed[0]["call_id"], "quote": quote}]}]}
            if transport == "json":
                return json.dumps({"tool": name, "args": args}), None
            return "", [SimpleNamespace(id="call_" + name,
                function=SimpleNamespace(name=name, arguments=json.dumps(args)))]

    monkeypatch.setattr(loop, "_build_messages", lambda *a, **kw: [])
    from backend.services.specialist import prompt_context_service
    monkeypatch.setattr(prompt_context_service, "load_instance_prompt_context", lambda **kw: None)
    monkeypatch.setattr(loop, "_execute_tool", execute)
    monkeypatch.setattr(loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    reply, trace, stopped, _ = loop._run_loop(completer=Complete(), transport=transport,
        worker_id=1, worker=None, user_message="Summarize donors", roster_entry_id="run_test",
        mode="project-execution", project_path=str(tmp_path), ctx=ctx, max_steps=2,
        on_progress=lambda _: None,
        on_tool_event=lambda phase, call: observed.append(call) if phase == "completed" else None,
        should_stop=lambda: False)
    assert not stopped and reply == "Donor summaries ready"
    assert len(requests) == 2 and len(trace) == 2 and len(audits) == 1
    assert ctx.current_tool_call_id is None


def test_old_contract_catalog_is_unchanged_and_studio_does_not_gain_finish():
    ctx = context()
    specs = loop._context_model_tool_registry(ctx)
    assert "assumption_resolutions" in specs["finish_task"]["parameters"]["properties"]
    del ctx.execution_contract[POLICY_FIELD]
    specs = loop._context_model_tool_registry(ctx) or loop._model_tool_registry(include_task_completion=True)
    assert "assumption_resolutions" not in specs["finish_task"]["parameters"]["properties"]
    ctx.tool_registry = {"read_file": {"description": "isolated"}}
    assert "finish_task" not in loop._context_model_tool_registry(ctx)


def test_plan_without_original_request_does_not_offer_unavailable_resolution_gate(monkeypatch):
    from backend.services.mapcore.execution_semantics import compile_context
    from backend.services.mapcore.events import Actor
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_ASSUMPTION_RESOLUTION", "1")
    compiled = compile_context({"execution_semantics": {"assumptions": [{"text": "A hypothesis"}]}},
        source="", actor=Actor("human", "user"))
    assert POLICY_FIELD not in compiled


def test_test_runs_use_temporary_telemetry_not_the_application_log_directory(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    from backend.services.shared import performance_trace as trace
    monkeypatch.setenv("BIOGPT_PERFORMANCE_TRACE", "1")
    root = Path(os.environ["BIOGPT_PERFORMANCE_DIR"])
    assert root == tmp_path / "performance" and root != trace.ROOT
    with trace.trace_scope("task_agent", "synthetic-resolution-test"):
        trace.record_event("isolated")
    assert list(root.glob("*.jsonl"))


@pytest.mark.parametrize("value", [None, {}, "", 0, False])
def test_falsey_invalid_resolution_is_not_silently_ignored(value):
    gate = TaskCompletionControl(lambda _: pytest.fail("Validate shape before touching files"),
        resolution_recorder=lambda *args: pytest.fail("Do not audit invalid metadata"))
    code, receipt = gate.finish({"status": "completed", "summary": "x", "outputs": ["x"],
                                "assumption_resolutions": value})
    assert code == 1 and not receipt["accepted"]


@pytest.mark.parametrize("verified", [None, False, "true", True])
def test_existing_acceptance_turn_requires_explicit_resolution_verification(tmp_path, monkeypatch, verified):
    from backend.services.biolab.worker.acceptance_gate_service import run_acceptance_gate
    monkeypatch.setenv("SYRBIO_ACCEPTANCE_GATE", "1")
    prompts = []
    def turn(prompt):
        prompts.append(prompt)
        return json.dumps({"verdict": "pass", "assumption_resolutions_verified": verified})
    check = run_acceptance_gate(source_request="Retain every sample", instruction="Summarize",
        project_path=str(tmp_path), output_dir="outputs/test", output_files=[], final_answer="Measured",
        request_agent_turn=turn, contract_schema_version=2, contract_context="EVIDENCE_RESOLUTION",
        resolution_review_required=True)
    assert len(prompts) == 1
    assert check["status"] == ("passed" if verified is True else "failed")


def test_format_repair_cannot_drop_resolution_verification(tmp_path, monkeypatch):
    from backend.services.biolab.worker.acceptance_gate_service import run_acceptance_gate
    monkeypatch.setenv("SYRBIO_ACCEPTANCE_GATE", "1")
    replies = iter([{"verdict": "fixable", "assumption_resolutions_verified": True,
                     "repair_instruction": "Fix file format only"},
                    {"files": [{"path": "outputs/test/report.md", "content": "same result"}]},
                    {"verdict": "pass"}])
    prompts = []
    def turn(prompt):
        prompts.append(prompt)
        return json.dumps(next(replies))
    check = run_acceptance_gate(source_request="Retain every sample", instruction="Summarize",
        project_path=str(tmp_path), output_dir="outputs/test", output_files=[], final_answer="Measured",
        request_agent_turn=turn, apply_repair_files=lambda _: ["outputs/test/report.md"],
        contract_schema_version=2, contract_context="EVIDENCE_RESOLUTION", resolution_review_required=True)
    assert check["status"] == "failed" and len(prompts) == 3
    assert all("EVIDENCE_RESOLUTION" in p for p in prompts)
