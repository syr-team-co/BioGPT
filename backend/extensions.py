from __future__ import annotations

import os

from flask_socketio import SocketIO

try:
    from flask_sqlalchemy import SQLAlchemy
except Exception as exc:  # pragma: no cover - file-first runtime fallback
    SQLAlchemy = None
    _SQLA_IMPORT_ERROR = exc
else:
    _SQLA_IMPORT_ERROR = None


class _LegacyTypeStub:
    def __init__(self, name: str):
        self.name = name

    def __call__(self, *args, **kwargs):
        return {"type": self.name, "args": args, "kwargs": kwargs}


class _DisabledLegacySession:
    def __getattr__(self, name):
        raise RuntimeError(f"Legacy SQLAlchemy backend unavailable: {_SQLA_IMPORT_ERROR}")


class _DisabledSQLAlchemy:
    Model = object
    Integer = _LegacyTypeStub("Integer")
    String = _LegacyTypeStub("String")
    Text = _LegacyTypeStub("Text")
    Boolean = _LegacyTypeStub("Boolean")
    DateTime = _LegacyTypeStub("DateTime")
    JSON = _LegacyTypeStub("JSON")
    Float = _LegacyTypeStub("Float")
    BigInteger = _LegacyTypeStub("BigInteger")
    session = _DisabledLegacySession()
    engine = None
    metadata = None

    def Column(self, *args, **kwargs):
        return None

    def ForeignKey(self, *args, **kwargs):
        return None

    def UniqueConstraint(self, *args, **kwargs):
        return None

    def Index(self, *args, **kwargs):
        return None

    def init_app(self, app):
        app.config["LEGACY_SQLA_UNAVAILABLE"] = str(_SQLA_IMPORT_ERROR or "")


db = SQLAlchemy() if SQLAlchemy is not None else _DisabledSQLAlchemy()

# Eventlet was adding multi-second latency to ordinary HTTP routes in the
# Docker dev runtime (even /api/healthz waited ~4-8s before first byte).
# Default the web backend to Flask-SocketIO's threaded server.
socketio = SocketIO(async_mode=os.environ.get("BIOLAB_SOCKETIO_ASYNC_MODE", "threading"))
