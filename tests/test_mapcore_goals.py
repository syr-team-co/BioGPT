from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from sqlalchemy import select
from test_mapcore_execution import HUMAN, REVIEWER, claim, confirm, finish, start
from test_mapcore_store import store as mapcore_store_fixture
from test_mapcore_task_commands import SPECIALIST, create
from test_mapcore_task_commands import commands as planning_fixture

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.goal_commands import GoalCommands
from backend.services.mapcore.store import HiResTransaction, MapCoreConflict

store = mapcore_store_fixture
commands = planning_fixture


@pytest.fixture
def goals(commands):
    return GoalCommands(commands.store, "p1")


def update(
    goals,
    *,
    aims=None,
    direction="Understand the samples",
    actor=SPECIALIST,
    scope="robin",
    version=None,
    request="update",
):
    version = goals.view(scope)["map_version"] if version is None else version
    return goals.update(
        specialist_id=scope,
        direction=direction,
        milestones=(
            aims if aims is not None else [{"title": "Verify the input inventory", "focused": True}]
        ),
        actor=actor,
        expected_version=version,
        request_id=request,
    )


def reviewed_output(commands):
    runtime = ExecutionCommands(commands.store, "p1")
    receipt = confirm(runtime, create(commands))
    claim(runtime, receipt)
    start(runtime, receipt)
    path = commands.current(receipt["action_id"])[1]["output_dir"] + "/report.md"
    finish(runtime, receipt, outputs=[path])
    commands.store.put_entity(
        "p1",
        "artifact",
        "verified",
        {
            "artifact_id": "verified",
            "path": path,
            "availability": "available",
            "producer_action_id": receipt["action_id"],
            "producer_execution_run_id": receipt["execution_run_id"],
        },
        expected_revision=0,
        actor=Actor("system", "file-service"),
        owner_id="robin",
        event_type="artifact.registered",
        idempotency_key="verified-output",
    )
    runtime.review(
        receipt["action_id"],
        receipt["execution_run_id"],
        actor=REVIEWER,
        goal_status="met",
        conclusion="All input matrices are readable",
        artifact_ids=["verified"],
        request_id="review",
    )
    return receipt


def completion(
    goals, *, scope="robin", aim_id=None, artifact_ids=None, version=None, request="claim-goal"
):
    view = goals.view(scope)
    return goals.request_completion(
        specialist_id=scope,
        aim_id=aim_id or view["milestones"][0]["milestone_id"],
        artifact_ids=["verified"] if artifact_ids is None else artifact_ids,
        conclusion="The reviewed inventory verifies every input sample",
        actor=SPECIALIST,
        expected_version=view["map_version"] if version is None else version,
        request_id=request,
    )


def human_review(
    goals, *, decision="accept", actor=HUMAN, version=None, request="accept", scope="robin"
):
    view = goals.view(scope)
    return goals.review(
        specialist_id=scope,
        aim_id=view["milestones"][0]["milestone_id"],
        decision=decision,
        actor=actor,
        expected_version=view["map_version"] if version is None else version,
        request_id=request,
    )


def test_goals_are_normalized_and_lowres_is_only_a_read_projection(goals, commands):
    update(goals, actor=HUMAN, scope="", aims=[], direction="Project-wide goal", request="overall")
    first = update(goals)
    view = goals.view("robin")
    assert view["map_version"] == first["map_version"] == 1
    assert view["milestones"][0]["status"] == "pending"
    assert view["milestones"][0]["milestone_id"].startswith("mil_")
    row = commands.store.get_entity("p1", "specialist_goal", "robin")
    assert "milestones" not in row["payload"]
    before = commands.store.project("p1")["head_seq"]
    outline = commands.store.lowres("p1", specialist_id="robin")
    assert (
        outline["overall_goal"] == "Project-wide goal"
        and outline["specialist_goal"] == "Understand the samples"
    )
    assert outline["aims"][0]["focused"] and outline["aims"][0]["status"] == "pending"
    assert outline["specialist_goal_version"] == outline["overall_goal_version"] == 1
    assert outline["aim_total"] == 1 and outline["aim_status_counts"] == {"pending": 1}
    assert commands.store.project("p1")["head_seq"] == before
    with commands.store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None


def test_retry_noop_and_changed_request_identity(goals, commands):
    result = update(goals, version=0)
    assert update(goals, version=0) == result
    with pytest.raises(MapCoreConflict, match="different"):
        update(goals, version=0, direction="Different goal")
    before = commands.store.project("p1")["head_seq"]
    view = goals.view("robin")
    assert not update(goals, aims=view["milestones"], request="noop")["changed"]
    assert commands.store.project("p1")["head_seq"] == before


def test_ai_update_adds_without_replacing_goal_or_omitted_aims(goals):
    update(goals)
    original = goals.view("robin")["milestones"][0]
    update(
        goals,
        direction="Secretly changed scope",
        aims=[{"title": "Draw one plot"}],
        request="append",
    )
    view = goals.view("robin")
    assert view["direction"] == "Understand the samples"
    assert [a["title"] for a in view["milestones"]] == [original["title"], "Draw one plot"]
    assert view["milestones"][0]["milestone_id"] == original["milestone_id"]
    update(
        goals,
        actor=HUMAN,
        direction="Human-approved new scope",
        aims=view["milestones"],
        request="human-edit",
    )
    assert goals.view("robin")["direction"] == "Human-approved new scope"


@pytest.mark.parametrize("value", ["completed", "awaiting_user_acceptance"])
def test_edit_cannot_forge_completion(goals, value):
    with pytest.raises(ValueError, match="Completion"):
        update(goals, aims=[{"title": "Invented success", "status": value}])
    assert goals.view("robin")["map_version"] == 0


def test_update_cannot_forge_evidence_or_other_specialist_identity(goals):
    with pytest.raises(ValueError, match="forge"):
        update(goals, aims=[{"title": "One", "completion_claim": {"evidence": ["fake"]}}])
    with pytest.raises(ValueError, match="own"):
        update(goals, scope="other")
    with pytest.raises(ValueError, match="own"):
        update(goals, scope="")
    with pytest.raises(MapCoreConflict, match="staged"):
        GoalCommands(goals.store, "p2").view("robin")


def test_concurrent_scope_edits_cannot_lose_goals(goals):
    update(goals)

    def edit(i):
        try:
            return update(goals, aims=[{"title": f"New {i}"}], version=1, request=f"edit{i}")
        except MapCoreConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, range(2)))
    assert sum(r is not None for r in results) == 1
    assert len(goals.view("robin")["milestones"]) == 2


def test_goal_transaction_failure_rolls_back_all_aims_and_scope(goals, commands, monkeypatch):
    original = HiResTransaction._append_change

    def fail(self, event):
        if event["entity_type"] == "specialist_goal":
            raise RuntimeError("goal commit failed")
        return original(self, event)

    monkeypatch.setattr(HiResTransaction, "_append_change", fail)
    with pytest.raises(RuntimeError, match="commit"):
        update(goals, aims=[{"title": "One"}, {"title": "Two"}])
    assert goals.view("robin")["milestones"] == []
    assert commands.store.project("p1")["head_seq"] == 0


def test_user_removal_is_tombstoned_but_not_when_a_plan_references_it(goals, commands):
    update(goals, aims=[{"title": "A"}, {"title": "B"}])
    first, second = goals.view("robin")["milestones"]
    update(goals, actor=HUMAN, aims=[first], request="remove")
    assert commands.store.get_entity("p1", "aim", second["map_entity_id"])["deleted"]
    assert (
        commands.store.get_entity("p1", "aim", second["map_entity_id"], revision=1)["payload"][
            "title"
        ]
        == "B"
    )
    create(commands, target_milestone_ids=[first["milestone_id"]])
    with pytest.raises(ValueError, match="referenced"):
        update(goals, actor=HUMAN, aims=[], request="remove-linked")
    assert len(goals.view("robin")["milestones"]) == 1


def test_completion_requires_reviewed_run_then_separate_human_acceptance(goals, commands):
    update(goals)
    reviewed_output(commands)
    with pytest.raises(ValueError, match="artifact"):
        completion(goals, artifact_ids=["/workspace/project_data/report.md"])
    receipt = completion(goals)
    assert receipt["status"] == "awaiting_user_acceptance" and not receipt["human_accepted"]
    assert completion(goals, version=1) == receipt
    assert goals.view("robin")["counts"]["completed"] == 0
    with pytest.raises(ValueError, match="human"):
        human_review(goals, actor=SPECIALIST)
    result = human_review(goals)
    assert result["status"] == "completed"
    aim = goals.view("robin")["milestones"][0]
    assert not aim["focused"] and aim["completion_review"]["reviewed_by"] == "user"
    assert aim["completion_claim"]["evidence_refs"][0]["artifact_id"] == "verified"


@pytest.mark.parametrize("change", ["path", "deleted", "availability"])
def test_changed_evidence_blocks_acceptance_but_rejection_remains_possible(goals, commands, change):
    update(goals)
    reviewed_output(commands)
    completion(goals)
    row = commands.store.get_entity("p1", "artifact", "verified")
    payload = deepcopy(row["payload"])
    if change == "path":
        payload["path"] = "outputs/moved/report.md"
    if change == "availability":
        payload["availability"] = "missing"
    commands.store.put_entity(
        "p1",
        "artifact",
        "verified",
        payload,
        expected_revision=1,
        deleted=change == "deleted",
        actor=Actor("system", "file-service"),
        owner_id="robin",
        event_type="artifact.unavailable",
        idempotency_key="change-evidence",
    )
    with pytest.raises((ValueError, MapCoreConflict)):
        human_review(goals)
    assert human_review(goals, decision="reject", request="reject")["status"] == "pending"
    assert goals.view("robin")["milestones"][0]["completion_review"]["status"] == "rejected"


def test_completed_goals_are_retained_and_only_unfinished_goals_get_focus(goals, commands):
    update(goals)
    reviewed_output(commands)
    completion(goals)
    human_review(goals)
    for new in (
        [],
        [{**goals.view("robin")["milestones"][0], "title": "Renamed"}],
        [{**goals.view("robin")["milestones"][0], "focused": True}],
    ):
        with pytest.raises(ValueError):
            update(goals, actor=HUMAN, aims=new, request="invalid-edit")
    update(goals, aims=[{"title": "Next analysis", "focused": True}], request="next-wave")
    view = goals.view("robin")
    assert view["counts"] == {"total": 2, "completed": 1, "awaiting_acceptance": 0}
    assert view["milestones"][1]["focused"]


def test_goal_limit_rejects_atomically_instead_of_truncating(goals):
    update(goals, aims=[{"title": f"Aim {i}"} for i in range(100)])
    with pytest.raises(ValueError, match="100"):
        update(goals, aims=[{"title": "One extra"}], request="overflow")
    assert len(goals.view("robin")["milestones"]) == 100


def test_shared_project_aim_has_a_specialist_claim_and_human_acceptance(goals, commands):
    update(goals, scope="", actor=HUMAN, aims=[{"title": "Shared final delivery"}])
    reviewed_output(commands)
    completion(goals, scope="")
    human_review(goals, scope="")
    assert goals.view("")["milestones"][0]["status"] == "completed"


def test_stale_human_acceptance_does_not_override_a_new_goal_edit(goals, commands):
    update(goals)
    reviewed_output(commands)
    completion(goals)
    version = goals.view("robin")["map_version"]
    update(goals, aims=[{"title": "Another target"}], request="new-goal")
    with pytest.raises(MapCoreConflict, match="changed"):
        human_review(goals, version=version)
    assert goals.view("robin")["counts"]["completed"] == 0
