"""enforce one project owner for each repository

Revision ID: 20260824_0052
Revises: 20260824_0051
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260824_0052"
down_revision = "20260824_0051"
branch_labels = None
depends_on = None


CONSTRAINT_NAME = "uq_project_repository_bindings_organization_repository"


def upgrade() -> None:
    connection = op.get_bind()
    conflicting_repositories = connection.execute(
        sa.text(
            """
            select count(*)
              from (
                    select organization_id, repository_id
                      from project_repository_bindings
                     group by organization_id, repository_id
                    having count(distinct project_id) > 1
                   ) conflicts
            """
        )
    ).scalar_one()
    if conflicting_repositories:
        raise RuntimeError(
            "Project repository ownership migration blocked: "
            f"{conflicting_repositories} repositories are bound to multiple projects"
        )

    op.create_unique_constraint(
        CONSTRAINT_NAME,
        "project_repository_bindings",
        ["organization_id", "repository_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        CONSTRAINT_NAME,
        "project_repository_bindings",
        type_="unique",
    )
