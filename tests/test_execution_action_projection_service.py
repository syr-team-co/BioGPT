from __future__ import annotations

import json

import pytest

from backend.services.biolab.execution_action_projection_service import reconcile_action_lifecycles


def _fixture(tmp_path, *, action_changes=None, node_changes=None):
    action = {
        "action_id": "act_one", "version": 3, "status": "completed",
        "execution_run_id": "legacy_act_one", "execution_status": "succeeded",
        "result_status": "conclusive", "updated_at": None,
        "summary": "Old raw execution summary", "output_files": ["outputs/report.md"],
        "result_digest": {"result_id": "res_one", "goal_status": "met",
                          "direct_answer": "Reached the step limit; tell me how to continue."},
    }
    action.update(action_changes or {})
    node = {
        "id": "act_one", "action_id": "act_one", "type": "execution_action",
        "execution_session_id": "exec_one", "action_version": 3,
        "execution_run_id": "legacy_act_one", "action_status": "completed", "status": "success",
        "execution_status": "succeeded", "result_status": "conclusive",
        "summary": "Reviewed execution summary", "outputs": ["outputs/verified.md"],
        "result_digest": {"result_id": "res_one", "goal_status": "met"},
        "task_scientific_result": {"schema_version": 5, "classification_revision": 8,
                                   "answer": "Technical prerequisites completed; no biological conclusion."},
        "dependencies": ["act_upstream"], "position": {"x": 100, "y": 200},
    }
    node.update(node_changes or {})
    session_path = tmp_path / ".biolab" / "sessions" / "execution" / "exec_one" / "session.json"
    session_path.parent.mkdir(parents=True)
    session_path.write_text(json.dumps({"session_id": "exec_one", "actions": [action]}), encoding="utf-8")
    return {"nodes": [node]}


def test_unchanged_legacy_terminal_preserves_reviewed_projection_and_is_idempotent(tmp_path):
    plan = _fixture(tmp_path)
    result, changed = reconcile_action_lifecycles(str(tmp_path), plan)
    assert not changed
    assert result == plan
    assert reconcile_action_lifecycles(str(tmp_path), result) == (result, False)


@pytest.mark.parametrize("identity_change", [
    {"result_digest": {"result_id": "res_new", "goal_status": "met", "direct_answer": "New reviewed answer"}},
    {"execution_run_id": "run_new", "result_digest": {
        "result_id": "res_one", "goal_status": "met", "direct_answer": "New run answer"}},
])
def test_new_result_or_run_refreshes_old_scientific_result(tmp_path, identity_change):
    plan = _fixture(tmp_path, action_changes=identity_change)
    result, changed = reconcile_action_lifecycles(str(tmp_path), plan)
    assert changed
    assert result["nodes"][0]["task_scientific_result"]["answer"] == identity_change["result_digest"]["direct_answer"]
    assert reconcile_action_lifecycles(str(tmp_path), result) == (result, False)


@pytest.mark.parametrize("visibility", [
    {"deleted": True}, {"hidden": True}, {"archived": True},
    {"merged_into_action_id": "act_main"}, {"graph_state": "superseded"},
    {"graph_state": "hidden"}, {"superseded_by_action_id": "act_new"},
    {"merge_review_status": "needs_review"},
])
def test_noncurrent_card_is_not_rewritten_by_old_execution_receipt(tmp_path, visibility):
    plan = _fixture(tmp_path, node_changes={**visibility, "action_status": "running", "status": "running"})
    assert reconcile_action_lifecycles(str(tmp_path), plan) == (plan, False)


@pytest.mark.parametrize("repair_ancillary_field", [False, True])
def test_historical_cancelled_card_does_not_gain_stop_visibility(tmp_path, repair_ancillary_field):
    changes = {"action_status": "cancelled", "status": "cancelled", "execution_status": "cancelled",
               "result_status": "not_reviewed", "result_digest": None, "task_scientific_result": None}
    if repair_ancillary_field:
        changes["result_status"] = None
    plan = _fixture(tmp_path, node_changes=changes, action_changes={
        "status": "cancelled", "execution_status": "cancelled", "result_status": "not_reviewed",
        "result_digest": None, "stop_requested_at": "2026-08-26T03:50:39Z",
    })
    result, _changed = reconcile_action_lifecycles(str(tmp_path), plan)
    assert "stop_requested_at" not in result["nodes"][0]
    assert result["nodes"][0]["summary"] == plan["nodes"][0]["summary"]
    assert reconcile_action_lifecycles(str(tmp_path), result) == (result, False)


def test_new_running_to_cancelled_transition_retains_explicit_stop(tmp_path):
    plan = _fixture(tmp_path, node_changes={
        "action_status": "running", "status": "running", "execution_status": "running",
        "result_status": "not_reviewed", "result_digest": None, "task_scientific_result": None,
    }, action_changes={
        "status": "cancelled", "execution_status": "cancelled", "result_status": "not_reviewed",
        "result_digest": None, "stop_requested_at": "2026-09-20T04:00:00Z",
    })
    result, changed = reconcile_action_lifecycles(str(tmp_path), plan)
    assert changed
    assert result["nodes"][0]["stop_requested_at"] == "2026-09-20T04:00:00Z"
    assert result["nodes"][0]["status"] == "cancelled"


def test_legacy_interruption_cleanup_does_not_replace_reviewed_summary(tmp_path):
    plan = _fixture(tmp_path, node_changes={
        "status": "idle", "blocked_reason": "stale_running_execution_session_not_active",
        "interruption_message": "Obsolete interruption", "resume_required": True,
    })
    result, changed = reconcile_action_lifecycles(str(tmp_path), plan)
    assert changed
    node = result["nodes"][0]
    assert node["status"] == "success" and "interruption_message" not in node
    assert node["task_scientific_result"] == plan["nodes"][0]["task_scientific_result"]
    assert node["summary"] == plan["nodes"][0]["summary"]
    assert reconcile_action_lifecycles(str(tmp_path), result) == (result, False)


def test_active_action_updates_pause_controls_even_when_status_is_unchanged(tmp_path):
    plan = _fixture(tmp_path, node_changes={
        "action_status": "running", "status": "running", "execution_status": "running",
        "result_status": "not_reviewed", "result_digest": None, "task_scientific_result": None,
        "pause_state": None, "pause_requested": False, "tool_calls": [],
    }, action_changes={
        "status": "running", "execution_status": "running", "result_status": "not_reviewed",
        "result_digest": None, "pause_state": "paused", "pause_requested": True,
        "tool_calls": [{"call_id": "call_latest", "status": "completed"}],
    })
    result, changed = reconcile_action_lifecycles(str(tmp_path), plan)
    assert changed
    node = result["nodes"][0]
    assert node["action_status"] == "running"
    assert node["pause_state"] == "paused" and node["pause_requested"] is True
    assert node["tool_calls"] == [{"call_id": "call_latest", "status": "completed"}]
    assert reconcile_action_lifecycles(str(tmp_path), result) == (result, False)
