"""Store references to verified organization runtime setup objects."""

from alembic import op

revision = "20261216_0069"
down_revision = "20261216_0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE organization_harness_offers
            ADD COLUMN setup_id uuid,
            ADD COLUMN setup_model_id varchar(512),
            ADD COLUMN setup_operation_sha256 varchar(64),
            ADD CONSTRAINT ck_org_offer_setup_model CHECK (setup_id IS NOT NULL OR setup_model_id IS NULL)
    """)
    op.execute("""
        ALTER TABLE project_harness_selections
            ADD COLUMN setup_id uuid,
            ADD COLUMN setup_operation_sha256 varchar(64)
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE project_harness_selections
            DROP COLUMN setup_operation_sha256,
            DROP COLUMN setup_id
    """)
    op.execute("""
        ALTER TABLE organization_harness_offers
            DROP CONSTRAINT ck_org_offer_setup_model,
            DROP COLUMN setup_operation_sha256,
            DROP COLUMN setup_model_id,
            DROP COLUMN setup_id
    """)
