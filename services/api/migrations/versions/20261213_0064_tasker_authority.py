"""Add the PDO Tasker authority bridge and one-use browser grants.

Revision ID: 20261213_0064
Revises: 20261213_0063
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261213_0064"
down_revision = "20261213_0063"
branch_labels = None
depends_on = None

SIGNATURES = (
    "resolve_project_access_v1(uuid,uuid,text,uuid,text,text,boolean)",
    "resolve_assignee_v1(uuid,uuid,uuid)",
    "resolve_notification_recipients_v1(uuid,uuid,uuid[])",
    "check_credential_v1(uuid,text,uuid)",
)

PROJECT_QUERY = """
    SELECT o.id, o.public_id::text, p.id, p.project_public_id::text, pm.role::text
    FROM public.organizations AS o
    JOIN public.organization_memberships AS om ON om.organization_id = o.id
    JOIN public.projects AS p ON p.organization_id = o.id
    JOIN public.project_memberships AS pm
      ON pm.organization_id = o.id AND pm.project_id = p.id
    WHERE o.id = p_organization_id AND o.public_id = p_organization_public_id
      AND o.status = 'active' AND p.status = 'active'
      AND om.user_id = p_user_id AND om.status = 'active'
      AND pm.user_id = p_user_id AND pm.status = 'active'
      AND (pm.role IN ('owner', 'editor') OR (p_access = 'read' AND pm.role = 'viewer'))
      AND (p_project_internal_id IS NULL OR p.id = p_project_internal_id)
      AND (p_project_public_id IS NULL OR p.project_public_id = p_project_public_id)
    LIMIT 1
"""


def upgrade() -> None:
    op.execute(sa.text("CREATE SCHEMA tasker_authority"))
    op.execute(sa.text("REVOKE ALL ON SCHEMA tasker_authority FROM PUBLIC"))

    op.execute(sa.text(f"""
        CREATE FUNCTION tasker_authority.resolve_project_access_v1(
          p_user_id uuid, p_organization_id uuid, p_organization_public_id text,
          p_project_internal_id uuid, p_project_public_id text,
          p_access text, p_lock_authority_rows boolean
        ) RETURNS TABLE (
          organization_internal_id uuid, organization_public_id text,
          project_internal_id uuid, project_public_id text, membership_role text
        ) LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog SET row_security = on AS $function$
        BEGIN
          IF p_user_id IS NULL OR p_organization_id IS NULL OR p_organization_public_id IS NULL
            OR (p_project_internal_id IS NULL AND p_project_public_id IS NULL)
            OR p_access IS NULL OR p_access NOT IN ('read', 'write')
            OR p_lock_authority_rows IS NULL THEN
            RETURN;
          END IF;
          IF p_lock_authority_rows THEN
            RETURN QUERY {PROJECT_QUERY} FOR SHARE OF o, om, p, pm;
          ELSE
            RETURN QUERY {PROJECT_QUERY};
          END IF;
        END $function$
    """))
    op.execute(sa.text("""
        CREATE FUNCTION tasker_authority.resolve_assignee_v1(
          p_organization_id uuid, p_project_internal_id uuid, p_assignee_user_id uuid
        ) RETURNS TABLE (user_id uuid, display_name text)
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog SET row_security = on AS $function$
          SELECT u.id, u.display_name::text
          FROM public.users AS u
          JOIN public.organization_memberships AS om ON om.user_id = u.id
          JOIN public.organizations AS o ON o.id = om.organization_id
          JOIN public.projects AS p ON p.organization_id = o.id
          JOIN public.project_memberships AS pm
            ON pm.user_id = u.id AND pm.organization_id = o.id AND pm.project_id = p.id
          WHERE o.id = p_organization_id AND p.id = p_project_internal_id
            AND u.id = p_assignee_user_id AND o.status = 'active' AND p.status = 'active'
            AND u.status = 'active' AND om.status = 'active' AND pm.status = 'active'
          LIMIT 1 FOR SHARE OF u, om, o, p, pm
        $function$
    """))
    op.execute(sa.text("""
        CREATE FUNCTION tasker_authority.resolve_notification_recipients_v1(
          p_organization_id uuid, p_project_internal_id uuid, p_recipient_user_ids uuid[]
        ) RETURNS TABLE (user_id uuid)
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog SET row_security = on AS $function$
          SELECT u.id
          FROM public.users AS u
          JOIN public.organization_memberships AS om ON om.user_id = u.id
          JOIN public.organizations AS o ON o.id = om.organization_id
          JOIN public.projects AS p ON p.organization_id = o.id
          JOIN public.project_memberships AS pm
            ON pm.user_id = u.id AND pm.organization_id = o.id AND pm.project_id = p.id
          WHERE o.id = p_organization_id AND p.id = p_project_internal_id
            AND u.id = ANY(p_recipient_user_ids)
            AND o.status = 'active' AND p.status = 'active'
            AND u.status = 'active' AND om.status = 'active' AND pm.status = 'active'
          ORDER BY u.id, om.id, pm.id FOR SHARE OF om, o, pm, p
        $function$
    """))
    op.execute(sa.text("""
        CREATE FUNCTION tasker_authority.check_credential_v1(
          p_user_id uuid, p_credential_kind text, p_credential_id uuid
        ) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog SET row_security = on AS $function$
        BEGIN
          -- PDO allows browser Tasker sessions only. Match PDO's eight-hour idle limit.
          IF p_credential_kind IS DISTINCT FROM 'user_session' THEN
            RETURN false;
          END IF;
          PERFORM s.id FROM public.auth_sessions AS s
          JOIN public.users AS u ON u.id = s.user_id
          WHERE s.id = p_credential_id AND u.id = p_user_id
            AND s.status = 'active' AND u.status = 'active'
            AND (s.expires_at IS NULL OR s.expires_at > clock_timestamp())
            AND coalesce(s.last_activity_at, s.created_at) + interval '8 hours' > clock_timestamp()
          FOR SHARE OF s, u;
          RETURN FOUND;
        END $function$
    """))
    for signature in SIGNATURES:
        function = f"tasker_authority.{signature}"
        op.execute(sa.text(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC"))
    op.execute(sa.text("""
        CREATE TABLE public.pdo_tasker_authorization_codes (
          code_hash text PRIMARY KEY,
          credential_id uuid NOT NULL REFERENCES public.auth_sessions (id) ON DELETE CASCADE,
          user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
          organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
          organization_public_id text NOT NULL,
          project_id uuid NOT NULL REFERENCES public.projects (id) ON DELETE CASCADE,
          project_public_id text NOT NULL,
          expires_at timestamptz NOT NULL
        )
    """))
    op.execute(sa.text("""
        CREATE INDEX ix_pdo_tasker_codes_session_expires
        ON public.pdo_tasker_authorization_codes (credential_id, expires_at)
    """))
    op.execute(sa.text("REVOKE ALL ON public.pdo_tasker_authorization_codes FROM PUBLIC"))
    op.execute(sa.text("ALTER TABLE public.pdo_tasker_authorization_codes ENABLE ROW LEVEL SECURITY"))


def downgrade() -> None:
    op.execute(sa.text("DROP TABLE public.pdo_tasker_authorization_codes"))
    for signature in reversed(SIGNATURES):
        op.execute(sa.text(f"DROP FUNCTION tasker_authority.{signature}"))
    op.execute(sa.text("DROP SCHEMA tasker_authority"))
