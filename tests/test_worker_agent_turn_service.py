from __future__ import annotations

from types import SimpleNamespace

from backend.services.biolab.worker import worker_agent_turn_service as service


class _ImmediateThread:
    def __init__(self, target, **_kwargs):
        self._target = target

    def start(self):
        self._target()


def test_pause_flag_published_after_durable_request_and_ack_at_boundary(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)
    from pathlib import Path
    controls = []
    def run(**kwargs):
        job = next((tmp_path / "instance/biolab_registry/workers/42/agent_turns").glob("*.json")).stem
        assert service.request_turn_pause(42, job, "p1")
        assert service.read_turn_status(42, job)["pause_state"] == "pausing"
        assert kwargs["should_pause"]() is True
        assert service.read_turn_status(42, job)["pause_state"] == "paused"
        assert service.read_turn_status(42, job)["acknowledged_pause_token"] == "p1"
        assert service.request_turn_resume(42, job)
        assert kwargs["should_pause"]() is False
        assert not Path(service._pauseflag_path(42, job)).exists()
        return {"success": True, "reply": "done", "tool_trace": []}
    monkeypatch.setattr(service, "run_worker_agent_turn", run)
    job = service.dispatch_agent_turn(worker_id=42, worker=None, user_message="test",
        on_control_event=lambda *args: controls.append(args))
    result = service.read_turn_status(42, job)
    assert result["status"] == "done" and result["loop_exited_at"]


def test_failure_retains_durable_tool_trace_and_effects(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)
    events = []
    def run(**kwargs):
        call = {"call_id": "one", "tool": "run_shell", "sequence": 1,
                "environment_changed": True, "status": "completed", "exit_code": 0, "result": "installed"}
        kwargs["on_tool_event"]("completed", call)
        snapshots = list((tmp_path / "instance/biolab_registry/workers/42/agent_turns").glob("*.json"))
        record = service.read_turn_status(42, snapshots[0].stem)
        assert record["status"] == "running"
        assert record["gateway"]["execution_run_id"] == "run1"
        assert len(record["tool_trace"]) == 1
        raise RuntimeError("connection lost")
    monkeypatch.setattr(service, "run_worker_agent_turn", run)
    job_id = service.dispatch_agent_turn(worker_id=42, worker=None, user_message="inspect",
        project_path=str(tmp_path), gateway_context={"execution_run_id": "run1"},
        on_event=lambda status, record: events.append(record))
    record = service.read_turn_status(42, job_id)
    assert record["status"] == "error"
    assert record["tool_trace"][0]["result"] == "installed"
    assert record["environment_changed"] is True
    assert events[0]["steps"] == 1


def test_terminal_model_error_is_forwarded(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(service, "run_worker_agent_turn", lambda **kw: {
        "success": False, "reply": "Task incomplete", "error": "Response ended prematurely",
        "termination_reason": "model_request_failed", "tool_trace": [{"call_id": "one"}],
    })
    job_id = service.dispatch_agent_turn(worker_id=42, worker=None, user_message="inspect")
    result = service.read_turn_status(42, job_id)
    assert result["error"] == "Response ended prematurely"
    assert result["termination_reason"] == "model_request_failed"
    assert len(result["tool_trace"]) == 1


def test_agent_dispatch_observes_only_successful_skill_reads(monkeypatch, tmp_path):
    from backend.services.specialist import skill_catalog_service
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)
    observed = []
    monkeypatch.setattr(skill_catalog_service, "observe_skill_read", lambda receipt, **kw: observed.append((receipt, kw)))
    receipt = {"skill_id": "writing", "content_sha256": "a" * 64, "location": "/workspace/skills/writing/SKILL.md"}
    def run(**kwargs):
        kwargs["on_tool_event"]("started", {"call_id": "read1", "skill_read": receipt})
        kwargs["on_tool_event"]("failed", {"call_id": "read1", "exit_code": 1, "skill_read": receipt})
        kwargs["on_tool_event"]("completed", {"call_id": "read2", "exit_code": 0, "skill_read": receipt})
        return {"success": True, "reply": "Read", "tool_trace": []}
    monkeypatch.setattr(service, "run_worker_agent_turn", run)
    service.dispatch_agent_turn(worker_id=42, worker=SimpleNamespace(id=42), user_message="Read guide",
        specialist_instance_id="spi_abcdef1234567890", work_dir=str(tmp_path), project_path=str(tmp_path),
        mode="project-execution", gateway_context={"execution_action_id": "act_write", "execution_run_id": "run1"})
    assert len(observed) == 1
    assert observed[0][1]["call_id"] == "read2"
    assert observed[0][1]["context"]["execution_run_id"] == "run1"


def test_dispatch_agent_turn_persists_gateway_specialist_identity(
    monkeypatch, tmp_path
):
    captured = {}
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)

    def _fake_run_worker_agent_turn(**kwargs):
        captured.update(kwargs)
        return {
            "success": True,
            "reply": "installed",
            "engine": "agent_loop:test",
            "tool_trace": [],
            "context_status": {},
        }

    monkeypatch.setattr(service, "run_worker_agent_turn", _fake_run_worker_agent_turn)
    gateway = {
        "message_id": "msg_package_1",
        "envelope": {"project_path": str(tmp_path)},
    }

    job_id = service.dispatch_agent_turn(
        worker_id=42,
        worker=SimpleNamespace(id=42),
        user_message="install scanpy",
        roster_entry_id="slot-package",
        specialist_instance_id="spi_abcdef1234567890",
        work_dir=str(tmp_path),
        project_path=str(tmp_path),
        gateway_context=gateway,
    )

    record = service.read_turn_status(42, job_id)
    assert captured["specialist_instance_id"] == "spi_abcdef1234567890"
    assert record["status"] == "done"
    assert record["specialist_instance_id"] == "spi_abcdef1234567890"
    assert record["gateway"] == gateway
    assert record["environment_change_status"] == "none"
    assert record["environment_changed"] is False


def test_stop_targets_specialist_container_from_turn_record(monkeypatch):
    requested = {}

    class _Container:
        def exec_run(self, **kwargs):
            requested["exec"] = kwargs

    class _Containers:
        def get(self, name):
            requested["name"] = name
            return _Container()

    client = SimpleNamespace(containers=_Containers())
    monkeypatch.setattr(service.ContainerManager, "_get_client", lambda: client)

    stopped = service._kill_turn_in_container(
        42,
        "job-1",
        turn_record={"specialist_instance_id": "spi_abcdef1234567890"},
    )

    assert stopped is True
    assert requested["name"] == "specialist_spi_abcdef1234567890"
    assert requested["exec"]["cmd"][0:2] == ["bash", "-lc"]


def test_dispatch_agent_turn_persists_environment_effect(monkeypatch, tmp_path):
    events = []
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(
        service,
        "run_worker_agent_turn",
        lambda **_kwargs: {
            "success": True,
            "reply": "scanpy installed",
            "engine": "agent_loop:test",
            "tool_trace": [{"tool": "run_shell", "environment_changed": True}],
            "environment_change_status": "changed",
            "environment_changed": True,
            "environment_changes": [{"tool": "run_shell", "summary": "Install scanpy."}],
            "workspace_changed": False,
            "context_status": {},
        },
    )

    job_id = service.dispatch_agent_turn(
        worker_id=7,
        worker=SimpleNamespace(id=7),
        user_message="install scanpy",
        work_dir=str(tmp_path),
        on_event=lambda status, record: events.append((status, record)),
    )

    record = service.read_turn_status(7, job_id)
    assert record["environment_change_status"] == "changed"
    assert record["environment_changed"] is True
    assert record["environment_changes"][0]["summary"] == "Install scanpy."
    assert events[0][1]["environment_changed"] is True


def test_project_package_tool_call_marks_environment_before_turn_finishes(
    monkeypatch, tmp_path
):
    from backend.services.specialist.specialist_system_service import specialist_system

    marked = []
    forwarded = []
    monkeypatch.setattr(service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(service.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(
        specialist_system,
        "mark_project_environment_modified",
        lambda **kwargs: marked.append(kwargs) or {"modified": True},
    )

    def _fake_run(**kwargs):
        kwargs["on_tool_event"](
            "completed",
            {
                "call_id": "call_install_1",
                "tool": "run_shell",
                "decision_summary": "Install scanpy.",
                "environment_changed": True,
            },
        )
        assert len(marked) == 1
        return {
            "success": True,
            "reply": "installed",
            "tool_trace": [],
            "environment_change_status": "changed",
            "environment_changed": True,
            "environment_changes": [
                {"tool": "run_shell", "summary": "Install scanpy."}
            ],
            "workspace_changed": False,
            "context_status": {},
        }

    monkeypatch.setattr(service, "run_worker_agent_turn", _fake_run)
    service.dispatch_agent_turn(
        worker_id=7,
        worker=SimpleNamespace(id=7),
        user_message="install scanpy",
        specialist_instance_id="spi_abcdef1234567890",
        mode="project",
        work_dir=str(tmp_path),
        project_path=str(tmp_path),
        on_tool_event=lambda phase, call: forwarded.append((phase, call)),
    )

    assert len(marked) == 1
    assert marked[0]["instance_id"] == "spi_abcdef1234567890"
    assert marked[0]["changes"][0]["summary"] == "Install scanpy."
    assert forwarded[0][0] == "completed"
