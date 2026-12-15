"""Organization-safe speech capability projection over provider authority."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

from app.provider_catalog import (
    CatalogCursorError,
    CatalogQuery,
    CatalogTargetDescriptor,
    ProviderCatalogService,
)
from app.provider_connections import ProviderConnection
from app.provider_target_policies import CatalogTargetPolicy
from app.provider_verification import ProviderReadiness
from app.schemas.provider_connections import CatalogTarget
from app.schemas.provider_connections import TtsTarget


REPO_ROOT = Path(__file__).resolve().parents[3]
TTS_INVENTORY_PATH = (
    REPO_ROOT / "services/api/third_party/pipecat/tts-services.source.json"
)
_TTS_INVENTORY_SCHEMA = "pdo.pipecat-tts-inventory.v1"
_TTS_DISPOSITIONS = frozenset(
    {
        "factory_mapped",
        "upstream_unreleased",
        "community_review_required",
        "addon_not_provider",
        "deprecated",
        "rejected",
        "not_live_compatible",
    }
)
_TTS_TIERS = frozenset(
    {
        "core",
        "optional",
        "community",
        "pdo_local",
        "addon",
        "upstream_unreleased",
        "deprecated",
        "rejected",
    }
)
_SAFE_ID = re.compile(r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$")


ListConnections = Callable[[str], Sequence[ProviderConnection]]
LoadPolicy = Callable[[str, str], CatalogTargetPolicy | None]
LoadReadiness = Callable[[ProviderConnection, CatalogTarget], ProviderReadiness | None]


@dataclass(frozen=True, slots=True)
class TtsInventoryEntry:
    identity_id: str
    display_name: str
    identity_kind: str
    tier: str
    integration_disposition: str
    reason_code: str
    maintainer: str
    release_present: bool
    later_source_present: bool
    docs_present: bool
    factory_mapped: bool
    packaged: bool
    dependency_profiles: tuple[str, ...]
    factory_adapter_ids: tuple[str, ...]

    def public_descriptor(self) -> dict[str, object]:
        """Return non-executable inventory facts safe for the read-only Voice UI."""

        return {
            "identity_id": self.identity_id,
            "display_name": self.display_name,
            "identity_kind": self.identity_kind,
            "tier": self.tier,
            "integration_disposition": self.integration_disposition,
            "reason_code": self.reason_code,
            "maintainer": self.maintainer,
            "release_present": self.release_present,
            "later_source_present": self.later_source_present,
            "docs_present": self.docs_present,
            "factory_mapped": self.factory_mapped,
            "packaged": self.packaged,
            "dependency_profiles": list(self.dependency_profiles),
            "factory_adapter_ids": list(self.factory_adapter_ids),
        }


@dataclass(frozen=True, slots=True)
class TtsInventory:
    entries: tuple[TtsInventoryEntry, ...]
    revision: str

    @property
    def by_identity(self) -> dict[str, TtsInventoryEntry]:
        return {item.identity_id: item for item in self.entries}


def _require_string(value: object, field: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str):
        raise ValueError(f"TTS inventory {field} must be a string")
    normalized = value.strip()
    if not normalized or len(normalized) > maximum:
        raise ValueError(f"TTS inventory {field} is invalid")
    return normalized


def _require_string_list(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"TTS inventory {field} must be a list")
    output = tuple(_require_string(item, field, maximum=256) for item in value)
    if len(set(output)) != len(output):
        raise ValueError(f"TTS inventory {field} contains duplicates")
    return output


def _parse_inventory_entry(value: object) -> TtsInventoryEntry:
    if not isinstance(value, dict):
        raise ValueError("TTS inventory entry must be an object")
    identity_id = _require_string(value.get("identity_id"), "identity_id", maximum=128)
    reason_code = _require_string(value.get("reason_code"), "reason_code", maximum=160)
    if _SAFE_ID.fullmatch(identity_id) is None or _SAFE_ID.fullmatch(reason_code) is None:
        raise ValueError("TTS inventory identity or reason code is invalid")
    disposition = _require_string(
        value.get("integration_disposition"),
        "integration_disposition",
        maximum=64,
    )
    tier = _require_string(value.get("tier"), "tier", maximum=64)
    if disposition not in _TTS_DISPOSITIONS or tier not in _TTS_TIERS:
        raise ValueError("TTS inventory disposition or tier is invalid")
    boolean_fields = {
        name: value.get(name)
        for name in (
            "release_present",
            "later_source_present",
            "docs_present",
            "factory_mapped",
            "packaged",
        )
    }
    if any(type(item) is not bool for item in boolean_fields.values()):
        raise ValueError("TTS inventory readiness facts must be booleans")
    if boolean_fields["packaged"] and not boolean_fields["factory_mapped"]:
        raise ValueError("a packaged TTS inventory entry must be factory mapped")
    if disposition == "factory_mapped" and not boolean_fields["factory_mapped"]:
        raise ValueError("factory_mapped disposition requires a static mapping")
    return TtsInventoryEntry(
        identity_id=identity_id,
        display_name=_require_string(value.get("display_name"), "display_name", maximum=128),
        identity_kind=_require_string(value.get("identity_kind"), "identity_kind", maximum=64),
        tier=tier,
        integration_disposition=disposition,
        reason_code=reason_code,
        maintainer=_require_string(value.get("maintainer"), "maintainer", maximum=128),
        release_present=boolean_fields["release_present"],
        later_source_present=boolean_fields["later_source_present"],
        docs_present=boolean_fields["docs_present"],
        factory_mapped=boolean_fields["factory_mapped"],
        packaged=boolean_fields["packaged"],
        dependency_profiles=_require_string_list(
            value.get("dependency_profiles"), "dependency_profiles"
        ),
        factory_adapter_ids=_require_string_list(
            value.get("factory_adapter_ids"), "factory_adapter_ids"
        ),
    )


@lru_cache(maxsize=1)
def load_tts_inventory(path: Path = TTS_INVENTORY_PATH) -> TtsInventory:
    payload_bytes = path.read_bytes()
    payload = json.loads(payload_bytes)
    if not isinstance(payload, dict) or payload.get("schema_version") != _TTS_INVENTORY_SCHEMA:
        raise ValueError("TTS inventory schema is invalid")
    external = payload.get("identities")
    local = payload.get("pdo_local_identities")
    if not isinstance(external, list) or not isinstance(local, list):
        raise ValueError("TTS inventory identity lists are invalid")
    if len(external) != 54 or len(local) != 1:
        raise ValueError("TTS inventory parity floor is invalid")
    entries = tuple(
        sorted(
            (_parse_inventory_entry(item) for item in [*external, *local]),
            key=lambda item: item.identity_id.encode("utf-8"),
        )
    )
    if len({item.identity_id for item in entries}) != len(entries):
        raise ValueError("TTS inventory contains duplicate identities")
    revision = "pdo.pipecat-tts-inventory:v1:" + sha256(payload_bytes).hexdigest()
    return TtsInventory(entries=entries, revision=revision)


@dataclass(frozen=True, slots=True)
class VoiceCatalogPage:
    items: tuple[dict[str, object], ...]
    next_cursor: str | None
    composition_revision: str
    component_revisions: dict[str, str | None]


class VoiceCatalogProjection:
    """Join speech descriptors to existing connection, policy, and readiness facts."""

    def __init__(
        self,
        *,
        catalog: ProviderCatalogService,
        list_connections: ListConnections,
        load_policy: LoadPolicy,
        load_readiness: LoadReadiness,
        tts_inventory: TtsInventory | None = None,
    ) -> None:
        self._catalog = catalog
        self._list_connections = list_connections
        self._load_policy = load_policy
        self._load_readiness = load_readiness
        self._tts_inventory = tts_inventory or load_tts_inventory()

    def list(
        self,
        *,
        organization_id: str,
        capability: str,
        query: str | None,
        cursor: str | None,
        limit: int,
        show_unavailable: bool,
    ) -> VoiceCatalogPage:
        if capability not in {"stt", "tts"}:
            raise ValueError("voice catalog capability is invalid")
        if capability == "tts":
            return self._list_tts(
                organization_id=organization_id,
                query=query,
                cursor=cursor,
                limit=limit,
                show_unavailable=show_unavailable,
            )
        page = self._catalog.list_targets(
            CatalogQuery(
                capability=capability,  # type: ignore[arg-type]
                query=query,
                cursor=cursor,
                limit=limit,
            )
        )
        connections = tuple(self._list_connections(organization_id))
        projected = tuple(
            self._project(organization_id, descriptor, connections)
            for descriptor in page.items
        )
        if not show_unavailable:
            projected = tuple(item for item in projected if item["selectable"] is True)
        return VoiceCatalogPage(
            items=projected,
            next_cursor=page.next_cursor,
            composition_revision=page.composition_revision,
            component_revisions=dict(page.component_revisions),
        )

    def _list_tts(
        self,
        *,
        organization_id: str,
        query: str | None,
        cursor: str | None,
        limit: int,
        show_unavailable: bool,
    ) -> VoiceCatalogPage:
        connections = tuple(self._list_connections(organization_id))
        inventory_by_identity = self._tts_inventory.by_identity
        matched_identities: set[str] = set()
        projected: list[dict[str, object]] = []
        for voice in self._catalog.tts_voices:
            for model_id in voice.model_ids:
                descriptor = self._catalog.get_target(
                    TtsTarget(
                        capability="tts",
                        provider_id=voice.provider_id,
                        service_id=voice.service_id,
                        model_id=model_id,
                        voice_id=voice.voice_id,
                        settings_revision=self._catalog.component_revisions[
                            "speech_catalog_revision"
                        ],
                    )
                )
                entry = inventory_by_identity.get(voice.provider_id)
                if entry is None:
                    raise ValueError("packaged TTS target is absent from the pinned inventory")
                matched_identities.add(entry.identity_id)
                item = self._project(organization_id, descriptor, connections)
                item["identity_id"] = entry.identity_id
                item["tier"] = entry.tier
                item["integration_disposition"] = entry.integration_disposition
                item["factory_mapped"] = entry.factory_mapped
                item["descriptor"] = {
                    **dict(item["descriptor"]),
                    "inventory": entry.public_descriptor(),
                }
                projected.append(item)

        for entry in self._tts_inventory.entries:
            if entry.identity_id in matched_identities:
                continue
            fingerprint = sha256(
                f"{self._tts_inventory.revision}\0{entry.identity_id}".encode("utf-8")
            ).hexdigest()
            projected.append(
                {
                    "target": None,
                    "target_fingerprint": f"inventory:{fingerprint}",
                    "descriptor": {"inventory": entry.public_descriptor()},
                    "descriptor_revision": self._tts_inventory.revision,
                    "adapter_id": None,
                    "identity_id": entry.identity_id,
                    "tier": entry.tier,
                    "integration_disposition": entry.integration_disposition,
                    "cataloged": True,
                    "factory_mapped": entry.factory_mapped,
                    "packaged": False,
                    "connected": False,
                    "target_enabled": False,
                    "runtime_verified": False,
                    "voice_verified": False,
                    "selectable": False,
                    "reason_codes": sorted(
                        {"target_not_packaged", entry.reason_code}
                    ),
                }
            )

        normalized = (query or "").strip().casefold()
        if normalized:
            projected = [
                item
                for item in projected
                if normalized in json.dumps(item, ensure_ascii=False, sort_keys=True).casefold()
            ]
        if not show_unavailable:
            projected = [item for item in projected if item["selectable"] is True]
        projected.sort(
            key=lambda item: (
                str(item["identity_id"]).encode("utf-8"),
                str(item["target_fingerprint"]).encode("utf-8"),
            )
        )
        filter_hash = sha256(
            json.dumps(
                {
                    "organization_id": organization_id,
                    "query": (query or "").strip(),
                    "show_unavailable": show_unavailable,
                },
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        offset = self._decode_tts_cursor(cursor, filter_hash)
        values = tuple(projected[offset : offset + limit])
        next_offset = offset + len(values)
        next_cursor = (
            self._encode_tts_cursor(filter_hash, next_offset)
            if next_offset < len(projected)
            else None
        )
        component_revisions = dict(self._catalog.component_revisions)
        component_revisions["tts_inventory_revision"] = self._tts_inventory.revision
        return VoiceCatalogPage(
            items=values,
            next_cursor=next_cursor,
            composition_revision=self._catalog.composition_revision(),
            component_revisions=component_revisions,
        )

    def _encode_tts_cursor(self, filter_hash: str, offset: int) -> str:
        payload = json.dumps(
            {
                "v": 1,
                "kind": "voice-tts-inventory",
                "composition_revision": self._catalog.composition_revision(),
                "inventory_revision": self._tts_inventory.revision,
                "filter": filter_hash,
                "offset": offset,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")

    def _decode_tts_cursor(self, cursor: str | None, filter_hash: str) -> int:
        if cursor is None:
            return 0
        if len(cursor) > 2048:
            raise CatalogCursorError("voice catalog cursor is invalid")
        try:
            padding = "=" * (-len(cursor) % 4)
            payload = json.loads(base64.urlsafe_b64decode(cursor + padding))
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            raise CatalogCursorError("voice catalog cursor is invalid") from error
        if (
            not isinstance(payload, dict)
            or payload.get("v") != 1
            or payload.get("kind") != "voice-tts-inventory"
            or payload.get("composition_revision") != self._catalog.composition_revision()
            or payload.get("inventory_revision") != self._tts_inventory.revision
            or payload.get("filter") != filter_hash
            or isinstance(payload.get("offset"), bool)
            or not isinstance(payload.get("offset"), int)
            or payload["offset"] < 0
        ):
            raise CatalogCursorError("voice catalog cursor is stale or incompatible")
        return payload["offset"]

    def _project(
        self,
        organization_id: str,
        descriptor: CatalogTargetDescriptor,
        connections: tuple[ProviderConnection, ...],
    ) -> dict[str, object]:
        target = descriptor.target
        policy = self._load_policy(organization_id, descriptor.target_fingerprint)
        policy_current = bool(
            policy is not None
            and policy.enabled
            and policy.composition_revision == self._catalog.composition_revision()
            and policy.component_revision == descriptor.component_revision
        )
        compatible = tuple(
            item
            for item in connections
            if item.provider_id == target.provider_id and target.capability in item.capabilities
        )
        connected = tuple(
            item for item in compatible if item.enabled and item.status == "connected"
        )
        readiness = tuple(
            value
            for value in (self._load_readiness(item, target) for item in connected)
            if value is not None
        )
        runtime_verified = any(item.runtime_verified for item in readiness)
        voice_verified = any(item.voice_verified for item in readiness)
        reasons: list[str] = []
        if not descriptor.packaged:
            reasons.append("target_not_packaged")
        if not compatible:
            reasons.append("connection_not_configured")
        elif not connected:
            reasons.append("connection_not_connected")
        if not policy_current:
            reasons.append("target_not_enabled")
        if descriptor.packaged and connected and policy_current and not runtime_verified:
            reasons.append("runtime_verification_required")
        if runtime_verified and not voice_verified:
            reasons.append("voice_verification_required")
        return {
            "target": target.model_dump(mode="json", exclude_none=True),
            "target_fingerprint": descriptor.target_fingerprint,
            "descriptor": dict(descriptor.descriptor),
            "descriptor_revision": descriptor.component_revision,
            "adapter_id": descriptor.adapter.adapter_id if descriptor.adapter else None,
            "cataloged": True,
            "packaged": descriptor.packaged,
            "connected": bool(connected),
            "target_enabled": policy_current,
            "runtime_verified": runtime_verified,
            "voice_verified": voice_verified,
            "selectable": descriptor.packaged and policy_current and voice_verified,
            "reason_codes": sorted(set(reasons)),
        }

