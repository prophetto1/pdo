"""Current encrypted provider credential records for speech factories."""

from __future__ import annotations

from collections.abc import Callable

from app.provider_connections import ProviderConnectionStore
from app.provider_credentials import CredentialBinding, CredentialRecord
from app.provider_catalog import ProviderCatalogService
from app.provider_resolution import ResolvedSpeechBinding


def build_speech_credential_access(
    *,
    organization_id: str,
    connections: ProviderConnectionStore,
    catalog: ProviderCatalogService,
) -> tuple[
    Callable[[str], CredentialRecord],
    Callable[[ResolvedSpeechBinding], CredentialBinding],
]:
    """Return fail-closed loader and binding functions for one organization."""

    def current_binding(public_id: str) -> CredentialBinding:
        connection = connections.get(organization_id, public_id)
        if (
            connection is None
            or connection.organization_id != organization_id
            or connection.connection_kind != "api"
            or connection.status != "connected"
            or not connection.enabled
            or not connection.secret_present
        ):
            raise LookupError("speech provider connection is unavailable")
        facts = catalog.connection_facts(connection.provider_id)
        auth = facts.auth_methods.get(connection.auth_method_id) if facts is not None else None
        schema = auth.credential_schema if auth is not None else None
        if schema is None:
            raise LookupError("speech credential schema is unavailable")
        return CredentialBinding(
            connection_public_id=connection.public_id,
            organization_id=connection.organization_id,
            provider_id=connection.provider_id,
            auth_method_id=connection.auth_method_id,
            credential_schema_id=schema.schema_id,
            credential_schema_version=schema.version,
            connection_version=connection.version,
            capability=sorted(connection.capabilities)[0],
            adapter_id="credential-envelope",
        )

    def load_current(public_id: str) -> CredentialRecord:
        binding = current_binding(public_id)
        facts = catalog.connection_facts(binding.provider_id)
        auth = facts.auth_methods.get(binding.auth_method_id) if facts is not None else None
        schema = auth.credential_schema if auth is not None else None
        stored = connections.load_secret_envelope(organization_id, public_id)
        if schema is None or stored is None:
            raise LookupError("speech credential is unavailable")
        return CredentialRecord(binding=binding, schema=schema, envelope=stored.envelope)

    def binding_for_speech(speech: ResolvedSpeechBinding) -> CredentialBinding:
        binding = current_binding(speech.connection_public_id)
        if (
            binding.organization_id != speech.organization_id
            or binding.provider_id != speech.target.provider_id
            or binding.connection_version != speech.connection_version
        ):
            raise LookupError("speech credential binding is stale")
        return binding

    return load_current, binding_for_speech
