from __future__ import annotations

from pathlib import Path


def test_parse_worker_plan_json_accepts_markdown_fence_and_fills_install_version():
    from backend.services.biolab.worker.worker_execution_service import _parse_worker_plan_json

    plan = _parse_worker_plan_json(
        """```json
{
  "thought": "Inspect RDS",
  "install": [{"name": "Seurat", "language": "R"}],
  "code_filename": "inspect.R",
  "code": "print('ok')",
  "output_files": ["outputs/inspect/report.md"]
}
```"""
    )

    assert plan["thought"] == "Inspect RDS"
    assert plan["install"] == [{"name": "Seurat", "language": "R", "version": None}]
    assert plan["code_filename"] == "inspect.R"
    assert plan["output_files"] == ["outputs/inspect/report.md"]


def test_parse_worker_plan_json_extracts_object_from_surrounding_text():
    from backend.services.biolab.worker.worker_execution_service import _parse_worker_plan_json

    plan = _parse_worker_plan_json(
        'Here is the plan: {"thought":"x","install":[],"code_filename":"a.py","code":"print(1)","output_files":[]} done.'
    )

    assert plan["thought"] == "x"
    assert plan["install"] == []


def test_parse_worker_plan_json_accepts_missing_install_field():
    from backend.services.biolab.worker.worker_execution_service import _parse_worker_plan_json

    plan = _parse_worker_plan_json(
        '{"thought":"reuse runtime","code_filename":"inspect.R","code":"print(1)","output_files":[]}'
    )

    assert plan["thought"] == "reuse runtime"
    assert plan["install"] == []


def test_r_package_check_resolves_conda_rscript_before_declaring_missing():
    from backend.services.biolab.worker.worker_execution_service import (
        _is_package_already_installed,
    )

    calls = []

    class FakeContainerManager:
        @staticmethod
        def exec_command(_container, command):
            calls.append(command)
            return 0, "ok"

    assert _is_package_already_installed(
        container_manager=FakeContainerManager,
        container=object(),
        package_name="Seurat",
        language="R",
    ) is True

    assert calls
    command = calls[0]
    assert "/opt/conda/bin/Rscript" in command
    assert "requireNamespace('Seurat'" in command
    assert "R -q -e" not in command


def test_incremental_prompt_supports_r_small_cells():
    from backend.services.biolab.worker.worker_execution_service import (
        _build_incremental_worker_prompt,
    )

    prompt = _build_incremental_worker_prompt("r")

    assert "incremental R analysis session" in prompt
    assert "execute_batch" in prompt
    assert "2-3 deterministic" in prompt
    assert "decision boundary" in prompt
    assert "Generate R code only" in prompt
    assert "single analysis_session.ipynb" in prompt
    assert "do not create step scripts" in prompt


def test_incremental_batch_normalization_caps_at_three_and_rewrites_workspace_paths(tmp_path):
    from backend.services.biolab.worker.worker_execution_service import (
        _normalize_incremental_batch_steps,
    )

    rows = _normalize_incremental_batch_steps(
        [
            {
                "title": f"Cell {index}",
                "goal": "deterministic",
                "code": f"x{index} <- read.csv('/workspace/project_data/input.csv')",
                "output_files": [f"outputs/T001/{index}.csv"],
            }
            for index in range(1, 5)
        ],
        current_folder=str(tmp_path),
    )

    assert len(rows) == 3
    assert rows[0]["title"] == "Cell 1"
    assert "/workspace/project_data/input.csv" in rows[0]["code"]
    assert rows[-1]["output_files"] == ["outputs/T001/3.csv"]


def test_expected_output_contract_requires_all_named_files():
    from backend.services.biolab.worker.worker_execution_service import (
        _expected_output_contract_satisfied,
    )

    expected = ["Write qc_summary.csv", "Save report.md"]
    assert _expected_output_contract_satisfied(
        expected,
        ["outputs/T001/qc_summary.csv", "outputs/T001/report.md"],
    )
    assert not _expected_output_contract_satisfied(
        expected,
        ["outputs/T001/qc_summary.csv"],
    )
    assert not _expected_output_contract_satisfied(
        ["Produce a useful report"],
        ["outputs/T001/report.md"],
    )


def test_incremental_conversation_keeps_two_cached_prefix_messages():
    from backend.services.biolab.worker.worker_execution_service import (
        _trim_incremental_conversation,
    )

    messages = [
        {"role": "system", "content": "stable worker rules"},
        {"role": "user", "content": "stable task contract"},
        *[
            {"role": "assistant" if index % 2 else "user", "content": f"turn {index}"}
            for index in range(10)
        ],
    ]

    trimmed = _trim_incremental_conversation(messages, keep_tail_messages=4)

    assert trimmed[:2] == messages[:2]
    assert trimmed[2]["content"].startswith("[Conversation Summary]")
    assert trimmed[-4:] == messages[-4:]


def test_incremental_completion_uses_stable_prompt_cache_key():
    from backend.services.biolab.worker.worker_execution_service import (
        _create_worker_incremental_completion,
    )

    calls = []

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            calls.append(kwargs)
            return {"ok": True}

    class FakeClient:
        class Chat:
            completions = FakeCompletions()

        chat = Chat()

    result = _create_worker_incremental_completion(
        FakeClient(),
        model="gpt-test",
        messages=[{"role": "user", "content": "task"}],
        stream=True,
        prompt_cache_key="biolab-worker-stable",
        enable_prompt_cache=True,
    )

    assert result == {"ok": True}
    assert calls[0]["extra_body"] == {
        "prompt_cache_key": "biolab-worker-stable"
    }


def test_incremental_batch_executes_two_cells_in_one_model_turn(
    monkeypatch,
    tmp_path,
):
    import json
    from types import SimpleNamespace

    from backend.services.biolab.worker import worker_execution_service as service

    output_dir = tmp_path / "outputs" / "T001"
    output_dir.mkdir(parents=True)
    worker = SimpleNamespace(
        id=239,
        worker_name="Robin",
        worker_type="python_biolab_base",
        docker_image_id="",
    )
    container = SimpleNamespace(id="container", status="running")
    response = {
        "thought": "Generate two deterministic reports.",
        "action_type": "execute_batch",
        "title": "Write reports",
        "install": [],
        "code": "",
        "output_files": [],
        "batch_steps": [
            {
                "title": "Write first report",
                "goal": "Create the first expected table.",
                "code": "write_first_report()",
                "output_files": ["outputs/T001/first.csv"],
            },
            {
                "title": "Write second report",
                "goal": "Create the second expected table.",
                "code": "write_second_report()",
                "output_files": ["outputs/T001/second.csv"],
            },
        ],
        "final_summary": "Both expected reports were created and validated.",
    }
    model_calls = []
    executed_cells = []

    def fake_prepare(_data):
        return {
            "task_id": "task_1",
            "instruction": "Create first.csv and second.csv.",
            "worker_type": "python_biolab_base",
            "selected_roster_entry_id": None,
            "inputs": [],
            "expected_outputs": ["first.csv", "second.csv"],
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

    def fake_completion(*_args, **kwargs):
        model_calls.append(kwargs)
        return json.dumps(response)

    def fake_execute(
        _project,
        _session_id,
        *,
        container,
        step_index,
        title,
        goal,
        code,
    ):
        del container, title, goal
        executed_cells.append((step_index, code))
        filename = "first.csv" if "first" in code else "second.csv"
        (output_dir / filename).write_text("value\n1\n", encoding="utf-8")
        return {
            "status": "success",
            "stdout": f"wrote {filename}",
            "stderr": "",
            "loaded_objects": [],
            "objects": [],
            "display_outputs": [],
            "events": [],
        }

    monkeypatch.setattr(
        service,
        "get_biolab_memory_settings",
        lambda: {"global_policy": {"enable_memory_system": False}},
    )
    monkeypatch.setattr(service, "get_execution_session_kernel_state", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "update_execution_session_kernel_state", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "ensure_python_execution_server", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "_probe_incremental_runtime_state", lambda **_kwargs: {})
    monkeypatch.setattr(service, "_create_worker_incremental_completion", fake_completion)
    monkeypatch.setattr(
        service,
        "_refresh_worker_container_if_stale",
        lambda **_kwargs: (container, False),
    )
    monkeypatch.setattr(service, "execute_python_session_step", fake_execute)
    monkeypatch.setattr(
        service,
        "_replay_execution_session_step_events",
        lambda **_kwargs: {"session_id": "session-1", "status": "idle"},
    )
    monkeypatch.setattr(
        service,
        "build_execution_session_summary",
        lambda *_args, **_kwargs: {"session_id": "session-1", "status": "idle"},
    )
    monkeypatch.setattr(service, "_publish_plan_status", lambda **_kwargs: None)
    monkeypatch.setattr(service, "record_task_finding_summary", lambda **_kwargs: None)
    monkeypatch.setattr(service, "record_worker_skill_run", lambda **_kwargs: None)

    result = service.run_worker_task_sync(
        {"task_id": "task_1"},
        prepare_worker_context_fn=fake_prepare,
        append_chat_history=lambda *_args, **_kwargs: None,
        container_manager=object(),
        worker_memory=SimpleNamespace(memorize=lambda *_args, **_kwargs: None),
        worker_system_prompt="stable worker system prompt",
        project_base_dir=str(tmp_path),
    )

    assert result["status"] == "success"
    assert result["model_turns"] == 1
    assert result["notebook_cells"] == 2
    assert len(model_calls) == 1
    assert executed_cells == [
        (1, "write_first_report()"),
        (2, "write_second_report()"),
    ]
    assert {
        "outputs/T001/first.csv",
        "outputs/T001/second.csv",
        "outputs/T001/analysis_session.ipynb",
    }.issubset(set(result["output_files"]))


def test_confirmed_notebook_executes_exact_cells_without_regenerating_plan(
    monkeypatch,
    tmp_path,
):
    from types import SimpleNamespace

    from backend.services.biolab.worker import worker_execution_service as service
    from backend.services.biolab.worker.worker_execution_session_service import (
        confirm_execution_action,
        get_confirmed_execution_action_authorization,
        get_execution_session,
        propose_execution_action,
    )

    worker = SimpleNamespace(
        id=239,
        worker_name="Robin",
        worker_type="python_biolab_base",
        docker_image_id="",
    )
    container = SimpleNamespace(id="container", status="running")
    executed_cells = []
    runtime_preludes = []
    runtime_namespace = {}
    confirmed_cell_codes = [
        "from pathlib import Path\nPath(out_dir, 'first.csv').write_text('value\\n1\\n', encoding='utf-8')",
        "from pathlib import Path\nPath(out_dir, 'second.csv').write_text('value\\n1\\n', encoding='utf-8')",
    ]
    proposed = propose_execution_action(
        str(tmp_path),
        worker_id=239,
        worker_type="python_biolab_base",
        specialist_instance_id="spi_confirmed",
        action={
            "title": "Execute confirmed cells",
            "instruction": "Execute the two confirmed notebook cells.",
            "specialist_plan": [
                "Create the first confirmed output.",
                "Create the second confirmed output.",
            ],
            "code_provenance": {"mode": "self_written", "references": []},
            "staged_notebook": {
                "version": 1,
                "cells": [
                    {
                        "cell_id": "cell_001",
                        "title": "Write first report",
                        "purpose": "Create the first confirmed output.",
                        "language": "python",
                        "code": confirmed_cell_codes[0],
                        "expected_outputs": [
                            "first.csv"
                        ],
                    },
                    {
                        "cell_id": "cell_002",
                        "title": "Write second report",
                        "purpose": "Create the second confirmed output.",
                        "language": "python",
                        "code": confirmed_cell_codes[1],
                        "expected_outputs": [
                            "second.csv"
                        ],
                    },
                ],
            },
        },
    )
    action = proposed["current_action"]
    confirmed = confirm_execution_action(
        str(tmp_path),
        proposed["session_id"],
        action["action_id"],
        expected_action_version=action["version"],
        expected_notebook_hash=action["notebook_hash"],
    )
    authorization = get_confirmed_execution_action_authorization(confirmed)
    assert authorization is not None
    session_id = proposed["session_id"]
    action_id = action["action_id"]
    confirmed_notebook_hash = action["notebook_hash"]
    relative_bundle_dir = action["output_dir"]
    container_bundle_dir = f"/workspace/project_data/{relative_bundle_dir}"
    output_dir = tmp_path / Path(relative_bundle_dir)
    output_dir.mkdir(parents=True)

    def fake_prepare(_data):
        return {
            "task_id": action_id,
            "instruction": "Execute the two confirmed notebook cells.",
            "worker_type": "python_biolab_base",
            "selected_roster_entry_id": None,
            "inputs": [],
            "expected_outputs": ["first.csv", "second.csv"],
            "completion_criteria": ["Both CSV files exist."],
            "current_folder": str(tmp_path),
            "stream_folder": str(tmp_path),
            "plan_project_path": str(tmp_path),
            "missing_inputs": [],
            "output_dir": "outputs/stale_planning_root",
            "container_output_dir": "/workspace/project_data/outputs/stale_planning_root",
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
            "execution_session": {"session_id": session_id},
            "execution_session_summary": {
                "session_id": session_id,
                "status": "idle",
            },
            "execution_session_loaded_objects": [],
            "execution_session_settings": {"auto_checkpoint_enabled": False},
            "execution_runtime_mode": "persistent_kernel",
            "execution_kernel_backend": "jupyter_ipykernel_bridge",
        }, None

    def fail_if_model_generates_plan(*_args, **_kwargs):
        raise AssertionError("A confirmed notebook must not be regenerated by the model")

    def fake_execute(
        _project,
        _session_id,
        *,
        container,
        step_index,
        title,
        goal,
        code,
        runtime_prelude,
    ):
        del container, title, goal
        executed_cells.append((step_index, code))
        runtime_preludes.append(runtime_prelude)
        host_runtime_prelude = runtime_prelude.replace(
            container_bundle_dir,
            output_dir.as_posix(),
        )
        exec(host_runtime_prelude, runtime_namespace, runtime_namespace)
        exec(compile(code, f"<confirmed_cell_{step_index}>", "exec"), runtime_namespace, runtime_namespace)
        filename = "first.csv" if step_index == 1 else "second.csv"
        return {
            "status": "success",
            "stdout": f"wrote {filename}",
            "stderr": "",
            "loaded_objects": [],
            "objects": [],
            "display_outputs": [],
            "events": [],
        }

    monkeypatch.setattr(
        service,
        "get_biolab_memory_settings",
        lambda: {"global_policy": {"enable_memory_system": False}},
    )
    monkeypatch.setattr(service, "get_execution_session_kernel_state", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "update_execution_session_kernel_state", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "ensure_python_execution_server", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "_create_worker_completion", fail_if_model_generates_plan)
    monkeypatch.setattr(service, "_create_worker_incremental_completion", fail_if_model_generates_plan)
    monkeypatch.setattr(
        service,
        "_refresh_worker_container_if_stale",
        lambda **_kwargs: (container, False),
    )
    monkeypatch.setattr(service, "execute_python_session_step", fake_execute)
    monkeypatch.setattr(
        service,
        "_replay_execution_session_step_events",
        lambda **_kwargs: {"session_id": session_id, "status": "idle"},
    )
    monkeypatch.setattr(
        service,
        "build_execution_session_summary",
        lambda *_args, **_kwargs: {"session_id": session_id, "status": "idle"},
    )
    monkeypatch.setattr(service, "_publish_plan_status", lambda **_kwargs: None)
    monkeypatch.setattr(service, "record_task_finding_summary", lambda **_kwargs: None)
    monkeypatch.setattr(service, "record_worker_skill_run", lambda **_kwargs: None)
    monkeypatch.setattr(
        service,
        "review_execution_result",
        lambda **_kwargs: {
            "result_id": "review_confirmed",
            "goal_status": "met",
            "direct_answer": "Both confirmed cells ran and produced their CSV files.",
            "key_observations": ["The frozen notebook completed without code changes."],
            "evidence": [],
            "limitations": [],
            "next_step": "Review the CSV files.",
            "artifacts": [
                f"{relative_bundle_dir}/first.csv",
                f"{relative_bundle_dir}/second.csv",
            ],
        },
    )

    tampered_transport_steps = [
        {
            "cell_id": "cell_001",
            "title": "Write first report",
            "goal": "Create the first confirmed output.",
            "code": "raise RuntimeError('transport payload must be ignored')",
            "outputs": ["first.csv"],
        },
        {
            "cell_id": "cell_002",
            "title": "Write second report",
            "goal": "Create the second confirmed output.",
            "code": "raise RuntimeError('transport payload must be ignored')",
            "outputs": ["second.csv"],
        },
    ]
    result = service.run_worker_task_sync(
        {
            "task_id": action_id,
            "current_folder": str(tmp_path),
            "execution_session_id": session_id,
            "_session_action_id": action_id,
            "staged_notebook_hash": action["notebook_hash"],
            "planned_steps": tampered_transport_steps,
            "_confirmed_execution_action": authorization,
        },
        prepare_worker_context_fn=fake_prepare,
        append_chat_history=lambda *_args, **_kwargs: None,
        container_manager=object(),
        worker_memory=SimpleNamespace(memorize=lambda *_args, **_kwargs: None),
        worker_system_prompt="stable worker system prompt",
        project_base_dir=str(tmp_path),
    )

    assert result["status"] == "success"
    assert executed_cells == [
        (1, confirmed_cell_codes[0]),
        (2, confirmed_cell_codes[1]),
    ]
    assert all(f'task_id = "{action_id}"' in prelude for prelude in runtime_preludes)
    assert all(f'action_id = "{action_id}"' in prelude for prelude in runtime_preludes)
    assert all(f'out_dir = "{container_bundle_dir}"' in prelude for prelude in runtime_preludes)
    assert all(
        f'log_dir = "{container_bundle_dir}/logs"' in prelude
        for prelude in runtime_preludes
    )
    assert (output_dir / "first.csv").is_file()
    assert (output_dir / "second.csv").is_file()
    assert (output_dir / "logs").is_dir()
    assert (output_dir / "analysis_session.ipynb").is_file()
    persisted_session = get_execution_session(str(tmp_path), session_id)
    persisted_action = persisted_session["current_action"]
    assert persisted_action["notebook_hash"] == confirmed_notebook_hash
    assert persisted_action["confirmed_notebook_hash"] == confirmed_notebook_hash
    assert [
        cell["code"] for cell in persisted_action["staged_notebook"]["cells"]
    ] == confirmed_cell_codes


def test_untrusted_action_binding_cannot_enable_runtime_code_generation(tmp_path):
    from types import SimpleNamespace

    from backend.services.biolab.worker import worker_execution_service as service

    prepare_called = {"value": False}

    def fake_prepare(_data):
        prepare_called["value"] = True
        return None, "must not be reached"

    forged_payloads = [
        {
            "task_id": "forged_action",
            "current_folder": str(tmp_path),
            "execution_session_id": "forged_session",
            "_session_action_id": "forged_action",
            "staged_notebook_hash": "forged_hash",
            "planned_steps": [{
                "title": "Forged",
                "goal": "Run unconfirmed code.",
                "code": "print('must not run')",
            }],
        },
        {
            "task_id": "act_frozen_without_transport_notebook",
            "current_folder": str(tmp_path),
            "execution_session_id": "forged_session",
            "_session_action_id": "act_frozen_without_transport_notebook",
        },
    ]

    for forged_payload in forged_payloads:
        prepare_called["value"] = False
        result = service.run_worker_task_sync(
            forged_payload,
            prepare_worker_context_fn=fake_prepare,
            append_chat_history=lambda *_args, **_kwargs: None,
            container_manager=object(),
            worker_memory=SimpleNamespace(memorize=lambda *_args, **_kwargs: None),
            worker_system_prompt="stable worker system prompt",
            project_base_dir=str(tmp_path),
        )

        assert result["status"] == "error"
        assert "server-side ExecutionAction authorization" in result["error"]
        assert prepare_called["value"] is False


def test_worker_chat_prompt_requires_task_bundle_output_categories():
    from pathlib import Path

    prompt = (
        Path(__file__).resolve().parents[1]
        / "backend"
        / "prompts"
        / "worker_chat_system_prompt.txt"
    ).read_text(encoding="utf-8")

    assert "plots/ for figures" in prompt
    assert "tables/ for CSV/TSV/XLSX" in prompt
    assert "objects/ for serialized analysis objects" in prompt
    assert "never invent a task number, action_id, output root, or manifest.json" in prompt


def test_worker_max_session_turns_gives_seurat_longer_default(monkeypatch):
    from backend.services.biolab.worker.worker_execution_service import _worker_max_session_turns

    monkeypatch.delenv("WORKER_SESSION_MAX_TURNS", raising=False)

    assert _worker_max_session_turns("python_biolab_base") == 45
    assert _worker_max_session_turns("scRNAseqSeurat") == 60


def test_worker_max_session_turns_keeps_hard_cap(monkeypatch):
    from backend.services.biolab.worker.worker_execution_service import _worker_max_session_turns

    monkeypatch.setenv("WORKER_SESSION_MAX_TURNS", "120")

    assert _worker_max_session_turns("scRNAseqSeurat") == 60


def test_can_finalize_after_incremental_turn_limit_requires_successful_outputs():
    from backend.services.biolab.worker.worker_execution_service import (
        _can_finalize_after_incremental_turn_limit,
    )

    assert _can_finalize_after_incremental_turn_limit(
        previous_error=None,
        output_files=["outputs/de/report.csv"],
        turn_records=[{"status": "success"}],
    )
    assert not _can_finalize_after_incremental_turn_limit(
        previous_error="Step failed",
        output_files=["outputs/de/report.csv"],
        turn_records=[{"status": "success"}],
    )
    assert not _can_finalize_after_incremental_turn_limit(
        previous_error=None,
        output_files=[],
        turn_records=[{"status": "success"}],
    )
    assert not _can_finalize_after_incremental_turn_limit(
        previous_error=None,
        output_files=["outputs/de/report.csv"],
        turn_records=[{"status": "error"}],
    )


def test_r_incremental_step_uses_rscript_and_workspace_state(tmp_path):
    from backend.services.biolab.worker.worker_execution_service import (
        _build_frozen_cell_runtime_prelude,
        _execute_r_incremental_session_step,
    )

    calls = []
    runtime_r_sources = []

    class FakeContainerManager:
        @staticmethod
        def exec_command(_container, command):
            calls.append(command)
            runtime_r_sources.extend(
                path.read_text(encoding="utf-8")
                for path in tmp_path.rglob("*.R")
            )
            if " -e " in command:
                return 0, "obj\nmeta"
            return 0, "ran ok"

    confirmed_code = "write.csv(data.frame(value=1), file.path(out_dir, 'report.csv'))"
    bundle_dir = "/workspace/project_data/outputs/act_r_fallback"
    runtime_prelude = _build_frozen_cell_runtime_prelude(
        language="r",
        task_id="act_r_fallback",
        action_id="act_r_fallback",
        output_dir=bundle_dir,
        log_dir=f"{bundle_dir}/logs",
    )
    result = _execute_r_incremental_session_step(
        container_manager=FakeContainerManager,
        container=object(),
        project_folder=str(tmp_path),
        session_id="session-r",
        step_index=1,
        title="Inspect Seurat",
        goal="inspect object",
        code=confirmed_code,
        runtime_prelude=runtime_prelude,
    )

    assert result["status"] == "success"
    assert result["loaded_objects"] == ["obj", "meta"]
    assert calls
    assert "/opt/conda/bin/Rscript" in calls[0]
    wrapper_text = next(text for text in runtime_r_sources if "_run_r_cell" not in text and "source(.biolab_script_path" in text)
    assert "load(.biolab_state_path" in wrapper_text
    assert "save.image(file = .biolab_state_path)" in wrapper_text
    assert "source(.biolab_script_path" in wrapper_text
    assert 'task_id <- "act_r_fallback"' in wrapper_text
    assert 'action_id <- "act_r_fallback"' in wrapper_text
    assert f'out_dir <- "{bundle_dir}"' in wrapper_text
    assert f'log_dir <- "{bundle_dir}/logs"' in wrapper_text
    assert wrapper_text.index("action_id <-") < wrapper_text.index("source(.biolab_script_path")
    assert confirmed_code in runtime_r_sources
    assert runtime_prelude not in confirmed_code
    assert ".biolab/sessions/execution/session-r" in calls[0]
    assert not list(tmp_path.rglob("*.R"))
    assert not (tmp_path / "logs").exists()


def test_incremental_r_prompt_distinguishes_persistent_kernel_from_snapshot():
    from backend.services.biolab.worker import worker_execution_service

    persistent = worker_execution_service._build_incremental_worker_prompt("r", "persistent_kernel")
    fallback = worker_execution_service._build_incremental_worker_prompt("r", "rscript_snapshot")

    assert "persistent R IRkernel" in persistent
    assert "project_root, out_dir, log_dir" in persistent
    assert "reset by the controller before every cell" in persistent
    assert "Rscript snapshot fallback" in fallback


def test_r_kernel_fallback_only_for_startup_failures():
    from backend.services.biolab.worker.worker_execution_service import (
        _is_persistent_execution_timeout,
        _is_r_kernel_startup_failure,
    )

    assert _is_r_kernel_startup_failure(RuntimeError("R IRkernel is unavailable in the worker container"))
    assert _is_r_kernel_startup_failure(RuntimeError("Failed to start persistent execution server: boom"))
    assert _is_r_kernel_startup_failure(RuntimeError("Persistent R IRkernel server stopped unexpectedly"))

    assert not _is_r_kernel_startup_failure(NameError("name 'container_output_dir' is not defined"))
    timeout = TimeoutError("Timed out waiting for persistent R execution step: req_123")
    assert not _is_r_kernel_startup_failure(timeout)
    assert _is_persistent_execution_timeout(timeout)


def test_refresh_worker_container_rebinds_after_docker_object_disappears():
    from types import SimpleNamespace

    from backend.services.biolab.worker.worker_execution_service import (
        _refresh_worker_container_if_stale,
    )

    class MissingContainer:
        def reload(self):
            raise RuntimeError("No such container")

    replacement = SimpleNamespace(id="new-container", status="running")
    calls = []

    class FakeContainerManager:
        @classmethod
        def start_worker_container(cls, **kwargs):
            calls.append(kwargs)
            return replacement

        @classmethod
        def last_worker_start_error(cls):
            return ""

    worker = SimpleNamespace(id=239, docker_image_id="worker:v1")
    container, replaced = _refresh_worker_container_if_stale(
        container_manager=FakeContainerManager,
        container=MissingContainer(),
        worker_record=worker,
        current_folder="/app/files/project",
    )

    assert container is replacement
    assert replaced is True
    assert calls == [
        {
            "worker_db_id": 239,
            "host_work_dir": "/app/files/project",
            "custom_image_id": "worker:v1",
        }
    ]


def test_refresh_specialist_container_preserves_instance_identity():
    from types import SimpleNamespace

    from backend.services.biolab.worker.worker_execution_service import (
        _refresh_worker_container_if_stale,
    )

    class MissingContainer:
        def reload(self):
            raise RuntimeError("No such container")

    replacement = SimpleNamespace(id="new-specialist-container", status="running")
    calls = []

    class FakeContainerManager:
        @classmethod
        def start_specialist_container(cls, **kwargs):
            calls.append(kwargs)
            return replacement

        @classmethod
        def last_worker_start_error(cls):
            return ""

    worker = SimpleNamespace(id=239, docker_image_id="worker:v1")
    instance = SimpleNamespace(
        instance_id="spi_0123456789abcdef",
        workspace_path="/project/.biolab/specialists/instances/spi_0123456789abcdef/workspace",
        environment_version_id="worker:v1",
    )
    container, replaced = _refresh_worker_container_if_stale(
        container_manager=FakeContainerManager,
        container=MissingContainer(),
        worker_record=worker,
        current_folder="/app/files/project",
        specialist_instance=instance,
    )

    assert container is replacement
    assert replaced is True
    assert calls == [
        {
            "instance_id": "spi_0123456789abcdef",
            "legacy_worker_id": 239,
            "host_work_dir": "/app/files/project",
            "workspace_host_dir": "/project/.biolab/specialists/instances/spi_0123456789abcdef/workspace",
            "custom_image_id": "worker:v1",
        }
    ]


def test_session_notebook_uses_r_irkernel_metadata():
    from backend.services.biolab.worker.worker_execution_service import _build_session_notebook

    notebook = _build_session_notebook(
        task_id="task_r",
        worker_type="scRNAseqSeurat",
        turn_records=[
            {
                "title": "Check Inputs",
                "code": "print('ok')",
                "stdout": "[1] \"ok\"",
                "status": "success",
                "output_files": ["outputs/task_r/report.csv"],
            }
        ],
        language="r",
        runtime_mode="persistent_kernel",
        kernel_backend="jupyter_irkernel_bridge",
        output_files=["outputs/task_r/report.csv"],
    )

    assert notebook["metadata"]["kernelspec"]["name"] == "ir"
    assert notebook["metadata"]["kernelspec"]["language"] == "R"
    assert notebook["metadata"]["biolab"]["runtime_mode"] == "persistent_kernel"
    assert "IRkernel persistent" in "".join(notebook["cells"][0]["source"])
    assert any("outputs/task_r/report.csv" in "".join(cell["source"]) for cell in notebook["cells"])


def test_write_session_notebook_always_uses_single_atomic_output_artifact(tmp_path):
    from backend.services.biolab.worker.worker_execution_service import (
        _load_session_notebook_turn_records,
        _write_session_notebook,
    )

    logs_dir = tmp_path / "logs" / "node_task"
    logs_dir.mkdir(parents=True)

    nb_rel = _write_session_notebook(
        current_folder=str(tmp_path),
        node_logs_dir=str(logs_dir),
        rel_out_dir="outputs/task_r",
        task_id="task_r",
        worker_type="scRNAseqSeurat",
        turn_records=[{"title": "Cell", "code": "x <- 1", "stdout": "", "status": "success"}],
        language="r",
        runtime_mode="persistent_kernel",
        kernel_backend="jupyter_irkernel_bridge",
        output_files=[
            "outputs/task_r/report.csv",
            "outputs/task_r/analysis_session.ipynb",
        ],
        final_artifact=False,
    )

    assert nb_rel == "outputs/task_r/analysis_session.ipynb"
    notebook_path = tmp_path / "outputs" / "task_r" / "analysis_session.ipynb"
    assert notebook_path.exists()
    notebook_text = notebook_path.read_text(encoding="utf-8")
    assert "outputs/task_r/report.csv" in notebook_text
    assert notebook_text.count("outputs/task_r/analysis_session.ipynb") == 0
    assert not list(logs_dir.glob("*.ipynb"))
    assert not list((tmp_path / "outputs" / "task_r").glob("*.tmp"))
    assert _load_session_notebook_turn_records(
        current_folder=str(tmp_path),
        rel_out_dir="outputs/task_r",
        task_id="task_r",
    ) == [
        {
            "title": "Cell",
            "code": "x <- 1",
            "stdout": "",
            "stderr": "",
            "error": "",
            "traceback": "",
            "status": "success",
            "output_files": [],
            "display_outputs": [],
        }
    ]


def test_task_result_is_hidden_workspace_state_not_visible_log(tmp_path):
    from backend.services.biolab.worker.worker_execution_service import _write_task_result

    _write_task_result(
        current_folder=str(tmp_path),
        task_id="task_r",
        payload={
            "task_id": "task_r",
            "status": "success",
            "output_files": ["outputs/task_r/report.csv"],
        },
    )

    hidden_result = tmp_path / ".biolab" / "tasks" / "task_r" / "latest_result.json"
    assert hidden_result.exists()
    assert '"status": "success"' in hidden_result.read_text(encoding="utf-8")
    assert not (tmp_path / "logs").exists()


def test_confirmed_action_language_overrides_seurat_legacy_inference():
    from backend.services.biolab.worker import worker_execution_service as service

    assert service._resolve_execution_session_language(
        {"_verified_execution_session_language": "python"},
        worker_type="scRNAseqSeurat",
        persona_prompt="Use Seurat for downstream analysis.",
        instruction="Inspect files with Python.",
    ) == "python"
    assert service._resolve_execution_session_language(
        {"_verified_execution_session_language": "r"},
        worker_type="Generalist",
        persona_prompt="",
        instruction="Run the confirmed R notebook.",
    ) == "r"
