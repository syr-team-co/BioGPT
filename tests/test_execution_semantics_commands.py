"""SQLite integration of new meaning; no project/model/container side effects."""
from copy import deepcopy

import pytest

from test_mapcore_store import store
from test_mapcore_task_commands import commands, plan, create, SPECIALIST, HUMAN
from test_mapcore_execution import confirm, claim, start, checkpoint, finish, control, tool, OWNER, TOKEN
from test_execution_semantics import candidate, tool_bundle

from backend.services.files import task_bundle_service as bundles
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.store import MapCoreConflict, fingerprint
from backend.services.session.plan_submission_service import PLAN_SCHEMA


@pytest.fixture
def runtime(commands):
    return ExecutionCommands(commands.store, "p1")


def v2_task(commands, monkeypatch, *, evidence=False, source="Please keep all samples"):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    options = {"execution_semantics": candidate(), "inputs": []}
    kwargs = {}
    if evidence:
        refs, bundle = tool_bundle()
        options["evidence_sources"] = refs
        kwargs["handoff_bundle"] = bundle
    return commands.create(plan=plan(**options), actor=SPECIALIST, worker_id=1,
        worker_type="analysis", request_id="new-v2", source_request=source, **kwargs)


def get_contract(commands, run):
    return commands.store.get_entity("p1", "execution_contract", run["action_id"] + ":" + run["execution_run_id"])


def launch(commands, runtime, monkeypatch, **options):
    task = v2_task(commands, monkeypatch, **options)
    run = confirm(runtime, task)
    claim(runtime, run)
    start(runtime, run)
    return run


def decision(runtime, run, request="decision", **changes):
    return runtime.record_execution_decision(run["action_id"], run["execution_run_id"], owner=OWNER, token=TOKEN,
        category=changes.pop("category", "implementation"), reason="Same estimator; use a vectorised calculation",
        evidence_refs=changes.pop("evidence_refs", ["call1"]), change="Vectorise an equivalent implementation",
        request_id=request, **changes)


def test_legacy_confirmation_unchanged_with_flags_on(commands, runtime, monkeypatch):
    task = create(commands, inputs=[])
    first = runtime.preview(task["action_id"])
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    second = runtime.preview(task["action_id"])
    assert second == first
    assert first["approval_hash"] == fingerprint(first["snapshot"])
    state, action = commands.current(task["action_id"])
    assert state["plan_hash"] == bundles.plan_hash(state["plan"])
    assert "execution_context" not in state and "execution_semantics" not in action
    row = commands.store.get_entity("p1", "task_plan", action["plan_ref"]["entity_id"])
    assert set(row["payload"]) == {"action_id", "plan", "plan_hash", "input_refs", "unresolved_inputs"}


def test_disabled_new_v2_rolls_back_without_task_or_outputs(commands, monkeypatch):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "0")
    before = commands.store.project("p1")["head_seq"]
    with pytest.raises(ValueError, match="disabled"):
        commands.create(plan=plan(inputs=[], execution_semantics=candidate()), actor=SPECIALIST,
            worker_id=1, worker_type="analysis", request_id="disabled", source_request="keep all samples")
    assert commands.store.project("p1")["head_seq"] == before
    assert commands.store.list_entities("p1", entity_type="task")["items"] == []


def test_create_freezes_full_source_private_handoff_and_server_owned_versions(commands, runtime, monkeypatch):
    # This case asserts legacy-engine admission, independent of a developer's
    # locally enabled rollout. Shared-engine admission has separate coverage.
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    source = "notes " * 2000 + "Please keep all samples"
    task = v2_task(commands, monkeypatch, evidence=True, source=source)
    state, action = commands.current(task["action_id"])
    assert state["execution_context"]["source_request"] == source
    assert action["source_request"] == source
    assert "handoff_bundle" not in action and "execution_context" not in action
    assert action["handoff_summary"]["fact_count"] == 1
    preview = runtime.preview(task["action_id"])
    assert preview["snapshot"]["contract_schema_version"] == 2
    assert preview["snapshot"]["execution_engine_version"] == "legacy"
    assert "handoff_bundle" not in preview["snapshot"]
    assert preview["approval_hash"] != fingerprint(preview["snapshot"])
    run = confirm(runtime, task)
    frozen = get_contract(commands, run)["payload"]
    assert frozen["source_request"] == source
    assert frozen["source_request_ref"]["complete"] is True
    assert frozen["requirement_evidence"][0]["origin"] == "user_quote"
    assert frozen["handoff_bundle"]["facts"][0]["provenance_status"] == "provenance_verified"
    claim(runtime, run)
    assert runtime.contract(run["action_id"], run["execution_run_id"], owner=OWNER, token=TOKEN) == frozen


def test_old_client_edit_preserves_v2_and_verified_requirements(commands, runtime, monkeypatch):
    task = v2_task(commands, monkeypatch, evidence=True)
    before = commands.current(task["action_id"])[0]
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "0")
    saved = commands.save_plan(task["action_id"], actor=SPECIALIST, expected_version=1,
        proposal={"plan": {"title": "New colours", "specialist_plan": ["Redraw with new colours"], "inputs": []}},
        source_request="Use blue colours", request_id="style-edit")
    after, action = commands.current(task["action_id"])
    assert saved["plan_updated"] and saved["plan_version"] == 2
    assert after["plan"]["execution_semantics"] == before["plan"]["execution_semantics"]
    assert after["plan"]["evidence_sources"] == before["plan"]["evidence_sources"]
    assert after["execution_context"]["requirements"] == before["execution_context"]["requirements"]
    assert after["execution_context"]["handoff_bundle"] == before["execution_context"]["handoff_bundle"]
    assert runtime.preview(task["action_id"])["snapshot"]["source_request"] == "Use blue colours"
    assert action["handoff_summary"] == commands.current(task["action_id"])[1]["handoff_summary"]


def test_semantics_only_human_edit_changes_plan_version_hash_and_stales_approval(commands, runtime, monkeypatch):
    task = v2_task(commands, monkeypatch)
    before = commands.current(task["action_id"])[0]
    preview = runtime.preview(task["action_id"])
    updated = {k: deepcopy(v) for k, v in before["plan"].items() if k in PLAN_SCHEMA["properties"]}
    updated["execution_semantics"]["requirements"] = [{"text": "Explicit new human requirement"}]
    saved = commands.save_plan(task["action_id"], actor=HUMAN, expected_version=1,
        proposal={"change_summary": "Set requirement", "execution_strategy": "reuse", "plan": updated},
        request_id="human-edit")
    after, _ = commands.current(task["action_id"])
    assert saved["plan_version"] == 2 and after["plan_hash"] != before["plan_hash"]
    assert after["execution_context"]["requirements"][0]["origin"] == "human_form"
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(task["action_id"], actor=HUMAN, expected_version=2,
                        approval_hash=preview["approval_hash"], request_id="stale")


def test_resume_keeps_bound_engine_even_after_feature_flags_disabled(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    run = launch(commands, runtime, monkeypatch)
    original = get_contract(commands, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "0")
    runtime.prepare_attempt(run["action_id"], actor=HUMAN, expected_version=1, mode="resume", request_id="resume")
    continuation = confirm(runtime, run, "confirm-resume")
    current = get_contract(commands, continuation)["payload"]
    for field in ("contract_schema_version", "execution_engine_version", "tool_policy_version", "context_projection_version"):
        assert current[field] == original["payload"][field]
    assert current["execution_engine_version"] == "shared-v1"
    assert get_contract(commands, run) == original


def test_legacy_resume_does_not_adopt_global_v2_flags(commands, runtime, monkeypatch):
    run = confirm(runtime, create(commands, inputs=[]))
    claim(runtime, run)
    start(runtime, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    runtime.prepare_attempt(run["action_id"], actor=HUMAN, expected_version=1, mode="resume", request_id="resume")
    continuation = confirm(runtime, run, "confirm-resume")
    frozen = get_contract(commands, continuation)["payload"]
    assert "contract_schema_version" not in frozen and "execution_engine_version" not in frozen


def test_invalid_v2_edit_does_not_release_a_paused_run(commands, runtime, monkeypatch):
    run = launch(commands, runtime, monkeypatch)
    paused = control(runtime, run, "pause")
    runtime.acknowledge_pause(run["action_id"], run["execution_run_id"], owner=OWNER, token=TOKEN,
        pause_token=paused["pause_token"], request_id="ack-pause")
    updated = {k: deepcopy(v) for k, v in commands.current(run["action_id"])[0]["plan"].items()
               if k in PLAN_SCHEMA["properties"]}
    updated["execution_semantics"]["requirements"] = [{"text": "Change scientific population", "source_quote": "not in user request"}]
    with pytest.raises(ValueError, match="exact quote"):
        commands.save_plan(run["action_id"], actor=SPECIALIST, expected_version=1,
            proposal={"change_summary": "Change population", "execution_strategy": "reuse", "plan": updated},
            source_request="Use blue colours", request_id="invalid-edit")
    assert commands.current(run["action_id"])[1]["status"] == "paused"
    assert commands.current(run["action_id"])[1]["runtime_active"] is True


def test_audited_low_risk_decision_does_not_mutate_contract_or_authorize_files(commands, runtime, monkeypatch):
    run = launch(commands, runtime, monkeypatch)
    tool(runtime, run, "started")
    tool(runtime, run, "completed", result="Checked implementation", exit_code=0)
    original = get_contract(commands, run)
    first = decision(runtime, run)
    assert decision(runtime, run) == first
    assert first["authority"] == "audit_only" and first["file_authorization_unchanged"] is True
    assert get_contract(commands, run) == original
    records = commands.store.get_entity("p1", "execution_run", run["action_id"] + ":" + run["execution_run_id"])["payload"]["execution_decisions"]
    assert len(records) == 1
    assert records[0]["evidence_refs"] == ["call1"]
    with pytest.raises(ValueError, match="newly confirmed"):
        decision(runtime, run, "material", category="statistical_model")
    with pytest.raises(ValueError, match="successful receipt"):
        decision(runtime, run, "unbound", evidence_refs=["someone-elses-call"])


def test_decision_claim_and_pause_cancel_guards(commands, runtime, monkeypatch):
    run = launch(commands, runtime, monkeypatch, evidence=True)
    fact = get_contract(commands, run)["payload"]["handoff_bundle"]["facts"][0]["fact_id"]
    with pytest.raises(MapCoreConflict, match="claim"):
        runtime.record_execution_decision(run["action_id"], run["execution_run_id"], owner=OWNER, token="z" * 48,
            category="presentation", reason="Cosmetic", evidence_refs=[fact], change="Change colours", request_id="bad-claim")
    decision(runtime, run, evidence_refs=[fact])
    control(runtime, run, "pause")
    with pytest.raises(MapCoreConflict, match="Paused"):
        decision(runtime, run, "pausing", evidence_refs=[fact])
    control(runtime, run, "cancel-run", version=1, request="cancel")
    with pytest.raises(MapCoreConflict):
        decision(runtime, run, "cancelled", evidence_refs=[fact])
