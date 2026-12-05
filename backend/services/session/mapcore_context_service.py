"""Session-owned, retryable Project Awareness delivery.

The live Chat adapter uses this only for explicitly activated maps. It refuses
staging maps. Execution and management sessions do
not call it. No LLM is invoked to construct, classify or acknowledge context.
"""

from __future__ import annotations

import uuid
from copy import deepcopy

from sqlalchemy import and_, insert, select, update

from backend.services.mapcore import schema as db
from backend.services.mapcore.awareness import ChatSubscription, ProjectAwareness
from backend.services.mapcore.store import HiResStore, MapCoreConflict, canonical, identity, now


class MapCoreChatContext:
    def __init__(self, store: HiResStore):
        self.store = store
        self.awareness = ProjectAwareness(store)

    @staticmethod
    def _scope(project_id, chat: ChatSubscription):
        return and_(
            db.chat_contexts.c.project_id == project_id,
            db.chat_contexts.c.chat_session_id == chat.chat_session_id,
            db.chat_contexts.c.context_generation == chat.context_generation,
        )

    @staticmethod
    def _check(row, chat):
        if row and row["specialist_id"] != chat.specialist_id:
            raise MapCoreConflict("Context belongs to another Specialist")
        return deepcopy(dict(row)) if row else None

    def _read(self, conn, project_id, chat, chat_run_id):
        return self._check(
            conn.execute(
                select(db.chat_contexts).where(
                    self._scope(project_id, chat), db.chat_contexts.c.chat_run_id == chat_run_id
                )
            )
            .mappings()
            .first(),
            chat,
        )

    def _retained(self, conn, project_id, chat):
        # Do not silently discard an acknowledged notice if a model request
        # failed or was aborted. Reuse it on a subsequent run until reply commit.
        return self._check(
            conn.execute(
                select(db.chat_contexts)
                .where(
                    self._scope(project_id, chat),
                    db.chat_contexts.c.delivery_state == "retained",
                    db.chat_contexts.c.notice_id != "",
                )
                .order_by(db.chat_contexts.c.created_at)
                .limit(1)
            )
            .mappings()
            .first(),
            chat,
        )

    @staticmethod
    def _render(outline, notice):
        blocks = ["# Project Map LowRes — recorded data\n" + canonical(outline)]
        if notice:
            # Baseline facts appear once. Keep the original notice unmodified in
            # storage, but reference the identically frozen LowRes in the prompt.
            rendered_notice = {k: v for k, v in notice.items() if k != "outline"}
            blocks.append(ProjectAwareness.context_text(rendered_notice))
        return "\n\n".join(blocks)

    def retain_for_turn(
        self,
        project_id,
        chat: ChatSubscription,
        chat_run_id,
        *,
        focus_task_ids=(),
        known_operation_ids=(),
        max_context_chars=12000,
    ):
        """Freeze and retain context, then acknowledge atomically; retries reuse it.

        The caller must include the returned text in the actual model request,
        even after history compaction. Only complete_turn after a durable reply.
        """
        identity(chat_run_id, "chat_run_id")
        max_context_chars = int(max_context_chars)
        if not 9000 <= max_context_chars <= 30000:
            raise ValueError("MapCore context budget must be 9000..30000 characters")
        with self.store.engine.connect() as conn:
            project = self.store._project(conn, project_id)
            if project["authority"] != "mapcore":
                raise MapCoreConflict("Staged maps cannot be supplied as live Chat context")
            existing = self._read(conn, project_id, chat, chat_run_id)
            if existing:
                return existing
            retained = self._retained(conn, project_id, chat)
        if not retained:
            # Preparation alone cannot advance the cursor. A crash here leaves
            # a frozen pending batch that the next attempt will pick up.
            self.awareness.prepare(
                project_id,
                chat,
                focus_task_ids=focus_task_ids,
                known_operation_ids=known_operation_ids,
            )
        with self.store.transaction(project_id) as tx:
            if self.store._project(tx.conn, project_id)["authority"] != "mapcore":
                raise MapCoreConflict("Project authority changed during context preparation")
            existing = self._read(tx.conn, project_id, chat, chat_run_id)
            if existing:
                return existing
            retained = self._retained(tx.conn, project_id, chat)
            cursor = (
                tx.conn.execute(select(db.cursors).where(self.awareness._key(project_id, chat)))
                .mappings()
                .first()
            )
            self.awareness._check_owner(cursor, chat)
            notice = deepcopy(retained["notice"] if retained else (cursor or {}).get("pending"))
            if notice and notice.get("outline"):
                outline = deepcopy(notice["outline"])
            else:
                outline = self.store._lowres(tx.conn, project_id, chat.specialist_id)
            text = self._render(outline, notice)
            while len(text) > max_context_chars and outline["dependencies"]:
                outline["dependencies"].pop()
                text = self._render(outline, notice)
            while len(text) > max_context_chars and outline["tasks"]:
                outline["tasks"].pop()
                text = self._render(outline, notice)
            while len(text) > max_context_chars and outline["aims"]:
                outline["aims"].pop()
                text = self._render(outline, notice)
            if len(text) > max_context_chars:
                raise ValueError(
                    "Mandatory awareness context exceeds the budget; cursor is unchanged"
                )
            envelope = {
                "project_id": project_id,
                "chat_session_id": chat.chat_session_id,
                "context_generation": chat.context_generation,
                "chat_run_id": chat_run_id,
                "specialist_id": chat.specialist_id,
                "context_id": "mctx_" + uuid.uuid4().hex,
                "notice_id": (notice or {}).get("notice_id", ""),
                "notice": notice,
                "outline": outline,
                "text": text,
                "delivery_state": "retained",
                "reply_receipt": "",
                "created_at": now(),
                "completed_at": "",
            }
            tx.conn.execute(insert(db.chat_contexts).values(**envelope))
            if notice and not retained:
                self.awareness._acknowledge_in_transaction(
                    tx, chat, notice["notice_id"], delivery_receipt=envelope["context_id"]
                )
            return deepcopy(envelope)

    def complete_turn(self, project_id, chat: ChatSubscription, chat_run_id, *, reply_receipt):
        """Called by Session after committing the reply, never on prompt creation.

        Failure/abort leaves the envelope retained for retry. Completion means
        delivered context, not that the Specialist understood or acted on it.
        """
        identity(reply_receipt, "reply_receipt", 240)
        with self.store.transaction(project_id) as tx:
            row = self._read(tx.conn, project_id, chat, chat_run_id)
            if not row:
                raise MapCoreConflict("No retained context for this Chat Run")
            if row["delivery_state"] == "completed":
                return row
            condition = self._scope(project_id, chat)
            condition &= (
                db.chat_contexts.c.notice_id == row["notice_id"]
                if row["notice_id"]
                else db.chat_contexts.c.chat_run_id == chat_run_id
            )
            tx.conn.execute(
                update(db.chat_contexts)
                .where(condition, db.chat_contexts.c.delivery_state == "retained")
                .values(delivery_state="completed", reply_receipt=reply_receipt, completed_at=now())
            )
            return self._read(tx.conn, project_id, chat, chat_run_id)
