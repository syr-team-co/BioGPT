from __future__ import annotations

from backend.services.biolab.biomanager.biolab_skill_registry_service import (
    build_biolab_openai_tools,
    build_biolab_skill_usage_prompt,
    load_biolab_skill_records,
)


def get_biolab_tools():
    return build_biolab_openai_tools()


def get_biolab_skill_usage_prompt() -> str:
    return build_biolab_skill_usage_prompt()


def list_biolab_skills():
    return load_biolab_skill_records()


TOOLS = get_biolab_tools()
