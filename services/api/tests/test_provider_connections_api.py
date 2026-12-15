from __future__ import annotations

import sys

from fastapi.testclient import TestClient

from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry
from provider_fakes import ORG, ORG_PUBLIC, ProviderApiFixture


def _connection_payload() -> dict[str, object]:
    return {
        "label": "OpenAI API",
        "provider_id": "openai",
        "connection_kind": "api",
        "auth_method_id": "openai.api-key",
        "capabilities": ["llm"],
        "endpoint_profile_id": "openai.official",
        "enabled": False,
    }


def test_owner_connection_lifecycle_is_sanitized_and_optimistic() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-connections"

    created = client.post(base, json=_connection_payload())
    assert created.status_code == 201
    connection = created.json()
    public_id = connection["public_id"]
    assert connection["organization_id"] == ORG
    assert connection["version"] == 1
    assert connection["secret_present"] is False
    assert "fields" not in connection
    assert created.headers["cache-control"] == "private, no-store"

    saved = client.put(
        f"{base}/{public_id}/credential",
        json={
            "credential_schema_id": "openai.api-key.v1",
            "credential_schema_version": 1,
            "fields": {"api_key": "never-return-this"},
            "expected_version": 1,
        },
    )
    assert saved.status_code == 200
    assert saved.json()["organization_id"] == ORG
    assert saved.json()["secret_present"] is True
    assert "never-return-this" not in saved.text

    stale = client.patch(
        f"{base}/{public_id}",
        json={"label": "stale", "expected_version": 1},
    )
    assert stale.status_code == 409
    assert stale.json() == {
        "code": "provider.connection_version_conflict",
        "message": "The connection changed before this update.",
        "retryable": False,
        "current_version": 2,
    }

    revoked = client.delete(
        f"{base}/{public_id}/credential",
        params={"expected_version": 2},
    )
    assert revoked.status_code == 204
    detail = client.get(f"{base}/{public_id}").json()
    assert detail["organization_id"] == ORG
    assert detail["secret_present"] is False
    assert detail["status"] == "disconnected"

    deleted = client.delete(
        f"{base}/{public_id}",
        params={"expected_version": 3},
    )
    assert deleted.status_code == 204
    assert client.get(f"{base}/{public_id}").status_code == 404


def test_member_reads_but_cannot_mutate_and_cross_org_is_not_found() -> None:
    fixture = ProviderApiFixture(role="member")
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-connections"
    assert client.get(base).status_code == 200
    denied = client.post(base, json=_connection_payload())
    assert denied.status_code == 403
    assert denied.json()["code"] == "provider.owner_required"
    assert client.get("/api/organizations/org-other/provider-connections").status_code == 404


def test_connection_list_and_detail_responses_revalidate_without_explicit_nulls() -> None:
    """Regression: the detail dump re-emitted optional schema fields as explicit nulls,
    so the list endpoint failed ProviderConnectionPage validation with HTTP 500."""
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-connections"
    created = client.post(base, json=_connection_payload())
    assert created.status_code == 201

    listed = client.get(base, params={"include_disabled": True})
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert len(items) == 1
    schema = items[0]["credential_schema"]
    assert schema is not None
    assert "allowed_values" not in schema["fields"][0]
    assert "source_path" not in schema["provenance"]
    assert "source_hash" not in schema["provenance"]

    detail = client.get(f"{base}/{created.json()['public_id']}")
    assert detail.status_code == 200
    detail_schema = detail.json()["credential_schema"]
    assert detail_schema is not None
    assert "allowed_values" not in detail_schema["fields"][0]


def test_credential_schema_identity_is_required_and_never_echoed() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-connections"
    public_id = client.post(base, json=_connection_payload()).json()["public_id"]

    wrong = client.put(
        f"{base}/{public_id}/credential",
        json={
            "credential_schema_id": "xai.api-key.v1",
            "credential_schema_version": 1,
            "fields": {"api_key": "never-return-this"},
            "expected_version": 1,
        },
    )
    assert wrong.status_code == 404
    assert "never-return-this" not in wrong.text

    closed = client.post(
        base,
        json={**_connection_payload(), "base_url": "https://attacker.invalid"},
    )
    assert closed.status_code == 422


def test_provider_action_uses_sse_and_has_no_polling_status_route() -> None:
    fixture = ProviderApiFixture()
    fixture.app.state.subscription_runtime_registry = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE=sys.executable,
        )
    )
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-connections"
    public_id = client.post(
        base,
        json={
            "label": "Codex subscription",
            "provider_id": "openai",
            "connection_kind": "subscription_runtime",
            "auth_method_id": "openai.codex-subscription",
            "capabilities": ["llm"],
            "runtime_profile_id": "openai.codex-v1",
            "enabled": False,
        },
    ).json()["public_id"]

    started = client.post(
        f"{base}/{public_id}/actions",
        json={"action": "login", "expected_version": 1},
    )
    assert started.status_code == 202
    action = started.json()
    assert "event_path" in action
    with client.stream("GET", action["event_path"]) as stream:
        assert stream.status_code == 200
        body = "".join(stream.iter_text())
    assert "event: accepted" in body
    assert "event: started" in body
    assert "event: succeeded" in body
    assert "token" not in body.casefold()
    assert client.get(action["event_path"].removesuffix("/events")).status_code == 404


def test_configured_api_connection_can_start_exact_target_verification_before_connected() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-connections"
    created = client.post(base, json={**_connection_payload(), "enabled": True}).json()
    public_id = created["public_id"]
    saved = client.put(
        f"{base}/{public_id}/credential",
        json={
            "credential_schema_id": "openai.api-key.v1",
            "credential_schema_version": 1,
            "fields": {"api_key": "never-return-this"},
            "expected_version": created["version"],
        },
    )
    assert saved.status_code == 200
    assert saved.json()["status"] == "disconnected"

    target = {
        "capability": "llm",
        "provider_id": "openai",
        "model_id": "gpt-5",
        "variant_id": "low",
    }
    policy = client.put(
        f"/api/organizations/{ORG_PUBLIC}/provider-target-policies",
        json={"target": target, "enabled": True, "expected_version": 0},
    )
    assert policy.status_code == 200

    started = client.post(
        f"{base}/{public_id}/actions",
        json={
            "action": "verify",
            "capability": "llm",
            "expected_version": saved.json()["version"],
            "target": target,
            "verification_kind": "runtime",
        },
    )
    assert started.status_code == 202
    assert started.json()["connection_public_id"] == public_id
