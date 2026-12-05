"""User Chat -> Task Reference -> frozen Run, through the real shared routers."""
from copy import deepcopy
import io
import json
from pathlib import Path

import pytest
from werkzeug.datastructures import FileStorage

from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import SPECIALIST, HUMAN
from test_mapcore_execution import confirm, claim, start, finish, tool

from backend.routes import worker_routes as routes
from backend.services.files.chat_attachment_service import save_project_attachment
from backend.services.mapcore import binding
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.runtime import mapcore_runner as runner
from backend.services.session import task_reference_service as refs


def selection(source="current", **updates):
    return {"source_message_id": source, "purpose": "Adapt the user's plotting scheme", **updates}


def messages(text="  # Original R code\nplot(1:3)\n", attachments=None):
    return [{"id": "user_original", "role": "boss", "content": text,
             "attachments": attachments or []}]


def context(originals):
    return {"message_id": "gateway1", "reference_messages": originals,
            "binding_decision": {"specialist_instance_id": "robin", "worker_id": 1,
                                 "session_id": "chat1"}}


def compact_plan():
    return {"title": "Adapt user reference", "specialist_plan": ["Adapt and check the user reference"],
            "inputs": ["raw/input.csv"], "expected_outputs": ["report.md"]}


def submit(root, originals, selections=None, run="chat_run", **updates):
    args = {"plan": compact_plan()}
    if selections is not None:
        args["reference_sources"] = selections
    args.update(updates)
    return routes._submit_worker_plan(arguments=args, folder=root, worker_id=1, worker_type="analysis",
        worker_name="Robin", roster_entry_id="r1", specialist_instance_id="robin",
        gateway_context=context(originals), chat_run_id=run)


def attachment(root, text="plot(1:3)\n", name="user_reference.R"):
    return save_project_attachment(project_path=root,
        file_storage=FileStorage(stream=io.BytesIO(text.encode()), filename=name))


def test_preserves_whole_original_message_not_a_preview_or_model_copy(tmp_path):
    text = "  用户方案\n" + "# Full original code\n" * 800 + "\n# END_OF_ORIGINAL\n  "
    originals = messages(text)
    result = refs.resolve_sources(str(tmp_path), [selection()], originals, chat_session_id="chat1")
    assert result[0]["text"] == text and result[0]["origin"] == "chat"
    assert result[0]["source_message_id"] == "user_original"
    assert result[0]["source_chat_session_id"] == "chat1"
    assert "END_OF_ORIGINAL" in refs.runtime_reference_context(str(tmp_path), {"user_references": result})
    assert len(refs.merge_references(result, result)) == 1
    assert originals == messages(text)  # no mutation of source history


@pytest.mark.parametrize("bad", [
    selection("assistant_message"), selection("another_conversation"),
    selection(text="model-rewritten code"), selection(path="/etc/passwd"),
    selection(attachment_id="not_in_message"),
])
def test_cannot_forge_reference_content_or_source(tmp_path, bad):
    history = [*messages(), {"role": "worker", "id": "assistant_message", "content": "invented code"}]
    with pytest.raises(ValueError):
        refs.resolve_sources(str(tmp_path), [bad], history, chat_session_id="chat1")


def test_resolves_explicit_previous_message_and_current_independently(tmp_path):
    history = [*messages("old code"), {"id": "user_latest", "role": "boss", "content": "Use that code"}]
    assert refs.resolve_sources(str(tmp_path), [selection("user_original")], history,
                               chat_session_id="chat1")[0]["text"] == "old code"
    assert refs.resolve_sources(str(tmp_path), [selection()], history,
                               chat_session_id="chat1")[0]["text"] == "Use that code"
    assert "user_original" in refs.source_catalog(history)
    assert "assistant_message" not in refs.source_catalog([*history,
        {"id": "assistant_message", "role": "worker", "content": "not human"}])


def test_source_window_is_anchored_to_current_turn_not_a_newer_queued_message():
    current = {"id": "boss_run1", "chat_run_id": "run1", "role": "boss", "content": "original code"}
    later = {"id": "boss_run2", "chat_run_id": "run2", "role": "boss", "content": "unrelated new request"}
    history = [*messages(), current, later]
    window = refs.history_for_turn(history, {"id": "transient"}, "run1")
    assert window[-1] == current and later not in window
    assert refs.history_for_turn(history, current) == history[:2]
    missing = {"id": "boss_not_yet_stored", "role": "boss", "content": "new original"}
    assert refs.history_for_turn(history, missing) == [missing]


def test_discussion_or_submission_without_reference_selection_binds_nothing(live):
    root, tasks = live
    saved = submit(root, messages("Could you explain this code?"))
    assert saved["ok"]
    assert not tasks.current(saved["action_id"])[1].get("user_references")


def test_new_references_cannot_mutate_an_active_run(live):
    root, tasks = live
    saved = submit(root, messages("original code"), [selection()])
    runtime = ExecutionCommands(tasks.store, "p1")
    receipt = confirm(runtime, saved)
    old = deepcopy(tasks.current(saved["action_id"])[1]["user_references"])
    additions = refs.resolve_sources(root, [selection()], messages("new code"), chat_session_id="chat1")
    with pytest.raises(ValueError):
        tasks.save_plan(saved["action_id"], actor=SPECIALIST, expected_version=1,
            proposal={"plan": compact_plan()}, chat_references=additions, request_id="blocked_edit")
    assert tasks.current(saved["action_id"])[1]["user_references"] == old
    assert tasks.current(saved["action_id"])[1]["execution_run_id"] == receipt["execution_run_id"]


def test_large_reference_rejected_never_silently_truncated(tmp_path):
    with pytest.raises(ValueError, match="nothing was truncated"):
        refs.resolve_sources(str(tmp_path), [selection()], messages("x" * 30001), chat_session_id="chat1")


def test_real_submission_binds_refs_atomically_without_running(live):
    root, tasks = live
    source = messages()
    receipt = submit(root, source, [selection(name="R plotting scheme")])
    assert receipt["ok"], receipt
    action = tasks.current(receipt["action_id"])[1]
    assert action["status"] == "awaiting_confirmation" and not action.get("execution_run_id")
    assert action["user_references"][0]["text"] == source[0]["content"]
    assert action["user_references"][0]["name"] == "R plotting scheme"
    assert submit(root, source, [selection(name="R plotting scheme")]) == receipt
    assert len(tasks.store.list_entities("p1", entity_type="task")["items"]) == 1
    changed = submit(root, messages("different code"), [selection(name="R plotting scheme")])
    assert not changed["ok"]  # the same turn cannot quietly save different material


def test_bad_sources_or_bad_inputs_leave_no_ghost_task(live):
    root, tasks = live
    assert not submit(root, messages(), [selection("missing")])["ok"]
    bad = compact_plan()
    bad["inputs"] = ["missing/file.csv"]
    assert not submit(root, messages(), [selection()], plan=bad)["ok"]
    assert tasks.store.list_entities("p1", entity_type="task")["items"] == []


def test_transaction_failure_rolls_back_plan_and_refs_together(live, monkeypatch):
    root, tasks = live
    from backend.services.mapcore.task_commands import TaskCommands
    before = tasks.store.project("p1")["head_seq"]
    def fail(*a, **kw):
        raise ValueError("injected late failure")
    monkeypatch.setattr(TaskCommands, "_publish_outputs", fail)
    result = submit(root, messages(), [selection()])
    assert not result["ok"]
    assert tasks.store.list_entities("p1", entity_type="task")["items"] == []
    assert tasks.store.project("p1")["head_seq"] == before


def test_plan_change_keeps_old_refs_and_binds_new_refs_in_one_save(live):
    root, tasks = live
    old = submit(root, messages("original code"), [selection()])
    originals = messages("new plotting scheme")
    kwargs = dict(tool_name="project_tasks", tool_args={"operation": "plan_change",
        "target_action_id": old["action_id"], "expected_target_version": 1,
        "proposal": {"plan": compact_plan()}, "reference_sources": [selection()]},
        current_folder=root, worker_type="analysis", worker_name="Robin", worker_id=1,
        roster_entry_id="r1", specialist_instance_id="robin", chat_run_id="change_run",
        gateway_context=context(originals))
    result = routes._execute_worker_tool(**kwargs)
    assert result["ok"] and result["status"] == "plan_saved", result
    action = tasks.current(old["action_id"])[1]
    assert action["version"] == 2 and action["status"] == "awaiting_confirmation"
    assert [r["text"] for r in action["user_references"]] == ["original code", "new plotting scheme"]
    assert not action.get("execution_run_id")
    assert routes._execute_worker_tool(**kwargs) == result
    # Revisions without new references must not erase existing ones.
    kwargs["tool_args"].pop("reference_sources")
    kwargs["tool_args"]["expected_target_version"] = 2
    kwargs["chat_run_id"] = "next_change"
    assert routes._execute_worker_tool(**kwargs)["ok"]
    assert len(tasks.current(old["action_id"])[1]["user_references"]) == 2


def test_frozen_contract_includes_manual_and_chat_refs_and_is_immutable(live):
    root, tasks = live
    saved = submit(root, messages("original code"), [selection()])
    aid = saved["action_id"]
    tasks.add_user_reference(aid, actor=HUMAN, expected_version=1,
        reference={"reference_id": "manual", "name": "Manual", "text": "manual original"}, request_id="manual")
    runtime = ExecutionCommands(tasks.store, "p1")
    receipt = confirm(runtime, saved)
    key = aid + ":" + receipt["execution_run_id"]
    frozen = deepcopy(tasks.store.get_entity("p1", "execution_contract", key))
    assert [r["text"] for r in frozen["payload"]["user_references"]] == ["original code", "manual original"]
    claim(runtime, receipt)
    start(runtime, receipt)
    finish(runtime, receipt, outcome="failed")
    new_refs = refs.resolve_sources(root, [selection()], messages("replacement code"), chat_session_id="chat1")
    tasks.save_plan(aid, actor=SPECIALIST, expected_version=2,
        proposal={"plan": compact_plan()}, request_id="revision", chat_references=new_refs)
    assert tasks.current(aid)[1]["delivery_version"] == 2
    assert tasks.store.get_entity("p1", "execution_contract", key) == frozen


def test_attachment_is_bound_by_identity_and_changed_file_blocks_confirmation(live):
    root, tasks = live
    att = attachment(root)
    saved = submit(root, messages(attachments=[att]), [selection(attachment_id=att["attachment_id"])])
    assert saved["ok"], saved
    runtime = ExecutionCommands(tasks.store, "p1")
    preview = runtime.preview(saved["action_id"])
    frozen_ref = preview["snapshot"]["user_references"][0]
    assert frozen_ref["sha256"] == att["sha256"]
    assert frozen_ref["mounted_path"] == att["mounted_path"]
    (Path(root) / att["path"]).write_text("changed bytes")
    with pytest.raises(ValueError, match="reference changed"):
        runtime.confirm(saved["action_id"], actor=HUMAN, expected_version=1,
            approval_hash=preview["approval_hash"], request_id="confirm")
    assert tasks.current(saved["action_id"])[1]["status"] == "awaiting_confirmation"
    with pytest.raises(ValueError, match="changed since"):
        refs.resolve_sources(root, [selection(attachment_id=att["attachment_id"])],
            messages(attachments=[att]), chat_session_id="chat1")


def test_actual_runtime_receives_full_reference_not_just_card_metadata(live):
    root, tasks = live
    original = "# BEGIN\n" + "plot(1:3)\n" * 1000 + "# END_REFERENCE"
    saved = submit(root, messages(original), [selection()])
    bound = binding.resolve(root)
    receipt = confirm(bound.executions(), saved)
    calls = []
    def loop(**kw):
        calls.append(kw["user_message"])
        payload = kw["user_message"].split("expanded scope.\n", 1)[1].split("\nThis is an isolated", 1)[0]
        assert json.loads(payload)[0]["text"] == original
        return {"success": False, "reply": "Synthetic inspection complete; no outputs requested"}
    runner.run_one(root, saved["action_id"], receipt["execution_run_id"], loop=loop,
                   stop_process=lambda *_: True)
    assert len(calls) == 1 and "END_REFERENCE" in calls[0]
    head = tasks.store.project("p1")["head_seq"]
    presented = tasks.unit_view(saved["action_id"], run_id=receipt["execution_run_id"])["run"]["references"]
    assert len(presented) == 1
    assert presented[0]["text"] == original
    assert presented[0]["origin"] == "chat"
    assert presented[0]["provided"] is True
    assert presented[0]["usage_status"] == "provided" and "call_id" not in presented[0]
    assert tasks.store.project("p1")["head_seq"] == head


def test_run_references_include_distinct_pasted_texts_without_file_reads(live):
    root, tasks = live
    saved = submit(root, messages("# chat original\nplot(1:3)"), [selection()])
    tasks.add_user_reference(saved["action_id"], actor=HUMAN, expected_version=1,
        reference={"reference_id": "manual", "name": "Pasted reference", "text": "# manual original\nplot(4:6)"},
        request_id="manual")
    receipt = confirm(binding.resolve(root).executions(), saved)
    head = tasks.store.project("p1")["head_seq"]
    result = tasks.unit_view(saved["action_id"], run_id=receipt["execution_run_id"])["run"]
    assert result["plan"]["code_provenance"]["references"] == []
    assert [r["text"] for r in result["references"]] == ["# chat original\nplot(1:3)", "# manual original\nplot(4:6)"]
    assert len({r["reference_id"] for r in result["references"]}) == 2
    assert all(r["provided"] and r["usage_status"] == "provided" and not r.get("call_id") for r in result["references"])
    assert tasks.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("initial_reference", [False, True])
def test_result_references_are_pinned_to_selected_run_not_current_task(live, initial_reference):
    root, tasks = live
    saved = submit(root, messages("old code"), [selection()] if initial_reference else None)
    runtime = binding.resolve(root).executions()
    old_run = confirm(runtime, saved)
    claim(runtime, old_run)
    start(runtime, old_run)
    finish(runtime, old_run, outcome="failed")
    new_refs = refs.resolve_sources(root, [selection()], messages("new code"), chat_session_id="chat1")
    tasks.save_plan(saved["action_id"], actor=SPECIALIST,
        expected_version=tasks.current(saved["action_id"])[1]["version"],
        proposal={"plan": compact_plan()}, chat_references=new_refs, request_id="new-plan")
    new_run = confirm(runtime, saved, request="new-run")
    head = tasks.store.project("p1")["head_seq"]
    old = tasks.unit_view(saved["action_id"], run_id=old_run["execution_run_id"])["run"]["references"]
    new = tasks.unit_view(saved["action_id"], run_id=new_run["execution_run_id"])["run"]["references"]
    assert [r["text"] for r in old] == (["old code"] if initial_reference else [])
    assert [r["text"] for r in new] == (["old code", "new code"] if initial_reference else ["new code"])
    assert tasks.store.project("p1")["head_seq"] == head


@pytest.mark.parametrize("also_planned", [False, True])
def test_uploaded_run_references_distinguish_successful_reads_and_deduplicate(live, also_planned):
    root, tasks = live
    att = attachment(root)
    task_plan = compact_plan()
    if also_planned:
        task_plan["code_provenance"] = {"mode": "referenced", "references": [
            {"source_type": "file", "location": att["path"], "summary": "User code"}]}
    saved = submit(root, messages(attachments=[att]), [selection(attachment_id=att["attachment_id"])], plan=task_plan)
    assert saved["ok"], saved
    runtime = binding.resolve(root).executions()
    run = confirm(runtime, saved)
    claim(runtime, run)
    start(runtime, run)
    def presented():
        return tasks.unit_view(saved["action_id"], run_id=run["execution_run_id"])["run"]["references"]
    assert presented()[0]["usage_status"] == "provided"
    tool(runtime, run, "started", call_id="error", args={"path": att["mounted_path"]})
    tool(runtime, run, "completed", call_id="error", exit_code=1)
    assert presented()[0]["usage_status"] == "provided"
    # Mentioning or reading a file via shell is not a structured read receipt.
    tool(runtime, run, "started", call_id="shell", tool="run_shell", args={"command": "cat " + att["mounted_path"]})
    tool(runtime, run, "completed", call_id="shell", tool="run_shell", exit_code=0)
    assert presented()[0]["usage_status"] == "provided"
    for cid, path in [("used", att["mounted_path"]), ("again", "./" + att["path"])]:
        tool(runtime, run, "started", call_id=cid, args={"path": path})
        tool(runtime, run, "completed", call_id=cid, exit_code=0)
    result = presented()
    assert len(result) == 1
    assert result[0]["reference_id"] == att["attachment_id"]
    assert result[0]["usage_status"] == "read" and result[0]["call_id"] == "used"
    assert result[0]["provided"] is True


def test_changed_attachment_after_run_confirmation_stops_before_model(live):
    root, tasks = live
    att = attachment(root)
    saved = submit(root, messages(attachments=[att]), [selection(attachment_id=att["attachment_id"])])
    bound = binding.resolve(root)
    receipt = confirm(bound.executions(), saved)
    (Path(root) / att["path"]).write_text("changed after confirmation")
    def forbidden(**kw):
        pytest.fail("Changed reference must stop before the model is called")
    runner.run_one(root, saved["action_id"], receipt["execution_run_id"], loop=forbidden,
                   stop_process=lambda *_: True)
    action = tasks.current(saved["action_id"])[1]
    assert action["status"] == "failed" and "reference changed" in action["summary"]


@pytest.mark.parametrize("provider", ["", "openai_codex_oauth"])
def test_native_and_json_chat_save_the_same_real_reference(live, monkeypatch, provider):
    root, tasks = live
    originals = messages()
    args = {"plan": compact_plan(), "reference_sources": [selection()]}
    def stream(**kw):
        request = kw["kwargs"]
        if provider:
            assert "reference_sources" in request["messages"][0]["content"]
            return json.dumps({"tool": "submit_plan", "args": args}), []
        spec = next(t for t in request["tools"] if t["function"]["name"] == "submit_plan")
        assert "reference_sources" in spec["function"]["parameters"]["properties"]
        return "", [{"id": "save", "type": "function", "function": {
            "name": "submit_plan", "arguments": json.dumps(args)}}]
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    receipts = []
    answer = routes._run_worker_chat_completion(client=object(), model_name="synthetic",
        messages=[{"role": "user", "content": "Use my R scheme to produce a new figure"}],
        current_folder=root, worker_id=1, worker_type="analysis", worker_name="Robin",
        specialist_instance_id="robin", roster_entry_id="r1", gateway_context=context(originals),
        chat_run_id="chat_run", provider_type=provider, plan_submissions=receipts)
    assert "Task plan saved" in answer
    assert receipts[0]["ok"]
    action = tasks.current(receipts[0]["action_id"])[1]
    assert action["user_references"][0]["text"] == originals[0]["content"]
    assert action["status"] == "awaiting_confirmation"
