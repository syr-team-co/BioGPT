"""Loopback-only model bridge preserving BioGPT's existing Codex OAuth route.

The native harness owns its resumable history; BioGPT owns credentials, proxy
selection and tool execution. Native tool definitions never reach the model.
"""

import hashlib
import hmac
import json
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import HTTPError as Urllib3HTTPError
from urllib3.exceptions import ReadTimeoutError as Urllib3ReadTimeout

from .model_request_budget import (
    ModelReplyTimeout,
    ModelTransportError,
    RequestBudget,
    RequestPolicy,
    SSEProgress,
)
from .network_proxy_service import build_requests_session
from .openai_codex_oauth_service import CodexOAuthChatClient, _provider_base_url
from .performance_trace import current_scope

log = logging.getLogger(__name__)


_NATIVE_CONTEXT_TAGS = {
    "developer": ("skills_instructions", "plugins_instructions", "recommended_plugins"),
    "user": ("skill", "plugin"),
}


def _without_native_capabilities(items):
    """Exclude CLI catalog replays and automatic $skill expansions on the wire.

    BioGPT sends its conversation as a JSON array, not as standalone XML
    blocks. Never rewrite the JSON, Specialist instructions, tool results or
    the CLI's permissions block, which may share a message with a catalog.
    """
    if not isinstance(items, list):
        return items
    result = []
    for item in items:
        if isinstance(item, dict) and item.get("type") == "message":
            tags = _NATIVE_CONTEXT_TAGS.get(item.get("role"))
            parts = item.get("content")
            if tags and isinstance(parts, list) and parts:
                kept = [part for part in parts if not _native_block(part, tags)]
                if not kept:
                    continue
                if len(kept) != len(parts):
                    item = {**item, "content": kept}
        result.append(item)
    return result


def _native_block(part, tags):
    if not isinstance(part, dict) or part.get("type") != "input_text":
        return False
    text = part.get("text")
    if not isinstance(text, str):
        return False
    text = text.strip()
    return any(text.startswith(f"<{tag}>") and text.endswith(f"</{tag}>") for tag in tags)


class BridgeEndpoint(tuple):
    def __new__(cls, url, token, bind_turn):
        value = super().__new__(cls, (url, token))
        value.bind_turn = bind_turn
        return value


def _prompt_cache_key(base_url, host_scope, model):
    """Opaque cache-affinity hint, never a conversation/authorization token.

    Enable this optional field only on the official Codex route; custom
    endpoints retain their previous request shape. The host's durable cursor
    owns its scope; native request keys and headers cannot select a different
    Run's affinity. Unsupported/legacy callers keep
    their original request shape. A hint does not guarantee a cache hit.
    """
    try:
        endpoint = urlsplit(base_url)
        official = (
            endpoint.scheme == "https"
            and endpoint.hostname == "chatgpt.com"
            and endpoint.port in (None, 443)
            and endpoint.path.rstrip("/") == "/backend-api/codex"
            and not any((endpoint.username, endpoint.password, endpoint.query, endpoint.fragment))
        )
    except (TypeError, ValueError):
        return None
    if not official or not isinstance(host_scope, str) or not 1 <= len(host_scope) <= 256:
        return None
    if not host_scope.isascii() or any(not (char.isalnum() or char in "._:-") for char in host_scope):
        return None
    if not isinstance(model, str) or not 1 <= len(model) <= 128:
        return None
    identity = json.dumps(["biogpt.codex-cache.v1", host_scope, model], separators=(",", ":"))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _stream_chunks(response):
    # iter_content(None) waits for EOF on non-chunked responses. A proxy may
    # dechunk SSE, so that would hide all progress until the model finishes and
    # make the native client reconnect. read1 returns currently available bytes
    # while preserving urllib3's decompression and response ownership.
    read = getattr(getattr(response, "raw", None), "read1", None)
    if callable(read):
        while True:
            chunk = read(64 * 1024, decode_content=True)
            if not chunk:
                return
            yield chunk
    else:
        yield from response.iter_content(chunk_size=1)


@contextmanager
def model_bridge(provider, *, model=None, cancel=None, register=None, timeout=180, budget=None,
                 host_scope=None):
    token = uuid.uuid4().hex
    responses, lock = [], threading.Lock()
    budget = budget or RequestBudget(RequestPolicy(idle_seconds=timeout), cancel=cancel)
    budget.arm()
    scope = current_scope() or uuid.uuid4().hex
    turn = {"budget": budget, "register": register}
    def bind_turn(*, budget, cancel=None, register=None):
        budget.arm()
        with lock:
            turn.update(budget=budget, register=register)
    closed, upstream_lock = threading.Event(), threading.Lock()
    client = CodexOAuthChatClient(provider)
    base_url = _provider_base_url(provider)
    url = base_url + "/responses"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            with lock:
                budget, register = turn["budget"], turn["register"]
            if self.path != "/v1/responses" or not hmac.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + token
            ):
                self.send_error(403)
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 64 * 1024 * 1024:
                self.send_error(413)
                return
            started, received, headers_sent = time.monotonic(), 0, False
            acquired = False
            try:
                request = json.loads(self.rfile.read(length))
                if model and request.get("model") != model:
                    self.send_error(403, "Native helper cannot change the selected BioGPT model")
                    return
                budget.check()
                body = {
                    key: request[key]
                    for key in ("model", "instructions", "input", "reasoning", "include", "text")
                    if key in request
                }
                if "input" in body:
                    body["input"] = _without_native_capabilities(body["input"])
                body.update(store=False, stream=True)
                cache_key = _prompt_cache_key(base_url, host_scope, model or request.get("model"))
                if cache_key is not None:
                    body["prompt_cache_key"] = cache_key
                # Do not forward native tools/tool_choice, host identity headers,
                # or unsupported CLI-only parameters. Function requests are JSON
                # in the assistant reply and execute only in BioGPT's router.
                # A retried local HTTP request must not overlap its predecessor
                # and silently multiply upstream generations/attempt counters.
                while not acquired:
                    budget.check()
                    if closed.is_set():
                        return
                    acquired = upstream_lock.acquire(timeout=0.1)
                while not closed.is_set():
                    budget.begin_attempt()
                    try:
                        try:
                            headers = dict(client._headers())
                            if cache_key is not None:
                                # The official Codex Responses transport uses
                                # session-id for cache affinity. Derive it from
                                # our durable host scope, never native headers;
                                # authorization/account selection stay intact.
                                headers["session-id"] = cache_key
                        except (RuntimeError, ValueError, OSError) as exc:
                            raise ModelTransportError(
                                "Codex authentication unavailable. Check the provider login; "
                                "existing Tool Calls are retained. Not retried."
                            ) from exc
                        from .model_http_pool import cancellable_requests_session
                        with cancellable_requests_session(url, scope=scope, configuration=(provider, headers),
                                                          register_cancel=register) as session:
                            with session.post(
                                url,
                                headers=headers,
                                json=body,
                                stream=True,
                                timeout=(
                                    min(budget.policy.connect_seconds, budget.remaining()),
                                    min(budget.policy.idle_seconds, budget.remaining()),
                                ),
                            ) as response:
                                from .cancellable_request import close_response

                                with lock:
                                    responses.append(response)
                                status = response.status_code
                                if status in {408, 429} or status >= 500:
                                    budget.retrying(f"temporary upstream HTTP {status}")
                                elif status >= 400:
                                    detail = (
                                        "authentication rejected"
                                        if status in {401, 403}
                                        else "request rejected"
                                    )
                                    try:
                                        _dbg = {
                                            "status": status,
                                            "upstream_body": response.text[:2000],
                                            "request_keys": {k: len(json.dumps(v)) for k, v in body.items()},
                                            "request_head": json.dumps(body, ensure_ascii=False)[:3000],
                                        }
                                        logging.getLogger(__name__).warning("[CodexBridge] upstream 4xx diagnostic: %s", json.dumps(_dbg, ensure_ascii=False)[:6000])
                                    except Exception:
                                        pass
                                    error = ModelTransportError(
                                        f"Codex model {detail}: HTTP {status}. Not retried. "
                                        "Check the provider login/settings; existing Tool Calls are retained."
                                    )
                                    budget.fail(error)
                                    self.send_error(status, str(error))
                                    return
                                else:
                                    budget.connected()
                                    observer = SSEProgress(budget)
                                    self.send_response(status)
                                    self.send_header(
                                        "Content-Type",
                                        response.headers.get("Content-Type", "text/event-stream"),
                                    )
                                    self.send_header("Connection", "close")
                                    self.end_headers()
                                    headers_sent = True
                                    log.info(
                                        "Codex upstream status=%s attempt=%s/%s",
                                        status,
                                        budget.attempts,
                                        budget.policy.max_attempts,
                                    )
                                    for chunk in _stream_chunks(response):
                                        budget.check()
                                        if closed.is_set():
                                            return
                                        if chunk:
                                            observer.feed(chunk)
                                            if not received:
                                                log.info(
                                                    "Codex upstream first_byte_ms=%d",
                                                    int((time.monotonic() - started) * 1000),
                                                )
                                            received += len(chunk)
                                            self.wfile.write(chunk)
                                            self.wfile.flush()
                                            if observer.completed:
                                                return
                                    if not observer.completed:
                                        budget.retrying("response stream ended before completion")
                                    # Once any SSE was forwarded, never concatenate
                                    # a second response into it. The native client
                                    # handles stream recovery under this SAME budget.
                                    return
                    except (requests.RequestException, Urllib3HTTPError) as exc:
                        if closed.is_set():
                            return
                        if isinstance(exc, (requests.ReadTimeout, Urllib3ReadTimeout)):
                            # ReadTimeout proves connection establishment but
                            # stalled headers/body, not a failed TCP connection.
                            raise ModelReplyTimeout(
                                f"Codex model reply stalled: no meaningful progress for "
                                f"{budget.policy.idle_seconds:g}s. Existing Tool Calls are retained."
                            ) from exc
                        reason = (
                            "connection timed out"
                            if isinstance(exc, requests.ConnectTimeout)
                            else "TLS connection failed"
                            if isinstance(exc, requests.exceptions.SSLError)
                            else "network connection failed"
                        )
                        log.warning(
                            "Codex upstream interrupted error_type=%s attempt=%s bytes=%s",
                            type(exc).__name__,
                            budget.attempts,
                            received,
                        )
                        budget.retrying(reason)
                        if headers_sent:
                            return
                    budget.wait_before_retry()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (TimeoutError, ModelTransportError, InterruptedError) as exc:
                budget.fail(exc)
                if not headers_sent:
                    try:
                        self.send_error(504 if isinstance(exc, TimeoutError) else 502, str(exc))
                    except OSError:
                        pass
                self.close_connection = True
            except Exception as exc:
                # No exception dump: it may carry credential-bearing HTTP data.
                log.warning(
                    "Codex upstream interrupted error_type=%s bytes=%d elapsed_ms=%d",
                    type(exc).__name__,
                    received,
                    int((time.monotonic() - started) * 1000),
                )
                budget.fail(
                    ModelTransportError("Codex model transport failed: " + type(exc).__name__)
                )
                if not headers_sent:
                    try:
                        self.send_error(502, "BioGPT model transport failed")
                    except OSError:
                        pass
                self.close_connection = True
            finally:
                if acquired:
                    upstream_lock.release()
                with lock:
                    responses[:] = [response for response in responses
                                    if not getattr(getattr(response, "raw", None), "closed", True)]
                log.info(
                    "Codex upstream closed bytes=%d elapsed_ms=%d",
                    received,
                    int((time.monotonic() - started) * 1000),
                )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
    )
    thread.start()
    try:
        yield BridgeEndpoint("http://127.0.0.1:" + str(server.server_port) + "/v1", token, bind_turn)
    finally:
        from .cancellable_request import close_response

        closed.set()
        with lock:
            pending = list(responses)
        for response in pending:
            try:
                close_response(response)
            except OSError:
                pass
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
