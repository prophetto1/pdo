from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.routine_completion import complete_routine_reply
from app.routine_runner import RoutineRunner
from app.runtime.agents import AgentTrigger
from app.stores.agent_definitions_db import AgentDefinition, SqlAlchemyAgentDefinitionStore
from app.stores.agent_queue import AgentRuntimeQueueItem, SqlAlchemyAgentQueueStore
from app.stores.identity_db import ChatMessage, Project, SqlAlchemyIdentityStore
from app.stores.repository_catalog_db import (
    PlatformRepository,
    ProjectRepositoryBinding,
    RepositoryAttachment,
    SqlAlchemyRepositoryCatalogStore,
)
from app.stores.routines_db import ProjectRoutine, ProjectRoutineRun, SqlAlchemyRoutineStore
from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
from app.stores.session_chats_db import ProjectSession, ProjectSessionChat


def _seed(postgres_db):
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email=f"routine-{uuid.uuid4().hex}@example.test", display_name="Routine owner")
    organization = identity.create_organization(name="Routine test organization", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Routine test project",
    )
    chat = identity.create_chat_session(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        title="Routine room",
        mode="scratch",
        project_id=project["id"],
    )
    organization_id = uuid.UUID(organization["id"])
    project_id = uuid.UUID(project["id"])
    chat_id = uuid.UUID(chat["id"])
    host_key = f"routine-test-{uuid.uuid4().hex}"
    with Session(postgres_db) as session:
        repository = PlatformRepository(
            public_id=f"repo-{uuid.uuid4().hex[:16]}",
            organization_id=organization_id,
            host_key=host_key,
            display_name="Routine fixture repository",
            canonical_root=f"/fixture/{uuid.uuid4().hex}",
            root_fingerprint="b" * 64,
            status="ready",
            created_by_user_id=uuid.UUID(user["id"]),
        )
        session.add(repository)
        session.flush()
        session.add(
            ProjectRepositoryBinding(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository.id,
                bound_by_user_id=uuid.UUID(user["id"]),
            )
        )
        parent = ProjectSession(
            session_hash=chat["session_hash"],
            organization_id=organization_id,
            project_id=project_id,
            created_by_user_id=uuid.UUID(user["id"]),
            status="active",
        )
        session.add(parent)
        session.flush()
        session.add(
            ProjectSessionChat(
                project_session_id=parent.id,
                chat_session_id=chat_id,
                chat_hash=f"chat-{uuid.uuid4().hex[:12]}",
                position=0,
                is_main=True,
                is_open=True,
            )
        )
        session.add(
            RepositoryAttachment(
                public_id=f"attachment-{uuid.uuid4().hex[:12]}",
                organization_id=organization_id,
                repository_id=repository.id,
                chat_session_id=chat_id,
                project_id=project_id,
                state="active",
                attached_by_user_id=uuid.UUID(user["id"]),
            )
        )
        agent = AgentDefinition(
            organization_id=organization_id,
            project_id=project_id,
            public_id=f"agent-{uuid.uuid4().hex[:12]}",
            name=f"reviewer-{uuid.uuid4().hex[:6]}",
            label="Reviewer",
            provider="codex",
            connection_id="legacy",
            connection_kind="legacy",
            model="test-model",
            harness_id="legacy",
            cli_base="codex",
            launch_profile_id="codex",
            lifecycle_state="published",
            repository_agent_path="agents/reviewer",
            manifest_sha256="a" * 64,
        )
        session.add(agent)
        session.commit()
        return {
            "organization_id": str(organization_id),
            "project_id": str(project_id),
            "chat_session_id": str(chat_id),
            "agent_public_id": agent.public_id,
            "agent_id": str(agent.id),
            "agent_name": agent.name,
        }


def _stores(postgres_db):
    return (
        SqlAlchemyRoutineStore(postgres_db),
        SqlAlchemyAgentDefinitionStore(postgres_db),
        SqlAlchemyRepositoryCatalogStore(postgres_db),
        SqlAlchemyRuntimeInvocationStore(postgres_db),
        SqlAlchemyAgentQueueStore(postgres_db),
    )


def _create_routine(postgres_db, seed, *, now: float, interval_minutes: int = 60):
    routine_store, agent_store, repository_store, runtime_store, queue_store = _stores(postgres_db)
    agent = agent_store.get_by_public_id(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        public_id=seed["agent_public_id"],
    )
    assert agent is not None
    routine = routine_store.create(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        target_chat_session_id=seed["chat_session_id"],
        agent_definition=agent,
        name=f"Routine {uuid.uuid4().hex[:8]}",
        instructions="Review the project changes.",
        schedule={"kind": "interval", "interval_minutes": interval_minutes, "timezone": "UTC"},
        created_by_user_id=None,
        now=now,
    )
    return routine_store, routine, repository_store, runtime_store, queue_store


def _add_reply(postgres_db, seed, sequence: int) -> None:
    with Session(postgres_db) as session:
        session.add(
            ChatMessage(
                chat_session_id=uuid.UUID(seed["chat_session_id"]),
                sequence=sequence,
                role="agent",
                content="Persisted routine reply",
                author_user_id=None,
                metadata_json="{}",
            )
        )
        session.commit()


def test_concurrent_scheduler_passes_create_one_run(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, _repository_store, _runtime_store, _queue_store = _create_routine(
        postgres_db, seed, now=now - 3600
    )
    barrier = threading.Barrier(2)
    claimed: list[list[dict]] = []

    def claim(store: SqlAlchemyRoutineStore):
        barrier.wait(timeout=10)
        return store.claim_due(now=now, limit=10)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed.extend(pool.map(lambda store: claim(store), [routine_store, SqlAlchemyRoutineStore(postgres_db)]))

    assert sum(len(result) for result in claimed) == 1
    with Session(postgres_db) as session:
        count = session.scalar(
            select(func.count()).select_from(ProjectRoutineRun).where(
                ProjectRoutineRun.routine_id == uuid.UUID(routine["id"])
            )
        )
        stored = session.get(ProjectRoutine, uuid.UUID(routine["id"]))
        assert count == 1
        assert stored is not None
        assert stored.next_run_at is not None and stored.next_run_at > now


def test_restart_recovery_reuses_queue_delivery_and_exact_reply_completes(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, repository_store, runtime_store, queue_store = _create_routine(
        postgres_db, seed, now=now
    )
    trigger = AgentTrigger(None, queue_store=queue_store)
    runner = RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=_stores(postgres_db)[1],
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=trigger,
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    first = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="recovery-first",
    )
    assert first is not None and first["status"] == "queued"

    # Simulate a process dying after the queue insert but before the run row
    # records its dispatch. Recovery must reuse the same delivery id.
    trigger.trigger_sync(
        seed["agent_public_id"],
        message="Routine: recovery fixture",
        channel=first["channel"],
        prompt=first["prompt"],
        organization_id=seed["organization_id"],
        chat_session_id=seed["chat_session_id"],
        delivery_id=first["id"],
    )
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count()).select_from(AgentRuntimeQueueItem).where(
                AgentRuntimeQueueItem.id == uuid.UUID(first["id"])
            )
        ) == 1

    runner.recover(limit=10)
    runner.recover(limit=10)
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count()).select_from(AgentRuntimeQueueItem).where(
                AgentRuntimeQueueItem.id == uuid.UUID(first["id"])
            )
        ) == 1
        sent = session.get(ProjectRoutineRun, uuid.UUID(first["id"]))
        assert sent is not None and sent.dispatched_at is not None

    second = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="recovery-second",
    )
    assert second is not None

    _add_reply(postgres_db, seed, 42)
    completed = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime={
            "organization_id": seed["organization_id"],
            "project_id": seed["project_id"],
            "chat_session_id": seed["chat_session_id"],
            "actor_id": seed["agent_public_id"],
        },
        delivery_id=first["id"],
        reply_sequence=42,
        now=now + 60,
    )
    assert completed is not None and completed["status"] == "completed"
    again = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime={
            "organization_id": seed["organization_id"],
            "project_id": seed["project_id"],
            "chat_session_id": seed["chat_session_id"],
            "actor_id": seed["agent_public_id"],
        },
        delivery_id=first["id"],
        reply_sequence=43,
        now=now + 61,
    )
    assert again is None
    with Session(postgres_db) as session:
        first_row = session.get(ProjectRoutineRun, uuid.UUID(first["id"]))
        second_row = session.get(ProjectRoutineRun, uuid.UUID(second["id"]))
        assert first_row is not None and first_row.status == "completed"
        assert second_row is not None and second_row.status == "queued"


def test_cancel_fences_queued_delivery_and_is_terminal(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, repository_store, runtime_store, queue_store = _create_routine(
        postgres_db, seed, now=now
    )
    runner = RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=_stores(postgres_db)[1],
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=AgentTrigger(None, queue_store=queue_store),
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="cancel-before-delivery",
    )
    assert run is not None
    dispatched = runner.dispatch_run(routine=routine_store.get(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
    ), run=run)
    assert dispatched["status"] == "queued"

    assert routine_store.cancel(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
    )
    with Session(postgres_db) as session:
        queue_row = session.get(AgentRuntimeQueueItem, uuid.UUID(run["id"]))
        stored_run = session.get(ProjectRoutineRun, uuid.UUID(run["id"]))
        assert queue_row is not None and queue_row.status == "cancelled"
        assert stored_run is not None and stored_run.status == "cancelled"
    assert queue_store.pending_or_active(
        seed["agent_public_id"],
        organization_id=seed["organization_id"],
        chat_session_id=seed["chat_session_id"],
    ) == []
    assert queue_store.get_delivery_for_runtime(
        run["id"],
        {
            "organization_id": seed["organization_id"],
            "project_id": seed["project_id"],
            "chat_session_id": seed["chat_session_id"],
            "actor_id": seed["agent_public_id"],
        },
    ) is None
    assert routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="cancel-new-run",
    ) is None
    try:
        routine_store.update(
            organization_id=seed["organization_id"],
            project_id=seed["project_id"],
            routine_id=routine["id"],
            fields={"status": "active"},
        )
    except ValueError as exc:
        assert str(exc) == "routine.cancelled"
    else:
        raise AssertionError("cancelled routine was resumed")


def test_expiry_fences_queue_and_uses_delivered_cutoff(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, repository_store, runtime_store, queue_store = _create_routine(
        postgres_db, seed, now=now
    )
    runner = RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=_stores(postgres_db)[1],
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=AgentTrigger(None, queue_store=queue_store),
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="expire-before-delivery",
    )
    assert run is not None
    runner.dispatch_run(
        routine=routine_store.get(
            organization_id=seed["organization_id"],
            project_id=seed["project_id"],
            routine_id=routine["id"],
        ),
        run=run,
    )
    expired = routine_store.expire_runs(
        now=now + 7200,
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    assert [row["id"] for row in expired] == [run["id"]]
    with Session(postgres_db) as session:
        queue_row = session.get(AgentRuntimeQueueItem, uuid.UUID(run["id"]))
        stored_run = session.get(ProjectRoutineRun, uuid.UUID(run["id"]))
        assert queue_row is not None and queue_row.status == "cancelled"
        assert stored_run is not None and stored_run.status == "failed"


def test_replayed_manual_run_does_not_redispatch(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, _, _, _ = _create_routine(postgres_db, seed, now=now)
    first = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="same-key",
    )
    assert first is not None and first["replayed"] is False
    dispatched = routine_store.mark_run_dispatched(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=first["id"],
        now=now + 10,
        expires_at=now + 100,
    )
    assert dispatched is not None
    replay = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="same-key",
    )
    assert replay is not None and replay["replayed"] is True
    with Session(postgres_db) as session:
        row = session.get(ProjectRoutineRun, uuid.UUID(first["id"]))
        assert row is not None and abs(row.dispatched_at - (now + 10)) < 1


def test_edit_does_not_rewrite_queued_run_prompt(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, repository_store, runtime_store, queue_store = _create_routine(
        postgres_db, seed, now=now
    )
    runner = RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=_stores(postgres_db)[1],
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=AgentTrigger(None, queue_store=queue_store),
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="snapshot-edit",
    )
    assert run is not None
    routine_store.update(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        fields={"instructions": "New instructions must not rewrite queued work."},
    )
    current = routine_store.get(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
    )
    runner.dispatch_run(routine=current, run=run)
    with Session(postgres_db) as session:
        queue_row = session.get(AgentRuntimeQueueItem, uuid.UUID(run["id"]))
        assert queue_row is not None
        assert "Review the project changes." in queue_row.payload["text"]
        assert "New instructions must not rewrite queued work." not in queue_row.payload["text"]


def test_latest_due_slot_catches_up_to_the_most_recent_interval(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, _, _, _ = _create_routine(
        postgres_db, seed, now=now - 3 * 3600, interval_minutes=60
    )
    claimed = routine_store.claim_due(now=now, limit=10)
    assert len(claimed) == 1
    scheduled = datetime.fromisoformat(claimed[0]["run"]["scheduled_for"])
    assert scheduled.timestamp() <= now + 5
    assert now - scheduled.timestamp() < 3600 + 5
    stored = routine_store.get(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
    )
    assert stored is not None and stored["last_run_at"] is None


def test_completion_rejects_wrong_room_agent_and_missing_reply(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, _, _, _ = _create_routine(postgres_db, seed, now=now)
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="completion-scope",
    )
    assert run is not None
    runtime = {
        "organization_id": seed["organization_id"],
        "project_id": seed["project_id"],
        "chat_session_id": seed["chat_session_id"],
        "actor_id": seed["agent_public_id"],
    }
    assert complete_routine_reply(
        routine_store=routine_store,
        runtime={**runtime, "chat_session_id": str(uuid.uuid4())},
        delivery_id=run["id"],
        reply_sequence=7,
        now=now + 1,
    ) is None
    assert complete_routine_reply(
        routine_store=routine_store,
        runtime={**runtime, "actor_id": "different-agent"},
        delivery_id=run["id"],
        reply_sequence=7,
        now=now + 1,
    ) is None
    _add_reply(postgres_db, seed, 7)
    assert complete_routine_reply(
        routine_store=routine_store,
        runtime={**runtime, "chat_session_id": str(uuid.uuid4())},
        delivery_id=run["id"],
        reply_sequence=7,
        now=now + 1,
    ) is None
    completed = complete_routine_reply(
        routine_store=routine_store,
        runtime=runtime,
        delivery_id=run["id"],
        reply_sequence=7,
        now=now + 2,
    )
    assert completed is not None and completed["status"] == "completed"


def test_room_resolver_rejects_archived_project(postgres_db):
    seed = _seed(postgres_db)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    assert repository_store.resolve_project_room(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
    ) is not None
    with Session(postgres_db) as session:
        project = session.get(Project, uuid.UUID(seed["project_id"]))
        assert project is not None
        project.status = "archived"
        session.commit()
    assert repository_store.resolve_project_room(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
    ) is None


def test_recovery_drains_more_than_one_batch(postgres_db):
    seed = _seed(postgres_db)
    now = datetime.now(UTC).timestamp()
    routine_store, routine, repository_store, runtime_store, queue_store = _create_routine(
        postgres_db, seed, now=now
    )
    runner = RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=_stores(postgres_db)[1],
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=AgentTrigger(None, queue_store=queue_store),
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    run_ids = []
    for index in range(3):
        run = routine_store.create_manual_run(
            organization_id=seed["organization_id"],
            project_id=seed["project_id"],
            routine_id=routine["id"],
            request_key=f"recovery-batch-{index}",
        )
        assert run is not None
        run_ids.append(run["id"])
    runner.recover(limit=2)
    with Session(postgres_db) as session:
        for run_id in run_ids:
            row = session.get(ProjectRoutineRun, uuid.UUID(run_id))
            assert row is not None and row.dispatched_at is not None
