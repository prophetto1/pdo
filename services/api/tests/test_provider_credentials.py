from __future__ import annotations

import asyncio
import base64
import json

import pytest

from app.provider_credentials import (
    CredentialBinding,
    CredentialConfigurationError,
    CredentialConsumerError,
    CredentialCrypto,
    CredentialDecryptionError,
    CredentialEnvelope,
    CredentialKeyring,
    CredentialRecord,
    CredentialValidationError,
    ProviderCredentialBroker,
)
from app.schemas.provider_catalog import CredentialField, CredentialSchemaDescriptor, Provenance


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _schema() -> CredentialSchemaDescriptor:
    provenance = Provenance(source="test", revision="test-v1")
    return CredentialSchemaDescriptor(
        schema_id="openai.api-key.v1",
        version=1,
        fields=[
            CredentialField(
                field_id="api_key",
                input_kind="secret",
                required=True,
                label="API key",
                help="Deterministic test credential.",
            ),
            CredentialField(
                field_id="organization",
                input_kind="text",
                required=False,
                label="Organization",
                help="Optional organization identifier.",
            ),
        ],
        provenance=provenance,
    )


def _binding(**overrides: object) -> CredentialBinding:
    values: dict[str, object] = {
        "connection_public_id": "pc_0123456789abcdef0123456789abcdef",
        "organization_id": "11111111-1111-1111-1111-111111111111",
        "provider_id": "openai",
        "auth_method_id": "openai.api-key",
        "credential_schema_id": "openai.api-key.v1",
        "credential_schema_version": 1,
        "connection_version": 7,
        "capability": "llm",
        "adapter_id": "openai.api",
    }
    values.update(overrides)
    return CredentialBinding(**values)  # type: ignore[arg-type]


def _keyring() -> CredentialKeyring:
    return CredentialKeyring.parse(
        json.dumps({"v1": _b64url(bytes(range(32))), "v2": _b64url(bytes(range(1, 33)))}),
        "v1",
    )


def test_keyring_is_closed_canonical_and_requires_active_aes256_key() -> None:
    keyring = _keyring()
    assert keyring.active_version == "v1"
    assert keyring.key("v1") == bytes(range(32))

    invalid_values = [
        ("", "v1"),
        ("[]", "v1"),
        (json.dumps({"v1": _b64url(b"short")}), "v1"),
        (json.dumps({"v1": _b64url(bytes(32)) + "="}), "v1"),
        (json.dumps({"v1": _b64url(bytes(32))}), "missing"),
        (json.dumps({"v1": _b64url(bytes(32)), "bad key": _b64url(bytes(32))}), "v1"),
    ]
    for raw, active in invalid_values:
        with pytest.raises(CredentialConfigurationError):
            CredentialKeyring.parse(raw, active)


def test_encrypts_canonical_payload_with_fresh_nonce_and_bound_aad() -> None:
    crypto = CredentialCrypto(_keyring())
    schema = _schema()
    binding = _binding()
    plaintext = {"organization": "org-test", "api_key": "test-secret-value"}

    first = crypto.encrypt(binding, schema, plaintext)
    second = crypto.encrypt(binding, schema, plaintext)

    assert first.algorithm == "AES-256-GCM"
    assert len(first.nonce) == 12
    assert first.nonce != second.nonce
    assert first.ciphertext != second.ciphertext
    assert b"test-secret-value" not in first.ciphertext
    assert crypto.decrypt(binding, schema, first) == {
        "api_key": "test-secret-value",
        "organization": "org-test",
    }

    substitutions = [
        _binding(connection_public_id="pc_ffffffffffffffffffffffffffffffff"),
        _binding(organization_id="22222222-2222-2222-2222-222222222222"),
        _binding(provider_id="xai"),
        _binding(auth_method_id="xai.api-key"),
        _binding(credential_schema_id="xai.api-key.v1"),
    ]
    for substituted in substitutions:
        with pytest.raises(CredentialDecryptionError, match="could not be decrypted"):
            crypto.decrypt(substituted, schema, first)


def test_rejects_unknown_missing_non_string_and_oversized_fields_before_encryption() -> None:
    crypto = CredentialCrypto(_keyring())
    schema = _schema()
    binding = _binding()

    invalid = [
        {},
        {"api_key": "x", "unknown": "value"},
        {"api_key": 42},
        {"api_key": "x" * 8193},
    ]
    for fields in invalid:
        with pytest.raises(CredentialValidationError):
            crypto.encrypt(binding, schema, fields)  # type: ignore[arg-type]

    many_fields = CredentialSchemaDescriptor(
        schema_id=schema.schema_id,
        version=schema.version,
        fields=[
            CredentialField(
                field_id=f"field_{index}",
                input_kind="secret",
                required=True,
                label=f"Field {index}",
                help="Total payload bound test.",
            )
            for index in range(5)
        ],
        provenance=schema.provenance,
    )
    with pytest.raises(CredentialValidationError, match="payload is too large"):
        crypto.encrypt(
            _binding(credential_schema_id=many_fields.schema_id),
            many_fields,
            {f"field_{index}": "x" * 8000 for index in range(5)},
        )


def test_wrong_or_missing_key_version_fails_without_secret_material() -> None:
    schema = _schema()
    binding = _binding()
    envelope = CredentialCrypto(_keyring()).encrypt(binding, schema, {"api_key": "needle"})
    missing_keyring = CredentialKeyring.parse(
        json.dumps({"v2": _b64url(bytes(range(1, 33)))}),
        "v2",
    )

    with pytest.raises(CredentialDecryptionError) as caught:
        CredentialCrypto(missing_keyring).decrypt(binding, schema, envelope)
    assert "needle" not in str(caught.value)


def test_rotation_rewraps_without_changing_semantic_connection_revision() -> None:
    schema = _schema()
    binding = _binding(connection_version=17)
    first_crypto = CredentialCrypto(_keyring())
    first = first_crypto.encrypt(binding, schema, {"api_key": "rotate-me"}, envelope_version=4)
    rotated = first_crypto.rewrap(binding, schema, first, target_key_version="v2")

    assert rotated.key_version == "v2"
    assert rotated.version == 5
    assert rotated.nonce != first.nonce
    assert binding.connection_version == 17
    assert first_crypto.decrypt(binding, schema, rotated) == {"api_key": "rotate-me"}


def test_broker_is_callback_scoped_revalidates_and_redacts_failures() -> None:
    schema = _schema()
    binding = _binding()
    crypto = CredentialCrypto(_keyring())
    envelope = crypto.encrypt(binding, schema, {"api_key": "callback-secret"})
    current = CredentialRecord(binding=binding, schema=schema, envelope=envelope)
    calls = 0

    def load_current(public_id: str) -> CredentialRecord:
        nonlocal calls
        calls += 1
        assert public_id == binding.connection_public_id
        return current

    broker = ProviderCredentialBroker(crypto, load_current)
    captured: list[object] = []

    def consume(view):
        captured.append(view)
        assert repr(view) == "<CredentialView redacted>"
        assert view.require("api_key") == "callback-secret"
        return {"accepted": True}

    assert broker.with_secret(binding, consume) == {"accepted": True}
    assert calls == 1
    with pytest.raises(CredentialConsumerError, match="no longer available"):
        captured[0].require("api_key")  # type: ignore[union-attr]

    with pytest.raises(CredentialConsumerError) as caught:
        broker.with_secret(binding, lambda view: view.require("api_key"))
    assert "callback-secret" not in str(caught.value)

    def raises_secret(view):
        raise RuntimeError(view.require("api_key"))

    with pytest.raises(CredentialConsumerError) as caught:
        broker.with_secret(binding, raises_secret)
    assert "callback-secret" not in str(caught.value)


def test_broker_rejects_stale_binding_and_invalidates_after_async_callback() -> None:
    schema = _schema()
    binding = _binding()
    crypto = CredentialCrypto(_keyring())
    envelope = crypto.encrypt(binding, schema, {"api_key": "async-secret"})
    current = CredentialRecord(
        binding=_binding(connection_version=8), schema=schema, envelope=envelope
    )
    stale_broker = ProviderCredentialBroker(crypto, lambda _public_id: current)
    with pytest.raises(CredentialConsumerError, match="no longer current"):
        stale_broker.with_secret(binding, lambda _view: None)

    current = CredentialRecord(binding=binding, schema=schema, envelope=envelope)
    broker = ProviderCredentialBroker(crypto, lambda _public_id: current)
    captured: list[object] = []

    async def consume(view):
        captured.append(view)
        await asyncio.sleep(0)
        return {"ok": view.require("api_key") == "async-secret"}

    assert asyncio.run(broker.with_secret_async(binding, consume)) == {"ok": True}
    with pytest.raises(CredentialConsumerError):
        captured[0].require("api_key")  # type: ignore[union-attr]


def test_envelope_is_bytes_only_and_has_no_plaintext_serialization() -> None:
    schema = _schema()
    binding = _binding()
    envelope = CredentialCrypto(_keyring()).encrypt(binding, schema, {"api_key": "not-json"})
    assert isinstance(envelope, CredentialEnvelope)
    with pytest.raises(TypeError):
        json.dumps(envelope)
    assert "not-json" not in repr(envelope)
