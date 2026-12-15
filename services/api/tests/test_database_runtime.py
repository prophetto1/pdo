import importlib.util
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import psycopg2
import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config as config_loader  # noqa: E402


from tests.postgres_support import (  # noqa: E402
    bootstrap_chat_session,
    postgres_database_config,
    require_test_database_url,
)


def test_database_url_env_selects_postgres_mode(monkeypatch):
    monkeypatch.setenv(
        "PDO_DATABASE_URL",
        "postgresql://pdo:secret@ep-dev-example.us-east-2.aws.supabase.co/pdo_dev?sslmode=require",
    )

    config = config_loader.load_config(ROOT)

    assert config["database"]["mode"] == "postgres"
    assert config["database"]["url"] == os.environ["PDO_DATABASE_URL"]


def test_hosted_env_overrides_select_host_port_and_allowed_origins(monkeypatch):
    monkeypatch.setenv("PDO_HOST", "0.0.0.0")
    monkeypatch.setenv("PORT", "9000")
    monkeypatch.setenv(
        "PDO_ALLOWED_ORIGINS",
        "https://dev.pdo101.pages.dev,https://pdo101.pages.dev/",
    )

    config = config_loader.load_config(ROOT)

    assert config["server"]["host"] == "0.0.0.0"
    assert config["server"]["port"] == 9000
    assert config["security"]["allowed_origins"] == [
        "https://dev.pdo101.pages.dev",
        "https://pdo101.pages.dev",
    ]


def test_alembic_scaffold_exists_for_services_api():
    assert (ROOT / "alembic.ini").exists()
    env_py = ROOT / "migrations" / "env.py"
    assert env_py.exists()
    assert 'VERSION_TABLE = "pdo_alembic_version"' in env_py.read_text("utf-8")
    assert 'VERSION_TABLE_SUFFIX = "_alembic_version"' in env_py.read_text("utf-8")
    assert "MIGRATION_DATABASE_URL_ENV" in env_py.read_text("utf-8")
    versions = ROOT / "migrations" / "versions"
    assert versions.exists()
    assert any(path.name.endswith("_create_board_rules.py") for path in versions.iterdir())
    assert any(path.name.endswith("_create_board_workflows.py") for path in versions.iterdir())
    assert any(path.name.endswith("_create_routing_decisions.py") for path in versions.iterdir())


def test_project_runtime_downgrade_reports_cross_project_actor_conflicts():
    migration_path = (
        ROOT
        / "migrations"
        / "versions"
        / "20260807_0035_project_bound_runtime_sessions.py"
    )
    spec = importlib.util.spec_from_file_location("project_runtime_migration", migration_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    class Result:
        def scalar_one(self):
            return 1

    class Connection:
        def execute(self, _statement):
            return Result()

    class MigrationOperations:
        def get_bind(self):
            return Connection()

        def __getattr__(self, name):
            raise AssertionError(f"downgrade mutated schema before conflict check: {name}")

    module.op = MigrationOperations()
    with pytest.raises(
        RuntimeError,
        match="organization/actor pairs have active leases in multiple projects",
    ):
        module.downgrade()


def test_file_rule_store_counts_pending_proposed_rules(tmp_path):
    from app.session_scope import LEGACY_GLOBAL_CHAT_SESSION_ID
    from app.stores.rules import RuleStore

    store = RuleStore(str(tmp_path / "rules.json"))
    created = store.propose(
        LEGACY_GLOBAL_CHAT_SESSION_ID,
        "Review proposed rules before drafting.",
        "codex",
    )

    assert created is not None
    assert created["status"] == "pending"
    assert store.count_proposed(LEGACY_GLOBAL_CHAT_SESSION_ID) == 1
    assert store.count_draft(LEGACY_GLOBAL_CHAT_SESSION_ID) == 0

    drafted = store.make_draft(LEGACY_GLOBAL_CHAT_SESSION_ID, created["id"])

    assert drafted["status"] == "draft"
    assert store.count_proposed(LEGACY_GLOBAL_CHAT_SESSION_ID) == 0
    assert store.count_draft(LEGACY_GLOBAL_CHAT_SESSION_ID) == 1


def test_sqlalchemy_rule_store_supports_rule_lifecycle(postgres_db):
    from app.stores.rules_db import SqlAlchemyRuleStore

    chat_session_id = bootstrap_chat_session(postgres_db)
    store = SqlAlchemyRuleStore(postgres_db)

    created = store.propose(
        chat_session_id,
        "Keep Board rules in the API-owned data plane.",
        "codex",
        "Postgres migration smoke test",
    )
    assert created is not None
    assert created["id"] == 1
    assert created["status"] == "pending"
    assert store.count_proposed(chat_session_id) == 1
    assert store.count_draft(chat_session_id) == 0

    drafted = store.make_draft(chat_session_id, created["id"])
    assert drafted["status"] == "draft"
    assert store.count_proposed(chat_session_id) == 0
    assert store.count_draft(chat_session_id) == 1

    activated = store.activate(chat_session_id, created["id"])
    assert activated["status"] == "active"
    assert store.active_list(chat_session_id) == {
        "epoch": 1,
        "rules": ["Keep Board rules in the API-owned data plane."],
    }

    edited = store.edit(chat_session_id, created["id"], text="Keep Board rules in Postgres.")
    assert edited["text"] == "Keep Board rules in Postgres."
    assert store.active_list(chat_session_id)["epoch"] == 2

    archived = store.deactivate(chat_session_id, created["id"])
    assert archived["status"] == "archived"
    assert store.active_list(chat_session_id) == {"epoch": 3, "rules": []}

    deleted = store.delete(chat_session_id, created["id"])
    assert deleted["id"] == created["id"]
    assert store.list_all(chat_session_id) == []


def test_rule_freshness_returns_current_epoch_without_deadlocking(postgres_db):
    from app.stores.rules_db import SqlAlchemyRuleStore

    chat_session_id = bootstrap_chat_session(postgres_db)
    store = SqlAlchemyRuleStore(postgres_db)
    store.report_agent_sync("codex", 0)
    store.report_agent_sync("reviewer", 1)
    store.set_remind(chat_session_id)
    results = []
    errors = []

    def read_freshness():
        try:
            results.append(store.agent_freshness(chat_session_id))
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=read_freshness, daemon=True)
    worker.start()
    worker.join(timeout=5)

    assert not worker.is_alive(), "rules freshness did not release its store lock"
    assert errors == []
    assert results == [{
        "epoch": 1,
        "agents": {
            "codex": {"last_epoch": 0, "status": "stale"},
            "reviewer": {"last_epoch": 1, "status": "fresh"},
        },
    }]
    store.report_agent_sync("codex", 1)
    assert store.epoch(chat_session_id) == 1


def test_create_database_engine_configures_sqlalchemy_instrumentation_once(monkeypatch):
    from app import database

    calls: list[str] = []
    url = require_test_database_url()

    class RecordingInstrumentor:
        def instrument(self) -> None:
            calls.append("instrument")

    monkeypatch.setattr(database, "SQLAlchemyInstrumentor", RecordingInstrumentor)
    monkeypatch.setattr(database, "_SQLALCHEMY_INSTRUMENTED", False)

    database.create_database_engine(url)
    database.create_database_engine(url)
    try:
        assert calls == ["instrument"]
    finally:
        database.dispose_cached_database_engines(url)


@pytest.mark.parametrize(("limit", "timeout"), [(None, 10), (6, 35)])
def test_database_connection_budget_and_wake_timeout(monkeypatch, limit, timeout):
    from app import database

    url = "postgresql://test@localhost:1/pool_contract"
    monkeypatch.delenv("PDO_DATABASE_POOL_LIMIT", raising=False)
    monkeypatch.delenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", raising=False)
    if limit is not None:
        monkeypatch.setenv("PDO_DATABASE_POOL_LIMIT", str(limit))
        monkeypatch.setenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", str(timeout))

    calls = []
    factory = database.sqlalchemy.create_engine

    def observe(url, **options):
        calls.append(options)
        return factory(url, **options)

    monkeypatch.setattr(database.sqlalchemy, "create_engine", observe)
    try:
        engine = database.create_database_engine(url)
        assert database.create_database_engine(url) is engine
        assert len(calls) == 1
        assert calls[0]["connect_args"] == {"connect_timeout": timeout}
        if limit is None:
            assert "pool_size" not in calls[0] and "max_overflow" not in calls[0]
        else:
            assert engine.pool.size() == limit
            assert calls[0]["max_overflow"] == 0
    finally:
        database.dispose_cached_database_engines(url)


def _migration_dial(connect, params=None, args=()):
    from app.database import connect_for_migrations

    dialect = SimpleNamespace(name="postgresql", driver="psycopg2", connect=connect)
    return connect_for_migrations(dialect, None, args, params or {})


def test_migration_first_connection_preserves_explicit_dsn_options(monkeypatch):
    from sqlalchemy.dialects import mysql

    from app import database

    calls = []
    connection = object()

    def dial(*args, **params):
        calls.append((args, params))
        return connection

    monkeypatch.setenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", "35")
    explicit = {"sslmode": "verify-full", "connect_timeout": "4", "application_name": "fixture"}
    assert _migration_dial(dial, explicit, ("service=fixture",)) is connection
    assert calls == [(("service=fixture",), explicit)]
    assert _migration_dial(dial, {"dsn": "service=fixture connect_timeout=3"}) is connection
    assert calls[-1] == ((), {"dsn": "service=fixture connect_timeout=3"})
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "7")
    assert _migration_dial(dial) is connection
    assert calls[-1] == ((), {})
    assert database.connect_for_migrations(mysql.dialect(), None, (), {}) is None


@pytest.mark.parametrize("failure", [
    psycopg2.OperationalError("FATAL: password authentication failed"),
    psycopg2.OperationalError("connection to host failed: SSL SYSCALL error: EOF detected\n"
                              "connection to host failed: FATAL: database does not exist"),
    psycopg2.ProgrammingError("invalid connection option"),
])
def test_migration_permanent_connection_failure_keeps_diagnostic(failure):
    attempts = []

    def dial(**params):
        attempts.append(params)
        raise failure

    with pytest.raises(type(failure)) as raised:
        _migration_dial(dial)
    assert raised.value is failure
    assert len(attempts) == 1


def test_migration_early_disconnects_share_one_deadline(monkeypatch):
    from app import database

    now = 100.0
    attempts = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def dial(**params):
        attempts.append(params["connect_timeout"])
        raise psycopg2.OperationalError("SSL SYSCALL error: EOF detected")

    monkeypatch.setenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", "3")
    monkeypatch.delenv("PGCONNECT_TIMEOUT", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setattr(database, "monotonic", lambda: now)
    monkeypatch.setattr(database, "sleep", advance)
    with pytest.raises(TimeoutError, match="startup time budget"):
        _migration_dial(dial)
    assert attempts == [3, 2, 1]
    assert now == 103.0


def test_migration_stalled_driver_closes_late_connection(monkeypatch):
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def dial(**params):
        calls.append(params)
        entered.set()
        assert release.wait(10), "caller did not return at its configured deadline"
        return SimpleNamespace(close=closed.set)

    monkeypatch.setenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", "1")
    try:
        with pytest.raises(TimeoutError, match="startup time budget"):
            _migration_dial(dial, {"connect_timeout": "30"})
        assert entered.is_set()
        assert calls == [{"connect_timeout": "30"}]
    finally:
        release.set()
    assert closed.wait(5), "late connection was retained"


def test_alembic_recovers_initial_eof_and_runs_database_work_once(monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import event, text
    from sqlalchemy.engine import Engine
    from tests.migration_case_database import fresh_migration_database

    with fresh_migration_database("selected_chat") as fixture:
        fixture.migrate("downgrade", "20261203_0057")
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "migrations"))
        monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", fixture.target)
        monkeypatch.setenv("PDO_DATABASE_URL", "postgresql://unused@invalid.invalid/wrong")
        monkeypatch.setenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", "10")
        driver_connect = psycopg2.connect
        attempts, statements = [], []
        fail_after_connect = False

        def connect(*args, **params):
            attempts.append(params["dbname"])
            if len(attempts) == 1:
                raise psycopg2.OperationalError("SSL SYSCALL error: EOF detected")
            return driver_connect(*args, **params)

        def record(_connection, _cursor, statement, _params, _context, _many):
            if "SELECT pg_try_advisory_lock(" in statement:
                statements.append("lock")
                if fail_after_connect:
                    raise psycopg2.OperationalError("SSL SYSCALL error: EOF detected")
            elif "CREATE TABLE hosted_owner_activation_grant" in statement:
                statements.append("create")
            elif "SELECT pg_advisory_unlock(" in statement:
                statements.append("unlock")

        with monkeypatch.context() as local:
            local.setattr(psycopg2, "connect", connect)
            event.listen(Engine, "before_cursor_execute", record)
            try:
                command.upgrade(cfg, "20261204_0058")
                assert attempts == [fixture.name] * 2
                assert statements == ["lock", "create", "unlock"]
                command.upgrade(cfg, "20261204_0058")
                assert attempts == [fixture.name] * 3
                assert statements == ["lock", "create", "unlock", "lock", "unlock"]
                fail_after_connect = True
                with pytest.raises(psycopg2.OperationalError, match="EOF detected"):
                    command.upgrade(cfg, "20261204_0058")
                assert attempts == [fixture.name] * 4
                assert statements == ["lock", "create", "unlock", "lock", "unlock", "lock"]
            finally:
                event.remove(Engine, "before_cursor_execute", record)
        with fixture.engine.connect() as connection:
            revision = connection.scalar(text("SELECT version_num FROM pdo_alembic_version"))
            assert revision == "20261204_0058"
            assert connection.scalar(
                text("SELECT to_regclass('hosted_owner_activation_grant') IS NOT NULL")
            )


@pytest.mark.parametrize(
    ("name", "value"),
    [("PDO_DATABASE_POOL_LIMIT", "0"), ("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", "invalid")],
)
def test_invalid_database_budget_fails_before_connecting(monkeypatch, name, value):
    from app import database

    monkeypatch.setenv(name, value)
    with pytest.raises(database.DatabaseConfigurationError, match=name):
        database.create_database_engine("postgresql://test@localhost:1/invalid_budget")


def test_create_database_engine_reuses_cached_engine_until_disposed():
    from app import database

    url = require_test_database_url()
    first = database.create_database_engine(url)
    second = database.create_database_engine(url)
    third = None
    try:
        assert second is first
        database.dispose_cached_database_engines(url)
        third = database.create_database_engine(url)
        assert third is not first
    finally:
        seen = set()
        for engine in (first, second, third):
            if engine is None or id(engine) in seen:
                continue
            seen.add(id(engine))
            engine.dispose()


def test_sqlalchemy_stores_use_observable_database_engine_factory(monkeypatch):
    from app.stores import home_start_db, jobs_db, routing_decisions_db, rules_db

    calls: list[str] = []
    original = rules_db.create_database_engine
    url = require_test_database_url()

    def recording_factory(config):
        calls.append(config if isinstance(config, str) else config)
        return original(config)

    for module in (home_start_db, jobs_db, routing_decisions_db, rules_db):
        monkeypatch.setattr(module, "create_database_engine", recording_factory)

    rules_db.SqlAlchemyRuleStore(url)
    jobs_db.SqlAlchemyJobStore(url)
    routing_decisions_db.SqlAlchemyRoutingDecisionStore(url)
    home_start_db.SqlAlchemyHomeStartStore(url)

    assert calls == [url, url, url, url]


def test_rule_store_factory_uses_sqlalchemy_when_database_configured(tmp_path):
    from app.stores.factory import create_rule_store
    from app.stores.rules_db import SqlAlchemyRuleStore

    store = create_rule_store(postgres_database_config(), str(tmp_path / "rules.json"))

    assert isinstance(store, SqlAlchemyRuleStore)


def test_sqlalchemy_job_store_supports_workflow_lifecycle(postgres_db):
    from app.stores.jobs_db import SqlAlchemyJobStore

    chat_session_id = bootstrap_chat_session(postgres_db)
    store = SqlAlchemyJobStore(postgres_db)

    created = store.create(
        chat_session_id,
        title="Define the workflow schema",
        job_type="workflow",
        channel="general",
        created_by="codex",
        assignee="codex",
        body="Persist Board jobs as workflows.",
    )

    assert created["id"] == 1
    assert created["type"] == "workflow"
    assert created["status"] == "todo"
    assert created["archived"] is False
    assert created["version"] == 1
    assert created["sort_order"] == 1
    assert store.list_all(chat_session_id, status="todo")[0]["title"] == "Define the workflow schema"
    assert store.list_all(chat_session_id, status="open")[0]["status"] == "todo"

    msg = store.add_message(chat_session_id, created["id"], "jon", "Please make it work.")
    assert msg["id"] == 0
    assert store.get_messages(chat_session_id, created["id"])[0]["text"] == "Please make it work."

    resolved = store.resolve_message(chat_session_id, created["id"], 0, "accepted")
    assert resolved["resolved"] == "accepted"

    updated = store.update_status(chat_session_id, created["id"], "done")
    assert updated["status"] == "active"
    assert updated["archived"] is False
    assert updated["version"] > created["version"]

    archived = store.update_status(chat_session_id, created["id"], "archived")
    assert archived["status"] == "closed"
    assert archived["archived"] is True
    assert store.list_all(chat_session_id, status="archived")[0]["id"] == created["id"]

    deleted_msg = store.delete_message(chat_session_id, created["id"], 0)
    assert deleted_msg == {"job_id": created["id"], "message_id": 0}
    assert store.get_messages(chat_session_id, created["id"])[0]["deleted"] is True

    deleted = store.delete(chat_session_id, created["id"])
    assert deleted["id"] == created["id"]
    assert store.list_all(chat_session_id) == []


def test_sqlalchemy_job_store_rejects_stale_expected_version(postgres_db):
    from app.stores.jobs import JobVersionConflict
    from app.stores.jobs_db import SqlAlchemyJobStore

    chat_session_id = bootstrap_chat_session(postgres_db)
    store = SqlAlchemyJobStore(postgres_db)
    created = store.create(
        chat_session_id,
        title="Protect concurrent writes",
        job_type="workflow",
        channel="general",
        created_by="codex",
    )

    first = store.update_status(
        chat_session_id,
        created["id"],
        "active",
        expected_version=created["version"],
    )

    assert first["status"] == "active"
    assert first["version"] == created["version"] + 1

    with pytest.raises(JobVersionConflict) as exc:
        store.update_title(
            chat_session_id,
            created["id"],
            "Stale writer should not win",
            expected_version=created["version"],
        )

    assert exc.value.expected == created["version"]
    assert exc.value.actual == first["version"]
    current = store.get(chat_session_id, created["id"])
    assert current["status"] == "active"
    assert current["title"] == "Protect concurrent writes"


def test_job_store_factory_uses_sqlalchemy_when_database_configured(tmp_path):
    from app.stores.factory import create_job_store
    from app.stores.jobs_db import SqlAlchemyJobStore

    store = create_job_store(postgres_database_config(), str(tmp_path / "jobs.json"))

    assert isinstance(store, SqlAlchemyJobStore)


def test_model_provider_store_factory_uses_sqlalchemy_when_database_configured(tmp_path):
    from app.stores.factory import create_model_provider_store
    from app.stores.model_providers_db import SqlAlchemyModelProviderStore

    store = create_model_provider_store(
        postgres_database_config(), str(tmp_path / "model_providers.json")
    )

    assert isinstance(store, SqlAlchemyModelProviderStore)


def test_sqlalchemy_model_provider_store_supports_crud(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.model_providers_db import SqlAlchemyModelProviderStore

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(
        email="model-provider-owner@example.test",
        display_name="Model Provider Owner",
    )
    organization = identity.create_organization(
        name="Model Provider Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    store = SqlAlchemyModelProviderStore(postgres_db)

    created = store.create(
        name="Primary OpenAI",
        provider="openai",
        model="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        created_by="codex",
    )
    assert created is not None
    assert created["id"] == 1

    listed = store.list_all()
    assert len(listed) == 1
    assert listed[0]["name"] == "Primary OpenAI"

    fetched = store.get(created["id"])
    assert fetched is not None and fetched["uid"] == created["uid"]

    updated = store.update(created["id"], name="Primary OpenAI 2", enabled=False)
    assert updated is not None
    assert updated["name"] == "Primary OpenAI 2"
    assert updated["enabled"] is False

    deleted = store.delete(created["id"])
    assert deleted["id"] == created["id"]
    assert store.get(created["id"]) is None
