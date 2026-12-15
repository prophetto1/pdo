from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from app.config import _apply_env_overrides
from app.local_runtime_bindings import BindingNotFoundError, BindingView, EnrollmentGrant
from app.local_runtime_config import LocalRuntimeSettings
from app.routes.local_runtimes import router
from app.schemas.local_runtimes import LocalRuntimeEnrollmentResponse


ORGANIZATION_ID = "11111111-1111-4111-8111-111111111111"
PROJECT_ID = "22222222-2222-4222-8222-222222222222"
OTHER_PROJECT_ID = "33333333-3333-4333-8333-333333333333"
USER_ID = "44444444-4444-4444-8444-444444444444"
ORGANIZATION_PUBLIC_ID = "org_local_runtime_test"
PROJECT_PUBLIC_ID = "project_local_runtime_test"
OTHER_PROJECT_PUBLIC_ID = "project_other_runtime_test"
ENROLLMENT_SECRET = "route_test_enrollment_secret_0123456789abcdef"
EXPIRES_AT = datetime(2026, 8, 24, 19, 10, tzinfo=UTC)


class _IdentityStore:
    def __init__(self, role: str) -> None:
        self.role = role

    def validate_session(self, token: str):
        return {"user_id": USER_ID} if token == "session-token" else None

    def get_organization_by_public_id(self, public_id: str):
        if public_id != ORGANIZATION_PUBLIC_ID:
            return None
        return {"id": ORGANIZATION_ID, "public_id": public_id, "status": "active"}

    def get_membership(self, *, organization_id: str, user_id: str):
        if organization_id != ORGANIZATION_ID or user_id != USER_ID:
            return None
        return {
            "id": "55555555-5555-4555-8555-555555555555",
            "role": "owner",
            "status": "active",
        }

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        if organization_id != ORGANIZATION_ID:
            return None
        if project_public_id == PROJECT_PUBLIC_ID:
            return {"id": PROJECT_ID, "project_public_id": PROJECT_PUBLIC_ID}
        if project_public_id == OTHER_PROJECT_PUBLIC_ID:
            return {"id": OTHER_PROJECT_ID, "project_public_id": OTHER_PROJECT_PUBLIC_ID}
        return None

    def get_project_membership(self, *, organization_id: str, project_id: str, user_id: str):
        if (
            organization_id != ORGANIZATION_ID
            or user_id != USER_ID
            or project_id != PROJECT_ID
        ):
            return None
        return {
            "id": "66666666-6666-4666-8666-666666666666",
            "role": self.role,
            "status": "active",
        }


def _binding(*, status: str = "active", revoked_at: datetime | None = None) -> BindingView:
    return BindingView(
        binding_public_id="lrb_route_test",
        organization_id=ORGANIZATION_ID,
        project_id=PROJECT_ID,
        organization_public_id=ORGANIZATION_PUBLIC_ID,
        project_public_id=PROJECT_PUBLIC_ID,
        created_by_user_id=USER_ID,
        installation_id="77777777-7777-4777-8777-777777777777",
        machine_label="Operator workstation",
        runtime_platform="windows",
        runtime_version="0.1.0",
        protocol_version=1,
        capabilities=("runtime.capabilities.read", "runtime.health.read"),
        status=status,
        last_accepted_client_sequence=9,
        next_server_sequence=4,
        last_acknowledged_server_sequence=3,
        last_connected_at=datetime(2026, 8, 24, 18, 30, tzinfo=UTC),
        last_seen_at=datetime(2026, 8, 24, 18, 31, tzinfo=UTC),
        last_disconnected_at=None,
        revoked_at=revoked_at,
        created_at=datetime(2026, 8, 24, 18, 20, tzinfo=UTC),
        updated_at=datetime(2026, 8, 24, 18, 31, tzinfo=UTC),
    )


class _BindingStore:
    def __init__(self) -> None:
        self.create_calls: list[dict[str, object]] = []
        self.revoke_calls: list[dict[str, object]] = []
        self.current = _binding()

    def create_enrollment(self, **kwargs) -> EnrollmentGrant:
        self.create_calls.append(kwargs)
        return EnrollmentGrant(
            enrollment_public_id="lre_route_test",
            enrollment_secret=ENROLLMENT_SECRET,
            expires_at=EXPIRES_AT,
        )

    def list_bindings(self, *, organization_id: str, project_id: str):
        assert (organization_id, project_id) == (ORGANIZATION_ID, PROJECT_ID)
        return (self.current,)

    def revoke_binding(self, **kwargs) -> BindingView:
        self.revoke_calls.append(kwargs)
        if (
            kwargs["organization_id"] != ORGANIZATION_ID
            or kwargs["project_id"] != PROJECT_ID
            or kwargs["binding_public_id"] != self.current.binding_public_id
        ):
            raise BindingNotFoundError("binding is unavailable")
        if self.current.status == "active":
            self.current = _binding(status="revoked", revoked_at=EXPIRES_AT)
        return self.current


class _RouteFixture:
    def __init__(self, *, role: str = "owner", public_target: str | None = "grpc.pdo.test:443", runtime_base_url: str | None = None):
        self.store = _BindingStore()
        app = FastAPI()
        app.include_router(router)
        app.state.identity_store = _IdentityStore(role)
        app.state.local_runtime_binding_store = self.store
        app.state.pdo_config = {
            "local_runtime": {
                "gateway_host": "0.0.0.0",
                "gateway_port": 7110,
                "reflection": False,
                "allow_insecure_loopback": False,
                **({"public_target": public_target} if public_target is not None else {}),
                **({"runtime_base_url": runtime_base_url} if runtime_base_url is not None else {}),
            }
        }
        self.app = app
        self.client = TestClient(app)

    def authenticate(self, *, csrf: bool = True) -> None:
        self.client.cookies.set(SESSION_COOKIE_NAME, "session-token")
        if csrf:
            self.client.cookies.set(CSRF_COOKIE_NAME, "csrf-token")

    @property
    def csrf_headers(self) -> dict[str, str]:
        return {CSRF_HEADER_NAME: "csrf-token"}

    @property
    def base(self) -> str:
        return (
            f"/api/organizations/{ORGANIZATION_PUBLIC_ID}"
            f"/projects/{PROJECT_PUBLIC_ID}"
        )


def test_no_session_and_outside_scope_fail_closed() -> None:
    fixture = _RouteFixture()
    response = fixture.client.get(f"{fixture.base}/local-runtime-bindings")
    assert response.status_code == 401
    assert response.json() == {"detail": "missing session credential"}

    fixture.authenticate()
    response = fixture.client.get(
        f"/api/organizations/org_outside/projects/{PROJECT_PUBLIC_ID}"
        "/local-runtime-bindings"
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "not found"}


@pytest.mark.parametrize("role", ["owner", "editor"])
def test_owner_and_editor_can_create_and_revoke(role: str) -> None:
    fixture = _RouteFixture(role=role)
    fixture.authenticate()

    created = fixture.client.post(
        f"{fixture.base}/local-runtime-enrollments",
        headers=fixture.csrf_headers,
    )
    revoked = fixture.client.request(
        "DELETE",
        f"{fixture.base}/local-runtime-bindings/lrb_route_test",
        json={},
        headers=fixture.csrf_headers,
    )

    assert created.status_code == 201
    assert created.json() == {
        "enrollment_id": "lre_route_test",
        "enrollment_secret": ENROLLMENT_SECRET,
        "expires_at": "2026-08-24T19:10:00Z",
        "grpc_target": "grpc.pdo.test:443",
        "protocol_version": 1,
    }
    assert created.text.count(ENROLLMENT_SECRET) == 1
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"


def test_viewer_reads_safe_projection_but_cannot_mutate() -> None:
    fixture = _RouteFixture(role="viewer")
    fixture.authenticate()

    listed = fixture.client.get(f"{fixture.base}/local-runtime-bindings")
    denied_create = fixture.client.post(
        f"{fixture.base}/local-runtime-enrollments",
        headers=fixture.csrf_headers,
    )
    denied_revoke = fixture.client.request(
        "DELETE",
        f"{fixture.base}/local-runtime-bindings/lrb_route_test",
        json={},
        headers=fixture.csrf_headers,
    )

    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert set(item) == {
        "binding_id",
        "installation_id",
        "machine_label",
        "runtime_platform",
        "runtime_version",
        "protocol_version",
        "capabilities",
        "status",
        "last_connected_at",
        "last_seen_at",
        "last_disconnected_at",
        "revoked_at",
        "created_at",
    }
    serialized = listed.text.casefold()
    for forbidden in (
        "enrollment_secret",
        "binding_credential",
        "secret_hash",
        "credential_hash",
        "organization_id",
        "project_id",
        "created_by_user_id",
        "last_accepted_client_sequence",
        "next_server_sequence",
        "last_acknowledged_server_sequence",
    ):
        assert forbidden not in serialized
    assert denied_create.status_code == 403
    assert denied_revoke.status_code == 403


def test_mutations_require_existing_csrf_contract() -> None:
    fixture = _RouteFixture()
    fixture.authenticate(csrf=False)

    created = fixture.client.post(f"{fixture.base}/local-runtime-enrollments")
    revoked = fixture.client.request(
        "DELETE",
        f"{fixture.base}/local-runtime-bindings/lrb_route_test",
        json={},
    )

    assert created.status_code == 403
    assert created.json() == {"detail": "csrf verification failed"}
    assert revoked.status_code == 403
    assert revoked.json() == {"detail": "csrf verification failed"}
    assert fixture.store.create_calls == []
    assert fixture.store.revoke_calls == []


def test_revocation_is_idempotent_and_cross_scope_binding_is_hidden() -> None:
    fixture = _RouteFixture()
    fixture.authenticate()
    path = f"{fixture.base}/local-runtime-bindings/lrb_route_test"

    first = fixture.client.request("DELETE", path, json={}, headers=fixture.csrf_headers)
    second = fixture.client.request("DELETE", path, json={}, headers=fixture.csrf_headers)
    outside = fixture.client.request(
        "DELETE",
        f"/api/organizations/{ORGANIZATION_PUBLIC_ID}"
        f"/projects/{OTHER_PROJECT_PUBLIC_ID}/local-runtime-bindings/lrb_route_test",
        json={},
        headers=fixture.csrf_headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert outside.status_code == 404
    assert outside.json() == {"detail": "not found"}


def test_missing_public_target_is_typed_503_and_does_not_create_grant() -> None:
    fixture = _RouteFixture(public_target=None)
    fixture.authenticate()
    response = fixture.client.post(
        f"{fixture.base}/local-runtime-enrollments",
        headers=fixture.csrf_headers,
    )
    assert response.status_code == 503
    assert response.json() == {
        "code": "local_runtime.public_target_unavailable",
        "message": "The local runtime public gRPC target is not configured.",
        "retryable": True,
    }
    assert fixture.store.create_calls == []


def test_rest_only_enrollment_returns_v2_target_without_grpc_fields() -> None:
    fixture = _RouteFixture(public_target=None, runtime_base_url="https://pdo.example.test/runtime/")
    fixture.authenticate()
    response = fixture.client.post(
        f"{fixture.base}/local-runtime-enrollments",
        headers=fixture.csrf_headers,
    )
    assert response.status_code == 201
    assert response.json() == {
        "enrollment_id": "lre_route_test",
        "enrollment_secret": ENROLLMENT_SECRET,
        "expires_at": "2026-08-24T19:10:00Z",
        "runtime_base_url": "https://pdo.example.test/runtime",
        "runtime_protocol_version": 2,
    }
    assert "grpc_target" not in response.json()
    listed = fixture.client.get(f"{fixture.base}/local-runtime-bindings")
    assert listed.json()["enrollment_available"] is True


def test_mixed_enrollment_returns_both_complete_modes() -> None:
    fixture = _RouteFixture(
        public_target="grpc.pdo.test:443",
        runtime_base_url="https://pdo.example.test/runtime",
    )
    fixture.authenticate()
    response = fixture.client.post(
        f"{fixture.base}/local-runtime-enrollments",
        headers=fixture.csrf_headers,
    )
    assert response.status_code == 201
    assert response.json() == {
        "enrollment_id": "lre_route_test",
        "enrollment_secret": ENROLLMENT_SECRET,
        "expires_at": "2026-08-24T19:10:00Z",
        "grpc_target": "grpc.pdo.test:443",
        "protocol_version": 1,
        "runtime_base_url": "https://pdo.example.test/runtime",
        "runtime_protocol_version": 2,
    }


@pytest.mark.parametrize(
    "value",
    (
        "http://pdo.example.test/runtime",
        "https://user:pass@pdo.example.test/runtime",
        "https://pdo.example.test/runtime?x=1",
        "https://pdo.example.test/runtime#frag",
        "pdo.example.test/runtime",
        "https://",
    ),
)
def test_runtime_base_url_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError):
        LocalRuntimeSettings.from_config({"local_runtime": {"runtime_base_url": value}})


def test_runtime_base_url_loopback_http_requires_insecure_flag() -> None:
    with pytest.raises(ValueError):
        LocalRuntimeSettings.from_config({"local_runtime": {"runtime_base_url": "http://127.0.0.1:8840"}})
    settings = LocalRuntimeSettings.from_config(
        {
            "local_runtime": {
                "runtime_base_url": "http://127.0.0.1:8840/",
                "allow_insecure_loopback": True,
            }
        }
    )
    assert settings.runtime_base_url == "http://127.0.0.1:8840"


def test_empty_public_target_sentinel_is_typed_unavailable_not_invalid() -> None:
    settings = LocalRuntimeSettings.from_config(
        {
            "local_runtime": {
                "gateway_host": "0.0.0.0",
                "gateway_port": 7110,
                "public_target": "",
                "reflection": False,
                "allow_insecure_loopback": False,
            }
        }
    )
    assert settings.public_target is None

    fixture = _RouteFixture(public_target=settings.public_target)
    fixture.authenticate()
    response = fixture.client.post(
        f"{fixture.base}/local-runtime-enrollments",
        headers=fixture.csrf_headers,
    )
    assert response.status_code == 503
    assert response.json() == {
        "code": "local_runtime.public_target_unavailable",
        "message": "The local runtime public gRPC target is not configured.",
        "retryable": True,
    }
    assert fixture.store.create_calls == []


def test_enrollment_schema_repr_redacts_secret() -> None:
    response = LocalRuntimeEnrollmentResponse(
        enrollment_id="lre_route_test",
        enrollment_secret=ENROLLMENT_SECRET,
        expires_at=EXPIRES_AT,
        grpc_target="grpc.pdo.test:443",
        protocol_version=1,
    )
    assert ENROLLMENT_SECRET not in repr(response)
    assert "**********" in repr(response)


@pytest.mark.parametrize(
    "target",
    (
        "https://grpc.pdo.test:443",
        "grpc.pdo.test:443/path",
        "grpc.pdo.test:443?query=yes",
        "grpc.pdo.test:443#fragment",
        "user@grpc.pdo.test:443",
        "grpc.pdo.test",
        "grpc.pdo.test:0",
        "grpc.pdo.test:65536",
    ),
)
def test_public_target_rejects_urls_and_invalid_host_port(target: str) -> None:
    with pytest.raises(ValueError):
        LocalRuntimeSettings.from_config({"local_runtime": {"public_target": target}})


@pytest.mark.parametrize(
    "target",
    (
        " grpc.pdo.test:443",
        "grpc.pdo.test:443 ",
        "\tgrpc.pdo.test:443",
        "grpc.pdo.test:443\n",
    ),
)
def test_public_target_rejects_any_whitespace(target: str) -> None:
    with pytest.raises(ValueError):
        LocalRuntimeSettings.from_config({"local_runtime": {"public_target": target}})


def test_insecure_mode_requires_explicit_loopback_target() -> None:
    settings = LocalRuntimeSettings.from_config(
        {
            "local_runtime": {
                "public_target": "127.0.0.1:7110",
                "allow_insecure_loopback": True,
            }
        }
    )
    assert settings.public_target == "127.0.0.1:7110"
    assert settings.allow_insecure_loopback is True

    with pytest.raises(ValueError):
        LocalRuntimeSettings.from_config(
            {
                "local_runtime": {
                    "public_target": "grpc.pdo.test:443",
                    "allow_insecure_loopback": True,
                }
            }
        )


def test_reflection_requires_an_explicit_loopback_listener() -> None:
    with pytest.raises(ValueError, match="reflection.*loopback"):
        LocalRuntimeSettings(
            gateway_host="0.0.0.0",
            reflection=True,
        )
    with pytest.raises(ValueError, match="reflection.*loopback"):
        LocalRuntimeSettings(
            gateway_host="grpc.pdo.test",
            reflection=True,
        )

    settings = LocalRuntimeSettings(
        gateway_host="127.0.0.1",
        reflection=True,
    )
    assert settings.reflection is True
    assert settings.gateway_host == "127.0.0.1"


def test_local_runtime_environment_populates_distinct_listener_and_public_target(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PDO_LOCAL_RUNTIME_PUBLIC_TARGET", "grpc.pdo.test:443")
    monkeypatch.setenv("PDO_LOCAL_RUNTIME_GATEWAY_HOST", "127.0.0.1")
    monkeypatch.setenv("PDO_LOCAL_RUNTIME_GATEWAY_PORT", "7111")
    monkeypatch.setenv("PDO_LOCAL_RUNTIME_REFLECTION", "true")
    monkeypatch.setenv("PDO_LOCAL_RUNTIME_ALLOW_INSECURE_LOOPBACK", "false")
    config: dict[str, object] = {}

    _apply_env_overrides(config)
    settings = LocalRuntimeSettings.from_config(config)

    assert settings.public_target == "grpc.pdo.test:443"
    assert settings.gateway_host == "127.0.0.1"
    assert settings.gateway_port == 7111
    assert settings.reflection is True
    assert settings.allow_insecure_loopback is False


def test_route_inventory_has_only_the_three_foundation_surfaces() -> None:
    fixture = _RouteFixture()
    live = {
        (method, route.path)
        for route in fixture.app.routes
        for method in (route.methods or set())
        if "local-runtime" in route.path
    }
    assert live == {
        (
            "POST",
            "/api/organizations/{organization_public_id}/projects/{project_public_id}"
            "/local-runtime-enrollments",
        ),
        (
            "GET",
            "/api/organizations/{organization_public_id}/projects/{project_public_id}"
            "/local-runtime-bindings",
        ),
        (
            "DELETE",
            "/api/organizations/{organization_public_id}/projects/{project_public_id}"
            "/local-runtime-bindings/{binding_public_id}",
        ),
    }
    assert all("command" not in route.path for route in fixture.app.routes)
