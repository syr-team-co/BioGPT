from copy import deepcopy
import json

import pytest

from backend.routes import worker_routes as routes
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.files import task_bundle_service as bundles
from backend.services.session import plan_submission_service as submission
from backend.services.session import specialist_chat_progress_service as progress


def plan(**updates):
    return {"title": "Inspect inputs", "instruction": "Inspect inputs and report verified findings",
            "specialist_plan": ["Inspect the provided inputs", "Write and verify report"],
            "code_provenance": {"mode": "self_written", "references": []},
            "planned_skills": [], "inputs": ["inputs/data.csv"],
            "expected_outputs": ["tables/summary.csv", "report.md"],
            "completion_criteria": ["Summary is readable and answers the question"],
            "risk_level": "standard", **updates}


def context():
    return {"message_id": "msg_test", "session_id": "gws_test",
            "binding_decision": {"worker_id": 239, "specialist_instance_id": "spi_test",
                                 "session_id": "gws_test", "specialist_profile_id": "sp_test"},
            "specialist_project_map": {"map_version": 2, "milestones": [
                {"milestone_id": "mil_inputs", "title": "Inspect inputs"}]}}


def submit(folder, arguments=None, **updates):
    kwargs = dict(tool_name="submit_plan", tool_args=arguments or {"plan": plan()},
                  current_folder=str(folder), worker_id=239, worker_type="test",
                  worker_name="Test Specialist", specialist_instance_id="spi_test",
                  roster_entry_id="rw_test", gateway_context=context(), chat_run_id="chr_test")
    kwargs.update(updates)
    return routes._execute_worker_tool(**kwargs)


@pytest.fixture(autouse=True)
def no_runtime(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Plan submission must not dispatch or confirm execution")
    monkeypatch.setattr(routes, "dispatch_task", forbidden)
    monkeypatch.setattr(routes, "confirm_execution_action", forbidden)


def test_save_projects_one_canonical_plan_without_running(tmp_path):
    result = submit(tmp_path, {"plan": plan(target_milestone_ids=["mil_inputs", "mil_forged"])})
    assert result["ok"], result
    assert result["status"] == "saved"
    assert result["action_status"] == "awaiting_confirmation"
    summary = routes._submitted_worker_plan_session(str(tmp_path), [result], "spi_test")
    action = summary["current_action"]
    assert action["target_milestone_ids"] == ["mil_inputs"]
    assert action["target_project_map_version"] == 2
    assert action["execution_mode"] == "tool_loop"
    assert not action["confirmation"].get("confirmed_at")
    assert not action["confirmation"].get("confirmed_action_hash")
    assert not action["dispatch_id"]
    assert not action["output_files"]
    assert not action.get("started_at")
    bundle = bundles.read_task(str(tmp_path), action["action_id"], refresh=False)
    assert bundle["action_id"] == action["action_id"]
    graph = routes._load_plan_for_folder(str(tmp_path))
    nodes = [n for n in graph["nodes"] if n.get("action_id") == action["action_id"]]
    assert len(nodes) == 1


def test_same_turn_retries_are_durable_and_new_turn_can_add_plan(tmp_path):
    first = submit(tmp_path)
    repeated = submit(tmp_path)
    assert first["ok"] and repeated["ok"], (first, repeated)
    assert repeated["action_id"] == first["action_id"]
    assert repeated["version"] == first["version"]
    conflicting = submit(tmp_path, {"plan": plan(title="Different plan")})
    assert not conflicting["ok"] and "already submitted" in conflicting["reason"]
    second = submit(tmp_path, {"plan": plan(title="Independent task")}, chat_run_id="chr_second")
    assert second["ok"] and second["action_id"] != first["action_id"]
    replay = submit(tmp_path)
    assert replay["action_id"] == first["action_id"]  # not the newly selected second card
    stored = sessions.list_execution_sessions(str(tmp_path))
    assert sum(len(s.get("actions") or []) for s in stored) == 2


@pytest.mark.parametrize("extra", [
    {"status": "completed"}, {"action_id": "act_fake"}, {"replacement_of": {}},
    {"confirmation": {"status": "confirmed"}}, {"output_dir": "/tmp/overwrite"},
    {"dependencies": ["act_fake"]}, {"staged_notebook": {}}, {"specialist_instance_id": "spi_other"},
    {"specialist_plan": []},
    {"title": " "}, {"inputs": [" "]},
])
def test_invalid_or_authority_fields_rejected_without_ghost_tasks(tmp_path, extra):
    result = submit(tmp_path, {"plan": plan(**extra)})
    assert not result["ok"]
    assert sessions.list_execution_sessions(str(tmp_path)) == []
    assert not (tmp_path / "outputs").exists()


@pytest.mark.parametrize('field', ['completion_criteria', 'expected_outputs'])
def test_optional_legacy_checklists_may_be_empty(tmp_path, field):
    # Compact Task Plans describe deliverables in steps; old lists are optional.
    result = submit(tmp_path, {'plan': plan(**{field: []})})
    assert result['ok'] and result['status'] == 'saved'
    assert sessions.list_execution_sessions(str(tmp_path))[0]['current_action']['status'] == 'awaiting_confirmation'


def test_requires_gateway_binding_not_model_identity(tmp_path):
    result = submit(tmp_path, specialist_instance_id="spi_other")
    assert not result["ok"] and "Gateway-bound" in result["reason"]
    assert sessions.list_execution_sessions(str(tmp_path)) == []


def test_projection_failure_is_saved_not_a_failed_submission(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "_project_execution_action_to_plan", lambda *a: (_ for _ in ()).throw(RuntimeError("projection down")))
    first = submit(tmp_path)
    assert first["ok"] and first["projection_pending"]
    assert submit(tmp_path)["action_id"] == first["action_id"]


def test_removed_task_cannot_be_resurrected_by_retry(tmp_path, monkeypatch):
    first = submit(tmp_path)
    original = bundles.read_task
    monkeypatch.setattr(bundles, "read_task", lambda project, aid, **kw: {
        **original(project, aid, **kw), "deleted": True})
    repeated = submit(tmp_path)
    assert first["ok"] and not repeated["ok"]
    assert "deleted or merged" in repeated["reason"]


def tool_call(args):
    return {"id": "call_plan", "type": "function", "function": {
        "name": "submit_plan", "arguments": json.dumps(args)}}


@pytest.mark.parametrize("provider", ["", "openai_codex_oauth"])
@pytest.mark.parametrize("final_fails", [False, True])
def test_chat_loop_native_and_json_receive_real_receipt(tmp_path, monkeypatch, provider, final_fails):
    calls = []
    # The model uses the advertised compact schema; direct submissions above
    # separately retain coverage for full legacy Plan compatibility.
    model_plan = {key: value for key, value in plan().items()
                  if key in submission.COMPACT_PLAN_SCHEMA['properties']}
    def stream(**kwargs):
        request = kwargs["kwargs"]
        calls.append(deepcopy(request))
        if len(calls) == 1:
            if provider:
                assert "tools" not in request
                assert "submit_plan" in request["messages"][0]["content"]
                return json.dumps({"tool": "submit_plan", "args": {"plan": model_plan}}), []
            assert "submit_plan" in [t["function"]["name"] for t in request["tools"]]
            return "", [tool_call({"plan": model_plan})]
        content = request["messages"][-1]["content"]
        receipt = json.loads(content.split("] ", 1)[1] if provider else content)
        assert receipt["ok"] and receipt["action_status"] == "awaiting_confirmation"
        if final_fails:
            raise RuntimeError("model disconnected after saving plan")
        answer = "规划已保存，等待您确认启动。"
        return (json.dumps({"final": answer}) if provider else answer), []
    monkeypatch.setattr(routes, "_stream_worker_chat_completion_round", stream)
    receipts = []
    reply = routes._run_worker_chat_completion(client=object(), model_name="test",
        messages=[{"role": "user", "content": "Please prepare the analysis"}],
        current_folder=str(tmp_path), worker_id=239, worker_type="test", worker_name="Test",
        specialist_instance_id="spi_test", roster_entry_id="rw_test", gateway_context=context(),
        chat_run_id="chr_test", provider_type=provider, plan_submissions=receipts)
    assert "Task plan saved" in reply
    assert len(calls) == 1, 'Saved plans return without any additional model call'
    assert len(receipts) == 1 and receipts[0]["ok"]
    summary = routes._submitted_worker_plan_session(str(tmp_path), receipts, "spi_test")
    assert summary["current_action"]["action_id"] == receipts[0]["action_id"]
    assert progress.load(str(tmp_path), "roster:rw_test")["receipts"][0]["result"]["ok"]


def test_schema_is_registered_and_hidden_text_does_not_submit(tmp_path):
    names = [t["function"]["name"] for t in routes._worker_chat_control_tools()]
    assert names.count("submit_plan") == 1
    parsed = routes._extract_worker_chat_structured_payload(
        'Ready. <execution_action>' + json.dumps(plan()) + '</execution_action>')
    assert parsed["execution_action_status"] == "valid"  # still strip legacy display text
    assert routes._submitted_worker_plan_session(str(tmp_path), [], "spi_test") is None
    assert sessions.list_execution_sessions(str(tmp_path)) == []
    prompt = routes._load_worker_chat_system_prompt_template()
    assert "call submit_plan" in prompt
    assert "Add exactly one hidden JSON block after the visible reply using <execution_action>" not in prompt
