from __future__ import annotations

import json

import pytest

from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.instance_context_service import SpecialistInstanceContextService
from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry
from backend.services.specialist.package_system_service import SpecialistPackageSystemService


def _system(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instances = ProjectSpecialistInstanceRegistry()
    contexts = SpecialistInstanceContextService()
    profile = SpecialistProfile(
        profile_id="sp_legacy_229",
        name="Robin",
        specialist_type="Bioinformatics",
        persona_prompt="You are Robin.",
        legacy_worker_id=229,
        environment_version_id="biolab_saved_229:v3",
    )
    instance = instances.create_instance(project_path=str(project), profile=profile)
    contexts.initialize_instance(instance, profile)
    service = SpecialistPackageSystemService(instances=instances, contexts=contexts)
    return project, instance, instances, contexts, service


def test_manifest_lock_environment_upgrade_and_rollback(tmp_path):
    project, instance, instances, contexts, service = _system(tmp_path)
    contexts.record_package(
        instance,
        package_name="scanpy",
        package_type="python",
        version="1.10.4",
    )

    initial = service.get_manifest(
        project_path=str(project), instance_id=instance.instance_id
    )
    assert initial.revision == 0
    assert initial.requirements[0].version_spec == "==1.10.4"

    manifest = service.update_manifest(
        project_path=str(project),
        instance_id=instance.instance_id,
        requirements=[
            {"package_name": "scanpy", "package_type": "python", "version_spec": ">=1.10"}
        ],
        expected_revision=0,
        actor_id="tester",
    )
    environment_v1, bound_v1 = service.create_environment(
        project_path=str(project),
        instance_id=instance.instance_id,
        actor_id="tester",
        reason="known-good baseline",
    )

    assert manifest.revision == 1
    assert environment_v1.environment_version_id.startswith("env_")
    assert bound_v1.package_environment_version_id == environment_v1.environment_version_id
    assert bound_v1.environment_version_id == "biolab_saved_229:v3"
    assert bound_v1.environment_binding_version == 1

    environment_file = (
        project
        / ".biolab"
        / "specialists"
        / "package_system"
        / "environments"
        / environment_v1.environment_version_id
        / "environment.json"
    )
    original_bytes = environment_file.read_bytes()
    lock = json.loads((environment_file.parent / "package-lock.json").read_text("utf-8"))
    assert lock["packages"][0]["version"] == "1.10.4"

    contexts.record_package(
        instance,
        package_name="scanpy",
        package_type="python",
        version="1.11.0",
        increment_count=False,
    )
    environment_v2, bound_v2 = service.create_environment(
        project_path=str(project),
        instance_id=instance.instance_id,
        actor_id="tester",
        image_ref="biolab_saved_229:v4",
        reason="upgrade scanpy",
        expected_binding_version=1,
    )
    assert environment_v2.environment_version_id != environment_v1.environment_version_id
    assert environment_v2.parent_environment_version_id == environment_v1.environment_version_id
    assert bound_v2.environment_version_id == "biolab_saved_229:v4"

    rolled_back = service.activate_environment(
        project_path=str(project),
        instance_id=instance.instance_id,
        environment_id=environment_v1.environment_version_id,
        actor_id="tester",
        expected_binding_version=2,
        action="rollback",
    )
    assert rolled_back.package_environment_version_id == environment_v1.environment_version_id
    assert rolled_back.environment_version_id == "biolab_saved_229:v3"
    assert rolled_back.environment_binding_version == 3
    assert environment_file.read_bytes() == original_bytes

    state = service.state(project_path=str(project), instance_id=instance.instance_id)
    assert len(state["environments"]) == 2
    assert state["binding_history"][-1]["action"] == "rollback"


def test_environment_refuses_unresolved_manifest_packages(tmp_path):
    project, instance, _instances, _contexts, service = _system(tmp_path)
    service.update_manifest(
        project_path=str(project),
        instance_id=instance.instance_id,
        requirements=[
            {"package_name": "missing", "package_type": "python", "version_spec": "*"}
        ],
        expected_revision=0,
        actor_id="tester",
    )

    with pytest.raises(ValueError, match="exact installed versions"):
        service.create_environment(
            project_path=str(project),
            instance_id=instance.instance_id,
            actor_id="tester",
        )


def test_environment_refuses_installed_version_outside_manifest_constraint(tmp_path):
    project, instance, _instances, contexts, service = _system(tmp_path)
    contexts.record_package(
        instance,
        package_name="scanpy",
        package_type="python",
        version="1.10.4",
    )
    service.update_manifest(
        project_path=str(project),
        instance_id=instance.instance_id,
        requirements=[
            {"package_name": "scanpy", "package_type": "python", "version_spec": ">=2"}
        ],
        expected_revision=0,
        actor_id="tester",
    )

    with pytest.raises(ValueError, match="do not satisfy the Manifest"):
        service.create_environment(
            project_path=str(project),
            instance_id=instance.instance_id,
            actor_id="tester",
        )


def test_environment_detects_tampered_immutable_lock(tmp_path):
    project, instance, _instances, _contexts, service = _system(tmp_path)
    environment, _bound = service.create_environment(
        project_path=str(project),
        instance_id=instance.instance_id,
        actor_id="tester",
    )
    lock_path = (
        service.store.environment_root(
            str(project), environment.environment_version_id
        )
        / "package-lock.json"
    )
    payload = json.loads(lock_path.read_text(encoding="utf-8"))
    payload["packages"] = [{"package_name": "tampered", "version": "9"}]
    lock_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="Lock digest mismatch"):
        service.store.get_environment(
            project_path=str(project),
            environment_id=environment.environment_version_id,
        )


def test_manifest_and_binding_use_optimistic_concurrency(tmp_path):
    project, instance, _instances, _contexts, service = _system(tmp_path)
    service.update_manifest(
        project_path=str(project),
        instance_id=instance.instance_id,
        requirements=[],
        expected_revision=0,
        actor_id="first",
    )
    with pytest.raises(RuntimeError, match="revision changed"):
        service.update_manifest(
            project_path=str(project),
            instance_id=instance.instance_id,
            requirements=[],
            expected_revision=0,
            actor_id="stale",
        )

    _environment, bound = service.create_environment(
        project_path=str(project),
        instance_id=instance.instance_id,
        actor_id="first",
        expected_binding_version=0,
    )
    with pytest.raises(RuntimeError, match="binding changed"):
        service.create_environment(
            project_path=str(project),
            instance_id=instance.instance_id,
            actor_id="stale",
            image_ref="different:v1",
            expected_binding_version=0,
        )
    assert bound.environment_binding_version == 1
