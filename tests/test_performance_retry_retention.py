import json
import os
import time

import pytest

from backend.services.shared import performance_trace as trace


@pytest.fixture
def output(tmp_path, monkeypatch):
    monkeypatch.setenv("BIOGPT_PERFORMANCE_DIR", str(tmp_path))
    monkeypatch.delenv("BIOGPT_PERFORMANCE_TRACE", raising=False)
    monkeypatch.setattr(trace, "_recovery_errors", {})
    monkeypatch.setattr(trace, "_last_collection", 0.)
    return tmp_path


def rows(output):
    return [json.loads(line) for path in output.glob("*.jsonl") for line in path.read_text().splitlines()]


def attempt(work=False, error=True):
    with trace.trace_scope("task_agent", "isolated-run", "private-project", persistent=True):
        if work:
            with trace.span("model.request"):
                trace.record_event("model.first_response")
        if error:
            raise RuntimeError("private error body must not be logged")


def test_no_work_scheduler_passes_produce_no_files(output):
    for _ in range(150):
        attempt(error=False)
    assert not list(output.iterdir())


def test_two_hundred_retries_do_not_evict_actual_run_trace(output):
    with pytest.raises(RuntimeError):
        attempt(work=True)
    original = rows(output)
    for _ in range(200):
        with pytest.raises(RuntimeError):
            attempt()
    assert rows(output) == original
    assert len(list(output.glob("*.jsonl"))) == 1
    assert next(iter(trace._recovery_errors.values()))["suppressed"] == 200
    assert "private error body" not in json.dumps(rows(output))


def test_recovery_errors_aggregate_once_per_minute_not_one_file_per_retry(output):
    for _ in range(4):
        with pytest.raises(RuntimeError):
            attempt()
    prior = next(iter(trace._recovery_errors.values()))
    prior["emitted"] -= 61
    with pytest.raises(RuntimeError):
        attempt()
    assert len(list(output.glob("*.jsonl"))) == 1
    ends = [e for e in rows(output) if e["event"] == "entry.finished"]
    assert len(ends) == 2 and ends[-1]["suppressed_attempts"] == 3
    assert all(e["actual_work"] is False for e in ends)
    from scripts.report_performance import summarize
    report = summarize(output)
    assert report["counts"]["suppressed_recovery_attempts"] == 3
    assert not report["phases"]


def test_real_recovery_preserves_first_events_in_same_file_with_new_attempt_id(output):
    with pytest.raises(RuntimeError):
        attempt(work=True)
    original = rows(output)
    attempt(work=True, error=False)
    current = rows(output)
    assert current[:len(original)] == original
    assert len({e["trace_id"] for e in current}) == 1
    assert len({e["attempt_id"] for e in current}) == 2
    assert not trace._recovery_errors


def test_active_run_is_not_collected_when_other_traces_fill_idle_budget(output):
    with trace.trace_scope("task_agent", "active", persistent=True):
        trace.record_event("model.first_response")
        active = next(output.glob("*.jsonl"))
        old = time.time() - 8 * 86400
        os.utime(active, (old, old))
        trace._collect(output)  # force below because the first append collected already
        trace._last_collection = 0.
        trace._collect(output)
        assert active.exists()


def test_file_size_limit_applies_across_attempts(output):
    for _ in range(3):
        with trace.trace_scope("task_agent", "bounded", persistent=True):
            for _ in range(400):
                trace.record_event("model.note", reason="x" * 160)
    assert len(list(output.glob("*.jsonl"))) == 1
    assert next(output.glob("*.jsonl")).stat().st_size <= 512 * 1024


def test_distinct_prework_error_is_not_suppressed(output):
    with pytest.raises(RuntimeError):
        attempt()
    with pytest.raises(ValueError):
        with trace.trace_scope("task_agent", "isolated-run", "private-project", persistent=True):
            raise ValueError("a different private failure")
    assert len([e for e in rows(output) if e["event"] == "entry.finished"]) == 2


def test_suppressed_retries_are_persisted_when_real_recovery_succeeds(output):
    for _ in range(5):
        with pytest.raises(RuntimeError):
            attempt()
    attempt(work=True, error=False)
    summaries = [e for e in rows(output) if e["event"] == "run.recovery_summary"]
    assert len(summaries) == 1 and summaries[0]["suppressed_attempts"] == 4
    assert not trace._recovery_errors
