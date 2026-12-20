"""Codex App Server as a resumable, host-controlled model transport.

Native execution is disabled. A model's JSON operation is converted back to a
BioGPT function call; only the existing host router can execute that operation.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace as NS

from .claude_code_service import _frames, _terminate, _write, cli_env
from .codex_cli_service import _provider_auth_file, _resolve_codex_command
from .model_request_budget import RequestBudget, RequestPolicy
from .native_model_session import session_cursor
from .tool_call_protocol import ToolProtocolError
from .codex_tool_format import CodexToolFormat, FORMAT_VERSION, INSTRUCTIONS
from .native_process_pool import PROCESS_POOL, cursor_checkpoint
from .performance_trace import record_event, record_usage, span
from .codex_request_monitor import monitored_request


# Codex is a model transport, not a second Specialist. Disable native
# discovery as well as the initial catalog and subsequent skill updates.
# These are process-local overrides, never edits to the login's config.toml.
_NATIVE_SKILL_OVERRIDES = {
    "features.plugins": False,
    "features.remote_plugin": False,
    "features.recommended_plugins": False,
    "features.skill_search": False,
    "features.skill_mcp_dependency_install": False,
    "features.skill_catalog_deltas": False,
    "skills.bundled.enabled": False,
    "skills.include_instructions": False,
}


def _launch_identity(provider):
    """Retire idle native processes after an atomic managed CLI upgrade."""
    from pathlib import Path
    try:
        args = _resolve_codex_command(provider)
    except RuntimeError:
        return None  # The spawn path reports the original missing-command error.
    paths = [Path(args[0])]
    if paths[0].parent.name == "bin":
        paths.append(paths[0].parent.parent/"lib/vendor/x86_64-unknown-linux-musl/bin/codex")
    stamps = []
    for path in paths:
        try:
            s = path.stat()
            stamps.append((str(path), s.st_ino, s.st_size, s.st_mtime_ns))
        except OSError:
            stamps.append((str(path), None))
    return [args, stamps]


@contextmanager
def _process(provider, cursor, system, budget, model, cancel, register):
    from .codex_model_bridge import model_bridge
    from .native_model_session import digest
    from .native_auth_generation import read_generation
    # Include prepared proxy/environment and provider settings; a changed
    # instruction or durable cursor never reuses an old live process.
    auth_file = _provider_auth_file(provider)
    try:
        stamp = auth_file.stat()
        auth_revision = (stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)
    except OSError:
        auth_revision = None
    identity = digest([provider, cli_env({}), system, model, auth_revision,
                       _launch_identity(provider), _NATIVE_SKILL_OVERRIDES,
                       budget.policy.idle_seconds, budget.policy.max_attempts,
                       read_generation("codex", auth_file.parent)])
    key = ("codex", str(auth_file.parent), str(cursor.root))
    if not cursor.resumed:
        PROCESS_POOL.discard_matching(lambda candidate: candidate == key)
    def factory():
        stack = ExitStack()
        try:
            with span("native.start", provider="codex"):
                bridge = stack.enter_context(model_bridge(
                    provider, model=model, cancel=cancel, budget=budget, host_scope=cursor.root.name))
                proc = _spawn(provider, str(cursor.workdir), bridge, policy=budget.policy)
                stack.callback(_terminate, proc)
            # Prevent the durable cursor's safe empty-workdir cleanup while
            # the process still owns that working directory.
            (cursor.workdir / "system.txt").touch()
            return NS(proc=proc, bridge=bridge, stack=stack, initialized=False)
        except BaseException:
            stack.close()
            raise
    with PROCESS_POOL.lease(key, identity, cursor_checkpoint(cursor), factory,
                            close=lambda resource: resource.stack.close(),
                            alive=lambda resource: resource.proc.poll() is None) as lease:
        resource = lease.value
        if callable(getattr(resource.bridge, "bind_turn", None)):
            resource.bridge.bind_turn(budget=budget, cancel=cancel, register=register)
        record_event("native.process", provider="codex", process_reused=lease.reused,
                     native_pid=resource.proc.pid, resumed=cursor.resumed)
        if callable(register):
            register(lease.cancel)
        yield lease, resource


def _spawn(provider, cwd, bridge, *, policy=None):
    policy = policy or RequestPolicy.from_options({})
    env = cli_env({})
    env.pop("CLAUDE_CONFIG_DIR", None)
    env["CODEX_HOME"] = str(_provider_auth_file(provider).parent)
    env["BIOGPT_CODEX_BRIDGE_KEY"] = bridge[1]
    bypass = ",".join(
        filter(None, [env.get("NO_PROXY") or env.get("no_proxy"), "127.0.0.1", "localhost"])
    )
    env["NO_PROXY"] = env["no_proxy"] = bypass
    args = [*_resolve_codex_command(provider)]
    # Explicit overrides keep unrelated account CLI settings out of the model
    # transport. Even a resumed thread is launched with the same restrictions.
    config = {
        **_NATIVE_SKILL_OVERRIDES,
        "features.shell_tool": False,
        "features.unified_exec": False,
        "features.apply_patch_freeform": False,
        "features.multi_agent": False,
        "features.apps": False,
        "features.hooks": False,
        "web_search": "disabled",
        "mcp_servers": {},
        "notify": [],
        "project_doc_max_bytes": 0,
    }
    config.update(
        {
            "model_provider": "biogpt",
            "model_providers.biogpt.name": "BioGPT Codex OAuth",
            "model_providers.biogpt.base_url": bridge[0],
            "model_providers.biogpt.env_key": "BIOGPT_CODEX_BRIDGE_KEY",
            "model_providers.biogpt.wire_api": "responses",
            "model_providers.biogpt.supports_websockets": False,
            # Pre-header retries belong to the bridge. Native SSE recovery is
            # allowed, but every new upstream request consumes the shared cap.
            "model_providers.biogpt.request_max_retries": 0,
            "model_providers.biogpt.stream_max_retries": policy.max_attempts - 1,
            "model_providers.biogpt.stream_idle_timeout_ms": max(1, int(policy.idle_seconds * 1000)),
        }
    )
    for key, value in config.items():
        encoded = "{}" if value == {} else json.dumps(value)
        args.extend(["-c", key + "=" + encoded])
    return subprocess.Popen(
        [*args, "app-server"],
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        start_new_session=os.name == "posix",
    )


class Rpc:
    def __init__(self, proc, timeout, cancel, *, budget=None):
        self.proc, self.events, self.sequence = (
            proc,
            iter(_frames(proc, timeout=timeout, cancel=cancel, label="Codex", budget=budget)),
            0,
        )

    def request(self, method, params):
        self.sequence += 1
        request_id = self.sequence
        _write(self.proc, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        for event in self.events:
            if event.get("id") == request_id and "method" not in event:
                if event.get("error"):
                    raise RuntimeError(
                        "Codex "
                        + method
                        + " failed: "
                        + str(event["error"].get("message", "unknown"))[:700]
                    )
                return event.get("result") or {}
            self.reject_native(event)
        raise RuntimeError("Codex exited before returning " + method)

    def reject_native(self, event):
        if event.get("method") and "id" in event:
            _write(
                self.proc,
                {
                    "jsonrpc": "2.0",
                    "id": event["id"],
                    "error": {
                        "code": -32601,
                        "message": "BioGPT executes tools; native tool access is disabled",
                    },
                },
            )
            raise RuntimeError("Unexpected native Codex tool request; no BioGPT tool was executed")
        if event.get("method") in {"item/started", "item/completed"}:
            item = (event.get("params") or {}).get("item") or {}
            if item.get("type") in {
                "commandExecution",
                "fileChange",
                "mcpToolCall",
                "dynamicToolCall",
                "collabToolCall",
            }:
                raise RuntimeError("Unexpected native Codex operation; request stopped")


def _inputs(messages):
    rows, images = [], []
    for message in messages:
        row = dict(message)
        if isinstance(row.get("content"), list):
            parts = []
            for part in row["content"]:
                if part.get("type") in {"text", "input_text"}:
                    parts.append(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    value = part.get("image_url") or {}
                    url = value if isinstance(value, str) else value.get("url")
                    if not str(url or "").startswith("data:image/"):
                        raise ValueError("Codex resume requires uploaded base64 images")
                    images.append({"type": "image", "url": url})
            row["content"] = "\n".join(parts)
        rows.append(row)
    return [{"type": "text", "text": json.dumps(rows, ensure_ascii=False)}, *images]


def complete(provider, kwargs):
    context = kwargs["_syrbiogpt_session"]
    model = str(kwargs.get("model") or "")
    messages = kwargs.get("messages") or []
    tools = kwargs.get("tools") or []
    cancel = kwargs.get("_syrbiogpt_cancel_event")
    progress = kwargs.get("_syrbiogpt_on_request_progress")
    budget = RequestBudget(RequestPolicy.from_options(kwargs), cancel=cancel, progress=progress)
    tool_format = CodexToolFormat(tools) if tools else None
    key = ["codex", str(_provider_auth_file(provider)), model, tools, FORMAT_VERSION]
    system = "\n\n".join(
        str(m.get("content") or "") for m in messages if m.get("role") in {"system", "developer"}
    )
    system += (
        "\nYou are BioGPT's model transport. The supplied JSON messages are the authoritative conversation. "
        "Answer only its latest pending turn. Never invoke native tools, read host files, or run commands. "
        "BioGPT runs every requested operation and supplies its real result in a later message. "
    )
    if tools:
        system += (
            INSTRUCTIONS + '\n'
            "Advertised BioGPT tools:\n" + json.dumps(tools, ensure_ascii=False)
        )
    with (
        session_cursor(key, context, messages, cancel=cancel) as cursor,
        monitored_request(kwargs, budget) as register,
        _process(provider, cursor, system, budget, model, cancel,
                 register) as (lease, resource),
    ):
        proc = resource.proc
        try:
            if callable(progress):
                progress(
                    {
                        "phase": "connecting",
                        "message": "Codex is resuming the bound conversation."
                        if cursor.resumed
                        else "Codex is starting a bound conversation.",
                    }
                )
            rpc = Rpc(proc, budget.policy.total_seconds, cancel, budget=budget)
            if not resource.initialized:
                rpc.request(
                    "initialize",
                    {
                        "clientInfo": {"name": "biogpt", "title": "BioGPT", "version": "1.0"},
                        "capabilities": {"experimentalApi": False},
                    },
                )
                _write(proc, {"jsonrpc": "2.0", "method": "initialized"})
                resource.initialized = True
            params = {
                "model": model,
                "cwd": str(cursor.workdir),
                "approvalPolicy": "never",
                "sandbox": "read-only",
                "baseInstructions": system,
            }
            if cursor.resumed:
                params.update(threadId=cursor.session_id)
            try:
                response = {"thread": {"id": cursor.session_id}} if lease.reused else rpc.request(
                    "thread/resume" if cursor.resumed else "thread/start", params
                )
            except RuntimeError as exc:
                if not cursor.resumed or not any(
                    word in str(exc).lower()
                    for word in ("not found", "no rollout", "does not exist", "failed to load")
                ):
                    raise
                params.pop("threadId", None)
                params.pop("excludeTurns", None)
                response = rpc.request("thread/start", params)
                cursor.delta = cursor.messages
            thread_id = response["thread"]["id"]
            cursor.bind_session(thread_id)
            turn = {"threadId": thread_id, "input": _inputs(cursor.delta)}
            if tools:
                turn["outputSchema"] = tool_format.schema
            rpc.request("turn/start", turn)
            text, final_text, usage = "", "", {}
            first_response = False
            for event in rpc.events:
                rpc.reject_native(event)
                method, params = event.get("method"), event.get("params") or {}
                if method == "item/agentMessage/delta":
                    fragment = str(params.get("delta") or "")
                    if fragment.strip():
                        if not first_response:
                            record_event("model.first_response", provider="codex")
                            first_response = True
                        budget.model_progress()
                    text += fragment
                    callback = kwargs.get("_syrbiogpt_on_text_delta")
                    if callable(callback):
                        callback(fragment, text)
                elif (
                    method == "item/completed"
                    and (params.get("item") or {}).get("type") == "agentMessage"
                ):
                    if str(params["item"].get("text") or "").strip():
                        budget.model_progress()
                    final_text = str(params["item"].get("text") or final_text)
                elif method == "thread/tokenUsage/updated":
                    usage = params.get("tokenUsage") or {}
                elif method == "error":
                    # App-server error notifications are not necessarily terminal.
                    # Killing its process on "Reconnecting... 1/5" prevents the
                    # built-in retry from ever completing. Keep the existing
                    # request deadline/cancellation active while it reconnects.
                    if params.get("willRetry") is True:
                        text, final_text = "", ""
                        if callable(progress):
                            progress(
                                {
                                    "phase": "reconnecting",
                                    "message": "Codex transport is reconnecting.",
                                }
                            )
                        continue
                    raise RuntimeError(
                        "Codex model request failed: "
                        + str((params.get("error") or {}).get("message") or "unknown")[:700]
                    )
                elif method == "turn/completed":
                    turn = params.get("turn") or {}
                    if turn.get("status") != "completed":
                        raise RuntimeError(
                            "Codex model turn "
                            + str(turn.get("status"))
                            + ": "
                            + str((turn.get("error") or {}).get("message") or "")[:700]
                        )
                    break
            else:
                raise RuntimeError("Codex exited without a complete model turn")
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Codex request cancelled")
            text = (final_text or text).strip()
            if not text:
                raise ToolProtocolError("Codex returned no final response")
            calls = None
            visible = text
            if tools:
                envelope = tool_format.parse(text)
                if envelope.get("tool"):
                    call_id = str(envelope.get("call_id") or "call_" + uuid.uuid4().hex)
                    arguments = json.dumps(envelope.get("args") or {}, ensure_ascii=False)
                    calls = [
                        NS(
                            id=call_id,
                            type="function",
                            function=NS(name=envelope["tool"], arguments=arguments),
                        )
                    ]
                    assistant = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {"name": envelope["tool"], "arguments": arguments},
                            }
                        ],
                    }
                    text = ""
                else:
                    text = visible = envelope["final"]
                    assistant = {"role": "assistant", "content": text}
            else:
                assistant = {"role": "assistant", "content": text}
            if proc.poll() is not None:
                raise RuntimeError("Codex transport exited before committing its response")
            cursor.commit(assistant, session_id=thread_id, visible_reply=visible, usage=usage)
            record_usage(usage)
            lease.retain(cursor_checkpoint(cursor))
            return NS(
                id=thread_id, choices=[NS(message=NS(content=text, tool_calls=calls))], usage=usage
            )
        except TimeoutError as exc:
            budget.report_timeout(exc)
            raise
        finally:
            # The lease alone owns process shutdown. It is retained only after
            # a fully parsed response and a committed durable cursor.
            pass
