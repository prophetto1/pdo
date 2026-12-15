"""Public Add Agent fields adapted from the pinned OpenAgents registry.

OpenAgents Workspace registry projection, licensed under Apache-2.0. See
apps/web/third-party/openagents/add-agent-setup-notice.md for source and terms.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel


class MarketplaceMetadata(BaseModel, frozen=True):
    label: str
    description: str
    vendor: str = ""
    homepage: str = ""
    tags: tuple[str, ...] = ()
    featured: bool = False
    order: int = 999
    icon: str = "default"
    binary: str | None = None
    dependencies: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    support: tuple[str, ...] = ()


def _public_homepage(value: str) -> str:
    url = urlsplit(value)
    return value if url.scheme == "https" and url.hostname and not url.username and not url.password else ""


def _summary(entry: dict) -> MarketplaceMetadata:
    return MarketplaceMetadata(
        label=entry["label"],
        description=entry["description"],
        vendor=entry["vendor"],
        homepage=_public_homepage(entry["homepage"]),
        tags=entry["tags"],
        featured=entry["featured"],
        order=entry["order"],
        icon=entry["logo"],
        binary=entry["binary"],
        dependencies=entry["dependencies"],
        platforms=entry["platforms"],
        support=entry["support"],
    )


@lru_cache(maxsize=1)
def list_marketplace_entries() -> tuple[tuple[str, MarketplaceMetadata], ...]:
    """Project only descriptive data from the pinned donor. PDO decides readiness."""
    source = Path(__file__).with_name("openagents_add_agent_catalog.json")
    entries = json.loads(source.read_text(encoding="utf-8"))["entries"]
    return tuple(sorted(
        ((entry["name"], _summary(entry)) for entry in entries),
        key=lambda row: (not row[1].featured, row[1].order, row[0]),
    ))
