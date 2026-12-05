"""Real isolated Run/publication checks with the production no-review policy."""
from pathlib import Path

import pytest

from test_mapcore_planning_adapters import live, store
from test_mapcore_acceptance import create_task, confirm, contract, fake_loop, run
from test_source_first_publication import setup_run, perform
from backend.services.runtime import mapcore_acceptance
from backend.services.runtime.file_delivery_policy import (
    POLICY_FIELD, FILES_ONLY, GATE, SCOPE, policy_extension, require_saved_file_check,
)
from backend.services.mapcore.store import MapCoreConflict


@pytest.fixture(autouse=True)
def no_reviewer(monkeypatch):
    # Even an old environment flag must not re-enable a reviewer for a new Run.
    monkeypatch.setenv("SYRBIO_ACCEPTANCE_GATE", "1")
    monkeypatch.setattr(mapcore_acceptance, "request_acceptance_turn",
                        lambda *a, **kw: pytest.fail("New Runs must not call a model reviewer"))


def test_standard_run_publishes_with_verified_files_only(live):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    assert frozen[POLICY_FIELD] == FILES_ONLY
    run(bound, aid, rid, loop=fake_loop(bound))
    row = bound.tasks().current(aid)[1]
    assert row["status"] == "completed"
    check = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]["acceptance_check"]
    assert check["gate_kind"] == GATE
    assert check["scientific_validation"] is False
    assert (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()


def test_source_first_open_question_publishes_without_semantic_review(live, monkeypatch):
    bound, aid, rid, frozen = setup_run(live, monkeypatch, "Summarize the observed patients using stable IDs.")
    assert frozen[POLICY_FIELD] == FILES_ONLY
    check, _ = perform(bound, aid, rid, frozen)
    assert check["status"] == "passed" and check["gate_kind"] == GATE
    assert check["scope"] == SCOPE and check["scientific_validation"] is False
    assert check["source_first_receipt"]["status"] == "unverified"
    assert "source_review" not in check and "source_review_audit" not in check
    assert bound.tasks().current(aid)[1]["status"] == "completed"


@pytest.mark.parametrize("change", ["file", "receipt"])
def test_source_first_still_rejects_changed_files_or_missing_receipt(live, monkeypatch, change):
    bound, aid, rid, frozen = setup_run(live, monkeypatch, "Summarize the observed patients using stable IDs.")
    check, _ = perform(bound, aid, rid, frozen, change=change)
    assert check["status"] in {"error", "failed"}
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()


def test_standard_still_rejects_tampered_finish_receipt(live):
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    run(bound, aid, rid, loop=fake_loop(bound, tamper=True))
    assert bound.tasks().current(aid)[1]["status"] == "needs_attention"


@pytest.mark.parametrize("raw, expected", [
    (b'{"question_id":"synthetic-1","answer":0.5}', "completed"),
    (b'{"question_id":"synthetic-1","answer":"wrong type"}', "needs_attention"),
])
def test_lean_declared_format_is_checked_without_a_reviewer(live, monkeypatch, raw, expected):
    from test_lean_delivery_acceptance import prepared, artifact_loop
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    assert frozen[POLICY_FIELD] == FILES_ONLY
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid, raw=raw))
    assert bound.tasks().current(aid)[1]["status"] == expected
    output = Path(bound.project_path) / frozen["result_output_dir"] / "deliverables/final_answer.json"
    assert output.exists() is (expected == "completed")
    if expected != "completed":
        check = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]["acceptance_check"]
        assert check["status"] == "failed" and "Invalid delivery property type" in check["detail"]


def test_publication_recovery_reuses_file_receipt_without_repeating_analysis(live, monkeypatch):
    from backend.services.files import task_unit_publication
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    publish = task_unit_publication.publish
    monkeypatch.setattr(task_unit_publication, "publish", lambda *a: (_ for _ in ()).throw(BlockingIOError()))
    run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == "reviewing"
    monkeypatch.setattr(task_unit_publication, "publish", publish)
    run(bound, aid, rid, loop=lambda **kw: pytest.fail("Do not repeat analysis"))
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_cancel_during_file_check_prevents_late_publication(live, monkeypatch):
    from backend.services.runtime import file_delivery_policy
    from test_mapcore_task_commands import HUMAN
    bound, aid = create_task(live)
    rid = confirm(bound, aid)
    frozen = contract(bound, aid, rid)
    original = file_delivery_policy.check_file_delivery

    def cancel_then_check(*args):
        action = bound.tasks().current(aid)[1]
        bound.executions().control(aid, rid, actor=HUMAN, command="cancel-run",
            expected_control_version=action["control_version"], request_id="cancel-during-file-check")
        return original(*args)

    monkeypatch.setattr(file_delivery_policy, "check_file_delivery", cancel_then_check)
    run(bound, aid, rid, loop=fake_loop(bound))
    assert bound.tasks().current(aid)[1]["status"] == "awaiting_confirmation"
    assert not (Path(bound.project_path) / frozen["result_output_dir"] / "report.md").exists()


def test_resume_preserves_frozen_policy_and_does_not_reclassify_old_runs():
    assert policy_extension() == {POLICY_FIELD: FILES_ONLY}
    assert policy_extension(is_resume=True, source_contract={}) == {}
    assert policy_extension(is_resume=True, source_contract={POLICY_FIELD: FILES_ONLY}) == {POLICY_FIELD: FILES_ONLY}
    with pytest.raises(MapCoreConflict):
        require_saved_file_check({}, {"status": "passed", "gate_kind": GATE, "scope": SCOPE, "scientific_validation": False})
