"""create workspace library assets and knowledge base tables

Revision ID: 20260621_0020
Revises: 20260619_0019
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260621_0020"
down_revision = "20260619_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_library_upload_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("expected_bytes", sa.Integer(), nullable=False),
        sa.Column("bucket", sa.String(length=255), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_key"),
    )
    op.create_index(
        "ix_workspace_library_upload_reservations_workspace_status",
        "workspace_library_upload_reservations",
        ["workspace_id", "status", "created_at"],
    )
    op.create_index(
        "ix_workspace_library_upload_reservations_workspace_id",
        "workspace_library_upload_reservations",
        ["workspace_id"],
    )

    op.create_table(
        "workspace_library_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("bucket", sa.String(length=255), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ready"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_key"),
    )
    op.create_index(
        "ix_workspace_library_assets_workspace_created",
        "workspace_library_assets",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_workspace_library_assets_workspace_id",
        "workspace_library_assets",
        ["workspace_id"],
    )

    op.create_table(
        "workspace_knowledge_bases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workspace_knowledge_bases_workspace_created",
        "workspace_knowledge_bases",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_workspace_knowledge_bases_workspace_name",
        "workspace_knowledge_bases",
        ["workspace_id", "name"],
    )
    op.create_index(
        "ix_workspace_knowledge_bases_workspace_id",
        "workspace_knowledge_bases",
        ["workspace_id"],
    )

    op.create_table(
        "workspace_knowledge_base_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("knowledge_base_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("ingest_status", sa.String(length=32), nullable=False, server_default="ready"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["workspace_knowledge_bases.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["asset_id"], ["workspace_library_assets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "asset_id",
            name="uq_workspace_knowledge_base_documents_kb_asset",
        ),
    )
    op.create_index(
        "ix_workspace_knowledge_base_documents_kb_created",
        "workspace_knowledge_base_documents",
        ["knowledge_base_id", "created_at"],
    )
    op.create_index(
        "ix_workspace_knowledge_base_documents_workspace_created",
        "workspace_knowledge_base_documents",
        ["workspace_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workspace_knowledge_base_documents_workspace_created",
        table_name="workspace_knowledge_base_documents",
    )
    op.drop_index(
        "ix_workspace_knowledge_base_documents_kb_created",
        table_name="workspace_knowledge_base_documents",
    )
    op.drop_table("workspace_knowledge_base_documents")
    op.drop_index("ix_workspace_knowledge_bases_workspace_id", table_name="workspace_knowledge_bases")
    op.drop_index("ix_workspace_knowledge_bases_workspace_name", table_name="workspace_knowledge_bases")
    op.drop_index("ix_workspace_knowledge_bases_workspace_created", table_name="workspace_knowledge_bases")
    op.drop_table("workspace_knowledge_bases")
    op.drop_index("ix_workspace_library_assets_workspace_id", table_name="workspace_library_assets")
    op.drop_index("ix_workspace_library_assets_workspace_created", table_name="workspace_library_assets")
    op.drop_table("workspace_library_assets")
    op.drop_index(
        "ix_workspace_library_upload_reservations_workspace_id",
        table_name="workspace_library_upload_reservations",
    )
    op.drop_index(
        "ix_workspace_library_upload_reservations_workspace_status",
        table_name="workspace_library_upload_reservations",
    )
    op.drop_table("workspace_library_upload_reservations")
