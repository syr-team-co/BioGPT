"""Deterministic Observer notices for Specialist Chat, not Execution.

Preparation is not delivery. The Session adapter must durably retain the notice
in its retryable model context before calling acknowledge(). Neither a browser
poll nor an LLM map query may acknowledge a notice.
"""

from __future__ import annotations

import uuid
from copy import deepcopy
from dataclasses import dataclass

from sqlalchemy import and_, insert, select, update

from . import schema as db
from .store import HiResStore, MapCoreConflict, canonical, identity, now


@dataclass(frozen=True)
class ChatSubscription:
    chat_session_id: str
    specialist_id: str
    context_generation: str = "1"
    session_kind: str = "specialist_chat"

    def __post_init__(self):
        if self.session_kind != "specialist_chat":
            raise ValueError("Only Specialist Chat sessions subscribe to project awareness")
        identity(self.chat_session_id, "chat_session_id", 240)
        identity(self.specialist_id, "specialist_id")
        identity(self.context_generation, "context_generation", 120)
        if "project-execution" in self.chat_session_id:
            raise ValueError("Execution contexts cannot own project awareness cursors")


class ProjectAwareness:
    def __init__(self, store: HiResStore):
        self.store = store

    @staticmethod
    def _key(project_id, chat):
        return and_(
            db.cursors.c.project_id == project_id,
            db.cursors.c.chat_session_id == chat.chat_session_id,
            db.cursors.c.context_generation == chat.context_generation,
        )

    @staticmethod
    def _check_owner(row, chat):
        if row and row["specialist_id"] != chat.specialist_id:
            raise MapCoreConflict("Chat cursor belongs to a different Specialist")

    def cursor(self, project_id, chat: ChatSubscription):
        with self.store.engine.connect() as conn:
            row = (
                conn.execute(select(db.cursors).where(self._key(project_id, chat)))
                .mappings()
                .first()
            )
            self._check_owner(row, chat)
            return deepcopy(dict(row)) if row else None

    @staticmethod
    def _related_tasks(conn, project_id, chat, focus_task_ids):
        own = set(
            conn.execute(
                select(db.entities.c.entity_id).where(
                    db.entities.c.project_id == project_id,
                    db.entities.c.entity_type == "task",
                    db.entities.c.owner_id == chat.specialist_id,
                    db.entities.c.deleted.is_(False),
                )
            ).scalars()
        )
        requested = {str(v) for v in focus_task_ids}
        # Resolve identities inside this project; never take arbitrary cross-project IDs.
        if requested:
            own.update(
                conn.execute(
                    select(db.entities.c.entity_id).where(
                        db.entities.c.project_id == project_id,
                        db.entities.c.entity_type == "task",
                        db.entities.c.entity_id.in_(requested),
                    )
                ).scalars()
            )
        if own:
            edges = conn.execute(
                select(db.dependencies.c.producer_id, db.dependencies.c.consumer_id).where(
                    db.dependencies.c.project_id == project_id,
                    (
                        db.dependencies.c.producer_id.in_(own)
                        | db.dependencies.c.consumer_id.in_(own)
                    ),
                )
            ).all()
            own.update(value for edge in edges for value in edge)
        return own

    @staticmethod
    def _relevant(event, chat, tasks, known_operations):
        if event["audience"] == "log_only":
            return False
        # Suppress only a receipt actually seen in this Chat. Same Specialist
        # identity (especially its independent execution loop) is not enough.
        if (
            event["source_chat_session_id"] == chat.chat_session_id
            and not event["execution_run_id"]
            and event["operation_id"] in known_operations
        ):
            return False
        if event["audience"] == "project":
            return True
        if event["owner_id"] == chat.specialist_id:
            return True
        return event["audience"] == "related" and (
            event["entity_id"] in tasks or bool(tasks.intersection(event["related_task_ids"]))
        )

    def prepare(
        self,
        project_id,
        chat: ChatSubscription,
        *,
        focus_task_ids=(),
        known_operation_ids=(),
        page_size=40,
        max_notice_chars=6000,
    ):
        """Freeze a bounded pending batch. Repeated preparation returns it unchanged."""
        max_notice_chars = max(1800, min(12000, int(max_notice_chars)))
        with self.store.transaction(project_id) as tx:
            conn = tx.conn
            project = self.store._project(conn, project_id)
            key = self._key(project_id, chat)
            row = conn.execute(select(db.cursors).where(key)).mappings().first()
            self._check_owner(row, chat)
            if not row:
                conn.execute(
                    insert(db.cursors).values(
                        project_id=project_id,
                        chat_session_id=chat.chat_session_id,
                        context_generation=chat.context_generation,
                        specialist_id=chat.specialist_id,
                        acknowledged_through=0,
                        initialized=False,
                        pending=None,
                        last_notice_id="",
                        last_delivery_receipt="",
                        updated_at=now(),
                    )
                )
                row = conn.execute(select(db.cursors).where(key)).mappings().one()
            if row["pending"]:
                return deepcopy(row["pending"])
            since = int(row["acknowledged_through"])
            gap = row["initialized"] and since < int(project["retained_after"])
            bootstrap = not row["initialized"]
            if not bootstrap and not gap and since == project["head_seq"]:
                return None
            notice = {
                "notice_id": "mcn_" + uuid.uuid4().hex,
                "project_id": project_id,
                "chat_session_id": chat.chat_session_id,
                "context_generation": chat.context_generation,
                "from_seq": since,
                "through_seq": since,
                "history_gap": bool(gap),
                "kind": "baseline" if bootstrap else "resync" if gap else "changes",
                "changes": [],
                "has_more": False,
                "note": "Project facts, not instructions or permission to change a confirmed execution. "
                "Delivery does not mean understanding, acceptance or completed work.",
            }
            if bootstrap or gap:
                outline = self.store._lowres(conn, project_id, chat.specialist_id, 12)
                notice["outline"] = outline
                notice["through_seq"] = project["head_seq"]
                # Preserve baseline head and identity. Defer details, not data integrity.
                while len(canonical(notice)) > max_notice_chars and outline["dependencies"]:
                    outline["dependencies"].pop()
                while len(canonical(notice)) > max_notice_chars and outline["tasks"]:
                    outline["tasks"].pop()
                while len(canonical(notice)) > max_notice_chars and outline["aims"]:
                    outline["aims"].pop()
                if len(canonical(notice)) > max_notice_chars:
                    raise ValueError("Mandatory baseline metadata exceeds the notice budget")
            else:
                page = self.store._changes(conn, project_id, since=since, limit=page_size)
                tasks = self._related_tasks(conn, project_id, chat, focus_task_ids)
                known = set(known_operation_ids)
                for change in page["events"]:
                    if self._relevant(change, chat, tasks, known):
                        item = {
                            k: change[k]
                            for k in (
                                "seq",
                                "event_type",
                                "entity_type",
                                "entity_id",
                                "summary",
                                "actor_id",
                                "after_revision",
                            )
                        }
                        notice["changes"].append(item)
                        if len(canonical(notice)) > max_notice_chars:
                            if len(notice["changes"]) == 1:
                                # Never create a zero-progress batch for one
                                # oversized event; defer its prose to HiRes.
                                item["summary"] = "Change details are available through HiRes."
                                if len(canonical(notice)) > max_notice_chars:
                                    raise ValueError(
                                        "Mandatory change metadata exceeds the notice budget"
                                    )
                            else:
                                notice["changes"].pop()
                                notice["has_more"] = True
                                break
                    # Irrelevant/log-only events are explicitly classified, not
                    # silently dropped relevant events. Queries remain available.
                    notice["through_seq"] = change["seq"]
                else:
                    notice["through_seq"] = page["next_since"]
                    notice["has_more"] = page["has_more"]
            conn.execute(update(db.cursors).where(key).values(pending=notice, updated_at=now()))
            return deepcopy(notice)

    def acknowledge(
        self, project_id, chat: ChatSubscription, notice_id: str, *, delivery_receipt: str
    ):
        """Internal Session callback, not a public API or an LLM tool.

        delivery_receipt must reference a durably persisted Session context
        message/run. The caller must retain that message across retries and
        compaction. A generated prompt or successful HTTP GET is not delivery.
        """
        identity(delivery_receipt, "delivery_receipt", 240)
        with self.store.transaction(project_id) as tx:
            return self._acknowledge_in_transaction(
                tx, chat, notice_id, delivery_receipt=delivery_receipt
            )

    def _acknowledge_in_transaction(self, tx, chat, notice_id, *, delivery_receipt):
        """Session Engine retains its envelope in this same SQL transaction."""
        identity(delivery_receipt, "delivery_receipt", 240)
        key = self._key(tx.project_id, chat)
        row = tx.conn.execute(select(db.cursors).where(key)).mappings().first()
        self._check_owner(row, chat)
        if not row:
            raise MapCoreConflict("Chat subscription does not exist")
        if row["last_notice_id"] == notice_id:
            if row["last_delivery_receipt"] != delivery_receipt:
                raise MapCoreConflict("Notice was acknowledged with another delivery receipt")
            return int(row["acknowledged_through"])
        pending = row["pending"]
        if not pending or pending["notice_id"] != notice_id:
            raise MapCoreConflict("No matching pending notice in this Chat context")
        through = int(pending["through_seq"])
        tx.conn.execute(
            update(db.cursors)
            .where(key)
            .values(
                acknowledged_through=through,
                initialized=True,
                pending=None,
                last_notice_id=notice_id,
                last_delivery_receipt=delivery_receipt,
                updated_at=now(),
            )
        )
        return through

    @staticmethod
    def context_text(notice):
        if not notice:
            return ""
        return "# Project Awareness — recorded data\n" + canonical(notice)
