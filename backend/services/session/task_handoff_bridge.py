"""Server-only glue from a bound Specialist Chat to immutable task evidence.

This is intentionally separate from SQL task commands. Resolving progress and
Chat Run records may do read-only filesystem/database work and must happen
before the planning transaction. Old/unbound records fail closed, not migrate.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from backend.services.session import specialist_chat_progress_service as progress
from backend.services.session.specialist_chat_run_service import specialist_chat_run_service as chat_runs
from backend.services.session.task_reference_service import history_for_turn, source_messages
from backend.services.session.execution_handoff_service import EVIDENCE_SOURCES_SCHEMA, compile_bundle


def _resolve_project(project):
    from backend.services.mapcore.binding import resolve
    if hasattr(project, "project_id") and hasattr(project, "project_path"):
        bound = project
    else:
        bound = resolve(str(project))
    if not bound or not getattr(bound, "project_id", ""):
        raise ValueError("Evidence handoff requires a bound MapCore project")
    return str(bound.project_id), str(bound.project_path)


def _read_clear_marker(project, chat_scope):
    """Read the existing visibility fence; never create/reset a generation."""
    from backend.services.mapcore.binding import resolve
    from backend.services.session.mapcore_session_store import SessionStore
    bound = project if hasattr(project, "project_id") and hasattr(project, "project_path") else resolve(str(project))
    if not bound:
        raise ValueError("Evidence handoff project binding is unavailable")
    if not isinstance(chat_scope, str) or not chat_scope.startswith(("roster:", "worker:")):
        raise ValueError("Invalid evidence Chat progress scope")
    identity = chat_scope.split(":", 1)[1]
    if not identity:
        raise ValueError("Invalid evidence Chat progress identity")
    return SessionStore(bound).read("chat-results:" + identity, "cleared_before")


def _moment(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Evidence Chat generation timestamp is unavailable")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid evidence Chat generation timestamp") from exc
    if result.tzinfo is None:
        raise ValueError("Evidence Chat timestamps require a timezone")
    return result.astimezone(timezone.utc)


def _observed_dependencies(source_ref, source):
    """Only a server-produced complete small-file read may pin byte evidence.

    quick_exec output (even JSON saying it has a hash) is not such a reader.
    The adapter owns this field; clients cannot submit it in tool arguments.
    """
    args = source.get("args") or {}
    result = source.get("result") or {}
    if (source_ref.get("kind") != "tool" or source.get("tool") != "project_files"
            or not isinstance(args, dict) or args.get("operation") != "read"
            or not isinstance(result, dict)):
        return None
    observed = result.get("_evidence_dependencies")
    if observed is None:
        return None
    if not isinstance(observed, dict) or set(observed) != {"files"}:
        raise ValueError("Invalid server file-read evidence fingerprint")
    files = observed["files"]
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise ValueError("File-read evidence must identify exactly its observed file")
    if not result.get("path") or files[0].get("path") != result["path"]:
        raise ValueError("File-read evidence fingerprint does not match its returned path")
    return deepcopy(observed)


def prepare_handoff(project, plan, *, specialist_id, chat_scope, chat_run_id="", chat_session_id="", reference_messages=None):
    """Compile selected observations from server-loaded, identity-bound sources.

    No model field can select a project, Specialist, conversation, dependency
    fingerprint or authority. Missing sources are a no-op for legacy plans.
    Existing Chat receipts without durable owner/session binding are not
    retroactively upgraded. They can still be inspected through legacy Chat.
    """
    if not isinstance(plan, dict):
        raise ValueError("A task Plan is required")
    if any(key in plan for key in ("evidence_handoff", "handoff_bundle", "handoff_version", "verified")):
        raise ValueError("Evidence snapshots and verification status are server-owned")
    candidates = plan.get("evidence_sources")
    if candidates is None or candidates == []:
        return None
    error = next(Draft202012Validator(EVIDENCE_SOURCES_SCHEMA).iter_errors(candidates), None)
    if error:
        raise ValueError("Invalid evidence sources: " + error.message)
    if not specialist_id or not chat_scope or not chat_session_id or not chat_run_id:
        raise ValueError("Evidence requires the bound Specialist Chat scope, session and current Chat Run")
    project_id, project_path = _resolve_project(project)
    project_root = Path(project_path).resolve()
    cleared_before = _read_clear_marker(project, chat_scope)
    cleared_moment = _moment(cleared_before) if cleared_before is not None else None
    run_cache = {}

    def checked_run(run_id, *, current=False):
        if not isinstance(run_id, str) or not re.fullmatch(r"chr_[A-Za-z0-9]+", run_id):
            raise ValueError("Evidence Chat Run identity is unavailable")
        if run_id not in run_cache:
            try:
                run_cache[run_id] = chat_runs.get(project_path, run_id)
            except (OSError, KeyError, RuntimeError, ValueError) as exc:
                raise ValueError("Evidence Chat Run binding is unavailable") from exc
        row = run_cache[run_id]
        if (not isinstance(row, dict) or row.get("run_id") != run_id
                or row.get("specialist_instance_id") != specialist_id
                or row.get("gateway_session_id") != chat_session_id
                or not row.get("project_path") or Path(row["project_path"]).resolve() != project_root):
            raise ValueError("Evidence source belongs to another project, Specialist or Chat session")
        roster = row.get("roster_entry_id")
        if roster:
            expected_scope = "roster:" + str(roster)
        elif type(row.get("worker_id")) is int and row["worker_id"] > 0:
            expected_scope = "worker:" + str(row["worker_id"])
        else:
            raise ValueError("Evidence Chat Run has no durable progress scope")
        if expected_scope != chat_scope:
            raise ValueError("Evidence progress scope does not match its bound Chat Run")
        if cleared_moment is not None and _moment(row.get("created_at")) < cleared_moment:
            raise ValueError("Evidence Chat Run predates the cleared conversation")
        if current and row.get("status") not in {"queued", "running", "completed"}:
            raise ValueError("The current Chat Run no longer authorizes a task submission")
        return row

    checked_run(chat_run_id, current=True)
    original_messages = source_messages(reference_messages or [])
    current_message = next((row for row in reversed(original_messages)
                            if row.get("chat_run_id") == chat_run_id or row.get("id") == "boss_" + chat_run_id), None)
    # Tools can cite a prior receipt without a user-message fact. In that case
    # no human history is needed; user citations always need the exact bound
    # current-turn cut to prevent queued future messages becoming "current".
    if any(item["source_ref"]["kind"] == "user" for item in candidates) and current_message is None:
        raise ValueError("User evidence requires original history containing this Chat turn")
    trusted_history = history_for_turn(original_messages, current_message, chat_run_id) if current_message else []
    user_by_id = {row["id"]: row for row in trusted_history}
    prepared = deepcopy(candidates)
    for item in prepared:
        ref = item["source_ref"]
        if ref["kind"] == "user" and ref["message_id"] == "current":
            ref["message_id"] = current_message["id"]

    progress_cache = {}

    def receipt_loader(scope, progress_id):
        if scope != chat_scope:
            raise ValueError("Evidence loader scope mismatch")
        if progress_id not in progress_cache:
            value = progress.load(project_path, chat_scope, progress_id)
            if not isinstance(value, dict) or value.get("progress_id") != progress_id:
                raise ValueError("Evidence progress does not belong to this Chat scope")
            checked_run(value.get("chat_run_id"))
            # Preserve original receipts; add only redundant server scope labels
            # on this private copy, never mutate the durable progress record.
            progress_cache[progress_id] = {**deepcopy(value), "project_id": project_id,
                "specialist_id": specialist_id, "chat_scope": chat_scope}
        return deepcopy(progress_cache[progress_id])

    def message_loader(scope, message_id):
        if scope != chat_scope:
            raise ValueError("Evidence loader scope mismatch")
        value = user_by_id.get(message_id)
        if not value:
            raise ValueError("User evidence is not in the bound current-turn history")
        source_run_id = value.get("chat_run_id")
        if not source_run_id and str(value["id"]).startswith("boss_chr_"):
            source_run_id = str(value["id"])[5:]
        checked_run(source_run_id)
        return {**deepcopy(value), "project_id": project_id, "specialist_id": specialist_id, "chat_scope": chat_scope}

    # Legacy receipts generally lack observation-time fingerprints. Do not
    # synthesize them from today's files. Only new, server-owned complete-read
    # metadata can supply dependencies; arbitrary execution stdout cannot.
    return compile_bundle(prepared, project_id=project_id, specialist_id=specialist_id,
        chat_scope=chat_scope, receipt_loader=receipt_loader, user_message_loader=message_loader,
        dependency_resolver=_observed_dependencies)
