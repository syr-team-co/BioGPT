from pathlib import Path

import pytest
from test_mapcore_planning_adapters import live as live_fixture
from test_mapcore_store import store as store_fixture

from backend.services.files import project_chat_file_service as legacy
from backend.services.mapcore.binding import MapCoreAuthorityError
from backend.services.session.mapcore_file_tool_service import project_file_changes

store, live = store_fixture, live_fixture


def test_tool_proposes_and_reads_but_cannot_approve(live):
    root, commands = live
    source = Path(root) / "outputs" / "note.txt"
    source.parent.mkdir()
    source.write_text("notes")
    args = dict(specialist_instance_id="robin", chat_session_id="chat1", request_id="call1")
    proposed = project_file_changes(
        root, **args, operation="move", path="outputs/note.txt", destination="outputs/new.txt"
    )
    assert proposed["status"] == "preview" and source.exists()
    assert proposed["requested_by"]["kind"] == "specialist"
    before = commands.store.project("p1")["head_seq"]
    assert (
        project_file_changes(
            root, **args, operation="receipt", operation_id=proposed["operation_id"]
        )
        == proposed
    )
    history = project_file_changes(root, **args, operation="history")
    assert history["items"][0]["entity_id"] == proposed["operation_id"]
    assert commands.store.project("p1")["head_seq"] == before
    for operation in ("approve", "execute", "merge"):
        with pytest.raises(ValueError, match="never approve"):
            project_file_changes(
                root, **args, operation=operation, operation_id=proposed["operation_id"]
            )


def test_legacy_file_paths_fail_closed_before_mutation(live):
    root, _ = live
    with pytest.raises(MapCoreAuthorityError):
        legacy.project_files(
            root,
            scope_key="roster:r1",
            specialist_instance_id="robin",
            operation="write",
            path="outputs/unsafe.txt",
            content="new data",
        )
    with pytest.raises(MapCoreAuthorityError):
        legacy._apply(
            root, {"operation": "write", "path": "outputs/unsafe.txt", "content": "new data"}
        )
    assert not (Path(root) / "outputs/unsafe.txt").exists()


def test_unbound_or_corrupt_binding_never_uses_legacy(tmp_path):
    args = dict(
        specialist_instance_id="robin",
        chat_session_id="chat1",
        request_id="call1",
        operation="history",
    )
    with pytest.raises(ValueError, match="live MapCore"):
        project_file_changes(str(tmp_path), **args)
    marker = tmp_path / ".biolab/mapcore/binding.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("broken")
    with pytest.raises(MapCoreAuthorityError):
        project_file_changes(str(tmp_path), **args)
