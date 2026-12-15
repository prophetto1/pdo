"""workspace-scope home start tables

Revision ID: 20260622_0023
Revises: 20260622_0022
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260622_0023"
down_revision = "20260622_0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("home_repositories", sa.Column("workspace_id", sa.Uuid(), nullable=True))
    op.add_column("home_conversations", sa.Column("workspace_id", sa.Uuid(), nullable=True))

    op.execute(
        """
        UPDATE home_conversations AS hc
        SET workspace_id = cs.workspace_id
        FROM chat_sessions AS cs
        WHERE hc.uid = cs.session_hash
        """
    )
    op.execute("DELETE FROM home_conversations WHERE workspace_id IS NULL")

    op.execute(
        """
        WITH workspace_count AS (
            SELECT count(*) AS count FROM workspaces
        ),
        only_workspace AS (
            SELECT id FROM workspaces ORDER BY created_at, id LIMIT 1
        )
        UPDATE home_repositories AS hr
        SET workspace_id = only_workspace.id
        FROM workspace_count, only_workspace
        WHERE workspace_count.count = 1
        """
    )
    op.execute("DELETE FROM home_repositories WHERE workspace_id IS NULL")

    op.drop_constraint(
        "home_repositories_repository_id_key",
        "home_repositories",
        type_="unique",
    )
    op.drop_constraint(
        "home_conversations_uid_key",
        "home_conversations",
        type_="unique",
    )

    op.alter_column("home_repositories", "workspace_id", nullable=False)
    op.alter_column("home_conversations", "workspace_id", nullable=False)

    op.create_foreign_key(
        "fk_home_repositories_workspace_id_workspaces",
        "home_repositories",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_home_conversations_workspace_id_workspaces",
        "home_conversations",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_unique_constraint(
        "uq_home_repositories_workspace_repository_id",
        "home_repositories",
        ["workspace_id", "repository_id"],
    )
    op.create_unique_constraint(
        "uq_home_conversations_workspace_uid",
        "home_conversations",
        ["workspace_id", "uid"],
    )
    op.create_index(
        "ix_home_repositories_workspace_provider_full_name",
        "home_repositories",
        ["workspace_id", "git_provider", "full_name"],
    )
    op.create_index(
        "ix_home_conversations_workspace_updated_at",
        "home_conversations",
        ["workspace_id", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_home_conversations_workspace_updated_at",
        table_name="home_conversations",
    )
    op.drop_index(
        "ix_home_repositories_workspace_provider_full_name",
        table_name="home_repositories",
    )
    op.drop_constraint(
        "uq_home_conversations_workspace_uid",
        "home_conversations",
        type_="unique",
    )
    op.drop_constraint(
        "uq_home_repositories_workspace_repository_id",
        "home_repositories",
        type_="unique",
    )
    op.drop_constraint(
        "fk_home_conversations_workspace_id_workspaces",
        "home_conversations",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_home_repositories_workspace_id_workspaces",
        "home_repositories",
        type_="foreignkey",
    )
    op.create_unique_constraint(
        "home_conversations_uid_key",
        "home_conversations",
        ["uid"],
    )
    op.create_unique_constraint(
        "home_repositories_repository_id_key",
        "home_repositories",
        ["repository_id"],
    )
    op.drop_column("home_conversations", "workspace_id")
    op.drop_column("home_repositories", "workspace_id")
