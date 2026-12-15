"""Safe key/value logging with locked sensitive-field redaction."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from typing import TextIO

_LOGGER_NAME = "pdo_local_runtime"
_SENSITIVE = re.compile(r"authorization|credential|enrollment_secret|token|secret", re.IGNORECASE)
_INLINE_SENSITIVE = re.compile(
    r"(?i)\b(authorization|credential|enrollment_secret|token|secret)\s*[:=]\s*"
    r"(?:\"[^\"]*\"|'[^']*'|Bearer\s+\S+|\S+)"
)
_BEARER_VALUE = re.compile(r"(?i)\bBearer[ \t]+[A-Za-z0-9._~+/=-]{8,}")
_QUOTED_ABSOLUTE_PATH = re.compile(
    r"(?P<quote>[\"'])(?:[A-Za-z]:[\\/]|/|\\\\)[^\"'\r\n]*(?P=quote)"
)
_WINDOWS_NETWORK_PATH = re.compile(
    r"(?<![A-Za-z0-9_])\\\\(?:\?\\)?[^\s\"'<>|]+"
)
_WINDOWS_ABSOLUTE_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z]:[\\/])[^\s\"'<>|]+"
)
_POSIX_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_.-])/(?:[^\s\"'<>]+)")
_STANDARD_LOG_RECORD_FIELDS = frozenset(logging.makeLogRecord({}).__dict__)


def _safe_text(value: object) -> str:
    safe = _INLINE_SENSITIVE.sub(
        lambda match: f"{match.group(1)}=[REDACTED]",
        str(value),
    )
    safe = _BEARER_VALUE.sub("[REDACTED]", safe)
    safe = _QUOTED_ABSOLUTE_PATH.sub("[REDACTED]", safe)
    safe = _WINDOWS_NETWORK_PATH.sub("[REDACTED]", safe)
    safe = _WINDOWS_ABSOLUTE_PATH.sub("[REDACTED]", safe)
    return _POSIX_ABSOLUTE_PATH.sub("[REDACTED]", safe)


class SensitiveFieldFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key in tuple(record.__dict__):
            if _SENSITIVE.search(key):
                record.__dict__[key] = "[REDACTED]"
        if isinstance(record.args, Mapping):
            record.args = {
                key: "[REDACTED]" if _SENSITIVE.search(str(key)) else value
                for key, value in record.args.items()
            }
        return True


class SafeKeyValueFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = _safe_text(record.getMessage())
        fields = [
            f"level={record.levelname}",
            f"logger={record.name}",
            f"message={message}",
        ]
        for key in sorted(set(record.__dict__) - _STANDARD_LOG_RECORD_FIELDS):
            if key in {"message", "asctime"}:
                continue
            value = "[REDACTED]" if _SENSITIVE.search(key) else _safe_text(record.__dict__[key])
            fields.append(f"{key}={value}")
        if record.exc_info:
            fields.append(f"exception={_safe_text(self.formatException(record.exc_info))}")
        return " ".join(fields)


def configure_safe_logging(
    *,
    level: int = logging.INFO,
    stream: TextIO | None = None,
) -> logging.Logger:
    logger = logging.getLogger(_LOGGER_NAME)
    logger.handlers.clear()
    logger.setLevel(level)
    logger.propagate = False
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.addFilter(SensitiveFieldFilter())
    handler.setFormatter(SafeKeyValueFormatter())
    logger.addHandler(handler)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    return logging.getLogger(_LOGGER_NAME if not name else f"{_LOGGER_NAME}.{name}")
