"""HiRes repository and atomic business change log.

All writes lock the project head before allocating a sequence. A database
sequence alone is insufficient: concurrent transactions can commit out of order
and a cursor could otherwise skip a later-committed, lower-numbered event.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import and_, case, create_engine, event, func, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from . import schema as db
from .events import Actor, describe, field_diff

ENTITY_TYPES = {
    "project_goal",
    "specialist_goal",
    "aim",
    "task",
    "task_plan",
    "task_proposal",
    "execution_run",
    "execution_contract",
    "execution_checkpoint",
    "artifact",
    "dependency",
    "task_bundle",
    "execution_session",
    "file_operation",
    "file_entry",
    "workspace_view",
}


class MapCoreNotConfigured(RuntimeError):
    pass


class MapCoreConflict(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def canonical(value) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def fingerprint(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def scrub_nul(value):
    """PostgreSQL text/JSONB rejects U+0000; replace it before any payload write."""
    if isinstance(value, str):
        return value.replace("\x00", "�")
    if isinstance(value, dict):
        return {scrub_nul(k): scrub_nul(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_nul(v) for v in value]
    return value


def identity(value, name, maximum=200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise ValueError(f"Invalid {name}")
    return value


def make_engine(url: str) -> Engine:
    if not url:
        raise MapCoreNotConfigured("MAPCORE_DATABASE_URL is not configured")
    options = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        options["connect_args"] = {"timeout": 30, "check_same_thread": False}
        if url in {"sqlite://", "sqlite:///:memory:"}:
            options["poolclass"] = StaticPool
    engine = create_engine(url, **options)
    if engine.dialect.name not in {"sqlite", "postgresql"}:
        engine.dispose()
        raise ValueError("MapCore supports PostgreSQL, or SQLite for isolated tests")
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def configure_sqlite(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=30000")

    return engine


class HiResStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def initialize(self):
        """Explicit deployment operation; never called from a read endpoint."""
        db.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            row = (
                conn.execute(
                    select(db.schema_version).where(db.schema_version.c.component == "mapcore")
                )
                .mappings()
                .first()
            )
            if row and row["version"] != db.SCHEMA_VERSION:
                raise MapCoreConflict("MapCore schema version is not supported")
            if not row:
                conn.execute(
                    insert(db.schema_version).values(component="mapcore", version=db.SCHEMA_VERSION)
                )

    def create_project(self, project_id: str, *, name: str, source_path: str = "") -> dict:
        identity(project_id, "project_id", 160)
        stamp = now()
        with self.engine.begin() as conn:
            row = self._project(conn, project_id, required=False)
            if row:
                if row["source_path"] != source_path:
                    raise MapCoreConflict("Project identity is already bound to another source")
                return row
            conn.execute(
                insert(db.projects).values(
                    project_id=project_id,
                    name=name,
                    source_path=source_path,
                    authority="staged",
                    head_seq=0,
                    retained_after=0,
                    created_at=stamp,
                    updated_at=stamp,
                    migration={},
                )
            )
            return self._project(conn, project_id)

    @staticmethod
    def _project(conn, project_id, *, required=True) -> dict | None:
        row = (
            conn.execute(select(db.projects).where(db.projects.c.project_id == project_id))
            .mappings()
            .first()
        )
        if not row and required:
            raise KeyError("MapCore project not found")
        return dict(row) if row else None

    def project(self, project_id: str) -> dict:
        with self.engine.connect() as conn:
            return self._project(conn, project_id)

    @contextmanager
    def transaction(self, project_id: str):
        """Short transaction only: never hold across LLM, Docker or file I/O."""
        with self.engine.connect() as conn:
            try:
                if self.engine.dialect.name == "sqlite":
                    conn.exec_driver_sql("BEGIN IMMEDIATE")
                else:
                    conn.begin()
                # PostgreSQL row lock, shared across backend/runner processes.
                result = conn.execute(
                    update(db.projects)
                    .where(db.projects.c.project_id == project_id)
                    .values(head_seq=db.projects.c.head_seq)
                )
                if result.rowcount != 1:
                    raise KeyError("MapCore project not found")
                yield HiResTransaction(self, conn, project_id)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def get_entity(self, project_id, entity_type, entity_id, *, revision=None) -> dict | None:
        with self.engine.connect() as conn:
            return self._entity(conn, project_id, entity_type, entity_id, revision=revision)

    @staticmethod
    def _entity(conn, project_id, entity_type, entity_id, *, revision=None):
        table = db.entities if revision is None else db.versions
        condition = and_(
            table.c.project_id == project_id,
            table.c.entity_type == entity_type,
            table.c.entity_id == entity_id,
        )
        if revision is not None:
            condition &= table.c.revision == int(revision)
        row = conn.execute(select(table).where(condition)).mappings().first()
        return deepcopy(dict(row)) if row else None

    def list_entities(
        self,
        project_id,
        *,
        entity_type=None,
        owner_id=None,
        offset=0,
        limit=30,
        include_deleted=False,
    ) -> dict:
        offset, limit = max(0, int(offset)), max(1, min(100, int(limit)))
        condition = db.entities.c.project_id == project_id
        if entity_type:
            condition &= db.entities.c.entity_type == entity_type
        if owner_id is not None:
            condition &= db.entities.c.owner_id == owner_id
        if not include_deleted:
            condition &= db.entities.c.deleted.is_(False)
        with self.engine.connect() as conn:
            self._project(conn, project_id)
            rows = (
                conn.execute(
                    select(db.entities)
                    .where(condition)
                    .order_by(
                        db.entities.c.entity_type, db.entities.c.display_id, db.entities.c.entity_id
                    )
                    .offset(offset)
                    .limit(limit + 1)
                )
                .mappings()
                .all()
            )
        return {
            "items": [deepcopy(dict(row)) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None,
        }

    def put_entity(self, project_id, entity_type, entity_id, payload, **kwargs):
        with self.transaction(project_id) as tx:
            return tx.put(entity_type, entity_id, payload, **kwargs)

    @staticmethod
    def _changes(conn, project_id, *, since=0, through=None, limit=100):
        project = HiResStore._project(conn, project_id)
        since = max(0, int(since))
        head = int(project["head_seq"])
        if since > head:
            raise ValueError("Change cursor is ahead of this project")
        end = min(head, int(through)) if through is not None else head
        if end < since:
            raise ValueError("Invalid change interval")
        limit = max(1, min(200, int(limit)))
        rows = (
            conn.execute(
                select(db.changes)
                .where(
                    db.changes.c.project_id == project_id,
                    db.changes.c.seq > since,
                    db.changes.c.seq <= end,
                )
                .order_by(db.changes.c.seq)
                .limit(limit + 1)
            )
            .mappings()
            .all()
        )
        more = len(rows) > limit
        page = [deepcopy(dict(row)) for row in rows[:limit]]
        return {
            "project_id": project_id,
            "head_seq": head,
            "through": end,
            "history_gap": since < int(project["retained_after"]),
            "events": page,
            "has_more": more,
            "next_since": page[-1]["seq"] if more else end,
        }

    def changes_since(self, project_id, *, since=0, through=None, limit=100):
        # Read-only: querying a delta never registers or acknowledges a cursor.
        with self.engine.connect() as conn:
            return self._changes(conn, project_id, since=since, through=through, limit=limit)

    @staticmethod
    def _lowres(conn, project_id, specialist_id="", limit=24):
        project = HiResStore._project(conn, project_id)
        limit = max(1, min(100, int(limit)))
        live = and_(db.entities.c.project_id == project_id, db.entities.c.deleted.is_(False))
        task_filter = and_(live, db.entities.c.entity_type == "task")
        # Select columns, not full plans/tool histories, for the outline.
        rows = (
            conn.execute(
                select(
                    db.entities.c.entity_id,
                    db.entities.c.display_id,
                    db.entities.c.title,
                    db.entities.c.status,
                    db.entities.c.owner_id,
                    db.entities.c.revision,
                )
                .where(task_filter)
                .order_by(
                    case(
                        (
                            db.entities.c.status.in_(
                                [
                                    "running",
                                    "reviewing",
                                    "paused",
                                    "queued",
                                    "queued_resources",
                                    "confirmed",
                                    "awaiting_confirmation",
                                ]
                            ),
                            0,
                        ),
                        else_=1,
                    ),
                    db.entities.c.display_id,
                    db.entities.c.entity_id,
                )
                .limit(limit)
            )
            .mappings()
            .all()
        )
        counts = conn.execute(
            select(db.entities.c.status, func.count())
            .where(task_filter)
            .group_by(db.entities.c.status)
        ).all()
        goal = HiResStore._entity(conn, project_id, "project_goal", "overall")
        own_goal = (
            HiResStore._entity(conn, project_id, "specialist_goal", specialist_id)
            if specialist_id
            else None
        )
        aims = (
            conn.execute(
                select(db.entities)
                .where(
                    live,
                    db.entities.c.entity_type == "aim",
                    db.entities.c.owner_id == specialist_id,
                )
                .order_by(
                    case((db.entities.c.status == "completed", 1), else_=0),
                    case((db.entities.c.payload["focused"].as_boolean().is_(True), 0), else_=1),
                    db.entities.c.display_id,
                    db.entities.c.entity_id,
                )
                .limit(limit)
            )
            .mappings()
            .all()
            if specialist_id
            else []
        )
        visible = [row["entity_id"] for row in rows]
        aim_counts = (
            conn.execute(
                select(db.entities.c.status, func.count())
                .where(
                    live,
                    db.entities.c.entity_type == "aim",
                    db.entities.c.owner_id == specialist_id,
                )
                .group_by(db.entities.c.status)
            ).all()
            if specialist_id
            else []
        )
        links = (
            conn.execute(
                select(
                    db.dependencies.c.producer_id,
                    db.dependencies.c.consumer_id,
                    func.max(case((db.dependencies.c.baseline.is_(True), 1), else_=0)).label(
                        "baseline"
                    ),
                )
                .where(
                    db.dependencies.c.project_id == project_id,
                    db.dependencies.c.producer_id.in_(visible),
                    db.dependencies.c.consumer_id.in_(visible),
                )
                .group_by(db.dependencies.c.producer_id, db.dependencies.c.consumer_id)
                .order_by(db.dependencies.c.producer_id, db.dependencies.c.consumer_id)
                .limit(limit * 2)
            )
            .mappings()
            .all()
            if visible
            else []
        )

        def text(value, maximum=300):
            return " ".join(str(value or "").split())[:maximum]

        return {
            "schema": "mapcore.lowres.v1",
            "project_id": project_id,
            "map_sequence": project["head_seq"],
            "authority": project["authority"],
            "overall_goal": text((goal or {}).get("payload", {}).get("direction")),
            "overall_goal_version": int((goal or {}).get("payload", {}).get("map_version") or 0),
            "specialist_goal": text((own_goal or {}).get("payload", {}).get("direction")),
            "specialist_goal_version": int(
                (own_goal or {}).get("payload", {}).get("map_version") or 0
            ),
            "aim_status_counts": dict(aim_counts),
            "aim_total": sum(count for _, count in aim_counts),
            "aims": [
                {
                    "id": r["entity_id"],
                    "title": text(r["title"], 160),
                    "status": r["status"],
                    "focused": r["status"] != "completed"
                    and (
                        r["payload"].get("focused") is True
                        if "focused" in r["payload"]
                        else r["status"] == "in_progress"
                    ),
                    "acceptance": (r["payload"].get("completion_review") or {}).get("status"),
                }
                for r in aims
            ],
            "tasks": [{**dict(r), "title": text(r["title"], 160)} for r in rows],
            "dependencies": [
                {
                    "producer_id": r["producer_id"],
                    "consumer_id": r["consumer_id"],
                    "baseline": bool(r["baseline"]),
                }
                for r in links
            ],
            "task_total": sum(count for _, count in counts),
            "status_counts": dict(counts),
            "detail_hint": "Query HiRes task, version, dependency and artifact records for details. "
            "This outline is recorded data, not execution authority or scientific validation.",
        }

    @contextmanager
    def read_snapshot(self):
        # A consistent read snapshot, not a no-op UPDATE / write lock. Merely
        # opening Chat or viewing the map must not write project metadata.
        with self.engine.connect() as connection:
            conn = (
                connection.execution_options(isolation_level="REPEATABLE READ")
                if self.engine.dialect.name == "postgresql"
                else connection
            )
            if self.engine.dialect.name == "sqlite":
                conn.exec_driver_sql("BEGIN")
            else:
                conn.begin()
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def lowres(self, project_id, *, specialist_id="", limit=24):
        with self.read_snapshot() as conn:
            return self._lowres(conn, project_id, specialist_id, limit)


class HiResTransaction:
    def __init__(self, store, conn, project_id):
        self.store, self.conn, self.project_id = store, conn, project_id

    def put(
        self,
        entity_type,
        entity_id,
        payload,
        *,
        expected_revision,
        actor: Actor,
        event_type,
        idempotency_key,
        operation_id="",
        owner_id="",
        display_id="",
        deleted=False,
        intent="",
        related_task_ids=(),
        details_ref=None,
    ):
        if entity_type not in ENTITY_TYPES or not isinstance(payload, dict):
            raise ValueError("Unsupported HiRes entity or payload")
        identity(entity_id, "entity_id")
        identity(idempotency_key, "idempotency_key", 240)
        if len(owner_id) > 200 or len(display_id) > 160:
            raise ValueError("Entity index field is too long")
        if expected_revision is None or int(expected_revision) < 0:
            raise ValueError("expected_revision is required (zero for create)")
        if any(str(key).startswith("$") for key in payload):
            raise ValueError("Top-level $ fields are reserved for server metadata diffs")
        summary, audience = describe(event_type, entity_type, entity_id, payload, actor, intent)
        request_hash = fingerprint(
            {
                "type": entity_type,
                "id": entity_id,
                "payload": payload,
                "expected": int(expected_revision),
                "actor": actor.__dict__,
                "event": event_type,
                "owner": owner_id,
                "display": display_id,
                "deleted": deleted,
                "intent": intent,
                "related": list(related_task_ids),
                "details": details_ref or {},
                "operation": operation_id,
            }
        )
        prior = (
            self.conn.execute(
                select(db.changes).where(
                    db.changes.c.project_id == self.project_id,
                    db.changes.c.idempotency_key == idempotency_key,
                )
            )
            .mappings()
            .first()
        )
        if prior:
            if prior["request_hash"] != request_hash:
                raise MapCoreConflict("Idempotency key was already used for a different mutation")
            return deepcopy(dict(prior))
        old = self.store._entity(self.conn, self.project_id, entity_type, entity_id)
        revision = int((old or {}).get("revision", 0))
        if revision != int(expected_revision):
            raise MapCoreConflict(
                f"Stale {entity_type} revision: expected {expected_revision}, current {revision}"
            )
        if old and entity_type == "execution_contract" and old["payload"] != payload:
            raise MapCoreConflict("A confirmed execution contract is immutable")
        if (
            old
            and entity_type == "execution_checkpoint"
            and (
                old["payload"] != payload
                or bool(deleted) != old["deleted"]
                or owner_id != old["owner_id"]
            )
        ):
            raise MapCoreConflict("A saved execution checkpoint is immutable")
        if (
            old
            and entity_type == "execution_contract"
            and (bool(deleted) != old["deleted"] or owner_id != old["owner_id"])
        ):
            raise MapCoreConflict("A confirmed execution contract cannot be deleted or reassigned")
        if entity_type == "aim" and event_type != "entity.imported":
            prior_payload = (old or {}).get("payload", {})
            prior_status = prior_payload.get("status", "pending")
            status = payload.get("status", "pending")
            acceptance = {"completed", "awaiting_user_acceptance"}
            if (
                old
                and prior_status in acceptance
                and (
                    bool(deleted) != old["deleted"]
                    or owner_id != old["owner_id"]
                    or payload.get("title") != prior_payload.get("title")
                )
            ):
                raise ValueError(
                    "Accepted or awaiting-acceptance aims cannot be deleted, reassigned or renamed"
                )
            if status == "completed" and payload.get("focused"):
                raise ValueError("Completed aims cannot be focused")
            allowed = {
                "aim.completion_requested": (
                    "awaiting_user_acceptance",
                    {"pending", "in_progress"},
                ),
                "aim.accepted": ("completed", {"awaiting_user_acceptance"}),
                "aim.rejected": ("pending", {"awaiting_user_acceptance"}),
            }.get(event_type)
            if allowed or (
                (status in acceptance or prior_status in acceptance) and status != prior_status
            ):
                if not allowed or status != allowed[0] or prior_status not in allowed[1]:
                    raise ValueError(
                        "Aim acceptance must use the evidence review / human acceptance transition"
                    )
            if event_type == "aim.completion_requested" and not (
                payload.get("completion_claim") or {}
            ).get("evidence"):
                raise ValueError("An aim completion claim requires evidence references")
            if event_type not in {"aim.completion_requested", "aim.accepted", "aim.rejected"}:
                for field in ("completion_claim", "completion_review"):
                    if payload.get(field) != prior_payload.get(field):
                        raise ValueError("Generic aim edits cannot forge evidence or acceptance")
        if event_type == "entity.imported" and actor.kind != "system":
            raise ValueError("Only a trusted migration adapter can import historical state")
        if old and all(
            old[k] == v
            for k, v in {
                "payload": payload,
                "deleted": bool(deleted),
                "owner_id": owner_id,
                "display_id": display_id,
            }.items()
        ):
            return None
        if entity_type == "dependency":
            for field in ("producer_id", "consumer_id"):
                target = self.store._entity(
                    self.conn, self.project_id, "task", payload.get(field, "")
                )
                if not target:
                    raise ValueError(f"Dependency {field} is not a task in this project")
            if payload["producer_id"] == payload["consumer_id"]:
                raise ValueError("A task cannot depend on itself")
        stamp = now()
        values = {
            "revision": revision + 1,
            "owner_id": owner_id,
            "display_id": display_id,
            "title": str(payload.get("title") or payload.get("name") or ""),
            "status": str(payload.get("status") or "")[:80],
            "deleted": bool(deleted),
            "payload": deepcopy(payload),
            "updated_at": stamp,
        }
        condition = and_(
            db.entities.c.project_id == self.project_id,
            db.entities.c.entity_type == entity_type,
            db.entities.c.entity_id == entity_id,
        )
        if old:
            self.conn.execute(update(db.entities).where(condition).values(**values))
        else:
            self.conn.execute(
                insert(db.entities).values(
                    project_id=self.project_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    **values,
                )
            )
        self.conn.execute(
            insert(db.versions).values(
                project_id=self.project_id,
                entity_type=entity_type,
                entity_id=entity_id,
                revision=revision + 1,
                payload=deepcopy(payload),
                deleted=bool(deleted),
                created_at=stamp,
            )
        )
        if entity_type == "dependency":
            self.conn.execute(
                db.dependencies.delete().where(
                    db.dependencies.c.project_id == self.project_id,
                    db.dependencies.c.edge_id == entity_id,
                )
            )
            if not deleted:
                self.conn.execute(
                    insert(db.dependencies).values(
                        project_id=self.project_id,
                        edge_id=entity_id,
                        **{
                            k: str(payload.get(k) or "")
                            for k in (
                                "producer_id",
                                "consumer_id",
                                "artifact_id",
                                "producer_run_id",
                                "consumer_run_id",
                            )
                        },
                        baseline=bool(payload.get("baseline")),
                        payload=deepcopy(payload),
                    )
                )
        head = self.store._project(self.conn, self.project_id)["head_seq"] + 1
        diff = field_diff((old or {}).get("payload", {}), payload)
        for key, value in (
            ("deleted", bool(deleted)),
            ("owner_id", owner_id),
            ("display_id", display_id),
        ):
            if not old or old[key] != value:
                diff["$" + key] = {"before": (old or {}).get(key), "after": value}
        record = {
            "project_id": self.project_id,
            "seq": head,
            "event_id": "mce_" + uuid.uuid4().hex,
            "event_type": event_type,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "actor_type": actor.kind,
            "actor_id": actor.actor_id,
            "source_chat_session_id": actor.chat_session_id,
            "execution_run_id": actor.execution_run_id,
            "operation_id": operation_id or "mco_" + uuid.uuid4().hex,
            "idempotency_key": idempotency_key,
            "request_hash": request_hash,
            "before_revision": revision,
            "after_revision": revision + 1,
            "diff": diff,
            "details_ref": {
                **(details_ref or {}),
                "entity_type": entity_type,
                "entity_id": entity_id,
                "revision": revision + 1,
            },
            "summary": summary,
            "audience": audience,
            "owner_id": owner_id,
            "related_task_ids": list(dict.fromkeys(str(v) for v in related_task_ids)),
            "occurred_at": stamp,
        }
        self._append_change(record)
        self.conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == self.project_id)
            .values(head_seq=head, updated_at=stamp)
        )
        return deepcopy(record)

    def _append_change(self, record):
        self.conn.execute(insert(db.changes).values(**record))


@lru_cache(maxsize=4)
def _configured_store(url):
    return HiResStore(make_engine(url))


def configured_store() -> HiResStore:
    # Never silently fall back to a local database when PostgreSQL is down.
    url = os.environ.get("MAPCORE_DATABASE_URL", "").strip()
    if not url:
        raise MapCoreNotConfigured("MapCore has not been configured; legacy authority is unchanged")
    return _configured_store(url)
