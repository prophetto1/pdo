from __future__ import annotations

import asyncio
import hashlib
import importlib
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

import conftest
from tests.postgres_support import require_test_database_url, set_alembic_database_url


pytestmark = pytest.mark.usefixtures("app_telemetry_directory")


def _make_client(*, client_host: str = "127.0.0.1"):
    from app import main as app_module

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    data_dir = Path(tmp.name) / "data"
    cfg = {
        "server": {
            "port": 8840,
            "data_dir": str(data_dir),
            "remote_agent_token": "remote-test-token",
        },
        "database": {"mode": "postgres", "url": require_test_database_url()},
        "frontend": {"dev_host": "127.0.0.1", "dev_port": 8800},
        "agents": {
            "codex": {
                "command": "codex",
                "cwd": ".",
                "color": "#111111",
                "label": "Codex",
                "transport": "pty",
            },
            "grok": {
                "command": "grok",
                "cwd": ".",
                "color": "#222222",
                "label": "Grok",
                "transport": "pty",
            },
        },
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(data_dir / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
    }
    app_module.configure(cfg, session_token="runtime-invocation-test")
    conftest.mint_test_session(app_module)
    return TestClient(app_module.app, client=(client_host, 55123)), tmp, app_module


def _settle_runtime_and_cleanup(app_module, tmp: tempfile.TemporaryDirectory) -> None:
    """Drain app-owned runtime work before removing its temporary directory."""
    try:
        asyncio.run(app_module._shutdown_provider_runtime())
    finally:
        tmp.cleanup()


def _register_attached_room(client: TestClient, repository: Path) -> dict:
    repository.mkdir(parents=True, exist_ok=True)
    registered = client.post(
        "/api/local-runtime/local-repositories",
        json={"path": str(repository.resolve())},
        headers=conftest.session_headers(),
    )
    assert registered.status_code == 201, registered.text
    return _open_attached_room(client, registered.json())


def _open_attached_room(client: TestClient, repository_summary: dict) -> dict:
    scope = conftest.board_scope_params()
    opened = client.post(
        f"/api/o/{scope['organization_public_id']}/projects/{scope['project_public_id']}"
        f"/local-repositories/{repository_summary['id']}/conversations",
        headers=conftest.session_headers(),
    )
    assert opened.status_code == 200, opened.text
    return {
        "repository": repository_summary,
        "conversation": opened.json()["conversation"],
    }


def _safe_options() -> dict:
    return {
        "continuity_status": "compatible",
        "actors": [
            {
                "actor_id": "agent-general-01",
                "slot": "general-01",
                "label": "General",
                "role": "worker",
                "continuity_status": "existing",
                "harnesses": [
                    {
                        "harness_profile_id": "codex",
                        "label": "Codex",
                        "available": True,
                        "blocked_code": None,
                        "blocked_reason": None,
                        "models": [
                            {
                                "model_profile_id": None,
                                "label": "Default",
                                "default": True,
                            }
                        ],
                    },
                    {
                        "harness_profile_id": "grok-build",
                        "label": "Grok Build",
                        "available": False,
                        "blocked_code": "continuity_adapter_unproven",
                        "blocked_reason": "Actor-scoped Grok Build continuity is not proven.",
                        "models": [],
                    },
                ],
            }
        ],
    }


def _validated_plan(repository: Path, *, runtime_session_id: str):
    return SimpleNamespace(
        actor_id="agent-general-01",
        actor_slot="general-01",
        actor_role="worker",
        harness_profile_id="codex",
        model_profile_id=None,
        provider_base="codex",
        provider_executable=Path("C:/tools/codex.cmd"),
        project_dir=repository.resolve(),
        provider_args=("-p", "agent-general", "-C", str(repository.resolve())),
        environment={
            "PDO_ACTOR_ID": "agent-general-01",
            "PDO_RUNTIME_SESSION_ID": runtime_session_id,
        },
    )


def test_generic_invocation_failure_is_scrubbed_server_error():
    from app.routes.home_start import _invocation_failure

    secret = r"C:\\client-work\\.pdo token=super-secret"
    failure = _invocation_failure(RuntimeError(secret))

    assert failure.status_code == 500
    assert failure.detail == {
        "code": "launch_failed",
        "message": "The runtime could not be launched.",
    }
    assert secret not in str(failure.detail)


def test_runtime_session_public_includes_safe_registration_deadline():
    from app.routes.home_start import _runtime_session_public

    public = _runtime_session_public(
        {
            "public_id": "rt_1234567890abcdef1234567890abcdef",
            "actor_id": "agent-general-01",
            "actor_slot": "general-01",
            "actor_role": "worker",
            "harness_profile_id": "codex",
            "model_profile_id": None,
            "status": "launching",
            "failure_code": None,
            "failure_detail": None,
            "created_at": None,
            "started_at": None,
            "stopped_at": None,
        },
        "prep_repository",
        registration_deadline_ms=30_000,
    )

    assert public["registration_deadline_ms"] == 30_000


def test_repository_invocation_discovery_runs_off_the_api_event_loop(
    monkeypatch,
    tmp_path,
):
    from app.routes.home_start import _load_invocation_options_off_loop

    event_loop_thread = threading.get_ident()
    worker_threads: list[int] = []

    def blocking_repository_adapter(repository_root: Path):
        assert repository_root == tmp_path
        worker_threads.append(threading.get_ident())
        return _safe_options()

    monkeypatch.setattr(
        "app.runtime_invocation.load_invocation_options",
        blocking_repository_adapter,
    )

    result = asyncio.run(_load_invocation_options_off_loop(tmp_path))

    assert result == _safe_options()
    assert worker_threads
    assert worker_threads[0] != event_loop_thread


def test_wrapper_pid_persistence_failure_stops_exact_started_runtime(monkeypatch):
    from app.routes.home_start import _record_wrapper_pid_or_compensate

    runtime_id = "rt_1234567890abcdef1234567890abcdef"
    stopped: list[str] = []

    class FailingStore:
        @staticmethod
        def record_wrapper_pid(requested_runtime_id: str, pid: int):
            assert requested_runtime_id == runtime_id
            assert pid == 22222
            raise RuntimeError("database write failed")

    monkeypatch.setattr(
        "app.launch.visible_agent_launcher.stop_governed_agent",
        lambda requested_runtime_id: stopped.append(requested_runtime_id),
    )

    with pytest.raises(RuntimeError, match="database write failed"):
        _record_wrapper_pid_or_compensate(
            FailingStore(),
            runtime_session_id=runtime_id,
            wrapper_pid=22222,
        )

    assert stopped == [runtime_id]


def test_registration_deadline_retains_lease_until_stopping_succeeds(monkeypatch):
    from app.routes.home_start import _expire_unregistered_runtime

    runtime_id = "rt_1234567890abcdef1234567890abcdef"
    events: list[tuple[str, str]] = []

    class Store:
        @staticmethod
        def mark_registration_stopping(requested_runtime_id: str):
            assert requested_runtime_id == runtime_id
            events.append(("stopping", requested_runtime_id))
            return {"status": "stopping"}

        @staticmethod
        def mark_stopped(requested_runtime_id: str):
            events.append(("released", requested_runtime_id))
            return {"status": "stopped"}

    monkeypatch.setattr(
        "app.launch.visible_agent_launcher.stop_governed_agent",
        lambda requested_runtime_id: events.append(("stopped", requested_runtime_id)),
    )

    assert _expire_unregistered_runtime(Store(), runtime_id) is True
    assert events == [("stopping", runtime_id), ("stopped", runtime_id), ("released", runtime_id)]


@pytest.mark.parametrize("stop_succeeds", [False, True])
def test_pid_persistence_compensation_releases_only_after_confirmed_stop(
    postgres_db, tmp_path, monkeypatch, stop_succeeds,
):
    from app.launch.visible_agent_launcher import RuntimeStopError

    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "compensation-room"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr("app.runtime_invocation.load_invocation_options", lambda root: _safe_options())
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda root, **kwargs: _validated_plan(repository, runtime_session_id=kwargs["runtime_session_id"]),
        )
        launched = []
        stopped = []

        def launch(**kwargs):
            launched.append(kwargs["runtime_session_id"])
            return {"accepted": True, "pid": 22222, "registration_deadline_ms": 30000}

        def stop(runtime_id):
            stopped.append(runtime_id)
            if not stop_succeeds:
                raise RuntimeStopError("Synthetic process did not stop")

        def failed_record(*args, **kwargs):
            raise RuntimeError("Synthetic PID persistence failure")

        store = app_module.app.state.runtime_invocation_store
        monkeypatch.setattr(store, "record_wrapper_pid", failed_record)
        monkeypatch.setattr("app.launch.visible_agent_launcher.start_governed_agent", launch)
        monkeypatch.setattr("app.launch.visible_agent_launcher.stop_governed_agent", stop)
        payload = {
            "organization_public_id": conftest.board_scope_params()["organization_public_id"],
            "project_public_id": conftest.board_scope_params()["project_public_id"],
            "session_hash": bound["conversation"]["id"],
            "actor_id": "agent-general-01", "harness_profile_id": "codex",
            "model_profile_id": None, "headless": True,
        }
        response = client.post("/api/local-runtime/room-invocations", json=payload, headers=conftest.session_headers())
        assert response.status_code == 500, response.text
        runtime = store.get_by_public_id(launched[0])
        assert stopped == [launched[0]]
        assert runtime["status"] == ("failed" if stop_succeeds else "stop_failed")
        retry = client.post("/api/local-runtime/room-invocations", json=payload, headers=conftest.session_headers())
        if stop_succeeds:
            assert retry.status_code == 500, retry.text
            assert len(launched) == 2
        else:
            assert runtime["failure_code"] == "runtime_process_unowned"
            assert runtime["stopped_at"] is None
            assert retry.status_code == 409, retry.text
            assert len(launched) == 1
    finally:
        client.close()
        _settle_runtime_and_cleanup(app_module, tmp)


def test_process_exit_transition_releases_every_owned_active_state():
    from app.stores.runtime_invocations_db import _process_exit_transition

    assert _process_exit_transition("launching") == (
        "failed",
        "runtime_exited_before_registration",
        "The runtime process exited before registration completed.",
    )
    assert _process_exit_transition("online") == (
        "failed",
        "runtime_exited",
        "The runtime process exited unexpectedly.",
    )
    assert _process_exit_transition("stopping") == ("stopped", None, None)
    assert _process_exit_transition("stop_failed") == ("stopped", None, None)
    assert _process_exit_transition("failed") is None
    assert _process_exit_transition("stopped") is None


def test_process_unowned_transition_retains_lease_and_is_idempotent():
    from app.stores.runtime_invocations_db import _process_unowned_transition

    expected = (
        "stop_failed",
        "runtime_process_unowned",
        "This API process no longer owns the runtime process handle; "
        "the actor lease is retained until process exit is confirmed.",
    )
    for active in ("launching", "online", "stopping", "stop_failed"):
        assert _process_unowned_transition(active) == expected
    assert _process_unowned_transition("failed") is None
    assert _process_unowned_transition("stopped") is None


@pytest.mark.parametrize("finish", ["deadline", "process_exit"])
def test_finished_wrapper_releases_only_its_own_registration(monkeypatch, finish):
    from app.routes import home_start
    from app.runtime.registry import RuntimeRegistry

    registry = RuntimeRegistry()
    actor = "reviewer"
    old_id, new_id = "rt_old", "rt_new"
    org = "org-a"
    registry.seed({actor: {"label": "Reviewer"}}, governed=True)

    def register(org_id, runtime_id):
        registry.register(
            actor, organization_id=org_id, project_id="project", actor_id=actor,
            runtime_session_id=runtime_id, singleton=True,
        )

    register(org, old_id)
    register("org-b", "rt_other")
    monkeypatch.setattr(home_start.runtime_context, "registry", registry)
    monkeypatch.setattr("app.launch.visible_agent_launcher.stop_governed_agent", lambda _id: None)
    row = {"status": "stopped", "public_id": old_id, "actor_id": actor, "organization_id": org}
    store = SimpleNamespace(
        mark_registration_stopping=lambda _id: None, mark_stopped=lambda _id: row,
        mark_process_exited=lambda _id, _rc: row,
    )

    if finish == "deadline":
        assert home_start._expire_unregistered_runtime(store, old_id)
    else:
        assert home_start._reconcile_runtime_process_exit(store, old_id, 1)
    assert registry.get_instance(actor, organization_id=org) is None
    register(org, new_id)
    assert home_start._reconcile_runtime_process_exit(store, old_id, 0)
    assert registry.get_instance(actor, organization_id=org)["runtime_session_id"] == new_id
    assert registry.get_instance(actor, organization_id="org-b")["runtime_session_id"] == "rt_other"


def test_process_monitor_callback_reconciles_exact_runtime():
    from app.routes.home_start import _reconcile_runtime_process_exit

    runtime_id = "rt_1234567890abcdef1234567890abcdef"
    calls: list[tuple[str, int | None]] = []

    class Store:
        @staticmethod
        def mark_process_exited(requested_runtime_id: str, returncode: int | None):
            calls.append((requested_runtime_id, returncode))
            return {"status": "failed"}

    assert _reconcile_runtime_process_exit(Store(), runtime_id, 17) is True
    assert calls == [(runtime_id, 17)]


def test_api_restart_reconciliation_preserves_only_current_process_handles(monkeypatch):
    from app import main

    calls: list[set[str]] = []

    class Store:
        @staticmethod
        def reconcile_unowned_active(owned_runtime_ids: set[str]):
            calls.append(set(owned_runtime_ids))
            return ["rt_orphaned"]

    monkeypatch.setattr(
        "app.launch.visible_agent_launcher.owned_governed_runtime_ids",
        lambda: {"rt_owned"},
        raising=False,
    )

    assert main._reconcile_runtime_sessions_after_api_start(Store()) == ["rt_orphaned"]
    assert calls == [{"rt_owned"}]


def test_unowned_stop_retains_lease_without_restoring_online_status():
    from app.routes.home_start import _mark_runtime_process_unowned
    from app.stores.runtime_invocations_db import ACTIVE_STATUSES

    calls: list[str] = []

    class Store:
        @staticmethod
        def mark_process_unowned(runtime_session_id: str):
            calls.append(runtime_session_id)
            return {
                "public_id": runtime_session_id,
                "status": "stop_failed",
                "failure_code": "runtime_process_unowned",
            }

        @staticmethod
        def restore_status(*_args, **_kwargs):
            raise AssertionError("an unowned runtime must never be restored online")

    row = _mark_runtime_process_unowned(Store(), "rt_orphaned")
    assert row["status"] == "stop_failed"
    assert row["failure_code"] == "runtime_process_unowned"
    assert row["status"] in ACTIVE_STATUSES
    assert calls == ["rt_orphaned"]


def test_clean_deregister_can_terminalize_a_prior_stop_failure():
    from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore

    captured: dict = {}
    store = object.__new__(SqlAlchemyRuntimeInvocationStore)

    def fake_transition(public_id: str, *, allowed: set[str], status: str, **values):
        captured.update(
            public_id=public_id,
            allowed=set(allowed),
            status=status,
            values=values,
        )
        return {"public_id": public_id, "status": status}

    store._transition = fake_transition
    assert store.mark_stopped("rt_stop_failed")["status"] == "stopped"
    assert "stop_failed" in captured["allowed"]
    assert "stopped" in captured["allowed"]


def test_stop_treats_failed_and_stopped_rows_as_terminal():
    from app.routes.home_start import _is_terminal_runtime_status

    assert _is_terminal_runtime_status("failed")
    assert _is_terminal_runtime_status("stopped")
    for active in ("resolving", "launching", "online", "stopping", "stop_failed"):
        assert not _is_terminal_runtime_status(active)


def test_server_owned_provider_runtime_binds_exact_plan_and_stops_cleanly(
    postgres_db,
    tmp_path,
):
    from app.pdo_repository import provision_agent_bundle
    from app.provider_connections import ProviderConnection
    from app.provider_resolution import (
        CredentialBrokerAuthorizationToken,
        ResolvedLlmExecutionPlan,
    )
    from app.provider_verification import ReadinessContext, TrustedVerificationResult
    from app.schemas.provider_connections import LlmTarget, target_fingerprint

    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "provider-runtime-room"
        repository.mkdir(parents=True)
        scope_params = conftest.board_scope_params()
        organization_public_id = scope_params["organization_public_id"]
        project_public_id = scope_params["project_public_id"]
        identity_store = app_module.app.state.identity_store
        session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
        user_id = str(session["user_id"])
        organization_id = str(
            identity_store.get_organization_by_public_id(organization_public_id)["id"]
        )
        project = identity_store.get_project_by_public_id(
            organization_id=organization_id,
            project_public_id=project_public_id,
        )
        assert project is not None
        project_id = str(project["id"])
        actor_id = "agent-provider-chat"
        connection_public_id = "pc_0123456789abcdef0123456789abcdef"
        provision_agent_bundle(
            repository,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            agent_id=actor_id,
            name="provider-chat",
            label="Provider Chat",
            description="Server-owned runtime fixture",
            provider="openai",
            model="gpt-5",
            variant_id="low",
            connection_id=connection_public_id,
            connection_kind="api",
            harness_id="provider-chat",
            cli_base="provider-runtime",
            launch_profile_id="agent.provider-runtime",
            transport="console",
            lifecycle_state="published",
            instruction_text="Use the exact persisted provider binding.",
        )

        target = LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
        fingerprint = target_fingerprint(target)
        now = datetime.now(UTC)
        connection = app_module.app.state.provider_connection_store.create(
            ProviderConnection(
                internal_id=None,
                public_id=connection_public_id,
                organization_id=organization_id,
                label="Provider Runtime Fixture",
                provider_id="openai",
                connection_kind="api",
                auth_method_id="openai.api-key",
                capabilities=frozenset({"llm"}),
                endpoint_profile_id="openai.official",
                runtime_profile_id=None,
                enabled=True,
                status="connected",
                last_error_code=None,
                credential_expires_at=None,
                version=3,
                created_by_user_id=user_id,
                updated_by_user_id=user_id,
                created_at=now,
                updated_at=now,
                secret_present=False,
            )
        )
        readiness = app_module.app.state.provider_verification_service.record(
            TrustedVerificationResult.create(
                context=ReadinessContext(
                    organization_id=organization_id,
                    connection_public_id=connection.public_id,
                    connection_version=connection.version,
                    capability="llm",
                    target=target,
                    cataloged=True,
                    packaged=True,
                    connected=True,
                    target_enabled=True,
                    catalog_composition_revision="catalog-runtime-fixture-v1",
                    descriptor_revision="descriptor-runtime-fixture-v1",
                    adapter_id="opencode.http.openai",
                    adapter_hash="a" * 64,
                    runtime_revision="provider-runtime-fixture-v1",
                    policy_revision="policy-runtime-fixture-v1",
                ),
                verification_kind="runtime",
                passed=True,
                prerequisites={
                    "cataloged": True,
                    "packaged": True,
                    "connected": True,
                    "target_enabled": True,
                },
                metrics={"stream_chunk_count": 2},
                safe_error_code=None,
                verifier_version="provider-runtime-room-fixture-v1",
                actor_user_id=user_id,
            )
        )
        assert readiness.runtime_verification_public_id is not None
        plan = ResolvedLlmExecutionPlan(
            organization_id=organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            target=target,
            target_fingerprint=fingerprint,
            catalog_composition_revision="catalog-runtime-fixture-v1",
            descriptor_revision="descriptor-runtime-fixture-v1",
            adapter_id="opencode.http.openai",
            adapter_hash="a" * 64,
            runtime_revision="provider-runtime-fixture-v1",
            runtime_profile_id=None,
            endpoint_profile_id="openai.official",
            auth_kind="api",
            readiness_verification_public_id=readiness.runtime_verification_public_id,
            purpose="agent.launch",
            harness_id="provider-chat",
            credential_authorization=CredentialBrokerAuthorizationToken("fixture"),
        )

        class Resolver:
            def __init__(self):
                self.calls = []

            def resolve_llm(self, context, request):
                self.calls.append((context, request))
                return plan

        class Runner:
            def __init__(self, runtime):
                self.runtime_session_id = runtime["public_id"]
                self.deliveries = []
                self.shutdown_count = 0

            async def handle_delivery(self, delivery):
                self.deliveries.append(delivery)
                return True

            async def shutdown(self):
                self.shutdown_count += 1

        resolver = Resolver()
        runners = []

        def runner_factory(*, runtime, attachment, board_scope):
            assert attachment["repository_root"] == str(repository.resolve())
            assert board_scope.organization_id == organization_id
            assert board_scope.project_id == project_id
            runner = Runner(runtime)
            runners.append(runner)
            return runner

        app_module.app.state.provider_connection_resolver = resolver
        app_module.app.state.provider_chat_runtime_available = True
        app_module.app.state.provider_chat_runner_factory = runner_factory
        bound = _register_attached_room(client, repository)

        payload = {
            "organization_public_id": organization_public_id,
            "project_public_id": project_public_id,
            "session_hash": bound["conversation"]["id"],
            "actor_id": actor_id,
            "harness_profile_id": "provider-chat",
            "model_profile_id": None,
            "headless": True,
        }
        started = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert started.status_code == 202, started.text
        body = started.json()
        assert body["status"] == "online"
        assert body["harness_profile_id"] == "provider-chat"
        assert body["actor_id"] == actor_id
        assert body["active_runtime_binding"] == {
            "provider": "openai",
            "model": "gpt-5",
            "variant_id": "low",
            "target_fingerprint": fingerprint,
        }
        assert "connection" not in started.text.casefold()
        assert "adapter" not in started.text.casefold()
        assert len(resolver.calls) == 3
        assert [call[0].purpose for call in resolver.calls] == [
            "agent.reconcile",
            "agent.reconcile",
            "agent.launch",
        ]
        assert len(runners) == 1

        runtime_id = body["runtime_session_id"]
        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)
        assert persisted["provider_base"] == "provider-runtime"
        assert persisted["provider_connection_version"] == 3
        assert persisted["provider_id"] == "openai"
        assert persisted["provider_model_id"] == "gpt-5"
        assert persisted["provider_variant_id"] == "low"
        assert persisted["provider_adapter_id"] == "opencode.http.openai"
        assert persisted["provider_adapter_hash"] == "a" * 64
        assert persisted["provider_auth_kind"] == "api"
        assert persisted["runtime_instance_name"] == actor_id

        queue = app_module.app.state.agent_queue_store
        live_delivery = queue.enqueue(
            organization_id=organization_id,
            chat_session_id=persisted["chat_session_id"],
            agent_name=actor_id,
            payload={"sender": "operator", "text": "hello"},
        )
        hub = app_module.app.state.agent_room_hub
        assert live_delivery["status"] == "pending"
        persisted_delivery = queue.get_delivery_for_runtime(live_delivery["id"], persisted)
        assert persisted_delivery is not None
        assert persisted_delivery["payload"] == live_delivery["payload"]
        assert asyncio.run(hub.dispatch({**live_delivery, "payload": {}})) is True
        assert runners[0].deliveries == [persisted_delivery]
        assert queue.get_delivery_for_runtime(live_delivery["id"], persisted)["status"] == "delivered"

        stopped = client.post(
            f"/api/local-runtime/room-invocations/{runtime_id}/stop",
            json={
                "organization_public_id": organization_public_id,
                "project_public_id": project_public_id,
                "session_hash": bound["conversation"]["id"],
            },
            headers=conftest.session_headers(),
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["status"] == "stopped"
        assert runners[0].shutdown_count == 1
        assert asyncio.run(
            app_module.app.state.agent_room_hub.server_owned_runtime_ids()
        ) == ()
    finally:
        client.close()
        # Stop every app-owned background service (voice sessions, room hub
        # runners, provider execution) before deleting the temporary data
        # directory. The TestClient is deliberately never used as a context
        # manager (conftest skips lifespan), so the FastAPI shutdown event
        # never fires on its own; without this settle, the periodic OTel
        # metric exporter and other data-dir writers can materialize a file
        # between rmtree's entry scan and the final rmdir of `data`, making
        # cleanup fail with OSError [Errno 39] on Linux CI.
        _settle_runtime_and_cleanup(app_module, tmp)


def test_invocation_routes_require_local_runtime_session(postgres_db):
    client, tmp, _app_module = _make_client(client_host="203.0.113.10")
    try:
        scope = conftest.board_scope_params()
        response = client.get(
            "/api/local-runtime/room-invocation-options",
            params=scope,
            headers=conftest.session_headers(),
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "host actions require the signed-in local runtime on loopback"
    finally:
        client.close()
        tmp.cleanup()


def test_options_require_exact_attached_room_and_never_disclose_host_launch_data(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        bound = _register_attached_room(client, tmp_path / "client-work")
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        params = {
            "organization_public_id": conftest.board_scope_params()["organization_public_id"],
            "project_public_id": conftest.board_scope_params()["project_public_id"],
            "session_hash": bound["conversation"]["id"],
        }
        response = client.get(
            "/api/local-runtime/room-invocation-options",
            params=params,
            headers=conftest.session_headers(),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["repository"] == {
            "id": bound["repository"]["id"],
            "name": "client-work",
            "continuity_status": "compatible",
        }
        assert body["actors"][0]["actor_id"] == "agent-general-01"
        serialized = response.text
        assert str((tmp_path / "client-work").resolve()) not in serialized
        for forbidden in ("executable", "arguments", "environment", "memoryDb", "memory_db"):
            assert forbidden not in serialized

        no_attachment = app_module.app.state.identity_store.create_chat_session(
            organization_id=app_module.app.state.identity_store.get_organization_by_public_id(
                conftest.board_scope_params()["organization_public_id"]
            )["id"],
            created_by_user_id=app_module.app.state.identity_store.validate_session(
                conftest.TEST_SESSION_TOKEN
            )["user_id"],
            project_id=app_module.app.state.identity_store.get_project_by_public_id(
                organization_id=app_module.app.state.identity_store.get_organization_by_public_id(
                    conftest.board_scope_params()["organization_public_id"]
                )["id"],
                project_public_id=conftest.board_scope_params()["project_public_id"],
            )["id"],
            title="Scratch",
            mode="scratch",
        )
        denied = client.get(
            "/api/local-runtime/room-invocation-options",
            params={
                "organization_public_id": params["organization_public_id"],
                "project_public_id": params["project_public_id"],
                "session_hash": no_attachment["session_hash"],
            },
            headers=conftest.session_headers(),
        )
        assert denied.status_code == 404
        assert denied.json()["detail"]["code"] == "room_or_attachment_not_found"
    finally:
        client.close()
        tmp.cleanup()


def test_invoke_persists_launching_session_passes_separate_ids_and_rejects_extra_fields(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )

        captured = {}

        def fake_resolve(repository_root, **kwargs):
            captured["resolve"] = {"repository_root": repository_root, **kwargs}
            return _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            )

        def fake_launch(**kwargs):
            captured["launch"] = kwargs
            before_spawn = app_module.app.state.runtime_invocation_store.get_by_public_id(
                kwargs["runtime_session_id"]
            )
            assert before_spawn["status"] == "launching"
            assert before_spawn["wrapper_pid"] is None
            return {"accepted": True, "pid": 22222, "registration_deadline_ms": 30000}

        monkeypatch.setattr("app.runtime_invocation.resolve_adapter_launch_plan", fake_resolve)
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            fake_launch,
        )
        payload = {
            "organization_public_id": conftest.board_scope_params()["organization_public_id"],
            "project_public_id": conftest.board_scope_params()["project_public_id"],
            "session_hash": bound["conversation"]["id"],
            "actor_id": "agent-general-01",
            "harness_profile_id": "codex",
            "model_profile_id": None,
            "headless": True,
        }
        response = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["runtime_session_id"].startswith("rt_")
        assert body["repository_id"] == bound["repository"]["id"]
        assert body["actor_id"] == "agent-general-01"
        assert body["harness_profile_id"] == "codex"
        assert body["model_profile_id"] is None
        assert body["status"] == "launching"
        assert body["registration_deadline_ms"] == 30000
        assert captured["resolve"]["runtime_session_id"] == body["runtime_session_id"]
        assert captured["resolve"]["project_public_id"] == payload["project_public_id"]
        assert captured["launch"]["runtime_session_id"] == body["runtime_session_id"]
        assert captured["launch"]["project_public_id"] == payload["project_public_id"]
        assert captured["launch"]["actor_id"] == "agent-general-01"
        assert captured["launch"]["harness_profile_id"] == "codex"
        assert captured["launch"]["provider_executable"] == Path("C:/tools/codex.cmd")
        assert captured["launch"]["project_dir"] == repository.resolve()
        raw_connection_token = captured["launch"]["adapter_env"][
            "PDO_RUNTIME_CONNECTION_TOKEN"
        ]
        assert raw_connection_token
        assert raw_connection_token not in response.text

        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(
            body["runtime_session_id"]
        )
        assert persisted["status"] == "launching"
        assert persisted["actor_id"] == "agent-general-01"
        assert persisted["harness_profile_id"] == "codex"
        assert persisted["wrapper_pid"] == 22222
        assert "_connection_token" not in persisted
        with postgres_db.connect() as connection:
            stored_row = connection.execute(
                text(
                    "SELECT * FROM agent_runtime_sessions "
                    "WHERE public_id = :runtime_session_id"
                ),
                {"runtime_session_id": body["runtime_session_id"]},
            ).mappings().one()
        assert stored_row["connection_token_hash"] == hashlib.sha256(
            raw_connection_token.encode("utf-8")
        ).hexdigest()
        assert "connection_token" not in stored_row
        assert all(
            raw_connection_token not in str(value)
            for value in stored_row.values()
            if value is not None
        )

        extra = client.post(
            "/api/local-runtime/room-invocations",
            json={**payload, "repository_path": str(repository)},
            headers=conftest.session_headers(),
        )
        assert extra.status_code == 422
    finally:
        client.close()
        tmp.cleanup()


def test_live_connection_migration_refuses_legacy_active_runtime(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    alembic_cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / "migrations"),
    )
    url = os.environ["PDO_TEST_DATABASE_URL"]
    set_alembic_database_url(alembic_cfg, url)
    monkeypatch.setenv("PDO_DATABASE_URL", url)
    monkeypatch.setenv("PDO_MIGRATION_DATABASE_URL", url)
    runtime_id = ""
    try:
        repository = tmp_path / "migration-active-runtime"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            lambda **kwargs: {
                "accepted": True,
                "pid": 22222,
                "registration_deadline_ms": 30_000,
            },
        )
        response = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": conftest.board_scope_params()[
                    "organization_public_id"
                ],
                "project_public_id": conftest.board_scope_params()["project_public_id"],
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )
        assert response.status_code == 202, response.text
        runtime_id = response.json()["runtime_session_id"]
        client.close()

        command.downgrade(alembic_cfg, "20260807_0040")
        with pytest.raises(
            RuntimeError,
            match="stop active agent runtimes first",
        ):
            command.upgrade(alembic_cfg, "20260808_0041")
        with postgres_db.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM pdo_alembic_version")
            ).scalar_one() == "20260807_0040"
    finally:
        if runtime_id:
            with postgres_db.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE agent_runtime_sessions "
                        "SET status = 'stopped', stopped_at = now() "
                        "WHERE public_id = :runtime_id"
                    ),
                    {"runtime_id": runtime_id},
                )
        command.upgrade(alembic_cfg, "head")
        client.close()
        tmp.cleanup()


def test_launch_failure_returns_scrubbed_500_and_persists_scrubbed_detail(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        secret = r"C:\\client-work\\.pdo token=super-secret"
        captured = {}

        def fail_launch(**kwargs):
            captured["runtime_session_id"] = kwargs["runtime_session_id"]
            raise RuntimeError(secret)

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            fail_launch,
        )

        response = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": conftest.board_scope_params()["organization_public_id"],
                "project_public_id": conftest.board_scope_params()["project_public_id"],
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )

        assert response.status_code == 500, response.text
        assert response.json()["detail"] == {
            "code": "launch_failed",
            "message": "The runtime could not be launched.",
        }
        assert secret not in response.text
        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(
            captured["runtime_session_id"]
        )
        assert persisted["status"] == "failed"
        assert persisted["failure_code"] == "launch_failed"
        assert persisted["failure_detail"] == "The runtime could not be launched."
        assert secret not in str(persisted)
    finally:
        client.close()
        tmp.cleanup()


def test_pid_persist_failure_stops_started_runtime_and_terminalizes_row(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        captured = {}

        def fake_launch(**kwargs):
            captured["runtime_session_id"] = kwargs["runtime_session_id"]
            return {
                "accepted": True,
                "pid": 45555,
                "registration_deadline_ms": 30000,
            }

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            fake_launch,
        )
        stopped = []
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.stop_governed_agent",
            lambda runtime_id: stopped.append(runtime_id),
        )

        def fail_pid_write(runtime_id, wrapper_pid):
            assert runtime_id == captured["runtime_session_id"]
            assert wrapper_pid == 45555
            raise RuntimeError("database write failed token=super-secret")

        monkeypatch.setattr(
            app_module.app.state.runtime_invocation_store,
            "record_wrapper_pid",
            fail_pid_write,
        )
        response = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": conftest.board_scope_params()["organization_public_id"],
                "project_public_id": conftest.board_scope_params()["project_public_id"],
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )

        runtime_id = captured["runtime_session_id"]
        assert response.status_code == 500, response.text
        assert response.json()["detail"]["code"] == "launch_failed"
        assert "super-secret" not in response.text
        assert stopped == [runtime_id]
        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)
        assert persisted["status"] == "failed"
        assert persisted["failure_code"] == "launch_failed"
    finally:
        client.close()
        tmp.cleanup()


def test_active_actor_lease_conflicts_across_projects_without_disclosing_other_scope(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        first_repo = tmp_path / "first"
        first = _register_attached_room(client, first_repo)
        second = _open_attached_room(client, first["repository"])
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                Path(repository_root),
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            lambda **kwargs: {
                "accepted": True,
                "pid": 22222,
                "registration_deadline_ms": 30000,
            },
        )
        workspace = conftest.board_scope_params()["organization_public_id"]
        project = conftest.board_scope_params()["project_public_id"]
        first_response = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": first["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )
        assert first_response.status_code == 202

        second_response = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": second["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )
        assert second_response.status_code == 409
        assert second_response.json()["detail"]["code"] == "actor_runtime_active"

        identity_store = app_module.app.state.identity_store
        organization = identity_store.get_organization_by_public_id(workspace)
        session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
        assert organization is not None
        assert session is not None
        stored_target_project = identity_store.create_project(
            organization_id=organization["id"],
            created_by_user_id=session["user_id"],
            name="Independent Runtime Project",
        )
        target_project = {"id": stored_target_project["project_public_id"]}
        third_repo = tmp_path / "third-project"
        third_repo.mkdir(parents=True)
        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(third_repo.resolve())},
            headers=conftest.session_headers(),
        )
        assert registered.status_code == 201, registered.text
        opened = client.post(
            f"/api/o/{workspace}/projects/{target_project['id']}"
            f"/local-repositories/{registered.json()['id']}/conversations",
            headers=conftest.session_headers(),
        )
        assert opened.status_code == 200, opened.text
        third = {"conversation": opened.json()["conversation"]}

        cross_project_response = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": workspace,
                "project_public_id": target_project["id"],
                "session_hash": third["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )
        assert cross_project_response.status_code == 409, cross_project_response.text
        assert cross_project_response.json()["detail"] == {
            "code": "actor_runtime_active",
            "message": "This actor already has an active runtime. Stop it before starting another.",
        }
        assert first["conversation"]["id"] not in cross_project_response.text
    finally:
        client.close()
        tmp.cleanup()


def test_process_exit_terminalizes_runtime_and_releases_actor_lease(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        launches = {}

        def fake_launch(**kwargs):
            launches[kwargs["runtime_session_id"]] = kwargs
            return {
                "accepted": True,
                "pid": 45555,
                "registration_deadline_ms": 30000,
            }

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            fake_launch,
        )
        workspace = conftest.board_scope_params()["organization_public_id"]
        project = conftest.board_scope_params()["project_public_id"]
        payload = {
            "organization_public_id": workspace,
            "project_public_id": project,
            "session_hash": bound["conversation"]["id"],
            "actor_id": "agent-general-01",
            "harness_profile_id": "codex",
            "model_profile_id": None,
            "headless": True,
        }
        launched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert launched.status_code == 202, launched.text
        runtime_id = launched.json()["runtime_session_id"]

        room = {
            key: payload[key] for key in ("organization_public_id", "project_public_id", "session_hash")
        }

        def register(invocation_id):
            token = launches[invocation_id]["adapter_env"]["PDO_RUNTIME_CONNECTION_TOKEN"]
            return client.post(
                "/api/register",
                json={
                    **room,
                    "base": "codex",
                    "kind": "cli",
                    "singleton": True,
                    "actor_id": payload["actor_id"],
                    "harness_profile_id": "codex",
                    "runtime_session_id": invocation_id,
                    "repository_public_id": bound["repository"]["id"],
                },
                headers={"Authorization": f"Bearer {token}"},
            )

        # HTTP registration reserves the actor before its first room socket opens.
        registered = register(runtime_id)
        assert registered.status_code == 200, registered.text
        launches[runtime_id]["on_exit"](runtime_id, 17)

        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)
        assert persisted["status"] == "failed"
        assert persisted["failure_code"] == "runtime_exited_before_registration"

        relaunched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert relaunched.status_code == 202, relaunched.text
        replacement_id = relaunched.json()["runtime_session_id"]
        assert replacement_id != runtime_id
        replacement = register(replacement_id)
        assert replacement.status_code == 200, replacement.text

        launches[runtime_id]["on_exit"](runtime_id, 17)
        repeated = client.post(
            f"/api/local-runtime/room-invocations/{runtime_id}/stop",
            json=room, headers=conftest.session_headers(),
        )
        assert repeated.status_code == 200, repeated.text
        assert app_module.registry.is_registered(
            payload["actor_id"],
            organization_id=persisted["organization_id"],
            runtime_session_id=replacement_id,
        )
        replacement_token = launches[replacement_id]["adapter_env"]["PDO_RUNTIME_CONNECTION_TOKEN"]
        with client.websocket_connect(
            f"/ws/agents?runtime_session_id={replacement_id}",
            headers={"Authorization": f"Bearer {replacement_token}"},
            subprotocols=["pdo.agent-room.v1"],
        ) as replacement_socket:
            ready = replacement_socket.receive_json()
            assert ready["type"] == "runtime.ready"
            assert ready["runtime_session_id"] == replacement_id
    finally:
        client.close()
        tmp.cleanup()


def test_registration_timeout_stops_process_before_releasing_actor_lease(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        deadline_callbacks = {}

        def fake_launch(**kwargs):
            deadline_callbacks[kwargs["runtime_session_id"]] = kwargs["on_registration_deadline"]
            return {
                "accepted": True,
                "pid": 45555,
                "registration_deadline_ms": 30000,
            }

        stopped = []
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            fake_launch,
        )
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.stop_governed_agent",
            lambda runtime_id: stopped.append(runtime_id),
        )
        workspace = conftest.board_scope_params()["organization_public_id"]
        project = conftest.board_scope_params()["project_public_id"]
        payload = {
            "organization_public_id": workspace,
            "project_public_id": project,
            "session_hash": bound["conversation"]["id"],
            "actor_id": "agent-general-01",
            "harness_profile_id": "codex",
            "model_profile_id": None,
            "headless": True,
        }
        launched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert launched.status_code == 202, launched.text
        runtime_id = launched.json()["runtime_session_id"]

        assert deadline_callbacks[runtime_id](runtime_id) is True

        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)
        assert persisted["status"] == "stopped"
        assert persisted["failure_code"] is None
        assert stopped == [runtime_id]

        relaunched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert relaunched.status_code == 202, relaunched.text
        assert relaunched.json()["runtime_session_id"] != runtime_id
    finally:
        client.close()
        tmp.cleanup()


def test_api_restart_retains_unowned_actor_lease_until_confirmed_exit(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            lambda **kwargs: {
                "accepted": True,
                "pid": 45555,
                "registration_deadline_ms": 30000,
            },
        )
        workspace = conftest.board_scope_params()["organization_public_id"]
        project = conftest.board_scope_params()["project_public_id"]
        payload = {
            "organization_public_id": workspace,
            "project_public_id": project,
            "session_hash": bound["conversation"]["id"],
            "actor_id": "agent-general-01",
            "harness_profile_id": "codex",
            "model_profile_id": None,
            "headless": True,
        }
        launched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert launched.status_code == 202, launched.text
        runtime_id = launched.json()["runtime_session_id"]

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.owned_governed_runtime_ids",
            lambda: set(),
            raising=False,
        )
        assert app_module._reconcile_runtime_sessions_after_api_start(
            app_module.app.state.runtime_invocation_store
        ) == [runtime_id]

        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)
        assert persisted["status"] == "stop_failed"
        assert persisted["failure_code"] == "api_restarted"
        assert persisted["stopped_at"] is None

        stopped_after_restart = client.post(
            f"/api/local-runtime/room-invocations/{runtime_id}/stop",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": bound["conversation"]["id"],
            },
            headers=conftest.session_headers(),
        )
        assert stopped_after_restart.status_code == 409, stopped_after_restart.text
        assert stopped_after_restart.json()["detail"]["code"] == "runtime_process_unowned"

        relaunched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert relaunched.status_code == 409, relaunched.text
        assert relaunched.json()["detail"]["code"] == "actor_runtime_active"
        app_module.app.state.runtime_invocation_store.mark_process_exited(runtime_id, 0)
        confirmed_retry = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        )
        assert confirmed_retry.status_code == 202, confirmed_retry.text
    finally:
        client.close()
        tmp.cleanup()


def test_exact_runtime_registration_transitions_online_and_stop_is_room_owned(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        launch_capture = {}

        def _capture_launch(**kwargs):
            launch_capture.update(kwargs)
            return {
                "accepted": True,
                "pid": 33333,
                "registration_deadline_ms": 30000,
            }

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            _capture_launch,
        )
        workspace = conftest.board_scope_params()["organization_public_id"]
        project = conftest.board_scope_params()["project_public_id"]
        payload = {
            "organization_public_id": workspace,
            "project_public_id": project,
            "session_hash": bound["conversation"]["id"],
            "actor_id": "agent-general-01",
            "harness_profile_id": "codex",
            "model_profile_id": None,
            "headless": True,
        }
        launched = client.post(
            "/api/local-runtime/room-invocations",
            json=payload,
            headers=conftest.session_headers(),
        ).json()
        runtime_id = launched["runtime_session_id"]
        connection_token = launch_capture["adapter_env"]["PDO_RUNTIME_CONNECTION_TOKEN"]

        mismatched = client.post(
            "/api/register",
            json={
                "base": "codex",
                "kind": "cli",
                "singleton": True,
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-maintainer-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "runtime_session_id": runtime_id,
                "repository_public_id": bound["repository"]["id"],
            },
            headers={"Authorization": f"Bearer {connection_token}"},
        )
        assert mismatched.status_code == 409, mismatched.text
        assert not app_module.registry.is_registered("agent-maintainer-01")
        assert (
            app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)["status"]
            == "launching"
        )

        registered = client.post(
            "/api/register",
            json={
                "base": "codex",
                "kind": "cli",
                "singleton": True,
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "runtime_session_id": runtime_id,
                "repository_public_id": bound["repository"]["id"],
            },
            headers={"Authorization": f"Bearer {connection_token}"},
        )
        assert registered.status_code == 200, registered.text
        assert registered.json()["name"] == "agent-general-01"
        assert (
            app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)["status"]
            == "launching"
        )

        with client.websocket_connect(
            f"/ws/agents?runtime_session_id={runtime_id}",
            headers={"Authorization": f"Bearer {connection_token}"},
            subprotocols=["pdo.agent-room.v1"],
        ) as runtime_socket:
            ready = runtime_socket.receive_json()
            assert ready["type"] == "runtime.ready"
            assert ready["runtime_session_id"] == runtime_id
            assert (
                app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)[
                    "status"
                ]
                == "online"
            )

        assert (
            app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)["status"]
            == "reconnecting"
        )

        wrong_room = client.post(
            f"/api/local-runtime/room-invocations/{runtime_id}/stop",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": "not-the-room",
            },
            headers=conftest.session_headers(),
        )
        assert wrong_room.status_code == 404

        from app.launch.visible_agent_launcher import RuntimeProcessUnownedError, RuntimeStopError
        stop_path = f"/api/local-runtime/room-invocations/{runtime_id}/stop"
        stop_room = {
            key: payload[key] for key in ("organization_public_id", "project_public_id", "session_hash")
        }
        runtime_store = app_module.app.state.runtime_invocation_store
        organization_id = runtime_store.get_by_public_id(runtime_id)["organization_id"]
        with monkeypatch.context() as unconfirmed:
            fail_stop = Mock(side_effect=[RuntimeStopError("stop failed"), RuntimeProcessUnownedError()])
            unconfirmed.setattr("app.launch.visible_agent_launcher.stop_governed_agent", fail_stop)
            for expected_code in ("stop_failed", "runtime_process_unowned"):
                refused = client.post(stop_path, json=stop_room, headers=conftest.session_headers())
                assert refused.status_code == 409, refused.text
                assert refused.json()["detail"]["code"] == expected_code
                duplicate = client.post(
                    "/api/local-runtime/room-invocations",
                    json=payload,
                    headers=conftest.session_headers(),
                )
                assert duplicate.status_code == 409, duplicate.text
                assert duplicate.json()["detail"]["code"] == "actor_runtime_active"
                assert app_module.registry.is_registered(
                    payload["actor_id"],
                    organization_id=organization_id,
                    runtime_session_id=runtime_id,
                )

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.stop_governed_agent",
            lambda requested_runtime_id: {"stopped": True, "already_dead": False},
        )
        stopped = client.post(
            stop_path, json=stop_room, headers=conftest.session_headers(),
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["status"] == "stopped"
        assert not app_module.registry.is_registered(
            payload["actor_id"], organization_id=organization_id, runtime_session_id=runtime_id,
        )
        assert (
            app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)["status"]
            == "stopped"
        )
    finally:
        client.close()
        tmp.cleanup()


def test_stop_fails_closed_when_api_no_longer_owns_process_handle(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    client, tmp, app_module = _make_client()
    try:
        repository = tmp_path / "client-work"
        bound = _register_attached_room(client, repository)
        monkeypatch.setattr(
            "app.runtime_invocation.load_invocation_options",
            lambda repository_root: _safe_options(),
        )
        monkeypatch.setattr(
            "app.runtime_invocation.resolve_adapter_launch_plan",
            lambda repository_root, **kwargs: _validated_plan(
                repository,
                runtime_session_id=kwargs["runtime_session_id"],
            ),
        )
        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.start_governed_agent",
            lambda **kwargs: {
                "accepted": True,
                "pid": 44444,
                "registration_deadline_ms": 30000,
            },
        )
        workspace = conftest.board_scope_params()["organization_public_id"]
        project = conftest.board_scope_params()["project_public_id"]
        launched = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )
        assert launched.status_code == 202, launched.text
        runtime_id = launched.json()["runtime_session_id"]

        from app.launch.visible_agent_launcher import RuntimeProcessUnownedError

        monkeypatch.setattr(
            "app.launch.visible_agent_launcher.stop_governed_agent",
            lambda requested_runtime_id: (_ for _ in ()).throw(RuntimeProcessUnownedError()),
        )
        stopped = client.post(
            f"/api/local-runtime/room-invocations/{runtime_id}/stop",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": bound["conversation"]["id"],
            },
            headers=conftest.session_headers(),
        )
        assert stopped.status_code == 409
        assert stopped.json()["detail"]["code"] == "runtime_process_unowned"
        persisted = app_module.app.state.runtime_invocation_store.get_by_public_id(runtime_id)
        assert persisted["status"] == "stop_failed"
        assert persisted["failure_code"] == "runtime_process_unowned"
        assert persisted["stopped_at"] is None

        relaunched = client.post(
            "/api/local-runtime/room-invocations",
            json={
                "organization_public_id": workspace,
                "project_public_id": project,
                "session_hash": bound["conversation"]["id"],
                "actor_id": "agent-general-01",
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
            headers=conftest.session_headers(),
        )
        assert relaunched.status_code == 409, relaunched.text
        assert relaunched.json()["detail"]["code"] == "actor_runtime_active"
    finally:
        client.close()
        tmp.cleanup()

