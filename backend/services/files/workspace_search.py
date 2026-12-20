"""Read-only palette search. Use the publication index, not a recursive directory walk."""
from collections import deque
from pathlib import Path
import os
import time

from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from .figure_index import _safe, FIGURES


def _published(bound, query):
    if not bound:
        return []
    e = db.entities.c
    path = e.payload["path"].as_string()
    pattern = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    with bound.store.read_snapshot() as conn:
        bound.tasks()._live(conn)
        return conn.execute(select(path).where(
            e.project_id == bound.project_id, e.entity_type == "artifact", e.deleted.is_(False),
            e.payload["availability"].as_string() == "available",
            e.payload["staged"].as_boolean().is_not(True), e.payload["archived"].as_boolean().is_not(True),
            path.ilike("%" + pattern + "%", escape="!"),
        ).distinct().order_by(path).limit(48)).scalars().all()


def search_workspace(project_path, query):
    from backend.services.biolab.worker.container_runtime_service import resolve_project_data_dir

    query = query.strip().replace("\\", "/").removeprefix("/workspace/project_data/")
    if not 2 <= len(query) <= 160 or "\0" in query:
        raise ValueError("Search for 2–160 characters")
    project, data = resolve_project_data_dir(str(project_path))
    root = Path(data).resolve()
    if Path(data).is_symlink() or not root.is_relative_to(Path(project).resolve()):
        raise ValueError("Invalid project data directory")
    bound = resolve(project)
    prefix = root.relative_to(Path(project).resolve()).as_posix()
    prefix = "" if prefix == "." else prefix + "/"
    items = {}
    needle = query.casefold()

    def include(name):
        if (not name or name in items or needle not in name.casefold() or
                any(part.startswith(".") or part.lower() in {"__pycache__", "node_modules"}
                    for part in name.split("/")) or _safe(root, name) != name):
            return
        items[name] = {"path": prefix + name, "kind": "Figure" if Path(name).suffix.lower() in FIGURES else "File"}

    indexed = _published(bound, query)
    for value in indexed:
        include(value)
        if len(items) == 24:
            break

    # Unregistered input files: a small breadth-first sample, never following links.
    pending = deque([(root, 0)])
    scanned = 0
    deadline = time.monotonic() + .09
    while pending and len(items) < 24 and scanned < 400 and time.monotonic() < deadline:
        folder, depth = pending.popleft()
        try:
            with os.scandir(folder) as children:
                for entry in children:
                    scanned += 1
                    if len(items) >= 24 or scanned > 400 or time.monotonic() >= deadline:
                        return {"items": list(items.values()), "limited": True}
                    if (entry.name.startswith(".") or entry.name.lower() in {"__pycache__", "node_modules"}
                            or "\\" in entry.name or entry.is_symlink()):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if bound and depth == 0 and entry.name == "outputs":
                            continue
                        if depth < 3 and len(pending) < 24 and not getattr(entry, "is_junction", lambda: False)():
                            pending.append((Path(entry.path), depth + 1))
                    elif entry.is_file(follow_symlinks=False):
                        include(Path(entry.path).relative_to(root).as_posix())
        except OSError:
            continue
    return {"items": list(items.values()), "limited": bool(pending) or len(indexed) == 48}
