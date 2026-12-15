from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.library_db import SqlAlchemyLibraryStore
from app.stores.repository_catalog_db import SqlAlchemyRepositoryCatalogStore
from scripts import retire_default_project as retirement


@pytest.fixture
def legacy_project(postgres_db):
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email="retirement-owner@example.invalid", display_name="Retirement fixture")
    organization = identity.create_organization(name="Retirement fixture", created_by_user_id=user["id"])
    identity.add_membership(organization_id=organization["id"], user_id=user["id"], role="owner")
    project = identity.create_project(
        organization_id=organization["id"], created_by_user_id=user["id"],
        name="Default project", is_default=True,
    )
    chat = identity.create_chat_session(
        organization_id=organization["id"], project_id=project["id"],
        created_by_user_id=user["id"], title="Default session", mode="scratch",
    )
    return identity, user, organization, project, chat


def _run(postgres_db, legacy_project, tmp_path, *, apply=False, report=None, organization_public_id=None):
    _, _, organization, project, _ = legacy_project
    reports = []
    code = retirement._run_retirement(
        postgres_db,
        organization_public_id=organization_public_id or organization["public_id"],
        project_public_id=project["project_public_id"],
        expected_database=postgres_db.url.database,
        apply=apply,
        audit_directory=tmp_path,
        report=report or (lambda item: reports.append(dict(item))),
    )
    return code, reports


def _project_remains(legacy_project):
    store, _, organization, project, _ = legacy_project
    return store.get_project(organization_id=organization["id"], project_id=project["id"]) is not None


def test_dry_run_keeps_project_and_writes_no_audit(postgres_db, legacy_project, tmp_path):
    code, [report] = _run(postgres_db, legacy_project, tmp_path)
    assert code == 0
    assert report["safe_to_delete"] is True
    assert report["chat_count"] == 1
    assert report["message_count"] == report["asset_count"] == report["binding_count"] == 0
    assert _project_remains(legacy_project)
    assert list(tmp_path.iterdir()) == []


def test_apply_locks_rows_and_writes_audit_after_delete(postgres_db, legacy_project, tmp_path, caplog):
    _, _, organization, project, chat = legacy_project
    reports = []

    def assert_lock_held(report):
        reports.append(dict(report))
        if report["result"] != "dry_run":
            return
        with pytest.raises(OperationalError):
            with postgres_db.begin() as other:
                other.execute(text("SET LOCAL lock_timeout = '100ms'"))
                other.execute(
                    text("UPDATE public.chat_sessions SET title = 'Concurrent edit' WHERE id = :id"),
                    {"id": chat["id"]},
                )

    with caplog.at_level(logging.INFO, logger=retirement.__name__):
        code, _ = _run(postgres_db, legacy_project, tmp_path, apply=True, report=assert_lock_held)

    assert code == 0
    assert [report["result"] for report in reports] == ["dry_run", "deleted"]
    assert not _project_remains(legacy_project)
    audit, = tmp_path.iterdir()
    receipt = json.loads(audit.read_text(encoding="utf-8"))
    assert receipt["result"] == "deleted"
    assert receipt["organization_public_id"] == organization["public_id"]
    assert receipt["project_public_id"] == project["project_public_id"]
    assert receipt["chat_count"] == 1 and receipt["message_count"] == 0
    assert receipt["deleted_at"]
    assert "project.default.retired" in caplog.text


def test_apply_keeps_project_if_audit_cannot_be_created(postgres_db, legacy_project, tmp_path):
    invalid_directory = tmp_path / "audit-file"
    invalid_directory.write_text("Cannot be used as a directory.", encoding="utf-8")
    with pytest.raises(FileExistsError):
        _run(postgres_db, legacy_project, invalid_directory, apply=True)
    assert _project_remains(legacy_project)


@pytest.mark.parametrize("kind", ["renamed_chat", "different_mode", "message", "room_setting", "asset", "binding", "non_default"])
def test_apply_refuses_existing_work(postgres_db, legacy_project, tmp_path, kind):
    identity, user, organization, project, chat = legacy_project
    if kind in {"renamed_chat", "different_mode", "non_default"}:
        table, id, assignment = {
            "renamed_chat": ("chat_sessions", chat["id"], "title = 'User-authored room'"),
            "different_mode": ("chat_sessions", chat["id"], "mode = 'repository'"),
            "non_default": ("projects", project["id"], "is_default = false"),
        }[kind]
        with postgres_db.begin() as conn:
            conn.execute(text(f"UPDATE public.{table} SET {assignment} WHERE id = :id"), {"id": id})
    elif kind == "message":
        identity.append_message(chat_session_id=chat["id"], role="user", content="A durable user message.")
    elif kind == "room_setting":
        with postgres_db.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO public.chat_room_settings
                        (chat_session_id, organization_id, title, channels, history_limit, custom_roles, created_at, updated_at)
                    VALUES (:chat_id, :org_id, 'Saved setting', '[]'::jsonb, 'all', '[]'::jsonb, 1, 1)
                """),
                {"chat_id": chat["id"], "org_id": organization["id"]},
            )
    elif kind == "asset":
        library = SqlAlchemyLibraryStore(postgres_db)
        reservation_id = uuid4()
        library.create_upload_reservation(
            reservation_id=reservation_id, organization_id=organization["id"],
            project_id=project["id"], created_by_user_id=user["id"], filename="owned.txt",
            mime_type="text/plain", expected_bytes=3, bucket="fixture",
            object_key=f"retirement/{reservation_id}", expires_at=datetime.now(UTC) + timedelta(minutes=2),
        )
        library.complete_upload(
            organization_id=organization["id"], reservation_id=reservation_id,
            byte_size=3, checksum_sha256=None,
        )
    elif kind == "binding":
        folder = tmp_path / "attached"
        folder.mkdir()
        catalog = SqlAlchemyRepositoryCatalogStore(postgres_db, host_key="retirement-fixture")
        repository = catalog.register_local_repository(organization["id"], user["id"], str(folder))
        with postgres_db.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO public.project_repository_bindings
                        (id, organization_id, project_id, repository_id, bound_by_user_id, created_at, updated_at)
                    SELECT :id, :org, :project, id, :actor, now(), now()
                    FROM public.platform_repositories WHERE public_id = :repository
                """),
                {"id": uuid4(), "org": UUID(organization["id"]), "project": UUID(project["id"]),
                 "actor": UUID(user["id"]), "repository": repository["id"]},
            )
    audit_dir = tmp_path / "audit"
    code, [report] = _run(postgres_db, legacy_project, audit_dir, apply=True)
    assert code == 1
    assert report["safe_to_delete"] is False
    assert _project_remains(legacy_project)
    assert not audit_dir.exists()
    if kind in {"message", "asset", "binding"}:
        assert report[f"{kind}_count"] == 1
    if kind == "room_setting":
        assert "public.chat_room_settings" in report["dependent_relations"]


def test_apply_requires_matching_organization_and_project(postgres_db, legacy_project, tmp_path):
    code, [report] = _run(postgres_db, legacy_project, tmp_path, apply=True, organization_public_id="wrong-org")
    assert code == 1
    assert report["result"] == "default_project_not_found"
    assert _project_remains(legacy_project)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("url", "test_url"),
    [
        ("postgresql://localhost/pdo_test_fixture", ""),
        ("postgresql://localhost/pdo_test", ""),
        ("postgresql://localhost/disposable", "postgres://localhost:5432/disposable"),
    ],
)
def test_cli_refuses_test_targets_before_connecting(monkeypatch, url, test_url):
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_TEST_DATABASE_URL", test_url)

    def unexpected_connect(*args, **kwargs):
        pytest.fail("A refused URL must never reach create_engine")

    monkeypatch.setattr(retirement, "create_engine", unexpected_connect)
    assert retirement.main(["--organization-public-id", "org", "--project-public-id", "project", "--apply"]) == 1
