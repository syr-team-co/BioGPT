from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from dotenv import load_dotenv

load_dotenv()


def _to_int(raw: str | None, default: int) -> int:
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def _to_tuple(raw: str | None, default: str) -> tuple[str, ...]:
    source = raw if raw else default
    return tuple(item.strip() for item in source.split(",") if item.strip())


@dataclass(frozen=True)
class AppConfig:
    app_env: str
    backend_host: str
    backend_port: int
    static_port: int
    file_base_url: str
    openai_api_key: str
    openai_base_url: str
    openai_model_pi: str
    openai_model_allocator: str
    openai_model_worker: str
    openai_model_metadata: str
    openai_model_fast: str
    redis_url: str
    redis_host: str
    redis_port: int
    redis_db: int
    mysql_driver: str
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str
    mysql_database: str
    cors_allowed_origins: tuple[str, ...]
    marker_cmd: str
    marker_output_base_wsl: str
    openrouter_api_key: str
    openrouter_base_url: str
    openrouter_model: str
    biolab_context_max_tokens: int
    biolab_recent_context_tokens: int
    biolab_compact_trigger_tokens: int
    biolab_compact_input_max_tokens: int
    biolab_hot_history_ttl_seconds: int
    biolab_hot_history_max_messages: int

    @property
    def sqlalchemy_database_uri(self) -> str:
        auth_part = self.mysql_user
        if self.mysql_password:
            auth_part = f"{self.mysql_user}:{self.mysql_password}"
        return (
            f"{self.mysql_driver}://{auth_part}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}"
        )

    @property
    def backend_base_url(self) -> str:
        return f"http://{self.backend_host}:{self.backend_port}"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AppConfig":
        environ = os.environ if env is None else env
        backend_host = environ.get("BACKEND_HOST", "127.0.0.1")
        backend_port = _to_int(environ.get("BACKEND_PORT"), 5000)
        static_port = _to_int(environ.get("STATIC_PORT"), 5001)
        default_cors = (
            "http://localhost:3000,http://localhost:3001,"
            "http://127.0.0.1:3000,http://127.0.0.1:3001"
        )
        default_file_url = f"http://{backend_host}:{backend_port}/file/files/"

        return cls(
            app_env=environ.get("APP_ENV", "development"),
            backend_host=backend_host,
            backend_port=backend_port,
            static_port=static_port,
            file_base_url=environ.get("FILE_URL_PREFIX", default_file_url),
            openai_api_key=environ.get("OPENAI_API_KEY", ""),
            openai_base_url=environ.get("OPENAI_BASE_URL", "").strip(),
            openai_model_pi=environ.get("OPENAI_MODEL_PI", "gpt-5.2"),
            openai_model_allocator=environ.get("OPENAI_MODEL_ALLOCATOR", "gpt-5-mini"),
            openai_model_worker=environ.get("OPENAI_MODEL_WORKER", "gpt-5-mini"),
            openai_model_metadata=environ.get("OPENAI_MODEL_METADATA", "gpt-4o"),
            openai_model_fast=environ.get("OPENAI_MODEL_FAST", "gpt-4o-mini"),
            redis_url=environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
            redis_host=environ.get("REDIS_HOST", "127.0.0.1"),
            redis_port=_to_int(environ.get("REDIS_PORT"), 6379),
            redis_db=_to_int(environ.get("REDIS_DB"), 0),
            mysql_driver=environ.get("MYSQL_DRIVER", "mysql+pymysql"),
            mysql_host=environ.get("MYSQL_HOST", "127.0.0.1"),
            mysql_port=_to_int(environ.get("MYSQL_PORT"), 3306),
            mysql_user=environ.get("MYSQL_USER", "biogpt"),
            mysql_password=environ.get("MYSQL_PASSWORD", ""),
            mysql_database=environ.get("MYSQL_DATABASE", "biogpt"),
            cors_allowed_origins=_to_tuple(environ.get("CORS_ALLOWED_ORIGINS"), default_cors),
            marker_cmd=environ.get("MARKER_CMD", "marker_single"),
            marker_output_base_wsl=environ.get("MARKER_OUTPUT_BASE_WSL", "/tmp/marker_out"),
            openrouter_api_key=environ.get("OPENROUTER_API_KEY", ""),
            openrouter_base_url=environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            openrouter_model=environ.get("OPENROUTER_MODEL", "deepseek/deepseek-r1-0528"),
            biolab_context_max_tokens=_to_int(environ.get("BIOLAB_CONTEXT_MAX_TOKENS"), 24000),
            biolab_recent_context_tokens=_to_int(environ.get("BIOLAB_RECENT_CONTEXT_TOKENS"), 8000),
            biolab_compact_trigger_tokens=_to_int(environ.get("BIOLAB_COMPACT_TRIGGER_TOKENS"), 6000),
            biolab_compact_input_max_tokens=_to_int(environ.get("BIOLAB_COMPACT_INPUT_MAX_TOKENS"), 12000),
            biolab_hot_history_ttl_seconds=_to_int(environ.get("BIOLAB_HOT_HISTORY_TTL_SECONDS"), 86400),
            biolab_hot_history_max_messages=_to_int(environ.get("BIOLAB_HOT_HISTORY_MAX_MESSAGES"), 500),
        )


CONFIG = AppConfig.from_env()
