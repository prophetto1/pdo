"""Exercise the hosted routes with PDO sessions and migrated PostgreSQL, without any AC runtime."""

from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, update
from sqlalchemy.exc import IntegrityError

from app.routes.harness_catalog import router
from app.provider_catalog import CatalogTargetNotFoundError
from app.stores.harness_catalog_db import HarnessCatalogStore, ProjectHarnessSelection
from app.stores.identity_db import OrganizationMembership, Project, SqlAlchemyIdentityStore


def signed_in(app, user):
    client = TestClient(app, base_url="https://app.example.test")
    token = app.state.identity_store.issue_session(user_id=user["id"])["token"]
    client.cookies.update({"pdo_session": token, "pdo_csrf": "test-csrf"})
    client.headers.update({"X-CSRF-Token": "test-csrf"})
    return client


def setup_catalog(engine):
    app = FastAPI()
    app.include_router(router)
    identity = app.state.identity_store = SqlAlchemyIdentityStore(engine)
    app.state.harness_catalog_store = HarnessCatalogStore(engine)
    owner = identity.create_user(email=f"{uuid4()}@example.test", display_name="Owner")
    org = identity.create_organization(name="Workshop", created_by_user_id=owner["id"])
    identity.add_membership(organization_id=org["id"], user_id=owner["id"], role="owner")
    project, sibling = [identity.create_project(
        organization_id=org["id"], name=name, created_by_user_id=owner["id"],
    ) for name in ("Release", "Research")]
    root = "/api/o/" + org["public_id"]
    return SimpleNamespace(
        app=app, owner=owner, identity=identity, client=signed_in(app, owner),
        org=org, project=project, sibling=sibling, organization=root + "/harness-catalog",
        first=f"{root}/projects/{project['public_id']}/harness-catalog",
        second=f"{root}/projects/{sibling['public_id']}/harness-catalog",
    )


@pytest.fixture
def setup(postgres_db):
    return setup_catalog(postgres_db)


def member(setup, role, project_role=None):
    who = setup.identity.create_user(email=f"{uuid4()}@example.test", display_name=role)
    setup.identity.add_membership(organization_id=setup.org["id"], user_id=who["id"], role=role)
    if project_role:
        setup.identity.ensure_project_membership(
            organization_id=setup.org["id"], user_id=who["id"],
            project_id=setup.project["id"], role=project_role,
        )
    return signed_in(setup.app, who)


def change(version=0, enabled=True, **extra):
    return dict(operation_id=str(uuid4()), expected_version=version, enabled=enabled, **extra)


CODEX = "/codex/openai"


def runtime_setup(offer=0, selection=None, model=None, *, reuse=False):
    body = dict(operation_id=str(uuid4()), expected_offer_version=offer,
                configuration=None if reuse else {"model_id": model})
    if selection is not None:
        body["expected_selection_version"] = selection
    return body


class SetupStorage:
    def __init__(self, app):
        self.objects = {}
        self.unavailable = False
        self.writes = 0
        app.state.object_storage = self
        app.state.provider_catalog_service = self

    def build_key(self, *parts):
        return "/".join(parts)

    def put_object_if_absent(self, key, content):
        if self.unavailable:
            raise OSError("fixture storage unavailable")
        self.writes += 1
        return self.objects.setdefault(key, content) is content

    def read_object_bounded(self, key, limit):
        found = self.objects.get(key)
        if found is not None and len(found) > limit:
            raise OverflowError
        return found

    def get_llm_model(self, provider, model):
        if provider == "openai" and model == "proof-model":
            return SimpleNamespace(status="active")
        raise CatalogTargetNotFoundError("fixture model unavailable")


def test_runtime_setup_organization_save_and_project_reuse(setup):
    storage = SetupStorage(setup.app)
    path = setup.organization + CODEX + "/setup"
    assert setup.client.get(setup.organization).is_success
    assert setup.client.get(setup.first).is_success
    assert not storage.objects
    body = runtime_setup(model="proof-model")
    response = setup.client.put(path, json=body)
    assert response.status_code == 200
    org_choice = response.json()
    reference = org_choice["setup"]["id"]
    key = f"orgs/{setup.org['id']}/runtimes/{reference}/setup.json"
    assert list(storage.objects) == [key]
    assert json.loads(storage.objects[key]) == {
        "schema_version": 1, "organization_id": setup.org["id"], "setup_id": reference,
        "harness_id": "codex", "provider_key": "openai", "model_id": "proof-model",
    }
    assert setup.client.put(path, json=body).json() == org_choice
    assert setup.client.get(setup.first).json()["items"][0]["enabled"] is False
    editor = member(setup, "member", "editor")
    selection_path = setup.first + CODEX + "/setup"
    body = runtime_setup(offer=1, selection=0, reuse=True)
    selected = editor.put(selection_path, json=body)
    assert selected.status_code == 200
    assert selected.json()["setup"] == org_choice["setup"]
    assert editor.put(selection_path, json=body).json() == selected.json()
    assert editor.put(selection_path, json={**body, "expected_selection_version": 1}).status_code == 409
    assert storage.writes == 1


def test_runtime_setup_project_first_denial_and_storage_retry(setup):
    storage = SetupStorage(setup.app)
    path = setup.first + CODEX + "/setup"
    editor = member(setup, "member", "editor")
    viewer = member(setup, "member", "viewer")
    body = runtime_setup(selection=0)
    assert editor.put(path, json=body).status_code == 403
    assert viewer.put(path, json=body).status_code == 403
    assert TestClient(setup.app).put(path, json=body).status_code == 401
    assert editor.put(setup.second + CODEX + "/setup", json=body).status_code == 404
    assert setup.client.put(path, json=body, headers={"X-CSRF-Token": ""}).status_code == 403
    assert setup.client.put(path, json={**body, "configuration": {"model_id": None, "api_key": "fixture"}}).status_code == 422
    assert setup.client.put(path, json=runtime_setup(selection=0, model="unknown-model")).status_code == 422
    assert not storage.objects
    storage.unavailable = True
    assert setup.client.put(path, json=body).status_code == 503
    assert not setup.client.get(setup.first).json()["items"]
    assert not storage.objects
    storage.unavailable = False
    selected = setup.client.put(path, json=body)
    assert selected.status_code == 200
    assert selected.json()["enabled"] and selected.json()["version"] == selected.json()["offer_version"] == 1
    assert setup.client.put(path, json=body).json() == selected.json()
    assert storage.writes == 1
    assert not setup.client.get(setup.second).json()["items"][0]["enabled"]


def test_runtime_setup_editor_can_reuse_legacy_offer(setup):
    storage = SetupStorage(setup.app)
    assert setup.client.put(setup.organization + CODEX, json=change()).is_success
    editor = member(setup, "member", "editor")
    selected = editor.put(setup.first + CODEX + "/setup", json=runtime_setup(offer=1, selection=0, reuse=True))
    assert selected.status_code == 200
    assert selected.json()["enabled"] and selected.json()["setup"] is None
    assert storage.writes == 0


def test_no_device_no_project_or_implicit_opt_in(setup):
    reply = setup.client.get(setup.organization)
    assert reply.status_code == 200
    assert reply.headers["Cache-Control"] == "private, no-store"
    assert reply.json()["can_manage"]
    rows = reply.json()["items"]
    assert {r["harness_id"] for r in rows} == {
        "codex", "claude-code", "gemini", "hermes", "opencode", "copilot", "cursor", "grok-build", "qwen",
    }
    assert all(not r["enabled"] and r["version"] == 0 for r in rows)
    assert setup.client.get(setup.first).json()["items"] == []
    assert setup.client.put(setup.first + CODEX, json=change(offer_version=1)).status_code == 409
    assert setup.client.put(setup.organization + CODEX, json=change()).status_code == 200
    assert not setup.client.get(setup.first).json()["items"][0]["enabled"]
    body = change(offer_version=1)
    url = setup.first + CODEX
    assert setup.client.put(url, json=body).json()["enabled"]
    assert setup.client.put(url, json=body).json()["version"] == 1
    assert setup.client.get(setup.first).json()["items"][0]["enabled"]
    assert not setup.client.get(setup.second).json()["items"][0]["enabled"]


def test_provider_choices_are_independent(setup):
    for provider in ("openai", "anthropic"):
        assert setup.client.put(setup.organization + "/opencode/" + provider, json=change()).is_success
    assert setup.client.put(setup.first + "/opencode/anthropic", json=change(offer_version=1)).is_success
    assert {r["provider_key"]: r["enabled"] for r in setup.client.get(setup.first).json()["items"]} == {
        "openai": False, "anthropic": True,
    }


def test_current_roles_cookie_csrf_and_visibility(setup):
    viewer = member(setup, "member", "viewer")
    admin = member(setup, "admin")
    editor = member(setup, "member", "editor")
    assert TestClient(setup.app).get(setup.organization).status_code == 401
    assert not viewer.get(setup.organization).json()["can_manage"]
    assert not viewer.get(setup.first).json()["can_manage"]
    assert viewer.get(setup.second).status_code == 404
    assert admin.get(setup.first).status_code == 404
    assert editor.put(setup.organization + CODEX, json=change()).status_code == 403
    assert admin.put(setup.organization + CODEX, json=change(), headers={"X-CSRF-Token": ""}).status_code == 403
    assert admin.put(setup.organization + CODEX, json=change()).is_success
    assert viewer.put(setup.first + CODEX, json=change(offer_version=1)).status_code == 403
    assert editor.put(setup.first + CODEX, json=change(offer_version=1)).is_success


def test_replay_rechecks_actor_intent_and_membership(setup, postgres_db):
    body = change()
    url = setup.organization + CODEX
    assert setup.client.put(url, json=body).json()["version"] == 1
    assert setup.client.put(url, json=body).json()["version"] == 1
    assert setup.client.put(url, json={**body, "enabled": False}).status_code == 409
    assert member(setup, "admin").put(url, json=body).status_code == 409
    with postgres_db.begin() as db:
        db.execute(update(OrganizationMembership).where(
            OrganizationMembership.user_id == UUID(setup.owner["id"]),
        ).values(role="member"))
    assert setup.client.put(url, json=body).status_code == 403


def test_withdrawal_hides_selection_and_rejects_stale_requests(setup):
    target, local = setup.organization + CODEX, setup.first + CODEX
    initial, choose = change(), change(offer_version=1)
    assert setup.client.put(target, json=initial).is_success
    assert setup.client.put(local, json=choose).is_success
    assert setup.client.put(target, json=change(1, False)).is_success
    assert setup.client.get(setup.first).json()["items"] == []
    assert setup.client.put(target, json=initial).status_code == 409
    assert setup.client.put(local, json=choose).status_code == 409
    assert setup.client.put(target, json=change(2)).is_success
    item = setup.client.get(setup.first).json()["items"][0]
    assert item["enabled"] and item["offer_version"] == 3
    assert setup.client.put(local, json=change(1, False, offer_version=1)).status_code == 409
    assert setup.client.put(local, json=change(1, False, offer_version=3)).is_success


def test_concurrent_first_writers(setup):
    clients = [setup.client, member(setup, "admin")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda c: c.put(setup.organization + CODEX, json=change()), clients))
    assert sorted(r.status_code for r in responses) == [200, 409]


def test_archived_project_and_missing_csrf_block_writes(setup, postgres_db):
    assert setup.client.put(setup.organization + CODEX, json=change()).is_success
    payload = change(offer_version=1)
    denied = setup.client.put(setup.first + CODEX, json=payload, headers={"X-CSRF-Token": ""})
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "harness_catalog.forbidden"
    assert not setup.client.get(setup.first).json()["items"][0]["enabled"]
    with postgres_db.begin() as db:
        db.execute(update(Project).where(Project.id == UUID(setup.project["id"])).values(status="archived"))
    assert setup.client.get(setup.first).status_code == 404
    assert setup.client.put(setup.first + CODEX, json=payload).status_code == 404


def test_contract_excludes_credentials_and_host_commands():
    app = FastAPI()
    app.include_router(router)
    schemas = app.openapi()["components"]["schemas"]
    assert set(schemas["CatalogChange"]["properties"]) == {"enabled", "expected_version", "operation_id"}
    assert set(schemas["ProjectCatalogChange"]["properties"]) == {
        "enabled", "expected_version", "operation_id", "offer_version",
    }
    assert set(schemas["CatalogItem"]["properties"]) == {
        "harness_id", "title", "description", "icon", "provider_key", "provider_label",
        "enabled", "version", "offer_version", "setup",
    }
    fields = {"operation_id", "expected_offer_version", "configuration"}
    assert set(schemas["RuntimeSetupSave"]["properties"]) == fields
    assert set(schemas["ProjectRuntimeSetupSave"]["properties"]) == fields | {"expected_selection_version"}
    assert set(schemas["RuntimeSetupDraft"]["properties"]) == {"model_id"}
    assert set(schemas["RuntimeSetup"]["properties"]) == {"id", "model_id"}


def test_unknown_profiles_bad_payloads_and_other_tenant_rejected(setup, postgres_db):
    other = setup_catalog(postgres_db)
    assert setup.client.get(other.organization).status_code == 404
    assert setup.client.get(setup.first.replace(
        setup.project["public_id"], other.project["public_id"],
    )).status_code == 404
    for key in ("/omp/openai", "/codex/anthropic", "/arbitrary/command"):
        assert setup.client.put(setup.organization + key, json=change()).status_code == 404
    invalid = setup.client.put(setup.organization + CODEX, json=change(device="local"))
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["code"] == "harness_catalog.invalid_change"
    assert invalid.headers["Cache-Control"] == "private, no-store"
    assert setup.client.put(setup.first + CODEX, json=change()).status_code == 422
    assert setup.client.put(setup.organization + CODEX, json=change()).is_success
    for org, project, constraint in (
        (setup.org, other.project, "fk_selection_project"),
        (other.org, other.project, "fk_selection_offer"),
    ):
        with pytest.raises(IntegrityError) as failure, postgres_db.begin() as db:
            db.execute(insert(ProjectHarnessSelection).values(
                organization_id=UUID(org["id"]), project_id=UUID(project["id"]),
                harness_id="codex", provider_key="openai", enabled=True, version=1,
                operation_id=uuid4(), offer_version=1,
            ))
        assert failure.value.orig.diag.constraint_name == constraint
