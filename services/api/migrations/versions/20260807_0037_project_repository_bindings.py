"""bind each project to one canonical repository

Revision ID: 20260807_0037
Revises: 20260807_0036
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260807_0037"
down_revision = "20260807_0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            update repository_attachments attachment
               set project_id = chat.project_id
              from chat_sessions chat
             where attachment.organization_id = chat.organization_id
               and attachment.chat_session_id = chat.id
               and attachment.project_id is distinct from chat.project_id
            """
        )
    )
    orphaned_attachments = connection.execute(
        sa.text(
            """
            select count(*)
              from repository_attachments attachment
              left join chat_sessions chat
                on chat.organization_id = attachment.organization_id
               and chat.id = attachment.chat_session_id
             where chat.id is null
                or attachment.project_id is null
            """
        )
    ).scalar_one()
    if orphaned_attachments:
        raise RuntimeError(
            "Project repository binding migration blocked: "
            f"{orphaned_attachments} attachments lack an owning project chat"
        )
    conflicting_projects = connection.execute(
        sa.text(
            """
            select count(*)
              from (
                    select organization_id, project_id
                      from repository_attachments
                     where project_id is not null
                     group by organization_id, project_id
                    having count(distinct repository_id) > 1
                   ) conflicts
            """
        )
    ).scalar_one()
    if conflicting_projects:
        raise RuntimeError(
            "Project repository binding migration blocked: "
            f"{conflicting_projects} projects have multiple active repositories"
        )

    op.create_table(
        "project_repository_bindings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("bound_by_user_id", sa.Uuid(), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id", "organization_id"],
            ["platform_repositories.id", "platform_repositories.organization_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["bound_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            name="uq_project_repository_bindings_organization_project",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "repository_id",
            name="uq_project_repository_bindings_scope_repository",
        ),
    )
    op.create_index(
        "ix_project_repository_bindings_organization_repository",
        "project_repository_bindings",
        ["organization_id", "repository_id"],
    )
    op.execute(
        sa.text(
            """
            insert into project_repository_bindings (
                id,
                organization_id,
                project_id,
                repository_id,
                bound_by_user_id,
                created_at,
                updated_at
            )
            select gen_random_uuid(),
                   selected.organization_id,
                   selected.project_id,
                   selected.repository_id,
                   selected.attached_by_user_id,
                   selected.attached_at,
                   selected.attached_at
              from (
                    select distinct on (organization_id, project_id)
                           organization_id,
                           project_id,
                           repository_id,
                           attached_by_user_id,
                           attached_at
                      from repository_attachments
                     where project_id is not null
                     order by organization_id, project_id, attached_at asc, id asc
                   ) selected
            """
        )
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_repository_bindings_organization_repository",
        table_name="project_repository_bindings",
    )
    op.drop_table("project_repository_bindings")
