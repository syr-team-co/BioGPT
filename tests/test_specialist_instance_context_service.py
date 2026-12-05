from __future__ import annotations

import json
from pathlib import Path

from backend.services.specialist.domain import (
    ProjectSpecialistInstance,
    SpecialistProfile,
)
from backend.services.specialist.instance_context_service import (
    SpecialistInstanceContextService,
)


def _instance(tmp_path: Path, instance_id: str) -> ProjectSpecialistInstance:
    workspace = tmp_path / instance_id / "workspace"
    workspace.mkdir(parents=True)
    return ProjectSpecialistInstance(
        instance_id=instance_id,
        profile_id="sp_legacy_229",
        project_path=str(tmp_path),
        workspace_path=str(workspace),
        container_name=f"specialist_{instance_id}",
        specialist_name="Robin",
        specialist_type="Bioinformatics",
        persona_prompt="You are Robin.",
        roster_entry_id=f"slot-{instance_id[-1]}",
        legacy_worker_id=229,
    )


def _profile() -> SpecialistProfile:
    return SpecialistProfile(
        profile_id="sp_legacy_229",
        name="Robin",
        specialist_type="Bioinformatics",
        persona_prompt="You are Robin.",
        legacy_worker_id=229,
        source_kind="legacy_worker",
    )


def test_instance_package_ledgers_are_isolated(tmp_path):
    service = SpecialistInstanceContextService()
    first = _instance(tmp_path, "spi_1111111111111111")
    second = _instance(tmp_path, "spi_2222222222222222")
    service.initialize_instance(first, _profile())
    service.initialize_instance(second, _profile())

    service.record_package(
        first,
        package_name="scanpy",
        package_type="python",
        version="1.10.0",
        source="runtime_install",
    )
    service.record_package(
        first,
        package_name="scanpy",
        package_type="python",
        version="1.10.0",
        source="runtime_reuse",
    )
    service.record_package(
        second,
        package_name="seurat",
        package_type="r",
        version="5.0.0",
        source="runtime_install",
    )

    first_packages = service.list_packages(first)
    second_packages = service.list_packages(second)

    assert [(row.package_name, row.usage_count) for row in first_packages] == [
        ("scanpy", 2)
    ]
    assert [row.package_name for row in second_packages] == ["seurat"]
    assert "seurat" not in service.build_package_context_blocks(first)[1].lower()
    assert "scanpy" not in service.build_package_context_blocks(second)[1].lower()


def test_instance_context_snapshots_profile_origin_and_local_skills(tmp_path, monkeypatch):
    service = SpecialistInstanceContextService()
    instance = _instance(tmp_path, "spi_3333333333333333")
    skill_dir = Path(instance.workspace_path) / "skills" / "qc"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.json").write_text(
        json.dumps(
            {
                "id": "qc",
                "display_name": "Project QC",
                "description": "Inspect project-specific QC.",
            }
        ),
        encoding="utf-8",
    )
    (skill_dir / "prompt.md").write_text("Check the project matrix.", encoding="utf-8")
    monkeypatch.setattr(
        "backend.services.specialist.instance_context_service.load_worker_skill_records",
        lambda **_kwargs: [],
    )

    snapshot = service.initialize_instance(instance, _profile())
    selected = service.select_reference_skill_records(instance)
    summary = service.get_context_summary(instance)

    assert snapshot["inheritance_mode"] == "snapshot"
    assert snapshot["profile_id"] == "sp_legacy_229"
    assert selected[0]["id"] == "qc"
    assert "Check the project matrix." in selected[0]["reference_section_text"]
    assert summary["skills_count"] == 1


def test_instance_skill_playbook_lists_inventory_and_filters_runtime_selection(
    tmp_path,
    monkeypatch,
):
    service = SpecialistInstanceContextService()
    instance = _instance(tmp_path, "spi_6666666666666666")
    skills_root = Path(instance.workspace_path) / "skills"
    for skill_id, title in (("qc", "Project QC"), ("report", "Project Report")):
        skill_dir = skills_root / skill_id
        skill_dir.mkdir(parents=True)
        (skill_dir / "skill.json").write_text(
            json.dumps(
                {
                    "id": skill_id,
                    "display_name": title,
                    "description": f"Use {skill_id} instructions.",
                }
            ),
            encoding="utf-8",
        )
        (skill_dir / "prompt.md").write_text(
            f"Follow the {skill_id} workflow.",
            encoding="utf-8",
        )
    monkeypatch.setattr(
        "backend.services.specialist.instance_context_service.load_worker_skill_records",
        lambda **_kwargs: [],
    )

    planning_prompt = service.build_skill_usage_prompt(instance)
    runtime_prompt = service.build_skill_usage_prompt(instance, skill_ids=["report"])

    assert '"display_name": "Project QC"' in planning_prompt
    assert '"display_name": "Project Report"' in planning_prompt
    assert '"display_name": "Project Report"' in runtime_prompt
    assert '"display_name": "Project QC"' not in runtime_prompt
    assert "/workspace/skills/report/prompt.md" in runtime_prompt
    assert "Follow the report workflow." not in runtime_prompt
    assert "Follow the qc workflow." not in runtime_prompt


def test_package_ledger_rejects_cross_instance_payload(tmp_path):
    service = SpecialistInstanceContextService()
    instance = _instance(tmp_path, "spi_4444444444444444")
    service.initialize_instance(instance, _profile())
    ledger = service.packages_file(instance)
    payload = json.loads(ledger.read_text(encoding="utf-8"))
    payload["instance_id"] = "spi_5555555555555555"
    ledger.write_text(json.dumps(payload), encoding="utf-8")

    try:
        service.list_packages(instance)
    except ValueError as exc:
        assert "does not belong" in str(exc)
    else:
        raise AssertionError("cross-instance package ledger was accepted")
