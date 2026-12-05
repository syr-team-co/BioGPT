"""One clock watchdog/cancellation boundary for native and legacy Codex paths."""
from contextlib import contextmanager

from .cancellable_request import CancellableRequest


@contextmanager
def monitored_request(options, budget):
    control = options.get("_syrbiogpt_request_control") or CancellableRequest()
    original = options.get("_syrbiogpt_register_cancel_callback")

    def register(abort):
        control.register(abort)
        if callable(original) and original != control.register:
            original(abort)

    def expired(error):
        # Notify the waiter BEFORE best-effort tracing or resource cleanup.
        # Neither a blocked close nor a telemetry lock can delay its timeout.
        if control.expire(error):
            budget.report_timeout(error)

    with budget.watchdog(expired):
        from .performance_trace import record_event
        record_event("model.guard", provider="codex", status="armed",
                     reason="native_resume" if options.get("_syrbiogpt_session") else "legacy_responses",
                     **budget.diagnostics())
        try:
            yield register
        except TimeoutError as exc:
            budget.report_timeout(exc)
            raise
