"""bind sessions and library records to an organization project

Revision ID: 20260807_0034
Revises: 20260807_0033
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260807_0034"
down_revision = "20260807_0033"
branch_labels = None
depends_on = None


PROJECT_BOUND_TABLES = (
    (
        "chat_sessions",
        "fk_chat_sessions_project_id_workspace_projects",
        "fk_chat_sessions_org_project",
    ),
    (
        "organization_library_upload_reservations",
        "fk_wlur_project",
        "fk_org_library_reservations_project",
    ),
    (
        "organization_library_assets",
        "fk_wla_project",
        "fk_org_library_assets_project",
    ),
)


def _backfill_default_project(table_name: str) -> None:
    op.execute(
        sa.text(
            f"""
            update {table_name} item
               set project_id = project.id
              from projects project
             where item.organization_id = project.organization_id
               and item.project_id is null
               and project.is_default = true
               and project.status = 'active'
            """
        )
    )


def upgrade() -> None:
    op.add_column("agent_definitions", sa.Column("project_id", sa.Uuid(), nullable=True))
    _backfill_default_project("agent_definitions")
    agent_missing = op.get_bind().execute(
        sa.text("select count(*) from agent_definitions where project_id is null")
    ).scalar_one()
    if agent_missing:
        raise RuntimeError(
            f"Project binding migration blocked: agent_definitions has {agent_missing} unbound rows"
        )
    op.alter_column("agent_definitions", "project_id", nullable=False)
    op.create_foreign_key(
        "fk_agent_definitions_organization_project",
        "agent_definitions",
        "projects",
        ["organization_id", "project_id"],
        ["organization_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_agent_definitions_organization_project",
        "agent_definitions",
        ["organization_id", "project_id", "updated_at"],
    )
    op.drop_constraint(
        "uq_agent_definitions_workspace_public",
        "agent_definitions",
        type_="unique",
    )
    op.drop_constraint(
        "uq_agent_definitions_workspace_name",
        "agent_definitions",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_agent_definitions_project_public",
        "agent_definitions",
        ["organization_id", "project_id", "public_id"],
    )
    op.create_unique_constraint(
        "uq_agent_definitions_project_name",
        "agent_definitions",
        ["organization_id", "project_id", "name"],
    )

    for table_name, _, _ in PROJECT_BOUND_TABLES:
        _backfill_default_project(table_name)

    connection = op.get_bind()
    for table_name, _, _ in PROJECT_BOUND_TABLES:
        missing = connection.execute(
            sa.text(f"select count(*) from {table_name} where project_id is null")
        ).scalar_one()
        if missing:
            raise RuntimeError(
                f"Project binding migration blocked: {table_name} has {missing} unbound rows"
            )

    for table_name, old_constraint, new_constraint in PROJECT_BOUND_TABLES:
        op.drop_constraint(old_constraint, table_name, type_="foreignkey")
        op.alter_column(table_name, "project_id", nullable=False)
        op.create_foreign_key(
            new_constraint,
            table_name,
            "projects",
            ["organization_id", "project_id"],
            ["organization_id", "id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    for table_name, old_constraint, new_constraint in reversed(PROJECT_BOUND_TABLES):
        op.drop_constraint(
            new_constraint,
            table_name,
            type_="foreignkey",
        )
        op.alter_column(table_name, "project_id", nullable=True)
        op.create_foreign_key(
            old_constraint,
            table_name,
            "projects",
            ["project_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.drop_constraint(
        "uq_agent_definitions_project_name",
        "agent_definitions",
        type_="unique",
    )
    op.drop_constraint(
        "uq_agent_definitions_project_public",
        "agent_definitions",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_agent_definitions_workspace_name",
        "agent_definitions",
        ["organization_id", "name"],
    )
    op.create_unique_constraint(
        "uq_agent_definitions_workspace_public",
        "agent_definitions",
        ["organization_id", "public_id"],
    )
    op.drop_index(
        "ix_agent_definitions_organization_project",
        table_name="agent_definitions",
    )
    op.drop_constraint(
        "fk_agent_definitions_organization_project",
        "agent_definitions",
        type_="foreignkey",
    )
    op.drop_column("agent_definitions", "project_id")
