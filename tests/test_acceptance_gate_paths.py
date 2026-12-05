"""Feature tests: acceptance gate on the Tool Call loop path + strict mode."""

from __future__ import annotations

import types

import pytest

pytest.importorskip("flask_sqlalchemy")

from backend.routes import worker_routes
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.biolab.worker.acceptance_gate_service import (
    ACCEPTANCE_GATE_STRICT_ENV,
    acceptance_gate_blocks_completion,
)

SOURCE_REQUEST = "The answer must be one of: A) 100 B) 200"


def _propose_and_confirm_tool_loop_action(tmp_path):
    proposed = sessions.propose_execution_action(
        str(tmp_path),
        worker_id=7,
        worker_type="Python",
        specialist_instance_id="spi_loop",
        action={
            "execution_mode": "tool_loop",
            "title": "Count cells",
            "instruction": "Count the cells.",
            "specialist_plan": ["Count."],
            "code_provenance": {"mode": "self_written", "references": []},
            "inputs": [],
            "expected_outputs": ["report.md"],
            "completion_criteria": ["Report exists."],
            "source_request": SOURCE_REQUEST,
        },
    )
    session_id = proposed["session_id"]
    action = proposed["current_action"]
    confirmed = sessions.confirm_execution_action(
        str(tmp_path),
        session_id,
        action["action_id"],
        expected_action_version=int(action["version"]),
        expected_action_hash=str(action.get("action_hash") or ""),
    )
    return session_id, action["action_id"], confirmed


def _run_tool_loop_to_terminal(monkeypatch, tmp_path, gate_result, *, staged=False):
    """Dispatch a confirmed Tool Call loop action and drive it to 'done'."""
    session_id, action_id, confirmed = _propose_and_confirm_tool_loop_action(tmp_path)

    if staged:
        # Compatibility with older server-created staged replacement metadata.
        # Current legacy tool-loop plans normally publish in their own runs/NNN.
        read_action = worker_routes.get_execution_action

        def staged_action(*args, **kwargs):
            action = read_action(*args, **kwargs)
            return {**action, "runtime_output_dir": "outputs/.task-staging/test"}

        monkeypatch.setattr(worker_routes, "get_execution_action", staged_action)
        confirmed = {
            **confirmed,
            "current_action": staged_action(str(tmp_path), session_id, action_id),
        }
        confirmed["actions"] = [
            (
                staged_action(str(tmp_path), session_id, action_id)
                if item["action_id"] == action_id
                else item
            )
            for item in confirmed.get("actions", [])
        ]

    captured: dict = {"event_order": []}

    def fake_dispatch_agent_turn(**kwargs):
        captured["on_event"] = kwargs["on_event"]
        captured["user_message"] = kwargs["user_message"]
        return "job_test"

    gate_calls: list[dict] = []

    def fake_gate(**kwargs):
        captured["event_order"].append("acceptance")
        gate_calls.append(kwargs)
        return dict(gate_result)

    def fake_publish(*args, **kwargs):
        captured["event_order"].append("publication")
        return {}

    monkeypatch.setattr(worker_routes, "dispatch_agent_turn", fake_dispatch_agent_turn)
    monkeypatch.setattr(worker_routes, "run_tool_loop_acceptance_gate", fake_gate)
    monkeypatch.setattr(worker_routes, "_push_worker_log", lambda *a, **k: None)
    monkeypatch.setattr(worker_routes, "prepare_task_output_layout", lambda *a, **k: None)
    monkeypatch.setattr(worker_routes, "finalize_task_report", lambda *a, **k: None)
    monkeypatch.setattr(worker_routes, "update_task_output_manifest", lambda *a, **k: None)
    monkeypatch.setattr(worker_routes, "publish_task_output_attempt", fake_publish)
    monkeypatch.setattr(worker_routes, "_project_execution_action_to_plan", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_routes,
        "_project_terminal_execution_action",
        lambda **k: k["execution_session"],
    )
    monkeypatch.setattr(worker_routes, "_append_worker_chat_message", lambda *a, **k: None)

    response, code = worker_routes._dispatch_confirmed_tool_loop_action(
        current_folder=str(tmp_path),
        session_id=session_id,
        action_id=action_id,
        confirmed_session=confirmed,
        worker_record=types.SimpleNamespace(id=7, worker_name="Robin"),
        worker_name="Robin",
    )
    assert code == 200, response
    assert "on_event" in captured, "dispatch_agent_turn was not invoked"

    captured["on_event"](
        "done",
        {
            "reply": "Final answer: A) 100",
            "success": True,
            "tool_trace": [{"call_id": "c1", "tool": "run_shell", "status": "completed"}],
            "job_id": "job_test",
            "termination_reason": "completed",
        },
    )
    final_action = sessions.get_execution_action(str(tmp_path), session_id, action_id)
    return final_action, gate_calls, captured


def test_tool_loop_terminal_transition_runs_gate_and_records_acceptance_check(
    monkeypatch, tmp_path
):
    final_action, gate_calls, captured = _run_tool_loop_to_terminal(
        monkeypatch,
        tmp_path,
        {"status": "passed", "detail": "Answer matches option A."},
    )

    assert len(gate_calls) == 1
    assert captured["event_order"] == ["acceptance"]
    assert gate_calls[0]["source_request"] == SOURCE_REQUEST
    assert gate_calls[0]["final_answer"] == "Final answer: A) 100"
    assert gate_calls[0]["project_path"] == str(tmp_path)
    assert final_action["status"] == "completed"
    assert final_action["acceptance_check"] == {
        "status": "passed",
        "detail": "Answer matches option A.",
    }


@pytest.mark.parametrize("gate_status", ["passed", "repaired", "failed", "error", "skipped"])
def test_legacy_staged_replacement_is_published_only_after_passing_acceptance(
    monkeypatch, tmp_path, gate_status
):
    final_action, _, captured = _run_tool_loop_to_terminal(
        monkeypatch, tmp_path, {"status": gate_status, "detail": "checked"}, staged=True
    )
    passed = gate_status in {"passed", "repaired"}
    assert captured["event_order"] == (["acceptance", "publication"] if passed else ["acceptance"])
    assert final_action["status"] == ("completed" if passed else "needs_attention")


def test_tool_loop_with_original_request_requires_pass_even_without_legacy_strict(
    monkeypatch, tmp_path
):
    monkeypatch.delenv(ACCEPTANCE_GATE_STRICT_ENV, raising=False)
    final_action, gate_calls, captured = _run_tool_loop_to_terminal(
        monkeypatch,
        tmp_path,
        {"status": "failed", "detail": "Answer is not a listed option."},
    )

    assert len(gate_calls) == 1
    assert captured["event_order"] == ["acceptance"]
    assert final_action["status"] == "needs_attention"
    assert final_action["acceptance_check"]["status"] == "failed"


def test_tool_loop_strict_mode_demotes_failed_to_needs_attention(monkeypatch, tmp_path):
    monkeypatch.setenv(ACCEPTANCE_GATE_STRICT_ENV, "1")
    final_action, gate_calls, _ = _run_tool_loop_to_terminal(
        monkeypatch,
        tmp_path,
        {"status": "failed", "detail": "Answer is not a listed option."},
    )

    assert len(gate_calls) == 1
    assert final_action["status"] == "needs_attention"
    assert final_action["acceptance_check"] == {
        "status": "failed",
        "detail": "Answer is not a listed option.",
    }
    assert "Strict mode" in str(final_action.get("summary") or "")


@pytest.mark.parametrize("gate_status", ["error", "skipped", "passed", "repaired"])
def test_tool_loop_source_requires_a_pass_not_a_provider_error(monkeypatch, tmp_path, gate_status):
    monkeypatch.setenv(ACCEPTANCE_GATE_STRICT_ENV, "1")
    project = tmp_path / gate_status
    project.mkdir()
    final_action, _, _ = _run_tool_loop_to_terminal(
        monkeypatch,
        project,
        {"status": gate_status, "detail": "detail"},
    )

    assert final_action["status"] == (
        "completed" if gate_status in {"passed", "repaired"} else "needs_attention"
    )


def _run_sync_terminal(monkeypatch, tmp_path, acceptance_check):
    """Drive run_worker_task_async's terminal block with a canned sync result."""
    updates: list[dict] = []

    def fake_update(folder, session_id, action_id, **kwargs):
        updates.append({"session_id": session_id, "action_id": action_id, **kwargs})
        return {"session_id": session_id, "actions": []}

    monkeypatch.setattr(worker_routes, "update_execution_action_status", fake_update)
    monkeypatch.setattr(worker_routes, "_project_execution_action_to_plan", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_routes,
        "_project_terminal_execution_action",
        lambda **k: k["execution_session"],
    )
    monkeypatch.setattr(
        worker_routes, "build_execution_session_summary", lambda *a, **k: {"session_id": "sess"}
    )
    monkeypatch.setattr(worker_routes, "_execution_action_from_session_payload", lambda *a, **k: {})
    monkeypatch.setattr(worker_routes, "_push_worker_log", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_routes, "_start_worker_task_preflight_watchdog", lambda *a, **k: None
    )
    monkeypatch.setattr(
        worker_routes, "_prepare_runtime_dependencies_before_task", lambda *a, **k: None
    )
    result_payload = {
        "status": "success",
        "output_files": ["outputs/T001/answer.txt"],
        "result_digest": {
            "goal_status": "met",
            "direct_answer": "A) 100",
            "evidence": [
                {
                    "claim": "answer exists",
                    "source": "outputs/T001/answer.txt",
                    "selector": "artifact",
                }
            ],
        },
    }
    if acceptance_check is not None:
        result_payload["acceptance_check"] = dict(acceptance_check)
    monkeypatch.setattr(worker_routes, "run_worker_task_sync", lambda *a, **k: dict(result_payload))

    worker_routes.run_worker_task_async(
        {
            "_dispatch_task_id": "disp_1",
            "task_id": "T001",
            "current_folder": str(tmp_path),
            "execution_session_id": "sess",
            "_session_action_id": "act_1",
            "worker_type": "python",
            "worker_id": 7,
            "instruction": "Count the cells.",
            "output_dir": "outputs/T001",
        }
    )
    terminal = [
        item for item in updates if item.get("status") in {"completed", "needs_attention", "failed"}
    ]
    assert terminal, updates
    return terminal[-1]


def test_sync_path_strict_mode_demotes_failed_to_needs_attention(monkeypatch, tmp_path):
    monkeypatch.setenv(ACCEPTANCE_GATE_STRICT_ENV, "1")
    terminal = _run_sync_terminal(
        monkeypatch, tmp_path, {"status": "failed", "detail": "Not a listed option."}
    )

    assert terminal["status"] == "needs_attention"
    assert terminal["acceptance_check"]["status"] == "failed"
    assert "Strict mode" in terminal["summary"]
    assert "Not a listed option." in terminal["summary"]
    assert terminal["output_files"] == ["outputs/T001/answer.txt"]


def test_sync_path_strict_off_keeps_failed_gate_completed(monkeypatch, tmp_path):
    monkeypatch.delenv(ACCEPTANCE_GATE_STRICT_ENV, raising=False)
    terminal = _run_sync_terminal(
        monkeypatch, tmp_path, {"status": "failed", "detail": "Not a listed option."}
    )

    assert terminal["status"] == "completed"
    assert terminal["acceptance_check"]["status"] == "failed"
    assert "Strict mode" not in str(terminal.get("summary") or "")


@pytest.mark.parametrize("gate_status", ["error", "skipped", "passed", "repaired"])
def test_sync_path_strict_mode_never_demotes_non_failed(monkeypatch, tmp_path, gate_status):
    monkeypatch.setenv(ACCEPTANCE_GATE_STRICT_ENV, "1")
    terminal = _run_sync_terminal(
        monkeypatch, tmp_path, {"status": gate_status, "detail": "detail"}
    )

    assert terminal["status"] == "completed"


def test_sync_path_without_acceptance_check_is_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv(ACCEPTANCE_GATE_STRICT_ENV, "1")
    terminal = _run_sync_terminal(monkeypatch, tmp_path, None)

    assert terminal["status"] == "completed"
    assert terminal.get("acceptance_check") is None


@pytest.mark.parametrize(
    "gate_status,strict,expected",
    [
        ("failed", True, "needs_attention"),
        ("failed", False, "completed"),
        ("error", True, "completed"),
        ("skipped", True, "completed"),
        ("passed", True, "completed"),
        ("repaired", True, "completed"),
        (None, True, "completed"),
    ],
)
def test_strict_demotion_decision_matrix(monkeypatch, gate_status, strict, expected):
    if strict:
        monkeypatch.setenv(ACCEPTANCE_GATE_STRICT_ENV, "1")
    else:
        monkeypatch.delenv(ACCEPTANCE_GATE_STRICT_ENV, raising=False)
    check = {"status": gate_status, "detail": "d"} if gate_status else None

    status, summary = worker_routes._apply_strict_acceptance_demotion(
        action_status="completed", technical_summary="Done.", acceptance_check=check
    )
    assert status == expected
    if expected == "completed":
        assert summary == "Done."
    else:
        assert "Strict mode" in summary

    # A failed/needs_attention action never changes, regardless of the gate.
    assert worker_routes._apply_strict_acceptance_demotion(
        action_status="failed", technical_summary="x", acceptance_check=check
    ) == ("failed", "x")
    assert acceptance_gate_blocks_completion(check) is (gate_status == "failed" and strict)
