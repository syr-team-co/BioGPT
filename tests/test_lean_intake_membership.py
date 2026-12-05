"""The explicit human lean intake rechecks membership inside its write transaction."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from sqlalchemy import select

from test_execution_profile import lean_intake_api, isolated_profile_flags
from test_mapcore_store import store
from test_mapcore_task_commands import commands, create, plan, HUMAN, SPECIALIST

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict, fingerprint
from backend.services.session.plan_submission_service import PLAN_SCHEMA, validate_submission


def replace_roster(commands, roster):
    row = commands.store.get_entity("p1", "workspace_view", "canvas")
    commands.store.put_entity("p1", "workspace_view", "canvas", {**row["payload"], "team_roster": roster},
        expected_revision=row["revision"], actor=HUMAN, event_type="workspace.view_updated",
        idempotency_key="change-team-" + str(row["revision"]))


@pytest.mark.parametrize("change", ["remove", "worker", "specialist", "roster-entry"])
def test_removal_or_rebind_between_route_check_and_save_is_atomic_conflict(
        lean_intake_api, commands, monkeypatch, change):
    api, data = lean_intake_api
    original_create = commands.create
    changed_head = []

    def racing_create(**kwargs):
        # A separate writer commits exactly after the adapter's read and before
        # the command acquires the project's transaction lock. No sleep/race luck.
        row = commands.store.get_entity("p1", "workspace_view", "canvas")
        roster = deepcopy(row["payload"]["team_roster"])
        if change == "remove":
            roster = []
        else:
            key = {"worker": "worker_id", "specialist": "specialist_instance_id",
                   "roster-entry": "roster_entry_id"}[change]
            roster[0][key] = 2 if key == "worker_id" else "other-binding"
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(replace_roster, commands, roster).result(timeout=10)
        changed_head.append(commands.store.project("p1")["head_seq"])
        return original_create(**kwargs)

    monkeypatch.setattr(commands, "create", racing_create)
    response = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert response.status_code == 409, response.json
    assert "membership changed" in response.json["msg"]
    assert commands.store.project("p1")["head_seq"] == changed_head[0]
    assert commands.store.list_entities("p1", entity_type="task")["items"] == []
    with commands.store.engine.connect() as conn:
        assert conn.execute(select(db.task_counters).where(db.task_counters.c.project_id == "p1")).first() is None
        assert conn.execute(select(db.command_receipts).where(db.command_receipts.c.project_id == "p1")).first() is None


def guarded_create(commands, data, guard, *, actor=None):
    return commands.create(plan=plan(), actor=actor or Actor("specialist", data["specialist_instance_id"], "human-lean-intake"),
        worker_id=1, worker_type="analysis", request_id="guarded-create", lean_membership_guard=guard,
        metadata={"planning_origin": "explicit_lean_intake", "roster_entry_id": "r1"})


@pytest.mark.parametrize("roster", [[], [{"worker_id": 2, "specialist_instance_id": "same", "roster_entry_id": "r1"}],
    [{"worker_id": 1, "specialist_instance_id": "same", "roster_entry_id": "changed"}],
    [{"worker_id": 1, "specialist_instance_id": "same", "roster_entry_id": "r1"}] * 2])
def test_matching_revision_also_requires_exact_unique_membership(lean_intake_api, commands, roster):
    _, data = lean_intake_api
    roster = [{**row, "specialist_instance_id": data["specialist_instance_id"]} for row in roster]
    replace_roster(commands, roster)
    row = commands.store.get_entity("p1", "workspace_view", "canvas")
    guard = {"canvas_revision": row["revision"], "worker_id": 1,
             "specialist_instance_id": data["specialist_instance_id"], "roster_entry_id": "r1"}
    with pytest.raises(MapCoreConflict, match="membership changed"):
        guarded_create(commands, data, guard)
    assert commands.store.list_entities("p1", entity_type="task")["items"] == []


def test_guard_is_server_owned_and_cannot_be_supplied_by_model_or_request(lean_intake_api, commands):
    api, data = lean_intake_api
    guard = {"canvas_revision": 1, "worker_id": 1,
             "specialist_instance_id": data["specialist_instance_id"], "roster_entry_id": "r1"}
    assert "lean_membership_guard" not in PLAN_SCHEMA["properties"]
    with pytest.raises(ValueError):
        create(commands, lean_membership_guard=guard)
    with pytest.raises(ValueError, match="trusted human"):
        guarded_create(commands, data, guard, actor=Actor("specialist", data["specialist_instance_id"], "model-chat"))
    response = api.post("/api/mapcore/lean-plan", json={**data, "lean_membership_guard": guard},
                        headers={"Origin": "http://localhost"})
    assert response.status_code == 400
    assert commands.store.list_entities("p1", entity_type="task")["items"] == []


def test_normal_intake_records_guard_and_retry_does_not_create_another_task(lean_intake_api, commands):
    api, data = lean_intake_api
    first = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert first.status_code == 200, first.json
    repeated = api.post("/api/mapcore/lean-plan", json=data, headers={"Origin": "http://localhost"})
    assert repeated.json == first.json
    assert len(commands.store.list_entities("p1", entity_type="task")["items"]) == 1
    assert commands.store.list_entities("p1", entity_type="execution_run")["items"] == []


def test_legacy_create_hash_and_behavior_are_unchanged_without_guard(commands):
    # No canvas/team/instance is needed by this unchanged pre-existing path.
    assert commands.store.get_entity("p1", "workspace_view", "canvas") is None
    result = create(commands)
    args = {"plan": validate_submission({"plan": plan()}), "unit_layout": False,
            "worker_id": 1, "worker_type": "analysis",
            "metadata": {"worker_name": "Robin", "roster_entry_id": "r1"},
            "chat_references": [], "source_request": ""}
    expected = fingerprint({"kind": "create", "actor": SPECIALIST.__dict__, "arguments": args})
    with commands.store.engine.connect() as conn:
        actual = conn.execute(select(db.command_receipts.c.request_hash).where(
            db.command_receipts.c.project_id == "p1")).scalar_one()
    assert actual == expected
    assert commands.create(plan=plan(), actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="new",
        metadata=args["metadata"], lean_membership_guard=None) == result
