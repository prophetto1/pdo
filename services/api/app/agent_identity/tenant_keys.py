"""Tenant-scoped object keys for agent blobs (R2 multi-tenant model A).

Shared bucket + prefix isolation:

  {key_prefix}/{organization_id}/projects/{project_id}/agents/{name}/memory.db
  {key_prefix}/{organization_id}/projects/{project_id}/agents/{name}/instructions.md
  {key_prefix}/{organization_id}/collective/...
  {key_prefix}/{organization_id}/uploads/...

Rules:
- Never omit organization_id or project_id from an agent key.
- App layer must enforce membership before get/put.
- Path isolation alone is not security if credentials are shared — auth checks are mandatory.
"""

from __future__ import annotations

import re

_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


def safe_segment(value: str, *, fallback: str = "x") -> str:
    cleaned = _SAFE.sub("-", str(value or "").strip()).strip("-.")
    return cleaned or fallback


def agent_memory_key_parts(
    *, organization_id: str, project_id: str, name: str
) -> tuple[str, ...]:
    return (
        safe_segment(organization_id, fallback="organization"),
        "projects",
        safe_segment(project_id, fallback="project"),
        "agents",
        safe_segment(name.casefold() if name else "agent", fallback="agent"),
        "memory.db",
    )


def agent_instruction_key_parts(
    *, organization_id: str, project_id: str, name: str
) -> tuple[str, ...]:
    return (
        safe_segment(organization_id, fallback="organization"),
        "projects",
        safe_segment(project_id, fallback="project"),
        "agents",
        safe_segment(name.casefold() if name else "agent", fallback="agent"),
        "instructions.md",
    )


def agent_collective_key_parts(organization_id: str, *rest: str) -> tuple[str, ...]:
    return (safe_segment(organization_id, fallback="organization"), "collective", *rest)
