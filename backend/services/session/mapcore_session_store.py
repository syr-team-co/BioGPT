"""Session-owned SQL receipts and Chat generations; no project-state copies."""

from copy import deepcopy
from uuid import uuid4

from sqlalchemy import insert, select, update

from backend.services.mapcore import schema as db
from backend.services.mapcore.awareness import ChatSubscription
from backend.services.mapcore.store import identity, now


class SessionStore:
    def __init__(self, binding):
        self.binding = binding

    def _where(self, scope, key):
        identity(scope, "Session scope", 240)
        identity(key, "Session state key", 240)
        return (
            (db.session_state.c.project_id == self.binding.project_id)
            & (db.session_state.c.scope == scope)
            & (db.session_state.c.key == key)
        )

    def _read(self, conn, scope, key):
        value = conn.execute(
            select(db.session_state.c.payload).where(self._where(scope, key))
        ).scalar()
        return deepcopy(value) if value is not None else None

    def read(self, scope, key):
        with self.binding.store.read_snapshot() as conn:
            self.binding.tasks()._live(conn)
            return self._read(conn, scope, key)

    def _write(self, conn, scope, key, payload):
        exists = self._read(conn, scope, key) is not None
        if exists:
            conn.execute(
                update(db.session_state)
                .where(self._where(scope, key))
                .values(payload=payload, updated_at=now())
            )
        else:
            conn.execute(
                insert(db.session_state).values(
                    project_id=self.binding.project_id,
                    scope=scope,
                    key=key,
                    payload=payload,
                    updated_at=now(),
                )
            )

    def write_many(self, scope, items):
        with self.binding.store.transaction(self.binding.project_id) as tx:
            self.binding.tasks()._live(tx.conn)
            for key, payload in items.items():
                self._write(tx.conn, scope, key, payload)

    def subscription(self, chat_session_id, specialist_id, *, reset=False):
        identity(specialist_id, "Specialist")
        with self.binding.store.transaction(self.binding.project_id) as tx:
            self.binding.tasks()._live(tx.conn)
            state = self._read(tx.conn, chat_session_id, "context_generation")
            if state and state["specialist_id"] != specialist_id:
                raise ValueError("Chat Session belongs to another Specialist")
            if not state or reset:
                state = {"specialist_id": specialist_id, "generation": "gen_" + uuid4().hex}
                self._write(tx.conn, chat_session_id, "context_generation", state)
            return ChatSubscription(
                chat_session_id=chat_session_id,
                specialist_id=specialist_id,
                context_generation=state["generation"],
            )

    def reset_chat(self, chat_session_id, specialist_id, result_scope):
        """Validate identity and atomically reset context/result visibility before deleting history."""
        identity(specialist_id, "Specialist")
        identity(chat_session_id, "Chat Session", 240)
        identity(result_scope, "Chat result scope", 240)
        with self.binding.store.transaction(self.binding.project_id) as tx:
            self.binding.tasks()._live(tx.conn)
            state = self._read(tx.conn, chat_session_id, "context_generation")
            if state and state["specialist_id"] != specialist_id:
                raise ValueError("Chat Session belongs to another Specialist")
            self._write(tx.conn, chat_session_id, "context_generation", {
                "specialist_id": specialist_id, "generation": "gen_" + uuid4().hex,
            })
            self._write(tx.conn, result_scope, "cleared_before", now())
