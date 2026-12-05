"""Code-defined event vocabulary. Semantic intent is quoted, never inferred."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass


@dataclass(frozen=True)
class Actor:
    """Created by a trusted service adapter, never deserialized from tool args."""

    kind: str
    actor_id: str
    chat_session_id: str = ""
    execution_run_id: str = ""

    def __post_init__(self):
        if self.kind not in {"human", "specialist", "system"} or not self.actor_id:
            raise ValueError("A trusted human, specialist or system actor is required")
        if any(
            len(v) > limit
            for v, limit in (
                (self.actor_id, 200),
                (self.chat_session_id, 240),
                (self.execution_run_id, 200),
            )
        ):
            raise ValueError("Actor identity exceeds its storage limit")


# Label, notification audience, allowed target types. A model cannot invent an
# event saying a file moved or a user accepted a goal.
EVENTS = {
    "execution.cancel_requested": ("Run cancellation requested; return to its Plan after verified cleanup", "owner", {"task"}),
    "execution.publication_recovery_requested": ("Verified outputs queued for publication recovery; analysis is not rerun", "related", {"task"}),
    "task.version_discarded": ("Task version discarded; latest retained results selected", "project", {"task"}),
    "task.plan_discarded": ("Task Plan discarded; latest retained results selected", "project", {"task"}),
    "task.results_rejected": ("Version results rejected; same Task Plan ready to run", "project", {"task"}),
    "task.results_discarded": ("Run outputs discarded; Task Plan and history retained", "project", {"task"}),
    "execution.evidence_checked": ("Run evidence checked; results not yet published", "log_only", {"task"}),
    "execution.acceptance_checked": ("Original-request acceptance checked; publication is separate", "log_only", {"task"}),
    "file.acceptance_repair_prepared": ("Private Run repair prepared under its frozen contract", "log_only", {"file_operation"}),
    "task.results_published": ("Task Unit results published with recoverable prior files", "project", {"task"}),
    "task.files_changed": ("Task folder availability changed; plan and result status unchanged", "related", {"task"}),
    "file.index_updated": ("File index updated", "log_only", {"file_entry"}),
    "file.external_observed": ("External file change observed; not a task completion", "project", {"file_operation"}),
    "workspace.view_updated": (
        "Workspace layout/team presentation updated",
        "log_only",
        {"workspace_view"},
    ),
    "file.change_proposed": ("File change proposed; files unchanged", "owner", {"file_operation"}),
    "file.change_approved": (
        "File change approved; paths reserved",
        "log_only",
        {"file_operation"},
    ),
    "file.change_applied": ("File change verified and applied", "project", {"file_operation"}),
    "file.change_restored": (
        "File change reversed without overwriting newer files",
        "project",
        {"file_operation"},
    ),
    "file.change_cancelled": ("Unapplied file change cancelled", "owner", {"file_operation"}),
    "file.recovery_required": (
        "File change needs recovery; path reservation retained",
        "project",
        {"file_operation"},
    ),
    "execution.confirmed": (
        "Execution contract confirmed; not started",
        "log_only",
        {"execution_contract"},
    ),
    "execution.checkpoint_saved": (
        "Execution checkpoint saved",
        "log_only",
        {"execution_checkpoint"},
    ),
    "execution.checkpoint_linked": ("Current execution checkpoint advanced", "log_only", {"task"}),
    "execution.attempt_prepared": (
        "Another execution attempt prepared; plan edition unchanged",
        "related",
        {"task"},
    ),
    "execution.pause_requested": (
        "Pause requested; awaiting Runtime acknowledgement",
        "related",
        {"task"},
    ),
    "execution.paused": ("Runtime acknowledged a safe pause", "related", {"task"}),
    "execution.resumed": ("Paused execution resumed", "related", {"task"}),
    "execution.stop_requested": (
        "Stop requested; process exit is not yet confirmed",
        "related",
        {"task"},
    ),
    "execution.withdrawn": ("Execution start withdrawn before Runtime launch", "related", {"task"}),
    "execution.reviewed": (
        "Execution result reviewed; not human goal acceptance",
        "project",
        {"task"},
    ),
    "artifact.plan_superseded": (
        "Expected output superseded; no file was deleted",
        "related",
        {"artifact"},
    ),
    "task.plan_saved": ("Plan revision saved", "log_only", {"task_plan"}),
    "task.draft_linked": (
        "Task draft pointer updated; approved plan unchanged",
        "log_only",
        {"task"},
    ),
    "task.proposal_superseded": (
        "Change proposal superseded; original plan is unchanged",
        "owner",
        {"task_proposal"},
    ),
    "planning.session_bound": (
        "Planning Session binding recorded",
        "log_only",
        {"execution_session"},
    ),
    "entity.imported": ("Historical record imported; no new execution", "log_only", None),
    "project.goal_changed": ("Project goal updated", "project", {"project_goal"}),
    "specialist.goals_changed": ("Specialist goals updated", "owner", {"specialist_goal"}),
    "aim.updated": ("Aim updated", "owner", {"aim"}),
    "aim.removed": ("Unaccepted, unreferenced aim removed; history retained", "owner", {"aim"}),
    "goal.scope_advanced": (
        "Goal scope version advanced",
        "log_only",
        {"project_goal", "specialist_goal"},
    ),
    "aim.completion_requested": ("Aim awaits human acceptance", "owner", {"aim"}),
    "aim.accepted": ("Aim accepted by a human", "owner", {"aim"}),
    "aim.rejected": ("Aim acceptance rejected by a human", "owner", {"aim"}),
    "task.created": ("Task plan saved; not started", "project", {"task"}),
    "task.plan_updated": (
        "Task plan updated; execution is a separate operation",
        "related",
        {"task"},
    ),
    "task.reference_attached": (
        "User reference attached; execution has not started",
        "related",
        {"task"},
    ),
    "task.proposal_saved": (
        "Change proposal saved; original plan is unchanged",
        "owner",
        {"task_proposal"},
    ),
    "task.proposal_adopted": (
        "Change proposal adopted; not an execution result",
        "owner",
        {"task_proposal"},
    ),
    "task.proposal_discarded": ("Change proposal discarded", "owner", {"task_proposal"}),
    "task.status_changed": ("Task execution status changed", "related", {"task"}),
    "task.completed": ("Task execution completed; not human goal acceptance", "project", {"task"}),
    "task.deleted": ("Task removed from the live map", "project", {"task"}),
    "task.restored": ("Task and its results restored", "project", {"task"}),
    "task.merged": (
        "Task results merged; original execution provenance retained",
        "project",
        {"task"},
    ),
    "task.location_changed": (
        "Task result folder moved; scientific plan unchanged",
        "project",
        {"task"},
    ),
    "dependency.updated": ("Task input relationship updated", "related", {"dependency"}),
    "execution.recorded": (
        "Execution record updated",
        "log_only",
        {"execution_run", "execution_contract"},
    ),
    "artifact.registered": ("Artifact registered", "related", {"artifact"}),
    "artifact.revalidated": ("File matches its original verified content again", "related", {"artifact"}),
    "artifact.moved": (
        "Artifact location updated after file-operation verification",
        "related",
        {"artifact"},
    ),
    "artifact.deleted": ("Artifact removal verified", "related", {"artifact"}),
    "artifact.unavailable": (
        "Artifact is no longer available at its recorded location",
        "related",
        {"artifact"},
    ),
    "entity.updated": ("Project record updated", "related", None),
}


def field_diff(before: dict, after: dict) -> dict:
    """Lossless top-level diff; distinguish an absent field from JSON null."""
    result = {}
    for key in sorted(before.keys() | after.keys()):
        if key in before and key in after and before[key] == after[key]:
            continue
        result[key] = {
            "before_present": key in before,
            "after_present": key in after,
            "before": deepcopy(before.get(key)),
            "after": deepcopy(after.get(key)),
        }
    return result


def describe(
    event_type: str, entity_type: str, entity_id: str, payload: dict, actor: Actor, intent: str = ""
) -> tuple[str, str]:
    if event_type not in EVENTS:
        raise ValueError("Unknown MapCore event type")
    label, audience, kinds = EVENTS[event_type]
    if kinds and entity_type not in kinds:
        raise ValueError("Event type does not match its target")
    if event_type in {"aim.accepted", "aim.rejected"} and actor.kind != "human":
        raise ValueError("Only the human acceptance adapter can record acceptance")
    if event_type == "file.change_approved" and actor.kind != "human":
        raise ValueError("Only the human file adapter can approve file changes")
    if event_type in {"file.change_applied", "file.change_restored", "file.recovery_required", "file.external_observed", "file.acceptance_repair_prepared"} and (
        actor.kind != "system" or actor.actor_id != "mapcore-file-service"
    ):
        raise ValueError("Only File Service can record a verified file-operation outcome")
    name = str(payload.get("task_no") or payload.get("title") or entity_id)
    name = " ".join(name.split())[:120]
    summary = f"{name}: {label}."
    if intent:
        # Quoted intent is distinct from a verified outcome. It is data, not a
        # command, and is neither rewritten nor interpreted by another LLM.
        summary += " Requested change: " + " ".join(str(intent).split())[:240]
    return summary, audience
