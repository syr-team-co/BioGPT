from pathlib import Path

from backend.services.files import task_bundle_service as bundles
from backend.services.files.task_update_service import project_updates


def task(project, identity, inputs=(), *, date="2026-09-01", status="completed", deleted=False, run_id=None, runs=None):
    run_id = run_id or f"exe_{identity}"
    output = f"outputs/{identity}/{run_id}"
    (project / output).mkdir(parents=True, exist_ok=True)
    refs = [{"producer_action_id": source, "producer_execution_run_id": run} for source, run in inputs]
    run = dict(execution_run_id=run_id, status=status, output_dir=output, completed_at=date,
               input_refs=refs, summary=f"Verified {identity}", title=identity)
    if identity == 'document':
        run['actual_output_refs'] = [{'path': output + '/article.docx'}]
    state = dict(action_id=identity, root_dir=f"outputs/{identity}", task_no=identity,
                 deleted=deleted, current_execution_run_id=run_id, latest_status=status, runs=[*(runs or []), run])
    bundles.write_json(project / ".biolab/task_bundles" / identity / "state.json", state)
    bundles.write_json(project / ".biolab/task_bundles" / identity / "runs" / f"{run_id}.json", run)
    return run


def test_hints_only_related_completed_unconsumed_results(tmp_path):
    task(tmp_path, "source")
    task(tmp_path, "document", [("source", "exe_source")], date="2026-09-02")
    task(tmp_path, "related", [("source", "exe_source")], date="2026-09-03")
    task(tmp_path, "unrelated", date="2026-09-04")
    task(tmp_path, "failed", [("source", "exe_source")], date="2026-09-04", status="failed")
    task(tmp_path, "deleted", [("source", "exe_source")], date="2026-09-04", deleted=True)
    task(tmp_path, "old", [("source", "exe_source")], date="2026-09-01")
    projected = project_updates(str(tmp_path))["document"]
    assert [r["action_id"] for r in projected["candidates"]] == ["related"]
    assert projected["completed_run"]["execution_run_id"] == "exe_document"
    assert project_updates(str(tmp_path))["old"]["candidate_count"] == 0, 'Analysis cards do not watch sibling analyses'


def test_upstream_version_and_revision_consumption_across_prior_runs(tmp_path):
    old_source = task(tmp_path, "source")
    old_doc = task(tmp_path, "document", [("source", "exe_source")], date="2026-09-02")
    task(tmp_path, "source", date="2026-09-03", run_id="exe_source2", runs=[old_source])
    assert project_updates(str(tmp_path))["document"]["candidate_count"] == 1
    revised = task(tmp_path, "document", [("document", "exe_document"), ("source", "exe_source2")],
                   date="2026-09-04", run_id="exe_document2", runs=[old_doc])
    view = project_updates(str(tmp_path))["document"]
    assert view["candidate_count"] == 0
    assert view["completed_run"]["execution_run_id"] == revised["execution_run_id"]


def test_failed_revision_does_not_replace_completed_delivery(tmp_path):
    old = task(tmp_path, "document")
    task(tmp_path, "document", run_id="exe_revision", status="failed", runs=[old])
    projected = project_updates(str(tmp_path))["document"]
    assert projected["current_execution_run_id"] == "exe_revision"
    assert projected["completed_run"]["execution_run_id"] == "exe_document"
    # Neither mutable exported receipts nor arbitrary files grant completion.
    bundles.write_json(tmp_path / "outputs/document/exe_revision/run.json", {"status": "completed"})
    (tmp_path / "outputs/arbitrary.csv").write_text("new data")
    assert project_updates(str(tmp_path)) == {"document": projected}


def test_no_writes_and_legacy_provenance_fallback(tmp_path):
    task(tmp_path, "source")
    task(tmp_path, "document", [("source", "exe_source")], date="2026-09-02")
    task(tmp_path, "related", [("source", "exe_source")], date="2026-09-03")
    path = tmp_path / ".biolab/task_bundles/document/state.json"
    legacy = bundles.read_json(path)
    legacy["runs"][0].pop("input_refs")
    bundles.write_json(path, legacy)
    before = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}
    assert project_updates(str(tmp_path))["document"]["candidate_count"] == 1
    after = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_missing_output_never_suggested_and_project_scope_isolated(tmp_path):
    source = task(tmp_path, "source")
    task(tmp_path, "document", [("source", "exe_source")], date="2026-09-02")
    result = task(tmp_path, "related", [("source", "exe_source")], date="2026-09-03")
    (tmp_path / result["output_dir"]).rmdir()
    assert project_updates(str(tmp_path))["document"]["candidate_count"] == 0
    empty = tmp_path / "other_project"
    empty.mkdir()
    assert project_updates(str(empty)) == {}


def test_legacy_artifact_identity_resolves_only_unambiguous_producer_run(tmp_path):
    task(tmp_path, 'source')
    task(tmp_path, 'document', date='2026-09-02')
    task(tmp_path, 'related', date='2026-09-03')
    source_path = tmp_path / '.biolab/task_bundles/source/state.json'
    source = bundles.read_json(source_path)
    source['runs'][0]['actual_output_refs'] = [{'artifact_id': 'art_shared', 'path': 'outputs/source/table.csv'}]
    bundles.write_json(source_path, source)
    for identity in ('document', 'related'):
        path = tmp_path / f'.biolab/task_bundles/{identity}/state.json'
        state = bundles.read_json(path)
        state['runs'][0]['input_refs'] = [{'producer_action_id': 'source', 'artifact_id': 'art_shared'}]
        bundles.write_json(path, state)
    assert project_updates(str(tmp_path))['document']['candidate_count'] == 1
    source['runs'].append({**source['runs'][0], 'execution_run_id': 'exe_ambiguous'})
    bundles.write_json(source_path, source)
    assert project_updates(str(tmp_path))['document']['candidate_count'] == 0


def test_legacy_current_run_identity_uses_trusted_latest_receipt(tmp_path):
    task(tmp_path, 'document')
    path = tmp_path / '.biolab/task_bundles/document/state.json'
    state = bundles.read_json(path)
    state['current_execution_run_id'] = None
    state['latest_execution_run_id'] = 'exe_document'
    bundles.write_json(path, state)
    assert project_updates(str(tmp_path))['document']['current_execution_run_id'] == 'exe_document'
