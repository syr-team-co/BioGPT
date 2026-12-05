import json
from copy import deepcopy
from pathlib import Path

import pytest

from test_task_bundle_service import proposal, confirm, complete, bundle_client as _bundle_client
from test_task_planning_service import change
from backend.services.files import task_bundle_service as bundles
from backend.services.files import task_revision_service as revisions
from backend.services.specialist import task_planning_service as planning
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.observer.observer_engine import observer_engine
from backend.services.observer.observer_store import ProjectObserverStore
from backend.services.session.project_task_tool_service import PROPOSAL_SCHEMA

bundle_client = _bundle_client  # Reuse the existing isolated Flask fixture.


def compact(action, *, summary="Use ggsci colors; annotation and statistics stay unchanged", strategy="reuse"):
    return {"change_summary": summary, "execution_strategy": strategy, "plan": change(action)["plan"]}


def submit(project, session, value=None):
    action = session["current_action"]
    return planning.submit_proposal(str(project), action["action_id"],
        specialist_instance_id=session["specialist_instance_id"], expected_version=action["version"],
        proposal=value or compact(action), chat_run_id="chat_revision")


def events(project):
    return [json.loads(line) for line in ProjectObserverStore.events_file(str(project)).read_text().splitlines()
            if line.strip() and 'task.bundle.change_' in line]


def snapshot(project):
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in project.rglob('*') if p.is_file()}


@pytest.mark.parametrize("status,strategy,intent", [
    ("completed", "reuse", "revise"), ("failed", "reuse", "resume"),
    ("awaiting_confirmation", "reuse", "rerun"), ("completed", "rebuild", "rerun"),
    ("failed", "rebuild", "rerun"),
])
def test_compact_contract_and_server_owned_intent(status, strategy, intent):
    previous = {"status": status, "execution_run_id": "r1"}
    result = planning.validate_proposal(compact(previous, strategy=strategy), previous, "modify")
    assert set(PROPOSAL_SCHEMA["required"]) == {"change_summary", "execution_strategy", "plan"}
    assert result["plan"]["execution_intent"] == intent
    assert not {"scale", "reuse", "recompute", "add", "replace", "delete"} & result.keys()
    assert result["plan"]["change_assessment"]["execution_strategy"] == strategy


def test_plan_diff_normalizes_output_roots_and_never_mutates_inputs():
    before = {"inputs": ["outputs/upstream/a.rds"], "expected_outputs": ["outputs/T008/plots/a.pdf"],
              "specialist_plan": ["Old colors"]}
    after = {"inputs": before["inputs"], "expected_outputs": ["plots/a.pdf", "tables/colors.csv"],
             "specialist_plan": ["Use ggsci"]}
    saved = deepcopy((before, after))
    diff = revisions.plan_diff(before, after, root_dir="outputs/T008")
    output = next(r for r in diff["fields"] if r["field"] == "expected_outputs")
    assert output["added"] == ["tables/colors.csv"] and not output["removed"]
    assert not any(r["field"] == "inputs" for r in diff["fields"])
    assert (before, after) == saved


def test_proposal_events_supersede_discard_idempotently_without_execution(tmp_path, bundle_client):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session["current_action"]
    original = snapshot(tmp_path / action["output_dir"])
    first = submit(tmp_path, session)
    assert submit(tmp_path, session)["planning_run_id"] == first["planning_run_id"]
    second = submit(tmp_path, session, compact(action, summary="Use a different palette; preserve all annotations"))
    draft, _ = planning.read(str(tmp_path), action["action_id"], first["planning_run_id"])
    assert draft["status"] == "superseded"
    url = f"/api/files/tasks/{action['action_id']}/planning/{second['planning_run_id']}"
    assert bundle_client.delete(url, json={}).status_code == 200
    assert bundle_client.delete(url, json={}).status_code == 200
    assert bundle_client.post(url + "/apply", json={}).status_code == 409
    names = [e["event_type"] for e in events(tmp_path)]
    assert names.count("task.bundle.change_proposed") == 2
    assert names.count("task.bundle.change_superseded") == 1
    assert names.count("task.bundle.change_discarded") == 1
    assert all(e["payload"]["proposal_id"] for e in events(tmp_path))
    assert sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"]) == action
    assert snapshot(tmp_path / action["output_dir"]) == original


def test_adopt_records_version_link_and_pending_context_is_not_a_result(tmp_path, bundle_client):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    original = session["current_action"]
    receipt = submit(tmp_path, session)
    aid = original["action_id"]
    before = snapshot(tmp_path)
    pack = observer_engine.build_context_pack(str(tmp_path), specialist_instance_id=session["specialist_instance_id"])
    assert "draft ready (not executed)" in pack["text"]
    assert pack["accounting"]["estimated_tokens"] <= pack["accounting"]["budget"]
    assert snapshot(tmp_path) == before

    url = f"/api/files/tasks/{aid}/planning/{receipt['planning_run_id']}"
    fetched = bundle_client.get(url).get_json()["data"]
    assert fetched["plan_diff"]["fields"] and fetched["run"]["can_apply"]
    assert bundle_client.post(url + "/apply", json={}).status_code == 200
    assert bundle_client.post(url + "/apply", json={}).status_code == 200
    fresh = sessions.get_execution_action(str(tmp_path), session["session_id"], aid)
    assert fresh["status"] == "awaiting_confirmation" and fresh["delivery_version"] == 2
    assert fresh["change_assessment"]["proposal_id"] == receipt["planning_run_id"]
    adopted = [e for e in events(tmp_path) if e["event_type"] == "task.bundle.change_adopted"]
    assert len(adopted) == 1 and adopted[0]["payload"]["execution_started"] is False
    assert adopted[0]["payload"]["base_execution_run_id"] == original["execution_run_id"]
    assert adopted[0]["payload"]["execution_run_id"] == fresh["execution_run_id"]
    versions = observer_engine.query_project_tasks(str(tmp_path), query=aid, view="versions")
    assert versions["pending_proposal"] is None
    assert [(r["delivery_version"], r["status"]) for r in versions["versions"]] == [(2, "awaiting_confirmation"), (1, "completed")]
    pack = observer_engine.build_context_pack(str(tmp_path))
    assert "retained completed v1" in pack["text"] and "draft ready" not in pack["text"]


def test_large_plan_and_diff_pages_are_bounded_lossless_and_read_only(tmp_path):
    session = proposal(tmp_path)
    action = session["current_action"]
    action["instruction"] = "Detailed instructions: " + "preserve annotations; " * 800
    # Exercise reading an existing large plan, not an extra model or mutation endpoint.
    from backend.services.biolab.workspace.workspace_paths import execution_session_file_path
    path = Path(execution_session_file_path(str(tmp_path), session["session_id"]))
    saved = bundles.read_json(path)
    saved["current_action"]["instruction"] = action["instruction"]
    for row in saved.get("actions") or []:
        if row["action_id"] == action["action_id"]:
            row["instruction"] = action["instruction"]
    bundles.write_json(path, saved)
    before = snapshot(tmp_path)
    chunks, offset = [], 0
    while True:
        page = observer_engine.query_project_tasks(str(tmp_path), query=action["action_id"], view="version_plan", offset=offset)
        assert len(json.dumps(page, ensure_ascii=False)) < 6000
        chunks.append(page["plan_json_chunk"])
        if "next_offset" not in page:
            break
        offset = page["next_offset"]
    assert len(chunks) > 1
    assert json.loads("".join(chunks))["instruction"] == action["instruction"]
    diff = revisions.plan_diff({}, {"title": "New", "instruction": action["instruction"],
        "specialist_plan": ["Changed"], "inputs": ["new.rds"], "expected_outputs": ["plot.pdf"]})
    rows, offset = [], 0
    while True:
        page = revisions.diff_summary(diff, offset=offset)
        assert len(json.dumps(page, ensure_ascii=False)) < 6000
        rows.extend(page["fields"])
        if "next_offset" not in page:
            break
        offset = page["next_offset"]
    assert len(rows) == len(diff["fields"])
    instruction = next(row for row in rows if row["field"] == "instruction")
    assert instruction["after_preview"]["truncated"] is True
    assert snapshot(tmp_path) == before


def test_stale_adoption_audited_once_but_reads_never_write(tmp_path, bundle_client):
    session = proposal(tmp_path)
    receipt = submit(tmp_path, session)
    action = session["current_action"]
    proposal(tmp_path, title="Concurrent change", replacement=action)
    url = f"/api/files/tasks/{action['action_id']}/planning/{receipt['planning_run_id']}"
    before = snapshot(tmp_path)
    assert bundle_client.get(url).get_json()["data"]["run"]["proposal_status"] == "stale"
    assert snapshot(tmp_path) == before
    for _ in range(2):
        assert bundle_client.post(url + "/apply", json={}).status_code == 409
    assert sum(e["event_type"] == "task.bundle.change_invalidated" for e in events(tmp_path)) == 1


def test_old_saved_proposals_are_not_rewritten_on_review(tmp_path, bundle_client):
    session = proposal(tmp_path)
    action = session["current_action"]
    receipt = submit(tmp_path, session, change(action))
    path = planning._draft_path(str(tmp_path), action["action_id"], receipt["planning_run_id"])
    draft = bundles.read_json(path)
    for key in ("change_summary", "execution_strategy"):
        draft["proposal"].pop(key, None)
    draft.pop("plan_diff", None)
    draft.pop("base_plan", None)
    bundles.write_json(path, draft)
    before = snapshot(tmp_path)
    url = f"/api/files/tasks/{action['action_id']}/planning/{receipt['planning_run_id']}"
    result = bundle_client.get(url).get_json()["data"]
    assert result["run"]["can_apply"] and result["plan_diff"]["fields"]
    assert snapshot(tmp_path) == before
    assert bundle_client.post(url + "/apply", json={}).status_code == 200


def test_version_queries_are_scoped_paginated_and_read_only(tmp_path):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = session["current_action"]
    session = proposal(tmp_path, title="PC30", replacement=old)
    new = session["current_action"]
    other = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, title="Another task")))["current_action"]
    before = snapshot(tmp_path)
    kwargs = dict(query=old["action_id"], view="version_plan", execution_run_id=old["execution_run_id"])
    chunks, offset = [], 0
    while True:
        result = observer_engine.query_project_tasks(str(tmp_path), **kwargs, offset=offset)
        chunks.append(result["plan_json_chunk"])
        if "next_offset" not in result:
            break
        offset = result["next_offset"]
    assert json.loads("".join(chunks))["title"] == old["title"]
    diff = observer_engine.query_project_tasks(str(tmp_path), query=old["action_id"], view="version_diff",
        execution_run_id=old["execution_run_id"], compare_execution_run_id=new["execution_run_id"])
    assert any(r["field"] == "title" for r in diff["fields"])
    assert diff["kind"] == "planning_difference"
    with pytest.raises(ValueError):
        observer_engine.query_project_tasks(str(tmp_path), **{**kwargs, "execution_run_id": other["execution_run_id"]})
    with pytest.raises(ValueError):
        observer_engine.query_project_tasks(str(tmp_path), **{**kwargs, "execution_run_id": "../../secret"})
    assert snapshot(tmp_path) == before
