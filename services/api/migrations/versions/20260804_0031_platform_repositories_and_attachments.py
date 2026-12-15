"""platform repository catalog and room attachments

Revision ID: 20260804_0031
Revises: 20260731_0030
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260804_0031"
down_revision = "20260731_0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_workspace_projects_id_workspace_id",
        "workspace_projects",
        ["id", "workspace_id"],
    )
    op.create_unique_constraint(
        "uq_chat_sessions_id_workspace_id",
        "chat_sessions",
        ["id", "workspace_id"],
    )
    op.create_table(
        "platform_repositories",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=48), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("host_key", sa.String(length=160), nullable=False),
        sa.Column("display_name", sa.String(length=240), nullable=False),
        sa.Column("canonical_root", sa.Text(), nullable=False),
        sa.Column("root_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("vcs_kind", sa.String(length=24), nullable=False, server_default="git"),
        sa.Column("default_branch", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ready"),
        sa.Column("pdo_schema_version", sa.Integer(), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_validation_code", sa.String(length=80), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('pending_validation', 'ready', 'missing', 'invalid', 'needs_review', 'disabled')",
            name="ck_platform_repositories_status",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_platform_repositories_public_id"),
        sa.UniqueConstraint(
            "id",
            "workspace_id",
            name="uq_platform_repositories_id_workspace_id",
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "host_key",
            "root_fingerprint",
            name="uq_platform_repositories_workspace_host_root",
        ),
    )
    op.create_index(
        "ix_platform_repositories_workspace_host_status",
        "platform_repositories",
        ["workspace_id", "host_key", "status"],
    )

    op.create_table(
        "repository_attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=48), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("attached_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "attached_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("detached_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('active', 'detached', 'needs_review')",
            name="ck_repository_attachments_state",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id", "workspace_id"],
            ["platform_repositories.id", "platform_repositories.workspace_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id", "workspace_id"],
            ["chat_sessions.id", "chat_sessions.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["workspace_projects.id", "workspace_projects.workspace_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["attached_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_repository_attachments_public_id"),
        sa.UniqueConstraint(
            "chat_session_id",
            name="uq_repository_attachments_chat_session_id",
        ),
    )
    op.create_index(
        "ix_repository_attachments_workspace_repository_state",
        "repository_attachments",
        ["workspace_id", "repository_id", "state"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_repository_attachments_workspace_repository_state",
        table_name="repository_attachments",
    )
    op.drop_table("repository_attachments")
    op.drop_index(
        "ix_platform_repositories_workspace_host_status",
        table_name="platform_repositories",
    )
    op.drop_table("platform_repositories")
    op.drop_constraint(
        "uq_chat_sessions_id_workspace_id",
        "chat_sessions",
        type_="unique",
    )
    op.drop_constraint(
        "uq_workspace_projects_id_workspace_id",
        "workspace_projects",
        type_="unique",
    )
