from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.services.runtime.domain import RuntimeVersionConflictError
from backend.services.runtime.project_runtime_store import ProjectRuntimeStore
from backend.services.runtime.runtime_engine import RuntimeEngine
from backend.services.session.project_session_store import ProjectSessionStore
from backend.services.session.session_engine import SessionEngine


class FakeObserver:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, **kwargs):
        self.events.append(kwargs)
        return SimpleNamespace(event_id=f"obs-{len(self.events)}")


class FakeRuntimeBackend:
    def __init__(self) -> None:
        self.start_calls = 0
        self.stop_calls = 0
        self.fail_start = False
        self.native_status = "running"
        self.instance = SimpleNamespace(
            instance_id="spi_runtime_test",
            profile_id="sp_runtime_test",
            legacy_worker_id=229,
            specialist_name="Runtime Tester",
            to_dict=lambda: {"instance_id": "spi_runtime_test"},
        )

    def get_instance(self, *, project_path: str, instance_id: str):
        assert project_path
        assert instance_id == self.instance.instance_id
        return self.instance

    def start(self, *, project_path: str, instance_id: str):
        self.start_calls += 1
        if self.fail_start:
            raise RuntimeError("Docker refused start")
        handle = SimpleNamespace(id=f"container-{self.start_calls}")
        return {
            "specialist": self.instance,
            "native_handle": handle,
            "snapshot": {
                "container_id": handle.id,
                "container_name": f"biolab-specialist-{instance_id}",
                "native_status": "running",
            },
        }

    def stop(self, runtime: dict):
        self.stop_calls += 1
        return {"runtime_id": runtime["runtime_id"]}

    def native_handle(self, runtime: dict):
        container_id = (runtime.get("resource") or {}).get("container_id")
        return SimpleNamespace(id=container_id) if container_id else None

    def probe(self, runtime: dict):
        return {
            "native_status": self.native_status,
            "health": {
                "status": "healthy" if self.native_status == "running" else "missing",
                "available": self.native_status == "running",
                "native_status": self.native_status,
            },
            "snapshot": {
                **dict(runtime.get("resource") or {}),
                "native_status": self.native_status,
            },
        }


def _engine(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    backend = FakeRuntimeBackend()
    observer = FakeObserver()
    sessions = SessionEngine(store=ProjectSessionStore())
    engine = RuntimeEngine(
        backend=backend,
        store=ProjectRuntimeStore(),
        sessions=sessions,
        observer=observer,
    )
    return project, engine, backend, observer, sessions


def test_start_is_idempotent_and_attaches_durable_session(tmp_path):
    project, engine, backend, observer, sessions = _engine(tmp_path)

    launch = engine.start_specialist(
        project_path=str(project),
        instance_id=backend.instance.instance_id,
        actor_id="tester",
    )
    reused = engine.start_specialist(
        project_path=str(project),
        instance_id=backend.instance.instance_id,
        actor_id="tester",
    )

    assert launch.runtime["status"] == "running"
    assert launch.runtime["runtime_version"] == 3
    assert launch.runtime["generation"] == 1
    assert launch.runtime["session_sync_status"] == "attached"
    assert launch.session["runtime_handle"]["runtime_id"] == launch.runtime["runtime_id"]
    assert launch.session["runtime_generation"] == 1
    assert reused.reused is True
    assert reused.runtime["runtime_id"] == launch.runtime["runtime_id"]
    assert reused.runtime["runtime_version"] == launch.runtime["runtime_version"] + 1
    assert reused.runtime["last_activity_reason"] == "Specialist Runtime reused"
    assert backend.start_calls == 1
    assert len(engine.store.events(str(project), launch.runtime["runtime_id"])) == 4
    assert [row["event_type"] for row in observer.events] == [
        "runtime.starting",
        "runtime.running",
        "runtime.session_attached",
        "runtime.activity",
    ]
    assert sessions.get(str(project), launch.session["session_id"]) == launch.session


def test_stop_detaches_session_and_restart_uses_new_generation(tmp_path):
    project, engine, backend, _observer, sessions = _engine(tmp_path)
    first = engine.start_specialist(
        project_path=str(project), instance_id=backend.instance.instance_id
    )

    stopped = engine.stop_runtime(
        project_path=str(project),
        runtime_id=first.runtime["runtime_id"],
        expected_version=first.runtime["runtime_version"],
        reason="test stop",
    )
    detached = stopped["session"]

    assert stopped["runtime"]["status"] == "stopped"
    assert stopped["runtime"]["runtime_version"] == 6
    assert stopped["runtime"]["session_sync_status"] == "detached"
    assert detached["status"] == "suspended"
    assert detached["runtime_handle"] is None
    assert backend.stop_calls == 1

    second = engine.start_specialist(
        project_path=str(project), instance_id=backend.instance.instance_id
    )

    assert second.runtime["runtime_id"] != first.runtime["runtime_id"]
    assert second.runtime["generation"] == 2
    assert second.session["session_id"] == first.session["session_id"]
    assert second.session["runtime_generation"] == 2
    assert second.session["status"] == "active"
    assert second.session["runtime_handle"]["runtime_id"] == second.runtime["runtime_id"]
    assert sessions.get(str(project), second.session["session_id"]) == second.session


def test_start_failure_is_recorded_and_suspends_session(tmp_path):
    project, engine, backend, _observer, _sessions = _engine(tmp_path)
    backend.fail_start = True

    with pytest.raises(RuntimeError, match="Docker refused start"):
        engine.start_specialist(
            project_path=str(project), instance_id=backend.instance.instance_id
        )

    runtime = engine.list(str(project))[0]
    session = engine.sessions.get(str(project), runtime["session_id"])
    assert runtime["status"] == "failed"
    assert runtime["runtime_version"] == 2
    assert runtime["last_error"] == "Docker refused start"
    assert session["status"] == "suspended"
    assert session["runtime_handle"] is None


def test_probe_missing_resource_orphans_runtime_and_detaches_session(tmp_path):
    project, engine, backend, _observer, _sessions = _engine(tmp_path)
    launch = engine.start_specialist(
        project_path=str(project), instance_id=backend.instance.instance_id
    )
    backend.native_status = "missing"

    runtime = engine.probe_runtime(
        project_path=str(project), runtime_id=launch.runtime["runtime_id"]
    )
    session = engine.sessions.get(str(project), launch.session["session_id"])

    assert runtime["status"] == "orphaned"
    assert runtime["runtime_version"] == 5
    assert runtime["session_sync_status"] == "detached"
    assert session["status"] == "suspended"
    assert session["runtime_handle"] is None


def test_stale_stop_is_rejected_before_backend_mutation(tmp_path):
    project, engine, backend, _observer, _sessions = _engine(tmp_path)
    launch = engine.start_specialist(
        project_path=str(project), instance_id=backend.instance.instance_id
    )

    with pytest.raises(RuntimeVersionConflictError):
        engine.stop_runtime(
            project_path=str(project),
            runtime_id=launch.runtime["runtime_id"],
            expected_version=1,
        )

    assert backend.stop_calls == 0
    assert engine.get(str(project), launch.runtime["runtime_id"])["status"] == "running"


def test_runtime_projection_replays_from_ledger(tmp_path):
    project, engine, backend, _observer, _sessions = _engine(tmp_path)
    launch = engine.start_specialist(
        project_path=str(project), instance_id=backend.instance.instance_id
    )
    state_path = engine.store.state_file(str(project))
    state_path.unlink()

    rebuilt = engine.store.state(str(project))

    assert rebuilt["revision"] == 3
    assert rebuilt["runtimes"][launch.runtime["runtime_id"]] == launch.runtime
