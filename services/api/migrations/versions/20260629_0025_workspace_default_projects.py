"""add workspace default project marker

Revision ID: 20260629_0025
Revises: 20260629_0024
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op


revision = "20260629_0025"
down_revision = "20260629_0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspace_projects",
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    connection = op.get_bind()
    workspaces = connection.execute(
        sa.text("select id, created_by_user_id from workspaces")
    ).mappings()
    for workspace in workspaces:
        workspace_id = workspace["id"]
        default_project = connection.execute(
            sa.text(
                """
                select id
                from workspace_projects
                where workspace_id = :workspace_id and is_default = true and status = 'active'
                order by created_at asc
                limit 1
                """
            ),
            {"workspace_id": workspace_id},
        ).scalar_one_or_none()
        if default_project is None:
            default_project = uuid.uuid4()
            connection.execute(
                sa.text(
                    """
                    insert into workspace_projects (
                        id,
                        workspace_id,
                        created_by_user_id,
                        name,
                        description,
                        objectives,
                        status,
                        is_default,
                        created_at,
                        updated_at
                    )
                    values (
                        :id,
                        :workspace_id,
                        :created_by_user_id,
                        'Default project',
                        'Default project group for normal workspace sessions.',
                        '',
                        'active',
                        true,
                        now(),
                        now()
                    )
                    """
                ),
                {
                    "id": default_project,
                    "workspace_id": workspace_id,
                    "created_by_user_id": workspace["created_by_user_id"],
                },
            )
        connection.execute(
            sa.text(
                """
                update chat_sessions
                set project_id = :project_id
                where workspace_id = :workspace_id and project_id is null
                """
            ),
            {"project_id": default_project, "workspace_id": workspace_id},
        )
    op.create_index(
        "uq_workspace_projects_workspace_default",
        "workspace_projects",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )


def downgrade() -> None:
    op.drop_index("uq_workspace_projects_workspace_default", table_name="workspace_projects")
    op.drop_column("workspace_projects", "is_default")
