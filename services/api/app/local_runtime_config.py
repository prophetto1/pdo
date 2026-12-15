"""Validated separation between the private gateway listener and public target."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_DNS_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_BRACKETED_TARGET = re.compile(r"^\[([^\]]+)]:(\d+)$")
_HOST_PORT_TARGET = re.compile(r"^([^:\s]+):(\d+)$")


def _validate_host(value: str, *, field: str) -> str:
    host = value.strip()
    if not host or any(character in host for character in "/?#@") or "://" in host:
        raise ValueError(f"{field} must be a bare IP address or DNS host")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if len(host) > 253 or any(not _DNS_LABEL.fullmatch(label) for label in host.split(".")):
        raise ValueError(f"{field} must be a bare IP address or DNS host")
    return host.lower()


def _parse_target(value: str) -> tuple[str, int]:
    target = value.strip()
    if not target or any(character in target for character in "/?#@") or "://" in target:
        raise ValueError("public_target must use host:port syntax without a URL")
    bracketed = _BRACKETED_TARGET.fullmatch(target)
    if bracketed:
        try:
            host = str(ipaddress.IPv6Address(bracketed.group(1)))
        except ValueError as error:
            raise ValueError("public_target contains an invalid IPv6 host") from error
        port_text = bracketed.group(2)
    else:
        match = _HOST_PORT_TARGET.fullmatch(target)
        if match is None:
            raise ValueError("public_target must use host:port syntax")
        host = _validate_host(match.group(1), field="public_target host")
        port_text = match.group(2)
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("public_target port must be between 1 and 65535")
    return host, port


def _is_loopback(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class LocalRuntimeSettings(BaseModel):
    """Gateway settings; advertised target never inherits the private bind address."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    public_target: str | None = None
    gateway_host: str = "0.0.0.0"
    gateway_port: int = Field(default=7110, ge=1, le=65535)
    reflection: bool = False
    allow_insecure_loopback: bool = False

    @field_validator("gateway_host")
    @classmethod
    def _gateway_host(cls, value: str) -> str:
        return _validate_host(value, field="gateway_host")

    @field_validator("public_target")
    @classmethod
    def _public_target(cls, value: str | None) -> str | None:
        if value is None:
            return None
        host, port = _parse_target(value)
        formatted_host = f"[{host}]" if ":" in host else host
        return f"{formatted_host}:{port}"

    @field_validator("public_target", mode="before")
    @classmethod
    def _public_target_has_no_whitespace(cls, value: Any) -> Any:
        if value == "":
            return None
        if isinstance(value, str) and any(character.isspace() for character in value):
            raise ValueError("public_target must not contain whitespace")
        return value

    @model_validator(mode="after")
    def _insecure_is_loopback_only(self) -> "LocalRuntimeSettings":
        if self.reflection and not _is_loopback(self.gateway_host):
            raise ValueError("reflection is legal only on a loopback listener")
        if self.allow_insecure_loopback:
            if self.public_target is None:
                raise ValueError("insecure loopback mode requires a public_target")
            host, _port = _parse_target(self.public_target)
            if not _is_loopback(host):
                raise ValueError("insecure transport is legal only for a loopback public_target")
        return self

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "LocalRuntimeSettings":
        section = config.get("local_runtime", {})
        if not isinstance(section, Mapping):
            raise ValueError("local_runtime configuration must be a mapping")
        return cls.model_validate(dict(section))

    @property
    def public_target_host(self) -> str | None:
        return None if self.public_target is None else _parse_target(self.public_target)[0]
