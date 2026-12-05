from copy import deepcopy

import pytest
from test_mapcore_store import store
from test_mapcore_task_commands import commands, create, propose, SPECIALIST, HUMAN, plan
from test_mapcore_planning_adapters import live, client
from test_mapcore_execution import confirm

from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.store import MapCoreConflict
from backend.services.session.plan_submission_service import TOOL_SPEC, validate_submission
from backend.services.session.task_unit_protocol import assemble_scope
from backend.services.files.task_revision_service import plan_diff


def compact(operations=None, **fields):
    return {"title": "Task", "operations": operations or ["first_run"],
            "specialist_plan": ["Read inputs and explain the result"], "inputs": [], **fields}


def test_model_protocol_has_optional_resources_and_no_required_checklists():
    assert set(TOOL_SPEC["function"]["parameters"]["properties"]["plan"]["properties"]) == {
        "title", "specialist_plan", "inputs", "expected_outputs", "planned_skills", "code_provenance"}
    assert TOOL_SPEC["function"]["parameters"]["properties"]["plan"]["required"] == [
        "title", "specialist_plan", "inputs"]
    assert validate_submission({"plan": compact()})["completion_criteria"] == []
    assert validate_submission({"plan": compact()})["expected_outputs"] == []
    resources = {"planned_skills": [{"location": "/workspace/skills/test/SKILL.md", "reason": "Analysis guide"}],
                 "code_provenance": {"mode": "referenced", "references": [
                     {"source_type": "file", "location": "scripts/reference.R", "summary": "Existing method"}]}}
    result = assemble_scope({"plan": compact(["append"], **resources)})["plan"]
    assert all(result[k] == v for k, v in resources.items())
    with pytest.raises(ValueError, match="combined"):
        validate_submission({"plan": compact(["first_run", "append"])})


def test_scoped_append_does_not_inherit_old_checklists_or_remove_analysis(commands):
    task = create(commands)
    before = commands.current(task["action_id"])[0]["plan"]
    new = compact(["append"], specialist_plan=["Compare thresholds"])
    receipt = commands.submit_proposal(task["action_id"], actor=SPECIALIST, expected_version=1,
        proposal={"plan": new}, request_id="append")
    draft, _ = commands.read_proposal(task["action_id"], receipt["planning_run_id"])
    assert commands.current(task["action_id"])[0]["plan"] == before
    assert draft["proposal"]["plan"]["specialist_plan"] == ["Compare thresholds"]
    assert draft["proposal"]["plan"]["expected_outputs"] == []
    assert draft["proposal"]["plan"]["completion_criteria"] == []
    assert draft["plan_diff"] == {"kind": "current_work_scope", "fields": [],
        "note": "This plan describes this round only. Earlier analysis and existing results are not removed by omission."}
    commands.adopt(task["action_id"], receipt["planning_run_id"], actor=HUMAN, request_id="adopt")
    assert "operations" not in commands.current(task["action_id"])[0]["plan"]


def test_explicit_file_effects_do_not_need_retired_operation_classification():
    for publication in ({"remove": ["old.csv"]}, {"replace": ["old.csv"]}):
        result = assemble_scope({"plan": {"title": "Update", "specialist_plan": ["Change requested files"], "inputs": []},
                                 "publication": publication})
        assert "operations" not in result["plan"] and result["publication"][next(iter(publication))] == ["old.csv"]
    assert assemble_scope({"plan": compact(["modify", "remove"]),
        "publication": {"replace": ["plot.pdf"], "remove": ["old.csv"]}})["publication"]["remove"] == ["old.csv"]


def test_inputs_can_change_before_first_run_without_fossil_edges(commands):
    a, b = create(commands, "a"), create(commands, "b")
    target = create(commands, "target", inputs=[a["output_dir"]])
    draft = propose(commands, target["action_id"], inputs=[b["output_dir"]])
    commands.adopt(target["action_id"], draft["planning_run_id"], actor=HUMAN, request_id="adopt")
    edges = commands.store.list_entities("p1", entity_type="dependency")["items"]
    assert len(edges) == 1
    assert edges[0]["payload"]["producer_id"] == b["action_id"]
    assert not edges[0]["payload"]["baseline"]


def test_run_is_authority_and_unit_read_is_non_mutating(commands):
    task = create(commands, inputs=[])
    runtime = ExecutionCommands(commands.store, "p1")
    run = confirm(runtime, task)
    from test_mapcore_task_commands import status
    status(commands, task["action_id"], "completed", summary="stale projection")
    head = commands.store.project("p1")["head_seq"]
    unit = commands.unit_view(task["action_id"])
    assert set(unit) == {"basic", "plan", "run", "results"}
    assert unit["basic"]["baseline_frozen"]
    assert unit["run"]["status"] == "confirmed"
    assert unit["run"]["execution_run_id"] == run["execution_run_id"]
    assert commands.current(task["action_id"])[1]["status"] == "confirmed"
    assert commands.store.project("p1")["head_seq"] == head


def test_skill_display_metadata_is_not_a_removed_skill():
    before = plan(planned_skills=[{"location": "/workspace/skills/test", "display_name": "Test", "reason": "old"}])
    after = deepcopy(before)
    after["planned_skills"] = [{"location": "/workspace/skills/test", "reason": "new"}]
    assert not plan_diff(before, after)["fields"]


def test_human_plan_edit_http_saves_directly_and_rejects_stale_pointer(live, monkeypatch):
    root, tasks = live
    task = create(tasks)
    api = client(root, monkeypatch)
    url = "/api/files/tasks/" + task["action_id"]
    data = {"project_path": root, "expected_action_version": 1, "expected_proposal_id": None,
            "proposal": {"plan": compact(title="Human edited")}}
    headers = {"Origin": "http://localhost"}
    response = api.post(url + "/plan", json=data, headers=headers)
    assert response.status_code == 200, response.json
    assert response.json['data']['status'] == 'plan_saved'
    assert tasks.current(task["action_id"])[1]["title"] == "Human edited"
    assert tasks.current(task["action_id"])[1]["execution_run_id"] is None
    again = api.post(url + "/plan", json=data, headers=headers)
    assert again.status_code == 409
    assert tasks.current(task["action_id"])[1]['delivery_version'] == 1
    assert tasks.store.list_entities('p1', entity_type='execution_run')['items'] == []
    view = api.get(url + "/unit", query_string={"project_path": root})
    assert view.status_code == 200
    assert view.json["data"]["plan"]["confirmation"] == "pending"
