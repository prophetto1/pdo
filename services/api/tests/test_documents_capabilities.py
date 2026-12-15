from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.auth.tenancy import ProjectContext
from app.documents_capabilities import (
    DocumentsCapabilityAuthorizationError,
    DocumentsCapabilitySettings,
    issue_documents_capability,
)


def _context(role: str = "owner") -> ProjectContext:
    return ProjectContext(
        user_id="user-internal",
        organization_id="organization-internal",
        organization_public_id="organization-public",
        organization_membership_id="organization-membership",
        organization_membership_role="owner",
        project_id="project-internal",
        project_public_id="project-public",
        project_membership_id="project-membership",
        project_membership_role=role,
    )


def _settings() -> tuple[DocumentsCapabilitySettings, Ed25519PrivateKey]:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return (
        DocumentsCapabilitySettings(
            private_key_pem=pem,
            issuer="test-pdo",
            audience="test-documents",
            key_id="test-key",
        ),
        key,
    )


def _decode_segment(value: str) -> dict:
    padding = "=" * (-len(value) % 4)
    return json.loads(base64.urlsafe_b64decode(value + padding))


def test_issues_pinned_project_scoped_ed25519_capability() -> None:
    settings, private_key = _settings()
    issued = issue_documents_capability(
        context=_context(),
        requested_operations=["documents:read", "documents:list", "documents:read"],
        settings=settings,
        now_epoch_seconds=1_800_000_000,
    )

    encoded_header, encoded_claims, encoded_signature = issued.token.split(".")
    header = _decode_segment(encoded_header)
    claims = _decode_segment(encoded_claims)
    signature = base64.urlsafe_b64decode(encoded_signature + "=" * (-len(encoded_signature) % 4))
    private_key.public_key().verify(
        signature,
        f"{encoded_header}.{encoded_claims}".encode("ascii"),
    )

    assert header == {"alg": "EdDSA", "kid": "test-key", "typ": "pdo-documents+jwt"}
    assert claims["iss"] == "test-pdo"
    assert claims["aud"] == "test-documents"
    assert claims["sub"] == "user-internal"
    assert claims["pdo_organization_id"] == "organization-internal"
    assert claims["pdo_organization_public_id"] == "organization-public"
    assert claims["pdo_project_id"] == "project-internal"
    assert claims["pdo_project_public_id"] == "project-public"
    assert claims["operations"] == ["documents:list", "documents:read"]
    assert claims["exp"] - claims["iat"] == 120
    assert issued.operations == ("documents:list", "documents:read")


def test_destructive_capability_is_limited_to_thirty_seconds() -> None:
    settings, _ = _settings()
    issued = issue_documents_capability(
        context=_context("editor"),
        requested_operations=["documents:delete"],
        settings=settings,
        now_epoch_seconds=1_800_000_000,
    )
    claims = _decode_segment(issued.token.split(".")[1])
    assert claims["exp"] - claims["iat"] == 30


def test_viewer_cannot_receive_mutating_capability() -> None:
    settings, _ = _settings()
    with pytest.raises(DocumentsCapabilityAuthorizationError):
        issue_documents_capability(
            context=_context("viewer"),
            requested_operations=["documents:create"],
            settings=settings,
        )


def test_unknown_operation_fails_closed() -> None:
    settings, _ = _settings()
    with pytest.raises(DocumentsCapabilityAuthorizationError):
        issue_documents_capability(
            context=_context(),
            requested_operations=["documents:admin"],
            settings=settings,
        )
