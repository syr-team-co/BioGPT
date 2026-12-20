"""Frozen input identities and content must survive batching, caching and concurrency."""
import hashlib
import os
from collections import OrderedDict
from pathlib import Path

import pytest
from sqlalchemy import event, insert, update

from backend.services.files.mapcore_content import verify_inputs
from backend.services.files import mapcore_input_verification as checks
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.read_models import available_input_revisions
from backend.services.mapcore.store import MapCoreConflict, now
from test_mapcore_planning_adapters import live, store


def registered(live, count=1):
    root, commands = live
    directory = Path(root) / "outputs" / "original"
    directory.mkdir(parents=True)
    refs, artifacts, versions = [], [], []
    for i in range(count):
        aid = f"item-{i}"
        path = f"outputs/original/{i}.txt"
        data = str(i).encode()
        (Path(root) / path).write_bytes(data)
        payload = dict(path=path, bytes=len(data), availability="available",
                       sha256=hashlib.sha256(data).hexdigest())
        shared = dict(project_id="p1", entity_type="artifact", entity_id=aid, revision=1,
                      deleted=False, payload=payload)
        artifacts.append(dict(**shared, updated_at=now()))
        versions.append(dict(**shared, created_at=now()))
        refs.append(dict(path=path, artifact_id=aid, artifact_revision=1))
    with commands.store.engine.begin() as conn:
        conn.execute(insert(db.entities), artifacts)
        conn.execute(insert(db.versions), versions)
    return resolve(root).files(), dict(input_refs=refs), directory / "0.txt"


def test_exact_pairs_batched_and_duplicate_declarations(live):
    files, contract, _ = registered(live, 405)
    contract["input_refs"].append(contract["input_refs"][1].copy())
    sql = []

    def log(conn, cursor, statement, *args):
        if "mapcore_entity_versions" in statement or "mapcore_entities" in statement:
            sql.append(statement)

    event.listen(files.store.engine, "before_cursor_execute", log)
    try:
        verify_inputs(files, contract)
        assert len(sql) == 2
        with files.store.read_snapshot() as conn:
            for confirming in (True, False):
                sql.clear()
                current = available_input_revisions(conn, "p1", contract["input_refs"], confirming=confirming)
                assert len(current) == 405 and len(sql) == 2
        # A second version of the same ID must not be silently skipped.
        contract["input_refs"].append({**contract["input_refs"][0], "artifact_revision": 2})
        with pytest.raises(MapCoreConflict, match="identity"):
            verify_inputs(files, contract)
    finally:
        event.remove(files.store.engine, "before_cursor_execute", log)


def test_deleted_revision_rejected_even_when_warm(live):
    files, contract, _ = registered(live)
    verify_inputs(files, contract)
    with files.store.engine.begin() as conn:
        conn.execute(update(db.versions).where(db.versions.c.entity_id == "item-0").values(deleted=True))
    with pytest.raises(MapCoreConflict, match="identity"):
        verify_inputs(files, contract)


def test_warm_recheck_uses_digest_but_rejects_restored_mtime(live, monkeypatch):
    files, contract, path = registered(live)
    before = path.stat()
    calls = []
    sha256 = hashlib.sha256

    def count(*args, **kwargs):
        calls.append(1)
        return sha256(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", count)
    verify_inputs(files, contract)
    verify_inputs(files, contract)
    assert len(calls) == 1
    path.write_bytes(b"x")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(MapCoreConflict, match="changed"):
        verify_inputs(files, contract)


@pytest.mark.parametrize("change", ["symlink", "parent", "hardlink", "missing", "hidden"])
def test_warm_validation_still_enforces_physical_boundary(live, change):
    files, contract, path = registered(live)
    verify_inputs(files, contract)
    other = path.parent / "alias"
    if change == "symlink":
        path.rename(other)
        path.symlink_to(other)
    elif change == "parent":
        alternate = path.parent.with_name("alternate")
        path.parent.rename(alternate)
        path.parent.symlink_to(alternate, target_is_directory=True)
    elif change == "hardlink":
        os.link(path, other)
    elif change == "missing":
        path.unlink()
    else:
        contract["input_refs"].append({**contract["input_refs"][0], "path": "outputs/.hidden"})
    with pytest.raises((MapCoreConflict, ValueError)):
        verify_inputs(files, contract)


def test_warm_digest_never_overrides_pinned_evidence(live):
    files, contract, _ = registered(live)
    verify_inputs(files, contract)
    with files.store.engine.begin() as conn:
        conn.execute(update(db.versions).where(db.versions.c.entity_id == "item-0")
                     .values(payload={"sha256": "0" * 64, "bytes": 1}))
    with pytest.raises(MapCoreConflict, match="changed"):
        verify_inputs(files, contract)


def test_cache_bounded_and_hits_do_not_extend_lifetime(monkeypatch):
    monkeypatch.setattr(checks, "_cache", OrderedDict())
    monkeypatch.setattr(checks, "_CACHE_LIMIT", 2)
    clock = [0]
    monkeypatch.setattr(checks, "monotonic", lambda: clock[0])
    checks._remember("a", "hash1")
    checks._remember("b", "hash2")
    clock[0] += 10
    assert checks._lookup("a") == "hash1"
    checks._remember("c", "hash3")
    assert checks._lookup("b") is None
    clock[0] = checks._CACHE_SECONDS
    assert checks._lookup("a") is None
    assert checks._lookup("c") == "hash3"


@pytest.mark.parametrize("attribute", ["archived", "staged", "directory", "unavailable", "deleted"])
def test_only_published_files_can_be_confirmed(live, attribute):
    files, contract, _ = registered(live)
    payload = {"availability": "available"}
    if attribute == "directory":
        payload["verified_stamp"] = {"directory": True}
    elif attribute == "unavailable":
        payload["availability"] = attribute
    else:
        payload[attribute] = True
    with files.store.engine.begin() as conn:
        conn.execute(update(db.entities).where(db.entities.c.entity_id == "item-0")
                     .values(deleted=attribute == "deleted", payload=payload))
        assert not available_input_revisions(conn, "p1", contract["input_refs"], confirming=True)
        if attribute in ("deleted", "unavailable"):
            assert not available_input_revisions(conn, "p1", contract["input_refs"])
