from __future__ import annotations

import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.local_runtime_bindings import (
    EnrollmentDeniedError,
    FOUNDATION_CAPABILITIES,
    LocalRuntimeBindingService,
    OutOfOrderClientFrameError,
    RevokedBindingError,
    ScopeMismatchError,
    ServerCursorError,
)
from app.local_runtime_gateway.frames import server_frame_from_outbox
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from pdo.local_runtime.v1 import control_pb2


def _seed_scope(postgres_db, suffix: str = "primary"):
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(
        email=f"local-runtime-{suffix}-{uuid.uuid4().hex}@example.test",
        display_name="Local Runtime Owner",
    )
    organization = identity.create_organization(
        name=f"Local Runtime {suffix} {uuid.uuid4().hex[:8]}",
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
        name=f"Runtime {suffix}",
    )
    return user, organization, project


def _redeem(service: LocalRuntimeBindingService, enrollment_secret: str, installation_id: str):
    return service.redeem_enrollment(
        enrollment_secret=enrollment_secret,
        installation_id=installation_id,
        machine_label="Windows workstation",
        runtime_platform="windows",
        runtime_version="0.1.0",
        protocol_version=1,
        capabilities=tuple(sorted(FOUNDATION_CAPABILITIES)),
    )


def test_enrollment_is_ten_minutes_hash_only_and_repr_safe(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    fixed_now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    service = LocalRuntimeBindingService(
        SqlAlchemyLocalRuntimeBindingStore(postgres_db),
        clock=lambda: fixed_now,
    )

    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    assert grant.expires_at == fixed_now + timedelta(minutes=10)
    assert grant.enrollment_secret not in repr(grant)

    with postgres_db.connect() as connection:
        stored = connection.execute(
            text("SELECT secret_hash, consumed_at FROM local_runtime_enrollments")
        ).mappings().one()
    assert stored["secret_hash"] != grant.enrollment_secret
    assert len(stored["secret_hash"]) == 64
    assert stored["consumed_at"] is None


def test_enrollment_redemption_is_atomic_single_use_and_credential_hash_only(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    store = SqlAlchemyLocalRuntimeBindingStore(postgres_db)
    service = LocalRuntimeBindingService(store)
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    installation_id = str(uuid.uuid4())

    def attempt():
        try:
            return _redeem(
                LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db)),
                grant.enrollment_secret,
                installation_id,
            )
        except EnrollmentDeniedError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _index: attempt(), range(2)))

    successes = [result for result in results if not isinstance(result, EnrollmentDeniedError)]
    denials = [result for result in results if isinstance(result, EnrollmentDeniedError)]
    assert len(successes) == 1
    assert len(denials) == 1
    redeemed = successes[0]
    assert redeemed.binding_credential not in repr(redeemed)

    with postgres_db.connect() as connection:
        row = connection.execute(
            text("SELECT credential_hash, capabilities FROM local_runtime_bindings")
        ).mappings().one()
    assert row["credential_hash"] != redeemed.binding_credential
    assert len(row["credential_hash"]) == 64
    assert set(row["capabilities"]) == FOUNDATION_CAPABILITIES


def test_binding_authentication_scope_and_safe_list_projection(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    _other_user, other_organization, other_project = _seed_scope(postgres_db, "other")
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = _redeem(service, grant.enrollment_secret, str(uuid.uuid4()))

    authenticated = service.authenticate_binding(credential=redeemed.binding_credential)
    assert authenticated.binding_public_id == redeemed.binding.binding_public_id
    assert authenticated.organization_id == organization["id"]
    assert authenticated.project_id == project["id"]
    assert authenticated.organization_public_id == organization["public_id"]
    assert authenticated.project_public_id == project["project_public_id"]

    assert len(
        service.list_bindings(
            organization_id=organization["id"],
            project_id=project["id"],
        )
    ) == 1
    assert service.list_bindings(
        organization_id=other_organization["id"],
        project_id=other_project["id"],
    ) == ()
    assert "hash" not in repr(redeemed.binding).lower()
    assert not hasattr(redeemed.binding, "credential_hash")
    assert not hasattr(redeemed.binding, "binding_credential")


def test_client_cursor_is_contiguous_idempotent_and_revocation_is_authoritative(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = _redeem(service, grant.enrollment_secret, str(uuid.uuid4()))
    binding_id = redeemed.binding.binding_public_id
    effects: list[str] = []

    first_message_id = str(uuid.uuid4())
    accepted = service.accept_client_frame(
        binding_public_id=binding_id,
        organization_id=organization["id"],
        project_id=project["id"],
        message_id=first_message_id,
        sequence=1,
        apply_effect=lambda _session: effects.append("applied"),
    )
    assert accepted.applied is True
    duplicate = service.accept_client_frame(
        binding_public_id=binding_id,
        organization_id=organization["id"],
        project_id=project["id"],
        message_id=first_message_id,
        sequence=1,
        apply_effect=lambda _session: effects.append("duplicate"),
    )
    assert duplicate.applied is False
    assert effects == ["applied"]

    second_message_id = str(uuid.uuid4())
    second = service.accept_client_frame(
        binding_public_id=binding_id,
        organization_id=organization["id"],
        project_id=project["id"],
        message_id=second_message_id,
        sequence=2,
        apply_effect=lambda _session: effects.append("second"),
    )
    assert second.applied is True
    historical_replay = service.accept_client_frame(
        binding_public_id=binding_id,
        organization_id=organization["id"],
        project_id=project["id"],
        message_id=first_message_id,
        sequence=1,
        apply_effect=lambda _session: effects.append("historical-duplicate"),
    )
    assert historical_replay.applied is False
    assert historical_replay.accepted_sequence == 2
    with pytest.raises(OutOfOrderClientFrameError):
        service.accept_client_frame(
            binding_public_id=binding_id,
            organization_id=organization["id"],
            project_id=project["id"],
            message_id=first_message_id,
            sequence=3,
        )
    assert effects == ["applied", "second"]

    with postgres_db.connect() as connection:
        receipts = connection.execute(
            text(
                """
                SELECT sequence, message_id
                FROM local_runtime_client_receipts
                ORDER BY sequence
                """
            )
        ).all()
    assert receipts == [(1, first_message_id), (2, second_message_id)]

    with pytest.raises(OutOfOrderClientFrameError):
        service.accept_client_frame(
            binding_public_id=binding_id,
            organization_id=organization["id"],
            project_id=project["id"],
            message_id=str(uuid.uuid4()),
            sequence=4,
        )
    with pytest.raises(ScopeMismatchError):
        service.accept_client_frame(
            binding_public_id=binding_id,
            organization_id=str(uuid.uuid4()),
            project_id=project["id"],
            message_id=str(uuid.uuid4()),
            sequence=3,
        )

    first = service.revoke_binding(
        organization_id=organization["id"],
        project_id=project["id"],
        binding_public_id=binding_id,
        actor_user_id=user["id"],
        reason="owner_revoked",
    )
    second = service.revoke_binding(
        organization_id=organization["id"],
        project_id=project["id"],
        binding_public_id=binding_id,
        actor_user_id=user["id"],
        reason="owner_revoked",
    )
    assert first.status == second.status == "revoked"
    assert first.revoked_at == second.revoked_at
    with pytest.raises(RevokedBindingError):
        service.authenticate_binding(credential=redeemed.binding_credential)


def test_revocation_is_one_durable_identity_bearing_sequenced_outbox_frame(
    postgres_db,
) -> None:
    user, organization, project = _seed_scope(postgres_db)
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = _redeem(service, grant.enrollment_secret, str(uuid.uuid4()))
    binding_id = redeemed.binding.binding_public_id

    first = service.revoke_binding(
        organization_id=organization["id"],
        project_id=project["id"],
        binding_public_id=binding_id,
        actor_user_id=user["id"],
        reason="owner_revoked",
    )
    second = service.revoke_binding(
        organization_id=organization["id"],
        project_id=project["id"],
        binding_public_id=binding_id,
        actor_user_id=user["id"],
        reason="owner_revoked",
    )
    rows = service.list_unacknowledged_server_frames(
        binding_public_id=binding_id,
        after_sequence=0,
    )

    assert len(rows) == 1
    row = rows[0]
    assert row.frame_kind == "revoke_notice"
    assert row.sequence == 1
    stored = control_pb2.ServerFrame.FromString(row.serialized_frame)
    assert stored.metadata.binding_id == binding_id
    assert stored.metadata.message_id == row.message_id
    assert stored.metadata.sequence == row.sequence
    assert stored.HasField("metadata")
    assert stored.revoke_notice.safe_reason == "binding revoked"
    delivered = server_frame_from_outbox(row)
    assert delivered == stored
    assert first.status == second.status == "revoked"
    assert first.revoked_at == second.revoked_at
    assert first.next_server_sequence == second.next_server_sequence == 2


def test_client_receipt_accepts_uuid_syntax_without_version_narrowing(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = _redeem(service, grant.enrollment_secret, str(uuid.uuid4()))
    uuid_v7_style = "01901234-5678-7abc-8def-0123456789ab"

    accepted = service.accept_client_frame(
        binding_public_id=redeemed.binding.binding_public_id,
        organization_id=organization["id"],
        project_id=project["id"],
        message_id=uuid_v7_style,
        sequence=1,
    )

    assert accepted.applied is True
    with postgres_db.connect() as connection:
        receipt = connection.execute(
            text(
                """
                SELECT sequence, message_id
                FROM local_runtime_client_receipts
                """
            )
        ).one()
    assert receipt == (1, uuid_v7_style)


def test_server_outbox_is_committed_sequenced_replayed_and_contiguously_acked(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = _redeem(service, grant.enrollment_secret, str(uuid.uuid4()))
    binding_id = redeemed.binding.binding_public_id

    payload_a = secrets.token_bytes(24)
    payload_b = secrets.token_bytes(24)
    first = service.enqueue_server_frame(
        binding_public_id=binding_id,
        message_id=str(uuid.uuid4()),
        frame_kind="diagnostic_request",
        serialized_frame=payload_a,
    )
    second = service.enqueue_server_frame(
        binding_public_id=binding_id,
        message_id=str(uuid.uuid4()),
        frame_kind="diagnostic_request",
        serialized_frame=payload_b,
    )
    assert (first.sequence, second.sequence) == (1, 2)
    assert [frame.serialized_frame for frame in service.list_unacknowledged_server_frames(
        binding_public_id=binding_id,
        after_sequence=0,
    )] == [payload_a, payload_b]

    with pytest.raises(ServerCursorError):
        service.acknowledge_server_sequence(
            binding_public_id=binding_id,
            acknowledged_sequence=3,
            acknowledged_message_id=str(uuid.uuid4()),
        )
    assert service.acknowledge_server_sequence(
        binding_public_id=binding_id,
        acknowledged_sequence=1,
        acknowledged_message_id=first.message_id,
    ) == 1
    remaining = service.list_unacknowledged_server_frames(
        binding_public_id=binding_id,
        after_sequence=0,
    )
    assert [frame.sequence for frame in remaining] == [2]


def test_client_ack_identity_and_application_commit_in_one_transaction(postgres_db) -> None:
    user, organization, project = _seed_scope(postgres_db)
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = _redeem(service, grant.enrollment_secret, str(uuid.uuid4()))
    binding_id = redeemed.binding.binding_public_id
    first_server_frame = service.enqueue_server_frame(
        binding_public_id=binding_id,
        message_id=str(uuid.uuid4()),
        frame_kind="diagnostic_request",
        serialized_frame=secrets.token_bytes(24),
    )
    second_server_frame = service.enqueue_server_frame(
        binding_public_id=binding_id,
        message_id=str(uuid.uuid4()),
        frame_kind="diagnostic_request",
        serialized_frame=secrets.token_bytes(24),
    )

    with pytest.raises(ServerCursorError, match="identity"):
        service.accept_client_frame(
            binding_public_id=binding_id,
            organization_id=organization["id"],
            project_id=project["id"],
            message_id=str(uuid.uuid4()),
            sequence=1,
            acknowledged_server_message_id=second_server_frame.message_id,
            acknowledged_server_sequence=first_server_frame.sequence,
        )

    def injected_failure(_session) -> None:
        raise RuntimeError("injected transaction failure")

    client_message_id = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match="injected transaction failure"):
        service.accept_client_frame(
            binding_public_id=binding_id,
            organization_id=organization["id"],
            project_id=project["id"],
            message_id=client_message_id,
            sequence=1,
            acknowledged_server_message_id=first_server_frame.message_id,
            acknowledged_server_sequence=first_server_frame.sequence,
            apply_effect=injected_failure,
        )

    with postgres_db.connect() as connection:
        binding_cursor = connection.execute(
            text(
                """
                SELECT last_accepted_client_sequence,
                       last_acknowledged_server_sequence
                FROM local_runtime_bindings
                WHERE public_id = :binding_id
                """
            ),
            {"binding_id": binding_id},
        ).one()
        receipt_count = connection.execute(
            text("SELECT count(*) FROM local_runtime_client_receipts")
        ).scalar_one()
        outbox_rows = connection.execute(
            text(
                """
                SELECT sequence, message_id
                FROM local_runtime_server_frames
                ORDER BY sequence
                """
            )
        ).all()
    assert binding_cursor == (0, 0)
    assert receipt_count == 0
    assert outbox_rows == [
        (first_server_frame.sequence, first_server_frame.message_id),
        (second_server_frame.sequence, second_server_frame.message_id),
    ]

    accepted = service.accept_client_frame(
        binding_public_id=binding_id,
        organization_id=organization["id"],
        project_id=project["id"],
        message_id=client_message_id,
        sequence=1,
        acknowledged_server_message_id=first_server_frame.message_id,
        acknowledged_server_sequence=first_server_frame.sequence,
    )
    assert accepted.applied is True
    with postgres_db.connect() as connection:
        binding_cursor = connection.execute(
            text(
                """
                SELECT last_accepted_client_sequence,
                       last_acknowledged_server_sequence
                FROM local_runtime_bindings
                WHERE public_id = :binding_id
                """
            ),
            {"binding_id": binding_id},
        ).one()
        receipts = connection.execute(
            text("SELECT sequence, message_id FROM local_runtime_client_receipts")
        ).all()
        outbox_rows = connection.execute(
            text(
                """
                SELECT sequence, message_id
                FROM local_runtime_server_frames
                ORDER BY sequence
                """
            )
        ).all()
    assert binding_cursor == (1, 1)
    assert receipts == [(1, client_message_id)]
    assert outbox_rows == [(second_server_frame.sequence, second_server_frame.message_id)]

    stale_effects: list[str] = []
    for stale_message_id in (
        second_server_frame.message_id,
        first_server_frame.message_id,
    ):
        with pytest.raises(ServerCursorError, match="durable cursor"):
            service.accept_client_frame(
                binding_public_id=binding_id,
                organization_id=organization["id"],
                project_id=project["id"],
                message_id=str(uuid.uuid4()),
                sequence=2,
                acknowledged_server_message_id=stale_message_id,
                acknowledged_server_sequence=first_server_frame.sequence,
                apply_effect=lambda _session: stale_effects.append("applied"),
            )

    with postgres_db.connect() as connection:
        binding_cursor = connection.execute(
            text(
                """
                SELECT last_accepted_client_sequence,
                       last_acknowledged_server_sequence
                FROM local_runtime_bindings
                WHERE public_id = :binding_id
                """
            ),
            {"binding_id": binding_id},
        ).one()
        receipts = connection.execute(
            text("SELECT sequence, message_id FROM local_runtime_client_receipts")
        ).all()
        outbox_rows = connection.execute(
            text(
                """
                SELECT sequence, message_id
                FROM local_runtime_server_frames
                ORDER BY sequence
                """
            )
        ).all()
    assert binding_cursor == (1, 1)
    assert receipts == [(1, client_message_id)]
    assert outbox_rows == [(second_server_frame.sequence, second_server_frame.message_id)]
    assert stale_effects == []
