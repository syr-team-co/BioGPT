from pathlib import Path

import pytest
from test_mapcore_store import store
from test_mapcore_planning_adapters import live
from test_mapcore_task_commands import plan, SPECIALIST, HUMAN
from test_mapcore_execution import confirm, claim, start, finish, REVIEWER

from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.files.mapcore_file_service import MapCoreFiles
from backend.services.files.task_unit_publication import publish
from backend.services.mapcore.store import MapCoreConflict


def new_unit(tasks):
    compact = plan(inputs=[])
    compact.pop("instruction")
    return tasks.create(plan=compact, actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="create")


def reviewed(live, receipt, *, content="verified result", extra=None, goal="met", defer_review=False):
    root, tasks = live
    runtime = ExecutionCommands(tasks.store, "p1")
    files = MapCoreFiles(tasks.store, "p1")
    receipt = confirm(runtime, receipt, request="confirm:" + str(tasks.current(receipt["action_id"])[1]["version"]))
    rid = receipt["execution_run_id"]
    claim(runtime, receipt, request="claim:" + rid)
    start(runtime, receipt, request="start:" + rid)
    contract = tasks.store.get_entity("p1", "execution_contract", receipt["action_id"] + ":" + rid)["payload"]
    directory = Path(root) / contract["output_dir"]
    directory.mkdir(parents=True)
    output = {"report.md": content, **(extra or {})}
    for name, text in output.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(text)
    paths = [contract["output_dir"] + "/" + name for name in output]
    finish(runtime, receipt, outputs=paths, request="finish:" + rid)
    artifacts = files.publish_outputs(receipt["action_id"], rid, paths=paths, request_id="register:" + rid)["artifact_ids"]
    result = None if defer_review else runtime.review(receipt["action_id"], rid, actor=REVIEWER, goal_status=goal,
                           conclusion="Actual result", artifact_ids=artifacts, request_id="review:" + rid)
    return files, runtime, receipt, result, artifacts


def test_file_awareness_does_not_delete_protected_staged_artifacts(live):
    from backend.services.files.mapcore_content import observe
    from backend.services.files.mapcore_reconcile import inspect_batch
    from backend.services.mapcore.binding import resolve
    root, tasks = live
    files, _, run, _, artifacts = reviewed(live, new_unit(tasks), defer_review=True)
    before = [tasks.store.get_entity('p1', 'artifact', key) for key in artifacts]
    observe(files, None)
    observe(files, [tasks.current(run['action_id'])[1]['task_root_dir']])
    observe(files, [before[0]['payload']['path']])
    assert inspect_batch(resolve(root))['unavailable'] == []
    assert [tasks.store.get_entity('p1', 'artifact', key) for key in artifacts] == before
    assert files.revalidate_artifacts(artifacts)[0]['available'] is True


@pytest.mark.parametrize('tampered', [False, True])
def test_review_recovery_revalidates_original_bytes_without_rerunning(live, tampered):
    from backend.services.runtime.mapcore_runner import _publish_review
    from backend.services.mapcore.binding import resolve
    root, tasks = live
    files, runtime, run, _, artifacts = reviewed(live, new_unit(tasks), defer_review=True)
    aid, rid = run['action_id'], run['execution_run_id']
    contract = tasks.store.get_entity('p1', 'execution_contract', aid + ':' + rid)['payload']
    paths = [tasks.store.get_entity('p1', 'artifact', key)['payload']['path'] for key in artifacts]
    files.publish_outputs(aid, rid, paths=paths, request_id='publish:' + rid)
    for key in artifacts:
        row = tasks.store.get_entity('p1', 'artifact', key)
        tasks.store.put_entity('p1', 'artifact', key,
            {**row['payload'], 'availability': 'unavailable', 'verification_issue': 'Old watcher misclassified .work'},
            expected_revision=row['revision'], actor=REVIEWER, event_type='artifact.unavailable',
            idempotency_key='old-watcher:' + key)
    if tampered:
        (Path(root) / paths[0]).write_text('external edit is not execution evidence')
    calls = []
    def reviewer(bound, aid, rid, contract, paths, ids, summary):
        calls.append('review')
        return runtime.review(aid, rid, actor=REVIEWER, goal_status='met', conclusion='Actual result',
                              artifact_ids=ids, request_id='recovered-review')
    # Reuse the original publication receipt, exactly as the durable runner does.
    transport = {'contract': contract, 'output_paths': paths, 'summary': 'Actual result'}
    result = _publish_review(resolve(root), None, None, aid, rid, transport, reviewer)
    if tampered:
        assert result['status'] == 'needs_attention'
        assert calls == []
        assert not (Path(root) / contract['result_output_dir'] / 'report.md').exists()
        assert 'verification did not complete' in tasks.current(aid)[1]['summary']
        assert tasks.store.get_entity('p1', 'artifact', artifacts[0])['payload']['availability'] == 'unavailable'
    else:
        assert result['status'] == 'completed'
        assert calls == ['review']
        assert (Path(root) / contract['result_output_dir'] / 'report.md').read_text() == 'verified result'
    assert (Path(root) / paths[0]).exists() == tampered


def test_unapproved_collision_finishes_with_attention_without_overwriting(live):
    from backend.services.runtime.mapcore_runner import _publish_review, candidates
    from backend.services.mapcore.binding import resolve
    root, tasks = live
    files, runtime, run, _, artifacts = reviewed(live, new_unit(tasks), defer_review=True)
    aid, rid = run['action_id'], run['execution_run_id']
    contract = tasks.store.get_entity('p1', 'execution_contract', aid + ':' + rid)['payload']
    paths = [tasks.store.get_entity('p1', 'artifact', key)['payload']['path'] for key in artifacts]
    destination = Path(root) / contract['result_output_dir'] / 'report.md'
    destination.write_text('Unapproved existing result')
    def reviewer(bound, aid, rid, contract, paths, ids, summary):
        return runtime.review(aid, rid, actor=REVIEWER, goal_status='met', conclusion='Actual result',
                              artifact_ids=ids, request_id='evidence-check')
    bound = resolve(root)
    result = _publish_review(bound, None, None, aid, rid,
                            {'contract': contract, 'output_paths': paths}, reviewer)
    assert result['status'] == 'needs_attention'
    assert 'publication is blocked' in tasks.current(aid)[1]['summary']
    assert tasks.current(aid)[1]['publication_status'] == 'blocked'
    assert destination.read_text() == 'Unapproved existing result'
    assert (Path(root) / paths[0]).read_text() == 'verified result'
    assert candidates(bound.store) == []


def complete(runtime, receipt, artifacts):
    return runtime.review(receipt["action_id"], receipt["execution_run_id"], actor=REVIEWER, goal_status="met",
                          conclusion="Published result", artifact_ids=artifacts, request_id="final:" + receipt["execution_run_id"])


def change(tasks, receipt, policy, outputs=None):
    action = tasks.current(receipt["action_id"])[1]
    draft = tasks.submit_proposal(action["action_id"], actor=SPECIALIST, expected_version=action["version"],
        proposal={"change_summary": "Revise results", "execution_strategy": "reuse",
                  "changes": {"set": {"specialist_plan": ["Generate requested new result"], "expected_outputs": outputs or ["report.md"]}},
                  "publication": policy}, request_id="change:" + str(action["version"]))
    tasks.adopt(action["action_id"], draft["planning_run_id"], actor=HUMAN, request_id="adopt:" + draft["planning_run_id"])


def test_staging_then_stable_unit_publication_and_addition(live):
    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    files, runtime, execution, result, artifacts = reviewed(live, receipt)
    assert result["status"] == "reviewing"
    assert not (Path(root) / unit / "report.md").exists()
    operation = publish(files, execution["action_id"], execution["execution_run_id"])
    assert operation["status"] == "completed"
    assert complete(runtime, execution, artifacts)["status"] == "completed"
    assert (Path(root) / unit / "report.md").read_text() == "verified result"
    assert tasks.current(receipt["action_id"])[1]["output_dir"] == unit
    assert publish(files, execution["action_id"], execution["execution_run_id"])["status"] == "completed"
    change(tasks, receipt, {"directory": "sensitivity"})
    assert tasks.current(receipt["action_id"])[0]["delivery_version"] == 2
    files, runtime, execution, _, artifacts = reviewed(live, receipt, content="new analysis")
    publish(files, execution["action_id"], execution["execution_run_id"])
    complete(runtime, execution, artifacts)
    assert (Path(root) / unit / "report.md").read_text() == "verified result"
    assert (Path(root) / unit / "sensitivity/report.md").read_text() == "new analysis"
    assert len(tasks.current(receipt["action_id"])[1]["output_files"]) == 2
    unit_view = tasks.unit_view(receipt["action_id"])
    assert len(unit_view["results"]["artifacts"]) == 2
    assert all(a["plan_version"] for a in unit_view["results"]["artifacts"])
    assert unit_view["results"]["summary"]["run_id"] == execution["execution_run_id"]
    assert all(change["file_changes"][0]["kind"] == "created" for change in unit_view["results"]["file_changes"])
    current = tasks.unit_view(receipt["action_id"], run_id=execution["execution_run_id"])
    assert len(current["results"]["artifacts"]) == 1
    assert len(current["results"]["file_changes"]) == 1
    assert current["results"]["summary"]["scope"] == "selected_run"
    from backend.services.files.output_bundle_service import build_output_bundle
    bundle = build_output_bundle(project_path=root, root_path=unit, action_id=receipt["action_id"], run_id=execution["execution_run_id"])
    assert [f["path"] for f in bundle["files"]] == [unit + "/sensitivity/report.md"]


def test_replacement_retirement_backup_and_crash_recovery(live, monkeypatch):
    root, tasks = live
    receipt = new_unit(tasks)
    files, runtime, first, _, old_ids = reviewed(live, receipt, extra={"obsolete.csv": "old"})
    publish(files, first["action_id"], first["execution_run_id"])
    complete(runtime, first, old_ids)
    change(tasks, receipt, {"remove": ["obsolete.csv"]})
    files, runtime, second, _, new_ids = reviewed(live, receipt, content="revised")
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    original = ProjectFilesystem.move_no_replace
    calls = []
    def interrupted(self, source, destination):
        calls.append(destination)
        if len(calls) == 2:
            raise OSError("simulated crash after backup")
        return original(self, source, destination)
    monkeypatch.setattr(ProjectFilesystem, "move_no_replace", interrupted)
    with pytest.raises(OSError, match="simulated"):
        publish(files, second["action_id"], second["execution_run_id"])
    monkeypatch.setattr(ProjectFilesystem, "move_no_replace", original)
    recovered = publish(files, second["action_id"], second["execution_run_id"])
    assert recovered["status"] == "completed"
    complete(runtime, second, new_ids)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    assert (Path(root) / unit / "report.md").read_text() == "revised"
    assert not (Path(root) / unit / "obsolete.csv").exists()
    changes = tasks.unit_view(receipt["action_id"])["results"]["file_changes"][0]["file_changes"]
    assert {c["kind"] for c in changes} == {"replaced", "removed"}
    for key in old_ids:
        old = tasks.store.get_entity("p1", "artifact", key)["payload"]
        assert old["archived"] and "/revisions/before_" in old["path"]
        assert (Path(root) / old["path"]).exists()
    from backend.routes.mapcore_live_adapter import task_api
    from backend.services.mapcore.binding import resolve
    old_view = task_api(resolve(root), "read_run", {"action_id": first["action_id"], "run_id": first["execution_run_id"]}, {})
    assert old_view["output_dir"] == ""  # no browsing the live folder as old history
    assert all("/revisions/before_" in p for p in old_view["output_files"])


def test_rerun_keeps_version_and_replaces_only_its_previous_deliverables(live):
    root, tasks = live
    receipt = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, receipt)
    publish(files, first["action_id"], first["execution_run_id"])
    complete(runtime, first, ids)
    state, action = tasks.current(first["action_id"])
    runtime.prepare_attempt(action["action_id"], actor=HUMAN, expected_version=action["version"], mode="rerun", request_id="rerun")
    preview = runtime.preview(action["action_id"])
    assert preview["snapshot"]["publication"]["replace"] == [state["root_dir"] + "/report.md"]
    assert preview["snapshot"]["delivery_version"] == 1
    files, runtime, second, _, ids = reviewed(live, receipt, content="second attempt")
    publish(files, second["action_id"], second["execution_run_id"])
    complete(runtime, second, ids)
    assert tasks.current(action["action_id"])[0]["delivery_version"] == 1
    assert (Path(root) / state["root_dir"] / "report.md").read_text() == "second attempt"


def test_replacement_target_changed_after_preview_requires_new_approval(live):
    root, tasks = live
    receipt = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, receipt)
    publish(files, first["action_id"], first["execution_run_id"])
    complete(runtime, first, ids)
    change(tasks, receipt, {"replace": ["report.md"]})
    preview = runtime.preview(first["action_id"])
    unit = tasks.current(first["action_id"])[0]["root_dir"]
    (Path(root) / unit / "report.md").write_text("external user edit")
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(first["action_id"], actor=HUMAN, expected_version=preview["snapshot"]["action_version"],
                        approval_hash=preview["approval_hash"], request_id="old-approval")


def test_downstream_provenance_keeps_old_evidence_on_replacement(live):
    from test_mapcore_task_commands import create
    from sqlalchemy import select
    from backend.services.mapcore import schema as db
    root, tasks = live
    receipt = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, receipt)
    publish(files, first["action_id"], first["execution_run_id"])
    complete(runtime, first, ids)
    output = tasks.current(receipt["action_id"])[1]["output_files"][0]
    consumer = create(tasks, request="downstream", inputs=[output])
    change(tasks, receipt, {"replace": ["report.md"]})
    files, runtime, second, _, new_ids = reviewed(live, receipt, content="new result")
    publish(files, second["action_id"], second["execution_run_id"])
    complete(runtime, second, new_ids)
    with tasks.store.read_snapshot() as conn:
        rows = conn.execute(select(db.entities.c.payload).where(db.entities.c.project_id == "p1",
            db.entities.c.entity_type == "dependency", db.entities.c.payload["consumer_id"].as_string() == consumer["action_id"])).scalars().all()
    assert rows and all("/revisions/before_" in r["input_ref"]["path"] for r in rows)
    assert all(r["producer_id"] == first["action_id"] for r in rows)


def test_failed_review_never_changes_current_results(live):
    root, tasks = live
    receipt = new_unit(tasks)
    files, runtime, execution, result, ids = reviewed(live, receipt, goal="not_met")
    assert result["status"] == "needs_attention"
    with pytest.raises(MapCoreConflict):
        publish(files, execution["action_id"], execution["execution_run_id"])
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    assert not (Path(root) / unit / "report.md").exists()


def test_unexpected_output_collision_changes_nothing(live):
    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    files, runtime, execution, _, ids = reviewed(live, receipt, extra={"extra.csv": "new"})
    existing = Path(root) / unit / "extra.csv"
    existing.write_text("unrelated user file")
    with pytest.raises(MapCoreConflict, match="changed since Run approval"):
        publish(files, execution["action_id"], execution["execution_run_id"])
    assert existing.read_text() == "unrelated user file"
    assert not (Path(root) / unit / "report.md").exists()


def test_figure_index_only_offers_recorded_replacement_and_never_writes(live):
    from backend.services.files.figure_index import figure_index

    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    target = unit + "/plots/panel.pdf"
    for version in (1, 2):
        files, runtime, run, _, ids = reviewed(live, receipt, extra={
            "plots/panel.pdf": f"plot {version}", "scripts/render.R": "ggsave('panel.pdf')"})
        publish(files, run["action_id"], run["execution_run_id"])
        complete(runtime, run, ids)
        head = tasks.store.project("p1")["head_seq"]
        data = figure_index(root, target)
        assert data["publication"]["run_id"] == run["execution_run_id"]
        assert data["scripts"][0]["association"] == "same_run"
        assert tasks.store.project("p1")["head_seq"] == head
        if version == 1:
            assert not data["publication"]["previous"]
            change(tasks, receipt, {})
        else:
            old = Path(root) / data["publication"]["previous"]
            assert old.read_text() == "plot 1" and (Path(root) / target).read_text() == "plot 2"
            old.unlink()
            assert not figure_index(root, target)["publication"]["previous"]


def test_update_replaces_actual_outputs_without_declaring_replace(live):
    root, tasks = live
    receipt = new_unit(tasks)
    files, runtime, first, _, ids = reviewed(live, receipt, extra={"plots/plot.pdf": "old plot", "keep.csv": "keep"})
    publish(files, first["action_id"], first["execution_run_id"])
    complete(runtime, first, ids)
    change(tasks, receipt, {})
    unit = tasks.current(first["action_id"])[0]["root_dir"]
    preview = runtime.preview(first["action_id"])
    assert preview["snapshot"]["publication"]["mode"] == "task_scope"
    assert preview["snapshot"]["publication"]["replace"] == []
    files, runtime, second, _, ids = reviewed(live, receipt, content="new report", extra={"plots/plot.pdf": "new plot"})
    op = publish(files, second["action_id"], second["execution_run_id"])
    complete(runtime, second, ids)
    assert (Path(root) / unit / "report.md").read_text() == "new report"
    assert (Path(root) / unit / "keep.csv").read_text() == "keep"
    journal = tasks.store.get_entity("p1", "file_operation", op["operation_id"])["payload"]
    assert {c["kind"] for c in journal["file_changes"]} == {"replaced"}
    assert (Path(root) / op["backup"] / "plots/plot.pdf").read_text() == "old plot"


@pytest.mark.parametrize("change_kind", ["edit", "delete", "create"])
def test_scope_detects_target_changes_after_start_before_touching_any_file(live, change_kind):
    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    path = Path(root) / unit / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if change_kind != "create":
        path.write_text("original")
    files, _, run, _, _ = reviewed(live, receipt, extra={"extra.csv": "extra"})
    if change_kind == "delete":
        path.unlink()
    else:
        path.write_text("external")
    with pytest.raises(MapCoreConflict, match="changed since Run approval"):
        publish(files, run["action_id"], run["execution_run_id"])
    assert not (path.parent / "extra.csv").exists()
    assert path.exists() == (change_kind != "delete")
    if path.exists():
        assert path.read_text() == "external"


def test_scope_inventory_skips_history_and_does_not_hash_untouched_large_files(live, monkeypatch):
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    for relative in ["objects/large.rds", ".work/p1/a1/old.txt", "revisions/before_x/report.md", "runs/001/x", "task_card.json"]:
        path = Path(root) / unit / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test")
    monkeypatch.setattr(ProjectFilesystem, "manifest", lambda *a, **kw: pytest.fail("Preview must not hash all output bytes"))
    policy = ExecutionCommands(tasks.store, "p1").preview(receipt["action_id"])["snapshot"]["publication"]
    assert set(policy["baseline"]) == {unit + "/objects/large.rds"}


def test_scope_protects_foreign_artifacts_and_control_paths(live):
    from backend.services.files.task_publication_scope import check_target, protected_paths
    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    tasks.store.put_entity("p1", "artifact", "foreign-output",
        {"path": unit + "/foreign.csv", "producer_action_id": "another-task", "availability": "available"},
        expected_revision=0, actor=REVIEWER, event_type="artifact.registered", idempotency_key="foreign")
    with tasks.store.read_snapshot() as conn:
        protected = protected_paths(tasks.store, conn, "p1", receipt["action_id"], unit)
    for name in ["foreign.csv", "../other/report.md", ".work/run.json", "revisions/v1/report.md", "task_card.json"]:
        with pytest.raises((MapCoreConflict, ValueError)):
            check_target({"unit_root": unit, "destination": unit}, unit + "/" + name, protected)


def legacy_blocked(live, monkeypatch):
    """Simulate a compact Plan whose contract was frozen before scoped publication."""
    from backend.services.files import task_unit_publication as module
    from backend.services.runtime.mapcore_runner import _publish_review
    from backend.services.mapcore.binding import resolve
    original = module.preview_publication
    def legacy(*args, **kwargs):
        policy = original(*args, **kwargs)
        policy.pop("mode")
        policy.pop("baseline")
        return policy
    monkeypatch.setattr(module, "preview_publication", legacy)
    root, tasks = live
    receipt = new_unit(tasks)
    unit = tasks.current(receipt["action_id"])[0]["root_dir"]
    path = Path(root) / unit / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old report")
    files, runtime, run, _, ids = reviewed(live, receipt, content="revised report", defer_review=True)
    aid, rid = run["action_id"], run["execution_run_id"]
    contract = tasks.store.get_entity("p1", "execution_contract", aid + ":" + rid)
    paths = [tasks.store.get_entity("p1", "artifact", key)["payload"]["path"] for key in ids]
    def reviewer(bound, aid, rid, contract, paths, ids, summary):
        return runtime.review(aid, rid, actor=REVIEWER, goal_status="met", conclusion="Verified new colors",
                              artifact_ids=ids, request_id="legacy-verified")
    result = _publish_review(resolve(root), None, None, aid, rid,
        {"contract": contract["payload"], "output_paths": paths}, reviewer)
    assert result["status"] == "needs_attention"
    return files, run, contract


def test_legacy_recovery_publishes_without_reexecuting_or_rewriting_contract(live, monkeypatch):
    from backend.services.runtime.mapcore_runner import _publish_task_unit, candidates
    from backend.services.mapcore.binding import resolve
    root, tasks = live
    files, run, contract = legacy_blocked(live, monkeypatch)
    aid, rid = run["action_id"], run["execution_run_id"]
    proposed = files.preview_publication_recovery(aid, rid)
    result = files.recover_publication(aid, rid, actor=HUMAN, approval_hash=proposed["approval_hash"])
    assert result["status"] == "reviewing"
    assert any(c["run_id"] == rid for c in candidates(tasks.store))
    assert _publish_task_unit(resolve(root), aid, rid, contract["payload"])["status"] == "completed"
    assert tasks.store.get_entity("p1", "execution_contract", aid + ":" + rid) == contract
    assert tasks.current(aid)[1]["execution_run_id"] == rid
    assert (Path(root) / contract["payload"]["result_output_dir"] / "report.md").read_text() == "revised report"
    assert files.recover_publication(aid, rid, actor=HUMAN, approval_hash=proposed["approval_hash"])["status"] == "completed"


@pytest.mark.parametrize("tamper", ["target", "output"])
def test_recovery_refuses_stale_preview_or_tampered_evidence(live, monkeypatch, tamper):
    root, tasks = live
    files, run, contract = legacy_blocked(live, monkeypatch)
    aid, rid = run["action_id"], run["execution_run_id"]
    proposed = files.preview_publication_recovery(aid, rid)
    directory = contract["payload"]["result_output_dir" if tamper == "target" else "output_dir"]
    (Path(root) / directory / "report.md").write_text("external change")
    with pytest.raises(MapCoreConflict, match="changed"):
        files.recover_publication(aid, rid, actor=HUMAN, approval_hash=proposed["approval_hash"])
    assert tasks.current(aid)[1]["status"] == "needs_attention"


def test_recovery_requires_human_and_cannot_complete_unverified_run(live):
    root, tasks = live
    files, _, run, _, _ = reviewed(live, new_unit(tasks), goal="not_met")
    with pytest.raises(ValueError, match="human"):
        files.recover_publication(run["action_id"], run["execution_run_id"], actor=SPECIALIST, approval_hash="x")
    with pytest.raises(MapCoreConflict, match="verified"):
        files.preview_publication_recovery(run["action_id"], run["execution_run_id"])


def test_publication_recovery_http_is_read_only_until_valid_human_request(live, monkeypatch):
    from test_mapcore_http_lifecycle import client
    root, tasks = live
    files, run, contract = legacy_blocked(live, monkeypatch)
    api = client(live, monkeypatch)
    base = '/api/worker/task-bundles/' + run['action_id'] + '/runs/' + run['execution_run_id'] + '/publication-recovery'
    head = tasks.store.project('p1')['head_seq']
    response = api.get(base, query_string={'project_path': root})
    assert response.status_code == 200, response.json
    assert tasks.store.project('p1')['head_seq'] == head
    body = {'project_path': root, 'approval_hash': response.json['data']['approval_hash']}
    assert api.post(base, json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
    assert api.post(base, json={'project_path': root}, headers={'Origin': 'http://localhost'}).status_code == 409
    result = api.post(base, json=body, headers={'Origin': 'http://localhost'})
    assert result.status_code == 200, result.json
    assert result.json['data']['status'] == 'reviewing'
    assert tasks.store.get_entity('p1', 'execution_contract', run['action_id'] + ':' + run['execution_run_id']) == contract
