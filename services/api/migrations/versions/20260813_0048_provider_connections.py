"""canonical organization provider connections and Service Roles

Revision ID: 20260813_0048
Revises: 20260811_0047
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260813_0048"
down_revision = "20260811_0047"
branch_labels = None
depends_on = None


CAPABILITY_CHECK = "capability IN ('llm', 'stt', 'tts')"
TARGET_FINGERPRINT_CHECK = "target_fingerprint ~ '^[0-9a-f]{64}$'"


def _legacy_owner(bind) -> tuple[object, object] | None:
    legacy_count = bind.execute(sa.text("SELECT count(*) FROM model_providers")).scalar_one()
    if legacy_count == 0:
        return None
    organizations = (
        bind.execute(sa.text("SELECT id FROM organizations WHERE status = 'active' ORDER BY id"))
        .scalars()
        .all()
    )
    if len(organizations) != 1:
        raise RuntimeError(
            "provider migration requires exactly one active local organization when legacy rows exist"
        )
    organization_id = organizations[0]
    owners = (
        bind.execute(
            sa.text(
                """
            SELECT user_id
            FROM organization_memberships
            WHERE organization_id = :organization_id
              AND role = 'owner'
              AND status = 'active'
            ORDER BY user_id
            """
            ),
            {"organization_id": organization_id},
        )
        .scalars()
        .all()
    )
    if len(owners) != 1:
        raise RuntimeError(
            "provider migration requires exactly one active owner for the local organization"
        )
    return organization_id, owners[0]


def upgrade() -> None:
    bind = op.get_bind()

    for column in (
        sa.Column("public_id", sa.String(length=64), nullable=True),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("label", sa.String(length=120), nullable=True),
        sa.Column("provider_id", sa.String(length=120), nullable=True),
        sa.Column("connection_kind", sa.String(length=32), nullable=True),
        sa.Column("auth_method_id", sa.String(length=120), nullable=True),
        sa.Column("endpoint_profile_id", sa.String(length=120), nullable=True),
        sa.Column("runtime_profile_id", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("last_error_code", sa.String(length=120), nullable=True),
        sa.Column("credential_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=True, server_default="1"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
    ):
        op.add_column("model_providers", column)

    owner = _legacy_owner(bind)
    if owner is not None:
        organization_id, owner_user_id = owner
        bind.execute(
            sa.text(
                """
                UPDATE model_providers
                SET public_id = 'pc_' || lower(replace(uid, '-', '')),
                    organization_id = :organization_id,
                    label = btrim(name),
                    provider_id = lower(btrim(provider)),
                    connection_kind = 'api',
                    auth_method_id = 'legacy.env-name',
                    status = 'needs_migration',
                    last_error_code = CASE WHEN enabled
                        THEN 'legacy.previously-enabled'
                        ELSE 'legacy.previously-disabled'
                    END,
                    enabled = false,
                    version = 1,
                    created_by_user_id = :owner_user_id,
                    updated_by_user_id = :owner_user_id
                """
            ),
            {"organization_id": organization_id, "owner_user_id": owner_user_id},
        )

    for column_name in (
        "public_id",
        "organization_id",
        "label",
        "provider_id",
        "connection_kind",
        "auth_method_id",
        "status",
        "version",
        "created_by_user_id",
        "updated_by_user_id",
    ):
        op.alter_column("model_providers", column_name, nullable=False)

    op.create_foreign_key(
        "fk_model_providers_organization",
        "model_providers",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_model_providers_created_by_user",
        "model_providers",
        "users",
        ["created_by_user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_model_providers_updated_by_user",
        "model_providers",
        "users",
        ["updated_by_user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_model_providers_connection_kind",
        "model_providers",
        "connection_kind IN ('api', 'subscription_runtime', 'gateway', 'local_runtime')",
    )
    op.create_check_constraint(
        "ck_model_providers_status",
        "model_providers",
        "status IN ('needs_migration', 'disconnected', 'connected', 'revoked', 'disabled', 'error')",
    )
    op.create_check_constraint("ck_model_providers_version", "model_providers", "version > 0")
    op.create_check_constraint(
        "ck_model_providers_profile_shape",
        "model_providers",
        "((connection_kind IN ('subscription_runtime', 'local_runtime') "
        "AND runtime_profile_id IS NOT NULL AND endpoint_profile_id IS NULL) OR "
        "(connection_kind IN ('api', 'gateway') AND runtime_profile_id IS NULL))",
    )
    op.create_unique_constraint(
        "uq_model_providers_id_organization",
        "model_providers",
        ["id", "organization_id"],
    )
    op.create_index("uq_model_providers_public_id", "model_providers", ["public_id"], unique=True)
    op.create_index(
        "uq_model_providers_org_label_ci",
        "model_providers",
        ["organization_id", sa.text("lower(label)")],
        unique=True,
    )
    op.create_index(
        "ix_model_providers_org_enabled",
        "model_providers",
        ["organization_id", "enabled"],
    )
    op.create_index(
        "ix_model_providers_org_provider",
        "model_providers",
        ["organization_id", "provider_id"],
    )

    op.create_table(
        "provider_connection_capabilities",
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("capability", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(CAPABILITY_CHECK, name="ck_provider_connection_capabilities_value"),
        sa.ForeignKeyConstraint(["connection_id"], ["model_providers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("connection_id", "capability"),
    )
    op.create_index(
        "ix_provider_connection_capabilities_capability",
        "provider_connection_capabilities",
        ["capability", "connection_id"],
    )
    if owner is not None:
        bind.execute(
            sa.text(
                """
                INSERT INTO provider_connection_capabilities
                    (connection_id, capability, created_at)
                SELECT id, 'llm', now() FROM model_providers
                """
            )
        )

    op.create_table(
        "provider_connection_secrets",
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("credential_schema_id", sa.String(length=120), nullable=False),
        sa.Column("credential_schema_version", sa.Integer(), nullable=False),
        sa.Column("algorithm", sa.String(length=32), nullable=False),
        sa.Column("key_version", sa.String(length=64), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("rotated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "rotated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("algorithm = 'AES-256-GCM'", name="ck_provider_secrets_algorithm"),
        sa.CheckConstraint("octet_length(nonce) = 12", name="ck_provider_secrets_nonce_length"),
        sa.CheckConstraint(
            "octet_length(ciphertext) BETWEEN 17 AND 65536",
            name="ck_provider_secrets_ciphertext_length",
        ),
        sa.CheckConstraint(
            "credential_schema_version > 0 AND version > 0",
            name="ck_provider_secrets_versions",
        ),
        sa.ForeignKeyConstraint(["connection_id"], ["model_providers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["rotated_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("connection_id"),
    )
    bind.execute(
        sa.text(
            """
            CREATE FUNCTION pdo_enforce_provider_secret_connection_kind()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            DECLARE
                resolved_connection_kind text;
            BEGIN
                SELECT connection_kind
                INTO resolved_connection_kind
                FROM model_providers
                WHERE id = NEW.connection_id;

                IF resolved_connection_kind IS NULL
                   OR resolved_connection_kind NOT IN ('api', 'gateway') THEN
                    RAISE EXCEPTION 'provider secret requires an api or gateway connection'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    bind.execute(
        sa.text(
            """
            CREATE TRIGGER trg_provider_secret_connection_kind
            BEFORE INSERT OR UPDATE ON provider_connection_secrets
            FOR EACH ROW
            EXECUTE FUNCTION pdo_enforce_provider_secret_connection_kind()
            """
        )
    )
    bind.execute(
        sa.text(
            """
            CREATE FUNCTION pdo_guard_provider_connection_kind_change()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF NEW.connection_kind NOT IN ('api', 'gateway')
                   AND EXISTS (
                       SELECT 1
                       FROM provider_connection_secrets
                       WHERE connection_id = NEW.id
                   ) THEN
                    RAISE EXCEPTION 'provider connection with a secret must remain api or gateway'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    bind.execute(
        sa.text(
            """
            CREATE TRIGGER trg_provider_connection_kind_secret_guard
            BEFORE UPDATE OF connection_kind ON model_providers
            FOR EACH ROW
            EXECUTE FUNCTION pdo_guard_provider_connection_kind_change()
            """
        )
    )

    op.create_table(
        "provider_connection_verifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=64), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("connection_version", sa.Integer(), nullable=False),
        sa.Column("capability", sa.String(length=16), nullable=False),
        sa.Column("target_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("catalog_composition_revision", sa.String(length=256), nullable=False),
        sa.Column("descriptor_revision", sa.String(length=256), nullable=False),
        sa.Column("adapter_id", sa.String(length=128), nullable=False),
        sa.Column("adapter_hash", sa.String(length=64), nullable=False),
        sa.Column("runtime_revision", sa.String(length=256), nullable=False),
        sa.Column("policy_revision", sa.String(length=256), nullable=False),
        sa.Column("verification_kind", sa.String(length=16), nullable=False),
        sa.Column("prerequisites", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("safe_error_code", sa.String(length=120), nullable=True),
        sa.Column("verifier_version", sa.String(length=120), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(CAPABILITY_CHECK, name="ck_provider_verifications_capability"),
        sa.CheckConstraint(TARGET_FINGERPRINT_CHECK, name="ck_provider_verifications_target"),
        sa.CheckConstraint(
            "adapter_hash ~ '^[0-9a-f]{64}$'", name="ck_provider_verifications_adapter_hash"
        ),
        sa.CheckConstraint(
            "verification_kind IN ('runtime', 'voice')",
            name="ck_provider_verifications_kind",
        ),
        sa.CheckConstraint(
            "(passed AND safe_error_code IS NULL) OR (NOT passed AND safe_error_code IS NOT NULL)",
            name="ck_provider_verifications_result",
        ),
        sa.ForeignKeyConstraint(["connection_id"], ["model_providers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_provider_verifications_public_id"),
    )
    op.create_index(
        "ix_provider_verifications_connection_target_created",
        "provider_connection_verifications",
        ["connection_id", "capability", "target_fingerprint", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_provider_verifications_adapter",
        "provider_connection_verifications",
        ["adapter_id", "adapter_hash"],
    )

    op.create_table(
        "organization_catalog_target_policies",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("target_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("capability", sa.String(length=16), nullable=False),
        sa.Column("target", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("catalog_composition_revision", sa.String(length=256), nullable=False),
        sa.Column("component_revision", sa.String(length=256), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(CAPABILITY_CHECK, name="ck_catalog_target_policies_capability"),
        sa.CheckConstraint(TARGET_FINGERPRINT_CHECK, name="ck_catalog_target_policies_target"),
        sa.CheckConstraint("version > 0", name="ck_catalog_target_policies_version"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("organization_id", "target_fingerprint"),
    )
    op.create_index(
        "ix_catalog_target_policies_org_capability_enabled",
        "organization_catalog_target_policies",
        ["organization_id", "capability", "enabled"],
    )

    op.create_table(
        "organization_service_role_assignments",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.String(length=120), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("connection_version", sa.Integer(), nullable=False),
        sa.Column("target", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("target_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("definition_revision", sa.String(length=256), nullable=False),
        sa.Column("catalog_composition_revision", sa.String(length=256), nullable=False),
        sa.Column("descriptor_revision", sa.String(length=256), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("source_verification_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(TARGET_FINGERPRINT_CHECK, name="ck_service_role_assignments_target"),
        sa.CheckConstraint(
            "connection_version > 0 AND policy_version > 0 AND version > 0",
            name="ck_service_role_assignments_versions",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["connection_id", "organization_id"],
            ["model_providers.id", "model_providers.organization_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_verification_id"],
            ["provider_connection_verifications.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("organization_id", "role_id"),
    )
    op.create_index(
        "ix_service_role_assignments_connection",
        "organization_service_role_assignments",
        ["connection_id"],
    )
    op.create_index(
        "ix_service_role_assignments_target",
        "organization_service_role_assignments",
        ["organization_id", "target_fingerprint"],
    )

    op.create_table(
        "provider_connection_actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("accepted_connection_version", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("capability", sa.String(length=16), nullable=True),
        sa.Column("target", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("target_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("verification_kind", sa.String(length=16), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("runtime_revision", sa.String(length=256), nullable=False),
        sa.Column("policy_revision", sa.String(length=256), nullable=False),
        sa.Column("failure_code", sa.String(length=120), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "action IN ('login', 'logout', 'verify')", name="ck_provider_actions_action"
        ),
        sa.CheckConstraint(
            "status IN ('accepted', 'running', 'awaiting_user', 'succeeded', 'failed', 'cancelled')",
            name="ck_provider_actions_status",
        ),
        sa.CheckConstraint(
            "accepted_connection_version > 0 AND version > 0",
            name="ck_provider_actions_versions",
        ),
        sa.CheckConstraint(
            "((action = 'verify' AND capability IS NOT NULL AND target IS NOT NULL "
            "AND target_fingerprint IS NOT NULL AND verification_kind IN ('runtime', 'voice')) OR "
            "(action IN ('login', 'logout') AND capability IS NULL AND target IS NULL "
            "AND target_fingerprint IS NULL AND verification_kind IS NULL))",
            name="ck_provider_actions_shape",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["connection_id", "organization_id"],
            ["model_providers.id", "model_providers.organization_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_provider_actions_public_id"),
    )
    op.create_index(
        "ix_provider_actions_org_created",
        "provider_connection_actions",
        ["organization_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "uq_provider_actions_active_connection",
        "provider_connection_actions",
        ["connection_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('accepted', 'running', 'awaiting_user')"),
    )

    op.create_table(
        "provider_connection_action_events",
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("action_version", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "sequence > 0 AND action_version > 0", name="ck_provider_action_events_versions"
        ),
        sa.CheckConstraint(
            "event_type IN ('accepted', 'started', 'awaiting_user', 'progress', "
            "'cancel_requested', 'succeeded', 'failed', 'cancelled')",
            name="ck_provider_action_events_type",
        ),
        sa.ForeignKeyConstraint(
            ["action_id"], ["provider_connection_actions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("action_id", "sequence"),
    )

    op.drop_constraint(
        "ck_agent_definitions_connection_kind",
        "agent_definitions",
        type_="check",
    )
    op.alter_column(
        "agent_definitions",
        "provider",
        existing_type=sa.String(length=80),
        type_=sa.String(length=128),
        existing_nullable=False,
    )
    op.alter_column(
        "agent_definitions",
        "model",
        existing_type=sa.String(length=200),
        type_=sa.String(length=256),
        existing_nullable=False,
    )
    op.add_column(
        "agent_definitions",
        sa.Column("provider_variant_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("voice_profile_public_id", sa.String(length=160), nullable=True),
    )
    op.create_check_constraint(
        "ck_agent_definitions_connection_kind",
        "agent_definitions",
        "connection_kind IN ('subscription', 'api', 'legacy', "
        "'subscription_runtime', 'gateway', 'local_runtime')",
    )
    bind.execute(
        sa.text(
            """
            CREATE FUNCTION pdo_guard_provider_connection_agent_reference()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM agent_definitions
                    WHERE organization_id = OLD.organization_id
                      AND connection_id = OLD.public_id
                ) THEN
                    RAISE EXCEPTION 'provider connection is referenced by an agent definition'
                        USING ERRCODE = '23503';
                END IF;
                RETURN OLD;
            END;
            $$
            """
        )
    )
    bind.execute(
        sa.text(
            """
            CREATE TRIGGER trg_provider_connection_agent_reference
            BEFORE DELETE ON model_providers
            FOR EACH ROW
            EXECUTE FUNCTION pdo_guard_provider_connection_agent_reference()
            """
        )
    )

    runtime_columns = (
        sa.Column("provider_connection_id", sa.Integer(), nullable=True),
        sa.Column("provider_connection_version", sa.Integer(), nullable=True),
        sa.Column("catalog_composition_revision", sa.String(length=256), nullable=True),
        sa.Column("target_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("provider_id", sa.String(length=120), nullable=True),
        sa.Column("provider_model_id", sa.String(length=256), nullable=True),
        sa.Column("provider_variant_id", sa.String(length=128), nullable=True),
        sa.Column("provider_adapter_id", sa.String(length=128), nullable=True),
        sa.Column("provider_adapter_hash", sa.String(length=64), nullable=True),
        sa.Column("readiness_verification_id", sa.Uuid(), nullable=True),
        sa.Column("provider_runtime_profile_id", sa.String(length=120), nullable=True),
        sa.Column("provider_runtime_revision", sa.String(length=256), nullable=True),
        sa.Column("provider_auth_kind", sa.String(length=32), nullable=True),
    )
    for column in runtime_columns:
        op.add_column("agent_runtime_sessions", column)
    op.create_foreign_key(
        "fk_agent_runtime_sessions_provider_connection",
        "agent_runtime_sessions",
        "model_providers",
        ["provider_connection_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_agent_runtime_sessions_readiness_verification",
        "agent_runtime_sessions",
        "provider_connection_verifications",
        ["readiness_verification_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_agent_runtime_sessions_provider_binding",
        "agent_runtime_sessions",
        "(provider_connection_id IS NULL AND provider_connection_version IS NULL "
        "AND catalog_composition_revision IS NULL AND target_fingerprint IS NULL "
        "AND provider_id IS NULL AND provider_model_id IS NULL AND provider_adapter_id IS NULL "
        "AND provider_adapter_hash IS NULL AND readiness_verification_id IS NULL "
        "AND provider_runtime_revision IS NULL AND provider_auth_kind IS NULL) OR "
        "(provider_connection_id IS NOT NULL AND provider_connection_version > 0 "
        "AND catalog_composition_revision IS NOT NULL AND target_fingerprint IS NOT NULL "
        "AND provider_id IS NOT NULL AND provider_model_id IS NOT NULL "
        "AND provider_adapter_id IS NOT NULL AND provider_adapter_hash IS NOT NULL "
        "AND readiness_verification_id IS NOT NULL AND provider_runtime_revision IS NOT NULL "
        "AND provider_auth_kind IS NOT NULL)",
    )
    op.create_index(
        "ix_agent_runtime_sessions_provider_connection_created",
        "agent_runtime_sessions",
        ["provider_connection_id", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    bind = op.get_bind()
    protected_counts = {
        table: bind.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()
        for table in (
            "provider_connection_secrets",
            "provider_connection_verifications",
            "organization_catalog_target_policies",
            "organization_service_role_assignments",
            "provider_connection_actions",
        )
    }
    canonical_connections = bind.execute(
        sa.text("SELECT count(*) FROM model_providers WHERE auth_method_id <> 'legacy.env-name'")
    ).scalar_one()
    bound_runtimes = bind.execute(
        sa.text(
            "SELECT count(*) FROM agent_runtime_sessions WHERE provider_connection_id IS NOT NULL"
        )
    ).scalar_one()
    canonical_agents = bind.execute(
        sa.text(
            "SELECT count(*) FROM agent_definitions "
            "WHERE harness_id = 'provider-chat' "
            "OR provider_variant_id IS NOT NULL "
            "OR voice_profile_public_id IS NOT NULL "
            "OR connection_kind IN ('subscription_runtime', 'gateway', 'local_runtime') "
            "OR length(provider) > 80 OR length(model) > 200"
        )
    ).scalar_one()
    if (
        canonical_connections
        or canonical_agents
        or bound_runtimes
        or any(protected_counts.values())
    ):
        raise RuntimeError(
            "provider connection downgrade refused because canonical custody would be discarded"
        )

    op.drop_index(
        "ix_agent_runtime_sessions_provider_connection_created",
        table_name="agent_runtime_sessions",
    )
    op.drop_constraint(
        "ck_agent_runtime_sessions_provider_binding",
        "agent_runtime_sessions",
        type_="check",
    )
    op.drop_constraint(
        "fk_agent_runtime_sessions_readiness_verification",
        "agent_runtime_sessions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_agent_runtime_sessions_provider_connection",
        "agent_runtime_sessions",
        type_="foreignkey",
    )
    for column_name in (
        "provider_auth_kind",
        "provider_runtime_revision",
        "provider_runtime_profile_id",
        "readiness_verification_id",
        "provider_adapter_hash",
        "provider_adapter_id",
        "provider_variant_id",
        "provider_model_id",
        "provider_id",
        "target_fingerprint",
        "catalog_composition_revision",
        "provider_connection_version",
        "provider_connection_id",
    ):
        op.drop_column("agent_runtime_sessions", column_name)

    bind.execute(sa.text("DROP TRIGGER trg_provider_connection_agent_reference ON model_providers"))
    bind.execute(sa.text("DROP FUNCTION pdo_guard_provider_connection_agent_reference()"))
    op.drop_constraint(
        "ck_agent_definitions_connection_kind",
        "agent_definitions",
        type_="check",
    )
    op.drop_column("agent_definitions", "voice_profile_public_id")
    op.drop_column("agent_definitions", "provider_variant_id")
    op.alter_column(
        "agent_definitions",
        "model",
        existing_type=sa.String(length=256),
        type_=sa.String(length=200),
        existing_nullable=False,
    )
    op.alter_column(
        "agent_definitions",
        "provider",
        existing_type=sa.String(length=128),
        type_=sa.String(length=80),
        existing_nullable=False,
    )
    op.create_check_constraint(
        "ck_agent_definitions_connection_kind",
        "agent_definitions",
        "connection_kind IN ('subscription', 'api', 'legacy')",
    )

    op.drop_table("provider_connection_action_events")
    op.drop_index("uq_provider_actions_active_connection", table_name="provider_connection_actions")
    op.drop_index("ix_provider_actions_org_created", table_name="provider_connection_actions")
    op.drop_table("provider_connection_actions")
    op.drop_index(
        "ix_service_role_assignments_target", table_name="organization_service_role_assignments"
    )
    op.drop_index(
        "ix_service_role_assignments_connection", table_name="organization_service_role_assignments"
    )
    op.drop_table("organization_service_role_assignments")
    op.drop_index(
        "ix_catalog_target_policies_org_capability_enabled",
        table_name="organization_catalog_target_policies",
    )
    op.drop_table("organization_catalog_target_policies")
    op.drop_index(
        "ix_provider_verifications_adapter", table_name="provider_connection_verifications"
    )
    op.drop_index(
        "ix_provider_verifications_connection_target_created",
        table_name="provider_connection_verifications",
    )
    op.drop_table("provider_connection_verifications")
    bind.execute(
        sa.text("DROP TRIGGER trg_provider_connection_kind_secret_guard ON model_providers")
    )
    bind.execute(sa.text("DROP FUNCTION pdo_guard_provider_connection_kind_change()"))
    bind.execute(
        sa.text("DROP TRIGGER trg_provider_secret_connection_kind ON provider_connection_secrets")
    )
    bind.execute(sa.text("DROP FUNCTION pdo_enforce_provider_secret_connection_kind()"))
    op.drop_table("provider_connection_secrets")
    op.drop_index(
        "ix_provider_connection_capabilities_capability",
        table_name="provider_connection_capabilities",
    )
    op.drop_table("provider_connection_capabilities")

    bind.execute(
        sa.text(
            """
            UPDATE model_providers
            SET enabled = CASE last_error_code
                WHEN 'legacy.previously-enabled' THEN true
                ELSE false
            END
            WHERE auth_method_id = 'legacy.env-name'
            """
        )
    )
    op.drop_index("ix_model_providers_org_provider", table_name="model_providers")
    op.drop_index("ix_model_providers_org_enabled", table_name="model_providers")
    op.drop_index("uq_model_providers_org_label_ci", table_name="model_providers")
    op.drop_index("uq_model_providers_public_id", table_name="model_providers")
    op.drop_constraint("ck_model_providers_profile_shape", "model_providers", type_="check")
    op.drop_constraint(
        "uq_model_providers_id_organization",
        "model_providers",
        type_="unique",
    )
    op.drop_constraint("ck_model_providers_version", "model_providers", type_="check")
    op.drop_constraint("ck_model_providers_status", "model_providers", type_="check")
    op.drop_constraint("ck_model_providers_connection_kind", "model_providers", type_="check")
    op.drop_constraint("fk_model_providers_updated_by_user", "model_providers", type_="foreignkey")
    op.drop_constraint("fk_model_providers_created_by_user", "model_providers", type_="foreignkey")
    op.drop_constraint("fk_model_providers_organization", "model_providers", type_="foreignkey")
    for column_name in (
        "updated_by_user_id",
        "created_by_user_id",
        "version",
        "credential_expires_at",
        "last_error_code",
        "status",
        "runtime_profile_id",
        "endpoint_profile_id",
        "auth_method_id",
        "connection_kind",
        "provider_id",
        "label",
        "organization_id",
        "public_id",
    ):
        op.drop_column("model_providers", column_name)
