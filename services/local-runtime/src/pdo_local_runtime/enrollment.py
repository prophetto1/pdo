"""Secret-safe, one-time enrollment for the PDO local runtime."""

from __future__ import annotations

import getpass
import re
import sys
import unicodedata
from collections.abc import Callable
from typing import TextIO

import grpc

from pdo.local_runtime.v1 import common_pb2, enrollment_pb2, enrollment_pb2_grpc
from pdo_local_runtime.config import BindingConfig, target_is_loopback
from pdo_local_runtime.credentials import BindingCredentialStore
from pdo_local_runtime.state import RuntimeState

PROTOCOL_VERSION = 1
ENROLLMENT_TIMEOUT_SECONDS = 15.0
CHANNEL_OPTIONS = (
    ("grpc.max_send_message_length", 1_048_576),
    ("grpc.max_receive_message_length", 1_048_576),
    ("grpc.enable_retries", 0),
)
INSECURE_LOOPBACK_CHANNEL_OPTIONS = (
    *CHANNEL_OPTIONS,
    ("grpc.enable_http_proxy", 0),
)
FOUNDATION_CAPABILITIES = (
    common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,
    common_pb2.CAPABILITY_RUNTIME_CAPABILITIES_READ,
    common_pb2.CAPABILITY_RUNTIME_DIAGNOSTICS_ECHO,
    common_pb2.CAPABILITY_RUNTIME_EVENTS_WRITE,
)

_ENROLLMENT_SECRET = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_BINDING_CREDENTIAL = re.compile(r"^[A-Za-z0-9_-]{40,128}$")
_MAX_MACHINE_LABEL_CHARS = 160
_MAX_RUNTIME_VERSION_CHARS = 64


class EnrollmentError(RuntimeError):
    """An enrollment failure whose text is safe for operator-facing output."""

    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        super().__init__(safe_message)


def _delete_credential_best_effort(
    credential_store: BindingCredentialStore,
    binding_id: str,
) -> bool:
    try:
        credential_store.delete(binding_id)
    except Exception:  # noqa: BLE001 - cleanup errors are untrusted and must stay secret-safe
        return False
    return True


def _safe_text(value: str, field: str, maximum: int) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not normalized or len(normalized) > maximum:
        raise EnrollmentError("invalid_enrollment_input", f"{field} is invalid")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise EnrollmentError("invalid_enrollment_input", f"{field} is invalid")
    return normalized


def _secret(value: str) -> str:
    raw = str(value or "")
    if _ENROLLMENT_SECRET.fullmatch(raw) is None:
        raise EnrollmentError("invalid_enrollment_secret", "enrollment secret is invalid")
    return raw


def read_enrollment_secret(
    *,
    secret_stdin: bool,
    stdin: TextIO | None = None,
    getpass_reader: Callable[[str], str] | None = None,
) -> str:
    """Read one secret without consulting arguments or environment variables."""

    if not isinstance(secret_stdin, bool):
        raise TypeError("secret_stdin must be a boolean")
    if secret_stdin:
        source = sys.stdin if stdin is None else stdin
        value = source.readline().rstrip("\r\n")
    else:
        reader = getpass.getpass if getpass_reader is None else getpass_reader
        value = reader("Enrollment secret: ")
    return _secret(value)


def create_channel(
    *,
    target: str,
    allow_insecure_loopback: bool,
) -> grpc.aio.Channel:
    """Create a secure channel, except for an explicitly enabled loopback test."""

    if not isinstance(allow_insecure_loopback, bool):
        raise TypeError("allow_insecure_loopback must be a boolean")
    loopback = target_is_loopback(target)
    if allow_insecure_loopback:
        if not loopback:
            raise ValueError("insecure transport is legal only for a loopback target")
        return grpc.aio.insecure_channel(target, options=INSECURE_LOOPBACK_CHANNEL_OPTIONS)
    credentials = grpc.ssl_channel_credentials()
    return grpc.aio.secure_channel(target, credentials, options=CHANNEL_OPTIONS)


def _validate_issued_at(response: enrollment_pb2.EnrollResponse) -> None:
    if not response.HasField("issued_at") or response.issued_at.seconds <= 0:
        raise EnrollmentError("invalid_enrollment_response", "enrollment response is invalid")
    try:
        response.issued_at.ToDatetime()
    except (OverflowError, ValueError):
        raise EnrollmentError(
            "invalid_enrollment_response",
            "enrollment response is invalid",
        ) from None


class EnrollmentClient:
    """Redeem one enrollment grant and persist only its safe binding projection."""

    def __init__(
        self,
        *,
        state: RuntimeState,
        credential_store: BindingCredentialStore,
        runtime_version: str,
    ) -> None:
        self._state = state
        self._credential_store = credential_store
        self._runtime_version = _safe_text(
            runtime_version,
            "runtime_version",
            _MAX_RUNTIME_VERSION_CHARS,
        )

    async def enroll(
        self,
        *,
        target: str,
        enrollment_secret: str,
        machine_label: str,
        allow_insecure_loopback: bool,
    ) -> BindingConfig:
        """Redeem a grant with a non-retried 15-second unary RPC."""

        installation_id = self._state.get_or_create_installation_id()
        label = _safe_text(machine_label, "machine_label", _MAX_MACHINE_LABEL_CHARS)
        secret_value = _secret(enrollment_secret)
        channel: grpc.aio.Channel | None = None
        request: enrollment_pb2.EnrollRequest | None = None
        response: enrollment_pb2.EnrollResponse | None = None
        binding_credential = ""
        try:
            channel = create_channel(
                target=target,
                allow_insecure_loopback=allow_insecure_loopback,
            )
            request = enrollment_pb2.EnrollRequest(
                enrollment_secret=secret_value,
                runtime=common_pb2.RuntimeDescriptor(
                    installation_id=str(installation_id),
                    machine_label=label,
                    platform=common_pb2.RUNTIME_PLATFORM_WINDOWS,
                    runtime_version=self._runtime_version,
                    capabilities=FOUNDATION_CAPABILITIES,
                ),
                protocol_version=PROTOCOL_VERSION,
            )
            secret_value = ""
            enrollment_secret = ""
            stub = enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceStub(channel)
            try:
                response = await stub.Enroll(request, timeout=ENROLLMENT_TIMEOUT_SECONDS)
            except grpc.RpcError as error:
                status = error.code()
                category = status.name.casefold() if status is not None else "rpc_failure"
                raise EnrollmentError(
                    "enrollment_rpc_failed",
                    f"enrollment failed with safe status {category}",
                ) from None

            if response.protocol_version != PROTOCOL_VERSION:
                raise EnrollmentError(
                    "unsupported_protocol",
                    "enrollment response protocol is unsupported",
                )
            if response.server_last_accepted_client_sequence != 0:
                raise EnrollmentError(
                    "invalid_enrollment_cursor",
                    "enrollment response cursor is invalid",
                )
            _validate_issued_at(response)
            binding_credential = str(response.binding_credential or "")
            if _BINDING_CREDENTIAL.fullmatch(binding_credential) is None:
                raise EnrollmentError(
                    "invalid_binding_credential",
                    "enrollment response credential is invalid",
                )
            binding_id = str(response.binding_id or "")
            expected_account = f"binding:{binding_id}"
            safe_binding = BindingConfig(
                binding_public_id=binding_id,
                organization_public_id=response.organization_public_id,
                project_public_id=response.project_public_id,
                installation_id=installation_id,
                grpc_target=target,
                protocol_version=response.protocol_version,
                allow_insecure_loopback=allow_insecure_loopback,
                credential_account=expected_account,
            )

            request.Clear()
            request = None
            response.Clear()
            response = None

            try:
                account = self._credential_store.set(binding_id, binding_credential)
            except Exception:  # noqa: BLE001 - backend errors may contain secret material
                raise EnrollmentError(
                    "credential_persistence_failed",
                    "binding credential storage failed; revoke the server binding and enroll again",
                ) from None
            finally:
                binding_credential = ""
            if account != expected_account:
                _delete_credential_best_effort(self._credential_store, binding_id)
                raise EnrollmentError(
                    "credential_account_mismatch",
                    "binding credential storage failed; revoke the server binding and enroll again",
                )
            try:
                self._state.add_binding(safe_binding)
            except Exception:  # noqa: BLE001 - state failures are normalized to safe output
                _delete_credential_best_effort(self._credential_store, binding_id)
                raise EnrollmentError(
                    "binding_persistence_failed",
                    "local binding storage failed; revoke the server binding and enroll again",
                ) from None
            return safe_binding
        finally:
            secret_value = ""
            enrollment_secret = ""
            binding_credential = ""
            if request is not None:
                request.Clear()
            if response is not None:
                response.Clear()
            if channel is not None:
                await channel.close()
