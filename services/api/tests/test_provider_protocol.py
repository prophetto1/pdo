from __future__ import annotations

import json

import pytest

from app.provider_execution import (
    ProviderFinishEvent,
    ProviderProtocolError,
    ProviderProtocolViolationEvent,
    ProviderToolCallEvent,
)
from app.runtime.provider_protocol import ProviderProtocolDecoder, contains_secret_output


INVOCATION = "pi_1234567890abcdef1234567890abcdef"


def _line(sequence: int, event_type: str, **fields: object) -> str:
    return json.dumps(
        {
            "schema_version": "pdo.provider-event.v1",
            "invocation_public_id": INVOCATION,
            "sequence": sequence,
            "type": event_type,
            **fields,
        },
        separators=(",", ":"),
    )


def test_ready_text_usage_finish_decodes_to_existing_contract() -> None:
    decoder = ProviderProtocolDecoder(INVOCATION)
    events = []
    for raw in (
        _line(0, "ready"),
        _line(1, "text_delta", text="Hello "),
        _line(2, "text_delta", text="PDO"),
        _line(3, "usage", input_tokens=3, output_tokens=2),
        _line(4, "finish", reason="completed"),
    ):
        events.extend(decoder.accept_line(raw))
    decoder.require_terminal()

    assert [event.type for event in events] == [
        "ready",
        "text_delta",
        "text_delta",
        "usage",
        "finish",
    ]
    assert [event.sequence for event in events] == list(range(5))
    assert isinstance(events[-1], ProviderFinishEvent)


def test_low_level_tool_frames_collapse_to_one_validated_tool_call() -> None:
    decoder = ProviderProtocolDecoder(INVOCATION)
    assert decoder.accept_line(_line(0, "ready"))[0].sequence == 0
    assert decoder.accept_line(
        _line(1, "tool_call_start", call_public_id="call-1", tool_name="lookup")
    ) == ()
    assert decoder.accept_line(
        _line(2, "tool_call_delta", call_public_id="call-1", arguments_delta='{"q":')
    ) == ()
    assert decoder.accept_line(
        _line(3, "tool_call_delta", call_public_id="call-1", arguments_delta='"pdo"}')
    ) == ()
    event = decoder.accept_line(
        _line(4, "tool_call_end", call_public_id="call-1")
    )[0]

    assert isinstance(event, ProviderToolCallEvent)
    assert event.sequence == 1
    assert json.loads(event.arguments_json) == {"q": "pdo"}


@pytest.mark.parametrize(
    "raw,code",
    [
        (_line(0, "text_delta", text="before ready"), "provider.protocol.ready_required"),
        (_line(0, "ready", extra=True), "provider.protocol.invalid_event"),
        (
            json.dumps(
                {
                    "schema_version": "pdo.provider-event.v1",
                    "invocation_public_id": "pi_wrong",
                    "sequence": 0,
                    "type": "ready",
                }
            ),
            "provider.protocol.invocation_mismatch",
        ),
    ],
)
def test_malformed_identity_order_and_fields_fail_closed(raw: str, code: str) -> None:
    decoder = ProviderProtocolDecoder(INVOCATION)
    with pytest.raises(ProviderProtocolError) as caught:
        decoder.accept_line(raw)
    assert caught.value.code == code


def test_secret_shaped_output_and_exact_active_secret_are_rejected() -> None:
    secret = "fixture-live-secret"
    decoder = ProviderProtocolDecoder(INVOCATION, exact_secrets=(secret,))
    with pytest.raises(ProviderProtocolError) as caught:
        decoder.accept_line(_line(0, "ready") + secret)
    assert caught.value.code == "provider.protocol.secret_output"
    assert contains_secret_output("Authorization: Bearer never-log-this")
    assert contains_secret_output("api_key=never-log-this")
    assert not contains_secret_output("provider.authentication")


def test_wire_protocol_violation_maps_to_closed_public_error_union() -> None:
    decoder = ProviderProtocolDecoder(INVOCATION)
    event = decoder.accept_line(_line(0, "ready"))[0]
    assert event.type == "ready"
    violation = decoder.accept_line(
        _line(1, "protocol_violation", code="provider.protocol.secret_output")
    )[0]
    assert isinstance(violation, ProviderProtocolViolationEvent)
    assert violation.code == "provider.protocol.invalid_event"
    decoder.require_terminal()
