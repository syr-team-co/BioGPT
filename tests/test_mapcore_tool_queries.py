"""The advertised query contract must work through both real tool routers."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create, plan

from backend.services.biolab.worker import worker_agent_loop_service as agent
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor
from backend.services.mapcore.query import HiResQuery
from backend.services.mapcore.tool_queries import query_map
from backend.services.session.mapcore_chat_adapter import execute, tools


@pytest.fixture
def history(live):
    root, commands = live
    aid = create(commands, inputs=[])["action_id"]
    other = create(commands, "other", inputs=[])["action_id"]
    bound = resolve(root)
    for task, run_id, version in [(aid, "first", 1), (aid, "second", 2), (other, "foreign", 1)]:
        p = plan(title=f"Plan {version}", inputs=[], instruction="Detailed plan " + "keep evidence; " * 650)
        contract_id = task + ":contract:" + run_id
        with bound.store.transaction("p1") as tx:
            tx.put("execution_contract", contract_id, {"action_id": task, "plan": p},
                expected_revision=0, actor=Actor("system", "fixture"), event_type="entity.imported",
                idempotency_key="contract:" + run_id)
            tx.put("execution_run", task + ":" + run_id,
                {"action_id": task, "execution_run_id": run_id, "status": "completed",
                 "plan_version": version, "delivery_version": version,
                 "output_dir": "outputs/.work/" + run_id, "result_output_dir": "outputs/results/" + run_id,
                 "contract_ref": {"entity_id": contract_id, "revision": 1},
                 "summary": "Results " * 1000, "tool_calls": [{"result": "SECRET HUGE TRACE" * 10000}]},
                expected_revision=0, actor=Actor("system", "fixture"), event_type="entity.imported",
                idempotency_key="run:" + run_id)
            tx.put("artifact", "file:" + run_id,
                {"producer_action_id": task, "producer_execution_run_id": run_id,
                 "path": "outputs/results/" + run_id + "/report.md", "availability": "available"},
                expected_revision=0, actor=Actor("system", "fixture"), event_type="entity.imported",
                idempotency_key="file:" + run_id)
    return bound, aid, other


def dispatch(bound, entry, name, args):
    if entry == "agent":
        ctx = SimpleNamespace(project_path=str(bound.project_path), specialist_instance_id="robin",
                              last_profile_publish={}, last_skill_read={})
        code, output = agent._execute_tool(ctx, name, args)
        if code:
            return {"ok": False, "reason": output}
        return {"ok": True, **json.loads(output)}
    from backend.routes import worker_routes
    return worker_routes._execute_worker_tool(tool_name=name, tool_args=args,
        current_folder=str(bound.project_path), worker_type="analysis", worker_name="Robin", worker_id=1,
        specialist_instance_id="robin", roster_entry_id="r1", chat_run_id="chat-test")


@pytest.mark.parametrize('entry', ['chat', 'agent'])
def test_artifact_task_number_filter_reaches_both_tool_routers(history, entry):
    bound, aid, _ = history
    row = bound.store.get_entity('p1', 'task', aid)
    before = bound.store.project('p1')['head_seq']
    result = dispatch(bound, entry, 'query_project_map', {'view': 'artifacts', 'query': row['display_id']})
    assert result['ok']
    # The task's planned artifact is retained alongside its two published files.
    assert {'file:first', 'file:second'} <= {r['entity_id'] for r in result['items']}
    assert {r['producer_action_id'] for r in result['items']} == {aid}
    assert bound.store.project('p1')['head_seq'] == before


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_explanations_are_receipt_metadata_not_query_parameters(history, entry):
    bound, aid, _ = history
    row = bound.store.get_entity("p1", "task", aid)
    args = {"view": "detail", "entity_type": "task", "entity_id": aid,
            "revision": row["revision"], "limit": 20, "explanation": "Inspect real inputs"}
    original = deepcopy(args)
    head = bound.store.project("p1")["head_seq"]
    r = dispatch(bound, entry, "query_project_map", args)
    assert r["ok"] and r["revision"] == row["revision"]
    assert "explanation" not in r["page"]
    assert args == original, "The full call arguments remain available to the receipt/logger"
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_legacy_version_query_really_returns_runs_not_task_list(history, entry):
    bound, aid, _ = history
    head = bound.store.project("p1")["head_seq"]
    r = dispatch(bound, entry, "query_project_tasks", {
        "view": "versions", "query": "T001", "explanation": "Find completed outputs"})
    assert r["ok"] and r["view"] == "versions" and r["action_id"] == aid
    assert {v["execution_run_id"] for v in r["versions"]} == {"first", "second"}
    assert {v["plan_version"] for v in r["versions"]} == {1, 2}
    assert all(v["output_dir"].startswith("outputs/results/") for v in r["versions"])
    assert "SECRET HUGE TRACE" not in str(r) and "items" not in r
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_correctable_parameter_errors_and_retry(history, entry):
    bound, aid, _ = history
    args = {"view": "detail", "entity_id": aid, "limit": 200, "explanation": "Inspect"}
    r = dispatch(bound, entry, "query_project_map", args)
    assert not r["ok"] and "maximum 40" in r["reason"] and "next_offset" in r["reason"]
    args["limit"] = 20
    assert dispatch(bound, entry, "query_project_map", args)["ok"]
    r = dispatch(bound, entry, "query_project_map", {"view": "detail", "entity_id": aid, "made_up": 1})
    assert not r["ok"] and "made_up" in r["reason"] and "Allowed arguments" in r["reason"]
    r = dispatch(bound, entry, "query_project_tasks", {"view": "versions", "query": "T001", "limit": 1})
    assert r["ok"] and len(r["versions"]) == 1 and r["next_offset"] == 1


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_plan_pages_and_diff_preserve_run_scope(history, entry):
    bound, aid, _ = history
    chunks, offset = [], 0
    while True:
        r = dispatch(bound, entry, "query_project_map", {"view": "version_plan", "entity_id": aid,
            "execution_run_id": "first", "offset": offset, "explanation": "Read original plan"})
        assert r["ok"] and len(r["plan_json_chunk"]) <= 4500
        chunks.append(r["plan_json_chunk"])
        if r["next_offset"] is None:
            break
        offset = r["next_offset"]
    assert len(chunks) > 1 and json.loads("".join(chunks))["title"] == "Plan 1"
    r = dispatch(bound, entry, "query_project_tasks", {"view": "version_diff", "query": "T001",
        "execution_run_id": "first", "compare_execution_run_id": "second"})
    assert r["ok"] and any(f["field"] == "title" for f in r["fields"])
    r = dispatch(bound, entry, "query_project_map", {"view": "version_plan", "entity_id": aid,
        "execution_run_id": "foreign"})
    assert not r["ok"] and "for this task" in r["reason"]


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_unknown_tool_does_not_execute_and_returns_actual_catalog(history, entry):
    bound, _, _ = history
    head = bound.store.project("p1")["head_seq"]
    r = dispatch(bound, entry, "find_shell", {})
    assert not r["ok"]
    assert "Available tools" in r.get("reason", "") or r.get("available_tools")
    assert "query_project_tasks" not in str(r)
    assert "query_project_map" in str(r)
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("completion_enabled", [False, True])
def test_agent_advertises_only_one_query_tool_in_native_json_and_errors(history, completion_enabled):
    bound, _, _ = history
    native = agent._native_tool_specs(include_task_completion=completion_enabled)
    hint = agent._json_protocol_hint(include_task_completion=completion_enabled)
    names = [spec["function"]["name"] for spec in native]
    assert {name for name in names if name.startswith("query_project_")} == {"query_project_map"}
    assert names.count("query_project_map") == 1
    assert "query_project_tasks" not in json.dumps(native) and "query_project_tasks" not in hint
    assert ("finish_task" in names) == completion_enabled
    assert ("finish_task" in hint) == completion_enabled
    # The dispatch registry and historical call records are not the model catalog.
    assert "query_project_tasks" in agent.TOOL_REGISTRY
    assert agent.TOOL_REGISTRY["query_project_tasks"]["model_visible"] is False
    head = bound.store.project("p1")["head_seq"]
    r = dispatch(bound, "agent", "query_project_tasks", {"view": "versions", "query": "T001"})
    assert r["ok"] and r["view"] == "versions" and r["total"] == 2
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("planning", [False, True])
def test_live_chat_catalog_and_json_protocol_expose_only_modern_query(history, planning):
    from backend.routes import worker_routes as routes
    bound, _, _ = history
    native = routes._worker_chat_control_tools({"operation": "edit"} if planning else None,
                                             str(bound.project_path))
    names = [spec["function"]["name"] for spec in native]
    assert {name for name in names if name.startswith("query_project_")} == {"query_project_map"}
    assert "query_project_tasks" not in json.dumps(native)
    assert "query_project_tasks" not in routes._worker_chat_json_tool_protocol(native)


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_query_followup_names_modern_tool_and_legacy_misuse_can_be_corrected(history, entry):
    bound, aid, _ = history
    head = bound.store.project("p1")["head_seq"]
    old = dispatch(bound, entry, "query_project_tasks", {"query": "T001", "view": "tasks"})
    assert old["ok"] and "query_project_map(view=detail" in old["detail_hint"]
    row = old["items"][0]
    bad = dispatch(bound, entry, "query_project_tasks", {"query": "T001", "view": "detail"})
    assert not bad["ok"] and "query_project_map(view=detail)" in bad["reason"]
    detail = dispatch(bound, entry, "query_project_map", {"view": "detail", "entity_id": aid,
        "entity_type": "task", "revision": row["revision"], "explanation": "Read using the current query tool"})
    assert detail["ok"] and detail["revision"] == row["revision"]
    assert bound.store.project("p1")["head_seq"] == head


def test_chat_keeps_bounded_detail_pages_and_continuation_json(history):
    from backend.routes.worker_routes import _serialize_worker_tool_result
    bound, aid, _ = history
    # A historical contract is deliberately longer than Chat's generic 4k
    # output cap. Reading a 6k detail page must preserve the JSON footer.
    contract_id = aid + ":contract:first"
    first = dispatch(bound, "chat", "query_project_map", {"view": "detail",
        "entity_type": "execution_contract", "entity_id": contract_id})
    encoded = _serialize_worker_tool_result(first)
    assert len(encoded) > 4000 and json.loads(encoded) == first
    assert first["next_offset"] == 6000 and first["project_task_query"]
    second = dispatch(bound, "chat", "query_project_map", {"view": "detail",
        "entity_type": "execution_contract", "entity_id": contract_id,
        "revision": first["revision"], "offset": first["next_offset"]})
    decoded = json.loads(_serialize_worker_tool_result(second))
    assert decoded["offset"] == 6000 and decoded["revision"] == first["revision"]


def test_catalog_declares_explanation_and_distinguishes_revision_from_plan(history):
    bound, aid, _ = history
    chat_spec = next(t["function"] for t in tools([]) if t["function"]["name"] == "query_project_map")
    agent_spec = next(t["function"] for t in agent._native_tool_specs() if t["function"]["name"] == "query_project_map")
    assert chat_spec["parameters"] == agent_spec["parameters"]
    assert "explanation" in chat_spec["parameters"]["properties"]
    assert "NOT Task Plan versions" in chat_spec["description"]
    r = query_map(bound, {"view": "task_versions", "query": "T001", "limit": 1})
    assert r["total"] == 2 and len(r["versions"]) == 1 and r["next_offset"] == 1
    r2 = query_map(bound, {"view": "task_versions", "query": "T001", "offset": r["next_offset"], "limit": 1})
    assert r2["next_offset"] is None
    assert r["versions"][0]["execution_run_id"] != r2["versions"][0]["execution_run_id"]
    raw = HiResQuery(bound.store).query("p1", view="versions", entity_id=aid)
    assert "items" in raw and "versions" not in raw, "Database revision history keeps its original meaning"


def test_observer_compatibility_query_uses_sql_not_fenced_legacy_files(history, monkeypatch):
    from backend.services.observer.project_context import query_project_tasks
    from backend.services.files import task_bundle_service as legacy
    bound, _, _ = history
    def fenced(*args, **kwargs):
        raise AssertionError("MapCore query must not read legacy task files")
    monkeypatch.setattr(legacy, "states", fenced)
    r = query_project_tasks(str(bound.project_path), view="versions", query="T001")
    assert r["authority"] == "mapcore" and r["total"] == 2


@pytest.mark.parametrize("entry", ["chat", "agent"])
def test_real_run_history_derives_plan_identity_from_pinned_contract(live, entry):
    from test_mapcore_live_adapters import start
    bound, aid, rid = start(live)
    run = bound.store.get_entity("p1", "execution_run", aid + ":" + rid)["payload"]
    assert "plan_version" not in run, "Reproduce existing Run storage, not a synthetic extra field"
    ref = run["contract_ref"]
    contract = bound.store.get_entity("p1", "execution_contract", ref["entity_id"], revision=ref["revision"])
    # Current task metadata must never substitute for the frozen Run identity.
    task = bound.store.get_entity("p1", "task", aid)
    with bound.store.transaction("p1") as tx:
        tx.put("task", aid, {**task["payload"], "plan_version": 99},
               expected_revision=task["revision"], actor=Actor("system", "fixture"),
               owner_id=task["owner_id"], display_id=task["display_id"],
               event_type="entity.imported", idempotency_key="later-task")
    head = bound.store.project("p1")["head_seq"]
    result = dispatch(bound, entry, "query_project_tasks", {"view": "versions", "query": "T001"})
    assert result["ok"] and result["versions"][0]["execution_run_id"] == rid
    assert result["versions"][0]["plan_version"] == contract["payload"]["plan_version"] == 1
    assert result["versions"][0]["delivery_version"] == 1
    assert result["versions"][0]["plan_ref"] == run["plan_ref"]
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("transport", ["json", "native"])
def test_agent_loop_uses_current_catalog_and_corrects_errors(history, monkeypatch, transport):
    bound, aid, _ = history
    head = bound.store.project("p1")["head_seq"]
    replies = iter([
        ("query_project_map", {"view": "task_versions", "query": "T001", "explanation": "Locate published results"}),
        ("query_project_map", {"view": "detail", "entity_id": aid, "limit": 200, "explanation": "Inspect the task"}),
        ("query_project_map", {"view": "detail", "entity_id": aid, "limit": 20, "explanation": "Use a valid page"}),
        (None, {}),
    ])
    messages_seen, events = [], []

    class Completer:
        def __call__(self, messages, *, use_tools):
            messages_seen.append(deepcopy(messages))
            name, args = next(replies)
            if name is None:
                return ('{"final":"Inspection finished"}' if transport == "json" else "Inspection finished"), None
            if transport == "json":
                assert not use_tools
                return json.dumps({"tool": name, "args": args}), None
            assert use_tools
            return "", [SimpleNamespace(id="call_" + str(len(messages_seen)), type="function",
                function=SimpleNamespace(name=name, arguments=json.dumps(args)))]

    monkeypatch.setattr(agent, "_build_messages", lambda *a, **kw: [{"role": "user", "content": "Inspect T001"}])
    monkeypatch.setattr(agent.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    ctx = SimpleNamespace(project_path=str(bound.project_path), specialist_instance_id="robin",
                          last_profile_publish={}, last_skill_read={})
    reply, trace, stopped, used = agent._run_loop(completer=Completer(), transport=transport,
        worker_id=1, worker=None, user_message="Inspect T001", roster_entry_id="r1", mode="project-execution",
        project_path=str(bound.project_path), ctx=ctx, max_steps=4, on_progress=lambda _: None,
        on_tool_event=lambda phase, record: events.append((phase, record)),
        should_stop=lambda: False, specialist_context={})
    assert reply == "Inspection finished" and not stopped and used == transport
    assert [call["exit_code"] for call in trace] == [0, 1, 0]
    assert trace[0]["args"]["explanation"] == trace[0]["decision_summary"] == "Locate published results"
    assert json.loads(trace[0]["result"].split("\n", 1)[1])["view"] == "task_versions"
    assert "maximum 40" in str(messages_seen[2])
    assert "next_offset" in str(messages_seen[3])
    assert [phase for phase, _ in events] == ["started", "completed", "started", "failed", "started", "completed"]
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("provider", ["", "openai_codex_oauth"])
def test_chat_loop_returns_query_errors_and_catalog_to_model(history, monkeypatch, provider):
    from backend.routes import worker_routes as routes
    from backend.services.session import specialist_chat_progress_service as progress
    bound, aid, _ = history
    head = bound.store.project("p1")["head_seq"]
    calls = iter([
        ("query_project_map", {"view": "task_versions", "query": "T001", "explanation": "Locate published results"}),
        ("query_project_map", {"view": "detail", "entity_id": aid, "limit": 200, "explanation": "Inspect"}),
        ("query_project_map", {"view": "detail", "entity_id": aid, "limit": 20, "explanation": "Use valid bounds"}),
        ("find_shell", {}),
    ])
    messages_seen = []

    def stream(**kwargs):
        messages_seen.append(deepcopy(kwargs["kwargs"]["messages"]))
        if len(messages_seen) <= 4:
            name, args = next(calls)
            if provider:
                return json.dumps({"tool": name, "args": args}), []
            return "", [{"id": "call_" + str(len(messages_seen)), "type": "function",
                         "function": {"name": name, "arguments": json.dumps(args)}}]
        if len(messages_seen) == 5:
            return ('{"final":"Inspection finished"}' if provider else "Inspection finished"), []
        assert len(messages_seen) == 6, "One tool-free reply review, not replayed operations"
        return json.dumps({"next_step": "answer", "claims": [], "reason": "Read-only inspection."}), []

    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    answer = routes._run_worker_chat_completion(client=object(), model_name="test", provider_type=provider,
        messages=[{"role": "user", "content": "Inspect T001"}], user_message="Inspect T001",
        current_folder=str(bound.project_path), worker_id=1, worker_type="analysis", worker_name="Robin",
        specialist_instance_id="robin", roster_entry_id="r1", chat_run_id="query-chat")
    assert answer == "Inspection finished" and len(messages_seen) == 6
    assert '"view": "task_versions"' in str(messages_seen[1])
    assert "maximum 40" in str(messages_seen[2])
    assert "next_offset" in str(messages_seen[3])
    assert "available_tools" in str(messages_seen[4]) and "query_project_map" in str(messages_seen[4])
    receipts = progress.load(str(bound.project_path), "roster:r1")["receipts"]
    assert len(receipts) == 4 and receipts[0]["args"]["explanation"] == "Locate published results"
    assert not receipts[-1]["result"]["ok"]
    assert bound.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("limit", [0, 41, 200, True, "20", 1.5])
def test_invalid_limits_are_rejected_without_coercion(history, limit):
    bound, _, _ = history
    with pytest.raises(ValueError, match="limit must"):
        query_map(bound, {"view": "tasks", "limit": limit})
