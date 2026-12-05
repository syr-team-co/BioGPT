"""New evidence policy is explicit, human-bound, and never upgrades old Runs."""
import json
from copy import deepcopy
from types import SimpleNamespace
import sys

import pytest

from test_execution_profile import (
    commands, store, runtime, HUMAN, SPECIALIST, create_v2, confirm_profile,
    contract, prepare_resume, checks, client,
)
from backend.services.mapcore.execution_commands import ExecutionStartError
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime.execution_profile import (
    ANALYSIS_FIELD, ANALYSIS_VERSION, DELIVERY_FIELD, LEAN_PROFILE, PROFILE_FIELD,
    profile_extension, validate_analysis_policy, validate_contract_profile,
)
from backend.services.session.plan_submission_service import PLAN_SCHEMA


def policy(**changes):
    return {"version": ANALYSIS_VERSION, "path": "deliverables/analysis_selection.json",
            "answer_field": "answer", **changes}


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "0")


def options(**changes):
    return {"execution_profile": LEAN_PROFILE, "delivery_checks": checks(),
            "analysis_selection_policy": policy(), **changes}


def test_new_policy_default_off_and_legacy_lean_unchanged(commands, runtime, monkeypatch):
    aid = create_v2(commands)["action_id"]
    old = runtime.preview(aid, execution_profile=LEAN_PROFILE, delivery_checks=checks())
    with pytest.raises(ExecutionStartError, match="analysis selection is disabled"):
        runtime.preview(aid, **options())
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    assert runtime.preview(aid, execution_profile=LEAN_PROFILE, delivery_checks=checks()) == old
    selected = runtime.preview(aid, **options())
    assert selected["approval_hash"] != old["approval_hash"]
    assert selected["snapshot"][ANALYSIS_FIELD] == policy()
    assert ANALYSIS_FIELD not in PLAN_SCHEMA["properties"]
    assert ANALYSIS_FIELD not in selected["snapshot"]["plan"]


def test_new_policy_is_confirmation_hash_bound_and_human_only(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    aid = create_v2(commands)["action_id"]
    preview = runtime.preview(aid, **options())
    for altered in (options(analysis_selection_policy=None),
                    options(analysis_selection_policy=policy(path="other.json"))):
        with pytest.raises(MapCoreConflict, match="changed"):
            runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=preview["approval_hash"],
                            request_id="changed-" + str(altered["analysis_selection_policy"]), **altered)
    with pytest.raises(ValueError, match="human"):
        runtime.confirm(aid, actor=SPECIALIST, expected_version=1, approval_hash=preview["approval_hash"],
                        request_id="model-policy", **options())
    run = confirm_profile(runtime, aid, **options())
    assert contract(commands, run)[ANALYSIS_FIELD] == policy()


def test_analysis_admission_is_rechecked_at_confirm(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    aid = create_v2(commands)["action_id"]
    preview = runtime.preview(aid, **options())
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "0")
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=preview["approval_hash"],
                        request_id="off-at-confirm", **options())
    assert commands.current(aid)[1]["status"] == "awaiting_confirmation"


def test_resume_inherits_evidence_policy_even_after_flags_off(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    aid = create_v2(commands)["action_id"]
    run = confirm_profile(runtime, aid, **options())
    before = deepcopy(contract(commands, run))
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "0")
    assert runtime.preview(aid)["snapshot"][ANALYSIS_FIELD] == policy()
    with pytest.raises(ExecutionStartError, match="inherit.*analysis"):
        runtime.preview(aid, analysis_selection_policy=policy(path="different.json"))
    continued = confirm_profile(runtime, aid, request="continue")
    assert contract(commands, continued)[ANALYSIS_FIELD] == policy()
    assert contract(commands, run) == before


def test_old_lean_resume_cannot_acquire_new_evidence_policy(commands, runtime, monkeypatch):
    aid = create_v2(commands)["action_id"]
    run = confirm_profile(runtime, aid, execution_profile=LEAN_PROFILE, delivery_checks=checks())
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    assert ANALYSIS_FIELD not in runtime.preview(aid)["snapshot"]
    with pytest.raises(ExecutionStartError, match="inherit.*analysis"):
        runtime.preview(aid, analysis_selection_policy=policy())


@pytest.mark.parametrize("value", [None, [], True, {}, {"version": ANALYSIS_VERSION},
    policy(version="future"), policy(answer_field=True), policy(answer_field=""),
    policy(path="../evil.json"), policy(path="/root.json"), policy(path="x/.hidden.json"),
    policy(path="x\\a.json"), policy(path="x/"), policy(path="x.txt"), policy(path=" a.json"),
    policy(path="a\x00.json"), policy(path="C:/a.json"), policy(extra=True)])
def test_reject_invalid_policy(value):
    with pytest.raises(ValueError):
        validate_analysis_policy(value)


@pytest.mark.parametrize("value", [policy(path="a\ud800.json"), policy(answer_field="a\udfff")])
def test_policy_rejects_unpaired_unicode_surrogates(value):
    with pytest.raises(ValueError, match="Unicode"):
        validate_analysis_policy(value)


def test_guidance_only_new_policy_and_bounded_no_new_model_request():
    from backend.services.runtime.analysis_selection_guidance import analysis_selection_context
    from backend.services.runtime.execution_context import plan_context

    base = {"contract_schema_version": 2, "source_request": "Inspect the inputs and report the actual result.",
            "acceptance_required": True, PROFILE_FIELD: LEAN_PROFILE, DELIVERY_FIELD: checks(),
            "plan": {"title": "A task", "specialist_plan": ["Use original request"], "inputs": [],
                     "expected_outputs": [], "planned_skills": []},
            "execution_semantics": {"requirements": [], "assumptions": [], "advisory_steps": [],
                                    "allowed_adjustments": []}}
    assert analysis_selection_context(base) == ""
    old = plan_context(base)
    current = {**base, ANALYSIS_FIELD: policy()}
    guidance = analysis_selection_context(current)
    assert "SAME analysis call" in guidance and "NOT independent scientific validation" in guidance
    assert "provisional" in guidance and "No universal lowest-AIC" in guidance
    assert "'answer'" in guidance and policy()["path"] in guidance
    assert 1000 < len(guidance) < 8000
    assert plan_context(current) == old + guidance
    assert plan_context(base) == old


def test_policy_cannot_bind_arbitrary_answer_field_or_standard_contract(monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    with pytest.raises(ValueError, match="explicit"):
        profile_extension(analysis_selection_policy=policy())
    with pytest.raises(ValueError, match="frozen"):
        validate_contract_profile({ANALYSIS_FIELD: policy()})
    base = {"contract_schema_version": 2, "source_request": "Analyze supplied data",
            "acceptance_required": True, PROFILE_FIELD: LEAN_PROFILE, ANALYSIS_FIELD: policy()}
    with pytest.raises(ValueError, match="required frozen"):
        validate_contract_profile(base)
    with pytest.raises(ValueError, match="required frozen"):
        validate_contract_profile({**base, DELIVERY_FIELD: checks(), ANALYSIS_FIELD: policy(answer_field="question_id")})
    assert validate_contract_profile({**base, DELIVERY_FIELD: checks()})
    plain = {"version": ANALYSIS_VERSION, "path": "notes.json"}
    assert validate_contract_profile({**base, ANALYSIS_FIELD: plain})


def test_http_preview_and_confirmation_forward_frozen_policy(commands, runtime, monkeypatch):
    from backend.services.mapcore import binding
    from backend.routes import mapcore_live_adapter

    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    task = create_v2(commands)
    state, action = commands.current(task["action_id"])
    bound = SimpleNamespace(executions=lambda: runtime, tasks=lambda: commands)
    monkeypatch.setitem(sys.modules, "backend.routes.worker_routes",
                        SimpleNamespace(_normalize_execution_session_folder=lambda p: p))
    monkeypatch.setattr(binding, "resolve", lambda _: bound)
    api = client(commands.store)
    query = {"project_path": "project", "action_id": task["action_id"], **options(),
             "delivery_checks": json.dumps(checks()), "analysis_selection_policy": json.dumps(policy())}
    response = api.get("/api/mapcore/start-preview", query_string=query)
    assert response.status_code == 200, response.json
    preview = response.json["data"]
    assert preview["snapshot"][ANALYSIS_FIELD] == policy()
    bad = api.get("/api/mapcore/start-preview", query_string={**query, "analysis_selection_policy": "{bad"})
    assert bad.status_code == 400 and "valid JSON" in bad.json["msg"]
    mapcore_live_adapter.actions(bound, {"action_id": task["action_id"], "execution_session_id": state["session_id"],
        "expected_action_version": action["version"], "approval_hash": preview["approval_hash"],
        "request_id": "human-new-policy", **options()}, "confirm")
    current = commands.current(task["action_id"])[1]
    assert contract(commands, current)[ANALYSIS_FIELD] == policy()
