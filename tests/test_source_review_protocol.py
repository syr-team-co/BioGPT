import hashlib
import json
from copy import deepcopy

import pytest
from test_mapcore_planning_adapters import live, store

from backend.services.runtime.source_first_gate import _read_verdict
from backend.services.runtime.source_review_protocol import (
    citation, evidence_ids, review_with_citation_recovery,
)

ROOT = "outputs/T001/.work/p1/a1"
VIEWS = {ROOT + "/report.md": "Counted stable IDs, not visits.\r\nObserved 1 patient.",
         "inputs/methods.txt": "Exclude draft visits.\nUse stable patient IDs."}


def run(replies):
    prompts, snapshots = [], []
    it = iter(replies)

    def request(prompt):
        prompts.append(prompt)
        return next(it)

    outcome = review_with_citation_recovery("Read-only source review.", VIEWS, evidence_ids(VIEWS), ROOT,
        request, _read_verdict, record=lambda value:snapshots.append(deepcopy(value)))
    return outcome, prompts, snapshots


def verdict(**fields):
    return json.dumps({"verdict":"pass", "detail":"Checked stable IDs.", **fields})


@pytest.mark.parametrize("path", ["report.md", "./report.md", "/workspace/project_data/"+ROOT+"/report.md"])
def test_known_path_presentation_is_canonicalized_without_model_retry(path):
    result, prompts, audit = run([verdict(evidence_path=path, evidence_quote="Counted stable IDs, not visits.")])
    assert result["status"] == "passed" and len(prompts) == 1
    assert result["citation"]["evidence_path"] == ROOT+"/report.md"
    assert audit[-1]["attempts"][0]["raw_reply"]


def test_evidence_id_and_crlf_are_bound_to_exact_original_preview():
    ids = evidence_ids(VIEWS)
    eid = next(k for k,v in ids.items() if v == ROOT+"/report.md")
    result, prompts, _ = run([verdict(evidence_id=eid,
        evidence_quote="Counted stable IDs, not visits.\nObserved 1 patient.")])
    assert result["status"] == "passed" and len(prompts) == 1
    assert result["citation"]["evidence_quote"] in VIEWS[ROOT+"/report.md"]
    assert "\r\n" in result["citation"]["evidence_quote"]


def test_crlf_quote_ending_before_the_next_line_does_not_capture_an_extra_carriage_return():
    views = {"inputs/methods.txt":"Use A.\r\nUse B.\r\nUse C."}
    result, reason = citation({"evidence_id":"E1","evidence_quote":"Use A.\nUse B."},
                              views,evidence_ids(views),ROOT)
    assert reason is None and result["evidence_quote"] == "Use A.\r\nUse B."


def test_citation_only_repair_preserves_verdict_and_detail():
    ids = evidence_ids(VIEWS)
    eid = next(k for k,v in ids.items() if v == "inputs/methods.txt")
    raw = verdict(evidence_path="methods.txt", evidence_quote="Exclude drafts")
    result, prompts, audit = run([raw, json.dumps({"evidence_id":eid,"evidence_quote":"Exclude draft visits."})])
    assert result["status"] == "passed" and result["detail"] == "Checked stable IDs."
    assert len(prompts) == 2 and "Citation-only repair" in prompts[1]
    assert audit[-1]["attempts"][0]["status"] == "citation_mismatch"
    assert audit[-1]["attempts"][0]["raw_reply"] == raw
    assert any(s["attempts"][0]["status"] == "received" for s in audit)


@pytest.mark.parametrize("quote", ["Counted visits, not IDs.", "Counted stable IDs...Observed 1 patient.",
    "Exclude draft visits.\nCounted stable IDs, not visits."])
def test_paraphrase_ellipsis_and_cross_file_join_never_pass(quote):
    raw = verdict(evidence_path=ROOT+"/report.md", evidence_quote=quote)
    result, prompts, audit = run([raw, raw])
    assert result["status"] == "error" and len(prompts) == 2
    assert "no recomputation" in result["detail"]
    assert audit[-1]["attempts"][-1]["reason"] == "quote_not_in_selected_preview"


def test_failed_adjudication_is_not_turned_into_citation_retry():
    result, prompts, audit = run([json.dumps({"verdict":"fail","detail":"Wrong population."})])
    assert result == {"status":"failed","detail":"Wrong population."} and len(prompts) == 1
    assert audit[-1]["attempts"][0]["status"] == "rejected"


def test_citation_repair_cannot_change_the_adjudication():
    result, _, audit = run([verdict(evidence_path="bad", evidence_quote="bad"),
        verdict(evidence_path=ROOT+"/report.md", evidence_quote="Observed 1 patient.", detail="A different conclusion.")])
    assert result["status"] == "error"
    assert audit[-1]["attempts"][-1]["reason"] == "adjudication_changed_during_citation_repair"


def test_raw_invalid_reply_is_saved_before_rejection_and_safe_for_jsonb():
    raw = '{"verdict":"pass","detail":"bad\x00reply"}'
    result, _, snapshots = run([raw])
    assert result["status"] == "error"
    row = snapshots[-1]["attempts"][0]
    assert "\x00" not in json.dumps(row) and "\ufffd" in row["raw_reply"]
    assert row["raw_reply_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert row["raw_reply_sanitized"]


def test_escaped_invalid_unicode_detail_is_not_sent_to_postgres_text():
    result, _, audit = run([json.dumps({"verdict":"pass","detail":"\ud800"})])
    assert result["status"] == "error"
    assert audit[-1]["attempts"][0]["reason"] == "invalid_verdict_encoding"


@pytest.mark.parametrize("invalid", [[], {}, 1, None])
def test_invalid_verdict_type_is_a_recorded_protocol_error(invalid):
    result, _, audit = run([json.dumps({"verdict":invalid,"detail":"Invalid type."})])
    assert result["status"] == "error"
    assert audit[-1]["attempts"][0]["status"] == "protocol_error"


def test_conflicting_id_and_path_cannot_switch_the_selected_source():
    ids = evidence_ids(VIEWS)
    eid = next(k for k,v in ids.items() if v == "inputs/methods.txt")
    proof, reason = citation({"evidence_id":eid,"evidence_path":ROOT+"/report.md",
                             "evidence_quote":"Exclude draft visits."}, VIEWS, ids, ROOT)
    assert proof is None and reason == "evidence_id_path_conflict"


@pytest.mark.parametrize("repair_ok", [True, False])
@pytest.mark.usefixtures("historical_publication_policy")
def test_real_run_persists_raw_review_and_matching_diagnostics_even_on_failure(live, monkeypatch, repair_ok):
    from test_source_first_publication import setup_run, perform
    from backend.services.runtime import mapcore_acceptance
    from backend.services.session.mapcore_session_store import SessionStore
    bound, aid, rid, contract = setup_run(live, monkeypatch,"Summarize patients using stable IDs.")
    calls = []
    first = verdict(evidence_path="wrong-report.md",evidence_quote="invented citation")

    def review(_bound, _aid, _rid, _transport, prompt):
        calls.append(prompt)
        if len(calls) == 1 or not repair_ok:
            return first
        payload = json.loads(prompt.split("\n",1)[1])
        eid = next(k for k,p in payload["evidence_ids"].items() if p.endswith("/report.md"))
        return json.dumps({"evidence_id":eid,"evidence_quote":"Counted stable patient IDs, not visits."})

    monkeypatch.setattr(mapcore_acceptance,"request_acceptance_turn",review)
    check, _ = perform(bound,aid,rid,contract)
    assert check["status"] == ("passed" if repair_ok else "error")
    assert len(calls) == 2
    saved = SessionStore(bound).read("runtime:"+rid,"source_review_audit")
    assert saved["attempts"][0]["raw_reply"] == first
    assert saved["attempts"][0]["reason"] == "unknown_preview_path"
    assert contract["output_dir"]+"/report.md" in saved["verified_previews"]
    assert check["source_review_audit"]["attempts"] == saved["attempts"]
    assert "verified_previews" not in check["source_review_audit"]
    assert saved["execution_run_id"] == rid


@pytest.mark.parametrize("kind", ["openai_codex_oauth","claude_code"])
def test_review_uses_run_bound_native_session_and_three_attempt_budget(monkeypatch, kind):
    from types import SimpleNamespace
    from backend.services.runtime.mapcore_acceptance import request_acceptance_turn
    from backend.services.shared import openai_client_service
    from backend.services.biolab.worker import worker_agent_loop_service
    captured = []

    class Complete:
        def __init__(self,*args,**kw):
            captured.append(kw)
        def __call__(self,messages,**kw):
            assert not kw["use_tools"] and not kw["should_stop"]()
            return '{"verdict":"pass"}', None

    monkeypatch.setattr(openai_client_service,"resolve_openai_route",lambda *a,**kw:{
        "provider_type":kind,"client":object(),"model":"test-model"})
    monkeypatch.setattr(worker_agent_loop_service,"_OpenAICompleter",Complete)
    bound = SimpleNamespace(project_path="/private/isolated",tasks=lambda:SimpleNamespace(
        read_control=lambda aid:{"execution_run_id":"run","status":"reviewing"}))
    transport={"contract":{}}
    request_acceptance_turn(bound,"task","run",transport,"request one")
    request_acceptance_turn(bound,"task","run",transport,"citation repair")
    a,b=[v["request_options"] for v in captured]
    assert a["max_retries"] == b["max_retries"] == 3
    assert a["_syrbiogpt_session"]["host"]["kind"] == "verification"
    assert a["_syrbiogpt_session"]["scope"] != b["_syrbiogpt_session"]["scope"]
    if kind == "openai_codex_oauth":
        assert a["_syrbiogpt_total_timeout_seconds"] == 180


@pytest.mark.parametrize("transport_error", [False, True])
@pytest.mark.usefixtures("historical_publication_policy")
def test_failed_review_audit_is_retained_without_unsafe_jsonb_characters(live, monkeypatch, transport_error):
    from test_source_first_publication import setup_run, perform
    from backend.services.runtime import mapcore_acceptance
    bound, aid, rid, c = setup_run(live,monkeypatch,"Summarize patients using stable IDs.")
    raw = json.dumps({"verdict":"pass","detail":"bad\x00description"})

    def review(*args):
        if transport_error:
            raise RuntimeError("synthetic transport failure")
        return raw

    monkeypatch.setattr(mapcore_acceptance,"request_acceptance_turn",review)
    check, _ = perform(bound,aid,rid,c)
    assert check["status"] == "error"
    row = check["source_review_audit"]["attempts"][0]
    if transport_error:
        assert row["status"] == "transport_error"
    else:
        assert row["status"] == "protocol_error" and row["raw_reply"] == raw
