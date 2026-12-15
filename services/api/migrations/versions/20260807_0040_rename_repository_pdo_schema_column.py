"""rename the repository PDO schema-version column

Revision ID: 20260807_0040
Revises: 20260807_0039
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260807_0040"
down_revision = "20260807_0039"
branch_labels = None
depends_on = None


def _column_names() -> set[str]:
    return {
        str(column["name"])
        for column in sa.inspect(op.get_bind()).get_columns("platform_repositories")
    }


def _legacy_schema_version_column(columns: set[str]) -> str | None:
    legacy_schema_columns = sorted(
        name
        for name in columns
        if name.endswith("_schema_version") and name != "pdo_schema_version"
    )
    return legacy_schema_columns[0] if legacy_schema_columns else None


def upgrade() -> None:
    columns = _column_names()
    canonical_name = "pdo_schema_version"
    legacy_name = _legacy_schema_version_column(columns)
    if legacy_name is None and canonical_name in columns:
        return
    if legacy_name is not None and canonical_name not in columns:
        op.alter_column(
            "platform_repositories",
            legacy_name,
            new_column_name=canonical_name,
            existing_type=sa.Integer(),
            existing_nullable=True,
        )
        return
    if legacy_name is not None and canonical_name in columns:
        op.execute(
            sa.text(
                "UPDATE platform_repositories "
                f"SET pdo_schema_version = COALESCE(pdo_schema_version, {legacy_name})"
            )
        )
        op.drop_column("platform_repositories", legacy_name)
        return
    if canonical_name not in columns:
        op.add_column(
            "platform_repositories",
            sa.Column(canonical_name, sa.Integer(), nullable=True),
        )


def downgrade() -> None:
    return
