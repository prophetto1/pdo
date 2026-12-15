from __future__ import annotations

import io

from pdo_local_runtime.logging_config import configure_safe_logging, get_logger


def test_sensitive_fields_and_safe_exception_paths_are_redacted() -> None:
    stream = io.StringIO()
    sentinel = "RAW-SECRET-SENTINEL-DO-NOT-EMIT"
    configure_safe_logging(stream=stream)
    logger = get_logger("test")

    logger.info(
        "credential operation",
        extra={
            "binding_public_id": "lrb_logging_test",
            "credential": sentinel,
            "authorization_header": sentinel,
            "safe_outcome": "rejected",
        },
    )
    try:
        raise RuntimeError("safe backend failure")
    except RuntimeError:
        logger.exception(
            "credential backend failed",
            extra={"enrollment_secret": sentinel, "token": sentinel},
        )

    output = stream.getvalue()
    assert sentinel not in output
    assert "[REDACTED]" in output
    assert "lrb_logging_test" in output
    assert "safe backend failure" in output


def test_bearer_values_and_absolute_paths_are_redacted_in_every_log_path() -> None:
    stream = io.StringIO()
    bearer = "Bearer WATCHDOG_FAKE_BEARER_SENTINEL_123456789"
    windows_path = r"E:\platform-operations\private\credential.txt"
    windows_slash_path = "E:/platform-operations/private/credential.txt"
    posix_path = "/home/pdo/private/credential.txt"
    configure_safe_logging(stream=stream)
    logger = get_logger("redaction")

    logger.info(
        f"normal message {bearer} at {windows_slash_path} and {posix_path}"
    )
    logger.warning("argument values %s %s", bearer, windows_path)
    logger.error(
        "mapping values %(bearer)s %(path)s",
        {"bearer": bearer, "path": posix_path},
    )
    try:
        raise RuntimeError(f"exception {bearer} at {posix_path}")
    except RuntimeError:
        logger.exception("exception argument %s", windows_path)

    output = stream.getvalue()
    for unsafe in (bearer, windows_path, windows_slash_path, posix_path):
        assert unsafe not in output
    assert output.count("[REDACTED]") >= 8


def test_unc_and_windows_extended_paths_are_redacted_in_every_log_path() -> None:
    stream = io.StringIO()
    unsafe_paths = (
        r"\\server\share\private\credential.txt",
        r"\\?\C:\private\credential.txt",
        r"\\?\UNC\server\share\private\credential.txt",
    )
    configure_safe_logging(stream=stream)
    logger = get_logger("network-path-redaction")

    for unsafe_path in unsafe_paths:
        logger.info(f"normal formatted text at {unsafe_path}")
        logger.warning("positional argument %s", unsafe_path)
        logger.error("mapping argument %(path)s", {"path": unsafe_path})
        try:
            raise RuntimeError(f"exception output from {unsafe_path}")
        except RuntimeError:
            logger.exception("exception context")

    output = stream.getvalue()
    for unsafe_path in unsafe_paths:
        assert unsafe_path not in output
    assert output.count("[REDACTED]") >= len(unsafe_paths) * 4
