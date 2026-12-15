"""Existing identity native Codex rebinding through the owning mutation boundary."""
from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.pdo_repository import (
    PdoRepositoryError,
    agent_manifest_sha256,
    discover_agent_bundles,
    update_agent_bundle_lifecycle,
    update_agent_bundle_runtime_binding,
)
from tests.test_agent_definitions_routes import (
    _cookies,
    _csrf,
    _definitions_url,
    _install_provider_owners,
    world as authenticated_project_fixture,
)

# Pytest discovers this shared fixture in the module's namespace.
world = authenticated_project_fixture


def _scope(world):
    return {
        "organization_public_id": world["organization"]["public_id"],
        "project_public_id": world["project"]["project_public_id"],
        "agent_id": world["definition"]["public_id"],
    }


def _bundle(world):
    return next(
        item
        for item in discover_agent_bundles(
            world["repository"],
            organization_public_id=world["organization"]["public_id"],
            project_public_id=world["project"]["project_public_id"],
            repair_index=False,
        )
        if item.agent_id == world["definition"]["public_id"]
    )


def _files(world):
    root = world["repository"] / ".pdo"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _indexed(world):
    return world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=world["definition"]["public_id"],
    )


def _payload(world):
    return {
        "expected_manifest_sha256": agent_manifest_sha256(_bundle(world)),
        "provider": "openai",
        "connection_id": "openai-subscription",
        "model": "native-default",
        "variant_id": None,
        "harness_id": "codex-native",
    }


def _patch(world, payload, user=None):
    user = user or world["owner"]
    world["client"].cookies.clear()
    return world["client"].patch(
        _definitions_url(world, f"/{world['definition']['public_id']}/runtime-binding"),
        json=payload,
        cookies=_cookies(user),
        headers=_csrf(user),
    )


@pytest.fixture()
def native_world(world, monkeypatch):
    """Retain an existing published API agent with nonempty private data."""
    bundle = _bundle(world)
    bundle = update_agent_bundle_runtime_binding(
        world["repository"],
        **_scope(world),
        expected_manifest_sha256=agent_manifest_sha256(bundle),
        provider="openrouter",
        connection_id="pc_0123456789abcdef0123456789abcdef",
        connection_kind="api",
        model="z-ai/glm-5.3-flash",
        variant_id=None,
        harness_id="direct",
    )
    bundle = update_agent_bundle_lifecycle(
        world["repository"], **_scope(world), lifecycle_state="published"
    )
    bundle.instructions_path.write_text("Keep this existing identity and its instructions.\n", encoding="utf-8")
    with sqlite3.connect(bundle.memory_db_path) as connection:
        connection.execute(
            "INSERT INTO turns (role, content, created_at) VALUES (?, ?, ?)",
            ("user", "Existing private evidence must survive rebinding.", 123.0),
        )
    world["definitions"].reconcile_repository_agents(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        bundles=[bundle],
        created_by_user_id=world["owner"]["user"]["id"],
    )
    executable = world["repository"].parent / "test-codex.exe"
    executable.write_bytes(b"test fixture; never executed")
    monkeypatch.setattr(
        "app.agent_execution_options.shutil.which",
        lambda name: str(executable) if name == "codex" else None,
    )
    return world


def test_native_binding_keeps_identity_private_bytes_and_published_projection(native_world):
    w = native_world
    before = _bundle(w)
    manifest_before = dict(before.manifest)
    files_before = _files(w)
    indexed_before = _indexed(w)
    payload = _payload(w)

    response = _patch(w, payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["public_id"] == before.agent_id
    assert body["connection_kind"] == "subscription"
    assert body["harness_id"] == "codex-native"
    assert body["lifecycle_state"] == "published"
    assert body["effective_on_next_launch"] is True
    after = _bundle(w)
    mutable = {"provider", "connection_id", "connection_kind", "model", "variant_id", "harness_id", "harness", "updated_at"}
    assert {k: v for k, v in after.manifest.items() if k not in mutable} == {
        k: v for k, v in manifest_before.items() if k not in mutable
    }
    assert after.manifest["harness"] == {
        "cli_base": "codex", "launch_profile_id": "agent.codex", "transport": "console"
    }
    files_after = _files(w)
    changed = {name for name in files_before.keys() | files_after.keys() if files_before.get(name) != files_after.get(name)}
    assert changed == {f"agents/{before.agent_id}/agent.json"}
    indexed_after = _indexed(w)
    assert indexed_after["id"] == indexed_before["id"]
    assert indexed_after["personal_db_path"] == indexed_before["personal_db_path"]
    assert indexed_after["manifest_sha256"] == body["manifest_sha256"]
    assert indexed_after["connection_id"] == "openai-subscription"
    assert indexed_after["harness_id"] == "codex-native"
    assert indexed_after["lifecycle_state"] == "published"

    replay = _patch(w, payload)
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "pdo_agent_manifest_stale"
    assert _files(w) == files_after


@pytest.mark.parametrize(("change", "status", "reason"), [
    pytest.param({"provider": "anthropic"}, 422, "execution_options.native_binding_invalid", id="change0"),
    pytest.param({"model": "gpt-4o"}, 422, "execution_options.native_binding_invalid", id="change1"),
    pytest.param({"variant_id": "high"}, 422, "execution_options.native_variant_invalid", id="change2"),
    pytest.param({"connection_id": "openai-api"}, 422, ("connection_id", "string_pattern_mismatch"), id="change3"),
    pytest.param({"connection_id": "pc_0123456789abcdef0123456789abcdef"}, 422,
                 "execution_options.native_binding_invalid", id="change4"),
    pytest.param({"harness_id": "codex"}, 404, "provider.connection_not_found", id="change5"),
    pytest.param({"harness_id": "direct"}, 404, "provider.connection_not_found", id="change6"),
    pytest.param({"executable": "untrusted.exe"}, 422, ("executable", "extra_forbidden"), id="change7"),
])
def test_native_binding_rejects_unapproved_selection_without_changes(native_world, change, status, reason):
    _install_provider_owners(native_world)
    before = _files(native_world)
    indexed_before = _indexed(native_world)
    response = _patch(native_world, {**_payload(native_world), **change})

    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    if isinstance(reason, tuple):
        field, error_type = reason
        assert [(error["loc"], error["type"]) for error in detail] == [(["body", field], error_type)]
    else:
        assert detail["code"] == reason
    assert _files(native_world) == before
    assert indexed_before["harness_id"] == "direct"
    assert _indexed(native_world) == indexed_before


def test_native_binding_requires_installed_cli(native_world, monkeypatch):
    before = _files(native_world)
    monkeypatch.setattr("app.agent_execution_options.shutil.which", lambda _name: None)
    response = _patch(native_world, _payload(native_world))
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "harness.cli_not_found"
    assert _files(native_world) == before
    assert _indexed(native_world)["harness_id"] == "direct"


@pytest.mark.parametrize("missing", [False, True])
def test_native_binding_requires_current_manifest_hash(native_world, missing):
    payload = _payload(native_world)
    if missing:
        payload.pop("expected_manifest_sha256")
    else:
        payload["expected_manifest_sha256"] = "0" * 64
    before = _files(native_world)
    response = _patch(native_world, payload)
    assert response.status_code == (422 if missing else 409)
    assert _files(native_world) == before
    assert _indexed(native_world)["harness_id"] == "direct"


@pytest.mark.parametrize("member", [False, True])
def test_native_binding_requires_project_editor(native_world, member):
    w = native_world
    if member:
        w["identity"].add_membership(
            organization_id=w["organization"]["id"],
            user_id=w["stranger"]["user"]["id"],
            role="member",
        )
        w["identity"].ensure_project_membership(
            organization_id=w["organization"]["id"],
            project_id=w["project"]["id"],
            user_id=w["stranger"]["user"]["id"],
            role="viewer",
        )
    before = _files(w)
    response = _patch(w, _payload(w), user=w["stranger"])
    assert response.status_code == (403 if member else 404), response.text
    assert _files(w) == before


@pytest.mark.parametrize("error_type,status,code", [
    (ValueError, 409, "pdo_agent_index_conflict"),
    (SQLAlchemyError, 503, "pdo_agent_index_unavailable"),
])
def test_native_projection_failure_restores_exact_manifest(native_world, monkeypatch, error_type, status, code):
    w = native_world
    before = _files(w)
    indexed_before = _indexed(w)
    reconcile = w["definitions"].reconcile_repository_agents

    def reject_native_projection(**kwargs):
        if any(bundle.manifest["harness_id"] == "codex-native" for bundle in kwargs["bundles"]):
            raise error_type("bounded test projection failure")
        return reconcile(**kwargs)

    monkeypatch.setattr(w["definitions"], "reconcile_repository_agents", reject_native_projection)
    response = _patch(w, _payload(w))
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    assert _files(w) == before
    indexed_after = _indexed(w)
    for key in ["id", "public_id", "manifest_sha256", "personal_db_path", "harness_id", "connection_kind"]:
        assert indexed_after[key] == indexed_before[key]


@pytest.mark.parametrize("change", [
    {"provider": "anthropic"}, {"model": "gpt-4o"}, {"variant_id": "high"},
    {"connection_kind": "api"}, {"connection_id": "openai-api"},
])
def test_native_repository_binding_cannot_bypass_native_mapping(native_world, change):
    w = native_world
    payload = {**_payload(w), "connection_kind": "subscription", **change}
    before = _files(w)
    with pytest.raises(PdoRepositoryError) as error:
        update_agent_bundle_runtime_binding(w["repository"], **_scope(w), **payload)
    assert error.value.code == "pdo_agent_manifest_invalid"
    assert _files(w) == before
