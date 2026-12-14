"""Studio file namespace. No TaskCommands, artifact publication or map writes.

The database and backups are platform owned. Only scripts/outputs/previews are
mounted writable in the editing container. Sources remain project-relative.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[3]
WRITABLE = ("scripts", "outputs", "previews")
ACTIVE = {"running", "stopping", "saving_environment"}
# Listing every project stats hundreds of folders and queries the map. Task access must not depend on it.
PROJECT_CACHE_SECONDS = 15


def studio_path(path):
    """Reserved project-data namespace, also for projects with project_data/."""
    parts = PurePosixPath(str(path).replace("\\", "/")).parts
    return bool(parts and (parts[0] == "studio" or parts[:2] == ("project_data", "studio")))


def safe_path(root, relative="", *, write=False):
    text = str(relative or "")
    parts = PurePosixPath(text).parts
    if text.startswith("/") or "\\" in text or ":" in text or any(
        p in {"..", "."} or p.startswith(".") for p in text.split("/") if p
    ):
        raise ValueError("Use a relative path without hidden files or traversal")
    if write and (not parts or parts[0] not in WRITABLE or len(parts) < 2):
        raise ValueError("Only this Studio task's scripts, outputs and previews are writable")
    root = Path(root)
    # Check every existing ancestor, including the project/studio roots.
    for candidate in (root, *root.parents):
        if candidate.is_symlink():
            raise ValueError("Symbolic links are not supported")
    value = root
    for part in parts:
        value /= part
        if value.is_symlink():
            raise ValueError("Symbolic links are not supported")
    if value.exists():
        mode = value.stat()
        if not (stat.S_ISREG(mode.st_mode) or stat.S_ISDIR(mode.st_mode)):
            raise ValueError("Only ordinary files and directories are supported")
        if value.is_file() and mode.st_nlink != 1:
            raise ValueError("Hard-linked files are not supported")
    return value


def file_stamp(path):
    st = path.stat()
    # Stat identity avoids hashing multi-GB input matrices on every chat turn.
    result = {"bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "directory": path.is_dir()}
    if path.is_file() and st.st_size <= 8 * 1024 * 1024:
        result["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


@contextmanager
def open_read(root, relative):
    """Pin each path component; a background tool cannot swap in a symlink."""
    value = safe_path(root, relative)
    if os.name != "posix":
        with value.open("rb") as stream:
            yield stream
        return
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = PurePosixPath(relative).parts
        if not parts:
            raise ValueError("Choose a file")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Choose a regular, non-linked file")
            yield stream
    finally:
        os.close(parent)


def write_preview(root, name, content):
    """Only generated PNGs; pin directory and reject link swaps before truncating."""
    target = safe_path(root, 'previews/' + name, write=True)
    if os.name != 'posix':
        target.write_bytes(content)
        return
    directory = os.open(Path(root) / 'previews', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('Preview target must be an ordinary file')
            os.ftruncate(stream.fileno(), 0)
            stream.write(content)
    finally:
        os.close(directory)


def list_files(root, relative=""):
    base = safe_path(root, relative)
    if not base.is_dir():
        raise ValueError("Select a directory")
    entries = []
    # safe_path has checked the entire ancestor chain. A DirEntry is exactly
    # one child, so we only need to validate its name, type and link count.
    with os.scandir(base) as children:
        for child in children:
            if child.name.startswith(".") or "\\" in child.name or ":" in child.name:
                continue
            try:
                directory = child.is_dir(follow_symlinks=False)
                if directory and hasattr(child, "is_junction") and child.is_junction():
                    continue
                size = 0
                if not directory:
                    if not child.is_file(follow_symlinks=False):
                        continue
                    meta = child.stat(follow_symlinks=False)
                    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                        continue
                    size = meta.st_size
                entries.append({"path": Path(child.path).relative_to(root).as_posix(),
                                "name": child.name, "directory": directory, "bytes": size})
            except (ValueError, OSError):
                continue
    entries.sort(key=lambda row: (not row["directory"], row["name"].lower()))
    return entries


def manifest(root, *, hash_small_files=True, skipped=None):
    """Ordinary files in the writable folders.

    A tool can leave symbolic links, hard links or special files there. They are
    never part of a Studio task: they are left out (and reported in ``skipped``)
    so that one such entry cannot fail every view, snapshot and restore.
    """
    result = {}
    for folder in WRITABLE:
        base = safe_path(root, folder)
        if not base.exists():
            continue
        for current, dirs, names in os.walk(base, followlinks=False):
            kept = []
            for name in dirs:
                if name.startswith("."):
                    continue
                if (Path(current) / name).is_symlink():
                    if skipped is not None:
                        skipped.append((Path(current) / name).relative_to(root).as_posix())
                    continue
                kept.append(name)
            dirs[:] = kept
            for name in names:
                if name.startswith("."):
                    continue
                rel = (Path(current) / name).relative_to(root).as_posix()
                try:
                    path = safe_path(root, rel)
                except ValueError:
                    if skipped is not None:
                        skipped.append(rel)
                    continue
                if path.is_file():
                    if hash_small_files:
                        result[rel] = file_stamp(path)
                    else:
                        st = path.stat()
                        result[rel] = {"bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "directory": False}
                    if len(result) > 5000:
                        raise ValueError("Studio task exceeds 5,000 files")
    return result


def remove_unsupported(root, relative):
    """Unlink a link or special file inside a writable folder (never its target, never a directory)."""
    parts = PurePosixPath(str(relative)).parts
    if len(parts) < 2 or parts[0] not in WRITABLE or any(p in {"..", "."} for p in parts):
        return False
    value = Path(root)
    for part in parts[:-1]:
        value /= part
        if value.is_symlink() or not value.is_dir():
            return False
    value /= parts[-1]
    try:
        info = os.lstat(value)
    except OSError:
        return False
    if stat.S_ISDIR(info.st_mode):
        return False
    os.unlink(value)
    return True


class StudioFiles:
    def __init__(self, state_dir=None, files_root=None):
        self.state_dir = Path(state_dir or REPO / "instance" / "studio")
        self.files_root = Path(files_root or REPO / "files")

    @contextmanager
    def db(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.state_dir / "studio.sqlite", timeout=30)
        conn.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, project TEXT NOT NULL, payload TEXT NOT NULL)")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def projects(self, *, fresh=False):
        cached = getattr(self, "_projects", None)
        if not fresh and cached and time.monotonic() - cached[0] < PROJECT_CACHE_SECONDS:
            return [dict(row) for row in cached[1]]
        base = self.files_root.resolve() if self.files_root.is_dir() else None
        roots = set()
        if base is not None:
            # DirEntry already has the type on supported mounts. Avoid multiple
            # stat/realpath round trips for each of the local project roots.
            with os.scandir(base) as entries:
                roots.update(base / e.name for e in entries
                             if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)
                             and not (hasattr(e, "is_junction") and e.is_junction()))
        registered = set()
        try:
            from sqlalchemy import select
            from backend.services.mapcore.store import configured_store
            from backend.services.mapcore import schema
            with configured_store().read_snapshot() as conn:
                registered.update(Path(p) for p in conn.execute(select(schema.projects.c.source_path)).scalars())
        except Exception:
            pass  # File-backed projects remain usable without a configured map.
        for root in registered - roots:
            if not root.is_dir() or root.is_symlink():
                continue
            root = root.resolve()
            # The dot rule of the folder scan also applies to map-registered paths below files/.
            if base is not None and base in root.parents and any(
                    part.startswith(".") for part in root.relative_to(base).parts):
                continue
            roots.add(root)
        records = []
        for root in roots:
            records.append({"id": hashlib.sha256(str(root).encode()).hexdigest()[:24],
                            "name": root.name, "path": str(root)})
        records = sorted({r["id"]: r for r in records}.values(), key=lambda x: x["name"].lower())
        self._projects = (time.monotonic(), records)
        return [dict(row) for row in records]

    def project(self, project_id):
        row = next((p for p in self.projects() if p["id"] == project_id), None)
        if not row:   # e.g. a project created a few seconds ago
            row = next((p for p in self.projects(fresh=True) if p["id"] == project_id), None)
        if not row:
            raise ValueError("Select an existing project")
        from backend.services.biolab.worker.container_runtime_service import resolve_project_data_dir
        root, data = resolve_project_data_dir(row["path"])
        safe_path(data)
        return {**row, "path": root, "data_path": data}

    def instances(self, project_id):
        from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry
        project = self.project(project_id)
        return ProjectSpecialistInstanceRegistry().list_instances(project_path=project["path"])

    def create(self, project_id, title, source, instance_id=""):
        project = self.project(project_id)
        original = safe_path(project["data_path"], source)
        if not source or not original.is_file() or studio_path(source):
            raise ValueError("Choose an original project figure, not a Studio output")
        if original.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
            raise ValueError("Choose a PDF or figure")
        image, specialist = "", "Base environment"
        if instance_id.startswith('studio:'):
            source_task = self.get(instance_id[len('studio:'):])
            if source_task['project_id'] != project_id or not source_task.get('saved_environments'):
                raise ValueError('Select a saved Studio environment in this project')
            image = source_task['saved_environments'][-1]['snapshot_image']
            specialist = source_task['specialist'] + ' · Studio snapshot'
        elif instance_id:
            instance = next((i for i in self.instances(project_id) if i.instance_id == instance_id), None)
            if instance is None:
                raise ValueError("Specialist does not belong to this project")
            image = str(instance.environment_version_id or "")
            specialist = str(instance.specialist_name or instance.instance_id)
        task_id = uuid.uuid4().hex
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            used = [int(m.group(1)) for row in conn.execute("SELECT payload FROM tasks WHERE project=?", (project_id,))
                    for m in [re.fullmatch(r"S(\d+)", str(json.loads(row[0]).get("display_id") or ""))] if m]
            folder = safe_path(project["data_path"], "studio")
            if folder.is_dir():   # folders of deleted tasks stay on disk and keep their number
                used += [int(m.group(1)) for child in folder.iterdir() for m in [re.match(r"S(\d+)_", child.name)] if m]
            number = max(used, default=0) + 1
            name = f"S{number:03d}_{task_id[:8]}"
            root = safe_path(project["data_path"], "studio/" + name)
            root.mkdir(parents=True, exist_ok=False)
            for directory in (*WRITABLE, "history"):
                (root / directory).mkdir()
            sources = [{"path": source, "fingerprint": file_stamp(original)}]
            (root / "sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")
            task = {"id": task_id, "project_id": project_id, "project_path": project["path"],
                    "data_path": project["data_path"], "root": str(root), "folder": "studio/" + name,
                    "display_id": f"S{number:03d}", "title": str(title or original.stem)[:200],
                    "source": source, "sources": sources, "image": image, "specialist": specialist,
                    "specialist_instance_id": instance_id, "state_dir": str(self.state_dir),
                    "status": "idle", "created_at": time.time(), "messages": [], "turns": [],
                    "active_turn": None}
            conn.execute("INSERT INTO tasks VALUES (?, ?, ?)", (task_id, project_id, json.dumps(task)))
        return task

    def get(self, task_id):
        with self.db() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise KeyError("Studio task not found")
        task = json.loads(row[0])
        task['state_dir'] = str(self.state_dir)
        # Checked against this task's own project folder. Enumerating every project
        # here made each poll, file read and model step as slow as the project list.
        root = Path(task["project_path"])
        if (not root.is_dir() or root.is_symlink()
                or hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:24] != task["project_id"]):
            raise ValueError("Studio project binding changed")
        from backend.services.biolab.worker.container_runtime_service import resolve_project_data_dir
        _, data = resolve_project_data_dir(str(root.resolve()))
        if str(safe_path(data, task["folder"])) != task["root"]:
            raise ValueError("Studio project binding changed")
        return task

    def delete(self, task_id):
        """Forget the task record. Its Studio folder and figures stay on disk."""
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT payload FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError("Studio task not found")
            conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        return json.loads(row[0])

    def tasks(self, project_id):
        self.project(project_id)
        with self.db() as conn:
            return [json.loads(row[0]) for row in conn.execute("SELECT payload FROM tasks WHERE project=? ORDER BY rowid DESC", (project_id,))]

    def mutate(self, task_id, change):
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT payload FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError("Studio task not found")
            task = json.loads(row[0])
            change(task)
            conn.execute("UPDATE tasks SET payload=? WHERE id=?", (json.dumps(task, ensure_ascii=False), task_id))
            return task

    def snapshot(self, task, key):
        """Trusted history is never writable by the LLM container."""
        root = Path(task["root"])
        entries = manifest(root)
        dest = safe_path(root, "history/" + key)
        dest.mkdir(exist_ok=False)
        for rel in entries:
            target = safe_path(dest, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_path(root, rel), target)
        (dest / "manifest.json").write_text(json.dumps(entries), encoding="utf-8")
        return entries

    def restore(self, task, key):
        # Caller must have stopped the runtime and reserved this task atomically.
        root = Path(task["root"])
        snap = safe_path(root, "history/" + key)
        entries = json.loads(safe_path(snap, "manifest.json").read_text())
        unsupported = []
        current = manifest(root, skipped=unsupported)
        for rel in current:
            safe_path(root, rel, write=True).unlink()
        for rel in unsupported:
            remove_unsupported(root, rel)
        for rel in entries:
            target = safe_path(root, rel, write=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_path(snap, rel), target)

    def record_source(self, task_id, relative):
        task = self.get(task_id)
        path = safe_path(task["data_path"], relative)
        if studio_path(relative):
            return
        stamp = file_stamp(path)
        def update(row):
            row["sources"] = [s for s in row["sources"] if s["path"] != relative] + [{"path": relative, "fingerprint": stamp}]
        task = self.mutate(task_id, update)
        safe_path(task["root"], "sources.json").write_text(json.dumps(task["sources"], ensure_ascii=False, indent=2), encoding="utf-8")

    def source_changes(self, task):
        changed = []
        for source in task["sources"]:
            try:
                path = safe_path(task["data_path"], source["path"])
                st = path.stat()
                old = source['fingerprint']
                same = st.st_mtime_ns == old['mtime_ns'] and st.st_size == old['bytes'] and path.is_dir() == old['directory']
            except (ValueError, OSError):
                same = False
            if not same:
                changed.append(source["path"])
        return changed


studio_files = StudioFiles()
