"""Feature tests: completion acceptance gate with single repair iteration."""

from __future__ import annotations

import json

import pytest

from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.biolab.worker.acceptance_gate_service import (
    ACCEPTANCE_GATE_ENV,
    run_acceptance_gate,
)

SOURCE_REQUEST = "The answer must be one of: A) 100 B) 200"


def _gate(tmp_path, request_agent_turn, **overrides):
    kwargs = {
        "source_request": SOURCE_REQUEST,
        "instruction": "Count the cells.",
        "project_path": str(tmp_path),
        "output_dir": "outputs/act_1",
        "output_files": ["outputs/act_1/answer.txt"],
        "final_answer": "I counted 137 cells.",
        "request_agent_turn": request_agent_turn,
    }
    kwargs.update(overrides)
    return run_acceptance_gate(**kwargs)


def test_gate_passes_when_check_verdict_is_pass(tmp_path):
    turns = []

    def agent(prompt):
        turns.append(prompt)
        return json.dumps({"verdict": "pass", "detail": "Answer matches option A."})

    result = _gate(tmp_path, agent)

    assert result["status"] == "passed"
    assert result["detail"] == "Answer matches option A."
    assert len(turns) == 1
    assert SOURCE_REQUEST in turns[0]
    assert "ORIGINAL REQUEST" in turns[0]


def test_gate_repairs_once_then_rechecks(tmp_path):
    output_dir = tmp_path / "outputs" / "act_1"
    output_dir.mkdir(parents=True)
    (output_dir / "answer.txt").write_text("137", encoding="utf-8")
    turns = []

    def agent(prompt):
        turns.append(prompt)
        if len(turns) == 1:
            return json.dumps(
                {
                    "verdict": "fixable",
                    "detail": "Raw count instead of a listed option.",
                    "repair_instruction": "Rewrite answer.txt with the closest option.",
                }
            )
        if len(turns) == 2:
            return json.dumps(
                {"files": [{"path": "outputs/act_1/answer.txt", "content": "A) 100"}]}
            )
        return json.dumps({"verdict": "pass", "detail": "Answer is now option A."})

    result = _gate(tmp_path, agent)

    assert result["status"] == "repaired"
    assert len(turns) == 3
    assert (output_dir / "answer.txt").read_text(encoding="utf-8") == "A) 100"
    # The check prompt included the pre-repair file preview.
    assert "137" in turns[0]
    assert '"preview": "A) 100"' in turns[2]
    assert "completion summary predates the repair" in turns[2]


@pytest.mark.parametrize("files", [None, {}, [], [{"path": "x", "content": "x"}] * 6])
def test_invalid_repair_list_is_terminal_before_any_write(tmp_path, files):
    turns = []

    def agent(prompt):
        turns.append(prompt)
        if len(turns) == 1:
            return json.dumps({"verdict": "fixable", "repair_instruction": "Repair answer format"})
        return json.dumps({"files": files})

    result = _gate(tmp_path, agent, apply_repair_files=lambda _: pytest.fail("No writer on invalid proposal"))

    assert result["status"] == "error"
    assert result["detail"].startswith("acceptance_repair_invalid_files:")
    assert len(turns) == 2  # No repair/recheck/retry loop on malformed output.


@pytest.mark.parametrize("item", [None, {"path": "x"}, {"path": 1, "content": "x"},
                                  {"path": "x", "content": "x" * 200001}])
def test_all_repair_items_validated_before_writing_first_file(tmp_path, item):
    replies = iter([
        {"verdict": "fixable", "repair_instruction": "Repair format"},
        {"files": [{"path": "outputs/act_1/answer.txt", "content": "A"}, item]},
    ])
    result = _gate(tmp_path, lambda _: json.dumps(next(replies)),
                   apply_repair_files=lambda _: pytest.fail("No partial write"))
    assert result["status"] == "error"
    assert result["detail"].startswith("acceptance_repair_invalid_file:")


def test_duplicate_repair_targets_are_rejected_before_writing(tmp_path):
    replies = iter([
        {"verdict": "fixable", "repair_instruction": "Repair format"},
        {"files": [{"path": "outputs/act_1/answer.txt", "content": "A"},
                   {"path": "outputs\\act_1\\answer.txt", "content": "B"}]},
    ])
    result = _gate(tmp_path, lambda _: json.dumps(next(replies)),
                   apply_repair_files=lambda _: pytest.fail("No ambiguous write"))
    assert result["status"] == "error"
    assert result["detail"].startswith("acceptance_repair_duplicate_path:")


def test_recheck_prioritizes_new_repair_target_beyond_preview_limit(tmp_path):
    output_dir = tmp_path / "outputs" / "act_1"
    output_dir.mkdir(parents=True)
    paths = []
    for i in range(8):
        name = f"outputs/act_1/table{i}.csv"
        (tmp_path / name).write_text("value\n137\n", encoding="utf-8")
        paths.append(name)
    turns = []

    def agent(prompt):
        turns.append(prompt)
        if len(turns) == 1:
            return json.dumps({"verdict": "fixable", "repair_instruction": "Add requested answer file"})
        if len(turns) == 2:
            return json.dumps({"files": [{"path": "outputs/act_1/answer.txt", "content": "A"}]})
        payload = prompt.split("Deliverables (existence flags and text previews):\n")[1].split("\n\nCheck:")[0]
        snapshot = json.loads(payload)
        assert snapshot["files"][0]["path"] == "outputs/act_1/answer.txt"
        assert snapshot["files"][0]["preview"] == "A"
        return json.dumps({"verdict": "pass"})

    assert _gate(tmp_path, agent, output_files=paths)["status"] == "repaired"
    assert len(turns) == 3


def test_snapshot_budget_stays_valid_json_and_marks_truncation(tmp_path):
    from backend.services.biolab.worker.acceptance_gate_service import _deliverable_snapshot, _snapshot_json

    root = tmp_path / "outputs"
    root.mkdir()
    paths = []
    for i in range(9):
        path = root / f"large{i}.txt"
        path.write_text('"\\\n' * 3000, encoding="utf-8")
        paths.append(f"outputs/large{i}.txt")
    rows = _deliverable_snapshot(str(tmp_path), paths + paths)
    assert len(rows) == len(paths)
    assert rows[0]["preview_truncated"] is True
    encoded = _snapshot_json(rows)
    assert len(encoded) <= 20000
    snapshot = json.loads(encoded)
    assert snapshot["files"][0]["preview_truncated"] is True
    assert len(snapshot["files"]) + snapshot["omitted_files"] == len(rows)


def test_gate_distinguishes_answer_artifact_from_display_summary(tmp_path):
    turns = []

    def agent(prompt):
        turns.append(prompt)
        assert "Apply a file/field-specific format requirement to that file/field" in prompt
        assert "not to the execution summary, report prose or platform-appended limitations" in prompt
        assert "Unwrapped completion summary" in prompt
        assert "Final answer given to the user" not in prompt
        return '{"verdict":"pass"}'

    assert _gate(tmp_path, agent, final_answer="0.7446808510638298")["status"] == "passed"
    assert len(turns) == 1


def test_gate_repair_outside_output_dir_is_rejected(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "raw.csv").write_text("precious", encoding="utf-8")
    replies = iter(
        [
            json.dumps(
                {
                    "verdict": "fixable",
                    "detail": "Needs fix.",
                    "repair_instruction": "Overwrite the raw data.",
                }
            ),
            json.dumps({"files": [{"path": "data/raw.csv", "content": "clobbered"}]}),
        ]
    )

    result = _gate(tmp_path, lambda _prompt: next(replies))

    assert result["status"] == "failed"
    assert (tmp_path / "data" / "raw.csv").read_text(encoding="utf-8") == "precious"


def test_gate_fails_when_recheck_still_reports_violation(tmp_path):
    replies = iter(
        [
            json.dumps(
                {
                    "verdict": "fixable",
                    "detail": "Wrong format.",
                    "repair_instruction": "Rewrite the answer file.",
                }
            ),
            json.dumps({"files": [{"path": "outputs/act_1/answer.txt", "content": "C"}]}),
            json.dumps({"verdict": "fail", "detail": "Still not a listed option."}),
        ]
    )

    result = _gate(tmp_path, lambda _prompt: next(replies))

    assert result["status"] == "failed"
    assert result["detail"] == "Still not a listed option."


def test_gate_fails_closed_verdict_without_second_iteration(tmp_path):
    turns = []

    def agent(prompt):
        turns.append(prompt)
        return json.dumps({"verdict": "fail", "detail": "Required output file is missing."})

    result = _gate(tmp_path, agent)

    assert result["status"] == "failed"
    assert len(turns) == 1


def test_gate_is_fail_open_on_model_error(tmp_path):
    def agent(_prompt):
        raise RuntimeError("provider unavailable")

    result = _gate(tmp_path, agent)

    assert result["status"] == "error"
    assert "provider unavailable" in result["detail"]


def test_gate_is_fail_open_on_malformed_reply(tmp_path):
    result = _gate(tmp_path, lambda _prompt: "not json at all")

    assert result["status"] == "error"


def test_gate_skips_without_source_request(tmp_path):
    result = _gate(
        tmp_path,
        lambda _prompt: pytest.fail("No model turn expected"),
        source_request="",
    )

    assert result["status"] == "skipped"


def test_gate_skips_when_disabled_by_env(tmp_path, monkeypatch):
    monkeypatch.setenv(ACCEPTANCE_GATE_ENV, "0")

    result = _gate(tmp_path, lambda _prompt: pytest.fail("No model turn expected"))

    assert result["status"] == "skipped"
    assert ACCEPTANCE_GATE_ENV in result["detail"]


def test_update_execution_action_status_records_acceptance_check(tmp_path):
    proposed = sessions.propose_execution_action(
        str(tmp_path),
        worker_id=42,
        worker_type="Python",
        specialist_instance_id="spi_gate",
        action={
            "execution_mode": "tool_loop",
            "title": "Count cells",
            "instruction": "Count the cells.",
            "specialist_plan": ["Count."],
            "code_provenance": {"mode": "self_written", "references": []},
            "inputs": [],
            "expected_outputs": ["tables/result.csv"],
            "completion_criteria": ["Result exists."],
            "source_request": SOURCE_REQUEST,
        },
    )
    action = proposed["current_action"]

    updated = sessions.update_execution_action_status(
        str(tmp_path),
        proposed["session_id"],
        action["action_id"],
        status="completed",
        result_digest={"goal_status": "met"},
        acceptance_check={"status": "repaired", "detail": "Rewrote answer to option A."},
    )

    stored = next(
        item
        for item in updated["actions"]
        if item["action_id"] == action["action_id"]
    )
    assert stored["acceptance_check"] == {
        "status": "repaired",
        "detail": "Rewrote answer to option A.",
    }


def test_finalize_success_runs_gate_and_is_fail_open(monkeypatch, tmp_path):
    """run_worker_task_sync wiring: gate result lands on the result, errors never block."""
    import types

    from backend.services.biolab.worker import worker_execution_service as service

    output_dir = tmp_path / "outputs" / "T001"
    output_dir.mkdir(parents=True)
    worker = types.SimpleNamespace(
        id=239,
        worker_name="Robin",
        worker_type="python_biolab_base",
        docker_image_id="",
    )
    container = types.SimpleNamespace(id="container", status="running")
    response = {
        "thought": "Write the answer.",
        "action_type": "execute_batch",
        "title": "Write answer",
        "install": [],
        "code": "",
        "output_files": [],
        "batch_steps": [
            {
                "title": "Write answer",
                "goal": "Write the answer file.",
                "code": "write_answer()",
                "output_files": ["outputs/T001/answer.txt"],
            },
            {
                "title": "Write report",
                "goal": "Write the report file.",
                "code": "write_report()",
                "output_files": ["outputs/T001/report.md"],
            },
        ],
        "final_summary": "Answer written.",
    }

    def fake_prepare(_data):
        return {
            "task_id": "task_1",
            "instruction": "Count the cells.",
            "source_request": SOURCE_REQUEST,
            "worker_type": "python_biolab_base",
            "selected_roster_entry_id": None,
            "inputs": [],
            "expected_outputs": ["answer.txt"],
            "current_folder": str(tmp_path),
            "stream_folder": str(tmp_path),
            "plan_project_path": str(tmp_path),
            "missing_inputs": [],
            "output_dir": "outputs/T001",
            "container_output_dir": "/workspace/project_data/outputs/T001",
            "node_logs_dir": str(tmp_path / ".biolab" / "runtime"),
            "node_logs_rel_dir": ".biolab/runtime",
            "node_logs_container_dir": "/workspace/project_data/.biolab/runtime",
            "worker_record": worker,
            "container": container,
            "client": object(),
            "base_prompt": "full prompt",
            "incremental_base_prompt": "compact task contract",
            "worker_provider_type": "openai_codex_oauth",
            "worker_provider_base_url": "",
            "persona_prompt": "Python worker",
            "memory_context_info": {},
            "worker_reference_skill_records": [],
            "execution_mode": "manual",
            "run_id": None,
            "execution_session_mode": "session",
            "execution_session_language": "python",
            "execution_session": {"session_id": "session-1"},
            "execution_session_summary": {"session_id": "session-1", "status": "idle"},
            "execution_session_loaded_objects": [],
            "execution_session_settings": {"auto_checkpoint_enabled": False},
            "execution_runtime_mode": "persistent_kernel",
            "execution_kernel_backend": "jupyter_ipykernel_bridge",
        }, None

    def fake_execute(_project, _session_id, *, container, step_index, title, goal, code):
        del container, step_index, title, goal
        filename = "answer.txt" if "answer" in code else "report.md"
        (output_dir / filename).write_text("137", encoding="utf-8")
        return {
            "status": "success",
            "stdout": "wrote answer.txt",
            "stderr": "",
            "loaded_objects": [],
            "objects": [],
            "display_outputs": [],
            "events": [],
        }

    met_digest = {
        "schema_version": 1,
        "result_id": "res_test",
        "action_id": "task_1",
        "review_status": "reviewed",
        "direct_answer": "137 cells.",
        "key_observations": ["answer.txt written"],
        "evidence": [{"claim": "answer exists", "source": "outputs/T001/answer.txt", "selector": "artifact"}],
        "limitations": [],
        "goal_status": "met",
        "next_step": "",
        "artifacts": ["outputs/T001/answer.txt"],
        "reviewed_at": 1,
    }
    gate_calls = []

    def fake_gate(**kwargs):
        gate_calls.append(kwargs)
        if fake_gate.raise_error:
            raise RuntimeError("gate infrastructure down")
        return {"status": "passed", "detail": "Matches the original request."}

    monkeypatch.setattr(
        service,
        "get_biolab_memory_settings",
        lambda: {"global_policy": {"enable_memory_system": False}},
    )
    monkeypatch.setattr(service, "get_execution_session_kernel_state", lambda *_a, **_k: {})
    monkeypatch.setattr(service, "update_execution_session_kernel_state", lambda *_a, **_k: {})
    monkeypatch.setattr(service, "ensure_python_execution_server", lambda *_a, **_k: {})
    monkeypatch.setattr(service, "_probe_incremental_runtime_state", lambda **_k: {})
    monkeypatch.setattr(
        service,
        "_create_worker_incremental_completion",
        lambda *_a, **_k: json.dumps(response),
    )
    monkeypatch.setattr(
        service,
        "_refresh_worker_container_if_stale",
        lambda **_k: (container, False),
    )
    monkeypatch.setattr(service, "execute_python_session_step", fake_execute)
    monkeypatch.setattr(
        service,
        "_replay_execution_session_step_events",
        lambda **_k: {"session_id": "session-1", "status": "idle"},
    )
    monkeypatch.setattr(
        service,
        "build_execution_session_summary",
        lambda *_a, **_k: {"session_id": "session-1", "status": "idle"},
    )
    monkeypatch.setattr(service, "_publish_plan_status", lambda **_k: None)
    monkeypatch.setattr(service, "record_task_finding_summary", lambda **_k: None)
    monkeypatch.setattr(service, "record_worker_skill_run", lambda **_k: None)
    monkeypatch.setattr(service, "review_execution_result", lambda **_k: dict(met_digest))
    monkeypatch.setattr(service, "_run_completion_acceptance_gate", fake_gate)

    def run():
        return service.run_worker_task_sync(
            {"task_id": "task_1"},
            prepare_worker_context_fn=fake_prepare,
            append_chat_history=lambda *_a, **_k: None,
            container_manager=object(),
            worker_memory=types.SimpleNamespace(memorize=lambda *_a, **_k: None),
            worker_system_prompt="stable worker system prompt",
            project_base_dir=str(tmp_path),
        )

    fake_gate.raise_error = False
    result = run()
    assert result["status"] == "success", result
    assert result["acceptance_check"] == {
        "status": "passed",
        "detail": "Matches the original request.",
    }
    assert gate_calls and gate_calls[0]["ctx"]["source_request"] == SOURCE_REQUEST

    fake_gate.raise_error = True
    failed_open = run()
    assert failed_open["status"] == "success"
    assert failed_open["acceptance_check"]["status"] == "error"
    assert "gate infrastructure down" in failed_open["acceptance_check"]["detail"]
