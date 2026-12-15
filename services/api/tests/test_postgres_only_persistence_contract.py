import pytest

from app.database import DatabaseConfigurationError, database_settings
from app.stores import factory
from tests.postgres_support import postgres_database_config


def test_database_settings_rejects_file_mode() -> None:
    with pytest.raises(DatabaseConfigurationError, match="file-backed product persistence"):
        database_settings({"database": {"mode": "file"}})


def test_database_settings_requires_postgres_url() -> None:
    with pytest.raises(DatabaseConfigurationError, match="database.mode=postgres requires"):
        database_settings({"database": {"mode": "postgres"}})


def test_product_store_factories_are_postgres_only(monkeypatch, tmp_path) -> None:
    config = postgres_database_config()
    created: list[tuple[str, str]] = []

    class RecordingStore:
        def __init__(self, url: str, **_kwargs):
            created.append((self.__class__.__name__, url))

    class RecordingMessageStore(RecordingStore):
        def __init__(self, url: str, **kwargs):
            self.agent_names = kwargs.get("agent_names")
            super().__init__(url, **kwargs)

    replacements = {
        "SqlAlchemyRuleStore": RecordingStore,
        "SqlAlchemyJobStore": RecordingStore,
        "SqlAlchemyLockedStore": RecordingStore,
        "SqlAlchemyModelProviderStore": RecordingStore,
        "SqlAlchemyHomeStartStore": RecordingStore,
        "SqlAlchemyRoutingDecisionStore": RecordingStore,
        "SqlAlchemyIdentityStore": RecordingStore,
        "SqlAlchemyKnowledgeBaseStore": RecordingStore,
        "SqlAlchemyLibraryStore": RecordingStore,
        "SqlAlchemyVisualManifestStore": RecordingStore,
        "SqlAlchemyPlatformVoiceConfigStore": RecordingStore,
        "SqlAlchemyMessageStore": RecordingMessageStore,
    }
    for name, replacement in replacements.items():
        monkeypatch.setattr(factory, name, replacement)

    factory.create_rule_store(config, str(tmp_path / "rules.json"))
    factory.create_job_store(config, str(tmp_path / "jobs.json"))
    factory.create_locked_store(config, str(tmp_path / "locked.json"))
    factory.create_model_provider_store(config, str(tmp_path / "model_providers.json"))
    factory.create_home_start_store(config, str(tmp_path / "home_start.json"))
    factory.create_routing_decision_store(config)
    factory.create_identity_store(config)
    factory.create_knowledge_base_store(config)
    factory.create_library_store(config)
    factory.create_visual_manifest_store(config)
    factory.create_platform_voice_config_store(config)
    factory.create_message_store(config, str(tmp_path / "pdo_log.jsonl"))

    assert created == [
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingStore", config["database"]["url"]),
        ("RecordingMessageStore", config["database"]["url"]),
    ]
