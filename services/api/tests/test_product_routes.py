"""Product route helpers."""

from __future__ import annotations

import pytest

from app.product_routes import organization_project_library_url, organization_project_session_url


def test_organization_project_library_url_is_the_project_file_explorer():
    assert organization_project_library_url(
        "route-test-organization",
        "route-test-project",
    ) == "/o/route-test-organization/p/route-test-project/library"


def test_organization_project_chat_url_uses_public_organization_and_project_ids():
    from app.product_routes import organization_project_chat_url

    url = organization_project_chat_url(
        "route-test-session",
        "route-test-organization",
        "route-test-project",
    )
    assert url == (
        "/o/route-test-organization/p/route-test-project"
        "/session/route-test-session/chat"
    )


def test_organization_project_session_url_uses_chat_activity():
    url = organization_project_session_url(
        "primary",
        "route-test-organization",
        "route-test-project",
    )
    assert url == (
        "/o/route-test-organization/p/route-test-project/session/primary/chat"
    )


def test_project_session_url_encodes_every_public_identity_segment():
    url = organization_project_session_url(
        "session/one",
        "organization one",
        "project/one",
    )
    assert url == (
        "/o/organization%20one/p/project%2Fone/session/session%2Fone/chat"
    )


def test_project_urls_require_organization_and_project_context():
    from app.product_routes import organization_project_chat_url

    with pytest.raises(ValueError, match="organization_public_id is required"):
        organization_project_chat_url("primary", "", "project")
    with pytest.raises(ValueError, match="project_public_id is required"):
        organization_project_chat_url("primary", "organization", "")
