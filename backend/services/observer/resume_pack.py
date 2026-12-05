from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Iterable

_TASK_PRIORITY = {
    "blocked": 0,
    "failed": 1,
    "awaiting_confirmation": 2,
    "ready": 3,
    "running": 4,
    "queued": 5,
    "proposed": 6,
    "succeeded": 7,
    "cancelled": 8,
}

_TASK_FIELDS = (
    "task_id",
    "title",
    "objective",
    "instruction",
    "status",
    "task_version",
    "confirmation_required",
    "confirmation_status",
    "dependencies",
    "completion_criteria",
    "block_conditions",
    "expected_outputs",
    "inputs",
    "output_dir",
    "output_files",
    "artifact_ids",
    "attempt_count",
    "error",
    "blocked_reason",
    "result_summary",
    "binding_id",
    "binding_version",
    "gateway_session_id",
    "specialist_profile_id",
    "specialist_instance_id",
    "worker_id",
    "worker_name",
    "worker_type",
    "roster_entry_id",
    "selected_roster_entry_id",
    "persona_prompt",
    "execution_mode",
    "execution_session_mode",
    "run_id",
    "dispatch_id",
    "execution_session_id",
    "created_at",
    "updated_at",
    "last_event_id",
    "last_event_sequence",
)

_DECISION_FIELDS = (
    "decision_id",
    "decision_type",
    "summary",
    "rationale",
    "actor_id",
    "task_id",
    "alternatives",
    "recorded_at",
    "last_event_sequence",
)

_ARTIFACT_FIELDS = (
    "artifact_id",
    "path",
    "name",
    "extension",
    "task_id",
    "execution_session_id",
    "exists",
    "size_bytes",
    "modified_at_ns",
    "created_at",
    "updated_at",
    "last_event_sequence",
)

_EXECUTION_SESSION_FIELDS = (
    "session_id",
    "task_id",
    "status",
    "worker_id",
    "specialist_instance_id",
    "language",
    "current_step_id",
    "steps_started",
    "steps_succeeded",
    "steps_failed",
    "restart_count",
    "last_step",
    "created_at",
    "updated_at",
    "last_event_id",
    "last_event_type",
    "last_event_sequence",
)

_SPECIALIST_FIELDS = (
    "specialist_instance_id",
    "specialist_profile_id",
    "worker_id",
    "worker_name",
    "worker_type",
    "last_session_id",
    "active_runtime_id",
    "last_runtime_id",
    "runtime_status",
    "runtime_generation",
    "runtime_health",
    "container_id",
    "runtime_session_id",
    "binding_count",
    "created_at",
    "updated_at",
    "last_event_sequence",
)

_RUNTIME_FIELDS = (
    "runtime_id",
    "runtime_kind",
    "backend",
    "status",
    "runtime_version",
    "generation",
    "session_id",
    "session_type",
    "specialist_instance_id",
    "specialist_profile_id",
    "worker_id",
    "resource",
    "health",
    "session_sync_status",
    "session_version",
    "last_error",
    "started_at",
    "stopped_at",
    "created_at",
    "updated_at",
    "last_event_id",
    "last_event_type",
    "last_event_sequence",
)

_BINDING_FIELDS = (
    "session_id",
    "source",
    "channel_id",
    "conversation_id",
    "binding_id",
    "binding_version",
    "binding_source",
    "binding_status",
    "resolution_status",
    "roster_entry_id",
    "specialist_profile_id",
    "specialist_instance_id",
    "worker_id",
    "worker_name",
    "worker_type",
    "created_at",
    "updated_at",
    "last_event_sequence",
)


def _bounded_limit(value: int, *, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(parsed, maximum))


def _snapshot(source: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    return {
        field: deepcopy(source[field])
        for field in fields
        if field in source and source[field] is not None
    }


def _newest_first(rows: Iterable[dict[str, Any]], *, id_field: str) -> list[dict[str, Any]]:
    return sorted(
        (dict(row) for row in rows if isinstance(row, dict)),
        key=lambda row: (
            int(row.get("last_event_sequence") or 0),
            str(row.get("updated_at") or row.get("recorded_at") or ""),
            str(row.get(id_field) or ""),
        ),
        reverse=True,
    )


class ResumePackBuilder:
    """Build a compact, deterministic recovery view from one Observer projection."""

    schema = "syrbiogpt.observer.resume-pack.v1"

    def build(
        self,
        state: dict[str, Any],
        *,
        max_tasks: int = 30,
        max_decisions: int = 20,
        max_artifacts: int = 30,
        max_sessions: int = 12,
        max_failures: int = 12,
    ) -> dict[str, Any]:
        limits = {
            "tasks": _bounded_limit(max_tasks, default=30, maximum=200),
            "decisions": _bounded_limit(max_decisions, default=20, maximum=100),
            "artifacts": _bounded_limit(max_artifacts, default=30, maximum=200),
            "sessions": _bounded_limit(max_sessions, default=12, maximum=100),
            "failures": _bounded_limit(max_failures, default=12, maximum=100),
        }
        project_id = str(state.get("project_id") or "").strip()
        project_path = str(state.get("project_path") or "").strip()
        revision = int(state.get("revision") or 0)
        project = dict(state.get("project") or {})

        all_tasks = _newest_first(
            (state.get("tasks") or {}).values(),
            id_field="task_id",
        )
        all_tasks.sort(
            key=lambda row: _TASK_PRIORITY.get(
                str(row.get("status") or "").strip().lower(), 99
            )
        )
        selected_tasks = all_tasks[: limits["tasks"]]
        task_snapshots = [_snapshot(row, _TASK_FIELDS) for row in selected_tasks]
        task_groups: dict[str, list[str]] = {}
        for task in task_snapshots:
            status = str(task.get("status") or "unknown").strip().lower() or "unknown"
            task_groups.setdefault(status, []).append(str(task.get("task_id") or ""))

        decisions = [
            _snapshot(row, _DECISION_FIELDS)
            for row in _newest_first(
                (state.get("decisions") or {}).values(), id_field="decision_id"
            )[: limits["decisions"]]
        ]
        artifacts = [
            _snapshot(row, _ARTIFACT_FIELDS)
            for row in _newest_first(
                (state.get("artifacts") or {}).values(), id_field="artifact_id"
            )[: limits["artifacts"]]
        ]

        selected_task_ids = {
            str(task.get("task_id") or "").strip()
            for task in task_snapshots
            if str(task.get("task_id") or "").strip()
        }
        linked_execution_session_ids = {
            str(task.get("execution_session_id") or "").strip()
            for task in task_snapshots
            if str(task.get("execution_session_id") or "").strip()
        }
        execution_sessions = _newest_first(
            (state.get("execution_sessions") or {}).values(), id_field="session_id"
        )
        execution_sessions.sort(
            key=lambda row: (
                0
                if str(row.get("session_id") or "") in linked_execution_session_ids
                or str(row.get("task_id") or "") in selected_task_ids
                else 1
            )
        )
        execution_session_snapshots = [
            _snapshot(row, _EXECUTION_SESSION_FIELDS)
            for row in execution_sessions[: limits["sessions"]]
        ]

        bindings = _newest_first(
            (state.get("gateway_sessions") or {}).values(), id_field="session_id"
        )
        current_bindings = [
            row
            for row in bindings
            if str(row.get("binding_status") or "active").strip().lower() != "revoked"
        ][: limits["sessions"]]
        binding_snapshots = [_snapshot(row, _BINDING_FIELDS) for row in current_bindings]

        runtimes = _newest_first(
            (state.get("runtimes") or {}).values(), id_field="runtime_id"
        )
        runtime_snapshots = [
            _snapshot(row, _RUNTIME_FIELDS)
            for row in runtimes[: limits["sessions"]]
        ]

        relevant_specialist_ids = {
            str(row.get("specialist_instance_id") or "").strip()
            for row in [
                *task_snapshots,
                *execution_session_snapshots,
                *binding_snapshots,
                *runtime_snapshots,
            ]
            if str(row.get("specialist_instance_id") or "").strip()
        }
        specialists = _newest_first(
            (state.get("specialists") or {}).values(),
            id_field="specialist_instance_id",
        )
        specialists.sort(
            key=lambda row: (
                0
                if str(row.get("specialist_instance_id") or "")
                in relevant_specialist_ids
                else 1
            )
        )
        specialist_snapshots = [
            _snapshot(row, _SPECIALIST_FIELDS)
            for row in specialists[: limits["sessions"]]
        ]

        recent_failures = [
            deepcopy(row)
            for row in reversed(list(state.get("recent_failures") or []))
            if isinstance(row, dict)
        ][: limits["failures"]]
        recovery = self._build_recovery(
            project=project,
            tasks=task_snapshots,
            task_status_counts=dict(state.get("task_status_counts") or {}),
            decisions=decisions,
            artifacts=artifacts,
            bindings=binding_snapshots,
            execution_sessions=execution_session_snapshots,
            revision=revision,
        )

        pack_seed = json.dumps(
            {
                "project_id": project_id,
                "project_path": project_path,
                "revision": revision,
                "limits": limits,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        pack_id = "rpk_" + hashlib.sha256(pack_seed.encode("utf-8")).hexdigest()[:20]
        return {
            "schema": self.schema,
            "pack_id": pack_id,
            "project_id": project_id,
            "project_path": project_path,
            "observer_revision": revision,
            "as_of": state.get("updated_at"),
            "source": {
                "projection_schema": state.get("schema"),
                "revision": revision,
                "event_count": int(state.get("event_count") or 0),
                "last_event": deepcopy(state.get("last_event")),
            },
            "project": {
                "status": project.get("status"),
                "objective": project.get("objective"),
                "objective_status": project.get("objective_status"),
                "constraints": list(project.get("constraints") or []),
                "progress": deepcopy(project.get("progress") or {}),
            },
            "task_status_counts": deepcopy(state.get("task_status_counts") or {}),
            "tasks": task_snapshots,
            "task_groups": task_groups,
            "decisions": decisions,
            "artifacts": artifacts,
            "specialists": specialist_snapshots,
            "runtimes": runtime_snapshots,
            "bindings": binding_snapshots,
            "execution_sessions": execution_session_snapshots,
            "recent_failures": recent_failures,
            "recovery": recovery,
            "truncation": {
                "tasks": {"included": len(task_snapshots), "total": len(all_tasks)},
                "decisions": {
                    "included": len(decisions),
                    "total": len(state.get("decisions") or {}),
                },
                "artifacts": {
                    "included": len(artifacts),
                    "total": len(state.get("artifacts") or {}),
                },
                "execution_sessions": {
                    "included": len(execution_session_snapshots),
                    "total": len(state.get("execution_sessions") or {}),
                },
                "runtimes": {
                    "included": len(runtime_snapshots),
                    "total": len(state.get("runtimes") or {}),
                },
            },
        }

    @staticmethod
    def _build_recovery(
        *,
        project: dict[str, Any],
        tasks: list[dict[str, Any]],
        task_status_counts: dict[str, int],
        decisions: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
        bindings: list[dict[str, Any]],
        execution_sessions: list[dict[str, Any]],
        revision: int,
    ) -> dict[str, Any]:
        by_status: dict[str, list[dict[str, Any]]] = {}
        for task in tasks:
            status = str(task.get("status") or "unknown").strip().lower() or "unknown"
            by_status.setdefault(status, []).append(task)

        actions: list[dict[str, Any]] = []
        objective_status = str(project.get("objective_status") or "unset").strip().lower()
        if objective_status != "confirmed":
            actions.append(
                {
                    "action": "confirm_project_objective",
                    "label": "Confirm the project objective and constraints",
                    "reason": "A durable recovery point needs a confirmed objective.",
                }
            )

        action_specs = (
            ("blocked", "resolve_blocked_task", "Resolve the blocked task"),
            ("failed", "inspect_failed_task", "Inspect and recover the failed task"),
            ("awaiting_confirmation", "confirm_task", "Review and confirm the next task"),
            ("ready", "dispatch_task", "Dispatch the confirmed task"),
            ("running", "inspect_running_session", "Continue the running execution session"),
            ("queued", "monitor_queued_task", "Inspect the queued task and its dispatch"),
            ("proposed", "review_proposed_task", "Review the proposed task"),
        )
        for status, action, label in action_specs:
            for task in by_status.get(status, [])[:3]:
                actions.append(
                    {
                        "action": action,
                        "label": label,
                        "reason": f"Task is currently {status}.",
                        "task_id": task.get("task_id"),
                        "execution_session_id": task.get("execution_session_id"),
                        "task_version": task.get("task_version"),
                    }
                )

        if not actions:
            total_tasks = sum(int(value or 0) for value in task_status_counts.values())
            if total_tasks and int(task_status_counts.get("succeeded") or 0) == total_tasks:
                actions.append(
                    {
                        "action": "review_project_results",
                        "label": "Review the completed project results",
                        "reason": "All included tasks are complete.",
                    }
                )
            else:
                actions.append(
                    {
                        "action": "define_next_task",
                        "label": "Define the next project task",
                        "reason": "Observer has no actionable task yet.",
                    }
                )

        warnings: list[dict[str, Any]] = []
        missing_artifacts = [
            str(row.get("path") or row.get("artifact_id") or "")
            for row in artifacts
            if row.get("exists") is False
        ]
        if missing_artifacts:
            warnings.append(
                {
                    "code": "missing_artifacts",
                    "message": "Some recorded artifacts are no longer present.",
                    "items": missing_artifacts[:10],
                }
            )
        known_session_ids = {
            str(row.get("session_id") or "").strip()
            for row in execution_sessions
            if str(row.get("session_id") or "").strip()
        }
        running_without_session = [
            str(task.get("task_id") or "")
            for task in by_status.get("running", [])
            if not str(task.get("execution_session_id") or "").strip()
            or str(task.get("execution_session_id") or "").strip()
            not in known_session_ids
        ]
        if running_without_session:
            warnings.append(
                {
                    "code": "running_task_without_observed_session",
                    "message": "A running task has no matching observed execution session.",
                    "items": running_without_session,
                }
            )

        recommended = actions[0]
        state_by_action = {
            "confirm_project_objective": "needs_objective_confirmation",
            "confirm_task": "needs_task_confirmation",
            "resolve_blocked_task": "blocked",
            "inspect_failed_task": "failed",
            "dispatch_task": "ready_to_dispatch",
            "inspect_running_session": "in_progress",
            "monitor_queued_task": "in_progress",
            "review_proposed_task": "needs_task_review",
            "review_project_results": "completed",
            "define_next_task": "needs_next_task",
        }
        has_recoverable_facts = bool(
            revision
            and (
                project.get("objective")
                or tasks
                or decisions
                or artifacts
                or bindings
                or execution_sessions
            )
        )
        return {
            "state": state_by_action.get(str(recommended.get("action") or ""), "idle"),
            "can_resume_without_chat_history": has_recoverable_facts,
            "recommended_action": recommended,
            "actions": actions,
            "warnings": warnings,
        }
