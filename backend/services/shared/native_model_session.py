"""Private, cross-process resume cursors. BioGPT remains the transcript authority.

Only hashes, opaque CLI ids and cache ownership metadata are persisted here.
A cancelled/uncertain model turn invalidates its cursor; it never authorizes
replaying a BioGPT tool.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "instance" / "native_model_sessions"


def work_root():
    return Path(tempfile.gettempdir()) / "biogpt-native-work"


def finish_turn(proc):
    """Let the CLI flush its saved conversation before accepting a resume cursor."""
    try:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        return proc.wait(timeout=2) == 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def normalized(message):
    value = {
        k: message[k] for k in ("role", "content", "tool_calls", "tool_call_id") if k in message
    }
    # SDKs represent a tool-only assistant turn as missing, null or empty
    # content. These are the same message, not an edit to the host history.
    # Do not normalize nonempty text, tool arguments/results or image content.
    if value.get("role") == "assistant" and value.get("tool_calls") and value.get("content") in (None, ""):
        value["content"] = ""
    return value


def history(messages):
    return [normalized(m) for m in messages if m.get("role") not in {"system", "developer"}]


@contextmanager
def session_lock(key, *, wait=True, cancel=None):
    """Durable lock stripes, shared by requests and cache collection.

    Never unlink a lock inode: a waiter might still hold it open. 4096 stripes
    bound lock-file growth while permitting removal of the per-scope cache.
    A hash collision only serializes requests; it cannot mix their contexts.
    """
    locks = ROOT / ".locks"
    if ROOT.resolve() != ROOT.absolute() or locks.is_symlink():
        raise ValueError("Native cursor locks cannot use symlinked paths")
    locks.mkdir(parents=True, exist_ok=True)
    lock_path = locks / (key[:3] + ".lock")
    if lock_path.is_symlink():
        raise ValueError("Native cursor lock cannot be a symlink")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
        else:
            import fcntl
        acquired = False
        deadline = time.monotonic() + 180
        try:
            while not acquired:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError(
                        "Native model request cancelled while waiting for its session"
                    )
                try:
                    lock.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except (OSError, BlockingIOError):
                    if not wait:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "Another request is still using this native model session"
                        )
                    time.sleep(0.1)
            yield acquired
        finally:
            if acquired:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@contextmanager
def session_cursor(provider_key, context, messages, *, cancel=None):
    """Serialize one host conversation and rebuild if its history was rewritten."""
    scope = context.get("scope")
    if not scope:
        raise ValueError("A bound BioGPT session scope is required for native resume")
    root = ROOT / digest([provider_key, scope])
    with session_lock(root.name, cancel=cancel):
        root.mkdir(parents=True, exist_ok=True)
        path = root / "cursor.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        cursor = Cursor(root, path, state, context, messages, provider_key=provider_key)
        cursor.save({**state, "uncertain": True})
        try:
            yield cursor
        finally:
            # No native tools run here. Do not remove unexpected contents.
            try:
                cursor.workdir.rmdir()
            except OSError:
                pass


class Cursor:
    def __init__(self, root, path, state, context, messages, *, provider_key=None):
        self.root, self.path, self.context = root, path, context
        self.started = time.monotonic()
        # Keep native CLI discovery outside the repository/project tree. Only
        # the cursor is durable; both backend and runner use the same cwd name.
        self.workdir = work_root() / root.name
        self.workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.owned_sessions = list(state.get("native_sessions") or [])
        self.ownership = dict(state.get("ownership") or {})
        if isinstance(provider_key, list) and provider_key[0] in {"codex", "claude_code"}:
            home = Path(provider_key[1]).absolute()
            if provider_key[0] == "codex":
                home = home.parent
            self.ownership = {
                "provider": provider_key[0],
                "home": str(home),
                "workdir": str(self.workdir),
                "host": context.get("host") or {},
            }
        # Upgrade pre-cleanup cursors without losing their last native ID.
        if state.get("session_id") and not self.owned_sessions:
            self.owned_sessions.append(
                {"id": state["session_id"], "updated_at": state.get("updated_at", time.time())}
            )
        self.messages = history(messages)
        hashes = [digest(m) for m in self.messages]
        prior = state.get("expected", [])
        same_turn = str(context.get("turn_id") or "") == state.get("turn_id")
        self.delta = self.messages
        self.resumed = False
        if not state.get("uncertain") and state.get("session_id"):
            if prior and hashes[: len(prior)] == prior:
                self.delta = self.messages[len(prior) :]
                self.resumed = True
            elif (
                not same_turn
                and state.get("turn_base")
                and hashes[: len(state["turn_base"])] == state["turn_base"]
            ):
                # Visible Chat history omits internal Tool Calls. Validate its
                # old input prefix, then append only the newly visible suffix.
                self.delta = self.messages[len(state["turn_base"]) :]
                if self.delta and digest(self.delta[0]) == state.get("visible_reply"):
                    self.delta = self.delta[1:]
                self.resumed = True
        self.session_id = state["session_id"] if self.resumed else str(uuid.uuid4())
        self.turn_base = state.get("turn_base", hashes) if same_turn and self.resumed else hashes

    def save(self, value):
        value = {
            **value,
            "ownership": self.ownership,
            "native_sessions": self.owned_sessions,
            "touched_at": time.time(),
        }
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.path)

    def bind_session(self, session_id):
        """Track even a native thread whose first model request is cancelled."""
        self.session_id = session_id
        existing = next((s for s in self.owned_sessions if s.get("id") == session_id), None)
        if existing is None:
            self.owned_sessions.append({"id": session_id, "updated_at": time.time()})
        else:
            existing["updated_at"] = time.time()
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.save({**state, "session_id": session_id, "uncertain": True})

    def commit(self, assistant, *, session_id=None, visible_reply=None, usage=None):
        from .performance_trace import record_event
        record_event("native.delivery", resumed=self.resumed, messages_sent=len(self.delta),
                     context_messages=len(self.messages))
        self.bind_session(session_id or self.session_id)

        def tokens(value):
            if not isinstance(value, dict):
                return {}
            return {
                key: tokens(item) if isinstance(item, dict) else item
                for key, item in value.items()
                if isinstance(item, (int, float, dict))
                and ("token" in key.lower() or key in {"last", "total"})
            }

        self.save(
            {
                "session_id": session_id or self.session_id,
                "uncertain": False,
                "turn_id": str(self.context.get("turn_id") or ""),
                "turn_base": self.turn_base,
                "expected": [digest(m) for m in [*self.messages, normalized(assistant)]],
                "visible_reply": digest({"role": "assistant", "content": visible_reply})
                if visible_reply is not None
                else digest(normalized(assistant)),
                "last_delivery": {
                    "resumed": self.resumed,
                    "messages_sent": len(self.delta),
                    "context_messages": len(self.messages),
                    "elapsed_seconds": round(time.monotonic() - self.started, 3),
                    "usage": tokens(usage or {}),
                },
                "updated_at": time.time(),
            }
        )
