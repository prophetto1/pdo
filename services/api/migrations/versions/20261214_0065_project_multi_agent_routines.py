"""project-scoped multi-agent routines durable core

Revision ID: 20261214_0065
Revises: 20261213_0064
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261214_0065"
down_revision = "20261213_0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_agent_teams",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("lead_agent_definition_id", sa.Uuid(), nullable=True),
        sa.Column("lead_agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("lead_agent_name", sa.String(length=120), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_agent_teams_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lead_agent_definition_id"],
            ["agent_definitions.id"],
            name="fk_project_agent_teams_lead",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_agent_teams_created_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_agent_teams"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "name",
            name="uq_project_agent_teams_project_name",
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX ix_project_agent_teams_project_lower_name "
        "ON project_agent_teams (organization_id, project_id, lower(name))"
    )
    op.create_table(
        "project_agent_team_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("agent_definition_id", sa.Uuid(), nullable=True),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("agent_name", sa.String(length=120), nullable=False),
        sa.Column("role_label", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("is_lead", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["project_agent_teams.id"],
            name="fk_project_agent_team_members_team",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_agent_team_members_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["agent_definition_id"],
            ["agent_definitions.id"],
            name="fk_project_agent_team_members_agent",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_agent_team_members"),
        sa.UniqueConstraint(
            "team_id",
            "agent_public_id",
            name="uq_project_agent_team_members_team_agent",
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_project_agent_team_members_one_lead "
        "ON project_agent_team_members (team_id) WHERE is_lead"
    )

    op.add_column("project_routines", sa.Column("team_id", sa.Uuid(), nullable=True))
    op.add_column("project_routines", sa.Column("lead_agent_definition_id", sa.Uuid(), nullable=True))
    op.add_column("project_routines", sa.Column("lead_agent_public_id", sa.String(length=80), nullable=True))
    op.add_column("project_routines", sa.Column("lead_agent_name", sa.String(length=120), nullable=True))
    op.add_column(
        "project_routines",
        sa.Column("overlap_policy", sa.String(length=16), nullable=False, server_default="queue"),
    )
    op.add_column(
        "project_routines",
        sa.Column("workspace_policy", sa.String(length=32), nullable=False, server_default="per_run"),
    )
    op.add_column(
        "project_routines",
        sa.Column("completion_rule", sa.String(length=32), nullable=False, server_default="terminal_stage"),
    )
    op.add_column(
        "project_routines",
        sa.Column("budget_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "project_routines",
        sa.Column("flow_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_foreign_key(
        "fk_project_routines_team",
        "project_routines",
        "project_agent_teams",
        ["team_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_project_routines_lead_agent",
        "project_routines",
        "agent_definitions",
        ["lead_agent_definition_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "ck_project_routines_overlap_policy",
        "project_routines",
        "overlap_policy IN ('allow', 'queue', 'skip')",
    )
    op.create_check_constraint(
        "ck_project_routines_workspace_policy",
        "project_routines",
        "workspace_policy IN ('per_run')",
    )
    op.create_check_constraint(
        "ck_project_routines_completion_rule",
        "project_routines",
        "completion_rule IN ('terminal_stage', 'lead_signoff', 'human_gate')",
    )
    op.create_index("ix_project_routines_team", "project_routines", ["organization_id", "project_id", "team_id"])

    op.create_table(
        "project_routine_phases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("routine_id", sa.Uuid(), nullable=False),
        sa.Column("phase_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["routine_id", "organization_id", "project_id"],
            ["project_routines.id", "project_routines.organization_id", "project_routines.project_id"],
            name="fk_project_routine_phases_routine",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_phases"),
        sa.UniqueConstraint("routine_id", "phase_key", name="uq_project_routine_phases_routine_key"),
        sa.UniqueConstraint("routine_id", "position", name="uq_project_routine_phases_routine_position"),
        sa.UniqueConstraint(
            "id",
            "routine_id",
            "organization_id",
            "project_id",
            name="uq_project_routine_phases_scope_id",
        ),
        sa.CheckConstraint("position >= 0", name="ck_project_routine_phases_position"),
    )
    op.create_table(
        "project_routine_stages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("routine_id", sa.Uuid(), nullable=False),
        sa.Column("phase_id", sa.Uuid(), nullable=False),
        sa.Column("stage_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("agent_definition_id", sa.Uuid(), nullable=True),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("agent_name", sa.String(length=120), nullable=False),
        sa.Column("role_label", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("instructions", sa.Text(), nullable=False, server_default=""),
        sa.Column("input_refs", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("output_contract", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("required", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("timeout_seconds", sa.Integer(), nullable=True),
        sa.Column(
            "retry_policy",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("""'{"max_attempts": 2, "backoff_seconds": 60}'::jsonb"""),
        ),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["routine_id", "organization_id", "project_id"],
            ["project_routines.id", "project_routines.organization_id", "project_routines.project_id"],
            name="fk_project_routine_stages_routine",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["phase_id", "routine_id", "organization_id", "project_id"],
            [
                "project_routine_phases.id",
                "project_routine_phases.routine_id",
                "project_routine_phases.organization_id",
                "project_routine_phases.project_id",
            ],
            name="fk_project_routine_stages_phase",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["agent_definition_id"],
            ["agent_definitions.id"],
            name="fk_project_routine_stages_agent",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_stages"),
        sa.UniqueConstraint("routine_id", "stage_key", name="uq_project_routine_stages_routine_key"),
        sa.UniqueConstraint("phase_id", "position", name="uq_project_routine_stages_phase_position"),
        sa.CheckConstraint("position >= 0", name="ck_project_routine_stages_position"),
        sa.CheckConstraint(
            "timeout_seconds IS NULL OR timeout_seconds BETWEEN 30 AND 86400",
            name="ck_project_routine_stages_timeout",
        ),
    )

    op.add_column("project_routine_runs", sa.Column("snapshot", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("project_routine_runs", sa.Column("snapshot_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("project_routine_runs", sa.Column("overlap_policy", sa.String(length=16), nullable=False, server_default="queue"))
    op.add_column("project_routine_runs", sa.Column("workspace_policy", sa.String(length=32), nullable=False, server_default="per_run"))
    op.add_column("project_routine_runs", sa.Column("completion_rule", sa.String(length=32), nullable=False, server_default="terminal_stage"))
    op.add_column("project_routine_runs", sa.Column("started_at", sa.Float(), nullable=True))
    op.add_column("project_routine_runs", sa.Column("updated_at", sa.Float(), nullable=True))
    op.drop_constraint("ck_project_routine_runs_status", "project_routine_runs", type_="check")
    op.create_check_constraint(
        "ck_project_routine_runs_status",
        "project_routine_runs",
        "status IN ('queued', 'running', 'waiting', 'completed', 'failed', 'cancelled')",
    )
    op.create_unique_constraint(
        "uq_project_routine_runs_scope_id",
        "project_routine_runs",
        ["id", "organization_id", "project_id"],
    )

    op.create_table(
        "project_routine_run_stages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("routine_id", sa.Uuid(), nullable=False),
        sa.Column("phase_key", sa.String(length=64), nullable=False),
        sa.Column("stage_key", sa.String(length=64), nullable=False),
        sa.Column("phase_order", sa.Integer(), nullable=False),
        sa.Column("stage_order", sa.Integer(), nullable=False),
        sa.Column("phase_name", sa.String(length=160), nullable=False),
        sa.Column("stage_name", sa.String(length=160), nullable=False),
        sa.Column("stage_snapshot", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("waiting_reason", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("delivery_id", sa.Uuid(), nullable=True),
        sa.Column("not_before", sa.Float(), nullable=True),
        sa.Column("dispatched_at", sa.Float(), nullable=True),
        sa.Column("delivered_at", sa.Float(), nullable=True),
        sa.Column("started_at", sa.Float(), nullable=True),
        sa.Column("expires_at", sa.Float(), nullable=True),
        sa.Column("completed_at", sa.Float(), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("result_artifact_id", sa.Uuid(), nullable=True),
        sa.Column("result_message_sequence", sa.Integer(), nullable=True),
        sa.Column("terminal_result", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            ["project_routine_runs.id", "project_routine_runs.organization_id", "project_routine_runs.project_id"],
            name="fk_project_routine_run_stages_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_run_stages"),
        sa.UniqueConstraint("run_id", "stage_key", name="uq_project_routine_run_stages_run_key"),
        sa.UniqueConstraint("delivery_id", name="uq_project_routine_run_stages_delivery_id"),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'running', 'waiting', 'completed', 'failed', 'skipped', 'cancelled')",
            name="ck_project_routine_run_stages_status",
        ),
    )
    op.create_index(
        "ix_project_routine_run_stages_dispatch",
        "project_routine_run_stages",
        ["status", "not_before", "created_at"],
    )
    op.create_index(
        "ix_project_routine_run_stages_run_phase",
        "project_routine_run_stages",
        ["run_id", "phase_order", "stage_order"],
    )

    op.create_table(
        "project_routine_artifacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("run_stage_id", sa.Uuid(), nullable=False),
        sa.Column("stage_key", sa.String(length=64), nullable=False),
        sa.Column("logical_path", sa.String(length=512), nullable=False),
        sa.Column("storage_backend", sa.String(length=16), nullable=False, server_default="postgres"),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("media_type", sa.String(length=120), nullable=False, server_default="text/markdown"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("author_agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("input_refs", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("schema_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("visibility", sa.String(length=16), nullable=False, server_default="run"),
        sa.Column("manifest", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_message_sequence", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            ["project_routine_runs.id", "project_routine_runs.organization_id", "project_routine_runs.project_id"],
            name="fk_project_routine_artifacts_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_stage_id"],
            ["project_routine_run_stages.id"],
            name="fk_project_routine_artifacts_stage",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_artifacts"),
        sa.UniqueConstraint("run_id", "logical_path", "version", name="uq_project_routine_artifacts_run_path_version"),
        sa.UniqueConstraint("idempotency_key", name="uq_project_routine_artifacts_idempotency_key"),
        sa.CheckConstraint("visibility IN ('run', 'phase', 'project')", name="ck_project_routine_artifacts_visibility"),
        sa.CheckConstraint("version >= 1", name="ck_project_routine_artifacts_version"),
    )
    op.create_index(
        "ix_project_routine_artifacts_run_created",
        "project_routine_artifacts",
        ["run_id", "created_at"],
    )

    op.create_table(
        "project_routine_handoffs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("source_run_stage_id", sa.Uuid(), nullable=True),
        sa.Column("artifact_id", sa.Uuid(), nullable=True),
        sa.Column("target_phase_key", sa.String(length=64), nullable=True),
        sa.Column("target_stage_key", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("dispatched_at", sa.Float(), nullable=True),
        sa.Column("accepted_at", sa.Float(), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            ["project_routine_runs.id", "project_routine_runs.organization_id", "project_routine_runs.project_id"],
            name="fk_project_routine_handoffs_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_run_stage_id"],
            ["project_routine_run_stages.id"],
            name="fk_project_routine_handoffs_source_stage",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["project_routine_artifacts.id"],
            name="fk_project_routine_handoffs_artifact",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_handoffs"),
        sa.UniqueConstraint("idempotency_key", name="uq_project_routine_handoffs_idempotency_key"),
        sa.CheckConstraint(
            "state IN ('pending', 'claimed', 'dispatched', 'accepted', 'expired', 'failed')",
            name="ck_project_routine_handoffs_state",
        ),
        sa.CheckConstraint(
            "kind IN ('stage_result', 'phase_ready', 'run_complete', 'human_gate')",
            name="ck_project_routine_handoffs_kind",
        ),
    )
    op.create_index(
        "ix_project_routine_handoffs_state_next",
        "project_routine_handoffs",
        ["state", "next_attempt_at"],
    )

    op.create_table(
        "project_routine_run_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("run_stage_id", sa.Uuid(), nullable=True),
        sa.Column("phase_key", sa.String(length=64), nullable=True),
        sa.Column("stage_key", sa.String(length=64), nullable=True),
        sa.Column("sender_kind", sa.String(length=16), nullable=False),
        sa.Column("sender_agent_public_id", sa.String(length=80), nullable=True),
        sa.Column("sender_user_id", sa.Uuid(), nullable=True),
        sa.Column("recipient_kind", sa.String(length=16), nullable=False, server_default="run"),
        sa.Column("recipient_agent_public_id", sa.String(length=80), nullable=True),
        sa.Column("recipient_stage_key", sa.String(length=64), nullable=True),
        sa.Column("visibility", sa.String(length=16), nullable=False, server_default="run"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), nullable=True),
        sa.Column("chat_message_id", sa.Uuid(), nullable=True),
        sa.Column("chat_sequence", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            ["project_routine_runs.id", "project_routine_runs.organization_id", "project_routine_runs.project_id"],
            name="fk_project_routine_run_messages_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_stage_id"],
            ["project_routine_run_stages.id"],
            name="fk_project_routine_run_messages_stage",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["sender_user_id"],
            ["users.id"],
            name="fk_project_routine_run_messages_sender_user",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["chat_message_id"],
            ["chat_messages.id"],
            name="fk_project_routine_run_messages_chat_message",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_run_messages"),
        sa.UniqueConstraint("idempotency_key", name="uq_project_routine_run_messages_idempotency_key"),
        sa.CheckConstraint("sender_kind IN ('agent', 'human', 'system')", name="ck_project_routine_run_messages_sender_kind"),
        sa.CheckConstraint(
            "recipient_kind IN ('run', 'phase', 'stage', 'agent')",
            name="ck_project_routine_run_messages_recipient_kind",
        ),
        sa.CheckConstraint("visibility IN ('run', 'phase', 'private')", name="ck_project_routine_run_messages_visibility"),
    )
    op.create_index(
        "ix_project_routine_run_messages_run_created",
        "project_routine_run_messages",
        ["run_id", "created_at"],
    )

    op.create_table(
        "project_routine_run_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("actor_kind", sa.String(length=16), nullable=False, server_default="system"),
        sa.Column("actor_id", sa.String(length=160), nullable=False, server_default="system"),
        sa.Column("stage_key", sa.String(length=64), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("prev_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            ["project_routine_runs.id", "project_routine_runs.organization_id", "project_routine_runs.project_id"],
            name="fk_project_routine_run_events_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_run_events"),
        sa.UniqueConstraint("run_id", "seq", name="uq_project_routine_run_events_run_seq"),
    )
    op.create_index(
        "ix_project_routine_run_events_run_seq",
        "project_routine_run_events",
        ["run_id", "seq"],
    )

    # Backfill one-stage flows for existing project routines. Existing runs keep
    # the legacy run-level delivery/completion path.
    op.execute(
        """
        INSERT INTO project_routine_phases
            (id, organization_id, project_id, routine_id, phase_key, name, position, created_at, updated_at)
        SELECT gen_random_uuid(), r.organization_id, r.project_id, r.id, 'main', 'Main', 0, r.created_at, r.updated_at
        FROM project_routines r
        WHERE NOT EXISTS (
            SELECT 1 FROM project_routine_phases p WHERE p.routine_id = r.id
        )
        """
    )
    op.execute(
        """
        INSERT INTO project_routine_stages
            (id, organization_id, project_id, routine_id, phase_id, stage_key, name, position,
             agent_definition_id, agent_public_id, agent_name, role_label, instructions,
             input_refs, output_contract, required, timeout_seconds, retry_policy, created_at, updated_at)
        SELECT gen_random_uuid(), r.organization_id, r.project_id, r.id, p.id, 'main', r.agent_name, 0,
               r.agent_definition_id, r.agent_public_id, r.agent_name, '', r.instructions,
               '[]'::jsonb,
               jsonb_build_object('logical_path', 'result.md', 'media_type', 'text/markdown', 'schema', '{}'::jsonb),
               true, NULL, '{"max_attempts": 2, "backoff_seconds": 60}'::jsonb, r.created_at, r.updated_at
        FROM project_routines r
        JOIN project_routine_phases p ON p.routine_id = r.id AND p.phase_key = 'main'
        WHERE NOT EXISTS (
            SELECT 1 FROM project_routine_stages s WHERE s.routine_id = r.id
        )
        """
    )
    op.execute(
        """
        UPDATE project_routines
        SET lead_agent_definition_id = COALESCE(lead_agent_definition_id, agent_definition_id),
            lead_agent_public_id = COALESCE(lead_agent_public_id, agent_public_id),
            lead_agent_name = COALESCE(lead_agent_name, agent_name)
        """
    )


    # --- Cloud inbox / local-runtime protocol foundation (ACT-20261215) ---
    op.add_column(
        "project_routine_stages",
        sa.Column("required_inputs", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "project_routine_run_stages",
        sa.Column("required_inputs", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("project_routine_run_stages", sa.Column("current_attempt_id", sa.Uuid(), nullable=True))
    op.add_column(
        "project_routine_run_stages",
        sa.Column("next_attempt_number", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "project_routine_run_stages",
        sa.Column("lease_fence", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "project_routine_run_stages",
        sa.Column("lease_runtime_registration_id", sa.Uuid(), nullable=True),
    )
    op.add_column("project_routine_run_stages", sa.Column("lease_expires_at", sa.Float(), nullable=True))
    op.add_column("project_routine_run_stages", sa.Column("lease_claimed_at", sa.Float(), nullable=True))
    op.add_column("project_routine_run_messages", sa.Column("attempt_id", sa.Uuid(), nullable=True))
    op.add_column("project_routine_run_messages", sa.Column("fence", sa.BigInteger(), nullable=True))
    op.add_column(
        "project_routine_run_messages",
        sa.Column("ams_message_id", sa.String(length=160), nullable=True),
    )
    op.add_column(
        "project_routine_run_messages",
        sa.Column("metadata", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "project_routine_runs",
        sa.Column("inbox_sequence", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column("project_routine_run_messages", sa.Column("inbox_sequence", sa.BigInteger(), nullable=True))
    op.create_index(
        "ix_project_routine_run_messages_run_inbox_sequence",
        "project_routine_run_messages",
        ["run_id", "inbox_sequence"],
    )

    op.create_table(
        "runtime_hosts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=80), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("local_runtime_binding_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("protocol_version", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("credential_expires_at", sa.Float(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_runtime_hosts_project_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["local_runtime_binding_id"],
            ["local_runtime_bindings.id"],
            name="fk_runtime_hosts_local_runtime_binding",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_runtime_hosts"),
        sa.UniqueConstraint("public_id", name="uq_runtime_hosts_public_id"),
        sa.UniqueConstraint("local_runtime_binding_id", name="uq_runtime_hosts_binding"),
        sa.CheckConstraint("protocol_version = 2", name="ck_runtime_hosts_protocol_version"),
    )
    op.create_table(
        "runtime_registrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=80), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("host_id", sa.Uuid(), nullable=False),
        sa.Column("binding_id", sa.Uuid(), nullable=False),
        sa.Column("agent_definition_id", sa.Uuid(), nullable=True),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("room_session_id", sa.Uuid(), nullable=False),
        sa.Column("harness_profile_id", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("model_profile_id", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("revoked_at", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(
            ["host_id"], ["runtime_hosts.id"], name="fk_runtime_registrations_host", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["binding_id"], ["local_runtime_bindings.id"], name="fk_runtime_registrations_binding", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["agent_definition_id"], ["agent_definitions.id"], name="fk_runtime_registrations_agent", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_runtime_registrations_project_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_runtime_registrations"),
        sa.UniqueConstraint("public_id", name="uq_runtime_registrations_public_id"),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_runtime_registrations_status"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_runtime_registrations_one_active_agent "
        "ON runtime_registrations (organization_id, project_id, agent_public_id) WHERE status = 'active'"
    )
    op.create_index(
        "ix_runtime_registrations_host", "runtime_registrations", ["host_id", "status"]
    )
    op.create_table(
        "runtime_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("registration_id", sa.Uuid(), nullable=False),
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("token_type", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("consumed_at", sa.Float(), nullable=True),
        sa.Column("revoked_at", sa.Float(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["registration_id"], ["runtime_registrations.id"], name="fk_runtime_tokens_registration", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_runtime_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_runtime_tokens_hash"),
        sa.CheckConstraint("token_type IN ('access', 'refresh')", name="ck_runtime_tokens_type"),
    )
    op.create_index("ix_runtime_tokens_registration", "runtime_tokens", ["registration_id", "token_type"])
    op.create_table(
        "runtime_idempotency_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scope_kind", sa.String(length=24), nullable=False),
        sa.Column("scope_key", sa.String(length=200), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("resource_type", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("resource_id", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
        sa.Column("fence", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_runtime_idempotency_records"),
        sa.UniqueConstraint(
            "scope_kind", "scope_key", "operation", "idempotency_key_hash",
            name="uq_runtime_idempotency_scope",
        ),
    )
    op.create_table(
        "project_routine_stage_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("routine_id", sa.Uuid(), nullable=False),
        sa.Column("run_stage_id", sa.Uuid(), nullable=False),
        sa.Column("stage_key", sa.String(length=64), nullable=False),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="eligible"),
        sa.Column("fence", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_seconds", sa.Integer(), nullable=False, server_default="120"),
        sa.Column("context", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("lease_runtime_registration_id", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.Float(), nullable=True),
        sa.Column("lease_claimed_at", sa.Float(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("completed_at", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_stage_id"], ["project_routine_run_stages.id"], name="fk_stage_attempts_stage", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["lease_runtime_registration_id"], ["runtime_registrations.id"], name="fk_stage_attempts_lease_reg", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_stage_attempts"),
        sa.UniqueConstraint("run_stage_id", "attempt_number", name="uq_stage_attempts_stage_number"),
        sa.CheckConstraint(
            "status IN ('eligible', 'leased', 'running', 'succeeded', 'failed', 'released', 'expired', 'cancelled')",
            name="ck_stage_attempts_status",
        ),
        sa.CheckConstraint("attempt_number >= 1", name="ck_stage_attempts_number"),
    )
    op.create_index(
        "ix_stage_attempts_claim",
        "project_routine_stage_attempts",
        ["organization_id", "project_id", "agent_public_id", "status", "created_at"],
    )
    op.create_index(
        "ix_stage_attempts_stage_status", "project_routine_stage_attempts", ["run_stage_id", "status"]
    )
    op.create_table(
        "runtime_stream_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("registration_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("resource_id", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("payload_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["registration_id"], ["runtime_registrations.id"], name="fk_runtime_stream_events_registration", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_runtime_stream_events"),
    )
    op.create_index(
        "ix_runtime_stream_events_registration_id", "runtime_stream_events", ["registration_id", "id"]
    )
    op.create_table(
        "project_routine_message_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("fetched_at", sa.Float(), nullable=True),
        sa.Column("fetch_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("received_at", sa.Float(), nullable=True),
        sa.Column("receipt_basis", sa.String(length=24), nullable=True),
        sa.Column("proof_ref", sa.Text(), nullable=True),
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
        sa.Column("fence", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"], ["project_routine_run_messages.id"], name="fk_message_deliveries_message", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_message_deliveries"),
        sa.UniqueConstraint("message_id", "recipient_agent_public_id", name="uq_message_deliveries_message_recipient"),
        sa.CheckConstraint("status IN ('pending', 'fetched', 'received', 'failed')", name="ck_message_deliveries_status"),
    )
    op.create_index(
        "ix_message_deliveries_recipient", "project_routine_message_deliveries", ["run_id", "recipient_agent_public_id", "status"]
    )
    op.create_table(
        "project_routine_message_receipts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("basis", sa.String(length=24), nullable=False),
        sa.Column("proof_ref", sa.Text(), nullable=False),
        sa.Column("context", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("runtime_registration_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"], ["project_routine_run_messages.id"], name="fk_message_receipts_message", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["project_routine_stage_attempts.id"], name="fk_message_receipts_attempt", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_message_receipts"),
        sa.UniqueConstraint("message_id", "recipient_agent_public_id", "attempt_id", name="uq_message_receipts_recipient_attempt"),
        sa.CheckConstraint("basis IN ('runtime_confirm', 'turn_evidence')", name="ck_message_receipts_basis"),
    )
    op.create_index(
        "ix_message_receipts_run", "project_routine_message_receipts", ["run_id", "recipient_agent_public_id"]
    )
    op.create_table(
        "project_routine_actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("run_stage_id", sa.Uuid(), nullable=True),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("action_id", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=80), nullable=False),
        sa.Column("tool_call_id", sa.String(length=200), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=False),
        sa.Column("result_ref", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("input_message_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("provenance", sa.String(length=32), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_stage_id"], ["project_routine_run_stages.id"], name="fk_actions_stage", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["project_routine_stage_attempts.id"], name="fk_actions_attempt", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_actions"),
        sa.UniqueConstraint("attempt_id", "action_id", name="uq_actions_attempt_action"),
        sa.CheckConstraint("outcome IN ('succeeded', 'failed', 'denied', 'cancelled')", name="ck_actions_outcome"),
        sa.CheckConstraint(
            "provenance IN ('verified_host_product', 'reported_agent')", name="ck_actions_provenance"
        ),
    )
    op.create_index("ix_actions_run", "project_routine_actions", ["run_id", "agent_public_id"])
    op.create_table(
        "project_routine_decisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("actor_kind", sa.String(length=16), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_id", sa.String(length=160), nullable=False),
        sa.Column("actor_role", sa.String(length=80), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("basis_refs", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("supersedes_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            ["project_routine_runs.id", "project_routine_runs.organization_id", "project_routine_runs.project_id"],
            name="fk_decisions_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name="fk_decisions_actor_user", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["supersedes_id"], ["project_routine_decisions.id"], name="fk_decisions_supersedes", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_decisions"),
        sa.CheckConstraint("actor_kind IN ('human', 'named_role')", name="ck_decisions_actor_kind"),
    )
    op.create_index("ix_decisions_run", "project_routine_decisions", ["run_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_decisions_run", table_name="project_routine_decisions")
    op.drop_table("project_routine_decisions")
    op.drop_index("ix_actions_run", table_name="project_routine_actions")
    op.drop_table("project_routine_actions")
    op.drop_index("ix_message_receipts_run", table_name="project_routine_message_receipts")
    op.drop_table("project_routine_message_receipts")
    op.drop_index("ix_message_deliveries_recipient", table_name="project_routine_message_deliveries")
    op.drop_table("project_routine_message_deliveries")
    op.drop_index("ix_runtime_stream_events_registration_id", table_name="runtime_stream_events")
    op.drop_table("runtime_stream_events")
    op.drop_index("ix_stage_attempts_stage_status", table_name="project_routine_stage_attempts")
    op.drop_index("ix_stage_attempts_claim", table_name="project_routine_stage_attempts")
    op.drop_table("project_routine_stage_attempts")
    op.drop_table("runtime_idempotency_records")
    op.drop_index("ix_runtime_tokens_registration", table_name="runtime_tokens")
    op.drop_table("runtime_tokens")
    op.drop_index("ix_runtime_registrations_host", table_name="runtime_registrations")
    op.execute("DROP INDEX IF EXISTS uq_runtime_registrations_one_active_agent")
    op.drop_table("runtime_registrations")
    op.drop_table("runtime_hosts")
    op.drop_index("ix_project_routine_run_messages_run_inbox_sequence", table_name="project_routine_run_messages")
    for table, column in (
        ("project_routine_run_messages", "inbox_sequence"),
        ("project_routine_runs", "inbox_sequence"),
        ("project_routine_run_messages", "metadata"),
        ("project_routine_run_messages", "ams_message_id"),
        ("project_routine_run_messages", "fence"),
        ("project_routine_run_messages", "attempt_id"),
        ("project_routine_run_stages", "lease_claimed_at"),
        ("project_routine_run_stages", "lease_expires_at"),
        ("project_routine_run_stages", "lease_runtime_registration_id"),
        ("project_routine_run_stages", "lease_fence"),
        ("project_routine_run_stages", "next_attempt_number"),
        ("project_routine_run_stages", "current_attempt_id"),
        ("project_routine_run_stages", "required_inputs"),
        ("project_routine_stages", "required_inputs"),
    ):
        op.drop_column(table, column)
    op.drop_index("ix_project_routine_run_events_run_seq", table_name="project_routine_run_events")
    op.drop_table("project_routine_run_events")
    op.drop_index("ix_project_routine_run_messages_run_created", table_name="project_routine_run_messages")
    op.drop_table("project_routine_run_messages")
    op.drop_index("ix_project_routine_handoffs_state_next", table_name="project_routine_handoffs")
    op.drop_table("project_routine_handoffs")
    op.drop_index("ix_project_routine_artifacts_run_created", table_name="project_routine_artifacts")
    op.drop_table("project_routine_artifacts")
    op.drop_index("ix_project_routine_run_stages_run_phase", table_name="project_routine_run_stages")
    op.drop_index("ix_project_routine_run_stages_dispatch", table_name="project_routine_run_stages")
    op.drop_table("project_routine_run_stages")

    op.drop_constraint("uq_project_routine_runs_scope_id", "project_routine_runs", type_="unique")
    op.drop_constraint("ck_project_routine_runs_status", "project_routine_runs", type_="check")
    op.create_check_constraint(
        "ck_project_routine_runs_status",
        "project_routine_runs",
        "status IN ('queued', 'completed', 'failed', 'cancelled')",
    )
    for column in (
        "updated_at",
        "started_at",
        "completion_rule",
        "workspace_policy",
        "overlap_policy",
        "snapshot_version",
        "snapshot",
    ):
        op.drop_column("project_routine_runs", column)

    op.drop_table("project_routine_stages")
    op.drop_table("project_routine_phases")

    op.drop_index("ix_project_routines_team", table_name="project_routines")
    op.drop_constraint("ck_project_routines_completion_rule", "project_routines", type_="check")
    op.drop_constraint("ck_project_routines_workspace_policy", "project_routines", type_="check")
    op.drop_constraint("ck_project_routines_overlap_policy", "project_routines", type_="check")
    op.drop_constraint("fk_project_routines_lead_agent", "project_routines", type_="foreignkey")
    op.drop_constraint("fk_project_routines_team", "project_routines", type_="foreignkey")
    for column in (
        "flow_version",
        "budget_json",
        "completion_rule",
        "workspace_policy",
        "overlap_policy",
        "lead_agent_name",
        "lead_agent_public_id",
        "lead_agent_definition_id",
        "team_id",
    ):
        op.drop_column("project_routines", column)

    op.execute("DROP INDEX IF EXISTS uq_project_agent_team_members_one_lead")
    op.drop_table("project_agent_team_members")
    op.execute("DROP INDEX IF EXISTS ix_project_agent_teams_project_lower_name")
    op.drop_table("project_agent_teams")
