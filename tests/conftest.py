from __future__ import annotations

import sys
import types


def _ensure_module(name: str, module) -> None:
    if name not in sys.modules:
        sys.modules[name] = module


def _install_dependency_stubs() -> None:
    celery_mod = types.ModuleType("celery")

    class DummyCelery:
        class Task:
            def run(self, *args, **kwargs):
                return None

        def __init__(self, *args, **kwargs):
            self.conf = {}

        def set_default(self):
            return None

    def shared_task(*decorator_args, **decorator_kwargs):
        def decorator(func):
            def _delay(*args, **kwargs):
                request = types.SimpleNamespace(id="test-task")
                bound_self = types.SimpleNamespace(request=request)
                if decorator_kwargs.get("bind"):
                    return func(bound_self, *args, **kwargs)
                return func(*args, **kwargs)

            func.delay = _delay
            return func

        if decorator_args and callable(decorator_args[0]) and not decorator_kwargs:
            return decorator(decorator_args[0])
        return decorator

    celery_mod.Celery = DummyCelery
    celery_mod.shared_task = shared_task
    celery_mod.current_app = types.SimpleNamespace(
        control=types.SimpleNamespace(revoke=lambda *args, **kwargs: None),
        AsyncResult=lambda _task_id: types.SimpleNamespace(state="PENDING"),
    )
    _ensure_module("celery", celery_mod)

    fsio_mod = types.ModuleType("flask_socketio")

    class DummySocketIO:
        def __init__(self, *args, **kwargs):
            return None

        def init_app(self, *args, **kwargs):
            return None

        def on(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

        def emit(self, *args, **kwargs):
            return None

        def run(self, *args, **kwargs):
            return None

    def _noop(*args, **kwargs):
        return None

    fsio_mod.SocketIO = DummySocketIO
    fsio_mod.emit = _noop
    fsio_mod.join_room = _noop
    fsio_mod.leave_room = _noop
    _ensure_module("flask_socketio", fsio_mod)

    openai_mod = types.ModuleType("openai")

    class _DummyCompletions:
        def create(self, *args, **kwargs):
            class _Resp:
                choices = [types.SimpleNamespace(message=types.SimpleNamespace(content='{"fixable": true, "reason": "stub"}'))]

                def __iter__(self):
                    return iter(())

            return _Resp()

    class _DummyChat:
        completions = _DummyCompletions()

    class DummyOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = _DummyChat()

    class DummyAPIConnectionError(Exception):
        pass

    class DummyAPIStatusError(Exception):
        def __init__(self, message, *, response, body):
            super().__init__(message)
            self.response, self.body = response, body
            self.status_code = response.status_code

    class DummyAuthenticationError(DummyAPIStatusError):
        pass

    class DummyRateLimitError(DummyAPIStatusError):
        pass

    openai_mod.OpenAI = DummyOpenAI
    openai_mod.AzureOpenAI = DummyOpenAI
    openai_mod.APIConnectionError = DummyAPIConnectionError
    openai_mod.APIStatusError = DummyAPIStatusError
    openai_mod.AuthenticationError = DummyAuthenticationError
    openai_mod.RateLimitError = DummyRateLimitError
    _ensure_module("openai", openai_mod)

    streamlit_mod = types.ModuleType("streamlit")
    _ensure_module("streamlit", streamlit_mod)

    scanpy_mod = types.ModuleType("scanpy")

    def read_h5ad(*args, **kwargs):
        raise RuntimeError("scanpy is not installed in test environment")

    scanpy_mod.read_h5ad = read_h5ad
    _ensure_module("scanpy", scanpy_mod)


_install_dependency_stubs()


import pytest


@pytest.fixture(autouse=True)
def isolate_performance_trace_directory(tmp_path, monkeypatch):
    """Decorated mock Runs must not rotate the application's real audit logs.

    Telemetry tests may override this with their own temporary directory. Keep
    tracing behavior enabled so tests still exercise spans and retention.
    """
    monkeypatch.setenv("BIOGPT_PERFORMANCE_DIR", str(tmp_path / "performance"))


@pytest.fixture
def approve_chat_plan_review(monkeypatch):
    """Transport/file tests isolate their mock model from the read-only reviewer.

    Receipt-gate tests exercise the real reviewer in test_chat_plan_receipt_guard.
    """
    from backend.routes import worker_routes
    monkeypatch.setattr(worker_routes, '_review_worker_chat_plan_outcome', lambda **kw: {
        'next_step': 'answer', 'claims': [], 'reason': 'No plan claim in this mocked reply'})


@pytest.fixture
def historical_publication_policy(monkeypatch):
    """Explicitly simulate a Run frozen before file-only publication.

    Historical audit/recovery tests must not accidentally opt new Runs back
    into the retired production model-review path.
    """
    from backend.services.runtime import file_delivery_policy
    monkeypatch.setattr(file_delivery_policy, "policy_extension", lambda **kw: {})
