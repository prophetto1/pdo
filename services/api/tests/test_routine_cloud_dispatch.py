from __future__ import annotations

import pytest

from app.routine_runtime_dispatch import (
    _stage_prompt,
    cloud_dispatch_enabled,
    normalize_required_inputs,
    resolve_run_dispatch_mode,
)


def test_resolve_run_dispatch_mode_missing_is_legacy_and_explicit_invalid_is_held():
    assert resolve_run_dispatch_mode({"snapshot": {}}) == ("legacy_room", "")
    assert resolve_run_dispatch_mode({"runtime_dispatch": {"mode": "legacy_room", "version": 1}}) == ("legacy_room", "")
    assert resolve_run_dispatch_mode({"runtime_dispatch": {"mode": "cloud_inbox", "version": 1}}) == ("cloud_inbox", "")
    # Explicit JSON string version "1" is not the integer version 1.
    assert resolve_run_dispatch_mode({"runtime_dispatch": {"mode": "legacy_room", "version": "1"}}) == (
        "invalid",
        "routine.dispatch_mode_invalid",
    )
    assert resolve_run_dispatch_mode({"runtime_dispatch": {"mode": "legacy_room", "version": 2}}) == (
        "invalid",
        "routine.dispatch_mode_invalid",
    )
    assert resolve_run_dispatch_mode({"runtime_dispatch": {"mode": "cloud_inbox"}}) == (
        "invalid",
        "routine.dispatch_mode_invalid",
    )


def test_normalize_required_inputs_and_actual_prompt_with_authorized_upstream_and_inbox_instruction():
    rules = normalize_required_inputs(
        [{"from_agent_public_id": "beta", "marker": "LATE-1", "timeout_seconds": 60}]
    )
    assert rules == [
        {
            "from_agent_public_id": "beta",
            "marker": "LATE-1",
            "required_after_stage_start": True,
            "action_required": True,
            "timeout_seconds": 60,
        }
    ]
    with pytest.raises(ValueError):
        normalize_required_inputs([{"marker": ""}])
    with pytest.raises(ValueError):
        normalize_required_inputs([{"marker": "x", "required_after_stage_start": False}])
    with pytest.raises(ValueError):
        normalize_required_inputs([{"marker": "x", "timeout_seconds": "60"}])
    prompt = _stage_prompt(
        {"phase_key": "phase-1", "stage_key": "draft", "agent_public_id": "alpha", "instructions": "Write the draft."},
        [{"logical_path": "research.md", "stage_key": "research", "sha256": "abc", "content": "UPSTREAM-RESULT-42"}],
        rules,
    )
    assert "Write the draft." in prompt
    assert "UPSTREAM-RESULT-42" in prompt
    assert "routine_peer_read/pdo_inbox" in prompt
    assert "LATE-1" in prompt
    assert prompt.index("Write the draft.") < prompt.index("UPSTREAM-RESULT-42")


def test_cloud_dispatch_default_off_and_env_gate(monkeypatch):
    monkeypatch.delenv("PDO_ROUTINE_CLOUD_INBOX_DISPATCH", raising=False)
    assert cloud_dispatch_enabled() is False
    monkeypatch.setenv("PDO_ROUTINE_CLOUD_INBOX_DISPATCH", "1")
    assert cloud_dispatch_enabled() is True
