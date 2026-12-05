from __future__ import annotations

import hashlib
import os
import shlex
import time
from pathlib import Path
from typing import Any

from backend.services.biolab.worker import container_runtime_service as container_runtime
from backend.services.biolab.worker.container_runtime_service import (
    PROJECT_DATA_MOUNT,
    WORKER_WORKSPACE_MOUNT,
    ContainerManager,
    resolve_project_data_dir,
)


PROJECT_ROOT = str(Path(__file__).resolve().parents[3])


def _safe_chat_token(chat_id: str | int, *, worker_id: int = 0) -> str:
    raw = f"{worker_id}:{chat_id}"
    digest = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return digest


def _worker_id(worker_context: dict | None) -> int:
    try:
        return max(0, int((worker_context or {}).get("worker_id") or 0))
    except Exception:
        return 0


def _worker_image(worker_context: dict | None) -> str | None:
    value = str((worker_context or {}).get("docker_image_id") or "").strip()
    return value or None


def session_container_name(chat_id: str | int, worker_context: dict | None = None) -> str:
    worker_id = _worker_id(worker_context)
    return f"aichat_session_{worker_id}_{_safe_chat_token(chat_id, worker_id=worker_id)}"


def _session_workspace_dir(chat_id: str | int, worker_context: dict | None = None) -> str:
    worker_id = _worker_id(worker_context)
    path = Path(PROJECT_ROOT) / "instance" / "aichat_runtime" / f"{worker_id}_{_safe_chat_token(chat_id, worker_id=worker_id)}"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def _container_identity(container: Any) -> tuple[str, str]:
    attrs = getattr(container, "attrs", None)
    if not isinstance(attrs, dict):
        return "", ""
    config = attrs.get("Config") if isinstance(attrs.get("Config"), dict) else {}
    image_ref = str((config or {}).get("Image") or "").strip()
    image_id = str(attrs.get("Image") or "").strip()
    return image_ref, image_id


def _mount_source(container: Any, mount_dest: str) -> str:
    attrs = getattr(container, "attrs", None)
    if not isinstance(attrs, dict):
        return ""
    mounts = attrs.get("Mounts") if isinstance(attrs.get("Mounts"), list) else []
    for mount in mounts:
        if not isinstance(mount, dict):
            continue
        if str(mount.get("Destination") or "") == mount_dest:
            return os.path.normpath(str(mount.get("Source") or ""))
    return ""


def _labels(container: Any) -> dict[str, str]:
    attrs = getattr(container, "attrs", None)
    if not isinstance(attrs, dict):
        return {}
    config = attrs.get("Config") if isinstance(attrs.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    return {str(key): str(value) for key, value in labels.items()}


def _remove_container(container: Any) -> None:
    try:
        if str(getattr(container, "status", "") or "").lower() == "running":
            container.stop(timeout=1)
    except Exception:
        pass
    try:
        container.remove(force=True)
    except Exception:
        pass


def _is_matching_container(
    container: Any,
    *,
    image_ref: str,
    image_id: str,
    project_root: str,
    project_data_dir: str,
    workspace_dir: str,
    labels: dict[str, str],
) -> bool:
    existing_image_ref, existing_image_id = _container_identity(container)
    if existing_image_ref and existing_image_ref != image_ref:
        return False
    if image_id and existing_image_id and existing_image_id != image_id:
        return False
    if _mount_source(container, WORKER_WORKSPACE_MOUNT) != os.path.normpath(workspace_dir):
        return False
    if _mount_source(container, PROJECT_DATA_MOUNT) != os.path.normpath(project_data_dir):
        return False
    current_labels = _labels(container)
    for key, value in labels.items():
        if str(current_labels.get(key) or "") != str(value):
            return False
    return str(current_labels.get("biolab.project_root") or "") == str(project_root)


def _resolve_image(worker_context: dict | None) -> tuple[str, str, dict[str, object]] | None:
    image_resolution = ContainerManager.resolve_worker_image(_worker_image(worker_context))
    image_ref = str(image_resolution.get("image") or ContainerManager.BASE_WORKER_IMAGE)
    client = ContainerManager._get_client()
    if not client:
        ContainerManager._set_worker_start_error(
            "Docker client is not initialized. Ensure Docker Desktop/daemon is running and the backend can access docker.sock."
        )
        return None
    try:
        image = client.images.get(image_ref)
        return image_ref, str(getattr(image, "id", "") or "").strip(), image_resolution
    except Exception as exc:
        ContainerManager._set_worker_start_error(f"Docker image not found or unavailable for AI Chat runtime: {image_ref}. {exc}")
        return None


def start_session_runtime(
    chat_id: str | int,
    *,
    host_work_dir: str,
    worker_context: dict | None = None,
):
    """Start or reuse the temporary runtime container for one AI Chat session."""
    client = ContainerManager._get_client()
    if not client:
        ContainerManager._set_worker_start_error(
            "Docker client is not initialized. Ensure Docker Desktop/daemon is running and the backend can access docker.sock."
        )
        return None

    image_info = _resolve_image(worker_context)
    if image_info is None:
        return None
    image_ref, image_id, image_resolution = image_info

    project_root, project_data_dir = resolve_project_data_dir(host_work_dir)
    abs_project_root = container_runtime._translate_to_host_path(os.path.abspath(project_root))
    abs_project_data_dir = container_runtime._translate_to_host_path(os.path.abspath(project_data_dir))
    abs_workspace_dir = container_runtime._translate_to_host_path(os.path.abspath(_session_workspace_dir(chat_id, worker_context)))
    container_name = session_container_name(chat_id, worker_context)

    labels = {
        "biolab.surface": "ai_chat",
        "biolab.chat_id": str(chat_id),
        "biolab.worker_id": str(_worker_id(worker_context)),
        "biolab.requested_image": str(image_resolution.get("requested_image") or image_ref),
        "biolab.image_fallback_used": "1" if image_resolution.get("fallback_used") else "0",
        "biolab.image_fallback_reason": str(image_resolution.get("fallback_reason") or ""),
        "biolab.project_root": abs_project_root,
        "biolab.project_data_dir": abs_project_data_dir,
        "biolab.project_data_mount": PROJECT_DATA_MOUNT,
        "biolab.worker_workspace_mount": WORKER_WORKSPACE_MOUNT,
        "biolab.runtime_lifetime": "chat_session",
    }

    try:
        os.makedirs(abs_project_data_dir, exist_ok=True)
        os.makedirs(abs_workspace_dir, exist_ok=True)
    except Exception as exc:
        ContainerManager._set_worker_start_error(f"Failed to prepare AI Chat runtime directories: {exc}")
        return None

    try:
        existing = client.containers.get(container_name)
        if _is_matching_container(
            existing,
            image_ref=image_ref,
            image_id=image_id,
            project_root=abs_project_root,
            project_data_dir=abs_project_data_dir,
            workspace_dir=abs_workspace_dir,
            labels=labels,
        ):
            if str(getattr(existing, "status", "") or "").lower() != "running":
                try:
                    existing.start()
                except Exception:
                    _remove_container(existing)
                else:
                    return existing
            else:
                return existing
        else:
            _remove_container(existing)
    except Exception as exc:
        if not container_runtime._is_not_found(exc):
            container_runtime.log_warning("[AIChatRuntime] Failed to inspect existing runtime:", exc)

    try:
        env_vars = ContainerManager._worker_container_environment()
        env_vars.update(
            {
                "BIOLAB_WORKER_WORKSPACE": WORKER_WORKSPACE_MOUNT,
                "BIOLAB_PROJECT_DATA": PROJECT_DATA_MOUNT,
                "AICHAT_RUNTIME_LIFETIME": "chat_session",
                "AICHAT_CHAT_ID": str(chat_id),
            }
        )
        container = client.containers.run(
            image=image_ref,
            name=container_name,
            detach=True,
            volumes={
                abs_workspace_dir: {"bind": WORKER_WORKSPACE_MOUNT, "mode": "rw"},
                abs_project_data_dir: {"bind": PROJECT_DATA_MOUNT, "mode": "rw"},
            },
            environment=env_vars,
            labels=labels,
            mem_limit="4g",
            nano_cpus=2_000_000_000,
        )
        time.sleep(1)
        return container
    except Exception as exc:
        ContainerManager._set_worker_start_error(f"Docker run failed for AI Chat runtime {container_name}: {exc}")
        return None


def stop_session_runtime(chat_id: str | int, *, worker_context: dict | None = None) -> bool:
    client = ContainerManager._get_client()
    if not client:
        return False
    try:
        container = client.containers.get(session_container_name(chat_id, worker_context))
    except Exception:
        return False
    _remove_container(container)
    return True


def host_to_runtime_path(host_work_dir: str, path_value: str) -> str:
    try:
        _project_root, project_data_dir = resolve_project_data_dir(host_work_dir)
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


def run_script_in_session(
    *,
    chat_id: str | int,
    worker_context: dict | None,
    host_work_dir: str,
    script_path: str,
    language: str,
) -> dict[str, Any]:
    container = start_session_runtime(chat_id, host_work_dir=host_work_dir, worker_context=worker_context)
    if container is None:
        return {
            "success": False,
            "exit_code": 1,
            "output": ContainerManager.last_worker_start_error(),
            "runtime": "unavailable",
        }

    runtime_script = host_to_runtime_path(host_work_dir, script_path)
    runtime_workdir = os.path.dirname(runtime_script) or PROJECT_DATA_MOUNT
    quoted_script = shlex.quote(runtime_script)
    lang = str(language or "").strip().lower()
    if lang == "r":
        command = (
            "if command -v Rscript >/dev/null 2>&1; then "
            f"Rscript {quoted_script}; "
            "else echo \"ERROR: Rscript command not found in AI Chat runtime.\"; exit 127; fi"
        )
    else:
        command = (
            "if command -v python3 >/dev/null 2>&1; then "
            f"python3 {quoted_script}; "
            "elif command -v python >/dev/null 2>&1; then "
            f"python {quoted_script}; "
            "else echo \"ERROR: python command not found in AI Chat runtime.\"; exit 127; fi"
        )
    exit_code, output = ContainerManager.exec_command(container, command, workdir=runtime_workdir)
    return {
        "success": exit_code == 0,
        "exit_code": exit_code,
        "output": output,
        "runtime": "chat_session",
        "container_name": session_container_name(chat_id, worker_context),
        "script_path": runtime_script,
        "workdir": runtime_workdir,
    }
