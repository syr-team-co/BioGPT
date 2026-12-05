"""Frozen output scope for a Task Run; no model-generated overwrite whitelist."""
import os
from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.store import MapCoreConflict
from backend.services.session.task_unit_protocol import checked_path
from .mapcore_content import stat_token


def protected_paths(store, conn, project_id, action_id, root):
    protected = set()
    rows = conn.execute(select(db.entities.c.entity_type, db.entities.c.entity_id, db.entities.c.payload).where(
        db.entities.c.project_id == project_id, db.entities.c.deleted.is_(False),
        db.entities.c.entity_type.in_(["task", "artifact"])))
    for kind, identity, data in rows:
        if kind == "task":
            path = data.get("task_root_dir", "")
            foreign = identity != action_id
        else:
            path = data.get("path", "")
            foreign = bool(data.get("producer_action_id") and data["producer_action_id"] != action_id)
        if foreign and (path == root or path.startswith(root + "/")):
            protected.add(path)
    return sorted(protected)


def check_target(policy, path, protected=()):
    root, destination = policy["unit_root"], policy["destination"]
    if not (path.startswith(root + "/") and path.startswith(destination + "/")):
        raise MapCoreConflict("Publication is limited to this Task Unit's confirmed result directory")
    checked_path(path[len(root) + 1:])
    if any(path == p or path.startswith(p + "/") for p in protected):
        raise MapCoreConflict("Publication cannot change another task's files: " + path)


def capture_baseline(fs, policy, protected=()):
    """Stat ordinary output files, skipping work/history; do not hash large inputs."""
    base = fs.path(policy["destination"])
    baseline = {}
    if not base.exists():
        return baseline
    if not base.is_dir():
        raise MapCoreConflict("The result directory is no longer a directory")
    visited = 0

    def visit(folder):
        nonlocal visited
        with os.scandir(folder) as entries:
            for entry in entries:
                visited += 1
                if visited > 100000:
                    raise MapCoreConflict("Task output scope exceeds the file inventory limit")
                path = (folder / entry.name).relative_to(fs.root).as_posix()
                try:
                    check_target(policy, path, protected)
                except (ValueError, MapCoreConflict):
                    continue
                if entry.is_symlink():
                    continue  # path() rejects it if subsequently targeted
                if entry.is_dir(follow_symlinks=False):
                    visit(folder / entry.name)
                elif entry.is_file(follow_symlinks=False):
                    token = stat_token(fs.path(path))
                    if token is None:
                        raise MapCoreConflict("Result changed while recording the Run's output scope")
                    baseline[path] = token
    visit(base)
    return baseline


def checked_destination(fs, policy, path, stamp):
    """Hash only touched destinations and verify against the frozen start state."""
    if policy.get("mode") == "task_scope":
        expected = policy["baseline"].get(path)
        if stat_token(fs.path(path)) != expected:
            raise MapCoreConflict("Publication destination changed since Run approval: " + path)
        before = stamp(fs, path)
        if stat_token(fs.path(path)) != expected:
            raise MapCoreConflict("Publication destination changed during verification: " + path)
        return before
    before = stamp(fs, path)
    if before and (path not in policy["replace"] or before != policy["before"].get(path)):
        raise MapCoreConflict("Unapproved collision or changed destination: " + path)
    if not before and path in policy["before"]:
        raise MapCoreConflict("Previously approved destination disappeared: " + path)
    return before
