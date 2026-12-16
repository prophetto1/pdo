"""Organization harness offers and explicit project choices, independent of AC."""

from alembic import op
import sqlalchemy as sa


revision = "20261216_0067"
down_revision = "20261215_0066"
branch_labels = None
depends_on = None


def _choice_columns(prefix: str):
    return (
        sa.Column("harness_id", sa.String(64), primary_key=True),
        sa.Column("provider_key", sa.String(80), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("version > 0", name=f"ck_{prefix}_version"),
        sa.CheckConstraint("length(harness_id) > 0 AND length(provider_key) > 0", name=f"ck_{prefix}_key"),
    )


def upgrade() -> None:
    op.create_table(
        "organization_harness_offers",
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        *_choice_columns("org_offer"),
    )
    op.create_table(
        "project_harness_selections",
        sa.Column("organization_id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        *_choice_columns("project_selection"),
        sa.Column("offer_version", sa.Integer(), nullable=False),
        sa.CheckConstraint("offer_version > 0", name="ck_project_selection_offer_version"),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"], ["projects.organization_id", "projects.id"],
            name="fk_selection_project", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "harness_id", "provider_key"],
            ["organization_harness_offers.organization_id", "organization_harness_offers.harness_id",
             "organization_harness_offers.provider_key"],
            name="fk_selection_offer", ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("project_harness_selections")
    op.drop_table("organization_harness_offers")
