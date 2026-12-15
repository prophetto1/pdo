"""Host-side REST registration, token refresh and lease/claim recovery loop."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from pdo_local_runtime.api_client import RestRuntimeApi, RuntimeApiError
from pdo_local_runtime.config import RestBindingConfig
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.enrollment_rest import ENROLLMENT_CAPABILITIES
from pdo_local_runtime.rest_state import RestRuntimeState, RestStateError


@dataclass
class ActiveAttempt:
    attempt_id: str
    attempt_number: int
    fence: int
    run_id: str
    run_stage_id: str
    stage_key: str
    agent_public_id: str
    context: dict[str, Any]
    lease_expires_at: float


class RestHostSession:
    """One binding's host-side session; cloud remains the claim/token authority.

    Access tokens live only in memory. Host credential and registration refresh
    token live in Windows Credential Manager; idempotency keys and non-secret
    cursors/spool metadata live in RestRuntimeState. Registration and claim keys
    are persisted before sending, so a restart replays the original grant/claim
    envelope for an unexpired lease instead of losing it.
    """

    def __init__(
        self,
        *,
        binding: RestBindingConfig,
        state: RestRuntimeState,
        credential_store: KeyringBindingCredentialStore,
        api: RestRuntimeApi | None = None,
    ) -> None:
        self.binding = binding
        self.state = state
        self.credential_store = credential_store
        self.api = api or RestRuntimeApi(base_url=binding.runtime_base_url)
        self.registration: dict[str, Any] | None = None
        self.agent_public_id: str | None = None
        self.access_token: str | None = None
        self._refresh_token: str | None = None

    def _host_credential(self) -> str:
        credential = self.credential_store.get(self.binding.binding_public_id)
        if credential is None:
            raise RestStateError("host_credential_unavailable", "host credential is unavailable")
        return credential

    def ensure_registered(
        self,
        *,
        agent_public_id: str,
        room_session_id: str,
        harness_profile_id: str,
        model_profile_id: str | None = None,
        lease_seconds: int = 120,
        now: float | None = None,
    ) -> dict[str, Any]:
        del lease_seconds
        scope_key = self.binding.binding_public_id
        operation = "register"
        request_hash = "|".join([
            agent_public_id, room_session_id, harness_profile_id, model_profile_id or "",
        ])
        spool_key = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"pdo-register:{scope_key}:{request_hash}",
        )
        spool_key_str = str(spool_key)
        self.state.begin_operation(
            scope_kind="host", scope_key=scope_key, operation=operation,
            idempotency_key=spool_key_str, attempt_id=None, fence=None,
            request_sha256=request_hash,
        )
        response = self.api.register_runtime(
            host_credential=self._host_credential(),
            organization_public_id=self.binding.organization_public_id,
            project_public_id=self.binding.project_public_id,
            agent_public_id=agent_public_id,
            room_session_id=room_session_id,
            harness_profile_id=harness_profile_id,
            model_profile_id=model_profile_id,
            idempotency_key=spool_key_str,
            capabilities=list(ENROLLMENT_CAPABILITIES),
        )
        self._apply_registration(response, agent_public_id=agent_public_id, room_session_id=room_session_id, harness_profile_id=harness_profile_id, model_profile_id=model_profile_id)
        self.state.complete_operation(
            scope_kind="host", scope_key=scope_key, operation=operation,
            idempotency_key=spool_key_str, response=response,
        )
        return self.registration or {}

    def _apply_registration(self, response: dict[str, Any], *, agent_public_id: str, room_session_id: str, harness_profile_id: str, model_profile_id: str | None) -> None:
        runtime_registration_id = str(response.get("runtime_registration_id") or "")
        runtime_registration_public_id = str(response.get("runtime_registration_public_id") or "")
        access_token = str(response.get("access_token") or "")
        refresh_token = str(response.get("refresh_token") or "")
        if not runtime_registration_id or not runtime_registration_public_id or not access_token or not refresh_token:
            raise RuntimeApiError(201, "invalid_response", "registration response is incomplete")
        self.credential_store.set_registration(runtime_registration_public_id, refresh_token)
        self.state.upsert_registration(
            runtime_registration_public_id=runtime_registration_public_id,
            runtime_registration_id=runtime_registration_id,
            binding_public_id=self.binding.binding_public_id,
            agent_public_id=agent_public_id,
            room_session_id=room_session_id,
            harness_profile_id=harness_profile_id,
            model_profile_id=model_profile_id,
        )
        self.registration = {
            "runtime_registration_id": runtime_registration_id,
            "runtime_registration_public_id": runtime_registration_public_id,
        }
        self.agent_public_id = agent_public_id
        self.access_token = access_token
        self._refresh_token = refresh_token

    def refresh_access_token(self, *, now: float | None = None) -> str:
        if self.registration is None:
            raise RestStateError("registration_missing", "no runtime registration is active")
        public_id = self.registration["runtime_registration_public_id"]
        refresh_token = self._refresh_token or self.credential_store.get_registration(public_id)
        if refresh_token is None:
            raise RestStateError("refresh_unavailable", "registration must be paired again")
        scope_key = self.binding.binding_public_id
        request_hash = f"refresh:{public_id}"
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pdo-refresh:{scope_key}:{public_id}"))
        self.state.begin_operation(
            scope_kind="host", scope_key=scope_key, operation="refresh",
            idempotency_key=key, attempt_id=None, fence=None, request_sha256=request_hash,
        )
        response = self.api.refresh_registration(
            registration_id=self.registration["runtime_registration_id"],
            refresh_token=refresh_token,
            idempotency_key=key,
        )
        access = str(response.get("access_token") or "")
        new_refresh = str(response.get("refresh_token") or "")
        if not access or not new_refresh:
            raise RuntimeApiError(200, "invalid_response", "refresh response is incomplete")
        self.credential_store.set_registration(public_id, new_refresh)
        self.access_token = access
        self._refresh_token = new_refresh
        self.state.complete_operation(
            scope_kind="host", scope_key=scope_key, operation="refresh",
            idempotency_key=key, response=response,
        )
        return access

    @staticmethod
    def _claim_payload(lease_seconds: int) -> tuple[str, str]:
        params = {"lease_seconds": int(lease_seconds)}
        encoded = json.dumps(params, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), encoded

    def _claim_once(
        self,
        *,
        registration_id: str,
        access_token: str,
        scope_key: str,
        key: str,
        lease_seconds: int,
    ) -> dict[str, Any] | None:
        envelope = self.api.claim(
            registration_id=registration_id,
            access_token=access_token,
            idempotency_key=key,
            lease_seconds=int(lease_seconds),
        )
        return envelope

    def claim_next(self, *, lease_seconds: int = 120) -> ActiveAttempt | None:
        if self.registration is None or self.access_token is None:
            raise RestStateError("session_not_ready", "register the runtime before claiming")
        import time as _time

        scope_kind = "registration"
        scope_key = self.registration["runtime_registration_public_id"]
        active = self.state.get_active_attempt(scope_key)
        ops = [
            o for o in self.state.list_operations()
            if o.scope_kind == scope_kind and o.scope_key == scope_key
            and o.operation == "claim" and o.state != "interrupted_unverified"
        ]
        latest = ops[-1] if ops else None
        if latest is not None and (active is not None or latest.state == "pending"):
            key = latest.idempotency_key
            # Still-valid replay reuses the original request parameters (lease_seconds).
            effective_lease = lease_seconds
            try:
                payload = json.loads(latest.payload_ref or "{}")
                if isinstance(payload, dict) and isinstance(payload.get("lease_seconds"), int):
                    effective_lease = int(payload["lease_seconds"])
            except ValueError:
                pass
            request_hash = latest.request_sha256
        else:
            self.state.clear_operations(scope_kind=scope_kind, scope_key=scope_key, operation="claim")
            key = str(uuid.uuid4())
            request_hash, payload_ref = self._claim_payload(lease_seconds)
            self.state.begin_operation(
                scope_kind=scope_kind, scope_key=scope_key, operation="claim",
                idempotency_key=key, attempt_id=None, fence=None,
                request_sha256=request_hash, payload_ref=payload_ref,
            )
            effective_lease = int(lease_seconds)

        registration_id = self.registration["runtime_registration_id"]
        for retry_index in range(2):
            try:
                envelope = self._claim_once(
                    registration_id=registration_id,
                    access_token=self.access_token,
                    scope_key=scope_key,
                    key=key,
                    lease_seconds=effective_lease,
                )
                break
            except RuntimeApiError as error:
                if error.status == 401:
                    self.refresh_access_token()
                    envelope = self._claim_once(
                        registration_id=registration_id,
                        access_token=self.access_token or "",
                        scope_key=scope_key,
                        key=key,
                        lease_seconds=effective_lease,
                    )
                    break
                if error.code == "stale_attempt":
                    if retry_index >= 1:
                        raise
                    # Cloud confirmed this exact claim/lease is stale: retire only this local claim,
                    # clear the active hint (without assuming an outcome), then get a fresh key.
                    self.state.clear_operations(scope_kind=scope_kind, scope_key=scope_key, operation="claim")
                    self.state.clear_active_attempt_hint(scope_key)
                    active = None
                    key = str(uuid.uuid4())
                    request_hash, payload_ref = self._claim_payload(lease_seconds)
                    self.state.begin_operation(
                        scope_kind=scope_kind, scope_key=scope_key, operation="claim",
                        idempotency_key=key, attempt_id=None, fence=None,
                        request_sha256=request_hash, payload_ref=payload_ref,
                    )
                    effective_lease = int(lease_seconds)
                    continue
                raise

        if envelope is None:
            self.state.complete_operation(
                scope_kind=scope_kind, scope_key=scope_key, operation="claim",
                idempotency_key=key, response={"status": "none"},
            )
            self.state.clear_operations(scope_kind=scope_kind, scope_key=scope_key, operation="claim")
            return None
        attempt = ActiveAttempt(
            attempt_id=str(envelope["attempt_id"]),
            attempt_number=int(envelope["attempt_number"]),
            fence=int(envelope["fence"]),
            run_id=str(envelope.get("run_id") or ""),
            run_stage_id=str(envelope.get("run_stage_id") or ""),
            stage_key=str(envelope.get("stage_key") or ""),
            agent_public_id=str(envelope.get("agent_public_id") or self.agent_public_id or ""),
            context=dict(envelope.get("context") or {}),
            lease_expires_at=float(envelope.get("lease_expires_at") or (_time.time() + effective_lease)),
        )
        self.state.record_attempt(
            runtime_registration_public_id=scope_key,
            attempt_id=attempt.attempt_id, attempt_number=attempt.attempt_number,
            fence=attempt.fence, run_id=attempt.run_id, run_stage_id=attempt.run_stage_id,
            stage_key=attempt.stage_key, agent_public_id=attempt.agent_public_id,
            context=attempt.context, lease_expires_at=attempt.lease_expires_at,
        )
        self.state.complete_operation(
            scope_kind=scope_kind, scope_key=scope_key, operation="claim",
            idempotency_key=key, response=envelope,
        )
        return attempt

    def heartbeat(self, attempt: ActiveAttempt) -> dict[str, Any]:
        if self.access_token is None:
            raise RestStateError("session_not_ready", "access token is unavailable")
        try:
            return self.api.heartbeat(
                attempt_id=attempt.attempt_id, fence=attempt.fence,
                access_token=self.access_token, idempotency_key=str(uuid.uuid4()),
            )
        except RuntimeApiError as error:
            if error.status != 401:
                raise
            self.refresh_access_token()
            return self.api.heartbeat(
                attempt_id=attempt.attempt_id, fence=attempt.fence,
                access_token=self.access_token or "", idempotency_key=str(uuid.uuid4()),
            )

    def terminalize_attempt(self, attempt: ActiveAttempt, *, cloud_status: str) -> None:
        """Store the cloud-reported terminal outcome, then retire the claim key."""
        self.state.mark_attempt_terminal(attempt.attempt_id, cloud_status)
        scope_key = self.registration["runtime_registration_public_id"] if self.registration else None
        if scope_key:
            self.state.clear_operations(scope_kind="registration", scope_key=scope_key, operation="claim")
