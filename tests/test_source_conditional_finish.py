"""Real checked bytes, isolated Runs and untrusted tool arguments; no live project."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.biolab.worker import worker_agent_loop_service as worker
from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
from backend.services.runtime import mapcore_acceptance, mapcore_runner
from backend.services.runtime.mapcore_execution_bridge import RuntimeClaim
from backend.services.runtime.source_conditional_finish import targets, verified_summary
from backend.services.runtime.source_first_verification import verify_source_first
from test_mapcore_planning_adapters import live, store
from test_source_first_verification import ANSWER, TABLE, case
from test_source_first_publication import setup_run


def bind(c, control, callback):
    return SimpleNamespace(execution_contract=c, protect_project=True, task_completion=control,
        conditional_finish_summary=callback, should_pause=lambda: False, should_stop=lambda: False,
        execution_project_id="isolated", execution_run_id=c["execution_run_id"],
        specialist_instance_id=c["specialist_instance_id"],
        execution_claim=RuntimeClaim(c["action_id"], c["execution_run_id"], "runner", "x"*48))


def sample(tmp, **opts):
    fs, c, m = case(tmp, **opts)
    c.update(plan={"expected_outputs": [ANSWER, TABLE]}, specialist_instance_id="robin",
             source_fast_options=["conditional_finish"])
    control = TaskCompletionControl(lambda p: m, source_verifier=lambda m,s: verify_source_first(fs,c,m,submission=s))
    return bind(c, control, lambda m: verified_summary(fs,c,m)), m


ARGS = dict(language="python", content="print(123)", path="analysis.py", environment_effect="none",
            finish_if_verified=True)


def mock_shell(monkeypatch, *, after=lambda: None, code=0):
    events = []
    monkeypatch.setattr(worker, "_tool_write_file", lambda *_: (events.append("write") or (0,"ok")))
    def execute(*_):
        events.append("run")
        after()
        return code, '{"accepted":true,"answer":999}'  # NEVER the source of the answer!
    monkeypatch.setattr(worker, "_tool_run_shell", execute)
    return events


@pytest.mark.parametrize("stop", ["pause","cancel","parallel","legacy","unbound","format","env","studio"])
def test_rejected_before_any_write(tmp_path, monkeypatch, stop):
    ctx, _ = sample(tmp_path)
    args = dict(ARGS)
    if stop == "pause": ctx.should_pause = lambda: True
    if stop == "cancel": ctx.should_stop = lambda: True
    if stop == "parallel": ctx.task_completion_batch_allowed = False
    if stop == "legacy": ctx.execution_contract.pop("source_fast_options")
    if stop == "unbound": ctx.execution_run_id = "another-run"
    if stop == "format":
        ctx.task_completion.delivery_path = ANSWER
        ctx.task_completion.format_only_stamps = {}
    if stop == "env": args["environment_effect"] = "changed"
    if stop == "studio": ctx.tool_registry = {"write_and_run":worker.TOOL_REGISTRY["write_and_run"]}
    events = mock_shell(monkeypatch)
    assert worker._execute_tool(ctx,"write_and_run",args)[0] != 0
    assert not events and ctx.task_completion.receipt is None


@pytest.mark.parametrize("when", ["after_script","after_verify","false_success","nonzero","cross_run"])
def test_no_false_completion_on_pause_failure_or_stale_bytes(tmp_path,monkeypatch,when):
    ctx, m = sample(tmp_path,source="Compute the frequency ratio.",table=b"value\n4\n")
    def after():
        if when == "after_script": ctx.should_pause = lambda: True
        if when == "false_success": (tmp_path / m["verified_outputs"][1]["path"]).write_text("value\n999\n")
        if when == "cross_run": m["execution_run_id"] = "old"
    if when == "after_verify":
        original = ctx.conditional_finish_summary
        def callback(m):
            result = original(m)
            ctx.should_stop = lambda: True
            return result
        ctx.conditional_finish_summary = callback
    events = mock_shell(monkeypatch,after=after,code=1 if when == "nonzero" else 0)
    code, text = worker._execute_tool(ctx,"write_and_run",ARGS)
    r = json.loads(text)
    assert events == ["write","run"] and ctx.task_completion.receipt is None
    if when == "nonzero": assert code == 1 and "conditional_finish" not in r
    else: assert code == 0 and not r["conditional_finish"]["accepted"] and r["conditional_finish"]["retry_scope"] == "same_run"


@pytest.mark.parametrize("table", [b"value\n4\n9\n", b"role,value\nprimary,4\nprimary,9\n", b"value\n9\n"])
def test_cannot_pick_sensitivity_or_match_by_answer_only(tmp_path,monkeypatch,table):
    ctx,_ = sample(tmp_path, source="Compute the frequency ratio.", table=table)
    events = mock_shell(monkeypatch)
    _, text = worker._execute_tool(ctx,"write_and_run",ARGS)
    assert not json.loads(text)["conditional_finish"]["accepted"] and ctx.task_completion.receipt is None
    assert ctx.task_completion.rejections == 0
    # Explicit finish can use the existing bytes, NOT skip the outstanding semantic review.
    assert worker._execute_tool(ctx,"finish_task",{"status":"completed", "summary":"Unresolved comparison",
        "outputs":[ANSWER,TABLE],"limitations":["Review main result selection"]})[0] == 0
    assert ctx.task_completion.receipt["source_first_receipt"]["review_required"] and events == ["write","run"]


def test_schema_not_leaked_and_malformed_answer_enters_existing_pinned_repair(tmp_path,monkeypatch):
    ctx, _ = sample(tmp_path, answer="4")
    assert targets(ctx.execution_contract) is None
    assert not worker._offers_conditional(worker._context_model_tool_registry(ctx))
    ctx.execution_contract["delivery_checks"]["json_schema"]["properties"]["answer"]["type"] = "number"
    assert worker._offers_conditional(worker._context_model_tool_registry(ctx))
    ctx.task_completion.delivery_path = ctx.execution_contract["output_dir"] + "/" + ANSWER
    events = mock_shell(monkeypatch)
    _, text = worker._execute_tool(ctx,"write_and_run",ARGS)
    assert json.loads(text)["conditional_finish"]["issues"][0]["code"] == "delivery_shape"
    assert ctx.task_completion.format_only_stamps is not None
    assert worker._execute_tool(ctx,"write_and_run",ARGS)[0] == 1 and events == ["write","run"]
    del ctx.execution_contract["source_fast_options"]
    assert not worker._offers_conditional(worker._context_model_tool_registry(ctx))


@pytest.mark.parametrize("transport", ["native", "json"])
def test_model_loop_finishes_on_script_not_a_second_model_request(tmp_path,monkeypatch,transport):
    ctx, _ = sample(tmp_path,source="Compute the frequency ratio.",table=b"role,value\nprimary,4\nsensitivity,40\n")
    ctx.project_write_roots = [ctx.execution_contract["output_dir"]]
    calls, observed = [], []
    class Model:
        def __call__(self, messages, *, use_tools):
            assert not calls, "a successful conditional finish should not request another model turn"
            assert any("finish_if_verified" in m["content"] for m in messages)
            calls.append("model")
            if use_tools:
                return "", [SimpleNamespace(id="script1", function=SimpleNamespace(
                    name="write_and_run",arguments=json.dumps(ARGS)))]
            return json.dumps({"tool":"write_and_run","args":ARGS}), None
    monkeypatch.setattr(worker, "_build_messages",lambda *_a,**_kw: [])
    events = mock_shell(monkeypatch)
    reply, trace, stopped, _ = worker._run_loop(completer=Model(),transport=transport,
        worker_id=1,worker=None,user_message="Compute the frequency ratio.",roster_entry_id="r1",
        mode="project-execution",project_path=str(tmp_path),ctx=ctx,max_steps=3,
        on_progress=lambda _:None,on_tool_event=lambda phase,r:observed.append(phase),
        should_stop=lambda:False,specialist_context={})
    assert not stopped and reply == "4" and events == ["write","run"] and calls == ["model"]
    assert len(trace) == 1 and observed == ["started","completed"]
    assert ctx.task_completion.receipt["source_first_receipt"]["review_required"] is True


def test_real_file_service_exit_acceptance_and_publication_after_one_script(live,monkeypatch):
    from backend.services.runtime import execution_profile
    # Create a new disposable Run with the same opt-in admission as a benchmark driver.
    import test_source_first_publication as helpers
    from test_execution_profile import confirm_profile
    monkeypatch.setenv("BIOGPT_SOURCE_FAST_EXPERIMENT","1")
    monkeypatch.setattr(helpers, "confirm_profile", lambda r, aid, **kw: confirm_profile(
        r,aid,source_fast_options=["conditional_finish"], **kw))
    bound, aid, rid, contract = setup_run(live,monkeypatch,"How many patients?")
    assert execution_profile.is_source_first_contract(contract)
    monkeypatch.setattr(mapcore_acceptance,"request_acceptance_turn",lambda *_a,**_k: pytest.fail("unexpected model review"))
    script = "from pathlib import Path\nimport json\nanswer=len({'A', 'A'})\nPath('final_answer.json').write_text(json.dumps({'answer':answer}))\nPath('numeric_results.csv').write_text('patient_count\\n%d\\n'%answer)\nPath('report.md').write_text('One distinct patient A.')"
    events = []
    def loop(**kw):
        work = Path(bound.project_path)/contract["output_dir"]
        control = TaskCompletionControl(kw["completion_verifier"],source_verifier=kw["gateway_context"]["_verify_source_finish"])
        ctx = bind(contract,control,kw["gateway_context"]["_conditional_finish_summary"])
        def write(_,args):
            (work/args["path"]).write_text(args["content"])
            return 0,"saved"
        def execute(*_):
            r = subprocess.run([sys.executable,"analysis.py"],cwd=work,check=False,capture_output=True,text=True)
            events.append("run")
            return r.returncode,r.stdout+r.stderr
        monkeypatch.setattr(worker,"_tool_write_file",write)
        monkeypatch.setattr(worker,"_tool_run_shell",execute)
        code, result = worker._execute_tool(ctx,"write_and_run",{**ARGS,"content":script})
        assert code == 0 and json.loads(result)["conditional_finish"]["accepted"]
        assert control.receipt["summary"] == "1"
        return {"success":True,"reply":control.result_summary(),"task_completion":control.receipt}
    mapcore_runner.run_one(bound.project_path,aid,rid,loop=loop,stop_process=lambda *_: True)
    run = bound.store.get_entity(bound.project_id,"execution_run",aid+":"+rid)["payload"]
    assert events == ["run"] and run["acceptance_check"]["status"] == "passed"
    assert (Path(bound.project_path)/contract["result_output_dir"]/"numeric_results.csv").read_text() == "patient_count\n1\n"
