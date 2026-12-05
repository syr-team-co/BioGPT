"""baseline existing schema

Revision ID: 20260221_0001
Revises:
Create Date: 2026-02-21 10:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "20260221_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "conversations" not in existing:
        op.create_table(
            "conversations",
            sa.Column("conversation_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("username", sa.String(length=100), nullable=False),
            sa.Column("conversation_name", sa.String(length=255), nullable=False),
        )

    if "file_path" not in existing:
        op.create_table(
            "file_path",
            sa.Column("username", sa.String(length=100), primary_key=True),
            sa.Column("default_file_path", sa.Text(), nullable=True),
        )

    if "messages" not in existing:
        op.create_table(
            "messages",
            sa.Column("message_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversations.conversation_id"), nullable=False),
            sa.Column("sequence", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("type", sa.String(length=32), nullable=False),
            sa.Column("text_content", sa.Text(), nullable=True),
            sa.Column("file_content", sa.Text(), nullable=True),
            sa.Column("is_displayable", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("code", sa.Text(), nullable=True),
            sa.Column("language", sa.String(length=32), nullable=True),
            sa.Column("code_res", sa.Text(), nullable=True),
            sa.Column("parent_message_id", sa.Integer(), nullable=True),
        )

    if "files" not in existing:
        op.create_table(
            "files",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("file_name", sa.String(length=255), nullable=True),
            sa.Column("extension", sa.String(length=50), nullable=True),
            sa.Column("size_bytes", sa.BigInteger(), nullable=True),
            sa.Column("sha256", sa.String(length=128), nullable=True),
            sa.Column("mime_type", sa.String(length=255), nullable=True),
            sa.Column("storage_path", sa.Text(), nullable=True),
            sa.Column("modified_time", sa.DateTime(), nullable=True),
        )

    if "jobs" not in existing:
        op.create_table(
            "jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("file_id", sa.Integer(), sa.ForeignKey("files.id"), nullable=True),
            sa.Column("status", sa.String(length=50), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
        )

    if "data_texts" not in existing:
        op.create_table(
            "data_texts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("file_id", sa.Integer(), sa.ForeignKey("files.id"), nullable=True),
            sa.Column("sha256", sa.String(length=128), nullable=True),
            sa.Column("version", sa.String(length=50), nullable=True),
            sa.Column("opener_strategy", sa.String(length=255), nullable=True),
            sa.Column("probable_encoding", sa.String(length=100), nullable=True),
            sa.Column("is_binary", sa.Boolean(), nullable=True),
            sa.Column("payload_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )

    if "meta_texts" not in existing:
        op.create_table(
            "meta_texts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("file_id", sa.Integer(), sa.ForeignKey("files.id"), nullable=True),
            sa.Column("data_text_id", sa.Integer(), sa.ForeignKey("data_texts.id"), nullable=True),
            sa.Column("version", sa.String(length=50), nullable=True),
            sa.Column("datatype", sa.String(length=100), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("payload_char", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )

    if "project_plans" not in existing:
        op.create_table(
            "project_plans",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("project_path", sa.String(length=512), nullable=False, unique=True),
            sa.Column("plan_json", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
        )

    if "saved_workers" not in existing:
        op.create_table(
            "saved_workers",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("worker_name", sa.String(length=100), nullable=False),
            sa.Column("worker_type", sa.String(length=50), nullable=False),
            sa.Column("persona_prompt", sa.Text(), nullable=False),
            sa.Column("is_saved", sa.Boolean(), nullable=True, server_default=sa.text("0")),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("docker_image_id", sa.String(length=200), nullable=True),
        )

    if "worker_environments" not in existing:
        op.create_table(
            "worker_environments",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("worker_db_id", sa.Integer(), sa.ForeignKey("saved_workers.id"), nullable=False),
            sa.Column("package_name", sa.String(length=100), nullable=False),
            sa.Column("package_type", sa.String(length=20), nullable=False),
            sa.Column("version_installed", sa.String(length=50), nullable=True),
            sa.Column("install_order", sa.Integer(), nullable=False),
            sa.Column("install_time", sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    # Keep baseline migration non-destructive for production safety.
    # Future revisions should include explicit down migrations.
    pass
