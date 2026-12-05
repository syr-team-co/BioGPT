"""Read a project Specialist's prompt configuration without touching its Profile.

The returned strings are a per-turn snapshot, not a live view. Missing instance
files stay missing; they must never fall back to the reusable library Profile.
"""
from pathlib import Path


CONTEXT_FILES = ("AGENTS.md", "SOUL.md", "TOOLS.md", "MEMORY.md", "USER.md", "IDENTITY.md")
FILE_CHAR_LIMIT = 1800
TOOLS_CHAR_LIMIT = 8000
OTHER_CONTEXT_CHAR_BUDGET = 6000
CONTEXT_CHAR_BUDGET = TOOLS_CHAR_LIMIT + OTHER_CONTEXT_CHAR_BUDGET


def context_file_char_limit(name: str) -> int:
    return TOOLS_CHAR_LIMIT if name == "TOOLS.md" else FILE_CHAR_LIMIT


def _bounded_text(text: str, limit: int, hint: str) -> str:
    limit = max(0, limit)
    if len(text) <= limit:
        return text
    if limit <= len(hint):
        return hint[:limit]
    return text[:limit - len(hint)].rstrip() + hint


def bounded_context_file(name: str, text: str, *, max_chars: int | None = None) -> str:
    limit = context_file_char_limit(name) if max_chars is None else max_chars
    return _bounded_text(text, limit, "\n... [truncated; read /workspace/" + name + " for more]").strip()


def render_context_blocks(files: dict[str, str], *, extra_blocks=(), max_chars: int = CONTEXT_CHAR_BUDGET) -> str:
    """Protect the bounded environment notes from the unrelated context budget.

    Extra space is only for TOOLS.md; short notes do not expand history, persona
    or Skill injection. No package probing or LLM summarization occurs here.
    """
    tools = bounded_context_file("TOOLS.md", files.get("TOOLS.md", ""))
    tools_block = "[Worker TOOLS.md]\n" + tools if tools else ""
    tools_block = _bounded_text(tools_block, max_chars,
        "\n... [truncated; read /workspace/TOOLS.md for more]")
    blocks = [f"[Worker {name}]\n{bounded_context_file(name, text)}"
              for name, text in files.items() if name != "TOOLS.md" and text.strip()]
    blocks.extend(block for block in extra_blocks if block)
    remaining = max(0, max_chars - len(tools_block) - (2 if tools_block else 0))
    other = _bounded_text("\n\n".join(blocks), min(OTHER_CONTEXT_CHAR_BUDGET, remaining),
        "\n... [context truncated; read the relevant /workspace file for more]")
    return "\n\n".join(block for block in (tools_block, other) if block)


def load_instance_prompt_context(*, project_path: str, specialist_instance_id: str, worker_id: int = 0) -> dict:
    from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry

    instance = ProjectSpecialistInstanceRegistry().get_instance(
        project_path=project_path, instance_id=specialist_instance_id,
    )
    if instance is None:
        raise ValueError("Project Specialist instance was not found; library Profile fallback is disabled")
    if worker_id and int(instance.legacy_worker_id or 0) != int(worker_id):
        raise ValueError("Project Specialist instance does not belong to this worker")
    root = Path(instance.workspace_path)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Project Specialist workspace is unavailable or linked")
    root = root.resolve()
    files = {}
    for name in CONTEXT_FILES:
        limit = context_file_char_limit(name)
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Project Specialist context files must stay inside their workspace")
        try:
            # Bounded read; do not load a huge file merely to truncate it later.
            with path.open(encoding="utf-8") as handle:
                content = handle.read(limit + 1)
        except FileNotFoundError:
            continue
        content = bounded_context_file(name, content)
        if content.strip():
            files[name] = content.strip()
    return {
        "source": "project_instance",
        "specialist_instance_id": instance.instance_id,
        "worker_name": instance.specialist_name,
        "worker_type": instance.specialist_type,
        "persona_prompt": instance.persona_prompt,
        "files": files,
    }


def render_instance_prompt_context(snapshot: dict, *, max_chars: int = CONTEXT_CHAR_BUDGET) -> str:
    header = (
        "[Current project Specialist workspace]\n"
        "These files belong to this project instance, not the reusable library Profile.\n"
        "Configuration is loaded for this turn; it does not change an already confirmed Task Plan.\n"
    )
    return header + render_context_blocks(snapshot["files"], max_chars=max_chars)
