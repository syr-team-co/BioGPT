"""Bounded, content-free performance traces outside project/result folders.

Scopes are hashed, not persisted as paths; prompts, tool arguments/results and
credentials are never recorded. Telemetry must never authorize or fail a Run.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[3] / "instance" / "performance"
_trace = ContextVar("biogpt_performance_trace", default=None)
_parent = ContextVar("biogpt_performance_parent", default=None)
_lock = threading.RLock()
_last_collection = 0.0
_recovery_errors = {}
_active_traces = {}
_FIELDS = {"model", "provider", "tool", "phase", "status", "error_type", "entry",
           "resumed", "process_reused", "messages_sent", "context_messages",
           "input_chars", "message_count", "output_chars", "file_count", "bytes",
           "attempt", "max_attempts", "exit_code", "elapsed_ms", "first_response_ms", "review_status",
           "input_tokens", "output_tokens", "cache_read_input_tokens",
           "cache_creation_input_tokens", "native_pid", "reason", "reused", "pool", "span_id", "parent_id", "suppressed_attempts",
           "attempts", "elapsed_seconds", "since_model_progress_seconds", "phase_seconds",
           "idle_limit_seconds", "total_limit_seconds"}


def current_scope():
    value = _trace.get()
    return value["scope_hash"] if value else ""


def record_usage(usage):
    if hasattr(usage, "model_dump"):
        usage = usage.model_dump()
    if not isinstance(usage, dict):
        return
    if isinstance(usage.get("last"), dict):
        return record_usage(usage["last"])
    # Never add a cumulative session total to individual turn usage.
    aliases = {"inputTokens": "input_tokens", "outputTokens": "output_tokens",
               "cachedInputTokens": "cache_read_input_tokens"}
    values = {aliases.get(key, key): value for key, value in usage.items()
              if isinstance(value, (int, float))}
    if "prompt_tokens" in values:
        # Some providers (e.g. Moonshot) send "cached_tokens": null.
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        cached = cached if isinstance(cached, (int, float)) and not isinstance(cached, bool) else 0
        values.update(input_tokens=max(0, values["prompt_tokens"] - cached),
                      cache_read_input_tokens=cached, output_tokens=values.get("completion_tokens", 0))
    elif "inputTokens" in usage:
        values["input_tokens"] = max(0, values["input_tokens"] - values.get("cache_read_input_tokens", 0))
    fields = {key: value for key, value in values.items() if key in _FIELDS}
    if fields:
        record_event("model.usage", **fields)


def _fields(fields):
    return {key: value[:160] if isinstance(value, str) else value
            for key, value in fields.items() if key in _FIELDS
            and isinstance(value, (str, bool, int, float))}


def _collect(root):
    global _last_collection
    now = time.time()
    if now - _last_collection < 60:
        return
    _last_collection = now
    owned = []
    for path in root.glob("*.jsonl"):
        # A configured telemetry directory may contain unrelated application
        # logs. Only our UUID-named, matching-schema traces are collectible.
        # Do not follow symlinks or read an unbounded user/application log.
        if (len(path.stem) != 32 or any(char not in "0123456789abcdef" for char in path.stem)
                or path.is_symlink() or not path.is_file()):
            continue
        try:
            with path.open("r", encoding="utf-8") as handle:
                first = handle.readline(8193)
            if len(first) > 8192:
                continue
            header = json.loads(first)
            if (not isinstance(header, dict) or header.get("schema") != "biogpt.performance.v1"
                    or header.get("trace_id") != path.stem):
                continue
            owned.append((path.stat().st_mtime, path))
        except (OSError, UnicodeError, ValueError):
            continue
    for index, (modified, path) in enumerate(sorted(owned, key=lambda row: row[0], reverse=True)):
        if path.stem not in _active_traces and (index >= 128 or now - modified > 7 * 86400):
            path.unlink(missing_ok=True)


def _write_events(state, events):
    """Best-effort bounded append; retries share a Run file, not a new trace."""
    try:
        with _lock:
            root = Path(os.getenv("BIOGPT_PERFORMANCE_DIR", str(ROOT)))
            root.mkdir(parents=True, exist_ok=True)
            _collect(root)
            target = root / (state["id"] + ".jsonl")
            if target.is_symlink():
                return
            size = target.stat().st_size if target.exists() else 0
            with target.open("a", encoding="utf-8") as handle:
                for row in events:
                    line = json.dumps(row, ensure_ascii=True, allow_nan=False) + "\n"
                    if size + len(line) > 512 * 1024:
                        break
                    handle.write(line)
                    size += len(line)
    except Exception:
        logging.getLogger(__name__).debug("Performance trace unavailable", exc_info=False)


def record_event(name, **fields):
    state = _trace.get()
    if state is None:
        return
    try:
        row = {"schema": "biogpt.performance.v1", "trace_id": state["id"], "attempt_id": state["attempt_id"],
               "scope_hash": state["scope_hash"], "entry": state["entry"],
               "event": name, "parent_id": _parent.get(), "time": time.time(),
               "offset_ms": round((time.monotonic() - state["started"]) * 1000, 3),
               **_fields(fields)}
        if name == "entry.finished":
            row["actual_work"] = state["work"] or not state["persistent"]
        if state["persistent"] and not state["work"]:
            # Lock contention, scheduler polls and pre-work recovery errors
            # are not new executions. Hold their two entry rows until outcome.
            state["pending"].append(row)
            if name in {"entry.started", "entry.finished"}:
                return
            state["work"] = True
            with _lock:
                prior = _recovery_errors.get(state["id"])
                suppressed = prior["suppressed"] if prior else 0
                if suppressed:
                    prior["suppressed"] = 0
                    summary = {key: row[key] for key in ("schema", "trace_id", "attempt_id", "scope_hash", "entry", "parent_id", "time", "offset_ms")}
                    summary.update(event="run.recovery_summary", suppressed_attempts=suppressed)
                    state["pending"].insert(len(state["pending"]) - 1, summary)
            _write_events(state, state["pending"])
            state["pending"].clear()
        else:
            _write_events(state, [row])
    except Exception:
        logging.getLogger(__name__).debug("Performance trace unavailable", exc_info=False)


@contextmanager
def span(name, **fields):
    started = time.monotonic()
    span_id = uuid.uuid4().hex
    parent_id = _parent.get()
    record_event(name + ".started", **fields, span_id=span_id, parent_id=parent_id or "")
    token = _parent.set(span_id)
    try:
        yield
    except BaseException as exc:
        record_event(name + ".finished", **fields, span_id=span_id, parent_id=parent_id or "", status="cancelled" if isinstance(exc, InterruptedError) else "error",
                     error_type=type(exc).__name__, elapsed_ms=round((time.monotonic() - started) * 1000, 3))
        raise
    else:
        record_event(name + ".finished", **fields, span_id=span_id, parent_id=parent_id or "", status="ok",
                     elapsed_ms=round((time.monotonic() - started) * 1000, 3))
    finally:
        _parent.reset(token)


@contextmanager
def trace_scope(entry, scope, project_path="", *, persistent=False):
    if _trace.get() is not None or os.getenv("BIOGPT_PERFORMANCE_TRACE", "1") == "0":
        yield
        return
    digest = hashlib.sha256(json.dumps([str(project_path), str(scope)], ensure_ascii=True).encode()).hexdigest()
    identity = hashlib.sha256((entry + digest).encode()).hexdigest()[:32] if persistent else uuid.uuid4().hex
    state = {"id": identity, "scope_hash": digest, "entry": entry, "attempt_id": uuid.uuid4().hex,
             "started": time.monotonic(), "persistent": persistent, "work": False, "pending": []}
    token = _trace.set(state)
    with _lock:
        _active_traces[identity] = _active_traces.get(identity, 0) + 1
    try:
        with span("entry", entry=entry):
            yield
    except BaseException as exc:
        if persistent:
            # Fingerprint only type + code location, never exception contents.
            frame = exc.__traceback__
            while frame and frame.tb_next:
                frame = frame.tb_next
            fingerprint = (type(exc).__name__, frame.tb_frame.f_code.co_filename if frame else "", frame.tb_lineno if frame else 0)
            with _lock:
                prior = _recovery_errors.get(identity)
                repeated = prior and prior["fingerprint"] == fingerprint and time.monotonic() - prior["emitted"] < 60
                if not state["work"] and repeated:
                    prior["suppressed"] += 1
                else:
                    count = prior["suppressed"] if prior else 0
                    if state["pending"] and count:
                        state["pending"][-1]["suppressed_attempts"] = count
                    _write_events(state, state["pending"])
                    _recovery_errors[identity] = {"fingerprint": fingerprint, "emitted": time.monotonic(), "suppressed": 0}
                    if len(_recovery_errors) > 256:
                        _recovery_errors.pop(next(iter(_recovery_errors)))
        raise
    else:
        if persistent:
            # No-work successful scheduler passes intentionally produce no
            # entries and cannot evict a real Run's evidence.
            if state["work"]:
                with _lock:
                    _recovery_errors.pop(identity, None)
    finally:
        with _lock:
            _active_traces[identity] -= 1
            if not _active_traces[identity]:
                _active_traces.pop(identity)
        _trace.reset(token)


def traced_entry(entry, scope="run_id", project="project_path", *, persistent=False):
    def decorate(function):
        signature = inspect.signature(function)
        @wraps(function)
        def wrapped(*args, **kwargs):
            values = signature.bind_partial(*args, **kwargs).arguments
            identity = scope(values) if callable(scope) else values.get(scope, "")
            with trace_scope(entry, identity, values.get(project, ""), persistent=persistent):
                return function(*args, **kwargs)
        return wrapped
    return decorate


def traced_span(name):
    def decorate(function):
        signature = inspect.signature(function)
        @wraps(function)
        def wrapped(*args, **kwargs):
            values = signature.bind_partial(*args, **kwargs).arguments
            options = values.get("kwargs") or values
            messages = options.get("messages") or []
            fields = {"model": options.get("model") or values.get("model_name") or getattr(values.get("self"), "model", ""), "tool": values.get("name", values.get("tool_name", "")),
                      "message_count": len(messages),
                      "input_chars": sum(len(m.get("content", "")) for m in messages if isinstance(m.get("content"), str))}
            with span(name, **fields):
                return function(*args, **kwargs)
        return wrapped
    return decorate
