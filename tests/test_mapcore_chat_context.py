from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, update
from test_mapcore_store import put
from test_mapcore_store import store as mapcore_store_fixture

from backend.services.mapcore import schema as db
from backend.services.mapcore.awareness import ChatSubscription
from backend.services.mapcore.store import MapCoreConflict
from backend.services.session.mapcore_context_service import MapCoreChatContext

store = mapcore_store_fixture


@pytest.fixture
def chat_context(store):
    # Test-only activation. No production activation API exists until every
    # business writer uses HiRes and legacy writers are fenced off.
    with store.engine.begin() as conn:
        conn.execute(
            update(db.projects).where(db.projects.c.project_id == "p1").values(authority="mapcore")
        )
    return MapCoreChatContext(store), ChatSubscription("chat-robin", "robin")


def test_staged_snapshot_never_becomes_model_context(store):
    context = MapCoreChatContext(store)
    with pytest.raises(MapCoreConflict, match="Staged"):
        context.retain_for_turn("p1", ChatSubscription("chat-robin", "robin"), "run1")
    with store.engine.connect() as conn:
        assert conn.execute(select(db.cursors)).first() is None


def test_delivery_is_durable_and_same_turn_retries_are_frozen(store, chat_context):
    context, chat = chat_context
    put(store)
    first = context.retain_for_turn("p1", chat, "run1")
    assert context.awareness.cursor("p1", chat)["last_delivery_receipt"] == first["context_id"]
    put(store, "later")
    assert context.retain_for_turn("p1", chat, "run1") == first
    assert first["text"].count('"overall_goal"') == 1


def test_cursor_failure_rolls_back_session_context(store, chat_context, monkeypatch):
    context, chat = chat_context

    def fail(*args, **kwargs):
        raise RuntimeError("ack failed")

    monkeypatch.setattr(context.awareness, "_acknowledge_in_transaction", fail)
    with pytest.raises(RuntimeError):
        context.retain_for_turn("p1", chat, "run1")
    with store.engine.connect() as conn:
        assert conn.execute(select(db.chat_contexts)).first() is None
    cursor = context.awareness.cursor("p1", chat)
    assert not cursor["initialized"] and cursor["pending"]


def test_failed_provider_does_not_lose_acknowledged_notice(store, chat_context):
    context, chat = chat_context
    put(store)
    first = context.retain_for_turn("p1", chat, "failed-run")
    put(store, "later")
    # No complete_turn callback: model failed or user aborted.
    second = context.retain_for_turn("p1", chat, "retry-run")
    assert second["notice"] == first["notice"]
    assert context.awareness.cursor("p1", chat)["acknowledged_through"] == 1
    context.complete_turn("p1", chat, "retry-run", reply_receipt="reply2")
    third = context.retain_for_turn("p1", chat, "next-run")
    assert [e["entity_id"] for e in third["notice"]["changes"]] == ["later"]
    assert context.awareness.cursor("p1", chat)["acknowledged_through"] == 2


def test_parallel_retry_retains_one_envelope(store, chat_context):
    context, chat = chat_context
    put(store)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda _: context.retain_for_turn("p1", chat, "run1"), range(3)))
    assert len({r["context_id"] for r in rows}) == 1
    with store.engine.connect() as conn:
        assert len(conn.execute(select(db.chat_contexts)).all()) == 1


def test_reset_context_gets_new_baseline_not_old_pending_data(store, chat_context):
    context, chat = chat_context
    first = context.retain_for_turn("p1", chat, "run1")
    put(store)
    reset = ChatSubscription(chat.chat_session_id, chat.specialist_id, context_generation="reset-2")
    second = context.retain_for_turn("p1", reset, "run2")
    assert second["notice"]["kind"] == "baseline" and second["notice"]["through_seq"] == 1
    assert first["notice_id"] != second["notice_id"]
    assert context.awareness.cursor("p1", chat)["acknowledged_through"] == 0


def test_context_budget_and_unknown_reply_do_not_ack(store, chat_context):
    context, chat = chat_context
    for index in range(30):
        put(
            store,
            f"task{index}",
            payload={"title": "Long title " * 100, "instruction": "BODY" * 2000},
        )
    row = context.retain_for_turn("p1", chat, "run1", max_context_chars=9000)
    assert len(row["text"]) <= 9000 and "BODY" not in row["text"]
    assert row["outline"]["task_total"] == 30
    with pytest.raises(MapCoreConflict):
        context.complete_turn("p1", chat, "unknown", reply_receipt="forged")


def test_reply_receipt_is_scoped_to_chat_and_generation(store, chat_context):
    context, chat = chat_context
    context.retain_for_turn("p1", chat, "run1")
    with pytest.raises(MapCoreConflict):
        context.complete_turn(
            "p1", ChatSubscription("other-chat", "robin"), "run1", reply_receipt="other"
        )
