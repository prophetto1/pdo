from __future__ import annotations

from fastapi.testclient import TestClient

from app.schemas.provider_connections import LlmTarget
from provider_fakes import ORG_PUBLIC, ProviderApiFixture


TARGET = LlmTarget(
    capability="llm",
    provider_id="openai",
    model_id="gpt-5",
    variant_id="low",
)


def test_service_role_page_is_empty_owner_only_after_voice_retirement() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    url = f"/api/organizations/{ORG_PUBLIC}/service-roles"
    response = client.get(url)
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert TestClient(ProviderApiFixture(role="member").app).get(url).status_code == 403


def test_retired_voice_response_assignment_is_unavailable() -> None:
    fixture = ProviderApiFixture()
    connection = fixture.create_connected_connection(TARGET)
    fixture.enable_and_verify(connection, TARGET, voice=True)
    client = TestClient(fixture.app)
    url = f"/api/organizations/{ORG_PUBLIC}/service-roles/voice.response/assignment"
    body = {
        "connection_public_id": connection.public_id,
        "target": TARGET.model_dump(mode="json"),
        "settings": {},
        "expected_version": 0,
    }
    assert client.put(url, json=body).status_code == 404
