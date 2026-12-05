from copy import deepcopy
import hashlib
import json
import os

import pytest
from test_source_first_verification import case
from test_mapcore_planning_adapters import live, store
from backend.services.runtime import source_shadow as shadow


EXAMPLES = [
    ("latest_count", dict(id="id", revision="rev", field="status", equals="yes"),
     b"id,rev,status\na,2,no\na,1,yes\nb,1,yes\n", 1),
    ("pooled_fraction", dict(numerator="n", denominator="d"), b"n,d\n1,1\n1,7\n", 0.25),
    ("paired_median_change", dict(id="id", visit="t", baseline="a", followup="b", value="x"),
     b"id,t,x\na,b,10\nb,a,0\na,a,6\nb,b,4\nc,a,10\nc,b,10\n", 4),
]


def setup(tmp, mp, op, cols, raw, answer):
    files, c, receipt = case(tmp, source="A separately confirmed arithmetic request", answer=answer)
    path = "inputs/raw.csv"
    dest = tmp / path
    dest.parent.mkdir(exist_ok=True)
    dest.write_bytes(raw)
    spec = {"operator": op, "columns": cols, "places": None,
            "input":{"path":path, "bytes":len(raw), "sha256":hashlib.sha256(raw).hexdigest()}}
    p = tmp.parent / (tmp.name + "-operator-registry.json")
    p.write_text(json.dumps({"schema":"source-shadow-registry-v1",
        "sources":{hashlib.sha256(c["source_request"].encode()).hexdigest():spec}}))
    mp.setenv("BIOGPT_SOURCE_SHADOW_REGISTRY", str(p))
    return files, c, receipt, {path: True}


@pytest.mark.parametrize(("op","cols","raw","answer"), EXAMPLES)
@pytest.mark.parametrize("wrong", [False, True])
def test_independent_input_not_executor_table_or_score(tmp_path, monkeypatch, op, cols, raw, answer, wrong):
    args = setup(tmp_path, monkeypatch, op, cols, raw, answer + int(wrong))
    before = deepcopy(args[1:])
    assert shadow.observe(*args) == ("would_differ" if wrong else "would_match", op, "independent_recalculation")
    assert args[1:] == before


@pytest.mark.parametrize("change", ["scope","digest","symlink","hardlink","human","no_spec","other_run"])
def test_ambiguous_or_changed_provenance_abstains(tmp_path, monkeypatch, change):
    files,c,receipt,inputs = setup(tmp_path, monkeypatch, *EXAMPLES[1])
    p = tmp_path / "inputs/raw.csv"
    if change == "scope": inputs.clear()
    if change == "digest": p.write_bytes(b"n,d\n1,8\n")
    if change in ("symlink","hardlink"):
        q = p.with_suffix(".other")
        p.rename(q)
        if change == "symlink": p.symlink_to(q)
        else: os.link(q,p)
    if change == "human": c["requirement_evidence"] = [{"origin":"human_form","text":"Apply another filter."}]
    if change == "no_spec": c["source_request"] += " changed"
    if change == "other_run": receipt["execution_run_id"] += "2"
    assert shadow.observe(files,c,receipt,inputs)[0] == "abstain"


@pytest.mark.parametrize(("index","raw"), [(0,b"id,rev,status\na,1,yes\na,1,no\n"),
    (1,b"n,d\n0,0\n"), (2,b"id,t,x\na,b,3\n")])
def test_ill_defined_scientific_calculations_not_matches(index,raw):
    op,cols,*_ = EXAMPLES[index]
    with pytest.raises((ValueError,ArithmeticError)):
        shadow.calculate({"operator":op, "columns":cols},raw)


@pytest.mark.parametrize("actual", ["passed","failed"])
@pytest.mark.usefixtures("historical_publication_policy")
def test_shadow_failure_never_changes_authoritative_verdict_or_publication(live,monkeypatch,actual):
    from pathlib import Path
    import test_source_first_publication as h
    from test_execution_profile import confirm_profile
    from backend.services.runtime import mapcore_acceptance
    monkeypatch.setenv("BIOGPT_SOURCE_FAST_EXPERIMENT","1")
    monkeypatch.setattr(h, "confirm_profile", lambda r, aid, **kw:
        confirm_profile(r,aid,source_fast_options=["shadow_checks"],**kw))
    bound,aid,rid,c = h.setup_run(live,monkeypatch,"How many patients?" if actual=="passed" else "How many eligible patients?")
    monkeypatch.setattr(mapcore_acceptance,"request_acceptance_turn",lambda *_:'{"verdict":"fail","detail":"Eligibility unsupported."}')
    seen = []
    def broken(*args):
        check = bound.store.get_entity(bound.project_id,"execution_run",aid+":"+rid)["payload"]["acceptance_check"]
        seen.append(check["status"])
        raise RuntimeError("Shadow service unavailable")
    monkeypatch.setattr(shadow,"trace_after_verdict",broken)
    check,_ = h.perform(bound,aid,rid,c)
    assert seen == [actual] and check["status"] == actual
    assert not any("shadow" in k for k in check)
    assert (Path(bound.project_path)/c["result_output_dir"]/"report.md").exists() == (actual=="passed")


@pytest.mark.parametrize("second,shadow_status", [("no","would_match"), ("yes","would_differ")])
def test_real_run_records_independent_disagreement_without_editing_answer(live,monkeypatch,second,shadow_status):
    from pathlib import Path
    import test_source_first_publication as h
    from test_execution_profile import confirm_profile
    from backend.services.runtime import mapcore_acceptance
    from backend.services.shared import performance_trace
    root = Path(live[0])
    source = "How many patients have eligible=yes on their latest numeric revision in raw/input.csv?"
    raw = f"id,rev,eligible\nA,1,no\nA,2,yes\nB,1,{second}\n".encode()
    (root/"raw/input.csv").write_bytes(raw)
    mp_file = root.parent/"human-approved-shadow-registry.json"
    spec = {"input":{"path":"raw/input.csv","bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()},
            "operator":"latest_count","columns":dict(id="id",revision="rev",field="eligible",equals="yes"),
            "places":None}
    mp_file.write_text(json.dumps({"schema":"source-shadow-registry-v1","sources":{
        hashlib.sha256(source.encode()).hexdigest():spec}}))
    monkeypatch.setenv("BIOGPT_SOURCE_SHADOW_REGISTRY",str(mp_file))
    monkeypatch.setenv("BIOGPT_SOURCE_FAST_EXPERIMENT","1")
    monkeypatch.setattr(h,"confirm_profile",lambda r,aid,**kw:
        confirm_profile(r,aid,source_fast_options=["shadow_checks"],**kw))
    bound,aid,rid,c = h.setup_run(live,monkeypatch,source)
    def review(*args):
        assert "source-shadow-registry" not in args[-1] and "would_differ" not in args[-1]
        return json.dumps({"verdict":"pass","detail":"Fixture verdict.","evidence_path":c["output_dir"]+"/report.md",
                           "evidence_quote":"Observed a single patient A."})
    monkeypatch.setattr(mapcore_acceptance,"request_acceptance_turn",review)
    rows = []
    original = performance_trace.record_event
    def spy(name,**fields):
        if name == "source_fast.shadow": rows.append(fields)
        return original(name,**fields)
    monkeypatch.setattr(performance_trace,"record_event",spy)
    check,_ = h.perform(bound,aid,rid,c)
    assert check["status"] == "passed"
    assert rows == [dict(phase="latest_count",reason="independent_recalculation",status=shadow_status,review_status="passed")]
    assert json.loads((root/c["result_output_dir"]/"final_answer.json").read_bytes()) == {"answer":1}
