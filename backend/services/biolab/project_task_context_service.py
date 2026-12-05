"""Compatibility facade: Chat and execution use the same Observer context reader."""
from backend.services.observer.project_context import (  # noqa: F401
    TOOL_DESCRIPTION, TOOL_NAME, TOOL_PARAMETERS, _catalog,
)


def query_project_tasks(project_path: str, **kwargs) -> dict:
    from backend.services.observer.observer_engine import observer_engine
    return observer_engine.query_project_tasks(project_path, **kwargs)


def render_project_task_context(project_path: str) -> str:
    from backend.services.observer.observer_engine import observer_engine
    return observer_engine.build_context_pack(
        project_path, max_tokens=1200, include_project_map=False,
    )["text"]
