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


def test_service_role_page_is_finite_owner_only_and_reports_unassigned() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    url = f"/api/organizations/{ORG_PUBLIC}/service-roles"
    response = client.get(url)
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["definition"]["role_id"] for item in items] == [
        "voice.response",
        "voice.synthesis",
        "voice.transcription",
    ]
    assert all(item["assignment"] is None for item in items)
    assert all(item["resolution"]["eligible"] is False for item in items)
    assert TestClient(ProviderApiFixture(role="member").app).get(url).status_code == 403


def test_voice_response_assignment_uses_exact_connection_readiness_and_revision() -> None:
    fixture = ProviderApiFixture()
    connection = fixture.create_connected_connection(TARGET)
    fixture.enable_and_verify(connection, TARGET, voice=True)
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/service-roles"
    body = {
        "connection_public_id": connection.public_id,
        "target": TARGET.model_dump(mode="json"),
        "settings": {"max_output_tokens": 640},
        "expected_version": 0,
    }
    assigned = client.put(f"{base}/voice.response/assignment", json=body)
    assert assigned.status_code == 200
    assert assigned.json()["version"] == 1
    assert assigned.json()["normalized_manifest"]["role_id"] == "voice.response"

    page = client.get(base).json()["items"]
    response = next(item for item in page if item["definition"]["role_id"] == "voice.response")
    assert response["resolution"] == {
        "eligible": True,
        "reason_codes": [],
        "definition_revision": response["definition"]["definition_revision"],
        "assignment_version": 1,
    }

    stale = client.put(f"{base}/voice.response/assignment", json=body)
    assert stale.status_code == 409
    assert stale.json()["current_version"] == 1
    cleared = client.delete(
        f"{base}/voice.response/assignment",
        params={"expected_version": 1},
    )
    assert cleared.status_code == 204


def test_service_role_rejects_unverified_target_and_closed_settings() -> None:
    fixture = ProviderApiFixture()
    connection = fixture.create_connected_connection(TARGET)
    fixture.enable_and_verify(connection, TARGET, voice=False)
    client = TestClient(fixture.app)
    url = f"/api/organizations/{ORG_PUBLIC}/service-roles/voice.response/assignment"
    body = {
        "connection_public_id": connection.public_id,
        "target": TARGET.model_dump(mode="json"),
        "settings": {},
        "expected_version": 0,
    }
    assert client.put(url, json=body).status_code == 422
    assert client.put(url, json={**body, "settings": {"temperature": 1}}).status_code == 422
