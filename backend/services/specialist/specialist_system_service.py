from __future__ import annotations

import threading
from typing import Any

from backend.services.runtime.specialist_runtime_bridge import RuntimeSpecialistAdapter
from backend.services.specialist.domain import (
    ProjectSpecialistInstance,
    SpecialistProfile,
)
from backend.services.specialist.instance_context_service import (
    SpecialistInstanceContextService,
)
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.package_system_service import (
    SpecialistPackageSystemService,
)
from backend.services.specialist.profile_registry_service import (
    SpecialistProfileRegistry,
)

_ENSURE_INSTANCE_LOCK = threading.RLock()


class SpecialistSystemService:
    """Phase-one application facade for Profiles and project Instances."""

    def __init__(
        self,
        *,
        profile_registry: SpecialistProfileRegistry | None = None,
        instance_registry: ProjectSpecialistInstanceRegistry | None = None,
        runtime_adapter: Any | None = None,
        context_service: SpecialistInstanceContextService | None = None,
        package_service: SpecialistPackageSystemService | None = None,
    ) -> None:
        self.profiles = profile_registry or SpecialistProfileRegistry()
        self.instances = instance_registry or ProjectSpecialistInstanceRegistry()
        self.runtime = runtime_adapter or RuntimeSpecialistAdapter(self.instances)
        self.contexts = context_service or SpecialistInstanceContextService()
        self.packages = package_service or SpecialistPackageSystemService(
            instances=self.instances,
            contexts=self.contexts,
        )

    def list_profiles(self, *, saved_only: bool = True, limit: int = 500) -> list[SpecialistProfile]:
        return self.profiles.list_profiles(saved_only=saved_only, limit=limit)

    def get_profile(self, profile_id: str) -> SpecialistProfile:
        if not str(profile_id or "").strip():
            raise ValueError("profile_id is required")
        profile = self.profiles.get_profile(profile_id)
        if profile is None:
            raise KeyError(f"Specialist Profile not found: {profile_id}")
        return profile

    def create_instance(
        self,
        *,
        project_path: str,
        profile_id: str,
        specialist_name: str | None = None,
        roster_entry_id: str | None = None,
    ) -> ProjectSpecialistInstance:
        profile = self.get_profile(profile_id)
        instance = self.instances.create_instance(
            project_path=project_path,
            profile=profile,
            specialist_name=specialist_name,
            roster_entry_id=roster_entry_id,
        )
        try:
            self.profiles.materialize_instance_workspace(profile, instance.workspace_path)
            self.profiles.record_sync_receipt(
                profile,
                instance.workspace_path,
                items=("config", "skills", "environment"),
                environment_version_id=profile.environment_version_id,
            )
        except Exception as exc:
            self.instances.update_runtime_state(
                project_path=project_path,
                instance_id=instance.instance_id,
                status="error",
                last_error=f"Failed to materialize Profile workspace: {exc}",
            )
            raise
        self.contexts.initialize_instance(instance, profile)
        refreshed = self.instances.get_instance(
            project_path=project_path,
            instance_id=instance.instance_id,
        )
        return refreshed or instance

    def ensure_instance(
        self,
        *,
        project_path: str,
        profile_id: str,
        roster_entry_id: str | None,
        specialist_name: str | None = None,
        existing_instance_id: str | None = None,
    ) -> ProjectSpecialistInstance:
        """Idempotently resolve one project instance for a roster binding."""
        profile = self.get_profile(profile_id)
        clean_roster_entry_id = str(roster_entry_id or "").strip() or None
        with _ENSURE_INSTANCE_LOCK:
            if existing_instance_id:
                existing = self.instances.get_instance(
                    project_path=project_path,
                    instance_id=existing_instance_id,
                )
                if (
                    existing is not None
                    and existing.profile_id == profile.profile_id
                    and existing.roster_entry_id == clean_roster_entry_id
                ):
                    self.contexts.initialize_instance(existing, profile)
                    return existing
            matched = self.instances.find_instance_for_binding(
                project_path=project_path,
                profile_id=profile.profile_id,
                roster_entry_id=clean_roster_entry_id,
            )
            if matched is not None:
                self.contexts.initialize_instance(matched, profile)
                return matched
            return self.create_instance(
                project_path=project_path,
                profile_id=profile.profile_id,
                specialist_name=specialist_name,
                roster_entry_id=clean_roster_entry_id,
            )

    def get_instance(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance:
        instance = self.instances.get_instance(project_path=project_path, instance_id=instance_id)
        if instance is None:
            raise KeyError(f"Specialist instance not found: {instance_id}")
        self.contexts.initialize_instance(instance, self.profiles.get_profile(instance.profile_id))
        return instance

    def get_instance_context(self, *, project_path: str, instance_id: str) -> dict:
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        return self.contexts.get_context_summary(instance)

    def get_profile_sync_status(self, *, project_path: str, instance_id: str) -> dict:
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        profile = self.get_profile(instance.profile_id)
        workspace = self.profiles.workspace_sync_status(
            profile,
            instance.workspace_path,
        )
        latest_environment = str(profile.environment_version_id or "").strip() or None
        current_environment = str(instance.environment_version_id or "").strip() or None
        environment_dirty = self.profiles.read_environment_dirty(instance.workspace_path)
        return {
            "instance_id": instance.instance_id,
            "profile_id": profile.profile_id,
            "profile_updated_at": profile.updated_at,
            "current_environment_version_id": current_environment,
            "latest_environment_version_id": latest_environment,
            "environment_update_available": bool(
                latest_environment and latest_environment != current_environment
            ),
            "environment_modified": bool(environment_dirty.get("modified")),
            "environment_change_details": environment_dirty,
            **workspace,
        }

    def sync_profile_workspace(
        self,
        *,
        project_path: str,
        instance_id: str,
        sync_config: bool,
        sync_skills: bool,
    ) -> tuple[ProjectSpecialistInstance, dict[str, Any]]:
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        profile = self.get_profile(instance.profile_id)
        result = self.profiles.sync_instance_workspace(
            profile,
            instance.workspace_path,
            sync_config=sync_config,
            sync_skills=sync_skills,
        )
        updated = self.instances.update_profile_snapshot(
            project_path=project_path,
            instance_id=instance_id,
            profile=profile,
        )
        return updated, result

    def sync_profile_environment(
        self,
        *,
        project_path: str,
        instance_id: str,
        image_ref: str,
        packages: list[dict[str, Any]],
        actor_id: str = "user",
    ):
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        profile = self.get_profile(instance.profile_id)
        exact_packages = []
        for row in packages:
            if not isinstance(row, dict):
                continue
            name = str(row.get("package_name") or row.get("name") or "").strip().lower()
            package_type = str(
                row.get("package_type") or row.get("language") or "python"
            ).strip().lower()
            version = str(
                row.get("version") or row.get("version_installed") or ""
            ).strip()
            if not name or package_type not in {"python", "r", "system"} or not version:
                continue
            exact_packages.append(
                {
                    "package_name": name,
                    "package_type": package_type,
                    "version": version,
                    "requested": f"=={version}",
                    "source": "specialist-profile-snapshot",
                }
            )
        exact_packages.sort(
            key=lambda row: (row["package_type"], row["package_name"])
        )

        self.contexts.replace_packages(
            instance,
            exact_packages,
            source="specialist-profile-snapshot",
        )
        current_manifest = self.packages.get_manifest(
            project_path=project_path,
            instance_id=instance_id,
        )
        requirements = [
            {
                "package_name": row["package_name"],
                "package_type": row["package_type"],
                "version_spec": f"=={row['version']}",
                "source": "specialist-profile-snapshot",
            }
            for row in exact_packages
        ]
        current_requirements = [
            {
                "package_name": item.package_name,
                "package_type": item.package_type,
                "version_spec": item.version_spec,
                "source": item.source,
            }
            for item in current_manifest.requirements
        ]
        if current_requirements != requirements:
            current_manifest = self.packages.update_manifest(
                project_path=project_path,
                instance_id=instance_id,
                requirements=requirements,
                expected_revision=current_manifest.revision,
                actor_id=actor_id,
            )
        environment, updated = self.packages.create_environment(
            project_path=project_path,
            instance_id=instance_id,
            actor_id=actor_id,
            image_ref=image_ref,
            reason="Sync from reusable Specialist Profile",
            activate=True,
            expected_binding_version=instance.environment_binding_version,
            resolved_packages=exact_packages,
        )
        self.profiles.record_sync_receipt(
            profile,
            instance.workspace_path,
            items=("environment",),
            environment_version_id=image_ref,
        )
        self.profiles.clear_environment_dirty(instance.workspace_path)
        return environment, updated, exact_packages

    def promote_project_workspace(
        self,
        *,
        project_path: str,
        instance_id: str,
        promote_config: bool,
        promote_skills: bool,
    ) -> dict[str, Any]:
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        profile = self.get_profile(instance.profile_id)
        return self.profiles.promote_instance_workspace(
            profile,
            instance.workspace_path,
            promote_config=promote_config,
            promote_skills=promote_skills,
        )

    def mark_project_environment_modified(
        self,
        *,
        project_path: str,
        instance_id: str,
        changes: list[dict[str, Any]] | None = None,
        source: str = "tool_call",
    ) -> dict[str, Any]:
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        return self.profiles.mark_environment_dirty(
            instance.workspace_path,
            changes=changes,
            source=source,
        )

    def clear_project_environment_modified(
        self,
        *,
        project_path: str,
        instance_id: str,
    ) -> None:
        instance = self.get_instance(project_path=project_path, instance_id=instance_id)
        self.profiles.clear_environment_dirty(instance.workspace_path)

    def list_instances(self, *, project_path: str) -> list[ProjectSpecialistInstance]:
        return self.instances.list_instances(project_path=project_path)

    def start_instance(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance:
        return self.runtime.start(project_path=project_path, instance_id=instance_id)

    def stop_instance(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance:
        return self.runtime.stop(project_path=project_path, instance_id=instance_id)

    def get_package_state(self, *, project_path: str, instance_id: str) -> dict:
        return self.packages.state(project_path=project_path, instance_id=instance_id)

    def update_package_manifest(
        self,
        *,
        project_path: str,
        instance_id: str,
        requirements: list[dict],
        expected_revision: int,
        actor_id: str,
    ):
        return self.packages.update_manifest(
            project_path=project_path,
            instance_id=instance_id,
            requirements=requirements,
            expected_revision=expected_revision,
            actor_id=actor_id,
        )

    def create_package_environment(self, **kwargs):
        return self.packages.create_environment(**kwargs)

    def activate_package_environment(self, **kwargs):
        return self.packages.activate_environment(**kwargs)


specialist_system = SpecialistSystemService()
