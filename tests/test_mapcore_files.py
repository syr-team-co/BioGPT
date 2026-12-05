"""Real temporary files + native lifecycle, on SQLite and disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import update
from test_mapcore_execution import claim, confirm, control, finish, start
from test_mapcore_store import store as store_fixture
from test_mapcore_task_commands import commands as commands_fixture
from test_mapcore_task_commands import create

from backend.services.files.mapcore_file_service import MapCoreFiles
from backend.services.files.mapcore_filesystem import ProjectFilesystem
from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.goal_commands import GoalCommands
from backend.services.mapcore.query import HiResQuery
from backend.services.mapcore.store import HiResTransaction, MapCoreConflict

store, commands = store_fixture, commands_fixture
HUMAN = Actor("human", "user")
SPECIALIST = Actor("specialist", "robin", "chat1")


@pytest.fixture
def files(commands, tmp_path):
    root = tmp_path / "project"
    # The command fixture now materializes real inputs for new-plan validation.
    root.mkdir(exist_ok=True)
    with commands.store.engine.begin() as conn:
        conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == "p1")
            .values(source_path=str(root))
        )
    return MapCoreFiles(commands.store, "p1"), root


@pytest.fixture
def runtime(commands):
    return ExecutionCommands(commands.store, "p1")


def output(commands, runtime, files):
    service, root = files
    task = create(commands)
    run = confirm(runtime, task)
    claim(runtime, run)
    start(runtime, run)
    path = task["output_dir"] + "/plots/figure.txt"
    physical = root / path
    physical.parent.mkdir(parents=True)
    physical.write_text("verified output\n")
    finish(runtime, run, outputs=[path])
    receipt = service.publish_outputs(
        task["action_id"], run["execution_run_id"], paths=[path], request_id="publish"
    )
    return run, path, receipt["artifact_ids"][0]


def proposal(service, path, operation="move", **kw):
    return service.propose(
        actor=SPECIALIST,
        request_id=kw.pop("request_id", "move"),
        operation=operation,
        path=path,
        **kw,
    )


def approve(service, preview):
    return service.approve(
        preview["operation_id"],
        actor=HUMAN,
        expected_revision=preview["revision"],
        plan_hash=preview["plan_hash"],
    )


def artifact(commands, aid, revision=None):
    return commands.store.get_entity("p1", "artifact", aid, revision=revision)


def test_publish_verifies_bytes_not_scientific_success(commands, runtime, files):
    service, root = files
    run, path, aid = output(commands, runtime, files)
    record = artifact(commands, aid)
    assert record["payload"]["bytes"] == len(b"verified output\n")
    assert len(record["payload"]["sha256"]) == 64
    assert commands.current(run["action_id"])[1]["status"] == "reviewing"
    retry = service.publish_outputs(
        run["action_id"], run["execution_run_id"], paths=[path], request_id="publish"
    )
    assert retry["artifact_ids"] == [aid]
    assert artifact(commands, aid)["revision"] == 1
    with pytest.raises(ValueError, match="reported"):
        service.publish_outputs(
            run["action_id"], run["execution_run_id"], paths=["outputs/fake.txt"], request_id="bad"
        )
    (root / path).write_text("changed")
    with pytest.raises(MapCoreConflict, match="replace evidence"):
        service.publish_outputs(
            run["action_id"], run["execution_run_id"], paths=[path], request_id="new-publish"
        )


def test_move_preserves_producer_and_draft_resolves_old_plan_to_new_path(
    commands, runtime, files
):
    service, root = files
    run, path, aid = output(commands, runtime, files)
    consumer = create(commands, "consumer", inputs=[path])
    before = commands.store.get_entity("p1", "task", consumer["action_id"])
    preview = proposal(service, path, destination="outputs/organized/figure.txt")
    assert preview["status"] == "preview" and (root / path).exists()
    with pytest.raises(ValueError, match="not approved"):
        service.execute(preview["operation_id"])
    approve(service, preview)
    result = service.execute(preview["operation_id"])
    assert result["status"] == "completed"
    assert service.execute(preview["operation_id"]) == result
    assert not (root / path).exists()
    data = artifact(commands, aid)["payload"]
    assert data["path"] == "outputs/organized/figure.txt" and path in data["path_aliases"]
    assert data["producer_execution_run_id"] == run["execution_run_id"]
    assert data["availability"] == "available"
    assert artifact(commands, aid, revision=1)["payload"]["path"] == path
    assert commands.store.get_entity("p1", "task", consumer["action_id"]) == before
    execution_preview = runtime.preview(consumer["action_id"])
    assert execution_preview["snapshot"]["plan"]["inputs"] == [data["path"]]
    assert execution_preview["snapshot"]["input_refs"][0]["artifact_id"] == aid
    links = HiResQuery(commands.store).query(
        "p1", view="dependencies", entity_id=consumer["action_id"]
    )["items"]
    assert links and links[0]["baseline"] is False  # The consumer has not started.
    started = confirm(runtime, consumer, request="consumer-confirm")
    links = HiResQuery(commands.store).query("p1", view="dependencies", entity_id=consumer["action_id"])["items"]
    assert links[0]["baseline"] is True
    history = HiResQuery(commands.store).query("p1", view="file_changes")["items"]
    assert len(history) == 1 and history[0]["status"] == "completed"
    assert "manifest" not in history[0]
    assert not list((root / ".biolab").rglob("*.json"))


def test_trash_and_restore_keep_identity_and_empty_directories(commands, runtime, files):
    service, root = files
    _, path, aid = output(commands, runtime, files)
    folder = path.rsplit("/", 1)[0]
    (root / folder / "empty").mkdir()
    preview = proposal(service, folder, operation="trash")
    approve(service, preview)
    service.execute(preview["operation_id"])
    assert not (root / folder).exists()
    assert artifact(commands, aid)["payload"]["availability"] == "trashed"
    restore = proposal(
        service, "", operation="restore", request_id="restore", undo_of=preview["operation_id"]
    )
    approve(service, restore)
    service.execute(restore["operation_id"])
    assert (root / path).read_text() == "verified output\n"
    assert (root / folder / "empty").is_dir()
    assert artifact(commands, aid)["payload"]["availability"] == "available"
    assert service.receipt(preview["operation_id"])["reversed_by"] == restore["operation_id"]
    with pytest.raises(ValueError, match="unreversed"):
        proposal(
            service, "", operation="restore", request_id="again", undo_of=preview["operation_id"]
        )


@pytest.mark.parametrize("point", ["after_rename", "sql_artifact"])
def test_crash_recovery_commits_exactly_once_without_repeating_move(
    commands, runtime, files, monkeypatch, point
):
    service, root = files
    _, path, aid = output(commands, runtime, files)
    preview = proposal(service, path, destination="outputs/recovered.txt")
    approve(service, preview)

    class Crash(BaseException):
        pass

    original_commit, original_append = service._commit, HiResTransaction._append_change
    if point == "after_rename":

        def crash(*args):
            raise Crash()

        monkeypatch.setattr(service, "_commit", crash)
    else:

        def fail_sql(self, record):
            original_append(self, record)
            if record["event_type"] == "artifact.moved":
                raise Crash()

        monkeypatch.setattr(HiResTransaction, "_append_change", fail_sql)
    with pytest.raises(Crash):
        service.execute(preview["operation_id"])
    assert not (root / path).exists() and (root / "outputs/recovered.txt").exists()
    assert artifact(commands, aid)["payload"]["path"] == path
    assert service.receipt(preview["operation_id"])["status"] == "ready"
    monkeypatch.setattr(service, "_commit", original_commit)
    monkeypatch.setattr(HiResTransaction, "_append_change", original_append)
    result = service.execute(preview["operation_id"])
    assert result["status"] == "completed"
    assert artifact(commands, aid)["revision"] == 2
    assert service.execute(preview["operation_id"]) == result


def test_destination_created_after_approval_is_never_overwritten(commands, runtime, files):
    service, root = files
    _, path, _ = output(commands, runtime, files)
    preview = proposal(service, path, destination="outputs/conflict.txt")
    approve(service, preview)
    (root / "outputs/conflict.txt").write_text("newer file")
    with pytest.raises(MapCoreConflict, match="Both source"):
        service.execute(preview["operation_id"])
    assert (root / "outputs/conflict.txt").read_text() == "newer file"
    assert (root / path).exists()
    assert service.receipt(preview["operation_id"])["status"] == "recovery_required"
    with pytest.raises(MapCoreConflict, match="lease"):
        service.cancel_unapplied(preview["operation_id"], actor=HUMAN)


def test_source_edit_invalidates_preview_and_does_not_lose_files(commands, runtime, files):
    service, root = files
    _, path, _ = output(commands, runtime, files)
    preview = proposal(service, path, destination="outputs/new.txt")
    approve(service, preview)
    (root / path).write_text("newer data")
    with pytest.raises(MapCoreConflict, match="Source changed"):
        service.execute(preview["operation_id"])
    assert (root / path).read_text() == "newer data" and not (root / "outputs/new.txt").exists()


def test_runtime_pending_and_paused_both_hold_input_lease(commands, runtime, files):
    service, _ = files
    _, path, _ = output(commands, runtime, files)
    consumer = create(commands, "consumer", inputs=[path])
    approved = confirm(runtime, consumer, request="confirm2")
    with pytest.raises(MapCoreConflict, match="approved or active"):
        proposal(service, path, destination="outputs/new.txt")
    claim(runtime, approved, request="claim2")
    start(runtime, approved, request="start2")
    control(runtime, approved, "pause")
    action = commands.current(consumer["action_id"])[1]
    runtime.acknowledge_pause(
        consumer["action_id"],
        approved["execution_run_id"],
        owner="runner1",
        token="x" * 48,
        pause_token=action["pause_token"],
        request_id="paused",
    )
    with pytest.raises(MapCoreConflict, match="approved or active"):
        proposal(service, path, destination="outputs/new.txt")


def test_file_lease_blocks_confirmation_until_cancelled(commands, runtime, files):
    service, _ = files
    _, path, _ = output(commands, runtime, files)
    consumer = create(commands, "consumer", inputs=[path])
    preview = proposal(service, path, destination="outputs/new.txt")
    approve(service, preview)
    with pytest.raises(MapCoreConflict, match="file change holds"):
        confirm(runtime, consumer, request="confirm2")
    assert service.cancel_unapplied(preview["operation_id"], actor=HUMAN)["status"] == "cancelled"
    confirm(runtime, consumer, request="confirm3")


def test_concurrent_file_approval_vs_execution_confirmation_only_one_wins(commands, runtime, files):
    service, _ = files
    _, path, _ = output(commands, runtime, files)
    consumer = create(commands, "consumer", inputs=[path])
    preview = proposal(service, path, destination="outputs/new.txt")

    def try_command(which):
        try:
            return (
                approve(service, preview)
                if which == 0
                else confirm(runtime, consumer, request="confirm2")
            )
        except MapCoreConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(try_command, [0, 1]))
    assert sum(result is not None for result in results) == 1


@pytest.mark.parametrize(
    "path",
    [
        "../raw",
        "outputs/../raw",
        "/etc/passwd",
        "outputs/.hidden",
        "raw/input.csv",
        "outputs/task_card.json",
    ],
)
def test_protected_paths_never_produce_mutations(files, path):
    service, _ = files
    with pytest.raises((ValueError, OSError)):
        proposal(service, path, operation="trash")


def test_whole_task_roots_and_merge_stay_fenced(commands, runtime, files):
    service, _ = files
    run, path, _ = output(commands, runtime, files)
    root = commands.current(run["action_id"])[0]["root_dir"]
    with pytest.raises(ValueError, match="Whole task"):
        proposal(service, root, operation="trash")
    with pytest.raises(ValueError, match="Supported"):
        proposal(service, path, operation="merge", destination="outputs/elsewhere")


def test_no_model_approval_and_no_idempotency_reuse(commands, runtime, files):
    service, _ = files
    _, path, _ = output(commands, runtime, files)
    preview = proposal(service, path, destination="outputs/new.txt")
    assert proposal(service, path, destination="outputs/new.txt") == preview
    with pytest.raises(ValueError, match="human approval"):
        service.approve(
            preview["operation_id"],
            actor=SPECIALIST,
            expected_revision=preview["revision"],
            plan_hash=preview["plan_hash"],
        )
    with pytest.raises(MapCoreConflict, match="different arguments"):
        proposal(service, path, destination="outputs/other.txt")


def test_external_change_invalidates_evidence_and_next_tool_contract(commands, runtime, files):
    service, root = files
    _, path, aid = output(commands, runtime, files)
    consumer = create(commands, "consumer", inputs=[path])
    run = confirm(runtime, consumer, request="confirm2")
    claim(runtime, run, request="claim2")
    assert service.revalidate_artifacts([aid])[0]["available"] is True
    (root / path).unlink()
    assert service.revalidate_artifacts([aid])[0]["available"] is False
    assert artifact(commands, aid)["payload"]["availability"] == "unavailable"
    with pytest.raises(MapCoreConflict, match="evidence changed"):
        runtime.contract(run["action_id"], run["execution_run_id"], owner="runner1", token="x" * 48)


def test_symlinks_and_restore_modified_files_rejected(commands, runtime, files):
    service, root = files
    _, path, _ = output(commands, runtime, files)
    (root / "outputs/link").symlink_to(root.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="Symbolic"):
        proposal(service, path, destination="outputs/link/new.txt")
    preview = proposal(service, path, destination="outputs/new.txt")
    approve(service, preview)
    service.execute(preview["operation_id"])
    (root / "outputs/new.txt").write_text("modified since move")
    with pytest.raises(MapCoreConflict, match="Files changed"):
        proposal(
            service, "", operation="restore", request_id="undo", undo_of=preview["operation_id"]
        )


def test_atomic_rename_does_not_replace_destination(files):
    _, root = files
    (root / "outputs").mkdir()
    (root / "outputs/a").write_text("a")
    (root / "outputs/b").write_text("b")
    with pytest.raises(FileExistsError):
        ProjectFilesystem(root).move_no_replace("outputs/a", "outputs/b")
    assert (root / "outputs/a").read_text() == "a" and (root / "outputs/b").read_text() == "b"


def test_location_only_change_keeps_scientific_review_but_requires_fresh_human_claim(
    commands, runtime, files
):
    from test_mapcore_goals import completion, human_review
    from test_mapcore_goals import update as update_goals

    service, _ = files
    run, path, aid = output(commands, runtime, files)
    runtime.review(
        run["action_id"],
        run["execution_run_id"],
        actor=Actor("system", "observer-result-review"),
        goal_status="met",
        conclusion="Verified useful output",
        artifact_ids=[aid],
        request_id="review",
    )
    goals = GoalCommands(commands.store, "p1")
    update_goals(goals)
    completion(goals, artifact_ids=[aid])
    preview = proposal(service, path, destination="outputs/moved.txt")
    approve(service, preview)
    service.execute(preview["operation_id"])
    with pytest.raises(MapCoreConflict, match="evidence changed"):
        human_review(goals)
    human_review(goals, decision="reject", request="refresh")
    completion(goals, artifact_ids=[aid], request="new-claim")
    assert human_review(goals, request="new-accept")["status"] == "completed"
    assert commands.current(run["action_id"])[1]["result_digest"]["evidence"][0]["path"] == path


def test_move_does_not_certify_tampered_output(commands, runtime, files):
    service, root = files
    _, path, aid = output(commands, runtime, files)
    (root / path).write_text("changed outside the system")
    preview = proposal(service, path, destination="outputs/tampered.txt")
    approve(service, preview)
    service.execute(preview["operation_id"])
    assert artifact(commands, aid)["payload"]["availability"] == "unavailable"
    assert (root / "outputs/tampered.txt").read_text() == "changed outside the system"


def test_completed_move_during_hashing_invalidates_publication(
    commands, runtime, files, monkeypatch
):
    service, _ = files
    run, path, _ = output(commands, runtime, files)
    preview = proposal(service, path, destination="outputs/moved.txt")
    approve(service, preview)
    original = ProjectFilesystem.manifest
    moved = False

    def racing_hash(self, relative, **kw):
        nonlocal moved
        result = original(self, relative, **kw)
        if relative == path and not moved:
            moved = True
            service.execute(preview["operation_id"])
        return result

    monkeypatch.setattr(ProjectFilesystem, "manifest", racing_hash)
    with pytest.raises(MapCoreConflict, match="changed during verification"):
        service.publish_outputs(
            run["action_id"], run["execution_run_id"], paths=[path], request_id="racing-publish"
        )
