from __future__ import annotations

from app.wrappers.cli import _compose_trigger_prompt, _normalize_queue_entry


def test_normalize_db_envelope_flattens_payload_and_keeps_channel():
    entry = {
        "id": "abc-123",
        "agent_name": "grok-1",
        "channel": "general",
        "payload": {
            "sender": "user",
            "text": "user: @grok-1 hello",
            "prompt": "custom direct instruction",
            "channel": "ignored-inner",
        },
        "status": "delivered",
    }
    flat = _normalize_queue_entry(entry)
    assert flat["channel"] == "general"
    assert flat["prompt"] == "custom direct instruction"
    assert flat["text"] == "user: @grok-1 hello"
    assert flat["queue_id"] == "abc-123"


def test_normalize_live_socket_payload_passthrough():
    entry = {
        "channel": "jobs",
        "text": "user: hi",
        "prompt": "custom",
        "job_id": 9,
    }
    assert _normalize_queue_entry(entry) == entry


def test_normalize_rejects_non_dict():
    assert _normalize_queue_entry(None) == {}  # type: ignore[arg-type]
    assert _normalize_queue_entry("x") == {}  # type: ignore[arg-type]


def test_compose_trigger_prompt_uses_delivered_chat_text():
    prompt = _compose_trigger_prompt(
        [{"channel": "general", "text": "user: @grok hi"}],
    )
    assert prompt is not None
    assert "use mcp" not in prompt
    assert "@grok hi" in prompt
    assert "#general" in prompt


def test_compose_trigger_prompt_custom_wins():
    prompt = _compose_trigger_prompt(
        [{"channel": "general", "text": "user: x", "prompt": "custom wake"}],
    )
    assert prompt == "custom wake"
