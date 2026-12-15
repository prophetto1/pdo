"""index repository-local PDO agent bundles

Revision ID: 20260807_0039
Revises: 20260807_0038
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260807_0039"
down_revision = "20260807_0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_definitions",
        sa.Column(
            "repository_agent_path",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "agent_definitions",
        sa.Column(
            "manifest_sha256",
            sa.String(length=64),
            nullable=False,
            server_default="",
        ),
    )
    op.create_check_constraint(
        "ck_agent_definitions_manifest_sha256",
        "agent_definitions",
        "manifest_sha256 = '' or manifest_sha256 ~ '^[0-9a-f]{64}$'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_agent_definitions_manifest_sha256",
        "agent_definitions",
        type_="check",
    )
    op.drop_column("agent_definitions", "manifest_sha256")
    op.drop_column("agent_definitions", "repository_agent_path")
