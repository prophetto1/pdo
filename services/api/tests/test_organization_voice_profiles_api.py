from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from app.auth.tenancy import OrganizationContext
from app.routes import organization_voice as routes
from app.schemas.organization_voice import (
    VoiceDefaultUpdateRequest,
    VoiceProfileCreateRequest,
    VoiceProfilePatchRequest,
    VoiceProfileVerifyRequest,
)
from app.voice_profiles import (
    InMemoryVoiceProfileStore,
    VoiceProfileService,
    VoiceRoleSnapshot,
    VoiceVerificationMeasurements,
)


ORG = "11111111-1111-1111-1111-111111111111"
OWNER = "22222222-2222-2222-2222-222222222222"


def _service() -> VoiceProfileService:
    snapshots = {
        role_id: VoiceRoleSnapshot(
            organization_id=ORG,
            role_id=role_id,  # type: ignore[arg-type]
            definition_revision=f"definition:{role_id}",
            assignment_revision=revision,
            readiness_revision=f"readiness:{role_id}",
            catalog_composition_revision="catalog:v1",
            adapter_revision=f"adapter:{role_id}",
            runtime_revision=f"runtime:{role_id}",
        )
        for role_id, revision in {
            "voice.transcription": 3,
            "voice.response": 5,
            "voice.synthesis": 7,
        }.items()
    }

    async def verify(_profile, _roles):  # noqa: ANN001
        return VoiceVerificationMeasurements(
            passed=True,
            safe_reason=None,
            first_transcript_latency_ms=100,
            first_audio_latency_ms=200,
            cancellation_latency_ms=50,
            session_affinity_turns=20,
        )

    return VoiceProfileService(
        InMemoryVoiceProfileStore(),
        load_role_snapshot=lambda organization_id, role_id: (
            snapshots[role_id] if organization_id == ORG else None
        ),
        verifier=verify,
    )


class _Identity:
    def get_user(self, user_id: str):
        return {
            "id": user_id,
            "email_normalized": "operator@example.test",
            "status": "active",
        }

    def is_platform_operator_granted(self, _user_id: str) -> bool:
        return True


def _request(service: VoiceProfileService | None = None):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                voice_profile_service=service,
                identity_store=_Identity(),
                pdo_config={},
            )
        )
    )


def _ctx(*, role: str = "owner") -> OrganizationContext:
    return OrganizationContext(
        user_id=OWNER,
        organization_id=ORG,
        organization_public_id="org_public",
        organization_membership_id="membership-1",
        membership_role=role,  # type: ignore[arg-type]
    )


def _create() -> VoiceProfileCreateRequest:
    return VoiceProfileCreateRequest.model_validate(
        {
            "name": "Primary voice",
            "enabled": True,
            "behavior": {"orb_theme": "bars"},
            "expected_assignment_versions": {
                "voice.transcription": 3,
                "voice.response": 5,
                "voice.synthesis": 7,
            },
        }
    )


def _json(response) -> dict:  # noqa: ANN001
    return json.loads(response.body)


def test_profile_routes_are_closed_owner_managed_and_optimistic() -> None:
    service = _service()
    request = _request(service)
    created_response = routes.create_voice_profile(_create(), request, _ctx())
    assert created_response.status_code == 201
    created = _json(created_response)
    assert created["public_id"].startswith("vp_")
    assert created["assignment_versions"] == {
        "voice.transcription": 3,
        "voice.response": 5,
        "voice.synthesis": 7,
    }
    assert created["verified"] is False
    assert "provider" not in created

    page = _json(routes.list_voice_profiles(request, _ctx()))
    assert [item["public_id"] for item in page["items"]] == [created["public_id"]]

    stale = routes.patch_voice_profile(
        created["public_id"],
        VoiceProfilePatchRequest(expected_revision=99, name="Renamed"),
        request,
        _ctx(),
    )
    assert stale.status_code == 409
    assert _json(stale)["current_revision"] == 1

    updated = _json(
        routes.patch_voice_profile(
            created["public_id"],
            VoiceProfilePatchRequest(expected_revision=1, name="Renamed"),
            request,
            _ctx(),
        )
    )
    assert updated["name"] == "Renamed"
    assert updated["revision"] == 2


def test_operator_is_allowed_and_member_is_denied_without_service_mutation() -> None:
    service = _service()
    request = _request(service)
    operator = routes.create_voice_profile(_create(), request, _ctx(role="admin"))
    assert operator.status_code == 201

    request.app.state.identity_store.is_platform_operator_granted = lambda _user_id: False
    denied = routes.create_voice_profile(
        _create().model_copy(update={"name": "Denied"}),
        request,
        _ctx(role="member"),
    )
    assert denied.status_code == 403
    assert len(service.list(organization_id=ORG)) == 1


def test_verification_is_one_sse_operation_then_profile_can_be_defaulted() -> None:
    service = _service()
    request = _request(service)
    created = _json(routes.create_voice_profile(_create(), request, _ctx()))

    async def verify() -> str:
        response = await routes.verify_voice_profile(
            created["public_id"],
            VoiceProfileVerifyRequest(expected_profile_revision=1),
            request,
            _ctx(),
        )
        chunks: list[str] = []
        async for chunk in response.body_iterator:  # type: ignore[attr-defined]
            chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
        return "".join(chunks)

    body = asyncio.run(verify())
    assert body.count("event: started") == 1
    assert body.count("event: measurement") == 1
    assert body.count("event: passed") == 1
    assert "prompt" not in body
    assert '"transcript":' not in body
    assert '"audio":' not in body

    default = routes.set_default_voice_profile(
        VoiceDefaultUpdateRequest(
            profile_public_id=created["public_id"],
            expected_profile_revision=1,
            expected_default_revision=0,
        ),
        request,
        _ctx(),
    )
    assert default.status_code == 200
    assert _json(default)["revision"] == 1
