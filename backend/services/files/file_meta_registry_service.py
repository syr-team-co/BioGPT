from __future__ import annotations

import json
import mimetypes
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.biolab.workspace.workspace_paths import (
    biolab_dir,
    ensure_biolab_dir,
    file_index_path,
)
from backend.services.files.file_share_pack_context_service import build_share_pack_source_summary
from backend.services.shared.job_state_service import (
    JOB_STATUS_FAILED,
    JOB_STATUS_PENDING,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    JOB_STATUS_TIMEOUT,
    can_transition_status,
    get_job_timeout_seconds,
    job_log_path,
    normalize_job_status,
    utc_now,
)

BASE_DIR = str(Path(__file__).resolve().parents[3])
FILES_DIR = os.path.abspath(os.path.join(BASE_DIR, "files"))


def _now_iso() -> str:
    return utc_now().isoformat()


def _dt_from_value(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except Exception:
        return None


def _normalize_path(path: str) -> str:
    return str(path or "").strip().replace("\\", "/").rstrip("/")


def _is_windows_abs_path(path: str) -> bool:
    return bool(re.match(r"^[a-zA-Z]:[\\/]", str(path or "").strip()))


def _to_local_host_path(path: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        return raw
    app_match = re.match(r"^/(?:app|workspace)/files(?:/(.*))?$", raw.replace("\\", "/"))
    if app_match:
        suffix = str(app_match.group(1) or "").strip("/")
        if not suffix:
            return FILES_DIR
        return os.path.join(FILES_DIR, *[part for part in suffix.split("/") if part])
    win_match = re.match(r"^([a-zA-Z]):[\\/](.*)$", raw)
    if win_match:
        drive, rest = win_match.groups()
        rest_unix = rest.replace("\\", "/")
        return f"/mnt/{drive.lower()}/{rest_unix}"
    return raw


def _path_candidates(path: str) -> list[str]:
    raw = str(path or "").strip()
    if not raw:
        return []
    candidates: list[str] = []

    def add(value: str) -> None:
        text = str(value or "").strip()
        if text and text not in candidates:
            candidates.append(text)

    add(raw)
    add(raw.replace("\\", "/"))
    add(raw.replace("/", "\\"))
    try:
        add(os.path.abspath(raw))
    except Exception:
        pass
    try:
        add(os.path.realpath(raw))
    except Exception:
        pass

    unix_match = re.match(r"^/mnt/([a-zA-Z])/(.*)$", raw.replace("\\", "/"))
    if unix_match:
        drive, rest = unix_match.groups()
        rest_windows = rest.replace("/", "\\")
        add(f"{drive.upper()}:\\{rest_windows}")
    app_match = re.match(r"^/(?:app|workspace)/files(?:/(.*))?$", raw.replace("\\", "/"))
    if app_match:
        suffix = str(app_match.group(1) or "").strip("/")
        if suffix:
            host_path = os.path.join(FILES_DIR, *[part for part in suffix.split("/") if part])
        else:
            host_path = FILES_DIR
        add(host_path)
        add(host_path.replace("\\", "/"))
    win_match = re.match(r"^([a-zA-Z]):[\\/](.*)$", raw)
    if win_match:
        drive, rest = win_match.groups()
        rest_unix = rest.replace("\\", "/")
        add(f"/mnt/{drive.lower()}/{rest_unix}")
        normalized_files = FILES_DIR.replace("\\", "/").rstrip("/")
        win_as_unix = f"/mnt/{drive.lower()}/{rest_unix}"
        if win_as_unix.lower().startswith(normalized_files.lower()):
            suffix = win_as_unix[len(normalized_files):].lstrip("/")
            add(f"/app/files/{suffix}" if suffix else "/app/files")
            add(f"/workspace/files/{suffix}" if suffix else "/workspace/files")
    return candidates


def _registry_root() -> str:
    path = os.path.join(BASE_DIR, "instance", "biolab_registry")
    os.makedirs(path, exist_ok=True)
    return path


def _global_index_path() -> str:
    return os.path.join(_registry_root(), "file_meta_index.json")


def _read_json(path: str, default: Any = None) -> Any:
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _write_json_atomic(path: str, payload: Any) -> None:
    if not str(path or "").strip():
        raise ValueError("Cannot write file registry index: project_path does not resolve to a .biolab directory")
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
    os.replace(tmp_path, path)


def _project_root_from_storage_path(storage_path: str) -> str:
    path = os.path.abspath(_to_local_host_path(storage_path))
    if not path:
        return ""
    current = path if os.path.isdir(path) else os.path.dirname(path)
    while current and os.path.dirname(current) != current:
        if os.path.exists(os.path.join(current, ".biolab")):
            return current
        current = os.path.dirname(current)

    norm_files = _normalize_path(FILES_DIR)
    norm_target = _normalize_path(path)
    if norm_target.startswith(norm_files + "/"):
        tail = norm_target[len(norm_files) + 1 :]
        first = tail.split("/", 1)[0]
        if first:
            candidate_project = os.path.join(FILES_DIR, first)
            if os.path.isfile(candidate_project):
                return FILES_DIR
            return candidate_project
    return path if os.path.isdir(path) else os.path.dirname(path)


def resolve_project_path(path: str, project_path: str | None = None) -> str:
    explicit = str(project_path or "").strip()
    if explicit:
        return os.path.abspath(_to_local_host_path(explicit))
    return _project_root_from_storage_path(path)


def _default_project_index(project_path: str) -> dict[str, Any]:
    normalized_project = os.path.abspath(_to_local_host_path(project_path))
    return {
        "schema_version": 1,
        "project_path": normalized_project,
        "updated_at": _now_iso(),
        "files": [],
        "data_texts": [],
        "meta_texts": [],
        "jobs": [],
    }


def load_project_file_index(project_path: str) -> dict[str, Any]:
    normalized_project = os.path.abspath(_to_local_host_path(project_path))
    path = file_index_path(project_path)
    payload = _read_json(path, default=None)
    if isinstance(payload, dict):
        payload.setdefault("files", [])
        payload.setdefault("data_texts", [])
        payload.setdefault("meta_texts", [])
        payload.setdefault("jobs", [])
        payload.setdefault("project_path", normalized_project)
        payload.setdefault("schema_version", 1)
        return payload
    return _default_project_index(project_path)


def _project_file_index_path(project_path: str) -> str:
    """Return a writable file-index path for project-scoped or root-level uploads.

    Normal BioLab projects store file metadata in `<project>/.biolab/file_index.json`.
    Uploads can also target the files root (`/app/files` or FILES_DIR) before a
    project folder exists; keep those records in the registry root instead of
    attempting an atomic write to an empty path.
    """
    path = file_index_path(project_path)
    if path:
        return path
    return os.path.join(_registry_root(), "root_file_index.json")


def save_project_file_index(project_path: str, payload: dict[str, Any]) -> str:
    normalized_project = os.path.abspath(_to_local_host_path(project_path))
    if biolab_dir(project_path):
        ensure_biolab_dir(project_path)
    path = _project_file_index_path(project_path)
    data = dict(payload or {})
    data["schema_version"] = 1
    data["project_path"] = normalized_project
    data["updated_at"] = _now_iso()
    data.setdefault("files", [])
    data.setdefault("data_texts", [])
    data.setdefault("meta_texts", [])
    data.setdefault("jobs", [])
    _write_json_atomic(path, data)
    return path


def _load_global_index() -> dict[str, Any]:
    payload = _read_json(_global_index_path(), default=None)
    if isinstance(payload, dict):
        payload.setdefault("schema_version", 1)
        payload.setdefault("updated_at", _now_iso())
        payload.setdefault("next_ids", {"file": 1, "data_text": 1, "meta_text": 1, "job": 1})
        payload.setdefault("files", [])
        payload.setdefault("jobs", [])
        return payload
    return {
        "schema_version": 1,
        "updated_at": _now_iso(),
        "next_ids": {"file": 1, "data_text": 1, "meta_text": 1, "job": 1},
        "files": [],
        "jobs": [],
    }


def _save_global_index(payload: dict[str, Any]) -> None:
    data = dict(payload or {})
    data["schema_version"] = 1
    data["updated_at"] = _now_iso()
    data.setdefault("next_ids", {"file": 1, "data_text": 1, "meta_text": 1, "job": 1})
    data.setdefault("files", [])
    data.setdefault("jobs", [])
    _write_json_atomic(_global_index_path(), data)


def _allocate_id(kind: str) -> int:
    index = _load_global_index()
    next_ids = index.setdefault("next_ids", {"file": 1, "data_text": 1, "meta_text": 1, "job": 1})
    value = max(1, int(next_ids.get(kind) or 1))
    next_ids[kind] = value + 1
    _save_global_index(index)
    return value


def _upsert_global_file_summary(record: dict[str, Any], project_path: str) -> None:
    normalized_project = os.path.abspath(_to_local_host_path(project_path))
    index = _load_global_index()
    items = index.get("files") or []
    next_items: list[dict[str, Any]] = []
    replaced = False
    target_id = int(record.get("id") or 0)
    for item in items:
        if not isinstance(item, dict):
            continue
        if int(item.get("id") or 0) == target_id:
            next_items.append(
                {
                    "id": target_id,
                    "project_path": normalized_project,
                    "storage_path": record.get("storage_path"),
                    "file_name": record.get("file_name"),
                    "modified_time": record.get("modified_time"),
                }
            )
            replaced = True
        else:
            next_items.append(item)
    if not replaced:
        next_items.append(
            {
                "id": target_id,
                "project_path": normalized_project,
                "storage_path": record.get("storage_path"),
                "file_name": record.get("file_name"),
                "modified_time": record.get("modified_time"),
            }
        )
    index["files"] = next_items
    _save_global_index(index)


def _upsert_global_job_summary(job: dict[str, Any], project_path: str) -> None:
    normalized_project = os.path.abspath(_to_local_host_path(project_path))
    index = _load_global_index()
    items = index.get("jobs") or []
    next_items: list[dict[str, Any]] = []
    replaced = False
    target_id = int(job.get("id") or 0)
    for item in items:
        if not isinstance(item, dict):
            continue
        if int(item.get("id") or 0) == target_id:
            next_items.append(
                {
                    "id": target_id,
                    "project_path": normalized_project,
                    "file_id": int(job.get("file_id") or 0),
                    "status": str(job.get("status") or JOB_STATUS_PENDING),
                    "updated_at": job.get("updated_at") or _now_iso(),
                }
            )
            replaced = True
        else:
            next_items.append(item)
    if not replaced:
        next_items.append(
            {
                "id": target_id,
                "project_path": normalized_project,
                "file_id": int(job.get("file_id") or 0),
                "status": str(job.get("status") or JOB_STATUS_PENDING),
                "updated_at": job.get("updated_at") or _now_iso(),
            }
        )
    index["jobs"] = next_items
    _save_global_index(index)


def _remove_global_records(*, file_ids: list[int] | None = None, job_ids: list[int] | None = None) -> None:
    file_ids_set = {int(x) for x in (file_ids or []) if int(x or 0) > 0}
    job_ids_set = {int(x) for x in (job_ids or []) if int(x or 0) > 0}
    if not file_ids_set and not job_ids_set:
        return
    index = _load_global_index()
    if file_ids_set:
        index["files"] = [
            item for item in (index.get("files") or [])
            if int((item or {}).get("id") or 0) not in file_ids_set
        ]
    if job_ids_set:
        index["jobs"] = [
            item for item in (index.get("jobs") or [])
            if int((item or {}).get("id") or 0) not in job_ids_set
        ]
    _save_global_index(index)


def _make_file_record(storage_path: str, *, record_id: int | None = None, sha256: str | None = None, mime_type: str | None = None) -> dict[str, Any]:
    abs_path = os.path.abspath(_to_local_host_path(storage_path))
    is_dir = os.path.isdir(abs_path)
    file_name = os.path.basename(abs_path.rstrip("/\\"))
    extension = "" if is_dir else os.path.splitext(file_name)[1]
    size_bytes = 0 if is_dir else (os.path.getsize(abs_path) if os.path.exists(abs_path) else 0)
    guessed_mime = "inode/directory" if is_dir else (mime_type or mimetypes.guess_type(abs_path)[0] or "application/octet-stream")
    modified_time = _dt_from_value(None)
    if os.path.exists(abs_path):
        modified_time = datetime.fromtimestamp(os.path.getmtime(abs_path), tz=timezone.utc)
    return {
        "id": int(record_id or _allocate_id("file")),
        "file_name": file_name,
        "extension": extension,
        "size_bytes": int(size_bytes),
        "sha256": str(sha256 or ("dir_created" if is_dir else "skipped_for_speed")),
        "mime_type": guessed_mime,
        "storage_path": abs_path,
        "modified_time": modified_time.isoformat() if modified_time else _now_iso(),
        "is_directory": bool(is_dir),
    }


def get_file_record_by_path(path: str, *, project_path: str | None = None, auto_register: bool = False) -> tuple[dict[str, Any] | None, str]:
    candidates = _path_candidates(path)
    for candidate in candidates:
        target_project = resolve_project_path(candidate, project_path=project_path)
        index = load_project_file_index(target_project)
        for item in index.get("files") or []:
            if not isinstance(item, dict):
                continue
            if _normalize_path(item.get("storage_path")) == _normalize_path(candidate):
                return item, target_project
    if auto_register:
        return upsert_file_record(path, project_path=project_path), resolve_project_path(path, project_path=project_path)
    return None, resolve_project_path(path, project_path=project_path)


def upsert_file_record(storage_path: str, *, project_path: str | None = None, sha256: str | None = None, mime_type: str | None = None) -> dict[str, Any] | None:
    abs_path = os.path.abspath(str(storage_path or "").strip())
    if not abs_path or not os.path.exists(abs_path):
        return None
    target_project = resolve_project_path(abs_path, project_path=project_path)
    index = load_project_file_index(target_project)
    files = index.get("files") or []
    target = None
    for item in files:
        if not isinstance(item, dict):
            continue
        if _normalize_path(item.get("storage_path")) == _normalize_path(abs_path):
            target = item
            break
    record = _make_file_record(abs_path, record_id=(target or {}).get("id"), sha256=sha256, mime_type=mime_type)
    if target is None:
        files.append(record)
    else:
        target.clear()
        target.update(record)
    index["files"] = files
    save_project_file_index(target_project, index)
    _upsert_global_file_summary(record, target_project)
    return record


def list_folder_files(folder_path: str, *, limit: int = 20, include_dirs: bool = False) -> tuple[list[dict[str, Any]], str]:
    target_project = resolve_project_path(folder_path)
    index = load_project_file_index(target_project)
    norm_folder = _normalize_path(os.path.abspath(_to_local_host_path(folder_path)))
    rows = []
    for item in index.get("files") or []:
        if not isinstance(item, dict):
            continue
        storage_path = _normalize_path(item.get("storage_path"))
        if not storage_path:
            continue
        if storage_path != norm_folder and not storage_path.startswith(norm_folder + "/"):
            continue
        if not include_dirs and bool(item.get("is_directory")):
            continue
        rows.append(item)
    rows.sort(key=lambda item: str(item.get("modified_time") or ""), reverse=True)
    return rows[: max(1, min(int(limit or 20), 500))], target_project


def save_data_text(
    *,
    project_path: str,
    file_id: int,
    sha256: str,
    version: str,
    opener_strategy: str,
    probable_encoding: str,
    is_binary: bool,
    payload_json: Any,
) -> dict[str, Any]:
    index = load_project_file_index(project_path)
    rows = index.get("data_texts") or []
    row = {
        "id": _allocate_id("data_text"),
        "file_id": int(file_id),
        "sha256": str(sha256 or "").strip() or None,
        "version": str(version or "").strip() or "0.1",
        "opener_strategy": str(opener_strategy or "").strip() or "unknown",
        "probable_encoding": str(probable_encoding or "").strip() or "unknown",
        "is_binary": bool(is_binary),
        "payload_json": payload_json,
        "created_at": _now_iso(),
    }
    rows.append(row)
    index["data_texts"] = rows
    save_project_file_index(project_path, index)
    return row


def get_latest_data_text(*, project_path: str, file_id: int) -> dict[str, Any] | None:
    rows = [row for row in (load_project_file_index(project_path).get("data_texts") or []) if int((row or {}).get("file_id") or 0) == int(file_id)]
    rows.sort(key=lambda item: int(item.get("id") or 0), reverse=True)
    return rows[0] if rows else None


def save_meta_text(
    *,
    project_path: str,
    file_id: int,
    data_text_id: int | None,
    version: str,
    datatype: str,
    confidence: float,
    payload_char: str,
) -> dict[str, Any]:
    index = load_project_file_index(project_path)
    rows = index.get("meta_texts") or []
    row = {
        "id": _allocate_id("meta_text"),
        "file_id": int(file_id),
        "data_text_id": int(data_text_id or 0) or None,
        "version": str(version or "").strip() or "0.1",
        "datatype": str(datatype or "").strip() or "unknown",
        "confidence": float(confidence or 0.0),
        "payload_char": str(payload_char or ""),
        "created_at": _now_iso(),
    }
    rows.append(row)
    index["meta_texts"] = rows
    save_project_file_index(project_path, index)
    return row


def get_latest_meta_text(*, project_path: str, file_id: int) -> dict[str, Any] | None:
    rows = [row for row in (load_project_file_index(project_path).get("meta_texts") or []) if int((row or {}).get("file_id") or 0) == int(file_id)]
    rows.sort(key=lambda item: int(item.get("id") or 0), reverse=True)
    return rows[0] if rows else None


def save_file_notes(*, project_path: str, file_id: int, payload_char: str) -> dict[str, Any]:
    return save_meta_text(
        project_path=project_path,
        file_id=file_id,
        data_text_id=None,
        version="notes",
        datatype="notes",
        confidence=1.0,
        payload_char=payload_char,
    )


def get_latest_file_notes(*, project_path: str, file_id: int) -> dict[str, Any] | None:
    rows = [
        row
        for row in (load_project_file_index(project_path).get("meta_texts") or [])
        if int((row or {}).get("file_id") or 0) == int(file_id)
        and str((row or {}).get("datatype") or "").strip().lower() in {"notes", "manual_notes"}
    ]
    rows.sort(key=lambda item: int(item.get("id") or 0), reverse=True)
    return rows[0] if rows else None


def create_job(*, project_path: str, file_id: int, initial_status: str = JOB_STATUS_PENDING) -> dict[str, Any]:
    index = load_project_file_index(project_path)
    rows = index.get("jobs") or []
    now_iso = _now_iso()
    row = {
        "id": _allocate_id("job"),
        "file_id": int(file_id),
        "status": normalize_job_status(initial_status),
        "error_message": None,
        "started_at": now_iso,
        "finished_at": None,
        "updated_at": now_iso,
    }
    rows.append(row)
    index["jobs"] = rows
    save_project_file_index(project_path, index)
    _upsert_global_job_summary(row, project_path)
    return row


def get_job(job_id: int) -> tuple[dict[str, Any] | None, str | None]:
    safe_job_id = int(job_id or 0)
    if safe_job_id <= 0:
        return None, None
    global_index = _load_global_index()
    for item in global_index.get("jobs") or []:
        if int((item or {}).get("id") or 0) != safe_job_id:
            continue
        project_path = str(item.get("project_path") or "").strip()
        index = load_project_file_index(project_path)
        for row in index.get("jobs") or []:
            if int((row or {}).get("id") or 0) == safe_job_id:
                return row, project_path
    return None, None


def list_jobs_for_file(*, project_path: str, file_id: int, limit: int = 50) -> list[dict[str, Any]]:
    rows = [row for row in (load_project_file_index(project_path).get("jobs") or []) if int((row or {}).get("file_id") or 0) == int(file_id)]
    rows.sort(key=lambda item: int(item.get("id") or 0), reverse=True)
    return rows[: max(1, min(int(limit or 50), 200))]


def update_job(
    job_id: int,
    *,
    status: str,
    error_message: str | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    job, project_path = get_job(job_id)
    if job is None or not project_path:
        return None
    current = normalize_job_status(job.get("status"))
    target = normalize_job_status(status)
    if not force and not can_transition_status(current, target):
        return job
    now_iso = _now_iso()
    job["status"] = target
    job["updated_at"] = now_iso
    if target == JOB_STATUS_RUNNING and not job.get("started_at"):
        job["started_at"] = now_iso
    if target in {JOB_STATUS_SUCCEEDED, JOB_STATUS_FAILED, JOB_STATUS_TIMEOUT}:
        job["finished_at"] = now_iso
    elif target in {JOB_STATUS_PENDING, JOB_STATUS_RUNNING}:
        job["finished_at"] = None
    if error_message is not None:
        job["error_message"] = str(error_message)[:2000]
    elif target in {JOB_STATUS_RUNNING, JOB_STATUS_SUCCEEDED}:
        job["error_message"] = None

    index = load_project_file_index(project_path)
    rows = index.get("jobs") or []
    for item in rows:
        if int((item or {}).get("id") or 0) == int(job_id):
            item.update(job)
            break
    index["jobs"] = rows
    save_project_file_index(project_path, index)
    _upsert_global_job_summary(job, project_path)
    return job


def sweep_stale_jobs_for_file(*, project_path: str, file_id: int, logs_dir: str, timeout_seconds: int | None = None) -> list[int]:
    effective_timeout = timeout_seconds if timeout_seconds and timeout_seconds > 0 else get_job_timeout_seconds()
    now = utc_now()
    timed_out: list[int] = []
    for job in list_jobs_for_file(project_path=project_path, file_id=file_id, limit=200):
        status = normalize_job_status(job.get("status"))
        if status not in {JOB_STATUS_PENDING, JOB_STATUS_RUNNING}:
            continue
        last_signal = None
        log_path = job_log_path(logs_dir, int(job.get("id") or 0))
        if os.path.exists(log_path):
            last_signal = datetime.fromtimestamp(os.path.getmtime(log_path), tz=timezone.utc)
        if last_signal is None:
            last_signal = _dt_from_value(job.get("updated_at")) or _dt_from_value(job.get("started_at"))
        if last_signal is None:
            continue
        if (now - last_signal).total_seconds() <= effective_timeout:
            continue
        message = f"Job timeout after {int((now - last_signal).total_seconds())}s without heartbeat."
        updated = update_job(int(job.get("id") or 0), status=JOB_STATUS_TIMEOUT, error_message=message, force=True)
        if updated is not None:
            timed_out.append(int(job.get("id") or 0))
    return timed_out


def get_file_bundle_by_path(path: str, *, auto_register: bool = False) -> dict[str, Any]:
    file_record, project_path = get_file_record_by_path(path, auto_register=auto_register)
    if file_record is None:
        return {
            "project_path": project_path,
            "file": None,
            "job": None,
            "data_text": None,
            "meta_text": None,
            "file_notes": None,
        }
    latest_job = None
    jobs = list_jobs_for_file(project_path=project_path, file_id=int(file_record.get("id") or 0), limit=1)
    if jobs:
        latest_job = jobs[0]
    return {
        "project_path": project_path,
        "file": file_record,
        "job": latest_job,
        "data_text": get_latest_data_text(project_path=project_path, file_id=int(file_record.get("id") or 0)),
        "meta_text": get_latest_meta_text(project_path=project_path, file_id=int(file_record.get("id") or 0)),
        "file_notes": get_latest_file_notes(project_path=project_path, file_id=int(file_record.get("id") or 0)),
    }


def get_file_record_by_id(*, project_path: str, file_id: int) -> dict[str, Any] | None:
    for item in load_project_file_index(project_path).get("files") or []:
        if int((item or {}).get("id") or 0) == int(file_id or 0):
            return item
    return None


def get_folder_file_notes_entries(folder_path: str, *, limit: int = 20, include_dirs: bool = False) -> tuple[list[dict[str, Any]], str]:
    files, project_path = list_folder_files(folder_path, limit=limit, include_dirs=include_dirs)
    entries: list[dict[str, Any]] = []
    for row in files:
        notes = get_latest_file_notes(project_path=project_path, file_id=int(row.get("id") or 0))
        if not notes or not str(notes.get("payload_char") or "").strip():
            continue
        data_text = get_latest_data_text(project_path=project_path, file_id=int(row.get("id") or 0))
        entries.append(
            {
                "file_id": int(row.get("id") or 0),
                "file_name": row.get("file_name"),
                "storage_path": row.get("storage_path"),
                "payload_char": notes.get("payload_char"),
                "data_text_id": notes.get("data_text_id"),
                "share_pack_source_summary": build_share_pack_source_summary(
                    data_text,
                    file_name=str(row.get("file_name") or ""),
                    compact=True,
                ),
            }
        )
    return entries, project_path


def delete_records_by_path(target_path: str) -> int:
    norm_target = _normalize_path(os.path.abspath(_to_local_host_path(target_path)))
    project_path = resolve_project_path(target_path)
    index = load_project_file_index(project_path)
    files = index.get("files") or []
    deleted_file_ids = [
        int(item.get("id") or 0)
        for item in files
        if isinstance(item, dict)
        and (
            _normalize_path(item.get("storage_path")) == norm_target
            or _normalize_path(item.get("storage_path")).startswith(norm_target + "/")
        )
    ]
    if not deleted_file_ids:
        return 0
    deleted_set = set(deleted_file_ids)
    jobs = [row for row in (index.get("jobs") or []) if int((row or {}).get("file_id") or 0) in deleted_set]
    deleted_job_ids = [int(row.get("id") or 0) for row in jobs]
    index["files"] = [row for row in files if int((row or {}).get("id") or 0) not in deleted_set]
    index["data_texts"] = [row for row in (index.get("data_texts") or []) if int((row or {}).get("file_id") or 0) not in deleted_set]
    index["meta_texts"] = [row for row in (index.get("meta_texts") or []) if int((row or {}).get("file_id") or 0) not in deleted_set]
    index["jobs"] = [row for row in (index.get("jobs") or []) if int((row or {}).get("file_id") or 0) not in deleted_set]
    save_project_file_index(project_path, index)
    _remove_global_records(file_ids=deleted_file_ids, job_ids=deleted_job_ids)
    return len(deleted_file_ids)
