from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime
from typing import Any, Iterable


_SEVERITY_RANK = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
    "info": 0,
}

_ACTIVE_SESSION_STATUSES = {
    "created",
    "idle",
    "ready",
    "running",
    "recoverable",
    "interrupted",
}


def _rows(value: Any, *, id_field: str) -> list[dict[str, Any]]:
    source: Iterable[Any]
    if isinstance(value, dict):
        source = value.values()
    elif isinstance(value, list):
        source = value
    else:
        source = []
    return sorted(
        (dict(row) for row in source if isinstance(row, dict)),
        key=lambda row: (
            int(row.get("last_event_sequence") or row.get("sequence") or 0),
            str(row.get(id_field) or ""),
        ),
        reverse=True,
    )


def _evidence(
    *,
    subject_type: str,
    subject_id: str,
    field: str,
    value: Any,
    row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source = dict(row or {})
    return {
        "source": "observer_projection",
        "subject_type": subject_type,
        "subject_id": subject_id,
        "field": field,
        "value": deepcopy(value),
        "event_id": source.get("last_event_id") or source.get("event_id"),
        "event_sequence": source.get("last_event_sequence") or source.get("sequence"),
        "observed_at": (
            source.get("updated_at")
            or source.get("recorded_at")
            or source.get("occurred_at")
        ),
    }


def _risk_evidence_fingerprint(risk: dict[str, Any]) -> str:
    payload = {
        "code": risk.get("code"),
        "subject": risk.get("subject"),
        "evidence": risk.get("evidence") or [],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return "rev_" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20]


def _timestamp_at_or_after(value: Any, reference: Any) -> bool:
    """Compare ISO timestamps without consulting the wall clock."""

    try:
        left = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        right = datetime.fromisoformat(str(reference or "").replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    try:
        return left >= right
    except TypeError:
        return False


class ProjectDigestBuilder:
    """Create a deterministic, evidence-linked project health digest.

    The builder is deliberately read only. It may recommend a review action, but
    it never changes Observer state and never grants dispatch authority.
    """

    schema = "syrbiogpt.observer.project-digest.v1"
    policy_version = "risk-policy.v1"

    def build(
        self,
        state: dict[str, Any],
        *,
        max_risks: int = 50,
        max_actions: int = 12,
    ) -> dict[str, Any]:
        project = dict(state.get("project") or {})
        tasks = _rows(state.get("tasks"), id_field="task_id")
        artifacts = _rows(state.get("artifacts"), id_field="artifact_id")
        sessions = _rows(state.get("execution_sessions"), id_field="session_id")
        failures = _rows(state.get("recent_failures"), id_field="event_id")
        task_by_id = {
            str(task.get("task_id") or "").strip(): task
            for task in tasks
            if str(task.get("task_id") or "").strip()
        }
        session_by_id = {
            str(session.get("session_id") or "").strip(): session
            for session in sessions
            if str(session.get("session_id") or "").strip()
        }

        risks: list[dict[str, Any]] = []

        def add_risk(
            *,
            code: str,
            category: str,
            severity: str,
            title: str,
            summary: str,
            subject_type: str,
            subject_id: str,
            evidence: list[dict[str, Any]],
            action: str,
            action_label: str,
            blocking: bool = False,
        ) -> None:
            risk_seed = f"{code}|{subject_type}|{subject_id}"
            risks.append(
                {
                    "risk_id": "risk_"
                    + hashlib.sha256(risk_seed.encode("utf-8")).hexdigest()[:20],
                    "code": code,
                    "category": category,
                    "severity": severity,
                    "blocking": bool(blocking),
                    "status": "open",
                    "title": title,
                    "summary": summary,
                    "subject": {"type": subject_type, "id": subject_id},
                    "evidence": evidence,
                    "recommendation": {
                        "action": action,
                        "label": action_label,
                        "reason": summary,
                        "requires_user_confirmation": True,
                        "automatic_dispatch": False,
                    },
                }
            )

        project_id = str(state.get("project_id") or "").strip()
        if str(project.get("objective_status") or "unset").lower() != "confirmed":
            add_risk(
                code="project_objective_unconfirmed",
                category="governance",
                severity="medium",
                title="Project objective is not confirmed",
                summary="Recovery decisions lack a confirmed project objective and constraints.",
                subject_type="project",
                subject_id=project_id,
                evidence=[
                    _evidence(
                        subject_type="project",
                        subject_id=project_id,
                        field="objective_status",
                        value=project.get("objective_status") or "unset",
                    )
                ],
                action="confirm_project_objective",
                action_label="Review and confirm the project objective",
            )

        for task in tasks:
            task_id = str(task.get("task_id") or "").strip()
            if not task_id:
                continue
            status = str(task.get("status") or "").strip().lower()
            task_status_evidence = _evidence(
                subject_type="task",
                subject_id=task_id,
                field="status",
                value=status,
                row=task,
            )
            if status == "blocked":
                reason = str(task.get("blocked_reason") or task.get("error") or "").strip()
                add_risk(
                    code="task_blocked",
                    category="execution",
                    severity="high",
                    title=f"Task {task_id} is blocked",
                    summary=reason or "The task cannot progress until its blocking condition is resolved.",
                    subject_type="task",
                    subject_id=task_id,
                    evidence=[task_status_evidence],
                    action="review_blocked_task",
                    action_label="Review the blocker before continuing",
                    blocking=True,
                )
            elif status == "failed":
                error = str(task.get("error") or "").strip()
                add_risk(
                    code="task_failed",
                    category="execution",
                    severity="high",
                    title=f"Task {task_id} failed",
                    summary=error or "The task failed without a recorded error message.",
                    subject_type="task",
                    subject_id=task_id,
                    evidence=[task_status_evidence],
                    action="inspect_failed_task",
                    action_label="Inspect failure evidence and choose a recovery action",
                    blocking=True,
                )
            elif status == "awaiting_confirmation":
                add_risk(
                    code="task_awaiting_confirmation",
                    category="decision",
                    severity="low",
                    title=f"Task {task_id} needs a decision",
                    summary="The task is waiting for explicit user confirmation.",
                    subject_type="task",
                    subject_id=task_id,
                    evidence=[task_status_evidence],
                    action="review_task_proposal",
                    action_label="Review the task proposal",
                )

            session_id = str(task.get("execution_session_id") or "").strip()
            if status == "running":
                if not session_id or session_id not in session_by_id:
                    add_risk(
                        code="running_task_without_observed_session",
                        category="state_integrity",
                        severity="critical",
                        title=f"Running task {task_id} has no observed session",
                        summary="Observer cannot prove which Execution Session owns the running task.",
                        subject_type="task",
                        subject_id=task_id,
                        evidence=[task_status_evidence],
                        action="reconcile_execution_session",
                        action_label="Reconcile the task with its exact Execution Session",
                        blocking=True,
                    )
                else:
                    session = session_by_id[session_id]
                    session_status = str(session.get("status") or "").strip().lower()
                    if session_status not in _ACTIVE_SESSION_STATUSES:
                        add_risk(
                            code="running_task_session_unavailable",
                            category="state_integrity",
                            severity="critical",
                            title=f"Execution Session {session_id} is unavailable",
                            summary=(
                                f"Task {task_id} is running, but its observed session is "
                                f"{session_status or 'unknown'}."
                            ),
                            subject_type="execution_session",
                            subject_id=session_id,
                            evidence=[
                                task_status_evidence,
                                _evidence(
                                    subject_type="execution_session",
                                    subject_id=session_id,
                                    field="status",
                                    value=session_status or "unknown",
                                    row=session,
                                ),
                            ],
                            action="reconcile_execution_session",
                            action_label="Inspect or recreate the exact Execution Session",
                            blocking=True,
                        )

            if status == "queued" and not str(task.get("dispatch_id") or "").strip():
                add_risk(
                    code="queued_task_without_dispatch",
                    category="state_integrity",
                    severity="high",
                    title=f"Queued task {task_id} has no dispatch record",
                    summary="Observer sees a queued task but cannot link it to a durable Gateway dispatch.",
                    subject_type="task",
                    subject_id=task_id,
                    evidence=[task_status_evidence],
                    action="reconcile_gateway_dispatch",
                    action_label="Reconcile the task with its Gateway dispatch",
                    blocking=True,
                )

            dependencies = [
                str(item).strip()
                for item in task.get("dependencies") or []
                if str(item).strip()
            ]
            unmet = [
                dependency
                for dependency in dependencies
                if str((task_by_id.get(dependency) or {}).get("status") or "")
                != "succeeded"
            ]
            if unmet and status in {"ready", "queued", "running"}:
                add_risk(
                    code="task_dependencies_unmet",
                    category="dependency",
                    severity="high" if status in {"queued", "running"} else "medium",
                    title=f"Task {task_id} has unmet dependencies",
                    summary="Dependencies are not observed as succeeded: " + ", ".join(unmet[:8]),
                    subject_type="task",
                    subject_id=task_id,
                    evidence=[
                        _evidence(
                            subject_type="task",
                            subject_id=task_id,
                            field="dependencies",
                            value=dependencies,
                            row=task,
                        )
                    ],
                    action="review_task_dependencies",
                    action_label="Resolve dependencies before execution",
                    blocking=status in {"queued", "running"},
                )

            if status in {"ready", "running", "failed", "blocked"} and not str(
                task.get("specialist_instance_id") or ""
            ).strip():
                add_risk(
                    code="task_without_specialist",
                    category="binding",
                    severity="high" if status in {"ready", "running"} else "medium",
                    title=f"Task {task_id} has no Specialist instance",
                    summary="A durable recovery action cannot target a concrete Specialist instance.",
                    subject_type="task",
                    subject_id=task_id,
                    evidence=[
                        _evidence(
                            subject_type="task",
                            subject_id=task_id,
                            field="specialist_instance_id",
                            value=None,
                            row=task,
                        )
                    ],
                    action="select_specialist",
                    action_label="Select and verify a Specialist instance",
                    blocking=status in {"ready", "running"},
                )

        for artifact in artifacts:
            if artifact.get("exists") is not False:
                continue
            artifact_id = str(artifact.get("artifact_id") or "").strip()
            path = str(artifact.get("path") or artifact_id).strip()
            add_risk(
                code="artifact_missing",
                category="evidence",
                severity="high",
                title=f"Recorded artifact is missing: {path}",
                summary="Observer has an artifact record, but the referenced file is no longer present.",
                subject_type="artifact",
                subject_id=artifact_id,
                evidence=[
                    _evidence(
                        subject_type="artifact",
                        subject_id=artifact_id,
                        field="exists",
                        value=False,
                        row=artifact,
                    )
                ],
                action="inspect_missing_artifact",
                action_label="Restore the artifact or update its provenance",
                blocking=False,
            )

        failure_counts: dict[str, int] = {}
        latest_failure: dict[str, dict[str, Any]] = {}
        for failure in failures:
            task_id = str(failure.get("task_id") or "").strip()
            if not task_id:
                continue
            failure_counts[task_id] = failure_counts.get(task_id, 0) + 1
            latest_failure.setdefault(task_id, failure)
        for task_id, count in sorted(failure_counts.items()):
            if count < 2:
                continue
            failure = latest_failure[task_id]
            add_risk(
                code="task_failures_repeated",
                category="reliability",
                severity="critical" if count >= 3 else "high",
                title=f"Task {task_id} has repeated failures",
                summary=f"Observer recorded {count} recent failure events for this task.",
                subject_type="task",
                subject_id=task_id,
                evidence=[
                    _evidence(
                        subject_type="task",
                        subject_id=task_id,
                        field="recent_failure_count",
                        value=count,
                        row=failure,
                    )
                ],
                action="review_failure_pattern",
                action_label="Review the failure pattern before retrying",
                blocking=True,
            )

        reviews = {
            str(risk_id): dict(review)
            for risk_id, review in (state.get("risk_reviews") or {}).items()
            if str(risk_id).strip() and isinstance(review, dict)
        }
        escalations = [
            dict(escalation)
            for escalation in (state.get("risk_escalations") or {}).values()
            if isinstance(escalation, dict)
        ]
        open_escalations_by_risk: dict[str, list[dict[str, Any]]] = {}
        for escalation in escalations:
            if str(escalation.get("status") or "open").lower() != "open":
                continue
            risk_id = str(escalation.get("risk_id") or "").strip()
            if risk_id:
                open_escalations_by_risk.setdefault(risk_id, []).append(escalation)

        current_risk_ids: set[str] = set()
        review_counts = {
            "open": 0,
            "acknowledged": 0,
            "snoozed": 0,
            "resolution_pending": 0,
            "reopened": 0,
        }
        effective_at = state.get("updated_at")
        for risk in risks:
            risk_id = str(risk.get("risk_id") or "").strip()
            current_risk_ids.add(risk_id)
            fingerprint = _risk_evidence_fingerprint(risk)
            risk["evidence_fingerprint"] = fingerprint
            review = dict(reviews.get(risk_id) or {})
            status = str(review.get("status") or "open").strip().lower() or "open"
            status_reason = None
            if status == "snoozed":
                snoozed_until = review.get("snoozed_until")
                if snoozed_until and _timestamp_at_or_after(effective_at, snoozed_until):
                    status = "open"
                    status_reason = "snooze_expired_after_new_observer_fact"
            elif status == "resolution_pending":
                reviewed_fingerprint = str(
                    review.get("evidence_fingerprint") or ""
                ).strip()
                if reviewed_fingerprint and reviewed_fingerprint != fingerprint:
                    status = "reopened"
                    status_reason = "risk_evidence_changed"
                else:
                    status_reason = "risk_signal_still_present"
            if status not in review_counts:
                status = "open"
            review_counts[status] += 1
            risk["status"] = status
            risk["notification_suppressed"] = status == "snoozed"
            risk["review"] = {
                "review_version": int(review.get("review_version") or 0),
                "status": status,
                "recorded_status": review.get("status") or "open",
                "actor_id": review.get("actor_id"),
                "reason": review.get("reason"),
                "snoozed_until": review.get("snoozed_until"),
                "updated_at": review.get("updated_at"),
                "status_reason": status_reason,
                "health_signal_active": True,
            }
            risk["escalations"] = sorted(
                [
                    {
                        "escalation_id": escalation.get("escalation_id"),
                        "escalation_version": escalation.get("escalation_version"),
                        "status": escalation.get("status"),
                        "priority": escalation.get("priority"),
                        "assigned_to": escalation.get("assigned_to"),
                        "reason": escalation.get("reason"),
                        "created_at": escalation.get("created_at"),
                        "updated_at": escalation.get("updated_at"),
                    }
                    for escalation in open_escalations_by_risk.get(risk_id, [])
                ],
                key=lambda item: str(item.get("escalation_id") or ""),
            )

        resolved_risks = sorted(
            [
                {
                    "risk_id": risk_id,
                    "status": "resolved",
                    "resolution_source": "deterministic_signal_cleared",
                    "review_version": int(review.get("review_version") or 0),
                    "actor_id": review.get("actor_id"),
                    "reason": review.get("reason"),
                    "reviewed_at": review.get("updated_at"),
                }
                for risk_id, review in reviews.items()
                if risk_id not in current_risk_ids
                and str(review.get("status") or "") == "resolution_pending"
            ],
            key=lambda item: str(item.get("risk_id") or ""),
        )

        risks.sort(
            key=lambda risk: (
                -_SEVERITY_RANK.get(str(risk.get("severity") or ""), 0),
                0 if risk.get("blocking") else 1,
                str(risk.get("code") or ""),
                str((risk.get("subject") or {}).get("id") or ""),
            )
        )
        all_risks = risks
        try:
            risk_limit = max(1, min(int(max_risks), 200))
        except (TypeError, ValueError):
            risk_limit = 50
        risks = all_risks[:risk_limit]

        actions: list[dict[str, Any]] = []
        seen_actions: set[tuple[str, str]] = set()
        for risk in all_risks:
            recommendation = dict(risk.get("recommendation") or {})
            key = (
                str(recommendation.get("action") or ""),
                str((risk.get("subject") or {}).get("id") or ""),
            )
            if key in seen_actions:
                continue
            seen_actions.add(key)
            actions.append(
                {
                    **recommendation,
                    "source_risk_id": risk.get("risk_id"),
                    "subject": deepcopy(risk.get("subject")),
                }
            )

        if not actions and tasks:
            incomplete = [
                task
                for task in tasks
                if str(task.get("status") or "") not in {"succeeded", "cancelled"}
            ]
            if incomplete:
                task = incomplete[0]
                actions.append(
                    {
                        "action": "review_next_project_task",
                        "label": "Review the next observed project task",
                        "reason": "Observer found unfinished work without an active risk signal.",
                        "requires_user_confirmation": True,
                        "automatic_dispatch": False,
                        "subject": {
                            "type": "task",
                            "id": task.get("task_id"),
                        },
                    }
                )
        try:
            action_limit = max(1, min(int(max_actions), 50))
        except (TypeError, ValueError):
            action_limit = 12
        actions = actions[:action_limit]

        severity_counts = {name: 0 for name in _SEVERITY_RANK}
        for risk in all_risks:
            severity = str(risk.get("severity") or "info")
            severity_counts[severity] = severity_counts.get(severity, 0) + 1
        blockers = [risk for risk in all_risks if risk.get("blocking")]
        total_tasks = len(tasks)
        completed_tasks = sum(
            1 for task in tasks if str(task.get("status") or "") == "succeeded"
        )
        has_facts = bool(
            int(state.get("revision") or 0)
            and (project.get("objective") or tasks or artifacts or sessions or failures)
        )
        if severity_counts.get("critical"):
            health = "critical"
        elif blockers:
            health = "blocked"
        elif severity_counts.get("high") or severity_counts.get("medium"):
            health = "attention"
        elif total_tasks and completed_tasks == total_tasks:
            health = "complete"
        elif has_facts:
            health = "stable"
        else:
            health = "idle"

        if not has_facts:
            readiness = "insufficient_evidence"
        elif blockers:
            readiness = "blocked"
        elif all_risks:
            readiness = "review_required"
        elif total_tasks and completed_tasks == total_tasks:
            readiness = "complete"
        else:
            readiness = "ready_for_review"

        revision = int(state.get("revision") or 0)
        digest_seed = json.dumps(
            {
                "project_id": project_id,
                "revision": revision,
                "policy_version": self.policy_version,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest_id = "pdg_" + hashlib.sha256(
            digest_seed.encode("utf-8")
        ).hexdigest()[:20]
        return {
            "schema": self.schema,
            "digest_id": digest_id,
            "project_id": project_id,
            "project_path": state.get("project_path"),
            "observer_revision": revision,
            "as_of": state.get("updated_at"),
            "generation": {
                "method": "deterministic_rules",
                "policy_version": self.policy_version,
                "read_only": True,
                "automatic_dispatch": False,
            },
            "health": {
                "status": health,
                "recovery_readiness": readiness,
                "risk_count": len(all_risks),
                "blocker_count": len(blockers),
                "severity_counts": severity_counts,
            },
            "summary": self._summary(
                health=health,
                risk_count=len(all_risks),
                blocker_count=len(blockers),
                total_tasks=total_tasks,
                completed_tasks=completed_tasks,
            ),
            "progress": deepcopy(project.get("progress") or {}),
            "risks": risks,
            "blockers": [deepcopy(risk) for risk in blockers[:risk_limit]],
            "recommended_actions": actions,
            "governance": {
                "schema": "syrbiogpt.observer.risk-governance.v1",
                "health_counts_include_all_active_signals": True,
                "review_actions_are_non_executing": True,
                "automatic_dispatch": False,
                "review_counts": review_counts,
                "open_escalation_count": sum(
                    len(items) for items in open_escalations_by_risk.values()
                ),
                "resolved_count": len(resolved_risks),
                "resolved_risks": resolved_risks,
            },
            "evidence_coverage": {
                "objective_observed": bool(project.get("objective")),
                "objective_confirmed": str(project.get("objective_status") or "")
                == "confirmed",
                "task_count": total_tasks,
                "artifact_count": len(artifacts),
                "execution_session_count": len(sessions),
                "recent_failure_count": len(failures),
            },
            "truncation": {
                "risks": {"included": len(risks), "total": len(all_risks)},
                "actions": {
                    "included": len(actions),
                    "total": len(seen_actions),
                },
            },
        }

    @staticmethod
    def _summary(
        *,
        health: str,
        risk_count: int,
        blocker_count: int,
        total_tasks: int,
        completed_tasks: int,
    ) -> str:
        if not total_tasks and not risk_count:
            return "Observer has not collected enough project facts to assess recovery risk."
        if blocker_count:
            return (
                f"Project health is {health}: {blocker_count} blocker(s) and "
                f"{risk_count} total risk signal(s) require review."
            )
        if risk_count:
            return (
                f"Project health is {health}: {risk_count} evidence-linked risk "
                "signal(s) require review before the next action."
            )
        return (
            f"Project health is {health}: {completed_tasks} of {total_tasks} observed "
            "task(s) are complete and no active risk signal was detected."
        )
