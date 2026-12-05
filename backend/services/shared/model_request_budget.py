"""One model-turn budget shared by native RPC and every upstream retry.

This governs model transport only. No task/tool operation is executed or
replayed here. Heartbeats, CLI notifications and retry messages are not model
progress and cannot extend either the idle deadline or the absolute deadline.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass


class ModelTransportError(RuntimeError):
    pass


class ConnectionAttemptsExhausted(TimeoutError):
    pass


class ModelReplyTimeout(TimeoutError):
    pass


class ModelDeadlineExceeded(TimeoutError):
    pass


def _number(name, default):
    try:
        value = float(os.getenv(name, default))
        return max(0.01, value) if math.isfinite(value) else default
    except (ValueError, TypeError):
        return default


@dataclass(frozen=True)
class RequestPolicy:
    connect_seconds: float = 10
    idle_seconds: float = 180
    total_seconds: float = 900
    max_attempts: int = 30
    retry_wait_seconds: float = 30

    @classmethod
    def from_options(cls, options):
        # An explicit per-call timeout is an idle timeout, not the old single
        # wall-clock cutoff spanning setup + all retries + model generation.
        idle = options.get("timeout")
        if isinstance(idle, (tuple, list)):
            idle = idle[-1] if idle else None
        attempts = options.get("max_retries")
        total = options.get("_syrbiogpt_total_timeout_seconds")
        total = float(total) if total is not None else _number("CODEX_MODEL_TOTAL_TIMEOUT_SECONDS", 900)
        if not math.isfinite(total) or total <= 0:
            raise ValueError("A model request requires a finite positive total timeout")
        return cls(
            connect_seconds=_number("CODEX_MODEL_CONNECT_TIMEOUT_SECONDS", 10),
            idle_seconds=max(0.01, float(idle))
            if idle is not None
            else _number("CODEX_MODEL_IDLE_TIMEOUT_SECONDS", 180),
            total_seconds=total,
            max_attempts=max(1, int(attempts))
            if attempts is not None
            else max(1, int(_number("CODEX_MODEL_MAX_ATTEMPTS", 30))),
            retry_wait_seconds=_number("CODEX_MODEL_RETRY_WAIT_TIMEOUT_SECONDS", 30),
        )


class RequestBudget:
    def __init__(self, policy=None, *, cancel=None, progress=None, clock=None):
        self.policy = policy or RequestPolicy()
        self.cancel, self.callback = cancel, progress
        self.clock = clock or time.monotonic
        self.started = self.activity_at = self.clock()
        self.phase_at = self.started
        self.attempts = 0
        self.phase = "starting"
        self.error = None
        self.lock = threading.RLock()
        self._timeout_reported = False

    def arm(self):
        """Start after acquiring the host-session lock, before launching CLI."""
        with self.lock:
            if self.attempts:
                raise RuntimeError("Cannot reset an active model request budget")
            self.started = self.activity_at = self.clock()
            self.phase_at = self.started

    def notify(self, phase, message):
        if callable(self.callback):
            # Observers cannot alter request execution/retry semantics.
            try:
                self.callback(
                    {
                        "phase": phase,
                        "message": message,
                        "attempt": self.attempts,
                        "max_attempts": self.policy.max_attempts,
                        "elapsed_seconds": round(self.clock() - self.started, 1),
                    }
                )
            except Exception:
                pass

    def check(self):
        # Never invoke a caller/DB control predicate under the budget lock.
        # The independent watchdog must remain able to inspect its clock.
        if self.cancel is not None and self.cancel.is_set():
            raise InterruptedError("Codex model request cancelled")
        with self.lock:
            if self.error is not None:
                raise self.error
            error = self.deadline_error()
            if error is not None:
                raise error

    def deadline_error(self):
        """Clock/state only: safe from the watchdog, without user callbacks."""
        with self.lock:
            now = self.clock()
            if now - self.started >= self.policy.total_seconds:
                return ModelDeadlineExceeded(
                    f"Codex model request exceeded its {self.policy.total_seconds:g}s total limit; "
                    f"{self.attempts} upstream attempts. Existing Tool Calls are retained."
                )
            # The native client owns recovery after a forwarded partial SSE.
            # If it never reposts, no HTTP request exists to enforce a socket
            # timeout. Bound that handoff independently of the absolute cap.
            if self.phase == "retry_wait" and now - self.phase_at >= min(
                    self.policy.retry_wait_seconds, self.policy.idle_seconds):
                return ModelReplyTimeout(
                    "Codex retry handoff stalled: no next upstream request for "
                    f"{min(self.policy.retry_wait_seconds, self.policy.idle_seconds):g}s. "
                    "Existing Tool Calls are retained."
                )
            # Requests have their own connect timeout. Retry backoff is bounded
            # by the absolute deadline; it never consumes model idle time.
            idle_at = self.phase_at if self.phase == "connecting" else self.activity_at
            if self.phase != "retry_wait" and now - idle_at >= self.policy.idle_seconds:
                return ModelReplyTimeout(
                    f"Codex model reply stalled: no meaningful progress for "
                    f"{self.policy.idle_seconds:g}s. Existing Tool Calls are retained."
                )
        return None

    def report_timeout(self, error=None):
        from .performance_trace import record_event
        with self.lock:
            if self._timeout_reported:
                return
            self._timeout_reported = True
        info = self.diagnostics()
        info["error_type"] = type(error or self.error).__name__
        record_event("model.timeout", provider="codex", **info)
        logging.getLogger(__name__).warning(
            "Codex request timed out error_type=%s phase=%s attempts=%s elapsed_seconds=%s idle_seconds=%s total_seconds=%s",
            info["error_type"], info["phase"], info["attempts"], info["elapsed_seconds"],
            info["idle_limit_seconds"], info["total_limit_seconds"])

    @contextmanager
    def watchdog(self, on_timeout):
        """Independent of stdio, SSE, callback and socket iteration progress."""
        self.arm()
        stopped = threading.Event()
        context = copy_context()

        def watch():
            while not stopped.wait(0.05):
                error = self.deadline_error()
                if error is not None:
                    self.fail(error)
                    on_timeout(error)
                    return

        thread = threading.Thread(target=lambda: context.run(watch), daemon=True,
                                  name="codex-request-watchdog")
        thread.start()
        try:
            yield
        finally:
            stopped.set()
            thread.join(timeout=0.1)

    def fail(self, error):
        with self.lock:
            if self.error is None:
                self.error = error

    def remaining(self):
        self.check()
        return max(0.01, self.policy.total_seconds - (self.clock() - self.started))

    def begin_attempt(self):
        self.check()
        with self.lock:
            if self.attempts >= self.policy.max_attempts:
                self.error = ConnectionAttemptsExhausted(
                    f"Codex model connection/retry budget exhausted after {self.attempts}/"
                    f"{self.policy.max_attempts} upstream attempts. Existing Tool Calls are retained."
                )
                raise self.error
            self.attempts += 1
            self.phase = "connecting"
            self.phase_at = self.clock()
        self.notify(
            "connecting",
            f"Connecting to Codex ({self.attempts}/{self.policy.max_attempts}); "
            f"connection timeout {self.policy.connect_seconds:g}s.",
        )

    def connected(self):
        self.check()
        with self.lock:
            self.phase, self.activity_at = "waiting_response", self.clock()
            self.phase_at = self.activity_at
        self.notify("waiting_response", "Connected to Codex; waiting for model progress.")

    def model_progress(self):
        self.check()
        with self.lock:
            announce = self.phase != "streaming"
            self.phase, self.activity_at = "streaming", self.clock()
            self.phase_at = self.activity_at
        # One status transition, not one database/UI update per streamed token.
        # No model text or private reasoning is sent through this callback.
        if announce:
            self.notify("streaming", "Codex is generating a response.")

    def retrying(self, reason):
        self.check()
        with self.lock:
            if self.attempts >= self.policy.max_attempts:
                self.error = ConnectionAttemptsExhausted(
                    f"Codex model connection/retry budget exhausted after {self.attempts}/"
                    f"{self.policy.max_attempts} upstream attempts: {reason}. "
                    "Existing Tool Calls are retained."
                )
                raise self.error
            if self.phase != "retry_wait":
                self.phase_at = self.clock()
            self.phase = "retry_wait"
        self.notify(
            "retry_wait",
            f"Codex {reason}; retrying ({self.attempts + 1}/{self.policy.max_attempts}).",
        )

    def wait_before_retry(self):
        # Small bounded backoff, interruptible during Pause/Cancel.
        until = self.clock() + min(1.5 * self.attempts, 5, self.remaining())
        while self.clock() < until:
            self.check()
            time.sleep(min(0.1, max(0, until - self.clock())))

    def diagnostics(self):
        """Timing/state only; no input, output, credentials or private reasoning."""
        with self.lock:
            now = self.clock()
            return {"phase": self.phase, "attempts": self.attempts,
                    "max_attempts": self.policy.max_attempts,
                    "elapsed_seconds": round(now-self.started, 3),
                    "since_model_progress_seconds": round(now-self.activity_at, 3),
                    "phase_seconds": round(now-self.phase_at, 3),
                    "idle_limit_seconds": self.policy.idle_seconds,
                    "total_limit_seconds": self.policy.total_seconds}


class SSEProgress:
    """Incremental SSE observer. Forward original bytes; retain no transcript."""

    def __init__(self, budget):
        self.budget, self.buffer, self.completed = budget, b"", False

    def feed(self, chunk):
        self.buffer = (self.buffer + chunk).replace(b"\r\n", b"\n")
        while b"\n\n" in self.buffer:
            event, self.buffer = self.buffer.split(b"\n\n", 1)
            data = b"\n".join(
                line[5:].lstrip() for line in event.split(b"\n") if line.startswith(b"data:")
            )
            try:
                value = json.loads(data)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(value, dict):
                continue
            kind = str(value.get("type") or "")
            if kind == "response.completed":
                self.completed = True
                self.budget.model_progress()
            elif (
                kind.startswith("response.") and kind.endswith(".delta")
                and isinstance(value.get("delta"), str) and value["delta"].strip()
            ) or (
                kind in {"response.output_item.done", "response.output_text.done"}
                and (value.get("item") or value.get("text"))
            ):
                self.budget.model_progress()
        # Unexpected/malformed giant frames never become activity or an
        # unbounded in-memory transcript. The raw stream is still forwarded.
        if len(self.buffer) > 4 * 1024 * 1024:
            self.buffer = b""
