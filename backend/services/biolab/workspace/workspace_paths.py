from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable

BIOLAB_DIR_NAME = ".biolab"
WORKSPACE_LAYOUT_VERSION = 2
_PRIVATE_PATH_CHAR_MAP = str.maketrans({
    "\uf03a": ":",
    "\uf05c": "\\",
})

CHAT_HISTORY_FILE = "chat_history.jsonl"
PLAN_FILE = "plan.json"
PROFILE_FILE = "profile.md"
GOALS_FILE = "goals.md"
MEMORY_SUMMARY_FILE = "memory_summary.md"
WORKER_CHAT_DIR = "worker_chat"
ARTIFACTS_FILE = "artifacts.jsonl"
FILE_INDEX_FILE = "file_index.json"
RUNS_DIR = "runs"
RUN_FILE = "run.json"
RUN_EVENTS_FILE = "events.jsonl"
RUN_ARTIFACTS_FILE = "artifacts.jsonl"
RUN_APPROVALS_FILE = "approvals.json"
RUN_NODE_RUNS_DIR = "node_runs"
EXECUTION_SESSIONS_DIR = "execution_sessions"
EXECUTION_SESSION_FILE = "session.json"
EXECUTION_SESSION_STEPS_FILE = "steps.json"
EXECUTION_SESSION_KERNEL_STATE_FILE = "kernel_state.json"
EXECUTION_SESSION_CHECKPOINTS_DIR = "checkpoints"
SCI_NAVI_DIR = "sci_navi"
SCI_NAVI_SESSIONS_DIR = "sessions"
SCI_NAVI_STATE_FILE = "state.json"
SCI_NAVI_TURNS_FILE = "turns.jsonl"
SCI_NAVI_TASK_CARDS_DIR = "proposed_task_cards"
PROJECT_REFERENCES_FILE = "project_references.json"
WORKSPACE_MANIFEST_FILE = "manifest.json"
STATE_DIR = "state"
STATE_FILE = "state.json"
STATE_SNAPSHOTS_DIR = "snapshots"
TASKS_DIR = "tasks"
TASK_RESULT_FILE = "latest_result.json"
SESSIONS_DIR = "sessions"
ARTIFACT_INDEX_DIR = "artifacts"
REPORTS_DIR = "reports"
RUNTIME_DIR = "runtime"
RECOVERY_DIR = "recovery"
CACHE_DIR = "cache"

LEGACY_CHAT_FILES = (".biolab_history.jsonl", ".biolab_history.json")
LEGACY_PROFILE_FILES = (".biolab_profile.md",)
LEGACY_GOAL_FILES = (".biolab_goals.md", ".bioprofile.md")
PROJECT_ROOT = str(Path(__file__).resolve().parents[4])


def _normalize_project_path(project_path: str) -> str:
    raw = str(project_path or "").strip()
    if not raw:
        return ""
    text = raw.translate(_PRIVATE_PATH_CHAR_MAP).strip()
    unix_like = text.replace("\\", "/")
    win_match = re.match(r"^([a-zA-Z]):[\\/](.*)$", text)
    unix_match = re.match(r"^/mnt/([a-zA-Z])/(.*)$", unix_like)
    app_match = re.match(r"^/(?:app|workspace)/files(?:/(.*))?$", unix_like)

    if os.name == "nt":
        if unix_match:
            drive, rest = unix_match.groups()
            rest_windows = rest.replace("/", "\\")
            text = f"{drive.upper()}:\\{rest_windows}"
    else:
        if win_match:
            drive, rest = win_match.groups()
            rest_unix = rest.replace("\\", "/")
            text = f"/mnt/{drive.lower()}/{rest_unix}"
        elif app_match:
            suffix = str(app_match.group(1) or "").strip("/")
            if not suffix:
                # /app/files or /workspace/files with no subpath → the files root, not a valid project
                return ""
            text = os.path.join(PROJECT_ROOT, "files", *[part for part in suffix.split("/") if part])
        elif text.startswith("\\mnt\\") or text.startswith("/mnt/"):
            text = unix_like

    try:
        resolved = os.path.abspath(text)
    except Exception:
        return text

    # Reject the application root itself or its direct parent — only project subfolders are valid
    _app_root = os.path.abspath(PROJECT_ROOT)
    _files_root = os.path.join(_app_root, "files")
    if resolved in (_app_root, _files_root):
        return ""

    return resolved


def biolab_dir(project_path: str) -> str:
    base = _normalize_project_path(project_path)
    return os.path.join(base, BIOLAB_DIR_NAME) if base else ""


def ensure_biolab_dir(project_path: str) -> str:
    path = biolab_dir(project_path)
    if not path:
        return ""
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def workspace_path(project_path: str, filename: str) -> str:
    base = ensure_biolab_dir(project_path)
    return os.path.join(base, filename) if base else ""


def _workspace_dir_path(project_path: str, dirname: str) -> str:
    base = ensure_biolab_dir(project_path)
    if not base:
        return ""
    path = os.path.join(base, dirname)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def _legacy_dir_or_new(project_path: str, legacy_dirname: str, new_path: str) -> str:
    root = ensure_biolab_dir(project_path)
    if not root:
        return ""
    legacy = os.path.join(root, legacy_dirname)
    if os.path.isdir(legacy):
        return legacy
    return new_path


def _legacy_file_or_new(project_path: str, legacy_filename: str, new_path: str) -> str:
    root = ensure_biolab_dir(project_path)
    if not root:
        return ""
    legacy = os.path.join(root, legacy_filename)
    if os.path.isfile(legacy):
        return legacy
    return new_path


def workspace_manifest_path(project_path: str) -> str:
    return workspace_path(project_path, WORKSPACE_MANIFEST_FILE)


def state_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, STATE_DIR)


def state_file_path(project_path: str) -> str:
    base = state_dir_path(project_path)
    return os.path.join(base, STATE_FILE) if base else ""


def state_snapshots_dir_path(project_path: str) -> str:
    base = state_dir_path(project_path)
    if not base:
        return ""
    path = os.path.join(base, STATE_SNAPSHOTS_DIR)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def state_snapshot_path(project_path: str, document_name: str) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(document_name or "").strip())
    safe_name = safe_name.strip("._-") or "document"
    base = state_snapshots_dir_path(project_path)
    return os.path.join(base, f"{safe_name}.json") if base else ""


def tasks_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, TASKS_DIR)


def task_result_path(project_path: str, task_id: str, *, ensure_parent: bool = True) -> str:
    safe_task_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(task_id or "").strip())
    safe_task_id = safe_task_id.strip("._-") or "task"
    if ensure_parent:
        base = tasks_dir_path(project_path)
    else:
        workspace_root = biolab_dir(project_path)
        base = os.path.join(workspace_root, TASKS_DIR) if workspace_root else ""
    if not base:
        return ""
    task_dir = os.path.join(base, safe_task_id)
    if ensure_parent:
        try:
            os.makedirs(task_dir, exist_ok=True)
        except Exception:
            return os.path.join(task_dir, TASK_RESULT_FILE)
    return os.path.join(task_dir, TASK_RESULT_FILE)


def sessions_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, SESSIONS_DIR)


def artifact_index_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, ARTIFACT_INDEX_DIR)


def reports_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, REPORTS_DIR)


def runtime_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, RUNTIME_DIR)


def recovery_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, RECOVERY_DIR)


def cache_dir_path(project_path: str) -> str:
    return _workspace_dir_path(project_path, CACHE_DIR)


def chat_history_path(project_path: str) -> str:
    return _legacy_file_or_new(
        project_path,
        CHAT_HISTORY_FILE,
        os.path.join(sessions_dir_path(project_path), CHAT_HISTORY_FILE),
    )


def plan_path(project_path: str) -> str:
    return workspace_path(project_path, PLAN_FILE)


def profile_path(project_path: str) -> str:
    return workspace_path(project_path, PROFILE_FILE)


def goals_path(project_path: str) -> str:
    return workspace_path(project_path, GOALS_FILE)


def memory_summary_path(project_path: str) -> str:
    return workspace_path(project_path, MEMORY_SUMMARY_FILE)


def artifacts_path(project_path: str) -> str:
    return _legacy_file_or_new(
        project_path,
        ARTIFACTS_FILE,
        os.path.join(artifact_index_dir_path(project_path), "index.jsonl"),
    )


def project_references_path(project_path: str) -> str:
    return _legacy_file_or_new(
        project_path,
        PROJECT_REFERENCES_FILE,
        os.path.join(artifact_index_dir_path(project_path), PROJECT_REFERENCES_FILE),
    )


def file_index_path(project_path: str) -> str:
    return _legacy_file_or_new(
        project_path,
        FILE_INDEX_FILE,
        os.path.join(cache_dir_path(project_path), FILE_INDEX_FILE),
    )


def runs_path(project_path: str) -> str:
    path = _legacy_dir_or_new(
        project_path,
        RUNS_DIR,
        os.path.join(runtime_dir_path(project_path), RUNS_DIR),
    )
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def _run_dir_name(run_id: int) -> str:
    try:
        safe_run_id = max(0, int(run_id))
    except Exception:
        safe_run_id = 0
    return f"run_{safe_run_id:06d}"


def run_dir_path(project_path: str, run_id: int) -> str:
    base = runs_path(project_path)
    if not base:
        return ""
    path = os.path.join(base, _run_dir_name(run_id))
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def run_file_path(project_path: str, run_id: int) -> str:
    base = run_dir_path(project_path, run_id)
    return os.path.join(base, RUN_FILE) if base else ""


def run_events_path(project_path: str, run_id: int) -> str:
    base = run_dir_path(project_path, run_id)
    return os.path.join(base, RUN_EVENTS_FILE) if base else ""


def run_artifacts_path(project_path: str, run_id: int) -> str:
    base = run_dir_path(project_path, run_id)
    return os.path.join(base, RUN_ARTIFACTS_FILE) if base else ""


def run_approvals_path(project_path: str, run_id: int) -> str:
    base = run_dir_path(project_path, run_id)
    return os.path.join(base, RUN_APPROVALS_FILE) if base else ""


def run_node_runs_dir_path(project_path: str, run_id: int) -> str:
    base = run_dir_path(project_path, run_id)
    if not base:
        return ""
    path = os.path.join(base, RUN_NODE_RUNS_DIR)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def execution_sessions_dir_path(project_path: str) -> str:
    path = _legacy_dir_or_new(
        project_path,
        EXECUTION_SESSIONS_DIR,
        os.path.join(sessions_dir_path(project_path), "execution"),
    )
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def sci_navi_dir_path(project_path: str) -> str:
    path = _legacy_dir_or_new(
        project_path,
        SCI_NAVI_DIR,
        os.path.join(sessions_dir_path(project_path), SCI_NAVI_DIR),
    )
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def sci_navi_state_path(project_path: str) -> str:
    base = sci_navi_dir_path(project_path)
    return os.path.join(base, SCI_NAVI_STATE_FILE) if base else ""


def sci_navi_sessions_dir_path(project_path: str) -> str:
    base = sci_navi_dir_path(project_path)
    if not base:
        return ""
    path = os.path.join(base, SCI_NAVI_SESSIONS_DIR)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def _safe_sci_navi_name(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip())
    safe = safe.strip("._-")
    return safe or "sci_navi_unknown"


def sci_navi_session_dir_path(project_path: str, session_id: str) -> str:
    base = sci_navi_sessions_dir_path(project_path)
    if not base:
        return ""
    path = os.path.join(base, _safe_sci_navi_name(session_id))
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def sci_navi_session_file_path(project_path: str, session_id: str) -> str:
    base = sci_navi_session_dir_path(project_path, session_id)
    return os.path.join(base, EXECUTION_SESSION_FILE) if base else ""


def sci_navi_turns_path(project_path: str, session_id: str) -> str:
    base = sci_navi_session_dir_path(project_path, session_id)
    return os.path.join(base, SCI_NAVI_TURNS_FILE) if base else ""


def sci_navi_task_cards_dir_path(project_path: str) -> str:
    root = ensure_biolab_dir(project_path)
    legacy_sci_navi = os.path.join(root, SCI_NAVI_DIR) if root else ""
    if legacy_sci_navi and os.path.isdir(legacy_sci_navi):
        path = os.path.join(legacy_sci_navi, SCI_NAVI_TASK_CARDS_DIR)
    else:
        path = os.path.join(tasks_dir_path(project_path), SCI_NAVI_TASK_CARDS_DIR)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def sci_navi_task_card_path(project_path: str, card_id: str) -> str:
    base = sci_navi_task_cards_dir_path(project_path)
    if not base:
        return ""
    return os.path.join(base, f"{_safe_sci_navi_name(card_id)}.json")


def _execution_session_dir_name(session_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(session_id or "").strip())
    safe = safe.strip("._-")
    return safe or "session_unknown"


def execution_session_dir_path(project_path: str, session_id: str) -> str:
    base = execution_sessions_dir_path(project_path)
    if not base:
        return ""
    path = os.path.join(base, _execution_session_dir_name(session_id))
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def execution_session_file_path(project_path: str, session_id: str) -> str:
    base = execution_session_dir_path(project_path, session_id)
    return os.path.join(base, EXECUTION_SESSION_FILE) if base else ""


def execution_session_steps_path(project_path: str, session_id: str) -> str:
    base = execution_session_dir_path(project_path, session_id)
    return os.path.join(base, EXECUTION_SESSION_STEPS_FILE) if base else ""


def execution_session_kernel_state_path(project_path: str, session_id: str) -> str:
    base = execution_session_dir_path(project_path, session_id)
    return os.path.join(base, EXECUTION_SESSION_KERNEL_STATE_FILE) if base else ""


def execution_session_checkpoints_dir_path(project_path: str, session_id: str) -> str:
    base = execution_session_dir_path(project_path, session_id)
    if not base:
        return ""
    path = os.path.join(base, EXECUTION_SESSION_CHECKPOINTS_DIR)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def _sanitize_worker_type(value: str) -> str:
    safe = re.sub(r"[^\w.-]+", "_", str(value or "").strip())
    return safe.strip("._") or "worker"


def _worker_history_scope_name(
    worker_type: str,
    *,
    worker_id: int | None = None,
    roster_entry_id: str | None = None,
) -> str:
    safe_entry_id = _sanitize_worker_type(str(roster_entry_id or "").strip())
    if safe_entry_id and safe_entry_id != "worker":
        return f"roster_{safe_entry_id}"
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id > 0:
        return f"worker_{safe_worker_id}"
    return f"type_{_sanitize_worker_type(worker_type)}"


def worker_chat_history_path(
    project_path: str,
    worker_type: str,
    *,
    worker_id: int | None = None,
    roster_entry_id: str | None = None,
) -> str:
    chat_dir = worker_chat_dir_path(project_path)
    if not chat_dir:
        return ""
    safe = _worker_history_scope_name(
        worker_type,
        worker_id=worker_id,
        roster_entry_id=roster_entry_id,
    )
    return os.path.join(chat_dir, f"{safe}.jsonl")


def worker_chat_dir_path(project_path: str) -> str:
    path = _legacy_dir_or_new(
        project_path,
        WORKER_CHAT_DIR,
        os.path.join(sessions_dir_path(project_path), WORKER_CHAT_DIR),
    )
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        return path
    return path


def legacy_chat_paths(project_path: str) -> list[str]:
    base = str(project_path or "").strip()
    return [os.path.join(base, name) for name in LEGACY_CHAT_FILES if base]


def legacy_profile_paths(project_path: str) -> list[str]:
    base = str(project_path or "").strip()
    return [os.path.join(base, name) for name in LEGACY_PROFILE_FILES if base]


def legacy_goal_paths(project_path: str) -> list[str]:
    base = str(project_path or "").strip()
    return [os.path.join(base, name) for name in LEGACY_GOAL_FILES if base]


def first_existing_path(candidates: Iterable[str]) -> str | None:
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return None
