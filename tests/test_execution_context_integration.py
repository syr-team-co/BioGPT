"""New admission/context glue against isolated MapCore; no real models/data."""
from copy import deepcopy
from pathlib import Path

import pytest

from test_mapcore_planning_adapters import live, store
from test_mapcore_execution import confirm
from test_mapcore_task_commands import SPECIALIST, plan
from test_chat_task_references import compact_plan, context

from backend.routes import worker_routes as routes
from backend.services.mapcore.binding import resolve
from backend.services.runtime import mapcore_runner as runner
from backend.services.runtime.execution_context import evidence_context, plan_context
from backend.services.session.execution_handoff_service import compile_bundle
from backend.services.session.project_task_tool_service import project_tasks


def semantics(quote="Keep input populations unchanged"):
    return {"requirements": [{"text": quote, "source_quote": quote}],
        "advisory_steps": ["Inspect the data then implement the report"],
        "assumptions": [{"text": "Input sample labels need checking", "check": "Read metadata"}],
        "allowed_adjustments": ["implementation", "environment_setup", "presentation"]}


def bundle(dependency=None):
    state = {"progress_id": "ctp_abc", "chat_run_id": "chr_1", "receipts": [{
        "tool": "read_file", "status": "returned", "args": {"path": "raw/input.csv"},
        "result": {"ok": True, "content": "sample,value\\na,1"}}]}
    candidate = {"claim": "The input has sample and value columns", "kind": "data_structure",
                 "source_ref": {"kind": "tool", "progress_id": "ctp_abc", "index": 0, "chat_run_id": "chr_1"}}
    sealed = compile_bundle([candidate], project_id="p1", specialist_id="robin", chat_scope="roster:r1",
        receipt_loader=lambda scope, key: state,
        dependency_resolver=(lambda ref, receipt: {"files": [dependency]}) if dependency else None)
    return candidate, sealed


def submit(root, value, *, raw="Keep input populations unchanged", turn="chr_new"):
    return routes._submit_worker_plan(arguments={"plan": value}, folder=root,
        worker_id=1, worker_type="analysis", worker_name="Robin", roster_entry_id="r1",
        specialist_instance_id="robin", gateway_context=context([]), chat_run_id=turn, source_request=raw)


def test_chat_submission_keeps_v2_original_request_and_stays_unexecuted(live, monkeypatch):
    root, tasks = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    raw = "  Keep input populations unchanged\n" + "# original long instruction\n" * 500 + "END OF ORIGINAL  "
    receipt = submit(root, {**compact_plan(), "execution_semantics": semantics()}, raw=raw)
    assert receipt["ok"], receipt
    state, action = tasks.current(receipt["action_id"])
    assert action["source_request"] == raw
    assert action["status"] == "awaiting_confirmation" and action["execution_run_id"] is None
    assert state["plan"]["execution_semantics"]["requirements"][0]["source_quote"] in raw
    assert tasks.store.list_entities("p1", entity_type="execution_run")["items"] == []


def test_chat_oversized_v2_request_is_rejected_not_truncated_or_500(live, monkeypatch):
    root, tasks = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    result = submit(root, {**compact_plan(), "execution_semantics": semantics()}, raw="x" * 200001)
    assert not result["ok"] and result["status"] == "rejected" and "200000" in result["reason"]
    assert tasks.store.list_entities("p1", entity_type="task")["items"] == []


def test_new_handoff_compiled_outside_task_transaction_and_visible_as_summary(live, monkeypatch):
    root, tasks = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    candidate, sealed = bundle()
    calls = []
    from backend.services.session import task_handoff_bridge
    def prepare(project, value, **kw):
        calls.append((project, deepcopy(value), kw))
        return sealed
    monkeypatch.setattr(task_handoff_bridge, "prepare_handoff", prepare)
    saved = submit(root, {**compact_plan(), "execution_semantics": semantics(), "evidence_sources": [candidate]})
    assert saved["ok"], saved
    assert calls[0][2]["chat_scope"] == "roster:r1"
    assert calls[0][2]["chat_session_id"] == "chat1"
    action = tasks.current(saved["action_id"])[1]
    assert action["handoff_summary"] == {"fact_count": 1, "digest": sealed["digest"]}
    assert "evidence_json" not in str(action)


def test_existing_task_plan_change_uses_same_scoped_handoff_bridge(live, monkeypatch):
    root, tasks = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    saved = submit(root, {**compact_plan(), "execution_semantics": semantics()})
    assert saved["ok"], saved
    candidate, sealed = bundle()
    from backend.services.session import task_handoff_bridge
    seen = []
    def prepare(project, value, **kw):
        seen.append(kw)
        return sealed
    monkeypatch.setattr(task_handoff_bridge, "prepare_handoff", prepare)
    current = tasks.chat_context(saved["action_id"])
    updated = project_tasks(root, scope_key="roster:r1", specialist_instance_id="robin",
        chat_run_id="chr_change", chat_session_id="chat1", source_request="Keep input populations unchanged",
        operation="plan_change", target_action_id=saved["action_id"], expected_target_version=current["expected_action_version"],
        proposal={"change_summary": "Add observed schema to the evidence handoff", "execution_strategy": "reuse",
                  "plan": {**compact_plan(), "execution_semantics": semantics(), "evidence_sources": [candidate]}})
    assert updated["ok"], updated
    assert seen[0]["chat_scope"] == "roster:r1" and seen[0]["chat_run_id"] == "chr_change"
    assert tasks.current(saved["action_id"])[1]["handoff_summary"]["digest"] == sealed["digest"]


def test_runtime_prompt_classifies_advice_and_never_injects_raw_tool_history():
    _, sealed = bundle()
    contract = {"contract_schema_version": 2, "plan": {**plan(), "evidence_sources": [{"claim": "x"}]},
                "execution_semantics": semantics(), "handoff_bundle": sealed}
    text = plan_context(contract)
    assert "assumptions remain unverified" in text and "Material changes need a new" in text
    assert "evidence_json" not in text and "evidence_sources" not in text
    assert contract["handoff_bundle"] == sealed


def test_legacy_context_does_not_resolve_files_or_add_new_fields():
    from backend.services.mapcore.store import canonical
    from backend.services.shared.plan_context import execution_plan_view
    contract = {"plan": plan()}
    assert plan_context(contract) == canonical(execution_plan_view(contract["plan"]))
    assert evidence_context(None, contract) == ("", None)


def test_evidence_default_is_unknown_and_checks_only_selected_dependencies(live):
    root, _ = live
    bound = resolve(root)
    _, sealed = bundle()
    frozen = deepcopy(sealed)
    contract = {"contract_schema_version": 2, "specialist_instance_id": "robin", "handoff_bundle": sealed}
    text, freshness = evidence_context(bound, contract)
    assert freshness["facts"][0]["freshness"] == "unknown"
    assert "read_execution_evidence" in text and "evidence_json" not in text
    assert sealed == frozen


def test_evidence_hash_check_detects_changed_file_without_modifying_bundle(live):
    import hashlib
    root, _ = live
    path = Path(root) / "raw/input.csv"
    original = path.read_bytes()
    dep = {"path": "raw/input.csv", "sha256": hashlib.sha256(original).hexdigest()}
    _, sealed = bundle(dep)
    bound = resolve(root)
    contract = {"contract_schema_version": 2, "specialist_instance_id": "robin", "handoff_bundle": sealed}
    assert evidence_context(bound, contract)[1]["facts"][0]["freshness"] == "current"
    path.write_bytes(original + b"b,2\n")
    assert evidence_context(bound, contract)[1]["facts"][0]["freshness"] == "stale"
    assert sealed["facts"][0]["freshness"] == "unchecked"


def test_runner_propagates_pinned_engine_and_contract_to_private_scope(live, monkeypatch):
    root, tasks = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    saved = submit(root, {**compact_plan(), "execution_semantics": semantics()})
    assert saved["ok"], saved
    bound = resolve(root)
    receipt = confirm(bound.executions(), saved)
    rid, aid = receipt["execution_run_id"], saved["action_id"]
    original = deepcopy(bound.store.get_entity("p1", "execution_contract", aid + ":" + rid))
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    seen = []
    def loop(**kw):
        gateway = kw["gateway_context"]
        assert gateway["_execution_engine_version"] == "shared-v1"
        assert gateway["_execution_contract"]["contract_schema_version"] == 2
        assert "Requirements are binding" in kw["user_message"]
        assert kw["roster_entry_id"] == "mapcore--" + rid
        seen.append(kw)
        return {"success": False, "reply": "Synthetic run; intentionally no deliverables"}
    runner.run_one(root, aid, rid, loop=loop, stop_process=lambda *args: True)
    assert len(seen) == 1
    assert bound.store.get_entity("p1", "execution_contract", aid + ":" + rid) == original


@pytest.mark.parametrize("enabled", [False, True])
def test_observation_time_fingerprint_only_for_complete_small_file(live, monkeypatch, enabled):
    import hashlib
    from backend.services.session.mapcore_chat_adapter import read_files
    root, _ = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1" if enabled else "0")
    bound = resolve(root)
    row = read_files(bound, operation="read", path="raw/input.csv")
    assert row["ok"]
    if enabled:
        assert row["_evidence_dependencies"] == {"files": [{"path": "raw/input.csv",
            "sha256": hashlib.sha256((Path(root) / "raw/input.csv").read_bytes()).hexdigest()}]}
    else:
        assert "_evidence_dependencies" not in row
    assert "_evidence_dependencies" not in read_files(bound, operation="read", path="raw/input.csv", offset=1)
    path = Path(root) / "raw/large.csv"
    path.write_text("x" * 12001)
    assert "_evidence_dependencies" not in read_files(bound, operation="read", path="raw/large.csv")
    assert "_evidence_dependencies" not in read_files(bound, operation="list", path="raw")


@pytest.mark.parametrize("enabled", [False, True])
def test_model_plan_catalog_versions_are_opt_in_but_decoder_retains_v2(live, monkeypatch, enabled):
    from backend.services.session.plan_submission_service import validate_submission
    root, _ = live
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1" if enabled else "0")
    tools = routes._worker_chat_control_tools(project_path=root)
    by_name = {t["function"]["name"]: t["function"] for t in tools}
    new_plan = by_name["submit_plan"]["parameters"]["properties"]["plan"]["properties"]
    update_plan = by_name["project_tasks"]["parameters"]["properties"]["proposal"]["properties"]["plan"]["properties"]
    assert ("execution_semantics" in new_plan) == enabled
    assert ("execution_semantics" in update_plan) == enabled
    decoded = validate_submission({"plan": {**compact_plan(), "execution_semantics": semantics()}})
    assert decoded["execution_semantics"] == semantics()
    # Non-MapCore projects never advertise features they cannot admit.
    for tool in routes._worker_chat_control_tools():
        if tool["function"]["name"] == "submit_plan":
            assert "execution_semantics" not in tool["function"]["parameters"]["properties"]["plan"]["properties"]


@pytest.mark.parametrize("version", [None, 2])
def test_acceptance_uses_full_v2_request_but_preserves_legacy_limit(tmp_path, monkeypatch, version):
    from backend.services.biolab.worker.acceptance_gate_service import ACCEPTANCE_GATE_ENV, run_acceptance_gate
    monkeypatch.setenv(ACCEPTANCE_GATE_ENV, "1")
    original = "Original instructions\n" + "x" * 9000 + "\nREQUIREMENT_AT_END"
    prompts = []
    def complete(prompt):
        prompts.append(prompt)
        return '{"verdict":"pass","detail":"checked"}'
    result = run_acceptance_gate(source_request=original, instruction="policy", project_path=str(tmp_path),
        output_dir="outputs/isolated", output_files=[], final_answer="done", request_agent_turn=complete,
        contract_schema_version=version)
    assert result["status"] == "passed" and len(prompts) == 1
    assert ("REQUIREMENT_AT_END" in prompts[0]) == (version == 2)


def test_v2_layers_reach_acceptance_repair_and_recheck_beyond_advisory_budget(tmp_path, monkeypatch):
    from backend.services.biolab.worker.acceptance_gate_service import ACCEPTANCE_GATE_ENV, run_acceptance_gate
    from backend.services.mapcore.execution_semantics import policy_context
    monkeypatch.setenv(ACCEPTANCE_GATE_ENV, "1")
    layers = semantics("NEVER CHANGE THIS ENDPOINT")
    layers["advisory_steps"] = ["Prepare report " + "x" * 1200] * 5
    contract = {"contract_schema_version": 2, "execution_semantics": layers}
    context_text = policy_context(contract)
    prompts = []
    replies = iter(['{"verdict":"fixable","repair_instruction":"Correct a report label"}',
                    '{"files":[{"path":"outputs/isolated/report.md","content":"corrected"}]}',
                    '{"verdict":"pass","detail":"checked"}'])
    def complete(prompt):
        prompts.append(prompt)
        return next(replies)
    result = run_acceptance_gate(source_request="x" * 9000 + "ORIGINAL ENDPOINT CONSTRAINT",
        instruction="advice " * 1000, project_path=str(tmp_path), output_dir="outputs/isolated",
        output_files=[], final_answer="report", request_agent_turn=complete,
        apply_repair_files=lambda proposals: ["outputs/isolated/report.md"],
        contract_schema_version=2, contract_context=context_text)
    assert result["status"] == "repaired" and len(prompts) == 3
    assert all(context_text in prompt for prompt in prompts)
    assert all("ORIGINAL ENDPOINT CONSTRAINT" in prompt for prompt in prompts)
