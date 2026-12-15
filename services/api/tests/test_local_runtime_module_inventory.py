from datetime import datetime

import pytest

from app.local_runtime_gateway.frames import STALE_AFTER_SECONDS
from tests.test_local_runtime_routes import _RouteFixture


@pytest.mark.parametrize("role,can_manage", [("viewer", False), ("editor", True), ("owner", True)])
@pytest.mark.parametrize("target", [None, "grpc.pdo.test:443"])
def test_inventory_reports_project_authority_and_gateway_availability(role, can_manage, target):
    fixture = _RouteFixture(role=role, public_target=target)
    fixture.authenticate()
    response = fixture.client.get(f"{fixture.base}/local-runtime-bindings")
    assert response.status_code == 200
    inventory = response.json()
    assert inventory["can_manage"] is can_manage
    assert inventory["enrollment_available"] is bool(target)
    assert inventory["allow_insecure_loopback"] is False
    assert inventory["stale_after_seconds"] == STALE_AFTER_SECONDS
    assert datetime.fromisoformat(inventory["observed_at"]).utcoffset().total_seconds() == 0
    assert "no-store" in response.headers["cache-control"]
    assert fixture.store.create_calls == []


def test_registration_hints_use_the_validated_loopback_setting():
    fixture = _RouteFixture(public_target="127.0.0.1:7110")
    fixture.app.state.pdo_config["local_runtime"]["allow_insecure_loopback"] = True
    fixture.authenticate()
    assert fixture.client.get(f"{fixture.base}/local-runtime-bindings").json()["allow_insecure_loopback"]


def test_invalid_gateway_settings_preserve_existing_computer_access_controls():
    fixture = _RouteFixture(public_target="https://invalid-target.test")
    fixture.authenticate()
    path = f"{fixture.base}/local-runtime-bindings"
    listed = fixture.client.get(path)
    assert listed.status_code == 200
    inventory = listed.json()
    assert inventory["enrollment_available"] is False
    assert inventory["allow_insecure_loopback"] is False
    binding_id = inventory["items"][0]["binding_id"]
    denied = fixture.client.post(f"{fixture.base}/local-runtime-enrollments", headers=fixture.csrf_headers)
    assert denied.status_code == 503
    assert denied.json()["detail"]["code"] == "local_runtime.configuration_invalid"
    revoked = fixture.client.request("DELETE", f"{path}/{binding_id}", json={}, headers=fixture.csrf_headers)
    assert revoked.json()["status"] == "revoked"
