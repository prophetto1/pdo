"""Immutable provider catalog composition and bounded query service.

Models.dev contributes descriptive metadata only. Runtime manifests contribute
the finite packaged adapter authority. Organization policy, connections, and
verification remain separate mutable joins owned by their respective services.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import time
from typing import Any, Iterable, Mapping

from pydantic import BaseModel

from app.provider_connections import AuthMethodFacts, ProviderConnectionCatalogFacts
from app.provider_target_policies import CatalogTargetSnapshot
from app.schemas.provider_catalog import (
    CredentialSchemaDescriptor,
    LlmAdapterDescriptor,
    LlmCatalogArtifact,
    LlmModelDescriptor,
    LlmRuntimeManifest,
    ProviderDescriptor,
    RuntimeAdapterDescriptor,
    SttAdapterDescriptor,
    TtsAdapterDescriptor,
    VoiceRuntimeManifest,
    VoiceServicesArtifact,
    catalog_schema_hash,
    validate_catalog_artifact_path,
)
from app.schemas.provider_connections import (
    CatalogTarget,
    LlmTarget,
    SttTarget,
    TtsTarget,
    canonical_target_json,
    target_fingerprint as catalog_target_fingerprint,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
LLM_CATALOG_PATH = REPO_ROOT / "packages/provider-catalog/generated/llm-catalog.v1.json"
LLM_RUNTIME_PATH = REPO_ROOT / "packages/provider-runtime/dist/llm-adapter-manifest.v1.json"
VOICE_SERVICES_PATH = REPO_ROOT / "services/api/app/catalogs/voice-services.v1.json"
VOICE_RUNTIME_PATH = REPO_ROOT / "services/api/app/catalogs/voice-runtime-manifest.v1.json"

_COMPONENT_PATHS = {
    "llm_catalog": "packages/provider-catalog/generated/llm-catalog.v1.json",
    "llm_runtime": "packages/provider-runtime/dist/llm-adapter-manifest.v1.json",
    "voice_services": "services/api/app/catalogs/voice-services.v1.json",
    "voice_runtime": "services/api/app/catalogs/voice-runtime-manifest.v1.json",
}
_DOMAIN_CONNECTION_KIND = {
    "api_key": "api",
    "subscription_runtime": "subscription_runtime",
    "gateway": "gateway",
    "local_runtime": "local_runtime",
}
_CATALOG_CONNECTION_KIND = {
    domain_kind: catalog_kind for catalog_kind, domain_kind in _DOMAIN_CONNECTION_KIND.items()
}


class ProviderCatalogError(RuntimeError):
    pass


class CatalogTargetNotFoundError(LookupError):
    pass


class CatalogAdapterSelectionError(LookupError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class CatalogCursorError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class CatalogQuery:
    capability: str | None = None
    provider_id: str | None = None
    query: str | None = None
    cursor: str | None = None
    limit: int = 50

    def __post_init__(self) -> None:
        if self.capability not in {None, "llm", "stt", "tts"}:
            raise ValueError("catalog capability is invalid")
        if not 1 <= self.limit <= 100:
            raise ValueError("catalog limit must be between 1 and 100")
        if self.query is not None and len(self.query) > 200:
            raise ValueError("catalog query is too long")


@dataclass(frozen=True, slots=True)
class CatalogPage:
    items: tuple[Any, ...]
    next_cursor: str | None
    composition_revision: str
    component_revisions: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class CatalogTargetDescriptor:
    target: CatalogTarget
    descriptor: Mapping[str, object]
    descriptor_revision: str
    adapters: tuple[RuntimeAdapterDescriptor, ...]
    packaged: bool

    @property
    def adapter(self) -> RuntimeAdapterDescriptor | None:
        """Compatibility projection for target types with one candidate only.

        Multi-candidate LLM targets deliberately return ``None`` here so no
        legacy caller can accidentally select the first adapter.
        """

        return self.adapters[0] if len(self.adapters) == 1 else None

    @property
    def component_revision(self) -> str:
        return self.descriptor_revision

    @property
    def target_fingerprint(self) -> str:
        return catalog_target_fingerprint(self.target)


def select_catalog_adapter(
    descriptor: CatalogTargetDescriptor,
    *,
    connection_kind: str,
    auth_method_id: str,
    endpoint_profile_id: str | None,
    runtime_profile_id: str | None,
) -> RuntimeAdapterDescriptor:
    """Select one static candidate from concrete server-owned connection facts."""

    catalog_kind = _CATALOG_CONNECTION_KIND.get(connection_kind)
    matches: list[RuntimeAdapterDescriptor] = []
    for adapter in descriptor.adapters:
        if (
            catalog_kind not in adapter.connection_kinds
            or auth_method_id not in adapter.auth_method_ids
        ):
            continue
        if isinstance(adapter, LlmAdapterDescriptor):
            if catalog_kind in {"api_key", "gateway"}:
                if endpoint_profile_id not in adapter.endpoint_profile_ids:
                    continue
            elif catalog_kind in {"subscription_runtime", "local_runtime"}:
                if runtime_profile_id not in adapter.runtime_profile_ids:
                    continue
            else:
                continue
        matches.append(adapter)
    if not matches:
        raise CatalogAdapterSelectionError("provider.connection_adapter_mismatch")
    if len(matches) > 1:
        raise CatalogAdapterSelectionError("provider.adapter_selection_ambiguous")
    return matches[0]


def _canonical_value(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _canonical_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_canonical_value(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _canonical_json(value: object) -> str:
    return json.dumps(
        _canonical_value(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _model_payload(value: BaseModel | None) -> object | None:
    if value is None:
        return None
    return value.model_dump(mode="json", exclude_none=True)


def _content_hash(value: BaseModel | None) -> str | None:
    payload = _model_payload(value)
    if payload is None:
        return None
    return sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _component_item(path: str, artifact: BaseModel | None) -> dict[str, str | None]:
    return {
        "path": path,
        "schema_version": getattr(artifact, "schema_version", None),
        "source_revision": getattr(artifact, "source_revision", None),
        "content_hash": _content_hash(artifact),
    }


def _identity_sort(value: str) -> bytes:
    return value.encode("utf-8")


class ProviderCatalogService:
    """Validated immutable composition used by routes and resolvers."""

    def __init__(
        self,
        *,
        llm_catalog: LlmCatalogArtifact,
        llm_runtime: LlmRuntimeManifest | None = None,
        voice_services: VoiceServicesArtifact | None = None,
        voice_runtime: VoiceRuntimeManifest | None = None,
    ) -> None:
        self.schema_hash = llm_catalog.schema_hash
        for artifact in (llm_runtime, voice_services, voice_runtime):
            if artifact is not None and artifact.schema_hash != self.schema_hash:
                raise ProviderCatalogError("provider catalog schema hashes disagree")
        self.llm_catalog = llm_catalog
        self.llm_runtime = llm_runtime
        self.voice_services = voice_services
        self.voice_runtime = voice_runtime
        self.providers = self._merge_providers()
        self.credential_schemas = self._merge_credential_schemas()
        self.llm_models = tuple(
            sorted(
                llm_catalog.llm_models,
                key=lambda item: _identity_sort(f"{item.provider_id}:{item.model_id}"),
            )
        )
        self.stt_models = tuple(
            sorted(
                voice_services.stt_models if voice_services else (),
                key=lambda item: _identity_sort(
                    f"{item.provider_id}:{item.service_id}:{item.model_id}"
                ),
            )
        )
        self.tts_services = tuple(
            sorted(
                voice_services.tts_services if voice_services else (),
                key=lambda item: _identity_sort(f"{item.provider_id}:{item.service_id}"),
            )
        )
        self.tts_voices = tuple(
            sorted(
                voice_services.tts_voices if voice_services else (),
                key=lambda item: _identity_sort(
                    f"{item.provider_id}:{item.service_id}:{item.voice_id}"
                ),
            )
        )
        self.adapters: tuple[RuntimeAdapterDescriptor, ...] = tuple(
            sorted(
                (
                    *(llm_runtime.adapters if llm_runtime else ()),
                    *(voice_runtime.adapters if voice_runtime else ()),
                ),
                key=lambda item: _identity_sort(item.adapter_id),
            )
        )
        if len({adapter.adapter_id for adapter in self.adapters}) != len(self.adapters):
            raise ProviderCatalogError("duplicate adapter id across runtime manifests")
        self._validate_adapters()
        self.component_revisions: Mapping[str, str | None] = {
            "llm_catalog_revision": llm_catalog.source_revision,
            "llm_runtime_revision": llm_runtime.source_revision if llm_runtime else None,
            "speech_catalog_revision": (voice_services.source_revision if voice_services else None),
            "speech_runtime_revision": voice_runtime.source_revision if voice_runtime else None,
        }
        preimage = [
            _component_item(_COMPONENT_PATHS["llm_catalog"], llm_catalog),
            _component_item(_COMPONENT_PATHS["llm_runtime"], llm_runtime),
            _component_item(_COMPONENT_PATHS["voice_services"], voice_services),
            _component_item(_COMPONENT_PATHS["voice_runtime"], voice_runtime),
        ]
        self._composition_revision = sha256(_canonical_json(preimage).encode("utf-8")).hexdigest()
        self.component_hashes: Mapping[str, str | None] = {
            "llm_catalog": _content_hash(llm_catalog),
            "llm_runtime": _content_hash(llm_runtime),
            "voice_services": _content_hash(voice_services),
            "voice_runtime": _content_hash(voice_runtime),
        }
        self._provider_by_id = {item.provider_id: item for item in self.providers}
        self._credential_schema_by_id = {
            (item.schema_id, item.version): item for item in self.credential_schemas
        }
        self._llm_by_id = {(item.provider_id, item.model_id): item for item in self.llm_models}
        self._stt_by_id = {
            (item.provider_id, item.service_id, item.model_id): item for item in self.stt_models
        }
        self._tts_service_by_id = {
            (item.provider_id, item.service_id): item for item in self.tts_services
        }
        self._tts_voice_by_id = {
            (item.provider_id, item.service_id, item.voice_id): item for item in self.tts_voices
        }

    @classmethod
    def from_repository(cls) -> ProviderCatalogService:
        from app.provider_observability import (
            emit_provider_record,
            provider_span,
            record_provider_histogram,
            set_provider_span_result,
        )

        started = time.perf_counter()
        metric_attrs = {"provider.capability": "llm"}
        with provider_span("provider.catalog.compose", metric_attrs) as span:
            try:
                expected_hash = catalog_schema_hash()
                llm_catalog = validate_catalog_artifact_path(LLM_CATALOG_PATH, expected_hash)
                if not isinstance(llm_catalog, LlmCatalogArtifact):
                    raise ProviderCatalogError("LLM catalog path did not contain an LLM catalog")
                llm_runtime = cls._optional_artifact(
                    LLM_RUNTIME_PATH,
                    expected_hash,
                    LlmRuntimeManifest,
                )
                voice_services = cls._optional_artifact(
                    VOICE_SERVICES_PATH,
                    expected_hash,
                    VoiceServicesArtifact,
                )
                voice_runtime = cls._optional_artifact(
                    VOICE_RUNTIME_PATH,
                    expected_hash,
                    VoiceRuntimeManifest,
                )
                service = cls(
                    llm_catalog=llm_catalog,
                    llm_runtime=llm_runtime,
                    voice_services=voice_services,
                    voice_runtime=voice_runtime,
                )
            except BaseException:
                failure_attrs = {**metric_attrs, "provider.result": "failed"}
                set_provider_span_result(
                    span,
                    result="failed",
                    reason_code="provider.catalog_compose_failed",
                )
                record_provider_histogram(
                    "pdo.provider.catalog.compose_ms",
                    (time.perf_counter() - started) * 1000,
                    failure_attrs,
                )
                raise
            success_attrs = {**metric_attrs, "provider.result": "ok"}
            set_provider_span_result(span, result="ok")
            record_provider_histogram(
                "pdo.provider.catalog.compose_ms",
                (time.perf_counter() - started) * 1000,
                success_attrs,
            )
            emit_provider_record(
                "provider.catalog.loaded",
                {
                    **success_attrs,
                    "provider.catalog_revision_present": True,
                    "provider.count": len(service.adapters),
                },
            )
            return service

    @staticmethod
    def _optional_artifact(path: Path, expected_hash: str, expected_type: type[Any]):
        if not path.exists():
            return None
        artifact = validate_catalog_artifact_path(path, expected_hash)
        if not isinstance(artifact, expected_type):
            raise ProviderCatalogError(f"unexpected provider artifact type: {path}")
        return artifact

    def composition_revision(self) -> str:
        return self._composition_revision

    def list_providers(self, query: CatalogQuery) -> CatalogPage:
        normalized = (query.query or "").strip().casefold()
        values = [
            provider
            for provider in self.providers
            if (query.capability is None or query.capability in provider.capabilities)
            and (
                not normalized
                or normalized in provider.provider_id.casefold()
                or normalized in provider.display_name.casefold()
            )
        ]
        return self._page("providers", values, query)

    def list_llm_models(self, query: CatalogQuery) -> CatalogPage:
        normalized = (query.query or "").strip().casefold()
        values = [
            model
            for model in self.llm_models
            if (query.provider_id is None or model.provider_id == query.provider_id)
            and (
                not normalized
                or normalized in model.model_id.casefold()
                or normalized in model.display_name.casefold()
                or normalized in model.family.casefold()
            )
        ]
        return self._page("llm-models", values, query)

    def get_llm_model(self, provider_id: str, model_id: str) -> LlmModelDescriptor:
        try:
            return self._llm_by_id[(provider_id, model_id)]
        except KeyError as error:
            raise CatalogTargetNotFoundError("catalog model is unavailable") from error

    def list_targets(self, query: CatalogQuery) -> CatalogPage:
        targets: list[CatalogTargetDescriptor] = []
        if query.capability in {None, "llm"}:
            for model in self.llm_models:
                if model.variants:
                    for variant in model.variants:
                        targets.append(
                            self.get_target(
                                LlmTarget(
                                    capability="llm",
                                    provider_id=model.provider_id,
                                    model_id=model.model_id,
                                    variant_id=variant.variant_id,
                                )
                            )
                        )
                else:
                    targets.append(
                        self.get_target(
                            LlmTarget(
                                capability="llm",
                                provider_id=model.provider_id,
                                model_id=model.model_id,
                            )
                        )
                    )
        if query.capability in {None, "stt"}:
            targets.extend(
                self.get_target(
                    SttTarget(
                        capability="stt",
                        provider_id=model.provider_id,
                        service_id=model.service_id,
                        model_id=model.model_id,
                    )
                )
                for model in self.stt_models
            )
        if query.capability in {None, "tts"}:
            for voice in self.tts_voices:
                for model_id in voice.model_ids:
                    targets.append(
                        self.get_target(
                            TtsTarget(
                                capability="tts",
                                provider_id=voice.provider_id,
                                service_id=voice.service_id,
                                model_id=model_id,
                                voice_id=voice.voice_id,
                                settings_revision=self._speech_component_revision(),
                            )
                        )
                    )
        normalized = (query.query or "").strip().casefold()
        values = [
            item
            for item in targets
            if (query.provider_id is None or item.target.provider_id == query.provider_id)
            and (
                not normalized
                or normalized in canonical_target_json(item.target).casefold()
                or normalized in str(item.descriptor.get("display_name", "")).casefold()
            )
        ]
        values.sort(key=lambda item: _identity_sort(canonical_target_json(item.target)))
        return self._page("targets", values, query)

    def get_target(self, target: CatalogTarget) -> CatalogTargetDescriptor:
        if isinstance(target, LlmTarget):
            model = self.get_llm_model(target.provider_id, target.model_id)
            variants = {variant.variant_id for variant in model.variants}
            if target.variant_id is not None and target.variant_id not in variants:
                raise CatalogTargetNotFoundError("catalog target is unavailable")
            if target.variant_id is None and model.variants:
                raise CatalogTargetNotFoundError("catalog target requires an exact variant")
            adapters = self._candidate_adapters(target)
            return CatalogTargetDescriptor(
                target=target,
                descriptor=model.model_dump(mode="json", exclude_none=True),
                descriptor_revision=model.provenance.revision,
                adapters=adapters,
                packaged=bool(adapters),
            )
        if isinstance(target, SttTarget):
            try:
                model = self._stt_by_id[(target.provider_id, target.service_id, target.model_id)]
            except KeyError as error:
                raise CatalogTargetNotFoundError("catalog target is unavailable") from error
            adapters = self._candidate_adapters(target)
            return CatalogTargetDescriptor(
                target=target,
                descriptor=model.model_dump(mode="json", exclude_none=True),
                descriptor_revision=model.provenance.revision,
                adapters=adapters,
                packaged=bool(adapters),
            )
        try:
            service = self._tts_service_by_id[(target.provider_id, target.service_id)]
            voice = self._tts_voice_by_id[(target.provider_id, target.service_id, target.voice_id)]
        except KeyError as error:
            raise CatalogTargetNotFoundError("catalog target is unavailable") from error
        if target.model_id not in service.model_ids or target.model_id not in voice.model_ids:
            raise CatalogTargetNotFoundError("catalog target is unavailable")
        if target.settings_revision != self._speech_component_revision():
            raise CatalogTargetNotFoundError("catalog target settings revision is stale")
        adapters = self._candidate_adapters(target)
        return CatalogTargetDescriptor(
            target=target,
            descriptor={
                "service": service.model_dump(mode="json", exclude_none=True),
                "voice": voice.model_dump(mode="json", exclude_none=True),
            },
            descriptor_revision=self._speech_component_revision(),
            adapters=adapters,
            packaged=bool(adapters),
        )

    def target_snapshot(self, target: CatalogTarget) -> CatalogTargetSnapshot | None:
        try:
            descriptor = self.get_target(target)
        except CatalogTargetNotFoundError:
            return None
        return CatalogTargetSnapshot(
            target=descriptor.target,
            composition_revision=self._composition_revision,
            component_revision=descriptor.component_revision,
        )

    def provider(self, provider_id: str) -> ProviderDescriptor | None:
        return self._provider_by_id.get(provider_id)

    def connection_facts(self, provider_id: str) -> ProviderConnectionCatalogFacts | None:
        provider = self.provider(provider_id)
        if provider is None:
            return None
        auth_methods: dict[str, AuthMethodFacts] = {}
        for method in provider.auth_methods:
            schema: CredentialSchemaDescriptor | None = None
            if method.credential_schema_id is not None:
                schema = self._credential_schema_by_id.get(
                    (method.credential_schema_id, method.credential_schema_version)
                )
                if schema is None:
                    raise ProviderCatalogError("provider auth method references unknown schema")
            auth_methods[method.auth_method_id] = AuthMethodFacts(
                auth_method_id=method.auth_method_id,
                connection_kinds=frozenset(
                    _DOMAIN_CONNECTION_KIND[kind] for kind in method.connection_kinds
                ),
                credential_schema=schema,
            )
        endpoint_profiles = frozenset(
            profile_id
            for adapter in self.adapters
            if isinstance(adapter, LlmAdapterDescriptor) and provider_id in adapter.provider_ids
            for profile_id in adapter.endpoint_profile_ids
        )
        runtime_profiles = frozenset(
            profile_id
            for adapter in self.adapters
            if isinstance(adapter, LlmAdapterDescriptor) and provider_id in adapter.provider_ids
            for profile_id in adapter.runtime_profile_ids
        )
        return ProviderConnectionCatalogFacts(
            provider_id=provider.provider_id,
            capabilities=frozenset(provider.capabilities),
            connection_kinds=frozenset(
                _DOMAIN_CONNECTION_KIND[kind] for kind in provider.connection_kinds
            ),
            auth_methods=auth_methods,
            endpoint_profile_ids=endpoint_profiles,
            runtime_profile_ids=runtime_profiles,
        )

    def _candidate_adapters(
        self,
        target: CatalogTarget,
    ) -> tuple[RuntimeAdapterDescriptor, ...]:
        return tuple(adapter for adapter in self.adapters if self._adapter_matches(adapter, target))

    @staticmethod
    def _adapter_matches(adapter: RuntimeAdapterDescriptor, target: CatalogTarget) -> bool:
        if (
            adapter.capability != target.capability
            or target.provider_id not in adapter.provider_ids
        ):
            return False
        if isinstance(adapter, LlmAdapterDescriptor) and isinstance(target, LlmTarget):
            return target.model_id in adapter.model_ids
        if isinstance(adapter, SttAdapterDescriptor) and isinstance(target, SttTarget):
            return target.service_id in adapter.service_ids and target.model_id in adapter.model_ids
        if isinstance(adapter, TtsAdapterDescriptor) and isinstance(target, TtsTarget):
            return (
                target.service_id in adapter.service_ids
                and target.model_id in adapter.model_ids
                and target.voice_id in adapter.voice_ids
            )
        return False

    def _validate_adapters(self) -> None:
        provider_by_id = {provider.provider_id: provider for provider in self.providers}
        for adapter in self.adapters:
            for provider_id in adapter.provider_ids:
                provider = provider_by_id.get(provider_id)
                if provider is None:
                    raise ProviderCatalogError("adapter references an unknown provider")
                if not set(adapter.connection_kinds).intersection(provider.connection_kinds):
                    raise ProviderCatalogError("adapter and provider connection kinds disagree")
                declared = {
                    method.auth_method_id
                    for method in provider.auth_methods
                    if set(method.connection_kinds).intersection(adapter.connection_kinds)
                }
                if not declared.intersection(adapter.auth_method_ids):
                    raise ProviderCatalogError("adapter has no compatible provider auth method")
            if isinstance(adapter, LlmAdapterDescriptor):
                known = {(item.provider_id, item.model_id) for item in self.llm_models}
                expected = {
                    (provider_id, model_id)
                    for provider_id in adapter.provider_ids
                    for model_id in adapter.model_ids
                }
            elif isinstance(adapter, SttAdapterDescriptor):
                known = {
                    (item.provider_id, item.service_id, item.model_id) for item in self.stt_models
                }
                expected = {
                    (provider_id, service_id, model_id)
                    for provider_id in adapter.provider_ids
                    for service_id in adapter.service_ids
                    for model_id in adapter.model_ids
                }
            else:
                known = {
                    (item.provider_id, item.service_id, model_id)
                    for item in self.tts_services
                    for model_id in item.model_ids
                }
                expected = {
                    (provider_id, service_id, model_id)
                    for provider_id in adapter.provider_ids
                    for service_id in adapter.service_ids
                    for model_id in adapter.model_ids
                }
                voices = {
                    (item.provider_id, item.service_id, item.voice_id) for item in self.tts_voices
                }
                expected_voices = {
                    (provider_id, service_id, voice_id)
                    for provider_id in adapter.provider_ids
                    for service_id in adapter.service_ids
                    for voice_id in adapter.voice_ids
                }
                if not expected_voices.issubset(voices):
                    raise ProviderCatalogError("adapter references an unknown TTS voice")
            if not expected.issubset(known):
                raise ProviderCatalogError("adapter references an unknown catalog target")

    def _merge_providers(self) -> tuple[ProviderDescriptor, ...]:
        merged: dict[str, ProviderDescriptor] = {}
        source: Iterable[ProviderDescriptor] = (
            *self.llm_catalog.providers,
            *(self.voice_services.providers if self.voice_services else ()),
        )
        for provider in source:
            current = merged.get(provider.provider_id)
            if current is None:
                merged[provider.provider_id] = provider
                continue
            current_identity = current.model_dump(
                mode="json",
                exclude={"capabilities", "provenance"},
            )
            provider_identity = provider.model_dump(
                mode="json",
                exclude={"capabilities", "provenance"},
            )
            if _canonical_json(current_identity) != _canonical_json(provider_identity):
                raise ProviderCatalogError(f"provider identity conflict: {provider.provider_id}")
            merged[provider.provider_id] = current.model_copy(
                update={
                    "capabilities": sorted(set(current.capabilities).union(provider.capabilities))
                }
            )
        return tuple(merged[key] for key in sorted(merged, key=_identity_sort))

    def _merge_credential_schemas(self) -> tuple[CredentialSchemaDescriptor, ...]:
        merged: dict[tuple[str, int], CredentialSchemaDescriptor] = {}
        source: Iterable[CredentialSchemaDescriptor] = (
            *self.llm_catalog.credential_schemas,
            *(self.voice_services.credential_schemas if self.voice_services else ()),
        )
        for schema in source:
            identity = (schema.schema_id, schema.version)
            current = merged.get(identity)
            if current is not None and current != schema:
                raise ProviderCatalogError(
                    f"credential schema conflict: {schema.schema_id}@{schema.version}"
                )
            merged[identity] = schema
        return tuple(merged[key] for key in sorted(merged))

    def _speech_component_revision(self) -> str:
        if self.voice_services is None:
            raise CatalogTargetNotFoundError("speech catalog is unavailable")
        return self.voice_services.source_revision

    def _page(self, kind: str, values: list[Any], query: CatalogQuery) -> CatalogPage:
        filter_payload = {
            "kind": kind,
            "capability": query.capability,
            "provider_id": query.provider_id,
            "query": (query.query or "").strip(),
        }
        filter_hash = sha256(_canonical_json(filter_payload).encode("utf-8")).hexdigest()
        offset = self._decode_cursor(query.cursor, kind, filter_hash)
        items = tuple(values[offset : offset + query.limit])
        next_offset = offset + len(items)
        next_cursor = (
            self._encode_cursor(kind, filter_hash, next_offset)
            if next_offset < len(values)
            else None
        )
        return CatalogPage(
            items=items,
            next_cursor=next_cursor,
            composition_revision=self._composition_revision,
            component_revisions=self.component_revisions,
        )

    def _encode_cursor(self, kind: str, filter_hash: str, offset: int) -> str:
        payload = _canonical_json(
            {
                "v": 1,
                "revision": self._composition_revision,
                "kind": kind,
                "filter": filter_hash,
                "offset": offset,
            }
        ).encode("utf-8")
        return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")

    def _decode_cursor(self, cursor: str | None, kind: str, filter_hash: str) -> int:
        if cursor is None:
            return 0
        if len(cursor) > 1024:
            raise CatalogCursorError("catalog cursor is invalid")
        try:
            padding = "=" * (-len(cursor) % 4)
            payload = json.loads(base64.urlsafe_b64decode(cursor + padding))
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            raise CatalogCursorError("catalog cursor is invalid") from error
        if (
            not isinstance(payload, dict)
            or payload.get("v") != 1
            or payload.get("revision") != self._composition_revision
            or payload.get("kind") != kind
            or payload.get("filter") != filter_hash
            or isinstance(payload.get("offset"), bool)
            or not isinstance(payload.get("offset"), int)
            or payload["offset"] < 0
        ):
            raise CatalogCursorError("catalog cursor is stale or incompatible")
        return payload["offset"]
