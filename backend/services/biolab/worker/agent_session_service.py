from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app_config import CONFIG
from backend.services.shared.openai_client_service import resolve_openai_route
from backend.services.specialist.prompt_context_service import (
    CONTEXT_FILES, CONTEXT_CHAR_BUDGET, load_instance_prompt_context,
    context_file_char_limit, bounded_context_file, render_context_blocks,
)

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
AGENT_SESSION_HISTORY_MAX = 80
AGENT_SESSION_COMPACT_AFTER = 60
AGENT_SESSION_KEEP_RECENT = 30
AGENT_CONTEXT_CHAR_BUDGET = CONTEXT_CHAR_BUDGET
WORKER_CONTEXT_FILES = CONTEXT_FILES
_MANAGEMENT_SESSION_MIGRATION_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _safe_slug(value: Any, default: str = "default") -> str:
    text = _clean_text(value)
    if not text:
        text = default
    text = re.sub(r"[^A-Za-z0-9_.:-]+", "_", text).strip("._:-")
    return text[:120] or default


def _worker_dir(worker_id: int) -> str:
    safe_worker_id = max(0, int(worker_id or 0))
    path = os.path.join(PROJECT_ROOT, "instance", "biolab_registry", "workers", str(safe_worker_id))
    os.makedirs(path, exist_ok=True)
    return path


def agent_session_key(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager") -> str:
    scope = _safe_slug(roster_entry_id, default=f"worker_{int(worker_id or 0)}")
    return f"worker:{int(worker_id or 0)}:{scope}:{_safe_slug(mode, default='package-manager')}"


def agent_session_history_path(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager") -> str:
    root = os.path.join(_worker_dir(worker_id), "agent_sessions")
    os.makedirs(root, exist_ok=True)
    scope = _safe_slug(roster_entry_id, default=f"worker_{int(worker_id or 0)}")
    return os.path.join(root, f"{_safe_slug(mode, default='package-manager')}__{scope}.jsonl")


def agent_session_summary_path(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager") -> str:
    root = os.path.join(_worker_dir(worker_id), "agent_sessions")
    os.makedirs(root, exist_ok=True)
    scope = _safe_slug(roster_entry_id, default=f"worker_{int(worker_id or 0)}")
    return os.path.join(root, f"{_safe_slug(mode, default='package-manager')}__{scope}.summary.md")


def migrate_package_manager_session_to_global_once(worker_id: int) -> dict[str, Any]:
    """Merge old project-roster management chats into one Worker-scoped session.

    Older Manage Specialist requests inherited a project roster id.  Keep those
    conversations visible after management becomes project-independent, while
    leaving the source files untouched as a recovery trail.
    """
    safe_worker_id = max(0, int(worker_id or 0))
    if safe_worker_id <= 0:
        return {"migrated": False, "messages": 0, "sources": []}
    root = Path(_worker_dir(safe_worker_id)) / "agent_sessions"
    root.mkdir(parents=True, exist_ok=True)
    marker = root / ".package-manager-global-scope-v1.json"
    target_history = Path(
        agent_session_history_path(
            safe_worker_id,
            roster_entry_id="",
            mode="package-manager",
        )
    )
    target_summary = Path(
        agent_session_summary_path(
            safe_worker_id,
            roster_entry_id="",
            mode="package-manager",
        )
    )

    with _MANAGEMENT_SESSION_MIGRATION_LOCK:
        if marker.is_file():
            return {"migrated": False, "messages": 0, "sources": []}
        sources = sorted(
            path
            for path in root.glob("package-manager__*.jsonl")
            if path.resolve() != target_history.resolve()
        )
        history_paths = [target_history, *sources]
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for path in history_paths:
            if not path.is_file():
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    item = json.loads(line)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(item, dict):
                    continue
                identity = str(item.get("id") or "").strip() or json.dumps(
                    {
                        "role": item.get("role"),
                        "content": item.get("content"),
                        "ts": item.get("ts"),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                if identity in seen:
                    continue
                seen.add(identity)
                rows.append(item)
        rows.sort(key=lambda item: str(item.get("ts") or ""))
        if rows:
            temporary = target_history.with_name(f".{target_history.name}.tmp")
            temporary.write_text(
                "".join(
                    json.dumps(item, ensure_ascii=False) + "\n" for item in rows
                ),
                encoding="utf-8",
            )
            os.replace(temporary, target_history)

        summary_parts: list[str] = []
        summary_paths = [
            target_summary,
            *(path.with_suffix(".summary.md") for path in sources),
        ]
        for path in summary_paths:
            try:
                content = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if content and content not in summary_parts:
                summary_parts.append(content)
        if summary_parts:
            target_summary.write_text(
                "\n\n".join(summary_parts)[-6000:].strip() + "\n",
                encoding="utf-8",
            )

        marker.write_text(
            json.dumps(
                {
                    "schema": "syrbiogpt.specialist-management-session-migration.v1",
                    "migrated_at": _now_iso(),
                    "sources": [str(path) for path in sources],
                    "messages": len(rows),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return {
            "migrated": bool(sources),
            "messages": len(rows),
            "sources": [str(path) for path in sources],
        }


def load_agent_session_summary(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager") -> str:
    if not str(roster_entry_id or "").strip() and mode == "package-manager":
        migrate_package_manager_session_to_global_once(worker_id)
    path = agent_session_summary_path(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    try:
        if os.path.exists(path):
            return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def save_agent_session_summary(worker_id: int, summary: str, *, roster_entry_id: str = "", mode: str = "package-manager") -> None:
    if not str(roster_entry_id or "").strip() and mode == "package-manager":
        migrate_package_manager_session_to_global_once(worker_id)
    path = agent_session_summary_path(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    Path(path).write_text(str(summary or "").strip() + "\n", encoding="utf-8")


def reset_agent_session(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager") -> dict[str, Any]:
    if not str(roster_entry_id or "").strip() and mode == "package-manager":
        migrate_package_manager_session_to_global_once(worker_id)
    removed: list[str] = []
    for path in (
        agent_session_history_path(worker_id, roster_entry_id=roster_entry_id, mode=mode),
        agent_session_summary_path(worker_id, roster_entry_id=roster_entry_id, mode=mode),
    ):
        try:
            if os.path.exists(path):
                os.remove(path)
                removed.append(path)
        except OSError:
            continue
    return {
        "worker_id": int(worker_id or 0),
        "mode": mode,
        "roster_entry_id": roster_entry_id,
        "removed": removed,
        "session_key": agent_session_key(worker_id, roster_entry_id=roster_entry_id, mode=mode),
    }


def load_agent_session_messages(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager", limit: int = 40) -> list[dict[str, Any]]:
    if not str(roster_entry_id or "").strip() and mode == "package-manager":
        migrate_package_manager_session_to_global_once(worker_id)
    path = agent_session_history_path(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    safe_limit = max(1, min(int(limit or 40), AGENT_SESSION_HISTORY_MAX))
    if not os.path.exists(path):
        return []
    from collections import deque

    rows: deque[dict[str, Any]] = deque(maxlen=safe_limit)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except Exception:
                    continue
                if isinstance(item, dict):
                    rows.append(item)
    except OSError:
        return []
    return list(rows)


def append_agent_session_message(worker_id: int, message: dict[str, Any], *, roster_entry_id: str = "", mode: str = "package-manager") -> dict[str, Any]:
    if not str(roster_entry_id or "").strip() and mode == "package-manager":
        migrate_package_manager_session_to_global_once(worker_id)
    item = dict(message or {})
    item.setdefault("ts", _now_iso())
    item.setdefault("id", f"msg_{datetime.now(timezone.utc).timestamp():.6f}")
    path = agent_session_history_path(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    return item


def _worker_name(worker: Any | None) -> str:
    return _clean_text(getattr(worker, "worker_name", "") if worker is not None else "") or "the current worker"


def _worker_type(worker: Any | None) -> str:
    return _clean_text(getattr(worker, "worker_type", "") if worker is not None else "") or "unknown"


def _read_worker_context_file(worker_id: int, filename: str, *, max_chars: int = 1600) -> str:
    safe_name = os.path.basename(str(filename or ""))
    if safe_name not in WORKER_CONTEXT_FILES:
        return ""
    path = os.path.join(_worker_dir(worker_id), safe_name)
    try:
        with Path(path).open(encoding="utf-8") as handle:
            text = handle.read(max_chars + 1)
    except OSError:
        return ""
    return bounded_context_file(safe_name, text, max_chars=max_chars)


def _project_context_layer(project_path: str, *, max_chars: int = 1200) -> str:
    root = _clean_text(project_path)
    if not root or not os.path.isdir(root):
        return ""
    try:
        names = []
        for name in sorted(os.listdir(root))[:80]:
            if name == ".biolab":
                names.append(".biolab/ (control state)")
                continue
            full = os.path.join(root, name)
            suffix = "/" if os.path.isdir(full) else ""
            names.append(f"{name}{suffix}")
    except OSError:
        return ""
    text = "Project data root snapshot:\n" + "\n".join(f"- {name}" for name in names)
    return text[:max_chars].rstrip()


def agent_session_context_status(worker_id: int, *, project_path: str = "", roster_entry_id: str = "", mode: str = "package-manager", specialist_instance_id: str = "") -> dict[str, Any]:
    """Return lightweight metadata about context available to the agent session."""
    safe_worker_id = int(worker_id or 0)
    project_instance = bool(specialist_instance_id and mode != "package-manager")
    instance_context = None
    context_error = ""
    if project_instance:
        try:
            instance_context = load_instance_prompt_context(project_path=project_path,
                specialist_instance_id=specialist_instance_id, worker_id=safe_worker_id)
        except (ValueError, OSError, UnicodeError) as exc:
            # Status reporting must not mask a loop failure or silently switch
            # to the library if the instance was removed during the turn.
            instance_context = {"files": {}}
            context_error = str(exc)
    memory = instance_context["files"].get("MEMORY.md", "") if instance_context is not None else _read_worker_context_file(safe_worker_id, "MEMORY.md", max_chars=80)
    tools = instance_context["files"].get("TOOLS.md", "") if instance_context is not None else _read_worker_context_file(safe_worker_id, "TOOLS.md", max_chars=80)
    project_snapshot = _project_context_layer(project_path, max_chars=400)
    summary = load_agent_session_summary(safe_worker_id, roster_entry_id=roster_entry_id, mode=mode)
    return {
        "has_worker_memory": bool(memory),
        "has_worker_tools": bool(tools),
        "has_project_context": bool(project_snapshot),
        "has_session_summary": bool(summary),
        "context_char_budget": AGENT_CONTEXT_CHAR_BUDGET,
        "summary_chars": len(summary),
        "project_path": project_path or "",
        "configuration_source": "project_instance" if project_instance else "library_profile",
        "specialist_instance_id": specialist_instance_id if project_instance else None,
        "configuration_error": context_error or None,
    }


def _agent_context_layers(
    worker_id: int,
    project_path: str = "",
    *,
    skill_playbook_override: str | None = None,
    context_files: dict[str, str] | None = None,
) -> str:
    blocks: list[str] = []
    files = {}
    for filename in WORKER_CONTEXT_FILES:
        content = context_files.get(filename, "") if context_files is not None else _read_worker_context_file(worker_id, filename, max_chars=context_file_char_limit(filename))
        if content:
            files[filename] = content
    if skill_playbook_override is not None:
        skill_playbook = str(skill_playbook_override or "").strip()
    else:
        try:
            from backend.services.biolab.worker.worker_skill_registry_service import (
                build_worker_skill_usage_prompt,
            )

            skill_playbook = build_worker_skill_usage_prompt(
                worker_id=worker_id,
                max_sections=6,
                max_chars=4000,
            )
        except Exception:
            skill_playbook = ""
    if skill_playbook:
        blocks.append("[Worker Skill Playbook]\n" + skill_playbook)
    project = _project_context_layer(project_path, max_chars=1200)
    if project:
        blocks.append("[Project Context]\n" + project)
    return render_context_blocks(files, extra_blocks=blocks, max_chars=AGENT_CONTEXT_CHAR_BUDGET)


def build_worker_context_layers(worker_id: int, project_path: str = "") -> str:
    """Public wrapper for BioLab surfaces that need the WorkerCenter context stack."""
    return _agent_context_layers(int(worker_id or 0), project_path)


def _compact_agent_session_if_needed(worker_id: int, *, roster_entry_id: str = "", mode: str = "package-manager") -> None:
    path = agent_session_history_path(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    if not os.path.exists(path):
        return
    rows = load_agent_session_messages(worker_id, roster_entry_id=roster_entry_id, mode=mode, limit=AGENT_SESSION_HISTORY_MAX + 1000)
    if len(rows) <= AGENT_SESSION_COMPACT_AFTER:
        return
    old = rows[:-AGENT_SESSION_KEEP_RECENT]
    recent = rows[-AGENT_SESSION_KEEP_RECENT:]
    existing = load_agent_session_summary(worker_id, roster_entry_id=roster_entry_id, mode=mode)
    bullets: list[str] = []
    for item in old[-30:]:
        role = _clean_text(item.get("role"))
        content = _clean_text(item.get("content"))
        if not role or not content:
            continue
        one_line = re.sub(r"\s+", " ", content)[:220]
        bullets.append(f"- {role}: {one_line}")
    summary = "# Agent Session Summary\n\n"
    if existing:
        summary += existing.replace("# Agent Session Summary", "").strip() + "\n\n"
    summary += f"## Compacted at {_now_iso()}\n" + "\n".join(bullets[-30:])
    if len(summary) > 6000:
        summary = summary[-6000:]
        summary = "# Agent Session Summary\n\n... [older summary truncated]\n" + summary
    save_agent_session_summary(worker_id, summary, roster_entry_id=roster_entry_id, mode=mode)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            for item in recent:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    except OSError:
        return


def build_agent_session_system_prompt(
    worker: Any | None,
    *,
    mode: str = "package-manager",
    worker_id: int = 0,
    roster_entry_id: str = "",
    project_path: str = "",
    llm_model: str = "",
    llm_provider: str = "",
    current_workdir: str = "",
    skill_playbook_override: str | None = None,
    specialist_instance_id: str = "",
    specialist_context: dict[str, Any] | None = None,
    execution_profile: str = "",
) -> str:
    # Manage always uses the library. Project execution uses one immutable
    # per-turn snapshot, including when the provider falls back to JSON tools.
    if mode == "package-manager":
        specialist_context = None
    elif specialist_context is None and specialist_instance_id:
        specialist_context = load_instance_prompt_context(project_path=project_path,
            specialist_instance_id=specialist_instance_id, worker_id=worker_id)
    worker_name = _worker_name(worker)
    worker_type = _worker_type(worker)
    if specialist_context is not None:
        worker_name = specialist_context["worker_name"]
        worker_type = specialist_context["worker_type"]
        if skill_playbook_override is None:
            from backend.services.specialist.skill_catalog_service import load_skill_catalog, render_skill_catalog
            skill_playbook_override = render_skill_catalog(load_skill_catalog(
                project_path=project_path, specialist_instance_id=specialist_context["specialist_instance_id"],
                worker_id=worker_id,
            ))
    summary = load_agent_session_summary(worker_id, roster_entry_id=roster_entry_id, mode=mode) if int(worker_id or 0) > 0 else ""
    context_layers = (
        _agent_context_layers(
            int(worker_id or 0),
            project_path,
            skill_playbook_override=skill_playbook_override,
            context_files=specialist_context["files"] if specialist_context is not None else None,
        )
        if int(worker_id or 0) > 0
        else ""
    )
    clean_model = _clean_text(llm_model) or "unknown"
    clean_provider = _clean_text(llm_provider) or "unknown"
    clean_workdir = _clean_text(current_workdir) or "/workspace/project_data"
    clean_mode = _clean_text(mode).lower()
    lines = [
        "You are a persistent WorkerCenter agent session for syrBioGPT.",
        f"Mode: {mode}.",
        f"Worker name: {worker_name}.",
        f"Worker type: {worker_type}.",
        f"Current LLM route: model={clean_model}; provider={clean_provider}.",
        f"Current container working directory: {clean_workdir}.",
        "If the user asks what model or provider you use, answer from the Current LLM route above; do not say you cannot see it.",
        "Backend-approved tools can read, list, run shell commands, and create/edit files inside the worker container when the user asks.",
        "Use the current container working directory for relative paths. In WorkerCenter this is /workspace; in BioLab project execution it is usually /workspace/project_data.",
        (
            "This is a Specialist management session, not a project task session. Do not create project task cards from this conversation."
            if clean_mode == "package-manager"
            else "This is a project-bound Specialist session; keep project work inside the project workspace."
        ),
        "The governed Specialist files under /workspace include AGENTS.md, SOUL.md, TOOLS.md, MEMORY.md, and installed Skills. Read the existing file before editing it when practical.",
        (
            "In Manage Specialist, changes to governed files are saved into the reusable Specialist Profile. Existing project Specialist instances are snapshots and update only when the user chooses Sync latest."
            if clean_mode == "package-manager"
            else "Do not treat project-instance workspace edits as reusable Profile updates."
        ),
        "Use AGENTS.md for operating instructions, SOUL.md for persona, TOOLS.md only for verified environment facts, and MEMORY.md for durable learned context.",
        "Never put project goals, scientific methods, task workflows, or persona instructions in TOOLS.md; put reusable procedures in a Skill.",
        "Do not claim that you inspected files, ran shell commands, checked packages, or changed the environment unless tool results are present in this turn.",
        "Reply briefly and naturally in English unless the user explicitly requests another language. Preserve quoted text, names, and paths exactly.",
    ]
    if execution_profile == "lean-v1" and clean_mode == "project-execution":
        # Keep the same Specialist configuration and environmental facts. Only
        # management instructions unrelated to an already-confirmed Run go away.
        lines = [
            f"You are {worker_name}, the project's {worker_type} Specialist executing one isolated confirmed Run.",
            f"Current LLM route: model={clean_model}; provider={clean_provider}.",
            f"Current container working directory: {clean_workdir}.",
            "Follow the original request and explicit user constraints. Planner hypotheses are not verified facts.",
            "Use actual inputs and real tool receipts. Never invent completed operations or results.",
            "Write only inside the authorized Run directory. Inputs and other project results remain read-only.",
            "Keep supplied environment facts and your explicit interpreter choices; do not rescan a known environment without reason.",
            "Use the available Skills when relevant; read required instructions before using them.",
            "Do not edit reusable Specialist configuration as part of a project analysis.",
            "Reply briefly in the user's language and preserve names, paths and quoted requirements exactly.",
        ]
    if summary:
        lines.extend(["", "[Session Summary]", summary[:3000]])
    if context_layers:
        lines.extend(["", "[Context Layers]", context_layers])
    if specialist_context is not None:
        lines.append("Configuration source: current project Specialist instance " + specialist_context["specialist_instance_id"]
            + ". Library Profile changes do not apply until explicitly synchronized. The confirmed Task Plan remains authoritative.")
        if not specialist_context["files"].get("SOUL.md") and specialist_context.get("persona_prompt"):
            lines.extend(["[Instance persona]", specialist_context["persona_prompt"][:1800]])
    return "\n".join(lines)


def build_compact_execution_prompt_sections(
    worker: Any | None,
    *,
    worker_id: int,
    roster_entry_id: str = "",
    project_path: str = "",
    llm_model: str = "",
    llm_provider: str = "",
    current_workdir: str = "",
    skill_playbook_override: str | None = None,
    specialist_instance_id: str = "",
    specialist_context: dict[str, Any] | None = None,
    source_first: bool = False,
) -> tuple[str, str]:
    """Explicit v2-only layout; the legacy renderer above stays unchanged."""
    from backend.services.runtime.compact_execution_context import specialist_sections

    if specialist_context is None and specialist_instance_id:
        specialist_context = load_instance_prompt_context(project_path=project_path,
            specialist_instance_id=specialist_instance_id, worker_id=worker_id)
    worker_name, worker_type = _worker_name(worker), _worker_type(worker)
    persona = ""
    if specialist_context is not None:
        worker_name, worker_type = specialist_context["worker_name"], specialist_context["worker_type"]
        specialist_instance_id = specialist_context["specialist_instance_id"]
        if skill_playbook_override is None:
            from backend.services.specialist.skill_catalog_service import load_skill_catalog, render_skill_catalog
            skill_playbook_override = render_skill_catalog(load_skill_catalog(
                project_path=project_path, specialist_instance_id=specialist_instance_id,
                worker_id=worker_id,
            ))
        if not specialist_context["files"].get("SOUL.md"):
            persona = str(specialist_context.get("persona_prompt") or "")[:1800]
    summary = load_agent_session_summary(worker_id, roster_entry_id=roster_entry_id,
        mode="project-execution")[:3000] if int(worker_id or 0) > 0 else ""
    # Keep the original document limits and Skill inventory. Only move the
    # generated project listing out of their stable prefix, not into a new budget.
    context_layers = _agent_context_layers(int(worker_id or 0), "",
        skill_playbook_override=skill_playbook_override,
        context_files=specialist_context["files"] if specialist_context is not None else None,
    ) if int(worker_id or 0) > 0 else ""
    return specialist_sections(
        worker_name=worker_name, worker_type=worker_type,
        model=_clean_text(llm_model) or "unknown", provider=_clean_text(llm_provider) or "unknown",
        workdir=_clean_text(current_workdir) or "/workspace/project_data",
        context_layers=context_layers, summary=summary,
        project_snapshot=_project_context_layer(project_path, max_chars=1200),
        instance_id=specialist_instance_id, persona=persona, source_first=source_first,
    )


def _messages_for_model(worker: Any | None, user_message: str, history: list[dict[str, Any]], *, mode: str = "package-manager", worker_id: int = 0, roster_entry_id: str = "", project_path: str = "") -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [{"role": "system", "content": build_agent_session_system_prompt(worker, mode=mode, worker_id=worker_id, roster_entry_id=roster_entry_id, project_path=project_path)}]
    for item in history[-20:]:
        role = _clean_text(item.get("role") or "user")
        if role not in {"user", "assistant"}:
            continue
        content = _clean_text(item.get("content"))
        if content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_message})
    return messages


def _call_agent_session_llm(messages: list[dict[str, str]]) -> str:
    llm_route = resolve_openai_route(
        "worker",
        fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"),
    )
    model = _clean_text(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini")
    client = llm_route.get("client")
    if client is None:
        raise RuntimeError("Agent session LLM client is not configured")
    resp = client.chat.completions.create(model=model, messages=messages)
    return _clean_text(resp.choices[0].message.content)


def chat_agent_session(
    *,
    worker_id: int,
    worker: Any | None,
    user_message: str,
    roster_entry_id: str = "",
    mode: str = "package-manager",
    history_limit: int = 40,
    include_history: bool = True,
    project_path: str = "",
) -> dict[str, Any]:
    safe_worker_id = int(worker_id or 0)
    content = _clean_text(user_message)
    if safe_worker_id <= 0:
        raise ValueError("worker_id required")
    if not content:
        raise ValueError("message required")
    _compact_agent_session_if_needed(safe_worker_id, roster_entry_id=roster_entry_id, mode=mode)
    history = (
        load_agent_session_messages(
            safe_worker_id,
            roster_entry_id=roster_entry_id,
            mode=mode,
            limit=history_limit,
        )
        if include_history
        else []
    )
    user_item = append_agent_session_message(
        safe_worker_id,
        {"role": "user", "content": content},
        roster_entry_id=roster_entry_id,
        mode=mode,
    )
    messages_for_model = _messages_for_model(worker, content, history, mode=mode, worker_id=safe_worker_id, roster_entry_id=roster_entry_id, project_path=project_path)
    reply = _call_agent_session_llm(messages_for_model)
    if not reply:
        reply = "I am here." if re.search(r"[\u4e00-\u9fff]", content) else "I’m here."
    assistant_item = append_agent_session_message(
        safe_worker_id,
        {"role": "assistant", "content": reply},
        roster_entry_id=roster_entry_id,
        mode=mode,
    )
    _compact_agent_session_if_needed(safe_worker_id, roster_entry_id=roster_entry_id, mode=mode)
    updated_messages = load_agent_session_messages(safe_worker_id, roster_entry_id=roster_entry_id, mode=mode, limit=history_limit)
    return {
        "session_key": agent_session_key(safe_worker_id, roster_entry_id=roster_entry_id, mode=mode),
        "mode": mode,
        "worker_id": safe_worker_id,
        "worker_name": _worker_name(worker),
        "worker_type": _worker_type(worker),
        "reply": reply,
        "messages": updated_messages,
        "new_messages": [user_item, assistant_item],
        "tool_trace": [],
        "session_summary": load_agent_session_summary(safe_worker_id, roster_entry_id=roster_entry_id, mode=mode),
        "context_status": agent_session_context_status(safe_worker_id, project_path=project_path, roster_entry_id=roster_entry_id, mode=mode),
        "phase": "phase1_chat_only",
    }
