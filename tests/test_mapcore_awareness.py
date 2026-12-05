import pytest
from sqlalchemy import update
from test_mapcore_store import put
from test_mapcore_store import store as mapcore_store_fixture

from backend.services.mapcore import schema as db
from backend.services.mapcore.awareness import ChatSubscription, ProjectAwareness
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict

store = mapcore_store_fixture


def start(store, name="robin", *, project="p1", generation="1"):
    awareness = ProjectAwareness(store)
    chat = ChatSubscription(f"chat-{name}", name, generation)
    baseline = awareness.prepare(project, chat)
    awareness.acknowledge(project, chat, baseline["notice_id"], delivery_receipt="msg-baseline")
    return awareness, chat


def test_baseline_is_frozen_until_session_delivery(store):
    put(store)
    awareness = ProjectAwareness(store)
    chat = ChatSubscription("chat-robin", "robin")
    baseline = awareness.prepare("p1", chat)
    assert baseline["kind"] == "baseline" and baseline["through_seq"] == 1
    assert awareness.cursor("p1", chat)["acknowledged_through"] == 0
    put(store, "later")
    assert awareness.prepare("p1", chat) == baseline
    awareness.acknowledge("p1", chat, baseline["notice_id"], delivery_receipt="message1")
    delta = awareness.prepare("p1", chat)
    assert [e["seq"] for e in delta["changes"]] == [2]


def test_pending_delta_does_not_absorb_new_changes(store):
    awareness, chat = start(store)
    put(store)
    first = awareness.prepare("p1", chat)
    put(store, "t2")
    assert awareness.prepare("p1", chat) == first
    assert awareness.acknowledge("p1", chat, first["notice_id"], delivery_receipt="msg1") == 1
    assert awareness.acknowledge("p1", chat, first["notice_id"], delivery_receipt="msg1") == 1
    second = awareness.prepare("p1", chat)
    assert [e["seq"] for e in second["changes"]] == [2]


def test_different_chats_never_acknowledge_for_each_other(store):
    awareness, robin = start(store)
    _, cnv = start(store, "cnv")
    put(store)
    notice = awareness.prepare("p1", robin)
    with pytest.raises(MapCoreConflict):
        awareness.acknowledge("p1", cnv, notice["notice_id"], delivery_receipt="wrong")
    awareness.acknowledge("p1", robin, notice["notice_id"], delivery_receipt="robin-msg")
    assert awareness.cursor("p1", cnv)["acknowledged_through"] == 0
    assert len(awareness.prepare("p1", cnv)["changes"]) == 1


def test_execution_and_management_do_not_subscribe():
    for kind in ("execution", "project-execution", "package-manager"):
        with pytest.raises(ValueError):
            ChatSubscription("session", "robin", session_kind=kind)
    with pytest.raises(ValueError):
        ChatSubscription("worker:1:action:project-execution", "robin")


def test_filtering_keeps_cross_specialist_published_results(store):
    awareness, chat = start(store)
    put(
        store,
        "T013",
        owner_id="cnv",
        actor=Actor("specialist", "cnv", execution_run_id="run-cnv"),
        payload={"title": "New CNV results", "status": "completed"},
        event_type="task.completed",
    )
    store.put_entity(
        "p1",
        "specialist_goal",
        "cnv",
        {"direction": "Private focus"},
        expected_revision=0,
        actor=Actor("specialist", "cnv"),
        event_type="specialist.goals_changed",
        idempotency_key="private-goal",
        owner_id="cnv",
    )
    notice = awareness.prepare("p1", chat)
    assert len(notice["changes"]) == 1 and notice["changes"][0]["entity_id"] == "T013"
    assert notice["through_seq"] == 2


def test_self_suppression_requires_a_received_receipt_not_shared_identity(store):
    awareness, chat = start(store)
    put(store, "own", operation_id="seen-operation")
    put(
        store,
        "execution",
        actor=Actor("specialist", "robin", execution_run_id="run1"),
        operation_id="same-specialist",
        event_type="task.completed",
        payload={"status": "completed"},
    )
    notice = awareness.prepare(
        "p1", chat, known_operation_ids=("seen-operation", "same-specialist")
    )
    assert [c["entity_id"] for c in notice["changes"]] == ["execution"]


def test_owned_input_move_is_notified_through_dependency(store):
    put(store, "source", owner_id="cnv")
    put(store, "target", owner_id="robin")
    store.put_entity(
        "p1",
        "dependency",
        "dep",
        {"producer_id": "source", "consumer_id": "target"},
        expected_revision=0,
        actor=Actor("system", "resolver"),
        event_type="dependency.updated",
        idempotency_key="dep",
    )
    awareness, chat = start(store)
    store.put_entity(
        "p1",
        "artifact",
        "file",
        {"path": "new/path.csv"},
        expected_revision=0,
        actor=Actor("human", "user"),
        event_type="artifact.moved",
        idempotency_key="move",
        related_task_ids=["source"],
    )
    assert awareness.prepare("p1", chat)["changes"][0]["event_type"] == "artifact.moved"


def test_pagination_and_budget_never_skip_unnotified_changes(store):
    awareness, chat = start(store)
    for i in range(30):
        put(store, str(i), payload={"title": "a" * 120})
    received = []
    while (notice := awareness.prepare("p1", chat, page_size=8, max_notice_chars=1800)) is not None:
        received.extend(c["seq"] for c in notice["changes"])
        assert len(str(notice)) < 2300
        awareness.acknowledge(
            "p1", chat, notice["notice_id"], delivery_receipt="msg-" + notice["notice_id"]
        )
    assert received == list(range(1, 31))


def test_reset_gets_new_baseline_and_old_receipt_cannot_advance_it(store):
    awareness, old = start(store)
    put(store)
    pending = awareness.prepare("p1", old)
    new = ChatSubscription(old.chat_session_id, "robin", "reset2")
    baseline = awareness.prepare("p1", new)
    with pytest.raises(MapCoreConflict):
        awareness.acknowledge("p1", new, pending["notice_id"], delivery_receipt="old-msg")
    assert baseline["kind"] == "baseline" and baseline["through_seq"] == 1


def test_pruned_history_requires_resnapshot_not_false_exact_delta(store):
    awareness, chat = start(store)
    put(store)
    with store.engine.begin() as conn:
        conn.execute(
            update(db.projects).where(db.projects.c.project_id == "p1").values(retained_after=1)
        )
    assert store.changes_since("p1")["history_gap"] is True
    notice = awareness.prepare("p1", chat)
    assert notice["history_gap"] and notice["kind"] == "resync" and "outline" in notice


def test_unknown_or_mismatched_delivery_cannot_advance(store):
    awareness, chat = start(store)
    put(store)
    notice = awareness.prepare("p1", chat)
    with pytest.raises(ValueError):
        awareness.acknowledge("p1", chat, notice["notice_id"], delivery_receipt="")
    with pytest.raises(MapCoreConflict):
        awareness.acknowledge(
            "p1",
            ChatSubscription(chat.chat_session_id, "impostor"),
            notice["notice_id"],
            delivery_receipt="msg",
        )
    assert awareness.cursor("p1", chat)["acknowledged_through"] == 0


def test_oversized_single_notice_still_makes_progress(store):
    chat = ChatSubscription("c" * 240, "s" * 200, context_generation="g" * 120)
    awareness = ProjectAwareness(store)
    baseline = awareness.prepare("p1", chat)
    awareness.acknowledge("p1", chat, baseline["notice_id"], delivery_receipt="baseline")
    put(
        store,
        "t" * 200,
        display_id="T001",
        actor=Actor("specialist", "a" * 200),
        payload={"title": "title" * 100},
        intent="intent" * 100,
    )
    notice = awareness.prepare("p1", chat, max_notice_chars=1800)
    assert notice["through_seq"] == 1 and len(notice["changes"]) == 1
