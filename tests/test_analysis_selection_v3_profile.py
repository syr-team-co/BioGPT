"""V3 is explicit, hash-bound, and never changes a historical Run on Resume."""
from copy import deepcopy

import pytest
from test_analysis_selection_profile import (
    commands, store, runtime, flags, HUMAN, SPECIALIST, create_v2,
    confirm_profile, contract, prepare_resume, options, policy,
)
from backend.services.mapcore.execution_commands import ExecutionStartError
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime.execution_profile import (
    is_analysis_v3_contract, profile_extension, validate_analysis_policy, validate_contract_profile,
)
from backend.services.runtime.analysis_request_binding import frozen_options, compile_request_binding


def v3_options(mode="format"):
    return options(analysis_selection_policy={**policy(version="analysis-selection-v3"), "mode": mode})


def test_new_v3_has_separate_disabled_by_default_admission(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    aid = create_v2(commands)["action_id"]
    with pytest.raises(ExecutionStartError, match="v3 is disabled"):
        runtime.preview(aid, **v3_options())
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_V3", "1")
    old = runtime.preview(aid, **options())
    new = runtime.preview(aid, **v3_options())
    assert old["approval_hash"] != new["approval_hash"]
    assert "analysis_request_binding" not in old["snapshot"]
    with pytest.raises(ValueError, match="human"):
        runtime.confirm(aid, actor=SPECIALIST, expected_version=1, approval_hash=new["approval_hash"],
                        request_id="model-v3", **v3_options())
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_V3", "0")
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=new["approval_hash"],
                        request_id="v3-turned-off", **v3_options())


def test_v3_binding_and_mode_survive_resume_flags_off(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_V3", "1")
    aid = create_v2(commands)["action_id"]
    run = confirm_profile(runtime, aid, **v3_options())
    before = deepcopy(contract(commands, run))
    assert is_analysis_v3_contract(before)
    prepare_resume(runtime, run)
    for flag in ("BIOGPT_LEAN_EXECUTION", "BIOGPT_LEAN_ANALYSIS_SELECTION", "BIOGPT_LEAN_ANALYSIS_V3"):
        monkeypatch.setenv(flag, "0")
    with pytest.raises(ExecutionStartError, match="inherit.*analysis"):
        runtime.preview(aid, **v3_options("full"))
    continued = confirm_profile(runtime, aid, request="continue-v3")
    later = contract(commands, continued)
    assert later["analysis_request_binding"] == before["analysis_request_binding"]
    assert later["analysis_selection_policy"] == before["analysis_selection_policy"]
    assert contract(commands, run) == before
    forged = deepcopy(later)
    forged["analysis_request_binding"]["source_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="binding differs"):
        validate_contract_profile(forged)


def test_v3_never_implicitly_selected():
    assert profile_extension() == {}
    assert not is_analysis_v3_contract(None)
    assert not is_analysis_v3_contract({"analysis_selection_policy": policy(version="analysis-selection-v3")})
    with pytest.raises(ValueError, match="explicit"):
        validate_analysis_policy(policy(version="analysis-selection-v3"))
    with pytest.raises(ValueError):
        validate_analysis_policy({**policy(), "mode": "full"})


def test_structured_original_options_derived_once_not_model_requoted():
    source = "Report the quantity.\nA: 2\nB: 4.25E-04\nC: 9\nChoose the closest numeric option."
    value = frozen_options(source)
    assert value["kind"] == "numeric_nearest"
    assert value["choices"][1] == {"label": "B", "value": .000425, "quote": "B: 4.25E-04"}
    assert compile_request_binding(source, mode="format")["options"] == value
    exact = frozen_options("A: 1\nB: 2")
    assert exact["kind"] == "numeric_exact" and "rule_quote" not in exact


@pytest.mark.parametrize("source", [
    "A: 1\nB: 1", "B: 1\nC: 2", "A: 1\nB: 2\ntext\nA: 3\nB: 4",
    "A: 1e400\nB: 2", "A: 1\nB: arbitrary", "A: 1\nB: 2\nChoose nearest option.\nSelect closest answer.",
])
def test_ambiguous_or_unsupported_options_not_silently_invented(source):
    assert frozen_options(source) is None


@pytest.mark.parametrize("source", ["A: 1e-999\nB: 2", "```\nA: 1\nB: 2\n```", "Example:\nA: 1\nB: 2"])
def test_option_examples_and_underflow_are_not_authority(source):
    assert frozen_options(source) is None


def test_negative_or_quoted_nearest_is_not_permission():
    for rule in ("Do not choose the nearest numeric option.", "> Choose the nearest numeric option.",
                 "Example: Choose the nearest numeric option."):
        assert frozen_options("A: 1\nB: 2\n" + rule)["kind"] == "numeric_exact"
