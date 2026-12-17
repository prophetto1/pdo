"""Project-owned named agents. A build is a definition, never an execution grant."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Annotated, Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictInt, field_validator
from pydantic.json_schema import SkipJsonSchema
from typing_extensions import TypeAliasType

from app.auth.tenancy import ProjectContext


class BuildError(Exception):
    def __init__(self, code: str, revision: UUID | None = None):
        self.code = code
        self.revision = revision
        super().__init__(code)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentNames(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,62}$")
    label: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
    description: str = Field(max_length=2000, pattern=r"^[^\x00]*$")

    @field_validator("label")
    @classmethod
    def validate_label(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Agent name is required")
        return value.strip()


class AgentIdentity(AgentNames):
    harness_id: str = Field(min_length=1, max_length=64)
    provider: str = Field(min_length=1, max_length=80)


class AgentProfile(AgentNames):
    role: Literal["worker", "manager", "principal"]
    instructions: str = Field(max_length=32000, pattern=r"^[^\x00]*$")


class AgentFields(AgentIdentity, AgentProfile):
    pass


class CreateAgentBuild(AgentFields):
    operation_id: UUID
    offer_version: StrictInt = Field(gt=0, le=2147483647)
    selection_version: StrictInt = Field(gt=0, le=2147483647)
    expected_setup_id: UUID | SkipJsonSchema[None] = Field(default_factory=lambda: None)

    @field_validator("expected_setup_id")
    @classmethod
    def validate_setup_id(cls, value: UUID | None) -> UUID:
        if value is None:
            raise ValueError("Omit the setup ID for a legacy setup")
        return value


class ChangeAgentBuild(CreateAgentBuild):
    expected_revision: UUID
    setup_action: Literal["change"] | SkipJsonSchema[None] = Field(default_factory=lambda: None)

    @field_validator("setup_action")
    @classmethod
    def validate_setup_action(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("An explicit setup action must be change or preserve")
        return value


class PreserveAgentBuild(AgentProfile):
    setup_action: Literal["preserve"]
    operation_id: UUID
    expected_revision: UUID


class EditAgentBuild(RootModel[PreserveAgentBuild | ChangeAgentBuild]):
    pass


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


class ExplicitModelPreference(Contract):
    mode: Literal["explicit"]
    model_id: str = Field(min_length=1, max_length=512)


class RuntimeSetupBinding(Contract):
    setup_id: UUID
    offer_version: StrictInt = Field(gt=0, le=2147483647)
    selection_version: StrictInt = Field(gt=0, le=2147483647)
    update_policy: Literal["pinned"]


class MemoryPolicy(Contract):
    scope: Literal["private"]


class _AgentBuild(AgentFields):
    organization_public_id: str
    project_public_id: str
    agent_id: str
    revision_id: UUID
    connection_id: None
    resources: Resources
    memory: MemoryPolicy


class AgentBuildV1(_AgentBuild):
    schema_version: Literal[1]
    model_preference: ModelPreference


class AgentBuildV2(_AgentBuild):
    schema_version: Literal[2]
    runtime_setup: RuntimeSetupBinding
    model_preference: ModelPreference | ExplicitModelPreference


AgentBuild = TypeAliasType("AgentBuild", Annotated[AgentBuildV1 | AgentBuildV2, Field(discriminator="schema_version")])


def encode(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class SaveOperation:
    agent_id: str
    key: str
    fingerprint: str

    @classmethod
    def for_request(cls, ctx: ProjectContext, change: CreateAgentBuild | PreserveAgentBuild,
                    target: str | None) -> SaveOperation:
        key = sha256(encode({"organization": ctx.organization_id, "project": ctx.project_id,
                             "actor": ctx.user_id, "operation": str(change.operation_id)})).hexdigest()
        body = change.model_dump(mode="json")
        # An older client must produce the same fingerprint and v1 candidate as before.
        for field in ("expected_setup_id", "setup_action"):
            if field in body and body[field] is None:
                del body[field]
        fingerprint = sha256(encode({"target": target, "change": body})).hexdigest()
        return cls(target if target is not None else "agent-" + key[:20], key, fingerprint)

    def revision_id(self, schema_version: int) -> UUID:
        prefix = "pdo:agent-build:" if schema_version == 1 else "pdo:agent-build:v2:"
        return uuid5(NAMESPACE_URL, prefix + self.key + ":" + self.fingerprint)
