from __future__ import annotations

import hashlib
import time
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.local_runtime_bindings import FOUNDATION_CAPABILITIES, LocalRuntimeBindingService
from app.routes.routines import router as routines_router
from app.routes.runtime_protocol import router as runtime_protocol_router
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from app.stores.routines_db import ProjectRoutineArtifact, ProjectRoutineRunStage, SqlAlchemyRoutineStore
from app.stores.runtime_protocol_db import (
    ProjectRoutineAction,
    ProjectRoutineMessageReceipt,
    ProjectRoutineStageAttempt,
    SqlAlchemyRuntimeProtocolStore,
)
from tests.test_runtime_protocol_postgres import _seed_scope


def _client(postgres_db):
    store = SqlAlchemyRuntimeProtocolStore(postgres_db)
    app = FastAPI()
    app.include_router(runtime_protocol_router)
    app.include_router(routines_router)
    app.state.runtime_protocol_store = store
    app.state.routine_store = SqlAlchemyRoutineStore(postgres_db)
    return TestClient(app), store, app


def _grant(postgres_db, seed):
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    return service, service.create_enrollment(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        actor_user_id=seed["user_id"],
    )


def _enroll_via_api(client, grant, *, key="api-enroll"):
    return client.post(
        "/api/runtime/v1/hosts/enroll",
        headers={"Idempotency-Key": key},
        json={
            "enrollment_secret": grant.enrollment_secret,
            "installation_id": str(uuid.uuid4()),
            "machine_label": "API test host",
            "runtime_version": "1.0.0",
            "platform": "windows",
            "capabilities": sorted(
                FOUNDATION_CAPABILITIES
                | {
                    "runtime_claim",
                    "runtime_inbox",
                    "runtime_peer_send",
                    "runtime_receipt_confirm",
                    "runtime_action_report",
                    "runtime_complete_fail_release",
                    "runtime_mcp_proxy",
                    "runtime_harness_codex",
                    "runtime_harness_hermes",
                    "runtime_action_capture_acp",
                }
            ),
        },
    )


def _register_via_api(client, host_credential, seed, agent_public_id, *, key="api-register"):
    return client.post(
        "/api/runtime/v1/hosts/runtime-registrations",
        headers={"Authorization": f"Bearer {host_credential}", "Idempotency-Key": key},
        json={
            "organization_public_id": seed["organization_public_id"],
            "project_public_id": seed["project_public_id"],
            "agent_public_id": agent_public_id,
            "room_session_id": seed["chat_session_id"],
            "harness_profile_id": "codex",
        },
    )


def _claim(client, registration_id, token, *, key="api-claim", lease_seconds=60):
    return client.post(
        f"/api/runtime/v1/runtime-registrations/{registration_id}/stage-attempts/claim",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
        json={"lease_seconds": lease_seconds},
    )


def test_runtime_protocol_api_enrollment_registration_refresh_and_rejections(postgres_db):
    seed = _seed_scope(postgres_db)
    client, store, _app = _client(postgres_db)
    _service, grant = _grant(postgres_db, seed)

    missing_key = client.post(
        "/api/runtime/v1/hosts/enroll",
        json={
            "enrollment_secret": grant.enrollment_secret,
            "installation_id": str(uuid.uuid4()),
            "machine_label": "Missing key host",
            "runtime_version": "1.0.0",
            "platform": "windows",
        },
    )
    assert missing_key.status_code == 400
    assert missing_key.json()["error"]["code"] == "invalid_request"

    enrolled = _enroll_via_api(client, grant)
    assert enrolled.status_code == 201
    enrollment = enrolled.json()
    assert enrollment["host_id"] and enrollment["host_credential"]
    assert "host_credential" not in store.__dict__
    # Wrong scope / missing bearer fail closed.
    no_bearer = client.post(
        "/api/runtime/v1/hosts/runtime-registrations",
        headers={"Idempotency-Key": "no-bearer"},
        json={
            "organization_public_id": seed["organization_public_id"],
            "project_public_id": seed["project_public_id"],
            "agent_public_id": seed["alpha_public_id"],
            "room_session_id": seed["chat_session_id"],
        },
    )
    assert no_bearer.status_code == 401
    assert no_bearer.json()["error"]["code"] == "scope_denied"

    registered = _register_via_api(
        client,
        enrollment["host_credential"],
        seed,
        seed["alpha_public_id"],
        key="api-register-alpha",
    )
    assert registered.status_code == 201
    creds = registered.json()
    assert creds["runtime_registration_id"] and creds["access_token"] and creds["refresh_token"]
    # AM-01 duplicate live registration rejected.
    duplicate = _register_via_api(
        client,
        enrollment["host_credential"],
        seed,
        seed["alpha_public_id"],
        key="api-register-alpha-dup",
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "runtime_active"

    # Refresh route rotates and lost-response replay rotates again; token reuse with a different key revokes.
    refreshed = client.post(
        f"/api/runtime/v1/runtime-registrations/{creds['runtime_registration_id']}/refresh",
        headers={"Idempotency-Key": "api-refresh"},
        json={"refresh_token": creds["refresh_token"]},
    )
    assert refreshed.status_code == 200
    replay = client.post(
        f"/api/runtime/v1/runtime-registrations/{creds['runtime_registration_id']}/refresh",
        headers={"Idempotency-Key": "api-refresh"},
        json={"refresh_token": creds["refresh_token"]},
    )
    assert replay.status_code == 200
    assert replay.json()["access_token"] != refreshed.json()["access_token"]
    reused = client.post(
        f"/api/runtime/v1/runtime-registrations/{creds['runtime_registration_id']}/refresh",
        headers={"Idempotency-Key": "api-refresh-different"},
        json={"refresh_token": creds["refresh_token"]},
    )
    assert reused.status_code == 401
    assert reused.json()["error"]["code"] == "invalid_refresh"
    revoked = _claim(client, creds["runtime_registration_id"], replay.json()["access_token"], key="after-reuse")
    assert revoked.status_code == 401


def test_runtime_protocol_api_claim_message_receipt_action_stale_fence_and_sse_revoke(postgres_db):
    seed = _seed_scope(postgres_db)
    client, store, _app = _client(postgres_db)
    binding_service, grant = _grant(postgres_db, seed)
    alpha_enroll = _enroll_via_api(client, grant, key="enroll-alpha").json()
    alpha_creds = _register_via_api(
        client, alpha_enroll["host_credential"], seed, seed["alpha_public_id"], key="reg-alpha"
    ).json()
    beta_creds = _register_via_api(
        client, alpha_enroll["host_credential"], seed, seed["beta_public_id"], key="reg-beta"
    ).json()
    alpha_token = alpha_creds["access_token"]
    beta_token = beta_creds["access_token"]
    now = time.time()
    alpha_attempt = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "alpha", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    beta_attempt = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_draft_id"],
        context={"prompt": "beta", "agent_public_id": seed["beta_public_id"]},
        now=now,
    )

    claimed = _claim(client, alpha_creds["runtime_registration_id"], alpha_token, key="claim-alpha")
    assert claimed.status_code == 200
    envelope = claimed.json()
    assert envelope["attempt_id"] == alpha_attempt["attempt_id"] and envelope["fence"] == 1
    beta_claim = _claim(client, beta_creds["runtime_registration_id"], beta_token, key="claim-beta")
    assert beta_claim.status_code == 200
    beta_envelope = beta_claim.json()
    assert beta_envelope["attempt_id"] == beta_attempt["attempt_id"]

    bad_heartbeat = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/heartbeat",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "hb-bad"},
        json={"fence": 99},
    )
    assert bad_heartbeat.status_code == 409
    assert bad_heartbeat.json()["error"]["code"] == "stale_attempt"
    heartbeat = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/heartbeat",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "hb-ok"},
        json={"fence": 1},
    )
    assert heartbeat.status_code == 200
    sent = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/messages",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "msg-1"},
        json={
            "fence": 1,
            "recipient_agent_public_id": seed["beta_public_id"],
            "content": "API_PEER_MARKER content",
            "metadata": {"test": True},
        },
    )
    assert sent.status_code == 201
    message = sent.json()
    inbox = client.post(
        f"/api/runtime/v1/stage-attempts/{beta_envelope['attempt_id']}/inbox/read",
        headers={"Authorization": f"Bearer {beta_token}", "Idempotency-Key": "inbox-1"},
        json={"fence": 1},
    )
    assert inbox.status_code == 200
    body = inbox.json()
    assert len(body["messages"]) == 1 and body["messages"][0]["message_id"] == message["message_id"]
    assert body["messages"][0]["delivery_status"] == "fetched" and body["messages"][0]["received_at"] is None
    with Session(postgres_db) as session:
        assert session.scalar(select(ProjectRoutineMessageReceipt)) is None
    context = {
        "attempt_id": beta_envelope["attempt_id"],
        "run_stage_id": seed["stage_draft_id"],
        "stage_key": "draft",
        "agent_public_id": seed["beta_public_id"],
        "content_sha256": hashlib.sha256(body["messages"][0]["content"].encode()).hexdigest(),
    }
    wrong_receipt = client.post(
        f"/api/runtime/v1/stage-attempts/{beta_envelope['attempt_id']}/receipts",
        headers={"Authorization": f"Bearer {beta_token}", "Idempotency-Key": "receipt-bad"},
        json={
            "fence": 1,
            "message_id": message["message_id"],
            "basis": "runtime_confirm",
            "proof_ref": "tool:1",
            "context": {**context, "content_sha256": "f" * 64},
        },
    )
    assert wrong_receipt.status_code == 409
    assert wrong_receipt.json()["error"]["code"] == "receipt_context_mismatch"
    receipt = client.post(
        f"/api/runtime/v1/stage-attempts/{beta_envelope['attempt_id']}/receipts",
        headers={"Authorization": f"Bearer {beta_token}", "Idempotency-Key": "receipt-ok"},
        json={
            "fence": 1,
            "message_id": message["message_id"],
            "basis": "runtime_confirm",
            "proof_ref": "tool:1",
            "context": context,
        },
    )
    assert receipt.status_code == 201
    duplicate = client.post(
        f"/api/runtime/v1/stage-attempts/{beta_envelope['attempt_id']}/receipts",
        headers={"Authorization": f"Bearer {beta_token}", "Idempotency-Key": "receipt-dup"},
        json={
            "fence": 1,
            "message_id": message["message_id"],
            "basis": "turn_evidence",
            "proof_ref": "turn:1",
            "context": context,
        },
    )
    assert duplicate.status_code == 201 and duplicate.json()["receipt_id"] == receipt.json()["receipt_id"]
    with Session(postgres_db) as session:
        assert len(session.scalars(select(ProjectRoutineMessageReceipt)).all()) == 1

    action = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "action-ok"},
        json={
            "fence": 1,
            "action_id": "api-act-1",
            "kind": "file_write",
            "outcome": "succeeded",
            "result_ref": "artifact:1",
            "input_message_ids": [],
            "provenance": "verified_host_product",
        },
    )
    assert action.status_code == 201 and action.json()["outcome"] == "succeeded"
    denied = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "action-denied"},
        json={
            "fence": 1,
            "action_id": "api-act-2",
            "kind": "shell",
            "outcome": "denied",
            "failure_reason": "policy denied",
            "provenance": "verified_host_product",
        },
    )
    assert denied.status_code == 201 and denied.json()["outcome"] == "denied"
    bad_action = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "action-bad"},
        json={
            "fence": 1,
            "action_id": "api-act-3",
            "kind": "shell",
            "outcome": "failed",
            "provenance": "verified_host_product",
        },
    )
    assert bad_action.status_code == 400 and bad_action.json()["error"]["code"] == "invalid_request"
    with Session(postgres_db) as session:
        assert len(session.scalars(select(ProjectRoutineAction)).all()) == 2

    # SSE: catch-up once by Last-Event-ID, ids/types only.
    sse = client.get(
        f"/api/runtime/v1/runtime-registrations/{beta_creds['runtime_registration_id']}/events",
        headers={"Authorization": f"Bearer {beta_token}"},
        params={"once": "true"},
    )
    assert sse.status_code == 200 and sse.headers["content-type"].startswith("text/event-stream")
    assert "event: peer.message" in sse.text and "API_PEER_MARKER" not in sse.text
    event_id = next(line.split(":", 1)[1].strip() for line in sse.text.splitlines() if line.startswith("id:"))
    after = client.get(
        f"/api/runtime/v1/runtime-registrations/{beta_creds['runtime_registration_id']}/events",
        headers={"Authorization": f"Bearer {beta_token}", "Last-Event-ID": event_id},
        params={"once": "true"},
    )
    assert after.status_code == 200 and after.text == ""

    # Expire alpha's lease, reclaim with fence 2; old fence rejected.
    with Session(postgres_db) as session:
        session.execute(
            text("UPDATE project_routine_stage_attempts SET lease_expires_at=:past WHERE id=:id"),
            {"past": now - 10, "id": uuid.UUID(envelope["attempt_id"])},
        )
        session.execute(
            text("UPDATE project_routine_run_stages SET lease_expires_at=:past WHERE id=:id"),
            {"past": now - 10, "id": uuid.UUID(seed["stage_research_id"])},
        )
        session.commit()
    reclaimed = _claim(client, alpha_creds["runtime_registration_id"], alpha_token, key="claim-alpha-2")
    assert reclaimed.status_code == 200 and reclaimed.json()["fence"] == 2
    stale = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "action-stale"},
        json={
            "fence": 1,
            "action_id": "api-act-stale",
            "kind": "file_write",
            "outcome": "succeeded",
            "result_ref": "artifact:x",
        },
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_attempt"

    # Binding revoke via the existing canonical route invalidates token and SSE.
    binding_service.revoke_binding(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        binding_public_id=alpha_enroll["local_runtime_binding_id"],
        actor_user_id=seed["user_id"],
        reason="api revoke",
    )
    denied_stream = client.get(
        f"/api/runtime/v1/runtime-registrations/{alpha_creds['runtime_registration_id']}/events",
        headers={"Authorization": f"Bearer {alpha_token}"},
        params={"once": "true"},
    )
    assert denied_stream.status_code == 403 and denied_stream.json()["error"]["code"] == "scope_denied"
    denied_heartbeat = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/heartbeat",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "hb-revoked"},
        json={"fence": 2},
    )
    assert denied_heartbeat.status_code == 403


def test_product_decision_endpoint_authorizes_editor_and_rejects_viewer_and_cross_project(postgres_db):
    seed = _seed_scope(postgres_db)
    client, _store, app = _client(postgres_db)
    base_ctx = dict(
        user_id=seed["user_id"],
        organization_id=seed["organization_id"],
        organization_public_id=seed["organization_public_id"],
        organization_membership_id=str(uuid.uuid4()),
        organization_membership_role="owner",
        project_id=seed["project_id"],
        project_public_id=seed["project_public_id"],
        project_membership_id=str(uuid.uuid4()),
        project_membership_role="editor",
    )
    context_holder = {"ctx": ProjectContext(**base_ctx)}
    app.dependency_overrides[resolve_project_context] = lambda: context_holder["ctx"]
    url = (
        f"/api/o/{seed['organization_public_id']}/projects/{seed['project_public_id']}"
        f"/routines/{seed['routine_id']}/runs/{seed['run_id']}/decisions"
    )
    context_holder["ctx"] = ProjectContext(**{**base_ctx, "project_membership_role": "viewer"})
    viewer = client.post(url, json={"outcome": "viewer cannot decide", "basis_refs": []})
    assert viewer.status_code == 403
    context_holder["ctx"] = ProjectContext(**base_ctx)
    created = client.post(
        url,
        json={
            "outcome": "approve API result",
            "basis_refs": [{"kind": "artifact", "id": "artifact:1"}],
        },
    )
    assert created.status_code == 201
    decision = created.json()
    assert decision["actor_kind"] == "human" and decision["actor_role"] == "editor"
    assert decision["outcome"] == "approve API result"
    wrong = client.post(
        f"/api/o/{seed['organization_public_id']}/projects/{seed['project_public_id']}"
        f"/routines/{uuid.uuid4()}/runs/{seed['run_id']}/decisions",
        json={"outcome": "wrong routine", "basis_refs": []},
    )
    assert wrong.status_code == 404


def test_runtime_protocol_validation_errors_do_not_echo_secrets(postgres_db):
    _seed_scope(postgres_db)
    client, _store, _app = _client(postgres_db)
    secret_marker = "ENROLL_SECRET_MARKER_XYZ"
    malformed_enroll = client.post(
        "/api/runtime/v1/hosts/enroll",
        headers={"Idempotency-Key": "bad-enroll"},
        json={
            "enrollment_secret": secret_marker,
            "installation_id": "not-a-uuid",
            "machine_label": "x",
            "runtime_version": "1",
            "platform": "windows",
        },
    )
    assert malformed_enroll.status_code == 422
    assert malformed_enroll.json()["error"]["code"] == "validation_error"
    assert secret_marker not in malformed_enroll.text
    refresh_marker = "REFRESH_MARKER"
    malformed_refresh = client.post(
        f"/api/runtime/v1/runtime-registrations/{uuid.uuid4()}/refresh",
        headers={"Idempotency-Key": "bad-refresh"},
        json={"refresh_token": refresh_marker},
    )
    assert malformed_refresh.status_code == 422
    assert malformed_refresh.json()["error"]["code"] == "validation_error"
    assert refresh_marker not in malformed_refresh.text


def test_runtime_protocol_cancelled_run_and_unpublished_agent_cannot_keep_writing(postgres_db):
    from app.stores.agent_definitions_db import AgentDefinition

    seed = _seed_scope(postgres_db)
    client, store, app = _client(postgres_db)
    context = ProjectContext(
        user_id=seed["user_id"],
        organization_id=seed["organization_id"],
        organization_public_id=seed["organization_public_id"],
        organization_membership_id=str(uuid.uuid4()),
        organization_membership_role="owner",
        project_id=seed["project_id"],
        project_public_id=seed["project_public_id"],
        project_membership_id=str(uuid.uuid4()),
        project_membership_role="editor",
    )
    app.dependency_overrides[resolve_project_context] = lambda: context
    _service, grant = _grant(postgres_db, seed)
    enrolled = _enroll_via_api(client, grant, key="enroll-eligibility").json()
    creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["alpha_public_id"], key="reg-eligibility"
    ).json()
    token = creds["access_token"]
    now = time.time()
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Eligibility", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    claimed = _claim(client, creds["runtime_registration_id"], token, key="claim-eligibility")
    assert claimed.status_code == 200
    envelope = claimed.json()
    attempt_url = f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}"
    fence = {"fence": envelope["fence"]}
    before_cancel = client.post(
        f"{attempt_url}/heartbeat",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "heartbeat-active"},
        json=fence,
    )
    assert before_cancel.status_code == 200
    routine_url = (
        f"/api/o/{seed['organization_public_id']}/projects/{seed['project_public_id']}"
        f"/routines/{seed['routine_id']}"
    )
    assert client.delete(routine_url).status_code == 204
    heartbeat = client.post(
        f"{attempt_url}/heartbeat",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "heartbeat-cancelled"},
        json=fence,
    )
    assert heartbeat.status_code == 409
    assert heartbeat.json()["error"]["code"] == "run_terminal"
    completion = client.post(
        f"{attempt_url}/complete",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "complete-cancelled"},
        json={**fence, "content": "Late output from cancelled agent"},
    )
    assert completion.status_code == 409
    assert completion.json()["error"]["code"] == "run_terminal"
    with Session(postgres_db) as session:
        attempt = session.get(ProjectRoutineStageAttempt, uuid.UUID(envelope["attempt_id"]))
        assert attempt is not None and attempt.status == "cancelled"
        assert attempt.fence == envelope["fence"]
        stages = session.scalars(
            select(ProjectRoutineRunStage).where(ProjectRoutineRunStage.run_id == uuid.UUID(seed["run_id"]))
        ).all()
        assert len(stages) == 2 and all(stage.status == "cancelled" for stage in stages)
        assert session.scalar(
            select(ProjectRoutineArtifact.id).where(ProjectRoutineArtifact.run_id == uuid.UUID(seed["run_id"]))
        ) is None
    cancelled_action = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "action-cancelled-run"},
        json={
            "fence": envelope["fence"],
            "action_id": "act-cancelled-run",
            "kind": "file_write",
            "outcome": "succeeded",
            "result_ref": "artifact:1",
        },
    )
    assert cancelled_action.status_code == 409
    assert cancelled_action.json()["error"]["code"] == "run_terminal"
    with Session(postgres_db) as session:
        agent = session.scalar(select(AgentDefinition).where(AgentDefinition.public_id == seed["alpha_public_id"]))
        assert agent is not None
        agent.lifecycle_state = "draft"
        session.commit()
    unpublished = client.post(
        f"/api/runtime/v1/stage-attempts/{envelope['attempt_id']}/inbox/read",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "inbox-unpublished"},
        json={"fence": envelope["fence"]},
    )
    assert unpublished.status_code == 403
    assert unpublished.json()["error"]["code"] == "scope_denied"


def test_open_sse_stream_cutoff_on_rotation_or_revocation(postgres_db):
    import http.client
    import json
    import socket
    import threading
    import time

    import uvicorn

    seed = _seed_scope(postgres_db)
    client, store, app = _client(postgres_db)
    _service, grant = _grant(postgres_db, seed)
    enrolled = _enroll_via_api(client, grant, key="enroll-stream").json()
    creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["alpha_public_id"], key="reg-stream"
    ).json()
    token = creds["access_token"]
    registration_id = creds["runtime_registration_id"]
    store.append_stream_event(
        registration_id=registration_id,
        event_type="runtime.ready",
        resource_type="registration",
        resource_id=registration_id,
        now=time.time(),
    )
    url = f"/api/runtime/v1/runtime-registrations/{registration_id}/events"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    else:
        raise AssertionError("loopback ASGI listener did not start")

    stream = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        stream.request("GET", url, headers={"Authorization": f"Bearer {token}"})
        response = stream.getresponse()
        assert response.status == 200
        seen: list[bytes] = []
        while True:
            line = response.readline()
            assert line, "SSE stream closed before first frame"
            seen.append(line)
            if line in (b"\r\n", b"\n"):
                break
        assert any(b"event: runtime.ready" in line for line in seen)

        other = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            other.request(
                "POST",
                f"/api/runtime/v1/runtime-registrations/{registration_id}/refresh",
                headers={"Content-Type": "application/json", "Idempotency-Key": "stream-rotate"},
                body=json.dumps({"refresh_token": creds["refresh_token"]}),
            )
            rotated = other.getresponse()
            rotated_body = rotated.read()
            assert rotated.status == 200, rotated_body
        finally:
            other.close()

        response: http.client.HTTPResponse
        remaining = []
        try:
            while True:
                line = response.readline()
                if not line:
                    break
                remaining.append(line)
                if len(remaining) > 100:
                    raise AssertionError("open stream did not terminate after token rotation")
        except (TimeoutError, socket.timeout) as exc:
            raise AssertionError("SSE stream did not close promptly after rotation") from exc
        assert len(remaining) <= 100

        reconnect = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            reconnect.request(
                "GET",
                url + "?once=true",
                headers={"Authorization": f"Bearer {token}"},
            )
            denied = reconnect.getresponse()
            denied_body = denied.read()
            assert denied.status == 401
            assert b'"scope_denied"' in denied_body
        finally:
            reconnect.close()
    finally:
        stream.close()
        server.should_exit = True
        thread.join(timeout=5)


def test_fail_and_release_attempt_routes_fence_idempotency_and_terminal_state(postgres_db):
    seed = _seed_scope(postgres_db)
    client, store, _app = _client(postgres_db)
    _service, grant = _grant(postgres_db, seed)
    enrolled = _enroll_via_api(client, grant, key="enroll-terminal").json()
    creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["alpha_public_id"], key="reg-terminal"
    ).json()
    token = creds["access_token"]
    now = time.time()
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Terminal routes", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    claimed = _claim(client, creds["runtime_registration_id"], token, key="claim-terminal").json()
    wrong = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed['attempt_id']}/fail",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fail-wrong"},
        json={"fence": 99, "code": "boom", "message": "wrong fence"},
    )
    assert wrong.status_code == 409 and wrong.json()["error"]["code"] == "stale_attempt"
    failed = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed['attempt_id']}/fail",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fail-1"},
        json={"fence": 1, "code": "boom", "message": "host failure"},
    )
    assert failed.status_code == 200 and failed.json()["status"] == "failed"
    assert failed.json()["retry_scheduled"] is True
    replay = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed['attempt_id']}/fail",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fail-1"},
        json={"fence": 1, "code": "boom", "message": "host failure"},
    )
    assert replay.status_code == 200 and replay.json() == failed.json()
    after_terminal = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed['attempt_id']}/fail",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fail-new-key"},
        json={"fence": 1, "code": "boom", "message": "host failure"},
    )
    assert after_terminal.status_code == 409 and after_terminal.json()["error"]["code"] == "stale_attempt"
    with Session(postgres_db) as session:
        stage_status = session.execute(
            text("SELECT status, waiting_reason, not_before FROM project_routine_run_stages WHERE id=:id"),
            {"id": uuid.UUID(seed["stage_research_id"])},
        ).mappings().one()
        assert stage_status["status"] == "ready" and stage_status["waiting_reason"] == "retry_backoff"
        events = [
            row[0]
            for row in session.execute(
                text("SELECT event_type FROM project_routine_run_events WHERE run_id=:id ORDER BY seq"),
                {"id": uuid.UUID(seed["run_id"])},
            ).all()
        ]
        assert "stage.retry_scheduled" in events

    # Second attempt: release route under the same fence/retry/terminal rules.
    second = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Second attempt", "agent_public_id": seed["alpha_public_id"]},
        now=now + 1,
    )
    assert second["attempt_number"] == 2
    with Session(postgres_db) as session:
        session.execute(
            text("UPDATE project_routine_run_stages SET not_before=NULL WHERE id=:id"),
            {"id": uuid.UUID(seed["stage_research_id"])},
        )
        session.commit()
    claimed_second = _claim(
        client, creds["runtime_registration_id"], token, key="claim-terminal-second"
    ).json()
    assert claimed_second["attempt_id"] == second["attempt_id"]
    wrong_release = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_second['attempt_id']}/release",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "release-wrong"},
        json={"fence": 99, "reason": "wrong"},
    )
    assert wrong_release.status_code == 409
    released = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_second['attempt_id']}/release",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "release-1"},
        json={"fence": claimed_second["fence"], "reason": "yield"},
    )
    assert released.status_code == 200 and released.json()["status"] == "released"
    replay_release = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_second['attempt_id']}/release",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "release-1"},
        json={"fence": claimed_second["fence"], "reason": "yield"},
    )
    assert replay_release.status_code == 200 and replay_release.json() == released.json()
    stale_action = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_second['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "action-after-release"},
        json={
            "fence": claimed_second["fence"],
            "action_id": "act-after-release",
            "kind": "file_write",
            "outcome": "succeeded",
            "result_ref": "artifact:1",
        },
    )
    assert stale_action.status_code == 409 and stale_action.json()["error"]["code"] == "stale_attempt"

    # Third attempt exceeds max_attempts: fail applies shared terminal run policy.
    third = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Third attempt", "agent_public_id": seed["alpha_public_id"]},
        now=now + 2,
    )
    assert third["attempt_number"] == 3
    claimed_third = _claim(
        client, creds["runtime_registration_id"], token, key="claim-terminal-third"
    ).json()
    terminal_fail = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_third['attempt_id']}/fail",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fail-terminal"},
        json={"fence": claimed_third["fence"], "code": "fatal", "message": "terminal failure"},
    )
    assert terminal_fail.status_code == 200
    assert terminal_fail.json()["retry_scheduled"] is False
    with Session(postgres_db) as session:
        stage_row = session.execute(
            text("SELECT status, error_code FROM project_routine_run_stages WHERE id=:id"),
            {"id": uuid.UUID(seed["stage_research_id"])},
        ).mappings().one()
        run_row = session.execute(
            text("SELECT status, error_code FROM project_routine_runs WHERE id=:id"),
            {"id": uuid.UUID(seed["run_id"])},
        ).mappings().one()
        events = [
            row[0]
            for row in session.execute(
                text("SELECT event_type FROM project_routine_run_events WHERE run_id=:id ORDER BY seq"),
                {"id": uuid.UUID(seed["run_id"])},
            ).all()
        ]
        assert stage_row["status"] == "failed" and stage_row["error_code"] == "fatal"
        assert run_row["status"] == "failed" and run_row["error_code"] == "fatal"
        assert "stage.failed" in events and "run.failed" in events


def test_open_sse_stream_cutoff_on_canonical_binding_revoke(postgres_db):
    import http.client
    import socket
    import threading
    import time

    import uvicorn

    seed = _seed_scope(postgres_db)
    client, store, app = _client(postgres_db)
    binding_service, grant = _grant(postgres_db, seed)
    enrolled = _enroll_via_api(client, grant, key="enroll-stream-revoke").json()
    creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["alpha_public_id"], key="reg-stream-revoke"
    ).json()
    token = creds["access_token"]
    registration_id = creds["runtime_registration_id"]
    store.append_stream_event(
        registration_id=registration_id,
        event_type="runtime.ready",
        resource_type="registration",
        resource_id=registration_id,
        now=time.time(),
    )
    url = f"/api/runtime/v1/runtime-registrations/{registration_id}/events"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    else:
        raise AssertionError("loopback ASGI listener did not start")
    stream = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        stream.request("GET", url, headers={"Authorization": f"Bearer {token}"})
        response = stream.getresponse()
        assert response.status == 200
        seen = []
        while True:
            line = response.readline()
            assert line
            seen.append(line)
            if line in (b"\r\n", b"\n"):
                break
        assert any(b"event: runtime.ready" in line for line in seen)
        binding_service.revoke_binding(
            organization_id=seed["organization_id"],
            project_id=seed["project_id"],
            binding_public_id=enrolled["local_runtime_binding_id"],
            actor_user_id=seed["user_id"],
            reason="open stream revoke",
        )
        remaining = []
        try:
            while True:
                line = response.readline()
                if not line:
                    break
                remaining.append(line)
                if len(remaining) > 100:
                    raise AssertionError("open stream did not terminate after binding revoke")
        except (TimeoutError, socket.timeout) as exc:
            raise AssertionError("SSE stream did not close promptly after binding revoke") from exc
        reconnect = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            reconnect.request("GET", url + "?once=true", headers={"Authorization": f"Bearer {token}"})
            denied = reconnect.getresponse()
            denied_body = denied.read()
            assert denied.status == 403 and b'"scope_denied"' in denied_body
        finally:
            reconnect.close()
    finally:
        stream.close()
        server.should_exit = True
        thread.join(timeout=5)


def test_parallel_same_key_fail_retry_replays_once_after_first_commit(postgres_db):
    import threading

    seed = _seed_scope(postgres_db)
    client, store, app = _client(postgres_db)
    _service, grant = _grant(postgres_db, seed)
    enrolled = _enroll_via_api(client, grant, key="enroll-parallel").json()
    creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["alpha_public_id"], key="reg-parallel"
    ).json()
    token = creds["access_token"]
    now = time.time()
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Parallel fail", "agent_public_id": seed["alpha_public_id"]},
        now=now,
    )
    claimed = _claim(client, creds["runtime_registration_id"], token, key="claim-parallel").json()
    barrier = threading.Barrier(2)
    results: list[tuple[int, dict]] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def _fail():
        try:
            local_client = TestClient(app)
            barrier.wait(timeout=5)
            response = local_client.post(
                f"/api/runtime/v1/stage-attempts/{claimed['attempt_id']}/fail",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "parallel-fail-key"},
                json={"fence": claimed["fence"], "code": "parallel", "message": "same request"},
            )
            with lock:
                results.append((response.status_code, response.json()))
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=_fail, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert [status for status, _ in results] == [200, 200]
    assert results[0][1] == results[1][1]
    with Session(postgres_db) as session:
        event_count = session.execute(
            text(
                "SELECT count(*) FROM project_routine_run_events WHERE run_id=:id "
                "AND event_type='stage.retry_scheduled'"
            ),
            {"id": uuid.UUID(seed["run_id"])},
        ).scalar_one()
        assert event_count == 1


def test_complete_attempt_blocks_on_required_input_and_lost_response_retry_replays_once(postgres_db):
    import hashlib

    seed = _seed_scope(postgres_db)
    client, store, _app = _client(postgres_db)
    _service, grant = _grant(postgres_db, seed)
    enrolled = _enroll_via_api(client, grant, key="enroll-complete").json()
    alpha_creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["alpha_public_id"], key="reg-complete-alpha"
    ).json()
    beta_creds = _register_via_api(
        client, enrolled["host_credential"], seed, seed["beta_public_id"], key="reg-complete-beta"
    ).json()
    alpha_token = alpha_creds["access_token"]
    beta_token = beta_creds["access_token"]
    now = time.time()
    alpha_attempt = store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_research_id"],
        context={"prompt": "Complete alpha", "agent_public_id": seed["alpha_public_id"]},
        required_inputs=[
            {
                "from_agent_public_id": seed["beta_public_id"],
                "marker": "NEEDED_MARKER",
                "required_after_stage_start": True,
            }
        ],
        now=now,
    )
    store.publish_stage_attempt(
        organization_id=seed["organization_id"],
        project_id=seed["project_id"],
        run_id=seed["run_id"],
        run_stage_id=seed["stage_draft_id"],
        context={"prompt": "Complete beta", "agent_public_id": seed["beta_public_id"]},
        now=now,
    )
    with Session(postgres_db) as session:
        stage_info = session.execute(
            text("SELECT stage_key, stage_snapshot->>'agent_public_id' FROM project_routine_run_stages WHERE id=:id"),
            {"id": uuid.UUID(seed["stage_research_id"])},
        ).mappings().one()
    claimed_alpha = _claim(client, alpha_creds["runtime_registration_id"], alpha_token, key="claim-complete-alpha").json()
    claimed_beta = _claim(client, beta_creds["runtime_registration_id"], beta_token, key="claim-complete-beta").json()
    assert claimed_alpha["attempt_id"] == alpha_attempt["attempt_id"]

    complete_url = f"/api/runtime/v1/stage-attempts/{claimed_alpha['attempt_id']}/complete"
    blocked = client.post(
        complete_url,
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-blocked"},
        json={"fence": claimed_alpha["fence"], "content": "ALPHA_RESULT"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "required_inputs_missing"
    with Session(postgres_db) as session:
        assert session.execute(text("SELECT count(*) FROM project_routine_artifacts")).scalar_one() == 0

    sent = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_beta['attempt_id']}/messages",
        headers={"Authorization": f"Bearer {beta_token}", "Idempotency-Key": "complete-peer-msg"},
        json={
            "fence": claimed_beta["fence"],
            "recipient_agent_public_id": seed["alpha_public_id"],
            "content": "NEEDED_MARKER from beta",
        },
    )
    assert sent.status_code == 201
    message = sent.json()
    fetched = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_alpha['attempt_id']}/inbox/read",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-inbox"},
        json={"fence": claimed_alpha["fence"]},
    )
    assert fetched.status_code == 200 and fetched.json()["messages"][0]["message_id"] == message["message_id"]
    # Fetched alone is not received: completion remains blocked until receipt.
    still_blocked = client.post(
        complete_url,
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-still-blocked"},
        json={"fence": claimed_alpha["fence"], "content": "ALPHA_RESULT"},
    )
    assert still_blocked.status_code == 409 and still_blocked.json()["error"]["code"] == "required_inputs_missing"
    context = {
        "attempt_id": claimed_alpha["attempt_id"],
        "run_stage_id": seed["stage_research_id"],
        "stage_key": stage_info["stage_key"],
        "agent_public_id": seed["alpha_public_id"],
        "content_sha256": hashlib.sha256(b"NEEDED_MARKER from beta").hexdigest(),
    }
    receipt = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_alpha['attempt_id']}/receipts",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-receipt"},
        json={
            "fence": claimed_alpha["fence"],
            "message_id": message["message_id"],
            "basis": "runtime_confirm",
            "proof_ref": "tool:complete-1",
            "context": context,
        },
    )
    assert receipt.status_code == 201
    action = client.post(
        f"/api/runtime/v1/stage-attempts/{claimed_alpha['attempt_id']}/actions",
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-required-action"},
        json={
            "fence": claimed_alpha["fence"],
            "action_id": "required-input-action",
            "kind": "required_input_used",
            "outcome": "succeeded",
            "result_ref": "artifact:required-input",
            "input_message_ids": [message["message_id"]],
            "provenance": "reported_agent",
        },
    )
    assert action.status_code == 201

    completed = client.post(
        complete_url,
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-1"},
        json={"fence": claimed_alpha["fence"], "content": "ALPHA_RESULT"},
    )
    assert completed.status_code == 200
    result = completed.json()
    assert result["status"] == "succeeded" and result["attempt_number"] == 1
    assert result["attempt_id"] == claimed_alpha["attempt_id"]
    artifact_id = result["artifact_id"]
    with Session(postgres_db) as session:
        artifact = session.execute(
            text(
                "SELECT id, idempotency_key, source_message_sequence, content FROM project_routine_artifacts "
                "WHERE id=:id"
            ),
            {"id": uuid.UUID(artifact_id)},
        ).mappings().one()
        assert artifact["idempotency_key"].endswith(f":{stage_info['stage_key']}:1")
        assert artifact["source_message_sequence"] is None
        assert artifact["content"] == "ALPHA_RESULT"
        assert session.execute(text("SELECT count(*) FROM project_routine_artifacts")).scalar_one() == 1
        assert session.execute(text("SELECT count(*) FROM project_routine_handoffs")).scalar_one() >= 1
        events = [
            row[0]
            for row in session.execute(
                text("SELECT event_type FROM project_routine_run_events WHERE run_id=:id ORDER BY seq"),
                {"id": uuid.UUID(seed["run_id"])},
            ).all()
        ]
        assert "stage.completed" in events and "handoff.created" in events

    # Lost-response retry: same key/fence replays the exact committed result once.
    replay = client.post(
        complete_url,
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-1"},
        json={"fence": claimed_alpha["fence"], "content": "ALPHA_RESULT"},
    )
    assert replay.status_code == 200 and replay.json() == result
    stale = client.post(
        complete_url,
        headers={"Authorization": f"Bearer {alpha_token}", "Idempotency-Key": "complete-stale"},
        json={"fence": claimed_alpha["fence"] + 1, "content": "ALPHA_RESULT"},
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_attempt"
    with Session(postgres_db) as session:
        assert session.execute(text("SELECT count(*) FROM project_routine_artifacts")).scalar_one() == 1
        assert session.execute(
            text("SELECT count(*) FROM project_routine_run_messages WHERE idempotency_key LIKE 'stage_result_message:%'")
        ).scalar_one() == 1
        assert session.execute(
            text("SELECT count(*) FROM project_routine_handoffs WHERE kind='stage_result' AND run_id=:id"),
            {"id": uuid.UUID(seed["run_id"])},
        ).scalar_one() == 1
