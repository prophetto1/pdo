from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.local_directory_identity import directory_object_identity
from app.pdo_repository import ensure_pdo_repository
from app.project_lifecycle import (
    ProjectFolderLifecyclePlanner,
    ProjectFolderLifecycleService,
    ProjectLifecycleError,
)
from app.stores.repository_catalog_db import ProjectRepositoryConflictError


ORG_ID = "11111111-1111-1111-1111-111111111111"
ORG_PUBLIC = "org_public"
USER_ID = "22222222-2222-2222-2222-222222222222"
PROJECT_ID = "33333333-3333-3333-3333-333333333333"
PROJECT_PUBLIC = "project_public"


class _IdentityStore:
    def __init__(self, project=None, membership=None):
        self.project = project
        self.membership = membership
        self.mutations: list[str] = []

    def get_project(self, *, organization_id, project_id):
        assert organization_id == ORG_ID
        if self.project is None or str(self.project["id"]) != str(project_id):
            return None
        return dict(self.project)

    def get_project_by_public_id(self, *, organization_id, project_public_id):
        assert organization_id == ORG_ID
        if (
            self.project is None
            or self.project["project_public_id"] != project_public_id
        ):
            return None
        return dict(self.project)

    def get_project_membership(self, *, organization_id, project_id, user_id):
        assert organization_id == ORG_ID
        assert str(project_id) == PROJECT_ID
        assert user_id == USER_ID
        return dict(self.membership) if self.membership is not None else None


class _RepositoryStore:
    def __init__(self, *, path: Path, repository_id=None, bound_project_id=None, binding=None):
        self.path = path.resolve()
        self.repository_id = repository_id
        self.bound_project_id = bound_project_id
        self.binding = binding
        self.mutations: list[str] = []

    def inspect_local_repository_lifecycle(self, organization_id, repository_path):
        assert organization_id == ORG_ID
        assert Path(repository_path).resolve() == self.path
        return {
            "path": str(self.path),
            "root_fingerprint": f"fingerprint:{self.path}",
            "root_object_identity": directory_object_identity(self.path),
            "repository_id": self.repository_id,
            "repository_internal_id": None,
            "repository_status": "ready" if self.repository_id else None,
            "bound_project_id": self.bound_project_id,
        }

    def list_project_repository_states(self, organization_id):
        assert organization_id == ORG_ID
        return {PROJECT_ID: dict(self.binding)} if self.binding is not None else {}


def _project():
    return {
        "id": PROJECT_ID,
        "project_public_id": PROJECT_PUBLIC,
        "name": "Lifecycle project",
        "status": "active",
    }


def _plan(identity, repositories, path, expected_project_public_id=None):
    planner = ProjectFolderLifecyclePlanner(
        identity_store=identity,
        repository_store=repositories,
    )
    plan = planner.plan(
        organization_id=ORG_ID,
        organization_public_id=ORG_PUBLIC,
        user_id=USER_ID,
        local_path=str(path),
        expected_project_public_id=expected_project_public_id,
    )
    assert identity.mutations == []
    assert repositories.mutations == []
    assert len(plan["plan_token"]) == 64
    return plan


def test_planner_classifies_fresh_folder_without_mutation(tmp_path):
    plan = _plan(
        _IdentityStore(),
        _RepositoryStore(path=tmp_path),
        tmp_path,
    )
    assert plan["allowed"] is True
    assert plan["operation"] == "create"
    assert plan["project"] is None


def test_planner_classifies_exact_ready_binding_as_open(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    plan = _plan(
        _IdentityStore(_project(), {"status": "active", "role": "owner"}),
        _RepositoryStore(
            path=tmp_path,
            repository_id="prep_current",
            bound_project_id=PROJECT_ID,
            binding={
                "repository_id": "prep_current",
                "bound_path": str(tmp_path.resolve()),
                "local_path": str(tmp_path.resolve()),
                "available": True,
            },
        ),
        tmp_path,
    )
    assert plan["operation"] == "open"
    assert plan["restore_access"] is False


def test_planner_classifies_matching_moved_folder_as_reconnect(tmp_path):
    selected = tmp_path / "selected"
    selected.mkdir()
    ensure_pdo_repository(
        selected,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    old_path = tmp_path / "missing-old-path"
    plan = _plan(
        _IdentityStore(_project(), {"status": "active", "role": "owner"}),
        _RepositoryStore(
            path=selected,
            repository_id="prep_candidate",
            binding={
                "repository_id": "prep_original",
                "bound_path": str(old_path),
                "local_path": None,
                "available": False,
            },
        ),
        selected,
    )
    assert plan["operation"] == "reconnect"
    assert plan["previous_path"] == str(old_path)
    assert plan["project"]["project_id"] == PROJECT_PUBLIC


def test_planner_classifies_exact_uninitialized_binding_as_initialize(tmp_path):
    project = _project()
    plan = _plan(
        _IdentityStore(project, {"status": "active", "role": "owner"}),
        _RepositoryStore(
            path=tmp_path,
            repository_id="prep_existing",
            bound_project_id=PROJECT_ID,
            binding={
                "repository_id": "prep_existing",
                "bound_path": str(tmp_path.resolve()),
                "local_path": str(tmp_path.resolve()),
                "available": True,
            },
        ),
        tmp_path,
        expected_project_public_id=PROJECT_PUBLIC,
    )

    assert plan["operation"] == "initialize"
    assert plan["allowed"] is True
    assert plan["project"]["project_id"] == PROJECT_PUBLIC


def test_planner_blocks_duplicate_copy_while_current_binding_is_available(tmp_path):
    selected = tmp_path / "copy"
    current = tmp_path / "current"
    selected.mkdir()
    current.mkdir()
    ensure_pdo_repository(
        selected,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    plan = _plan(
        _IdentityStore(_project(), {"status": "active", "role": "owner"}),
        _RepositoryStore(
            path=selected,
            repository_id="prep_copy",
            binding={
                "repository_id": "prep_current",
                "bound_path": str(current),
                "local_path": str(current),
                "available": True,
            },
        ),
        selected,
    )
    assert plan["allowed"] is False
    assert plan["operation"] == "blocked"
    assert plan["reason_code"] == "project_repository_copy_conflict"


def test_planner_prioritizes_catalog_ownership_for_expected_project(tmp_path):
    expected_project = {
        "id": "44444444-4444-4444-4444-444444444444",
        "project_public_id": "expected_project",
        "name": "Expected project",
        "status": "active",
    }
    bound_project = _project()
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=bound_project["project_public_id"],
    )

    class _TwoProjectIdentityStore:
        mutations: list[str] = []

        def get_project(self, *, organization_id, project_id):
            assert organization_id == ORG_ID
            return dict(bound_project) if str(project_id) == bound_project["id"] else None

        def get_project_by_public_id(self, *, organization_id, project_public_id):
            assert organization_id == ORG_ID
            projects = {
                expected_project["project_public_id"]: expected_project,
                bound_project["project_public_id"]: bound_project,
            }
            project = projects.get(project_public_id)
            return dict(project) if project is not None else None

        def get_project_membership(self, *, organization_id, project_id, user_id):
            assert organization_id == ORG_ID
            assert project_id == expected_project["id"]
            assert user_id == USER_ID
            return {"status": "active", "role": "owner"}

    plan = _plan(
        _TwoProjectIdentityStore(),
        _RepositoryStore(
            path=tmp_path,
            repository_id="prep_bound",
            bound_project_id=bound_project["id"],
        ),
        tmp_path,
        expected_project_public_id=expected_project["project_public_id"],
    )
    assert plan["allowed"] is False
    assert plan["operation"] == "blocked"
    assert plan["reason_code"] == "repository_owned_by_another_project"


def test_planner_discloses_access_restoration_without_mutating_membership(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    identity = _IdentityStore(_project(), {"status": "disabled", "role": "viewer"})
    plan = _plan(
        identity,
        _RepositoryStore(
            path=tmp_path,
            repository_id="prep_current",
            bound_project_id=PROJECT_ID,
            binding={
                "repository_id": "prep_current",
                "bound_path": str(tmp_path.resolve()),
                "local_path": str(tmp_path.resolve()),
                "available": True,
            },
        ),
        tmp_path,
    )
    assert plan["operation"] == "open"
    assert plan["restore_access"] is True
    assert identity.membership["status"] == "disabled"


def test_planner_classifies_empty_orphan_scaffold_as_adopt(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id="deleted_project",
    )
    plan = _plan(
        _IdentityStore(),
        _RepositoryStore(path=tmp_path),
        tmp_path,
    )
    assert plan["allowed"] is True
    assert plan["operation"] == "adopt"


def test_planner_blocks_orphan_with_durable_project_state(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id="deleted_project",
    )
    sessions = tmp_path / ".pdo" / "sessions"
    (sessions / "durable.json").write_text("{}", encoding="utf-8")
    plan = _plan(
        _IdentityStore(),
        _RepositoryStore(path=tmp_path),
        tmp_path,
    )
    assert plan["allowed"] is False
    assert plan["reason_code"] == "pdo_retarget_requires_migration"


def test_planner_classifies_missing_derived_fleet_as_repair(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    (tmp_path / ".pdo" / "fleet.json").unlink()
    plan = _plan(
        _IdentityStore(_project(), {"status": "active", "role": "owner"}),
        _RepositoryStore(
            path=tmp_path,
            repository_id="prep_current",
            bound_project_id=PROJECT_ID,
            binding={
                "repository_id": "prep_current",
                "bound_path": str(tmp_path.resolve()),
                "local_path": str(tmp_path.resolve()),
                "available": True,
            },
        ),
        tmp_path,
    )
    assert plan["allowed"] is True
    assert plan["operation"] == "repair"


def test_planner_opens_exact_zero_agent_binding_without_empty_agents_scaffold(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    agents_root = tmp_path / ".pdo" / "agents"
    agents_root.rmdir()
    plan = _plan(
        _IdentityStore(_project(), {"status": "active", "role": "owner"}),
        _RepositoryStore(
            path=tmp_path,
            repository_id="prep_current",
            bound_project_id=PROJECT_ID,
            binding={
                "repository_id": "prep_current",
                "bound_path": str(tmp_path.resolve()),
                "local_path": str(tmp_path.resolve()),
                "available": True,
            },
        ),
        tmp_path,
    )

    assert plan["allowed"] is True
    assert plan["operation"] == "open"
    assert plan["pdo"]["status"] == "ready"
    assert not agents_root.exists()


def test_planner_blocks_foreign_organization_identity(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id="another_org",
        project_public_id="another_project",
    )
    plan = _plan(
        _IdentityStore(),
        _RepositoryStore(path=tmp_path),
        tmp_path,
    )
    assert plan["allowed"] is False
    assert plan["reason_code"] == "pdo_organization_mismatch"


def test_planner_blocks_nonempty_pdo_without_root_manifest(tmp_path):
    pdo_root = tmp_path / ".pdo"
    pdo_root.mkdir()
    (pdo_root / "unknown.json").write_text(json.dumps({"state": True}), encoding="utf-8")
    plan = _plan(
        _IdentityStore(),
        _RepositoryStore(path=tmp_path),
        tmp_path,
    )
    assert plan["allowed"] is False
    assert plan["reason_code"] == "pdo_manifest_missing"


def test_service_rejects_changed_operation_before_any_mutation(tmp_path):
    identity = _IdentityStore()
    repositories = _RepositoryStore(path=tmp_path)
    service = ProjectFolderLifecycleService(
        identity_store=identity,
        repository_store=repositories,
        reconcile_agents=lambda **_kwargs: None,
    )
    original = service.plan(
        organization_id=ORG_ID,
        organization_public_id=ORG_PUBLIC,
        user_id=USER_ID,
        local_path=str(tmp_path),
    )
    assert original["operation"] == "create"

    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id="deleted_project",
    )
    with pytest.raises(ProjectLifecycleError) as raised:
        service.execute(
            organization_id=ORG_ID,
            organization_public_id=ORG_PUBLIC,
            user_id=USER_ID,
            local_path=str(tmp_path),
            name="Must not be created",
            description="",
            goals="",
            expected_operation="create",
            plan_token=original["plan_token"],
        )

    assert raised.value.code == "project_folder_plan_changed"
    assert identity.mutations == []
    assert repositories.mutations == []


def test_service_converts_post_plan_repository_conflict_to_typed_error(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )

    class _ConflictingRepositoryStore(_RepositoryStore):
        def register_local_repository(
            self,
            organization_id,
            user_id,
            local_path,
            *,
            expected_root_object_identity=None,
        ):
            assert organization_id == ORG_ID
            assert user_id == USER_ID
            assert Path(local_path).resolve() == self.path
            assert expected_root_object_identity == directory_object_identity(self.path)
            return {"id": "prep_current", "path": str(self.path)}

        def create_repository_conversation(self, **_kwargs):
            raise ProjectRepositoryConflictError(
                "selected folder was concurrently rebound"
            )

    repositories = _ConflictingRepositoryStore(
        path=tmp_path,
        repository_id="prep_current",
        bound_project_id=PROJECT_ID,
        binding={
            "repository_id": "prep_current",
            "bound_path": str(tmp_path.resolve()),
            "local_path": str(tmp_path.resolve()),
            "available": True,
        },
    )
    service = ProjectFolderLifecycleService(
        identity_store=_IdentityStore(
            _project(),
            {"status": "active", "role": "owner"},
        ),
        repository_store=repositories,
        reconcile_agents=lambda **_kwargs: None,
    )
    plan = service.plan(
        organization_id=ORG_ID,
        organization_public_id=ORG_PUBLIC,
        user_id=USER_ID,
        local_path=str(tmp_path),
        expected_project_public_id=PROJECT_PUBLIC,
    )

    with pytest.raises(ProjectLifecycleError) as raised:
        service.execute(
            organization_id=ORG_ID,
            organization_public_id=ORG_PUBLIC,
            user_id=USER_ID,
            local_path=str(tmp_path),
            name="Lifecycle project",
            description="",
            goals="",
            expected_operation="open",
            expected_project_public_id=PROJECT_PUBLIC,
            plan_token=plan["plan_token"],
        )

    assert raised.value.code == "project_repository_conflict"
    assert "Review the folder again" in raised.value.detail


def test_service_rejects_same_operation_with_stale_membership_plan(tmp_path):
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG_PUBLIC,
        project_public_id=PROJECT_PUBLIC,
    )
    identity = _IdentityStore(_project(), {"status": "active", "role": "owner"})
    repositories = _RepositoryStore(
        path=tmp_path,
        repository_id="prep_current",
        bound_project_id=PROJECT_ID,
        binding={
            "repository_id": "prep_current",
            "bound_path": str(tmp_path.resolve()),
            "local_path": str(tmp_path.resolve()),
            "available": True,
        },
    )
    service = ProjectFolderLifecycleService(
        identity_store=identity,
        repository_store=repositories,
        reconcile_agents=lambda **_kwargs: None,
    )
    original = service.plan(
        organization_id=ORG_ID,
        organization_public_id=ORG_PUBLIC,
        user_id=USER_ID,
        local_path=str(tmp_path),
    )
    assert original["operation"] == "open"
    assert original["restore_access"] is False

    identity.membership = {"status": "disabled", "role": "viewer"}
    with pytest.raises(ProjectLifecycleError) as raised:
        service.execute(
            organization_id=ORG_ID,
            organization_public_id=ORG_PUBLIC,
            user_id=USER_ID,
            local_path=str(tmp_path),
            name="Lifecycle project",
            description="",
            goals="",
            expected_operation="open",
            plan_token=original["plan_token"],
        )

    assert raised.value.code == "project_folder_plan_changed"
    assert identity.membership["status"] == "disabled"
    assert identity.mutations == []
    assert repositories.mutations == []
