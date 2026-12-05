from __future__ import annotations

import json
import os
import shlex
import time
import uuid
from pathlib import Path
from typing import Any

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.biolab.worker.worker_execution_session_service import (
    get_execution_session_kernel_state,
    update_execution_session_kernel_state,
)
from backend.services.biolab.workspace.workspace_paths import execution_session_dir_path
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.network_proxy_service import get_worker_proxy_environment

logger = get_logger(__name__)


def log_info(*parts) -> None:
    logger.info(to_log_message(*parts))


def log_warning(*parts) -> None:
    logger.warning(to_log_message(*parts))


def _preferred_python_execution_backend() -> str:
    value = str(os.getenv("WORKER_EXECUTION_KERNEL_BACKEND", "jupyter_bridge")).strip().lower()
    if value in {"jupyter", "jupyter_bridge", "jupyter_ipykernel_bridge"}:
        return "jupyter_ipykernel_bridge"
    if value in {"persistent", "persistent_python_process", "legacy"}:
        return "persistent_python_process"
    return "jupyter_ipykernel_bridge"


def _runtime_dir(project_path: str, session_id: str) -> str:
    base = execution_session_dir_path(project_path, session_id)
    path = os.path.join(base, "runtime")
    os.makedirs(path, exist_ok=True)
    return path


def _requests_dir(project_path: str, session_id: str) -> str:
    path = os.path.join(_runtime_dir(project_path, session_id), "requests")
    os.makedirs(path, exist_ok=True)
    return path


def _responses_dir(project_path: str, session_id: str) -> str:
    path = os.path.join(_runtime_dir(project_path, session_id), "responses")
    os.makedirs(path, exist_ok=True)
    return path


def _server_script_path(project_path: str, session_id: str) -> str:
    return os.path.join(_runtime_dir(project_path, session_id), "persistent_python_session.py")


def _server_log_path(project_path: str, session_id: str) -> str:
    return os.path.join(_runtime_dir(project_path, session_id), "persistent_python_session.log")


def _heartbeat_path(project_path: str, session_id: str) -> str:
    return os.path.join(_runtime_dir(project_path, session_id), "heartbeat.json")


def _wait_for_kernel_ready(project_path: str, session_id: str, *, timeout: int = 15) -> None:
    """Block until the persistent kernel writes a heartbeat with status 'ready'."""
    hb_path = _heartbeat_path(project_path, session_id)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(hb_path):
            try:
                with open(hb_path, "r", encoding="utf-8") as fh:
                    hb = json.load(fh)
                if str(hb.get("status") or "").strip().lower() == "ready":
                    return
            except Exception:
                pass
        time.sleep(0.25)
    # Timed out — proceed anyway; the request polling loop will catch server issues.


def _clear_runtime_queue_files(project_path: str, session_id: str) -> None:
    for directory in (_requests_dir(project_path, session_id), _responses_dir(project_path, session_id)):
        try:
            for child in Path(directory).glob("*.json"):
                try:
                    child.unlink()
                except Exception:
                    continue
        except Exception:
            continue


def _write_text_atomic(path: str, content: str) -> None:
    os.makedirs(str(Path(path).parent), exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(content)
    last_error: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError as exc:
            # Windows/DrvFS can briefly deny replacement while another process
            # is reading the heartbeat.  A transient reader must not kill the
            # persistent kernel bridge.
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    try:
        with open(tmp_path, "rb") as src:
            payload = src.read()
        with open(path, "wb") as dst:
            dst.write(payload)
    except OSError:
        if last_error is not None:
            raise last_error
        raise
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _write_json_atomic(path: str, payload: Any) -> None:
    _write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _read_json(path: str, fallback: Any) -> Any:
    if not path or not os.path.exists(path):
        return fallback
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return fallback


def _project_rel_path(project_path: str, target_path: str) -> str:
    rel = os.path.relpath(target_path, project_path)
    return rel.replace("\\", "/")


def _shell_env_assignments() -> str:
    keys = (
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_TRUSTED_HOST",
    )
    parts: list[str] = []
    for key, value in get_worker_proxy_environment(include_disabled=True).items():
        parts.append(f"{key}={shlex.quote(value)}")
    for key in keys:
        value = str(os.getenv(key) or "").strip()
        if value:
            parts.append(f"{key}={shlex.quote(value)}")
    return " ".join(parts)


def _worker_tool_path_resolver(tool: str, candidates: list[str]) -> str:
    """Build a shell snippet that resolves a tool from PATH or common conda paths."""
    var_name = "".join(ch if ch.isalnum() else "_" for ch in tool.upper())
    quoted_candidates = " ".join(shlex.quote(path) for path in candidates)
    return (
        f"{var_name}=$(command -v {shlex.quote(tool)} 2>/dev/null || "
        f"for p in {quoted_candidates}; do [ -x \"$p\" ] && {{ echo \"$p\"; break; }}; done); "
        f"if [ -z \"${var_name}\" ]; then echo '{tool} not found' >&2; exit 127; fi"
    )


def _rscript_resolver_shell() -> str:
    return _worker_tool_path_resolver(
        "Rscript",
        [
            "/usr/bin/Rscript",
            "/usr/local/bin/Rscript",
            "/workspace/runtime/conda/bin/Rscript",
            "/opt/conda/bin/Rscript",
            "/workspace/miniforge3/bin/Rscript",
            "/workspace/miniconda3/bin/Rscript",
        ],
    )


def _ensure_jupyter_runtime_dependencies(container) -> None:
    check_cmd = (
        "python3 - <<'PY'\n"
        "import importlib.util, sys\n"
        "mods = ('ipykernel', 'jupyter_client', 'matplotlib_inline')\n"
        "missing = [m for m in mods if importlib.util.find_spec(m) is None]\n"
        "print(' '.join(missing))\n"
        "raise SystemExit(1 if missing else 0)\n"
        "PY"
    )
    exit_code, output = ContainerManager.exec_command(container, check_cmd)
    if exit_code == 0:
        return

    missing = str(output or "").strip() or "ipykernel jupyter_client matplotlib_inline"
    log_info("[ExecutionSession] Installing Jupyter runtime dependencies into worker container:", missing)
    env_prefix = _shell_env_assignments()
    install_cmd = "timeout 240s python3 -m pip install --no-cache-dir ipykernel jupyter_client matplotlib-inline pyzmq traitlets"
    if env_prefix:
        install_cmd = f"{env_prefix} {install_cmd}"
    install_exit, install_output = ContainerManager.exec_command(container, install_cmd)
    if install_exit != 0:
        raise RuntimeError(
            "Failed to install Jupyter kernel dependencies in the worker container: "
            f"{str(install_output or '').strip()}"
        )

    verify_exit, verify_output = ContainerManager.exec_command(container, check_cmd)
    if verify_exit != 0:
        raise RuntimeError(
            "Jupyter kernel dependencies are still unavailable after installation: "
            f"{str(verify_output or '').strip()}"
        )




def get_worker_kernel_capabilities(container) -> dict[str, Any]:
    """Return persistent-kernel capabilities available inside a worker container."""
    caps: dict[str, Any] = {
        "python": {"available": False, "kernel_name": "python3", "backend": "jupyter_ipykernel_bridge", "details": ""},
        "r": {"available": False, "kernel_name": "ir", "backend": "jupyter_irkernel_bridge", "details": ""},
        "fallback": {"rscript_snapshot": False},
    }
    py_check = (
        "python3 - <<'PY'\n"
        "import importlib.util\n"
        "mods=('ipykernel','jupyter_client','matplotlib_inline')\n"
        "missing=[m for m in mods if importlib.util.find_spec(m) is None]\n"
        "print('missing=' + ','.join(missing))\n"
        "raise SystemExit(1 if missing else 0)\n"
        "PY"
    )
    py_exit, py_output = ContainerManager.exec_command(container, py_check)
    caps["python"]["available"] = py_exit == 0
    caps["python"]["details"] = str(py_output or "").strip()

    rscript_resolver = _rscript_resolver_shell()
    rscript_exit, rscript_output = ContainerManager.exec_command(
        container, f"{rscript_resolver}; \"$RSCRIPT\" --version 2>&1 | head -1"
    )
    caps["fallback"]["rscript_snapshot"] = rscript_exit == 0

    r_check = (
        f"{rscript_resolver}; "
        "\"$RSCRIPT\" -e \"ok <- requireNamespace('IRkernel', quietly=TRUE) && "
        "requireNamespace('jsonlite', quietly=TRUE); "
        "if (!ok) quit(status=1); cat('IRkernel/jsonlite ok\\n')\""
    )
    r_exit, r_output = ContainerManager.exec_command(container, r_check)
    if r_exit != 0:
        caps["r"]["details"] = str(r_output or rscript_output or "IRkernel/jsonlite unavailable").strip()
        return caps

    # Ensure an IRkernel kernelspec exists when the package is present. This is
    # a lightweight registration step, not package installation.
    spec_check = (
        "python3 - <<'PY'\n"
        "from jupyter_client.kernelspec import KernelSpecManager\n"
        "specs=KernelSpecManager().find_kernel_specs()\n"
        "print('kernels=' + ','.join(sorted(specs)))\n"
        "raise SystemExit(0 if 'ir' in specs else 1)\n"
        "PY"
    )
    spec_exit, spec_output = ContainerManager.exec_command(container, spec_check)
    if spec_exit != 0:
        ContainerManager.exec_command(
            container,
            f"{rscript_resolver}; "
            "\"$RSCRIPT\" -e \"tryCatch(IRkernel::installspec(user=FALSE), error=function(e) IRkernel::installspec(user=TRUE))\"",
        )
        spec_exit, spec_output = ContainerManager.exec_command(container, spec_check)

    caps["r"]["available"] = spec_exit == 0
    caps["r"]["details"] = (str(r_output or "").strip() + " " + str(spec_output or "").strip()).strip()
    return caps


def _ensure_r_jupyter_runtime_dependencies(container) -> None:
    _ensure_jupyter_runtime_dependencies(container)
    caps = get_worker_kernel_capabilities(container)
    if not bool(((caps.get("r") or {}).get("available"))):
        details = str(((caps.get("r") or {}).get("details")) or "IRkernel is not available").strip()
        raise RuntimeError(f"R IRkernel is unavailable in the worker container: {details}")

def _build_legacy_server_script() -> str:
    return r'''
import contextlib
import io
import json
import os
import platform
import sys
import time
import traceback
import types
import uuid
from pathlib import Path


def _write_json_atomic(path, payload):
    path = str(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    last_error = None
    for attempt in range(5):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    try:
        with open(tmp_path, "rb") as src:
            raw = src.read()
        with open(path, "wb") as dst:
            dst.write(raw)
    except OSError:
        if last_error is not None:
            raise last_error
        raise
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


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
    return names[:120]


def _describe_object(value):
    out = {
        "type": type(value).__name__,
    }
    with contextlib.suppress(Exception):
        shape = getattr(value, "shape", None)
        if shape is not None:
            if isinstance(shape, tuple):
                out["shape"] = [int(x) if isinstance(x, int) else x for x in shape]
            else:
                out["shape"] = shape
    with contextlib.suppress(Exception):
        if hasattr(value, "__len__"):
            out["size"] = int(len(value))
    with contextlib.suppress(Exception):
        if out["type"] == "AnnData":
            out["summary"] = f"AnnData {getattr(value, 'shape', '')}"
            obs_columns = [str(item) for item in list(getattr(value, "obs", {}).columns[:6])]
            var_columns = [str(item) for item in list(getattr(value, "var", {}).columns[:6])]
            preview_lines = [f"shape={getattr(value, 'shape', '')}"]
            if obs_columns:
                preview_lines.append(f"obs: {', '.join(obs_columns)}")
            if var_columns:
                preview_lines.append(f"var: {', '.join(var_columns)}")
            out["preview_lines"] = preview_lines[:6]
        elif out["type"] == "DataFrame":
            out["summary"] = f"DataFrame {getattr(value, 'shape', '')}"
            with contextlib.suppress(Exception):
                preview_df = value.head(5)
                out["preview_lines"] = str(preview_df).splitlines()[:8]
        elif out["type"] == "Series":
            out["summary"] = f"Series len={len(value)}"
            with contextlib.suppress(Exception):
                preview_series = value.head(8)
                out["preview_lines"] = str(preview_series).splitlines()[:8]
        elif "shape" in out:
            out["summary"] = f"{out['type']} shape={out['shape']}"
        elif "size" in out:
            out["summary"] = f"{out['type']} size={out['size']}"
        else:
            preview = repr(value)
            out["summary"] = preview[:180]
            out["preview_lines"] = [preview[:240]]
    with contextlib.suppress(Exception):
        if "preview_lines" not in out and isinstance(value, dict):
            preview_items = list(value.items())[:6]
            out["preview_lines"] = [f"{k}: {repr(v)[:120]}" for k, v in preview_items]
    with contextlib.suppress(Exception):
        if "preview_lines" not in out and isinstance(value, (list, tuple)):
            preview_items = list(value)[:8]
            out["preview_lines"] = [repr(item)[:120] for item in preview_items]
    return out


def _snapshot_object_descriptors(ns):
    rows = []
    for key, value in ns.items():
        if str(key).startswith("__"):
            continue
        if isinstance(value, types.ModuleType):
            continue
        if isinstance(value, type):
            continue
        if callable(value):
            continue
        descriptor = {"name": str(key)}
        descriptor.update(_describe_object(value))
        rows.append(descriptor)
    rows.sort(key=lambda item: str(item.get("name") or ""))
    return rows[:80]


def _write_heartbeat(path, ns, *, status="idle", last_request_id="", last_error=""):
    payload = {
        "updated_at": int(time.time() * 1000),
        "pid": os.getpid(),
        "status": status,
        "cwd": os.getcwd(),
        "python_version": platform.python_version(),
        "loaded_objects": _snapshot_loaded_objects(ns),
        "objects": _snapshot_object_descriptors(ns),
        "object_count": len(_snapshot_loaded_objects(ns)),
        "last_request_id": str(last_request_id or ""),
        "last_error": str(last_error or ""),
    }
    try:
        _write_json_atomic(path, payload)
    except OSError:
        # Heartbeats are advisory.  The request/response channel remains the
        # source of truth, so a transient host-filesystem lock must not stop the
        # execution server.
        pass


def _patch_matplotlib(runtime_dir, figure_counter, saved_figures):
    """Patch matplotlib.pyplot.show to auto-save figures instead of displaying."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as _plt
        figures_dir = runtime_dir / "figures"
        figures_dir.mkdir(exist_ok=True)

        def _biolab_show(*args, **kwargs):
            fignums = _plt.get_fignums()
            if not fignums:
                return
            for num in fignums:
                fig = _plt.figure(num)
                figure_counter[0] += 1
                fname = f"figure_{figure_counter[0]:03d}.png"
                fpath = figures_dir / fname
                try:
                    fig.savefig(str(fpath), bbox_inches="tight", dpi=150)
                    saved_figures.append(str(fpath))
                    print(f"[BioLab Figure Saved: {fpath.name}]")
                except Exception as save_err:
                    print(f"[BioLab Figure Save Failed: {save_err}]")
            _plt.close("all")

        _plt.show = _biolab_show
    except Exception:
        pass  # matplotlib not installed — no-op


def main():
    if len(sys.argv) < 2:
        print("Usage: persistent_python_session.py <runtime_dir>", file=sys.stderr)
        return 2
    runtime_dir = Path(sys.argv[1]).resolve()
    requests_dir = runtime_dir / "requests"
    responses_dir = runtime_dir / "responses"
    heartbeat_path = runtime_dir / "heartbeat.json"
    requests_dir.mkdir(parents=True, exist_ok=True)
    responses_dir.mkdir(parents=True, exist_ok=True)

    figure_counter = [0]   # mutable int for closure
    saved_figures: list = []  # cleared per request

    globals_ns = {"__name__": "__main__", "__file__": "<biolab_execution_session>"}
    os.chdir("/workspace/project_data")
    _patch_matplotlib(runtime_dir, figure_counter, saved_figures)
    _write_heartbeat(heartbeat_path, globals_ns, status="ready")

    while True:
        request_files = sorted(requests_dir.glob("*.json"))
        if not request_files:
            _write_heartbeat(heartbeat_path, globals_ns, status="idle")
            time.sleep(0.15)
            continue
        for req_path in request_files:
            try:
                payload = json.loads(req_path.read_text(encoding="utf-8"))
            except Exception:
                payload = {}
            request_id = str(payload.get("request_id") or req_path.stem).strip() or req_path.stem
            response_path = responses_dir / f"{request_id}.json"
            code = str(payload.get("code") or "")
            runtime_prelude = str(payload.get("runtime_prelude") or "")
            title = str(payload.get("title") or "Step").strip() or "Step"
            goal = str(payload.get("goal") or "").strip()
            index = int(payload.get("index") or 0)
            op = str(payload.get("op") or "exec").strip().lower() or "exec"
            saved_figures.clear()  # reset figure list for this request
            response = {
                "request_id": request_id,
                "status": "running",
                "title": title,
                "goal": goal,
                "index": index,
                "op": op,
                "events": [
                    {
                        "type": "step_started",
                        "index": index,
                        "title": title,
                        "goal": goal,
                        "timestamp": int(time.time() * 1000),
                        "loaded_objects": _snapshot_loaded_objects(globals_ns),
                    }
                ],
                "stdout": "",
                "stderr": "",
                "error": "",
                "traceback": "",
                "loaded_objects": [],
                "objects": [],
                "display_outputs": [],
            }
            _write_json_atomic(response_path, response)
            _write_heartbeat(heartbeat_path, globals_ns, status="running", last_request_id=request_id)
            stdout_io = io.StringIO()
            stderr_io = io.StringIO()
            try:
                if op == "inspect":
                    response["status"] = "success"
                    response["stdout"] = ""
                    response["stderr"] = ""
                else:
                    with contextlib.redirect_stdout(stdout_io), contextlib.redirect_stderr(stderr_io):
                        if runtime_prelude.strip():
                            compiled_prelude = compile(
                                runtime_prelude,
                                f"<biolab_runtime_bindings_{index or request_id}>",
                                "exec",
                            )
                            exec(compiled_prelude, globals_ns, globals_ns)
                        compiled = compile(code, f"<biolab_step_{index or request_id}>", "exec")
                        exec(compiled, globals_ns, globals_ns)
                    response["status"] = "success"
                    response["stdout"] = stdout_io.getvalue()
                    response["stderr"] = stderr_io.getvalue()
                response["display_outputs"] = list(saved_figures)
                response["loaded_objects"] = _snapshot_loaded_objects(globals_ns)
                response["objects"] = _snapshot_object_descriptors(globals_ns)
                response["cwd"] = os.getcwd()
                response["python_version"] = platform.python_version()
                response["events"].append(
                    {
                        "type": ("runtime_inspected" if op == "inspect" else "step_completed"),
                        "index": index,
                        "title": title,
                        "goal": goal,
                        "timestamp": int(time.time() * 1000),
                        "loaded_objects": response["loaded_objects"],
                    }
                )
            except Exception as exc:
                response["status"] = "error"
                response["stdout"] = stdout_io.getvalue()
                response["stderr"] = stderr_io.getvalue()
                response["error"] = str(exc)
                response["traceback"] = traceback.format_exc()
                response["display_outputs"] = list(saved_figures)
                response["loaded_objects"] = _snapshot_loaded_objects(globals_ns)
                response["objects"] = _snapshot_object_descriptors(globals_ns)
                response["cwd"] = os.getcwd()
                response["python_version"] = platform.python_version()
                response["events"].append(
                    {
                        "type": "step_failed",
                        "index": index,
                        "title": title,
                        "goal": goal,
                        "timestamp": int(time.time() * 1000),
                        "error": str(exc),
                        "traceback": response["traceback"],
                        "loaded_objects": response["loaded_objects"],
                    }
                )
            finally:
                _write_json_atomic(response_path, response)
                _write_heartbeat(
                    heartbeat_path,
                    globals_ns,
                    status=("error" if response.get("status") == "error" else "idle"),
                    last_request_id=request_id,
                    last_error=str(response.get("error") or ""),
                )
                try:
                    req_path.unlink()
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
'''.strip() + "\n"


def _build_jupyter_bridge_server_script() -> str:
    return r'''
import atexit
import base64
import json
import os
import platform
import sys
import time
import traceback
import uuid
from pathlib import Path
from queue import Empty

from jupyter_client.manager import start_new_kernel


def _write_json_atomic(path, payload):
    path = str(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    last_error = None
    for attempt in range(5):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    try:
        with open(tmp_path, "rb") as src:
            raw = src.read()
        with open(path, "wb") as dst:
            dst.write(raw)
    except OSError:
        if last_error is not None:
            raise last_error
        raise
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _save_display_output(runtime_dir, display_counter, msg_type, data):
    if not isinstance(data, dict):
        return None
    figures_dir = runtime_dir / "figures"
    figures_dir.mkdir(exist_ok=True)
    if data.get("image/png"):
        display_counter[0] += 1
        fname = f"figure_{display_counter[0]:03d}.png"
        fpath = figures_dir / fname
        raw = base64.b64decode(data.get("image/png"))
        with open(fpath, "wb") as fh:
            fh.write(raw)
        return {"path": str(fpath), "mime": "image/png", "msg_type": msg_type}
    if data.get("text/html"):
        display_counter[0] += 1
        fname = f"display_{display_counter[0]:03d}.html"
        fpath = figures_dir / fname
        with open(fpath, "w", encoding="utf-8") as fh:
            fh.write(str(data.get("text/html") or ""))
        return {"path": str(fpath), "mime": "text/html", "msg_type": msg_type}
    return None


def _execute_cell(kc, code, *, runtime_dir, display_counter, timeout=1800):
    msg_id = kc.execute(code, store_history=True, allow_stdin=False, stop_on_error=True)
    deadline = time.time() + max(5, int(timeout or 1800))
    stdout_chunks = []
    stderr_chunks = []
    display_outputs = []
    error_text = ""
    traceback_text = ""
    execution_count = None
    text_results = []
    status = "success"

    while time.time() < deadline:
        try:
            msg = kc.get_iopub_msg(timeout=1)
        except Empty:
            continue
        parent = (((msg or {}).get("parent_header") or {}).get("msg_id") or "").strip()
        if parent != msg_id:
            continue
        msg_type = str(((msg or {}).get("header") or {}).get("msg_type") or "").strip()
        content = (msg or {}).get("content") or {}

        if msg_type == "stream":
            name = str(content.get("name") or "stdout").strip().lower()
            text = str(content.get("text") or "")
            if name == "stderr":
                stderr_chunks.append(text)
            else:
                stdout_chunks.append(text)
        elif msg_type == "error":
            status = "error"
            error_text = str(content.get("evalue") or "")
            tb = content.get("traceback")
            traceback_text = "\n".join(str(item) for item in tb) if isinstance(tb, list) else str(tb or error_text)
        elif msg_type in {"execute_result", "display_data"}:
            data = content.get("data") if isinstance(content.get("data"), dict) else {}
            if content.get("execution_count") is not None:
                execution_count = content.get("execution_count")
            saved = _save_display_output(runtime_dir, display_counter, msg_type, data)
            if saved:
                display_outputs.append(saved)
            text_plain = str(data.get("text/plain") or "").strip()
            if text_plain:
                text_results.append(text_plain)
        elif msg_type == "status" and str(content.get("execution_state") or "").strip().lower() == "idle":
            break

    if text_results:
        stdout_chunks.append("\n".join(text_results))

    return {
        "status": status,
        "stdout": "".join(stdout_chunks),
        "stderr": "".join(stderr_chunks),
        "error": error_text,
        "traceback": traceback_text,
        "execution_count": execution_count,
        "display_outputs": display_outputs,
    }


def _bootstrap_kernel(kc, runtime_dir, display_counter):
    language = str(globals().get("BIOLAB_LANGUAGE") or "python").strip().lower()
    figures_dir = runtime_dir / "figures"
    if language == "r":
        bootstrap_code = """
options(warn = 1)
setwd('/workspace/project_data')
project_root <- '/workspace/project_data'
task_id <- %s
out_dir <- %s
log_dir <- %s
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
dir.create(log_dir, recursive = TRUE, showWarnings = FALSE)
""" % (
            json.dumps(str(globals().get("BIOLAB_TASK_ID") or "task")),
            json.dumps(str(globals().get("BIOLAB_OUTPUT_DIR") or "/workspace/project_data/outputs")),
            json.dumps(str(globals().get("BIOLAB_LOG_DIR") or "/workspace/project_data/logs")),
        )
        _execute_cell(kc, bootstrap_code, runtime_dir=runtime_dir, display_counter=display_counter, timeout=60)
        return

    figures_dir_literal = json.dumps(str(figures_dir).replace("\\", "/"))
    bootstrap_code = f"""
import os
os.chdir('/workspace/project_data')
try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    _BIOLAB_FIGURES_DIR = {figures_dir_literal}
    if '_BIOLAB_FIGURE_COUNTER' not in globals():
        _BIOLAB_FIGURE_COUNTER = 0
    def _biolab_show(*args, **kwargs):
        global _BIOLAB_FIGURE_COUNTER
        nums = plt.get_fignums()
        if not nums:
            return
        os.makedirs(_BIOLAB_FIGURES_DIR, exist_ok=True)
        for num in nums:
            fig = plt.figure(num)
            _BIOLAB_FIGURE_COUNTER += 1
            fname = f"figure_{{_BIOLAB_FIGURE_COUNTER:03d}}.png"
            fpath = os.path.join(_BIOLAB_FIGURES_DIR, fname)
            fig.savefig(fpath, bbox_inches='tight', dpi=150)
            print(f"[BioLab Figure Saved: {{fname}}]")
        plt.close('all')
    plt.show = _biolab_show
except Exception:
    pass
"""
    _execute_cell(kc, bootstrap_code, runtime_dir=runtime_dir, display_counter=display_counter, timeout=60)



def _probe_r_kernel_state(kc, *, runtime_dir, display_counter):
    marker = "__BIOLAB_RUNTIME_SNAPSHOT__"
    probe_code = f"""
.biolab_marker <- '{marker}'
tryCatch({{
  objs <- ls(envir=.GlobalEnv, all.names=FALSE)
  objs <- objs[!startsWith(objs, '.biolab')]
  describe_obj <- function(n) {{
    v <- get(n, envir=.GlobalEnv)
    cls <- paste(class(v), collapse='/')
    summary <- cls
    preview <- character()
    if (is.data.frame(v)) {{
      summary <- paste0(cls, ' ', paste(dim(v), collapse='x'))
      preview <- capture.output(utils::head(v, 5))[1:8]
    }} else if (is.matrix(v) || is.array(v)) {{
      summary <- paste0(cls, ' ', paste(dim(v), collapse='x'))
      preview <- capture.output(utils::str(v, max.level=1))[1:6]
    }} else if (is.list(v)) {{
      summary <- paste0(cls, ' len=', length(v))
      preview <- paste(names(v)[seq_len(min(length(v), 8))], collapse=', ')
    }} else {{
      preview <- capture.output(print(utils::head(v, 8)))[1:8]
      summary <- paste0(cls, ' len=', tryCatch(length(v), error=function(e) NA))
    }}
    list(name=n, type=cls, summary=summary, preview_lines=as.character(preview[!is.na(preview)]))
  }}
  payload <- list(
    cwd=getwd(),
    python_version=R.version.string,
    loaded_objects=as.list(utils::head(sort(objs), 120)),
    objects=lapply(utils::head(sort(objs), 80), describe_obj)
  )
  cat(.biolab_marker, jsonlite::toJSON(payload, auto_unbox=TRUE, null='null'), '\\n', sep='')
}}, error=function(e) {{
  payload <- list(cwd=getwd(), python_version=R.version.string, loaded_objects=list(), objects=list(), probe_error=conditionMessage(e))
  cat(.biolab_marker, jsonlite::toJSON(payload, auto_unbox=TRUE, null='null'), '\\n', sep='')
}})
rm(.biolab_marker)
"""
    response = _execute_cell(kc, probe_code, runtime_dir=runtime_dir, display_counter=display_counter, timeout=30)
    stdout = str(response.get("stdout") or "")
    payload = {}
    for line in stdout.splitlines():
        if marker in line:
            try:
                payload = __import__("json").loads(line.split(marker, 1)[1].strip())
            except Exception:
                payload = {}
            break
    response["stdout"] = "\n".join(line for line in stdout.splitlines() if marker not in line).strip()
    response["loaded_objects"] = payload.get("loaded_objects") if isinstance(payload.get("loaded_objects"), list) else []
    response["objects"] = payload.get("objects") if isinstance(payload.get("objects"), list) else []
    response["cwd"] = str(payload.get("cwd") or "") if isinstance(payload, dict) else ""
    response["python_version"] = str(payload.get("python_version") or "") if isinstance(payload, dict) else ""
    return response

def _probe_kernel_state(kc, *, runtime_dir, display_counter):
    if str(globals().get("BIOLAB_LANGUAGE") or "python").strip().lower() == "r":
        return _probe_r_kernel_state(kc, runtime_dir=runtime_dir, display_counter=display_counter)
    marker = "__BIOLAB_RUNTIME_SNAPSHOT__"
    probe_code = f"""
import json as __biolab_json
import os as __biolab_os
import platform as __biolab_platform
import types as __biolab_types
def __biolab_describe__(value):
    out = {{'type': type(value).__name__}}
    try:
        shape = getattr(value, 'shape', None)
        if shape is not None:
            out['shape'] = list(shape) if isinstance(shape, tuple) else shape
    except Exception:
        pass
    try:
        if hasattr(value, '__len__'):
            out['size'] = len(value)
    except Exception:
        pass
    try:
        if out['type'] == 'AnnData':
            out['summary'] = f"AnnData {{getattr(value, 'shape', '')}}"
            obs_cols = [str(item) for item in list(getattr(value, 'obs', {{}}).columns[:6])]
            var_cols = [str(item) for item in list(getattr(value, 'var', {{}}).columns[:6])]
            lines = [f"shape={{getattr(value, 'shape', '')}}"]
            if obs_cols:
                lines.append('obs: ' + ', '.join(obs_cols))
            if var_cols:
                lines.append('var: ' + ', '.join(var_cols))
            out['preview_lines'] = lines[:6]
        elif out['type'] == 'DataFrame':
            out['summary'] = f"DataFrame {{getattr(value, 'shape', '')}}"
            out['preview_lines'] = str(value.head(5)).splitlines()[:8]
        elif out['type'] == 'Series':
            out['summary'] = f"Series len={{len(value)}}"
            out['preview_lines'] = str(value.head(8)).splitlines()[:8]
        elif 'shape' in out:
            out['summary'] = f"{{out['type']}} shape={{out['shape']}}"
        elif 'size' in out:
            out['summary'] = f"{{out['type']}} size={{out['size']}}"
        else:
            preview = repr(value)
            out['summary'] = preview[:180]
            out['preview_lines'] = [preview[:240]]
    except Exception:
        pass
    try:
        if 'preview_lines' not in out and isinstance(value, dict):
            out['preview_lines'] = [f\"{{k}}: {{repr(v)[:120]}}\" for k, v in list(value.items())[:6]]
    except Exception:
        pass
    try:
        if 'preview_lines' not in out and isinstance(value, (list, tuple)):
            out['preview_lines'] = [repr(item)[:120] for item in list(value)[:8]]
    except Exception:
        pass
    return out
__biolab_names__ = []
__biolab_objects__ = []
for __biolab_key, __biolab_value in list(globals().items()):
    if str(__biolab_key).startswith('__'):
        continue
    if isinstance(__biolab_value, __biolab_types.ModuleType):
        continue
    if isinstance(__biolab_value, type):
        continue
    if callable(__biolab_value):
        continue
    __biolab_names__.append(str(__biolab_key))
    __biolab_desc__ = {{'name': str(__biolab_key)}}
    __biolab_desc__.update(__biolab_describe__(__biolab_value))
    __biolab_objects__.append(__biolab_desc__)
__biolab_names__.sort()
__biolab_objects__.sort(key=lambda row: str(row.get('name') or ''))
print('{marker}' + __biolab_json.dumps({{
    'cwd': __biolab_os.getcwd(),
    'python_version': __biolab_platform.python_version(),
    'loaded_objects': __biolab_names__[:120],
    'objects': __biolab_objects__[:80],
}}, ensure_ascii=False))
for __biolab_name in [
    '__biolab_json','__biolab_os','__biolab_platform','__biolab_types',
    '__biolab_describe__','__biolab_names__','__biolab_objects__',
    '__biolab_key','__biolab_value','__biolab_desc__'
]:
    globals().pop(__biolab_name, None)
"""
    response = _execute_cell(kc, probe_code, runtime_dir=runtime_dir, display_counter=display_counter, timeout=30)
    stdout = str(response.get("stdout") or "")
    payload = {}
    for line in stdout.splitlines():
        if marker in line:
            try:
                payload = __import__("json").loads(line.split(marker, 1)[1].strip())
            except Exception:
                payload = {}
            break
    cleaned_stdout = "\n".join(line for line in stdout.splitlines() if marker not in line).strip()
    response["stdout"] = cleaned_stdout
    if isinstance(payload, dict):
        response["loaded_objects"] = payload.get("loaded_objects") if isinstance(payload.get("loaded_objects"), list) else []
        response["objects"] = payload.get("objects") if isinstance(payload.get("objects"), list) else []
        response["cwd"] = str(payload.get("cwd") or "")
        response["python_version"] = str(payload.get("python_version") or "")
    else:
        response["loaded_objects"] = []
        response["objects"] = []
    return response


def _write_heartbeat(path, *, status, loaded_objects, objects, cwd, python_version, last_request_id="", last_error="", backend=""):
    backend = backend or str(globals().get("BIOLAB_BACKEND") or "jupyter_ipykernel_bridge")
    payload = {
        "updated_at": int(time.time() * 1000),
        "pid": os.getpid(),
        "status": status,
        "backend": backend,
        "cwd": cwd,
        "python_version": python_version,
        "loaded_objects": loaded_objects[:120] if isinstance(loaded_objects, list) else [],
        "objects": objects[:80] if isinstance(objects, list) else [],
        "object_count": len(loaded_objects or []),
        "last_request_id": str(last_request_id or ""),
        "last_error": str(last_error or ""),
    }
    try:
        _write_json_atomic(path, payload)
    except OSError:
        # A locked heartbeat file must not terminate the Jupyter bridge.
        pass


def main():
    if len(sys.argv) < 2:
        print("Usage: jupyter_kernel_bridge.py <runtime_dir>", file=sys.stderr)
        return 2
    runtime_dir = Path(sys.argv[1]).resolve()
    requests_dir = runtime_dir / "requests"
    responses_dir = runtime_dir / "responses"
    heartbeat_path = runtime_dir / "heartbeat.json"
    requests_dir.mkdir(parents=True, exist_ok=True)
    responses_dir.mkdir(parents=True, exist_ok=True)

    display_counter = [0]
    last_loaded_objects = []
    last_objects = []
    last_cwd = "/workspace/project_data"
    last_python_version = platform.python_version()

    global BIOLAB_KERNEL_NAME, BIOLAB_LANGUAGE, BIOLAB_TASK_ID, BIOLAB_OUTPUT_DIR, BIOLAB_LOG_DIR, BIOLAB_BACKEND
    BIOLAB_KERNEL_NAME = str(sys.argv[2] if len(sys.argv) > 2 else "python3").strip() or "python3"
    BIOLAB_LANGUAGE = str(sys.argv[3] if len(sys.argv) > 3 else "python").strip().lower() or "python"
    BIOLAB_TASK_ID = str(sys.argv[4] if len(sys.argv) > 4 else "task").strip() or "task"
    BIOLAB_OUTPUT_DIR = str(sys.argv[5] if len(sys.argv) > 5 else "/workspace/project_data/outputs").strip() or "/workspace/project_data/outputs"
    BIOLAB_LOG_DIR = str(sys.argv[6] if len(sys.argv) > 6 else "/workspace/project_data/logs").strip() or "/workspace/project_data/logs"
    BIOLAB_BACKEND = "jupyter_irkernel_bridge" if BIOLAB_LANGUAGE == "r" else "jupyter_ipykernel_bridge"

    km, kc = start_new_kernel(kernel_name=BIOLAB_KERNEL_NAME, cwd="/workspace/project_data")
    kc.wait_for_ready(timeout=30)

    def _shutdown():
        try:
            kc.stop_channels()
        except Exception:
            pass
        try:
            km.shutdown_kernel(now=True)
        except Exception:
            pass

    atexit.register(_shutdown)
    _bootstrap_kernel(kc, runtime_dir, display_counter)
    probe = _probe_kernel_state(kc, runtime_dir=runtime_dir, display_counter=display_counter)
    last_loaded_objects = probe.get("loaded_objects") or []
    last_objects = probe.get("objects") or []
    last_cwd = str(probe.get("cwd") or "/workspace/project_data")
    last_python_version = str(probe.get("python_version") or platform.python_version())
    _write_heartbeat(
        heartbeat_path,
        status="ready",
        loaded_objects=last_loaded_objects,
        objects=last_objects,
        cwd=last_cwd,
        python_version=last_python_version,
    )

    while True:
        request_files = sorted(requests_dir.glob("*.json"))
        if not request_files:
            _write_heartbeat(
                heartbeat_path,
                status="idle",
                loaded_objects=last_loaded_objects,
                objects=last_objects,
                cwd=last_cwd,
                python_version=last_python_version,
            )
            time.sleep(0.15)
            continue

        for req_path in request_files:
            try:
                payload = json.loads(req_path.read_text(encoding="utf-8"))
            except Exception:
                payload = {}
            request_id = str(payload.get("request_id") or req_path.stem).strip() or req_path.stem
            response_path = responses_dir / f"{request_id}.json"
            title = str(payload.get("title") or "Step").strip() or "Step"
            goal = str(payload.get("goal") or "").strip()
            index = int(payload.get("index") or 0)
            op = str(payload.get("op") or "exec").strip().lower() or "exec"
            code = str(payload.get("code") or "")
            runtime_prelude = str(payload.get("runtime_prelude") or "")
            if BIOLAB_LANGUAGE == "r":
                BIOLAB_TASK_ID = str(payload.get("task_id") or BIOLAB_TASK_ID or "task").strip() or "task"
                BIOLAB_OUTPUT_DIR = str(payload.get("output_dir") or BIOLAB_OUTPUT_DIR or "/workspace/project_data/outputs").strip() or "/workspace/project_data/outputs"
                BIOLAB_LOG_DIR = str(payload.get("log_dir") or BIOLAB_LOG_DIR or "/workspace/project_data/logs").strip() or "/workspace/project_data/logs"
                _bootstrap_kernel(kc, runtime_dir, display_counter)
            response = {
                "request_id": request_id,
                "status": "running",
                "title": title,
                "goal": goal,
                "index": index,
                "op": op,
                "events": [
                    {
                        "type": "step_started",
                        "index": index,
                        "title": title,
                        "goal": goal,
                        "timestamp": int(time.time() * 1000),
                        "loaded_objects": last_loaded_objects,
                    }
                ],
                "stdout": "",
                "stderr": "",
                "error": "",
                "traceback": "",
                "loaded_objects": [],
                "objects": [],
                "display_outputs": [],
                "backend": BIOLAB_BACKEND,
            }
            _write_json_atomic(response_path, response)
            _write_heartbeat(
                heartbeat_path,
                status="running",
                loaded_objects=last_loaded_objects,
                objects=last_objects,
                cwd=last_cwd,
                python_version=last_python_version,
                last_request_id=request_id,
                backend="jupyter_ipykernel_bridge",
            )
            try:
                if op == "inspect":
                    exec_result = {
                        "status": "success",
                        "stdout": "",
                        "stderr": "",
                        "error": "",
                        "traceback": "",
                        "display_outputs": [],
                        "execution_count": None,
                    }
                else:
                    prelude_result = None
                    if runtime_prelude.strip():
                        prelude_result = _execute_cell(
                            kc,
                            runtime_prelude,
                            runtime_dir=runtime_dir,
                            display_counter=display_counter,
                        )
                    if isinstance(prelude_result, dict) and prelude_result.get("status") == "error":
                        exec_result = prelude_result
                    else:
                        exec_result = _execute_cell(
                            kc,
                            code,
                            runtime_dir=runtime_dir,
                            display_counter=display_counter,
                        )
                probe = _probe_kernel_state(kc, runtime_dir=runtime_dir, display_counter=display_counter)
                last_loaded_objects = probe.get("loaded_objects") or []
                last_objects = probe.get("objects") or []
                last_cwd = str(probe.get("cwd") or last_cwd or "/workspace/project_data")
                last_python_version = str(probe.get("python_version") or last_python_version or platform.python_version())
                response.update(exec_result)
                response["loaded_objects"] = last_loaded_objects
                response["objects"] = last_objects
                response["cwd"] = last_cwd
                response["python_version"] = last_python_version
                response["execution_count"] = exec_result.get("execution_count")
                response["backend"] = BIOLAB_BACKEND
                response["events"].append(
                    {
                        "type": ("runtime_inspected" if op == "inspect" else ("step_completed" if response.get("status") == "success" else "step_failed")),
                        "index": index,
                        "title": title,
                        "goal": goal,
                        "timestamp": int(time.time() * 1000),
                        "loaded_objects": last_loaded_objects,
                        "error": str(response.get("error") or ""),
                        "traceback": str(response.get("traceback") or ""),
                    }
                )
            except Exception as exc:
                response["status"] = "error"
                response["error"] = str(exc)
                response["traceback"] = traceback.format_exc()
                response["loaded_objects"] = last_loaded_objects
                response["objects"] = last_objects
                response["cwd"] = last_cwd
                response["python_version"] = last_python_version
                response["backend"] = BIOLAB_BACKEND
                response["events"].append(
                    {
                        "type": "step_failed",
                        "index": index,
                        "title": title,
                        "goal": goal,
                        "timestamp": int(time.time() * 1000),
                        "error": str(exc),
                        "traceback": response["traceback"],
                        "loaded_objects": last_loaded_objects,
                    }
                )
            finally:
                _write_json_atomic(response_path, response)
                _write_heartbeat(
                    heartbeat_path,
                    status=("error" if response.get("status") == "error" else "idle"),
                    loaded_objects=last_loaded_objects,
                    objects=last_objects,
                    cwd=last_cwd,
                    python_version=last_python_version,
                    last_request_id=request_id,
                    last_error=str(response.get("error") or ""),
                    backend="jupyter_ipykernel_bridge",
                )
                try:
                    req_path.unlink()
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
'''.strip() + "\n"


def _is_server_alive(container, pid: int) -> bool:
    if not container or pid <= 0:
        return False
    safe_pid = int(pid)
    command = (
        f"kill -0 {safe_pid} >/dev/null 2>&1 || exit 1; "
        f"test -r /proc/{safe_pid}/stat || exit 1; "
        f"read -r _ _ process_state _ < /proc/{safe_pid}/stat || exit 1; "
        'test "$process_state" != "Z"'
    )
    exit_code, _ = ContainerManager.exec_command(container, command)
    return exit_code == 0


def _kill_server(container, pid: int) -> bool:
    if not container or pid <= 0:
        return False
    # Persistent execution servers can own a Python bridge which in turn owns a
    # Jupyter kernel. Snapshot the whole descendant tree before sending TERM:
    # once the bridge exits, its R/Python kernel is re-parented and can no longer
    # be found with a direct-child lookup.
    safe_pid = int(pid)
    kill_cmd = (
        "_collect_descendants() { "
        'for child in $(cat "/proc/$1/task/$1/children" 2>/dev/null); do '
        '_collect_descendants "$child"; echo "$child"; '
        "done; "
        "}; "
        f"_DESCENDANTS=$(_collect_descendants {safe_pid}); "
        'for child in $_DESCENDANTS; do kill -TERM "$child" >/dev/null 2>&1 || true; done; '
        f"kill -TERM {safe_pid} >/dev/null 2>&1 || true; "
        "sleep 0.5; "
        'for child in $_DESCENDANTS; do kill -KILL "$child" >/dev/null 2>&1 || true; done; '
        f"kill -KILL {safe_pid} >/dev/null 2>&1 || true"
    )
    exit_code, _ = ContainerManager.exec_command(container, kill_cmd)
    return exit_code == 0


def get_python_execution_server_status(
    project_path: str,
    session_id: str,
    *,
    container=None,
) -> dict[str, Any]:
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
    try:
        server_pid = int(metadata.get("server_pid") or 0)
    except Exception:
        server_pid = 0
    alive = None
    if container is not None and server_pid > 0:
        alive = _is_server_alive(container, server_pid)
    heartbeat = _read_json(_heartbeat_path(project_path, session_id), None)
    return {
        "pid": server_pid,
        "backend": str(metadata.get("server_backend") or "").strip() or None,
        "runtime_dir": str(metadata.get("server_runtime_dir") or "").strip() or None,
        "log_path": str(metadata.get("server_log_path") or "").strip() or None,
        "alive": alive,
        "heartbeat": (heartbeat if isinstance(heartbeat, dict) else None),
    }


def _ensure_language_execution_server(
    project_path: str,
    session_id: str,
    *,
    container,
    language: str = "python",
    task_id: str = "task",
    output_dir: str = "/workspace/project_data/outputs",
    log_dir: str = "/workspace/project_data/logs",
) -> dict[str, Any]:
    language = str(language or "python").strip().lower() or "python"
    runtime_dir = _runtime_dir(project_path, session_id)
    _requests_dir(project_path, session_id)
    _responses_dir(project_path, session_id)
    script_path = _server_script_path(project_path, session_id)
    log_path = _server_log_path(project_path, session_id)
    if language == "r":
        preferred_backend = "jupyter_irkernel_bridge"
        kernel_name = "ir"
    else:
        preferred_backend = _preferred_python_execution_backend()
        kernel_name = "python3"
        language = "python"

    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
    try:
        existing_pid = int(metadata.get("server_pid") or 0)
    except Exception:
        existing_pid = 0
    existing_backend = str(metadata.get("server_backend") or "").strip().lower() or None
    if existing_pid > 0 and _is_server_alive(container, existing_pid) and existing_backend == preferred_backend:
        update_execution_session_kernel_state(
            project_path,
            session_id,
            status="ready",
            metadata={
                "server_pid": existing_pid,
                "server_backend": existing_backend,
                "kernel_backend": existing_backend,
                "kernel_name": str(metadata.get("kernel_name") or kernel_name),
                "runtime_mode": "persistent_kernel",
                "server_runtime_dir": _project_rel_path(project_path, runtime_dir),
                "server_log_path": _project_rel_path(project_path, log_path),
            },
        )
        return {
            "pid": existing_pid,
            "runtime_dir": runtime_dir,
            "log_path": log_path,
            "reused": True,
            "backend": existing_backend,
            "kernel_name": str(metadata.get("kernel_name") or kernel_name),
            "language": language,
        }
    if existing_pid > 0 and _is_server_alive(container, existing_pid) and existing_backend and existing_backend != preferred_backend:
        log_info(
            "[ExecutionSession] Switching runtime backend:",
            f"existing={existing_backend}",
            f"preferred={preferred_backend}",
        )
        _kill_server(container, existing_pid)

    launch_backend = preferred_backend
    try:
        if language == "r":
            _ensure_r_jupyter_runtime_dependencies(container)
            _write_text_atomic(script_path, _build_jupyter_bridge_server_script())
        elif preferred_backend == "jupyter_ipykernel_bridge":
            _ensure_jupyter_runtime_dependencies(container)
            _write_text_atomic(script_path, _build_jupyter_bridge_server_script())
        else:
            _write_text_atomic(script_path, _build_legacy_server_script())
    except Exception as backend_err:
        if language != "r" and preferred_backend != "persistent_python_process":
            log_warning(
                "[ExecutionSession] Jupyter kernel backend unavailable. Falling back to persistent python process:",
                backend_err,
            )
            launch_backend = "persistent_python_process"
            kernel_name = "python3"
            _write_text_atomic(script_path, _build_legacy_server_script())
        else:
            raise

    _clear_runtime_queue_files(project_path, session_id)
    script_rel = _project_rel_path(project_path, script_path)
    runtime_rel = _project_rel_path(project_path, runtime_dir)
    log_rel = _project_rel_path(project_path, log_path)
    pid_file_rel = runtime_rel.rstrip("/") + "/server.pid"
    env_prefix = _shell_env_assignments()
    launch_cmd = (
        "cd /workspace/project_data && "
        f"mkdir -p {shlex.quote(runtime_rel)} && "
        f"{(env_prefix + ' ') if env_prefix else ''}"
        f"nohup python3 -u {shlex.quote(script_rel)} {shlex.quote(runtime_rel)} "
        f"{shlex.quote(kernel_name)} {shlex.quote(language)} {shlex.quote(str(task_id or 'task'))} "
        f"{shlex.quote(str(output_dir or '/workspace/project_data/outputs'))} "
        f"{shlex.quote(str(log_dir or '/workspace/project_data/logs'))} "
        f"> {shlex.quote(log_rel)} 2>&1 & "
        f"_PID=$!; echo $_PID > {shlex.quote(pid_file_rel)}; echo $_PID"
    )
    exit_code, output = ContainerManager.exec_command(container, launch_cmd)
    if exit_code != 0:
        raise RuntimeError(f"Failed to start persistent execution server: {(output or '').strip()}")
    pid_lines = [line.strip() for line in str(output or "").strip().splitlines() if line.strip()]
    pid_text = pid_lines[-1] if pid_lines else ""
    server_pid: int = 0
    try:
        server_pid = int(pid_text)
    except Exception:
        _, pid_file_output = ContainerManager.exec_command(
            container, f"cat {shlex.quote(pid_file_rel)} 2>/dev/null || true"
        )
        pid_file_text = (pid_file_output or "").strip().splitlines()
        pid_file_text = pid_file_text[-1].strip() if pid_file_text else ""
        try:
            server_pid = int(pid_file_text)
        except Exception as exc:
            raise RuntimeError(
                f"Unable to parse persistent execution server pid: {pid_text!r} "
                f"(pid_file={pid_file_text!r}, full output: {(output or '').strip()!r})"
            ) from exc

    update_execution_session_kernel_state(
        project_path,
        session_id,
        loaded_objects=[],
        status="ready",
        metadata={
            "server_pid": server_pid,
            "server_backend": launch_backend,
            "kernel_backend": launch_backend,
            "kernel_name": kernel_name,
            "runtime_mode": "persistent_kernel",
            "server_runtime_dir": runtime_rel,
            "server_log_path": log_rel,
        },
    )
    return {
        "pid": server_pid,
        "runtime_dir": runtime_dir,
        "log_path": log_path,
        "reused": False,
        "backend": launch_backend,
        "kernel_name": kernel_name,
        "language": language,
    }


def ensure_python_execution_server(
    project_path: str,
    session_id: str,
    *,
    container,
) -> dict[str, Any]:
    return _ensure_language_execution_server(project_path, session_id, container=container, language="python")


def ensure_r_execution_server(
    project_path: str,
    session_id: str,
    *,
    container,
    task_id: str,
    output_dir: str,
    log_dir: str,
) -> dict[str, Any]:
    return _ensure_language_execution_server(
        project_path,
        session_id,
        container=container,
        language="r",
        task_id=task_id,
        output_dir=output_dir,
        log_dir=log_dir,
    )


def execute_python_session_step(
    project_path: str,
    session_id: str,
    *,
    container,
    step_index: int,
    title: str,
    goal: str,
    code: str,
    runtime_prelude: str = "",
    timeout_seconds: int = 1800,
) -> dict[str, Any]:
    server = ensure_python_execution_server(project_path, session_id, container=container)
    if not server.get("reused"):
        ready_timeout = 30 if str(server.get("backend") or "").strip() == "jupyter_ipykernel_bridge" else 15
        _wait_for_kernel_ready(project_path, session_id, timeout=ready_timeout)
    request_id = f"req_{uuid.uuid4().hex[:12]}"
    request_path = os.path.join(_requests_dir(project_path, session_id), f"{request_id}.json")
    response_path = os.path.join(_responses_dir(project_path, session_id), f"{request_id}.json")
    _write_json_atomic(
        request_path,
        {
            "request_id": request_id,
            "index": int(step_index or 0),
            "title": str(title or "").strip() or f"Step {step_index}",
            "goal": str(goal or "").strip(),
            "code": str(code or ""),
            "runtime_prelude": str(runtime_prelude or ""),
        },
    )
    deadline = time.time() + max(5, int(timeout_seconds or 1800))
    while time.time() < deadline:
        if os.path.exists(response_path):
            payload = _read_json(response_path, None)
            if isinstance(payload, dict) and str(payload.get("status") or "").strip().lower() in {"success", "error"}:
                try:
                    os.remove(response_path)
                except Exception:
                    pass
                return payload
        if not _is_server_alive(container, int(server.get("pid") or 0)):
            try:
                if os.path.exists(request_path):
                    os.remove(request_path)
            except Exception:
                pass
            raise RuntimeError("Persistent execution server stopped unexpectedly")
        time.sleep(0.25)
    try:
        if os.path.exists(request_path):
            os.remove(request_path)
    except Exception:
        pass
    raise TimeoutError(f"Timed out waiting for persistent execution step: {request_id}")


def execute_r_session_step(
    project_path: str,
    session_id: str,
    *,
    container,
    step_index: int,
    title: str,
    goal: str,
    code: str,
    task_id: str,
    output_dir: str,
    log_dir: str,
    runtime_prelude: str = "",
    timeout_seconds: int = 1800,
) -> dict[str, Any]:
    server = ensure_r_execution_server(
        project_path,
        session_id,
        container=container,
        task_id=task_id,
        output_dir=output_dir,
        log_dir=log_dir,
    )
    if not server.get("reused"):
        _wait_for_kernel_ready(project_path, session_id, timeout=30)
    request_id = f"req_{uuid.uuid4().hex[:12]}"
    request_path = os.path.join(_requests_dir(project_path, session_id), f"{request_id}.json")
    response_path = os.path.join(_responses_dir(project_path, session_id), f"{request_id}.json")
    _write_json_atomic(
        request_path,
        {
            "request_id": request_id,
            "index": int(step_index or 0),
            "title": str(title or "").strip() or f"Step {step_index}",
            "goal": str(goal or "").strip(),
            "code": str(code or ""),
            "task_id": str(task_id or "task"),
            "output_dir": str(output_dir or "/workspace/project_data/outputs"),
            "log_dir": str(log_dir or "/workspace/project_data/logs"),
            "runtime_prelude": str(runtime_prelude or ""),
        },
    )
    deadline = time.time() + max(5, int(timeout_seconds or 1800))
    while time.time() < deadline:
        if os.path.exists(response_path):
            payload = _read_json(response_path, None)
            if isinstance(payload, dict) and str(payload.get("status") or "").strip().lower() in {"success", "error"}:
                try:
                    os.remove(response_path)
                except Exception:
                    pass
                payload["backend"] = str(payload.get("backend") or "jupyter_irkernel_bridge")
                payload["kernel_name"] = str(server.get("kernel_name") or "ir")
                payload["runtime_mode"] = "persistent_kernel"
                return payload
        if not _is_server_alive(container, int(server.get("pid") or 0)):
            try:
                if os.path.exists(request_path):
                    os.remove(request_path)
            except Exception:
                pass
            raise RuntimeError("Persistent R IRkernel server stopped unexpectedly")
        time.sleep(0.25)
    try:
        if os.path.exists(request_path):
            os.remove(request_path)
    except Exception:
        pass
    raise TimeoutError(f"Timed out waiting for persistent R execution step: {request_id}")


def inspect_python_execution_server(
    project_path: str,
    session_id: str,
    *,
    container,
    ensure_running: bool = False,
    timeout_seconds: int = 20,
) -> dict[str, Any]:
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
    try:
        existing_pid = int(metadata.get("server_pid") or 0)
    except Exception:
        existing_pid = 0

    if ensure_running:
        server = ensure_python_execution_server(project_path, session_id, container=container)
    else:
        if existing_pid <= 0:
            raise RuntimeError("Persistent execution server is not running")
        if not _is_server_alive(container, existing_pid):
            raise RuntimeError("Persistent execution server is not running")
        server = {
            "pid": existing_pid,
            "runtime_dir": _runtime_dir(project_path, session_id),
            "log_path": _server_log_path(project_path, session_id),
            "reused": True,
        }

    request_id = f"inspect_{uuid.uuid4().hex[:12]}"
    request_path = os.path.join(_requests_dir(project_path, session_id), f"{request_id}.json")
    response_path = os.path.join(_responses_dir(project_path, session_id), f"{request_id}.json")
    _write_json_atomic(
        request_path,
        {
            "request_id": request_id,
            "index": 0,
            "title": "Inspect runtime",
            "goal": "Describe current persistent Python runtime state",
            "code": "",
            "op": "inspect",
        },
    )
    deadline = time.time() + max(3, int(timeout_seconds or 20))
    while time.time() < deadline:
        if os.path.exists(response_path):
            payload = _read_json(response_path, None)
            if isinstance(payload, dict) and str(payload.get("status") or "").strip().lower() in {"success", "error"}:
                try:
                    os.remove(response_path)
                except Exception:
                    pass
                return payload
        if not _is_server_alive(container, int(server.get("pid") or 0)):
            try:
                if os.path.exists(request_path):
                    os.remove(request_path)
            except Exception:
                pass
            raise RuntimeError("Persistent execution server stopped unexpectedly during inspect")
        time.sleep(0.2)
    try:
        if os.path.exists(request_path):
            os.remove(request_path)
    except Exception:
        pass
    raise TimeoutError(f"Timed out waiting for persistent execution inspect: {request_id}")


def stop_python_execution_server(project_path: str, session_id: str, *, container) -> bool:
    kernel_state = get_execution_session_kernel_state(project_path, session_id)
    metadata = dict(kernel_state.get("metadata") or {}) if isinstance(kernel_state.get("metadata"), dict) else {}
    try:
        server_pid = int(metadata.get("server_pid") or 0)
    except Exception:
        server_pid = 0
    if server_pid <= 0:
        update_execution_session_kernel_state(
            project_path,
            session_id,
            metadata={
                "server_pid": None,
                "server_backend": None,
                "server_runtime_dir": None,
                "server_log_path": None,
            },
        )
        return False
    _kill_server(container, server_pid)
    update_execution_session_kernel_state(
        project_path,
        session_id,
        loaded_objects=[],
        metadata={
            "server_pid": None,
            "server_backend": None,
            "server_runtime_dir": None,
            "server_log_path": None,
        },
    )
    return True
