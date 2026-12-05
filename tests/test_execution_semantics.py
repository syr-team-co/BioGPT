"""Opt-in meaning and server provenance, using only synthetic records."""
from copy import deepcopy

import pytest

from backend.services.mapcore import execution_semantics as semantics
from backend.services.mapcore.events import Actor
from backend.services.session.execution_handoff_service import compile_bundle
from backend.services.session.plan_submission_service import model_tool_spec, validate_submission


SPECIALIST = Actor("specialist", "robin", "chat1")
HUMAN = Actor("human", "user")


def candidate(**changes):
    return {"requirements": [{"text": "Keep all supplied samples", "source_quote": "keep all samples"}],
            "advisory_steps": ["Inspect then analyse"],
            "assumptions": [{"text": "The sample column identifies replicates", "check": "Inspect metadata"}],
            "allowed_adjustments": ["implementation", "environment_setup", "presentation"], **changes}


def context(monkeypatch, **changes):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    return semantics.compile_context({"execution_semantics": candidate(**changes)},
        source="Please keep all samples", actor=SPECIALIST)


def contract(ctx, engine="legacy"):
    result = {"plan": {"execution_semantics": ctx["semantics"], "evidence_sources": ctx["evidence_sources"]},
              "source_request": ctx["source_request"], **semantics.contract_extension(ctx)}
    result["execution_engine_version"] = engine
    return result


def test_legacy_shape_and_hash_input_remain_unchanged(monkeypatch):
    plan = {"title": "A task", "specialist_plan": ["Analyse supplied data"], "inputs": []}
    before = validate_submission({"plan": plan})
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    assert validate_submission({"plan": plan}) == before
    assert semantics.preserve_plan_fields(plan) == plan
    assert semantics.contract_extension(None) == {}
    assert semantics.compile_context(plan, source="x", actor=SPECIALIST) is None
    assert semantics.validate_contract({"plan": before}) == {"plan": before}


def test_new_v2_is_default_off_but_persisted_schema_decodes(monkeypatch):
    monkeypatch.delenv("BIOGPT_CONTRACT_V2", raising=False)
    plan = {"title": "A task", "specialist_plan": ["Analyse supplied data"], "inputs": [],
            "execution_semantics": candidate()}
    decoded = validate_submission({"plan": plan})
    assert decoded["execution_semantics"] == candidate()
    assert "execution_semantics" not in model_tool_spec()["function"]["parameters"]["properties"]["plan"]["properties"]
    with pytest.raises(ValueError, match="disabled"):
        semantics.compile_context(decoded, source="keep all samples", actor=SPECIALIST)
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    assert "execution_semantics" in model_tool_spec()["function"]["parameters"]["properties"]["plan"]["properties"]


@pytest.mark.parametrize("field,value", [("confirmed", True), ("authority", "human"),
    ("execution_engine_version", "shared-v1"), ("allowed_adjustments", ["statistical_model"])])
def test_model_cannot_self_authorize(field, value):
    with pytest.raises(ValueError):
        semantics.validate_semantics(candidate(**{field: value}))


@pytest.mark.parametrize("requirements", [
    [{"text": "Exclude every incomplete case"}],
    [{"text": "Exclude every incomplete case", "source_quote": "Exclude all incomplete cases"}],
    [{"text": "Exclude every incomplete case", "source_quote": " "}],
])
def test_specialist_requirements_need_real_exact_user_quotes(monkeypatch, requirements):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    with pytest.raises(ValueError):
        semantics.compile_context({"execution_semantics": candidate(requirements=requirements)},
            source="Please keep all samples", actor=SPECIALIST)


def test_old_verified_requirements_survive_new_style_only_request_and_flag_off(monkeypatch):
    initial = context(monkeypatch)
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "0")
    plan = {"execution_semantics": candidate(advisory_steps=["Redraw with a new palette"])}
    updated = semantics.compile_context(plan, source="Use blue colours", actor=SPECIALIST, previous=initial)
    assert updated["requirements"] == initial["requirements"]
    assert updated["source_request"] == "Use blue colours"
    assert updated["source_request_sha256"] != initial["source_request_sha256"]
    assert semantics.validate_context(updated) == updated


def test_human_edit_is_explicitly_distinguished_not_model_confirmation(monkeypatch):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    ctx = semantics.compile_context({"execution_semantics": candidate(requirements=[{"text": "Keep all replicates"}])},
        source="", actor=HUMAN)
    assert ctx["requirements"][0]["origin"] == "human_form"
    assert "confirmed" not in ctx["requirements"][0]
    assert semantics.validate_context(ctx) == ctx


def test_full_request_is_not_silently_truncated_in_v2(monkeypatch):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    text = "x" * 16000 + " keep all samples\n"
    ctx = semantics.compile_context({"execution_semantics": candidate()}, source=text, actor=SPECIALIST)
    assert ctx["source_request"] == text
    assert semantics.source_request(text) == text[:8000]
    assert semantics.validate_contract(contract(ctx))["source_request_ref"]["size_bytes"] == len(text.encode())
    with pytest.raises(ValueError, match="exceeds"):
        semantics.source_request("x" * (semantics.MAX_SOURCE_CHARS + 1), v2=True)
    with pytest.raises(ValueError, match="NUL"):
        semantics.source_request("x\x00y", v2=True)


def test_semantic_omission_retains_v2_and_explicit_empty_edit_is_not_omission(monkeypatch):
    previous = {"title": "Old", "execution_semantics": candidate(), "evidence_sources": []}
    merged = semantics.preserve_plan_fields({"title": "New"}, previous)
    assert merged["execution_semantics"] == previous["execution_semantics"]
    assert semantics.preserve_plan_fields({"execution_semantics": {}}, previous)["execution_semantics"]["requirements"] == []
    with pytest.raises(ValueError):
        semantics.preserve_plan_fields({"evidence_sources": []})


@pytest.mark.parametrize("category", sorted(semantics.MATERIAL_CHANGES | {"anything_not_explicit"}))
def test_undeclared_scientific_changes_are_never_low_risk(monkeypatch, category):
    bound = contract(context(monkeypatch))
    assert not semantics.adjustment_allowed(bound, category)


def test_only_explicit_categories_are_delegated(monkeypatch):
    bound = contract(context(monkeypatch, allowed_adjustments=["implementation"]))
    assert semantics.adjustment_allowed(bound, "implementation")
    assert not semantics.adjustment_allowed(bound, "environment_setup")
    assert not semantics.adjustment_allowed({"plan": {}}, "implementation")
    assert "Never silently change population" in semantics.policy_context(bound)


def test_resume_pins_engine_and_policies_when_feature_flags_change(monkeypatch):
    ctx = context(monkeypatch)
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    first = contract(ctx, "shared-v1")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "0")
    continued = semantics.contract_extension(ctx, inherited_contract=first)
    assert continued["execution_engine_version"] == "shared-v1"
    assert continued["tool_policy_version"] == first["tool_policy_version"]
    with pytest.raises(ValueError, match="legacy"):
        semantics.contract_extension(ctx, inherited_contract={"plan": {}})
    corrupt = {**first, "context_projection_version": "new-unknown"}
    with pytest.raises(ValueError, match="Unsupported"):
        semantics.validate_contract(corrupt)


def tool_bundle():
    candidates = [{"claim": "Metadata contains sample", "kind": "data_structure",
                   "source_ref": {"kind": "tool", "progress_id": "ctp_1", "index": 0}}]
    state = {"progress_id": "ctp_1", "chat_run_id": "turn1", "receipts": [
        {"tool": "read_file", "status": "returned", "result": {"ok": True, "text": "sample,value"}}]}
    bundle = compile_bundle(candidates, project_id="p1", specialist_id="robin", chat_scope="roster:r1",
                            receipt_loader=lambda scope, pid: state)
    return candidates, bundle


def test_handoff_requires_scope_bound_compilation_not_model_self_assertion(monkeypatch):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    candidates, bundle = tool_bundle()
    plan = {"execution_semantics": candidate(), "evidence_sources": candidates}
    with pytest.raises(ValueError, match="Resolve evidence"):
        semantics.compile_context(plan, source="keep all samples", actor=SPECIALIST)
    with pytest.raises(ValueError, match="another scope"):
        semantics.compile_context(plan, source="keep all samples", actor=SPECIALIST,
                                  handoff_bundle=bundle, project_id="other", specialist_id="robin")
    ctx = semantics.compile_context(plan, source="keep all samples", actor=SPECIALIST,
                                   handoff_bundle=bundle, project_id="p1", specialist_id="robin")
    assert ctx["handoff_bundle"]["facts"][0]["source_ref"]["chat_run_id"] == "turn1"
    assert semantics.validate_context(ctx) == ctx
    snapshot = contract(ctx)
    preview = semantics.public_contract_snapshot(snapshot)
    assert "handoff_bundle" not in preview
    assert preview["handoff_summary"] == {"fact_count": 1, "digest": bundle["digest"]}
    assert snapshot["handoff_bundle"] == bundle
    altered = deepcopy(plan)
    altered["evidence_sources"][0]["claim"] = "All samples passed QC"
    with pytest.raises(ValueError, match="differs"):
        semantics.compile_context(altered, source="keep all samples", actor=SPECIALIST,
                                   handoff_bundle=bundle, project_id="p1", specialist_id="robin")


def test_server_resolved_current_user_alias_preserves_exact_quote(monkeypatch):
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    refs = [{"claim": "keep all samples", "kind": "user_requirement",
             "source_ref": {"kind": "user", "message_id": "current", "quote": "keep all samples"}}]
    resolved = deepcopy(refs)
    resolved[0]["source_ref"]["message_id"] = "boss_chr_123"
    bundle = compile_bundle(resolved, project_id="p1", specialist_id="robin", chat_scope="roster:r1",
        user_message_loader=lambda scope, mid: {"id": mid, "role": "user", "content": "Please keep all samples"})
    plan = {"execution_semantics": candidate(), "evidence_sources": refs}
    ctx = semantics.compile_context(plan, source="keep all samples", actor=SPECIALIST,
        handoff_bundle=bundle, project_id="p1", specialist_id="robin")
    assert semantics.validate_context(ctx) == ctx
    altered = deepcopy(plan)
    altered["evidence_sources"][0]["source_ref"]["quote"] = "remove samples"
    with pytest.raises(ValueError, match="differs"):
        semantics.compile_context(altered, source="keep all samples", actor=SPECIALIST,
            handoff_bundle=bundle, project_id="p1", specialist_id="robin")


@pytest.mark.parametrize("field,value", [("source_request", "changed"),
    ("source_request_sha256", "a" * 64), ("semantics", {"confirmed": True})])
def test_server_context_detects_mutation(monkeypatch, field, value):
    ctx = context(monkeypatch)
    ctx[field] = value
    with pytest.raises(ValueError):
        semantics.validate_context(ctx)
