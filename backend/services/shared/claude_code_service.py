"""Official Claude Code transport. Native login stays entirely CLI-owned.

The CLI is a tool-free model transport, not a second task executor. BioGPT
retains its Session context, JSON Tool Calls, Runtime and File Service policy.
Never read credential files or synthesize requests using subscription tokens.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace as NS
from urllib.parse import urlsplit
import uuid

from .network_proxy_service import apply_network_proxy_to_environment

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_DIR = "instance/claude-code"
_sessions = {}
_login_lock = threading.RLock()
LOGIN_TIMEOUT = 600


def config_dir(provider):
    path = Path(str(provider.get("claude_config_dir") or DEFAULT_CONFIG_DIR)).expanduser()
    return path if path.is_absolute() else ROOT / path


def cli_command(provider):
    # A single executable, never a shell command or user-supplied launch args.
    value = str(provider.get("command") or os.environ.get("SYRBIO_CLAUDE_CODE_COMMAND") or "claude")
    resolved = shutil.which(value)
    if not resolved or not Path(resolved).is_file():
        raise RuntimeError("Claude Code is not installed on the backend/runner. Install the official CLI first.")
    return resolved


def cli_env(provider):
    # Do not inherit API keys/cloud credentials: this route must use native login
    # and never silently switch billing or authentication to an ambient API key.
    env = {k: v for k, v in os.environ.items() if k in {
        "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS"}}
    env = apply_network_proxy_to_environment(env)
    env.update(CLAUDE_CONFIG_DIR=str(config_dir(provider)), BROWSER="true",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1",
               CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS="1", TERM="dumb", NO_COLOR="1")
    return env


def _terminate(proc):
    # Watchdog cancellation and lease disposal may race on the SAME Popen.
    # poll() is nonblocking while another thread owns Popen's waitpid lock;
    # a concurrent kill can then see ESRCH before returncode is populated.
    # Serialize only this owned process, never the global pool or other Runs.
    lock = proc.__dict__.setdefault('_biogpt_terminate_lock', threading.Lock())
    with lock:
        _terminate_owned(proc)


def _terminate_owned(proc):
    if proc.poll() is not None:
        return
    for force in (False, True):
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
            elif force:
                proc.kill()
            else:
                proc.terminate()
        except OSError:
            pass  # ESRCH can race with exit/reaping; still wait on OUR Popen.
        try:
            proc.wait(timeout=2)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass


def _spawn(provider, args, cwd):
    return subprocess.Popen([cli_command(provider), *args], cwd=cwd, env=cli_env(provider),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        start_new_session=os.name == "posix")


def auth_status(provider):
    """Only the CLI's public status JSON; no credential file inspection."""
    try:
        with tempfile.TemporaryDirectory(prefix="biogpt-claude-status-") as cwd:
            proc = _spawn(provider, ["auth", "status"], cwd)
            try:
                stdout, _ = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                _terminate(proc)
                return {"ok": False, "installed": True, "logged_in": False,
                        "error": "Claude Code authentication check timed out."}
        data = json.loads(stdout)
        method = str(data.get("authMethod") or "none")
        logged = proc.returncode == 0 and data.get("loggedIn") is True and method == "claude.ai"
        return {"ok": True, "installed": True, "logged_in": logged, "auth_method": method,
                "subscription_type": data.get("subscriptionType"),
                "error": "" if logged else "Sign in with Claude Code. This route requires its native account login."}
    except RuntimeError as exc:
        return {"ok": False, "installed": False, "logged_in": False, "error": str(exc)}
    except (OSError, ValueError):
        return {"ok": False, "installed": True, "logged_in": False,
                "error": "Claude Code returned an invalid authentication status. Check or update the official CLI."}


def _native_args(*, persistent=False):
    # --bare skips OAuth, so deliberately do NOT use it. Keep login intact while
    # excluding discovered settings/hooks/plugins/MCP and ALL native tools.
    return ["-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages", "--tools", "",
            "--disallowedTools", "*", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--setting-sources", "", "--settings", '{"disableAllHooks":true}',
            "--disable-slash-commands", "--no-chrome",
            *([] if persistent else ["--no-session-persistence", "--max-turns", "1"])]


@contextmanager
def _conversation(provider, kwargs):
    context = kwargs.get('_syrbiogpt_session')
    if context:
        from .native_model_session import session_cursor
        key = ['claude_code', str(config_dir(provider)), kwargs.get('model')]
        with session_cursor(key, context, kwargs.get('messages') or [],
                            cancel=kwargs.get('_syrbiogpt_cancel_event')) as cursor:
            # Keep the native cwd alive while its process is retained. The
            # existing owned-session reaper collects this bounded system.txt
            # together with its cursor; it is never a project result file.
            yield str(cursor.workdir), cursor
    else:
        with tempfile.TemporaryDirectory(prefix='biogpt-claude-turn-') as cwd:
            yield cwd, None


def _lines(proc):
    items = queue.Queue()
    def read(pipe, kind):
        try:
            for line in pipe:
                items.put((kind, line))
        finally:
            items.put((kind, None))
    for kind, pipe in (("out", proc.stdout), ("err", proc.stderr)):
        threading.Thread(target=read, args=(pipe, kind), daemon=True).start()
    return items


def _write(proc, data):
    proc.stdin.write(json.dumps(data, ensure_ascii=False) + "\n")
    proc.stdin.flush()


def _frames(proc, *, timeout, cancel=None, label='Claude Code', budget=None):
    # Exactly one stdout/stderr pump per process. Starting another reader on a
    # retained process would randomly split a later response between readers.
    if not hasattr(proc, '_biogpt_frame_lines'):
        proc._biogpt_frame_lines = _lines(proc)
        proc._biogpt_frame_ended = set()
    lines = proc._biogpt_frame_lines
    deadline, ended = time.monotonic() + timeout, proc._biogpt_frame_ended
    while len(ended) < 2:
        if budget is not None:
            budget.check()
        if cancel is not None and cancel.is_set():
            raise InterruptedError(label + " request cancelled")
        if budget is None and time.monotonic() >= deadline:
            raise TimeoutError(label + " model request timed out")
        try:
            kind, line = lines.get(timeout=0.1)
        except queue.Empty:
            continue
        if line is None:
            ended.add(kind)
            continue
        if kind == "err":
            continue  # Native diagnostics can contain login URLs; never log them.
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def model_catalog(provider):
    """Native initialization menu. No prompt or inference, no guessed API IDs."""
    from .model_provider_registry import suggestions
    result = {"models": [], "suggestions": suggestions(provider), "availability_verified": False,
              "source": "claude_code_native_menu"}
    try:
        with tempfile.TemporaryDirectory(prefix="biogpt-claude-menu-") as cwd:
            proc = _spawn(provider, _native_args(), cwd)
            try:
                _write(proc, {"type": "control_request", "request_id": "model-menu",
                              "request": {"subtype": "initialize", "hooks": {}, "skills": []}})
                for frame in _frames(proc, timeout=20):
                    response = frame.get("response") or {}
                    if frame.get("type") == "control_response" and response.get("request_id") == "model-menu":
                        if response.get("subtype") == "error":
                            raise RuntimeError("Claude Code could not initialize the native model menu.")
                        menu = (response.get("response") or {}).get("models") or []
                        result["models"] = list(dict.fromkeys(str(m.get("value") or m.get("id"))
                            for m in menu if isinstance(m, dict) and (m.get("value") or m.get("id"))))
                        if not result["models"]:
                            result["error"] = "Native menu unavailable. Enter a Claude Code model alias and verify it."
                        break
                else:
                    raise RuntimeError("Claude Code exited before returning its native model menu.")
            finally:
                _terminate(proc)
    except (RuntimeError, OSError, TimeoutError) as exc:
        result["error"] = str(exc)
    return result


def _prompt(messages):
    systems, history, images = [], [], []
    for message in messages:
        role, content = message.get("role"), message.get("content") or ""
        if isinstance(content, list):
            parts = []
            for item in content:
                if item.get("type") in {"text", "input_text"}:
                    parts.append(str(item.get("text") or ""))
                elif item.get("type") == "image_url":
                    from .anthropic_client_service import _blocks
                    block = _blocks([item])[0]
                    if block["source"]["type"] != "base64":
                        raise ValueError("Claude Code image input requires an uploaded base64 image, not a remote URL.")
                    images.append(block)
                    parts.append("[Attached image follows the conversation transcript]")
                else:
                    raise ValueError("Unsupported Claude Code message content")
            content = "\n".join(parts)
        if role in {"system", "developer"}:
            systems.append(str(content))
        else:
            history.append({**message, "content": content})
    # The authoritative transcript is BioGPT's, NOT an unrelated CLI session.
    system = "\n\n".join(systems) + (
        "\nYou are the model transport for BioGPT. The provided transcript is the current conversation. "
        "Respond to its latest pending turn only. Native CLI tools are disabled. "
        "If the system specifies a JSON Tool Call protocol, return exactly that JSON; "
        "BioGPT executes tools and supplies their results in the next transcript.")
    # Older CLIs can expand @absolute-path before inference. Escape @ within
    # the JSON transcript as well as using the SDK's verbatim message marker.
    transcript = json.dumps(history, ensure_ascii=False).replace("@", "\\u0040")
    return system, [{"type": "text", "text": transcript}, *images]


@contextmanager
def _model_process(provider, *, cwd, cursor, system, model):
    from .native_auth_generation import read_generation
    from .native_model_session import digest
    from .native_process_pool import PROCESS_POOL, cursor_checkpoint

    prompt_file = Path(cwd) / "system.txt"

    def spawn():
        from .performance_trace import span
        prompt_file.write_text(system, encoding="utf-8")
        resume_args = (["--resume", cursor.session_id] if cursor.resumed else
                       ["--session-id", cursor.session_id]) if cursor else []
        with span("native.process.start", provider="claude_code", model=model):
            return _spawn(provider, [*_native_args(persistent=cursor is not None), *resume_args,
                                    "--model", model, "--system-prompt-file", str(prompt_file)], cwd)

    if cursor is None:
        proc = spawn()
        try:
            yield proc, None
        finally:
            _terminate(proc)
        return
    # System instructions are not represented by the history cursor. Do not
    # reuse a process with old system rules, proxy/launch settings or provider.
    identity = digest([provider, cli_env(provider), model, system, cursor.session_id,
                       read_generation('claude_code', config_dir(provider))])
    key = ("claude_code", str(config_dir(provider)), str(cursor.root))
    with PROCESS_POOL.lease(key, identity, cursor_checkpoint(cursor), spawn,
                            close=_terminate, alive=lambda proc: proc.poll() is None) as lease:
        from .performance_trace import record_event
        record_event("native.process.acquired", provider="claude_code", model=model,
                     process_reused=lease.reused, native_pid=lease.value.pid)
        yield lease.value, lease


class ClaudeCodeClient:
    supports_host_controls = True

    def __init__(self, provider):
        self.provider = dict(provider)
        self.chat = NS(completions=NS(create=self.create))

    def close(self):
        pass  # The bounded scope pool owns idle processes, not provider clients.

    def create(self, **kwargs):
        try:
            return self._create(**kwargs)
        except RuntimeError as exc:
            missing = ('no conversation found', 'session not found', 'could not find session')
            if not kwargs.get('_syrbiogpt_session') or not any(word in str(exc).lower() for word in missing):
                raise
            progress = kwargs.get('_syrbiogpt_on_request_progress')
            if callable(progress):
                progress({'phase': 'rebuilding', 'message': 'Claude session is unavailable; rebuilding from saved BioGPT context.'})
            # The failed attempt left the private cursor uncertain. Its next
            # acquisition starts a new session and sends the full host context.
            return self._create(**kwargs)

    def _create(self, **kwargs):
        from .performance_trace import record_event, record_usage
        if kwargs.get("tools"):
            raise ValueError("Claude Code uses BioGPT's JSON tool protocol, not native CLI tools.")
        cancel = kwargs.get("_syrbiogpt_cancel_event")
        register = kwargs.get("_syrbiogpt_register_cancel_callback")
        delta = kwargs.get("_syrbiogpt_on_text_delta")
        progress = kwargs.get("_syrbiogpt_on_request_progress")
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Claude Code request cancelled")
        model = str(kwargs.get("model") or "").strip()
        if not model:
            raise ValueError("Select a Claude Code model first")
        system, content = _prompt(kwargs.get("messages") or [])
        timeout = float(kwargs.get("timeout") or 180)
        with _conversation(self.provider, kwargs) as (cwd, cursor):
            if cursor is not None:
                cursor.bind_session(cursor.session_id)
                _, content = _prompt(cursor.delta)
            with _model_process(self.provider, cwd=cwd, cursor=cursor, system=system, model=model) as (proc, lease):
                if callable(register):
                    register(lease.cancel if lease is not None else lambda: _terminate(proc))
                if callable(progress):
                    progress({"phase": "connecting", "message":
                              "Claude Code is reusing the bound model process." if lease and lease.reused else
                              "Claude Code is resuming the bound conversation." if cursor and cursor.resumed else
                              "Claude Code is connecting to the selected model."})
                _write(proc, {"type": "user", "client_composed": True,
                              "message": {"role": "user", "content": content},
                              "parent_tool_use_id": None, "session_id": ""})
                if cursor is None:
                    proc.stdin.close()
                text, result, streaming = "", None, False
                response_started = time.monotonic()

                def model_progress():
                    nonlocal streaming
                    if not streaming:
                        record_event("model.first_response", provider="claude_code", model=model,
                                     first_response_ms=round((time.monotonic() - response_started) * 1000, 3))
                    if not streaming and callable(progress):
                        progress({"phase": "streaming", "message": "Claude Code is generating a response."})
                    streaming = True

                for frame in _frames(proc, timeout=timeout, cancel=cancel):
                    if frame.get("type") == "system" and frame.get("subtype") == "init":
                        if frame.get("tools"):
                            raise RuntimeError("Claude Code exposed native tools despite tool-free policy; request stopped.")
                        if callable(progress):
                            progress({"phase": "connected", "message": "Claude Code is waiting for the model reply."})
                    elif frame.get("type") == "stream_event":
                        part = (frame.get("event") or {}).get("delta") or {}
                        if part.get("type") == "text_delta":
                            fragment = str(part.get("text") or "")
                            if fragment:
                                model_progress()
                            text += fragment
                            if callable(delta):
                                delta(fragment, text)
                    elif frame.get("type") == "assistant":
                        blocks = (frame.get("message") or {}).get("content") or []
                        if any(b.get("type") == "tool_use" for b in blocks):
                            raise RuntimeError("Unexpected native Claude Code tool request; stopped without executing it.")
                        if not text:
                            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                        if text:
                            model_progress()
                    elif frame.get("type") == "result":
                        result = frame
                        break
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Claude Code request cancelled")
                if not result:
                    raise RuntimeError("Claude Code exited without a model result. Check login and CLI compatibility.")
                if result.get("is_error") or result.get("subtype") != "success":
                    from .model_provider_probe import safe_error
                    reason = safe_error("; ".join(result.get("errors") or []) or result.get("result") or result.get("subtype"))
                    raise RuntimeError("Claude Code request failed: " + reason)
                text = str(result.get("result") or text).strip()
                if not text:
                    raise RuntimeError("Claude Code returned an empty model reply")
                record_usage(result.get('usage'))
                if cursor is not None:
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError("Claude Code request cancelled")
                    visible = text
                    try:
                        from .tool_call_protocol import parse_envelope
                        visible = parse_envelope(text).get('final', text)
                    except ValueError:
                        pass
                    # A success result is this streaming session's commit
                    # boundary. Keep stdin open for the next host-owned turn.
                    cursor.commit({'role': 'assistant', 'content': text}, visible_reply=visible, usage=result.get('usage'))
                    from .native_process_pool import cursor_checkpoint
                    lease.retain(cursor_checkpoint(cursor))
                return NS(id=result.get("uuid"), model=model, choices=[NS(message=NS(content=text, tool_calls=None))])


def _public_session(record):
    return {key: record[key] for key in ("ok", "session_id", "state", "verification_url",
            "error", "return_code", "logged_in") if key in record}


def login_status(session_id):
    with _login_lock:
        record = _sessions.get(session_id)
        return _public_session(record) if record else {"ok": False, "state": "missing", "error": "Login session not found. Start sign-in again."}


def start_login(provider):
    from .native_auth_generation import bump_generation
    from .native_process_pool import PROCESS_POOL
    with _login_lock:
        for record in _sessions.values():
            if record["state"] == "running" and record["directory"] == str(config_dir(provider)):
                return _public_session(record)
        bump_generation('claude_code', config_dir(provider))
        PROCESS_POOL.retire_matching(lambda key: key[:2] == ('claude_code', str(config_dir(provider))))
        # Bounded in-memory receipts. No persisted authorization codes or tokens.
        for key in list(_sessions):
            if _sessions[key]["state"] != "running":
                _sessions.pop(key)
        sid = uuid.uuid4().hex
        record = {"ok": True, "session_id": sid, "state": "running", "verification_url": None,
                  "error": "", "return_code": None, "directory": str(config_dir(provider)), "code_sent": False}
        cwd = None
        try:
            cwd = tempfile.TemporaryDirectory(prefix="biogpt-claude-login-")
            proc = _spawn(provider, ["auth", "login", "--claudeai"], cwd.name)
        except (RuntimeError, OSError) as exc:
            if cwd is not None:
                cwd.cleanup()
            return {"ok": False, "state": "error", "error": str(exc)}
        record.update(proc=proc, cwd=cwd)
        _sessions[sid] = record

    def supervise():
        # Read character chunks: login prints a URL/code prompt without newline.
        chars = queue.Queue()
        def read(pipe, kind):
            while True:
                c = pipe.read(1)
                if not c:
                    break
                chars.put((kind, c))
        for kind, pipe in (("out", proc.stdout), ("err", proc.stderr)):
            threading.Thread(target=read, args=(pipe, kind), daemon=True).start()
        deadline, buffers = time.monotonic() + LOGIN_TIMEOUT, {"out": "", "err": ""}
        try:
            while proc.poll() is None and record["state"] == "running":
                if time.monotonic() > deadline:
                    record.update(ok=False, state="error", error="Claude Code login timed out. Start sign-in again.")
                    break
                try:
                    kind, c = chars.get(timeout=0.1)
                    buffers[kind] = (buffers[kind] + c)[-12000:]
                except queue.Empty:
                    continue
                # Expose only official authorization URL, never raw CLI output.
                for match in re.finditer(r"https://[^\s\x1b]+[\s\x1b]", buffers[kind]):
                    url = match.group(0).strip().rstrip("\x1b")
                    parsed = urlsplit(url)
                    if parsed.hostname in {"claude.ai", "claude.com", "platform.claude.com", "console.anthropic.com"} and "authorize" in parsed.path:
                        record["verification_url"] = url
            if record["state"] == "running":
                status = auth_status(provider)
                completed = proc.returncode == 0 and status.get("logged_in") is True
                record.update(ok=completed, logged_in=status.get("logged_in") is True,
                    state="success" if completed else "error", return_code=proc.returncode,
                    error="" if completed else "Claude Code login did not complete. Try again or check the account's access.")
        except Exception:
            record.update(ok=False, state="error", error="Claude Code login was interrupted. Start sign-in again.")
        finally:
            _terminate(proc)
            cwd.cleanup()
            record["verification_url"] = None if record["state"] != "running" else record["verification_url"]
    threading.Thread(target=supervise, daemon=True, name="claude-code-login").start()
    return _public_session(record)


def submit_login_code(session_id, code):
    with _login_lock:
        record = _sessions.get(session_id)
        if not record or record["state"] != "running" or record["proc"].poll() is not None:
            raise ValueError("No active Claude Code sign-in session")
        code = str(code or "").strip()
        if not code or len(code) > 4096 or any(c.isspace() for c in code):
            raise ValueError("Paste the authorization code shown on the official login page")
        if record["code_sent"]:
            raise ValueError("A code was already submitted. Wait for login status or start again.")
        record["proc"].stdin.write(code + "\n")
        record["proc"].stdin.flush()
        record["code_sent"] = True
        return _public_session(record)


def cancel_login(session_id):
    with _login_lock:
        record = _sessions.get(session_id)
        if record and record["state"] == "running":
            record.update(state="cancelled", ok=False)
            _terminate(record["proc"])
        return login_status(session_id)


def logout(provider):
    from .native_auth_generation import bump_generation
    from .native_process_pool import PROCESS_POOL
    with _login_lock:
        if any(r["state"] == "running" and r["directory"] == str(config_dir(provider)) for r in _sessions.values()):
            raise ValueError("Cancel the active login before logging out")
    bump_generation('claude_code', config_dir(provider))
    PROCESS_POOL.retire_matching(lambda key: key[:2] == ('claude_code', str(config_dir(provider))))
    with tempfile.TemporaryDirectory(prefix="biogpt-claude-logout-") as cwd:
        proc = _spawn(provider, ["auth", "logout"], cwd)
        try:
            proc.communicate(timeout=15)
        finally:
            _terminate(proc)
    if proc.returncode != 0:
        raise RuntimeError("Claude Code logout failed")
    return {"ok": True, "state": "success", "logged_in": False}
