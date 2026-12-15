"""Store one expiring operator-issued grant for hosted first-owner activation."""

import sqlalchemy as sa
from alembic import op

revision = "20261204_0058"
down_revision = "20261203_0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "hosted_owner_activation_grant",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("token_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_hosted_owner_activation_singleton"),
        sa.CheckConstraint("length(token_digest) = 64", name="ck_hosted_owner_activation_digest"),
    )


def downgrade() -> None:
    op.drop_table("hosted_owner_activation_grant")
