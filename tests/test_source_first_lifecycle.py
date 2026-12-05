"""Source-first must not grant lifecycle or filesystem authority. Disposable SQLite projects."""
import json
from pathlib import Path

import pytest

from test_execution_profile import checks, confirm_profile
from test_mapcore_execution import OWNER, TOKEN, checkpoint, claim, control, finish, start, tool
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import HUMAN, SPECIALIST
from test_source_first_publication import setup_run
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime import mapcore_acceptance, mapcore_runner
from backend.services.runtime.lean_execution import build_lean_plan
from backend.services.runtime.source_first_verification import validate_source_receipt, verify_source_first
from backend.services.runtime.task_run_cancel_service import finalize


def named_run(aid, rid):
    return {"action_id": aid, "execution_run_id": rid}


def results(root, contract):
    folder = Path(root) / contract["output_dir"]
    folder.mkdir(parents=True, exist_ok=True)
    data = {"report.md": "Counted one distinct patient.", "numeric_results.csv": "patient_count\n1\n",
            "final_answer.json": '{"answer":1}'}
    for path, text in data.items():
        (folder / path).write_text(text)
    return list(data)


def test_pausing_waits_for_live_call_continue_keeps_run_resume_checkpoint_rejects_stale_owner(live, monkeypatch):
    bound, aid, rid, c = setup_run(live, monkeypatch, "How many patients?")
    rt = bound.executions()
    r = named_run(aid, rid)
    claim(rt,r)
    start(rt,r)
    tool(rt,r,"started")
    paused = control(rt,r,"pause")
    ack = dict(owner=OWNER, token=TOKEN, pause_token=paused["pause_token"])
    with pytest.raises(ValueError, match="Tool Call"):
        rt.acknowledge_pause(aid, rid, request_id="premature", **ack)
    tool(rt,r,"completed",exit_code=0,result="Read observed counts")
    assert rt.acknowledge_pause(aid,rid,request_id="safe",**ack)["status"] == "paused"
    assert control(rt,r,"resume",version=1,request="continue")["execution_run_id"] == rid
    cp = checkpoint(rt,r)
    finish(rt,r,outcome="interrupted")
    rt.prepare_attempt(aid, actor=HUMAN, expected_version=1, mode="resume", request_id="prepare-new")
    resumed = confirm_profile(rt,aid,request="new")
    assert resumed["execution_run_id"] != rid
    claim(rt,resumed,request="new-claim")
    fresh = rt.contract(aid,resumed["execution_run_id"],owner=OWNER,token=TOKEN)
    assert fresh["execution_profile_version"] == c["execution_profile_version"] == "source-first-v1"
    assert fresh["base_execution_run_id"] == rid and fresh["checkpoint_ref"] == cp["checkpoint_ref"]
    with pytest.raises(MapCoreConflict):
        finish(rt,r,outcome="succeeded",request="stale-finish")
    assert rt.trace(aid,rid)["calls"][0]["result"] == "Read observed counts"


def test_parallel_owners_cannot_cross_finish_or_publish_and_cancel_only_its_own_workdir(live, monkeypatch):
    bound, aid, rid, first_contract = setup_run(live, monkeypatch, "How many patients?")
    root, tasks = live
    opts = {"execution_profile":"source-first-v1"}
    source = "Report the p-value."
    plan = build_lean_plan(title="Second isolated task", source_request=source, inputs=["raw/input.csv"],
        expected_outputs=["report.md","numeric_results.csv","final_answer.json"], **opts)
    bid = tasks.create(plan=plan, actor=SPECIALIST, worker_id=1, worker_type="analysis",
                       request_id="second-plan", source_request=source)["action_id"]
    rt, files = bound.executions(), bound.files()
    first = named_run(aid,rid)
    second = confirm_profile(rt,bid,request="confirm-b",delivery_checks=checks(),**opts)
    b_rid = second["execution_run_id"]
    assert claim(rt,first)["claimed"]
    start(rt,first)
    owner = {"owner":"other-owner", "token":"b"*48}
    assert claim(rt,second,request="claim-b",**owner)["claimed"]
    rt.started(bid,b_rid,dispatch_id="process-b",request_id="start-b",**owner)
    second_contract = rt.contract(bid,b_rid,**owner)
    first_paths = results(root,first_contract)
    second_paths = results(root,second_contract)
    before = (Path(root)/"raw/input.csv").read_bytes()
    first_completion = files.verify_run_completion(aid,rid,paths=first_paths)
    receipt = verify_source_first(files,first_contract,first_completion)
    second_completion = files.verify_run_completion(bid,b_rid,paths=second_paths)
    with pytest.raises(ValueError,match="does not bind"):
        validate_source_receipt(receipt,second_contract,second_completion)
    with pytest.raises(ValueError, match="another task/run"):
        files.verify_run_completion(bid,b_rid,paths=[first_contract["output_dir"]+"/report.md"])
    with pytest.raises((ValueError,MapCoreConflict)):
        finish(rt,second,request="cross-owner",outcome="succeeded")
    assert tasks.current(bid)[1]["status"] == "running"
    control(rt,first,"cancel-run",request="cancel-a")
    assert finalize(bound,aid,rid)["status"] == "stopping"
    finish(rt,first,request="ack-exit",outcome="interrupted")
    assert finalize(bound,aid,rid)["status"] == "awaiting_confirmation"
    assert tasks.current(bid)[1]["status"] == "running" and tasks.current(bid)[1]["execution_run_id"] == b_rid
    assert (Path(root)/second_contract["output_dir"]/"report.md").read_text() == "Counted one distinct patient."
    assert (Path(root)/"raw/input.csv").read_bytes() == before
    assert not (Path(root)/first_contract["result_output_dir"]/"report.md").exists()


@pytest.mark.usefixtures("historical_publication_policy")
def test_cancel_during_source_review_discards_even_valid_late_response(live,monkeypatch):
    bound, aid, rid, c = setup_run(live, monkeypatch, "Summarize the observations.")
    root = Path(bound.project_path)
    before = (root/"raw/input.csv").read_bytes()
    calls = []
    def loop(**kwargs):
        paths = results(root,c)
        control = TaskCompletionControl(kwargs["completion_verifier"],
            source_verifier=kwargs["gateway_context"]["_verify_source_finish"])
        assert control.finish({"outputs":paths,"summary":"One patient","status":"completed"})[0] == 0
        return {"success":True,"reply":"One patient","task_completion":control.receipt}
    def late_reply(b, a, r, transport, prompt):
        calls.append((a,r))
        state = b.tasks().current(a)[1]
        b.executions().control(a,r,actor=HUMAN,command="cancel-run",expected_control_version=state["control_version"],
                               request_id="cancel-during-source-review")
        return json.dumps({"verdict":"pass","detail":"Confirmed count.", "evidence_path":c["output_dir"]+"/report.md",
                           "evidence_quote":"Counted one distinct patient."})
    monkeypatch.setattr(mapcore_acceptance,"request_acceptance_turn",late_reply)
    mapcore_runner.run_one(bound.project_path,aid,rid,loop=loop,stop_process=lambda *_: True)
    assert calls == [(aid,rid)] and bound.tasks().current(aid)[1]["status"] == "awaiting_confirmation"
    assert not (root/c["result_output_dir"]/"report.md").exists()
    assert (root/"raw/input.csv").read_bytes() == before
