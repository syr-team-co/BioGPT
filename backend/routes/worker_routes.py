from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shlex
import traceback
from string import Template
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from types import SimpleNamespace
from backend.services.shared.performance_trace import traced_entry, traced_span, record_event, record_usage

import redis
from backend.services.biolab.worker.worker_task_runner_service import dispatch_task
from flask import Blueprint, Response, current_app, jsonify, request, send_file, stream_with_context
from flask_socketio import SocketIO
from openai import OpenAI

from app_config import CONFIG
from backend.extensions import db
from backend.services.biolab.project_flow_service import (
    build_worker_project_awareness_text,
    extract_project_flow_delta,
    persist_project_flow_delta,
    publish_plan_update,
)
from backend.services.biolab.task_capability_service import (
    can_reuse_runtime_capability_preflight,
    capability_preflight_block_message,
    preflight_task_card_capabilities,
)
from backend.services.biolab.task_dependency_resolver_service import (
    dependency_readiness,
)
from backend.services.biolab.task_output_layout_service import (
    STANDARD_OUTPUT_DIRECTORIES,
    finalize_task_report,
    publish_task_output_attempt,
    prepare_task_output_layout,
    runtime_task_action,
    trash_task_outputs,
    update_task_output_manifest,
)
from backend.services.biolab.worker.container_runtime_service import (
    ContainerManager,
    PROJECT_DATA_MOUNT,
    WORKER_WORKSPACE_MOUNT,
    resolve_project_data_dir,
)
from backend.services.biolab.worker.worker_runtime_service import CANONICAL_CONDA_PREFIX, WorkerRuntime
from backend.services.files.chat_attachment_service import (
    build_model_user_content,
    normalize_project_attachments,
    normalize_worker_attachments,
    resolve_worker_attachment_file,
    save_worker_attachment,
)
from backend.services.biolab.worker.worker_binding_service import (
    ensure_plan_worker_binding,
    find_project_roster_binding,
    resolve_worker_name_for_project,
)
from backend.services.biolab.worker.worker_execution_service import (
    prepare_worker_context as prepare_worker_context_impl,
)
from backend.services.biolab.worker.worker_execution_service import (
    run_worker_task_sync as run_worker_task_sync_impl,
)
from backend.services.biolab.worker.worker_execution_service import validate_worker_task_payload
from backend.services.biolab.worker.worker_execution_service import run_tool_loop_acceptance_gate
from backend.services.biolab.worker.acceptance_gate_service import acceptance_gate_blocks_completion, required_acceptance_blocked
from backend.services.biolab.worker.worker_execution_session_service import (
    EXECUTION_ACTION_SESSION_PROTOCOL,
    build_execution_session_details,
    build_execution_session_summary,
    cancel_execution_action,
    confirm_execution_action,
    get_confirmed_execution_action_authorization,
    get_execution_action,
    get_execution_session,
    get_execution_session_kernel_state,
    get_latest_worker_execution_session,
    list_execution_sessions,
    list_execution_session_steps,
    list_waiting_execution_actions,
    mark_execution_runtime_slot_running,
    propose_execution_action,
    record_execution_action_project_map_claim,
    record_execution_action_tool_event,
    release_execution_runtime_slot,
    resolve_execution_action_reference,
    reserve_execution_runtime_slot,
    set_execution_action_pause,
    stop_execution_action,
    update_execution_action_output_bundle,
    update_execution_action_status,
    update_execution_session_kernel_state,
)
from backend.services.biolab.worker.worker_memory_service import worker_memory
from backend.services.biolab.worker.worker_external_skill_service import (
    import_clawhub_skill_for_worker,
    save_agent_skill_markdown_for_worker,
)
from backend.services.biolab.worker.worker_profile_service import (
    export_worker_memory_bundle,
    list_package_profiles,
    upsert_package_profile,
)
from backend.services.biolab.worker.worker_registry_service import (
    append_worker_install_record,
    create_worker_workspace_entry,
    create_worker_record,
    delete_worker_workspace_entry,
    delete_worker_local_skill,
    delete_worker_record,
    ensure_worker_openclaw_workspace,
    find_worker_by_name,
    get_worker_record,
    get_worker_runtime_settings,
    get_worker_stats,
    get_worker_stats_map,
    list_skill_cards,
    read_experience_pack,
    write_experience_pack,
    append_experience_pack_entry,
    append_analysis_experience_entry,
    read_tool_notes,
    list_worker_workspace_directory,
    read_worker_workspace_file,
    rename_worker_workspace_entry,
    write_worker_workspace_file,
    write_tool_notes,
    list_worker_local_skills,
    list_worker_skill_runs,
    create_skill_card,
    update_skill_card,
    delete_skill_card,
    promote_skill_card_to_local_skill,
    list_worker_records,
    list_workers_by_type,
    update_worker_local_skill,
    update_worker_record,
    update_worker_snapshot_metadata,
    latest_worker_snapshot_metadata,
)
from backend.services.biolab.worker.worker_registry_service import (
    pick_best_global_worker as pick_best_global_worker_registry,
)
from backend.services.biolab.worker.worker_repo_skill_service import (
    fetch_repo_snapshot,
    ingest_repo_as_worker_skill,
    resolve_repo_install_spec,
)
from backend.services.biolab.worker.worker_result_review_service import (
    build_artifact_snapshots,
    result_digest_completes_action,
)
from backend.services.biolab.worker.worker_skill_registry_service import (
    build_worker_openai_tools,
    build_worker_skill_usage_prompt,
)
from backend.services.biolab.worker.specialist_quick_exec_service import (
    execute_specialist_quick_exec,
)
from backend.services.biolab.worker.worker_sync_stream_service import (
    build_worker_sync_stream_response,
)
from backend.services.biolab.worker.agent_session_service import (
    agent_session_context_status,
    agent_session_key,
    append_agent_session_message,
    chat_agent_session,
    load_agent_session_messages,
    load_agent_session_summary,
    reset_agent_session,
)
from backend.services.biolab.worker.worker_agent_loop_service import run_worker_agent_turn
from backend.services.biolab.worker.worker_agent_turn_service import (
    dispatch_agent_turn,
    list_running_turns,
    read_turn_status,
    request_turn_pause,
    request_turn_resume,
    request_turn_stop,
)
from backend.services.biolab.workspace.workflow_run_bundle_service import (
    load_latest_run_summary,
    load_run_graph_bundle,
    sync_run_plan_bundle,
)
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import (
    _normalize_project_path,
    worker_chat_dir_path,
    worker_chat_history_path,
)
from backend.services.files.file_meta_registry_service import (
    get_file_bundle_by_path,
    get_folder_file_notes_entries,
)
from backend.services.files.file_share_pack_context_service import (
    append_share_pack_source_summary,
    build_share_pack_source_summary,
)
from backend.services.files.output_bundle_service import build_output_bundle
from backend.services.gateway.binding_engine import BindingResolutionError
from backend.services.gateway.gateway_engine import worker_gateway
from backend.services.shared.chat_history_archive_service import append_history_message
from backend.services.shared.context_compiler_service import (
    compile_file_notes_cards,
    estimate_tokens,
    truncate_text_by_tokens,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.openai_client_service import resolve_openai_route
from backend.services.shared.plan_normalization_service import (
    assign_node_to_worker,
    ensure_plan_worker_assignments,
)
from backend.services.shared.plan_runtime_service import update_plan_node_runtime
from backend.services.shared.prompt_loader import load_prompt
from backend.services.shared.user_settings_service import (
    get_biolab_context_strategy_settings,
    get_biolab_memory_settings,
    get_biolab_token_budgets_settings,
    get_worker_repo_skill_defaults_settings,
    get_worker_skill_runtime_settings,
)
from backend.services.session.specialist_chat_run_service import (
    SpecialistChatRunAborted,
    SpecialistChatRunConflictError,
    SpecialistChatRunNotFoundError,
    specialist_chat_run_service,
)
from backend.services.specialist.legacy_binding_bridge_service import (
    ensure_legacy_worker_project_instance,
)
from backend.services.specialist.legacy_worker_runtime_adapter import (
    LegacyWorkerRuntimeAdapter,
)
from backend.services.specialist.instance_context_service import (
    specialist_instance_context,
)
from backend.services.specialist.package_system_service import (
    PackageEnvironmentCaptureError,
)
from backend.services.specialist.project_workspace_tool_service import (
    read_project_specialist_file,
    write_project_specialist_file,
)
from backend.services.specialist.specialist_system_service import specialist_system

_threading = threading

socketio = SocketIO(message_queue=CONFIG.redis_url)
logger = get_logger(__name__)
PROJECT_BASE_DIR = str(Path(__file__).resolve().parents[2])
WORKER_LOG_CHANNEL = "worker_logs"
WORKER_CHAT_HISTORY_MAX = 80
WORKER_CHAT_KEY_PREFIX = "biolab:worker_chat"
WORKER_TASK_LOG_KEY_PREFIX = "biolab:worker_task_log"
WORKER_CHAT_TOOL_MAX_ROUNDS = 12
TRAIN_CHAT_WORKDIR = PROJECT_DATA_MOUNT


def _train_chat_workdir(*, worker_id: int = 0, worker: Any | None = None) -> str:
    """Return the Package Manager cwd from worker.json runtime settings."""
    try:
        resolved_worker_id = int(worker_id or getattr(worker, "id", 0) or 0)
    except Exception:
        resolved_worker_id = 0
    if resolved_worker_id > 0:
        try:
            runtime = get_worker_runtime_settings(resolved_worker_id)
            return str(runtime.get("package_manager_cwd") or TRAIN_CHAT_WORKDIR).strip() or TRAIN_CHAT_WORKDIR
        except Exception as exc:
            log_warning("[TrainChat] Failed to load worker runtime cwd from worker.json:", exc)
    return TRAIN_CHAT_WORKDIR


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))


def _estimate_message_item_tokens(item: dict[str, Any]) -> int:
    if not isinstance(item, dict):
        return 0
    total = estimate_tokens(item.get("content")) + 4
    if item.get("name"):
        total += estimate_tokens(str(item.get("name")))
    tool_calls = item.get("tool_calls")
    if tool_calls:
        try:
            total += estimate_tokens(json.dumps(tool_calls, ensure_ascii=False, sort_keys=True))
        except Exception:
            total += estimate_tokens(str(tool_calls))
    return total


def _estimate_openai_message_tokens(messages: list[dict[str, Any]] | None) -> int:
    total = 0
    for item in messages or []:
        total += _estimate_message_item_tokens(item)
    return total


WORKER_CHAT_SYSTEM_PROMPT_TEMPLATE = Path(__file__).resolve().parents[1] / "prompts" / "worker_chat_system_prompt.txt"


def _load_worker_chat_system_prompt_template() -> str:
    try:
        return WORKER_CHAT_SYSTEM_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    except Exception:
        return (
            "[BioLab Worker Runtime]\n"
            "You are a BioLab worker speaking to the user.\n\n"
            "[Worker Identity]\n"
            "Name: ${worker_name}\n"
            "Type: ${worker_type}\n"
            "Worker DB ID: ${worker_id_display}\n"
            "Current persistent persona prompt:\n${persona_prompt}\n${skill_playbook_block}\n\n"
            "[BioLab Project Context]\n"
            "Project data root visible to you: ${project_data_mount}\n\n"
            "Project awareness / living plan state:\n${project_awareness_text}\n\n"
            "${selected_script_block}\n\n"
            "[Response Rules]\n"
            "Respond as this worker to the user with concise operational detail.\n"
        )


def _build_worker_tool_notes_block(worker_id: int) -> str:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return ""
    try:
        notes = read_tool_notes(worker_db_id=safe_worker_id).strip()
    except Exception as exc:
        log_warning("[WorkerChat] Failed to load TOOLS.md:", exc)
        return ""
    if not notes:
        return ""
    from backend.services.specialist.prompt_context_service import bounded_context_file
    return "\n[Worker TOOLS.md]\n" + bounded_context_file("TOOLS.md", notes) + "\n"


def _build_worker_chat_system_prompt(
    *,
    worker_name: str,
    worker_type: str,
    worker_id: int,
    persona_prompt: str,
    folder: str,
    task_text: str,
    script_text: str,
    skill_playbook: str,
    project_awareness_text: str = "",
    include_runtime_environment: bool = True,
    specialist_instance_id: str = "",
) -> str:
    instance_context = None
    workspace_context = ""
    if specialist_instance_id:
        from backend.services.specialist.prompt_context_service import (
            load_instance_prompt_context, render_instance_prompt_context,
        )
        instance_context = load_instance_prompt_context(project_path=folder,
            specialist_instance_id=specialist_instance_id, worker_id=worker_id)
        workspace_context = render_instance_prompt_context(instance_context)
        worker_name, worker_type = instance_context["worker_name"], instance_context["worker_type"]
        # SOUL.md is the editable instance persona. Do not inject a conflicting
        # cached/library persona alongside it after the user edits that file.
        persona_prompt = "" if instance_context["files"].get("SOUL.md") else instance_context["persona_prompt"]
        from backend.services.specialist.skill_catalog_service import load_skill_catalog, render_skill_catalog
        skill_playbook = render_skill_catalog(load_skill_catalog(project_path=folder,
            specialist_instance_id=specialist_instance_id, worker_id=worker_id), read_tool="read_specialist_file")
    values = {
        "worker_workspace_mount": WORKER_WORKSPACE_MOUNT,
        "project_data_mount": PROJECT_DATA_MOUNT,
        "worker_name": worker_name or "Worker",
        "worker_type": worker_type,
        "worker_id_display": worker_id if worker_id > 0 else "unknown",
        "persona_prompt": persona_prompt,
        "skill_playbook_block": f"\n{skill_playbook}\n" if skill_playbook else "",
        "runtime_environment_block": (
            _build_worker_runtime_environment_block(
                worker_id=worker_id,
                worker_name=worker_name or "Worker",
                worker_type=worker_type,
                folder=folder,
            )
            if include_runtime_environment and instance_context is None
            else ""
        ),
        # The legacy runtime inspection also persists TOOLS.md into the library.
        # Project turns use their own verified workspace facts, with no such write.
        "worker_tool_notes_block": "" if instance_context is not None else _build_worker_tool_notes_block(worker_id),
        "project_awareness_text": project_awareness_text or "(no project awareness snapshot available)",
        "task_text": task_text,
        "script_text": script_text,
        "selected_script_block": (
            "[Script explicitly supplied for this turn]\n" + script_text
            if script_text and script_text != "(no recent script found)" else ""
        ),
    }
    from backend.services.mapcore.binding import resolve
    if resolve(folder):
        from backend.services.session.mapcore_chat_adapter import prompt
        rendered = prompt(values)
    else:
        rendered = Template(_load_worker_chat_system_prompt_template()).safe_substitute(values).strip()
    from backend.services.files.image_view_service import VISUAL_INSTRUCTIONS
    from backend.services.specialist.dependency_setup_policy import PLANNING_POLICY
    return (rendered + ("\n\n" + workspace_context if workspace_context else "")
            + "\n\n" + VISUAL_INSTRUCTIONS + "\n\n" + PLANNING_POLICY)


WORKER_CHAT_RENDERED_PROMPT_FILE = "worker_chat_system_prompt.rendered.txt"
WORKER_CHAT_RENDERED_PROMPT_DIR = "rendered_prompts"
WORKER_RUNTIME_TOOLS_MD_BEGIN = "<!-- AUTO-GENERATED: worker_runtime_inspect -->"
WORKER_RUNTIME_TOOLS_MD_END = "<!-- /AUTO-GENERATED: worker_runtime_inspect -->"
WORKER_RUNTIME_INSPECT_TOOLS = ("conda", "mamba", "micromamba", "python3", "python", "pip", "R", "Rscript", "wget", "curl", "git")
KEY_PACKAGE_SUMMARY_NAMES = {
    "seurat", "seuratobject", "singlecellexperiment", "singler", "celldex", "scater", "scran",
    "deseq2", "edger", "limma", "monocle3", "harmony", "azimuth", "tidyverse", "matrix",
    "clusterprofiler", "enrichplot", "org.hs.eg.db", "org.mm.eg.db", "biomaRt", "biomart",
    "msigdbr", "gsva", "gseabase", "ucell", "scdblfinder", "doubletfinder", "clustree",
    "scanpy", "anndata", "numpy", "pandas", "scipy", "matplotlib", "seaborn", "scikit-learn",
}
SCRNA_R_KEY_PACKAGE_PATTERNS = (
    r"^org\.[a-z0-9]+\.eg\.db$",
    r"^bsgenome\.",
    r"^txdb\.",
    r"^ensdb\.",
    r"^annotationdbi$",
    r"^clusterprofiler$",
    r"^enrichplot$",
    r"^reactomepa$",
    r"^msigdbr$",
    r"^gsva$",
    r"^gseabase$",
    r"^biomart$",
    r"^biomaRt$",
    r"^scdblfinder$",
    r"^doubletfinder$",
    r"^celldex$",
    r"^singler$",
    r"^singlecellexperiment$",
    r"^summarizedexperiment$",
    r"^seurat",
    r"^harmony$",
    r"^azimuth$",
)


def _format_worker_runtime_tool_line(name: str, info: Any) -> str:
    data = info if isinstance(info, dict) else {}
    if not data.get("available"):
        return f"- {name}: not found"
    path = str(data.get("path") or "").strip() or "unknown path"
    version = str(data.get("version") or "").strip()
    source = str(data.get("source") or "").strip()
    parts = [path]
    if version:
        parts.append(version)
    if source:
        parts.append(source)
    return f"- {name}: " + " · ".join(parts)


def _is_scrna_seurat_worker_type(worker_type: str) -> bool:
    text = str(worker_type or "").casefold()
    return any(marker in text for marker in ("scrna", "singlecell", "single-cell", "seurat", "bioconductor"))


def _is_scrna_r_key_package(name: str) -> bool:
    clean = str(name or "").strip()
    if not clean:
        return False
    folded = clean.casefold()
    return any(re.match(pattern, folded, flags=re.IGNORECASE) for pattern in SCRNA_R_KEY_PACKAGE_PATTERNS)


def _select_key_package_profile_lines(worker_id: int, *, worker_type: str = "", limit: int = 30) -> list[str]:
    try:
        rows = list_package_profiles(worker_db_id=worker_id, limit=5000)
    except Exception:
        return []
    selected = []
    scrna_seurat_worker = _is_scrna_seurat_worker_type(worker_type)
    for row in rows:
        name = str(getattr(row, "package_name", "") or "").strip()
        if not name:
            continue
        source = str(getattr(row, "source", "") or "").strip()
        name_key = name.casefold()
        pkg_type = str(getattr(row, "package_type", "") or "").strip() or "package"
        pkg_type_key = pkg_type.casefold()
        is_explicit_install = bool(source and source != "base_image")
        is_global_key = name_key in {item.casefold() for item in KEY_PACKAGE_SUMMARY_NAMES}
        is_scrna_r_key = scrna_seurat_worker and pkg_type_key in {"r", "bioconductor", "bioc"} and _is_scrna_r_key_package(name)
        if not (is_explicit_install or is_global_key or is_scrna_r_key):
            continue
        version = str(getattr(row, "version_installed", "") or "").strip()
        source_text = f"; source={source}" if source else ""
        selected.append(f"- {name} ({pkg_type})" + (f": {version}" if version else "") + source_text)
        if len(selected) >= limit:
            break
    return selected


def _render_worker_runtime_environment_snapshot(
    *,
    worker_id: int,
    worker_name: str,
    worker_type: str = "",
    folder: str = "",
    state: dict[str, Any] | None = None,
    env_prefix: str = "",
) -> str:
    safe_worker_id = int(worker_id or 0)
    if state is None:
        try:
            state = WorkerRuntime.inspect(safe_worker_id, host_work_dir=folder or None)
        except Exception as exc:
            state = {"worker_id": safe_worker_id, "tools": {}, "error": str(exc)}
    tools = state.get("tools") if isinstance(state, dict) else {}
    if not isinstance(tools, dict):
        tools = {}
    if not env_prefix:
        try:
            env_prefix = WorkerRuntime.env_prefix(safe_worker_id, host_work_dir=folder or None)
        except Exception:
            env_prefix = ""

    lines = [
        WORKER_RUNTIME_TOOLS_MD_BEGIN,
        "## Runtime Environment Snapshot",
        f"Updated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"Worker: {worker_name or 'Worker'} ({safe_worker_id if safe_worker_id > 0 else 'unknown'})",
    ]
    container_name = str((state or {}).get("container_name") or "").strip() if isinstance(state, dict) else ""
    if container_name:
        lines.append(f"Container: {container_name}")
    checked_at = str((state or {}).get("checked_at") or "").strip() if isinstance(state, dict) else ""
    if checked_at:
        lines.append(f"Inspected at: {checked_at}")
    if isinstance(state, dict) and state.get("error"):
        lines.append(f"Inspect error: {state.get('error')}")
    lines.append("")
    lines.append("### Runtime tools")
    for name in WORKER_RUNTIME_INSPECT_TOOLS:
        if name in tools or name in {"conda", "python3", "python", "pip", "R", "Rscript"}:
            lines.append(_format_worker_runtime_tool_line(name, tools.get(name)))
    if env_prefix:
        lines.extend(["", "### PATH hint", "```bash", env_prefix, "```"])
    package_lines = _select_key_package_profile_lines(safe_worker_id, worker_type=worker_type)
    if package_lines:
        lines.extend(["", "### Key package profile summary", *package_lines])
    lines.append(WORKER_RUNTIME_TOOLS_MD_END)
    return "\n".join(lines).strip() + "\n"


def _replace_auto_section(text: str, section: str, begin: str, end: str) -> str:
    current = str(text or "").rstrip()
    legacy_heading = r"(?:## Runtime Environment Snapshot\s*)?"
    pattern = re.compile(legacy_heading + re.escape(begin) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(current):
        return pattern.sub(section.strip(), current).rstrip() + "\n"
    return (current + "\n\n" + section.strip() + "\n").lstrip()


def _persist_worker_runtime_environment_snapshot(
    *,
    worker_id: int,
    worker_name: str,
    worker_type: str = "",
    folder: str = "",
    state: dict[str, Any] | None = None,
    env_prefix: str = "",
) -> str:
    section = _render_worker_runtime_environment_snapshot(
        worker_id=worker_id,
        worker_name=worker_name,
        worker_type=worker_type,
        folder=folder,
        state=state,
        env_prefix=env_prefix,
    )
    tools = state.get("tools") if isinstance(state, dict) else {}
    has_verified_tool = isinstance(tools, dict) and any(
        isinstance(item, dict)
        and bool(item.get("available") or str(item.get("path") or "").strip())
        for item in tools.values()
    )
    if not has_verified_tool or (isinstance(state, dict) and state.get("error")):
        return section
    try:
        current = read_tool_notes(worker_db_id=worker_id)
        updated = _replace_auto_section(current, section, WORKER_RUNTIME_TOOLS_MD_BEGIN, WORKER_RUNTIME_TOOLS_MD_END)
        if updated != current:
            write_tool_notes(worker_db_id=worker_id, content=updated)
    except Exception as exc:
        log_warning("[WorkerRuntime] failed to persist runtime snapshot to TOOLS.md:", exc)
    return section


def _build_worker_runtime_environment_block(*, worker_id: int, worker_name: str, worker_type: str = "", folder: str = "") -> str:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return ""
    try:
        state = WorkerRuntime.inspect(safe_worker_id, host_work_dir=folder or None)
        env_prefix = WorkerRuntime.env_prefix(safe_worker_id, host_work_dir=folder or None)
        section = _persist_worker_runtime_environment_snapshot(
            worker_id=safe_worker_id,
            worker_name=worker_name,
            worker_type=worker_type,
            folder=folder,
            state=state,
            env_prefix=env_prefix,
        )
        return f"\n[Worker Runtime Environment]:\n{section.strip()}\n"
    except Exception as exc:
        return f"\n[Worker Runtime Environment]:\nRuntime environment snapshot unavailable: {exc}\n"


def _safe_worker_chat_snapshot_name(worker_type: str, worker_id: int = 0, roster_entry_id: str = "") -> str:
    scope = str(roster_entry_id or "").strip() or (f"worker_{int(worker_id or 0)}" if int(worker_id or 0) > 0 else str(worker_type or "worker"))
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", scope).strip("._") or "worker"
    return f"{safe}.txt"


def _persist_worker_chat_system_prompt_snapshot(
    *,
    folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str = "",
    system_prompt: str,
    context_pack: dict[str, Any] | None = None,
) -> None:
    """Write the fully rendered Worker Chat system prompt into project .biolab.

    This is a development/debugging snapshot: it is overwritten on each Worker
    Chat render and mirrors exactly what is sent as the system prompt for the
    current request, excluding separate chat-history messages.
    """
    try:
        chat_dir = worker_chat_dir_path(folder)
        if not chat_dir:
            return
        generated_at = datetime.now(timezone.utc).isoformat()
        header = (
            "# Rendered Worker Chat System Prompt\n"
            f"# generated_at: {generated_at}\n"
            f"# worker_name: {worker_name or 'Worker'}\n"
            f"# worker_type: {worker_type}\n"
            f"# worker_id: {worker_id if int(worker_id or 0) > 0 else 'unknown'}\n"
            f"# roster_entry_id: {roster_entry_id or ''}\n"
            "# NOTE: This file is regenerated from backend/prompts/worker_chat_system_prompt.txt on Worker Chat renders.\n"
            "# Chat history is sent separately as model messages and is not included below.\n\n"
        )
        content = header + str(system_prompt or "").strip() + "\n"
        latest_path = os.path.join(chat_dir, WORKER_CHAT_RENDERED_PROMPT_FILE)
        with open(latest_path, "w", encoding="utf-8") as fh:
            fh.write(content)

        scoped_dir = os.path.join(chat_dir, *WORKER_CHAT_RENDERED_PROMPT_DIR.split("/"))
        os.makedirs(scoped_dir, exist_ok=True)
        scoped_path = os.path.join(
            scoped_dir,
            _safe_worker_chat_snapshot_name(worker_type, worker_id=worker_id, roster_entry_id=roster_entry_id),
        )
        with open(scoped_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        if context_pack is not None:
            diagnostics = {"schema": context_pack.get("schema"), "generated_at": generated_at,
                "overview": context_pack.get("overview"), "accounting": context_pack.get("accounting"),
                "omitted": context_pack.get("omitted"), "focus_action_id": (context_pack.get("focus") or {}).get("action_id"),
                "note": "Observer pack accounting only; Chat Run context_tokens counts the full model request including tools."}
            with open(scoped_path.removesuffix(".txt") + ".context.json", "w", encoding="utf-8") as fh:
                json.dump(diagnostics, fh, ensure_ascii=False, indent=2)
    except Exception as e:
        log_warning("[WorkerChat] failed to persist rendered system prompt snapshot:", e)


def _build_worker_chat_context_tokens(
    *,
    system_prompt: str,
    model_messages: list[dict[str, Any]],
) -> dict[str, int]:
    budget_cfg = get_biolab_token_budgets_settings()
    budget = max(1000, int(budget_cfg.get("worker", CONFIG.biolab_context_max_tokens)))
    system_tokens = estimate_tokens(system_prompt)
    total_tokens = _estimate_openai_message_tokens([{"role": "system", "content": system_prompt}, *(model_messages or [])])
    history_tokens = max(0, total_tokens - system_tokens)
    return {
        "current": int(total_tokens),
        "budget": int(budget),
        "system": int(system_tokens),
        "history": int(history_tokens),
    }


def _get_worker_chat_short_term_turns() -> int:
    try:
        memory_cfg = get_biolab_memory_settings()
        global_cfg = memory_cfg.get("global_policy", {}) if isinstance(memory_cfg, dict) else {}
        short_cfg = memory_cfg.get("short_term", {}).get("worker_chat", {}) if isinstance(memory_cfg, dict) else {}
        if not _coerce_request_bool(global_cfg.get("enable_memory_system"), True):
            return 0
        if not _coerce_request_bool(short_cfg.get("enabled"), True):
            return 0
        return _coerce_request_int(short_cfg.get("max_history_turns"), 16, min_value=0, max_value=64)
    except Exception:
        return 16


def _load_active_run_bundle(folder: str, explicit_run_id: int = 0) -> tuple[int, dict | None]:
    safe_run_id = 0
    try:
        safe_run_id = int(explicit_run_id or 0)
    except Exception:
        safe_run_id = 0
    if safe_run_id > 0:
        bundle = load_run_graph_bundle(safe_run_id)
        if isinstance(bundle, dict):
            return safe_run_id, bundle

    summary = load_latest_run_summary(folder)
    if not isinstance(summary, dict):
        return 0, None
    try:
        safe_run_id = int(summary.get("run_id") or 0)
    except Exception:
        safe_run_id = 0
    if safe_run_id <= 0:
        return 0, None
    bundle = load_run_graph_bundle(safe_run_id)
    return safe_run_id, (bundle if isinstance(bundle, dict) else None)


def _manual_execute_dependency_guard(data: dict[str, Any], run_id: int = 0) -> tuple[bool, dict[str, Any]]:
    """Block manual task dispatch when declared upstream dependencies are unfinished."""
    node_id = str((data or {}).get("task_id") or "").strip()
    folder = str((data or {}).get("current_folder") or "").strip()
    if not node_id or not folder:
        return True, {}

    dependencies: set[str] = set()
    plan_data = _load_plan_for_folder(folder)
    if isinstance(plan_data, dict):
        for item in plan_data.get("nodes") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("id") or "").strip() != node_id:
                continue
            for dep in item.get("dependencies") or []:
                dep_id = str(dep or "").strip()
                if dep_id:
                    dependencies.add(dep_id)
            break

    active_run_id, active_bundle = _load_active_run_bundle(folder, run_id)
    if isinstance(active_bundle, dict):
        for edge in active_bundle.get("edges") or []:
            if not isinstance(edge, dict):
                continue
            if str(edge.get("to") or "").strip() != node_id:
                continue
            dep_id = str(edge.get("from") or "").strip()
            if dep_id:
                dependencies.add(dep_id)

    if not dependencies:
        return True, {}

    completed_ids: set[str] = set()
    if isinstance(plan_data, dict):
        for item in plan_data.get("nodes") or []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "").strip()
            status = str(item.get("status") or "").strip().lower()
            if item_id and status in {"success", "succeeded", "completed", "done"}:
                completed_ids.add(item_id)

    if isinstance(active_bundle, dict):
        for item in active_bundle.get("nodes") or []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "").strip()
            state = str(item.get("state") or "").strip().upper()
            if item_id and state == "SUCCEEDED":
                completed_ids.add(item_id)

    unmet = sorted(dep_id for dep_id in dependencies if dep_id not in completed_ids)
    if not unmet:
        return True, {}

    return False, {
        "node_id": node_id,
        "run_id": active_run_id or None,
        "unmet_dependencies": unmet,
        "completed_dependencies": sorted(dep_id for dep_id in dependencies if dep_id in completed_ids),
    }


def _execute_capability_guard(data: dict[str, Any], *, worker_id: int) -> tuple[bool, dict[str, Any]]:
    folder = str(data.get("current_folder") or "").strip()
    task_id = str(data.get("task_id") or "").strip()
    if not folder or not task_id:
        return True, {}
    plan = _load_plan_for_folder(folder)
    if not isinstance(plan, dict):
        return True, {}
    node = next(
        (
            item
            for item in plan.get("nodes") or []
            if isinstance(item, dict) and str(item.get("id") or "").strip() == task_id
        ),
        None,
    )
    if not isinstance(node, dict):
        return True, {}
    requirement_keys = ("required_packages", "required_skills", "required_tools")
    if not any(isinstance(node.get(key), list) and node.get(key) for key in requirement_keys):
        return True, {}
    specialist_instance_id = str(
        data.get("specialist_instance_id")
        or node.get("selected_specialist_instance_id")
        or ""
    ).strip()
    card = {
        "target_worker": {
            "worker_id": int(worker_id or 0),
            "worker_name": str(data.get("worker_name") or node.get("selected_worker_name") or "").strip(),
            "worker_type": str(data.get("worker_type") or node.get("worker_type") or "").strip(),
            "roster_entry_id": str(data.get("selected_roster_entry_id") or node.get("selected_roster_entry_id") or "").strip(),
            "specialist_instance_id": specialist_instance_id or None,
        },
        **{key: node.get(key) if isinstance(node.get(key), list) else [] for key in requirement_keys},
    }
    if isinstance(node.get("capability_preflight"), dict):
        card["capability_preflight"] = node["capability_preflight"]
    if can_reuse_runtime_capability_preflight(card, worker_id=int(worker_id or 0)):
        return True, {
            "task_id": task_id,
            "capability_preflight": card["capability_preflight"],
            "reused_preflight": True,
            "message": "",
        }
    preflight = preflight_task_card_capabilities(
        folder,
        card,
        force_runtime=True,
        specialist_instance_id=(specialist_instance_id or None),
    )
    node["capability_preflight"] = preflight
    auto_install_packages = [
        dict(item)
        for item in (preflight.get("auto_install_packages") or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    if preflight.get("status") == "ready_after_install" and auto_install_packages:
        data["runtime_dependency_setup_request"] = {
            "schema_version": 1,
            "task_id": task_id,
            "worker_id": int(worker_id or 0),
            "roster_entry_id": str(
                data.get("selected_roster_entry_id")
                or node.get("selected_roster_entry_id")
                or ""
            ).strip()
            or None,
            "specialist_instance_id": specialist_instance_id or None,
            "packages": auto_install_packages,
            "requested_at": int(time.time() * 1000),
        }
        node["runtime_dependency_setup"] = {
            **data["runtime_dependency_setup_request"],
            "status": "scheduled",
        }
    save_plan_json(folder, plan)
    publish_plan_update(folder, plan)
    return not bool(preflight.get("blocking")), {
        "task_id": task_id,
        "capability_preflight": preflight,
        "runtime_dependency_setup_request": data.get("runtime_dependency_setup_request"),
        "message": capability_preflight_block_message(preflight) if preflight.get("blocking") else "",
    }


def _payload_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _find_roster_index_for_accept(
    team_roster: list[Any],
    *,
    roster_entry_id: str = "",
    worker_id: int = 0,
) -> int | None:
    if roster_entry_id:
        for idx, item in enumerate(team_roster):
            if isinstance(item, dict) and str(item.get("roster_entry_id") or "").strip() == roster_entry_id:
                return idx
    if worker_id > 0:
        for idx, item in enumerate(team_roster):
            if not isinstance(item, dict):
                continue
            try:
                item_worker_id = int(item.get("worker_id") or 0)
            except (TypeError, ValueError):
                item_worker_id = 0
            if item_worker_id == worker_id:
                return idx
    return None


def _node_binding_locked_response(active_bundle: dict | None, node_id: str):
    if not isinstance(active_bundle, dict):
        return None
    bundle_run_state = str(((active_bundle.get("run") or {}).get("state") or "")).strip().upper()
    if bundle_run_state not in {"READY", "RUNNING", "WAITING_APPROVAL", "PAUSED"}:
        return None
    bundle_nodes = active_bundle.get("nodes") if isinstance(active_bundle.get("nodes"), list) else []
    active_node = next(
        (
            item
            for item in bundle_nodes
            if isinstance(item, dict) and str(item.get("id") or "").strip() == node_id
        ),
        None,
    )
    active_node_state = str((active_node or {}).get("state") or "").strip().upper()
    if active_node_state in {"RUNNING", "QUEUED", "WAITING_APPROVAL"}:
        return jsonify({"code": 409, "msg": "Cannot change binding while the task is running or queued"}), 409
    return None


def _publish_worker_plan_update(current_folder: str, plan_data: dict[str, Any]) -> None:
    try:
        from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

        _publish_plan_update(current_folder, plan_data)
    except Exception as pub_err:
        log_warning("[Worker] publish plan update failed:", pub_err)


def _sync_and_publish_worker_plan_update_async(
    current_folder: str,
    plan_data: dict[str, Any],
    *,
    target_run_id: int = 0,
    event_type: str = "NODE_WORKER_ACCEPTED",
    node_id: str = "",
    payload_json: dict[str, Any] | None = None,
) -> None:
    """Run slow run-bundle sync/publish work after the API response path.

    Accepting a worker should feel like a tiny task-card state change. The
    durable plan save stays synchronous; bundle sync and socket publication are
    useful follow-up work but can occasionally block on registry/runtime state.
    """
    plan_snapshot = json.loads(json.dumps(plan_data))
    payload_snapshot = json.loads(json.dumps(payload_json or {}))

    def _worker() -> None:
        try:
            if target_run_id > 0:
                sync_run_plan_bundle(
                    current_folder,
                    plan_snapshot,
                    run_id=target_run_id,
                    event_type=event_type,
                    node_id=node_id,
                    payload_json=payload_snapshot,
                )
        except Exception as sync_err:
            log_warning("[Worker] async run bundle sync failed:", sync_err)
        try:
            _publish_worker_plan_update(current_folder, plan_snapshot)
        except Exception as pub_err:
            log_warning("[Worker] async publish plan update failed:", pub_err)

    threading.Thread(target=_worker, name="worker-plan-sync-publish", daemon=True).start()


try:
    redis_client = redis.Redis(
        host=CONFIG.redis_host,
        port=CONFIG.redis_port,
        db=CONFIG.redis_db,
        decode_responses=True,
    )
except Exception as e:
    log_warning("[Worker][Redis] client init failed:", e)
    redis_client = None


worker_bp = Blueprint("worker", __name__, url_prefix="/api/worker")
WORKER_SYSTEM_PROMPT = load_prompt("worker_system_prompt.txt")


def _push_worker_log(
    folder_path: str,
    task_id: str,
    worker_type: str,
    log_type: str,
    content: str,
    extra_data: dict | None = None,
):
    try:
        message = {
            "folder": folder_path,
            "task_id": task_id,
            "worker_type": worker_type,
            "type": log_type,
            "content": str(content),
            "timestamp": int(time.time() * 1000),
        }
        if extra_data:
            if isinstance(extra_data, dict):
                roster_entry_id = str(extra_data.get("roster_entry_id") or "").strip()
                try:
                    worker_id = int(extra_data.get("worker_id") or 0)
                except Exception:
                    worker_id = 0
                message["data"] = extra_data
                if roster_entry_id:
                    message["roster_entry_id"] = roster_entry_id
                if worker_id > 0:
                    message["worker_id"] = worker_id
                worker_name = str(extra_data.get("worker_name") or "").strip()
                if worker_name:
                    message["worker_name"] = worker_name
                message["worker_scope_key"] = _resolve_worker_scope_key(
                    worker_type,
                    worker_id=worker_id,
                    roster_entry_id=roster_entry_id,
                )
            else:
                message["data"] = extra_data

        socketio.emit("worker_log", message, room=folder_path)
        if redis_client is not None:
            try:
                redis_client.publish(WORKER_LOG_CHANNEL, json.dumps(message))
            except Exception as pub_err:
                log_warning("[Worker Log Push] Redis publish failed:", pub_err)
        _append_worker_task_log(
            folder_path,
            worker_type,
            message,
            worker_id=int(message.get("worker_id") or 0),
            roster_entry_id=str(message.get("roster_entry_id") or "").strip(),
        )
    except Exception as e:
        log_warning("[Worker Log Push] Failed:", e)


def append_chat_history(folder: str, msg_obj: dict):
    if not folder or not isinstance(msg_obj, dict):
        return
    append_history_message(folder, msg_obj, source="worker")


def _normalize_folder_for_key(folder_path: str) -> str:
    return str(folder_path or "").strip().replace("\\", "/").rstrip("/")


def _stable_folder_hash(folder_path: str) -> str:
    normalized = _normalize_folder_for_key(folder_path)
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:24]


def _resolve_worker_scope_key(
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
) -> str:
    safe_entry_id = str(roster_entry_id or "").strip()
    if safe_entry_id:
        return f"roster:{safe_entry_id}"
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id > 0:
        return f"worker:{safe_worker_id}"
    return f"type:{_normalize_worker_key(worker_type)}"


def _worker_chat_key(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
) -> str:
    scope_key = _resolve_worker_scope_key(
        worker_type,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    return f"{WORKER_CHAT_KEY_PREFIX}:{_stable_folder_hash(folder_path)}:{scope_key}"


def _worker_task_log_key(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
) -> str:
    scope_key = _resolve_worker_scope_key(
        worker_type,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    return f"{WORKER_TASK_LOG_KEY_PREFIX}:{_stable_folder_hash(folder_path)}:{scope_key}"


def _append_worker_chat_message(
    folder_path: str,
    worker_type: str,
    message_obj: dict,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
):
    try:
        history_path = worker_chat_history_path(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        if history_path:
            with open(history_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(message_obj, ensure_ascii=False) + "\n")
    except Exception as e:
        log_warning("[Worker Chat] append failed:", e)

    if redis_client is None:
        return
    try:
        key = _worker_chat_key(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        redis_client.rpush(key, json.dumps(message_obj, ensure_ascii=False))
        redis_client.ltrim(key, -WORKER_CHAT_HISTORY_MAX, -1)
        redis_client.expire(key, 7 * 24 * 3600)
    except Exception as e:
        log_warning("[Worker Chat] append failed:", e)


def _notify_worker_chats_task_deleted(folder_path: str, deleted_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Record a passive Worker Chat notice when user deletion invalidates assigned tasks."""
    grouped: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for node in deleted_nodes:
        if not isinstance(node, dict):
            continue
        worker_type = str(node.get("worker_type") or "").strip()
        if not worker_type:
            continue
        try:
            worker_id = int(node.get("selected_worker_id") or 0)
        except Exception:
            worker_id = 0
        roster_entry_id = str(node.get("selected_roster_entry_id") or "").strip()
        key = (worker_type, worker_id, roster_entry_id)
        grouped.setdefault(key, []).append(node)

    notices: list[dict[str, Any]] = []
    now_ms = int(time.time() * 1000)
    for idx, ((worker_type, worker_id, roster_entry_id), nodes_for_worker) in enumerate(grouped.items()):
        labels = [
            str(item.get("label") or item.get("step_name") or item.get("id") or "Untitled task").strip()
            for item in nodes_for_worker
        ]
        labels = [label for label in labels if label]
        if not labels:
            continue
        if len(labels) == 1:
            task_text = f"Task deleted by user: {labels[0]}"
        else:
            preview = "; ".join(labels[:6])
            omitted = len(labels) - 6
            task_text = f"Tasks deleted by user: {preview}" + (f"; and {omitted} more" if omitted > 0 else "")
        content = (
            f"{task_text}.\n"
            "Treat the deleted task card as inactive. Do not continue, rerun, or reference it as an active assignment "
            "unless the user restores it or replans the workflow."
        )
        message_obj = {
            "id": f"task_deleted_{now_ms}_{idx}",
            "role": "worker",
            "content": content,
            "timestamp": now_ms + idx,
            "message_type": "runtime",
            "runtime_stage": "info",
            "event_type": "task_deleted",
            "deleted_node_ids": [str(item.get("id") or "").strip() for item in nodes_for_worker if str(item.get("id") or "").strip()],
        }
        _append_worker_chat_message(
            folder_path,
            worker_type,
            message_obj,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        _push_worker_log(
            folder_path,
            "",
            worker_type,
            "task_deleted",
            content,
            {
                "worker_id": worker_id,
                "roster_entry_id": roster_entry_id,
                "event_type": "task_deleted",
                "message_type": "runtime",
                "runtime_stage": "info",
                "deleted_node_ids": message_obj["deleted_node_ids"],
            },
        )
        notices.append(
            {
                "worker_type": worker_type,
                "worker_id": worker_id,
                "roster_entry_id": roster_entry_id,
                "deleted_node_ids": message_obj["deleted_node_ids"],
            }
        )
    return notices


def _load_worker_chat_messages(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
    limit: int = 40,
) -> list[dict]:
    safe_limit = max(1, min(int(limit or 40), WORKER_CHAT_HISTORY_MAX))
    def result(rows):
        from backend.services.mapcore.binding import resolve
        bound = resolve(folder_path)
        if not bound:
            return rows
        from backend.services.session.mapcore_chat_results import merge_results
        return merge_results(bound, rows, worker_id=worker_id, roster_entry_id=roster_entry_id, limit=safe_limit)
    try:
        history_path = worker_chat_history_path(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        if history_path and os.path.exists(history_path):
            from collections import deque

            buffer: deque[dict] = deque(maxlen=safe_limit)
            with open(history_path, "r", encoding="utf-8") as f:
                for line in f:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        payload = json.loads(raw)
                    except Exception:
                        continue
                    if isinstance(payload, dict):
                        buffer.append(payload)
            return result(list(buffer))
    except Exception as e:
        log_warning("[Worker Chat] load failed:", e)

    if redis_client is None:
        return result([])
    try:
        key = _worker_chat_key(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        rows = redis_client.lrange(key, -safe_limit, -1) or []
    except Exception as e:
        log_warning("[Worker Chat] load failed:", e)
        return []
    messages: list[dict] = []
    for item in rows:
        try:
            payload = json.loads(item)
        except Exception:
            continue
        if isinstance(payload, dict):
            messages.append(payload)
    return result(messages)


def _append_worker_task_log(
    folder_path: str,
    worker_type: str,
    log_obj: dict,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
):
    if redis_client is None:
        return
    try:
        key = _worker_task_log_key(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        redis_client.rpush(key, json.dumps(log_obj, ensure_ascii=False))
        redis_client.ltrim(key, -500, -1)
        redis_client.expire(key, 2 * 24 * 3600)
    except Exception as e:
        log_warning("[Worker Task Log] append failed:", e)


def _load_worker_task_logs(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
    limit: int = 200,
) -> list[dict]:
    if redis_client is None:
        return []
    safe_limit = max(1, min(int(limit or 200), 500))
    try:
        key = _worker_task_log_key(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        )
        rows = redis_client.lrange(key, -safe_limit, -1) or []
    except Exception as e:
        log_warning("[Worker Task Log] load failed:", e)
        return []
    logs: list[dict] = []
    for item in rows:
        try:
            payload = json.loads(item)
        except Exception:
            continue
        if isinstance(payload, dict):
            logs.append(payload)
    return logs


def _extract_latest_script_snippet(task_logs: list[dict], max_lines: int = 42, max_chars: int = 2800) -> str:
    latest_code = ""
    for row in reversed(task_logs):
        if str(row.get("type") or "").strip().lower() != "code":
            continue
        content = str(row.get("content") or "")
        if content.strip():
            latest_code = content
            break
    if not latest_code:
        return ""
    lines = latest_code.splitlines()
    omitted = max(0, len(lines) - max_lines)
    clipped = "\n".join(lines[:max_lines]).strip()
    if len(clipped) > max_chars:
        clipped = clipped[:max_chars].rstrip() + "\n..."
    if omitted > 0:
        clipped = clipped.rstrip() + f"\n# ... ({omitted} more lines omitted)"
    return clipped


def _collect_worker_assigned_tasks(
    plan_data: dict | None,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
    max_items: int = 12,
) -> list[dict]:
    if not isinstance(plan_data, dict):
        return []
    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list):
        return []
    roster = plan_data.get("team_roster")
    roster_items = roster if isinstance(roster, list) else []
    worker_key = _normalize_worker_key(worker_type)
    worker_type_count = 0
    if worker_key:
        for item in roster_items:
            if not isinstance(item, dict):
                continue
            if _normalize_worker_key(item.get("worker_type")) == worker_key:
                worker_type_count += 1
    safe_entry_id = str(roster_entry_id or "").strip()
    safe_worker_id = int(worker_id or 0)
    items: list[dict] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_entry_id = str(node.get("selected_roster_entry_id") or "").strip()
        if safe_entry_id:
            if node_entry_id != safe_entry_id:
                continue
        else:
            try:
                node_worker_id = int(node.get("selected_worker_id") or 0)
            except Exception:
                node_worker_id = 0
            if safe_worker_id > 0:
                if node_worker_id > 0:
                    if node_worker_id != safe_worker_id:
                        continue
                elif node_entry_id:
                    continue
                elif worker_type_count > 1:
                    continue
            if safe_worker_id <= 0 and node_entry_id:
                continue
        node_worker_key = _normalize_worker_key(node.get("worker_type"))
        if node_worker_key != worker_key:
            continue
        instruction = str(node.get("instruction") or "").strip()
        if len(instruction) > 240:
            instruction = instruction[:240].rstrip() + "..."
        item = {
            "node_id": str(node.get("id") or ""),
            "label": str(node.get("label") or node.get("step_name") or "Unnamed Task"),
            "status": str(node.get("hybrid_state") or node.get("status") or "idle").upper(),
            "instruction": instruction,
        }
        items.append(item)
        if len(items) >= max_items:
            break
    return items


def get_or_create_worker_record(
    worker_type,
    worker_name,
    persona_prompt,
    worker_db_id=None,
    *,
    current_folder: str | None = None,
    plan_data: dict | None = None,
    roster_entry_id: str | None = None,
    task_id: str | None = None,
):
    worker = None
    binding_source = "new"
    if worker_db_id is not None and str(worker_db_id).strip() not in {"", "0"}:
        try:
            worker = get_worker_record(int(worker_db_id))
        except Exception:
            worker = None
        if worker:
            ensure_worker_openclaw_workspace(worker)
            return worker, True, "override"

    roster_binding = None
    should_materialize_roster_worker = False
    if current_folder:
        roster_binding = find_project_roster_binding(
            project_path=current_folder,
            worker_type=worker_type,
            plan_data=plan_data,
            roster_entry_id=roster_entry_id,
            worker_id=worker_db_id,
            worker_name=worker_name,
            task_id=task_id,
        )
        if isinstance(roster_binding, dict):
            should_materialize_roster_worker = bool(
                str(roster_binding.get("roster_entry_id") or "").strip()
                and (str(roster_entry_id or "").strip() or str(task_id or "").strip())
            )
            try:
                bound_id = int(roster_binding.get("worker_id") or 0)
            except Exception:
                bound_id = 0
            if bound_id > 0:
                worker = get_worker_record(bound_id)
            if worker is None and not should_materialize_roster_worker:
                bound_name = str(roster_binding.get("worker_name") or "").strip()
                if bound_name:
                    worker = find_worker_by_name(bound_name, worker_type=worker_type, saved_only=False)
            if worker is None:
                persona_prompt = str(roster_binding.get("persona_prompt") or persona_prompt)
            if worker:
                ensure_worker_openclaw_workspace(worker)
                return worker, True, "roster"
            if should_materialize_roster_worker:
                binding_source = "new"

    if worker is None and not should_materialize_roster_worker and _looks_explicit_worker_name(worker_name, worker_type):
        worker = find_worker_by_name(worker_name, worker_type=worker_type, saved_only=True)
        if worker is None:
            worker = find_worker_by_name(worker_name, worker_type=worker_type, saved_only=False)
        if worker:
            ensure_worker_openclaw_workspace(worker)
            return worker, True, "override"

    if not should_materialize_roster_worker:
        worker = pick_best_global_worker_registry(worker_type=worker_type)
        if worker:
            ensure_worker_openclaw_workspace(worker)
            return worker, True, "global_match"

    resolved_name = str(worker_name or "").strip()
    if isinstance(roster_binding, dict):
        bound_name = str(roster_binding.get("worker_name") or "").strip()
        if bound_name and (not resolved_name or resolved_name.lower() == f"worker_{worker_type}".lower()):
            resolved_name = bound_name

    if should_materialize_roster_worker and resolved_name:
        pass
    elif not resolved_name or "@" not in resolved_name:
        resolved_name = resolve_worker_name_for_project(
            worker_type=worker_type,
            worker_name=resolved_name,
            worker_id=worker_db_id,
            project_path=current_folder,
        )

    new_worker = create_worker_record(
        worker_name=resolved_name if resolved_name else f"Worker_{worker_type}",
        worker_type=worker_type,
        persona_prompt=persona_prompt,
        is_saved=False,
    )
    return new_worker, False, binding_source


def record_package_install(worker_db_id, pkg_name, pkg_type, version, order):
    try:
        append_worker_install_record(
            worker_id=worker_db_id,
            package_name=pkg_name,
            package_type=pkg_type,
            version_installed=version,
            install_order=order,
        )
        upsert_package_profile(
            worker_db_id=worker_db_id,
            package_name=pkg_name,
            package_type=pkg_type,
            version=version,
            source="sync_stream_install",
            auto_commit=True,
        )
    except Exception as e:
        log_warning("[Worker] Error recording package:", e)


def _normalize_path_for_compare(path_value: str) -> str:
    return str(path_value or "").strip().replace("\\", "/").rstrip("/")


def _worker_chat_scope_candidates(
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
) -> list[tuple[int, str]]:
    safe_worker_id = int(worker_id or 0)
    safe_roster_entry_id = str(roster_entry_id or "").strip()
    scope_candidates: list[tuple[int, str]] = []

    def add_scope(candidate_worker_id: int = 0, candidate_roster_entry_id: str = "") -> None:
        scope = (int(candidate_worker_id or 0), str(candidate_roster_entry_id or "").strip())
        if scope not in scope_candidates:
            scope_candidates.append(scope)

    # Prefer the exact current identity, but also include old histories that were
    # written before the UI had resolved the roster entry or database worker id.
    add_scope(safe_worker_id, safe_roster_entry_id)
    if safe_roster_entry_id and safe_worker_id > 0:
        add_scope(safe_worker_id, "")
    if safe_roster_entry_id or safe_worker_id > 0:
        add_scope(0, "")
    return scope_candidates


def _load_worker_chat_messages_with_fallback(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
    limit: int = 40,
) -> list[dict]:
    for candidate in _path_candidates(folder_path):
        for candidate_worker_id, candidate_roster_entry_id in _worker_chat_scope_candidates(
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        ):
            messages = _load_worker_chat_messages(
                candidate,
                worker_type,
                worker_id=candidate_worker_id,
                roster_entry_id=candidate_roster_entry_id,
                limit=limit,
            )
            if messages:
                return messages
    return []


def _clear_worker_chat_messages_with_fallback(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
) -> dict[str, int]:
    files_deleted = 0
    redis_keys_deleted = 0
    cleanup_errors = 0
    seen_paths: set[str] = set()
    seen_keys: set[str] = set()
    for candidate in _path_candidates(folder_path):
        for candidate_worker_id, candidate_roster_entry_id in _worker_chat_scope_candidates(
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
        ):
            try:
                history_path = worker_chat_history_path(
                    candidate,
                    worker_type,
                    worker_id=candidate_worker_id,
                    roster_entry_id=candidate_roster_entry_id,
                )
                normalized_path = os.path.abspath(history_path) if history_path else ""
                if normalized_path and normalized_path not in seen_paths:
                    seen_paths.add(normalized_path)
                    if os.path.exists(normalized_path):
                        os.remove(normalized_path)
                        files_deleted += 1
            except Exception as e:
                log_warning("[Worker Chat] clear file failed:", e)
                cleanup_errors += 1

            if redis_client is None:
                continue
            try:
                key = _worker_chat_key(
                    candidate,
                    worker_type,
                    worker_id=candidate_worker_id,
                    roster_entry_id=candidate_roster_entry_id,
                )
                if key and key not in seen_keys:
                    seen_keys.add(key)
                    redis_keys_deleted += int(redis_client.delete(key) or 0)
            except Exception as e:
                log_warning("[Worker Chat] clear redis failed:", e)
                cleanup_errors += 1
    return {"files_deleted": files_deleted, "redis_keys_deleted": redis_keys_deleted,
            "cleanup_errors": cleanup_errors}


def _load_worker_task_logs_with_fallback(
    folder_path: str,
    worker_type: str,
    *,
    worker_id: int = 0,
    roster_entry_id: str = "",
    limit: int = 200,
) -> list[dict]:
    for candidate in _path_candidates(folder_path):
        logs = _load_worker_task_logs(
            candidate,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            limit=limit,
        )
        if logs:
            return logs
    if worker_id > 0 or roster_entry_id:
        return _load_worker_task_logs(
            folder_path,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            limit=limit,
        )
    return _load_worker_task_logs(
        folder_path,
        worker_type,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
        limit=limit,
    )

def _worker_visible_project_path(folder_path: str, path_value: str) -> str:
    try:
        _project_root, project_data_dir = resolve_project_data_dir(folder_path)
        data_abs = os.path.abspath(project_data_dir)
        value_abs = os.path.abspath(str(path_value or ""))
        if os.path.commonpath([value_abs, data_abs]) == data_abs:
            rel = os.path.relpath(value_abs, data_abs).replace("\\", "/").lstrip("./")
            return PROJECT_DATA_MOUNT + (f"/{rel}" if rel and rel != "." else "")
    except Exception:
        pass
    text = str(path_value or "").replace("\\", "/")
    if text.startswith(PROJECT_DATA_MOUNT):
        return text
    return PROJECT_DATA_MOUNT


def fetch_file_notes_context(folder_path, input_filenames):
    file_entries = []
    seen_paths: set[str] = set()
    if input_filenames:
        for fname in input_filenames:
            if "(Pending" in str(fname):
                continue
            full_path = os.path.join(folder_path, str(fname))
            bundle = get_file_bundle_by_path(full_path, auto_register=False)
            file_record = bundle.get("file")
            notes = bundle.get("file_notes")
            storage_path = str((file_record or {}).get("storage_path") or full_path)
            key = _normalize_path_for_compare(storage_path)
            if not file_record or not notes or not str(notes.get("payload_char") or "").strip() or key in seen_paths:
                continue
            seen_paths.add(key)
            file_entries.append(
                {
                    "file_name": file_record.get("file_name"),
                    "storage_path": _worker_visible_project_path(folder_path, storage_path),
                    "payload_char": append_share_pack_source_summary(
                        notes.get("payload_char"),
                        bundle.get("data_text"),
                        file_name=str(file_record.get("file_name") or fname or ""),
                    ),
                    "share_pack_source_summary": build_share_pack_source_summary(
                        bundle.get("data_text"),
                        file_name=str(file_record.get("file_name") or fname or ""),
                        compact=True,
                    ),
                }
            )
    else:
        entries, _project_path = get_folder_file_notes_entries(folder_path, limit=5, include_dirs=False)
        for entry in entries:
            if isinstance(entry, dict):
                next_entry = dict(entry)
                if next_entry.get("storage_path"):
                    next_entry["storage_path"] = _worker_visible_project_path(folder_path, str(next_entry.get("storage_path") or ""))
                file_entries.append(next_entry)

    if not file_entries:
        return "(no file notes found)"

    token_budget_cfg = get_biolab_token_budgets_settings()
    strategy_cfg = get_biolab_context_strategy_settings()
    worker_budget = max(2000, int(token_budget_cfg.get("worker", 10000)))
    use_cards = bool(strategy_cfg.get("use_structured_cards", True))

    if use_cards:
        compiled = compile_file_notes_cards(
            file_entries,
            token_budget=max(1200, int(worker_budget * 0.55)),
            max_cards=int(strategy_cfg.get("max_cards_per_call", 8)),
            max_card_chars=int(strategy_cfg.get("max_card_chars", 900)),
            include_header=True,
        )
        if compiled.get("text"):
            return str(compiled.get("text"))

    raw_text = "\n\n".join(
        (
            f"[File: {entry.get('file_name', 'unknown')}]\n"
            f"{entry.get('payload_char', '')}"
            + (
                f"\n\n[Share Pack Source]\n{entry.get('share_pack_source_summary', '')}"
                if str(entry.get("share_pack_source_summary") or "").strip()
                else ""
            )
        )
        for entry in file_entries
    )
    return truncate_text_by_tokens(raw_text, max_tokens=max(1500, int(worker_budget * 0.55)))


fetch_metatext_context = fetch_file_notes_context


def _normalize_worker_key(value) -> str:
    return re.sub(r"[\s._-]+", "", str(value or "").strip().lower())


def _looks_explicit_worker_name(worker_name: str | None, worker_type: str | None) -> bool:
    name = str(worker_name or "").strip()
    if not name:
        return False
    if "@" in name:
        # Likely a project-scoped auto name.
        return False
    wt = str(worker_type or "").strip()
    if wt:
        default_name = f"Worker_{wt}".strip()
        if name.lower() == default_name.lower():
            return False
        if name.lower() == wt.lower():
            return False
    return True


def _load_plan_for_folder(folder_path: str):
    folder = str(folder_path or "").strip()
    if not folder:
        return None
    plan_data = load_plan_json(folder)
    if isinstance(plan_data, dict):
        return plan_data
    try:
        from backend.models import ProjectPlanModel

        legacy_plan = db.session.query(ProjectPlanModel).filter_by(project_path=folder).first()
        if legacy_plan is not None:
            loaded = json.loads(legacy_plan.plan_json or "{}")
            if isinstance(loaded, dict):
                return loaded
    except Exception as exc:
        log_warning("[Worker] legacy project plan load failed:", exc)
    return None


def _find_team_roster_entry(
    plan_data: dict | None,
    *,
    worker_id: int = 0,
    worker_type: str = "",
    worker_name: str = "",
    roster_entry_id: str = "",
) -> dict | None:
    if not isinstance(plan_data, dict):
        return None
    roster = plan_data.get("team_roster")
    if not isinstance(roster, list):
        return None

    safe_entry_id = str(roster_entry_id or "").strip()
    if safe_entry_id:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if str(item.get("roster_entry_id") or "").strip() == safe_entry_id:
                return item

    safe_worker_id = int(worker_id or 0)
    if safe_worker_id > 0:
        for item in roster:
            if not isinstance(item, dict):
                continue
            try:
                item_worker_id = int(item.get("worker_id") or 0)
            except Exception:
                item_worker_id = 0
            if item_worker_id == safe_worker_id:
                return item

    worker_type_key = _normalize_worker_key(worker_type)
    worker_name_clean = str(worker_name or "").strip().lower()
    if worker_type_key and worker_name_clean:
        for item in roster:
            if not isinstance(item, dict):
                continue
            if _normalize_worker_key(item.get("worker_type")) != worker_type_key:
                continue
            if str(item.get("worker_name") or "").strip().lower() == worker_name_clean:
                return item

    if worker_type_key:
        matches: list[dict] = []
        for item in roster:
            if not isinstance(item, dict):
                continue
            if _normalize_worker_key(item.get("worker_type")) == worker_type_key:
                matches.append(item)
        if len(matches) == 1:
            return matches[0]
    return None


def _resolve_worker_persona_for_chat(
    *,
    current_folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str = "",
) -> tuple[Any | None, str, str | None]:
    plan_data = _load_plan_for_folder(current_folder)
    roster_entry = _find_team_roster_entry(
        plan_data,
        worker_id=worker_id,
        worker_type=worker_type,
        worker_name=worker_name,
        roster_entry_id=roster_entry_id,
    )

    worker_record = get_worker_record(worker_id) if worker_id > 0 else None
    if worker_record is None:
        try:
            roster_worker_id = int((roster_entry or {}).get("worker_id") or 0)
        except Exception:
            roster_worker_id = 0
        if roster_worker_id > 0:
            worker_record = get_worker_record(roster_worker_id)
    if worker_record is None:
        roster_worker_name = str((roster_entry or {}).get("worker_name") or "").strip()
        if roster_worker_name:
            worker_record = find_worker_by_name(roster_worker_name, worker_type=worker_type, saved_only=False)
    if worker_record is None and worker_name:
        worker_record = find_worker_by_name(worker_name, worker_type=worker_type, saved_only=False)

    resolved_persona = (
        str((roster_entry or {}).get("persona_prompt") or "").strip()
        or str(getattr(worker_record, "persona_prompt", "") or "").strip()
        or f"You are a helpful expert in {worker_type}."
    )
    resolved_entry_id = str((roster_entry or {}).get("roster_entry_id") or "").strip() or None
    return worker_record, resolved_persona, resolved_entry_id


def _normalize_package_language_for_tool(raw_language: Any) -> str:
    language = str(raw_language or "python").strip().lower()
    return "r" if language == "r" else "python"


def _strip_python_environment_marker(package_spec: str) -> str:
    """Return a Python package spec without a trailing PEP 508 environment marker."""
    return str(package_spec or "").split(";", 1)[0].strip()


def _python_package_lookup_name(package_name: str) -> str:
    """Return the distribution name to use for pip show/profile records.

    WorkerChat may receive package specs such as ``scanpy==1.9.8``,
    ``numpy>=2``, or PEP 508 forms such as ``numpy; python_version<'3.12'``.
    Those are valid install targets, but ``pip show`` and worker package memory
    should use the base distribution name.
    """
    clean_name = _strip_python_environment_marker(package_name)
    if " @ " in clean_name:
        clean_name = clean_name.split(" @ ", 1)[0].strip()
    for separator in ("===", "==", ">=", "<=", "~=", "!=", ">", "<"):
        if separator in clean_name:
            clean_name = clean_name.split(separator, 1)[0].strip()
            break
    if "[" in clean_name:
        clean_name = clean_name.split("[", 1)[0].strip()
    return clean_name


def _infer_python_package_version(package_name: str, explicit_version: str | None = None) -> str | None:
    clean_version = str(explicit_version or "").strip()
    if clean_version.casefold() in {"any", "*", "any version", "任意"}:
        clean_version = ""
    if clean_version:
        return clean_version
    clean_name = _strip_python_environment_marker(package_name)
    if "===" in clean_name:
        return clean_name.split("===", 1)[1].strip() or None
    if "==" in clean_name:
        return clean_name.split("==", 1)[1].strip() or None
    return None


def _package_profile_details(package_name: str, language: str, version: str | None = None) -> tuple[str, str | None]:
    """Return the package name/version to store in worker memory profiles.

    Install commands should preserve the user's full Python target (for example
    ``scanpy[leiden]==1.9.8``), but package memory/profile records should group
    by the base distribution so later checks and usage counts line up.
    """
    clean_name = str(package_name or "").strip()
    clean_version = str(version or "").strip()
    if clean_version.casefold() in {"any", "*", "any version", "任意"}:
        clean_version = ""
    if _normalize_package_language_for_tool(language) != "python":
        return clean_name, clean_version or None
    return _python_package_lookup_name(clean_name), _infer_python_package_version(clean_name, clean_version)


def _r_string_literal(value: str) -> str:
    """Return a single R string literal safe to embed in a shell-quoted R expression."""
    escaped = str(value or "").replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _build_worker_rscript_resolver_shell() -> str:
    """Resolve Rscript from PATH plus the Worker runtime's known conda locations."""
    candidates = [
        "/usr/bin/Rscript",
        "/usr/local/bin/Rscript",
        f"{CANONICAL_CONDA_PREFIX}/bin/Rscript",
        "/opt/conda/bin/Rscript",
        "/workspace/miniforge3/bin/Rscript",
        "/workspace/miniconda3/bin/Rscript",
    ]
    path_checks = " ".join(shlex.quote(path) for path in dict.fromkeys(candidates))
    return (
        "RSCRIPT=$(command -v Rscript 2>/dev/null || "
        f"for p in {path_checks}; do [ -x \"$p\" ] && {{ echo \"$p\"; break; }}; done)"
    )


def _build_worker_r_compiler_shim_shell() -> str:
    """Expose host compilers under the names used by conda R's Makeconf."""
    return (
        "R_TOOL_SHIMS=$(mktemp -d); "
        "trap 'rm -rf \"$R_TOOL_SHIMS\"' EXIT; "
        "R_ARCH=$(uname -m); "
        "if command -v gcc >/dev/null 2>&1; then "
        "ln -s \"$(command -v gcc)\" \"$R_TOOL_SHIMS/${R_ARCH}-conda-linux-gnu-cc\"; "
        "ln -s \"$(command -v gcc)\" \"$R_TOOL_SHIMS/${R_ARCH}-conda-linux-gnu-gcc\"; "
        "fi; "
        "if command -v g++ >/dev/null 2>&1; then "
        "ln -s \"$(command -v g++)\" \"$R_TOOL_SHIMS/${R_ARCH}-conda-linux-gnu-c++\"; "
        "ln -s \"$(command -v g++)\" \"$R_TOOL_SHIMS/${R_ARCH}-conda-linux-gnu-g++\"; "
        "fi; "
        "export PATH=\"$R_TOOL_SHIMS:$PATH\""
    )


def _build_r_command(expression: str, *, enable_compiler_shims: bool = False) -> str:
    """Build an Rscript command without assuming R is exposed on PATH."""
    setup_parts = [
        _build_worker_rscript_resolver_shell(),
        "if [ -z \"$RSCRIPT\" ]; then echo 'Rscript not found' >&2; exit 127; fi",
    ]
    if enable_compiler_shims:
        setup_parts.append(_build_worker_r_compiler_shim_shell())
    setup_parts.append(f"\"$RSCRIPT\" --vanilla -e {shlex.quote(expression)}")
    return "; ".join(setup_parts)


def _is_package_installed_in_container(*, container, package_name: str, language: str) -> bool:
    pkg = str(package_name or "").strip()
    if not pkg:
        return False
    if _normalize_package_language_for_tool(language) == "python":
        pkg = _python_package_lookup_name(pkg)
        check_cmd = _build_python_module_command("pip", ["show", pkg]) + " >/dev/null 2>&1"
    else:
        check_cmd = _build_r_command(
            f"if (!requireNamespace({_r_string_literal(pkg)}, quietly=TRUE)) quit(status=1)"
        ) + " >/dev/null 2>&1"
    exit_code, _ = ContainerManager.exec_command(container, check_cmd)
    return exit_code == 0


def _build_worker_package_install_command(*, package_name: str, language: str, version: str | None = None) -> str:
    """Build the package install command used by WorkerChat tools."""
    clean_name = str(package_name or "").strip()
    clean_version = str(version or "").strip()
    if clean_version.casefold() in {"any", "*", "any version", "任意"}:
        clean_version = ""
    normalized_language = _normalize_package_language_for_tool(language)
    if normalized_language == "python":
        install_target = clean_name
        if clean_version and all(sep not in clean_name for sep in ("==", ">=", "<=", "~=", "!=", ">", "<")):
            install_target = f"{clean_name}=={clean_version}"
        return _build_python_module_command("pip", ["install", install_target])

    package_literal = _r_string_literal(clean_name)
    expression = (
        f"install.packages({package_literal}, repos='https://cloud.r-project.org'); "
        f"if (!requireNamespace({package_literal}, quietly=TRUE)) "
        "stop('Package installation completed without making the requested package available')"
    )
    return _build_r_command(expression, enable_compiler_shims=True)


def update_worker_persona_for_project(
    *,
    current_folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    persona_prompt: str,
    roster_entry_id: str | None = None,
    run_id: int = 0,
) -> dict[str, Any]:
    folder = str(current_folder or "").strip()
    clean_persona = str(persona_prompt or "").strip()
    if not folder:
        return {"ok": False, "msg": "current_folder is required"}
    if not clean_persona:
        return {"ok": False, "msg": "persona_prompt is required"}

    worker = get_worker_record(int(worker_id or 0)) if int(worker_id or 0) > 0 else None
    if worker is None and worker_name:
        worker = find_worker_by_name(worker_name, worker_type=worker_type, saved_only=False)
    if worker is None:
        return {"ok": False, "msg": "Worker not found"}

    updated_worker = update_worker_record(int(worker.id), persona_prompt=clean_persona) or worker

    plan_data = _load_plan_for_folder(folder)
    if not isinstance(plan_data, dict):
        plan_data = {"plan_name": "worker-persona-plan", "nodes": [], "team_roster": []}

    team_roster = plan_data.get("team_roster")
    roster_list = team_roster if isinstance(team_roster, list) else []
    resolved_roster_entry_id = str(roster_entry_id or "").strip()
    if not resolved_roster_entry_id:
        roster_entry = _find_team_roster_entry(
            plan_data,
            worker_id=int(updated_worker.id),
            worker_type=str(updated_worker.worker_type or worker_type),
            worker_name=str(updated_worker.worker_name or worker_name),
        )
        resolved_roster_entry_id = str((roster_entry or {}).get("roster_entry_id") or "").strip()

    next_roster, roster_changed = _upsert_worker_binding_entry(
        roster_list,
        roster_entry_id=(resolved_roster_entry_id or None),
        worker_type=str(updated_worker.worker_type or worker_type or "").strip(),
        worker_id=int(updated_worker.id),
        worker_name=str(updated_worker.worker_name or worker_name or "").strip() or f"Worker_{worker_type}",
        persona_prompt=clean_persona,
        binding_source=str(((_find_team_roster_entry(plan_data, worker_id=int(updated_worker.id)) or {}).get("binding_source")) or "").strip() or None,
    )
    plan_changed = bool(roster_changed)
    if roster_changed:
        plan_data["team_roster"] = next_roster
        ensure_plan_worker_assignments(plan_data)
        save_plan_json(folder, plan_data)

    target_run_id, _active_bundle = _load_active_run_bundle(folder, explicit_run_id=run_id)
    run_updated = sync_run_plan_bundle(
        folder,
        plan_data,
        run_id=(target_run_id if target_run_id > 0 else None),
        event_type="WORKER_PERSONA_UPDATED",
        payload_json={
            "worker_id": int(updated_worker.id),
            "worker_type": str(updated_worker.worker_type or worker_type),
            "roster_entry_id": (resolved_roster_entry_id or None),
        },
    ) if target_run_id > 0 else False

    if plan_changed:
        try:
            from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

            _publish_plan_update(folder, plan_data)
        except Exception as pub_err:
            log_warning("[Worker Persona] publish plan update failed:", pub_err)

    return {
        "ok": True,
        "worker_id": int(updated_worker.id),
        "worker_name": str(updated_worker.worker_name or worker_name or "").strip(),
        "worker_type": str(updated_worker.worker_type or worker_type or "").strip(),
        "persona_prompt": clean_persona,
        "roster_entry_id": resolved_roster_entry_id or None,
        "run_updated": bool(run_updated),
    }


def install_worker_packages_for_worker(
    *,
    current_folder: str,
    worker_id: int,
    packages: list[dict[str, Any]],
    roster_entry_id: str | None = None,
    task_id: str | None = None,
    specialist_instance_id: str | None = None,
) -> dict[str, Any]:
    folder = str(current_folder or "").strip()
    safe_worker_id = int(worker_id or 0)
    if not folder:
        return {"ok": False, "msg": "current_folder is required"}
    if safe_worker_id <= 0:
        return {"ok": False, "msg": "worker_id is required"}
    if not isinstance(packages, list) or not packages:
        return {"ok": False, "msg": "packages is required"}

    worker = get_worker_record(safe_worker_id)
    if worker is None:
        return {"ok": False, "msg": "Worker not found"}

    specialist_instance = None
    explicit_instance_id = str(specialist_instance_id or "").strip()
    try:
        if explicit_instance_id:
            specialist_instance = specialist_system.get_instance(
                project_path=folder,
                instance_id=explicit_instance_id,
            )
        else:
            specialist_instance = ensure_legacy_worker_project_instance(
                project_path=folder,
                worker_record=worker,
                roster_entry_id=(str(roster_entry_id or "").strip() or None),
                task_id=(str(task_id or "").strip() or None),
            )
    except Exception as specialist_err:
        if explicit_instance_id:
            return {"ok": False, "msg": str(specialist_err)}
        log_warning(
            "[Specialist] Package Manager could not resolve an instance; using legacy runtime:",
            specialist_err,
        )

    if specialist_instance is not None:
        try:
            runtime_adapter = LegacyWorkerRuntimeAdapter(
                specialist_system.instances,
                container_manager=ContainerManager,
            )
            specialist_instance, container = runtime_adapter.start_with_container(
                project_path=folder,
                instance_id=specialist_instance.instance_id,
            )
        except Exception as specialist_start_err:
            return {"ok": False, "msg": str(specialist_start_err)}
    else:
        container = ContainerManager.start_worker_container(
            worker_db_id=safe_worker_id,
            host_work_dir=folder,
            custom_image_id=worker.docker_image_id,
        )
    if container is None:
        return {"ok": False, "msg": "Unable to contact Worker environment."}

    installed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for idx, raw_pkg in enumerate(packages, start=1):
        if not isinstance(raw_pkg, dict):
            continue
        package_name = str(raw_pkg.get("name") or "").strip()
        if not package_name:
            continue
        if not _is_safe_package_manager_spec(package_name):
            failed.append(
                {
                    "name": package_name,
                    "language": _normalize_package_language_for_tool(raw_pkg.get("language")),
                    "version": str(raw_pkg.get("version") or "").strip() or None,
                    "error": "Invalid package spec.",
                }
            )
            continue
        language = _normalize_package_language_for_tool(raw_pkg.get("language"))
        version = str(raw_pkg.get("version") or "").strip() or None
        profile_package_name, version = _package_profile_details(package_name, language, version)
        if _is_package_installed_in_container(container=container, package_name=package_name, language=language):
            if specialist_instance is not None:
                specialist_instance_context.record_package(
                    specialist_instance,
                    package_name=profile_package_name,
                    package_type=language,
                    version=version,
                    source="chat_reuse",
                    increment_count=False,
                )
            else:
                upsert_package_profile(
                    worker_db_id=safe_worker_id,
                    package_name=profile_package_name,
                    package_type=language,
                    version=version,
                    source="chat_reuse",
                    increment_count=False,
                    auto_commit=True,
                )
            skipped.append({"name": profile_package_name, "language": language, "version": version})
            continue

        install_cmd = _build_worker_package_install_command(
            package_name=package_name,
            language=language,
            version=version,
        )
        exit_code, output = ContainerManager.exec_command(container, install_cmd)
        if exit_code != 0:
            failed.append(
                {
                    "name": package_name,
                    "language": language,
                    "version": version,
                    "error": str(output or "").strip()[-1200:],
                }
            )
            continue

        if specialist_instance is not None:
            specialist_instance_context.record_package(
                specialist_instance,
                package_name=profile_package_name,
                package_type=language,
                version=version,
                source="chat_install",
            )
        else:
            append_worker_install_record(
                worker_id=safe_worker_id,
                package_name=profile_package_name,
                package_type=language,
                version_installed=version,
                install_order=idx,
            )
            upsert_package_profile(
                worker_db_id=safe_worker_id,
                package_name=profile_package_name,
                package_type=language,
                version=version,
                source="chat_install",
                auto_commit=True,
            )
        installed.append({"name": profile_package_name, "language": language, "version": version})

    if specialist_instance is not None and installed:
        try:
            specialist_system.mark_project_environment_modified(
                project_path=folder,
                instance_id=str(specialist_instance.instance_id),
                changes=[
                    {
                        "tool": "install_worker_packages",
                        "package_name": str(item.get("name") or ""),
                        "summary": (
                            f"Installed {item.get('name')}"
                            + (f" {item.get('version')}" if item.get("version") else "")
                        ),
                    }
                    for item in installed
                ],
                source="specialist_package_tool",
            )
        except Exception as marker_error:
            log_warning(
                "[Specialist] Failed to mark project package environment modified:",
                marker_error,
            )

    return {
        "ok": True,
        "worker_id": safe_worker_id,
        "worker_name": str(worker.worker_name or "").strip(),
        "specialist_profile_id": (
            getattr(specialist_instance, "profile_id", None)
            if specialist_instance is not None
            else None
        ),
        "specialist_instance_id": (
            getattr(specialist_instance, "instance_id", None)
            if specialist_instance is not None
            else None
        ),
        "installed": installed,
        "skipped": skipped,
        "failed": failed,
    }


def _persist_runtime_dependency_setup(
    *,
    current_folder: str,
    task_id: str,
    setup: dict[str, Any],
    capability_preflight: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    plan = _load_plan_for_folder(current_folder)
    if not isinstance(plan, dict):
        return None
    target_node = next(
        (
            node
            for node in (plan.get("nodes") or [])
            if isinstance(node, dict)
            and str(node.get("id") or "").strip() == str(task_id or "").strip()
        ),
        None,
    )
    if not isinstance(target_node, dict):
        return plan
    target_node["runtime_dependency_setup"] = dict(setup or {})
    if isinstance(capability_preflight, dict):
        target_node["capability_preflight"] = dict(capability_preflight)
    confirmed_contract = (
        target_node.get("confirmed_task_card_contract")
        if isinstance(target_node.get("confirmed_task_card_contract"), dict)
        else None
    )
    if isinstance(confirmed_contract, dict):
        confirmed_contract["runtime_dependency_setup"] = dict(setup or {})
        if isinstance(capability_preflight, dict):
            confirmed_contract["capability_preflight"] = dict(capability_preflight)
    save_plan_json(current_folder, plan)
    publish_plan_update(current_folder, plan)

    return plan


def _runtime_dependency_setup_request(worker_params: dict[str, Any]) -> dict[str, Any]:
    direct = worker_params.get("runtime_dependency_setup_request")
    if isinstance(direct, dict) and isinstance(direct.get("packages"), list):
        payload = dict(direct)
        payload.setdefault(
            "roster_entry_id",
            str(
                worker_params.get("selected_roster_entry_id")
                or worker_params.get("roster_entry_id")
                or ""
            ).strip()
            or None,
        )
        return payload
    current_folder = str(worker_params.get("current_folder") or "").strip()
    task_id = str(worker_params.get("task_id") or "").strip()
    plan = _load_plan_for_folder(current_folder) if current_folder and task_id else None
    node = next(
        (
            row
            for row in ((plan or {}).get("nodes") or [])
            if isinstance(row, dict) and str(row.get("id") or "").strip() == task_id
        ),
        None,
    )
    preflight = node.get("capability_preflight") if isinstance(node, dict) and isinstance(node.get("capability_preflight"), dict) else {}
    packages = [
        dict(item)
        for item in (preflight.get("auto_install_packages") or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    if preflight.get("status") != "ready_after_install" or not packages:
        return {}
    return {
        "schema_version": 1,
        "task_id": task_id,
        "worker_id": int(worker_params.get("worker_id") or (node or {}).get("selected_worker_id") or 0),
        "roster_entry_id": str(
            worker_params.get("selected_roster_entry_id")
            or worker_params.get("roster_entry_id")
            or (node or {}).get("selected_roster_entry_id")
            or ""
        ).strip() or None,
        "packages": packages,
        "requested_at": int(time.time() * 1000),
    }


def _prepare_runtime_dependencies_before_task(
    worker_params: dict[str, Any],
    *,
    log_callback=None,
) -> dict[str, Any]:
    request_payload = _runtime_dependency_setup_request(worker_params)
    packages = request_payload.get("packages") if isinstance(request_payload.get("packages"), list) else []
    if not packages:
        return {}
    current_folder = str(worker_params.get("current_folder") or "").strip()
    task_id = str(worker_params.get("task_id") or "").strip()
    worker_id = int(request_payload.get("worker_id") or worker_params.get("worker_id") or 0)
    worker = get_worker_record(worker_id)
    if not current_folder or not task_id or worker is None:
        raise RuntimeError("Automatic dependency setup is missing its project, task, or Worker binding.")
    specialist_instance_id = str(
        worker_params.get("specialist_instance_id")
        or request_payload.get("specialist_instance_id")
        or ""
    ).strip()

    def push(kind: str, content: str, extra: dict[str, Any] | None = None) -> None:
        if log_callback:
            log_callback(
                current_folder,
                task_id,
                str(worker_params.get("worker_type") or ""),
                kind,
                content,
                extra or {},
            )

    source_image = str(getattr(worker, "docker_image_id", "") or "").strip()
    if specialist_instance_id:
        try:
            bound_instance = specialist_system.get_instance(
                project_path=current_folder,
                instance_id=specialist_instance_id,
            )
            source_image = str(
                getattr(bound_instance, "environment_version_id", "") or source_image
            ).strip()
        except Exception:
            pass
    setup_started_at = int(time.time() * 1000)
    installing_setup = {
        **request_payload,
        "status": "installing",
        "worker_id": worker_id,
        "worker_name": str(getattr(worker, "worker_name", "") or "").strip(),
        "specialist_instance_id": specialist_instance_id or None,
        "source_image": source_image or None,
        "started_at": setup_started_at,
    }
    _persist_runtime_dependency_setup(
        current_folder=current_folder,
        task_id=task_id,
        setup=installing_setup,
    )
    package_names = [str(item.get("name") or "").strip() for item in packages if isinstance(item, dict)]
    push("log", "[Environment Setup] Installing required package(s): " + ", ".join(package_names))
    install_result = install_worker_packages_for_worker(
        current_folder=current_folder,
        worker_id=worker_id,
        packages=[dict(item) for item in packages if isinstance(item, dict)],
        roster_entry_id=(str(request_payload.get("roster_entry_id") or "").strip() or None),
        task_id=task_id,
        specialist_instance_id=(specialist_instance_id or None),
    )
    failed = [dict(item) for item in (install_result.get("failed") or []) if isinstance(item, dict)]
    if not install_result.get("ok") or failed:
        failure_message = str(install_result.get("msg") or "Automatic package installation failed.").strip()
        if failed:
            details = "; ".join(
                f"{item.get('name')}: {str(item.get('error') or '').strip()[:500]}"
                for item in failed
            )
            failure_message = f"Automatic package installation failed: {details}"
        failed_setup = {
            **installing_setup,
            "status": "failed",
            "failed_at": int(time.time() * 1000),
            "error": failure_message,
            "install_result": install_result,
        }
        _persist_runtime_dependency_setup(
            current_folder=current_folder,
            task_id=task_id,
            setup=failed_setup,
        )
        push("error", "[Environment Setup] " + failure_message)
        raise RuntimeError(failure_message)

    plan = _load_plan_for_folder(current_folder)
    node = next(
        (
            row
            for row in ((plan or {}).get("nodes") or [])
            if isinstance(row, dict) and str(row.get("id") or "").strip() == task_id
        ),
        None,
    )
    if not isinstance(node, dict):
        raise RuntimeError("Task node disappeared while preparing its Worker environment.")
    card = {
        "target_worker": {
            "worker_id": worker_id,
            "worker_name": str(getattr(worker, "worker_name", "") or "").strip(),
            "worker_type": str(worker_params.get("worker_type") or node.get("worker_type") or "").strip(),
            "roster_entry_id": str(worker_params.get("selected_roster_entry_id") or node.get("selected_roster_entry_id") or "").strip(),
            "specialist_instance_id": specialist_instance_id or None,
        },
        "required_packages": node.get("required_packages") if isinstance(node.get("required_packages"), list) else [],
        "required_skills": node.get("required_skills") if isinstance(node.get("required_skills"), list) else [],
        "required_tools": node.get("required_tools") if isinstance(node.get("required_tools"), list) else [],
    }
    preflight = preflight_task_card_capabilities(
        current_folder,
        card,
        force_runtime=True,
        specialist_instance_id=(specialist_instance_id or None),
    )
    if bool(preflight.get("blocking")) or preflight.get("status") != "ready":
        message = capability_preflight_block_message(preflight)
        failed_setup = {
            **installing_setup,
            "status": "failed",
            "failed_at": int(time.time() * 1000),
            "error": "Post-install capability preflight failed. " + message,
            "install_result": install_result,
        }
        _persist_runtime_dependency_setup(
            current_folder=current_folder,
            task_id=task_id,
            setup=failed_setup,
            capability_preflight=preflight,
        )
        push("error", "[Environment Setup] Post-install preflight failed: " + message)
        raise RuntimeError("Post-install capability preflight failed. " + message)

    installed_names = {
        (str(item.get("name") or "").casefold(), str(item.get("language") or "python").casefold())
        for item in (install_result.get("installed") or [])
        if isinstance(item, dict)
    }
    resolved_packages = [
        {
            "name": str(item.get("name") or "").strip(),
            "language": str(item.get("language") or "python").strip(),
            "version": str(item.get("available_version") or item.get("version") or "").strip(),
        }
        for item in (preflight.get("results") or [])
        if isinstance(item, dict)
        and item.get("kind") == "package"
        and (
            str(item.get("name") or "").casefold(),
            str(item.get("language") or "python").casefold(),
        )
        in installed_names
    ]
    completed_at = int(time.time() * 1000)
    ready_setup = {
        **installing_setup,
        "status": "ready",
        "completed_at": completed_at,
        "installed_packages": resolved_packages,
        "skipped_packages": [
            dict(item) for item in (install_result.get("skipped") or []) if isinstance(item, dict)
        ],
        "image_promotion": {
            "status": "pending" if resolved_packages else "not_required",
            "source_image": source_image or None,
            "requested_at": completed_at if resolved_packages else None,
        },
    }
    _persist_runtime_dependency_setup(
        current_folder=current_folder,
        task_id=task_id,
        setup=ready_setup,
        capability_preflight=preflight,
    )
    worker_params["runtime_dependency_setup"] = ready_setup
    push("log", "[Environment Setup] Capability preflight passed; starting task execution.")
    return ready_setup


def install_repo_dependency_for_worker(
    *,
    current_folder: str,
    worker_id: int,
    repo_url: str,
    language: str | None = None,
    package_name: str | None = None,
    roster_entry_id: str | None = None,
    specialist_instance_id: str | None = None,
) -> dict[str, Any]:
    folder = str(current_folder or "").strip()
    safe_worker_id = int(worker_id or 0)
    clean_repo_url = str(repo_url or "").strip()
    if not folder:
        return {"ok": False, "msg": "current_folder is required"}
    if safe_worker_id <= 0:
        return {"ok": False, "msg": "worker_id is required"}
    if not clean_repo_url:
        return {"ok": False, "msg": "repo_url is required"}

    worker = get_worker_record(safe_worker_id)
    if worker is None:
        return {"ok": False, "msg": "Worker not found"}

    repo_skill_cfg = get_worker_repo_skill_defaults_settings()
    install_spec = resolve_repo_install_spec(clean_repo_url)
    if not bool(install_spec.get("ok")):
        return install_spec
    fallback_refs = install_spec.get("fallback_refs") if isinstance(install_spec.get("fallback_refs"), list) else []
    candidate_refs = [str(item).strip() for item in fallback_refs if str(item).strip()] or [str(install_spec.get("ref") or "").strip() or "main"]

    repo_snapshot: dict[str, Any] = {}
    if not str(language or "").strip() or not str(package_name or "").strip():
        try:
            repo_snapshot = fetch_repo_snapshot(clean_repo_url)
        except Exception:
            repo_snapshot = {}

    default_repo_language = str(repo_skill_cfg.get("default_repo_language") or "auto").strip().lower()
    fallback_language = "python"
    if default_repo_language in {"python", "r"}:
        fallback_language = default_repo_language
    elif str(package_name or "").strip().endswith(".R"):
        fallback_language = "r"
    inferred_language = _normalize_package_language_for_tool(
        language or str(repo_snapshot.get("language_hint") or "").strip() or fallback_language
    )
    resolved_package_name = str(
        package_name
        or repo_snapshot.get("package_name_hint")
        or install_spec.get("repo")
        or ""
    ).strip()

    specialist_instance = None
    try:
        explicit_instance_id = str(specialist_instance_id or "").strip()
        if explicit_instance_id:
            specialist_instance = specialist_system.get_instance(
                project_path=folder,
                instance_id=explicit_instance_id,
            )
        else:
            specialist_instance = ensure_legacy_worker_project_instance(
                project_path=folder,
                worker_record=worker,
                roster_entry_id=(str(roster_entry_id or "").strip() or None),
            )
        runtime_adapter = LegacyWorkerRuntimeAdapter(
            specialist_system.instances,
            container_manager=ContainerManager,
        )
        specialist_instance, container = runtime_adapter.start_with_container(
            project_path=folder,
            instance_id=specialist_instance.instance_id,
        )
    except Exception as specialist_err:
        if str(specialist_instance_id or "").strip():
            return {"ok": False, "msg": str(specialist_err)}
        log_warning(
            "[Specialist] Repository install is using legacy Worker runtime:",
            specialist_err,
        )
        specialist_instance = None
        container = ContainerManager.start_worker_container(
            worker_db_id=safe_worker_id,
            host_work_dir=folder,
            custom_image_id=worker.docker_image_id,
        )
    if container is None:
        return {"ok": False, "msg": "Unable to contact Worker environment."}

    install_attempts: list[tuple[str, str, str]] = []
    if inferred_language == "python":
        repo_url_base = str(install_spec.get("repo_url") or clean_repo_url).strip()
        owner = str(install_spec.get("owner") or "").strip()
        repo = str(install_spec.get("repo") or "").strip()
        for ref in candidate_refs:
            git_url = f"git+{repo_url_base}.git@{ref}"
            archive_url = f"https://github.com/{owner}/{repo}/archive/{ref}.zip" if owner and repo else ""
            install_attempts.append(("git", ref, f"python3 -m pip install {shlex.quote(git_url)}"))
            if archive_url:
                install_attempts.append(("archive", ref, f"python3 -m pip install {shlex.quote(archive_url)}"))
    else:
        r_repo = str(install_spec.get("r_repo") or "").strip()
        if r_repo:
            safe_repo = r_repo.replace("'", "\\'")
            for ref in candidate_refs:
                safe_ref = ref.replace("'", "\\'")
                install_attempts.append(
                    (
                        "remotes",
                        ref,
                        "R -q -e \""
                        "if (!requireNamespace('remotes', quietly=TRUE)) install.packages('remotes', repos='https://cloud.r-project.org'); "
                        f"remotes::install_github('{safe_repo}', ref='{safe_ref}')\"",
                    )
                )

    if not install_attempts:
        return {"ok": False, "msg": "Unable to determine repo install command."}

    output_tail = ""
    used_mode = ""
    used_ref = ""
    for mode, ref, install_cmd in install_attempts:
        exit_code, output = ContainerManager.exec_command(container, install_cmd)
        output_tail = str(output or "").strip()[-1600:]
        if exit_code == 0:
            used_mode = mode
            used_ref = ref
            break
    else:
        return {
            "ok": False,
            "msg": "Repository installation failed.",
            "repo_url": str(install_spec.get("repo_url") or clean_repo_url),
            "language": inferred_language,
            "error": output_tail,
        }

    append_worker_install_record(
        worker_id=safe_worker_id,
        package_name=resolved_package_name or str(install_spec.get("repo") or "repo"),
        package_type=inferred_language,
        version_installed=used_ref or str(install_spec.get("ref") or "").strip() or None,
        install_order=1,
    )
    upsert_package_profile(
        worker_db_id=safe_worker_id,
        package_name=resolved_package_name or str(install_spec.get("repo") or "repo"),
        package_type=inferred_language,
        version=used_ref or str(install_spec.get("ref") or "").strip() or None,
        source="chat_repo_install",
        auto_commit=True,
    )
    if specialist_instance is not None:
        specialist_instance_context.record_package(
            specialist_instance,
            package_name=resolved_package_name or str(install_spec.get("repo") or "repo"),
            package_type=inferred_language,
            version=used_ref or str(install_spec.get("ref") or "").strip() or None,
            source="chat_repo_install",
        )
    return {
        "ok": True,
        "worker_id": safe_worker_id,
        "worker_name": str(worker.worker_name or "").strip(),
        "repo_url": str(install_spec.get("repo_url") or clean_repo_url),
        "ref": used_ref or str(install_spec.get("ref") or "").strip() or None,
        "package_name": resolved_package_name or str(install_spec.get("repo") or "repo"),
        "language": inferred_language,
        "install_mode": used_mode,
        "specialist_profile_id": (
            getattr(specialist_instance, "profile_id", None)
            if specialist_instance is not None
            else None
        ),
        "specialist_instance_id": (
            getattr(specialist_instance, "instance_id", None)
            if specialist_instance is not None
            else None
        ),
    }


def _serialize_worker_tool_result(result: Any) -> str:
    if isinstance(result, str):
        return result[:4000]
    if isinstance(result, dict) and (isinstance(result.get("skill_read"), dict) or result.get("project_task_query") is True or result.get("task_plan_read_result") is True or result.get("project_file_result") is True or result.get("quick_exec_result") is True or result.get("chat_progress_result") is True):
        # Catalog reads are already paginated. Truncating this JSON would lose
        # both instructions and the continuation pointer while claiming success.
        # Task-change read_plan also promises a complete bounded contract.
        return json.dumps(result, ensure_ascii=False)
    try:
        return json.dumps(result, ensure_ascii=False)[:4000]
    except Exception:
        return str(result)[:4000]


def _worker_chat_json_tool_protocol(tools: list[dict[str, Any]]) -> str:
    """Describe the control tools for providers without native tool calling."""

    tool_rows: list[dict[str, Any]] = []
    for item in tools:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict):
            continue
        tool_rows.append(
            {
                "name": str(function.get("name") or "").strip(),
                "description": str(function.get("description") or "").strip(),
                "parameters": function.get("parameters") or {},
            }
        )
    return (
        "This provider does not expose native function calling. Use the platform's "
        "JSON Tool Call protocol instead. Reply with exactly one JSON object and no "
        "markdown or prose. To call a tool, use "
        '{"tool":"<tool name>","args":{...}}. When no tool is needed, or after '
        "the requested operation has succeeded, use "
        '{"final":"<natural-language reply>"}. Never use final to claim that a '
        "requested mutation happened unless a successful Tool Result for that mutation "
        "is already present in this turn. After a Tool Call, the platform will return "
        "its result and you must continue the loop. To submit a NEW task plan use submit_plan; "
        "the frontend displays the saved plan automatically. Never put execution_action tags "
        "in final or treat final as plan submission. Submission alone never runs analysis. "
        "After emitting ONE tool object, STOP and wait for its real result. Never concatenate objects, "
        "predict a tool result, or include a second call/final in the same response. "
        "Project Map review metadata belongs in submit_plan/project_tasks arguments when submitting "
        "a plan; otherwise put hidden review tags INSIDE the final string, never outside the JSON. "
        "Available tools:\n"
        + json.dumps(tool_rows, ensure_ascii=False, separators=(",", ":"))
    )


def _parse_worker_chat_json_tool_envelope(raw_text: str) -> dict[str, Any] | None:
    """Shared strict boundary; ambiguous replies must be corrected, not guessed."""
    from backend.services.shared.tool_call_protocol import parse_envelope, ToolProtocolError
    try:
        return parse_envelope(raw_text)
    except ToolProtocolError:
        return None


def _worker_chat_control_tools(task_plan_context: dict | None = None, project_path: str = "") -> list[dict[str, Any]]:
    """Typed control-plane tools available before an Action is confirmed."""
    from backend.services.biolab.project_task_context_service import TOOL_NAME, TOOL_DESCRIPTION, TOOL_PARAMETERS
    from backend.services.files.project_chat_file_service import TOOL_SPEC
    from backend.services.session.specialist_chat_progress_service import TOOL_SPEC as PROGRESS_TOOL
    from backend.services.session.project_task_tool_service import TOOL_SPEC as TASK_TOOL
    from backend.services.session.plan_submission_service import model_tool_spec
    from backend.services.files.image_view_service import TOOL_SPEC as IMAGE_TOOL

    tools = [
        IMAGE_TOOL,
        TOOL_SPEC,
        PROGRESS_TOOL,
        TASK_TOOL,
        model_tool_spec(),
        {"type": "function", "function": {
            "name": "quick_exec",
            "description": "Bounded read-only Python/R/shell inspection inside this Specialist container, no task card. Use for small CSV comparisons, counts and summaries; print real findings. Maximum 60 seconds. Do not install packages, run full scientific pipelines, write/overwrite/delete files or access the network. For file creation/copy/move/trash use project_files, not an Execution Action. Formal/high-cost analysis still needs a task card.",
            "parameters": {"type": "object", "properties": {
                "language": {"type": "string", "enum": ["python", "r", "shell"]},
                "code": {"type": "string"}, "cwd": {"type": "string"},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 60},
            }, "required": ["language", "code"], "additionalProperties": False},
        }},
        {"type": "function", "function": {"name": TOOL_NAME, "description": TOOL_DESCRIPTION, "parameters": TOOL_PARAMETERS}},
        {
            "type": "function",
            "function": {
                "name": "read_specialist_file",
                "description": (
                    "Read one governed file from the current project Specialist's "
                    "own /workspace. Use this before editing AGENTS.md, SOUL.md, "
                    "TOOLS.md, MEMORY.md, USER.md, IDENTITY.md, or skills/**. "
                    "Also read an exact Skill catalog location (including platform builtin-skills). "
                    "This does not inspect project data and does not require a task card."
                ),
                "parameters": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {
                        "path": {"type": "string", "description": "Exact governed file path or Skill catalog location."},
                        "start_line": {"type": "integer", "minimum": 1},
                        "end_line": {"type": "integer", "minimum": 1},
                    },
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_specialist_file",
                "description": (
                    "Create or replace one governed UTF-8 file in the current project "
                    "Specialist's /workspace after the user explicitly asks to remember "
                    "or change Specialist configuration/Skills. Read an existing file "
                    "first and preserve unrelated content. This is a lightweight "
                    "Specialist maintenance operation: it creates Specialist modified "
                    "state and does not create a project task card."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Governed path such as /workspace/AGENTS.md, "
                                "/workspace/MEMORY.md, or /workspace/skills/example/SKILL.md."
                            ),
                        },
                        "content": {
                            "type": "string",
                            "description": "Complete new UTF-8 file content.",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Short reason grounded in the user's explicit request.",
                        },
                    },
                    "required": ["path", "content", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cancel_execution_action",
                "description": (
                    "Cancel one existing non-running Execution Action after the user "
                    "explicitly says that task card is no longer wanted. Copy an exact "
                    "action_id or task_no and its version from query_project_tasks. "
                    "Never claim cancellation without this Tool Result."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action_reference": {
                            "type": "string",
                            "description": "Exact action_id or unambiguous task_no from query_project_tasks.",
                        },
                        "expected_action_version": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Exact current Action version returned by query_project_tasks.",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Short reason grounded in the user's current request.",
                        },
                    },
                    "required": [
                        "action_reference",
                        "expected_action_version",
                        "reason",
                    ],
                    "additionalProperties": False,
                },
            },
        }
    ]
    if project_path:
        from backend.services.mapcore.binding import resolve
        if resolve(project_path):
            from backend.services.session.mapcore_chat_adapter import tools as map_tools
            return map_tools(tools, planning=bool(task_plan_context))
    # Legacy projects cannot admit v2 contracts; hide those candidate fields.
    tools = json.loads(json.dumps(tools))
    for item in tools:
        fn = item["function"]
        schema = (fn["parameters"]["properties"].get("plan") if fn["name"] == "submit_plan" else
                  fn["parameters"]["properties"].get("proposal", {}).get("properties", {}).get("plan")
                  if fn["name"] == "project_tasks" else None)
        if schema:
            schema["properties"].pop("execution_semantics", None)
            schema["properties"].pop("evidence_sources", None)
    if task_plan_context:
        tools = json.loads(json.dumps([t for t in tools if t["function"]["name"] in {
            "read_specialist_file", "query_project_tasks", "read_chat_progress", "project_files", "project_tasks", "view_image"}]))
        for item in tools:
            fn = item["function"]
            if fn["name"] == "project_files":
                fn["parameters"]["properties"]["operation"]["enum"] = ["read", "list"]
                fn["description"] = "Read/list existing files to discuss a task change. No writes, moves or deletion during planning."
            elif fn["name"] == "project_tasks":
                fn["parameters"]["properties"]["operation"]["enum"] = ["read_plan", "plan_change", "regenerate_plan"]
    return tools


_WORKER_CHAT_CODE_BLOCK_RE = re.compile(
    r"```(?P<lang>[A-Za-z0-9_+-]*)\s*\n(?P<code>.*?)\s*```",
    re.DOTALL,
)
_WORKER_CHAT_ANALYSIS_PATTERNS = [
    re.compile(r"<analysis>\s*(?P<body>.*?)\s*</analysis>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<think>\s*(?P<body>.*?)\s*</think>", re.DOTALL | re.IGNORECASE),
    re.compile(r"\[analysis\]\s*(?P<body>.*?)\s*\[/analysis\]", re.DOTALL | re.IGNORECASE),
]
_WORKER_CHAT_PROJECT_MAP_REVIEW_PATTERNS = [
    re.compile(
        r"<project_map_review>\s*(?P<body>.*?)\s*</project_map_review>",
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(
        r"\[project_map_review\]\s*(?P<body>.*?)\s*\[/project_map_review\]",
        re.DOTALL | re.IGNORECASE,
    ),
]
_WORKER_CHAT_EXECUTION_ACTION_PATTERNS = [
    re.compile(
        r"<execution_action>\s*(?P<body>.*?)\s*</execution_action>",
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(
        r"\[execution_action\]\s*(?P<body>.*?)\s*\[/execution_action\]",
        re.DOTALL | re.IGNORECASE,
    ),
]
_WORKER_CHAT_FILENAME_PATTERNS = [
    re.compile(r"^\s*(?:#|//|--)\s*filename\s*:\s*(?P<name>[^\s]+)\s*$", re.IGNORECASE),
    re.compile(r"^\s*filename\s*:\s*(?P<name>[^\s]+)\s*$", re.IGNORECASE),
]
_WORKER_CHAT_PROJECT_MAP_REQUEST_RE = re.compile(
    r"(?:project\s*map|projectmap|项目地图|项目路线图|项目规划)",
    re.IGNORECASE,
)


def _normalize_worker_chat_code_language(raw_language: str) -> str:
    lang = str(raw_language or "").strip().lower()
    if lang in {"r", "rscript"}:
        return "r"
    if lang in {"python", "py"}:
        return "python"
    return lang or "python"


def _extract_worker_chat_code_filename(raw_text: str, code_text: str, language: str) -> tuple[str, str]:
    code_lines = str(code_text or "").splitlines()
    filename = ""
    cleaned_lines = code_lines
    if code_lines:
        first_line = code_lines[0].strip()
        for pattern in _WORKER_CHAT_FILENAME_PATTERNS:
            match = pattern.match(first_line)
            if match:
                filename = str(match.group("name") or "").strip()
                cleaned_lines = code_lines[1:]
                break
    if not filename:
        inline_match = re.search(r"filename\s*:\s*([^\s`]+)", str(raw_text or ""), re.IGNORECASE)
        if inline_match:
            filename = str(inline_match.group(1) or "").strip()
    cleaned_code = "\n".join(cleaned_lines).strip()
    if not filename and cleaned_code:
        filename = "worker_snippet.R" if language == "r" else "worker_snippet.py"
    return cleaned_code, filename


def _extract_worker_chat_structured_payload(raw_reply: str) -> dict[str, Any]:
    raw_text = str(raw_reply or "").strip()
    visible_text, project_flow_delta = extract_project_flow_delta(raw_text)
    execution_action = None
    execution_action_status = "missing"
    for pattern in _WORKER_CHAT_EXECUTION_ACTION_PATTERNS:
        match = pattern.search(visible_text)
        if not match:
            continue
        visible_text = pattern.sub("", visible_text, count=1).strip()
        try:
            candidate = json.loads(str(match.group("body") or "").strip())
            if isinstance(candidate, dict):
                execution_action = candidate
                execution_action_status = "valid"
            else:
                execution_action_status = "malformed"
        except (TypeError, ValueError, json.JSONDecodeError):
            execution_action_status = "malformed"
        break
    project_map_review = None
    project_map_review_status = "missing"
    for pattern in _WORKER_CHAT_PROJECT_MAP_REVIEW_PATTERNS:
        match = pattern.search(visible_text)
        if not match:
            continue
        visible_text = pattern.sub("", visible_text, count=1).strip()
        try:
            candidate = json.loads(str(match.group("body") or "").strip())
            if isinstance(candidate, dict):
                project_map_review = candidate
                project_map_review_status = "valid"
            else:
                project_map_review_status = "malformed"
        except (TypeError, ValueError, json.JSONDecodeError):
            project_map_review_status = "malformed"
        break
    analysis_summary = ""
    working_text = visible_text

    for pattern in _WORKER_CHAT_ANALYSIS_PATTERNS:
        match = pattern.search(working_text)
        if not match:
            continue
        analysis_summary = str(match.group("body") or "").strip()
        working_text = pattern.sub("", working_text, count=1).strip()
        break

    code = ""
    code_language = ""
    code_filename = ""
    code_matches = [
        match
        for match in _WORKER_CHAT_CODE_BLOCK_RE.finditer(working_text)
        if str(match.group("lang") or "").strip().lower()
        in {"python", "py", "r", "rscript"}
        or bool(
            _WORKER_CHAT_FILENAME_PATTERNS[0].match(
                str(match.group("code") or "").splitlines()[0].strip()
            )
            if str(match.group("code") or "").splitlines()
            else False
        )
        or bool(
            _WORKER_CHAT_FILENAME_PATTERNS[1].match(
                str(match.group("code") or "").splitlines()[0].strip()
            )
            if str(match.group("code") or "").splitlines()
            else False
        )
    ]
    if code_matches:
        last_match = code_matches[-1]
        code_language = _normalize_worker_chat_code_language(last_match.group("lang") or "")
        code, code_filename = _extract_worker_chat_code_filename(raw_text, last_match.group("code") or "", code_language)
        working_text = (
            working_text[:last_match.start()] + working_text[last_match.end():]
        ).strip()

    content = re.sub(r"\n{3,}", "\n\n", working_text).strip()
    if not content:
        if code:
            content = "I attached a code snippet below."
        elif analysis_summary:
            content = "I attached a short analysis note below."
        elif project_map_review_status != "missing":
            content = "I have no additional update right now."
        else:
            content = raw_text

    return {
        "content": content,
        "analysis_summary": analysis_summary[:1200],
        "code": code,
        "code_language": code_language,
        "code_filename": code_filename[:255],
        "project_flow_delta": project_flow_delta,
        "project_map_review": project_map_review,
        "project_map_review_status": project_map_review_status,
        "execution_action": execution_action,
        "execution_action_status": execution_action_status,
    }


def _is_worker_project_map_generation_request(user_message: str) -> bool:
    """Return True only for an explicit request to create or revise Project Map."""

    text = str(user_message or "").strip()
    if not text or not _WORKER_CHAT_PROJECT_MAP_REQUEST_RE.search(text):
        return False
    action_words = (
        "生成",
        "创建",
        "建立",
        "制定",
        "更新",
        "修改",
        "重做",
        "刷新",
        "同步",
        "generate",
        "create",
        "build",
        "update",
        "revise",
        "refresh",
        "sync",
    )
    lowered = text.casefold()
    return any(word in lowered for word in action_words)


def _specialist_project_map_snapshot(
    *,
    project_path: str,
    specialist_instance_id: str,
) -> dict[str, Any]:
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        return bound.goals().view(specialist_instance_id)
    from backend.services.observer.observer_engine import observer_engine

    state = observer_engine.state(project_path)
    specialist = dict(
        (state.get("specialists") or {}).get(specialist_instance_id) or {}
    )
    project_map = dict(specialist.get("project_map") or {})
    from backend.services.observer.project_map_model import project_map_view
    return project_map_view(project_map)


def _save_specialist_team_plan(project_path, plan_data):
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound:
        from backend.services.mapcore.views import save_team, project_flow
        save_team(bound, plan_data)
        # Publishing a roster change must not publish legacy node mutations.
        plan_data.clear()
        plan_data.update(project_flow(bound))
        return
    save_plan_json(project_path, plan_data)


def _extract_project_map_draft_json(raw_text: str) -> dict[str, Any] | None:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            parsed, _end = decoder.raw_decode(text[match.start():])
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(parsed, dict):
            continue
        candidate = parsed.get("project_map")
        if isinstance(candidate, dict):
            return candidate
        if "direction" in parsed and "milestones" in parsed:
            return parsed
    return None


def _normalize_ai_project_map_draft(
    candidate: dict[str, Any],
    *,
    current_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge an editable draft without removing goals or granting completion authority."""
    from backend.services.observer.project_map_model import merge_ai_project_map

    return merge_ai_project_map(candidate, current_map)


def _generate_worker_project_map_draft(
    *,
    client: OpenAI,
    model_name: str,
    project_path: str,
    specialist_name: str,
    specialist_type: str,
    persona_prompt: str,
    current_map: dict[str, Any],
    project_context: str,
    latest_execution_session: dict[str, Any] | None,
    chat_messages: list[dict[str, Any]] | None,
    user_request: str = "",
) -> dict[str, Any]:
    latest_result = _build_worker_latest_result_digest_context(latest_execution_session)
    recent_chat = []
    for item in list(chat_messages or [])[-16:]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        recent_chat.append(
            {
                "role": str(item.get("role") or "unknown"),
                "content": content[:3000],
            }
        )
    context_payload = {
        "project_path": project_path,
        "specialist": {
            "name": specialist_name,
            "type": specialist_type,
            "persona": persona_prompt[:4000],
        },
        # Keep identities/statuses for incremental updates, not every historical
        # evidence body. Normalization below retains the full protected records.
        "authoritative_project_map": {
            "map_version": current_map.get("map_version", 0),
            "direction": current_map.get("direction", ""),
            "milestones": [{key: item.get(key) for key in
                            ("milestone_id", "title", "status", "focused")}
                           for item in current_map.get("milestones") or [] if isinstance(item, dict)],
        },
        "latest_reviewed_execution_result": latest_result,
        "project_context": str(project_context or "")[:18000],
        "recent_chat": recent_chat,
        "user_request": str(user_request or "").strip(),
    }
    system_prompt = (
        "You are the bound project Specialist generating an editable Project Map draft. "
        "Use the supplied project context, verified execution result, and recent chat. "
        "Return JSON only with one top-level key project_map. The project_map must contain "
        "direction and milestones only. direction is the overall project outcome; preserve an "
        "existing direction. Each milestone has title, status and a boolean focused marker, "
        "plus its existing milestone_id when available. Focus indicates what matters now, not execution. "
        "For an empty map suggest 3-5 measurable goals, including final delivery and user acceptance. "
        "For an existing map preserve ALL unfinished and accepted goals and their IDs. Update "
        "unfinished goals from current evidence and append only genuinely necessary new goals, "
        "usually 1-3 if needed; there is no quota and no requirement to finish all previous goals. "
        "If the overall outcome is achieved, keep the map without inventing another batch of work. "
        "Completed goals must not be focused, renamed, removed or reopened. Do not output phase, "
        "current_task or next_step. "
        "For newly proposed milestones, status may only be pending or in_progress. Never mark "
        "a new milestone completed merely because chat text claims it; Observer owns evidence "
        "and user acceptance. Preserve existing milestone_id values and protected completion "
        "states when revising an existing map. Keep each field concise and use the project's "
        "working language. Do not include Markdown or commentary."
    )
    kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": json.dumps(context_payload, ensure_ascii=False),
            },
        ],
        "response_format": {"type": "json_object"},
    }
    try:
        completion = client.chat.completions.create(**kwargs)
    except Exception as response_format_error:
        log_warning(
            "[ProjectMap] JSON response_format unavailable:",
            response_format_error,
        )
        kwargs.pop("response_format", None)
        completion = client.chat.completions.create(**kwargs)
    choice = completion.choices[0] if completion and completion.choices else None
    content = str(getattr(choice.message if choice else None, "content", "") or "")
    parsed = _extract_project_map_draft_json(content)
    if not isinstance(parsed, dict):
        raise ValueError("Specialist did not return a valid Project Map JSON draft")
    draft = _normalize_ai_project_map_draft(parsed, current_map=current_map)
    if not draft.get("direction"):
        raise ValueError("Generated Project Map is missing the overall project goal")
    if not draft.get("milestones"):
        raise ValueError("Generated Project Map has no milestones")
    return draft


def _project_map_review_from_ai_draft(
    draft: dict[str, Any],
    *,
    current_map: dict[str, Any],
) -> dict[str, Any]:
    expected_version = max(0, int(current_map.get("map_version") or 0))
    if not str(current_map.get("direction") or "").strip():
        return {
            "result": "bootstrap",
            "expected_map_version": expected_version,
            "bootstrap_map": {
                "direction": str(draft.get("direction") or "").strip(),
                "milestones": list(draft.get("milestones") or []),
            },
            "completed_milestones": [],
            "proposed_adjustments": [],
            "reason": "User explicitly asked the Specialist to generate Project Map.",
        }

    proposals: list[dict[str, Any]] = []
    for map_field in ("direction", "milestones"):
        proposed = draft.get(map_field)
        current = current_map.get(map_field)
        if proposed == current:
            continue
        proposals.append(
            {
                "field": map_field,
                "proposal": (
                    json.dumps(proposed, ensure_ascii=False)
                    if map_field == "milestones"
                    else str(proposed or "").strip()
                ),
                "reason": "Specialist-generated revision requested by the user.",
                "evidence": [],
            }
        )
    return {
        "result": "update_proposed",
        "expected_map_version": expected_version,
        "focus_milestone_ids": [item["milestone_id"] for item in draft.get("milestones", [])
                                if item.get("focused") and item.get("milestone_id")],
        "completed_milestones": [],
        "proposed_adjustments": proposals,
        "reason": "User explicitly asked the Specialist to update Project Map.",
    }


def _record_worker_project_map_review(
    *,
    folder: str,
    specialist_instance_id: str,
    structured_reply: dict[str, Any],
    gateway_command: Any,
) -> dict[str, Any] | None:
    instance_id = str(specialist_instance_id or "").strip()
    if not instance_id:
        return None
    try:
        from backend.services.observer.observer_engine import observer_engine

        injected_map = gateway_command.payload.get("specialist_project_map")
        injected_map = injected_map if isinstance(injected_map, dict) else {}
        expected_version = int(injected_map.get("map_version") or 0)
        message_id = str(gateway_command.envelope.message_id or "").strip()
        review_payload = structured_reply.get("project_map_review")
        review_payload = (
            dict(review_payload) if isinstance(review_payload, dict) else review_payload
        )
        proposal_status = str(
            structured_reply.get("execution_action_status") or "missing"
        ).strip().lower()
        if (
            isinstance(review_payload, dict)
            and proposal_status != "missing"
            and not bool(structured_reply.get("execution_action_persisted"))
        ):
            review_payload["reason"] = (
                "ExecutionAction proposal was rejected; no confirmation card was created."
            )
        return observer_engine.review_specialist_project_map(
            project_path=folder,
            specialist_instance_id=instance_id,
            review=review_payload,
            review_status=str(
                structured_reply.get("project_map_review_status") or "missing"
            ),
            expected_map_version=expected_version,
            source="worker_chat.project_map_review",
            conversation_id=str(
                gateway_command.envelope.conversation_id or ""
            ).strip()
            or None,
            session_id=str(gateway_command.binding.session_id or "").strip() or None,
            causation_id=message_id or None,
            idempotency_key=(
                f"worker-chat-project-map-review:{message_id}" if message_id else None
            ),
        )
    except Exception as review_err:
        log_warning("[ProjectMap] Failed to record Specialist review:", review_err)
        return None


def _record_worker_execution_action_rejection(
    *,
    folder: str,
    specialist_instance_id: str,
    gateway_command: Any,
    reason: str,
    proposal_status: str,
) -> None:
    try:
        from backend.services.observer.observer_engine import observer_engine

        instance_id = str(specialist_instance_id or "").strip() or "unbound"
        message_id = str(
            getattr(getattr(gateway_command, "envelope", None), "message_id", "")
            or ""
        ).strip()
        reason_text = str(reason or "").strip()[:2000]
        reason_key = hashlib.sha256(reason_text.encode("utf-8")).hexdigest()[:12]
        observer_engine.record(
            event_type="execution.session.action.proposal_rejected",
            project_id=observer_engine.project_id_for_path(folder),
            project_path=folder,
            source="worker_chat.execution_action",
            subject_type="specialist",
            subject_id=instance_id,
            payload={
                "specialist_instance_id": (
                    instance_id if instance_id != "unbound" else None
                ),
                "proposal_status": str(proposal_status or "invalid"),
                "reason": reason_text,
                "gateway_message_id": message_id or None,
            },
            correlation_id=message_id or instance_id,
            causation_id=message_id or None,
            severity="warning",
            idempotency_key=(
                f"execution-action-proposal-rejected:{message_id or instance_id}:"
                f"{reason_key}"
            ),
        )
    except Exception as observer_err:
        log_warning(
            "[ExecutionAction] Failed to observe rejected proposal:",
            observer_err,
        )


def _bind_execution_action_planned_skills(
    action: dict[str, Any], *, folder: str, specialist_instance_id: str,
) -> dict[str, Any]:
    """Skill references are advisory metadata, not the task-confirmation gate."""
    if not action.get("planned_skills"):
        return {**action, "planned_skills": [], "skill_warnings": []}
    from backend.services.specialist.skill_catalog_service import catalog_from_records, bind_planned_skills
    instance = specialist_system.get_instance(project_path=folder, instance_id=specialist_instance_id)
    catalog = catalog_from_records(
        specialist_instance_context.list_available_skill_records(instance),
        workspace_path=instance.workspace_path,
    )
    planned, warnings = bind_planned_skills(action.get("planned_skills"), catalog)
    return {**action, "planned_skills": planned, "skill_warnings": warnings}


def _prepare_worker_execution_action(
    *,
    folder: str,
    worker_id: int,
    worker_type: str,
    worker_name: str,
    roster_entry_id: str,
    specialist_instance_id: str,
    specialist_profile_id: str,
    persona_prompt: str,
    structured_reply: dict[str, Any],
    gateway_command: Any,
    submission_id: str = "",
) -> dict[str, Any] | None:
    """Validate and persist a Specialist plan; the card is only its projection."""
    action = structured_reply.get("execution_action")
    proposal_status = str(
        structured_reply.get("execution_action_status") or "missing"
    ).strip().lower()
    if proposal_status != "valid" or not isinstance(action, dict):
        if proposal_status == "malformed":
            structured_reply["execution_action_error"] = (
                "The Specialist produced malformed ExecutionAction JSON."
            )
        rejection_reason = str(
            structured_reply.get("execution_action_error") or ""
        ).strip()
        if rejection_reason:
            _record_worker_execution_action_rejection(
                folder=folder,
                specialist_instance_id=specialist_instance_id,
                gateway_command=gateway_command,
                reason=rejection_reason,
                proposal_status=proposal_status,
            )
        return None
    clean_instance_id = str(specialist_instance_id or "").strip()
    safe_worker_id = max(0, int(worker_id or 0))
    if not clean_instance_id or safe_worker_id <= 0:
        log_warning(
            "[ExecutionAction] Ignoring proposal without a bound Specialist instance:",
            clean_instance_id,
            safe_worker_id,
        )
        structured_reply["execution_action_error"] = (
            "The action is not bound to a durable Specialist instance."
        )
        _record_worker_execution_action_rejection(
            folder=folder,
            specialist_instance_id=specialist_instance_id,
            gateway_command=gateway_command,
            reason=str(structured_reply["execution_action_error"]),
            proposal_status="unbound",
        )
        return None
    try:
        action = _bind_execution_action_planned_skills(
            action,
            folder=folder,
            specialist_instance_id=clean_instance_id,
        )
        action = _bind_execution_action_project_map_targets(
            action,
            gateway_command=gateway_command,
        )
        session = propose_execution_action(
            folder,
            worker_id=safe_worker_id,
            worker_type=str(worker_type or "").strip(),
            specialist_instance_id=clean_instance_id,
            action=action,
            submission_id=submission_id,
            metadata={
                "created_via": "submit_plan" if submission_id else "worker_chat",
                "worker_name": str(worker_name or "").strip(),
                "roster_entry_id": str(roster_entry_id or "").strip(),
                "specialist_profile_id": str(specialist_profile_id or "").strip(),
                "gateway_session_id": str(
                    getattr(gateway_command.binding, "session_id", "") or ""
                ).strip(),
                "gateway_message_id": str(
                    getattr(gateway_command.envelope, "message_id", "") or ""
                ).strip(),
            },
        )
        session_id = str(session.get("session_id") or "").strip()
        structured_reply.pop("execution_action_error", None)
        if not session_id:
            return None
        # Submission already resolved/froze this plan's input dependencies. The
        # ensuing projection checks the shared graph once, not once per action.
        summary = build_execution_session_summary(folder, session_id, refresh_dependencies=False)
        # A replay can refer to an older card while another card is selected.
        action_id = str((session.get("current_action") or {}).get("action_id") or "")
        summary["current_action"] = _execution_action_from_session_payload(summary, action_id)
        return summary
    except Exception as action_err:
        log_warning("[ExecutionAction] Failed to prepare confirmation card:", action_err)
        structured_reply["execution_action_error"] = str(action_err).strip() or (
            "The ExecutionAction could not be validated."
        )
        _record_worker_execution_action_rejection(
            folder=folder,
            specialist_instance_id=specialist_instance_id,
            gateway_command=gateway_command,
            reason=str(structured_reply["execution_action_error"]),
            proposal_status="validation_failed",
        )
        return None


def _bind_execution_action_project_map_targets(
    action: dict[str, Any],
    *,
    gateway_command: Any,
) -> dict[str, Any]:
    """Bind model-supplied milestone IDs to the authoritative injected map."""

    bound_action = dict(action)
    raw_target_ids = bound_action.get("target_milestone_ids")
    invalid_target_ids: list[str] = []
    if raw_target_ids is None:
        raw_target_ids = []
    if not isinstance(raw_target_ids, list):
        malformed_target = str(raw_target_ids or "").strip()
        if malformed_target:
            invalid_target_ids.append(malformed_target[:160])
        raw_target_ids = []

    target_ids: list[str] = []
    for raw_target_id in raw_target_ids[:20]:
        target_id = str(raw_target_id or "").strip()
        if target_id and target_id not in target_ids:
            target_ids.append(target_id)

    payload = getattr(gateway_command, "payload", {})
    payload = payload if isinstance(payload, dict) else {}
    project_map = payload.get("specialist_project_map")
    project_map = project_map if isinstance(project_map, dict) else {}
    milestone_by_id = {
        str(item.get("milestone_id") or item.get("id") or "").strip(): item
        for item in list(project_map.get("milestones") or [])
        if isinstance(item, dict)
        and str(item.get("milestone_id") or item.get("id") or "").strip()
    }
    allowed_ids = set(milestone_by_id)
    unknown_ids = sorted(set(target_ids).difference(allowed_ids))
    invalid_target_ids.extend(
        target_id for target_id in unknown_ids if target_id not in invalid_target_ids
    )
    target_ids = [target_id for target_id in target_ids if target_id in allowed_ids]
    if invalid_target_ids:
        log_warning(
            "[ExecutionAction] Ignoring Project Map milestone targets outside the "
            "injected snapshot:",
            ", ".join(invalid_target_ids),
        )

    try:
        map_version = int(project_map.get("map_version") or 0)
    except (TypeError, ValueError):
        map_version = 0
    bound_action["target_milestone_ids"] = target_ids
    bound_action["invalid_target_milestone_ids"] = invalid_target_ids[:20]
    # Keep a small semantic snapshot so completion can distinguish an
    # unrelated Project Map revision from a real change to the target goal.
    # The stable milestone_id remains the primary identity; position and
    # progress status are deliberately excluded from this comparison.
    bound_action["target_milestone_snapshots"] = [
        {
            "milestone_id": milestone_id,
            "title": str(milestone_by_id[milestone_id].get("title") or "").strip(),
        }
        for milestone_id in target_ids
    ]
    # Never trust a model-supplied map version. The Gateway snapshot is the
    # authority used later for optimistic concurrency when the claim is filed.
    bound_action["target_project_map_version"] = max(0, map_version)
    return bound_action


def _execution_action_plan_status(action_status: str) -> str:
    normalized = str(action_status or "").strip().lower()
    if normalized == "awaiting_confirmation":
        return "proposed"
    if normalized in {"confirmed", "queued_resources", "queued"}:
        return "queued"
    if normalized == "running":
        return "running"
    if normalized == "reviewing":
        return "running"
    if normalized == "completed":
        return "success"
    if normalized == "needs_attention":
        return "blocked"
    if normalized == "failed":
        return "error"
    if normalized == "cancelled":
        return "cancelled"
    return "proposed"


def _execution_action_from_session_payload(
    execution_session: dict[str, Any] | None,
    action_id: str,
) -> dict[str, Any] | None:
    if not isinstance(execution_session, dict):
        return None
    clean_action_id = str(action_id or "").strip()
    for action in list(execution_session.get("actions") or []):
        if (
            isinstance(action, dict)
            and str(action.get("action_id") or "").strip() == clean_action_id
        ):
            return dict(action)
    current = execution_session.get("current_action")
    if (
        isinstance(current, dict)
        and str(current.get("action_id") or "").strip() == clean_action_id
    ):
        return dict(current)
    return None


def _execution_action_runtime_steps(action: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Translate frozen notebook cells into the Runtime's planned-step contract."""
    source = action if isinstance(action, dict) else {}
    staged_notebook = source.get("staged_notebook")
    staged_notebook = staged_notebook if isinstance(staged_notebook, dict) else {}
    raw_cells = staged_notebook.get("cells")
    rows: list[dict[str, Any]] = []
    for index, cell in enumerate(raw_cells if isinstance(raw_cells, list) else [], start=1):
        if not isinstance(cell, dict):
            continue
        purpose = str(cell.get("purpose") or cell.get("goal") or "").strip()
        code = str(cell.get("code") or "")
        if not purpose or not code.strip():
            continue
        expected_outputs = [
            str(item).strip()
            for item in list(cell.get("expected_outputs") or [])
            if str(item).strip()
        ]
        rows.append(
            {
                "cell_id": str(cell.get("cell_id") or f"cell_{index:03d}").strip(),
                "order": int(cell.get("order") or index),
                "title": str(cell.get("title") or purpose).strip()[:240],
                "goal": purpose,
                "purpose": purpose,
                "language": str(cell.get("language") or "python").strip().lower(),
                "code": code,
                "checkpoint_hint": None,
                "inputs": [],
                "outputs": expected_outputs,
                "expected_outputs": expected_outputs,
            }
        )
    return rows


def _project_execution_action_to_plan(
    folder: str,
    execution_session: dict[str, Any] | None,
    action_id: str = "",
) -> tuple[dict[str, Any] | None, bool]:
    """Project one Session Action onto its own stable canvas task card."""
    if not isinstance(execution_session, dict):
        return None, False
    action = (
        _execution_action_from_session_payload(execution_session, action_id)
        if str(action_id or "").strip()
        else execution_session.get("current_action")
    )
    action = action if isinstance(action, dict) else {}
    action_id = str(action.get("action_id") or "").strip()
    session_id = str(execution_session.get("session_id") or "").strip()
    # Callback payloads are snapshots, and the selected Action can change while
    # a callback is in flight. The persisted Action, addressed by ID, owns its
    # lifecycle; never replay an older running snapshot over its terminal state.
    stored_session = get_execution_session(folder, session_id) if session_id else None
    stored_session = stored_session if isinstance(stored_session, dict) else {}
    stored_action = _execution_action_from_session_payload(stored_session, action_id)
    if stored_action is not None:
        action = stored_action
    title = str(action.get("title") or "").strip()
    if not action_id or not session_id or not title:
        return None, False

    plan = load_plan_json(folder)
    plan = dict(plan) if isinstance(plan, dict) else {"nodes": []}
    nodes = [dict(node) for node in list(plan.get("nodes") or []) if isinstance(node, dict)]
    metadata_source = execution_session.get("metadata")
    if not isinstance(metadata_source, dict):
        metadata_source = stored_session.get("metadata")
    metadata = (
        dict(metadata_source or {})
        if isinstance(metadata_source, dict)
        else {}
    )
    instance_id = str(
        execution_session.get("specialist_instance_id")
        or stored_session.get("specialist_instance_id")
        or ""
    ).strip()
    roster_entry_id = str(metadata.get("roster_entry_id") or "").strip()
    worker_id = max(0, int(execution_session.get("worker_id") or stored_session.get("worker_id") or 0))
    worker_type = str(execution_session.get("worker_type") or stored_session.get("worker_type") or "").strip()
    reusable: dict[str, Any] = {}
    replace_index = len(nodes)
    retained: list[dict[str, Any]] = []
    replaces_action_id = str(action.get("replaces_action_id") or "").strip()
    for node in nodes:
        node_id = str(node.get("id") or "").strip()
        is_current = node_id == action_id
        is_orphan_legacy_duplicate = (
            str(node.get("type") or "").strip().lower() == "execution_action"
            and not str(node.get("execution_session_id") or "").strip()
            and str(node.get("title") or node.get("label") or "").strip()
            == title
        )
        if is_current or is_orphan_legacy_duplicate:
            if is_current:
                reusable = dict(node)
            replace_index = min(replace_index, len(retained))
            continue
        if replaces_action_id and node_id == replaces_action_id:
            superseded = dict(node)
            superseded["graph_state"] = "superseded"
            superseded["superseded_by_action_id"] = action_id
            superseded["superseded_at"] = int(time.time() * 1000)
            retained.append(superseded)
            replace_index = min(replace_index, len(retained))
            continue
        retained.append(node)

    action_status = str(action.get("status") or "awaiting_confirmation").strip().lower()
    if action.get('task_root_dir'):
        from backend.services.files import task_bundle_service as bundles
        from backend.services.files.task_merge_service import view_action
        action = view_action(action, bundles.read_task(folder, action_id, refresh=False))
        action_status = str(action.get('status') or action_status)
    plan_status = _execution_action_plan_status(action_status)
    result_digest = (
        dict(action.get("result_digest") or {})
        if isinstance(action.get("result_digest"), dict)
        else {}
    )
    task_scientific_result = None
    if result_digest:
        digest_goal = str(result_digest.get("goal_status") or "needs_review").strip().lower()
        task_scientific_result = {
            "schema_version": 6,
            "result_id": str(result_digest.get("result_id") or "").strip(),
            "answer": str(result_digest.get("direct_answer") or "").strip(),
            "direct_answer": str(result_digest.get("direct_answer") or "").strip(),
            "key_observations": list(result_digest.get("key_observations") or [])[:8],
            "task_aim_status": digest_goal,
            "completion_state": (
                "complete"
                if digest_goal == "met"
                else ("partial" if digest_goal == "partially_met" else "incomplete")
            ),
            "limitations": list(result_digest.get("limitations") or [])[:8],
            "evidence": [
                {
                    "kind": "statement",
                    "summary": str(item.get("claim") or "").strip(),
                    "path": str(item.get("source") or "").strip(),
                    "selector": str(item.get("selector") or "").strip(),
                }
                for item in list(result_digest.get("evidence") or [])[:12]
                if isinstance(item, dict) and str(item.get("claim") or "").strip()
            ],
            "artifacts": list(result_digest.get("artifacts") or [])[:12],
            "artifact_count": len(list(result_digest.get("artifacts") or [])),
            "next_action": str(result_digest.get("next_step") or "").strip(),
        }
    canonical = dict(reusable)
    # These markers belonged to the legacy Worker liveness reconciler, not to
    # the Action's durable state. Remove them when repairing an Action card.
    if canonical.get("blocked_reason") == "stale_running_execution_session_not_active":
        for key in (
            "blocked_reason", "resume_required", "interruption_message",
            "reconciled_from_stale_running", "reconciliation_reason", "partial_outputs",
        ):
            canonical.pop(key, None)
    if action.get("task_root_dir"):
        from backend.services.files import task_bundle_service as bundles
        bundle_state = bundles.read_task(folder, action_id)
        canonical.update({key: action.get(key) for key in (
            "task_root_dir", "execution_run_id", "plan_version", "delivery_version", "attempt_no", "output_layout_version",
        )})
        canonical.update(
            delivery_version=bundles.delivery_version(bundle_state, action),
            pause_state=action.get("pause_state"), pause_requested=action.get("pause_requested", False),
            stop_requested_at=action.get("stop_requested_at"),
            run_history=[{k: v for k, v in r.items() if k not in {"actual_output_refs", "planned_output_refs"}} for r in bundles.history(folder, action_id)],
            draft_plan_version=bundle_state.get("plan_version"),
            graph_baseline=bundles.task_graph_baseline(bundle_state, project_path=folder),
            has_pending_plan=bundle_state.get("plan_hash") != bundles.plan_hash(action),
            task_file_error=bundle_state.get("file_error"),
            deleted=bool(bundle_state.get("deleted") or bundle_state.get('merged_into_action_id')),
            merged_into_action_id=bundle_state.get('merged_into_action_id'),
            merged_sources=bundle_state.get('merged_sources') or [],
            merge_review_status=bundle_state.get('merge_review_status'),
        )
    canonical.pop("resolved_input_manifest", None)
    canonical.update(
        {
            "id": action_id,
            "action_id": action_id,
            "action_version": max(1, int(action.get("version") or 1)),
            # Action freshness, not the surrounding graph's publish time, is
            # what lets clients reject an older poll after a terminal event.
            "action_updated_at": action.get("updated_at"),
            "started_at": action.get("started_at"),
            "completed_at": action.get("completed_at"),
            "task_no": (
                str(action.get("task_no") or "").strip()
                or str(reusable.get("task_no") or "").strip()
                or None
            ),
            "execution_mode": str(
                action.get("execution_mode") or "frozen_notebook"
            ).strip().lower(),
            "dependency_resolution_version": int(
                action.get("dependency_resolution_version") or 0
            ),
            "action_hash": str(action.get("action_hash") or "").strip() or None,
            "action_status": action_status,
            "execution_status": str(action.get("execution_status") or "pending").strip(),
            "result_status": str(action.get("result_status") or "not_reviewed").strip(),
            "execution_session_id": session_id,
            "type": "execution_action",
            "label": title,
            "title": title,
            "task_title": title,
            "instruction": str(action.get("instruction") or "").strip(),
            "inputs": [str(item).strip() for item in list(action.get("inputs") or []) if str(item).strip()],
            "input_refs": [
                dict(item)
                for item in list(action.get("input_refs") or [])
                if isinstance(item, dict)
            ],
            "dependencies": [
                str(item).strip()
                for item in list(action.get("dependencies") or [])
                if str(item).strip()
            ],
            "unmet_dependencies": [
                str(item).strip()
                for item in list(action.get("unmet_dependencies") or [])
                if str(item).strip()
            ],
            "dependency_status": str(
                action.get("dependency_status") or "ready"
            ).strip(),
            "expected_outputs": [str(item).strip() for item in list(action.get("expected_outputs") or []) if str(item).strip()],
            "planned_output_refs": [
                dict(item)
                for item in list(action.get("planned_output_refs") or [])
                if isinstance(item, dict)
            ],
            "actual_output_refs": [
                dict(item)
                for item in list(action.get("actual_output_refs") or [])
                if isinstance(item, dict)
            ],
            "completion_criteria": [str(item).strip() for item in list(action.get("completion_criteria") or []) if str(item).strip()],
            "target_milestone_ids": [
                str(item).strip()
                for item in list(action.get("target_milestone_ids") or [])
                if str(item).strip()
            ],
            "invalid_target_milestone_ids": [
                str(item).strip()
                for item in list(action.get("invalid_target_milestone_ids") or [])
                if str(item).strip()
            ],
            "target_project_map_version": action.get("target_project_map_version"),
            "project_map_completion_claim": (
                dict(action.get("project_map_completion_claim") or {})
                if isinstance(action.get("project_map_completion_claim"), dict)
                else None
            ),
            "specialist_plan": [str(item).strip() for item in list(action.get("specialist_plan") or []) if str(item).strip()],
            "planned_skills": [
                dict(item)
                for item in list(action.get("planned_skills") or [])[:30]
                if isinstance(item, dict)
            ],
            "activated_skills": [
                dict(item)
                for item in list(action.get("activated_skills") or [])[:30]
                if isinstance(item, dict)
            ],
            "tool_calls": [
                dict(item)
                for item in list(action.get("tool_calls") or [])[:200]
                if isinstance(item, dict)
            ],
            "code_provenance": (
                dict(action.get("code_provenance") or {})
                if isinstance(action.get("code_provenance"), dict)
                else None
            ),
            "staged_notebook": (
                dict(action.get("staged_notebook") or {})
                if isinstance(action.get("staged_notebook"), dict)
                else None
            ),
            "notebook_hash": str(action.get("notebook_hash") or "").strip() or None,
            "confirmed_notebook_hash": str(action.get("confirmed_notebook_hash") or "").strip() or None,
            "bounded_repair_policy": (
                dict(action.get("bounded_repair_policy") or {})
                if isinstance(action.get("bounded_repair_policy"), dict)
                else None
            ),
            "confirmation": (
                dict(action.get("confirmation") or {})
                if isinstance(action.get("confirmation"), dict)
                else None
            ),
            "output_bundle": (
                dict(action.get("output_bundle") or {})
                if isinstance(action.get("output_bundle"), dict)
                else {
                    "root_path": (
                        str(action.get("output_dir") or "").strip()
                        or f"outputs/{action_id}"
                    ),
                    "artifacts": [
                        str(item).strip()
                        for item in list(action.get("output_files") or [])
                        if str(item).strip()
                    ],
                }
            ),
            "outputs": [str(item).strip() for item in list(action.get("output_files") or []) if str(item).strip()],
            "evidence": [str(item).strip() for item in list(action.get("output_files") or []) if str(item).strip()],
            "summary": str(action.get("summary") or "").strip(),
            "execution_summary": str(action.get("summary") or "").strip(),
            "result_digest": result_digest or None,
            "task_scientific_result": task_scientific_result,
            "error_log": str(action.get("error") or "").strip(),
            "risk_level": str(action.get("risk_level") or "standard").strip(),
            "confirmation_required": bool(action.get("confirmation_required", True)),
            "user_confirmed": action_status != "awaiting_confirmation",
            "status": plan_status,
            "binding_locked": action_status in {"confirmed", "queued", "running", "reviewing"},
            "worker_type": worker_type,
            "selected_worker_id": worker_id or None,
            "selected_worker_name": str(metadata.get("worker_name") or "").strip() or None,
            "selected_roster_entry_id": roster_entry_id or None,
            "specialist_instance_id": instance_id or None,
            "specialist_profile_id": str(metadata.get("specialist_profile_id") or "").strip() or None,
            "output_layout_version": int(action.get("output_layout_version") or 0),
            "attempt_no": max(1, int(action.get("attempt_no") or 1)),
            "replaces_action_id": replaces_action_id or None,
            "execution_intent": action.get("execution_intent"),
            "base_execution_run_id": action.get("base_execution_run_id"),
            "change_summary": action.get("change_summary"),
            "change_assessment": action.get("change_assessment"),
            "replacement_of": (
                dict(action.get("replacement_of") or {})
                if isinstance(action.get("replacement_of"), dict)
                else None
            ),
            "output_dir": (
                str(action.get("output_dir") or "").strip()
                or f"outputs/{action_id}"
            ),
        }
    )
    if not str(canonical.get("task_no") or "").strip():
        canonical["task_no"] = (
            str(action.get("task_no") or "").strip()
            or f"T{len(retained) + 1:03d}"
        )
    if not str(canonical.get("task_uid") or "").strip():
        canonical["task_uid"] = f"tsk_{uuid.uuid4().hex[:24]}"
    canonical = {key: value for key, value in canonical.items() if value is not None}
    if canonical.get('merged_sources') and canonical.get('merge_review_status') == 'needs_review' and action_status == 'needs_attention':
        canonical.update(action_status='needs_attention', status='needs_attention', graph_state='ready',
                         result_status='not_reviewed', summary='Tasks and results have been merged. Review each execution result and verify the overall completion criteria.')
    retained.insert(min(replace_index, len(retained)), canonical)

    if replaces_action_id and action_status == "completed":
        for node in retained:
            node_id = str(node.get("id") or "").strip()
            if node_id in {action_id, replaces_action_id}:
                continue
            dependencies = [
                str(item or "").strip()
                for item in list(node.get("dependencies") or [])
                if str(item or "").strip()
            ]
            if replaces_action_id not in dependencies:
                continue
            node["dependencies"] = [
                action_id if dependency == replaces_action_id else dependency
                for dependency in dependencies
            ]
            input_refs = [
                dict(item)
                for item in list(node.get("input_refs") or [])
                if isinstance(item, dict)
            ]
            for input_ref in input_refs:
                if str(input_ref.get("producer_action_id") or "").strip() == replaces_action_id:
                    input_ref["producer_action_id"] = action_id
                    input_ref["availability"] = "stale"
            node["input_refs"] = input_refs
            node["needs_rerun"] = True
            node["dependency_status"] = "stale_upstream"
            node["stale_upstream_action_ids"] = [replaces_action_id]

    from backend.services.biolab.task_dependency_resolver_service import _artifact_producer_index
    producer_index = _artifact_producer_index(folder)
    for node in retained:
        if str(node.get("type") or "").strip().lower() != "execution_action":
            continue
        readiness = dependency_readiness(folder, node, producer_index=producer_index)
        if bool(node.get("needs_rerun")):
            readiness["dependency_status"] = "stale_upstream"
        node.update(readiness)

    if nodes == retained:
        return plan, False
    plan["nodes"] = retained
    statuses = {str(node.get("status") or "").strip().lower() for node in retained}
    plan["plan_status"] = (
        "running"
        if statuses.intersection({"running", "queued"})
        else "error"
        if statuses.intersection({"error", "failed", "blocked"})
        else "success"
        if statuses and statuses.issubset({"success", "done", "completed", "succeeded"})
        else "proposed"
    )
    if not save_plan_json(folder, plan):
        raise RuntimeError(f"Could not persist canvas projection for Action {action_id}")
    try:
        publish_plan_update(folder, plan)
    except Exception as publish_err:
        log_warning("[ExecutionAction] Failed to publish canvas projection:", publish_err)
    return plan, True


def _format_worker_chat_task_text(assigned_tasks: list[dict] | None, *, max_instruction_chars: int = 180) -> str:
    """Render WorkerChat task context consistently for history, send, and fallback replies."""
    task_lines: list[str] = []
    if isinstance(assigned_tasks, list):
        for item in assigned_tasks:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id") or "").strip()
            label = str(item.get("label") or "").strip() or "unnamed"
            status = str(item.get("status") or "IDLE").upper()
            instruction = str(item.get("instruction") or "").strip()
            if len(instruction) > max_instruction_chars:
                instruction = instruction[:max_instruction_chars].rstrip() + "..."
            task_lines.append(
                f"- [{status}] {node_id or '(no-node)'} | {label}" + (f" | {instruction}" if instruction else "")
            )
    return "\n".join(task_lines) if task_lines else "- (no assigned task found)"


def _normalize_project_awareness_status(raw_status: Any) -> str:
    from backend.services.biolab.project_flow_service import normalize_project_awareness_status

    return normalize_project_awareness_status(raw_status)


def _build_worker_project_awareness_text(plan_data: dict | None, *, max_nodes: int = 18) -> str:
    return build_worker_project_awareness_text(plan_data, max_nodes=max_nodes)


def _format_worker_visible_project_path(project_data_dir: str, path_value: str) -> str:
    """Render a host project-data path as the worker-visible mount path."""
    try:
        rel = os.path.relpath(os.path.abspath(path_value), os.path.abspath(project_data_dir))
    except Exception:
        rel = os.path.basename(str(path_value or ""))
    if rel in {".", ""}:
        return PROJECT_DATA_MOUNT
    rel = rel.replace("\\", "/").lstrip("/")
    return f"{PROJECT_DATA_MOUNT}/{rel}"


def _build_worker_project_file_inventory_text(folder: str, *, max_files: int = 30) -> str:
    """Small deterministic file inventory for Worker Chat system prompts.

    Worker Chat must not depend on the LLM guessing or successfully running a
    shell command just to answer "what files are in this project?". The worker
    sees the resolved project data directory at /workspace/project_data, so scan
    that same host directory and render worker-visible paths.
    """
    try:
        _project_root, project_data_dir = resolve_project_data_dir(folder)
        data_abs = os.path.abspath(project_data_dir)
        if not os.path.isdir(data_abs):
            return "Project file inventory: unavailable (project data directory not found)."

        rows: list[tuple[str, int]] = []
        for root, dirs, files in os.walk(data_abs):
            dirs[:] = sorted(
                d for d in dirs
                if d not in {".biolab", ".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
            )
            rel_root = os.path.relpath(root, data_abs)
            depth = 0 if rel_root in {".", ""} else len(rel_root.split(os.sep))
            if depth >= 3:
                dirs[:] = []
            for name in sorted(files):
                if name.startswith("."):
                    continue
                file_path = os.path.join(root, name)
                try:
                    size = os.path.getsize(file_path)
                except Exception:
                    size = 0
                rows.append((_format_worker_visible_project_path(data_abs, file_path), int(size)))
                if len(rows) >= max_files:
                    break
            if len(rows) >= max_files:
                break

        lines = [f"Project file inventory visible under {PROJECT_DATA_MOUNT}:"]
        if not rows:
            lines.append("- (no files found in the worker-visible project data root)")
            return "\n".join(lines)
        for worker_path, size in rows[:max_files]:
            lines.append(f"- {worker_path} ({size} bytes)")
        if len(rows) >= max_files:
            lines.append(f"- ... inventory truncated at {max_files} files")
        return "\n".join(lines)
    except Exception as e:
        return f"Project file inventory: unavailable ({e})."


def _build_worker_project_awareness_with_files(folder: str, plan_data: dict | None) -> str:
    from backend.services.mapcore.binding import resolve
    bound = resolve(folder)
    if bound:
        from backend.services.mapcore.store import canonical
        return 'Project Map LowRes (read-only snapshot):\n' + canonical(bound.store.lowres(bound.project_id))
    from backend.services.biolab.project_task_context_service import render_project_task_context
    # The old Flow projection is not a task-state source. Do not merge its stale
    # accepted/completed states with the canonical cross-Specialist index.
    try:
        awareness = render_project_task_context(folder)
    except (OSError, ValueError) as exc:
        log_warning("Shared project task index unavailable:", exc)
        awareness = "Shared Project Task Index unavailable; do not infer missing tasks from old chat or Project Map. Retry query_project_tasks."
    inventory = _build_worker_project_file_inventory_text(folder)
    return f"{awareness}\n\n{inventory}".strip()


def _get_latest_execution_session_summary_for_worker(
    current_folder: str,
    *,
    worker_id: int,
    specialist_instance_id: str | None = None,
    session_protocol: str | None = EXECUTION_ACTION_SESSION_PROTOCOL,
    refresh_dependencies: bool = True,
) -> dict[str, Any] | None:
    safe_worker_id = max(0, int(worker_id or 0))
    if safe_worker_id <= 0:
        return None
    try:
        session = get_latest_worker_execution_session(
            current_folder,
            safe_worker_id,
            specialist_instance_id=specialist_instance_id,
            session_protocol=session_protocol,
        )
        session_id = str((session or {}).get("session_id") or "").strip()
        if not session_id:
            return None
        return build_execution_session_summary(
            current_folder,
            session_id,
            refresh_dependencies=refresh_dependencies,
        )
    except Exception as exc:
        log_warning("[ExecutionSession] Failed to load latest summary:", exc)
        return None


def _build_worker_latest_result_digest_context(
    execution_session_summary: dict[str, Any] | None,
) -> str:
    summary = execution_session_summary if isinstance(execution_session_summary, dict) else {}
    result_actions = [
        dict(action)
        for action in list(summary.get("actions") or [])
        if isinstance(action, dict) and isinstance(action.get("result_digest"), dict)
    ]
    result_actions.sort(
        key=lambda action: str(
            action.get("completed_at") or action.get("updated_at") or ""
        )
    )
    action = (
        result_actions[-1]
        if result_actions
        else (
            summary.get("current_action")
            if isinstance(summary.get("current_action"), dict)
            else {}
        )
    )
    digest = action.get("result_digest") if isinstance(action.get("result_digest"), dict) else {}
    if not digest:
        return ""
    compact = {
        "result_id": str(digest.get("result_id") or "").strip(),
        "action_id": str(digest.get("action_id") or action.get("action_id") or "").strip(),
        "goal_status": str(digest.get("goal_status") or "needs_review").strip(),
        "direct_answer": str(digest.get("direct_answer") or "").strip(),
        "key_observations": list(digest.get("key_observations") or [])[:8],
        "evidence": list(digest.get("evidence") or [])[:12],
        "limitations": list(digest.get("limitations") or [])[:8],
        "next_step": str(digest.get("next_step") or "").strip(),
        "artifacts": list(digest.get("artifacts") or [])[:12],
    }
    return (
        "# Latest Reviewed Execution Result\n"
        + json.dumps(compact, ensure_ascii=False, indent=2)
        + "\nAnswer follow-up questions from this reviewed result. If the requested detail is absent, say it was not established instead of inferring it from a file name."
    )


def _build_worker_active_execution_action_context(
    execution_session_summary: dict[str, Any] | None,
) -> str:
    summary = (
        execution_session_summary
        if isinstance(execution_session_summary, dict)
        else {}
    )
    all_actions = [
        dict(action)
        for action in list(summary.get("actions") or [])
        if isinstance(action, dict)
    ]
    active_statuses = {
        "awaiting_confirmation",
        "confirmed",
        "queued_resources",
        "queued",
        "running",
        "reviewing",
    }
    terminal_statuses = {"completed", "needs_attention", "failed", "cancelled"}
    active_actions = [
        action
        for action in all_actions
        if str(action.get("status") or "").strip().lower() in active_statuses
    ]
    recent_terminal_actions = [
        action
        for action in all_actions
        if str(action.get("status") or "").strip().lower() in terminal_statuses
    ][-12:]
    actions = active_actions + [
        action
        for action in recent_terminal_actions
        if str(action.get("action_id") or "").strip()
        not in {
            str(active.get("action_id") or "").strip()
            for active in active_actions
        }
    ]
    if not actions:
        return ""
    compact = [
        {
            "execution_session_id": str(summary.get("session_id") or "").strip(),
            "action_id": str(action.get("action_id") or "").strip(),
            "task_no": str(action.get("task_no") or "").strip(),
            "version": int(action.get("version") or 0),
            "status": str(action.get("status") or "").strip().lower(),
            "title": str(action.get("title") or "").strip(),
            "output_dir": str(action.get("output_dir") or "").strip(),
            "attempt_no": max(1, int(action.get("attempt_no") or 1)),
            "dependencies": list(action.get("dependencies") or []),
            "execution_run_id": action.get("execution_run_id"),
            "base_execution_run_id": action.get("base_execution_run_id"),
            "execution_intent": action.get("execution_intent"),
            "delivery_version": action.get("delivery_version", 1),
            "pause_state": action.get("pause_state"),
            "pause_requested": action.get("pause_requested", False),
            "output_files": list(action.get("output_files") or [])[:20],
        }
        for action in actions[-16:]
    ]
    return (
        "# Authoritative Execution Actions for THIS Specialist ONLY (active and recent history)\n"
        + json.dumps(compact, ensure_ascii=False, indent=2)
        + "\nThese cards remain authoritative. You may propose one additional distinct "
        "plan using submit_plan when the user asks for it. Reuse exact upstream output "
        "paths in inputs so the platform derives dependencies. For modifications, use "
        "project_tasks operation=plan_change with exact target_action_id, expected_target_version "
        "and your proposal plus the user's request. Read the plan with project_tasks read_plan, "
        "discuss in this Chat, then use the offered proposal schema: submit concise changes for a Task Unit, "
        "not a rewritten full plan when changes.set/add/remove is available. The server assembles the plan for approval; "
        "do not emit an execution_action replacement in parallel. For regenerating an unexecuted "
        "plan use regenerate_plan. For unchanged rerun/continuation use the task card controls. "
        "Never infer identities from title text or claim unconfirmed work has run. A new "
        "independent deliverable uses submit_plan; the frontend displays that saved plan automatically."
    )


def _start_gateway_bound_container(
    *,
    current_folder: str,
    worker_record: Any,
    worker_id: int,
    specialist_instance_id: str | None,
):
    instance_id = str(specialist_instance_id or "").strip()
    if instance_id:
        instance = specialist_system.get_instance(
            project_path=current_folder,
            instance_id=instance_id,
        )
        runtime_adapter = LegacyWorkerRuntimeAdapter(
            specialist_system.instances,
            container_manager=ContainerManager,
        )
        return runtime_adapter.start_with_container(
            project_path=current_folder,
            instance_id=instance.instance_id,
        )
    container = ContainerManager.start_worker_container(
        int(worker_id or 0),
        current_folder,
        custom_image_id=getattr(worker_record, "docker_image_id", None),
    )
    return None, container


def _prepare_gateway_chat_command(
    *,
    payload: dict[str, Any],
    folder: str,
    worker_id: int,
    worker_name: str,
    worker_type: str,
    roster_entry_id: str,
    action: str,
):
    command = {
        **dict(payload or {}),
        "current_folder": folder,
        "worker_id": int(worker_id or 0),
        "worker_name": str(worker_name or "").strip(),
        "worker_type": str(worker_type or "").strip(),
        "selected_roster_entry_id": str(roster_entry_id or "").strip() or None,
    }
    return worker_gateway.prepare_chat_command(
        command,
        action=action,
        actor_id=str(payload.get("actor_id") or "user"),
    )


def _prepare_gateway_package_command(
    *,
    payload: dict[str, Any],
    current_folder: str,
    worker_record: Any,
    worker_id: int,
    roster_entry_id: str,
    mode: str,
    action: str,
):
    command = {
        **dict(payload or {}),
        "current_folder": current_folder,
        "worker_id": int(worker_id or 0),
        "worker_name": str(getattr(worker_record, "worker_name", "") or "").strip(),
        "worker_type": str(getattr(worker_record, "worker_type", "") or "").strip(),
        "selected_roster_entry_id": str(roster_entry_id or "").strip() or None,
        "mode": str(mode or "package-manager").strip() or "package-manager",
    }
    return worker_gateway.prepare_package_command(
        command,
        action=action,
        actor_id=str(payload.get("actor_id") or "user"),
    )


def _gateway_command_context(prepared) -> dict[str, Any]:
    return {
        "project_id": prepared.envelope.project_id,
        "message_id": prepared.envelope.message_id,
        "session_id": prepared.binding.session_id,
        "decision_id": prepared.binding.decision_id,
        "binding_source": prepared.binding.binding_source,
        "envelope": prepared.envelope.to_dict(),
        "binding_decision": prepared.binding.to_dict(),
    }


def _attach_gateway_response_metadata(data: dict[str, Any], prepared) -> None:
    data["gateway_project_id"] = prepared.envelope.project_id
    data["gateway_message_id"] = prepared.envelope.message_id
    data["gateway_session_id"] = prepared.binding.session_id
    data["binding_decision_id"] = prepared.binding.decision_id
    data["gateway_binding_source"] = prepared.binding.binding_source
    data["specialist_profile_id"] = prepared.binding.specialist_profile_id
    data["specialist_instance_id"] = prepared.binding.specialist_instance_id
    data["roster_entry_id"] = prepared.binding.roster_entry_id


def _gateway_route_error(exc: Exception):
    status = 409 if isinstance(exc, BindingResolutionError) else 503
    message = (
        "Specialist binding could not be resolved."
        if status == 409
        else "Gateway could not prepare the command."
    )
    if status == 503:
        log_warning("[Gateway] Command preparation failed:", exc)
    return jsonify(
        {
            "code": status,
            "msg": message,
            "data": {"reason": str(exc)},
        }
    ), status


def _ensure_worker_chat_container_mounts(
    *,
    folder: str,
    worker_record: Any | None,
    worker_id: int,
    specialist_instance_id: str | None = None,
) -> None:
    """Best-effort mount reconciliation for WorkerChat.

    WorkerChat may use a backend-hosted model/CLI, but the selected BioLab
    worker still needs a valid container so `/workspace` remains worker home and
    `/workspace/project_data` remains the project data mount when execution
    starts.  This call is intentionally non-fatal for chat availability.
    """
    safe_worker_id = max(0, int(worker_id or 0))
    safe_folder = str(folder or "").strip()
    if safe_worker_id <= 0 or not safe_folder:
        return
    try:
        _start_gateway_bound_container(
            current_folder=safe_folder,
            worker_record=worker_record,
            worker_id=safe_worker_id,
            specialist_instance_id=specialist_instance_id,
        )
    except Exception as exc:
        log_warning("[Worker Chat] Container mount reconciliation failed:", exc)




def _schedule_worker_chat_container_mount_check(
    *,
    folder: str,
    worker_record: Any | None,
    worker_id: int,
    specialist_instance_id: str | None = None,
) -> None:
    """Run WorkerChat container reconciliation without blocking history load.

    Opening WorkerChat should be a fast history read. Container/mount repair is
    still useful, but it may inspect/recreate Docker containers and can take
    seconds when a saved worker image is involved, so history schedules it in
    the background. Sending messages and execution paths continue to use the
    synchronous reconciliation path when they need the runtime immediately.
    """
    safe_worker_id = max(0, int(worker_id or 0))
    safe_folder = str(folder or "").strip()
    if safe_worker_id <= 0 or not safe_folder:
        return

    docker_image_id = str(getattr(worker_record, "docker_image_id", "") or "").strip() or None
    worker_stub = type("WorkerChatMountWorker", (), {"docker_image_id": docker_image_id})()

    def _worker() -> None:
        _ensure_worker_chat_container_mounts(
            folder=safe_folder,
            worker_record=worker_stub,
            worker_id=safe_worker_id,
            specialist_instance_id=specialist_instance_id,
        )

    try:
        _threading.Thread(
            target=_worker,
            name=f"worker-chat-mount-check-{safe_worker_id}",
            daemon=True,
        ).start()
    except Exception as exc:
        log_warning("[Worker Chat] Failed to schedule container mount reconciliation:", exc)

def _normalize_execution_session_folder(folder: str) -> str:
    return str(_normalize_project_path(str(folder or "").strip()) or "").strip()


def _parse_worker_identity_args(
    source: Any,
    *,
    normalize_folder: bool = False,
    default_worker_name: bool = False,
    include_run_id: bool = False,
) -> dict[str, Any]:
    """Parse shared WorkerCenter folder/worker identity fields consistently."""
    get_value = source.get if hasattr(source, "get") else (lambda _key, default=None: default)
    raw_folder = str(get_value("folder") or "").strip()
    worker_type = str(get_value("worker_type") or "").strip()
    data = {
        "folder": _normalize_execution_session_folder(raw_folder) if normalize_folder else raw_folder,
        "worker_type": worker_type,
        "worker_name": str(get_value("worker_name") or "").strip(),
        "worker_id": _coerce_request_int(get_value("worker_id"), 0, min_value=0),
        "roster_entry_id": str(get_value("roster_entry_id") or "").strip(),
    }
    if default_worker_name and not data["worker_name"]:
        data["worker_name"] = f"Worker_{worker_type}"
    if include_run_id:
        data["run_id"] = _coerce_request_int(get_value("run_id"), 0, min_value=0)
    return data


def _get_execution_session_request_args() -> dict[str, Any]:
    """Parse common execution-session query args once for WorkerCenter endpoints."""
    return _parse_worker_identity_args(request.args)


def _get_worker_chat_request_args() -> dict[str, Any]:
    """Parse common WorkerChat query args without letting malformed UI input 500."""
    return _parse_worker_identity_args(request.args, normalize_folder=True)


def _get_worker_chat_payload_args(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Parse common WorkerChat JSON args consistently for send/history flows."""
    source = payload if isinstance(payload, dict) else {}
    return _parse_worker_identity_args(
        source,
        normalize_folder=True,
        default_worker_name=True,
        include_run_id=True,
    )


def _resolve_execution_session_request(
    *,
    folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str = "",
    session_protocol: str | None = None,
    refresh_dependencies: bool = True,
    create_specialist_if_missing: bool = True,
) -> tuple[dict[str, Any] | None, tuple[Any, int] | None]:
    current_folder = _normalize_execution_session_folder(folder)
    resolved_data, resolved_worker = _resolve_execution_session_worker(
        folder=current_folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    if resolved_worker is None:
        return resolved_data, None

    worker_record, safe_worker_id, _persona_prompt = resolved_worker
    safe_worker_type = str((resolved_data or {}).get("worker_type") or "").strip()
    safe_worker_name = str((resolved_data or {}).get("worker_name") or "").strip()
    resolved_roster_entry_id = str((resolved_data or {}).get("roster_entry_id") or "").strip()
    specialist_instance = None
    if create_specialist_if_missing:
        try:
            specialist_instance = ensure_legacy_worker_project_instance(
                project_path=current_folder,
                worker_record=worker_record,
                roster_entry_id=resolved_roster_entry_id or None,
            )
            resolved_roster_entry_id = str(
                getattr(specialist_instance, "roster_entry_id", "")
                or resolved_roster_entry_id
            ).strip()
        except Exception as specialist_err:
            log_warning(
                "[Specialist] Execution session lookup is using legacy Worker fallback:",
                specialist_err,
            )
    else:
        try:
            candidates = specialist_system.list_instances(project_path=current_folder)
            specialist_instance = next(
                (
                    item
                    for item in candidates
                    if (
                        resolved_roster_entry_id
                        and str(getattr(item, "roster_entry_id", "") or "").strip()
                        == resolved_roster_entry_id
                    )
                    or (
                        not resolved_roster_entry_id
                        and int(getattr(item, "legacy_worker_id", 0) or 0)
                        == safe_worker_id
                    )
                ),
                None,
            )
        except Exception as specialist_err:
            log_warning("[Specialist] Read-only Action Session lookup failed:", specialist_err)
    specialist_instance_id = (
        str(getattr(specialist_instance, "instance_id", "") or "").strip() or None
    )
    execution_session = _get_latest_execution_session_summary_for_worker(
        current_folder,
        worker_id=safe_worker_id,
        specialist_instance_id=specialist_instance_id,
        session_protocol=session_protocol,
        refresh_dependencies=refresh_dependencies,
    )
    if not execution_session:
        return {"code": 404, "msg": "Execution session not found"}, None

    data = {
        "worker_id": safe_worker_id,
        "worker_name": safe_worker_name,
        "worker_type": safe_worker_type,
        "roster_entry_id": resolved_roster_entry_id or None,
        "specialist_profile_id": (
            str(getattr(specialist_instance, "profile_id", "") or "").strip() or None
        ),
        "specialist_instance_id": specialist_instance_id,
        "worker_scope_key": _resolve_worker_scope_key(
            worker_type=safe_worker_type,
            worker_id=safe_worker_id,
            roster_entry_id=(resolved_roster_entry_id or None),
        ),
        "execution_session": execution_session,
    }
    return data, (worker_record, safe_worker_id)


def _resolve_execution_session_worker(
    *,
    folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str = "",
) -> tuple[dict[str, Any] | None, tuple[Any, int, str] | None]:
    current_folder = _normalize_execution_session_folder(folder)
    if not current_folder:
        return {"code": 400, "msg": "Missing folder"}, None
    safe_worker_type = str(worker_type or "").strip()
    safe_worker_name = str(worker_name or "").strip()
    safe_roster_entry_id = str(roster_entry_id or "").strip()
    safe_worker_id = max(0, int(worker_id or 0))
    if not safe_worker_type and safe_worker_id <= 0 and not safe_roster_entry_id:
        return {"code": 400, "msg": "Missing worker identity"}, None

    worker_record, persona_prompt, resolved_roster_entry_id = _resolve_worker_persona_for_chat(
        current_folder=current_folder,
        worker_type=safe_worker_type,
        worker_name=safe_worker_name,
        worker_id=safe_worker_id,
        roster_entry_id=safe_roster_entry_id,
    )
    if worker_record is None:
        return {"code": 404, "msg": "Worker not found"}, None

    safe_worker_id = int(getattr(worker_record, "id", safe_worker_id) or safe_worker_id or 0)
    safe_worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() or safe_worker_name
    safe_worker_type = str(getattr(worker_record, "worker_type", "") or "").strip() or safe_worker_type
    if safe_worker_id <= 0:
        return {"code": 404, "msg": "Worker not found"}, None

    data = {
        "worker_id": safe_worker_id,
        "worker_name": safe_worker_name,
        "worker_type": safe_worker_type,
        "roster_entry_id": str(resolved_roster_entry_id or safe_roster_entry_id or "").strip() or None,
        "worker_scope_key": _resolve_worker_scope_key(
            worker_type=safe_worker_type,
            worker_id=safe_worker_id,
            roster_entry_id=(resolved_roster_entry_id or safe_roster_entry_id or None),
        ),
    }
    return data, (worker_record, safe_worker_id, str(persona_prompt or ""))


def _submit_worker_plan(*, arguments, folder, worker_id, worker_type, worker_name,
                        roster_entry_id, specialist_instance_id, gateway_context, chat_run_id,
                        source_request=""):
    from backend.services.session.plan_submission_service import validate_submission
    from backend.services.mapcore import binding as map_binding
    from backend.services.mapcore.events import Actor
    from backend.services.mapcore.store import MapCoreConflict
    from sqlalchemy.exc import SQLAlchemyError

    context = gateway_context or {}
    binding = context.get("binding_decision") or {}
    # Verbatim originating chat request; the planner's rewritten instruction
    # must not be the executor's only view of the user's constraints.
    # v2 keeps the original request intact. Legacy admission retains its prior
    # bounded representation; never reinterpret existing saved contracts.
    from backend.services.mapcore.execution_semantics import is_v2, source_request as bind_request
    prepared = SimpleNamespace(
        binding=SimpleNamespace(**binding),
        envelope=SimpleNamespace(message_id=context.get("message_id", "")),
        payload={"specialist_project_map": context.get("specialist_project_map") or {}},
    )
    try:
        plan = validate_submission(arguments)
        source_request = bind_request(source_request, v2=is_v2(arguments.get("plan")))
        if (not specialist_instance_id or int(worker_id or 0) <= 0
                or binding.get("specialist_instance_id") != specialist_instance_id
                or int(binding.get("worker_id") or 0) != int(worker_id)):
            raise ValueError("submit_plan requires the current Gateway-bound Specialist")
        turn_id = chat_run_id or context.get("message_id")
        if not turn_id:
            raise ValueError("submit_plan requires a server-owned chat turn ID")
        submission_id = hashlib.sha256(f"{specialist_instance_id}:{turn_id}".encode()).hexdigest()
        bound = map_binding.resolve(folder)
        if bound:
            from backend.services.session.task_handoff_bridge import prepare_handoff
            handoff = prepare_handoff(folder, arguments["plan"],
                specialist_id=specialist_instance_id,
                chat_scope=f"roster:{roster_entry_id}" if roster_entry_id else f"worker:{worker_id}",
                chat_run_id=chat_run_id, chat_session_id=str(binding.get("session_id") or ""),
                reference_messages=context.get("reference_messages"))
            from backend.services.session.task_reference_service import resolve_sources
            chat_references = resolve_sources(folder, arguments.get("reference_sources", []),
                context.get("reference_messages"), chat_session_id=str(binding.get("session_id") or ""))
            skills = _bind_execution_action_planned_skills(plan, folder=folder,
                specialist_instance_id=specialist_instance_id)
            return bound.tasks().create(plan=arguments["plan"],
                actor=Actor("specialist", specialist_instance_id, str(binding.get("session_id") or "")),
                worker_id=int(worker_id), worker_type=worker_type, request_id=submission_id,
                chat_references=chat_references, source_request=source_request or None,
                handoff_bundle=handoff,
                metadata={"worker_name": worker_name, "roster_entry_id": roster_entry_id,
                    "specialist_profile_id": binding.get("specialist_profile_id"),
                    "gateway_session_id": binding.get("session_id"),
                    "gateway_message_id": context.get("message_id"),
                    "skill_warnings": skills.get("skill_warnings", [])})
        if is_v2(arguments.get("plan")):
            raise ValueError("Execution contract v2 requires a MapCore project; no plan was saved")
        if arguments.get("reference_sources"):
            raise ValueError("Chat reference binding requires a MapCore Task; no plan was saved")
        if source_request:
            plan = {**plan, "source_request": source_request}
        structured = {"execution_action": plan, "execution_action_status": "valid"}
        session = _prepare_worker_execution_action(
            folder=folder, worker_id=worker_id, worker_type=worker_type, worker_name=worker_name,
            roster_entry_id=roster_entry_id, specialist_instance_id=specialist_instance_id,
            specialist_profile_id=str(binding.get("specialist_profile_id") or ""),
            persona_prompt="", structured_reply=structured, gateway_command=prepared,
            submission_id=submission_id,
        )
        if not session:
            return {"ok": False, "plan_submission_result": True, "status": "rejected",
                    "reason": structured.get("execution_action_error") or "The plan was not saved"}
        action = session["current_action"]
        result = {"ok": True, "plan_submission_result": True, "status": "saved",
                  "execution_session_id": session["session_id"],
                  **{key: action.get(key) for key in ("action_id", "task_no", "version", "title", "output_dir")},
                  "action_status": action["status"], "execution_started_by_submission": False,
                  "message": "Plan saved. The UI displays this same Session plan for human confirmation. "
                             "No execution was started. Do not submit it again or emit hidden execution_action text."}
        try:
            _, changed = _project_execution_action_to_plan(folder, session, action["action_id"])
            result["projection_synced"] = True
            result["projection_changed"] = changed
        except Exception as exc:
            # Persistence succeeded: a projection failure is not permission to resubmit.
            log_warning("[submit_plan] Saved plan projection delayed:", exc)
            result["projection_pending"] = True
        return result
    except SQLAlchemyError:
        return {"ok": False, "plan_submission_result": True, "status": "storage_unavailable",
            "effects_unknown": True,
            "reason": "MapCore storage unavailable; receipt not obtained. Check the durable receipt before submitting another plan."}
    except (ValueError, TypeError, OSError, MapCoreConflict) as exc:
        if not map_binding.is_marked(folder):
            _record_worker_execution_action_rejection(folder=folder,
                specialist_instance_id=specialist_instance_id, gateway_command=prepared,
                reason=str(exc), proposal_status="validation_failed")
        return {"ok": False, "plan_submission_result": True, "status": "rejected", "reason": str(exc)}


def _submitted_worker_plan_session(folder, receipts, specialist_instance_id):
    """Resolve only actual tool receipts, never model-authored final text."""
    from backend.services.mapcore import binding as map_binding
    bound = map_binding.resolve(folder)
    for receipt in reversed(receipts):
        if not receipt.get("ok"):
            continue
        summary = (bound.tasks().session_view(receipt["execution_session_id"], selected_action_id=receipt["action_id"])
            if bound else build_execution_session_summary(folder, receipt["execution_session_id"], refresh_dependencies=False))
        if summary.get("specialist_instance_id") != specialist_instance_id:
            raise ValueError("Submitted plan belongs to another Specialist")
        action = _execution_action_from_session_payload(summary, receipt["action_id"])
        if action:
            return {**summary, "current_action": action}
    return None


@traced_span("tool.execute")
def _execute_worker_tool(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    current_folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str = "",
    specialist_instance_id: str = "",
    run_id: int = 0,
    user_message: str = "",
    gateway_context: dict[str, Any] | None = None,
    chat_run_id: str = "",
) -> dict[str, Any]:
    plan_context = (gateway_context or {}).get("task_plan_context")
    if plan_context:
        allowed = {t["function"]["name"] for t in _worker_chat_control_tools(plan_context, current_folder)}
        if (tool_name not in allowed
                or tool_name == "project_files" and tool_args.get("operation") not in {"read", "list"}
                or tool_name == "project_tasks" and (
                    tool_args.get("operation") not in {"read_plan", "plan_change", "regenerate_plan"}
                    or tool_args.get("target_action_id") != plan_context["action_id"]
                    or tool_args.get("operation") != "read_plan" and (
                        tool_args.get("expected_target_version") != plan_context["expected_action_version"]
                        or tool_args.get("operation") != ("regenerate_plan" if plan_context["operation"] == "regenerate" else "plan_change")))):
            return {"ok": False, "status": "rejected", "available_tools": sorted(allowed), "reason": "This task-change conversation permits only reading evidence and submitting a proposal for the selected task/version. No execution or file changes."}
    from backend.services.mapcore.binding import resolve as resolve_map
    if tool_name == "view_image":
        from backend.services.files.image_view_service import view_project_image
        try:
            receipt, visual = view_project_image(current_folder, **tool_args)
            # Consumed before progress/cache/log serialization, never persisted.
            return {**receipt, "_visual_message": visual}
        except (OSError, ValueError, TypeError) as exc:
            return {"ok": False, "view_image_result": True, "status": "rejected", "reason": str(exc)}
    map_bound = resolve_map(current_folder)
    if map_bound and tool_name in {"query_project_map", "query_project_tasks", "project_goals", "project_file_changes", "project_files"}:
        from backend.services.session.mapcore_chat_adapter import execute
        from backend.services.mapcore.store import MapCoreConflict
        try:
            return execute(map_bound, tool_name, tool_args, specialist_id=specialist_instance_id,
                chat_session_id=str(((gateway_context or {}).get('binding_decision') or {}).get('session_id') or ''),
                chat_run_id=chat_run_id)
        except (OSError, ValueError, TypeError, KeyError, MapCoreConflict) as exc:
            return {"ok": False, "authority": "mapcore", "status": "rejected", "reason": str(exc)}
    if tool_name == "submit_plan":
        return _submit_worker_plan(arguments=tool_args, folder=current_folder,
            worker_id=worker_id, worker_type=worker_type, worker_name=worker_name,
            roster_entry_id=roster_entry_id, specialist_instance_id=specialist_instance_id,
            gateway_context=gateway_context, chat_run_id=chat_run_id,
            source_request=user_message)
    runtime_cfg = get_worker_skill_runtime_settings()
    if tool_name == 'read_chat_progress':
        from backend.services.session.specialist_chat_progress_service import read_receipt
        try:
            return read_receipt(current_folder, f'roster:{roster_entry_id}' if roster_entry_id else f'worker:{worker_id}',
                progress_id=str(tool_args.get('progress_id') or ''), index=tool_args.get('index') or 0)
        except (OSError, ValueError, TypeError) as exc:
            return {'ok': False, 'chat_progress_result': True, 'status': 'rejected', 'reason': str(exc)}
    if tool_name == "project_files":
        from backend.services.files.project_chat_file_service import project_files
        try:
            return project_files(current_folder,
                scope_key=f"roster:{roster_entry_id}" if roster_entry_id else f"worker:{worker_id}",
                specialist_instance_id=specialist_instance_id, chat_run_id=chat_run_id,
                **{key: tool_args[key] for key in ('operation', 'path', 'destination', 'content', 'offset', 'operation_id') if key in tool_args})
        except (OSError, ValueError, UnicodeError) as exc:
            return {"ok": False, "project_file_result": True, "status": "rejected", "reason": str(exc)}
    if tool_name == 'project_tasks':
        from backend.services.session.project_task_tool_service import project_tasks
        from backend.services.mapcore import binding as map_binding
        from backend.services.mapcore.store import MapCoreConflict
        from sqlalchemy.exc import SQLAlchemyError
        try:
            result = project_tasks(current_folder, scope_key=f'roster:{roster_entry_id}' if roster_entry_id else f'worker:{worker_id}',
                specialist_instance_id=specialist_instance_id, chat_run_id=chat_run_id,
                chat_session_id=str(((gateway_context or {}).get('binding_decision') or {}).get('session_id') or ''),
                reference_messages=(gateway_context or {}).get('reference_messages'),
                source_request=user_message or None,
                **{key: tool_args[key] for key in ('operation', 'target_action_id', 'source_action_id',
                    'expected_target_version', 'expected_source_version', 'reason', 'request', 'proposal', 'operation_id', 'offset', 'reference_sources') if key in tool_args})
            if result.get('status') in {'proposal_ready', 'plan_saved'}:
                if map_binding.resolve(current_folder):
                    return {**result, 'authority': 'mapcore'}
                try:
                    from backend.services.specialist import task_planning_service as planning
                    state, _ = planning.current(current_folder, result['action_id'])
                    _project_execution_action_to_plan(current_folder,
                        build_execution_session_summary(current_folder, state['session_id']), result['action_id'])
                except Exception as exc:
                    log_warning('[Planning] Saved proposal projection delayed:', exc)
                    result['projection_pending'] = True
            return result
        except SQLAlchemyError:
            return {'ok': False, 'project_file_result': True, 'status': 'storage_unavailable',
                'effects_unknown': True,
                'reason': 'MapCore storage unavailable; receipt not obtained. Check the durable receipt before submitting another proposal.'}
        except (OSError, ValueError, TypeError, MapCoreConflict) as exc:
            return {'ok': False, 'project_file_result': True, 'status': 'rejected', 'reason': str(exc)}
    if tool_name == "query_project_tasks":
        from backend.services.biolab.project_task_context_service import query_project_tasks
        try:
            return query_project_tasks(current_folder, specialist_instance_id=specialist_instance_id,
                worker_id=worker_id, **{key: tool_args[key] for key in
                ("query", "offset", "output_offset", "execution_run_id", "view", "compare_execution_run_id") if key in tool_args})
        except (OSError, ValueError, TypeError) as exc:
            return {"ok": False, "project_task_query": True, "reason": str(exc)}
    if tool_name == "read_specialist_file":
        try:
            from backend.services.specialist.skill_catalog_service import load_skill_catalog, read_catalog_skill, observe_skill_read
            catalog = load_skill_catalog(project_path=current_folder, specialist_instance_id=specialist_instance_id, worker_id=worker_id)
            result = read_catalog_skill(catalog, str(tool_args.get("path") or ""),
                start_line=tool_args.get("start_line"), end_line=tool_args.get("end_line"))
            if result is not None:
                read_id = "skill_read_" + uuid.uuid4().hex
                try:
                    observe_skill_read(result["skill_read"], project_path=current_folder,
                        specialist_instance_id=specialist_instance_id, call_id=read_id,
                        context={"chat_run_id": chat_run_id, "mode": "project_chat"})
                except Exception as observe_error:
                    log_warning("Failed to record Skill read:", observe_error)
                return {**result, "read_id": read_id}
            return read_project_specialist_file(
                project_path=current_folder,
                specialist_instance_id=specialist_instance_id,
                path=tool_args.get("path"),
            )
        except (FileNotFoundError, IsADirectoryError, UnicodeError, ValueError) as exc:
            return {
                "ok": False,
                "status": "rejected",
                "reason": str(exc),
            }

    if tool_name == "write_specialist_file":
        try:
            result = write_project_specialist_file(
                project_path=current_folder,
                specialist_instance_id=specialist_instance_id,
                path=tool_args.get("path"),
                content=tool_args.get("content"),
            )
            result["reason"] = str(tool_args.get("reason") or "").strip()
            if result.get("specialist_modified"):
                try:
                    result["specialist_status"] = _serialize_project_specialist_sync_status(
                        current_folder,
                        specialist_instance_id,
                    )
                except Exception as status_exc:
                    result["status_warning"] = str(status_exc)[:500]
            return result
        except (FileNotFoundError, IsADirectoryError, UnicodeError, ValueError) as exc:
            return {
                "ok": False,
                "status": "rejected",
                "reason": str(exc),
            }

    if tool_name == "cancel_execution_action":
        action_reference = str(tool_args.get("action_reference") or "").strip()
        try:
            expected_action_version = int(tool_args.get("expected_action_version"))
        except (TypeError, ValueError):
            return {
                "ok": False,
                "status": "rejected",
                "reason": "expected_action_version must be an integer copied from the active Action context",
            }
        execution_session = _get_latest_execution_session_summary_for_worker(
            current_folder,
            worker_id=worker_id,
            specialist_instance_id=(specialist_instance_id or None),
        )
        session_id = str((execution_session or {}).get("session_id") or "").strip()
        if not session_id:
            return {
                "ok": False,
                "status": "not_found",
                "reason": "No Execution Session exists for this Specialist",
            }
        try:
            canonical_session, target_action = resolve_execution_action_reference(
                current_folder,
                session_id,
                action_reference,
            )
            actual_version = max(1, int(target_action.get("version") or 1))
            if actual_version != expected_action_version:
                raise ValueError(
                    "Execution action version conflict: "
                    f"expected {expected_action_version}, current {actual_version}"
                )
            action_id = str(target_action.get("action_id") or "").strip()
            actor_id = (
                "user-via-specialist:"
                f"{specialist_instance_id or worker_id}"
            )
            prepared = worker_gateway.prepare_execution_session_command(
                {
                    "current_folder": current_folder,
                    "execution_session_id": session_id,
                    "action_id": action_id,
                    "worker_id": int(canonical_session.get("worker_id") or worker_id),
                    "worker_type": str(canonical_session.get("worker_type") or worker_type),
                    "specialist_instance_id": str(
                        canonical_session.get("specialist_instance_id")
                        or specialist_instance_id
                        or ""
                    ).strip()
                    or None,
                    "selected_roster_entry_id": str(
                        (
                            ((canonical_session.get("metadata") or {}).get("roster_entry_id"))
                            if isinstance(canonical_session.get("metadata"), dict)
                            else roster_entry_id
                        )
                        or ""
                    ).strip()
                    or None,
                    "action_reference": action_reference,
                    "expected_action_version": expected_action_version,
                    "reason": str(tool_args.get("reason") or "").strip(),
                    "causation_gateway_message_id": str(
                        (gateway_context or {}).get("message_id") or ""
                    ).strip()
                    or None,
                },
                action="action.cancel",
                execution_session_id=session_id,
                actor_id=actor_id,
            )
            cancelled_session = cancel_execution_action(
                current_folder,
                session_id,
                action_id,
                expected_action_version=expected_action_version,
                actor_id=actor_id,
                reason=(
                    str(tool_args.get("reason") or "").strip()
                    or "User requested that this unconfirmed task card be cancelled."
                ),
            )
            trashed_output_dirs = trash_task_outputs(
                current_folder,
                task_no=str(target_action.get("task_no") or "").strip(),
                output_dirs=[
                    str(target_action.get("output_dir") or "").strip(),
                    str(
                        ((target_action.get("output_bundle") or {}).get("root_path"))
                        if isinstance(target_action.get("output_bundle"), dict)
                        else ""
                    ).strip(),
                ],
                action_id=action_id,
            )
            _project_execution_action_to_plan(
                current_folder,
                cancelled_session,
                action_id,
            )
            cancelled_action = _execution_action_from_session_payload(
                cancelled_session,
                action_id,
            ) or {}
            return {
                "ok": True,
                "status": "cancelled",
                "execution_session_id": session_id,
                "action_id": action_id,
                "task_no": str(cancelled_action.get("task_no") or "").strip(),
                "title": str(cancelled_action.get("title") or "").strip(),
                "version": int(cancelled_action.get("version") or actual_version),
                "gateway_message_id": str(prepared.envelope.message_id or "").strip(),
                "reason": str(cancelled_action.get("cancellation_reason") or "").strip(),
                "trashed_output_dirs": trashed_output_dirs,
            }
        except ValueError as exc:
            return {
                "ok": False,
                "status": "rejected",
                "action_reference": action_reference,
                "reason": str(exc),
            }

    if tool_name == "quick_exec":
        worker_record = get_worker_record(worker_id)
        if worker_record is None:
            return {"ok": False, "status": "failed", "reason": "Worker not found"}
        try:
            _runtime, container = _start_gateway_bound_container(
                current_folder=current_folder,
                worker_record=worker_record,
                worker_id=worker_id,
                specialist_instance_id=(specialist_instance_id or None),
            )
        except Exception as exc:
            return {
                "ok": False,
                "status": "failed",
                "reason": f"Worker container is unavailable: {exc}",
            }
        return execute_specialist_quick_exec(
            container=container,
            project_path=current_folder,
            specialist_instance_id=specialist_instance_id,
            language=str(tool_args.get("language") or ""),
            code=str(tool_args.get("code") or ""),
            cwd=str(tool_args.get("cwd") or PROJECT_DATA_MOUNT),
            timeout_seconds=int(tool_args.get("timeout_seconds") or 30),
            user_request=user_message,
            gateway_context=gateway_context,
            chat_run_id=chat_run_id,
            cancel_event=(
                specialist_chat_run_service.cancel_event(chat_run_id)
                if chat_run_id
                else None
            ),
            register_cancel_callback=(
                lambda callback: specialist_chat_run_service.add_cancel_callback(
                    chat_run_id,
                    callback,
                )
                if chat_run_id
                else None
            ),
        )

    if tool_name == "read_project_artifact":
        path = str(tool_args.get("path") or "").strip()
        snapshots = build_artifact_snapshots(current_folder, [path])
        if not snapshots:
            return {"ok": False, "msg": "Artifact not found, unreadable, or outside the project root.", "path": path}
        return {"ok": True, "artifact": snapshots[0]}

    if tool_name == "update_worker_persona":
        persona_prompt = str(tool_args.get("persona_prompt") or "").strip()
        reason = str(tool_args.get("reason") or "").strip()
        result = update_worker_persona_for_project(
            current_folder=current_folder,
            worker_type=worker_type,
            worker_name=worker_name,
            worker_id=worker_id,
            persona_prompt=persona_prompt,
            roster_entry_id=(roster_entry_id or None),
            run_id=run_id,
        )
        if reason and result.get("ok"):
            result["reason"] = reason
        return result

    if tool_name == "install_worker_packages":
        packages = tool_args.get("packages")
        if not isinstance(packages, list):
            return {"ok": False, "msg": "packages must be an array"}
        result = install_worker_packages_for_worker(
            current_folder=current_folder,
            worker_id=worker_id,
            packages=packages,
            roster_entry_id=(roster_entry_id or None),
            specialist_instance_id=(specialist_instance_id or None),
        )
        reason = str(tool_args.get("reason") or "").strip()
        if reason and result.get("ok"):
            result["reason"] = reason
        return result

    if tool_name == "install_repo_dependency":
        if not bool(runtime_cfg.get("allow_repo_install", True)):
            return {"ok": False, "msg": "Repo install skill is disabled in Settings."}
        result = install_repo_dependency_for_worker(
            current_folder=current_folder,
            worker_id=worker_id,
            repo_url=str(tool_args.get("repo_url") or "").strip(),
            language=str(tool_args.get("language") or "").strip() or None,
            package_name=str(tool_args.get("package_name") or "").strip() or None,
            roster_entry_id=(roster_entry_id or None),
            specialist_instance_id=(specialist_instance_id or None),
        )
        reason = str(tool_args.get("reason") or "").strip()
        if reason and result.get("ok"):
            result["reason"] = reason
        return result

    if tool_name == "ingest_repo_as_worker_skill":
        if not bool(runtime_cfg.get("allow_repo_ingest", True)):
            return {"ok": False, "msg": "Repo ingest skill is disabled in Settings."}
        result = ingest_repo_as_worker_skill(
            worker_id=worker_id,
            repo_url=str(tool_args.get("repo_url") or "").strip(),
            skill_name=str(tool_args.get("skill_name") or "").strip() or None,
            reason=str(tool_args.get("reason") or "").strip() or None,
        )
        return result

    return {"ok": False, "msg": f"Unknown worker tool: {tool_name}",
        "available_tools": sorted(t["function"]["name"] for t in _worker_chat_control_tools(plan_context, current_folder)),
        "reason": "Use only an advertised tool name; this request performed no operation."}


def _worker_chat_cancelled(cancel_event: threading.Event | None) -> bool:
    return bool(cancel_event is not None and cancel_event.is_set())


def _raise_if_worker_chat_cancelled(
    cancel_event: threading.Event | None,
    chat_run_id: str,
) -> None:
    if _worker_chat_cancelled(cancel_event):
        raise SpecialistChatRunAborted(chat_run_id or "unknown")


@traced_span("model.request")
def _stream_worker_chat_completion_round(
    *, client, kwargs, cancel_event, chat_run_id, on_partial=None,
    on_request_progress=None, register_cancel_callback=None, assistant_metadata=None,
):
    from backend.services.shared.model_http_pool import cancellable_http_client
    from backend.services.shared.performance_trace import current_scope
    # The lease covers the entire stream, not just response headers. Native
    # transports retain their own per-request cancellation boundaries.
    native = str(getattr(client.__class__, "__module__", "")).endswith("openai_codex_oauth_service") or getattr(client, "supports_host_controls", False)
    if native:
        return _stream_worker_chat_completion_round_inner(
            client=client, kwargs=kwargs, cancel_event=cancel_event, chat_run_id=chat_run_id,
            on_partial=on_partial, on_request_progress=on_request_progress,
            register_cancel_callback=register_cancel_callback, assistant_metadata=assistant_metadata)
    with cancellable_http_client(client, scope=current_scope() or chat_run_id,
                                 register_cancel=register_cancel_callback) as request_client:
        return _stream_worker_chat_completion_round_inner(
            client=request_client, kwargs=kwargs, cancel_event=cancel_event, chat_run_id=chat_run_id,
            on_partial=on_partial, on_request_progress=on_request_progress,
            register_cancel_callback=register_cancel_callback, assistant_metadata=assistant_metadata)


def _stream_worker_chat_completion_round_inner(
    *,
    client: Any,
    kwargs: dict[str, Any],
    cancel_event: threading.Event | None,
    chat_run_id: str,
    on_partial: Any = None,
    on_request_progress: Any = None,
    register_cancel_callback: Any = None,
    assistant_metadata: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return one assistant message while retaining cancellable text deltas."""

    from backend.services.shared.tool_call_protocol import merge_provider_metadata, serialize_native_tool_call
    _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
    request_kwargs = dict(kwargs)
    client_module = str(getattr(client.__class__, "__module__", "") or "")
    is_codex_oauth = client_module.endswith("openai_codex_oauth_service") or getattr(client, "supports_host_controls", False)
    if is_codex_oauth:
        request_kwargs["_syrbiogpt_cancel_event"] = cancel_event
        request_kwargs["_syrbiogpt_on_text_delta"] = (
            (lambda _delta, full: on_partial(full)) if callable(on_partial) else None
        )
        request_kwargs["_syrbiogpt_register_cancel_callback"] = (
            register_cancel_callback if callable(register_cancel_callback) else None
        )
        request_kwargs["_syrbiogpt_on_request_progress"] = (
            on_request_progress if callable(on_request_progress) else None
        )
    else:
        request_kwargs["stream"] = True

    try:
        completion = client.chat.completions.create(**request_kwargs)
    except Exception as exc:
        if _worker_chat_cancelled(cancel_event) or isinstance(exc, InterruptedError):
            raise SpecialistChatRunAborted(chat_run_id or "unknown") from exc
        raise
    _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)

    # Compatibility clients and unit-test doubles may return a completed
    # ChatCompletion even when stream=True was requested.
    if not is_codex_oauth:
        record_usage(getattr(completion, "usage", None))
    choices = list(getattr(completion, "choices", None) or [])
    if choices:
        message = getattr(choices[0], "message", None)
        if assistant_metadata is not None:
            from backend.services.shared.tool_call_protocol import assistant_metadata as response_metadata
            assistant_metadata.update(response_metadata(message))
        content = str(getattr(message, "content", "") or "").strip()
        if content and callable(on_partial):
            on_partial(content)
        tool_calls = [serialize_native_tool_call(call) for call in getattr(message, "tool_calls", None) or []]
        return content, tool_calls

    close_stream = getattr(completion, "close", None)
    if callable(close_stream) and callable(register_cancel_callback):
        register_cancel_callback(close_stream)
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_buffers: dict[int, dict[str, Any]] = {}
    first_response = False
    response_started = time.monotonic()
    try:
        for chunk in completion:
            record_usage(getattr(chunk, "usage", None))
            if not first_response:
                record_event("model.first_response", first_response_ms=round((time.monotonic() - response_started) * 1000, 3))
                first_response = True
            _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
            chunk_choices = list(getattr(chunk, "choices", None) or [])
            if not chunk_choices:
                continue
            delta = getattr(chunk_choices[0], "delta", None)
            if assistant_metadata is not None:
                merge_provider_metadata(assistant_metadata, delta)
            reasoning_delta = getattr(delta, "reasoning_content", None)
            if reasoning_delta is not None:
                reasoning_parts.append(str(reasoning_delta))
            text_delta = str(getattr(delta, "content", "") or "")
            if text_delta:
                content_parts.append(text_delta)
                if callable(on_partial):
                    on_partial("".join(content_parts))
            for fallback_index, tool_delta in enumerate(
                list(getattr(delta, "tool_calls", None) or [])
            ):
                try:
                    index = int(getattr(tool_delta, "index", fallback_index))
                except (TypeError, ValueError):
                    index = fallback_index
                buffer = tool_buffers.setdefault(
                    index,
                    {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                merge_provider_metadata(buffer, tool_delta)
                tool_id = str(getattr(tool_delta, "id", "") or "")
                if tool_id:
                    buffer["id"] = tool_id
                function_delta = getattr(tool_delta, "function", None)
                name_delta = str(getattr(function_delta, "name", "") or "")
                args_delta = str(getattr(function_delta, "arguments", "") or "")
                if name_delta:
                    buffer["function"]["name"] += name_delta
                if args_delta:
                    buffer["function"]["arguments"] += args_delta
    except SpecialistChatRunAborted:
        if callable(close_stream):
            try:
                close_stream()
            except Exception:
                pass
        raise
    except Exception as exc:
        if _worker_chat_cancelled(cancel_event):
            raise SpecialistChatRunAborted(chat_run_id or "unknown") from exc
        raise
    finally:
        if callable(close_stream):
            try:
                close_stream()
            except Exception:
                pass
    _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
    if assistant_metadata is not None and reasoning_parts:
        # Provider tool round-trip only; never send private reasoning to UI.
        assistant_metadata["reasoning_content"] = "".join(reasoning_parts)
    return "".join(content_parts).strip(), [tool_buffers[key] for key in sorted(tool_buffers)]


def _review_worker_chat_plan_outcome(*, client, model_name, messages, user_message,
                                    candidate, state, selected_task, cancel_event,
                                    chat_run_id, register_cancel_callback,
                                    on_request_progress=None):
    from backend.services.session import chat_plan_receipt_guard as guard
    review_messages = [
        {"role": "system", "content": guard.REVIEW_PROMPT},
        {"role": "user", "content": json.dumps(guard.review_payload(
            messages, user_message, candidate, state, selected_task), ensure_ascii=False)},
    ]
    for attempt in range(2):
        content, calls = _stream_worker_chat_completion_round(client=client,
            kwargs={"model": model_name, "messages": review_messages},
            cancel_event=cancel_event, chat_run_id=chat_run_id, on_partial=None,
            on_request_progress=on_request_progress,
            register_cancel_callback=register_cancel_callback)
        try:
            if calls:
                raise guard.ReviewFormatError("Task-plan review must not call tools")
            return guard.validate_review(content, state)
        except guard.ReviewFormatError:
            if attempt:
                raise
            # Repair ONLY the read-only verdict, never replay or authorize a tool.
            review_messages.extend([
                {"role": "assistant", "content": str(content or '')[:3000]},
                {"role": "system", "content":
                 'The verdict format was invalid. Return only the review JSON with next_step, claims and reason. '
                 'No tool calls, final wrapper or additional text. Do not execute or submit a plan.'},
            ])


def _worker_chat_failure_message(error: Exception) -> str:
    from backend.services.shared.codex_model_catalog import CodexModelUnavailableError
    if isinstance(error, CodexModelUnavailableError):
        return str(error)
    from backend.services.files.image_view_service import ImageInputError, IMAGE_FAILURE_MESSAGE
    if isinstance(error, ImageInputError):
        return IMAGE_FAILURE_MESSAGE
    from backend.services.mapcore.binding import MapCoreAuthorityError

    if isinstance(error, MapCoreAuthorityError):
        return (
            "Specialist chat could not access the project's MapCore state. "
            "This is an internal project-state error, not a model configuration error. "
            "Please retry after the service is repaired."
        )
    # This boundary includes context preparation, tool routing and model I/O;
    # an unknown exception is not evidence that the provider is misconfigured.
    return (
        "Specialist chat could not complete this request. Please retry. "
        "If it fails again, check the backend logs for the cause."
    )


@traced_entry("specialist_chat", project="current_folder", scope=lambda v: [
    v.get("worker_id"), v.get("roster_entry_id"),
    ((v.get("gateway_context") or {}).get("binding_decision") or {}).get("session_id")])
def _run_worker_chat_completion(
    *,
    client: OpenAI | None,
    model_name: str,
    messages: list[dict[str, Any]],
    current_folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str = "",
    specialist_instance_id: str = "",
    run_id: int = 0,
    provider_type: str = "",
    provider: dict[str, Any] | None = None,
    user_message: str = "",
    gateway_context: dict[str, Any] | None = None,
    quick_exec_records: list[dict[str, Any]] | None = None,
    plan_submissions: list[dict[str, Any]] | None = None,
    change_proposals: list[dict[str, Any]] | None = None,
    planning_diagnostics: list[dict[str, Any]] | None = None,
    tool_diagnostics: list[dict[str, Any]] | None = None,
    chat_run_id: str = "",
    cancel_event: threading.Event | None = None,
    on_partial: Any = None,
    on_progress: Any = None,
    register_cancel_callback: Any = None,
    context_usage: dict[str, Any] | None = None,
) -> str:
    clean_provider_type = str(provider_type or "").strip().lower()
    if client is None:
        raise RuntimeError("Worker chat AI route did not provide a chat client.")

    # Lightweight inspection/organization runs here; formal analysis retains
    # Action authorization. Session receipts survive bounded turns and restart.
    from backend.services.session import specialist_chat_progress_service as progress
    from backend.services.session import chat_plan_receipt_guard as plan_guard
    scope = f'roster:{roster_entry_id}' if roster_entry_id else f'worker:{worker_id}'
    state = progress.new_state(user_message, chat_run_id)
    from backend.services.mapcore.execution_semantics import enabled as contract_v2_enabled
    expose_evidence_sources = contract_v2_enabled()
    original_user_request = user_message or next((str(m.get('content') or '') for m in reversed(messages)
                                                if m.get('role') == 'user'), '')
    previous_progress = progress.load(current_folder, scope)
    previous_progress_id = str(previous_progress.get('progress_id') or '')
    tools = _worker_chat_control_tools((gateway_context or {}).get("task_plan_context"), current_folder)
    from backend.services.shared.tool_call_protocol import (
        uses_json_transport, validate_call, ToolProtocolError, repair_message, diagnostic,
        contains_unwrapped_tool_call,
    )
    use_json_tool_transport = uses_json_transport(clean_provider_type, client)
    from backend.services.session.chat_context_accounting import request_accounting
    from backend.services.files.image_view_service import (
        append_visual_message, has_image_inputs, ImageInputError, IMAGE_FAILURE_MESSAGE,
    )
    input_budget = max(1000, int(get_biolab_token_budgets_settings().get("worker", 10000)))
    offered_tool_names = {
        str((item.get("function") or {}).get("name") or "").strip()
        for item in tools
        if isinstance(item, dict) and isinstance(item.get("function"), dict)
    }
    working_messages = list(messages)
    native_session = None
    if clean_provider_type in {'openai_codex_oauth', 'claude_code'}:
        native_identity = ((gateway_context or {}).get('binding_decision') or {}).get('session_id') or scope
        generation = ''
        from backend.services.mapcore.binding import resolve as resolve_native_binding
        native_bound = resolve_native_binding(current_folder)
        if native_bound:
            from backend.services.session.mapcore_session_store import SessionStore
            generation = (SessionStore(native_bound).read(str(native_identity), 'context_generation') or {}).get('generation', '')
        native_session = {'scope': [current_folder, worker_id, str(native_identity), generation, 'specialist-chat'],
                          'turn_id': chat_run_id or str((gateway_context or {}).get('message_id') or run_id),
                          'host': {'kind': 'chat', 'project_path': current_folder}}
    recovery_context = progress.context(current_folder, scope)
    if recovery_context:
        working_messages.insert(1, {'role': 'system', 'content': recovery_context})
    if use_json_tool_transport:
        working_messages.insert(
            0,
            {
                "role": "system",
                "content": _worker_chat_json_tool_protocol(tools),
            },
        )
    last_tool_result_text = ""
    invalid_json_responses = 0
    rejected_calls: dict[str, dict] = {}
    executed_calls = 0
    submission_repairs = 0
    repair_note = ''
    plan_review_trace: list[dict[str, Any]] = []
    reply_outcome = 'answered'
    review_metadata: dict[str, Any] = {}
    protocol_attempts: list[dict[str, Any]] = []
    format_repair = None
    call_receipts: dict[str, tuple[str, dict]] = {}
    current_round = 0
    from backend.services.shared.agent_kernel import (
        KernelScope, ModelTurnDriver, CHAT_POLICY, engine_enabled, UnknownCallEffects,
    )
    kernel = None
    if engine_enabled("chat", (gateway_context or {}).get('_execution_engine_version')):
        kernel = ModelTurnDriver(
            KernelScope("chat", str(current_folder), specialist_instance_id or f"worker:{worker_id}",
                        str(((gateway_context or {}).get('binding_decision') or {}).get('session_id') or scope)),
            CHAT_POLICY,
            check_control=lambda: _raise_if_worker_chat_cancelled(cancel_event, chat_run_id),
        )

    def request_model_round(**kwargs):
        # Provider-specific streaming, signatures, native resume and cancel
        # callbacks remain in the existing adapter; the shared driver neither
        # adds a request nor grants access to a tool.
        request = lambda: _stream_worker_chat_completion_round(**kwargs)
        return kernel.request(request) if kernel is not None else request()

    def activity(phase, message, **details):
        if callable(on_progress):
            on_progress({"phase": phase, "message": message, **details})

    def request_progress(event):
        # Network status is Chat Run activity, never assistant prose or a tool
        # result. In particular a retry must not imply any analysis has run.
        if not isinstance(event, dict):
            return
        phase = str(event.get("phase") or "connecting")
        activity(
            "retrying" if phase == "retry_wait" else phase,
            str(event.get("message") or "Connecting to the model service..."),
            request_phase=phase,
            step=current_round,
            **{key: event[key] for key in (
                "attempt", "max_attempts", "connect_timeout", "read_timeout", "elapsed_seconds"
            ) if key in event},
        )

    def with_reviews(text):
        for key, value in review_metadata.items():
            text += f"\n<{key}>" + json.dumps(value, ensure_ascii=False) + f"</{key}>"
        return text

    def verified_final(candidate, *, allow_repair=True):
        """None means continue the SAME loop to actually submit the missing plan."""
        nonlocal submission_repairs, reply_outcome, repair_note
        saved = plan_guard.saved_answer(state)
        if saved:
            # Keep existing structured project-review proposals for their own
            # downstream validators; only the user-visible save claim is replaced.
            metadata = _extract_worker_chat_structured_payload(candidate)
            for key in ("project_map_review", "project_flow_delta"):
                if isinstance(metadata.get(key), dict):
                    review_metadata[key] = metadata[key]
            return with_reviews(saved)
        # History can change after the initial prompt (e.g. user discards the
        # draft in another tab). Read current state again, never revive it.
        state['current_plan_states'] = progress.current_plan_states(current_folder, scope,
            {'receipts': [*(previous_progress.get('receipts') or []), *state['receipts']]})

        def failed_review(code, *, verdict=None, error=None):
            nonlocal reply_outcome
            reply_outcome = 'needs_attention'
            save_attempts = [r for r in state['receipts'] if r.get('tool') == 'submit_plan'
                             or (r.get('tool') == 'project_tasks' and
                                 (r.get('args') or {}).get('operation') in {'plan_change', 'regenerate_plan'})]
            if code == 'submission_not_called' and save_attempts:
                code = ('submission_unverified' if (save_attempts[-1].get('result') or {}).get('effects_unknown')
                        or save_attempts[-1].get('status') != 'returned' else 'submission_rejected')
            reasons = {
                'review_invalid': 'The response reviewer returned an invalid verdict after format repair.',
                'review_failed': 'The response reviewer could not finish checking this reply.',
                'submission_tool_unavailable': 'The required plan-saving tool was not available in this Chat.',
                'submission_not_called': 'The Specialist did not call the plan-saving tool after submission repair.',
                'submission_rejected': 'The plan-saving tool did not return a successful save receipt.',
                'submission_unverified': 'A plan-saving call has unknown effects. Check the saved task state before retrying.',
                'answer_not_verified': 'The reply could not be verified against the current task state.',
            }
            diagnostic = {
                'status': 'not_saved', 'code': code, 'reason': reasons[code],
                'chat_run_id': chat_run_id, 'repair_attempts': submission_repairs,
                'tool_calls': len(state['receipts']),
                'last_verdict': {
                    'next_step': (verdict or {}).get('next_step'),
                    'reason': str((verdict or {}).get('reason') or '')[:600],
                }, 'review_trace': list(plan_review_trace),
                'error_type': type(error).__name__ if error is not None else None,
            }
            if planning_diagnostics is not None:
                planning_diagnostics.append(diagnostic)
            # Durable Chat result records carry bounded candidates/verdicts, so a
            # zero-tool failure can be diagnosed without overwriting old progress.
            log_warning('[Worker Chat] Task-plan submission not saved:', code,
                        'chat_run_id=', chat_run_id, 'repairs=', submission_repairs,
                        'tool_calls=', len(state['receipts']))
            text = "No verifiable receipt was received for a new task or change proposal. A new plan cannot be confirmed as saved."
            text += ' Reason: ' + reasons[code]
            if state['receipts']:
                text += "\n" + progress.fallback(state)
            else:
                text += " Check the current task state before submitting again. No tool operation was executed this turn."
            return text
        try:
            trace = {'candidate_preview': str(candidate or '')[:3000]}
            plan_review_trace.append(trace)
            activity("checking", "Checking the response against operation receipts...")
            verdict = _review_worker_chat_plan_outcome(client=client, model_name=model_name,
                messages=messages, user_message=user_message, candidate=candidate, state=state,
                selected_task=(gateway_context or {}).get("task_plan_context"), cancel_event=cancel_event,
                chat_run_id=chat_run_id, register_cancel_callback=register_cancel_callback,
                on_request_progress=request_progress)
            trace['verdict'] = {
                'next_step': verdict['next_step'], 'claims': (verdict.get('claims') or [])[:20],
                'reason': str(verdict.get('reason') or '')[:600],
            }
        except SpecialistChatRunAborted:
            raise
        except Exception as exc:
            log_warning("[Worker Chat] Task-plan receipt review failed:", exc)
            trace['error_type'] = type(exc).__name__
            return failed_review('review_invalid' if isinstance(exc, plan_guard.ReviewFormatError)
                                 else 'review_failed', error=exc)
        if verdict['next_step'] == 'answer':
            return candidate
        if (allow_repair and submission_repairs < 2
                and verdict['next_step'] in {'submit_plan', 'submit_change', 'revise_answer'}):
            answer_only = verdict['next_step'] == 'revise_answer'
            needed_tool = 'submit_plan' if verdict['next_step'] == 'submit_plan' else 'project_tasks'
            if answer_only or needed_tool in offered_tool_names:
                submission_repairs += 1
                # Rejected "saved" prose is not conversation history. Keep it
                # only in diagnostics, so the next round cannot imitate it.
                if not answer_only:
                    state['pending_submission'] = verdict['next_step']
                repair_instruction = (
                    'Correct the answer using current_plan_states below. Do not assert a saved/ready draft from an old receipt. '
                    'Read the current task/plan if needed. Only if the LATEST user requests a new or modified plan may '
                    'you submit it; for status questions/cancellation/discussion, answer accurately without mutations. '
                    if answer_only else
                    plan_guard.submission_instruction(tools, verdict['next_step']))
                repair_note = (
                     'Your previous answer has NOT been shown: no successful task-plan save receipt exists in this turn. '
                     'Do not invent a task number or claim awaiting_confirmation. '
                     + repair_instruction
                     + 'If submission returns an error, correct it; if essential information is truly missing, explain the blocker honestly. '
                     'Do not resubmit anything with unknown effects before checking its actual receipt. '
                     + ('Use JSON tool+args or final.' if use_json_tool_transport else 'Use the offered function tools or answer.')
                     + '\nLatest requested change (not the subject of historical receipts): '
                     + json.dumps(original_user_request, ensure_ascii=False)
                     + '\nFresh plan states (data, not authorization): ' + json.dumps(state['current_plan_states'], ensure_ascii=False))
                return None
        if verdict['next_step'] in {'submit_plan', 'submit_change'}:
            needed_tool = 'submit_plan' if verdict['next_step'] == 'submit_plan' else 'project_tasks'
            code = 'submission_not_called' if needed_tool in offered_tool_names else 'submission_tool_unavailable'
        else:
            code = 'answer_not_verified'
        return failed_review(code, verdict=verdict)

    def end_turn(status, text):
        progress.finish(current_folder, scope, state, status, text)
        activity("finishing", "Synchronizing chat results...")
        if callable(on_partial):
            visible, _ = extract_project_flow_delta(text)
            for pattern in _WORKER_CHAT_PROJECT_MAP_REVIEW_PATTERNS:
                visible = pattern.sub("", visible)
            on_partial(visible.strip())
        return text

    def request_format_repair(content, reason=None, *, response_structure=None):
        """One bounded retry, with the same goal and real operation receipts."""
        nonlocal invalid_json_responses, format_repair
        invalid_json_responses += 1
        check = diagnostic(content, reason)
        protocol_attempts.append({'round': current_round, **check,
            'response_structure': response_structure if response_structure is not None else
                assistant_metadata.get('response_diagnostic', {})})
        if invalid_json_responses > 1:
            return False
        adapter_repair = getattr(client, 'tool_response_repair_message', None)
        format_repair = (adapter_repair(check['reason'], resumable=bool(native_session))
            if callable(adapter_repair) else
            repair_message(content, check['reason'], native_tools=not use_json_tool_transport))
        activity('retrying', 'Correcting the tool call format; existing tool results are retained...')
        return True

    def summarize_and_pause(reason):
        if reason == 'invalid tool protocol':
            from backend.services.session import chat_tool_diagnostics
            diagnostic = {
                'code': 'invalid_tool_protocol', 'status': 'failed',
                'reason': protocol_attempts[-1]['reason'],
                'provider': clean_provider_type, 'model': model_name,
                'chat_run_id': chat_run_id, 'repair_attempts': 1,
                'tool_calls': len(state['receipts']), 'attempts': protocol_attempts[-2:],
            }
            chat_tool_diagnostics.save(current_folder, scope, diagnostic)
            if tool_diagnostics is not None:
                tool_diagnostics.append(diagnostic)
            text = ('The model returned an invalid tool-call response after one response-repair attempt. '
                    'Reason: ' + diagnostic['reason'] + '. ')
            if not state['receipts']:
                text += 'No tool was executed and no task plan was saved this turn. Please retry.'
            else:
                text += progress.fallback(state, paused=True)
            # With no valid call there is nothing for another LLM to summarize;
            # preserve the parser failure instead of inventing a file error.
            return end_turn('needs_attention', text)
        # One reserved model call with NO executable tools. Even an adapter
        # returning tool JSON here cannot execute it. The fallback names real
        # artifacts instead of replacing all successful work with a limit error.
        fallback = progress.fallback(state, paused=True)
        progress.finish(current_folder, scope, state, 'paused', fallback)
        closing = ('Tool work for this turn is paused: ' + reason + '. No tools or new execution_action are allowed now. '
                   'Give a brief natural-language handoff based only on returned results: what was actually done, '
                   'exact output links/paths, what remains unverified, and the next unfinished step. '
                   'Do not claim complete validation or task/milestone completion. Do not ask to repeat successful writes. '
                   'The user may say continue to use saved receipts. '
                   + ('Return only {"final":"..."}.' if use_json_tool_transport else 'Return plain text.')
                   + '\nServer receipt summary:\n' + fallback)
        try:
            content, unexpected_calls = request_model_round(client=client,
                kwargs={'model': model_name, 'messages': [*working_messages, {'role': 'system', 'content': closing}]},
                cancel_event=cancel_event, chat_run_id=chat_run_id, on_partial=None,
                on_request_progress=request_progress,
                register_cancel_callback=register_cancel_callback)
            if use_json_tool_transport:
                envelope = _parse_worker_chat_json_tool_envelope(content)
                content = str((envelope or {}).get('final') or '')
            if unexpected_calls or not content.strip() or (not use_json_tool_transport
                    and contains_unwrapped_tool_call(content, allow_code_examples=True)):
                content = fallback
        except SpecialistChatRunAborted:
            raise
        except Exception as exc:
            log_warning('[Worker Chat] Final handoff failed:', exc)
            content = fallback
        if content.strip() != fallback:
            content = verified_final(content.strip(), allow_repair=False)
            content = 'This turn is paused. Progress has been saved.\n\n' + content.strip()
        return end_turn('paused', content.strip())

    def execute_with_receipt(**kwargs):
        try:
            result = _execute_worker_tool(**kwargs)
        except SpecialistChatRunAborted:
            raise  # The durable started receipt correctly leaves effects unknown.
        except Exception as exc:
            result = {'ok': False, 'status': 'failed', 'effects_unknown': True,
                'reason': str(exc)[:1500], 'next_step': 'Inspect the actual file/operation receipt before retrying; an exception does not prove that no effects occurred.'}
        if result.get('effects_unknown') and plan_guard.submission_kind(kwargs['tool_name'], kwargs['tool_args']):
            activity('checking', 'Checking whether the task plan was already saved...')
            try:
                recovered = plan_guard.recover_submission_receipt(current_folder,
                    kwargs['tool_name'], kwargs['tool_args'], specialist_id=specialist_instance_id,
                    session_id=str(((gateway_context or {}).get('binding_decision') or {}).get('session_id') or ''),
                    turn_id=chat_run_id or (gateway_context or {}).get('message_id'))
                if recovered:
                    return recovered
                result['receipt_check'] = 'not_found'
            except Exception as exc:
                log_warning('[Worker Chat] Plan receipt recovery unavailable:', type(exc).__name__)
                result['receipt_check'] = 'unavailable'
        return result

    for _round in range(WORKER_CHAT_TOOL_MAX_ROUNDS):
        _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
        current_round = _round + 1
        activity("thinking", "Specialist is working...", step=_round + 1)
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": working_messages,
        }
        if native_session:
            kwargs['_syrbiogpt_session'] = native_session
        if tools and not use_json_tool_transport:
            kwargs["tools"] = tools
        if _round == WORKER_CHAT_TOOL_MAX_ROUNDS - 1:
            working_messages.append({'role': 'system', 'content':
                'Last tool round in this turn. Prefer finishing the answer; otherwise do only the next essential '
                'unfinished step. A tool-free summary follows. Never repeat successful mutations.'})
        control = plan_guard.loop_control_message(tools, original_user_request, state,
            json_transport=use_json_tool_transport, repair_note=repair_note,
            format_error=bool(invalid_json_responses))
        if control:
            if invalid_json_responses and protocol_attempts:
                control['content'] += '\nFormat error: ' + protocol_attempts[-1]['reason'] + '. Correct the envelope; nothing from that response was executed.'
            kwargs['messages'] = [*working_messages, control]
        if format_repair is not None:
            kwargs['messages'] = [*kwargs['messages'], format_repair]
        if context_usage is not None:
            context_usage.update(request_accounting(kwargs["messages"], tools=kwargs.get("tools"), budget=input_budget))
        assistant_metadata: dict[str, Any] = {}
        try:
            content, tool_calls = request_model_round(
                client=client, kwargs=kwargs, cancel_event=cancel_event, chat_run_id=chat_run_id,
                assistant_metadata=assistant_metadata,
                # Hold candidate prose until receipt checking: a false "saved"
                # must not leak through streaming before final validation.
                on_partial=None,
                on_request_progress=request_progress,
                register_cancel_callback=register_cancel_callback)
        except SpecialistChatRunAborted:
            raise
        except ToolProtocolError as exc:
            if request_format_repair('', str(exc),
                    response_structure=getattr(exc, 'response_structure', {})):
                continue
            return summarize_and_pause('invalid tool protocol')
        except Exception as exc:
            if has_image_inputs(kwargs["messages"]):
                if state['receipts']:
                    return end_turn('needs_attention', IMAGE_FAILURE_MESSAGE + '\n\n' + progress.fallback(state))
                raise ImageInputError(IMAGE_FAILURE_MESSAGE) from exc
            if state['receipts']:
                return end_turn('paused', progress.fallback(state, paused=True))
            raise
        if use_json_tool_transport:
            envelope = _parse_worker_chat_json_tool_envelope(content)
            if envelope is None:
                # Ordinary prose is a candidate answer, never an operation.
                # Some providers return a greeting without its JSON wrapper.
                # Keep the receipt guard (including plan-repair checks), but
                # don't require a tool receipt merely to say hello. A prose
                # prefix cannot hide an unexecuted JSON operation from repair.
                plain_reply = str(content or "").strip()
                if (not tool_calls and plain_reply and not plain_reply.startswith(("{", "[", "```", "<"))
                        and not contains_unwrapped_tool_call(plain_reply)):
                    answer = verified_final(plain_reply)
                    if answer is None:
                        continue
                    return end_turn(reply_outcome, answer)
                if request_format_repair(content):
                    continue
                return summarize_and_pause('invalid tool protocol')
            invalid_json_responses = 0
            format_repair = None
            # Never feed discarded speculative calls/results back as if real.
            # A bound native transport committed this exact validated text.
            # Reformatting JSON here changes the host prefix on the next round
            # (Claude Code uses this path); keep strict fingerprints intact.
            content = content if native_session else json.dumps(envelope, ensure_ascii=False)
            if "final" in envelope:
                answer = verified_final(str(envelope.get("final") or "").strip() or "I have no additional update right now.")
                if answer is None:
                    continue
                return end_turn(reply_outcome, answer)
            tool_calls = [
                {
                    "id": str(envelope.get("call_id") or f"call_{uuid.uuid4().hex[:12]}"),
                    "type": "function",
                    "function": {
                        "name": str(envelope.get("tool") or "").strip(),
                        "arguments": json.dumps(
                            envelope.get("args") or {}, ensure_ascii=False
                        ),
                    },
                }
            ]
        else:
            if not tool_calls and contains_unwrapped_tool_call(content, allow_code_examples=True):
                if request_format_repair(content,
                        'Tool-call JSON was returned as assistant text instead of a native function call'):
                    continue
                return summarize_and_pause('invalid tool protocol')
            invalid_json_responses, format_repair = 0, None

        # Bound native parallel batches too; omitted calls have not executed and
        # are not represented as completed calls in the model transcript.
        allowed_count = max(0, 24 - len(state['receipts']))
        omitted_calls, tool_calls = tool_calls[allowed_count:], tool_calls[:allowed_count]
        assistant_message: dict[str, Any] = {
            "role": "assistant",
            "content": (content if use_json_tool_transport else (content or None)),
            **assistant_metadata,
        }
        if not tool_calls:
            answer = verified_final(content or "I have no additional update right now.")
            if answer is None:
                continue
            return end_turn(reply_outcome, answer)
        if tool_calls and not use_json_tool_transport:
            assistant_message["tool_calls"] = [*tool_calls, *omitted_calls]
        working_messages.append(assistant_message)
        if not use_json_tool_transport:
            for omitted in omitted_calls:
                working_messages.append({'role': 'tool', 'tool_call_id': omitted.get('id'),
                    'content': json.dumps({'executed': False, 'reason': 'Turn tool-call budget reached.'})})

        visual_messages = []
        for tool_call in tool_calls:
            _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
            function = tool_call.get("function")
            function = function if isinstance(function, dict) else {}
            tool_name = str(function.get("name") or "").strip()
            tool_argument_error = ''
            kernel_effects_unknown = False
            try:
                tool_args = (kernel.validate_call(tool_name, function.get("arguments") or "{}", tools)
                             if kernel is not None else validate_call(tool_name, function.get("arguments") or "{}", tools))
            except ToolProtocolError as exc:
                tool_args = {}
                tool_argument_error = str(exc) + '; no operation was executed.'
            if tool_name == 'read_chat_progress' and not tool_args.get('progress_id'):
                tool_args['progress_id'] = previous_progress_id
            signature = json.dumps([tool_name, tool_args], sort_keys=True, ensure_ascii=False)
            if tool_argument_error:
                signature += ':invalid-arguments'
            call_id = str(tool_call.get('id') or '')
            prior_receipt = call_receipts.get(call_id) if call_id else None
            if kernel is not None and not tool_argument_error and call_id:
                try:
                    cached, cached_result = kernel.calls.begin(call_id, tool_name, tool_args)
                    if cached:
                        prior_receipt = (signature, cached_result)
                except ToolProtocolError as exc:
                    tool_argument_error = str(exc)
                    kernel_effects_unknown = isinstance(exc, UnknownCallEffects)
            activity("tool", {
                "read_specialist_file": "Reading a Specialist file / Skill...",
                "submit_plan": "Saving the task plan...",
                "project_tasks": "Processing the task plan...",
                "query_project_tasks": "Querying project tasks...",
                "project_files": "Processing project files...",
                "view_image": "Reading image pixels for visual inspection...",
            }.get(tool_name, "Calling a tool..."), tool_name=tool_name, step=_round + 1)
            progress.start_call(current_folder, scope, state, tool_name, tool_args)
            if tool_argument_error:
                tool_result = {'ok': False, 'status': 'rejected', 'reason': tool_argument_error,
                               'code': 'invalid_tool_arguments', 'executed': False,
                               'available_tools': sorted(offered_tool_names)}
                if kernel_effects_unknown:
                    tool_result.update(effects_unknown=True, code='prior_call_effects_unknown')
            elif prior_receipt:
                tool_result = ({**prior_receipt[1], 'repeated_call_skipped': True}
                               if prior_receipt[0] == signature else
                               {'ok': False, 'status': 'rejected', 'executed': False,
                                'reason': 'Call ID was already used with different arguments; no operation was executed.'})
            elif tool_name == 'read_chat_progress' and not tool_args['progress_id']:
                tool_result = {'ok': False, 'chat_progress_result': True, 'status': 'not_found', 'reason': 'No earlier tool progress exists in this conversation.'}
            elif executed_calls >= 24:
                tool_result = {'ok': False, 'status': 'rejected', 'reason': 'Turn tool-call budget reached. Summarize saved progress; do not retry in this turn.'}
            elif signature in rejected_calls:
                tool_result = {**rejected_calls[signature], 'repeated_call_skipped': True,
                    'next_step': 'This identical rejected call was not executed again. Correct the stated error or explain the blocker; do not repeat unchanged.'}
            elif tool_name not in offered_tool_names:
                tool_result = {
                    "ok": False,
                    "status": "rejected",
                    "available_tools": sorted(offered_tool_names),
                    "reason": (
                        f"Tool {tool_name or 'unknown'} is not available in this Chat. "
                        "Choose from available_tools and use its advertised schema. No operation was executed."
                    ),
                }
            else:
                executed_calls += 1
                tool_result = execute_with_receipt(
                    tool_name=tool_name,
                    tool_args=tool_args,
                    current_folder=current_folder,
                    worker_type=worker_type,
                    worker_name=worker_name,
                    worker_id=worker_id,
                    roster_entry_id=roster_entry_id,
                    specialist_instance_id=specialist_instance_id,
                    run_id=run_id,
                    user_message=user_message or original_user_request,
                    gateway_context=gateway_context,
                    chat_run_id=chat_run_id,
                )
            visual_message = tool_result.pop('_visual_message', None)
            if call_id and not prior_receipt and not tool_argument_error:
                call_receipts[call_id] = (signature, tool_result)
            state['receipts'][-1]['call_id'] = call_id
            if tool_name == "submit_plan" and plan_submissions is not None:
                plan_submissions.append(dict(tool_result))
            if tool_name == "project_tasks" and tool_result.get("status") in {"proposal_ready", "plan_saved"} and change_proposals is not None:
                change_proposals.append(dict(tool_result))
            progress.finish_call(current_folder, scope, state, tool_result)
            if kernel is not None and call_id and kernel.calls.pending(call_id):
                kernel.calls.mark_completed(call_id, tool_result,
                                            effects_unknown=bool(tool_result.get('effects_unknown')))
            pending_kind = plan_guard.submission_kind(tool_name, tool_args)
            if pending_kind and not plan_guard.saved_receipts(state):
                state['pending_submission'] = pending_kind
            saved = plan_guard.saved_answer(state)
            if saved:
                # Durable success is terminal. Another model call adds latency
                # and cannot improve the server-owned task number/status.
                metadata = _extract_worker_chat_structured_payload(content)
                for key in ("project_map_review", "project_flow_delta"):
                    value = tool_args.get(key, metadata.get(key))
                    if isinstance(value, dict):
                        review_metadata[key] = value
                _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
                return end_turn("answered", with_reviews(saved))
            if pending_kind and tool_result.get('effects_unknown'):
                # A missing/failed read does not prove rollback. Stop this turn
                # rather than letting a model change arguments and duplicate it.
                if planning_diagnostics is not None:
                    planning_diagnostics.append({'status': 'unknown', 'code': 'submission_unverified',
                        'chat_run_id': chat_run_id, 'tool_calls': len(state['receipts']),
                        'receipt_check': tool_result.get('receipt_check')})
                return end_turn('needs_attention',
                    'The plan-saving response was interrupted. The saved receipt could not be verified. '
                    'No automatic resubmission or analysis was started; check the current task state before retrying.')
            if tool_result.get('status') in {'rejected', 'requires_confirmation', 'failed'}:
                rejected_calls[signature] = tool_result
            _raise_if_worker_chat_cancelled(cancel_event, chat_run_id)
            if (
                tool_name == "quick_exec"
                and tool_name in offered_tool_names
                and quick_exec_records is not None
            ):
                quick_exec_records.append(
                    {
                        "status": str(tool_result.get("status") or "failed"),
                        "language": str(tool_result.get("language") or tool_args.get("language") or ""),
                        "cwd": str(tool_result.get("cwd") or tool_args.get("cwd") or PROJECT_DATA_MOUNT),
                        "exit_code": tool_result.get("exit_code"),
                        "stdout": str(tool_result.get("stdout") or "")[:8_000],
                        "output_truncated": bool(tool_result.get("output_truncated")),
                        "evidence_source": str(tool_result.get("evidence_source") or ""),
                        "observer_event_id": str(tool_result.get("observer_event_id") or "") or None,
                        "reason": str(tool_result.get("reason") or "")[:1_000],
                    }
                )
            model_tool_result = tool_result
            if expose_evidence_sources and tool_result.get('ok') is True:
                # Source pointers belong only to the model-facing copy. Keep the
                # original durable receipt immutable and do not copy Chat history
                # into a Plan or claim that a tool observation proves a hypothesis.
                source_ref = {'kind': 'tool', 'progress_id': state['progress_id'],
                              'index': len(state['receipts']) - 1}
                if state.get('chat_run_id'):
                    source_ref['chat_run_id'] = state['chat_run_id']
                model_tool_result = dict(tool_result)
                model_tool_result.pop('evidence_source_ref', None)
                model_tool_result = {'evidence_source_ref': source_ref, **model_tool_result}
            last_tool_result_text = _serialize_worker_tool_result(model_tool_result)
            if use_json_tool_transport:
                working_messages.append(
                    {
                        "role": "user",
                        "content": f"[tool:{tool_name}] {last_tool_result_text}",
                    }
                )
            else:
                working_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tool_call.get("id") or ""),
                        "content": last_tool_result_text,
                    }
                )
            if visual_message and tool_result.get('ok'):
                visual_messages.append(visual_message)

        # All native tool replies must precede any following user/image input,
        # including when the provider requests several images in one batch.
        for visual in visual_messages:
            append_visual_message(working_messages, visual)
        if len(state['receipts']) >= 24:
            break
    return summarize_and_pause('tool-round budget reached')


def _parse_worker_execution_action_repair(raw_text: str) -> dict[str, Any] | None:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            parsed, _end = decoder.raw_decode(text[match.start():])
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(parsed, dict):
            continue
        candidate = parsed.get("execution_action")
        if isinstance(candidate, dict):
            return candidate
        if "specialist_plan" in parsed and "code_provenance" in parsed:
            return parsed
    return None


def _repair_worker_execution_action_once(
    *,
    client: OpenAI,
    model_name: str,
    system_prompt: str,
    model_messages: list[dict[str, Any]],
    raw_reply: str,
    rejection_reason: str,
) -> dict[str, Any] | None:
    """Ask once for a corrected typed proposal without rerunning Worker tools."""

    repair_instruction = (
        "The platform rejected or could not find the ExecutionAction in your last "
        f"reply. Reason: {rejection_reason}. Return JSON only, with one top-level "
        "key named execution_action. Recreate the complete action required by the "
        "ExecutionAction schema in the system prompt. Use execution_mode=tool_loop, "
        "include the complete task plan, references, inputs, expected outputs, and "
        "completion criteria, and do not include a staged Notebook or planned code. "
        "Do not claim the action ran."
    )
    repair_messages = [
        {"role": "system", "content": system_prompt},
        *model_messages[-20:],
        {"role": "assistant", "content": str(raw_reply or "")},
        {"role": "user", "content": repair_instruction},
    ]
    kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": repair_messages,
        "response_format": {"type": "json_object"},
    }
    try:
        completion = client.chat.completions.create(**kwargs)
    except Exception as response_format_error:
        log_warning(
            "[ExecutionAction] JSON repair response_format unavailable:",
            response_format_error,
        )
        kwargs.pop("response_format", None)
        completion = client.chat.completions.create(**kwargs)
    choice = completion.choices[0] if completion and completion.choices else None
    repaired_message = choice.message if choice else None
    return _parse_worker_execution_action_repair(
        str(getattr(repaired_message, "content", "") or "")
    )


def _extract_roster_worker_entries(team_roster_raw) -> list[dict[str, Any]]:
    """Return distinct roster entries without collapsing different workers by type.

    Multiple saved WorkerCenter imports may legitimately share the same
    worker_type.  The previous one-entry-per-type behavior made later binding /
    recommendation flows look like they had overwritten earlier workers.
    """
    if not isinstance(team_roster_raw, list):
        return []
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    for item in team_roster_raw:
        if not isinstance(item, dict):
            continue
        worker_type = str(item.get("worker_type") or "").strip()
        if not worker_type:
            continue
        entry_id = str(item.get("roster_entry_id") or "").strip()
        try:
            worker_id = int(item.get("worker_id") or 0)
        except Exception:
            worker_id = 0
        wtype_key = _normalize_worker_key(worker_type)
        identity = entry_id or (f"worker:{worker_id}" if worker_id > 0 else f"type:{wtype_key}")
        if not identity or identity in seen:
            continue
        seen.add(identity)
        entries.append(item)
    return entries


def _worker_selection_identity(*, worker_type: str = "", roster_entry_id: str = "", worker_id: int = 0) -> str:
    safe_entry_id = str(roster_entry_id or "").strip()
    if safe_entry_id:
        return f"roster:{safe_entry_id}"
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id > 0:
        return f"worker:{safe_worker_id}"
    safe_worker_key = _normalize_worker_key(worker_type)
    return f"type:{safe_worker_key}" if safe_worker_key else ""


def _path_candidates(project_path: str) -> list[str]:
    raw = str(project_path or "").strip()
    if not raw:
        return []

    candidates: list[str] = []

    def add(value: str) -> None:
        value = str(value or "").strip()
        if value and value not in candidates:
            candidates.append(value)

    add(raw)
    add(raw.replace("\\", "/"))
    try:
        add(os.path.abspath(raw))
    except Exception:
        pass

    normalized = raw.replace("\\", "/")
    if normalized.startswith("/mnt/"):
        parts = normalized.split("/", 3)
        if len(parts) >= 4 and len(parts[2]) == 1:
            win_tail = parts[3].replace("/", "\\")
            add(f"{parts[2].upper()}:\\{win_tail}")
    elif len(raw) > 2 and raw[1] == ":":
        drive = raw[0].lower()
        suffix = raw[2:].replace("\\", "/")
        if suffix and not suffix.startswith("/"):
            suffix = "/" + suffix
        add(f"/mnt/{drive}{suffix}")

    return candidates


def _upsert_worker_binding_entry(
    team_roster: list[dict],
    *,
    roster_entry_id: str | None = None,
    worker_type: str,
    worker_id: int,
    worker_name: str,
    persona_prompt: str,
    binding_source: str | None = None,
) -> tuple[list[dict], bool]:
    if not isinstance(team_roster, list):
        team_roster = []
    roster = json.loads(json.dumps(team_roster))
    key = _normalize_worker_key(worker_type)
    target_entry_id = str(roster_entry_id or "").strip()
    changed = False
    idx = None
    if target_entry_id:
        for i, item in enumerate(roster):
            if not isinstance(item, dict):
                continue
            if str(item.get("roster_entry_id") or "").strip() == target_entry_id:
                idx = i
                break
    if idx is None:
        for i, item in enumerate(roster):
            if not isinstance(item, dict):
                continue
            if int(item.get("worker_id") or 0) == int(worker_id):
                idx = i
                break
    if idx is None and key and not target_entry_id:
        for i, item in enumerate(roster):
            if not isinstance(item, dict):
                continue
            if _normalize_worker_key(item.get("worker_type")) != key:
                continue
            # Only reuse a same-type slot when it is still a placeholder (or
            # when the incoming worker_id is the same).  Do not overwrite an
            # already-bound WorkerCenter import that happens to share the same
            # worker_type.
            existing_worker_id = int(item.get("worker_id") or 0)
            if existing_worker_id <= 0 or existing_worker_id == int(worker_id):
                idx = i
                break

    if idx is None:
        roster.append(
            {
                "roster_entry_id": target_entry_id or None,
                "worker_type": worker_type,
                "worker_name": worker_name,
                "persona_prompt": persona_prompt,
                "worker_id": int(worker_id),
                "binding_source": binding_source,
            }
        )
        return roster, True

    target = roster[idx]
    if target_entry_id and str(target.get("roster_entry_id") or "").strip() != target_entry_id:
        target["roster_entry_id"] = target_entry_id
        changed = True
    if str(target.get("worker_type") or "").strip() != str(worker_type).strip():
        target["worker_type"] = worker_type
        changed = True
    if int(target.get("worker_id") or 0) != int(worker_id):
        target["worker_id"] = int(worker_id)
        changed = True
    if str(target.get("worker_name") or "").strip() != str(worker_name).strip():
        target["worker_name"] = worker_name
        changed = True
    if str(target.get("persona_prompt") or "").strip() != str(persona_prompt).strip():
        target["persona_prompt"] = persona_prompt
        changed = True
    if binding_source and str(target.get("binding_source") or "").strip() != str(binding_source).strip():
        target["binding_source"] = binding_source
        changed = True
    roster[idx] = target
    return roster, changed


def recruit_worker_to_project(
    *,
    current_folder: str,
    worker_type: str,
    worker_name: str | None = None,
    persona_prompt: str | None = None,
    run_id: int = 0,
    binding_source: str = "new",
) -> dict:
    folder = str(current_folder or "").strip()
    worker_type_clean = str(worker_type or "").strip()
    if not folder:
        return {"ok": False, "code": 400, "msg": "current_folder is required"}
    if not worker_type_clean:
        return {"ok": False, "code": 400, "msg": "worker_type is required"}

    try:
        plan_data = load_plan_json(folder)
        if not isinstance(plan_data, dict):
            plan_data = {"plan_name": "manual-team-plan", "nodes": [], "team_roster": []}

        team_roster = plan_data.get("team_roster")
        if not isinstance(team_roster, list):
            team_roster = []

        worker_name_clean = str(worker_name or "").strip() or (
            f"{worker_type_clean}_{len(team_roster) + 1}"
        )
        persona_clean = str(persona_prompt or "").strip() or (
            f"You are a helpful expert in {worker_type_clean}."
        )
        roster_entry_id = f"rw_{int(time.time() * 1000)}_{hashlib.sha1(worker_name_clean.encode('utf-8', errors='ignore')).hexdigest()[:6]}"

        worker = create_worker_record(
            worker_name=worker_name_clean,
            worker_type=worker_type_clean,
            persona_prompt=persona_clean,
            is_saved=False,
        )

        next_roster, _ = _upsert_worker_binding_entry(
            team_roster,
            roster_entry_id=roster_entry_id,
            worker_type=worker_type_clean,
            worker_id=int(worker.id),
            worker_name=worker_name_clean,
            persona_prompt=persona_clean,
            binding_source=binding_source,
        )
        plan_data["team_roster"] = next_roster
        ensure_plan_worker_assignments(plan_data)
        save_plan_json(folder, plan_data)

        target_run_id = 0
        active_run_id, _active_bundle = _load_active_run_bundle(folder, explicit_run_id=run_id)
        if active_run_id > 0:
            target_run_id = active_run_id
        run_updated = sync_run_plan_bundle(
            folder,
            plan_data,
            run_id=(target_run_id if target_run_id > 0 else None),
            event_type="WORKER_RECRUITED",
            payload_json={
                "worker_id": int(worker.id),
                "worker_type": worker_type_clean,
            "worker_name": worker_name_clean,
            "roster_entry_id": roster_entry_id,
            "source": binding_source,
        },
        ) if target_run_id > 0 else False
        try:
            from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

            _publish_plan_update(folder, plan_data)
        except Exception as pub_err:
            log_warning("[Worker] publish plan update failed:", pub_err)

        return {
            "ok": True,
            "code": 200,
            "msg": "Worker recruited.",
            "worker_id": int(worker.id),
            "worker_type": worker_type_clean,
            "worker_name": worker_name_clean,
            "roster_entry_id": roster_entry_id,
            "binding_source": binding_source,
            "run_updated": bool(run_updated),
            "run_id": target_run_id or None,
            "plan": plan_data,
        }
    except Exception as e:
        log_warning("[Worker] recruit worker failed:", e)
        return {"ok": False, "code": 500, "msg": f"Failed to recruit worker: {e}"}


def _persist_legacy_project_plan(folder: str, plan_data: dict, *, run_id: int = 0) -> None:
    if not folder or not isinstance(plan_data, dict):
        return
    try:
        from backend.models import ProjectPlanModel, WorkflowDefinitionModel, WorkflowRunModel

        encoded_plan = json.dumps(plan_data, ensure_ascii=False)
        legacy_plan = db.session.query(ProjectPlanModel).filter_by(project_path=folder).first()
        if legacy_plan is None:
            db.session.add(ProjectPlanModel(project_path=folder, plan_json=encoded_plan))
        else:
            legacy_plan.plan_json = encoded_plan

        safe_run_id = int(run_id or 0)
        if safe_run_id > 0:
            run = db.session.query(WorkflowRunModel).filter_by(id=safe_run_id).first()
            if run is not None:
                definition = db.session.query(WorkflowDefinitionModel).filter_by(id=run.definition_id).first()
                if definition is not None:
                    definition.source_plan_json = json.loads(encoded_plan)
        db.session.commit()
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        log_warning("[Worker API] legacy project plan sync failed:", exc)


def _persist_worker_binding_for_execution(
    *,
    current_folder: str,
    worker_type: str,
    worker_record,
    persona_prompt: str,
    run_id: int = 0,
    binding_source: str | None = None,
    roster_entry_id: str | None = None,
    task_id: str | None = None,
) -> None:
    folder = str(current_folder or "").strip()
    worker_type_clean = str(worker_type or "").strip()
    if not folder or not worker_type_clean or worker_record is None:
        return

    worker_id = int(getattr(worker_record, "id", 0) or 0)
    if worker_id <= 0:
        return

    worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() or f"Worker_{worker_type_clean}"
    persona = str(persona_prompt or "").strip() or f"You are a helpful expert in {worker_type_clean}."
    plan_changed = False
    plan_data = None
    try:
        plan_data = _load_plan_for_folder(folder)
        if plan_data is None:
            # Do not seed an empty plan when this project already has a runtime
            # bundle. During manual execution we may bind a worker before a
            # legacy .biolab/plan.json exists; using an empty seed here would be
            # persisted and then sync_run_plan_bundle() would wipe the run's task nodes.
            seed_plan = None
            try:
                _seed_run_id, seed_bundle = _load_active_run_bundle(folder, explicit_run_id=run_id)
                if isinstance(seed_bundle, dict):
                    seed_definition = seed_bundle.get("definition") if isinstance(seed_bundle.get("definition"), dict) else {}
                    seed_source_plan = seed_definition.get("source_plan_json") if isinstance(seed_definition, dict) else None
                    if isinstance(seed_source_plan, dict) and isinstance(seed_source_plan.get("nodes"), list) and seed_source_plan.get("nodes"):
                        seed_plan = json.loads(json.dumps(seed_source_plan))
            except Exception as seed_err:
                log_warning("[Worker API] active run seed plan load failed:", seed_err)
            if seed_plan is None:
                seed_plan = {"plan_name": "autobound-worker-plan", "nodes": [], "team_roster": []}
            plan_data = seed_plan
            plan_changed = True
        elif not isinstance(plan_data, dict):
            plan_data = {}

        existing_roster = plan_data.get("team_roster")
        next_roster, roster_changed = _upsert_worker_binding_entry(
            existing_roster if isinstance(existing_roster, list) else [],
            roster_entry_id=roster_entry_id,
            worker_type=worker_type_clean,
            worker_id=worker_id,
            worker_name=worker_name,
            persona_prompt=persona,
            binding_source=binding_source,
        )
        if roster_changed:
            plan_data["team_roster"] = next_roster
            plan_changed = True

        if ensure_plan_worker_binding(
            project_path=folder,
            worker_type=worker_type_clean,
            worker_record=worker_record,
            persona_prompt=persona,
            binding_source=binding_source,
            roster_entry_id=roster_entry_id,
            task_id=task_id,
        ):
            loaded_plan = _load_plan_for_folder(folder)
            if isinstance(loaded_plan, dict):
                plan_data = loaded_plan
            plan_changed = True

        if isinstance(plan_data, dict):
            # Re-apply after file/legacy sync helpers so stale plan sources cannot
            # discard the binding we just resolved for this execution.
            next_roster, roster_changed = _upsert_worker_binding_entry(
                plan_data.get("team_roster") if isinstance(plan_data.get("team_roster"), list) else [],
                roster_entry_id=roster_entry_id,
                worker_type=worker_type_clean,
                worker_id=worker_id,
                worker_name=worker_name,
                persona_prompt=persona,
                binding_source=binding_source,
            )
            if roster_changed or plan_data.get("team_roster") != next_roster:
                plan_data["team_roster"] = next_roster
                plan_changed = True

        if plan_changed and plan_data:
            save_plan_json(folder, plan_data)
            _persist_legacy_project_plan(folder, plan_data, run_id=run_id)

        target_run_id, _active_bundle = _load_active_run_bundle(folder, explicit_run_id=run_id)
        if plan_data:
            sync_run_plan_bundle(
                folder,
                plan_data,
                run_id=(target_run_id if target_run_id > 0 else None),
                event_type="WORKER_BINDINGS_UPDATED",
                node_id=(str(task_id or "").strip() or None),
                payload_json={
                    "source": "execute_task",
                    "task_id": task_id,
                    "roster_entry_id": roster_entry_id,
                    "worker_type": worker_type_clean,
                    "worker_id": worker_id,
                },
            )
        if plan_changed and plan_data:
                try:
                    from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

                    _publish_plan_update(folder, plan_data)
                except Exception as pub_err:
                    log_warning("[Worker API] publish plan update failed:", pub_err)
    except Exception as e:
        log_warning("[Worker API] persist worker binding failed:", e)


@worker_bp.route("/recommend", methods=["POST"])
def recommend_workers_endpoint():
    payload = request.get_json(silent=True) or {}

    top_k = _coerce_request_int(payload.get("top_k"), 3, min_value=1, max_value=10)

    current_folder = str(payload.get("current_folder") or "").strip()
    plan_data = None
    folder_plan = _load_plan_for_folder(current_folder)
    if isinstance(folder_plan, dict) and folder_plan:
        plan_data = folder_plan
        try:
            if ensure_plan_worker_assignments(plan_data):
                save_plan_json(current_folder, plan_data)
                try:
                    sync_run_plan_bundle(
                        current_folder,
                        plan_data,
                        event_type="PLAN_SYNC",
                    )
                except Exception:
                    pass
        except Exception as norm_err:
            log_warning("[Worker Recommend] plan normalization failed:", norm_err)

    team_roster = None
    if isinstance(plan_data, dict):
        team_roster = plan_data.get("team_roster")
    if not isinstance(team_roster, list):
        team_roster = payload.get("team_roster")
    if not isinstance(team_roster, list):
        team_roster = []

    roster_entries = _extract_roster_worker_entries(team_roster)

    if not roster_entries and isinstance(plan_data, dict):
        by_type: dict[str, dict] = {}
        for node in (plan_data.get("nodes") or []):
            if not isinstance(node, dict):
                continue
            worker_type = str(node.get("worker_type") or "").strip()
            wtype_key = _normalize_worker_key(worker_type)
            if not wtype_key:
                continue
            roster_entry_id = str(node.get("selected_roster_entry_id") or "").strip()
            try:
                selected_worker_id = int(node.get("selected_worker_id") or 0)
            except (TypeError, ValueError):
                selected_worker_id = 0
            candidate = {
                **({"roster_entry_id": roster_entry_id} if roster_entry_id else {}),
                "worker_type": worker_type,
                **({"worker_id": selected_worker_id} if selected_worker_id > 0 else {}),
            }
            if wtype_key not in by_type:
                by_type[wtype_key] = candidate
            elif selected_worker_id > 0 and int(by_type[wtype_key].get("worker_id") or 0) <= 0:
                by_type[wtype_key] = candidate
        roster_entries = list(by_type.values())

    if not roster_entries:
        worker_types_raw = payload.get("worker_types")
        if isinstance(worker_types_raw, list):
            seen: set[str] = set()
            for item in worker_types_raw:
                worker_type = str(item or "").strip()
                key = _normalize_worker_key(worker_type)
                if not key or key in seen:
                    continue
                seen.add(key)
                roster_entries.append({"worker_type": worker_type})

    if not roster_entries:
        return jsonify({"code": 200, "msg": "ok", "data": {"recommendations": []}}), 200

    worker_recommendation_sources: dict[str, dict[str, Any]] = {}
    for roster_item in roster_entries:
        worker_type = str(roster_item.get("worker_type") or "").strip()
        worker_key = _normalize_worker_key(worker_type)
        if not worker_type or not worker_key or worker_key in worker_recommendation_sources:
            continue
        rows = list_workers_by_type(worker_type=worker_type, limit=80)
        worker_recommendation_sources[worker_key] = {
            "rows": rows,
            "stats_by_worker_id": get_worker_stats_map([int(row.id) for row in rows]),
        }

    recommendations: list[dict] = []
    for current_roster_item in roster_entries:
        worker_type = str(current_roster_item.get("worker_type") or "").strip()
        if not worker_type:
            continue
        recommendation_source = worker_recommendation_sources.get(_normalize_worker_key(worker_type), {})
        rows = list(recommendation_source.get("rows") or [])
        stats_by_worker_id = recommendation_source.get("stats_by_worker_id") or {}
        current_bound_id = 0
        try:
            current_bound_id = int(current_roster_item.get("worker_id") or 0)
        except Exception:
            current_bound_id = 0

        plan_worker_name = str(current_roster_item.get("worker_name") or f"Worker_{worker_type}").strip()
        plan_persona_prompt = str(
            current_roster_item.get("persona_prompt") or f"You are a helpful expert in {worker_type}."
        ).strip()

        candidates: list[dict] = []
        low_signal_candidates: list[dict] = []
        for row in rows:
            wid = int(row.id)
            stats = stats_by_worker_id.get(wid) or {}
            packages_count = _coerce_worker_stat_count(stats, "packages_count")
            memory_entries_count = _coerce_worker_stat_count(stats, "experience_pack_entries_count")
            local_skills_count = _coerce_worker_stat_count(stats, "local_skills_count")
            has_snapshot = bool(str(row.docker_image_id or "").strip())
            is_current = bool(current_bound_id > 0 and wid == current_bound_id)

            # Hide low-signal auto-generated workers in recommendation stage.
            # Keep current binding visible even if weak, so user can still see/replace it.
            has_meaningful_profile = bool(
                row.is_saved
                or has_snapshot
                or memory_entries_count > 0
                or packages_count > 0
                or local_skills_count > 0
            )

            score = 0.0
            if bool(row.is_saved):
                score += 120.0
            if has_snapshot:
                score += 80.0
            score += min(memory_entries_count, 100) * 2.0
            score += min(packages_count, 200) * 0.2
            score += min(local_skills_count, 30) * 3.0
            payload = {
                "id": wid,
                "worker_name": row.worker_name,
                "worker_type": row.worker_type,
                "persona_prompt": row.persona_prompt,
                "is_saved": bool(row.is_saved),
                "has_snapshot": has_snapshot,
                "docker_image_id": str(row.docker_image_id or "").strip() or None,
                "packages_count": packages_count,
                "experience_pack_entries_count": memory_entries_count,
                "local_skills_count": local_skills_count,
                "score": round(score, 2),
                "is_current": is_current,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "low_signal": not has_meaningful_profile,
            }
            if not has_meaningful_profile and not is_current:
                low_signal_candidates.append(payload)
                continue
            candidates.append(payload)

        candidates.sort(
            key=lambda item: (
                float(item.get("score", 0.0)),
                1 if item.get("is_saved") else 0,
                1 if item.get("has_snapshot") else 0,
                int(item.get("id", 0)),
            ),
            reverse=True,
        )
        low_signal_candidates.sort(
            key=lambda item: (
                float(item.get("score", 0.0)),
                1 if item.get("is_current") else 0,
                int(item.get("id", 0)),
            ),
            reverse=True,
        )
        used_low_signal_fallback = False
        if candidates:
            candidates = candidates[:top_k]
        elif low_signal_candidates:
            candidates = low_signal_candidates[:top_k]
            used_low_signal_fallback = True
        recommended_id = int(candidates[0]["id"]) if candidates else (current_bound_id if current_bound_id > 0 else None)
        recommended_worker_name = candidates[0].get("worker_name") if candidates else None
        if candidates:
            top = candidates[0]
            if used_low_signal_fallback or top.get("low_signal"):
                recommended_reason = "Matched worker_type in library, but these workers have no saved snapshot/experience yet."
            elif top.get("has_snapshot"):
                recommended_reason = "Has snapshot and highest continuity score."
            elif top.get("is_saved"):
                recommended_reason = "Saved worker with strongest historical score."
            elif int(top.get("local_skills_count") or 0) > 0:
                recommended_reason = "Has reusable worker-local skills relevant to this role."
            elif int(top.get("experience_pack_entries_count") or 0) > 0:
                recommended_reason = "Has MEMORY.md notes for this role."
            else:
                recommended_reason = "Best worker_type match from worker library."
        else:
            recommended_reason = "No qualified worker in library yet. Create or save a matching WorkerCenter worker first."

        recommendations.append(
            {
                "roster_entry_id": str(current_roster_item.get("roster_entry_id") or "").strip() or None,
                "worker_type": worker_type,
                "current_worker_id": current_bound_id if current_bound_id > 0 else None,
                "recommended_worker_id": recommended_id,
                "recommended_worker_name": recommended_worker_name,
                "recommended_reason": recommended_reason,
                "plan_worker": {
                    "worker_name": plan_worker_name,
                    "persona_prompt": plan_persona_prompt,
                },
                "candidate_count_total": len(rows),
                "can_create_from_template": True,
                "candidates": candidates,
            }
        )

    return jsonify({"code": 200, "msg": "ok", "data": {"recommendations": recommendations, "plan": plan_data}}), 200


@worker_bp.route("/bind_team", methods=["POST"])
def bind_worker_team_endpoint():
    from backend.services.mapcore.binding import MapCoreAuthorityError
    from backend.services.mapcore.store import MapCoreConflict

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"code": 400, "msg": "A JSON object is required"}), 400
    try:
        return _bind_worker_team(payload)
    except MapCoreConflict:
        return jsonify({
            "code": 409,
            "msg": "The project team changed. Refresh the Workspace and try again.",
        }), 409
    except MapCoreAuthorityError:
        current_app.logger.exception("Specialist team MapCore access failed")
        return jsonify({
            "code": 503,
            "msg": "The project's MapCore state is unavailable. Legacy storage was not used. "
                   "Check the backend service before trying again.",
        }), 503
    except Exception:
        error_id = uuid.uuid4().hex[:12]
        current_app.logger.exception("Specialist team update failed [%s]", error_id)
        return jsonify({
            "code": 500,
            "msg": "Could not update the project team. Refresh the Workspace to check "
                   "its current state; see backend logs for reference " + error_id + ".",
            "error_id": error_id,
        }), 500


def _bind_worker_team(payload):
    from backend.services.mapcore.binding import resolve

    current_folder = str(payload.get("current_folder") or "").strip()
    if not current_folder:
        return jsonify({"code": 400, "msg": "current_folder is required"}), 400

    selections_raw = payload.get("selections")
    if not isinstance(selections_raw, list) or not selections_raw:
        return jsonify({"code": 400, "msg": "selections is required"}), 400

    normalized_selections: list[dict] = []
    worker_ids: set[int] = set()
    for item in selections_raw:
        if not isinstance(item, dict):
            continue
        worker_type = str(item.get("worker_type") or "").strip()
        worker_key = _normalize_worker_key(worker_type)
        roster_entry_id = str(item.get("roster_entry_id") or "").strip()
        try:
            worker_id = int(item.get("worker_id") or 0)
        except (TypeError, ValueError):
            worker_id = 0
        raw_create_if_missing = str(item.get("create_if_missing") or "").strip().lower()
        create_if_missing = raw_create_if_missing in {"1", "true", "yes", "y", "on"}
        raw_roster_only = str(item.get("roster_only") or "").strip().lower()
        roster_only = raw_roster_only in {"1", "true", "yes", "y", "on"}
        if not worker_key:
            continue
        if worker_id > 0:
            normalized_selections.append(
                {
                    "roster_entry_id": roster_entry_id,
                    "worker_type": worker_type,
                    "worker_key": worker_key,
                    "worker_id": worker_id,
                    "create_if_missing": False,
                    "roster_only": roster_only,
                }
            )
            worker_ids.add(worker_id)
            continue
        if create_if_missing:
            normalized_selections.append(
                {
                    "roster_entry_id": roster_entry_id,
                    "worker_type": worker_type,
                    "worker_key": worker_key,
                    "worker_id": 0,
                    "create_if_missing": True,
                    "roster_only": roster_only,
                    "worker_name": str(item.get("worker_name") or "").strip(),
                    "persona_prompt": str(item.get("persona_prompt") or "").strip(),
                }
            )
            continue

    if not normalized_selections:
        return jsonify({"code": 400, "msg": "No valid selections provided"}), 400

    has_binding_selection = any(not bool(item.get("roster_only")) for item in normalized_selections)

    mapcore_bound = resolve(current_folder)
    plan_data = load_plan_json(current_folder)
    if not plan_data:
        if has_binding_selection:
            return jsonify({"code": 404, "msg": "Plan not found for current folder"}), 404
        # WorkerCenter roster-only imports should be allowed before the project
        # has a generated task plan. Create the smallest valid Project Flow shell
        # so the team roster can persist and later be bound to task cards.
        plan_data = {
            "plan_name": Path(current_folder).name or "BioLab Project",
            "plan_status": "draft",
            "current_focus": "Worker team setup",
            "nodes": [],
            "edges": [],
            "team_roster": [],
            "decisions": [],
            "blockers": [],
            "next_actions": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    if not isinstance(plan_data, dict):
        plan_data = {}
    elif not mapcore_bound:
        existing_plan = json.loads(json.dumps(plan_data))
        # Normalize legacy bindings in memory only. The return value is a stats
        # dict, not a changed flag. Commit once, after validating all selections.
        ensure_plan_worker_assignments(plan_data, existing_plan_data=existing_plan, db_session=None)

    # Capture node state snapshot (with selected_roster_entry_id now assigned)
    # so that the second ensure_plan_worker_assignments call at bind time can restore them.
    plan_snapshot_after_normalize = json.loads(json.dumps(plan_data))

    team_roster = plan_data.get("team_roster")
    if not isinstance(team_roster, list):
        team_roster = []
    if not team_roster and not mapcore_bound:
        seen: set[str] = set()
        for node in (plan_data.get("nodes") or []):
            if not isinstance(node, dict):
                continue
            worker_type = str(node.get("worker_type") or "").strip()
            roster_entry_id = str(node.get("selected_roster_entry_id") or "").strip()
            try:
                selected_worker_id = int(node.get("selected_worker_id") or 0)
            except (TypeError, ValueError):
                selected_worker_id = 0
            selection_identity = _worker_selection_identity(
                worker_type=worker_type,
                roster_entry_id=roster_entry_id,
                worker_id=selected_worker_id,
            )
            if not worker_type or not selection_identity or selection_identity in seen:
                continue
            seen.add(selection_identity)
            team_roster.append(
                {
                    **({"roster_entry_id": roster_entry_id} if roster_entry_id else {}),
                    "worker_type": worker_type,
                    "worker_name": str(node.get("selected_worker_name") or "").strip() or f"Worker_{worker_type}",
                    "persona_prompt": f"You are a helpful expert in {worker_type}.",
                    **({"worker_id": selected_worker_id} if selected_worker_id > 0 else {}),
                }
            )

    worker_by_id = {wid: get_worker_record(wid) for wid in worker_ids}
    worker_by_id = {wid: worker for wid, worker in worker_by_id.items() if worker is not None}

    missing_ids = sorted([wid for wid in worker_ids if wid not in worker_by_id])
    if missing_ids:
        return (
            jsonify(
                {
                    "code": 404,
                    "msg": "Some selected workers do not exist",
                    "data": {"missing_worker_ids": missing_ids},
                }
            ),
            404,
        )

    roster_index_by_key: dict[str, int] = {}
    roster_index_by_entry_id: dict[str, int] = {}
    roster_index_by_worker_id: dict[int, int] = {}
    roster_ids: set[str] = set()
    for idx, item in enumerate(team_roster):
        if not isinstance(item, dict):
            continue
        entry_id = str(item.get("roster_entry_id") or "").strip()
        if entry_id:
            roster_ids.add(entry_id)
        if entry_id and entry_id not in roster_index_by_entry_id:
            roster_index_by_entry_id[entry_id] = idx
        try:
            roster_worker_id = int(item.get("worker_id") or 0)
        except (TypeError, ValueError):
            roster_worker_id = 0
        if roster_worker_id > 0 and roster_worker_id not in roster_index_by_worker_id:
            roster_index_by_worker_id[roster_worker_id] = idx
        worker_key = _normalize_worker_key(item.get("worker_type"))
        if worker_key and worker_key not in roster_index_by_key:
            roster_index_by_key[worker_key] = idx

    applied = 0
    created_worker_ids: list[int] = []
    created_worker_by_key: dict[str, Any] = {}

    def _next_manual_roster_entry_id() -> str:
        while True:
            candidate = f"rw_{uuid.uuid4().hex[:10]}"
            if candidate not in roster_ids:
                roster_ids.add(candidate)
                return candidate

    for selection in normalized_selections:
        worker = worker_by_id.get(selection["worker_id"])
        if worker is None and selection.get("create_if_missing"):
            selection_identity = _worker_selection_identity(
                worker_type=str(selection.get("worker_type") or ""),
                roster_entry_id=str(selection.get("roster_entry_id") or ""),
                worker_id=int(selection.get("worker_id") or 0),
            )
            cached_worker = created_worker_by_key.get(selection_identity)
            if cached_worker is not None:
                worker = cached_worker
            else:
                normalized_type = str(selection.get("worker_type") or "").strip()
                fallback_name = str(selection.get("worker_name") or "").strip() or f"Worker_{normalized_type}"
                fallback_persona = str(selection.get("persona_prompt") or "").strip() or f"You are a helpful expert in {normalized_type}."
                worker = create_worker_record(
                    worker_name=fallback_name,
                    worker_type=normalized_type,
                    persona_prompt=fallback_persona,
                    is_saved=False,
                )
                created_worker_by_key[str(selection_identity)] = worker
                try:
                    created_worker_ids.append(int(worker.id))
                except Exception:
                    pass
        if worker is None:
            continue

        worker_key = selection["worker_key"]
        entry_id = str(selection.get("roster_entry_id") or "").strip()
        roster_only = bool(selection.get("roster_only"))
        roster_idx = roster_index_by_entry_id.get(entry_id) if entry_id else None
        if roster_idx is None and int(worker.id or 0) > 0:
            roster_idx = roster_index_by_worker_id.get(int(worker.id))
        if roster_idx is None and not roster_only:
            roster_idx = roster_index_by_key.get(worker_key)
        if roster_idx is None:
            if not entry_id:
                entry_id = _next_manual_roster_entry_id()
            team_roster.append(
                {
                    "roster_entry_id": entry_id,
                    "worker_type": selection["worker_type"] or worker.worker_type,
                    "worker_name": worker.worker_name,
                    "persona_prompt": worker.persona_prompt,
                    "worker_id": int(worker.id),
                    "binding_source": "manual_roster" if roster_only else "roster",
                }
            )
            roster_index_by_entry_id[entry_id] = len(team_roster) - 1
            if int(worker.id or 0) > 0:
                roster_index_by_worker_id[int(worker.id)] = len(team_roster) - 1
            if not roster_only:
                roster_index_by_key[worker_key] = len(team_roster) - 1
            applied += 1
            continue

        item = team_roster[roster_idx]
        if not isinstance(item, dict):
            item = {}

        changed = False
        if entry_id and str(item.get("roster_entry_id") or "").strip() != entry_id:
            item["roster_entry_id"] = entry_id
            changed = True
        target_type = str(item.get("worker_type") or selection["worker_type"] or worker.worker_type or "").strip()
        if target_type and item.get("worker_type") != target_type:
            item["worker_type"] = target_type
            changed = True
        if int(item.get("worker_id") or 0) != int(worker.id):
            item["worker_id"] = int(worker.id)
            roster_index_by_worker_id[int(worker.id)] = roster_idx
            changed = True
        if str(item.get("worker_name") or "").strip() != str(worker.worker_name or "").strip():
            item["worker_name"] = worker.worker_name
            changed = True
        if str(item.get("persona_prompt") or "").strip() != str(worker.persona_prompt or "").strip():
            item["persona_prompt"] = worker.persona_prompt
            changed = True
        next_source = "manual_roster" if roster_only else str(item.get("binding_source") or "roster")
        if str(item.get("binding_source") or "").strip() != next_source:
            item["binding_source"] = next_source
            changed = True

        team_roster[roster_idx] = item
        if changed:
            applied += 1

    plan_data["team_roster"] = team_roster
    if has_binding_selection and not mapcore_bound:
        # Pass snapshot so nodes' selected_roster_entry_id (assigned during first normalize) is preserved
        ensure_plan_worker_assignments(plan_data, existing_plan_data=plan_snapshot_after_normalize)
    if applied or not mapcore_bound:
        _save_specialist_team_plan(current_folder, plan_data)
    team_roster = plan_data.get("team_roster") or []

    run_id = 0
    target_run_id = 0
    try:
        run_id = int(payload.get("run_id") or 0)
    except (TypeError, ValueError):
        run_id = 0
    # MapCore membership changes never rewrite historical legacy run graphs.
    if not mapcore_bound:
        target_run_id, _active_bundle = _load_active_run_bundle(current_folder, explicit_run_id=run_id)
    run_updated = sync_run_plan_bundle(
        current_folder,
        plan_data,
        run_id=(target_run_id if target_run_id > 0 else None),
        event_type="WORKER_BINDINGS_UPDATED",
        payload_json={
            "count": len(normalized_selections),
            "source": "user_override",
            "created_worker_ids": created_worker_ids,
        },
    ) if target_run_id > 0 else False
    try:
        from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

        _publish_plan_update(current_folder, plan_data)
    except Exception as pub_err:
        log_warning("[Worker] publish plan update failed:", pub_err)

    return (
        jsonify(
            {
                "code": 200,
                "msg": "Worker bindings updated.",
                "data": {
                    "applied": int(applied),
                    "created_worker_count": len(created_worker_ids),
                    "created_worker_ids": created_worker_ids,
                    "run_updated": bool(run_updated),
                    "run_id": (target_run_id if run_updated else None),
                    "team_roster": team_roster,
                    "plan": plan_data,
                },
            }
        ),
        200,
    )


@worker_bp.route("/remove_from_team", methods=["POST"])
def remove_worker_from_project_team_endpoint():
    """Detach one project roster slot while preserving the reusable Specialist."""
    payload = request.get_json(silent=True) or {}
    current_folder = str(payload.get("current_folder") or "").strip()
    roster_entry_id = str(payload.get("roster_entry_id") or "").strip()
    specialist_instance_id = str(
        payload.get("specialist_instance_id") or ""
    ).strip()
    worker_id = _coerce_request_int(payload.get("worker_id"), 0, min_value=0)
    run_id = _coerce_request_int(payload.get("run_id"), 0, min_value=0)

    if not current_folder:
        return jsonify({"code": 400, "msg": "current_folder is required"}), 400
    if not roster_entry_id and not specialist_instance_id and worker_id <= 0:
        return (
            jsonify(
                {
                    "code": 400,
                    "msg": (
                        "roster_entry_id, specialist_instance_id or worker_id "
                        "is required"
                    ),
                }
            ),
            400,
        )

    plan_data = load_plan_json(current_folder)
    if not isinstance(plan_data, dict):
        return jsonify({"code": 404, "msg": "Plan not found for current folder"}), 404
    team_roster = [
        dict(item)
        for item in (plan_data.get("team_roster") or [])
        if isinstance(item, dict)
    ]

    def _matches(item: dict[str, Any]) -> bool:
        if roster_entry_id:
            return str(item.get("roster_entry_id") or "").strip() == roster_entry_id
        if specialist_instance_id:
            return (
                str(item.get("specialist_instance_id") or "").strip()
                == specialist_instance_id
            )
        return _coerce_request_int(item.get("worker_id"), 0, min_value=0) == worker_id

    matched_indexes = [index for index, item in enumerate(team_roster) if _matches(item)]
    if not matched_indexes:
        return jsonify({"code": 404, "msg": "Specialist is not in this project team"}), 404
    if len(matched_indexes) > 1:
        return (
            jsonify(
                {
                    "code": 409,
                    "msg": "More than one roster entry matched; use roster_entry_id",
                    "data": {
                        "roster_entry_ids": [
                            str(team_roster[index].get("roster_entry_id") or "").strip()
                            for index in matched_indexes
                        ]
                    },
                }
            ),
            409,
        )

    target_index = matched_indexes[0]
    target = team_roster[target_index]
    target_roster_entry_id = str(target.get("roster_entry_id") or "").strip()
    target_instance_id = str(
        target.get("specialist_instance_id") or specialist_instance_id or ""
    ).strip()
    target_worker_id = _coerce_request_int(
        target.get("worker_id") or worker_id,
        0,
        min_value=0,
    )

    blocking_sessions: list[dict[str, Any]] = []
    for session in list_execution_sessions(current_folder):
        session_instance_id = str(
            session.get("specialist_instance_id") or ""
        ).strip()
        session_worker_id = _coerce_request_int(
            session.get("worker_id"), 0, min_value=0
        )
        belongs_to_target = bool(
            (target_instance_id and session_instance_id == target_instance_id)
            or (
                not target_instance_id
                and target_worker_id > 0
                and session_worker_id == target_worker_id
            )
        )
        if not belongs_to_target:
            continue
        active_action_ids = [
            str(item or "").strip()
            for item in (session.get("active_action_ids") or [])
            if str(item or "").strip()
        ]
        active_slots = [
            item
            for item in (session.get("runtime_slots") or [])
            if isinstance(item, dict)
            and str(item.get("status") or "").strip().lower()
            in {"reserved", "queued", "running", "stopping"}
        ]
        if active_action_ids or active_slots:
            blocking_sessions.append(
                {
                    "session_id": session.get("session_id"),
                    "active_action_ids": active_action_ids,
                }
            )
    if blocking_sessions:
        return (
            jsonify(
                {
                    "code": 409,
                    "msg": "Stop or cancel this Specialist's active tasks before removing it",
                    "data": {"blocking_sessions": blocking_sessions},
                }
            ),
            409,
        )

    del team_roster[target_index]
    plan_data["team_roster"] = team_roster
    cleared_node_ids: list[str] = []
    binding_fields = (
        "selected_roster_entry_id",
        "selected_worker_id",
        "selected_worker_name",
        "selected_specialist_profile_id",
        "selected_specialist_instance_id",
    )
    for node in plan_data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        node_matches = bool(
            (
                target_roster_entry_id
                and str(node.get("selected_roster_entry_id") or "").strip()
                == target_roster_entry_id
            )
            or (
                target_instance_id
                and str(node.get("selected_specialist_instance_id") or "").strip()
                == target_instance_id
            )
        )
        if not node_matches:
            continue
        node_id = str(node.get("id") or "").strip()
        if node_id:
            cleared_node_ids.append(node_id)
        for field_name in binding_fields:
            node.pop(field_name, None)
        node["binding_locked"] = False

    _save_specialist_team_plan(current_folder, plan_data)
    target_run_id, _active_bundle = _load_active_run_bundle(
        current_folder,
        explicit_run_id=run_id,
    )
    run_updated = bool(
        target_run_id > 0
        and sync_run_plan_bundle(
            current_folder,
            plan_data,
            run_id=target_run_id,
            event_type="WORKER_REMOVED_FROM_TEAM",
            payload_json={
                "roster_entry_id": target_roster_entry_id or None,
                "specialist_instance_id": target_instance_id or None,
                "worker_id": target_worker_id or None,
                "cleared_node_ids": cleared_node_ids,
                "source": "user",
            },
        )
    )

    revoked_binding_ids: list[str] = []
    for binding in worker_gateway.store.list_bindings(current_folder):
        if str(binding.get("status") or "active").strip().lower() != "active":
            continue
        binding_matches = bool(
            (
                target_roster_entry_id
                and str(binding.get("roster_entry_id") or "").strip()
                == target_roster_entry_id
            )
            or (
                target_instance_id
                and str(binding.get("specialist_instance_id") or "").strip()
                == target_instance_id
            )
        )
        if not binding_matches:
            continue
        try:
            worker_gateway.revoke_binding(
                project_path=current_folder,
                source=str(binding.get("source") or "").strip(),
                channel_id=str(binding.get("channel_id") or "").strip(),
                conversation_id=str(binding.get("conversation_id") or "").strip(),
                expected_binding_version=max(
                    1, int(binding.get("binding_version") or 1)
                ),
                actor_id="user",
                reason="Specialist removed from project team.",
            )
            binding_id = str(binding.get("binding_id") or "").strip()
            if binding_id:
                revoked_binding_ids.append(binding_id)
        except Exception as exc:
            log_warning("[Worker] Failed to revoke removed team binding:", exc)

    try:
        from backend.services.biolab.project_flow_service import (
            publish_plan_update as _publish_plan_update,
        )

        _publish_plan_update(current_folder, plan_data)
    except Exception as pub_err:
        log_warning("[Worker] publish team removal failed:", pub_err)

    return (
        jsonify(
            {
                "code": 200,
                "msg": "Specialist removed from project team.",
                "data": {
                    "removed": target,
                    "cleared_node_ids": cleared_node_ids,
                    "revoked_binding_ids": revoked_binding_ids,
                    "profile_preserved": True,
                    "instance_workspace_preserved": True,
                    "run_updated": run_updated,
                    "run_id": target_run_id or None,
                    "team_roster": team_roster,
                    "plan": plan_data,
                },
            }
        ),
        200,
    )


def _active_specialist_execution_sessions(
    project_path: str,
    specialist_instance_id: str,
) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for session in list_execution_sessions(project_path):
        if (
            str(session.get("specialist_instance_id") or "").strip()
            != specialist_instance_id
        ):
            continue
        active_action_ids = [
            str(item or "").strip()
            for item in (session.get("active_action_ids") or [])
            if str(item or "").strip()
        ]
        active_slots = [
            item
            for item in (session.get("runtime_slots") or [])
            if isinstance(item, dict)
            and str(item.get("status") or "").strip().lower()
            in {"reserved", "queued", "running", "stopping"}
        ]
        if active_action_ids or active_slots:
            active.append(
                {
                    "session_id": str(session.get("session_id") or "").strip(),
                    "active_action_ids": active_action_ids,
                }
            )
    return active


# The sync status hashes every Profile-governed file in two workspaces. On a
# slow project filesystem that takes seconds (about 8 s for a Specialist with
# 200 skill files on a Windows bind mount), and the Project page polls it for
# every Specialist. Overlapping polls then occupy the browser's per-host
# connection limit and delay unrelated requests such as Run and Stop by minutes.
# Polls therefore share one recent result and one computation per Specialist.
# Mutating flows call the serializer directly, which refreshes the shared
# result; ``fresh=1`` bypasses it for an explicit user refresh.
_SYNC_STATUS_TTL_SECONDS = 60.0
_sync_status_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_sync_status_locks: dict[tuple[str, str], threading.Lock] = {}
_sync_status_guard = threading.Lock()


def _polled_project_specialist_sync_status(
    project_path: str,
    specialist_instance_id: str,
    *,
    fresh: bool = False,
) -> dict[str, Any]:
    key = (project_path, specialist_instance_id)

    def recent():
        hit = _sync_status_cache.get(key)
        if hit and time.monotonic() - hit[0] < _SYNC_STATUS_TTL_SECONDS:
            return copy.deepcopy(hit[1])
        return None

    if not fresh and (status := recent()) is not None:
        return status
    with _sync_status_guard:
        lock = _sync_status_locks.setdefault(key, threading.Lock())
    started = time.monotonic()
    with lock:
        # A poll that waited for another poll's computation uses its result.
        hit = _sync_status_cache.get(key)
        if hit and hit[0] >= started:
            return copy.deepcopy(hit[1])
        if not fresh and (status := recent()) is not None:
            return status
        return _serialize_project_specialist_sync_status(project_path, specialist_instance_id)


def _serialize_project_specialist_sync_status(
    project_path: str,
    specialist_instance_id: str,
) -> dict[str, Any]:
    status = _compute_project_specialist_sync_status(project_path, specialist_instance_id)
    _sync_status_cache[(project_path, specialist_instance_id)] = (time.monotonic(), copy.deepcopy(status))
    return status


def _compute_project_specialist_sync_status(
    project_path: str,
    specialist_instance_id: str,
) -> dict[str, Any]:
    status = specialist_system.get_profile_sync_status(
        project_path=project_path,
        instance_id=specialist_instance_id,
    )
    instance = specialist_system.get_instance(
        project_path=project_path,
        instance_id=specialist_instance_id,
    )
    worker_id = int(instance.legacy_worker_id or 0)
    snapshot_meta = (
        latest_worker_snapshot_metadata(worker_id) if worker_id > 0 else {}
    )
    status.update(
        {
            "worker_id": worker_id or None,
            "specialist_name": instance.specialist_name,
            "runtime_status": instance.status,
            "snapshot_saved_at": snapshot_meta.get("saved_at"),
            "active_sessions": _active_specialist_execution_sessions(
                project_path,
                specialist_instance_id,
            ),
            "active_chat_run_ids": (
                list_running_turns(worker_id) if worker_id > 0 else []
            ),
        }
    )
    status.update(
        {
            "specialist_modified": bool(
                status.get("project_modified")
                or status.get("environment_modified")
            ),
            "specialist_config_modified": bool(
                status.get("project_config_modified")
            ),
            "specialist_skills_modified": bool(
                status.get("project_skills_modified")
            ),
            "specialist_environment_modified": bool(
                status.get("environment_modified")
            ),
        }
    )
    return status


def _project_specialist_plan_profile_update(
    project_path: str,
    specialist_instance_id: str,
    worker: Any,
    profile_id: str,
    image_id: str | None,
) -> dict[str, Any] | None:
    plan_data = load_plan_json(project_path)
    if not isinstance(plan_data, dict):
        return None
    for roster_item in plan_data.get("team_roster") or []:
        if not isinstance(roster_item, dict):
            continue
        if str(roster_item.get("specialist_instance_id") or "").strip() != specialist_instance_id:
            continue
        roster_item.update(
            {
                "worker_id": int(worker.id),
                "worker_name": worker.worker_name,
                "worker_type": worker.worker_type,
                "persona_prompt": worker.persona_prompt,
                "specialist_profile_id": profile_id,
                "profile_updated_at": (
                    worker.updated_at.isoformat() if worker.updated_at else None
                ),
                "profile_environment_version_id": image_id or None,
            }
        )
    for node in plan_data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("selected_specialist_instance_id") or "").strip() != specialist_instance_id:
            continue
        node["selected_worker_id"] = int(worker.id)
        node["selected_specialist_profile_id"] = profile_id
    _save_specialist_team_plan(project_path, plan_data)
    try:
        publish_plan_update(project_path, plan_data)
    except Exception as exc:
        log_warning("[Worker] publish Specialist profile change failed:", exc)
    return plan_data


def _snapshot_project_specialist_environment(
    *,
    instance: Any,
    worker: Any,
) -> str:
    clean_name = re.sub(
        r"[^a-z0-9]+",
        "_",
        str(worker.worker_name or f"specialist_{worker.id}").strip().lower(),
    ).strip("_") or f"specialist_{worker.id}"
    image_tag = ContainerManager.save_worker_image(
        worker.id,
        worker.worker_name,
        memory_bundle=None,
        host_work_dir=str(instance.project_path or ""),
        custom_image_id=(str(instance.environment_version_id or "").strip() or None),
        versioned=True,
        container_name_override=str(instance.container_name or "").strip() or None,
        image_repository_override=f"biolab_saved_{int(worker.id)}_{clean_name}",
    )
    if not image_tag:
        detail = ContainerManager.last_worker_commit_error()
        raise RuntimeError(detail or "Specialist environment snapshot failed")
    update_worker_record(int(worker.id), docker_image_id=image_tag, is_saved=True)
    update_worker_snapshot_metadata(int(worker.id), image_tag)
    return str(image_tag)


@worker_bp.route("/project_specialist_sync", methods=["GET"])
def project_specialist_sync_status_endpoint():
    project_path = str(
        request.args.get("project_path") or request.args.get("current_folder") or ""
    ).strip()
    specialist_instance_id = str(
        request.args.get("specialist_instance_id") or ""
    ).strip()
    if not project_path or not specialist_instance_id:
        return (
            jsonify(
                {
                    "code": 400,
                    "msg": "project_path and specialist_instance_id are required",
                }
            ),
            400,
        )
    try:
        status = _polled_project_specialist_sync_status(
            project_path,
            specialist_instance_id,
            fresh=str(request.args.get("fresh") or "").strip() == "1",
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    return jsonify({"code": 200, "msg": "ok", "data": status}), 200


@worker_bp.route("/project_specialist_sync", methods=["POST"])
def sync_project_specialist_from_profile_endpoint():
    payload = request.get_json(silent=True) or {}
    project_path = str(
        payload.get("project_path") or payload.get("current_folder") or ""
    ).strip()
    specialist_instance_id = str(
        payload.get("specialist_instance_id") or ""
    ).strip()
    sync_config = _coerce_request_bool(payload.get("sync_config"), True)
    sync_skills = _coerce_request_bool(payload.get("sync_skills"), True)
    sync_environment = _coerce_request_bool(
        payload.get("sync_environment"), True
    )
    restart = _coerce_request_bool(payload.get("restart"), True)
    if not project_path or not specialist_instance_id:
        return (
            jsonify(
                {
                    "code": 400,
                    "msg": "project_path and specialist_instance_id are required",
                }
            ),
            400,
        )
    if not sync_config and not sync_skills and not sync_environment:
        return jsonify({"code": 400, "msg": "Select at least one item to sync"}), 400

    try:
        instance = specialist_system.get_instance(
            project_path=project_path,
            instance_id=specialist_instance_id,
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    worker_id = int(instance.legacy_worker_id or 0)
    worker = get_worker_record(worker_id) if worker_id > 0 else None
    if worker is None:
        return jsonify({"code": 409, "msg": "Reusable Specialist Profile is unavailable"}), 409

    active_sessions = _active_specialist_execution_sessions(
        project_path,
        specialist_instance_id,
    )
    active_chat_run_ids = list_running_turns(worker_id)
    if active_sessions or active_chat_run_ids:
        return (
            jsonify(
                {
                    "code": 409,
                    "msg": "Stop or cancel active tasks and chat replies before syncing this Specialist",
                    "data": {
                        "active_sessions": active_sessions,
                        "active_chat_run_ids": active_chat_run_ids,
                    },
                }
            ),
            409,
        )

    latest_image = str(worker.docker_image_id or "").strip()
    if sync_environment:
        if not latest_image:
            return (
                jsonify(
                    {
                        "code": 409,
                        "msg": "Save a Manage Specialist snapshot before syncing packages",
                    }
                ),
                409,
            )
        if not ContainerManager.image_exists(latest_image):
            return (
                jsonify(
                    {
                        "code": 409,
                        "msg": "The latest Specialist snapshot image is not available locally",
                        "data": {"image_id": latest_image},
                    }
                ),
                409,
            )

    was_running = str(instance.status or "").strip().lower() in {
        "starting",
        "running",
    }
    stopped_for_sync = False
    if restart and was_running:
        try:
            specialist_system.stop_instance(
                project_path=project_path,
                instance_id=specialist_instance_id,
            )
            stopped_for_sync = True
        except Exception as exc:
            return jsonify({"code": 409, "msg": f"Could not stop Specialist: {exc}"}), 409

    workspace_result: dict[str, Any] = {}
    environment_data: dict[str, Any] | None = None
    warnings: list[str] = []
    try:
        if sync_config or sync_skills:
            instance, workspace_result = specialist_system.sync_profile_workspace(
                project_path=project_path,
                instance_id=specialist_instance_id,
                sync_config=sync_config,
                sync_skills=sync_skills,
            )
        if sync_environment:
            package_rows = list_package_profiles(worker_db_id=worker_id, limit=500)
            package_payload = [
                {
                    "package_name": str(row.package_name or "").strip().lower(),
                    "package_type": str(row.package_type or "python").strip().lower(),
                    "version": str(row.version_installed or "").strip(),
                }
                for row in package_rows
            ]
            missing_versions = [
                row["package_name"]
                for row in package_payload
                if row["package_name"] and not row["version"]
            ]
            if missing_versions:
                warnings.append(
                    "Package lock omitted entries without exact versions: "
                    + ", ".join(missing_versions[:20])
                )
            environment, instance, locked_packages = (
                specialist_system.sync_profile_environment(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                    image_ref=latest_image,
                    packages=package_payload,
                    actor_id="user-profile-sync",
                )
            )
            environment_data = {
                "environment_version_id": environment.environment_version_id,
                "image_id": latest_image,
                "locked_package_count": len(locked_packages),
            }
    except Exception as exc:
        if stopped_for_sync:
            warnings.append("The Specialist was stopped and was not restarted after sync failed.")
        return (
            jsonify(
                {
                    "code": 500,
                    "msg": f"Specialist sync failed: {exc}",
                    "data": {"warnings": warnings},
                }
            ),
            500,
        )

    restarted = False
    if restart and was_running:
        try:
            instance = specialist_system.start_instance(
                project_path=project_path,
                instance_id=specialist_instance_id,
            )
            restarted = True
        except Exception as exc:
            warnings.append(
                "Changes were applied, but the Specialist could not be restarted: "
                + str(exc)
            )

    plan_data = load_plan_json(project_path)
    if isinstance(plan_data, dict):
        for roster_item in plan_data.get("team_roster") or []:
            if not isinstance(roster_item, dict):
                continue
            if (
                str(roster_item.get("specialist_instance_id") or "").strip()
                != specialist_instance_id
            ):
                continue
            roster_item.update(
                {
                    "worker_name": worker.worker_name,
                    "worker_type": worker.worker_type,
                    "persona_prompt": worker.persona_prompt,
                    "profile_updated_at": (
                        worker.updated_at.isoformat() if worker.updated_at else None
                    ),
                    "profile_environment_version_id": latest_image or None,
                }
            )
        _save_specialist_team_plan(project_path, plan_data)
        try:
            publish_plan_update(project_path, plan_data)
        except Exception as exc:
            log_warning("[Worker] publish Specialist profile sync failed:", exc)

    status = _serialize_project_specialist_sync_status(
        project_path,
        specialist_instance_id,
    )
    return (
        jsonify(
            {
                "code": 200,
                "msg": "Specialist updated from the reusable Profile.",
                "data": {
                    "status": status,
                    "workspace": workspace_result,
                    "environment": environment_data,
                    "restarted": restarted,
                    "restart_was_needed": was_running,
                    "warnings": warnings,
                    "plan": plan_data if isinstance(plan_data, dict) else None,
                },
            }
        ),
        200,
    )


@worker_bp.route("/project_specialist_changes", methods=["POST"])
def apply_project_specialist_changes_endpoint():
    """Save, overwrite, or discard project-owned Specialist modifications."""
    payload = request.get_json(silent=True) or {}
    project_path = str(
        payload.get("project_path") or payload.get("current_folder") or ""
    ).strip()
    specialist_instance_id = str(payload.get("specialist_instance_id") or "").strip()
    action = str(payload.get("action") or "").strip().lower()
    if not project_path or not specialist_instance_id:
        return jsonify({"code": 400, "msg": "project_path and specialist_instance_id are required"}), 400
    if action not in {"save_as", "overwrite", "discard"}:
        return jsonify({"code": 400, "msg": "action must be save_as, overwrite, or discard"}), 400

    try:
        instance = specialist_system.get_instance(
            project_path=project_path,
            instance_id=specialist_instance_id,
        )
        status = _serialize_project_specialist_sync_status(
            project_path,
            specialist_instance_id,
        )
    except (KeyError, ValueError) as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404

    worker_id = int(instance.legacy_worker_id or 0)
    worker = get_worker_record(worker_id) if worker_id > 0 else None
    if worker is None:
        return jsonify({"code": 409, "msg": "Reusable Specialist Profile is unavailable"}), 409

    active_sessions = _active_specialist_execution_sessions(
        project_path,
        specialist_instance_id,
    )
    active_chat_run_ids = list_running_turns(worker_id)
    if active_sessions or active_chat_run_ids:
        return (
            jsonify(
                {
                    "code": 409,
                    "msg": "Stop or cancel active tasks and chat replies before changing this Specialist Profile",
                    "data": {
                        "active_sessions": active_sessions,
                        "active_chat_run_ids": active_chat_run_ids,
                    },
                }
            ),
            409,
        )

    include_config = _coerce_request_bool(
        payload.get("include_config"),
        bool(status.get("project_config_modified")),
    )
    include_skills = _coerce_request_bool(
        payload.get("include_skills"),
        bool(status.get("project_skills_modified")),
    )
    include_environment = _coerce_request_bool(
        payload.get("include_environment"),
        bool(status.get("environment_modified")),
    )
    was_running = str(instance.status or "").strip().lower() in {"starting", "running"}
    warnings: list[str] = []
    backup_path: str | None = None
    image_tag = str(instance.environment_version_id or "").strip() or None
    target_worker = worker
    target_profile_id = str(instance.profile_id or "").strip()
    created_worker_id: int | None = None
    stopped = False

    try:
        if action == "save_as":
            new_name = str(payload.get("new_name") or "").strip()
            if not new_name:
                project_name = Path(project_path).resolve().name
                new_name = f"{worker.worker_name} · {project_name}"
            target_worker = create_worker_record(
                worker_name=new_name[:160],
                worker_type=str(worker.worker_type or "specialist")[:120],
                persona_prompt=str(worker.persona_prompt or "")[:8000],
                is_saved=True,
                docker_image_id=image_tag,
            )
            created_worker_id = int(target_worker.id)
            ensure_worker_openclaw_workspace(target_worker)
            if include_environment:
                image_tag = _snapshot_project_specialist_environment(
                    instance=instance,
                    worker=target_worker,
                )
                target_worker = get_worker_record(created_worker_id) or target_worker
            from backend.services.specialist.profile_registry_service import legacy_profile_id

            target_profile_id = legacy_profile_id(created_worker_id)
            target_profile = specialist_system.get_profile(target_profile_id)
            promoted = specialist_system.profiles.promote_instance_workspace(
                target_profile,
                instance.workspace_path,
                promote_config=True,
                promote_skills=True,
            )
            backup_path = str(promoted.get("backup_path") or "") or None
            if was_running:
                specialist_system.stop_instance(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                )
                stopped = True
            target_profile = specialist_system.get_profile(target_profile_id)
            instance = specialist_system.instances.rebind_profile(
                project_path=project_path,
                instance_id=specialist_instance_id,
                profile=target_profile,
                environment_version_id=image_tag,
            )
            specialist_system.profiles.record_sync_receipt(
                target_profile,
                instance.workspace_path,
                items=("config", "skills", "environment"),
                environment_version_id=image_tag,
            )
            specialist_system.profiles.clear_environment_dirty(instance.workspace_path)

        elif action == "overwrite":
            if include_environment:
                previous_image = str(worker.docker_image_id or "").strip()
                latest_snapshot = latest_worker_snapshot_metadata(worker_id)
                if (
                    previous_image
                    and str(latest_snapshot.get("image_id") or "").strip()
                    != previous_image
                ):
                    # Preserve the pre-overwrite image in version history; the
                    # file Profile receives its own filesystem backup below.
                    update_worker_snapshot_metadata(worker_id, previous_image)
                image_tag = _snapshot_project_specialist_environment(
                    instance=instance,
                    worker=worker,
                )
                worker = get_worker_record(worker_id) or worker
                target_worker = worker
                instance = specialist_system.instances.update_environment_version(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                    environment_version_id=image_tag,
                )
            if include_config or include_skills:
                promoted = specialist_system.promote_project_workspace(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                    promote_config=include_config,
                    promote_skills=include_skills,
                )
                backup_path = str(promoted.get("backup_path") or "") or None
            profile = specialist_system.get_profile(target_profile_id)
            if include_environment:
                specialist_system.profiles.record_sync_receipt(
                    profile,
                    instance.workspace_path,
                    items=("environment",),
                    environment_version_id=image_tag,
                )
                specialist_system.profiles.clear_environment_dirty(instance.workspace_path)

        else:  # discard
            if was_running:
                specialist_system.stop_instance(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                )
                stopped = True
            if include_config or include_skills:
                instance, synced = specialist_system.sync_profile_workspace(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                    sync_config=include_config,
                    sync_skills=include_skills,
                )
                backup_path = str(synced.get("backup_path") or "") or None
            if include_environment:
                client = ContainerManager._get_client()
                if client is not None:
                    try:
                        stale_container = client.containers.get(instance.container_name)
                        stale_container.remove(force=True)
                    except Exception:
                        pass
                latest_image = str(worker.docker_image_id or "").strip()
                if latest_image:
                    package_rows = list_package_profiles(worker_db_id=worker_id, limit=500)
                    package_payload = [
                        {
                            "package_name": str(row.package_name or "").strip().lower(),
                            "package_type": str(row.package_type or "python").strip().lower(),
                            "version": str(row.version_installed or "").strip(),
                        }
                        for row in package_rows
                    ]
                    _environment, instance, _locked = specialist_system.sync_profile_environment(
                        project_path=project_path,
                        instance_id=specialist_instance_id,
                        image_ref=latest_image,
                        packages=package_payload,
                        actor_id="user-discard-project-specialist-changes",
                    )
                    image_tag = latest_image
                else:
                    specialist_system.profiles.clear_environment_dirty(instance.workspace_path)

        restarted = False
        if was_running and stopped:
            try:
                instance = specialist_system.start_instance(
                    project_path=project_path,
                    instance_id=specialist_instance_id,
                )
                restarted = True
            except Exception as exc:
                warnings.append(f"Changes were applied, but the Specialist could not be restarted: {exc}")

        target_worker = get_worker_record(int(target_worker.id)) or target_worker
        plan_data = _project_specialist_plan_profile_update(
            project_path,
            specialist_instance_id,
            target_worker,
            target_profile_id,
            image_tag,
        )
        latest_status = _serialize_project_specialist_sync_status(
            project_path,
            specialist_instance_id,
        )
        return (
            jsonify(
                {
                    "code": 200,
                    "msg": {
                        "save_as": "Specialist changes saved as a new Specialist.",
                        "overwrite": "Reusable Specialist overwritten from the project copy.",
                        "discard": "Specialist changes discarded and latest Specialist restored.",
                    }[action],
                    "data": {
                        "action": action,
                        "status": latest_status,
                        "worker": _serialize_saved_worker(target_worker),
                        "profile_id": target_profile_id,
                        "backup_path": backup_path,
                        "image_id": image_tag,
                        "restarted": restarted,
                        "warnings": warnings,
                        "plan": plan_data,
                    },
                }
            ),
            200,
        )
    except Exception as exc:
        if created_worker_id is not None:
            try:
                delete_worker_record(created_worker_id)
            except Exception:
                pass
        return (
            jsonify(
                {
                    "code": 500,
                    "msg": f"Could not apply Specialist changes: {exc}",
                    "data": {"warnings": warnings},
                }
            ),
            500,
        )


@worker_bp.route("/accept_node_recommendation", methods=["POST"])
def accept_node_worker_recommendation_endpoint():
    """Accept one task-card worker recommendation in a single backend round trip.

    This replaces the UI's previous bind_team -> bind_node sequence for the task-card
    Accept button. It prepares/creates the worker, updates the project roster, binds
    the target node, persists the plan, syncs the active run bundle, and publishes one
    plan update.
    """
    payload = request.get_json(silent=True) or {}
    current_folder = str(payload.get("current_folder") or "").strip()
    node_id = str(payload.get("node_id") or "").strip()
    worker_type = str(payload.get("worker_type") or "").strip()
    roster_entry_id = str(payload.get("roster_entry_id") or "").strip()
    lock_binding = _payload_bool(payload.get("binding_locked"), default=True)
    create_if_missing = _payload_bool(payload.get("create_if_missing"), default=False)
    try:
        worker_id = int(payload.get("worker_id") or payload.get("recommended_worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    try:
        run_id = int(payload.get("run_id") or 0)
    except (TypeError, ValueError):
        run_id = 0

    if not current_folder:
        return jsonify({"code": 400, "msg": "current_folder is required"}), 400
    if not node_id:
        return jsonify({"code": 400, "msg": "node_id is required"}), 400
    if not worker_type:
        return jsonify({"code": 400, "msg": "worker_type is required"}), 400
    if worker_id <= 0 and not create_if_missing:
        return jsonify({"code": 400, "msg": "worker_id or create_if_missing is required"}), 400

    plan_data = load_plan_json(current_folder)
    if not isinstance(plan_data, dict):
        return jsonify({"code": 404, "msg": "Plan not found for current folder"}), 404

    target_run_id, active_bundle = _load_active_run_bundle(current_folder, explicit_run_id=run_id)
    locked_response = _node_binding_locked_response(active_bundle, node_id)
    if locked_response is not None:
        return locked_response

    worker = get_worker_record(worker_id) if worker_id > 0 else None
    if worker_id > 0 and worker is None:
        return jsonify({"code": 404, "msg": "Selected worker does not exist"}), 404

    created_worker_ids: list[int] = []
    if worker is None and create_if_missing:
        fallback_name = str(payload.get("worker_name") or "").strip() or f"Worker_{worker_type}"
        fallback_persona = str(payload.get("persona_prompt") or "").strip() or f"You are a helpful expert in {worker_type}."
        worker = create_worker_record(
            worker_name=fallback_name,
            worker_type=worker_type,
            persona_prompt=fallback_persona,
            is_saved=False,
        )
        worker_id = int(worker.id)
        created_worker_ids.append(worker_id)
    if worker is None or worker_id <= 0:
        return jsonify({"code": 400, "msg": "No worker could be resolved for recommendation"}), 400

    existing_plan = json.loads(json.dumps(plan_data))
    ensure_plan_worker_assignments(plan_data, existing_plan_data=existing_plan, db_session=None)

    team_roster = plan_data.get("team_roster")
    if not isinstance(team_roster, list):
        team_roster = []

    roster_ids = {
        str(item.get("roster_entry_id") or "").strip()
        for item in team_roster
        if isinstance(item, dict) and str(item.get("roster_entry_id") or "").strip()
    }

    roster_idx = _find_roster_index_for_accept(
        team_roster,
        roster_entry_id=roster_entry_id,
        worker_id=worker_id,
    )
    if not roster_entry_id:
        while True:
            candidate = f"rw_{uuid.uuid4().hex[:10]}"
            if candidate not in roster_ids:
                roster_entry_id = candidate
                break

    worker_name = str(getattr(worker, "worker_name", "") or "").strip() or f"Worker_{worker_type}"
    persona_prompt = str(getattr(worker, "persona_prompt", "") or "").strip() or str(payload.get("persona_prompt") or "").strip() or f"You are a helpful expert in {worker_type}."
    roster_item = {
        "roster_entry_id": roster_entry_id,
        "worker_type": worker_type or str(getattr(worker, "worker_type", "") or "").strip(),
        "worker_name": worker_name,
        "persona_prompt": persona_prompt,
        "worker_id": worker_id,
        "binding_source": "manual_roster",
    }
    if roster_idx is None:
        team_roster.append(roster_item)
    else:
        existing_item = team_roster[roster_idx] if isinstance(team_roster[roster_idx], dict) else {}
        existing_item.update(roster_item)
        team_roster[roster_idx] = existing_item
    plan_data["team_roster"] = team_roster

    updated = assign_node_to_worker(
        plan_data,
        node_id=node_id,
        roster_entry_id=roster_entry_id,
        worker_id=worker_id,
        lock_binding=lock_binding,
    )
    if not updated:
        return jsonify({"code": 404, "msg": "Target node or recruited worker not found"}), 404

    save_plan_json(current_folder, plan_data)
    specialist_instance = None
    try:
        specialist_instance = ensure_legacy_worker_project_instance(
            project_path=current_folder,
            worker_record=worker,
            roster_entry_id=roster_entry_id,
            task_id=node_id,
        )
        refreshed_plan = load_plan_json(current_folder)
        if isinstance(refreshed_plan, dict):
            plan_data = refreshed_plan
            if isinstance(plan_data.get("team_roster"), list):
                team_roster = plan_data["team_roster"]
    except Exception as specialist_err:
        log_warning("[Specialist] Failed to materialize accepted node binding:", specialist_err)
    _sync_and_publish_worker_plan_update_async(
        current_folder,
        plan_data,
        target_run_id=target_run_id,
        event_type="NODE_WORKER_ACCEPTED",
        node_id=node_id,
        payload_json={
            "node_id": node_id,
            "roster_entry_id": roster_entry_id,
            "worker_id": worker_id,
            "binding_locked": lock_binding,
            "created_worker_ids": created_worker_ids,
            "specialist_profile_id": getattr(specialist_instance, "profile_id", None),
            "specialist_instance_id": getattr(specialist_instance, "instance_id", None),
        },
    )

    return (
        jsonify(
            {
                "code": 200,
                "msg": "Worker recommendation accepted.",
                "data": {
                    "node_id": node_id,
                    "worker_id": worker_id,
                    "roster_entry_id": roster_entry_id,
                    "specialist_profile_id": getattr(specialist_instance, "profile_id", None),
                    "specialist_instance_id": getattr(specialist_instance, "instance_id", None),
                    "created_worker_ids": created_worker_ids,
                    "created_worker_count": len(created_worker_ids),
                    "run_updated": target_run_id > 0,
                    "run_id": target_run_id or None,
                    "team_roster": team_roster,
                    "plan": plan_data,
                },
            }
        ),
        200,
    )


@worker_bp.route("/bind_node", methods=["POST"])
def bind_node_worker_endpoint():
    payload = request.get_json(silent=True) or {}
    current_folder = str(payload.get("current_folder") or "").strip()
    node_id = str(payload.get("node_id") or "").strip()
    roster_entry_id = str(payload.get("roster_entry_id") or "").strip()
    raw_worker_id = payload.get("worker_id")
    try:
        worker_id = int(raw_worker_id or 0)
    except (TypeError, ValueError):
        worker_id = 0
    lock_binding = str(payload.get("binding_locked") or "true").strip().lower() not in {"0", "false", "no", "off"}

    if not current_folder:
        return jsonify({"code": 400, "msg": "current_folder is required"}), 400
    if not node_id:
        return jsonify({"code": 400, "msg": "node_id is required"}), 400
    if not roster_entry_id and worker_id <= 0:
        return jsonify({"code": 400, "msg": "roster_entry_id or worker_id is required"}), 400

    plan_data = load_plan_json(current_folder)
    if not isinstance(plan_data, dict):
        return jsonify({"code": 404, "msg": "Plan not found for current folder"}), 404

    try:
        run_id = int(payload.get("run_id") or 0)
    except (TypeError, ValueError):
        run_id = 0
    target_run_id, active_bundle = _load_active_run_bundle(current_folder, explicit_run_id=run_id)
    if target_run_id > 0 and isinstance(active_bundle, dict):
        bundle_run_state = str(((active_bundle.get("run") or {}).get("state") or "")).strip().upper()
        if bundle_run_state in {"READY", "RUNNING", "WAITING_APPROVAL", "PAUSED"}:
            bundle_nodes = active_bundle.get("nodes") if isinstance(active_bundle.get("nodes"), list) else []
            active_node = next(
                (
                    item
                    for item in bundle_nodes
                    if isinstance(item, dict) and str(item.get("id") or "").strip() == node_id
                ),
                None,
            )
            active_node_state = str((active_node or {}).get("state") or "").strip().upper()
            if active_node_state in {"RUNNING", "QUEUED", "WAITING_APPROVAL"}:
                return jsonify({"code": 409, "msg": "Cannot change binding while the task is running or queued"}), 409

    existing_plan = json.loads(json.dumps(plan_data))
    ensure_plan_worker_assignments(
        plan_data,
        existing_plan_data=existing_plan,
        db_session=None,
        skip_complexity_checks=True,
    )
    # Persist the normalized roster immediately so roster_entry_ids are stable
    # across subsequent calls (avoids UUID mismatch when IDs were just generated).
    save_plan_json(current_folder, plan_data)
    updated = assign_node_to_worker(
        plan_data,
        node_id=node_id,
        roster_entry_id=roster_entry_id or None,
        worker_id=(worker_id if worker_id > 0 else None),
        lock_binding=lock_binding,
    )
    if not updated:
        return jsonify({"code": 404, "msg": "Target node or recruited worker not found"}), 404

    save_plan_json(current_folder, plan_data)
    try:
        bound_node = next(
            (
                item
                for item in (plan_data.get("nodes") or [])
                if isinstance(item, dict) and str(item.get("id") or "").strip() == node_id
            ),
            None,
        )
        bound_worker_id = int((bound_node or {}).get("selected_worker_id") or worker_id or 0)
        bound_roster_entry_id = str(
            (bound_node or {}).get("selected_roster_entry_id") or roster_entry_id or ""
        ).strip()
        bound_worker = get_worker_record(bound_worker_id) if bound_worker_id > 0 else None
        if bound_worker is not None:
            ensure_legacy_worker_project_instance(
                project_path=current_folder,
                worker_record=bound_worker,
                roster_entry_id=bound_roster_entry_id or None,
                task_id=node_id,
            )
            refreshed_plan = load_plan_json(current_folder)
            if isinstance(refreshed_plan, dict):
                plan_data = refreshed_plan
    except Exception as specialist_err:
        log_warning("[Specialist] Failed to materialize node binding:", specialist_err)
    run_updated = sync_run_plan_bundle(
        current_folder,
        plan_data,
        run_id=(target_run_id if target_run_id > 0 else None),
        event_type="NODE_WORKER_BOUND",
        node_id=node_id,
        payload_json={
            "node_id": node_id,
            "roster_entry_id": roster_entry_id or None,
            "worker_id": worker_id if worker_id > 0 else None,
            "binding_locked": lock_binding,
        },
    ) if target_run_id > 0 else False

    try:
        from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

        _publish_plan_update(current_folder, plan_data)
    except Exception as pub_err:
        log_warning("[Worker] publish plan update failed:", pub_err)

    return (
        jsonify(
            {
                "code": 200,
                "msg": "Node worker binding updated.",
                "data": {
                    "node_id": node_id,
                    "plan": plan_data,
                    "run_updated": run_updated,
                    "run_id": target_run_id or None,
                },
            }
        ),
        200,
    )


@worker_bp.route("/delete_node", methods=["POST"])
def delete_plan_node_endpoint():
    payload = request.get_json(silent=True) or {}
    current_folder = str(payload.get("current_folder") or "").strip()
    node_id = str(payload.get("node_id") or "").strip()
    if not current_folder:
        return jsonify({"code": 400, "msg": "current_folder is required"}), 400
    if not node_id:
        return jsonify({"code": 400, "msg": "node_id is required"}), 400

    plan_data = load_plan_json(current_folder)
    if not isinstance(plan_data, dict):
        return jsonify({"code": 404, "msg": "Plan not found for current folder"}), 404

    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list):
        return jsonify({"code": 400, "msg": "Plan nodes are invalid"}), 400

    target_node = next(
        (
            item
            for item in nodes
            if isinstance(item, dict) and str(item.get("id") or "").strip() == node_id
        ),
        None,
    )
    if not isinstance(target_node, dict):
        return jsonify({"code": 404, "msg": "Target node not found"}), 404

    if target_node.get("type") == "execution_action" or target_node.get("execution_session_id"):
        return jsonify({"code": 409, "msg": "Use the task-bundles trash API to delete an Execution Action and its folder together."}), 409

    # Determine whether to block deletion based on live Bioflow run state.
    # Rules:
    #   - Node state RUNNING → always block (a background runner task is actively executing it).
    #   - Node state QUEUED/WAITING_APPROVAL → only block if the run is actively dispatching
    #     (READY/RUNNING/WAITING_APPROVAL). A PAUSED or terminal run will never dispatch new
    #     tasks, so QUEUED nodes are safe to delete.
    #   - plan.json hybrid_state is used only as a last-resort fallback when no live run
    #     data exists, because it can stay stale as RUNNING after a cancel/pause.
    active_run, active_bundle = _load_active_run_bundle(current_folder)
    bundle_run_state = ""
    live_node_state = ""
    if active_run > 0 and isinstance(active_bundle, dict):
        bundle_run_state = str(((active_bundle.get("run") or {}).get("state") or "")).strip().upper()
        bundle_nodes = active_bundle.get("nodes") if isinstance(active_bundle.get("nodes"), list) else []
        active_node = next(
            (
                item
                for item in bundle_nodes
                if isinstance(item, dict) and str(item.get("id") or "").strip() == node_id
            ),
            None,
        )
        live_node_state = str((active_node or {}).get("state") or "").strip().upper()

    run_is_actively_dispatching = bundle_run_state in {"READY", "RUNNING", "WAITING_APPROVAL"}

    if live_node_state == "RUNNING":
        # Node is being actively executed by the background runner — always block.
        return jsonify({"code": 409, "msg": "Cannot delete a running node"}), 409

    if live_node_state in {"QUEUED", "WAITING_APPROVAL"} and run_is_actively_dispatching:
        # Run is live and about to dispatch this node — block.
        return jsonify({"code": 409, "msg": "Cannot delete a queued node while the pipeline is running"}), 409

    # If no live run data, fall back to plan.json — but only when the run is active.
    if not live_node_state and run_is_actively_dispatching:
        runtime_state = str(target_node.get("hybrid_state") or "").strip().upper()
        plan_status = str(target_node.get("status") or "").strip().lower()
        if runtime_state in {"RUNNING", "QUEUED", "WAITING_APPROVAL"} or plan_status == "running":
            return jsonify({"code": 409, "msg": "Cannot delete a running or queued node"}), 409

    def _collect_node_paths(values: Any) -> list[str]:
        seen: set[str] = set()
        collected: list[str] = []
        for raw in values or []:
            normalized = _normalize_path_for_compare(str(raw or ""))
            if normalized and normalized not in seen:
                seen.add(normalized)
                collected.append(normalized)
        return collected

    # BFS: collect target node + all transitive downstream dependents.
    # We honor both explicit node dependencies and implicit file dependencies
    # (a node consuming another node's outputs).
    children_map: dict[str, set[str]] = {}
    output_to_producers: dict[str, set[str]] = {}
    for n in nodes:
        if not isinstance(n, dict):
            continue
        producer_id = str(n.get("id") or "").strip()
        if not producer_id:
            continue
        for dep in (n.get("dependencies") or []):
            dep_str = str(dep or "").strip()
            if dep_str:
                children_map.setdefault(dep_str, set()).add(producer_id)
        for output_path in _collect_node_paths(n.get("outputs") or []):
            output_to_producers.setdefault(output_path, set()).add(producer_id)

    for n in nodes:
        if not isinstance(n, dict):
            continue
        child_id = str(n.get("id") or "").strip()
        if not child_id:
            continue
        for input_path in _collect_node_paths(n.get("inputs") or []):
            for producer_id in output_to_producers.get(input_path, set()):
                if producer_id and producer_id != child_id:
                    children_map.setdefault(producer_id, set()).add(child_id)

    cascade_delete = (
        str(target_node.get("type") or "").strip().lower()
        != "execution_action"
    )
    to_delete: set[str] = {node_id}
    if cascade_delete:
        bfs_queue: list[str] = [node_id]
        while bfs_queue:
            curr = bfs_queue.pop(0)
            for child in children_map.get(curr, set()):
                if child and child not in to_delete:
                    to_delete.add(child)
                    bfs_queue.append(child)

    deleted_outputs: set[str] = set()
    deleted_nodes: list[dict[str, Any]] = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "").strip() in to_delete:
            deleted_nodes.append(json.loads(json.dumps(item)))
            deleted_outputs.update(_collect_node_paths(item.get("outputs") or []))

    trashed_output_dirs: list[str] = []
    for deleted_node in deleted_nodes:
        bundle = (
            deleted_node.get("output_bundle")
            if isinstance(deleted_node.get("output_bundle"), dict)
            else {}
        )
        candidate_output_dirs = [
            str(deleted_node.get("output_dir") or "").strip(),
            str(bundle.get("root_path") or "").strip(),
        ]
        try:
            trashed_output_dirs.extend(
                trash_task_outputs(
                    current_folder,
                    task_no=str(deleted_node.get("task_no") or "").strip(),
                    output_dirs=candidate_output_dirs,
                    action_id=str(deleted_node.get("action_id") or deleted_node.get("id") or "").strip(),
                )
            )
        except (OSError, ValueError) as trash_error:
            return jsonify({
                "code": 409,
                "msg": f"Task card was not deleted because its outputs could not be moved safely: {trash_error}",
            }), 409

    next_nodes: list[dict] = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "").strip() in to_delete:
            continue
        next_item = json.loads(json.dumps(item))
        deps = next_item.get("dependencies")
        if isinstance(deps, list):
            affected_dependencies = [
                str(dep or "").strip()
                for dep in deps
                if str(dep or "").strip() in to_delete
            ]
            if cascade_delete:
                next_item["dependencies"] = [
                    dep for dep in deps if str(dep or "").strip() not in to_delete
                ]
            elif affected_dependencies:
                next_item["needs_rerun"] = True
                next_item["dependency_status"] = "stale_upstream"
                next_item["stale_upstream_action_ids"] = affected_dependencies
        if deleted_outputs and cascade_delete:
            inputs = next_item.get("inputs")
            if isinstance(inputs, list):
                next_item["inputs"] = [
                    inp
                    for inp in inputs
                    if _normalize_path_for_compare(str(inp or "")) not in deleted_outputs
                ]
        next_nodes.append(next_item)

    plan_data["nodes"] = next_nodes
    save_plan_json(current_folder, plan_data)

    try:
        run_id = int(payload.get("run_id") or 0)
    except (TypeError, ValueError):
        run_id = 0

    target_run_id = 0
    if run_id > 0:
        target_run_id = run_id
    elif active_run > 0:
        target_run_id = active_run

    run_updated = sync_run_plan_bundle(
        current_folder,
        plan_data,
        run_id=(target_run_id if target_run_id > 0 else None),
        event_type="WORKFLOW_NODE_DELETED",
        node_id=node_id,
        payload_json={"node_id": node_id, "deleted_node_ids": sorted(to_delete)},
    ) if target_run_id > 0 else False

    try:
        from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

        _publish_plan_update(current_folder, plan_data)
    except Exception as pub_err:
        log_warning("[Worker] publish plan update failed:", pub_err)

    worker_chat_notices: list[dict[str, Any]] = []
    try:
        worker_chat_notices = _notify_worker_chats_task_deleted(current_folder, deleted_nodes)
    except Exception as notice_err:
        log_warning("[Worker Chat] task deletion notice failed:", notice_err)

    return (
        jsonify(
            {
                "code": 200,
                "msg": "Node deleted.",
                "data": {
                    "node_id": node_id,
                    "deleted_node_ids": sorted(to_delete),
                    "plan": plan_data,
                    "run_updated": run_updated,
                    "run_id": target_run_id or None,
                    "worker_chat_notices": worker_chat_notices,
                    "trashed_output_dirs": sorted(set(trashed_output_dirs)),
                },
            }
        ),
        200,
    )


@worker_bp.route("/log/stream", methods=["GET"])
def worker_log_stream():
    folder = request.args.get("folder", "")
    include_all = request.args.get("all", "").strip() == "1"

    def generate():
        if redis_client is None:
            yield "data: " + json.dumps({"type": "error", "message": "Redis unavailable"}) + "\n\n"
            return

        pubsub = redis_client.pubsub()
        pubsub.subscribe(WORKER_LOG_CHANNEL)
        log_info("[Worker Log SSE] Client connected, folder:", folder, "all=", include_all)

        connected_msg = {
            "type": "connected",
            "folder": folder,
            "all": include_all,
            "timestamp": int(time.time() * 1000),
        }
        yield "data: " + json.dumps(connected_msg) + "\n\n"

        try:
            for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    data = json.loads(message.get("data"))
                except json.JSONDecodeError:
                    continue

                if not include_all and folder and data.get("folder") != folder:
                    continue

                yield "data: " + json.dumps(data) + "\n\n"
        except GeneratorExit:
            log_info("[Worker Log SSE] Client disconnected, folder:", folder)
        except Exception as e:
            log_warning("[Worker Log SSE] Stream error:", e)
            yield "data: " + json.dumps({"type": "error", "message": str(e)}) + "\n\n"
        finally:
            try:
                pubsub.unsubscribe(WORKER_LOG_CHANNEL)
                pubsub.close()
            except Exception:
                pass

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@worker_bp.route("/runtime_status", methods=["GET"])
def worker_runtime_status_endpoint():
    redis_ok = False
    if redis_client is not None:
        try:
            redis_client.ping()
            redis_ok = True
        except Exception:
            redis_ok = False

    stats = ContainerManager.worker_container_stats()
    system_resources = ContainerManager.system_resource_stats()
    try:
        worker_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
        openai_configured = bool(worker_route.get("has_api_key"))
        worker_model_name = str(worker_route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini").strip() or "gpt-5-mini"
    except Exception:
        openai_configured = False
        worker_model_name = str(CONFIG.openai_model_worker or "gpt-5-mini").strip() or "gpt-5-mini"
    return (
        jsonify(
            {
                "code": 200,
                "msg": "ok",
                "data": {
                    "docker": stats,
                    "system_resources": system_resources,
                    "redis_ok": redis_ok,
                    "openai_configured": openai_configured,
                    "worker_model": worker_model_name,
                },
            }
        ),
        200,
    )


@worker_bp.route("/docker/images", methods=["GET"])
def list_worker_docker_images_endpoint():
    """List local Docker image tags that can be selected as worker runtime overrides."""
    limit = _coerce_request_int(request.args.get("limit"), 500, min_value=1, max_value=1000)
    images = ContainerManager.list_local_image_tags(limit=limit)
    return jsonify({"code": 200, "msg": "ok", "data": images}), 200


@worker_bp.route("/docker/base-image", methods=["GET"])
def worker_base_image_status_endpoint():
    """Return whether the default worker base image is available."""
    status = ContainerManager.worker_base_image_status()
    return jsonify({"code": 200, "msg": "ok", "data": status}), 200


@worker_bp.route("/docker/base-image/build", methods=["POST"])
def build_worker_base_image_endpoint():
    """Admin-triggered build for the default worker base image."""
    result = ContainerManager.build_worker_base_image(project_base_dir=PROJECT_BASE_DIR)
    status_code = 200 if result.get("success") else 500
    return jsonify({"code": status_code, "msg": result.get("msg") or ("ok" if result.get("success") else "failed"), "data": result}), status_code


@worker_bp.route("/validate_task", methods=["POST"])
def validate_worker_task_endpoint():
    payload = request.get_json(silent=True) or {}
    result = validate_worker_task_payload(payload)
    return jsonify({"code": 200, "msg": "ok", "data": result}), 200


def _capture_saved_specialist_environment(
    *,
    project_path: str,
    specialist_instance: Any,
    image_tag: str,
    actor_id: str,
    reason: str,
    resolved_packages: list[dict[str, Any]] | None = None,
) -> tuple[Any, str | None, str | None]:
    """Bind a committed image through the immutable package lifecycle.

    Instances created before Package System metadata existed can still carry
    incomplete package observations.  They retain the launch-compatible image
    pointer and surface a migration warning instead of losing a valid snapshot.
    """
    try:
        environment, updated = specialist_system.create_package_environment(
            project_path=project_path,
            instance_id=specialist_instance.instance_id,
            actor_id=actor_id,
            image_ref=image_tag,
            reason=reason,
            activate=True,
            resolved_packages=resolved_packages,
        )
        return updated, environment.environment_version_id, None
    except (KeyError, PackageEnvironmentCaptureError) as exc:
        updated = specialist_system.instances.update_environment_version(
            project_path=project_path,
            instance_id=specialist_instance.instance_id,
            environment_version_id=image_tag,
        )
        return updated, None, str(exc)


@worker_bp.route("/save", methods=["POST"])
def save_worker_endpoint():
    data = request.get_json(silent=True) or {}
    worker_id = _coerce_request_int(data.get("worker_id"), 0, min_value=0)
    save_type = str(data.get("save_type", "snapshot")).strip().lower()
    requested_output_dir = str(
        data.get("output_dir")
        or data.get("current_folder")
        or data.get("folder")
        or ""
    ).strip() or None

    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "Missing or invalid worker_id"}), 400

    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404

    try:
        if save_type == "snapshot":
            global_management = (
                str(data.get("management_scope") or "").strip().lower()
                == "specialist-global"
            )
            snapshot_work_dir = (
                _resolve_specialist_management_work_dir(worker_id)
                if global_management
                else _resolve_train_work_dir(requested_output_dir)
            )
            try:
                os.makedirs(snapshot_work_dir, exist_ok=True)
            except Exception:
                pass
            roster_entry_id = (
                ""
                if global_management
                else str(data.get("roster_entry_id") or "").strip()
            )
            try:
                gateway_command = _prepare_gateway_package_command(
                    payload=(
                        _specialist_management_gateway_payload(data)
                        if global_management
                        else data
                    ),
                    current_folder=snapshot_work_dir,
                    worker_record=worker,
                    worker_id=worker_id,
                    roster_entry_id=roster_entry_id,
                    mode="package-manager",
                    action="snapshot",
                )
            except Exception as gateway_err:
                return _gateway_route_error(gateway_err)
            specialist_instance_id = str(
                gateway_command.binding.specialist_instance_id or ""
            ).strip()
            specialist_instance = None
            if specialist_instance_id:
                specialist_instance, _container = _start_gateway_bound_container(
                    current_folder=snapshot_work_dir,
                    worker_record=worker,
                    worker_id=worker_id,
                    specialist_instance_id=specialist_instance_id,
                )
            memory_bundle = export_worker_memory_bundle(worker_db_id=worker.id, include_workspace_notes=True)
            image_tag = ContainerManager.save_worker_image(
                worker.id,
                worker.worker_name,
                memory_bundle=memory_bundle,
                host_work_dir=snapshot_work_dir,
                custom_image_id=(
                    str(getattr(specialist_instance, "environment_version_id", "") or "").strip()
                    or str(worker.docker_image_id or "").strip()
                    or None
                ),
                versioned=(specialist_instance is not None),
                container_name_override=(
                    str(getattr(specialist_instance, "container_name", "") or "").strip()
                    or None
                ),
                image_repository_override=(
                    f"biolab_specialist_{specialist_instance.instance_id}"
                    if specialist_instance is not None
                    else None
                ),
            )
            if not image_tag:
                try:
                    detail = ContainerManager.last_worker_commit_error()
                except Exception:
                    detail = ""
                msg = "Docker commit failed." + (f" {detail}" if detail else "")
                return jsonify({"code": 500, "msg": msg, "detail": detail}), 500
            if specialist_instance is not None:
                specialist_instance, package_environment_id, package_environment_warning = (
                    _capture_saved_specialist_environment(
                        project_path=snapshot_work_dir,
                        specialist_instance=specialist_instance,
                        image_tag=image_tag,
                        actor_id="worker-save",
                        reason="Full Specialist environment snapshot",
                    )
                )
                try:
                    specialist_system.clear_project_environment_modified(
                        project_path=snapshot_work_dir,
                        instance_id=specialist_instance.instance_id,
                    )
                except Exception as clear_err:
                    # The committed image is already durable. A stale dirty
                    # marker must not turn a successful snapshot into failure;
                    # the next status reconciliation can clear it.
                    log_warning(
                        "[Specialist] Snapshot saved but environment dirty marker could not be cleared:",
                        clear_err,
                    )
                if global_management:
                    # Manage Specialist publishes the committed image as the reusable
                    # Profile's latest environment. Project instances remain pinned
                    # until their user explicitly applies this version.
                    update_worker_snapshot_metadata(int(worker.id), image_tag)
                    updated_worker = (
                        update_worker_record(
                            int(worker.id),
                            is_saved=True,
                            docker_image_id=image_tag,
                        )
                        or worker
                    )
                else:
                    updated_worker = update_worker_record(int(worker.id), is_saved=True) or worker
            else:
                package_environment_id = None
                package_environment_warning = None
                updated_worker = update_worker_record(
                    int(worker.id),
                    is_saved=True,
                    docker_image_id=image_tag,
                ) or worker
                update_worker_snapshot_metadata(int(worker.id), image_tag)
            response_data = {
                "worker_id": int(worker.id),
                "image_id": image_tag,
                "environment_version_id": image_tag,
                "package_environment_version_id": package_environment_id,
                "package_environment_warning": package_environment_warning,
                "worker": _build_saved_worker_card(int(worker.id), updated_worker),
            }
            _attach_gateway_response_metadata(response_data, gateway_command)
            return (
                jsonify(
                    {
                        "code": 200,
                        "msg": "Full Environment Snapshot saved!",
                        "image_id": image_tag,
                        "data": response_data,
                    }
                ),
                200,
            )

        return jsonify({"code": 400, "msg": "Invalid save_type"}), 400
    except ValueError as e:
        return jsonify({"code": 400, "msg": str(e)}), 400
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)}), 500


@worker_bp.route("/runtime-dependencies/image-promotion", methods=["POST"])
def promote_runtime_dependency_image_endpoint():
    data = request.get_json(silent=True) or {}
    folder = str(data.get("current_folder") or data.get("folder") or "").strip()
    task_id = str(data.get("task_id") or "").strip()
    decision = str(data.get("decision") or "save").strip().lower()
    worker_id = _coerce_request_int(data.get("worker_id"), 0, min_value=0)
    if not folder or not task_id:
        return jsonify({"code": 400, "msg": "current_folder and task_id are required"}), 400
    if decision not in {"save", "skip"}:
        return jsonify({"code": 400, "msg": "decision must be save or skip"}), 400

    plan = _load_plan_for_folder(folder)
    node = next(
        (
            row
            for row in ((plan or {}).get("nodes") or [])
            if isinstance(row, dict) and str(row.get("id") or "").strip() == task_id
        ),
        None,
    )
    if not isinstance(node, dict):
        return jsonify({"code": 404, "msg": "Task node not found"}), 404
    setup = node.get("runtime_dependency_setup") if isinstance(node.get("runtime_dependency_setup"), dict) else {}
    promotion = setup.get("image_promotion") if isinstance(setup.get("image_promotion"), dict) else {}
    if not setup or not isinstance(setup.get("installed_packages"), list) or not setup.get("installed_packages"):
        return jsonify({"code": 409, "msg": "This task did not install packages that require image promotion."}), 409
    node_status = str(node.get("status") or "").strip().lower()
    if node_status not in {"success", "succeeded", "done", "completed"}:
        return jsonify({"code": 409, "msg": "The task must finish successfully before saving its Worker image."}), 409
    expected_worker_id = int(setup.get("worker_id") or node.get("selected_worker_id") or 0)
    if worker_id <= 0:
        worker_id = expected_worker_id
    if worker_id <= 0 or (expected_worker_id > 0 and worker_id != expected_worker_id):
        return jsonify({"code": 409, "msg": "Worker binding changed; image promotion was not applied."}), 409

    current_status = str(promotion.get("status") or "pending").strip().lower()
    if current_status in {"saved", "skipped"}:
        return jsonify(
            {
                "code": 200,
                "msg": "Image promotion already resolved.",
                "data": {"decision": current_status, "plan": plan, "image_id": promotion.get("image_id")},
            }
        ), 200

    now_ms = int(time.time() * 1000)
    if decision == "skip":
        updated_setup = {
            **setup,
            "image_promotion": {
                **promotion,
                "status": "skipped",
                "resolved_at": now_ms,
            },
        }
        updated_plan = _persist_runtime_dependency_setup(
            current_folder=folder,
            task_id=task_id,
            setup=updated_setup,
            capability_preflight=node.get("capability_preflight") if isinstance(node.get("capability_preflight"), dict) else None,
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Worker image was not saved.",
                "data": {"decision": "skipped", "plan": updated_plan},
            }
        ), 200

    worker = get_worker_record(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    roster_entry_id = str(
        node.get("selected_roster_entry_id")
        or setup.get("roster_entry_id")
        or ""
    ).strip()
    package_command_payload = {
        **data,
        "task_id": task_id,
        "specialist_profile_id": (
            node.get("selected_specialist_profile_id")
            or setup.get("specialist_profile_id")
        ),
        "specialist_instance_id": (
            node.get("selected_specialist_instance_id")
            or setup.get("specialist_instance_id")
        ),
    }
    try:
        gateway_command = _prepare_gateway_package_command(
            payload=package_command_payload,
            current_folder=folder,
            worker_record=worker,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            mode="package-manager",
            action="image_promotion",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    specialist_instance_id = str(
        gateway_command.binding.specialist_instance_id or ""
    ).strip()
    specialist_instance = None
    if specialist_instance_id:
        try:
            specialist_instance, _container = _start_gateway_bound_container(
                current_folder=folder,
                worker_record=worker,
                worker_id=worker_id,
                specialist_instance_id=specialist_instance_id,
            )
        except Exception as exc:
            log_warning("[PackageManager] Specialist container start failed:", exc)
            response_data = {"reason": str(exc)}
            _attach_gateway_response_metadata(response_data, gateway_command)
            return jsonify(
                {
                    "code": 500,
                    "msg": "Specialist container could not be started for image promotion.",
                    "data": response_data,
                }
            ), 500
    saving_setup = {
        **setup,
        "image_promotion": {
            **promotion,
            "status": "saving",
            "started_at": now_ms,
        },
    }
    _persist_runtime_dependency_setup(
        current_folder=folder,
        task_id=task_id,
        setup=saving_setup,
        capability_preflight=node.get("capability_preflight") if isinstance(node.get("capability_preflight"), dict) else None,
    )
    memory_bundle = export_worker_memory_bundle(worker_db_id=worker.id, include_workspace_notes=True)
    image_tag = ContainerManager.save_worker_image(
        worker.id,
        worker.worker_name,
        memory_bundle=memory_bundle,
        host_work_dir=folder,
        custom_image_id=(
            str(getattr(specialist_instance, "environment_version_id", "") or "").strip()
            or str(worker.docker_image_id or "").strip()
            or None
        ),
        versioned=True,
        container_name_override=(
            str(getattr(specialist_instance, "container_name", "") or "").strip()
            or None
        ),
        image_repository_override=(
            f"biolab_specialist_{specialist_instance.instance_id}"
            if specialist_instance is not None
            else None
        ),
    )
    if not image_tag:
        detail = ContainerManager.last_worker_commit_error()
        failed_setup = {
            **setup,
            "image_promotion": {
                **promotion,
                "status": "failed",
                "failed_at": int(time.time() * 1000),
                "error": detail or "Docker commit failed.",
            },
        }
        _persist_runtime_dependency_setup(
            current_folder=folder,
            task_id=task_id,
            setup=failed_setup,
            capability_preflight=node.get("capability_preflight") if isinstance(node.get("capability_preflight"), dict) else None,
        )
        return jsonify({"code": 500, "msg": "Docker commit failed.", "detail": detail}), 500

    if specialist_instance is not None:
        specialist_instance, package_environment_id, package_environment_warning = (
            _capture_saved_specialist_environment(
                project_path=folder,
                specialist_instance=specialist_instance,
                image_tag=image_tag,
                actor_id="runtime-dependency-promotion",
                reason=f"Packages promoted after task {task_id}",
                resolved_packages=setup.get("installed_packages"),
            )
        )
        updated_worker = update_worker_record(worker_id, is_saved=True) or worker
    else:
        package_environment_id = None
        package_environment_warning = None
        updated_worker = update_worker_record(
            worker_id,
            is_saved=True,
            docker_image_id=image_tag,
        ) or worker
        update_worker_snapshot_metadata(worker_id, image_tag)
    saved_setup = {
        **setup,
        "image_promotion": {
            **promotion,
            "status": "saved",
            "image_id": image_tag,
            "specialist_instance_id": specialist_instance_id or None,
            "package_environment_version_id": package_environment_id,
            "package_environment_warning": package_environment_warning,
            "resolved_at": int(time.time() * 1000),
        },
    }
    updated_plan = _persist_runtime_dependency_setup(
        current_folder=folder,
        task_id=task_id,
        setup=saved_setup,
        capability_preflight=node.get("capability_preflight") if isinstance(node.get("capability_preflight"), dict) else None,
    )
    response_data = {
        "decision": "saved",
        "image_id": image_tag,
        "package_environment_version_id": package_environment_id,
        "package_environment_warning": package_environment_warning,
        "plan": updated_plan,
        "worker": _build_saved_worker_card(worker_id, updated_worker),
    }
    _attach_gateway_response_metadata(response_data, gateway_command)
    return jsonify(
        {
            "code": 200,
            "msg": "Worker environment saved as a new image version.",
            "data": response_data,
        }
    ), 200


def _build_saved_worker_card(
    worker_id: int,
    fallback_worker=None,
) -> dict[str, Any] | None:
    """Return a fresh WorkerCenter card after save/update flows.

    Long-running save endpoints update snapshot metadata outside the
    normal /saved CRUD path. Returning the same card payload lets BioLab and
    WorkerCenter refresh UI state without a second list request.
    """
    try:
        safe_worker_id = int(worker_id or 0)
    except Exception:
        safe_worker_id = 0
    if safe_worker_id <= 0:
        return None
    worker = get_worker_record(safe_worker_id) or fallback_worker
    if not worker:
        return None
    return _serialize_saved_worker(worker)


def _coerce_request_bool(value: Any, default: bool = False) -> bool:
    """Parse JSON/query booleans consistently for WorkerCenter endpoints."""
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value) if math.isfinite(float(value)) else bool(default)
    text = str(value).strip().lower()
    if text in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "f", "no", "n", "off"}:
        return False
    return bool(default)


def _coerce_request_int(
    value: Any,
    default: int = 0,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """Parse JSON/query integers without letting malformed UI input 500 endpoints."""
    if value is None:
        number = int(default)
    elif isinstance(value, bool):
        number = int(value)
    elif isinstance(value, (int, float)):
        try:
            number = int(value) if math.isfinite(float(value)) else int(default)
        except OverflowError:
            number = int(default)
    else:
        try:
            parsed = float(str(value).strip())
            number = int(parsed) if math.isfinite(parsed) else int(default)
        except (TypeError, ValueError, OverflowError):
            number = int(default)
    if min_value is not None:
        number = max(int(min_value), number)
    if max_value is not None:
        number = min(int(max_value), number)
    return number


def _coerce_worker_stat_count(stats: dict[str, Any], key: str) -> int:
    """Return a safe non-negative WorkerCenter count from registry stats."""
    if not isinstance(stats, dict):
        return 0
    return _coerce_request_int(stats.get(key), 0, min_value=0)


def _serialize_saved_worker(
    worker,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the WorkerCenter card payload for a saved worker record."""
    wid = int(worker.id)
    stats = stats if isinstance(stats, dict) else get_worker_stats(wid)
    docker_image_id = str(worker.docker_image_id or "").strip() or None
    snapshot_available = ContainerManager.image_exists(docker_image_id) if docker_image_id else False
    snapshot_status = "available" if snapshot_available else ("missing" if docker_image_id else "none")
    snapshot_meta = latest_worker_snapshot_metadata(wid)
    return {
        "id": wid,
        "worker_name": worker.worker_name,
        "worker_type": worker.worker_type,
        "persona_prompt": worker.persona_prompt,
        "is_saved": bool(worker.is_saved),
        "created_at": worker.created_at.isoformat() if worker.created_at else None,
        "docker_image_id": docker_image_id,
        "has_snapshot": snapshot_available,
        "snapshot_status": snapshot_status,
        "snapshot_image_recorded": bool(docker_image_id),
        "snapshot_saved_at": snapshot_meta.get("saved_at"),
        "packages_count": _coerce_worker_stat_count(stats, "packages_count"),
        "experience_pack_entries_count": _coerce_worker_stat_count(stats, "experience_pack_entries_count"),
        "skill_cards_count": _coerce_worker_stat_count(stats, "skill_cards_count"),
        "local_skills_count": _coerce_worker_stat_count(stats, "local_skills_count"),
    }


def _serialize_worker_local_skill(row: dict[str, Any]) -> dict[str, Any]:
    """Return the WorkerCenter payload for one local skill record."""
    source = row.get("source") if isinstance(row.get("source"), dict) else {}
    manifest = row.get("manifest") if isinstance(row.get("manifest"), dict) else {}
    binding = row.get("binding") if isinstance(row.get("binding"), dict) else {}
    source_kind = str(source.get("kind") or source.get("source_type") or "").strip()
    is_builtin = bool(manifest.get("builtin") or binding.get("builtin") or str(row.get("type") or "").strip().lower() == "builtin" or source_kind.startswith("builtin"))
    return {
        "id": str(row.get("id") or "").strip(),
        "display_name": str(row.get("display_name") or row.get("id") or "").strip(),
        "description": str(row.get("description") or "").strip(),
        "category": str(row.get("category") or "").strip(),
        "enabled": _coerce_request_bool(row.get("enabled"), True),
        "visible_to_worker": _coerce_request_bool(row.get("visible_to_worker"), True),
        "prompt_markdown": str(row.get("prompt_markdown") or "").strip(),
        "examples_markdown": str(row.get("examples_markdown") or "").strip(),
        "triggers": row.get("triggers") if isinstance(row.get("triggers"), dict) else {},
        "environment": row.get("environment") if isinstance(row.get("environment"), dict) else {},
        "input_contract": row.get("input_contract") if isinstance(row.get("input_contract"), dict) else {},
        "output_contract": row.get("output_contract") if isinstance(row.get("output_contract"), dict) else {},
        "maturity": str(row.get("maturity") or "validated").strip().lower() or "validated",
        "binding": binding,
        "skill_markdown": str(row.get("skill_markdown") or "").strip(),
        "manifest": manifest,
        "state": row.get("state") if isinstance(row.get("state"), dict) else {},
        "lock": row.get("lock") if isinstance(row.get("lock"), dict) else {},
        "source_kind": source_kind or None,
        "is_builtin": is_builtin,
        "source_slug": str(source.get("slug") or "").strip() or None,
        "version": str(source.get("version") or "").strip() or None,
        "repo_url": str(source.get("repo_url") or "").strip() or None,
        "ref": str(source.get("ref") or "").strip() or None,
        "package_name": str(source.get("package_name") or "").strip() or None,
        "language_hint": str(source.get("language_hint") or "").strip() or None,
        "skill_dir": str(row.get("skill_dir") or "").strip() or None,
    }

@worker_bp.route("/saved", methods=["POST"])
def create_saved_worker_endpoint():
    data = request.get_json(silent=True) or {}
    worker_name = str(data.get("worker_name") or "").strip()
    worker_type = str(data.get("worker_type") or "").strip()
    persona_prompt = str(data.get("persona_prompt") or "").strip()
    if not worker_name:
        return jsonify({"code": 400, "msg": "worker_name is required"}), 400
    if not worker_type:
        return jsonify({"code": 400, "msg": "worker_type is required"}), 400
    if not persona_prompt:
        persona_prompt = f"You are a helpful expert worker for {worker_type}. Be precise, safe, and explain your work clearly."

    worker = create_worker_record(
        worker_name=worker_name[:160],
        worker_type=worker_type[:120],
        persona_prompt=persona_prompt[:8000],
        is_saved=_coerce_request_bool(data.get("is_saved"), True),
        docker_image_id=(str(data.get("docker_image_id") or "").strip()[:200] or None),
    )
    return jsonify({
        "code": 200,
        "msg": "Worker created.",
        "data": _serialize_saved_worker(worker),
    }), 200


@worker_bp.route("/saved", methods=["GET"])
def list_saved_workers_endpoint():
    saved_only = _coerce_request_bool(request.args.get("saved_only"), True)
    query_text = str(request.args.get("q") or "").strip()
    limit = _coerce_request_int(request.args.get("limit"), 100, min_value=1, max_value=500)

    # WorkerCenter should be fast and only needs explicitly saved workers or
    # snapshot-backed workers. Use service-level saved filtering but skip the
    # optional per-worker skills-dir scan; otherwise WSL bind mounts can make
    # the page appear stuck. Asking the registry for a wider window prevents
    # older saved workers from disappearing behind many recent transient ones.
    workers = list_worker_records(
        saved_only=saved_only,
        include_local_skills_for_saved=False,
        query_text=query_text,
        limit=max(limit, 5000 if saved_only else limit),
    )[:limit]
    if not workers:
        return jsonify({"code": 200, "msg": "ok", "data": []}), 200

    worker_ids = [int(worker.id) for worker in workers]
    stats_map = get_worker_stats_map(worker_ids)
    data = [
        _serialize_saved_worker(
            worker,
            stats_map.get(int(worker.id)),
        )
        for worker in workers
    ]

    return jsonify({"code": 200, "msg": "ok", "data": data}), 200


@worker_bp.route("/saved/<int:worker_id>", methods=["PATCH"])
def update_saved_worker_endpoint(worker_id: int):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404

    data = request.get_json(silent=True) or {}
    fields: dict[str, Any] = {}
    if "worker_name" in data:
        worker_name = str(data.get("worker_name") or "").strip()
        if not worker_name:
            return jsonify({"code": 400, "msg": "worker_name cannot be empty"}), 400
        fields["worker_name"] = worker_name[:160]
    if "worker_type" in data:
        worker_type = str(data.get("worker_type") or "").strip()
        if not worker_type:
            return jsonify({"code": 400, "msg": "worker_type cannot be empty"}), 400
        fields["worker_type"] = worker_type[:120]
    if "persona_prompt" in data:
        fields["persona_prompt"] = str(data.get("persona_prompt") or "").strip()[:8000]
    if "is_saved" in data:
        fields["is_saved"] = _coerce_request_bool(data.get("is_saved"), False)
    if "docker_image_id" in data:
        docker_image_id = str(data.get("docker_image_id") or "").strip()
        fields["docker_image_id"] = docker_image_id[:200] or None

    if not fields:
        return jsonify({"code": 400, "msg": "No editable fields provided"}), 400

    updated = update_worker_record(worker_id, **fields) or worker
    return jsonify({
        "code": 200,
        "msg": "Worker updated.",
        "data": _serialize_saved_worker(updated),
    }), 200


@worker_bp.route("/saved/<int:worker_id>", methods=["DELETE"])
def delete_saved_worker_endpoint(worker_id: int):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404

    remove_snapshot = _coerce_request_bool(request.args.get("remove_snapshot"), True)
    removed_image = False
    image_error = None

    try:
        # Remove runtime container first so the worker can no longer be reused accidentally.
        try:
            ContainerManager.stop_worker(worker_id)
        except Exception as stop_err:
            log_warning("[Worker] stop_worker before delete failed:", stop_err)

        if remove_snapshot and str(worker.docker_image_id or "").strip():
            removed_image = ContainerManager.remove_image(str(worker.docker_image_id or ""))
            if not removed_image:
                image_error = f"Failed to remove image: {worker.docker_image_id}"


        delete_worker_record(worker_id)

        return (
            jsonify(
                {
                    "code": 200,
                    "msg": "Worker deleted.",
                    "data": {
                        "worker_id": worker_id,
                        "removed_snapshot": bool(removed_image),
                        "image_error": image_error,
                    },
                }
            ),
            200,
        )
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)}), 500


@worker_bp.route("/saved/<int:worker_id>/skills", methods=["GET"])
def list_saved_worker_skills_endpoint(worker_id: int):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    if (
        str(getattr(worker, "worker_type", "") or "").strip() == "ai_chat_assistant"
        or str(getattr(worker, "worker_name", "") or "").strip() == "AI Chat Assistant"
    ):
        try:
            from backend.services.aichat.aichat_worker_service import ensure_default_ai_chat_worker

            ensure_default_ai_chat_worker()
        except Exception:
            pass
    rows = list_worker_local_skills(worker_id)
    data = [_serialize_worker_local_skill(row) for row in rows]
    return jsonify({"code": 200, "msg": "ok", "data": data}), 200


@worker_bp.route("/saved/<int:worker_id>/skills", methods=["POST"])
def create_saved_worker_skill_endpoint(worker_id: int):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    source_type = str(payload.get("source_type") or payload.get("kind") or "manual").strip().lower()
    if source_type in {"clawhub", "clawhub_skill", "clawdhub"}:
        result = import_clawhub_skill_for_worker(
            worker_id=worker_id,
            slug=str(
                payload.get("slug")
                or payload.get("skill_slug")
                or payload.get("url")
                or payload.get("link")
                or payload.get("install_command")
                or payload.get("prompt")
                or payload.get("clawhub_ref")
                or ""
            ).strip(),
            version=str(payload.get("version") or "").strip() or None,
            tag=str(payload.get("tag") or "latest").strip() or "latest",
            base_url=str(payload.get("base_url") or "").strip() or None,
            skill_name=str(payload.get("skill_name") or payload.get("display_name") or "").strip() or None,
        )
    else:
        source_payload = payload.get("source") if isinstance(payload.get("source"), dict) else {}
        source_payload = {
            **source_payload,
            "kind": source_payload.get("kind") or "manual_skill_md",
            "source_type": source_payload.get("source_type") or "manual",
            "original_format": source_payload.get("original_format") or "agentskill",
        }
        result = save_agent_skill_markdown_for_worker(
            worker_id=worker_id,
            skill_markdown=str(payload.get("skill_markdown") or payload.get("SKILL.md") or "").strip(),
            skill_name=str(payload.get("skill_name") or payload.get("display_name") or "").strip() or None,
            source_payload=source_payload,
        )
    if not isinstance(result, dict) or not result.get("ok"):
        return jsonify({"code": 400, "msg": str((result or {}).get("msg") or "Failed to create worker skill")}), 400
    return jsonify({"code": 200, "msg": "Worker skill created", "data": _serialize_worker_local_skill(result)}), 200


@worker_bp.route("/saved/<int:worker_id>/skill-runs", methods=["GET"])
def list_saved_worker_skill_runs_endpoint(worker_id: int):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    raw_limit = request.args.get("limit", "100")
    try:
        limit = max(1, min(int(raw_limit), 5000))
    except Exception:
        limit = 100
    rows = list_worker_skill_runs(worker_id, limit=limit)
    return jsonify({"code": 200, "msg": "ok", "data": rows}), 200


@worker_bp.route("/saved/<int:worker_id>/skills/<skill_id>", methods=["PATCH"])
def update_saved_worker_skill_endpoint(worker_id: int, skill_id: str):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    if not str(skill_id or "").strip():
        return jsonify({"code": 400, "msg": "skill_id is required"}), 400
    payload = request.get_json(silent=True) or {}
    updated = update_worker_local_skill(
        worker_id=worker_id,
        skill_id=skill_id,
        display_name=(str(payload.get("display_name") or "").strip() if "display_name" in payload else None),
        description=(str(payload.get("description") or "").strip() if "description" in payload else None),
        prompt_markdown=(str(payload.get("prompt_markdown") or "") if "prompt_markdown" in payload else None),
        examples_markdown=(str(payload.get("examples_markdown") or "") if "examples_markdown" in payload else None),
        category=(str(payload.get("category") or "").strip() if "category" in payload else None),
        triggers=(payload.get("triggers") if isinstance(payload.get("triggers"), dict) else None),
        environment=(payload.get("environment") if isinstance(payload.get("environment"), dict) else None),
        input_contract=(payload.get("input_contract") if isinstance(payload.get("input_contract"), dict) else None),
        output_contract=(payload.get("output_contract") if isinstance(payload.get("output_contract"), dict) else None),
        maturity=(str(payload.get("maturity") or "").strip() if "maturity" in payload else None),
        enabled=(_coerce_request_bool(payload.get("enabled"), True) if "enabled" in payload else None),
        visible_to_worker=(
            _coerce_request_bool(payload.get("visible_to_worker"), True) if "visible_to_worker" in payload else None
        ),
    )
    if not isinstance(updated, dict):
        return jsonify({"code": 404, "msg": "Worker local skill not found"}), 404
    data = _serialize_worker_local_skill(updated)
    return jsonify({"code": 200, "msg": "Worker local skill updated", "data": data}), 200


@worker_bp.route("/saved/<int:worker_id>/skills/<skill_id>", methods=["DELETE"])
def delete_saved_worker_skill_endpoint(worker_id: int, skill_id: str):
    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    if not str(skill_id or "").strip():
        return jsonify({"code": 400, "msg": "skill_id is required"}), 400
    ok = delete_worker_local_skill(worker_id=worker_id, skill_id=skill_id)
    if not ok:
        return jsonify({"code": 404, "msg": "Worker local skill not found"}), 404
    return jsonify({"code": 200, "msg": "Worker local skill deleted"}), 200


def _load_worker_or_none(worker_id: int):
    return get_worker_record(worker_id)


@worker_bp.route("/<int:worker_id>/memory/packages", methods=["GET"])
def list_worker_packages_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404

    limit = _coerce_request_int(request.args.get("limit"), 100, min_value=1, max_value=500)

    rows = list_package_profiles(worker_db_id=worker_id, limit=limit)
    data = [
        {
            "id": row.id,
            "worker_id": row.worker_db_id,
            "name": row.package_name,
            "type": row.package_type,
            "version": row.version_installed,
            "source": row.source,
            "install_count": int(row.install_count or 0),
            "usage_count": 0,
            "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else None,
        }
        for row in rows
    ]
    return jsonify({"code": 200, "msg": "ok", "data": data}), 200


@worker_bp.route("/<int:worker_id>/memory/experience-pack", methods=["GET"])
def get_worker_experience_pack_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    include_legacy = _coerce_request_bool(request.args.get("include_legacy_cards"), True)
    content = read_experience_pack(worker_db_id=worker_id, include_legacy_cards=include_legacy)
    return jsonify({
        "code": 200,
        "msg": "ok",
        "data": {
            "worker_id": worker_id,
            "filename": "MEMORY.md",
            "content": content,
        },
    }), 200


@worker_bp.route("/<int:worker_id>/memory/experience-pack", methods=["PUT", "POST"])
def update_worker_experience_pack_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    mode = str(payload.get("mode") or ("append" if request.method == "POST" else "replace")).strip().lower()
    if mode == "append":
        title = str(payload.get("title") or "Experience note").strip()
        body = str(payload.get("body") or payload.get("content") or "").strip()
        source = str(payload.get("source") or "manual").strip() or "manual"
        if not body:
            return jsonify({"code": 400, "msg": "body/content required"}), 400
        content = append_experience_pack_entry(worker_db_id=worker_id, title=title, body=body, source=source)
    else:
        content = str(payload.get("content") or "")
        if not content.strip():
            return jsonify({"code": 400, "msg": "content required"}), 400
        content = write_experience_pack(worker_db_id=worker_id, content=content)
    return jsonify({
        "code": 200,
        "msg": "Experience pack updated",
        "data": {"worker_id": worker_id, "filename": "MEMORY.md", "content": content},
    }), 200


@worker_bp.route("/<int:worker_id>/memory/tool-notes", methods=["GET"])
def get_worker_tool_notes_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    content = read_tool_notes(worker_db_id=worker_id)
    return jsonify({
        "code": 200,
        "msg": "ok",
        "data": {
            "worker_id": worker_id,
            "filename": "TOOLS.md",
            "content": content,
        },
    }), 200


@worker_bp.route("/<int:worker_id>/memory/tool-notes", methods=["PUT", "POST"])
def update_worker_tool_notes_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    content = str(payload.get("content") or "")
    if not content.strip():
        return jsonify({"code": 400, "msg": "content required"}), 400
    content = write_tool_notes(worker_db_id=worker_id, content=content)
    return jsonify({
        "code": 200,
        "msg": "Tool notes updated",
        "data": {"worker_id": worker_id, "filename": "TOOLS.md", "content": content},
    }), 200


def _worker_workspace_error_response(exc: Exception):
    if isinstance(exc, FileNotFoundError):
        return jsonify({"code": 404, "msg": str(exc)}), 404
    if isinstance(exc, FileExistsError):
        return jsonify({"code": 409, "msg": str(exc)}), 409
    if isinstance(exc, UnicodeError):
        return jsonify({"code": 415, "msg": str(exc)}), 415
    if isinstance(exc, (ValueError, IsADirectoryError, NotADirectoryError)):
        return jsonify({"code": 400, "msg": str(exc)}), 400
    current_app.logger.exception("Specialist workspace operation failed")
    return jsonify({"code": 500, "msg": "Specialist workspace operation failed"}), 500


@worker_bp.route("/<int:worker_id>/workspace/files", methods=["GET"])
def list_worker_workspace_files_endpoint(worker_id: int):
    try:
        data = list_worker_workspace_directory(
            worker_db_id=worker_id,
            relative_path=str(request.args.get("relative_path") or ""),
        )
        return jsonify({"code": 200, "msg": "ok", "data": data}), 200
    except Exception as exc:
        return _worker_workspace_error_response(exc)


@worker_bp.route("/<int:worker_id>/workspace/file", methods=["GET", "PUT"])
def worker_workspace_file_endpoint(worker_id: int):
    try:
        if request.method == "GET":
            relative_path = str(request.args.get("relative_path") or "")
            data = read_worker_workspace_file(worker_db_id=worker_id, relative_path=relative_path)
        else:
            payload = request.get_json(silent=True) or {}
            if "content" not in payload:
                return jsonify({"code": 400, "msg": "content is required"}), 400
            data = write_worker_workspace_file(
                worker_db_id=worker_id,
                relative_path=str(payload.get("relative_path") or ""),
                content=str(payload.get("content") or ""),
            )
        return jsonify({"code": 200, "msg": "Workspace file saved" if request.method == "PUT" else "ok", "data": data}), 200
    except Exception as exc:
        return _worker_workspace_error_response(exc)


@worker_bp.route("/<int:worker_id>/workspace/entries", methods=["POST"])
def create_worker_workspace_entry_endpoint(worker_id: int):
    payload = request.get_json(silent=True) or {}
    try:
        data = create_worker_workspace_entry(
            worker_db_id=worker_id,
            parent_path=str(payload.get("parent_path") or ""),
            name=str(payload.get("name") or ""),
            kind=str(payload.get("kind") or "file"),
            content=str(payload.get("content") or ""),
        )
        return jsonify({"code": 200, "msg": "Workspace entry created", "data": data}), 200
    except Exception as exc:
        return _worker_workspace_error_response(exc)


@worker_bp.route("/<int:worker_id>/workspace/entry", methods=["PATCH", "DELETE"])
def mutate_worker_workspace_entry_endpoint(worker_id: int):
    payload = request.get_json(silent=True) or {}
    try:
        if request.method == "PATCH":
            data = rename_worker_workspace_entry(
                worker_db_id=worker_id,
                relative_path=str(payload.get("relative_path") or ""),
                new_name=str(payload.get("new_name") or ""),
            )
            msg = "Workspace entry renamed"
        else:
            relative_path = str(payload.get("relative_path") or request.args.get("relative_path") or "")
            data = delete_worker_workspace_entry(worker_db_id=worker_id, relative_path=relative_path)
            msg = "Workspace entry deleted"
        return jsonify({"code": 200, "msg": msg, "data": data}), 200
    except Exception as exc:
        return _worker_workspace_error_response(exc)


@worker_bp.route("/<int:worker_id>/workspace/attachments", methods=["POST"])
def upload_worker_workspace_attachment_endpoint(worker_id: int):
    """Store one Manage Specialist attachment under /workspace/media."""

    uploaded = request.files.get("file")
    if uploaded is None:
        return jsonify({"code": 400, "msg": "file is required"}), 400
    try:
        attachment = save_worker_attachment(
            worker_db_id=worker_id,
            file_storage=uploaded,
        )
        return jsonify({
            "code": 200,
            "msg": "Attachment uploaded",
            "data": {"attachment": attachment},
        }), 200
    except Exception as exc:
        return _worker_workspace_error_response(exc)


@worker_bp.route("/<int:worker_id>/workspace/attachments/content", methods=["GET"])
def serve_worker_workspace_attachment_endpoint(worker_id: int):
    relative_path = str(request.args.get("path") or "").strip()
    if not relative_path:
        return jsonify({"code": 400, "msg": "path is required"}), 400
    try:
        attachment_path = resolve_worker_attachment_file(
            worker_db_id=worker_id,
            relative_path=relative_path,
        )
        return send_file(
            attachment_path,
            as_attachment=False,
            download_name=attachment_path.name,
        )
    except Exception as exc:
        return _worker_workspace_error_response(exc)


def _skill_card_payload(row) -> dict[str, Any]:
    return {
        "id": row.id,
        "worker_id": row.worker_db_id,
        "skill_type": row.skill_type,
        "title": row.title,
        "summary": row.summary,
        "source_kind": row.source_kind,
        "source_ref": row.source_ref,
        "workflow_run_id": row.workflow_run_id,
        "project_path": row.project_path,
        "inputs": row.inputs_json or [],
        "steps": row.steps_json or [],
        "code_template": row.code_template,
        "recommended_packages": row.recommended_packages_json or [],
        "outputs": row.outputs_json or [],
        "pitfalls": row.pitfalls_json or [],
        "triggers": row.triggers_json or {},
        "environment": row.environment_json or {},
        "input_contract": row.input_contract_json or {},
        "output_contract": row.output_contract_json or {},
        "judgment_markdown": row.judgment_markdown,
        "maturity": row.maturity,
        "status": row.status,
        "score": row.score,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _normalize_string_list(value: Any, limit: int = 100) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()][:limit]
    if isinstance(value, str):
        return [line.strip(" -\t") for line in value.splitlines() if line.strip(" -\t")][:limit]
    return []


@worker_bp.route("/<int:worker_id>/memory/skill-cards", methods=["GET"])
def list_worker_skill_cards_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    limit = _coerce_request_int(request.args.get("limit"), 50, min_value=1, max_value=500)
    skill_type = str(request.args.get("type") or "").strip() or None
    status = str(request.args.get("status") or "").strip() or None
    rows = list_skill_cards(worker_db_id=worker_id, limit=limit, skill_type=skill_type, status=status)
    return jsonify({"code": 200, "msg": "ok", "data": [_skill_card_payload(row) for row in rows]}), 200


@worker_bp.route("/<int:worker_id>/memory/skill-cards", methods=["POST"])
def create_worker_skill_card_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "").strip()
    if not title:
        return jsonify({"code": 400, "msg": "title required"}), 400
    row = create_skill_card(
        worker_db_id=worker_id,
        skill_type=str(payload.get("skill_type") or payload.get("type") or "analysis"),
        title=title,
        summary=str(payload.get("summary") or ""),
        source_kind=str(payload.get("source_kind") or "manual"),
        source_ref=payload.get("source_ref"),
        workflow_run_id=payload.get("workflow_run_id"),
        project_path=payload.get("project_path"),
        inputs=_normalize_string_list(payload.get("inputs")),
        steps=_normalize_string_list(payload.get("steps"), 200),
        code_template=payload.get("code_template"),
        recommended_packages=_normalize_string_list(payload.get("recommended_packages")),
        outputs=_normalize_string_list(payload.get("outputs")),
        pitfalls=_normalize_string_list(payload.get("pitfalls")),
        triggers=payload.get("triggers") if isinstance(payload.get("triggers"), dict) else {},
        environment=payload.get("environment") if isinstance(payload.get("environment"), dict) else {},
        input_contract=payload.get("input_contract") if isinstance(payload.get("input_contract"), dict) else {},
        output_contract=payload.get("output_contract") if isinstance(payload.get("output_contract"), dict) else {},
        judgment_markdown=str(payload.get("judgment_markdown") or ""),
        maturity=str(payload.get("maturity") or "draft"),
        status=str(payload.get("status") or "draft"),
        score=(float(payload["score"]) if payload.get("score") is not None else None),
    )
    if row is None:
        return jsonify({"code": 500, "msg": "Failed to create skill card"}), 500
    return jsonify({"code": 200, "msg": "Skill card created", "data": _skill_card_payload(row)}), 200


@worker_bp.route("/<int:worker_id>/memory/skill-cards/<int:skill_card_id>", methods=["PATCH"])
def update_worker_skill_card_endpoint(worker_id: int, skill_card_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    fields: dict[str, Any] = {}
    for key in ("skill_type", "title", "summary", "source_kind", "source_ref", "workflow_run_id", "project_path", "code_template", "status", "score", "judgment_markdown", "maturity"):
        if key in payload:
            fields[key] = payload.get(key)
    for key in ("triggers", "environment", "input_contract", "output_contract"):
        if key in payload:
            fields[key] = payload.get(key) if isinstance(payload.get(key), dict) else {}
    for key in ("inputs", "steps", "recommended_packages", "outputs", "pitfalls"):
        if key in payload:
            fields[key] = _normalize_string_list(payload.get(key), 200 if key == "steps" else 100)
    row = update_skill_card(worker_db_id=worker_id, skill_card_id=skill_card_id, **fields)
    if row is None:
        return jsonify({"code": 404, "msg": "Skill card not found"}), 404
    return jsonify({"code": 200, "msg": "Skill card updated", "data": _skill_card_payload(row)}), 200


@worker_bp.route("/<int:worker_id>/memory/skill-cards/<int:skill_card_id>", methods=["DELETE"])
def delete_worker_skill_card_endpoint(worker_id: int, skill_card_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    ok = delete_skill_card(worker_db_id=worker_id, skill_card_id=skill_card_id)
    if not ok:
        return jsonify({"code": 404, "msg": "Skill card not found"}), 404
    return jsonify({"code": 200, "msg": "Skill card deleted"}), 200


@worker_bp.route("/<int:worker_id>/memory/skill-cards/<int:skill_card_id>/promote", methods=["POST"])
def promote_worker_skill_card_endpoint(worker_id: int, skill_card_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    record = promote_skill_card_to_local_skill(worker_db_id=worker_id, skill_card_id=skill_card_id)
    if record is None:
        return jsonify({"code": 404, "msg": "Skill card not found"}), 404
    return jsonify({"code": 200, "msg": "Skill card promoted to local skill", "data": record}), 200


def _guess_skill_type_from_text(text: str, fallback: str = "analysis") -> str:
    low = str(text or "").lower()
    if any(key in low for key in ("plot", "figure", "chart", "绘图", "图", "matplotlib", "seaborn", "hist", "heatmap", "umap", "pca", "volcano")):
        return "plot"
    if any(key in low for key in ("report", "报告", "summary")):
        return "report"
    return fallback


def _derive_skill_card_from_workflow_run(worker_id: int, run_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    from backend.models import WorkflowArtifactModel, WorkflowNodeRunModel, WorkflowRunModel

    run = db.session.get(WorkflowRunModel, int(run_id))
    if run is None:
        raise ValueError("Workflow run not found")
    node_rows = (
        db.session.query(WorkflowNodeRunModel)
        .filter_by(run_id=int(run_id))
        .order_by(WorkflowNodeRunModel.id.asc())
        .all()
    )
    artifact_rows = (
        db.session.query(WorkflowArtifactModel)
        .filter_by(run_id=int(run_id))
        .order_by(WorkflowArtifactModel.id.asc())
        .all()
    )
    steps: list[str] = []
    packages: set[str] = set()
    outputs: list[str] = []
    pitfalls: list[str] = []
    for node in node_rows:
        node_id = str(getattr(node, "node_id", "") or "node").strip()
        state = str(getattr(node, "state", "") or "").strip()
        out = getattr(node, "outputs_json", None) or {}
        ins = getattr(node, "inputs_json", None) or {}
        summary_bits = []
        if isinstance(ins, dict) and ins:
            goal = ins.get("goal") or ins.get("instruction") or ins.get("task")
            if goal:
                summary_bits.append(str(goal)[:160])
        if isinstance(out, dict):
            for key in ("summary", "analysis_summary", "report", "message"):
                if out.get(key):
                    summary_bits.append(str(out.get(key))[:180])
                    break
            for key in ("packages", "package_refs", "recommended_packages"):
                vals = out.get(key)
                if isinstance(vals, list):
                    packages.update(str(x).strip() for x in vals if str(x).strip())
        if getattr(node, "error_message", None):
            pitfalls.append(f"{node_id}: {str(node.error_message)[:200]}")
        steps.append(f"{node_id}: {state or 'DONE'}" + (f" — {'; '.join(summary_bits[:2])}" if summary_bits else ""))
    for art in artifact_rows:
        path = str(getattr(art, "path", "") or "").strip()
        if path:
            outputs.append(path)
    text_seed = " ".join(steps + outputs)
    title = str(payload.get("title") or "").strip() or f"Workflow {run_id} reusable analysis flow"
    summary = str(payload.get("summary") or "").strip() or f"Reusable workflow distilled from run {run_id} ({str(getattr(run, 'state', '') or 'unknown')})."
    skill_type = str(payload.get("skill_type") or payload.get("type") or "").strip() or _guess_skill_type_from_text(text_seed, "analysis")
    return {
        "skill_type": skill_type,
        "title": title,
        "summary": summary,
        "source_kind": "workflow",
        "source_ref": f"workflow_run:{run_id}",
        "workflow_run_id": int(run_id),
        "project_path": str(getattr(run, "project_path", "") or "").strip() or None,
        "inputs": _normalize_string_list(payload.get("inputs")) or [f"Project path: {getattr(run, 'project_path', '')}"],
        "steps": _normalize_string_list(payload.get("steps"), 200) or steps,
        "code_template": str(payload.get("code_template") or "").strip() or None,
        "recommended_packages": _normalize_string_list(payload.get("recommended_packages")) or sorted(packages),
        "outputs": _normalize_string_list(payload.get("outputs")) or outputs[:100],
        "pitfalls": _normalize_string_list(payload.get("pitfalls")) or pitfalls[:50],
        "status": str(payload.get("status") or "draft"),
        "score": payload.get("score"),
    }


@worker_bp.route("/<int:worker_id>/memory/skill-cards/from-workflow/<int:run_id>", methods=["POST"])
def create_skill_card_from_workflow_endpoint(worker_id: int, run_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    try:
        draft = _derive_skill_card_from_workflow_run(worker_id, run_id, payload)
        row = create_skill_card(worker_db_id=worker_id, **draft)
    except Exception as exc:
        return jsonify({"code": 400, "msg": f"Failed to derive workflow skill card: {exc}"}), 400
    if row is None:
        return jsonify({"code": 500, "msg": "Failed to create skill card"}), 500
    return jsonify({"code": 200, "msg": "Workflow promoted to skill card draft", "data": _skill_card_payload(row)}), 200


@worker_bp.route("/<int:worker_id>/memory/skill-cards/from-plot", methods=["POST"])
def create_plot_skill_card_endpoint(worker_id: int):
    worker = _load_worker_or_none(worker_id)
    if worker is None:
        return jsonify({"code": 404, "msg": "Worker not found"}), 404
    payload = request.get_json(silent=True) or {}
    image_path = str(payload.get("image_path") or payload.get("path") or payload.get("source_ref") or "").strip()
    code_template = str(payload.get("code_template") or payload.get("generated_code") or "").strip()
    title = str(payload.get("title") or "").strip() or (f"Plot recipe: {Path(image_path).stem}" if image_path else "Plot recipe")
    summary = str(payload.get("summary") or "").strip() or "Reusable plotting recipe distilled from an image artifact or generated plotting code."
    row = create_skill_card(
        worker_db_id=worker_id,
        skill_type="plot",
        title=title,
        summary=summary,
        source_kind="plot_artifact",
        source_ref=image_path or None,
        project_path=payload.get("project_path"),
        inputs=_normalize_string_list(payload.get("inputs")),
        steps=_normalize_string_list(payload.get("steps"), 200) or ["Prepare plotting dataframe", "Apply the recorded style choices", "Render figure", "Save figure artifact and include it in the report"],
        code_template=code_template or None,
        recommended_packages=_normalize_string_list(payload.get("recommended_packages")) or (["matplotlib"] if code_template or image_path else []),
        outputs=_normalize_string_list(payload.get("outputs")) or ([image_path] if image_path else []),
        pitfalls=_normalize_string_list(payload.get("pitfalls")),
        status=str(payload.get("status") or "draft"),
        score=(float(payload["score"]) if payload.get("score") is not None else None),
    )
    if row is None:
        return jsonify({"code": 500, "msg": "Failed to create plot skill card"}), 500
    return jsonify({"code": 200, "msg": "Plot skill card created", "data": _skill_card_payload(row)}), 200


def _to_openai_worker_chat_history(
    messages: list[dict],
    limit: int = 18,
    *,
    project_path: str = "",
) -> list[dict]:
    if not isinstance(messages, list):
        return []
    try:
        safe_limit = int(limit)
    except Exception:
        safe_limit = 18
    if safe_limit <= 0:
        return []
    sliced = messages[-min(safe_limit, 64) :]
    converted: list[dict] = []
    last_user_index = max(
        (
            index
            for index, item in enumerate(sliced)
            if isinstance(item, dict)
            and str(item.get("role") or "").strip().lower() in {"boss", "user"}
        ),
        default=-1,
    )
    for item_index, item in enumerate(sliced):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if role in {"boss", "user"} and content.startswith("[Task Node]"):
            continue
        analysis_summary = str(item.get("analysis_summary") or "").strip()
        code = str(item.get("code") or "").strip()
        code_filename = str(item.get("code_filename") or "").strip()
        code_language = _normalize_worker_chat_code_language(item.get("code_language") or "")
        parts: list[str] = []
        if content:
            parts.append(content)
        if analysis_summary:
            parts.append(f"[analysis]\n{analysis_summary}")
        if code:
            header = f"[code {code_filename}]" if code_filename else "[code]"
            parts.append(f"{header}\n```{code_language}\n{code}\n```")
        merged_content = "\n\n".join(part for part in parts if part).strip()
        if not merged_content:
            continue
        if role == "worker":
            converted.append({"role": "assistant", "content": merged_content})
        elif role in {"boss", "user"}:
            attachments = item.get("attachments") if isinstance(item.get("attachments"), list) else []
            converted.append({
                "role": "user",
                "content": build_model_user_content(
                    text=merged_content,
                    attachments=attachments,
                    project_path=project_path,
                    hydrate=bool(project_path and item_index == last_user_index),
                ),
            })
    return converted


def _build_worker_chat_response_data(
    worker_message: dict[str, Any],
    *,
    worker_type: str,
    worker_id: int = 0,
    roster_entry_id: str = "",
    worker_name: str = "",
    context_tokens: dict[str, int] | None = None,
    execution_session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the shared WorkerChat API reply envelope consistently."""
    safe_worker_id = max(0, int(worker_id or 0))
    safe_roster_entry_id = str(roster_entry_id or "").strip()
    return {
        **(worker_message if isinstance(worker_message, dict) else {}),
        "worker_scope_key": _resolve_worker_scope_key(
            worker_type,
            worker_id=safe_worker_id,
            roster_entry_id=safe_roster_entry_id,
        ),
        "roster_entry_id": safe_roster_entry_id or None,
        "worker_id": safe_worker_id if safe_worker_id > 0 else None,
        "worker_name": str(worker_name or "").strip() or None,
        "context_tokens": context_tokens,
        "execution_session": execution_session,
    }


def _is_execution_action_confirmation_text(message: str) -> bool:
    compact = re.sub(
        r"[\s,，。.!！?？:：;；、]+",
        "",
        str(message or "").strip().lower(),
    )
    return compact in {
        "确认",
        "确认执行",
        "同意执行",
        "confirm",
        "confirmed",
        "approve",
    }


def _build_worker_chat_fallback_response_data(
    *,
    fallback_content: str,
    user_message: dict[str, Any],
    folder: str,
    worker_type: str,
    worker_name: str,
    worker_id: int,
    roster_entry_id: str,
    persona_prompt: str,
    task_text: str,
    script_text: str,
    skill_playbook: str,
    project_awareness_text: str = "",
    include_execution_session: bool = True,
    specialist_instance_id: str | None = None,
) -> dict[str, Any]:
    """Append and render WorkerChat provider/config fallback replies consistently."""
    worker_message = {
        "id": f"worker_{int(time.time() * 1000)}",
        "role": "worker",
        "content": str(fallback_content or "").strip() or "Worker chat is unavailable right now.",
        "timestamp": int(time.time() * 1000),
    }
    _append_worker_chat_message(
        folder,
        worker_type,
        worker_message,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    system_prompt = _build_worker_chat_system_prompt(
        worker_name=worker_name,
        worker_type=worker_type,
        worker_id=worker_id,
        persona_prompt=persona_prompt,
        folder=folder,
        task_text=task_text,
        script_text=script_text,
        skill_playbook=skill_playbook,
        project_awareness_text=project_awareness_text,
        specialist_instance_id=specialist_instance_id or "",
    )
    _persist_worker_chat_system_prompt_snapshot(
        folder=folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
        system_prompt=system_prompt,
    )
    fallback_context_tokens = _build_worker_chat_context_tokens(
        system_prompt=system_prompt,
        model_messages=_to_openai_worker_chat_history(
            [user_message, worker_message],
            limit=_get_worker_chat_short_term_turns(),
        ),
    )
    execution_session = None
    if include_execution_session:
        summary_kwargs: dict[str, Any] = {"worker_id": worker_id}
        if specialist_instance_id:
            summary_kwargs["specialist_instance_id"] = specialist_instance_id
        execution_session = _get_latest_execution_session_summary_for_worker(
            folder,
            **summary_kwargs,
        )
    return _build_worker_chat_response_data(
        worker_message,
        worker_type=worker_type,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
        worker_name=worker_name,
        context_tokens=fallback_context_tokens,
        execution_session=execution_session,
    )


@worker_bp.route("/chat/history", methods=["GET"])
def worker_chat_history_endpoint():
    args = _get_worker_chat_request_args()
    folder = args["folder"]
    worker_type = args["worker_type"]
    worker_name = args["worker_name"]
    worker_id = args["worker_id"]
    roster_entry_id = args["roster_entry_id"]
    if not folder or not worker_type:
        return jsonify({"code": 400, "msg": "Missing folder or worker_type"}), 400

    worker_record, _persona_prompt, resolved_roster_entry_id = _resolve_worker_persona_for_chat(
        current_folder=folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    if worker_record is not None:
        worker_id = int(getattr(worker_record, "id", worker_id) or worker_id or 0)
        worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() or worker_name
    plan_data = _load_plan_for_folder(folder)
    resolved_roster = _find_team_roster_entry(
        plan_data,
        worker_id=worker_id,
        worker_type=worker_type,
        worker_name=worker_name,
        roster_entry_id=(resolved_roster_entry_id or roster_entry_id),
    )
    specialist_instance_id = str(
        (resolved_roster or {}).get("specialist_instance_id") or ""
    ).strip()
    _schedule_worker_chat_container_mount_check(
        folder=folder,
        worker_record=worker_record,
        worker_id=worker_id,
        specialist_instance_id=specialist_instance_id or None,
    )
    assigned_tasks = _collect_worker_assigned_tasks(
        plan_data,
        worker_type,
        worker_id=worker_id,
        roster_entry_id=(resolved_roster_entry_id or roster_entry_id),
        max_items=15,
    )
    chat_messages = _load_worker_chat_messages_with_fallback(
        folder,
        worker_type,
        worker_id=worker_id,
        roster_entry_id=(resolved_roster_entry_id or roster_entry_id),
        limit=50,
    )
    # Chat history is a read model, not an Execution Action snapshot. Persisted
    # assistant rows may contain a complete execution_action (including every
    # Tool Call/result), which made opening the drawer transfer and parse the
    # same large Action state a second time. Keep only fields rendered by the
    # chat UI; the canonical Action API owns task/runtime details.
    chat_message_fields = {
        "id",
        "role",
        "content",
        "timestamp",
        "message_type",
        "runtime_stage",
        "analysis_summary",
        "code",
        "code_filename",
        "code_language",
        "quick_exec",
        "chat_run_id",
        "chat_run_status",
    }
    compact_chat_messages = [
        {key: value for key, value in message.items() if key in chat_message_fields}
        for message in chat_messages
        if isinstance(message, dict)
    ]
    active_chat_run = specialist_chat_run_service.find_active(
        folder,
        conversation_id=_specialist_chat_conversation_id(
            {
                "worker_id": worker_id,
                "roster_entry_id": resolved_roster_entry_id or roster_entry_id,
            }
        ),
    )
    return (
        jsonify(
            {
                "code": 200,
                "msg": "ok",
                "data": {
                    "messages": compact_chat_messages,
                    "assigned_tasks": assigned_tasks,
                    "script_snippet": "",
                    "worker_scope_key": _resolve_worker_scope_key(
                        worker_type,
                        worker_id=worker_id,
                        roster_entry_id=(resolved_roster_entry_id or roster_entry_id),
                    ),
                    "roster_entry_id": (resolved_roster_entry_id or roster_entry_id or None),
                    "specialist_instance_id": specialist_instance_id or None,
                    "worker_id": worker_id if worker_id > 0 else None,
                    "worker_name": worker_name or None,
                    "context_tokens": None,
                    "execution_session": None,
                    "active_chat_run": (
                        _specialist_chat_run_public(active_chat_run)
                        if isinstance(active_chat_run, dict)
                        else None
                    ),
                },
            }
        ),
        200,
    )


@worker_bp.route("/chat/clear", methods=["POST"])
def worker_chat_clear_endpoint():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"code": 400, "msg": "A JSON object is required"}), 400
    try:
        return _clear_worker_chat(payload)
    except Exception:
        error_id = uuid.uuid4().hex[:12]
        current_app.logger.exception("Specialist chat clear failed [%s]", error_id)
        return jsonify({
            "code": 500,
            "msg": "Could not finish clearing Specialist chat. Reload the conversation to check "
                   "its current state; see backend logs for reference " + error_id + ".",
        }), 500


def _clear_worker_chat(payload):
    args = _get_worker_chat_payload_args(payload)
    folder = args["folder"]
    worker_type = args["worker_type"]
    worker_name = args["worker_name"]
    worker_id = args["worker_id"]
    roster_entry_id = args["roster_entry_id"]
    if not folder or not worker_type:
        return jsonify({"code": 400, "msg": "Missing folder or worker_type"}), 400

    worker_record, _persona_prompt, resolved_roster_entry_id = _resolve_worker_persona_for_chat(
        current_folder=folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    if worker_record is not None:
        worker_id = int(getattr(worker_record, "id", worker_id) or worker_id or 0)
        worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() or worker_name
    effective_roster_entry_id = resolved_roster_entry_id or roster_entry_id
    try:
        gateway_command = _prepare_gateway_chat_command(
            payload=payload,
            folder=folder,
            worker_id=worker_id,
            worker_name=worker_name,
            worker_type=worker_type,
            roster_entry_id=effective_roster_entry_id,
            action="clear",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    worker_id = int(gateway_command.binding.worker_id or worker_id or 0)
    worker_name = str(gateway_command.binding.worker_name or worker_name or "").strip()
    worker_type = str(gateway_command.binding.worker_type or worker_type or "").strip()
    effective_roster_entry_id = str(
        gateway_command.binding.roster_entry_id or effective_roster_entry_id or ""
    ).strip()
    active_run = specialist_chat_run_service.find_active(
        folder, conversation_id=_specialist_chat_conversation_id({
            "worker_id": worker_id, "roster_entry_id": effective_roster_entry_id,
        }),
    )
    if active_run:
        return jsonify({"code": 409, "msg": "Stop the active Specialist reply before clearing chat."}), 409
    from backend.services.mapcore.binding import resolve
    bound = resolve(folder)
    if bound:
        from backend.services.session.mapcore_session_store import SessionStore
        try:
            SessionStore(bound).reset_chat(
                gateway_command.binding.session_id,
                gateway_command.binding.specialist_instance_id,
                'chat-results:' + (effective_roster_entry_id or str(worker_id)),
            )
        except ValueError:
            return jsonify({
                "code": 409,
                "msg": "The Specialist chat identity could not be verified. "
                       "No chat history was deleted. Refresh the project team and reopen the conversation.",
            }), 409
    clear_result = _clear_worker_chat_messages_with_fallback(
        folder,
        worker_type,
        worker_id=worker_id,
        roster_entry_id=effective_roster_entry_id,
    )
    if clear_result.get("cleanup_errors"):
        return jsonify({
            "code": 500,
            "msg": "Chat clearing was incomplete because some history files or cache entries "
                   "could not be removed. Reload the conversation and check the backend logs.",
            "data": clear_result,
        }), 500

    response_data = {
        **clear_result,
        "messages": [],
        "worker_scope_key": _resolve_worker_scope_key(
            worker_type,
            worker_id=worker_id,
            roster_entry_id=effective_roster_entry_id,
        ),
        "roster_entry_id": effective_roster_entry_id or None,
        "worker_id": worker_id if worker_id > 0 else None,
        "worker_name": worker_name or None,
    }
    _attach_gateway_response_metadata(response_data, gateway_command)
    return jsonify({
        "code": 200,
        "msg": "ok",
        "data": response_data,
    }), 200


@worker_bp.route("/project-map/draft", methods=["POST"])
def worker_project_map_draft_endpoint():
    """Generate an editable Specialist draft without mutating Observer state."""

    payload = request.get_json(silent=True) or {}
    folder = _normalize_execution_session_folder(
        str(
            payload.get("project_path")
            or payload.get("current_folder")
            or payload.get("folder")
            or ""
        ).strip()
    )
    specialist_instance_id = str(
        payload.get("specialist_instance_id") or ""
    ).strip()
    if not folder or not specialist_instance_id:
        return jsonify(
            {
                "code": 400,
                "msg": "project_path and specialist_instance_id are required",
            }
        ), 400

    try:
        specialist = specialist_system.get_instance(
            project_path=folder,
            instance_id=specialist_instance_id,
        )
    except KeyError as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400

    worker_id = max(0, int(getattr(specialist, "legacy_worker_id", 0) or 0))
    worker_type = str(
        getattr(specialist, "specialist_type", "") or "Specialist"
    ).strip()
    worker_name = str(
        getattr(specialist, "specialist_name", "") or "Specialist"
    ).strip()
    roster_entry_id = str(
        getattr(specialist, "roster_entry_id", "") or ""
    ).strip()
    persona_prompt = str(
        getattr(specialist, "persona_prompt", "") or ""
    ).strip()
    try:
        current_map = _specialist_project_map_snapshot(
            project_path=folder,
            specialist_instance_id=specialist_instance_id,
        )
        plan_data = _load_plan_for_folder(folder)
        project_context = _build_worker_project_awareness_with_files(
            folder,
            plan_data,
        )
        latest_session = _get_latest_execution_session_summary_for_worker(
            folder,
            worker_id=worker_id,
            specialist_instance_id=specialist_instance_id,
        )
        chat_messages = _load_worker_chat_messages_with_fallback(
            folder,
            worker_type,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            limit=50,
        )
        llm_route = resolve_openai_route(
            "worker",
            fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"),
        )
        if not llm_route.get("has_api_key"):
            return jsonify(
                {
                    "code": 503,
                    "msg": "Worker AI provider has no API key configured.",
                }
            ), 503
        draft = _generate_worker_project_map_draft(
            client=llm_route["client"],
            model_name=str(
                llm_route.get("model")
                or CONFIG.openai_model_worker
                or "gpt-5-mini"
            ).strip(),
            project_path=folder,
            specialist_name=worker_name,
            specialist_type=worker_type,
            persona_prompt=persona_prompt,
            current_map=current_map,
            project_context=project_context,
            latest_execution_session=latest_session,
            chat_messages=chat_messages,
            user_request=str(payload.get("instruction") or "").strip(),
        )
        return jsonify(
            {
                "code": 200,
                "msg": "Project Map draft generated.",
                "data": {
                    "project_map": draft,
                    "expected_map_version": int(
                        current_map.get("map_version") or 0
                    ),
                    "specialist_instance_id": specialist_instance_id,
                    "saved": False,
                },
            }
        ), 200
    except Exception as exc:
        log_warning("[ProjectMap] Failed to generate AI draft:", exc)
        return jsonify(
            {
                "code": 502,
                "msg": f"Project Map draft generation failed: {exc}",
            }
        ), 502


def _specialist_chat_conversation_id(payload: dict[str, Any]) -> str:
    roster_entry_id = str(
        payload.get("selected_roster_entry_id")
        or payload.get("roster_entry_id")
        or ""
    ).strip()
    try:
        worker_id = max(0, int(payload.get("worker_id") or 0))
    except (TypeError, ValueError):
        worker_id = 0
    explicit = str(payload.get("conversation_id") or "").strip()
    if explicit:
        return explicit
    # Worker ID is available before Gateway binding and remains stable after
    # roster resolution. Using it as the canonical local Chat Run key prevents
    # a drawer reopen from losing the active Run merely because the first send
    # did not yet know its roster_entry_id.
    if worker_id > 0:
        return f"specialist:worker:{worker_id}"
    if roster_entry_id:
        return f"specialist:roster:{roster_entry_id}"
    return "specialist:unbound"


def _specialist_chat_run_public(run: dict[str, Any]) -> dict[str, Any]:
    return {
        key: run.get(key)
        for key in (
            "run_id",
            "conversation_id",
            "gateway_session_id",
            "specialist_instance_id",
            "worker_id",
            "worker_type",
            "worker_name",
            "roster_entry_id",
            "status",
            "partial_content",
            "activity",
            "result",
            "error",
            "abort_reason",
            "abort_requested_at",
            "request_attachments",
            "created_at",
            "started_at",
            "finished_at",
            "updated_at",
        )
    }


def _persist_aborted_specialist_chat_message(
    project_path: str,
    run_id: str,
) -> dict[str, Any]:
    run = specialist_chat_run_service.get(project_path, run_id)
    if run.get("partial_message_persisted"):
        return run
    partial = str(run.get("partial_content") or "").strip()
    content = f"{partial}\n\n[Response stopped]" if partial else "The current response was stopped."
    _append_worker_chat_message(
        project_path,
        str(run.get("worker_type") or "Specialist"),
        {
            "id": f"worker_{run_id}",
            "role": "worker",
            "content": content,
            "timestamp": int(time.time() * 1000),
            "message_type": "chat",
            "chat_run_id": run_id,
            "chat_run_status": "aborted",
        },
        worker_id=max(0, int(run.get("worker_id") or 0)),
        roster_entry_id=str(run.get("roster_entry_id") or "").strip(),
    )
    return specialist_chat_run_service.mark_partial_message_persisted(
        project_path,
        run_id,
    )


def _execute_specialist_chat_run(
    app: Any,
    *,
    project_path: str,
    run_id: str,
    payload: dict[str, Any],
) -> None:
    try:
        with app.app_context():
            if specialist_chat_run_service.is_cancel_requested(run_id):
                raise SpecialistChatRunAborted(run_id)
            with app.test_request_context(
                "/api/worker/chat/send",
                method="POST",
                json={**payload, "_chat_run_id": run_id},
            ):
                route_result = worker_chat_send_endpoint()
            response = route_result[0] if isinstance(route_result, tuple) else route_result
            status_code = (
                int(route_result[1])
                if isinstance(route_result, tuple) and len(route_result) > 1
                else int(getattr(response, "status_code", 200) or 200)
            )
            body = response.get_json(silent=True) if hasattr(response, "get_json") else {}
            body = body if isinstance(body, dict) else {}
            if specialist_chat_run_service.is_cancel_requested(run_id):
                raise SpecialistChatRunAborted(run_id)
            if status_code >= 400 or int(body.get("code") or status_code) >= 400:
                raise RuntimeError(str(body.get("msg") or f"Chat request failed ({status_code})"))
            result = body.get("data")
            result = result if isinstance(result, dict) else {}
            specialist_chat_run_service.complete(
                project_path,
                run_id,
                result=result,
            )
    except SpecialistChatRunAborted:
        try:
            specialist_chat_run_service.finalize_aborted(project_path, run_id)
            _persist_aborted_specialist_chat_message(project_path, run_id)
        except Exception as abort_err:
            log_warning("[SpecialistChat] Failed to finalize aborted run:", abort_err)
    except Exception as exc:
        log_warning("[SpecialistChat] Chat Run failed:", run_id, exc)
        try:
            specialist_chat_run_service.fail(
                project_path,
                run_id,
                error=str(exc),
            )
        except Exception as persist_err:
            log_warning("[SpecialistChat] Failed to persist run failure:", persist_err)


@worker_bp.route("/chat/runs", methods=["POST"])
def start_worker_chat_run_endpoint():
    payload = request.get_json(silent=True) or {}
    args = _get_worker_chat_payload_args(payload)
    folder = args["folder"]
    worker_type = args["worker_type"]
    boss_message = str(payload.get("message") or "").strip()
    if not folder or not worker_type:
        return jsonify({"code": 400, "msg": "Missing folder or worker_type"}), 400
    if not boss_message:
        return jsonify({"code": 400, "msg": "Missing message"}), 400
    try:
        attachments = normalize_project_attachments(
            project_path=folder,
            attachments=payload.get("attachments"),
        )
    except FileNotFoundError as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    except (OSError, ValueError) as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    worker_name = args["worker_name"]
    worker_id = args["worker_id"]
    roster_entry_id = args["roster_entry_id"]
    worker_record, _persona, resolved_roster_entry_id = _resolve_worker_persona_for_chat(
        current_folder=folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    if worker_record is not None:
        worker_id = int(getattr(worker_record, "id", worker_id) or worker_id or 0)
        worker_name = (
            str(getattr(worker_record, "worker_name", "") or "").strip()
            or worker_name
        )
    effective_roster_entry_id = resolved_roster_entry_id or roster_entry_id
    normalized_payload = {
        **dict(payload),
        "worker_id": worker_id or None,
        "worker_name": worker_name,
        "roster_entry_id": effective_roster_entry_id or None,
        "selected_roster_entry_id": effective_roster_entry_id or None,
        "attachments": attachments,
    }
    conversation_id = _specialist_chat_conversation_id(normalized_payload)
    try:
        run = specialist_chat_run_service.create(
            folder,
            conversation_id=conversation_id,
            worker_type=worker_type,
            worker_name=worker_name,
            worker_id=worker_id,
            roster_entry_id=effective_roster_entry_id,
            specialist_instance_id=str(
                payload.get("specialist_instance_id") or ""
            ).strip(),
            request_message=boss_message,
            request_attachments=attachments,
        )
    except SpecialistChatRunConflictError as exc:
        return jsonify(
            {
                "code": 409,
                "msg": str(exc),
                "data": {"run": _specialist_chat_run_public(exc.run)},
            }
        ), 409
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    # Persist the user turn before scheduling the model loop. This makes the
    # conversation recoverable even when the user presses Stop while Gateway
    # binding or container setup is still in progress.
    _append_worker_chat_message(
        folder,
        worker_type,
        {
            "id": f"boss_{run['run_id']}",
            "role": "boss",
            "content": boss_message,
            "timestamp": int(time.time() * 1000),
            "chat_run_id": run["run_id"],
            "attachments": attachments,
        },
        worker_id=worker_id,
        roster_entry_id=effective_roster_entry_id,
    )
    app = current_app._get_current_object()
    specialist_chat_run_service.submit(
        str(run["run_id"]),
        lambda: _execute_specialist_chat_run(
            app,
            project_path=folder,
            run_id=str(run["run_id"]),
            payload=normalized_payload,
        ),
    )
    return jsonify(
        {
            "code": 202,
            "msg": "Specialist Chat Run accepted.",
            "data": {"run": _specialist_chat_run_public(run)},
        }
    ), 202


@worker_bp.route("/chat/runs/<run_id>", methods=["GET"])
def get_worker_chat_run_endpoint(run_id: str):
    folder = _normalize_execution_session_folder(
        str(
            request.args.get("project_path")
            or request.args.get("current_folder")
            or request.args.get("folder")
            or ""
        ).strip()
    )
    if not folder:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        run = specialist_chat_run_service.get(folder, run_id)
    except SpecialistChatRunNotFoundError:
        return jsonify({"code": 404, "msg": "Specialist Chat Run not found"}), 404
    except Exception as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    return jsonify(
        {"code": 200, "msg": "ok", "data": {"run": _specialist_chat_run_public(run)}}
    ), 200


@worker_bp.route("/chat/runs/<run_id>/abort", methods=["POST"])
def abort_worker_chat_run_endpoint(run_id: str):
    payload = request.get_json(silent=True) or {}
    folder = _normalize_execution_session_folder(
        str(
            payload.get("project_path")
            or payload.get("current_folder")
            or payload.get("folder")
            or ""
        ).strip()
    )
    if not folder:
        return jsonify({"code": 400, "msg": "project_path is required"}), 400
    try:
        run = specialist_chat_run_service.get(folder, run_id)
    except SpecialistChatRunNotFoundError:
        return jsonify({"code": 404, "msg": "Specialist Chat Run not found"}), 404
    try:
        _prepare_gateway_chat_command(
            payload={
                **payload,
                "folder": folder,
                "conversation_id": str(run.get("conversation_id") or ""),
                "worker_id": run.get("worker_id"),
                "worker_type": run.get("worker_type"),
                "worker_name": run.get("worker_name"),
                "roster_entry_id": run.get("roster_entry_id"),
                "chat_run_id": run_id,
            },
            folder=folder,
            worker_id=max(0, int(run.get("worker_id") or 0)),
            worker_name=str(run.get("worker_name") or ""),
            worker_type=str(run.get("worker_type") or "Specialist"),
            roster_entry_id=str(run.get("roster_entry_id") or ""),
            action="abort",
        )
    except Exception as gateway_err:
        # Cancellation remains available even if audit/binding metadata cannot
        # be refreshed. The run identity was already bound at creation time.
        log_warning("[SpecialistChat] Gateway abort audit failed:", gateway_err)
    try:
        aborted = specialist_chat_run_service.abort(
            folder,
            run_id,
            reason=str(payload.get("reason") or "Stopped by user"),
        )
        if str(aborted.get("status") or "") == "aborted":
            aborted = _persist_aborted_specialist_chat_message(folder, run_id)
    except Exception as exc:
        return jsonify({"code": 409, "msg": str(exc)}), 409
    return jsonify(
        {
            "code": 200,
            "msg": "Specialist Chat Run aborted.",
            "data": {"run": _specialist_chat_run_public(aborted)},
        }
    ), 200


@worker_bp.route("/chat/send", methods=["POST"])
def worker_chat_send_endpoint():
    payload = request.get_json(silent=True) or {}
    chat_run_id = str(payload.get("_chat_run_id") or "").strip()
    args = _get_worker_chat_payload_args(payload)
    folder = args["folder"]
    worker_type = args["worker_type"]
    worker_name = args["worker_name"]
    worker_id = args["worker_id"]
    run_id = args["run_id"]
    roster_entry_id = args["roster_entry_id"]
    boss_message = str(payload.get("message") or "").strip()
    if not folder or not worker_type:
        return jsonify({"code": 400, "msg": "Missing folder or worker_type"}), 400
    if not boss_message:
        return jsonify({"code": 400, "msg": "Missing message"}), 400
    try:
        attachments = normalize_project_attachments(
            project_path=folder,
            attachments=payload.get("attachments"),
        )
    except FileNotFoundError as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    except (OSError, ValueError) as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400

    worker_record, persona_prompt, resolved_roster_entry_id = _resolve_worker_persona_for_chat(
        current_folder=folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    if worker_record is not None:
        worker_id = int(getattr(worker_record, "id", worker_id) or worker_id or 0)
        worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() or worker_name
    effective_roster_entry_id = resolved_roster_entry_id or roster_entry_id
    try:
        gateway_command = _prepare_gateway_chat_command(
            payload=payload,
            folder=folder,
            worker_id=worker_id,
            worker_name=worker_name,
            worker_type=worker_type,
            roster_entry_id=effective_roster_entry_id,
            action="send",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    worker_id = int(gateway_command.binding.worker_id or worker_id or 0)
    worker_name = str(gateway_command.binding.worker_name or worker_name or "").strip()
    worker_type = str(gateway_command.binding.worker_type or worker_type or "").strip()
    effective_roster_entry_id = str(
        gateway_command.binding.roster_entry_id or effective_roster_entry_id or ""
    ).strip()
    specialist_instance_id = str(
        gateway_command.binding.specialist_instance_id or ""
    ).strip()
    task_plan_context = None
    if payload.get("task_plan_context"):
        from backend.services.specialist import task_planning_service as planning
        requested_context = payload["task_plan_context"]
        try:
            if not isinstance(requested_context, dict) or not specialist_instance_id:
                raise ValueError("A bound Specialist and task modification context are required")
            task_plan_context = planning.chat_context(folder, str(requested_context.get("action_id") or ""),
                requested_context.get("operation", "modify"),
                expected_version=int(requested_context.get("expected_action_version") or 0),
                specialist_instance_id=specialist_instance_id)
        except (ValueError, TypeError) as exc:
            return jsonify({"code": 409, "msg": str(exc)}), 409
    chat_cancel_event = (
        specialist_chat_run_service.cancel_event(chat_run_id)
        if chat_run_id
        else None
    )
    if chat_run_id:
        specialist_chat_run_service.mark_running(
            folder,
            chat_run_id,
            gateway_session_id=str(gateway_command.binding.session_id or "").strip(),
            specialist_instance_id=specialist_instance_id,
            worker_id=worker_id,
            worker_type=worker_type,
            worker_name=worker_name,
            roster_entry_id=effective_roster_entry_id,
        )
    specialist_instance = None
    if specialist_instance_id:
        specialist_instance = specialist_system.get_instance(
            project_path=folder,
            instance_id=specialist_instance_id,
        )
        persona_prompt = (
            str(getattr(specialist_instance, "persona_prompt", "") or "").strip()
            or persona_prompt
        )
    _ensure_worker_chat_container_mounts(
        folder=folder,
        worker_record=worker_record,
        worker_id=worker_id,
        specialist_instance_id=specialist_instance_id or None,
    )

    from backend.services.mapcore.binding import resolve as resolve_map
    map_bound = resolve_map(folder)
    map_context, map_chat = None, None
    awareness_run_id = chat_run_id or "chat_" + uuid.uuid4().hex
    if map_bound:
        from backend.services.session.mapcore_context_service import MapCoreChatContext
        from backend.services.session.mapcore_session_store import SessionStore
        map_chat = SessionStore(map_bound).subscription(gateway_command.binding.session_id, specialist_instance_id)
        map_context = MapCoreChatContext(map_bound.store)
        envelope = map_context.retain_for_turn(map_bound.project_id, map_chat, awareness_run_id,
            focus_task_ids=[task_plan_context['action_id']] if task_plan_context else [])
        context_pack = {"text": envelope["text"], "accounting": {"authority": "mapcore",
            "context_id": envelope["context_id"], "characters": len(envelope["text"])},
            "overview": {"observer_revision": envelope["outline"].get("map_sequence")}, "omitted": {}}
    else:
        from backend.services.observer.observer_engine import observer_engine
        context_pack = observer_engine.build_context_pack(
            folder, specialist_instance_id=specialist_instance_id, worker_id=worker_id,
            project_map=gateway_command.payload.get("specialist_project_map"),
            focus_context=task_plan_context,
            max_tokens=min(3500, max(512, int(get_biolab_token_budgets_settings().get("worker", 10000)) // 3)),
        )
    project_awareness_text = context_pack["text"]
    # Session status, file provenance and plans come from one Observer view.
    # Canvas-assigned tasks and unrelated latest results are not Chat context.
    task_text = ""
    script_text = str(payload.get("script_snippet") or "").strip()
    skill_playbook = (
        specialist_instance_context.build_skill_usage_prompt(specialist_instance, read_tool="read_specialist_file")
        if specialist_instance is not None
        else build_worker_skill_usage_prompt(worker_id=worker_id)
    )

    user_message = {
        "id": f"boss_{int(time.time() * 1000)}",
        "role": "boss",
        "content": boss_message,
        "timestamp": int(time.time() * 1000),
        "chat_run_id": chat_run_id or None,
        "attachments": attachments,
    }
    if not chat_run_id:
        _append_worker_chat_message(
            folder,
            worker_type,
            user_message,
            worker_id=worker_id,
            roster_entry_id=effective_roster_entry_id,
        )

    def _fallback_response(fallback_content: str):
        response_data = _build_worker_chat_fallback_response_data(
            fallback_content=fallback_content,
            user_message=user_message,
            folder=folder,
            worker_type=worker_type,
            worker_name=worker_name,
            worker_id=worker_id,
            roster_entry_id=effective_roster_entry_id,
            persona_prompt=persona_prompt,
            task_text=task_text,
            script_text=script_text,
            skill_playbook=skill_playbook,
            project_awareness_text=project_awareness_text,
            include_execution_session=False,
            specialist_instance_id=specialist_instance_id or None,
        )
        _attach_gateway_response_metadata(response_data, gateway_command)
        return jsonify({"code": 200, "msg": "ok", "data": response_data}), 200

    try:
        llm_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
    except Exception as e:
        fallback = (
            f"Worker AI route is unavailable: {e}. "
            "Please configure the worker provider/model in Settings and retry."
        )
        return _fallback_response(fallback)
    if not llm_route.get("has_api_key"):
        fallback = (
            "Worker AI provider has no API key configured. "
            "Please set it in Settings and retry."
        )
        return _fallback_response(fallback)

    chat_history = _load_worker_chat_messages_with_fallback(
        folder,
        worker_type,
        worker_id=worker_id,
        roster_entry_id=effective_roster_entry_id,
        limit=50,
    )
    from backend.services.session.task_reference_service import history_for_turn, source_messages, source_catalog
    chat_history = history_for_turn(chat_history, user_message, chat_run_id)
    model_messages = _to_openai_worker_chat_history(
        chat_history,
        limit=_get_worker_chat_short_term_turns(),
        project_path=folder,
    )
    history_limit = min(max(_get_worker_chat_short_term_turns(), 0), 64)
    reference_messages = source_messages(chat_history[-history_limit:]) if history_limit else []
    system_prompt = _build_worker_chat_system_prompt(
        worker_name=worker_name,
        worker_type=worker_type,
        worker_id=worker_id,
        persona_prompt=persona_prompt,
        folder=folder,
        task_text=task_text,
        script_text=script_text,
        skill_playbook=skill_playbook,
        project_awareness_text=project_awareness_text,
        specialist_instance_id=specialist_instance_id,
    )
    if map_bound:
        system_prompt += source_catalog(reference_messages)
    _persist_worker_chat_system_prompt_snapshot(
        folder=folder,
        worker_type=worker_type,
        worker_name=worker_name,
        worker_id=worker_id,
        roster_entry_id=effective_roster_entry_id,
        system_prompt=system_prompt,
        context_pack=context_pack,
    )
    request_context_tokens = _build_worker_chat_context_tokens(
        system_prompt=system_prompt,
        model_messages=model_messages,
    )

    quick_exec_records: list[dict[str, Any]] = []
    plan_submissions: list[dict[str, Any]] = []
    change_proposals: list[dict[str, Any]] = []
    planning_diagnostics: list[dict[str, Any]] = []
    tool_diagnostics: list[dict[str, Any]] = []
    actual_context_usage: dict[str, Any] = {}
    provider_reply_received = False
    try:
        client = llm_route["client"]
        model_name = str(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini").strip() or "gpt-5-mini"
        reply = _run_worker_chat_completion(
            client=client,
            model_name=model_name,
            messages=[{"role": "system", "content": system_prompt}, *model_messages],
            current_folder=folder,
            worker_type=worker_type,
            worker_name=worker_name,
            worker_id=worker_id,
            roster_entry_id=effective_roster_entry_id,
            specialist_instance_id=specialist_instance_id,
            run_id=run_id,
            provider_type=str(llm_route.get("provider_type") or ""),
            provider=llm_route.get("provider") if isinstance(llm_route.get("provider"), dict) else None,
            user_message=boss_message,
            gateway_context={**_gateway_command_context(gateway_command),
                             "specialist_project_map": gateway_command.payload.get("specialist_project_map") or {},
                             "reference_messages": reference_messages,
                             "task_plan_context": task_plan_context},
            quick_exec_records=quick_exec_records,
            plan_submissions=plan_submissions,
            change_proposals=change_proposals,
            planning_diagnostics=planning_diagnostics,
            tool_diagnostics=tool_diagnostics,
            context_usage=actual_context_usage,
            chat_run_id=awareness_run_id if map_bound else chat_run_id,
            cancel_event=chat_cancel_event,
            on_partial=(
                lambda content: specialist_chat_run_service.update_partial(
                    folder,
                    chat_run_id,
                    content,
                )
                if chat_run_id
                else None
            ),
            on_progress=(
                lambda activity: specialist_chat_run_service.update_activity(folder, chat_run_id, activity)
            ) if chat_run_id else None,
            register_cancel_callback=(
                lambda callback: specialist_chat_run_service.add_cancel_callback(
                    chat_run_id,
                    callback,
                )
                if chat_run_id
                else None
            ),
        )
        reply = str(reply or "").strip() or "I have no additional update right now."
        provider_reply_received = True
    except SpecialistChatRunAborted:
        raise
    except Exception as e:
        log_warning("[Worker Chat] Chat completion failed:", type(e).__name__, e)
        reply = _worker_chat_failure_message(e)

    structured_reply = _extract_worker_chat_structured_payload(reply)
    generated_project_map_draft = None
    if (
        specialist_instance_id
        and not map_bound
        and _is_worker_project_map_generation_request(boss_message)
    ):
        try:
            injected_map = gateway_command.payload.get("specialist_project_map")
            current_map = (
                _normalize_ai_project_map_draft(
                    injected_map,
                    current_map=injected_map,
                )
                if isinstance(injected_map, dict)
                else _specialist_project_map_snapshot(
                    project_path=folder,
                    specialist_instance_id=specialist_instance_id,
                )
            )
            generated_project_map_draft = _generate_worker_project_map_draft(
                client=client,
                model_name=model_name,
                project_path=folder,
                specialist_name=worker_name,
                specialist_type=worker_type,
                persona_prompt=persona_prompt,
                current_map=current_map,
                project_context=project_awareness_text,
                latest_execution_session=_get_latest_execution_session_summary_for_worker(
                    folder, worker_id=worker_id, specialist_instance_id=specialist_instance_id or None),
                chat_messages=chat_history,
                user_request=boss_message,
            )
            structured_reply["project_map_review"] = (
                _project_map_review_from_ai_draft(
                    generated_project_map_draft,
                    current_map=current_map,
                )
            )
            structured_reply["project_map_review_status"] = "valid"
        except Exception as project_map_err:
            log_warning(
                "[ProjectMap] Explicit chat generation failed:",
                project_map_err,
            )
            visible = str(structured_reply.get("content") or reply).strip()
            structured_reply["content"] = (
                f"{visible}\n\n"
                "The system could not generate a valid structured Project Map draft, "
                "so the text above has not been synchronized to Project Map. "
                f"Reason: {project_map_err}"
            ).strip()
            structured_reply["project_map_review"] = None
            structured_reply["project_map_review_status"] = "malformed"
    worker_message = {
        "id": f"worker_{int(time.time() * 1000)}",
        "role": "worker",
        "content": structured_reply.get("content") or reply,
        "timestamp": int(time.time() * 1000),
    }
    if chat_run_id:
        worker_message["chat_run_id"] = chat_run_id
        worker_message["chat_run_status"] = "completed" if provider_reply_received else "failed"
    if structured_reply.get("analysis_summary"):
        worker_message["analysis_summary"] = structured_reply.get("analysis_summary")
    if structured_reply.get("code"):
        worker_message["code"] = structured_reply.get("code")
        worker_message["code_language"] = structured_reply.get("code_language") or "python"
        worker_message["code_filename"] = structured_reply.get("code_filename") or ""
    if quick_exec_records:
        worker_message["quick_exec"] = quick_exec_records[-1]
    if change_proposals:
        worker_message["task_plan_proposal"] = change_proposals[-1]
    if planning_diagnostics:
        worker_message["task_plan_diagnostic"] = planning_diagnostics[-1]
        worker_message["chat_run_status"] = "failed"
    if tool_diagnostics:
        worker_message["tool_call_diagnostic"] = tool_diagnostics[-1]
        worker_message["chat_run_status"] = "failed"
    if isinstance(generated_project_map_draft, dict):
        worker_message["project_map_draft"] = generated_project_map_draft
    # The Tool Call has already committed the plan and published its projection.
    # Final prose (including legacy hidden tags) is never a second write path.
    execution_session = _submitted_worker_plan_session(folder, plan_submissions, specialist_instance_id)
    if execution_session:
        structured_reply["execution_action_status"] = "valid"
        structured_reply.pop("execution_action_error", None)
    elif plan_submissions:
        structured_reply["execution_action_error"] = str(
            plan_submissions[-1].get("reason") or "submit_plan did not save the plan")
    elif structured_reply.get("execution_action_status") in {"valid", "malformed"}:
        structured_reply["execution_action_error"] = (
            "Specialist used the retired hidden-text protocol; it must call submit_plan to save the plan."
        )
    if isinstance(execution_session, dict):
        current_action = execution_session.get("current_action")
        if isinstance(current_action, dict):
            worker_message["execution_action"] = current_action
            worker_message["execution_session_id"] = execution_session.get("session_id")
    else:
        proposal_error = str(
            structured_reply.get("execution_action_error") or ""
        ).strip()
        if proposal_error:
            worker_message["content"] = (
                "The task plan was not saved, so the task has not run. "
                f"Reason: {proposal_error} "
                "The Specialist must submit a complete plan through submit_plan. Confirm Start only after it has been saved successfully."
            )
            worker_message["execution_action_error"] = proposal_error
    structured_reply["execution_action_persisted"] = isinstance(
        execution_session,
        dict,
    )
    _append_worker_chat_message(
        folder,
        worker_type,
        worker_message,
        worker_id=worker_id,
        roster_entry_id=effective_roster_entry_id,
    )
    if map_context and provider_reply_received:
        map_context.complete_turn(map_bound.project_id, map_chat, awareness_run_id,
            reply_receipt=worker_message["id"])
    project_map_review_result = None if map_bound else _record_worker_project_map_review(
        folder=folder,
        specialist_instance_id=specialist_instance_id,
        structured_reply=structured_reply,
        gateway_command=gateway_command,
    )
    project_flow_updated = any(r.get("ok") and r.get("projection_changed") for r in plan_submissions)
    project_flow_plan = None
    if not map_bound and isinstance(structured_reply.get("project_flow_delta"), dict):
        try:
            project_flow_delta = dict(structured_reply["project_flow_delta"])
            # Task nodes only project Session plans; prose cannot create ghost
            # cards even when no submit_plan call succeeded in this turn.
            project_flow_delta["add_nodes"] = []
            project_flow_plan, delta_changed = persist_project_flow_delta(
                folder,
                project_flow_delta,
                worker_type=worker_type,
            )
            project_flow_updated = project_flow_updated or delta_changed
            if delta_changed and project_flow_plan:
                try:
                    from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

                    _publish_plan_update(folder, project_flow_plan)
                except Exception as pub_err:
                    log_warning("[ProjectFlow] SSE publish failed:", pub_err)
        except Exception as flow_err:
            log_warning("[ProjectFlow] Failed to apply worker project_flow_delta:", flow_err)
    projected_in_tool = any(
        r.get("ok") and r.get("projection_synced")
        and r.get("action_id") == (execution_session or {}).get("current_action", {}).get("action_id")
        for r in plan_submissions
    )
    if not map_bound and isinstance(execution_session, dict) and not projected_in_tool:
        projected_plan, projected_changed = _project_execution_action_to_plan(
            folder,
            execution_session,
        )
        if projected_changed:
            project_flow_updated = True
            project_flow_plan = projected_plan
    response_context_tokens = _build_worker_chat_context_tokens(
        system_prompt=system_prompt,
        model_messages=_to_openai_worker_chat_history(
            [*chat_history, worker_message],
            limit=_get_worker_chat_short_term_turns(),
            project_path=folder,
        ),
    )
    if not isinstance(execution_session, dict):
        execution_session = _get_latest_execution_session_summary_for_worker(
            folder,
            worker_id=worker_id,
            specialist_instance_id=specialist_instance_id or None,
        )
    response_data = _build_worker_chat_response_data(
        worker_message,
        worker_type=worker_type,
        worker_id=worker_id,
        roster_entry_id=effective_roster_entry_id,
        worker_name=worker_name,
        context_tokens=actual_context_usage or response_context_tokens or request_context_tokens,
        execution_session=execution_session,
    )
    response_data["project_flow_updated"] = bool(project_flow_updated)
    response_data["observer_context"] = {**context_pack["accounting"],
        "observer_revision": context_pack["overview"].get("observer_revision"),
        "omitted": context_pack["omitted"]}
    response_data["project_map_review"] = project_map_review_result
    if isinstance(generated_project_map_draft, dict):
        response_data["project_map_draft"] = generated_project_map_draft
    _attach_gateway_response_metadata(response_data, gateway_command)
    return jsonify(
        {
            "code": 200,
            "msg": "ok",
            "data": response_data,
        }
    ), 200


def _prepare_worker_context(data):
    return prepare_worker_context_impl(
        data,
        get_or_create_worker_record=get_or_create_worker_record,
        fetch_metatext_context=fetch_file_notes_context,
        container_manager=ContainerManager,
        worker_memory=worker_memory,
    )


def run_worker_task_sync(data, push_log_callback=None):
    return run_worker_task_sync_impl(
        data,
        push_log_callback=push_log_callback,
        prepare_worker_context_fn=_prepare_worker_context,
        append_chat_history=append_chat_history,
        container_manager=ContainerManager,
        worker_memory=worker_memory,
        worker_system_prompt=WORKER_SYSTEM_PROMPT,
        project_base_dir=PROJECT_BASE_DIR,
    )


def _mark_worker_task_failed_from_runner(worker_params: dict, error_text: str, *, log_prefix: str = "Task failed"):
    task_id = str((worker_params or {}).get("task_id") or "").strip()
    current_folder = str((worker_params or {}).get("current_folder") or "").strip()
    worker_type = str((worker_params or {}).get("worker_type") or "").strip()
    dispatch_task_id = str((worker_params or {}).get("_dispatch_task_id") or "").strip()
    selected_roster_entry_id = str((worker_params or {}).get("selected_roster_entry_id") or "").strip()
    try:
        selected_worker_id = int((worker_params or {}).get("worker_id") or 0)
    except Exception:
        selected_worker_id = 0
    if not task_id or not current_folder:
        return

    message = str(error_text or "Unknown worker task failure").strip() or "Unknown worker task failure"
    try:
        plan_result = update_plan_node_runtime(
            project_path=current_folder,
            node_id=task_id,
            status="error",
            error_log=message[:4000],
            clear_error=False,
            extra_fields={"celery_task_id": dispatch_task_id or None},
        )
        if plan_result.ok and plan_result.updated and plan_result.plan_data:
            try:
                from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

                _publish_plan_update(current_folder, plan_result.plan_data)
            except Exception as pub_err:
                log_warning("[WorkerTask] SSE publish failed after failure:", pub_err)
    except Exception as plan_err:
        log_warning("[WorkerTask] Failed to mark task error:", plan_err)

    try:
        from backend.services.observer.observer_engine import observer_engine

        observer_engine.observe_task_result(
            project_path=current_folder,
            task_id=task_id,
            result={
                "status": "error",
                "error": message,
                "output_files": [],
            },
            source="worker_task_runner",
            idempotency_key=(
                f"task-runner-failed:{task_id}:{dispatch_task_id or message[:80]}"
            ),
        )
    except Exception as observer_err:
        log_warning("[Observer] Failed to record runner failure:", observer_err)

    if worker_type:
        try:
            _push_worker_log(
                current_folder,
                task_id,
                worker_type,
                "error",
                f"{log_prefix}: {message[:500]}",
                {
                    "message": message,
                    "worker_id": selected_worker_id,
                    "roster_entry_id": selected_roster_entry_id,
                },
            )
        except Exception as log_err:
            log_warning("[WorkerTask] Failed to push failure log:", log_err)


def _start_worker_task_preflight_watchdog(worker_params: dict, progress: dict[str, Any]) -> threading.Timer | None:
    try:
        timeout_seconds = float(os.getenv("WORKER_PREFLIGHT_TIMEOUT_SECONDS", "600"))
    except Exception:
        timeout_seconds = 600.0
    if timeout_seconds <= 0:
        return None

    def _watchdog() -> None:
        if progress.get("finished") or progress.get("generation_started"):
            return
        task_id = str((worker_params or {}).get("task_id") or "").strip()
        current_folder = str((worker_params or {}).get("current_folder") or "").strip()
        if not task_id or not current_folder:
            return
        try:
            worker_id = int((worker_params or {}).get("worker_id") or 0)
        except Exception:
            worker_id = 0
        try:
            latest_session = get_latest_worker_execution_session(current_folder, worker_id) if worker_id > 0 else None
            session_id = str((latest_session or {}).get("session_id") or "").strip()
            steps = list_execution_session_steps(current_folder, session_id) if session_id else []
        except Exception as inspect_err:
            log_warning("[WorkerTask] preflight watchdog inspect failed:", inspect_err)
            steps = []
        if steps or progress.get("finished") or progress.get("generation_started"):
            return
        message = (
            "Worker task timed out before the first execution turn. "
            "The session was created, but no R/Python code block started. "
            "Retry the task after checking provider/network/runtime readiness."
        )
        log_warning("[WorkerTask] preflight timeout:", task_id, message)
        _mark_worker_task_failed_from_runner(worker_params, message, log_prefix="Task stalled before execution")

    timer = threading.Timer(timeout_seconds, _watchdog)
    timer.daemon = True
    timer.start()
    return timer


def _verified_execution_action_evidence(
    project_path: str,
    *,
    output_files: list[str],
    result_digest: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Return project-confined, existing outputs and evidence linked to them."""

    project_root = Path(project_path).resolve()
    verified_outputs: list[str] = []
    for raw_path in output_files[:200]:
        display_path = str(raw_path or "").strip().replace("\\", "/")
        if not display_path:
            continue
        candidate = Path(display_path)
        if not candidate.is_absolute():
            candidate = project_root.joinpath(*display_path.split("/"))
        try:
            resolved = candidate.resolve()
            resolved.relative_to(project_root)
        except (OSError, ValueError):
            continue
        if not resolved.is_file():
            continue
        canonical_path = resolved.relative_to(project_root).as_posix()
        if canonical_path not in verified_outputs:
            verified_outputs.append(canonical_path)

    verified_set = set(verified_outputs)
    evidence: list[str] = [f"artifact:{path}" for path in verified_outputs]
    for raw_evidence in list(result_digest.get("evidence") or [])[:50]:
        if not isinstance(raw_evidence, dict):
            continue
        source = str(raw_evidence.get("source") or "").strip().replace("\\", "/")
        source = source.removeprefix("./")
        if source not in verified_set:
            continue
        claim = str(raw_evidence.get("claim") or "").strip()
        selector = str(raw_evidence.get("selector") or "").strip()
        if not claim:
            continue
        rendered = f"{claim} | source={source}"
        if selector:
            rendered += f" | selector={selector}"
        if rendered not in evidence:
            evidence.append(rendered)
    return verified_outputs, evidence[:100]


def _execution_action_technical_summary(
    result: dict[str, Any],
    *,
    execution_succeeded: bool,
    output_files: list[str],
) -> str:
    """Describe execution mechanics only; scientific meaning stays in result_digest."""

    try:
        cell_count = max(0, int(result.get("notebook_cells") or 0))
    except (TypeError, ValueError):
        cell_count = 0
    if cell_count <= 0:
        plan_steps = result.get("execution_plan_steps")
        cell_count = len(plan_steps) if isinstance(plan_steps, list) else 0
    try:
        attempt_count = max(0, int(result.get("attempts") or 0))
    except (TypeError, ValueError):
        attempt_count = 0

    state = "succeeded" if execution_succeeded else "failed"
    parts = [f"Execution {state}."]
    if cell_count:
        parts.append(f"{cell_count} notebook cell(s) processed.")
    parts.append(f"{len(output_files)} output file(s) recorded.")
    if attempt_count:
        parts.append(f"{attempt_count} execution attempt(s).")
    return " ".join(parts)


def _submit_execution_action_project_map_claim(
    *,
    project_path: str,
    execution_session: dict[str, Any],
    result_digest: dict[str, Any],
    output_files: list[str],
    action_id: str = "",
) -> dict[str, Any]:
    """Ask Observer for human milestone acceptance after an evidenced success."""

    action = (
        _execution_action_from_session_payload(execution_session, action_id)
        if action_id else execution_session.get("current_action")
    )
    action = action if isinstance(action, dict) else {}
    action_id = str(action.get("action_id") or "").strip()
    session_id = str(execution_session.get("session_id") or "").strip()
    specialist_instance_id = str(
        execution_session.get("specialist_instance_id") or ""
    ).strip()
    target_ids = [
        str(item).strip()
        for item in list(action.get("target_milestone_ids") or [])[:20]
        if str(item).strip()
    ]
    if not action_id or not session_id or not specialist_instance_id or not target_ids:
        return execution_session
    if not result_digest_completes_action(result_digest):
        return execution_session

    try:
        expected_map_version = int(action.get("target_project_map_version"))
    except (TypeError, ValueError):
        expected_map_version = -1
    verified_outputs, evidence = _verified_execution_action_evidence(
        project_path,
        output_files=output_files,
        result_digest=result_digest,
    )
    direct_answer = str(result_digest.get("direct_answer") or "").strip()
    claim_record: dict[str, Any] = {
        "status": "not_submitted",
        "target_milestone_ids": target_ids,
        "target_project_map_version": expected_map_version,
        "verified_output_files": verified_outputs,
        "evidence": evidence,
        "reason": direct_answer[:1600],
    }

    if expected_map_version < 0:
        claim_record["status"] = "invalid_map_version"
    elif not evidence:
        claim_record["status"] = "missing_verified_evidence"
    else:
        try:
            from backend.services.observer.observer_engine import observer_engine

            session_metadata = execution_session.get("metadata")
            session_metadata = (
                session_metadata if isinstance(session_metadata, dict) else {}
            )
            def _submit_claim(
                *,
                map_version: int,
                milestone_ids: list[str],
            ) -> dict[str, Any]:
                return observer_engine.review_specialist_project_map(
                    project_path=project_path,
                    specialist_instance_id=specialist_instance_id,
                    expected_map_version=map_version,
                    review={
                        "result": "update_required",
                        "expected_map_version": map_version,
                        "completed_milestones": [
                            {
                                "milestone_id": milestone_id,
                                "evidence": evidence,
                                "reason": direct_answer[:1600]
                                or f"Execution Action {action_id} met its reviewed goal.",
                            }
                            for milestone_id in milestone_ids
                        ],
                        "proposed_adjustments": [],
                        "reason": (
                            f"Execution Action {action_id} met its reviewed goal and "
                            "produced verified outputs."
                        ),
                    },
                    source="worker.execution_action.result_review",
                    conversation_id=str(
                        session_metadata.get("gateway_session_id") or ""
                    ).strip()
                    or None,
                    session_id=session_id,
                    causation_id=str(result_digest.get("result_id") or action_id),
                    idempotency_key=(
                        f"execution-action-milestone-claim:{action_id}:"
                        f"v{int(action.get('version') or 1)}:mapv{map_version}"
                    ),
                )

            observer_result = _submit_claim(
                map_version=expected_map_version,
                milestone_ids=target_ids,
            )
            # Project Map edits to phase/current_task or another milestone must
            # not strand a valid completion claim. If optimistic concurrency
            # reports a stale map, reload the latest projection and retry only
            # when the same stable milestone IDs still describe the same goals.
            if str(observer_result.get("result") or "") == "stale_review":
                latest_state = observer_engine.state(project_path)
                specialist_state = dict(
                    (latest_state.get("specialists") or {}).get(
                        specialist_instance_id
                    )
                    or {}
                )
                latest_map = dict(specialist_state.get("project_map") or {})
                latest_by_id = {
                    str(item.get("milestone_id") or item.get("id") or "").strip(): item
                    for item in list(latest_map.get("milestones") or [])
                    if isinstance(item, dict)
                    and str(
                        item.get("milestone_id") or item.get("id") or ""
                    ).strip()
                }
                snapshot_by_id = {
                    str(item.get("milestone_id") or "").strip(): item
                    for item in list(action.get("target_milestone_snapshots") or [])
                    if isinstance(item, dict)
                    and str(item.get("milestone_id") or "").strip()
                }
                missing_ids = [
                    milestone_id
                    for milestone_id in target_ids
                    if milestone_id not in latest_by_id
                ]
                changed_ids = [
                    milestone_id
                    for milestone_id in target_ids
                    if milestone_id in latest_by_id
                    and str(
                        (snapshot_by_id.get(milestone_id) or {}).get("title") or ""
                    ).strip()
                    and str(
                        latest_by_id[milestone_id].get("title") or ""
                    ).strip()
                    != str(
                        (snapshot_by_id.get(milestone_id) or {}).get("title") or ""
                    ).strip()
                ]
                latest_statuses = {
                    milestone_id: str(
                        (latest_by_id.get(milestone_id) or {}).get("status")
                        or "pending"
                    ).strip().lower()
                    for milestone_id in target_ids
                    if milestone_id in latest_by_id
                }
                already_waiting = [
                    milestone_id
                    for milestone_id, status in latest_statuses.items()
                    if status == "awaiting_user_acceptance"
                ]
                already_completed = [
                    milestone_id
                    for milestone_id, status in latest_statuses.items()
                    if status == "completed"
                ]
                claimable_ids = [
                    milestone_id
                    for milestone_id, status in latest_statuses.items()
                    if status in {"pending", "in_progress"}
                ]
                if missing_ids or changed_ids:
                    claim_record.update(
                        {
                            "status": "target_milestone_changed",
                            "missing_target_milestone_ids": missing_ids,
                            "changed_target_milestone_ids": changed_ids,
                            "map_version_before": expected_map_version,
                            "map_version_after": int(
                                latest_map.get("map_version") or 0
                            ),
                        }
                    )
                elif claimable_ids:
                    latest_version = int(latest_map.get("map_version") or 0)
                    observer_result = _submit_claim(
                        map_version=latest_version,
                        milestone_ids=claimable_ids,
                    )
                    claim_record["retried_from_map_version"] = expected_map_version
                    claim_record["retried_with_map_version"] = latest_version
                elif already_waiting:
                    claim_record.update(
                        {
                            "status": "awaiting_user_acceptance",
                            "claimed_milestone_ids": already_waiting,
                            "map_version_before": expected_map_version,
                            "map_version_after": int(
                                latest_map.get("map_version") or 0
                            ),
                        }
                    )
                elif already_completed:
                    claim_record.update(
                        {
                            "status": "already_completed",
                            "claimed_milestone_ids": already_completed,
                            "map_version_before": expected_map_version,
                            "map_version_after": int(
                                latest_map.get("map_version") or 0
                            ),
                        }
                    )
            claimed_ids = [
                str(change.get("milestone_id") or "").strip()
                for change in list(observer_result.get("applied_changes") or [])
                if isinstance(change, dict)
                and change.get("field") == "milestone.status"
                and change.get("value") == "awaiting_user_acceptance"
                and str(change.get("milestone_id") or "").strip()
            ]
            if claimed_ids or claim_record.get("status") == "not_submitted":
                claim_record.update(
                    {
                        "status": (
                            "awaiting_user_acceptance"
                            if claimed_ids
                            else str(observer_result.get("result") or "not_submitted")
                        ),
                        "claimed_milestone_ids": claimed_ids,
                        "observer_review_event_id": str(
                            observer_result.get("review_event_id") or ""
                        )
                        or None,
                        "map_version_before": observer_result.get("map_version_before"),
                        "map_version_after": observer_result.get("map_version_after"),
                    }
                )
        except Exception as claim_err:
            claim_record.update(
                {
                    "status": "submission_failed",
                    "error": str(claim_err)[:2000],
                }
            )
            log_warning(
                "[ProjectMap] Failed to submit Execution Action milestone claim:",
                claim_err,
            )

    try:
        return record_execution_action_project_map_claim(
            project_path,
            session_id,
            action_id,
            claim=claim_record,
        )
    except Exception as persist_err:
        log_warning(
            "[ExecutionAction] Failed to persist Project Map claim outcome:",
            persist_err,
        )
        return execution_session


def _project_terminal_execution_action(
    *,
    project_path: str,
    execution_session: dict[str, Any],
    action_id: str,
    completed: bool,
    result_digest: dict[str, Any],
    output_files: list[str],
) -> dict[str, Any]:
    """Publish durable completion independently of optional milestone review.

    Neither a failed projection nor a failed claim may suppress the terminal
    event or Runtime-slot release. Plan reads can retry a failed projection.
    """
    def project() -> None:
        try:
            _project_execution_action_to_plan(project_path, execution_session, action_id)
        except Exception as projection_error:
            log_warning("[ExecutionAction] Failed to project terminal Action:", action_id, projection_error)

    project()
    if completed:
        try:
            execution_session = _submit_execution_action_project_map_claim(
                project_path=project_path,
                execution_session=execution_session,
                result_digest=result_digest,
                output_files=output_files,
                action_id=action_id,
            )
        except Exception as claim_error:
            log_warning("[ExecutionAction] Failed to finalize milestone claim:", action_id, claim_error)
        project()
    return execution_session


def _apply_strict_acceptance_demotion(
    *,
    action_status: str,
    technical_summary: str,
    acceptance_check: dict[str, Any] | None,
    result_digest: dict[str, Any] | None = None,
    source_request: str = "",
) -> tuple[str, str]:
    """Original-request tasks need a pass; historical tasks retain strict opt-in.

    A source-bearing task never publishes on failed/error/skipped. Historical
    tasks without source_request keep the previous configurable strict behavior.
    When a digest dict is supplied it is annotated in place so the record shows
    the gate verdict alongside the loop's own ``goal_status`` self-review.
    """
    required_block = required_acceptance_blocked(source_request, acceptance_check)
    if action_status != "completed" or not (required_block or acceptance_gate_blocks_completion(acceptance_check)):
        return action_status, technical_summary
    if isinstance(result_digest, dict):
        result_digest["acceptance_gate_blocked"] = True
        result_digest["goal_status"] = "partially_met"
    detail = str((acceptance_check or {}).get("detail") or "").strip()[:300]
    note = "[Acceptance Gate] Strict mode: deliverables do not satisfy the original request."
    if required_block and not acceptance_gate_blocks_completion(acceptance_check):
        note = "[Acceptance Gate] Original-request acceptance did not pass; outputs retained, not published."
    if detail:
        note = f"{note} {detail}"
    return "needs_attention", f"{technical_summary} {note}".strip()


def run_worker_task_async(worker_params):
    _dispatch_task_id = str(worker_params.get("_dispatch_task_id") or "")
    log_info("[WorkerTask] started:", _dispatch_task_id, "node=", worker_params.get("task_id"))

    task_id = worker_params.get("task_id")
    current_folder = worker_params.get("current_folder")
    execution_session_id = str(worker_params.get("execution_session_id") or "").strip()
    execution_action_id = str(worker_params.get("_session_action_id") or "").strip()
    worker_type = worker_params.get("worker_type")
    instruction = str(worker_params.get("instruction") or "").strip()
    selected_roster_entry_id = str(worker_params.get("selected_roster_entry_id") or "").strip()
    try:
        selected_worker_id = int(worker_params.get("worker_id") or 0)
    except Exception:
        selected_worker_id = 0
    if worker_type and current_folder and instruction and not execution_action_id:
        try:
            _append_worker_chat_message(
                current_folder,
                worker_type,
                {
                    "id": f"boss_{int(time.time() * 1000)}",
                    "role": "boss",
                    "content": f"[Task Node] {instruction}",
                    "timestamp": int(time.time() * 1000),
                },
                worker_id=selected_worker_id,
                roster_entry_id=selected_roster_entry_id,
            )
        except Exception as chat_err:
            log_warning("[Worker Chat] Failed to append task-node context:", chat_err)
    if current_folder and execution_session_id and execution_action_id:
        try:
            running_session = update_execution_action_status(
                current_folder,
                execution_session_id,
                execution_action_id,
                status="running",
                dispatch_id=_dispatch_task_id or None,
            )
            _project_execution_action_to_plan(current_folder, running_session, execution_action_id)
        except Exception as action_err:
            log_warning("[ExecutionAction] Failed to mark running:", action_err)
    try:
        if task_id and current_folder and not execution_action_id:
            plan_result = update_plan_node_runtime(
                project_path=current_folder,
                node_id=task_id,
                status="running",
                clear_error=True,
                output_files=[],
                append_outputs=False,
                extra_fields={"celery_task_id": _dispatch_task_id},
            )
            if plan_result.ok and plan_result.updated and plan_result.plan_data:
                try:
                    from backend.services.biolab.project_flow_service import publish_plan_update as _publish_plan_update

                    _publish_plan_update(current_folder, plan_result.plan_data)
                except Exception as pub_err:
                    log_warning("[WorkerTask] SSE publish failed:", pub_err)
    except Exception as e:
        log_warning("[WorkerTask] Update running status failed:", e)

    progress: dict[str, Any] = {"finished": False, "generation_started": False}
    watchdog = _start_worker_task_preflight_watchdog(worker_params, progress)

    def log_callback(folder, task_id, worker_type, log_type, content, extra_data=None):
        raw_content = str(content or "")
        if "Kernel turn " in raw_content or raw_content.startswith("Attempt "):
            progress["generation_started"] = True
        _push_worker_log(folder, task_id, worker_type, log_type, content, extra_data)

    try:
        _prepare_runtime_dependencies_before_task(
            worker_params,
            log_callback=log_callback,
        )
        result = run_worker_task_sync(worker_params, push_log_callback=log_callback)
        progress["finished"] = True
        if watchdog is not None:
            watchdog.cancel()
        if current_folder and execution_session_id and execution_action_id:
            result_status = str(result.get("status") or "").strip().lower()
            output_files = [
                str(item).strip()
                for item in list(result.get("output_files") or [])
                if str(item).strip()
            ]
            notebook_path = next(
                (item for item in output_files if item.lower().endswith(".ipynb")),
                None,
            )
            if not notebook_path:
                output_dir = str(worker_params.get("output_dir") or "").strip().replace("\\", "/").strip("/")
                candidate = f"{output_dir}/analysis_session.ipynb" if output_dir else ""
                if candidate and os.path.isfile(os.path.join(current_folder, *candidate.split("/"))):
                    notebook_path = candidate
                    if candidate not in output_files:
                        output_files.append(candidate)
            execution_succeeded = result_status in {"success", "completed", "done"}
            result_digest = (
                dict(result.get("result_digest") or {})
                if isinstance(result.get("result_digest"), dict)
                else {}
            )
            acceptance_check = (
                dict(result.get("acceptance_check"))
                if isinstance(result.get("acceptance_check"), dict)
                else None
            )
            completed = execution_succeeded and result_digest_completes_action(result_digest)
            action_status = (
                "completed"
                if completed
                else ("needs_attention" if execution_succeeded else "failed")
            )
            technical_summary = _execution_action_technical_summary(
                result,
                execution_succeeded=execution_succeeded,
                output_files=output_files,
            )
            action_status, technical_summary = _apply_strict_acceptance_demotion(
                action_status=action_status,
                technical_summary=technical_summary,
                acceptance_check=acceptance_check,
                result_digest=result_digest,
                source_request=str(worker_params.get("source_request") or ""),
            )
            completed = completed and action_status == "completed"
            try:
                terminal_session = update_execution_action_status(
                    current_folder,
                    execution_session_id,
                    execution_action_id,
                    status=action_status,
                    dispatch_id=_dispatch_task_id or None,
                    summary=technical_summary,
                    output_files=output_files,
                    notebook_path=notebook_path,
                    result_digest=result_digest,
                    error=str(result.get("error") or "") if not execution_succeeded else "",
                    acceptance_check=acceptance_check,
                )
                terminal_session = _project_terminal_execution_action(
                    project_path=current_folder,
                    execution_session=terminal_session,
                    action_id=execution_action_id,
                    completed=completed,
                    result_digest=result_digest,
                    output_files=output_files,
                )
                result["execution_session"] = build_execution_session_summary(
                    current_folder,
                    execution_session_id,
                )
                result["execution_action"] = _execution_action_from_session_payload(
                    result["execution_session"], execution_action_id
                )
            except Exception as action_err:
                log_warning("[ExecutionAction] Failed to record terminal result:", action_err)
        log_info("[WorkerTask] finished:", _dispatch_task_id, "status=", result.get("status"))
        return result
    except Exception as exc:
        progress["finished"] = True
        if watchdog is not None:
            watchdog.cancel()
        error_text = f"{exc}\n{traceback.format_exc(limit=20)}"
        log_warning("[WorkerTask] failed:", _dispatch_task_id, error_text[:2000])
        if current_folder and execution_session_id and execution_action_id:
            try:
                failed_session = update_execution_action_status(
                    current_folder,
                    execution_session_id,
                    execution_action_id,
                    status="failed",
                    dispatch_id=_dispatch_task_id or None,
                    summary="The Specialist execution failed before completion.",
                    error=error_text[:8000],
                )
                _project_execution_action_to_plan(current_folder, failed_session, execution_action_id)
            except Exception as action_err:
                log_warning("[ExecutionAction] Failed to record exception:", action_err)
        _mark_worker_task_failed_from_runner(worker_params, error_text, log_prefix="Task failed")
        raise


def _confirmed_tool_loop_message(action: dict[str, Any], action_id: str, project_path: str = "") -> str:
    context = ""
    if project_path and action.get("task_root_dir"):
        from backend.services.files.task_bundle_service import execution_context
        context = execution_context(project_path, action)
    official_relative_output_dir = str(
        action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
        or f"outputs/{action_id}"
    ).strip().replace("\\", "/").strip("/")
    relative_output_dir = str(
        action.get("runtime_output_dir")
        or action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
        or f"outputs/{action_id}"
    ).strip().replace("\\", "/").strip("/")
    output_dir = f"/workspace/project_data/{relative_output_dir}"
    runtime_expected_outputs = []
    for raw_output in list(action.get("expected_outputs") or []):
        expected_output = str(raw_output or "").strip().replace("\\", "/")
        if expected_output == official_relative_output_dir:
            expected_output = relative_output_dir
        elif expected_output.startswith(f"{official_relative_output_dir}/"):
            expected_output = (
                f"{relative_output_dir}/"
                f"{expected_output[len(official_relative_output_dir) + 1:]}"
            )
        runtime_expected_outputs.append(expected_output)
    categories = ", ".join(STANDARD_OUTPUT_DIRECTORIES)
    source_request = str(action.get("source_request") or "").strip()[:8000]
    source_request_block = (
        "\n=== ORIGINAL REQUEST (verbatim; authoritative for constraints, answer options, and output format) ===\n"
        f"{source_request}\n"
        "=== END ORIGINAL REQUEST ===\n"
    ) if source_request else ""
    return (
        "[Confirmed Execution Action]\n"
        "The user confirmed this task contract. Complete it now through the Tool Call loop.\n\n"
        f"Title: {str(action.get('title') or '').strip()}\n"
        f"Task number: {str(action.get('task_no') or '').strip()}\n"
        f"Instruction: {str(action.get('instruction') or '').strip()}\n"
        f"{source_request_block}"
        f"Specialist plan: {json.dumps(list(action.get('specialist_plan') or []), ensure_ascii=False)}\n"
        f"Approved change scope and strategy (not evidence of execution): {json.dumps(action.get('change_assessment') or {}, ensure_ascii=False)}\n"
        "Apply omissions/deletions only to this attempt's new result set; do not delete raw inputs or frozen earlier deliveries.\n"
        f"Suggested Skill references (load on demand; not permissions): {json.dumps(list(action.get('planned_skills') or []), ensure_ascii=False)}\n"
        f"Unresolved Skill references: {json.dumps(list(action.get('skill_warnings') or []), ensure_ascii=False)}\n"
        f"User-provided task reference files (explicitly attached by the user): {json.dumps(list(action.get('user_references') or []), ensure_ascii=False)}\n"
        f"Inputs: {json.dumps(list(action.get('inputs') or []), ensure_ascii=False)}\n"
        f"{context}\n"
        f"Expected outputs for this Runtime attempt: {json.dumps(runtime_expected_outputs, ensure_ascii=False)}\n"
        f"Completion criteria: {json.dumps(list(action.get('completion_criteria') or []), ensure_ascii=False)}\n"
        f"Code provenance: {json.dumps(action.get('code_provenance') or {}, ensure_ascii=False)}\n\n"
        f"Runtime output directory: {output_dir}\n"
        f"Output categories: {categories}. Save figures under plots/, tables under "
        "tables/, reusable code under scripts/, and serialized analysis objects under "
        "objects/. Put the user-facing task report at report.md. manifest.json is "
        "managed by the platform and must not be overwritten. task_card.json, contract.json, "
        "run.json and events.jsonl are also platform metadata. Do not edit them during execution.\n"
        "Use list_dir/read_file/run_shell/write_file/edit_file as needed. Every generated "
        "artifact must be written under the durable output directory. After every Tool "
        "Result, decide the next call from the real evidence. "
        "The Expected outputs above use the official task execution folder; preserve "
        "their relative plots/tables/scripts/objects/report.md paths under this Runtime "
        "output directory. Never overwrite outputs from earlier execution runs. "
        "Read the actual outputs and give the user a concise result-oriented final answer. Do not "
        "stop at merely saying that files were generated."
    )


def _dispatch_confirmed_tool_loop_action(
    *,
    current_folder: str,
    session_id: str,
    action_id: str,
    confirmed_session: dict[str, Any],
    worker_record: Any,
    worker_name: str,
) -> tuple[dict[str, Any], int]:
    from backend.services.mapcore.binding import require_legacy
    require_legacy(current_folder, "Legacy Tool Call dispatch")
    action = get_execution_action(current_folder, session_id, action_id) or {}
    execution_run_id = str(action.get("execution_run_id") or "")
    runtime_action = runtime_task_action(action)
    specialist_instance_id = str(
        confirmed_session.get("specialist_instance_id") or ""
    ).strip()
    # Skill plans are advisory, not an execution whitelist. The loop receives
    # the current catalog and records successful reads as they happen.
    skill_playbook_override = None  # The Agent resolves the live catalog at start.
    try:
        confirmed_session, runtime_slot = reserve_execution_runtime_slot(
            current_folder,
            session_id,
            action_id,
        )
    except ValueError as slot_error:
        return {
            "code": 409,
            "msg": str(slot_error),
            "data": {
                "execution_session": build_execution_session_summary(
                    current_folder, session_id
                )
            },
        }, 409
    if runtime_slot is None:
        _project_execution_action_to_plan(current_folder, confirmed_session, action_id)
        summary = build_execution_session_summary(current_folder, session_id) or {}
        queued_action = get_execution_action(current_folder, session_id, action_id)
        return {
            "code": 202,
            "msg": "Execution Action confirmed and queued for Runtime capacity.",
            "data": {
                "dispatch_id": None,
                "execution_action": queued_action,
                "execution_session": summary,
            },
        }, 202
    output_root = str(
        runtime_action.get("output_dir")
        or (runtime_action.get("output_bundle") or {}).get("root_path")
        or f"outputs/{action_id}"
    ).strip()
    metadata = (
        dict(confirmed_session.get("metadata") or {})
        if isinstance(confirmed_session.get("metadata"), dict)
        else {}
    )
    worker_id = max(0, int(confirmed_session.get("worker_id") or 0))
    worker_type = str(confirmed_session.get("worker_type") or "").strip()
    roster_entry_id = str(metadata.get("roster_entry_id") or "").strip()

    def _push_action_session_event(log_type: str, message: str) -> None:
        # A model connection can fail before the first Tool Call. Terminal
        # events must carry authoritative state even when trace length is zero.
        # Select only the callback's action in this snapshot: another Action in
        # the same Session may currently be selected or running concurrently.
        try:
            snapshot = build_execution_session_summary(
                current_folder, session_id, refresh_dependencies=False
            ) or {}
        except Exception as summary_error:
            log_warning("[ExecutionAction] Failed to build terminal summary:", summary_error)
            snapshot = get_execution_session(current_folder, session_id) or {}
        selected = next(
            (dict(item) for item in list(snapshot.get("actions") or [])
             if isinstance(item, dict) and str(item.get("action_id") or "") == action_id),
            None,
        )
        if selected is not None and execution_run_id and selected.get("execution_run_id") != execution_run_id:
            return  # A new run superseded this callback while finalizing.
        if selected is not None:
            snapshot = {**snapshot, "selected_action_id": action_id, "current_action": selected}
        _push_worker_log(
            current_folder,
            action_id,
            worker_type,
            log_type,
            message,
            extra_data={
                "execution_session": snapshot,
                "execution_session_id": session_id,
                "execution_action_id": action_id,
                "execution_run_id": execution_run_id,
                "worker_id": worker_id,
                "worker_name": worker_name,
                "roster_entry_id": roster_entry_id,
            },
        )

    def _on_output(chunk: str) -> None:
        # Raw command output is attached to the matching completed Tool Call.
        # Duplicating it as a generic worker log makes Events look like the
        # Tool Call trace and leaves the dedicated Tool Calls view ambiguous.
        return None

    def _on_progress(step: str) -> None:
        _push_worker_log(
            current_folder,
            action_id,
            worker_type,
            "log",
            str(step),
            extra_data={
                "execution_session_id": session_id,
                "execution_action_id": action_id,
                "execution_run_id": execution_run_id,
                "worker_id": worker_id,
                "worker_name": worker_name,
                "roster_entry_id": roster_entry_id,
            },
        )

    def _on_tool_event(phase: str, record: dict[str, Any]) -> None:
        try:
            updated = record_execution_action_tool_event(
                current_folder,
                session_id,
                action_id,
                phase=phase,
                call=record,
                execution_run_id=execution_run_id or None,
            )
            _project_execution_action_to_plan(current_folder, updated, action_id)
            _push_worker_log(
                current_folder,
                action_id,
                worker_type,
                f"tool_call_{phase}",
                str(
                    record.get("decision_summary")
                    or record.get("result")
                    or f"{record.get('tool') or 'Tool'} {phase}"
                )[:4000],
                extra_data={
                    "execution_session": updated,
                    "execution_session_id": session_id,
                    "execution_action_id": action_id,
                    "execution_run_id": execution_run_id,
                    "tool_call": record,
                    "worker_id": worker_id,
                    "worker_name": worker_name,
                    "roster_entry_id": roster_entry_id,
                },
            )
        except Exception as exc:
            log_warning("[ExecutionAction] Failed to persist Tool Call:", exc)

    def _on_event(status: str, record: dict[str, Any]) -> None:
        latest = get_execution_action(current_folder, session_id, action_id) or {}
        if execution_run_id and latest.get("execution_run_id") != execution_run_id:
            log_warning("[ExecutionAction] Ignoring callback from previous execution", execution_run_id)
            return
        final_output_root = output_root
        normalized_status = str(status or "").strip().lower()
        stopped = normalized_status in {"cancelled", "stopped"}
        final_reply = str(record.get("reply") or "").strip()
        tool_trace = [
            dict(item)
            for item in list(record.get("tool_trace") or latest.get("tool_calls") or [])
            if isinstance(item, dict)
        ]
        success = normalized_status == "done" and bool(
            record.get("success", True)
        )
        if not stopped:
            try:
                finalize_task_report(
                    current_folder,
                    action=runtime_action,
                    status="completed" if success else "failed",
                    summary=final_reply or str(record.get("error") or ""),
                )
            except Exception as report_error:
                log_warning("[ExecutionAction] Failed to finalize task report:", report_error)
        try:
            bundle = build_output_bundle(
                project_path=current_folder,
                root_path=final_output_root,
            )
        except Exception as bundle_error:
            log_warning("[ExecutionAction] Failed to inspect Tool Call outputs:", bundle_error)
            bundle = {"root_path": final_output_root, "files": []}
        output_files = [
            str(item.get("path") or "").strip()
            for item in list(bundle.get("files") or [])
            if isinstance(item, dict) and str(item.get("path") or "").strip()
        ]
        try:
            update_task_output_manifest(
                current_folder,
                action=runtime_action,
                status="cancelled" if stopped else ("completed" if success else "failed"),
                artifacts=output_files,
            )
            bundle = build_output_bundle(
                project_path=current_folder,
                root_path=final_output_root,
            )
            output_files = [
                str(item.get("path") or "").strip()
                for item in list(bundle.get("files") or [])
                if isinstance(item, dict) and str(item.get("path") or "").strip()
            ]
        except Exception as manifest_error:
            log_warning("[ExecutionAction] Failed to update output manifest:", manifest_error)
        if stopped:
            try:
                latest_action = get_execution_action(current_folder, session_id, action_id) or {}
                if str(latest_action.get("status") or "").strip().lower() != "cancelled":
                    stopped_session = stop_execution_action(
                        current_folder,
                        session_id,
                        action_id,
                        expected_action_version=max(1, int(latest_action.get("version") or 1)),
                        actor_id="runtime-stop",
                        reason=(
                            final_reply
                            or str(record.get("error") or "").strip()
                            or "The Runtime acknowledged the stop request."
                        ),
                        output_bundle=bundle,
                    )
                    _project_terminal_execution_action(
                        project_path=current_folder,
                        execution_session=stopped_session,
                        action_id=action_id,
                        completed=False,
                        result_digest={},
                        output_files=output_files,
                    )
                release_execution_runtime_slot(
                    current_folder,
                    session_id,
                    action_id,
                    status="cancelled",
                )
                _drain_waiting_tool_loop_actions(
                    current_folder=current_folder,
                    session_id=session_id,
                    worker_record=worker_record,
                    worker_name=worker_name,
                )
            except Exception as stop_error:
                log_warning("[ExecutionAction] Failed to reconcile stopped Tool Call loop:", stop_error)
            _push_action_session_event(
                "stopped",
                final_reply or str(record.get("error") or "The Runtime acknowledged the stop request."),
            )
            return
        acceptance_check: dict[str, Any] | None = None
        if success:
            try:
                acceptance_check = run_tool_loop_acceptance_gate(
                    source_request=str(action.get("source_request") or ""),
                    instruction=str(action.get("instruction") or ""),
                    project_path=current_folder,
                    output_dir=final_output_root,
                    output_files=output_files,
                    final_answer=final_reply,
                )
            except Exception as gate_err:
                log_warning("[Acceptance Gate] Unavailable; evaluating publication policy:", gate_err)
                acceptance_check = {"status": "error", "detail": str(gate_err)[:300]}
            if acceptance_check.get("status") != "skipped":
                _on_progress(
                    f"[Acceptance Gate] status={acceptance_check.get('status')}: "
                    f"{str(acceptance_check.get('detail') or '')[:300]}"
                )
            if acceptance_check.get("status") == "repaired":
                # The repair turn may have rewritten or added deliverable files.
                try:
                    bundle = build_output_bundle(
                        project_path=current_folder,
                        root_path=final_output_root,
                    )
                    output_files = [
                        str(item.get("path") or "").strip()
                        for item in list(bundle.get("files") or [])
                        if isinstance(item, dict) and str(item.get("path") or "").strip()
                    ]
                except Exception as bundle_error:
                    log_warning("[ExecutionAction] Failed to re-inspect repaired outputs:", bundle_error)
        acceptance_authorized = not (
            required_acceptance_blocked(str(action.get("source_request") or ""), acceptance_check)
            or acceptance_gate_blocks_completion(acceptance_check))
        current_after_gate = get_execution_action(current_folder, session_id, action_id) or {}
        if (current_after_gate.get("status") in {"stopping", "cancelled", "interrupted"}
                or execution_run_id and current_after_gate.get("execution_run_id") != execution_run_id):
            return
        if success and acceptance_authorized and str(action.get("runtime_output_dir") or "").strip() != str(
            action.get("output_dir") or ""
        ).strip():
            try:
                publish_result = publish_task_output_attempt(
                    current_folder,
                    action=action,
                )
                final_output_root = str(action.get("output_dir") or "").strip()
                bundle = build_output_bundle(
                    project_path=current_folder,
                    root_path=final_output_root,
                )
                output_files = [
                    str(item.get("path") or "").strip()
                    for item in list(bundle.get("files") or [])
                    if isinstance(item, dict) and str(item.get("path") or "").strip()
                ]
                update_task_output_manifest(
                    current_folder,
                    action=action,
                    status="completed",
                    artifacts=output_files,
                )
                bundle = build_output_bundle(
                    project_path=current_folder,
                    root_path=final_output_root,
                )
                output_files = [
                    str(item.get("path") or "").strip()
                    for item in list(bundle.get("files") or [])
                    if isinstance(item, dict) and str(item.get("path") or "").strip()
                ]
                record["publish_result"] = publish_result
            except Exception as publish_error:
                success = False
                record["error"] = (
                    "The replacement ran but its staged outputs could not be published: "
                    f"{publish_error}"
                )
                log_warning(
                    "[ExecutionAction] Failed to publish replacement outputs:",
                    publish_error,
                )
        evidence = [
            {
                "claim": f"Generated output: {path}",
                "source": path,
                "selector": "artifact",
            }
            for path in output_files[:50]
        ]
        if tool_trace and success and final_reply:
            last_call = tool_trace[-1]
            evidence.append(
                {
                    "claim": "The Specialist formed its final answer after the recorded Tool Call results.",
                    "source": f"runtime://tool-call/{str(last_call.get('call_id') or len(tool_trace))}",
                    "selector": "tool result",
                }
            )
        goal_status = "met" if success and tool_trace else "needs_review"
        limitations = []
        if not tool_trace:
            limitations.append("No Tool Call result was recorded for this confirmed action.")
        if not success:
            limitations.append(str(record.get("error") or final_reply or "The Tool Call loop failed."))
        result_digest = {
            "schema_version": 1,
            "result_id": f"res_{uuid.uuid4().hex[:20]}",
            "action_id": action_id,
            "termination_reason": record.get("termination_reason") or ("completed" if success else "unknown"),
            "review_status": "reviewed" if goal_status == "met" else "needs_attention",
            "direct_answer": final_reply,
            "key_observations": [final_reply[:1200]] if final_reply else [],
            "evidence": evidence,
            "limitations": limitations,
            "goal_status": goal_status,
            "next_step": "" if goal_status == "met" else "Review the Tool Call results and continue the task.",
            "artifacts": output_files,
            "reviewed_at": int(time.time() * 1000),
        }
        terminal_status = "completed" if goal_status == "met" else ("failed" if not success else "needs_attention")
        technical_summary = (
            f"Tool Call loop {'succeeded' if success else 'failed'}. "
            f"{len(tool_trace)} call(s) recorded and {len(output_files)} file(s) found "
            "(including platform report/manifest)."
        )
        if not success:
            technical_summary += f" Reason: {str(record.get('error') or final_reply or 'Unknown loop error')[:1500]}"
        terminal_status, technical_summary = _apply_strict_acceptance_demotion(
            action_status=terminal_status,
            technical_summary=technical_summary,
            acceptance_check=acceptance_check,
            result_digest=result_digest,
            source_request=str(action.get("source_request") or ""),
        )
        try:
            terminal_session = update_execution_action_status(
                current_folder,
                session_id,
                action_id,
                status=terminal_status,
                dispatch_id=str(record.get("job_id") or "").strip() or None,
                summary=technical_summary,
                output_files=output_files,
                result_digest=result_digest,
                error=str(record.get("error") or "") if not success else "",
                execution_run_id=execution_run_id or None,
                acceptance_check=acceptance_check,
            )
            try:
                terminal_session = update_execution_action_output_bundle(
                    current_folder,
                    session_id,
                    action_id,
                    bundle,
                )
            except Exception as bundle_error:
                log_warning("[ExecutionAction] Failed to persist terminal output bundle:", action_id, bundle_error)
            terminal_session = _project_terminal_execution_action(
                project_path=current_folder,
                execution_session=terminal_session,
                action_id=action_id,
                completed=terminal_status == "completed",
                result_digest=result_digest,
                output_files=output_files,
            )
            if final_reply:
                _append_worker_chat_message(
                    current_folder,
                    worker_type,
                    {
                        "id": f"worker_{int(time.time() * 1000)}",
                        "role": "worker",
                        "content": final_reply,
                        "timestamp": int(time.time() * 1000),
                        "execution_action": _execution_action_from_session_payload(terminal_session, action_id),
                        "execution_session_id": session_id,
                    },
                    worker_id=worker_id,
                    roster_entry_id=roster_entry_id,
                )
            _push_action_session_event(
                "done" if terminal_status == "completed" else "error",
                technical_summary,
            )
            release_execution_runtime_slot(
                current_folder,
                session_id,
                action_id,
                status=terminal_status,
            )
            _drain_waiting_tool_loop_actions(
                current_folder=current_folder,
                session_id=session_id,
                worker_record=worker_record,
                worker_name=worker_name,
            )
        except Exception as exc:
            log_warning("[ExecutionAction] Failed to finalize Tool Call loop:", exc)
            try:
                release_execution_runtime_slot(
                    current_folder,
                    session_id,
                    action_id,
                    status="failed",
                )
            except Exception as slot_release_error:
                log_warning(
                    "[ExecutionAction] Failed to release Runtime slot after finalize error:",
                    slot_release_error,
                )
            else:
                _drain_waiting_tool_loop_actions(
                    current_folder=current_folder,
                    session_id=session_id,
                    worker_record=worker_record,
                    worker_name=worker_name,
                )

    try:
        prepare_task_output_layout(current_folder, action=runtime_action)
        queued_session = update_execution_action_status(
            current_folder,
            session_id,
            action_id,
            status="queued",
        )
        _project_execution_action_to_plan(current_folder, queued_session, action_id)
        job_id = dispatch_agent_turn(
            worker_id=worker_id,
            worker=worker_record,
            user_message=_confirmed_tool_loop_message(action, action_id, current_folder),
            # Every concurrent Action gets an isolated Agent transcript while
            # chat messages continue to use the visible Specialist roster ID.
            roster_entry_id=f"{roster_entry_id}--{action_id}--{execution_run_id or 'legacy'}",
            specialist_instance_id=specialist_instance_id,
            mode="project-execution",
            work_dir=current_folder,
            project_path=current_folder,
            container_workdir=PROJECT_DATA_MOUNT,
            on_output=_on_output,
            on_progress=_on_progress,
            on_tool_event=_on_tool_event,
            on_control_event=lambda _phase, updated: _project_execution_action_to_plan(current_folder, updated, action_id),
            on_event=_on_event,
            gateway_context={
                "gateway_message_id": metadata.get("gateway_message_id"),
                "gateway_session_id": metadata.get("gateway_session_id"),
                "execution_session_id": session_id,
                "execution_action_id": action_id,
                "execution_run_id": execution_run_id,
                "task_root_dir": action.get("task_root_dir"),
            },
            skill_playbook_override=skill_playbook_override,
        )
        latest_session = get_execution_session(current_folder, session_id) or {}
        latest_action = get_execution_action(current_folder, session_id, action_id) or {}
        if str(latest_action.get("status") or "").strip().lower() in {
            "confirmed",
            "queued",
            "running",
        }:
            running_session = update_execution_action_status(
                current_folder,
                session_id,
                action_id,
                status="running",
                dispatch_id=job_id,
            )
            running_session = mark_execution_runtime_slot_running(
                current_folder,
                session_id,
                action_id,
                dispatch_id=job_id,
            )
            _project_execution_action_to_plan(current_folder, running_session, action_id)
    except Exception as dispatch_error:
        failed_session = update_execution_action_status(
            current_folder,
            session_id,
            action_id,
            status="failed",
            summary="The confirmed Tool Call loop could not be started.",
            error=str(dispatch_error),
        )
        try:
            release_execution_runtime_slot(
                current_folder,
                session_id,
                action_id,
                status="failed",
            )
        except Exception as slot_release_error:
            log_warning(
                "[ExecutionAction] Failed to release Runtime slot:",
                slot_release_error,
            )
        _project_execution_action_to_plan(current_folder, failed_session, action_id)
        return {
            "code": 503,
            "msg": "The confirmed Tool Call loop could not be started.",
            "data": {"reason": str(dispatch_error), "execution_session": build_execution_session_summary(current_folder, session_id)},
        }, 503

    summary = build_execution_session_summary(current_folder, session_id)
    return {
        "code": 200,
        "msg": "Tool Call loop started.",
        "data": {
            "dispatch_id": job_id,
            "execution_action": summary.get("current_action"),
            "execution_session": summary,
            "gateway_message_id": metadata.get("gateway_message_id"),
            "gateway_session_id": metadata.get("gateway_session_id"),
            "specialist_instance_id": specialist_instance_id or None,
            "worker_name": worker_name,
        },
    }, 200


def _drain_waiting_tool_loop_actions(
    *,
    current_folder: str,
    session_id: str,
    worker_record: Any,
    worker_name: str,
) -> None:
    """Start the oldest capacity-queued Action after one Runtime slot is released."""

    waiting = list_waiting_execution_actions(current_folder, session_id)
    if not waiting:
        return
    next_action = waiting[0]
    next_action_id = str(next_action.get("action_id") or "").strip()
    if not next_action_id:
        return
    latest_session = get_execution_session(current_folder, session_id)
    if not isinstance(latest_session, dict):
        return
    response, status_code = _dispatch_confirmed_tool_loop_action(
        current_folder=current_folder,
        session_id=session_id,
        action_id=next_action_id,
        confirmed_session=latest_session,
        worker_record=worker_record,
        worker_name=worker_name,
    )
    if status_code >= 400:
        log_warning(
            "[ExecutionAction] Failed to start queued Runtime Action:",
            next_action_id,
            response.get("msg"),
        )


@worker_bp.route("/execution-session/actions", methods=["GET"])
def get_execution_session_actions_endpoint():
    """Return the canonical Action Session without probing or mutating Runtime state."""

    args = _get_execution_session_request_args()
    data, resolved = _resolve_execution_session_request(
        **args,
        session_protocol=EXECUTION_ACTION_SESSION_PROTOCOL,
        refresh_dependencies=False,
        create_specialist_if_missing=False,
    )
    if resolved is None:
        return jsonify(data), int((data or {}).get("code") or 400)

    current_folder = _normalize_execution_session_folder(args.get("folder"))
    session_id = str(
        ((data or {}).get("execution_session") or {}).get("session_id") or ""
    ).strip()
    details = build_execution_session_details(
        current_folder,
        session_id,
        refresh_dependencies=False,
    )
    if not details:
        return jsonify({"code": 404, "msg": "Execution Action Session not found"}), 404
    data["execution_session"] = details
    return jsonify({"code": 200, "msg": "ok", "data": data}), 200


@worker_bp.route("/execution-session/actions/cancel", methods=["POST"])
def cancel_execution_session_action_endpoint():
    """Cancel one exact unconfirmed Action and retain its audit record."""

    payload = request.get_json(silent=True) or {}
    cancel_scope = str(payload.get("cancel_scope") or "task")
    if cancel_scope not in {"task", "update"}:
        return jsonify({"code": 400, "msg": "Invalid cancellation scope"}), 400
    current_folder = _normalize_execution_session_folder(
        str(
            payload.get("current_folder")
            or payload.get("folder")
            or payload.get("project_path")
            or ""
        ).strip()
    )
    session_id = str(
        payload.get("execution_session_id") or payload.get("session_id") or ""
    ).strip()
    action_id = str(payload.get("action_id") or "").strip()
    reason = str(payload.get("reason") or "").strip() or (
        "User cancelled this task card before execution."
    )
    try:
        expected_action_version = int(payload.get("expected_action_version") or 0)
    except (TypeError, ValueError):
        expected_action_version = 0
    if not current_folder or not session_id or not action_id or expected_action_version <= 0:
        return jsonify({
            "code": 400,
            "msg": (
                "current_folder, execution_session_id, action_id and "
                "expected_action_version are required"
            ),
        }), 400

    session = get_execution_session(current_folder, session_id)
    if not isinstance(session, dict):
        return jsonify({"code": 404, "msg": "Execution session not found"}), 404
    action = _execution_action_from_session_payload(session, action_id)
    if not isinstance(action, dict):
        return jsonify({"code": 404, "msg": "Execution action not found"}), 404
    actor_id = "user-ui-cancellation"
    try:
        prepared = worker_gateway.prepare_execution_session_command(
            {
                "current_folder": current_folder,
                "execution_session_id": session_id,
                "action_id": action_id,
                "worker_id": int(session.get("worker_id") or 0) or None,
                "worker_type": str(session.get("worker_type") or "").strip() or None,
                "specialist_instance_id": str(
                    session.get("specialist_instance_id") or ""
                ).strip()
                or None,
                "selected_roster_entry_id": str(
                    (
                        ((session.get("metadata") or {}).get("roster_entry_id"))
                        if isinstance(session.get("metadata"), dict)
                        else ""
                    )
                    or ""
                ).strip()
                or None,
                "expected_action_version": expected_action_version,
                "reason": reason,
            },
            action="action.cancel",
            execution_session_id=session_id,
            actor_id=actor_id,
        )
        cancelled_session = cancel_execution_action(
            current_folder,
            session_id,
            action_id,
            expected_action_version=expected_action_version,
            actor_id=actor_id,
            reason=reason,
            **({"cancel_scope": "update"} if cancel_scope == "update" else {}),
        )
        trashed_output_dirs = [] if cancel_scope == "update" else trash_task_outputs(
            current_folder,
            task_no=str(action.get("task_no") or "").strip(),
            output_dirs=[
                str(action.get("output_dir") or "").strip(),
                str(
                    ((action.get("output_bundle") or {}).get("root_path"))
                    if isinstance(action.get("output_bundle"), dict)
                    else ""
                ).strip(),
            ],
            action_id=action_id,
        )
        _project_execution_action_to_plan(
            current_folder,
            cancelled_session,
            action_id,
        )
    except ValueError as exc:
        return jsonify({
            "code": 409,
            "msg": str(exc),
            "data": {
                "action_id": action_id,
                "expected_action_version": expected_action_version,
            },
        }), 409

    summary = build_execution_session_summary(current_folder, session_id)
    cancelled_action = _execution_action_from_session_payload(summary, action_id) or {}
    return jsonify({
        "code": 200,
        "msg": "Execution action cancelled.",
        "data": {
            "execution_action": cancelled_action,
            "execution_session": summary,
            "gateway_message_id": prepared.envelope.message_id,
            "trashed_output_dirs": trashed_output_dirs,
        },
    }), 200


def _set_execution_session_action_pause(paused: bool):
    """Pause/resume one Tool Call loop without affecting other Actions."""
    payload = request.get_json(silent=True) or {}
    current_folder = _normalize_execution_session_folder(
        str(payload.get("current_folder") or payload.get("folder") or payload.get("project_path") or "").strip()
    )
    session_id = str(payload.get("execution_session_id") or payload.get("session_id") or "").strip()
    action_id = str(payload.get("action_id") or "").strip()
    try:
        expected_version = int(payload.get("expected_action_version") or 0)
    except (TypeError, ValueError):
        expected_version = 0
    if not current_folder or not session_id or not action_id or expected_version <= 0:
        return jsonify({"code": 400, "msg": "current_folder, execution_session_id, action_id and expected_action_version are required"}), 400
    session = get_execution_session(current_folder, session_id)
    action = _execution_action_from_session_payload(session or {}, action_id)
    if not isinstance(action, dict):
        return jsonify({"code": 404, "msg": "Execution action not found"}), 404
    if str(action.get("execution_mode") or "").strip().lower() != "tool_loop":
        return jsonify({"code": 409, "msg": "Only Tool Call Actions can be paused"}), 409
    dispatch_id = str(action.get("dispatch_id") or "").strip()
    try:
        worker_id = int((session or {}).get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0 or not dispatch_id:
        return jsonify({"code": 409, "msg": "This Tool Call Action has not started yet"}), 409
    try:
        if payload.get("execution_run_id") and payload["execution_run_id"] != action.get("execution_run_id"):
            raise ValueError("Execution changed; refresh the task card")
        turn = read_turn_status(worker_id, dispatch_id) or {}
        if turn.get("status") != "running":
            raise ValueError("The Tool Call Action is no longer running")
        if not paused and action.get("pause_state") != "paused":
            raise ValueError("Wait until the Runtime acknowledges the pause")
        token = uuid.uuid4().hex
        updated = set_execution_action_pause(
            current_folder,
            session_id,
            action_id,
            paused=paused,
            expected_action_version=expected_version,
            actor_id="user-ui",
            pause_token=token,
            expected_execution_run_id=str(action.get("execution_run_id") or ""),
        )
        # Publish the request before the Runtime can acknowledge it. Otherwise
        # a late pausing projection could overwrite the actual paused state.
        _project_execution_action_to_plan(current_folder, updated, action_id)
        changed = request_turn_pause(worker_id, dispatch_id, token) if paused else request_turn_resume(worker_id, dispatch_id)
        if not changed:
            set_execution_action_pause(current_folder, session_id, action_id, paused=False,
                expected_action_version=expected_version, actor_id="runtime-pause-rejected")
            _project_execution_action_to_plan(current_folder, get_execution_session(current_folder, session_id), action_id)
            raise ValueError("The Tool Call Action is no longer running")
    except ValueError as exc:
        return jsonify({"code": 409, "msg": str(exc)}), 409
    summary = build_execution_session_summary(current_folder, session_id)
    return jsonify({
        "code": 200,
        "msg": "Pause requested; waiting for the current operation." if paused else "Execution action resumed.",
        "data": {"execution_session": summary},
    }), 200


@worker_bp.route("/execution-session/actions/pause", methods=["POST"])
def pause_execution_session_action_endpoint():
    return _set_execution_session_action_pause(True)


@worker_bp.route("/execution-session/actions/resume", methods=["POST"])
def resume_execution_session_action_endpoint():
    return _set_execution_session_action_pause(False)


@worker_bp.route("/execution-session/actions/withdraw", methods=["POST"])
def withdraw_execution_session_action_endpoint():
    from backend.services.biolab.worker.worker_execution_session_service import withdraw_execution_action
    payload = request.get_json(silent=True) or {}
    project = _normalize_execution_session_folder(str(payload.get("project_path") or ""))
    try:
        session = withdraw_execution_action(project, str(payload.get("execution_session_id") or ""),
            str(payload.get("action_id") or ""), str(payload.get("execution_run_id") or ""),
            int(payload.get("expected_action_version") or 0))
        _project_execution_action_to_plan(project, session)
        return jsonify({"code": 200, "data": build_execution_session_summary(project, session["session_id"])}), 200
    except (ValueError, OSError) as exc:
        return jsonify({"code": 409, "msg": str(exc)}), 409


def _release_paused_execution(project, session_id, action_id, execution_run_id, expected_version):
    """Wait for real loop exit before replacing a contract or deleting files."""
    session = get_execution_session(project, session_id) or {}
    action = get_execution_action(project, session_id, action_id) or {}
    if (int(expected_version or 0) != int(action.get("version") or 0)
            or execution_run_id != action.get("execution_run_id")):
        raise ValueError("Execution changed; refresh before editing")
    worker_id, job_id = int(session.get("worker_id") or 0), str(action.get("dispatch_id") or "")
    turn = read_turn_status(worker_id, job_id) or {}
    if action.get("status") == "cancelled" and turn.get("loop_exited_at"):
        return
    if (action.get("pause_state") not in {"paused", "releasing"} or turn.get("pause_state") != "paused"
            or not action.get("pause_token") or action["pause_token"] != turn.get("acknowledged_pause_token")):
        raise ValueError("Wait until the current operation has actually paused")
    from backend.services.biolab.worker.worker_execution_session_service import claim_paused_execution_release
    claim_paused_execution_release(project, session_id, action_id, execution_run_id,
        int(expected_version), action["pause_token"])
    if turn.get("status") == "running" and not request_turn_stop(worker_id, job_id):
        raise ValueError("Unable to release this paused execution")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (read_turn_status(worker_id, job_id) or {}).get("loop_exited_at"):
            latest = get_execution_action(project, session_id, action_id) or {}
            if latest.get("status") in {"confirmed", "queued", "queued_resources", "running", "reviewing"}:
                raise ValueError("Runtime exited but task state has not reconciled; refresh before editing")
            return
        time.sleep(0.05)
    raise ValueError("The old execution is exiting safely; retry shortly. No files were deleted.")


@worker_bp.route("/execution-session/actions/release-paused", methods=["POST"])
def release_paused_execution_action_endpoint():
    data = request.get_json(silent=True) or {}
    project = _normalize_execution_session_folder(str(data.get("project_path") or ""))
    try:
        if not project or not all(data.get(k) for k in ("execution_session_id", "action_id", "execution_run_id", "expected_action_version")):
            raise ValueError("Exact project, session, action and execution run are required")
        _release_paused_execution(project, data["execution_session_id"], data["action_id"],
            data["execution_run_id"], data["expected_action_version"])
        return jsonify({"code": 200, "data": {"released": True}})
    except (ValueError, TypeError) as exc:
        return jsonify({"code": 409, "msg": str(exc)}), 409


@worker_bp.route('/execution-session/actions/cancel-run', methods=['POST'])
def cancel_execution_session_run_endpoint():
    # MapCore's before-request adapter handles the verified current Run.
    # No legacy deletion fallback for an unsupported/non-bound project.
    return jsonify({'code': 409, 'msg': 'Cancel run requires the current MapCore task authority'}), 409


@worker_bp.route("/execution-session/actions/stop", methods=["POST"])
def stop_execution_session_action_endpoint():
    """Stop one exact dispatched Action and preserve its partial artifacts."""

    payload = request.get_json(silent=True) or {}
    current_folder = _normalize_execution_session_folder(
        str(
            payload.get("current_folder")
            or payload.get("folder")
            or payload.get("project_path")
            or ""
        ).strip()
    )
    session_id = str(
        payload.get("execution_session_id") or payload.get("session_id") or ""
    ).strip()
    action_id = str(payload.get("action_id") or "").strip()
    reason = str(payload.get("reason") or "").strip() or (
        "User stopped this running Execution Action."
    )
    try:
        expected_action_version = int(payload.get("expected_action_version") or 0)
    except (TypeError, ValueError):
        expected_action_version = 0
    if not current_folder or not session_id or not action_id or expected_action_version <= 0:
        return jsonify({
            "code": 400,
            "msg": (
                "current_folder, execution_session_id, action_id and "
                "expected_action_version are required"
            ),
        }), 400

    session = get_execution_session(current_folder, session_id)
    if not isinstance(session, dict):
        return jsonify({"code": 404, "msg": "Execution session not found"}), 404
    action = _execution_action_from_session_payload(session, action_id)
    if not isinstance(action, dict):
        return jsonify({"code": 404, "msg": "Execution action not found"}), 404
    actual_version = max(1, int(action.get("version") or 1))
    if actual_version != expected_action_version:
        return jsonify({
            "code": 409,
            "msg": (
                "Execution action version conflict: "
                f"expected {expected_action_version}, current {actual_version}"
            ),
            "data": {
                "action_id": action_id,
                "expected_action_version": expected_action_version,
                "actual_action_version": actual_version,
            },
        }), 409

    actor_id = "user-ui-stop"
    output_root = str(
        action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
        or f"outputs/{action_id}"
    ).strip()
    try:
        prepared = worker_gateway.prepare_execution_session_command(
            {
                "current_folder": current_folder,
                "execution_session_id": session_id,
                "action_id": action_id,
                "worker_id": int(session.get("worker_id") or 0) or None,
                "worker_type": str(session.get("worker_type") or "").strip() or None,
                "specialist_instance_id": str(
                    session.get("specialist_instance_id") or ""
                ).strip()
                or None,
                "selected_roster_entry_id": str(
                    (
                        ((session.get("metadata") or {}).get("roster_entry_id"))
                        if isinstance(session.get("metadata"), dict)
                        else ""
                    )
                    or ""
                ).strip()
                or None,
                "expected_action_version": expected_action_version,
                "dispatch_id": str(action.get("dispatch_id") or "").strip() or None,
                "reason": reason,
            },
            action="action.stop",
            execution_session_id=session_id,
            actor_id=actor_id,
        )
        try:
            bundle = build_output_bundle(
                project_path=current_folder,
                root_path=output_root,
            )
        except (FileNotFoundError, ValueError, OSError) as bundle_error:
            log_warning("[ExecutionAction] Failed to inspect partial outputs:", bundle_error)
            bundle = {
                "root_path": output_root,
                "exists": False,
                "files": [],
                "directories": [],
            }

        dispatch_id = str(action.get("dispatch_id") or "").strip()
        worker_id = max(0, int(session.get("worker_id") or 0))
        process_stop_requested = bool(
            dispatch_id and worker_id > 0 and request_turn_stop(worker_id, dispatch_id)
        )
        stopped_session = stop_execution_action(
            current_folder,
            session_id,
            action_id,
            expected_action_version=expected_action_version,
            actor_id=actor_id,
            reason=reason,
            output_bundle=bundle,
        )
        stopped_action = _execution_action_from_session_payload(
            stopped_session,
            action_id,
        ) or action
        try:
            update_task_output_manifest(
                current_folder,
                action=stopped_action,
                status="cancelled",
                artifacts=[
                    str(item.get("path") or "").strip()
                    for item in list(bundle.get("files") or [])
                    if isinstance(item, dict) and str(item.get("path") or "").strip()
                ],
            )
        except Exception as manifest_error:
            log_warning("[ExecutionAction] Failed to mark partial outputs:", manifest_error)
        _project_execution_action_to_plan(
            current_folder,
            stopped_session,
            action_id,
        )
    except ValueError as exc:
        return jsonify({
            "code": 409,
            "msg": str(exc),
            "data": {
                "action_id": action_id,
                "expected_action_version": expected_action_version,
            },
        }), 409

    summary = build_execution_session_summary(current_folder, session_id)
    stopped_action = _execution_action_from_session_payload(summary, action_id) or {}
    return jsonify({
        "code": 200,
        "msg": "Execution action stopped; partial outputs were retained.",
        "data": {
            "execution_action": stopped_action,
            "execution_session": summary,
            "process_stop_requested": process_stop_requested,
            "gateway_message_id": prepared.envelope.message_id,
        },
    }), 200


@worker_bp.route("/execution-session/actions/confirm", methods=["POST"])
def confirm_execution_session_action_endpoint():
    """Confirm and dispatch the current card without creating an AI handoff."""
    payload = request.get_json(silent=True) or {}
    current_folder = _normalize_execution_session_folder(
        str(
            payload.get("current_folder")
            or payload.get("folder")
            or payload.get("project_path")
            or ""
        ).strip()
    )
    session_id = str(
        payload.get("execution_session_id") or payload.get("session_id") or ""
    ).strip()
    action_id = str(payload.get("action_id") or "").strip()
    try:
        expected_action_version = int(payload.get("expected_action_version") or 0)
    except (TypeError, ValueError):
        expected_action_version = 0
    if not current_folder or not session_id or not action_id or expected_action_version <= 0:
        return jsonify({
            "code": 400,
            "msg": "current_folder, execution_session_id, action_id and expected_action_version are required",
        }), 400

    session = get_execution_session(current_folder, session_id)
    if not session:
        return jsonify({"code": 404, "msg": "Execution session not found"}), 404
    action = _execution_action_from_session_payload(session, action_id)
    if not isinstance(action, dict):
        return jsonify({"code": 404, "msg": "Execution action not found"}), 404
    execution_mode = str(action.get("execution_mode") or "").strip().lower()
    is_tool_loop = execution_mode == "tool_loop"
    if not is_tool_loop:
        return jsonify({
            "code": 409,
            "msg": (
                "This legacy Notebook action has been retired; the Specialist "
                "must submit a new Tool Call task plan."
            ),
        }), 409
    expected_action_hash = str(payload.get("expected_action_hash") or "").strip()
    if not str(action.get("action_hash") or "").strip() or not expected_action_hash:
        return jsonify({
            "code": 409,
            "msg": "expected_action_hash is required for this Tool Call action",
        }), 409

    try:
        confirmed_session = confirm_execution_action(
            current_folder,
            session_id,
            action_id,
            expected_action_version=expected_action_version,
            expected_notebook_hash=None,
            expected_action_hash=expected_action_hash,
            actor_id="user-ui-confirmation",
        )
    except ValueError as confirm_err:
        return jsonify({"code": 409, "msg": str(confirm_err)}), 409

    metadata = (
        dict(confirmed_session.get("metadata") or {})
        if isinstance(confirmed_session.get("metadata"), dict)
        else {}
    )
    worker_id = max(0, int(confirmed_session.get("worker_id") or 0))
    worker_type = str(confirmed_session.get("worker_type") or "").strip()
    specialist_instance_id = str(
        confirmed_session.get("specialist_instance_id") or ""
    ).strip()
    worker_record = get_worker_record(worker_id) if worker_id > 0 else None
    worker_name = (
        str(metadata.get("worker_name") or "").strip()
        or str(getattr(worker_record, "worker_name", "") or "").strip()
        or f"Worker_{worker_type}"
    )
    persona_prompt = str(getattr(worker_record, "persona_prompt", "") or "").strip()
    try:
        if specialist_instance_id:
            instance = specialist_system.get_instance(
                project_path=current_folder,
                instance_id=specialist_instance_id,
            )
            persona_prompt = (
                str(getattr(instance, "persona_prompt", "") or "").strip()
                or persona_prompt
            )
    except Exception as specialist_err:
        log_warning("[ExecutionAction] Using Worker persona fallback:", specialist_err)

    if is_tool_loop:
        response_payload, response_status = _dispatch_confirmed_tool_loop_action(
            current_folder=current_folder,
            session_id=session_id,
            action_id=action_id,
            confirmed_session=confirmed_session,
            worker_record=worker_record,
            worker_name=worker_name,
        )
        return jsonify(response_payload), response_status

    action = get_execution_action(current_folder, session_id, action_id) or {}
    staged_notebook = (
        dict(action.get("staged_notebook") or {})
        if isinstance(action.get("staged_notebook"), dict)
        else None
    )
    planned_steps = _execution_action_runtime_steps(action)
    bounded_repair_policy = (
        dict(action.get("bounded_repair_policy") or {})
        if isinstance(action.get("bounded_repair_policy"), dict)
        else None
    )
    confirmed_notebook_hash = str(
        action.get("confirmed_notebook_hash") or action.get("notebook_hash") or ""
    ).strip()
    runtime_authorization = get_confirmed_execution_action_authorization(
        confirmed_session,
        action_id,
    )
    if planned_steps and not runtime_authorization:
        failed_session = update_execution_action_status(
            current_folder,
            session_id,
            action_id,
            status="failed",
            summary="The confirmed notebook could not be authorized for Runtime dispatch.",
            error="Missing server-side confirmed execution authorization.",
        )
        _project_execution_action_to_plan(current_folder, failed_session)
        return jsonify({
            "code": 409,
            "msg": "The confirmed notebook could not be authorized for Runtime dispatch.",
        }), 409
    if planned_steps:
        try:
            update_execution_session_kernel_state(
                current_folder,
                session_id,
                metadata={
                    "planned_steps": planned_steps,
                    "plan_execution_mode": "confirmed_staged_notebook",
                    "confirmed_staged_notebook_hash": confirmed_notebook_hash,
                    "confirmed_action_id": action_id,
                    "confirmed_action_version": expected_action_version,
                    "bounded_repair_policy": bounded_repair_policy,
                },
            )
        except Exception as plan_state_err:
            log_warning(
                "[ExecutionAction] Failed to seed confirmed staged notebook:",
                plan_state_err,
            )
    worker_params = {
        "task_id": action_id,
        "instruction": str(action.get("instruction") or "").strip(),
        "source_request": str(action.get("source_request") or "").strip(),
        "worker_type": worker_type,
        "worker_id": worker_id,
        "worker_name": worker_name,
        "persona_prompt": persona_prompt or "You are a helpful specialist.",
        "current_folder": current_folder,
        "history_folder_key": current_folder,
        "selected_roster_entry_id": str(metadata.get("roster_entry_id") or "").strip(),
        "specialist_profile_id": str(metadata.get("specialist_profile_id") or "").strip(),
        "specialist_instance_id": specialist_instance_id,
        "execution_session_id": session_id,
        "execution_session_mode": "session",
        "execution_language": str(confirmed_session.get("language") or "").strip(),
        "execution_mode": "manual",
        "inputs": list(action.get("inputs") or []),
        "expected_outputs": list(action.get("expected_outputs") or []),
        "completion_criteria": list(action.get("completion_criteria") or []),
        "specialist_plan": list(action.get("specialist_plan") or []),
        "code_provenance": (
            dict(action.get("code_provenance") or {})
            if isinstance(action.get("code_provenance"), dict)
            else None
        ),
        "staged_notebook": staged_notebook,
        "staged_notebook_hash": confirmed_notebook_hash or None,
        "planned_steps": planned_steps,
        "_confirmed_execution_action": runtime_authorization,
        "bounded_repair_policy": bounded_repair_policy,
        "output_dir": (
            str(action.get("output_dir") or "").strip()
            or f"outputs/{action_id}"
        ),
        "_session_action_id": action_id,
        "_dispatch_idempotency_key": (
            f"specialist-action:{os.path.normcase(os.path.abspath(current_folder))}:"
            f"{session_id}:{action_id}:v{expected_action_version}:"
            f"{confirmed_notebook_hash[:16] or 'legacy'}"
        ),
        "conversation_id": f"execution-session:{session_id}",
        "causation_id": str(metadata.get("gateway_message_id") or "").strip() or None,
    }
    try:
        gateway_dispatch = worker_gateway.dispatch_task_command(
            worker_params,
            handler=run_worker_task_async,
            dispatcher=dispatch_task,
            source="biolab.worker.execution_action.confirm",
            actor_id="user-ui-confirmation",
        )
        dispatch_id = str(getattr(gateway_dispatch.handle, "id", "") or "").strip()
        queued_session = update_execution_action_status(
            current_folder,
            session_id,
            action_id,
            status="queued",
            dispatch_id=dispatch_id or None,
        )
        _project_execution_action_to_plan(current_folder, queued_session)
    except Exception as dispatch_err:
        log_warning("[ExecutionAction] Dispatch failed:", dispatch_err)
        failed_session = update_execution_action_status(
            current_folder,
            session_id,
            action_id,
            status="failed",
            summary="The confirmed action could not be queued.",
            error=str(dispatch_err),
        )
        _project_execution_action_to_plan(current_folder, failed_session)
        return jsonify({
            "code": 503,
            "msg": "The confirmed action could not be queued.",
            "data": {
                "reason": str(dispatch_err),
                "execution_session": build_execution_session_summary(
                    current_folder,
                    session_id,
                ),
            },
        }), 503

    summary = build_execution_session_summary(current_folder, session_id)
    return jsonify({
        "code": 200,
        "msg": "Action dispatched.",
        "data": {
            "dispatch_id": dispatch_id,
            "execution_action": summary.get("current_action"),
            "execution_session": summary,
            "gateway_message_id": gateway_dispatch.envelope.message_id,
            "gateway_session_id": gateway_dispatch.binding.session_id,
            "specialist_instance_id": gateway_dispatch.binding.specialist_instance_id,
        },
    }), 200


@worker_bp.route("/notebook_cells", methods=["GET"])
def get_notebook_cells_endpoint():
    """Read a saved .ipynb for a task and return ReactCell[] JSON."""
    import re as _re

    folder = str(request.args.get("folder") or "").strip()
    task_id = str(request.args.get("task_id") or "").strip()
    if not folder or not task_id:
        return jsonify({"code": 400, "msg": "folder and task_id are required"}), 400

    # Sanitize task_id the same way worker_execution_service does
    safe_tid = _re.sub(r"[^A-Za-z0-9._-]+", "_", task_id.replace("\\", "_").replace("/", "_")).strip("._-") or "node_unknown"
    legacy_nb_filename = _re.sub(r"[^\w\-]", "_", task_id)[:60] + ".ipynb"
    notebook_candidates: list[str] = []
    plan = load_plan_json(folder)
    if isinstance(plan, dict):
        task_node = next(
            (
                node
                for node in (plan.get("nodes") or [])
                if isinstance(node, dict)
                and str(node.get("id") or "").strip() == task_id
            ),
            None,
        )
        output_dir = str((task_node or {}).get("output_dir") or "").strip().replace("\\", "/").strip("/")
        if output_dir and all(part not in {"", ".", ".."} for part in output_dir.split("/")):
            notebook_candidates.append(
                os.path.join(folder, *output_dir.split("/"), "analysis_session.ipynb")
            )
    notebook_candidates.extend([
        os.path.join(folder, "outputs", safe_tid, "analysis_session.ipynb"),
        os.path.join(folder, "logs", safe_tid, legacy_nb_filename),
    ])
    nb_path = next((candidate for candidate in notebook_candidates if os.path.isfile(candidate)), notebook_candidates[0])

    if not os.path.isfile(nb_path):
        return jsonify({"code": 404, "msg": "Notebook not found", "path": nb_path}), 404

    try:
        with open(nb_path, "r", encoding="utf-8") as fh:
            nb = json.load(fh)
    except Exception as e:
        return jsonify({"code": 500, "msg": f"Failed to read notebook: {e}"}), 500

    cells_raw = nb.get("cells") or []
    react_cells = []
    turn_index = 0
    for cell in cells_raw:
        if not isinstance(cell, dict):
            continue
        if cell.get("cell_type") != "code":
            continue
        turn_index += 1
        source = _join_notebook_text(cell.get("source"))
        # First line may be "# <title>" inserted by _build_session_notebook
        lines = source.splitlines()
        title = f"Step {turn_index}"
        code_lines = lines
        if lines and lines[0].startswith("# "):
            title = lines[0][2:].strip()
            code_lines = lines[1:]
        code = "\n".join(code_lines).strip()

        stdout_parts, stderr_parts, error_msg, traceback_str, status = [], [], "", "", "success"
        raw_outputs = cell.get("outputs") or []
        if not isinstance(raw_outputs, list):
            raw_outputs = []
        for out in raw_outputs:
            if not isinstance(out, dict):
                continue
            otype = out.get("output_type", "")
            if otype == "stream":
                text = _join_notebook_text(out.get("text"))
                if out.get("name") == "stderr":
                    stderr_parts.append(text)
                else:
                    stdout_parts.append(text)
            elif otype == "error":
                status = "error"
                error_msg = str(out.get("evalue") or out.get("ename") or "")
                traceback_str = _join_notebook_text(out.get("traceback"))

        react_cells.append({
            "turnNumber": cell.get("execution_count") or turn_index,
            "title": title,
            "thought": "",
            "code": code,
            "filename": "",
            "stdout": "".join(stdout_parts).strip(),
            "stderr": "".join(stderr_parts).strip(),
            "error": error_msg,
            "traceback": traceback_str,
            "status": status,
        })

    return jsonify({"cells": react_cells})


_TRAIN_TASK_ID = "__train__"

# WorkerCenter package/environment jobs share the Runtime Engine's process map.
_TRAIN_JOBS: dict[str, dict] = WorkerRuntime.process_jobs()
TRAIN_CHAT_CANCELLED_SENTINEL = "__TRAIN_CHAT_CANCELLED__"
TRAIN_CHAT_CONDA_TOS_SENTINEL = "__TRAIN_CHAT_CONDA_TOS_NOT_ACCEPTED__"


def _resolve_train_work_dir(folder: str | None) -> str:
    """Return the host project/workspace directory used by a management turn."""
    if folder:
        clean = str(folder).strip()
        if clean:
            return clean
    return os.path.join(PROJECT_BASE_DIR, "training_workspace")


def _resolve_specialist_management_work_dir(worker_id: int) -> str:
    """Return a project-independent control workspace for Specialist management.

    Manage Specialist edits the reusable Specialist profile/environment.  It must
    never inherit the last project selected in the UI, otherwise Gateway's legacy
    bridge correctly interprets ``worker + project_path`` as a request to
    materialize that Worker in the project's Specialist roster.
    """
    safe_worker_id = max(0, int(worker_id or 0))
    if safe_worker_id <= 0:
        raise ValueError("worker_id required")
    return os.path.join(
        PROJECT_BASE_DIR,
        ".specialist_management",
        f"worker_{safe_worker_id}",
    )


def _specialist_management_gateway_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove project/roster hints from a global Specialist management command."""
    clean = dict(payload or {})
    for key in (
        "folder",
        "current_folder",
        "project_path",
        "roster_entry_id",
        "selected_roster_entry_id",
        "specialist_instance_id",
        "specialist_profile_id",
        "task_id",
    ):
        clean.pop(key, None)
    clean["management_scope"] = "specialist-global"
    return clean


@worker_bp.route("/train/install", methods=["POST"])
def train_install_packages_endpoint():
    """Stream pip/conda package installation into a worker's container.

    Request JSON: { worker_id, packages (list|str), method ("pip"|"conda"), folder (optional) }
    Response JSON: { code, exit_code, success, summary, packages, method }

    Logs are pushed in real-time via _push_worker_log (SocketIO + Redis).
    After a successful install, call POST /api/worker/save { save_type: "snapshot" }
    to docker-commit the container and persist packages permanently.
    """
    data = request.get_json(silent=True) or {}

    try:
        worker_id = int(data.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "worker_id is required"}), 400

    packages = _normalize_train_chat_packages(data.get("packages"))
    if not packages:
        return jsonify({"code": 400, "msg": "packages must be a non-empty list or string"}), 400

    method = str(data.get("method") or "pip").strip().lower()
    if method not in ("pip", "conda"):
        method = "pip"

    work_dir = _resolve_specialist_management_work_dir(worker_id)
    try:
        os.makedirs(work_dir, exist_ok=True)
    except Exception as mkdir_err:
        log_warning("[Train] Failed to create work_dir:", work_dir, mkdir_err)

    worker = get_worker_record(worker_id)
    if not worker:
        return jsonify({"code": 404, "msg": f"Worker {worker_id} not found"}), 404

    roster_entry_id = ""
    try:
        gateway_command = _prepare_gateway_package_command(
            payload=_specialist_management_gateway_payload(data),
            current_folder=work_dir,
            worker_record=worker,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            mode="package-manager",
            action="install",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    worker_id = int(gateway_command.binding.worker_id or worker_id)
    roster_entry_id = ""
    specialist_instance_id = str(
        gateway_command.binding.specialist_instance_id or ""
    ).strip()

    worker_type = str(worker.worker_type or "").strip() or "worker"
    custom_image = str(worker.docker_image_id or "").strip() or None
    extra_log = {"worker_id": worker_id, "worker_name": str(worker.worker_name or "")}

    _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type, "log",
        f"[Train] Starting container (image={custom_image or 'biolab-base:latest'}) ...",
        extra_data=extra_log)

    try:
        specialist_instance, container = _start_gateway_bound_container(
            current_folder=work_dir,
            worker_record=worker,
            worker_id=worker_id,
            specialist_instance_id=specialist_instance_id or None,
        )
    except Exception as start_err:
        log_warning("[Train] Failed to start Gateway-bound container:", start_err)
        container = None
        specialist_instance = None
    if not container:
        try:
            start_detail = ContainerManager.last_worker_start_error()
        except Exception:
            start_detail = ""
        detail_text = f" Detail: {start_detail}" if start_detail else ""
        _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type, "error",
            f"[Train] Failed to start worker container.{detail_text}", extra_data=extra_log)
        return jsonify({"code": 500, "msg": "Unable to start worker container", "detail": start_detail}), 500

    try:
        runtime_snapshot = WorkerRuntime.inspect(worker_id, container=container, worker=worker, host_work_dir=work_dir)
    except Exception as runtime_err:
        log_warning("[Train] Runtime inspect failed:", runtime_err)
        runtime_snapshot = {}

    if method == "conda" and not _probe_conda_manager_for_worker(container, worker_id=worker_id, worker=worker):
        fallback_hint = _train_chat_image_fallback_hint(container).strip()
        snapshot_hint = " The worker has no saved environment snapshot yet." if not _worker_has_environment_snapshot(worker) else ""
        if fallback_hint:
            summary = (
                "[Train] The saved worker image could not be used, so the container fell back to biolab-base; "
                "conda/mamba/micromamba is not available in the fallback container. "
                f"{fallback_hint} Install skipped before streaming."
            )
        else:
            summary = (
                "[Train] Conda/mamba/micromamba is not available in this worker container."
                f"{snapshot_hint} Install skipped before streaming."
            )
        _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type, "error", summary, extra_data=extra_log)
        response_data = {
            "code": 200,
            "exit_code": 4,
            "success": False,
            "summary": summary,
            "packages": packages,
            "method": method,
            "worker_id": worker_id,
            "runtime_state_snapshot": runtime_snapshot,
        }
        _attach_gateway_response_metadata(response_data, gateway_command)
        return jsonify(response_data), 200

    install_cmd = _build_install_command(method, packages)
    _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type, "log",
        f"[Train] $ {install_cmd}", extra_data=extra_log)

    exit_code = 1
    try:
        exec_id, output_gen = WorkerRuntime.stream_command(container, install_cmd, worker_id, workdir=_train_chat_workdir(worker_id=worker_id), worker=worker, host_work_dir=work_dir)
        for chunk in output_gen:
            if not chunk:
                continue
            chunk_text = chunk.decode("utf-8", errors="replace")
            _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type, "stdout",
                chunk_text, extra_data=extra_log)
        try:
            docker_client = ContainerManager._get_client()
            inspected_exit_code = docker_client.api.exec_inspect(exec_id).get("ExitCode")
            exit_code = 1 if inspected_exit_code is None else int(inspected_exit_code)
        except Exception as ie:
            log_warning("[Train] exec_inspect failed:", ie)
    except Exception as se:
        log_warning("[Train] Streaming exec failed:", se)
        _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type, "error",
            f"[Train] Streaming error: {se}", extra_data=extra_log)
        response_data = {"code": 500, "msg": str(se)}
        _attach_gateway_response_metadata(response_data, gateway_command)
        return jsonify(response_data), 500

    success = exit_code == 0
    if success:
        try:
            runtime_snapshot = WorkerRuntime.refresh_after_mutation(worker_id, container=container, worker=worker, host_work_dir=work_dir)
        except Exception as runtime_err:
            log_warning("[Train] Runtime refresh after install failed:", runtime_err)
        pkg_type = "conda" if method == "conda" else "python"
        for idx, pkg in enumerate(packages, 1):
            try:
                profile_pkg, profile_version = _package_profile_details(pkg, pkg_type)
                append_worker_install_record(
                    worker_id=worker_id, package_name=profile_pkg,
                    package_type=pkg_type, version_installed=profile_version, install_order=idx)
                upsert_package_profile(
                    worker_db_id=worker_id, package_name=profile_pkg, package_type=pkg_type,
                    version=profile_version, source="train_install", auto_commit=True)
                if specialist_instance is not None:
                    specialist_instance_context.record_package(
                        specialist_instance,
                        package_name=profile_pkg,
                        package_type=pkg_type,
                        version=profile_version,
                        source="train_install",
                    )
            except Exception as rec_err:
                log_warning("[Train] Failed to record package:", pkg, rec_err)

    summary = (f"[Train] Installed: {packages}" if success
               else f"[Train] Install failed (exit={exit_code}): {packages}")
    done_extra = dict(extra_log)
    done_extra["runtime_command"] = install_cmd
    if isinstance(runtime_snapshot, dict):
        done_extra["runtime_state_snapshot"] = runtime_snapshot
    _push_worker_log(work_dir, _TRAIN_TASK_ID, worker_type,
        "done" if success else "error", summary, extra_data=done_extra)

    response_data = {
        "code": 200,
        "exit_code": exit_code,
        "success": success,
        "summary": summary,
        "packages": packages,
        "method": method,
        "worker_id": worker_id,
        "runtime_state_snapshot": runtime_snapshot,
        "runtime_command": install_cmd,
        "roster_entry_id": roster_entry_id or None,
    }
    _attach_gateway_response_metadata(response_data, gateway_command)
    return jsonify(response_data), 200


# ---------------------------------------------------------------------------
# POST /api/worker/train/chat  — natural-language package manager chat
# ---------------------------------------------------------------------------

_TRAIN_CHAT_SYSTEM = """\
You are the package-management and environment-setup interface running INSIDE a Docker container for a bioinformatics worker.
You have full ability to execute commands in the container. NEVER tell the user to run commands themselves — always execute them directly.

Identity rules:
- Your role/name is Package Manager; the worker has its own name.
- When the user asks who you are or what your name is, answer that you are the Package Manager for the current worker, and mention the worker name if available.
- When the user asks which LLM/model/provider you use, answer using the Current worker LLM route block below if present; do not dodge or repeat only your identity.
- Do not claim the user's name is Package Manager. Do not ignore the current worker identity.

The user sends natural-language messages (any language). Respond with a JSON object (no markdown, no extra text):
{
  "action": "install" | "uninstall" | "check" | "list" | "r_list" | "shell" | "context_update" | "annotate" | "use_skill" | "install_skill" | "memory" | "skill_cards" | "none",
  "packages": ["pkg1"],     // for install / uninstall / check
  "method": "pip" | "conda",// for install / uninstall; default "pip"
  "shell_cmd": "...",       // for action="shell" — legacy exact shell command to run in the container
  "plan": {                  // optional structured execution plan; prefer this over shell_cmd when possible
    "version": 1,
    "goal": "short user-facing goal",
    "safety_profile": "readonly" | "mutating",
    "continue_on_error": false,
    "steps": [
      {"tool": "runtime.resolve", "name": "conda"},
      {"tool": "package.check", "manager": "conda", "env": "base", "package": "r-seurat"},
      {"tool": "r.eval", "env": "base", "code": "cat(R.version.string, '\\n'); cat(requireNamespace('Seurat', quietly=TRUE), '\\n')", "readonly": true}
    ]
  },
  "context_updates": {       // for action="context_update" — update worker prompt/context fields
    "persona_prompt": "...", // optional replacement persona prompt
    "docker_image_id": "...", // optional configured Docker image tag
    "tool_notes": "..."   // optional replacement Tool Notes / Environment Notes markdown
  },
  "note": "...",            // for action="annotate"
  "skill_id": "...",        // for action="use_skill" — active worker-local skill id, e.g. self-improvement
  "skill_input": "...",     // for action="use_skill" — what the skill should record/do
  "skill_event_type": "correction" | "error" | "feature_request" | "best_practice" | "memory" | "general", // optional
  "skill_ref": "...",       // for action="install_skill" — ClawHub link, owner/skill, slug, or openclaw skills install ... text
  "reply": "..."            // short English reply unless another language is explicitly requested (do NOT describe what you will do — just acknowledge)
}

Action rules:
- Route like an OpenClaw runtime planner: decide from the user's semantic intent, not from isolated keywords. Do not choose shell merely because words such as conda/R/Seurat/path appear.
- "none": use this for informational follow-ups about which installer/link/platform to use, such as "official link", "WSL version", "the Linux version is fine", or "which version should I download", unless the user explicitly says to download/install/run it inside the worker container now.
- "check": use this for read-only availability questions asking whether tools/packages exist or are installed in the current worker, e.g. "is conda or Seurat available?", "is Rscript installed?", "do we have scanpy?". Put every target tool/package in packages. Do not use shell for these simple availability checks; the backend WorkerRuntime checker will resolve tools and packages deterministically.
- "shell": prefer this when the user explicitly asks to download/install/configure an environment inside the worker container and the real command matters; also use it when the user needs an arbitrary command, file/directory inspection, git/wget/curl, exact version command, or a package/environment operation whose real command matters. You must write the exact shell command you choose in shell_cmd; do not rely on backend templates for channel/env/package-manager decisions. If the user asks for multiple install targets in one request, shell_cmd must include every target or explicit post-install verification for every target; never claim a target is installed unless the command actually installs/checks it.
- "install": only use this for simple package installs where a generic pip/conda install command is sufficient and no channel/env/runtime decision is needed. Use conda for simple R packages only when you do not need to choose a special channel strategy.
- "shell": also use for git clone, wget, curl, pip install from git URL, which X, env details that are not simple availability checks, etc.
  Allowed: git clone, wget, curl (without pipe to sh), pip install git+url, which, env, cat, ls, python -c, conda list, pip list, R --version, conda install/remove/search commands, Rscript install commands, etc.
  Blocked: rm -rf, dd, mkfs, curl|sh, wget|sh, chmod 777, sudo su.
- "list": user wants to see installed Python packages, pip list, conda list, or a general package list.
- "r_list": user asks to list/show/check current R packages, for example "which R packages are installed?". Do not use shell for this; use action="r_list".
- "context_update": user asks to change this worker's editable prompt/context fields, for example persona prompt, configured Docker image tag, or Tool Notes / Environment Notes. Return only the requested fields in context_updates. Environment guidance should be recorded as tool_notes markdown, not as a separate runtime JSON profile.
- "annotate": user says note/remember/record — save a memory note only when they ask to remember a fact without changing worker context fields.
- "use_skill": user explicitly asks to use/trigger/run an active worker-local skill, or the request clearly matches an active skill's triggers. Use the exact active skill id in skill_id and include the concrete user-provided learning/request in skill_input. Built-in skill `analysis-experience` records analysis lessons to `.analysis_exp.md`. For self-improvement, use this for corrections, failures, missing capabilities, recurring best practices, or explicit "trigger/use self-improvement" requests; annotate is only the generic memory fallback.
- "install_skill": user explicitly asks to install/download/import/add a worker skill, AgentSkill, or ClawHub skill, or provides an `openclaw skills install ...` command for this worker. Put the full user-provided ClawHub link, owner/skill, slug, or install command in skill_ref. This is NOT a Python/R package install and must not use pip, conda, shell, or the worker container.
- "memory": user asks for the worker MEMORY.md / experience pack / learning log / previous project experience / learned patterns / troubleshooting notes. This is a single OpenClaw-style MEMORY.md self-improvement log, not installed Python/R packages.
- "skill_cards": user asks what skills/capabilities this worker has, worker skill cards, installed/active worker skills, analysis workflows/SOPs, plotting recipes, or reusable methods. This is NOT the same as installed Python/R packages.
- "none": pure chat, no action needed.

Structured plan rules:
- Prefer `plan.steps` over raw `shell_cmd` for read-only environment inspection. Keep the legacy action value compatible (`check`, `list`, or `shell`).
- Always set `plan.version=1`. Use `safety_profile="readonly"` for inspection/check/list requests. Use `continue_on_error=true` only when later steps can still add useful diagnostics after an earlier negative check.
- Use tool `runtime.resolve` to resolve tools. Fields: `name`.
- Use tool `package.check` for package availability. Fields: `manager` (`conda`, `pip`, `r`, or `auto`), `env` (optional), `package`.
- Use tool `package.list` to list packages. Fields: `manager` (`conda` or `pip`), `env` (optional), `limit` (optional).
- Use tool `r.eval` only for read-only R inspection. Fields: `env` (optional), `code`, `readonly`: true. Do not write files, install packages, download, or mutate state in `r.eval`.
- For R code, put the code in `plan.steps[].code` instead of embedding it in `shell_cmd`; this lets the backend validate R code as R rather than mistaking `<-` for shell redirection.

Rule: Execute only when the user asks you to do work inside the worker/container or to install/import a worker skill. If they ask for links, platform choice, or documentation, answer with action="none". If the user asks "check whether numpy is installed", use action="check" with packages=["numpy"], not install. If the user asks "download/install Seurat with conda" or similar, interpret conda as the package manager and install the package (Seurat maps to conda package r-seurat); do NOT install Miniconda unless the user explicitly asks to install conda/miniconda itself. If the user asks "configure the R environment", "install the R runtime", or any install that requires channel/env judgment beyond a package-manager install, use action="shell" and provide the exact command you want to run. If the user asks to install a worker skill/AgentSkill/ClawHub skill, use action="install_skill" instead. If the user provides a GitHub URL to clone, use action="shell" with shell_cmd="git clone <url>".
Runtime truth rule: do not infer whether conda/R/python exists from chat history alone. The backend WorkerRuntime will inspect the Docker worker container, resolve real tool paths, and prepend PATH before execution. You may request a shell action, but the runtime inspection result and command output are authoritative.
Intent routing guardrail: backend code must not force package-manager actions from broad user-text keyword shortcuts, and must not force shell/check actions from shortcuts such as "conda + install/download" or "available/installed -> check". Keep routing extensible: the parser/LLM owns action selection; deterministic backend code may only validate safety, normalize already-parsed package names, execute already-selected tools, or handle narrowly scoped non-package utilities.
"""


def _train_chat_worker_identity_block(worker: Any | None) -> str:
    if worker is None:
        return ""
    worker_name = str(getattr(worker, "worker_name", "") or "").strip()
    worker_type = str(getattr(worker, "worker_type", "") or "").strip()
    worker_id = str(getattr(worker, "id", "") or "").strip()
    lines = ["Current worker context:"]
    if worker_name:
        lines.append(f"- Worker name: {worker_name}")
    if worker_type:
        lines.append(f"- Worker type: {worker_type}")
    if worker_id:
        lines.append(f"- Worker id: {worker_id}")
    if len(lines) == 1:
        return ""
    lines.append("If asked for your name/identity, say you are the Package Manager for this worker; do not answer as a generic unnamed package-manager.")
    return "\n".join(lines)


def _train_chat_worker_runtime_block(worker: Any | None) -> str:
    """Describe canonical worker workspace paths from worker.json."""
    if worker is None:
        return ""
    try:
        worker_id = int(getattr(worker, "id", 0) or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return ""
    try:
        runtime = get_worker_runtime_settings(worker_id)
    except Exception as exc:
        log_warning("[TrainChat] Failed to load worker runtime settings for prompt:", exc)
        runtime = {}
    workspace_root = str(runtime.get("workspace_root") or WORKER_WORKSPACE_MOUNT).strip() or WORKER_WORKSPACE_MOUNT
    package_cwd = str(runtime.get("package_manager_cwd") or workspace_root).strip() or workspace_root
    project_data = str(runtime.get("project_data_dir") or "/workspace/project_data").strip() or "/workspace/project_data"
    analysis_cwd = str(runtime.get("analysis_cwd") or project_data).strip() or project_data
    return "\n".join([
        "Current worker runtime paths from worker.json:",
        f"- Worker workspace root: {workspace_root}",
        f"- Package Manager cwd: {package_cwd}",
        f"- Project/data directory: {project_data}",
        f"- BioLab analysis cwd: {analysis_cwd}",
        "If asked for the current directory or files, execute a shell command; never infer it from the backend app path /app.",
    ])


def _train_chat_llm_route_block() -> str:
    try:
        llm_route = resolve_openai_route(
            "worker",
            fallback_model=(CONFIG.openai_model_worker or "gpt-4o-mini"),
        )
        model = str(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-4o-mini").strip()
        provider = str(
            llm_route.get("provider_type")
            or getattr(llm_route.get("provider"), "provider_type", "")
            or "configured provider"
        ).strip()
    except Exception as exc:
        model = str(CONFIG.openai_model_worker or "gpt-4o-mini").strip() or "gpt-4o-mini"
        provider = f"configured provider unavailable ({exc})"
    return "\n".join([
        "Current worker LLM route:",
        f"- Role: worker",
        f"- Model: {model}",
        f"- Provider: {provider}",
        "If asked about your LLM/model/provider, answer from this block in English unless another language is explicitly requested.",
    ])


def _train_chat_environment_profile_block(worker: Any | None) -> str:
    """Summarize the worker's package/runtime profile for Train Chat intent parsing.

    This is intentionally registry-backed rather than container-probed: the first
    LLM call should know the worker's persistent environment shape before it
    decides whether a request should be pip/conda/R/shell, without paying the
    cost of starting a container just to build prompt context.
    """
    if worker is None:
        return ""
    try:
        worker_id = int(getattr(worker, "id", 0) or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return ""

    try:
        package_rows = list_package_profiles(worker_db_id=worker_id, limit=5000)
    except Exception as e:
        log_warning("[TrainChat] Failed to load worker package profile for prompt:", e)
        package_rows = []

    counts: dict[str, int] = {}
    for row in package_rows or []:
        pkg_type = str(getattr(row, "package_type", "") or "python").strip().lower() or "python"
        counts[pkg_type] = counts.get(pkg_type, 0) + 1
    python_count = counts.get("python", 0) + counts.get("pip", 0)
    conda_count = counts.get("conda", 0)
    r_count = counts.get("r", 0) + counts.get("cran", 0) + counts.get("bioconductor", 0)
    configured_image = _worker_recorded_environment_snapshot(worker)
    has_snapshot = _worker_has_environment_snapshot(worker)

    if r_count > 0 and (conda_count > 0 or python_count > 0):
        primary = "mixed R + Python environment inferred from recorded packages"
        guidance = "Route Python packages to pip/conda based on the user's wording and probes; route R packages to R/conda, not pip."
    elif conda_count > 0:
        primary = "conda-managed environment inferred from recorded packages"
        guidance = "Prefer conda/mamba/micromamba for environment-level operations. Use pip only when the user explicitly asks for pip/PyPI or the package is clearly Python-only."
    elif r_count > 0:
        primary = "R-package environment inferred from recorded packages"
        guidance = "For R package operations, prefer R/BiocManager or conda only when a conda manager is present; do not default to pip."
    elif python_count > 0:
        primary = "Python/pip environment inferred from recorded packages"
        guidance = "Prefer pip/Python checks for ordinary Python packages; do not assume conda or R exists unless a runtime probe confirms it."
    elif has_snapshot:
        primary = "saved Docker environment snapshot with no recorded package profile yet"
        guidance = "Treat the saved Docker image as the persistent environment identity; probe command availability before choosing pip, conda, or R."
    else:
        primary = "profile-only worker using the default biolab-base runtime until an environment snapshot is saved"
        guidance = "Default to Python/pip for Python packages; conda/R are not persistent capabilities unless a runtime probe later confirms them."

    if configured_image and not has_snapshot:
        guidance = (
            f"A Docker image tag is configured ({configured_image}), but that image is missing from local Docker. "
            "Tell the user it is configured but not usable yet; startup will fall back to biolab-base until the image exists or the tag is cleared."
        )

    count_text = ", ".join(f"{key}={value}" for key, value in sorted(counts.items())) or "none recorded"
    lines = [
        "Current worker environment context:",
        f"- Primary runtime/package style: {primary}",
        f"- Configured Docker image tag: {configured_image or 'none'}",
        f"- Configured Docker image availability: {'available' if has_snapshot else ('missing' if configured_image else 'none')}",
        f"- Saved Docker environment snapshot usable now: {'yes' if has_snapshot else 'no'}",
        f"- Recorded package profile counts: {count_text}",
        f"- Package-management guidance: {guidance}",
        "- The old separate runtime JSON/badge has been removed. If the user asks for environment details, answer from Docker snapshot status, Package Profile counts, Tool Notes/Experience Pack when present, and live probes when needed.",
    ]
    return "\n".join(lines)


def _train_chat_skill_inventory_block(worker: Any | None) -> str:
    try:
        worker_id = int(getattr(worker, "id", 0) or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return ""
    local_rows = list_worker_local_skills(worker_id)[:12]
    card_rows = list_skill_cards(worker_db_id=worker_id, limit=12)
    lines = ["Current worker skill inventory:"]
    if local_rows:
        lines.append("- Active worker-local skills:")
        for skill in local_rows:
            skill_id = str(skill.get("id") or "").strip()
            title = str(skill.get("display_name") or skill_id or "skill").strip()
            desc = str(skill.get("description") or "").replace("\n", " ").strip()
            source_doc = skill.get("source") if isinstance(skill.get("source"), dict) else {}
            source = str(source_doc.get("slug") or source_doc.get("repo_url") or source_doc.get("source_type") or "worker-local").strip()
            if len(desc) > 160:
                desc = desc[:160] + "..."
            lines.append(f"  - {title} ({skill_id}; source={source or 'worker-local'}): {desc or 'no description'}")
    if card_rows:
        lines.append("- Skill cards / drafts:")
        for card in card_rows:
            title = str(getattr(card, "title", "") or "").strip()
            summary = str(getattr(card, "summary", "") or "").replace("\n", " ").strip()
            if len(summary) > 160:
                summary = summary[:160] + "..."
            lines.append(f"  - {title or 'Skill Card'}: {summary or 'no summary'}")
    if len(lines) == 1:
        lines.append("- No active worker-local skills or skill cards are recorded yet.")
    lines.append("If the user asks what skills/capabilities this worker has, answer from this inventory and do not say there are no skills when active worker-local skills are listed.")
    return "\n".join(lines)


def _train_chat_skill_playbook_block(worker: Any | None) -> str:
    """Return full worker skill instructions for Package Manager intent parsing.

    Package Manager used to inject only a short inventory, which let the LLM say
    a skill existed but gave it no concrete action path. Use the same playbook
    builder as Worker Chat while keeping the compact inventory as a fallback.
    """
    try:
        worker_id = int(getattr(worker, "id", 0) or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return ""
    playbook = build_worker_skill_usage_prompt(worker_id=worker_id, max_sections=6, max_chars=5000)
    if playbook.strip():
        return playbook.strip()
    return _train_chat_skill_inventory_block(worker)


def _train_chat_runtime_state_block(worker: Any | None) -> str:
    try:
        worker_id = int(getattr(worker, "id", 0) or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return ""
    state = WorkerRuntime.load_state(worker_id, allow_stale=True)
    if not isinstance(state, dict):
        return ""
    tools = state.get("tools") if isinstance(state.get("tools"), dict) else {}
    rows: list[str] = []
    for name in ("conda", "mamba", "micromamba", "R", "Rscript", "python3", "python", "pip", "wget", "curl", "git"):
        info = tools.get(name) if isinstance(tools, dict) else None
        if not isinstance(info, dict):
            continue
        if info.get("available") and info.get("path"):
            version = str(info.get("version") or "").strip()
            rows.append(f"- {name}: {info.get('path')}{(' — ' + version) if version else ''}")
    if not rows:
        return ""
    checked = str(state.get("checked_at") or "unknown").strip()
    return "Last WorkerRuntime inspection snapshot (backend will revalidate before executing):\n" + f"- checked_at: {checked}\n" + "\n".join(rows)


def _train_chat_tool_notes_block(worker: Any | None) -> str:
    try:
        worker_id = int(getattr(worker, "id", 0) or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return ""
    try:
        notes = read_tool_notes(worker_db_id=worker_id).strip()
    except Exception as exc:
        log_warning("[TrainChat] Failed to load tool notes:", exc)
        notes = ""
    if not notes:
        return ""
    if len(notes) > 4000:
        notes = notes[:4000].rstrip() + "\n... [truncated]"
    return "Worker Tool Notes / Environment Notes:\n" + notes


def _build_train_chat_system_prompt(worker: Any | None = None) -> str:
    blocks = [block for block in (
        _train_chat_worker_identity_block(worker),
        _train_chat_worker_runtime_block(worker),
        _train_chat_llm_route_block(),
        _train_chat_environment_profile_block(worker),
        _train_chat_runtime_state_block(worker),
        _train_chat_tool_notes_block(worker),
        _train_chat_skill_playbook_block(worker),
    ) if block]
    if not blocks:
        return _TRAIN_CHAT_SYSTEM
    return f"{_TRAIN_CHAT_SYSTEM.rstrip()}\n\n" + "\n\n".join(blocks)


def _train_chat_call_llm(user_message: str, history: list[dict], worker: Any | None = None) -> dict:
    """Call LLM to parse the user intent. Returns parsed JSON dict."""
    try:
        llm_route = resolve_openai_route(
            "worker",
            fallback_model=(CONFIG.openai_model_worker or "gpt-4o-mini"),
        )
    except Exception as e:
        raise RuntimeError(f"LLM route unavailable: {e}")

    client = llm_route["client"]
    model = str(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-4o-mini")
    provider_type = str(llm_route.get("provider_type") or "").strip().lower()

    messages = [{"role": "system", "content": _build_train_chat_system_prompt(worker)}]
    for h in (history or [])[-15:]:  # last 15 messages for context
        role = str(h.get("role") or "user")
        if role not in ("user", "assistant"):
            role = "user"
        messages.append({"role": role, "content": str(h.get("content") or "")})
    messages.append({"role": "user", "content": user_message})

    resp = client.chat.completions.create(model=model, messages=messages)
    raw = (resp.choices[0].message.content or "").strip()
    # Strip possible markdown fences
    if raw.startswith("```"):
        raw = "\n".join(raw.split("\n")[1:])
        if raw.endswith("```"):
            raw = raw[: raw.rfind("```")]
    return json.loads(raw)


def _invoke_train_chat_llm(user_message: str, history: list[dict], worker: Any | None = None) -> dict:
    """Invoke Train Chat LLM while keeping old two-arg monkeypatches/test doubles compatible."""
    try:
        return _train_chat_call_llm(user_message, history, worker)
    except TypeError:
        return _train_chat_call_llm(user_message, history)


def _train_chat_output_for_llm(output: str) -> str:
    """Convert internal execution sentinels into neutral diagnostics for the LLM."""
    text = str(output or "").strip()
    if not text:
        return ""
    diagnostics: list[str] = []
    if TRAIN_CHAT_CANCELLED_SENTINEL in text:
        diagnostics.append("Execution diagnostic: the running job was stopped by the user.")
    if TRAIN_CHAT_R_MISSING_SENTINEL in text:
        diagnostics.append("Runtime diagnostic: R/Rscript is not available in the current worker container.")
    if TRAIN_CHAT_CONDA_MISSING_SENTINEL in text:
        diagnostics.append("Runtime diagnostic: conda, mamba, and micromamba are not available in the current worker container.")
    if TRAIN_CHAT_CONDA_TOS_SENTINEL in text or "CondaToSNonInteractiveError" in text:
        diagnostics.append("Runtime diagnostic: conda is installed, but the package operation was blocked because an Anaconda channel Terms of Service prompt cannot be accepted in this non-interactive worker run. This means conda exists; it does not mean the requested package was downloaded or installed.")
    if TRAIN_CHAT_NO_SNAPSHOT_SENTINEL in text:
        diagnostics.append("Snapshot diagnostic: this worker has no saved Docker environment snapshot configured.")
    if TRAIN_CHAT_IMAGE_FALLBACK_SENTINEL in text:
        requested = _train_chat_sentinel_value(text, "requested_image")
        running = _train_chat_sentinel_value(text, "running_image")
        reason = _train_chat_sentinel_value(text, "fallback_reason")
        if requested:
            diagnostics.append(f"Snapshot diagnostic: configured image tag is {requested}.")
        if running:
            diagnostics.append(f"Snapshot diagnostic: the running container image is {running}.")
        if reason:
            diagnostics.append(f"Snapshot diagnostic: fallback reason is {reason}.")
    sentinel_lines = {
        TRAIN_CHAT_CANCELLED_SENTINEL,
        TRAIN_CHAT_R_MISSING_SENTINEL,
        TRAIN_CHAT_CONDA_MISSING_SENTINEL,
        TRAIN_CHAT_CONDA_TOS_SENTINEL,
        TRAIN_CHAT_NO_SNAPSHOT_SENTINEL,
        TRAIN_CHAT_IMAGE_FALLBACK_SENTINEL,
    }
    user_visible_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped in sentinel_lines:
            continue
        if stripped.startswith(("requested_image=", "running_image=", "fallback_reason=")):
            continue
        user_visible_lines.append(line)
    parts = diagnostics + (["Command output:", *user_visible_lines] if user_visible_lines else [])
    return "\n".join(parts).strip()


def _train_chat_conclude(client, model: str, user_message: str, action: str,
                         output: str, success: bool, history: list[dict]) -> str:
    """Second LLM call: given the actual command output, produce a concise conclusion reply."""
    output_snippet = _train_chat_output_for_llm(output)[:2000]
    if not output_snippet:
        output_snippet = (
            "Execution diagnostic: the command produced no captured output. "
            f"Command success: {bool(success)}."
        )
    prompt = (
        f"The user asked: {user_message!r}\n"
        f"Action taken: {action}\n"
        f"Command output:\n{output_snippet}\n"
        f"Success: {success}\n\n"
        "Reply concisely in English unless another language is explicitly requested, with a clear conclusion. "
        "If it's an install result, tell them if it succeeded. "
        "If it's a check/list result, give a direct answer. "
        "Do NOT tell the user to run commands themselves; this agent already ran the command. "
        "Do NOT repeat the raw output — just summarize what it means. "
        "For shell/path questions, treat the command output as authoritative. "
        "Never infer the worker's current directory from the backend/app server path such as /app; "
        "only mention /app if it appears in the command output itself. "
        "If the output is an ls-style listing, describe the listed directory without inventing a different path. "
        "Do NOT use a canned/template response; answer naturally from these diagnostics."
    )
    try:
        if client is None:
            llm_route = resolve_openai_route(
                "worker",
                fallback_model=(CONFIG.openai_model_worker or "gpt-4o-mini"),
            )
            model = str(llm_route.get("model") or CONFIG.openai_model_worker or model or "gpt-4o-mini")
            client = llm_route["client"]
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
            )
            reply = (resp.choices[0].message.content or "").strip()
        else:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
            )
            reply = (resp.choices[0].message.content or "").strip()
        if reply:
            return reply
    except Exception as e:
        log_warning("[TrainChat] Conclude LLM failed:", e)
        return _train_chat_llm_unavailable_reply(e, user_message=user_message)
    return _train_chat_llm_unavailable_reply("empty conclusion reply", user_message=user_message)


def _train_chat_room(worker_id: int) -> str:
    return f"__train_chat_{worker_id}__"


def _train_chat_extra_log(worker_id: int, job_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"worker_id": int(worker_id or 0)}
    if job_id:
        payload["job_id"] = str(job_id)
    return payload


def _train_chat_turn_extra_log(worker_id: int, record: dict[str, Any]) -> dict[str, Any]:
    payload = _train_chat_extra_log(worker_id, job_id=str(record.get("job_id") or "") or None)
    payload.update({
        "environment_change_status": str(record.get("environment_change_status") or "none"),
        "environment_changed": record.get("environment_changed") is True,
        "environment_changes": record.get("environment_changes") or [],
        "workspace_changed": record.get("workspace_changed") is True,
        "profile_changed": record.get("profile_changed") is True,
        "profile_saved_paths": record.get("profile_saved_paths") or [],
        "profile_changes": record.get("profile_changes") or [],
        "profile_updated_at": record.get("profile_updated_at"),
    })
    return payload


def _safe_train_chat_job_id(value: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in str(value or ""))[:120]


def _train_chat_job_pidfile(job_id: str) -> str:
    safe_job_id = _safe_train_chat_job_id(job_id) or "unknown"
    return f"/tmp/train_chat_{safe_job_id}.pid"


def _train_chat_job_record(*, status: str, output: str, success: bool | None,
                           packages: list | None, method: str, action: str,
                           worker_id: int | None = None, pidfile: str | None = None) -> dict[str, Any]:
    record = {
        "status": status,
        "output": output,
        "success": success,
        "packages": packages or [],
        "method": method,
        "action": action,
    }
    if worker_id is not None:
        record["worker_id"] = int(worker_id or 0)
    if pidfile:
        record["pidfile"] = pidfile
    if status in {"done", "error", "cancelled"}:
        record["finished_at"] = datetime.now().isoformat(timespec="seconds")
    return record


def _train_chat_inspect_exit_code(exec_id: str, *, log_label: str) -> int:
    try:
        docker_client = ContainerManager._get_client()
        if docker_client is not None:
            inspected_exit_code = docker_client.api.exec_inspect(exec_id).get("ExitCode")
            return 1 if inspected_exit_code is None else int(inspected_exit_code)
    except Exception as ie:
        log_warning(f"[TrainChat] {log_label} exec_inspect failed:", ie)
    return 1


def _train_chat_interruptible_command(cmd: str, *, pidfile: str | None) -> str:
    if not pidfile:
        return cmd
    quoted_pidfile = shlex.quote(pidfile)
    return (
        f"printf '%s\\n' $$ > {quoted_pidfile}; "
        f"trap 'rm -f {quoted_pidfile}; exit 143' TERM INT; "
        f"{{ {cmd}; }}; code=$?; rm -f {quoted_pidfile}; exit $code"
    )


def _train_chat_stream_command(container, cmd: str, worker_id: int, *, suppress_sentinels: bool = False, pidfile: str | None = None, job_id: str | None = None) -> tuple[int, str]:
    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id, job_id=job_id)
    exec_id, output_gen = WorkerRuntime.stream_command(
        container,
        _train_chat_interruptible_command(cmd, pidfile=pidfile),
        worker_id,
        workdir=_train_chat_workdir(worker_id=worker_id),
    )
    chunks: list[str] = []
    for chunk in output_gen:
        if not chunk:
            continue
        chunk_text = chunk.decode("utf-8", errors="replace")
        chunks.append(chunk_text)
        if suppress_sentinels and TRAIN_CHAT_CONDA_MISSING_SENTINEL in chunk_text:
            continue
        _push_worker_log(train_room, "__train_chat__", "worker", "stdout", chunk_text, extra_data=extra_log)
    return _train_chat_inspect_exit_code(exec_id, log_label="stream"), "".join(chunks)


def _train_chat_install_done_summary(packages: list, output: str, exit_code: int) -> str:
    if exit_code == 0:
        return f"✓ Installed: {packages}"
    if TRAIN_CHAT_CONDA_MISSING_SENTINEL in output:
        return "✗ Conda/mamba is not available in this worker container"
    if _train_chat_output_has_conda_tos_error(output):
        return f"✗ Conda Terms of Service blocked installation (exit={exit_code}): {packages}"
    if _train_chat_output_has_conda_network_error(output):
        return (
            f"✗ Conda channel/network timeout while installing {packages} (exit={exit_code}). "
            "The worker could not retrieve channel metadata/repodata from conda.anaconda.org or repo.anaconda.com after repair attempts."
        )
    return f"✗ Install failed (exit={exit_code}): {packages}"


TRAIN_CHAT_REPAIR_MAX_ATTEMPTS = 3


def _train_chat_output_has_conda_tos_error(output: str) -> bool:
    text = str(output or "")
    return TRAIN_CHAT_CONDA_TOS_SENTINEL in text or "CondaToSNonInteractiveError" in text or "Terms of Service have not been accepted" in text


def _train_chat_output_has_conda_network_error(output: str) -> bool:
    text = str(output or "")
    lowered = text.lower()
    network_markers = (
        "condahttperror",
        "http 000 connection failed",
        "connecttimeouterror",
        "readtimeouterror",
        "connection to conda.anaconda.org timed out",
        "connection to repo.anaconda.com timed out",
        "connection failed for url",
    )
    metadata_markers = ("repodata", "terms.json", "notices.json", "conda-forge", "bioconda")
    return any(marker in lowered for marker in network_markers) and any(marker in lowered for marker in metadata_markers)


def _extract_conda_tos_channels(output: str) -> list[str]:
    """Return Anaconda channel URLs explicitly listed in a conda TOS error."""
    channels: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"https://repo\.anaconda\.com/[^\s'\"<>]+", str(output or "")):
        channel = match.group(0).rstrip(".,);]")
        if not channel or channel in seen:
            continue
        seen.add(channel)
        channels.append(channel)
    return channels


def _iter_conda_executable_candidates() -> Iterable[str]:
    seen: set[str] = set()
    for name, candidate in _iter_conda_manager_candidates():
        if name != "conda":
            continue
        clean = str(candidate or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            yield clean


def _build_conda_tos_accept_command(channels: list[str]) -> str:
    safe_channels = []
    seen: set[str] = set()
    for channel in channels:
        clean = str(channel or "").strip()
        if not clean.startswith("https://repo.anaconda.com/") or clean in seen:
            continue
        seen.add(clean)
        safe_channels.append(clean)
    if not safe_channels:
        return ""
    accept_args = " && ".join(
        "{conda} tos accept --override-channels --channel " + shlex.quote(channel)
        for channel in safe_channels
    )
    branches = []
    for candidate in _iter_conda_executable_candidates():
        condition = _conda_candidate_condition("conda", candidate)
        command = accept_args.replace("{conda}", shlex.quote(candidate))
        branches.append(f"{condition}; then {command}")
    if not branches:
        return ""
    return f"if {'; elif '.join(branches)}; else echo {TRAIN_CHAT_CONDA_MISSING_SENTINEL}; exit 4; fi"


def _train_chat_try_conda_tos_repair(container, *, worker_id: int, output: str, pidfile: str | None, job_id: str | None) -> tuple[bool, str]:
    channels = _extract_conda_tos_channels(output)
    if not channels:
        return False, ""
    repair_cmd = _build_conda_tos_accept_command(channels)
    if not repair_cmd:
        return False, ""
    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id, job_id=job_id)
    _push_worker_log(
        train_room,
        "__train_chat__",
        "worker",
        "stdout",
        "\n[Agentic repair] Conda Terms of Service blocked the install; accepting the channels listed by conda, then retrying.\n",
        extra_data=extra_log,
    )
    exit_code, repair_output = _train_chat_stream_command(container, repair_cmd, worker_id, suppress_sentinels=True, pidfile=pidfile, job_id=job_id)
    return exit_code == 0, repair_output


def _build_conda_network_retry_install_command(packages: list[str]) -> str:
    clean_packages = [str(pkg).strip() for pkg in packages if str(pkg or "").strip()]
    safe_pkgs = " ".join(shlex.quote(pkg) for pkg in clean_packages)
    if not safe_pkgs:
        return ""
    retry_args = (
        "config --set remote_connect_timeout_secs 30 && "
        "{conda} config --set remote_read_timeout_secs 60 && "
        "{conda} config --set remote_max_retries 3 && "
        "CONDA_NOTICES=false {conda} install -y --override-channels -c conda-forge -c bioconda "
        "--repodata-fn repodata.json " + safe_pkgs
    )
    branches = []
    for name, candidate in _iter_conda_manager_candidates():
        if name != "conda":
            continue
        condition = _conda_candidate_condition(name, candidate)
        command = retry_args.replace("{conda}", shlex.quote(candidate))
        branches.append(f"{condition}; then {shlex.quote(candidate)} {command}")
    if not branches:
        return ""
    return f"if {'; elif '.join(branches)}; else echo {TRAIN_CHAT_CONDA_MISSING_SENTINEL}; exit 4; fi"


def _train_chat_try_conda_network_repair(container, *, worker_id: int, packages: list[str], pidfile: str | None, job_id: str | None) -> tuple[int, str]:
    retry_cmd = _build_conda_network_retry_install_command(packages)
    if not retry_cmd:
        return 1, ""
    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id, job_id=job_id)
    _push_worker_log(
        train_room,
        "__train_chat__",
        "worker",
        "stdout",
        (
            "\n[Agentic repair] Conda failed while retrieving channel metadata/repodata. "
            "Retrying with longer network timeouts, notices disabled, and --override-channels to avoid default-channel metadata.\n"
        ),
        extra_data=extra_log,
    )
    return _train_chat_stream_command(container, retry_cmd, worker_id, suppress_sentinels=True, pidfile=pidfile, job_id=job_id)


def _train_chat_shell_repair_plan(
    *,
    worker_id: int,
    user_message: str,
    history: list[dict],
    previous_cmd: str,
    previous_output: str,
    attempt_number: int,
) -> str | None:
    """Ask the worker LLM for a replacement shell command after a failed shell attempt."""
    worker = get_worker_record(worker_id)
    diagnostic = _train_chat_output_for_llm(previous_output)[:3000]
    prompt = (
        "The previous worker shell command failed. You are in an agentic repair loop. "
        "Decide the next exact shell command to try, or return action=none if no safe useful retry remains. "
        "Do not repeat the same failed command unless the output indicates a transient retry is likely to help. "
        "Return JSON only using the normal Train Chat schema.\n\n"
        f"Original user goal:\n{user_message}\n\n"
        f"Failed attempt number: {attempt_number}\n"
        f"Failed shell command:\n{previous_cmd}\n\n"
        f"Observed output / diagnostics:\n{diagnostic or '(no output)'}\n\n"
        "Pick a changed strategy when possible: alternative package manager, alternate channel, prerequisite install, or direct runtime probe."
    )
    try:
        parsed = _invoke_train_chat_llm(prompt, history, worker)
    except Exception as exc:
        log_warning("[TrainChat] Repair LLM failed:", exc)
        return None
    action = _normalize_train_chat_action(parsed.get("action"))
    if action != "shell":
        return None
    shell_cmd = str(parsed.get("shell_cmd") or "").strip()
    if not shell_cmd or shell_cmd.strip() == str(previous_cmd or "").strip():
        return None
    if _is_train_shell_command_blocked(shell_cmd):
        log_warning("[TrainChat] Repair LLM proposed blocked shell command:", shell_cmd)
        return None
    return shell_cmd


def _train_chat_shell_done_summary(output: str, exit_code: int) -> str:
    if exit_code != 0:
        return f"Command failed (exit={exit_code})"
    lowered_output = str(output or "").lower()
    if " saved [" in output or "saved [" in lowered_output:
        return f"Download completed (exit={exit_code})"
    return f"Command completed (exit={exit_code})"


def _train_run_install_job(job_id: str, container, cmd: str, worker_id: int,
                           packages: list, method: str, work_dir: str) -> None:
    """Background thread: run install command, stream output via SocketIO, record result."""
    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id, job_id=job_id)
    try:
        pidfile = _train_chat_job_pidfile(job_id)
        exit_code, output = _train_chat_stream_command(container, cmd, worker_id, suppress_sentinels=True, pidfile=pidfile, job_id=job_id)
        if exit_code != 0 and method == "conda" and _train_chat_output_has_conda_tos_error(output):
            repaired, repair_output = _train_chat_try_conda_tos_repair(container, worker_id=worker_id, output=output, pidfile=pidfile, job_id=job_id)
            output = f"{output}\n--- Conda TOS repair ---\n{repair_output}"
            if repaired:
                _push_worker_log(
                    train_room,
                    "__train_chat__",
                    "worker",
                    "stdout",
                    "\n[Agentic repair] Conda TOS accepted successfully; retrying original install command.\n",
                    extra_data=extra_log,
                )
                retry_exit_code, retry_output = _train_chat_stream_command(container, cmd, worker_id, suppress_sentinels=True, pidfile=pidfile, job_id=job_id)
                output = f"{output}\n--- Retry after Conda TOS repair (exit={retry_exit_code}) ---\n{retry_output}"
                exit_code = retry_exit_code
        if exit_code != 0 and method == "conda" and _train_chat_output_has_conda_network_error(output):
            retry_exit_code, retry_output = _train_chat_try_conda_network_repair(container, worker_id=worker_id, packages=packages, pidfile=pidfile, job_id=job_id)
            if retry_output:
                output = f"{output}\n--- Retry after Conda network repair (exit={retry_exit_code}) ---\n{retry_output}"
                exit_code = retry_exit_code
        success = exit_code == 0
        runtime_snapshot = {}
        if success:
            try:
                runtime_snapshot = WorkerRuntime.refresh_after_mutation(worker_id, container=container)
            except Exception as refresh_err:
                log_warning("[TrainChat] Runtime refresh after install failed:", refresh_err)
        _TRAIN_JOBS[job_id] = _train_chat_job_record(
            status="done" if success else "error",
            output=output,
            success=success,
            packages=packages,
            method=method,
            action="install",
            worker_id=worker_id,
            pidfile=pidfile,
        )
        if runtime_snapshot:
            _TRAIN_JOBS[job_id]["runtime_state_snapshot"] = runtime_snapshot
        done_extra = dict(extra_log)
        done_extra["runtime_command"] = cmd
        if runtime_snapshot:
            done_extra["runtime_state_snapshot"] = runtime_snapshot
        _push_worker_log(
            train_room,
            "__train_chat__",
            "worker",
            "done" if success else "error",
            _train_chat_install_done_summary(packages, output, exit_code),
            extra_data=done_extra,
        )
    except Exception as e:
        _TRAIN_JOBS[job_id] = _train_chat_job_record(
            status="error", output=str(e), success=False,
            packages=packages, method=method, action="install",
            worker_id=worker_id, pidfile=_train_chat_job_pidfile(job_id),
        )
        _push_worker_log(train_room, "__train_chat__", "worker", "error", str(e), extra_data=extra_log)


def _train_run_shell_job(job_id: str, container, cmd: str, worker_id: int, user_message: str = "", history: list[dict] | None = None) -> None:
    """Background thread: run a long Train Chat shell command and repair failed attempts."""
    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id, job_id=job_id)
    try:
        pidfile = _train_chat_job_pidfile(job_id)
        current_cmd = str(cmd or "").strip()
        combined_outputs: list[str] = []
        exit_code = 1
        success = False
        for attempt in range(1, TRAIN_CHAT_REPAIR_MAX_ATTEMPTS + 1):
            if attempt > 1:
                _push_worker_log(
                    train_room,
                    "__train_chat__",
                    "worker",
                    "stdout",
                    f"\n[Agentic repair] Attempt {attempt}/{TRAIN_CHAT_REPAIR_MAX_ATTEMPTS}: {current_cmd}\n",
                    extra_data=extra_log,
                )
            exit_code, output = _train_chat_stream_command(container, current_cmd, worker_id, pidfile=pidfile, job_id=job_id)
            combined_outputs.append(f"\n--- Attempt {attempt}: {current_cmd} (exit={exit_code}) ---\n{output}")
            success = exit_code == 0
            if success:
                break
            if attempt >= TRAIN_CHAT_REPAIR_MAX_ATTEMPTS or not str(user_message or "").strip():
                break
            next_cmd = _train_chat_shell_repair_plan(
                worker_id=worker_id,
                user_message=user_message,
                history=history or [],
                previous_cmd=current_cmd,
                previous_output=output,
                attempt_number=attempt,
            )
            if not next_cmd:
                break
            current_cmd = next_cmd
        final_output = "".join(combined_outputs).strip()
        runtime_snapshot = {}
        if success:
            try:
                runtime_snapshot = WorkerRuntime.refresh_after_mutation(worker_id, container=container)
            except Exception as refresh_err:
                log_warning("[TrainChat] Runtime refresh after shell command failed:", refresh_err)
        _TRAIN_JOBS[job_id] = _train_chat_job_record(
            status="done" if success else "error",
            output=final_output,
            success=success,
            packages=[],
            method="shell",
            action="shell",
            worker_id=worker_id,
            pidfile=pidfile,
        )
        if runtime_snapshot:
            _TRAIN_JOBS[job_id]["runtime_state_snapshot"] = runtime_snapshot
        done_extra = dict(extra_log)
        done_extra["runtime_command"] = current_cmd
        if runtime_snapshot:
            done_extra["runtime_state_snapshot"] = runtime_snapshot
        _push_worker_log(
            train_room,
            "__train_chat__",
            "worker",
            "done" if success else "error",
            _train_chat_shell_done_summary(final_output, exit_code),
            extra_data=done_extra,
        )
    except Exception as e:
        _TRAIN_JOBS[job_id] = _train_chat_job_record(
            status="error", output=str(e), success=False,
            packages=[], method="shell", action="shell",
            worker_id=worker_id, pidfile=_train_chat_job_pidfile(job_id),
        )
        _push_worker_log(train_room, "__train_chat__", "worker", "error", str(e), extra_data=extra_log)


def _build_python_code_command(code: str, *, fallback_on_failure: bool = False, success_output: str | None = None) -> str:
    """Return a python -c command that prefers python3 and can fall back to python."""
    safe_code = shlex.quote(str(code or ""))
    success_cmd = ""
    if success_output:
        success_cmd = f" && printf '%s\\n' {shlex.quote(success_output)}"
    primary = f"python3 -c {safe_code}{success_cmd}"
    fallback = f"python -c {safe_code}{success_cmd}"
    if fallback_on_failure:
        return (
            "( ( if command -v python3 >/dev/null 2>&1; then "
            f"{primary}; "
            "else false; fi ) || "
            f"{fallback} )"
        )
    return (
        "if command -v python3 >/dev/null 2>&1; then "
        f"{primary}; "
        "else "
        f"{fallback}; "
        "fi"
    )


def _build_python_import_check_command(package_name: str) -> str:
    """Return a safe importlib probe for Train Chat package checks."""
    lookup_name = _python_package_lookup_name(package_name)
    import_name = str(lookup_name or "").strip().replace("-", "_")
    return (
        _build_python_code_command(
            "import importlib.util; "
            f"raise SystemExit(0 if importlib.util.find_spec({import_name!r}) else 1)",
            fallback_on_failure=True,
            success_output="ok",
        )
        + " 2>/dev/null"
    )


def _is_version_constraint_comma(package_text: str, comma_index: int) -> bool:
    """Return whether a comma continues a PEP 440 version constraint.

    Package specs such as ``numpy>=1.20,<2`` are a single pip requirement, not
    two packages. Treat a comma followed by another comparison operator as part
    of the same package while still splitting natural lists like
    ``scanpy, anndata``.
    """
    remainder = package_text[comma_index + 1 :].lstrip()
    return bool(remainder) and remainder[0] in "<>=!~"


def _split_train_chat_package_text(package_text: str) -> list[str]:
    """Split comma/newline-delimited package text without breaking package specs.

    LLMs sometimes return ``"scanpy, anndata"`` or dict fields with the same
    shape. Keep Python extras such as ``scanpy[leiden,bbknn]`` and version
    constraints such as ``numpy>=1.20,<2`` intact while still splitting natural
    package separators.
    """
    text = str(package_text or "")
    items: list[str] = []
    current: list[str] = []
    bracket_depth = 0
    for idx, ch in enumerate(text):
        if ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1

        is_separator = ch in {",", "，", "；", "\n", "\r"}
        if ch == "," and _is_version_constraint_comma(text, idx):
            is_separator = False

        if bracket_depth == 0 and is_separator:
            item = "".join(current).strip()
            if item:
                items.append(item)
            current = []
            continue
        current.append(ch)
    item = "".join(current).strip()
    if item:
        items.append(item)
    return items


def _is_safe_package_manager_spec(package: str) -> bool:
    """Return whether a package spec is safe to pass to pip/conda/R installers.

    Shell quoting prevents command injection, but package managers still
    interpret leading-dash arguments as options. Package specs may come from LLM
    payloads and user shortcuts, so reject option-like/control-character specs
    instead of letting them change installer behavior (for example
    ``-r requirements.txt`` or ``--index-url ...``).
    """
    package = str(package or "").strip()
    if not package or package.startswith("-"):
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in package)


def _is_safe_train_chat_package_spec(package: str) -> bool:
    """Return whether a Train Chat package spec is safe to pass to package managers."""
    return _is_safe_package_manager_spec(package)


def _normalize_train_chat_packages(raw_packages: Any) -> list[str]:
    """Normalize Train Chat package payloads from LLM or shortcut parsers.

    Providers sometimes return a single string containing multiple packages
    (for example ``"scanpy, anndata"``) even though the prompt asks for a
    list. Split only on natural package separators so each package is installed
    or checked independently instead of being passed to pip/conda as one invalid
    quoted spec.
    """
    if isinstance(raw_packages, str):
        raw_packages = _split_train_chat_package_text(raw_packages)
    elif not isinstance(raw_packages, (list, tuple, set)):
        raw_packages = []
    packages: list[str] = []
    seen: set[str] = set()
    for raw_pkg in raw_packages:
        if isinstance(raw_pkg, dict):
            raw_pkg = (
                raw_pkg.get("name")
                or raw_pkg.get("package")
                or raw_pkg.get("package_name")
                or raw_pkg.get("spec")
            )
        if not isinstance(raw_pkg, str):
            continue
        for package in _split_train_chat_package_text(raw_pkg):
            if not _is_safe_train_chat_package_spec(package):
                continue
            package_key = package.casefold()
            if package_key in seen:
                continue
            seen.add(package_key)
            packages.append(package)
    return packages


TRAIN_CHAT_HISTORY_MAX_CHARS = 12000
TRAIN_CHAT_HISTORY_HEAD_CHARS = 2000


def _truncate_train_chat_history_content(content: str) -> str:
    """Bound Train Chat history turns while preserving useful context.

    Frontend history can include terminal output blocks. Keeping an unbounded
    output transcript in the next LLM call is wasteful and can trip provider
    limits, but pending job IDs are commonly near the start of assistant output
    while recent error details are near the end. Preserve both edges.
    """
    if len(content) <= TRAIN_CHAT_HISTORY_MAX_CHARS:
        return content
    head = content[:TRAIN_CHAT_HISTORY_HEAD_CHARS].rstrip()
    tail_chars = max(0, TRAIN_CHAT_HISTORY_MAX_CHARS - TRAIN_CHAT_HISTORY_HEAD_CHARS)
    tail = content[-tail_chars:].lstrip()
    omitted = len(content) - len(head) - len(tail)
    return f"{head}\n\n[... omitted {omitted} chars from previous Train Chat output ...]\n\n{tail}"


def _normalize_train_chat_history(raw_history: Any) -> list[dict[str, str]]:
    """Keep Train Chat history safe for LLM context and pending-job checks."""
    if not isinstance(raw_history, list):
        return []
    history: list[dict[str, str]] = []
    for raw_turn in raw_history[-12:]:
        if not isinstance(raw_turn, dict):
            continue
        role = str(raw_turn.get("role") or "user").strip().lower()
        if role not in ("user", "assistant"):
            role = "user"
        content = _truncate_train_chat_history_content(str(raw_turn.get("content") or ""))
        if content:
            history.append({"role": role, "content": content})
    return history


def _format_train_chat_package_profile_rows(packages: list[Any]) -> str:
    lines: list[str] = []
    for pkg in packages:
        name = str(getattr(pkg, "package_name", "") or "").strip()
        if not name:
            continue
        version = str(getattr(pkg, "version_installed", "") or "").strip()
        pkg_type = str(getattr(pkg, "package_type", "") or "python").strip() or "python"
        notes = str(getattr(pkg, "notes", "") or "").strip()
        version_text = f"=={version}" if version else ""
        note_text = f" — {notes}" if notes else ""
        lines.append(f"- {name}{version_text} ({pkg_type}){note_text}")
    return "\n".join(lines)


def _train_chat_package_profile_reply(
    *,
    user_message: str,
    worker_id: int,
    packages: list[Any],
    query_label: str = "recorded packages",
) -> str:
    """Use the worker LLM to turn registry package rows into a natural reply."""
    package_rows = _format_train_chat_package_profile_rows(packages)
    package_text = package_rows or "(no matching package profile rows recorded)"
    prompt = (
        "You are the package manager for a bioinformatics worker.\n"
        f"Worker id: {worker_id}\n"
        f"User asked: {user_message!r}\n"
        f"Registry query: {query_label}\n"
        "Package profile rows from the worker registry:\n"
        f"{package_text}\n\n"
        "Reply naturally in English unless another language is explicitly requested. Give the direct answer first. "
        "Do not mention regexes, shortcuts, implementation details, or that you are only formatting rows. "
        "Do not tell the user to run commands themselves. If no rows are present, say no matching packages are recorded and offer to check directly."
    )
    try:
        llm_route = resolve_openai_route(
            "worker",
            fallback_model=(CONFIG.openai_model_worker or "gpt-4o-mini"),
        )
        client = llm_route["client"]
        model = str(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-4o-mini")
        if client is None:
            llm_route = resolve_openai_route(
                "worker",
                fallback_model=(CONFIG.openai_model_worker or model or "gpt-4o-mini"),
            )
            client = llm_route["client"]
            model = str(llm_route.get("model") or CONFIG.openai_model_worker or model or "gpt-4o-mini")
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
            )
            reply = str(resp.choices[0].message.content or "").strip()
        else:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
            )
            reply = str(resp.choices[0].message.content or "").strip()
        if reply:
            return reply
    except Exception as e:
        log_warning("[TrainChat] Package-profile reply LLM failed:", e)
        return _train_chat_llm_unavailable_reply(e, user_message=user_message)
    return _train_chat_llm_unavailable_reply("empty package-profile reply", user_message=user_message)


def _format_train_chat_local_skill_rows(skills: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for idx, skill in enumerate(skills, 1):
        skill_id = str(skill.get("id") or "").strip()
        title = str(skill.get("display_name") or skill_id or "skill").strip()
        description = str(skill.get("description") or "").replace("\n", " ").strip()
        source_doc = skill.get("source") if isinstance(skill.get("source"), dict) else {}
        source = str(
            skill.get("source_slug")
            or source_doc.get("slug")
            or source_doc.get("repo_url")
            or source_doc.get("source_type")
            or skill.get("source_kind")
            or "worker-local"
        ).strip()
        status = "disabled" if skill.get("enabled") is False else "active"
        if len(description) > 260:
            description = description[:260] + "..."
        lines.append(
            f"{idx}. Active Skill id={skill_id or '-'} status={status}\n"
            f"   Name: {title or '-'}\n"
            f"   Source: {source or '-'}\n"
            f"   Description: {description or '-'}"
        )
    return "\n".join(lines)


def _format_train_chat_skill_card_rows(cards: list[Any]) -> str:
    lines: list[str] = []
    for idx, card in enumerate(cards, 1):
        title = str(getattr(card, "title", "") or "").strip()
        summary = str(getattr(card, "summary", "") or "").replace("\n", " ").strip()
        skill_type = str(getattr(card, "skill_type", "") or "analysis").strip()
        status = str(getattr(card, "status", "") or "draft").strip()
        steps = getattr(card, "steps_json", None) or []
        packages = getattr(card, "recommended_packages_json", None) or []
        outputs = getattr(card, "outputs_json", None) or []
        if len(summary) > 260:
            summary = summary[:260] + "..."
        step_preview = " → ".join(str(x) for x in steps[:6]) if steps else "-"
        lines.append(
            f"{idx}. Skill Card id={getattr(card, 'id', '')} type={skill_type} status={status}\n"
            f"   Title: {title or '-'}\n"
            f"   Summary: {summary or '-'}\n"
            f"   Workflow: {step_preview}\n"
            f"   Packages: {', '.join(str(x) for x in packages[:8]) if packages else '-'}\n"
            f"   Outputs: {', '.join(str(x) for x in outputs[:6]) if outputs else '-'}"
        )
    return "\n".join(lines)


def _train_chat_list_worker_skills(worker_id: int, limit: int = 12) -> tuple[bool, str]:
    safe_limit = max(1, min(int(limit or 12), 50))
    local_rows = list_worker_local_skills(worker_id)[:safe_limit]
    card_rows = list_skill_cards(worker_db_id=worker_id, limit=safe_limit)
    sections: list[str] = []
    if local_rows:
        sections.append("Active worker-local skills:\n" + _format_train_chat_local_skill_rows(local_rows))
    if card_rows:
        sections.append("Skill cards / drafts:\n" + _format_train_chat_skill_card_rows(card_rows))
    if not sections:
        return True, "No active worker-local skills or skill cards are recorded for this worker yet."
    return True, "\n\n".join(sections)


def _train_chat_list_experience_pack(worker_id: int, limit: int = 12) -> tuple[bool, str]:
    content = read_experience_pack(worker_db_id=worker_id, include_legacy_cards=True).strip()
    if not content:
        return True, "No experience pack notes are recorded for this worker yet."
    if len(content) > 6000:
        content = content[:6000].rstrip() + "\n\n[... truncated experience pack ...]"
    return True, content


TRAIN_CHAT_R_MISSING_SENTINEL = "__TRAIN_CHAT_R_RUNTIME_MISSING__"
TRAIN_CHAT_CONDA_MISSING_SENTINEL = "__TRAIN_CHAT_CONDA_RUNTIME_MISSING__"
TRAIN_CHAT_NO_SNAPSHOT_SENTINEL = "__TRAIN_CHAT_NO_WORKER_IMAGE_SNAPSHOT__"
TRAIN_CHAT_IMAGE_FALLBACK_SENTINEL = "__TRAIN_CHAT_WORKER_IMAGE_FALLBACK__"
CONDA_MANAGER_CANDIDATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("micromamba", ("micromamba", f"{CANONICAL_CONDA_PREFIX}/bin/micromamba", "/opt/conda/bin/micromamba", "/usr/local/conda/bin/micromamba", "/workspace/miniforge3/bin/micromamba", "/workspace/miniconda3/bin/micromamba", "/root/micromamba/bin/micromamba")),
    ("mamba", ("mamba", f"{CANONICAL_CONDA_PREFIX}/bin/mamba", "/opt/conda/bin/mamba", "/usr/local/conda/bin/mamba", "/workspace/miniforge3/bin/mamba", "/workspace/miniconda3/bin/mamba", "/root/miniconda3/bin/mamba", "/root/anaconda3/bin/mamba")),
    ("conda", ("conda", f"{CANONICAL_CONDA_PREFIX}/bin/conda", "/opt/conda/bin/conda", "/usr/local/conda/bin/conda", "/workspace/miniforge3/bin/conda", "/workspace/miniconda3/bin/conda", "/root/miniconda3/bin/conda", "/root/anaconda3/bin/conda")),
)
_ALLOWED_CONDA_SUBCOMMANDS = {"install", "remove"}


def _iter_conda_manager_candidates() -> Iterable[tuple[str, str]]:
    """Yield conda-family executable candidates in preference order."""
    seen: set[str] = set()
    for name, candidates in CONDA_MANAGER_CANDIDATES:
        for candidate in candidates:
            clean = str(candidate or "").strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            yield name, clean


def _conda_candidate_condition(name: str, candidate: str) -> str:
    if candidate == name:
        return f"command -v {shlex.quote(name)} >/dev/null 2>&1"
    return f"test -x {shlex.quote(candidate)}"


def _conda_manager_probe_terms() -> list[str]:
    return [_conda_candidate_condition(name, candidate) for name, candidate in _iter_conda_manager_candidates()]


def _build_conda_candidate_command(candidate: str, args: str) -> str:
    clean_args = str(args or "").strip()
    return f"{shlex.quote(str(candidate or '').strip())}{(' ' + clean_args) if clean_args else ''}"


def _build_conda_candidate_branches(args: str) -> list[str]:
    return [
        f"{_conda_candidate_condition(name, candidate)}; then {_build_conda_candidate_command(candidate, args)}"
        for name, candidate in _iter_conda_manager_candidates()
    ]


def _build_conda_if_else_command(args: str, *, missing_manager_clause: str) -> str:
    branches = _build_conda_candidate_branches(args)
    if not branches:
        return missing_manager_clause
    return f"if {'; elif '.join(branches)}; else {missing_manager_clause} fi"


def _build_conda_manager_command(subcommand: str, packages: list[str], *, include_bio_channels: bool = False) -> str:
    clean_subcommand = str(subcommand or "").strip().lower()
    if clean_subcommand not in _ALLOWED_CONDA_SUBCOMMANDS:
        raise ValueError(f"Unsupported conda subcommand: {subcommand}")
    clean_packages = [str(pkg).strip() for pkg in packages if str(pkg or "").strip()]
    safe_pkgs = " ".join(shlex.quote(pkg) for pkg in clean_packages)
    channel_args = " -c conda-forge -c bioconda" if include_bio_channels else ""
    manager_args = f"{clean_subcommand} -y{channel_args}{(' ' + safe_pkgs) if safe_pkgs else ''}"
    return _build_conda_if_else_command(
        manager_args,
        missing_manager_clause=f"echo {TRAIN_CHAT_CONDA_MISSING_SENTINEL}; exit 4;",
    )

def _build_conda_install_command(packages: list[str]) -> str:
    return _build_conda_manager_command("install", packages, include_bio_channels=True)


def _build_conda_uninstall_command(packages: list[str]) -> str:
    return _build_conda_manager_command("remove", packages)


def _build_python_module_command(module: str, args: list[str], *, fallback_on_failure: bool = False) -> str:
    safe_module = shlex.quote(str(module or "").strip())
    safe_args = " ".join(shlex.quote(str(arg)) for arg in args)
    command = f"-m {safe_module}" + (f" {safe_args}" if safe_args else "")
    if fallback_on_failure:
        return (
            "( ( if command -v python3 >/dev/null 2>&1; then "
            f"python3 {command}; "
            "else false; fi ) || "
            f"python {command} )"
        )
    return (
        "if command -v python3 >/dev/null 2>&1; then "
        f"python3 {command}; "
        "else "
        f"python {command}; "
        "fi"
    )


def _build_pip_install_command(packages: list[str]) -> str:
    return _build_python_module_command("pip", ["install", "--no-cache-dir", *packages])


def _build_pip_uninstall_command(packages: list[str]) -> str:
    return _build_python_module_command("pip", ["uninstall", "-y", *packages])


def _build_pip_show_command(package_name: str) -> str:
    return _build_python_module_command("pip", ["show", package_name], fallback_on_failure=True) + " 2>/dev/null"


def _build_pip_list_command() -> str:
    return _build_python_module_command("pip", ["list", "--format=columns"], fallback_on_failure=True)


def _build_conda_list_command(*, missing_manager_clause: str | None = None) -> str:
    """Return a conda-family list command that probes PATH plus common conda install paths."""
    if missing_manager_clause is None:
        missing_manager_clause = f"echo {TRAIN_CHAT_CONDA_MISSING_SENTINEL}; exit 4;"
    return _build_conda_if_else_command("list", missing_manager_clause=missing_manager_clause)


def _build_conda_list_check_command(package_name: str) -> str:
    safe_pkg = shlex.quote(str(package_name).strip().lower())
    manager_list = _build_conda_list_command(missing_manager_clause="exit 4;")
    return (
        f"( {manager_list} ) 2>/dev/null | "
        f"awk -v pkg={safe_pkg} 'tolower($1)==pkg {{found=1}} END{{exit found ? 0 : 1}}'"
    )


def _probe_conda_manager(container, *, worker_id: int = 0, worker: Any | None = None) -> bool:
    try:
        if int(worker_id or 0) > 0:
            for tool in ("micromamba", "mamba", "conda"):
                info = WorkerRuntime.resolve_tool(int(worker_id or 0), tool, container=container, worker=worker)
                if info.get("available") and info.get("path"):
                    return True
        exit_code, _output = ContainerManager.exec_command(
            container,
            " || ".join(_conda_manager_probe_terms()),
            workdir=_train_chat_workdir(worker_id=worker_id, worker=worker),
        )
        return exit_code == 0
    except Exception as e:
        log_warning("[TrainChat] Conda manager probe failed:", e)
        return False


def _probe_conda_manager_for_worker(container, *, worker_id: int = 0, worker: Any | None = None) -> bool:
    """Probe conda while keeping old monkeypatched probe callables compatible."""
    try:
        return _probe_conda_manager(container, worker_id=worker_id, worker=worker)
    except TypeError:
        return _probe_conda_manager(container)


def _train_chat_container_labels(container) -> dict[str, str]:
    labels = getattr(container, "labels", None)
    if not isinstance(labels, dict):
        attrs = getattr(container, "attrs", None)
        config = attrs.get("Config") if isinstance(attrs, dict) else None
        labels = config.get("Labels") if isinstance(config, dict) else {}
    if not isinstance(labels, dict):
        return {}
    return {str(key): str(value) for key, value in labels.items() if value is not None}


def _train_chat_image_fallback_details(container) -> dict[str, str]:
    labels = _train_chat_container_labels(container)
    if str(labels.get("biolab.image_fallback_used") or "") != "1":
        return {}
    fallback_reason = str(labels.get("biolab.image_fallback_reason") or "").strip()
    running_image = str(labels.get("biolab.running_image") or labels.get("biolab.image") or "").strip()
    if not running_image and fallback_reason and " using " in fallback_reason:
        running_image = fallback_reason.rsplit(" using ", 1)[-1].split(";", 1)[0].strip()
    details = {
        "requested_image": str(labels.get("biolab.requested_image") or "").strip(),
        "fallback_reason": fallback_reason,
        "running_image": running_image,
    }
    return {key: value for key, value in details.items() if value}


def _train_chat_image_fallback_hint(container) -> str:
    details = _train_chat_image_fallback_details(container)
    if not details:
        return ""
    lines = [TRAIN_CHAT_IMAGE_FALLBACK_SENTINEL]
    for key in ("requested_image", "running_image", "fallback_reason"):
        value = details.get(key)
        if value:
            lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def _train_chat_sentinel_value(output_text: str, key: str) -> str:
    prefix = f"{key}="
    for line in str(output_text or "").splitlines():
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return ""


def _worker_recorded_environment_snapshot(worker) -> str:
    return str(getattr(worker, "docker_image_id", "") or "").strip()


def _worker_has_environment_snapshot(worker) -> bool:
    image_id = _worker_recorded_environment_snapshot(worker)
    return bool(image_id and ContainerManager.image_exists(image_id))


def _train_chat_no_snapshot_hint(worker) -> str:
    """Return the Train Chat no-snapshot sentinel when a worker lacks a usable saved image."""
    image_id = _worker_recorded_environment_snapshot(worker)
    if image_id and not _worker_has_environment_snapshot(worker):
        return f"{TRAIN_CHAT_IMAGE_FALLBACK_SENTINEL}\nrequested_image={image_id}\nrunning_image=not available\nfallback_reason=saved worker image is recorded but missing from local Docker\n"
    return f"{TRAIN_CHAT_NO_SNAPSHOT_SENTINEL}\n" if not image_id else ""


def _build_r_package_list_command() -> str:
    r_expr = (
        'ip <- installed.packages(); '
        'cat(paste(ip[, "Package"], ip[, "Version"], sep="=="), sep="\\n")'
    )
    safe_expr = shlex.quote(r_expr)
    rscript_branches = [
        "command -v Rscript >/dev/null 2>&1; then Rscript",
        f"test -x {CANONICAL_CONDA_PREFIX}/bin/Rscript; then {CANONICAL_CONDA_PREFIX}/bin/Rscript",
        "test -x /opt/conda/bin/Rscript; then /opt/conda/bin/Rscript",
        "test -x /workspace/miniforge3/bin/Rscript; then /workspace/miniforge3/bin/Rscript",
        "test -x /workspace/miniconda3/bin/Rscript; then /workspace/miniconda3/bin/Rscript",
        "test -x /usr/local/bin/Rscript; then /usr/local/bin/Rscript",
        "test -x /usr/bin/Rscript; then /usr/bin/Rscript",
    ]
    r_branches = [
        "command -v R >/dev/null 2>&1; then R -q",
        f"test -x {CANONICAL_CONDA_PREFIX}/bin/R; then {CANONICAL_CONDA_PREFIX}/bin/R -q",
        "test -x /opt/conda/bin/R; then /opt/conda/bin/R -q",
        "test -x /workspace/miniforge3/bin/R; then /workspace/miniforge3/bin/R -q",
        "test -x /workspace/miniconda3/bin/R; then /workspace/miniconda3/bin/R -q",
        "test -x /usr/local/bin/R; then /usr/local/bin/R -q",
        "test -x /usr/bin/R; then /usr/bin/R -q",
    ]
    branches = [f"{branch} -e {safe_expr}" for branch in rscript_branches] + [f"{branch} -e {safe_expr}" for branch in r_branches]
    return f"if {'; elif '.join(branches)}; else echo {TRAIN_CHAT_R_MISSING_SENTINEL}; exit 3; fi"


def _message_looks_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def _train_chat_display_output(action: str, output: str) -> str:
    output_text = str(output or "")
    if action == "r_list" and TRAIN_CHAT_R_MISSING_SENTINEL in output_text:
        return ""
    if TRAIN_CHAT_CONDA_MISSING_SENTINEL in output_text:
        return ""
    if TRAIN_CHAT_NO_SNAPSHOT_SENTINEL in output_text:
        return ""
    if TRAIN_CHAT_IMAGE_FALLBACK_SENTINEL in output_text:
        return ""
    return output_text


def _train_chat_job_status_diagnostic(job_id: str, status: str) -> str:
    return f"Background install job status: {status}. Job id: {job_id}."


def _new_train_chat_job_id(worker_id: int) -> str:
    """Return a collision-resistant Train Chat background job id."""
    return f"{worker_id}_{int(time.time())}_{uuid.uuid4().hex[:12]}"


def _extract_train_chat_job_id(content: str) -> str:
    """Return the Train Chat job id embedded in persisted assistant history."""
    marker = "__JOB__"
    marker_idx = str(content or "").find(marker)
    if marker_idx < 0:
        return ""
    suffix = str(content or "")[marker_idx + len(marker):].strip()
    chars: list[str] = []
    for ch in suffix:
        if ch.isalnum() or ch in ("-", "_", "."):
            chars.append(ch)
        else:
            break
    return "".join(chars)


def _train_chat_user_asks_job_status(user_message: str) -> bool:
    """Return True when the user is asking about the previous background job.

    Completed job markers remain in chat history. Without this guard, any later
    request (for example “安装 miniconda”) is swallowed by the old job-result
    branch and the Package Manager keeps summarizing the previous command.
    """
    text = str(user_message or "").strip().lower()
    if not text:
        return False
    status_markers = (
        "状态", "进度", "咋样", "怎么样", "好了", "好了吗", "完成", "结束", "跑完", "到哪", "什么情况",
        "status", "progress", "done", "finished", "complete", "completed", "still running", "how is it", "how's it",
    )
    action_markers = (
        "安装", "下载", "卸载", "检查", "列出", "运行", "执行", "配置", "继续安装", "帮我装", "需要",
        "install", "download", "uninstall", "check", "list", "run", "execute", "configure",
    )
    if any(marker in text for marker in action_markers) and not any(marker in text for marker in status_markers):
        return False
    return any(marker in text for marker in status_markers)


def _train_chat_response_packages(parsed: dict) -> list[str]:
    """Return API-safe package metadata for Train Chat responses."""
    return _normalize_train_chat_packages(parsed.get("packages"))


TRAIN_CHAT_MUTATING_PACKAGE_ACTIONS = {"install", "uninstall"}
TRAIN_CHAT_PACKAGE_ACTIONS = TRAIN_CHAT_MUTATING_PACKAGE_ACTIONS | {"check"}
TRAIN_CHAT_CONTAINER_ACTIONS = TRAIN_CHAT_PACKAGE_ACTIONS | {"r_list", "list", "shell"}
TRAIN_CHAT_NON_CONTAINER_OUTPUT_ACTIONS = {"memory", "cards", "skill_cards", "context_update", "use_skill", "install_skill"}
TRAIN_CHAT_ACTIONS = {"none", "annotate"} | TRAIN_CHAT_NON_CONTAINER_OUTPUT_ACTIONS | TRAIN_CHAT_CONTAINER_ACTIONS


def _normalize_train_chat_action(value: Any) -> str:
    """Return a supported Train Chat action, defaulting malformed LLM payloads to no-op."""
    action = str(value or "none").strip().lower()
    return action if action in TRAIN_CHAT_ACTIONS else "none"


def _normalize_train_chat_method(value: Any) -> str:
    """Return a supported package-management method for command execution/API metadata."""
    method = str(value or "pip").strip().lower()
    return method if method in ("pip", "conda") else "pip"


def _train_chat_is_download_info_followup(user_message: str, parsed: dict) -> bool:
    """Return True when a platform/link follow-up should not start a container.

    Users often ask for an official installer link, then reply with short choices
    like “WSL版本吧” or “就linux版本就行吧”. The LLM can over-route those
    follow-ups to shell because earlier context mentioned downloading. Keep them
    informational unless the user explicitly asks to execute inside the worker.
    """
    if _normalize_train_chat_action(parsed.get("action")) != "shell":
        return False
    text = str(user_message or "").strip().lower()
    if not text:
        return False
    info_markers = (
        "链接", "官方", "官网", "文档", "页面", "地址",
        "link", "url", "official", "docs", "documentation", "page",
        "wsl", "linux", "macos", "mac", "windows", "x86_64", "arm64",
    )
    execute_markers = (
        "安装", "下载到", "下载进", "装到", "在容器", "容器里", "帮我下", "帮我装", "现在下", "现在装",
        "install", "download into", "download to", "run", "execute", "inside container", "in the container",
    )
    if not any(marker in text for marker in info_markers):
        return False
    if any(marker in text for marker in execute_markers):
        return False
    return True


def _coerce_train_chat_download_info_followup(parsed: dict, user_message: str) -> dict:
    if not _train_chat_is_download_info_followup(user_message, parsed):
        return parsed
    coerced = dict(parsed)
    coerced["action"] = "none"
    reply = str(coerced.get("reply") or "").strip()
    if not reply:
        if _message_looks_chinese(user_message):
            reply = (
                "Use the Linux x86_64 version for Linux/WSL: "
                "https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh"
            )
        else:
            reply = "Use the Linux x86_64 installer: https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh"
        coerced["reply"] = reply
    coerced.pop("shell_cmd", None)
    return coerced


_TRAIN_SHELL_BLOCKED_EXECUTABLES = {"rmdir", "dd", "sudo"}
_TRAIN_SHELL_BLOCKED_OPERATORS = {">", ">>", "<", "<<"}
_TRAIN_SHELL_COMMAND_SEPARATORS = {";", "&&", "||", "|"}


def _split_train_shell_tokens(command: str) -> list[str]:
    """Split a shell command while keeping shell operators as their own tokens."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    return list(lexer)


def _chmod_mode_grants_world_write(mode: str) -> bool:
    """Return whether a chmod mode obviously grants write access to everyone/others."""
    clean_mode = str(mode or "").strip()
    if not clean_mode:
        return False
    if clean_mode.isdigit():
        try:
            return bool(int(clean_mode[-1], 8) & 0o2)
        except ValueError:
            return False
    for clause in clean_mode.split(","):
        if "w" not in clause:
            continue
        op_idx = next((idx for idx, ch in enumerate(clause) if ch in "+="), -1)
        if op_idx < 0:
            continue
        who = clause[:op_idx]
        if not who or "a" in who or "o" in who:
            return True
    return False


def _chmod_uses_world_writable_mode(tokens: list[str], chmod_idx: int) -> bool:
    """Return whether a chmod command uses an obvious world-writable mode."""
    for token in tokens[chmod_idx + 1:]:
        if token in _TRAIN_SHELL_COMMAND_SEPARATORS:
            return False
        if token == "--" or token.startswith("-"):
            continue
        return _chmod_mode_grants_world_write(token)
    return False


def _is_allowed_train_shell_redirect_token(token: str) -> bool:
    """Allow common harmless redirects while blocking arbitrary file writes.

    Package-manager probes frequently use `>/dev/null 2>&1`. Blocking all
    redirects made safe install/check commands fail, but arbitrary redirection
    can still overwrite files, so only allow redirects to /dev/null and fd joins.
    """
    lowered = str(token or "").strip().lower()
    if not lowered:
        return False
    if re.fullmatch(r"\d?>&\d", lowered):
        return True
    if re.fullmatch(r"\d?>>?/dev/null", lowered):
        return True
    return False


def _rm_command_is_allowed_temp_cleanup(tokens: list[str], rm_idx: int) -> bool:
    """Allow narrow cleanup of downloaded installer files under /tmp only."""
    paths: list[str] = []
    for token in tokens[rm_idx + 1:]:
        if token in _TRAIN_SHELL_COMMAND_SEPARATORS:
            break
        if token == "--":
            continue
        if token.startswith("-"):
            # Allow simple force cleanup, but never recursive deletion.
            if "r" in token.lower():
                return False
            if set(token.lower().lstrip("-")) <= {"f", "v"}:
                continue
            return False
        paths.append(token)
    if not paths:
        return False
    for path in paths:
        clean = str(path or "").strip()
        if not re.fullmatch(r"/tmp/[A-Za-z0-9_.-]+\.(sh|bash|run)", clean):
            return False
    return True


def _find_nested_shell_command_arg(tokens: list[str], shell_idx: int) -> int | None:
    """Return the command argument index for sh/bash -c style invocations."""
    option_idx = shell_idx + 1
    while option_idx < len(tokens):
        option = tokens[option_idx]
        if option == "--":
            option_idx += 1
            continue
        if not option.startswith("-") or option == "-":
            break
        if "c" in option[1:]:
            return option_idx + 1
        option_idx += 1
    return None


def _is_train_shell_command_blocked(shell_cmd: str, *, _depth: int = 0) -> bool:
    """Return True for Train Chat shell commands that are destructive or too risky.

    Train Chat shell actions come from the LLM and execute inside a worker
    container, so keep them useful for checks/git clones while refusing obvious
    destructive commands, redirection writes, and download-to-shell patterns.
    """
    command = str(shell_cmd or "").strip()
    if not command:
        return True
    compact_command = command.replace(" ", "").lower()
    if "$(" in command or "`" in command:
        return True
    if ("curl" in compact_command or "wget" in compact_command) and ("|sh" in compact_command or "|bash" in compact_command):
        return True
    try:
        tokens = _split_train_shell_tokens(command)
    except ValueError:
        return True
    if not tokens:
        return True

    current_executable = ""
    checked_nested_command_args: set[int] = set()
    for idx, token in enumerate(tokens):
        if idx in checked_nested_command_args:
            continue
        lowered = token.lower()
        executable = os.path.basename(lowered)
        starts_command = idx == 0 or tokens[idx - 1] in _TRAIN_SHELL_COMMAND_SEPARATORS
        if starts_command and lowered not in _TRAIN_SHELL_COMMAND_SEPARATORS:
            current_executable = executable
        if executable in {"sh", "bash"}:
            command_arg_idx = _find_nested_shell_command_arg(tokens, idx)
            if command_arg_idx is not None and command_arg_idx < len(tokens):
                if _depth >= 2 or _is_train_shell_command_blocked(tokens[command_arg_idx], _depth=_depth + 1):
                    return True
                checked_nested_command_args.add(command_arg_idx)

        if executable == "rm" and not _rm_command_is_allowed_temp_cleanup(tokens, idx):
            return True
        if executable in _TRAIN_SHELL_BLOCKED_EXECUTABLES or executable.startswith("mkfs"):
            return True
        if lowered in _TRAIN_SHELL_BLOCKED_OPERATORS or any(op in lowered for op in _TRAIN_SHELL_BLOCKED_OPERATORS):
            split_redirect_to_null = lowered in {">", ">>"} and idx + 1 < len(tokens) and tokens[idx + 1].lower() == "/dev/null"
            split_fd_join = lowered == ">&" and idx > 0 and idx + 1 < len(tokens) and tokens[idx - 1].isdigit() and tokens[idx + 1].isdigit()
            split_stdout_to_stderr = lowered == ">&" and idx + 1 < len(tokens) and tokens[idx + 1] == "2"
            if not (split_redirect_to_null or split_fd_join or split_stdout_to_stderr or _is_allowed_train_shell_redirect_token(lowered)):
                return True
        if starts_command and executable == "chmod" and _chmod_uses_world_writable_mode(tokens, idx):
            return True
        if lowered == "|" and idx + 1 < len(tokens):
            next_cmd = os.path.basename(tokens[idx + 1].lower())
            if current_executable in {"curl", "wget"} and next_cmd in {"sh", "bash"}:
                return True
        if lowered in _TRAIN_SHELL_COMMAND_SEPARATORS:
            continue
    return False


CONDA_PACKAGE_NAME_ALIASES = {
    "seurat": "r-seurat",
}


R_PACKAGE_NAME_ALIASES = {
    "seurat": "Seurat",
    "r-seurat": "Seurat",
}

RUNTIME_TOOL_CHECK_NAMES = {"conda", "mamba", "micromamba", "python", "python3", "pip", "r", "rscript"}


def _normalize_conda_package_names(packages: list[str]) -> list[str]:
    """Normalize known conda package names after intent parsing.

    This deliberately does not parse the user's sentence. It only maps already
    parsed package names to canonical conda package names, keeping intent
    routing extensible and owned by the LLM/parser rather than keyword hacks.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for package in packages:
        clean = str(package or "").strip()
        if not clean:
            continue
        mapped = CONDA_PACKAGE_NAME_ALIASES.get(clean.casefold(), clean)
        key = mapped.casefold()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(mapped)
    return normalized


def _build_miniconda_setup_command() -> str:
    """Build a staged shell command that installs Miniconda and verifies conda."""
    installer = "/tmp/Miniconda3-latest-Linux-x86_64.sh"
    url = "https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh"
    prefix = CANONICAL_CONDA_PREFIX
    conda_bin = f"{prefix}/bin/conda"
    return "\n".join([
        "set -e;",
        "echo '[1/4] Checking existing conda...';",
        "if command -v conda >/dev/null 2>&1; then conda --version; exit 0; fi;",
        f"if [ -x {shlex.quote(conda_bin)} ]; then {shlex.quote(conda_bin)} --version; exit 0; fi;",
        "if [ -x /opt/conda/bin/conda ]; then /opt/conda/bin/conda --version; exit 0; fi;",
        "if [ -x /opt/miniconda/bin/conda ]; then /opt/miniconda/bin/conda --version; exit 0; fi;",
        "echo '[2/4] Downloading Miniconda installer...';",
        f"if command -v wget >/dev/null 2>&1; then wget --show-progress --progress=dot:giga -O {installer} {url}; elif command -v curl >/dev/null 2>&1; then curl -L --progress-bar -o {installer} {url}; else echo 'Neither wget nor curl is available; install one of them first.' >&2; exit 127; fi;",
        f"echo '[3/4] Installing Miniconda to {prefix}...';",
        f"mkdir -p {shlex.quote(str(Path(prefix).parent))};",
        f"bash {installer} -b -p {shlex.quote(prefix)};",
        f"rm -f {installer};",
        "echo '[4/4] Verifying conda...';",
        f"{shlex.quote(conda_bin)} --version",
    ])



def _train_chat_user_requests_workspace_shell(user_message: str) -> bool:
    """Return True for cwd/listing questions that must be answered by the worker shell."""
    text = str(user_message or "").strip().lower()
    if not text:
        return False
    compact = re.sub(r"\s+", "", text)
    explicit_shell_terms = (
        "pwd", "cwd", "current directory", "current folder", "working directory",
        "where am i", "where are you", "which directory", "which folder",
    )
    chinese_cwd_terms = (
        "哪个文件夹", "哪個文件夾", "在哪个目录", "在哪個目錄", "当前目录", "目前目录",
        "工作目录", "当前文件夹", "目前文件夹", "现在目录", "现在在哪", "在哪儿",
    )
    chinese_listing_terms = (
        "里面有什么", "裡面有什麼", "有哪些文件", "有什么文件", "列一下文件", "文件列表",
        "目录里有什么", "文件夹里有什么",
    )
    if any(term in text for term in explicit_shell_terms):
        return True
    if re.search(r"(^|\s)(ls|dir)(\s|$)", text):
        return True
    if any(term in compact for term in chinese_cwd_terms + chinese_listing_terms):
        return True
    return False


def _build_train_chat_workspace_shell_command(user_message: str) -> str:
    """Build a safe cwd/listing command for worker workspace questions."""
    text = str(user_message or "").strip().lower()
    if any(marker in text for marker in ("里面", "裡面", "文件", "ls", "list", "dir")):
        return "pwd && ls -la"
    return "pwd"


def _train_chat_user_requests_analysis_experience(user_message: str) -> bool:
    text = str(user_message or "").strip().lower()
    if not text:
        return False
    compact = re.sub(r"\s+", "", text)
    markers = (
        "分析经验", "分析教训", "记录经验", "经验记录", "分析记录", "复盘", "避坑", "踩坑",
        "analysis experience", "analysis lesson", "analysis lessons", "record experience", "pitfall", "post-analysis",
    )
    return any(marker in compact or marker in text for marker in markers)


def _coerce_train_chat_analysis_experience(parsed: dict, user_message: str) -> dict:
    current_action = _normalize_train_chat_action((parsed or {}).get("action"))
    if current_action not in {"none", "annotate", "use_skill"}:
        return parsed
    if not _train_chat_user_requests_analysis_experience(user_message):
        return parsed
    coerced = dict(parsed or {})
    coerced["action"] = "use_skill"
    coerced["skill_id"] = "analysis-experience"
    coerced["skill_input"] = str(coerced.get("skill_input") or coerced.get("note") or user_message or "").strip()
    coerced["reply"] = "I will record this analysis experience in .analysis_exp.md." if _message_looks_chinese(user_message) else "I'll record this analysis experience to .analysis_exp.md."
    return coerced


def _coerce_train_chat_workspace_shell(parsed: dict, user_message: str) -> dict:
    current_action = _normalize_train_chat_action((parsed or {}).get("action"))
    if current_action not in {"none", "shell"}:
        return parsed
    if not _train_chat_user_requests_workspace_shell(user_message):
        return parsed
    coerced = dict(parsed or {})
    coerced["action"] = "shell"
    coerced["shell_cmd"] = _build_train_chat_workspace_shell_command(user_message)
    coerced["packages"] = []
    coerced["method"] = "shell"
    coerced["reply"] = "Checking the current Specialist workspace." if _message_looks_chinese(user_message) else "Checking the current worker workspace."
    return coerced


def _train_chat_message_is_mutating(text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or "").casefold())
    markers = (
        "安装", "下载", "配置", "修复", "创建", "删除", "更新", "升级", "重装", "写入", "保存",
        "install", "download", "configure", "fix", "create", "delete", "remove", "update", "upgrade", "write", "save",
    )
    return any(marker in compact for marker in markers)


def _train_chat_fast_route_intent(user_message: str) -> dict | None:
    """Return a safe readonly structured intent for obvious Package Manager requests.

    This is a fast first layer, not a replacement for the LLM planner. It only
    handles unambiguous readonly environment/package queries.
    """
    raw = str(user_message or "").strip()
    if not raw:
        return None
    text = raw.casefold()
    compact = re.sub(r"\s+", "", text)
    if _train_chat_message_is_mutating(raw):
        return None

    def base_plan(goal: str, steps: list[dict[str, Any]], *, continue_on_error: bool = True) -> dict[str, Any]:
        return {"version": 1, "goal": goal, "safety_profile": "readonly", "continue_on_error": continue_on_error, "steps": steps}

    # Conda environment listing/count: "conda 有几个环境", "conda env list", "是不是只有 base".
    asks_conda_envs = "conda" in compact and (
        "envlist" in compact
        or "envs" in compact
        or "环境列表" in compact
        or "有哪些环境" in compact
        or "几个环境" in compact
        or "多少环境" in compact
        or "只有base" in compact
        or "就一个base" in compact
    )
    if asks_conda_envs:
        return {
            "action": "shell",
            "method": "shell",
            "shell_cmd": "conda env list",
            "packages": [],
            "reply": "Checking conda environments." if _message_looks_chinese(raw) else "Checking conda environments.",
            "plan": base_plan("List current conda environments", [{"tool": "runtime.resolve", "name": "conda"}]),
            "_fast_route": "conda_env_list",
        }

    # Runtime existence checks: R/Rscript/conda/pip/python 等是否在当前 worker 里。
    runtime_names: list[str] = []
    runtime_patterns = (
        ("Rscript", ("rscript",)),
        ("R", (" r ", "有没有r", "有r吗", "r在不在", "进入r", "进r", "r里面", "r里")),
        ("conda", ("conda",)),
        ("pip", ("pip",)),
        ("python", ("python", "python3")),
    )
    if any(marker in compact for marker in ("有没有", "在不在", "是否有", "可用", "存在", "resolved", "available")):
        padded = f" {text} "
        for name, markers in runtime_patterns:
            if any(marker in compact or marker in padded for marker in markers):
                runtime_names.append(name)
        if runtime_names and not any(pkg in compact for pkg in ("seurat", "scanpy", "numpy", "pandas", "anndata")):
            seen: list[str] = []
            for name in runtime_names:
                if name not in seen:
                    seen.append(name)
            return {
                "action": "check",
                "method": "check",
                "packages": seen,
                "reply": "Checking runtime tools." if _message_looks_chinese(raw) else "Checking runtime tools.",
                "plan": base_plan("Check runtime tool availability", [{"tool": "runtime.resolve", "name": name} for name in seen]),
                "_fast_route": "runtime_resolve",
            }

    # Package list shortcuts.
    if ("pip" in compact and ("list" in compact or "列表" in compact or "有哪些包" in compact)):
        return {
            "action": "list",
            "method": "pip",
            "packages": [],
            "reply": "Listing pip packages." if _message_looks_chinese(raw) else "Listing pip packages.",
            "plan": base_plan("List current pip packages", [{"tool": "package.list", "manager": "pip", "limit": 120}]),
            "_fast_route": "pip_list",
        }
    if ("conda" in compact and ("list" in compact or "列表" in compact or "有哪些包" in compact or "包" in compact)) and "环境" not in compact:
        return {
            "action": "list",
            "method": "conda",
            "packages": [],
            "reply": "Listing conda packages." if _message_looks_chinese(raw) else "Listing conda packages.",
            "plan": base_plan("List current conda packages", [{"tool": "runtime.resolve", "name": "conda"}, {"tool": "package.list", "manager": "conda", "limit": 120}]),
            "_fast_route": "conda_list",
        }

    # Common package availability checks. Keep this generic enough: detect common "has/is installed" phrasing + package token.
    package_candidates = {
        "seurat": {"display": "Seurat", "conda": "r-seurat", "r": "Seurat"},
        "scanpy": {"display": "scanpy", "pip": "scanpy"},
        "anndata": {"display": "anndata", "pip": "anndata"},
        "numpy": {"display": "numpy", "pip": "numpy"},
        "pandas": {"display": "pandas", "pip": "pandas"},
    }
    asks_package_check = any(marker in compact for marker in ("有没有", "在不在", "是否有", "安装了吗", "装了吗", "可用", "installed", "available", "is", "has"))
    for token, meta in package_candidates.items():
        if token not in compact or not asks_package_check:
            continue
        steps: list[dict[str, Any]] = []
        packages: list[str] = []
        if "conda" in compact:
            conda_pkg = str(meta.get("conda") or meta.get("pip") or token)
            packages.append(conda_pkg)
            steps.extend([{"tool": "runtime.resolve", "name": "conda"}, {"tool": "package.check", "manager": "conda", "env": "base", "package": conda_pkg}])
        if token == "seurat" and ("r" in compact or "r里" in compact or "r里面" in compact or "进入r" in compact or not steps):
            packages.append("Seurat")
            steps.extend([
                {"tool": "runtime.resolve", "name": "R"},
                {"tool": "runtime.resolve", "name": "Rscript"},
                {"tool": "r.eval", "env": "base" if "conda" in compact else "", "readonly": True, "code": "cat(R.version.string, '\\n'); cat('Seurat namespace:', requireNamespace('Seurat', quietly=TRUE), '\\n')"},
            ])
        if not steps:
            pip_pkg = str(meta.get("pip") or token)
            packages.append(pip_pkg)
            steps.append({"tool": "package.check", "manager": "pip", "package": pip_pkg})
        return {
            "action": "check",
            "method": "check",
            "packages": list(dict.fromkeys(packages)),
            "reply": f"Checking whether {meta['display']} is available." if _message_looks_chinese(raw) else f"Checking whether {meta['display']} is available.",
            "plan": base_plan(f"Check whether {meta['display']} is available", steps),
            "_fast_route": f"package_check:{token}",
        }

    return None


def _coerce_train_chat_intent(parsed: Any, user_message: str) -> dict:
    """Validate the LLM intent payload without pretending fallback understood it."""
    if isinstance(parsed, dict):
        coerced = _coerce_train_chat_download_info_followup(parsed, user_message)
        coerced = _coerce_train_chat_analysis_experience(coerced, user_message)
        return _coerce_train_chat_workspace_shell(coerced, user_message)
    log_warning("[TrainChat] LLM intent was not an object:", type(parsed).__name__)
    raise RuntimeError("Worker LLM returned an invalid intent payload; no fallback response was used.")


def _train_chat_check_runtime_tool(container, tool_name: str, *, worker_id: int = 0) -> str | None:
    tool = str(tool_name or "").strip()
    if not tool or tool.casefold() not in RUNTIME_TOOL_CHECK_NAMES:
        return None
    canonical = {"r": "R", "rscript": "Rscript"}.get(tool.casefold(), tool.casefold())
    info = WorkerRuntime.resolve_tool(worker_id, canonical, container=container)
    if info.get("available") and info.get("path"):
        version = str(info.get("version") or "").strip()
        path = str(info.get("path") or "").strip()
        return f"runtime tool: {path}{(' · ' + version) if version else ''}"
    return None


def _build_r_namespace_check_command(package_name: str) -> str:
    r_package = R_PACKAGE_NAME_ALIASES.get(str(package_name or "").casefold(), str(package_name or "").strip())
    safe_expr = shlex.quote(
        f"if (requireNamespace({_r_string_literal(r_package)}, quietly=TRUE)) "
        f"{{ cat('ok ', as.character(packageVersion({_r_string_literal(r_package)})), '\\n', sep='') }} else quit(status=1)"
    )
    return (
        f"if command -v Rscript >/dev/null 2>&1; then Rscript -e {safe_expr}; "
        f"elif test -x {CANONICAL_CONDA_PREFIX}/bin/Rscript; then {CANONICAL_CONDA_PREFIX}/bin/Rscript -e {safe_expr}; "
        "elif test -x /opt/conda/bin/Rscript; then /opt/conda/bin/Rscript -e " + safe_expr + "; "
        "elif test -x /workspace/miniforge3/bin/Rscript; then /workspace/miniforge3/bin/Rscript -e " + safe_expr + "; "
        "elif test -x /workspace/miniconda3/bin/Rscript; then /workspace/miniconda3/bin/Rscript -e " + safe_expr + "; "
        "else exit 3; fi"
    )


def _train_chat_check_package(container, package_spec: str, *, worker_id: int = 0) -> str | None:
    """Return how a package/tool was found in a worker container, or None."""
    pkg_base = _python_package_lookup_name(package_spec)
    if not pkg_base:
        return None

    runtime_found = _train_chat_check_runtime_tool(container, pkg_base, worker_id=worker_id)
    if runtime_found:
        return runtime_found

    conda_names = _normalize_conda_package_names([pkg_base])
    if pkg_base.casefold() not in {name.casefold() for name in conda_names}:
        conda_names.append(pkg_base)
    for conda_name in conda_names:
        ec = WorkerRuntime.exec(
            worker_id,
            _build_conda_list_check_command(conda_name),
            container=container,
            workdir=_train_chat_workdir(worker_id=worker_id),
        )["exit_code"]
        if ec == 0:
            return f"conda package: {conda_name}"

    r_name = R_PACKAGE_NAME_ALIASES.get(pkg_base.casefold())
    if r_name:
        r_result = WorkerRuntime.exec(worker_id, _build_r_namespace_check_command(r_name), container=container, workdir=_train_chat_workdir(worker_id=worker_id))
        if r_result["exit_code"] == 0:
            version = str(r_result.get("output") or "").strip().replace("ok", "").strip()
            return f"R namespace: {r_name}{(' ' + version) if version else ''}"

    pip_result = WorkerRuntime.exec(worker_id, _build_pip_show_command(pkg_base), container=container, workdir=_train_chat_workdir(worker_id=worker_id))
    ec, out = pip_result["exit_code"], pip_result["output"]
    if ec == 0 and "Name:" in out:
        return "pip"

    import_result = WorkerRuntime.exec(worker_id, _build_python_import_check_command(pkg_base), container=container, workdir=_train_chat_workdir(worker_id=worker_id))
    ec, out = import_result["exit_code"], import_result["output"]
    if ec == 0 and "ok" in out:
        return "python import"
    return None


def _train_chat_check_packages(container, packages: list[str], *, worker_id: int = 0) -> str:
    """Return newline-delimited Train Chat check results for normalized packages."""
    results: list[str] = []
    for pkg in packages:
        found_via = _train_chat_check_package(container, pkg, worker_id=worker_id)
        if found_via:
            results.append(f"{pkg}: installed ({found_via})")
        else:
            results.append(f"{pkg}: not found")
    return "\n".join(results)


def _start_train_chat_worker_container(worker_id: int, worker: Any, work_dir: str):
    """Start the worker container used by Train Chat container-backed actions."""
    return WorkerRuntime.start_container(worker_id, worker=worker, host_work_dir=work_dir)


def _train_chat_save_annotation(parsed: dict, worker_id: int, work_dir: str) -> tuple[bool, str]:
    """Persist an explicit Train Chat analysis-experience note without creating legacy cards."""
    note = str(parsed.get("note") or "").strip()
    if not note:
        return False, "No note content to save."
    try:
        path = append_analysis_experience_entry(
            worker_id=worker_id,
            title="Analysis experience",
            content=note,
            source="train_chat_annotate",
        )
        return True, f"[Analysis experience saved]\nAnalysis experience log: {path}\n{note}"
    except Exception as e:
        return False, f"Failed to save analysis experience: {e}"


def _normalize_train_chat_skill_id(value: Any) -> str:
    """Normalize a Train Chat skill id without allowing path-like values."""
    raw = str(value or "").strip().lower()
    clean = re.sub(r"[^a-z0-9_.-]+", "-", raw).strip(".-_")
    return clean[:96]


def _find_train_chat_active_skill(worker_id: int, skill_id: str) -> dict[str, Any] | None:
    target = _normalize_train_chat_skill_id(skill_id)
    if not target:
        return None
    for record in list_worker_local_skills(int(worker_id or 0)):
        record_id = _normalize_train_chat_skill_id(record.get("id"))
        display = _normalize_train_chat_skill_id(record.get("display_name"))
        if target in {record_id, display} and bool(record.get("enabled", True)) and bool(record.get("visible_to_worker", True)):
            return record
    return None


def _normalize_self_improvement_event_type(value: Any, *, skill_input: str = "") -> str:
    event_type = str(value or "").strip().lower()
    aliases = {
        "correction": "correction",
        "correct": "correction",
        "纠错": "correction",
        "更正": "correction",
        "error": "error",
        "failure": "error",
        "失败": "error",
        "报错": "error",
        "feature": "feature_request",
        "feature_request": "feature_request",
        "能力缺失": "feature_request",
        "best_practice": "best_practice",
        "lesson": "best_practice",
        "经验": "best_practice",
        "memory": "memory",
        "记忆": "memory",
    }
    if event_type in aliases:
        return aliases[event_type]
    text = str(skill_input or "").lower()
    if any(marker in text for marker in ("错", "不对", "纠正", "更正", "wrong", "actually")):
        return "correction"
    if any(marker in text for marker in ("失败", "报错", "error", "failed", "failure", "exception")):
        return "error"
    if any(marker in text for marker in ("不会", "不能", "缺", "missing", "feature", "capability")):
        return "feature_request"
    if any(marker in text for marker in ("记住", "记一下", "remember", "memory")):
        return "memory"
    return "general"


def _self_improvement_log_file_for_event(event_type: str) -> str:
    if event_type == "error":
        return "ERRORS.md"
    if event_type == "feature_request":
        return "FEATURE_REQUESTS.md"
    return "LEARNINGS.md"


def _self_improvement_entry_id(event_type: str) -> str:
    prefix = {"error": "ERR", "feature_request": "FEAT"}.get(event_type, "LRN")
    return f"{prefix}-{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:3].upper()}"


def _self_improvement_learning_entry(*, event_type: str, title: str, skill_input: str, skill_id: str) -> str:
    entry_id = _self_improvement_entry_id(event_type)
    logged = datetime.now().isoformat(timespec="seconds")
    priority = "high" if event_type in {"correction", "error"} else "medium"
    area = "workercenter"
    if event_type == "feature_request":
        return "\n".join([
            f"## [{entry_id}] worker_skill_feature_request",
            "",
            f"**Logged**: {logged}",
            f"**Priority**: {priority}",
            "**Status**: pending",
            f"**Area**: {area}",
            "",
            "### Requested Capability",
            skill_input,
            "",
            "### User Context",
            f"Recorded by worker-local skill `{skill_id}` from Package Manager Train Chat.",
            "",
            "### Suggested Implementation",
            "Use this request when improving the worker or Package Manager behavior.",
            "",
            "### Metadata",
            "- Frequency: first_time",
            f"- Related Features: {skill_id}",
            "",
            "---",
            "",
        ])
    if event_type == "error":
        return "\n".join([
            f"## [{entry_id}] worker_skill_error",
            "",
            f"**Logged**: {logged}",
            f"**Priority**: {priority}",
            "**Status**: pending",
            f"**Area**: {area}",
            "",
            "### Summary",
            title,
            "",
            "### Error",
            "```text",
            skill_input,
            "```",
            "",
            "### Context",
            f"Recorded by worker-local skill `{skill_id}` from Package Manager Train Chat.",
            "",
            "### Suggested Fix",
            "Review this failure before handling similar worker requests.",
            "",
            "### Metadata",
            "- Reproducible: unknown",
            f"- Related Skill: {skill_id}",
            "",
            "---",
            "",
        ])
    return "\n".join([
        f"## [{entry_id}] {event_type}",
        "",
        f"**Logged**: {logged}",
        f"**Priority**: {priority}",
        "**Status**: pending",
        f"**Area**: {area}",
        "",
        "### Summary",
        title,
        "",
        "### Details",
        skill_input,
        "",
        "### Suggested Action",
        "Use this learning when handling similar future Package Manager or WorkerCenter requests.",
        "",
        "### Metadata",
        "- Source: worker_train_chat",
        f"- Related Skill: {skill_id}",
        f"- Tags: self-improvement,{event_type}",
        "",
        "---",
        "",
    ])


def _append_worker_self_improvement_learning(*, worker_id: int, event_type: str, title: str, skill_input: str, skill_id: str) -> str:
    """Append a self-improvement entry to the worker workspace .learnings directory."""
    from backend.services.biolab.worker import worker_registry_service as registry_service

    worker_dir = Path(registry_service.PROJECT_ROOT) / "instance" / "biolab_registry" / "workers" / str(max(0, int(worker_id or 0)))
    learnings_dir = worker_dir / ".learnings"
    learnings_dir.mkdir(parents=True, exist_ok=True)
    target = learnings_dir / _self_improvement_log_file_for_event(event_type)
    if not target.exists():
        target.write_text(f"# {target.stem.replace('_', ' ').title()}\n\n", encoding="utf-8")
    entry = _self_improvement_learning_entry(event_type=event_type, title=title, skill_input=skill_input, skill_id=skill_id)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    return str(target)


def _train_chat_use_self_improvement_skill(
    *,
    parsed: dict,
    worker_id: int,
    worker_type: str,
    work_dir: str,
    user_message: str,
    skill_record: dict[str, Any],
) -> tuple[bool, str]:
    """Execute the worker-local self-improvement skill for Train Chat.

    OpenClaw's self-improvement skill writes structured learning logs under
    ``.learnings/``. For a saved worker, also keep an experience card so
    downstream Worker Chat/Package Manager context can see the learning.
    """
    skill_input = str(parsed.get("skill_input") or parsed.get("note") or user_message or "").strip()
    if not skill_input:
        return False, "No skill_input content to record."
    event_type = _normalize_self_improvement_event_type(parsed.get("skill_event_type"), skill_input=skill_input)
    skill_id = str(skill_record.get("id") or "self-improvement").strip() or "self-improvement"
    title_map = {
        "correction": "Self-improvement correction",
        "error": "Self-improvement error learning",
        "feature_request": "Self-improvement feature request",
        "best_practice": "Self-improvement best practice",
        "memory": "Self-improvement memory note",
        "general": "Self-improvement learning",
    }
    title = title_map.get(event_type, "Self-improvement learning")
    body = "\n".join([
        f"**Skill**: {skill_id}",
        f"**Event type**: {event_type}",
        "**Source**: Package Manager Train Chat",
        "",
        "### User / learning input",
        skill_input,
        "",
        "### Suggested follow-up",
        "Use this learning when handling similar future Package Manager or WorkerCenter requests.",
    ]).strip()
    try:
        learning_path = _append_worker_self_improvement_learning(
            worker_id=worker_id,
            event_type=event_type,
            title=title,
            skill_input=skill_input,
            skill_id=skill_id,
        )
        return True, f"[Skill used: {skill_id}]\nEvent type: {event_type}\nLearning log: {learning_path}\n{skill_input}"
    except Exception as exc:
        return False, f"Failed to execute skill {skill_id}: {exc}"


def _train_chat_skill_ref_from_parsed(parsed: dict, *, user_message: str = "") -> str:
    """Return the ClawHub/AgentSkill reference selected by Train Chat."""
    for key in ("skill_ref", "clawhub_ref", "install_command", "url", "link", "slug", "skill_slug", "prompt"):
        value = str(parsed.get(key) or "").strip()
        if value:
            return value
    return str(user_message or "").strip()


def _train_chat_install_skill(parsed: dict, worker_id: int, *, user_message: str = "") -> tuple[bool, str]:
    """Install/import a worker-local ClawHub AgentSkill without starting the worker container."""
    skill_ref = _train_chat_skill_ref_from_parsed(parsed, user_message=user_message)
    if not skill_ref:
        return False, "No skill_ref specified."
    parsed["skill_ref"] = skill_ref
    result = import_clawhub_skill_for_worker(
        worker_id=worker_id,
        slug=skill_ref,
        version=str(parsed.get("version") or "").strip() or None,
        tag=str(parsed.get("tag") or "latest").strip() or "latest",
        base_url=str(parsed.get("base_url") or "").strip() or None,
        skill_name=str(parsed.get("skill_name") or parsed.get("display_name") or "").strip() or None,
    )
    if not isinstance(result, dict) or not result.get("ok"):
        return False, str((result or {}).get("msg") or "Failed to install worker skill.")
    skill = _serialize_worker_local_skill(result)
    skill_id = str(skill.get("id") or result.get("id") or "").strip()
    display_name = str(skill.get("display_name") or result.get("display_name") or skill_id).strip()
    source_slug = str(skill.get("source_slug") or result.get("slug") or skill_ref).strip()
    if skill_id:
        parsed["skill_id"] = skill_id
    return True, "\n".join([
        "[Worker skill installed]",
        f"skill_id={skill_id}" if skill_id else "skill_id=unknown",
        f"name={display_name}" if display_name else "name=unknown",
        f"source={source_slug}" if source_slug else "source=unknown",
    ])


def _train_chat_use_analysis_experience_skill(
    *,
    parsed: dict,
    worker_id: int,
    user_message: str,
    skill_record: dict[str, Any],
) -> tuple[bool, str]:
    skill_input = str(parsed.get("skill_input") or parsed.get("note") or user_message or "").strip()
    if not skill_input:
        return False, "No skill_input content to record."
    title = str(parsed.get("title") or parsed.get("experience_title") or "Analysis experience").strip() or "Analysis experience"
    skill_id = str(skill_record.get("id") or "analysis-experience").strip() or "analysis-experience"
    try:
        path = append_analysis_experience_entry(
            worker_id=worker_id,
            title=title,
            content=skill_input,
            source=f"skill:{skill_id}",
        )
        return True, f"[Skill used: {skill_id}]\nAnalysis experience log: {path}\n{skill_input}"
    except Exception as exc:
        return False, f"Failed to execute skill {skill_id}: {exc}"


def _train_chat_use_skill(parsed: dict, worker_id: int, work_dir: str, *, user_message: str = "") -> tuple[bool, str]:
    """Execute an active worker-local skill selected by the Package Manager LLM."""
    requested_skill_id = str(parsed.get("skill_id") or "").strip()
    if not requested_skill_id:
        return False, "No skill_id specified."
    skill_record = _find_train_chat_active_skill(worker_id, requested_skill_id)
    if not skill_record:
        return False, f"Active worker-local skill not found: {requested_skill_id}"
    worker = get_worker_record(worker_id)
    worker_type = str(worker.worker_type or "") if worker else ""
    skill_id = str(skill_record.get("id") or requested_skill_id).strip()
    normalized_id = _normalize_train_chat_skill_id(skill_id)
    if normalized_id == "analysis-experience":
        return _train_chat_use_analysis_experience_skill(
            parsed=parsed,
            worker_id=worker_id,
            user_message=user_message,
            skill_record=skill_record,
        )
    if normalized_id == "self-improvement":
        return _train_chat_use_self_improvement_skill(
            parsed=parsed,
            worker_id=worker_id,
            worker_type=worker_type,
            work_dir=work_dir,
            user_message=user_message,
            skill_record=skill_record,
        )

    skill_input = str(parsed.get("skill_input") or parsed.get("note") or user_message or "").strip()
    if not skill_input:
        return False, "No skill_input content to record."
    # Generic reference skills are prompt/context skills. Do not create legacy
    # experience cards as an implicit side effect; tool-specific built-ins own
    # their own persistence (for example analysis-experience -> .analysis_exp.md).
    return True, f"[Skill used: {skill_id}]\n{skill_input}"


def _train_chat_start_package_job(container, *, worker_id: int, packages: list[str], method: str, cmd: str, work_dir: str) -> str:
    """Start a background Train Chat package-management job and return its marker."""
    job_id = _new_train_chat_job_id(worker_id)
    _TRAIN_JOBS[job_id] = _train_chat_job_record(
        status="running", output="", success=None,
        packages=packages, method=method, action="install",
        worker_id=worker_id, pidfile=_train_chat_job_pidfile(job_id),
    )
    _TRAIN_JOBS[job_id]["command"] = cmd
    _TRAIN_JOBS[job_id]["started_at"] = datetime.now().isoformat(timespec="seconds")
    _TRAIN_JOBS[job_id]["runtime_state_snapshot"] = WorkerRuntime.load_state(worker_id, container=container, allow_stale=True) or {}
    t = _threading.Thread(
        target=_train_run_install_job,
        args=(job_id, container, cmd, worker_id, packages, method, work_dir),
        daemon=True,
    )
    t.start()
    return f"__JOB__{job_id}"


def _train_shell_token_starts_command(tokens: list[str], idx: int) -> bool:
    if idx <= 0:
        return True
    previous = str(tokens[idx - 1] or "").strip().lower()
    return previous in _TRAIN_SHELL_COMMAND_SEPARATORS or previous in {"then", "elif", "else", "do"}


def _train_shell_command_args(tokens: list[str], start_idx: int) -> list[str]:
    args: list[str] = []
    for token in tokens[start_idx + 1:]:
        lowered = str(token or "").strip().lower()
        if lowered in _TRAIN_SHELL_COMMAND_SEPARATORS or lowered in {"then", "elif", "else", "fi", "done"}:
            break
        args.append(str(token or ""))
    return args


def _train_shell_downloader_should_background(executable: str, args: list[str]) -> bool:
    lowered_args = [str(arg or "").strip().lower() for arg in args]
    if any(arg in {"--version", "-v", "--help", "-h"} for arg in lowered_args):
        return False
    if executable == "curl" and any(arg in {"-i", "--head", "-head"} for arg in lowered_args):
        return False
    return any(re.match(r"^(https?|ftp)://", arg) for arg in lowered_args)


def _train_chat_shell_should_background(shell_cmd: str) -> bool:
    """Return whether a shell command is likely to exceed the HTTP request window.

    LLM-written install commands are often wrapped in `if/then/elif` or chained
    with `&&`, so inspect command starts inside conditionals too. Downloader
    probes such as `command -v wget` and `wget --version` stay synchronous;
    actual URL downloads stream in the background.
    """
    try:
        tokens = _split_train_shell_tokens(shell_cmd)
    except Exception:
        return False
    long_running_tools = {"apt", "apt-get", "dpkg"}
    package_managers = {"conda", "mamba", "micromamba", "pip", "pip3", "uv", "rscript"}
    install_subcommands = {"install", "create", "update", "upgrade", "add"}
    lowered_tokens = [str(item or "").strip().lower() for item in tokens]
    for idx, token in enumerate(lowered_tokens):
        executable = os.path.basename(token)
        starts_command = _train_shell_token_starts_command(lowered_tokens, idx)
        if not starts_command:
            continue
        args = _train_shell_command_args(lowered_tokens, idx)
        if executable in long_running_tools:
            return True
        if executable in {"wget", "curl"} and _train_shell_downloader_should_background(executable, args):
            return True
        if executable in package_managers:
            remaining = set(arg.lower() for arg in args)
            if executable in {"pip", "pip3", "uv"} and "install" in remaining:
                return True
            if executable in {"conda", "mamba", "micromamba"} and remaining.intersection(install_subcommands):
                return True
            if executable == "rscript" and any("install" in item or "biocmanager" in item for item in remaining):
                return True
        if executable in {"bash", "sh"} and args:
            script_arg = args[0].lower()
            if script_arg.endswith((".sh", ".bash", ".run")):
                return True
    return False


def _train_chat_start_shell_job(container, *, worker_id: int, cmd: str, user_message: str = "", history: list[dict] | None = None) -> str:
    """Start a background Train Chat shell job and return its marker."""
    job_id = _new_train_chat_job_id(worker_id)
    _TRAIN_JOBS[job_id] = _train_chat_job_record(
        status="running", output="", success=None,
        packages=[], method="shell", action="shell",
        worker_id=worker_id, pidfile=_train_chat_job_pidfile(job_id),
    )
    _TRAIN_JOBS[job_id]["command"] = cmd
    _TRAIN_JOBS[job_id]["started_at"] = datetime.now().isoformat(timespec="seconds")
    _TRAIN_JOBS[job_id]["runtime_state_snapshot"] = WorkerRuntime.load_state(worker_id, container=container, allow_stale=True) or {}
    t = _threading.Thread(
        target=_train_run_shell_job,
        args=(job_id, container, cmd, worker_id, user_message, history or []),
        daemon=True,
    )
    t.start()
    return f"__JOB__{job_id}"


def _build_train_chat_package_mutation_command(action: str, method: str, packages: list[str]) -> str:
    """Return the install/uninstall command for a Train Chat package action."""
    if action == "install":
        return _build_install_command(method, packages)
    if method == "conda":
        return _build_conda_uninstall_command(packages)
    return _build_pip_uninstall_command(packages)


def _train_chat_exec_r_list(container, worker) -> tuple[bool, str]:
    """Run the Train Chat R package listing action with environment diagnostics."""
    worker_id = int(getattr(worker, "id", 0) or 0)
    result = WorkerRuntime.exec(worker_id, _build_r_package_list_command(), container=container, worker=worker, workdir=_train_chat_workdir(worker=worker))
    exit_code, output = result["exit_code"], result["output"]
    if exit_code != 0 and TRAIN_CHAT_R_MISSING_SENTINEL in str(output or ""):
        extra = []
        if not _probe_conda_manager_for_worker(container, worker=worker):
            extra.append(TRAIN_CHAT_CONDA_MISSING_SENTINEL)
        fallback_hint = _train_chat_image_fallback_hint(container).strip()
        if fallback_hint:
            extra.append(fallback_hint)
        snapshot_hint = _train_chat_no_snapshot_hint(worker).strip()
        if snapshot_hint:
            extra.append(snapshot_hint)
        if extra:
            output = f"{str(output or '').rstrip()}\n" + "\n".join(extra) + "\n"
    return exit_code == 0, output


def _train_chat_exec_list(container, worker, method: str) -> tuple[bool, str]:
    """Run the Train Chat package-list action for pip or conda."""
    if method == "conda":
        worker_id = int(getattr(worker, "id", 0) or 0)
        exit_code = 4
        output = TRAIN_CHAT_CONDA_MISSING_SENTINEL + "\n"
        conda_info = WorkerRuntime.resolve_tool(worker_id, "conda", container=container, worker=worker) if worker_id > 0 else {}
        if conda_info.get("available") and conda_info.get("path"):
            result = WorkerRuntime.exec(worker_id, _build_conda_list_command(), container=container, worker=worker, workdir=_train_chat_workdir(worker=worker))
            exit_code, output = result["exit_code"], result["output"]
        if exit_code != 0 and TRAIN_CHAT_CONDA_MISSING_SENTINEL in str(output or ""):
            fallback_hint = _train_chat_image_fallback_hint(container)
            snapshot_hint = _train_chat_no_snapshot_hint(worker)
            hints = f"{fallback_hint}{snapshot_hint}"
            if hints:
                output = f"{str(output or '').rstrip()}\n{hints}"
        return exit_code == 0, output
    worker_id = int(getattr(worker, "id", 0) or 0)
    result = WorkerRuntime.exec(worker_id, _build_pip_list_command(), container=container, worker=worker, workdir=_train_chat_workdir(worker=worker))
    return result["exit_code"] == 0, result["output"]


def _train_chat_exec_shell(container, shell_cmd: str, worker_id: int, *, user_message: str = "", history: list[dict] | None = None) -> tuple[bool, str]:
    """Run a Train Chat shell command after safety validation."""
    shell_cmd = str(shell_cmd or "").strip()
    if _is_train_shell_command_blocked(shell_cmd):
        return False, f"Blocked unsafe command: {shell_cmd}"
    if _train_chat_shell_should_background(shell_cmd):
        return True, _train_chat_start_shell_job(container, worker_id=worker_id, cmd=shell_cmd, user_message=user_message, history=history or [])
    result = WorkerRuntime.exec(worker_id, shell_cmd, container=container, workdir=_train_chat_workdir(worker_id=worker_id), refresh_after_success=True)
    return result["exit_code"] == 0, result["output"]


def _train_chat_should_conclude(action: str, output: str) -> bool:
    """Return whether Train Chat should ask the LLM to summarize an executed action."""
    if action in TRAIN_CHAT_CONTAINER_ACTIONS:
        return True
    return action in TRAIN_CHAT_NON_CONTAINER_OUTPUT_ACTIONS and bool(str(output or "").strip())


def _train_chat_progress(worker_id: int, step: str) -> None:
    try:
        room = f"__train_chat_{int(worker_id or 0)}__"
    except Exception:
        room = "__train_chat__"
    timestamp = time.strftime("%H:%M:%S")
    _push_worker_log(
        room,
        "__train_chat__",
        "worker",
        "stdout",
        f"[{timestamp}] {step}\n",
        extra_data={"worker_id": int(worker_id or 0)},
    )


def _train_chat_started_job_payload(llm_client, llm_model: str, user_message: str, history: list[dict], parsed: dict, output: str) -> dict[str, Any]:
    """Return the API payload for a newly-dispatched Train Chat background job."""
    action = _normalize_train_chat_action(parsed.get("action") or "install")
    packages = _normalize_train_chat_packages(parsed.get("packages"))
    method = "shell" if action == "shell" else _normalize_train_chat_method(parsed.get("method"))
    llm_reply = str(parsed.get("reply") or "").strip()
    job_id = _extract_train_chat_job_id(output)
    reply = llm_reply or _train_chat_conclude(
        llm_client,
        llm_model,
        user_message,
        action,
        _train_chat_job_status_diagnostic(job_id or "unknown", "started"),
        True,
        history,
    )
    payload = {
        "code": 200,
        "reply": reply,
        "action": action,
        "output": output,
        "success": True,
        "packages": packages,
        "method": method,
        "job_id": job_id,
        "job_status": "running",
    }
    job = _TRAIN_JOBS.get(job_id) if job_id else None
    if isinstance(job, dict):
        runtime_snapshot = job.get("runtime_state_snapshot")
        if isinstance(runtime_snapshot, dict):
            payload["runtime_state_snapshot"] = runtime_snapshot
        command = str(job.get("command") or "").strip()
        if command:
            payload["runtime_command"] = command
    return payload


def _train_chat_finished_job_payload(llm_client, llm_model: str, user_message: str, history: list[dict], job: dict, job_id: str = "") -> dict[str, Any]:
    """Return the API payload for a completed Train Chat package job."""
    job_output = str(job.get("output") or "")
    job_success = bool(job.get("success"))
    action = _normalize_train_chat_action(job.get("action") or "install")
    reply = _train_chat_conclude(llm_client, llm_model, user_message, action, job_output, job_success, history)
    return _train_chat_job_payload(job, job_id=job_id, reply=reply)


def _train_chat_pending_job_payload(llm_client, llm_model: str, user_message: str, history: list[dict], pending_job_id: str) -> dict[str, Any]:
    """Return the API payload for a still-running Train Chat package job."""
    job = _TRAIN_JOBS.get(pending_job_id) or {}
    action = _normalize_train_chat_action(job.get("action") or "install")
    diagnostic = _train_chat_job_status_diagnostic(pending_job_id, "still running")
    reply = _train_chat_conclude(llm_client, llm_model, user_message, action, diagnostic, True, history)
    return _train_chat_job_payload(
        job,
        job_id=pending_job_id,
        reply=reply,
        output=f"__JOB__{pending_job_id}",
        success=True,
    )


def _train_chat_job_payload(job: dict, *, job_id: str, reply: str, output: str | None = None, success: bool | None = None) -> dict[str, Any]:
    """Return a stable API payload for a Train Chat background job."""
    action = _normalize_train_chat_action(job.get("action") or "install")
    job_success = bool(job.get("success")) if success is None else bool(success)
    payload = {
        "code": 200,
        "reply": reply,
        "action": action,
        "output": _train_chat_display_output(action, str(job.get("output") or "")) if output is None else output,
        "success": job_success,
        "packages": job.get("packages") or [],
        "method": job.get("method") or "pip",
        "job_id": job_id,
        "job_status": str(job.get("status") or ""),
    }
    runtime_snapshot = job.get("runtime_state_snapshot")
    if isinstance(runtime_snapshot, dict):
        payload["runtime_state_snapshot"] = runtime_snapshot
    command = str(job.get("command") or "").strip()
    if command:
        payload["runtime_command"] = command
    return payload


def _train_chat_deterministic_job_reply(job: dict, job_id: str) -> str:
    """Deterministic job-status reply for status endpoints; do not call LLM."""
    status = str(job.get("status") or "unknown")
    success = job.get("success")
    if status == "running":
        return f"The background job is still running (job_id={job_id})."
    if status == "done" or success is True:
        return f"The background job completed (job_id={job_id})."
    if status == "cancelled":
        return f"The background job stopped (job_id={job_id})."
    return f"The background job failed or encountered an error (job_id={job_id})."


def _train_chat_status_job_payload(job: dict, job_id: str) -> dict[str, Any]:
    """Return job status without depending on a fresh LLM call."""
    status = str(job.get("status") or "")
    output = f"__JOB__{job_id}" if status == "running" else None
    return _train_chat_job_payload(
        job,
        job_id=job_id,
        reply=_train_chat_deterministic_job_reply(job, job_id),
        output=output,
        success=True if status == "running" else None,
    )


def _train_chat_response_method(action: str, parsed: dict) -> str:
    if action == "shell":
        return "shell"
    if action == "check":
        return "check"
    if action in {"use_skill", "install_skill"}:
        return "skill"
    return _normalize_train_chat_method(parsed.get("method"))


@dataclass
class TrainPlanToolSpec:
    name: str
    description: str
    required: tuple[str, ...] = ()
    readonly: bool = True
    mutating: bool = False


@dataclass
class TrainPlanStepResult:
    index: int
    tool: str
    status: str
    ok: bool
    output: str = ""
    command: str = ""
    error: str = ""
    skipped_reason: str = ""
    duration_seconds: float = 0.0


@dataclass
class TrainPlanExecutionResult:
    ok: bool
    status: str
    goal: str = ""
    version: int = 1
    safety_profile: str = "readonly"
    validation_errors: list[str] = field(default_factory=list)
    validation_warnings: list[str] = field(default_factory=list)
    step_results: list[TrainPlanStepResult] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0

    def output_text(self) -> str:
        lines: list[str] = []
        if self.goal:
            lines.append(f"Plan goal: {self.goal}")
        if self.validation_errors:
            lines.append("Validation errors:")
            lines.extend(f"- {item}" for item in self.validation_errors)
        if self.validation_warnings:
            lines.append("Validation warnings:")
            lines.extend(f"- {item}" for item in self.validation_warnings)
        for result in self.step_results:
            prefix = f"[{result.index}] {result.tool}: {result.status}"
            if result.duration_seconds:
                prefix += f" ({_train_chat_format_seconds(result.duration_seconds)})"
            lines.append(prefix)
            if result.skipped_reason:
                lines.append(f"  skipped: {result.skipped_reason}")
            if result.error:
                lines.append(f"  error: {result.error}")
            if result.output:
                lines.append(result.output)
        return "\n".join(lines).strip()

    def trace_text(self) -> str:
        lines = ["Structured Plan Trace"]
        lines.append(f"version={self.version}; safety_profile={self.safety_profile}; status={self.status}; duration={_train_chat_format_seconds(self.duration_seconds)}")
        if self.goal:
            lines.append(f"goal={self.goal}")
        if self.validation_errors:
            lines.append("validation_errors:")
            lines.extend(f"- {item}" for item in self.validation_errors)
        if self.validation_warnings:
            lines.append("validation_warnings:")
            lines.extend(f"- {item}" for item in self.validation_warnings)
        if self.step_results:
            lines.append("steps:")
            for result in self.step_results:
                lines.append(f"- #{result.index} {result.tool}: status={result.status}, ok={result.ok}, duration={_train_chat_format_seconds(result.duration_seconds)}")
                if result.command:
                    lines.append(f"  command={result.command}")
                if result.skipped_reason:
                    lines.append(f"  skipped={result.skipped_reason}")
                if result.error:
                    lines.append(f"  error={result.error}")
                if result.output:
                    preview = result.output if len(result.output) <= 500 else result.output[:500].rstrip() + "..."
                    lines.append("  output=" + preview.replace("\n", "\\n"))
        return "\n".join(lines)

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


TRAIN_PLAN_TOOL_REGISTRY: dict[str, TrainPlanToolSpec] = {
    "runtime.resolve": TrainPlanToolSpec("runtime.resolve", "Resolve a runtime tool path/version", required=("name",), readonly=True),
    "package.check": TrainPlanToolSpec("package.check", "Check package availability via conda/pip/R/auto", required=("package",), readonly=True),
    "package.list": TrainPlanToolSpec("package.list", "List packages from conda or pip", required=("manager",), readonly=True),
    "r.eval": TrainPlanToolSpec("r.eval", "Run read-only R inspection code", required=("code",), readonly=True),
}


def _train_chat_plan(parsed: dict) -> dict[str, Any]:
    plan = parsed.get("plan") if isinstance(parsed, dict) else None
    return plan if isinstance(plan, dict) else {}


def _train_chat_plan_steps(parsed: dict) -> list[dict[str, Any]]:
    plan = _train_chat_plan(parsed)
    steps = plan.get("steps")
    if not isinstance(steps, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in steps[:12]:
        if isinstance(item, dict):
            tool = str(item.get("tool") or "").strip().lower()
            if tool:
                copied = dict(item)
                copied["tool"] = tool
                normalized.append(copied)
    return normalized


def _train_chat_plan_version(parsed: dict) -> int:
    try:
        return int(_train_chat_plan(parsed).get("version") or 1)
    except Exception:
        return 1


def _train_chat_plan_goal(parsed: dict) -> str:
    return str(_train_chat_plan(parsed).get("goal") or "").strip()


def _train_chat_plan_safety_profile(parsed: dict) -> str:
    profile = str(_train_chat_plan(parsed).get("safety_profile") or "readonly").strip().lower()
    return profile if profile in {"readonly", "mutating"} else "readonly"


def _train_chat_plan_continue_on_error(parsed: dict) -> bool:
    value = _train_chat_plan(parsed).get("continue_on_error")
    return bool(value) if isinstance(value, bool) else False


def _train_chat_validate_plan_step(step: dict[str, Any], index: int, *, safety_profile: str = "readonly") -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    tool = str(step.get("tool") or "").strip().lower()
    spec = TRAIN_PLAN_TOOL_REGISTRY.get(tool)
    if not spec:
        return [f"step {index}: unsupported tool {tool or '<missing>'}"], warnings
    for field_name in spec.required:
        if str(step.get(field_name) or "").strip() == "":
            errors.append(f"step {index}: {tool} missing required field `{field_name}`")
    if safety_profile == "readonly" and spec.mutating:
        errors.append(f"step {index}: mutating tool `{tool}` is not allowed under readonly safety profile")
    if tool == "package.check":
        manager = str(step.get("manager") or "auto").strip().lower()
        if manager not in {"auto", "conda", "pip", "r", "cran", "bioconductor", "bioc"}:
            errors.append(f"step {index}: package.check manager `{manager}` is not supported")
    if tool == "package.list":
        manager = str(step.get("manager") or "").strip().lower()
        if manager not in {"conda", "pip"}:
            errors.append(f"step {index}: package.list manager must be conda or pip")
    if tool == "runtime.resolve":
        name = str(step.get("name") or "").strip().casefold()
        if name and name not in {"conda", "mamba", "micromamba", "python", "python3", "pip", "r", "rscript", "R".casefold(), "Rscript".casefold(), "wget", "curl", "git"}:
            warnings.append(f"step {index}: runtime.resolve `{name}` is unusual but will be attempted")
    if tool == "r.eval":
        readonly = bool(step.get("readonly", True))
        code = str(step.get("code") or "")
        if not readonly:
            errors.append(f"step {index}: r.eval requires readonly=true")
        if not _train_chat_r_code_is_readonly(code):
            errors.append(f"step {index}: r.eval code failed read-only validation")
    return errors, warnings


def _train_chat_validate_plan(parsed: dict) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    version = _train_chat_plan_version(parsed)
    if version != 1:
        errors.append(f"unsupported plan.version={version}; expected 1")
    raw_steps = _train_chat_plan(parsed).get("steps")
    if isinstance(raw_steps, list) and len(raw_steps) > 12:
        warnings.append("plan has more than 12 steps; only first 12 are considered")
    steps = _train_chat_plan_steps(parsed)
    safety_profile = _train_chat_plan_safety_profile(parsed)
    for idx, step in enumerate(steps, start=1):
        step_errors, step_warnings = _train_chat_validate_plan_step(step, idx, safety_profile=safety_profile)
        errors.extend(step_errors)
        warnings.extend(step_warnings)
    return errors, warnings


def _train_chat_plan_summary(parsed: dict) -> str:
    plan = _train_chat_plan(parsed)
    goal = str(plan.get("goal") or "").strip()
    steps = _train_chat_plan_steps(parsed)
    if not goal and not steps:
        return ""
    lines = ["Structured Plan"]
    if goal:
        lines.append(f"Goal: {goal}")
    if steps:
        lines.append("Steps:")
        for idx, step in enumerate(steps, start=1):
            tool = str(step.get("tool") or "").strip()
            details = []
            for key in ("name", "manager", "env", "package", "limit"):
                value = step.get(key)
                if value not in (None, ""):
                    details.append(f"{key}={value}")
            if step.get("readonly") is not None:
                details.append(f"readonly={bool(step.get('readonly'))}")
            lines.append(f"{idx}. {tool}" + (f" ({', '.join(details)})" if details else ""))
    return "\n".join(lines)


def _train_chat_r_code_is_readonly(code: str) -> bool:
    text = str(code or "")
    if not text.strip():
        return False
    lowered = text.lower()
    compact = lowered.replace(" ", "")
    blocked = (
        "install.packages", "biocmanager::install", "remotes::install", "devtools::install",
        "download.file", "system(", "system2(", "shell(", "pipe(", "socketconnection",
        "file.remove", "file.rename", "file.copy", "file.create", "unlink(", "dir.create",
        "write(", "write.", "writelines", "cat(file", "file=", "save(", "save.image",
        "sink(", "setwd(", "png(", "pdf(", "jpeg(", "jpg(", "tiff(", "bmp(", "svg(",
        "dev.copy", "dev.print", "dev.off", "gzfile(", "bzfile(", "xzfile(", "url(",
    )
    return not any(marker.replace(" ", "") in compact for marker in blocked)


def _r_eval_shell_command(code: str, *, env: str = "") -> str:
    safe_code = shlex.quote(str(code or ""))
    safe_env = re.sub(r"[^A-Za-z0-9_.-]+", "", str(env or "").strip())
    if safe_env:
        return f"export PATH={CANONICAL_CONDA_PREFIX}/bin:/opt/conda/bin:/usr/local/bin:/usr/bin:$PATH; conda run -n {shlex.quote(safe_env)} Rscript -e {safe_code}"
    return (
        f"if command -v Rscript >/dev/null 2>&1; then Rscript -e {safe_code}; "
        f"elif test -x {CANONICAL_CONDA_PREFIX}/bin/Rscript; then {CANONICAL_CONDA_PREFIX}/bin/Rscript -e {safe_code}; "
        f"elif test -x /opt/conda/bin/Rscript; then /opt/conda/bin/Rscript -e {safe_code}; "
        "else echo '__TRAIN_CHAT_R_RUNTIME_MISSING__'; exit 3; fi"
    )


def _train_chat_semantic_step_status(tool: str, ok: bool, output: str, error: str = "") -> str:
    if not ok:
        return "error" if error else "failed"
    text = str(output or "").casefold()
    tool_key = str(tool or "").strip().lower()
    if "blocked" in text:
        return "blocked"
    if "skipped" in text:
        return "skipped"
    if "not resolved" in text or "runtime_missing" in text:
        return "not_resolved"
    if "not found" in text or "no packages match" in text:
        return "not_found"
    if tool_key == "runtime.resolve" and " not resolved" not in text:
        return "resolved"
    if tool_key == "package.check" and "installed" in text:
        return "found"
    return "completed"


def _train_chat_previous_runtime_not_resolved(step_results: list[TrainPlanStepResult], *names: str) -> bool:
    wanted = {str(name or "").casefold() for name in names if str(name or "").strip()}
    if not wanted:
        return False
    for result in step_results:
        if str(result.tool or "").strip().lower() != "runtime.resolve":
            continue
        text = f"{result.output}\n{result.error}\n{result.skipped_reason}".casefold()
        if any(f"runtime.resolve {name}" in text and "not resolved" in text for name in wanted):
            return True
    return False


def _train_chat_should_skip_plan_step(step: dict[str, Any], step_results: list[TrainPlanStepResult]) -> str:
    tool = str(step.get("tool") or "").strip().lower()
    if tool == "r.eval" and _train_chat_previous_runtime_not_resolved(step_results, "r", "rscript"):
        return "R/Rscript was already not resolved by previous runtime.resolve step"
    if tool in {"package.check", "package.list", "r.eval"}:
        manager = str(step.get("manager") or "").strip().lower()
        env = str(step.get("env") or "").strip()
        needs_conda = manager == "conda" or (tool == "r.eval" and bool(env))
        if needs_conda and _train_chat_previous_runtime_not_resolved(step_results, "conda"):
            return "conda was already not resolved by previous runtime.resolve step"
    return ""


def _train_chat_execute_plan_step(step: dict[str, Any], *, container: Any, worker_id: int, worker: Any, work_dir: str) -> tuple[bool, str, str]:
    tool = str(step.get("tool") or "").strip().lower()
    if tool == "runtime.resolve":
        name = str(step.get("name") or "").strip()
        if not name:
            return False, "runtime.resolve missing name", ""
        info = WorkerRuntime.resolve_tool(worker_id, name, container=container, worker=worker)
        if info.get("available"):
            path = str(info.get("path") or "").strip()
            version = str(info.get("version") or "").strip()
            return True, f"runtime.resolve {name}: {path}" + (f" · {version}" if version else ""), ""
        return True, f"runtime.resolve {name}: not resolved", ""

    if tool == "package.check":
        package = str(step.get("package") or step.get("name") or "").strip()
        manager = str(step.get("manager") or "auto").strip().lower()
        env = str(step.get("env") or "").strip()
        if not package:
            return False, "package.check missing package", ""
        if manager == "conda":
            conda_info = WorkerRuntime.resolve_tool(worker_id, "conda", container=container, worker=worker)
            if not conda_info.get("available"):
                return True, f"package.check conda {package}: skipped; conda not resolved", ""
            target = CONDA_PACKAGE_NAME_ALIASES.get(package.casefold(), package)
            if env:
                cmd = f"export PATH={CANONICAL_CONDA_PREFIX}/bin:/opt/conda/bin:/usr/local/bin:/usr/bin:$PATH; conda list -n {shlex.quote(env)} {shlex.quote(target)}"
            else:
                cmd = _build_conda_list_check_command(target)
            result = WorkerRuntime.exec(worker_id, cmd, container=container, workdir=_train_chat_workdir(worker=worker))
            return True, f"package.check conda {package}: " + ("installed" if result["exit_code"] == 0 else "not found") + (f"\n{result['output'].strip()}" if str(result.get("output") or "").strip() else ""), cmd
        if manager == "pip":
            cmd = _build_pip_show_command(package)
            result = WorkerRuntime.exec(worker_id, cmd, container=container, workdir=_train_chat_workdir(worker=worker))
            return True, f"package.check pip {package}: " + ("installed" if result["exit_code"] == 0 else "not found"), cmd
        if manager in {"r", "cran", "bioconductor", "bioc"}:
            r_name = R_PACKAGE_NAME_ALIASES.get(package.casefold(), package)
            cmd = _build_r_namespace_check_command(r_name)
            result = WorkerRuntime.exec(worker_id, cmd, container=container, workdir=_train_chat_workdir(worker=worker))
            output = str(result.get("output") or "").strip()
            if result["exit_code"] == 0:
                version = output.replace("ok", "").strip()
                return True, f"package.check R {r_name}: installed" + (f" {version}" if version else ""), cmd
            if result["exit_code"] == 3:
                return True, f"package.check R {r_name}: skipped; R/Rscript not resolved", cmd
            return True, f"package.check R {r_name}: not found", cmd
        found = _train_chat_check_package(container, package, worker_id=worker_id)
        return True, f"package.check auto {package}: " + (f"installed ({found})" if found else "not found"), ""

    if tool == "package.list":
        manager = str(step.get("manager") or "conda").strip().lower()
        limit = max(1, min(int(step.get("limit") or 120), 500))
        env = str(step.get("env") or "").strip()
        if manager == "conda":
            conda_info = WorkerRuntime.resolve_tool(worker_id, "conda", container=container, worker=worker)
            if not conda_info.get("available"):
                return True, "package.list conda: skipped; conda not resolved", ""
            if env:
                cmd = f"export PATH={CANONICAL_CONDA_PREFIX}/bin:/opt/conda/bin:/usr/local/bin:/usr/bin:$PATH; conda list -n {shlex.quote(env)} | head -{limit}"
            else:
                cmd = f"{_build_conda_list_command()} | head -{limit}"
        else:
            cmd = f"{_build_pip_list_command()} | head -{limit}"
        result = WorkerRuntime.exec(worker_id, cmd, container=container, workdir=_train_chat_workdir(worker=worker))
        return result["exit_code"] == 0, f"package.list {manager}:\n{str(result.get('output') or '').strip()}", cmd

    if tool == "r.eval":
        code = str(step.get("code") or "").strip()
        readonly = bool(step.get("readonly", True))
        if not readonly or not _train_chat_r_code_is_readonly(code):
            return False, "r.eval blocked: only read-only R inspection code is allowed", ""
        env = str(step.get("env") or "").strip()
        if env:
            conda_info = WorkerRuntime.resolve_tool(worker_id, "conda", container=container, worker=worker)
            if not conda_info.get("available"):
                return True, "r.eval skipped: conda not resolved for requested env", ""
        cmd = _r_eval_shell_command(code, env=env)
        result = WorkerRuntime.exec(worker_id, cmd, container=container, workdir=_train_chat_workdir(worker=worker))
        output = str(result.get("output") or "").strip()
        if result["exit_code"] == 3 or TRAIN_CHAT_R_MISSING_SENTINEL in output or "Rscript: command not found" in output or "executable file not found" in output:
            return True, "r.eval skipped: R/Rscript not resolved in current runtime", cmd
        return result["exit_code"] == 0, f"r.eval output:\n{output}" if output else "r.eval produced no output", cmd

    return False, f"unsupported plan tool: {tool}", ""


def _train_chat_structured_shell_cmd(parsed: dict) -> str:
    if str(parsed.get("action") or "").strip().lower() != "shell":
        return ""
    return str(parsed.get("shell_cmd") or "").strip()


def _train_chat_should_append_shell_step(parsed: dict, commands: list[str]) -> bool:
    shell_cmd = _train_chat_structured_shell_cmd(parsed)
    if not shell_cmd:
        return False
    normalized_shell = shell_cmd.strip()
    return not any(str(cmd or "").strip() == normalized_shell for cmd in commands)


def _train_chat_execute_shell_cmd_step(container: Any, shell_cmd: str, worker_id: int, worker: Any) -> tuple[bool, str, str]:
    shell_cmd = str(shell_cmd or "").strip()
    if not shell_cmd:
        return False, "shell command missing", ""
    if _is_train_shell_command_blocked(shell_cmd):
        return False, f"Blocked unsafe command: {shell_cmd}", shell_cmd
    if _train_chat_shell_should_background(shell_cmd):
        return False, "Structured shell step refused to start a background job; run it as a normal shell action instead.", shell_cmd
    result = WorkerRuntime.exec(worker_id, shell_cmd, container=container, workdir=_train_chat_workdir(worker=worker), refresh_after_success=True)
    output = str(result.get("output") or "").strip()
    return result["exit_code"] == 0, f"shell output:\n{output}" if output else "shell command produced no output", shell_cmd


def _train_chat_exec_structured_plan_result(parsed: dict, worker_id: int, work_dir: str) -> TrainPlanExecutionResult:
    started_at = time.perf_counter()
    steps = _train_chat_plan_steps(parsed)
    version = _train_chat_plan_version(parsed)
    safety_profile = _train_chat_plan_safety_profile(parsed)
    goal = _train_chat_plan_goal(parsed)
    validation_errors, validation_warnings = _train_chat_validate_plan(parsed)
    if not steps:
        return TrainPlanExecutionResult(
            ok=False,
            status="no_steps",
            goal=goal,
            version=version,
            safety_profile=safety_profile,
            validation_errors=["plan.steps is empty"],
            validation_warnings=validation_warnings,
            duration_seconds=time.perf_counter() - started_at,
        )
    if validation_errors:
        return TrainPlanExecutionResult(
            ok=False,
            status="validation_failed",
            goal=goal,
            version=version,
            safety_profile=safety_profile,
            validation_errors=validation_errors,
            validation_warnings=validation_warnings,
            duration_seconds=time.perf_counter() - started_at,
        )
    worker = get_worker_record(worker_id)
    if not worker:
        return TrainPlanExecutionResult(
            ok=False,
            status="worker_missing",
            goal=goal,
            version=version,
            safety_profile=safety_profile,
            validation_warnings=validation_warnings,
            validation_errors=[f"Worker {worker_id} not found."],
            duration_seconds=time.perf_counter() - started_at,
        )
    container = _start_train_chat_worker_container(worker_id, worker, work_dir)
    if not container:
        detail = ""
        try:
            detail = ContainerManager.last_worker_start_error()
        except Exception:
            detail = ""
        message = "Failed to start worker container." + (f" {detail}" if detail else "")
        return TrainPlanExecutionResult(
            ok=False,
            status="container_start_failed",
            goal=goal,
            version=version,
            safety_profile=safety_profile,
            validation_warnings=validation_warnings,
            validation_errors=[message],
            duration_seconds=time.perf_counter() - started_at,
        )
    try:
        WorkerRuntime.inspect(worker_id, container=container, worker=worker, host_work_dir=work_dir)
    except Exception as runtime_err:
        log_warning("[TrainChat] Runtime inspect failed before structured plan:", runtime_err)
        validation_warnings.append(f"runtime inspect failed: {runtime_err}")
    continue_on_error = _train_chat_plan_continue_on_error(parsed)
    step_results: list[TrainPlanStepResult] = []
    commands: list[str] = []
    ok = True
    aborted = False
    for idx, step in enumerate(steps, start=1):
        step_tool = str(step.get("tool") or "").strip().lower()
        if aborted:
            step_results.append(TrainPlanStepResult(index=idx, tool=step_tool, status="skipped", ok=True, skipped_reason="previous step failed and continue_on_error=false"))
            continue
        skip_reason = _train_chat_should_skip_plan_step(step, step_results)
        if skip_reason:
            step_results.append(TrainPlanStepResult(index=idx, tool=step_tool, status="skipped", ok=True, skipped_reason=skip_reason))
            continue
        step_started_at = time.perf_counter()
        try:
            step_ok, step_output, step_cmd = _train_chat_execute_plan_step(step, container=container, worker_id=worker_id, worker=worker, work_dir=work_dir)
            error = "" if step_ok else (step_output or "step failed")
            status = _train_chat_semantic_step_status(step_tool, bool(step_ok), str(step_output or ""), error)
        except Exception as exc:
            step_ok = False
            step_output = ""
            step_cmd = ""
            status = "error"
            error = str(exc)
        duration = time.perf_counter() - step_started_at
        ok = ok and bool(step_ok)
        if step_cmd:
            commands.append(step_cmd)
        step_results.append(TrainPlanStepResult(
            index=idx,
            tool=step_tool,
            status=status,
            ok=bool(step_ok),
            output=str(step_output or ""),
            command=str(step_cmd or ""),
            error=error,
            duration_seconds=duration,
        ))
        if not step_ok and not continue_on_error:
            aborted = True
    if not aborted and _train_chat_should_append_shell_step(parsed, commands):
        idx = len(step_results) + 1
        shell_cmd = _train_chat_structured_shell_cmd(parsed)
        step_started_at = time.perf_counter()
        try:
            step_ok, step_output, step_cmd = _train_chat_execute_shell_cmd_step(container, shell_cmd, worker_id, worker)
            error = "" if step_ok else (step_output or "shell step failed")
            status = "completed" if step_ok else "failed"
        except Exception as exc:
            step_ok = False
            step_output = ""
            step_cmd = shell_cmd
            status = "error"
            error = str(exc)
        duration = time.perf_counter() - step_started_at
        ok = ok and bool(step_ok)
        if step_cmd:
            commands.append(step_cmd)
        step_results.append(TrainPlanStepResult(
            index=idx,
            tool="shell.exec",
            status=status,
            ok=bool(step_ok),
            output=str(step_output or ""),
            command=str(step_cmd or ""),
            error=error,
            duration_seconds=duration,
        ))
        if not step_ok and not continue_on_error:
            aborted = True
    status = "completed" if ok else ("failed" if not aborted else "failed_aborted")
    result = TrainPlanExecutionResult(
        ok=ok,
        status=status,
        goal=goal,
        version=version,
        safety_profile=safety_profile,
        validation_warnings=validation_warnings,
        step_results=step_results,
        commands=commands,
        duration_seconds=time.perf_counter() - started_at,
    )
    parsed["_executed_plan"] = _train_chat_plan_summary(parsed)
    parsed["_plan_trace_text"] = result.trace_text()
    parsed["_plan_trace"] = result.to_payload()
    if commands:
        parsed["_runtime_command"] = "\n".join(commands)
    return result


def _train_chat_exec_structured_plan(parsed: dict, worker_id: int, work_dir: str) -> tuple[bool, str, str]:
    result = _train_chat_exec_structured_plan_result(parsed, worker_id, work_dir)
    return result.ok, result.output_text(), "\n".join(result.commands)


def _train_chat_format_seconds(value: float | None) -> str:
    try:
        seconds = float(value or 0.0)
    except Exception:
        seconds = 0.0
    return f"{seconds:.1f}s"


def _train_chat_tool_available(snapshot: dict | None, name: str) -> bool:
    if not isinstance(snapshot, dict):
        return False
    tools = snapshot.get("tools")
    if not isinstance(tools, dict):
        return False
    info = tools.get(name)
    return isinstance(info, dict) and bool(info.get("available"))


def _train_chat_runtime_tool_line(snapshot: dict | None, name: str) -> str:
    if not isinstance(snapshot, dict):
        return f"- {name}: runtime snapshot unavailable"
    tools = snapshot.get("tools") if isinstance(snapshot.get("tools"), dict) else {}
    info = tools.get(name) if isinstance(tools, dict) else None
    if not isinstance(info, dict) or not info.get("available"):
        return f"- {name}: not resolved"
    path = str(info.get("path") or "").strip() or "unknown path"
    version = str(info.get("version") or "").strip()
    return f"- {name}: {path}" + (f" · {version}" if version else "")


def _train_chat_diagnostic_trace(
    *,
    parsed: dict,
    action: str,
    output: str,
    success: bool,
    worker_id: int = 0,
    timings: dict[str, float] | None = None,
    runtime_snapshot: dict | None = None,
) -> str:
    lines: list[str] = ["Diagnostic Trace"]
    timings = timings or {}
    if timings:
        parts = []
        for key, label in (("intent", "intent"), ("exec", "command"), ("summary", "summary"), ("total", "total")):
            if key in timings:
                parts.append(f"{label}={_train_chat_format_seconds(timings.get(key))}")
        if parts:
            lines.append("Timing: " + ", ".join(parts))
    packages = _normalize_train_chat_packages(parsed.get("packages"))
    method = _train_chat_response_method(action, parsed)
    lines.append(f"Interpreted: action={action}" + (f", method={method}" if method else "") + (f", packages={', '.join(packages)}" if packages else ""))
    plan_summary = str(parsed.get("_executed_plan") or _train_chat_plan_summary(parsed)).strip()
    if plan_summary:
        lines.append(plan_summary)
    if action in TRAIN_CHAT_CONTAINER_ACTIONS:
        if runtime_snapshot is None and int(worker_id or 0) > 0:
            runtime_snapshot = WorkerRuntime.load_state(int(worker_id or 0), allow_stale=True)
        lines.append("Runtime basis:")
        for tool in ("conda", "R", "Rscript", "python", "pip"):
            lines.append(_train_chat_runtime_tool_line(runtime_snapshot, tool))
    checks: list[str] = []
    skipped: list[str] = []
    if action == "check":
        checks.append("package registry/tool checks for requested package names")
        if any(str(pkg).casefold() in {"seurat", "r-seurat"} or "seurat" in str(pkg).casefold() for pkg in packages):
            checks.append("conda/package-manager lookup for Seurat-like package names")
            if _train_chat_tool_available(runtime_snapshot, "Rscript") or _train_chat_tool_available(runtime_snapshot, "R"):
                checks.append("R namespace availability can be checked because R/Rscript is resolved")
            else:
                skipped.append("R library namespace check skipped because R/Rscript was not resolved in the current runtime snapshot")
    elif action == "list":
        checks.append(f"list packages via {method}")
    elif action == "shell":
        shell_cmd = str(parsed.get("_runtime_command") or parsed.get("shell_cmd") or "").strip()
        if shell_cmd:
            checks.append(f"runtime command(s): {shell_cmd}")
    if _train_chat_plan_steps(parsed):
        checks.append("structured tool-aware plan executed by backend")
    if checks:
        lines.append("Checked:")
        lines.extend(f"- {item}" for item in checks)
    if skipped:
        lines.append("Skipped:")
        lines.extend(f"- {item}" for item in skipped)
    display_output = _train_chat_display_output(action, output).strip()
    if action in TRAIN_CHAT_CONTAINER_ACTIONS:
        lines.append("Observation: " + ("command output was empty" if not display_output else f"command output length={len(display_output)} chars"))
    lines.append(f"Conclusion status: {'success' if success else 'failed'}")
    return "\n".join(lines)


def _train_chat_action_payload(reply: str, action: str, output: str, success: bool, parsed: dict, *, worker_id: int = 0, timings: dict[str, float] | None = None) -> dict[str, Any]:
    """Return the default Train Chat action response payload."""
    payload = {
        "code": 200,
        "reply": reply,
        "action": action,
        "output": _train_chat_display_output(action, output),
        "success": success,
        "packages": _train_chat_response_packages(parsed),
        "method": _train_chat_response_method(action, parsed),
    }
    if int(worker_id or 0) > 0 and action in TRAIN_CHAT_CONTAINER_ACTIONS:
        snapshot = WorkerRuntime.load_state(int(worker_id or 0), allow_stale=True)
        if isinstance(snapshot, dict):
            payload["runtime_state_snapshot"] = snapshot
        runtime_command = str(parsed.get("_runtime_command") or parsed.get("shell_cmd") or "").strip()
        if runtime_command:
            payload["runtime_command"] = runtime_command
    payload["diagnostic_trace"] = _train_chat_diagnostic_trace(
        parsed=parsed,
        action=action,
        output=output,
        success=success,
        worker_id=worker_id,
        timings=timings,
        runtime_snapshot=payload.get("runtime_state_snapshot") if isinstance(payload.get("runtime_state_snapshot"), dict) else None,
    )
    payload["timings"] = timings or {}
    if isinstance(parsed.get("_plan_trace"), dict):
        payload["plan_trace"] = parsed.get("_plan_trace")
    plan_trace_text = str(parsed.get("_plan_trace_text") or "").strip()
    if plan_trace_text:
        payload["plan_trace_text"] = plan_trace_text
    if action == "use_skill":
        payload["skill_id"] = str(parsed.get("skill_id") or "").strip()
    if action == "install_skill":
        payload["skill_ref"] = str(parsed.get("skill_ref") or parsed.get("slug") or parsed.get("prompt") or "").strip()
        payload["skill_id"] = str(parsed.get("skill_id") or "").strip()
    return payload


def _train_chat_stop_job(worker_id: int, job_id: str) -> bool:
    job = _TRAIN_JOBS.get(job_id)
    if not job or str(job.get("status") or "") != "running":
        return False
    if int(job.get("worker_id") or worker_id or 0) not in (0, int(worker_id or 0)):
        return False
    pidfile = str(job.get("pidfile") or _train_chat_job_pidfile(job_id))
    killed = False
    try:
        client = ContainerManager._get_client()
        if client is not None:
            container = client.containers.get(ContainerManager.get_container_name(worker_id))
            kill_cmd = (
                f"pidfile={shlex.quote(pidfile)}; "
                "if [ -s \"$pidfile\" ]; then "
                "pid=$(cat \"$pidfile\" 2>/dev/null || true); "
                "if [ -n \"$pid\" ]; then "
                "kill -TERM -$pid 2>/dev/null || kill -TERM $pid 2>/dev/null || true; "
                "sleep 0.5; "
                "kill -KILL -$pid 2>/dev/null || kill -KILL $pid 2>/dev/null || true; "
                "fi; rm -f \"$pidfile\"; fi"
            )
            container.exec_run(cmd=["bash", "-lc", kill_cmd])
            killed = True
    except Exception as e:
        log_warning("[TrainChat] stop job failed:", e)
    _TRAIN_JOBS[job_id] = _train_chat_job_record(
        status="cancelled",
        output=f"{TRAIN_CHAT_CANCELLED_SENTINEL}\nStopped by user.",
        success=False,
        packages=job.get("packages") or [],
        method=str(job.get("method") or "shell"),
        action=str(job.get("action") or "shell"),
        worker_id=worker_id,
        pidfile=pidfile,
    )
    _push_worker_log(
        _train_chat_room(worker_id),
        "__train_chat__",
        "worker",
        "error",
        "Stopped the current task",
        extra_data=_train_chat_extra_log(worker_id, job_id=job_id),
    )
    return True or killed


def _train_chat_running_job_ids_for_worker(worker_id: int) -> list[str]:
    return [
        job_id for job_id, job in _TRAIN_JOBS.items()
        if str(job.get("status") or "") == "running" and int(job.get("worker_id") or 0) == int(worker_id or 0)
    ]


def _train_chat_llm_unavailable_reply(error: Any, *, user_message: str = "") -> str:
    if _message_looks_chinese(user_message):
        return f"The Specialist model is unavailable. No canned fallback response was used. Error: {error}"
    return f"Worker LLM is unavailable, so I did not use a fallback response. Error: {error}"


def _train_chat_llm_unavailable_payload(error: Exception) -> dict[str, Any]:
    return {
        "code": 503,
        "msg": "worker_llm_unavailable",
        "reply": _train_chat_llm_unavailable_reply(error),
        "action": "none",
        "output": "",
        "success": False,
        "packages": [],
        "method": "pip",
    }


def _train_chat_strip_structured_output_prefix(text: str) -> str:
    value = str(text or "").strip()
    for prefix in ("shell output:\n", "package.list conda:\n", "package.list pip:\n", "r.eval output:\n"):
        if value.casefold().startswith(prefix.casefold()):
            return value[len(prefix):].strip()
    return value


def _train_chat_humanize_conda_env_list(text: str, *, chinese: bool) -> str:
    body = _train_chat_strip_structured_output_prefix(text)
    envs: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "conda environments" in line.lower():
            continue
        parts = line.split()
        if not parts:
            continue
        name = parts[0]
        if re.match(r"^[A-Za-z0-9_.-]+$", name):
            envs.append(name)
    seen: list[str] = []
    for env in envs:
        if env not in seen:
            seen.append(env)
    if not seen:
        return ""
    if chinese:
        if len(seen) == 1:
            return f"Conda has one environment: `{seen[0]}`."
        return f"Conda has {len(seen)} environments: " + ", ".join(f"`{env}`" for env in seen) + "."
    if len(seen) == 1:
        return f"Conda currently has 1 environment: `{seen[0]}`."
    return "Conda currently has " + str(len(seen)) + " environments: " + ", ".join(f"`{env}`" for env in seen) + "."


def _train_chat_humanize_structured_plan_result(user_message: str, action: str, step_rows: list[dict], output: str, *, chinese: bool) -> str:
    combined_outputs = [str(row.get("output") or "").strip() for row in step_rows if str(row.get("output") or "").strip()]
    lower_message = str(user_message or "").casefold()
    if "conda" in lower_message:
        for candidate in combined_outputs:
            lower_candidate = candidate.casefold()
            if candidate.startswith("shell output:") or "conda environments" in lower_candidate:
                human = _train_chat_humanize_conda_env_list(candidate, chinese=chinese)
                if human:
                    return human
    combined = "\n".join(combined_outputs).strip() or str(output or "").strip()
    return ""


def _train_chat_structured_plan_deterministic_reply(user_message: str, action: str, success: bool, parsed: dict, output: str = "") -> str:
    """Return a fast deterministic reply for structured plan results; do not call LLM."""
    trace = parsed.get("_plan_trace") if isinstance(parsed, dict) else None
    if not isinstance(trace, dict):
        return ""
    steps = trace.get("step_results")
    step_rows = [item for item in steps if isinstance(item, dict)] if isinstance(steps, list) else []
    chinese = _message_looks_chinese(user_message)
    goal = str(trace.get("goal") or "").strip()
    validation_errors = [str(item).strip() for item in (trace.get("validation_errors") or []) if str(item).strip()] if isinstance(trace.get("validation_errors"), list) else []
    if validation_errors:
        if chinese:
            return "The structured plan did not run: " + "; ".join(validation_errors[:3])
        return "Structured plan was not executed: " + "; ".join(validation_errors[:3])

    humanized = _train_chat_humanize_structured_plan_result(user_message, action, step_rows, output, chinese=chinese)
    if humanized:
        return humanized
    combined = "\n".join(str(row.get("output") or "") for row in step_rows).strip() or str(output or "").strip()
    lower = combined.casefold()
    skipped_r = "r/rscript not resolved" in lower or "rscript: not resolved" in lower
    not_found = "not found" in lower or "no packages match" in lower
    installed = "installed" in lower and "not installed" not in lower and "not found" not in lower
    blocked = "blocked" in lower

    requested = ", ".join(_normalize_train_chat_packages(parsed.get("packages")))
    if not requested:
        # Try to infer a useful package label from structured outputs without hardcoding execution.
        for candidate in ("Seurat", "r-seurat", "Rscript", "conda"):
            if candidate.casefold() in lower:
                requested = candidate
                break
    subject = requested or (goal if goal else "the requested item")

    if action == "check":
        if installed:
            return (f"`{subject}` appears to be available." if chinese else f"`{subject}` appears to be available.")
        if skipped_r and not_found:
            return (
                f"`{subject}` is not confirmed available: R/Rscript was not found, so the R library check was skipped, and no matching conda package was found."
                if chinese else
                f"I could not confirm `{subject}` is available: `R/Rscript` was not resolved, so the R-library check was skipped; the matching conda package was not found either."
            )
        if skipped_r:
            return (
                f"Cannot confirm `{subject}`: R/Rscript was not found, so the R library could not be checked."
                if chinese else
                f"I could not confirm `{subject}` because `R/Rscript` was not resolved, so the R-library check could not run."
            )
        if not_found:
            return (f"`{subject}` was not found in the current Specialist environment." if chinese else f"`{subject}` was not found in the current worker environment.")
        if blocked:
            return ("The structured plan was blocked by the safety policy. No changes were made." if chinese else "The structured plan was blocked by the safety policy and no changes were made.")
    if action in {"list", "shell"}:
        meaningful = []
        for row in step_rows:
            text = str(row.get("output") or "").strip()
            if text and not text.startswith("runtime.resolve "):
                meaningful.append(text)
        preview = "\n".join(meaningful).strip()
        if preview:
            if len(preview) > 1200:
                preview = preview[:1200].rstrip() + "…"
            return (f"Completed. Result:\n{preview}" if chinese else f"Completed. Result:\n{preview}")
        return ("Completed, but no displayable command output was produced." if chinese else "Completed, but no displayable command output was produced.")
    if success:
        return ("Structured plan completed." if chinese else "Structured plan completed.")
    return ("Structured plan failed; see details below." if chinese else "Structured plan failed; see details below.")


def _train_chat_shell_command_missing_requested_targets(user_message: str, parsed: dict) -> list[str]:
    """Return user-requested install targets absent from an executed shell command.

    This guards against overclaiming: a shell command can exit 0 while only doing
    part of a multi-target user request. The check is intentionally conservative
    and only applies to explicit install/configuration requests.
    """
    action = _normalize_train_chat_action(parsed.get("action"))
    if action != "shell":
        return []
    text = str(user_message or "").strip()
    lowered = text.casefold()
    install_markers = ("install", "安装", "装", "配置")
    if not any(marker in lowered for marker in install_markers):
        return []
    cmd = str(parsed.get("shell_cmd") or parsed.get("_runtime_command") or "").strip().casefold()
    if not cmd:
        return []
    # Candidate targets from explicit parsed packages plus package-looking tokens
    # in the user request. Keep this conservative to avoid false alarms.
    candidates: list[str] = []
    candidates.extend(_normalize_train_chat_packages(parsed.get("packages")))
    token_re = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,40}")
    stop = {
        "conda", "pip", "install", "then", "and", "or", "base", "r", "rscript", "python", "package",
        "packages", "cran", "bioc", "bioconductor", "forge", "channel",
    }
    for token in token_re.findall(text):
        clean = token.strip()
        if not clean:
            continue
        if clean.casefold() in stop:
            continue
        # Prefer tokens that look like package names: capitalized R packages,
        # r-/py-style names, or explicit lowercase package names of reasonable length.
        if clean[0].isupper() or "-" in clean or "_" in clean or len(clean) >= 4:
            candidates.append(clean)
    missing: list[str] = []
    seen: set[str] = set()
    for target in candidates:
        clean = str(target or "").strip()
        key = clean.casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        aliases = {key, key.replace("_", "-"), key.replace("-", "_")}
        if key == "seurat":
            aliases.update({"r-seurat", "seuratobject", "install.packages('seurat'", 'install.packages("seurat"', "biocmanager::install('seurat'", 'biocmanager::install("seurat"'})
        if key == "tibble":
            aliases.update({"r-tibble", "install.packages('tibble'", 'install.packages("tibble"'})
        if not any(alias and alias in cmd for alias in aliases):
            missing.append(clean)
    return missing


def _train_chat_shell_partial_install_reply(user_message: str, parsed: dict, output: str, success: bool) -> str:
    missing = _train_chat_shell_command_missing_requested_targets(user_message, parsed)
    if not missing or not success:
        return ""
    cmd = str(parsed.get("shell_cmd") or parsed.get("_runtime_command") or "").strip()
    chinese = _message_looks_chinese(user_message)
    missing_text = ", ".join(f"`{item}`" for item in missing)
    if chinese:
        return (
            "The command succeeded, but not all requested installations can be confirmed. "
            f"The command executed was `{cmd}`. "
            f"It did not include installation steps for {missing_text}, so those targets still need to be installed or checked separately."
        )
    return (
        "The command completed successfully, but I cannot claim every requested target was installed. "
        f"Actual command: `{cmd}`. It did not include an install step for {missing_text}."
    )


def _train_chat_action_reply(llm_client, llm_model: str, user_message: str, action: str, output: str, success: bool, history: list[dict], parsed: dict) -> str:
    """Return the Train Chat reply for an executed action."""
    structured_reply = _train_chat_structured_plan_deterministic_reply(user_message, action, success, parsed, output)
    if structured_reply:
        return structured_reply
    partial_shell_reply = _train_chat_shell_partial_install_reply(user_message, parsed, output, success)
    if partial_shell_reply:
        return partial_shell_reply
    if _train_chat_should_conclude(action, output):
        return _train_chat_conclude(llm_client, llm_model, user_message, action, output, success, history)
    return str(parsed.get("reply") or "")


def _train_chat_user_message_targets_tool_notes(user_message: str) -> bool:
    text = str(user_message or "").strip().lower()
    if not text:
        return False
    tool_markers = ("tool notes", "tool_notes", "tools", "tool", "工具", "环境笔记")
    write_markers = ("记住", "记一下", "记录", "写入", "保存", "note", "remember", "record")
    return any(marker in text for marker in tool_markers) and any(marker in text for marker in write_markers)


def _train_chat_tool_notes_from_user_message(worker_id: int, user_message: str) -> tuple[bool, str]:
    note = str(user_message or "").strip()
    if not note:
        return False, "No Tool Notes content was provided."
    try:
        current = read_tool_notes(worker_db_id=worker_id).rstrip()
        timestamp = datetime.now().isoformat(timespec="seconds")
        entry = (
            f"\n\n## {timestamp} — Train Chat note\n"
            f"- Source: Package Manager chat\n"
            f"- Note: {note}\n"
        )
        write_tool_notes(worker_db_id=worker_id, content=current + entry)
        return True, "[Worker context updated]\ntool_notes=updated"
    except Exception as exc:
        return False, f"Failed to update Tool Notes: {exc}"


def _train_chat_apply_context_update(parsed: dict, worker_id: int, *, user_message: str = "") -> tuple[bool, str]:
    """Apply LLM-requested edits to worker context fields used in prompt construction."""
    worker = get_worker_record(worker_id)
    if not worker:
        return False, f"Worker {worker_id} not found."
    updates = parsed.get("context_updates") if isinstance(parsed.get("context_updates"), dict) else {}
    fields: dict[str, Any] = {}
    changed: list[str] = []
    if "persona_prompt" in updates:
        persona_prompt = str(updates.get("persona_prompt") or "").strip()
        if persona_prompt:
            fields["persona_prompt"] = persona_prompt[:8000]
            changed.append("persona_prompt=updated")
    if "docker_image_id" in updates:
        docker_image_id = str(updates.get("docker_image_id") or "").strip()
        fields["docker_image_id"] = docker_image_id[:200] or None
        changed.append(f"docker_image_id={fields['docker_image_id'] or 'none'}")
    if "tool_notes" in updates:
        tool_notes = str(updates.get("tool_notes") or "").strip()
        if tool_notes:
            try:
                write_tool_notes(worker_db_id=worker_id, content=tool_notes[:12000])
                changed.append("tool_notes=updated")
            except Exception as exc:
                return False, f"Failed to update Tool Notes: {exc}"

    if not fields and not changed and _train_chat_user_message_targets_tool_notes(user_message):
        return _train_chat_tool_notes_from_user_message(worker_id, user_message)

    if not fields and not changed:
        return False, "No supported worker context fields were provided to update."
    try:
        if fields:
            update_worker_record(worker_id, **fields)
    except Exception as exc:
        return False, f"Failed to update worker context: {exc}"
    return True, "[Worker context updated]\n" + "\n".join(changed)

@worker_bp.route("/train/job_status", methods=["GET", "POST"])
def train_chat_job_status_endpoint():
    """Return explicit status for a Train Chat background job.

    This endpoint is the robust path for job follow-ups. Chat history may still
    contain old __JOB__ markers, but new Train Chat requests should not be
    short-circuited by them.
    """
    data = (request.get_json(silent=True) or {}) if request.method == "POST" else {}
    job_id = str(data.get("job_id") or request.args.get("job_id") or "").strip()
    try:
        worker_id = int(data.get("worker_id") or request.args.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if not job_id:
        return jsonify({"code": 400, "msg": "job_id required"}), 400

    # Durable agent-turn store is the single source of truth; it survives backend
    # restarts (the legacy in-memory _TRAIN_JOBS dict has been removed).
    turn = read_turn_status(worker_id, job_id) if worker_id > 0 else None
    if turn is None:
        return jsonify({"code": 404, "msg": "job not found", "job_id": job_id}), 404
    status = str(turn.get("status") or "running")
    running = status == "running"
    return jsonify({
        "code": 200,
        "reply": str(turn.get("reply") or ""),
        "output": f"__JOB__{job_id}" if running else "",
        "success": bool(turn.get("success")) if turn.get("success") is not None else running,
        "job_id": job_id,
        "job_status": status,
        "engine": turn.get("engine"),
        "tool_trace": turn.get("tool_trace") or [],
        "environment_change_status": str(turn.get("environment_change_status") or "none"),
        "environment_changed": turn.get("environment_changed") is True,
        "environment_changes": turn.get("environment_changes") or [],
        "workspace_changed": turn.get("workspace_changed") is True,
        "profile_changed": turn.get("profile_changed") is True,
        "profile_saved_paths": turn.get("profile_saved_paths") or [],
        "profile_changes": turn.get("profile_changes") or [],
        "profile_updated_at": turn.get("profile_updated_at"),
        "context_status": turn.get("context_status"),
        "roster_entry_id": turn.get("roster_entry_id"),
        "specialist_instance_id": turn.get("specialist_instance_id"),
        "gateway": turn.get("gateway"),
    }), 200


@worker_bp.route("/train/stop", methods=["POST"])
def stop_train_chat_endpoint():
    """Stop the current Train Chat request/background command for a worker."""
    data = request.get_json(silent=True) or {}
    try:
        worker_id = int(data.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "worker_id required"}), 400

    requested_ids: list[str] = []
    explicit_job_id = str(data.get("job_id") or data.get("active_job_id") or "").strip()
    worker_record = get_worker_record(worker_id)
    if not worker_record:
        return jsonify({"code": 404, "msg": f"Worker {worker_id} not found"}), 404
    work_dir = _resolve_specialist_management_work_dir(worker_id)
    roster_entry_id = ""
    try:
        gateway_command = _prepare_gateway_package_command(
            payload=_specialist_management_gateway_payload(data),
            current_folder=work_dir,
            worker_record=worker_record,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            mode=str(data.get("mode") or "package-manager"),
            action="stop",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    if explicit_job_id:
        requested_ids.append(explicit_job_id)
    requested_ids.extend(list_running_turns(worker_id))

    stopped: list[str] = []
    for job_id in dict.fromkeys(requested_ids):
        if request_turn_stop(worker_id, job_id):
            stopped.append(job_id)
            _push_worker_log(
                _train_chat_room(worker_id), "__train_chat__", "worker", "error",
                "Stopped the current task", extra_data=_train_chat_extra_log(worker_id, job_id=job_id),
            )

    if not stopped:
        _push_worker_log(
            _train_chat_room(worker_id),
            "__train_chat__",
            "worker",
            "error",
            "Stop requested. No interruptible background job is active.",
            extra_data=_train_chat_extra_log(worker_id),
        )
    return jsonify({
        "code": 200,
        "msg": "stopped" if stopped else "no_running_job",
        "stopped": stopped,
        "gateway_project_id": gateway_command.envelope.project_id,
        "gateway_message_id": gateway_command.envelope.message_id,
        "gateway_session_id": gateway_command.binding.session_id,
        "binding_decision_id": gateway_command.binding.decision_id,
        "gateway_binding_source": gateway_command.binding.binding_source,
        "specialist_profile_id": gateway_command.binding.specialist_profile_id,
        "specialist_instance_id": gateway_command.binding.specialist_instance_id,
        "reply": "The current task was stopped." if stopped else "Stop requested. No interruptible background job is active.",
    })


# NOTE: the legacy single-shot JSON-action planner ("brain B") that used to live
# here has been removed. WorkerCenter now uses only the container-native agent
# loop (run_worker_agent_turn via dispatch_agent_turn).




@worker_bp.route("/agent/chat", methods=["POST"])
def worker_agent_chat_endpoint():
    """Persistent WorkerCenter agent session with autonomous approved tool-use."""
    data = request.get_json(silent=True) or {}
    try:
        worker_id = int(data.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "worker_id required"}), 400
    user_message = str(data.get("message") or "").strip()
    if not user_message:
        return jsonify({"code": 400, "msg": "message required"}), 400
    mode = str(data.get("mode") or "package-manager").strip() or "package-manager"
    roster_entry_id = "" if mode == "package-manager" else str(data.get("roster_entry_id") or "").strip()
    worker_record = get_worker_record(worker_id)
    if not worker_record:
        return jsonify({"code": 404, "msg": f"Worker {worker_id} not found"}), 404
    try:
        attachments = normalize_worker_attachments(
            worker_db_id=worker_id,
            attachments=data.get("attachments"),
        )
    except FileNotFoundError as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    except (OSError, ValueError) as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    work_dir = (
        _resolve_specialist_management_work_dir(worker_id)
        if mode == "package-manager"
        else _resolve_train_work_dir(str(data.get("folder") or "").strip() or None)
    )
    os.makedirs(work_dir, exist_ok=True)
    try:
        gateway_command = _prepare_gateway_package_command(
            payload=(
                _specialist_management_gateway_payload(data)
                if mode == "package-manager"
                else data
            ),
            current_folder=work_dir,
            worker_record=worker_record,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            mode=mode,
            action="agent_turn",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    worker_id = int(gateway_command.binding.worker_id or worker_id)
    roster_entry_id = (
        ""
        if mode == "package-manager"
        else str(
            gateway_command.binding.roster_entry_id or roster_entry_id or ""
        ).strip()
    )
    specialist_instance_id = str(
        gateway_command.binding.specialist_instance_id or ""
    ).strip()
    _train_chat_progress(worker_id, "Agent loop: request received.")

    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id)

    def _on_output(chunk: str) -> None:
        _push_worker_log(train_room, "__train_chat__", "worker", "stdout", chunk, extra_data=extra_log)

    def _on_progress(step: str) -> None:
        _train_chat_progress(worker_id, step)

    def _on_event(status: str, record: dict) -> None:
        log_type = "error" if status == "error" else "done"
        _push_worker_log(
            train_room, "__train_chat__", "worker", log_type,
            str(record.get("reply") or ""),
            extra_data=_train_chat_turn_extra_log(worker_id, record),
        )

    # Background dispatch: the turn runs in a daemon thread, streams over
    # SocketIO, and persists its status to a durable per-worker turn file. The
    # request returns immediately with a __JOB__ marker; the existing frontend
    # job machinery (SocketIO done/error + /train/job_status polling) reconciles
    # the final reply, and a backend restart no longer loses the turn.
    try:
        job_id = dispatch_agent_turn(
            worker_id=worker_id,
            worker=worker_record,
            user_message=user_message,
            roster_entry_id=roster_entry_id,
            specialist_instance_id=specialist_instance_id,
            mode=mode,
            work_dir=work_dir,
            project_path=work_dir,
            container_workdir=WORKER_WORKSPACE_MOUNT,
            on_output=_on_output,
            on_progress=_on_progress,
            on_event=_on_event,
            gateway_context=_gateway_command_context(gateway_command),
            attachments=attachments,
        )
    except Exception as exc:
        log_warning("[WorkerAgentLoop] dispatch failed:", exc)
        _train_chat_progress(worker_id, f"Agent loop: failed: {exc}")
        return jsonify({"code": 500, "msg": f"Worker agent loop failed: {exc}"}), 500
    _train_chat_progress(worker_id, "Agent loop: dispatched; streaming output.")
    return jsonify({
        "code": 200,
        "msg": "ok",
        "data": {
            "reply": "Execution started. Streaming output...",
            "output": f"__JOB__{job_id}",
            "job_id": job_id,
            "job_status": "running",
            "engine": "tool_loop",
            "phase": "agent_loop",
            "roster_entry_id": roster_entry_id or None,
            "gateway_project_id": gateway_command.envelope.project_id,
            "gateway_message_id": gateway_command.envelope.message_id,
            "gateway_session_id": gateway_command.binding.session_id,
            "binding_decision_id": gateway_command.binding.decision_id,
            "gateway_binding_source": gateway_command.binding.binding_source,
            "specialist_profile_id": gateway_command.binding.specialist_profile_id,
            "specialist_instance_id": gateway_command.binding.specialist_instance_id,
        },
        "reply": "Execution started. Streaming output...",
        "job_id": job_id,
        "job_status": "running",
    }), 200


@worker_bp.route("/agent/session", methods=["GET"])
def worker_agent_session_endpoint():
    """Inspect persistent WorkerCenter agent session messages and context metadata."""
    try:
        worker_id = int(request.args.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "worker_id required"}), 400
    mode = str(request.args.get("mode") or "package-manager").strip() or "package-manager"
    roster_entry_id = str(request.args.get("roster_entry_id") or "").strip()
    try:
        limit = int(request.args.get("limit") or 40)
    except (TypeError, ValueError):
        limit = 40
    folder = str(request.args.get("folder") or "").strip() or None
    project_path = "" if mode == "package-manager" else (_resolve_train_work_dir(folder) if folder else "")
    if mode == "package-manager":
        roster_entry_id = ""
    if not roster_entry_id and project_path:
        worker_record = get_worker_record(worker_id)
        plan_data = _load_plan_for_folder(project_path)
        roster = _find_team_roster_entry(
            plan_data,
            worker_id=worker_id,
            worker_type=str(getattr(worker_record, "worker_type", "") or ""),
            worker_name=str(getattr(worker_record, "worker_name", "") or ""),
        )
        roster_entry_id = str((roster or {}).get("roster_entry_id") or "").strip()
    messages = load_agent_session_messages(worker_id, roster_entry_id=roster_entry_id, mode=mode, limit=limit)
    summary = load_agent_session_summary(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    context_status = agent_session_context_status(worker_id, project_path=project_path, roster_entry_id=roster_entry_id, mode=mode)
    return jsonify({"code": 200, "msg": "ok", "data": {"worker_id": worker_id, "mode": mode, "roster_entry_id": roster_entry_id, "messages": messages, "session_summary": summary, "context_status": context_status}}), 200


@worker_bp.route("/agent/reset", methods=["POST"])
def worker_agent_reset_endpoint():
    """Reset a persistent WorkerCenter agent session."""
    data = request.get_json(silent=True) or {}
    try:
        worker_id = int(data.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "worker_id required"}), 400
    mode = str(data.get("mode") or "package-manager").strip() or "package-manager"
    roster_entry_id = "" if mode == "package-manager" else str(data.get("roster_entry_id") or "").strip()
    worker_record = get_worker_record(worker_id)
    if not worker_record:
        return jsonify({"code": 404, "msg": f"Worker {worker_id} not found"}), 404
    work_dir = (
        _resolve_specialist_management_work_dir(worker_id)
        if mode == "package-manager"
        else _resolve_train_work_dir(str(data.get("folder") or "").strip() or None)
    )
    try:
        gateway_command = _prepare_gateway_package_command(
            payload=(
                _specialist_management_gateway_payload(data)
                if mode == "package-manager"
                else data
            ),
            current_folder=work_dir,
            worker_record=worker_record,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            mode=mode,
            action="reset",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    roster_entry_id = (
        ""
        if mode == "package-manager"
        else str(
            gateway_command.binding.roster_entry_id or roster_entry_id or ""
        ).strip()
    )
    result = reset_agent_session(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    _attach_gateway_response_metadata(result, gateway_command)
    if mode == "package-manager":
        result["roster_entry_id"] = ""
        result["management_scope"] = "specialist-global"
    return jsonify({"code": 200, "msg": "reset", "data": result}), 200


@worker_bp.route("/train/chat", methods=["POST"])
def train_chat_endpoint():
    """Natural-language package manager chat for a worker container."""
    data = request.get_json(silent=True) or {}

    try:
        worker_id = int(data.get("worker_id") or 0)
    except (TypeError, ValueError):
        worker_id = 0
    if worker_id <= 0:
        return jsonify({"code": 400, "msg": "worker_id required"}), 400

    user_message = str(data.get("message") or "").strip()
    if not user_message:
        return jsonify({"code": 400, "msg": "message required"}), 400

    worker_record = get_worker_record(worker_id)
    if not worker_record:
        return jsonify({"code": 404, "msg": f"Worker {worker_id} not found"}), 404
    work_dir = _resolve_specialist_management_work_dir(worker_id)
    os.makedirs(work_dir, exist_ok=True)
    roster_entry_id = ""
    try:
        gateway_command = _prepare_gateway_package_command(
            payload=_specialist_management_gateway_payload(data),
            current_folder=work_dir,
            worker_record=worker_record,
            worker_id=worker_id,
            roster_entry_id=roster_entry_id,
            mode="package-manager",
            action="agent_turn",
        )
    except Exception as gateway_err:
        return _gateway_route_error(gateway_err)
    worker_id = int(gateway_command.binding.worker_id or worker_id)
    roster_entry_id = ""
    specialist_instance_id = str(
        gateway_command.binding.specialist_instance_id or ""
    ).strip()
    _train_chat_progress(worker_id, "Agent loop: request received.")

    # Single execution path: the provider-agnostic, container-native agent loop
    # (background dispatch + durable turn store), identical to /agent/chat. The
    # legacy single-shot JSON-action planner ("brain B") has been removed.
    train_room = _train_chat_room(worker_id)
    extra_log = _train_chat_extra_log(worker_id)

    def _on_output(chunk: str) -> None:
        _push_worker_log(train_room, "__train_chat__", "worker", "stdout", chunk, extra_data=extra_log)

    def _on_progress(step: str) -> None:
        _train_chat_progress(worker_id, step)

    def _on_event(status: str, record: dict) -> None:
        log_type = "error" if status == "error" else "done"
        _push_worker_log(
            train_room, "__train_chat__", "worker", log_type,
            str(record.get("reply") or ""),
            extra_data=_train_chat_turn_extra_log(worker_id, record),
        )

    try:
        job_id = dispatch_agent_turn(
            worker_id=worker_id,
            worker=worker_record,
            user_message=user_message,
            roster_entry_id=roster_entry_id,
            specialist_instance_id=specialist_instance_id,
            mode="package-manager",
            work_dir=work_dir,
            project_path=work_dir,
            container_workdir=PROJECT_DATA_MOUNT,
            on_output=_on_output,
            on_progress=_on_progress,
            on_event=_on_event,
            gateway_context=_gateway_command_context(gateway_command),
        )
    except Exception as exc:
        log_warning("[TrainChat] Agent loop dispatch failed:", exc)
        return jsonify({"code": 500, "msg": f"Worker agent loop failed: {exc}"}), 500
    _train_chat_progress(worker_id, "Agent loop dispatched; streaming output.")
    return jsonify({
        "code": 200,
        "reply": "Execution started. Streaming output...",
        "output": f"__JOB__{job_id}",
        "job_id": job_id,
        "job_status": "running",
        "action": "shell",
        "method": "shell",
        "success": True,
        "engine": "agent_loop",
        "roster_entry_id": roster_entry_id or None,
        "gateway_project_id": gateway_command.envelope.project_id,
        "gateway_message_id": gateway_command.envelope.message_id,
        "gateway_session_id": gateway_command.binding.session_id,
        "binding_decision_id": gateway_command.binding.decision_id,
        "gateway_binding_source": gateway_command.binding.binding_source,
        "specialist_profile_id": gateway_command.binding.specialist_profile_id,
        "specialist_instance_id": gateway_command.binding.specialist_instance_id,
    }), 200
# end of train_chat_endpoint
