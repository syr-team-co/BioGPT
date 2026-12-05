from __future__ import annotations

import pytest

from backend.services.project.project_store import (
    ProjectMetadataVersionConflictError,
    ProjectStore,
)


def test_project_store_creates_and_updates_durable_metadata(tmp_path):
    project = tmp_path / "complex-project"
    project.mkdir()
    store = ProjectStore()

    created = store.ensure(project_path=str(project), project_id="prj_store")
    assert created["project_id"] == "prj_store"
    assert created["name"] == "complex-project"
    assert created["metadata_version"] == 1
    assert created["members"][0]["role"] == "owner"

    updated = store.update(
        project_path=str(project),
        project_id="prj_store",
        changes={
            "name": "Durable Research Program",
            "domain_pack": "biolab",
            "tags": ["long-running", "long-running", "evidence"],
            "members": [
                {"user_id": "lead", "display_name": "Lead", "role": "owner"},
                {"user_id": "reviewer", "role": "viewer"},
            ],
        },
        expected_version=1,
    )

    assert updated["metadata_version"] == 2
    assert updated["domain_pack"] == "biolab"
    assert updated["tags"] == ["long-running", "evidence"]
    assert store.ensure(project_path=str(project), project_id="prj_store") == updated


def test_project_store_rejects_stale_or_invalid_metadata(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = ProjectStore()
    store.ensure(project_path=str(project), project_id="prj_store")

    with pytest.raises(ProjectMetadataVersionConflictError):
        store.update(
            project_path=str(project),
            project_id="prj_store",
            changes={"name": "Stale"},
            expected_version=0,
        )

    with pytest.raises(ValueError, match="Unsupported project member role"):
        store.update(
            project_path=str(project),
            project_id="prj_store",
            changes={"members": [{"user_id": "x", "role": "administrator"}]},
        )
