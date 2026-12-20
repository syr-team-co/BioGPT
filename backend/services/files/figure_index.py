"""On-demand figure lookup. No file scan of the whole project, writes or model calls.

A Run association is evidence of publication, not of which script drew a figure.
Keep file-name matches and script references explicitly separate from the ledger.
"""
from __future__ import annotations

import re
import stat
from pathlib import Path

from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from .image_view_service import _bounded_read

FIGURES = {".png", ".jpg", ".jpeg", ".pdf", ".tif", ".tiff", ".webp"}
SCRIPTS = {".r", ".py", ".rmd", ".qmd", ".sh"}
DATA = {".tsv", ".csv", ".xlsx", ".h5", ".h5ad", ".rds", ".parquet", ".txt", ".json"}


def _provenance(bound, path):
    if not bound:
        return {}, []
    e = db.entities.c
    with bound.store.read_snapshot() as conn:
        bound.tasks()._live(conn)
        artifacts = (e.project_id == bound.project_id, e.entity_type == "artifact",
                     e.deleted.is_(False), e.payload["availability"].as_string() == "available",
                     e.payload["archived"].as_boolean().is_not(True),
                     e.payload["staged"].as_boolean().is_not(True))
        rows = conn.execute(select(e.payload).where(
            *artifacts, e.payload["path"].as_string() == path).limit(2)).scalars().all()
        if len(rows) != 1:
            return {}, []
        artifact = rows[0]
        aid, rid = artifact.get("producer_action_id"), artifact.get("producer_execution_run_id")
        if not aid or not rid:
            return {}, []

        def record(kind, key, revision=None):
            if not key:
                return {}
            row = bound.store._entity(conn, bound.project_id, kind, key, revision=revision)
            return row["payload"] if row and not row["deleted"] else {}

        task = record("task", aid)
        run = record("execution_run", aid + ":" + rid)
        if not task:
            return {}, []
        ref = run.get("contract_ref") or {}
        contract = record("execution_contract", ref.get("entity_id"), ref.get("revision"))
        plan = contract.get("plan") or {}
        operation = record("file_operation", run.get("publication_operation_id"))
        previous = next((item.get("backup") for item in operation.get("file_changes") or []
                         if item.get("kind") == "replaced" and item.get("path") == path), None)
        peers = conn.execute(select(e.payload["path"].as_string()).where(
            *artifacts, e.payload["producer_action_id"].as_string() == aid,
            e.payload["producer_execution_run_id"].as_string() == rid,
        ).order_by(e.entity_id).limit(512)).scalars().all()
        calls = db.tool_calls.c
        image = conn.execute(select(calls.payload["runtime_image_id"].as_string()).where(
            calls.project_id == bound.project_id, calls.run_id == rid,
            calls.payload["runtime_image_id"].as_string().is_not(None)
        ).order_by(calls.sequence.desc()).limit(1)).scalar()
        return {
            "task_no": task.get("task_no"), "action_id": aid, "run_id": rid,
            "version": run.get("delivery_version") or artifact.get("producer_plan_version"),
            "specialist_id": contract.get("specialist_instance_id") or task.get("specialist_instance_id"),
            "model": (run.get("model_binding") or {}).get("model"),
            "runtime_image_id": image, "previous": previous,
            "inputs": [s for s in plan.get("inputs") or [] if isinstance(s, str)][:24],
        }, peers


def _safe(root, value):
    if not isinstance(value, str) or not value or len(value) > 1024:
        return None
    # root is already resolved. Validate one component at a time, without a
    # second resolve()/exists() and repeated root stats per directory entry.
    relative = value.removeprefix("/workspace/project_data/")
    parts = relative.split("/")
    if (any(not p or p.startswith(".") for p in parts) or len(parts) > 64 or
            "\\" in relative or ":" in relative or "\0" in relative):
        return None
    try:
        path = root
        for component in parts[:-1]:
            path /= component
            if not stat.S_ISDIR(path.lstat().st_mode) or getattr(path, "is_junction", lambda: False)():
                return None
        info = (path / parts[-1]).lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return relative
        return None
    except (OSError, ValueError, RuntimeError):
        return None


def _script_notes(root, relative, filename, data):
    """Expose locations, not source text, credentials or inferred runtime values."""
    try:
        raw = _bounded_read(root, relative, root / relative, limit=256 * 1024)
    except (ValueError, OSError):
        return {}
    if b"\0" in raw:
        return {}
    text = raw[:256 * 1024].decode("utf-8-sig", errors="replace")
    matches, params = [], []
    for number, line in enumerate(text.splitlines(), 1):
        if filename in line and len(matches) < 4:
            matches.append(number)
        if len(params) < 6 and re.search(r"\b(ggsave|savefig|figsize|dpi|width|height|pdf|png|palette|scale_\w+_manual)\b", line):
            params.append(number)
    return {"figure_lines": matches, "plot_settings_lines": params,
            "data_mentions": [s for s in data if Path(s).name in text][:5]}


def _input_exists(root, name):
    from .studio_files import safe_path
    try:
        return bool(name and safe_path(root, name).exists())
    except (ValueError, OSError):
        return False


def figure_index(project_path, path):
    from backend.services.biolab.worker.container_runtime_service import resolve_project_data_dir

    project, data = resolve_project_data_dir(str(project_path))
    if Path(data).is_symlink() or not Path(data).resolve().is_relative_to(Path(project).resolve()):
        raise ValueError("Invalid project data directory")
    root = Path(data).resolve()
    relative = _safe(root, str(path).removeprefix("project_data/"))
    if not relative or Path(relative).suffix.lower() not in FIGURES:
        raise ValueError("Select a published project image or PDF")
    target = root / relative
    meta, peers = _provenance(resolve(project), relative)
    if meta:
        previous = _safe(root, meta.get("previous"))
        meta["previous"] = previous if (previous and previous != relative and
            Path(previous).suffix.lower() == target.suffix.lower()) else None
        meta["inputs"] = [p for p in meta["inputs"] if _input_exists(root, p)][:8]
    # Narrow fallback for projects predating MapCore, and exported sidecars.
    # Do not recursively walk the project or open large scientific objects.
    files = {p: "same_run" for p in peers if isinstance(p, str)}
    for index, child in enumerate(target.parent.iterdir()):
        if index >= 300:
            break
        if child.suffix.lower() in (SCRIPTS | DATA):
            files.setdefault(child.relative_to(root).as_posix(), "same_directory")
    def rank(name):
        p = Path(name)
        return (target.stem.lower() not in p.stem.lower(), files[name] != "same_run",
                p.parent != Path(relative).parent, name)

    def candidates(extensions, count):
        names = sorted((p for p in files if Path(p).suffix.lower() in extensions), key=rank)
        return [p for p in names[:count * 2] if _safe(root, p) == p][:count]

    data = candidates(DATA, 8)
    scripts = [{"path": p, "association": files[p], **_script_notes(root, p, target.name, data)}
               for p in candidates(SCRIPTS, 6)]
    scripts.sort(key=lambda x: not x.get("figure_lines"))
    return {"path": relative, "publication": meta or None, "scripts": scripts,
            "data": [{"path": p, "association": files[p]} for p in data],
            "note": "Same-run or nearby files and line matches are leads, not proof of how the figure was generated."}


def figure_lookup(ctx, args):
    import json
    index = figure_index(ctx.project_path, args.get("path"))
    body = json.dumps(index, ensure_ascii=False)
    for items in (index["data"], (index["publication"] or {}).get("inputs", []), index["scripts"]):
        while items and len(body) > 7500:
            items.pop()
            index["truncated"] = True
            body = json.dumps(index, ensure_ascii=False)
    return 0, body


FIGURE_TOOL = {
    "description": "Locate the recorded task, previous published version, scripts, input paths and possible data for "
                   "an existing project figure. Check candidates before editing.",
    "parameters": {"type": "object", "required": ["path"], "additionalProperties": False,
                   "properties": {"path": {"type": "string"}, "explanation": {"type": "string"}}},
    "handler": figure_lookup,
}
