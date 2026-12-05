from __future__ import annotations

import ast
import base64
import hashlib
import os
import re
import shlex
import io
import tokenize
import uuid
from pathlib import Path
from typing import Any

from backend.services.biolab.worker.container_runtime_service import (
    PROJECT_DATA_MOUNT,
    ContainerManager,
)

QUICK_EXEC_LANGUAGES = {"python", "r", "shell"}
QUICK_EXEC_MAX_CODE_CHARS = 16_000
QUICK_EXEC_MAX_OUTPUT_CHARS = 24_000
QUICK_EXEC_MAX_TIMEOUT_SECONDS = 60

_PYTHON_BANNED_IMPORTS = {
    "ctypes",
    "ftplib",
    "http",
    "mmap",
    "multiprocessing",
    "requests",
    "shutil",
    "socket",
    "subprocess",
    "urllib",
}
_PYTHON_BANNED_CALL_NAMES = {
    "compile",
    "delattr",
    "eval",
    "exec",
    "globals",
    "input",
    "locals",
    "setattr",
    "__import__",
}
_PYTHON_BANNED_METHODS = {
    "chmod",
    "download",
    "dump",
    "install",
    "mkdir",
    "makedirs",
    "move",
    "popen",
    "remove",
    "removedirs",
    "rename",
    "renames",
    "replace",
    "rmdir",
    "save",
    "savefig",
    "savetxt",
    "savez",
    "savez_compressed",
    "system",
    "to_clipboard",
    "to_csv",
    "to_excel",
    "to_feather",
    "to_hdf",
    "to_html",
    "to_json",
    "to_parquet",
    "to_pickle",
    "to_sql",
    "tofile",
    "touch",
    "unlink",
    "write",
    "write_bytes",
    "write_text",
    "writelines",
}
_SHELL_ALLOWED_COMMANDS = {
    "cat",
    "cut",
    "du",
    "file",
    "find",
    "grep",
    "head",
    "ls",
    "pwd",
    "rg",
    "sed",
    "sort",
    "stat",
    "tail",
    "uniq",
    "wc",
}
_SHELL_CONTROL_RE = re.compile(r"(?:[;&`] |\|\||&&|>>?|<|\$\()", re.VERBOSE)
_NETWORK_RE = re.compile(r"(?:https?|ftp|s3|gs|gcs|ssh|sftp)://", re.IGNORECASE)
_R_BANNED_RE = re.compile(
    r"\b(?:download\.file|install\.packages|save|saveRDS|write\.csv|write\.table|"
    r"writeLines|writeBin|writeChar|file\.create|file\.remove|file\.rename|"
    r"file\.copy|dir\.create|unlink|sink|system|system2|shell|socketConnection|url)\s*\(",
    re.IGNORECASE,
)


class QuickExecPolicyError(ValueError):
    """Raised when a request is too risky for confirmation-free execution."""


def normalize_quick_exec_language(value: Any) -> str:
    language = str(value or "").strip().lower()
    aliases = {"py": "python", "rscript": "r", "bash": "shell", "sh": "shell"}
    language = aliases.get(language, language)
    if language not in QUICK_EXEC_LANGUAGES:
        raise QuickExecPolicyError("Quick Exec language must be python, r, or shell")
    return language


def _mapped_project_path(value: str, project_path: str) -> str:
    """Map an exact bound host-path prefix, never guess another project's root."""
    raw = value.replace('\\', '/')
    host = str(project_path or '').replace('\\', '/').rstrip('/')
    if host and (raw == host or raw.startswith(host + '/')):
        return PROJECT_DATA_MOUNT + raw[len(host):]
    return value


def normalize_code_paths(language: str, code: str, project_path: str) -> str:
    # Only string tokens / shell arguments are rewritten. In particular a suffix
    # such as '/tables/a.csv', a regex, or division is NOT an absolute file access.
    if language == 'python':
        tokens = []
        try:
            for token in tokenize.generate_tokens(io.StringIO(code).readline):
                if token.type == tokenize.STRING:
                    try:
                        value = ast.literal_eval(token.string)
                    except (ValueError, SyntaxError):
                        value = None  # f-strings are resolved by the runtime, not guessed.
                    if isinstance(value, str):
                        mapped = _mapped_project_path(value, project_path)
                        if mapped != value:
                            token = token._replace(string=repr(mapped))
                tokens.append(token)
            return tokenize.untokenize(tokens)
        except (tokenize.TokenError, IndentationError):
            return code  # The syntax validator supplies the actionable error.
    if language == 'shell':
        tokens = shlex.split(code)
        mapped = [_mapped_project_path(token, project_path) for token in tokens]
        return shlex.join(mapped) if mapped != tokens else code
    # R string scanner: skip comments, respect quoted strings/escapes, no regex.
    result, index = [], 0
    while index < len(code):
        if code[index] == '#':
            end = code.find('\n', index)
            end = len(code) if end < 0 else end
            result.append(code[index:end]); index = end
        elif code[index] in {'"', "'"}:
            start, quote = index, code[index]
            index += 1
            while index < len(code):
                if code[index] == '\\':
                    index += 2; continue
                if code[index] == quote:
                    break
                index += 1
            literal = code[start:index + 1]
            value = code[start + 1:index]
            mapped = _mapped_project_path(value, project_path)
            result.append(quote + mapped + quote if mapped != value else literal)
            index += 1
        else:
            result.append(code[index]); index += 1
    return ''.join(result)


def _validate_python(code: str) -> None:
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise QuickExecPolicyError(f"Python Quick Exec syntax is invalid: {exc.msg}") from exc
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".", 1)[0] for alias in node.names]
            else:
                names = [str(node.module or "").split(".", 1)[0]]
            blocked = sorted(set(names).intersection(_PYTHON_BANNED_IMPORTS))
            if blocked:
                raise QuickExecPolicyError(
                    f"Quick Exec cannot import side-effect capable module(s): {', '.join(blocked)}"
                )
        if isinstance(node, ast.Attribute) and str(node.attr or "").startswith("__"):
            raise QuickExecPolicyError("Quick Exec cannot access Python dunder attributes")
        if not isinstance(node, ast.Call):
            continue
        call_name = ""
        if isinstance(node.func, ast.Name):
            call_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            call_name = node.func.attr
        lowered = str(call_name or "").lower()
        if lowered in _PYTHON_BANNED_CALL_NAMES or lowered in _PYTHON_BANNED_METHODS:
            raise QuickExecPolicyError(
                f"Quick Exec cannot call side-effect capable function: {call_name}"
            )
        if lowered == "open":
            mode_node = node.args[1] if len(node.args) > 1 else None
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode_node = keyword.value
            if mode_node is not None:
                if not isinstance(mode_node, ast.Constant) or not isinstance(
                    mode_node.value, str
                ):
                    raise QuickExecPolicyError(
                        "Quick Exec open() mode must be a literal read-only mode"
                    )
                if any(flag in mode_node.value for flag in ("w", "a", "x", "+")):
                    raise QuickExecPolicyError("Quick Exec cannot open files for writing")


def _validate_r(code: str) -> None:
    if _R_BANNED_RE.search(code):
        raise QuickExecPolicyError(
            "R Quick Exec contains a write, process, install, or network operation"
        )


def _validate_shell(command: str) -> None:
    if "\n" in command or "\r" in command or _SHELL_CONTROL_RE.search(command):
        raise QuickExecPolicyError(
            "Shell Quick Exec accepts one read-only command without pipes, redirects, or chaining"
        )
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError as exc:
        raise QuickExecPolicyError(f"Shell Quick Exec command is invalid: {exc}") from exc
    if not tokens:
        raise QuickExecPolicyError("Shell Quick Exec command is empty")
    if any(token == ".." or token.startswith("../") or "/../" in token for token in tokens):
        raise QuickExecPolicyError("Shell Quick Exec paths cannot escape the project root")
    executable = os.path.basename(tokens[0]).lower()
    if executable not in _SHELL_ALLOWED_COMMANDS:
        raise QuickExecPolicyError(
            f"Shell command '{executable}' needs a confirmed task card"
        )
    lowered_tokens = {token.lower() for token in tokens[1:]}
    if executable == "find" and lowered_tokens.intersection(
        {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf"}
    ):
        raise QuickExecPolicyError("Mutating find options need a confirmed task card")
    if executable == "sed" and any(token.startswith("-i") for token in tokens[1:]):
        raise QuickExecPolicyError("In-place sed needs a confirmed task card")
    if executable == "sort" and "-o" in lowered_tokens:
        raise QuickExecPolicyError("sort -o needs a confirmed task card")
    if executable == "sort" and any(token.startswith("--output=") for token in tokens):
        raise QuickExecPolicyError("sort --output needs a confirmed task card")
    if executable == "rg" and any(
        token == "--pre" or token.startswith("--pre=") for token in tokens
    ):
        raise QuickExecPolicyError("rg --pre needs a confirmed task card")


def validate_quick_exec(*, language: str, code: str) -> tuple[str, str]:
    normalized_language = normalize_quick_exec_language(language)
    normalized_code = str(code or "").strip()
    if not normalized_code:
        raise QuickExecPolicyError("Quick Exec code is required")
    if len(normalized_code) > QUICK_EXEC_MAX_CODE_CHARS:
        raise QuickExecPolicyError("Quick Exec is too large; split the inspection or use a confirmed analysis task")
    if _NETWORK_RE.search(normalized_code):
        raise QuickExecPolicyError("Network access needs a confirmed task card")
    if normalized_language == "python":
        _validate_python(normalized_code)
    elif normalized_language == "r":
        _validate_r(normalized_code)
    else:
        _validate_shell(normalized_code)
    return normalized_language, normalized_code


def _container_workdir(project_path: str, requested_cwd: str) -> str:
    root = Path(project_path).resolve()
    raw = _mapped_project_path(str(requested_cwd or "").strip(), project_path).replace("\\", "/")
    if not raw or raw in {".", PROJECT_DATA_MOUNT}:
        relative = Path(".")
    elif raw.startswith(f"{PROJECT_DATA_MOUNT}/"):
        relative = Path(raw[len(PROJECT_DATA_MOUNT) + 1 :])
    elif raw.startswith("/"):
        raise QuickExecPolicyError(
            f"Quick Exec cwd is outside /workspace/project_data: {raw}"
        )
    else:
        relative = Path(raw)
    resolved = (root / relative).resolve()
    try:
        relative_to_root = resolved.relative_to(root)
    except ValueError as exc:
        raise QuickExecPolicyError(f"Quick Exec cwd escapes the project root: {raw}") from exc
    if not resolved.is_dir():
        raise QuickExecPolicyError("Quick Exec cwd does not exist in the project")
    suffix = relative_to_root.as_posix().strip("./")
    return PROJECT_DATA_MOUNT if not suffix else f"{PROJECT_DATA_MOUNT}/{suffix}"


def _runtime_command(*, language: str, code: str, timeout_seconds: int) -> str:
    seconds = max(1, min(QUICK_EXEC_MAX_TIMEOUT_SECONDS, int(timeout_seconds)))
    launcher = Path(__file__).resolve().parents[3] / 'tools' / 'quick_exec_sandbox.py'
    encoded = base64.b64encode(code.encode('utf-8')).decode('ascii')
    # Static, server-generated scratch path; not an LLM path or shell expansion.
    scratch = '/tmp/specialist_quick_' + uuid.uuid4().hex
    return (
        "( PYTHON_BIN=$(command -v python3 || command -v python); "
        "test -n \"$PYTHON_BIN\" || { echo 'Python not found' >&2; exit 127; }; "
        f"mkdir -m 700 {scratch} || exit 125; "
        f"trap {shlex.quote('rm -rf -- ' + scratch)} EXIT; "
        f"timeout --signal=KILL {seconds}s \"$PYTHON_BIN\" -c {shlex.quote(launcher.read_text(encoding='utf-8'))} "
        f"{shlex.quote(language)} {encoded} {seconds} {scratch} )"
    )


def _observe_quick_exec(
    *,
    event_type: str,
    project_path: str,
    specialist_instance_id: str,
    payload: dict[str, Any],
    gateway_context: dict[str, Any] | None,
    severity: str = "info",
) -> str:
    try:
        from backend.services.observer.observer_engine import observer_engine

        context = gateway_context if isinstance(gateway_context, dict) else {}
        message_id = str(context.get("message_id") or "").strip()
        session_id = str(context.get("session_id") or "").strip()
        code_hash = str(payload.get("code_hash") or "").strip()
        event = observer_engine.record(
            event_type=event_type,
            project_id=observer_engine.project_id_for_path(project_path),
            project_path=project_path,
            source="worker_chat.quick_exec",
            subject_type="specialist_instance",
            subject_id=str(specialist_instance_id or "unbound").strip() or "unbound",
            payload=payload,
            session_id=session_id or None,
            conversation_id=session_id or None,
            correlation_id=message_id or code_hash or None,
            causation_id=message_id or None,
            severity=severity,
            idempotency_key=(
                f"{event_type}:{message_id or 'no-message'}:{code_hash or 'no-code'}"
            ),
        )
        return event.event_id
    except Exception:
        return ""


def execute_specialist_quick_exec(
    *,
    container: Any,
    project_path: str,
    specialist_instance_id: str,
    language: str,
    code: str,
    cwd: str = PROJECT_DATA_MOUNT,
    timeout_seconds: int = 30,
    user_request: str = "",
    gateway_context: dict[str, Any] | None = None,
    container_manager: Any = ContainerManager,
    chat_run_id: str = "",
    cancel_event: Any = None,
    register_cancel_callback: Any = None,
) -> dict[str, Any]:
    """Run one bounded read-only command and leave an Observer evidence record."""

    try:
        normalized_language, normalized_code = validate_quick_exec(
            language=language,
            code=code,
        )
        normalized_code = normalize_code_paths(normalized_language, normalized_code, project_path)
        normalized_cwd = _container_workdir(project_path, cwd)
        timeout = max(1, min(QUICK_EXEC_MAX_TIMEOUT_SECONDS, int(timeout_seconds or 30)))
    except (QuickExecPolicyError, TypeError, ValueError) as exc:
        code_hash = hashlib.sha256(str(code or "").encode("utf-8")).hexdigest()
        audit_event_id = _observe_quick_exec(
            event_type="specialist.quick_exec.rejected",
            project_path=project_path,
            specialist_instance_id=specialist_instance_id,
            gateway_context=gateway_context,
            severity="warning",
            payload={
                "status": "rejected",
                "reason": str(exc),
                "language": str(language or ""),
                "code_hash": code_hash,
                "user_request": str(user_request or "")[:1_000],
                "authorization_source": "current_user_message",
            },
        )
        return {
            "ok": False,
            "quick_exec_result": True,
            "status": "rejected",
            "language": str(language or ''),
            "error_code": "quick_exec_policy_rejected",
            "reason": str(exc),
            "next_step": "This call was rejected, NOT waiting for approval. Correct the stated error; do not repeat the identical call. Use project-relative paths or /workspace/project_data. For ordinary file operations use project_files; only formal analysis, package/network or high-cost work needs a task card.",
            "observer_event_id": audit_event_id or None,
        }

    code_hash = hashlib.sha256(normalized_code.encode("utf-8")).hexdigest()
    common_payload = {
        "language": normalized_language,
        "code": normalized_code,
        "code_hash": code_hash,
        "cwd": normalized_cwd,
        "timeout_seconds": timeout,
        "read_only": True,
        "user_request": str(user_request or "")[:1_000],
        "authorization_source": "current_user_message",
    }
    started_event_id = _observe_quick_exec(
        event_type="specialist.quick_exec.started",
        project_path=project_path,
        specialist_instance_id=specialist_instance_id,
        gateway_context=gateway_context,
        payload={**common_payload, "status": "running"},
    )
    if cancel_event is not None and cancel_event.is_set():
        return {
            "ok": False,
            "status": "aborted",
            "reason": "Specialist Chat Run was stopped before Quick Exec started.",
            "observer_event_id": started_event_id or None,
        }
    command = _runtime_command(
        language=normalized_language,
        code=normalized_code,
        timeout_seconds=timeout,
    )
    runtime_token = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(chat_run_id or ""))[:80]
    pid_path = f"/tmp/syrbiogpt_{runtime_token}.pid" if runtime_token else ""
    if pid_path:
        inner = (
            f"echo $$ > {shlex.quote(pid_path)}; "
            f"trap 'rm -f {shlex.quote(pid_path)}' EXIT; "
            f"{command}"
        )
        command = f"setsid bash -lc {shlex.quote(inner)}"

        def _cancel_foreground_exec() -> None:
            kill_script = (
                f"if test -s {shlex.quote(pid_path)}; then "
                f"pid=$(cat {shlex.quote(pid_path)}); "
                "kill -TERM -- -$pid 2>/dev/null || kill -TERM $pid 2>/dev/null || true; "
                "sleep 0.2; "
                "kill -KILL -- -$pid 2>/dev/null || kill -KILL $pid 2>/dev/null || true; "
                f"rm -f {shlex.quote(pid_path)}; fi"
            )
            try:
                container.exec_run(cmd=["bash", "-lc", kill_script])
            except Exception:
                pass

        if callable(register_cancel_callback):
            register_cancel_callback(_cancel_foreground_exec)
    exit_code, combined_output = container_manager.exec_command(
        container,
        command,
        workdir=normalized_cwd,
    )
    output = str(combined_output or "")
    truncated = len(output) > QUICK_EXEC_MAX_OUTPUT_CHARS
    output = output[:QUICK_EXEC_MAX_OUTPUT_CHARS]
    cancelled = bool(cancel_event is not None and cancel_event.is_set())
    status = "aborted" if cancelled else (
        "succeeded" if int(exit_code or 0) == 0 else "failed"
    )
    completed_event_id = _observe_quick_exec(
        event_type=f"specialist.quick_exec.{status}",
        project_path=project_path,
        specialist_instance_id=specialist_instance_id,
        gateway_context=gateway_context,
        severity=("info" if status == "succeeded" else "warning"),
        payload={
            **common_payload,
            "status": status,
            "exit_code": int(exit_code or 0),
            "stdout": output,
            "output_truncated": truncated,
            "started_event_id": started_event_id or None,
        },
    )
    return {
        "ok": status == "succeeded",
        "quick_exec_result": True,
        "status": status,
        "language": normalized_language,
        "cwd": normalized_cwd,
        "exit_code": int(exit_code or 0),
        "stdout": output[:6000],
        "output_truncated": truncated or len(output) > 6000,
        "reason": ("Runtime rejected or failed this read-only call. Check the concrete path/error below; do not repeat unchanged.\n" + output[:1500]) if status == 'failed' else '',
        "evidence_source": "runtime://quick-exec/stdout",
        "observer_event_id": completed_event_id or started_event_id or None,
    }
