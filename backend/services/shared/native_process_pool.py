"""Bounded, process-local leases for tool-free native model transports.

The durable native cursor remains authoritative. A retained process is only an
optimization: callers must match its cursor checkpoint and launch identity and
explicitly retain it after a completely successful model turn. No prompts,
credentials or tool receipts are stored by this pool.
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
import threading
import time


def cursor_checkpoint(cursor):
    """Detect another worker advancing a durable cursor while our CLI is idle."""
    from .native_model_session import digest
    value = json.loads(cursor.path.read_text(encoding="utf-8"))
    return digest({key: value.get(key) for key in (
        "session_id", "expected", "turn_id", "turn_base", "visible_reply"
    )})


@dataclass
class _Entry:
    value: object
    identity: str
    checkpoint: str
    close: object
    alive: object
    touched: float
    active: bool = False
    cancelled: bool = False
    retired: bool = False


class Lease:
    def __init__(self, pool, entry, reused):
        self.value, self.reused = entry.value, reused
        self._pool, self._entry, self._retained, self._finished = pool, entry, False, False

    def retain(self, checkpoint):
        self._entry.checkpoint = checkpoint
        self._retained = True

    def cancel(self):
        # A completed turn's callback must not kill the same PID after a later
        # request acquired it. Scope cancellation to this particular lease.
        with self._pool._lock:
            if self._finished:
                return
            self._entry.cancelled = True
            self._retained = False
        # Process termination/HTTP bridge shutdown can wait. It must not hold
        # the global pool lock and stall cancellation or turns in other scopes.
        self._pool._dispose(self._entry)


class NativeProcessPool:
    def __init__(self, *, ttl=None, capacity=None):
        self.ttl = max(1.0, float(ttl if ttl is not None else os.getenv("BIOGPT_NATIVE_PROCESS_IDLE_SECONDS", "120")))
        self.capacity = max(1, int(capacity if capacity is not None else os.getenv("BIOGPT_NATIVE_PROCESS_CAPACITY", "8")))
        self._entries, self._pending, self._lock = {}, {}, threading.RLock()
        self._reaper = None
        atexit.register(self.close)

    @staticmethod
    def _dispose(entry):
        try:
            entry.close(entry.value)
        except Exception:
            pass  # Shutdown must not mask the original request failure.

    def _start_reaper(self):
        if self._reaper is None:
            self._reaper = threading.Thread(target=self._reap, daemon=True, name="biogpt-native-idle-reaper")
            self._reaper.start()

    def _reap(self):
        while True:
            time.sleep(min(15.0, self.ttl / 2))
            self.reap()
            with self._lock:
                if not self._entries:
                    self._reaper = None
                    return

    def reap(self):
        with self._lock:
            stale = [key for key, entry in self._entries.items()
                     if not entry.active and (time.monotonic() - entry.touched >= self.ttl
                                              or not entry.alive(entry.value))]
            entries = [self._entries.pop(key) for key in stale]
        for entry in entries:
            self._dispose(entry)

    def discard_matching(self, predicate):
        # Only idle entries are eligible. Active request cancellation has its
        # own scoped callback and must never terminate an unrelated request.
        with self._lock:
            keys = [key for key, entry in self._entries.items() if not entry.active and predicate(key)]
            entries = [self._entries.pop(key) for key in keys]
        for entry in entries:
            self._dispose(entry)

    def retire_matching(self, predicate):
        """Retire a launch identity without aborting already in-flight work.

        Authentication changes must also tombstone active leases (including a
        slow process factory), otherwise their eventual success could put an
        old authenticated process back into the idle pool after logout.
        """
        dispose = []
        with self._lock:
            for key, entry in list(self._entries.items()):
                if predicate(key):
                    if entry.active:
                        entry.retired = True
                    else:
                        dispose.append(self._entries.pop(key))
            for pending in self._pending.values():
                if predicate(pending["key"]):
                    pending["retired"] = True
        for entry in dispose:
            self._dispose(entry)

    def close(self):
        with self._lock:
            entries, self._entries = list(self._entries.values()), {}
            for pending in self._pending.values():
                pending["retired"] = True
        for entry in entries:
            self._dispose(entry)

    @contextmanager
    def lease(self, key, identity, checkpoint, factory, *, close, alive):
        self.reap()
        dispose = []
        pending_token = None
        with self._lock:
            if any(pending["key"] == key for pending in self._pending.values()):
                raise RuntimeError("Native model scope is already active")
            entry = self._entries.get(key)
            if entry and entry.active:
                raise RuntimeError("Native model scope is already active")
            if entry and (entry.identity != identity or entry.checkpoint != checkpoint):
                dispose.append(self._entries.pop(key))
                entry = None
            reused = entry is not None
            if entry is not None:
                entry.active = True
            elif len(self._entries) >= self.capacity:
                idle = [(k, v) for k, v in self._entries.items() if not v.active]
                if idle:
                    old_key, _ = min(idle, key=lambda item: item[1].touched)
                    dispose.append(self._entries.pop(old_key))
            if entry is None:
                pending_token = object()
                self._pending[pending_token] = {"key": key, "retired": False}
        for old in dispose:
            self._dispose(old)
        if entry is None:
            try:
                entry = _Entry(factory(), identity, checkpoint, close, alive, time.monotonic(), True)
            except BaseException:
                with self._lock:
                    self._pending.pop(pending_token, None)
                raise
            with self._lock:
                entry.retired = self._pending.pop(pending_token)["retired"]
                # All slots can be busy in other scopes. Such a request remains
                # transient instead of growing the retained pool without bound.
                pooled = len(self._entries) < self.capacity
                if pooled:
                    self._entries[key] = entry
                    self._start_reaper()
        else:
            pooled = True
        lease = Lease(self, entry, reused)
        success = False
        try:
            yield lease
            success = True
        finally:
            with self._lock:
                lease._finished = True
                keep = (success and lease._retained and not entry.cancelled and not entry.retired and pooled
                        and self._entries.get(key) is entry and alive(entry.value))
                if keep:
                    entry.active, entry.touched = False, time.monotonic()
                elif self._entries.get(key) is entry:
                    self._entries.pop(key, None)
            if not keep:
                self._dispose(entry)


PROCESS_POOL = NativeProcessPool()
