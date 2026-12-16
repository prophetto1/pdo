"""Project-owned named agents. A build is a definition, never an execution grant."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from app.auth.tenancy import ProjectContext


class BuildError(Exception):
    def __init__(self, code: str, revision: UUID | None = None):
        self.code = code
        self.revision = revision
        super().__init__(code)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentIdentity(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,62}$")
    label: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
    harness_id: str = Field(min_length=1, max_length=64)
    provider: str = Field(min_length=1, max_length=80)
    description: str = Field(max_length=2000, pattern=r"^[^\x00]*$")

    @field_validator("label")
    @classmethod
    def validate_label(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Agent name is required")
        return value.strip()


class AgentFields(AgentIdentity):
    role: Literal["worker", "manager", "principal"]
    instructions: str = Field(max_length=32000, pattern=r"^[^\x00]*$")


class CreateAgentBuild(AgentFields):
    operation_id: UUID
    offer_version: StrictInt = Field(gt=0, le=2147483647)
    selection_version: StrictInt = Field(gt=0, le=2147483647)


class EditAgentBuild(CreateAgentBuild):
    expected_revision: UUID


class AgentBuildReceipt(Contract):
    """The accepted operation, even when the current revision has since advanced."""
    agent_id: str
    revision_id: UUID


class AgentBuildSummary(AgentIdentity, AgentBuildReceipt):
    pass


class AgentBuildList(Contract):
    items: list[AgentBuildSummary]
    can_manage: bool


class Resources(Contract):
    # No reference may enter a build until the resource has its own authorization check.
    skills: tuple[()]
    plugins: tuple[()]
    connectors: tuple[()]
    hooks: tuple[()]
    knowledge: tuple[()]


class ModelPreference(Contract):
    mode: Literal["harness_default"]


class MemoryPolicy(Contract):
    scope: Literal["private"]


class AgentBuild(AgentFields):
    schema_version: Literal[1]
    organization_public_id: str
    project_public_id: str
    agent_id: str
    revision_id: UUID
    connection_id: None
    resources: Resources
    model_preference: ModelPreference
    memory: MemoryPolicy


def encode(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def build_candidate(ctx: ProjectContext, change: CreateAgentBuild, target: str | None) -> tuple[AgentBuild, str, str]:
    # Stable across retries after storage succeeds but the database connection is lost.
    key = sha256(encode({"organization": ctx.organization_id, "project": ctx.project_id,
                         "actor": ctx.user_id, "operation": str(change.operation_id)})).hexdigest()
    fingerprint = sha256(encode({"target": target, "change": change.model_dump(mode="json")})).hexdigest()
    doc = AgentBuild(
        **change.model_dump(include=set(AgentFields.model_fields)),
        schema_version=1, organization_public_id=ctx.organization_public_id,
        project_public_id=ctx.project_public_id,
        agent_id=target if target is not None else "agent-" + key[:20],
        revision_id=uuid5(NAMESPACE_URL, "pdo:agent-build:" + key + ":" + fingerprint),
        connection_id=None, resources=Resources(skills=(), plugins=(), connectors=(), hooks=(), knowledge=()),
        model_preference=ModelPreference(mode="harness_default"), memory=MemoryPolicy(scope="private"),
    )
    return doc, key, fingerprint
