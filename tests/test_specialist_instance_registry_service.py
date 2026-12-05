from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.profile_registry_service import (
    SpecialistProfileRegistry,
    legacy_profile_id,
)
from backend.services.specialist.specialist_system_service import SpecialistSystemService


def _profile() -> SpecialistProfile:
    return SpecialistProfile(
        profile_id="sp_legacy_229",
        name="Robin",
        specialist_type="Bioinformatics",
        persona_prompt="You are Robin.",
        legacy_worker_id=229,
        environment_version_id="biolab_saved_229:v3",
    )


def test_same_profile_creates_isolated_project_instances(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    registry = ProjectSpecialistInstanceRegistry()

    first = registry.create_instance(project_path=str(project), profile=_profile())
    second = registry.create_instance(project_path=str(project), profile=_profile())

    assert first.profile_id == second.profile_id
    assert first.instance_id != second.instance_id
    assert first.container_name != second.container_name
    assert first.workspace_path != second.workspace_path
    assert first.container_name == f"specialist_{first.instance_id}"
    assert registry.get_instance(project_path=str(project), instance_id=first.instance_id) == first
    assert {item.instance_id for item in registry.list_instances(project_path=str(project))} == {
        first.instance_id,
        second.instance_id,
    }


def test_instance_runtime_state_preserves_stable_instance_id(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    registry = ProjectSpecialistInstanceRegistry()
    created = registry.create_instance(project_path=str(project), profile=_profile())

    running = registry.update_runtime_state(
        project_path=str(project),
        instance_id=created.instance_id,
        status="running",
        container_id="container-a",
        mark_started=True,
    )
    restarted = registry.update_runtime_state(
        project_path=str(project),
        instance_id=created.instance_id,
        status="running",
        container_id="container-b",
        mark_started=True,
    )

    assert running.instance_id == restarted.instance_id == created.instance_id
    assert running.container_id == "container-a"
    assert restarted.container_id == "container-b"


def test_instance_environment_snapshot_version_is_persisted(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    registry = ProjectSpecialistInstanceRegistry()
    created = registry.create_instance(project_path=str(project), profile=_profile())

    updated = registry.update_environment_version(
        project_path=str(project),
        instance_id=created.instance_id,
        environment_version_id="biolab_specialist_test:v2",
    )
    reloaded = registry.get_instance(
        project_path=str(project),
        instance_id=created.instance_id,
    )

    assert updated.environment_version_id == "biolab_specialist_test:v2"
    assert reloaded is not None
    assert reloaded.environment_version_id == "biolab_specialist_test:v2"


def test_package_environment_binding_preserves_launch_image_compatibility(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    registry = ProjectSpecialistInstanceRegistry()
    created = registry.create_instance(project_path=str(project), profile=_profile())

    bound = registry.bind_package_environment(
        project_path=str(project),
        instance_id=created.instance_id,
        package_environment_version_id="env_0123456789abcdef0123",
        image_ref="biolab_specialist_test:v4",
        expected_binding_version=0,
    )

    assert bound.package_environment_version_id == "env_0123456789abcdef0123"
    assert bound.environment_binding_version == 1
    assert bound.environment_version_id == "biolab_specialist_test:v4"


def test_instance_registry_rejects_missing_project(tmp_path):
    registry = ProjectSpecialistInstanceRegistry()
    with pytest.raises(ValueError, match="does not exist"):
        registry.create_instance(project_path=str(tmp_path / "missing"), profile=_profile())


def test_instance_registry_rejects_tampered_workspace_path(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    registry = ProjectSpecialistInstanceRegistry()
    created = registry.create_instance(project_path=str(project), profile=_profile())
    record_path = registry.instance_file(str(project), created.instance_id)
    payload = json.loads(record_path.read_text(encoding="utf-8"))
    payload["workspace_path"] = str(tmp_path)
    record_path.write_text(json.dumps(payload), encoding="utf-8")

    assert registry.get_instance(project_path=str(project), instance_id=created.instance_id) is None


def test_profile_registry_exposes_legacy_worker_as_stable_profile(tmp_path):
    worker = SimpleNamespace(
        id=229,
        worker_name="Robin",
        worker_type="Bioinformatics",
        persona_prompt="You are Robin.",
        docker_image_id="biolab_saved_229:v3",
        created_at=None,
        updated_at=None,
    )

    class FakeRegistry:
        PROJECT_ROOT = str(tmp_path)

        @staticmethod
        def get_worker_record(worker_id):
            return worker if int(worker_id) == 229 else None

        @staticmethod
        def list_worker_records(*, saved_only, limit):
            assert saved_only is True
            assert limit == 20
            return [worker]

        @staticmethod
        def ensure_worker_openclaw_workspace(_worker):
            return None

    registry = SpecialistProfileRegistry(FakeRegistry, project_root=str(tmp_path))

    profile = registry.get_profile(legacy_profile_id(229))
    listed = registry.list_profiles(saved_only=True, limit=20)

    assert profile is not None
    assert profile.profile_id == "sp_legacy_229"
    assert profile.legacy_worker_id == 229
    assert profile.environment_version_id == "biolab_saved_229:v3"
    assert listed == [profile]


def test_profile_workspace_is_copied_per_instance(tmp_path):
    worker = SimpleNamespace(
        id=229,
        worker_name="Robin",
        worker_type="Bioinformatics",
        persona_prompt="You are Robin.",
        docker_image_id=None,
        created_at=None,
        updated_at=None,
    )
    source = tmp_path / "instance" / "biolab_registry" / "workers" / "229"
    (source / "skills" / "qc").mkdir(parents=True)
    (source / "MEMORY.md").write_text("base memory", encoding="utf-8")
    (source / "skills" / "qc" / "prompt.md").write_text("check qc", encoding="utf-8")

    class FakeRegistry:
        PROJECT_ROOT = str(tmp_path)

        @staticmethod
        def get_worker_record(worker_id):
            return worker if int(worker_id) == 229 else None

        @staticmethod
        def ensure_worker_openclaw_workspace(_worker):
            return None

    registry = SpecialistProfileRegistry(FakeRegistry, project_root=str(tmp_path))
    profile = registry.get_profile("sp_legacy_229")
    assert profile is not None

    first = registry.materialize_instance_workspace(profile, tmp_path / "first")
    second = registry.materialize_instance_workspace(profile, tmp_path / "second")
    (first / "MEMORY.md").write_text("instance memory", encoding="utf-8")

    assert (second / "MEMORY.md").read_text(encoding="utf-8") == "base memory"
    assert (source / "MEMORY.md").read_text(encoding="utf-8") == "base memory"
    assert (second / "skills" / "qc" / "prompt.md").read_text(encoding="utf-8") == "check qc"


def test_system_ensures_one_instance_per_roster_binding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    profile = _profile()

    class FakeProfiles:
        @staticmethod
        def get_profile(profile_id):
            return profile if profile_id == profile.profile_id else None

        @staticmethod
        def materialize_instance_workspace(_profile, target_workspace):
            return target_workspace

        @staticmethod
        def record_sync_receipt(_profile, target_workspace, **kwargs):
            return None

    instances = ProjectSpecialistInstanceRegistry()
    system = SpecialistSystemService(
        profile_registry=FakeProfiles(),
        instance_registry=instances,
    )

    first = system.ensure_instance(
        project_path=str(project),
        profile_id=profile.profile_id,
        roster_entry_id="slot-a",
    )
    same = system.ensure_instance(
        project_path=str(project),
        profile_id=profile.profile_id,
        roster_entry_id="slot-a",
    )
    second = system.ensure_instance(
        project_path=str(project),
        profile_id=profile.profile_id,
        roster_entry_id="slot-b",
    )

    assert same.instance_id == first.instance_id
    assert second.instance_id != first.instance_id
    assert second.container_name != first.container_name
