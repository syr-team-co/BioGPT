"""Bounded model HTTP connections, with request-local cancellation ownership.

Only idle connections are reused. A concurrent/abandoned request never shares
its client with its successor, and cancelling a request never closes a pool or
another request's socket. No credential or prompt text is persisted/logged.
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import threading
import time
import uuid

import httpx
import requests

from .cancellable_request import close_response
from .network_proxy_service import get_effective_proxy

_request_owner = ContextVar("model_http_request_owner", default=None)


class _RequestOwner:
    def __init__(self, register):
        self.register = register
        self.lock = threading.RLock()
        self.active = True
        self.responses = []

    def received(self, response):
        with self.lock:
            if not self.active:
                response.close()
                return
            self.responses.append(response)
            if callable(self.register):
                self.register(lambda: self.cancel(response))

    def cancel(self, response):
        # Keep the lock until socket shutdown is finished: the lease must not
        # become reusable while a delayed cancellation callback still owns it.
        with self.lock:
            if self.active and not getattr(response, "is_closed", False):
                close_response(response)

    def finish(self):
        with self.lock:
            self.active = False
            for response in self.responses:
                response.close()
            self.responses.clear()


def _received_response(response, *args, **kwargs):
    owner = _request_owner.get()
    if owner is not None:
        owner.received(response)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _configuration(client):
    # Include billing/authentication and Azure tenant settings, not just URL.
    # Unknown adapters are isolated by object identity rather than guessing.
    fields = ("api_key", "base_url", "organization", "project", "api_version",
              "_api_version", "_azure_ad_token", "_azure_ad_token_provider", "default_headers")
    values = {name: getattr(client, name, None) for name in fields}
    values["type"] = type(client).__module__ + "." + type(client).__qualname__
    if not values["api_key"]:
        values["instance"] = id(client)
    return _digest(values)


@dataclass
class _Entry:
    client: httpx.Client
    scope: str
    used: float
    active: bool = False
    retired: bool = False


class ModelHTTPPool:
    def __init__(self, *, idle_seconds=120.0, max_entries=64, clock=time.monotonic, factory=None):
        self.idle_seconds, self.max_entries = float(idle_seconds), int(max_entries)
        self.clock, self.factory = clock, factory or self._create
        self.entries = {}
        self.lock = threading.RLock()

    @staticmethod
    def _create(proxy):
        # HTTP/1.1 makes socket cancellation request-local; do not multiplex a
        # cancelled response and an unrelated request over one HTTP/2 socket.
        return httpx.Client(proxy=proxy or None, trust_env=False, http2=False,
                            event_hooks={"response": [_received_response]})

    def reap(self):
        with self.lock:
            cutoff = self.clock() - self.idle_seconds
            for key, entry in list(self.entries.items()):
                if not entry.active and (entry.used <= cutoff or getattr(entry.client, "is_closed", False)):
                    self.entries.pop(key)
                    entry.client.close()

    def acquire(self, scope, configuration, proxy):
        scope = _digest(scope)
        key = (scope, configuration, _digest(proxy))
        with self.lock:
            self.reap()
            # Configuration changes retire this scope's old connection, but
            # never terminate an already executing request using that config.
            for prior, entry in list(self.entries.items()):
                if entry.scope == scope and prior != key:
                    self.entries.pop(prior)
                    entry.retired = True
                    if not entry.active:
                        entry.client.close()
            entry = self.entries.get(key)
            if entry and not entry.active:
                entry.active = True
                return key, entry, True
            if entry and entry.active:
                # Pause can abandon a transport before its thread unwinds.
                # Its retry receives a private client rather than its socket.
                return key, _Entry(self.factory(proxy), scope, self.clock(), True, True), False
            while len(self.entries) >= self.max_entries:
                idle = [(k, v) for k, v in self.entries.items() if not v.active]
                if not idle:
                    return key, _Entry(self.factory(proxy), scope, self.clock(), True, True), False
                oldest, removed = min(idle, key=lambda pair: pair[1].used)
                self.entries.pop(oldest)
                removed.client.close()
            entry = _Entry(self.factory(proxy), scope, self.clock(), True)
            self.entries[key] = entry
            return key, entry, False

    def release(self, key, entry):
        with self.lock:
            entry.active, entry.used = False, self.clock()
            if entry.retired or self.entries.get(key) is not entry:
                entry.client.close()

    def close(self):
        with self.lock:
            for entry in self.entries.values():
                entry.retired = True
                if not entry.active:
                    entry.client.close()
            self.entries.clear()


_pool = ModelHTTPPool()


def _requests_client(proxy):
    client = requests.Session()
    client.trust_env = False
    if proxy:
        client.proxies.update(http=proxy, https=proxy)
    client.hooks["response"].append(_received_response)
    return client


_requests_pool = ModelHTTPPool(factory=_requests_client)
_reaper_started = False
_reaper_lock = threading.Lock()


def _start_reaper():
    global _reaper_started
    with _reaper_lock:
        if _reaper_started:
            return
        _reaper_started = True
        def reap():
            while True:
                time.sleep(15)
                _pool.reap()
                _requests_pool.reap()
        threading.Thread(target=reap, daemon=True, name="model-http-idle-reaper").start()


@contextmanager
def cancellable_http_client(client, *, scope, register_cancel=None, timeout=None):
    """Yield an adapter clone backed by one exclusive, reusable HTTP lease.

    Keep this context open through streaming iteration, not just create(). A
    native CLI transport or test double without with_options remains unchanged.
    Scope must identify a Run or Chat conversation, never just a provider.
    """
    if not callable(getattr(client, "with_options", None)):
        yield client
        return
    target = str(getattr(client, "base_url", ""))
    proxy = get_effective_proxy(target)
    key, entry, reused = _pool.acquire(scope or uuid.uuid4().hex, _configuration(client), proxy)
    from .performance_trace import record_event
    record_event("http.client", reused=reused, pool="httpx")
    _start_reaper()
    owner = _RequestOwner(register_cancel)
    token = _request_owner.set(owner)
    try:
        yield client.with_options(http_client=entry.client, timeout=timeout or httpx.Timeout(180, connect=10))
    finally:
        try:
            owner.finish()
        finally:
            _request_owner.reset(token)
            _pool.release(key, entry)


@contextmanager
def cancellable_requests_session(target_url, *, scope, configuration=None, register_cancel=None):
    """Exclusive keepalive Session for the host-owned Codex upstream bridge.

    Configuration is hashed in memory; supply the provider identity/binding so
    distinct accounts never share a cookie jar or connection lease.
    """
    proxy = get_effective_proxy(str(target_url))
    key, entry, reused = _requests_pool.acquire(scope or uuid.uuid4().hex, _digest([str(target_url), configuration]), proxy)
    from .performance_trace import record_event
    record_event("http.client", reused=reused, pool="requests")
    _start_reaper()
    owner = _RequestOwner(register_cancel)
    token = _request_owner.set(owner)
    try:
        yield entry.client
    finally:
        try:
            owner.finish()
        finally:
            _request_owner.reset(token)
            _requests_pool.release(key, entry)


atexit.register(_pool.close)
atexit.register(_requests_pool.close)
