"""Record idempotent organization creation receipts for owner-scoped creation."""

from alembic import op

revision = "20261217_0070"
down_revision = "20261216_0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE organization_creation_receipts (
            id uuid PRIMARY KEY,
            actor_user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            source_organization_id uuid REFERENCES organizations(id) ON DELETE SET NULL,
            source_organization_public_id varchar(80) NOT NULL,
            name_fingerprint varchar(64) NOT NULL,
            idempotency_key_hash varchar(64) NOT NULL,
            target_organization_id uuid REFERENCES organizations(id) ON DELETE SET NULL,
            target_organization_public_id varchar(80) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_organization_creation_receipts_actor_key
                UNIQUE (actor_user_id, idempotency_key_hash),
            CONSTRAINT ck_organization_creation_receipts_key_hash
                CHECK (length(idempotency_key_hash) = 64),
            CONSTRAINT ck_organization_creation_receipts_name_fingerprint
                CHECK (length(name_fingerprint) = 64)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE organization_creation_receipts")
