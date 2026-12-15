"""Fail-closed AES-GCM envelopes and callback-scoped credential access.

The public connection surface stores only :class:`CredentialEnvelope` bytes.
Plaintext is created inside ``ProviderCredentialBroker`` for one callback and
the view is invalidated on every exit path. This module deliberately exposes no
``get_secret``-style API.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, fields as dataclass_fields, is_dataclass
from hashlib import sha256
import inspect
import json
import re
import secrets
from types import MappingProxyType
from typing import TypeVar

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.schemas.provider_catalog import CredentialSchemaDescriptor


ALGORITHM = "AES-256-GCM"
MAX_FIELD_BYTES = 8 * 1024
MAX_PAYLOAD_BYTES = 32 * 1024
_KEY_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_T = TypeVar("_T")


class CredentialConfigurationError(RuntimeError):
    """The operator-supplied keyring is absent or malformed."""


class CredentialValidationError(ValueError):
    """Credential input does not match its static catalog schema."""


class CredentialDecryptionError(RuntimeError):
    """An envelope cannot be safely opened with its bound identity."""


class CredentialConsumerError(RuntimeError):
    """A callback violated the credential-lifetime contract or failed."""


def _decode_key(value: object) -> bytes:
    if not isinstance(value, str) or not value or "=" in value:
        raise CredentialConfigurationError("credential keyring contains a malformed key")
    try:
        padding = "=" * ((4 - len(value) % 4) % 4)
        decoded = base64.b64decode(value + padding, altchars=b"-_", validate=True)
    except (ValueError, TypeError) as error:
        raise CredentialConfigurationError("credential keyring contains a malformed key") from error
    canonical = base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=")
    if canonical != value or len(decoded) != 32:
        raise CredentialConfigurationError("credential keyring requires canonical 32-byte keys")
    return decoded


@dataclass(frozen=True, slots=True, repr=False)
class CredentialKeyring:
    """Parsed immutable master-key material indexed by finite key version."""

    _keys: Mapping[str, bytes]
    active_version: str

    @classmethod
    def parse(cls, raw_json: str, active_version: str) -> CredentialKeyring:
        if not raw_json or not active_version:
            raise CredentialConfigurationError("provider credential keyring is not configured")
        try:
            value = json.loads(raw_json)
        except json.JSONDecodeError as error:
            raise CredentialConfigurationError(
                "provider credential keyring is malformed"
            ) from error
        if not isinstance(value, dict) or not value:
            raise CredentialConfigurationError(
                "provider credential keyring must be a nonempty object"
            )
        parsed: dict[str, bytes] = {}
        for version, encoded in value.items():
            if not isinstance(version, str) or _KEY_VERSION.fullmatch(version) is None:
                raise CredentialConfigurationError("credential keyring contains an invalid version")
            parsed[version] = _decode_key(encoded)
        if active_version not in parsed:
            raise CredentialConfigurationError("active credential key version is unavailable")
        return cls(MappingProxyType(parsed), active_version)

    def key(self, version: str) -> bytes:
        try:
            return self._keys[version]
        except KeyError as error:
            raise CredentialDecryptionError("provider credential could not be decrypted") from error

    def __repr__(self) -> str:
        return f"<CredentialKeyring versions={len(self._keys)} active=redacted>"


@dataclass(frozen=True, slots=True)
class CredentialBinding:
    connection_public_id: str
    organization_id: str
    provider_id: str
    auth_method_id: str
    credential_schema_id: str
    credential_schema_version: int
    connection_version: int
    capability: str
    adapter_id: str


@dataclass(frozen=True, slots=True, repr=False)
class CredentialEnvelope:
    algorithm: str
    key_version: str
    nonce: bytes
    ciphertext: bytes
    credential_schema_id: str
    credential_schema_version: int
    version: int

    def __repr__(self) -> str:
        return (
            "<CredentialEnvelope "
            f"algorithm={self.algorithm!r} key_version={self.key_version!r} "
            f"version={self.version} ciphertext=redacted>"
        )


@dataclass(frozen=True, slots=True, repr=False)
class CredentialRecord:
    binding: CredentialBinding
    schema: CredentialSchemaDescriptor
    envelope: CredentialEnvelope

    def __repr__(self) -> str:
        return (
            "<CredentialRecord "
            f"connection_public_id={self.binding.connection_public_id!r} envelope=redacted>"
        )


def _schema_fields(schema: CredentialSchemaDescriptor) -> dict[str, object]:
    return {field.field_id: field for field in schema.fields}


def _canonical_plaintext(
    schema: CredentialSchemaDescriptor,
    values: Mapping[str, object],
) -> bytes:
    if not isinstance(values, Mapping):
        raise CredentialValidationError("credential fields must be an object")
    declared = _schema_fields(schema)
    supplied = set(values)
    unknown = supplied - set(declared)
    if unknown:
        raise CredentialValidationError("credential contains an unknown field")
    missing = {
        field.field_id
        for field in schema.fields
        if field.required and field.field_id not in supplied
    }
    if missing:
        raise CredentialValidationError("credential is missing a required field")

    canonical: dict[str, str] = {}
    for field_id, raw in values.items():
        descriptor = declared[field_id]
        if descriptor.input_kind not in {"secret", "text", "select"}:
            raise CredentialValidationError("credential schema field is not string-valued")
        if not isinstance(raw, str):
            raise CredentialValidationError("credential field must be a string")
        encoded = raw.encode("utf-8")
        if not raw or len(encoded) > MAX_FIELD_BYTES:
            raise CredentialValidationError("credential field length is invalid")
        if descriptor.allowed_values is not None and raw not in descriptor.allowed_values:
            raise CredentialValidationError("credential field value is not allowed")
        canonical[field_id] = raw

    payload = json.dumps(
        canonical,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise CredentialValidationError("credential payload is too large")
    return payload


def _associated_data(
    binding: CredentialBinding,
    *,
    algorithm: str,
    key_version: str,
) -> bytes:
    value = {
        "algorithm": algorithm,
        "auth_method_id": binding.auth_method_id,
        "connection_public_id": binding.connection_public_id,
        "credential_schema_id": binding.credential_schema_id,
        "credential_schema_version": binding.credential_schema_version,
        "key_version": key_version,
        "organization_id": binding.organization_id,
        "provider_id": binding.provider_id,
    }
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


class CredentialCrypto:
    def __init__(self, keyring: CredentialKeyring):
        self._keyring = keyring

    def encrypt(
        self,
        binding: CredentialBinding,
        schema: CredentialSchemaDescriptor,
        values: Mapping[str, object],
        *,
        key_version: str | None = None,
        envelope_version: int = 1,
    ) -> CredentialEnvelope:
        self._validate_binding_schema(binding, schema)
        if envelope_version < 1:
            raise CredentialValidationError("credential envelope version must be positive")
        version = key_version or self._keyring.active_version
        plaintext = _canonical_plaintext(schema, values)
        nonce = secrets.token_bytes(12)
        aad = _associated_data(binding, algorithm=ALGORITHM, key_version=version)
        ciphertext = AESGCM(self._keyring.key(version)).encrypt(nonce, plaintext, aad)
        return CredentialEnvelope(
            algorithm=ALGORITHM,
            key_version=version,
            nonce=nonce,
            ciphertext=ciphertext,
            credential_schema_id=schema.schema_id,
            credential_schema_version=schema.version,
            version=envelope_version,
        )

    def decrypt(
        self,
        binding: CredentialBinding,
        schema: CredentialSchemaDescriptor,
        envelope: CredentialEnvelope,
    ) -> dict[str, str]:
        if (
            binding.credential_schema_id != schema.schema_id
            or binding.credential_schema_version != schema.version
            or envelope.algorithm != ALGORITHM
            or envelope.credential_schema_id != schema.schema_id
            or envelope.credential_schema_version != schema.version
            or len(envelope.nonce) != 12
            or envelope.version < 1
        ):
            raise CredentialDecryptionError("provider credential could not be decrypted")
        aad = _associated_data(
            binding,
            algorithm=envelope.algorithm,
            key_version=envelope.key_version,
        )
        try:
            plaintext = AESGCM(self._keyring.key(envelope.key_version)).decrypt(
                envelope.nonce,
                envelope.ciphertext,
                aad,
            )
            raw = json.loads(plaintext.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("payload is not an object")
            canonical = _canonical_plaintext(schema, raw)
            if canonical != plaintext:
                raise ValueError("payload is not canonical")
            return {str(key): str(value) for key, value in raw.items()}
        except (
            InvalidTag,
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
            TypeError,
        ) as error:
            raise CredentialDecryptionError("provider credential could not be decrypted") from error

    def rewrap(
        self,
        binding: CredentialBinding,
        schema: CredentialSchemaDescriptor,
        envelope: CredentialEnvelope,
        *,
        target_key_version: str | None = None,
    ) -> CredentialEnvelope:
        plaintext = self.decrypt(binding, schema, envelope)
        return self.encrypt(
            binding,
            schema,
            plaintext,
            key_version=target_key_version or self._keyring.active_version,
            envelope_version=envelope.version + 1,
        )

    @staticmethod
    def _validate_binding_schema(
        binding: CredentialBinding,
        schema: CredentialSchemaDescriptor,
    ) -> None:
        if (
            binding.credential_schema_id != schema.schema_id
            or binding.credential_schema_version != schema.version
        ):
            raise CredentialValidationError("credential schema does not match the connection")


class CredentialView:
    """Non-serializable, invalidatable accessor for one callback invocation."""

    __slots__ = ("_values", "_valid")

    def __init__(self, values: Mapping[str, str]):
        self._values: dict[str, str] = dict(values)
        self._valid = True

    def require(self, field_id: str) -> str:
        if not self._valid:
            raise CredentialConsumerError("credential view is no longer available")
        try:
            return self._values[field_id]
        except KeyError as error:
            raise CredentialConsumerError("credential field is unavailable") from error

    def optional(self, field_id: str) -> str | None:
        if not self._valid:
            raise CredentialConsumerError("credential view is no longer available")
        return self._values.get(field_id)

    def field_ids(self) -> tuple[str, ...]:
        if not self._valid:
            raise CredentialConsumerError("credential view is no longer available")
        return tuple(sorted(self._values))

    def _invalidate(self) -> None:
        self._values.clear()
        self._valid = False

    def __repr__(self) -> str:
        return "<CredentialView redacted>"

    __str__ = __repr__


def _contains_forbidden_result(value: object, secrets_in_use: frozenset[str]) -> bool:
    if isinstance(value, CredentialView):
        return True
    if isinstance(value, str):
        return any(secret in value for secret in secrets_in_use)
    if isinstance(value, bytes):
        return any(secret.encode("utf-8") in value for secret in secrets_in_use)
    if isinstance(value, Mapping):
        return any(
            _contains_forbidden_result(key, secrets_in_use)
            or _contains_forbidden_result(nested, secrets_in_use)
            for key, nested in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_forbidden_result(nested, secrets_in_use) for nested in value)
    if is_dataclass(value) and not isinstance(value, type):
        return any(
            _contains_forbidden_result(getattr(value, field.name), secrets_in_use)
            for field in dataclass_fields(value)
        )
    return False


def _same_binding(requested: CredentialBinding, current: CredentialBinding) -> bool:
    return requested == current


class ProviderCredentialBroker:
    """Revalidate, decrypt, invoke one callback, and invalidate on all exits."""

    def __init__(
        self,
        crypto: CredentialCrypto,
        load_current: Callable[[str], CredentialRecord],
    ):
        self._crypto = crypto
        self._load_current = load_current

    def with_secret(
        self,
        binding: CredentialBinding,
        consumer: Callable[[CredentialView], _T],
    ) -> _T:
        from app.provider_observability import (
            add_provider_counter,
            provider_span,
            set_provider_span_result,
        )

        span_attrs = {
            "provider.capability": binding.capability,
            "provider.provider_id": binding.provider_id,
            "provider.adapter_id": binding.adapter_id,
            "provider.connection_revision_present": True,
        }
        metric_base = {
            "provider.capability": binding.capability,
            "provider.provider_id": binding.provider_id,
        }
        with provider_span("provider.credential.use", span_attrs) as span:
            try:
                result = self._with_secret_unobserved(binding, consumer)
            except CredentialConsumerError:
                reason_code = "provider.credential_operation_failed"
                set_provider_span_result(span, result="failed", reason_code=reason_code)
                add_provider_counter(
                    "pdo.provider.credential.operations",
                    attrs={
                        **metric_base,
                        "provider.result": "failed",
                        "provider.reason_code": reason_code,
                    },
                )
                raise
            set_provider_span_result(span, result="ok")
            add_provider_counter(
                "pdo.provider.credential.operations",
                attrs={**metric_base, "provider.result": "ok"},
            )
            return result

    def _with_secret_unobserved(
        self,
        binding: CredentialBinding,
        consumer: Callable[[CredentialView], _T],
    ) -> _T:
        record = self._load_and_validate(binding)
        values = self._crypto.decrypt(binding, record.schema, record.envelope)
        view = CredentialView(values)
        exact_values = frozenset(values.values())
        try:
            result = consumer(view)
            if inspect.isawaitable(result):
                raise CredentialConsumerError(
                    "async credential consumer requires with_secret_async"
                )
            if _contains_forbidden_result(result, exact_values):
                raise CredentialConsumerError(
                    "credential consumer attempted to return secret material"
                )
            return result
        except CredentialConsumerError:
            raise
        except BaseException:
            raise CredentialConsumerError("credential consumer failed") from None
        finally:
            view._invalidate()
            values.clear()

    async def with_secret_async(
        self,
        binding: CredentialBinding,
        consumer: Callable[[CredentialView], Awaitable[_T] | _T],
    ) -> _T:
        from app.provider_observability import (
            add_provider_counter,
            provider_span,
            set_provider_span_result,
        )

        span_attrs = {
            "provider.capability": binding.capability,
            "provider.provider_id": binding.provider_id,
            "provider.adapter_id": binding.adapter_id,
            "provider.connection_revision_present": True,
        }
        metric_base = {
            "provider.capability": binding.capability,
            "provider.provider_id": binding.provider_id,
        }
        with provider_span("provider.credential.use", span_attrs) as span:
            try:
                result = await self._with_secret_async_unobserved(binding, consumer)
            except asyncio.CancelledError:
                reason_code = "provider.action_cancelled"
                set_provider_span_result(span, result="cancelled", reason_code=reason_code)
                add_provider_counter(
                    "pdo.provider.credential.operations",
                    attrs={
                        **metric_base,
                        "provider.result": "cancelled",
                        "provider.reason_code": reason_code,
                    },
                )
                raise
            except CredentialConsumerError:
                reason_code = "provider.credential_operation_failed"
                set_provider_span_result(span, result="failed", reason_code=reason_code)
                add_provider_counter(
                    "pdo.provider.credential.operations",
                    attrs={
                        **metric_base,
                        "provider.result": "failed",
                        "provider.reason_code": reason_code,
                    },
                )
                raise
            set_provider_span_result(span, result="ok")
            add_provider_counter(
                "pdo.provider.credential.operations",
                attrs={**metric_base, "provider.result": "ok"},
            )
            return result

    async def _with_secret_async_unobserved(
        self,
        binding: CredentialBinding,
        consumer: Callable[[CredentialView], Awaitable[_T] | _T],
    ) -> _T:
        record = self._load_and_validate(binding)
        values = self._crypto.decrypt(binding, record.schema, record.envelope)
        view = CredentialView(values)
        exact_values = frozenset(values.values())
        try:
            result = consumer(view)
            if inspect.isawaitable(result):
                result = await result
            if _contains_forbidden_result(result, exact_values):
                raise CredentialConsumerError(
                    "credential consumer attempted to return secret material"
                )
            return result
        except (CredentialConsumerError, asyncio.CancelledError):
            raise
        except BaseException:
            raise CredentialConsumerError("credential consumer failed") from None
        finally:
            view._invalidate()
            values.clear()

    def _load_and_validate(self, binding: CredentialBinding) -> CredentialRecord:
        try:
            record = self._load_current(binding.connection_public_id)
        except BaseException:
            raise CredentialConsumerError("credential binding is unavailable") from None
        if not _same_binding(binding, record.binding):
            raise CredentialConsumerError("credential binding is no longer current")
        return record


def envelope_fingerprint(envelope: CredentialEnvelope) -> str:
    """Safe diagnostic hash over ciphertext metadata, never plaintext."""

    digest = sha256()
    digest.update(envelope.algorithm.encode("ascii"))
    digest.update(b"\0")
    digest.update(envelope.key_version.encode("ascii"))
    digest.update(b"\0")
    digest.update(envelope.nonce)
    digest.update(envelope.ciphertext)
    return digest.hexdigest()
