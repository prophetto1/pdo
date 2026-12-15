"""Dependency-light result integrity for human-owner credential recovery.

This module intentionally uses only the Python standard library. The governed
focused regression can therefore exercise interruption and publication state
without importing the API/authentication runtime or decrypting credentials.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets


class PublishedResultVerificationError(RuntimeError):
    """A published success could not be tied to the current invocation."""


@dataclass
class RecoveryProgress:
    credential_mutated: bool | None = False
    credential_restored: bool = False
    sessions_revoked: bool | None = False
    throttle_cleared: bool | None = False
    credential_verified: bool = False
    result_published: bool = False
    published_result_sha256: str | None = None


def write_safe_result(
    result_path: Path,
    result: dict[str, object],
    *,
    progress: RecoveryProgress | None = None,
) -> bool:
    """Publish one fsynced result without replacing an existing artifact."""

    payload = (json.dumps(result, indent=2) + "\n").encode("utf-8")
    payload_sha256 = hashlib.sha256(payload).hexdigest()
    temporary_path = result_path.with_name(
        f".{result_path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    )
    try:
        with temporary_path.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary_path, result_path)
        except FileExistsError:
            return False
        # The hard link is the publication linearization point. Record its
        # digest before any later interruptible cleanup or output.
        if progress is not None:
            progress.result_published = True
            progress.published_result_sha256 = payload_sha256
        return True
    except FileExistsError:
        return False
    except BaseException:
        # An interrupt can arrive immediately after the hard link. If the
        # final bytes are complete, preserve the truthful published state.
        try:
            published = result_path.read_bytes()
        except BaseException:
            if result_path.exists():
                if progress is not None:
                    progress.result_published = True
                    progress.published_result_sha256 = payload_sha256
                return True
            raise
        if not secrets.compare_digest(published, payload):
            raise
        if progress is not None:
            progress.result_published = True
            progress.published_result_sha256 = payload_sha256
        return True
    finally:
        try:
            temporary_path.unlink(missing_ok=True)
        except BaseException:
            pass


def published_success_result(
    result_path: Path,
    expected_sha256: str | None,
) -> dict[str, object] | None:
    """Read success only when exact bytes match this invocation's digest."""

    if not expected_sha256 or len(expected_sha256) != 64:
        return None
    try:
        published_bytes = result_path.read_bytes()
    except OSError:
        return None
    actual_sha256 = hashlib.sha256(published_bytes).hexdigest()
    if not secrets.compare_digest(actual_sha256, expected_sha256):
        return None
    try:
        published = json.loads(published_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(published, dict) or published.get("ok") is not True:
        return None
    return published


def emit_verified_success(
    result_path: Path,
    result: dict[str, object],
    progress: RecoveryProgress,
    *,
    emit: Callable[[str], object] = print,
) -> int:
    """Emit success while preserving truthful state across output interrupts."""

    try:
        emit(json.dumps(result, indent=2))
        emit("Recovery verified. All sessions for the recovered owner are revoked.")
        emit("Return to the login page and sign in with the replacement password.")
    except KeyboardInterrupt as exc:
        if (
            not progress.result_published
            or published_success_result(
                result_path,
                progress.published_result_sha256,
            )
            is None
        ):
            raise PublishedResultVerificationError(
                "verified_recovery_result_invalid_after_output_interrupt"
            ) from exc
        # The success artifact is already durable and tied to this invocation.
        # An interrupted best-effort terminal echo must not become a false
        # no-mutation report at the outer boundary.
        return 0
    return 0


def interrupted_recovery_state_unknown() -> dict[str, object]:
    """Return a fail-closed outer-interrupt result with no false attestation."""

    return {
        "ok": False,
        "reason": "interrupted_recovery_state_unknown",
        "credential_mutated": None,
        "credential_restored": None,
        "sessions_revoked": None,
        "throttle_cleared": None,
        "secret_exposed": False,
        "password_persisted_outside_hash": False,
    }
