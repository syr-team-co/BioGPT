from __future__ import annotations

from copy import deepcopy
from typing import Any

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.legacy_worker_runtime_adapter import (
    LegacyWorkerRuntimeAdapter,
)


class LegacyDockerRuntimeBackend:
    """Adapter exposing the proven Worker Docker implementation to Runtime Engine."""

    def __init__(
        self,
        instances: ProjectSpecialistInstanceRegistry,
        *,
        container_manager=ContainerManager,
    ) -> None:
        self.instances = instances
        self.containers = container_manager
        self.legacy = LegacyWorkerRuntimeAdapter(
            instances,
            container_manager=container_manager,
        )

    def get_instance(self, *, project_path: str, instance_id: str):
        instance = self.instances.get_instance(
            project_path=project_path,
            instance_id=instance_id,
        )
        if instance is None:
            raise KeyError(f"Specialist instance not found: {instance_id}")
        return instance

    def start(self, *, project_path: str, instance_id: str) -> dict[str, Any]:
        instance, container = self.legacy.start_with_container(
            project_path=project_path,
            instance_id=instance_id,
        )
        return {
            "specialist": instance,
            "native_handle": container,
            "snapshot": self._container_snapshot(container),
        }

    def stop(self, runtime: dict[str, Any]) -> dict[str, Any]:
        instance = self.legacy.stop(
            project_path=str(runtime.get("project_path") or ""),
            instance_id=str(runtime.get("specialist_instance_id") or ""),
        )
        return {"specialist": instance}

    def native_handle(self, runtime: dict[str, Any]):
        name = str((runtime.get("resource") or {}).get("container_name") or "").strip()
        if not name:
            name = str(runtime.get("container_name") or "").strip()
        if not name:
            return None
        client = self.containers._get_client()
        if client is None:
            return None
        try:
            return client.containers.get(name)
        except Exception:
            return None

    def probe(self, runtime: dict[str, Any]) -> dict[str, Any]:
        container = self.native_handle(runtime)
        if container is None:
            return {
                "native_status": "missing",
                "health": {"status": "missing", "available": False},
                "snapshot": deepcopy(runtime.get("resource") or {}),
            }
        try:
            reload_fn = getattr(container, "reload", None)
            if callable(reload_fn):
                reload_fn()
        except Exception:
            pass
        snapshot = self._container_snapshot(container)
        native_status = str(snapshot.get("native_status") or "unknown").lower()
        healthy = native_status == "running"
        return {
            "native_status": native_status,
            "health": {
                "status": "healthy" if healthy else "unhealthy",
                "available": healthy,
                "native_status": native_status,
            },
            "snapshot": snapshot,
            "native_handle": container,
        }

    def execute(
        self,
        runtime: dict[str, Any],
        command: str,
        *,
        workdir: str | None = None,
    ) -> dict[str, Any]:
        container = self.native_handle(runtime)
        if container is None:
            raise RuntimeError(f"Runtime container is unavailable: {runtime.get('runtime_id')}")
        exit_code, output = self.containers.exec_command(container, command, workdir=workdir)
        return {"exit_code": int(exit_code), "output": str(output or "")}

    @staticmethod
    def _container_snapshot(container: Any) -> dict[str, Any]:
        attrs = getattr(container, "attrs", {})
        attrs = attrs if isinstance(attrs, dict) else {}
        config = attrs.get("Config") if isinstance(attrs.get("Config"), dict) else {}
        host_config = (
            attrs.get("HostConfig") if isinstance(attrs.get("HostConfig"), dict) else {}
        )
        mounts = attrs.get("Mounts") if isinstance(attrs.get("Mounts"), list) else []
        labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
        return {
            "container_id": str(
                getattr(container, "id", "") or attrs.get("Id") or ""
            ).strip()
            or None,
            "container_name": str(getattr(container, "name", "") or "").strip()
            or None,
            "native_status": str(getattr(container, "status", "") or "unknown").strip(),
            "image_ref": str(config.get("Image") or "").strip() or None,
            "image_id": str(attrs.get("Image") or "").strip() or None,
            "labels": {
                str(key): str(value)
                for key, value in labels.items()
                if str(key).startswith("biolab.")
            },
            "resources": {
                "memory_bytes": int(host_config.get("Memory") or 0),
                "nano_cpus": int(host_config.get("NanoCpus") or 0),
            },
            "mount_destinations": sorted(
                {
                    str(row.get("Destination") or "").strip()
                    for row in mounts
                    if isinstance(row, dict) and str(row.get("Destination") or "").strip()
                }
            ),
        }
