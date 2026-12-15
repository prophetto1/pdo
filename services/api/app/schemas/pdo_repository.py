"""Versioned contracts for repository-local PDO control-plane documents."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PdoRepositoryManifestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    kind: Literal["pdo.repository"]
    repository_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    organization_public_id: str = Field(min_length=1, max_length=160)
    project_public_id: str = Field(min_length=1, max_length=160)
    created_at: str = Field(min_length=1, max_length=64)
    updated_at: str = Field(min_length=1, max_length=64)


class PdoAgentHarnessV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cli_base: str = Field(min_length=1, max_length=80)
    launch_profile_id: str = Field(min_length=1, max_length=120)
    transport: Literal["console", "pty"]


class PdoAgentPathsV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instructions: Literal["instructions.md"]
    memory: Literal["memory.db"]
    hooks: Literal["hooks"]
    backups: Literal["backups"]


class PdoAgentManifestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    kind: Literal["pdo.agent"]
    agent_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,79}$")
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,62}$")
    label: str = Field(min_length=1, max_length=200)
    description: str = Field(max_length=20_000)
    role: Literal["worker", "manager", "principal"]
    agent_type: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,62}$")
    provider: str = Field(min_length=1, max_length=128)
    connection_id: str = Field(
        default="legacy",
        pattern=r"^[a-z][a-z0-9._-]{0,119}$",
    )
    connection_kind: Literal[
        "subscription",
        "api",
        "legacy",
        "subscription_runtime",
        "gateway",
        "local_runtime",
    ] = "legacy"
    model: str = Field(min_length=1, max_length=256)
    variant_id: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$",
        max_length=128,
    )
    harness_id: str = Field(
        default="legacy",
        pattern=r"^[a-z][a-z0-9._-]{0,119}$",
    )
    voice_profile_public_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$",
    )
    harness: PdoAgentHarnessV1
    permissions: list[str] = Field(max_length=256)
    capabilities: list[str] = Field(max_length=256)
    tools: list[str] = Field(max_length=256)
    skills: list[str] = Field(default_factory=list, max_length=256)
    restrictions: list[str] = Field(default_factory=list, max_length=256)
    lifecycle_state: Literal["draft", "published", "archived"]
    organization_public_id: str = Field(min_length=1, max_length=160)
    project_public_id: str = Field(min_length=1, max_length=160)
    paths: PdoAgentPathsV1
    created_at: str = Field(min_length=1, max_length=64)
    updated_at: str = Field(min_length=1, max_length=64)


class PdoFleetEntryV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,79}$")
    manifest: str = Field(pattern=r"^agents/[a-z][a-z0-9-]{0,79}/agent\.json$")
    memory: str = Field(pattern=r"^agents/[a-z][a-z0-9-]{0,79}/memory\.db$")
    instructions: str = Field(
        pattern=r"^agents/[a-z][a-z0-9-]{0,79}/instructions\.md$"
    )


class PdoFleetManifestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    kind: Literal["pdo.fleet"]
    repository_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    agents: list[PdoFleetEntryV1] = Field(max_length=10_000)


__all__ = [
    "PdoAgentManifestV1",
    "PdoFleetManifestV1",
    "PdoRepositoryManifestV1",
]
