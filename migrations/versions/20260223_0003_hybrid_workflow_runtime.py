"""add hybrid workflow runtime tables

Revision ID: 20260223_0003
Revises: 20260221_0002
Create Date: 2026-02-23 13:45:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260223_0003"
down_revision = "20260221_0002"
branch_labels = None
depends_on = None


def _table_exists(inspector, table_name: str) -> bool:
    return table_name in set(inspector.get_table_names())


def _index_names(inspector, table_name: str) -> set[str]:
    return {idx.get("name") for idx in inspector.get_indexes(table_name)}


def _unique_names(inspector, table_name: str) -> set[str]:
    names = {item.get("name") for item in inspector.get_unique_constraints(table_name)}
    return {name for name in names if name}


def _column_length(inspector, table_name: str, column_name: str) -> int | None:
    for col in inspector.get_columns(table_name):
        if col.get("name") == column_name:
            col_type = col.get("type")
            return getattr(col_type, "length", None)
    return None


def _column_names(inspector, table_name: str) -> set[str]:
    return {col.get("name") for col in inspector.get_columns(table_name)}


def _ensure_columns(table_name: str, required_columns: list[sa.Column]) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not _table_exists(inspector, table_name):
        return

    existing = _column_names(inspector, table_name)
    for col in required_columns:
        if col.name in existing:
            continue

        # For partially-created legacy tables, add as nullable to maximize compatibility.
        # A follow-up migration can enforce stricter NULL constraints if needed.
        safe_column = sa.Column(
            col.name,
            col.type,
            nullable=True,
            server_default=col.server_default,
        )
        op.add_column(table_name, safe_column)
        inspector = sa.inspect(bind)
        existing = _column_names(inspector, table_name)


def _ensure_mysql_varchar_length(table_name: str, column_name: str, target_length: int) -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return

    inspector = sa.inspect(bind)
    if not _table_exists(inspector, table_name):
        return

    current_length = _column_length(inspector, table_name, column_name)
    if current_length is None or int(current_length) <= int(target_length):
        return

    op.alter_column(
        table_name,
        column_name,
        existing_type=sa.String(length=int(current_length)),
        type_=sa.String(length=int(target_length)),
        existing_nullable=False,
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _table_exists(inspector, "workflow_definitions"):
        op.create_table(
            "workflow_definitions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("definition_name", sa.String(length=255), nullable=False),
            sa.Column("definition_version", sa.String(length=64), nullable=False),
            sa.Column("project_path", sa.String(length=512), nullable=False),
            sa.Column("source_plan_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_definitions",
        [
            sa.Column("definition_name", sa.String(length=255), nullable=False),
            sa.Column("definition_version", sa.String(length=64), nullable=False),
            sa.Column("project_path", sa.String(length=512), nullable=False),
            sa.Column("source_plan_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        ],
    )
    _ensure_mysql_varchar_length("workflow_definitions", "project_path", 512)
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_definitions"):
        unique_names = _unique_names(inspector, "workflow_definitions")
        columns = _column_names(inspector, "workflow_definitions")
        if (
            "uq_workflow_definitions_project_version" not in unique_names
            and {"project_path", "definition_version"}.issubset(columns)
        ):
            op.create_unique_constraint(
                "uq_workflow_definitions_project_version",
                "workflow_definitions",
                ["project_path", "definition_version"],
            )

    if not _table_exists(inspector, "workflow_nodes"):
        op.create_table(
            "workflow_nodes",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("definition_id", sa.Integer(), sa.ForeignKey("workflow_definitions.id"), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("label", sa.String(length=512), nullable=False),
            sa.Column("node_type", sa.String(length=64), nullable=False, server_default="task"),
            sa.Column("worker_type", sa.String(length=128), nullable=True),
            sa.Column("config_json", sa.JSON(), nullable=True),
            sa.Column("retry_policy_json", sa.JSON(), nullable=True),
            sa.Column("timeout_seconds", sa.Integer(), nullable=True),
            sa.Column("resources_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_nodes",
        [
            sa.Column("definition_id", sa.Integer(), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("label", sa.String(length=512), nullable=False),
            sa.Column("node_type", sa.String(length=64), nullable=False, server_default="task"),
            sa.Column("worker_type", sa.String(length=128), nullable=True),
            sa.Column("config_json", sa.JSON(), nullable=True),
            sa.Column("retry_policy_json", sa.JSON(), nullable=True),
            sa.Column("timeout_seconds", sa.Integer(), nullable=True),
            sa.Column("resources_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        ],
    )
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_nodes"):
        unique_names = _unique_names(inspector, "workflow_nodes")
        columns = _column_names(inspector, "workflow_nodes")
        if (
            "uq_workflow_nodes_definition_node" not in unique_names
            and {"definition_id", "node_id"}.issubset(columns)
        ):
            op.create_unique_constraint(
                "uq_workflow_nodes_definition_node",
                "workflow_nodes",
                ["definition_id", "node_id"],
            )

    if not _table_exists(inspector, "workflow_edges"):
        op.create_table(
            "workflow_edges",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("definition_id", sa.Integer(), sa.ForeignKey("workflow_definitions.id"), nullable=False),
            sa.Column("from_node_id", sa.String(length=128), nullable=False),
            sa.Column("to_node_id", sa.String(length=128), nullable=False),
            sa.Column("condition_expr", sa.String(length=512), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_edges",
        [
            sa.Column("definition_id", sa.Integer(), nullable=False),
            sa.Column("from_node_id", sa.String(length=128), nullable=False),
            sa.Column("to_node_id", sa.String(length=128), nullable=False),
            sa.Column("condition_expr", sa.String(length=512), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        ],
    )
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_edges"):
        index_names = _index_names(inspector, "workflow_edges")
        columns = _column_names(inspector, "workflow_edges")
        if "ix_workflow_edges_definition_to" not in index_names and {"definition_id", "to_node_id"}.issubset(columns):
            op.create_index(
                "ix_workflow_edges_definition_to",
                "workflow_edges",
                ["definition_id", "to_node_id"],
                unique=False,
            )

    if not _table_exists(inspector, "workflow_runs"):
        op.create_table(
            "workflow_runs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("definition_id", sa.Integer(), sa.ForeignKey("workflow_definitions.id"), nullable=False),
            sa.Column("project_path", sa.String(length=512), nullable=False),
            sa.Column("state", sa.String(length=64), nullable=False, server_default="READY"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
        )
    _ensure_columns(
        "workflow_runs",
        [
            sa.Column("definition_id", sa.Integer(), nullable=False),
            sa.Column("project_path", sa.String(length=512), nullable=False),
            sa.Column("state", sa.String(length=64), nullable=False, server_default="READY"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
        ],
    )
    _ensure_mysql_varchar_length("workflow_runs", "project_path", 512)
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_runs"):
        index_names = _index_names(inspector, "workflow_runs")
        columns = _column_names(inspector, "workflow_runs")
        if "ix_workflow_runs_project_state" not in index_names and {"project_path", "state"}.issubset(columns):
            op.create_index(
                "ix_workflow_runs_project_state",
                "workflow_runs",
                ["project_path", "state"],
                unique=False,
            )

    if not _table_exists(inspector, "workflow_node_runs"):
        op.create_table(
            "workflow_node_runs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id"), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("state", sa.String(length=64), nullable=False, server_default="PENDING"),
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("worker_id", sa.String(length=128), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("inputs_json", sa.JSON(), nullable=True),
            sa.Column("outputs_json", sa.JSON(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("ended_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_node_runs",
        [
            sa.Column("run_id", sa.Integer(), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("state", sa.String(length=64), nullable=False, server_default="PENDING"),
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("worker_id", sa.String(length=128), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("inputs_json", sa.JSON(), nullable=True),
            sa.Column("outputs_json", sa.JSON(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("ended_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        ],
    )
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_node_runs"):
        unique_names = _unique_names(inspector, "workflow_node_runs")
        columns = _column_names(inspector, "workflow_node_runs")
        if (
            "uq_workflow_node_runs_run_node_attempt" not in unique_names
            and {"run_id", "node_id", "attempt"}.issubset(columns)
        ):
            op.create_unique_constraint(
                "uq_workflow_node_runs_run_node_attempt",
                "workflow_node_runs",
                ["run_id", "node_id", "attempt"],
            )
        index_names = _index_names(inspector, "workflow_node_runs")
        if "ix_workflow_node_runs_run_state" not in index_names and {"run_id", "state"}.issubset(columns):
            op.create_index(
                "ix_workflow_node_runs_run_state",
                "workflow_node_runs",
                ["run_id", "state"],
                unique=False,
            )

    if not _table_exists(inspector, "workflow_approval_tickets"):
        op.create_table(
            "workflow_approval_tickets",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id"), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
            sa.Column("assignee", sa.String(length=128), nullable=True),
            sa.Column("decision", sa.String(length=32), nullable=True),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("decided_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_approval_tickets",
        [
            sa.Column("run_id", sa.Integer(), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
            sa.Column("assignee", sa.String(length=128), nullable=True),
            sa.Column("decision", sa.String(length=32), nullable=True),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("decided_at", sa.DateTime(), nullable=True),
        ],
    )
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_approval_tickets"):
        index_names = _index_names(inspector, "workflow_approval_tickets")
        columns = _column_names(inspector, "workflow_approval_tickets")
        if "ix_workflow_approval_tickets_run_status" not in index_names and {"run_id", "status"}.issubset(columns):
            op.create_index(
                "ix_workflow_approval_tickets_run_status",
                "workflow_approval_tickets",
                ["run_id", "status"],
                unique=False,
            )

    if not _table_exists(inspector, "workflow_artifacts"):
        op.create_table(
            "workflow_artifacts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id"), nullable=False),
            sa.Column("node_run_id", sa.Integer(), sa.ForeignKey("workflow_node_runs.id"), nullable=True),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("path", sa.Text(), nullable=False),
            sa.Column("media_type", sa.String(length=128), nullable=True),
            sa.Column("size_bytes", sa.BigInteger(), nullable=True),
            sa.Column("checksum", sa.String(length=128), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_artifacts",
        [
            sa.Column("run_id", sa.Integer(), nullable=False),
            sa.Column("node_run_id", sa.Integer(), nullable=True),
            sa.Column("node_id", sa.String(length=128), nullable=False),
            sa.Column("path", sa.Text(), nullable=False),
            sa.Column("media_type", sa.String(length=128), nullable=True),
            sa.Column("size_bytes", sa.BigInteger(), nullable=True),
            sa.Column("checksum", sa.String(length=128), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        ],
    )
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_artifacts"):
        index_names = _index_names(inspector, "workflow_artifacts")
        columns = _column_names(inspector, "workflow_artifacts")
        if "ix_workflow_artifacts_run_node" not in index_names and {"run_id", "node_id"}.issubset(columns):
            op.create_index(
                "ix_workflow_artifacts_run_node",
                "workflow_artifacts",
                ["run_id", "node_id"],
                unique=False,
            )

    if not _table_exists(inspector, "workflow_events"):
        op.create_table(
            "workflow_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id"), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=True),
            sa.Column("event_type", sa.String(length=128), nullable=False),
            sa.Column("payload_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
    _ensure_columns(
        "workflow_events",
        [
            sa.Column("run_id", sa.Integer(), nullable=False),
            sa.Column("node_id", sa.String(length=128), nullable=True),
            sa.Column("event_type", sa.String(length=128), nullable=False),
            sa.Column("payload_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        ],
    )
    inspector = sa.inspect(bind)
    if _table_exists(inspector, "workflow_events"):
        index_names = _index_names(inspector, "workflow_events")
        columns = _column_names(inspector, "workflow_events")
        if "ix_workflow_events_run_created" not in index_names and {"run_id", "created_at"}.issubset(columns):
            op.create_index(
                "ix_workflow_events_run_created",
                "workflow_events",
                ["run_id", "created_at"],
                unique=False,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _table_exists(inspector, "workflow_events"):
        index_names = _index_names(inspector, "workflow_events")
        if "ix_workflow_events_run_created" in index_names:
            op.drop_index("ix_workflow_events_run_created", table_name="workflow_events")
        op.drop_table("workflow_events")

    if _table_exists(inspector, "workflow_artifacts"):
        index_names = _index_names(inspector, "workflow_artifacts")
        if "ix_workflow_artifacts_run_node" in index_names:
            op.drop_index("ix_workflow_artifacts_run_node", table_name="workflow_artifacts")
        op.drop_table("workflow_artifacts")

    if _table_exists(inspector, "workflow_approval_tickets"):
        index_names = _index_names(inspector, "workflow_approval_tickets")
        if "ix_workflow_approval_tickets_run_status" in index_names:
            op.drop_index("ix_workflow_approval_tickets_run_status", table_name="workflow_approval_tickets")
        op.drop_table("workflow_approval_tickets")

    if _table_exists(inspector, "workflow_node_runs"):
        index_names = _index_names(inspector, "workflow_node_runs")
        if "ix_workflow_node_runs_run_state" in index_names:
            op.drop_index("ix_workflow_node_runs_run_state", table_name="workflow_node_runs")
        op.drop_table("workflow_node_runs")

    if _table_exists(inspector, "workflow_runs"):
        index_names = _index_names(inspector, "workflow_runs")
        if "ix_workflow_runs_project_state" in index_names:
            op.drop_index("ix_workflow_runs_project_state", table_name="workflow_runs")
        op.drop_table("workflow_runs")

    if _table_exists(inspector, "workflow_edges"):
        index_names = _index_names(inspector, "workflow_edges")
        if "ix_workflow_edges_definition_to" in index_names:
            op.drop_index("ix_workflow_edges_definition_to", table_name="workflow_edges")
        op.drop_table("workflow_edges")

    if _table_exists(inspector, "workflow_nodes"):
        op.drop_table("workflow_nodes")

    if _table_exists(inspector, "workflow_definitions"):
        op.drop_table("workflow_definitions")
