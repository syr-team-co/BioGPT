"""Run-scoped instrumentation. Never log command text, environment values or project paths."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass

from backend.services.shared.performance_trace import record_event, span


@dataclass
class _Probe:
    timed: bool
    optimize: bool
    calls: int = 0


_probe = ContextVar("source_first_tool_profile", default=None)


@contextmanager
def profile_scope(*, timed=False, optimize=False):
    """Internal scope, not a model tool or a permission grant."""
    token = _probe.set(_Probe(timed, optimize))
    try:
        yield
    finally:
        _probe.reset(token)


def shell_scope(ctx):
    if _probe.get() is not None:  # Mutating / compound tools can start the probe before the child shell.
        return nullcontext()
    contract = getattr(ctx, "execution_contract", None) or {}
    if contract.get("execution_profile_version") != "source-first-v1":
        return nullcontext()
    from .source_fast_options import enabled_for
    timed = enabled_for(contract, "first_tool_timing") and not getattr(ctx, "_first_shell_measured", False)
    optimize = enabled_for(contract, "warm_first_tool")
    if timed:
        ctx._first_shell_measured = True
    return profile_scope(timed=timed, optimize=optimize) if timed or optimize else nullcontext()


def stage(name, **metadata):
    p = _probe.get()
    return span("first_tool." + name, **metadata) if p and p.timed else nullcontext()


def cache_result(hit):
    p = _probe.get()
    if p and p.timed:
        record_event("first_tool.cache_lookup", reused=bool(hit))


def count_probe():
    p = _probe.get()
    if p and p.timed:
        p.calls += 1


def batched():
    p = _probe.get()
    return bool(p and p.optimize)


def report_probes():
    p = _probe.get()
    if p and p.timed:
        record_event("first_tool.probe_count", attempt=p.calls)
