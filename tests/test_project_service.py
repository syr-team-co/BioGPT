from __future__ import annotations

from types import SimpleNamespace

from backend.services.project.project_service import ProjectService
from backend.services.project.project_store import ProjectStore


class FakeObserver:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.project = {
            "status": "running",
            "objective": "Finish a reproducible complex project",
            "objective_status": "confirmed",
            "constraints": ["human confirmation"],
            "progress": {"total": 4, "completed": 1, "running": 1, "percent": 25},
        }
        self.task_rows = {
            "task_decide": {
                "task_id": "task_decide",
                "title": "Approve data source",
                "status": "awaiting_confirmation",
                "task_version": 2,
                "last_event_sequence": 4,
            },
            "task_run": {
                "task_id": "task_run",
                "title": "Run analysis",
                "status": "running",
                "last_event_sequence": 6,
            },
            "task_done": {
                "task_id": "task_done",
                "title": "Collect inputs",
                "status": "succeeded",
                "summary": "Inputs verified",
                "last_event_sequence": 3,
            },
        }

    def state(self, project_path, project_id=""):
        self.calls.append(("state", project_path, project_id))
        return {
            "project_id": project_id,
            "project_path": project_path,
            "revision": 8,
            "updated_at": "2026-08-11T00:00:00+00:00",
            "project": self.project,
            "task_status_counts": {
                "awaiting_confirmation": 1,
                "running": 1,
                "succeeded": 1,
            },
            "tasks": self.task_rows,
            "artifacts": {
                "art_1": {
                    "artifact_id": "art_1",
                    "task_id": "task_done",
                    "path": "results/report.html",
                    "last_event_sequence": 5,
                }
            },
            "decisions": {"dec_1": {"decision_id": "dec_1", "summary": "Use source A"}},
            "execution_sessions": {"ses_1": {"session_id": "ses_1", "status": "running"}},
        }

    def timeline(self, _project_path, limit):
        return [
            {"event_id": "obs_1", "event_type": "task.proposed", "sequence": 1},
            {"event_id": "obs_2", "event_type": "task.started", "sequence": 2},
        ][-limit:]

    def project_digest(self, _project_path, **_kwargs):
        return {"health": {"status": "stable", "risk_count": 0}, "summary": "stable"}

    def set_project_objective(self, **kwargs):
        self.calls.append(("objective", kwargs))
        self.project = {
            **self.project,
            "objective": kwargs["objective"],
            "constraints": kwargs["constraints"],
            "objective_status": "confirmed" if kwargs["confirmed"] else "draft",
        }
        return SimpleNamespace(to_dict=lambda: {"event_id": "obs_objective"})

    def confirm_task(self, project_path, task_id, **kwargs):
        self.calls.append(("confirm", project_path, task_id, kwargs))
        self.task_rows[task_id]["status"] = "ready"
        return SimpleNamespace(to_dict=lambda: {"event_id": "obs_confirm"})

    def transition_task(self, project_path, task_id, **kwargs):
        self.calls.append(("transition", project_path, task_id, kwargs))
        self.task_rows[task_id]["status"] = kwargs["status"]
        return SimpleNamespace(to_dict=lambda: {"event_id": "obs_decline"})

    def task(self, _project_path, task_id):
        return self.task_rows.get(task_id)

    def record_decision(self, **kwargs):
        self.calls.append(("decision", kwargs))
        return SimpleNamespace(to_dict=lambda: {"event_id": "obs_decision"})


def _service(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    observer = FakeObserver()
    gateway = SimpleNamespace(
        store=SimpleNamespace(ensure_project_id=lambda _path: "prj_service")
    )
    sessions = SimpleNamespace(list=lambda _path: [{"session_id": "ses_managed"}])
    runtimes = SimpleNamespace(list=lambda _path: [{"runtime_id": "rtm_1"}])
    specialists = SimpleNamespace(
        list_instances=lambda **_kwargs: [
            SimpleNamespace(to_dict=lambda: {"instance_id": "spi_1"})
        ],
        runtime=SimpleNamespace(engine=runtimes),
    )
    service = ProjectService(
        store=ProjectStore(),
        gateway=gateway,
        observer=observer,
        sessions=sessions,
        specialists=specialists,
        runtimes=runtimes,
    )
    return project, service, observer


def test_project_service_builds_one_cross_engine_workspace(tmp_path):
    project, service, _observer = _service(tmp_path)

    workspace = service.workspace(str(project), timeline_limit=10)

    assert workspace["schema"] == "syrbiogpt.project.workspace.v2"
    assert workspace["project"]["objective_status"] == "confirmed"
    assert [row["task_id"] for row in workspace["needs_your_decision"]] == ["task_decide"]
    assert [row["task_id"] for row in workspace["in_progress"]] == ["task_run"]
    assert workspace["execution_records"][0]["artifacts"][0]["artifact_id"] == "art_1"
    assert workspace["timeline"][0]["event_id"] == "obs_2"
    assert workspace["resources"]["counts"] == {
        "specialists": 1,
        "sessions": 1,
        "runtimes": 1,
        "artifacts": 1,
    }
    assert workspace["authority"]["duplicated_execution_state"] is False


def test_project_service_updates_definition_and_task_decisions(tmp_path):
    project, service, observer = _service(tmp_path)
    current = service.get(str(project))

    updated = service.update(
        str(project),
        {
            "name": "Project OS rollout",
            "objective": "Deliver the complete project loop",
            "constraints": ["review before execution"],
            "objective_confirmed": True,
            "expected_metadata_version": current["metadata_version"],
        },
        actor_id="lead",
    )
    confirmed = service.confirm_task(
        str(project),
        "task_decide",
        actor_id="lead",
        expected_task_version=2,
    )
    declined = service.decline_task(
        str(project),
        "task_decide",
        actor_id="lead",
        reason="Use another source",
    )

    assert updated["name"] == "Project OS rollout"
    assert updated["objective"] == "Deliver the complete project loop"
    assert confirmed["event"]["event_id"] == "obs_confirm"
    assert declined["task"]["status"] == "cancelled"
    assert any(call[0] == "objective" for call in observer.calls)
