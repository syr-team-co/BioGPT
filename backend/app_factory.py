from __future__ import annotations

import os

from flask import Flask
from flask_cors import CORS

from app_config import CONFIG
from backend.extensions import db, socketio


def create_app() -> Flask:
    app = Flask(__name__)
    legacy_sqla_enabled = bool(str(CONFIG.sqlalchemy_database_uri or "").strip())
    if str(CONFIG.app_env or "").strip().lower() == "legacy-db":
        legacy_sqla_enabled = True
    env_override = str(os.environ.get("LEGACY_SQLA_ENABLED", "")).strip().lower()
    if env_override in {"1", "true", "yes", "on"}:
        legacy_sqla_enabled = True
    elif env_override in {"0", "false", "no", "off"}:
        legacy_sqla_enabled = False

    CORS(app, origins=list(CONFIG.cors_allowed_origins))
    app.config["LEGACY_SQLA_ENABLED"] = legacy_sqla_enabled
    if legacy_sqla_enabled:
        app.config["SQLALCHEMY_DATABASE_URI"] = CONFIG.sqlalchemy_database_uri
        app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
        app.config["SQLALCHEMY_EXPIRE_ON_COMMIT"] = False
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_pre_ping": True,
            "pool_recycle": 1800,
            "pool_size": 20,
            "max_overflow": 40,
            "pool_timeout": 30,
        }
    if legacy_sqla_enabled:
        db.init_app(app)
    socketio.init_app(
        app,
        cors_allowed_origins=list(CONFIG.cors_allowed_origins),
        message_queue=CONFIG.redis_url,
    )

    return app
