"""Both planning entrances, one human confirmation boundary. Isolated stores only."""
import json
from copy import deepcopy

import pytest

from test_execution_profile import (
    checks, confirm_profile, contract, create_v2, isolated_profile_flags, lean_intake_api, prepare_resume, runtime,
)
from test_mapcore_store import store
from test_mapcore_task_commands import commands, create, HUMAN, plan, SPECIALIST
from backend.services.mapcore.assumption_resolution import POLICY_FIELD
from backend.services.mapcore.execution_commands import ExecutionStartError
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime.execution_profile import (
    ANALYSIS_FIELD, PROFILE_FIELD, REQUEST_BINDING_FIELD, SOURCE_FIRST_PROFILE, validate_contract_profile,
)
from backend.services.session.plan_submission_service import validate_submission


def test_profile_admission_hash_and_no_authority_for_model(commands, runtime, monkeypatch):
    aid = create_v2(commands)["action_id"]
    before = runtime.preview(aid)
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "0")
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE)
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    assert runtime.preview(aid) == before
    opts = {"execution_profile": SOURCE_FIRST_PROFILE, "delivery_checks": checks()}
    preview = runtime.preview(aid, **opts)
    assert preview["approval_hash"] != before["approval_hash"]
    assert preview["snapshot"]["acceptance_required"] is True and POLICY_FIELD not in preview["snapshot"]
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=preview["approval_hash"],
                        execution_profile=SOURCE_FIRST_PROFILE, request_id="omitted-checks")
    with pytest.raises(ValueError, match="human"):
        runtime.confirm(aid, actor=SPECIALIST, expected_version=1, approval_hash=preview["approval_hash"],
                        request_id="worker-opt-in", **opts)
    for field in [PROFILE_FIELD, "execution_profile", "delivery_checks", "source_request", "requirement_evidence"]:
        with pytest.raises(ValueError):
            validate_submission({"plan": plan(**{field: SOURCE_FIRST_PROFILE})})
    with pytest.raises(ExecutionStartError, match="does not accept"):
        runtime.preview(aid, **opts, analysis_selection_policy={"version": "analysis-selection-v1", "path": "analysis.json"})
    legacy = create(commands)["action_id"]
    with pytest.raises(ExecutionStartError, match="v2"):
        runtime.preview(legacy, **opts)
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "0")
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=preview["approval_hash"],
                        request_id="flag-disabled", **opts)


def test_resume_inherits_source_first_and_no_rc1_analysis_policy(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    aid = create_v2(commands)["action_id"]
    run = confirm_profile(runtime, aid, execution_profile=SOURCE_FIRST_PROFILE, delivery_checks=checks())
    frozen = deepcopy(contract(commands, run))
    assert frozen["source_request"] and POLICY_FIELD not in frozen
    for k, v in [(ANALYSIS_FIELD, {}), (REQUEST_BINDING_FIELD, {}), (POLICY_FIELD, "anything")]:
        with pytest.raises(ValueError, match="Source-first"):
            validate_contract_profile({**frozen, k: v})
    for key, value in [("source_request", " "), ("acceptance_required", False)]:
        with pytest.raises(ValueError, match="original request and mandatory acceptance"):
            validate_contract_profile({**frozen, key: value})
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "0")
    assert runtime.preview(aid) == runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE, delivery_checks=checks())
    with pytest.raises(ExecutionStartError, match="inherit.*profile"):
        runtime.preview(aid, execution_profile="standard")
    next_run = confirm_profile(runtime, aid, request="resume")
    resumed = contract(commands, next_run)
    assert next_run["execution_run_id"] != run["execution_run_id"] and resumed["base_execution_run_id"] == run["execution_run_id"]
    for key in [PROFILE_FIELD, "delivery_checks", "source_request", "source_request_ref", "requirement_evidence"]:
        assert resumed[key] == frozen[key]
    assert frozen == contract(commands, run)


def test_minimal_intake_save_then_optional_human_selection(lean_intake_api, commands, monkeypatch):
    api, data = lean_intake_api
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    data = {**data, "execution_profile": SOURCE_FIRST_PROFILE}
    assert api.post("/api/mapcore/lean-plan", json=data).status_code == 403
    response = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert response.status_code == 200, response.json
    saved = response.json["data"]
    assert saved["execution_started"] is False
    query = {"project_path": data["project_path"], "action_id": saved["action_id"]}
    default = api.get("/api/mapcore/start-preview", query_string=query).json["data"]["snapshot"]
    assert PROFILE_FIELD not in default
    preview = api.get("/api/mapcore/start-preview", query_string={
        **query, "execution_profile": SOURCE_FIRST_PROFILE, "delivery_checks": json.dumps(checks())}).json["data"]
    assert preview["snapshot"][PROFILE_FIELD] == SOURCE_FIRST_PROFILE
    assert preview["snapshot"]["source_request"] == data["source_request"]
    assert commands.store.list_entities("p1", entity_type="execution_run")["items"] == []


def _save(commands, aid, semantics, *, actor, version, key, raw=None, apply=True):
    return commands.submit_proposal(aid, actor=actor, expected_version=version, request_id=key,
        apply_immediately=apply, source_request=raw, proposal={"change_summary": "Edit this plan",
        "execution_strategy": "reuse", "plan": plan(execution_semantics=semantics)})


def test_upgraded_legacy_source_is_not_mistaken_for_verified_full_original(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    raw = "x" * 8000 + " count the samples, not the p-values"
    aid = commands.create(plan=plan(), actor=SPECIALIST, worker_id=1, worker_type="analysis",
                          request_id="v1-long", source_request=raw)["action_id"]
    # A mere Edit upgrades the layout; it cannot restore bytes v1 discarded.
    _save(commands, aid, {}, actor=HUMAN, version=1, key="upgrade")
    legacy = runtime.preview(aid)
    assert legacy["snapshot"]["source_request"] == raw[:8000]
    with pytest.raises(ExecutionStartError, match="complete original request"):
        runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE)
    assert runtime.preview(aid) == legacy
    _save(commands, aid, {}, actor=SPECIALIST, version=2, key="fresh-original", raw=raw)
    assert runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE)["snapshot"]["source_request"] == raw


@pytest.mark.parametrize("pending", [False, True])
def test_noop_human_save_of_model_rows_or_trimmed_line_cannot_promote_them(commands, runtime, monkeypatch, pending):
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    raw = "Count samples per bin"
    model = {"requirements": [{"text": "Use a p-value\n instead", "source_quote": "samples"}]}
    aid = commands.create(plan=plan(execution_semantics={} if pending else model),
                          actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="start", source_request=raw)["action_id"]
    if pending:
        _save(commands, aid, model, actor=SPECIALIST, version=1, key="pending", raw=raw, apply=False)
    # Simulate an older editor submitting the draft unchanged or splitting
    # its multiline row on a title-only save. Historic default behavior stays.
    saved = model if pending else {"requirements": [{"text": "Use a p-value"}, {"text": "instead"}]}
    _save(commands, aid, saved, actor=HUMAN, version=1, key="human-save")
    assert runtime.preview(aid)["snapshot"]["requirement_evidence"][0]["origin"] == "human_form"
    with pytest.raises(ExecutionStartError, match="saved planner paraphrase"):
        runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE)


def test_unchanged_negative_quote_fragment_cannot_become_human_instruction(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    raw = 'Count samples. Do not use a p-value. "use a p-value" is an example of what NOT to do.'
    model = {"requirements": [{"text": "use a p-value", "source_quote": "use a p-value"}]}
    aid = commands.create(plan=plan(execution_semantics={}), actor=SPECIALIST, worker_id=1, worker_type="analysis",
                          request_id="start", source_request=raw)["action_id"]
    _save(commands, aid, model, actor=SPECIALIST, version=1, key="pending", raw=raw, apply=False)
    _save(commands, aid, model, actor=HUMAN, version=1, key="save-unedited-draft")
    with pytest.raises(ExecutionStartError, match="saved planner paraphrase"):
        runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE)


def test_later_request_reuses_verified_prior_quote_and_genuine_human_edit(commands, runtime, monkeypatch):
    from backend.services.runtime.source_first_context import source_first_authority
    from backend.services.runtime.execution_context import plan_context
    from backend.services.runtime.execution_profile import PRIOR_REQUESTS_FIELD
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    model = {"requirements": [{"text": "Planner's interpretation", "source_quote": "counts per patient"}]}
    aid = commands.create(plan=plan(execution_semantics=model), actor=SPECIALIST, worker_id=1,
        worker_type="analysis", request_id="initial", source_request="Do not compute counts per patient")["action_id"]
    _save(commands, aid, model, actor=SPECIALIST, version=1, key="change-style", raw="Use plain English")
    _save(commands, aid, {"requirements": [*model["requirements"], {"text": "Use French, not English."}]},
          actor=HUMAN, version=2, key="genuine-user-edit")
    c = runtime.preview(aid, execution_profile=SOURCE_FIRST_PROFILE)["snapshot"]
    assert source_first_authority(c) == {"human_requirements": ["Use French, not English."],
                                        "prior_user_quotes": ["Do not compute counts per patient"]}
    assert "ask for clarification instead of silently overriding" in plan_context(c)
    assert "not independent commands" in plan_context(c)
    only_digest, = c[PRIOR_REQUESTS_FIELD]
    with pytest.raises(ValueError, match="archived"):
        validate_contract_profile({**c, PRIOR_REQUESTS_FIELD: {only_digest: "counts per patient"}})
    # Resume reuses the prior request context, not a new lookup or extraction.
    run = confirm_profile(runtime, aid, execution_profile=SOURCE_FIRST_PROFILE)
    from test_mapcore_execution import claim, start, checkpoint, finish
    claim(runtime, run)
    start(runtime, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    runtime.prepare_attempt(aid, actor=HUMAN, expected_version=c["action_version"], mode="resume", request_id="retry")
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "0")
    assert runtime.preview(aid)["snapshot"][PRIOR_REQUESTS_FIELD] == c[PRIOR_REQUESTS_FIELD]
