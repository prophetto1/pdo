from __future__ import annotations

from sqlalchemy import text

from tests.postgres_support import postgres_database_config, require_test_database_url


def _bootstrap_identity(engine):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    identity = SqlAlchemyIdentityStore(engine)
    user = identity.create_user(email="settings-authority@example.com", display_name="Settings")
    workspace = identity.create_organization(name="Settings WS", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Settings project",
    )
    chat_session = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Settings session",
        mode="scratch",
    )
    return user, workspace, chat_session


def test_user_appearance_settings_are_db_authority_without_read_side_effect(postgres_db):
    from app.stores.settings import SqlAlchemySettingsStore

    user, _workspace, _chat_session = _bootstrap_identity(postgres_db)
    store = SqlAlchemySettingsStore(postgres_db)

    defaults = store.get_appearance(user["id"])

    assert defaults["selected_theme"] == "night"
    assert defaults["app_shell_layout"] == "floating"
    with postgres_db.connect() as connection:
        count = connection.execute(text("select count(*) from user_appearance_settings")).scalar_one()
    assert count == 0

    saved = store.save_appearance(
        user["id"],
        {
            "selected_theme": "field",
            "fonts": {"body": "Alegreya"},
            "type_overrides": {"roles": {"agent": {"size": 15}}},
            "custom_themes": [{"id": "field"}],
            "app_shell_layout": "sidebar",
        },
    )

    assert saved["selected_theme"] == "field"
    assert saved["fonts"]["body"] == "Alegreya"
    assert saved["app_shell_layout"] == "sidebar"
    assert store.get_appearance(user["id"]) == saved


def test_room_and_router_settings_are_db_backed(postgres_db):
    from app.stores.factory import create_settings_store
    from app.stores.settings import SqlAlchemySettingsStore

    _user, workspace, chat_session = _bootstrap_identity(postgres_db)
    store = create_settings_store(postgres_database_config())

    assert isinstance(store, SqlAlchemySettingsStore)

    room = store.save_room(
        chat_session["id"],
        workspace["id"],
        {
            "title": "Launch room",
            "channels": ["general", "ops"],
            "history_limit": "recent",
            "custom_roles": [{"name": "reviewer"}],
        },
    )
    router = store.save_router(
        chat_session["id"],
        workspace["id"],
        {
            "max_agent_hops": 6,
            "default_mention": "operator",
            "rules_refresh_interval": 30,
        },
    )

    assert room["title"] == "Launch room"
    assert room["channels"] == ["general", "ops"]
    assert router["max_agent_hops"] == 6
    assert router["default_mention"] == "operator"


def test_settings_api_persists_user_appearance_without_settings_json(tmp_path):
    from fastapi.testclient import TestClient

    import conftest
    from app import main as app_module
    from app.stores.settings import SqlAlchemySettingsStore

    conftest.pdo_test_configure(tmp_path, session_token="settings-api-token")
    client = TestClient(app_module.app)
    try:
        response = client.patch(
            "/api/settings",
            headers=conftest.session_headers(),
            json={
                "selected_theme": "ember",
                "fonts": {"ui": "geist"},
                "app_shell_layout": "sidebar",
            },
        )
        loaded = client.get("/api/settings", headers=conftest.session_headers())
    finally:
        client.close()

    assert response.status_code == 200
    assert loaded.status_code == 200
    assert loaded.json()["selected_theme"] == "ember"
    assert loaded.json()["app_shell_layout"] == "sidebar"
    assert not (tmp_path / "settings.json").exists()

    session = app_module.app.state.identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
    stored = SqlAlchemySettingsStore(require_test_database_url()).get_appearance(session["user_id"])
    assert stored["selected_theme"] == "ember"
    assert stored["app_shell_layout"] == "sidebar"
