from pathlib import Path
import json
import os
import shutil

import pytest

from backend.services.files import task_bundle_service as bundles
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.biolab.task_dependency_resolver_service import dependency_readiness


def proposal(project, title="PC20", inputs=None, replacement=None, **extra):
    return sessions.propose_execution_action(str(project), worker_id=42, worker_type="Python", specialist_instance_id="spi_bundle", action={
        "execution_mode": "tool_loop", "title": title, "instruction": f"Calculate {title}",
        "specialist_plan": [f"Calculate {title} then inspect results"],
        "code_provenance": {"mode": "self_written", "references": []},
        "inputs": inputs or [], "expected_outputs": ["tables/result.csv"],
        "completion_criteria": ["Result table is readable"],
        **({"replacement_of": {"action_id": replacement["action_id"], "task_no": replacement["task_no"],
                               "expected_action_version": replacement["version"]}} if replacement else {}),
        **extra,
    })


def confirm(project, session):
    action = session["current_action"]
    return sessions.confirm_execution_action(str(project), session["session_id"], action["action_id"],
        expected_action_version=action["version"], expected_action_hash=action["action_hash"])


def complete(project, session):
    action = session["current_action"]
    artifact = project / action["expected_outputs"][0]
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("PC,value\n20,12\n", encoding="utf-8")
    return sessions.update_execution_action_status(str(project), session["session_id"], action["action_id"],
        status="completed", execution_run_id=action["execution_run_id"], output_files=[artifact.relative_to(project).as_posix()],
        summary="Calculated PC20: value 12", result_digest={"goal_status": "met"})


def test_delivery_edition_advances_only_after_completion(tmp_path):
    first = proposal(tmp_path)["current_action"]
    assert first["delivery_version"] == 1
    pending = proposal(tmp_path, title="PC30", replacement=first)["current_action"]
    assert pending["version"] > first["version"] and pending["delivery_version"] == 1
    state = bundles.read_task(str(tmp_path), first["action_id"])
    sessions.update_execution_action_status(str(tmp_path), state["session_id"], first["action_id"],
        status="failed", execution_run_id=pending["execution_run_id"])
    failed = sessions.get_execution_action(str(tmp_path), state["session_id"], first["action_id"])
    continued = proposal(tmp_path, title="PC30 plus extra plot", replacement=failed,
        execution_intent="resume", base_execution_run_id=failed["execution_run_id"], delivery_version=99)
    assert continued["current_action"]["delivery_version"] == 1  # Cannot forge the display edition either.
    finished = complete(tmp_path, confirm(tmp_path, continued))["current_action"]
    updated = proposal(tmp_path, title="Additional figures", replacement=finished)["current_action"]
    assert updated["delivery_version"] == 2
    edited = proposal(tmp_path, title="Additional figures and tables", replacement=updated)["current_action"]
    assert edited["delivery_version"] == 2
    history = bundles.history(str(tmp_path), first["action_id"])
    assert [r["delivery_version"] for r in history] == [1, 1]  # The next proposal has not run yet.


def test_legacy_delivery_editions_are_derived_without_rewriting_receipts():
    state = {"runs": [dict(execution_run_id=f"r{i}", attempt_no=i, status=status, plan_version=i * 3)
        for i, status in enumerate(["failed", "cancelled", "completed", "failed", "completed", "running"], 1)]}
    original = json.dumps(state, sort_keys=True)
    assert [r["delivery_version"] for r in bundles.delivery_history(state)] == [1, 1, 1, 2, 2, 3]
    assert bundles.delivery_version(state, {"execution_run_id": "r4"}) == 2
    assert json.dumps(state, sort_keys=True) == original


def test_pause_acknowledgement_and_edit_release_are_run_and_token_scoped(tmp_path):
    session = confirm(tmp_path, proposal(tmp_path))
    action = session["current_action"]
    project, sid, aid, run = str(tmp_path), session["session_id"], action["action_id"], action["execution_run_id"]
    sessions.update_execution_action_status(project, sid, aid, status="running", execution_run_id=run)
    session = sessions.set_execution_action_pause(project, sid, aid, paused=True,
        expected_action_version=action["version"], actor_id="test", pause_token="p1")
    assert session["current_action"]["pause_state"] == "pausing"
    assert sessions.acknowledge_execution_action_pause(project, sid, aid, "stale", "p1") is None
    assert sessions.acknowledge_execution_action_pause(project, sid, aid, run, "stale") is None
    with pytest.raises(ValueError, match="changed"):
        sessions.claim_paused_execution_release(project, sid, aid, run, action["version"], "p1")
    ack = sessions.acknowledge_execution_action_pause(project, sid, aid, run, "p1")
    assert ack["current_action"]["pause_state"] == "paused"
    assert ack["current_action"]["status"] == "running"  # A pause never fabricates completion/cancellation.
    sessions.claim_paused_execution_release(project, sid, aid, run, action["version"], "p1")
    with pytest.raises(ValueError, match="released"):
        sessions.set_execution_action_pause(project, sid, aid, paused=False,
            expected_action_version=action["version"], actor_id="test")
    assert (tmp_path / action["task_root_dir"]).is_dir()


def test_edit_is_draft_and_cannot_forge_verified_completion(tmp_path):
    session = confirm(tmp_path, proposal(tmp_path))
    action = session["current_action"]
    exported = tmp_path / action["output_dir"] / "contract.json"
    original = exported.read_bytes()
    card = tmp_path / action["task_root_dir"] / "task_card.json"
    raw = json.loads(card.read_text())
    raw.update(title="PC30", status="completed", result_digest={"goal_status": "met"})
    card.write_text(json.dumps(raw))
    state = bundles.read_task(str(tmp_path), action["action_id"])
    assert state["plan"]["title"] == "PC30"
    assert state["plan_version"] == 2
    assert "status" not in state["plan"]
    current = sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"])
    assert current["title"] == "PC20" and current["status"] == "confirmed"
    assert exported.read_bytes() == original
    # Editing the exported receipt also cannot modify trusted execution history.
    bundles.write_json(exported.parent / "run.json", {"status": "completed"})
    assert bundles.history(str(tmp_path), action["action_id"], action["execution_run_id"])["status"] == "confirmed"


def test_automatic_discovery_is_throttled_and_does_not_prepare_execution(tmp_path, monkeypatch):
    session = proposal(tmp_path)
    action = session['current_action']
    clock = [100.0]
    monkeypatch.setattr(bundles.time, 'monotonic', lambda: clock[0])
    walks = []
    original_walk = bundles.os.walk

    def tracked_walk(*args, **kwargs):
        walks.append(args[0])
        return original_walk(*args, **kwargs)

    monkeypatch.setattr(bundles.os, 'walk', tracked_walk)
    bundles.reconcile(str(tmp_path), auto_discover=True)
    for _ in range(3):
        bundles.reconcile(str(tmp_path), auto_discover=True)
    assert len(walks) == 1
    clock[0] = 161
    bundles.reconcile(str(tmp_path), auto_discover=True)
    assert len(walks) == 2
    current = sessions.get_execution_action(str(tmp_path), session['session_id'], action['action_id'])
    assert current['status'] == 'awaiting_confirmation'
    assert current['version'] == action['version']
    assert current['execution_run_id'] == action['execution_run_id']


def test_automatic_discovery_preserves_unregistered_listing_without_importing(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(bundles.time, 'monotonic', lambda: clock[0])
    folder = tmp_path / 'external_copy'
    bundles.write_json(folder / 'task_card.json', {'action_id': 'act_external', 'status': 'completed'})
    first = bundles.reconcile(str(tmp_path), auto_discover=True)
    assert first['unregistered'] == {'act_external': ['external_copy']}
    assert first['tasks'] == []
    assert bundles.reconcile(str(tmp_path), auto_discover=True)['unregistered'] == first['unregistered']
    assert sessions.list_execution_sessions(str(tmp_path)) == []


def test_automatic_discovery_follows_external_move(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = first['current_action']
    root = tmp_path / action['task_root_dir']
    relocated = tmp_path / 'renamed_result'
    root.rename(relocated)
    result = bundles.reconcile(str(tmp_path), auto_discover=True)
    assert not result['errors']
    state = next(t for t in result['tasks'] if t['action_id'] == action['action_id'])
    assert state['root_dir'] == 'renamed_result'
    assert state['latest_status'] == 'completed'


def test_unconfirmed_external_edit_requires_fresh_confirmation(tmp_path):
    session = proposal(tmp_path)
    action = session["current_action"]
    state = bundles.read_task(str(tmp_path), action["action_id"])
    bundles.save_plan(str(tmp_path), action["action_id"], {**state["plan"], "title": "PC30"}, state["plan_version"])
    with pytest.raises(ValueError, match="changed"):
        confirm(tmp_path, session)
    assert sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"])["status"] == "awaiting_confirmation"


def test_portable_card_cannot_supply_server_declared_inputs(tmp_path):
    action = proposal(tmp_path)["current_action"]
    state = bundles.read_task(str(tmp_path), action["action_id"])
    saved = bundles.save_plan(str(tmp_path), action["action_id"],
        {**state["plan"], "inputs": ["new-input.csv"], "declared_inputs": []}, state["plan_version"])
    assert saved["plan"]["inputs"] == ["new-input.csv"]
    assert "declared_inputs" not in saved["plan"]
    assert saved["plan_version"] == 2


def test_rerun_keeps_history_and_downstream_pins_previous_run(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = first["current_action"]
    old_bytes = (tmp_path / old["expected_outputs"][0]).read_bytes()
    downstream = proposal(tmp_path, "Downstream", inputs=[old["task_root_dir"]])
    dependent = downstream["current_action"]
    assert dependent["input_refs"][0]["producer_execution_run_id"] == old["execution_run_id"]
    rerun = proposal(tmp_path, "PC30", replacement=old)
    new = rerun["current_action"]
    assert new["action_id"] == old["action_id"]
    assert new["output_dir"] != old["output_dir"]
    assert new["execution_run_id"] != old["execution_run_id"]
    assert new["output_dir"].endswith("runs/002")
    assert (tmp_path / old["expected_outputs"][0]).read_bytes() == old_bytes
    assert dependency_readiness(str(tmp_path), dependent)["dependency_status"] == "ready"
    assert bundles.history(str(tmp_path), old["action_id"], old["execution_run_id"])["summary"] == "Calculated PC20: value 12"
    with pytest.raises(ValueError, match="execution|Execution"):
        sessions.update_execution_action_status(str(tmp_path), rerun["session_id"], new["action_id"], status="completed", execution_run_id=old["execution_run_id"])
    with pytest.raises(ValueError, match="execution|Execution"):
        sessions.record_execution_action_tool_event(str(tmp_path), rerun["session_id"], new["action_id"], phase="completed", call={"call_id": "stale", "tool": "read_file"}, execution_run_id=old["execution_run_id"])


def test_plan_version_changes_only_for_content_not_execution_attempt(tmp_path, bundle_client):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    original = first["current_action"]
    base = f"/api/worker/task-bundles/{original['action_id']}"
    previous = original
    for attempt, intent in ((2, "rerun"), (3, "resume"), (4, "rerun")):
        state = bundle_client.get(base).get_json()["data"]
        response = bundle_client.post(base + "/prepare", json={
            "expected_plan_version": state["plan_version"], "execution_intent": intent,
            **({"resume_from_execution_run_id": previous["execution_run_id"]} if intent == "resume" else {}),
        })
        assert response.status_code == 200, response.get_json()
        session = response.get_json()["data"]["execution_session"]
        action = session["current_action"]
        assert action["action_id"] == original["action_id"]
        assert action["plan_version"] == original["plan_version"] == 1
        assert action["version"] > previous["version"]  # Fresh authorization still required.
        assert action["attempt_no"] == attempt
        assert action["execution_run_id"] != previous["execution_run_id"]
        assert bundles.read_task(str(tmp_path), action["action_id"])["plan_version"] == 1
        if intent == "resume":
            assert previous["output_dir"] in action["inputs"]
            assert previous["output_dir"] not in bundles.plan_from(action)["inputs"]
        with pytest.raises(ValueError, match="version|Version"):
            sessions.confirm_execution_action(str(tmp_path), session["session_id"], action["action_id"],
                expected_action_version=previous["version"], expected_action_hash=previous["action_hash"])
        previous = complete(tmp_path, confirm(tmp_path, session))["current_action"]
    # Saving content advances the plan once, preparing that saved draft must not advance it again.
    state = bundle_client.get(base).get_json()["data"]
    saved = bundle_client.patch(base, json={"expected_plan_version": state["plan_version"],
        "plan": {**state["plan"], "instruction": "Calculate with PC30"}})
    assert saved.status_code == 200
    assert saved.get_json()["data"]["plan_version"] == 2
    prepared = bundle_client.post(base + "/prepare", json={"expected_plan_version": 2, "execution_intent": "rerun"})
    assert prepared.status_code == 200, prepared.get_json()
    action = prepared.get_json()["data"]["execution_session"]["current_action"]
    assert action["plan_version"] == 2 and action["attempt_no"] == 5
    assert (tmp_path / original["expected_outputs"][0]).is_file()


def test_agent_content_revision_and_unchanged_pending_proposal(tmp_path):
    first = proposal(tmp_path)
    old = first["current_action"]
    same = proposal(tmp_path, replacement=old)["current_action"]
    assert same["plan_version"] == old["plan_version"] == 1
    assert same["version"] == old["version"] + 1
    assert same["attempt_no"] == old["attempt_no"] == 1
    changed = proposal(tmp_path, "PC30", replacement=same)["current_action"]
    assert changed["plan_version"] == 2
    assert changed["attempt_no"] == 1
    assert changed["execution_run_id"] == old["execution_run_id"]


def test_graph_baseline_is_fixed_but_current_execution_inputs_can_change(tmp_path):
    upstream = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "Source A")))["current_action"]
    extra = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "Source B")))["current_action"]
    first = proposal(tmp_path, "Consumer", inputs=[upstream["expected_outputs"][0]])["current_action"]
    baseline = bundles.read_task(str(tmp_path), first["action_id"])["graph_baseline"]
    assert baseline["dependencies"] == [upstream["action_id"]]
    assert baseline["plan_version"] == 1
    assert baseline["basis"] == "initial_proposal"
    second = proposal(tmp_path, "Consumer", inputs=[extra["expected_outputs"][0]], replacement=first)["current_action"]
    assert second["dependencies"] == [extra["action_id"]]
    third_session = proposal(tmp_path, "Consumer", inputs=[], replacement=second)
    third = third_session["current_action"]
    state = bundles.read_task(str(tmp_path), third["action_id"])
    assert third["dependencies"] == []
    assert state["graph_baseline"] == baseline
    assert third["plan_version"] == 3
    details = sessions.build_execution_session_details(str(tmp_path), third_session["session_id"])
    assert details["current_action"]["graph_baseline"] == baseline
    assert dependency_readiness(str(tmp_path), third)["dependency_status"] == "ready"
    # A portable user edit cannot rewrite provenance or add it to the contract.
    saved = bundles.save_plan(str(tmp_path), third["action_id"], {
        **state["plan"], "graph_baseline": {"dependencies": [extra["action_id"]]},
    }, state["plan_version"])
    assert saved["graph_baseline"] == baseline
    assert "graph_baseline" not in saved["plan"]
    assert bundles.plan_hash(third) == bundles.plan_hash({**third, "graph_baseline": baseline})


def test_empty_v1_baseline_is_not_overwritten_by_later_inputs(tmp_path):
    source = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "Source")))["current_action"]
    first = proposal(tmp_path)["current_action"]
    second = proposal(tmp_path, inputs=[source["expected_outputs"][0]], replacement=first)["current_action"]
    assert second["dependencies"] == [source["action_id"]]
    assert bundles.read_task(str(tmp_path), first["action_id"])["graph_baseline"]["dependencies"] == []


def test_legacy_baseline_uses_only_earliest_original_receipt_without_mutating_state():
    state = {"action_id": "owner", "runs": [
        {"execution_run_id": "foreign", "plan_version": 1, "source_action_id": "other",
         "input_refs": [{"producer_action_id": "foreign_source"}]},
        {"execution_run_id": "new", "plan_version": 4, "input_refs": [{"producer_action_id": "new_source"}]},
        {"execution_run_id": "old", "version": 2, "input_refs": [
            {"producer_action_id": "source"}, {"producer_action_id": "source"},
            {"producer_action_id": "owner"}, {"producer_action_id": None}]},
    ]}
    before = json.dumps(state)
    baseline = bundles.task_graph_baseline(state)
    assert baseline == {"schema_version": 1, "dependencies": ["source"], "plan_version": 2,
                        "execution_run_id": "old", "basis": "earliest_available_run"}
    assert json.dumps(state) == before
    assert bundles.task_graph_baseline({"action_id": "owner"}) is None
    assert bundles.task_graph_baseline({**state, "graph_baseline": {"dependencies": []}}) == {"dependencies": []}


def test_incremental_revision_save_then_prepare_advances_plan_only_once(tmp_path, bundle_client):
    original = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))["current_action"]
    base = f"/api/worker/task-bundles/{original['action_id']}"
    state = bundle_client.get(base).get_json()["data"]
    # Same flow as the task toolbar: edit outputs relative to the new run,
    # without manually supplying the system-required change_summary.md.
    draft = {**state["plan"], "execution_intent": "revise",
             "base_execution_run_id": original["execution_run_id"], "change_summary": "Use new colours",
             "instruction": "Revise existing result with new colours", "inputs": [original["output_dir"]],
             "expected_outputs": ["tables/result.csv"]}
    saved = bundle_client.patch(base, json={"plan": draft, "expected_plan_version": state["plan_version"]})
    assert saved.status_code == 200, saved.get_json()
    saved_version = saved.get_json()["data"]["plan_version"]
    assert saved_version == original["plan_version"] + 1
    prepared = bundle_client.post(base + "/prepare", json={"expected_plan_version": saved_version})
    assert prepared.status_code == 200, prepared.get_json()
    action = prepared.get_json()["data"]["execution_session"]["current_action"]
    assert action["plan_version"] == saved_version
    assert any(path.endswith("/change_summary.md") for path in action["expected_outputs"])
    assert action["attempt_no"] == 2


def test_explicit_legacy_baseline_migration_preserves_plan_and_receipts(tmp_path, bundle_client):
    from backend.services.biolab.workspace.workspace_bundle_service import save_plan_json, load_plan_json
    source = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "Source")))["current_action"]
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, inputs=[source["expected_outputs"][0]])))
    action = session["current_action"]
    state = bundles.read_task(str(tmp_path), action["action_id"])
    state.pop("graph_baseline")
    # Older compact summaries omitted provenance even though the complete,
    # server-owned execution receipt contains it.
    for run in state["runs"]:
        run.pop("input_refs", None)
        run.pop("dependencies", None)
    bundles._save_state(str(tmp_path), state)
    save_plan_json(str(tmp_path), {"nodes": [{"id": action["action_id"], "dependencies": []}]})
    response = bundle_client.get("/api/worker/task-bundles?adopt_legacy=1")
    assert response.status_code == 200, response.get_json()
    migrated = bundles.read_task(str(tmp_path), action["action_id"], refresh=False)
    baseline = migrated.pop("graph_baseline")
    assert migrated == state
    assert baseline["dependencies"] == [source["action_id"]]
    node = load_plan_json(str(tmp_path))["nodes"][0]
    assert node["dependencies"] == []
    assert node["graph_baseline"] == baseline
    assert bundles.ensure_graph_baseline(str(tmp_path), action["action_id"]) == baseline


def test_legacy_baseline_enrichment_is_pinned_to_its_original_receipt(tmp_path):
    state = {"action_id": "owner", "graph_baseline": {
        "dependencies": [], "basis": "earliest_available_run", "execution_run_id": "original", "plan_version": 1},
        "runs": [{"execution_run_id": "original", "plan_version": 1},
                 {"execution_run_id": "other", "plan_version": 1, "input_refs": [{"producer_action_id": "unrelated"}]}]}
    bundles._save_state(str(tmp_path), state)
    bundles.write_json(bundles._store(str(tmp_path)) / "owner/runs/original.json", {
        "action_id": "owner", "execution_run_id": "original", "plan_version": 1,
        "input_refs": [{"producer_action_id": "original_source"}],
    })
    baseline = bundles.ensure_graph_baseline(str(tmp_path), "owner")
    assert baseline["dependencies"] == ["original_source"]
    assert baseline["schema_version"] == 1
    state["graph_baseline"] = baseline
    state["runs"] = [{"execution_run_id": "other", "input_refs": [{"producer_action_id": "unrelated"}]}]
    bundles._save_state(str(tmp_path), state)
    assert bundles.ensure_graph_baseline(str(tmp_path), "owner") == baseline


def test_move_keeps_artifact_identity_and_runtime_uses_relocated_input(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = first["current_action"]
    downstream = proposal(tmp_path, "Downstream", inputs=[action["expected_outputs"][0]])
    dependent = downstream["current_action"]
    bundles.relocate(str(tmp_path), action["action_id"], "analysis/renamed")
    assert not (tmp_path / action["task_root_dir"]).exists()
    assert (tmp_path / "analysis/renamed/runs/001/tables/result.csv").exists()
    assert dependency_readiness(str(tmp_path), dependent)["dependency_status"] == "ready"
    assert "analysis/renamed/runs/001/tables/result.csv" in bundles.execution_context(str(tmp_path), dependent)
    # A subsequent plan can also resolve outputs outside the original outputs/ root.
    later = proposal(tmp_path, "Later", inputs=["analysis/renamed/runs/001/tables/result.csv"])
    assert later["current_action"]["dependencies"] == [action["action_id"]]


def test_external_move_and_duplicate_identity(tmp_path):
    from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json, save_plan_json
    session = proposal(tmp_path)
    action = session["current_action"]
    source = tmp_path / action["task_root_dir"]
    save_plan_json(str(tmp_path), {"nodes": [{"id": action["action_id"], "output_dir": action["output_dir"], "task_root_dir": action["task_root_dir"]}]})
    shutil.copytree(source, tmp_path / "copy")
    duplicate = bundles.reconcile(str(tmp_path), discover=True)
    assert any("Duplicate" in e for e in duplicate["errors"])
    assert bundles.read_task(str(tmp_path), action["action_id"])["root_dir"] == action["task_root_dir"]
    # Remove only our temporary test copy then externally move the original.
    shutil.rmtree(tmp_path / "copy")
    os.rename(source, tmp_path / "moved")
    bundles.reconcile(str(tmp_path), discover=True)
    assert bundles.read_task(str(tmp_path), action["action_id"])["root_dir"] == "moved"
    assert load_plan_json(str(tmp_path))["nodes"][0]["output_dir"] == "moved/runs/001"


def test_trash_restore_preserves_evidence_and_active_task_is_protected(tmp_path):
    session = confirm(tmp_path, proposal(tmp_path))
    action = session["current_action"]
    for operation in (lambda: bundles.trash(str(tmp_path), action["action_id"]),
                      lambda: bundles.relocate(str(tmp_path), action["action_id"], "moved")):
        with pytest.raises(ValueError, match="Stop"):
            operation()
    done = complete(tmp_path, session)
    dependent = proposal(tmp_path, "Downstream", inputs=[action["expected_outputs"][0]])["current_action"]
    bundles.trash(str(tmp_path), action["action_id"])
    assert not (tmp_path / action["task_root_dir"]).exists()
    assert dependency_readiness(str(tmp_path), dependent)["dependency_status"] == "waiting_upstream"
    bundles.restore(str(tmp_path), action["action_id"])
    assert (tmp_path / action["expected_outputs"][0]).is_file()
    assert dependency_readiness(str(tmp_path), dependent)["dependency_status"] == "ready"


def test_tree_task_recycle_requires_approval_and_restores_card_and_large_results(tmp_path, monkeypatch):
    from backend.services.files import project_chat_file_service as files
    monkeypatch.setattr(files, '_audit', lambda *a: None)
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session['current_action']
    root = tmp_path / action['task_root_dir']
    # Sparse fixture: recycling a large RDS must not load/hash all its bytes in Chat.
    with (root / 'large.rds').open('wb') as stream:
        stream.truncate(300 * 1024 * 1024)
    before = (tmp_path / action['expected_outputs'][0]).read_bytes()
    proposed = files.project_files(str(tmp_path), scope_key='project', specialist_instance_id='user',
                                  operation='trash', path=action['task_root_dir'])
    assert proposed['status'] == 'pending' and proposed['task_recycle']['action_id'] == action['action_id']
    assert root.is_dir()
    result = files.decide(str(tmp_path), 'project', proposed['operation_id'], approve=True)
    assert result['status'] == 'succeeded', result
    assert not root.exists()
    assert bundles.read_json(bundles._state_path(str(tmp_path), action['action_id']))['deleted']
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], action['action_id'])['status'] == 'cancelled'
    restored = files.restore(str(tmp_path), 'project', proposed['operation_id'])
    assert restored['status'] == 'restored' and not restored['result']['recoverable']
    assert (root / 'task_card.json').exists() and (root / 'large.rds').stat().st_size == 300 * 1024 * 1024
    assert (tmp_path / action['expected_outputs'][0]).read_bytes() == before
    assert sessions.get_execution_action(str(tmp_path), session['session_id'], action['action_id'])['status'] == 'completed'


def test_tree_task_recycle_rejects_changed_plan_and_busy_consumers(tmp_path, monkeypatch):
    from backend.services.files import project_chat_file_service as files
    monkeypatch.setattr(files, '_audit', lambda *a: None)
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session['current_action']
    def preview():
        return files.project_files(str(tmp_path), scope_key='project', specialist_instance_id='user',
                                   operation='trash', path=action['task_root_dir'])
    proposed = preview()
    replacement = proposal(tmp_path, 'PC30', replacement=action)
    assert files.decide(str(tmp_path), 'project', proposed['operation_id'], approve=True)['status'] == 'stale'
    assert (tmp_path / action['task_root_dir']).exists()
    confirm(tmp_path, replacement)
    with pytest.raises(ValueError, match='active|Active'):
        preview()


def test_tree_task_recycle_blocks_other_running_task_inputs(tmp_path, monkeypatch):
    from backend.services.files import project_chat_file_service as files
    monkeypatch.setattr(files, '_audit', lambda *a: None)
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session['current_action']
    confirm(tmp_path, proposal(tmp_path, 'Downstream', inputs=[action['expected_outputs'][0]]))
    with pytest.raises(ValueError, match='Active task'):
        files.project_files(str(tmp_path), scope_key='project', specialist_instance_id='user',
                            operation='trash', path=action['task_root_dir'])


def test_invalid_json_keeps_last_good_plan_and_paths_cannot_escape(tmp_path):
    session = proposal(tmp_path)
    action = session["current_action"]
    card = tmp_path / action["task_root_dir"] / "task_card.json"
    card.write_text("{")
    state = bundles.read_task(str(tmp_path), action["action_id"])
    assert state["file_error"] and state["plan"]["title"] == "PC20"
    for unsafe in ("../escape", "/tmp/escape", ".biolab/data", "x/../../escape"):
        with pytest.raises(ValueError):
            bundles.safe_path(str(tmp_path), unsafe)


def test_resume_context_contains_prior_work_but_does_not_reuse_status(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = first["current_action"]
    rerun = proposal(tmp_path, "PC30", replacement=old)
    action = {**rerun["current_action"], "resume_from_execution_run_id": old["execution_run_id"]}
    context = bundles.execution_context(str(tmp_path), action)
    assert "Calculated PC20: value 12" in context
    assert old["output_dir"] in context
    assert action["status"] == "awaiting_confirmation"


def test_incremental_revision_reuses_old_run_and_new_evidence_without_self_edge(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "Manuscript")))
    old = first["current_action"]
    upstream = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "New evidence")))["current_action"]
    old_bytes = (tmp_path / old["expected_outputs"][0]).read_bytes()
    revised = proposal(tmp_path, "Manuscript", replacement=old, inputs=[upstream["expected_outputs"][0]],
        execution_intent="revise", base_execution_run_id=old["execution_run_id"], change_summary="Add new evidence to Results and Discussion")
    action = revised["current_action"]
    assert action["action_id"] == old["action_id"]
    assert action["task_no"] == old["task_no"]
    assert action["execution_run_id"] != old["execution_run_id"]
    assert action["status"] == "awaiting_confirmation"
    assert action["tool_calls"] == [] and action["result_digest"] is None
    assert action["result_status"] == "not_reviewed"
    assert action["dependencies"] == [upstream["action_id"]]
    assert action["input_refs"][0]["kind"] == "prior_run"
    assert action["input_refs"][0]["producer_execution_run_id"] == old["execution_run_id"]
    assert action["expected_outputs"][-1] == action["output_dir"] + "/change_summary.md"
    assert dependency_readiness(str(tmp_path), action)["dependency_status"] == "ready"
    confirmed = confirm(tmp_path, revised)
    contract = bundles.read_json(tmp_path / action["output_dir"] / "contract.json")
    assert contract["plan"]["base_execution_run_id"] == old["execution_run_id"]
    assert contract["plan"]["change_summary"] == action["change_summary"]
    assert "INCREMENTAL REVISION" in bundles.execution_context(str(tmp_path), action)
    assert "Revalidate the WHOLE" in bundles.execution_context(str(tmp_path), action)
    assert (tmp_path / old["expected_outputs"][0]).read_bytes() == old_bytes
    assert bundles.history(str(tmp_path), old["action_id"], old["execution_run_id"])["status"] == "completed"
    assert confirmed["current_action"]["execution_run_id"] == action["execution_run_id"]


def test_revision_lineage_is_validated_and_hash_bound(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = first["current_action"]
    with pytest.raises(ValueError, match="change_summary"):
        proposal(tmp_path, replacement=old, execution_intent="revise")
    with pytest.raises(ValueError, match="history"):
        proposal(tmp_path, replacement=old, execution_intent="revise", base_execution_run_id="exe_unknown", change_summary="Update")
    with pytest.raises(ValueError, match="exact existing"):
        proposal(tmp_path, execution_intent="revise", change_summary="Update")
    revised = proposal(tmp_path, replacement=old, execution_intent="revise", change_summary="Update")
    action = revised["current_action"]
    assert action["base_execution_run_id"] == old["execution_run_id"]
    assert sessions._execution_action_plan_hash(action) != sessions._execution_action_plan_hash({**action, "base_execution_run_id": "exe_other"})
    # Editing an unconfirmed revision keeps its source rather than using the unrun new attempt.
    updated = proposal(tmp_path, replacement=action, execution_intent="revise", change_summary="Update more sections")
    assert updated["current_action"]["base_execution_run_id"] == old["execution_run_id"]
    assert updated["current_action"]["execution_run_id"] == action["execution_run_id"]


def test_resume_failed_run_and_revise_requires_completed_source(tmp_path):
    first = confirm(tmp_path, proposal(tmp_path))
    old = first["current_action"]
    failed = sessions.update_execution_action_status(str(tmp_path), first["session_id"], old["action_id"], status="failed", execution_run_id=old["execution_run_id"])["current_action"]
    with pytest.raises(ValueError, match="completed source"):
        proposal(tmp_path, replacement=failed, execution_intent="revise", change_summary="Update")
    resumed = proposal(tmp_path, replacement=failed, execution_intent="resume")
    assert resumed["current_action"]["base_execution_run_id"] == old["execution_run_id"]
    assert dependency_readiness(str(tmp_path), resumed["current_action"])["dependency_status"] == "ready"
    confirm(tmp_path, resumed)


def test_revision_uses_latest_completed_revision_by_default(tmp_path):
    old = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))["current_action"]
    second = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, replacement=old, execution_intent="revise", change_summary="v2")))["current_action"]
    third = proposal(tmp_path, replacement=second, execution_intent="revise", change_summary="v3")["current_action"]
    assert third["base_execution_run_id"] == second["execution_run_id"]
    assert third["base_execution_run_id"] != old["execution_run_id"]


def test_revision_source_relocation_is_pinned_and_missing_source_blocks(tmp_path):
    old = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))["current_action"]
    revised = proposal(tmp_path, replacement=old, execution_intent="revise", change_summary="Update")
    action = revised["current_action"]
    bundles.relocate(str(tmp_path), old["action_id"], "analysis/manuscript")
    assert dependency_readiness(str(tmp_path), action)["dependency_status"] == "ready"
    assert "analysis/manuscript/runs/001" in bundles.execution_context(str(tmp_path), action)
    os.rename(tmp_path / "analysis/manuscript/runs/001", tmp_path / "removed_source")
    assert dependency_readiness(str(tmp_path), action)["dependency_status"] == "waiting_upstream"


def test_legacy_deliverable_can_be_incrementally_revised_without_moving_old_files(tmp_path):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path, "Legacy manuscript")))
    old = first["current_action"]
    root = tmp_path / old["task_root_dir"]
    artifact = root / "manuscript_v1.docx"
    artifact.write_bytes(b"existing document")
    old.update(output_dir=old["task_root_dir"], output_layout_version=1,
        expected_outputs=[artifact.relative_to(tmp_path).as_posix()],
        output_files=[artifact.relative_to(tmp_path).as_posix()])
    old.pop("execution_run_id")
    old.pop("task_root_dir")
    first = sessions._put_execution_action(first, old, select=True)
    bundles.write_json(Path(sessions.execution_session_file_path(str(tmp_path), first["session_id"])), first)
    revised = proposal(tmp_path, replacement=old, execution_intent="revise", change_summary="Add latest figures")
    action = revised["current_action"]
    assert action["base_execution_run_id"] == f"legacy_{old['action_id']}"
    assert action["task_root_dir"] == old["output_dir"]
    assert artifact.read_bytes() == b"existing document"
    assert dependency_readiness(str(tmp_path), action)["dependency_status"] == "ready"
    confirm(tmp_path, revised)


def test_api_incremental_revision_and_explicit_rerun_modes(tmp_path, bundle_client):
    old = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))["current_action"]
    base = f"/api/worker/task-bundles/{old['action_id']}"
    state = bundle_client.get(base).get_json()["data"]
    plan = {**state["plan"], "execution_intent": "revise", "base_execution_run_id": old["execution_run_id"], "change_summary": "Update manuscript"}
    saved = bundle_client.patch(base, json={"plan": plan, "expected_plan_version": state["plan_version"]}).get_json()["data"]
    response = bundle_client.post(base + "/prepare", json={"expected_plan_version": saved["plan_version"]})
    assert response.status_code == 200, response.get_json()
    revised = response.get_json()["data"]["execution_session"]["current_action"]
    assert revised["execution_intent"] == "revise" and revised["base_execution_run_id"] == old["execution_run_id"]
    state = bundle_client.get(base).get_json()["data"]
    response = bundle_client.post(base + "/prepare", json={"expected_plan_version": state["plan_version"], "execution_intent": "rerun"})
    assert response.status_code == 200, response.get_json()
    rerun = response.get_json()["data"]["execution_session"]["current_action"]
    assert rerun["execution_intent"] == "rerun" and not rerun["base_execution_run_id"]


@pytest.fixture
def bundle_client(tmp_path, monkeypatch):
    from flask import Flask, request
    from backend.routes import task_bundle_routes as routes
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(routes.task_bundle_bp, url_prefix="/api/files/tasks", name="file_tasks")
    app.register_blueprint(routes.task_bundle_bp)
    monkeypatch.setattr(routes, "_scope", lambda: (str(tmp_path), request.args.to_dict() if request.method == "GET" else request.get_json(silent=True) or {}))
    monkeypatch.setattr(routes, "_project_action", lambda *_: None)
    monkeypatch.setattr(bundles, "watch_project", lambda *_: None)
    return app.test_client()


def test_file_service_task_api_and_legacy_alias_share_state(tmp_path, bundle_client):
    action = proposal(tmp_path)["current_action"]
    canonical = f"/api/files/tasks/{action['action_id']}"
    old = f"/api/worker/task-bundles/{action['action_id']}"
    state = bundle_client.get(canonical).get_json()["data"]
    response = bundle_client.patch(canonical, json={
        "plan": {**state["plan"], "title": "Edited via File Service"},
        "expected_plan_version": state["plan_version"],
    })
    assert response.status_code == 200
    assert bundle_client.get(old).get_json()["data"]["plan"]["title"] == "Edited via File Service"
    assert bundle_client.get("/api/files/tasks/updates").get_json() == bundle_client.get("/api/worker/task-bundles/updates").get_json()
    assert sessions.get_execution_action(str(tmp_path), state["session_id"], action["action_id"])["status"] == "awaiting_confirmation"


def update_for_deletion(project):
    original = complete(project, confirm(project, proposal(project)))['current_action']
    session = proposal(project, 'Change colours', replacement=original, execution_intent='revise',
                       change_summary='Use a different palette')
    return original, session


def test_diagnostic_repair_keeps_failed_status_contract_and_tool_evidence(tmp_path, monkeypatch):
    from scripts.repair_tool_loop_diagnostics import repair
    from backend.routes import worker_routes
    monkeypatch.setattr(worker_routes, "_project_execution_action_to_plan", lambda *a: None)
    session = confirm(tmp_path, proposal(tmp_path))
    action = session["current_action"]
    sessions.record_execution_action_tool_event(str(tmp_path), session["session_id"], action["action_id"],
        phase="completed", call={"call_id": "one", "sequence": 1, "tool": "list_dir", "exit_code": 0, "result": "inputs"})
    sessions.update_execution_action_status(str(tmp_path), session["session_id"], action["action_id"],
        status="failed", summary="Tool Call loop failed. 0 call(s) recorded", error="Codex OAuth request failed: connection lost",
        result_digest={"goal_status": "needs_review", "limitations": ["No Tool Call result was recorded for this confirmed action."]})
    before = sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"])
    assert repair(str(tmp_path), action["action_id"], action["execution_run_id"])["changed"] is False
    assert sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"]) == before
    result = repair(str(tmp_path), action["action_id"], action["execution_run_id"], apply=True)
    after = sessions.get_execution_action(str(tmp_path), session["session_id"], action["action_id"])
    for key in ("status", "completed_at", "version", "plan_version", "action_hash", "tool_calls", "inputs"):
        assert before[key] == after[key]
    assert after["result_digest"]["goal_status"] == "needs_review"
    assert "1 call(s) recorded" in after["summary"]
    assert (tmp_path / result["backup_dir"] / "session.json").exists()
    assert repair(str(tmp_path), action["action_id"], action["execution_run_id"], apply=True)["changed"] is False


def deletion_request(project, action):
    state = bundles.read_task(str(project), action['action_id'])
    return {'expected_action_version': action['version'], 'expected_plan_version': state['plan_version']}


@pytest.mark.parametrize('already_cancelled', [False, True])
def test_delete_unrun_update_directly_restores_previous_run(tmp_path, bundle_client, already_cancelled):
    original, update = update_for_deletion(tmp_path)
    action = update['current_action']
    before = bundles.history(str(tmp_path), action['action_id'], original['execution_run_id'])
    if already_cancelled:
        sessions.cancel_execution_action(str(tmp_path), update['session_id'], action['action_id'],
            expected_action_version=action['version'], actor_id='user', reason='Cancel', cancel_scope='update')
    path = f"/api/worker/task-bundles/{action['action_id']}/runs/{action['execution_run_id']}/delete"
    payload = deletion_request(tmp_path, action)
    response = bundle_client.post(path, json=payload)
    assert response.status_code == 200, response.get_json()
    result = response.get_json()['data']
    restored = result['execution_session']['current_action']
    assert restored['execution_run_id'] == original['execution_run_id']
    assert restored['status'] == 'completed' and restored['version'] > action['version']
    assert not (tmp_path / action['output_dir']).exists()
    assert (tmp_path / original['expected_outputs'][0]).exists()
    assert all(r['execution_run_id'] != action['execution_run_id'] for r in restored['run_history'])
    assert bundles.history(str(tmp_path), action['action_id'], original['execution_run_id']) == before
    with pytest.raises(ValueError, match='deleted'):
        bundles.history(str(tmp_path), action['action_id'], action['execution_run_id'])
    assert bundle_client.post(path, json=payload).get_json()['data']['already_deleted']
    # Neither late events nor a new proposal can resurrect/reuse the deleted run.
    bundles.sync_execution(str(tmp_path), update, action)
    assert bundles.read_task(str(tmp_path), action['action_id'])['current_execution_run_id'] == original['execution_run_id']
    later = proposal(tmp_path, 'New colours', replacement=restored)['current_action']
    assert later['attempt_no'] == 3 and later['output_dir'].endswith('runs/003')
    assert bundles.history(str(tmp_path), action['action_id'], original['execution_run_id']) == before
    with pytest.raises(ValueError, match='version|Version'):
        sessions.confirm_execution_action(str(tmp_path), update['session_id'], action['action_id'],
            expected_action_version=action['version'], expected_action_hash=action['action_hash'])


def test_delete_run_outputs_requires_bound_confirmation_and_warns_consumers(tmp_path, bundle_client):
    from backend.services.observer.observer_engine import observer_engine
    original, update = update_for_deletion(tmp_path)
    completed = complete(tmp_path, confirm(tmp_path, update))
    action = completed['current_action']
    dependent = proposal(tmp_path, 'Consumer', inputs=[action['expected_outputs'][0]])['current_action']
    path = f"/api/worker/task-bundles/{action['action_id']}/runs/{action['execution_run_id']}/delete"
    payload = deletion_request(tmp_path, action)
    preview = bundle_client.post(path, json=payload)
    assert preview.status_code == 409
    info = preview.get_json()['data']
    assert info['needs_confirmation'] and dependent['task_no'] in info['referenced_by']
    assert (tmp_path / action['expected_outputs'][0]).exists()
    confirmed = bundle_client.post(path, json={**payload, 'confirmation_token': info['confirmation_token']})
    assert confirmed.status_code == 200, confirmed.get_json()
    assert not (tmp_path / action['output_dir']).exists()
    assert (tmp_path / confirmed.get_json()['data']['recycle_path'] / 'tables/result.csv').is_file()
    assert (tmp_path / original['expected_outputs'][0]).is_file()
    assert dependency_readiness(str(tmp_path), dependent)['dependency_status'] == 'waiting_upstream'
    observed = observer_engine.task(str(tmp_path), action['action_id'])
    assert observed['status'] == 'succeeded' and observed['execution_run_id'] == original['execution_run_id']
    assert observed['output_dir'] == original['output_dir']


def test_delete_run_rejects_stale_requests_running_and_original(tmp_path, bundle_client):
    original, update = update_for_deletion(tmp_path)
    action = update['current_action']
    path = f"/api/worker/task-bundles/{action['action_id']}/runs/{action['execution_run_id']}/delete"
    payload = deletion_request(tmp_path, action)
    assert bundle_client.post(path, json={**payload, 'expected_plan_version': 999}).status_code == 409
    first_path = path.replace(action['execution_run_id'], original['execution_run_id'])
    assert bundle_client.post(first_path, json=payload).status_code == 409
    confirm(tmp_path, update)
    blocked = bundle_client.post(path, json=payload)
    assert blocked.status_code == 409 and 'Stop' in blocked.get_json()['msg']
    assert (tmp_path / action['output_dir']).is_dir()


def test_delete_run_rolls_back_on_session_write_failure(tmp_path, bundle_client, monkeypatch):
    from backend.services.files.task_run_lifecycle_service import delete_run
    original, update = update_for_deletion(tmp_path)
    completed = complete(tmp_path, confirm(tmp_path, update))
    action = completed['current_action']
    payload = deletion_request(tmp_path, action)
    preview = delete_run(str(tmp_path), action['action_id'], action['execution_run_id'], **payload)
    before_state = bundles.read_task(str(tmp_path), action['action_id'])
    before_session = sessions.get_execution_session(str(tmp_path), update['session_id'])
    save = sessions._write_json_atomic
    calls = []
    def fail_once(*args):
        calls.append(1)
        if len(calls) == 1:
            raise OSError('test write failure')
        return save(*args)
    monkeypatch.setattr(sessions, '_write_json_atomic', fail_once)
    with pytest.raises(OSError, match='test write failure'):
        delete_run(str(tmp_path), action['action_id'], action['execution_run_id'],
                   **payload, confirmation_token=preview['confirmation_token'])
    assert (tmp_path / action['expected_outputs'][0]).is_file()
    assert bundles.read_task(str(tmp_path), action['action_id']) == before_state
    assert sessions.get_execution_session(str(tmp_path), update['session_id']) == before_session


def test_delete_historical_update_keeps_current_receipt_and_rejects_changed_confirmation(tmp_path):
    from backend.services.files.task_run_lifecycle_service import delete_run
    original, update = update_for_deletion(tmp_path)
    second = complete(tmp_path, confirm(tmp_path, update))['current_action']
    third_session = proposal(tmp_path, 'Third version', replacement=second)
    third = complete(tmp_path, confirm(tmp_path, third_session))['current_action']
    before = bundles.history(str(tmp_path), third['action_id'], third['execution_run_id'])
    payload = deletion_request(tmp_path, third)
    preview = delete_run(str(tmp_path), third['action_id'], second['execution_run_id'], **payload)
    added = tmp_path / second['output_dir'] / 'extra.txt'
    added.write_text('Another output')
    refreshed = delete_run(str(tmp_path), third['action_id'], second['execution_run_id'],
        **payload, confirmation_token=preview['confirmation_token'])
    assert refreshed['needs_confirmation']
    assert added.exists()
    deleted = delete_run(str(tmp_path), third['action_id'], second['execution_run_id'],
        **payload, confirmation_token=refreshed['confirmation_token'])
    assert deleted['deleted']
    assert deleted['execution_session']['current_action']['execution_run_id'] == third['execution_run_id']
    assert (tmp_path / third['expected_outputs'][0]).exists()
    assert bundles.history(str(tmp_path), third['action_id'], third['execution_run_id']) == before
    assert bundles.read_task(str(tmp_path), third['action_id'])['graph_baseline']['plan_version'] == 1


def test_api_draft_prepare_rerun_and_restore(tmp_path, bundle_client):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = first["current_action"]
    base = f"/api/worker/task-bundles/{old['action_id']}"
    state = bundle_client.get(base).get_json()["data"]
    saved = bundle_client.patch(base, json={"plan": {**state["plan"], "title": "PC30"}, "expected_plan_version": state["plan_version"]})
    assert saved.status_code == 200
    prepared = bundle_client.post(base + "/prepare", json={"expected_plan_version": saved.get_json()["data"]["plan_version"], "resume_from_execution_run_id": old["execution_run_id"]})
    assert prepared.status_code == 200, prepared.get_json()
    action = prepared.get_json()["data"]["execution_session"]["current_action"]
    assert action["title"] == "PC30" and action["status"] == "awaiting_confirmation"
    assert action["action_id"] == old["action_id"]
    assert action["run_history"][0]["execution_run_id"] == old["execution_run_id"]
    deleted = bundle_client.post(base + "/trash", json={"expected_action_version": action["version"]})
    assert deleted.status_code == 200
    assert bundle_client.post(base + "/prepare", json={"expected_plan_version": action["plan_version"]}).status_code == 409
    assert bundle_client.post(base + "/restore", json={}).status_code == 200
    restored = sessions.get_execution_action(str(tmp_path), first["session_id"], old["action_id"])
    assert restored["status"] == "awaiting_confirmation"
    confirm(tmp_path, {"session_id": first["session_id"], "current_action": restored})


def test_import_adopts_copy_with_new_identity_and_unverified_old_results(tmp_path, bundle_client):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = first["current_action"]
    source = tmp_path / "imported"
    shutil.copytree(tmp_path / old["task_root_dir"], source)
    original = (source / "runs/001/tables/result.csv").read_bytes()
    response = bundle_client.post('/api/worker/task-bundles/import', json={"source_dir": "imported", "execution_session_id": first["session_id"]})
    assert response.status_code == 200, response.get_json()
    action = response.get_json()["data"]["execution_session"]["current_action"]
    assert action["action_id"] != old["action_id"]
    assert action["task_root_dir"] == "imported" and action["output_dir"] == "imported/runs/002"
    assert action["expected_outputs"] == ["imported/runs/002/tables/result.csv"]
    assert action["status"] == "awaiting_confirmation" and not action["run_history"]
    assert bundles.read_task(str(tmp_path), action["action_id"])["imported_from"]["verification"] == "unverified"
    assert (source / "runs/001/tables/result.csv").read_bytes() == original
    assert bundles.read_json(source / "task_card.json")["action_id"] == action["action_id"]
    assert bundle_client.post('/api/worker/task-bundles/import', json={"source_dir": "imported", "execution_session_id": first["session_id"]}).status_code == 409
    confirm(tmp_path, {"session_id": first["session_id"], "current_action": action})


@pytest.mark.parametrize('delete_entry', ['bundle', 'chat'])
def test_cancel_only_revision_preserves_original_then_whole_card_can_still_be_trashed(tmp_path, delete_entry):
    first = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = first['current_action']
    original = (tmp_path / old['expected_outputs'][0]).read_bytes()
    revision = proposal(tmp_path, replacement=old, execution_intent='revise', change_summary='Add new evidence')
    action = revision['current_action']
    cancelled = sessions.cancel_execution_action(str(tmp_path), revision['session_id'], action['action_id'],
        expected_action_version=action['version'], actor_id='user', reason='Cancel update only', cancel_scope='update')
    state = bundles.read_task(str(tmp_path), action['action_id'])
    assert not state['deleted']
    assert cancelled['current_action']['status'] == 'cancelled'
    assert state['runs'][0]['status'] == 'completed'
    assert (tmp_path / old['expected_outputs'][0]).read_bytes() == original
    from backend.services.files.task_update_service import project_updates
    assert project_updates(str(tmp_path))[action['action_id']]['completed_run']['execution_run_id'] == old['execution_run_id']
    # Full-card deletion is explicit and remains recoverable after update cancellation.
    if delete_entry == 'bundle':
        bundles.delete_task(str(tmp_path), action['action_id'], action['version'])
    else:
        sessions.cancel_execution_action(str(tmp_path), revision['session_id'], action['action_id'],
            expected_action_version=action['version'], actor_id='user', reason='Delete whole card', cancel_scope='task')
    assert bundles.read_task(str(tmp_path), action['action_id'])['deleted']
    assert not (tmp_path / old['task_root_dir']).exists()
    # Repeated deletion cannot replace the recovery snapshot with a tombstone.
    sessions.cancel_execution_action(str(tmp_path), revision['session_id'], action['action_id'],
        expected_action_version=action['version'], actor_id='user', reason='Repeat deletion')
    bundles.restore(str(tmp_path), action['action_id'])
    assert (tmp_path / old['expected_outputs'][0]).read_bytes() == original
    assert bundles.history(str(tmp_path), action['action_id'], old['execution_run_id'])['status'] == 'completed'


def test_update_only_cancel_rejects_normal_or_active_tasks(tmp_path):
    draft = proposal(tmp_path)
    action = draft['current_action']
    with pytest.raises(ValueError, match='unconfirmed update'):
        sessions.cancel_execution_action(str(tmp_path), draft['session_id'], action['action_id'],
            expected_action_version=action['version'], actor_id='user', reason='Cancel update only', cancel_scope='update')
    assert not bundles.read_task(str(tmp_path), action['action_id'])['deleted']


def test_chat_cancellation_of_completed_task_is_recoverable(tmp_path):
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    old = session["current_action"]
    sessions.cancel_execution_action(str(tmp_path), session["session_id"], old["action_id"], expected_action_version=old["version"], actor_id="user", reason="Delete this task")
    assert bundles.read_task(str(tmp_path), old["action_id"])["deleted"]
    bundles.restore(str(tmp_path), old["action_id"])
    restored = sessions.get_execution_action(str(tmp_path), session["session_id"], old["action_id"])
    assert restored["status"] == "completed"
    assert restored["summary"] == old["summary"]
    assert restored["result_digest"] == old["result_digest"]


def test_legacy_adoption_is_metadata_only_and_idempotent(tmp_path, bundle_client):
    from backend.services.biolab.workspace.workspace_bundle_service import save_plan_json, load_plan_json
    session = complete(tmp_path, confirm(tmp_path, proposal(tmp_path)))
    action = session["current_action"]
    action.pop("task_root_dir")
    action.pop("execution_run_id")
    action["output_layout_version"] = 1
    session = sessions._put_execution_action(session, action, select=True)
    bundles.write_json(Path(sessions.execution_session_file_path(str(tmp_path), session["session_id"])), session)
    save_plan_json(str(tmp_path), {"nodes": [{"id": action["action_id"], "type": "execution_action"}]})
    before = (tmp_path / action["expected_outputs"][0]).read_bytes()
    response = bundle_client.get('/api/worker/task-bundles?adopt_legacy=1')
    assert response.status_code == 200, response.get_json()
    assert load_plan_json(str(tmp_path))["nodes"][0]["task_root_dir"]
    assert (tmp_path / action["expected_outputs"][0]).read_bytes() == before
    assert bundle_client.get('/api/worker/task-bundles?adopt_legacy=1').status_code == 200
