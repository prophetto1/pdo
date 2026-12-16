"""Hosted definition acceptance through signed-in FastAPI, PostgreSQL and the R2 adapter."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError

from app.object_storage import R2ObjectStorage
from app.routes.agent_builds import router
from app.routes.projects import router as project_router
from app.routes.skills import router as skills_router
from app.stores import agent_builds_db
from app.stores.agent_builds_db import AgentBuildStore
from app.stores.agent_definitions_db import (
    AgentDefinition, AgentDefinitionRevision, SqlAlchemyAgentDefinitionStore,
)
from app.stores.identity_db import ProjectMembership
from app.stores.skills_db import SqlAlchemySkillStore
from tests.test_harness_catalog import CODEX, change, member, runtime_setup, setup_catalog, signed_in


class ConditionalBucket:
    """Emulate the S3 operations used by PDO. Never call an external service."""
    def __init__(self):
        self.objects = {}
        self.on_upload = None
        self.attempts = 0
        self.fail = False

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch, ContentType):
        assert Bucket == "fixture" and ContentType == "application/json"
        assert IfNoneMatch == "*"
        if self.fail:
            raise OSError("storage offline")
        existing = self.objects.setdefault(Key, Body)
        if Key.endswith("/agent.json"):
            self.attempts += 1
            if self.on_upload:
                self.on_upload()
        if existing is not Body:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": BytesIO(self.objects[Key])}


def setup_builds(engine):
    x = setup_catalog(engine)
    x.app.include_router(router)
    x.app.include_router(project_router)
    x.bucket = ConditionalBucket()
    x.app.state.object_storage = R2ObjectStorage(
        bucket="fixture", account_id="local", access_key_id="fixture", secret_access_key="fixture",
        key_prefix="pdo/test", client=x.bucket,
    )
    x.store = x.app.state.agent_build_store = AgentBuildStore(engine)
    x.app.state.library_store = SimpleNamespace(count_assets_by_project=lambda **_: {})
    x.path = x.first.removesuffix("/harness-catalog")
    x.root = x.path + "/agent-definitions"
    x.builds = x.root + "/builds"
    assert x.client.put(x.organization + CODEX, json=change()).is_success
    assert x.client.put(x.first + CODEX, json=change(offer_version=1)).is_success
    return x


@pytest.fixture
def x(postgres_db):
    return setup_builds(postgres_db)


def payload(**kwargs):
    return {
        "name": "research-lead", "label": "Research lead", "description": "Research",
        "role": "worker", "instructions": "Compare sources — 검토.", "harness_id": "codex",
        "provider": "openai", "selection_version": 1, "offer_version": 1, "operation_id": str(uuid4()),
        **kwargs,
    }


def create(x):
    res = x.client.post(x.builds, json=payload())
    assert res.status_code == 201, res.text
    receipt = res.json()
    path = x.root + "/" + receipt["agent_id"] + "/build"
    saved = x.client.get(path)
    assert saved.status_code == 200, saved.text
    assert receipt == {k: saved.json()[k] for k in ("agent_id", "revision_id")}
    return path, saved.json()


def test_changed_organization_setup_requires_new_project_confirmation(x):
    x.app.state.provider_catalog_service = SimpleNamespace(get_llm_model=lambda *_: SimpleNamespace(status="active"))
    org_setup = x.organization + CODEX + "/setup"
    project_setup = x.first + CODEX + "/setup"
    assert x.client.put(org_setup, json=runtime_setup(offer=1)).is_success
    assert x.client.put(project_setup, json=runtime_setup(offer=2, selection=1, reuse=True)).is_success
    assert x.client.put(org_setup, json=runtime_setup(offer=2, model="revised-model")).is_success
    choice = x.client.get(x.first).json()["items"][0]
    assert choice["enabled"] is False
    attempted = x.client.post(x.builds, json=payload(selection_version=2, offer_version=3))
    assert attempted.status_code == 409 and attempted.json()["detail"]["code"] == "agent_build.setup_changed"
    assert not any(key.endswith("/agent.json") for key in x.bucket.objects)
    chosen = x.client.put(project_setup, json=runtime_setup(offer=3, selection=2, reuse=True))
    assert chosen.status_code == 200 and chosen.json()["enabled"]
    assert x.client.post(x.builds, json=payload(selection_version=3, offer_version=3)).status_code == 201


def test_create_reopen_edit_same_identity_exact_bytes_and_safe_deletion(x, postgres_db):
    path, first = create(x)
    second_browser = signed_in(x.app, x.owner)
    response = second_browser.get(path)
    assert response.json() == first
    assert response.headers["Cache-Control"] == "private, no-store"
    assert first["memory"] == {"scope": "private"} and first["connection_id"] is None
    assert first["resources"] == dict(skills=[], connectors=[], knowledge=[], plugins=[], hooks=[])
    sent = payload(expected_revision=first["revision_id"], instructions="Check both reports.", name="lead")
    second = second_browser.put(path, json=sent)
    assert second.status_code == 200, second.text
    current = second_browser.get(path).json()
    assert current["agent_id"] == first["agent_id"] and current["revision_id"] != first["revision_id"]
    assert second_browser.put(path, json=sent).json() == second.json()
    assert x.client.get(path).json() == current
    assert len(x.client.get(x.builds).json()["items"]) == 1
    prefix = f"pdo/test/orgs/{x.org['id']}/projects/{x.project['public_id']}"
    assert json.loads(x.bucket.objects[prefix + "/project.json"])["project_public_id"] == x.project["public_id"]
    with postgres_db.connect() as db:
        rows = db.execute(select(AgentDefinition)).mappings().all()
        assert len(rows) == 1
        assert rows[0]["connection_id"] is None and rows[0]["cli_base"] is None
        assert rows[0]["personal_memory_backend"] == "postgres"
        assert str(rows[0]["current_revision_id"]) == current["revision_id"]
        revisions = db.execute(select(AgentDefinitionRevision).order_by(AgentDefinitionRevision.saved_at)).mappings().all()
        assert len(revisions) == 2 and revisions[1]["previous_revision_id"] == revisions[0]["revision_id"]
        for rev, doc in zip(revisions, [first, current], strict=True):
            assert rev["object_key"] == f"{prefix}/agents/{doc['agent_id']}/revisions/{doc['revision_id']}/agent.json"
            content = x.bucket.objects[rev["object_key"]]
            assert rev["content_sha256"] == sha256(content).hexdigest()
            assert rev["byte_count"] == len(content) and json.loads(content) == doc
        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE agent_definition_revisions SET byte_count=1"))
    guarded = x.client.delete(x.path)
    assert guarded.status_code == 409 and guarded.json()["detail"]["code"] == "project_not_empty"
    assert x.client.get(path).json() == current


def test_legacy_revision_reopens_and_next_edit_writes_flat_key(x, monkeypatch):
    revision_key = agent_builds_db._key

    def legacy_writer(storage, ctx, agent_id, revision_id, *, legacy=False):
        return revision_key(storage, ctx, agent_id, revision_id, legacy=True)

    with monkeypatch.context() as old_writer:
        old_writer.setattr(agent_builds_db, "_key", legacy_writer)
        path, original = create(x)

    prefix = f"pdo/test/orgs/{x.org['id']}/projects/{x.project['public_id']}"
    legacy_key = f"{prefix}/.pdo/agents/{original['agent_id']}/revisions/{original['revision_id']}/agent.json"
    legacy_bytes = x.bucket.objects[legacy_key]
    reopened = x.client.get(path)
    assert reopened.status_code == 200, reopened.text
    assert reopened.json() == original

    saved = x.client.put(path, json=payload(expected_revision=original["revision_id"], instructions="Recheck."))
    assert saved.status_code == 200, saved.text
    receipt = saved.json()
    assert receipt["agent_id"] == original["agent_id"]
    key = f"{prefix}/agents/{receipt['agent_id']}/revisions/{receipt['revision_id']}/agent.json"
    assert x.client.get(path).json() == json.loads(x.bucket.objects[key])
    assert x.bucket.objects[legacy_key] == legacy_bytes


def test_authorization_csrf_cross_project_and_private_inputs(x):
    assert TestClient(x.app).get(x.builds).status_code == 401
    viewer = member(x, "member", "viewer")
    assert viewer.get(x.builds).json() == {"items": [], "can_manage": False}
    assert viewer.post(x.builds, json=payload()).status_code == 403
    assert x.client.post(x.builds, json=payload(), headers={"X-CSRF-Token": ""}).status_code == 403
    for illegal in ({"connection_id": "sensitive"}, {"resources": {}}, {"name": "bad handle"},
                    {"operation_id": "sensitive"}, {"role": "owner"}, {"instructions": "a" * 32001}):
        res = x.client.post(x.builds, json=payload(**illegal))
        assert res.status_code == 422 and "sensitive" not in res.text
    for change_ in ({"harness_id": "omp"}, {"provider": "anthropic"}, {"selection_version": 2}):
        assert x.client.post(x.builds, json=payload(**change_)).status_code == 409
    assert not x.bucket.objects
    path, first = create(x)
    assert viewer.get(path).json() == first
    assert member(x, "admin").get(path).status_code == 404
    assert x.client.get(path.replace(x.project["public_id"], x.sibling["public_id"])).status_code == 404
    assert viewer.put(path, json=payload(expected_revision=first["revision_id"])).status_code == 403
    assert member(x, "member", "editor").put(path, json=payload(expected_revision=first["revision_id"])).is_success


def test_idempotency_collision_and_revision_race(x, postgres_db):
    body = payload()
    first = x.client.post(x.builds, json=body).json()
    assert x.client.post(x.builds, json=body).json() == first
    assert x.client.post(x.builds, json={**body, "name": "another"}).status_code == 409
    assert x.client.post(x.builds, json=payload()).status_code == 409
    assert x.bucket.attempts == 1
    path = x.root + "/" + first["agent_id"] + "/build"

    def update_build(i):
        return signed_in(x.app, x.owner).put(
            path, json=payload(expected_revision=first["revision_id"], instructions=str(i)),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update_build, [1, 2]))
    assert sorted(result.status_code for result in results) == [200, 409]
    current = x.client.get(path).json()
    conflict = next(r.json()["detail"] for r in results if r.status_code == 409)
    assert conflict["current_revision"] == current["revision_id"]
    assert x.client.post(x.builds, json=body).json() == first
    assert x.client.put(x.organization + CODEX, json=change(1, False)).is_success
    assert x.client.post(x.builds, json=body).json() == first
    assert x.client.get(path).json() == current
    with postgres_db.begin() as db:
        db.execute(update(ProjectMembership).where(
            ProjectMembership.project_id == UUID(x.project["id"]),
        ).values(role="viewer"))
    assert x.client.post(x.builds, json=body).status_code == 403


def test_edit_receipt_survives_withdrawal_and_distinct_harness_change(x):
    path, first = create(x)
    pair = "/hermes/harness-default"
    assert x.client.put(x.organization + pair, json=change()).is_success
    assert x.client.put(x.first + pair, json=change(offer_version=1)).is_success
    body = payload(expected_revision=first["revision_id"], harness_id="hermes", provider="harness-default")
    receipt = x.client.put(path, json=body).json()
    assert set(receipt) == {"agent_id", "revision_id"} and receipt["agent_id"] == first["agent_id"]
    assert x.client.get(path).json()["provider"] == "harness-default"
    assert x.client.put(x.organization + pair, json=change(1, False)).is_success
    assert x.client.put(path, json=body).json() == receipt
    assert x.client.put(path, json={**body, "operation_id": str(uuid4())}).status_code == 409


@pytest.mark.parametrize("revoked", ["org", "project", "membership"])
def test_authority_rechecked_after_upload(x, postgres_db, revoked):
    path, first = create(x)

    def revoke():
        if revoked == "membership":
            with postgres_db.begin() as db:
                db.execute(update(ProjectMembership).where(
                    ProjectMembership.project_id == UUID(x.project["id"]),
                ).values(role="viewer"))
        else:
            url = x.organization if revoked == "org" else x.first
            extra = {} if revoked == "org" else {"offer_version": 1}
            assert x.client.put(url + CODEX, json=change(1, False, **extra)).is_success

    x.bucket.on_upload = revoke
    res = x.client.put(path, json=payload(expected_revision=first["revision_id"], label="Lost edit"))
    assert res.status_code == (403 if revoked == "membership" else 409), res.text
    assert x.client.get(path).json() == first


def test_storage_error_and_lost_commit_replay(x, monkeypatch):
    path, first = create(x)
    body = payload(expected_revision=first["revision_id"], label="New label")
    x.bucket.fail = True
    assert x.client.put(path, json=body).status_code == 503
    x.bucket.fail = False

    def fail(*args):
        raise OperationalError("save", {}, RuntimeError("offline"))

    with monkeypatch.context() as patch:
        patch.setattr(x.store, "_publish", fail)
        assert x.client.put(path, json=body).status_code == 503
    assert x.client.get(path).json() == first
    keys = dict(x.bucket.objects)
    receipt = x.client.put(path, json=body).json()
    assert x.client.get(path).json()["label"] == "New label"
    assert x.bucket.objects == keys
    last = next(key for key in keys if first["revision_id"] not in key and key.endswith("/agent.json"))
    x.bucket.objects[last] = b"{}"
    assert x.client.get(path).status_code == 503
    assert x.client.put(path, json=body).json() == receipt
    assert x.bucket.objects[last] == b"{}"


def test_eight_specialists_only_selected_agents_receive_a_project_skill(x, postgres_db):
    x.app.include_router(skills_router)
    x.app.state.skill_store = SqlAlchemySkillStore(postgres_db)
    specialists = ["researcher", "extractor", "analyst", "editor", "designer", "reviewer", "writer", "lead"]
    agents = {}
    for name in specialists:
        response = x.client.post(x.builds, json=payload(
            name=name, label=name.title(), instructions=f"Work as the {name} on this project.",
        ))
        assert response.status_code == 201
        agents[name] = response.json()["agent_id"]
    assert len(set(agents.values())) == 8
    skill = x.client.post(x.path + "/skills", json={
        "name": "Check sources", "content": "Compare claims with the sources.", "version": "1.0.0",
    })
    assert skill.status_code == 201, skill.text
    detail = x.path + "/skills/" + skill.json()["id"]
    version = x.client.get(detail).json()["versions"][0]["id"]
    for name in ["researcher", "reviewer"]:
        assert x.client.post(detail + "/install", json={
            "agent_public_id": agents[name], "version_id": version,
        }).status_code == 201

    def assigned():
        return {item["agent_public_id"]: item["skill_version_id"]
                for item in x.client.get(detail).json()["installations"] if item["state"] == "installed"}

    installed = assigned()
    assert installed == {agents["researcher"]: version, agents["reviewer"]: version}
    roster = x.client.get(x.builds).json()["items"]
    assert len([row for row in roster if row["agent_id"] not in installed]) == 6
    reviewer = agents["reviewer"]
    url = x.root + "/" + reviewer + "/build"
    previous = x.client.get(url).json()
    assert x.client.put(url, json=payload(
        name="evaluator", label="Evaluator", expected_revision=previous["revision_id"],
    )).is_success
    assert x.client.delete(detail + "/install/" + agents["researcher"]).is_success
    assert assigned() == {reviewer: version}
    assert x.client.get(url).json()["name"] == "evaluator"


def test_same_handle_and_setup_can_have_different_project_identities(x):
    first_path, first = create(x)
    assert x.client.put(x.second + CODEX, json=change(offer_version=1)).is_success
    other = x.second.removesuffix("/harness-catalog") + "/agent-definitions"
    second = x.client.post(other + "/builds", json=payload(instructions="Check the novel for continuity."))
    assert second.status_code == 201
    agent_id = second.json()["agent_id"]
    assert agent_id != first["agent_id"]
    assert x.client.get(x.root + "/" + agent_id + "/build").status_code == 404
    other_doc = x.client.get(other + "/" + agent_id + "/build").json()
    assert first["name"] == other_doc["name"] and first["harness_id"] == other_doc["harness_id"]
    assert first["project_public_id"] != other_doc["project_public_id"]
    assert other_doc["instructions"] == "Check the novel for continuity."
    assert x.client.get(first_path).json() == first
    assert len([k for k in x.bucket.objects if k.endswith("/agent.json")]) == 2


def test_repository_reconciliation_cannot_mutate_cloud_identity(x, postgres_db):
    path, first = create(x)
    local = SqlAlchemyAgentDefinitionStore(postgres_db)
    scope = dict(organization_id=x.org["id"], project_id=x.project["id"])
    assert local.reconcile_repository_agents(**scope, bundles=[]) == []
    collision = SimpleNamespace(agent_id=first["agent_id"], name="other", manifest={})
    with pytest.raises(ValueError, match="conflicts"):
        local.reconcile_repository_agents(**scope, bundles=[collision])
    assert local.list_for_project(**scope) == []
    assert x.client.get(path).json() == first
