from __future__ import annotations

import os
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from tests import postgres_support
from tests.postgres_support import (
    ALEMBIC_VERSION_TABLE,
    TEST_DATABASE_URL_ENV,
    bootstrap_chat_session,
    ensure_migrated,
    get_shared_test_engine,
    require_test_database_url,
    reset_shared_test_database,
    set_alembic_database_url,
    truncate_application_tables,
    validate_disposable_supabase_test_database_url,
)

_SERVICE_ROOT = Path(__file__).resolve().parents[1]


def _current_alembic_head() -> str:
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    return ScriptDirectory.from_config(alembic_cfg).get_current_head()


def test_set_alembic_database_url_preserves_percent_encoded_credentials():
    cfg = Config()
    url = "postgresql://fixture:part%40part%25@localhost:5432/pdo_test_fixture"

    set_alembic_database_url(cfg, url)

    assert cfg.get_main_option("sqlalchemy.url") == url


def test_require_test_database_url_raises_when_unset(monkeypatch):
    monkeypatch.delenv(TEST_DATABASE_URL_ENV, raising=False)
    with pytest.raises(RuntimeError, match=TEST_DATABASE_URL_ENV):
        require_test_database_url()


@pytest.mark.parametrize("disconnected", [True, False])
def test_process_lock_release_disposes_engine_on_database_error(monkeypatch, disconnected):
    connection = Mock(closed=False, invalidated=False)
    engine = Mock()
    error = DBAPIError(None, None, RuntimeError("unlock failed"), connection_invalidated=disconnected)
    connection.execute.side_effect = error
    monkeypatch.setattr(postgres_support, "_process_lock_connection", connection)
    monkeypatch.setattr(postgres_support, "_process_lock_engine", engine)

    if disconnected:
        postgres_support.release_process_test_database_lock()
    else:
        with pytest.raises(DBAPIError, match="unlock failed"):
            postgres_support.release_process_test_database_lock()

    connection.close.assert_called_once_with()
    engine.dispose.assert_called_once_with()
    assert postgres_support._process_lock_connection is None
    assert postgres_support._process_lock_engine is None


def test_disposable_database_guard_rejects_loopback_postgres():
    loopback_host = ".".join(("127", "0", "0", "1"))
    with pytest.raises(RuntimeError, match="direct Supabase endpoint"):
        validate_disposable_supabase_test_database_url(
            f"postgresql://user:secret@{loopback_host}:5432/pdo_test_example"
        )


def test_disposable_database_guard_rejects_canonical_postgres():
    with pytest.raises(RuntimeError, match="canonical postgres is forbidden"):
        validate_disposable_supabase_test_database_url(
            "postgresql://user:secret@ep-example.us-east-2.aws.supabase.co/postgres"
        )


def test_disposable_database_guard_accepts_prefixed_supabase_database():
    url = validate_disposable_supabase_test_database_url(
        "postgresql://user:secret@ep-example.us-east-2.aws.supabase.co/pdo_test_contract_123"
    )
    assert url.endswith("/pdo_test_contract_123")


def test_disposable_database_guard_rejects_unsafe_prefixed_name():
    with pytest.raises(RuntimeError, match="safely named"):
        validate_disposable_supabase_test_database_url(
            "postgresql://user:secret@ep-example.us-east-2.aws.supabase.co/pdo_test_bad-name"
        )


@pytest.fixture
def postgres_module_engine():
    url = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    if not url:
        pytest.skip(f"{TEST_DATABASE_URL_ENV} is not configured")
    return get_shared_test_engine()


def test_ensure_migrated_leaves_alembic_version(postgres_module_engine):
    ensure_migrated(postgres_module_engine)
    engine = get_shared_test_engine()
    with engine.connect() as connection:
        version = connection.execute(
            text(f"SELECT version_num FROM {ALEMBIC_VERSION_TABLE}")
        ).scalar_one()
    assert version == _current_alembic_head()


def test_pdo_schema_column_migration_preserves_canonical_data_across_downgrade(
    postgres_module_engine,
    monkeypatch,
):
    engine = reset_shared_test_database()
    bootstrap_chat_session(engine)
    repository_id = uuid.uuid4()
    with engine.begin() as connection:
        user_id = connection.execute(text("SELECT id FROM users LIMIT 1")).scalar_one()
        organization_id = connection.execute(
            text("SELECT id FROM organizations LIMIT 1")
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO platform_repositories "
                "(id, public_id, organization_id, host_key, display_name, canonical_root, "
                "root_fingerprint, pdo_schema_version, created_by_user_id) "
                "VALUES (:id, :public_id, :organization_id, :host_key, :display_name, "
                ":canonical_root, :root_fingerprint, :schema_version, :created_by_user_id)"
            ),
            {
                "id": repository_id,
                "public_id": "lr_schema_migration",
                "organization_id": organization_id,
                "host_key": "migration-test",
                "display_name": "Migration test",
                "canonical_root": "C:/migration-test",
                "root_fingerprint": "0" * 64,
                "schema_version": 7,
                "created_by_user_id": user_id,
            },
        )

    url = os.environ[TEST_DATABASE_URL_ENV]
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    set_alembic_database_url(alembic_cfg, url)
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", url)

    try:
        command.downgrade(alembic_cfg, "20260807_0039")
        columns = {column["name"] for column in inspect(engine).get_columns("platform_repositories")}
        legacy_schema_columns = {
            column
            for column in columns
            if column.endswith("_schema_version")
            and column != "pdo_schema_version"
        }
        assert legacy_schema_columns == set()
        assert "pdo_schema_version" in columns
        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT pdo_schema_version FROM platform_repositories "
                    "WHERE id = :id"
                ),
                {"id": repository_id},
            ).scalar_one() == 7

        command.upgrade(alembic_cfg, "head")
        columns = {column["name"] for column in inspect(engine).get_columns("platform_repositories")}
        assert "pdo_schema_version" in columns
        assert not {
            column
            for column in columns
            if column.endswith("_schema_version")
            and column != "pdo_schema_version"
        }
        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT pdo_schema_version FROM platform_repositories "
                    "WHERE id = :id"
                ),
                {"id": repository_id},
            ).scalar_one() == 7
    finally:
        command.upgrade(alembic_cfg, "head")


def test_active_context_migration_downgrade_preserves_project_room_pdo_and_agent_data(
    postgres_module_engine,
    monkeypatch,
    tmp_path,
):
    from app.stores.agent_definitions_db import SqlAlchemyAgentDefinitionStore
    from app.stores.identity_db import SqlAlchemyIdentityStore

    engine = reset_shared_test_database()
    identity = SqlAlchemyIdentityStore(engine)
    user = identity.create_user(
        email="active-context-migration@example.com",
        display_name="Migration Owner",
    )
    organization = identity.create_organization(
        name="Migration Organization",
        created_by_user_id=user["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Migration Project",
        description="Preserved project data",
        goals="Prove the 0044 round trip",
    )
    chat_session = identity.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=user["id"],
        title="Migration room",
        mode="scratch",
    )
    auth_session = identity.issue_session(
        user_id=user["id"],
        active_organization_id=organization["id"],
        active_project_id=project["id"],
        active_chat_session_id=chat_session["id"],
    )

    repository_root = tmp_path / "active-context-migration-project"
    repository_root.mkdir()
    agent = SqlAlchemyAgentDefinitionStore(engine).create(
        organization_id=organization["id"],
        project_id=project["id"],
        name="migration-agent",
        label="Migration Agent",
        description="Preserved agent data",
        provider="openai",
        model="gpt-migration-proof",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        repository_root=str(repository_root),
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        instruction_text="Preserve these instructions across migration.",
        created_by_user_id=user["id"],
        public_id="agent-migration-proof",
        role="worker",
        agent_type="project-agent",
        permissions=["project.read"],
        capabilities=["migration-proof"],
        tools=["repository"],
        skills=["verification"],
        restrictions=["no-cross-project-access"],
    )

    project_id = uuid.UUID(project["id"])
    chat_session_id = uuid.UUID(chat_session["id"])
    agent_definition_id = uuid.UUID(agent["id"])
    auth_session_id = uuid.UUID(auth_session["id"])

    def canonical_database_snapshot() -> dict[str, dict]:
        with engine.connect() as connection:
            return {
                "project": dict(
                    connection.execute(
                        text(
                            "SELECT id, organization_id, project_public_id, "
                            "created_by_user_id, name, description, goals, status, "
                            "is_default, sort_order FROM projects WHERE id = :id"
                        ),
                        {"id": project_id},
                    ).mappings().one()
                ),
                "chat_session": dict(
                    connection.execute(
                        text(
                            "SELECT id, session_hash, organization_id, created_by_user_id, "
                            "project_id, title, mode, status FROM chat_sessions WHERE id = :id"
                        ),
                        {"id": chat_session_id},
                    ).mappings().one()
                ),
                "agent_definition": dict(
                    connection.execute(
                        text(
                            "SELECT id, organization_id, project_id, public_id, name, label, "
                            "description, provider, model, instruction_path, personal_db_path, "
                            "personal_memory_backend, personal_memory_ref, "
                            "instruction_object_key, repository_agent_path, manifest_sha256, "
                            "cli_base, launch_profile_id, transport, lifecycle_state, "
                            "created_by_user_id FROM agent_definitions WHERE id = :id"
                        ),
                        {"id": agent_definition_id},
                    ).mappings().one()
                ),
                "auth_session": dict(
                    connection.execute(
                        text(
                            "SELECT id, user_id, active_organization_id, "
                            "session_token_hash, status FROM auth_sessions WHERE id = :id"
                        ),
                        {"id": auth_session_id},
                    ).mappings().one()
                ),
            }

    pdo_root = repository_root / ".pdo"
    pdo_snapshot = {
        path.relative_to(pdo_root).as_posix(): path.read_bytes()
        for path in sorted(pdo_root.rglob("*"))
        if path.is_file()
    }
    database_snapshot = canonical_database_snapshot()

    url = os.environ[TEST_DATABASE_URL_ENV]
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    set_alembic_database_url(alembic_cfg, url)
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", url)

    try:
        command.downgrade(alembic_cfg, "20260809_0043")

        columns = {column["name"] for column in inspect(engine).get_columns("auth_sessions")}
        assert "active_project_id" not in columns
        assert "active_chat_session_id" not in columns
        assert canonical_database_snapshot() == database_snapshot
        assert {
            path.relative_to(pdo_root).as_posix(): path.read_bytes()
            for path in sorted(pdo_root.rglob("*"))
            if path.is_file()
        } == pdo_snapshot

        command.upgrade(alembic_cfg, "head")

        columns = {column["name"] for column in inspect(engine).get_columns("auth_sessions")}
        assert {"active_project_id", "active_chat_session_id"} <= columns
        assert canonical_database_snapshot() == database_snapshot
        with engine.connect() as connection:
            restored_context = connection.execute(
                text(
                    "SELECT active_project_id, active_chat_session_id "
                    "FROM auth_sessions WHERE id = :id"
                ),
                {"id": auth_session_id},
            ).mappings().one()
        assert restored_context["active_project_id"] is None
        assert restored_context["active_chat_session_id"] is None
        assert {
            path.relative_to(pdo_root).as_posix(): path.read_bytes()
            for path in sorted(pdo_root.rglob("*"))
            if path.is_file()
        } == pdo_snapshot
    finally:
        command.upgrade(alembic_cfg, "head")


def test_alembic_renames_single_non_pdo_version_table(
    postgres_module_engine,
    monkeypatch,
):
    url = os.environ[TEST_DATABASE_URL_ENV]
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    set_alembic_database_url(alembic_cfg, url)
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", url)

    try:
        with postgres_module_engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE pdo_alembic_version "
                    "RENAME TO legacy_alembic_version"
                )
            )
        command.upgrade(alembic_cfg, "head")
        inspector = inspect(postgres_module_engine)
        assert inspector.has_table("pdo_alembic_version")
        assert not inspector.has_table("legacy_alembic_version")
    finally:
        with postgres_module_engine.begin() as connection:
            inspector = inspect(connection)
            has_pdo_table = inspector.has_table("pdo_alembic_version")
            has_legacy_table = inspector.has_table("legacy_alembic_version")
            if has_legacy_table and not has_pdo_table:
                connection.execute(
                    text(
                        "ALTER TABLE legacy_alembic_version "
                        "RENAME TO pdo_alembic_version"
                    )
                )
            elif has_legacy_table and has_pdo_table:
                connection.execute(text("DROP TABLE legacy_alembic_version"))


def test_alembic_refuses_unrecognized_predecessor_version_table(
    postgres_module_engine,
    monkeypatch,
):
    url = os.environ[TEST_DATABASE_URL_ENV]
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    set_alembic_database_url(alembic_cfg, url)
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", url)

    try:
        with postgres_module_engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE pdo_alembic_version "
                    "RENAME TO unrelated_alembic_version"
                )
            )
            connection.execute(
                text(
                    "UPDATE unrelated_alembic_version "
                    "SET version_num = 'not_a_pdo_revision'"
                )
            )
        with pytest.raises(
            RuntimeError,
            match="does not contain PDO migration revisions",
        ):
            command.upgrade(alembic_cfg, "head")
        inspector = inspect(postgres_module_engine)
        assert inspector.has_table("unrelated_alembic_version")
        assert not inspector.has_table("pdo_alembic_version")
    finally:
        with postgres_module_engine.begin() as connection:
            inspector = inspect(connection)
            has_pdo_table = inspector.has_table("pdo_alembic_version")
            has_unrelated_table = inspector.has_table("unrelated_alembic_version")
            if has_unrelated_table and not has_pdo_table:
                connection.execute(
                    text("UPDATE unrelated_alembic_version SET version_num = :revision"),
                    {"revision": _current_alembic_head()},
                )
                connection.execute(
                    text(
                        "ALTER TABLE unrelated_alembic_version "
                        "RENAME TO pdo_alembic_version"
                    )
                )
            elif has_unrelated_table and has_pdo_table:
                connection.execute(text("DROP TABLE unrelated_alembic_version"))


def test_alembic_refuses_dual_version_tables(postgres_module_engine, monkeypatch):
    url = os.environ[TEST_DATABASE_URL_ENV]
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    set_alembic_database_url(alembic_cfg, url)
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", url)

    try:
        with postgres_module_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE legacy_alembic_version "
                    "(version_num VARCHAR(32) NOT NULL)"
                )
            )
        with pytest.raises(
            RuntimeError,
            match="both a non-PDO version table and pdo_alembic_version",
        ):
            command.upgrade(alembic_cfg, "head")
    finally:
        with postgres_module_engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS legacy_alembic_version"))


def test_truncate_application_tables_clears_users_but_keeps_alembic_version():
    engine = reset_shared_test_database()
    bootstrap_chat_session(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM users")).scalar_one() == 1

    truncate_application_tables(engine)

    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM users")).scalar_one() == 0
        assert connection.execute(
            text(f"SELECT count(*) FROM {ALEMBIC_VERSION_TABLE}")
        ).scalar_one() == 1

    inspector = inspect(engine)
    assert "users" in inspector.get_table_names()
