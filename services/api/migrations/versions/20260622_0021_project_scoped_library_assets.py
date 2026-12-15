"""add workspace projects and project-scoped library provenance

Revision ID: 20260622_0021
Revises: 20260621_0020
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260622_0021"
down_revision = "20260621_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("objectives", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workspace_projects_workspace_created",
        "workspace_projects",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_workspace_projects_workspace_id",
        "workspace_projects",
        ["workspace_id"],
    )
    op.create_index(
        "ix_workspace_projects_workspace_name",
        "workspace_projects",
        ["workspace_id", "name"],
    )

    op.add_column("chat_sessions", sa.Column("project_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_chat_sessions_project_id_workspace_projects",
        "chat_sessions",
        "workspace_projects",
        ["project_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_chat_sessions_project_id", "chat_sessions", ["project_id"])

    for table_name, prefix in (
        ("workspace_library_upload_reservations", "wlur"),
        ("workspace_library_assets", "wla"),
    ):
        op.add_column(table_name, sa.Column("project_id", sa.Uuid(), nullable=True))
        op.add_column(
            table_name,
            sa.Column("source_type", sa.String(length=40), nullable=False, server_default="manual"),
        )
        op.add_column(table_name, sa.Column("source_chat_session_id", sa.Uuid(), nullable=True))
        op.add_column(table_name, sa.Column("source_message_id", sa.Uuid(), nullable=True))
        op.add_column(table_name, sa.Column("source_artifact_id", sa.String(length=160), nullable=True))
        op.create_foreign_key(
            f"fk_{prefix}_project",
            table_name,
            "workspace_projects",
            ["project_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_foreign_key(
            f"fk_{prefix}_source_chat_session",
            table_name,
            "chat_sessions",
            ["source_chat_session_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_foreign_key(
            f"fk_{prefix}_source_message",
            table_name,
            "chat_messages",
            ["source_message_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_index(f"ix_{prefix}_workspace_project", table_name, ["workspace_id", "project_id"])
        op.create_index(
            f"ix_{prefix}_workspace_source_chat",
            table_name,
            ["workspace_id", "source_chat_session_id"],
        )


def downgrade() -> None:
    for table_name, prefix in (
        ("workspace_library_assets", "wla"),
        ("workspace_library_upload_reservations", "wlur"),
    ):
        op.drop_index(f"ix_{prefix}_workspace_source_chat", table_name=table_name)
        op.drop_index(f"ix_{prefix}_workspace_project", table_name=table_name)
        op.drop_constraint(
            f"fk_{prefix}_source_message",
            table_name,
            type_="foreignkey",
        )
        op.drop_constraint(
            f"fk_{prefix}_source_chat_session",
            table_name,
            type_="foreignkey",
        )
        op.drop_constraint(
            f"fk_{prefix}_project",
            table_name,
            type_="foreignkey",
        )
        op.drop_column(table_name, "source_artifact_id")
        op.drop_column(table_name, "source_message_id")
        op.drop_column(table_name, "source_chat_session_id")
        op.drop_column(table_name, "source_type")
        op.drop_column(table_name, "project_id")

    op.drop_index("ix_chat_sessions_project_id", table_name="chat_sessions")
    op.drop_constraint(
        "fk_chat_sessions_project_id_workspace_projects",
        "chat_sessions",
        type_="foreignkey",
    )
    op.drop_column("chat_sessions", "project_id")

    op.drop_index("ix_workspace_projects_workspace_name", table_name="workspace_projects")
    op.drop_index("ix_workspace_projects_workspace_id", table_name="workspace_projects")
    op.drop_index("ix_workspace_projects_workspace_created", table_name="workspace_projects")
    op.drop_table("workspace_projects")
