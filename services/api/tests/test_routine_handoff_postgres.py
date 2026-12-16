from __future__ import annotations

import json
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
from app.stores.identity_db import ChatMessage, SqlAlchemyIdentityStore
from app.stores.messages_db import SqlAlchemyMessageStore
from app.stores.repository_catalog_db import (
    PlatformRepository,
    ProjectRepositoryBinding,
    RepositoryAttachment,
    SqlAlchemyRepositoryCatalogStore,
)
from app.stores.routines_db import (
    ProjectRoutineArtifact,
    ProjectRoutineHandoff,
    ProjectRoutinePhase,
    ProjectRoutineRun,
    ProjectRoutineRunEvent,
    ProjectRoutineRunStage,
    ProjectRoutineStage,
    SqlAlchemyRoutineStore,
)
from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
from app.stores.session_chats_db import ProjectSession, ProjectSessionChat


def _seed_flow(postgres_db):
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email=f"flow-{uuid.uuid4().hex}@example.test", display_name="Flow owner")
    organization = identity.create_organization(name="Flow test organization", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Flow test project",
    )
    chat = identity.create_chat_session(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        title="Flow room",
        mode="scratch",
        project_id=project["id"],
    )
    organization_id = uuid.UUID(organization["id"])
    project_id = uuid.UUID(project["id"])
    chat_id = uuid.UUID(chat["id"])
    host_key = f"flow-test-{uuid.uuid4().hex}"
    with Session(postgres_db) as session:
        repository = PlatformRepository(
            public_id=f"repo-{uuid.uuid4().hex[:16]}",
            organization_id=organization_id,
            host_key=host_key,
            display_name="Flow fixture repository",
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
        agents: dict[str, AgentDefinition] = {}
        for label, prefix in (("Hermes", "hermes"), ("Codex", "codex")):
            agent = AgentDefinition(
                organization_id=organization_id,
                project_id=project_id,
                public_id=f"{prefix}-{uuid.uuid4().hex[:12]}",
                name=f"{prefix}-{uuid.uuid4().hex[:6]}",
                label=label,
                provider=prefix,
                connection_id="legacy",
                connection_kind="legacy",
                model="test-model",
                harness_id="legacy",
                cli_base=prefix,
                launch_profile_id=prefix,
                lifecycle_state="published",
                repository_agent_path=f"agents/{prefix}",
                manifest_sha256="a" * 64,
            )
            session.add(agent)
            agents[prefix] = agent
        session.commit()
        return {
            "user_id": user["id"],
            "organization_id": str(organization_id),
            "project_id": str(project_id),
            "chat_session_id": str(chat_id),
            "hermes_public_id": agents["hermes"].public_id,
            "hermes_id": str(agents["hermes"].id),
            "codex_public_id": agents["codex"].public_id,
            "codex_id": str(agents["codex"].id),
        }


def _stores(postgres_db):
    return (
        SqlAlchemyRoutineStore(postgres_db),
        SqlAlchemyAgentDefinitionStore(postgres_db),
        SqlAlchemyRepositoryCatalogStore(postgres_db),
        SqlAlchemyRuntimeInvocationStore(postgres_db),
        SqlAlchemyAgentQueueStore(postgres_db),
    )


def _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store):
    return RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=agent_store,
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=AgentTrigger(None, queue_store=queue_store),
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )


def _create_flow_routine(postgres_db, seed, *, phases=None, retry_policy=None):
    routine_store, agent_store, _repository_store, _runtime_store, _queue_store = _stores(postgres_db)
    hermes = agent_store.get_by_public_id(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        public_id=seed["hermes_public_id"],
    )
    assert hermes is not None
    team = routine_store.create_team(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        name=f"Flow team {uuid.uuid4().hex[:8]}",
        lead_agent_public_id=seed["hermes_public_id"],
        members=[
            {"agent_public_id": seed["hermes_public_id"], "role_label": "lead"},
            {"agent_public_id": seed["codex_public_id"], "role_label": "draft"},
        ],
    )
    if phases is None:
        phases = [
            {
                "phase_key": "research",
                "name": "Research",
                "stages": [
                    {
                        "stage_key": "research",
                        "name": "Research",
                        "agent_public_id": seed["hermes_public_id"],
                        "instructions": "Research the change and publish findings.",
                        "output_contract": {
                            "logical_path": "research.md",
                            "media_type": "text/markdown",
                            "schema": {},
                        },
                        "required": True,
                        "retry_policy": retry_policy or {"max_attempts": 2, "backoff_seconds": 0},
                    }
                ],
            },
            {
                "phase_key": "draft",
                "name": "Draft",
                "stages": [
                    {
                        "stage_key": "draft",
                        "name": "Draft",
                        "agent_public_id": seed["codex_public_id"],
                        "instructions": "Draft the final answer from the research.",
                        "output_contract": {
                            "logical_path": "draft.md",
                            "media_type": "text/markdown",
                            "schema": {},
                        },
                        "required": True,
                        "retry_policy": retry_policy or {"max_attempts": 2, "backoff_seconds": 0},
                    }
                ],
            },
        ]
    routine = routine_store.create(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        target_chat_session_id=seed["chat_session_id"],
        agent_definition=hermes,
        name=f"Flow routine {uuid.uuid4().hex[:8]}",
        instructions="Run the two-stage research and draft flow.",
        schedule={"kind": "interval", "interval_minutes": 60, "timezone": "UTC"},
        created_by_user_id=None,
        now=datetime.now(UTC).timestamp(),
        team_id=team["id"],
        phases=phases,
        overlap_policy="queue",
        workspace_policy="per_run",
        completion_rule="terminal_stage",
    )
    return routine_store, agent_store, routine, team


def _add_reply(
    postgres_db,
    seed,
    sequence: int,
    content: str,
    sender: str,
    *,
    delivery_id: str | None = None,
) -> None:
    metadata: dict[str, object] = {"sender": sender}
    if delivery_id is not None:
        metadata["metadata"] = {"routine_delivery_id": delivery_id}
    with Session(postgres_db) as session:
        session.add(
            ChatMessage(
                chat_session_id=uuid.UUID(seed["chat_session_id"]),
                sequence=sequence,
                role="agent",
                content=content,
                author_user_id=None,
                metadata_json=json.dumps(metadata),
            )
        )
        session.commit()


def _runtime(seed, actor_id: str) -> dict[str, str]:
    return {
        "organization_id": seed["organization_id"],
        "project_id": seed["project_id"],
        "chat_session_id": seed["chat_session_id"],
        "actor_id": actor_id,
    }


def _queue_count(postgres_db, delivery_id: str) -> int:
    with Session(postgres_db) as session:
        return int(
            session.scalar(
                select(func.count())
                .select_from(AgentRuntimeQueueItem)
                .where(AgentRuntimeQueueItem.id == uuid.UUID(delivery_id))
            )
            or 0
        )


def test_cancel_active_flow_preserves_completed_output_and_refuses_late_reply(postgres_db):
    from tests.test_routine_store_postgres import _routine_http

    seed = _seed_flow(postgres_db)
    store, agents, routine, _team = _create_flow_routine(postgres_db, seed)
    _store, _agents, repositories, runtimes, queue = _stores(postgres_db)
    runner = _runner(postgres_db, store, agents, repositories, runtimes, queue)
    client = _routine_http(seed, store, runner)
    url = f"/api/o/test-org/projects/test-project/routines/{routine['id']}"
    operation = {"Idempotency-Key": "cancel-active-flow"}
    started = client.post(f"{url}/run", headers=operation)
    assert started.status_code == 202
    run_id = started.json()["id"]
    scope = {"organization_id": seed["organization_id"], "project_id": seed["project_id"]}
    first, _second = store.get_flow_run_stages(**scope, run_id=run_id)
    result = "Research findings already accepted"
    _add_reply(postgres_db, seed, 1, result, seed["hermes_public_id"], delivery_id=first["delivery_id"])
    now = datetime.now(UTC).timestamp()
    assert complete_routine_reply(
        routine_store=store,
        queue_store=queue,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=first["delivery_id"],
        reply_sequence=1,
        now=now,
    ) is not None
    runner.recover(limit=10)
    first, second = store.get_flow_run_stages(**scope, run_id=run_id)
    delivery_id = second["delivery_id"]
    assert first["status"] == "completed" and delivery_id
    assert queue.mark_delivered_exact(
        delivery_id,
        agent_name=seed["codex_public_id"],
        organization_id=seed["organization_id"],
        chat_session_id=seed["chat_session_id"],
    )
    active = store.mark_run_delivered(**scope, delivery_id=delivery_id, now=now)
    assert active is not None and active["status"] == "running"

    with Session(postgres_db) as writer:
        assert writer.get(ProjectRoutineRun, uuid.UUID(run_id), with_for_update=True) is not None
        busy = client.delete(url)
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "routine.cancel_busy"
        assert store.get(**scope, routine_id=routine["id"])["status"] == "active"
        assert store.get_run(**scope, routine_id=routine["id"], run_id=run_id)["status"] == "running"

    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 204
    receipt = client.post(f"{url}/run", headers=operation)
    assert receipt.status_code == 202
    assert receipt.json()["id"] == run_id
    assert receipt.json()["status"] == "cancelled"
    assert store.mark_run_delivered(**scope, delivery_id=delivery_id, now=now + 1) is None

    _add_reply(postgres_db, seed, 2, "Late draft", seed["codex_public_id"], delivery_id=delivery_id)
    assert complete_routine_reply(
        routine_store=store,
        queue_store=queue,
        runtime=_runtime(seed, seed["codex_public_id"]),
        delivery_id=delivery_id,
        reply_sequence=2,
        now=now + 1,
    ) is None
    runner.recover(limit=10)
    stages = store.get_flow_run_stages(**scope, run_id=run_id)
    assert [stage["status"] for stage in stages] == ["completed", "cancelled"]
    assert stages[0]["result_artifact_id"] == first["result_artifact_id"]
    assert stages[1]["result_artifact_id"] is None
    artifacts = store.list_input_artifacts(**scope, run_id=run_id, before_phase_order=2)
    assert [artifact["content"] for artifact in artifacts] == [result]
    assert store.verify_run_events(**scope, run_id=run_id)
    with Session(postgres_db) as session:
        delivery = session.get(AgentRuntimeQueueItem, uuid.UUID(delivery_id))
        assert delivery is not None and delivery.status == "cancelled"
        events = session.scalars(select(ProjectRoutineRunEvent).where(
            ProjectRoutineRunEvent.run_id == uuid.UUID(run_id),
            ProjectRoutineRunEvent.event_type == "run.cancelled",
        )).all()
        assert len(events) == 1
        assert (events[0].actor_kind, events[0].actor_id) == ("human", seed["user_id"])
        assert events[0].payload["previous_status"] == "running"


def test_sequential_handoff_survives_restart_before_enqueue_and_after_enqueue_before_ack(postgres_db):
    seed = _seed_flow(postgres_db)
    routine_store, agent_store, repository_store, runtime_store, queue_store = _stores(postgres_db)
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed)
    now = datetime.now(UTC).timestamp()
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="sequential-proof",
    )
    assert run is not None and run["status"] == "queued"
    assert run["delivery_id"] is None
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert [stage["status"] for stage in stages] == ["ready", "pending"]
    assert stages[0]["agent_public_id"] == seed["hermes_public_id"]
    assert stages[1]["agent_public_id"] == seed["codex_public_id"]

    # Crash before the first enqueue: the durable run stages exist, the queue is empty.
    with Session(postgres_db) as session:
        assert session.scalar(select(func.count()).select_from(AgentRuntimeQueueItem)) == 0

    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    runner.recover(limit=10)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    first = stages[0]
    second = stages[1]
    assert first["status"] in {"waiting", "running"}
    assert first["attempt"] == 1
    assert first["delivery_id"]
    assert second["status"] == "pending"
    assert _queue_count(postgres_db, first["delivery_id"]) == 1

    # A second recovery pass must reuse the same delivery identity and not add a second queue row.
    fresh_runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    fresh_runner.recover(limit=10)
    assert _queue_count(postgres_db, first["delivery_id"]) == 1
    with Session(postgres_db) as session:
        queue_row = session.get(AgentRuntimeQueueItem, uuid.UUID(first["delivery_id"]))
        assert queue_row is not None
        assert queue_row.payload["pdo_routine_stage_v1"]["stage_key"] == "research"
        assert queue_row.payload["pdo_routine_stage_v1"]["attempt"] == 1

    _add_reply(
        postgres_db,
        seed,
        1,
        "Research findings: use the durable outbox.",
        seed["hermes_public_id"],
        delivery_id=first["delivery_id"],
    )
    completed = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=first["delivery_id"],
        reply_sequence=1,
        now=now + 60,
    )
    assert completed is not None
    with Session(postgres_db) as session:
        run_row = session.get(ProjectRoutineRun, uuid.UUID(run["id"]))
        assert run_row is not None and run_row.status in {"running", "waiting"}
        artifacts = session.scalars(
            select(ProjectRoutineArtifact).where(ProjectRoutineArtifact.run_id == run_row.id)
        ).all()
        assert len(artifacts) == 1
        assert artifacts[0].logical_path == "research.md"
        assert artifacts[0].content == "Research findings: use the durable outbox."
        assert artifacts[0].author_agent_public_id == seed["hermes_public_id"]
        handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(ProjectRoutineHandoff.run_id == run_row.id)
        ).all()
        assert any(
            handoff.kind == "stage_result" and handoff.state == "pending" and handoff.target_phase_key == "draft"
            for handoff in handoffs
        )
        assert any(
            handoff.kind == "phase_ready" and handoff.state == "pending" and handoff.target_phase_key == "draft"
            for handoff in handoffs
        )
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert stages[0]["status"] == "completed"
    assert stages[1]["status"] == "ready"

    # A late duplicate delivery of the completed first stage must not advance the run again.
    late = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=first["delivery_id"],
        reply_sequence=1,
        now=now + 61,
    )
    assert late is None
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ) == 1

    # Crash after enqueue but before outbox acknowledgment for the second stage.
    claim_now = now + 120
    claimed = routine_store.claim_ready_flow_stages(now=claim_now, limit=10)
    second_items = [
        item for item in claimed
        if item["run"]["id"] == run["id"] and item["stage"]["stage_key"] == "draft"
    ]
    assert len(second_items) == 1
    second_claimed = second_items[0]["stage"]
    assert second_claimed["status"] == "waiting"
    assert second_claimed["waiting_reason"] == "dispatching"
    second_delivery = second_claimed["delivery_id"]
    assert second_delivery

    prior = routine_store.list_input_artifacts(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
        before_phase_order=1,
    )
    assert len(prior) == 1
    assert prior[0]["content"] == "Research findings: use the durable outbox."
    prompt = fresh_runner._stage_prompt(second_claimed, prior)
    trigger = AgentTrigger(None, queue_store=queue_store)
    queued = trigger.trigger_sync(
        seed["codex_public_id"],
        message=f"Routine: {routine['name']}\n\n{prompt}",
        channel=run["channel"],
        prompt=prompt,
        organization_id=seed["organization_id"],
        chat_session_id=seed["chat_session_id"],
        delivery_id=second_delivery,
    )
    assert queued is not None and queued["status"] == "pending"
    assert _queue_count(postgres_db, second_delivery) == 1
    with Session(postgres_db) as session:
        pending_phase_handoff = session.scalar(
            select(ProjectRoutineHandoff).where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "phase_ready",
                ProjectRoutineHandoff.target_phase_key == "draft",
            )
        )
        assert pending_phase_handoff is not None and pending_phase_handoff.state == "pending"

    # Restart: recovery must reuse the same delivery identity, ack the outbox and keep one queue row.
    restarted_runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    restarted_runner.recover(limit=10)
    assert _queue_count(postgres_db, second_delivery) == 1
    with Session(postgres_db) as session:
        second_row = session.get(ProjectRoutineRunStage, uuid.UUID(second_claimed["id"]))
        assert second_row is not None
        assert second_row.status in {"waiting", "running"}
        assert second_row.waiting_reason != "dispatching"
        assert second_row.attempt == 1
        queue_row = session.get(AgentRuntimeQueueItem, uuid.UUID(second_delivery))
        assert queue_row is not None
        assert "Research findings: use the durable outbox." in queue_row.payload["text"]
        handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.target_phase_key == "draft",
            )
        ).all()
        assert handoffs
        assert all(handoff.state == "accepted" for handoff in handoffs)

    # Wrong acting identity must be rejected at completion.
    _add_reply(
        postgres_db,
        seed,
        2,
        "Draft complete from Codex.",
        seed["codex_public_id"],
        delivery_id=second_delivery,
    )
    wrong_actor = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=second_delivery,
        reply_sequence=2,
        now=now + 180,
    )
    assert wrong_actor is None

    finished = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["codex_public_id"]),
        delivery_id=second_delivery,
        reply_sequence=2,
        now=now + 181,
    )
    assert finished is not None and finished["status"] == "completed"
    with Session(postgres_db) as session:
        run_row = session.get(ProjectRoutineRun, uuid.UUID(run["id"]))
        assert run_row is not None and run_row.status == "completed"
        artifacts = session.scalars(
            select(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == run_row.id)
            .order_by(ProjectRoutineArtifact.logical_path.asc())
        ).all()
        assert [(artifact.logical_path, artifact.content) for artifact in artifacts] == [
            ("draft.md", "Draft complete from Codex."),
            ("research.md", "Research findings: use the durable outbox."),
        ]
        stage_rows = session.scalars(
            select(ProjectRoutineRunStage).where(ProjectRoutineRunStage.run_id == run_row.id)
        ).all()
        assert all(stage.status == "completed" for stage in stage_rows)
        handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(ProjectRoutineHandoff.run_id == run_row.id)
        ).all()
        assert all(handoff.state == "accepted" for handoff in handoffs)
    assert routine_store.verify_run_events(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )


def test_concurrent_required_stage_join_is_durable_and_idempotent(postgres_db):
    seed = _seed_flow(postgres_db)
    phases = [
        {
            "phase_key": "research",
            "name": "Research",
            "stages": [
                {
                    "stage_key": "research-a",
                    "name": "Research A",
                    "agent_public_id": seed["hermes_public_id"],
                    "instructions": "Research A.",
                    "output_contract": {"logical_path": "a.md", "media_type": "text/markdown", "schema": {}},
                    "required": True,
                    "retry_policy": {"max_attempts": 2, "backoff_seconds": 0},
                },
                {
                    "stage_key": "research-b",
                    "name": "Research B",
                    "agent_public_id": seed["codex_public_id"],
                    "instructions": "Research B.",
                    "output_contract": {"logical_path": "b.md", "media_type": "text/markdown", "schema": {}},
                    "required": True,
                    "retry_policy": {"max_attempts": 2, "backoff_seconds": 0},
                },
            ],
        },
        {
            "phase_key": "draft",
            "name": "Draft",
            "stages": [
                {
                    "stage_key": "draft",
                    "name": "Draft",
                    "agent_public_id": seed["hermes_public_id"],
                    "instructions": "Draft after both research stages.",
                    "output_contract": {"logical_path": "draft.md", "media_type": "text/markdown", "schema": {}},
                    "required": True,
                    "retry_policy": {"max_attempts": 2, "backoff_seconds": 0},
                }
            ],
        },
    ]
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed, phases=phases)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    now = datetime.now(UTC).timestamp()
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="parallel-join",
    )
    assert run is not None
    runner.recover(limit=10)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    ready = [stage for stage in stages if stage["status"] in {"waiting", "running"}]
    assert len(ready) == 2
    assert all(stage["delivery_id"] for stage in ready)
    ready_by_key = {stage["stage_key"]: stage for stage in ready}
    _add_reply(
        postgres_db,
        seed,
        11,
        "Finding A",
        seed["hermes_public_id"],
        delivery_id=ready_by_key["research-a"]["delivery_id"],
    )
    _add_reply(
        postgres_db,
        seed,
        12,
        "Finding B",
        seed["codex_public_id"],
        delivery_id=ready_by_key["research-b"]["delivery_id"],
    )

    barrier = threading.Barrier(2)
    errors: list[Exception] = []
    results: list[dict | None] = []

    def complete(stage: dict, sequence: int, actor: str) -> None:
        local_store = SqlAlchemyRoutineStore(postgres_db)
        local_queue = SqlAlchemyAgentQueueStore(postgres_db)
        try:
            barrier.wait(timeout=10)
            results.append(
                complete_routine_reply(
                    routine_store=local_store,
                    queue_store=local_queue,
                    runtime=_runtime(seed, actor),
                    delivery_id=stage["delivery_id"],
                    reply_sequence=sequence,
                    now=now + 60,
                )
            )
        except Exception as exc:  # pragma: no cover - diagnostic path
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(complete, ready[0], 11, seed["hermes_public_id"]),
            pool.submit(complete, ready[1], 12, seed["codex_public_id"]),
        ]
        for future in futures:
            future.result()
    assert not errors
    assert all(result is not None for result in results)

    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert {stage["status"] for stage in stages[:2]} == {"completed"}
    assert stages[2]["stage_key"] == "draft"
    assert stages[2]["status"] == "ready"
    with Session(postgres_db) as session:
        phase_handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "phase_ready",
                ProjectRoutineHandoff.target_phase_key == "draft",
            )
        ).all()
        assert len(phase_handoffs) == 1
        artifacts = session.scalars(
            select(ProjectRoutineArtifact).where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ).all()
        assert len(artifacts) == 2

    # Repeating one completed delivery must not duplicate the join or its handoff.
    duplicate = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=ready[0]["delivery_id"],
        reply_sequence=11,
        now=now + 61,
    )
    assert duplicate is None
    with Session(postgres_db) as session:
        phase_handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "phase_ready",
                ProjectRoutineHandoff.target_phase_key == "draft",
            )
        ).all()
        assert len(phase_handoffs) == 1
    assert routine_store.verify_run_events(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )


def test_retry_requires_distinct_attempt_and_rejects_old_delivery(postgres_db):
    seed = _seed_flow(postgres_db)
    phases = [
        {
            "phase_key": "main",
            "name": "Main",
            "stages": [
                {
                    "stage_key": "work",
                    "name": "Work",
                    "agent_public_id": seed["hermes_public_id"],
                    "instructions": "Do one unit of work.",
                    "output_contract": {"logical_path": "work.md", "media_type": "text/markdown", "schema": {}},
                    "required": True,
                    "retry_policy": {"max_attempts": 2, "backoff_seconds": 0},
                }
            ],
        }
    ]
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed, phases=phases)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    now = datetime.now(UTC).timestamp()
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="retry-proof",
    )
    assert run is not None
    runner.recover(limit=10)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    first = stages[0]
    assert first["attempt"] == 1 and first["delivery_id"]
    failed = routine_store.fail_flow_stage(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
        stage_id=first["id"],
        code="routine.agent_reply_timeout",
        message="the stage timed out",
        now=now + 30,
    )
    assert failed is not None and failed["retry_scheduled"] is True
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    retry_stage = stages[0]
    assert retry_stage["status"] == "ready"
    assert retry_stage["delivery_id"] is None
    assert retry_stage["attempt"] == 1

    # An old-attempt delivery must not advance the run after the retry was scheduled.
    _add_reply(
        postgres_db,
        seed,
        21,
        "Old attempt result",
        seed["hermes_public_id"],
        delivery_id=first["delivery_id"],
    )
    stale = complete_routine_reply(
        routine_store=routine_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=first["delivery_id"],
        reply_sequence=21,
        now=now + 31,
    )
    assert stale is None
    assert routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )[0]["status"] == "ready"

    runner.recover(limit=10, now=now + 31)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    second = stages[0]
    assert second["attempt"] == 2
    assert second["delivery_id"] and second["delivery_id"] != first["delivery_id"]
    _add_reply(
        postgres_db,
        seed,
        22,
        "Second attempt result",
        seed["hermes_public_id"],
        delivery_id=second["delivery_id"],
    )
    done = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=second["delivery_id"],
        reply_sequence=22,
        now=now + 60,
    )
    assert done is not None and done["status"] == "completed"
    with Session(postgres_db) as session:
        artifacts = session.scalars(
            select(ProjectRoutineArtifact).where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ).all()
        assert [(artifact.content, artifact.source_message_sequence) for artifact in artifacts] == [
            ("Second attempt result", 22)
        ]


def test_dispatch_rechecks_agent_publication_before_enqueue(postgres_db):
    seed = _seed_flow(postgres_db)
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="permission-proof",
    )
    assert run is not None
    with Session(postgres_db) as session:
        agent = session.get(AgentDefinition, uuid.UUID(seed["hermes_id"]))
        assert agent is not None
        agent.lifecycle_state = "draft"
        session.commit()
    runner.recover(limit=10)
    with Session(postgres_db) as session:
        assert session.scalar(select(func.count()).select_from(AgentRuntimeQueueItem)) == 0
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert stages[0]["status"] == "ready"
    assert stages[0]["error_code"] == "routine.agent_unavailable"
    assert stages[1]["status"] == "pending"


def test_manual_dispatch_scopes_claim_to_requested_project(postgres_db):
    seed_a = _seed_flow(postgres_db)
    seed_b = _seed_flow(postgres_db)
    store_a, agent_store_a, routine_a, _team_a = _create_flow_routine(postgres_db, seed_a)
    store_b, agent_store_b, routine_b, _team_b = _create_flow_routine(postgres_db, seed_b)
    run_a = store_a.create_manual_run(
        organization_id=seed_a["organization_id"],
        project_id=seed_a["project_id"],
        routine_id=routine_a["id"],
        request_key="manual-project-a",
    )
    run_b = store_b.create_manual_run(
        organization_id=seed_b["organization_id"],
        project_id=seed_b["project_id"],
        routine_id=routine_b["id"],
        request_key="scheduled-project-b",
    )
    assert run_a is not None and run_b is not None
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, store_a, agent_store_a, repository_store, runtime_store, queue_store)

    dispatched = runner.dispatch_run(routine=routine_a, run=run_a)
    assert dispatched is not None and dispatched["status"] in {"running", "waiting"}

    stages_a = store_a.get_flow_run_stages(
        organization_id=seed_a["organization_id"],
        project_id=seed_a["project_id"],
        run_id=run_a["id"],
    )
    stages_b = store_b.get_flow_run_stages(
        organization_id=seed_b["organization_id"],
        project_id=seed_b["project_id"],
        run_id=run_b["id"],
    )
    first_a = stages_a[0]
    first_b = stages_b[0]
    assert first_a["status"] in {"waiting", "running"}
    assert first_a["attempt"] == 1
    assert first_a["delivery_id"]
    assert first_b["status"] == "ready"
    assert first_b["attempt"] == 0
    assert first_b["delivery_id"] is None

    with Session(postgres_db) as session:
        run_b_row = session.get(ProjectRoutineRun, uuid.UUID(run_b["id"]))
        assert run_b_row is not None
        assert run_b_row.status == "queued"
        assert run_b_row.started_at is None
        assert run_b_row.dispatched_at is None
        queue_rows = session.scalars(select(AgentRuntimeQueueItem)).all()
        assert len(queue_rows) == 1
        assert str(queue_rows[0].id) == first_a["delivery_id"]
        assert queue_rows[0].organization_id == uuid.UUID(seed_a["organization_id"])
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineRunEvent)
            .where(
                ProjectRoutineRunEvent.run_id == uuid.UUID(run_b["id"]),
                ProjectRoutineRunEvent.event_type == "stage.claimed",
            )
        ) == 0


def test_inflight_phase_advance_uses_run_snapshot_not_edited_definition(postgres_db):
    seed = _seed_flow(postgres_db)
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="definition-edit-inflight",
    )
    assert run is not None
    runner.recover(limit=10)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    first = stages[0]
    assert first["stage_key"] == "research"
    assert first["status"] in {"waiting", "running"}
    assert first["delivery_id"]

    # Mutate the mutable routine definition while the run is in flight, the way
    # a future PATCH definition/flow edit would. The run must keep its snapshot.
    with Session(postgres_db) as session:
        phases = session.scalars(
            select(ProjectRoutinePhase).where(ProjectRoutinePhase.routine_id == uuid.UUID(routine["id"]))
        ).all()
        draft_phase = next(phase for phase in phases if phase.phase_key == "draft")
        draft_phase.phase_key = "edited-phase"
        draft_phase.name = "Edited Draft"
        definition_stages = session.scalars(
            select(ProjectRoutineStage).where(ProjectRoutineStage.routine_id == uuid.UUID(routine["id"]))
        ).all()
        draft_stage = next(stage for stage in definition_stages if stage.stage_key == "draft")
        draft_stage.agent_public_id = "edited-agent"
        draft_stage.agent_name = "Edited agent"
        draft_stage.instructions = "Edited instructions for the draft stage."
        session.commit()

    _add_reply(
        postgres_db,
        seed,
        1,
        "Research snapshot result.",
        seed["hermes_public_id"],
        delivery_id=first["delivery_id"],
    )
    completed = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=first["delivery_id"],
        reply_sequence=1,
        now=datetime.now(UTC).timestamp() + 30,
    )
    assert completed is not None
    stages_after = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    draft_run_stage = stages_after[1]
    assert draft_run_stage["phase_key"] == "draft"
    assert draft_run_stage["status"] == "ready"
    assert draft_run_stage["agent_public_id"] == seed["codex_public_id"]
    assert draft_run_stage["agent_name"] != "Edited agent"
    assert draft_run_stage["instructions"] == "Draft the final answer from the research."
    with Session(postgres_db) as session:
        handoff_phases = [
            handoff.target_phase_key
            for handoff in session.scalars(
                select(ProjectRoutineHandoff).where(
                    ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                    ProjectRoutineHandoff.kind == "phase_ready",
                )
            ).all()
        ]
        assert "draft" in handoff_phases
        assert "edited-phase" not in handoff_phases
        advanced = session.scalars(
            select(ProjectRoutineRunEvent).where(
                ProjectRoutineRunEvent.run_id == uuid.UUID(run["id"]),
                ProjectRoutineRunEvent.event_type == "phase.advanced",
            )
        ).all()
        assert advanced
        assert advanced[-1].payload["to_phase_key"] == "draft"

    runner.recover(limit=10)
    with Session(postgres_db) as session:
        queue_rows = session.scalars(select(AgentRuntimeQueueItem)).all()
        assert len(queue_rows) == 2
        draft_queue_row = next(
            row for row in queue_rows if row.id != uuid.UUID(first["delivery_id"])
        )
        assert draft_queue_row.agent_name == seed["codex_public_id"]
        assert "Edited instructions for the draft stage." not in json.dumps(draft_queue_row.payload)
        assert "Draft the final answer from the research." in json.dumps(draft_queue_row.payload)
    stages_dispatched = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    draft_dispatched = stages_dispatched[1]
    assert draft_dispatched["agent_public_id"] == seed["codex_public_id"]
    _add_reply(
        postgres_db,
        seed,
        2,
        "Draft snapshot result.",
        seed["codex_public_id"],
        delivery_id=draft_dispatched["delivery_id"],
    )
    finished = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["codex_public_id"]),
        delivery_id=draft_dispatched["delivery_id"],
        reply_sequence=2,
        now=datetime.now(UTC).timestamp() + 60,
    )
    assert finished is not None and finished["status"] == "completed"


def test_crash_after_room_reply_before_commit_recovers_exact_attempt_without_redispatch_or_unrelated_reply(postgres_db):
    seed = _seed_flow(postgres_db)
    phases = [
        {
            "phase_key": "main",
            "name": "Main",
            "stages": [
                {
                    "stage_key": "work",
                    "name": "Work",
                    "agent_public_id": seed["hermes_public_id"],
                    "instructions": "Do one durable unit of work.",
                    "output_contract": {
                        "logical_path": "work.md",
                        "media_type": "text/markdown",
                        "schema": {},
                    },
                    "required": True,
                    "retry_policy": {"max_attempts": 2, "backoff_seconds": 0},
                }
            ],
        }
    ]
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed, phases=phases)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="reply-crash-proof",
    )
    assert run is not None
    runner.recover(limit=10)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    stage = stages[0]
    delivery_id = stage["delivery_id"]
    assert stage["status"] in {"waiting", "running"}
    assert stage["attempt"] == 1
    assert delivery_id
    with Session(postgres_db) as session:
        queue_before = session.scalars(select(AgentRuntimeQueueItem)).all()
        assert len(queue_before) == 1

    # Unrelated messages, including one from the expected sender, one from the
    # wrong sender with the exact delivery id, and one with a different delivery id.
    _add_reply(postgres_db, seed, 1, "Unrelated uncorrelated reply.", seed["hermes_public_id"])
    _add_reply(
        postgres_db,
        seed,
        2,
        "Wrong sender with matching delivery id.",
        seed["codex_public_id"],
        delivery_id=delivery_id,
    )
    _add_reply(
        postgres_db,
        seed,
        3,
        "Wrong delivery id.",
        seed["hermes_public_id"],
        delivery_id=str(uuid.uuid4()),
    )
    ignored_runner = _runner(
        postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store
    )
    ignored_runner.recover(limit=10)
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ) == 0
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineHandoff)
            .where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "stage_result",
            )
        ) == 0
        untouched = session.get(ProjectRoutineRunStage, uuid.UUID(stage["id"]))
        assert untouched is not None
        assert untouched.status in {"waiting", "running"}
        assert untouched.attempt == 1
        assert str(untouched.delivery_id) == delivery_id
        assert len(session.scalars(select(AgentRuntimeQueueItem)).all()) == 1

    # Crash point: the room has persisted the correlated reply, but the
    # completion hook has not yet committed the artifact/handoff transaction.
    _add_reply(
        postgres_db,
        seed,
        4,
        "Correlated durable reply.",
        seed["hermes_public_id"],
        delivery_id=delivery_id,
    )
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ) == 0
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineHandoff)
            .where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "stage_result",
            )
        ) == 0
        pending_stage = session.get(ProjectRoutineRunStage, uuid.UUID(stage["id"]))
        assert pending_stage is not None
        assert pending_stage.status in {"waiting", "running"}

    trigger = AgentTrigger(None, queue_store=queue_store)
    dispatch_calls: list[str | None] = []
    original_trigger_sync = trigger.trigger_sync

    def counting_trigger_sync(*args, **kwargs):
        dispatch_calls.append(kwargs.get("delivery_id"))
        return original_trigger_sync(*args, **kwargs)

    trigger.trigger_sync = counting_trigger_sync
    restarted = RoutineRunner(
        routine_store=routine_store,
        agent_definition_store=agent_store,
        repository_store=repository_store,
        runtime_store=runtime_store,
        trigger=trigger,
        runtime_wait_seconds=3600,
        reply_timeout_seconds=3600,
    )
    restarted.recover(limit=10)
    assert dispatch_calls == []
    with Session(postgres_db) as session:
        artifacts = session.scalars(
            select(ProjectRoutineArtifact).where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ).all()
        assert [(artifact.content, artifact.source_message_sequence) for artifact in artifacts] == [
            ("Correlated durable reply.", 4)
        ]
        recovered_stage = session.get(ProjectRoutineRunStage, uuid.UUID(stage["id"]))
        assert recovered_stage is not None
        assert recovered_stage.status == "completed"
        assert recovered_stage.attempt == 1
        assert str(recovered_stage.delivery_id) == delivery_id
        assert recovered_stage.result_message_sequence == 4
        run_row = session.get(ProjectRoutineRun, uuid.UUID(run["id"]))
        assert run_row is not None and run_row.status == "completed"
        queue_rows = session.scalars(select(AgentRuntimeQueueItem)).all()
        assert len(queue_rows) == 1
        assert queue_rows[0].id == uuid.UUID(delivery_id)
        stage_result_handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "stage_result",
            )
        ).all()
        assert len(stage_result_handoffs) == 1
        assert stage_result_handoffs[0].state == "accepted"
        claimed_events = session.scalar(
            select(func.count())
            .select_from(ProjectRoutineRunEvent)
            .where(
                ProjectRoutineRunEvent.run_id == uuid.UUID(run["id"]),
                ProjectRoutineRunEvent.event_type == "stage.claimed",
            )
        )
        assert claimed_events == 1
    assert routine_store.verify_run_events(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )

    # A second restart must be a no-op for the completed attempt.
    restarted.recover(limit=10)
    assert dispatch_calls == []
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ) == 1
        assert len(session.scalars(select(AgentRuntimeQueueItem)).all()) == 1


def test_review04_definition_phase_rename_does_not_strand_original_next_stage(postgres_db):
    seed = _seed_flow(postgres_db)
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="review04-phase-rename",
    )
    assert run is not None
    runner.recover(limit=10)
    research = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )[0]
    assert research["phase_key"] == "research"
    assert research["status"] in {"waiting", "running"}
    assert research["delivery_id"]

    with Session(postgres_db) as session:
        draft_phase = session.scalar(
            select(ProjectRoutinePhase).where(
                ProjectRoutinePhase.routine_id == uuid.UUID(routine["id"]),
                ProjectRoutinePhase.phase_key == "draft",
            )
        )
        assert draft_phase is not None
        draft_phase.phase_key = "revised-draft"
        session.commit()

    _add_reply(
        postgres_db,
        seed,
        51,
        "Research completed before definition rename.",
        seed["hermes_public_id"],
        delivery_id=research["delivery_id"],
    )
    completed = complete_routine_reply(
        routine_store=routine_store,
        queue_store=queue_store,
        runtime=_runtime(seed, seed["hermes_public_id"]),
        delivery_id=research["delivery_id"],
        reply_sequence=51,
        now=datetime.now(UTC).timestamp() + 30,
    )
    assert completed is not None
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert [(stage["phase_key"], stage["status"]) for stage in stages] == [
        ("research", "completed"),
        ("draft", "ready"),
    ]


def test_review04_recover_completes_research_and_releases_original_draft_stage(postgres_db):
    seed = _seed_flow(postgres_db)
    routine_store, agent_store, routine, _team = _create_flow_routine(postgres_db, seed)
    repository_store = SqlAlchemyRepositoryCatalogStore(postgres_db)
    runtime_store = SqlAlchemyRuntimeInvocationStore(postgres_db)
    queue_store = SqlAlchemyAgentQueueStore(postgres_db)
    runner = _runner(postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store)
    run = routine_store.create_manual_run(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=routine["id"],
        request_key="review04-reply-recovery",
    )
    assert run is not None
    runner.recover(limit=10)
    research = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )[0]
    assert research["phase_key"] == "research"
    assert research["status"] in {"waiting", "running"}
    assert research["delivery_id"]

    message_store = SqlAlchemyMessageStore(
        postgres_db,
        agent_names=frozenset({seed["hermes_public_id"]}),
    )
    reply = message_store.add(
        seed["chat_session_id"],
        sender=seed["hermes_public_id"],
        text="Research durable reply before crash.",
        msg_type="message",
        channel="general",
        metadata={"routine_delivery_id": research["delivery_id"]},
    )
    reply_sequence = reply["id"]
    assert isinstance(reply_sequence, int)
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ) == 0
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineHandoff)
            .where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "stage_result",
            )
        ) == 0

    fresh_runner = _runner(
        postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store
    )
    fresh_runner.recover(limit=10)
    stages = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert stages[0]["phase_key"] == "research"
    assert stages[0]["status"] == "completed"
    assert stages[0]["attempt"] == 1
    assert stages[0]["result_message_sequence"] == reply_sequence
    assert stages[1]["phase_key"] == "draft"
    assert stages[1]["status"] != "pending"
    assert stages[1]["attempt"] == 1
    assert stages[1]["delivery_id"]
    with Session(postgres_db) as session:
        artifacts = session.scalars(
            select(ProjectRoutineArtifact).where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ).all()
        assert len(artifacts) == 1
        assert artifacts[0].content == "Research durable reply before crash."
        phase_handoffs = session.scalars(
            select(ProjectRoutineHandoff).where(
                ProjectRoutineHandoff.run_id == uuid.UUID(run["id"]),
                ProjectRoutineHandoff.kind == "phase_ready",
                ProjectRoutineHandoff.target_phase_key == "draft",
            )
        ).all()
        assert len(phase_handoffs) == 1
        queue_rows = session.scalars(
            select(AgentRuntimeQueueItem).where(
                AgentRuntimeQueueItem.organization_id == uuid.UUID(seed["organization_id"]),
            )
        ).all()
        assert len(queue_rows) == 2
        assert len({str(row.id) for row in queue_rows}) == 2
    assert routine_store.verify_run_events(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    fresh_runner.recover(limit=10)
    stages_again = routine_store.get_flow_run_stages(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run["id"],
    )
    assert [(stage["phase_key"], stage["status"], stage["attempt"]) for stage in stages_again] == [
        (stage["phase_key"], stage["status"], stage["attempt"]) for stage in stages
    ]
    with Session(postgres_db) as session:
        assert session.scalar(
            select(func.count())
            .select_from(ProjectRoutineArtifact)
            .where(ProjectRoutineArtifact.run_id == uuid.UUID(run["id"]))
        ) == 1


def test_reply_recovery_batch_counts_completed_attempts(postgres_db):
    ready_run_ids = []
    for label, reply_sender in (
        ("no-reply", None),
        ("wrong-sender", "codex_public_id"),
        ("first-reply", "hermes_public_id"),
        ("second-reply", "hermes_public_id"),
    ):
        seed = _seed_flow(postgres_db)
        routine_store, agent_store, routine, _ = _create_flow_routine(postgres_db, seed)
        _, _, repository_store, runtime_store, queue_store = _stores(postgres_db)
        runner = _runner(
            postgres_db, routine_store, agent_store, repository_store, runtime_store, queue_store
        )
        scope = {"organization_id": seed["organization_id"], "project_id": seed["project_id"]}
        run = routine_store.create_manual_run(
            **scope, routine_id=routine["id"], request_key=label
        )
        assert run is not None
        runner.dispatch_run(routine=routine, run=run)
        stage = routine_store.get_flow_run_stages(**scope, run_id=run["id"])[0]
        assert stage["delivery_id"]
        if reply_sender is not None:
            _add_reply(
                postgres_db,
                seed,
                1,
                "Saved result.",
                seed[reply_sender],
                delivery_id=stage["delivery_id"],
            )
        if reply_sender == "hermes_public_id":
            ready_run_ids.append(run["id"])

    recovery_store = SqlAlchemyRoutineStore(postgres_db)
    now = datetime.now(UTC).timestamp()
    first_batch = recovery_store.recover_flow_replies(now=now, limit=1)
    assert [run["id"] for run in first_batch] == ready_run_ids[:1]
    second_batch = recovery_store.recover_flow_replies(now=now + 1, limit=1)
    assert [run["id"] for run in second_batch] == ready_run_ids[1:]
    assert recovery_store.recover_flow_replies(now=now + 2, limit=1) == []
