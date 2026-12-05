from __future__ import annotations

import os
import re
import select
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from backend.services.shared.network_proxy_service import apply_network_proxy_to_environment

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CODEX_CLI = PROJECT_ROOT / "instance" / "codex-cli" / "bin" / "codex"
DEFAULT_CODEX_AUTH_FILE = PROJECT_ROOT / "instance" / "codex" / "auth.json"


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


_CODEX_AUTH_SESSIONS: dict[str, dict[str, Any]] = {}
_CODEX_AUTH_LOCK = threading.Lock()
_CODEX_PROXY_STARTED = False
_CODEX_PROXY_LOCK = threading.Lock()


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


def _extract_urls(text: str) -> list[str]:
    text = _strip_ansi(text)
    urls = re.findall(r"https?://[^\s)>'\"]+", text or "")
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        clean = url.rstrip(".,;]")
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def _provider_auth_file(provider: dict[str, Any] | None) -> Path:
    provider = provider if isinstance(provider, dict) else {}
    raw = _clean_text(provider.get("oauth_auth_file") or provider.get("auth_file"))
    if not raw:
        return DEFAULT_CODEX_AUTH_FILE
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def _codex_login_env(provider: dict[str, Any] | None) -> dict[str, str]:
    env = apply_network_proxy_to_environment(os.environ.copy())
    env.setdefault("TERM", "xterm-256color")
    env["CODEX_HOME"] = str(_provider_auth_file(provider).parent)
    return env


def _detect_local_proxy_url() -> str:
    configured = _clean_text(os.environ.get("CODEX_OAUTH_PROXY") or os.environ.get("OPENAI_AUTH_PROXY"))
    candidates = [configured] if configured else []
    candidates.extend(
        [
            "http://172.31.128.1:7890",
            "http://192.168.1.70:7890",
        ]
    )
    for candidate in candidates:
        if not candidate:
            continue
        try:
            host_port = candidate.split("://", 1)[-1].split("/", 1)[0]
            host, port_text = host_port.rsplit(":", 1)
            with socket.create_connection((host, int(port_text)), timeout=1.0):
                return candidate
        except Exception:
            continue
    return ""


def _resolve_codex_command(provider: dict[str, Any] | None) -> list[str]:
    provider = provider if isinstance(provider, dict) else {}
    command = _clean_text(provider.get("command"))
    if not command and DEFAULT_CODEX_CLI.exists():
        command = str(DEFAULT_CODEX_CLI)
    command = command or "codex"
    args = shlex.split(command)
    if not args:
        raise RuntimeError("Codex CLI command is empty")
    executable = shutil.which(args[0])
    if not executable and os.path.exists(args[0]):
        executable = args[0]
    if not executable:
        raise RuntimeError(f"Codex CLI command not found: {args[0]}")
    args[0] = executable
    return args


def _start_codex_callback_proxy() -> None:
    """Expose Codex's loopback-only OAuth callback to Docker's published port.

    Codex listens on 127.0.0.1:1455 inside the container, while the browser
    redirects to localhost:1455 on the host. Compose publishes host 1455 to
    container 1456, and this tiny proxy forwards 1456 -> 127.0.0.1:1455.
    """
    global _CODEX_PROXY_STARTED
    with _CODEX_PROXY_LOCK:
        if _CODEX_PROXY_STARTED:
            return
        _CODEX_PROXY_STARTED = True

    def pipe(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                readable, _, _ = select.select([src], [], [], 30)
                if not readable:
                    return
                data = src.recv(65536)
                if not data:
                    return
                dst.sendall(data)
        except OSError:
            return
        finally:
            for sock in (src, dst):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass

    def serve() -> None:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind(("0.0.0.0", 1456))
                server.listen(20)
                while True:
                    client, _ = server.accept()
                    try:
                        upstream = socket.create_connection(("127.0.0.1", 1455), timeout=10)
                    except OSError:
                        client.close()
                        continue
                    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
                    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
        except OSError:
            with _CODEX_PROXY_LOCK:
                _CODEX_PROXY_STARTED = False

    threading.Thread(target=serve, name="codex-callback-proxy", daemon=True).start()


def _messages_to_prompt(messages: list[dict[str, Any]] | None) -> str:
    parts: list[str] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = _clean_text(msg.get("role") or "user")
        content = msg.get("content")
        if content is None:
            continue
        parts.append(f"[{role}]\n{str(content)}")
    return "\n\n".join(parts).strip()


def run_codex_cli(
    *,
    provider: dict[str, Any] | None,
    messages: list[dict[str, Any]] | None = None,
    prompt: str = "",
    model: str = "",
    timeout_seconds: int = 180,
) -> str:
    provider = provider if isinstance(provider, dict) else {}
    command = _clean_text(provider.get("command")) or "codex"
    prompt_text = _clean_text(prompt) or _messages_to_prompt(messages)
    if not prompt_text:
        raise ValueError("Codex CLI prompt is empty")

    args = shlex.split(command)
    if not args:
        raise ValueError("Codex CLI command is empty")
    if os.path.basename(args[0]) == "codex" and (len(args) == 1 or args[1] not in {"exec", "e"}):
        args.insert(1, "exec")

    output_file = ""
    if len(args) >= 2 and args[1] in {"exec", "e"}:
        fd, output_file = tempfile.mkstemp(prefix="codex-last-message-", suffix=".txt")
        os.close(fd)
        if "--skip-git-repo-check" not in args:
            args.append("--skip-git-repo-check")
        if "--color" not in args:
            args.extend(["--color", "never"])
        if "-o" not in args and "--output-last-message" not in args:
            args.extend(["-o", output_file])

    executable = shutil.which(args[0])
    if not executable:
        raise RuntimeError(f"Codex CLI command not found: {args[0]}")
    args[0] = executable

    # If the operator put {prompt}/{model} in the command, honor it. Otherwise send prompt via stdin.
    joined = "\x00".join(args)
    uses_prompt_placeholder = "{prompt}" in joined
    uses_model_placeholder = "{model}" in joined
    if uses_prompt_placeholder or uses_model_placeholder:
        args = [
            item.replace("{prompt}", prompt_text).replace("{model}", _clean_text(model))
            for item in args
        ]
        stdin_data = None
    else:
        if _clean_text(model):
            os.environ.setdefault("CODEX_MODEL", _clean_text(model))
        stdin_data = prompt_text
        if len(args) >= 2 and args[1] in {"exec", "e"}:
            args.append("-")

    env = os.environ.copy()
    if _clean_text(model):
        env["CODEX_MODEL"] = _clean_text(model)

    proc = subprocess.run(
        args,
        input=stdin_data,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=max(5, int(timeout_seconds or 180)),
        env=env,
    )
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    last_message = ""
    if output_file:
        try:
            with open(output_file, encoding="utf-8") as fh:
                last_message = fh.read().strip()
        except OSError:
            last_message = ""
        try:
            os.unlink(output_file)
        except OSError:
            pass
    if proc.returncode != 0:
        detail = stderr or stdout or last_message or f"exit code {proc.returncode}"
        raise RuntimeError(f"Codex CLI failed: {detail[:2000]}")
    return last_message or stdout or stderr or "Codex CLI completed without output."


def start_codex_cli_login(provider: dict[str, Any] | None) -> dict[str, Any]:
    provider = provider if isinstance(provider, dict) else {}
    from .native_process_pool import PROCESS_POOL
    from .native_auth_generation import bump_generation
    auth_home = str(_provider_auth_file(provider).parent)
    bump_generation("codex", auth_home)
    PROCESS_POOL.retire_matching(lambda key: key[:2] == ("codex", auth_home))
    try:
        args = _resolve_codex_command(provider)
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}
    login_mode = _clean_text(provider.get("login_mode") or provider.get("codex_login_mode") or "browser").lower()
    use_device_auth = login_mode in {"device", "device_auth", "device-code", "device_code"}
    login_args = [*args, "login"]
    if use_device_auth:
        login_args.append("--device-auth")
    display_login_args = list(login_args)
    script_executable = shutil.which("script")
    if script_executable and use_device_auth:
        # Codex only prints the device-code login prompt when attached to a TTY.
        # `script` provides a lightweight pseudo-terminal inside the container.
        login_args = [script_executable, "-q", "-c", " ".join(shlex.quote(item) for item in login_args), "/dev/null"]
    session_id = uuid.uuid4().hex
    if not use_device_auth:
        _start_codex_callback_proxy()

    env = _codex_login_env(provider)
    try:
        proc = subprocess.Popen(
            login_args,
            cwd=os.getcwd(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            bufsize=1,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    session: dict[str, Any] = {
        "ok": True,
        "session_id": session_id,
        "state": "running",
        "command": " ".join(shlex.quote(item) for item in display_login_args),
        "log_tail": [],
        "urls": [],
        "started_at": time.time(),
        "return_code": None,
    }
    with _CODEX_AUTH_LOCK:
        _CODEX_AUTH_SESSIONS[session_id] = session

    def reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                text = _strip_ansi(line.rstrip())
                with _CODEX_AUTH_LOCK:
                    current = _CODEX_AUTH_SESSIONS.get(session_id)
                    if not current:
                        break
                    log_tail = list(current.get("log_tail") or [])
                    if text:
                        log_tail.append(text)
                    current["log_tail"] = log_tail[-80:]
                    urls = list(current.get("urls") or [])
                    for url in _extract_urls(text):
                        if url not in urls:
                            urls.append(url)
                    current["urls"] = urls[-10:]
            code = proc.wait()
            with _CODEX_AUTH_LOCK:
                current = _CODEX_AUTH_SESSIONS.get(session_id)
                if current:
                    current["return_code"] = code
                    log_text = "\n".join(str(item) for item in (current.get("log_tail") or []))
                    if "Error logging in" in log_text or "device code request failed" in log_text:
                        current["state"] = "error"
                        current["error"] = next(
                            (
                                str(item)
                                for item in reversed(current.get("log_tail") or [])
                                if "Error logging in" in str(item) or "device code request failed" in str(item)
                            ),
                            "Codex login failed",
                        )
                    else:
                        current["state"] = "success" if code == 0 else "error"
        except Exception as exc:  # pragma: no cover - defensive reader guard
            with _CODEX_AUTH_LOCK:
                current = _CODEX_AUTH_SESSIONS.get(session_id)
                if current:
                    current["state"] = "error"
                    current["error"] = str(exc)

    threading.Thread(target=reader, name=f"codex-login-{session_id[:8]}", daemon=True).start()
    deadline = time.time() + 4.0
    while time.time() < deadline:
        status = get_codex_cli_login_status(session_id)
        if status.get("urls") or status.get("state") != "running":
            return status
        time.sleep(0.2)
    return get_codex_cli_login_status(session_id)


def logout_codex_cli(provider: dict[str, Any] | None) -> dict[str, Any]:
    from .native_process_pool import PROCESS_POOL
    from .native_auth_generation import bump_generation
    auth_home = str(_provider_auth_file(provider).parent)
    bump_generation("codex", auth_home)
    PROCESS_POOL.retire_matching(lambda key: key[:2] == ("codex", auth_home))
    try:
        args = [*_resolve_codex_command(provider), "logout"]
        proc = subprocess.run(
            args,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            env=_codex_login_env(provider),
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    detail = (proc.stderr or proc.stdout or "").strip()
    if proc.returncode != 0:
        return {"ok": False, "error": detail or f"exit code {proc.returncode}"}
    return {"ok": True, "message": detail}


def get_codex_cli_login_status(session_id: str) -> dict[str, Any]:
    with _CODEX_AUTH_LOCK:
        session = dict(_CODEX_AUTH_SESSIONS.get(session_id) or {})
    if not session:
        return {"ok": False, "state": "missing", "error": "Codex login session not found"}
    session["ok"] = True
    urls = list(session.get("urls") or [])
    session["verification_url"] = next((url for url in urls if "auth.openai.com" in url), urls[0] if urls else None)
    return session


def cancel_codex_cli_login(session_id: str) -> dict[str, Any]:
    # Reader thread owns the Popen handle; this endpoint is intentionally light for now.
    with _CODEX_AUTH_LOCK:
        session = _CODEX_AUTH_SESSIONS.get(session_id)
        if not session:
            return {"ok": False, "state": "missing", "error": "Codex login session not found"}
        session["state"] = "cancelled"
    return {"ok": True, "state": "cancelled", "session_id": session_id}


def test_codex_cli_provider(provider: dict[str, Any] | None, *, model: str = "") -> dict[str, Any]:
    provider = provider if isinstance(provider, dict) else {}
    command = _clean_text(provider.get("command")) or "codex"
    args = shlex.split(command)
    if not args:
        return {"ok": False, "error": "Codex CLI command is empty"}
    executable = shutil.which(args[0])
    if not executable:
        return {"ok": False, "error": f"Codex CLI command not found: {args[0]}"}
    try:
        version_proc = subprocess.run(
            [executable, "--version"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
    except Exception as exc:
        return {"ok": False, "error": f"Codex CLI check failed: {exc}"}
    if version_proc.returncode != 0:
        detail = (version_proc.stderr or version_proc.stdout or f"exit code {version_proc.returncode}").strip()
        return {"ok": False, "error": f"Codex CLI check failed: {detail[:1000]}"}
    version = (version_proc.stdout or version_proc.stderr or "").strip()
    return {
        "ok": True,
        "checked_via": "codex_cli.version",
        "requested_model": _clean_text(model) or None,
        "models_preview": [version or f"command: {command}"],
    }
