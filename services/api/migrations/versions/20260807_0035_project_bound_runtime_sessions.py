"""bind durable runtime sessions to their exact project

Revision ID: 20260807_0035
Revises: 20260807_0034
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260807_0035"
down_revision = "20260807_0034"
branch_labels = None
depends_on = None


ACTIVE_RUNTIME_PREDICATE = (
    "status IN ('resolving', 'launching', 'online', 'stopping', 'stop_failed')"
)


def upgrade() -> None:
    op.add_column(
        "agent_runtime_sessions",
        sa.Column("project_id", sa.Uuid(), nullable=True),
    )
    op.execute(
        sa.text(
            """
            update agent_runtime_sessions runtime
               set project_id = chat.project_id
              from chat_sessions chat
             where runtime.organization_id = chat.organization_id
               and runtime.chat_session_id = chat.id
               and runtime.project_id is null
            """
        )
    )
    missing = op.get_bind().execute(
        sa.text(
            "select count(*) from agent_runtime_sessions where project_id is null"
        )
    ).scalar_one()
    if missing:
        raise RuntimeError(
            "Project binding migration blocked: "
            f"agent_runtime_sessions has {missing} unbound rows"
        )

    op.alter_column("agent_runtime_sessions", "project_id", nullable=False)
    op.create_foreign_key(
        "fk_agent_runtime_sessions_organization_project",
        "agent_runtime_sessions",
        "projects",
        ["organization_id", "project_id"],
        ["organization_id", "id"],
        ondelete="RESTRICT",
    )
    op.drop_index(
        "ix_agent_runtime_sessions_room_created",
        table_name="agent_runtime_sessions",
    )
    op.create_index(
        "ix_agent_runtime_sessions_room_created",
        "agent_runtime_sessions",
        ["organization_id", "project_id", "chat_session_id", "created_at"],
    )
    op.drop_index(
        "uq_agent_runtime_sessions_active_workspace_actor",
        table_name="agent_runtime_sessions",
    )
    op.create_index(
        "uq_agent_runtime_sessions_active_org_project_actor",
        "agent_runtime_sessions",
        ["organization_id", "project_id", "actor_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE_RUNTIME_PREDICATE),
    )


def downgrade() -> None:
    conflicting_actor_leases = op.get_bind().execute(
        sa.text(
            f"""
            select count(*)
              from (
                    select organization_id, actor_id
                      from agent_runtime_sessions
                     where {ACTIVE_RUNTIME_PREDICATE}
                     group by organization_id, actor_id
                    having count(*) > 1
                   ) conflicts
            """
        )
    ).scalar_one()
    if conflicting_actor_leases:
        raise RuntimeError(
            "Project runtime downgrade blocked: "
            f"{conflicting_actor_leases} organization/actor pairs have active leases "
            "in multiple projects"
        )

    op.drop_index(
        "uq_agent_runtime_sessions_active_org_project_actor",
        table_name="agent_runtime_sessions",
    )
    op.create_index(
        "uq_agent_runtime_sessions_active_workspace_actor",
        "agent_runtime_sessions",
        ["organization_id", "actor_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE_RUNTIME_PREDICATE),
    )
    op.drop_index(
        "ix_agent_runtime_sessions_room_created",
        table_name="agent_runtime_sessions",
    )
    op.create_index(
        "ix_agent_runtime_sessions_room_created",
        "agent_runtime_sessions",
        ["organization_id", "chat_session_id", "created_at"],
    )
    op.drop_constraint(
        "fk_agent_runtime_sessions_organization_project",
        "agent_runtime_sessions",
        type_="foreignkey",
    )
    op.drop_column("agent_runtime_sessions", "project_id")
