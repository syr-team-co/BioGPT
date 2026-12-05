"""Shared-kernel checks: synthetic adapters/tools only, no Docker or models."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from types import SimpleNamespace

import pytest

from backend.services.shared import agent_kernel as kernel
from backend.services.shared.tool_call_protocol import ToolProtocolError

SPEC = [{"type": "function", "function": {"name": "probe", "parameters": {
    "type": "object", "additionalProperties": False, "properties": {"x": {"type": "string"}}, "required": ["x"]}}}]


def driver(kind="run", identity="run-A", control=lambda: None):
    return kernel.ModelTurnDriver(kernel.KernelScope(kind, "/project", "Robin", identity),
                                  kernel.RUN_POLICY if kind == "run" else kernel.CHAT_POLICY,
                                  check_control=control)


@pytest.mark.parametrize("kind", ["chat", "run"])
@pytest.mark.parametrize("version,expected", [("legacy", False), ("shared-v1", True)])
def test_pinned_engine_is_independent_of_admission_flag(monkeypatch, kind, version, expected):
    for enabled in ("0", "1"):
        monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", enabled)
        assert kernel.engine_enabled(kind, version) is expected


def test_legacy_run_cannot_be_upgraded_by_chat_flag(monkeypatch):
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "1")
    assert not kernel.engine_enabled("run")
    assert kernel.engine_enabled("chat")
    monkeypatch.delenv("BIOGPT_AGENT_KERNEL_V2")
    assert not kernel.engine_enabled("chat")


@pytest.mark.parametrize("kind,version", [("task", None), ("run", "unknown"), ("chat", "unknown")])
def test_invalid_engine_does_not_silently_fallback(kind, version):
    with pytest.raises(ValueError):
        kernel.engine_enabled(kind, version)


@pytest.mark.parametrize("field,value", [("project", ""), ("specialist_id", " "), ("scope_id", "a\x00b"), ("scope_id", "x" * 4097)])
def test_scope_requires_server_bound_identity(field, value):
    args = dict(kind="run", project="project", specialist_id="Robin", scope_id="run")
    args[field] = value
    with pytest.raises(ValueError):
        kernel.KernelScope(**args)


def test_policy_cannot_turn_chat_into_run_permissions():
    with pytest.raises(ValueError):
        kernel.ModelTurnDriver(kernel.KernelScope("chat", "p", "s", "c"), kernel.RUN_POLICY, check_control=lambda: None)


def test_request_preserves_provider_objects_pixels_and_json_bytes():
    adapter_call = SimpleNamespace(function=SimpleNamespace(arguments='{"x":"a"}'), extra_content={"thought_signature": "opaque"})
    response = (' {"tool":"probe", "args":{"x":"a"}} ', [adapter_call])
    result = driver().request(lambda: response)
    assert result is response
    assert result[1][0] is adapter_call


def test_request_retains_host_exception_and_never_retries():
    calls = []
    class HostCancelled(RuntimeError): pass
    def stop(): raise HostCancelled()
    with pytest.raises(HostCancelled):
        driver(control=stop).request(lambda: calls.append(1))
    assert calls == []
    def failed():
        calls.append(1)
        raise RuntimeError("offline")
    with pytest.raises(RuntimeError, match="offline"):
        driver().request(failed)
    assert calls == [1]


def test_post_response_cancel_is_checked_before_any_tool():
    state = {"cancel": False}
    def control():
        if state["cancel"]: raise InterruptedError("cancelled")
    def request():
        state["cancel"] = True
        return "", [SimpleNamespace()]
    with pytest.raises(InterruptedError):
        driver(control=control).request(request)


@pytest.mark.parametrize("response", [None, "prose", ("one",), ["text", []]])
def test_invalid_adapter_shape_has_no_executable_output(response):
    with pytest.raises(ToolProtocolError):
        driver().request(lambda: response)


@pytest.mark.parametrize("args", ['{"x":"a","x":"b"}', '{"x":1}', '{"x":"a","extra":1}', '{}'])
def test_schema_and_strict_decode_are_shared(args):
    with pytest.raises(ToolProtocolError):
        driver().validate_call("probe", args, SPEC)


def test_same_call_id_reuses_only_known_result_and_is_immutable():
    ledger = driver().calls
    assert ledger.begin("call", "probe", {"x": "a"}) == (False, None)
    result = {"ok": True, "nested": [1]}
    ledger.mark_completed("call", result)
    result["nested"].append(2)
    hit, cached = ledger.begin("call", "probe", {"x": "a"})
    assert hit and cached == {"ok": True, "nested": [1]}
    cached["nested"].append(3)
    assert ledger.begin("call", "probe", {"x": "a"})[1]["nested"] == [1]
    with pytest.raises(kernel.CallIdentityConflict):
        ledger.begin("call", "probe", {"x": "b"})
    assert ledger.begin("new-call", "probe", {"x": "a"}) == (False, None)


@pytest.mark.parametrize("unknown", [False, True])
def test_started_or_unknown_call_is_never_automatically_replayed(unknown):
    ledger = driver().calls
    ledger.begin("call", "probe", {"x": "a"})
    if unknown:
        ledger.mark_completed("call", {"ok": False}, effects_unknown=True)
    with pytest.raises(kernel.UnknownCallEffects):
        ledger.begin("call", "probe", {"x": "a"})


def test_two_runs_and_chat_have_no_global_execution_lock_or_shared_receipts():
    agents = [driver(identity="run-A"), driver(identity="run-B"), driver("chat", "chat-C")]
    barrier = Barrier(3)
    def run(agent):
        assert agent.calls.begin("same-id", "probe", {"x": "same-text"}) == (False, None)
        return agent.request(lambda: (barrier.wait(timeout=3), []))
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert len(list(pool.map(run, agents))) == 3
    assert len({a.scope.key for a in agents}) == 3


@pytest.mark.parametrize("transport", ["native", "json"])
def test_real_task_loop_uses_shared_turns_and_call_ledger(monkeypatch, transport):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    calls, observed = [], []
    original = kernel.ModelTurnDriver.request
    def traced(self, request):
        observed.append(self.scope.kind)
        return original(self, request)
    monkeypatch.setattr(kernel.ModelTurnDriver, "request", traced)
    monkeypatch.setattr(loop, "_build_messages", lambda *a, **kw: [{"role": "system", "content": "test"}])
    monkeypatch.setattr(loop, "_native_tool_specs", lambda **kw: SPEC)
    monkeypatch.setattr(loop, "_tool_effects_for_context", lambda *a: {})
    monkeypatch.setattr(loop, "_execute_tool", lambda ctx, name, args: (calls.append(args) or 0, "returned"))
    actions = [("repeat", "a"), ("repeat", "a"), ("new-id", "a"), None]
    def complete(messages, **kwargs):
        action = actions.pop(0)
        if action is None:
            return ('{"final":"done"}', None) if transport == "json" else ("done", None)
        call_id, x = action
        if transport == "json":
            return json.dumps({"tool": "probe", "args": {"x": x}, "call_id": call_id}), None
        return "", [SimpleNamespace(id=call_id, function=SimpleNamespace(name="probe", arguments=json.dumps({"x": x})))]
    ctx = SimpleNamespace(task_completion=None, specialist_instance_id="", execution_engine_version="shared-v1",
                          workdir="/project", isolated_surface=True)
    events = []
    result = loop._run_loop(completer=complete, transport=transport, worker_id=1, worker=None,
        user_message="inspect", roster_entry_id="mapcore--run-A", mode="project-execution", project_path="/project",
        ctx=ctx, max_steps=6, on_progress=lambda *a: None, on_tool_event=lambda phase, row: events.append(phase), should_stop=lambda: False)
    assert result[0] == "done" and len(result[1]) == 2
    assert calls == [{"x": "a"}, {"x": "a"}] and observed == ["run"] * 4
    assert events == ["started", "completed", "started", "completed"]


@pytest.mark.parametrize("provider,native", [("claude_code", False), ("openai_codex_oauth", False),
    ("openai_codex_oauth", True), ("gemini", True), ("openai", True)])
def test_real_chat_loop_uses_same_kernel_without_new_run_authority(monkeypatch, tmp_path, provider, native):
    from backend.routes import worker_routes as routes
    executed, observed = [], []
    original = kernel.ModelTurnDriver.request
    def traced(self, request):
        observed.append(self.scope.kind)
        return original(self, request)
    monkeypatch.setattr(kernel.ModelTurnDriver, "request", traced)
    monkeypatch.setattr(routes, "_worker_chat_control_tools", lambda *a: SPEC)
    monkeypatch.setattr(routes, "_review_worker_chat_plan_outcome", lambda **kw: {"next_step": "answer"})
    monkeypatch.setattr(routes, "_execute_worker_tool", lambda **kw: (executed.append(kw) or {"ok": True, "status": "succeeded"}))
    actions = ["repeat", "repeat", "new-id", None]
    def stream(**kw):
        call_id = actions.pop(0)
        if call_id is None:
            return ("done", []) if native else ('{"final":"done"}', [])
        args = {"x": "a"}
        return ("", [{"id": call_id, "type": "function", "function": {"name": "probe", "arguments": json.dumps(args)}}]) if native else (
            json.dumps({"tool": "probe", "args": args, "call_id": call_id}), [])
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    answer = routes._run_worker_chat_completion(client=SimpleNamespace(supports_native_tools=native), model_name="fake",
        provider_type=provider, messages=[{"role": "user", "content": "inspect"}], current_folder=str(tmp_path),
        worker_type="test", worker_name="Robin", worker_id=1, roster_entry_id="roster-test", chat_run_id="chat-test",
        gateway_context={"_execution_engine_version": "shared-v1"})
    assert answer == "done" and len(executed) == 2 and observed == ["chat"] * 4


def test_default_legacy_chat_does_not_activate_shared_kernel(monkeypatch, tmp_path):
    from backend.routes import worker_routes as routes
    monkeypatch.delenv("BIOGPT_AGENT_KERNEL_V2", raising=False)
    monkeypatch.setattr(kernel.ModelTurnDriver, "request", lambda *a: pytest.fail("Legacy Chat changed"))
    monkeypatch.setattr(routes, "_worker_chat_control_tools", lambda *a: [])
    monkeypatch.setattr(routes, "_review_worker_chat_plan_outcome", lambda **kw: {"next_step": "answer"})
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", lambda **kw: ("hello", []))
    assert routes._run_worker_chat_completion(client=SimpleNamespace(supports_native_tools=True), model_name="fake",
        messages=[{"role": "user", "content": "hello"}], current_folder=str(tmp_path), worker_type="test", worker_name="Robin", worker_id=1) == "hello"


def evidence_context():
    from backend.services.session.execution_handoff_service import compile_bundle
    from backend.services.runtime.mapcore_execution_bridge import RuntimeClaim
    from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
    raw = {"id": "user-1", "role": "user", "content": "Inspect columns. " + "data " * 1200}
    bundle = compile_bundle([{"claim": "Inspect columns.", "source_ref": {
        "kind": "user", "message_id": "user-1", "quote": "Inspect columns."}}],
        project_id="project-1", specialist_id="instance-1", chat_scope="roster:chat-1",
        user_message_loader=lambda *a: raw)
    return SimpleNamespace(protect_project=True, task_completion=TaskCompletionControl(lambda p: {"verified": True}),
        execution_contract={"contract_schema_version": 2, "action_id": "action-1",
                            "specialist_instance_id": "instance-1", "handoff_bundle": bundle},
        execution_claim=RuntimeClaim("action-1", "run-1", "owner", "private-token"),
        execution_run_id="run-1", execution_project_id="project-1", specialist_instance_id="instance-1",
        # v2 policy/evidence is independent of the shared kernel rollout flag.
        execution_engine_version="legacy", profile_publisher=None), bundle


def test_v2_run_evidence_catalog_and_paged_source_are_bound_not_a_filesystem_reader():
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    ctx, bundle = evidence_context()
    catalog = loop._context_model_tool_registry(ctx)
    assert "read_execution_evidence" in catalog and "finish_task" in catalog
    assert "read_execution_evidence" not in loop._model_tool_registry(include_task_completion=True)
    assert "read_execution_evidence" in loop._json_protocol_hint(registry=catalog)
    code, output = loop._execute_tool(ctx, "read_execution_evidence", {})
    assert code == 0 and json.loads(output)["facts"][0]["fact_id"] == bundle["facts"][0]["fact_id"]
    args = {"fact_id": bundle["facts"][0]["fact_id"], "max_chars": 256}
    page = json.loads(loop._execute_tool(ctx, "read_execution_evidence", args)[1])
    assert page["next_offset"] == 256 and page["claim_status"] == "user_asserted"
    assert len(page["content"]) == 256 and len(output) < loop.TOOL_RESULT_MAX_CHARS
    with pytest.raises(ToolProtocolError):
        kernel.validate_call("read_execution_evidence", {"path": "/other/project"},
                             loop._native_tool_specs(registry=catalog))
    # A model view never replaces dispatch or bypasses the actual file verifier.
    code, _ = loop._execute_tool(ctx, "finish_task", {"status": "completed", "summary": "done", "outputs": []})
    assert code == 0 and ctx.task_completion.receipt["verified"] is True


@pytest.mark.parametrize("field,value", [("execution_project_id", "other-project"),
    ("specialist_instance_id", "other-instance"), ("execution_run_id", "other-run"),
    ("execution_claim", None), ("protect_project", False), ("task_completion", None)])
def test_handoff_reads_reject_cross_scope_and_unbound_surfaces(field, value):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    ctx, _ = evidence_context()
    setattr(ctx, field, value)
    code, output = loop._execute_tool(ctx, "read_execution_evidence", {})
    assert code == 1 and ("bound" in output or "scope" in output)


def test_legacy_and_studio_do_not_gain_run_tools():
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    legacy = SimpleNamespace(execution_contract=None)
    assert loop._context_model_tool_registry(legacy) is None
    ctx, _ = evidence_context()
    ctx.tool_registry = {"probe": {"handler": lambda *a: (0, "test")}}
    assert loop._context_model_tool_registry(ctx) is ctx.tool_registry
    assert loop._execute_tool(ctx, "read_execution_evidence", {})[0] == 1
    assert "record_execution_decision" not in loop._model_tool_registry(include_task_completion=True)


def test_decision_recording_requires_live_call_identity_and_keeps_private_scope_server_bound():
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    ctx, bundle = evidence_context()
    calls = []
    ctx.record_execution_decision = lambda **kw: (calls.append(kw) or {"ok": True, "authority": "audit_only"})
    args = {"category": "presentation", "change": "Use compact axis labels", "reason": "Avoid label overlap",
            "evidence_refs": [bundle["facts"][0]["fact_id"]]}
    assert "record_execution_decision" in loop._context_model_tool_registry(ctx)
    assert loop._execute_tool(ctx, "record_execution_decision", args)[0] == 1
    ctx.current_tool_call_id = "call-decision-1"
    assert loop._execute_tool(ctx, "record_execution_decision", args)[0] == 0
    first = calls[-1]
    assert first["request_id"].startswith("execution-decision:")
    assert not {"owner", "token", "action_id", "run_id", "project_id"} & first.keys()
    loop._execute_tool(ctx, "record_execution_decision", args)
    assert calls[-1]["request_id"] == first["request_id"]
    ctx.current_tool_call_id = "call-decision-2"
    loop._execute_tool(ctx, "record_execution_decision", args)
    assert calls[-1]["request_id"] != first["request_id"]


@pytest.mark.parametrize("transport", ["native", "json"])
def test_v2_task_cannot_finish_with_prose_and_requires_verified_finish_task(monkeypatch, transport):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
    verified = []
    completion = TaskCompletionControl(lambda paths: (verified.append(paths) or {"verified": True, "output_paths": paths}))
    monkeypatch.setattr(loop, "_build_messages", lambda *a, **kw: [{"role": "system", "content": "test"}])
    monkeypatch.setattr(loop, "_tool_effects_for_context", lambda *a: {})
    args = {"status": "completed", "summary": "verified result", "outputs": ["report.md"]}
    actions = [None, args]
    def complete(messages, **kw):
        action = actions.pop(0)
        if action is None:
            return ('{"final":"I am done"}', None) if transport == "json" else ("I am done", None)
        return (json.dumps({"tool": "finish_task", "args": action}), None) if transport == "json" else (
            "", [SimpleNamespace(id="finish-1", function=SimpleNamespace(name="finish_task", arguments=json.dumps(action)))])
    ctx = SimpleNamespace(task_completion=completion, specialist_instance_id="", execution_engine_version="shared-v1",
                          workdir="/project", isolated_surface=True)
    result = loop._run_loop(completer=complete, transport=transport, worker_id=1, worker=None,
        user_message="work", roster_entry_id="mapcore--run-A", mode="project-execution", project_path="/project",
        ctx=ctx, max_steps=4, on_progress=lambda *a: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert completion.rejections == 1 and verified == [["report.md"]]
    assert result[0] == "verified result" and len(result[1]) == 1


@pytest.mark.parametrize("enabled", ["0", "1"])
def test_chat_evidence_pointer_is_model_only_and_feature_gated(monkeypatch, tmp_path, enabled):
    from backend.routes import worker_routes as routes
    from backend.services.session import specialist_chat_progress_service as progress
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", enabled)
    monkeypatch.setattr(routes, "_worker_chat_control_tools", lambda *a: SPEC)
    monkeypatch.setattr(routes, "_review_worker_chat_plan_outcome", lambda **kw: {"next_step": "answer"})
    monkeypatch.setattr(routes, "_execute_worker_tool", lambda **kw: {"ok": True, "status": "succeeded", "columns": ["sample", "score"]})
    model_results = []
    def stream(**kw):
        rows = [m for m in kw["kwargs"]["messages"] if m.get("role") == "tool"]
        if rows:
            model_results.append(json.loads(rows[-1]["content"]))
            return "done", []
        return "", [{"id": "probe-1", "type": "function", "function": {"name": "probe", "arguments": '{"x":"a"}'}}]
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    assert routes._run_worker_chat_completion(client=SimpleNamespace(supports_native_tools=True), model_name="fake",
        messages=[{"role": "user", "content": "inspect"}], current_folder=str(tmp_path), worker_type="test",
        worker_name="Robin", worker_id=1, roster_entry_id="evidence-test", chat_run_id="chat-1") == "done"
    durable = progress.load(str(tmp_path), "roster:evidence-test")
    assert "evidence_source_ref" not in durable["receipts"][0]["result"]
    if enabled == "1":
        assert model_results[0]["evidence_source_ref"] == {"kind": "tool", "progress_id": durable["progress_id"],
                                                         "index": 0, "chat_run_id": "chat-1"}
    else:
        assert "evidence_source_ref" not in model_results[0]


@pytest.mark.parametrize("version", ["legacy", "shared-v1"])
@pytest.mark.parametrize("transport", ["native", "json"])
def test_run_loop_exposes_only_frozen_evidence_and_server_bound_decision_tools(monkeypatch, version, transport):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    ctx, bundle = evidence_context()
    ctx.execution_engine_version = version
    ctx.workdir, ctx.project_write_roots, ctx.isolated_surface = "/project", [], True
    decisions, catalogs = [], []
    def build(*a, **kw):
        catalogs.append(kw["model_tool_registry"])
        return [{"role": "system", "content": "test"}]
    monkeypatch.setattr(loop, "_build_messages", build)
    ctx.record_execution_decision = lambda **kw: (decisions.append(kw) or {"ok": True, "authority": "audit_only"})
    actions = [("evidence-call", "read_execution_evidence", {}),
        ("decision-call", "record_execution_decision", {"category": "presentation", "change": "Compact labels",
          "reason": "Overlap in observed output", "evidence_refs": [bundle["facts"][0]["fact_id"]]}),
        ("finish-call", "finish_task", {"status": "completed", "summary": "done", "outputs": []})]
    def complete(*a, **kw):
        call_id, name, args = actions.pop(0)
        if transport == "json":
            return json.dumps({"tool": name, "args": args, "call_id": call_id}), None
        return "", [SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=json.dumps(args))) ]
    result = loop._run_loop(completer=complete, transport=transport, worker_id=1, worker=None,
        user_message="work", roster_entry_id="mapcore--run-1", mode="project-execution", project_path="/project",
        ctx=ctx, max_steps=4, on_progress=lambda *a: None, on_tool_event=lambda *a: None,
        should_stop=lambda: False, specialist_context={})
    assert result[0] == "done" and [row["exit_code"] for row in result[1]] == [0, 0, 0]
    assert len(decisions) == 1 and ctx.current_tool_call_id is None
    assert {"read_execution_evidence", "record_execution_decision", "finish_task"} <= catalogs[0].keys()
    assert getattr(ctx, "tool_registry", None) is None  # Not an authority/dispatch union.


@pytest.mark.parametrize("native", [True, False])
def test_shared_chat_stops_after_saved_plan_receipt_without_dispatching_run(monkeypatch, tmp_path, native):
    from backend.routes import worker_routes as routes
    spec = [{"type": "function", "function": {"name": "submit_plan", "parameters": {
        "type": "object", "properties": {"plan": {"type": "object"}}, "required": ["plan"]}}}]
    monkeypatch.setattr(routes, "_worker_chat_control_tools", lambda *a: spec)
    monkeypatch.setattr(routes, "_review_worker_chat_plan_outcome", lambda **kw: pytest.fail("No review after saved receipt"))
    monkeypatch.setattr(routes, "dispatch_task", lambda *a, **kw: pytest.fail("Chat cannot start a Run"))
    monkeypatch.setattr(routes, "_execute_worker_tool", lambda **kw: {"ok": True, "plan_submission_result": True,
        "status": "saved", "action_id": "action-1", "task_no": "T001", "title": "Inspect inputs"})
    rounds = []
    def stream(**kw):
        rounds.append(kw)
        assert len(rounds) == 1
        return ("", [{"id": "save-plan", "type": "function", "function": {
            "name": "submit_plan", "arguments": '{"plan":{"title":"Inspect inputs"}}'}}]) if native else (
            '{"tool":"submit_plan","args":{"plan":{"title":"Inspect inputs"}}}', [])
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    answer = routes._run_worker_chat_completion(client=SimpleNamespace(supports_native_tools=native), model_name="fake",
        provider_type="openai" if native else "claude_code", messages=[{"role": "user", "content": "Plan analysis"}],
        current_folder=str(tmp_path), worker_type="test", worker_name="Robin", worker_id=1,
        gateway_context={"_execution_engine_version": "shared-v1"})
    assert "T001" in answer and "did not start execution" in answer and len(rounds) == 1


@pytest.mark.parametrize("transport", ["native", "json"])
def test_shared_run_pause_then_cancel_does_not_start_another_tool(monkeypatch, transport):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    state = {"pause": False, "stop": False}
    monkeypatch.setattr(loop, "_build_messages", lambda *a, **kw: [{"role": "system", "content": "test"}])
    monkeypatch.setattr(loop.time, "sleep", lambda *a: state.update(stop=True))
    monkeypatch.setattr(loop, "_execute_tool", lambda *a: pytest.fail("No tools after paused request"))
    def complete(*a, **kw):
        state["pause"] = True
        return ("done", None) if transport == "native" else ('{"final":"done"}', None)
    ctx = SimpleNamespace(task_completion=None, specialist_instance_id="", execution_engine_version="shared-v1",
                          workdir="/project", isolated_surface=True)
    result = loop._run_loop(completer=complete, transport=transport, worker_id=1, worker=None,
        user_message="work", roster_entry_id="mapcore--run-1", mode="project-execution", project_path="/project",
        ctx=ctx, max_steps=4, on_progress=lambda *a: None,
        on_tool_event=lambda *a: pytest.fail("No event after pause/cancel"),
        should_stop=lambda: state["stop"], should_pause=lambda: state["pause"])
    assert result[0] == "" and result[1] == [] and result[2] is True
