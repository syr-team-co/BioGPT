"""Opt-in format gate with real isolated MapCore files, never benchmark gold."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import HUMAN, SPECIALIST, plan
from test_mapcore_acceptance import contract, patch_turns, run

from backend.services.files.mapcore_filesystem import ProjectFilesystem
from backend.services.mapcore.binding import resolve
from backend.services.runtime.deterministic_delivery import check_delivery, validate_json_object
from backend.services.runtime.execution_profile import DELIVERY_FIELD, PROFILE_FIELD, LEAN_PROFILE


CHECKS = {"schema": "json-object-v1", "path": "deliverables/final_answer.json", "json_schema": {
    "type": "object", "properties": {
        "question_id": {"type": "string", "const": "synthetic-1"},
        "answer": {"type": "number"},
    }, "required": ["question_id", "answer"], "additionalProperties": False,
}}
VALID = b'{"question_id":"synthetic-1","answer":0.5}'


@pytest.fixture(autouse=True)
def lean_isolation(monkeypatch):
    from backend.services.runtime import file_delivery_policy
    monkeypatch.setattr(file_delivery_policy, "policy_extension", lambda **kw: {})
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")


@pytest.mark.parametrize("raw", [
    b'{"question_id":"synthetic-1","answer":null}',
    b'{"question_id":"synthetic-1","answer":true}',
    b'{"question_id":"synthetic-1","answer":"0.5"}',
    b'{"question_id":"synthetic-1","answer":NaN}',
    b'{"question_id":"synthetic-1","answer":Infinity}',
    b'{"question_id":"synthetic-1","answer":1e999}',
    b'{"question_id":"synthetic-1","answer":0.5,"answer":0.7}',
    b'{"question_id":"different","answer":0.5}',
    b'{"question_id":"synthetic-1"}',
    b'{"question_id":"synthetic-1","answer":0.5,"comment":"extra"}',
    b'[{"question_id":"synthetic-1","answer":0.5}]',
    b'{"question_id":"synthetic-1","answer":0.5} garbage',
    b'\xff', b'', b' ' * 65537,
])
def test_strict_json_schema_rejects_invalid_output(raw):
    with pytest.raises(ValueError):
        validate_json_object(raw, CHECKS["json_schema"])


def test_valid_numeric_and_choice_outputs_and_json_type_semantics():
    assert validate_json_object(VALID, CHECKS["json_schema"])["answer"] == 0.5
    choice = deepcopy(CHECKS["json_schema"])
    choice["properties"]["answer"] = {"type": "string", "enum": ["A", "B"]}
    assert validate_json_object(b'{"question_id":"synthetic-1","answer":"A"}', choice)["answer"] == "A"
    with pytest.raises(ValueError, match="allowed"):
        validate_json_object(b'{"question_id":"synthetic-1","answer":"C"}', choice)
    choice["properties"]["answer"] = {"type": "boolean", "enum": [1]}
    with pytest.raises(ValueError, match="allowed"):
        validate_json_object(b'{"question_id":"synthetic-1","answer":true}', choice)
    choice["properties"]["answer"] = {"type": "integer"}
    assert validate_json_object(b'{"question_id":"synthetic-1","answer":1.0}', choice)["answer"] == 1


def test_even_allowed_additional_values_must_be_finite_and_have_unique_keys():
    schema = {**CHECKS["json_schema"], "additionalProperties": True}
    for raw in [b'{"question_id":"synthetic-1","answer":0.5,"extra":{"a":1,"a":2}}',
                b'{"question_id":"synthetic-1","answer":0.5,"extra":[1e999]}']:
        with pytest.raises(ValueError):
            validate_json_object(raw, schema)


@pytest.mark.parametrize("key", ["answer", "\ud800"])
def test_duplicate_key_diagnostic_and_real_finish_feedback_are_utf8_safe(key):
    from backend.services.biolab.worker.task_completion_control import TaskCompletionControl
    from backend.services.biolab.worker.worker_agent_loop_service import _execute_tool
    from backend.services.mapcore.store import fingerprint, scrub_nul

    quoted = json.dumps(key, ensure_ascii=True)
    raw = ("{" + quoted + ":1," + quoted + ":2}").encode("utf-8")
    with pytest.raises(ValueError, match="Duplicate JSON property") as error:
        validate_json_object(raw, CHECKS["json_schema"])
    assert ascii(key) in str(error.value)
    str(error.value).encode("utf-8")

    control = TaskCompletionControl(lambda _paths: validate_json_object(raw, CHECKS["json_schema"]))
    code, feedback = _execute_tool(SimpleNamespace(task_completion=control), "finish_task", {
        "status": "completed", "summary": "Synthetic malformed JSON", "outputs": ["final_answer.json"],
    })
    assert code == 1 and json.loads(feedback)["accepted"] is False
    assert control.receipt is None and control.rejections == 1
    feedback.encode("utf-8")
    # The actual MapCore command hashing boundary must remain encodable after
    # its existing NUL scrubber, without opening a database or running a model.
    assert len(fingerprint(scrub_nul({"call_id": "synthetic", "result": feedback}))) == 64


def local_evidence(tmp_path):
    root = "outputs/T001/.work/p1/a1"
    path = root + "/" + CHECKS["path"]
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_bytes(VALID)
    frozen = {PROFILE_FIELD: LEAN_PROFILE, DELIVERY_FIELD: CHECKS, "output_dir": root,
              "contract_schema_version": 2, "source_request": "Save the requested JSON answer.",
              "acceptance_required": True,
              "execution_semantics": {"requirements": [], "assumptions": []},
              "plan": {"completion_criteria": []}}
    completion = {"verified": True, "verified_outputs": [{
        "path": path, "bytes": len(VALID), "sha256": hashlib.sha256(VALID).hexdigest(),
    }]}
    files = SimpleNamespace(_filesystem=lambda: ProjectFilesystem(tmp_path))
    return files, frozen, completion, target


def test_gate_is_explicit_and_never_claims_scientific_validation(tmp_path):
    files, frozen, completion, _ = local_evidence(tmp_path)
    result = check_delivery(files, frozen, completion)
    assert result["status"] == "passed"
    assert result["gate_kind"] == "deterministic-delivery-v1"
    assert result["scope"] == "delivery_format_only"
    assert result["scientific_validation"] is False
    assert check_delivery(files, {k: v for k, v in frozen.items() if k != PROFILE_FIELD}, completion) is None
    assert check_delivery(files, {k: v for k, v in frozen.items() if k != DELIVERY_FIELD}, completion) is None
    assert check_delivery(files, {**frozen, DELIVERY_FIELD: {"schema": "unknown"}}, completion) is None
    # Explicitly inherited Resume decisions have the same review requirement.
    for record in [{"execution_run_id": "current"}, {"execution_run_id": "prior-resume-run"}]:
        assert check_delivery(files, frozen, completion, resolutions=[record]) is None


@pytest.mark.parametrize("section,field", [("execution_semantics", "requirements"),
    ("execution_semantics", "assumptions"), ("plan", "completion_criteria")])
@pytest.mark.parametrize("value", [["Existing constraint"], None, {}, "", False, ()])
def test_nonempty_or_wrong_shape_semantic_contract_cannot_skip_review(tmp_path, section, field, value):
    files, frozen, completion, _ = local_evidence(tmp_path)
    frozen[section][field] = value
    assert check_delivery(files, frozen, completion) is None


@pytest.mark.parametrize("mutation", ["unverified", "other-run", "duplicate-receipt", "changed", "missing", "symlink", "hardlink", "directory"])
def test_gate_rejects_non_current_or_unsafe_file_evidence(tmp_path, mutation):
    files, frozen, completion, target = local_evidence(tmp_path)
    if mutation == "unverified":
        completion["verified"] = False
    elif mutation == "other-run":
        completion["verified_outputs"][0]["path"] = "outputs/another-run/final_answer.json"
    elif mutation == "duplicate-receipt":
        completion["verified_outputs"].append(dict(completion["verified_outputs"][0]))
    elif mutation == "changed":
        target.write_bytes(VALID.replace(b"0.5", b"0.6"))
    elif mutation == "missing":
        target.unlink()
    elif mutation in {"symlink", "hardlink"}:
        outside = tmp_path / "precious-input.json"
        outside.write_bytes(VALID)
        target.unlink()
        if mutation == "symlink":
            target.symlink_to(outside)
        else:
            target.hardlink_to(outside)
    else:
        target.unlink()
        target.mkdir()
    assert check_delivery(files, frozen, completion)["status"] == "failed"


def prepared(live, *, profile="lean-v1", checks=CHECKS, semantics=None):
    from test_execution_semantics import candidate

    root, tasks = live
    proposed = plan(inputs=[], expected_outputs=[
        "deliverables/analysis.py", "deliverables/report.md", "deliverables/final_answer.json",
    ])
    proposed.pop("instruction")
    if semantics or profile == "lean-v1":
        proposed["execution_semantics"] = semantics or candidate(requirements=[], assumptions=[])
    if profile == "lean-v1" and semantics is None:
        proposed["completion_criteria"] = []
    saved = tasks.create(plan=proposed, actor=SPECIALIST, worker_id=1, worker_type="analysis",
        request_id="lean-task", source_request="Please keep all samples and save the code, report and JSON answer.")
    bound = resolve(root)
    aid = saved["action_id"]
    options = {"execution_profile": profile}
    if profile == "lean-v1" and checks is not None:
        options["delivery_checks"] = checks
    preview = bound.executions().preview(aid, **options)
    saved_run = bound.executions().confirm(aid, actor=HUMAN, expected_version=1,
        approval_hash=preview["approval_hash"], request_id="lean-confirm", **options)
    rid = saved_run["execution_run_id"]
    return bound, aid, rid


def artifact_loop(bound, aid, rid, *, raw=VALID, missing_report=False, tamper=False):
    frozen = contract(bound, aid, rid)

    def loop(**kw):
        root = Path(bound.project_path) / frozen["output_dir"] / "deliverables"
        root.mkdir(parents=True, exist_ok=True)
        (root / "analysis.py").write_text("print(0.5)\n")
        if not missing_report:
            (root / "report.md").write_text("Synthetic example; answer 0.5.\n")
        (root / "final_answer.json").write_bytes(raw)
        completion = kw["completion_verifier"]([str(root)])
        completion.update(status="completed", summary="0.5", limitations=[])
        if tamper:
            (root / "final_answer.json").write_bytes(VALID.replace(b"0.5", b"0.6"))
        return {"success": True, "reply": "0.5", "task_completion": completion}

    return loop


def test_lean_real_run_checks_all_outputs_and_publishes_without_model_round(live, monkeypatch):
    bound, aid, rid = prepared(live)
    original = deepcopy(contract(bound, aid, rid))
    prompts = patch_turns(monkeypatch, [])
    input_path = Path(bound.project_path) / "raw/input.csv"
    input_bytes = input_path.read_bytes()
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid))
    assert prompts == []
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert saved["acceptance_check"]["gate_kind"] == "deterministic-delivery-v1"
    assert saved["acceptance_check"]["scientific_validation"] is False
    assert len(saved["acceptance_check"]["verified_outputs"]) == 3
    assert (Path(bound.project_path) / original["result_output_dir"] / CHECKS["path"]).read_bytes() == VALID
    assert input_path.read_bytes() == input_bytes
    assert contract(bound, aid, rid) == original


@pytest.mark.parametrize("profile,checks", [("standard", None), ("lean-v1", None)])
def test_standard_and_lean_without_explicit_check_keep_existing_model_gate(live, monkeypatch, profile, checks):
    bound, aid, rid = prepared(live, profile=profile, checks=checks)
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid))
    assert len(prompts) == 1
    assert bound.tasks().current(aid)[1]["status"] == "completed"


def test_existing_detailed_v2_plan_keeps_semantic_gate_even_with_lean_selection(live, monkeypatch):
    from test_execution_semantics import candidate

    bound, aid, rid = prepared(live, semantics=candidate())
    prompts = patch_turns(monkeypatch, [{"verdict": "pass"}])
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid))
    assert len(prompts) == 1
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert saved["acceptance_check"].get("gate_kind") != "deterministic-delivery-v1"


@pytest.mark.parametrize("fault", ["bad-json", "wrong-type", "missing-report", "tamper"])
def test_lean_failure_never_publishes_or_modifies_old_results(live, monkeypatch, fault):
    bound, aid, rid = prepared(live)
    frozen = contract(bound, aid, rid)
    destination = Path(bound.project_path) / frozen["result_output_dir"] / CHECKS["path"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"precious existing result")
    prompts = patch_turns(monkeypatch, [])
    loop = artifact_loop(bound, aid, rid,
        raw=b"not json" if fault == "bad-json" else VALID.replace(b"0.5", b"true") if fault == "wrong-type" else VALID,
        missing_report=fault == "missing-report", tamper=fault == "tamper")
    run(bound, aid, rid, loop=loop)
    assert prompts == []
    assert bound.tasks().current(aid)[1]["status"] != "completed"
    assert destination.read_bytes() == b"precious existing result"


def test_lean_assumption_resolution_still_uses_existing_semantic_review(live, monkeypatch):
    from test_assumption_resolution_integration import OBSERVATION, proposed
    from test_execution_semantics import candidate
    from backend.services.biolab.worker.task_completion_control import TaskCompletionControl

    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    monkeypatch.setenv("BIOGPT_ASSUMPTION_RESOLUTION", "1")
    bound, aid, rid = prepared(live, semantics=candidate())
    prompts = patch_turns(monkeypatch, [{"verdict": "pass", "assumption_resolutions_verified": True}])
    ordinary = artifact_loop(bound, aid, rid)

    def loop(**kw):
        receipt = ordinary(**kw)["task_completion"]
        call = {"call_id": "call1", "tool": "read_file", "args": {"path": "raw/dictionary.txt"}}
        kw["on_tool_event"]("started", call)
        kw["on_tool_event"]("completed", {**call, "exit_code": 0, "result": OBSERVATION})
        gateway = kw["gateway_context"]
        gate = TaskCompletionControl(kw["completion_verifier"], resolution_recorder=lambda rows, checked:
            gateway["_record_assumption_resolutions"](resolutions=rows, completion=checked, request_id="lean-resolution"))
        code, result = gate.finish({"status": "completed", "summary": "0.5", "limitations": [],
            "outputs": receipt["output_paths"], "assumption_resolutions": [proposed(bound.tasks(),
                {"action_id": aid, "execution_run_id": rid})]})
        assert code == 0 and result["accepted"]
        return {"success": True, "reply": "0.5", "task_completion": gate.receipt}

    run(bound, aid, rid, loop=loop)
    assert len(prompts) == 1
    assert "assumption_resolutions_verified" in prompts[0]
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    saved = bound.store.get_entity(bound.project_id, "execution_run", aid + ":" + rid)["payload"]
    assert saved["acceptance_check"]["assumption_resolutions_verified"] is True
    assert saved["acceptance_check"].get("gate_kind") != "deterministic-delivery-v1"


@pytest.mark.parametrize("command,expected", [("stop", "interrupted"), ("cancel-run", "awaiting_confirmation")])
def test_stop_or_cancel_wins_over_a_late_deterministic_verdict(live, monkeypatch, command, expected):
    from backend.services.runtime import deterministic_delivery

    bound, aid, rid = prepared(live)
    original = deterministic_delivery.check_delivery

    def cancel_after_check(*args, **kwargs):
        checked = original(*args, **kwargs)
        assert checked["status"] == "passed"
        action = bound.tasks().current(aid)[1]
        bound.executions().control(aid, rid, actor=HUMAN, command=command,
            expected_control_version=action["control_version"], request_id="cancel-lean-gate")
        return checked

    prompts = patch_turns(monkeypatch, [])
    monkeypatch.setattr(deterministic_delivery, "check_delivery", cancel_after_check)
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid))
    assert prompts == []
    assert bound.tasks().current(aid)[1]["status"] == expected
    assert not (Path(bound.project_path) / contract(bound, aid, rid)["result_output_dir"] / CHECKS["path"]).exists()


def test_publication_recovery_reuses_the_deterministic_receipt(live, monkeypatch):
    from backend.services.files import task_unit_publication
    from backend.services.runtime import deterministic_delivery

    bound, aid, rid = prepared(live)
    original_publish = task_unit_publication.publish
    checks = []
    original_check = deterministic_delivery.check_delivery

    def check_once(*args, **kwargs):
        checks.append(True)
        return original_check(*args, **kwargs)

    monkeypatch.setattr(deterministic_delivery, "check_delivery", check_once)
    monkeypatch.setattr(task_unit_publication, "publish", lambda *args: (_ for _ in ()).throw(BlockingIOError()))
    prompts = patch_turns(monkeypatch, [])
    run(bound, aid, rid, loop=artifact_loop(bound, aid, rid))
    assert bound.tasks().current(aid)[1]["status"] == "reviewing"
    monkeypatch.setattr(task_unit_publication, "publish", original_publish)
    run(bound, aid, rid, loop=lambda **kw: pytest.fail("Existing computation must not replay"))
    assert bound.tasks().current(aid)[1]["status"] == "completed"
    assert len(checks) == 1 and prompts == []
