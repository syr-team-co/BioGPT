"""Domain commands are atomic on both SQLite and disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from sqlalchemy import select, update
from test_mapcore_store import store as mapcore_store_fixture

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.planning_dependencies import relative_path
from backend.services.mapcore.store import HiResTransaction, MapCoreConflict
from backend.services.mapcore.task_commands import TaskCommands

store = mapcore_store_fixture
SPECIALIST = Actor("specialist", "robin", "chat-robin")
HUMAN = Actor("human", "user")


def plan(**changes):
    return {
        "title": "Inspect inputs",
        "instruction": "Inspect the supplied inputs and report facts",
        "specialist_plan": ["Read inputs", "Write and verify the report"],
        "code_provenance": {"mode": "self_written", "references": []},
        "planned_skills": [],
        "inputs": ["raw/input.csv"],
        "expected_outputs": ["report.md"],
        "completion_criteria": ["Report is readable and evidence-linked"],
        "risk_level": "standard",
        **changes,
    }


@pytest.fixture
def commands(store, tmp_path):
    root = tmp_path / 'project'
    (root / 'raw').mkdir(parents=True)
    (root / 'raw/input.csv').write_text('sample,value\na,1\n')
    with store.engine.begin() as conn:
        conn.execute(
            update(db.projects).where(db.projects.c.project_id == "p1").values(
                authority="mapcore", source_path=str(root))
        )
    return TaskCommands(store, "p1")


def create(commands, request="new", **changes):
    return commands.create(
        plan=plan(**changes),
        actor=SPECIALIST,
        worker_id=1,
        worker_type="analysis",
        request_id=request,
        metadata={"worker_name": "Robin", "roster_entry_id": "r1"},
    )


def propose(commands, action_id, request="change", **changes):
    _, action = commands.current(action_id)
    return commands.submit_proposal(
        action_id,
        actor=SPECIALIST,
        expected_version=action["version"],
        request_id=request,
        proposal={
            "change_summary": "Change colours; analysis stays unchanged",
            "execution_strategy": "reuse",
            "plan": plan(**changes),
        },
    )


def status(commands, action_id, value, **extra):
    row = commands.store.get_entity("p1", "task", action_id)
    return commands.store.put_entity(
        "p1",
        "task",
        action_id,
        {**row["payload"], "status": value, **extra},
        expected_revision=row["revision"],
        actor=Actor("system", "runtime"),
        event_type="task.status_changed",
        owner_id=row["owner_id"],
        display_id=row["display_id"],
        idempotency_key=f"status:{action_id}:{row['revision']}",
    )


def test_create_is_atomic_idempotent_and_does_not_run(commands):
    receipt = create(commands)
    assert create(commands) == receipt
    assert receipt["task_no"] == "T001" and receipt["execution_started_by_submission"] is False
    state, action = commands.current(receipt["action_id"])
    assert action["status"] == "awaiting_confirmation" and action["execution_run_id"] is None
    assert action["expected_outputs"] == [state["root_dir"] + "/report.md"]
    assert commands.store.list_entities("p1", entity_type="execution_run")["items"] == []
    assert commands.chat_context(receipt["action_id"])["worker"]["worker_name"] == "Robin"
    with pytest.raises(MapCoreConflict, match="different"):
        create(commands, title="Another plan in the same turn")
    assert create(commands, "new2")["task_no"] == "T002"


def test_plan_input_paths_create_edges_before_run_and_prose_is_not_saved(commands):
    parent = create(commands, 'parent')
    with pytest.raises(ValueError, match='exact file/folder path'):
        create(commands, 'child', inputs=['T001 result tables'])
    child = create(commands, 'child', inputs=['/workspace/project_data/' + parent['output_dir']])
    state, action = commands.current(child['action_id'])
    assert action['dependencies'] == [parent['action_id']]
    assert action['status'] == 'awaiting_confirmation'
    assert action['execution_run_id'] is None
    assert child['task_no'] == 'T002', 'A rejected submission never creates a ghost card'
    with pytest.raises(ValueError, match='exact file/folder path'):
        commands.save_plan(child['action_id'], actor=HUMAN, expected_version=action['version'], request_id='bad-edit',
            proposal={'plan': {'title': 'Edit', 'specialist_plan': ['Inspect'], 'inputs': ['T001 tables and figures']}})
    assert commands.current(child['action_id'])[0]['plan'] == state['plan']


def test_plan_receipt_recovery_is_read_only_and_actor_scoped(commands):
    receipt = create(commands)
    seq = commands.store.project('p1')['head_seq']
    recovered = commands.plan_receipt('create', 'new', SPECIALIST)
    assert recovered == {**receipt, 'receipt_recovered': True}
    assert commands.store.project('p1')['head_seq'] == seq
    assert commands.plan_receipt('create', 'missing', SPECIALIST) is None
    assert commands.plan_receipt('create', 'new', Actor('specialist', 'other', 'chat-other')) is None
    with pytest.raises(ValueError):
        commands.plan_receipt('create', 'new', HUMAN)
    with pytest.raises(MapCoreConflict):
        commands.plan_receipt('create', 'new', SPECIALIST, action_id='another-task')


def test_plan_receipt_recovery_never_revives_stale_or_merged_tasks(commands):
    created = create(commands, inputs=[])
    aid = created['action_id']
    saved = commands.save_plan(aid, actor=SPECIALIST, expected_version=1, request_id='edit',
        proposal={'plan': {'title': 'Changed', 'specialist_plan': ['Write a summary'], 'inputs': []}})
    seq = commands.store.project('p1')['head_seq']
    assert commands.plan_receipt('save_plan', 'edit', SPECIALIST, action_id=aid) == {
        **saved, 'receipt_recovered': True}
    with pytest.raises(MapCoreConflict, match='changed'):
        commands.plan_receipt('create', 'new', SPECIALIST)
    assert commands.store.project('p1')['head_seq'] == seq
    status(commands, aid, 'cancelled', merged_into_action_id='another-task')
    with pytest.raises(ValueError, match='merged'):
        commands.plan_receipt('save_plan', 'edit', SPECIALIST, action_id=aid)


def test_human_reference_is_task_metadata_not_specialist_code_provenance(commands):
    action_id = create(commands)["action_id"]
    _state, before = commands.current(action_id)
    reference = {
        "attachment_id": "att_manual",
        "name": "analysis_manual.pdf",
        "path": "media/documents/analysis_manual.pdf",
        "mounted_path": "/workspace/project_data/media/documents/analysis_manual.pdf",
        "kind": "document",
        "mime_type": "application/pdf",
        "size_bytes": 123,
        "sha256": "a" * 64,
    }
    receipt = commands.add_user_reference(
        action_id, actor=HUMAN, expected_version=before["version"],
        reference=reference, request_id="attach-manual",
    )
    assert receipt["reference"] == {**reference, "reference_id": "att_manual", "source": "upload"}
    _state, after = commands.current(action_id)
    assert after["version"] == before["version"] + 1
    assert after["user_references"] == [{**reference, "reference_id": "att_manual", "source": "upload"}]
    assert after["code_provenance"] == before["code_provenance"]
    assert commands.add_user_reference(
        action_id, actor=HUMAN, expected_version=after["version"],
        reference=reference, request_id="attach-manual-again",
    )["user_references"] == [{**reference, "reference_id": "att_manual", "source": "upload"}]
    text_receipt = commands.add_user_reference(
        action_id, actor=HUMAN, expected_version=after["version"] + 1,
        reference={"reference_id": "text_notes", "name": "Pasted reference", "text": "Use threshold 0.1."},
        request_id="attach-text",
    )
    assert text_receipt["user_references"][-1]["source"] == "pasted_text"
    assert text_receipt["user_references"][-1]["text"] == "Use threshold 0.1."


def test_simultaneous_new_tasks_get_unique_numbers(commands):
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda i: create(commands, str(i)), range(8)))
    assert sorted(r["task_no"] for r in receipts) == [f"T{i:03d}" for i in range(1, 9)]
    assert len({r["action_id"] for r in receipts}) == 8


def test_failure_rolls_back_plan_number_and_receipt(commands, monkeypatch):
    original = HiResTransaction._append_change

    def fail(self, record):
        if record["event_type"] == "task.created":
            raise RuntimeError("injected log error")
        return original(self, record)

    with monkeypatch.context() as patch:
        patch.setattr(HiResTransaction, "_append_change", fail)
        with pytest.raises(RuntimeError, match="injected"):
            create(commands)
    assert commands.store.list_entities("p1")["items"] == []
    with commands.store.engine.connect() as conn:
        assert not conn.execute(select(db.command_receipts)).first()
        assert not conn.execute(select(db.task_counters)).first()
    assert create(commands)["task_no"] == "T001"


def test_draft_does_not_change_plan_or_authorize_execution(commands):
    action_id = create(commands)["action_id"]
    before, action = commands.current(action_id)
    receipt = propose(commands, action_id, title="Use ggsci")
    assert propose(commands, action_id, title="Use ggsci") == receipt
    state, after = commands.current(action_id)
    assert state["plan"] == before["plan"] and after["version"] == action["version"]
    assert after["status"] == "awaiting_confirmation"
    draft, review = commands.read_proposal(action_id, receipt["planning_run_id"])
    assert review["can_apply"] and draft["proposal"]["plan"]["title"] == "Use ggsci"
    events = commands.store.changes_since("p1", limit=100)["events"]
    assert any(e["event_type"] == "task.proposal_saved" for e in events)
    assert not any(e["event_type"] == "task.plan_updated" for e in events)


@pytest.mark.parametrize(
    "old_status,edition", [("awaiting_confirmation", 1), ("failed", 2), ("completed", 2)]
)
def test_adoption_versions_and_result_retention(commands, old_status, edition):
    receipt = create(commands)
    action_id = receipt["action_id"]
    if old_status != "awaiting_confirmation":
        status(
            commands,
            action_id,
            old_status,
            execution_run_id="run1",
            output_files=[receipt["output_dir"] + "/report.md"],
        )
    before, _ = commands.current(action_id)
    draft = propose(commands, action_id, title="New colours")
    accepted = commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="accept")
    assert (
        commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="accept")
        == accepted
    )
    state, action = commands.current(action_id)
    assert state["delivery_version"] == edition and state["plan_version"] == 2
    assert action["version"] == 2 and action["status"] == "awaiting_confirmation"
    assert action["execution_run_id"] is None
    assert state["root_dir"] == before["root_dir"]
    expected = before["root_dir"] + ("/revisions/v2" if edition == 2 else "")
    assert action["output_dir"] == expected
    if old_status == "completed":
        assert action["last_completed"]["execution_run_id"] == "run1"
        assert action["last_completed"]["output_files"] == [receipt["output_dir"] + "/report.md"]
    original = commands.store.get_entity("p1", "task_plan", action_id + ":plan", revision=1)
    assert original["payload"]["plan"] == before["plan"]


def test_stale_foreign_running_and_automatic_adoption_rejected(commands):
    action_id = create(commands)["action_id"]
    draft = propose(commands, action_id)
    with pytest.raises(ValueError, match="human"):
        commands.adopt(action_id, draft["planning_run_id"], actor=SPECIALIST, request_id="bad")
    with pytest.raises(ValueError, match="assigned"):
        commands.submit_proposal(
            action_id,
            actor=Actor("specialist", "other"),
            expected_version=1,
            proposal={"plan": plan(), "change_summary": "x", "execution_strategy": "reuse"},
            request_id="foreign",
        )
    second = propose(commands, action_id, "change2", title="Newer")
    assert commands.read_proposal(action_id, draft["planning_run_id"])[1]["can_apply"] is False
    with pytest.raises(ValueError, match="no longer"):
        commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="old")
    status(commands, action_id, "running")
    assert not commands.read_proposal(action_id, second["planning_run_id"])[1]["can_apply"]
    with pytest.raises(ValueError, match="Pause"):
        propose(commands, action_id, "running")
    status(commands, action_id, "running", pause_state="paused")
    paused = propose(commands, action_id, "paused")
    with pytest.raises(ValueError, match="Release"):
        commands.adopt(action_id, paused["planning_run_id"], actor=HUMAN, request_id="paused")


def test_discard_is_audited_and_does_not_edit_plan(commands):
    action_id = create(commands)["action_id"]
    before = commands.current(action_id)[0]["plan"]
    draft = propose(commands, action_id)
    result = commands.discard(
        action_id, draft["planning_run_id"], actor=HUMAN, request_id="discard"
    )
    assert (
        commands.discard(action_id, draft["planning_run_id"], actor=HUMAN, request_id="discard")
        == result
    )
    assert commands.current(action_id)[0]["plan"] == before
    assert commands.read_proposal(action_id, draft["planning_run_id"])[1]["can_apply"] is False


def test_baseline_preserved_extra_links_change_and_self_input_has_no_edge(commands):
    a, b = create(commands, "a"), create(commands, "b")
    c = create(commands, "c", inputs=[a["output_dir"] + "/report.md"])
    action_id = c["action_id"]
    # Baseline is captured at first confirmation, never at draft creation.
    from backend.services.mapcore.execution_commands import ExecutionCommands
    from test_mapcore_execution import confirm
    for artifact in commands.store.list_entities("p1", entity_type="artifact")["items"]:
        commands.store.put_entity("p1", "artifact", artifact["entity_id"],
            {**artifact["payload"], "availability": "available"}, expected_revision=artifact["revision"],
            actor=Actor("system", "file-service"), event_type="artifact.registered", idempotency_key="available:" + artifact["entity_id"])
    runtime = ExecutionCommands(commands.store, "p1")
    run = confirm(runtime, c)
    runtime.control(action_id, run["execution_run_id"], actor=HUMAN, command="stop", expected_control_version=0, request_id="stop")
    d = propose(
        commands, action_id, "add", inputs=[b["output_dir"] + "/report.md", c["output_dir"]]
    )
    commands.adopt(action_id, d["planning_run_id"], actor=HUMAN, request_id="adopt-add")
    edges = [
        r["payload"] for r in commands.store.list_entities("p1", entity_type="dependency")["items"]
    ]
    assert {(e["producer_id"], e["baseline"]) for e in edges} == {
        (a["action_id"], True),
        (b["action_id"], False),
    }
    d = propose(commands, action_id, "remove", inputs=[c["output_dir"]])
    commands.adopt(action_id, d["planning_run_id"], actor=HUMAN, request_id="adopt-remove")
    edges = commands.store.list_entities("p1", entity_type="dependency")["items"]
    assert len(edges) == 1 and edges[0]["payload"]["producer_id"] == a["action_id"]
    assert commands.current(action_id)[1]["dependencies"] == []


@pytest.mark.parametrize("tombstone", [False, True])
def test_unavailable_exact_artifact_does_not_fall_back_to_folder(commands, tombstone):
    a = create(commands)
    row = commands.store.list_entities("p1", entity_type="artifact")["items"][0]
    commands.store.put_entity(
        "p1",
        "artifact",
        row["entity_id"],
        {**row["payload"], "availability": "unavailable"},
        expected_revision=row["revision"],
        actor=Actor("system", "file-service"),
        event_type="artifact.unavailable",
        idempotency_key="file-gone",
        owner_id="robin",
        deleted=tombstone,
    )
    missing = a["output_dir"] + "/report.md"
    with pytest.raises(ValueError, match="Invalid input paths"):
        create(commands, "b", inputs=[missing])
    # Editing remains outside the new-task existence gate; the resolver must
    # still reject an unavailable exact artifact rather than infer a folder edge.
    b = create(commands, "b")
    commands.save_plan(b["action_id"], actor=HUMAN, expected_version=1,
        request_id="edit-missing-input", proposal={"plan": {
            "title": "Inspect inputs", "specialist_plan": ["Read inputs"], "inputs": [missing]}})
    action = commands.current(b["action_id"])[1]
    assert (
        action["dependencies"] == [] and "unavailable" in action["unresolved_inputs"][0]["reason"]
    )


def test_obsolete_promises_superseded_not_real_outputs_deleted(commands):
    action_id = create(commands)["action_id"]
    draft = propose(commands, action_id, expected_outputs=["plots/new.pdf"])
    commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="accept")
    artifacts = commands.store.list_entities("p1", entity_type="artifact")["items"]
    assert {r["payload"]["availability"] for r in artifacts} == {"planned", "superseded"}
    assert all(not r["deleted"] for r in artifacts)


def test_plan_validation_cannot_inject_authority_or_escape_output(commands):
    for bad in [
        plan(status="completed"),
        plan(expected_outputs=["../outside"]),
        plan(expected_outputs=["/etc/passwd"]),
        plan(target_milestone_ids=["other:aim"]),
    ]:
        with pytest.raises(ValueError):
            commands.create(
                plan=bad, actor=SPECIALIST, worker_id=1, worker_type="analysis", request_id="bad"
            )
    assert commands.store.list_entities("p1")["items"] == []
    assert (
        relative_path("/tmp/out") is None
        and relative_path("/workspace/project_data/outputs/a") == "outputs/a"
    )


def test_staged_database_cannot_become_live_by_using_command_class(store):
    with pytest.raises(MapCoreConflict, match="staged"):
        create(TaskCommands(store, "p1"))


def test_duplicate_retry_after_task_deletion_cannot_recreate_it(commands):
    action_id = create(commands)["action_id"]
    row = commands.store.get_entity("p1", "task", action_id)
    commands.store.put_entity(
        "p1",
        "task",
        action_id,
        deepcopy(row["payload"]),
        expected_revision=row["revision"],
        actor=HUMAN,
        event_type="task.deleted",
        deleted=True,
        idempotency_key="remove",
        owner_id="robin",
    )
    with pytest.raises(MapCoreConflict, match="deleted"):
        create(commands)


def test_noop_proposal_does_not_bump_content_or_delivery_version(commands):
    action_id = create(commands)["action_id"]
    status(commands, action_id, "completed", execution_run_id="run1")
    draft = propose(commands, action_id)
    commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="accept")
    state, action = commands.current(action_id)
    assert state["plan_version"] == state["delivery_version"] == 1
    assert action["version"] == 2  # Fresh authorization, not a scientific revision.


def test_retry_never_claims_superseded_draft_is_still_ready(commands):
    action_id = create(commands)["action_id"]
    propose(commands, action_id, "old")
    propose(commands, action_id, "new", title="Newer")
    with pytest.raises(MapCoreConflict, match="no longer current"):
        propose(commands, action_id, "old")


def test_adoption_failure_rolls_back_every_record(commands, monkeypatch):
    action_id = create(commands)["action_id"]
    draft = propose(commands, action_id, title="new")
    snapshot = commands.store.list_entities("p1")["items"]
    head = commands.store.project("p1")["head_seq"]
    original = HiResTransaction._append_change

    def fail(self, record):
        if record["event_type"] == "task.proposal_adopted":
            raise RuntimeError("adoption log failed")
        return original(self, record)

    with monkeypatch.context() as patch:
        patch.setattr(HiResTransaction, "_append_change", fail)
        with pytest.raises(RuntimeError):
            commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="accept")
    assert commands.store.list_entities("p1")["items"] == snapshot
    assert commands.store.project("p1")["head_seq"] == head
    assert commands.read_proposal(action_id, draft["planning_run_id"])[1]["can_apply"]


def test_adoption_revokes_old_confirmation_and_keeps_own_output_names(commands):
    a = create(commands)
    action_id = a["action_id"]
    status(
        commands,
        action_id,
        "completed",
        execution_run_id="run1",
        confirmation={"approved": True},
        action_hash="old-authorization",
        dispatch_id="dispatch-old",
        actual_output_refs=[{"path": "old"}],
    )
    draft = propose(
        commands, action_id, title="New colours", expected_outputs=[a["output_dir"] + "/report.md"]
    )
    commands.adopt(action_id, draft["planning_run_id"], actor=HUMAN, request_id="accept")
    _, action = commands.current(action_id)
    assert action["expected_outputs"] == [a["output_dir"] + "/revisions/v2/report.md"]
    assert not any(
        action.get(k) for k in ("confirmation", "action_hash", "dispatch_id", "actual_output_refs")
    )


def test_two_concurrent_adoptions_do_not_lose_updates(commands):
    action_id = create(commands)["action_id"]
    draft = propose(commands, action_id, title="New colours")

    def accept(i):
        try:
            return commands.adopt(
                action_id, draft["planning_run_id"], actor=HUMAN, request_id=str(i)
            )
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, range(2)))
    assert sum(bool(r) for r in results) == 1
    assert commands.current(action_id)[1]["version"] == 2
