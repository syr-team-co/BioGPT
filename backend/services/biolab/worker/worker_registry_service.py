from __future__ import annotations

import base64
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])

WORKER_RUNTIME_DEFAULTS = {
    "workspace_root": "/workspace",
    "project_data_dir": "/workspace/project_data",
    "default_cwd": "/workspace",
    "package_manager_cwd": "/workspace",
    "analysis_cwd": "/workspace/project_data",
}

WORKER_CONTEXT_DEFAULTS = {
    "bootstrap_files": [
        "AGENTS.md",
        "SOUL.md",
        "TOOLS.md",
        "MEMORY.md",
        "USER.md",
        "IDENTITY.md",
    ],
}

@dataclass
class RegistryWorker:
    id: int
    worker_name: str
    worker_type: str
    persona_prompt: str
    is_saved: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None
    docker_image_id: str | None = None


@dataclass
class RegistryPackageProfile:
    id: int
    worker_db_id: int
    package_name: str
    package_type: str
    version_installed: str | None = None
    source: str = "install"
    install_count: int = 1
    notes: str | None = None
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None


@dataclass
class RegistrySkillCard:
    id: int
    worker_db_id: int
    skill_type: str = "analysis"
    title: str | None = None
    summary: str | None = None
    source_kind: str | None = None
    source_ref: str | None = None
    workflow_run_id: int | None = None
    project_path: str | None = None
    inputs_json: list[str] | None = None
    steps_json: list[str] | None = None
    code_template: str | None = None
    recommended_packages_json: list[str] | None = None
    outputs_json: list[str] | None = None
    pitfalls_json: list[str] | None = None
    triggers_json: dict[str, Any] | None = None
    environment_json: dict[str, Any] | None = None
    input_contract_json: dict[str, Any] | None = None
    output_contract_json: dict[str, Any] | None = None
    judgment_markdown: str | None = None
    maturity: str = "draft"
    status: str = "draft"
    score: float | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


SKILL_MATURITY_VALUES = {"draft", "validated", "deprecated"}


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return json.loads(json.dumps(value, ensure_ascii=False))
    return {}


def _skill_maturity(value: Any, default: str = "draft") -> str:
    clean = str(value or default).strip().lower()
    return clean if clean in SKILL_MATURITY_VALUES else default


def _now() -> datetime:
    return datetime.now()


def _dt_to_iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _dt_from_value(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except Exception:
        return None


def _registry_root() -> str:
    path = os.path.join(PROJECT_ROOT, "instance", "biolab_registry")
    os.makedirs(path, exist_ok=True)
    return path


def _workers_root() -> str:
    path = os.path.join(_registry_root(), "workers")
    os.makedirs(path, exist_ok=True)
    return path


def _worker_dir(worker_id: int) -> str:
    path = os.path.join(_workers_root(), str(max(0, int(worker_id or 0))))
    os.makedirs(path, exist_ok=True)
    return path


WORKER_WORKSPACE_TEXT_LIMIT_BYTES = 2 * 1024 * 1024


def _resolve_worker_workspace_path(worker_db_id: int, relative_path: str = "") -> tuple[Path, Path, str]:
    """Resolve a UI workspace path without allowing traversal or symlink escape."""
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        raise ValueError("worker_id must be positive")
    raw = str(relative_path or "").strip().replace("\\", "/")
    if raw.startswith("/") or any(part in {"", ".", ".."} for part in raw.split("/") if raw):
        raise ValueError("relative_path must stay inside the Specialist workspace")
    root = Path(_worker_dir(safe_worker_id)).resolve()
    target = (root / raw).resolve() if raw else root
    try:
        normalized = target.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError("relative_path must stay inside the Specialist workspace") from exc
    return root, target, "" if normalized == "." else normalized


def list_worker_workspace_directory(*, worker_db_id: int, relative_path: str = "") -> dict[str, Any]:
    worker = get_worker_record(int(worker_db_id or 0))
    if worker is None:
        raise FileNotFoundError("Specialist not found")
    _root, directory, normalized = _resolve_worker_workspace_path(worker_db_id, relative_path)
    if not directory.exists():
        raise FileNotFoundError("Workspace directory not found")
    if not directory.is_dir():
        raise NotADirectoryError("Workspace path is not a directory")

    entries: list[dict[str, Any]] = []
    for child in directory.iterdir():
        try:
            is_symlink = child.is_symlink()
            is_dir = child.is_dir() and not is_symlink
            is_file = child.is_file() and not is_symlink
            stat = child.stat(follow_symlinks=False)
            child_relative = child.relative_to(_root).as_posix()
            has_children = False
            if is_dir:
                try:
                    has_children = next(child.iterdir(), None) is not None
                except OSError:
                    has_children = False
            entries.append({
                "name": child.name,
                "relative_path": child_relative,
                "kind": "directory" if is_dir else ("file" if is_file else "symlink"),
                "is_file": is_file,
                "has_children": has_children,
                "size_bytes": int(stat.st_size) if is_file else None,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "editable": bool(is_file and int(stat.st_size) <= WORKER_WORKSPACE_TEXT_LIMIT_BYTES),
            })
        except OSError:
            continue
    entries.sort(key=lambda item: (item["kind"] != "directory", str(item["name"]).lower()))
    return {
        "worker_id": int(worker_db_id),
        "workspace_path": "/workspace",
        "relative_path": normalized,
        "entries": entries,
    }


def read_worker_workspace_file(*, worker_db_id: int, relative_path: str) -> dict[str, Any]:
    worker = get_worker_record(int(worker_db_id or 0))
    if worker is None:
        raise FileNotFoundError("Specialist not found")
    _root, target, normalized = _resolve_worker_workspace_path(worker_db_id, relative_path)
    if not normalized or not target.exists():
        raise FileNotFoundError("Workspace file not found")
    if not target.is_file() or target.is_symlink():
        raise IsADirectoryError("Workspace path is not an editable file")
    size = int(target.stat().st_size)
    if size > WORKER_WORKSPACE_TEXT_LIMIT_BYTES:
        raise ValueError(f"File is larger than {WORKER_WORKSPACE_TEXT_LIMIT_BYTES} bytes")
    raw = target.read_bytes()
    if b"\x00" in raw:
        raise UnicodeError("Binary files cannot be edited as text")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnicodeError("File is not UTF-8 text") from exc
    return {
        "worker_id": int(worker_db_id),
        "workspace_path": "/workspace",
        "relative_path": normalized,
        "mounted_path": f"/workspace/{normalized}",
        "size_bytes": size,
        "content": content,
    }


def write_worker_workspace_file(*, worker_db_id: int, relative_path: str, content: str) -> dict[str, Any]:
    current = read_worker_workspace_file(worker_db_id=worker_db_id, relative_path=relative_path)
    encoded = str(content).encode("utf-8")
    if len(encoded) > WORKER_WORKSPACE_TEXT_LIMIT_BYTES:
        raise ValueError(f"Content is larger than {WORKER_WORKSPACE_TEXT_LIMIT_BYTES} bytes")
    _root, target, normalized = _resolve_worker_workspace_path(worker_db_id, relative_path)
    _write_text_atomic(str(target), str(content))
    current.update({
        "relative_path": normalized,
        "mounted_path": f"/workspace/{normalized}",
        "size_bytes": len(encoded),
        "content": str(content),
        "modified_at": datetime.fromtimestamp(target.stat().st_mtime).isoformat(),
    })
    return current


def _workspace_entry_name(value: Any) -> str:
    name = str(value or "").strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError("name must be one file or directory name")
    return name


def create_worker_workspace_entry(
    *,
    worker_db_id: int,
    parent_path: str,
    name: str,
    kind: str,
    content: str = "",
) -> dict[str, Any]:
    if get_worker_record(int(worker_db_id or 0)) is None:
        raise FileNotFoundError("Specialist not found")
    root, parent, normalized_parent = _resolve_worker_workspace_path(worker_db_id, parent_path)
    if not parent.exists() or not parent.is_dir():
        raise NotADirectoryError("Parent workspace directory not found")
    clean_name = _workspace_entry_name(name)
    target = parent / clean_name
    resolved_target = target.resolve()
    try:
        relative = resolved_target.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError("Workspace entry must stay inside the Specialist workspace") from exc
    if target.exists() or target.is_symlink():
        raise FileExistsError("A workspace entry with this name already exists")
    clean_kind = str(kind or "file").strip().lower()
    if clean_kind == "directory":
        target.mkdir()
    elif clean_kind == "file":
        encoded = str(content).encode("utf-8")
        if len(encoded) > WORKER_WORKSPACE_TEXT_LIMIT_BYTES:
            raise ValueError(f"Content is larger than {WORKER_WORKSPACE_TEXT_LIMIT_BYTES} bytes")
        _write_text_atomic(str(target), str(content))
    else:
        raise ValueError("kind must be file or directory")
    return {
        "worker_id": int(worker_db_id),
        "workspace_path": "/workspace",
        "parent_path": normalized_parent,
        "relative_path": relative,
        "mounted_path": f"/workspace/{relative}",
        "name": clean_name,
        "kind": clean_kind,
    }


def rename_worker_workspace_entry(*, worker_db_id: int, relative_path: str, new_name: str) -> dict[str, Any]:
    if get_worker_record(int(worker_db_id or 0)) is None:
        raise FileNotFoundError("Specialist not found")
    root, target, normalized = _resolve_worker_workspace_path(worker_db_id, relative_path)
    lexical_target = root / str(relative_path or "").replace("/", os.sep)
    if not normalized or not lexical_target.exists():
        raise FileNotFoundError("Workspace entry not found")
    if lexical_target.is_symlink():
        raise ValueError("Symbolic links cannot be renamed from the workspace editor")
    clean_name = _workspace_entry_name(new_name)
    destination = target.parent / clean_name
    resolved_destination = destination.resolve()
    try:
        destination_relative = resolved_destination.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError("Workspace entry must stay inside the Specialist workspace") from exc
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("A workspace entry with this name already exists")
    os.replace(target, destination)
    return {
        "worker_id": int(worker_db_id),
        "workspace_path": "/workspace",
        "previous_relative_path": normalized,
        "relative_path": destination_relative,
        "mounted_path": f"/workspace/{destination_relative}",
        "name": clean_name,
        "kind": "directory" if destination.is_dir() else "file",
    }


def delete_worker_workspace_entry(*, worker_db_id: int, relative_path: str) -> dict[str, Any]:
    if get_worker_record(int(worker_db_id or 0)) is None:
        raise FileNotFoundError("Specialist not found")
    root, target, normalized = _resolve_worker_workspace_path(worker_db_id, relative_path)
    lexical_target = root / str(relative_path or "").replace("/", os.sep)
    if not normalized or not lexical_target.exists():
        raise FileNotFoundError("Workspace entry not found")
    if lexical_target.is_symlink():
        raise ValueError("Symbolic links cannot be deleted from the workspace editor")
    kind = "directory" if target.is_dir() else "file"
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {
        "worker_id": int(worker_db_id),
        "workspace_path": "/workspace",
        "relative_path": normalized,
        "mounted_path": f"/workspace/{normalized}",
        "kind": kind,
        "deleted": True,
    }


def _workers_index_path() -> str:
    return os.path.join(_registry_root(), "workers_index.json")


def _worker_json_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "worker.json")


def _packages_jsonl_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "packages.jsonl")



def _agents_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "AGENTS.md")


def _soul_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "SOUL.md")


def _identity_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "IDENTITY.md")


def _user_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "USER.md")


def _experience_pack_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "MEMORY.md")


def _legacy_experience_pack_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "EXPERIENCE.md")


def _tool_notes_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "TOOLS.md")


def _legacy_tool_notes_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "TOOL_NOTES.md")


def _skill_cards_jsonl_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "skill_cards.jsonl")


def _skill_runs_jsonl_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "skill_runs.jsonl")


def _installs_jsonl_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "installs.jsonl")


def _snapshots_json_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), "snapshots.json")


def _analysis_experience_path(worker_id: int) -> str:
    return os.path.join(_worker_dir(worker_id), ".analysis_exp.md")


def _skills_root(worker_id: int) -> str:
    path = os.path.join(_worker_dir(worker_id), "skills")
    os.makedirs(path, exist_ok=True)
    return path


def _skill_dir(worker_id: int, skill_id: str) -> str:
    clean_skill_id = _worker_skill_id_or_raise(skill_id)
    root = Path(_skills_root(worker_id)).resolve()
    path_obj = (root / clean_skill_id).resolve()
    try:
        path_obj.relative_to(root)
    except ValueError as exc:
        raise ValueError("skill_id must stay under worker skills directory") from exc
    os.makedirs(str(path_obj), exist_ok=True)
    return str(path_obj)


def _worker_skill_json_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "skill.json")


def _worker_skill_prompt_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "prompt.md")


def _worker_skill_examples_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "examples.md")


def _worker_skill_agent_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "SKILL.md")


def _worker_skill_source_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "skill.source.json")


def _worker_skill_legacy_source_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "source.json")


def _worker_skill_manifest_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "syrbio.skill.json")


def _worker_skill_state_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "skill.state.json")


def _worker_skill_lock_path(worker_id: int, skill_id: str) -> str:
    return os.path.join(_skill_dir(worker_id, skill_id), "skill.lock.json")


def _agent_skill_name(value: Any) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(value or "").strip().lower()).strip("-")
    cleaned = re.sub(r"-+", "-", cleaned)
    return (cleaned or "worker-skill")[:64]


def _is_safe_worker_skill_id(value: Any) -> bool:
    clean = str(value or "").strip()
    if not clean or len(clean) > 128 or "\x00" in clean:
        return False
    if "/" in clean or "\\" in clean or clean in {".", ".."}:
        return False
    if Path(clean).is_absolute() or ".." in Path(clean).parts:
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", clean))


def _worker_skill_id_or_raise(value: Any) -> str:
    clean = str(value or "").strip()
    if not _is_safe_worker_skill_id(clean):
        raise ValueError("skill_id must be a safe relative identifier")
    return clean


def _dedupe_worker_skill_id(worker_id: int, skill_id: str) -> str:
    clean = _worker_skill_id_or_raise(skill_id)
    root = Path(_skills_root(worker_id)).resolve()
    if not (root / clean).exists():
        return clean
    base = clean[:96].strip(".-_") or "worker-skill"
    counter = 2
    while True:
        candidate = f"{base[:120 - len(str(counter))]}-{counter}"
        if not (root / candidate).exists():
            return candidate
        counter += 1


def _frontmatter_escape(value: Any) -> str:
    return str(value or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()


def _build_agent_skill_markdown(
    *,
    skill_id: str,
    display_name: str,
    description: str,
    prompt_markdown: str,
    examples_markdown: str = "",
) -> str:
    body_parts = [str(prompt_markdown or "").strip()]
    examples = str(examples_markdown or "").strip()
    if examples:
        body_parts.append("## Examples\n\n" + examples)
    body = "\n\n".join(part for part in body_parts if part).strip() or "Use this skill when its description matches the worker task."
    return (
        "---\n"
        f"name: {_agent_skill_name(skill_id)}\n"
        f"description: \"{_frontmatter_escape(description or display_name or skill_id)}\"\n"
        "metadata: {\"syrbiogpt\": {\"workerScoped\": true, \"format\": \"worker-skill-v1\"}}\n"
        "---\n\n"
        f"{body}\n"
    )


def _split_agent_skill_markdown(raw: str) -> tuple[dict[str, str], str]:
    text = str(raw or "")
    if not text.startswith("---"):
        return {}, text.strip()
    try:
        _start, rest = text.split("---", 1)
        frontmatter_text, body = rest.split("---", 1)
    except ValueError:
        return {}, text.strip()
    fields: dict[str, str] = {}
    for line in frontmatter_text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key in {"name", "description"}:
            fields[key] = value.strip().strip('"').strip("'")
    return fields, body.strip()


def _read_json(path: str, default: Any = None) -> Any:
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _read_jsonl(path: str) -> list[dict[str, Any]]:
    if not path or not os.path.exists(path):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if isinstance(payload, dict):
                    rows.append(payload)
    except Exception:
        return []
    return rows


def _write_json_atomic(path: str, payload: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
    os.replace(tmp_path, path)


def _write_jsonl_atomic(path: str, rows: list[dict[str, Any]]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp_path, path)


def _append_jsonl_atomic(path: str, row: dict[str, Any]) -> None:
    rows = _read_jsonl(path)
    rows.append(row)
    _write_jsonl_atomic(path, rows)


def _write_text_atomic(path: str, text: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(str(text or ""))
    os.replace(tmp_path, path)


def _read_text_file(path: str) -> str:
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
    except Exception:
        return ""
    return ""


def _write_default_text_if_missing(path: str, text: str) -> None:
    if not os.path.exists(path):
        _write_text_atomic(path, str(text or "").rstrip() + "\n")


def ensure_worker_openclaw_workspace(worker: RegistryWorker | None) -> None:
    """Ensure a saved worker directory looks like an OpenClaw workspace.

    The worker registry directory is the worker's canonical workspace. It uses
    OpenClaw-compatible filenames so imported AgentSkills can refer to familiar
    promotion targets without writing to the repo root.
    """
    if worker is None or int(worker.id or 0) <= 0:
        return
    worker_id = int(worker.id)
    name = str(worker.worker_name or f"Worker {worker_id}").strip()
    worker_type = str(worker.worker_type or "worker").strip()
    persona = str(worker.persona_prompt or "").strip()
    _worker_dir(worker_id)
    _skills_root(worker_id)
    worker_json_path = _worker_json_path(worker_id)
    current_payload = _read_json(worker_json_path, default=None)
    if isinstance(current_payload, dict):
        merged_payload = _merge_worker_runtime_context(current_payload)
        if merged_payload != current_payload:
            _write_json_atomic(worker_json_path, merged_payload)
    _write_default_text_if_missing(
        _agents_path(worker_id),
        (
            f"# AGENTS.md - {name}\n\n"
            "This is the OpenClaw-style workspace for this syrBioGPT worker.\n\n"
            "- Treat `/workspace` as this worker's own workspace inside containers.\n"
            "- Treat `/workspace/project_data` as the mounted BioLab project data directory. If the host project has a `project_data/` subfolder, that subfolder is mounted here directly.\n"
            "- Write analysis outputs under `/workspace/project_data`; keep worker identity, skills, MEMORY.md, TOOLS.md, and notes under `/workspace`.\n"
            "- Only update MEMORY.md or TOOLS.md when explicitly recording durable worker knowledge; do not auto-convert every run into memory.\n"
            "- Keep worker skills under skills/.\n"
        ),
    )
    _write_default_text_if_missing(
        _soul_path(worker_id),
        f"# SOUL.md - {name}\n\n{persona or f'You are a helpful expert worker for {worker_type}.'}\n",
    )
    _write_default_text_if_missing(
        _identity_path(worker_id),
        f"# IDENTITY.md\n\n- **Name:** {name}\n- **Worker type:** {worker_type}\n- **Worker ID:** {worker_id}\n",
    )
    _write_default_text_if_missing(
        _user_path(worker_id),
        "# USER.md\n\n- **User:** project owner / current BioLab user\n",
    )
    _write_default_text_if_missing(
        _experience_pack_path(worker_id),
        f"# MEMORY.md - {name}\n\nThis is the worker's long-term memory: project learnings, mistakes, fixes, reusable judgment, and promoted self-improvement notes.\n",
    )
    _write_default_text_if_missing(
        _tool_notes_path(worker_id),
        (
            f"# TOOLS.md - {name}\n\n"
            "Record environment facts only: executable paths and versions, package managers, installed package versions, "
            "mount/workspace paths, supported capabilities, and verified runtime limitations.\n\n"
            "Do not put persona, project goals, scientific methods, task workflows, or reusable operating instructions here; "
            "use SOUL.md, Project Map, or a Skill instead.\n"
        ),
    )


def _load_index() -> dict[str, Any]:
    payload = _read_json(_workers_index_path(), default=None)
    if isinstance(payload, dict):
        workers = payload.get("workers")
        if not isinstance(workers, list):
            payload["workers"] = []
        payload["next_worker_id"] = max(1, int(payload.get("next_worker_id") or 1))
        return payload
    return {
        "schema_version": 1,
        "generated_at": _dt_to_iso(_now()),
        "next_worker_id": 1,
        "workers": [],
    }


def _save_index(payload: dict[str, Any]) -> None:
    payload = dict(payload or {})
    payload["schema_version"] = 1
    payload["generated_at"] = _dt_to_iso(_now())
    workers = payload.get("workers")
    if not isinstance(workers, list):
        workers = []
    payload["workers"] = workers
    payload["next_worker_id"] = max(1, int(payload.get("next_worker_id") or 1))
    _write_json_atomic(_workers_index_path(), payload)


def _worker_to_payload(worker: RegistryWorker) -> dict[str, Any]:
    return {
        "id": int(worker.id),
        "worker_name": str(worker.worker_name or "").strip(),
        "worker_type": str(worker.worker_type or "").strip(),
        "persona_prompt": str(worker.persona_prompt or "").strip(),
        "is_saved": bool(worker.is_saved),
        "created_at": _dt_to_iso(worker.created_at) or _dt_to_iso(_now()),
        "updated_at": _dt_to_iso(worker.updated_at),
        "docker_image_id": str(worker.docker_image_id or "").strip() or None,
        "runtime": dict(WORKER_RUNTIME_DEFAULTS),
        "context": dict(WORKER_CONTEXT_DEFAULTS),
    }


def _merge_worker_runtime_context(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return worker payload with runtime/context defaults filled in.

    ``worker.json`` is the worker's canonical config file. Older workers may
    only have identity/registry fields, so fill missing runtime/context keys
    without discarding future custom values.
    """
    merged = dict(payload or {})
    runtime = dict(WORKER_RUNTIME_DEFAULTS)
    if isinstance(merged.get("runtime"), dict):
        runtime.update({k: v for k, v in merged["runtime"].items() if v is not None})
    context = dict(WORKER_CONTEXT_DEFAULTS)
    if isinstance(merged.get("context"), dict):
        context.update({k: v for k, v in merged["context"].items() if v is not None})
    merged["runtime"] = runtime
    merged["context"] = context
    return merged


def get_worker_runtime_settings(worker_id: int) -> dict[str, str]:
    """Return runtime paths from worker.json, falling back to OpenClaw-style defaults."""
    try:
        safe_worker_id = int(worker_id or 0)
    except Exception:
        safe_worker_id = 0
    payload = _load_worker_payload(safe_worker_id) if safe_worker_id > 0 else None
    runtime = _merge_worker_runtime_context(payload).get("runtime") or {}
    settings: dict[str, str] = {}
    for key, default_value in WORKER_RUNTIME_DEFAULTS.items():
        value = str(runtime.get(key) or default_value).strip() or default_value
        settings[key] = value
    return settings


def get_worker_context_settings(worker_id: int) -> dict[str, Any]:
    """Return context/bootstrap settings from worker.json with defaults."""
    try:
        safe_worker_id = int(worker_id or 0)
    except Exception:
        safe_worker_id = 0
    payload = _load_worker_payload(safe_worker_id) if safe_worker_id > 0 else None
    context = _merge_worker_runtime_context(payload).get("context") or {}
    files = context.get("bootstrap_files")
    if not isinstance(files, list):
        files = list(WORKER_CONTEXT_DEFAULTS["bootstrap_files"])
    return {"bootstrap_files": [str(item) for item in files if str(item or "").strip()]}


def _worker_from_payload(payload: dict[str, Any] | None) -> RegistryWorker | None:
    if not isinstance(payload, dict):
        return None
    try:
        worker_id = int(payload.get("id") or 0)
    except Exception:
        worker_id = 0
    if worker_id <= 0:
        return None
    return RegistryWorker(
        id=worker_id,
        worker_name=str(payload.get("worker_name") or "").strip(),
        worker_type=str(payload.get("worker_type") or "").strip(),
        persona_prompt=str(payload.get("persona_prompt") or "").strip(),
        is_saved=bool(payload.get("is_saved")),
        created_at=_dt_from_value(payload.get("created_at")),
        updated_at=_dt_from_value(payload.get("updated_at")),
        docker_image_id=(str(payload.get("docker_image_id") or "").strip() or None),
    )


def _package_to_payload(row: RegistryPackageProfile) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "worker_db_id": int(row.worker_db_id),
        "package_name": str(row.package_name or "").strip().lower(),
        "package_type": str(row.package_type or "python").strip().lower() or "python",
        "version_installed": str(row.version_installed or "").strip() or None,
        "source": str(row.source or "install").strip()[:32] or "install",
        "install_count": max(0, int(row.install_count or 0)),
        "notes": str(row.notes or "").strip() or None,
        "first_seen_at": _dt_to_iso(row.first_seen_at),
        "last_seen_at": _dt_to_iso(row.last_seen_at),
    }


def _package_from_payload(payload: dict[str, Any] | None) -> RegistryPackageProfile | None:
    if not isinstance(payload, dict):
        return None
    try:
        row_id = int(payload.get("id") or 0)
        worker_db_id = int(payload.get("worker_db_id") or 0)
    except Exception:
        return None
    if row_id <= 0 or worker_db_id <= 0:
        return None
    return RegistryPackageProfile(
        id=row_id,
        worker_db_id=worker_db_id,
        package_name=str(payload.get("package_name") or "").strip().lower(),
        package_type=str(payload.get("package_type") or "python").strip().lower() or "python",
        version_installed=str(payload.get("version_installed") or "").strip() or None,
        source=str(payload.get("source") or "install").strip() or "install",
        install_count=max(0, int(payload.get("install_count") or 0)),
        notes=str(payload.get("notes") or "").strip() or None,
        first_seen_at=_dt_from_value(payload.get("first_seen_at")),
        last_seen_at=_dt_from_value(payload.get("last_seen_at")),
    )


def _skill_card_to_payload(row: RegistrySkillCard) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "worker_db_id": int(row.worker_db_id),
        "skill_type": str(row.skill_type or "analysis").strip().lower() or "analysis",
        "title": str(row.title or "").strip() or None,
        "summary": str(row.summary or "").strip() or None,
        "source_kind": str(row.source_kind or "").strip() or None,
        "source_ref": str(row.source_ref or "").strip() or None,
        "workflow_run_id": int(row.workflow_run_id) if row.workflow_run_id else None,
        "project_path": str(row.project_path or "").strip() or None,
        "inputs_json": [str(x) for x in (row.inputs_json or [])][:100],
        "steps_json": [str(x) for x in (row.steps_json or [])][:200],
        "code_template": str(row.code_template or "").strip() or None,
        "recommended_packages_json": [str(x) for x in (row.recommended_packages_json or [])][:100],
        "outputs_json": [str(x) for x in (row.outputs_json or [])][:100],
        "pitfalls_json": [str(x) for x in (row.pitfalls_json or [])][:100],
        "triggers_json": _json_dict(row.triggers_json),
        "environment_json": _json_dict(row.environment_json),
        "input_contract_json": _json_dict(row.input_contract_json),
        "output_contract_json": _json_dict(row.output_contract_json),
        "judgment_markdown": str(row.judgment_markdown or "").strip() or None,
        "maturity": _skill_maturity(row.maturity),
        "status": str(row.status or "draft").strip().lower() or "draft",
        "score": row.score,
        "created_at": _dt_to_iso(row.created_at) or _dt_to_iso(_now()),
        "updated_at": _dt_to_iso(row.updated_at),
    }


def _skill_card_from_payload(payload: dict[str, Any] | None) -> RegistrySkillCard | None:
    if not isinstance(payload, dict):
        return None
    try:
        row_id = int(payload.get("id") or 0)
        worker_db_id = int(payload.get("worker_db_id") or 0)
    except Exception:
        return None
    if row_id <= 0 or worker_db_id <= 0:
        return None
    workflow_run_id = None
    try:
        workflow_run_id = int(payload.get("workflow_run_id") or 0) or None
    except Exception:
        workflow_run_id = None
    return RegistrySkillCard(
        id=row_id,
        worker_db_id=worker_db_id,
        skill_type=str(payload.get("skill_type") or "analysis").strip().lower() or "analysis",
        title=str(payload.get("title") or "").strip() or None,
        summary=str(payload.get("summary") or "").strip() or None,
        source_kind=str(payload.get("source_kind") or "").strip() or None,
        source_ref=str(payload.get("source_ref") or "").strip() or None,
        workflow_run_id=workflow_run_id,
        project_path=str(payload.get("project_path") or "").strip() or None,
        inputs_json=[str(x) for x in (payload.get("inputs_json") or [])],
        steps_json=[str(x) for x in (payload.get("steps_json") or [])],
        code_template=str(payload.get("code_template") or "").strip() or None,
        recommended_packages_json=[str(x) for x in (payload.get("recommended_packages_json") or [])],
        outputs_json=[str(x) for x in (payload.get("outputs_json") or [])],
        pitfalls_json=[str(x) for x in (payload.get("pitfalls_json") or [])],
        triggers_json=_json_dict(payload.get("triggers_json") or payload.get("triggers")),
        environment_json=_json_dict(payload.get("environment_json") or payload.get("environment")),
        input_contract_json=_json_dict(payload.get("input_contract_json") or payload.get("input_contract")),
        output_contract_json=_json_dict(payload.get("output_contract_json") or payload.get("output_contract")),
        judgment_markdown=str(payload.get("judgment_markdown") or "").strip() or None,
        maturity=_skill_maturity(payload.get("maturity")),
        status=str(payload.get("status") or "draft").strip().lower() or "draft",
        score=(float(payload["score"]) if payload.get("score") is not None else None),
        created_at=_dt_from_value(payload.get("created_at")),
        updated_at=_dt_from_value(payload.get("updated_at")),
    )


def _load_worker_payload(worker_id: int) -> dict[str, Any] | None:
    return _read_json(_worker_json_path(worker_id), default=None)


def _save_worker(worker: RegistryWorker) -> RegistryWorker:
    payload = _worker_to_payload(worker)
    _write_json_atomic(_worker_json_path(worker.id), payload)

    index = _load_index()
    summaries = index.get("workers") or []
    next_summaries: list[dict[str, Any]] = []
    replaced = False
    for item in summaries:
        if not isinstance(item, dict):
            continue
        if int(item.get("id") or 0) == int(worker.id):
            next_summaries.append(payload)
            replaced = True
        else:
            next_summaries.append(item)
    if not replaced:
        next_summaries.append(payload)
    next_summaries.sort(key=lambda item: int(item.get("id") or 0))
    index["workers"] = next_summaries
    index["next_worker_id"] = max(int(index.get("next_worker_id") or 1), int(worker.id) + 1)
    _save_index(index)
    ensure_worker_openclaw_workspace(worker)
    return worker


def _load_package_rows(worker_id: int) -> list[RegistryPackageProfile]:
    rows = [_package_from_payload(item) for item in _read_jsonl(_packages_jsonl_path(worker_id))]
    return [row for row in rows if row is not None]


def _save_package_rows(worker_id: int, rows: list[RegistryPackageProfile]) -> None:
    payload = [_package_to_payload(row) for row in rows]
    _write_jsonl_atomic(_packages_jsonl_path(worker_id), payload)


def _load_skill_card_rows(worker_id: int) -> list[RegistrySkillCard]:
    rows = [_skill_card_from_payload(item) for item in _read_jsonl(_skill_cards_jsonl_path(worker_id))]
    return [row for row in rows if row is not None]


def _save_skill_card_rows(worker_id: int, rows: list[RegistrySkillCard]) -> None:
    payload = [_skill_card_to_payload(row) for row in rows]
    _write_jsonl_atomic(_skill_cards_jsonl_path(worker_id), payload)


def _append_install_record(worker_id: int, payload: dict[str, Any]) -> None:
    rows = _read_jsonl(_installs_jsonl_path(worker_id))
    rows.append(dict(payload or {}))
    _write_jsonl_atomic(_installs_jsonl_path(worker_id), rows)


def _list_worker_skill_dirs(worker_id: int) -> list[str]:
    # Read-only listing: do not call _skills_root() here because it creates the
    # skills directory. WorkerCenter calls count_worker_local_skills for many
    # workers while filtering saved rows; creating/checking hundreds of dirs on
    # a WSL bind mount makes /api/worker/saved feel stuck.
    root = os.path.join(_workers_root(), str(max(0, int(worker_id or 0))), "skills")
    if not os.path.isdir(root):
        return []
    out: list[str] = []
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if os.path.isdir(path):
            out.append(path)
    return out


def count_worker_local_skills(worker_id: int) -> int:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return 0
    try:
        return len(_list_worker_skill_dirs(safe_worker_id))
    except Exception:
        return 0


def _skill_ref_for_provenance(record: dict[str, Any]) -> dict[str, Any]:
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    binding = record.get("binding") if isinstance(record.get("binding"), dict) else {}
    return {
        "id": str(record.get("id") or "").strip(),
        "display_name": str(record.get("display_name") or record.get("id") or "").strip(),
        "maturity": _skill_maturity(record.get("maturity"), "validated"),
        "binding": _json_dict(binding),
        "source": _json_dict(source),
    }


def record_worker_skill_run(
    *,
    worker_id: int,
    task_id: str | None = None,
    project_path: str | None = None,
    instruction: str | None = None,
    status: str = "unknown",
    skills: list[dict[str, Any]] | None = None,
    output_files: list[str] | None = None,
    error: str | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        raise ValueError("worker_id is required")
    clean_status = str(status or "unknown").strip().lower() or "unknown"
    skill_refs = [_skill_ref_for_provenance(item) for item in (skills or []) if isinstance(item, dict)]
    payload: dict[str, Any] = {
        "id": f"skill_run_{uuid.uuid4().hex}",
        "worker_id": safe_worker_id,
        "task_id": str(task_id or "").strip() or None,
        "project_path": str(project_path or "").strip() or None,
        "instruction": str(instruction or "").strip()[:2000],
        "status": clean_status,
        "skills": skill_refs,
        "output_files": [str(item).strip() for item in (output_files or []) if str(item).strip()],
        "error": str(error or "").strip()[:2000] or None,
        "run_id": int(run_id) if isinstance(run_id, int) and run_id > 0 else None,
        "created_at": _dt_to_iso(_now()),
    }
    _append_jsonl_atomic(_skill_runs_jsonl_path(safe_worker_id), payload)
    return payload


def list_worker_skill_runs(worker_id: int, *, limit: int = 100) -> list[dict[str, Any]]:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return []
    rows = _read_jsonl(_skill_runs_jsonl_path(safe_worker_id))
    safe_limit = max(1, min(int(limit or 100), 5000))
    return list(reversed(rows[-safe_limit:]))


def _ensure_seeded_from_legacy_db() -> None:
    index = _load_index()
    if index.get("workers"):
        return
    db = None
    try:
        from backend.services.shared.runtime_context_service import get_worker_db_objects
        db, SavedWorkerModel, _, _, _, _ = get_worker_db_objects()
        from backend.models import WorkerPackageProfileModel

        if db is None or SavedWorkerModel is None:
            return

        workers = db.session.query(SavedWorkerModel).order_by(SavedWorkerModel.id.asc()).all()
        if not workers:
            return
        for legacy in workers:
            worker = RegistryWorker(
                id=int(getattr(legacy, "id", 0) or 0),
                worker_name=str(getattr(legacy, "worker_name", "") or "").strip(),
                worker_type=str(getattr(legacy, "worker_type", "") or "").strip(),
                persona_prompt=str(getattr(legacy, "persona_prompt", "") or "").strip(),
                is_saved=bool(getattr(legacy, "is_saved", False)),
                created_at=_dt_from_value(getattr(legacy, "created_at", None)),
                docker_image_id=str(getattr(legacy, "docker_image_id", "") or "").strip() or None,
            )
            if worker.id <= 0:
                continue
            _save_worker(worker)

            pkg_rows = (
                db.session.query(WorkerPackageProfileModel)
                .filter_by(worker_db_id=worker.id)
                .order_by(WorkerPackageProfileModel.id.asc())
                .all()
            )
            packages: list[RegistryPackageProfile] = []
            for pkg in pkg_rows:
                packages.append(
                    RegistryPackageProfile(
                        id=int(getattr(pkg, "id", 0) or 0),
                        worker_db_id=worker.id,
                        package_name=str(getattr(pkg, "package_name", "") or "").strip().lower(),
                        package_type=str(getattr(pkg, "package_type", "python") or "python").strip().lower(),
                        version_installed=str(getattr(pkg, "version_installed", "") or "").strip() or None,
                        source=str(getattr(pkg, "source", "install") or "install").strip(),
                        install_count=int(getattr(pkg, "install_count", 0) or 0),
                        notes=str(getattr(pkg, "notes", "") or "").strip() or None,
                        first_seen_at=_dt_from_value(getattr(pkg, "first_seen_at", None)),
                        last_seen_at=_dt_from_value(getattr(pkg, "last_seen_at", None)),
                    )
                )
            _save_package_rows(worker.id, packages)

    except Exception:
        return
    finally:
        try:
            if db is not None:
                db.session.remove()
        except Exception:
            pass


def list_worker_records(
    *,
    saved_only: bool = False,
    query_text: str = "",
    limit: int = 100,
    include_local_skills_for_saved: bool = True,
) -> list[RegistryWorker]:
    _ensure_seeded_from_legacy_db()
    index = _load_index()
    items = index.get("workers") or []
    query_key = str(query_text or "").strip().lower()
    rows = [_worker_from_payload(item) for item in items]
    workers = [row for row in rows if row is not None]
    if saved_only:
        workers = [
            row for row in workers
            if bool(row.is_saved)
            or bool(str(row.docker_image_id or "").strip())
            or (include_local_skills_for_saved and count_worker_local_skills(row.id) > 0)
        ]
    if query_key:
        workers = [
            row for row in workers
            if query_key in str(row.worker_name or "").lower()
            or query_key in str(row.worker_type or "").lower()
            or query_key in str(row.docker_image_id or "").lower()
        ]
    workers.sort(key=lambda row: (row.created_at or datetime.min, row.id), reverse=True)
    return workers[: max(1, min(int(limit or 100), 5000))]


def _get_legacy_worker_record(worker_id: int) -> RegistryWorker | None:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return None
    try:
        from backend.services.shared.runtime_context_service import get_worker_db_objects

        db, SavedWorkerModel, _, _, _, _ = get_worker_db_objects()
        if db is None or SavedWorkerModel is None:
            return None
        legacy = db.session.get(SavedWorkerModel, safe_worker_id)
        if legacy is None:
            return None
        return RegistryWorker(
            id=int(getattr(legacy, "id", 0) or 0),
            worker_name=str(getattr(legacy, "worker_name", "") or "").strip(),
            worker_type=str(getattr(legacy, "worker_type", "") or "").strip(),
            persona_prompt=str(getattr(legacy, "persona_prompt", "") or "").strip(),
            is_saved=bool(getattr(legacy, "is_saved", False)),
            created_at=_dt_from_value(getattr(legacy, "created_at", None)),
            docker_image_id=str(getattr(legacy, "docker_image_id", "") or "").strip() or None,
        )
    except Exception:
        return None


def get_worker_record(worker_id: int) -> RegistryWorker | None:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return None
    _ensure_seeded_from_legacy_db()
    worker = _worker_from_payload(_load_worker_payload(safe_worker_id))
    if worker is not None:
        return worker

    # Early file-backed registries could contain complete worker summaries in
    # workers_index.json without a matching per-worker worker.json.  Listing
    # those workers succeeds, but ID-based execution lookups would otherwise
    # return 404 when the legacy SQLAlchemy fallback is disabled (the default
    # Docker configuration).  Treat the index summary as a compatibility
    # source; later mutations still persist the canonical worker.json.
    for item in _load_index().get("workers") or []:
        if not isinstance(item, dict):
            continue
        try:
            item_worker_id = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if item_worker_id == safe_worker_id:
            worker = _worker_from_payload(item)
            if worker is not None:
                return worker

    return _get_legacy_worker_record(safe_worker_id)


def find_worker_by_name(worker_name: str, *, worker_type: str | None = None, saved_only: bool = False) -> RegistryWorker | None:
    def normalize(value: str | None) -> str:
        return re.sub(r"[\s._-]+", "", str(value or "").strip().lower())

    name_key = str(worker_name or "").strip().lower()
    type_key = normalize(worker_type)
    if not name_key:
        return None
    for worker in list_worker_records(saved_only=saved_only, limit=2000):
        if str(worker.worker_name or "").strip().lower() != name_key:
            continue
        if type_key and normalize(str(worker.worker_type or "")) != type_key:
            continue
        return worker
    return None


def create_worker_record(
    *,
    worker_name: str,
    worker_type: str,
    persona_prompt: str,
    is_saved: bool = False,
    docker_image_id: str | None = None,
    worker_id: int | None = None,
) -> RegistryWorker:
    index = _load_index()
    next_worker_id = int(worker_id or 0)
    if next_worker_id <= 0:
        next_worker_id = max(1, int(index.get("next_worker_id") or 1))
    worker = RegistryWorker(
        id=next_worker_id,
        worker_name=str(worker_name or "").strip(),
        worker_type=str(worker_type or "").strip(),
        persona_prompt=str(persona_prompt or "").strip(),
        is_saved=bool(is_saved),
        created_at=_now(),
        updated_at=_now(),
        docker_image_id=str(docker_image_id or "").strip() or None,
    )
    return _save_worker(worker)


def update_worker_record(worker_id: int, **fields: Any) -> RegistryWorker | None:
    worker = get_worker_record(worker_id)
    if worker is None:
        return None
    if "worker_name" in fields:
        worker.worker_name = str(fields.get("worker_name") or worker.worker_name).strip()
    if "worker_type" in fields:
        worker.worker_type = str(fields.get("worker_type") or worker.worker_type).strip()
    if "persona_prompt" in fields:
        worker.persona_prompt = str(fields.get("persona_prompt") or worker.persona_prompt).strip()
    if "is_saved" in fields:
        worker.is_saved = bool(fields.get("is_saved"))
    if "docker_image_id" in fields:
        worker.docker_image_id = str(fields.get("docker_image_id") or "").strip() or None
    worker.updated_at = _now()
    return _save_worker(worker)


def delete_worker_record(worker_id: int) -> bool:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return False
    worker_path = _worker_dir(safe_worker_id)
    index = _load_index()
    index["workers"] = [
        item for item in (index.get("workers") or [])
        if int((item or {}).get("id") or 0) != safe_worker_id
    ]
    _save_index(index)
    if os.path.isdir(worker_path):
        for root, dirs, files in os.walk(worker_path, topdown=False):
            for name in files:
                try:
                    os.remove(os.path.join(root, name))
                except Exception:
                    pass
            for name in dirs:
                try:
                    os.rmdir(os.path.join(root, name))
                except Exception:
                    pass
        try:
            os.rmdir(worker_path)
        except Exception:
            pass
    return True


def append_worker_install_record(
    *,
    worker_id: int,
    package_name: str,
    package_type: str,
    version_installed: str | None = None,
    install_order: int | None = None,
) -> None:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return
    _append_install_record(
        safe_worker_id,
        {
            "worker_db_id": safe_worker_id,
            "package_name": str(package_name or "").strip().lower(),
            "package_type": str(package_type or "python").strip().lower() or "python",
            "version_installed": str(version_installed or "").strip() or None,
            "install_order": int(install_order or 0),
            "install_time": _dt_to_iso(_now()),
        },
    )


def _list_legacy_package_profiles(worker_db_id: int) -> list[RegistryPackageProfile]:
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        return []
    try:
        from backend.extensions import db
        from backend.models import WorkerPackageProfileModel

        pkg_rows = (
            db.session.query(WorkerPackageProfileModel)
            .filter_by(worker_db_id=safe_worker_id)
            .order_by(WorkerPackageProfileModel.id.asc())
            .all()
        )
        return [
            RegistryPackageProfile(
                id=int(getattr(pkg, "id", 0) or 0),
                worker_db_id=safe_worker_id,
                package_name=str(getattr(pkg, "package_name", "") or "").strip().lower(),
                package_type=str(getattr(pkg, "package_type", "python") or "python").strip().lower(),
                version_installed=str(getattr(pkg, "version_installed", "") or "").strip() or None,
                source=str(getattr(pkg, "source", "install") or "install").strip(),
                install_count=int(getattr(pkg, "install_count", 0) or 0),
                notes=str(getattr(pkg, "notes", "") or "").strip() or None,
                first_seen_at=_dt_from_value(getattr(pkg, "first_seen_at", None)),
                last_seen_at=_dt_from_value(getattr(pkg, "last_seen_at", None)),
            )
            for pkg in pkg_rows
        ]
    except Exception:
        return []


def list_package_profiles(*, worker_db_id: int, limit: int = 100) -> list[RegistryPackageProfile]:
    rows = _load_package_rows(worker_db_id) or _list_legacy_package_profiles(worker_db_id)
    rows.sort(
        key=lambda row: (
            row.last_seen_at or datetime.min,
            int(row.install_count or 0),
            row.id,
        ),
        reverse=True,
    )
    return rows[: max(1, min(int(limit or 100), 500))]


def upsert_package_profile(
    *,
    worker_db_id: int,
    package_name: str,
    package_type: str = "python",
    version: str | None = None,
    source: str = "install",
    notes: str | None = None,
    increment_count: bool = True,
    observed_install_count: int | None = None,
) -> RegistryPackageProfile | None:
    safe_worker_id = int(worker_db_id or 0)
    pkg_name = str(package_name or "").strip().lower()
    pkg_type = str(package_type or "python").strip().lower() or "python"
    if safe_worker_id <= 0 or not pkg_name:
        return None
    rows = _load_package_rows(safe_worker_id)
    now = _now()
    target = None
    for row in rows:
        if row.package_name == pkg_name and row.package_type == pkg_type:
            target = row
            break
    if target is None:
        next_id = max([row.id for row in rows] or [0]) + 1
        target = RegistryPackageProfile(
            id=next_id,
            worker_db_id=safe_worker_id,
            package_name=pkg_name,
            package_type=pkg_type,
            version_installed=(str(version).strip() if version else None),
            source=str(source or "install").strip()[:32] or "install",
            install_count=1,
            notes=str(notes or "").strip() or None,
            first_seen_at=now,
            last_seen_at=now,
        )
        rows.append(target)
    else:
        if version:
            target.version_installed = str(version).strip()[:64]
        target.source = str(source or target.source or "install").strip()[:32] or "install"
        if increment_count:
            target.install_count = int(target.install_count or 0) + 1
        elif observed_install_count is not None:
            target.install_count = max(int(target.install_count or 0), int(observed_install_count or 0))
        if notes:
            target.notes = str(notes).strip()
        if target.first_seen_at is None:
            target.first_seen_at = now
        target.last_seen_at = now
    _save_package_rows(safe_worker_id, rows)
    return target


def read_experience_pack(*, worker_db_id: int, include_legacy_cards: bool = True) -> str:
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        return ""
    worker = get_worker_record(safe_worker_id)
    ensure_worker_openclaw_workspace(worker)
    path = _experience_pack_path(safe_worker_id)
    text = _read_text_file(path)
    if not text.strip():
        legacy_text = _read_text_file(_legacy_experience_pack_path(safe_worker_id))
        if legacy_text.strip():
            text = legacy_text
            _write_text_atomic(path, text.rstrip() + "\n")
    if not text.strip():
        name = str(getattr(worker, "worker_name", "") or f"Worker {safe_worker_id}").strip()
        text = f"# MEMORY.md - {name}\n\nThis is the worker's long-term memory: project learnings, mistakes, fixes, reusable judgment, and promoted self-improvement notes.\n"
    return text


def write_experience_pack(*, worker_db_id: int, content: str) -> str:
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        return ""
    ensure_worker_openclaw_workspace(get_worker_record(safe_worker_id))
    text = str(content or "").strip()
    if not text:
        text = read_experience_pack(worker_db_id=safe_worker_id, include_legacy_cards=False).strip()
    _write_text_atomic(_experience_pack_path(safe_worker_id), text.rstrip() + "\n")
    return text.rstrip() + "\n"


def read_tool_notes(*, worker_db_id: int) -> str:
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        return ""
    worker = get_worker_record(safe_worker_id)
    ensure_worker_openclaw_workspace(worker)
    path = _tool_notes_path(safe_worker_id)
    text = _read_text_file(path)
    if not text.strip():
        legacy_text = _read_text_file(_legacy_tool_notes_path(safe_worker_id))
        if legacy_text.strip():
            text = legacy_text
            _write_text_atomic(path, text.rstrip() + "\n")
    if not text.strip():
        name = str(getattr(worker, "worker_name", "") or f"Worker {safe_worker_id}").strip()
        text = (
            f"# TOOLS.md - {name}\n\n"
            "Record environment facts only: executable paths and versions, package managers, installed package versions, "
            "mount/workspace paths, supported capabilities, and verified runtime limitations.\n\n"
            "Do not put persona, project goals, scientific methods, task workflows, or reusable operating instructions here; "
            "use SOUL.md, Project Map, or a Skill instead.\n"
        )
    return text


def write_tool_notes(*, worker_db_id: int, content: str) -> str:
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        return ""
    ensure_worker_openclaw_workspace(get_worker_record(safe_worker_id))
    text = str(content or "").strip()
    if not text:
        text = read_tool_notes(worker_db_id=safe_worker_id).strip()
    _write_text_atomic(_tool_notes_path(safe_worker_id), text.rstrip() + "\n")
    return text.rstrip() + "\n"


def append_experience_pack_entry(
    *,
    worker_db_id: int,
    title: str,
    body: str,
    source: str | None = None,
) -> str:
    safe_worker_id = int(worker_db_id or 0)
    if safe_worker_id <= 0:
        return ""
    current = read_experience_pack(worker_db_id=safe_worker_id, include_legacy_cards=False).rstrip()
    clean_title = str(title or "Experience note").strip() or "Experience note"
    clean_body = str(body or "").strip() or "-"
    source_line = f"\n- Source: {str(source).strip()}" if source else ""
    entry = f"\n\n## {_dt_to_iso(_now())} — {clean_title}\n{source_line}\n\n{clean_body}\n"
    return write_experience_pack(worker_db_id=safe_worker_id, content=current + entry)


def count_experience_pack_entries(worker_id: int) -> int:
    text = read_experience_pack(worker_db_id=int(worker_id or 0), include_legacy_cards=False)
    return len(re.findall(r"^##\s+", text, flags=re.MULTILINE))


def list_skill_cards(
    *,
    worker_db_id: int,
    limit: int = 20,
    skill_type: str | None = None,
    status: str | None = None,
) -> list[RegistrySkillCard]:
    rows = _load_skill_card_rows(worker_db_id)
    type_key = str(skill_type or "").strip().lower()
    status_key = str(status or "").strip().lower()
    if type_key:
        rows = [row for row in rows if str(row.skill_type or "").strip().lower() == type_key]
    if status_key:
        rows = [row for row in rows if str(row.status or "").strip().lower() == status_key]
    rows.sort(key=lambda row: (row.updated_at or row.created_at or datetime.min, row.id), reverse=True)
    return rows[: max(1, min(int(limit or 20), 500))]


def create_skill_card(
    *,
    worker_db_id: int,
    skill_type: str = "analysis",
    title: str,
    summary: str = "",
    source_kind: str | None = None,
    source_ref: str | None = None,
    workflow_run_id: int | None = None,
    project_path: str | None = None,
    inputs: list[str] | None = None,
    steps: list[str] | None = None,
    code_template: str | None = None,
    recommended_packages: list[str] | None = None,
    outputs: list[str] | None = None,
    pitfalls: list[str] | None = None,
    triggers: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
    input_contract: dict[str, Any] | None = None,
    output_contract: dict[str, Any] | None = None,
    judgment_markdown: str | None = None,
    maturity: str = "draft",
    status: str = "draft",
    score: float | None = None,
) -> RegistrySkillCard | None:
    safe_worker_id = int(worker_db_id or 0)
    clean_title = str(title or "").strip()
    if safe_worker_id <= 0 or not clean_title:
        return None
    rows = _load_skill_card_rows(safe_worker_id)
    next_id = max([row.id for row in rows] or [0]) + 1
    now = _now()
    row = RegistrySkillCard(
        id=next_id,
        worker_db_id=safe_worker_id,
        skill_type=str(skill_type or "analysis").strip().lower() or "analysis",
        title=clean_title[:240],
        summary=str(summary or "").strip()[:4000] or None,
        source_kind=str(source_kind or "").strip() or None,
        source_ref=str(source_ref or "").strip() or None,
        workflow_run_id=int(workflow_run_id or 0) or None,
        project_path=str(project_path or "").strip() or None,
        inputs_json=[str(x) for x in (inputs or [])][:100],
        steps_json=[str(x) for x in (steps or [])][:200],
        code_template=str(code_template or "").strip()[:12000] or None,
        recommended_packages_json=[str(x) for x in (recommended_packages or [])][:100],
        outputs_json=[str(x) for x in (outputs or [])][:100],
        pitfalls_json=[str(x) for x in (pitfalls or [])][:100],
        triggers_json=_json_dict(triggers),
        environment_json=_json_dict(environment),
        input_contract_json=_json_dict(input_contract),
        output_contract_json=_json_dict(output_contract),
        judgment_markdown=str(judgment_markdown or "").strip()[:8000] or None,
        maturity=_skill_maturity(maturity),
        status=str(status or "draft").strip().lower() or "draft",
        score=score,
        created_at=now,
        updated_at=now,
    )
    rows.append(row)
    _save_skill_card_rows(safe_worker_id, rows)
    return row


def update_skill_card(
    *,
    worker_db_id: int,
    skill_card_id: int,
    **fields: Any,
) -> RegistrySkillCard | None:
    safe_worker_id = int(worker_db_id or 0)
    safe_card_id = int(skill_card_id or 0)
    if safe_worker_id <= 0 or safe_card_id <= 0:
        return None
    rows = _load_skill_card_rows(safe_worker_id)
    target = next((row for row in rows if int(row.id) == safe_card_id), None)
    if target is None:
        return None
    scalar_map = {
        "skill_type": "skill_type", "title": "title", "summary": "summary", "source_kind": "source_kind",
        "source_ref": "source_ref", "project_path": "project_path", "code_template": "code_template", "status": "status",
        "judgment_markdown": "judgment_markdown",
    }
    for key, attr in scalar_map.items():
        if key in fields:
            setattr(target, attr, str(fields.get(key) or "").strip() or None)
    if "workflow_run_id" in fields:
        try:
            target.workflow_run_id = int(fields.get("workflow_run_id") or 0) or None
        except Exception:
            target.workflow_run_id = None
    for key, attr in {"inputs": "inputs_json", "steps": "steps_json", "recommended_packages": "recommended_packages_json", "outputs": "outputs_json", "pitfalls": "pitfalls_json"}.items():
        if key in fields:
            value = fields.get(key)
            setattr(target, attr, [str(x) for x in (value if isinstance(value, list) else [])])
    for key, attr in {"triggers": "triggers_json", "environment": "environment_json", "input_contract": "input_contract_json", "output_contract": "output_contract_json"}.items():
        if key in fields:
            setattr(target, attr, _json_dict(fields.get(key)))
    if "maturity" in fields:
        target.maturity = _skill_maturity(fields.get("maturity"), target.maturity or "draft")
    if "score" in fields:
        target.score = float(fields["score"]) if fields.get("score") is not None else None
    target.updated_at = _now()
    _save_skill_card_rows(safe_worker_id, rows)
    return target


def delete_skill_card(*, worker_db_id: int, skill_card_id: int) -> bool:
    safe_worker_id = int(worker_db_id or 0)
    safe_card_id = int(skill_card_id or 0)
    if safe_worker_id <= 0 or safe_card_id <= 0:
        return False
    rows = _load_skill_card_rows(safe_worker_id)
    next_rows = [row for row in rows if int(row.id) != safe_card_id]
    if len(next_rows) == len(rows):
        return False
    _save_skill_card_rows(safe_worker_id, next_rows)
    return True


def skill_card_to_prompt_markdown(row: RegistrySkillCard) -> str:
    steps = "\n".join(f"{idx}. {step}" for idx, step in enumerate(row.steps_json or [], 1)) or "-"
    inputs = "\n".join(f"- {x}" for x in (row.inputs_json or [])) or "-"
    outputs = "\n".join(f"- {x}" for x in (row.outputs_json or [])) or "-"
    packages = "\n".join(f"- {x}" for x in (row.recommended_packages_json or [])) or "-"
    pitfalls = "\n".join(f"- {x}" for x in (row.pitfalls_json or [])) or "-"
    code = str(row.code_template or "").strip()
    judgment = str(row.judgment_markdown or "").strip()
    code_block = f"\n## Code Template\n```python\n{code}\n```\n" if code else ""
    judgment_block = f"\n## Judgment Logic / Red Flags\n{judgment}\n" if judgment else ""
    return (
        f"# {row.title or 'Skill Card'}\n\n"
        f"Type: {row.skill_type or 'analysis'}\n"
        f"Maturity: {_skill_maturity(row.maturity)}\n\n"
        f"## Summary\n{row.summary or '-'}\n\n"
        f"## Inputs\n{inputs}\n\n"
        f"## Workflow / Steps\n{steps}\n\n"
        f"## Recommended Packages\n{packages}\n\n"
        f"## Outputs\n{outputs}\n\n"
        f"## Pitfalls / Checks\n{pitfalls}\n"
        f"{judgment_block}"
        f"{code_block}"
    ).strip()


def promote_skill_card_to_local_skill(*, worker_db_id: int, skill_card_id: int) -> dict[str, Any] | None:
    row = next((item for item in list_skill_cards(worker_db_id=worker_db_id, limit=5000) if int(item.id) == int(skill_card_id or 0)), None)
    if row is None:
        return None
    base = re.sub(r"[^a-z0-9]+", "_", str(row.title or f"skill_card_{row.id}").strip().lower()).strip("_") or f"skill_card_{row.id}"
    skill_id = f"skill_card_{row.id}_{base[:48]}"
    record = save_worker_local_skill(
        worker_id=worker_db_id,
        skill_id=skill_id,
        display_name=str(row.title or skill_id),
        description=str(row.summary or "").strip(),
        prompt_markdown=skill_card_to_prompt_markdown(row),
        examples_markdown="",
        category=f"skill_card/{row.skill_type or 'analysis'}",
        source_payload={"source": "skill_card", "skill_card_id": row.id, "source_kind": row.source_kind, "source_ref": row.source_ref},
        triggers=_json_dict(row.triggers_json),
        environment=_json_dict(row.environment_json),
        input_contract=_json_dict(row.input_contract_json),
        output_contract=_json_dict(row.output_contract_json),
        maturity=_skill_maturity(row.maturity, "validated"),
    )
    update_skill_card(worker_db_id=worker_db_id, skill_card_id=row.id, status="active")
    return record



_SKILL_BUNDLE_ALLOWED_DIRS = {"scripts", "assets", "references"}
_SKILL_BUNDLE_ALLOWED_FILES = {
    "requirements.txt",
    "pyproject.toml",
    "package.json",
    "uv.lock",
    "poetry.lock",
    "environment.yml",
    "DESCRIPTION",
    "NAMESPACE",
}
_SKILL_BUNDLE_MAX_FILE_BYTES = 5 * 1024 * 1024
_SKILL_BUNDLE_MAX_TOTAL_BYTES = 25 * 1024 * 1024
_SKILL_BUNDLE_MAX_FILES = 200
_SKILL_BUNDLE_CORE_FILES = {
    "skill.json",
    "prompt.md",
    "examples.md",
    "SKILL.md",
    "skill.source.json",
    "source.json",
    "syrbio.skill.json",
    "skill.state.json",
    "skill.lock.json",
}


def _safe_skill_bundle_relpath(value: Any) -> str | None:
    rel = str(value or "").replace("\\", "/").strip().lstrip("/")
    if not rel or "\x00" in rel or ".." in Path(rel).parts:
        return None
    parts = Path(rel).parts
    if not parts:
        return None
    if len(parts) == 1:
        return rel if parts[0] in _SKILL_BUNDLE_ALLOWED_FILES else None
    return rel if parts[0] in _SKILL_BUNDLE_ALLOWED_DIRS else None


def _encode_skill_bundle_file(rel: str, raw: bytes) -> dict[str, Any]:
    try:
        return {"path": rel, "encoding": "utf-8", "content": raw.decode("utf-8")}
    except UnicodeDecodeError:
        return {"path": rel, "encoding": "base64", "content": base64.b64encode(raw).decode("ascii")}


def _decode_skill_bundle_file(item: dict[str, Any]) -> bytes | None:
    content = str(item.get("content") or "")
    encoding = str(item.get("encoding") or "utf-8").strip().lower()
    try:
        if encoding == "base64":
            return base64.b64decode(content.encode("ascii"), validate=True)
        if encoding in {"", "utf-8", "text"}:
            return content.encode("utf-8")
    except Exception:
        return None
    return None


def _read_worker_skill_support_files(skill_dir: str) -> list[dict[str, Any]]:
    root = Path(skill_dir).resolve()
    if not root.exists() or not root.is_dir():
        return []
    files: list[dict[str, Any]] = []
    total_size = 0
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if rel in _SKILL_BUNDLE_CORE_FILES:
            continue
        if _safe_skill_bundle_relpath(rel) is None:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > _SKILL_BUNDLE_MAX_FILE_BYTES:
            continue
        total_size += int(size or 0)
        if total_size > _SKILL_BUNDLE_MAX_TOTAL_BYTES or len(files) >= _SKILL_BUNDLE_MAX_FILES:
            break
        files.append(_encode_skill_bundle_file(rel, path.read_bytes()))
    return files


def _write_worker_skill_support_files(skill_dir: str, files: Any) -> None:
    if not isinstance(files, list):
        return
    root = Path(skill_dir).resolve()
    total_size = 0
    written = 0
    for item in files:
        if not isinstance(item, dict):
            continue
        rel = _safe_skill_bundle_relpath(item.get("path"))
        if rel is None:
            continue
        raw = _decode_skill_bundle_file(item)
        if raw is None:
            continue
        raw_size = len(raw)
        if raw_size > _SKILL_BUNDLE_MAX_FILE_BYTES:
            continue
        total_size += raw_size
        if total_size > _SKILL_BUNDLE_MAX_TOTAL_BYTES or written >= _SKILL_BUNDLE_MAX_FILES:
            break
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = f"{target}.{uuid.uuid4().hex}.tmp"
        with open(tmp_path, "wb") as fh:
            fh.write(raw)
        os.replace(tmp_path, target)
        written += 1


def _is_imported_agentskill(record: dict[str, Any]) -> bool:
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    manifest = record.get("manifest") if isinstance(record.get("manifest"), dict) else {}
    return str(source.get("original_format") or manifest.get("original_format") or "").strip().lower() == "agentskill"


def _normalize_imported_skill_source(skill: dict[str, Any], *, source: str, incoming_skill_id: str, clean_skill_id: str) -> dict[str, Any]:
    source_payload = skill.get("source") if isinstance(skill.get("source"), dict) else {"source": source}
    if clean_skill_id != incoming_skill_id:
        return {**source_payload, "imported_from_skill_id": incoming_skill_id}
    return source_payload


def _imported_skill_manifest(record: dict[str, Any], skill: dict[str, Any], clean_skill_id: str) -> dict[str, Any] | None:
    if not isinstance(skill.get("manifest"), dict):
        return None
    manifest_doc = _json_dict(skill.get("manifest"))
    manifest_doc.update({
        "schema": "syrbiogpt.worker.skill.v1",
        "id": clean_skill_id,
        "enabled": bool(record.get("enabled", True)),
        "visible_to_worker": bool(record.get("visible_to_worker", True)),
        "display_name": record.get("display_name"),
        "description": record.get("description"),
        "category": record.get("category"),
        "binding": _json_dict(record.get("binding")),
    })
    return manifest_doc


def _imported_skill_state(record: dict[str, Any], skill: dict[str, Any], *, worker_db_id: int, clean_skill_id: str) -> dict[str, Any] | None:
    if not isinstance(skill.get("state"), dict):
        return None
    state_doc = _json_dict(skill.get("state"))
    state_doc.update({
        "schema": "syrbiogpt.worker.skill.state.v1",
        "worker_id": int(worker_db_id),
        "skill_id": clean_skill_id,
        "status": "active" if bool(record.get("enabled", True)) else "disabled",
    })
    return state_doc


def _imported_skill_lock(skill: dict[str, Any], *, source_payload: dict[str, Any], source: str, clean_skill_id: str) -> dict[str, Any] | None:
    if not isinstance(skill.get("lock"), dict):
        return None
    lock_doc = _json_dict(skill.get("lock"))
    lock_doc.update({
        "schema": "syrbiogpt.worker.skill.lock.v1",
        "skill_id": clean_skill_id,
        "source_kind": str(source_payload.get("kind") or source_payload.get("source_type") or source).strip() or source,
    })
    return lock_doc


def _worker_skill_source_identity(source_payload: dict[str, Any] | None) -> tuple[str, str] | None:
    """Return a stable identity for imported skill sources, when available."""
    source_doc = source_payload if isinstance(source_payload, dict) else {}
    checksum = str(source_doc.get("checksum") or "").strip()
    if checksum:
        return ("checksum", checksum)
    slug = str(source_doc.get("slug") or source_doc.get("download_slug") or "").strip()
    if slug:
        version = str(source_doc.get("version") or source_doc.get("tag") or "").strip()
        registry = str(source_doc.get("registry") or source_doc.get("source_type") or source_doc.get("kind") or "").strip()
        return ("slug", "|".join([registry, slug, version]))
    repo_url = str(source_doc.get("repo_url") or "").strip()
    if repo_url:
        ref = str(source_doc.get("ref") or source_doc.get("version") or "").strip()
        return ("repo", "|".join([repo_url, ref]))
    return None


def _worker_skill_already_imported_from_same_source(*, worker_db_id: int, skill: dict[str, Any]) -> bool:
    """Avoid re-importing the same snapshot skill on every worker startup.

    Bundles may be imported repeatedly from saved Docker images. When a local
    skill has the same source identity (ClawHub checksum/slug or repo ref), it
    is the same portable skill and should be treated as already restored rather
    than renamed to skill-2, skill-3, ... forever.
    """
    incoming_source = skill.get("source") if isinstance(skill.get("source"), dict) else {}
    incoming_identity = _worker_skill_source_identity(incoming_source)
    if incoming_identity is None:
        return False
    for existing in list_worker_local_skills(worker_db_id):
        existing_source = existing.get("source") if isinstance(existing.get("source"), dict) else {}
        if _worker_skill_source_identity(existing_source) == incoming_identity:
            return True
    return False


def _import_worker_local_skill_from_bundle(*, worker_db_id: int, skill: dict[str, Any], source: str) -> bool:
    incoming_skill_id = str(skill.get("id") or "").strip()
    if not _is_safe_worker_skill_id(incoming_skill_id):
        return False
    if _worker_skill_already_imported_from_same_source(worker_db_id=worker_db_id, skill=skill):
        return False
    clean_skill_id = _dedupe_worker_skill_id(worker_db_id, incoming_skill_id)
    source_payload = _normalize_imported_skill_source(
        skill,
        source=source,
        incoming_skill_id=incoming_skill_id,
        clean_skill_id=clean_skill_id,
    )
    record = save_worker_local_skill(
        worker_id=worker_db_id,
        skill_id=clean_skill_id,
        display_name=str(skill.get("display_name") or clean_skill_id),
        description=str(skill.get("description") or ""),
        prompt_markdown=str(skill.get("prompt_markdown") or ""),
        examples_markdown=str(skill.get("examples_markdown") or ""),
        category=str(skill.get("category") or "repo"),
        source_payload=source_payload,
        triggers=_json_dict(skill.get("triggers")),
        environment=_json_dict(skill.get("environment")),
        input_contract=_json_dict(skill.get("input_contract")),
        output_contract=_json_dict(skill.get("output_contract")),
        maturity=str(skill.get("maturity") or "validated"),
        binding=None,
    )
    skill_dir = str(record.get("skill_dir") or _skill_dir(worker_db_id, clean_skill_id))
    if isinstance(skill.get("skill_markdown"), str) and skill.get("skill_markdown", "").strip():
        _write_text_atomic(_worker_skill_agent_path(worker_db_id, clean_skill_id), str(skill.get("skill_markdown")).rstrip() + "\n")
    manifest_doc = _imported_skill_manifest(record, skill, clean_skill_id)
    if manifest_doc is not None:
        _write_json_atomic(_worker_skill_manifest_path(worker_db_id, clean_skill_id), manifest_doc)
    state_doc = _imported_skill_state(record, skill, worker_db_id=worker_db_id, clean_skill_id=clean_skill_id)
    if state_doc is not None:
        _write_json_atomic(_worker_skill_state_path(worker_db_id, clean_skill_id), state_doc)
    lock_doc = _imported_skill_lock(skill, source_payload=source_payload, source=source, clean_skill_id=clean_skill_id)
    if lock_doc is not None:
        _write_json_atomic(_worker_skill_lock_path(worker_db_id, clean_skill_id), lock_doc)
    _write_worker_skill_support_files(skill_dir, skill.get("support_files"))
    return True

def export_worker_memory_bundle(
    *,
    worker_db_id: int,
    include_workspace_notes: bool = True,
    include_cards: bool | None = None,
) -> dict[str, Any]:
    """Export the portable worker snapshot bundle.

    ``include_cards`` is accepted only as a legacy caller alias. It now means
    "include workspace notes / MEMORY.md and skill metadata", not old worker
    experience cards.
    """
    if include_cards is not None:
        include_workspace_notes = bool(include_cards)
    safe_worker_id = int(worker_db_id or 0)
    worker = get_worker_record(safe_worker_id)
    package_rows = list_package_profiles(worker_db_id=safe_worker_id, limit=5000)
    skill_card_rows = list_skill_cards(worker_db_id=safe_worker_id, limit=5000) if include_workspace_notes else []
    experience_pack_markdown = read_experience_pack(worker_db_id=safe_worker_id, include_legacy_cards=False) if include_workspace_notes else ""
    tool_notes_markdown = read_tool_notes(worker_db_id=safe_worker_id)
    local_skills = [
        skill for skill in list_worker_local_skills(safe_worker_id)
        if str(skill.get("skill_dir") or "").strip()
    ]
    payload: dict[str, Any] = {
        "schema_version": 2,
        "bundle_kind": "biolab_worker_snapshot",
        "generated_at": _dt_to_iso(_now()),
        "generated_by": "syrBioGPT WorkerCenter",
        "worker_db_id": safe_worker_id,
        "worker": (
            {
                "id": int(worker.id),
                "worker_name": worker.worker_name,
                "worker_type": worker.worker_type,
                "persona_prompt": worker.persona_prompt,
                "is_saved": bool(worker.is_saved),
                "docker_image_id": worker.docker_image_id,
                "tool_notes_markdown": tool_notes_markdown,
                "created_at": _dt_to_iso(worker.created_at),
                "updated_at": _dt_to_iso(worker.updated_at),
            }
            if worker is not None
            else {"id": safe_worker_id}
        ),
        "packages": [
            {
                "name": row.package_name,
                "type": row.package_type,
                "version": row.version_installed,
                "source": row.source,
                "install_count": int(row.install_count or 0),
                "notes": row.notes,
                "first_seen_at": _dt_to_iso(row.first_seen_at),
                "last_seen_at": _dt_to_iso(row.last_seen_at),
            }
            for row in package_rows
        ],
        "local_skills": [
            {
                "id": str(skill.get("id") or "").strip(),
                "display_name": skill.get("display_name"),
                "description": skill.get("description"),
                "category": skill.get("category"),
                "enabled": bool(skill.get("enabled", True)),
                "visible_to_worker": bool(skill.get("visible_to_worker", True)),
                "prompt_markdown": skill.get("prompt_markdown") or "",
                "examples_markdown": skill.get("examples_markdown") or "",
                "triggers": _json_dict(skill.get("triggers")),
                "environment": _json_dict(skill.get("environment")),
                "input_contract": _json_dict(skill.get("input_contract")),
                "output_contract": _json_dict(skill.get("output_contract")),
                "maturity": _skill_maturity(skill.get("maturity"), "validated"),
                "binding": _json_dict(skill.get("binding")),
                "source": skill.get("source") if isinstance(skill.get("source"), dict) else {},
                "skill_markdown": skill.get("skill_markdown") or "",
                "manifest": _json_dict(skill.get("manifest")),
                "state": _json_dict(skill.get("state")),
                "lock": _json_dict(skill.get("lock")),
                "support_files": _read_worker_skill_support_files(str(skill.get("skill_dir") or "")),
                "updated_at": skill.get("updated_at"),
            }
            for skill in local_skills
            if str(skill.get("id") or "").strip()
        ],
    }
    if include_workspace_notes:
        payload["experience_pack_markdown"] = experience_pack_markdown
        payload["tool_notes_markdown"] = tool_notes_markdown
        payload["skill_cards"] = [_skill_card_to_payload(row) for row in skill_card_rows]
    payload["manifest"] = {
        "schema_version": payload["schema_version"],
        "bundle_kind": payload["bundle_kind"],
        "generated_at": payload["generated_at"],
        "worker_id": safe_worker_id,
        "worker_name": (worker.worker_name if worker is not None else None),
        "worker_type": (worker.worker_type if worker is not None else None),
        "packages_count": len(package_rows),
        "experience_pack_entries_count": count_experience_pack_entries(safe_worker_id),
        "skill_cards_count": len(skill_card_rows),
        "local_skills_count": len(payload.get("local_skills") or []),
    }
    return payload


def import_worker_memory_bundle(
    *,
    worker_db_id: int,
    bundle: dict[str, Any] | None,
    source: str = "image_import",
) -> dict[str, int]:
    payload = bundle or {}
    imported_packages = 0
    imported_skills = 0
    imported_skill_cards = 0
    for pkg in (payload.get("packages") or payload.get("package_profiles") or []):
        row = upsert_package_profile(
            worker_db_id=worker_db_id,
            package_name=pkg.get("name"),
            package_type=pkg.get("type") or "python",
            version=pkg.get("version"),
            source=source,
            notes=pkg.get("notes"),
            increment_count=False,
            observed_install_count=pkg.get("install_count"),
        )
        if row is not None:
            imported_packages += 1
    if isinstance(payload.get("experience_pack_markdown"), str) and payload.get("experience_pack_markdown", "").strip():
        try:
            write_experience_pack(worker_db_id=worker_db_id, content=payload.get("experience_pack_markdown", ""))
        except Exception:
            pass
    tool_notes_payload = payload.get("tool_notes_markdown")
    if not isinstance(tool_notes_payload, str) and isinstance(payload.get("worker"), dict):
        tool_notes_payload = payload.get("worker", {}).get("tool_notes_markdown")
    if isinstance(tool_notes_payload, str) and tool_notes_payload.strip():
        try:
            write_tool_notes(worker_db_id=worker_db_id, content=tool_notes_payload)
        except Exception:
            pass

    for card in payload.get("skill_cards", []) or []:
        try:
            row = create_skill_card(
                worker_db_id=worker_db_id,
                skill_type=str(card.get("skill_type") or "analysis"),
                title=str(card.get("title") or ""),
                summary=str(card.get("summary") or ""),
                source_kind=str(card.get("source_kind") or source),
                source_ref=card.get("source_ref"),
                workflow_run_id=card.get("workflow_run_id"),
                project_path=card.get("project_path"),
                inputs=[str(x) for x in (card.get("inputs_json") or card.get("inputs") or [])],
                steps=[str(x) for x in (card.get("steps_json") or card.get("steps") or [])],
                code_template=card.get("code_template"),
                recommended_packages=[str(x) for x in (card.get("recommended_packages_json") or card.get("recommended_packages") or [])],
                outputs=[str(x) for x in (card.get("outputs_json") or card.get("outputs") or [])],
                pitfalls=[str(x) for x in (card.get("pitfalls_json") or card.get("pitfalls") or [])],
                triggers=_json_dict(card.get("triggers_json") or card.get("triggers")),
                environment=_json_dict(card.get("environment_json") or card.get("environment")),
                input_contract=_json_dict(card.get("input_contract_json") or card.get("input_contract")),
                output_contract=_json_dict(card.get("output_contract_json") or card.get("output_contract")),
                judgment_markdown=str(card.get("judgment_markdown") or ""),
                maturity=str(card.get("maturity") or "draft"),
                status=str(card.get("status") or "draft"),
                score=(float(card["score"]) if card.get("score") is not None else None),
            )
            if row is not None:
                imported_skill_cards += 1
        except Exception:
            continue
    for skill in payload.get("local_skills", []) or []:
        if not isinstance(skill, dict):
            continue
        try:
            if _import_worker_local_skill_from_bundle(worker_db_id=worker_db_id, skill=skill, source=source):
                imported_skills += 1
        except Exception:
            continue
    result = {"packages": imported_packages, "local_skills": imported_skills}
    if imported_skill_cards:
        result["skill_cards"] = imported_skill_cards
    return result

def _builtin_worker_skill_records_from_skill_root() -> list[dict[str, Any]]:
    root = Path(PROJECT_ROOT) / "backend" / "skills" / "worker"
    if not root.exists():
        root = Path(__file__).resolve().parents[4] / "backend" / "skills" / "worker"
    if not root.exists():
        return []
    records: list[dict[str, Any]] = []
    for skill_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        payload = _read_json(str(skill_dir / "skill.json"), default=None)
        if not isinstance(payload, dict):
            continue
        skill_id = str(payload.get("id") or skill_dir.name).strip()
        if not skill_id:
            continue
        prompt_markdown = _read_text_file(str(skill_dir / "prompt.md")).strip() if (skill_dir / "prompt.md").exists() else ""
        examples_markdown = _read_text_file(str(skill_dir / "examples.md")).strip() if (skill_dir / "examples.md").exists() else ""
        record = json.loads(json.dumps(payload, ensure_ascii=False))
        record.setdefault("id", skill_id)
        record.setdefault("type", "builtin")
        record.setdefault("enabled", True)
        record.setdefault("visible_to_worker", True)
        record.setdefault("display_name", skill_id)
        record.setdefault("category", "builtin")
        record.setdefault("description", "")
        record.setdefault("triggers", {})
        record.setdefault("environment", {})
        record.setdefault("input_contract", {})
        record.setdefault("output_contract", {})
        record.setdefault("maturity", "validated")
        record.setdefault("binding", {"active": True, "builtin": True})
        record["prompt_markdown"] = prompt_markdown
        record["examples_markdown"] = examples_markdown
        record["skill_markdown"] = ""
        record["manifest"] = {"builtin": True, "source": "backend/skills/worker"}
        record["state"] = {"status": "active"}
        record["lock"] = {}
        record["source"] = {"kind": "builtin_worker_skill", "slug": skill_id}
        record["skill_dir"] = str(skill_dir)
        records.append(record)
    return records


def _builtin_worker_skills(worker_id: int) -> list[dict[str, Any]]:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return []
    records = _builtin_worker_skill_records_from_skill_root()
    records.append(
        {
            "id": "analysis-experience",
            "type": "builtin",
            "enabled": True,
            "visible_to_worker": True,
            "display_name": "analysis-experience",
            "category": "builtin",
            "description": "Record analysis experience and reusable lessons to .analysis_exp.md without promoting to MEMORY.md.",
            "prompt_markdown": "Use when the user explicitly asks to record analysis experience, analysis lessons, workflow notes, pitfalls, reusable bioinformatics judgment, or post-analysis takeaways.",
            "examples_markdown": "Record this analysis lesson: inspect Seurat QC distributions before choosing thresholds.",
            "triggers": {"keywords": ["分析经验", "记录经验", "analysis experience", "lesson", "pitfall"]},
            "environment": {},
            "input_contract": {"fields": ["title", "content"]},
            "output_contract": {"file": ".analysis_exp.md"},
            "maturity": "validated",
            "binding": {"active": True, "builtin": True},
            "skill_markdown": "",
            "manifest": {"builtin": True},
            "state": {},
            "lock": {},
            "source": {"kind": "builtin", "slug": "analysis-experience"},
            "skill_dir": "",
        }
    )
    return records


def append_analysis_experience_entry(*, worker_id: int, title: str, content: str, source: str | None = None) -> str:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return ""
    ensure_worker_openclaw_workspace(get_worker_record(safe_worker_id))
    clean_title = str(title or "Analysis experience").strip() or "Analysis experience"
    clean_content = str(content or "").strip()
    if not clean_content:
        clean_content = "-"
    source_line = f"\n- Source: {str(source).strip()}" if source else ""
    entry = "\n".join([
        f"## {datetime.now().isoformat(timespec='seconds')} — {clean_title}",
        source_line.strip(),
        "",
        clean_content,
        "",
    ]).strip() + "\n"
    path = _analysis_experience_path(safe_worker_id)
    if not os.path.exists(path):
        _write_text_atomic(path, "# Analysis Experience\n\n")
    current = _read_text_file(path).rstrip()
    _write_text_atomic(path, current + "\n\n" + entry)
    return path


def read_analysis_experience(*, worker_id: int) -> str:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return ""
    ensure_worker_openclaw_workspace(get_worker_record(safe_worker_id))
    path = _analysis_experience_path(safe_worker_id)
    if not os.path.exists(path):
        return ""
    return _read_text_file(path)


def list_worker_local_skills(worker_id: int) -> list[dict[str, Any]]:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        return []
    records: list[dict[str, Any]] = []
    for skill_dir in _list_worker_skill_dirs(safe_worker_id):
        skill_dir_path = Path(skill_dir)
        payload = _read_json(os.path.join(skill_dir, "skill.json"), default=None)
        manifest = _read_json(os.path.join(skill_dir, "syrbio.skill.json"), default={})
        if not isinstance(manifest, dict):
            manifest = {}

        agent_skill_markdown = ""
        frontmatter: dict[str, str] = {}
        agent_body = ""
        try:
            agent_skill_markdown = (skill_dir_path / "SKILL.md").read_text(encoding="utf-8").strip()
            frontmatter, agent_body = _split_agent_skill_markdown(agent_skill_markdown)
        except Exception:
            agent_skill_markdown = ""
            frontmatter = {}
            agent_body = ""

        if not isinstance(payload, dict):
            if not agent_skill_markdown:
                continue
            skill_id = skill_dir_path.name
            payload = {
                "id": skill_id,
                "type": str(manifest.get("type") or "reference").strip() or "reference",
                "enabled": bool(manifest.get("enabled", True)),
                "visible_to_worker": bool(manifest.get("visible_to_worker", True)),
                "display_name": str(manifest.get("display_name") or frontmatter.get("name") or skill_id).strip(),
                "category": str(manifest.get("category") or "imported").strip() or "imported",
                "description": str(manifest.get("description") or frontmatter.get("description") or "").strip(),
                "triggers": _json_dict(manifest.get("triggers")),
                "environment": _json_dict(manifest.get("environment")),
                "input_contract": _json_dict(manifest.get("input_contract")),
                "output_contract": _json_dict(manifest.get("output_contract")),
                "maturity": _skill_maturity(manifest.get("maturity"), "validated"),
                "binding": _json_dict(manifest.get("binding")),
                "updated_at": manifest.get("updated_at"),
            }
            if isinstance(manifest.get("function"), dict):
                payload["function"] = manifest.get("function")

        prompt_markdown = ""
        examples_markdown = ""
        try:
            prompt_markdown = Path(os.path.join(skill_dir, "prompt.md")).read_text(encoding="utf-8").strip()
        except Exception:
            prompt_markdown = ""
        try:
            examples_markdown = Path(os.path.join(skill_dir, "examples.md")).read_text(encoding="utf-8").strip()
        except Exception:
            examples_markdown = ""
        if not prompt_markdown and agent_body:
            prompt_markdown = agent_body

        source_payload = _read_json(os.path.join(skill_dir, "skill.source.json"), default=None)
        if not isinstance(source_payload, dict):
            source_payload = _read_json(os.path.join(skill_dir, "source.json"), default={})
        if not isinstance(source_payload, dict):
            source_payload = {}
        state_payload = _read_json(os.path.join(skill_dir, "skill.state.json"), default={})
        if not isinstance(state_payload, dict):
            state_payload = {}
        lock_payload = _read_json(os.path.join(skill_dir, "skill.lock.json"), default={})
        if not isinstance(lock_payload, dict):
            lock_payload = {}

        record = json.loads(json.dumps(payload, ensure_ascii=False))
        record["prompt_markdown"] = prompt_markdown
        record["examples_markdown"] = examples_markdown
        record["skill_markdown"] = agent_skill_markdown
        record["skill_dir"] = skill_dir
        record["source"] = source_payload
        record["state"] = state_payload
        record["lock"] = lock_payload
        record["manifest"] = manifest
        records.append(record)
    existing_ids = {str(row.get("id") or "").strip() for row in records}
    for builtin in _builtin_worker_skills(safe_worker_id):
        builtin_id = str(builtin.get("id") or "").strip()
        if builtin_id and builtin_id not in existing_ids:
            records.append(builtin)
            existing_ids.add(builtin_id)
    return records

def find_worker_local_skill_by_repo_url(worker_id: int, repo_url: str) -> dict[str, Any] | None:
    target = str(repo_url or "").strip()
    if not target:
        return None
    for record in list_worker_local_skills(worker_id):
        source = record.get("source") if isinstance(record.get("source"), dict) else {}
        if str(source.get("repo_url") or "").strip() == target:
            return record
    return None


def _build_skill_binding_payload(
    *,
    worker_id: int,
    skill_id: str,
    definition_ref: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    worker = get_worker_record(worker_id)
    locked_environment = _json_dict(environment)
    if worker is not None and str(worker.docker_image_id or "").strip():
        locked_environment.setdefault("docker_image_id", str(worker.docker_image_id or "").strip())
    return {
        "binding_id": f"binding_{worker_id}_{skill_id}",
        "worker_id": int(worker_id),
        "definition_ref": _json_dict(definition_ref),
        "locked_environment": locked_environment,
        "active": True,
        "activated_at": _dt_to_iso(_now()),
    }


def save_worker_local_skill(
    *,
    worker_id: int,
    skill_id: str,
    display_name: str,
    description: str,
    prompt_markdown: str,
    examples_markdown: str = "",
    category: str = "repo",
    source_payload: dict[str, Any] | None = None,
    triggers: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
    input_contract: dict[str, Any] | None = None,
    output_contract: dict[str, Any] | None = None,
    maturity: str = "validated",
    binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    safe_worker_id = int(worker_id or 0)
    clean_skill_id = _worker_skill_id_or_raise(skill_id)
    if safe_worker_id <= 0:
        raise ValueError("worker_id and skill_id are required")

    binding_payload = _json_dict(binding) or _build_skill_binding_payload(
        worker_id=safe_worker_id,
        skill_id=clean_skill_id,
        definition_ref=(source_payload if isinstance(source_payload, dict) else {}),
        environment=environment,
    )
    payload = {
        "id": clean_skill_id,
        "type": "reference",
        "enabled": True,
        "visible_to_worker": True,
        "display_name": str(display_name or clean_skill_id).strip() or clean_skill_id,
        "category": str(category or "repo").strip() or "repo",
        "description": str(description or "").strip(),
        "triggers": _json_dict(triggers),
        "environment": _json_dict(environment),
        "input_contract": _json_dict(input_contract),
        "output_contract": _json_dict(output_contract),
        "maturity": _skill_maturity(maturity, "validated"),
        "binding": binding_payload,
        "updated_at": _dt_to_iso(_now()),
    }
    clean_prompt = str(prompt_markdown or "").strip()
    clean_examples = str(examples_markdown or "").strip()
    source_doc = source_payload or {}
    manifest_doc = {
        "schema": "syrbiogpt.worker.skill.v1",
        "id": clean_skill_id,
        "type": payload["type"],
        "enabled": payload["enabled"],
        "visible_to_worker": payload["visible_to_worker"],
        "display_name": payload["display_name"],
        "description": payload["description"],
        "category": payload["category"],
        "triggers": payload["triggers"],
        "environment": payload["environment"],
        "input_contract": payload["input_contract"],
        "output_contract": payload["output_contract"],
        "maturity": payload["maturity"],
        "binding": payload["binding"],
        "updated_at": payload["updated_at"],
    }
    state_doc = {
        "schema": "syrbiogpt.worker.skill.state.v1",
        "worker_id": safe_worker_id,
        "skill_id": clean_skill_id,
        "status": "active" if bool(payload.get("enabled", True)) else "disabled",
        "dependency_status": {},
        "last_validated_at": None,
        "last_used_at": None,
        "errors": [],
        "updated_at": payload["updated_at"],
    }
    lock_doc = {
        "schema": "syrbiogpt.worker.skill.lock.v1",
        "skill_id": clean_skill_id,
        "source_kind": str(source_doc.get("kind") or source_doc.get("source_type") or "local").strip() or "local",
        "version": source_doc.get("version") or source_doc.get("ref"),
        "checksum": source_doc.get("checksum"),
        "imported_at": payload["updated_at"],
    }
    _write_json_atomic(_worker_skill_json_path(safe_worker_id, clean_skill_id), payload)
    _write_text_atomic(_worker_skill_prompt_path(safe_worker_id, clean_skill_id), clean_prompt + "\n")
    _write_text_atomic(_worker_skill_examples_path(safe_worker_id, clean_skill_id), clean_examples + "\n")
    _write_text_atomic(
        _worker_skill_agent_path(safe_worker_id, clean_skill_id),
        _build_agent_skill_markdown(
            skill_id=clean_skill_id,
            display_name=payload["display_name"],
            description=payload["description"],
            prompt_markdown=clean_prompt,
            examples_markdown=clean_examples,
        ),
    )
    _write_json_atomic(_worker_skill_manifest_path(safe_worker_id, clean_skill_id), manifest_doc)
    _write_json_atomic(_worker_skill_source_path(safe_worker_id, clean_skill_id), source_doc)
    _write_json_atomic(_worker_skill_legacy_source_path(safe_worker_id, clean_skill_id), source_doc)
    _write_json_atomic(_worker_skill_state_path(safe_worker_id, clean_skill_id), state_doc)
    _write_json_atomic(_worker_skill_lock_path(safe_worker_id, clean_skill_id), lock_doc)
    try:
        update_worker_record(safe_worker_id)
    except Exception:
        pass
    record = json.loads(json.dumps(payload, ensure_ascii=False))
    record["prompt_markdown"] = clean_prompt
    record["examples_markdown"] = clean_examples
    record["skill_markdown"] = _build_agent_skill_markdown(
        skill_id=clean_skill_id,
        display_name=payload["display_name"],
        description=payload["description"],
        prompt_markdown=clean_prompt,
        examples_markdown=clean_examples,
    ).strip()
    record["skill_dir"] = _skill_dir(safe_worker_id, clean_skill_id)
    record["source"] = source_doc
    record["manifest"] = manifest_doc
    record["state"] = state_doc
    record["lock"] = lock_doc
    return record


def update_worker_local_skill(
    *,
    worker_id: int,
    skill_id: str,
    display_name: str | None = None,
    description: str | None = None,
    prompt_markdown: str | None = None,
    examples_markdown: str | None = None,
    category: str | None = None,
    enabled: bool | None = None,
    visible_to_worker: bool | None = None,
    triggers: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
    input_contract: dict[str, Any] | None = None,
    output_contract: dict[str, Any] | None = None,
    maturity: str | None = None,
    binding: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    safe_worker_id = int(worker_id or 0)
    try:
        clean_skill_id = _worker_skill_id_or_raise(skill_id)
    except ValueError:
        return None
    if safe_worker_id <= 0:
        return None
    existing = next((row for row in list_worker_local_skills(safe_worker_id) if str(row.get("id") or "").strip() == clean_skill_id), None)
    if not isinstance(existing, dict):
        return None

    payload = _read_json(_worker_skill_json_path(safe_worker_id, clean_skill_id), default={})
    if not isinstance(payload, dict):
        payload = {}
    payload["id"] = clean_skill_id
    payload["type"] = str(payload.get("type") or existing.get("type") or "reference").strip() or "reference"
    payload["display_name"] = (
        str(display_name).strip() if display_name is not None else str(payload.get("display_name") or existing.get("display_name") or clean_skill_id).strip()
    ) or clean_skill_id
    payload["description"] = (
        str(description).strip() if description is not None else str(payload.get("description") or existing.get("description") or "").strip()
    )
    payload["category"] = (
        str(category).strip() if category is not None else str(payload.get("category") or existing.get("category") or "repo").strip()
    ) or "repo"
    payload["enabled"] = bool(enabled if enabled is not None else payload.get("enabled", existing.get("enabled", True)))
    payload["visible_to_worker"] = bool(
        visible_to_worker if visible_to_worker is not None else payload.get("visible_to_worker", existing.get("visible_to_worker", True))
    )
    for key, value in {
        "triggers": triggers,
        "environment": environment,
        "input_contract": input_contract,
        "output_contract": output_contract,
    }.items():
        if value is not None:
            payload[key] = _json_dict(value)
        elif key not in payload and isinstance(existing.get(key), dict):
            payload[key] = _json_dict(existing.get(key))
    payload["maturity"] = _skill_maturity(maturity if maturity is not None else payload.get("maturity", existing.get("maturity", "validated")), "validated")
    if binding is not None:
        payload["binding"] = _json_dict(binding)
    elif not isinstance(payload.get("binding"), dict):
        payload["binding"] = _build_skill_binding_payload(
            worker_id=safe_worker_id,
            skill_id=clean_skill_id,
            definition_ref=(existing.get("source") if isinstance(existing.get("source"), dict) else {}),
            environment=(payload.get("environment") if isinstance(payload.get("environment"), dict) else {}),
        )
    payload["updated_at"] = _dt_to_iso(_now())
    next_prompt = str(prompt_markdown).rstrip() if prompt_markdown is not None else str(existing.get("prompt_markdown") or "").strip()
    next_examples = str(examples_markdown).rstrip() if examples_markdown is not None else str(existing.get("examples_markdown") or "").strip()
    manifest_doc = {
        "schema": "syrbiogpt.worker.skill.v1",
        "id": clean_skill_id,
        "type": payload.get("type") or "reference",
        "enabled": payload.get("enabled", True),
        "visible_to_worker": payload.get("visible_to_worker", True),
        "display_name": payload.get("display_name"),
        "description": payload.get("description"),
        "category": payload.get("category"),
        "triggers": _json_dict(payload.get("triggers")),
        "environment": _json_dict(payload.get("environment")),
        "input_contract": _json_dict(payload.get("input_contract")),
        "output_contract": _json_dict(payload.get("output_contract")),
        "maturity": payload.get("maturity"),
        "binding": _json_dict(payload.get("binding")),
        "updated_at": payload.get("updated_at"),
    }
    existing_manifest = existing.get("manifest") if isinstance(existing.get("manifest"), dict) else {}
    for extra_key in ("original_format", "support_files", "dependencies"):
        if extra_key in existing_manifest and extra_key not in manifest_doc:
            manifest_doc[extra_key] = existing_manifest.get(extra_key)
    if isinstance(payload.get("function"), dict):
        manifest_doc["function"] = payload.get("function")
    elif isinstance(existing_manifest.get("function"), dict):
        manifest_doc["function"] = existing_manifest.get("function")
    state_doc = _read_json(_worker_skill_state_path(safe_worker_id, clean_skill_id), default={})
    if not isinstance(state_doc, dict):
        state_doc = {}
    state_doc.update(
        {
            "schema": "syrbiogpt.worker.skill.state.v1",
            "worker_id": safe_worker_id,
            "skill_id": clean_skill_id,
            "status": "active" if bool(payload.get("enabled", True)) else "disabled",
            "updated_at": payload.get("updated_at"),
        }
    )
    _write_json_atomic(_worker_skill_json_path(safe_worker_id, clean_skill_id), payload)
    _write_text_atomic(_worker_skill_prompt_path(safe_worker_id, clean_skill_id), next_prompt + "\n")
    _write_text_atomic(_worker_skill_examples_path(safe_worker_id, clean_skill_id), next_examples + "\n")
    generated_skill_markdown = _build_agent_skill_markdown(
        skill_id=clean_skill_id,
        display_name=str(payload.get("display_name") or clean_skill_id),
        description=str(payload.get("description") or ""),
        prompt_markdown=next_prompt,
        examples_markdown=next_examples,
    )
    preserve_original_skill_md = _is_imported_agentskill(existing) and bool(str(existing.get("skill_markdown") or "").strip())
    if not preserve_original_skill_md:
        _write_text_atomic(_worker_skill_agent_path(safe_worker_id, clean_skill_id), generated_skill_markdown)
    _write_json_atomic(_worker_skill_manifest_path(safe_worker_id, clean_skill_id), manifest_doc)
    _write_json_atomic(_worker_skill_state_path(safe_worker_id, clean_skill_id), state_doc)
    try:
        update_worker_record(safe_worker_id)
    except Exception:
        pass

    source_payload = existing.get("source") if isinstance(existing.get("source"), dict) else {}
    record = json.loads(json.dumps(payload, ensure_ascii=False))
    record["prompt_markdown"] = next_prompt
    record["examples_markdown"] = next_examples
    record["skill_markdown"] = (str(existing.get("skill_markdown") or "").strip() if preserve_original_skill_md else generated_skill_markdown.strip())
    record["skill_dir"] = _skill_dir(safe_worker_id, clean_skill_id)
    record["source"] = source_payload
    record["manifest"] = manifest_doc
    record["state"] = state_doc
    record["lock"] = existing.get("lock") if isinstance(existing.get("lock"), dict) else {}
    return record


def delete_worker_local_skill(*, worker_id: int, skill_id: str) -> bool:
    safe_worker_id = int(worker_id or 0)
    try:
        clean_skill_id = _worker_skill_id_or_raise(skill_id)
    except ValueError:
        return False
    if safe_worker_id <= 0:
        return False
    target_dir = os.path.join(_skills_root(safe_worker_id), clean_skill_id)
    if not os.path.isdir(target_dir):
        return False
    for root, dirs, files in os.walk(target_dir, topdown=False):
        for name in files:
            try:
                os.remove(os.path.join(root, name))
            except Exception:
                pass
        for name in dirs:
            try:
                os.rmdir(os.path.join(root, name))
            except Exception:
                pass
    try:
        os.rmdir(target_dir)
    except Exception:
        pass
    try:
        update_worker_record(safe_worker_id)
    except Exception:
        pass
    return True


def get_worker_stats(worker_id: int) -> dict[str, Any]:
    safe_worker_id = int(worker_id or 0)
    packages = _load_package_rows(safe_worker_id)
    skill_cards = _load_skill_card_rows(safe_worker_id)
    experience_pack_entries_count = count_experience_pack_entries(safe_worker_id)
    local_skills_count = count_worker_local_skills(safe_worker_id)
    return {
        "packages_count": len(packages),
        "experience_pack_entries_count": int(experience_pack_entries_count),
        "skill_cards_count": len(skill_cards),
        "local_skills_count": int(local_skills_count),
    }


def get_worker_stats_map(worker_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Return WorkerCenter workspace stats keyed by worker id.

    Keeping the fan-out behind one helper lets routes build worker payloads with a
    single, explicit stats pass instead of re-entering the registry for every
    serializer call. The helper is intentionally tolerant: bad ids are skipped
    and callers can fall back to zeroes for missing rows.
    """
    stats_by_worker_id: dict[int, dict[str, Any]] = {}
    seen: set[int] = set()
    for worker_id in worker_ids or []:
        try:
            safe_worker_id = int(worker_id or 0)
        except Exception:
            continue
        if safe_worker_id <= 0 or safe_worker_id in seen:
            continue
        seen.add(safe_worker_id)
        stats_by_worker_id[safe_worker_id] = get_worker_stats(safe_worker_id)
    return stats_by_worker_id


def build_worker_complexity_map(worker_ids: list[int]) -> dict[int, dict[str, int]]:
    complexity: dict[int, dict[str, int]] = {}
    for safe_worker_id, stats in get_worker_stats_map(worker_ids).items():
        complexity[safe_worker_id] = {
            "package_count": int(stats.get("packages_count", 0)),
        }
    return complexity


def list_workers_by_type(*, worker_type: str, limit: int = 80) -> list[RegistryWorker]:
    def normalize(value: str) -> str:
        return re.sub(r"[\s._-]+", "", str(value or "").strip().lower())

    target_key = normalize(worker_type)
    if not target_key:
        return []
    rows = [
        row for row in list_worker_records(saved_only=False, limit=max(1, min(int(limit or 80), 5000)))
        if normalize(str(row.worker_type or "")) == target_key
    ]
    rows.sort(key=lambda row: (row.created_at or datetime.min, row.id), reverse=True)
    return rows[: max(1, min(int(limit or 80), 200))]


def _score_global_worker_candidate(row: RegistryWorker, stats: dict[str, Any]) -> float | None:
    """Score a reusable worker candidate, or return ``None`` if it is empty."""
    packages_count = int(stats.get("packages_count", 0))
    memory_entries_count = int(stats.get("experience_pack_entries_count", 0))
    has_snapshot = bool(str(row.docker_image_id or "").strip())
    has_meaningful_profile = bool(
        row.is_saved
        or has_snapshot
        or memory_entries_count > 0
        or packages_count > 0
    )
    if not has_meaningful_profile:
        return None

    score = 0.0
    if bool(row.is_saved):
        score += 120.0
    if has_snapshot:
        score += 80.0
    score += min(memory_entries_count, 100) * 2.0
    score += min(packages_count, 200) * 0.2
    return score


def pick_best_global_worker(*, worker_type: str, limit: int = 80) -> RegistryWorker | None:
    rows = list_workers_by_type(worker_type=worker_type, limit=limit)
    if not rows:
        return None

    stats_by_worker_id = get_worker_stats_map([int(row.id) for row in rows])
    best = None
    best_score = -1.0
    for row in rows:
        score = _score_global_worker_candidate(row, stats_by_worker_id.get(int(row.id), {}))
        if score is not None and score > best_score:
            best_score = score
            best = row
    return best


def latest_worker_snapshot_metadata(worker_id: int) -> dict[str, Any]:
    snapshots_payload = _read_json(_snapshots_json_path(worker_id), default={"images": []})
    images = snapshots_payload.get("images") if isinstance(snapshots_payload, dict) else []
    if not isinstance(images, list):
        images = []
    for item in images:
        if isinstance(item, dict) and str(item.get("image_id") or "").strip():
            return {
                "image_id": str(item.get("image_id") or "").strip(),
                "saved_at": str(item.get("saved_at") or "").strip() or None,
            }
    return {}


def update_worker_snapshot_metadata(worker_id: int, image_tag: str | None) -> None:
    worker = get_worker_record(worker_id)
    if worker is None:
        return
    snapshots_payload = _read_json(_snapshots_json_path(worker_id), default={"images": []})
    images = snapshots_payload.get("images") if isinstance(snapshots_payload, dict) else []
    if not isinstance(images, list):
        images = []
    cleaned_tag = str(image_tag or "").strip()
    if cleaned_tag:
        images.insert(0, {"image_id": cleaned_tag, "saved_at": _dt_to_iso(_now())})
    snapshots_payload = {"images": images[:20]}
    _write_json_atomic(_snapshots_json_path(worker_id), snapshots_payload)
    update_worker_record(worker_id, docker_image_id=cleaned_tag or None)
