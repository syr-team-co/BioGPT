from __future__ import annotations

import json


def test_server_alive_rejects_zombie_process(monkeypatch):
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    calls = []

    def fake_exec(_container, command):
        calls.append(command)
        return 1, ""

    monkeypatch.setattr(kernel.ContainerManager, "exec_command", fake_exec)

    assert kernel._is_server_alive(object(), 96074) is False
    assert "/proc/96074/stat" in calls[0]
    assert '!= "Z"' in calls[0]


def test_server_alive_accepts_non_zombie_process(monkeypatch):
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    monkeypatch.setattr(kernel.ContainerManager, "exec_command", lambda _container, _command: (0, ""))

    assert kernel._is_server_alive(object(), 1234) is True


def test_kill_server_snapshots_and_stops_full_descendant_tree(monkeypatch):
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    calls = []

    def fake_exec(_container, command):
        calls.append(command)
        return 0, ""

    monkeypatch.setattr(kernel.ContainerManager, "exec_command", fake_exec)

    assert kernel._kill_server(object(), 580254) is True
    assert "/proc/$1/task/$1/children" in calls[0]
    assert "_DESCENDANTS=$(_collect_descendants 580254)" in calls[0]
    assert 'kill -TERM "$child"' in calls[0]
    assert 'kill -KILL "$child"' in calls[0]
    assert "kill -TERM 580254" in calls[0]


def test_atomic_write_falls_back_when_replace_is_temporarily_locked(tmp_path, monkeypatch):
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    target = tmp_path / "heartbeat.json"
    target.write_text("old", encoding="utf-8")
    monkeypatch.setattr(kernel.os, "replace", lambda _src, _dst: (_ for _ in ()).throw(PermissionError("locked")))
    monkeypatch.setattr(kernel.time, "sleep", lambda _seconds: None)

    kernel._write_text_atomic(str(target), "new")

    assert target.read_text(encoding="utf-8") == "new"
    assert list(tmp_path.glob("heartbeat.json.*.tmp")) == []


def test_generated_bridges_tolerate_heartbeat_file_locks():
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    for source in (kernel._build_legacy_server_script(), kernel._build_jupyter_bridge_server_script()):
        assert "for attempt in range(5)" in source
        assert "Heartbeats are advisory" in source or "locked heartbeat file" in source


def test_generated_python_bridges_execute_runtime_prelude_before_confirmed_code():
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    legacy = kernel._build_legacy_server_script()
    jupyter = kernel._build_jupyter_bridge_server_script()

    assert 'runtime_prelude = str(payload.get("runtime_prelude") or "")' in legacy
    assert legacy.index("exec(compiled_prelude") < legacy.index("exec(compiled, globals_ns")
    assert 'runtime_prelude = str(payload.get("runtime_prelude") or "")' in jupyter
    assert jupyter.index("prelude_result = _execute_cell(") < jupyter.index(
        "exec_result = _execute_cell("
    )


def test_r_session_step_transports_runtime_prelude_without_mutating_confirmed_code(
    monkeypatch,
    tmp_path,
):
    from backend.services.biolab.worker import worker_execution_kernel_service as kernel

    requests_dir = tmp_path / "requests"
    responses_dir = tmp_path / "responses"
    requests_dir.mkdir()
    responses_dir.mkdir()
    captured = {}

    def fake_write(path, payload):
        path_obj = kernel.Path(path)
        path_obj.parent.mkdir(parents=True, exist_ok=True)
        path_obj.write_text(json.dumps(payload), encoding="utf-8")
        if path_obj.parent == requests_dir:
            captured.update(payload)
            response_path = responses_dir / f"{payload['request_id']}.json"
            response_path.write_text(
                json.dumps({"status": "success", "stdout": "ok"}),
                encoding="utf-8",
            )

    monkeypatch.setattr(kernel, "_requests_dir", lambda *_args: str(requests_dir))
    monkeypatch.setattr(kernel, "_responses_dir", lambda *_args: str(responses_dir))
    monkeypatch.setattr(
        kernel,
        "ensure_r_execution_server",
        lambda *_args, **_kwargs: {"reused": True, "kernel_name": "ir"},
    )
    monkeypatch.setattr(kernel, "_write_json_atomic", fake_write)

    confirmed_code = "write.csv(data.frame(value=1), file.path(out_dir, 'report.csv'))"
    runtime_prelude = "out_dir <- '/workspace/project_data/outputs/act_r'"
    result = kernel.execute_r_session_step(
        str(tmp_path),
        "session-r",
        container=object(),
        step_index=1,
        title="Write report",
        goal="Create the confirmed report",
        code=confirmed_code,
        task_id="act_r",
        output_dir="/workspace/project_data/outputs/act_r",
        log_dir="/workspace/project_data/outputs/act_r/logs",
        runtime_prelude=runtime_prelude,
    )

    assert result["status"] == "success"
    assert captured["code"] == confirmed_code
    assert captured["runtime_prelude"] == runtime_prelude
    assert captured["output_dir"] == "/workspace/project_data/outputs/act_r"
    assert captured["log_dir"] == "/workspace/project_data/outputs/act_r/logs"
