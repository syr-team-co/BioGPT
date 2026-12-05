from __future__ import annotations

import hashlib
import json
import os
import shlex
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from backend.services.biolab.worker import worker_registry_service
from backend.services.runtime import first_tool_profile as tool_profile
from backend.services.biolab.worker.container_runtime_service import (
    PROJECT_DATA_MOUNT,
    ContainerManager,
)

RUNTIME_STATE_TTL_SECONDS = 300
RUNTIME_STATE_SCHEMA_VERSION = 1
CANONICAL_CONDA_PREFIX = "/workspace/runtime/conda"
DISCOVERY_ROOTS = ("/workspace", "/opt", "/root", "/usr/local")
DISCOVERY_MAX_DEPTH = 5


TOOL_CANDIDATES: dict[str, tuple[str, ...]] = {
    "micromamba": (
        "micromamba",
        f"{CANONICAL_CONDA_PREFIX}/bin/micromamba",
        "/opt/conda/bin/micromamba",
        "/usr/local/conda/bin/micromamba",
        "/workspace/miniforge3/bin/micromamba",
        "/workspace/miniconda3/bin/micromamba",
        "/root/micromamba/bin/micromamba",
    ),
    "mamba": (
        "mamba",
        f"{CANONICAL_CONDA_PREFIX}/bin/mamba",
        "/opt/conda/bin/mamba",
        "/usr/local/conda/bin/mamba",
        "/workspace/miniforge3/bin/mamba",
        "/workspace/miniconda3/bin/mamba",
        "/root/miniconda3/bin/mamba",
        "/root/anaconda3/bin/mamba",
    ),
    "conda": (
        "conda",
        f"{CANONICAL_CONDA_PREFIX}/bin/conda",
        "/opt/conda/bin/conda",
        "/usr/local/conda/bin/conda",
        "/workspace/miniforge3/bin/conda",
        "/workspace/miniconda3/bin/conda",
        "/root/miniconda3/bin/conda",
        "/root/anaconda3/bin/conda",
    ),
    "python3": ("python3", "/usr/bin/python3", "/usr/local/bin/python3", f"{CANONICAL_CONDA_PREFIX}/bin/python3", "/opt/conda/bin/python3", "/workspace/miniforge3/bin/python3"),
    "python": ("python", "/usr/bin/python", "/usr/local/bin/python", f"{CANONICAL_CONDA_PREFIX}/bin/python", "/opt/conda/bin/python", "/workspace/miniforge3/bin/python"),
    "pip": ("pip", "pip3", "/usr/bin/pip", "/usr/bin/pip3", "/usr/local/bin/pip", f"{CANONICAL_CONDA_PREFIX}/bin/pip", "/opt/conda/bin/pip", "/workspace/miniforge3/bin/pip"),
    "R": ("R", "/usr/bin/R", "/usr/local/bin/R", f"{CANONICAL_CONDA_PREFIX}/bin/R", "/opt/conda/bin/R", "/workspace/miniforge3/bin/R", "/workspace/miniconda3/bin/R"),
    "Rscript": ("Rscript", "/usr/bin/Rscript", "/usr/local/bin/Rscript", f"{CANONICAL_CONDA_PREFIX}/bin/Rscript", "/opt/conda/bin/Rscript", "/workspace/miniforge3/bin/Rscript", "/workspace/miniconda3/bin/Rscript"),
    "wget": ("wget", "/usr/bin/wget", "/usr/local/bin/wget", "/opt/conda/bin/wget"),
    "curl": ("curl", "/usr/bin/curl", "/usr/local/bin/curl", "/opt/conda/bin/curl"),
    "git": ("git", "/usr/bin/git", "/usr/local/bin/git", "/opt/conda/bin/git"),
}

VERSION_ARGS: dict[str, tuple[str, ...]] = {
    "micromamba": ("--version",),
    "mamba": ("--version",),
    "conda": ("--version",),
    "python3": ("--version",),
    "python": ("--version",),
    "pip": ("--version",),
    "R": ("--version",),
    "Rscript": ("--version",),
    "wget": ("--version",),
    "curl": ("--version",),
    "git": ("--version",),
}


_RUNTIME_STATE_CACHE: dict[int | tuple[int, str], dict[str, Any]] = {}
_RUNTIME_STATE_LOCK = threading.RLock()
_PROCESS_JOBS: dict[str, dict[str, Any]] = {}
_MUTATION_ENV_PREFIX = ContextVar("worker_runtime_mutation_env_prefix", default=None)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _worker_state_path(worker_id: int) -> Path:
    return Path(worker_registry_service.PROJECT_ROOT) / "instance" / "biolab_registry" / "workers" / str(max(0, int(worker_id or 0))) / "runtime_state.json"


def _container_identity(container: Any) -> dict[str, str]:
    attrs = getattr(container, "attrs", None)
    if not isinstance(attrs, dict):
        attrs = {}
    # Only interpreter-selection variables participate; never persist secrets
    # from the container's complete environment in runtime capability records.
    selected_env = sorted(value for value in (attrs.get('Config', {}).get('Env') or [])
                          if str(value).split('=', 1)[0] in {
                              'PATH', 'R_HOME', 'R_LIBS', 'R_LIBS_USER', 'R_LIBS_SITE',
                              'CONDA_PREFIX', 'VIRTUAL_ENV', 'PYTHONPATH', 'LD_LIBRARY_PATH'})
    return {
        "container_id": str(getattr(container, "id", "") or attrs.get("Id") or "").strip(),
        "image_id": str(attrs.get("Image") or "").strip(),
        "container_name": str(getattr(container, "name", "") or "").strip(),
        "container_started_at": str((attrs.get('State') or {}).get('StartedAt') or ''),
        "launch_environment_hash": hashlib.sha256(json.dumps(selected_env).encode()).hexdigest(),
    }


def _has_container_identity(container: Any | None) -> bool:
    if container is None:
        return False
    attrs = getattr(container, "attrs", None)
    identity = _container_identity(container)
    container_id = identity.get("container_id") or ""
    # Real docker.models.containers.Container objects carry attrs and/or long
    # Docker ids. Bare test doubles such as object() or SimpleNamespace(id="x")
    # should not trigger runtime probes or cached-state reuse.
    return bool((isinstance(attrs, dict) and (attrs.get("Id") or attrs.get("Image"))) or len(container_id) >= 12 or identity.get("container_name"))


def _state_identity_matches(state: dict[str, Any], container: Any) -> bool:
    identity = _container_identity(container)
    if not (identity.get("container_id") or identity.get("container_name") or identity.get("image_id")):
        return False
    state_container_id = str(state.get("container_id") or "").strip()
    state_image_id = str(state.get("image_id") or "").strip()
    state_container_name = str(state.get("container_name") or "").strip()
    if state_container_id and identity.get("container_id") and state_container_id != identity["container_id"]:
        return False
    if state_image_id and identity.get("image_id") and state_image_id != identity["image_id"]:
        return False
    if state_container_name and identity.get("container_name") and state_container_name != identity["container_name"]:
        return False
    for field in ('container_started_at', 'launch_environment_hash'):
        if identity.get(field) and state.get(field) != identity[field]:
            return False
    return True


def _parse_checked_at_ms(state: dict[str, Any]) -> float:
    raw = str(state.get("checked_at") or "").strip()
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp() * 1000
    except Exception:
        return 0.0


def _is_state_fresh(state: dict[str, Any], *, ttl_seconds: int = RUNTIME_STATE_TTL_SECONDS) -> bool:
    checked_ms = _parse_checked_at_ms(state)
    if checked_ms <= 0:
        return False
    return (time.time() * 1000 - checked_ms) <= max(1, int(ttl_seconds or RUNTIME_STATE_TTL_SECONDS)) * 1000


def _runtime_scope_key(identity: dict[str, Any]) -> str:
    scope = [identity.get(key, "") for key in ("container_id", "image_id", "container_started_at")]
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def _scoped_state_path(worker_id: int, identity: dict[str, Any]) -> Path:
    return _worker_state_path(worker_id).parent / "runtime_states" / (_runtime_scope_key(identity) + ".json")


def _read_state_file(worker_id: int, identity: dict[str, Any] | None = None) -> dict[str, Any] | None:
    path = _scoped_state_path(worker_id, identity) if identity else _worker_state_path(worker_id)
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_state_file(worker_id: int, state: dict[str, Any]) -> None:
    path = _worker_state_path(worker_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True)
        if state.get("container_id"):
            scoped = _scoped_state_path(worker_id, state)
            scoped.parent.mkdir(parents=True, exist_ok=True)
            _atomic_runtime_write(scoped, text)
        # Preserve the historical latest-worker snapshot for Hub readers that
        # have no concrete container. Execution readers use scoped entries.
        _atomic_runtime_write(path, text)
    except Exception:
        # Runtime state is a performance/correctness aid, not a hard dependency.
        return


def _atomic_runtime_write(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _mutation_directory(worker_id: int, identity: dict[str, Any]) -> Path:
    # Worker profiles can be used by several project containers. A mutation
    # in one container must not invalidate another container's capabilities.
    return _worker_state_path(worker_id).parent / "runtime_mutations" / _runtime_scope_key(identity)


@contextmanager
def _runtime_file_lock(handle, *, wait=True):
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    acquired = False
    deadline = time.monotonic() + 10
    try:
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (OSError, BlockingIOError):
                if not wait:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Runtime environment marker is busy")
                time.sleep(0.01)
        yield acquired
    finally:
        if acquired:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def _mutation_directory_lock(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        with _runtime_file_lock(handle):
            yield


def _mutation_snapshot_unlocked(directory: Path) -> dict[str, Any]:
    epoch = directory / "generation"
    generation = epoch.read_text(encoding="utf-8") if epoch.exists() else ""
    tokens = sorted(directory.glob("*.pending"))
    active = False
    for token in tokens:
        # An unlocked token is not proof an orphan Docker command exited.
        # Only a normally ended dispatch is eligible for probe-based cleanup.
        with token.open("r+b") as handle, _runtime_file_lock(handle, wait=False) as available:
            if available:
                handle.seek(0)
                active = active or handle.read(16) != b"ended"
            else:
                active = True
    return {"generation": generation, "tokens": tokens, "active": active, "dirty": bool(tokens)}


def _mutation_snapshot(worker_id: int, identity: dict[str, Any]) -> dict[str, Any]:
    directory = _mutation_directory(worker_id, identity)
    if not directory.exists():
        return {"generation": "", "tokens": [], "active": False, "dirty": False}
    with _mutation_directory_lock(directory):
        return _mutation_snapshot_unlocked(directory)


def _tool_condition(candidate: str) -> str:
    candidate = str(candidate or "").strip()
    if "/" in candidate:
        return f"test -x {shlex.quote(candidate)}"
    return f"command -v {shlex.quote(candidate)} >/dev/null 2>&1"


def _tool_path_expr(candidate: str) -> str:
    candidate = str(candidate or "").strip()
    if "/" in candidate:
        return f"printf '%s\\n' {shlex.quote(candidate)}"
    return f"command -v {shlex.quote(candidate)}"


def _version_command(path: str, tool: str) -> str:
    args = VERSION_ARGS.get(tool) or ("--version",)
    safe_args = " ".join(shlex.quote(arg) for arg in args)
    return f"{shlex.quote(path)} {safe_args} 2>&1 | head -n 1"


def _discovery_command(tool: str) -> str:
    safe_tool = shlex.quote(str(tool or "").strip())
    roots = " ".join(shlex.quote(root) for root in DISCOVERY_ROOTS)
    return (
        "for root in " + roots + "; do "
        "[ -d \"$root\" ] || continue; "
        f"find \"$root\" -maxdepth {int(DISCOVERY_MAX_DEPTH)} -type f -name {safe_tool} -perm /111 2>/dev/null; "
        "done | head -n 20"
    )


def _dedupe(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        clean = str(item or "").strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        out.append(clean)
    return out


def _batch_inspect_tools(container, selected):
    """Do the same ordered read-only probes in one login shell. No shared image cache."""
    # NUL framing is local to Docker and never written to a trace or the registry.
    # A profile banner, malformed/truncated frame or older shell falls back to the
    # reference implementation rather than registering missing or guessed tools.
    lines = [r"printf 'biogpt-tools-v1\0'"]
    for tool in selected:
        lines += ["(", "p=''; src=probe"]
        for candidate in _dedupe(TOOL_CANDIDATES[tool]):
            src = "candidate" if "/" in candidate else "path"
            lines.append(f'if [ -z "$p" ] && {_tool_condition(candidate)}; then '
                         f'p=$({_tool_path_expr(candidate)}); src={src}; fi')
        lines.append('if [ -z "$p" ]; then while IFS= read -r found; do '
                     'if [ -x "$found" ]; then p=$found; src=discovery; break; fi; '
                     f'done < <({_discovery_command(tool)}); fi')
        options = shlex.join(VERSION_ARGS.get(tool, ("--version",)))
        lines += [f'v=""; if [ -n "$p" ]; then v=$("$p" {options} 2>&1 | head -n 1) || v=""; fi',
                  r"printf '%s\0' " + shlex.quote(tool) + ' "$src" "$p" "$v"', ") || exit 82"]
    lines.append(r"printf 'end\0'")
    tool_profile.count_probe()
    code, output = ContainerManager.exec_command(container, "\n".join(lines), workdir=PROJECT_DATA_MOUNT)
    if str(output or "").startswith("[ContainerExecError]"):
        raise RuntimeError("Runtime capability probe transport failed")
    if code or not output or len(output) > 256 * 1024:
        return None
    fields = output.split("\0")
    if len(fields) != 4 * len(selected) + 3 or fields[0] != "biogpt-tools-v1" or fields[-2:] != ["end", ""]:
        return None
    tools = {}
    for i, tool in enumerate(selected):
        name, src, path, version = fields[1 + 4*i:5 + 4*i]
        if name != tool or src not in {"path", "candidate", "discovery", "probe"} or (not path) != (src == "probe"):
            return None
        tools[tool] = {"available": bool(path), "path": path or None,
                       "version": version.strip() if path else None, "checked_at": _utc_now_iso(), "source": src}
    return tools


class WorkerRuntime:
    """Deterministic runtime layer for WorkerCenter Docker workers.

    Package Manager and Worker Chat can use this as the single entry point for
    worker-container execution, background process bookkeeping, and robust tool
    resolution (conda/R/python/etc.).  The LLM may still parse user intent, but
    environment facts come from this service, not from chat-history inference.
    """

    @staticmethod
    def process_jobs() -> dict[str, dict[str, Any]]:
        return _PROCESS_JOBS

    @staticmethod
    def start_container(
        worker_id: int,
        *,
        worker: Any | None = None,
        host_work_dir: str | None = None,
        specialist_instance_id: str | None = None,
        project_path: str | None = None,
    ):
        instance_id = str(specialist_instance_id or "").strip()
        if instance_id:
            from backend.services.specialist.specialist_system_service import (
                specialist_system,
            )

            _instance, container = specialist_system.runtime.start_with_container(
                project_path=str(project_path or host_work_dir or "").strip(),
                instance_id=instance_id,
            )
            return container
        if worker is None:
            worker = worker_registry_service.get_worker_record(int(worker_id or 0))
        custom_image = str(getattr(worker, "docker_image_id", "") or "").strip() or None
        return ContainerManager.start_worker_container(
            worker_db_id=int(worker_id or 0),
            host_work_dir=str(host_work_dir or Path(worker_registry_service.PROJECT_ROOT) / "training_workspace"),
            custom_image_id=custom_image,
            preserve_running_mount=True,
        )

    @staticmethod
    def load_state(worker_id: int, *, container: Any | None = None, allow_stale: bool = False) -> dict[str, Any] | None:
        worker_id = int(worker_id or 0)
        identity = _container_identity(container) if container is not None else None
        key = (worker_id, _runtime_scope_key(identity)) if identity else worker_id
        with _RUNTIME_STATE_LOCK:
            state = _RUNTIME_STATE_CACHE.get(key)
            if state is None:
                state = _read_state_file(worker_id, identity)
                if state is None and identity:
                    state = _RUNTIME_STATE_CACHE.get(worker_id) or _read_state_file(worker_id)
            if not isinstance(state, dict):
                return None
            if container is not None and not _state_identity_matches(state, container):
                return None
            if not allow_stale and not _is_state_fresh(state):
                return None
            _RUNTIME_STATE_CACHE[key] = state
            state = dict(state)
        # Always consult the small durable generation/marker, even when this
        # process has a fresh memory cache. Another process may have installed
        # packages in this container since the cache was read.
        try:
            mutation = _mutation_snapshot(worker_id, state)
        except (OSError, ValueError):
            return None
        if mutation["dirty"] or state.get("environment_generation", "") != mutation["generation"]:
            return None
        return state

    @staticmethod
    @contextmanager
    def environment_mutation(worker_id: int, *, container: Any):
        """Invalidate before dispatch; never clean capabilities merely on exit.

        Each operation holds its own token lock, not a global execution lock.
        A full successful inspection after all operations have ended may clear
        pending tokens. An abandoned active token cannot prove that an orphan
        Docker command exited: it remains dirty until container replacement/
        restart or an external quiescence reconciliation, never just a TTL.
        """
        if int(worker_id or 0) <= 0 or not _has_container_identity(container):
            yield {"uncertain": False}
            return
        identity = _container_identity(container)
        # Resolve fallback directories once BEFORE becoming dirty. The actual
        # dispatch may call exec more than once (write_and_run writes a script,
        # then runs it); those calls inherit this prepared prefix, never a new
        # full probe of their own active mutation. It does not become a cache
        # authority and cannot leak into another thread/process or later turn.
        prefix = WorkerRuntime.env_prefix(worker_id, container=container)
        directory = _mutation_directory(worker_id, identity)
        token = uuid.uuid4().hex
        with ExitStack() as stack:
            with _mutation_directory_lock(directory):
                handle = stack.enter_context((directory / (token + ".pending")).open("x+b"))
                handle.write(b"active")
                handle.flush()
                os.fsync(handle.fileno())
                if not stack.enter_context(_runtime_file_lock(handle, wait=False)):
                    raise RuntimeError("Cannot own runtime mutation token")
                _atomic_runtime_write(directory / "generation", token)
            operation = {"uncertain": False}
            prefix_token = _MUTATION_ENV_PREFIX.set((int(worker_id), identity, prefix))
            try:
                yield operation
                if not operation["uncertain"]:
                    handle.seek(0)
                    handle.truncate()
                    handle.write(b"ended")
                    handle.flush()
                    os.fsync(handle.fileno())
            finally:
                _MUTATION_ENV_PREFIX.reset(prefix_token)

    @staticmethod
    def save_state(worker_id: int, state: dict[str, Any]) -> dict[str, Any]:
        worker_id = int(worker_id or 0)
        with _RUNTIME_STATE_LOCK:
            _RUNTIME_STATE_CACHE[worker_id] = dict(state)
            if state.get("container_id"):
                _RUNTIME_STATE_CACHE[(worker_id, _runtime_scope_key(state))] = dict(state)
            _write_state_file(worker_id, state)
        return state

    @staticmethod
    def register_tool(worker_id: int, tool: str, path: str, *, container: Any | None = None, version: str | None = None, source: str = "registered") -> dict[str, Any]:
        worker_id = int(worker_id or 0)
        tool = str(tool or "").strip()
        path = str(path or "").strip()
        if worker_id <= 0 or not tool or not path:
            return {}
        state = WorkerRuntime.load_state(worker_id, container=container, allow_stale=True) or {
            "schema_version": RUNTIME_STATE_SCHEMA_VERSION,
            "worker_id": worker_id,
            "checked_at": _utc_now_iso(),
            "tools": {},
        }
        if container is not None and _has_container_identity(container):
            state.update(_container_identity(container))
        tools = state.get("tools") if isinstance(state.get("tools"), dict) else {}
        tools[tool] = {
            "available": True,
            "path": path,
            "version": str(version or "").strip(),
            "checked_at": _utc_now_iso(),
            "source": source,
        }
        state["tools"] = tools
        state["checked_at"] = _utc_now_iso()
        return WorkerRuntime.save_state(worker_id, state)

    @staticmethod
    def inspect(worker_id: int, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None, force: bool = False, tools: Iterable[str] | None = None) -> dict[str, Any]:
        worker_id = int(worker_id or 0)
        if worker_id <= 0:
            return {"schema_version": RUNTIME_STATE_SCHEMA_VERSION, "worker_id": worker_id, "tools": {}, "checked_at": _utc_now_iso()}
        if container is None:
            container = WorkerRuntime.start_container(worker_id, worker=worker, host_work_dir=host_work_dir)
        if container is None:
            state = {
                "schema_version": RUNTIME_STATE_SCHEMA_VERSION,
                "worker_id": worker_id,
                "checked_at": _utc_now_iso(),
                "tools": {},
                "error": ContainerManager.last_worker_start_error(),
            }
            return WorkerRuntime.save_state(worker_id, state)
        if not _has_container_identity(container):
            # Unit tests often monkeypatch Docker with bare objects. Do not run a
            # full probe or persist state for containers that cannot be tied to a
            # concrete Docker identity; otherwise probe commands pollute business
            # command assertions and stale fake state leaks between tests.
            return {
                "schema_version": RUNTIME_STATE_SCHEMA_VERSION,
                "worker_id": worker_id,
                "checked_at": _utc_now_iso(),
                "tools": {},
                "container_id": "",
                "image_id": "",
                "container_name": "",
            }
        if not force:
            cached = WorkerRuntime.load_state(worker_id, container=container, allow_stale=False)
            if cached:
                return cached
        selected_tools = list(tools or TOOL_CANDIDATES.keys())
        identity = _container_identity(container)
        mutation_before = _mutation_snapshot(worker_id, identity)
        existing_state = WorkerRuntime.load_state(worker_id, container=container, allow_stale=True) or {}
        existing_tools = existing_state.get("tools") if isinstance(existing_state.get("tools"), dict) else {}
        inspected_tools: dict[str, dict[str, Any]] = dict(existing_tools) if tools else {}
        batch = None
        if tools is None and tool_profile.batched():
            with tool_profile.stage("probe_batch"):
                batch = _batch_inspect_tools(container, selected_tools)
        if batch is None:
            for tool in selected_tools:
                with tool_profile.stage("probe", tool=tool):
                    inspected_tools[str(tool)] = WorkerRuntime._inspect_tool(container, str(tool))
        else:
            inspected_tools.update(batch)
        tool_profile.report_probes()
        state = {
            "schema_version": RUNTIME_STATE_SCHEMA_VERSION,
            "worker_id": worker_id,
            **identity,
            "checked_at": _utc_now_iso(),
            "tools": inspected_tools,
            "environment_generation": mutation_before["generation"],
        }
        directory = _mutation_directory(worker_id, identity)
        with _mutation_directory_lock(directory):
            current = _mutation_snapshot_unlocked(directory)
            stable = (not mutation_before["active"] and not current["active"]
                      and current["generation"] == mutation_before["generation"])
            if not stable or (current["dirty"] and tools):
                # In particular, env_prefix's pre-command inspection must not
                # bless an operation whose mutation token is still active.
                return {**state, "environment_dirty": True}
            result = WorkerRuntime.save_state(worker_id, state)
            if not tools:
                for token in current["tokens"]:
                    token.unlink(missing_ok=True)
            return result

    @staticmethod
    def _inspect_tool(container: Any, tool: str) -> dict[str, Any]:
        candidates = _dedupe(TOOL_CANDIDATES.get(tool) or (tool,))
        for candidate in candidates:
            found = WorkerRuntime._probe_tool_candidate(container, tool, candidate, source="path" if "/" not in candidate else "candidate")
            if found.get("available"):
                return found
        # Final fallback: bounded discovery. This is intentionally limited to
        # worker/runtime roots so a new conda installed at an unusual but sane
        # prefix is registered without scanning the whole filesystem.
        tool_profile.count_probe()
        exit_code, output = ContainerManager.exec_command(container, _discovery_command(tool), workdir=PROJECT_DATA_MOUNT)
        if str(output or "").startswith("[ContainerExecError]"):
            raise RuntimeError("Runtime capability discovery transport failed")
        if exit_code == 0 and str(output or "").strip():
            for path in _dedupe(str(output or "").splitlines()):
                found = WorkerRuntime._probe_tool_candidate(container, tool, path, source="discovery")
                if found.get("available"):
                    return found
        return {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso(), "source": "probe"}

    @staticmethod
    def _probe_tool_candidate(container: Any, tool: str, candidate: str, *, source: str) -> dict[str, Any]:
        command = f"if {_tool_condition(candidate)}; then {_tool_path_expr(candidate)}; else exit 9; fi"
        tool_profile.count_probe()
        exit_code, output = ContainerManager.exec_command(container, command, workdir=PROJECT_DATA_MOUNT)
        if str(output or "").startswith("[ContainerExecError]"):
            raise RuntimeError("Runtime capability probe transport failed")
        path = str(output or "").strip().splitlines()[0].strip() if output else ""
        if exit_code != 0 or not path:
            return {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso(), "source": source}
        tool_profile.count_probe()
        version_exit, version_output = ContainerManager.exec_command(container, _version_command(path, tool), workdir=PROJECT_DATA_MOUNT)
        if str(version_output or "").startswith("[ContainerExecError]"):
            raise RuntimeError("Runtime capability version probe transport failed")
        version = str(version_output or "").strip().splitlines()[0].strip() if version_output else ""
        return {
            "available": True,
            "path": path,
            "version": version if version_exit == 0 else "",
            "checked_at": _utc_now_iso(),
            "source": source,
        }

    @staticmethod
    def validate_tool(worker_id: int, tool: str, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None) -> dict[str, Any]:
        state = WorkerRuntime.load_state(int(worker_id or 0), container=container, allow_stale=True) or {}
        tool_state = ((state.get("tools") if isinstance(state, dict) else {}) or {}).get(tool) or {}
        path = str(tool_state.get("path") or "").strip() if isinstance(tool_state, dict) else ""
        if not path:
            return WorkerRuntime.resolve_tool(worker_id, tool, container=container, worker=worker, host_work_dir=host_work_dir, force=True)
        if container is None:
            container = WorkerRuntime.start_container(worker_id, worker=worker, host_work_dir=host_work_dir)
        if container is None:
            return {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso(), "error": ContainerManager.last_worker_start_error()}
        exit_code, _ = ContainerManager.exec_command(container, f"test -x {shlex.quote(path)}", workdir=PROJECT_DATA_MOUNT)
        if exit_code == 0:
            return dict(tool_state)
        return WorkerRuntime.resolve_tool(worker_id, tool, container=container, worker=worker, host_work_dir=host_work_dir, force=True)

    @staticmethod
    def resolve_tool(worker_id: int, tool: str, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None, force: bool = False) -> dict[str, Any]:
        worker_id = int(worker_id or 0)
        tool = str(tool or "").strip()
        if not tool:
            return {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso()}
        if container is None:
            container = WorkerRuntime.start_container(worker_id, worker=worker, host_work_dir=host_work_dir)
        if container is None:
            return {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso(), "error": ContainerManager.last_worker_start_error()}
        if not _has_container_identity(container):
            return {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso(), "source": "unidentified_container"}
        state = WorkerRuntime.load_state(worker_id, container=container, allow_stale=force is False)
        tool_state = ((state.get("tools") if isinstance(state, dict) else {}) or {}).get(tool) if isinstance(state, dict) else None
        if not force and isinstance(tool_state, dict) and tool_state.get("available") and tool_state.get("path"):
            path = str(tool_state.get("path") or "")
            exit_code, _ = ContainerManager.exec_command(container, f"test -x {shlex.quote(path)}", workdir=PROJECT_DATA_MOUNT)
            if exit_code == 0:
                return dict(tool_state)
        state = WorkerRuntime.inspect(worker_id, container=container, worker=worker, host_work_dir=host_work_dir, force=True, tools=[tool])
        return dict(((state.get("tools") or {}).get(tool) or {"available": False, "path": None, "version": None, "checked_at": _utc_now_iso()}))

    @staticmethod
    def env_prefix(worker_id: int, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None, force: bool = False) -> str:
        prepared = _MUTATION_ENV_PREFIX.get()
        if (not force and prepared is not None and prepared[0] == int(worker_id or 0)
                and container is not None and prepared[1] == _container_identity(container)):
            return prepared[2]
        if container is not None and not _has_container_identity(container):
            return ""
        with tool_profile.stage("environment_lookup"):
            state = None if force else WorkerRuntime.load_state(worker_id, container=container, allow_stale=True)
            tool_profile.cache_result(state is not None)
        if not state:
            with tool_profile.stage("environment_inspect"):
                state = WorkerRuntime.inspect(worker_id, container=container, worker=worker, host_work_dir=host_work_dir, force=force)
        tools = state.get("tools") if isinstance(state, dict) else {}
        dirs: list[str] = []
        if isinstance(tools, dict):
            # These are fallback locations, not an environment preference. A
            # Conda directory can also contain python/pip and must not shadow
            # the Specialist's existing PATH just to make Rscript discoverable.
            for name in ("micromamba", "mamba", "conda", "R", "Rscript", "python3", "python", "pip", "wget", "curl", "git"):
                info = tools.get(name) or {}
                if not isinstance(info, dict) or not info.get("available"):
                    continue
                path = str(info.get("path") or "").strip()
                if path and "/" in path:
                    dirs.append(os.path.dirname(path))
        dirs = _dedupe(dirs)
        if not dirs:
            return ""
        path_value = ":".join(shlex.quote(item) for item in dirs)
        return f'export PATH="${{PATH:+${{PATH}}:}}"{path_value};'

    @staticmethod
    def apply_env_prefix(worker_id: int, command: str, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None) -> str:
        prefix = WorkerRuntime.env_prefix(worker_id, container=container, worker=worker, host_work_dir=host_work_dir)
        command = str(command or "")
        if not prefix:
            return command
        return f"{prefix}\n{command}"

    @staticmethod
    def exec(worker_id: int, command: str, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None, workdir: str | None = None, refresh_after_success: bool = False) -> dict[str, Any]:
        worker_id = int(worker_id or 0)
        if container is None:
            container = WorkerRuntime.start_container(worker_id, worker=worker, host_work_dir=host_work_dir)
        if container is None:
            return {"success": False, "exit_code": 1, "output": ContainerManager.last_worker_start_error(), "command": command, "resolved_command": command, "workdir": workdir or PROJECT_DATA_MOUNT}
        resolved_command = WorkerRuntime.apply_env_prefix(worker_id, command, container=container, worker=worker, host_work_dir=host_work_dir)
        with tool_profile.stage("docker_exec_and_read"):
            exit_code, output = ContainerManager.exec_command(container, resolved_command, workdir=workdir or PROJECT_DATA_MOUNT)
        if exit_code == 0 and refresh_after_success:
            WorkerRuntime.inspect(worker_id, container=container, worker=worker, host_work_dir=host_work_dir, force=True)
        return {"success": exit_code == 0, "exit_code": exit_code, "output": output, "command": command, "resolved_command": resolved_command, "workdir": workdir or PROJECT_DATA_MOUNT, "runtime_state_snapshot": WorkerRuntime.load_state(worker_id, container=container, allow_stale=True) or {}}

    @staticmethod
    def stream_command(container: Any, command: str, worker_id: int, *, workdir: str | None = None, worker: Any | None = None, host_work_dir: str | None = None):
        resolved_command = WorkerRuntime.apply_env_prefix(worker_id, command, container=container, worker=worker, host_work_dir=host_work_dir)
        with tool_profile.stage("docker_stream_start"):
            return ContainerManager.exec_run_streaming(container, resolved_command, workdir=workdir or PROJECT_DATA_MOUNT)

    @staticmethod
    def new_process_id(worker_id: int) -> str:
        return f"{int(worker_id or 0)}_{int(time.time())}_{uuid.uuid4().hex[:12]}"

    @staticmethod
    def put_process(job_id: str, record: dict[str, Any]) -> dict[str, Any]:
        with _RUNTIME_STATE_LOCK:
            _PROCESS_JOBS[str(job_id)] = dict(record)
            return _PROCESS_JOBS[str(job_id)]

    @staticmethod
    def get_process(job_id: str) -> dict[str, Any] | None:
        with _RUNTIME_STATE_LOCK:
            job = _PROCESS_JOBS.get(str(job_id))
            return job if job is None else dict(job)

    @staticmethod
    def update_process(job_id: str, **updates: Any) -> dict[str, Any]:
        with _RUNTIME_STATE_LOCK:
            current = dict(_PROCESS_JOBS.get(str(job_id)) or {})
            current.update(updates)
            _PROCESS_JOBS[str(job_id)] = current
            return current

    @staticmethod
    def processes_for_worker(worker_id: int, *, status: str | None = None) -> list[str]:
        worker_id = int(worker_id or 0)
        with _RUNTIME_STATE_LOCK:
            out = []
            for job_id, job in _PROCESS_JOBS.items():
                if int(job.get("worker_id") or 0) != worker_id:
                    continue
                if status and str(job.get("status") or "") != status:
                    continue
                out.append(job_id)
            return out

    @staticmethod
    def refresh_after_mutation(worker_id: int, *, container: Any | None = None, worker: Any | None = None, host_work_dir: str | None = None) -> dict[str, Any]:
        return WorkerRuntime.inspect(worker_id, container=container, worker=worker, host_work_dir=host_work_dir, force=True)
