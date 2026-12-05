from copy import deepcopy

import pytest
from test_mapcore_task_commands import plan

from backend.services.session.plan_submission_service import TOOL_SPEC, validate_submission
from backend.services.session.task_unit_protocol import assemble, assemble_scope, publication_policy


def test_compact_plan_defaults_and_legacy_compatibility():
    value = plan()
    for field in ("instruction", "risk_level", "code_provenance", "planned_skills"):
        value.pop(field)
    result = validate_submission({"plan": value})
    assert result["instruction"] == "\n".join(value["specialist_plan"])
    assert result["code_provenance"]["mode"] == "self_written"
    assert "instruction" not in TOOL_SPEC["function"]["parameters"]["properties"]["plan"]["properties"]
    assert validate_submission({"plan": plan()})["instruction"] == plan()["instruction"]


def test_compact_tools_accept_expected_deliverables_and_allow_missing_legacy_values():
    schema = TOOL_SPEC["function"]["parameters"]["properties"]["plan"]
    assert "expected_outputs" in schema["properties"]
    assert "completion_criteria" not in schema["properties"]
    compact = {"title": "Summarize data", "specialist_plan": ["Read inputs and write the summary"],
               "inputs": [], "expected_outputs": ["tables/summary.csv", "plots/", "report.md"]}
    assert assemble_scope({"plan": compact})["plan"]["expected_outputs"] == compact["expected_outputs"]
    del compact["expected_outputs"]
    assert assemble_scope({"plan": compact})["plan"]["expected_outputs"] == []


def test_delta_inherits_and_assembles_one_complete_snapshot():
    previous = plan()
    original = deepcopy(previous)
    proposal = {"change_summary": "Add sensitivity analysis", "execution_strategy": "reuse",
                "changes": {"set": {"specialist_plan": ["Read existing scores and test thresholds"],
                                     "expected_outputs": ["summary.csv"]},
                            "add": {"inputs": ["outputs/T022/tables/scores.csv"]}},
                "publication": {"directory": "threshold_sensitivity"}}
    result = assemble(proposal, previous)
    assert previous == original
    assert result["plan"]["inputs"] == [*original["inputs"], "outputs/T022/tables/scores.csv"]
    assert result["plan"]["completion_criteria"] == original["completion_criteria"]
    assert result["plan"]["instruction"] == "Read existing scores and test thresholds"
    assert result["publication"]["directory"] == "threshold_sensitivity"


@pytest.mark.parametrize("path", ["../report.md", "/tmp/report.md", "runs/003/report.md", "revisions/v2", "outputs/T022", ".work/x", "plots/*.pdf", "task_card.json"])
def test_publication_paths_cannot_escape_unit_or_authority(path):
    with pytest.raises(ValueError):
        publication_policy({"directory": path})


def test_delta_rejects_conflicting_ops_and_missing_inputs():
    for changes in ({"set": {"inputs": []}, "add": {"inputs": ["x"]}},
                    {"remove": {"inputs": ["unknown"]}}, {"set": {"status": "completed"}},
                    {"set": {"inputs": ["runs/002/object.rds"]}}):
        with pytest.raises(ValueError):
            assemble({"change_summary": "Change", "execution_strategy": "reuse", "changes": changes}, plan())
