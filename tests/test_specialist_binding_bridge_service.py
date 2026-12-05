from __future__ import annotations

from types import SimpleNamespace

from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.specialist import legacy_binding_bridge_service as bridge
from backend.services.specialist.domain import ProjectSpecialistInstance


def test_bridge_persists_specialist_ids_on_roster_and_node(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(
        str(project),
        {
            "team_roster": [
                {
                    "roster_entry_id": "rw_slot_a",
                    "worker_id": 229,
                    "worker_name": "Robin",
                    "worker_type": "Bioinformatics",
                }
            ],
            "nodes": [
                {
                    "id": "task_1",
                    "selected_roster_entry_id": "rw_slot_a",
                    "selected_worker_id": 229,
                }
            ],
        },
    )
    calls = []

    class FakeSystem:
        @staticmethod
        def ensure_instance(**kwargs):
            calls.append(kwargs)
            return ProjectSpecialistInstance(
                instance_id="spi_0123456789abcdef",
                profile_id="sp_legacy_229",
                project_path=str(project.resolve()),
                workspace_path=str(project / ".biolab" / "specialists" / "instances" / "spi_0123456789abcdef" / "workspace"),
                container_name="specialist_spi_0123456789abcdef",
                specialist_name="Robin",
                specialist_type="Bioinformatics",
                persona_prompt="You are Robin.",
                roster_entry_id="rw_slot_a",
                legacy_worker_id=229,
            )

    monkeypatch.setattr(bridge, "_get_specialist_system", lambda: FakeSystem())
    worker = SimpleNamespace(
        id=229,
        worker_name="Robin",
        worker_type="Bioinformatics",
        persona_prompt="You are Robin.",
    )

    instance = bridge.ensure_legacy_worker_project_instance(
        project_path=str(project),
        worker_record=worker,
        roster_entry_id="rw_slot_a",
        task_id="task_1",
    )
    plan = load_plan_json(str(project)) or {}

    assert instance.instance_id == "spi_0123456789abcdef"
    assert calls[0]["profile_id"] == "sp_legacy_229"
    assert calls[0]["roster_entry_id"] == "rw_slot_a"
    assert plan["team_roster"][0]["specialist_profile_id"] == "sp_legacy_229"
    assert plan["team_roster"][0]["specialist_instance_id"] == "spi_0123456789abcdef"
    assert plan["nodes"][0]["selected_specialist_profile_id"] == "sp_legacy_229"
    assert plan["nodes"][0]["selected_specialist_instance_id"] == "spi_0123456789abcdef"


def test_bridge_creates_deterministic_roster_slot_for_unbound_worker(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    save_plan_json(str(project), {"team_roster": [], "nodes": [{"id": "task_1"}]})

    class FakeSystem:
        @staticmethod
        def ensure_instance(**kwargs):
            roster_entry_id = kwargs["roster_entry_id"]
            return ProjectSpecialistInstance(
                instance_id="spi_fedcba9876543210",
                profile_id="sp_legacy_229",
                project_path=str(project.resolve()),
                workspace_path=str(project / "workspace"),
                container_name="specialist_spi_fedcba9876543210",
                specialist_name="Robin",
                specialist_type="Bioinformatics",
                persona_prompt="You are Robin.",
                roster_entry_id=roster_entry_id,
                legacy_worker_id=229,
            )

    monkeypatch.setattr(bridge, "_get_specialist_system", lambda: FakeSystem())
    worker = SimpleNamespace(
        id=229,
        worker_name="Robin",
        worker_type="Bioinformatics",
        persona_prompt="You are Robin.",
    )

    bridge.ensure_legacy_worker_project_instance(
        project_path=str(project),
        worker_record=worker,
        task_id="task_1",
    )
    first_plan = load_plan_json(str(project)) or {}
    first_roster_id = first_plan["team_roster"][0]["roster_entry_id"]
    bridge.ensure_legacy_worker_project_instance(
        project_path=str(project),
        worker_record=worker,
        task_id="task_1",
    )
    second_plan = load_plan_json(str(project)) or {}

    assert first_roster_id.startswith("rw_sp_")
    assert second_plan["team_roster"][0]["roster_entry_id"] == first_roster_id
    assert len(second_plan["team_roster"]) == 1
