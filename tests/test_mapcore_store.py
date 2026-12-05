import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor, field_diff
from backend.services.mapcore.store import (
    HiResStore,
    HiResTransaction,
    MapCoreConflict,
    make_engine,
)


@pytest.fixture
def store(tmp_path):
    postgres_url = os.environ.get("MAPCORE_TEST_DATABASE_URL", "")
    schema_name = "mapcore_test_" + uuid.uuid4().hex
    admin = None
    if postgres_url:
        url = make_url(postgres_url)
        if url.get_backend_name() != "postgresql" or url.database != "mapcore_test":
            raise ValueError("Integration tests require the isolated mapcore_test database")
        admin = make_engine(postgres_url)
        with admin.begin() as conn:
            conn.execute(CreateSchema(schema_name))
        engine = create_engine(
            postgres_url,
            pool_pre_ping=True,
            connect_args={"options": f"-csearch_path={schema_name}"},
        )
    else:
        engine = make_engine("sqlite:///" + str(tmp_path / "mapcore.sqlite3"))
    value = HiResStore(engine)
    value.initialize()
    value.create_project("p1", name="One")
    value.create_project("p2", name="Two")
    try:
        yield value
    finally:
        value.engine.dispose()
        if admin is not None:
            # Only the random schema created by this fixture, in the dedicated
            # test database. Never drop public or any application schema.
            assert schema_name.startswith("mapcore_test_") and len(schema_name) == 45
            with admin.begin() as conn:
                conn.execute(DropSchema(schema_name, cascade=True))
            admin.dispose()


def put(store, key="t1", *, project="p1", revision=0, payload=None, idem=None, **kwargs):
    return store.put_entity(
        project,
        "task",
        key,
        payload or {"title": key, "status": "awaiting_confirmation"},
        expected_revision=revision,
        actor=kwargs.pop("actor", Actor("specialist", "robin", "chat-robin")),
        event_type=kwargs.pop("event_type", "task.created"),
        idempotency_key=idem or f"{key}:{revision}",
        owner_id=kwargs.pop("owner_id", "robin"),
        display_id=kwargs.pop("display_id", key),
        **kwargs,
    )


def test_atomic_entity_versions_and_log(store):
    first = put(store)
    second = put(
        store,
        revision=1,
        payload={"title": "Changed", "status": "awaiting_confirmation"},
        event_type="task.plan_updated",
    )
    assert (first["seq"], second["seq"]) == (1, 2)
    assert second["diff"]["title"]["before"] == "t1"
    assert store.get_entity("p1", "task", "t1")["payload"]["title"] == "Changed"
    assert store.get_entity("p1", "task", "t1", revision=1)["payload"]["title"] == "t1"
    assert store.project("p1")["head_seq"] == 2
    assert store.project("p2")["head_seq"] == 0


def test_log_failure_rolls_back_entity_and_version(store, monkeypatch):
    def fail(*_):
        raise RuntimeError("simulated database failure")

    monkeypatch.setattr(HiResTransaction, "_append_change", fail)
    with pytest.raises(RuntimeError):
        put(store)
    assert store.get_entity("p1", "task", "t1") is None
    assert store.get_entity("p1", "task", "t1", revision=1) is None
    assert store.project("p1")["head_seq"] == 0


def test_multi_entity_operation_is_atomic(store):
    with pytest.raises(MapCoreConflict):
        with store.transaction("p1") as tx:
            tx.put(
                "task",
                "a",
                {"title": "A"},
                expected_revision=0,
                actor=Actor("system", "test"),
                event_type="task.created",
                idempotency_key="a",
            )
            tx.put(
                "task",
                "b",
                {},
                expected_revision=9,
                actor=Actor("system", "test"),
                event_type="task.created",
                idempotency_key="b",
            )
    assert store.list_entities("p1")["items"] == []
    assert store.changes_since("p1")["events"] == []


def test_retry_is_idempotent_but_key_reuse_and_stale_writes_fail(store):
    first = put(store)
    assert put(store) == first
    with pytest.raises(MapCoreConflict, match="Idempotency"):
        put(store, payload={"title": "different"})
    with pytest.raises(MapCoreConflict, match="Stale"):
        put(store, idem="another-request")
    assert store.project("p1")["head_seq"] == 1


def test_noop_does_not_create_version_or_notice(store):
    put(store)
    assert put(store, revision=1, event_type="task.plan_updated") is None
    assert store.project("p1")["head_seq"] == 1


def test_concurrent_writers_get_ordered_unique_sequences(store):
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda i: put(store, f"t{i}"), range(24)))
    assert sorted(row["seq"] for row in rows) == list(range(1, 25))
    assert store.project("p1")["head_seq"] == 24


def test_concurrent_edits_reject_lost_update(store):
    put(store)

    def edit(i):
        try:
            return put(
                store,
                revision=1,
                idem=f"edit-{i}",
                payload={"title": str(i)},
                event_type="task.plan_updated",
            )
        except MapCoreConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(edit, range(2)))
    assert sum(row is not None for row in rows) == 1
    assert store.project("p1")["head_seq"] == 2


def test_diff_distinguishes_null_removed_and_added():
    result = field_diff({"gone": None, "same": 1}, {"new": None, "same": 1})
    assert result["gone"]["before_present"] and not result["gone"]["after_present"]
    assert not result["new"]["before_present"] and result["new"]["after_present"]
    assert "same" not in result


def test_acceptance_cannot_be_generated_by_specialist(store):
    with pytest.raises(ValueError, match="human"):
        store.put_entity(
            "p1",
            "aim",
            "goal",
            {"status": "completed"},
            expected_revision=0,
            actor=Actor("specialist", "robin"),
            event_type="aim.accepted",
            idempotency_key="fake",
        )


def test_generic_edit_cannot_bypass_goal_acceptance(store):
    for status in ("completed", "awaiting_user_acceptance"):
        with pytest.raises(ValueError, match="acceptance"):
            store.put_entity(
                "p1",
                "aim",
                "goal",
                {"status": status},
                expected_revision=0,
                actor=Actor("specialist", "robin"),
                event_type="aim.updated",
                idempotency_key=status,
            )
    with pytest.raises(ValueError, match="forge"):
        store.put_entity(
            "p1",
            "aim",
            "goal",
            {"completion_review": {"status": "accepted"}},
            expected_revision=0,
            actor=Actor("human", "user"),
            event_type="aim.updated",
            idempotency_key="forge",
        )


def test_evidence_claim_and_human_acceptance_are_separate(store):
    args = dict(owner_id="robin")
    store.put_entity(
        "p1",
        "aim",
        "goal",
        {"title": "Report", "status": "pending"},
        expected_revision=0,
        actor=Actor("specialist", "robin"),
        event_type="aim.updated",
        idempotency_key="create",
        **args,
    )
    claim = {
        "title": "Report",
        "status": "awaiting_user_acceptance",
        "completion_claim": {"evidence": ["artifact1"]},
    }
    store.put_entity(
        "p1",
        "aim",
        "goal",
        claim,
        expected_revision=1,
        actor=Actor("system", "evidence-review"),
        event_type="aim.completion_requested",
        idempotency_key="claim",
        **args,
    )
    assert store.get_entity("p1", "aim", "goal")["status"] == "awaiting_user_acceptance"
    store.put_entity(
        "p1",
        "aim",
        "goal",
        {**claim, "status": "completed", "completion_review": {"status": "accepted"}},
        expected_revision=2,
        actor=Actor("human", "user"),
        event_type="aim.accepted",
        idempotency_key="accept",
        **args,
    )
    assert store.get_entity("p1", "aim", "goal")["status"] == "completed"


def test_contract_immutable(store):
    args = dict(actor=Actor("system", "runtime"), event_type="execution.recorded")
    store.put_entity(
        "p1",
        "execution_contract",
        "run1",
        {"plan": {"PC": 20}},
        expected_revision=0,
        idempotency_key="freeze",
        **args,
    )
    with pytest.raises(MapCoreConflict, match="immutable"):
        store.put_entity(
            "p1",
            "execution_contract",
            "run1",
            {"plan": {"PC": 30}},
            expected_revision=1,
            idempotency_key="overwrite",
            **args,
        )


def test_dependencies_are_relational_and_project_scoped(store):
    put(store, "source")
    put(store, "target")
    store.put_entity(
        "p1",
        "dependency",
        "edge",
        {
            "producer_id": "source",
            "consumer_id": "target",
            "artifact_id": "a1",
            "producer_run_id": "r1",
            "baseline": True,
        },
        expected_revision=0,
        actor=Actor("system", "resolver"),
        event_type="dependency.updated",
        idempotency_key="edge",
    )
    with store.engine.connect() as conn:
        row = conn.execute(select(db.dependencies)).mappings().one()
        assert row["producer_run_id"] == "r1" and row["baseline"]
    with pytest.raises(ValueError, match="this project"):
        store.put_entity(
            "p2",
            "dependency",
            "edge",
            {"producer_id": "source", "consumer_id": "target"},
            expected_revision=0,
            actor=Actor("system", "resolver"),
            event_type="dependency.updated",
            idempotency_key="edge",
        )


def test_pagination_is_read_only_and_does_not_skip_tail(store):
    for i in range(5):
        put(store, str(i))
    page = store.changes_since("p1", since=0, limit=2)
    assert page["next_since"] == 2 and page["has_more"]
    assert [e["seq"] for e in store.changes_since("p1", since=2)["events"]] == [3, 4, 5]
    with store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None
    with pytest.raises(ValueError, match="ahead"):
        store.changes_since("p1", since=10)


def test_lowres_defers_plans_bodies_and_other_specialist_goals(store):
    put(
        store,
        payload={
            "title": "A",
            "instruction": "SECRET_LONG_PLAN" * 2000,
            "tool_calls": ["RAW_TOOL_BODY"],
        },
    )
    store.put_entity(
        "p1",
        "specialist_goal",
        "other",
        {"direction": "PRIVATE_OTHER_GOAL"},
        expected_revision=0,
        actor=Actor("system", "import"),
        event_type="entity.imported",
        idempotency_key="goal",
        owner_id="other",
    )
    result = store.lowres("p1", specialist_id="robin")
    assert result["task_total"] == 1 and result["map_sequence"] == 2
    assert not any(
        value in str(result)
        for value in ("SECRET_LONG_PLAN", "RAW_TOOL_BODY", "PRIVATE_OTHER_GOAL")
    )


def test_delete_preserves_identity_and_history(store):
    put(store)
    put(store, revision=1, deleted=True, event_type="task.deleted")
    assert store.list_entities("p1", entity_type="task")["items"] == []
    assert store.get_entity("p1", "task", "t1", revision=1)["deleted"] is False
    assert len(store.list_entities("p1", include_deleted=True)["items"]) == 1


def test_proposal_summary_quotes_intent_without_changing_original(store):
    put(store)
    row = store.put_entity(
        "p1",
        "task_proposal",
        "draft1",
        {"task_no": "T008", "status": "draft", "plan": {"palette": "ggsci"}},
        expected_revision=0,
        actor=Actor("specialist", "robin"),
        event_type="task.proposal_saved",
        idempotency_key="proposal",
        owner_id="robin",
        intent="Use ggsci",
    )
    assert (
        "original plan is unchanged" in row["summary"]
        and "Requested change: Use ggsci" in row["summary"]
    )
    assert store.get_entity("p1", "task", "t1")["revision"] == 1
