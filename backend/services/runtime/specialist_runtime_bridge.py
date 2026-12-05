from __future__ import annotations

from backend.services.runtime.legacy_docker_backend import LegacyDockerRuntimeBackend
from backend.services.runtime.runtime_engine import RuntimeEngine
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)


class RuntimeSpecialistAdapter:
    """Keep the Specialist System API stable while routing lifecycle through Runtime Engine."""

    def __init__(
        self,
        instances: ProjectSpecialistInstanceRegistry,
        *,
        engine: RuntimeEngine | None = None,
        backend: LegacyDockerRuntimeBackend | None = None,
    ) -> None:
        self.backend = backend or LegacyDockerRuntimeBackend(instances)
        self.engine = engine or RuntimeEngine(backend=self.backend)

    def start(self, *, project_path: str, instance_id: str):
        return self.start_with_container(
            project_path=project_path,
            instance_id=instance_id,
        )[0]

    def start_with_container(self, *, project_path: str, instance_id: str):
        launch = self.engine.start_specialist(
            project_path=project_path,
            instance_id=instance_id,
            actor_id="specialist-system",
        )
        return launch.specialist, launch.native_handle

    def stop(self, *, project_path: str, instance_id: str):
        active = self.engine.active_for_specialist(project_path, instance_id)
        if active is None:
            return self.backend.legacy.stop(
                project_path=project_path,
                instance_id=instance_id,
            )
        result = self.engine.stop_runtime(
            project_path=project_path,
            runtime_id=str(active["runtime_id"]),
            expected_version=int(active["runtime_version"]),
            actor_id="specialist-system",
            reason="Specialist instance stopped",
        )
        instance = self.backend.get_instance(project_path=project_path, instance_id=instance_id)
        result["specialist"] = instance
        return instance

    def touch(self, *, project_path: str, instance_id: str, reason: str = "Specialist activity"):
        active = self.engine.active_for_specialist(project_path, instance_id)
        if active is None:
            return None
        return self.engine.touch_runtime(
            project_path=project_path,
            runtime_id=str(active["runtime_id"]),
            actor_id="specialist-system",
            reason=reason,
        )
