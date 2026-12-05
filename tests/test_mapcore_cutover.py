import json
from pathlib import Path

import pytest
from sqlalchemy import update
from test_mapcore_migration import seed, store

from backend.services.mapcore import schema as db
from backend.services.mapcore import binding
from backend.services.mapcore.cutover import activate, rollback
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict


def test_offline_activation_backup_rollback_and_recovery(store, tmp_path, monkeypatch):
    seed(tmp_path)
    output = tmp_path / 'outputs/T011/report.md'
    output.parent.mkdir(parents=True)
    output.write_text('verified legacy result')
    monkeypatch.setattr(binding, "configured_store", lambda: store)
    original = {str(p): p.read_bytes() for p in tmp_path.rglob("*.json")}
    with pytest.raises(ValueError, match="offline"):
        activate(store, tmp_path)
    result = activate(store, tmp_path, offline_confirmed=True)
    assert result["authority"] == "mapcore"
    assert binding.resolve(tmp_path).project_id == "legacy"
    assert len(list((tmp_path / ".biolab/mapcore/backups").glob("*.tar.gz"))) == 1
    assert all(Path(p).read_bytes() == value for p, value in original.items())
    assert store.get_entity("legacy", "task", "a1")["payload"]["plan_ref"]
    # Crash after SQL commit but before final marker write remains fenced.
    marker = binding.marker_path(tmp_path)
    marker.write_text(
        json.dumps(
            {"schema": "mapcore.binding.v1", "authority": "transition", "project_id": "legacy"}
        )
    )
    with pytest.raises(binding.MapCoreAuthorityError):
        binding.resolve(tmp_path)
    assert activate(store, tmp_path, offline_confirmed=True)["resumed"]
    assert rollback(store, str(tmp_path), offline_confirmed=True)["authority"] == "legacy"
    assert binding.resolve(tmp_path) is None
    assert store.project("legacy")["authority"] == "staged"


def test_rollback_refuses_to_lose_new_map_changes(store, tmp_path):
    seed(tmp_path)
    output = tmp_path / 'outputs/T011/report.md'
    output.parent.mkdir(parents=True)
    output.write_text('verified legacy result')
    activate(store, tmp_path, offline_confirmed=True)
    with store.transaction("legacy") as tx:
        tx.put(
            "project_goal",
            "overall",
            {"direction": "New goal"},
            expected_revision=1,
            actor=Actor("human", "u"),
            event_type="project.goal_changed",
            idempotency_key="new",
        )
    with pytest.raises(MapCoreConflict, match="New SQL changes"):
        rollback(store, str(tmp_path), offline_confirmed=True)
    assert binding.marker_path(tmp_path).exists()


def test_active_legacy_task_blocks_cutover(store, tmp_path):
    seed(tmp_path)
    path = tmp_path / ".biolab/sessions/execution/exec1/session.json"
    content = json.loads(path.read_text())
    content["actions"][0]["status"] = "running"
    content["current_action"]["status"] = "running"
    path.write_text(json.dumps(content))
    with pytest.raises(MapCoreConflict, match="active execution"):
        activate(store, tmp_path, offline_confirmed=True)
    assert not binding.marker_path(tmp_path).exists()
