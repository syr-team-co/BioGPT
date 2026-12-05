"""Relational identities and links, with JSONB for variable domain payloads."""

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA_VERSION = 1
metadata = MetaData()
document = JSON().with_variant(JSONB(), "postgresql")

# Command receipts are committed with business writes, including no-op/retry
# results. They are not another task state store or a model-facing event stream.
command_receipts = Table(
    "mapcore_command_receipts",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("command_key", String(240), primary_key=True),
    Column("request_hash", String(64), nullable=False),
    Column("result", document, nullable=False),
    Column("created_at", String(40), nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)
task_counters = Table(
    "mapcore_task_counters",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("next_number", BigInteger, nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)

# Private dispatch ownership is not model context or a second task authority.
# A claim survives process restart; timeout alone never authorizes a rerun.
dispatches = Table(
    "mapcore_execution_dispatches",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("run_id", String(200), primary_key=True),
    Column("action_id", String(200), nullable=False),
    Column("specialist_id", String(200), nullable=False),
    Column("status", String(32), nullable=False),
    Column("slot_units", Integer, nullable=False, default=1),
    Column("runtime_owner", String(200), nullable=False, default=""),
    Column("claim_digest", String(64), nullable=False, default=""),
    Column("dispatch_id", String(200), nullable=False, default=""),
    Column("updated_at", String(40), nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)
Index(
    "ix_mapcore_dispatch_capacity",
    dispatches.c.project_id,
    dispatches.c.specialist_id,
    dispatches.c.status,
)

# Full Tool Call evidence is stored once, not copied into every business event.
tool_calls = Table(
    "mapcore_execution_tool_calls",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("run_id", String(200), primary_key=True),
    Column("call_id", String(200), primary_key=True),
    Column("sequence", BigInteger, nullable=False),
    Column("status", String(32), nullable=False),
    Column("payload", document, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
    ForeignKeyConstraint(
        ["project_id", "run_id"],
        ["mapcore_execution_dispatches.project_id", "mapcore_execution_dispatches.run_id"],
    ),
    UniqueConstraint("project_id", "run_id", "sequence"),
)

schema_version = Table(
    "mapcore_schema",
    metadata,
    Column("component", String(40), primary_key=True),
    Column("version", Integer, nullable=False),
)
projects = Table(
    "mapcore_projects",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("name", Text, nullable=False),
    Column("source_path", Text, nullable=False),
    # Staging is not a second writable authority for live legacy projects.
    Column("authority", String(24), nullable=False, default="staged"),
    Column("head_seq", BigInteger, nullable=False, default=0),
    Column("retained_after", BigInteger, nullable=False, default=0),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
    Column("migration", document, nullable=False, default=dict),
)
entities = Table(
    "mapcore_entities",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("entity_type", String(40), primary_key=True),
    Column("entity_id", String(200), primary_key=True),
    Column("revision", BigInteger, nullable=False),
    Column("owner_id", String(200), nullable=False, default=""),
    Column("display_id", String(160), nullable=False, default=""),
    Column("title", Text, nullable=False, default=""),
    Column("status", String(80), nullable=False, default=""),
    Column("deleted", Boolean, nullable=False, default=False),
    Column("payload", document, nullable=False),
    Column("updated_at", String(40), nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)
Index(
    "ix_mapcore_entities_directory",
    entities.c.project_id,
    entities.c.entity_type,
    entities.c.deleted,
    entities.c.display_id,
)
Index(
    "ix_mapcore_entities_owner", entities.c.project_id, entities.c.owner_id, entities.c.entity_type
)
versions = Table(
    "mapcore_entity_versions",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("entity_type", String(40), primary_key=True),
    Column("entity_id", String(200), primary_key=True),
    Column("revision", BigInteger, primary_key=True),
    Column("payload", document, nullable=False),
    Column("deleted", Boolean, nullable=False),
    Column("created_at", String(40), nullable=False),
    ForeignKeyConstraint(
        ["project_id", "entity_type", "entity_id"],
        [
            "mapcore_entities.project_id",
            "mapcore_entities.entity_type",
            "mapcore_entities.entity_id",
        ],
    ),
)
dependencies = Table(
    "mapcore_dependencies",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("edge_id", String(200), primary_key=True),
    Column("producer_id", String(200), nullable=False),
    Column("consumer_id", String(200), nullable=False),
    Column("artifact_id", String(200), nullable=False, default=""),
    Column("producer_run_id", String(200), nullable=False, default=""),
    Column("consumer_run_id", String(200), nullable=False, default=""),
    Column("baseline", Boolean, nullable=False, default=False),
    Column("payload", document, nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)
Index("ix_mapcore_dependencies_consumer", dependencies.c.project_id, dependencies.c.consumer_id)
Index("ix_mapcore_dependencies_producer", dependencies.c.project_id, dependencies.c.producer_id)

changes = Table(
    "project_changes",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("seq", BigInteger, primary_key=True),
    Column("event_id", String(80), nullable=False, unique=True),
    Column("event_type", String(80), nullable=False),
    Column("entity_type", String(40), nullable=False),
    Column("entity_id", String(200), nullable=False),
    Column("actor_type", String(24), nullable=False),
    Column("actor_id", String(200), nullable=False),
    Column("source_chat_session_id", String(240), nullable=False, default=""),
    Column("execution_run_id", String(200), nullable=False, default=""),
    Column("operation_id", String(200), nullable=False),
    Column("idempotency_key", String(240), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("before_revision", BigInteger, nullable=False),
    Column("after_revision", BigInteger, nullable=False),
    Column("diff", document, nullable=False),
    Column("details_ref", document, nullable=False),
    Column("summary", Text, nullable=False),
    Column("audience", String(24), nullable=False),
    Column("owner_id", String(200), nullable=False, default=""),
    Column("related_task_ids", document, nullable=False, default=list),
    Column("occurred_at", String(40), nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
    UniqueConstraint("project_id", "idempotency_key", name="uq_mapcore_change_request"),
)
Index(
    "ix_mapcore_changes_entity",
    changes.c.project_id,
    changes.c.entity_type,
    changes.c.entity_id,
    changes.c.seq,
)

cursors = Table(
    "chat_project_cursors",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("chat_session_id", String(240), primary_key=True),
    # A reset is a new context, not permission to reuse an old delivery receipt.
    Column("context_generation", String(120), primary_key=True),
    Column("specialist_id", String(200), nullable=False),
    Column("acknowledged_through", BigInteger, nullable=False, default=0),
    Column("initialized", Boolean, nullable=False, default=False),
    Column("pending", document, nullable=True),
    Column("last_notice_id", String(80), nullable=False, default=""),
    Column("last_delivery_receipt", String(240), nullable=False, default=""),
    Column("updated_at", String(40), nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)

# Owned by Session Engine, not another copy of project business state. These
# envelopes make a cursor receipt durable and replayable after provider failure.
chat_contexts = Table(
    "session_project_contexts",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("chat_session_id", String(240), primary_key=True),
    Column("context_generation", String(120), primary_key=True),
    Column("chat_run_id", String(200), primary_key=True),
    Column("specialist_id", String(200), nullable=False),
    Column("context_id", String(80), nullable=False, unique=True),
    Column("notice_id", String(80), nullable=False, default=""),
    Column("notice", document, nullable=True),
    Column("outline", document, nullable=False),
    Column("text", Text, nullable=False),
    Column("delivery_state", String(24), nullable=False),
    Column("reply_receipt", String(240), nullable=False, default=""),
    Column("created_at", String(40), nullable=False),
    Column("completed_at", String(40), nullable=False, default=""),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)

# Session delivery state, not project facts. Updating receipts/generations does
# not produce map-change noise or consume a Project Awareness sequence number.
session_state = Table(
    "mapcore_session_state",
    metadata,
    Column("project_id", String(160), primary_key=True),
    Column("scope", String(240), primary_key=True),
    Column("key", String(240), primary_key=True),
    Column("payload", document, nullable=False),
    Column("updated_at", String(40), nullable=False),
    ForeignKeyConstraint(["project_id"], ["mapcore_projects.project_id"]),
)
Index(
    "ix_session_project_context_pending",
    chat_contexts.c.project_id,
    chat_contexts.c.chat_session_id,
    chat_contexts.c.context_generation,
    chat_contexts.c.delivery_state,
    chat_contexts.c.created_at,
)
