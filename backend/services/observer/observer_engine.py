from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from backend.services.observer.domain import (
    PROJECT_MAP_MILESTONE_STATUSES,
    TASK_STATUSES,
    ObserverEvent,
    utc_now_iso,
)
from backend.services.observer.observer_store import (
    ObserverMilestoneTransitionError,
    ObserverProjectMapVersionConflictError,
    ProjectObserverStore,
)
from backend.services.observer.project_digest import ProjectDigestBuilder
from backend.services.observer.resume_pack import ResumePackBuilder

if TYPE_CHECKING:
    from backend.services.gateway.domain import BindingDecision, MessageEnvelope


class ObserverEngine:
    """Record immutable facts and expose project state derived from those facts."""

    def __init__(self, *, store: ProjectObserverStore | None = None) -> None:
        self.store = store or ProjectObserverStore()
        self.resume_pack_builder = ResumePackBuilder()
        self.project_digest_builder = ProjectDigestBuilder()

    def record(
        self,
        *,
        event_type: str,
        project_id: str,
        project_path: str,
        source: str,
        subject_type: str,
        subject_id: str,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        severity: str = "info",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        return self.store.append(
            ObserverEvent.create(
                event_type=event_type,
                project_id=project_id,
                project_path=project_path,
                source=source,
                subject_type=subject_type,
                subject_id=subject_id,
                payload=payload,
                session_id=session_id,
                conversation_id=conversation_id,
                correlation_id=correlation_id,
                causation_id=causation_id,
                severity=severity,
                idempotency_key=idempotency_key,
            )
        )

    @staticmethod
    def project_id_for_path(project_path: str) -> str:
        root = Path(str(project_path or "").strip()).expanduser().resolve()
        normalized = str(root).replace("\\", "/").rstrip("/").lower()
        return f"prj_{hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]}"

    def _project_id(self, project_path: str, project_id: str = "") -> str:
        clean_project_id = str(project_id or "").strip()
        if clean_project_id:
            return clean_project_id
        try:
            state = self.store.get_state(project_path)
            existing = str(state.get("project_id") or "").strip()
            if existing:
                return existing
        except Exception:
            pass
        return self.project_id_for_path(project_path)

    def _task_event(
        self,
        *,
        event_type: str,
        project_path: str,
        task_id: str,
        status: str,
        task: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        project_id: str = "",
        source: str = "observer_api",
        session_id: str | None = None,
        conversation_id: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        severity: str = "info",
        idempotency_key: str | None = None,
        expected_task_version: int | None = None,
        allowed_from: set[str] | None = None,
    ) -> ObserverEvent:
        clean_task_id = str(task_id or "").strip()
        if not clean_task_id:
            raise ValueError("task_id is required")
        clean_status = str(status or "").strip().lower()
        if clean_status not in TASK_STATUSES:
            raise ValueError(f"Unsupported task status: {clean_status}")
        event = ObserverEvent.create(
            event_type=event_type,
            project_id=self._project_id(project_path, project_id),
            project_path=project_path,
            source=source,
            subject_type="task",
            subject_id=clean_task_id,
            payload={
                **dict(payload or {}),
                "status": clean_status,
                "task": {"task_id": clean_task_id, **dict(task or {})},
            },
            session_id=session_id,
            conversation_id=conversation_id,
            correlation_id=correlation_id or clean_task_id,
            causation_id=causation_id,
            severity=severity,
            idempotency_key=idempotency_key,
        )
        return self.store.append_task_event(
            event,
            expected_task_version=expected_task_version,
            allowed_from=allowed_from,
        )

    def propose_task(
        self,
        project_path: str,
        task: dict[str, Any],
        *,
        project_id: str = "",
        actor_id: str = "system",
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        task_id = str(task.get("task_id") or task.get("id") or "").strip()
        confirmation_required = bool(
            task.get("confirmation_required")
            if "confirmation_required" in task
            else task.get("user_confirmation_required", False)
        )
        status = "awaiting_confirmation" if confirmation_required else "ready"
        normalized = {
            "task_no": str(task.get("task_no") or "").strip() or None,
            "title": str(task.get("title") or task.get("task_title") or task_id),
            "objective": str(task.get("objective") or task.get("instruction") or ""),
            "instruction": str(task.get("instruction") or ""),
            "source": str(task.get("source") or source),
            "source_ref": task.get("source_ref") or task.get("id"),
            "confirmation_required": confirmation_required,
            "confirmation_status": (
                "awaiting_confirmation" if confirmation_required else "not_required"
            ),
            "dependencies": list(task.get("dependencies") or task.get("depends_on") or []),
            "completion_criteria": list(task.get("completion_criteria") or []),
            "block_conditions": list(task.get("block_conditions") or []),
            "expected_outputs": list(task.get("expected_outputs") or []),
            "inputs": list(task.get("inputs") or []),
            "output_dir": task.get("output_dir"),
            "specialist_instance_id": task.get("specialist_instance_id"),
            "specialist_profile_id": task.get("specialist_profile_id"),
            "roster_entry_id": task.get("roster_entry_id"),
            "selected_roster_entry_id": task.get("selected_roster_entry_id"),
            "worker_id": task.get("worker_id"),
            "worker_name": task.get("worker_name"),
            "worker_type": task.get("worker_type"),
            "persona_prompt": task.get("persona_prompt"),
            "execution_mode": task.get("execution_mode"),
            "execution_session_mode": task.get("execution_session_mode"),
            "execution_session_id": task.get("execution_session_id"),
            "run_id": task.get("run_id"),
            "binding_id": task.get("binding_id"),
            "binding_version": task.get("binding_version"),
            "gateway_session_id": task.get("gateway_session_id"),
            "contract_version": task.get("contract_version"),
            "contract_revision": task.get("contract_revision"),
        }
        return self._task_event(
            event_type="task.proposed",
            project_path=project_path,
            project_id=project_id,
            task_id=task_id,
            status=status,
            task=normalized,
            payload={"actor_id": str(actor_id or "system")},
            source=source,
            idempotency_key=idempotency_key,
        )

    def confirm_task(
        self,
        project_path: str,
        task_id: str,
        *,
        project_id: str = "",
        actor_id: str = "user",
        reason: str = "",
        expected_task_version: int | None = None,
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        return self._task_event(
            event_type="task.confirmed",
            project_path=project_path,
            project_id=project_id,
            task_id=task_id,
            status="ready",
            payload={"actor_id": actor_id, "reason": str(reason or "") or None},
            source=source,
            idempotency_key=idempotency_key,
            expected_task_version=expected_task_version,
            allowed_from={"proposed", "awaiting_confirmation", "ready"},
        )

    def transition_task(
        self,
        project_path: str,
        task_id: str,
        *,
        status: str,
        project_id: str = "",
        actor_id: str = "system",
        reason: str = "",
        error: str = "",
        summary: str = "",
        output_files: list[str] | None = None,
        dispatch_id: str | None = None,
        execution_session_id: str | None = None,
        binding: dict[str, Any] | None = None,
        task: dict[str, Any] | None = None,
        source: str = "observer_api",
        expected_task_version: int | None = None,
        idempotency_key: str | None = None,
        causation_id: str | None = None,
    ) -> ObserverEvent:
        clean_status = str(status or "").strip().lower()
        event_by_status = {
            "proposed": "task.proposed",
            "awaiting_confirmation": "task.confirmation_requested",
            "ready": "task.confirmed",
            "queued": "task.queued",
            "running": "task.started",
            "succeeded": "task.succeeded",
            "failed": "task.failed",
            "cancelled": "task.cancelled",
            "blocked": "task.blocked",
        }
        allowed_by_status = {
            "awaiting_confirmation": {"", "proposed", "awaiting_confirmation"},
            "ready": {"", "proposed", "awaiting_confirmation", "ready"},
            "queued": {
                "",
                "ready",
                "failed",
                "blocked",
                "cancelled",
                "succeeded",
                "queued",
            },
            "running": {"", "ready", "queued", "failed", "running"},
            "succeeded": {
                "",
                "ready",
                "queued",
                "running",
                "failed",
                "succeeded",
            },
            "failed": {"", "ready", "queued", "running", "failed"},
            "cancelled": {
                "",
                "proposed",
                "awaiting_confirmation",
                "ready",
                "queued",
                "running",
                "blocked",
                "cancelled",
            },
            "blocked": {"", "proposed", "ready", "queued", "running", "blocked"},
            "proposed": {"", "proposed"},
        }
        if clean_status not in event_by_status:
            raise ValueError(f"Unsupported task status: {clean_status}")
        return self._task_event(
            event_type=event_by_status[clean_status],
            project_path=project_path,
            project_id=project_id,
            task_id=task_id,
            status=clean_status,
            task=task,
            payload={
                "actor_id": actor_id,
                "reason": str(reason or "") or None,
                "error": str(error or "") or None,
                "summary": str(summary or "") or None,
                "output_files": list(output_files or []),
                "dispatch_id": dispatch_id,
                "execution_session_id": execution_session_id,
                "binding": dict(binding or {}),
            },
            source=source,
            session_id=execution_session_id,
            causation_id=causation_id,
            severity="error" if clean_status == "failed" else "info",
            expected_task_version=expected_task_version,
            allowed_from=allowed_by_status[clean_status],
            idempotency_key=idempotency_key,
        )

    def observe_task_queued(
        self,
        envelope: MessageEnvelope,
        decision: BindingDecision,
        *,
        dispatch_id: str,
        reused: bool = False,
    ) -> ObserverEvent:
        task_id = str(envelope.payload.get("task_id") or "").strip()
        return self.transition_task(
            envelope.project_path,
            task_id,
            status="queued",
            project_id=envelope.project_id,
            actor_id=envelope.actor_id,
            dispatch_id=dispatch_id,
            binding=decision.to_dict(),
            task={
                "title": str(
                    envelope.payload.get("task_title")
                    or envelope.payload.get("label")
                    or task_id
                ),
                "instruction": str(envelope.payload.get("instruction") or ""),
                "expected_outputs": list(
                    envelope.payload.get("expected_outputs") or []
                ),
                "dependencies": list(envelope.payload.get("dependencies") or []),
            },
            source="gateway",
            idempotency_key=f"task-queued:{task_id}:{dispatch_id}",
            causation_id=envelope.message_id,
            reason="Reused active dispatch" if reused else "Gateway dispatched task",
        )

    def observe_task_started(
        self,
        *,
        project_path: str,
        task_id: str,
        execution_session_id: str | None = None,
        specialist_instance_id: str | None = None,
        worker_id: int | None = None,
        source: str = "execution",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        return self.transition_task(
            project_path,
            task_id,
            status="running",
            execution_session_id=execution_session_id,
            task={
                "specialist_instance_id": specialist_instance_id,
                "worker_id": worker_id,
            },
            source=source,
            idempotency_key=idempotency_key,
        )

    def observe_task_result(
        self,
        *,
        project_path: str,
        task_id: str,
        result: dict[str, Any],
        execution_session_id: str | None = None,
        source: str = "execution",
        idempotency_key: str | None = None,
    ) -> list[ObserverEvent]:
        raw_status = str(result.get("status") or "").strip().lower()
        status = {
            "success": "succeeded",
            "completed": "succeeded",
            "done": "succeeded",
            "error": "failed",
            "failure": "failed",
            "canceled": "cancelled",
        }.get(raw_status, raw_status)
        if status not in {"succeeded", "failed", "cancelled", "blocked"}:
            raise ValueError(f"Unsupported terminal task result status: {raw_status}")
        output_files = [
            str(item).strip()
            for item in result.get("output_files") or []
            if str(item).strip()
        ]
        terminal = self.transition_task(
            project_path,
            task_id,
            status=status,
            error=str(result.get("error") or ""),
            reason=str(result.get("reason") or ""),
            summary=str(result.get("summary") or ""),
            output_files=output_files,
            execution_session_id=execution_session_id,
            source=source,
            idempotency_key=idempotency_key,
        )
        events = [terminal]
        for relative_path in output_files:
            events.append(
                self.register_artifact(
                    project_path=project_path,
                    relative_path=relative_path,
                    task_id=task_id,
                    execution_session_id=execution_session_id,
                    source=source,
                )
            )
        return events

    def register_artifact(
        self,
        *,
        project_path: str,
        relative_path: str,
        task_id: str | None = None,
        execution_session_id: str | None = None,
        source: str = "execution",
    ) -> ObserverEvent:
        clean_path = str(relative_path or "").replace("\\", "/").strip()
        if not clean_path:
            raise ValueError("relative_path is required")
        if Path(clean_path).is_absolute():
            raise ValueError("artifact path must be relative to the project")
        project_root = Path(project_path).expanduser().resolve()
        candidate = (project_root / Path(clean_path)).resolve()
        try:
            normalized_path = candidate.relative_to(project_root).as_posix()
        except ValueError as exc:
            raise ValueError("artifact path escapes the project") from exc
        artifact_id = "art_" + hashlib.sha256(
            f"{self.project_id_for_path(project_path)}|{normalized_path}".encode(
                "utf-8"
            )
        ).hexdigest()[:20]
        exists = candidate.is_file()
        stat = candidate.stat() if exists else None
        return self.record(
            event_type="artifact.registered",
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="artifact",
            subject_id=artifact_id,
            payload={
                "artifact": {
                    "artifact_id": artifact_id,
                    "path": normalized_path,
                    "name": Path(normalized_path).name,
                    "extension": Path(normalized_path).suffix.lower(),
                    "task_id": str(task_id or "").strip() or None,
                    "execution_session_id": execution_session_id,
                    "exists": exists,
                    "size_bytes": int(stat.st_size) if stat else None,
                    "modified_at_ns": int(stat.st_mtime_ns) if stat else None,
                }
            },
            session_id=execution_session_id,
            correlation_id=str(task_id or artifact_id),
            idempotency_key=(
                f"artifact:{artifact_id}:{int(stat.st_mtime_ns) if stat else 'missing'}"
            ),
        )

    def record_decision(
        self,
        *,
        project_path: str,
        decision_type: str,
        summary: str,
        actor_id: str = "user",
        rationale: str = "",
        task_id: str | None = None,
        alternatives: list[str] | None = None,
        decision_id: str | None = None,
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        clean_summary = str(summary or "").strip()
        if not clean_summary:
            raise ValueError("decision summary is required")
        clean_id = str(decision_id or "").strip() or f"dec_{uuid.uuid4().hex}"
        return self.record(
            event_type="decision.recorded",
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="decision",
            subject_id=clean_id,
            payload={
                "decision": {
                    "decision_id": clean_id,
                    "decision_type": str(decision_type or "general").strip(),
                    "summary": clean_summary,
                    "rationale": str(rationale or "").strip() or None,
                    "actor_id": str(actor_id or "user"),
                    "task_id": str(task_id or "").strip() or None,
                    "alternatives": list(alternatives or []),
                }
            },
            correlation_id=str(task_id or clean_id),
            idempotency_key=idempotency_key,
        )

    def set_project_objective(
        self,
        *,
        project_path: str,
        objective: str,
        constraints: list[str] | None = None,
        confirmed: bool = False,
        actor_id: str = "user",
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        clean_objective = str(objective or "").strip()
        if not clean_objective:
            raise ValueError("objective is required")
        return self.record(
            event_type=(
                "project.objective.confirmed"
                if confirmed
                else "project.objective.updated"
            ),
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="project",
            subject_id=self._project_id(project_path),
            payload={
                "objective": clean_objective,
                "constraints": list(constraints or []),
                "actor_id": str(actor_id or "user"),
            },
            correlation_id=self._project_id(project_path),
            idempotency_key=idempotency_key,
        )

    def set_project_map(
        self,
        *,
        project_path: str,
        specialist_instance_id: str = "",
        direction: str,
        phase: str = "",
        milestones: list[dict[str, Any] | str] | None = None,
        current_task: str = "",
        next_step: str = "",
        expected_map_version: int = 0,
        actor_id: str = "user",
        source: str = "observer_api",
        idempotency_key: str | None = None,
        _allow_specialist_completion_claim: bool = False,
    ) -> ObserverEvent:
        clean_direction = str(direction or "").strip()
        if not clean_direction:
            raise ValueError("Project Map direction is required")
        if int(expected_map_version) < 0:
            raise ValueError("expected_map_version must be a non-negative integer")

        clean_actor_id = str(actor_id or "user").strip() or "user"
        specialist_actor = clean_actor_id.lower().startswith(
            ("specialist:", "worker:", "assistant:", "ai:")
        )
        clean_specialist_instance_id = str(specialist_instance_id or "").strip()
        state = self.state(project_path)
        if clean_specialist_instance_id:
            specialist = dict(
                (state.get("specialists") or {}).get(clean_specialist_instance_id)
                or {}
            )
            existing_map = dict(specialist.get("project_map") or {})
        else:
            existing_map = dict((state.get("project") or {}).get("project_map") or {})
        existing_milestones = {
            str(item.get("milestone_id") or item.get("id") or "").strip(): dict(item)
            for item in list(existing_map.get("milestones") or [])
            if isinstance(item, dict)
            and str(item.get("milestone_id") or item.get("id") or "").strip()
        }
        clean_milestones: list[dict[str, Any]] = []
        from .project_map_model import milestone_focused
        if len(list(milestones or [])) > 100:
            raise ValueError("Project Map supports at most 100 goals; no goals were discarded")
        seen_ids = set()
        for index, raw in enumerate(list(milestones or [])):
            item = raw if isinstance(raw, dict) else {"title": str(raw or "")}
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            milestone_id = str(item.get("milestone_id") or item.get("id") or "").strip()
            if not milestone_id:
                milestone_id = f"mil_{uuid.uuid4().hex[:16]}"
            if milestone_id in seen_ids:
                raise ValueError("Project Map goal IDs must be unique")
            seen_ids.add(milestone_id)
            status = str(item.get("status") or "pending").strip().lower()
            if status not in PROJECT_MAP_MILESTONE_STATUSES:
                status = "pending"
            existing = existing_milestones.get(milestone_id, {})
            existing_status = str(existing.get("status") or "").strip().lower()
            protected_statuses = {"awaiting_user_acceptance", "completed"}
            internal_claim_transition = (
                bool(_allow_specialist_completion_claim)
                and specialist_actor
                and status == "awaiting_user_acceptance"
                and existing_status not in protected_statuses
            )
            if status in protected_statuses and status != existing_status:
                if not internal_claim_transition:
                    raise ObserverMilestoneTransitionError(
                        milestone_id=milestone_id,
                        current_status=existing_status or "missing",
                        action=f"set to {status} by a Project Map update",
                    )
            if existing_status in protected_statuses and status != existing_status:
                raise ObserverMilestoneTransitionError(
                    milestone_id=milestone_id,
                    current_status=existing_status,
                    action=f"set to {status} by a Project Map update",
                )
            milestone = {
                "milestone_id": milestone_id,
                "title": title,
                "status": status,
                "position": index,
                "focused": milestone_focused({**existing, **item, "status": status}),
            }
            completion_claim = item.get("completion_claim")
            completion_review = item.get("completion_review")
            if _allow_specialist_completion_claim and specialist_actor:
                if isinstance(completion_claim, dict):
                    milestone["completion_claim"] = dict(completion_claim)
                if isinstance(completion_review, dict):
                    milestone["completion_review"] = dict(completion_review)
            else:
                # Claims and reviews are Observer-owned evidence.  A normal
                # editor may retain them but cannot forge or overwrite them.
                existing_claim = existing.get("completion_claim")
                existing_review = existing.get("completion_review")
                if isinstance(existing_claim, dict):
                    milestone["completion_claim"] = dict(existing_claim)
                if isinstance(existing_review, dict):
                    milestone["completion_review"] = dict(existing_review)
            if internal_claim_transition:
                claim = dict(milestone.get("completion_claim") or {})
                evidence = [
                    str(value).strip()
                    for value in list(claim.get("evidence") or [])
                    if str(value).strip()
                ]
                expected_claimant = f"specialist:{clean_specialist_instance_id}"
                if not evidence or str(claim.get("claimed_by") or "") != (
                    expected_claimant
                ):
                    raise ValueError(
                        "A Specialist completion claim requires evidence and "
                        "the bound Specialist identity"
                    )
            clean_milestones.append(milestone)

        event = ObserverEvent.create(
            event_type=(
                "specialist.project_map.updated"
                if clean_specialist_instance_id
                else "project.map.updated"
            ),
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type=(
                "specialist_instance"
                if clean_specialist_instance_id
                else "project_map"
            ),
            subject_id=(
                clean_specialist_instance_id
                if clean_specialist_instance_id
                else self._project_id(project_path)
            ),
            payload={
                "project_map": {
                    "direction": clean_direction,
                    "phase": str(phase or "").strip(),
                    "milestones": clean_milestones,
                    "current_task": str(current_task or "").strip(),
                    "next_step": str(next_step or "").strip(),
                },
                "specialist_instance_id": clean_specialist_instance_id or None,
                "actor_id": clean_actor_id,
                "completion_transition_authority": (
                    "specialist_review"
                    if _allow_specialist_completion_claim and specialist_actor
                    else None
                ),
            },
            correlation_id=self._project_id(project_path),
            idempotency_key=idempotency_key,
        )
        return self.store.append_project_map_event(
            event,
            expected_map_version=int(expected_map_version),
        )

    def _record_milestone_completion_claim(
        self,
        *,
        project_path: str,
        specialist_instance_id: str,
        milestone_id: str,
        evidence: list[str],
        reason: str,
        map_version_before: int,
        map_version_after: int,
        source: str,
        conversation_id: str | None = None,
        session_id: str | None = None,
        causation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        """Record the Specialist's claim without granting final completion."""

        return self.record(
            event_type="specialist.project_map.milestone.completion_claimed",
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="milestone",
            subject_id=milestone_id,
            payload={
                "specialist_instance_id": specialist_instance_id,
                "milestone_id": milestone_id,
                "requested_status": "completed",
                "projected_status": "awaiting_user_acceptance",
                "evidence": list(evidence),
                "reason": reason or None,
                "actor_id": f"specialist:{specialist_instance_id}",
                "map_version_before": int(map_version_before),
                "map_version_after": int(map_version_after),
            },
            session_id=session_id,
            conversation_id=conversation_id,
            correlation_id=specialist_instance_id,
            causation_id=causation_id,
            idempotency_key=idempotency_key,
        )

    def _review_project_map_milestone_completion(
        self,
        *,
        project_path: str,
        milestone_id: str,
        action: str,
        specialist_instance_id: str = "",
        expected_map_version: int,
        actor_id: str = "user",
        reason: str = "",
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        clean_milestone_id = str(milestone_id or "").strip()
        if not clean_milestone_id:
            raise ValueError("milestone_id is required")
        clean_action = str(action or "").strip().lower()
        if clean_action not in {"accept", "reject"}:
            raise ValueError("Milestone completion action must be accept or reject")
        if int(expected_map_version) < 0:
            raise ValueError("expected_map_version must be a non-negative integer")
        clean_actor_id = str(actor_id or "user").strip() or "user"
        if clean_actor_id.lower().startswith(
            ("specialist:", "worker:", "assistant:", "ai:")
        ):
            raise ValueError(
                "Only a user may accept or reject milestone completion"
            )

        if idempotency_key:
            existing = self.store.find_event_by_idempotency_key(
                project_path,
                idempotency_key,
            )
            if existing is not None:
                return existing

        instance_id = str(specialist_instance_id or "").strip()
        state = self.state(project_path)
        if instance_id:
            specialist = dict((state.get("specialists") or {}).get(instance_id) or {})
            current_map = dict(specialist.get("project_map") or {})
        else:
            current_map = dict((state.get("project") or {}).get("project_map") or {})
        actual_version = int(current_map.get("map_version") or 0)
        if int(expected_map_version) != actual_version:
            raise ObserverProjectMapVersionConflictError(
                expected_version=int(expected_map_version),
                actual_version=actual_version,
            )

        milestones = [
            dict(item) if isinstance(item, dict) else {"title": str(item or "")}
            for item in list(current_map.get("milestones") or [])
        ]
        selected: dict[str, Any] | None = None
        for milestone in milestones:
            item_id = str(
                milestone.get("milestone_id") or milestone.get("id") or ""
            ).strip()
            if item_id == clean_milestone_id:
                selected = milestone
                break
        if selected is None:
            raise ValueError(f"Milestone not found: {clean_milestone_id}")

        current_status = str(selected.get("status") or "pending").strip().lower()
        if current_status != "awaiting_user_acceptance":
            raise ObserverMilestoneTransitionError(
                milestone_id=clean_milestone_id,
                current_status=current_status,
                action=f"{clean_action}ed",
            )

        if clean_action == "accept":
            claim = dict(selected.get("completion_claim") or {})
            evidence = [
                str(value).strip()
                for value in list(claim.get("evidence") or [])
                if str(value).strip()
            ]
            claimed_by = str(claim.get("claimed_by") or "").strip()
            expected_claimant = f"specialist:{instance_id}" if instance_id else ""
            valid_claimant = (
                claimed_by == expected_claimant
                if expected_claimant
                else claimed_by.startswith("specialist:")
            )
            if not evidence or not valid_claimant:
                raise ValueError(
                    "Milestone acceptance requires an evidence-backed Specialist "
                    "completion claim"
                )

        target_status = "completed" if clean_action == "accept" else "in_progress"
        review_status = "accepted" if clean_action == "accept" else "rejected"
        reviewed_at = utc_now_iso()
        selected["status"] = target_status
        if target_status == "completed":
            selected["focused"] = False
        selected["completion_review"] = {
            "status": review_status,
            "reviewed_by": clean_actor_id,
            "reviewed_at": reviewed_at,
            "reason": str(reason or "").strip() or None,
        }

        scope_prefix = "specialist.project_map" if instance_id else "project.map"
        event = ObserverEvent.create(
            event_type=(
                f"{scope_prefix}.milestone.completion_{review_status}"
            ),
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="milestone",
            subject_id=clean_milestone_id,
            payload={
                "specialist_instance_id": instance_id or None,
                "milestone_id": clean_milestone_id,
                "action": clean_action,
                "actor_id": clean_actor_id,
                "reason": str(reason or "").strip() or None,
                "previous_status": current_status,
                "status": target_status,
                "project_map": {"milestones": milestones},
            },
            correlation_id=instance_id or self._project_id(project_path),
            idempotency_key=idempotency_key,
        )
        return self.store.append_project_map_event(
            event,
            expected_map_version=int(expected_map_version),
        )

    def accept_project_map_milestone(
        self,
        *,
        project_path: str,
        milestone_id: str,
        specialist_instance_id: str = "",
        expected_map_version: int,
        actor_id: str = "user",
        reason: str = "",
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        return self._review_project_map_milestone_completion(
            project_path=project_path,
            milestone_id=milestone_id,
            action="accept",
            specialist_instance_id=specialist_instance_id,
            expected_map_version=expected_map_version,
            actor_id=actor_id,
            reason=reason,
            source=source,
            idempotency_key=idempotency_key,
        )

    def reject_project_map_milestone(
        self,
        *,
        project_path: str,
        milestone_id: str,
        specialist_instance_id: str = "",
        expected_map_version: int,
        actor_id: str = "user",
        reason: str = "",
        source: str = "observer_api",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        return self._review_project_map_milestone_completion(
            project_path=project_path,
            milestone_id=milestone_id,
            action="reject",
            specialist_instance_id=specialist_instance_id,
            expected_map_version=expected_map_version,
            actor_id=actor_id,
            reason=reason,
            source=source,
            idempotency_key=idempotency_key,
        )

    def review_specialist_project_map(
        self,
        *,
        project_path: str,
        specialist_instance_id: str,
        review: dict[str, Any] | None,
        review_status: str = "valid",
        expected_map_version: int | None = None,
        source: str = "specialist_project_map_review",
        conversation_id: str | None = None,
        session_id: str | None = None,
        causation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Validate a Specialist self-review and safely project routine map progress.

        Direction, phase, and milestone structure are deliberately never changed here.
        They are retained as proposals until a user confirms them through the normal
        Project Map editor/API.
        """
        instance_id = str(specialist_instance_id or "").strip()
        if not instance_id:
            raise ValueError("specialist_instance_id is required")

        clean_review = dict(review or {}) if isinstance(review, dict) else {}
        state = self.state(project_path)
        specialist = dict((state.get("specialists") or {}).get(instance_id) or {})
        current_map = dict(specialist.get("project_map") or {})
        map_version_before = int(current_map.get("map_version") or 0)
        declared_version = clean_review.get("expected_map_version")
        if expected_map_version is None and declared_version is not None:
            try:
                expected_map_version = int(declared_version)
            except (TypeError, ValueError):
                expected_map_version = None
        elif expected_map_version is not None:
            try:
                expected_map_version = int(expected_map_version)
            except (TypeError, ValueError):
                expected_map_version = None

        normalized_status = str(review_status or "valid").strip().lower()
        result = "no_change"
        applied_changes: list[dict[str, Any]] = []
        proposed_adjustments: list[dict[str, Any]] = []

        for raw_proposal in list(clean_review.get("proposed_adjustments") or [])[:50]:
            if not isinstance(raw_proposal, dict):
                continue
            field = str(raw_proposal.get("field") or "").strip().lower()
            proposal = str(raw_proposal.get("proposal") or "").strip()
            if field not in {"direction", "phase", "milestones"} or not proposal:
                continue
            proposed_adjustments.append(
                {
                    "field": field,
                    "proposal": proposal,
                    "reason": str(raw_proposal.get("reason") or "").strip(),
                    "evidence": [
                        str(item).strip()
                        for item in list(raw_proposal.get("evidence") or [])[:20]
                        if str(item).strip()
                    ],
                }
            )

        stale_review = (
            expected_map_version is not None
            and int(expected_map_version) != map_version_before
        )
        has_map = bool(str(current_map.get("direction") or "").strip())
        updated_map = dict(current_map)
        milestones = [
            dict(item) if isinstance(item, dict) else {"title": str(item or "")}
            for item in list(current_map.get("milestones") or [])
        ]

        if normalized_status == "missing":
            result = "missing_review"
        elif normalized_status != "valid":
            result = "malformed_review"
        elif stale_review:
            result = "stale_review"
        elif not has_map:
            bootstrap = clean_review.get("bootstrap_map")
            bootstrap = bootstrap if isinstance(bootstrap, dict) else {}
            bootstrap_direction = str(bootstrap.get("direction") or "").strip()
            bootstrap_current_task = str(bootstrap.get("current_task") or "").strip()
            bootstrap_milestones: list[dict[str, Any]] = []
            for raw_milestone in list(bootstrap.get("milestones") or []):
                if not isinstance(raw_milestone, dict):
                    raw_milestone = {"title": str(raw_milestone or "")}
                title = str(raw_milestone.get("title") or "").strip()
                if not title:
                    continue
                evidence = [
                    str(item).strip()
                    for item in list(raw_milestone.get("evidence") or [])[:20]
                    if str(item).strip()
                ]
                requested_status = str(
                    raw_milestone.get("status") or "pending"
                ).strip().lower()
                milestone = {
                    "milestone_id": str(
                        raw_milestone.get("milestone_id")
                        or raw_milestone.get("id")
                        or f"mil_{uuid.uuid4().hex[:16]}"
                    ).strip(),
                    "title": title,
                    "focused": raw_milestone.get("focused") is True,
                    "status": (
                        "awaiting_user_acceptance"
                        if requested_status == "completed" and evidence
                        else "pending"
                    ),
                }
                if milestone["status"] == "awaiting_user_acceptance":
                    milestone["completion_claim"] = {
                        "evidence": evidence,
                        "reason": str(raw_milestone.get("reason") or "").strip(),
                        "claimed_by": f"specialist:{instance_id}",
                        "claimed_at": utc_now_iso(),
                    }
                bootstrap_milestones.append(milestone)
            if (
                bootstrap_direction
                and bootstrap_milestones
            ):
                try:
                    self.set_project_map(
                        project_path=project_path,
                        specialist_instance_id=instance_id,
                        direction=bootstrap_direction,
                        phase=str(bootstrap.get("phase") or "").strip(),
                        milestones=bootstrap_milestones,
                        current_task=bootstrap_current_task,
                        next_step=str(bootstrap.get("next_step") or "").strip(),
                        expected_map_version=map_version_before,
                        actor_id=f"specialist:{instance_id}",
                        source=f"{source}.bootstrap",
                        idempotency_key=(
                            f"{idempotency_key}:map-bootstrap"
                            if idempotency_key
                            else None
                        ),
                        _allow_specialist_completion_claim=True,
                    )
                    applied_changes = [
                        {
                            "field": "project_map",
                            "value": "working_draft_bootstrapped",
                            "direction": bootstrap_direction,
                            "milestone_count": len(bootstrap_milestones),
                        }
                    ]
                    for milestone in bootstrap_milestones:
                        if milestone.get("status") != "awaiting_user_acceptance":
                            continue
                        claim = dict(milestone.get("completion_claim") or {})
                        self._record_milestone_completion_claim(
                            project_path=project_path,
                            specialist_instance_id=instance_id,
                            milestone_id=str(milestone.get("milestone_id") or ""),
                            evidence=list(claim.get("evidence") or []),
                            reason=str(claim.get("reason") or ""),
                            map_version_before=map_version_before,
                            map_version_after=map_version_before + 1,
                            source=source,
                            conversation_id=conversation_id,
                            session_id=session_id,
                            causation_id=causation_id,
                            idempotency_key=(
                                f"{idempotency_key}:milestone-claim:"
                                f"{milestone.get('milestone_id')}"
                                if idempotency_key
                                else None
                            ),
                        )
                    result = "bootstrapped"
                except ObserverProjectMapVersionConflictError as conflict:
                    result = "stale_review"
                    map_version_before = int(conflict.actual_version)
            else:
                result = "map_not_configured"
        else:
            completions_by_id: dict[str, dict[str, Any]] = {}
            for raw_completion in list(clean_review.get("completed_milestones") or [])[:100]:
                if not isinstance(raw_completion, dict):
                    continue
                milestone_id = str(raw_completion.get("milestone_id") or "").strip()
                evidence = [
                    str(item).strip()
                    for item in list(raw_completion.get("evidence") or [])[:20]
                    if str(item).strip()
                ]
                if milestone_id and evidence:
                    completions_by_id[milestone_id] = {
                        "evidence": evidence,
                        "reason": str(raw_completion.get("reason") or "").strip(),
                    }

            for milestone in milestones:
                milestone_id = str(
                    milestone.get("milestone_id") or milestone.get("id") or ""
                ).strip()
                completion = completions_by_id.get(milestone_id)
                if not completion or str(milestone.get("status") or "").lower() in {
                    "awaiting_user_acceptance",
                    "completed",
                }:
                    continue
                milestone["status"] = "awaiting_user_acceptance"
                milestone["completion_claim"] = {
                    **completion,
                    "claimed_by": f"specialist:{instance_id}",
                    "claimed_at": utc_now_iso(),
                }
                milestone.pop("completion_review", None)
                applied_changes.append(
                    {
                        "field": "milestone.status",
                        "milestone_id": milestone_id,
                        "value": "awaiting_user_acceptance",
                        **completion,
                    }
                )
            updated_map["milestones"] = milestones

            # Focus is an orthogonal marker, never a completion or execution claim.
            if isinstance(clean_review.get("focus_milestone_ids"), list):
                focus_ids = set(str(value) for value in clean_review["focus_milestone_ids"])
                known_ids = {str(item.get("milestone_id")) for item in milestones}
                if focus_ids <= known_ids:
                    from .project_map_model import milestone_focused
                    for milestone in milestones:
                        focused = (milestone.get("milestone_id") in focus_ids
                                   and milestone.get("status") != "completed")
                        if focused != milestone_focused(milestone):
                            milestone["focused"] = focused
                            applied_changes.append({"field": "milestone.focused",
                                "milestone_id": milestone.get("milestone_id"), "value": focused})

            for field in ("current_task", "next_step"):
                if field not in clean_review:
                    continue
                value = str(clean_review.get(field) or "").strip()
                if not value or value == str(current_map.get(field) or "").strip():
                    continue
                updated_map[field] = value
                applied_changes.append({"field": field, "value": value})

            if applied_changes:
                try:
                    self.set_project_map(
                        project_path=project_path,
                        specialist_instance_id=instance_id,
                        direction=str(current_map.get("direction") or "").strip(),
                        phase=str(current_map.get("phase") or "").strip(),
                        milestones=milestones,
                        current_task=str(updated_map.get("current_task") or "").strip(),
                        next_step=str(updated_map.get("next_step") or "").strip(),
                        expected_map_version=map_version_before,
                        actor_id=f"specialist:{instance_id}",
                        source=source,
                        idempotency_key=(
                            f"{idempotency_key}:map-update" if idempotency_key else None
                        ),
                        _allow_specialist_completion_claim=True,
                    )
                    result = (
                        "updated_with_proposal" if proposed_adjustments else "updated"
                    )
                    for change in applied_changes:
                        if (
                            change.get("field") != "milestone.status"
                            or change.get("value") != "awaiting_user_acceptance"
                        ):
                            continue
                        self._record_milestone_completion_claim(
                            project_path=project_path,
                            specialist_instance_id=instance_id,
                            milestone_id=str(change.get("milestone_id") or ""),
                            evidence=list(change.get("evidence") or []),
                            reason=str(change.get("reason") or ""),
                            map_version_before=map_version_before,
                            map_version_after=map_version_before + 1,
                            source=source,
                            conversation_id=conversation_id,
                            session_id=session_id,
                            causation_id=causation_id,
                            idempotency_key=(
                                f"{idempotency_key}:milestone-claim:"
                                f"{change.get('milestone_id')}"
                                if idempotency_key
                                else None
                            ),
                        )
                except ObserverProjectMapVersionConflictError as conflict:
                    result = "stale_review"
                    applied_changes = []
                    map_version_before = int(conflict.actual_version)
            elif proposed_adjustments:
                result = "proposal_pending"

        map_version_after = map_version_before + (1 if applied_changes else 0)
        event = self.record(
            event_type="specialist.project_map.reviewed",
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="specialist_instance",
            subject_id=instance_id,
            payload={
                "specialist_instance_id": instance_id,
                "result": result,
                "review_status": normalized_status,
                "review": clean_review,
                "applied_changes": applied_changes,
                "proposed_adjustments": proposed_adjustments,
                "map_version_before": map_version_before,
                "map_version_after": map_version_after,
            },
            session_id=session_id,
            conversation_id=conversation_id,
            correlation_id=instance_id,
            causation_id=causation_id,
            severity=(
                "warning"
                if result in {"missing_review", "malformed_review", "stale_review"}
                else "info"
            ),
            idempotency_key=(f"{idempotency_key}:review" if idempotency_key else None),
        )
        recorded_payload = dict(event.payload or {})
        return {
            "result": recorded_payload.get("result") or result,
            "review_event_id": event.event_id,
            "map_version_before": recorded_payload.get(
                "map_version_before", map_version_before
            ),
            "map_version_after": recorded_payload.get(
                "map_version_after", map_version_after
            ),
            "applied_changes": list(
                recorded_payload.get("applied_changes") or applied_changes
            ),
            "proposed_adjustments": list(
                recorded_payload.get("proposed_adjustments") or proposed_adjustments
            ),
        }

    def observe_execution_session_event(
        self,
        *,
        event_type: str,
        project_path: str,
        session: dict[str, Any],
        source: str = "execution_session",
        reason: str = "",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        session_id = str(session.get("session_id") or "").strip()
        if not session_id:
            raise ValueError("execution session_id is required")
        return self.record(
            event_type=event_type,
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="execution_session",
            subject_id=session_id,
            payload={"session": dict(session), "reason": str(reason or "") or None},
            session_id=session_id,
            correlation_id=str(session.get("task_id") or session_id),
            idempotency_key=idempotency_key,
        )

    def observe_execution_step_event(
        self,
        *,
        event_type: str,
        project_path: str,
        session: dict[str, Any],
        step: dict[str, Any],
        source: str = "execution_session",
    ) -> list[ObserverEvent]:
        session_id = str(session.get("session_id") or "").strip()
        step_id = str(step.get("step_id") or "").strip()
        if not session_id or not step_id:
            raise ValueError("execution session_id and step_id are required")
        event = self.record(
            event_type=event_type,
            project_id=self._project_id(project_path),
            project_path=project_path,
            source=source,
            subject_type="execution_step",
            subject_id=f"{session_id}:{step_id}",
            payload={
                "session": dict(session),
                "step": dict(step),
                "task_id": session.get("task_id"),
                "error": step.get("error"),
            },
            session_id=session_id,
            correlation_id=str(session.get("task_id") or session_id),
            idempotency_key=f"{event_type}:{session_id}:{step_id}",
            severity="error" if event_type.endswith(".failed") else "info",
        )
        events = [event]
        task_id = str(session.get("task_id") or "").strip()
        step_metadata = step.get("metadata") if isinstance(step.get("metadata"), dict) else {}
        if (
            event_type == "execution.step.started"
            and task_id
            and str(step_metadata.get("kind") or "") != "console_block"
        ):
            events.append(
                self.observe_task_started(
                    project_path=project_path,
                    task_id=task_id,
                    execution_session_id=session_id,
                    specialist_instance_id=session.get("specialist_instance_id"),
                    worker_id=session.get("worker_id"),
                    source=source,
                    idempotency_key=f"task-started:{task_id}:{session_id}",
                )
            )
        return events

    def tasks(
        self,
        project_path: str,
        *,
        statuses: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        state = self.state(project_path)
        requested = {str(item).strip().lower() for item in statuses or [] if str(item).strip()}
        rows = [dict(item) for item in (state.get("tasks") or {}).values() if isinstance(item, dict)]
        if requested:
            rows = [row for row in rows if str(row.get("status") or "") in requested]
        rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        return rows

    def task(self, project_path: str, task_id: str) -> dict[str, Any] | None:
        state = self.state(project_path)
        task = (state.get("tasks") or {}).get(str(task_id or "").strip())
        return dict(task) if isinstance(task, dict) else None

    def artifacts(self, project_path: str) -> list[dict[str, Any]]:
        state = self.state(project_path)
        rows = [dict(item) for item in (state.get("artifacts") or {}).values() if isinstance(item, dict)]
        rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        return rows

    def decisions(self, project_path: str) -> list[dict[str, Any]]:
        state = self.state(project_path)
        rows = [dict(item) for item in (state.get("decisions") or {}).values() if isinstance(item, dict)]
        rows.sort(key=lambda row: str(row.get("recorded_at") or ""), reverse=True)
        return rows

    def review_risk(
        self,
        project_path: str,
        risk_id: str,
        *,
        action: str,
        expected_review_version: int,
        actor_id: str = "user",
        reason: str = "",
        snoozed_until: str | None = None,
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        clean_risk_id = str(risk_id or "").strip()
        if not clean_risk_id:
            raise ValueError("risk_id is required")
        clean_action = str(action or "").strip().lower()
        event_by_action = {
            "acknowledge": ("risk.acknowledged", "acknowledged"),
            "snooze": ("risk.snoozed", "snoozed"),
            "resolve": ("risk.resolution_requested", "resolution_pending"),
            "reopen": ("risk.reopened", "open"),
        }
        if clean_action not in event_by_action:
            raise ValueError(
                "action must be acknowledge, snooze, resolve, or reopen"
            )
        try:
            clean_expected_version = int(expected_review_version)
        except (TypeError, ValueError) as exc:
            raise ValueError("expected_review_version must be a non-negative integer") from exc
        if clean_expected_version < 0:
            raise ValueError("expected_review_version must be a non-negative integer")

        state = self.state(project_path)
        digest = self.project_digest_builder.build(state, max_risks=200)
        risk = next(
            (
                dict(item)
                for item in digest.get("risks") or []
                if str((item or {}).get("risk_id") or "") == clean_risk_id
            ),
            None,
        )
        existing_review = dict(
            (state.get("risk_reviews") or {}).get(clean_risk_id) or {}
        )
        if risk is None and clean_action != "reopen":
            raise ValueError(
                "Risk is not an active deterministic signal; refresh the Project Digest"
            )
        if clean_action == "reopen" and not existing_review:
            raise ValueError("Risk has no review state to reopen")

        clean_reason = str(reason or "").strip()
        if clean_action in {"snooze", "resolve", "reopen"} and not clean_reason:
            raise ValueError(f"reason is required to {clean_action} a risk")
        clean_snoozed_until = str(snoozed_until or "").strip() or None
        if clean_action == "snooze":
            if not clean_snoozed_until:
                raise ValueError("snoozed_until is required to snooze a risk")
            try:
                snooze_time = datetime.fromisoformat(
                    clean_snoozed_until.replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise ValueError("snoozed_until must be an ISO-8601 timestamp") from exc
            if snooze_time.tzinfo is None:
                raise ValueError("snoozed_until must include a timezone")
        else:
            clean_snoozed_until = None

        event_type, review_status = event_by_action[clean_action]
        subject = dict((risk or {}).get("subject") or {})
        event = ObserverEvent.create(
            event_type=event_type,
            project_id=self._project_id(project_path),
            project_path=project_path,
            source="observer_risk_governance",
            subject_type="project_risk",
            subject_id=clean_risk_id,
            payload={
                "review": {
                    "risk_id": clean_risk_id,
                    "status": review_status,
                    "action": clean_action,
                    "actor_id": str(actor_id or "user").strip() or "user",
                    "reason": clean_reason or None,
                    "snoozed_until": clean_snoozed_until,
                    "evidence_fingerprint": (
                        (risk or {}).get("evidence_fingerprint")
                        or existing_review.get("evidence_fingerprint")
                    ),
                    "risk_code": (risk or {}).get("code")
                    or existing_review.get("risk_code"),
                    "subject": subject or existing_review.get("subject"),
                    "health_signal_active_at_review": risk is not None,
                    "automatic_dispatch": False,
                }
            },
            correlation_id=clean_risk_id,
            severity="warning" if (risk or {}).get("blocking") else "info",
            idempotency_key=idempotency_key,
        )
        return self.store.append_risk_review_event(
            event,
            expected_review_version=clean_expected_version,
        )

    def escalate_risk(
        self,
        project_path: str,
        risk_id: str,
        *,
        reason: str,
        assigned_to: str = "project_owner",
        priority: str = "high",
        actor_id: str = "user",
        escalation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        clean_risk_id = str(risk_id or "").strip()
        clean_reason = str(reason or "").strip()
        clean_assigned_to = str(assigned_to or "project_owner").strip()
        clean_priority = str(priority or "high").strip().lower()
        if not clean_risk_id:
            raise ValueError("risk_id is required")
        if not clean_reason:
            raise ValueError("reason is required to escalate a risk")
        if not clean_assigned_to:
            raise ValueError("assigned_to is required")
        if clean_priority not in {"low", "medium", "high", "critical"}:
            raise ValueError("priority must be low, medium, high, or critical")

        state = self.state(project_path)
        digest = self.project_digest_builder.build(state, max_risks=200)
        risk = next(
            (
                dict(item)
                for item in digest.get("risks") or []
                if str((item or {}).get("risk_id") or "") == clean_risk_id
            ),
            None,
        )
        if risk is None:
            raise ValueError(
                "Risk is not an active deterministic signal; refresh the Project Digest"
            )
        clean_escalation_id = str(escalation_id or "").strip() or (
            "esc_" + uuid.uuid4().hex
        )
        escalation = {
            "escalation_id": clean_escalation_id,
            "risk_id": clean_risk_id,
            "risk_code": risk.get("code"),
            "subject": dict(risk.get("subject") or {}),
            "status": "open",
            "priority": clean_priority,
            "assigned_to": clean_assigned_to,
            "reason": clean_reason,
            "actor_id": str(actor_id or "user").strip() or "user",
            "evidence_fingerprint": risk.get("evidence_fingerprint"),
            "automatic_dispatch": False,
        }
        event = ObserverEvent.create(
            event_type="risk.escalated",
            project_id=self._project_id(project_path),
            project_path=project_path,
            source="observer_risk_governance",
            subject_type="risk_escalation",
            subject_id=clean_escalation_id,
            payload={"escalation": escalation},
            correlation_id=clean_risk_id,
            severity="warning" if clean_priority != "critical" else "critical",
            idempotency_key=idempotency_key,
        )
        return self.store.append_escalation_event(
            event,
            expected_escalation_version=0,
        )

    def close_risk_escalation(
        self,
        project_path: str,
        escalation_id: str,
        *,
        expected_escalation_version: int,
        reason: str,
        actor_id: str = "user",
        idempotency_key: str | None = None,
    ) -> ObserverEvent:
        clean_escalation_id = str(escalation_id or "").strip()
        clean_reason = str(reason or "").strip()
        if not clean_escalation_id:
            raise ValueError("escalation_id is required")
        if not clean_reason:
            raise ValueError("reason is required to close an escalation")
        state = self.state(project_path)
        current = dict(
            (state.get("risk_escalations") or {}).get(clean_escalation_id) or {}
        )
        if not current:
            raise ValueError("Risk escalation was not found")
        if str(current.get("status") or "open") != "open":
            raise ValueError("Risk escalation is already closed")
        escalation = {
            **current,
            "status": "closed",
            "closed_by": str(actor_id or "user").strip() or "user",
            "close_reason": clean_reason,
            "automatic_dispatch": False,
        }
        event = ObserverEvent.create(
            event_type="risk.escalation.closed",
            project_id=self._project_id(project_path),
            project_path=project_path,
            source="observer_risk_governance",
            subject_type="risk_escalation",
            subject_id=clean_escalation_id,
            payload={"escalation": escalation},
            correlation_id=str(current.get("risk_id") or clean_escalation_id),
            idempotency_key=idempotency_key,
        )
        return self.store.append_escalation_event(
            event,
            expected_escalation_version=int(expected_escalation_version),
        )

    def risk_escalations(self, project_path: str) -> list[dict[str, Any]]:
        state = self.state(project_path)
        rows = [
            dict(item)
            for item in (state.get("risk_escalations") or {}).values()
            if isinstance(item, dict)
        ]
        rows.sort(
            key=lambda row: (
                str(row.get("status") or "") != "open",
                str(row.get("updated_at") or ""),
            )
        )
        return rows

    def event_by_idempotency_key(
        self,
        project_path: str,
        idempotency_key: str,
    ) -> dict[str, Any] | None:
        event = self.store.find_event_by_idempotency_key(
            project_path,
            idempotency_key,
        )
        return event.to_dict() if event is not None else None

    def observe_project_resume(
        self,
        *,
        stage: str,
        project_id: str,
        project_path: str,
        recovery_id: str,
        payload: dict[str, Any],
        actor_id: str = "user",
        idempotency_key: str | None = None,
        severity: str = "info",
    ) -> ObserverEvent:
        clean_stage = str(stage or "").strip().lower()
        if clean_stage not in {
            "requested",
            "confirmed",
            "dispatched",
            "stale",
            "rejected",
        }:
            raise ValueError(f"Unsupported project resume stage: {clean_stage}")
        clean_recovery_id = str(recovery_id or "").strip()
        if not clean_recovery_id:
            raise ValueError("recovery_id is required")
        body = dict(payload or {})
        body["actor_id"] = str(actor_id or "user").strip() or "user"
        return self.record(
            event_type=f"project.resume.{clean_stage}",
            project_id=self._project_id(project_path, project_id),
            project_path=project_path,
            source="session_recovery",
            subject_type="project_recovery",
            subject_id=clean_recovery_id,
            payload=body,
            session_id=(
                str(body.get("execution_session_id") or "").strip() or None
            ),
            conversation_id=f"recovery:{clean_recovery_id}",
            correlation_id=clean_recovery_id,
            severity=severity,
            idempotency_key=idempotency_key,
        )

    def observe_gateway_envelope(self, envelope: MessageEnvelope) -> ObserverEvent:
        return self.record(
            event_type="gateway.message.accepted",
            project_id=envelope.project_id,
            project_path=envelope.project_path,
            source="gateway",
            subject_type="gateway_message",
            subject_id=envelope.message_id,
            payload={"envelope": envelope.to_dict()},
            conversation_id=envelope.conversation_id,
            correlation_id=envelope.correlation_id or envelope.message_id,
            causation_id=envelope.causation_id,
        )

    def observe_binding_decision(
        self,
        envelope: MessageEnvelope,
        decision: BindingDecision,
    ) -> ObserverEvent:
        return self.record(
            event_type="gateway.binding.resolved",
            project_id=decision.project_id,
            project_path=decision.project_path,
            source="gateway",
            subject_type="binding_decision",
            subject_id=decision.decision_id,
            payload={
                "message_source": envelope.source,
                "decision": decision.to_dict(),
            },
            session_id=decision.session_id,
            conversation_id=decision.conversation_id,
            correlation_id=envelope.correlation_id or envelope.message_id,
            causation_id=envelope.message_id,
        )

    def observe_binding_failure(
        self,
        envelope: MessageEnvelope,
        error: Exception,
    ) -> ObserverEvent:
        return self.record(
            event_type="gateway.binding.failed",
            project_id=envelope.project_id,
            project_path=envelope.project_path,
            source="gateway",
            subject_type="gateway_message",
            subject_id=envelope.message_id,
            payload={
                "message_source": envelope.source,
                "error_type": type(error).__name__,
                "error": str(error),
            },
            conversation_id=envelope.conversation_id,
            correlation_id=envelope.correlation_id or envelope.message_id,
            causation_id=envelope.message_id,
            severity="error",
        )

    def observe_binding_rebound(
        self,
        *,
        project_id: str,
        project_path: str,
        result: dict[str, Any],
        actor_id: str,
        reason: str,
    ) -> ObserverEvent:
        binding = result.get("binding")
        binding = binding if isinstance(binding, dict) else {}
        previous = result.get("previous")
        previous = previous if isinstance(previous, dict) else None
        return self.record(
            event_type="binding.rebound",
            project_id=project_id,
            project_path=project_path,
            source="binding_engine",
            subject_type="conversation_binding",
            subject_id=str(binding.get("binding_id") or "binding"),
            payload={
                "binding": binding,
                "previous": previous,
                "actor_id": str(actor_id or "user"),
                "reason": str(reason or "").strip() or None,
            },
            session_id=str(binding.get("session_id") or "").strip() or None,
            conversation_id=(
                str(binding.get("conversation_id") or "").strip() or None
            ),
            correlation_id=str(binding.get("binding_id") or "").strip() or None,
        )

    def observe_binding_revoked(
        self,
        *,
        project_id: str,
        project_path: str,
        result: dict[str, Any],
        actor_id: str,
        reason: str,
    ) -> ObserverEvent:
        binding = result.get("binding")
        binding = binding if isinstance(binding, dict) else {}
        previous = result.get("previous")
        previous = previous if isinstance(previous, dict) else None
        return self.record(
            event_type="binding.revoked",
            project_id=project_id,
            project_path=project_path,
            source="binding_engine",
            subject_type="conversation_binding",
            subject_id=str(binding.get("binding_id") or "binding"),
            payload={
                "binding": binding,
                "previous": previous,
                "actor_id": str(actor_id or "user"),
                "reason": str(reason or "").strip() or None,
            },
            session_id=str(binding.get("session_id") or "").strip() or None,
            conversation_id=(
                str(binding.get("conversation_id") or "").strip() or None
            ),
            correlation_id=str(binding.get("binding_id") or "").strip() or None,
            severity="warning",
        )

    def observe_binding_conflict(
        self,
        *,
        project_id: str,
        project_path: str,
        source: str,
        channel_id: str,
        conversation_id: str,
        expected_version: int,
        actual_version: int,
        actor_id: str,
    ) -> ObserverEvent:
        subject_id = "|".join([source, channel_id, conversation_id])
        return self.record(
            event_type="binding.conflict",
            project_id=project_id,
            project_path=project_path,
            source="binding_engine",
            subject_type="conversation_binding",
            subject_id=subject_id,
            payload={
                "source": source,
                "channel_id": channel_id,
                "conversation_id": conversation_id,
                "expected_binding_version": int(expected_version),
                "actual_binding_version": int(actual_version),
                "actor_id": str(actor_id or "user"),
            },
            conversation_id=conversation_id,
            correlation_id=subject_id,
            severity="warning",
        )

    def timeline(
        self,
        project_path: str,
        *,
        limit: int = 100,
        after_sequence: int = 0,
        event_types: Iterable[str] | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            event.to_dict()
            for event in self.store.list_events(
                project_path,
                limit=limit,
                after_sequence=after_sequence,
                event_types=event_types,
                session_id=session_id,
                conversation_id=conversation_id,
            )
        ]

    def state(self, project_path: str, *, project_id: str = "") -> dict[str, Any]:
        return self.store.get_state(project_path, project_id=project_id)

    def build_context_pack(self, project_path: str, **kwargs) -> dict[str, Any]:
        """Bounded project facts for Session; no LLM calls or state mutations."""
        from backend.services.observer.project_context import build_context_pack
        return build_context_pack(project_path, **kwargs)

    def query_project_tasks(self, project_path: str, **kwargs) -> dict[str, Any]:
        """On-demand detail backed by the same sources as the context pack."""
        from backend.services.observer.project_context import query_project_tasks
        return query_project_tasks(project_path, **kwargs)

    def project_digest(
        self,
        project_path: str,
        *,
        project_id: str = "",
        max_risks: int = 50,
        max_actions: int = 12,
    ) -> dict[str, Any]:
        return self.project_digest_builder.build(
            self.state(project_path, project_id=project_id),
            max_risks=max_risks,
            max_actions=max_actions,
        )

    def project_snapshot(
        self,
        project_path: str,
        *,
        project_id: str = "",
        max_risks: int = 50,
    ) -> dict[str, Any]:
        state = self.state(project_path, project_id=project_id)
        return self.project_snapshot_from_state(state, max_risks=max_risks)

    def project_snapshot_from_state(
        self,
        state: dict[str, Any],
        *,
        max_risks: int = 50,
    ) -> dict[str, Any]:
        project = dict(state.get("project") or {})
        return {
            "schema": "syrbiogpt.observer.project-snapshot.v1",
            "project_id": state.get("project_id"),
            "project_path": state.get("project_path"),
            "observer_revision": int(state.get("revision") or 0),
            "updated_at": state.get("updated_at"),
            "last_event": dict(state.get("last_event") or {}),
            "project": {
                **project,
                "project_id": state.get("project_id"),
                "project_path": state.get("project_path"),
                "revision": int(state.get("revision") or 0),
                "updated_at": state.get("updated_at"),
                "task_status_counts": dict(state.get("task_status_counts") or {}),
            },
            "project_digest": self.project_digest_builder.build(
                state,
                max_risks=max_risks,
            ),
            "automatic_dispatch": False,
        }

    def resume_pack(
        self,
        project_path: str,
        *,
        project_id: str = "",
        max_tasks: int = 30,
        max_decisions: int = 20,
        max_artifacts: int = 30,
        max_sessions: int = 12,
        max_failures: int = 12,
    ) -> dict[str, Any]:
        state = self.state(project_path, project_id=project_id)
        pack = self.resume_pack_builder.build(
            state,
            max_tasks=max_tasks,
            max_decisions=max_decisions,
            max_artifacts=max_artifacts,
            max_sessions=max_sessions,
            max_failures=max_failures,
        )
        pack["project_digest"] = self.project_digest_builder.build(state)
        return pack

    def rebuild(self, project_path: str, *, project_id: str = "") -> dict[str, Any]:
        return self.store.rebuild_state(project_path, project_id=project_id)

    def diagnostics(
        self,
        project_path: str,
        *,
        project_id: str = "",
    ) -> dict[str, Any]:
        return self.store.diagnostics(project_path, project_id=project_id)

    def recovery_drill(
        self,
        project_path: str,
        *,
        project_id: str = "",
        repair_projection: bool = False,
    ) -> dict[str, Any]:
        return self.store.recovery_drill(
            project_path,
            project_id=project_id,
            repair_projection=repair_projection,
        )


observer_engine = ObserverEngine()
