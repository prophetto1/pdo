"""short workspace and session route ids

Revision ID: 20260616_0013
Revises: 20260616_0012
Create Date: 2026-06-16
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260616_0013"
down_revision = "20260616_0012"
branch_labels = None
depends_on = None


def _table_exists(connection, table_name: str) -> bool:
    inspector = sa.inspect(connection)
    return table_name in inspector.get_table_names()


def upgrade() -> None:
    connection = op.get_bind()

    if _table_exists(connection, "workspaces"):
        connection.execute(
            sa.text(
                """
                UPDATE workspaces
                SET public_id = substr(public_id, 5)
                WHERE substr(public_id, 1, 4) = 'wsp_'
                """
            )
        )

    if _table_exists(connection, "chat_sessions"):
        connection.execute(
            sa.text(
                """
                UPDATE chat_sessions
                SET session_hash = substr(session_hash, 6)
                WHERE substr(session_hash, 1, 5) = 'sess_'
                """
            )
        )

    if _table_exists(connection, "home_conversations"):
        connection.execute(
            sa.text(
                """
                UPDATE home_conversations
                SET uid = substr(uid, 6)
                WHERE substr(uid, 1, 5) = 'sess_'
                """
            )
        )
        connection.execute(
            sa.text(
                """
                UPDATE home_conversations
                SET url = replace(replace(replace(url, '/sessions/sess_', '/s/'), '/sessions/', '/s/'), '/s/sess_', '/s/')
                WHERE url LIKE '%/sessions/%' OR url LIKE '%/s/sess_%'
                """
            )
        )
        connection.execute(
            sa.text(
                """
                UPDATE home_conversations
                SET url = replace(url, '/w/wsp_', '/w/')
                WHERE url LIKE '/w/wsp_%'
                """
            )
        )


def downgrade() -> None:
    connection = op.get_bind()

    if _table_exists(connection, "home_conversations"):
        connection.execute(
            sa.text(
                """
                UPDATE home_conversations
                SET url = replace(url, '/s/', '/sessions/sess_')
                WHERE url LIKE '%/s/%'
                """
            )
        )
        connection.execute(
            sa.text(
                """
                UPDATE home_conversations
                SET uid = 'sess_' || uid
                WHERE substr(uid, 1, 5) != 'sess_'
                """
            )
        )

    if _table_exists(connection, "chat_sessions"):
        connection.execute(
            sa.text(
                """
                UPDATE chat_sessions
                SET session_hash = 'sess_' || session_hash
                WHERE substr(session_hash, 1, 5) != 'sess_'
                """
            )
        )

    if _table_exists(connection, "workspaces"):
        connection.execute(
            sa.text(
                """
                UPDATE workspaces
                SET public_id = 'wsp_' || public_id
                WHERE public_id != 'local' AND substr(public_id, 1, 4) != 'wsp_'
                """
            )
        )
