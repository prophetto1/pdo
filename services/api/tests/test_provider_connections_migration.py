from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.provider_connections import (
    AuthMethodFacts,
    InMemoryProviderConnectionStore,
    ProviderConnectionCatalogFacts,
    ProviderConnectionConflictError,
    ProviderConnectionService,
    ProviderConnectionUnavailableError,
    ProviderConnectionVersionError,
)
from app.provider_credentials import CredentialCrypto, CredentialKeyring
from app.schemas.provider_catalog import CredentialField, CredentialSchemaDescriptor, Provenance
from app.schemas.provider_connections import (
    ProviderConnectionCreate,
    ProviderConnectionPatch,
    ProviderCredentialReplace,
)
from tests.postgres_support import set_alembic_database_url


ORG = "11111111-1111-1111-1111-111111111111"
OWNER = "22222222-2222-2222-2222-222222222222"


def _schema() -> CredentialSchemaDescriptor:
    return CredentialSchemaDescriptor(
        schema_id="openai.api-key.v1",
        version=1,
        fields=[
            CredentialField(
                field_id="api_key",
                input_kind="secret",
                required=True,
                label="API key",
                help="Test key.",
            )
        ],
        provenance=Provenance(source="test", revision="v1"),
    )


def _facts() -> ProviderConnectionCatalogFacts:
    return ProviderConnectionCatalogFacts(
        provider_id="openai",
        capabilities=frozenset({"llm"}),
        connection_kinds=frozenset({"api", "subscription_runtime"}),
        auth_methods={
            "openai.api-key": AuthMethodFacts(
                auth_method_id="openai.api-key",
                connection_kinds=frozenset({"api"}),
                credential_schema=_schema(),
            ),
            "openai.codex": AuthMethodFacts(
                auth_method_id="openai.codex",
                connection_kinds=frozenset({"subscription_runtime"}),
                credential_schema=None,
            ),
        },
        endpoint_profile_ids=frozenset({"openai.public-api"}),
        runtime_profile_ids=frozenset({"openai.codex-v1"}),
    )


def _crypto() -> CredentialCrypto:
    encoded = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
    return CredentialCrypto(CredentialKeyring.parse(json.dumps({"v1": encoded}), "v1"))


def _service(store=None) -> ProviderConnectionService:
    return ProviderConnectionService(
        store or InMemoryProviderConnectionStore(),
        lookup_provider=lambda provider_id: _facts() if provider_id == "openai" else None,
        crypto=_crypto(),
    )


def _create(**overrides: object) -> ProviderConnectionCreate:
    values: dict[str, object] = {
        "label": "Primary OpenAI",
        "provider_id": "openai",
        "connection_kind": "api",
        "auth_method_id": "openai.api-key",
        "capabilities": ["llm"],
        "endpoint_profile_id": "openai.public-api",
        "enabled": False,
    }
    values.update(overrides)
    return ProviderConnectionCreate(**values)  # type: ignore[arg-type]


def test_canonical_connection_create_is_org_scoped_closed_and_safe() -> None:
    service = _service()
    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=_create(),
    )
    assert created.public_id.startswith("pc_")
    assert created.organization_id == ORG
    assert created.status == "disconnected"
    assert created.version == 1
    assert created.secret_present is False
    assert "base_url" not in created.safe_dict()
    assert "api_key" not in repr(created)

    assert service.get(organization_id=ORG, public_id=created.public_id) == created
    other_org = "33333333-3333-3333-3333-333333333333"
    assert service.get(organization_id=other_org, public_id=created.public_id) is None
    assert service.list(organization_id=other_org) == ()


def test_only_owner_can_mutate_and_duplicate_label_is_case_insensitive() -> None:
    store = InMemoryProviderConnectionStore()
    service = _service(store)
    with pytest.raises(ProviderConnectionUnavailableError):
        service.create(
            organization_id=ORG,
            actor_user_id=OWNER,
            actor_role="admin",
            request=_create(),
        )
    service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=_create(),
    )
    with pytest.raises(ProviderConnectionConflictError):
        service.create(
            organization_id=ORG,
            actor_user_id=OWNER,
            actor_role="owner",
            request=_create(label=" primary openai "),
        )


def test_shape_and_static_catalog_compatibility_are_enforced() -> None:
    service = _service()
    invalid = [
        _create(provider_id="unknown"),
        _create(capabilities=["tts"]),
        _create(auth_method_id="unknown"),
        _create(endpoint_profile_id="unknown"),
        _create(
            connection_kind="subscription_runtime",
            auth_method_id="openai.codex",
            endpoint_profile_id=None,
            runtime_profile_id="openai.codex-v1",
        ).model_copy(update={"capabilities": ["tts"]}),
    ]
    for request in invalid:
        with pytest.raises(ProviderConnectionUnavailableError):
            service.create(
                organization_id=ORG,
                actor_user_id=OWNER,
                actor_role="owner",
                request=request,
            )


def test_patch_is_optimistic_and_immutable_identity_cannot_be_changed() -> None:
    service = _service()
    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=_create(),
    )
    with pytest.raises(ProviderConnectionVersionError) as caught:
        service.patch(
            organization_id=ORG,
            actor_user_id=OWNER,
            actor_role="owner",
            public_id=created.public_id,
            request=ProviderConnectionPatch(label="Renamed", expected_version=99),
        )
    assert caught.value.current_version == 1

    updated = service.patch(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        public_id=created.public_id,
        request=ProviderConnectionPatch(label="Renamed", enabled=True, expected_version=1),
    )
    assert updated.label == "Renamed"
    assert updated.enabled is True
    assert updated.version == 2
    assert updated.provider_id == created.provider_id
    assert updated.auth_method_id == created.auth_method_id


def test_credential_replace_encrypts_at_rest_increments_connection_and_never_echoes() -> None:
    store = InMemoryProviderConnectionStore()
    service = _service(store)
    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=_create(),
    )
    replaced = service.replace_credential(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        public_id=created.public_id,
        request=ProviderCredentialReplace(
            credential_schema_id="openai.api-key.v1",
            credential_schema_version=1,
            fields={"api_key": "deterministic-secret"},
            expected_version=created.version,
        ),
    )
    assert replaced.version == 2
    assert replaced.secret_present is True
    assert replaced.status == "disconnected"
    secret = store.load_secret_envelope(ORG, created.public_id)
    assert secret is not None
    assert b"deterministic-secret" not in secret.envelope.ciphertext
    assert "deterministic-secret" not in repr(replaced)

    revoked = service.revoke_credential(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        public_id=created.public_id,
        expected_version=replaced.version,
    )
    assert revoked.version == 3
    assert revoked.secret_present is False
    assert revoked.status == "disconnected"
    assert revoked.enabled is created.enabled


def test_key_rotation_changes_envelope_only_not_connection_revision() -> None:
    store = InMemoryProviderConnectionStore()
    service = _service(store)
    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=_create(),
    )
    replaced = service.replace_credential(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        public_id=created.public_id,
        request=ProviderCredentialReplace(
            credential_schema_id="openai.api-key.v1",
            credential_schema_version=1,
            fields={"api_key": "rotate"},
            expected_version=1,
        ),
    )
    before = store.load_secret_envelope(ORG, created.public_id)
    assert before is not None
    rotated = service.rotate_credential_envelope(
        organization_id=ORG,
        public_id=created.public_id,
        expected_envelope_version=before.envelope.version,
    )
    after = service.get(organization_id=ORG, public_id=created.public_id)
    assert rotated.version == before.envelope.version + 1
    assert after is not None and after.version == replaced.version


def test_subscription_runtime_has_no_secret_envelope() -> None:
    service = _service()
    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=_create(
            label="Codex subscription",
            connection_kind="subscription_runtime",
            auth_method_id="openai.codex",
            endpoint_profile_id=None,
            runtime_profile_id="openai.codex-v1",
        ),
    )
    with pytest.raises(ProviderConnectionUnavailableError):
        service.replace_credential(
            organization_id=ORG,
            actor_user_id=OWNER,
            actor_role="owner",
            public_id=created.public_id,
            request=ProviderCredentialReplace(
                credential_schema_id="openai.api-key.v1",
                credential_schema_version=1,
                fields={"api_key": "nope"},
                expected_version=1,
            ),
        )


def _alembic_config() -> Config:
    root = Path(__file__).resolve().parents[1]
    test_database_url = os.environ["PDO_TEST_DATABASE_URL"]
    os.environ["PDO_DATABASE_URL"] = test_database_url
    os.environ["PDO_MIGRATION_DATABASE_URL"] = test_database_url
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    set_alembic_database_url(config, test_database_url)
    return config


def _seed_owner_and_legacy(engine, *, second_organization: bool = False):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    identity = SqlAlchemyIdentityStore(engine)
    owner = identity.create_user(email="provider-owner@example.test", display_name="Owner")
    organization = identity.create_organization(
        name="Provider Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    second = None
    if second_organization:
        second = identity.create_organization(
            name="Second Provider Test",
            created_by_user_id=owner["id"],
        )
        identity.add_membership(
            organization_id=second["id"],
            user_id=owner["id"],
            role="owner",
        )
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO model_providers
                    (uid, name, provider, model, base_url, api_key_env, enabled,
                     created_at, updated_at, created_by, updated_by)
                VALUES
                    (:uid, 'Legacy OpenAI', 'OpenAI', 'gpt-4o-mini',
                     'https://api.openai.com/v1', 'OPENAI_API_KEY', true,
                     1.0, 1.0, 'legacy', 'legacy')
                """
            ),
            {"uid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
        )
    return owner, organization, second


def test_migration_backfills_legacy_without_reading_environment_and_rehearses_rollback(
    postgres_db,
    monkeypatch,
) -> None:
    config = _alembic_config()
    monkeypatch.setenv("OPENAI_API_KEY", "must-never-be-copied")
    command.downgrade(config, "20260811_0047")
    _owner, organization, _second = _seed_owner_and_legacy(postgres_db)

    try:
        command.upgrade(config, "20260813_0048")
        columns = {column["name"] for column in inspect(postgres_db).get_columns("model_providers")}
        assert {
            "public_id",
            "organization_id",
            "provider_id",
            "connection_kind",
            "auth_method_id",
            "version",
        }.issubset(columns)
        agent_columns = {
            column["name"]
            for column in inspect(postgres_db).get_columns("agent_definitions")
        }
        assert {"provider_variant_id", "voice_profile_public_id"}.issubset(
            agent_columns
        )
        with postgres_db.connect() as connection:
            row = (
                connection.execute(
                    text(
                        """
                    SELECT public_id, organization_id, label, provider_id,
                           auth_method_id, enabled, status, api_key_env,
                           last_error_code
                    FROM model_providers
                    """
                    )
                )
                .mappings()
                .one()
            )
            assert row["public_id"] == "pc_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            assert str(row["organization_id"]) == organization["id"]
            assert row["provider_id"] == "openai"
            assert row["auth_method_id"] == "legacy.env-name"
            assert row["enabled"] is False
            assert row["status"] == "needs_migration"
            assert row["api_key_env"] == "OPENAI_API_KEY"
            assert row["last_error_code"] == "legacy.previously-enabled"
            assert (
                connection.execute(
                    text("SELECT count(*) FROM provider_connection_secrets")
                ).scalar_one()
                == 0
            )
            assert (
                connection.execute(
                    text("SELECT capability FROM provider_connection_capabilities")
                ).scalar_one()
                == "llm"
            )

        command.downgrade(config, "20260811_0047")
        legacy_columns = {
            column["name"] for column in inspect(postgres_db).get_columns("model_providers")
        }
        assert "public_id" not in legacy_columns
        downgraded_agent_columns = {
            column["name"]
            for column in inspect(postgres_db).get_columns("agent_definitions")
        }
        assert "provider_variant_id" not in downgraded_agent_columns
        assert "voice_profile_public_id" not in downgraded_agent_columns
        with postgres_db.connect() as connection:
            assert (
                connection.execute(text("SELECT enabled FROM model_providers")).scalar_one() is True
            )
    finally:
        command.upgrade(config, "head")


def test_migration_refuses_ambiguous_legacy_organization_custody(postgres_db) -> None:
    config = _alembic_config()
    command.downgrade(config, "20260811_0047")
    _owner, _organization, second = _seed_owner_and_legacy(
        postgres_db,
        second_organization=True,
    )
    assert second is not None
    with pytest.raises(RuntimeError, match="exactly one active local organization"):
        command.upgrade(config, "20260813_0048")

    with postgres_db.begin() as connection:
        connection.execute(
            text("DELETE FROM organization_memberships WHERE organization_id = :id"),
            {"id": second["id"]},
        )
        connection.execute(
            text("DELETE FROM organizations WHERE id = :id"),
            {"id": second["id"]},
        )
    command.upgrade(config, "head")


def test_sqlalchemy_connection_store_is_single_org_scoped_ciphertext_authority(postgres_db) -> None:
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.provider_connections_db import SqlAlchemyProviderConnectionStore

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="sql-provider-owner@example.test", display_name="Owner")
    organization = identity.create_organization(
        name="SQL Provider Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    other = identity.create_organization(
        name="Other SQL Provider Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=other["id"],
        user_id=owner["id"],
        role="owner",
    )
    store = SqlAlchemyProviderConnectionStore(postgres_db)
    service = ProviderConnectionService(
        store,
        lookup_provider=lambda provider_id: _facts() if provider_id == "openai" else None,
        crypto=_crypto(),
    )
    created = service.create(
        organization_id=organization["id"],
        actor_user_id=owner["id"],
        actor_role="owner",
        request=_create(),
    )
    replaced = service.replace_credential(
        organization_id=organization["id"],
        actor_user_id=owner["id"],
        actor_role="owner",
        public_id=created.public_id,
        request=ProviderCredentialReplace(
            credential_schema_id="openai.api-key.v1",
            credential_schema_version=1,
            fields={"api_key": "sql-ciphertext-secret"},
            expected_version=created.version,
        ),
    )
    assert replaced.secret_present is True
    assert service.get(organization_id=other["id"], public_id=created.public_id) is None
    with postgres_db.connect() as connection:
        ciphertext = connection.execute(
            text("SELECT ciphertext FROM provider_connection_secrets")
        ).scalar_one()
        assert b"sql-ciphertext-secret" not in bytes(ciphertext)
        legacy = (
            connection.execute(
                text("SELECT base_url, api_key_env, enabled, status FROM model_providers")
            )
            .mappings()
            .one()
        )
        assert legacy["base_url"] == ""
        assert legacy["api_key_env"] == ""
        assert legacy["status"] == "disconnected"


def test_database_rejects_secret_envelopes_for_subscription_connections(postgres_db) -> None:
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.provider_connections_db import SqlAlchemyProviderConnectionStore

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(
        email="subscription-secret-guard@example.test", display_name="Owner"
    )
    organization = identity.create_organization(
        name="Subscription Secret Guard",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    service = ProviderConnectionService(
        SqlAlchemyProviderConnectionStore(postgres_db),
        lookup_provider=lambda provider_id: _facts() if provider_id == "openai" else None,
        crypto=_crypto(),
    )
    connection = service.create(
        organization_id=organization["id"],
        actor_user_id=owner["id"],
        actor_role="owner",
        request=_create(
            label="Codex subscription guard",
            connection_kind="subscription_runtime",
            auth_method_id="openai.codex",
            endpoint_profile_id=None,
            runtime_profile_id="openai.codex-v1",
        ),
    )

    with pytest.raises(IntegrityError, match="api or gateway"):
        with postgres_db.begin() as database:
            database.execute(
                text(
                    """
                    INSERT INTO provider_connection_secrets
                        (connection_id, credential_schema_id, credential_schema_version,
                         algorithm, key_version, nonce, ciphertext, version,
                         created_by_user_id, rotated_by_user_id, created_at, rotated_at)
                    SELECT id, 'openai.api-key.v1', 1, 'AES-256-GCM', 'v1',
                           :nonce, :ciphertext, 1, CAST(:actor AS uuid), CAST(:actor AS uuid),
                           now(), now()
                    FROM model_providers
                    WHERE public_id = :public_id
                    """
                ),
                {
                    "nonce": b"n" * 12,
                    "ciphertext": b"c" * 17,
                    "actor": owner["id"],
                    "public_id": connection.public_id,
                },
            )
