"""add worker package profile and experience cards

Revision ID: 20260223_0004
Revises: 20260223_0003
Create Date: 2026-02-23 23:05:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260223_0004"
down_revision = "20260223_0003"
branch_labels = None
depends_on = None


def _table_exists(inspector, table_name: str) -> bool:
    return table_name in set(inspector.get_table_names())


def _index_names(inspector, table_name: str) -> set[str]:
    return {idx.get("name") for idx in inspector.get_indexes(table_name) if idx.get("name")}


def _unique_names(inspector, table_name: str) -> set[str]:
    return {item.get("name") for item in inspector.get_unique_constraints(table_name) if item.get("name")}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _table_exists(inspector, "worker_package_profiles"):
        op.create_table(
            "worker_package_profiles",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("worker_db_id", sa.Integer(), sa.ForeignKey("saved_workers.id"), nullable=False),
            sa.Column("package_name", sa.String(length=128), nullable=False),
            sa.Column("package_type", sa.String(length=20), nullable=False, server_default="python"),
            sa.Column("version_installed", sa.String(length=64), nullable=True),
            sa.Column("is_critical", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("source", sa.String(length=32), nullable=False, server_default="install"),
            sa.Column("install_count", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=True),
            sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        )

    inspector = sa.inspect(bind)
    if _table_exists(inspector, "worker_package_profiles"):
        unique_names = _unique_names(inspector, "worker_package_profiles")
        if "uq_worker_pkg_profile" not in unique_names:
            op.create_unique_constraint(
                "uq_worker_pkg_profile",
                "worker_package_profiles",
                ["worker_db_id", "package_name", "package_type"],
            )

        index_names = _index_names(inspector, "worker_package_profiles")
        if "ix_worker_pkg_profile_worker_critical" not in index_names:
            op.create_index(
                "ix_worker_pkg_profile_worker_critical",
                "worker_package_profiles",
                ["worker_db_id", "is_critical"],
                unique=False,
            )

    inspector = sa.inspect(bind)
    if not _table_exists(inspector, "worker_experience_cards"):
        op.create_table(
            "worker_experience_cards",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("worker_db_id", sa.Integer(), sa.ForeignKey("saved_workers.id"), nullable=False),
            sa.Column("worker_type", sa.String(length=128), nullable=True),
            sa.Column("project_path", sa.String(length=512), nullable=True),
            sa.Column("task_id", sa.String(length=128), nullable=True),
            sa.Column("instruction", sa.Text(), nullable=True),
            sa.Column("problem_signature", sa.String(length=255), nullable=True),
            sa.Column("resolution_summary", sa.Text(), nullable=True),
            sa.Column("package_refs_json", sa.JSON(), nullable=True),
            sa.Column("outputs_json", sa.JSON(), nullable=True),
            sa.Column("score", sa.Float(), nullable=True),
            sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )

    inspector = sa.inspect(bind)
    if _table_exists(inspector, "worker_experience_cards"):
        index_names = _index_names(inspector, "worker_experience_cards")
        if "ix_worker_exp_cards_worker_created" not in index_names:
            op.create_index(
                "ix_worker_exp_cards_worker_created",
                "worker_experience_cards",
                ["worker_db_id", "created_at"],
                unique=False,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _table_exists(inspector, "worker_experience_cards"):
        index_names = _index_names(inspector, "worker_experience_cards")
        if "ix_worker_exp_cards_worker_created" in index_names:
            op.drop_index("ix_worker_exp_cards_worker_created", table_name="worker_experience_cards")
        op.drop_table("worker_experience_cards")

    inspector = sa.inspect(bind)
    if _table_exists(inspector, "worker_package_profiles"):
        index_names = _index_names(inspector, "worker_package_profiles")
        if "ix_worker_pkg_profile_worker_critical" in index_names:
            op.drop_index("ix_worker_pkg_profile_worker_critical", table_name="worker_package_profiles")
        op.drop_table("worker_package_profiles")

