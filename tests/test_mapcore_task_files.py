import pytest
from test_mapcore_files import files as files_fixture, output, approve, artifact
from test_mapcore_execution import runtime as runtime_fixture
from test_mapcore_store import store as store_fixture
from test_mapcore_task_commands import commands as commands_fixture, create, propose

from backend.services.files.mapcore_task_files import propose_task_change
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict

store, commands, files, runtime = store_fixture, commands_fixture, files_fixture, runtime_fixture
HUMAN = Actor("human", "user")


def task_change(files, commands, action_id, operation, **kw):
    return propose_task_change(
        files[0],
        action_id=action_id,
        operation=operation,
        actor=HUMAN,
        expected_version=commands.current(action_id)[1]["version"],
        request_id=operation,
        **kw,
    )


def test_task_move_moves_controls_and_future_output_root(commands, runtime, files):
    service, root = files
    run, path, aid = output(commands, runtime, files)
    state, _ = commands.current(run["action_id"])
    (root / state["root_dir"] / "task_card.json").write_text('{"status":"forged"}')
    p = task_change(files, commands, run["action_id"], "move", destination="outputs/Renamed")
    approve(service, p)
    with pytest.raises(MapCoreConflict, match="file change holds"):
        propose(commands, run["action_id"])
    service.execute(p["operation_id"])
    state, action = commands.current(run["action_id"])
    assert state["root_dir"] == "outputs/Renamed" and action["status"] == "reviewing"
    assert artifact(commands, aid)["payload"]["path"].startswith("outputs/Renamed/")
    assert (root / "outputs/Renamed/task_card.json").exists()
    restored = service.propose(
        actor=HUMAN, request_id="undo", operation="restore", undo_of=p["operation_id"]
    )
    approve(service, restored)
    service.execute(restored["operation_id"])
    assert (root / path).exists()


def test_recycle_unrun_task_without_folder_and_restore(commands, files):
    service, root = files
    task = create(commands)
    p = task_change(files, commands, task["action_id"], "trash")
    approve(service, p)
    service.execute(p["operation_id"])
    with pytest.raises(ValueError, match="deleted"):
        commands.current(task["action_id"])
    restore = service.propose(
        actor=HUMAN, request_id="restore", operation="restore", undo_of=p["operation_id"]
    )
    approve(service, restore)
    service.execute(restore["operation_id"])
    assert commands.current(task["action_id"])[1]["status"] == "awaiting_confirmation"
    assert not (root / task["output_dir"]).exists()


def test_merge_preserves_file_producer_and_only_one_live_card(commands, runtime, files):
    service, root = files
    run, path, aid = output(commands, runtime, files)
    target = create(commands, "target")
    (root / target["output_dir"]).mkdir()
    p = task_change(
        files,
        commands,
        run["action_id"],
        "merge",
        target_action_id=target["action_id"],
        expected_target_version=1,
    )
    approve(service, p)
    service.execute(p["operation_id"])
    with pytest.raises(ValueError, match="merged"):
        commands.current(run["action_id"])
    data = artifact(commands, aid)["payload"]
    assert data["producer_action_id"] == run["action_id"]
    assert "/merged/T001/" in data["path"] and (root / data["path"]).exists()
    # New plans must name the current location, not a deleted pre-merge path.
    with pytest.raises(ValueError, match='Invalid input paths'):
        create(commands, "stale-consumer", inputs=[path])
    consumer = create(commands, "consumer", inputs=[data['path']])
    refs = runtime.preview(consumer["action_id"])["snapshot"]["input_refs"]
    assert refs[0]["producer_action_id"] == run["action_id"]
    assert refs[0]["canonical_producer_action_id"] == target["action_id"]
    restore = service.propose(
        actor=HUMAN, request_id="undo", operation="restore", undo_of=p["operation_id"]
    )
    approve(service, restore)
    service.execute(restore["operation_id"])
    assert (root / path).exists() and commands.current(run["action_id"])
