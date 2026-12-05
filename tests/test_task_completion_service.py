from pathlib import Path

import pytest

from test_mapcore_store import store
from test_mapcore_planning_adapters import live
from test_task_unit_publication import new_unit
from test_mapcore_execution import confirm, claim, start
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.files.mapcore_file_service import MapCoreFiles


def running(live, expected_outputs=None):
    root, tasks = live
    runtime = ExecutionCommands(tasks.store, "p1")
    if expected_outputs is None:
        unit = new_unit(tasks)
    else:
        from test_mapcore_task_commands import plan, SPECIALIST
        compact = plan(inputs=[], expected_outputs=expected_outputs)
        compact.pop("instruction")
        unit = tasks.create(plan=compact, actor=SPECIALIST, worker_id=1,
                            worker_type="analysis", request_id="create")
    receipt = confirm(runtime, unit)
    claim(runtime, receipt)
    start(runtime, receipt)
    aid, rid = receipt["action_id"], receipt["execution_run_id"]
    contract = tasks.store.get_entity("p1", "execution_contract", aid + ":" + rid)["payload"]
    work = Path(root) / contract["output_dir"]
    work.mkdir(parents=True)
    return MapCoreFiles(tasks.store, "p1"), aid, rid, work, contract


def test_verified_completion_is_read_only_and_bound_to_current_run(live):
    files, aid, rid, work, contract = running(live)
    (work / "report.md").write_text("Actual task results")
    before = files.store.project("p1")["head_seq"]
    receipt = files.verify_run_completion(aid, rid, paths=["report.md"])
    assert receipt["verified"] and receipt["execution_run_id"] == rid
    assert receipt["output_paths"] == [contract["output_dir"] + "/report.md"]
    assert len(receipt["verified_outputs"][0]["sha256"]) == 64
    assert files.store.project("p1")["head_seq"] == before
    assert files.tasks.current(aid)[1]["status"] == "running"


def test_generated_figure_can_finish_without_view_image(live, monkeypatch):
    from PIL import Image
    from backend.services.files import image_view_service

    files, aid, rid, work, contract = running(live, ["figures/result.png"])
    (work / "figures").mkdir()
    Image.new("RGB", (80, 60), "white").save(work / "figures/result.png")
    monkeypatch.setattr(image_view_service, "view_project_image",
        lambda *a, **kw: pytest.fail("Generating a figure does not require visual inspection"))
    before = files.store.project("p1")["head_seq"]
    receipt = files.verify_run_completion(aid, rid, paths=["figures/result.png"])
    assert receipt["verified"]
    assert receipt["output_paths"] == [contract["output_dir"] + "/figures/result.png"]
    assert receipt["verified_outputs"][0]["bytes"] > 0
    assert len(receipt["verified_outputs"][0]["sha256"]) == 64
    assert files.store.project("p1")["head_seq"] == before


@pytest.mark.parametrize("path", [
    None, "missing.pdf", "empty.pdf", "plots", "../report.md", ".hidden", "task_card.json",
    "outputs/another_task/report.md", "/workspace/project_data/inputs/raw.csv",
])
def test_missing_empty_other_run_and_control_files_do_not_finish_task(live, path):
    files, aid, rid, work, _ = running(live)
    (work / "empty.pdf").touch()
    (work / "plots").mkdir()
    (work / ".hidden").write_text("Not a deliverable")
    (work / "task_card.json").write_text("Not an execution artifact")
    with pytest.raises((ValueError, OSError)):
        files.verify_run_completion(aid, rid, paths=[] if path is None else [path])
    assert files.tasks.current(aid)[1]["status"] == "running"


def test_input_or_prior_task_artifact_cannot_be_reported_as_current_output(live):
    files, aid, rid, work, contract = running(live)
    (work / "report.md").write_text("Current results")
    root = files._filesystem().root
    other = root / "outputs/other/report.md"
    other.parent.mkdir()
    other.write_text("Old results")
    with pytest.raises(ValueError, match="another task/run"):
        files.verify_run_completion(aid, rid, paths=[str(other)])
    with pytest.raises(ValueError):
        files.verify_run_completion(aid, rid, paths=["/workspace/project_data/" + contract["output_dir"] + "/../report.md"])


def test_expected_output_cannot_be_omitted_from_completion(live):
    files, aid, rid, work, _ = running(live)
    (work / "script.py").write_text("print('Not the required report')")
    with pytest.raises(ValueError, match="Confirmed deliverables"):
        files.verify_run_completion(aid, rid, paths=["script.py"])


def test_symbolic_link_is_not_current_run_evidence(live, tmp_path):
    files, aid, rid, work, _ = running(live)
    source = tmp_path / "external.md"
    source.write_text("Other evidence")
    (work / "report.md").symlink_to(source)
    with pytest.raises(ValueError, match="Symbolic"):
        files.verify_run_completion(aid, rid, paths=["report.md"])


@pytest.mark.parametrize("submission", ["files", "folders", "mixed", "absolute", "project_relative"])
def test_expected_folders_accept_files_or_collections_without_folder_artifacts(live, submission):
    files, aid, rid, work, contract = running(live, ["report.md", "tables", "figures/", "logs"])
    names = ["report.md", "tables/result.csv", "figures/plot.png", "logs/sessionInfo.txt"]
    for name in names:
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).write_text("Actual results")
    paths = names if submission == "files" else ["report.md", "tables", "figures", "logs"]
    if submission == "mixed":
        paths += names + ["./tables/", "tables/result.csv", "tables/"]
    if submission == "absolute":
        paths = ["/workspace/project_data/" + contract["output_dir"] + "/" + p for p in paths]
    if submission == "project_relative":
        paths = [contract["output_dir"] + "/" + p for p in paths]
    before = files.store.project("p1")["head_seq"]
    receipt = files.verify_run_completion(aid, rid, paths=paths)
    assert set(receipt["output_paths"]) == {contract["output_dir"] + "/" + name for name in names}
    assert len(receipt["verified_outputs"]) == len(names)
    assert all(row["bytes"] and len(row["sha256"]) == 64 for row in receipt["verified_outputs"])
    assert files.store.project("p1")["head_seq"] == before


def test_nested_overlapping_folders_are_hashed_once_and_cover_expected_files(live, monkeypatch):
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    files, aid, rid, work, contract = running(live, ["tables/result.csv", "tables/nested"])
    (work / "tables/nested").mkdir(parents=True)
    (work / "tables/result.csv").write_text("Result")
    (work / "tables/nested/second.csv").write_text("Nested result")
    original, scans = ProjectFilesystem.manifest, []
    def scanned(self, path, **kwargs):
        scans.append(path)
        return original(self, path, **kwargs)
    monkeypatch.setattr(ProjectFilesystem, "manifest", scanned)
    receipt = files.verify_run_completion(aid, rid, paths=["tables/nested", "tables/result.csv",
        "tables", "./tables/nested/second.csv", str(work / "tables")])
    assert scans == [contract["output_dir"] + "/tables"]
    assert len(receipt["output_paths"]) == 2


def test_empty_incidental_files_do_not_count_as_folder_deliverables(live):
    files, aid, rid, work, contract = running(live, ["tables"])
    (work / "tables/empty_subfolder").mkdir(parents=True)
    (work / "tables/result.csv").write_text("Result")
    (work / "tables/empty.csv").touch()
    receipt = files.verify_run_completion(aid, rid, paths=["tables"])
    assert receipt["output_paths"] == [contract["output_dir"] + "/tables/result.csv"]
    with pytest.raises(ValueError, match="empty"):
        files.verify_run_completion(aid, rid, paths=["tables", "tables/empty.csv"])
    with pytest.raises(ValueError, match="empty"):
        files.verify_run_completion(aid, rid, paths=["tables", "tables/empty_subfolder"])


def test_claimed_missing_child_is_not_silently_deduplicated_under_folder(live):
    files, aid, rid, work, _ = running(live, ["tables"])
    (work / "tables").mkdir()
    (work / "tables/result.csv").write_text("Result")
    with pytest.raises(ValueError, match="Claimed output is missing"):
        files.verify_run_completion(aid, rid, paths=["tables", "tables/missing.csv"])


def test_similar_folder_name_does_not_cover_required_folder(live):
    files, aid, rid, work, _ = running(live, ["tables"])
    (work / "tables").mkdir()
    (work / "tables_backup").mkdir()
    (work / "tables_backup/result.csv").write_text("Unrelated result")
    with pytest.raises(ValueError, match="Confirmed deliverables"):
        files.verify_run_completion(aid, rid, paths=["tables_backup/result.csv"])


@pytest.mark.parametrize("unsafe", [".hidden", "task_card.json", "symlink", "hardlink", "fifo"])
def test_submitted_folder_preserves_control_and_link_protection(live, tmp_path, unsafe):
    import os
    files, aid, rid, work, _ = running(live, ["tables"])
    (work / "tables").mkdir()
    (work / "tables/result.csv").write_text("Result")
    if unsafe in {".hidden", "task_card.json"}:
        (work / "tables" / unsafe).write_text("Not an ordinary artifact")
    elif unsafe == "symlink":
        (tmp_path / "outside.csv").write_text("Other evidence")
        (work / "tables/link.csv").symlink_to(tmp_path / "outside.csv")
    elif unsafe == "hardlink":
        os.link(work / "tables/result.csv", work / "tables/link.csv")
    else:
        os.mkfifo(work / "tables/pipe")
    with pytest.raises(ValueError):
        files.verify_run_completion(aid, rid, paths=["tables"])


@pytest.mark.parametrize("value", ["../tables", "tables/../tables", "/tmp/tables", "/workspace/project_data/inputs/raw.csv",
    "outputs/other/tables", "outputs/other_run/tables", ".work", "tables/*"])
def test_folder_support_does_not_relax_output_scope(live, value):
    files, aid, rid, work, _ = running(live, ["tables"])
    (work / "tables").mkdir()
    (work / "tables/result.csv").write_text("Result")
    # Even a same-named copied file cannot reanchor a raw-input absolute path.
    (work / "inputs").mkdir()
    (work / "inputs/raw.csv").write_text("Copy")
    with pytest.raises(ValueError):
        files.verify_run_completion(aid, rid, paths=["tables", value])


@pytest.mark.parametrize("mutation", ["file", "directory", "nested_directory"])
def test_collection_completion_detects_changes_during_another_manifest(live, monkeypatch, mutation):
    import os
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    from backend.services.mapcore.store import MapCoreConflict
    files, aid, rid, work, _ = running(live, ["report.md", "tables"])
    (work / "report.md").write_text("Original report")
    (work / "tables").mkdir()
    (work / "tables/result.csv").write_text("Result")
    (work / "tables/nested").mkdir()
    (work / "tables/nested/result.csv").write_text("Nested result")
    original = ProjectFilesystem.manifest
    def changed(self, path, **kwargs):
        rows = original(self, path, **kwargs)
        if path.endswith("/tables"):
            if mutation == "file":
                (work / "report.md").write_text("Newer report")
            elif mutation == "nested_directory":
                nested = work / "tables/nested"
                previous = nested.stat()
                (nested / "later.csv").write_text("New file after nested scan")
                os.utime(nested, ns=(previous.st_atime_ns, previous.st_mtime_ns))
            else:
                (work / "tables/later.csv").write_text("New file")
        return rows
    monkeypatch.setattr(ProjectFilesystem, "manifest", changed)
    with pytest.raises(MapCoreConflict, match="changed"):
        files.verify_run_completion(aid, rid, paths=["tables", "report.md"])


def test_expanded_folder_enforces_publication_file_limit(live):
    files, aid, rid, work, _ = running(live, ["tables"])
    (work / "tables").mkdir()
    for number in range(1001):
        (work / "tables" / (str(number) + ".csv")).write_text("Result")
    with pytest.raises(ValueError, match="1000 deliverable files"):
        files.verify_run_completion(aid, rid, paths=["tables"])


def test_folder_completion_publishes_individual_artifacts_only(live):
    from test_mapcore_execution import finish, REVIEWER
    from test_task_unit_publication import complete
    from backend.services.files.task_unit_publication import publish
    files, aid, rid, work, contract = running(live, ["tables", "report.md"])
    (work / "tables").mkdir()
    (work / "tables/result.csv").write_text("Result")
    (work / "report.md").write_text("Actual findings")
    receipt = files.verify_run_completion(aid, rid, paths=["report.md", "tables"])
    runtime = ExecutionCommands(files.store, "p1")
    finish(runtime, {"action_id": aid, "execution_run_id": rid}, outputs=receipt["output_paths"])
    artifacts = files.publish_outputs(aid, rid, paths=receipt["output_paths"], request_id="register")
    assert len(artifacts["artifact_ids"]) == 2
    runtime.review(aid, rid, actor=REVIEWER, goal_status="met", conclusion="Actual findings",
                   artifact_ids=artifacts["artifact_ids"], request_id="review")
    publish(files, aid, rid)
    complete(runtime, {"action_id": aid, "execution_run_id": rid}, artifacts["artifact_ids"])
    result = Path(live[0]) / contract["result_output_dir"]
    assert (result / "tables/result.csv").read_text() == "Result"
    assert files.tasks.current(aid)[1]["status"] == "completed"


@pytest.mark.parametrize("transport", ["json", "native"])
@pytest.mark.parametrize("submission", ["folders", "files", "mixed"])
def test_task_agent_accepts_folder_contract_without_completion_repairs(live, monkeypatch, transport, submission):
    import json
    from types import SimpleNamespace
    from backend.services.biolab.worker import worker_agent_loop_service as agent_loop
    from backend.services.biolab.worker.task_completion_control import TaskCompletionControl

    files, aid, rid, work, contract = running(live, ["report.md", "tables"])
    (work / "tables").mkdir()
    (work / "tables/result.csv").write_text("Actual result")
    (work / "report.md").write_text("Actual findings")
    outputs = {"folders": ["report.md", "tables"],
               "files": ["report.md", "tables/result.csv"],
               "mixed": ["report.md", "tables", "tables/result.csv"]}[submission]
    control = TaskCompletionControl(lambda paths: files.verify_run_completion(aid, rid, paths=paths))
    requests = []
    def complete(messages, *, use_tools):
        requests.append(messages)
        args = {"status": "completed", "summary": "Verified actual findings", "outputs": outputs}
        if transport == "json":
            return json.dumps({"tool": "finish_task", "args": args}), None
        return "", [SimpleNamespace(id="finish1", function=SimpleNamespace(
            name="finish_task", arguments=json.dumps(args)))]
    monkeypatch.setattr(agent_loop, "_build_messages", lambda *a, **kw: [])
    monkeypatch.setattr(agent_loop.WorkerRuntime, "refresh_after_mutation", lambda *a, **kw: None)
    reply, trace, stopped, _ = agent_loop._run_loop(completer=complete, transport=transport,
        worker_id=1, worker=None, user_message="Produce and check results", roster_entry_id=rid,
        mode="project-execution", project_path=str(files._filesystem().root),
        ctx=SimpleNamespace(task_completion=control), max_steps=2,
        on_progress=lambda _: None, on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert not stopped and reply == "Verified actual findings"
    assert len(requests) == len(trace) == 1
    assert trace[0]["status"] == "completed" and control.rejections == 0
    assert set(control.receipt["output_paths"]) == {
        contract["output_dir"] + "/report.md", contract["output_dir"] + "/tables/result.csv"}


def test_folder_claim_cannot_replace_a_missing_specific_required_file(live):
    files, aid, rid, work, _ = running(live, ["tables/required.csv"])
    (work / "tables").mkdir()
    (work / "tables/unrelated.csv").write_text("Different result")
    with pytest.raises(ValueError, match="Confirmed deliverables"):
        files.verify_run_completion(aid, rid, paths=["tables"])


def test_empty_required_folder_cannot_be_satisfied_by_unrelated_report(live):
    files, aid, rid, work, _ = running(live, ["tables"])
    (work / "tables").mkdir()
    (work / "report.md").write_text("No actual tables yet")
    with pytest.raises(ValueError, match="Confirmed deliverables"):
        files.verify_run_completion(aid, rid, paths=["report.md"])
