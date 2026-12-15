"""enforce runtime and attachment project consistency

Revision ID: 20260807_0038
Revises: 20260807_0037
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260807_0038"
down_revision = "20260807_0037"
branch_labels = None
depends_on = None


OLD_RUNTIME_ATTACHMENT_FK = (
    "agent_runtime_sessions_repository_attachment_id_workspace__fkey"
)
OLD_ATTACHMENT_CHAT_FK = (
    "repository_attachments_chat_session_id_workspace_id_fkey"
)


def upgrade() -> None:
    op.execute(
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
    missing_project = op.get_bind().execute(
        sa.text(
            "select count(*) from repository_attachments where project_id is null"
        )
    ).scalar_one()
    if missing_project:
        raise RuntimeError(
            "Runtime attachment integrity migration blocked: "
            f"{missing_project} repository attachments have no project"
        )

    invalid_binding = op.get_bind().execute(
        sa.text(
            """
            select count(*)
              from repository_attachments attachment
              left join project_repository_bindings binding
                on binding.organization_id = attachment.organization_id
               and binding.project_id = attachment.project_id
               and binding.repository_id = attachment.repository_id
             where binding.id is null
            """
        )
    ).scalar_one()
    if invalid_binding:
        raise RuntimeError(
            "Runtime attachment integrity migration blocked: "
            f"{invalid_binding} attachments violate canonical project repository bindings"
        )

    op.alter_column("repository_attachments", "project_id", nullable=False)
    op.create_unique_constraint(
        "uq_chat_sessions_full_project_scope",
        "chat_sessions",
        ["id", "organization_id", "project_id"],
    )
    op.drop_constraint(
        OLD_ATTACHMENT_CHAT_FK,
        "repository_attachments",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_repository_attachments_chat_project_scope",
        "repository_attachments",
        "chat_sessions",
        ["chat_session_id", "organization_id", "project_id"],
        ["id", "organization_id", "project_id"],
        ondelete="CASCADE",
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_foreign_key(
        "fk_repository_attachments_project_repository_binding",
        "repository_attachments",
        "project_repository_bindings",
        ["organization_id", "project_id", "repository_id"],
        ["organization_id", "project_id", "repository_id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_unique_constraint(
        "uq_repository_attachments_full_project_scope",
        "repository_attachments",
        ["id", "organization_id", "project_id", "repository_id", "chat_session_id"],
    )
    op.drop_constraint(
        OLD_RUNTIME_ATTACHMENT_FK,
        "agent_runtime_sessions",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_agent_runtime_sessions_attachment_scope",
        "agent_runtime_sessions",
        "repository_attachments",
        [
            "repository_attachment_id",
            "organization_id",
            "project_id",
            "repository_id",
            "chat_session_id",
        ],
        ["id", "organization_id", "project_id", "repository_id", "chat_session_id"],
        ondelete="CASCADE",
        deferrable=True,
        initially="DEFERRED",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_agent_runtime_sessions_attachment_scope",
        "agent_runtime_sessions",
        type_="foreignkey",
    )
    op.create_foreign_key(
        OLD_RUNTIME_ATTACHMENT_FK,
        "agent_runtime_sessions",
        "repository_attachments",
        [
            "repository_attachment_id",
            "organization_id",
            "repository_id",
            "chat_session_id",
        ],
        ["id", "organization_id", "repository_id", "chat_session_id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(
        "fk_repository_attachments_project_repository_binding",
        "repository_attachments",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_repository_attachments_chat_project_scope",
        "repository_attachments",
        type_="foreignkey",
    )
    op.create_foreign_key(
        OLD_ATTACHMENT_CHAT_FK,
        "repository_attachments",
        "chat_sessions",
        ["chat_session_id", "organization_id"],
        ["id", "organization_id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(
        "uq_chat_sessions_full_project_scope",
        "chat_sessions",
        type_="unique",
    )
    op.drop_constraint(
        "uq_repository_attachments_full_project_scope",
        "repository_attachments",
        type_="unique",
    )
    op.alter_column("repository_attachments", "project_id", nullable=True)
