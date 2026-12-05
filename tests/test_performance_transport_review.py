"""Independent regressions for per-turn metrics and retained bridge controls."""

import json
import os
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

import pytest
from test_codex_model_bridge import _network_fixture, _post

from backend.services.shared import codex_model_bridge as bridge
from backend.services.shared import model_http_pool as pooling
from backend.services.shared import performance_trace as trace
from backend.services.shared.model_request_budget import RequestBudget, RequestPolicy


@pytest.fixture
def output(tmp_path, monkeypatch):
    monkeypatch.setenv("BIOGPT_PERFORMANCE_DIR", str(tmp_path))
    monkeypatch.delenv("BIOGPT_PERFORMANCE_TRACE", raising=False)
    monkeypatch.setattr(trace, "_last_collection", 0)
    return tmp_path


def rows(output):
    return [json.loads(line) for file in output.glob("*.jsonl") for line in file.read_text().splitlines()]


def test_codex_usage_counts_last_turn_only_not_cumulative_total(output):
    with trace.trace_scope("task_agent", "run"):
        trace.record_usage({
            "total": {"inputTokens": 999, "outputTokens": 800, "cachedInputTokens": 400},
            "last": {"inputTokens": 102, "outputTokens": 8, "cachedInputTokens": 40},
        })
    usage = [row for row in rows(output) if row["event"] == "model.usage"]
    assert len(usage) == 1
    assert usage[0]["input_tokens"] == 62
    assert usage[0]["cache_read_input_tokens"] == 40
    assert usage[0]["output_tokens"] == 8


def test_openai_usage_normalizes_cached_prompt_without_counting_it_twice(output):
    with trace.trace_scope("specialist_chat", "conversation"):
        trace.record_usage({"prompt_tokens": 100, "completion_tokens": 7,
                            "prompt_tokens_details": {"cached_tokens": 80}})
    usage = [row for row in rows(output) if row["event"] == "model.usage"]
    assert len(usage) == 1
    assert (usage[0]["input_tokens"], usage[0]["cache_read_input_tokens"], usage[0]["output_tokens"]) == (20, 80, 7)


def test_repeated_nested_spans_have_unique_ids_and_consistent_parent(output):
    with trace.trace_scope("task_agent", "run"):
        for _ in range(2):
            with trace.span("model.request"):
                with trace.span("native.start"):
                    pass
    events = rows(output)
    starts = {row["span_id"]: row for row in events if row["event"].endswith(".started")}
    ends = {row["span_id"]: row for row in events if row["event"].endswith(".finished")}
    assert len(starts) == len(ends) == 5
    assert set(starts) == set(ends)
    for sid, start in starts.items():
        assert start["parent_id"] == ends[sid]["parent_id"]
        assert start["event"].removesuffix(".started") == ends[sid]["event"].removesuffix(".finished")
    root = next(row["span_id"] for row in starts.values() if row["event"] == "entry.started")
    assert all(row["parent_id"] == root for row in starts.values() if row["event"] == "model.request.started")


def _owned_trace(root, *, modified):
    trace_id = uuid4().hex
    path = root / (trace_id + ".jsonl")
    path.write_text(json.dumps({"schema": "biogpt.performance.v1", "trace_id": trace_id}) + "\n")
    os.utime(path, (modified, modified))
    return path


def test_collector_preserves_unrelated_logs_uuid_files_and_symlink_targets(output):
    old = time.time() - 8 * 86400
    owned = _owned_trace(output, modified=old)
    unrelated = [output / "application.jsonl", output / (uuid4().hex + ".jsonl")]
    unrelated[0].write_text("application log content\n")
    unrelated[1].write_text(json.dumps({"schema": "another.application", "trace_id": unrelated[1].stem}) + "\n")
    for path in unrelated:
        os.utime(path, (old, old))
    link = output / (uuid4().hex + ".jsonl")
    try:
        link.symlink_to(unrelated[0])
    except OSError:
        link = None
    trace._collect(output)
    assert not owned.exists()
    assert all(path.exists() for path in unrelated)
    assert unrelated[0].read_text() == "application log content\n"
    assert link is None or link.is_symlink()


def test_collector_limit_counts_only_owned_trace_files(output):
    now = time.time()
    owned = [_owned_trace(output, modified=now - index) for index in range(129)]
    unrelated = [output / f"application-{index}.jsonl" for index in range(130)]
    for path in unrelated:
        path.write_text("unrelated\n")
    trace._collect(output)
    assert sum(path.exists() for path in owned) == 128
    assert all(path.exists() for path in unrelated)


def test_retained_bridge_rebinds_budget_cancel_and_callback_per_turn(monkeypatch):
    calls = _network_fixture(monkeypatch, [200, 200])
    original_network = pooling.cancellable_requests_session
    registrations = []

    @contextmanager
    def capture_network(url, **kwargs):
        registrations.append(kwargs.get("register_cancel"))
        with original_network(url, **kwargs) as network:
            yield network

    monkeypatch.setattr(pooling, "cancellable_requests_session", capture_network)
    old_stop, new_stop = threading.Event(), threading.Event()
    old_register, new_register = [], []
    first = RequestBudget(RequestPolicy(max_attempts=1), cancel=old_stop)
    second = RequestBudget(RequestPolicy(max_attempts=1), cancel=new_stop)
    with bridge.model_bridge({}, model="fixture", budget=first, register=old_register.append) as endpoint:
        assert _post(*endpoint)[0] == 200
        old_stop.set()
        endpoint.bind_turn(budget=second, cancel=new_stop, register=new_register.append)
        assert _post(*endpoint)[0] == 200
        assert len(calls) == 2 and first.attempts == second.attempts == 1
        assert registrations[0] == old_register.append
        assert registrations[1] == new_register.append
        # The exhausted first turn cannot block the second, and cancelling
        # this turn prevents a third upstream request instead of replaying it.
        new_stop.set()
        assert _post(*endpoint)[0] == 502
        assert len(calls) == 2
