from __future__ import annotations

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.documents_capabilities import DocumentsCapabilitySettings
from app.routes import documents as documents_routes


CAPABILITY_PATH = "/api/o/organization-public/projects/project-public/documents/capability"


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


def _settings() -> DocumentsCapabilitySettings:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return DocumentsCapabilitySettings(private_key_pem=pem)


def _client(role: str = "owner", *, configured: bool = True) -> TestClient:
    app = FastAPI()
    app.include_router(documents_routes.router)
    app.dependency_overrides[resolve_project_context] = lambda: _context(role)
    if configured:
        app.state.documents_capability_settings = _settings()
    return TestClient(app)


def test_authenticated_project_context_receives_no_store_capability() -> None:
    with _client() as client:
        response = client.post(CAPABILITY_PATH, json={"operations": ["documents:list"]})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie"
    payload = response.json()
    assert payload["token_type"] == "Bearer"
    assert payload["operations"] == ["documents:list"]
    assert payload["token"].count(".") == 2


def test_viewer_mutation_request_is_rejected() -> None:
    with _client("viewer") as client:
        response = client.post(CAPABILITY_PATH, json={"operations": ["documents:trash"]})
    assert response.status_code == 403
    assert response.json()["code"] == "documents.operation_not_authorized"


def test_missing_signer_reports_stable_unavailable_state(monkeypatch) -> None:
    monkeypatch.delenv("PDO_DOCUMENTS_CAPABILITY_PRIVATE_KEY", raising=False)
    with _client(configured=False) as client:
        response = client.post(CAPABILITY_PATH, json={"operations": ["documents:list"]})
    assert response.status_code == 503
    assert response.json() == {
        "code": "documents.service_unavailable",
        "message": "Documents is not available because its secure service boundary is not configured.",
        "retryable": True,
    }
