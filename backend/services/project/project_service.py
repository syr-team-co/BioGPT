from __future__ import annotations

from copy import deepcopy
from typing import Any

from backend.services.project.project_store import ProjectStore

_DECISION_STATUSES = {"proposed", "awaiting_confirmation"}
_ACTIVE_STATUSES = {"ready", "queued", "running", "blocked"}
_OUTCOME_STATUSES = {"succeeded", "failed", "cancelled"}


def _rows(value: Any, *, id_field: str) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        source = list(value.values())
    elif isinstance(value, (list, tuple)):
        source = list(value)
    else:
        return []
    rows = [dict(item) for item in source if isinstance(item, dict)]
    rows.sort(
        key=lambda row: (
            int(row.get("last_event_sequence") or row.get("sequence") or 0),
            str(row.get("updated_at") or row.get("recorded_at") or ""),
            str(row.get(id_field) or ""),
        ),
        reverse=True,
    )
    return rows


class ProjectService:
    """Project product facade over authoritative engine-owned projections."""

    schema = "syrbiogpt.project.workspace.v2"

    def __init__(
        self,
        *,
        store: ProjectStore | None = None,
        gateway: Any | None = None,
        observer: Any | None = None,
        sessions: Any | None = None,
        specialists: Any | None = None,
        runtimes: Any | None = None,
    ) -> None:
        if gateway is None:
            from backend.services.gateway.gateway_engine import worker_gateway

            gateway = worker_gateway
        if observer is None:
            from backend.services.observer.observer_engine import observer_engine

            observer = observer_engine
        if sessions is None:
            from backend.services.session.session_engine import session_engine

            sessions = session_engine
        if specialists is None:
            from backend.services.specialist.specialist_system_service import (
                specialist_system,
            )

            specialists = specialist_system
        self.store = store or ProjectStore()
        self.gateway = gateway
        self.observer = observer
        self.sessions = sessions
        self.specialists = specialists
        self.runtimes = runtimes or specialists.runtime.engine

    def _identity(self, project_path: str) -> str:
        return str(self.gateway.store.ensure_project_id(project_path))

    def get(self, project_path: str) -> dict[str, Any]:
        project_id = self._identity(project_path)
        metadata = self.store.ensure(project_path=project_path, project_id=project_id)
        state = self.observer.state(project_path, project_id=project_id)
        projection = dict(state.get("project") or {})
        return {
            **metadata,
            "objective": projection.get("objective"),
            "objective_status": projection.get("objective_status") or "unset",
            "constraints": list(projection.get("constraints") or []),
            "status": projection.get("status") or "idle",
            "progress": dict(projection.get("progress") or {}),
            "observer_revision": int(state.get("revision") or 0),
            "last_observed_at": state.get("updated_at"),
        }

    def update(
        self,
        project_path: str,
        payload: dict[str, Any],
        *,
        actor_id: str = "user",
    ) -> dict[str, Any]:
        project_id = self._identity(project_path)
        metadata_fields = {
            key: payload[key]
            for key in (
                "name",
                "description",
                "service_scenario",
                "domain_pack",
                "tags",
                "members",
            )
            if key in payload
        }
        if metadata_fields:
            expected = payload.get("expected_metadata_version")
            self.store.update(
                project_path=project_path,
                project_id=project_id,
                changes=metadata_fields,
                expected_version=int(expected) if expected is not None else None,
            )
        if "objective" in payload:
            self.observer.set_project_objective(
                project_path=project_path,
                objective=str(payload.get("objective") or ""),
                constraints=(
                    list(payload.get("constraints") or [])
                    if isinstance(payload.get("constraints"), list)
                    else []
                ),
                confirmed=bool(payload.get("objective_confirmed", False)),
                actor_id=actor_id,
                source="project_service",
                idempotency_key=(
                    str(payload.get("idempotency_key") or "").strip() or None
                ),
            )
        return self.get(project_path)

    def confirm_task(
        self,
        project_path: str,
        task_id: str,
        *,
        actor_id: str,
        reason: str = "",
        expected_task_version: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        project_id = self._identity(project_path)
        event = self.observer.confirm_task(
            project_path,
            task_id,
            project_id=project_id,
            actor_id=actor_id,
            reason=reason,
            expected_task_version=expected_task_version,
            source="project_service",
            idempotency_key=idempotency_key,
        )
        return {
            "event": event.to_dict(),
            "task": self.observer.task(project_path, task_id),
        }

    def decline_task(
        self,
        project_path: str,
        task_id: str,
        *,
        actor_id: str,
        reason: str,
        expected_task_version: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        project_id = self._identity(project_path)
        event = self.observer.transition_task(
            project_path,
            task_id,
            status="cancelled",
            project_id=project_id,
            actor_id=actor_id,
            reason=reason or "Declined from Project Workspace",
            expected_task_version=expected_task_version,
            source="project_service",
            idempotency_key=idempotency_key,
        )
        return {
            "event": event.to_dict(),
            "task": self.observer.task(project_path, task_id),
        }

    def record_decision(
        self,
        project_path: str,
        payload: dict[str, Any],
        *,
        actor_id: str,
    ) -> dict[str, Any]:
        self._identity(project_path)
        event = self.observer.record_decision(
            project_path=project_path,
            decision_type=str(payload.get("decision_type") or "general"),
            summary=str(payload.get("summary") or ""),
            rationale=str(payload.get("rationale") or ""),
            actor_id=actor_id,
            task_id=str(payload.get("task_id") or "").strip() or None,
            alternatives=(
                list(payload.get("alternatives") or [])
                if isinstance(payload.get("alternatives"), list)
                else []
            ),
            source="project_service",
            idempotency_key=(
                str(payload.get("idempotency_key") or "").strip() or None
            ),
        )
        return event.to_dict()

    def workspace(self, project_path: str, *, timeline_limit: int = 30) -> dict[str, Any]:
        project_id = self._identity(project_path)
        metadata = self.store.ensure(project_path=project_path, project_id=project_id)
        state = self.observer.state(project_path, project_id=project_id)
        projection = dict(state.get("project") or {})
        tasks = _rows(state.get("tasks"), id_field="task_id")
        artifacts = _rows(state.get("artifacts"), id_field="artifact_id")
        decisions = _rows(state.get("decisions"), id_field="decision_id")
        observer_sessions = _rows(
            state.get("execution_sessions"), id_field="session_id"
        )
        artifact_by_task: dict[str, list[dict[str, Any]]] = {}
        for artifact in artifacts:
            task_id = str(artifact.get("task_id") or "").strip()
            if task_id:
                artifact_by_task.setdefault(task_id, []).append(artifact)

        proposals = [
            deepcopy(task)
            for task in tasks
            if str(task.get("status") or "").lower() in _DECISION_STATUSES
        ]
        active = [
            deepcopy(task)
            for task in tasks
            if str(task.get("status") or "").lower() in _ACTIVE_STATUSES
        ]
        outcomes: list[dict[str, Any]] = []
        for task in tasks:
            if str(task.get("status") or "").lower() not in _OUTCOME_STATUSES:
                continue
            task_id = str(task.get("task_id") or "")
            outcomes.append(
                {
                    **deepcopy(task),
                    "artifacts": deepcopy(artifact_by_task.get(task_id, [])),
                }
            )

        timeline = list(
            reversed(
                self.observer.timeline(
                    project_path,
                    limit=max(1, min(int(timeline_limit or 30), 100)),
                )
            )
        )
        managed_sessions = self.sessions.list(project_path)
        runtimes = self.runtimes.list(project_path)
        specialist_instances = [
            item.to_dict() if hasattr(item, "to_dict") else dict(item)
            for item in self.specialists.list_instances(project_path=project_path)
        ]
        digest = self.observer.project_digest(
            project_path, project_id=project_id, max_risks=50, max_actions=12
        )

        project = {
            **metadata,
            "objective": projection.get("objective"),
            "objective_status": projection.get("objective_status") or "unset",
            "constraints": list(projection.get("constraints") or []),
            "status": projection.get("status") or "idle",
            "progress": dict(projection.get("progress") or {}),
            "task_status_counts": dict(state.get("task_status_counts") or {}),
            "observer_revision": int(state.get("revision") or 0),
            "last_observed_at": state.get("updated_at"),
        }
        return {
            "schema": self.schema,
            "project": project,
            "needs_your_decision": proposals,
            "in_progress": active,
            "recent_outcomes": outcomes[:20],
            "execution_records": outcomes,
            "artifacts": artifacts[:50],
            "decisions": decisions[:30],
            "timeline": timeline,
            "health": digest,
            "resources": {
                "specialists": specialist_instances,
                "sessions": managed_sessions,
                "observer_sessions": observer_sessions,
                "runtimes": runtimes,
                "counts": {
                    "specialists": len(specialist_instances),
                    "sessions": len(managed_sessions),
                    "runtimes": len(runtimes),
                    "artifacts": len(artifacts),
                },
            },
            "authority": {
                "project_metadata": "project_service",
                "tasks_and_decisions": "observer_engine",
                "sessions": "session_engine",
                "runtimes": "runtime_engine",
                "specialists": "specialist_system",
                "duplicated_execution_state": False,
            },
        }


project_service = ProjectService()
