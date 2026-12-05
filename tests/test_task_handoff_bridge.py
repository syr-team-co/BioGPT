"""Server-binding glue tested only against synthetic in-memory Chat records."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.services.session import task_handoff_bridge as bridge
from backend.services.session.execution_handoff_service import read_fact


def sources():
    return [{"claim": "The read returned a table", "kind": "data_structure",
             "source_ref": {"kind": "tool", "progress_id": "ctp_previous", "index": 0}}]


def arguments():
    return {"specialist_id": "spi_one", "chat_scope": "roster:roster-one",
            "chat_run_id": "chr_now", "chat_session_id": "ses_one"}


@pytest.fixture
def bound(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    runs = {key: {"run_id": key, "project_path": str(project), "specialist_instance_id": "spi_one",
                  "gateway_session_id": "ses_one", "roster_entry_id": "roster-one", "worker_id": 239,
                  "status": "running" if key == "chr_now" else "completed"}
            for key in ("chr_now", "chr_before", "chr_future")}
    progress = {"progress_id": "ctp_previous", "chat_run_id": "chr_before", "status": "completed", "receipts": [
        {"tool": "project_files", "args": {"operation": "read", "path": "data/table.csv"}, "status": "returned",
         "result": {"ok": True, "status": "succeeded", "path": "data/table.csv", "content": "sample,value\na,5"}}]}
    calls = []
    monkeypatch.setattr(bridge, "_resolve_project", lambda value: ("prj_one", str(project)))
    monkeypatch.setattr(bridge, "_read_clear_marker", lambda *args: None)
    def get(path, run_id):
        calls.append(("run", path, run_id))
        return deepcopy(runs[run_id])
    def load(path, scope, progress_id):
        calls.append(("progress", path, scope, progress_id))
        return deepcopy(progress)
    monkeypatch.setattr(bridge.chat_runs, "get", get)
    monkeypatch.setattr(bridge.progress, "load", load)
    return SimpleNamespace(project=str(project), runs=runs, progress=progress, calls=calls)


def prepare(bound, plan=None, **kwargs):
    return bridge.prepare_handoff(bound.project, plan or {"evidence_sources": sources()}, **{**arguments(), **kwargs})


@pytest.mark.parametrize("plan", [{}, {"evidence_sources": []}])
def test_no_sources_do_not_touch_store_or_require_new_binding(plan, monkeypatch):
    monkeypatch.setattr(bridge, "_resolve_project", lambda *args: pytest.fail("Legacy no-op must not resolve storage"))
    assert bridge.prepare_handoff("not-a-project", plan, specialist_id="", chat_scope="") is None


def test_selected_source_uses_exact_server_scope_and_old_receipt_is_unchanged(bound):
    original = deepcopy(bound.progress)
    bundle = prepare(bound)
    assert bundle["scope"] == {"project_id": "prj_one", "specialist_id": "spi_one", "chat_scope": "roster:roster-one"}
    assert bound.progress == original
    assert ("progress", bound.project, "roster:roster-one", "ctp_previous") in bound.calls
    assert bundle["facts"][0]["dependencies"] == {"files": [], "environment": None}
    assert bundle["facts"][0]["freshness"] == "unchecked"


@pytest.mark.parametrize("key", ["specialist_id", "chat_scope", "chat_run_id", "chat_session_id"])
def test_missing_server_binding_fails_closed(bound, key):
    with pytest.raises(ValueError, match="bound Specialist"):
        prepare(bound, **{key: ""})


@pytest.mark.parametrize("run_id", ["chr_now", "chr_before"])
@pytest.mark.parametrize("key,value", [("specialist_instance_id", "spi_other"), ("gateway_session_id", "ses_other"),
                                      ("gateway_session_id", None), ("project_path", "/unrelated/project"),
                                      ("roster_entry_id", "other-roster"), ("run_id", "chr_fake")])
def test_cross_project_specialist_session_and_scope_are_rejected(bound, run_id, key, value):
    bound.runs[run_id][key] = value
    with pytest.raises(ValueError):
        prepare(bound)


def test_old_chat_records_without_owner_binding_are_not_upgraded(bound):
    del bound.runs["chr_before"]["specialist_instance_id"]
    with pytest.raises(ValueError, match="another"):
        prepare(bound)
    assert "specialist_instance_id" not in bound.runs["chr_before"]


@pytest.mark.parametrize("status", ["aborting", "aborted", "failed", "unknown"])
def test_cancelled_current_chat_cannot_publish_a_late_plan_handoff(bound, status):
    bound.runs["chr_now"]["status"] = status
    with pytest.raises(ValueError, match="no longer"):
        prepare(bound)


def test_historical_failed_turn_can_supply_an_already_completed_observation(bound):
    bound.runs["chr_before"]["status"] = "failed"
    assert prepare(bound)["facts"][0]["evidence_status"] == "tool_observed"


def test_worker_scope_fallback_is_bound_to_run_worker_identity(bound):
    for row in bound.runs.values():
        row["roster_entry_id"] = None
    assert prepare(bound, chat_scope="worker:239")["scope"]["chat_scope"] == "worker:239"
    bound.runs["chr_before"]["worker_id"] = None
    with pytest.raises(ValueError, match="no durable progress scope"):
        prepare(bound, chat_scope="worker:239")


def history():
    return [{"id": "u_before", "role": "boss", "content": "Use GeneNMF only", "chat_run_id": "chr_before"},
            {"id": "boss_chr_now", "role": "user", "content": "Keep sample L", "chat_run_id": "chr_now"},
            {"id": "u_future", "role": "user", "content": "Delete sample L", "chat_run_id": "chr_future"}]


def user_source(message_id="current", quote="Keep sample L"):
    return {"claim": quote, "kind": "user_requirement", "source_ref": {"kind": "user", "message_id": message_id, "quote": quote}}


def test_current_maps_exactly_to_current_human_turn_not_queued_future_message(bound):
    bundle = prepare(bound, {"evidence_sources": [user_source()]}, reference_messages=history())
    fact = bundle["facts"][0]
    assert fact["source_ref"]["message_id"] == "boss_chr_now"
    assert fact["claim"] == "Keep sample L" and fact["claim_status"] == "user_asserted"
    source = read_fact(bundle, fact["fact_id"])["source_evidence"]
    assert source["content"] == "Keep sample L"
    assert source["chat_run_id"] == "chr_now"


def test_explicit_future_message_id_is_not_allowed_even_if_in_supplied_history(bound):
    with pytest.raises(ValueError, match="current-turn history"):
        prepare(bound, {"evidence_sources": [user_source("u_future", "Delete sample L")]}, reference_messages=history())


def test_prior_human_source_is_allowed_only_if_its_chat_binding_still_matches(bound):
    proposed = {"evidence_sources": [user_source("u_before", "Use GeneNMF only")]}
    bundle = prepare(bound, proposed, reference_messages=history())
    assert bundle["facts"][0]["source_ref"]["message_id"] == "u_before"
    bound.runs["chr_before"]["gateway_session_id"] = "ses_other"
    with pytest.raises(ValueError, match="another"):
        prepare(bound, proposed, reference_messages=history())


def test_user_source_requires_current_turn_and_exact_quote(bound):
    with pytest.raises(ValueError, match="containing this Chat turn"):
        prepare(bound, {"evidence_sources": [user_source()]}, reference_messages=history()[:1])
    with pytest.raises(ValueError, match="not present"):
        prepare(bound, {"evidence_sources": [user_source(quote="Use all samples")]}, reference_messages=history())


def test_assistant_or_unbound_user_record_is_not_silently_reclassified(bound):
    messages = history(); messages[0]["role"] = "assistant"
    with pytest.raises(ValueError, match="current-turn history"):
        prepare(bound, {"evidence_sources": [user_source("u_before", "Use GeneNMF only")]}, reference_messages=messages)
    messages = history(); del messages[0]["chat_run_id"]
    with pytest.raises(ValueError, match="identity is unavailable"):
        prepare(bound, {"evidence_sources": [user_source("u_before", "Use GeneNMF only")]}, reference_messages=messages)


def test_invalid_progress_or_unfinished_receipt_is_rejected(bound):
    bound.progress["progress_id"] = "ctp_other"
    with pytest.raises(ValueError, match="does not belong"):
        prepare(bound)
    bound.progress["progress_id"] = "ctp_previous"
    bound.progress["receipts"][0]["status"] = "started"
    with pytest.raises(ValueError, match="completed"):
        prepare(bound)


def test_no_model_supplied_bundles_and_no_missing_source_schema(bound):
    with pytest.raises(ValueError, match="server-owned"):
        prepare(bound, {"evidence_handoff": {"verified": True}})
    with pytest.raises(ValueError, match="Invalid evidence sources"):
        prepare(bound, {"evidence_sources": [{"claim": "x", "verified": True}]})


def test_unmarked_project_fails_closed_without_migration(monkeypatch, tmp_path):
    from backend.services.mapcore import binding
    monkeypatch.setattr(binding, "resolve", lambda path: None)
    with pytest.raises(ValueError, match="bound MapCore"):
        bridge.prepare_handoff(str(tmp_path), {"evidence_sources": sources()}, **arguments())


@pytest.mark.parametrize("old_run", ["chr_now", "chr_before"])
def test_clear_fence_rejects_receipts_from_prior_conversation_generation(bound, monkeypatch, old_run):
    monkeypatch.setattr(bridge, "_read_clear_marker", lambda *a: "2026-11-15T12:00:00.000000+00:00")
    for row in bound.runs.values():
        row["created_at"] = "2026-11-15T12:01:00Z"
    bound.runs[old_run]["created_at"] = "2026-11-15T11:59:59.999Z"
    with pytest.raises(ValueError, match="predates"):
        prepare(bound)


def test_post_clear_sources_and_boundary_are_allowed_without_migration(bound, monkeypatch):
    marker = "2026-11-15T12:00:00.000000+00:00"
    monkeypatch.setattr(bridge, "_read_clear_marker", lambda *a: marker)
    for row in bound.runs.values():
        row["created_at"] = marker
    assert prepare(bound)["facts"]
    assert bound.runs["chr_before"]["created_at"] == marker


@pytest.mark.parametrize("timestamp", [None, "bad", "2026-11-15T12:01:00"])
def test_clear_fence_requires_known_timezone_aware_source_creation(bound, monkeypatch, timestamp):
    monkeypatch.setattr(bridge, "_read_clear_marker", lambda *a: "2026-11-15T12:00:00Z")
    for row in bound.runs.values():
        row["created_at"] = "2026-11-15T12:01:00Z"
    bound.runs["chr_before"]["created_at"] = timestamp
    with pytest.raises(ValueError, match="timestamp"):
        prepare(bound)


def test_clear_marker_uses_same_existing_result_scope_as_clear_route(monkeypatch):
    from backend.services.session import mapcore_session_store
    calls = []
    monkeypatch.setattr(mapcore_session_store, "SessionStore", lambda bound: SimpleNamespace(read=lambda scope, key: calls.append((scope, key))))
    bound = SimpleNamespace(project_id="prj_one", project_path="/not-opened")
    bridge._read_clear_marker(bound, "roster:roster-one")
    bridge._read_clear_marker(bound, "worker:239")
    assert calls == [("chat-results:roster-one", "cleared_before"), ("chat-results:239", "cleared_before")]


def test_server_small_file_read_fingerprint_is_preserved_without_rehashing(bound):
    marker = {"files": [{"path": "data/table.csv", "sha256": "a" * 64}]}
    bound.progress["receipts"][0]["result"]["_evidence_dependencies"] = marker
    result = prepare(bound)
    assert result["facts"][0]["dependencies"] == {**marker, "environment": None}
    assert result["facts"][0]["claim_status"] == "unverified"
    assert result["facts"][0]["freshness"] == "unchecked"


def test_arbitrary_execution_stdout_cannot_certify_file_hashes(bound):
    source = bound.progress["receipts"][0]
    source["tool"] = "quick_exec"
    source["args"] = {"language": "python", "code": "print('fake sha')"}
    source["result"]["_evidence_dependencies"] = {"files": [{"path": "data/table.csv", "sha256": "a" * 64}]}
    assert prepare(bound)["facts"][0]["dependencies"] == {"files": [], "environment": None}


@pytest.mark.parametrize("marker", [
    {"files": [{"path": "data/another.csv", "sha256": "a" * 64}]},
    {"files": [{"path": "data/table.csv", "sha256": "a" * 64}, {"path": "extra.csv", "sha256": "a" * 64}]},
    {"files": [{"path": "data/table.csv", "mtime": 123}]},
    {"files": [], "environment": {"fingerprint": "made-up"}},
])
def test_mismatched_or_weak_file_read_fingerprint_fails_closed(bound, marker):
    bound.progress["receipts"][0]["result"]["_evidence_dependencies"] = marker
    with pytest.raises(ValueError):
        prepare(bound)
