import json
import threading

import pytest

from backend.services.shared.model_request_budget import (
    ConnectionAttemptsExhausted,
    ModelDeadlineExceeded,
    ModelReplyTimeout,
    ModelTransportError,
    RequestBudget,
    RequestPolicy,
    SSEProgress,
)


class Clock:
    value = 0

    def __call__(self):
        return self.value


def test_policy_defaults_and_separate_per_call_idle_timeout(monkeypatch):
    assert RequestPolicy.from_options({}) == RequestPolicy(10, 180, 900, 30)
    policy = RequestPolicy.from_options({"timeout": 42, "max_retries": 7})
    assert (
        policy.connect_seconds,
        policy.idle_seconds,
        policy.total_seconds,
        policy.max_attempts,
    ) == (10, 42, 900, 7)
    monkeypatch.setenv("CODEX_MODEL_MAX_ATTEMPTS", "invalid")
    monkeypatch.setenv("CODEX_MODEL_TOTAL_TIMEOUT_SECONDS", "nan")
    assert RequestPolicy.from_options({}).total_seconds == 900
    assert RequestPolicy.from_options({}).max_attempts == 30


def test_connect_retries_do_not_spend_reply_idle_budget_but_share_absolute_cap():
    clock = Clock()
    b = RequestBudget(clock=clock)
    for i in range(20):
        b.begin_attempt()
        clock.value += 10
        b.retrying("connection timed out")
    assert clock.value == 200  # Exceeds old whole-turn timeout, still recoverable.
    b.begin_attempt()
    b.connected()
    clock.value += 179
    b.check()
    clock.value += 2
    with pytest.raises(ModelReplyTimeout, match="no meaningful progress"):
        b.check()


def test_model_progress_extends_idle_not_absolute_deadline():
    clock = Clock()
    b = RequestBudget(clock=clock)
    b.begin_attempt()
    b.connected()
    for moment in (150, 300, 450, 600, 750, 899):
        clock.value = moment
        b.model_progress()
    clock.value = 900
    with pytest.raises(ModelDeadlineExceeded, match="900s total"):
        b.check()


def test_partial_stream_without_native_repost_has_bounded_retry_handoff():
    clock = Clock()
    b = RequestBudget(RequestPolicy(idle_seconds=180, retry_wait_seconds=30), clock=clock)
    b.begin_attempt();b.connected();b.model_progress();b.retrying("stream ended before completion")
    clock.value = 29
    b.check()
    clock.value = 30
    with pytest.raises(ModelReplyTimeout, match="retry handoff stalled"):
        b.check()
    assert b.diagnostics()["phase"] == "retry_wait" and b.diagnostics()["attempts"] == 1


def test_retry_notifications_cannot_extend_handoff_but_real_reposts_can():
    clock = Clock()
    b = RequestBudget(RequestPolicy(retry_wait_seconds=30), clock=clock)
    b.begin_attempt();b.connected();b.retrying("disconnected")
    clock.value = 20;b.retrying("native still reconnecting")
    clock.value = 30
    with pytest.raises(ModelReplyTimeout):b.check()
    b = RequestBudget(RequestPolicy(retry_wait_seconds=30), clock=clock)
    b.begin_attempt();b.connected();b.retrying("disconnected")
    clock.value = 45;b.begin_attempt();b.connected()
    clock.value = 220;b.check()
    assert b.attempts == 2


def test_single_attempt_cap_including_native_reposts_and_exhaustion_is_sticky():
    messages = []
    b = RequestBudget(RequestPolicy(max_attempts=3), progress=messages.append)
    for _ in range(2):
        b.begin_attempt()
        b.retrying("network connection failed")
    b.begin_attempt()
    with pytest.raises(ConnectionAttemptsExhausted, match="3/3"):
        b.retrying("connection timed out")
    for _ in range(10):  # Further native retries cannot reset the counter.
        with pytest.raises(ConnectionAttemptsExhausted):
            b.begin_attempt()
    assert b.attempts == 3
    assert any(m["phase"] == "connecting" and "3/3" in m["message"] for m in messages)


def test_observer_exception_cannot_change_request_execution():
    def broken(_):
        raise RuntimeError("UI disconnected")

    b = RequestBudget(progress=broken)
    b.begin_attempt()
    b.connected()
    b.check()


def test_cancel_interrupts_backoff_and_auth_errors_are_terminal():
    stop = threading.Event()
    b = RequestBudget(cancel=stop)
    b.begin_attempt()
    b.retrying("connection timed out")
    stop.set()
    with pytest.raises(InterruptedError):
        b.wait_before_retry()
    b = RequestBudget()
    b.fail(ModelTransportError("authentication rejected: HTTP 401. Not retried."))
    with pytest.raises(ModelTransportError, match="HTTP 401"):
        b.begin_attempt()
    assert b.attempts == 0


def test_sse_comments_heartbeat_and_lifecycle_notifications_do_not_refresh_idle():
    clock = Clock()
    b = RequestBudget(clock=clock)
    b.begin_attempt()
    b.connected()
    observer = SSEProgress(b)
    for value in ("response.created", "response.in_progress", "ping"):
        clock.value += 50
        observer.feed(
            b": heartbeat\n\n" + b"data: " + json.dumps({"type": value}).encode() + b"\n\n"
        )
        b.check()
    clock.value = 181
    with pytest.raises(ModelReplyTimeout):
        b.check()


@pytest.mark.parametrize(
    "kind",
    [
        "response.output_text.delta",
        "response.reasoning_summary_text.delta",
        "response.function_call_arguments.delta",
    ],
)
def test_split_sse_model_deltas_are_progress_including_crlf(kind):
    clock = Clock()
    b = RequestBudget(clock=clock)
    b.begin_attempt()
    b.connected()
    observer = SSEProgress(b)
    for t in (150, 300, 450):
        clock.value = t
        event = b"data: " + json.dumps({"type": kind, "delta": "x"}).encode() + b"\r\n\r\n"
        for byte in event:
            observer.feed(bytes([byte]))
        b.check()
    observer.feed(b'data: {"type":"response.completed"}\n\n')
    assert observer.completed
    assert b.activity_at == 450


def test_scope_lock_wait_is_excluded_by_arming_budget_after_acquisition():
    clock = Clock()
    b = RequestBudget(clock=clock)
    clock.value = 200
    b.arm()
    b.check()
    assert b.started == 200


def test_sse_observer_bounds_malformed_buffers():
    b = RequestBudget()
    observer = SSEProgress(b)
    observer.feed(b"data: " + b"x" * (5 * 1024 * 1024))
    assert observer.buffer == b"" and not observer.completed


def test_whitespace_deltas_do_not_keep_a_stalled_model_alive():
    clock = Clock()
    budget = RequestBudget(clock=clock)
    budget.begin_attempt();budget.connected()
    observer = SSEProgress(budget)
    for moment in (50,100,150):
        clock.value = moment
        observer.feed(b'data: {"type":"response.output_text.delta","delta":"  \\n"}\n\n')
    clock.value = 181
    with pytest.raises(ModelReplyTimeout):
        budget.check()


def test_first_meaningful_delta_changes_status_once_per_attempt_without_heartbeat_flood():
    clock, updates = Clock(), []
    budget = RequestBudget(clock=clock, progress=updates.append)
    budget.begin_attempt()
    budget.connected()
    observer = SSEProgress(budget)
    observer.feed(b': heartbeat\n\ndata: {"type":"response.created"}\n\n')
    assert updates[-1]['phase'] == 'waiting_response'
    clock.value = 5
    for _ in range(100):
        observer.feed(b'data: {"type":"response.output_text.delta","delta":"x"}\n\n')
    assert [u['phase'] for u in updates] == ['connecting', 'waiting_response', 'streaming']
    assert updates[-1]['elapsed_seconds'] == 5
    budget.retrying('connection lost')
    budget.begin_attempt()
    budget.connected()
    budget.model_progress()
    assert len([u for u in updates if u['phase'] == 'streaming']) == 2
