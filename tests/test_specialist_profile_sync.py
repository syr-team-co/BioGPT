from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from backend.services.specialist.instance_context_service import (
    SpecialistInstanceContextService,
)
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.profile_registry_service import (
    SpecialistProfileRegistry,
    legacy_profile_id,
)
from backend.services.specialist.specialist_system_service import (
    SpecialistSystemService,
)


class _Registry:
    def __init__(self, worker):
        self.worker = worker

    def get_worker_record(self, worker_id: int):
        return self.worker if int(worker_id) == int(self.worker.id) else None

    def ensure_worker_openclaw_workspace(self, _worker):
        return None


def _setup(tmp_path: Path):
    worker = SimpleNamespace(
        id=239,
        worker_name="Robin",
        worker_type="scRNAseqSeurat",
        persona_prompt="You are the latest Robin.",
        docker_image_id="biolab_specialist_robin:v4",
        created_at=None,
        updated_at=None,
    )
    profile_registry = SpecialistProfileRegistry(
        _Registry(worker),
        project_root=str(tmp_path / "registry-root"),
    )
    source = (
        tmp_path
        / "registry-root"
        / "instance"
        / "biolab_registry"
        / "workers"
        / str(worker.id)
    )
    source.mkdir(parents=True)
    (source / "SOUL.md").write_text("latest persona", encoding="utf-8")
    skill = source / "skills" / "qc"
    skill.mkdir(parents=True)
    (skill / "skill.json").write_text('{"id":"qc"}', encoding="utf-8")
    (skill / "prompt.md").write_text("latest qc", encoding="utf-8")
    return worker, profile_registry, source


def test_explicit_workspace_sync_mirrors_profile_and_retains_backup(tmp_path):
    worker, profiles, _source = _setup(tmp_path)
    profile = profiles.get_profile(legacy_profile_id(worker.id))
    assert profile is not None
    target = tmp_path / "project-instance-workspace"
    profiles.materialize_instance_workspace(profile, target)

    (target / "SOUL.md").write_text("project-local persona", encoding="utf-8")
    stale_skill = target / "skills" / "stale"
    stale_skill.mkdir(parents=True)
    (stale_skill / "skill.json").write_text('{"id":"stale"}', encoding="utf-8")

    before = profiles.workspace_sync_status(profile, target)
    assert before["config_update_available"] is True
    assert before["skills_update_available"] is True

    result = profiles.sync_instance_workspace(
        profile,
        target,
        sync_config=True,
        sync_skills=True,
    )

    assert (target / "SOUL.md").read_text(encoding="utf-8") == "latest persona"
    assert not (target / "skills" / "stale").exists()
    assert (target / "skills" / "qc" / "prompt.md").read_text(encoding="utf-8") == "latest qc"
    assert result["config_update_available"] is False
    assert result["skills_update_available"] is False
    assert result["last_sync_at"]
    assert set(result["last_sync_items"]) == {"config", "skills"}
    backup = Path(result["backup_path"])
    assert (backup / "config" / "SOUL.md").read_text(encoding="utf-8") == "project-local persona"
    assert (backup / "skills" / "stale" / "skill.json").is_file()


def test_management_workspace_changes_publish_to_profile_only(tmp_path):
    worker, profiles, source = _setup(tmp_path)
    (source / "TOOLS.md").write_text("old environment facts", encoding="utf-8")
    profile = profiles.get_profile(legacy_profile_id(worker.id))
    assert profile is not None

    management = tmp_path / "management-instance-workspace"
    profiles.materialize_instance_workspace(profile, management)
    before = profiles.managed_workspace_snapshot(management)

    (management / "TOOLS.md").write_text("R 4.5.0\ninfercnv 1.26.0\n", encoding="utf-8")
    new_skill = management / "skills" / "infercnv-analysis"
    new_skill.mkdir(parents=True)
    (new_skill / "SKILL.md").write_text("# inferCNV analysis\n", encoding="utf-8")
    (management / "scratch.txt").write_text("management-only", encoding="utf-8")

    result = profiles.publish_management_workspace_changes(
        profile,
        management,
        previous_snapshot=before,
    )

    assert result["profile_changed"] is True
    assert result["changed_paths"] == [
        "TOOLS.md",
        "skills/infercnv-analysis/SKILL.md",
    ]
    assert result["profile_changes"] == [
        {"path": "TOOLS.md", "change": "modified", "scope": "config"},
        {
            "path": "skills/infercnv-analysis/SKILL.md",
            "change": "added",
            "scope": "skills",
            "skill_id": "infercnv-analysis",
        },
    ]
    assert (source / "TOOLS.md").read_text(encoding="utf-8") == "R 4.5.0\ninfercnv 1.26.0\n"
    assert (source / "skills" / "infercnv-analysis" / "SKILL.md").is_file()
    assert not (source / "scratch.txt").exists()
    backup = Path(result["backup_path"])
    assert (backup / "TOOLS.md").read_text(encoding="utf-8") == "old environment facts"

    unchanged = profiles.publish_management_workspace_changes(
        profile,
        management,
        previous_snapshot=result["snapshot"],
    )
    assert unchanged["profile_changed"] is False
    assert unchanged["profile_changes"] == []

    (source / "TOOLS.md").write_text("updated in the Profile editor", encoding="utf-8")
    (management / "skills" / "stale").mkdir(parents=True)
    (management / "skills" / "stale" / "SKILL.md").write_text("stale", encoding="utf-8")
    profiles.refresh_management_workspace(profile, management)
    assert (management / "TOOLS.md").read_text(encoding="utf-8") == "updated in the Profile editor"
    assert not (management / "skills" / "stale").exists()


def test_project_workspace_diff_reports_files_skills_and_environment(tmp_path):
    worker, profiles, source = _setup(tmp_path)
    (source / "MEMORY.md").write_text("baseline memory", encoding="utf-8")
    profile = profiles.get_profile(legacy_profile_id(worker.id))
    assert profile is not None
    project_workspace = tmp_path / "project-instance-workspace"
    profiles.materialize_instance_workspace(profile, project_workspace)
    profiles.record_sync_receipt(
        profile,
        project_workspace,
        items=("config", "skills", "environment"),
        environment_version_id=profile.environment_version_id,
    )

    (project_workspace / "MEMORY.md").write_text(
        "project learned an inferCNV convention",
        encoding="utf-8",
    )
    new_skill = project_workspace / "skills" / "infercnv-guide"
    new_skill.mkdir(parents=True)
    (new_skill / "SKILL.md").write_text("# inferCNV guide\n", encoding="utf-8")
    profiles.mark_environment_dirty(
        project_workspace,
        changes=[{"tool": "run_shell", "summary": "Installed infercnv 1.26.0"}],
    )

    status = profiles.workspace_sync_status(profile, project_workspace)
    assert status["project_modified"] is True
    assert status["project_config_modified"] is True
    assert status["project_skills_modified"] is True
    assert status["workspace_state"] == "project_modified"
    assert status["local_config_changes"] == [
        {"path": "MEMORY.md", "change": "modified", "scope": "config"}
    ]
    assert {
        row.get("skill_id") for row in status["local_skill_changes"]
    } == {"infercnv-guide"}
    assert profiles.read_environment_dirty(project_workspace)["modified"] is True

    promoted = profiles.promote_instance_workspace(
        profile,
        project_workspace,
        promote_config=True,
        promote_skills=True,
    )
    assert promoted["project_modified"] is False
    assert (source / "MEMORY.md").read_text(encoding="utf-8") == (
        "project learned an inferCNV convention"
    )
    assert (source / "skills" / "infercnv-guide" / "SKILL.md").is_file()
    profiles.clear_environment_dirty(project_workspace)
    assert profiles.read_environment_dirty(project_workspace) == {}


def test_profile_environment_sync_binds_latest_image_and_exact_package_lock(tmp_path):
    worker, profiles, _source = _setup(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    instances = ProjectSpecialistInstanceRegistry()
    contexts = SpecialistInstanceContextService()
    system = SpecialistSystemService(
        profile_registry=profiles,
        instance_registry=instances,
        context_service=contexts,
    )
    instance = system.create_instance(
        project_path=str(project),
        profile_id=legacy_profile_id(worker.id),
    )
    assert instance.environment_version_id == "biolab_specialist_robin:v4"

    environment, updated, locked = system.sync_profile_environment(
        project_path=str(project),
        instance_id=instance.instance_id,
        image_ref="biolab_specialist_robin:v5",
        packages=[
            {
                "package_name": "seurat",
                "package_type": "r",
                "version": "5.3.0",
            }
        ],
        actor_id="test-user",
    )

    assert updated.environment_version_id == "biolab_specialist_robin:v5"
    assert updated.package_environment_version_id == environment.environment_version_id
    assert locked[0]["version"] == "5.3.0"
    state = system.get_package_state(
        project_path=str(project),
        instance_id=instance.instance_id,
    )
    assert state["current_environment"]["image_ref"] == "biolab_specialist_robin:v5"
    assert state["environments"][0]["lock"][0]["package_name"] == "seurat"
    sync_status = system.get_profile_sync_status(
        project_path=str(project),
        instance_id=instance.instance_id,
    )
    assert sync_status["last_sync_at"]
    assert sync_status["last_sync_items"] == ["environment"]
    assert sync_status["last_sync_item_status"]["environment"][
        "environment_version_id"
    ] == "biolab_specialist_robin:v5"
