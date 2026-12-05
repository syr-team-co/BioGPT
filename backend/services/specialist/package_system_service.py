from __future__ import annotations

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from backend.services.specialist.domain import (
    ProjectSpecialistInstance,
    SpecialistConflictError,
    utc_now_iso,
)
from backend.services.specialist.instance_context_service import SpecialistInstanceContextService
from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry
from backend.services.specialist.package_domain import (
    PackageEnvironmentVersion,
    PackageLockEntry,
    PackageManifest,
    PackageRequirement,
)
from backend.services.specialist.package_environment_store import (
    SpecialistPackageEnvironmentStore,
)


class PackageEnvironmentCaptureError(ValueError):
    """Runtime evidence cannot yet produce a trustworthy exact package lock."""


class SpecialistPackageSystemService:
    """Manifest, lock, immutable environment, upgrade and rollback lifecycle."""

    def __init__(
        self,
        *,
        instances: ProjectSpecialistInstanceRegistry,
        contexts: SpecialistInstanceContextService,
        store: SpecialistPackageEnvironmentStore | None = None,
    ) -> None:
        self.instances = instances
        self.contexts = contexts
        self.store = store or SpecialistPackageEnvironmentStore()

    def _instance(self, *, project_path: str, instance_id: str) -> ProjectSpecialistInstance:
        instance = self.instances.get_instance(
            project_path=project_path, instance_id=instance_id
        )
        if instance is None:
            raise KeyError(f"Specialist instance not found: {instance_id}")
        return instance

    def _default_manifest(self, instance: ProjectSpecialistInstance) -> PackageManifest:
        requirements = tuple(
            PackageRequirement(
                package_name=item.package_name,
                package_type=item.package_type,
                version_spec=(f"=={item.version_installed}" if item.version_installed else "*"),
                source="runtime-observed",
            )
            for item in self.contexts.list_packages(instance)
        )
        return PackageManifest(
            instance_id=instance.instance_id,
            profile_id=instance.profile_id,
            revision=0,
            requirements=requirements,
        )

    def get_manifest(self, *, project_path: str, instance_id: str) -> PackageManifest:
        instance = self._instance(project_path=project_path, instance_id=instance_id)
        return self.store.get_manifest(
            project_path=project_path, instance_id=instance_id
        ) or self._default_manifest(instance)

    def update_manifest(
        self,
        *,
        project_path: str,
        instance_id: str,
        requirements: list[dict],
        expected_revision: int,
        actor_id: str,
    ) -> PackageManifest:
        instance = self._instance(project_path=project_path, instance_id=instance_id)
        current = self.get_manifest(project_path=project_path, instance_id=instance_id)
        if current.revision != int(expected_revision):
            raise SpecialistConflictError(
                f"Package manifest revision changed from {expected_revision} to {current.revision}"
            )
        normalized: dict[tuple[str, str], PackageRequirement] = {}
        for row in requirements:
            if not isinstance(row, dict):
                continue
            requirement = PackageRequirement.from_dict(row)
            normalized[(requirement.package_type, requirement.package_name)] = requirement
        manifest = PackageManifest(
            instance_id=instance.instance_id,
            profile_id=instance.profile_id,
            revision=current.revision + 1,
            requirements=tuple(normalized[key] for key in sorted(normalized)),
            updated_at=utc_now_iso(),
            updated_by=str(actor_id or "user").strip() or "user",
        )
        return self.store.save_manifest(
            project_path=project_path,
            manifest=manifest,
            expected_revision=current.revision,
        )

    def _resolve_lock(
        self,
        instance: ProjectSpecialistInstance,
        manifest: PackageManifest,
        resolved_packages: list[dict] | None,
    ) -> tuple[PackageLockEntry, ...]:
        observed = {
            (item.package_type, item.package_name): item
            for item in self.contexts.list_packages(instance)
        }
        explicit = {}
        for row in resolved_packages or []:
            if not isinstance(row, dict):
                continue
            try:
                entry = PackageLockEntry.from_dict(row)
            except ValueError as exc:
                raise PackageEnvironmentCaptureError(str(exc)) from exc
            explicit[(entry.package_type, entry.package_name)] = entry
        locked: list[PackageLockEntry] = []
        unresolved: list[str] = []
        incompatible: list[str] = []

        def version_satisfies(version: str, requested: str) -> bool:
            spec = str(requested or "*").strip()
            if not spec or spec == "*":
                return True
            if spec.startswith("=="):
                return version == spec[2:].strip()
            if not any(marker in spec for marker in "<>=!~,"):
                return version == spec
            try:
                return Version(version) in SpecifierSet(spec)
            except (InvalidSpecifier, InvalidVersion) as exc:
                raise PackageEnvironmentCaptureError(
                    f"Cannot verify version constraint {requested!r} against {version!r}"
                ) from exc

        for requirement in manifest.requirements:
            key = (requirement.package_type, requirement.package_name)
            if key in explicit:
                row = explicit[key]
                if not version_satisfies(row.version, requirement.version_spec):
                    incompatible.append(
                        f"{requirement.package_type}:{requirement.package_name} "
                        f"{row.version} does not satisfy {requirement.version_spec}"
                    )
                    continue
                locked.append(
                    PackageLockEntry(
                        package_name=row.package_name,
                        package_type=row.package_type,
                        version=row.version,
                        requested=requirement.version_spec,
                        source=row.source,
                    )
                )
                continue
            installed = observed.get(key)
            if installed is None or not installed.version_installed:
                unresolved.append(f"{requirement.package_type}:{requirement.package_name}")
                continue
            if not version_satisfies(
                installed.version_installed, requirement.version_spec
            ):
                incompatible.append(
                    f"{requirement.package_type}:{requirement.package_name} "
                    f"{installed.version_installed} does not satisfy "
                    f"{requirement.version_spec}"
                )
                continue
            locked.append(
                PackageLockEntry(
                    package_name=requirement.package_name,
                    package_type=requirement.package_type,
                    version=installed.version_installed,
                    requested=requirement.version_spec,
                    source="runtime-observed",
                )
            )
        locked_keys = {(item.package_type, item.package_name) for item in locked}
        # The manifest expresses direct intent; the lock captures every exact
        # package observed in the resulting environment, including transitive
        # dependencies installed by a package operation.
        for key, entry in explicit.items():
            if key not in locked_keys:
                locked.append(entry)
                locked_keys.add(key)
        for key, installed in observed.items():
            if key in locked_keys or not installed.version_installed:
                continue
            locked.append(
                PackageLockEntry(
                    package_name=installed.package_name,
                    package_type=installed.package_type,
                    version=installed.version_installed,
                    requested="transitive",
                    source="runtime-observed",
                )
            )
        if unresolved:
            raise PackageEnvironmentCaptureError(
                "Cannot create an immutable environment until exact installed versions "
                "are known for: " + ", ".join(unresolved)
            )
        if incompatible:
            raise PackageEnvironmentCaptureError(
                "Installed package versions do not satisfy the Manifest: "
                + "; ".join(incompatible)
            )
        locked.sort(key=lambda item: (item.package_type, item.package_name))
        return tuple(locked)

    def create_environment(
        self,
        *,
        project_path: str,
        instance_id: str,
        actor_id: str,
        image_ref: str | None = None,
        reason: str | None = None,
        activate: bool = True,
        expected_binding_version: int | None = None,
        resolved_packages: list[dict] | None = None,
    ) -> tuple[PackageEnvironmentVersion, ProjectSpecialistInstance]:
        instance = self._instance(project_path=project_path, instance_id=instance_id)
        manifest = self.get_manifest(project_path=project_path, instance_id=instance_id)
        lock_entries = self._resolve_lock(instance, manifest, resolved_packages)
        clean_image_ref = str(image_ref or instance.environment_version_id or "").strip() or None
        environment = self.store.create_environment(
            project_path=project_path,
            instance_id=instance.instance_id,
            profile_id=instance.profile_id,
            manifest=manifest,
            lock_entries=lock_entries,
            parent_environment_version_id=instance.package_environment_version_id,
            image_ref=clean_image_ref,
            created_by=str(actor_id or "system").strip() or "system",
            reason=str(reason or "").strip() or None,
        )
        if not activate:
            return environment, instance
        updated = self.activate_environment(
            project_path=project_path,
            instance_id=instance_id,
            environment_id=environment.environment_version_id,
            actor_id=actor_id,
            expected_binding_version=expected_binding_version,
            action="upgrade" if instance.package_environment_version_id else "activate",
        )
        return environment, updated

    def activate_environment(
        self,
        *,
        project_path: str,
        instance_id: str,
        environment_id: str,
        actor_id: str,
        expected_binding_version: int | None = None,
        action: str = "activate",
    ) -> ProjectSpecialistInstance:
        instance = self._instance(project_path=project_path, instance_id=instance_id)
        environment = self.store.get_environment(
            project_path=project_path, environment_id=environment_id
        )
        if environment is None or environment.instance_id != instance.instance_id:
            raise KeyError(f"Package environment not found for instance: {environment_id}")
        updated = self.instances.bind_package_environment(
            project_path=project_path,
            instance_id=instance_id,
            package_environment_version_id=environment.environment_version_id,
            image_ref=environment.image_ref,
            expected_binding_version=(
                instance.environment_binding_version
                if expected_binding_version is None
                else expected_binding_version
            ),
        )
        self.store.append_binding_history(
            project_path=project_path,
            instance_id=instance_id,
            environment_version_id=environment.environment_version_id,
            previous_environment_version_id=instance.package_environment_version_id,
            binding_version=updated.environment_binding_version,
            action=str(action or "activate").strip() or "activate",
            actor_id=str(actor_id or "system").strip() or "system",
        )
        return updated

    def state(self, *, project_path: str, instance_id: str) -> dict:
        instance = self._instance(project_path=project_path, instance_id=instance_id)
        manifest = self.get_manifest(project_path=project_path, instance_id=instance_id)
        environments = self.store.list_environments(
            project_path=project_path, instance_id=instance_id
        )
        return {
            "instance": instance.to_dict(),
            "manifest": manifest.to_dict(),
            "observed_packages": [
                item.to_dict() for item in self.contexts.list_packages(instance)
            ],
            "current_environment": next(
                (
                    item.to_dict()
                    for item in environments
                    if item.environment_version_id
                    == instance.package_environment_version_id
                ),
                None,
            ),
            "environments": [
                {
                    **item.to_dict(),
                    "lock": self.store.get_lock(
                        project_path=project_path,
                        environment_id=item.environment_version_id,
                    ),
                }
                for item in environments
            ],
            "binding_history": self.store.list_binding_history(
                project_path=project_path, instance_id=instance_id
            ),
        }
