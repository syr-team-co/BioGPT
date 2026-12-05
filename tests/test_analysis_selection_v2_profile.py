"""New human opt-in does not reinterpret or upgrade any existing Run."""
from copy import deepcopy

import pytest

from test_analysis_selection_profile import (
    commands, store, runtime, flags, HUMAN, SPECIALIST, create_v2,
    confirm_profile, contract, prepare_resume, checks, options, policy,
)
from backend.services.mapcore.execution_commands import ExecutionStartError
from backend.services.mapcore.store import MapCoreConflict
from backend.services.runtime.execution_profile import (
    ANALYSIS_FIELD, ANALYSIS_V2_VERSION, LEAN_PROFILE, PROFILE_FIELD,
    is_analysis_v2_contract, profile_extension, validate_analysis_policy,
)


def v2_options():
    return options(analysis_selection_policy=policy(version=ANALYSIS_V2_VERSION))


def test_v2_is_explicit_and_hash_bound(commands, runtime, monkeypatch):
    aid = create_v2(commands)["action_id"]
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.preview(aid, **v2_options())
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    old = runtime.preview(aid, **options())
    new = runtime.preview(aid, **v2_options())
    assert old["approval_hash"] != new["approval_hash"]
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1,
                        approval_hash=new["approval_hash"], request_id="wrong-evidence-version", **options())
    with pytest.raises(ValueError, match="human"):
        runtime.confirm(aid, actor=SPECIALIST, expected_version=1,
                        approval_hash=new["approval_hash"], request_id="model-upgrade", **v2_options())
    run = confirm_profile(runtime, aid, **v2_options())
    assert is_analysis_v2_contract(contract(commands, run))


@pytest.mark.parametrize("version", ["analysis-selection-v1", ANALYSIS_V2_VERSION])
def test_resume_keeps_exact_version_after_flags_disabled(commands, runtime, monkeypatch, version):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    aid = create_v2(commands)["action_id"]
    chosen = options(analysis_selection_policy=policy(version=version))
    run = confirm_profile(runtime, aid, **chosen)
    before = deepcopy(contract(commands, run))
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "0")
    other = ANALYSIS_V2_VERSION if version.endswith("v1") else "analysis-selection-v1"
    with pytest.raises(ExecutionStartError, match="inherit.*analysis"):
        runtime.preview(aid, analysis_selection_policy=policy(version=other))
    assert runtime.preview(aid)["snapshot"][ANALYSIS_FIELD]["version"] == version
    continued = confirm_profile(runtime, aid, request="continue-v2")
    assert contract(commands, continued)[ANALYSIS_FIELD]["version"] == version
    assert contract(commands, run) == before


def test_v2_marker_never_changes_default_or_v1():
    assert profile_extension() == {}
    for value in (None, {}, {PROFILE_FIELD: LEAN_PROFILE},
                  {PROFILE_FIELD: LEAN_PROFILE, ANALYSIS_FIELD: policy()},
                  {ANALYSIS_FIELD: policy(version=ANALYSIS_V2_VERSION)}):
        assert not is_analysis_v2_contract(value)
    assert validate_analysis_policy(policy(version=ANALYSIS_V2_VERSION))["version"] == ANALYSIS_V2_VERSION


def test_v2_still_rechecks_admission_at_confirmation(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "1")
    aid = create_v2(commands)["action_id"]
    preview = runtime.preview(aid, **v2_options())
    monkeypatch.setenv("BIOGPT_LEAN_ANALYSIS_SELECTION", "0")
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=preview["approval_hash"],
                        request_id="v2-disabled-at-confirm", **v2_options())
    assert commands.current(aid)[1]["status"] == "awaiting_confirmation"
