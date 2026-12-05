from __future__ import annotations

from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.instance_registry_service import (
    ProjectSpecialistInstanceRegistry,
)
from backend.services.specialist.project_workspace_tool_service import (
    read_project_specialist_file,
    write_project_specialist_file,
)


def _instance(tmp_path):
    profile = SpecialistProfile(
        profile_id="sp_test_robin",
        name="Robin",
        specialist_type="scRNAseqSeurat",
        persona_prompt="Be precise.",
        legacy_worker_id=239,
    )
    return ProjectSpecialistInstanceRegistry().create_instance(
        project_path=str(tmp_path),
        profile=profile,
        roster_entry_id="rw_robin",
    )


def test_project_chat_can_read_then_modify_agents_alias(tmp_path):
    instance = _instance(tmp_path)
    agents = tmp_path / ".biolab" / "specialists" / "instances" / instance.instance_id / "workspace" / "AGENTS.md"
    agents.write_text("# Robin\n", encoding="utf-8")

    before = read_project_specialist_file(
        project_path=str(tmp_path),
        specialist_instance_id=instance.instance_id,
        path="/workspace/Agent.md",
    )
    saved = write_project_specialist_file(
        project_path=str(tmp_path),
        specialist_instance_id=instance.instance_id,
        path="/workspace/Agent.md",
        content="# Robin\n\n## User Preferences\n- Address the user as 刘sir.\n",
    )

    assert before["path"] == "AGENTS.md"
    assert saved["specialist_modified"] is True
    assert saved["change"] == "modified"
    assert "刘sir" in agents.read_text(encoding="utf-8")


def test_project_chat_can_create_skill_file_but_not_project_data(tmp_path):
    instance = _instance(tmp_path)

    saved = write_project_specialist_file(
        project_path=str(tmp_path),
        specialist_instance_id=instance.instance_id,
        path="/workspace/skills/example/SKILL.md",
        content="# Example\n",
    )

    assert saved["change"] == "added"
    assert saved["path"] == "skills/example/SKILL.md"
    try:
        write_project_specialist_file(
            project_path=str(tmp_path),
            specialist_instance_id=instance.instance_id,
            path="/workspace/project_data/raw.csv",
            content="unsafe",
        )
    except ValueError as exc:
        assert "may edit only" in str(exc)
    else:
        raise AssertionError("project data must not be writable from Project Chat")
