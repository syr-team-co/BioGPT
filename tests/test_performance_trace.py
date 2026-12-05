import json
from types import SimpleNamespace

import pytest

from backend.services.shared import performance_trace as trace
from backend.services.shared.cancellable_request import CancellableRequest


@pytest.fixture
def output(tmp_path, monkeypatch):
    monkeypatch.setenv("BIOGPT_PERFORMANCE_DIR", str(tmp_path))
    monkeypatch.delenv("BIOGPT_PERFORMANCE_TRACE", raising=False)
    return tmp_path


def rows(output):
    return [json.loads(line) for file in output.glob("*.jsonl") for line in file.read_text().splitlines()]


def test_content_free_nested_trace_and_usage(output):
    with trace.trace_scope("task_agent", "secret-run", "/private/project"):
        with trace.span("tool.execute", tool="read_file"):
            trace.record_event("ignored-content", prompt="secret prompt", args="private args", result="private result", api_key="credential")
            trace.record_usage({"input_tokens": 21, "cache_read_input_tokens": 100, "authorization": "secret"})
    events = rows(output)
    encoded = json.dumps(events)
    assert all(secret not in encoded for secret in ("secret-run", "/private/project", "secret prompt", "private args", "credential", "authorization"))
    assert any(e.get("input_tokens") == 21 for e in events)
    assert any(e["event"] == "tool.execute.finished" and e["elapsed_ms"] >= 0 for e in events)
    assert len({e["trace_id"] for e in events}) == 1


def test_nested_entry_does_not_split_run(output):
    with trace.trace_scope("task_agent", "run"):
        with trace.trace_scope("task_agent", "subcall"):
            trace.record_event("child")
    assert len(list(output.glob("*.jsonl"))) == 1


def test_trace_crosses_cancellable_thread(output):
    with trace.trace_scope("specialist_chat", "conversation"):
        request = CancellableRequest().start(lambda control: trace.record_event("model.response"))
        assert request.done.wait(2)
    assert any(e["event"] == "model.response" for e in rows(output))


def test_failure_is_recorded_without_exception_text(output):
    with pytest.raises(InterruptedError):
        with trace.trace_scope("task_agent", "run"):
            raise InterruptedError("secret details")
    assert rows(output)[-1]["status"] == "cancelled"
    assert "secret details" not in json.dumps(rows(output))


def test_unwritable_telemetry_does_not_fail_execution(output, monkeypatch):
    monkeypatch.setattr(trace.Path, "mkdir", lambda *a, **kw: (_ for _ in ()).throw(OSError("denied")))
    with trace.trace_scope("task_agent", "run"):
        trace.record_event("ok")


def test_disabled_and_unscoped_do_not_write(output, monkeypatch):
    trace.record_event("unscoped")
    monkeypatch.setenv("BIOGPT_PERFORMANCE_TRACE", "0")
    with trace.trace_scope("task_agent", "run"):
        trace.record_event("disabled")
    assert not list(output.iterdir())


def test_decorator_keeps_signature_and_excludes_message_text(output):
    @trace.traced_entry("task_agent")
    @trace.traced_span("model.request")
    def run(run_id, project_path, messages):
        return "done"
    assert run("run", "private", [{"role": "user", "content": "do not log this"}]) == "done"
    assert any(e.get("input_chars") == 15 for e in rows(output))
    assert "do not log this" not in json.dumps(rows(output))


def test_phase_report_uses_actual_completion_and_does_not_add_nested_spans(output):
    from scripts.report_performance import summarize
    with trace.trace_scope("specialist_chat", "conversation"):
        with trace.span("model.request"):
            trace.record_event("native.process", process_reused=True)
            trace.record_event("model.first_response")
            trace.record_usage({"input_tokens": 10, "cache_read_input_tokens": 20, "output_tokens": 5})
    report = summarize(output)
    assert report["trace_count"] == 1
    assert report["counts"]["native_reused_turns"] == 1
    assert report["tokens"]["input_tokens"] == 10
    assert {r["phase"] for r in report["phases"]} == {"entry", "model.request", "model.first_response"}
    assert summarize(output, entry="task_agent")["trace_count"] == 0
