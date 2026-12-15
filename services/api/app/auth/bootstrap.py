"""Shared auth bootstrap for Organization -> Project product context."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from app.observability import get_meter
from app.product_routes import (
    organization_project_library_url,
    organization_project_session_chat_url,
    organization_projects_url,
)
from app.stores.identity_db import SessionIssuanceBusy


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "email": user["email_normalized"],
        "display_name": user["display_name"],
    }


def public_organization(organization: dict[str, Any]) -> dict[str, Any]:
    return {
        "public_id": organization["public_id"],
        "name": organization["name"],
        "tier": organization["tier"],
    }


def public_project(project: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": project["project_public_id"],
        "project_id": project["project_public_id"],
        "name": project["name"],
        "is_default": project["is_default"],
    }


def public_chat_session(
    chat_session: dict[str, Any],
    project: dict[str, Any],
    *,
    chat_hash: str | None = None,
) -> dict[str, Any]:
    payload = {
        "session_hash": chat_session["session_hash"],
        "title": chat_session["title"],
        "mode": chat_session["mode"],
        "project_id": project["project_public_id"],
    }
    if chat_hash:
        payload["chat_hash"] = chat_hash
    return payload


def public_organization_membership(organization: dict[str, Any]) -> dict[str, Any]:
    return {
        "public_id": organization["public_id"],
        "name": organization["name"],
        "tier": organization["tier"],
        "role": organization["role"],
    }


def _optional_project_context(
    store,
    *,
    organization: dict[str, Any],
    user: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    chat_session = store.get_primary_chat_session(
        organization_id=organization["id"],
        user_id=user["id"],
    )
    if chat_session is None:
        return None
    project = store.get_project(
        organization_id=organization["id"],
        project_id=chat_session["project_id"],
    )
    if project is None:
        return None
    return chat_session, project


def _default_route(
    organization: dict[str, Any],
    project: dict[str, Any],
    chat_session: dict[str, Any],
    *,
    chat_hash: str | None = None,
) -> str:
    if chat_hash:
        return organization_project_session_chat_url(
            chat_session["session_hash"],
            chat_hash,
            organization["public_id"],
            project["project_public_id"],
        )
    return organization_project_library_url(
        organization["public_id"],
        project["project_public_id"],
    )


def build_session_payload(
    store,
    *,
    user: dict[str, Any],
    organization: dict[str, Any],
    expected_password_credential_id: str | None = None,
    expected_password_hash: str | None = None,
) -> dict[str, Any]:
    context = _optional_project_context(
        store,
        organization=organization,
        user=user,
    )
    chat_session, project = context if context is not None else (None, None)
    issuance_options: dict[str, Any] = {}
    if expected_password_credential_id is not None:
        issuance_options["expected_password_credential_id"] = (
            expected_password_credential_id
        )
        issuance_options["expected_password_hash"] = expected_password_hash
    try:
        issued = store.issue_session(
            user_id=user["id"],
            active_organization_id=organization["id"],
            active_project_id=project["id"] if project is not None else None,
            active_chat_session_id=(
                chat_session["id"] if chat_session is not None else None
            ),
            **issuance_options,
        )
    except SessionIssuanceBusy as exc:
        raise HTTPException(
            status_code=503,
            detail="session issuance is temporarily unavailable",
            headers={"Retry-After": "1"},
        ) from exc
    payload: dict[str, Any] = {
        "token": issued["token"],
        "expires_at": issued["expires_at"],
        "user": public_user(user),
        "organization": public_organization(organization),
        "default_route": organization_projects_url(organization["public_id"]),
    }
    if project is not None and chat_session is not None:
        payload.update(
            {
                "project": public_project(project),
                "chat_session": public_chat_session(chat_session, project),
                "default_route": _default_route(
                    organization,
                    project,
                    chat_session,
                ),
            }
        )
    else:
        get_meter().create_counter(
            "pdo.auth.projectless_session.issue.count",
            description="Successfully issued PDO sessions without an active project.",
        ).add(1, {"result": "issued"})
    return payload


def build_active_organization_payload(
    store,
    *,
    user: dict[str, Any],
    organization: dict[str, Any],
) -> dict[str, Any]:
    context = _optional_project_context(
        store,
        organization=organization,
        user=user,
    )
    payload: dict[str, Any] = {
        "organization": public_organization(organization),
        "default_route": organization_projects_url(organization["public_id"]),
    }
    if context is not None:
        chat_session, project = context
        payload.update(
            {
                "project": public_project(project),
                "chat_session": public_chat_session(chat_session, project),
                "default_route": _default_route(
                    organization,
                    project,
                    chat_session,
                ),
            }
        )
    return payload


def build_account_payload(
    store,
    *,
    session: dict[str, Any],
    user: dict[str, Any],
) -> dict[str, Any]:
    organization = store.active_organization_for_session(session, user_id=user["id"])
    payload: dict[str, Any] = {
        "user": {
            "id": user["id"],
            "email": user["email_normalized"],
            "display_name": user["display_name"],
            "status": user["status"],
            "created_at": user["created_at"],
        }
    }
    if organization is None:
        return payload

    active_context = store.active_project_chat_for_session(
        session,
        organization_id=organization["id"],
        user_id=user["id"],
    )
    if active_context is None:
        payload.update(
            {
                "organization": public_organization(organization),
                "default_route": organization_projects_url(
                    organization["public_id"]
                ),
            }
        )
        return payload
    chat_session, project = active_context
    active_child = store.active_project_session_chat_for_session(
        session,
        organization_id=organization["id"],
        user_id=user["id"],
    )
    if active_child and (
        active_child["session_hash"] != chat_session["session_hash"]
        or active_child["project_id"] != project["id"]
    ):
        active_child = None
    public_session = chat_session if active_child is None else {
        **chat_session,
        "title": active_child["title"],
        "mode": active_child["mode"],
    }
    active_chat_hash = active_child["chat_hash"] if active_child else None
    payload.update(
        {
            "organization": public_organization(organization),
            "project": public_project(project),
            "chat_session": public_chat_session(
                public_session,
                project,
                chat_hash=active_chat_hash,
            ),
            "default_route": _default_route(
                organization,
                project,
                chat_session,
                chat_hash=active_chat_hash,
            ),
        }
    )
    return payload
