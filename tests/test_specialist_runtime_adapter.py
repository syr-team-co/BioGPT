from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.services.biolab.worker.worker_runtime_service import WorkerRuntime
from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.legacy_worker_runtime_adapter import (
    LegacyWorkerRuntimeAdapter,
)


def _create_instance(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    registry = ProjectSpecialistInstanceRegistry()
    instance = registry.create_instance(
        project_path=str(project),
        profile=SpecialistProfile(
            profile_id="sp_legacy_229",
            name="Robin",
            specialist_type="Bioinformatics",
            persona_prompt="You are Robin.",
            legacy_worker_id=229,
            environment_version_id="biolab_saved_229:v3",
        ),
    )
    return project, registry, instance


def test_runtime_adapter_starts_and_stops_instance(tmp_path):
    project, registry, instance = _create_instance(tmp_path)

    class FakeContainerManager:
        starts = []
        stops = []

        @classmethod
        def start_specialist_container(cls, **kwargs):
            cls.starts.append(kwargs)
            return SimpleNamespace(id="container-123")

        @classmethod
        def stop_specialist_container(cls, instance_id):
            cls.stops.append(instance_id)
            return True

        @classmethod
        def last_worker_start_error(cls):
            return ""

    adapter = LegacyWorkerRuntimeAdapter(registry, container_manager=FakeContainerManager)

    running = adapter.start(project_path=str(project), instance_id=instance.instance_id)
    stopped = adapter.stop(project_path=str(project), instance_id=instance.instance_id)

    assert running.status == "running"
    assert running.container_id == "container-123"
    assert running.instance_id == instance.instance_id
    assert FakeContainerManager.starts == [{
        "instance_id": instance.instance_id,
        "legacy_worker_id": 229,
        "host_work_dir": str(project.resolve()),
        "workspace_host_dir": instance.workspace_path,
        "custom_image_id": "biolab_saved_229:v3",
    }]
    assert stopped.status == "stopped"
    assert stopped.container_id is None
    assert FakeContainerManager.stops == [instance.instance_id]


def test_runtime_adapter_persists_start_failure(tmp_path):
    project, registry, instance = _create_instance(tmp_path)

    class FailingContainerManager:
        @classmethod
        def start_specialist_container(cls, **_kwargs):
            return None

        @classmethod
        def last_worker_start_error(cls):
            return "Docker unavailable"

    adapter = LegacyWorkerRuntimeAdapter(registry, container_manager=FailingContainerManager)

    with pytest.raises(RuntimeError, match="Docker unavailable"):
        adapter.start(project_path=str(project), instance_id=instance.instance_id)

    failed = registry.get_instance(project_path=str(project), instance_id=instance.instance_id)
    assert failed is not None
    assert failed.status == "error"
    assert failed.last_error == "Docker unavailable"


def test_worker_runtime_uses_exact_specialist_adapter(monkeypatch, tmp_path):
    container = SimpleNamespace(id="specialist-container")
    captured = {}

    def _fake_start(*, project_path, instance_id):
        captured.update({"project_path": project_path, "instance_id": instance_id})
        return SimpleNamespace(instance_id=instance_id), container

    monkeypatch.setattr(
        "backend.services.specialist.specialist_system_service.specialist_system.runtime.start_with_container",
        _fake_start,
    )
    monkeypatch.setattr(
        "backend.services.biolab.worker.worker_runtime_service.ContainerManager.start_worker_container",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("legacy Worker container must not be used")
        ),
    )

    result = WorkerRuntime.start_container(
        229,
        worker=SimpleNamespace(id=229),
        host_work_dir=str(tmp_path),
        project_path=str(tmp_path),
        specialist_instance_id="spi_abcdef1234567890",
    )

    assert result is container
    assert captured == {
        "project_path": str(tmp_path),
        "instance_id": "spi_abcdef1234567890",
    }
