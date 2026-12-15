"""project-scoped local-runtime enrollment, bindings, and server outbox

Revision ID: 20260824_0050
Revises: 20260813_0049
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260824_0050"
down_revision = "20260813_0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "local_runtime_enrollments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=80), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "public_id LIKE 'lre\\_%' ESCAPE '\\'",
            name="ck_local_runtime_enrollments_public_id",
        ),
        sa.CheckConstraint(
            "secret_hash ~ '^[0-9a-f]{64}$'",
            name="ck_local_runtime_enrollments_secret_hash",
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name="ck_local_runtime_enrollments_expiry",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_local_runtime_enrollments_project_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_local_runtime_enrollments_public_id"),
        sa.UniqueConstraint("secret_hash", name="uq_local_runtime_enrollments_secret_hash"),
    )
    op.create_index(
        "ix_local_runtime_enrollments_expiry_consumed",
        "local_runtime_enrollments",
        ["expires_at", "consumed_at"],
    )
    op.create_index(
        "ix_local_runtime_enrollments_scope_created",
        "local_runtime_enrollments",
        ["organization_id", "project_id", "created_at"],
    )

    op.create_table(
        "local_runtime_bindings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=80), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("machine_label", sa.String(length=160), nullable=False),
        sa.Column("runtime_platform", sa.String(length=32), nullable=False),
        sa.Column("runtime_version", sa.String(length=64), nullable=False),
        sa.Column("protocol_version", sa.Integer(), nullable=False),
        sa.Column("credential_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "last_accepted_client_sequence",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("last_accepted_client_message_id", sa.String(length=36), nullable=True),
        sa.Column(
            "next_server_sequence",
            sa.BigInteger(),
            nullable=False,
            server_default="1",
        ),
        sa.Column(
            "last_acknowledged_server_sequence",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("last_connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_disconnected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("revocation_reason", sa.String(length=400), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "public_id LIKE 'lrb\\_%' ESCAPE '\\'",
            name="ck_local_runtime_bindings_public_id",
        ),
        sa.CheckConstraint(
            "credential_hash ~ '^[0-9a-f]{64}$'",
            name="ck_local_runtime_bindings_credential_hash",
        ),
        sa.CheckConstraint(
            "runtime_platform = 'windows'",
            name="ck_local_runtime_bindings_platform",
        ),
        sa.CheckConstraint(
            "protocol_version = 1",
            name="ck_local_runtime_bindings_protocol_version",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked')",
            name="ck_local_runtime_bindings_status",
        ),
        sa.CheckConstraint(
            "last_accepted_client_sequence >= 0 AND next_server_sequence > 0 "
            "AND last_acknowledged_server_sequence >= 0 "
            "AND last_acknowledged_server_sequence < next_server_sequence",
            name="ck_local_runtime_bindings_sequences",
        ),
        sa.CheckConstraint(
            "(status = 'active' AND revoked_at IS NULL AND revoked_by_user_id IS NULL "
            "AND revocation_reason IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL "
            "AND revoked_by_user_id IS NOT NULL AND revocation_reason IS NOT NULL)",
            name="ck_local_runtime_bindings_revocation",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(capabilities) = 'array' AND jsonb_array_length(capabilities) > 0",
            name="ck_local_runtime_bindings_capabilities",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_local_runtime_bindings_project_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_local_runtime_bindings_public_id"),
        sa.UniqueConstraint(
            "credential_hash",
            name="uq_local_runtime_bindings_credential_hash",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "installation_id",
            name="uq_local_runtime_bindings_scope_installation",
        ),
    )
    op.create_index(
        "ix_local_runtime_bindings_scope_status",
        "local_runtime_bindings",
        ["organization_id", "project_id", "status"],
    )

    op.create_table(
        "local_runtime_server_frames",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("binding_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.String(length=36), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("frame_kind", sa.String(length=32), nullable=False),
        sa.Column("serialized_frame", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "sequence > 0",
            name="ck_local_runtime_server_frames_sequence",
        ),
        sa.CheckConstraint(
            "frame_kind IN ('diagnostic_request', 'revoke_notice')",
            name="ck_local_runtime_server_frames_kind",
        ),
        sa.CheckConstraint(
            "octet_length(serialized_frame) BETWEEN 1 AND 1048576",
            name="ck_local_runtime_server_frames_size",
        ),
        sa.ForeignKeyConstraint(
            ["binding_id"],
            ["local_runtime_bindings.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "binding_id",
            "message_id",
            name="uq_local_runtime_server_frames_binding_message",
        ),
        sa.UniqueConstraint(
            "binding_id",
            "sequence",
            name="uq_local_runtime_server_frames_binding_sequence",
        ),
    )
    op.create_index(
        "ix_local_runtime_server_frames_unacknowledged",
        "local_runtime_server_frames",
        ["binding_id", "sequence"],
        postgresql_where=sa.text("acknowledged_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_local_runtime_server_frames_unacknowledged",
        table_name="local_runtime_server_frames",
    )
    op.drop_table("local_runtime_server_frames")
    op.drop_index(
        "ix_local_runtime_bindings_scope_status",
        table_name="local_runtime_bindings",
    )
    op.drop_table("local_runtime_bindings")
    op.drop_index(
        "ix_local_runtime_enrollments_scope_created",
        table_name="local_runtime_enrollments",
    )
    op.drop_index(
        "ix_local_runtime_enrollments_expiry_consumed",
        table_name="local_runtime_enrollments",
    )
    op.drop_table("local_runtime_enrollments")
