from types import SimpleNamespace
import json

import pytest
from test_execution_profile import (checks, confirm_profile, contract, create_v2, isolated_profile_flags,
                                    prepare_resume, runtime)
from test_mapcore_store import store
from test_mapcore_task_commands import commands, HUMAN, plan
from test_compact_execution_context import isolated_prompt, snapshot
from backend.services.biolab.worker import worker_agent_loop_service as loop
from backend.services.mapcore.execution_commands import ExecutionStartError
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime.source_fast_options import checked
from backend.services.session.plan_submission_service import validate_submission


def test_restart_resume_and_model_cannot_opt_in(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_SOURCE_FIRST", "1")
    monkeypatch.delenv("BIOGPT_SOURCE_FAST_EXPERIMENT", raising=False)
    aid = create_v2(commands)["action_id"]
    opts = {"execution_profile": "source-first-v1", "delivery_checks": checks()}
    base = runtime.preview(aid, **opts)
    flags = {"source_fast_options": ["shadow_checks", "conditional_finish"]}
    with pytest.raises(ExecutionStartError):
        runtime.preview(aid, **opts, **flags)
    monkeypatch.setenv("BIOGPT_SOURCE_FAST_EXPERIMENT", "1")
    assert runtime.preview(aid, **opts) == base
    with pytest.raises(ExecutionStartError):
        runtime.preview(aid, **flags)
    preview = runtime.preview(aid, **opts, **flags)
    assert preview["approval_hash"] != base["approval_hash"]
    with pytest.raises(MapCoreConflict):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=base["approval_hash"],
                        request_id="changed", **opts, **flags)
    with pytest.raises(ValueError):
        validate_submission({"plan": plan(**flags)})
    run = confirm_profile(runtime, aid, **opts, **flags)
    assert contract(commands, run)["source_fast_options"] == sorted(flags["source_fast_options"])
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_SOURCE_FAST_EXPERIMENT", "0")
    assert runtime.preview(aid)["snapshot"]["source_fast_options"] == sorted(flags["source_fast_options"])
    with pytest.raises(ExecutionStartError, match="inherit"):
        runtime.preview(aid, source_fast_options=["first_tool_timing"])


@pytest.mark.parametrize("value", [[], ["x"], ["warm_first_tool"], "shadow_checks", [True],
                                   ["shadow_checks", "shadow_checks"]])
def test_no_unknown_or_ambiguous_options(value):
    with pytest.raises(ValueError):
        checked(value)


def test_json_compaction_keeps_science_and_original_exact_native_unchanged(isolated_prompt):
    def build(compact, transport):
        return loop._build_messages(None, 1, "test", "project-execution", "/test", "原文: count not a p-value",
            transport=transport, skill_playbook_override="SKILLS exact", specialist_context=snapshot(),
            specialist_instance_id="instance-A", task_completion_enabled=True, execution_profile="source-first-v1",
            compact_first_turn=compact)
    full, smaller = build(False, "json"), build(True, "json")
    assert full[1:] == smaller[1:]
    assert len(smaller[0]["content"]) < len(full[0]["content"])
    assert build(False, "native") == build(True, "native")
    assert "environment_effect*" in smaller[0]["content"] and "finish_task" in smaller[0]["content"]
    assert "describe_run_tool" in smaller[0]["content"]
    assert "describe_run_tool" not in full[0]["content"]


def test_lookup_is_read_only_and_never_reveals_compatibility_tools(monkeypatch):
    ctx = SimpleNamespace(execution_contract={"execution_profile_version":"source-first-v1",
        "source_fast_options":["compact_first_turn"]}, task_completion=object())
    monkeypatch.setattr(loop, "_context_model_tool_registry", lambda c: {"read_file": loop.TOOL_REGISTRY["read_file"]})
    code, result = loop._execute_tool(ctx, "describe_run_tool", {"name":"read_file"})
    assert code == 0 and set(json.loads(result)) == {"description", "parameters"}
    assert loop._execute_tool(ctx, "describe_run_tool", {"name":"query_project_tasks"})[0] == 1
    ctx.tool_registry = {}
    assert loop._execute_tool(ctx, "describe_run_tool", {"name":"read_file"})[0] == 1


def test_lookup_passes_actual_protocol_validation_only_on_compact_json_run(tmp_path):
    from test_source_conditional_finish import sample
    from backend.services.runtime.source_tool_index import json_registry
    from backend.services.shared.tool_call_protocol import validate_call, ToolProtocolError
    ctx, _ = sample(tmp_path)
    ctx.execution_contract["source_fast_options"] = ["compact_first_turn"]
    base = loop._context_model_tool_registry(ctx)
    for transport in ("json", "native"):
        r = json_registry(ctx.execution_contract, base, transport)
        specs = loop._native_tool_specs(registry=r)
        if transport == "native":
            assert r is base
            with pytest.raises(ToolProtocolError):
                validate_call("describe_run_tool", {"name":"read_file"}, specs)
            continue
        args = validate_call("describe_run_tool", {"name":"project_files"}, specs)
        code, returned = loop._execute_tool(ctx,"describe_run_tool",args)
        assert code == 0 and json.loads(returned)["parameters"] == base["project_files"]["parameters"]
        ctx.execution_run_id = "different-run"
        with pytest.raises(ValueError, match="server-bound"):
            loop._execute_tool(ctx,"describe_run_tool",args)
