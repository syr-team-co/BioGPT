from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Any

_PREVIEWABLE_SUFFIXES = {
    ".docx",
    ".csv",
    ".gif",
    ".htm",
    ".html",
    ".ipynb",
    ".jpeg",
    ".jpg",
    ".json",
    ".log",
    ".md",
    ".pdf",
    ".png",
    ".r",
    ".svg",
    ".tsv",
    ".txt",
    ".xlsx",
    ".xls",
    ".yaml",
    ".yml",
}


def _relative_output_root(root_path: str) -> Path:
    clean = str(root_path or "").strip().replace("\\", "/").strip("/")
    if not clean:
        raise ValueError("root_path is required")
    candidate = Path(clean)
    if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
        raise ValueError("root_path must be a project-relative directory")
    if not candidate.parts or candidate.parts[0].lower() != "outputs":
        raise ValueError("root_path must be inside the project outputs directory")
    return candidate


def _assert_no_symlink_components(base: Path, relative_path: Path) -> None:
    current = base
    for part in relative_path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("root_path cannot contain symbolic links")


def _resolved_child(parent: Path, child: Path) -> Path | None:
    try:
        relative = child.relative_to(parent)
        current = parent
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                return None
        resolved = child.resolve()
        resolved.relative_to(parent)
        return resolved
    except (OSError, ValueError):
        return None


def build_output_bundle(
    *,
    project_path: str,
    root_path: str,
    files_root: str | None = None,
    max_files: int = 500,
    action_id: str = '',
    run_id: str = '',
) -> dict[str, Any]:
    """Return a safe, task-scoped manifest for one project output directory.

    The requested root must physically remain under ``project/outputs`` and
    cannot contain symlink components. Symlinked descendants are omitted.
    """

    project_root = Path(str(project_path or "").strip()).expanduser().resolve()
    if files_root:
        allowed_root = Path(files_root).expanduser().resolve()
        try:
            project_root.relative_to(allowed_root)
        except ValueError as exc:
            raise ValueError("project_path must be inside the configured files directory") from exc
    if not project_root.is_dir():
        raise FileNotFoundError("project directory not found")

    # MapCore owns task membership and file locations. Never fall through to
    # fenced Task Bundle JSON/legacy location indexes for a native project.
    from backend.services.mapcore.binding import resolve
    from backend.services.files.task_bundle_service import safe_path
    bound = resolve(project_root) if action_id else None
    state = None
    native_action = {}
    if bound:
        state, native_action = bound.tasks().current(action_id)
        state = {**state, "merged_sources": native_action.get("merged_sources", [])}
        if run_id:
            return _run_output_bundle(bound, action_id, run_id, max_files)
    elif run_id:
        raise ValueError("Run output listing requires a MapCore task")

    try:
        relative_root = _relative_output_root(root_path)
    except ValueError:
        from backend.services.files.task_bundle_service import safe_path, states
        target = safe_path(project_path, root_path)
        owners = [state] if bound else states(project_path)
        if not any(not owner.get("deleted") and target.is_relative_to(safe_path(project_path, owner["root_dir"])) for owner in owners):
            raise
        relative_root = target.relative_to(project_root)
    _assert_no_symlink_components(project_root, relative_root)
    physical_outputs_root = (project_root / "outputs").resolve() if relative_root.parts[0] == "outputs" else project_root
    try:
        physical_outputs_root.relative_to(project_root)
    except ValueError as exc:
        raise ValueError("project outputs directory escapes the project directory") from exc

    bundle_root = (project_root / relative_root).resolve()
    try:
        bundle_root.relative_to(physical_outputs_root)
    except ValueError as exc:
        raise ValueError("root_path must resolve inside the project outputs directory") from exc

    normalized_root = relative_root.as_posix()
    if bound and not (normalized_root == state["root_dir"] or normalized_root.startswith(state["root_dir"] + '/')):
        raise ValueError('Output root does not belong to this task')
    if not bundle_root.exists():
        return {
            "root_path": normalized_root,
            "exists": False,
            "file_count": 0,
            "directory_count": 0,
            "total_size_bytes": 0,
            "files": [],
            "directories": [],
            "truncated": False,
        }
    if not bundle_root.is_dir():
        raise ValueError("root_path must identify a directory")

    safe_limit = max(1, min(int(max_files or 500), 2_000))
    files: list[dict[str, Any]] = []
    directories: set[str] = set()
    total_size = 0
    truncated = False

    for current_root, dirnames, filenames in os.walk(
        bundle_root,
        topdown=True,
        followlinks=False,
    ):
        current_path = Path(current_root)
        safe_directories: list[str] = []
        for dirname in sorted(dirnames, key=str.lower):
            if bound and (dirname.startswith('.') or (
                native_action.get('result_layout') == 'task_unit' and current_path == bundle_root
                and normalized_root == state['root_dir'] and dirname in {'revisions', 'runs'}
            )):
                continue
            candidate = current_path / dirname
            resolved = _resolved_child(bundle_root, candidate)
            if resolved is None or not resolved.is_dir():
                continue
            directories.add(resolved.relative_to(bundle_root).as_posix())
            safe_directories.append(dirname)
        dirnames[:] = safe_directories

        for filename in sorted(filenames, key=str.lower):
            if filename in {"task_card.json", "contract.json", "run.json", "events.jsonl"}:
                continue
            item = current_path / filename
            resolved = _resolved_child(bundle_root, item)
            if resolved is None or not resolved.is_file():
                continue
            if len(files) >= safe_limit:
                truncated = True
                break
            try:
                stat = resolved.stat()
            except OSError:
                continue
            relative_to_bundle = resolved.relative_to(bundle_root).as_posix()
            project_relative_path = resolved.relative_to(project_root).as_posix()
            suffix = resolved.suffix.lower()
            media_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
            total_size += int(stat.st_size)
            files.append(
                {
                    "name": resolved.name,
                    "path": project_relative_path,
                    "relative_path": relative_to_bundle,
                    "directory": (
                        Path(relative_to_bundle).parent.as_posix()
                        if Path(relative_to_bundle).parent.as_posix() != "."
                        else ""
                    ),
                    "extension": suffix,
                    "media_type": media_type,
                    "size_bytes": int(stat.st_size),
                    "modified_at_ns": int(stat.st_mtime_ns),
                    "previewable": suffix in _PREVIEWABLE_SUFFIXES,
                }
            )
        if truncated:
            break

    if action_id:
        from backend.services.files import file_location_service as locations
        from backend.services.files.task_bundle_service import states, safe_path
        if not bound:
            state = next((s for s in states(project_path) if s.get('action_id') == action_id and not s.get('deleted')), None)
        if not state or not (normalized_root == state.get('root_dir') or normalized_root.startswith(state.get('root_dir', '') + '/')):
            raise ValueError('Output root does not belong to this task')
        if bound:
            from sqlalchemy import select
            from backend.services.mapcore import schema as db
            with bound.store.read_snapshot() as conn:
                rows = conn.execute(select(db.entities.c.entity_id, db.entities.c.payload).where(
                    db.entities.c.project_id == bound.project_id, db.entities.c.entity_type == 'artifact',
                    db.entities.c.deleted.is_(False),
                )).mappings()
                index = {r['entity_id']: {**r['payload'], 'artifact_id': r['entity_id'],
                    'aliases': r['payload'].get('path_aliases', [])} for r in rows}
        else:
            index = locations.records(project_path)
        member_ids = {action_id, *(s['action_id'] for s in state.get('merged_sources') or [])}
        by_current = {r['path']: r for r in index.values()}
        files = [f for f in files if not by_current.get(f['path'], {}).get('producer_action_id') or by_current[f['path']]['producer_action_id'] in member_ids]
        seen = {f['path'] for f in files}
        for ref in index.values():
            if bound and (ref.get('availability') != 'available' or ref.get('staged') or ref.get('archived')):
                continue
            if ref.get('producer_action_id') not in member_ids or ref.get('availability') == 'trashed' or ref['path'] in seen:
                continue
            if not any(p == normalized_root or p.startswith(normalized_root + '/') for p in ref.get('aliases') or []):
                continue
            resolved = safe_path(project_path, ref['path'])
            if not resolved.is_file():
                continue
            if len(files) >= safe_limit:
                truncated = True
                break
            files.append({'name': resolved.name, 'path': ref['path'], 'relative_path': ref['path'],
                          'size_bytes': resolved.stat().st_size, 'artifact_id': ref['artifact_id'],
                          'producer_action_id': action_id, 'previewable': resolved.suffix.lower() in _PREVIEWABLE_SUFFIXES})
        total_size = sum(f['size_bytes'] for f in files)
    return {
        "root_path": normalized_root,
        "exists": True,
        "file_count": len(files),
        "directory_count": len(directories),
        "total_size_bytes": total_size,
        "files": files,
        "directories": sorted(directories),
        "truncated": truncated,
    }


def _run_output_bundle(bound, action_id, run_id, max_files):
    """List registered Run artifacts only, never the Unit's cumulative directory.

    Locations follow File Service moves/backups. Legacy runs with no registered
    evidence may have an empty list; scanning unrelated files would invent provenance.
    """
    from sqlalchemy import select
    from backend.services.mapcore import schema as db
    root = Path(bound.project_path).resolve()
    limit = max(1, min(int(max_files), 2000))
    with bound.store.read_snapshot() as conn:
        run = bound.store._entity(conn, bound.project_id, "execution_run", action_id + ":" + run_id)
        if not run:
            raise ValueError("Execution record not found for this task")
        rows = conn.execute(select(db.entities.c.entity_id, db.entities.c.payload).where(
            db.entities.c.project_id == bound.project_id, db.entities.c.entity_type == "artifact",
            db.entities.c.deleted.is_(False),
            db.entities.c.payload["producer_action_id"].as_string() == action_id,
            db.entities.c.payload["producer_execution_run_id"].as_string() == run_id,
            db.entities.c.payload["availability"].as_string() == "available",
        ).order_by(db.entities.c.entity_id).limit(limit + 1)).mappings().all()
    files = []
    for row in rows[:limit]:
        path = str(row["payload"].get("path") or "")
        child = _resolved_child(root, root / path)
        if not child or not child.is_file():
            continue
        files.append({"artifact_id": row["entity_id"], "name": child.name, "path": path,
                      "size_bytes": child.stat().st_size, "previewable": child.suffix.lower() in _PREVIEWABLE_SUFFIXES,
                      "media_type": mimetypes.guess_type(child.name)[0] or "application/octet-stream"})
    return {"root_path": run["payload"].get("result_output_dir") or run["payload"].get("output_dir", ""),
            "exists": True, "file_count": len(files), "directory_count": 0, "directories": [],
            "total_size_bytes": sum(f["size_bytes"] for f in files), "files": files,
            "truncated": len(rows) > limit}
