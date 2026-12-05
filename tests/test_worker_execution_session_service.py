from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from backend.services.biolab.worker import (
    worker_execution_service,
    worker_execution_session_service,
)
from backend.services.biolab.worker.worker_execution_session_service import (
    EXECUTION_ACTION_SESSION_PROTOCOL,
    LEGACY_TASK_SESSION_PROTOCOL,
    apply_runtime_probe_to_execution_session_health,
    begin_execution_step,
    build_execution_session_summary,
    cancel_execution_action,
    complete_execution_step,
    confirm_execution_action,
    create_or_resume_execution_session,
    fail_execution_step,
    get_confirmed_execution_action_authorization,
    get_execution_session,
    get_execution_session_kernel_state,
    get_latest_execution_session_checkpoint,
    list_execution_sessions,
    list_waiting_execution_actions,
    mark_execution_runtime_slot_running,
    migrate_execution_sessions_once,
    propose_execution_action,
    record_execution_action_skill_activation,
    record_execution_action_tool_event,
    record_execution_checkpoint,
    release_execution_runtime_slot,
    reserve_execution_runtime_slot,
    resolve_execution_action_reference,
    stop_execution_action,
    update_execution_action_status,
    update_execution_session_kernel_state,
    verify_confirmed_execution_action,
)
from backend.services.biolab.workspace.workspace_paths import (
    execution_session_file_path,
)
from backend.services.observer.observer_engine import observer_engine


def _complete_action(
    title: str,
    instruction: str,
    *,
    language: str = "python",
    **overrides,
) -> dict:
    action = {
        "title": title,
        "instruction": instruction,
        "specialist_plan": [instruction],
        "code_provenance": {"mode": "self_written", "references": []},
        "staged_notebook": {
            "version": 1,
            "cells": [{
                "cell_id": "cell_001",
                "purpose": instruction,
                "language": language,
                "code": "print('ok')",
                "expected_outputs": [],
            }],
        },
    }
    action.update(overrides)
    return action


def _tool_action(title: str) -> dict:
    return {
        "execution_mode": "tool_loop",
        "title": title,
        "instruction": f"Run {title}.",
        "specialist_plan": [f"Plan {title}."],
        "code_provenance": {"mode": "self_written", "references": []},
        "inputs": ["/workspace/project_data"],
        "expected_outputs": [f"tables/{title.lower().replace(' ', '_')}.csv"],
        "completion_criteria": [f"{title} output exists."],
        "risk_level": "standard",
    }


def test_tool_action_skill_plans_are_not_read_receipts(tmp_path):
    proposed = propose_execution_action(
        str(tmp_path),
        worker_id=42,
        worker_type="Scientific Specialist",
        specialist_instance_id="spi_skill_snapshot",
        action={
            **_tool_action("Write manuscript"),
            "planned_skills": [
                {
                    "skill_id": "write_scientific_manuscript",
                    "display_name": "Scientific Manuscript Writing",
                    "reason": "The requested output is a manuscript.",
                    "source_kind": "builtin_worker_skill",
                }
            ],
        },
    )
    action = proposed["current_action"]

    assert action["planned_skills"][0]["skill_id"] == "write_scientific_manuscript"
    assert action["activated_skills"] == []
    assert action["action_hash"]

    with pytest.raises(ValueError, match="successful read receipt"):
        record_execution_action_skill_activation(
            str(tmp_path), proposed["session_id"], action["action_id"], skills=action["planned_skills"],
        )
    # On-demand reads may use an available Skill not selected during planning.
    receipt = {"skill_id": "review", "location": "/workspace/skills/review/SKILL.md", "content_sha256": "a" * 64, "read_complete": True}
    activated = record_execution_action_skill_activation(
        str(tmp_path),
        proposed["session_id"],
        action["action_id"],
        skills=[receipt], call_id="read-call-1",
    )
    assert activated["current_action"]["activated_skills"][0]["skill_id"] == (
        "review"
    )

    assert activated["current_action"]["activated_skills"][0]["read_evidence"] is True
    assert activated["current_action"]["action_hash"] == action["action_hash"]
    with pytest.raises(ValueError, match="successful read receipt"):
        record_execution_action_skill_activation(
            str(tmp_path),
            proposed["session_id"],
            action["action_id"],
            skills=[{"skill_id": "invented_skill"}],
        )


def test_tool_call_skill_read_is_persisted_without_changing_confirmed_plan(tmp_path):
    proposed = propose_execution_action(str(tmp_path), worker_id=42, worker_type="writer",
        specialist_instance_id="spi_skill_snapshot", action=_tool_action("Write report"))
    action = proposed["current_action"]
    receipt = {"skill_id": "writing", "display_name": "Writing guide", "location": "/workspace/skills/writing/SKILL.md",
               "content_sha256": "b" * 64, "start_line": 1, "end_line": 5, "read_complete": True}
    result = record_execution_action_tool_event(str(tmp_path), proposed["session_id"], action["action_id"],
        phase="completed", call={"call_id": "skill_call", "sequence": 1, "tool": "read_file", "exit_code": 0, "skill_read": receipt})
    assert result["current_action"]["tool_calls"][0]["skill_read"] == receipt
    assert result["current_action"]["activated_skills"][0]["read_evidence"]
    assert result["current_action"]["planned_skills"] == []
    assert result["current_action"]["action_hash"] == action["action_hash"]
    with pytest.raises(ValueError, match="Stale"):
        record_execution_action_tool_event(str(tmp_path), proposed["session_id"], action["action_id"],
            phase="completed", execution_run_id="other_run", call={"call_id": "late", "tool": "read_file", "exit_code": 0, "skill_read": receipt})


def test_execution_session_supports_multiple_active_actions(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_parallel",
        action=_tool_action("First task"),
    )
    second = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_parallel",
        action=_tool_action("Second task"),
    )

    assert second["session_id"] == first["session_id"]
    assert [action["title"] for action in second["actions"]] == [
        "First task",
        "Second task",
    ]
    assert second["current_action"]["title"] == "Second task"
    assert second["active_action_ids"] == [
        first["current_action"]["action_id"],
        second["current_action"]["action_id"],
    ]


def test_legacy_execution_cannot_resume_canonical_action_session(tmp_path):
    project = str(tmp_path)
    canonical = propose_execution_action(
        project,
        worker_id=239,
        worker_type="Python Specialist",
        specialist_instance_id="spi_protocol",
        action=_tool_action("Canonical task"),
    )

    legacy = create_or_resume_execution_session(
        project,
        worker_id=239,
        worker_type="Python Specialist",
        specialist_instance_id="spi_protocol",
        language="python",
        session_protocol=LEGACY_TASK_SESSION_PROTOCOL,
    )

    assert canonical["session_protocol"] == EXECUTION_ACTION_SESSION_PROTOCOL
    assert legacy["session_protocol"] == LEGACY_TASK_SESSION_PROTOCOL
    assert legacy["session_id"] != canonical["session_id"]

    with pytest.raises(ValueError, match="another execution protocol"):
        create_or_resume_execution_session(
            project,
            worker_id=239,
            worker_type="Python Specialist",
            specialist_instance_id="spi_protocol",
            language="tool",
            preferred_session_id=canonical["session_id"],
            session_protocol=LEGACY_TASK_SESSION_PROTOCOL,
        )


def test_execution_session_history_migration_is_idempotent(tmp_path):
    project = str(tmp_path)
    session_id = "exec_9_legacy"
    path = execution_session_file_path(project, session_id)
    legacy_payload = {
        "session_id": session_id,
        "worker_id": 9,
        "worker_type": "Python Specialist",
        "language": "python",
        "status": "awaiting_confirmation",
        "current_action": {
            "action_id": "act_legacy",
            "status": "awaiting_confirmation",
            "updated_at": "2026-01-01T00:00:00Z",
        },
        "updated_at": "2026-01-01T00:00:00Z",
    }
    path_obj = Path(path)
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    path_obj.write_text(json.dumps(legacy_payload), encoding="utf-8")

    first = migrate_execution_sessions_once(project)
    migrated = get_execution_session(project, session_id)
    second = migrate_execution_sessions_once(project)

    assert path == str(path_obj)
    assert first["sessions_migrated"] == 1
    assert first == second
    assert migrated["schema_version"] == 2
    assert migrated["session_protocol"] == EXECUTION_ACTION_SESSION_PROTOCOL
    assert migrated["actions"][0]["action_id"] == "act_legacy"
    assert migrated["active_action_ids"] == ["act_legacy"]


def test_read_only_session_summary_does_not_recompute_dependencies(
    tmp_path,
    monkeypatch,
):
    project = str(tmp_path)
    session = propose_execution_action(
        project,
        worker_id=239,
        worker_type="Python Specialist",
        specialist_instance_id="spi_read_only_summary",
        action=_tool_action("Read only summary"),
    )
    monkeypatch.setattr(
        worker_execution_session_service,
        "dependency_readiness",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("read-only summary must use stored dependency state")
        ),
    )

    summary = build_execution_session_summary(
        project,
        session["session_id"],
        refresh_dependencies=False,
    )

    assert summary["current_action"]["action_id"] == (
        session["current_action"]["action_id"]
    )


def test_terminal_action_can_be_rerun_with_stable_identity_and_isolated_attempt(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_replace",
        action=_tool_action("Default integration"),
    )
    first_action = first["current_action"]
    terminal = update_execution_action_status(
        project,
        first["session_id"],
        first_action["action_id"],
        status="completed",
        result_digest={"goal_status": "met"},
    )
    terminal_action = terminal["current_action"]
    replacement_action = _tool_action("PC30 integration")
    replacement_action["replacement_of"] = {
        "action_id": terminal_action["action_id"],
        "task_no": terminal_action["task_no"],
        "expected_action_version": terminal_action["version"],
    }

    replacement = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_replace",
        action=replacement_action,
    )
    proposed = replacement["current_action"]

    assert proposed["task_no"] == terminal_action["task_no"]
    assert proposed["action_id"] == terminal_action["action_id"]
    assert not proposed["replaces_action_id"]
    assert proposed["execution_run_id"] != terminal_action["execution_run_id"]
    assert proposed["attempt_no"] == 2
    assert proposed["output_dir"].startswith(
        f"outputs/{terminal_action['task_no']}_"
    )
    assert proposed["runtime_output_dir"] == proposed["output_dir"]
    assert proposed["delivery_version"] == 2  # PC30 changes a completed delivery.
    assert proposed["output_dir"] == f"{terminal_action['task_root_dir']}/revisions/v2/runs/002"


def test_awaiting_confirmation_action_is_revised_in_place(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_replace_guard",
        action=_tool_action("Active task"),
    )
    target = first["current_action"]
    action = _tool_action("Revised active task")
    action["replacement_of"] = {
        "action_id": target["action_id"],
        "task_no": target["task_no"],
        "expected_action_version": target["version"],
    }

    revised = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_replace_guard",
        action=action,
    )
    revised_action = revised["current_action"]

    assert revised_action["action_id"] == target["action_id"]
    assert revised_action["task_no"] == target["task_no"]
    assert revised_action["output_dir"] == target["output_dir"]
    assert revised_action["version"] == target["version"] + 1
    assert revised_action["status"] == "awaiting_confirmation"
    assert revised_action["title"] == "Revised active task"
    assert revised_action["attempt_no"] == target["attempt_no"]
    assert revised_action["replaces_action_id"] is None
    assert revised_action["replacement_of"] is None
    assert revised_action["revision_of"]["version"] == target["version"]
    assert revised_action["confirmation"]["confirmed_by"] is None
    assert len(revised["actions"]) == 1

    with pytest.raises(ValueError, match="version conflict"):
        propose_execution_action(
            project,
            worker_id=239,
            worker_type="scRNAseqSeurat",
            specialist_instance_id="spi_replace_guard",
            action=action,
        )


def test_replacement_rejects_confirmed_target(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_replace_confirmed_guard",
        action=_tool_action("Confirmed task"),
    )
    target = proposed["current_action"]
    confirmed = confirm_execution_action(
        project,
        proposed["session_id"],
        target["action_id"],
        expected_action_version=target["version"],
        expected_action_hash=target["action_hash"],
    )
    confirmed_target = confirmed["current_action"]
    replacement = _tool_action("Forbidden live revision")
    replacement["replacement_of"] = {
        "action_id": confirmed_target["action_id"],
        "task_no": confirmed_target["task_no"],
        "expected_action_version": confirmed_target["version"],
    }

    with pytest.raises(ValueError, match="Only an awaiting-confirmation or terminal"):
        propose_execution_action(
            project,
            worker_id=239,
            worker_type="scRNAseqSeurat",
            specialist_instance_id="spi_replace_confirmed_guard",
            action=replacement,
        )


def test_execution_action_reference_resolves_exact_task_number_and_cancels(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_cancel",
        action=_tool_action("Unwanted annotation"),
    )
    second = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_cancel",
        action=_tool_action("PC30 replacement"),
    )
    first_action = first["current_action"]
    session, resolved = resolve_execution_action_reference(
        project,
        second["session_id"],
        first_action["task_no"],
    )

    assert session["session_id"] == second["session_id"]
    assert resolved["action_id"] == first_action["action_id"]
    cancelled = cancel_execution_action(
        project,
        second["session_id"],
        resolved["action_id"],
        expected_action_version=resolved["version"],
        actor_id="user-via-specialist:spi_cancel",
        reason="User no longer wants this card.",
    )
    cancelled_action = next(
        action
        for action in cancelled["actions"]
        if action["action_id"] == resolved["action_id"]
    )
    assert cancelled_action["status"] == "cancelled"
    assert cancelled_action["execution_status"] == "cancelled"
    assert cancelled_action["cancelled_by"] == "user-via-specialist:spi_cancel"
    assert cancelled_action["cancellation_reason"] == "User no longer wants this card."
    assert resolved["action_id"] not in cancelled["active_action_ids"]
    assert second["current_action"]["action_id"] in cancelled["active_action_ids"]
    assert cancelled["current_action"]["action_id"] == second["current_action"]["action_id"]
    observer_session = observer_engine.state(project)["execution_sessions"][
        second["session_id"]
    ]
    assert observer_session["current_action"]["action_id"] == second["current_action"]["action_id"]


def test_execution_action_reference_rejects_ambiguous_exact_title(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_ambiguous",
        action=_tool_action("Repeated title"),
    )
    second = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_ambiguous",
        action=_tool_action("Repeated title"),
    )

    with pytest.raises(ValueError, match="ambiguous"):
        resolve_execution_action_reference(
            project,
            second["session_id"],
            "Repeated title",
        )
    assert first["current_action"]["action_id"] in second["active_action_ids"]


def test_runtime_slots_queue_and_release_parallel_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("BIOLAB_SPECIALIST_RUNTIME_SLOTS", "2")
    project = str(tmp_path)
    proposed = []
    for title in ["First task", "Second task", "Third task"]:
        session = propose_execution_action(
            project,
            worker_id=239,
            worker_type="scRNAseqSeurat",
            specialist_instance_id="spi_slots",
            action=_tool_action(title),
        )
        action = session["current_action"]
        confirmed = confirm_execution_action(
            project,
            session["session_id"],
            action["action_id"],
            expected_action_version=action["version"],
            expected_action_hash=action["action_hash"],
        )
        proposed.append((confirmed["session_id"], action["action_id"]))

    session_id = proposed[0][0]
    first_session, first_slot = reserve_execution_runtime_slot(
        project, session_id, proposed[0][1]
    )
    assert first_slot is not None
    mark_execution_runtime_slot_running(
        project,
        session_id,
        proposed[0][1],
        dispatch_id="job_1",
    )
    second_session, second_slot = reserve_execution_runtime_slot(
        project, session_id, proposed[1][1]
    )
    assert second_slot is not None
    queued_session, third_slot = reserve_execution_runtime_slot(
        project, session_id, proposed[2][1]
    )

    assert third_slot is None
    assert len(first_session["runtime_slots"]) == 1
    assert len(second_session["runtime_slots"]) == 2
    assert proposed[2][1] in queued_session["active_action_ids"]
    assert [row["action_id"] for row in list_waiting_execution_actions(project, session_id)] == [
        proposed[2][1]
    ]

    release_execution_runtime_slot(
        project,
        session_id,
        proposed[0][1],
        status="completed",
    )
    resumed, third_slot = reserve_execution_runtime_slot(
        project, session_id, proposed[2][1]
    )
    assert third_slot is not None
    assert len(resumed["runtime_slots"]) == 2


def test_stop_execution_action_releases_only_target_slot_and_keeps_partial_outputs(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("BIOLAB_SPECIALIST_RUNTIME_SLOTS", "2")
    project = str(tmp_path)
    action_ids: list[str] = []
    session_id = ""
    for index, title in enumerate(["First running task", "Second running task"], start=1):
        proposed = propose_execution_action(
            project,
            worker_id=239,
            worker_type="scRNAseqSeurat",
            specialist_instance_id="spi_stop",
            action=_tool_action(title),
        )
        session_id = proposed["session_id"]
        action = proposed["current_action"]
        action_ids.append(action["action_id"])
        confirm_execution_action(
            project,
            session_id,
            action["action_id"],
            expected_action_version=action["version"],
            expected_action_hash=action["action_hash"],
        )
        reserve_execution_runtime_slot(project, session_id, action["action_id"])
        mark_execution_runtime_slot_running(
            project,
            session_id,
            action["action_id"],
            dispatch_id=f"job_{index}",
        )
        update_execution_action_status(
            project,
            session_id,
            action["action_id"],
            status="running",
            dispatch_id=f"job_{index}",
        )

    latest = worker_execution_session_service.get_execution_session(project, session_id)
    first = next(item for item in latest["actions"] if item["action_id"] == action_ids[0])
    stopped = stop_execution_action(
        project,
        session_id,
        action_ids[0],
        expected_action_version=first["version"],
        actor_id="user-ui-stop",
        reason="User stopped this Action.",
        output_bundle={
            "root_path": first["output_dir"],
            "files": [{"path": f"{first['output_dir']}/tables/partial.csv"}],
            "directories": ["tables"],
        },
    )

    stopped_actions = {item["action_id"]: item for item in stopped["actions"]}
    assert stopped_actions[action_ids[0]]["status"] == "cancelled"
    assert stopped_actions[action_ids[0]]["output_files"] == [
        f"{first['output_dir']}/tables/partial.csv"
    ]
    assert stopped_actions[action_ids[1]]["status"] == "running"
    assert stopped["active_action_ids"] == [action_ids[1]]
    assert [slot["action_id"] for slot in stopped["runtime_slots"]] == [action_ids[1]]
    assert stopped["runtime_slot_history"][-1]["action_id"] == action_ids[0]
    assert stopped["runtime_slot_history"][-1]["status"] == "cancelled"
    assert stopped["current_action"]["action_id"] == action_ids[1]


def test_parallel_tool_call_traces_remain_action_scoped(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_trace",
        action=_tool_action("First trace"),
    )
    first_id = first["current_action"]["action_id"]
    second = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_trace",
        action=_tool_action("Second trace"),
    )
    second_id = second["current_action"]["action_id"]
    session_id = second["session_id"]

    record_execution_action_tool_event(
        project,
        session_id,
        first_id,
        phase="started",
        call={"call_id": "first_call", "sequence": 1, "tool": "read_file"},
    )
    final = record_execution_action_tool_event(
        project,
        session_id,
        second_id,
        phase="started",
        call={"call_id": "second_call", "sequence": 1, "tool": "list_dir"},
    )
    traces = {
        action["action_id"]: [call["call_id"] for call in action.get("tool_calls") or []]
        for action in final["actions"]
    }
    assert traces[first_id] == ["first_call"]
    assert traces[second_id] == ["second_call"]


def test_tool_loop_action_confirms_task_contract_and_records_calls(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=239,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_robin",
        action={
            "execution_mode": "tool_loop",
            "title": "Inspect inputs",
            "instruction": "Inspect the project inputs and report whether they are ready.",
            "specialist_plan": ["Inspect inputs", "Check completion criteria"],
            "code_provenance": {"mode": "self_written", "references": []},
            "inputs": ["/workspace/project_data"],
            "expected_outputs": ["An evidence-based readiness answer"],
            "completion_criteria": ["The answer names the inspected inputs"],
            "risk_level": "readonly",
        },
    )
    action = proposed["current_action"]

    assert proposed["language"] == "tool"
    assert action["execution_mode"] == "tool_loop"
    assert action["staged_notebook"] is None
    assert len(action["action_hash"]) == 64

    with pytest.raises(ValueError, match="requires expected action hash"):
        confirm_execution_action(
            project,
            proposed["session_id"],
            action["action_id"],
            expected_action_version=1,
        )

    confirmed = confirm_execution_action(
        project,
        proposed["session_id"],
        action["action_id"],
        expected_action_version=1,
        expected_action_hash=action["action_hash"],
    )
    assert confirmed["current_action"]["confirmed_action_hash"] == action["action_hash"]

    started = record_execution_action_tool_event(
        project,
        proposed["session_id"],
        action["action_id"],
        phase="started",
        call={
            "call_id": "call_1",
            "sequence": 1,
            "tool": "list_dir",
            "args": {"path": "."},
            "decision_summary": "Inspect the bound project root.",
        },
    )
    assert started["current_action"]["tool_calls"][0]["status"] == "running"

    completed = record_execution_action_tool_event(
        project,
        proposed["session_id"],
        action["action_id"],
        phase="completed",
        call={
            "call_id": "call_1",
            "sequence": 1,
            "tool": "list_dir",
            "args": {"path": "."},
            "decision_summary": "Inspect the bound project root.",
            "exit_code": 0,
            "result": "sample.csv",
        },
    )
    calls = completed["current_action"]["tool_calls"]
    assert len(calls) == 1
    assert calls[0]["status"] == "completed"
    assert calls[0]["result"] == "sample.csv"


def test_action_dependencies_are_derived_from_planned_outputs_before_run(tmp_path):
    project = str(tmp_path)
    upstream = propose_execution_action(
        project,
        worker_id=1,
        worker_type="Inventory Specialist",
        specialist_instance_id="spi_inventory",
        action={
            "execution_mode": "tool_loop",
            "title": "Create inventory",
            "instruction": "Create the project inventory.",
            "specialist_plan": ["Inspect inputs", "Write inventory"],
            "code_provenance": {"mode": "self_written", "references": []},
            "inputs": ["/workspace/project_data/raw"],
            "expected_outputs": ["outputs/<action_id>/inventory.csv"],
            "completion_criteria": ["Inventory exists"],
        },
    )
    upstream_action = upstream["current_action"]
    upstream_id = upstream_action["action_id"]
    upstream_output = f"{upstream_action['output_dir']}/inventory.csv"

    assert upstream_action["task_no"] == "T001"
    assert upstream_action["output_dir"].startswith("outputs/T001_Create_inventory")
    assert upstream_action["dependencies"] == []
    assert upstream_action["planned_output_refs"][0]["path"] == upstream_output
    observer_state = observer_engine.state(project)
    assert observer_state["artifact_producer_index"][upstream_output][
        "producer_action_id"
    ] == upstream_id
    assert observer_state["artifact_producer_index"][upstream_output][
        "availability"
    ] == "planned"

    downstream = propose_execution_action(
        project,
        worker_id=2,
        worker_type="Analysis Specialist",
        specialist_instance_id="spi_analysis",
        action={
            "execution_mode": "tool_loop",
            "title": "Analyze inventory",
            "instruction": "Analyze the generated project inventory.",
            "specialist_plan": ["Read inventory", "Summarize it"],
            "code_provenance": {"mode": "self_written", "references": []},
            "inputs": [f"/workspace/project_data/{upstream_output}"],
            "expected_outputs": ["outputs/<action_id>/summary.md"],
            "completion_criteria": ["Summary exists"],
        },
    )
    downstream_action = downstream["current_action"]
    assert downstream_action["task_no"] == "T002"
    assert downstream_action["dependencies"] == [upstream_id]
    assert downstream_action["unmet_dependencies"] == [upstream_id]
    assert downstream_action["dependency_status"] == "waiting_upstream"
    assert downstream_action["input_refs"][0]["producer_action_id"] == upstream_id

    with pytest.raises(ValueError, match="waiting for upstream task output"):
        confirm_execution_action(
            project,
            downstream["session_id"],
            downstream_action["action_id"],
            expected_action_version=1,
            expected_action_hash=downstream_action["action_hash"],
        )

    confirm_execution_action(
        project,
        upstream["session_id"],
        upstream_id,
        expected_action_version=1,
        expected_action_hash=upstream_action["action_hash"],
    )
    update_execution_action_status(
        project,
        upstream["session_id"],
        upstream_id,
        status="completed",
        output_files=[upstream_output],
        result_digest={"goal_status": "met"},
    )

    artifact = tmp_path / upstream_output
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("validated input", encoding="utf-8")

    refreshed = build_execution_session_summary(project, downstream["session_id"])
    assert refreshed["current_action"]["dependency_status"] == "ready"
    assert refreshed["current_action"]["unmet_dependencies"] == []
    confirmed_downstream = confirm_execution_action(
        project,
        downstream["session_id"],
        downstream_action["action_id"],
        expected_action_version=1,
        expected_action_hash=downstream_action["action_hash"],
    )
    assert confirmed_downstream["current_action"]["status"] == "confirmed"


def test_tool_call_details_are_not_duplicated_into_observer_ledger(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=11,
        worker_type="Tool Specialist",
        specialist_instance_id="spi_tool",
        action={
            "execution_mode": "tool_loop",
            "title": "Inspect a file",
            "instruction": "Inspect one project file.",
            "specialist_plan": ["Read the file"],
            "code_provenance": {"mode": "self_written", "references": []},
            "inputs": ["/workspace/project_data/sample.csv"],
            "expected_outputs": ["A concise answer"],
            "completion_criteria": ["The answer reflects the file"],
        },
    )
    action = proposed["current_action"]
    record_execution_action_tool_event(
        project,
        proposed["session_id"],
        action["action_id"],
        phase="completed",
        call={
            "call_id": "call_read",
            "sequence": 1,
            "tool": "read_file",
            "args": {"path": "/workspace/project_data/sample.csv"},
            "result": "ok",
        },
    )

    event_types = {
        row["event_type"] for row in observer_engine.timeline(project, limit=100)
    }
    assert "execution.session.action.tool_call.completed" not in event_types


def test_runtime_package_install_command_honors_python_version():
    assert (
        worker_execution_service._build_runtime_package_install_command(
            package_name="scanpy",
            language="python",
            version="1.9.8",
        )
        == "python3 -m pip install scanpy==1.9.8"
    )
    assert (
        worker_execution_service._build_runtime_package_install_command(
            package_name="scanpy[leiden]==1.9.8",
            language="python",
            version="1.10.0",
        )
        == "python3 -m pip install 'scanpy[leiden]==1.9.8'"
    )


def test_runtime_package_request_normalizes_python_specs_for_profiles():
    request = worker_execution_service._normalize_runtime_package_request(
        {"name": "scanpy[leiden]==1.9.8", "language": "python", "critical": True}
    )

    assert request == {
        "name": "scanpy[leiden]==1.9.8",
        "profile_name": "scanpy",
        "language": "python",
        "version": "1.9.8",
    }


def test_runtime_package_installed_check_strips_python_spec():
    commands: list[str] = []

    class FakeContainerManager:
        @staticmethod
        def exec_command(container, command):
            commands.append(command)
            return 0, "ok"

    assert worker_execution_service._is_package_already_installed(
        container_manager=FakeContainerManager,
        container=object(),
        package_name="scanpy[leiden]==1.9.8",
        language="python",
    ) is True

    assert commands == ["python3 -m pip show scanpy >/dev/null 2>&1"]


def test_execution_session_creation_mirrors_metadata_into_kernel_state(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
        metadata={
            "created_via": "manual_create",
            "worker_name": "Analyst A",
            "roster_entry_id": "slot-a",
            "empty_value": "",
            "none_value": None,
        },
    )

    kernel_state = get_execution_session_kernel_state(project, session["session_id"])

    expected_metadata = {
        "created_via": "manual_create",
        "worker_name": "Analyst A",
        "roster_entry_id": "slot-a",
    }
    assert session["metadata"] == expected_metadata
    assert kernel_state["metadata"] == expected_metadata


def test_execution_action_confirmation_and_result_stay_on_same_session_card(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=8,
        worker_type="Seurat Specialist",
        specialist_instance_id="spi_robin",
        language="r",
        action=_complete_action(
            "Inventory 10x samples",
            "Inspect the project data and write a sample inventory.",
            language="r",
            inputs=["/workspace/project_data"],
            expected_outputs=["outputs/sample_inventory.csv"],
            completion_criteria=["Inventory lists every detected sample"],
            risk_level="readonly",
        ),
        metadata={"worker_name": "Robin"},
    )
    session_id = proposed["session_id"]
    action_id = proposed["current_action"]["action_id"]
    assert proposed["current_action"]["execution_status"] == "pending"
    assert proposed["current_action"]["result_status"] == "not_reviewed"
    assert proposed["current_action"]["output_bundle"] == {
        "root_path": proposed["current_action"]["output_dir"],
        "artifacts": [],
    }

    confirmed = confirm_execution_action(
        project,
        session_id,
        action_id,
        expected_action_version=1,
        expected_notebook_hash=proposed["current_action"]["notebook_hash"],
    )
    running = update_execution_action_status(
        project,
        session_id,
        action_id,
        status="running",
        dispatch_id="dispatch-1",
    )
    reviewing = update_execution_action_status(
        project,
        session_id,
        action_id,
        status="reviewing",
        summary="Reading generated artifacts.",
        output_files=["outputs/act/sample_inventory.csv"],
    )
    result_digest = {
        "schema_version": 1,
        "result_id": "res_inventory",
        "action_id": action_id,
        "goal_status": "met",
        "direct_answer": "Five samples were found and all required inputs are present.",
        "key_observations": ["Five samples were found."],
        "evidence": [{
            "claim": "Five samples were found.",
            "source": "outputs/act/sample_inventory.csv",
            "selector": "rows=1-5",
        }],
        "limitations": [],
        "next_step": "Create analysis objects.",
    }
    completed = update_execution_action_status(
        project,
        session_id,
        action_id,
        status="completed",
        summary="Inventory completed.",
        output_files=["outputs/act/sample_inventory.csv"],
        notebook_path="outputs/act/analysis_session.ipynb",
        result_digest=result_digest,
    )
    summary = build_execution_session_summary(project, session_id)

    assert confirmed["session_id"] == session_id
    assert running["current_action"]["status"] == "running"
    assert running["current_action"]["execution_status"] == "running"
    assert running["current_action"]["result_status"] == "not_reviewed"
    assert reviewing["current_action"]["status"] == "reviewing"
    assert reviewing["current_action"]["execution_status"] == "succeeded"
    assert reviewing["current_action"]["result_status"] == "reviewing"
    assert completed["current_action"]["action_id"] == action_id
    assert summary["current_action"]["status"] == "completed"
    assert summary["current_action"]["execution_status"] == "succeeded"
    assert summary["current_action"]["result_status"] == "conclusive"
    assert summary["current_action"]["output_files"] == [
        "outputs/act/sample_inventory.csv"
    ]
    assert summary["current_action"]["result_digest"]["direct_answer"].startswith("Five samples")
    assert summary["current_action"]["output_bundle"] == {
        "root_path": proposed["current_action"]["output_dir"],
        "artifacts": ["outputs/act/sample_inventory.csv"],
    }
    projected = observer_engine.state(project)["execution_sessions"][session_id]
    assert projected["current_action"]["status"] == "completed"
    assert observer_engine.task(project, action_id)["status"] == "succeeded"
    assert observer_engine.task(project, action_id)["result_digest"]["result_id"] == "res_inventory"


def test_execution_action_tracks_runtime_and_result_status_independently(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=18,
        worker_type="Python Specialist",
        specialist_instance_id="spi_status",
        action=_complete_action("Inspect results", "Inspect the results."),
    )
    action_id = proposed["current_action"]["action_id"]
    partial = update_execution_action_status(
        project,
        proposed["session_id"],
        action_id,
        status="completed",
        result_digest={"goal_status": "partially_met"},
    )

    assert partial["current_action"]["execution_status"] == "succeeded"
    assert partial["current_action"]["result_status"] == "partial"

    failed_proposal = propose_execution_action(
        project,
        worker_id=18,
        worker_type="Python Specialist",
        specialist_instance_id="spi_status",
        action=_complete_action("Retry inspection", "Retry the inspection."),
    )
    failed = update_execution_action_status(
        project,
        failed_proposal["session_id"],
        failed_proposal["current_action"]["action_id"],
        status="failed",
        error="runtime unavailable",
    )

    assert failed["current_action"]["execution_status"] == "failed"
    assert failed["current_action"]["result_status"] == "not_reviewed"


def test_execution_action_confirmation_rejects_stale_card_version(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=9,
        worker_type="Python Specialist",
        specialist_instance_id="spi_python",
        action=_complete_action("Inspect files", "Inspect the data files."),
    )

    with pytest.raises(ValueError, match="version conflict"):
        confirm_execution_action(
            project,
            proposed["session_id"],
            proposed["current_action"]["action_id"],
            expected_action_version=99,
        )


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        ("specialist_plan", [], "non-empty specialist_plan"),
        ("code_provenance", None, "requires code_provenance"),
        ("code_provenance", {}, "code_provenance.mode"),
        ("staged_notebook", None, "requires staged_notebook"),
    ],
)
def test_execution_action_proposal_requires_complete_frozen_notebook(
    tmp_path,
    field,
    replacement,
    message,
):
    action = _complete_action("Inspect files", "Inspect the data files.")
    action[field] = replacement

    with pytest.raises(ValueError, match=message):
        propose_execution_action(
            str(tmp_path),
            worker_id=91,
            worker_type="Python Specialist",
            specialist_instance_id=f"spi_missing_{field}",
            action=action,
        )
    assert list_execution_sessions(str(tmp_path)) == []


def test_legacy_awaiting_action_without_notebook_cannot_be_confirmed(
    tmp_path,
    monkeypatch,
):
    legacy_session = {
        "session_id": "ses_legacy",
        "current_action": {
            "action_id": "act_legacy",
            "version": 1,
            "status": "awaiting_confirmation",
            "title": "Legacy action",
            "instruction": "Run legacy generated code.",
        },
    }
    monkeypatch.setattr(
        worker_execution_session_service,
        "get_execution_session",
        lambda *_args, **_kwargs: legacy_session,
    )

    with pytest.raises(ValueError, match="Specialist must submit a new proposal"):
        confirm_execution_action(
            str(tmp_path),
            "ses_legacy",
            "act_legacy",
            expected_action_version=1,
            expected_notebook_hash="legacy-hash",
        )


def test_execution_action_freezes_planned_notebook_and_requires_matching_hash(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=10,
        worker_type="Python Specialist",
        specialist_instance_id="spi_planner",
        action={
            "title": "Compare cell proportions",
            "instruction": "Compare cell proportions between the two groups.",
            "specialist_plan": [
                "Load the confirmed cell-level metadata.",
                "Compute and save the group comparison.",
            ],
            "code_provenance": {
                "mode": "referenced",
                "references": [{
                    "source_type": "file",
                    "location": "/workspace/worker/skills/proportion_test.py",
                    "version": "v2",
                    "used_cells": ["load", "compare"],
                    "summary": "Adapted the validated proportion-test helper.",
                }],
            },
            "staged_notebook": {
                "version": 3,
                "cells": [
                    {
                        "cell_id": "load",
                        "purpose": "Load the cell metadata used by the comparison.",
                        "language": "python",
                        "code": "import pandas as pd\nmeta = pd.read_csv('metadata.csv')",
                        "expected_outputs": [],
                    },
                    {
                        "cell_id": "compare",
                        "purpose": "Calculate group differences and save the table.",
                        "language": "python",
                        "code": "meta.groupby(['group', 'cell_type']).size().to_csv('outputs/result.csv')",
                        "expected_outputs": ["outputs/result.csv"],
                    },
                ],
            },
            "bounded_repair_policy": {"enabled": True},
        },
    )
    action = proposed["current_action"]
    notebook = action["staged_notebook"]
    expected_hash = hashlib.sha256(
        json.dumps(
            {"version": 3, "cells": notebook["cells"]},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    assert action["specialist_plan"][0].startswith("Load")
    assert action["code_provenance"]["mode"] == "referenced"
    assert notebook["hash"] == expected_hash
    assert action["notebook_hash"] == expected_hash
    assert action["bounded_repair_policy"]["allowed_changes"] == [
        "syntax",
        "path",
        "package_call",
        "data_format",
    ]

    with pytest.raises(ValueError, match="requires expected notebook hash"):
        confirm_execution_action(
            project,
            proposed["session_id"],
            action["action_id"],
            expected_action_version=1,
        )
    with pytest.raises(ValueError, match="notebook hash conflict"):
        confirm_execution_action(
            project,
            proposed["session_id"],
            action["action_id"],
            expected_action_version=1,
            expected_notebook_hash="stale-hash",
        )

    confirmed = confirm_execution_action(
        project,
        proposed["session_id"],
        action["action_id"],
        expected_action_version=1,
        expected_notebook_hash=expected_hash,
        actor_id="user-7",
    )

    assert confirmed["current_action"]["confirmed_notebook_hash"] == expected_hash
    assert confirmed["current_action"]["confirmation"] == {
        "required": True,
        "confirmed_by": "user-7",
        "confirmed_at": confirmed["current_action"]["confirmed_at"],
        "confirmed_action_version": 1,
        "confirmed_notebook_hash": expected_hash,
    }


def test_confirmed_execution_authorization_is_private_and_server_verified(tmp_path):
    project = str(tmp_path)
    proposed = propose_execution_action(
        project,
        worker_id=21,
        worker_type="Python Specialist",
        specialist_instance_id="spi_trusted",
        action={
            "title": "Run trusted cell",
            "instruction": "Run the confirmed cell.",
            "specialist_plan": ["Write the confirmed output."],
            "code_provenance": {"mode": "self_written", "references": []},
            "staged_notebook": {
                "version": 1,
                "cells": [{
                    "cell_id": "write",
                    "purpose": "Write the confirmed output.",
                    "language": "python",
                    "code": "print('confirmed')",
                    "expected_outputs": [],
                }],
            },
        },
    )
    action = proposed["current_action"]
    confirmed = confirm_execution_action(
        project,
        proposed["session_id"],
        action["action_id"],
        expected_action_version=action["version"],
        expected_notebook_hash=action["notebook_hash"],
    )
    authorization = get_confirmed_execution_action_authorization(confirmed)

    assert authorization is not None
    assert "token" not in authorization
    private_token = confirmed["_private_runtime_metadata"]["token"]
    public_summary = build_execution_session_summary(
        project,
        proposed["session_id"],
    )
    assert private_token not in json.dumps(public_summary)
    assert private_token not in json.dumps(observer_engine.state(project))
    verified = verify_confirmed_execution_action(
        project,
        execution_session_id=authorization["execution_session_id"],
        action_id=authorization["action_id"],
        action_version=authorization["action_version"],
        notebook_hash=authorization["notebook_hash"],
    )
    assert verified["action_id"] == action["action_id"]

    with pytest.raises(ValueError, match="notebook hash mismatch"):
        verify_confirmed_execution_action(
            project,
            execution_session_id=authorization["execution_session_id"],
            action_id=authorization["action_id"],
            action_version=authorization["action_version"],
            notebook_hash="forged-hash",
        )


def test_staged_code_paths_are_normalized_before_hash_and_display(tmp_path):
    project = str(tmp_path)
    duplicated_path = (
        f"/workspace/project_data/project_data/files/{tmp_path.name}/input.csv"
    )
    proposed = propose_execution_action(
        project,
        worker_id=22,
        worker_type="Python Specialist",
        specialist_instance_id="spi_paths",
        action={
            "title": "Normalize input path",
            "instruction": "Read the input.",
            "specialist_plan": ["Read the normalized project input."],
            "code_provenance": {"mode": "self_written", "references": []},
            "staged_notebook": {
                "version": 1,
                "cells": [{
                    "cell_id": "read",
                    "purpose": "Read the normalized project input.",
                    "language": "python",
                    "code": f"open('{duplicated_path}').read()",
                    "expected_outputs": [],
                }],
            },
        },
    )
    notebook = proposed["current_action"]["staged_notebook"]

    assert notebook["cells"][0]["code"] == (
        "open('/workspace/project_data/input.csv').read()"
    )
    assert notebook["hash"] == hashlib.sha256(
        json.dumps(
            {"version": 1, "cells": notebook["cells"]},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def test_new_execution_action_clears_and_rebinds_recovery_state(tmp_path):
    project = str(tmp_path)
    first = propose_execution_action(
        project,
        worker_id=23,
        worker_type="Python Specialist",
        specialist_instance_id="spi_recovery",
        action={
            "title": "First action",
            "instruction": "Create the first checkpoint.",
            "specialist_plan": ["Create a checkpointable result."],
            "code_provenance": {"mode": "self_written", "references": []},
            "staged_notebook": {
                "version": 1,
                "cells": [{
                    "cell_id": "first",
                    "purpose": "Create a checkpointable result.",
                    "language": "python",
                    "code": "print('first')",
                    "expected_outputs": ["outputs/first.csv"],
                }],
            },
        },
    )
    first_action = first["current_action"]
    confirm_execution_action(
        project,
        first["session_id"],
        first_action["action_id"],
        expected_action_version=first_action["version"],
        expected_notebook_hash=first_action["notebook_hash"],
    )
    checkpoint = record_execution_checkpoint(
        project,
        first["session_id"],
        label="first",
        relative_path="outputs/first.csv",
    )
    assert checkpoint["action_id"] == first_action["action_id"]
    assert checkpoint["notebook_hash"] == first_action["notebook_hash"]
    update_execution_session_kernel_state(
        project,
        first["session_id"],
        metadata={"resume_recommended_step_index": 2},
    )
    update_execution_action_status(
        project,
        first["session_id"],
        first_action["action_id"],
        status="completed",
    )

    second = propose_execution_action(
        project,
        worker_id=23,
        worker_type="Python Specialist",
        specialist_instance_id="spi_recovery",
        action=_complete_action("Second action", "Start fresh."),
    )
    kernel_state = get_execution_session_kernel_state(project, second["session_id"])

    assert kernel_state["checkpoints"] == []
    assert "resume_recommended_step_index" not in kernel_state["metadata"]
    assert get_latest_execution_session_checkpoint(
        project,
        second["session_id"],
    ) is None


def test_execution_action_records_project_map_targets_from_server_binding(tmp_path):
    proposed = propose_execution_action(
        str(tmp_path),
        worker_id=10,
        worker_type="Python Specialist",
        specialist_instance_id="spi_planner",
        action=_complete_action(
            "Build inventory",
            "Build the sample inventory.",
            target_milestone_ids=["mil_inventory", "mil_inventory"],
            target_project_map_version=4,
        ),
    )

    action = proposed["current_action"]
    assert action["target_milestone_ids"] == ["mil_inventory"]
    assert action["target_project_map_version"] == 4
    assert action["project_map_completion_claim"] is None

    with pytest.raises(ValueError, match="Invalid target milestone ID"):
        propose_execution_action(
            str(tmp_path),
            worker_id=10,
            worker_type="Python Specialist",
            specialist_instance_id="spi_planner",
            action={
                "title": "Unsafe target",
                "instruction": "Try an invalid target.",
                "target_milestone_ids": ["../../milestone"],
            },
        )


def test_execution_action_rejects_mixed_language_staged_notebook(tmp_path):
    with pytest.raises(ValueError, match="Mixed-language staged notebooks"):
        propose_execution_action(
            str(tmp_path),
            worker_id=10,
            worker_type="Python Specialist",
            specialist_instance_id="spi_planner",
            language="python",
            action={
                "title": "Run a mixed notebook",
                "instruction": "Run the staged notebook.",
                "specialist_plan": ["Run both cells."],
                "code_provenance": {"mode": "self_written", "references": []},
                "staged_notebook": {
                    "version": 1,
                    "cells": [
                        {
                            "cell_id": "python_cell",
                            "purpose": "Run Python code.",
                            "language": "python",
                            "code": "print('python')",
                        },
                        {
                            "cell_id": "r_cell",
                            "purpose": "Run R code.",
                            "language": "r",
                            "code": "print('r')",
                        },
                    ],
                },
            },
        )

    with pytest.raises(ValueError, match="Execution language must be python or r"):
        propose_execution_action(
            str(tmp_path),
            worker_id=10,
            worker_type="Python Specialist",
            specialist_instance_id="spi_planner",
            language="python",
            action={
                "title": "Run an unsupported notebook",
                "instruction": "Run the staged notebook.",
                "specialist_plan": ["Run the cell."],
                "code_provenance": {"mode": "self_written", "references": []},
                "staged_notebook": {
                    "version": 1,
                    "cells": [
                        {
                            "cell_id": "javascript_cell",
                            "purpose": "Run JavaScript code.",
                            "language": "javascript",
                            "code": "console.log('javascript')",
                        }
                    ],
                },
            },
        )


def test_execution_action_language_comes_from_notebook_not_specialist_type(tmp_path):
    project = str(tmp_path)
    python_action = propose_execution_action(
        project,
        worker_id=10,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_robin",
        language="r",
        action=_complete_action(
            "Inventory files",
            "Inspect the project inputs with Python.",
            language="python",
        ),
    )

    assert python_action["language"] == "python"
    assert python_action["current_action"]["language"] == "python"
    assert python_action["current_action"]["staged_notebook"]["cells"][0][
        "language"
    ] == "python"

    update_execution_action_status(
        project,
        python_action["session_id"],
        python_action["current_action"]["action_id"],
        status="failed",
        error="Stopped before confirmation for language routing test.",
    )
    r_action = propose_execution_action(
        project,
        worker_id=10,
        worker_type="scRNAseqSeurat",
        specialist_instance_id="spi_robin",
        action=_complete_action(
            "Run Seurat QC",
            "Create the Seurat object in R.",
            language="r",
        ),
    )

    assert r_action["language"] == "r"
    assert r_action["session_id"] != python_action["session_id"]
    assert {row["language"] for row in list_execution_sessions(project)} == {
        "python",
        "r",
    }


def test_execution_action_rejects_incomplete_staged_cell(tmp_path):
    with pytest.raises(ValueError, match="requires code"):
        propose_execution_action(
            str(tmp_path),
            worker_id=11,
            worker_type="R Specialist",
            specialist_instance_id="spi_r",
            language="r",
            action={
                "title": "Run QC",
                "instruction": "Run the confirmed QC notebook.",
                "specialist_plan": ["Calculate QC metrics."],
                "code_provenance": {"mode": "self_written", "references": []},
                "staged_notebook": {
                    "version": 1,
                    "cells": [{"purpose": "Calculate QC metrics.", "code": ""}],
                },
            },
        )


def test_execution_action_rejects_reference_to_unknown_staged_cell(tmp_path):
    with pytest.raises(ValueError, match="unknown staged cells"):
        propose_execution_action(
            str(tmp_path),
            worker_id=12,
            worker_type="Python Specialist",
            specialist_instance_id="spi_reference",
            action={
                "title": "Run referenced code",
                "instruction": "Run the reviewed implementation.",
                "specialist_plan": ["Run the reviewed implementation."],
                "code_provenance": {
                    "mode": "referenced",
                    "references": [{
                        "location": "https://example.test/repository",
                        "used_cells": ["missing_cell"],
                    }],
                },
                "staged_notebook": {
                    "version": 1,
                    "cells": [{
                        "cell_id": "real_cell",
                        "purpose": "Run the reviewed calculation.",
                        "code": "print('ok')",
                    }],
                },
            },
        )


def test_execution_session_resume_uses_the_explicit_authorized_session(tmp_path):
    project = str(tmp_path)
    first = create_or_resume_execution_session(
        project,
        worker_id=3,
        worker_type="Python Analyst",
        task_id="task-one",
        specialist_instance_id="spi-one",
        allow_resume=False,
    )
    create_or_resume_execution_session(
        project,
        worker_id=4,
        worker_type="Python Analyst",
        task_id="task-two",
        specialist_instance_id="spi-two",
        allow_resume=False,
    )

    resumed = create_or_resume_execution_session(
        project,
        worker_id=3,
        worker_type="Python Analyst",
        task_id="task-one",
        specialist_instance_id="spi-one",
        preferred_session_id=first["session_id"],
    )

    assert resumed["session_id"] == first["session_id"]


def test_execution_session_resume_rejects_mismatched_authorized_session(tmp_path):
    project = str(tmp_path)
    first = create_or_resume_execution_session(
        project,
        worker_id=3,
        worker_type="Python Analyst",
        task_id="task-one",
        specialist_instance_id="spi-one",
        allow_resume=False,
    )

    with pytest.raises(ValueError, match="another Specialist"):
        create_or_resume_execution_session(
            project,
            worker_id=3,
            worker_type="Python Analyst",
            task_id="task-one",
            specialist_instance_id="spi-other",
            preferred_session_id=first["session_id"],
        )


def test_execution_session_lifecycle_is_observed_without_completing_task_early(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=7,
        worker_type="Python Analyst",
        task_id="task_observed",
        specialist_instance_id="spi_observed",
        allow_resume=False,
    )
    step = begin_execution_step(project, session["session_id"], title="QC")
    complete_execution_step(project, session["session_id"], step["step_id"])

    state = observer_engine.state(project)
    projected_session = state["execution_sessions"][session["session_id"]]
    assert projected_session["status"] == "idle"
    assert projected_session["steps_started"] == 1
    assert projected_session["steps_succeeded"] == 1
    assert state["tasks"]["task_observed"]["status"] == "running"


def test_execution_session_kernel_metadata_update_removes_blank_values(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
        metadata={"worker_name": "Analyst A", "last_dispatch_celery_id": "abc123"},
    )

    kernel_state = update_execution_session_kernel_state(
        project,
        session["session_id"],
        metadata={
            "worker_name": "Analyst B",
            "last_dispatch_celery_id": None,
            "last_dispatch_reason": "",
        },
    )

    assert kernel_state["metadata"] == {"worker_name": "Analyst B"}


def test_execution_session_health_idle_without_kernel(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )

    summary = build_execution_session_summary(project, session["session_id"])

    assert summary is not None
    assert summary["health"]["state"] == "idle"
    assert "start_kernel" in summary["health"]["recommended_actions"]


def test_execution_session_health_healthy_with_server_pid(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    update_execution_session_kernel_state(
        project,
        session["session_id"],
        status="ready",
        metadata={"server_pid": 1234, "server_backend": "persistent_python_process"},
    )

    summary = build_execution_session_summary(project, session["session_id"])

    assert summary is not None
    assert summary["health"]["state"] == "healthy"
    assert summary["health"]["signals"]["has_server_pid"] is True


def test_execution_session_health_running_stale_without_runtime(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    step = begin_execution_step(project, session["session_id"], title="QC")
    # Simulate a stale session.json: running state remains, but steps no longer
    # show an active execution and no runtime server is registered.
    complete_execution_step(project, session["session_id"], step["step_id"])
    begin_execution_step(project, session["session_id"], title="PCA")
    fail_execution_step(project, session["session_id"], "step_0002", error="kernel disappeared")
    begin_execution_step(project, session["session_id"], title="UMAP")

    summary = build_execution_session_summary(project, session["session_id"])

    assert summary is not None
    assert summary["status"] == "running"
    assert summary["health"]["state"] == "running_stale"
    assert summary["health"]["severity"] == "warning"


def test_execution_session_health_recoverable_after_checkpointed_error(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    step = begin_execution_step(project, session["session_id"], title="QC")
    checkpoint = record_execution_checkpoint(
        project,
        session["session_id"],
        label="after qc",
        relative_path=".biolab/execution_sessions/demo/checkpoints/qc.pkl",
    )
    fail_execution_step(project, session["session_id"], step["step_id"], error="package missing")

    summary = build_execution_session_summary(project, session["session_id"])

    assert summary is not None
    assert checkpoint["checkpoint_id"] == "ckpt_0001"
    assert summary["health"]["state"] == "recoverable"
    assert "resume_from_checkpoint" in summary["health"]["recommended_actions"]


def test_execution_session_health_dead_after_error_without_checkpoint(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    step = begin_execution_step(project, session["session_id"], title="QC")
    fail_execution_step(project, session["session_id"], step["step_id"], error="kernel died")

    summary = build_execution_session_summary(project, session["session_id"])

    assert summary is not None
    assert summary["health"]["state"] == "dead"
    assert "new_session" in summary["health"]["recommended_actions"]


def test_runtime_probe_marks_dead_when_server_pid_is_not_alive(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    update_execution_session_kernel_state(
        project,
        session["session_id"],
        status="ready",
        metadata={"server_pid": 1234},
    )
    summary = build_execution_session_summary(project, session["session_id"])

    health = apply_runtime_probe_to_execution_session_health(
        summary["health"],
        server_status={"alive": False, "heartbeat": None},
    )

    assert health["state"] == "dead"
    assert health["signals"]["runtime_server_alive"] is False
    assert "new_session" in health["recommended_actions"]


def test_runtime_probe_marks_recoverable_when_dead_with_checkpoint(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    record_execution_checkpoint(
        project,
        session["session_id"],
        label="safe point",
        relative_path=".biolab/execution_sessions/demo/checkpoints/safe.pkl",
    )
    summary = build_execution_session_summary(project, session["session_id"])

    health = apply_runtime_probe_to_execution_session_health(
        summary["health"],
        server_status={"alive": False, "heartbeat": None},
    )

    assert health["state"] == "recoverable"
    assert "resume_from_checkpoint" in health["recommended_actions"]


def test_runtime_probe_marks_stale_heartbeat_as_recoverable(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    record_execution_checkpoint(
        project,
        session["session_id"],
        label="safe point",
        relative_path=".biolab/execution_sessions/demo/checkpoints/safe.pkl",
    )
    summary = build_execution_session_summary(project, session["session_id"])
    stale_updated_at = int(time.time() * 1000) - 300_000

    health = apply_runtime_probe_to_execution_session_health(
        summary["health"],
        server_status={"alive": True, "heartbeat": {"updated_at": stale_updated_at, "status": "idle"}},
        heartbeat_stale_ms=120_000,
    )

    assert health["state"] == "recoverable"
    assert health["signals"]["heartbeat_stale"] is True


def test_runtime_probe_success_overrides_static_health_to_healthy(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="Python Analyst",
        allow_resume=False,
    )
    summary = build_execution_session_summary(project, session["session_id"])

    health = apply_runtime_probe_to_execution_session_health(
        summary["health"],
        server_status={"alive": True, "heartbeat": {"updated_at": int(time.time() * 1000), "status": "idle"}},
        runtime_probe={"cwd": "/workspace", "python_version": "3.11.0"},
    )

    assert health["state"] == "healthy"
    assert health["signals"]["runtime_probe_ok"] is True
    assert health["signals"]["runtime_cwd"] == "/workspace"


def test_execution_session_summary_exposes_kernel_backend_metadata(tmp_path):
    project = str(tmp_path)
    session = create_or_resume_execution_session(
        project,
        worker_id=1,
        worker_type="scRNAseqSeurat",
        language="r",
        allow_resume=False,
    )
    update_execution_session_kernel_state(
        project,
        session["session_id"],
        metadata={
            "kernel_backend": "jupyter_irkernel_bridge",
            "runtime_mode": "persistent_kernel",
            "kernel_name": "ir",
            "server_backend": "jupyter_irkernel_bridge",
            "server_pid": 1234,
        },
    )

    summary = build_execution_session_summary(project, session["session_id"])

    assert summary["kernel_backend"] == "jupyter_irkernel_bridge"
    assert summary["runtime_mode"] == "persistent_kernel"
    assert summary["kernel_name"] == "ir"
    assert summary["server"]["backend"] == "jupyter_irkernel_bridge"


def test_execution_sessions_are_isolated_by_specialist_instance(tmp_path):
    project = str(tmp_path)

    first = create_or_resume_execution_session(
        project,
        worker_id=229,
        worker_type="Bioinformatics",
        specialist_instance_id="spi_0123456789abcdef",
    )
    first_resumed = create_or_resume_execution_session(
        project,
        worker_id=229,
        worker_type="Bioinformatics",
        specialist_instance_id="spi_0123456789abcdef",
    )
    second = create_or_resume_execution_session(
        project,
        worker_id=229,
        worker_type="Bioinformatics",
        specialist_instance_id="spi_fedcba9876543210",
    )
    legacy = create_or_resume_execution_session(
        project,
        worker_id=229,
        worker_type="Bioinformatics",
    )

    assert first_resumed["session_id"] == first["session_id"]
    assert second["session_id"] != first["session_id"]
    assert legacy["session_id"] not in {first["session_id"], second["session_id"]}
    assert first["specialist_instance_id"] == "spi_0123456789abcdef"
    assert second["specialist_instance_id"] == "spi_fedcba9876543210"
