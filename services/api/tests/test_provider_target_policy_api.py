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


def test_owner_enables_exact_target_with_version_and_stale_update_conflicts() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    url = f"/api/organizations/{ORG_PUBLIC}/provider-target-policies"
    body = {
        "target": TARGET.model_dump(mode="json"),
        "enabled": True,
        "expected_version": 0,
    }
    enabled = client.put(url, json=body)
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True
    assert enabled.json()["version"] == 1

    stale = client.put(url, json=body)
    assert stale.status_code == 409
    assert stale.json()["current_version"] == 1


def test_unknown_target_and_nonowner_fail_closed() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    url = f"/api/organizations/{ORG_PUBLIC}/provider-target-policies"
    unknown = client.put(
        url,
        json={
            "target": {
                "capability": "llm",
                "provider_id": "openai",
                "model_id": "not-a-model",
                "variant_id": None,
            },
            "enabled": True,
            "expected_version": 0,
        },
    )
    assert unknown.status_code == 422

    member = TestClient(ProviderApiFixture(role="member").app)
    assert member.put(
        url,
        json={
            "target": TARGET.model_dump(mode="json"),
            "enabled": True,
            "expected_version": 0,
        },
    ).status_code == 403
