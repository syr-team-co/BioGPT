"""Explicit project authority locator and fail-closed legacy fencing.

New workspaces are initialized at the public project boundary. Existing legacy
projects require verified offline cutover. This locator stays read-only so
offline inventory and compatibility tests can still read unmarked metadata.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from .store import HiResStore, MapCoreConflict, MapCoreNotConfigured, configured_store


class MapCoreAuthorityError(ValueError):
    pass


def marker_path(project_path):
    root = Path(project_path).expanduser().resolve()
    return root / ".biolab" / "mapcore" / "binding.json"


def is_marked(project_path):
    path = marker_path(project_path)
    # A broken link or directory is still a fence, not permission to use legacy.
    return path.exists() or path.is_symlink()


@dataclass(frozen=True)
class MapBinding:
    store: HiResStore
    project_id: str
    project_path: str

    def tasks(self):
        from .task_commands import TaskCommands

        return TaskCommands(self.store, self.project_id)

    def executions(self):
        from .execution_commands import ExecutionCommands

        return ExecutionCommands(self.store, self.project_id)

    def goals(self):
        from .goal_commands import GoalCommands

        return GoalCommands(self.store, self.project_id)

    def files(self):
        from backend.services.files.mapcore_file_service import MapCoreFiles

        return MapCoreFiles(self.store, self.project_id)


def resolve(project_path):
    if not is_marked(project_path):
        return None
    root = Path(project_path).expanduser().resolve()
    path = marker_path(root)
    try:
        if any(p.is_symlink() for p in (root / ".biolab", path.parent, path)):
            raise ValueError("Authority marker cannot be a symbolic link")
        if path.stat().st_size > 4096:
            raise ValueError("Authority marker is too large")
        marker = json.loads(path.read_text(encoding="utf-8"))
        if marker.get("schema") != "mapcore.binding.v1" or marker.get("authority") != "mapcore":
            raise ValueError("Unsupported authority marker")
        store = configured_store()
        project = store.project(marker["project_id"])
        if project["authority"] != "mapcore":
            raise ValueError("A staged map cannot replace a live project")
        if Path(project["source_path"]).resolve() != root:
            raise ValueError("SQL project is bound to a different project directory")
        return MapBinding(store, project["project_id"], str(root))
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        MapCoreConflict,
        MapCoreNotConfigured,
        SQLAlchemyError,
    ) as exc:
        # Credentials/SQL internals must not leak and failures must never fall
        # back to stale file-backed authority.
        raise MapCoreAuthorityError(
            "MapCore authority is unavailable or mismatched; legacy fallback is disabled"
        ) from exc


def require_legacy(project_path, operation):
    if is_marked(project_path):
        raise MapCoreAuthorityError(
            f"{operation} has not been migrated for this MapCore project; legacy storage is read/write fenced"
        )


def guard_metadata_path(path, operation):
    """Fence trusted project metadata primitives, not ordinary result files."""
    absolute = Path(path).absolute()
    for parent in absolute.parents:
        if parent.name == ".biolab":
            require_legacy(parent.parent, operation)
            return
