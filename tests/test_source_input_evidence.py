"""Offline input witnesses, fabricated quotations, and real File Service publication."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

import pytest

from backend.services.runtime.source_input_evidence import (
    build_input_evidence, citations, recheck_input_evidence, validate_input_evidence,
)
from backend.services.runtime.source_first_verification import verify_source_first
from test_source_first_verification import case
from test_mapcore_planning_adapters import live, store


def packet(tmp_path):
    files, contract, completion = case(tmp_path, source="Summarize eligible patients, not visits.")
    root = tmp_path / "inputs"
    root.mkdir()
    (root / "methods.txt").write_text("Use stable patient IDs. Exclude draft visits.\n", encoding="utf-8")
    (root / "data.csv").write_text("patient,visit\nA,1\nA,2\n", encoding="utf-8")
    contract.update(raw_inputs=[{"input": "./inputs"}], input_refs=[])
    receipt = verify_source_first(files, contract, completion)
    return files, contract, completion, receipt


def test_host_supplies_input_bytes_not_report_claims(tmp_path):
    f, c, _, receipt = packet(tmp_path)
    e = build_input_evidence(f, c, receipt,
        requested=[{"path": "inputs/methods.txt", "quote": "Exclude draft visits."}])
    assert "A,2" in e["verified_input_excerpts"]["inputs/data.csv"]
    assert e["verified_citations"][0]["quote"] == "Exclude draft visits."
    assert e["files"][0]["sha256"] == hashlib.sha256((tmp_path / e["files"][0]["path"]).read_bytes()).hexdigest()
    assert validate_input_evidence(c, receipt, e) == e
    assert e["scientific_validation"] is False
    recheck_input_evidence(f, c, receipt, e)


@pytest.mark.parametrize("path", ["../secret.txt", "/etc/passwd", "inputs/../../secret.txt", ".biolab/config.json", "other/notes.txt"])
def test_citation_cannot_expand_read_scope(tmp_path, path):
    f, c, _, receipt = packet(tmp_path)
    with pytest.raises(ValueError):
        build_input_evidence(f, c, receipt, requested=[{"path": path, "quote": "secret"}])


def test_wrong_quote_rejected_in_existing_finish_call(tmp_path):
    f, c, m, _ = packet(tmp_path)
    with pytest.raises(ValueError, match="not present verbatim"):
        verify_source_first(f, c, m, submission={"input_citations": [{"path": "inputs/methods.txt", "quote": "Include drafts."}]})
    r = verify_source_first(f, c, m, submission={"input_citations": [{"path": "inputs/methods.txt", "quote": "Exclude draft visits."}]})
    assert r["input_citations"][0]["sha256"] == hashlib.sha256((tmp_path/"inputs/methods.txt").read_bytes()).hexdigest()


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_links_never_become_trusted_source(tmp_path, link):
    f, c, _, r = packet(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("do not expose")
    p = tmp_path / "inputs/linked.txt"
    if link == "symlink":
        p.symlink_to(outside)
    else:
        os.link(outside, p)
    with pytest.raises(ValueError):
        build_input_evidence(f, c, r, requested=[{"path": "inputs/linked.txt", "quote": "do not expose"}])


def test_changed_input_cannot_survive_review_or_restore(tmp_path):
    from backend.services.files.mapcore_content import raw_input_snapshot
    f, c, _, r = packet(tmp_path)
    snap = raw_input_snapshot(f, c)
    e = build_input_evidence(f, c, r, snapshot=snap)
    (tmp_path/"inputs/data.csv").write_text("patient,visit\nB,3\n")
    with pytest.raises(ValueError, match="changed after review"):
        recheck_input_evidence(f, c, r, e)
    with pytest.raises(ValueError, match="launch snapshot"):
        build_input_evidence(f, c, r, snapshot=snap)
    modified = deepcopy(e)
    modified["verified_input_excerpts"]["inputs/data.csv"] = "fabricated"
    with pytest.raises(ValueError):
        validate_input_evidence(c, r, modified)
    with pytest.raises(ValueError):
        validate_input_evidence({**c, "execution_run_id": "different-run"}, r, e)


def test_large_binary_and_budget_limits_are_disclosed_not_fabricated(tmp_path):
    from backend.services.runtime import source_input_evidence as mod
    f, c, _, r = packet(tmp_path)
    (tmp_path/"inputs/binary.txt").write_bytes(b"binary\x00data")
    (tmp_path/"inputs/large.csv").write_bytes(b"x" * (mod.MAX_FILE_BYTES + 1))
    e = build_input_evidence(f, c, r)
    assert "inputs/large.csv" not in e["verified_input_excerpts"]
    assert "inputs/binary.txt" not in e["verified_input_excerpts"]
    assert any(x["path"] == "inputs/large.csv" for x in e["omitted"])
    assert sum(map(len, e["verified_input_excerpts"].values())) <= mod.MAX_PREVIEW_CHARS


def test_small_input_table_is_not_needlessly_cut_at_old_prefix_limit(tmp_path):
    f, c, _, r = packet(tmp_path)
    text = "patient,visit\n" + "".join(f"patient_{i:04d},{i}\n" for i in range(400))
    assert 4000 < len(text) < 32000
    (tmp_path/"inputs/data.csv").write_text(text)
    e = build_input_evidence(f, c, r)
    assert e["verified_input_excerpts"]["inputs/data.csv"] == text
    assert next(row for row in e["files"] if row["path"] == "inputs/data.csv")["complete_preview"] is True


def test_directory_discovery_counts_empty_directories_too(tmp_path, monkeypatch):
    from backend.services.runtime import source_input_evidence as mod
    f, c, m, _ = packet(tmp_path)
    for i in range(8):
        for j in range(8):
            (tmp_path/f"emptydirs/d{i}/d{j}").mkdir(parents=True)
    c["raw_inputs"] = [{"input":"emptydirs"}]
    r = verify_source_first(f, c, m)
    fs = f._filesystem()
    ordinary = fs.ordinary_path
    visited = []

    def track(path):
        visited.append(path)
        return ordinary(path)

    monkeypatch.setattr(mod, "MAX_ENTRIES", 4)
    monkeypatch.setattr(fs, "ordinary_path", track)
    monkeypatch.setattr(f, "_filesystem", lambda:fs)
    e = build_input_evidence(f, c, r)
    assert len(visited) == 4
    assert e["omitted"] and not e["files"]


@pytest.mark.usefixtures("historical_publication_policy")
def test_real_publication_persists_verified_input_witness(live, monkeypatch):
    from test_source_first_publication import setup_run, perform
    from backend.services.runtime import mapcore_acceptance
    from backend.services.runtime.source_first_gate import require_saved_source_check
    bound, aid, rid, c = setup_run(live, monkeypatch, "Summarize eligible patients using stable IDs.")
    seen = []
    def review(_bound, _aid, _rid, _transport, prompt):
        data = json.loads(prompt[prompt.index("\n{")+1:])
        inputs = data["verified_input_evidence"]
        seen.append(inputs)
        path = next(iter(inputs["verified_input_excerpts"]))
        return json.dumps({"verdict": "pass", "detail": "Checked original input, not only generated claims.",
            "evidence_path": path, "evidence_quote": inputs["verified_input_excerpts"][path][:100]})
    monkeypatch.setattr(mapcore_acceptance, "request_acceptance_turn", review)
    check, _ = perform(bound, aid, rid, c)
    assert check["status"] == "passed" and len(seen) == 1
    assert check["source_input_evidence"] == seen[0]
    assert check["source_review"]["input_evidence_sha256"] == seen[0]["sha256"]
    require_saved_source_check(c, check)
    for key in ("source_input_evidence",):
        bad = deepcopy(check);bad.pop(key)
        with pytest.raises((ValueError, RuntimeError)):
            require_saved_source_check(c, bad)
