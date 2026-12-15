"""project issue boards, issues, and comments

Revision ID: 20261210_0059
Revises: 20261204_0058
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261210_0059"
down_revision = "20261204_0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_issue_boards",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_issue_boards_organization_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_issue_boards_created_by_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_issue_boards"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "name",
            name="uq_project_issue_boards_organization_project_name",
        ),
    )
    op.create_index(
        "ix_project_issue_boards_project_created",
        "project_issue_boards",
        ["organization_id", "project_id", "created_at"],
    )

    op.create_table(
        "project_issues",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("board_id", sa.Uuid(), nullable=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=240), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("assignee_user_id", sa.Uuid(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'in_progress', 'paused', 'closed')",
            name="ck_project_issues_status",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_issues_organization_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["board_id"],
            ["project_issue_boards.id"],
            name="fk_project_issues_board",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["assignee_user_id"],
            ["users.id"],
            name="fk_project_issues_assignee_user",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_issues_created_by_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_issues"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "number",
            name="uq_project_issues_organization_project_number",
        ),
    )
    op.create_index(
        "ix_project_issues_project_status_updated",
        "project_issues",
        ["organization_id", "project_id", "status", "updated_at"],
    )
    op.create_index(
        "ix_project_issues_project_assignee",
        "project_issues",
        ["organization_id", "project_id", "assignee_user_id"],
    )
    op.create_index("ix_project_issues_board", "project_issues", ["board_id"])

    op.create_table(
        "project_issue_comments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("issue_id", sa.Uuid(), nullable=False),
        sa.Column("author_user_id", sa.Uuid(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["issue_id"],
            ["project_issues.id"],
            name="fk_project_issue_comments_issue",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["author_user_id"],
            ["users.id"],
            name="fk_project_issue_comments_author_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_issue_comments"),
    )
    op.create_index(
        "ix_project_issue_comments_issue_created",
        "project_issue_comments",
        ["issue_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_issue_comments_issue_created", table_name="project_issue_comments")
    op.drop_table("project_issue_comments")
    op.drop_index("ix_project_issues_board", table_name="project_issues")
    op.drop_index("ix_project_issues_project_assignee", table_name="project_issues")
    op.drop_index("ix_project_issues_project_status_updated", table_name="project_issues")
    op.drop_table("project_issues")
    op.drop_index("ix_project_issue_boards_project_created", table_name="project_issue_boards")
    op.drop_table("project_issue_boards")
