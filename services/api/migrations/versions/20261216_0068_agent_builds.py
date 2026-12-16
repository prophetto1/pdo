"""Add project-owned cloud definitions without changing repository agent requirements."""

from alembic import op

revision = "20261216_0068"
down_revision = "20261216_0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE agent_definitions
            ADD COLUMN definition_source varchar(16) NOT NULL DEFAULT 'repository',
            ADD COLUMN current_revision_id uuid,
            ALTER COLUMN provider DROP NOT NULL,
            ALTER COLUMN model DROP NOT NULL,
            ALTER COLUMN connection_id DROP NOT NULL,
            ALTER COLUMN connection_kind DROP NOT NULL,
            ALTER COLUMN cli_base DROP NOT NULL,
            ALTER COLUMN launch_profile_id DROP NOT NULL,
            ALTER COLUMN transport DROP NOT NULL,
            ADD CONSTRAINT ck_agent_definition_origin CHECK (
                (definition_source = 'repository' AND current_revision_id IS NULL
                 AND provider IS NOT NULL AND model IS NOT NULL AND connection_id IS NOT NULL
                 AND connection_kind IS NOT NULL AND cli_base IS NOT NULL
                 AND launch_profile_id IS NOT NULL AND transport IS NOT NULL)
                OR
                (definition_source = 'project_r2' AND current_revision_id IS NOT NULL
                 AND personal_memory_backend = 'postgres' AND lifecycle_state = 'draft'
                 AND instruction_path = '' AND personal_db_path = '' AND repository_agent_path = ''
                 AND instruction_object_key = '' AND manifest_sha256 = ''
                 AND cli_base IS NULL AND launch_profile_id IS NULL AND transport IS NULL
                 AND connection_id IS NULL AND connection_kind IS NULL AND model IS NULL)
            )
    """)
    op.execute("""
        CREATE TABLE agent_definition_revisions (
            organization_id uuid NOT NULL,
            project_id uuid NOT NULL,
            agent_public_id varchar(80) NOT NULL,
            revision_id uuid NOT NULL,
            previous_revision_id uuid,
            schema_version integer NOT NULL CHECK (schema_version > 0),
            object_key text NOT NULL UNIQUE CHECK (length(object_key) BETWEEN 1 AND 1024),
            content_sha256 varchar(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
            byte_count bigint NOT NULL CHECK (byte_count > 0),
            save_key_sha256 varchar(64) NOT NULL CHECK (save_key_sha256 ~ '^[0-9a-f]{64}$'),
            request_sha256 varchar(64) NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
            saved_by uuid NOT NULL REFERENCES users(id),
            saved_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (organization_id, project_id, agent_public_id, revision_id),
            UNIQUE (organization_id, project_id, save_key_sha256),
            UNIQUE (organization_id, project_id, agent_public_id, previous_revision_id),
            CHECK (previous_revision_id IS DISTINCT FROM revision_id),
            FOREIGN KEY (organization_id, project_id, agent_public_id)
                REFERENCES agent_definitions (organization_id, project_id, public_id),
            FOREIGN KEY (organization_id, project_id, agent_public_id, previous_revision_id)
                REFERENCES agent_definition_revisions (organization_id, project_id, agent_public_id, revision_id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_agent_definition_initial_revision
            ON agent_definition_revisions (organization_id, project_id, agent_public_id)
            WHERE previous_revision_id IS NULL
    """)
    op.execute("""
        ALTER TABLE agent_definitions ADD CONSTRAINT fk_agent_current_revision
            FOREIGN KEY (organization_id, project_id, public_id, current_revision_id)
            REFERENCES agent_definition_revisions (organization_id, project_id, agent_public_id, revision_id)
            DEFERRABLE INITIALLY DEFERRED
    """)
    op.execute("""
        CREATE FUNCTION reject_agent_revision_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Agent definition revisions are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER agent_revision_immutable BEFORE UPDATE OR DELETE ON agent_definition_revisions
        FOR EACH ROW EXECUTE FUNCTION reject_agent_revision_mutation()
    """)


def downgrade() -> None:
    # Hold the identity lock across the guard and DDL. Never remove a live revision.
    op.execute("LOCK TABLE agent_definitions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM agent_definitions WHERE definition_source = 'project_r2')
               OR EXISTS (SELECT FROM agent_definition_revisions) THEN
                RAISE EXCEPTION 'Preserve hosted agent history before downgrade';
            END IF;
        END $$
    """)
    op.execute("ALTER TABLE agent_definitions DROP CONSTRAINT fk_agent_current_revision")
    op.drop_table("agent_definition_revisions")
    op.execute("DROP FUNCTION reject_agent_revision_mutation()")
    op.execute("""
        ALTER TABLE agent_definitions
            DROP CONSTRAINT ck_agent_definition_origin,
            DROP COLUMN current_revision_id,
            DROP COLUMN definition_source,
            ALTER COLUMN provider SET NOT NULL,
            ALTER COLUMN model SET NOT NULL,
            ALTER COLUMN connection_id SET NOT NULL,
            ALTER COLUMN connection_kind SET NOT NULL,
            ALTER COLUMN cli_base SET NOT NULL,
            ALTER COLUMN launch_profile_id SET NOT NULL,
            ALTER COLUMN transport SET NOT NULL
    """)
