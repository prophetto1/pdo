"""rename the built-in local owner account to PDO

Revision ID: 20260807_0036
Revises: 20260807_0035
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260807_0036"
down_revision = "20260807_0035"
branch_labels = None
depends_on = None


LEGACY_EMAIL = "owner@local.pdo"
PDO_EMAIL = "owner@local.pdo"


def _rename_email(source: str, target: str) -> None:
    connection = op.get_bind()
    source_user_id = connection.execute(
        sa.text("select id from users where email_normalized = :email"),
        {"email": source},
    ).scalar_one_or_none()
    if source_user_id is None:
        return

    target_user_id = connection.execute(
        sa.text("select id from users where email_normalized = :email"),
        {"email": target},
    ).scalar_one_or_none()
    if target_user_id is not None and target_user_id != source_user_id:
        raise RuntimeError(
            f"Internal owner email migration blocked: both {source} and {target} exist"
        )

    credential_conflicts = connection.execute(
        sa.text(
            """
            select count(*)
              from auth_credentials
             where email_normalized = :target
               and user_id <> :source_user_id
            """
        ),
        {"target": target, "source_user_id": source_user_id},
    ).scalar_one()
    if credential_conflicts:
        raise RuntimeError(
            f"Internal owner email migration blocked: credentials already use {target}"
        )

    connection.execute(
        sa.text(
            """
            update auth_credentials
               set email_normalized = :target,
                   updated_at = now()
             where user_id = :source_user_id
               and email_normalized = :source
            """
        ),
        {
            "source": source,
            "target": target,
            "source_user_id": source_user_id,
        },
    )
    connection.execute(
        sa.text(
            """
            update users
               set email_normalized = :target,
                   updated_at = now()
             where id = :source_user_id
            """
        ),
        {"target": target, "source_user_id": source_user_id},
    )


def upgrade() -> None:
    _rename_email(LEGACY_EMAIL, PDO_EMAIL)


def downgrade() -> None:
    _rename_email(PDO_EMAIL, LEGACY_EMAIL)

