"""Postgres store coverage for project-host Image location overrides."""

from __future__ import annotations

import pytest


@pytest.fixture()
def image_store_scope(postgres_db):
    from app.stores.base import Base
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.image_dock_db import SqlAlchemyImageDockStore

    Base.metadata.create_all(bind=postgres_db)
    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="image-owner@example.com", display_name="Image Owner")
    organization = identity.create_organization(
        name="Image Organization",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    first_project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="First Image Project",
        is_default=True,
    )
    second_project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Second Image Project",
        is_default=False,
    )
    return (
        SqlAlchemyImageDockStore(postgres_db),
        owner,
        organization,
        first_project,
        second_project,
    )


def test_upsert_replaces_one_exact_project_host_feature_row(image_store_scope) -> None:
    store, owner, organization, project, _other_project = image_store_scope
    first = store.upsert_location(
        organization_id=organization["id"],
        project_id=project["id"],
        host_key="host-a",
        feature="image",
        location_kind="external",
        project_relative_path=None,
        canonical_root="E:/screenshots/one",
        directory_fingerprint="a" * 64,
        selected_by_user_id=owner["id"],
    )
    second = store.upsert_location(
        organization_id=organization["id"],
        project_id=project["id"],
        host_key="host-a",
        feature="image",
        location_kind="project_relative",
        project_relative_path="design/review",
        canonical_root=None,
        directory_fingerprint="b" * 64,
        selected_by_user_id=owner["id"],
    )

    assert second["id"] == first["id"]
    assert second["location_kind"] == "project_relative"
    assert second["project_relative_path"] == "design/review"
    assert second["canonical_root"] is None


def test_location_scope_isolated_by_project_and_host(image_store_scope) -> None:
    store, owner, organization, project, other_project = image_store_scope
    store.upsert_location(
        organization_id=organization["id"],
        project_id=project["id"],
        host_key="host-a",
        feature="image",
        location_kind="external",
        project_relative_path=None,
        canonical_root="E:/screenshots",
        directory_fingerprint="c" * 64,
        selected_by_user_id=owner["id"],
    )

    assert store.get_location(organization["id"], project["id"], "host-a") is not None
    assert store.get_location(organization["id"], project["id"], "host-b") is None
    assert store.get_location(organization["id"], other_project["id"], "host-a") is None


def test_delete_resets_only_the_exact_location(image_store_scope) -> None:
    store, owner, organization, project, other_project = image_store_scope
    for current_project, root, digest in (
        (project, "E:/screenshots/one", "d" * 64),
        (other_project, "E:/screenshots/two", "e" * 64),
    ):
        store.upsert_location(
            organization_id=organization["id"],
            project_id=current_project["id"],
            host_key="host-a",
            feature="image",
            location_kind="external",
            project_relative_path=None,
            canonical_root=root,
            directory_fingerprint=digest,
            selected_by_user_id=owner["id"],
        )

    assert store.delete_location(organization["id"], project["id"], "host-a") is True
    assert store.delete_location(organization["id"], project["id"], "host-a") is False
    assert store.get_location(organization["id"], other_project["id"], "host-a") is not None


@pytest.mark.parametrize(
    ("kind", "relative", "external"),
    [
        ("project_relative", None, None),
        ("project_relative", "assets", "E:/outside"),
        ("external", "assets", None),
        ("external", None, None),
    ],
)
def test_store_rejects_invalid_location_shapes(
    image_store_scope,
    kind: str,
    relative: str | None,
    external: str | None,
) -> None:
    store, owner, organization, project, _other_project = image_store_scope
    with pytest.raises(ValueError):
        store.upsert_location(
            organization_id=organization["id"],
            project_id=project["id"],
            host_key="host-a",
            feature="image",
            location_kind=kind,
            project_relative_path=relative,
            canonical_root=external,
            directory_fingerprint="f" * 64,
            selected_by_user_id=owner["id"],
        )


def test_runtime_bearer_scope_resolves_only_its_internal_chat_tuple(postgres_db) -> None:
    from app.session_scope import SessionScopeError, build_bound_runtime_chat_scope
    from app.stores.base import Base
    from app.stores.identity_db import SqlAlchemyIdentityStore

    Base.metadata.create_all(bind=postgres_db)
    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(
        email="runtime-image-owner@example.com",
        display_name="Runtime Image Owner",
    )
    organization = identity.create_organization(
        name="Runtime Image Organization",
        created_by_user_id=owner["id"],
    )
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Runtime Image Project",
        is_default=True,
    )
    other_project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Other Runtime Image Project",
    )
    chat_session = identity.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=owner["id"],
        title="Runtime Image Session",
        mode="scratch",
    )

    scope = build_bound_runtime_chat_scope(
        identity,
        organization_id=organization["id"],
        project_id=project["id"],
        chat_session_id=chat_session["id"],
    )

    assert scope.organization_public_id == organization["public_id"]
    assert scope.project_public_id == project["project_public_id"]
    assert scope.session_hash == chat_session["session_hash"]
    with pytest.raises(SessionScopeError):
        build_bound_runtime_chat_scope(
            identity,
            organization_id=organization["id"],
            project_id=other_project["id"],
            chat_session_id=chat_session["id"],
        )
