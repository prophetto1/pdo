"""PDO-issued, one-use Tasker grants backed by the existing identity database."""

import hashlib
import secrets

from sqlalchemy import Engine, text

from app.auth.tenancy import ProjectContext

_ACCESS = text("""
    SELECT * FROM tasker_authority.resolve_project_access_v1(
        cast(:user_id as uuid), cast(:organization_id as uuid), :organization_public_id,
        cast(:project_id as uuid), :project_public_id, 'read', true
    )
""")
_CREDENTIAL = text("""
    SELECT tasker_authority.check_credential_v1(
        cast(:user_id as uuid), 'user_session', cast(:credential_id as uuid)
    )
""")


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


class SqlAlchemyTaskerAuthorityStore:
    def __init__(self, engine: Engine):
        self._engine = engine

    def mint(self, project: ProjectContext, credential_id: str) -> dict | None:
        code = f"pdotac_{secrets.token_urlsafe(32)}"
        params = {
            "code_hash": _digest(code),
            "credential_id": credential_id,
            "user_id": project.user_id,
            "organization_id": project.organization_id,
            "organization_public_id": project.organization_public_id,
            "project_id": project.project_id,
            "project_public_id": project.project_public_id,
        }
        with self._engine.begin() as transaction:
            if transaction.execute(_ACCESS, params).first() is None:
                return None
            if not transaction.scalar(_CREDENTIAL, params):
                return None
            transaction.execute(text("""
                DELETE FROM pdo_tasker_authorization_codes
                WHERE credential_id = :credential_id AND expires_at <= clock_timestamp()
            """), params)
            expires_at = transaction.scalar(text("""
                INSERT INTO pdo_tasker_authorization_codes (
                    code_hash, credential_id, user_id, organization_id, organization_public_id,
                    project_id, project_public_id, expires_at
                ) VALUES (
                    :code_hash, :credential_id, :user_id, :organization_id, :organization_public_id,
                    :project_id, :project_public_id, clock_timestamp() + interval '60 seconds'
                )
                RETURNING expires_at
            """), params)
        return {"authorization_code": code, "expires_at": expires_at}

    def redeem(self, code: str) -> dict | None:
        with self._engine.begin() as transaction:
            # Select without locking the code first. Project and credential
            # locks everywhere precede the final atomic consume.
            grant = transaction.execute(text("""
                SELECT credential_id, user_id, organization_id, organization_public_id,
                       project_id, project_public_id
                FROM pdo_tasker_authorization_codes
                WHERE code_hash = :code_hash AND expires_at > clock_timestamp()
            """), {"code_hash": _digest(code)}).mappings().first()
            if grant is None:
                return None
            access = transaction.execute(_ACCESS, grant).mappings().first()
            if access is None or not transaction.scalar(_CREDENTIAL, grant):
                return None
            consumed = transaction.scalar(text("""
                DELETE FROM pdo_tasker_authorization_codes
                WHERE code_hash = :code_hash AND expires_at > clock_timestamp()
                RETURNING credential_id
            """), {"code_hash": _digest(code)})
            if consumed is None:
                return None
            return {"user_id": grant["user_id"], "credential_id": consumed, **access}

    def list_members(self, project: ProjectContext) -> list[dict]:
        with self._engine.connect() as connection:
            members = connection.execute(text("""
                SELECT p.id, p.user_id, p.role, u.display_name
                FROM public.project_memberships AS p
                JOIN public.organization_memberships AS o
                  ON o.organization_id = p.organization_id AND o.user_id = p.user_id
                JOIN public.users AS u ON u.id = p.user_id
                WHERE p.organization_id = cast(:organization as uuid)
                  AND p.project_id = cast(:project as uuid)
                  AND p.status = 'active' AND o.status = 'active' AND u.status = 'active'
                  AND p.role IN ('owner', 'editor', 'viewer')
                ORDER BY lower(u.display_name), p.user_id
            """), {"organization": project.organization_id, "project": project.project_id})
            return [
                {"id": str(member.id), "role": member.role, "userId": str(member.user_id),
                 "user": {"id": str(member.user_id), "name": member.display_name}}
                for member in members
            ]
