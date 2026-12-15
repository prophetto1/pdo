"""Closed public contracts for organization Voice Profiles."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


VoiceRoleId = Literal[
    "voice.transcription",
    "voice.response",
    "voice.synthesis",
]


class VoiceAssignmentVersions(BaseModel):
    """Exactly the three captured organization voice-role assignments."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    transcription: int = Field(alias="voice.transcription", gt=0)
    response: int = Field(alias="voice.response", gt=0)
    synthesis: int = Field(alias="voice.synthesis", gt=0)

    def as_role_mapping(self) -> dict[VoiceRoleId, int]:
        return {
            "voice.transcription": self.transcription,
            "voice.response": self.response,
            "voice.synthesis": self.synthesis,
        }


class VoiceProfileBehaviorV1(BaseModel):
    """Finite behavior authority; provider and runtime selection never enter here."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    speech_language: Literal["en"] = "en"
    greeting_mode: Literal["none", "literal"] = "none"
    greeting_text: str | None = Field(default=None, min_length=1, max_length=500)
    interruption_enabled: bool = True
    vad_threshold: float = Field(default=0.7, ge=0.1, le=0.95)
    vad_start_secs: float = Field(default=0.2, ge=0.05, le=2.0)
    vad_stop_secs: float = Field(default=0.8, ge=0.1, le=5.0)
    turn_strategy: Literal["smart_turn_v3", "vad_only"] = "smart_turn_v3"
    turn_stop_secs: float = Field(default=1.2, ge=0.2, le=8.0)
    max_utterance_secs: int = Field(default=60, ge=5, le=180)
    echo_cancellation: bool = True
    noise_suppression: bool = True
    auto_gain_control: bool = True
    playback_gain: float = Field(default=1.0, ge=0.0, le=1.0)
    show_interim_transcript: bool = True
    orb_theme: Literal["bars", "circle", "cloud"] = "bars"

    @model_validator(mode="after")
    def validate_greeting_shape(self) -> Self:
        if self.greeting_mode == "none" and self.greeting_text is not None:
            raise ValueError("greeting_text must be absent when greeting_mode is none")
        if self.greeting_mode == "literal" and self.greeting_text is None:
            raise ValueError("greeting_text is required when greeting_mode is literal")
        return self


class VoiceProfileCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    behavior: VoiceProfileBehaviorV1 = Field(default_factory=VoiceProfileBehaviorV1)
    expected_assignment_versions: VoiceAssignmentVersions


class VoiceProfilePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_revision: int = Field(gt=0)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    behavior: VoiceProfileBehaviorV1 | None = None
    recapture_expected_assignment_versions: VoiceAssignmentVersions | None = None

    @model_validator(mode="after")
    def require_update(self) -> Self:
        if (
            self.name is None
            and self.enabled is None
            and self.behavior is None
            and self.recapture_expected_assignment_versions is None
        ):
            raise ValueError("at least one Voice Profile field must be updated")
        return self


class VoiceDefaultUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    profile_public_id: str = Field(min_length=1, max_length=160)
    expected_profile_revision: int = Field(gt=0)
    expected_default_revision: int = Field(ge=0)


class VoiceProfileVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_profile_revision: int = Field(gt=0)


class VoiceProfileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["pdo.voice-profile.v1"] = "pdo.voice-profile.v1"
    public_id: str
    organization_id: str
    name: str
    enabled: bool
    behavior: VoiceProfileBehaviorV1
    assignment_versions: VoiceAssignmentVersions
    revision: int
    verified: bool
    default: bool
    created_at: datetime
    updated_at: datetime


class VoiceProfilePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[VoiceProfileResponse]
    default_revision: int | None = None


class VoiceDefaultResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["pdo.voice-default.v1"] = "pdo.voice-default.v1"
    organization_id: str
    profile_public_id: str
    profile_revision: int
    revision: int
    updated_at: datetime
