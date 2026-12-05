from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Any, Callable

from openai import OpenAI

from app_config import CONFIG
from backend.services.biolab.artifact_path_service import existing_project_file_refs
from backend.services.biolab.bioflow.bioflow_runtime_bridge_service import (
    report_bioflow_node_state_by_project,
)
from backend.services.biolab.project_finding_summary_service import record_task_finding_summary
from backend.services.biolab.worker.container_runtime_service import resolve_project_data_dir
from backend.services.biolab.worker.worker_binding_service import (
    ensure_plan_worker_binding,
    resolve_worker_name_for_project,
)
from backend.services.biolab.worker.worker_execution_kernel_service import (
    ensure_python_execution_server,
    execute_python_session_step,
    execute_r_session_step,
    get_python_execution_server_status,
    get_worker_kernel_capabilities,
    inspect_python_execution_server,
    stop_python_execution_server,
)
from backend.services.biolab.worker.worker_execution_session_service import (
    EXECUTION_ACTION_SESSION_PROTOCOL,
    LEGACY_TASK_SESSION_PROTOCOL,
    begin_execution_step,
    build_execution_session_summary,
    complete_execution_step,
    create_or_resume_execution_session,
    fail_execution_step,
    get_execution_session,
    get_execution_session_kernel_state,
    get_latest_execution_session_checkpoint,
    record_execution_checkpoint,
    restart_execution_session,
    update_execution_action_status,
    update_execution_session_kernel_state,
    verify_confirmed_execution_action,
)
from backend.services.biolab.worker.worker_profile_service import (
    build_package_context_blocks,
    import_worker_memory_bundle,
    list_package_profiles,
    record_installed_packages,
    upsert_package_profile,
)
from backend.services.biolab.worker.worker_registry_service import (
    count_worker_local_skills,
    read_tool_notes,
    record_worker_skill_run,
)
from backend.services.biolab.worker.worker_result_review_service import (
    format_result_digest_for_chat,
    result_digest_completes_action,
    review_execution_result,
)
from backend.services.biolab.worker.worker_skill_registry_service import (
    select_worker_reference_skill_records,
)
from backend.services.biolab.workspace.workspace_paths import (
    execution_session_dir_path,
    task_result_path,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.openai_client_service import (
    get_model_name_for_role,
    resolve_openai_route,
)
from backend.services.shared.plan_runtime_service import update_plan_node_runtime
from backend.services.shared.user_settings_service import (
    get_biolab_memory_settings,
    get_worker_execution_session_settings,
    get_worker_repo_skill_defaults_settings,
)
from backend.services.specialist.instance_context_service import (
    specialist_instance_context,
)
from backend.services.specialist.legacy_binding_bridge_service import (
    ensure_legacy_worker_project_instance,
)
from backend.services.specialist.legacy_worker_runtime_adapter import (
    LegacyWorkerRuntimeAdapter,
)
from backend.services.specialist.specialist_system_service import specialist_system

logger = get_logger(__name__)
PROJECT_ROOT = str(Path(__file__).resolve().parents[4])

# 进程内去重，防止同一 worker+container 重复扫描 base 包
_SCANNED_CONTAINERS: set[str] = set()


def _observe_task_started_safely(
    *,
    project_path: str,
    task_id: str,
    data: dict[str, Any],
    execution_session: dict[str, Any] | None = None,
) -> None:
    if not str(project_path or "").strip() or not str(task_id or "").strip():
        return
    try:
        from backend.services.observer.observer_engine import observer_engine

        session_id = str((execution_session or {}).get("session_id") or "").strip()
        dispatch_id = str(data.get("_dispatch_task_id") or "").strip()
        observer_engine.observe_task_started(
            project_path=project_path,
            task_id=task_id,
            execution_session_id=session_id or None,
            specialist_instance_id=(
                str(data.get("specialist_instance_id") or "").strip() or None
            ),
            worker_id=(int(data.get("worker_id") or 0) or None),
            source="worker_execution",
            idempotency_key=(
                f"task-started:{task_id}:{session_id}"
                if session_id
                else f"task-started:{task_id}:{dispatch_id or 'sync'}"
            ),
        )
    except Exception as exc:
        log_warning("[Observer] Failed to record task start:", task_id, exc)


def _observe_task_result_safely(
    *,
    project_path: str,
    task_id: str,
    payload: dict[str, Any],
    execution_session_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    if not str(project_path or "").strip() or not str(task_id or "").strip():
        return
    try:
        from backend.services.observer.observer_engine import observer_engine

        observer_engine.observe_task_result(
            project_path=project_path,
            task_id=task_id,
            result=payload,
            execution_session_id=execution_session_id,
            source="worker_execution",
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        log_warning("[Observer] Failed to record task result:", task_id, exc)


def _sync_container_base_packages(
    *, worker_db_id: int, container, container_manager
) -> None:
    """pip list --format=json 扫描容器基础包，写入 packages.jsonl（source='base_image'），幂等。"""
    container_id = str(getattr(container, "id", "") or "").strip()[:24]
    cache_key = f"{worker_db_id}:{container_id}"
    if cache_key in _SCANNED_CONTAINERS:
        return

    exit_code, output = container_manager.exec_command(
        container, "pip list --format=json 2>/dev/null"
    )
    if exit_code != 0 or not output:
        return

    try:
        pkg_list = json.loads(output)
    except Exception:
        return
    if not isinstance(pkg_list, list):
        return

    existing_rows = list_package_profiles(worker_db_id=worker_db_id, limit=500)
    existing_names = {row.package_name for row in existing_rows}

    count = 0
    for item in pkg_list:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        version = str(item.get("version") or "").strip()
        if not name or name in existing_names:
            continue
        upsert_package_profile(
            worker_db_id=worker_db_id,
            package_name=name,
            package_type="python",
            version=version or None,
            source="base_image",
            increment_count=False,
        )
        count += 1

    _SCANNED_CONTAINERS.add(cache_key)
    if count:
        log_info(f"[Worker][BaseScan] recorded {count} base packages for worker {worker_db_id}")


def _is_windows_abs_path(value: str) -> bool:
    text = str(value or "").strip()
    return bool(re.match(r"^[a-zA-Z]:[\\/]", text))

_WORKER_PLAN_SCHEMA = {
    "name": "worker_plan",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "thought": {"type": "string"},
            "install": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string"},
                        "language": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        "version": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    },
                    "required": ["name", "language", "version"],
                },
            },
            "code_filename": {"type": "string"},
            "code": {"type": "string"},
            "output_files": {"type": "array", "items": {"type": "string"}},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string"},
                        "goal": {"type": "string"},
                        "code": {"type": "string"},
                        "checkpoint_hint": {"type": "string"},
                        "inputs": {"type": "array", "items": {"type": "string"}},
                        "outputs": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["title", "goal"],
                },
            },
        },
        "required": ["thought", "code_filename", "code", "output_files"],
    },
}

_WORKER_REACT_SCHEMA = {
    "name": "worker_react_step",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "thought": {"type": "string"},
            "action_type": {
                "type": "string",
                "enum": ["execute_code", "execute_batch", "complete_task", "ask_human"],
            },
            "title": {"type": "string"},
            "install": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string"},
                        "language": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        "version": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    },
                    "required": ["name", "language", "version"],
                },
            },
            "code": {"type": "string"},
            "output_files": {"type": "array", "items": {"type": "string"}},
            "batch_steps": {
                "type": "array",
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string"},
                        "goal": {"type": "string"},
                        "code": {"type": "string"},
                        "output_files": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["title", "goal", "code", "output_files"],
                },
            },
            "final_summary": {"type": "string"},
        },
        "required": ["thought", "action_type", "title", "code", "output_files", "final_summary"],
    },
}
# Keep old name as alias so any remaining references compile
_WORKER_INCREMENTAL_STEP_SCHEMA = _WORKER_REACT_SCHEMA

_CODE_PATH_LITERAL_RE = re.compile(r"""(['"])(?P<path>(?:\.{1,2}/|/workspace/project_data/|/mnt/[A-Za-z]/|[A-Za-z]:[\\/])[^'"\n]{1,320})\1""")
_SCRIPT_PATH_LITERAL_RE = re.compile(
    r"""(['"])(?P<path>(?:\.{1,2}/|/workspace/project_data/|/mnt/[A-Za-z]/|[A-Za-z]:[\\/])[^'"\n]{1,320}\.(?:py|r|R))\1"""
)
_INPUT_PATH_MARKERS = (
    "filtered_feature_bc_matrix",
    "matrix.mtx",
    "barcodes.tsv",
    "features.tsv",
    ".tenx.",
    ".matrix",
    ".h5ad",
    ".rds",
    ".loom",
    ".mtx",
)
_STEP_EVENT_PREFIX = "__BIOLAB_STEP_EVENT__"
_EXPECTED_OUTPUT_FILENAME_RE = re.compile(
    r"(?P<name>[\w.-]+\.(?:tsv|csv|txt|json|rds|rda|h5ad|h5|mtx|png|pdf|svg|"
    r"html|htm|md|docx|ipynb|xlsx|zip))",
    re.IGNORECASE,
)


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))


def _normalize_execution_session_mode(raw_mode: Any, default_mode: str = "classic") -> str:
    value = str(raw_mode or "").strip().lower()
    if value in {"classic", "session"}:
        return value
    return str(default_mode or "classic").strip().lower() or "classic"


def _worker_max_session_turns(worker_type: str = "") -> int:
    worker_text = str(worker_type or "").strip().lower()
    default_turns = 60 if ("seurat" in worker_text or "scrnaseq" in worker_text) else 45
    raw_value = str(os.getenv("WORKER_SESSION_MAX_TURNS", str(default_turns))).strip()
    try:
        value = int(raw_value or default_turns)
    except Exception:
        value = default_turns
    return max(6, min(60, value))


def _can_finalize_after_incremental_turn_limit(
    *,
    previous_error: str | None,
    output_files: list[str],
    turn_records: list[dict[str, Any]],
) -> bool:
    if previous_error:
        return False
    if not output_files:
        return False
    if not turn_records:
        return False
    last_status = str((turn_records[-1] or {}).get("status") or "success").strip().lower()
    return last_status != "error"


def _expected_output_contract_satisfied(
    expected_outputs: list[str],
    actual_output_files: list[str],
) -> bool:
    expected_names: list[str] = []
    for item in expected_outputs or []:
        for match in _EXPECTED_OUTPUT_FILENAME_RE.finditer(str(item or "")):
            name = str(match.group("name") or "").strip()
            if name and name not in expected_names:
                expected_names.append(name)
    if not expected_names:
        return False
    actual_names = {
        os.path.basename(str(item or "").strip())
        for item in actual_output_files or []
        if str(item or "").strip()
    }
    return all(name in actual_names for name in expected_names)


def _infer_legacy_execution_session_language(
    worker_type: str,
    persona_prompt: str,
    instruction: str,
) -> str:
    """Compatibility fallback for old tasks that have no typed ExecutionAction."""

    text = " ".join(
        [
            str(worker_type or "").strip().lower(),
            str(persona_prompt or "").strip().lower(),
            str(instruction or "").strip().lower(),
        ]
    )
    r_markers = ("seurat", "bioconductor", "deseq2", "edgeR", "rscript", "r language")
    if any(marker.lower() in text for marker in r_markers):
        return "r"
    return "python"


def _resolve_execution_session_language(
    data: dict[str, Any],
    *,
    worker_type: str,
    persona_prompt: str,
    instruction: str,
) -> str:
    verified_language = str(
        data.get("_verified_execution_session_language") or ""
    ).strip().lower()
    if verified_language in {"python", "r"}:
        return verified_language
    explicit_language = str(data.get("execution_language") or "").strip().lower()
    if explicit_language == "py":
        explicit_language = "python"
    elif explicit_language == "rscript":
        explicit_language = "r"
    if explicit_language in {"python", "r"}:
        return explicit_language
    return _infer_legacy_execution_session_language(
        worker_type,
        persona_prompt,
        instruction,
    )


def _select_execution_checkpoint_candidate(output_files: list[str]) -> str | None:
    if not output_files:
        return None
    preferred_suffixes = (".h5ad", ".rds", ".loom", ".h5", ".tsv", ".csv")
    normalized = [str(item or "").strip().replace("\\", "/") for item in output_files if str(item or "").strip()]
    for suffix in preferred_suffixes:
        for item in normalized:
            if item.lower().endswith(suffix):
                return item
    return normalized[-1] if normalized else None


def _normalize_execution_steps(
    raw_steps: Any,
    *,
    instruction: str,
    inputs: list[str] | None = None,
    outputs: list[str] | None = None,
    max_steps: int = 12,
) -> list[dict[str, Any]]:
    normalized_inputs = [str(item).strip() for item in (inputs or []) if str(item).strip()]
    normalized_outputs = [str(item).strip() for item in (outputs or []) if str(item).strip()]
    rows: list[dict[str, Any]] = []
    if isinstance(raw_steps, list):
        for item in raw_steps:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            goal = str(item.get("goal") or "").strip()
            if not title or not goal:
                continue
            row = {
                "title": title[:160],
                "goal": goal[:600],
                "code": str(item.get("code") or ""),
                "checkpoint_hint": str(item.get("checkpoint_hint") or "").strip()[:260] or None,
                "inputs": _normalize_inputs(item.get("inputs")),
                "outputs": _normalize_output_files(item.get("outputs", [])),
            }
            rows.append(row)
            if len(rows) >= max_steps:
                break
    if rows:
        return rows
    fallback_title = "Execute worker task"
    if normalized_inputs:
        fallback_title = "Load inputs and execute analysis"
    return [
        {
            "title": fallback_title,
            "goal": str(instruction or "").strip()[:600] or "Execute the assigned analysis task.",
            "code": "",
            "checkpoint_hint": None,
            "inputs": normalized_inputs,
            "outputs": normalized_outputs,
        }
    ]


def _verified_frozen_notebook_steps(
    data: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str, str, str]:
    """Resolve frozen cells from the durable Action, never from request steps."""

    payload = data if isinstance(data, dict) else {}
    authorization = payload.get("_confirmed_execution_action")
    claims_frozen_execution = bool(
        authorization
        or payload.get("staged_notebook_hash")
        or payload.get("staged_notebook")
        or payload.get("planned_steps")
        or payload.get("_session_action_id")
        or payload.get("execution_action_id")
        or str(payload.get("task_id") or "").strip().startswith("act_")
    )
    if not claims_frozen_execution:
        return [], "", "", ""
    if not isinstance(authorization, dict):
        raise ValueError(
            "Frozen notebook execution requires server-side ExecutionAction authorization"
        )

    project_path = str(payload.get("current_folder") or "").strip()
    session_id = str(
        authorization.get("execution_session_id")
        or payload.get("execution_session_id")
        or ""
    ).strip()
    action_id = str(authorization.get("action_id") or "").strip()
    notebook_hash = str(authorization.get("notebook_hash") or "").strip()
    try:
        action_version = int(authorization.get("action_version") or 0)
    except (TypeError, ValueError):
        action_version = 0
    if str(payload.get("task_id") or "").strip() != action_id:
        raise ValueError("Frozen notebook task_id does not match the confirmed action")
    if str(payload.get("execution_session_id") or "").strip() != session_id:
        raise ValueError("Frozen notebook session does not match the confirmed action")
    if str(payload.get("_session_action_id") or "").strip() != action_id:
        raise ValueError("Frozen notebook dispatch is missing its confirmed action binding")

    action = verify_confirmed_execution_action(
        project_path,
        execution_session_id=session_id,
        action_id=action_id,
        action_version=action_version,
        notebook_hash=notebook_hash,
    )
    staged_notebook = (
        action.get("staged_notebook")
        if isinstance(action.get("staged_notebook"), dict)
        else {}
    )
    raw_cells = staged_notebook.get("cells")
    runtime_steps: list[dict[str, Any]] = []
    cell_languages: set[str] = set()
    for index, cell in enumerate(
        raw_cells if isinstance(raw_cells, list) else [],
        start=1,
    ):
        if not isinstance(cell, dict):
            continue
        purpose = str(cell.get("purpose") or "").strip()
        code = str(cell.get("code") or "")
        if not purpose or not code.strip():
            raise ValueError(
                f"Confirmed notebook cell {index} is missing purpose or executable code"
            )
        expected_outputs = _normalize_output_files(
            cell.get("expected_outputs") or []
        )
        cell_language = str(cell.get("language") or "").strip().lower()
        if cell_language == "py":
            cell_language = "python"
        elif cell_language == "rscript":
            cell_language = "r"
        if cell_language not in {"python", "r"}:
            raise ValueError(
                f"Confirmed notebook cell {index} has unsupported language {cell_language or 'missing'}"
            )
        cell_languages.add(cell_language)
        runtime_steps.append(
            {
                "cell_id": str(cell.get("cell_id") or f"cell_{index:03d}").strip(),
                "order": int(cell.get("order") or index),
                "title": str(cell.get("title") or purpose).strip(),
                "goal": purpose,
                "purpose": purpose,
                "language": cell_language,
                "code": code,
                "checkpoint_hint": None,
                "inputs": [],
                "outputs": expected_outputs,
                "expected_outputs": expected_outputs,
            }
        )
    if not runtime_steps:
        raise ValueError("Confirmed notebook has no executable cells")
    if len(cell_languages) != 1:
        raise ValueError("Confirmed notebook must use exactly one execution language")
    notebook_language = next(iter(cell_languages))
    action_language = str(action.get("language") or notebook_language).strip().lower()
    if action_language != notebook_language:
        raise ValueError("Confirmed Action language does not match its notebook cells")
    persisted_session = get_execution_session(project_path, session_id) or {}
    session_language = str(persisted_session.get("language") or "").strip().lower()
    if session_language and session_language != notebook_language:
        raise ValueError("Confirmed Execution Session language does not match its notebook")
    verified_output_dir = _sanitize_relative_output_dir(
        action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
    )
    if not verified_output_dir.startswith("outputs/"):
        raise ValueError("Confirmed Action output directory is invalid")
    return runtime_steps, notebook_hash, notebook_language, verified_output_dir


def _build_frozen_cell_runtime_prelude(
    *,
    language: str,
    task_id: str,
    action_id: str,
    output_dir: str,
    log_dir: str,
) -> str:
    """Build ephemeral task bindings without changing the confirmed cell code."""

    lang = str(language or "python").strip().lower()
    clean_task_id = str(task_id or action_id or "task").strip() or "task"
    clean_action_id = str(action_id or clean_task_id).strip() or clean_task_id
    clean_output_dir = str(output_dir or "/workspace/project_data/outputs").strip()
    clean_log_dir = str(log_dir or f"{clean_output_dir.rstrip('/')}/logs").strip()
    project_root = "/workspace/project_data"

    if lang == "r":
        return "\n".join(
            [
                "# BioLab controller runtime bindings (not part of the confirmed cell).",
                f"project_root <- {json.dumps(project_root, ensure_ascii=False)}",
                f"task_id <- {json.dumps(clean_task_id, ensure_ascii=False)}",
                f"action_id <- {json.dumps(clean_action_id, ensure_ascii=False)}",
                f"out_dir <- {json.dumps(clean_output_dir, ensure_ascii=False)}",
                f"log_dir <- {json.dumps(clean_log_dir, ensure_ascii=False)}",
                "dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)",
                "dir.create(log_dir, recursive = TRUE, showWarnings = FALSE)",
            ]
        )

    return "\n".join(
        [
            "# BioLab controller runtime bindings (not part of the confirmed cell).",
            "import os as __biolab_runtime_os",
            f"project_root = {json.dumps(project_root, ensure_ascii=False)}",
            f"task_id = {json.dumps(clean_task_id, ensure_ascii=False)}",
            f"action_id = {json.dumps(clean_action_id, ensure_ascii=False)}",
            f"out_dir = {json.dumps(clean_output_dir, ensure_ascii=False)}",
            f"log_dir = {json.dumps(clean_log_dir, ensure_ascii=False)}",
            "__biolab_runtime_os.makedirs(out_dir, exist_ok=True)",
            "__biolab_runtime_os.makedirs(log_dir, exist_ok=True)",
            "del __biolab_runtime_os",
        ]
    )


def _normalize_incremental_batch_steps(
    raw_steps: Any,
    *,
    current_folder: str,
    max_steps: int = 3,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in raw_steps if isinstance(raw_steps, list) else []:
        if not isinstance(item, dict):
            continue
        code = _rewrite_workspace_paths(str(item.get("code") or ""), current_folder)
        if not code.strip():
            continue
        rows.append(
            {
                "title": str(item.get("title") or f"Batch cell {len(rows) + 1}").strip()[:160]
                or f"Batch cell {len(rows) + 1}",
                "goal": str(item.get("goal") or "").strip()[:600],
                "code": code,
                "output_files": _normalize_output_files(item.get("output_files", [])),
            }
        )
        if len(rows) >= max(2, int(max_steps or 3)):
            break
    return rows


def _build_incremental_worker_prompt(language: str = "python", runtime_mode: str = "") -> str:
    lang = str(language or "python").strip().lower()
    mode = str(runtime_mode or "").strip().lower()
    if lang == "r":
        if mode == "persistent_kernel":
            runtime_line = (
                "You are operating inside a persistent R IRkernel session — exactly like a Jupyter Notebook. "
                "Variables, loaded libraries, and objects persist across cells, but project_root, out_dir, log_dir, "
                "and task_id are reset by the controller before every cell. At the start of each block, verify "
                "that out_dir/log_dir still point to the current task before writing outputs.\n"
            )
        else:
            runtime_line = (
                "You are operating inside an incremental R analysis session using Rscript snapshot fallback. "
                "The global workspace is saved to .RData and reloaded before the next block.\n"
            )
        figure_rule = (
            "6. Figures: save plots explicitly with ggsave(), png()/dev.off(), pdf()/dev.off(), etc. "
            "Include the saved relative paths in output_files.\n"
        )
        language_rule = (
            "10. Generate R code only. Prefer small inspection-first Seurat steps; do not write the whole pipeline upfront.\n"
        )
    else:
        runtime_line = "You are operating inside an interactive Python REPL kernel session — exactly like a Jupyter Notebook.\n"
        figure_rule = (
            "6. Figures: call plt.show() normally — the kernel automatically saves each figure to a PNG file "
            "and prints its path. Include the saved path in output_files.\n"
        )
        language_rule = "10. Generate Python code only.\n"
    return (
        "[ReAct Incremental Cell Agent]\n"
        f"{runtime_line}"
        "Every code block you send is EXECUTED IMMEDIATELY, and you receive the real stdout / stderr / error "
        "as an Observation before deciding your next action.\n\n"
        "RULES:\n"
        "1. Reason first (think), then pick exactly ONE action_type per turn.\n"
        "2. action_type choices:\n"
        "   - execute_code  → run one decision-boundary code cell; objects persist across turns.\n"
        "   - execute_batch → run 2-3 deterministic `batch_steps` sequentially in the same runtime and model turn; "
        "the controller stops at the first failure.\n"
        "   - complete_task → task is done; write a thorough final_summary; set code to \"\".\n"
        "   - ask_human     → you are blocked and need the user to clarify or provide something; "
        "describe the question in final_summary; set code to \"\".\n"
        "3. Use execute_batch only when the next 2-3 cells are deterministic and do not require inspecting an earlier "
        "cell's stdout/schema/scientific result before writing the next cell. Use execute_code at every decision boundary.\n"
        "4. Reuse already-loaded objects from the runtime state; do not reload data that is already in memory.\n"
        "5. If a block fails, diagnose the traceback carefully and produce a DIFFERENT fix — never resubmit identical code.\n"
        f"{figure_rule}"
        "7. output_files: list ONLY NEW relative paths actually produced by the cell (empty list if none). "
        "For execute_batch, put each cell's paths in that batch step and keep top-level output_files empty.\n"
        "8. The controller records this code and its outputs in the task's single analysis_session.ipynb; "
        "do not create step scripts or execution-log files.\n"
        "9. title: a short human-readable label for this step, e.g. 'Inspect Seurat Object'.\n"
        "9a. If this cell/batch is intended to finish the task and all explicitly named expected outputs will exist, "
        "also provide the complete task-level final_summary now; the controller can finalize after deterministic validation "
        "without another model turn.\n"
        f"{language_rule}"
    )


def _truncate_log_text(value: Any, limit: int = 1200) -> str:
    text = _sanitize_log_content(str(value or "")).strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... [truncated]"


def _worker_chat_success_detail(value: Any, limit: int = 6000) -> str:
    text = str(value or "").strip()
    if not text:
        return "Done."
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n\n[... summary truncated in chat; see the report artifact for full details ...]"


_ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[^[]')
_TQDM_PROGRESS_LINE_RE = re.compile(
    r"^\s*(?:\d{1,3}%\|.*\|\s*\d+/\d+\s*\[.*(?:it/s|s/it|<).*\]|\d+/\d+\s*\[.*(?:it/s|s/it).*\])\s*$"
)


def _sanitize_log_content(text: str) -> str:
    """Strip ANSI escapes, CR-overwrite progress bars, and collapse excessive blank lines."""
    if not text:
        return text
    text = _ANSI_ESCAPE_RE.sub('', text)
    lines = text.split('\n')
    cleaned: list[str] = []
    for line in lines:
        if '\r' in line:
            line = line.rsplit('\r', 1)[-1]
        if _TQDM_PROGRESS_LINE_RE.match(line.strip()):
            continue
        cleaned.append(line)
    text = '\n'.join(cleaned)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _format_incremental_runtime_observation(
    *,
    step_index: int,
    step_title: str,
    status: str,
    loaded_objects: list[str] | None = None,
    stdout: str = "",
    stderr: str = "",
    error_text: str = "",
    output_files: list[str] | None = None,
    display_outputs: list[str] | None = None,
    objects: list[dict[str, Any]] | None = None,
) -> str:
    loaded_list = [str(item).strip() for item in (loaded_objects or []) if str(item).strip()]
    output_list = [str(item).strip() for item in (output_files or []) if str(item).strip()]
    figure_list = [str(item).strip() for item in (display_outputs or []) if str(item).strip()]
    object_lines: list[str] = []
    for item in (objects or [])[:8]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        obj_type = str(item.get("type") or "").strip()
        summary = str(item.get("summary") or "").strip()
        preview_lines = item.get("preview_lines") if isinstance(item.get("preview_lines"), list) else []
        preview = " | ".join(str(line).strip() for line in preview_lines[:2] if str(line).strip())
        parts = [part for part in [name, obj_type, summary, preview] if part]
        if parts:
            object_lines.append("- " + " | ".join(parts))
    out = [
        "[Runtime Observation]",
        f"- Step: {step_index}",
        f"- Title: {step_title}",
        f"- Status: {status}",
        f"- Loaded objects: {', '.join(loaded_list[:20]) if loaded_list else 'none'}",
        f"- New output files: {output_list if output_list else 'none'}",
    ]
    if figure_list:
        out.append(f"- Figures saved: {', '.join(figure_list)}")
    if stdout.strip():
        out.append("[Stdout]")
        out.append(_truncate_log_text(stdout, 2000))
    if stderr.strip():
        out.append("[Stderr]")
        out.append(_truncate_log_text(stderr, 1200))
    if error_text.strip():
        out.append("[Error / Traceback]")
        out.append(_truncate_log_text(error_text, 3000))
    if object_lines:
        out.append("[Object Summaries]")
        out.extend(object_lines)
    out.append("Choose your next action_type and fill in the JSON.")
    return "\n".join(out)


def _probe_incremental_runtime_state(
    *,
    current_folder: str,
    session_id: str,
    container,
) -> dict[str, Any]:
    try:
        payload = inspect_python_execution_server(
            current_folder,
            session_id,
            container=container,
            ensure_running=False,
            timeout_seconds=20,
        )
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _trim_incremental_conversation(
    messages: list[dict[str, str]],
    *,
    pinned_messages: int = 2,
    keep_tail_messages: int = 6,
) -> list[dict[str, str]]:
    pinned = max(1, int(pinned_messages or 2))
    if len(messages) <= pinned + keep_tail_messages:
        return messages
    head = messages[:pinned]
    tail = messages[-keep_tail_messages:]
    return head + [
        {
            "role": "user",
            "content": "[Conversation Summary] Older incremental turn history was truncated. Use the latest runtime observation and current runtime state.",
        }
    ] + tail


def _append_incremental_turn_metadata(
    *,
    current_folder: str,
    session_id: str,
    turn_index: int,
    phase: str,
    status: str,
    step_index: int | None = None,
    step_title: str | None = None,
    error_text: str | None = None,
    code: str | None = None,
    stdout: str | None = None,
) -> None:
    try:
        kernel_state = get_execution_session_kernel_state(current_folder, session_id)
        kernel_metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
        turns = kernel_metadata.get("incremental_turns") if isinstance(kernel_metadata.get("incremental_turns"), list) else []
        row = {
            "turn": int(turn_index),
            "phase": str(phase or "").strip() or "unknown",
            "status": str(status or "").strip() or "unknown",
        }
        if step_index and int(step_index) > 0:
            row["step_index"] = int(step_index)
        if step_title:
            row["step_title"] = str(step_title).strip()
        if error_text:
            row["error"] = _truncate_log_text(error_text, 400)
        if code:
            row["code"] = str(code)
        if stdout:
            row["stdout"] = _truncate_log_text(stdout, 2000)
        turns.append(row)
        turns = [item for item in turns if isinstance(item, dict)][-20:]
        update_execution_session_kernel_state(
            current_folder,
            session_id,
            metadata={
                "incremental_turn_counter": int(turn_index),
                "last_incremental_turn": turns[-1] if turns else None,
                "incremental_turns": turns,
            },
        )
    except Exception as incremental_meta_err:
        log_warning("[ExecutionSession] Failed to append incremental turn metadata:", incremental_meta_err)


def _normalize_incremental_code_fingerprint(code: str) -> str:
    text = str(code or "").strip().lower()
    if not text:
        return ""
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"\s+", " ", line)
        lines.append(line)
    return "\n".join(lines)[:4000]


def _normalize_incremental_error_fingerprint(error_text: str) -> str:
    text = str(error_text or "").strip().lower()
    if not text:
        return ""
    text = re.sub(r"0x[0-9a-f]+", "0x*", text)
    text = re.sub(r"\bline \d+\b", "line *", text)
    text = re.sub(r"\bturn \d+/\d+\b", "turn */*", text)
    text = re.sub(r"\bstep \d+\b", "step *", text)
    text = re.sub(r"\d+", "#", text)
    text = re.sub(r"\s+", " ", text)
    return text[:1200]


def _worker_max_retries() -> int:
    raw = os.getenv("WORKER_MAX_RETRIES", "3")
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 3


def _session_mode_has_step_code(planned_steps: list[dict[str, Any]]) -> bool:
    if not planned_steps:
        return False
    for step in planned_steps:
        if not isinstance(step, dict):
            return False
        if not str(step.get("code") or "").strip():
            return False
    return True


def _synthesize_code_from_steps(planned_steps: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for index, step in enumerate(planned_steps, start=1):
        if not isinstance(step, dict):
            continue
        code = str(step.get("code") or "").rstrip()
        if not code:
            continue
        title = str(step.get("title") or f"Step {index}").strip() or f"Step {index}"
        blocks.append(f"# ---- {title} ----\n{code}")
    return "\n\n".join(blocks).strip()


def _normalize_step_title_key(value: Any) -> str:
    return str(value or "").strip().lower()


def _resolve_session_resume_target_index(
    planned_steps: list[dict[str, Any]],
    *,
    execution_session_summary: dict[str, Any] | None,
) -> int:
    if not planned_steps:
        return 1
    if not isinstance(execution_session_summary, dict):
        return 1
    resume_info = execution_session_summary.get("resume_recommended_step")
    if not isinstance(resume_info, dict):
        return 1

    try:
        resume_index = int(resume_info.get("index") or 0)
    except Exception:
        resume_index = 0
    resume_title_key = _normalize_step_title_key(resume_info.get("title"))
    current_titles = [_normalize_step_title_key(step.get("title")) for step in planned_steps if isinstance(step, dict)]

    if resume_title_key:
        for idx, title_key in enumerate(current_titles, start=1):
            if title_key and title_key == resume_title_key:
                return idx

    previous_titles = [
        _normalize_step_title_key(step.get("title"))
        for step in (execution_session_summary.get("planned_steps") or [])
        if isinstance(step, dict)
    ]
    if resume_index > 0 and previous_titles:
        compare_count = min(len(previous_titles), len(current_titles))
        if compare_count > 0 and current_titles[:compare_count] == previous_titles[:compare_count]:
            return min(max(1, resume_index), len(planned_steps))
    return 1


def _build_execution_session_replay_context(ctx: dict[str, Any]) -> dict[str, Any]:
    worker_record = ctx.get("worker_record")
    worker_id = int(getattr(worker_record, "id", 0) or 0) if worker_record is not None else 0
    worker_name = str(getattr(worker_record, "worker_name", "") or "").strip() if worker_record is not None else ""
    current_folder = str(ctx.get("current_folder") or "").strip()
    out: dict[str, Any] = {
        "task_id": str(ctx.get("task_id") or "").strip(),
        "instruction": str(ctx.get("instruction") or "").strip(),
        "source_request": str(ctx.get("source_request") or "").strip(),
        "worker_type": str(ctx.get("worker_type") or "").strip(),
        "current_folder": current_folder,
        "execution_mode": str(ctx.get("execution_mode") or "auto").strip().lower() or "auto",
        "execution_session_mode": str(ctx.get("execution_session_mode") or "classic").strip().lower() or "classic",
        "inputs": ctx.get("inputs") if isinstance(ctx.get("inputs"), list) else [],
    }
    if worker_id > 0:
        out["worker_id"] = worker_id
    if worker_name:
        out["worker_name"] = worker_name
    selected_roster_entry_id = str(ctx.get("selected_roster_entry_id") or "").strip()
    if selected_roster_entry_id:
        out["selected_roster_entry_id"] = selected_roster_entry_id
    persona_prompt = str(ctx.get("persona_prompt") or "").strip()
    if persona_prompt:
        out["persona_prompt"] = persona_prompt
    run_id = ctx.get("run_id")
    try:
        run_id_value = int(run_id or 0)
    except Exception:
        run_id_value = 0
    if run_id_value > 0:
        out["run_id"] = run_id_value
    output_dir = str(ctx.get("output_dir") or "").strip()
    if output_dir:
        out["output_dir"] = output_dir
    stream_folder = str(ctx.get("stream_folder") or "").strip()
    if stream_folder and stream_folder != current_folder:
        out["history_folder_key"] = stream_folder
    return out


def _pick_restore_object_name(checkpoint_path: str, loaded_objects: list[str] | None = None) -> str:
    names = [str(item).strip() for item in (loaded_objects or []) if str(item).strip()]
    suffix = Path(str(checkpoint_path or "")).suffix.lower()
    preferred = ["adata", "df", "result_df", "table"]
    for name in preferred:
        if name in names:
            return name
    if names:
        return names[0]
    if suffix in {".h5ad", ".loom", ".h5"}:
        return "adata"
    return "df"


def _build_python_checkpoint_restore_step(
    *,
    current_folder: str,
    checkpoint: dict[str, Any] | None,
) -> dict[str, str] | None:
    if not isinstance(checkpoint, dict):
        return None
    relative_path = str(
        checkpoint.get("relative_path")
        or checkpoint.get("output_path")
        or checkpoint.get("path")
        or ""
    ).strip().replace("\\", "/")
    if not relative_path:
        return None
    host_path = os.path.join(current_folder, *relative_path.split("/"))
    if not os.path.exists(host_path):
        return None
    suffix = Path(relative_path).suffix.lower()
    checkpoint_meta = checkpoint.get("metadata") if isinstance(checkpoint.get("metadata"), dict) else {}
    loaded_objects = checkpoint_meta.get("loaded_objects") if isinstance(checkpoint_meta.get("loaded_objects"), list) else []
    preferred_name = str(checkpoint_meta.get("preferred_restore_object") or "").strip()
    object_name = preferred_name or _pick_restore_object_name(relative_path, loaded_objects)
    if suffix == ".h5ad":
        code = (
            "from pathlib import Path\n"
            "import anndata as ad\n"
            f"_checkpoint_path = Path({json.dumps(relative_path)})\n"
            f"assert _checkpoint_path.exists(), f'Checkpoint not found: {{_checkpoint_path}}'\n"
            f"{object_name} = ad.read_h5ad(_checkpoint_path)\n"
            f"print('Restored {object_name} from', _checkpoint_path)\n"
        )
    elif suffix == ".loom":
        code = (
            "from pathlib import Path\n"
            "import scanpy as sc\n"
            f"_checkpoint_path = Path({json.dumps(relative_path)})\n"
            f"assert _checkpoint_path.exists(), f'Checkpoint not found: {{_checkpoint_path}}'\n"
            f"{object_name} = sc.read_loom(_checkpoint_path)\n"
            f"print('Restored {object_name} from', _checkpoint_path)\n"
        )
    elif suffix in {".csv", ".tsv"}:
        sep = "\\t" if suffix == ".tsv" else ","
        code = (
            "from pathlib import Path\n"
            "import pandas as pd\n"
            f"_checkpoint_path = Path({json.dumps(relative_path)})\n"
            f"assert _checkpoint_path.exists(), f'Checkpoint not found: {{_checkpoint_path}}'\n"
            f"{object_name} = pd.read_csv(_checkpoint_path, sep={json.dumps(sep)})\n"
            f"print('Restored {object_name} from', _checkpoint_path)\n"
        )
    else:
        return None
    return {
        "title": f"Restore checkpoint {Path(relative_path).name}",
        "goal": "Restore runtime state from checkpoint before continuing later planned steps.",
        "code": code,
        "object_name": object_name,
        "checkpoint_path": relative_path,
    }


def _build_python_step_runner_source() -> str:
    return r'''
import json
import os
import sys
import time
import traceback
import types

PREFIX = "__BIOLAB_STEP_EVENT__"


def _atomic_write_json(path, payload):
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _snapshot_loaded_objects(ns):
    names = []
    for key, value in ns.items():
        if str(key).startswith("__"):
            continue
        if isinstance(value, types.ModuleType):
            continue
        if isinstance(value, type):
            continue
        if callable(value):
            continue
        names.append(str(key))
    names.sort()
    return names[:80]


def _emit(report, event, report_path):
    report["events"].append(event)
    print(PREFIX + json.dumps(event, ensure_ascii=False), flush=True)
    _atomic_write_json(report_path, report)


def main():
    if len(sys.argv) < 3:
        print("Usage: step_runner.py <plan_json> <report_json>", file=sys.stderr)
        return 2
    plan_path = sys.argv[1]
    report_path = sys.argv[2]
    with open(plan_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    steps = payload.get("steps") or []
    report = {"events": [], "loaded_objects": []}
    globals_ns = {"__name__": "__main__", "__file__": "<biolab_execution_session>"}
    os.chdir("/workspace/project_data")
    _atomic_write_json(report_path, report)
    for index, step in enumerate(steps, start=1):
        title = str(step.get("title") or f"Step {index}").strip() or f"Step {index}"
        goal = str(step.get("goal") or "").strip()
        code = str(step.get("code") or "")
        started_event = {
            "type": "step_started",
            "index": index,
            "title": title,
            "goal": goal,
            "timestamp": int(time.time() * 1000),
            "loaded_objects": _snapshot_loaded_objects(globals_ns),
        }
        _emit(report, started_event, report_path)
        try:
            compiled = compile(code, f"<biolab_step_{index}>", "exec")
            exec(compiled, globals_ns, globals_ns)
        except Exception as exc:
            loaded_objects = _snapshot_loaded_objects(globals_ns)
            report["loaded_objects"] = loaded_objects
            failed_event = {
                "type": "step_failed",
                "index": index,
                "title": title,
                "goal": goal,
                "timestamp": int(time.time() * 1000),
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "loaded_objects": loaded_objects,
            }
            _emit(report, failed_event, report_path)
            return 1
        loaded_objects = _snapshot_loaded_objects(globals_ns)
        report["loaded_objects"] = loaded_objects
        completed_event = {
            "type": "step_completed",
            "index": index,
            "title": title,
            "goal": goal,
            "timestamp": int(time.time() * 1000),
            "loaded_objects": loaded_objects,
        }
        _emit(report, completed_event, report_path)
    _atomic_write_json(report_path, report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''.strip() + "\n"


def _parse_step_runner_output(raw_output: str) -> tuple[str, list[dict[str, Any]]]:
    text = str(raw_output or "")
    events: list[dict[str, Any]] = []
    cleaned_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith(_STEP_EVENT_PREFIX):
            raw = line[len(_STEP_EVENT_PREFIX):].strip()
            try:
                payload = json.loads(raw)
            except Exception:
                cleaned_lines.append(line)
                continue
            if isinstance(payload, dict):
                events.append(payload)
            continue
        cleaned_lines.append(line)
    cleaned = "\n".join(cleaned_lines).strip()
    return cleaned, events


def _select_step_checkpoint_candidate(project_folder: str, step: dict[str, Any]) -> str | None:
    outputs = _normalize_output_files(step.get("outputs", []))
    existing: list[str] = []
    for item in outputs:
        rel = str(item or "").strip().replace("\\", "/")
        if not rel:
            continue
        host_path = os.path.join(project_folder, *rel.split("/"))
        if os.path.exists(host_path):
            existing.append(rel)
    if existing:
        return _select_execution_checkpoint_candidate(existing)
    hint = str(step.get("checkpoint_hint") or "").strip()
    if hint:
        rel_hint = hint.replace("\\", "/")
        host_hint = os.path.join(project_folder, *rel_hint.split("/"))
        if os.path.exists(host_hint):
            return rel_hint
    return None


def _run_python_step_plan(
    *,
    current_folder: str,
    node_logs_dir: str,
    node_logs_rel_dir: str,
    attempt: int,
    planned_steps: list[dict[str, Any]],
    container_manager,
    container,
) -> tuple[int, str, list[dict[str, Any]]]:
    plan_filename = f"execution_steps.try{attempt + 1}.json"
    runner_filename = f"execution_step_runner.try{attempt + 1}.py"
    report_filename = f"execution_step_report.try{attempt + 1}.json"
    plan_path = os.path.join(node_logs_dir, plan_filename)
    runner_path = os.path.join(node_logs_dir, runner_filename)
    report_path = os.path.join(node_logs_dir, report_filename)

    with open(plan_path, "w", encoding="utf-8") as fh:
        json.dump({"steps": planned_steps}, fh, ensure_ascii=False, indent=2)
    with open(runner_path, "w", encoding="utf-8") as fh:
        fh.write(_build_python_step_runner_source())

    plan_rel = f"{node_logs_rel_dir}/{plan_filename}".replace("\\", "/")
    runner_rel = f"{node_logs_rel_dir}/{runner_filename}".replace("\\", "/")
    report_rel = f"{node_logs_rel_dir}/{report_filename}".replace("\\", "/")
    run_cmd = (
        "cd /workspace/project_data && "
        f"python3 -u {shlex.quote(runner_rel)} {shlex.quote(plan_rel)} {shlex.quote(report_rel)}"
    )
    exit_code, output = container_manager.exec_command(container, run_cmd)
    cleaned_output, events = _parse_step_runner_output(output or "")
    if not events:
        try:
            if os.path.exists(report_path):
                with open(report_path, "r", encoding="utf-8") as fh:
                    report = json.load(fh)
                raw_events = report.get("events") if isinstance(report, dict) else []
                if isinstance(raw_events, list):
                    events = [item for item in raw_events if isinstance(item, dict)]
        except Exception:
            pass
    return exit_code, cleaned_output, events


def _replay_execution_session_step_events(
    *,
    current_folder: str,
    execution_session: dict[str, Any],
    execution_session_cfg: dict[str, Any] | None,
    planned_steps: list[dict[str, Any]],
    step_events: list[dict[str, Any]],
    task_id: str,
    worker_type: str,
    last_strategy: str,
    last_code_filename: str,
    _log_push,
) -> dict[str, Any] | None:
    session_id = str(execution_session.get("session_id") or "").strip()
    if not session_id:
        return None
    checkpoint_cfg = execution_session_cfg if isinstance(execution_session_cfg, dict) else {}
    step_rows: dict[int, dict[str, Any]] = {}
    last_completed_index = 0
    total_steps = len(planned_steps)

    for event in step_events:
        event_type = str(event.get("type") or "").strip().lower()
        try:
            step_index = int(event.get("index") or 0)
        except Exception:
            step_index = 0
        if step_index <= 0 or step_index > total_steps:
            continue
        step = planned_steps[step_index - 1] if 0 <= step_index - 1 < total_steps else {}
        step_title = str(event.get("title") or step.get("title") or f"Step {step_index}").strip() or f"Step {step_index}"
        step_goal = str(event.get("goal") or step.get("goal") or "").strip()
        loaded_objects = [
            str(item).strip()
            for item in (event.get("loaded_objects") or [])
            if str(item).strip()
        ]

        if event_type == "step_started":
            row = begin_execution_step(
                current_folder,
                session_id,
                title=step_title,
                summary=step_goal,
                metadata={
                    "task_id": task_id,
                    "worker_type": worker_type,
                    "planned_step_index": step_index,
                    "goal": step_goal,
                },
            )
            step_rows[step_index] = row
            update_execution_session_kernel_state(
                current_folder,
                session_id,
                status="running",
                loaded_objects=loaded_objects,
                metadata={
                    "last_dispatch_status": "running",
                    "planned_steps": planned_steps,
                    "plan_execution_mode": "step_blocks",
                    "active_planned_step_index": step_index,
                    "active_planned_step_title": step_title,
                    "resume_recommended_step_index": step_index,
                    "resume_recommended_step_title": step_title,
                    "last_strategy": last_strategy,
                    "last_code_filename": last_code_filename,
                },
            )
            _log_push(
                "log",
                f"[Execution Session] Running step {step_index}/{total_steps}: {step_title}",
                {
                    "execution_plan_step_index": step_index,
                    "execution_plan_steps_total": total_steps,
                    "execution_plan_step_title": step_title,
                },
            )
            continue

        row = step_rows.get(step_index)
        if row is None:
            row = begin_execution_step(
                current_folder,
                session_id,
                title=step_title,
                summary=step_goal,
                metadata={
                    "task_id": task_id,
                    "worker_type": worker_type,
                    "planned_step_index": step_index,
                    "goal": step_goal,
                },
            )
            step_rows[step_index] = row

        if event_type == "step_completed":
            checkpoint_id = None
            checkpoint_candidate = None
            if bool(checkpoint_cfg.get("auto_checkpoint_enabled", True)):
                checkpoint_candidate = _select_step_checkpoint_candidate(current_folder, step)
            if checkpoint_candidate:
                preferred_restore_object = _pick_restore_object_name(checkpoint_candidate, loaded_objects)
                checkpoint = record_execution_checkpoint(
                    current_folder,
                    session_id,
                    label=f"{task_id or 'task'}_step_{step_index}",
                    relative_path=checkpoint_candidate,
                    metadata={
                        "task_id": task_id,
                        "worker_type": worker_type,
                        "planned_step_index": step_index,
                        "loaded_objects": loaded_objects,
                        "preferred_restore_object": preferred_restore_object,
                    },
                    max_checkpoints=int(checkpoint_cfg.get("max_checkpoints_per_session") or 0),
                )
                checkpoint_id = str(checkpoint.get("checkpoint_id") or "").strip() or None
            complete_execution_step(
                current_folder,
                session_id,
                str(row.get("step_id") or ""),
                summary=(step_goal or f"Completed {step_title}")[:500],
                checkpoint_id=checkpoint_id,
            )
            last_completed_index = max(last_completed_index, step_index)
            next_index = step_index + 1 if step_index < total_steps else None
            next_title = (
                str(planned_steps[next_index - 1].get("title") or "").strip()
                if next_index and 0 <= next_index - 1 < total_steps
                else None
            )
            update_execution_session_kernel_state(
                current_folder,
                session_id,
                status=("running" if next_index else "idle"),
                loaded_objects=loaded_objects,
                metadata={
                    "last_dispatch_status": ("running" if next_index else "completed"),
                    "planned_steps": planned_steps,
                    "plan_execution_mode": "step_blocks",
                    "active_planned_step_index": next_index,
                    "active_planned_step_title": next_title,
                    "last_completed_planned_step_index": step_index,
                    "last_completed_planned_step_title": step_title,
                    "last_failed_planned_step_index": None,
                    "last_failed_planned_step_title": None,
                    "resume_recommended_step_index": next_index,
                    "resume_recommended_step_title": next_title,
                    "last_strategy": last_strategy,
                    "last_code_filename": last_code_filename,
                },
            )
            _log_push(
                "log",
                f"[Execution Session] Step {step_index}/{total_steps} completed: {step_title}",
                {
                    "execution_plan_step_index": step_index,
                    "execution_plan_steps_total": total_steps,
                    "execution_plan_step_title": step_title,
                },
            )
            continue

        if event_type == "step_failed":
            failure_detail = str(event.get("traceback") or event.get("error") or "").strip()
            fail_execution_step(
                current_folder,
                session_id,
                str(row.get("step_id") or ""),
                error=str(event.get("error") or "Step failed"),
                summary=(step_goal or f"Failed {step_title}")[:500],
            )
            update_execution_session_kernel_state(
                current_folder,
                session_id,
                status="error",
                loaded_objects=loaded_objects,
                metadata={
                    "last_dispatch_status": "failed",
                    "planned_steps": planned_steps,
                    "plan_execution_mode": "step_blocks",
                    "active_planned_step_index": None,
                    "active_planned_step_title": None,
                    "last_completed_planned_step_index": (last_completed_index or None),
                    "last_completed_planned_step_title": (
                        str(planned_steps[last_completed_index - 1].get("title") or "").strip()
                        if last_completed_index > 0 and 0 <= last_completed_index - 1 < total_steps
                        else None
                    ),
                    "last_failed_planned_step_index": step_index,
                    "last_failed_planned_step_title": step_title,
                    "resume_recommended_step_index": step_index,
                    "resume_recommended_step_title": step_title,
                    "last_strategy": last_strategy,
                    "last_code_filename": last_code_filename,
                },
            )
            _log_push(
                "error",
                f"[Execution Session] Step {step_index}/{total_steps} failed: {step_title}",
                {
                    "message": failure_detail or str(event.get("error") or "Step failed"),
                    "execution_plan_step_index": step_index,
                    "execution_plan_steps_total": total_steps,
                    "execution_plan_step_title": step_title,
                },
            )
            break

    return build_execution_session_summary(current_folder, session_id)


def _normalize_inputs(raw_inputs: Any) -> list[str]:
    if raw_inputs is None:
        return []
    if isinstance(raw_inputs, str):
        value = raw_inputs.strip()
        return [value] if value else []
    if isinstance(raw_inputs, dict):
        value = raw_inputs.get("path")
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []
    if isinstance(raw_inputs, list):
        normalized: list[str] = []
        for item in raw_inputs:
            if isinstance(item, str):
                value = item.strip()
                if value:
                    normalized.append(value)
                continue
            if isinstance(item, dict):
                for key in ("path", "file", "name"):
                    value = item.get(key)
                    if isinstance(value, str) and value.strip():
                        normalized.append(value.strip())
                        break
        return normalized
    return []


def _sanitize_relative_output_dir(raw_output_dir: Any) -> str:
    if not isinstance(raw_output_dir, str):
        return ""
    cleaned = raw_output_dir.strip().replace("\\", "/")
    if not cleaned:
        return ""
    parts: list[str] = []
    for part in cleaned.split("/"):
        if not part or part in (".", ".."):
            continue
        parts.append(part)
    return "/".join(parts)


def _sanitize_node_dir_name(raw_task_id: Any) -> str:
    value = str(raw_task_id or "").strip()
    if not value:
        return "node_unknown"
    value = value.replace("\\", "_").replace("/", "_")
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    value = value.strip("._-")
    return value or "node_unknown"


def _resolve_output_dir(task_id: Any, raw_output_dir: Any) -> str:
    explicit = _sanitize_relative_output_dir(raw_output_dir)
    if explicit:
        return explicit
    return f"outputs/{_sanitize_node_dir_name(task_id)}"


def _should_scope_worker_name(worker_name: Any, worker_type: str) -> bool:
    name = str(worker_name or "").strip()
    if not name:
        return True
    if "@" in name:
        return False
    wt = str(worker_type or "").strip()
    if wt:
        default_name = f"Worker_{wt}".strip()
        if name.lower() == default_name.lower():
            return True
        if name.lower() == wt.lower():
            return True
    return False


def _discover_output_files(project_folder: str, rel_output_dir: str, max_files: int = 200) -> list[str]:
    if not rel_output_dir:
        return []
    abs_output_dir = os.path.join(project_folder, rel_output_dir)
    if not os.path.isdir(abs_output_dir):
        return []

    discovered: list[str] = []
    try:
        for root, _, files in os.walk(abs_output_dir):
            for filename in sorted(files):
                abs_path = os.path.join(root, filename)
                rel_path = os.path.relpath(abs_path, project_folder).replace("\\", "/")
                discovered.append(rel_path)
                if len(discovered) >= max_files:
                    return discovered
    except Exception:
        return []
    return discovered


def _merge_unique_paths(*path_lists: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for paths in path_lists:
        for item in paths:
            value = str(item or "").strip().replace("\\", "/")
            if not value or value in seen:
                continue
            seen.add(value)
            merged.append(value)
    return merged


def _notebook_metadata_for_runtime(
    *,
    language: str,
    runtime_mode: str,
    kernel_backend: str,
) -> dict[str, Any]:
    lang = str(language or "python").strip().lower()
    mode = str(runtime_mode or "").strip().lower()
    backend = str(kernel_backend or "").strip().lower()
    if lang == "r":
        return {
            "kernelspec": {"display_name": "R", "language": "R", "name": "ir"},
            "language_info": {
                "name": "R",
                "mimetype": "text/x-r-source",
                "file_extension": ".r",
            },
            "biolab": {
                "language": "r",
                "runtime_mode": mode or "persistent_kernel",
                "kernel_backend": backend or "jupyter_irkernel_bridge",
            },
        }
    return {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python", "version": "3"},
        "biolab": {
            "language": "python",
            "runtime_mode": mode or "persistent_kernel",
            "kernel_backend": backend or "jupyter_ipykernel_bridge",
        },
    }


def _build_session_notebook(
    task_id: str,
    worker_type: str,
    turn_records: list[dict],
    *,
    language: str = "python",
    runtime_mode: str = "persistent_kernel",
    kernel_backend: str = "",
    output_files: list[str] | None = None,
) -> dict:
    """Build a Jupyter notebook (nbformat 4) from session turn records."""
    import uuid as _uuid

    lang = str(language or "python").strip().lower()
    mode = str(runtime_mode or "").strip() or "persistent_kernel"
    backend = str(kernel_backend or "").strip()
    runtime_label = (
        "IRkernel persistent"
        if lang == "r" and mode == "persistent_kernel"
        else ("Rscript snapshot fallback" if lang == "r" else mode)
    )
    cells: list[dict] = []
    cells.append({
        "cell_type": "markdown",
        "id": _uuid.uuid4().hex[:8],
        "metadata": {},
        "source": [
            f"# {worker_type} - {task_id}\n",
            "*Generated by BioLab Session*\n\n",
            f"- Runtime: {runtime_label}\n",
            f"- Backend: {backend or 'unknown'}\n",
            "- Working directory: `/workspace/project_data`\n",
        ],
    })

    for i, turn in enumerate(turn_records):
        code = str(turn.get("code") or "").rstrip()
        if not code:
            continue
        title = str(turn.get("title") or f"Step {i + 1}")
        stdout = str(turn.get("stdout") or "").rstrip()
        stderr = str(turn.get("stderr") or "").rstrip()
        error = str(turn.get("error") or "").rstrip()
        tb = str(turn.get("traceback") or "").rstrip()
        status = str(turn.get("status") or "success").lower()
        turn_outputs = [
            str(item or "").strip()
            for item in (turn.get("output_files") or [])
            if str(item or "").strip()
        ]
        display_outputs = [
            str(item or "").strip()
            for item in (turn.get("display_outputs") or [])
            if str(item or "").strip()
        ]

        source_lines = [f"# {title}\n"] + [line + "\n" for line in code.splitlines()]
        if source_lines:
            source_lines[-1] = source_lines[-1].rstrip("\n")

        outputs: list[dict] = []
        if stdout:
            outputs.append({"output_type": "stream", "name": "stdout",
                            "text": stdout.splitlines(keepends=True)})
        if stderr:
            outputs.append({"output_type": "stream", "name": "stderr",
                            "text": stderr.splitlines(keepends=True)})
        if status == "error" and (error or tb):
            outputs.append({
                "output_type": "error",
                "ename": "Error",
                "evalue": error,
                "traceback": tb.splitlines(keepends=True) if tb else [error],
            })

        cells.append({
            "cell_type": "code",
            "execution_count": i + 1,
            "id": _uuid.uuid4().hex[:8],
            "metadata": {
                "biolab": {
                    "kind": "execution_turn",
                    "title": title,
                    "status": status,
                    "output_files": turn_outputs,
                    "display_outputs": display_outputs,
                }
            },
            "source": source_lines,
            "outputs": outputs,
        })
        if turn_outputs or display_outputs:
            listed_outputs = _merge_unique_paths(turn_outputs, display_outputs)
            cells.append({
                "cell_type": "markdown",
                "id": _uuid.uuid4().hex[:8],
                "metadata": {"biolab": {"kind": "step_outputs"}},
                "source": ["Outputs:\n"] + [f"- `{item}`\n" for item in listed_outputs],
            })

    final_outputs = [
        str(item or "").strip()
        for item in (output_files or [])
        if str(item or "").strip()
    ]
    if final_outputs:
        cells.append({
            "cell_type": "markdown",
            "id": _uuid.uuid4().hex[:8],
            "metadata": {"biolab": {"kind": "artifact_summary"}},
            "source": ["## Output Artifacts\n"] + [f"- `{item}`\n" for item in final_outputs],
        })

    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": _notebook_metadata_for_runtime(
            language=lang,
            runtime_mode=mode,
            kernel_backend=backend,
        ),
        "cells": cells,
    }


def _write_session_notebook(
    *,
    current_folder: str,
    node_logs_dir: str,
    rel_out_dir: str,
    task_id: str,
    worker_type: str,
    turn_records: list[dict[str, Any]],
    language: str,
    runtime_mode: str,
    kernel_backend: str,
    output_files: list[str] | None = None,
    final_artifact: bool = False,
) -> str | None:
    if not turn_records:
        return None
    del node_logs_dir, final_artifact
    safe_task_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("._-") or "task"
    notebook_output_dir = str(rel_out_dir or "").strip().replace("\\", "/").strip("/")
    if not notebook_output_dir:
        notebook_output_dir = f"outputs/{safe_task_id}"
    nb_path = os.path.join(current_folder, *notebook_output_dir.split("/"), "analysis_session.ipynb")
    nb_rel_path = os.path.relpath(nb_path, current_folder).replace(os.sep, "/")
    scientific_output_files = [
        str(item or "").strip()
        for item in (output_files or [])
        if str(item or "").strip().replace("\\", "/") != nb_rel_path
    ]
    notebook = _build_session_notebook(
        task_id=str(task_id or ""),
        worker_type=str(worker_type or ""),
        turn_records=turn_records,
        language=language,
        runtime_mode=runtime_mode,
        kernel_backend=kernel_backend,
        output_files=scientific_output_files,
    )
    os.makedirs(os.path.dirname(nb_path), exist_ok=True)
    tmp_path = f"{nb_path}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(notebook, ensure_ascii=False, indent=1))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, nb_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return nb_rel_path


def _load_session_notebook_turn_records(
    *,
    current_folder: str,
    rel_out_dir: str,
    task_id: str,
) -> list[dict[str, Any]]:
    safe_task_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("._-") or "task"
    notebook_output_dir = str(rel_out_dir or "").strip().replace("\\", "/").strip("/")
    if not notebook_output_dir:
        notebook_output_dir = f"outputs/{safe_task_id}"
    notebook_path = os.path.join(current_folder, *notebook_output_dir.split("/"), "analysis_session.ipynb")
    if not os.path.isfile(notebook_path):
        return []
    try:
        with open(notebook_path, "r", encoding="utf-8") as fh:
            notebook = json.load(fh)
    except Exception:
        return []

    records: list[dict[str, Any]] = []
    for cell in notebook.get("cells", []) if isinstance(notebook, dict) else []:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        source = cell.get("source")
        source_text = "".join(source) if isinstance(source, list) else str(source or "")
        source_lines = source_text.splitlines()
        metadata = cell.get("metadata") if isinstance(cell.get("metadata"), dict) else {}
        biolab_meta = metadata.get("biolab") if isinstance(metadata.get("biolab"), dict) else {}
        title = str(biolab_meta.get("title") or "").strip()
        if not title and source_lines and source_lines[0].startswith("# "):
            title = source_lines[0][2:].strip()
        code = "\n".join(source_lines[1:] if source_lines and source_lines[0].startswith("# ") else source_lines)
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        error = ""
        traceback_text = ""
        for output in cell.get("outputs", []) if isinstance(cell.get("outputs"), list) else []:
            if not isinstance(output, dict):
                continue
            output_type = str(output.get("output_type") or "")
            if output_type == "stream":
                text_value = output.get("text")
                rendered = "".join(text_value) if isinstance(text_value, list) else str(text_value or "")
                if str(output.get("name") or "") == "stderr":
                    stderr_parts.append(rendered)
                else:
                    stdout_parts.append(rendered)
            elif output_type == "error":
                error = str(output.get("evalue") or output.get("ename") or "").strip()
                traceback_value = output.get("traceback")
                traceback_text = (
                    "".join(traceback_value)
                    if isinstance(traceback_value, list)
                    else str(traceback_value or "")
                ).strip()
        records.append(
            {
                "title": title or f"Step {len(records) + 1}",
                "code": code,
                "stdout": "".join(stdout_parts).rstrip(),
                "stderr": "".join(stderr_parts).rstrip(),
                "error": error,
                "traceback": traceback_text,
                "status": str(biolab_meta.get("status") or ("error" if error else "success")).lower(),
                "output_files": [
                    str(item).strip()
                    for item in (biolab_meta.get("output_files") or [])
                    if str(item).strip()
                ],
                "display_outputs": [
                    str(item).strip()
                    for item in (biolab_meta.get("display_outputs") or [])
                    if str(item).strip()
                ],
            }
        )
    return records


def _write_task_result(
    *,
    current_folder: str,
    task_id: str,
    payload: dict[str, Any],
) -> None:
    result_path = task_result_path(current_folder, task_id)
    if not result_path:
        return
    tmp_path = f"{result_path}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, result_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _resolve_existing_project_folder(requested_folder: Any, default_data_dir: str) -> tuple[str | None, str, str | None]:
    default_abs = os.path.abspath(default_data_dir)
    os.makedirs(default_abs, exist_ok=True)
    if requested_folder is None:
        return default_abs, default_abs, None

    requested_raw = str(requested_folder).strip()
    if not requested_raw:
        return default_abs, default_abs, None

    candidates = [requested_raw]
    normalized = requested_raw.replace("\\", "/")
    if normalized != requested_raw:
        candidates.append(normalized)

    if len(requested_raw) > 2 and requested_raw[1] == ":":
        drive = requested_raw[0].lower()
        suffix = requested_raw[2:].replace("\\", "/")
        if suffix and not suffix.startswith("/"):
            suffix = "/" + suffix
        candidates.append(f"/mnt/{drive}{suffix}")

    checked: list[str] = []
    for candidate in candidates:
        if not candidate:
            continue
        checked.append(candidate)
        if os.path.exists(candidate):
            return os.path.abspath(candidate), requested_raw, None

    return None, requested_raw, f"Project folder not found: {requested_raw}. Checked: {checked}"


def _project_data_host_dir(project_folder: str) -> str:
    try:
        _, data_dir = resolve_project_data_dir(project_folder)
        return os.path.abspath(data_dir)
    except Exception:
        return os.path.abspath(project_folder)


def _relative_to_project_data(project_folder: str, abs_path: str) -> str | None:
    data_abs = _project_data_host_dir(project_folder)
    try:
        common = os.path.commonpath([os.path.abspath(abs_path), data_abs])
    except Exception:
        return None
    if common != data_abs:
        return None
    return os.path.relpath(os.path.abspath(abs_path), data_abs).replace("\\", "/").lstrip("./")


def _display_path_for_worker(project_folder: str, abs_path: str) -> str:
    """Render a host/backend path as the worker-container path.

    Backend paths such as /app/files/... are implementation details. Worker
    prompts should only expose paths the worker can use inside its container.
    """
    rel = _relative_to_project_data(project_folder, abs_path)
    if rel is not None:
        return "/workspace/project_data" + (f"/{rel}" if rel and rel != "." else "")
    text = str(abs_path or "").replace("\\", "/")
    if text.startswith("/workspace/project_data"):
        return text
    return "/workspace/project_data"


def _normalize_input_for_project(project_folder: str, raw_input: str) -> str:
    text = str(raw_input or "").strip()
    if not text:
        return ""
    normalized = text.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]

    if normalized.startswith("/workspace/project_data/"):
        normalized = normalized[len("/workspace/project_data/") :]
        return normalized.lstrip("/")

    if os.path.isabs(normalized) or _is_windows_abs_path(normalized):
        rel = _relative_to_project_data(project_folder, normalized)
        return rel if rel is not None else normalized

    project_name = os.path.basename(os.path.abspath(project_folder)).strip()
    if project_name:
        prefixes = [
            f"files/{project_name}/",
            f"./files/{project_name}/",
            f"/files/{project_name}/",
        ]
        low = normalized.lower()
        for pref in prefixes:
            pref_low = pref.lower().lstrip("./")
            if low.startswith(pref_low):
                return normalized[len(pref_low) :].lstrip("/")

    if normalized.startswith("project_data/"):
        return normalized[len("project_data/") :].lstrip("/")

    return normalized


def _resolve_input_status(project_folder: str, inputs: list[str]) -> list[dict[str, Any]]:
    status: list[dict[str, Any]] = []
    for raw in inputs:
        if not raw:
            continue
        normalized_input = _normalize_input_for_project(project_folder, raw)

        candidate_paths: list[str] = []
        seen: set[str] = set()

        def add_candidate(path_value: str):
            abs_path = os.path.abspath(path_value)
            if abs_path in seen:
                return
            seen.add(abs_path)
            candidate_paths.append(abs_path)

        project_data_dir = _project_data_host_dir(project_folder)
        if os.path.isabs(raw) or _is_windows_abs_path(raw):
            add_candidate(raw)
        else:
            add_candidate(os.path.join(project_data_dir, raw))
            add_candidate(os.path.join(project_folder, raw))

        if normalized_input:
            if os.path.isabs(normalized_input) or _is_windows_abs_path(normalized_input):
                add_candidate(normalized_input)
            else:
                add_candidate(os.path.join(project_data_dir, normalized_input))
                add_candidate(os.path.join(project_folder, normalized_input))

        exists = False
        resolved_abs = candidate_paths[0] if candidate_paths else os.path.abspath(os.path.join(project_data_dir, raw))
        for candidate in candidate_paths:
            if os.path.exists(candidate):
                exists = True
                resolved_abs = candidate
                break

        item_type = "missing"
        if exists and os.path.isdir(resolved_abs):
            item_type = "directory"
        elif exists:
            item_type = "file"
        status.append(
            {
                "input": raw,
                "normalized_input": normalized_input,
                "resolved_path": resolved_abs,
                "exists": exists,
                "type": item_type,
            }
        )
    return status


def _sanitize_code_filename(raw_filename: Any) -> str:
    name = os.path.basename(str(raw_filename or "script.py").strip())
    if not name:
        name = "script.py"
    if not name.lower().endswith((".py", ".r")):
        name = f"{name}.py"
    return name


def _normalize_output_files(raw_output_files: Any) -> list[str]:
    if not isinstance(raw_output_files, list):
        return []
    normalized: list[str] = []
    for item in raw_output_files:
        if not isinstance(item, str):
            continue
        value = item.strip().replace("\\", "/")
        if value:
            normalized.append(value)
    return normalized


def _normalize_worker_plan_payload(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise ValueError("worker plan must be a JSON object")
    normalized = dict(plan)
    install_items = normalized.get("install")
    if not isinstance(install_items, list):
        normalized["install"] = []
    else:
        fixed_install: list[dict[str, Any]] = []
        for item in install_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            fixed_install.append({
                "name": name,
                "language": item.get("language") if item.get("language") is not None else None,
                "version": item.get("version") if item.get("version") is not None else None,
            })
        normalized["install"] = fixed_install
    normalized["thought"] = str(normalized.get("thought") or "Executing task.").strip()
    normalized["code_filename"] = str(normalized.get("code_filename") or "analysis_task.py").strip()
    normalized["code"] = str(normalized.get("code") or "")
    normalized["output_files"] = _normalize_output_files(normalized.get("output_files", []))
    return normalized


def _extract_json_object_text(raw_text: str) -> str:
    text = str(raw_text or "").strip()
    fence_match = re.search(r"```(?:json)?\s*(?P<body>.*?)\s*```", text, re.IGNORECASE | re.DOTALL)
    if fence_match:
        text = str(fence_match.group("body") or "").strip()
    if text.startswith("{") and text.endswith("}"):
        return text

    start = text.find("{")
    if start < 0:
        return text
    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:idx + 1].strip()
    return text


def _parse_worker_plan_json(plan_str: str) -> dict[str, Any]:
    json_text = _extract_json_object_text(plan_str)
    parsed = json.loads(json_text)
    return _normalize_worker_plan_payload(parsed)


def _classify_error_hint(error_text: str | None) -> str:
    if not error_text:
        return "unknown"
    low = error_text.lower()
    if "no such file" in low or "not found" in low:
        return "input_or_path"
    if "is a directory" in low:
        return "file_directory_mismatch"
    if "module not found" in low or "importerror" in low:
        return "missing_dependency"
    if "permission denied" in low:
        return "permission"
    if "openai" in low and ("timeout" in low or "connection" in low):
        return "llm_network"
    if "json" in low and "parse" in low:
        return "llm_json"
    return "runtime"


def _is_r_kernel_startup_failure(exc: Exception) -> bool:
    """Return true only for failures that justify falling back to Rscript."""
    text = f"{type(exc).__name__}: {exc}".strip().lower()
    startup_markers = (
        "r irkernel is unavailable",
        "irkernel/jsonlite unavailable",
        "failed to start persistent execution server",
        "persistent r irkernel server stopped unexpectedly",
        "no such kernel",
        "kernel died before replying to kernel_info",
        "jupyter kernel dependencies",
    )
    return any(marker in text for marker in startup_markers)


def _is_persistent_execution_timeout(exc: Exception) -> bool:
    """Return true when a live persistent step exceeded its watchdog timeout."""
    text = f"{type(exc).__name__}: {exc}".strip().lower()
    timeout_markers = (
        "timed out waiting for persistent execution step",
        "timed out waiting for persistent r execution step",
    )
    return any(marker in text for marker in timeout_markers)


def _refresh_worker_container_if_stale(
    *,
    container_manager,
    container,
    worker_record,
    current_folder: str,
    specialist_instance=None,
):
    """Return a live task container, recreating one lost during a long run."""
    reload_fn = getattr(container, "reload", None)
    if not callable(reload_fn):
        # Lightweight unit-test doubles do not expose Docker lifecycle methods.
        return container, False

    stale = False
    try:
        reload_fn()
        status = str(getattr(container, "status", "") or "").strip().lower()
        stale = bool(status and status != "running")
    except Exception:
        stale = True
    if not stale:
        return container, False

    start_specialist = getattr(container_manager, "start_specialist_container", None)
    if specialist_instance is not None and callable(start_specialist):
        replacement = start_specialist(
            instance_id=str(getattr(specialist_instance, "instance_id", "") or ""),
            legacy_worker_id=int(getattr(worker_record, "id", 0) or 0),
            host_work_dir=current_folder,
            workspace_host_dir=str(getattr(specialist_instance, "workspace_path", "") or ""),
            custom_image_id=getattr(specialist_instance, "environment_version_id", None),
        )
    else:
        replacement = container_manager.start_worker_container(
            worker_db_id=int(getattr(worker_record, "id", 0) or 0),
            host_work_dir=current_folder,
            custom_image_id=getattr(worker_record, "docker_image_id", None),
        )
    if replacement is None:
        detail = str(getattr(container_manager, "last_worker_start_error", lambda: "")() or "").strip()
        if specialist_instance is not None:
            try:
                specialist_system.instances.update_runtime_state(
                    project_path=current_folder,
                    instance_id=str(getattr(specialist_instance, "instance_id", "") or ""),
                    status="error",
                    container_id=None,
                    last_error=detail or "Specialist container recovery failed",
                )
            except Exception:
                pass
        raise RuntimeError(
            "Worker container disappeared and automatic recovery failed."
            + (f" {detail}" if detail else "")
        )
    if specialist_instance is not None:
        try:
            specialist_system.instances.update_runtime_state(
                project_path=current_folder,
                instance_id=str(getattr(specialist_instance, "instance_id", "") or ""),
                status="running",
                container_id=str(getattr(replacement, "id", "") or "").strip() or None,
                last_error=None,
                mark_started=True,
            )
        except Exception:
            pass
    return replacement, True


def _format_worker_error_hint(error_hint: str) -> str:
    mapping = {
        "input_or_path": "Likely cause: input path or file resolution problem.",
        "file_directory_mismatch": "Likely cause: file/directory mismatch in generated code.",
        "missing_dependency": "Likely cause: missing dependency or import failure.",
        "permission": "Likely cause: permission issue when reading or writing files.",
        "llm_network": "Likely cause: model API/network connectivity issue.",
        "llm_json": "Likely cause: model returned invalid JSON/plan format.",
        "runtime": "Likely cause: runtime execution error in generated code.",
    }
    return mapping.get(str(error_hint or "").strip(), "Likely cause: runtime execution error.")


def _build_worker_chat_execution_message(
    *,
    status: str,
    instruction: str,
    strategy: str,
    detail_text: str,
    attempts: int,
    error_hint: str = "",
) -> str:
    instruction_text = str(instruction or "").strip()
    strategy_text = str(strategy or "").strip()
    detail = str(detail_text or "").strip()
    lines: list[str] = []
    if status == "success":
        lines.append("Task completed successfully.")
        if instruction_text:
            lines.append(f"Task: {instruction_text[:280]}")
        if strategy_text:
            lines.append(f"Approach: {strategy_text[:320]}")
        if detail:
            lines.append("Result:")
            lines.append(detail[:800])
    elif status == "needs_attention":
        lines.append("Execution finished, but the task goal needs attention after result review.")
        if instruction_text:
            lines.append(f"Task: {instruction_text[:280]}")
        if detail:
            lines.append("Reviewed result:")
            lines.append(detail[:1400])
    else:
        lines.append("Task failed.")
        if instruction_text:
            lines.append(f"Task: {instruction_text[:280]}")
        if strategy_text:
            lines.append(f"Last approach: {strategy_text[:320]}")
        if attempts > 0:
            lines.append(f"Attempts: {attempts}")
        if error_hint:
            lines.append(_format_worker_error_hint(error_hint))
        if detail:
            lines.append("Failure detail:")
            lines.append(detail[:1000])
    return "\n".join(lines).strip()


def _is_probable_input_path_literal(path_value: str) -> bool:
    candidate = str(path_value or "").strip().replace("\\", "/")
    if not candidate:
        return False
    lower = candidate.lower()
    if lower.startswith(("http://", "https://", "redis://", "mysql://", "postgres://")):
        return False
    return any(marker in lower for marker in _INPUT_PATH_MARKERS)


def _resolve_code_literal_to_host_path(runtime_folder: str, path_literal: str) -> str:
    literal = str(path_literal or "").strip().replace("\\", "/")
    if not literal:
        return ""
    if literal.startswith("/workspace/project_data/"):
        rel = literal[len("/workspace/project_data/"):]
        if rel.startswith("project_data/"):
            rel = rel[len("project_data/"):]
        # Compatibility for older generated paths like
        # /workspace/project_data/files/{project_name}/... when the current
        # mount already points at the project data directory.
        project_name = os.path.basename(os.path.abspath(runtime_folder)).strip()
        if project_name:
            project_prefix = f"files/{project_name}/"
            if rel.startswith(project_prefix):
                rel = rel[len(project_prefix):]
        return os.path.abspath(os.path.join(_project_data_host_dir(runtime_folder), rel))
    if os.path.isabs(literal) or _is_windows_abs_path(literal):
        return os.path.abspath(literal)
    return os.path.abspath(os.path.join(_project_data_host_dir(runtime_folder), literal))


def _collect_missing_input_paths_from_code(
    *,
    code: str,
    runtime_folder: str,
    output_dir: str,
    node_logs_rel_dir: str,
) -> list[dict[str, str]]:
    if not code or not runtime_folder:
        return []

    normalized_output_dir = str(output_dir or "").strip().replace("\\", "/").strip("/")
    normalized_logs_dir = str(node_logs_rel_dir or "").strip().replace("\\", "/").strip("/")
    missing: list[dict[str, str]] = []
    seen: set[str] = set()

    for match in _CODE_PATH_LITERAL_RE.finditer(code):
        literal = str(match.group("path") or "").strip()
        if not _is_probable_input_path_literal(literal):
            continue

        normalized_literal = literal.replace("\\", "/").lstrip("./")
        lower = normalized_literal.lower()
        if normalized_output_dir and lower.startswith(normalized_output_dir.lower()):
            continue
        if normalized_logs_dir and lower.startswith(normalized_logs_dir.lower()):
            continue
        if lower.startswith(("logs/", "outputs/")):
            continue

        resolved = _resolve_code_literal_to_host_path(runtime_folder, literal)
        if not resolved or os.path.exists(resolved):
            continue

        key = f"{literal}|{resolved}"
        if key in seen:
            continue
        seen.add(key)
        missing.append({"literal": literal, "resolved_path": resolved})

    return missing


def _rewrite_workspace_paths(code: str, runtime_folder: str) -> str:
    if not code or not runtime_folder:
        return code
    project_name = os.path.basename(os.path.abspath(runtime_folder)).strip()
    if not project_name:
        return code
    # Normalize accidental prefixes where /workspace/project_data already points to the project data directory.
    replacements = [
        (f"/workspace/project_data/project_data/files/{project_name}/", "/workspace/project_data/"),
        (f"/workspace/project_data/project_data/files/{project_name}", "/workspace/project_data"),
        ("/workspace/project_data/project_data/", "/workspace/project_data/"),
        (f"files/{project_name}/", ""),
    ]
    updated = code
    for old, new in replacements:
        updated = updated.replace(old, new)
    return updated


def _normalize_script_path_token(path_value: str) -> str:
    token = str(path_value or "").strip().replace("\\", "/")
    while token.startswith("./"):
        token = token[2:]
    if token.startswith("/workspace/project_data/"):
        token = token[len("/workspace/project_data/") :]
    return token.strip("/")


def _detect_wrapper_script_delegation(
    *,
    code: str,
    code_filename: str,
    node_logs_rel_dir: str,
) -> str | None:
    if not code:
        return None
    low = code.lower()
    has_exec_hint = any(
        marker in low
        for marker in (
            "subprocess.run",
            "subprocess.popen",
            "check_output(",
            "check_call(",
            "os.system(",
            "os.popen(",
            "python3",
            "python ",
            "rscript",
        )
    )
    if not has_exec_hint:
        return None

    current_script = _normalize_script_path_token(
        f"{node_logs_rel_dir}/{code_filename}" if node_logs_rel_dir else code_filename
    )
    current_basename = os.path.basename(current_script).lower()

    delegated: list[str] = []
    seen: set[str] = set()
    for match in _SCRIPT_PATH_LITERAL_RE.finditer(code):
        literal_raw = str(match.group("path") or "").strip()
        normalized = _normalize_script_path_token(literal_raw)
        if not normalized:
            continue
        lower_norm = normalized.lower()
        if lower_norm == current_script.lower():
            continue
        if os.path.basename(lower_norm) == current_basename:
            continue
        # Block wrapper behavior: generated runner delegating to existing node logs scripts.
        if lower_norm.startswith("logs/") or "/logs/" in lower_norm or "node_" in lower_norm:
            if literal_raw not in seen:
                seen.add(literal_raw)
                delegated.append(literal_raw)

    if not delegated:
        return None
    preview = ", ".join(delegated[:4])
    return (
        "Generated code delegates execution to existing script(s) instead of implementing task logic directly: "
        f"{preview}. "
        "Do NOT run existing ./logs/node_*/*.py scripts via subprocess; write the real analysis logic directly "
        f"in {code_filename} and execute only this generated file."
    )


def _normalize_package_language(raw_language: Any) -> str:
    lang = str(raw_language or "python").strip().lower()
    return "r" if lang == "r" else "python"


def _python_package_lookup_name(package_name: str) -> str:
    """Return the base distribution name for pip metadata/profile lookups."""
    clean_name = str(package_name or "").strip()
    for separator in ("===", "==", ">=", "<=", "~=", "!=", ">", "<"):
        if separator in clean_name:
            clean_name = clean_name.split(separator, 1)[0].strip()
            break
    if "[" in clean_name:
        clean_name = clean_name.split("[", 1)[0].strip()
    return clean_name


def _infer_python_package_version(package_name: str, explicit_version: Any = None) -> str | None:
    clean_version = str(explicit_version or "").strip()
    if clean_version:
        return clean_version
    clean_name = str(package_name or "").strip()
    if "===" in clean_name:
        return clean_name.split("===", 1)[1].strip() or None
    if "==" in clean_name:
        return clean_name.split("==", 1)[1].strip() or None
    return None


def _normalize_runtime_package_request(pkg: dict[str, Any]) -> dict[str, Any] | None:
    pkg_name = str((pkg or {}).get("name", "")).strip()
    if not pkg_name:
        return None
    lang = _normalize_package_language((pkg or {}).get("language"))
    version = str((pkg or {}).get("version") or "").strip() or None
    profile_name = pkg_name
    if lang == "python":
        profile_name = _python_package_lookup_name(pkg_name)
        version = _infer_python_package_version(pkg_name, version)
    return {
        "name": pkg_name,
        "profile_name": profile_name,
        "language": lang,
        "version": version,
    }


def _build_runtime_package_install_command(*, package_name: str, language: str, version: Any = None) -> str:
    clean_name = str(package_name or "").strip()
    lang = _normalize_package_language(language)
    if lang == "python":
        clean_version = str(version or "").strip()
        install_target = clean_name
        if clean_version and all(sep not in clean_name for sep in ("==", ">=", "<=", "~=", "!=", ">", "<")):
            install_target = f"{clean_name}=={clean_version}"
        return f"python3 -m pip install {shlex.quote(install_target)}"

    safe_pkg_name = clean_name.replace("'", "\\'")
    resolve_rscript = _build_rscript_resolver_shell()
    return (
        f"{resolve_rscript}; "
        "if [ -z \"$RSCRIPT\" ]; then echo 'Rscript not found; install not attempted' >&2; exit 127; fi; "
        f"\"$RSCRIPT\" -e \"install.packages('{safe_pkg_name}', repos='https://cloud.r-project.org')\""
    )


def _build_rscript_resolver_shell() -> str:
    candidates = [
        "Rscript",
        "/usr/bin/Rscript",
        "/usr/local/bin/Rscript",
        "/opt/conda/bin/Rscript",
        "/workspace/miniforge3/bin/Rscript",
        "/workspace/miniconda3/bin/Rscript",
    ]
    path_checks = " ".join(shlex.quote(path) for path in candidates[1:])
    return (
        "RSCRIPT=$(command -v Rscript 2>/dev/null || "
        f"for p in {path_checks}; do [ -x \"$p\" ] && {{ echo \"$p\"; break; }}; done)"
    )


def _runtime_package_install_authorized(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    raw = data.get("allow_runtime_package_install")
    if raw is None:
        raw = data.get("auto_install_packages")
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _execute_r_incremental_session_step(
    *,
    container_manager,
    container,
    project_folder: str,
    session_id: str,
    step_index: int,
    title: str,
    goal: str,
    code: str,
    runtime_prelude: str = "",
) -> dict[str, Any]:
    session_runtime_dir = execution_session_dir_path(project_folder, session_id)
    if not session_runtime_dir:
        session_runtime_dir = os.path.join(project_folder, ".biolab", "runtime", "execution")
    script_runtime_dir = os.path.join(session_runtime_dir, "runtime_scripts")
    os.makedirs(script_runtime_dir, exist_ok=True)
    safe_prefix = re.sub(r"[^\w\-]", "_", str(title or f"step_{step_index}"))[:60] or f"step_{step_index}"
    script_name = f"_r_cell_{int(step_index or 0):02d}_{safe_prefix}.R"
    wrapper_name = f"_run_r_cell_{int(step_index or 0):02d}_{safe_prefix}.R"
    script_path = os.path.join(script_runtime_dir, script_name)
    wrapper_path = os.path.join(script_runtime_dir, wrapper_name)
    script_rel_path = os.path.relpath(script_path, project_folder).replace(os.sep, "/")
    wrapper_rel_path = os.path.relpath(wrapper_path, project_folder).replace(os.sep, "/")
    state_path = os.path.join(session_runtime_dir, "_r_incremental_session.RData")
    state_rel_path = os.path.relpath(state_path, project_folder).replace(os.sep, "/")

    def _r_quote(value: str) -> str:
        return json.dumps(str(value or ""), ensure_ascii=False)

    wrapper_lines = [
        "options(warn = 1)",
        "setwd('/workspace/project_data')",
        f".biolab_state_path <- {_r_quote(state_rel_path)}",
        f".biolab_script_path <- {_r_quote(script_rel_path)}",
        f".biolab_title <- {_r_quote(str(title or '').replace(chr(10), ' '))}",
        f".biolab_goal <- {_r_quote(str(goal or '').replace(chr(10), ' ')[:300])}",
        f"cat('[BioLab R cell] Step {int(step_index or 0)}:', .biolab_title, '\\n')",
        "cat('[BioLab R cell] Goal:', .biolab_goal, '\\n')",
        "if (file.exists(.biolab_state_path)) {",
        "  tryCatch({ load(.biolab_state_path, envir = .GlobalEnv); cat('[BioLab R cell] Restored workspace:', .biolab_state_path, '\\n') }, error = function(e) { cat('[BioLab R cell] Workspace restore warning:', conditionMessage(e), '\\n') })",
        "}",
    ]
    clean_runtime_prelude = str(runtime_prelude or "").strip()
    if clean_runtime_prelude:
        # The prelude lives only in the temporary controller wrapper. The
        # confirmed cell remains byte-for-byte unchanged in its own script.
        wrapper_lines.extend(
            [
                "# Begin controller-injected runtime bindings.",
                clean_runtime_prelude,
                "# End controller-injected runtime bindings.",
            ]
        )
    wrapper_lines.extend(
        [
            "source(.biolab_script_path, local = .GlobalEnv, echo = FALSE)",
            "save.image(file = .biolab_state_path)",
            "cat('[BioLab R cell] Saved workspace:', .biolab_state_path, '\\n')",
            "cat('[BioLab R cell] Objects:', paste(ls(envir = .GlobalEnv), collapse = ', '), '\\n')",
            "",
        ]
    )
    wrapper_code = "\n".join(wrapper_lines)
    with open(script_path, "w", encoding="utf-8") as fh:
        fh.write(code)
    with open(wrapper_path, "w", encoding="utf-8") as fh:
        fh.write(wrapper_code)

    resolve_rscript = _build_rscript_resolver_shell()
    cmd = (
        "cd /workspace/project_data && "
        f"{resolve_rscript}; "
        "if [ -z \"$RSCRIPT\" ]; then echo 'Rscript not found' >&2; exit 127; fi; "
        f"\"$RSCRIPT\" {shlex.quote(wrapper_rel_path)} 2>&1"
    )
    try:
        exit_code, output = container_manager.exec_command(container, cmd)
    finally:
        for temporary_path in (script_path, wrapper_path):
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass
            except OSError as cleanup_err:
                log_warning("[Worker] Failed to remove temporary R runtime script:", cleanup_err)
    output_text = str(output or "")
    loaded_objects: list[str] = []
    if exit_code == 0:
        inspect_expr = (
            "if (file.exists(%s)) load(%s, envir=.GlobalEnv); "
            "cat(paste(setdiff(ls(envir=.GlobalEnv), c('.biolab_state_path', '.biolab_script_path')), collapse='\\n'))"
            % (_r_quote(state_rel_path), _r_quote(state_rel_path))
        )
        inspect_cmd = (
            "cd /workspace/project_data && "
            f"{resolve_rscript}; "
            "if [ -z \"$RSCRIPT\" ]; then exit 127; fi; "
            f"\"$RSCRIPT\" -e {shlex.quote(inspect_expr)} 2>/dev/null || true"
        )
        _, inspect_output = container_manager.exec_command(container, inspect_cmd)
        loaded_objects = [line.strip() for line in str(inspect_output or "").splitlines() if line.strip()]

    if exit_code != 0:
        return {
            "status": "error",
            "stdout": output_text,
            "stderr": "",
            "error": f"R cell exited with code {exit_code}",
            "traceback": output_text,
            "loaded_objects": loaded_objects,
            "objects": [],
            "display_outputs": [],
            "events": [
                {
                    "type": "step_failed",
                    "index": step_index,
                    "title": title,
                    "goal": goal,
                    "error": f"R cell exited with code {exit_code}",
                    "traceback": output_text,
                    "loaded_objects": loaded_objects,
                }
            ],
        }
    return {
        "status": "success",
        "stdout": output_text,
        "stderr": "",
        "error": "",
        "traceback": "",
        "loaded_objects": loaded_objects,
        "objects": [{"name": name, "type": "R object"} for name in loaded_objects[:50]],
        "display_outputs": [],
        "events": [
            {
                "type": "step_completed",
                "index": step_index,
                "title": title,
                "goal": goal,
                "loaded_objects": loaded_objects,
            }
        ],
    }


def _is_package_already_installed(*, container_manager, container, package_name: str, language: str) -> bool:
    pkg = str(package_name or "").strip()
    if not pkg:
        return False
    lang = _normalize_package_language(language)

    if lang == "python":
        pkg = _python_package_lookup_name(pkg)
        check_cmd = f"python3 -m pip show {shlex.quote(pkg)} >/dev/null 2>&1"
    else:
        safe_pkg = pkg.replace("'", "\\'")
        resolve_rscript = _build_rscript_resolver_shell()
        check_cmd = (
            f"{resolve_rscript}; "
            "if [ -z \"$RSCRIPT\" ]; then exit 127; fi; "
            f"\"$RSCRIPT\" -e \"if (!requireNamespace('{safe_pkg}', quietly=TRUE)) quit(status=1)\" >/dev/null 2>&1"
        )

    exit_code, _ = container_manager.exec_command(container, check_cmd)
    return exit_code == 0



def _completion_choice_text(completion: Any) -> str:
    try:
        choices = getattr(completion, "choices", None) or []
        if not choices:
            return ""
        first = choices[0]
        message = getattr(first, "message", None)
        if message is not None:
            content = getattr(message, "content", None)
            if content is not None:
                return str(content or "")
        delta = getattr(first, "delta", None)
        if delta is not None:
            content = getattr(delta, "content", None)
            if content is not None:
                return str(content or "")
    except Exception:
        return ""
    return ""


def _collect_completion_text(completion: Any, *, push_chunk: Callable[[str], None] | None = None) -> str:
    """Collect text from either an OpenAI stream iterator or a full response object.

    The Codex OAuth adapter internally streams Responses API but returns a
    SimpleNamespace full chat-completion-shaped response, even when callers pass
    stream=True. Older worker code assumed the return value itself was iterable,
    which raised ``'types.SimpleNamespace' object is not iterable``.
    """
    if completion is None:
        return ""
    if isinstance(completion, (str, bytes)):
        text = completion.decode("utf-8", errors="replace") if isinstance(completion, bytes) else completion
        if push_chunk and text:
            push_chunk(text)
        return text
    if not hasattr(completion, "__iter__"):
        text = _completion_choice_text(completion)
        if push_chunk and text:
            push_chunk(text)
        return text

    text = ""
    stream_buffer = ""
    last_push_time = time.time()
    for chunk in completion:
        delta = _completion_choice_text(chunk)
        if not delta:
            continue
        text += delta
        stream_buffer += delta
        now = time.time()
        if push_chunk and (now - last_push_time > 0.2 or len(stream_buffer) > 60):
            push_chunk(stream_buffer)
            stream_buffer = ""
            last_push_time = now
    if push_chunk and stream_buffer:
        push_chunk(stream_buffer)
    return text


def _parse_worker_json_response(response_text: str) -> dict[str, Any]:
    """Parse worker JSON, tolerating common Markdown fence wrapping only.

    Some models/providers still wrap JSON-schema responses in ```json fences,
    especially on the first streamed turn. Treat that as recoverable formatting
    noise, but let truly malformed JSON raise so the retry loop still catches it.
    """
    raw = str(response_text or "").strip()
    if not raw:
        raise ValueError("empty worker JSON response")

    candidates = [raw]
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines:
            fenced_body = "\n".join(lines[1:]).strip()
            if fenced_body.endswith("```"):
                fenced_body = fenced_body[:-3].strip()
            candidates.append(fenced_body)

    decoder = json.JSONDecoder()
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except Exception as exc:
            last_error = exc
        else:
            if not isinstance(parsed, dict):
                raise ValueError("worker JSON response must be an object")
            return parsed

        # Tolerate a short pre/postamble around an otherwise complete JSON
        # object, without attempting to repair broken JSON.
        for match in re.finditer(r"\{", candidate):
            try:
                parsed, end_idx = decoder.raw_decode(candidate[match.start():])
            except Exception as exc:
                last_error = exc
                continue
            trailing = candidate[match.start() + end_idx :].strip()
            if trailing and trailing != "```":
                continue
            if not isinstance(parsed, dict):
                raise ValueError("worker JSON response must be an object")
            return parsed

    if last_error:
        raise last_error
    raise ValueError("failed to parse worker JSON response")


def _create_worker_completion(client: OpenAI, *, model: str, messages: list[dict[str, str]], stream: bool):
    try:
        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=1,
            response_format={"type": "json_schema", "json_schema": _WORKER_PLAN_SCHEMA},
            stream=stream,
        )
    except Exception as e:
        log_warning("[Worker] json_schema response_format not supported, fallback to json_object:", e)
        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=1,
            response_format={"type": "json_object"},
            stream=stream,
        )


def _create_worker_incremental_completion(
    client: OpenAI,
    *,
    model: str,
    messages: list[dict[str, str]],
    stream: bool,
    prompt_cache_key: str = "",
    enable_prompt_cache: bool = False,
):
    cache_body = (
        {"prompt_cache_key": str(prompt_cache_key).strip()[:64]}
        if enable_prompt_cache and str(prompt_cache_key).strip()
        else None
    )
    try:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 1,
            "response_format": {"type": "json_schema", "json_schema": _WORKER_INCREMENTAL_STEP_SCHEMA},
            "stream": stream,
        }
        if cache_body:
            kwargs["extra_body"] = cache_body
        return client.chat.completions.create(
            **kwargs,
        )
    except Exception as e:
        log_warning("[Worker] incremental json_schema response_format not supported, fallback to json_object:", e)
    try:
        kwargs = {
            "model": model,
            "messages": messages,
            "temperature": 1,
            "response_format": {"type": "json_object"},
            "stream": stream,
        }
        if cache_body:
            kwargs["extra_body"] = cache_body
        return client.chat.completions.create(**kwargs)
    except Exception as e:
        if not cache_body:
            raise
        log_warning("[Worker] prompt cache key not supported, retrying without it:", e)
        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=1,
            response_format={"type": "json_object"},
            stream=stream,
        )


def _publish_plan_status(
    *,
    project_path: str,
    task_id: Any,
    status: str,
    output_files: list[str] | None = None,
    error_log: str | None = None,
    clear_error: bool = False,
    run_id: int | None = None,
    schedule_downstream: bool = True,
    extra_fields: dict[str, Any] | None = None,
) -> None:
    normalized_status = str(status or "").strip().lower()
    if output_files:
        output_files = existing_project_file_refs(project_path, output_files)
    append_outputs = False
    propagate_outputs = bool(output_files)
    if normalized_status == "running":
        output_files = []
        propagate_outputs = False
    elif normalized_status != "success":
        propagate_outputs = False

    bioflow_state_map = {
        "running": "RUNNING",
        "success": "SUCCEEDED",
        "error": "FAILED",
    }
    bioflow_state = bioflow_state_map.get(str(status).lower())

    try:
        from backend.services.biolab.project_flow_service import (
            publish_plan_update as _publish_plan_update,
        )

        plan_result = update_plan_node_runtime(
            project_path=project_path,
            node_id=task_id,
            status=status,
            output_files=output_files,
            append_outputs=append_outputs,
            propagate_outputs=propagate_outputs,
            error_log=error_log,
            clear_error=clear_error,
            extra_fields=extra_fields,
        )
        if plan_result.ok and plan_result.updated and plan_result.plan_data:
            try:
                _publish_plan_update(project_path, plan_result.plan_data)
            except Exception as pub_err:
                log_warning("[Worker][Plan] SSE publish failed:", pub_err)
        if bioflow_state:
            try:
                bioflow_result = report_bioflow_node_state_by_project(
                    None,
                    project_path=project_path,
                    node_id=str(task_id),
                    state=bioflow_state,
                    error_message=error_log,
                    outputs=output_files or [],
                    run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
                    schedule_downstream=bool(schedule_downstream),
                )
                if not bioflow_result.get("ok"):
                    log_warning("[Worker][BioFlow] Update failed:", bioflow_result.get("message"))
            except Exception as bioflow_err:
                log_warning("[Worker][BioFlow] Update error:", bioflow_err)
    except Exception as e:
        log_warning("[Worker][Plan] Update failed:", e)


def _run_completion_acceptance_gate(
    *,
    client: Any,
    ctx: dict[str, Any],
    final_answer: str,
    output_files: list[str],
) -> dict[str, Any]:
    """Verify deliverables against the verbatim source_request before completion.

    Reuses the executor's existing model client for the extra turn(s); the gate
    itself is fail-open and never blocks completion.
    """
    from backend.services.biolab.worker.acceptance_gate_service import run_acceptance_gate

    model = get_model_name_for_role(
        "worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")
    )

    def request_agent_turn(prompt: str) -> str:
        # Gate verdicts are one small JSON object; the worker-plan schema that
        # _create_worker_completion forces would break strict providers.
        completion = _create_acceptance_completion(
            client,
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": str(
                        ctx.get("incremental_base_prompt") or ctx.get("base_prompt") or ""
                    )[:24_000],
                },
                {"role": "user", "content": prompt},
            ],
        )
        return _collect_completion_text(completion)

    return run_acceptance_gate(
        source_request=str(ctx.get("source_request") or ""),
        instruction=str(ctx.get("instruction") or ""),
        project_path=str(ctx.get("current_folder") or ""),
        output_dir=str(ctx.get("output_dir") or ""),
        output_files=list(output_files or []),
        final_answer=str(final_answer or ""),
        request_agent_turn=request_agent_turn,
    )


def _create_acceptance_completion(client: OpenAI, *, model: str, messages: list[dict[str, str]]):
    # The gate replies with one small JSON object, not the worker plan schema.
    try:
        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=1,
            response_format={"type": "json_object"},
            stream=False,
        )
    except Exception as e:
        log_warning("[Acceptance Gate] json_object response_format not supported, fallback to plain:", e)
        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=1,
            stream=False,
        )


def run_tool_loop_acceptance_gate(
    *,
    source_request: str,
    instruction: str,
    project_path: str,
    output_dir: str,
    output_files: list[str],
    final_answer: str,
) -> dict[str, Any]:
    """Acceptance gate for the Tool Call loop execution path.

    The loop finalizes inside a background turn callback without a prepared
    worker context or client, so this resolves the same ``worker`` model route
    the loop itself runs on and performs the verification turn(s) as plain
    completions. Fail-open: an unresolvable route records ``status: error``
    and completion proceeds unchanged.
    """
    from backend.services.biolab.worker.acceptance_gate_service import (
        ACCEPTANCE_GATE_ENV,
        acceptance_gate_enabled,
        run_acceptance_gate,
    )

    clean_source_request = str(source_request or "").strip()
    if not clean_source_request:
        return {"status": "skipped", "detail": "No source_request on this action."}
    if not acceptance_gate_enabled():
        return {"status": "skipped", "detail": f"Disabled via {ACCEPTANCE_GATE_ENV}=0."}
    try:
        route = resolve_openai_route(
            "worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")
        )
        client = route.get("client")
        if client is None:
            raise RuntimeError("No usable LLM client is configured for the worker role")
        model = str(route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini")
    except Exception as exc:
        log_warning("[Acceptance Gate] No model route; completing as before:", exc)
        return {"status": "error", "detail": str(exc)[:300]}

    def request_agent_turn(prompt: str) -> str:
        completion = _create_acceptance_completion(
            client,
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are the Specialist who just executed this action through "
                        "the Tool Call loop. Verify your own deliverables."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
        )
        return _collect_completion_text(completion)

    return run_acceptance_gate(
        source_request=clean_source_request,
        instruction=str(instruction or ""),
        project_path=str(project_path or ""),
        output_dir=str(output_dir or ""),
        output_files=list(output_files or []),
        final_answer=str(final_answer or ""),
        request_agent_turn=request_agent_turn,
    )


def validate_worker_task_payload(data: dict[str, Any] | None) -> dict[str, Any]:
    payload = data or {}
    default_data_dir = os.path.join(PROJECT_ROOT, "files")

    instruction = (payload.get("instruction") or "").strip()
    worker_type = (payload.get("worker_type") or "").strip()
    inputs = _normalize_inputs(payload.get("inputs"))
    output_dir = _resolve_output_dir(payload.get("task_id"), payload.get("output_dir"))

    runtime_folder, stream_folder, resolve_error = _resolve_existing_project_folder(
        payload.get("current_folder"), default_data_dir
    )
    input_status = _resolve_input_status(runtime_folder or default_data_dir, inputs)
    missing_inputs = [item["input"] for item in input_status if item["type"] == "missing"]
    directory_inputs = [item["input"] for item in input_status if item["type"] == "directory"]

    issues: list[str] = []
    if not instruction:
        issues.append("instruction is required")
    if not worker_type:
        issues.append("worker_type is required")
    if resolve_error:
        issues.append(resolve_error)

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "runtime_folder": runtime_folder,
        "stream_folder": stream_folder,
        "output_dir": output_dir,
        "inputs": input_status,
        "missing_inputs": missing_inputs,
        "directory_inputs": directory_inputs,
    }


def prepare_worker_context(
    data,
    *,
    get_or_create_worker_record,
    fetch_metatext_context,
    container_manager,
    worker_memory,
):
    """Prepare worker execution context and fail fast on invalid input."""
    data = data or {}
    task_id = data.get("task_id")
    instruction = (data.get("instruction") or "").strip()
    worker_type = (data.get("worker_type") or "").strip()
    worker_name_input = data.get("worker_name")
    worker_id_input = data.get("worker_id")
    selected_roster_entry_id = str(data.get("selected_roster_entry_id") or "").strip()
    inputs = _normalize_inputs(data.get("inputs"))
    expected_outputs = _normalize_output_files(data.get("expected_outputs", []))
    completion_criteria = [
        str(item).strip()
        for item in list(data.get("completion_criteria") or [])[:30]
        if str(item).strip()
    ]
    output_dir = _sanitize_relative_output_dir(data.get("output_dir"))
    output_dir = _resolve_output_dir(task_id, output_dir)
    execution_mode = str(data.get("execution_mode") or "auto").strip().lower()
    if execution_mode not in {"auto", "manual"}:
        execution_mode = "auto"
    run_id_raw = data.get("run_id")
    try:
        run_id = int(run_id_raw or 0)
    except (TypeError, ValueError):
        run_id = 0
    if run_id <= 0:
        run_id = None
    persona_prompt = data.get("persona_prompt", "You are a helpful assistant.")

    default_data_dir = os.path.join(PROJECT_ROOT, "files")

    if not instruction:
        return None, "Missing instruction"
    if not worker_type:
        return None, "Missing worker_type"

    runtime_folder, stream_folder, resolve_error = _resolve_existing_project_folder(
        data.get("current_folder"), default_data_dir
    )
    if resolve_error or not runtime_folder:
        return None, resolve_error or "Unable to resolve project folder"
    history_folder_key = data.get("history_folder_key")
    if isinstance(history_folder_key, str) and history_folder_key.strip():
        stream_folder = history_folder_key.strip()

    host_output_dir = os.path.join(runtime_folder, output_dir)
    os.makedirs(host_output_dir, exist_ok=True)
    container_output_dir = f"/workspace/project_data/{output_dir}"
    node_logs_rel_dir = f"logs/{_sanitize_node_dir_name(task_id)}"
    node_logs_dir = os.path.join(runtime_folder, *node_logs_rel_dir.split("/"))
    node_logs_container_dir = f"/workspace/project_data/{node_logs_rel_dir}"

    if worker_id_input is None or str(worker_id_input).strip() in {"", "0"}:
        if _should_scope_worker_name(worker_name_input, worker_type):
            worker_name_input = resolve_worker_name_for_project(
                worker_type=worker_type,
                worker_name=worker_name_input,
                worker_id=worker_id_input,
                project_path=runtime_folder,
            )

    worker_record, _, binding_source = get_or_create_worker_record(
        worker_type,
        worker_name_input,
        persona_prompt,
        worker_id_input,
        current_folder=runtime_folder,
        roster_entry_id=selected_roster_entry_id or None,
        task_id=str(task_id or "").strip() or None,
    )

    specialist_instance = None
    gateway_binding = (
        data.get("_gateway_binding_decision")
        if isinstance(data.get("_gateway_binding_decision"), dict)
        else {}
    )
    gateway_instance_id = str(
        gateway_binding.get("specialist_instance_id")
        or data.get("specialist_instance_id")
        or ""
    ).strip()
    if gateway_instance_id:
        try:
            specialist_instance = specialist_system.get_instance(
                project_path=runtime_folder,
                instance_id=gateway_instance_id,
            )
        except Exception as gateway_binding_err:
            return None, (
                "Gateway selected an unavailable Specialist instance: "
                f"{gateway_instance_id} ({gateway_binding_err})"
            )
        expected_profile_id = str(
            gateway_binding.get("specialist_profile_id")
            or data.get("specialist_profile_id")
            or ""
        ).strip()
        if expected_profile_id and specialist_instance.profile_id != expected_profile_id:
            return None, "Gateway Specialist profile does not match the selected instance"
        selected_roster_entry_id = str(
            gateway_binding.get("roster_entry_id")
            or getattr(specialist_instance, "roster_entry_id", "")
            or selected_roster_entry_id
        ).strip()
    else:
        try:
            specialist_instance = ensure_legacy_worker_project_instance(
                project_path=runtime_folder,
                worker_record=worker_record,
                roster_entry_id=selected_roster_entry_id or None,
                task_id=str(task_id or "").strip() or None,
            )
            selected_roster_entry_id = str(
                getattr(specialist_instance, "roster_entry_id", "")
                or selected_roster_entry_id
            ).strip()
        except Exception as specialist_err:
            # Compatibility fallback for legacy/test workers that are not present in
            # the canonical registry. Real registered workers use Specialist runtime.
            log_warning(
                "[Specialist] Failed to resolve project instance; using legacy Worker runtime:",
                specialist_err,
            )
    if specialist_instance is not None:
        persona_prompt = (
            str(getattr(specialist_instance, "persona_prompt", "") or "").strip()
            or persona_prompt
        )

    start_specialist = getattr(container_manager, "start_specialist_container", None)
    if specialist_instance is not None and callable(start_specialist):
        log_info(
            "[Specialist] Starting/reusing instance container:",
            f"instance_id={specialist_instance.instance_id}",
            f"profile_id={specialist_instance.profile_id}",
            f"worker_db_id={worker_record.id}",
            f"host_dir={runtime_folder}",
            f"image={specialist_instance.environment_version_id or 'default'}",
        )
        try:
            runtime_adapter = LegacyWorkerRuntimeAdapter(
                specialist_system.instances,
                container_manager=container_manager,
            )
            specialist_instance, container = runtime_adapter.start_with_container(
                project_path=runtime_folder,
                instance_id=specialist_instance.instance_id,
            )
        except Exception as specialist_start_err:
            return None, str(specialist_start_err)
    else:
        log_info(
            "[Worker] Starting/reusing container:",
            f"worker_db_id={worker_record.id}",
            f"host_dir={runtime_folder}",
            f"image={worker_record.docker_image_id or 'default'}",
        )
        container = container_manager.start_worker_container(
            worker_db_id=worker_record.id,
            host_work_dir=runtime_folder,
            custom_image_id=worker_record.docker_image_id,
        )
    if not container:
        return None, "Failed to start container"

    execution_session_cfg = get_worker_execution_session_settings()
    execution_session_mode = _normalize_execution_session_mode(
        data.get("execution_session_mode"),
        str(execution_session_cfg.get("default_mode") or "classic"),
    )
    execution_session_language = _resolve_execution_session_language(
        data,
        worker_type=worker_type,
        persona_prompt=persona_prompt,
        instruction=instruction,
    )
    # Force incremental session mode for notebook-style worker runs. Python uses a
    # persistent kernel; R prefers persistent IRkernel and falls back to Rscript snapshot.
    if execution_session_language in {"python", "r"} and bool(execution_session_cfg.get("enabled", False)):
        execution_session_mode = "session"
    execution_session = None
    execution_session_summary = None
    execution_session_runtime_block = ""
    execution_session_loaded_objects: list[str] = []
    execution_kernel_backend = "jupyter_ipykernel_bridge" if execution_session_language == "python" else "rscript_snapshot"
    execution_runtime_mode = "persistent_kernel" if execution_session_language == "python" else "rscript_snapshot"
    if (
        bool(execution_session_cfg.get("enabled", False))
        and execution_session_mode == "session"
        and execution_session_language in {"python", "r"}
        and (
            bool(execution_session_cfg.get("python_enabled", True))
            if execution_session_language == "python"
            else bool(execution_session_cfg.get("r_enabled", True))
        )
    ):
        try:
            execution_session = create_or_resume_execution_session(
                runtime_folder,
                worker_id=int(getattr(worker_record, "id", 0) or 0),
                specialist_instance_id=(
                    str(getattr(specialist_instance, "instance_id", "") or "").strip() or None
                ),
                worker_type=worker_type,
                language=execution_session_language,
                task_id=str(task_id or "").strip() or None,
                container_id=str(getattr(container, "id", "") or "").strip() or None,
                container=container,
                metadata={
                    "binding_source": str(binding_source or "").strip() or None,
                    "roster_entry_id": selected_roster_entry_id or None,
                    "specialist_profile_id": (
                        str(getattr(specialist_instance, "profile_id", "") or "").strip() or None
                    ),
                    "specialist_instance_id": (
                        str(getattr(specialist_instance, "instance_id", "") or "").strip() or None
                    ),
                    "output_dir": output_dir,
                },
                allow_resume=bool(execution_session_cfg.get("allow_resume", True)),
                preferred_session_id=(
                    str(data.get("execution_session_id") or "").strip() or None
                ),
                session_protocol=(
                    EXECUTION_ACTION_SESSION_PROTOCOL
                    if isinstance(data.get("_confirmed_execution_action"), dict)
                    or str(data.get("_session_action_id") or "").strip()
                    else LEGACY_TASK_SESSION_PROTOCOL
                ),
            )
            session_id = str(execution_session.get("session_id") or "").strip()
            runtime_server = {}
            if execution_session_language == "r":
                try:
                    kernel_caps = get_worker_kernel_capabilities(container)
                    r_caps = kernel_caps.get("r") if isinstance(kernel_caps, dict) else {}
                    if isinstance(r_caps, dict) and bool(r_caps.get("available")):
                        execution_kernel_backend = "jupyter_irkernel_bridge"
                        execution_runtime_mode = "persistent_kernel"
                    else:
                        execution_kernel_backend = "rscript_snapshot"
                        execution_runtime_mode = "rscript_snapshot"
                except Exception as caps_err:
                    log_warning("[ExecutionSession] Failed to probe R kernel capabilities:", caps_err)
                    execution_kernel_backend = "rscript_snapshot"
                    execution_runtime_mode = "rscript_snapshot"
            if execution_session_language == "python":
                runtime_server = get_python_execution_server_status(
                    runtime_folder,
                    session_id,
                    container=container,
                )
                if runtime_server.get("pid") and runtime_server.get("alive") is False:
                    log_warning(
                        "[ExecutionSession] Detected stale persistent server metadata, restarting session:",
                        f"session_id={session_id}",
                        f"pid={runtime_server.get('pid')}",
                    )
                    execution_session = restart_execution_session(
                        runtime_folder,
                        session_id,
                        reason="stale persistent runtime server recovered before execution",
                    )
                    runtime_server = get_python_execution_server_status(
                        runtime_folder,
                        session_id,
                        container=container,
                    )
            try:
                update_execution_session_kernel_state(
                    runtime_folder,
                    session_id,
                    working_dir="/workspace/project_data",
                    status="ready",
                    metadata={
                        "container_id": str(getattr(container, "id", "") or "").strip() or None,
                        "output_dir": output_dir,
                        "kernel_backend": execution_kernel_backend,
                        "runtime_mode": execution_runtime_mode,
                        "kernel_name": "ir" if execution_kernel_backend == "jupyter_irkernel_bridge" else ("python3" if execution_session_language == "python" else None),
                    },
                )
            except Exception as kernel_state_err:
                log_warning("[ExecutionSession] Failed to update kernel state:", kernel_state_err)
            execution_session_summary = build_execution_session_summary(
                runtime_folder,
                session_id,
            )
            try:
                kernel_state = get_execution_session_kernel_state(
                    runtime_folder,
                    session_id,
                )
                loaded_objects = [
                    str(item).strip()
                    for item in (kernel_state.get("loaded_objects") or [])
                    if str(item).strip()
                ]
                execution_session_loaded_objects = loaded_objects
                loaded_block = ", ".join(loaded_objects[:20]) if loaded_objects else "none"
                last_completed = str(
                    (execution_session_summary or {}).get("last_completed_planned_step", {}).get("title")
                    or (execution_session_summary or {}).get("last_step", {}).get("title")
                    or ""
                ).strip()
                last_failed = str(
                    (execution_session_summary or {}).get("last_failed_planned_step", {}).get("title")
                    or ""
                ).strip()
                resume_recommended = str(
                    (execution_session_summary or {}).get("resume_recommended_step", {}).get("title")
                    or ""
                ).strip()
                runtime_server_state = (
                    ("persistent IRkernel" if execution_kernel_backend == "jupyter_irkernel_bridge" else "Rscript snapshot fallback")
                    if execution_session_language == "r"
                    else (
                        "alive"
                        if runtime_server.get("alive") is True
                        else ("missing" if runtime_server.get("alive") is False else "unknown")
                    )
                )
                runtime_contract_line = (
                    "- R runtime contract: this is a persistent IRkernel; variables/libraries/loaded objects persist across cells, but project_root, out_dir, log_dir, and task_id are reset by the controller before every cell. Verify current task paths before writing outputs.\n"
                    if execution_session_language == "r" and execution_kernel_backend == "jupyter_irkernel_bridge"
                    else (
                        "- R runtime contract: this is Rscript snapshot fallback; workspace is restored from .RData before each cell, so keep cells robust but avoid redundant path setup when variables already exist.\n"
                        if execution_session_language == "r"
                        else "- Python runtime contract: this is a persistent ipykernel; variables/libraries/loaded objects persist across cells.\n"
                    )
                )
                execution_session_runtime_block = (
                    "\n[Execution Session Runtime]\n"
                    f"- Session ID: {session_id}\n"
                    f"- Status: {str((execution_session_summary or {}).get('status') or 'idle')}\n"
                    f"- Kernel backend: {execution_kernel_backend}\n"
                    f"- Runtime mode: {execution_runtime_mode}\n"
                    f"- Persistent server: {runtime_server_state}\n"
                    f"- Loaded objects already available in runtime: {loaded_block}\n"
                    f"- Last completed step: {last_completed or 'none'}\n"
                    f"- Last failed step: {last_failed or 'none'}\n"
                    f"- Recommended resume step: {resume_recommended or 'none'}\n"
                    f"{runtime_contract_line}"
                    "- If those objects are still sufficient, generate only the next needed step code instead of reloading everything.\n"
                    "- Do not regenerate already completed earlier steps unless the runtime objects are missing or corrupted.\n"
                )
            except Exception as runtime_ctx_err:
                log_warning("[ExecutionSession] Failed to build runtime context block:", runtime_ctx_err)
        except Exception as execution_session_err:
            log_warning("[ExecutionSession] Failed to create or resume session:", execution_session_err)
            execution_session = None
            execution_session_summary = None
            execution_session_loaded_objects = []

    # Import transferable memory from worker image snapshot (best-effort).
    try:
        memory_bundle = container_manager.read_worker_memory_bundle(container)
        if isinstance(memory_bundle, dict):
            imported = import_worker_memory_bundle(
                worker_db_id=worker_record.id,
                bundle=memory_bundle,
                source="image_import",
            )
            if imported.get("packages", 0) or imported.get("local_skills", 0):
                log_info(
                    "[Worker][MemoryBundle] imported",
                    f"packages={imported.get('packages', 0)}",
                    f"local_skills={imported.get('local_skills', 0)}",
                )
    except Exception as import_err:
        log_warning("[Worker][MemoryBundle] import failed:", import_err)

    # 首次扫描容器基础包（幂等，每个 worker+container 只跑一次）
    try:
        _sync_container_base_packages(
            worker_db_id=worker_record.id,
            container=container,
            container_manager=container_manager,
        )
    except Exception as scan_err:
        log_warning("[Worker][BaseScan] failed:", scan_err)

    try:
        ensure_plan_worker_binding(
            project_path=runtime_folder,
            worker_type=worker_type,
            worker_record=worker_record,
            persona_prompt=persona_prompt,
            binding_source=binding_source,
            roster_entry_id=selected_roster_entry_id or None,
            task_id=str(task_id or "").strip() or None,
        )
    except Exception as bind_err:
        log_warning("[Worker][Binding] failed to persist project roster:", bind_err)

    # Mark plan node running best-effort.
    if task_id:
        try:
            _publish_plan_status(
                project_path=runtime_folder,
                task_id=task_id,
                status="running",
                clear_error=True,
                run_id=run_id,
                schedule_downstream=(execution_mode != "manual"),
            )
        except Exception as e:
            log_warning("[Worker] Failed to report running state:", e)

    try:
        worker_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
    except Exception as e:
        return None, f"AI route unavailable for worker: {e}"
    if not worker_route.get("has_api_key"):
        return None, "AI provider for worker is not configured with an API key."

    client = worker_route["client"]

    input_status = _resolve_input_status(runtime_folder, inputs)
    missing_inputs = [item["input"] for item in input_status if item["type"] == "missing"]
    normalized_inputs: list[str] = []
    for item in input_status:
        preferred = str(item.get("normalized_input") or item.get("input") or "").strip()
        if not preferred:
            continue
        if preferred not in normalized_inputs:
            normalized_inputs.append(preferred)
    input_status_lines = "\n".join(
        f"- {item['input']} | normalized={item.get('normalized_input') or item['input']} -> {item['type']} ({_display_path_for_worker(runtime_folder, item['resolved_path'])})"
        for item in input_status
    ) or "- none"
    resolved_input_manifest = data.get("resolved_input_manifest")
    if isinstance(resolved_input_manifest, dict):
        input_manifest_text = json.dumps(resolved_input_manifest, ensure_ascii=False, indent=2)[:12_000]
    else:
        input_manifest_text = "none"

    memory_cfg = get_biolab_memory_settings()
    memory_global_cfg = memory_cfg.get("global_policy", {}) if isinstance(memory_cfg, dict) else {}
    worker_long_cfg = memory_cfg.get("long_term", {}).get("worker", {}) if isinstance(memory_cfg, dict) else {}
    memory_system_enabled = bool(memory_global_cfg.get("enable_memory_system", True))
    worker_memory_results = max(0, int(worker_long_cfg.get("search_results", 2)))
    if memory_system_enabled and bool(worker_long_cfg.get("search_enabled", True)) and worker_memory_results > 0:
        past_experiences = worker_memory.recall(
            instruction,
            worker_record.worker_name,
            project_path=runtime_folder,
            n_results=worker_memory_results,
            specialist_instance_id=(
                str(getattr(specialist_instance, "instance_id", "") or "").strip()
                or None
            ),
            specialist_profile_id=(
                str(getattr(specialist_instance, "profile_id", "") or "").strip()
                or None
            ),
        )
    else:
        past_experiences = ""
    rag_context = f"\n[Memory of Past Success]:\n{past_experiences}\n" if past_experiences else ""
    _profile_base_pkg_block, _profile_notable_pkg_block = build_package_context_blocks(
        worker_db_id=worker_record.id
    )
    if specialist_instance is not None:
        _base_pkg_block, _notable_pkg_block = (
            specialist_instance_context.build_package_context_blocks(
                specialist_instance,
                profile_base_block=_profile_base_pkg_block,
            )
        )
    else:
        _base_pkg_block, _notable_pkg_block = (
            _profile_base_pkg_block,
            _profile_notable_pkg_block,
        )
    package_context_block = ""
    if _base_pkg_block or _notable_pkg_block:
        parts = [b for b in [_base_pkg_block, _notable_pkg_block] if b]
        package_context_block = "\n" + "\n\n".join(parts) + "\n"
    repo_skill_cfg = get_worker_repo_skill_defaults_settings()
    if not bool(repo_skill_cfg.get("include_local_skills_in_execution", True)):
        worker_reference_skill_records = []
    elif specialist_instance is not None:
        worker_reference_skill_records = (
            specialist_instance_context.select_reference_skill_records(
                specialist_instance
            )
        )
    else:
        worker_reference_skill_records = select_worker_reference_skill_records(
            worker_id=worker_record.id
        )
    worker_skill_playbook = (
        "# Worker Reference Skills\n\n"
        + "\n\n".join(
            str(record.get("reference_section_text") or "").strip()
            for record in worker_reference_skill_records
            if str(record.get("reference_section_text") or "").strip()
        )
        if worker_reference_skill_records
        else ""
    )
    worker_skill_block = f"\n[Worker Reference Skills]:\n{worker_skill_playbook}\n" if worker_skill_playbook else ""
    try:
        tool_notes_text = read_tool_notes(worker_db_id=worker_record.id).strip()
    except Exception as tool_notes_err:
        log_warning("[Worker] Failed to load tool notes:", tool_notes_err)
        tool_notes_text = ""
    if len(tool_notes_text) > 5000:
        tool_notes_text = tool_notes_text[:5000].rstrip() + "\n... [truncated]"
    tool_notes_block = f"\n[Tool Notes / Environment Notes]:\n{tool_notes_text}\n" if tool_notes_text else ""
    file_notes_context_str = fetch_metatext_context(runtime_folder, inputs)
    memory_context_info = {
        "rag": bool(past_experiences),
        "package_context_lines": int(len(package_context_block.splitlines()) if package_context_block else 0),
        "skills": (
            len(worker_reference_skill_records)
            if specialist_instance is not None
            else int(count_worker_local_skills(worker_record.id))
        ),
        "tool_notes": bool(tool_notes_text),
    }
    specialist_project_map_context = str(
        data.get("specialist_project_map_context") or ""
    ).strip()
    specialist_project_map_block = (
        f"\n[Project Map for This Worker]:\n{specialist_project_map_context}\n"
        if specialist_project_map_context
        else ""
    )
    # The planner's rewritten instruction can drop verbatim constraints (answer
    # options, thresholds, output format); the original request stays authoritative.
    source_request = str(data.get("source_request") or "").strip()[:8000]
    source_request_block = (
        "\n=== ORIGINAL REQUEST (verbatim; authoritative for constraints, answer options, and output format) ===\n"
        f"{source_request}\n"
        "=== END ORIGINAL REQUEST ===\n"
    ) if source_request else ""

    base_prompt = f"""
    [User Instruction]: {instruction}
    [Input Files]: {normalized_inputs if normalized_inputs else inputs}
    [Project Data Root]: /workspace/project_data
    [Output Dir]: {container_output_dir}
    [Task ID]: {task_id or "task"}
    [Expected Outputs]: {expected_outputs if expected_outputs else "none declared"}
    [Runtime Contract]:
    - Reuse the saved worker runtime and its existing package environment first.
    - Do not install R, Python, system packages, or analysis libraries during a normal task-card Run.
    - If you need R, prefer resolved Rscript paths such as /opt/conda/bin/Rscript when available; do not assume bare `R` or `Rscript` is on PATH.
    - If a dependency appears unavailable, write diagnostics and fail clearly rather than installing it. Package installation belongs to explicit Package Manager / Train actions.
    [Input Resolution]:
    {input_status_lines}
    [Task Input Contract]:
    {input_manifest_text}
    [Missing Inputs]: {missing_inputs if missing_inputs else "none"}

    [Available Data Info]:
    {file_notes_context_str}

    IMPORTANT GUIDELINES:
    1. Check inputs using `os.path.exists()` before reading.
    1a. Use only `/workspace/project_data` paths in code and replies. Do NOT use or mention backend/internal absolute paths.
    2. If an input path is a directory, process directory contents instead of opening it as a file.
    3. Save ALL outputs to `{container_output_dir}`.
    4. Return output file paths relative to /workspace/project_data in `output_files`.
    5. On fatal errors use `raise` or `sys.exit(1)`.
    6. Do NOT create step scripts, backup files, or execution-log files. The controller records code, stdout, stderr, and errors in the task's single `analysis_session.ipynb`.
    7. Do NOT call existing scripts under `./logs/node_*` via subprocess; implement the analysis logic directly in the returned code block.
    8. Do NOT mention or cite internal memory/context sources (MEMORY.md notes, past runs, package lists, RAG, etc.) in your output. Use them silently.
    9. [Execution Session Mode]: {execution_session_mode}
    10. If execution session mode is `session`, the controller may ask either for a single next step or for a short step plan. Follow the requested JSON schema exactly.
    11. In session mode, each generated code block must be able to run inside the same Python runtime and may reuse variables created by earlier steps.
    12. In session mode, keep each block focused and self-contained: prefer `load data`, `compute QC`, `plot/save outputs` style blocks rather than one giant script.
    13. If the execution session already has loaded objects and a recommended resume step, do not regenerate already completed earlier steps unless the runtime state is missing or invalid.
    14. In a confirmed frozen notebook, the controller defines `task_id`, `action_id`, `project_root`, `out_dir`, and `log_dir` before every Python or R cell. Write task artifacts through `out_dir` (and diagnostics through `log_dir`) instead of hardcoding an output root or redefining these bindings.
    15. In the final response, report only the task-level result: the task question, one-sentence task answer, key observations, evidence, limitations, and produced artifacts. Leave project-level finding decisions to a separate project review. If the task is operational or preparatory, say exactly that it is a technical prerequisite.

    {source_request_block}
    [Persona]: {persona_prompt}
    {specialist_project_map_block}
    {rag_context}
    {package_context_block}
    {worker_skill_block}
    {tool_notes_block}
    {execution_session_runtime_block}
    """
    incremental_base_prompt = f"""
    [Task Contract]
    - Instruction: {instruction}
    {source_request_block}
    - Inputs: {normalized_inputs if normalized_inputs else inputs}
    - Project root: /workspace/project_data
    - Output dir: {container_output_dir}
    - Task ID: {task_id or "task"}
    - Expected outputs: {expected_outputs if expected_outputs else "none declared"}
    - Missing inputs: {missing_inputs if missing_inputs else "none"}

    [Resolved Inputs]
    {input_status_lines[:4000]}

    [Input Manifest]
    {input_manifest_text[:6000]}

    [Available Data Notes]
    {str(file_notes_context_str or "")[:2500]}

    [Execution Rules]
    1. Reuse the saved runtime and loaded objects; never install packages during a normal Run.
    2. Use only /workspace/project_data paths. Check inputs before reading and process directories as directories.
    3. Save every artifact under {container_output_dir}; output_files must contain only newly created real relative file paths.
    4. Do not create scripts, backups, or execution logs; the controller maintains analysis_session.ipynb.
    5. Use short cells or a deterministic 2-3 cell batch. Stop at decision boundaries, errors, schema changes, or scientific results that need interpretation.
    6. Do not repeat completed cells when the current runtime/checkpoint is sufficient.
    7. Final output is task-level only: direct answer, key observations, evidence, limitations, artifacts. Leave project-level finding decisions to a separate project review.
    8. Operational/preparatory work must be identified as a technical prerequisite.
    9. Frozen notebook cells may use the controller-defined `task_id`, `action_id`, `project_root`, `out_dir`, and `log_dir`; write all generated files through `out_dir` or its `log_dir` child.

    [Persona]
    {str(persona_prompt or "")[:1500]}

    [Project Map for This Worker]
    {specialist_project_map_context[:5000] or "(not available)"}

    [Relevant Past Experience]
    {str(past_experiences or "")[:1500]}

    [Notable Runtime Packages]
    {str(_notable_pkg_block or "")[:2500]}

    [Relevant Worker Skills]
    {str(worker_skill_playbook or "")[:2500]}

    [Environment Notes]
    {str(tool_notes_text or "")[:1500]}
    {str(execution_session_runtime_block or "")[:2500]}
    """

    return {
        "task_id": task_id,
        "instruction": instruction,
        "source_request": source_request,
        "worker_type": worker_type,
        "selected_roster_entry_id": selected_roster_entry_id or None,
        "inputs": (normalized_inputs if normalized_inputs else inputs),
        "expected_outputs": expected_outputs,
        "completion_criteria": completion_criteria,
        "execution_action_id": str(data.get("_session_action_id") or "").strip(),
        "current_folder": runtime_folder,
        "stream_folder": stream_folder or runtime_folder,
        "plan_project_path": runtime_folder,
        "input_status": input_status,
        "resolved_input_manifest": resolved_input_manifest if isinstance(resolved_input_manifest, dict) else None,
        "missing_inputs": missing_inputs,
        "output_dir": output_dir,
        "container_output_dir": container_output_dir,
        "node_logs_dir": node_logs_dir,
        "node_logs_rel_dir": node_logs_rel_dir,
        "node_logs_container_dir": node_logs_container_dir,
        "worker_record": worker_record,
        "specialist_instance": specialist_instance,
        "specialist_profile_id": (
            str(getattr(specialist_instance, "profile_id", "") or "").strip() or None
        ),
        "specialist_instance_id": (
            str(getattr(specialist_instance, "instance_id", "") or "").strip() or None
        ),
        "container": container,
        "client": client,
        "base_prompt": base_prompt,
        "incremental_base_prompt": incremental_base_prompt,
        "worker_provider_type": str(worker_route.get("provider_type") or ""),
        "worker_provider_base_url": str(worker_route.get("base_url") or ""),
        "persona_prompt": persona_prompt,
        "memory_context_info": memory_context_info,
        "worker_reference_skill_records": worker_reference_skill_records,
        "execution_mode": execution_mode,
        "run_id": run_id,
        "execution_session_mode": execution_session_mode,
        "execution_session_language": execution_session_language,
        "execution_session": execution_session,
        "execution_session_summary": execution_session_summary,
        "execution_session_loaded_objects": execution_session_loaded_objects,
        "execution_session_settings": execution_session_cfg,
        "execution_runtime_mode": execution_runtime_mode,
        "execution_kernel_backend": execution_kernel_backend,
    }, None


def run_worker_task_sync(
    data,
    push_log_callback=None,
    *,
    prepare_worker_context_fn,
    append_chat_history,
    container_manager,
    worker_memory,
    worker_system_prompt,
    project_base_dir,
):
    """Run worker task synchronously and return structured result dict."""
    try:
        (
            verified_frozen_steps,
            verified_frozen_notebook_hash,
            verified_frozen_language,
            verified_frozen_output_dir,
        ) = (
            _verified_frozen_notebook_steps(data)
        )
    except ValueError as authorization_error:
        error_text = f"ExecutionAction authorization failed: {authorization_error}"
        return {
            "status": "error",
            "code": "",
            "stdout": "",
            "output_files": [],
            "error": error_text,
            "error_hint": _classify_error_hint(error_text),
            "logs": [error_text],
        }

    # Durable-runner cooperative cancellation: request_cancel() persists a flag
    # in SQLite, so a Stop issued before/at dispatch time survives process
    # boundaries and aborts before we spend a container + LLM turns on it.
    _cancel_task_id = str((data or {}).get("_dispatch_task_id") or "")

    def _run_cancelled() -> bool:
        if not _cancel_task_id:
            return False
        try:
            from backend.services.biolab.worker.worker_task_runner_service import (
                is_cancel_requested,
            )

            return is_cancel_requested(_cancel_task_id)
        except Exception:
            return False

    if _run_cancelled():
        _c_task_id = str((data or {}).get("task_id") or "").strip()
        _c_project = (data or {}).get("current_folder")
        if _c_task_id and _c_project:
            try:
                _publish_plan_status(
                    project_path=_c_project,
                    task_id=_c_task_id,
                    status="error",
                    error_log="Cancelled before execution started.",
                    run_id=None,
                    schedule_downstream=False,
                )
            except Exception as cancel_pub_err:
                log_warning("[Worker][Plan] Failed to mark cancel:", cancel_pub_err)
            _observe_task_result_safely(
                project_path=str(_c_project),
                task_id=_c_task_id,
                payload={
                    "status": "cancelled",
                    "output_files": [],
                    "reason": "Cancelled before execution started.",
                },
                idempotency_key=(
                    f"task-cancelled:{_c_task_id}:{_cancel_task_id or 'preflight'}"
                ),
            )
        return {
            "status": "cancelled",
            "code": "",
            "stdout": "",
            "output_files": [],
            "error": "Cancelled before execution started.",
            "error_hint": "",
            "logs": [],
        }

    prepared_data = dict(data or {})
    prepared_data.pop("_verified_execution_session_language", None)
    if verified_frozen_language:
        prepared_data["_verified_execution_session_language"] = (
            verified_frozen_language
        )
    data = prepared_data
    ctx, err = prepare_worker_context_fn(data)
    if ctx is None:
        task_id = str((data or {}).get("task_id") or "").strip()
        project_path = (data or {}).get("current_folder")
        execution_mode = str((data or {}).get("execution_mode") or "auto").strip().lower()
        if execution_mode not in {"auto", "manual"}:
            execution_mode = "auto"
        run_id_raw = (data or {}).get("run_id")
        try:
            run_id = int(run_id_raw or 0)
        except (TypeError, ValueError):
            run_id = 0
        if task_id and project_path:
            try:
                _publish_plan_status(
                    project_path=project_path,
                    task_id=task_id,
                    status="error",
                    error_log=str(err),
                    run_id=(run_id if run_id > 0 else None),
                    schedule_downstream=(execution_mode != "manual"),
                )
            except Exception as update_err:
                log_warning("[Worker][Plan] Failed to mark preflight error:", update_err)
            _observe_task_result_safely(
                project_path=str(project_path),
                task_id=task_id,
                payload={
                    "status": "error",
                    "output_files": [],
                    "error": str(err or "Worker task preflight failed"),
                },
                idempotency_key=(
                    f"task-preflight-failed:{task_id}:{_cancel_task_id or 'sync'}"
                ),
            )
        return {
            "status": "error",
            "code": "",
            "stdout": "",
            "output_files": [],
            "error": err,
            "error_hint": _classify_error_hint(err),
            "logs": [],
        }

    task_id = ctx["task_id"]
    worker_type = ctx["worker_type"]
    current_folder = ctx["current_folder"]
    stream_folder = ctx.get("stream_folder") or current_folder
    plan_project_path = ctx.get("plan_project_path") or current_folder
    container = ctx["container"]
    client = ctx["client"]
    base_prompt = ctx["base_prompt"]
    incremental_base_prompt = str(ctx.get("incremental_base_prompt") or base_prompt)
    worker_provider_type = str(ctx.get("worker_provider_type") or "").strip().lower()
    worker_provider_base_url = str(ctx.get("worker_provider_base_url") or "").strip().lower()
    worker_record = ctx["worker_record"]
    worker_reference_skill_records = (
        ctx.get("worker_reference_skill_records")
        if isinstance(ctx.get("worker_reference_skill_records"), list)
        else []
    )
    instruction = ctx["instruction"]
    execution_mode = str(ctx.get("execution_mode") or "auto").strip().lower()
    if execution_mode not in {"auto", "manual"}:
        execution_mode = "auto"
    run_id = ctx.get("run_id")
    node_logs_dir = str(ctx.get("node_logs_dir") or "")
    node_logs_rel_dir = str(ctx.get("node_logs_rel_dir") or "")
    output_dir = str(ctx.get("output_dir") or "")
    container_output_dir = str(ctx.get("container_output_dir") or "").strip()
    node_logs_container_dir = str(ctx.get("node_logs_container_dir") or "").strip()
    selected_roster_entry_id = str(ctx.get("selected_roster_entry_id") or "").strip()
    specialist_instance = ctx.get("specialist_instance")
    specialist_profile_id = str(ctx.get("specialist_profile_id") or "").strip()
    specialist_instance_id = str(ctx.get("specialist_instance_id") or "").strip()
    execution_session_mode = str(ctx.get("execution_session_mode") or "classic").strip().lower() or "classic"
    execution_session_language = str(ctx.get("execution_session_language") or "python").strip().lower() or "python"
    execution_session = ctx.get("execution_session") if isinstance(ctx, dict) else None
    execution_session_summary = ctx.get("execution_session_summary") if isinstance(ctx, dict) else None
    execution_session_loaded_objects = (
        ctx.get("execution_session_loaded_objects") if isinstance(ctx.get("execution_session_loaded_objects"), list) else []
    )
    install_authorized = _runtime_package_install_authorized(data)
    execution_session_cfg = ctx.get("execution_session_settings") if isinstance(ctx, dict) else None
    execution_runtime_mode = str(ctx.get("execution_runtime_mode") or "").strip().lower()
    if not execution_runtime_mode:
        execution_runtime_mode = "persistent_kernel" if execution_session_language == "python" else "rscript_snapshot"
    execution_kernel_backend = str(ctx.get("execution_kernel_backend") or "").strip().lower()
    if not node_logs_dir:
        node_logs_rel_dir = f"logs/{_sanitize_node_dir_name(task_id)}"
        node_logs_dir = os.path.join(current_folder, *node_logs_rel_dir.split("/"))
    if verified_frozen_steps:
        # The confirmed Action is the authority for its bundle root. Do not let
        # stale notebook planning context or transport fields select a different
        # directory after confirmation.
        output_dir = verified_frozen_output_dir
        container_output_dir = f"/workspace/project_data/{output_dir}"
        os.makedirs(
            os.path.join(current_folder, *output_dir.split("/")),
            exist_ok=True,
        )
    if not container_output_dir:
        container_output_dir = f"/workspace/project_data/{output_dir}".rstrip("/")
    if not node_logs_container_dir:
        node_logs_container_dir = f"/workspace/project_data/{node_logs_rel_dir}".rstrip("/")

    _observe_task_started_safely(
        project_path=current_folder,
        task_id=str(task_id or ""),
        data=dict(data or {}),
        execution_session=(
            execution_session if isinstance(execution_session, dict) else None
        ),
    )

    # Memory config — needed by _finalize_success / _finalize_failure closures
    _mem_cfg = get_biolab_memory_settings()
    _mem_global_cfg = _mem_cfg.get("global_policy", {}) if isinstance(_mem_cfg, dict) else {}
    worker_long_cfg = _mem_cfg.get("long_term", {}).get("worker", {}) if isinstance(_mem_cfg, dict) else {}
    memory_system_enabled = bool(_mem_global_cfg.get("enable_memory_system", True))

    def _record_runtime_package(
        *,
        package_name: str,
        package_type: str,
        version: str | None,
        source: str,
        increment_count: bool = True,
    ) -> bool:
        if specialist_instance is not None:
            return (
                specialist_instance_context.record_package(
                    specialist_instance,
                    package_name=package_name,
                    package_type=package_type,
                    version=version,
                    source=source,
                    increment_count=increment_count,
                )
                is not None
            )
        return (
            upsert_package_profile(
                worker_db_id=worker_record.id,
                package_name=package_name,
                package_type=package_type,
                version=version,
                source=source,
                increment_count=increment_count,
                auto_commit=True,
            )
            is not None
        )

    def _record_runtime_packages(
        packages: list[dict[str, Any]],
        *,
        source: str,
    ) -> int:
        if specialist_instance is not None:
            return specialist_instance_context.record_packages(
                specialist_instance,
                packages,
                source=source,
            )
        return record_installed_packages(
            worker_db_id=worker_record.id,
            packages=packages,
            source=source,
        )

    structured_logs: list[dict[str, Any]] = []
    session_turn_records = _load_session_notebook_turn_records(
        current_folder=current_folder,
        rel_out_dir=output_dir,
        task_id=str(task_id or ""),
    )

    def _log_push(log_type: str, content: Any, extra_data: dict[str, Any] | None = None):
        msg = _sanitize_log_content(str(content))
        payload_extra = dict(extra_data or {})
        if selected_roster_entry_id and "roster_entry_id" not in payload_extra:
            payload_extra["roster_entry_id"] = selected_roster_entry_id
        if specialist_profile_id and "specialist_profile_id" not in payload_extra:
            payload_extra["specialist_profile_id"] = specialist_profile_id
        if specialist_instance_id and "specialist_instance_id" not in payload_extra:
            payload_extra["specialist_instance_id"] = specialist_instance_id
        worker_id = int(getattr(worker_record, "id", 0) or 0)
        if worker_id > 0 and "worker_id" not in payload_extra:
            payload_extra["worker_id"] = worker_id
        worker_name = str(getattr(worker_record, "worker_name", "") or "").strip()
        if worker_name and "worker_name" not in payload_extra:
            payload_extra["worker_name"] = worker_name
        if push_log_callback:
            push_log_callback(stream_folder, task_id, worker_type, log_type, msg, payload_extra)
        structured_logs.append({"type": log_type, "content": msg, "timestamp": int(time.time() * 1000)})
        log_info(f"[Worker][{log_type.upper()}]", msg)

    _log_push("log", f"Task started: {task_id}")
    if isinstance(execution_session_summary, dict):
        _log_push(
            "log",
            (
                "[Execution Session] "
                f"{execution_session_summary.get('session_id')} | "
                f"status={execution_session_summary.get('status')} | "
                f"steps={execution_session_summary.get('steps_total', 0)} | "
                f"checkpoints={execution_session_summary.get('checkpoints_total', 0)}"
            ),
            {
                "execution_session_id": str(execution_session_summary.get("session_id") or ""),
                "execution_session": execution_session_summary,
            },
        )
    memory_ctx = ctx.get("memory_context_info") if isinstance(ctx, dict) else None
    if isinstance(memory_ctx, dict):
        _log_push(
            "log",
            (
                "[Memory Context] "
                f"rag={'yes' if memory_ctx.get('rag') else 'no'} | "
                f"package_context_lines={memory_ctx.get('package_context_lines', 0)} | "
                f"skills={memory_ctx.get('skills', 0)}"
            ),
        )
    if ctx.get("missing_inputs"):
        _log_push("log", f"[Input Check] Missing inputs: {ctx['missing_inputs']}")

    logs: list[str] = []
    max_retries = _worker_max_retries()
    strict_missing_inputs = str(os.getenv("WORKER_FAIL_FAST_MISSING_INPUTS", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    fail_fast_missing_inputs = strict_missing_inputs and bool(ctx.get("missing_inputs"))
    attempts_used = 0
    previous_error: str | None = None
    previous_generated_code: str | None = None
    previous_plan_str: str | None = None
    last_code = ""
    last_stdout = ""
    last_output_files: list[str] = []
    last_plan_packages: list[str] = []
    last_planned_steps: list[dict[str, Any]] = []
    last_strategy: str = ""
    last_code_filename: str = ""
    execution_step = None
    last_plan_execution_mode = "consolidated_script"
    last_resume_recommended_index: int | None = None
    last_resume_recommended_title: str = ""
    last_session_step_mode = False

    execution_session_planned_steps: list[dict[str, Any]] = []
    confirmed_planned_steps = [dict(step) for step in verified_frozen_steps]
    confirmed_notebook_hash = verified_frozen_notebook_hash
    if confirmed_planned_steps and not _session_mode_has_step_code(
        confirmed_planned_steps
    ):
        raise ValueError("Verified confirmed notebook has no executable code")
    incremental_session_mode = (
        isinstance(execution_session, dict)
        and execution_session_mode == "session"
        and execution_session_language in {"python", "r"}
        and not confirmed_planned_steps
    )
    if isinstance(execution_session, dict):
        try:
            kernel_state = get_execution_session_kernel_state(
                current_folder,
                str(execution_session.get("session_id") or ""),
            )
            kernel_metadata = kernel_state.get("metadata") if isinstance(kernel_state.get("metadata"), dict) else {}
            execution_session_planned_steps = _normalize_execution_steps(
                kernel_metadata.get("planned_steps"),
                instruction=instruction,
                inputs=(ctx.get("inputs") if isinstance(ctx.get("inputs"), list) else None),
                outputs=last_output_files,
            ) if kernel_metadata.get("planned_steps") else []
        except Exception as execution_session_plan_err:
            log_warning("[ExecutionSession] Failed to load stored planned steps:", execution_session_plan_err)
            execution_session_planned_steps = []
    if confirmed_planned_steps:
        execution_session_planned_steps = [dict(step) for step in confirmed_planned_steps]
        _log_push(
            "log",
            (
                "[Confirmed Notebook] Executing the frozen user-confirmed notebook "
                f"with {len(confirmed_planned_steps)} cell(s)."
            ),
            {
                "confirmed_notebook_hash": confirmed_notebook_hash or None,
                "confirmed_notebook_cells": len(confirmed_planned_steps),
            },
        )

    def _install_requested_packages(plan_install: list[Any]) -> bool:
        nonlocal previous_error, last_plan_packages
        install_failed = False
        installed_packages_batch: list[dict[str, Any]] = []
        requested_packages: list[str] = []
        for pkg in plan_install:
            if not isinstance(pkg, dict):
                continue
            package_request = _normalize_runtime_package_request(pkg)
            if not package_request:
                continue
            pkg_name = package_request["name"]
            profile_name = package_request["profile_name"]
            lang = package_request["language"]
            version = package_request["version"]
            requested_packages.append(pkg_name)

            if _is_package_already_installed(
                container_manager=container_manager,
                container=container,
                package_name=pkg_name,
                language=lang,
            ):
                _log_push("log", f"Package already present: {pkg_name} (skip install)")
                _record_runtime_package(
                    package_name=profile_name,
                    package_type=lang,
                    version=version,
                    source="runtime_reuse",
                    increment_count=False,
                )
                continue

            if not install_authorized:
                previous_error = (
                    f"Package requested by generated plan but not present in the saved runtime: {pkg_name}. "
                    "Normal task-card Run is not allowed to install packages automatically. "
                    "Use Package Manager / Train to install dependencies explicitly, or rewrite the task to use the existing runtime."
                )
                _log_push("error", f"Package unavailable and auto-install is disabled: {pkg_name}")
                install_failed = True
                break

            cmd = _build_runtime_package_install_command(package_name=pkg_name, language=lang, version=version)
            install_exit, install_output = container_manager.exec_command(container, cmd)
            if install_exit != 0:
                previous_error = f"Package install failed: {pkg_name}\n{(install_output or '')[-1500:]}"
                _log_push("error", f"Package install failed: {pkg_name}")
                if install_output:
                    _log_push("error", install_output[:700])
                install_failed = True
                break
            _log_push("log", f"Installed package: {pkg_name}")
            installed_packages_batch.append(
                {
                    "name": profile_name,
                    "language": lang,
                    "version": version,
                }
            )

        if installed_packages_batch:
            recorded_count = _record_runtime_packages(
                installed_packages_batch,
                source="runtime_install",
            )
            if recorded_count:
                _log_push("log", f"Updated package profile: {recorded_count} package(s)")
        last_plan_packages = requested_packages
        return not install_failed

    def _finalize_success(
        *,
        output: str,
        code: str,
        output_files: list[str],
        attempt_count: int,
        script_rel_path: str,
        rel_out_dir: str,
        execution_session_summary_local: dict[str, Any] | None,
        execution_plan_steps_local: list[dict[str, Any]],
        execution_step_local: dict[str, Any] | None,
        plan_execution_mode_local: str,
    ) -> dict[str, Any]:
        nonlocal execution_session_summary
        normalized_output_files = list(output_files)
        if rel_out_dir and normalized_output_files:
            corrected: list[str] = []
            for name in normalized_output_files:
                if str(name or "").startswith(rel_out_dir):
                    corrected.append(name)
                    continue
                clean_name = os.path.basename(str(name or ""))
                corrected_path = os.path.join(rel_out_dir, clean_name).replace("\\", "/")
                corrected.append(corrected_path)
                _log_push("log", f"Corrected output path: {name} -> {corrected_path}")
            normalized_output_files = corrected
        discovered_outputs = _discover_output_files(current_folder, rel_out_dir)
        normalized_output_files = _merge_unique_paths(normalized_output_files, discovered_outputs)
        normalized_output_files = existing_project_file_refs(
            current_folder,
            normalized_output_files,
            allowed_rel_dir=rel_out_dir,
        )

        # Export Jupyter notebook from session turns
        if session_turn_records:
            try:
                nb_rel = _write_session_notebook(
                    current_folder=current_folder,
                    node_logs_dir=node_logs_dir,
                    rel_out_dir=rel_out_dir,
                    task_id=str(task_id or ""),
                    worker_type=str(worker_type or ""),
                    turn_records=session_turn_records,
                    language=execution_session_language,
                    runtime_mode=execution_runtime_mode,
                    kernel_backend=execution_kernel_backend,
                    output_files=normalized_output_files,
                    final_artifact=True,
                )
                if nb_rel:
                    normalized_output_files = existing_project_file_refs(
                        current_folder,
                        _merge_unique_paths(normalized_output_files, [nb_rel]),
                        allowed_rel_dir=rel_out_dir,
                    )
                    _log_push("log", f"[Notebook] Exported: {nb_rel}")
            except Exception as nb_err:
                log_warning("[Worker] Failed to generate notebook:", nb_err)

        review_stdout = "\n".join(
            str(turn.get("stdout") or "").strip()
            for turn in session_turn_records
            if isinstance(turn, dict) and str(turn.get("stdout") or "").strip()
        )
        review_stderr = "\n".join(
            value
            for turn in session_turn_records
            if isinstance(turn, dict)
            for value in (
                str(turn.get("stderr") or "").strip(),
                str(turn.get("error") or "").strip(),
            )
            if value
        )
        execution_action_id = str(ctx.get("execution_action_id") or "").strip()
        execution_session_id = str((execution_session or {}).get("session_id") or "").strip()
        if execution_action_id and execution_session_id:
            try:
                update_execution_action_status(
                    current_folder,
                    execution_session_id,
                    execution_action_id,
                    status="reviewing",
                    summary="Execution finished. The Specialist is reading the actual outputs.",
                    output_files=normalized_output_files,
                )
            except Exception as review_state_err:
                log_warning("[Result Review] Failed to mark action reviewing:", review_state_err)
        _log_push("log", "[Result Review] Specialist is reading the actual outputs and checking the task goal.")
        result_digest = review_execution_result(
            client=client,
            model=get_model_name_for_role("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")),
            project_path=current_folder,
            action_id=str(task_id or execution_action_id or "task"),
            instruction=instruction,
            completion_criteria=list(ctx.get("completion_criteria") or []),
            stdout=review_stdout,
            stderr=review_stderr,
            proposed_summary=output,
            output_files=normalized_output_files,
        )
        result_chat_text = format_result_digest_for_chat(result_digest)
        goal_met = result_digest_completes_action(result_digest)
        goal_status = str(result_digest.get("goal_status") or "needs_review").strip().lower()
        _log_push(
            "log",
            f"[Result Review] goal_status={goal_status}; evidence={len(result_digest.get('evidence') or [])}",
        )

        acceptance_check: dict[str, Any] | None = None
        if goal_met:
            try:
                acceptance_check = _run_completion_acceptance_gate(
                    client=client,
                    ctx=ctx,
                    final_answer=output,
                    output_files=normalized_output_files,
                )
            except Exception as gate_err:
                log_warning("[Acceptance Gate] Unavailable; completing as before:", gate_err)
                acceptance_check = {"status": "error", "detail": str(gate_err)[:300]}
            if acceptance_check.get("status") != "skipped":
                _log_push(
                    "log",
                    f"[Acceptance Gate] status={acceptance_check.get('status')}: "
                    f"{str(acceptance_check.get('detail') or '')[:300]}",
                )
            if acceptance_check.get("status") == "repaired":
                # The repair turn may have rewritten or added deliverable files.
                normalized_output_files = existing_project_file_refs(
                    current_folder,
                    _merge_unique_paths(
                        normalized_output_files,
                        _discover_output_files(current_folder, rel_out_dir),
                    ),
                    allowed_rel_dir=rel_out_dir,
                )

        _model_turn_count = max(0, int(attempt_count or 0))
        _cell_count = len(session_turn_records)
        if task_id:
            _out_preview = ", ".join((normalized_output_files or [])[:5]) or "none"
            _exec_summary = (
                f"Completed {_model_turn_count} model turn(s) and {_cell_count} notebook cell(s). "
                f"Outputs: {_out_preview}."
            )
            _publish_plan_status(
                project_path=plan_project_path,
                task_id=task_id,
                status=("success" if goal_met else "blocked"),
                output_files=normalized_output_files or [],
                clear_error=goal_met,
                error_log=(None if goal_met else result_chat_text[:2_000]),
                run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
                schedule_downstream=(execution_mode != "manual" and goal_met),
                extra_fields={"execution_summary": _exec_summary, "result_digest": result_digest},
            )
            try:
                finding_summary = record_task_finding_summary(
                    project_path=plan_project_path,
                    task_id=str(task_id),
                    task_output=output,
                    execution_summary=_exec_summary,
                    strategy=last_strategy,
                    output_files=normalized_output_files or [],
                    worker_type=worker_type,
                    result_digest=result_digest,
                )
                if finding_summary:
                    from backend.services.biolab.project_flow_service import (
                        publish_plan_update as _publish_plan_update,
                    )
                    from backend.services.biolab.workspace.workspace_bundle_service import (
                        load_plan_json as _load_plan_json,
                    )

                    updated_plan = _load_plan_json(plan_project_path)
                    if isinstance(updated_plan, dict):
                        _publish_plan_update(plan_project_path, updated_plan)
                    _log_push("log", "[Science] Updated finding_summary.json")
            except Exception as science_err:
                log_warning("[Science] Failed to update finding summary:", science_err)

        append_chat_history(
            stream_folder,
            {
                "id": str(int(time.time() * 1000)),
                "role": "worker",
                "workerType": worker_type,
                "content": _build_worker_chat_execution_message(
                    status=("success" if goal_met else "needs_attention"),
                    instruction=instruction,
                    strategy=last_strategy,
                    detail_text=result_chat_text,
                    attempts=attempt_count,
                ),
                "timestamp": int(time.time() * 1000),
                "logs": structured_logs,
            },
        )
        try:
            from backend.routes.worker_routes import _append_worker_chat_message

            _append_worker_chat_message(
                stream_folder,
                worker_type,
                {
                    "id": f"worker_run_{int(time.time() * 1000)}",
                    "role": "worker",
                    "content": _build_worker_chat_execution_message(
                        status=("success" if goal_met else "needs_attention"),
                        instruction=instruction,
                        strategy=last_strategy,
                        detail_text=result_chat_text,
                        attempts=attempt_count,
                    ),
                    "timestamp": int(time.time() * 1000),
                    "analysis_summary": (last_strategy or "")[:800],
                    "code": (code or "")[:12000],
                    "code_filename": last_code_filename or "",
                },
                worker_id=int(getattr(worker_record, "id", 0) or 0),
                roster_entry_id=selected_roster_entry_id,
            )
        except Exception as chat_err:
            log_warning("[Worker Chat] Failed to append execution summary:", chat_err)

        if (
            memory_system_enabled
            and bool(worker_long_cfg.get("write_enabled", True))
            and bool(worker_long_cfg.get("write_successes", True))
        ):
            worker_memory.memorize(
                worker_record.worker_name,
                current_folder,
                "successful_execution",
                f"Code: {code}\nOutputs: {normalized_output_files}",
                specialist_instance_id=specialist_instance_id or None,
                specialist_profile_id=specialist_profile_id or None,
            )

        if isinstance(execution_session, dict) and isinstance(execution_step_local, dict):
            checkpoint_cfg = execution_session_cfg if isinstance(execution_session_cfg, dict) else {}
            checkpoint_id = None
            if bool(checkpoint_cfg.get("auto_checkpoint_enabled", True)):
                checkpoint_candidate = _select_execution_checkpoint_candidate(normalized_output_files)
                checkpoint_extensions = {
                    str(item or "").strip().lower()
                    for item in (checkpoint_cfg.get("checkpoint_extensions") or [])
                    if str(item or "").strip()
                }
                if checkpoint_candidate:
                    suffix = Path(checkpoint_candidate).suffix.lower()
                    if not checkpoint_extensions or suffix in checkpoint_extensions:
                        checkpoint = record_execution_checkpoint(
                            current_folder,
                            str(execution_session.get("session_id") or ""),
                            label=f"{task_id or 'task'}_attempt_{attempt_count}",
                            relative_path=checkpoint_candidate,
                            metadata={
                                "task_id": task_id,
                                "worker_type": worker_type,
                                "attempt": attempt_count,
                                "preferred_restore_object": _pick_restore_object_name(checkpoint_candidate, []),
                            },
                            max_checkpoints=int(execution_session_cfg.get("max_checkpoints_per_session") or 0) if isinstance(execution_session_cfg, dict) else 0,
                        )
                        checkpoint_id = str(checkpoint.get("checkpoint_id") or "").strip() or None
            complete_execution_step(
                current_folder,
                str(execution_session.get("session_id") or ""),
                str(execution_step_local.get("step_id") or ""),
                summary=result_chat_text[:2_000],
                checkpoint_id=checkpoint_id,
            )
            update_execution_session_kernel_state(
                current_folder,
                str(execution_session.get("session_id") or ""),
                status="idle",
                metadata={
                    "last_dispatch_status": ("completed" if goal_met else "needs_attention"),
                    "last_task_id": task_id,
                    "last_output_files": list(normalized_output_files),
                    "last_code_filename": last_code_filename,
                    "planned_steps": execution_plan_steps_local,
                    "plan_execution_mode": plan_execution_mode_local,
                    "active_planned_step_index": None,
                    "active_planned_step_title": None,
                    "last_completed_planned_step_index": (len(execution_plan_steps_local) if execution_plan_steps_local else None),
                    "last_completed_planned_step_title": (
                        str(execution_plan_steps_local[-1].get("title") or "").strip() if execution_plan_steps_local else None
                    ),
                    "last_failed_planned_step_index": None,
                    "last_failed_planned_step_title": None,
                    "resume_recommended_step_index": None,
                    "resume_recommended_step_title": None,
                },
            )
            execution_session_summary_local = build_execution_session_summary(
                current_folder,
                str(execution_session.get("session_id") or ""),
            )
        elif isinstance(execution_session, dict):
            update_execution_session_kernel_state(
                current_folder,
                str(execution_session.get("session_id") or ""),
                status="idle",
                metadata={
                    "last_dispatch_status": ("completed" if goal_met else "needs_attention"),
                    "last_task_id": task_id,
                    "last_output_files": list(normalized_output_files),
                    "last_code_filename": last_code_filename,
                    "planned_steps": execution_plan_steps_local,
                    "plan_execution_mode": plan_execution_mode_local,
                    "active_planned_step_index": None,
                    "active_planned_step_title": None,
                    "last_completed_planned_step_index": (len(execution_plan_steps_local) if execution_plan_steps_local else None),
                    "last_completed_planned_step_title": (
                        str(execution_plan_steps_local[-1].get("title") or "").strip() if execution_plan_steps_local else None
                    ),
                    "last_failed_planned_step_index": None,
                    "last_failed_planned_step_title": None,
                    "resume_recommended_step_index": None,
                    "resume_recommended_step_title": None,
                },
            )
            execution_session_summary_local = build_execution_session_summary(
                current_folder,
                str(execution_session.get("session_id") or ""),
            )

        execution_session_summary = execution_session_summary_local
        _log_push(
            "done",
            ("Task completed successfully" if goal_met else "Execution completed; result needs attention"),
            {
                "output": output,
                "code": code,
                "output_files": list(normalized_output_files),
                "summary": result_chat_text,
                "result_digest": result_digest,
                "execution_session": execution_session_summary_local,
                "execution_plan_steps": execution_plan_steps_local,
            },
        )
        try:
            _write_task_result(
                current_folder=current_folder,
                task_id=str(task_id or ""),
                payload={
                    "task_id": task_id,
                    "status": "success",
                    "attempt": attempt_count,
                    "code_file": script_rel_path,
                    "output_dir": rel_out_dir,
                    "output_files": normalized_output_files,
                    "model_turns": _model_turn_count,
                    "notebook_cells": _cell_count,
                    "result_digest": result_digest,
                },
            )
        except Exception as summary_err:
            log_warning("[Worker] Failed to write hidden task summary:", summary_err)
        try:
            record_worker_skill_run(
                worker_id=worker_record.id,
                task_id=(str(task_id) if task_id is not None else None),
                project_path=current_folder,
                instruction=instruction,
                status="success",
                skills=worker_reference_skill_records,
                output_files=normalized_output_files,
                run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
            )
        except Exception as provenance_err:
            log_warning("[Worker][SkillRun] Failed to record success provenance:", provenance_err)
        return {
            "status": "success",
            "code": code,
            "stdout": output,
            "output_files": normalized_output_files,
            "error": "",
            "error_hint": "",
            "attempts": attempt_count,
            "model_turns": max(0, int(attempt_count or 0)),
            "notebook_cells": len(session_turn_records),
            "logs": logs,
            "execution_session": execution_session_summary_local,
            "execution_plan_steps": execution_plan_steps_local,
            "result_digest": result_digest,
            "goal_status": goal_status,
            **({"acceptance_check": acceptance_check} if acceptance_check else {}),
        }

    def _finalize_failure(*, error_text: str) -> dict[str, Any]:
        nonlocal execution_session_summary, last_output_files
        # Salvage any intermediate files already written before the failure/cancel
        if output_dir:
            try:
                discovered_partials = _discover_output_files(current_folder, output_dir)
                last_output_files = existing_project_file_refs(
                    current_folder,
                    _merge_unique_paths(last_output_files, discovered_partials),
                    allowed_rel_dir=output_dir,
                )
            except Exception:
                pass
        if task_id:
            _publish_plan_status(
                project_path=plan_project_path,
                task_id=task_id,
                status="error",
                error_log=(error_text or "Unknown error"),
                output_files=last_output_files,
                run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
                schedule_downstream=(execution_mode != "manual"),
            )

        append_chat_history(
            stream_folder,
            {
                "id": str(int(time.time() * 1000)),
                "role": "worker",
                "workerType": worker_type,
                "content": _build_worker_chat_execution_message(
                    status="error",
                    instruction=instruction,
                    strategy=last_strategy,
                    detail_text=(error_text or "Unknown error"),
                    attempts=(attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
                    error_hint=_classify_error_hint(error_text),
                ),
                "timestamp": int(time.time() * 1000),
                "logs": structured_logs,
            },
        )
        try:
            from backend.routes.worker_routes import _append_worker_chat_message

            _append_worker_chat_message(
                stream_folder,
                worker_type,
                {
                    "id": f"worker_run_{int(time.time() * 1000)}",
                    "role": "worker",
                    "content": _build_worker_chat_execution_message(
                        status="error",
                        instruction=instruction,
                        strategy=last_strategy,
                        detail_text=(error_text or "Unknown error"),
                        attempts=(attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
                        error_hint=_classify_error_hint(error_text),
                    ),
                    "timestamp": int(time.time() * 1000),
                    "analysis_summary": (last_strategy or "")[:800],
                    "code": (last_code or "")[:12000],
                    "code_filename": last_code_filename or "",
                },
                worker_id=int(getattr(worker_record, "id", 0) or 0),
                roster_entry_id=selected_roster_entry_id,
            )
        except Exception as chat_err:
            log_warning("[Worker Chat] Failed to append failure summary:", chat_err)
        if isinstance(execution_session, dict) and isinstance(execution_step, dict):
            try:
                fail_execution_step(
                    current_folder,
                    str(execution_session.get("session_id") or ""),
                    str(execution_step.get("step_id") or ""),
                    error=error_text or "Unknown error",
                    summary=f"Task failed after {attempts_used or 0} attempt(s).",
                )
                update_execution_session_kernel_state(
                    current_folder,
                    str(execution_session.get("session_id") or ""),
                    status="error",
                    metadata={
                        "last_dispatch_status": "failed",
                        "last_task_id": task_id,
                        "last_error_hint": _classify_error_hint(error_text),
                        "last_code_filename": last_code_filename,
                        "planned_steps": last_planned_steps,
                        "plan_execution_mode": last_plan_execution_mode,
                        "active_planned_step_index": None,
                        "active_planned_step_title": None,
                        "last_failed_planned_step_index": (
                            last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                        ),
                        "last_failed_planned_step_title": (
                            last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                        ),
                        "resume_recommended_step_index": (
                            last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                        ),
                        "resume_recommended_step_title": (
                            last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                        ),
                    },
                )
                execution_session_summary = build_execution_session_summary(
                    current_folder,
                    str(execution_session.get("session_id") or ""),
                )
            except Exception as execution_session_err:
                log_warning("[ExecutionSession] Failed to persist error state:", execution_session_err)
        elif isinstance(execution_session, dict):
            try:
                update_execution_session_kernel_state(
                    current_folder,
                    str(execution_session.get("session_id") or ""),
                    status="error",
                    metadata={
                        "last_dispatch_status": "failed",
                        "last_task_id": task_id,
                        "last_error_hint": _classify_error_hint(error_text),
                        "last_code_filename": last_code_filename,
                        "planned_steps": last_planned_steps,
                        "plan_execution_mode": last_plan_execution_mode,
                        "active_planned_step_index": None,
                        "active_planned_step_title": None,
                        "last_failed_planned_step_index": (
                            last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                        ),
                        "last_failed_planned_step_title": (
                            last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                        ),
                        "resume_recommended_step_index": (
                            last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                        ),
                        "resume_recommended_step_title": (
                            last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                        ),
                    },
                )
                execution_session_summary = build_execution_session_summary(
                    current_folder,
                    str(execution_session.get("session_id") or ""),
                )
            except Exception as execution_session_err:
                log_warning("[ExecutionSession] Failed to persist session-only error state:", execution_session_err)

        _log_push(
            "error",
            f"Task failed: {(error_text or 'Unknown')[:200]}",
            {
                "message": error_text or "Unknown error",
                "execution_session": execution_session_summary,
                "execution_plan_steps": last_planned_steps,
            },
        )
        try:
            _write_task_result(
                current_folder=current_folder,
                task_id=str(task_id or ""),
                payload={
                    "task_id": task_id,
                    "status": "error",
                    "attempt": (attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
                    "output_dir": output_dir,
                    "output_files": last_output_files,
                    "error": error_text or "Unknown error",
                },
            )
        except Exception as summary_err:
            log_warning("[Worker] Failed to write hidden task error summary:", summary_err)

        try:
            record_worker_skill_run(
                worker_id=worker_record.id,
                task_id=(str(task_id) if task_id is not None else None),
                project_path=current_folder,
                instruction=instruction,
                status="error",
                skills=worker_reference_skill_records,
                output_files=last_output_files,
                error=error_text or "Unknown error",
                run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
            )
        except Exception as provenance_err:
            log_warning("[Worker][SkillRun] Failed to record error provenance:", provenance_err)

        return {
            "status": "error",
            "code": last_code,
            "stdout": last_stdout,
            "output_files": last_output_files,
            "error": error_text or "Unknown error",
            "error_hint": _classify_error_hint(error_text),
            "attempts": (attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
            "logs": logs,
            "execution_session": execution_session_summary,
            "execution_plan_steps": last_planned_steps,
        }



    def _run_incremental_session_task() -> dict[str, Any] | None:
        nonlocal container
        nonlocal attempts_used
        nonlocal previous_error
        nonlocal previous_generated_code
        nonlocal previous_plan_str
        nonlocal last_code
        nonlocal last_stdout
        nonlocal last_output_files
        nonlocal last_planned_steps
        nonlocal last_strategy
        nonlocal last_code_filename
        nonlocal execution_session_summary
        nonlocal execution_session_loaded_objects
        nonlocal last_plan_execution_mode
        nonlocal last_resume_recommended_index
        nonlocal last_resume_recommended_title
        nonlocal last_session_step_mode

        if not incremental_session_mode or not isinstance(execution_session, dict):
            return None

        session_id = str(execution_session.get("session_id") or "").strip()
        if not session_id:
            previous_error = "Execution session is missing a session_id."
            return _finalize_failure(error_text=previous_error)
        _log_push(
            "log",
            f"Preparing {execution_session_language.upper()} execution loop ({execution_runtime_mode})...",
        )

        planned_steps = [dict(step) for step in execution_session_planned_steps if isinstance(step, dict)]
        last_planned_steps = list(planned_steps)
        last_plan_execution_mode = "incremental_kernel_loop"
        last_session_step_mode = True
        repeated_failure_signature: tuple[int, str, str] | None = None
        repeated_failure_count = 0

        incremental_agent_prompt = _build_incremental_worker_prompt(
            execution_session_language,
            execution_runtime_mode,
        )
        conversation_messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": f"{worker_system_prompt}\n\n{incremental_agent_prompt}",
            },
            {"role": "user", "content": incremental_base_prompt},
        ]
        cache_seed = "|".join(
            [
                str(getattr(worker_record, "id", 0) or 0),
                str(task_id or ""),
                session_id,
                hashlib.sha256(incremental_base_prompt.encode("utf-8")).hexdigest()[:16],
            ]
        )
        prompt_cache_key = "biolab-worker-" + hashlib.sha256(
            cache_seed.encode("utf-8")
        ).hexdigest()[:32]
        prompt_cache_enabled = (
            worker_provider_type not in {"azure_openai", "openai_codex_oauth"}
            and (
                not worker_provider_base_url
                or "api.openai.com" in worker_provider_base_url
            )
        )

        def _register_incremental_failure(*, step_index: int, code: str, error_text: str) -> int:
            nonlocal repeated_failure_signature
            nonlocal repeated_failure_count
            signature = (
                int(step_index or 0),
                _normalize_incremental_code_fingerprint(code),
                _normalize_incremental_error_fingerprint(error_text),
            )
            if signature == repeated_failure_signature:
                repeated_failure_count += 1
            else:
                repeated_failure_signature = signature
                repeated_failure_count = 1
            return repeated_failure_count

        def _reset_incremental_failure_guard() -> None:
            nonlocal repeated_failure_signature
            nonlocal repeated_failure_count
            repeated_failure_signature = None
            repeated_failure_count = 0

        def _execute_incremental_runtime_step(
            *,
            step_index: int,
            step_title: str,
            step_goal: str,
            step_code: str,
        ) -> dict[str, Any]:
            nonlocal container
            container, container_replaced = _refresh_worker_container_if_stale(
                container_manager=container_manager,
                container=container,
                worker_record=worker_record,
                current_folder=current_folder,
                specialist_instance=specialist_instance,
            )
            if container_replaced:
                restart_execution_session(
                    current_folder,
                    session_id,
                    reason="worker container was replaced during task execution",
                )
                update_execution_session_kernel_state(
                    current_folder,
                    session_id,
                    loaded_objects=[],
                    status="ready",
                    metadata={
                        "container_id": str(getattr(container, "id", "") or "").strip() or None,
                        "last_runtime_reset_reason": "worker_container_replaced",
                    },
                )
                _log_push(
                    "log",
                    "[Execution Session] Worker container was replaced; the runtime was rebound automatically and this step will continue on a fresh kernel.",
                )
            if execution_session_language == "r":
                try:
                    response = execute_r_session_step(
                        current_folder,
                        session_id,
                        container=container,
                        step_index=step_index,
                        title=step_title,
                        goal=step_goal,
                        code=step_code,
                        task_id=str(task_id or "task"),
                        output_dir=container_output_dir,
                        log_dir=node_logs_container_dir,
                    )
                    response["runtime_mode"] = "persistent_kernel"
                    response["backend"] = str(response.get("backend") or "jupyter_irkernel_bridge")
                    return response
                except Exception as r_kernel_err:
                    fallback_reason = str(r_kernel_err).strip()
                    if not _is_r_kernel_startup_failure(r_kernel_err):
                        _log_push(
                            "error",
                            "[Execution Session] Persistent R IRkernel step failed before execution fallback. "
                            f"{fallback_reason[:500]}",
                        )
                        raise
                    _log_push(
                        "log",
                        f"[Execution Session] R IRkernel unavailable; using Rscript snapshot fallback. {fallback_reason[:180]}",
                    )
                    update_execution_session_kernel_state(
                        current_folder,
                        session_id,
                        metadata={
                            "kernel_backend": "rscript_snapshot",
                            "runtime_mode": "rscript_snapshot",
                            "fallback_reason": fallback_reason[:500],
                        },
                    )
                    response = _execute_r_incremental_session_step(
                        container_manager=container_manager,
                        container=container,
                        project_folder=current_folder,
                        session_id=session_id,
                        step_index=step_index,
                        title=step_title,
                        goal=step_goal,
                        code=step_code,
                    )
                    response["runtime_mode"] = "rscript_snapshot"
                    response["backend"] = "rscript_snapshot"
                    return response
            return execute_python_session_step(
                current_folder,
                session_id,
                container=container,
                step_index=step_index,
                title=step_title,
                goal=step_goal,
                code=step_code,
            )

        def _run_deterministic_batch_prestep(
            *,
            turn_index: int,
            batch_position: int,
            batch_total: int,
            batch_step: dict[str, Any],
        ) -> tuple[bool, bool]:
            nonlocal previous_error
            nonlocal previous_generated_code
            nonlocal last_code
            nonlocal last_stdout
            nonlocal last_output_files
            nonlocal last_planned_steps
            nonlocal last_resume_recommended_index
            nonlocal last_resume_recommended_title
            nonlocal execution_session_summary
            nonlocal execution_session_loaded_objects

            step_code = str(batch_step.get("code") or "")
            step_title = str(batch_step.get("title") or "").strip() or f"Batch cell {batch_position}"
            step_goal = str(batch_step.get("goal") or last_strategy or instruction).strip()[:600]
            declared_outputs = _normalize_output_files(batch_step.get("output_files", []))
            step_index = len(planned_steps) + 1
            resume_info = (
                (execution_session_summary or {}).get("resume_recommended_step")
                if isinstance(execution_session_summary, dict)
                else None
            )
            if isinstance(resume_info, dict):
                try:
                    candidate_index = int(resume_info.get("index") or 0)
                except Exception:
                    candidate_index = 0
                if 0 < candidate_index <= len(planned_steps):
                    step_index = candidate_index

            normalized_step = {
                "title": step_title,
                "goal": step_goal,
                "code": step_code,
                "checkpoint_hint": None,
                "inputs": [],
                "outputs": declared_outputs,
            }
            if step_index <= len(planned_steps):
                planned_steps[step_index - 1] = normalized_step
            else:
                planned_steps.append(normalized_step)
            last_planned_steps = [dict(step) for step in planned_steps]
            last_resume_recommended_index = step_index
            last_resume_recommended_title = step_title
            last_code = step_code
            previous_generated_code = step_code.strip()

            missing_code_paths = _collect_missing_input_paths_from_code(
                code=step_code,
                runtime_folder=current_folder,
                output_dir=output_dir,
                node_logs_rel_dir=node_logs_rel_dir,
            )
            if missing_code_paths:
                path_lines = "\n".join(
                    f"- {item['literal']} -> {item['resolved_path']}"
                    for item in missing_code_paths[:12]
                )
                previous_error = (
                    f"Batch cell {batch_position}/{batch_total} references missing input paths:\n"
                    f"{path_lines}\nUse existing inputs under /workspace/project_data."
                )
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error,
                )
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=step_title,
                            status="error",
                            error_text=previous_error,
                        ),
                    }
                )
                _log_push("error", previous_error)
                return False, repeated_count >= 3

            update_execution_session_kernel_state(
                current_folder,
                session_id,
                status="running",
                metadata={
                    "planned_steps": last_planned_steps,
                    "plan_execution_mode": "incremental_kernel_batch",
                    "active_planned_step_index": step_index,
                    "active_planned_step_title": step_title,
                    "resume_recommended_step_index": step_index,
                    "resume_recommended_step_title": step_title,
                    "last_strategy": last_strategy,
                },
            )
            _log_push(
                "log",
                f"[Execution Session] Deterministic batch cell {batch_position}/{batch_total}: {step_title}",
            )
            _log_push(
                "react_code",
                step_code,
                {
                    "turn_number": turn_index,
                    "batch_position": batch_position,
                    "batch_total": batch_total,
                    "title": step_title,
                    "filename": "",
                },
            )
            _append_incremental_turn_metadata(
                current_folder=current_folder,
                session_id=session_id,
                turn_index=turn_index,
                phase="execute_batch",
                status="running",
                step_index=step_index,
                step_title=step_title,
            )
            try:
                response = _execute_incremental_runtime_step(
                    step_index=step_index,
                    step_title=step_title,
                    step_goal=step_goal,
                    step_code=step_code,
                )
            except Exception as step_exec_err:
                previous_error = f"Persistent execution step failed to run: {step_exec_err}"
                if _is_persistent_execution_timeout(step_exec_err):
                    try:
                        stop_python_execution_server(current_folder, session_id, container=container)
                    except Exception:
                        pass
                    try:
                        update_execution_session_kernel_state(
                            current_folder,
                            session_id,
                            loaded_objects=[],
                            status="idle",
                            metadata={"last_runtime_reset_reason": "persistent_step_timeout"},
                        )
                    except Exception:
                        pass
                    previous_error += (
                        "\nThe controller reset the timed-out runtime. Resume from persisted checkpoints "
                        "with a smaller cell."
                    )
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error,
                )
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=step_title,
                            status="error",
                            error_text=previous_error,
                        ),
                    }
                )
                _log_push("error", previous_error)
                return False, repeated_count >= 3

            response = response if isinstance(response, dict) else {}
            step_events = [
                item for item in (response.get("events") or []) if isinstance(item, dict)
            ]
            response_stdout = str(response.get("stdout") or "").strip()
            response_stderr = str(response.get("stderr") or "").strip()
            response_status = str(response.get("status") or "success").strip().lower()
            response_display_outputs = [
                str(item).strip()
                for item in (response.get("display_outputs") or [])
                if str(item).strip()
            ]
            verified_outputs = existing_project_file_refs(
                current_folder,
                declared_outputs,
                allowed_rel_dir=output_dir,
            )
            figure_refs: list[str] = []
            for item in response_display_outputs:
                try:
                    figure_refs.append(
                        os.path.relpath(item, current_folder).replace(os.sep, "/")
                    )
                except Exception:
                    figure_refs.append(item)
            verified_figures = existing_project_file_refs(
                current_folder,
                figure_refs,
                allowed_rel_dir=output_dir,
            )
            session_turn_records.append(
                {
                    "title": step_title,
                    "code": step_code,
                    "stdout": response_stdout,
                    "stderr": response_stderr,
                    "error": str(response.get("error") or "").strip(),
                    "traceback": str(response.get("traceback") or "").strip(),
                    "status": response_status,
                    "output_files": verified_outputs,
                    "display_outputs": verified_figures,
                }
            )
            try:
                _write_session_notebook(
                    current_folder=current_folder,
                    node_logs_dir=node_logs_dir,
                    rel_out_dir=output_dir,
                    task_id=str(task_id or ""),
                    worker_type=str(worker_type or ""),
                    turn_records=session_turn_records,
                    language=execution_session_language,
                    runtime_mode=execution_runtime_mode,
                    kernel_backend=execution_kernel_backend,
                    output_files=last_output_files,
                    final_artifact=True,
                )
            except Exception as nb_err:
                log_warning("[Worker][BatchNB] Failed to write incremental notebook:", nb_err)

            if response_status == "error":
                if not step_events:
                    step_events = [
                        {
                            "type": "step_failed",
                            "index": step_index,
                            "title": step_title,
                            "goal": step_goal,
                            "error": str(response.get("error") or "Step failed"),
                            "traceback": str(
                                response.get("traceback")
                                or response.get("error")
                                or "Step failed"
                            ),
                            "loaded_objects": response.get("loaded_objects") or [],
                        }
                    ]
                previous_error = (
                    f"Batch cell {batch_position}/{batch_total} failed: {step_title}\n"
                    f"{str(response.get('traceback') or response.get('error') or '')[:3000]}"
                ).strip()
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error,
                )
                execution_session_summary = _replay_execution_session_step_events(
                    current_folder=current_folder,
                    execution_session=execution_session,
                    execution_session_cfg=(
                        execution_session_cfg
                        if isinstance(execution_session_cfg, dict)
                        else None
                    ),
                    planned_steps=last_planned_steps,
                    step_events=step_events,
                    task_id=str(task_id or ""),
                    worker_type=worker_type,
                    last_strategy=last_strategy,
                    last_code_filename=last_code_filename,
                    _log_push=_log_push,
                )
                execution_session_loaded_objects = [
                    str(item).strip()
                    for item in (response.get("loaded_objects") or [])
                    if str(item).strip()
                ]
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=step_title,
                            status="error",
                            loaded_objects=execution_session_loaded_objects,
                            stdout=response_stdout,
                            stderr=response_stderr,
                            error_text=previous_error,
                            output_files=verified_outputs,
                            display_outputs=verified_figures,
                            objects=(
                                response.get("objects")
                                if isinstance(response.get("objects"), list)
                                else None
                            ),
                        ),
                    }
                )
                _log_push("error", previous_error)
                return False, repeated_count >= 3

            execution_session_summary = _replay_execution_session_step_events(
                current_folder=current_folder,
                execution_session=execution_session,
                execution_session_cfg=(
                    execution_session_cfg
                    if isinstance(execution_session_cfg, dict)
                    else None
                ),
                planned_steps=last_planned_steps,
                step_events=step_events,
                task_id=str(task_id or ""),
                worker_type=worker_type,
                last_strategy=last_strategy,
                last_code_filename=last_code_filename,
                _log_push=_log_push,
            )
            execution_session_loaded_objects = [
                str(item).strip()
                for item in (response.get("loaded_objects") or [])
                if str(item).strip()
            ]
            last_stdout = "\n\n".join(
                item for item in (response_stdout, response_stderr) if item
            ).strip()
            last_output_files = existing_project_file_refs(
                current_folder,
                _merge_unique_paths(
                    last_output_files,
                    verified_outputs,
                    verified_figures,
                    _discover_output_files(current_folder, output_dir),
                ),
                allowed_rel_dir=output_dir,
            )
            previous_error = None
            _reset_incremental_failure_guard()
            conversation_messages.append(
                {
                    "role": "user",
                    "content": _format_incremental_runtime_observation(
                        step_index=step_index,
                        step_title=f"{step_title} (batch {batch_position}/{batch_total})",
                        status="success",
                        loaded_objects=execution_session_loaded_objects,
                        stdout=response_stdout,
                        stderr=response_stderr,
                        output_files=verified_outputs,
                        display_outputs=verified_figures,
                        objects=(
                            response.get("objects")
                            if isinstance(response.get("objects"), list)
                            else None
                        ),
                    ),
                }
            )
            _append_incremental_turn_metadata(
                current_folder=current_folder,
                session_id=session_id,
                turn_index=turn_index,
                phase="execute_batch",
                status="success",
                step_index=step_index,
                step_title=step_title,
                code=step_code,
                stdout=response_stdout or response_stderr,
            )
            return True, False

        if planned_steps or execution_session_loaded_objects or isinstance(execution_session_summary, dict):
            step_titles = [
                f"{idx}. {str(step.get('title') or '').strip()}"
                for idx, step in enumerate(planned_steps, start=1)
                if isinstance(step, dict)
            ]
            runtime_seed = [
                "[Existing Session State]",
                f"- Loaded objects: {', '.join(execution_session_loaded_objects[:20]) if execution_session_loaded_objects else 'none'}",
                f"- Existing planned steps: {'; '.join(step_titles[:12]) if step_titles else 'none'}",
                f"- Recommended resume step: {((execution_session_summary or {}).get('resume_recommended_step') or {}).get('title') if isinstance(execution_session_summary, dict) else 'none'}",
            ]
            conversation_messages.append({"role": "user", "content": "\n".join(runtime_seed)})

        if execution_session_language == "python":
            try:
                ensure_python_execution_server(
                    current_folder,
                    session_id,
                    container=container,
                )
            except Exception as server_err:
                previous_error = f"Persistent execution session startup failed: {server_err}"
                _log_push("error", previous_error)
                return _finalize_failure(error_text=previous_error)

        runtime_probe = (
            _probe_incremental_runtime_state(
                current_folder=current_folder,
                session_id=session_id,
                container=container,
            )
            if execution_session_language == "python"
            else {
                "status": "idle",
                "loaded_objects": execution_session_loaded_objects,
                "objects": [],
                "error": "",
            }
        )
        if runtime_probe:
            probe_loaded_objects = [
                str(item).strip()
                for item in (runtime_probe.get("loaded_objects") or [])
                if str(item).strip()
            ]
            if probe_loaded_objects:
                execution_session_loaded_objects = probe_loaded_objects
            conversation_messages.append(
                {
                    "role": "user",
                    "content": _format_incremental_runtime_observation(
                        step_index=0,
                        step_title="Runtime inspect",
                        status=str(runtime_probe.get("status") or "idle").strip() or "idle",
                        loaded_objects=probe_loaded_objects,
                        error_text=str(runtime_probe.get("error") or "").strip(),
                        objects=runtime_probe.get("objects") if isinstance(runtime_probe.get("objects"), list) else None,
                    ),
                }
            )

        resume_index = None
        resume_info = (execution_session_summary or {}).get("resume_recommended_step") if isinstance(execution_session_summary, dict) else None
        if isinstance(resume_info, dict):
            try:
                candidate = int(resume_info.get("index") or 0)
            except Exception:
                candidate = 0
            if 0 < candidate <= len(planned_steps):
                resume_index = candidate
        if execution_session_language == "python" and resume_index and resume_index > 1 and not execution_session_loaded_objects:
            try:
                latest_checkpoint = get_latest_execution_session_checkpoint(current_folder, session_id)
                session_restore_step = _build_python_checkpoint_restore_step(
                    current_folder=current_folder,
                    checkpoint=latest_checkpoint,
                )
            except Exception as checkpoint_err:
                log_warning("[ExecutionSession] Failed to evaluate checkpoint restore for incremental run:", checkpoint_err)
                session_restore_step = None
            if session_restore_step is not None:
                _log_push("log", f"[Execution Session] Restoring checkpoint before resuming step {resume_index}/{len(planned_steps)}...")
                try:
                    restore_response = execute_python_session_step(
                        current_folder,
                        session_id,
                        container=container,
                        step_index=0,
                        title=str(session_restore_step.get("title") or "Restore checkpoint"),
                        goal=str(session_restore_step.get("goal") or "Restore runtime state"),
                        code=str(session_restore_step.get("code") or ""),
                    )
                except Exception as restore_err:
                    previous_error = f"Checkpoint restore failed before incremental resume: {restore_err}"
                    _log_push("error", previous_error)
                    conversation_messages.append(
                        {
                            "role": "user",
                            "content": _format_incremental_runtime_observation(
                                step_index=resume_index,
                                step_title=str((resume_info or {}).get("title") or f"Step {resume_index}"),
                                status="error",
                                error_text=previous_error,
                            ),
                        }
                    )
                else:
                    restored_objects = [
                        str(item).strip()
                        for item in (restore_response.get("loaded_objects") or [])
                        if str(item).strip()
                    ]
                    execution_session_loaded_objects = restored_objects
                    update_execution_session_kernel_state(
                        current_folder,
                        session_id,
                        status="ready",
                        loaded_objects=restored_objects,
                        metadata={
                            "last_restored_checkpoint_path": str(session_restore_step.get("checkpoint_path") or ""),
                            "last_restored_object_name": str(session_restore_step.get("object_name") or ""),
                        },
                    )
                    _log_push("log", f"[Execution Session] Checkpoint restored. Resuming from planned step {resume_index}/{len(planned_steps)}.")
                    conversation_messages.append(
                        {
                            "role": "user",
                            "content": _format_incremental_runtime_observation(
                                step_index=resume_index,
                                step_title=str((resume_info or {}).get("title") or f"Step {resume_index}"),
                                status="success",
                                loaded_objects=restored_objects,
                                stdout=str(restore_response.get("stdout") or ""),
                                stderr=str(restore_response.get("stderr") or ""),
                                objects=restore_response.get("objects") if isinstance(restore_response.get("objects"), list) else None,
                            ),
                        }
                    )

        max_turns = _worker_max_session_turns(worker_type)
        for turn in range(max_turns):
            attempts_used = turn + 1
            _log_push("log", f"Kernel turn {turn + 1}/{max_turns} - worker={worker_type}")
            _log_push("log", "Worker is generating the next execution block...")
            _append_incremental_turn_metadata(
                current_folder=current_folder,
                session_id=session_id,
                turn_index=turn + 1,
                phase="plan",
                status="running",
            )
            completion = _create_worker_incremental_completion(
                client,
                model=get_model_name_for_role("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")),
                messages=conversation_messages,
                stream=True,
                prompt_cache_key=prompt_cache_key,
                enable_prompt_cache=prompt_cache_enabled,
            )

            response_str = _collect_completion_text(completion, push_chunk=lambda text: _log_push("stream_chunk", text))

            try:
                incremental_response = _parse_worker_json_response(response_str)
            except Exception:
                previous_plan_str = response_str[:4000]
                previous_error = f"Incremental JSON parsing failed. Output: {response_str[:500]}"
                logs.append("Incremental JSON parse failed, retrying...")
                _log_push("error", previous_error)
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your previous response was not valid JSON. Return valid JSON for the next incremental step.\n"
                            f"Error: {previous_error}"
                        ),
                    }
                )
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="plan",
                    status="error",
                    error_text=previous_error,
                )
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            previous_plan_str = response_str
            conversation_messages.append({"role": "assistant", "content": response_str})
            last_strategy = str(incremental_response.get("thought") or "Executing...").strip()
            if last_strategy:
                _log_push("log", f"Strategy: {last_strategy}")

            action_type = str(incremental_response.get("action_type") or "execute_code").strip().lower()
            turn_output_files = _normalize_output_files(incremental_response.get("output_files", []))
            batch_steps = _normalize_incremental_batch_steps(
                incremental_response.get("batch_steps"),
                current_folder=current_folder,
            )
            current_turn_batch_mode = False

            # ── auto-promote: execute_code + empty code → treat as complete_task ──
            # The LLM sometimes returns action_type=execute_code with an empty code
            # field when it intends to finish the task (summary-only turn). Promote
            # silently instead of error-looping — the thought/final_summary are clear.
            _step_code_peek = _rewrite_workspace_paths(str(incremental_response.get("code") or ""), current_folder)
            if action_type == "execute_code" and not _step_code_peek.strip():
                action_type = "complete_task"

            # Only emit react_thought for execute_code turns — complete_task/ask_human
            # have no following react_code/react_result, which would leave the cell
            # permanently stuck in 'running' state on the frontend.
            if action_type in {"execute_code", "execute_batch"} and last_strategy:
                _log_push("react_thought", last_strategy, {"turn_number": turn + 1})

            # ── complete_task ──────────────────────────────────────────────────
            if action_type == "complete_task":
                if turn_output_files:
                    last_output_files = existing_project_file_refs(
                        current_folder,
                        _merge_unique_paths(last_output_files, turn_output_files),
                        allowed_rel_dir=output_dir,
                    )
                final_summary = str(incremental_response.get("final_summary") or "").strip() or last_stdout or "Task completed."
                full_synthesized_code = _synthesize_code_from_steps(last_planned_steps)
                return _finalize_success(
                    output=final_summary,
                    code=full_synthesized_code,
                    output_files=last_output_files,
                    attempt_count=turn + 1,
                    script_rel_path=(f"{node_logs_rel_dir}/{last_code_filename}" if last_code_filename else ""),
                    rel_out_dir=output_dir,
                    execution_session_summary_local=execution_session_summary,
                    execution_plan_steps_local=last_planned_steps,
                    execution_step_local=None,
                    plan_execution_mode_local=last_plan_execution_mode,
                )

            # ── ask_human ──────────────────────────────────────────────────────
            if action_type == "ask_human":
                ask_msg = (
                    str(incremental_response.get("final_summary") or incremental_response.get("thought") or "").strip()
                    or "Worker requested human input to proceed."
                )
                _log_push("log", f"[Human Input Requested] {ask_msg}")
                _log_push("error", f"Task blocked: worker could not proceed without human input.\n{ask_msg}")
                return _finalize_failure(error_text=f"[Human Input Required] {ask_msg}")

            # ── execute_batch: controller runs deterministic pre-cells without
            # another model call, then lets the normal execute_code path run the
            # final cell. Each cell remains a separate Notebook entry.
            if action_type == "execute_batch":
                if len(batch_steps) < 2:
                    previous_error = (
                        "action_type is execute_batch but fewer than two valid batch_steps were provided. "
                        "Use execute_code for one cell or provide 2-3 deterministic batch cells."
                    )
                    _log_push("error", previous_error)
                    conversation_messages.append({"role": "user", "content": previous_error})
                    conversation_messages = _trim_incremental_conversation(conversation_messages)
                    continue
                if not _install_requested_packages(incremental_response.get("install") or []):
                    conversation_messages.append(
                        {
                            "role": "user",
                            "content": _format_incremental_runtime_observation(
                                step_index=len(planned_steps) + 1,
                                step_title=str(batch_steps[0].get("title") or "Batch cell 1"),
                                status="error",
                                error_text=previous_error or "Package install failed.",
                            ),
                        }
                    )
                    conversation_messages = _trim_incremental_conversation(conversation_messages)
                    continue
                batch_failed = False
                for batch_position, batch_step in enumerate(batch_steps[:-1], start=1):
                    step_ok, fatal_repeat = _run_deterministic_batch_prestep(
                        turn_index=turn + 1,
                        batch_position=batch_position,
                        batch_total=len(batch_steps),
                        batch_step=batch_step,
                    )
                    if step_ok:
                        continue
                    batch_failed = True
                    if fatal_repeat:
                        previous_error = (
                            f"{previous_error or 'Batch cell failed.'}\n"
                            "Incremental session stopped because the same batch failure repeated 3 times."
                        )
                        return _finalize_failure(error_text=previous_error)
                    break
                if batch_failed:
                    conversation_messages = _trim_incremental_conversation(conversation_messages)
                    continue
                final_batch_step = batch_steps[-1]
                incremental_response = {
                    **incremental_response,
                    "action_type": "execute_code",
                    "title": final_batch_step.get("title"),
                    "code": final_batch_step.get("code"),
                    "output_files": final_batch_step.get("output_files") or [],
                    "install": [],
                }
                action_type = "execute_code"
                current_turn_batch_mode = True
                turn_output_files = _normalize_output_files(
                    final_batch_step.get("output_files", [])
                )
                _step_code_peek = str(final_batch_step.get("code") or "")

            # ── unknown action_type ────────────────────────────────────────────
            if action_type != "execute_code":
                previous_error = (
                    f"Unknown action_type: {action_type!r}. "
                    "Use execute_code, execute_batch, complete_task, or ask_human."
                )
                _log_push("error", previous_error)
                conversation_messages.append({"role": "user", "content": previous_error})
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="plan",
                    status="error",
                    error_text=previous_error,
                )
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            # ── execute_code: extract code block directly from response ────────
            # _step_code_peek was already computed above for the auto-promote check.
            step_code = _step_code_peek
            # This branch is only reached when action_type is still "execute_code",
            # which means _step_code_peek.strip() was non-empty (otherwise it was promoted).
            # The guard below is a safety net for any unexpected path.
            if not step_code.strip():
                previous_error = "action_type is execute_code but code field is empty."
                _log_push("error", previous_error)
                conversation_messages.append({"role": "user", "content": previous_error})
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="plan",
                    status="error",
                    error_text=previous_error,
                )
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            step_index = len(planned_steps) + 1
            resume_info = (execution_session_summary or {}).get("resume_recommended_step") if isinstance(execution_session_summary, dict) else None
            if isinstance(resume_info, dict):
                try:
                    candidate_index = int(resume_info.get("index") or 0)
                except Exception:
                    candidate_index = 0
                if 0 < candidate_index <= len(planned_steps):
                    step_index = candidate_index
            step_title = str(incremental_response.get("title") or f"Step {step_index}").strip() or f"Step {step_index}"
            step_goal = str(incremental_response.get("thought") or instruction).strip()[:600]
            normalized_step = {
                "title": step_title,
                "goal": step_goal,
                "code": step_code,
                "checkpoint_hint": None,
                "inputs": [],
                "outputs": turn_output_files,
            }
            if step_index <= len(planned_steps):
                planned_steps[step_index - 1] = normalized_step
            else:
                planned_steps.append(normalized_step)
            last_planned_steps = [dict(step) for step in planned_steps]
            last_resume_recommended_index = step_index
            last_resume_recommended_title = step_title

            if (
                previous_error
                and previous_generated_code
                and _normalize_incremental_code_fingerprint(step_code) == _normalize_incremental_code_fingerprint(previous_generated_code)
            ):
                previous_error = (
                    "The generated block is effectively unchanged from the previous failing attempt. "
                    "Change the code, inputs, or recovery strategy instead of resubmitting the same block."
                )
                _log_push("error", previous_error)
                conversation_messages.append({"role": "user", "content": previous_error})
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="plan",
                    status="error",
                    step_index=step_index,
                    step_title=last_resume_recommended_title,
                    error_text=previous_error,
                )
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            if not _install_requested_packages(incremental_response.get("install") or []):
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error or "Package install failed.",
                )
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=last_resume_recommended_title,
                            status="error",
                            error_text=(
                                f"{previous_error or 'Package install failed.'}"
                                + (
                                    "\nThe same install-related failure is repeating. Do not retry the same package plan."
                                    if repeated_count >= 2
                                    else ""
                                )
                            ),
                        ),
                    }
                )
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="install",
                    status="error",
                    step_index=step_index,
                    step_title=last_resume_recommended_title,
                    error_text=previous_error or "Package install failed.",
                )
                if repeated_count >= 3:
                    previous_error = (
                        f"{previous_error or 'Package install failed.'}\n"
                        "Incremental session stopped because the same install failure repeated 3 times."
                    )
                    return _finalize_failure(error_text=previous_error)
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            last_plan_execution_mode = (
                "incremental_kernel_batch"
                if current_turn_batch_mode
                else "incremental_kernel_loop"
            )
            update_execution_session_kernel_state(
                current_folder,
                session_id,
                status="running",
                metadata={
                    "planned_steps": last_planned_steps,
                    "plan_execution_mode": last_plan_execution_mode,
                    "active_planned_step_index": step_index,
                    "active_planned_step_title": last_resume_recommended_title,
                    "resume_recommended_step_index": step_index,
                    "resume_recommended_step_title": last_resume_recommended_title,
                    "last_strategy": last_strategy,
                },
            )
            execution_session_summary = build_execution_session_summary(current_folder, session_id)
            _log_push("log", f"[Execution Session] Next incremental step {step_index}: {last_resume_recommended_title}")
            _append_incremental_turn_metadata(
                current_folder=current_folder,
                session_id=session_id,
                turn_index=turn + 1,
                phase="execute",
                status="running",
                step_index=step_index,
                step_title=last_resume_recommended_title,
            )

            last_code_filename = ""
            last_code = step_code
            previous_generated_code = step_code.strip()

            missing_code_paths = _collect_missing_input_paths_from_code(
                code=step_code,
                runtime_folder=current_folder,
                output_dir=output_dir,
                node_logs_rel_dir=node_logs_rel_dir,
            )
            if missing_code_paths:
                path_lines = "\n".join(
                    f"- {item['literal']} -> {item['resolved_path']}" for item in missing_code_paths[:12]
                )
                previous_error = (
                    "Generated code references missing input paths before execution:\n"
                    f"{path_lines}\n"
                    "Fix by using existing inputs under /workspace/project_data and avoid hardcoded nonexistent sample folders."
                )
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error,
                )
                _log_push("error", previous_error)
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=last_resume_recommended_title,
                            status="error",
                            error_text=(
                                previous_error
                                + (
                                    "\nThe same missing-path issue is repeating. Reuse current workspace inputs instead of hardcoded paths."
                                    if repeated_count >= 2
                                    else ""
                                )
                            ),
                        ),
                    }
                )
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="execute",
                    status="error",
                    step_index=step_index,
                    step_title=last_resume_recommended_title,
                    error_text=previous_error,
                    code=step_code,
                )
                if repeated_count >= 3:
                    previous_error = (
                        f"{previous_error}\n"
                        "Incremental session stopped because the same missing-path failure repeated 3 times."
                    )
                    return _finalize_failure(error_text=previous_error)
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            _log_push("react_code", step_code, {
                "turn_number": turn + 1,
                "title": last_resume_recommended_title,
                "filename": "",
            })
            try:
                response = _execute_incremental_runtime_step(
                    step_index=step_index,
                    step_title=last_resume_recommended_title,
                    step_goal=step_goal,
                    step_code=step_code,
                )
            except Exception as step_exec_err:
                previous_error = f"Persistent execution step failed to run: {step_exec_err}"
                if _is_persistent_execution_timeout(step_exec_err):
                    timeout_reason = str(step_exec_err).strip()
                    try:
                        stopped = stop_python_execution_server(current_folder, session_id, container=container)
                    except Exception as stop_err:
                        stopped = False
                        _log_push(
                            "error",
                            "[Execution Session] Failed to reset persistent runtime after timeout. "
                            f"{str(stop_err).strip()[:500]}",
                        )
                    try:
                        update_execution_session_kernel_state(
                            current_folder,
                            session_id,
                            loaded_objects=[],
                            status="idle",
                            metadata={
                                "last_runtime_reset_reason": "persistent_step_timeout",
                                "last_runtime_timeout_error": timeout_reason[:500],
                            },
                        )
                    except Exception as state_err:
                        log_warning("[ExecutionSession] Failed to record timeout runtime reset:", state_err)
                    reset_msg = (
                        "[Execution Session] Persistent runtime timed out during this step and was reset "
                        f"({'server stopped' if stopped else 'no live server pid recorded'}). "
                        "The next step will start a fresh kernel; reload required objects from disk/checkpoints "
                        "and continue without asking the human to restart the worker."
                    )
                    _log_push("log", reset_msg)
                    previous_error = (
                        f"{previous_error}\n\n"
                        "The execution controller has already reset the stuck persistent kernel. "
                        "Recover by reloading needed objects from existing files/checkpoints, then continue with a smaller "
                        "or checkpointed execution block. Do not ask for human input solely to restart the runtime."
                    )
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error,
                )
                _log_push("error", previous_error)
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=last_resume_recommended_title,
                            status="error",
                            error_text=(
                                previous_error
                                + (
                                    "\nThe same execution bootstrap failure is repeating. Change the repair approach before trying again."
                                    if repeated_count >= 2
                                    else ""
                                )
                            ),
                        ),
                    }
                )
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="execute",
                    status="error",
                    step_index=step_index,
                    step_title=last_resume_recommended_title,
                    error_text=previous_error,
                    code=step_code,
                )
                if repeated_count >= 3:
                    previous_error = (
                        f"{previous_error}\n"
                        "Incremental session stopped because the same execution bootstrap failure repeated 3 times."
                    )
                    return _finalize_failure(error_text=previous_error)
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            step_events = [item for item in (response.get("events") or []) if isinstance(item, dict)] if isinstance(response, dict) else []
            response_stdout = str(response.get("stdout") or "").strip() if isinstance(response, dict) else ""
            response_stderr = str(response.get("stderr") or "").strip() if isinstance(response, dict) else ""
            response_display_outputs = [
                str(p).strip() for p in ((response or {}).get("display_outputs") or []) if str(p).strip()
            ]
            output = "\n\n".join([item for item in [response_stdout, response_stderr] if item]).strip()
            last_stdout = output
            # Accumulate turn data for .ipynb export
            session_turn_records.append({
                "title": last_resume_recommended_title or f"Step {step_index + 1}",
                "code": step_code,
                "stdout": response_stdout,
                "stderr": response_stderr,
                "error": str(response.get("error") or "").strip() if isinstance(response, dict) else "",
                "traceback": str(response.get("traceback") or "").strip() if isinstance(response, dict) else "",
                "status": str(response.get("status") or "success").strip().lower() if isinstance(response, dict) else "success",
                "output_files": turn_output_files,
                "display_outputs": response_display_outputs,
            })
            _log_push("react_result", response_stdout or "", {
                "turn_number": turn + 1,
                "title": last_resume_recommended_title,
                "status": str((response or {}).get("status") or "success").lower() if isinstance(response, dict) else "success",
                "stderr": response_stderr,
                "error": str((response or {}).get("error") or "").strip() if isinstance(response, dict) else "",
                "traceback": str((response or {}).get("traceback") or "").strip() if isinstance(response, dict) else "",
            })
            # Incremental notebook write — so a partial notebook survives SIGTERM on cancel
            try:
                _write_session_notebook(
                    current_folder=current_folder,
                    node_logs_dir=node_logs_dir,
                    rel_out_dir=output_dir,
                    task_id=str(task_id or ""),
                    worker_type=str(worker_type or ""),
                    turn_records=session_turn_records,
                    language=execution_session_language,
                    runtime_mode=execution_runtime_mode,
                    kernel_backend=execution_kernel_backend,
                    output_files=last_output_files,
                    final_artifact=True,
                )
            except Exception as _nb_err:
                log_warning("[Worker][IncrNB] Failed to write incremental notebook:", _nb_err)
            if output.strip():
                _log_push("stdout", output[:1200] if len(output) > 1200 else output)

            if not isinstance(response, dict) or str(response.get("status") or "").strip().lower() == "error":
                if not step_events:
                    step_events = [
                        {
                            "type": "step_failed",
                            "index": step_index,
                            "title": last_resume_recommended_title,
                            "goal": step_goal,
                            "error": str((response or {}).get("error") or "Step failed"),
                            "traceback": str((response or {}).get("traceback") or (response or {}).get("error") or "Step failed"),
                            "loaded_objects": [
                                str(item).strip()
                                for item in ((response or {}).get("loaded_objects") or [])
                                if str(item).strip()
                            ],
                        }
                    ]
                previous_error = (
                    f"Step {step_index} failed: {last_resume_recommended_title}\n"
                    f"{str((response or {}).get('traceback') or (response or {}).get('error') or '').strip()[:3000]}"
                ).strip()
                repeated_count = _register_incremental_failure(
                    step_index=step_index,
                    code=step_code,
                    error_text=previous_error,
                )
                execution_session_summary = _replay_execution_session_step_events(
                    current_folder=current_folder,
                    execution_session=execution_session,
                    execution_session_cfg=(execution_session_cfg if isinstance(execution_session_cfg, dict) else None),
                    planned_steps=last_planned_steps,
                    step_events=step_events,
                    task_id=str(task_id or ""),
                    worker_type=worker_type,
                    last_strategy=last_strategy,
                    last_code_filename=last_code_filename,
                    _log_push=_log_push,
                )
                loaded_objects = [
                    str(item).strip()
                    for item in ((response or {}).get("loaded_objects") or [])
                    if str(item).strip()
                ]
                execution_session_loaded_objects = loaded_objects
                conversation_messages.append(
                    {
                        "role": "user",
                        "content": _format_incremental_runtime_observation(
                            step_index=step_index,
                            step_title=last_resume_recommended_title,
                            status="error",
                            loaded_objects=loaded_objects,
                            stdout=response_stdout,
                            stderr=response_stderr,
                            error_text=(
                                previous_error
                                + (
                                    "\nThe same step failure is repeating. Change the repair strategy instead of retrying the same block."
                                    if repeated_count >= 2
                                    else ""
                                )
                            ),
                            output_files=turn_output_files,
                            display_outputs=response_display_outputs,
                            objects=response.get("objects") if isinstance(response.get("objects"), list) else None,
                        ),
                    }
                )
                _append_incremental_turn_metadata(
                    current_folder=current_folder,
                    session_id=session_id,
                    turn_index=turn + 1,
                    phase="execute",
                    status="error",
                    step_index=step_index,
                    step_title=last_resume_recommended_title,
                    error_text=previous_error,
                    code=step_code,
                    stdout=response_stdout or response_stderr,
                )
                if repeated_count >= 3:
                    previous_error = (
                        f"{previous_error}\n"
                        "Incremental session stopped because the same step failure repeated 3 times."
                    )
                    return _finalize_failure(error_text=previous_error)
                conversation_messages = _trim_incremental_conversation(conversation_messages)
                continue

            execution_session_summary = _replay_execution_session_step_events(
                current_folder=current_folder,
                execution_session=execution_session,
                execution_session_cfg=(execution_session_cfg if isinstance(execution_session_cfg, dict) else None),
                planned_steps=last_planned_steps,
                step_events=step_events,
                task_id=str(task_id or ""),
                worker_type=worker_type,
                last_strategy=last_strategy,
                last_code_filename=last_code_filename,
                _log_push=_log_push,
            )
            loaded_objects = [
                str(item).strip()
                for item in (response.get("loaded_objects") or [])
                if str(item).strip()
            ]
            execution_session_loaded_objects = loaded_objects
            verified_turn_outputs = existing_project_file_refs(
                current_folder,
                turn_output_files,
                allowed_rel_dir=output_dir,
            )
            turn_output_files = verified_turn_outputs
            session_turn_records[-1]["output_files"] = verified_turn_outputs
            last_output_files = _merge_unique_paths(last_output_files, verified_turn_outputs)
            # Merge saved figures into output_files so they appear in Artifacts
            if response_display_outputs:
                figure_rel_paths = []
                for fpath in response_display_outputs:
                    try:
                        rel = os.path.relpath(fpath, current_folder).replace(os.sep, "/")
                    except Exception:
                        rel = fpath
                    figure_rel_paths.append(rel)
                verified_figures = existing_project_file_refs(
                    current_folder,
                    figure_rel_paths,
                    allowed_rel_dir=output_dir,
                )
                response_display_outputs = verified_figures
                session_turn_records[-1]["display_outputs"] = verified_figures
                last_output_files = _merge_unique_paths(last_output_files, verified_figures)
                _log_push("log", f"[Figures] Saved {len(response_display_outputs)} figure(s): {', '.join(figure_rel_paths)}")
            last_output_files = existing_project_file_refs(
                current_folder,
                _merge_unique_paths(
                    last_output_files,
                    _discover_output_files(current_folder, output_dir),
                ),
                allowed_rel_dir=output_dir,
            )
            previous_error = None
            _reset_incremental_failure_guard()
            conversation_messages.append(
                {
                    "role": "user",
                    "content": _format_incremental_runtime_observation(
                        step_index=step_index,
                        step_title=last_resume_recommended_title,
                        status="success",
                        loaded_objects=loaded_objects,
                        stdout=response_stdout,
                        stderr=response_stderr,
                        output_files=turn_output_files,
                        display_outputs=response_display_outputs,
                        objects=response.get("objects") if isinstance(response.get("objects"), list) else None,
                    ),
                }
            )
            _append_incremental_turn_metadata(
                current_folder=current_folder,
                session_id=session_id,
                turn_index=turn + 1,
                phase="execute",
                status="success",
                step_index=step_index,
                step_title=last_resume_recommended_title,
                code=step_code,
                stdout=response_stdout or response_stderr,
            )
            validated_final_summary = str(
                incremental_response.get("final_summary") or ""
            ).strip()
            if (
                validated_final_summary
                and _expected_output_contract_satisfied(
                    ctx.get("expected_outputs")
                    if isinstance(ctx.get("expected_outputs"), list)
                    else [],
                    last_output_files,
                )
            ):
                _log_push(
                    "log",
                    "[Deterministic Validation] Expected output files exist; finalizing without an extra completion turn.",
                )
                return _finalize_success(
                    output=validated_final_summary,
                    code=_synthesize_code_from_steps(last_planned_steps),
                    output_files=last_output_files,
                    attempt_count=turn + 1,
                    script_rel_path=(
                        f"{node_logs_rel_dir}/{last_code_filename}"
                        if last_code_filename
                        else ""
                    ),
                    rel_out_dir=output_dir,
                    execution_session_summary_local=execution_session_summary,
                    execution_plan_steps_local=last_planned_steps,
                    execution_step_local=None,
                    plan_execution_mode_local=last_plan_execution_mode,
                )
            conversation_messages = _trim_incremental_conversation(conversation_messages)

        if _can_finalize_after_incremental_turn_limit(
            previous_error=previous_error,
            output_files=last_output_files,
            turn_records=session_turn_records,
        ):
            output_preview = ", ".join((last_output_files or [])[:8])
            final_summary = (
                "Execution reached the kernel turn limit after the last incremental step completed successfully. "
                "The worker produced output files and saved the incremental notebook; review the outputs to confirm "
                "the final scientific interpretation.\n\n"
                f"Last successful step: {last_resume_recommended_title or 'Incremental execution step'}\n"
                f"Outputs: {output_preview or 'none'}"
            )
            _log_push(
                "log",
                (
                    f"[Execution Session] Reached {max_turns} kernel turns after a successful step; "
                    "finalizing with discovered outputs instead of marking the task failed."
                ),
            )
            full_synthesized_code = _synthesize_code_from_steps(last_planned_steps)
            return _finalize_success(
                output=final_summary,
                code=full_synthesized_code,
                output_files=last_output_files,
                attempt_count=max_turns,
                script_rel_path=(f"{node_logs_rel_dir}/{last_code_filename}" if last_code_filename else ""),
                rel_out_dir=output_dir,
                execution_session_summary_local=execution_session_summary,
                execution_plan_steps_local=last_planned_steps,
                execution_step_local=None,
                plan_execution_mode_local=last_plan_execution_mode,
            )

        previous_error = previous_error or f"Incremental execution exceeded {max_turns} kernel turns."
        return _finalize_failure(error_text=previous_error)

    if isinstance(execution_session, dict):
        try:
            _log_push("log", "Preparing execution session replay context...")
            update_execution_session_kernel_state(
                current_folder,
                str(execution_session.get("session_id") or ""),
                metadata={
                    "replay_context": _build_execution_session_replay_context(ctx),
                },
            )
        except Exception as replay_ctx_err:
            log_warning("[ExecutionSession] Failed to persist replay context:", replay_ctx_err)

    if fail_fast_missing_inputs:
        previous_error = (
            "Input preflight failed before code generation. Missing declared inputs: "
            f"{ctx.get('missing_inputs')}"
        )
        logs.append(previous_error)
        _log_push("error", previous_error)
    elif ctx.get("missing_inputs"):
        _log_push(
            "log",
            "Input preflight warning: declared inputs missing, worker will attempt path auto-repair during code generation.",
        )

    if incremental_session_mode and not fail_fast_missing_inputs:
        incremental_result = _run_incremental_session_task()
        if incremental_result is not None:
            return incremental_result

    for attempt in range(max_retries):
        if fail_fast_missing_inputs:
            break
        attempts_used = attempt + 1
        try:
            _log_push("log", f"Attempt {attempt + 1}/{max_retries} - worker={worker_type}")
            messages = [
                {"role": "system", "content": worker_system_prompt},
                {"role": "user", "content": base_prompt},
            ]
            if previous_plan_str:
                plan_snapshot = previous_plan_str.strip()
                if len(plan_snapshot) > 4000:
                    plan_snapshot = plan_snapshot[:4000] + "\n... [truncated]"
                messages.append({"role": "assistant", "content": plan_snapshot})
            elif previous_generated_code:
                prior_code_excerpt = previous_generated_code.strip()
                if len(prior_code_excerpt) > 2200:
                    prior_code_excerpt = prior_code_excerpt[:2200] + "\n... [truncated]"
                messages.append(
                    {
                        "role": "assistant",
                        "content": (
                            "[Previous Code Snapshot]\n"
                            f"{prior_code_excerpt if prior_code_excerpt else '(none)'}"
                        ),
                    }
                )

            if previous_error:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Previous attempt failed with this error:\n"
                            f"{previous_error}\n"
                            "Please fix the code. You MUST change the generated code; do not return the same script again."
                        ),
                    }
                )

            if confirmed_planned_steps:
                if attempt > 0:
                    break
                confirmed_outputs = _merge_unique_paths(
                    *[
                        _normalize_output_files(step.get("outputs", []))
                        for step in confirmed_planned_steps
                    ]
                )
                plan = _normalize_worker_plan_payload(
                    {
                        "thought": "Execute the frozen, user-confirmed notebook without regenerating its code.",
                        "code_filename": (
                            "analysis_task.R"
                            if execution_session_language == "r"
                            else "analysis_task.py"
                        ),
                        "code": "",
                        "output_files": confirmed_outputs,
                        "install": [],
                        "steps": confirmed_planned_steps,
                    }
                )
                plan_str = json.dumps(plan, ensure_ascii=False)
                previous_plan_str = plan_str
                _log_push(
                    "log",
                    "Using the frozen execution plan from the confirmed task card.",
                    {"confirmed_notebook_hash": confirmed_notebook_hash or None},
                )
            else:
                _log_push("log", "Worker is generating execution plan...")
                completion = _create_worker_completion(
                    client,
                    model=get_model_name_for_role("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")),
                    messages=messages,
                    stream=True,
                )

                plan_str = _collect_completion_text(completion, push_chunk=lambda text: _log_push("stream_chunk", text))

                try:
                    plan = _parse_worker_plan_json(plan_str)
                    previous_plan_str = plan_str
                except Exception as parse_exc:
                    previous_plan_str = plan_str[:4000]
                    previous_error = (
                        "JSON Parsing Failed. Return raw JSON only, without markdown fences or commentary. "
                        f"Parser error: {parse_exc}. Output: {plan_str[:500]}"
                    )
                    logs.append("JSON parse failed, retrying...")
                    continue

            strategy = str(plan.get("thought", "Executing..."))
            last_strategy = strategy.strip()
            output_files = _normalize_output_files(plan.get("output_files", []))
            planned_steps = _normalize_execution_steps(
                plan.get("steps"),
                instruction=instruction,
                inputs=ctx.get("inputs") if isinstance(ctx, dict) else None,
                outputs=output_files,
            )
            last_planned_steps = planned_steps
            code = _rewrite_workspace_paths(str(plan.get("code", "")), current_folder)
            session_step_mode = (
                isinstance(execution_session, dict)
                and execution_session_mode == "session"
                and execution_session_language in {"python", "r"}
                and _session_mode_has_step_code(planned_steps)
            )
            last_session_step_mode = session_step_mode
            session_resume_target_index = (
                _resolve_session_resume_target_index(
                    planned_steps,
                    execution_session_summary=execution_session_summary if isinstance(execution_session_summary, dict) else None,
                )
                if session_step_mode
                else 1
            )
            session_restore_step = None
            if execution_session_language == "python" and session_step_mode and session_resume_target_index > 1 and not execution_session_loaded_objects:
                try:
                    latest_checkpoint = get_latest_execution_session_checkpoint(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                    )
                    session_restore_step = _build_python_checkpoint_restore_step(
                        current_folder=current_folder,
                        checkpoint=latest_checkpoint,
                    )
                except Exception as checkpoint_err:
                    log_warning("[ExecutionSession] Failed to evaluate checkpoint restore:", checkpoint_err)
                    session_restore_step = None
            session_step_start_index = (
                session_resume_target_index
                if (
                    session_step_mode
                    and (
                        execution_session_loaded_objects
                        or session_restore_step is not None
                    )
                )
                else 1
            )
            last_resume_recommended_index = (
                session_step_start_index if session_step_mode and session_step_start_index > 1 else None
            )
            last_resume_recommended_title = (
                str(planned_steps[session_step_start_index - 1].get("title") or "").strip()
                if last_resume_recommended_index and 0 <= session_step_start_index - 1 < len(planned_steps)
                else ""
            )
            last_plan_execution_mode = "step_blocks" if session_step_mode else "consolidated_script"
            if session_step_mode and not code.strip():
                code = _synthesize_code_from_steps(planned_steps)
            disk_filename = _sanitize_code_filename(plan.get("code_filename", "script.py"))
            last_code_filename = disk_filename
            normalized_generated_code = code.strip()
            if previous_error and previous_generated_code and normalized_generated_code and normalized_generated_code == previous_generated_code:
                previous_error = (
                    "Generated code is unchanged from previous failed attempt. "
                    "Please modify path handling / input resolution based on last traceback."
                )
                logs.append("Generated code unchanged, requesting rewrite...")
                _log_push("error", previous_error)
                continue

            delegation_error = _detect_wrapper_script_delegation(
                code=code,
                code_filename=disk_filename,
                node_logs_rel_dir=node_logs_rel_dir,
            )
            if delegation_error:
                previous_error = delegation_error
                logs.append("Detected delegated wrapper script, requesting direct logic rewrite...")
                _log_push("error", previous_error)
                continue

            previous_generated_code = normalized_generated_code

            last_output_files = output_files
            last_plan_packages = [
                str(pkg.get("name", "")).strip()
                for pkg in plan.get("install", [])
                if isinstance(pkg, dict) and str(pkg.get("name", "")).strip()
            ]
            _log_push("log", f"Strategy: {strategy} | Outputs: {output_files}")
            if planned_steps:
                _log_push("log", f"[Execution Session] Planned steps: {len(planned_steps)}")
                for index, step in enumerate(planned_steps, start=1):
                    title = str(step.get("title") or f"Step {index}").strip()
                    goal = str(step.get("goal") or "").strip()
                    _log_push(
                        "log",
                        f"  Step {index}: {title}" + (f" - {goal[:180]}" if goal else ""),
                        {"execution_step_index": index},
                    )
            if isinstance(execution_session, dict):
                try:
                    first_step = planned_steps[0] if planned_steps else {}
                    update_execution_session_kernel_state(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                        metadata={
                            "planned_steps": planned_steps,
                            "plan_execution_mode": last_plan_execution_mode,
                            "confirmed_notebook_hash": confirmed_notebook_hash or None,
                            "confirmed_notebook_frozen": bool(confirmed_planned_steps),
                            "active_planned_step_index": (session_step_start_index if planned_steps else None),
                            "active_planned_step_title": (
                                str(planned_steps[session_step_start_index - 1].get("title") or "").strip()
                                if planned_steps and 0 <= session_step_start_index - 1 < len(planned_steps)
                                else str(first_step.get("title") or "").strip() or None
                            ),
                            "last_strategy": last_strategy,
                            "last_code_filename": last_code_filename,
                        },
                    )
                    execution_session_summary = build_execution_session_summary(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                    )
                    if execution_session_summary:
                        _log_push(
                            "log",
                            f"[Execution Session] Plan state updated: {execution_session_summary.get('planned_steps_total', 0)} planned step(s)",
                            {
                                "execution_session_id": str(execution_session.get("session_id") or ""),
                                "execution_session": execution_session_summary,
                            },
                        )
                except Exception as execution_session_plan_err:
                    log_warning("[ExecutionSession] Failed to store planned steps:", execution_session_plan_err)
            if planned_steps:
                first_step = (
                    planned_steps[session_step_start_index - 1]
                    if 0 <= session_step_start_index - 1 < len(planned_steps)
                    else planned_steps[0]
                )
                _log_push(
                    "log",
                    f"[Execution Session] Active planned step {session_step_start_index}/{len(planned_steps)}: {str(first_step.get('title') or f'Step {session_step_start_index}').strip()}",
                    {
                        "execution_plan_step_index": session_step_start_index,
                        "execution_plan_steps_total": len(planned_steps),
                        "execution_plan_step_title": str(first_step.get("title") or f"Step {session_step_start_index}").strip(),
                    },
                )
                if session_step_mode and session_step_start_index > 1:
                    _log_push(
                        "log",
                        f"[Execution Session] Resuming from planned step {session_step_start_index}/{len(planned_steps)} without rerunning earlier completed steps.",
                    )

            install_failed = False
            installed_packages_batch: list[dict[str, Any]] = []
            for pkg in plan.get("install", []):
                if not isinstance(pkg, dict):
                    continue
                package_request = _normalize_runtime_package_request(pkg)
                if not package_request:
                    continue
                pkg_name = package_request["name"]
                profile_name = package_request["profile_name"]
                lang = package_request["language"]
                version = package_request["version"]

                if _is_package_already_installed(
                    container_manager=container_manager,
                    container=container,
                    package_name=pkg_name,
                    language=lang,
                ):
                    _log_push("log", f"Package already present: {pkg_name} (skip install)")
                    _record_runtime_package(
                        package_name=profile_name,
                        package_type=lang,
                        version=version,
                        source="runtime_reuse",
                        increment_count=False,
                    )
                    continue

                if not install_authorized:
                    previous_error = (
                        f"Package requested by generated plan but not present in the saved runtime: {pkg_name}. "
                        "Normal task-card Run is not allowed to install packages automatically. "
                        "Use Package Manager / Train to install dependencies explicitly, or rewrite the task to use the existing runtime."
                    )
                    _log_push("error", f"Package unavailable and auto-install is disabled: {pkg_name}")
                    install_failed = True
                    break

                cmd = _build_runtime_package_install_command(package_name=pkg_name, language=lang, version=version)
                install_exit, install_output = container_manager.exec_command(container, cmd)
                if install_exit != 0:
                    previous_error = f"Package install failed: {pkg_name}\n{(install_output or '')[-1500:]}"
                    _log_push("error", f"Package install failed: {pkg_name}")
                    if install_output:
                        _log_push("error", install_output[:700])
                    install_failed = True
                    break
                _log_push("log", f"Installed package: {pkg_name}")
                installed_packages_batch.append(
                    {
                        "name": profile_name,
                        "language": lang,
                        "version": version,
                    }
                )

            if installed_packages_batch:
                recorded_count = _record_runtime_packages(
                    installed_packages_batch,
                    source="runtime_install",
                )
                if recorded_count:
                    _log_push("log", f"Updated package profile: {recorded_count} package(s)")
            if install_failed:
                continue

            if not code.strip():
                previous_error = "No code generated by LLM."
                logs.append(previous_error)
                continue

            missing_code_paths = _collect_missing_input_paths_from_code(
                code=code,
                runtime_folder=current_folder,
                output_dir=output_dir,
                node_logs_rel_dir=node_logs_rel_dir,
            )
            if missing_code_paths:
                path_lines = "\n".join(
                    f"- {item['literal']} -> {item['resolved_path']}" for item in missing_code_paths[:12]
                )
                previous_error = (
                    "Generated code references missing input paths before execution:\n"
                    f"{path_lines}\n"
                    "Fix by using existing inputs under /workspace/project_data and avoid hardcoded nonexistent sample folders."
                )
                logs.append("Generated code path preflight failed; retrying with error feedback.")
                _log_push("error", previous_error)
                continue

            last_code = code
            script_rel_path = ""
            if session_step_mode:
                _log_push(
                    "log",
                    (
                        f"[Execution Session] Running {len(planned_steps)} confirmed notebook cell(s) "
                        f"in a persistent {execution_session_language.upper()} session..."
                    ),
                )
                if execution_session_language == "python":
                    try:
                        ensure_python_execution_server(
                            current_folder,
                            str(execution_session.get("session_id") or ""),
                            container=container,
                        )
                    except Exception as server_err:
                        previous_error = f"Persistent execution session startup failed: {server_err}"
                        _log_push("error", previous_error)
                        continue

                step_events: list[dict[str, Any]] = []
                step_outputs: list[str] = []
                step_failed = False
                failed_step_index = 0
                failed_step_title = ""
                if session_restore_step is not None and session_step_start_index > 1:
                    _log_push(
                        "log",
                        f"[Execution Session] Restoring checkpoint before resuming step {session_step_start_index}/{len(planned_steps)}...",
                    )
                    try:
                        restore_response = execute_python_session_step(
                            current_folder,
                            str(execution_session.get("session_id") or ""),
                            container=container,
                            step_index=0,
                            title=str(session_restore_step.get("title") or "Restore checkpoint"),
                            goal=str(session_restore_step.get("goal") or "Restore runtime state"),
                            code=str(session_restore_step.get("code") or ""),
                        )
                    except Exception as restore_err:
                        previous_error = f"Checkpoint restore failed before resume: {restore_err}"
                        _log_push("error", previous_error)
                        step_failed = True
                    else:
                        restore_stdout = str(restore_response.get("stdout") or "").strip() if isinstance(restore_response, dict) else ""
                        if restore_stdout:
                            step_outputs.append(restore_stdout)
                        if not isinstance(restore_response, dict) or str(restore_response.get("status") or "").strip().lower() == "error":
                            restore_trace = (
                                str(restore_response.get("traceback") or restore_response.get("error") or "").strip()
                                if isinstance(restore_response, dict)
                                else ""
                            )
                            previous_error = (
                                f"Checkpoint restore failed before resume:\n{restore_trace[:3000]}"
                                if restore_trace
                                else "Checkpoint restore failed before resume."
                            )
                            _log_push("error", previous_error)
                            step_failed = True
                        else:
                            try:
                                kernel_state = get_execution_session_kernel_state(
                                    current_folder,
                                    str(execution_session.get("session_id") or ""),
                                )
                                restored_objects = [
                                    str(item).strip()
                                    for item in (restore_response.get("loaded_objects") or kernel_state.get("loaded_objects") or [])
                                    if str(item).strip()
                                ]
                            except Exception:
                                restored_objects = [
                                    str(item).strip()
                                    for item in (restore_response.get("loaded_objects") or [])
                                    if str(item).strip()
                                ]
                            update_execution_session_kernel_state(
                                current_folder,
                                str(execution_session.get("session_id") or ""),
                                status="ready",
                                loaded_objects=restored_objects,
                                metadata={
                                    "last_restored_checkpoint_path": str(session_restore_step.get("checkpoint_path") or ""),
                                    "last_restored_object_name": str(session_restore_step.get("object_name") or ""),
                                },
                            )
                            execution_session_loaded_objects = restored_objects
                            _log_push(
                                "log",
                                f"[Execution Session] Checkpoint restored. Resuming from planned step {session_step_start_index}/{len(planned_steps)}.",
                            )
                for step_index, step in enumerate(planned_steps, start=1):
                    if step_failed:
                        break
                    if step_index < session_step_start_index:
                        continue
                    step_title = str(step.get("title") or f"Step {step_index}").strip() or f"Step {step_index}"
                    step_goal = str(step.get("goal") or "").strip()
                    step_code = str(step.get("code") or "")
                    if not step_code.strip():
                        previous_error = f"Session step {step_index} is missing executable code."
                        _log_push("error", previous_error)
                        step_failed = True
                        failed_step_index = step_index
                        failed_step_title = step_title
                        break
                    _log_push(
                        "react_thought",
                        step_goal or step_title,
                        {
                            "turn_number": step_index,
                            "execution_plan_step_index": step_index,
                            "execution_plan_steps_total": len(planned_steps),
                        },
                    )
                    _log_push(
                        "react_code",
                        step_code,
                        {
                            "turn_number": step_index,
                            "title": step_title,
                            "filename": "",
                            "execution_plan_step_index": step_index,
                            "execution_plan_steps_total": len(planned_steps),
                        },
                    )
                    frozen_runtime_prelude = ""
                    frozen_runtime_log_dir = f"{container_output_dir.rstrip('/')}/logs"
                    if confirmed_planned_steps:
                        frozen_runtime_prelude = _build_frozen_cell_runtime_prelude(
                            language=execution_session_language,
                            task_id=str(task_id or "task"),
                            action_id=str(ctx.get("execution_action_id") or task_id or "task"),
                            output_dir=container_output_dir,
                            log_dir=frozen_runtime_log_dir,
                        )
                    try:
                        if execution_session_language == "r":
                            try:
                                response = execute_r_session_step(
                                    current_folder,
                                    str(execution_session.get("session_id") or ""),
                                    container=container,
                                    step_index=step_index,
                                    title=step_title,
                                    goal=step_goal,
                                    code=step_code,
                                    task_id=str(task_id or "task"),
                                    output_dir=container_output_dir,
                                    log_dir=(
                                        frozen_runtime_log_dir
                                        if confirmed_planned_steps
                                        else node_logs_container_dir
                                    ),
                                    **(
                                        {"runtime_prelude": frozen_runtime_prelude}
                                        if frozen_runtime_prelude
                                        else {}
                                    ),
                                )
                            except Exception as r_kernel_err:
                                if not _is_r_kernel_startup_failure(r_kernel_err):
                                    raise
                                _log_push(
                                    "log",
                                    "[Execution Session] R IRkernel unavailable; using Rscript snapshot fallback.",
                                )
                                response = _execute_r_incremental_session_step(
                                    container_manager=container_manager,
                                    container=container,
                                    project_folder=current_folder,
                                    session_id=str(execution_session.get("session_id") or ""),
                                    step_index=step_index,
                                    title=step_title,
                                    goal=step_goal,
                                    code=step_code,
                                    runtime_prelude=frozen_runtime_prelude,
                                )
                        else:
                            response = execute_python_session_step(
                                current_folder,
                                str(execution_session.get("session_id") or ""),
                                container=container,
                                step_index=step_index,
                                title=step_title,
                                goal=step_goal,
                                code=step_code,
                                **(
                                    {"runtime_prelude": frozen_runtime_prelude}
                                    if frozen_runtime_prelude
                                    else {}
                                ),
                            )
                    except Exception as step_exec_err:
                        previous_error = f"Persistent execution step failed to run: {step_exec_err}"
                        _log_push("error", previous_error)
                        step_failed = True
                        failed_step_index = step_index
                        failed_step_title = step_title
                        break

                    if isinstance(response, dict):
                        step_events.extend([item for item in (response.get("events") or []) if isinstance(item, dict)])
                        response_stdout = str(response.get("stdout") or "").strip()
                        response_stderr = str(response.get("stderr") or "").strip()
                        response_error = str(response.get("error") or "").strip()
                        response_traceback = str(response.get("traceback") or "").strip()
                        response_status = str(response.get("status") or "success").strip().lower()
                        if response_stdout:
                            step_outputs.append(response_stdout)
                        if response_stderr:
                            step_outputs.append(response_stderr)
                        session_turn_records.append(
                            {
                                "title": step_title,
                                "goal": step_goal,
                                "code": step_code,
                                "stdout": response_stdout,
                                "stderr": response_stderr,
                                "error": response_error,
                                "traceback": response_traceback,
                                "status": "error" if response_status == "error" else "success",
                                "output_files": _normalize_output_files(step.get("outputs", [])),
                                "display_outputs": _normalize_output_files(response.get("display_outputs", [])),
                            }
                        )
                        _log_push(
                            "react_result",
                            response_stdout[:4000] if response_stdout else response_stderr[:4000],
                            {
                                "turn_number": step_index,
                                "title": step_title,
                                "status": "error" if response_status == "error" else "success",
                                "stderr": response_stderr,
                                "error": response_error,
                                "traceback": response_traceback,
                                "execution_plan_step_index": step_index,
                                "execution_plan_steps_total": len(planned_steps),
                            },
                        )
                        try:
                            _write_session_notebook(
                                current_folder=current_folder,
                                node_logs_dir=node_logs_dir,
                                rel_out_dir=output_dir,
                                task_id=str(task_id or ""),
                                worker_type=str(worker_type or ""),
                                turn_records=session_turn_records,
                                language=execution_session_language,
                                runtime_mode=execution_runtime_mode,
                                kernel_backend=execution_kernel_backend,
                                output_files=last_output_files,
                            )
                        except Exception as notebook_err:
                            log_warning("[Worker][ConfirmedNB] Failed to persist notebook cell:", notebook_err)
                        if response_status == "error":
                            response_trace = response_traceback or response_error
                            previous_error = (
                                f"Step {step_index} failed: {step_title}\n{response_trace[:3000]}"
                                if response_trace
                                else f"Step {step_index} failed: {step_title}"
                            )
                            step_failed = True
                            failed_step_index = step_index
                            failed_step_title = step_title
                            break

                if step_failed and failed_step_index > 0:
                    has_failure_event = any(
                        str(event.get("type") or "").strip().lower() == "step_failed"
                        and int(event.get("index") or 0) == failed_step_index
                        for event in step_events
                        if isinstance(event, dict)
                    )
                    if not has_failure_event:
                        try:
                            kernel_state = get_execution_session_kernel_state(
                                current_folder,
                                str(execution_session.get("session_id") or ""),
                            )
                            failure_loaded_objects = [
                                str(item).strip()
                                for item in (kernel_state.get("loaded_objects") or [])
                                if str(item).strip()
                            ]
                        except Exception:
                            failure_loaded_objects = []
                        step_events.append(
                            {
                                "type": "step_failed",
                                "index": failed_step_index,
                                "title": failed_step_title or f"Step {failed_step_index}",
                                "goal": str(
                                    (
                                        planned_steps[failed_step_index - 1].get("goal")
                                        if 0 <= failed_step_index - 1 < len(planned_steps)
                                        else ""
                                    )
                                    or ""
                                ).strip(),
                                "error": previous_error or "Step failed",
                                "traceback": previous_error or "Step failed",
                                "loaded_objects": failure_loaded_objects,
                            }
                        )

                output = "\n\n".join([item for item in step_outputs if item]).strip()
                exit_code = 1 if step_failed else 0
                if isinstance(execution_session, dict):
                    try:
                        execution_session_summary = _replay_execution_session_step_events(
                            current_folder=current_folder,
                            execution_session=execution_session,
                            execution_session_cfg=(execution_session_cfg if isinstance(execution_session_cfg, dict) else None),
                            planned_steps=planned_steps,
                            step_events=step_events,
                            task_id=str(task_id or ""),
                            worker_type=worker_type,
                            last_strategy=last_strategy,
                            last_code_filename=last_code_filename,
                            _log_push=_log_push,
                        )
                    except Exception as session_step_err:
                        log_warning("[ExecutionSession] Failed to replay step events:", session_step_err)
            else:
                if isinstance(execution_session, dict) and execution_step is None:
                    execution_step = begin_execution_step(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                        title=str(task_id or instruction or "worker_task"),
                        summary=f"Worker task started for {worker_type}",
                        metadata={
                            "task_id": task_id,
                            "worker_type": worker_type,
                            "output_dir": output_dir,
                        },
                    )
                    _log_push(
                        "log",
                        f"[Execution Session] Step started: {execution_step.get('step_id')} - {execution_step.get('title')}",
                        {
                            "execution_session_id": str(execution_session.get("session_id") or ""),
                            "execution_step_id": str(execution_step.get("step_id") or ""),
                        },
                    )
                    update_execution_session_kernel_state(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                        status="running",
                        metadata={
                            "last_dispatch_status": "running",
                        },
                    )
                runtime_id = (
                    str(execution_session.get("session_id") or "").strip()
                    if isinstance(execution_session, dict)
                    else ""
                )
                runtime_dir = (
                    execution_session_dir_path(current_folder, runtime_id)
                    if runtime_id
                    else os.path.join(
                        current_folder,
                        ".biolab",
                        "runtime",
                        re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "task")).strip("._-") or "task",
                    )
                )
                runtime_scripts_dir = os.path.join(runtime_dir, "runtime_scripts")
                os.makedirs(runtime_scripts_dir, exist_ok=True)
                runtime_script_name = f"attempt_{attempt + 1}_{disk_filename}"
                runtime_script_path = os.path.join(runtime_scripts_dir, runtime_script_name)
                script_rel_path = os.path.relpath(runtime_script_path, current_folder).replace(os.sep, "/")
                with open(runtime_script_path, "w", encoding="utf-8") as f:
                    f.write(code)

                if disk_filename.lower().endswith(".py"):
                    run_cmd = f"cd /workspace/project_data && python3 -u {shlex.quote(script_rel_path)}"
                else:
                    run_cmd = f"cd /workspace/project_data && Rscript {shlex.quote(script_rel_path)}"

                _log_push("log", f"Running Notebook cell (Attempt {attempt + 1})...")
                # Push live cells so the Notebook tab shows the script while it runs.
                # Reuse the existing react_thought / react_code event types the frontend already handles.
                _log_push("react_thought", last_strategy or f"Running attempt {attempt + 1}", {
                    "turn_number": attempt + 1,
                })
                _log_push("react_code", code or "", {
                    "turn_number": attempt + 1,
                    "title": last_strategy or f"Attempt {attempt + 1}",
                    "filename": "",
                })
                try:
                    exit_code, output = container_manager.exec_command(container, run_cmd)
                finally:
                    try:
                        os.unlink(runtime_script_path)
                    except FileNotFoundError:
                        pass
                    except OSError as cleanup_err:
                        log_warning("[Worker] Failed to remove temporary runtime script:", cleanup_err)
                    script_rel_path = ""
            output = output or ""
            last_stdout = output

            if output.strip():
                _log_push("stdout", output[:1200] if len(output) > 1200 else output)

            if not session_step_mode:
                # Update and persist the one consolidated script cell. Confirmed
                # notebook execution records each real cell inside the loop above.
                _log_push("react_result", output[:4000] if output else "", {
                    "turn_number": attempt + 1,
                    "title": last_strategy or f"Attempt {attempt + 1}",
                    "status": "success" if exit_code == 0 else "error",
                    "stderr": "" if exit_code == 0 else f"Process exited with code {exit_code}",
                    "error": "" if exit_code == 0 else f"Process exited with code {exit_code}",
                    "traceback": "",
                })
                session_turn_records.append({
                    "title": last_strategy or f"Attempt {attempt + 1}",
                    "code": code or "",
                    "stdout": output,
                    "stderr": "",
                    "error": "" if exit_code == 0 else f"Process exited with code {exit_code}",
                    "traceback": "",
                    "status": "success" if exit_code == 0 else "error",
                })
            try:
                _write_session_notebook(
                    current_folder=current_folder,
                    node_logs_dir=node_logs_dir,
                    rel_out_dir=output_dir,
                    task_id=str(task_id or ""),
                    worker_type=str(worker_type or ""),
                    turn_records=session_turn_records,
                    language=execution_session_language,
                    runtime_mode=execution_runtime_mode,
                    kernel_backend=execution_kernel_backend,
                    output_files=last_output_files,
                    final_artifact=True,
                )
            except Exception as _nb_err:
                log_warning("[Worker][IncrNB] Failed to write incremental notebook:", _nb_err)

            if exit_code == 0:
                rel_out_dir = output_dir
                if rel_out_dir and output_files:
                    corrected: list[str] = []
                    for name in output_files:
                        if name.startswith(rel_out_dir):
                            corrected.append(name)
                            continue
                        clean_name = os.path.basename(name)
                        corrected_path = os.path.join(rel_out_dir, clean_name).replace("\\", "/")
                        corrected.append(corrected_path)
                        _log_push("log", f"Corrected output path: {name} -> {corrected_path}")
                    output_files = corrected
                discovered_outputs = _discover_output_files(current_folder, rel_out_dir)
                output_files = _merge_unique_paths(output_files, discovered_outputs)

                # Export Jupyter notebook from container script execution
                if session_turn_records:
                    try:
                        nb_rel = _write_session_notebook(
                            current_folder=current_folder,
                            node_logs_dir=node_logs_dir,
                            rel_out_dir=rel_out_dir,
                            task_id=str(task_id or ""),
                            worker_type=str(worker_type or ""),
                            turn_records=session_turn_records,
                            language=execution_session_language,
                            runtime_mode=execution_runtime_mode,
                            kernel_backend=execution_kernel_backend,
                            output_files=output_files,
                            final_artifact=True,
                        )
                        if nb_rel:
                            output_files = _merge_unique_paths(output_files, [nb_rel])
                            _log_push("log", f"[Notebook] Exported: {nb_rel}")
                    except Exception as _nb_err:
                        log_warning("[Worker] Failed to generate notebook:", _nb_err)

                execution_action_id = str(ctx.get("execution_action_id") or "").strip()
                execution_session_id = str((execution_session or {}).get("session_id") or "").strip()
                if execution_action_id and execution_session_id:
                    try:
                        update_execution_action_status(
                            current_folder,
                            execution_session_id,
                            execution_action_id,
                            status="reviewing",
                            summary="Execution finished. The Specialist is reading the actual outputs.",
                            output_files=output_files,
                        )
                    except Exception as review_state_err:
                        log_warning("[Result Review] Failed to mark action reviewing:", review_state_err)
                _log_push("log", "[Result Review] Specialist is reading the actual outputs and checking the task goal.")
                result_digest = review_execution_result(
                    client=client,
                    model=get_model_name_for_role("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")),
                    project_path=current_folder,
                    action_id=str(task_id or execution_action_id or "task"),
                    instruction=instruction,
                    completion_criteria=list(ctx.get("completion_criteria") or []),
                    stdout=output,
                    stderr="",
                    proposed_summary=last_strategy,
                    output_files=output_files,
                )
                result_chat_text = format_result_digest_for_chat(result_digest)
                goal_met = result_digest_completes_action(result_digest)
                goal_status = str(result_digest.get("goal_status") or "needs_review").strip().lower()
                _log_push(
                    "log",
                    f"[Result Review] goal_status={goal_status}; evidence={len(result_digest.get('evidence') or [])}",
                )

                if task_id:
                    _exec_summary = f"Completed container execution. Outputs: {', '.join((output_files or [])[:5]) or 'none'}."
                    _publish_plan_status(
                        project_path=plan_project_path,
                        task_id=task_id,
                        status=("success" if goal_met else "blocked"),
                        output_files=output_files or [],
                        clear_error=goal_met,
                        error_log=(None if goal_met else result_chat_text[:2_000]),
                        run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
                        schedule_downstream=(execution_mode != "manual" and goal_met),
                        extra_fields={"execution_summary": _exec_summary, "result_digest": result_digest},
                    )
                    try:
                        finding_summary = record_task_finding_summary(
                            project_path=plan_project_path,
                            task_id=str(task_id),
                            task_output=output,
                            execution_summary=_exec_summary,
                            strategy=last_strategy,
                            output_files=output_files or [],
                            worker_type=worker_type,
                            result_digest=result_digest,
                        )
                        if finding_summary:
                            from backend.services.biolab.project_flow_service import (
                                publish_plan_update as _publish_plan_update,
                            )
                            from backend.services.biolab.workspace.workspace_bundle_service import (
                                load_plan_json as _load_plan_json,
                            )

                            updated_plan = _load_plan_json(plan_project_path)
                            if isinstance(updated_plan, dict):
                                _publish_plan_update(plan_project_path, updated_plan)
                            _log_push("log", "[Science] Updated finding_summary.json")
                    except Exception as science_err:
                        log_warning("[Science] Failed to update finding summary:", science_err)

                append_chat_history(
                    stream_folder,
                    {
                        "id": str(int(time.time() * 1000)),
                        "role": "worker",
                        "workerType": worker_type,
                        "content": _build_worker_chat_execution_message(
                            status=("success" if goal_met else "needs_attention"),
                            instruction=instruction,
                            strategy=last_strategy,
                            detail_text=result_chat_text,
                            attempts=attempt + 1,
                        ),
                        "timestamp": int(time.time() * 1000),
                        "logs": structured_logs,
                    },
                )
                try:
                    from backend.routes.worker_routes import _append_worker_chat_message

                    _append_worker_chat_message(
                        stream_folder,
                        worker_type,
                        {
                            "id": f"worker_run_{int(time.time() * 1000)}",
                            "role": "worker",
                            "content": _build_worker_chat_execution_message(
                                status=("success" if goal_met else "needs_attention"),
                                instruction=instruction,
                                strategy=last_strategy,
                                detail_text=result_chat_text,
                                attempts=attempt + 1,
                            ),
                            "timestamp": int(time.time() * 1000),
                            "analysis_summary": (last_strategy or "")[:800],
                            "code": (code or "")[:12000],
                            "code_filename": last_code_filename or "",
                        },
                        worker_id=int(getattr(worker_record, "id", 0) or 0),
                        roster_entry_id=selected_roster_entry_id,
                    )
                except Exception as chat_err:
                    log_warning("[Worker Chat] Failed to append execution summary:", chat_err)

                if (
                    memory_system_enabled
                    and bool(worker_long_cfg.get("write_enabled", True))
                    and bool(worker_long_cfg.get("write_successes", True))
                ):
                    worker_memory.memorize(
                        worker_record.worker_name,
                        current_folder,
                        "successful_execution",
                        f"Code: {code}\nOutputs: {output_files}",
                        specialist_instance_id=specialist_instance_id or None,
                        specialist_profile_id=specialist_profile_id or None,
                    )

                if isinstance(execution_session, dict) and isinstance(execution_step, dict):
                    checkpoint_cfg = execution_session_cfg if isinstance(execution_session_cfg, dict) else {}
                    checkpoint_id = None
                    if bool(checkpoint_cfg.get("auto_checkpoint_enabled", True)):
                        checkpoint_candidate = _select_execution_checkpoint_candidate(output_files)
                        checkpoint_extensions = {
                            str(item or "").strip().lower()
                            for item in (checkpoint_cfg.get("checkpoint_extensions") or [])
                            if str(item or "").strip()
                        }
                        if checkpoint_candidate:
                            suffix = Path(checkpoint_candidate).suffix.lower()
                            if not checkpoint_extensions or suffix in checkpoint_extensions:
                                checkpoint = record_execution_checkpoint(
                                    current_folder,
                                    str(execution_session.get("session_id") or ""),
                                    label=f"{task_id or 'task'}_attempt_{attempts_used}",
                                    relative_path=checkpoint_candidate,
                                    metadata={
                                        "task_id": task_id,
                                        "worker_type": worker_type,
                                        "attempt": attempts_used,
                                        "preferred_restore_object": _pick_restore_object_name(checkpoint_candidate, []),
                                    },
                                    max_checkpoints=int(checkpoint_cfg.get("max_checkpoints_per_session") or 0),
                                )
                                checkpoint_id = str(checkpoint.get("checkpoint_id") or "").strip() or None
                    complete_execution_step(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                        str(execution_step.get("step_id") or ""),
                        summary=result_chat_text[:2_000],
                        checkpoint_id=checkpoint_id,
                    )
                    update_execution_session_kernel_state(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                        status="idle",
                        metadata={
                            "last_dispatch_status": ("completed" if goal_met else "needs_attention"),
                            "last_task_id": task_id,
                            "last_output_files": list(output_files),
                            "last_code_filename": last_code_filename,
                            "planned_steps": planned_steps,
                            "plan_execution_mode": last_plan_execution_mode,
                            "active_planned_step_index": None,
                            "active_planned_step_title": None,
                            "last_completed_planned_step_index": (len(planned_steps) if planned_steps else None),
                            "last_completed_planned_step_title": (
                                str(planned_steps[-1].get("title") or "").strip() if planned_steps else None
                            ),
                            "last_failed_planned_step_index": None,
                            "last_failed_planned_step_title": None,
                            "resume_recommended_step_index": None,
                            "resume_recommended_step_title": None,
                        },
                    )
                    execution_session_summary = build_execution_session_summary(
                        current_folder,
                        str(execution_session.get("session_id") or ""),
                    )

                _log_push(
                    "done",
                    ("Task completed successfully" if goal_met else "Execution completed; result needs attention"),
                    {
                        "output": output,
                        "code": code,
                        "output_files": list(output_files),
                        "summary": result_chat_text,
                        "result_digest": result_digest,
                        "execution_session": execution_session_summary,
                        "execution_plan_steps": last_planned_steps,
                    },
                )
                try:
                    _write_task_result(
                        current_folder=current_folder,
                        task_id=str(task_id or ""),
                        payload={
                            "task_id": task_id,
                            "status": "success",
                            "attempt": attempt + 1,
                            "code_file": script_rel_path,
                            "output_dir": rel_out_dir,
                            "output_files": output_files,
                            "result_digest": result_digest,
                        },
                    )
                except Exception as summary_err:
                    log_warning("[Worker] Failed to write hidden task summary:", summary_err)
                return {
                    "status": "success",
                    "code": code,
                    "stdout": output,
                    "output_files": output_files,
                    "error": "",
                    "error_hint": "",
                    "attempts": attempt + 1,
                    "logs": logs,
                    "execution_session": execution_session_summary,
                    "execution_plan_steps": last_planned_steps,
                    "result_digest": result_digest,
                    "goal_status": goal_status,
                }

            previous_error = output[-2000:] if output else f"Exit code {exit_code}"
            _log_push("error", f"Exit code {exit_code}")
            if output:
                _log_push("error", output[:800])

            if confirmed_planned_steps:
                logs.append(
                    "The frozen confirmed notebook failed; no code was regenerated or retried."
                )
                break

            try:
                ana_resp = client.chat.completions.create(
                    model=get_model_name_for_role("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")),
                    messages=[
                        {
                            "role": "user",
                            "content": (
                                "Is this error fixable by code rewrite?\n"
                                f"Error:\n{previous_error[:1500]}\n"
                                "Return JSON: {\"fixable\": true/false, \"reason\": \"...\"}"
                            ),
                        }
                    ],
                    temperature=0,
                    response_format={"type": "json_object"},
                )
                ana_res = json.loads(ana_resp.choices[0].message.content)
                if not ana_res.get("fixable", True):
                    logs.append(f"Unfixable: {ana_res.get('reason', '')}")
                    break
                logs.append(f"Fixable: {ana_res.get('reason', '')}")
            except Exception as analysis_err:
                log_warning("[Worker] Error analysis failed:", analysis_err)
                logs.append("Error analysis failed; retrying anyway")

        except Exception as e:
            previous_error = f"System Error: {e}"
            logs.append(previous_error)

    if task_id:
        _publish_plan_status(
            project_path=plan_project_path,
            task_id=task_id,
            status="error",
            error_log=(previous_error or "Unknown error"),
            run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
            schedule_downstream=(execution_mode != "manual"),
        )

    append_chat_history(
        stream_folder,
        {
            "id": str(int(time.time() * 1000)),
            "role": "worker",
            "workerType": worker_type,
            "content": _build_worker_chat_execution_message(
                status="error",
                instruction=instruction,
                strategy=last_strategy,
                detail_text=(previous_error or "Unknown error"),
                attempts=(attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
                error_hint=_classify_error_hint(previous_error),
            ),
            "timestamp": int(time.time() * 1000),
            "logs": structured_logs,
        },
    )
    try:
        from backend.routes.worker_routes import _append_worker_chat_message

        _append_worker_chat_message(
            stream_folder,
            worker_type,
            {
                "id": f"worker_run_{int(time.time() * 1000)}",
                "role": "worker",
                "content": _build_worker_chat_execution_message(
                    status="error",
                    instruction=instruction,
                    strategy=last_strategy,
                    detail_text=(previous_error or "Unknown error"),
                    attempts=(attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
                    error_hint=_classify_error_hint(previous_error),
                ),
                "timestamp": int(time.time() * 1000),
                "analysis_summary": (last_strategy or "")[:800],
                "code": (last_code or "")[:12000],
                "code_filename": last_code_filename or "",
            },
            worker_id=int(getattr(worker_record, "id", 0) or 0),
            roster_entry_id=selected_roster_entry_id,
        )
    except Exception as chat_err:
        log_warning("[Worker Chat] Failed to append failure summary:", chat_err)
    if isinstance(execution_session, dict) and isinstance(execution_step, dict):
        try:
            fail_execution_step(
                current_folder,
                str(execution_session.get("session_id") or ""),
                str(execution_step.get("step_id") or ""),
                error=previous_error or "Unknown error",
                summary=f"Task failed after {attempts_used or 0} attempt(s).",
            )
            update_execution_session_kernel_state(
                current_folder,
                str(execution_session.get("session_id") or ""),
                status="error",
                metadata={
                    "last_dispatch_status": "failed",
                    "last_task_id": task_id,
                    "last_error_hint": _classify_error_hint(previous_error),
                    "last_code_filename": last_code_filename,
                    "planned_steps": last_planned_steps,
                    "plan_execution_mode": last_plan_execution_mode,
                    "active_planned_step_index": None,
                    "active_planned_step_title": None,
                    "last_failed_planned_step_index": (
                        last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                    ),
                    "last_failed_planned_step_title": (
                        last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                    ),
                    "resume_recommended_step_index": (
                        last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                    ),
                    "resume_recommended_step_title": (
                        last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                    ),
                },
            )
            execution_session_summary = build_execution_session_summary(
                current_folder,
                str(execution_session.get("session_id") or ""),
            )
        except Exception as execution_session_err:
            log_warning("[ExecutionSession] Failed to persist error state:", execution_session_err)
    elif isinstance(execution_session, dict):
        try:
            update_execution_session_kernel_state(
                current_folder,
                str(execution_session.get("session_id") or ""),
                status="error",
                metadata={
                    "last_dispatch_status": "failed",
                    "last_task_id": task_id,
                    "last_error_hint": _classify_error_hint(previous_error),
                    "last_code_filename": last_code_filename,
                    "planned_steps": last_planned_steps,
                    "plan_execution_mode": last_plan_execution_mode,
                    "active_planned_step_index": None,
                    "active_planned_step_title": None,
                    "last_failed_planned_step_index": (
                        last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                    ),
                    "last_failed_planned_step_title": (
                        last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                    ),
                    "resume_recommended_step_index": (
                        last_resume_recommended_index if last_session_step_mode and last_resume_recommended_index else None
                    ),
                    "resume_recommended_step_title": (
                        last_resume_recommended_title if last_session_step_mode and last_resume_recommended_title else None
                    ),
                },
            )
            execution_session_summary = build_execution_session_summary(
                current_folder,
                str(execution_session.get("session_id") or ""),
            )
        except Exception as execution_session_err:
            log_warning("[ExecutionSession] Failed to persist session-only error state:", execution_session_err)

    _log_push(
        "error",
        f"Task failed: {(previous_error or 'Unknown')[:200]}",
        {
            "message": previous_error or "Unknown error",
            "execution_session": execution_session_summary,
            "execution_plan_steps": last_planned_steps,
        },
    )
    try:
        _write_task_result(
            current_folder=current_folder,
            task_id=str(task_id or ""),
            payload={
                "task_id": task_id,
                "status": "error",
                "attempt": (attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
                "output_dir": output_dir,
                "output_files": last_output_files,
                "error": previous_error or "Unknown error",
            },
        )
    except Exception as summary_err:
        log_warning("[Worker] Failed to write hidden task error summary:", summary_err)

    try:
        record_worker_skill_run(
            worker_id=worker_record.id,
            task_id=(str(task_id) if task_id is not None else None),
            project_path=current_folder,
            instruction=instruction,
            status="error",
            skills=worker_reference_skill_records,
            output_files=last_output_files,
            error=previous_error or "Unknown error",
            run_id=(int(run_id) if isinstance(run_id, int) and run_id > 0 else None),
        )
    except Exception as provenance_err:
        log_warning("[Worker][SkillRun] Failed to record terminal error provenance:", provenance_err)

    return {
        "status": "error",
        "code": last_code,
        "stdout": last_stdout,
        "output_files": last_output_files,
        "error": previous_error or "Unknown error",
        "error_hint": _classify_error_hint(previous_error),
        "attempts": (attempts_used if attempts_used > 0 else (1 if fail_fast_missing_inputs else 0)),
        "logs": logs,
        "execution_session": execution_session_summary,
        "execution_plan_steps": last_planned_steps,
    }
