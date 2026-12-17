"""Project-wide main thread. No invitation, credential, process or memory authority."""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

from app.schemas.chat_submissions import SubmissionError, SubmissionOrigin


class ParticipantsRequest(SubmissionOrigin):
    type: Literal["thread.participants.request"]
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")


class Participant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    kind: Literal["person", "agent"]
    label: str = Field(min_length=1, max_length=200)
    role: Literal["owner", "editor", "viewer"] | None = None
    state: Literal["available", "offline", "draft", "ambiguous"] | None = None
    mention: str | None = None


def person_key(chat_id, user_id) -> str:
    # Scope the same authenticated human separately in every thread. Never
    # broadcast an account, email, membership ID, token or session identifier.
    return "human-" + hashlib.sha256(f"{chat_id}/{user_id}".encode()).hexdigest()[:32]


def person_label(value) -> str:
    name = "".join(c for c in (value or "") if ord(c) >= 32 and ord(c) != 127).strip()[:120]
    return name if name and name.casefold() != "system" else "user"


def live_member(db, scope, auth_id):
    """One read at fanout time. Receiving traffic must not reset the idle clock."""
    from app.stores.identity_db import (
        AuthSession, ChatSession, Organization, OrganizationMembership, Project,
        ProjectMembership, SqlAlchemyIdentityStore, User,
    )
    now = datetime.now(timezone.utc)
    idle_limit = now - timedelta(seconds=SqlAlchemyIdentityStore.DEFAULT_IDLE_TIMEOUT_SECONDS)
    org_id, project_id = uuid.UUID(str(scope.organization_id)), uuid.UUID(str(scope.project_id))
    return db.execute(
        select(ProjectMembership.role, User.display_name)
        .select_from(AuthSession)
        .join(User, User.id == AuthSession.user_id)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .join(ProjectMembership, ProjectMembership.user_id == User.id)
        .join(Project, Project.id == ProjectMembership.project_id)
        .join(ChatSession, ChatSession.project_id == Project.id)
        .where(
            AuthSession.id == uuid.UUID(str(auth_id)), AuthSession.status == "active",
            or_(AuthSession.expires_at.is_(None), AuthSession.expires_at > now),
            func.coalesce(AuthSession.last_activity_at, AuthSession.created_at) > idle_limit,
            User.id == uuid.UUID(str(scope.user_id)), User.status == "active",
            Organization.id == org_id, Organization.status == "active",
            OrganizationMembership.status == "active",
            ProjectMembership.organization_id == org_id, ProjectMembership.status == "active",
            Project.id == project_id, Project.organization_id == org_id, Project.status == "active",
            ChatSession.organization_id == org_id, ChatSession.id == uuid.UUID(str(scope.chat_session_id)),
            ChatSession.status == "active", ChatSession.archived_at.is_(None),
        )
    ).one_or_none()


def people_in_project(db, scope) -> list[Participant]:
    from app.stores.identity_db import OrganizationMembership, ProjectMembership, User

    rows = db.execute(
        select(User.id, User.display_name, ProjectMembership.role)
        .join(ProjectMembership, ProjectMembership.user_id == User.id)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .where(
            ProjectMembership.organization_id == scope.organization_id,
            ProjectMembership.project_id == scope.project_id,
            OrganizationMembership.organization_id == scope.organization_id,
            ProjectMembership.status == "active",
            OrganizationMembership.status == "active",
            User.status == "active",
        )
        .order_by(User.display_name, User.id)
    ).all()
    if not any(row.id == scope.user_id for row in rows):
        raise SubmissionError("message.scope_not_found")
    return [Participant(key=person_key(scope.chat_session_id, row.id), kind="person",
                        label=person_label(row.display_name), role=row.role) for row in rows]


def agent_participants(definitions, eligible, online) -> list[Participant]:
    items = []
    for agent in definitions:
        if agent.lifecycle_state == "archived":
            continue
        name = agent.name.casefold()
        choices = eligible.get(name, set())
        if agent.definition_source == "project_r2":
            state = "draft"
        elif agent.public_id not in online or agent.public_id not in choices:
            state = "offline"
        elif len(choices) != 1 or name in {"both", "all"} or not re.fullmatch(r"[\w-]+", name):
            state = "ambiguous"
        else:
            state = "available"
        items.append(Participant(key=agent.public_id, kind="agent", label=agent.label or agent.name,
                                 state=state, mention=agent.name if state == "available" else None))
    return sorted(items, key=lambda a: (a.state != "available", a.label.casefold(), a.key))
