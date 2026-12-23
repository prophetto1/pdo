from __future__ import annotations

import pytest

from app.schemas.provider_connections import LlmTarget, ServiceRoleAssignmentUpdate
from app.service_roles import (
    InMemoryServiceRoleAssignmentStore,
    ServiceRoleAssignmentService,
    ServiceRoleRegistry,
    UnknownServiceRoleError,
)


ORG = "11111111-1111-1111-1111-111111111111"
ACTOR = "22222222-2222-2222-2222-222222222222"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"
TARGET = LlmTarget(
    capability="llm",
    provider_id="openai",
    model_id="gpt-5",
    variant_id="low",
)


def test_registry_has_no_august_voice_roles() -> None:
    registry = ServiceRoleRegistry()
    assert registry.list() == ()
    with pytest.raises(UnknownServiceRoleError):
        registry.get("voice.response")
    with pytest.raises(UnknownServiceRoleError):
        registry.get("voice.transcription")
    with pytest.raises(UnknownServiceRoleError):
        registry.get("voice.synthesis")


def test_retired_voice_roles_cannot_be_assigned() -> None:
    service = ServiceRoleAssignmentService(
        ServiceRoleRegistry(),
        InMemoryServiceRoleAssignmentStore(),
        load_connection=lambda _org, _public_id: None,
        load_policy=lambda _org, _target: None,
        load_readiness=lambda _connection, _target: None,
        lookup_target_facts=lambda _target: None,
    )
    with pytest.raises(UnknownServiceRoleError):
        service.assign(
            organization_id=ORG,
            actor_user_id=ACTOR,
            role_id="voice.response",
            request=ServiceRoleAssignmentUpdate(
                connection_public_id=CONNECTION,
                target=TARGET,
                settings={},
                expected_version=0,
            ),
        )
    assert service.list(organization_id=ORG) == ()
