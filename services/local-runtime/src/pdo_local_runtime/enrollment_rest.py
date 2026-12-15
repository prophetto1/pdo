"""REST pairing client for the Phase 3 cloud inbox runtime protocol."""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable

from pdo_local_runtime.config import RestBindingConfig, parse_rest_base_url
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.rest_state import RestRuntimeState

PROTOCOL_VERSION = 2
ENROLLMENT_TIMEOUT_SECONDS = 15.0
FOUNDATION_CAPABILITIES = (
    "runtime.health.read",
    "runtime.capabilities.read",
    "runtime.diagnostics.echo",
    "runtime.events.write",
)
PHASE3_CAPABILITIES = (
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
)
ENROLLMENT_CAPABILITIES = tuple(sorted(FOUNDATION_CAPABILITIES + PHASE3_CAPABILITIES))

_ENROLLMENT_SECRET = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_HOST_CREDENTIAL = re.compile(r"^[A-Za-z0-9_-]{40,128}$")
_BINDING_ID = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")
_HOST_PUBLIC_ID = re.compile(r"^rth_[A-Za-z0-9_-]{1,72}$")
_PUBLIC_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_MAX_LABEL = 160
_MAX_VERSION = 64

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


class RestEnrollmentError(RuntimeError):
    """Secret-safe REST enrollment failure."""

    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        super().__init__(safe_message)


def _safe_text(value: str, field: str, maximum: int) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not normalized or len(normalized) > maximum:
        raise RestEnrollmentError("invalid_enrollment_input", f"{field} is invalid")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise RestEnrollmentError("invalid_enrollment_input", f"{field} is invalid")
    return normalized


def _secret(value: str) -> str:
    raw = str(value or "")
    if _ENROLLMENT_SECRET.fullmatch(raw) is None:
        raise RestEnrollmentError("invalid_enrollment_secret", "enrollment secret is invalid")
    return raw


def default_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
) -> tuple[int, bytes]:
    request = urllib.request.Request(url=url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=ENROLLMENT_TIMEOUT_SECONDS) as response:
            return int(response.status), response.read(1_048_576)
    except urllib.error.HTTPError as error:
        return int(error.code), error.read(1_048_576) if error.fp is not None else b""
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RestEnrollmentError("enrollment_network_failed", "enrollment service is unavailable") from None


class RestEnrollmentClient:
    def __init__(
        self,
        *,
        state: RestRuntimeState,
        credential_store: KeyringBindingCredentialStore,
        runtime_version: str,
        transport: Transport = default_transport,
    ) -> None:
        self._state = state
        self._credential_store = credential_store
        self._runtime_version = _safe_text(runtime_version, "runtime_version", _MAX_VERSION)
        self._transport = transport

    def pair(
        self,
        *,
        base_url: str,
        enrollment_secret: str,
        machine_label: str,
        allow_insecure_loopback: bool = False,
        idempotency_key: str | None = None,
        installation_id: uuid.UUID,
    ) -> RestBindingConfig:
        canonical_base = parse_rest_base_url(
            base_url, allow_insecure_loopback=bool(allow_insecure_loopback)
        )
        secret = _secret(enrollment_secret)
        label = _safe_text(machine_label, "machine_label", _MAX_LABEL)
        installation = installation_id
        if not isinstance(installation, uuid.UUID):
            raise RestEnrollmentError("invalid_enrollment_input", "installation_id is invalid")
        persistent_pairing = idempotency_key is None
        key = str(idempotency_key) if idempotency_key is not None else self._state.begin_pairing(
            installation_id=str(installation), runtime_base_url=canonical_base
        )
        body = json.dumps(
            {
                "enrollment_secret": secret,
                "installation_id": str(installation),
                "machine_label": label,
                "runtime_version": self._runtime_version,
                "platform": "windows",
                "capabilities": list(ENROLLMENT_CAPABILITIES),
            },
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {"Content-Type": "application/json", "Idempotency-Key": key}
        try:
            status, raw = self._transport(
                "POST", f"{canonical_base}/api/runtime/v1/hosts/enroll", headers, body
            )
        finally:
            secret = ""
        if status != 201:
            if persistent_pairing and 400 <= status < 500:
                self._state.finish_pairing(installation_id=str(installation), runtime_base_url=canonical_base)
            raise RestEnrollmentError(
                "enrollment_denied",
                f"REST enrollment failed with safe status {status}",
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise RestEnrollmentError("invalid_enrollment_response", "enrollment response is invalid") from None
        if not isinstance(payload, dict):
            raise RestEnrollmentError("invalid_enrollment_response", "enrollment response is invalid")
        binding_id = str(payload.get("local_runtime_binding_id") or "")
        host_id = str(payload.get("host_id") or "")
        host_public_id = str(payload.get("host_public_id") or "")
        org_id = str(payload.get("organization_public_id") or "")
        project_id = str(payload.get("project_public_id") or "")
        credential = str(payload.get("host_credential") or "")
        if (
            _BINDING_ID.fullmatch(binding_id) is None
            or _HOST_PUBLIC_ID.fullmatch(host_public_id) is None
            or not host_id
            or _PUBLIC_ID.fullmatch(org_id) is None
            or _PUBLIC_ID.fullmatch(project_id) is None
            or _HOST_CREDENTIAL.fullmatch(credential) is None
        ):
            raise RestEnrollmentError("invalid_enrollment_response", "enrollment response is invalid")
        config = RestBindingConfig(
            binding_public_id=binding_id,
            host_id=host_id,
            host_public_id=host_public_id,
            organization_public_id=org_id,
            project_public_id=project_id,
            installation_id=installation,
            runtime_base_url=canonical_base,
            allow_insecure_loopback=bool(allow_insecure_loopback),
            credential_account=f"binding:{binding_id}",
        )
        try:
            account = self._credential_store.set(binding_id, credential)
        except Exception:  # noqa: BLE001 - backend error may contain secret material
            raise RestEnrollmentError(
                "credential_persistence_failed",
                "host credential storage failed; revoke the server binding and pair again",
            ) from None
        finally:
            credential = ""
        if account != config.credential_account:
            try:
                self._credential_store.delete(binding_id)
            except Exception:  # noqa: BLE001, S110
                pass
            raise RestEnrollmentError(
                "credential_account_mismatch",
                "host credential storage failed; revoke the server binding and pair again",
            )
        try:
            self._state.add_rest_binding(config)
        except Exception:  # noqa: BLE001
            try:
                self._credential_store.delete(binding_id)
            except Exception:  # noqa: BLE001, S110
                pass
            raise RestEnrollmentError(
                "binding_persistence_failed",
                "local REST binding state could not be saved",
            ) from None
        if persistent_pairing:
            self._state.finish_pairing(installation_id=str(installation), runtime_base_url=canonical_base)
        return config
