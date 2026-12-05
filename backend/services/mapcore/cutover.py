"""Offline, restartable authority switch; never silently fall back to legacy.

Deployment must stop all project writers first. The marker is installed as a
fence BEFORE SQL becomes live. A crash leaves a fenced, resumable transition.
Rollback to legacy is permitted only before any post-activation SQL mutation.
After that, restore a MapCore-compatible deployment against this same database.
"""

import hashlib
import json
import os
import tarfile
from pathlib import Path

from sqlalchemy import select, update

from . import schema as db
from .binding import marker_path
from .events import Actor
from .migration import inventory, stage_import
from .store import MapCoreConflict, canonical, now


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_imported_locations(store, project_id):
    """Location/content evidence only; never changes reviewed scientific status."""
    from backend.services.files.mapcore_filesystem import ProjectFilesystem

    project = store.project(project_id)
    if project["authority"] != "staged":
        raise MapCoreConflict("Location verification belongs to offline staging")
    fs = ProjectFilesystem(project["source_path"])
    with store.read_snapshot() as conn:
        rows = list(
            conn.execute(
                select(db.entities).where(
                    db.entities.c.project_id == project_id,
                    db.entities.c.entity_type == "artifact",
                    db.entities.c.deleted.is_(False),
                )
            ).mappings()
        )
    cache, checked = {}, []
    for row in rows:
        value = row["payload"]
        if value.get("availability") not in {"available", "recorded", "unavailable"} or value.get("sha256"):
            continue
        path = str(value.get("path") or "")
        if path not in cache:
            try:
                entries = fs.manifest(path)
                if len(entries) != 1 or entries[0]["directory"]:
                    raise ValueError("Not a regular output file")
                cache[path] = {
                    k: entries[0][k] for k in ("sha256", "bytes", "mtime_ns", "inode", "device")
                }
            except (OSError, ValueError):
                cache[path] = None
        proof = cache[path]
        checked.append(
            (
                row,
                {
                    **value,
                    **(proof or {}),
                    "availability": "available" if proof else "unavailable",
                    "verification_issue": (
                        "" if proof else "Legacy output is missing or unsafe to verify"
                    ),
                },
            )
        )
    with store.transaction(project_id) as tx:
        if store._project(tx.conn, project_id)["authority"] != "staged":
            raise MapCoreConflict("Project authority changed during verification")
        for row, value in checked:
            if row['payload'] == value:
                continue
            tx.put(
                "artifact",
                row["entity_id"],
                value,
                expected_revision=row["revision"],
                actor=Actor("system", "mapcore-migration"),
                event_type="entity.imported",
                idempotency_key="verify-import:" + row["entity_id"] + ':' + str(row['revision']),
                owner_id=row["owner_id"],
            )
    return {
        "checked": len(checked),
        "unavailable": sum(v["availability"] == "unavailable" for _, v in checked),
    }


def activate(store, project_path, *, offline_confirmed=False, verify_files=True):
    if not offline_confirmed:
        raise ValueError("Stop backend and runner writers; confirm offline maintenance explicitly")
    root = Path(project_path).resolve()
    marker = marker_path(root)
    if any(p.is_symlink() for p in (root, root / ".biolab", marker.parent, marker)):
        raise ValueError("Authority paths cannot be symlinks")
    existing = json.loads(marker.read_text()) if marker.exists() else None
    if existing:
        pid = existing["project_id"]
        project = store.project(pid)
        migration = project["migration"]
        if inventory(str(root))["source_fingerprint"] != migration["source_fingerprint"]:
            raise MapCoreConflict(
                "Legacy metadata changed after the cutover fence; inspect before recovery"
            )
        if project["authority"] == "mapcore":
            atomic_json(
                marker, {"schema": "mapcore.binding.v1", "authority": "mapcore", "project_id": pid}
            )
            return {"project_id": pid, "authority": "mapcore", "resumed": True}
    else:
        snapshot = inventory(str(root))
        if snapshot["warnings"]:
            raise MapCoreConflict(
                "Resolve migration warnings before cutover: " + "; ".join(snapshot["warnings"])
            )
        pid = snapshot["project_id"]
        stage_import(store, snapshot)
        # Copy exact metadata into a non-overwriting archive, not raw datasets.
        backup = root / ".biolab/mapcore/backups" / (snapshot["source_fingerprint"] + ".tar.gz")
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            with backup.open("xb") as stream:
                with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                    for name in snapshot["source_files"]:
                        archive.add(root / name, arcname=name, recursive=False)
            os.chmod(backup, 0o600)
        with tarfile.open(backup) as archive:
            for name, digest in snapshot["source_files"].items():
                content = archive.extractfile(name).read()
                if hashlib.sha256(content).hexdigest() != digest:
                    raise MapCoreConflict(
                        "Legacy rollback archive does not match the staged snapshot"
                    )
        atomic_json(
            marker, {"schema": "mapcore.binding.v1", "authority": "transition", "project_id": pid}
        )
    verification = verify_imported_locations(store, pid) if verify_files else None
    if verification and verification['unavailable']:
        raise MapCoreConflict('Some recorded outputs are missing or unsafe; inspect the staged artifacts before activation')
    fresh = inventory(str(root))
    with store.transaction(pid) as tx:
        project = store._project(tx.conn, pid)
        if fresh["source_fingerprint"] != project["migration"]["source_fingerprint"]:
            raise MapCoreConflict(
                "Source changed during offline activation; project remains fenced"
            )
        info = {
            **project["migration"],
            "activation_head": project["head_seq"],
            "activated_at": now(),
            "cutover_ready": True,
        }
        tx.conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == pid)
            .values(authority="mapcore", migration=info)
        )
    atomic_json(marker, {"schema": "mapcore.binding.v1", "authority": "mapcore", "project_id": pid})
    return {
        "project_id": pid,
        "authority": "mapcore",
        "activation_head": info["activation_head"],
        "legacy_files_unchanged": True,
        "file_verification": verification,
    }


def rollback(store, project_path, *, offline_confirmed=False):
    if not offline_confirmed:
        raise ValueError("Rollback requires offline maintenance")
    marker = marker_path(project_path)
    if not marker.exists():
        raise ValueError("Project is not bound to MapCore")
    pid = json.loads(marker.read_text())["project_id"]
    fresh = inventory(project_path)
    with store.transaction(pid) as tx:
        project = store._project(tx.conn, pid)
        migration = project["migration"]
        if project["head_seq"] != migration.get("activation_head", project["head_seq"]):
            raise MapCoreConflict(
                "New SQL changes exist. Keep HiRes and roll back only to a MapCore-compatible deployment; legacy rollback would lose changes."
            )
        if fresh["source_fingerprint"] != migration["source_fingerprint"]:
            raise MapCoreConflict("Legacy files changed; rollback cannot restore them implicitly")
        tx.conn.execute(
            update(db.projects).where(db.projects.c.project_id == pid).values(authority="staged")
        )
    # Losing the marker only becomes safe after SQL is inactive and no events
    # would be lost. Preserve the fence as an audit receipt instead of deleting.
    os.replace(marker, marker.with_name("binding.rolled-back.json"))
    return {"project_id": pid, "authority": "legacy", "sql_snapshot_retained": True}
