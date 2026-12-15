from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, TypeAlias
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)


PROVIDER_CATALOG_SCHEMA_VERSION = "pdo.provider-catalog.v1"
REPO_ROOT = Path(__file__).resolve().parents[4]
PROVIDER_CATALOG_SCHEMA_PATH = (
    REPO_ROOT
    / "packages"
    / "provider-catalog"
    / "generated"
    / "contracts"
    / "provider-catalog.v1.schema.json"
)
VOICE_SERVICES_INGRESS_PATH = (
    REPO_ROOT / "services" / "api" / "app" / "catalogs" / "voice-services.v1.json"
)
VOICE_RUNTIME_INGRESS_PATH = (
    REPO_ROOT / "services" / "api" / "app" / "catalogs" / "voice-runtime-manifest.v1.json"
)

_STABLE_ID_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$")
_HASH_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_FORBIDDEN_AUTHORITY_FIELDS = frozenset(
    {
        "base_url",
        "command",
        "credential_value",
        "default_secret",
        "endpoint",
        "env_lookup",
        "executable",
        "import",
        "import_path",
        "package",
        "package_name",
        "secret_value",
        "value",
    }
)


def _validate_model_id(value: str) -> str:
    if len(value) > 256 or not value or value.startswith("/"):
        raise ValueError("invalid model identifier")
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 for character in value
    ):
        raise ValueError("invalid model identifier")
    if "\\" in value or ".." in value.split("/"):
        raise ValueError("model identifier contains a forbidden path segment")
    return value


def _validate_http_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        not value.startswith(("http://", "https://"))
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("expected an absolute HTTP(S) URL")
    return value


def _validate_catalog_date(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", value):
        raise ValueError("expected YYYY-MM or YYYY-MM-DD")
    try:
        datetime.strptime(value if len(value) == 10 else f"{value}-01", "%Y-%m-%d")
    except ValueError as error:
        raise ValueError("invalid calendar date") from error
    return value


StableId: TypeAlias = Annotated[
    str,
    StringConstraints(min_length=1, max_length=128, pattern=_STABLE_ID_PATTERN.pattern),
]
ModelId: TypeAlias = Annotated[
    str,
    StringConstraints(min_length=1, max_length=256),
    AfterValidator(_validate_model_id),
]
Sha256: TypeAlias = Annotated[
    str,
    StringConstraints(min_length=64, max_length=64, pattern=_HASH_PATTERN.pattern),
]
Revision: TypeAlias = Annotated[str, StringConstraints(min_length=1, max_length=256)]
HttpUrl: TypeAlias = Annotated[
    str,
    StringConstraints(min_length=1, max_length=2048),
    AfterValidator(_validate_http_url),
]
CatalogDate: TypeAlias = Annotated[
    str,
    StringConstraints(min_length=7, max_length=10),
    AfterValidator(_validate_catalog_date),
]
Capability: TypeAlias = Literal["llm", "stt", "tts"]
ConnectionKind: TypeAlias = Literal["api_key", "subscription_runtime", "gateway", "local_runtime"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def reject_explicit_nulls(cls, value: Any) -> Any:
        if isinstance(value, dict):
            null_fields = sorted(key for key, nested in value.items() if nested is None)
            if null_fields:
                raise ValueError(
                    f"explicit null is not valid; omit optional fields instead: {', '.join(null_fields)}"
                )
        return value


class Provenance(StrictModel):
    source: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    revision: Revision
    source_path: Annotated[str, StringConstraints(min_length=1, max_length=512)] | None = None
    source_hash: Sha256 | None = None


class AuthMethodDescriptor(StrictModel):
    auth_method_id: StableId
    connection_kinds: list[ConnectionKind] = Field(min_length=1)
    credential_schema_id: StableId | None = None
    credential_schema_version: Annotated[int, Field(gt=0)] | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def paired_credential_schema(self) -> AuthMethodDescriptor:
        if (self.credential_schema_id is None) != (self.credential_schema_version is None):
            raise ValueError("credential schema id and version must be supplied together")
        _assert_unique(self.connection_kinds, "connection kind")
        return self


class CredentialField(StrictModel):
    field_id: StableId
    input_kind: Literal["secret", "text", "select", "boolean", "number"]
    required: bool
    label: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    help: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    allowed_values: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] | None = (
        None
    )

    @model_validator(mode="after")
    def unique_allowed_values(self) -> CredentialField:
        if self.input_kind == "select" and self.allowed_values is None:
            raise ValueError("select credential field requires allowed_values")
        if self.input_kind != "select" and self.allowed_values is not None:
            raise ValueError("allowed_values is valid only for select credential fields")
        if self.allowed_values is not None:
            _assert_unique(self.allowed_values, "credential field allowed value")
        return self


class CredentialSchemaDescriptor(StrictModel):
    schema_id: StableId
    version: Annotated[int, Field(gt=0)]
    fields: list[CredentialField] = Field(min_length=1)
    provenance: Provenance

    @model_validator(mode="after")
    def unique_field_ids(self) -> CredentialSchemaDescriptor:
        _assert_unique([field.field_id for field in self.fields], "credential field id")
        return self


class ProviderDescriptor(StrictModel):
    provider_id: StableId
    display_name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    documentation_url: HttpUrl | None = None
    declared_environment_names: list[
        Annotated[str, StringConstraints(min_length=1, max_length=128)]
    ]
    capabilities: list[Capability] = Field(min_length=1)
    connection_kinds: list[ConnectionKind] = Field(min_length=1)
    auth_methods: list[AuthMethodDescriptor]
    provenance: Provenance

    @model_validator(mode="after")
    def unique_provider_members(self) -> ProviderDescriptor:
        _assert_unique(self.capabilities, "provider capability")
        _assert_unique(self.connection_kinds, "connection kind")
        _assert_unique(self.declared_environment_names, "declared environment name")
        _assert_unique([method.auth_method_id for method in self.auth_methods], "auth method id")
        for method in self.auth_methods:
            if any(kind not in self.connection_kinds for kind in method.connection_kinds):
                raise ValueError(
                    f"auth method {method.auth_method_id} uses a connection kind not declared by provider"
                )
        return self


class TypedSetting(StrictModel):
    setting_id: StableId
    kind: Literal["string", "number", "boolean", "enum"]
    required: bool
    label: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    help: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    allowed_values: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] | None = (
        None
    )
    minimum: float | None = None
    maximum: float | None = None
    default_value: Annotated[str, StringConstraints(max_length=4096)] | float | bool | None = None

    @model_validator(mode="after")
    def valid_setting_bounds(self) -> TypedSetting:
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("setting minimum exceeds maximum")
        if self.kind == "enum" and self.allowed_values is None:
            raise ValueError("enum setting requires allowed_values")
        if self.kind != "enum" and self.allowed_values is not None:
            raise ValueError("allowed_values is valid only for enum settings")
        if self.kind != "number" and (self.minimum is not None or self.maximum is not None):
            raise ValueError("numeric bounds are valid only for number settings")
        if self.allowed_values is not None:
            _assert_unique(self.allowed_values, "setting allowed value")
        if self.default_value is not None:
            if self.kind in {"string", "enum"} and type(self.default_value) is not str:
                raise ValueError("string and enum setting defaults must be strings")
            if self.kind == "boolean" and type(self.default_value) is not bool:
                raise ValueError("boolean setting default must be boolean")
            if self.kind == "number" and (
                isinstance(self.default_value, bool)
                or not isinstance(self.default_value, (int, float))
            ):
                raise ValueError("number setting default must be numeric")
            if (
                self.kind == "enum"
                and isinstance(self.default_value, str)
                and self.allowed_values is not None
                and self.default_value not in self.allowed_values
            ):
                raise ValueError("enum setting default must be an allowed value")
            if self.kind == "number" and isinstance(self.default_value, (int, float)):
                if self.minimum is not None and self.default_value < self.minimum:
                    raise ValueError("number setting default is outside its bounds")
                if self.maximum is not None and self.default_value > self.maximum:
                    raise ValueError("number setting default is outside its bounds")
        return self


class Modalities(StrictModel):
    input: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    output: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )

    @model_validator(mode="after")
    def unique_modalities(self) -> Modalities:
        _assert_unique(self.input, "input modality")
        _assert_unique(self.output, "output modality")
        return self


class LlmLimits(StrictModel):
    context_tokens: Annotated[int, Field(gt=0)]
    input_tokens: Annotated[int, Field(gt=0)] | None = None
    output_tokens: Annotated[int, Field(gt=0)]


class LlmCostRate(StrictModel):
    input_per_million: Annotated[float, Field(ge=0)]
    output_per_million: Annotated[float, Field(ge=0)]
    reasoning_per_million: Annotated[float, Field(ge=0)] | None = None
    cache_read_per_million: Annotated[float, Field(ge=0)] | None = None
    cache_write_per_million: Annotated[float, Field(ge=0)] | None = None
    input_audio_per_million: Annotated[float, Field(ge=0)] | None = None
    output_audio_per_million: Annotated[float, Field(ge=0)] | None = None


class LlmCostTier(LlmCostRate):
    context_tokens: Annotated[int, Field(ge=0)]


class LlmCosts(LlmCostRate):
    currency: Literal["USD"]
    context_over_200k: LlmCostRate | None = None
    tiers: list[LlmCostTier] | None = None


class LlmCapabilities(StrictModel):
    tools: bool
    vision: bool
    reasoning: bool
    structured_output: bool
    attachments: bool
    temperature: bool


class ReasoningEffortVariant(StrictModel):
    variant_id: StableId
    label: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    kind: Literal["reasoning_effort"]
    effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max", "default"]


class ReasoningToggleVariant(StrictModel):
    variant_id: StableId
    label: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    kind: Literal["reasoning_toggle"]
    enabled: bool


class ReasoningBudgetVariant(StrictModel):
    variant_id: StableId
    label: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    kind: Literal["reasoning_budget"]
    minimum_tokens: Annotated[int, Field(ge=-1)] | None = None
    maximum_tokens: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def valid_budget(self) -> ReasoningBudgetVariant:
        if (
            self.minimum_tokens is not None
            and self.minimum_tokens >= 0
            and self.maximum_tokens is not None
            and self.minimum_tokens > self.maximum_tokens
        ):
            raise ValueError("reasoning budget minimum exceeds maximum")
        return self


ModelVariant: TypeAlias = Annotated[
    ReasoningEffortVariant | ReasoningToggleVariant | ReasoningBudgetVariant,
    Field(discriminator="kind"),
]


class LlmModelDescriptor(StrictModel):
    capability: Literal["llm"]
    provider_id: StableId
    model_id: ModelId
    display_name: Annotated[str, StringConstraints(min_length=1, max_length=256)]
    description: Annotated[str, StringConstraints(min_length=1, max_length=8192)]
    family: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    knowledge_cutoff: CatalogDate | None = None
    release_date: CatalogDate
    last_updated: CatalogDate
    open_weights: bool
    license: Annotated[str, StringConstraints(min_length=1, max_length=256)] | None = None
    modalities: Modalities
    limits: LlmLimits
    costs: LlmCosts | None = None
    capabilities: LlmCapabilities
    status: Literal["active", "preview", "deprecated", "disabled"]
    variants: list[ModelVariant]
    provenance: Provenance

    @model_validator(mode="after")
    def unique_variants(self) -> LlmModelDescriptor:
        _assert_unique([variant.variant_id for variant in self.variants], "model variant id")
        if not self.capabilities.reasoning and self.variants:
            raise ValueError("non-reasoning model cannot declare reasoning variants")
        return self


class SttModelDescriptor(StrictModel):
    capability: Literal["stt"]
    provider_id: StableId
    service_id: StableId
    model_id: ModelId
    realtime: bool
    interim_results: bool
    languages: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    audio_inputs: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    typed_settings: list[TypedSetting]
    provenance: Provenance

    @model_validator(mode="after")
    def unique_stt_members(self) -> SttModelDescriptor:
        _assert_unique(self.languages, "STT language")
        _assert_unique(self.audio_inputs, "STT audio input")
        _assert_unique([setting.setting_id for setting in self.typed_settings], "setting id")
        return self


class TtsServiceDescriptor(StrictModel):
    capability: Literal["tts"]
    provider_id: StableId
    service_id: StableId
    tier: Literal["hosted", "local", "community"]
    streaming: bool
    interruption: bool
    audio_outputs: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    model_ids: list[ModelId] = Field(min_length=1)
    voice_ids: list[StableId] = Field(min_length=1)
    typed_settings: list[TypedSetting]
    provenance: Provenance

    @model_validator(mode="after")
    def unique_tts_service_members(self) -> TtsServiceDescriptor:
        _assert_unique(self.audio_outputs, "TTS audio output")
        _assert_unique(self.model_ids, "TTS model id")
        _assert_unique(self.voice_ids, "TTS voice id")
        _assert_unique([setting.setting_id for setting in self.typed_settings], "setting id")
        return self


class TtsVoiceDescriptor(StrictModel):
    capability: Literal["tts"]
    provider_id: StableId
    service_id: StableId
    voice_id: StableId
    model_ids: list[ModelId] = Field(min_length=1)
    languages: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    traits: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    status: Literal["active", "preview", "deprecated", "disabled"]
    provenance: Provenance

    @model_validator(mode="after")
    def unique_tts_voice_members(self) -> TtsVoiceDescriptor:
        _assert_unique(self.model_ids, "voice model id")
        _assert_unique(self.languages, "voice language")
        _assert_unique(self.traits, "voice trait")
        return self


class LlmCatalogTargetRef(StrictModel):
    capability: Literal["llm"]
    provider_id: StableId
    model_id: ModelId
    variant_id: StableId | None = None


class SttCatalogTargetRef(StrictModel):
    capability: Literal["stt"]
    provider_id: StableId
    service_id: StableId
    model_id: ModelId


class TtsCatalogTargetRef(StrictModel):
    capability: Literal["tts"]
    provider_id: StableId
    service_id: StableId
    model_id: ModelId
    voice_id: StableId


CatalogTargetRef: TypeAlias = Annotated[
    LlmCatalogTargetRef | SttCatalogTargetRef | TtsCatalogTargetRef,
    Field(discriminator="capability"),
]


class LlmAdapterDescriptor(StrictModel):
    adapter_id: StableId
    capability: Literal["llm"]
    provider_ids: list[StableId] = Field(min_length=1)
    model_ids: list[ModelId] = Field(min_length=1)
    connection_kinds: list[ConnectionKind] = Field(min_length=1)
    auth_method_ids: list[StableId] = Field(min_length=1)
    streaming: bool
    cancellation: bool
    session_affinity: bool
    dependency_revision: Revision
    runtime_revision: Revision
    runtime_artifact_sha256: Sha256
    endpoint_profile_ids: list[StableId]
    runtime_profile_ids: list[StableId]
    redirect_policy: Literal["forbid", "same_origin"]
    input_modalities: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        min_length=1
    )
    output_modalities: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = (
        Field(min_length=1)
    )
    tools: bool
    reasoning: bool
    structured_output: bool
    variant_kinds: list[Literal["reasoning_effort", "reasoning_toggle", "reasoning_budget"]]
    protocol_version: Revision
    event_version: Revision

    @model_validator(mode="after")
    def unique_llm_adapter_members(self) -> LlmAdapterDescriptor:
        _assert_unique(self.provider_ids, "adapter provider id")
        _assert_unique(self.model_ids, "adapter model id")
        _assert_unique(self.connection_kinds, "adapter connection kind")
        _assert_unique(self.auth_method_ids, "adapter auth method id")
        _assert_unique(self.endpoint_profile_ids, "adapter endpoint profile id")
        _assert_unique(self.runtime_profile_ids, "adapter runtime profile id")
        _assert_unique(self.input_modalities, "adapter input modality")
        _assert_unique(self.output_modalities, "adapter output modality")
        _assert_unique(self.variant_kinds, "adapter variant kind")
        has_endpoint_kind = any(kind in {"api_key", "gateway"} for kind in self.connection_kinds)
        has_runtime_kind = any(
            kind in {"subscription_runtime", "local_runtime"} for kind in self.connection_kinds
        )
        if has_endpoint_kind != bool(self.endpoint_profile_ids):
            raise ValueError("endpoint adapter profile authority is invalid")
        if has_runtime_kind != bool(self.runtime_profile_ids):
            raise ValueError("runtime adapter profile authority is invalid")
        if has_endpoint_kind and has_runtime_kind:
            raise ValueError("LLM adapter cannot mix endpoint and runtime profile authority")
        return self


class SttAdapterDescriptor(StrictModel):
    adapter_id: StableId
    capability: Literal["stt"]
    provider_ids: list[StableId] = Field(min_length=1)
    service_ids: list[StableId] = Field(min_length=1)
    model_ids: list[ModelId] = Field(min_length=1)
    connection_kinds: list[ConnectionKind] = Field(min_length=1)
    auth_method_ids: list[StableId] = Field(min_length=1)
    streaming: bool
    cancellation: bool
    session_affinity: bool
    dependency_revision: Revision
    runtime_revision: Revision
    runtime_artifact_sha256: Sha256

    @model_validator(mode="after")
    def unique_stt_adapter_members(self) -> SttAdapterDescriptor:
        _assert_unique(self.provider_ids, "adapter provider id")
        _assert_unique(self.service_ids, "adapter service id")
        _assert_unique(self.model_ids, "adapter model id")
        _assert_unique(self.connection_kinds, "adapter connection kind")
        _assert_unique(self.auth_method_ids, "adapter auth method id")
        return self


class TtsAdapterDescriptor(StrictModel):
    adapter_id: StableId
    capability: Literal["tts"]
    provider_ids: list[StableId] = Field(min_length=1)
    service_ids: list[StableId] = Field(min_length=1)
    model_ids: list[ModelId] = Field(min_length=1)
    voice_ids: list[StableId] = Field(min_length=1)
    connection_kinds: list[ConnectionKind] = Field(min_length=1)
    auth_method_ids: list[StableId] = Field(min_length=1)
    streaming: bool
    cancellation: bool
    session_affinity: bool
    dependency_revision: Revision
    runtime_revision: Revision
    runtime_artifact_sha256: Sha256

    @model_validator(mode="after")
    def unique_tts_adapter_members(self) -> TtsAdapterDescriptor:
        _assert_unique(self.provider_ids, "adapter provider id")
        _assert_unique(self.service_ids, "adapter service id")
        _assert_unique(self.model_ids, "adapter model id")
        _assert_unique(self.voice_ids, "adapter voice id")
        _assert_unique(self.connection_kinds, "adapter connection kind")
        _assert_unique(self.auth_method_ids, "adapter auth method id")
        return self


RuntimeAdapterDescriptor: TypeAlias = Annotated[
    LlmAdapterDescriptor | SttAdapterDescriptor | TtsAdapterDescriptor,
    Field(discriminator="capability"),
]


class ArtifactHeader(StrictModel):
    schema_version: Literal["pdo.provider-catalog.v1"]
    schema_hash: Sha256
    source_revision: Revision


class LlmCatalogArtifact(ArtifactHeader):
    providers: list[ProviderDescriptor]
    credential_schemas: list[CredentialSchemaDescriptor]
    llm_models: list[LlmModelDescriptor]


class VoiceServicesArtifact(ArtifactHeader):
    providers: list[ProviderDescriptor]
    credential_schemas: list[CredentialSchemaDescriptor]
    stt_models: list[SttModelDescriptor]
    tts_services: list[TtsServiceDescriptor]
    tts_voices: list[TtsVoiceDescriptor]


class LlmRuntimeManifest(ArtifactHeader):
    adapters: list[LlmAdapterDescriptor] = Field(min_length=1)


class VoiceRuntimeManifest(ArtifactHeader):
    adapters: list[
        Annotated[SttAdapterDescriptor | TtsAdapterDescriptor, Field(discriminator="capability")]
    ] = Field(min_length=1)


CatalogArtifact: TypeAlias = (
    LlmCatalogArtifact | VoiceServicesArtifact | LlmRuntimeManifest | VoiceRuntimeManifest
)


def _assert_unique(values: list[Any], label: str) -> None:
    seen: set[Any] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {label}: {value}")
        seen.add(value)


def _assert_no_forbidden_authority_fields(value: Any, location: str = "$") -> None:
    if isinstance(value, list):
        for index, item in enumerate(value):
            _assert_no_forbidden_authority_fields(item, f"{location}[{index}]")
        return
    if not isinstance(value, dict):
        return
    for key, nested in value.items():
        if key in _FORBIDDEN_AUTHORITY_FIELDS:
            raise ValueError(f"forbidden runtime authority field {location}.{key}")
        _assert_no_forbidden_authority_fields(nested, f"{location}.{key}")


def _validate_header(payload: dict[str, Any], expected_schema_hash: str) -> None:
    if payload.get("schema_version") != PROVIDER_CATALOG_SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {PROVIDER_CATALOG_SCHEMA_VERSION}")
    if payload.get("schema_hash") != expected_schema_hash:
        raise ValueError("schema_hash does not match committed contract")


def _validate_provider_references(
    providers: list[ProviderDescriptor],
    credential_schemas: list[CredentialSchemaDescriptor],
) -> None:
    _assert_unique([provider.provider_id for provider in providers], "provider id")
    schema_revisions = {f"{schema.schema_id}@{schema.version}" for schema in credential_schemas}
    if len(schema_revisions) != len(credential_schemas):
        raise ValueError("duplicate credential schema revision")
    referenced_schema_revisions: set[str] = set()
    for provider in providers:
        for method in provider.auth_methods:
            if method.credential_schema_id is None:
                continue
            identity = f"{method.credential_schema_id}@{method.credential_schema_version}"
            if identity not in schema_revisions:
                raise ValueError(f"unknown credential schema: {identity}")
            referenced_schema_revisions.add(identity)
    orphaned_schemas = sorted(schema_revisions - referenced_schema_revisions)
    if orphaned_schemas:
        raise ValueError(
            f"credential schema is not referenced by an auth method: {orphaned_schemas[0]}"
        )


def validate_catalog_artifact(
    raw_payload: dict[str, Any], expected_schema_hash: str
) -> CatalogArtifact:
    _assert_no_forbidden_authority_fields(raw_payload)
    _validate_header(raw_payload, expected_schema_hash)

    if "llm_models" in raw_payload:
        artifact = LlmCatalogArtifact.model_validate(raw_payload)
        _validate_provider_references(artifact.providers, artifact.credential_schemas)
        _assert_unique(
            [f"{model.provider_id}:{model.model_id}" for model in artifact.llm_models],
            "LLM model id",
        )
        provider_ids = {provider.provider_id for provider in artifact.providers}
        if any(model.provider_id not in provider_ids for model in artifact.llm_models):
            raise ValueError("LLM model references unknown provider")
        return artifact

    if "stt_models" in raw_payload:
        artifact = VoiceServicesArtifact.model_validate(raw_payload)
        _validate_provider_references(artifact.providers, artifact.credential_schemas)
        _assert_unique(
            [
                f"{model.provider_id}:{model.service_id}:{model.model_id}"
                for model in artifact.stt_models
            ],
            "STT model id",
        )
        _assert_unique(
            [f"{service.provider_id}:{service.service_id}" for service in artifact.tts_services],
            "TTS service id",
        )
        _assert_unique(
            [
                f"{voice.provider_id}:{voice.service_id}:{voice.voice_id}"
                for voice in artifact.tts_voices
            ],
            "TTS voice id",
        )
        provider_ids = {provider.provider_id for provider in artifact.providers}
        descriptors = [*artifact.stt_models, *artifact.tts_services, *artifact.tts_voices]
        if any(descriptor.provider_id not in provider_ids for descriptor in descriptors):
            raise ValueError("speech descriptor references unknown provider")
        tts_services = {
            (service.provider_id, service.service_id): service for service in artifact.tts_services
        }
        for voice in artifact.tts_voices:
            service = tts_services.get((voice.provider_id, voice.service_id))
            if service is None or voice.voice_id not in service.voice_ids:
                raise ValueError(f"TTS voice is not declared by service: {voice.voice_id}")
            if any(model_id not in service.model_ids for model_id in voice.model_ids):
                raise ValueError("TTS voice model is not declared by service")
        voice_ids = {
            (voice.provider_id, voice.service_id, voice.voice_id) for voice in artifact.tts_voices
        }
        for service in artifact.tts_services:
            for voice_id in service.voice_ids:
                if (service.provider_id, service.service_id, voice_id) not in voice_ids:
                    raise ValueError(f"TTS service declares unknown voice: {voice_id}")
        return artifact

    if "adapters" in raw_payload:
        adapters = raw_payload.get("adapters")
        has_voice = isinstance(adapters, list) and any(
            isinstance(adapter, dict) and adapter.get("capability") != "llm" for adapter in adapters
        )
        if has_voice:
            artifact = VoiceRuntimeManifest.model_validate(raw_payload)
        else:
            artifact = LlmRuntimeManifest.model_validate(raw_payload)
        _assert_unique([adapter.adapter_id for adapter in artifact.adapters], "adapter id")
        return artifact

    raise ValueError("unrecognized provider catalog artifact")


def catalog_schema_hash() -> str:
    normalized = PROVIDER_CATALOG_SCHEMA_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def validate_catalog_artifact_path(
    artifact_path: Path, expected_schema_hash: str | None = None
) -> CatalogArtifact:
    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"catalog artifact must be an object: {artifact_path}")
    return validate_catalog_artifact(payload, expected_schema_hash or catalog_schema_hash())


def validate_present_voice_artifacts() -> tuple[Path, ...]:
    validated: list[Path] = []
    expected_hash = catalog_schema_hash()
    for path in (VOICE_SERVICES_INGRESS_PATH, VOICE_RUNTIME_INGRESS_PATH):
        if not path.exists():
            continue
        validate_catalog_artifact_path(path, expected_hash)
        validated.append(path)
    return tuple(validated)
