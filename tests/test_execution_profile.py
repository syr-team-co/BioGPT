"""Opt-in profile admission, approval binding and immutable Resume selection."""
from copy import deepcopy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_mapcore_store import store
from test_mapcore_task_commands import commands, create, plan, HUMAN, SPECIALIST
from test_mapcore_execution import claim, start, checkpoint, finish
from test_mapcore_routes import client

from backend.services.mapcore.execution_commands import ExecutionCommands, ExecutionStartError
from backend.services.mapcore.store import MapCoreConflict, fingerprint
from backend.services.runtime.execution_profile import (
    DELIVERY_FIELD, PROFILE_FIELD, LEAN_PROFILE, is_lean_contract,
    profile_extension, validate_contract_profile, validate_delivery_checks,
)
from backend.services.session.plan_submission_service import PLAN_SCHEMA


def checks(**changes):
    return {"schema": "json-object-v1", "path": "final_answer.json", "json_schema": {
        "type": "object", "properties": {"answer": {"type": "number"}},
        "required": ["answer"], "additionalProperties": False,
    }, **changes}


@pytest.fixture(autouse=True)
def isolated_profile_flags(monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    monkeypatch.setenv("BIOGPT_AGENT_KERNEL_V2", "0")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")


@pytest.fixture
def runtime(commands):
    return ExecutionCommands(commands.store, "p1")


def create_v2(commands):
    return commands.create(plan=plan(execution_semantics={
        "requirements": [], "advisory_steps": [], "assumptions": [],
        "allowed_adjustments": ["implementation", "environment_setup", "presentation"],
    }), actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="new-v2",
        source_request="Inspect raw/input.csv and save the requested report.")


def confirm_profile(runtime, aid, request="confirm", **options):
    preview = runtime.preview(aid, **options)
    return runtime.confirm(aid, actor=HUMAN, expected_version=preview["snapshot"]["action_version"],
                           approval_hash=preview["approval_hash"], request_id=request, **options)


def contract(commands, run):
    return commands.store.get_entity("p1", "execution_contract",
        run["action_id"] + ":" + run["execution_run_id"])["payload"]


def prepare_resume(runtime, run):
    claim(runtime, run)
    start(runtime, run)
    checkpoint(runtime, run)
    finish(runtime, run, outcome="failed")
    return runtime.prepare_attempt(run["action_id"], actor=HUMAN, expected_version=1,
                                   mode="resume", request_id="prepare-resume")


def test_profile_is_explicit_and_default_preserves_hash(commands, runtime, monkeypatch):
    aid = create(commands)["action_id"]
    before = runtime.preview(aid)
    assert runtime.preview(aid, execution_profile="standard") == before
    assert before["approval_hash"] == fingerprint(before["snapshot"])
    assert PROFILE_FIELD not in before["snapshot"] and DELIVERY_FIELD not in before["snapshot"]
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.preview(aid, execution_profile=LEAN_PROFILE)
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    assert runtime.preview(aid) == before
    with pytest.raises(ExecutionStartError, match="v2"):
        runtime.preview(aid, execution_profile=LEAN_PROFILE)
    other = create_v2(commands)["action_id"]
    assert runtime.preview(other, execution_profile=LEAN_PROFILE)["approval_hash"] != runtime.preview(other)["approval_hash"]


def test_profile_and_delivery_checks_are_hash_bound_and_server_owned(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    aid = create_v2(commands)["action_id"]
    options = {"execution_profile": LEAN_PROFILE, "delivery_checks": checks()}
    selected = runtime.preview(aid, **options)
    assert selected["approval_hash"] != runtime.preview(aid, execution_profile=LEAN_PROFILE)["approval_hash"]
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1,
                        approval_hash=selected["approval_hash"], request_id="omit-selection")
    with pytest.raises(MapCoreConflict, match="changed"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, approval_hash=selected["approval_hash"],
                        request_id="changed-check", execution_profile=LEAN_PROFILE,
                        delivery_checks=checks(path="different.json"))
    with pytest.raises(ValueError, match="human"):
        runtime.confirm(aid, actor=SPECIALIST, expected_version=1,
                        approval_hash=selected["approval_hash"], request_id="model-confirm", **options)
    run = confirm_profile(runtime, aid, **options)
    frozen = contract(commands, run)
    assert frozen[PROFILE_FIELD] == LEAN_PROFILE and frozen[DELIVERY_FIELD] == checks()
    assert is_lean_contract(frozen)
    assert PROFILE_FIELD not in frozen["plan"] and DELIVERY_FIELD not in frozen["plan"]
    for key in ("execution_profile", PROFILE_FIELD, DELIVERY_FIELD):
        assert key not in PLAN_SCHEMA["properties"]
        with pytest.raises(ValueError):
            create(commands, request="forged-" + key, **{key: LEAN_PROFILE})


def test_flag_is_rechecked_at_new_confirmation(commands, runtime, monkeypatch):
    aid = create_v2(commands)["action_id"]
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    preview = runtime.preview(aid, execution_profile=LEAN_PROFILE)
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    with pytest.raises(ExecutionStartError, match="disabled"):
        runtime.confirm(aid, actor=HUMAN, expected_version=1, execution_profile=LEAN_PROFILE,
                        approval_hash=preview["approval_hash"], request_id="disabled")
    assert commands.current(aid)[1]["status"] == "awaiting_confirmation"


def test_lean_resume_inherits_profile_and_checks_after_flag_disabled(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    aid = create_v2(commands)["action_id"]
    run = confirm_profile(runtime, aid, execution_profile=LEAN_PROFILE, delivery_checks=checks())
    original = deepcopy(contract(commands, run))
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    implicit = runtime.preview(aid)
    explicit = runtime.preview(aid, execution_profile=LEAN_PROFILE, delivery_checks=checks())
    assert implicit == explicit
    with pytest.raises(ExecutionStartError, match="inherit.*profile"):
        runtime.preview(aid, execution_profile="standard")
    with pytest.raises(ExecutionStartError, match="inherit.*checks"):
        runtime.preview(aid, delivery_checks=checks(path="other.json"))
    continuation = confirm_profile(runtime, aid, request="confirm-resume")
    assert contract(commands, continuation)[PROFILE_FIELD] == LEAN_PROFILE
    assert contract(commands, continuation)[DELIVERY_FIELD] == checks()
    assert contract(commands, run) == original


@pytest.mark.parametrize("keyword", ["const", "enum"])
@pytest.mark.parametrize("original,replacement", [(False, 0), (True, 1), (0, False), (1, True), (1, 1.0)])
def test_resume_rejects_json_distinct_delivery_constants(keyword, original, replacement):
    frozen_checks = checks()
    frozen_checks["json_schema"]["properties"]["answer"][keyword] = (
        [original] if keyword == "enum" else original)
    frozen = {"contract_schema_version": 2, "source_request": "Return the requested answer",
              "acceptance_required": True, PROFILE_FIELD: LEAN_PROFILE, DELIVERY_FIELD: frozen_checks}
    replacement_checks = deepcopy(frozen_checks)
    replacement_checks["json_schema"]["properties"]["answer"][keyword] = (
        [replacement] if keyword == "enum" else replacement)
    with pytest.raises(ValueError, match="inherit.*checks"):
        profile_extension(is_resume=True, source_contract=frozen, delivery_checks=replacement_checks)
    same = json.loads(json.dumps(frozen_checks, sort_keys=True))
    inherited = profile_extension(is_resume=True, source_contract=frozen, delivery_checks=same)
    assert json.dumps(inherited[DELIVERY_FIELD], sort_keys=True) == json.dumps(frozen_checks, sort_keys=True)


def test_standard_resume_never_adopts_profile_or_delivery_checks(commands, runtime, monkeypatch):
    aid = create(commands)["action_id"]
    run = confirm_profile(runtime, aid)
    prepare_resume(runtime, run)
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    assert PROFILE_FIELD not in runtime.preview(aid)["snapshot"]
    with pytest.raises(ExecutionStartError, match="inherit.*profile"):
        runtime.preview(aid, execution_profile=LEAN_PROFILE)
    with pytest.raises(ExecutionStartError, match="inherit.*checks"):
        runtime.preview(aid, delivery_checks=checks())
    continued = confirm_profile(runtime, aid, request="resume-standard", execution_profile="standard")
    assert PROFILE_FIELD not in contract(commands, continued)


def test_supported_scalar_schema_is_copied_and_persisted_validation_ignores_flag():
    value = checks()
    value["json_schema"]["properties"].update({
        "method": {"type": "string", "enum": ["count", "proportion"], "const": "count"},
        "n": {"type": "integer"}, "ok": {"type": "boolean"}, "missing": {"type": "null"},
    })
    result = validate_delivery_checks(value)
    assert result == value and result is not value and result["json_schema"] is not value["json_schema"]
    frozen = {"contract_schema_version": 2, "source_request": "Return the requested answer",
              "acceptance_required": True, PROFILE_FIELD: LEAN_PROFILE, DELIVERY_FIELD: result}
    assert validate_contract_profile(frozen) == frozen
    assert validate_contract_profile({"legacy": True}) == {"legacy": True}
    assert not is_lean_contract({})


@pytest.mark.parametrize("source,required", [(None, True), ("", True), ("  ", True),
    ("Original request", False), ("Original request", None), ("Original request", 1)])
def test_lean_requires_original_request_and_mandatory_acceptance(source, required):
    with pytest.raises(ValueError, match="original request and mandatory acceptance"):
        validate_contract_profile({"contract_schema_version": 2, PROFILE_FIELD: LEAN_PROFILE,
            "source_request": source, "acceptance_required": required, DELIVERY_FIELD: checks()})


def test_v2_without_original_request_cannot_select_lean(commands, runtime, monkeypatch):
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    task = commands.create(plan=plan(execution_semantics={
        "requirements": [], "advisory_steps": [], "assumptions": [], "allowed_adjustments": [],
    }), actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="empty-original", source_request="")
    # Standard historical semantics stay unchanged; only the new opt-in is denied.
    assert runtime.preview(task["action_id"])["snapshot"]["acceptance_required"] is False
    with pytest.raises(ExecutionStartError, match="original request and mandatory acceptance"):
        runtime.preview(task["action_id"], execution_profile=LEAN_PROFILE, delivery_checks=checks())


@pytest.mark.parametrize("path", ["/outside.json", "../answer.json", "a/../answer.json", "./answer.json",
    "a//answer.json", "a/", "C:/answer.json", "C:\\answer.json", ".biolab/result.json", "a/.hidden.json",
    "answer\x00.json", " answer.json", "answer.json\n"])
def test_delivery_paths_cannot_escape_run_or_address_internal_metadata(path):
    with pytest.raises(ValueError, match="path"):
        validate_delivery_checks(checks(path=path))


@pytest.mark.parametrize("extra", [{"$ref": "https://example.org/a"}, {"pattern": ".*"},
    {"oneOf": []}, {"additionalProperties": {}}, {"required": ["missing"]},
    {"required": ["answer", "answer"]}, {"type": "array"}, {"properties": {}},
    {"properties": {"nested": {"type": "object", "properties": {}}}},
    {"properties": {"items": {"type": "array", "items": {"type": "string"}}}},
    {"properties": {"a": {"type": ["number", "string"]}}},
    {"properties": {"a": {"type": "string", "enum": []}}},
    {"properties": {"a": {"type": "string", "const": {"bad": 1}}}},
    {"properties": {"a": {"type": "string", "const": "\x00"}}},
    {"properties": {"a": {"type": "number", "const": float("nan")}}}])
def test_unsupported_or_complex_delivery_schemas_are_rejected(extra):
    value = checks()
    value["json_schema"].update(extra)
    with pytest.raises(ValueError):
        validate_delivery_checks(value)


def test_profile_validation_rejects_untrusted_shapes_and_oversize(monkeypatch):
    for value in ("auto", "lean", "", True, [], {}):
        with pytest.raises(ValueError):
            profile_extension(execution_profile=value)
    with pytest.raises(ValueError, match="explicit"):
        profile_extension(delivery_checks=checks())
    with pytest.raises(ValueError, match="8192"):
        value = checks()
        value["json_schema"]["properties"]["answer"] = {"type": "string", "const": "x" * 8192}
        validate_delivery_checks(value)
    with pytest.raises(ValueError, match="Unsupported"):
        validate_contract_profile({PROFILE_FIELD: "future-profile"})
    with pytest.raises(ValueError, match="v2"):
        validate_contract_profile({PROFILE_FIELD: LEAN_PROFILE})
    with pytest.raises(ValueError, match="frozen"):
        validate_contract_profile({DELIVERY_FIELD: checks()})
    with pytest.raises(ValueError, match="source Run"):
        profile_extension(is_resume=True, source_contract={})


def test_human_preview_and_confirm_adapter_forward_choices(commands, runtime, monkeypatch):
    from backend.services.mapcore import binding
    from backend.routes import mapcore_live_adapter

    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    task = create_v2(commands)
    state, action = commands.current(task["action_id"])
    bound = SimpleNamespace(executions=lambda: runtime, tasks=lambda: commands)
    monkeypatch.setitem(sys.modules, "backend.routes.worker_routes",
                        SimpleNamespace(_normalize_execution_session_folder=lambda p: p))
    monkeypatch.setattr(binding, "resolve", lambda _: bound)
    api = client(commands.store)
    query = {"project_path": "project", "action_id": task["action_id"],
             "execution_profile": LEAN_PROFILE, "delivery_checks": json.dumps(checks())}
    response = api.get("/api/mapcore/start-preview", query_string=query)
    assert response.status_code == 200
    preview = response.json["data"]
    assert preview["snapshot"][PROFILE_FIELD] == LEAN_PROFILE
    malformed = api.get("/api/mapcore/start-preview", query_string={**query, "delivery_checks": "{bad"})
    assert malformed.status_code == 400 and "valid JSON" in malformed.json["msg"]
    saved = mapcore_live_adapter.actions(bound, {
        "action_id": task["action_id"], "execution_session_id": state["session_id"],
        "expected_action_version": action["version"], "approval_hash": preview["approval_hash"],
        "request_id": "human-confirm", "execution_profile": LEAN_PROFILE, "delivery_checks": checks(),
    }, "confirm")
    assert saved["authority"] == "mapcore"
    current = commands.current(task["action_id"])[1]
    assert contract(commands, current)[DELIVERY_FIELD] == checks()


@pytest.fixture
def lean_intake_api(commands, monkeypatch):
    from backend.services.mapcore import binding
    from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry

    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "1")
    monkeypatch.setenv("BIOGPT_CONTRACT_V2", "1")
    root = commands.store.project("p1")["source_path"]
    sid = "spi_0123456789abcdef"
    registry = ProjectSpecialistInstanceRegistry()
    path = registry.instance_file(root, sid)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "instance_id": sid, "profile_id": "legacy-worker-1", "project_path": root,
        "workspace_path": str(registry.workspace_dir(root, sid)), "container_name": "specialist_" + sid,
        "specialist_name": "Robin", "specialist_type": "analysis", "persona_prompt": "Analyze carefully",
        "legacy_worker_id": 1, "roster_entry_id": "r1", "status": "created",
    }), encoding="utf-8")
    commands.store.put_entity("p1", "workspace_view", "canvas", {"team_roster": [{
        "worker_id": 1, "specialist_instance_id": sid, "roster_entry_id": "r1",
    }]}, expected_revision=0, actor=HUMAN, event_type="workspace.view_updated",
        idempotency_key="test-team")
    bound = SimpleNamespace(project_id="p1", project_path=root, store=commands.store,
                            tasks=lambda: commands, executions=lambda: ExecutionCommands(commands.store, "p1"))
    monkeypatch.setattr(binding, "resolve", lambda p: bound if p == root else None)
    monkeypatch.setitem(sys.modules, "backend.routes.worker_routes",
                        SimpleNamespace(_normalize_execution_session_folder=lambda p: p))
    data = {"project_path": root, "worker_id": 1, "specialist_instance_id": sid, "title": "Explicit test",
            "source_request": "Inspect raw/input.csv and save the requested report.", "inputs": ["raw/input.csv"],
            "expected_outputs": ["report.md"], "request_id": "human-lean-draft"}
    return client(commands.store), data


def test_explicit_lean_intake_requires_human_origin_and_admission(lean_intake_api, commands, monkeypatch):
    api, data = lean_intake_api
    before = commands.store.project("p1")["head_seq"]
    assert api.post("/api/mapcore/lean-plan", json=data).status_code == 403
    assert api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "https://attacker.invalid"}).status_code == 403
    monkeypatch.setenv("BIOGPT_LEAN_EXECUTION", "0")
    response = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert response.status_code == 400 and "disabled" in response.json["msg"]
    assert commands.store.project("p1")["head_seq"] == before


@pytest.mark.parametrize("change", [{"worker_id": 2}, {"worker_id": True},
    {"specialist_instance_id": "spi_aaaaaaaaaaaaaaaa"}, {"project_path": "other-project"},
    {"inputs": []}, {"expected_outputs": []}, {"source_request": ""}, {"request_id": ""},
    {"execution_profile_version": "lean-v1"}])
def test_explicit_lean_intake_rejects_guessed_or_unbound_fields(lean_intake_api, commands, change):
    api, data = lean_intake_api
    before = commands.store.project("p1")["head_seq"]
    response = api.post("/api/mapcore/lean-plan", json={**data, **change}, headers={"Origin": "http://localhost"})
    assert response.status_code == 400
    assert commands.store.project("p1")["head_seq"] == before


def test_explicit_lean_intake_checks_instance_binding_not_just_roster(lean_intake_api, commands):
    from backend.services.specialist.instance_registry_service import ProjectSpecialistInstanceRegistry

    api, data = lean_intake_api
    path = ProjectSpecialistInstanceRegistry.instance_file(data["project_path"], data["specialist_instance_id"])
    value = json.loads(path.read_text(encoding="utf-8"))
    value["legacy_worker_id"] = 99
    path.write_text(json.dumps(value), encoding="utf-8")
    response = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert response.status_code == 400 and "membership" in response.json["msg"]
    assert commands.store.list_entities("p1", entity_type="task")["items"] == []


def test_explicit_lean_intake_saves_card_idempotently_without_model_or_run(lean_intake_api, commands):
    api, data = lean_intake_api
    source = "Original context " * 600 + data["source_request"]
    data = {**data, "source_request": source}
    response = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert response.status_code == 200, response.json
    saved = response.json["data"]
    assert saved["planning_origin"] == "explicit_lean_intake" and not saved["execution_started"]
    assert saved["execution_started_by_submission"] is False
    state, action = commands.current(saved["action_id"])
    assert action["status"] == "awaiting_confirmation" and not action["execution_run_id"]
    assert state["execution_context"]["source_request"] == source
    assert state["plan"]["inputs"] == data["inputs"]
    assert state["plan"]["expected_outputs"] == data["expected_outputs"]
    assert state["execution_context"]["requirements"] == []
    assert commands.store.list_entities("p1", entity_type="execution_run")["items"] == []
    session = commands.store.get_entity("p1", "execution_session", state["session_id"])["payload"]
    assert session["metadata"]["planning_origin"] == "explicit_lean_intake"
    repeated = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert repeated.json == response.json
    # No file output, container or generated analysis is created during intake.
    assert not (Path(data["project_path"]) / action["output_dir"]).exists()
