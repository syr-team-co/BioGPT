from __future__ import annotations

from typing import Any

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.specialist.domain import ProjectSpecialistInstance
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)


class LegacyWorkerRuntimeAdapter:
    """Run Specialist instances on the proven BioLab Worker Docker runtime."""

    def __init__(
        self,
        instance_registry: ProjectSpecialistInstanceRegistry,
        *,
        container_manager=ContainerManager,
    ) -> None:
        self._instances = instance_registry
        self._containers = container_manager

    def start(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance:
        instance, _container = self.start_with_container(
            project_path=project_path,
            instance_id=instance_id,
        )
        return instance

    def start_with_container(
        self,
        *,
        project_path: str,
        instance_id: str,
    ) -> tuple[ProjectSpecialistInstance, Any]:
        instance = self._instances.get_instance(project_path=project_path, instance_id=instance_id)
        if instance is None:
            raise KeyError(f"Specialist instance not found: {instance_id}")
        if not instance.legacy_worker_id:
            raise RuntimeError(
                f"Specialist Profile {instance.profile_id} has no legacy Worker runtime binding"
            )

        self._instances.update_runtime_state(
            project_path=project_path,
            instance_id=instance_id,
            status="starting",
            last_error=None,
        )
        try:
            container = self._containers.start_specialist_container(
                instance_id=instance.instance_id,
                legacy_worker_id=instance.legacy_worker_id,
                host_work_dir=instance.project_path,
                workspace_host_dir=instance.workspace_path,
                custom_image_id=instance.environment_version_id,
            )
        except Exception as exc:
            self._instances.update_runtime_state(
                project_path=project_path,
                instance_id=instance_id,
                status="error",
                container_id=None,
                last_error=str(exc),
            )
            raise RuntimeError(f"Failed to start Specialist instance {instance_id}: {exc}") from exc

        if container is None:
            detail = str(self._containers.last_worker_start_error() or "Docker runtime did not return a container")
            self._instances.update_runtime_state(
                project_path=project_path,
                instance_id=instance_id,
                status="error",
                container_id=None,
                last_error=detail,
            )
            raise RuntimeError(f"Failed to start Specialist instance {instance_id}: {detail}")

        container_id = self._container_id(container)
        updated = self._instances.update_runtime_state(
            project_path=project_path,
            instance_id=instance_id,
            status="running",
            container_id=container_id,
            last_error=None,
            mark_started=True,
        )
        return updated, container

    def stop(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance:
        instance = self._instances.get_instance(project_path=project_path, instance_id=instance_id)
        if instance is None:
            raise KeyError(f"Specialist instance not found: {instance_id}")
        try:
            stopped = self._containers.stop_specialist_container(instance.instance_id)
            if stopped is False:
                raise RuntimeError("Docker runtime could not stop the Specialist container")
        except Exception as exc:
            self._instances.update_runtime_state(
                project_path=project_path,
                instance_id=instance_id,
                status="error",
                last_error=str(exc),
            )
            raise RuntimeError(f"Failed to stop Specialist instance {instance_id}: {exc}") from exc
        return self._instances.update_runtime_state(
            project_path=project_path,
            instance_id=instance_id,
            status="stopped",
            container_id=None,
            last_error=None,
        )

    @staticmethod
    def _container_id(container: Any) -> str | None:
        direct = str(getattr(container, "id", "") or "").strip()
        if direct:
            return direct
        attrs = getattr(container, "attrs", {})
        if isinstance(attrs, dict):
            return str(attrs.get("Id") or "").strip() or None
        return None
