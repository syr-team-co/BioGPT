from __future__ import annotations

import io
import json
import os
import re
import tarfile
import time

import psutil

try:
    import docker  # type: ignore
    _DOCKER_IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - environment dependent
    docker = None  # type: ignore
    _DOCKER_IMPORT_ERROR = e

from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.network_proxy_service import get_worker_proxy_environment
from backend.services.shared.user_settings_service import get_worker_resource_settings

logger = get_logger(__name__)
PROJECT_ROOT = str(os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../..")))
WORKER_WORKSPACE_MOUNT = "/workspace"
PROJECT_DATA_MOUNT = "/workspace/project_data"
PROJECT_DATA_DIR_NAME = "project_data"
_GIB_BYTES = 1024 ** 3


def log_info(*parts) -> None:
    logger.info(to_log_message(*parts))


def log_warning(*parts) -> None:
    logger.warning(to_log_message(*parts))


def _worker_memory_limit_gb() -> int:
    try:
        settings = get_worker_resource_settings()
        return max(1, int(settings.get("memory_limit_gb") or 60))
    except Exception as exc:
        log_warning("[Container] Failed to load Worker resource settings; using 60 GiB:", exc)
        return 60


# Cache: container-internal mount dest → host source, populated once on first use.
_HOST_MOUNT_CACHE: dict[str, str] = {}


def _translate_to_host_path(container_path: str) -> str:
    """DinD path fix: when running inside Docker (docker-compose), translate a
    container-internal path (e.g. /app/files/Bladder) to the real host path that
    the Docker daemon sees (e.g. /mnt/f/BIOGPT/syrBioGPT/files/Bladder).

    If not inside Docker, returns the path unchanged.
    """
    if not os.path.exists("/.dockerenv"):
        return container_path

    norm = container_path.rstrip("/")

    # Fast path: check cache (sorted by descending dest length → longest prefix wins)
    if _HOST_MOUNT_CACHE:
        for dest, src in sorted(_HOST_MOUNT_CACHE.items(), key=lambda kv: -len(kv[0])):
            d = dest.rstrip("/")
            if norm == d or norm.startswith(d + "/"):
                return src.rstrip("/") + norm[len(d):]

    # Populate cache by inspecting our own container's mounts via Docker socket.
    try:
        client = _build_client()
        if not client:
            return container_path
        # Docker sets container hostname to the short container ID.
        own_id = os.uname().nodename
        own_container = client.containers.get(own_id)
        for mount in own_container.attrs.get("Mounts", []):
            dest = (mount.get("Destination") or "").rstrip("/")
            src = (mount.get("Source") or "").rstrip("/")
            if dest and src:
                _HOST_MOUNT_CACHE[dest] = src
        log_info("[Container] DinD mount map:", _HOST_MOUNT_CACHE)
        # Re-match after populating cache
        for dest, src in sorted(_HOST_MOUNT_CACHE.items(), key=lambda kv: -len(kv[0])):
            d = dest.rstrip("/")
            if norm == d or norm.startswith(d + "/"):
                return src.rstrip("/") + norm[len(d):]
    except Exception as e:
        log_warning("[Container] DinD path translation failed, using original path:", e)

    return container_path


def _build_client():
    if docker is None:
        log_warning("docker Python package unavailable:", _DOCKER_IMPORT_ERROR)
        return None
    try:
        # Docker commit can take several minutes after heavy R/Seurat installs.
        # The docker SDK default/read timeout is 60s, which can falsely report
        # failure while the daemon is still committing the image.
        timeout = int(os.getenv("WORKER_DOCKER_CLIENT_TIMEOUT", "900") or "900")
        return docker.from_env(timeout=max(60, timeout))
    except Exception as e:
        log_warning("Docker client init failed. Ensure Docker Desktop/daemon is running.", e)
        return None


def _is_not_found(exc: Exception) -> bool:
    return bool(docker is not None and isinstance(exc, docker.errors.NotFound))


def _is_image_not_found(exc: Exception) -> bool:
    return bool(docker is not None and isinstance(exc, docker.errors.ImageNotFound))


def _worker_workspace_dir(worker_db_id) -> str:
    path = os.path.join(PROJECT_ROOT, "instance", "biolab_registry", "workers", str(max(0, int(worker_db_id or 0))))
    os.makedirs(path, exist_ok=True)
    return path


def resolve_project_data_dir(host_work_dir: str) -> tuple[str, str]:
    """Return ``(project_root, project_data_dir)`` for BioLab worker mounts.

    Modern BioLab projects keep user data under ``<project_root>/project_data``
    while ``.biolab`` stores orchestration metadata at the project root. Worker
    containers should see only the data folder at ``/workspace/project_data`` so
    generated scripts do not accidentally read/write BioLab control files or
    create double-prefixed paths like ``project_data/project_data/...``.

    Older projects may not have a dedicated ``project_data`` directory; for
    those, keep the previous behavior by mounting the project root itself.
    """
    project_root = os.path.abspath(str(host_work_dir or ".").strip() or ".")
    base_name = os.path.basename(os.path.normpath(project_root))
    if base_name == PROJECT_DATA_DIR_NAME:
        return os.path.dirname(project_root), project_root

    explicit_data_dir = os.path.join(project_root, PROJECT_DATA_DIR_NAME)
    if os.path.isdir(explicit_data_dir):
        return project_root, explicit_data_dir

    return project_root, project_root


class ContainerManager:
    """Worker container lifecycle and command execution runtime."""

    _client = _build_client()
    _last_worker_start_error = ""
    _last_worker_commit_error = ""
    _last_worker_base_build_error = ""
    _MEMORY_BUNDLE_DIR = "/opt/biolab"
    _MEMORY_BUNDLE_FILE = "worker_memory_bundle.json"
    _SNAPSHOT_MANIFEST_FILE = "worker_manifest.json"
    _PACKAGE_PROFILES_FILE = "package_profiles.jsonl"
    _LOCAL_SKILLS_FILE = "local_skills.json"
    BASE_WORKER_IMAGE = os.environ.get("BIOLAB_WORKER_BASE_IMAGE") or "biolab-base:latest"

    @classmethod
    def _get_client(cls):
        # Retry lazy init when docker daemon becomes available after startup.
        if cls._client is None:
            cls._client = _build_client()
        return cls._client

    @staticmethod
    def get_container_name(worker_db_id):
        return f"biolab_worker_{worker_db_id}"

    @staticmethod
    def get_specialist_container_name(instance_id: str) -> str:
        safe_instance_id = str(instance_id or "").strip().lower()
        if not re.fullmatch(r"spi_[a-f0-9]{12,32}", safe_instance_id):
            raise ValueError(f"Invalid Specialist instance ID: {instance_id}")
        return f"specialist_{safe_instance_id}"

    @classmethod
    def image_exists(cls, image_tag: str | None) -> bool:
        """Return whether a local Docker image exists.

        BioLab treats saved worker images as optional capability snapshots.
        The base worker image is the hard dependency; saved images may be
        missing after machine moves, Docker prune, or a fresh install.
        """
        image = str(image_tag or "").strip()
        if not image:
            return False
        client = cls._get_client()
        if not client:
            return False
        try:
            client.images.get(image)
            return True
        except Exception as exc:
            if _is_image_not_found(exc):
                return False
            log_warning("[Container] Failed to inspect image:", image, exc)
            return False

    @classmethod
    def resolve_worker_image(cls, custom_image_id: str | None = None) -> dict[str, object]:
        """Resolve the image BioLab should use for a worker.

        Product rule: a custom/saved worker image is best-effort. If it is
        missing but the base worker image exists, fall back to the base image
        instead of failing the whole worker route.
        """
        requested_image = str(custom_image_id or "").strip() or cls.BASE_WORKER_IMAGE
        base_image = cls.BASE_WORKER_IMAGE
        if requested_image == base_image:
            return {
                "image": base_image,
                "requested_image": requested_image,
                "fallback_used": False,
                "fallback_reason": None,
            }

        if cls.image_exists(requested_image):
            return {
                "image": requested_image,
                "requested_image": requested_image,
                "fallback_used": False,
                "fallback_reason": None,
            }

        if cls.image_exists(base_image):
            reason = f"saved worker image not found: {requested_image}; using {base_image}"
            log_warning("[Container]", reason)
            return {
                "image": base_image,
                "requested_image": requested_image,
                "fallback_used": True,
                "fallback_reason": reason,
            }

        return {
            "image": requested_image,
            "requested_image": requested_image,
            "fallback_used": False,
            "fallback_reason": f"saved worker image and base image are both unavailable: {requested_image}, {base_image}",
        }

    @staticmethod
    def _sanitize_worker_name(worker_name: str) -> str:
        cleaned = "".join(ch for ch in (worker_name or "") if ch.isalnum() or ch in ("_", "-"))
        return cleaned or "worker"

    @staticmethod
    def _worker_container_environment() -> dict[str, str]:
        env_keys = (
            "PIP_INDEX_URL",
            "PIP_EXTRA_INDEX_URL",
            "PIP_TRUSTED_HOST",
        )
        out = get_worker_proxy_environment(include_disabled=True)
        for key in env_keys:
            value = str(os.getenv(key) or "").strip()
            if value:
                out[key] = value
        return out

    @staticmethod
    def _docker_label_value(value, max_len: int = 4096) -> str:
        raw = str(value if value is not None else "")
        cleaned = raw.replace("\n", " ").replace("\r", " ").strip()
        return cleaned[:max(1, int(max_len or 4096))]

    @classmethod
    def _snapshot_label_changes(cls, worker_db_id, worker_name, memory_bundle: dict | None) -> list[str]:
        manifest = (memory_bundle or {}).get("manifest") if isinstance(memory_bundle, dict) else {}
        if not isinstance(manifest, dict):
            manifest = {}
        labels = {
            "biolab.snapshot.bundle_kind": (memory_bundle or {}).get("bundle_kind") if isinstance(memory_bundle, dict) else "biolab_worker_snapshot",
            "biolab.snapshot.schema_version": (memory_bundle or {}).get("schema_version") if isinstance(memory_bundle, dict) else "2",
            "biolab.snapshot.worker_id": worker_db_id,
            "biolab.snapshot.worker_name": manifest.get("worker_name") or worker_name,
            "biolab.snapshot.worker_type": manifest.get("worker_type"),
            "biolab.snapshot.packages_count": manifest.get("packages_count", 0),
            "biolab.snapshot.local_skills_count": manifest.get("local_skills_count", 0),
            "biolab.snapshot.generated_at": (memory_bundle or {}).get("generated_at") if isinstance(memory_bundle, dict) else "",
        }
        changes: list[str] = []
        for key, value in labels.items():
            safe_value = cls._docker_label_value(value).replace('\\', '\\\\').replace('"', '\\"')
            changes.append(f'LABEL {key}="{safe_value}"')
        return changes

    @classmethod
    def last_worker_commit_error(cls) -> str:
        """Return the most recent worker snapshot/commit diagnostic."""
        return str(getattr(cls, "_last_worker_commit_error", "") or "")

    @classmethod
    def _set_worker_commit_error(cls, message: str) -> None:
        cls._last_worker_commit_error = str(message or "").strip()

    @classmethod
    def save_worker_image(
        cls,
        worker_db_id,
        worker_name,
        memory_bundle: dict | None = None,
        host_work_dir: str | None = None,
        custom_image_id: str | None = None,
        *,
        versioned: bool = False,
        container_name_override: str | None = None,
        image_repository_override: str | None = None,
    ):
        cls._set_worker_commit_error("")
        client = cls._get_client()
        if not client:
            cls._set_worker_commit_error("Docker client is not initialized. Ensure Docker Desktop/daemon is running and the backend can access docker.sock.")
            return None

        container_name = str(
            container_name_override or cls.get_container_name(worker_db_id)
        ).strip()
        clean_name = cls._sanitize_worker_name(worker_name)
        image_repository = str(
            image_repository_override
            or f"biolab_saved_{worker_db_id}_{clean_name}"
        ).strip().lower()
        target_version = 1
        if versioned:
            current_match = re.search(r":v(\d+)$", str(custom_image_id or "").strip(), re.IGNORECASE)
            if current_match:
                target_version = max(int(current_match.group(1)) + 1, 1)
            try:
                for row in cls.list_local_image_tags(limit=1000):
                    tag = str((row or {}).get("tag") or "").strip().lower()
                    match = re.fullmatch(re.escape(image_repository) + r":v(\d+)", tag)
                    if match:
                        target_version = max(target_version, int(match.group(1)) + 1)
            except Exception as version_err:
                log_warning("[Container] Failed to enumerate snapshot versions:", version_err)
        target_image_tag = f"{image_repository}:v{target_version}"

        try:
            try:
                container = client.containers.get(container_name)
            except Exception as get_err:
                if container_name_override:
                    cls._set_worker_commit_error(
                        f"Specialist container {container_name} is not available for snapshot: {get_err}"
                    )
                    return None
                if not _is_not_found(get_err) or not host_work_dir:
                    cls._set_worker_commit_error(f"Worker container {container_name} is not available for snapshot: {get_err}")
                    raise
                log_warning("[Container] Worker container missing before commit; starting it first.", container_name)
                container = cls.start_worker_container(
                    worker_db_id=worker_db_id,
                    host_work_dir=host_work_dir,
                    custom_image_id=custom_image_id,
                )
                if not container:
                    start_detail = cls.last_worker_start_error()
                    cls._set_worker_commit_error(
                        "Worker container did not exist and could not be started before snapshot."
                        + (f" {start_detail}" if start_detail else "")
                    )
                    return None
            if getattr(container, "status", "") != "running":
                try:
                    container.start()
                except Exception as start_err:
                    if container_name_override:
                        cls._set_worker_commit_error(
                            f"Specialist container {container_name} failed to start for snapshot: {start_err}"
                        )
                        return None
                    if host_work_dir:
                        log_warning("[Container] Snapshot container start failed; recreating before commit.", container_name, start_err)
                        try:
                            container.remove(force=True)
                        except Exception as remove_err:
                            cls._set_worker_commit_error(
                                f"Worker container {container_name} failed to start for snapshot ({start_err}) and could not be removed: {remove_err}"
                            )
                            return None
                        container = cls.start_worker_container(
                            worker_db_id=worker_db_id,
                            host_work_dir=host_work_dir,
                            custom_image_id=custom_image_id,
                        )
                        if not container:
                            start_detail = cls.last_worker_start_error()
                            cls._set_worker_commit_error(
                                "Worker container could not be recreated before snapshot."
                                + (f" {start_detail}" if start_detail else "")
                            )
                            return None
                    else:
                        cls._set_worker_commit_error(f"Worker container {container_name} failed to start for snapshot: {start_err}")
                        return None
            if memory_bundle:
                persisted = cls.persist_worker_memory_bundle(container, memory_bundle)
                if not persisted:
                    cls._set_worker_commit_error(f"Failed to write worker memory bundle into {container_name} before Docker commit.")
                    log_warning("[Container] Worker memory bundle write failed before commit:", container_name)
                    return None
            log_info("[Container] Committing", container_name, "->", target_image_tag)
            try:
                container.commit(
                    repository=target_image_tag,
                    message=f"Saved worker {worker_name} environment snapshot",
                    changes=cls._snapshot_label_changes(worker_db_id, worker_name, memory_bundle),
                )
            except TypeError:
                container.commit(
                    repository=target_image_tag,
                    message=f"Saved worker {worker_name} environment snapshot",
                )
            return target_image_tag
        except Exception as e:
            if not cls.last_worker_commit_error():
                cls._set_worker_commit_error(f"Docker commit failed for {container_name}: {e}")
            log_warning("[Container] Commit failed:", e)
            return None

    @staticmethod
    def _jsonl_bytes(rows) -> bytes:
        out = []
        for row in rows or []:
            try:
                out.append(json.dumps(row, ensure_ascii=False, sort_keys=True))
            except Exception:
                continue
        return ("\n".join(out) + ("\n" if out else "")).encode("utf-8")

    @staticmethod
    def _add_tar_file(tar: tarfile.TarFile, name: str, raw: bytes) -> None:
        info = tarfile.TarInfo(name=name)
        info.size = len(raw)
        info.mtime = int(time.time())
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(raw))

    @classmethod
    def persist_worker_memory_bundle(cls, container, payload: dict) -> bool:
        """Persist portable worker snapshot metadata into the container before image commit."""
        try:
            exit_code, _ = cls.exec_command(container, f"mkdir -p {cls._MEMORY_BUNDLE_DIR}")
            if exit_code != 0:
                return False

            safe_payload = payload or {}
            manifest = safe_payload.get("manifest") if isinstance(safe_payload.get("manifest"), dict) else {}
            packages = safe_payload.get("packages") if isinstance(safe_payload.get("packages"), list) else []
            skills = safe_payload.get("local_skills") if isinstance(safe_payload.get("local_skills"), list) else []

            tar_stream = io.BytesIO()
            with tarfile.open(fileobj=tar_stream, mode="w") as tar:
                cls._add_tar_file(
                    tar,
                    cls._MEMORY_BUNDLE_FILE,
                    json.dumps(safe_payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
                )
                cls._add_tar_file(
                    tar,
                    cls._SNAPSHOT_MANIFEST_FILE,
                    json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
                )
                cls._add_tar_file(tar, cls._PACKAGE_PROFILES_FILE, cls._jsonl_bytes(packages))
                cls._add_tar_file(
                    tar,
                    cls._LOCAL_SKILLS_FILE,
                    json.dumps(skills, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
                )
            tar_stream.seek(0)
            container.put_archive(cls._MEMORY_BUNDLE_DIR, tar_stream.read())
            return True
        except Exception as e:
            log_warning("[Container] Persist worker memory bundle failed:", e)
            return False

    @classmethod
    def read_worker_memory_bundle(cls, container) -> dict | None:
        try:
            exit_code, content = cls.exec_command(
                container,
                f"cat {cls._MEMORY_BUNDLE_DIR}/{cls._MEMORY_BUNDLE_FILE}",
            )
            if exit_code != 0:
                return None
            stripped = (content or "").strip()
            if not stripped:
                return None
            return json.loads(stripped)
        except Exception as e:
            log_warning("[Container] Read worker memory bundle failed:", e)
            return None

    @classmethod
    def last_worker_start_error(cls) -> str:
        """Return the most recent worker-container startup diagnostic."""
        return str(getattr(cls, "_last_worker_start_error", "") or "")

    @classmethod
    def _set_worker_start_error(cls, message: str) -> None:
        cls._last_worker_start_error = str(message or "").strip()

    @classmethod
    def last_worker_base_build_error(cls) -> str:
        """Return the most recent worker base image build diagnostic."""
        return str(getattr(cls, "_last_worker_base_build_error", "") or "")

    @classmethod
    def _set_worker_base_build_error(cls, message: str) -> None:
        cls._last_worker_base_build_error = str(message or "").strip()

    @classmethod
    def worker_base_image_status(cls) -> dict:
        """Return Docker availability and worker base image presence."""
        client = cls._get_client()
        if not client:
            return {"available": False, "image": cls.BASE_WORKER_IMAGE, "exists": False, "msg": "Docker client is not initialized."}
        try:
            image = client.images.get(cls.BASE_WORKER_IMAGE)
            return {
                "available": True,
                "image": cls.BASE_WORKER_IMAGE,
                "exists": True,
                "image_id": str(getattr(image, "short_id", "") or getattr(image, "id", "") or ""),
                "created": str((getattr(image, "attrs", {}) or {}).get("Created") or ""),
                "size": int((getattr(image, "attrs", {}) or {}).get("Size") or 0),
            }
        except Exception as exc:
            if _is_image_not_found(exc):
                return {"available": True, "image": cls.BASE_WORKER_IMAGE, "exists": False, "msg": f"Docker image not found: {cls.BASE_WORKER_IMAGE}"}
            return {"available": True, "image": cls.BASE_WORKER_IMAGE, "exists": False, "msg": f"Failed to inspect worker base image: {exc}"}

    @classmethod
    def build_worker_base_image(cls, *, project_base_dir: str, backend_image: str | None = None) -> dict:
        """Build biolab-base:latest from the local Dockerfile.

        This is intentionally explicit/admin-triggered because building can be
        slow and resource-heavy. Normal package-manager requests should report
        missing base image diagnostics rather than silently launching builds.
        """
        cls._set_worker_base_build_error("")
        client = cls._get_client()
        if not client:
            message = "Docker client is not initialized. Ensure Docker Desktop/daemon is running and the backend can access docker.sock."
            cls._set_worker_base_build_error(message)
            return {"success": False, "image": cls.BASE_WORKER_IMAGE, "msg": message}

        project_path = str(project_base_dir or "").strip() or os.getcwd()
        dockerfile_path = os.path.join(project_path, "Dockerfile")
        if not os.path.exists(dockerfile_path):
            message = f"Dockerfile not found at {dockerfile_path}"
            cls._set_worker_base_build_error(message)
            return {"success": False, "image": cls.BASE_WORKER_IMAGE, "msg": message}

        backend_ref = str(backend_image or os.environ.get("BIOGPT_BACKEND_IMAGE") or "syrbiogpt-backend:latest").strip() or "syrbiogpt-backend:latest"
        try:
            client.images.get(backend_ref)
        except Exception as exc:
            message = f"Backend image required by Dockerfile is missing: {backend_ref}. Run ./start.sh --build or docker compose build backend first. Error: {exc}"
            cls._set_worker_base_build_error(message)
            return {"success": False, "image": cls.BASE_WORKER_IMAGE, "msg": message, "backend_image": backend_ref}

        build_path = _translate_to_host_path(os.path.abspath(project_path))
        logs: list[str] = []
        try:
            image, raw_logs = client.images.build(
                path=build_path,
                dockerfile="Dockerfile",
                tag=cls.BASE_WORKER_IMAGE,
                buildargs={"BACKEND_IMAGE": backend_ref},
                rm=True,
                forcerm=True,
            )
            for entry in raw_logs or []:
                if not isinstance(entry, dict):
                    continue
                text = str(entry.get("stream") or entry.get("status") or entry.get("error") or "").strip()
                if text:
                    logs.append(text)
            cls._set_worker_base_build_error("")
            return {
                "success": True,
                "image": cls.BASE_WORKER_IMAGE,
                "image_id": str(getattr(image, "short_id", "") or getattr(image, "id", "") or ""),
                "backend_image": backend_ref,
                "logs_tail": logs[-20:],
            }
        except Exception as exc:
            message = f"Failed to build {cls.BASE_WORKER_IMAGE}: {exc}"
            cls._set_worker_base_build_error(message)
            log_warning("[Container] Worker base image build failed:", exc)
            return {"success": False, "image": cls.BASE_WORKER_IMAGE, "msg": message, "backend_image": backend_ref, "logs_tail": logs[-20:]}

    @classmethod
    def start_worker_container(
        cls,
        worker_db_id,
        host_work_dir,
        custom_image_id=None,
        *,
        preserve_running_mount: bool = False,
        container_name_override: str | None = None,
        workspace_host_dir: str | None = None,
        runtime_labels: dict[str, str] | None = None,
    ):
        cls._set_worker_start_error("")
        client = cls._get_client()
        if not client:
            cls._set_worker_start_error("Docker client is not initialized. Ensure Docker Desktop/daemon is running and the backend can access docker.sock.")
            log_warning("[Container] Docker client not initialized.")
            return None

        container_name = str(container_name_override or cls.get_container_name(worker_db_id)).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container_name):
            cls._set_worker_start_error(f"Invalid Docker container name: {container_name}")
            return None
        image_resolution = cls.resolve_worker_image(custom_image_id)
        image_to_use = str(image_resolution.get("image") or cls.BASE_WORKER_IMAGE)
        memory_limit_gb = _worker_memory_limit_gb()
        memory_limit = f"{memory_limit_gb}g"
        memory_limit_bytes = memory_limit_gb * _GIB_BYTES
        container_labels = {
            "biolab.worker_id": str(worker_db_id),
            "biolab.requested_image": str(image_resolution.get("requested_image") or image_to_use),
            "biolab.image_fallback_used": "1" if image_resolution.get("fallback_used") else "0",
            "biolab.image_fallback_reason": str(image_resolution.get("fallback_reason") or ""),
            "biolab.memory_limit_gb": str(memory_limit_gb),
        }
        if runtime_labels:
            container_labels.update({
                str(key): cls._docker_label_value(value)
                for key, value in runtime_labels.items()
                if str(key or "").strip()
            })
        target_image_id = ""
        try:
            target_image = client.images.get(image_to_use)
            target_image_id = str(getattr(target_image, "id", "") or "").strip()
        except Exception as e:
            if _is_image_not_found(e):
                if image_to_use == cls.BASE_WORKER_IMAGE:
                    cls._set_worker_start_error(
                        f"Docker image not found: {image_to_use}. Build the Worker base image with "
                        "POST /api/worker/docker/base-image/build or run ./start.sh --detach."
                    )
                else:
                    cls._set_worker_start_error(f"Docker image not found: {image_to_use}")
                log_warning("[Container] Image not found:", image_to_use)
            else:
                cls._set_worker_start_error(f"Failed to inspect Docker image {image_to_use}: {e}")
                log_warning("[Container] Failed to inspect target image:", image_to_use, e)
            return None
        host_project_root, host_project_data_dir = resolve_project_data_dir(host_work_dir)
        abs_project_root_dir = _translate_to_host_path(host_project_root)
        abs_project_data_dir = _translate_to_host_path(host_project_data_dir)
        requested_workspace_dir = str(workspace_host_dir or "").strip() or _worker_workspace_dir(worker_db_id)
        abs_worker_workspace_dir = _translate_to_host_path(os.path.abspath(requested_workspace_dir))
        container_labels.update({
            "biolab.project_root": cls._docker_label_value(abs_project_root_dir),
            "biolab.project_data_dir": cls._docker_label_value(abs_project_data_dir),
            "biolab.project_data_mount": PROJECT_DATA_MOUNT,
            "biolab.worker_workspace_mount": WORKER_WORKSPACE_MOUNT,
        })
        try:
            os.makedirs(abs_project_data_dir, exist_ok=True)
            os.makedirs(abs_worker_workspace_dir, exist_ok=True)
        except Exception as e:
            cls._set_worker_start_error(
                f"Failed to prepare worker workspace/project data directories {abs_worker_workspace_dir} / {abs_project_data_dir}: {e}"
            )
            log_warning("[Container] Failed to ensure worker workspace/project data dirs:", abs_worker_workspace_dir, abs_project_data_dir, e)
            return None

        log_info(
            "[Container] Requesting",
            container_name,
            f"mount={WORKER_WORKSPACE_MOUNT} <-",
            abs_worker_workspace_dir,
            f"project_data={PROJECT_DATA_MOUNT} <-",
            abs_project_data_dir,
            "image=",
            image_to_use,
        )

        try:
            container = client.containers.get(container_name)

            mounts = container.attrs.get("Mounts", [])
            workspace_mount = next((m for m in mounts if m.get("Destination") == WORKER_WORKSPACE_MOUNT), None)
            project_data_mount = next((m for m in mounts if m.get("Destination") == PROJECT_DATA_MOUNT), None)

            should_recreate = False
            if workspace_mount:
                mounted_source = os.path.normpath(workspace_mount.get("Source", ""))
                target_source = os.path.normpath(abs_worker_workspace_dir)
                if mounted_source != target_source:
                    log_warning(
                        "[Container] Worker workspace mount path mismatch. Recreating.",
                        f"current={mounted_source}",
                        f"requested={target_source}",
                    )
                    should_recreate = True
            else:
                log_warning(f"[Container] Existing worker container has no {WORKER_WORKSPACE_MOUNT} mount. Recreating.")
                should_recreate = True
            if project_data_mount:
                mounted_source = os.path.normpath(project_data_mount.get("Source", ""))
                target_source = os.path.normpath(abs_project_data_dir)
                if mounted_source != target_source:
                    log_warning(
                        "[Container] Project data mount path mismatch. Recreating.",
                        f"current={mounted_source}",
                        f"requested={target_source}",
                    )
                    should_recreate = True
            else:
                log_warning(f"[Container] Existing worker container has no {PROJECT_DATA_MOUNT} mount. Recreating.")
                should_recreate = True

            container_config = container.attrs.get("Config", {}) if isinstance(container.attrs, dict) else {}
            existing_labels = container_config.get("Labels") if isinstance(container_config, dict) else {}
            if not isinstance(existing_labels, dict):
                existing_labels = {}
            existing_image_ref = str(container_config.get("Image") or "").strip() if isinstance(container_config, dict) else ""
            existing_image_id = str(container.attrs.get("Image") or "").strip() if isinstance(container.attrs, dict) else ""
            if existing_image_ref != image_to_use or (target_image_id and existing_image_id and existing_image_id != target_image_id):
                log_warning(
                    "[Container] Image mismatch. Recreating.",
                    f"current_ref={existing_image_ref}",
                    f"requested_ref={image_to_use}",
                    f"current_id={existing_image_id}",
                    f"requested_id={target_image_id}",
                )
                should_recreate = True
            host_config = container.attrs.get("HostConfig", {}) if isinstance(container.attrs, dict) else {}
            existing_memory_limit = int(host_config.get("Memory") or 0) if isinstance(host_config, dict) else 0
            if existing_memory_limit != memory_limit_bytes:
                try:
                    container.update(mem_limit=memory_limit, memswap_limit=memory_limit)
                    reload_fn = getattr(container, "reload", None)
                    if callable(reload_fn):
                        reload_fn()
                    refreshed_attrs = container.attrs if isinstance(container.attrs, dict) else {}
                    refreshed_host_config = (
                        refreshed_attrs.get("HostConfig", {})
                        if isinstance(refreshed_attrs.get("HostConfig"), dict)
                        else {}
                    )
                    updated_memory_limit = int(refreshed_host_config.get("Memory") or memory_limit_bytes)
                    if updated_memory_limit != memory_limit_bytes:
                        raise RuntimeError(
                            f"Docker reported memory limit {updated_memory_limit}, expected {memory_limit_bytes}"
                        )
                    log_info(
                        "[Container] Updated Worker memory limit in place.",
                        f"current={existing_memory_limit}",
                        f"requested={memory_limit_bytes}",
                    )
                except Exception as update_err:
                    log_warning(
                        "[Container] Memory limit update failed; recreating.",
                        f"current={existing_memory_limit}",
                        f"requested={memory_limit_bytes}",
                        update_err,
                    )
                    should_recreate = True
            for key, expected_value in container_labels.items():
                # Docker cannot mutate labels in place. HostConfig.Memory is the
                # runtime source of truth for containers created before this
                # resource label existed.
                if key == "biolab.memory_limit_gb":
                    continue
                if str(existing_labels.get(key) or "") != expected_value:
                    log_warning("[Container] Runtime label mismatch. Recreating.", key)
                    should_recreate = True
                    break

            if should_recreate and preserve_running_mount and container.status == "running":
                # WorkerCenter/package-manager actions do not require a specific
                # project-data mount.  Rebinding their shared worker container
                # while a BioLab task is executing invalidates the task's live
                # Docker object and persistent kernel.  Keep the running mount
                # for auxiliary runtime actions; BioLab execution calls this
                # method without this flag and can still deliberately rebind.
                log_info(
                    "[Container] Preserving running worker mount for auxiliary action:",
                    container_name,
                )
                return container

            if should_recreate:
                try:
                    container.stop(timeout=1)
                    container.remove(force=True)
                except Exception as e:
                    cls._set_worker_start_error(f"Failed to remove stale worker container {container_name}: {e}")
                    log_warning("[Container] Failed to remove stale container:", e)
            else:
                if container.status != "running":
                    try:
                        container.start()
                    except Exception as e:
                        log_warning("[Container] Existing worker container failed to start; recreating.", container_name, e)
                        try:
                            container.remove(force=True)
                        except Exception as remove_err:
                            cls._set_worker_start_error(
                                f"Existing worker container {container_name} failed to start ({e}) and could not be removed: {remove_err}"
                            )
                            log_warning("[Container] Failed to remove failed container:", remove_err)
                            return None
                    else:
                        return container
                else:
                    return container

        except Exception as e:
            if not _is_not_found(e):
                log_warning("[Container] Failed to inspect existing container:", e)

        try:
            log_info("[Container] Launching new container:", container_name)
            env_vars = cls._worker_container_environment()
            env_vars.update({
                "BIOLAB_WORKER_WORKSPACE": WORKER_WORKSPACE_MOUNT,
                "BIOLAB_PROJECT_DATA": PROJECT_DATA_MOUNT,
            })
            container = client.containers.run(
                image=image_to_use,
                name=container_name,
                detach=True,
                volumes={
                    abs_worker_workspace_dir: {"bind": WORKER_WORKSPACE_MOUNT, "mode": "rw"},
                    abs_project_data_dir: {"bind": PROJECT_DATA_MOUNT, "mode": "rw"},
                },
                environment=(env_vars if env_vars else None),
                labels=container_labels,
                mem_limit=memory_limit,
                memswap_limit=memory_limit,
                nano_cpus=2_000_000_000,  # 2 CPU
            )
            time.sleep(1)
            return container
        except Exception as e:
            if _is_image_not_found(e):
                if image_to_use == cls.BASE_WORKER_IMAGE:
                    cls._set_worker_start_error(
                        f"Docker image not found: {image_to_use}. Build the Worker base image with "
                        "POST /api/worker/docker/base-image/build or run ./start.sh --detach."
                    )
                else:
                    cls._set_worker_start_error(f"Docker image not found: {image_to_use}")
                log_warning("[Container] Image not found:", image_to_use)
                return None
            cls._set_worker_start_error(f"Docker run failed for {container_name} using image {image_to_use}: {e}")
            log_warning("[Container] Docker run failed:", e)
            return None

    @classmethod
    def start_specialist_container(
        cls,
        *,
        instance_id: str,
        legacy_worker_id: int,
        host_work_dir: str,
        workspace_host_dir: str,
        custom_image_id: str | None = None,
    ):
        """Start one isolated Docker container for a project Specialist instance.

        The legacy Worker ID selects the compatible image/runtime profile, while
        the stable Specialist instance ID owns the container name and writable
        workspace. Existing Worker callers keep their original behavior.
        """
        safe_worker_id = int(legacy_worker_id or 0)
        if safe_worker_id <= 0:
            cls._set_worker_start_error("legacy_worker_id must be positive for the phase-one runtime adapter")
            return None
        container_name = cls.get_specialist_container_name(instance_id)
        return cls.start_worker_container(
            worker_db_id=safe_worker_id,
            host_work_dir=host_work_dir,
            custom_image_id=custom_image_id,
            container_name_override=container_name,
            workspace_host_dir=workspace_host_dir,
            runtime_labels={
                "biolab.runtime_kind": "specialist_instance",
                "biolab.specialist_instance_id": str(instance_id),
                "biolab.legacy_worker_id": str(safe_worker_id),
            },
        )

    @classmethod
    def stop_worker(cls, worker_db_id):
        cls.stop_container_by_name(cls.get_container_name(worker_db_id))

    @classmethod
    def stop_specialist_container(cls, instance_id: str) -> bool:
        return cls.stop_container_by_name(cls.get_specialist_container_name(instance_id), remove=False)

    @classmethod
    def stop_container_by_name(cls, container_name: str, *, remove: bool = True) -> bool:
        client = cls._get_client()
        if not client:
            return False
        try:
            container = client.containers.get(container_name)
            container.stop()
            if remove:
                container.remove()
            log_info("[Container] Runtime container " + ("removed:" if remove else "stopped; environment retained:"), container_name)
            return True
        except Exception as e:
            if _is_not_found(e):
                return True
            log_warning("[Container] stop container failed:", container_name, e)
            return False

    @staticmethod
    def exec_command(container, cmd, *, workdir: str | None = None):
        """Execute shell command inside worker container safely."""
        try:
            # Settings are authoritative for every new process, including an
            # existing Workspace/Hub container created before proxy changes.
            # Pass credentials as exec environment, never in Tool Call text.
            exec_log = container.exec_run(cmd=["bash", "-lc", cmd], workdir=(workdir or PROJECT_DATA_MOUNT),
                environment=get_worker_proxy_environment(include_disabled=True))
            output = exec_log.output.decode("utf-8", errors="ignore")
            return exec_log.exit_code, output
        except Exception as e:
            return 1, f"[ContainerExecError] {e}"

    @classmethod
    def exec_run_streaming(cls, container, cmd: str, *, workdir: str | None = None):
        """Execute shell command with streaming output via Docker low-level API.

        Returns (exec_id, output_generator).
        After exhausting the generator, call:
            client.api.exec_inspect(exec_id)['ExitCode']
        to retrieve the exit code.

        Uses low-level exec_create/exec_start instead of container.exec_run(stream=True)
        because the high-level API does not expose the exec_id needed for exit-code inspection.
        """
        client = cls._get_client()
        if client is None:
            raise RuntimeError("Docker client not available")
        exec_instance = client.api.exec_create(
            container.id,
            ["bash", "-lc", cmd],
            stdout=True,
            stderr=True,
            workdir=(workdir or PROJECT_DATA_MOUNT),
            environment=get_worker_proxy_environment(include_disabled=True),
        )
        exec_id = exec_instance["Id"]
        output_gen = client.api.exec_start(exec_id, stream=True, demux=False)
        return exec_id, output_gen

    @classmethod
    def is_available(cls) -> bool:
        return cls._get_client() is not None

    @classmethod
    def list_local_image_tags(cls, *, limit: int = 500) -> list[dict]:
        """Return local Docker image tags usable as worker runtime overrides."""
        client = cls._get_client()
        if not client:
            return []
        rows: list[dict] = []
        seen: set[str] = set()
        try:
            images = client.images.list()
            for image in images:
                tags = list(getattr(image, "tags", []) or [])
                if not tags:
                    continue
                image_id = str(getattr(image, "short_id", "") or getattr(image, "id", "") or "").strip()
                created = str((getattr(image, "attrs", {}) or {}).get("Created") or "")
                size = int((getattr(image, "attrs", {}) or {}).get("Size") or 0)
                for tag in tags:
                    clean = str(tag or "").strip()
                    if not clean or clean in seen:
                        continue
                    seen.add(clean)
                    priority = 0 if clean.startswith("biolab_saved_") else (1 if clean.startswith(cls.BASE_WORKER_IMAGE.split(":")[0]) else 2)
                    rows.append({"tag": clean, "image_id": image_id, "created": created, "size": size, "priority": priority})
        except Exception as e:
            log_warning("[Container] Failed to list Docker images:", e)
            return []
        rows.sort(key=lambda row: (int(row.get("priority") or 9), str(row.get("tag") or "")))
        return rows[: max(1, int(limit or 500))]

    @classmethod
    def worker_container_stats(cls) -> dict:
        client = cls._get_client()
        if not client:
            return {"available": False, "total": 0, "running": 0}
        total = 0
        running = 0
        try:
            for container in client.containers.list(all=True):
                if container.name.startswith("biolab_worker_"):
                    total += 1
                    if container.status == "running":
                        running += 1
        except Exception as e:
            log_warning("[Container] Failed to collect worker stats:", e)
        return {"available": True, "total": total, "running": running}

    @classmethod
    def system_resource_stats(cls) -> dict:
        """Return the resources visible to the backend's Docker/WSL runtime."""
        try:
            cpu_used_percent = max(
                0.0,
                min(100.0, float(psutil.cpu_percent(interval=0.05))),
            )
            memory = psutil.virtual_memory()
            total_bytes = max(0, int(memory.total or 0))
            available_bytes = max(0, int(memory.available or 0))
            memory_used_percent = max(
                0.0,
                min(100.0, float(memory.percent or 0.0)),
            )
            return {
                "available": True,
                "scope": "backend_runtime",
                "cpu": {
                    "logical_cores": max(0, int(psutil.cpu_count(logical=True) or 0)),
                    "used_percent": round(cpu_used_percent, 1),
                    "available_percent": round(100.0 - cpu_used_percent, 1),
                },
                "memory": {
                    "total_bytes": total_bytes,
                    "available_bytes": available_bytes,
                    "used_percent": round(memory_used_percent, 1),
                    "available_percent": round(100.0 - memory_used_percent, 1),
                },
            }
        except Exception as exc:
            log_warning("[Container] Failed to collect system resource stats:", exc)
            return {"available": False, "scope": "backend_runtime"}

    @classmethod
    def stop_all_containers(cls):
        client = cls._get_client()
        if not client:
            return False
        try:
            containers = client.containers.list(all=True)
            count = 0
            for container in containers:
                if "biolab_worker" in container.name:
                    try:
                        container.stop(timeout=1)
                        container.remove(force=True)
                        count += 1
                    except Exception as e:
                        log_warning("[Container] Failed to remove", container.name, e)
            log_info("[Container] Cleanup complete. removed=", count)
            return True
        except Exception as e:
            log_warning("[Container] Cleanup failed:", e)
            return False

    @classmethod
    def remove_image(cls, image_ref: str) -> bool:
        client = cls._get_client()
        if not client:
            return False
        target = str(image_ref or "").strip()
        if not target:
            return False
        try:
            client.images.remove(image=target, force=True)
            log_info("[Container] Image removed:", target)
            return True
        except Exception as e:
            if _is_image_not_found(e):
                return True
            log_warning("[Container] remove_image failed:", target, e)
            return False
