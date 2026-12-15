from __future__ import annotations

import hashlib
import json
import time
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.local_runtime_bindings import EnrollmentDeniedError, FOUNDATION_CAPABILITIES, LocalRuntimeBindingService
from app.stores.identity_db import Organization, Project
from app.stores.routines_db import ProjectRoutine, ProjectRoutineRun, ProjectRoutineRunStage
from app.stores.runtime_protocol_db import (
    ProjectRoutineAction,
    ProjectRoutineDecision,
    ProjectRoutineMessageDelivery,
    ProjectRoutineMessageReceipt,
    RuntimeHost,
    RuntimeIdempotencyRecord,
    RuntimeProtocolError,
    RuntimeToken,
    SqlAlchemyRuntimeProtocolStore,
)
from app.stores.local_runtime_bindings_db import LocalRuntimeBinding, SqlAlchemyLocalRuntimeBindingStore


@contextmanager
def _raises_code(code: str):
    with pytest.raises(RuntimeProtocolError) as excinfo:
        yield
    assert excinfo.value.code == code, f"expected {code!r}, got {excinfo.value.code!r}: {excinfo.value}"


def _seed_scope(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.agent_definitions_db import AgentDefinition

    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(
        email=f"runtime-protocol-{uuid.uuid4().hex}@example.test",
        display_name="Runtime protocol owner",
    )
    organization = identity.create_organization(
        name=f"Runtime protocol org {uuid.uuid4().hex[:8]}",
        created_by_user_id=user["id"],
    )
    identity.add_membership(organization_id=organization["id"], user_id=user["id"], role="owner")
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name=f"Runtime protocol project {uuid.uuid4().hex[:8]}",
    )
    chat = identity.create_chat_session(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        title="Runtime protocol room",
        mode="scratch",
        project_id=project["id"],
    )
    with Session(postgres_db) as session:
        org_row = session.get(Organization, uuid.UUID(organization["id"]))
        project_row = session.get(Project, uuid.UUID(project["id"]))
        assert org_row is not None and project_row is not None
        agents = {}
        for key, prefix in (("alpha", "alpha"), ("beta", "beta")):
            agent = AgentDefinition(
                organization_id=org_row.id,
                project_id=project_row.id,
                public_id=f"{prefix}-{uuid.uuid4().hex[:12]}",
                name=f"{prefix}-{uuid.uuid4().hex[:6]}",
                label=prefix.title(),
                provider="codex",
                connection_id="legacy",
                connection_kind="legacy",
                model="test-model",
                harness_id="legacy",
                cli_base="codex",
                launch_profile_id="codex",
                lifecycle_state="published",
                repository_agent_path=f"agents/{prefix}",
                manifest_sha256="a" * 64,
            )
            session.add(agent)
            agents[key] = agent
        session.flush()
        now = time.time()
        routine = ProjectRoutine(
            organization_id=org_row.id,
            project_id=project_row.id,
            target_chat_session_id=uuid.UUID(chat["id"]),
            agent_definition_id=agents["alpha"].id,
            agent_public_id=agents["alpha"].public_id,
            agent_name=agents["alpha"].name,
            name=f"Runtime protocol routine {uuid.uuid4().hex[:8]}",
            instructions="Coordinate through the cloud inbox.",
            schedule_kind="interval",
            interval_minutes=60,
            days=[],
            timezone="UTC",
            status="active",
            created_at=now,
            updated_at=now,
        )
        session.add(routine)
        session.flush()
        run = ProjectRoutineRun(
            organization_id=org_row.id,
            project_id=project_row.id,
            routine_id=routine.id,
            request_key=f"runtime-{uuid.uuid4().hex[:16]}",
            status="queued",
            trigger="manual",
            agent_public_id=agents["alpha"].public_id,
            agent_name=agents["alpha"].name,
            target_chat_session_id=uuid.UUID(chat["id"]),
            channel="routine:test",
            prompt="Coordinate peer work.",
        )
        session.add(run)
        session.flush()
        stages = []
        for order, (key, agent_key, stage_key, status) in enumerate(
            (("research", "alpha", "research", "ready"), ("draft", "beta", "draft", "pending"))
        ):
            stage = ProjectRoutineRunStage(
                organization_id=org_row.id,
                project_id=project_row.id,
                run_id=run.id,
                routine_id=routine.id,
                phase_key=stage_key,
                stage_key=stage_key,
                phase_order=order,
                stage_order=0,
                phase_name=stage_key.title(),
                stage_name=stage_key.title(),
                stage_snapshot={
                    "agent_public_id": agents[agent_key].public_id,
                    "agent_name": agents[agent_key].name,
                },
                status=status,
                waiting_reason="",
                attempt=0,
                created_at=now,
                updated_at=now,
            )
            session.add(stage)
            stages.append((key, stage))
        session.commit()
        return {
            "user_id": user["id"],
            "organization_id": organization["id"],
            "organization_public_id": org_row.public_id,
            "project_id": project["id"],
            "project_public_id": project_row.project_public_id,
            "chat_session_id": chat["id"],
            "alpha_public_id": agents["alpha"].public_id,
            "beta_public_id": agents["beta"].public_id,
            "routine_id": str(routine.id),
            "run_id": str(run.id),
            "stage_research_id": str(stages[0][1].id),
            "stage_draft_id": str(stages[1][1].id),
        }


def _enroll_and_register(store: SqlAlchemyRuntimeProtocolStore, postgres_db, seed, *, agent_key="alpha", now=None):
    now = time.time() if now is None else now
    binding_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        actor_user_id=seed["user_id"],
    )
    enrollment = store.enroll_host(
        enrollment_secret=grant.enrollment_secret,
        installation_id=str(uuid.uuid4()),
        machine_label="Runtime test host",
        runtime_version="1.0.0",
        platform="windows",
        capabilities=sorted(FOUNDATION_CAPABILITIES),
        idempotency_key=f"enroll-{uuid.uuid4().hex}",
        now=now,
    )
    agent_public_id = seed["alpha_public_id"] if agent_key == "alpha" else seed["beta_public_id"]
    registration = store.register_runtime(
        host_credential=enrollment["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=agent_public_id,
        room_session_id=seed["chat_session_id"],
        harness_profile_id="codex",
        idempotency_key=f"register-{uuid.uuid4().hex}",
        now=now,
    )
    auth = store.authenticate_access_token(access_token=registration["access_token"], now=now)
    return binding_service, enrollment, registration, auth


def _worker(store, postgres_db, seed, auth, stage_id, *, agent_key="alpha", now=None, context=None, required_inputs=None):
    now = time.time() if now is None else now
    agent_public_id = seed["alpha_public_id"] if agent_key == "alpha" else seed["beta_public_id"]
    attempt = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=stage_id,
        context=context or {"prompt": "Work on the stage", "agent_public_id": agent_public_id},
        agent_public_id=agent_public_id,
        required_inputs=required_inputs,
        now=now,
    )
    claimed = store.claim_attempt(
        runtime_registration_id=auth.registration_id,
        lease_seconds=120,
        idempotency_key=f"claim-{uuid.uuid4().hex}",
        now=now,
    )
    assert claimed is not None and claimed["attempt_id"] == attempt["attempt_id"]
    return claimed


def test_enrollment_replay_canonical_binding_and_revoke_invalidates_descendants(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    binding_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        actor_user_id=seed["user_id"],
    )
    installation_id = str(uuid.uuid4())
    enrollment_key = "enroll-replay-key"
    first = store.enroll_host(
        enrollment_secret=grant.enrollment_secret,
        installation_id=installation_id,
        machine_label="Replay host",
        runtime_version="1.0.0",
        platform="windows",
        capabilities=sorted(FOUNDATION_CAPABILITIES),
        idempotency_key=enrollment_key,
        now=now,
    )
    second = store.enroll_host(
        enrollment_secret=grant.enrollment_secret,
        installation_id=installation_id,
        machine_label="Replay host",
        runtime_version="1.0.0",
        platform="windows",
        capabilities=sorted(FOUNDATION_CAPABILITIES),
        idempotency_key=enrollment_key,
        now=now + 1,
    )
    assert first["host_id"] == second["host_id"]
    assert first["local_runtime_binding_id"] == second["local_runtime_binding_id"]
    assert first["host_credential"] != second["host_credential"]
    with _raises_code("scope_denied"):
        store.authenticate_host_credential(host_credential=first["host_credential"], now=now + 2)
    assert store.authenticate_host_credential(host_credential=second["host_credential"], now=now + 2)["host_id"] == first["host_id"]
    with Session(postgres_db) as session:
        host = session.scalar(select(RuntimeHost).where(RuntimeHost.public_id == first["host_public_id"]))
        assert host is not None
        binding = session.get(LocalRuntimeBinding, host.local_runtime_binding_id)
        assert binding is not None
        assert binding.credential_hash == hashlib.sha256(second["host_credential"].encode()).hexdigest()
        assert binding.credential_hash != second["host_credential"]
        idem = session.scalar(
            select(RuntimeIdempotencyRecord).where(
                RuntimeIdempotencyRecord.scope_kind == "enroll",
                RuntimeIdempotencyRecord.operation == "enroll",
            )
        )
        assert idem is not None
        assert second["host_credential"] not in json.dumps(idem.response_json)
    registration = store.register_runtime(
        host_credential=second["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=seed["alpha_public_id"],
        room_session_id=seed["chat_session_id"],
        harness_profile_id="codex",
        idempotency_key="register-host-revoke",
        now=now + 2,
    )
    auth = store.authenticate_access_token(access_token=registration["access_token"], now=now + 2)
    store.append_stream_event(
        registration_id=auth.registration_id,
        event_type="runtime.ready",
        now=now + 2,
    )
    # AM-01: same named agent cannot get a second live registration in another room.
    with _raises_code("runtime_active"):
        store.register_runtime(
            host_credential=second["host_credential"],
            organization_public_id=seed["organization_public_id"],
            project_public_id=seed["project_public_id"],
            agent_public_id=seed["alpha_public_id"],
            room_session_id=seed["chat_session_id"],
            harness_profile_id="codex",
            idempotency_key="register-second",
            now=now + 3,
        )
    # Existing canonical binding revoke kills descendant auth and stream.
    binding_service.revoke_binding(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        binding_public_id=first["local_runtime_binding_id"],
        actor_user_id=seed["user_id"],
        reason="revoke test",
    )
    with _raises_code("scope_denied"):
        store.authenticate_access_token(access_token=registration["access_token"], now=now + 4)
    assert store.registration_live(registration_id=auth.registration_id, now=now + 4) is False
    with _raises_code("scope_denied"):
        store.list_stream_events(registration_id=auth.registration_id, now=now + 4)


def test_registration_and_refresh_idempotency_rotate_without_secret_cache(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    binding_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"], project_id=seed["project_id"], actor_user_id=seed["user_id"]
    )
    enrollment = store.enroll_host(
        enrollment_secret=grant.enrollment_secret,
        installation_id=str(uuid.uuid4()),
        machine_label="Rotate host",
        runtime_version="1.0.0",
        platform="windows",
        idempotency_key="enroll-rotate",
        now=now,
    )
    payload = dict(
        host_credential=enrollment["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=seed["alpha_public_id"],
        room_session_id=seed["chat_session_id"],
        harness_profile_id="codex",
        idempotency_key="register-rotate",
        now=now,
    )
    first = store.register_runtime(**payload)
    second = store.register_runtime(**{**payload, "now": now + 1})
    assert first["runtime_registration_id"] == second["runtime_registration_id"]
    assert first["access_token"] != second["access_token"]
    with _raises_code("scope_denied"):
        store.authenticate_access_token(access_token=first["access_token"], now=now + 2)
    auth = store.authenticate_access_token(access_token=second["access_token"], now=now + 2)
    with Session(postgres_db) as session:
        tokens = session.scalars(select(RuntimeToken)).all()
        assert any(row.token_hash == hashlib.sha256(second["access_token"].encode()).hexdigest() for row in tokens)
        assert all(row.token_hash not in {second["access_token"], second["refresh_token"]} for row in tokens)
        idem = session.scalar(
            select(RuntimeIdempotencyRecord).where(RuntimeIdempotencyRecord.operation == "register")
        )
        assert idem is not None
        blob = json.dumps(idem.response_json)
        assert second["access_token"] not in blob and second["refresh_token"] not in blob
    # Refresh rotation and lost-response replay with the same key.
    refreshed = store.refresh_registration(
        runtime_registration_id=auth.registration_id,
        refresh_token=second["refresh_token"],
        idempotency_key="refresh-1",
        now=now + 3,
    )
    replayed = store.refresh_registration(
        runtime_registration_id=auth.registration_id,
        refresh_token=second["refresh_token"],
        idempotency_key="refresh-1",
        now=now + 4,
    )
    assert refreshed["runtime_registration_id"] == replayed["runtime_registration_id"] == auth.registration_id
    assert refreshed["access_token"] != replayed["access_token"]
    with _raises_code("scope_denied"):
        store.authenticate_access_token(access_token=refreshed["access_token"], now=now + 5)
    store.authenticate_access_token(access_token=replayed["access_token"], now=now + 5)
    with Session(postgres_db) as session:
        idem = session.scalar(
            select(RuntimeIdempotencyRecord).where(RuntimeIdempotencyRecord.operation == "refresh")
        )
        assert idem is not None and replayed["refresh_token"] not in json.dumps(idem.response_json)
    # Consumed refresh token with a different key revokes the session.
    with _raises_code("invalid_refresh"):
        store.refresh_registration(
            runtime_registration_id=auth.registration_id,
            refresh_token=second["refresh_token"],
            idempotency_key="refresh-different-key",
            now=now + 6,
        )
    with _raises_code("scope_denied"):
        store.authenticate_access_token(access_token=replayed["access_token"], now=now + 7)


def test_claim_is_single_lease_authority_with_fencing_and_reclaim(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _service, _enrollment, _registration, auth = _enroll_and_register(store, postgres_db, seed, now=now)
    attempt = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Claim me", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    assert attempt["status"] == "eligible" and attempt["fence"] == 0 and attempt["attempt_number"] == 1
    claim_key = "claim-1"
    claimed = store.claim_attempt(
        runtime_registration_id=auth.registration_id, lease_seconds=60, idempotency_key=claim_key, now=now
    )
    assert claimed is not None
    assert claimed["attempt_id"] == attempt["attempt_id"]
    assert claimed["fence"] == 1 and claimed["lease_seconds"] == 60
    replay = store.claim_attempt(
        runtime_registration_id=auth.registration_id, lease_seconds=60, idempotency_key=claim_key, now=now + 5
    )
    assert replay is not None and replay["attempt_id"] == claimed["attempt_id"] and replay["fence"] == 1
    with _raises_code("runtime_busy"):
        store.claim_attempt(
            runtime_registration_id=auth.registration_id, lease_seconds=60, idempotency_key="claim-busy", now=now + 6
        )
    with _raises_code("stale_attempt"):
        store.heartbeat_attempt(auth=auth, attempt_id=claimed["attempt_id"], fence=999, now=now + 7)
    beat = store.heartbeat_attempt(auth=auth, attempt_id=claimed["attempt_id"], fence=1, now=now + 7)
    assert beat["lease_expires_at"] == pytest.approx(now + 67)
    # Lease expires; same runtime reclaims the same durable attempt with fence 2.
    reclaimed = store.claim_attempt(
        runtime_registration_id=auth.registration_id, lease_seconds=60, idempotency_key="claim-reclaim", now=now + 80
    )
    assert reclaimed is not None
    assert reclaimed["attempt_id"] == claimed["attempt_id"]
    assert reclaimed["attempt_number"] == 1 and reclaimed["fence"] == 2
    # A replay tied to the retired fence must stay stale even though the same
    # registration now holds a newer fence on the same durable attempt.
    with _raises_code("stale_attempt"):
        store.claim_attempt(
            runtime_registration_id=auth.registration_id,
            lease_seconds=60,
            idempotency_key=claim_key,
            now=now + 80,
        )
    with _raises_code("stale_attempt"):
        store.heartbeat_attempt(auth=auth, attempt_id=claimed["attempt_id"], fence=1, now=now + 81)
    with _raises_code("stale_attempt"):
        store.read_inbox(
            auth=auth,
            attempt_id=claimed["attempt_id"],
            fence=1,
            idempotency_key="stale-read",
            now=now + 81,
        )
    assert store.heartbeat_attempt(auth=auth, attempt_id=claimed["attempt_id"], fence=2, now=now + 81)["fence"] == 2
    with Session(postgres_db) as session:
        row = session.execute(
            text(
                "SELECT lease_fence, current_attempt_id FROM project_routine_run_stages WHERE id=:id"
            ),
            {"id": uuid.UUID(seed["stage_research_id"])},
        ).mappings().one()
        assert row["lease_fence"] == 2 and str(row["current_attempt_id"]) == claimed["attempt_id"]


def test_registration_room_boundary_controls_claim_and_active_attempt_authorization(postgres_db):
    from dataclasses import replace
    from app.stores.identity_db import SqlAlchemyIdentityStore

    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    identity = SqlAlchemyIdentityStore(postgres_db)
    room_two = identity.create_chat_session(
        organization_id=seed["organization_id"],
        created_by_user_id=seed["user_id"],
        title="Second room in same project",
        mode="scratch",
        project_id=seed["project_id"],
    )
    with Session(postgres_db) as session:
        run_two = ProjectRoutineRun(
            organization_id=uuid.UUID(seed["organization_id"]),
            project_id=uuid.UUID(seed["project_id"]),
            routine_id=uuid.UUID(seed["routine_id"]),
            request_key=f"runtime-room2-{uuid.uuid4().hex[:16]}",
            status="queued",
            trigger="manual",
            agent_public_id=seed["beta_public_id"],
            agent_name="beta",
            target_chat_session_id=uuid.UUID(room_two["id"]),
            channel="routine:test",
            prompt="Work only in room two.",
        )
        session.add(run_two)
        session.flush()
        stage_two = ProjectRoutineRunStage(
            organization_id=uuid.UUID(seed["organization_id"]),
            project_id=uuid.UUID(seed["project_id"]),
            run_id=run_two.id,
            routine_id=uuid.UUID(seed["routine_id"]),
            phase_key="room-two",
            stage_key="room-two",
            phase_order=0,
            stage_order=0,
            phase_name="Room two",
            stage_name="Room two",
            stage_snapshot={"agent_public_id": seed["beta_public_id"], "agent_name": "beta"},
            status="ready",
            waiting_reason="",
            attempt=0,
            created_at=now,
            updated_at=now,
        )
        session.add(stage_two)
        session.commit()
        run_two_id = str(run_two.id)
        stage_two_id = str(stage_two.id)

    binding_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"], project_id=seed["project_id"], actor_user_id=seed["user_id"]
    )
    enrollment = store.enroll_host(
        enrollment_secret=grant.enrollment_secret,
        installation_id=str(uuid.uuid4()),
        machine_label="Room boundary host",
        runtime_version="1.0.0",
        platform="windows",
        idempotency_key="enroll-room-boundary",
        now=now,
    )
    beta_room_one = store.register_runtime(
        host_credential=enrollment["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=seed["beta_public_id"],
        room_session_id=seed["chat_session_id"],
        harness_profile_id="codex",
        idempotency_key="register-beta-room1",
        now=now,
    )
    auth_room_one = store.authenticate_access_token(access_token=beta_room_one["access_token"], now=now)
    room_two_attempt = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=run_two_id,
        run_stage_id=stage_two_id,
        context={"prompt": "Room two work", "agent_public_id": seed["beta_public_id"]},
        now=now,
    )
    # Registration bound to room one must not claim the room-two attempt.
    assert store.claim_attempt(
        runtime_registration_id=auth_room_one.registration_id,
        lease_seconds=60,
        idempotency_key="claim-room1-none",
        now=now,
    ) is None
    store.revoke_registration(runtime_registration_id=auth_room_one.registration_id, now=now + 1)
    beta_room_two = store.register_runtime(
        host_credential=enrollment["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=seed["beta_public_id"],
        room_session_id=room_two["id"],
        harness_profile_id="codex",
        idempotency_key="register-beta-room2",
        now=now + 2,
    )
    auth_room_two = store.authenticate_access_token(access_token=beta_room_two["access_token"], now=now + 2)
    claimed = store.claim_attempt(
        runtime_registration_id=auth_room_two.registration_id,
        lease_seconds=60,
        idempotency_key="claim-room2",
        now=now + 2,
    )
    assert claimed is not None and claimed["attempt_id"] == room_two_attempt["attempt_id"]
    # Active-attempt authorization also enforces the declared room boundary.
    wrong_room_auth = replace(auth_room_two, room_session_id=seed["chat_session_id"])
    with _raises_code("scope_denied"):
        store.read_inbox(
            auth=wrong_room_auth,
            attempt_id=claimed["attempt_id"],
            fence=claimed["fence"],
            idempotency_key="read-wrong-room",
            now=now + 3,
        )


def test_fetched_is_not_received_receipt_is_unique_and_required_input_blocks(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _service, _enrollment, _registration, auth_alpha = _enroll_and_register(
        store, postgres_db, seed, agent_key="alpha", now=now
    )
    _service2, _enrollment2, _registration2, auth_beta = _enroll_and_register(
        store, postgres_db, seed, agent_key="beta", now=now
    )
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Alpha sends peer input", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    stage_alpha = store.claim_attempt(
        runtime_registration_id=auth_alpha.registration_id,
        lease_seconds=120,
        idempotency_key="claim-alpha",
        now=now,
    )
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_draft_id"],
        context={"prompt": "Beta waits for input", "agent_public_id": seed["beta_public_id"]},
        now=now,
    )
    stage_beta = store.claim_attempt(
        runtime_registration_id=auth_beta.registration_id,
        lease_seconds=120,
        idempotency_key="claim-beta",
        now=now,
    )
    assert stage_alpha is not None and stage_beta is not None
    sent = store.send_peer_message(
        auth=auth_alpha,
        attempt_id=stage_alpha["attempt_id"],
        fence=1,
        idempotency_key="send-1",
        recipient_agent_public_id=seed["beta_public_id"],
        content="PEER_INPUT_42: use the durable inbox",
        now=now + 1,
    )
    with Session(postgres_db) as session:
        assert session.scalar(select(ProjectRoutineMessageReceipt)) is None
    inbox = store.read_inbox(
        auth=auth_beta,
        attempt_id=stage_beta["attempt_id"],
        fence=1,
        idempotency_key="read-beta-1",
        now=now + 2,
    )
    assert len(inbox["messages"]) == 1
    message = inbox["messages"][0]
    assert message["message_id"] == sent["message_id"]
    assert message["delivery_status"] == "fetched" and message["received_at"] is None and message["fetch_count"] == 1
    with Session(postgres_db) as session:
        assert session.scalar(select(ProjectRoutineMessageReceipt)) is None
        delivery = session.scalar(select(ProjectRoutineMessageDelivery))
        assert delivery is not None and delivery.status == "fetched" and delivery.received_at is None
    context = {
        "attempt_id": stage_beta["attempt_id"],
        "run_stage_id": seed["stage_draft_id"],
        "stage_key": "draft",
        "agent_public_id": seed["beta_public_id"],
        "content_sha256": hashlib.sha256(message["content"].encode()).hexdigest(),
    }
    with _raises_code("receipt_context_mismatch"):
        store.confirm_receipt(
            auth=auth_beta,
            attempt_id=stage_beta["attempt_id"],
            fence=1,
            idempotency_key="receipt-bad",
            message_id=sent["message_id"],
            basis="runtime_confirm",
            proof_ref="tool-result:1",
            context={**context, "content_sha256": "0" * 64},
            now=now + 3,
        )
    receipt = store.confirm_receipt(
        auth=auth_beta,
        attempt_id=stage_beta["attempt_id"],
        fence=1,
        idempotency_key="receipt-1",
        message_id=sent["message_id"],
        basis="runtime_confirm",
        proof_ref="tool-result:1",
        context=context,
        now=now + 4,
    )
    duplicate = store.confirm_receipt(
        auth=auth_beta,
        attempt_id=stage_beta["attempt_id"],
        fence=1,
        idempotency_key="receipt-2",
        message_id=sent["message_id"],
        basis="turn_evidence",
        proof_ref="turn-evidence:1",
        context=context,
        now=now + 5,
    )
    assert receipt["receipt_id"] == duplicate["receipt_id"]
    with Session(postgres_db) as session:
        rows = session.scalars(select(ProjectRoutineMessageReceipt)).all()
        assert len(rows) == 1
        delivery = session.scalar(select(ProjectRoutineMessageDelivery))
        assert delivery is not None and delivery.status == "received"


def test_required_input_checkpoint_waits_until_received(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _s1, _e1, _r1, auth_alpha = _enroll_and_register(store, postgres_db, seed, agent_key="alpha", now=now)
    _s2, _e2, _r2, auth_beta = _enroll_and_register(store, postgres_db, seed, agent_key="beta", now=now)
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Wait for beta input", "agent_public_id": seed["alpha_public_id"]},
        required_inputs=[
            {
                "kind": "peer_message",
                "from_agent_public_id": seed["beta_public_id"],
                "marker": "REQUIRED_ALPHA_INPUT",
                "required_after_stage_start": True,
                "timeout_seconds": 60,
            }
        ],
        now=now,
    )
    alpha_attempt = store.claim_attempt(
        runtime_registration_id=auth_alpha.registration_id,
        lease_seconds=120,
        idempotency_key="claim-alpha-wait",
        now=now,
    )
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_draft_id"],
        context={"prompt": "Beta sends input", "agent_public_id": seed["beta_public_id"]},
        now=now,
    )
    beta_attempt = store.claim_attempt(
        runtime_registration_id=auth_beta.registration_id,
        lease_seconds=120,
        idempotency_key="claim-beta-wait",
        now=now,
    )
    assert alpha_attempt is not None and beta_attempt is not None
    blocked = store.check_required_inputs(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        now=now + 1,
    )
    assert blocked["satisfied"] is False and blocked["missing"]
    beta_sent = store.send_peer_message(
        auth=auth_beta,
        attempt_id=beta_attempt["attempt_id"],
        fence=beta_attempt["fence"],
        idempotency_key="send-required",
        recipient_agent_public_id=seed["alpha_public_id"],
        content="REQUIRED_ALPHA_INPUT: answer from beta",
        now=now + 2,
    )
    alpha_inbox = store.read_inbox(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        idempotency_key="read-alpha-required",
        now=now + 3,
    )
    required_message = next(item for item in alpha_inbox["messages"] if item["message_id"] == beta_sent["message_id"])
    still_blocked = store.check_required_inputs(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        now=now + 4,
    )
    assert still_blocked["satisfied"] is False
    store.confirm_receipt(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        idempotency_key="receipt-alpha-required",
        message_id=beta_sent["message_id"],
        basis="runtime_confirm",
        proof_ref="tool-result:2",
        context={
            "attempt_id": alpha_attempt["attempt_id"],
            "run_stage_id": seed["stage_research_id"],
            "stage_key": "research",
            "agent_public_id": seed["alpha_public_id"],
            "content_sha256": hashlib.sha256(required_message["content"].encode()).hexdigest(),
        },
        now=now + 5,
    )
    receipt_missing_action = store.check_required_inputs(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        now=now + 5.5,
    )
    assert receipt_missing_action["satisfied"] is False
    assert receipt_missing_action["missing"][0]["reason"] == "not_acted_on"
    store.record_action(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        idempotency_key="action-alpha-required",
        action_id="required-input-action",
        kind="required_input_used",
        outcome="succeeded",
        result_ref="artifact:required-input",
        input_message_ids=[beta_sent["message_id"]],
        now=now + 5.75,
    )
    ready = store.check_required_inputs(
        auth=auth_alpha,
        attempt_id=alpha_attempt["attempt_id"],
        fence=alpha_attempt["fence"],
        now=now + 6,
    )
    assert ready["satisfied"] is True and ready["missing"] == []

def test_action_records_failed_denied_and_decision_persistence(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _service, _enrollment, _registration, auth = _enroll_and_register(store, postgres_db, seed, now=now)
    claimed = _worker(store, postgres_db, seed, auth, seed["stage_research_id"], now=now)
    fence = claimed["fence"]
    with _raises_code("invalid_request"):
        store.record_action(
            auth=auth,
            attempt_id=claimed["attempt_id"],
            fence=fence,
            idempotency_key="action-missing-result",
            action_id="a0",
            kind="file_write",
            outcome="succeeded",
            result_ref=None,
            now=now + 1,
        )
    with _raises_code("invalid_request"):
        store.record_action(
            auth=auth,
            attempt_id=claimed["attempt_id"],
            fence=fence,
            idempotency_key="action-missing-reason",
            action_id="a1",
            kind="file_write",
            outcome="denied",
            failure_reason=None,
            now=now + 1,
        )
    succeeded = store.record_action(
        auth=auth,
        attempt_id=claimed["attempt_id"],
        fence=fence,
        idempotency_key="action-success",
        action_id="act-success",
        kind="file_write",
        tool_call_id="call-1",
        outcome="succeeded",
        result_ref="artifact:sha256:abc",
        provenance="verified_host_product",
        evidence={"path": "result.md"},
        now=now + 2,
    )
    denied = store.record_action(
        auth=auth,
        attempt_id=claimed["attempt_id"],
        fence=fence,
        idempotency_key="action-denied",
        action_id="act-denied",
        kind="shell",
        tool_call_id="call-2",
        outcome="denied",
        failure_reason="policy denied command",
        provenance="verified_host_product",
        evidence={"policy": "deny"},
        now=now + 3,
    )
    assert succeeded["outcome"] == "succeeded" and denied["outcome"] == "denied"
    with Session(postgres_db) as session:
        rows = session.scalars(select(ProjectRoutineAction)).all()
        assert {row.action_id for row in rows} == {"act-success", "act-denied"}
    decision = store.record_decision(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        routine_id=seed["routine_id"],
        run_id=seed["run_id"],
        actor_kind="human",
        actor_user_id=seed["user_id"],
        actor_id=seed["user_id"],
        actor_role="owner",
        outcome="approve run output",
        basis_refs=[{"kind": "action", "id": succeeded["action_record_id"]}],
        now=now + 4,
    )
    assert decision["outcome"] == "approve run output"
    with _raises_code("not_found"):
        store.record_decision(
            organization_id=seed["organization_id"],
            project_id=seed["project_id"],
            routine_id=str(uuid.uuid4()),
            run_id=seed["run_id"],
            actor_kind="human",
            actor_user_id=seed["user_id"],
            actor_id=seed["user_id"],
            actor_role="owner",
            outcome="should fail",
            now=now + 5,
        )
    with Session(postgres_db) as session:
        assert session.scalar(select(ProjectRoutineDecision).where(ProjectRoutineDecision.id == uuid.UUID(decision["decision_id"]))) is not None


def test_attempt_mutation_rechecks_live_binding_inside_transaction(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    binding_service, enrollment, _registration, auth = _enroll_and_register(
        store, postgres_db, seed, now=now
    )
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Revocation race check", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    claimed = store.claim_attempt(
        runtime_registration_id=auth.registration_id,
        lease_seconds=120,
        idempotency_key="claim-revoke-race",
        now=now,
    )
    assert claimed is not None
    binding_service.revoke_binding(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        binding_public_id=enrollment["local_runtime_binding_id"],
        actor_user_id=seed["user_id"],
        reason="revoke between route auth and write",
    )
    with _raises_code("scope_denied"):
        store.read_inbox(
            auth=auth,
            attempt_id=claimed["attempt_id"],
            fence=claimed["fence"],
            idempotency_key="read-after-revoke",
            now=now + 1,
        )
    with _raises_code("scope_denied"):
        store.heartbeat_attempt(
            auth=auth,
            attempt_id=claimed["attempt_id"],
            fence=claimed["fence"],
            now=now + 1,
        )


def test_stream_wakeup_is_room_scoped_and_overlapping_publishers_are_commit_ordered(postgres_db):
    import threading
    from app.stores.identity_db import SqlAlchemyIdentityStore

    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    identity = SqlAlchemyIdentityStore(postgres_db)
    room_two = identity.create_chat_session(
        organization_id=seed["organization_id"],
        created_by_user_id=seed["user_id"],
        title="Wakeup room two",
        mode="scratch",
        project_id=seed["project_id"],
    )
    binding_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"], project_id=seed["project_id"], actor_user_id=seed["user_id"]
    )
    enrollment = store.enroll_host(
        enrollment_secret=grant.enrollment_secret,
        installation_id=str(uuid.uuid4()),
        machine_label="Wakeup host",
        runtime_version="1.0.0",
        platform="windows",
        idempotency_key="enroll-wakeup",
        now=now,
    )
    alpha = store.register_runtime(
        host_credential=enrollment["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=seed["alpha_public_id"],
        room_session_id=seed["chat_session_id"],
        harness_profile_id="codex",
        idempotency_key="register-alpha-wakeup",
        now=now,
    )
    beta = store.register_runtime(
        host_credential=enrollment["host_credential"],
        organization_public_id=seed["organization_public_id"],
        project_public_id=seed["project_public_id"],
        agent_public_id=seed["beta_public_id"],
        room_session_id=room_two["id"],
        harness_profile_id="codex",
        idempotency_key="register-beta-wakeup",
        now=now,
    )
    auth_alpha = store.authenticate_access_token(access_token=alpha["access_token"], now=now)
    auth_beta = store.authenticate_access_token(access_token=beta["access_token"], now=now)
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Send wakeup in room one", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    claimed = store.claim_attempt(
        runtime_registration_id=auth_alpha.registration_id,
        lease_seconds=120,
        idempotency_key="claim-wakeup",
        now=now,
    )
    assert claimed is not None
    store.send_peer_message(
        auth=auth_alpha,
        attempt_id=claimed["attempt_id"],
        fence=claimed["fence"],
        idempotency_key="send-room-one",
        recipient_agent_public_id=seed["beta_public_id"],
        content="room one only",
        now=now + 1,
    )
    # Beta's only registration is for room two; the room-one send must not enqueue a wakeup for it.
    assert store.list_stream_events(registration_id=auth_beta.registration_id, now=now + 2) == []

    # Deterministic overlapping publishers: A holds the stream transaction lock
    # while B tries to publish; B must commit with a higher id only after A.
    publisher_a = Session(postgres_db)
    publisher_a.begin()
    try:
        store.append_stream_event_in_session(
            publisher_a,
            organization_id=uuid.UUID(seed["organization_id"]),
            project_id=uuid.UUID(seed["project_id"]),
            agent_public_id=seed["alpha_public_id"],
            room_session_id=seed["chat_session_id"],
            event_type="inbox.item",
            resource_type="message",
            resource_id="first",
            payload_ids={"message_id": "first"},
            now=now + 3,
        )
        publisher_a.flush()
        first_id = int(
            publisher_a.execute(
                text(
                    "SELECT id FROM runtime_stream_events WHERE registration_id=:reg "
                    "ORDER BY id DESC LIMIT 1"
                ),
                {"reg": uuid.UUID(auth_alpha.registration_id)},
            ).scalar_one()
        )
        result_box: dict[str, object] = {}
        started = threading.Event()

        def _publish_b():
            started.set()
            result_box["event"] = store.append_stream_event(
                registration_id=auth_alpha.registration_id,
                event_type="peer.message",
                resource_type="message",
                resource_id="second",
                payload_ids={"message_id": "second"},
                now=now + 4,
            )

        thread = threading.Thread(target=_publish_b, daemon=True)
        thread.start()
        started.wait(timeout=2)
        time.sleep(0.3)
        assert thread.is_alive(), "second publisher must wait for the first publisher's commit"
        publisher_a.commit()
        thread.join(timeout=5)
        assert not thread.is_alive()
        second = result_box["event"]
        assert isinstance(second, dict) and int(second["id"]) > first_id
    finally:
        if publisher_a.in_transaction():
            publisher_a.rollback()
        publisher_a.close()
    events = store.list_stream_events(
        registration_id=auth_alpha.registration_id, after_id=first_id, now=now + 5
    )
    assert any(int(item["id"]) == int(second["id"]) for item in events)


def test_overlapping_inbox_sends_are_commit_ordered_and_cursor_recovers_everything(postgres_db):
    import threading

    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _s1, _e1, _r1, auth_alpha = _enroll_and_register(store, postgres_db, seed, agent_key="alpha", now=now)
    _s2, _e2, _r2, auth_beta = _enroll_and_register(store, postgres_db, seed, agent_key="beta", now=now)
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Alpha sends", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_draft_id"],
        context={"prompt": "Beta sends", "agent_public_id": seed["beta_public_id"]},
        now=now,
    )
    alpha_attempt = store.claim_attempt(
        runtime_registration_id=auth_alpha.registration_id,
        lease_seconds=120,
        idempotency_key="claim-overlap-alpha",
        now=now,
    )
    beta_attempt = store.claim_attempt(
        runtime_registration_id=auth_beta.registration_id,
        lease_seconds=120,
        idempotency_key="claim-overlap-beta",
        now=now,
    )
    assert alpha_attempt is not None and beta_attempt is not None
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []
    sent_alpha_to_beta: list[str] = []
    lock = threading.Lock()

    def _send(auth, attempt, recipient, content, key):
        try:
            barrier.wait(timeout=5)
            response = store.send_peer_message(
                auth=auth,
                attempt_id=attempt["attempt_id"],
                fence=attempt["fence"],
                idempotency_key=key,
                recipient_agent_public_id=recipient,
                content=content,
                now=now + 1,
            )
            with lock:
                if recipient == seed["beta_public_id"]:
                    sent_alpha_to_beta.append(response["message_id"])
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [
        threading.Thread(
            target=_send,
            args=(auth_alpha, alpha_attempt, seed["beta_public_id"], "alpha-to-beta-1", "overlap-a1"),
        ),
        threading.Thread(
            target=_send,
            args=(auth_alpha, alpha_attempt, seed["beta_public_id"], "alpha-to-beta-2", "overlap-a2"),
        ),
        threading.Thread(
            target=_send,
            args=(auth_beta, beta_attempt, seed["alpha_public_id"], "beta-to-alpha-1", "overlap-b1"),
        ),
        threading.Thread(
            target=_send,
            args=(auth_beta, beta_attempt, seed["alpha_public_id"], "beta-to-alpha-2", "overlap-b2"),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    with Session(postgres_db) as session:
        sequences = [
            int(row[0])
            for row in session.execute(
                text(
                    "SELECT inbox_sequence FROM project_routine_run_messages "
                    "WHERE run_id=:run_id AND inbox_sequence IS NOT NULL ORDER BY inbox_sequence"
                ),
                {"run_id": uuid.UUID(seed["run_id"])},
            ).all()
        ]
        assert sequences == [1, 2, 3, 4]
    recovered: list[str] = []
    cursor = None
    for page in range(5):
        inbox = store.read_inbox(
            auth=auth_beta,
            attempt_id=beta_attempt["attempt_id"],
            fence=beta_attempt["fence"],
            idempotency_key=f"read-overlap-page-{page}",
            after_cursor=cursor,
            limit=1,
            now=now + 2 + page,
        )
        if not inbox["messages"]:
            break
        assert len(inbox["messages"]) == 1
        recovered.append(inbox["messages"][0]["message_id"])
        cursor = inbox["cursor"]
    assert set(recovered) == set(sent_alpha_to_beta)
    assert len(recovered) == len(set(recovered)) == 2
    # Reciprocal senders both retain their messages too.
    alpha_recovered: list[str] = []
    alpha_cursor = None
    for page in range(5):
        inbox = store.read_inbox(
            auth=auth_alpha,
            attempt_id=alpha_attempt["attempt_id"],
            fence=alpha_attempt["fence"],
            idempotency_key=f"read-alpha-overlap-page-{page}",
            after_cursor=alpha_cursor,
            limit=1,
            now=now + 10 + page,
        )
        if not inbox["messages"]:
            break
        alpha_recovered.append(inbox["messages"][0]["message_id"])
        alpha_cursor = inbox["cursor"]
    assert len(alpha_recovered) == 2 and len(set(alpha_recovered)) == 2


def test_stream_event_cursor_only_ids_and_schema_constraints(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _service, _enrollment, registration, auth = _enroll_and_register(store, postgres_db, seed, now=now)
    first = store.append_stream_event(
        registration_id=auth.registration_id,
        event_type="run.state_changed",
        resource_type="run",
        resource_id=seed["run_id"],
        payload_ids={"run_id": seed["run_id"]},
        now=now + 1,
    )
    second = store.append_stream_event(
        registration_id=auth.registration_id,
        event_type="inbox.item",
        resource_type="message",
        resource_id="msg-1",
        payload_ids={"message_id": "msg-1"},
        now=now + 2,
    )
    events = store.list_stream_events(registration_id=auth.registration_id, after_id=first["id"], now=now + 3)
    assert [ev["id"] for ev in events] == [second["id"]]
    assert set(events[0]) == {"id", "event", "resource_type", "resource_id", "payload_ids", "created_at"}
    assert "content" not in events[0]
    with postgres_db.connect() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        for name in (
            "runtime_hosts",
            "runtime_registrations",
            "runtime_tokens",
            "runtime_idempotency_records",
            "project_routine_stage_attempts",
            "runtime_stream_events",
            "project_routine_message_deliveries",
            "project_routine_message_receipts",
            "project_routine_actions",
            "project_routine_decisions",
        ):
            assert name in tables
        unique = connection.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_runtime_registrations_one_active_agent'"
            )
        ).scalar_one()
        assert "UNIQUE" in unique and "WHERE" in unique


def test_one_use_grant_redeems_once_across_rest_and_grpc_paths(postgres_db):
    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    binding_service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    now = time.time()
    phase3_caps = sorted(FOUNDATION_CAPABILITIES | {
        "runtime_claim", "runtime_inbox", "runtime_peer_send", "runtime_receipt_confirm",
        "runtime_action_report", "runtime_complete_fail_release", "runtime_mcp_proxy",
        "runtime_harness_codex", "runtime_harness_hermes", "runtime_action_capture_acp",
    })
    # REST first, then legacy gRPC redemption of the same one-use grant fails.
    rest_grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"], project_id=seed["project_id"], actor_user_id=seed["user_id"],
    )
    enrolled = store.enroll_host(
        enrollment_secret=rest_grant.enrollment_secret,
        installation_id=str(uuid.uuid4()), machine_label="REST first", runtime_version="1.0.0",
        platform="windows", capabilities=phase3_caps, idempotency_key="rest-first-grant", now=now,
    )
    assert enrolled["host_id"]
    with pytest.raises(EnrollmentDeniedError):
        binding_service.redeem_enrollment(
            enrollment_secret=rest_grant.enrollment_secret,
            installation_id=str(uuid.uuid4()), machine_label="gRPC second", runtime_platform="windows",
            runtime_version="1.0.0", protocol_version=1, capabilities=FOUNDATION_CAPABILITIES,
        )
    # gRPC first, then REST enrollment of the same one-use grant fails.
    grpc_grant = binding_service.create_enrollment(
        organization_id=seed["organization_id"], project_id=seed["project_id"], actor_user_id=seed["user_id"],
    )
    redeemed = binding_service.redeem_enrollment(
        enrollment_secret=grpc_grant.enrollment_secret,
        installation_id=str(uuid.uuid4()), machine_label="gRPC first", runtime_platform="windows",
        runtime_version="1.0.0", protocol_version=1, capabilities=FOUNDATION_CAPABILITIES,
    )
    assert redeemed.binding.binding_public_id
    with _raises_code("enrollment_denied"):
        store.enroll_host(
            enrollment_secret=grpc_grant.enrollment_secret,
            installation_id=str(uuid.uuid4()), machine_label="REST second", runtime_version="1.0.0",
            platform="windows", capabilities=phase3_caps, idempotency_key="rest-second-grant", now=now + 1,
        )


def test_claim_overlapping_eligible_runs_same_agent_serializes_without_double_claim(postgres_db):
    from concurrent.futures import ThreadPoolExecutor
    from app.stores.routines_db import ProjectRoutineRunStage as RunStage

    seed = _seed_scope(postgres_db)
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    now = time.time()
    _service, _enrollment, _registration, auth = _enroll_and_register(store, postgres_db, seed, now=now)
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "First alpha eligible", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    with Session(postgres_db) as session:
        from app.stores.routines_db import ProjectRoutine, ProjectRoutineRun

        routine = session.get(ProjectRoutine, uuid.UUID(seed["routine_id"]))
        assert routine is not None
        second_run = ProjectRoutineRun(
            id=uuid.uuid4(),
            organization_id=routine.organization_id,
            project_id=routine.project_id,
            routine_id=routine.id,
            request_key=f"runtime-overlap-{uuid.uuid4().hex[:12]}",
            status="queued",
            trigger="manual",
            agent_public_id=seed["alpha_public_id"],
            agent_name=routine.agent_name,
            target_chat_session_id=routine.target_chat_session_id,
            channel=f"routine:{routine.id}",
            prompt="Second alpha eligible",
            created_at=now + 1,
        )
        session.add(second_run)
        session.flush()
        second_stage = RunStage(
            id=uuid.uuid4(),
            organization_id=routine.organization_id,
            project_id=routine.project_id,
            run_id=second_run.id,
            routine_id=routine.id,
            phase_key="research",
            stage_key="research",
            phase_order=0,
            stage_order=0,
            phase_name="Research",
            stage_name="Research",
            stage_snapshot={"agent_public_id": seed["alpha_public_id"], "agent_name": routine.agent_name},
            status="ready",
            waiting_reason="",
            attempt=0,
            created_at=now + 1,
            updated_at=now + 1,
        )
        session.add(second_stage)
        session.commit()
        second_run_id, second_stage_id = str(second_run.id), str(second_stage.id)
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=second_run_id,
        run_stage_id=second_stage_id,
        context={"prompt": "Second alpha eligible", "agent_public_id": seed["alpha_public_id"]},
        now=now + 2,
    )

    def claim(key: str):
        try:
            return ("ok", store.claim_attempt(
                runtime_registration_id=auth.registration_id,
                lease_seconds=60,
                idempotency_key=key,
                now=now + 3,
            ))
        except RuntimeProtocolError as exc:
            return ("error", exc.code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("overlap-a", "overlap-b")))
    successes = [value for kind, value in results if kind == "ok" and value is not None]
    errors = [value for kind, value in results if kind == "error"]
    assert len(successes) == 1
    assert len(errors) == 1 and errors[0] == "runtime_busy"
    with Session(postgres_db) as session:
        active = session.execute(
            text(
                "SELECT count(*) FROM project_routine_stage_attempts "
                "WHERE lease_runtime_registration_id=:reg AND status='running'"
            ),
            {"reg": uuid.UUID(auth.registration_id)},
        ).scalar_one()
        assert active == 1
