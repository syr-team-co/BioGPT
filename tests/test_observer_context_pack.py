import os

import pytest

from backend.services.files import task_bundle_service as bundles
from backend.services.observer.observer_engine import observer_engine
from backend.services.observer import project_context as context
from test_project_task_context_service import seed


def map_state(project):
    state = {"revision": 8, "updated_at": "2026-09-25T08:00:00Z", "specialists": {
        "spi_1": {"project_map": {"map_version": 3, "direction": "Deliver analysis",
            "current_task": "Discuss colors", "milestones": [
                {"milestone_id": "mil_1", "title": "Review figures", "status": "awaiting_user_acceptance"}]}},
        "spi_2": {"project_map": {"map_version": 4, "direction": "PRIVATE_OTHER_MAP"}},
    }}
    bundles.write_json(project / ".biolab/observer/state.json", state)
    return state


def files(project):
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in project.rglob("*") if p.is_file()}


def test_goal_context_prioritizes_focus_and_omits_stale_navigation_fields(tmp_path):
    state = map_state(tmp_path)
    project_map = state["specialists"]["spi_1"]["project_map"]
    project_map.update(phase="STALE_PHASE", current_task="STALE_TASK", next_step="STALE_NEXT")
    project_map["milestones"] = [{"milestone_id": "done", "title": "Old delivery", "status": "completed"},
        {"milestone_id": "pending", "title": "More analysis", "status": "pending"},
        {"milestone_id": "focus", "title": "Review new results", "status": "pending", "focused": True}]
    bundles.write_json(tmp_path / ".biolab/observer/state.json", state)
    pack = observer_engine.build_context_pack(str(tmp_path), specialist_instance_id="spi_1")
    assert pack["project_map"]["milestones"][0]["milestone_id"] == "focus"
    assert pack["project_map"]["completed_count"] == 1
    assert pack["project_map"]["unfinished_count"] == 2
    assert not any(text in pack["text"] for text in ("STALE_PHASE", "STALE_TASK", "STALE_NEXT"))
    queried = context.query_project_map(str(tmp_path), specialist_instance_id="spi_1")
    assert queried["milestones"][-1]["focused"] is True
    assert "current_task" not in queried["project_map"]


def test_single_directory_keeps_all_specialists_without_duplicate_results(tmp_path):
    seed(tmp_path, task="T008")
    seed(tmp_path, worker=2, task="T013", result_digest={"direct_answer": "UNRELATED_REPORT " * 5000})
    map_state(tmp_path)
    before = files(tmp_path)
    pack = observer_engine.build_context_pack(str(tmp_path), specialist_instance_id="spi_1")
    assert [r["task_no"] for r in pack["task_directory"]] == ["T008", "T013"]
    assert pack["text"].count("act_1") == 1
    assert "UNRELATED_REPORT" not in pack["text"]
    assert "PRIVATE_OTHER_MAP" not in pack["text"]
    assert pack["project_map"]["milestones"][0]["status"] == "awaiting_user_acceptance"
    assert pack["focus"] is None and pack["evidence_index"] == []
    assert before == files(tmp_path)


def test_focus_keeps_full_plan_and_resolves_evidence_paths(tmp_path, monkeypatch):
    action, _ = seed(tmp_path, task="T008")
    map_state(tmp_path)
    selected = {"action_id": action["action_id"], "expected_action_version": 1,
        "operation": "modify", "plan": {"title": "Annotation", "specialist_plan": ["Use ggsci"],
        "inputs": ["outputs/T004/object.rds"], "completion_criteria": ["Original annotations preserved"]},
        "pending_proposal": {"scale": "minor"}, "current_outputs": action["output_files"],
        "last_result": "DUPLICATE_RESULT_BODY"}
    from backend.services.files import file_location_service
    monkeypatch.setattr(file_location_service, "view_paths", lambda project, paths: ["organized/report.md"])
    pack = observer_engine.build_context_pack(str(tmp_path), specialist_instance_id="spi_1", focus_context=selected)
    assert pack["focus"]["plan"] == selected["plan"]
    assert pack["focus"]["expected_action_version"] == 1
    assert pack["focus"]["pending_proposal"] == {"scale": "minor"}
    assert pack["evidence_index"] == [{"producer_action_id": "act_1", "path": "organized/report.md", "kind": "recorded_output"}]
    assert "DUPLICATE_RESULT_BODY" not in pack["text"]
    assert selected["current_outputs"] == ["outputs/T008/report.md"]


@pytest.mark.parametrize("budget", [512, 1200, 3500])
def test_large_project_and_plan_are_bounded_with_retrieval_pointers(tmp_path, budget):
    for i in range(60):
        seed(tmp_path, worker=i, task=f"T{i:03d}")
    selected = {"action_id": "act_1", "expected_action_version": 1, "operation": "modify",
                "plan": {"instruction": "KEEP_OR_RETRIEVE_FULL_PLAN " * 6000},
                "current_outputs": [f"outputs/T001/{i}.csv" for i in range(60)]}
    pack = observer_engine.build_context_pack(str(tmp_path), focus_context=selected, max_tokens=budget)
    assert pack["accounting"]["estimated_tokens"] <= budget
    assert pack["task_total"] == 60
    assert "plan" not in pack["focus"]
    assert pack["focus"]["read_plan"]["target_action_id"] == "act_1"
    assert pack["focus"]["expected_action_version"] == 1
    assert pack["omitted"]["plan"]
    assert "query_project_tasks" in pack["text"]
    assert observer_engine.query_project_tasks(str(tmp_path), query="T059")["tasks"][0]["task_no"] == "T059"


def test_fresh_status_and_deletion_override_stale_observer_projection(tmp_path):
    action, path = seed(tmp_path, task="T008")
    state = map_state(tmp_path)
    state["tasks"] = {"act_1": {"task_id": "act_1", "status": "succeeded"}}
    bundles.write_json(tmp_path / ".biolab/observer/state.json", state)
    assert observer_engine.build_context_pack(str(tmp_path))["task_directory"][0]["status"] == "completed"
    session = bundles.read_json(path)
    session["actions"][0]["status"] = "cancelled"
    bundles.write_json(path, session)
    pack = observer_engine.build_context_pack(str(tmp_path))
    assert pack["task_directory"][0]["status"] == "cancelled"
    assert observer_engine.query_project_tasks(str(tmp_path), query="T008")["tasks"][0]["status"] == "cancelled"
    bundles.write_json(bundles._state_path(str(tmp_path), action["action_id"]), {"action_id": action["action_id"], "deleted": True})
    assert observer_engine.build_context_pack(str(tmp_path))["task_total"] == 0


def test_unknown_specialist_has_no_other_map_and_empty_read_has_no_writes(tmp_path):
    before = files(tmp_path)
    assert observer_engine.build_context_pack(str(tmp_path))["task_total"] == 0
    assert before == files(tmp_path)
    map_state(tmp_path)
    assert observer_engine.query_project_tasks(str(tmp_path), view="project_map", specialist_instance_id="spi_1")["project_map"]["map_version"] == 3
    assert not observer_engine.query_project_tasks(str(tmp_path), view="project_map", specialist_instance_id="missing")["milestones"]


def test_projection_cache_refreshes_and_returned_maps_cannot_mutate_cache(tmp_path):
    state = map_state(tmp_path)
    first = context._read_observer_view(str(tmp_path))
    first["specialists"]["spi_1"]["direction"] = "BAD_MUTATION"
    assert context._read_observer_view(str(tmp_path))["specialists"]["spi_1"]["direction"] == "Deliver analysis"
    path = tmp_path / ".biolab/observer/state.json"
    stamp = path.stat().st_mtime_ns
    state["revision"] = 9
    state["specialists"]["spi_1"]["project_map"]["map_version"] = 4
    bundles.write_json(path, state)
    os.utime(path, ns=(stamp, stamp))
    assert observer_engine.build_context_pack(str(tmp_path), specialist_instance_id="spi_1")["project_map"]["map_version"] == 4


def test_concurrent_deletion_or_edit_does_not_inject_stale_selected_plan(tmp_path):
    action, path = seed(tmp_path)
    selected = {"action_id": action["action_id"], "expected_action_version": 1,
                "plan": {"instruction": "STALE_PLAN_CONTENT"}}
    session = bundles.read_json(path)
    session["actions"][0]["version"] = 2
    bundles.write_json(path, session)
    pack = observer_engine.build_context_pack(str(tmp_path), focus_context=selected)
    assert pack["focus"]["selection_stale"]
    assert "STALE_PLAN_CONTENT" not in pack["text"]
    session["actions"][0]["deleted"] = True
    bundles.write_json(path, session)
    pack = observer_engine.build_context_pack(str(tmp_path), focus_context=selected)
    assert pack["focus"]["availability"] == "not_found"
    assert "STALE_PLAN_CONTENT" not in pack["text"]


def test_unavailable_context_is_not_treated_as_an_empty_project(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise ValueError("malformed stored metadata")
    monkeypatch.setattr(context, "_catalog", unavailable)
    monkeypatch.setattr(context, "_read_observer_view", unavailable)
    pack = observer_engine.build_context_pack(str(tmp_path))
    assert pack["overview"]["task_count"] is None
    assert pack["project_map"] is None
    assert "do not bootstrap" in pack["text"]
    assert "task_index" in pack["omitted"]


def test_map_query_is_scoped_for_chat_and_execution_tools(tmp_path):
    from backend.routes import worker_routes as routes
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    map_state(tmp_path)
    args = {"view": "project_map", "specialist_instance_id": "spi_2"}
    result = routes._execute_worker_tool(tool_name="query_project_tasks", tool_args=args,
        current_folder=str(tmp_path), worker_type="Test", worker_name="Robin", worker_id=1,
        specialist_instance_id="spi_1")
    ctx = loop._ToolContext(container=None, worker_id=1, pidfile=None, on_output=lambda *a: None,
                           project_path=str(tmp_path), specialist_instance_id="spi_1")
    code, text = loop._execute_tool(ctx, "query_project_tasks", args)
    assert code == 0 and "PRIVATE_OTHER_MAP" not in text
    assert result["project_map"]["map_version"] == 3
