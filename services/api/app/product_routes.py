"""Browser product route helpers returned by API responses."""

from __future__ import annotations

from urllib.parse import quote


def _required_segment(value: str, *, name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{name} is required")
    return quote(normalized, safe="")


def organization_project_chat_url(
    session_hash: str,
    organization_public_id: str,
    project_public_id: str,
) -> str:
    """Compatibility name for the canonical project-session chat activity."""
    return organization_project_session_url(
        session_hash,
        organization_public_id,
        project_public_id,
    )


def organization_projects_url(organization_public_id: str) -> str:
    """Canonical organization project registry URL."""
    organization = _required_segment(
        organization_public_id,
        name="organization_public_id",
    )
    return f"/o/{organization}/projects"


def organization_project_library_url(
    organization_public_id: str,
    project_public_id: str,
) -> str:
    """Canonical project File Explorer URL."""
    organization = _required_segment(
        organization_public_id,
        name="organization_public_id",
    )
    project = _required_segment(project_public_id, name="project_public_id")
    return f"/o/{organization}/p/{project}/library"


def organization_project_session_url(
    session_hash: str,
    organization_public_id: str,
    project_public_id: str,
) -> str:
    """Canonical project-session URL for the chat activity."""
    organization = _required_segment(
        organization_public_id,
        name="organization_public_id",
    )
    project = _required_segment(project_public_id, name="project_public_id")
    session = _required_segment(session_hash, name="session_hash")
    return f"/o/{organization}/p/{project}/session/{session}/chat"


def organization_project_session_chat_url(
    session_hash: str,
    chat_hash: str,
    organization_public_id: str,
    project_public_id: str,
) -> str:
    """Canonical URL for one child chat inside a project session."""
    parent = organization_project_session_url(
        session_hash,
        organization_public_id,
        project_public_id,
    )
    child = _required_segment(chat_hash, name="chat_hash")
    return f"{parent}/{child}"
