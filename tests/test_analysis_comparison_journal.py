"""Comparison facts survive evidence omission, control transitions and Resume."""
from copy import deepcopy
import hashlib

import pytest
from test_analysis_selection_v3_profile import commands, store, runtime, flags, create_v2, confirm_profile, contract, v3_options
from test_mapcore_execution import claim, start, checkpoint, finish, control, OWNER, TOKEN
from test_mapcore_task_commands import HUMAN
from backend.services.mapcore.store import MapCoreConflict
from backend.services.mapcore.analysis_comparison_journal import record, records, check_retained, validate_observation
from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError


@pytest.fixture
def active(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_V3", "1")
    run = confirm_profile(runtime, create_v2(commands)["action_id"], **v3_options("full"))
    claim(runtime, run)
    start(runtime, run)
    frozen = contract(commands, run)
    output = [{"path": frozen["output_dir"] + "/" + path, "bytes": 40,
               "sha256": hashlib.sha256(path.encode()).hexdigest(), "file_id": path}
              for path in ("result.csv", "comparison.csv")]
    completion = {"verified": True, "action_id": run["action_id"],
                  "execution_run_id": run["execution_run_id"], "verified_outputs": output}
    fact = {"schema": "analysis-comparison-observation-v1", "scientific_validation": False,
        "scope": "verified_comparison_arithmetic_not_scientific_resolution",
        "answer_changed": True, "alternative_count": 2, "alternative_ids": ["primary", "alternative"],
        "comparison": {"path": "comparison.csv", "id_column": "id", "value_column": "value", "unit_column": "unit",
                       "answer_column": "answer", "primary_id": "primary"},
        "result": {"path": "result.csv", "id_column": "id", "row_id": "primary", "value_column": "value", "unit_column": "unit"},
        "declared_resolution": None,
        "verified_files": [{k: row[k] for k in ("path", "bytes", "sha256")} for row in output]}
    return run, frozen, completion, fact


def save(runtime, active, **extra):
    run, _, completion, fact = active
    return record(runtime, run["action_id"], run["execution_run_id"], owner=OWNER, token=TOKEN,
                  observation=fact, completion=completion, **extra)


def test_observation_is_idempotent_and_never_modifies_contract(runtime, commands, active):
    run, frozen, _, _ = active
    first = save(runtime, active)
    assert save(runtime, active) == first
    history = records(runtime, run["action_id"], run["execution_run_id"])
    assert len(history) == 1
    assert contract(commands, run) == frozen
    assert commands.current(run["action_id"])[1]["status"] == "running"


def test_known_conflict_cannot_be_erased_by_optional_field(runtime, active):
    run, _, _, fact = active
    save(runtime, active)
    history = records(runtime, run["action_id"], run["execution_run_id"])
    with pytest.raises(AnalysisEvidenceError, match="known_comparison_omitted"):
        check_retained(history, [])
    assert check_retained(history, [fact])["observed_records"] == 1
    missing = deepcopy(fact)
    missing["alternative_ids"] = ["primary"]
    with pytest.raises(AnalysisEvidenceError):
        check_retained(history, [missing])


def test_revised_comparison_keeps_original_fact(runtime, active):
    run, _, completion, fact = active
    save(runtime, active)
    revised = deepcopy(fact)
    revised["answer_changed"] = False
    revised["verified_files"][1]["sha256"] = "a" * 64
    completion = deepcopy(completion)
    completion["verified_outputs"][1]["sha256"] = "a" * 64
    record(runtime, run["action_id"], run["execution_run_id"], owner=OWNER, token=TOKEN,
           observation=revised, completion=completion)
    history = records(runtime, run["action_id"], run["execution_run_id"])
    assert len(history) == 2 and {r["fact"]["answer_changed"] for r in history} == {True, False}
    check_retained(history, [revised])


@pytest.mark.parametrize("command", ["pause", "cancel-run"])
def test_control_race_rejects_even_duplicate_observation(runtime, active, command):
    run = active[0]
    save(runtime, active)
    control(runtime, run, command)
    with pytest.raises(MapCoreConflict):
        save(runtime, active)
    assert len(records(runtime, run["action_id"], run["execution_run_id"])) == 1


def test_claim_cannot_write_another_run(runtime, active):
    run, _, completion, fact = active
    with pytest.raises(MapCoreConflict):
        record(runtime, run["action_id"], run["execution_run_id"], owner=OWNER, token="z" * 48,
               observation=fact, completion=completion)
    assert records(runtime, run["action_id"], run["execution_run_id"]) == []


@pytest.mark.parametrize("change", ["hash", "path", "run", "duplicates", "too_many"])
def test_provenance_and_budgets(active, change):
    _, frozen, completion, fact = deepcopy(active)
    if change == "hash": fact["verified_files"][0]["sha256"] = "b" * 64
    if change == "path": fact["comparison"]["path"] = "../other.csv"
    if change == "run": completion["execution_run_id"] = "another"
    if change == "duplicates": fact["alternative_ids"] = ["primary", "primary"]
    if change == "too_many": fact["declared_resolution"] = "x" * 17000
    with pytest.raises(ValueError):
        validate_observation(fact, completion, frozen)


def test_same_contract_resume_inherits_without_mutating_old_run(runtime, commands, active, monkeypatch):
    run, frozen, _, fact = active
    save(runtime, active)
    before = records(runtime, run["action_id"], run["execution_run_id"])
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    runtime.prepare_attempt(run["action_id"], actor=HUMAN, expected_version=1, mode="resume", request_id="next")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_V3", "0")
    continued = confirm_profile(runtime, run["action_id"], request="resume")
    inherited = records(runtime, continued["action_id"], continued["execution_run_id"])
    assert inherited == before
    with pytest.raises(AnalysisEvidenceError):
        check_retained(inherited, [])
    assert check_retained(inherited, [fact])["scientific_validation"] is False
    assert contract(commands, run) == frozen


def test_literal_unicode_escape_is_not_a_nul(active):
    _, frozen, completion, fact = deepcopy(active)
    fact["declared_resolution"] = {"reason": r"A literal \u0000 sequence"}
    validate_observation(fact, completion, frozen)
    fact["declared_resolution"]["reason"] = "A real \x00 byte"
    with pytest.raises(ValueError, match="NUL"):
        validate_observation(fact, completion, frozen)
