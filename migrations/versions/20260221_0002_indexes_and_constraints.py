"""add core indexes and safe constraints

Revision ID: 20260221_0002
Revises: 20260221_0001
Create Date: 2026-02-21 11:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260221_0002"
down_revision = "20260221_0001"
branch_labels = None
depends_on = None


def _table_exists(inspector, table_name: str) -> bool:
    return table_name in set(inspector.get_table_names())


def _index_names(inspector, table_name: str) -> set[str]:
    return {idx.get("name") for idx in inspector.get_indexes(table_name)}


def _unique_names(inspector, table_name: str) -> set[str]:
    names = {uc.get("name") for uc in inspector.get_unique_constraints(table_name)}
    names |= _index_names(inspector, table_name)
    return {name for name in names if name}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _table_exists(inspector, "messages"):
        unique_names = _unique_names(inspector, "messages")
        index_names = _index_names(inspector, "messages")

        if "uq_messages_conversation_sequence" not in unique_names:
            # Only add unique constraint when existing data is clean.
            dup = bind.execute(
                sa.text(
                    """
                    SELECT conversation_id, sequence, COUNT(*) AS c
                    FROM messages
                    GROUP BY conversation_id, sequence
                    HAVING c > 1
                    LIMIT 1
                    """
                )
            ).fetchone()
            if dup is None:
                op.create_unique_constraint(
                    "uq_messages_conversation_sequence",
                    "messages",
                    ["conversation_id", "sequence"],
                )
            elif "ix_messages_conversation_sequence" not in index_names:
                op.create_index(
                    "ix_messages_conversation_sequence",
                    "messages",
                    ["conversation_id", "sequence"],
                    unique=False,
                )

    if _table_exists(inspector, "jobs"):
        index_names = _index_names(inspector, "jobs")
        if "ix_jobs_file_status" not in index_names:
            op.create_index(
                "ix_jobs_file_status",
                "jobs",
                ["file_id", "status"],
                unique=False,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _table_exists(inspector, "jobs"):
        if "ix_jobs_file_status" in _index_names(inspector, "jobs"):
            op.drop_index("ix_jobs_file_status", table_name="jobs")

    if _table_exists(inspector, "messages"):
        unique_names = _unique_names(inspector, "messages")
        index_names = _index_names(inspector, "messages")

        if "uq_messages_conversation_sequence" in unique_names:
            op.drop_constraint(
                "uq_messages_conversation_sequence",
                "messages",
                type_="unique",
            )
        if "ix_messages_conversation_sequence" in index_names:
            op.drop_index("ix_messages_conversation_sequence", table_name="messages")

