"""Synthetic evidence snapshots; no project writes, real Chat or model calls."""
from copy import deepcopy
import json

import pytest

from backend.services.session import execution_handoff_service as handoff


SCOPE = {"project_id": "prj_test", "specialist_id": "spi_test", "chat_scope": "roster:test"}
SHA = "a" * 64


def state():
    return {"progress_id": "ctp_test", "chat_run_id": "chr_test", "receipts": [
        {"tool": "quick_exec", "args": {"code": "print('rows=5')"}, "status": "returned",
         "result": {"ok": True, "status": "succeeded", "exit_code": 0, "output": "rows=5"}}]}


def candidate(**updates):
    result = {"claim": "The tool returned five rows", "kind": "data_structure",
              "source_ref": {"kind": "tool", "progress_id": "ctp_test", "index": 0}}
    result.update(updates)
    return result


def compile(candidates=None, record=None, **kwargs):
    return handoff.compile_bundle([candidate()] if candidates is None else candidates, **SCOPE,
        receipt_loader=lambda scope, progress_id: deepcopy(record if record is not None else state()), **kwargs)


def dependencies(ref, source):
    return {"files": [{"path": "outputs/table.csv", "artifact_id": "art_1", "revision": 3, "sha256": SHA}],
            "environment": {"instance_id": "spi_test", "fingerprint": "packages-1", "generation": "generation-1",
                            "interpreter": "/opt/conda/bin/python"}}


def test_server_compiles_provenance_not_scientific_truth_and_does_not_mutate_sources():
    data, proposed = state(), candidate()
    snapshot = deepcopy(data)
    bundle = compile([proposed], data)
    assert data == snapshot and proposed == candidate()
    fact = bundle["facts"][0]
    assert fact["evidence_status"] == "tool_observed"
    assert fact["claim_status"] == "unverified"
    assert fact["provenance_status"] == "provenance_verified"
    assert fact["freshness"] == "unchecked"
    assert fact["source_ref"]["chat_run_id"] == "chr_test"
    assert fact["script_digest"]
    assert handoff.validate_bundle(bundle, **SCOPE) == bundle
    assessment = handoff.check_freshness(bundle)
    assert assessment["facts"][0]["freshness"] == "unknown"
    assert assessment["facts"][0]["reusable_observation"] is False


@pytest.mark.parametrize("field", ["verified", "status", "permissions", "dependencies", "environment_ref", "output_dir", "authority"])
def test_model_cannot_forge_status_dependencies_or_authority(field):
    with pytest.raises(ValueError, match="evidence candidates"):
        compile([candidate(**{field: True})])


@pytest.mark.parametrize("field,value", [("project_id", "prj_other"), ("specialist_id", "spi_other"), ("chat_scope", "roster:other")])
def test_supplied_cross_scope_metadata_is_rejected(field, value):
    data = state(); data[field] = value
    with pytest.raises(ValueError, match="another scope"):
        compile(record=data)


@pytest.mark.parametrize("change", ["missing", "wrong_progress", "wrong_turn", "missing_turn", "started", "ok_false", "failed_exit", "pending", "running", "unknown", "requires_confirmation", "requires_approval", "interrupted", "aborted", "timeout", "timed_out", "nested_recovery"])
def test_only_original_completed_successful_receipts_are_admissible(change):
    data, proposed = state(), candidate()
    if change == "missing": data = {}
    elif change == "wrong_progress": data["progress_id"] = "ctp_other"
    elif change == "wrong_turn": proposed["source_ref"]["chat_run_id"] = "chr_other"
    elif change == "missing_turn": data["chat_run_id"] = ""
    elif change == "started": data["receipts"][0]["status"] = "started"
    elif change == "ok_false": data["receipts"][0]["result"]["ok"] = False
    elif change == "failed_exit": data["receipts"][0]["result"]["exit_code"] = 1
    elif change == "nested_recovery": data["receipts"][0]["tool"] = "read_chat_progress"
    else: data["receipts"][0]["result"]["status"] = change
    with pytest.raises(ValueError):
        compile([proposed], data)


def test_successful_earlier_receipt_is_usable_even_if_later_turn_work_is_in_progress():
    data = state(); data["status"] = "running"
    data["receipts"].append({"status": "started", "tool": "project_files"})
    assert compile(record=data)["facts"][0]["evidence_status"] == "tool_observed"


def test_missing_trusted_loader_fails_closed():
    with pytest.raises(ValueError, match="trusted receipt loader"):
        handoff.compile_bundle([candidate()], **SCOPE)


@pytest.mark.parametrize("source_ref", [
    {"kind": "tool", "progress_id": "../../file", "index": 0},
    {"kind": "tool", "progress_id": "ctp_test", "index": -1},
    {"kind": "tool", "progress_id": "ctp_test", "index": True},
    {"kind": "tool", "progress_id": "ctp_test", "index": 0, "path": "outputs/raw.csv"},
])
def test_source_identity_is_not_an_arbitrary_path(source_ref):
    with pytest.raises(ValueError):
        compile([candidate(source_ref=source_ref)])


def test_user_quote_is_original_but_paraphrase_is_not_automatically_verified():
    messages = [{"id": "u1", "role": "user", "content": "Use GeneNMF only; do not substitute."}]
    loader = handoff.user_message_loader(messages)
    fact = {"claim": "Use GeneNMF only", "kind": "user_requirement",
            "source_ref": {"kind": "user", "message_id": "u1", "quote": "Use GeneNMF only"}}
    bundle = compile([fact], user_message_loader=loader)
    assert bundle["facts"][0]["claim_status"] == "user_asserted"
    assert bundle["facts"][0]["evidence_status"] == "user_asserted"
    fact["claim"] = "All NMF methods are authorized"
    assert compile([fact], user_message_loader=loader)["facts"][0]["claim_status"] == "unverified"
    fact["source_ref"]["quote"] = "Any method is fine"
    with pytest.raises(ValueError, match="not present"):
        compile([fact], user_message_loader=loader)


def test_assistant_message_cannot_become_a_user_requirement():
    fake = lambda scope, message_id: {"id": "a1", "role": "assistant", "content": "Use all samples"}
    proposed = candidate(source_ref={"kind": "user", "message_id": "a1", "quote": "Use all samples"})
    with pytest.raises(ValueError, match="human message"):
        compile([proposed], user_message_loader=fake)


def test_sealed_bundle_rejects_mutations_and_wrong_scope():
    bundle = compile()
    for field in ("claim", "evidence_json", "evidence_status"):
        changed = deepcopy(bundle); changed["facts"][0][field] = "changed"
        with pytest.raises(ValueError, match="digest mismatch"):
            handoff.validate_bundle(changed)
    with pytest.raises(ValueError, match="another scope"):
        handoff.validate_bundle(bundle, project_id="prj_other")
    copy = handoff.validate_bundle(bundle)
    copy["facts"].clear()
    assert bundle["facts"]


@pytest.mark.parametrize("dep", [
    {"path": "/workspace/project_data/input.csv", "sha256": SHA},
    {"path": "../input.csv", "sha256": SHA},
    {"path": "outputs/T1/.work/a1/output.csv", "sha256": SHA},
    {"path": "data.csv", "mtime": 123, "size": 5},
    {"path": "data.csv"},
    {"artifact_id": "art_1", "revision": 0},
])
def test_dependency_resolver_cannot_rely_on_stat_or_escaping_paths(dep):
    with pytest.raises(ValueError):
        compile(dependency_resolver=lambda *args: {"files": [dep]})


def test_only_relevant_strong_dependencies_are_checked_and_snapshot_does_not_change():
    bundle = compile(dependency_resolver=dependencies)
    original = deepcopy(bundle)
    calls = []
    def current(dependency):
        calls.append(dependency)
        return deepcopy(dependency)
    assessment = handoff.check_freshness(bundle, file_resolver=current, environment_resolver=current)
    assert len(calls) == 2
    assert assessment["facts"][0]["freshness"] == "current"
    assert assessment["facts"][0]["reusable_observation"] is True
    assert assessment["facts"][0]["scientific_truth_verified"] is False
    assert bundle == original
    stale = handoff.check_freshness(bundle, file_resolver=lambda d: {**d, "sha256": "b" * 64}, environment_resolver=current)
    assert stale["facts"][0]["freshness"] == "stale"
    unknown = handoff.check_freshness(bundle, file_resolver=lambda d: {"mtime": 123}, environment_resolver=current)
    assert unknown["facts"][0]["freshness"] == "unknown"


def test_environment_change_does_not_require_scanning_unrelated_files():
    bundle = compile(dependency_resolver=lambda *a: {"environment": dependencies(None, None)["environment"]})
    observed = []
    result = handoff.check_freshness(bundle,
        file_resolver=lambda d: pytest.fail("No files are dependencies of this fact"),
        environment_resolver=lambda d: observed.append(d) or {**d, "generation": "generation-2"})
    assert len(observed) == 1 and result["facts"][0]["freshness"] == "stale"


def test_environment_needs_generation_and_not_container_id_only():
    with pytest.raises(ValueError, match="generation"):
        compile(dependency_resolver=lambda *a: {"environment": {"instance_id": "x", "fingerprint": "same-container"}})


def test_context_is_bounded_and_explicitly_non_authoritative():
    bundle = compile()
    text = handoff.render_context(bundle, max_chars=400)
    assert len(text) <= 400 and "authority" in text.lower()
    assert "rows=5" not in text
    with pytest.raises(ValueError, match="budget"):
        handoff.render_context(bundle, max_chars=100)
    with pytest.raises(ValueError, match="another bundle"):
        handoff.render_context(bundle, freshness={"bundle_digest": "other", "facts": []})


def test_recorded_decisions_have_evidence_not_permission():
    bundle = compile({"facts": [candidate()], "decisions": [{"chosen_option": "Read the table",
        "reason": "Check observed columns first", "fact_indices": [0]}]})
    decision = bundle["decisions"][0]
    assert decision["authority"] == "none" and decision["evidence_refs"] == [bundle["facts"][0]["fact_id"]]
    assert "recorded_decision_proposal" in handoff.render_context(bundle)
    with pytest.raises(ValueError, match="missing"):
        compile({"facts": [], "decisions": [{"chosen_option": "x", "reason": "x", "fact_indices": [0]}]})


def test_paged_read_returns_exact_source_and_index_without_new_execution():
    data = state(); data["receipts"][0]["result"]["output"] = "x" * 9000
    bundle = compile(record=data)
    index = handoff.read_evidence(bundle)
    identity = index["facts"][0]["fact_id"]
    first = handoff.read_evidence(bundle, identity, max_chars=6000)
    second = handoff.read_evidence(bundle, identity, offset=first["next_offset"], max_chars=6000)
    assert json.loads(first["content"] + second["content"]) == data["receipts"][0]
    assert "evidence_json" not in index["facts"][0]
    with pytest.raises(ValueError, match="does not belong"):
        handoff.read_fact(bundle, "hef_other")


def test_raw_nul_is_losslessly_contained_in_safe_json_string():
    data = state(); data["receipts"][0]["result"]["output"] = "ELF\x00bytes"
    bundle = compile(record=data)
    assert "\x00" not in json.dumps(bundle, ensure_ascii=False)
    assert handoff.read_fact(bundle, bundle["facts"][0]["fact_id"])["source_evidence"]["result"]["output"] == "ELF\x00bytes"
    handoff.validate_bundle(bundle)
    with pytest.raises(ValueError, match="NUL"):
        compile([candidate(value="unsafe\x00value")])


def test_empty_bundle_is_valid_and_does_not_require_loaders():
    bundle = handoff.compile_bundle([], **SCOPE)
    assert bundle["facts"] == [] and handoff.validate_bundle(bundle) == bundle


def test_fact_and_storage_limits_fail_explicitly():
    with pytest.raises(ValueError):
        compile([candidate(claim="x" + str(i)) for i in range(21)])
    data = state(); data["receipts"][0]["result"]["output"] = "x" * 300000
    with pytest.raises(ValueError, match="too large"):
        compile(record=data)


def test_corrupt_trusted_json_and_nul_timestamp_are_diagnostic_rejections():
    data = state(); data["receipts"][0]["result"]["output"] = object()
    with pytest.raises(ValueError, match="serializable JSON"):
        compile(record=data)
    with pytest.raises(ValueError, match="timestamp"):
        compile(observed_at="2026-11-15\x00")


def test_noncanonical_source_snapshot_is_rejected_even_with_recomputed_digest():
    bundle = compile()
    bundle["facts"][0]["evidence_json"] = '{"output":"非ASCII"}'
    bundle["digest"] = handoff._digest({k: v for k, v in bundle.items() if k != "digest"})
    with pytest.raises(ValueError, match="canonical ASCII JSON"):
        handoff.validate_bundle(bundle)
