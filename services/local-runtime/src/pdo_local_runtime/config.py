"""Validated, non-secret configuration for the PDO local runtime."""

from __future__ import annotations

import ipaddress
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from platformdirs import user_data_path

_PUBLIC_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_BINDING_ID = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")
_DNS_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_BRACKETED_TARGET = re.compile(r"^\[([^\]]+)]:(\d+)$")
_HOST_TARGET = re.compile(r"^([^:\s]+):(\d+)$")


def default_runtime_home() -> Path:
    """Return the user-local runtime home without consulting a checkout path."""

    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            base = Path(local_app_data)
            if not base.is_absolute():
                raise ValueError("LOCALAPPDATA must be an absolute path")
            home = base / "PDO" / "local-runtime"
        else:
            home = user_data_path("PDO", appauthor=False) / "local-runtime"
    else:
        home = user_data_path("PDO", appauthor=False) / "local-runtime"
    if not home.is_absolute():
        raise ValueError("runtime home must be an absolute path")
    return home


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    home: Path

    def __post_init__(self) -> None:
        home = Path(self.home)
        if not home.is_absolute():
            raise ValueError("runtime home must be an absolute path")
        object.__setattr__(self, "home", home)

    @property
    def database_path(self) -> Path:
        return self.home / "state.sqlite3"

    @property
    def lock_path(self) -> Path:
        return self.home / "daemon.lock"


def _contains_forbidden_character(value: str) -> bool:
    return any(character.isspace() or unicodedata.category(character).startswith("C") for character in value)


def _parse_target(target: str) -> tuple[str, int, bool]:
    value = str(target or "")
    if (
        not value
        or "://" in value
        or any(character in value for character in "/?#@")
        or _contains_forbidden_character(value)
    ):
        raise ValueError("grpc_target must use bounded host:port syntax")
    bracketed = _BRACKETED_TARGET.fullmatch(value)
    if bracketed is not None:
        try:
            address = ipaddress.IPv6Address(bracketed.group(1))
        except ValueError as error:
            raise ValueError("grpc_target contains an invalid IPv6 host") from error
        host = str(address)
        port_text = bracketed.group(2)
        loopback = address.is_loopback
    else:
        matched = _HOST_TARGET.fullmatch(value)
        if matched is None:
            raise ValueError("grpc_target must use host:port syntax")
        host = matched.group(1)
        port_text = matched.group(2)
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if len(host) > 253 or any(
                _DNS_LABEL.fullmatch(label) is None for label in host.split(".")
            ):
                raise ValueError("grpc_target contains an invalid DNS host") from None
            host = host.casefold()
            loopback = False
        else:
            host = str(address)
            loopback = address.is_loopback
    port = int(port_text)
    if not 1 <= port <= 65_535:
        raise ValueError("grpc_target port is outside the allowed range")
    return host, port, loopback


def target_is_loopback(target: str) -> bool:
    return _parse_target(target)[2]


@dataclass(frozen=True, slots=True)
class BindingConfig:
    binding_public_id: str
    organization_public_id: str
    project_public_id: str
    installation_id: UUID
    grpc_target: str
    protocol_version: int
    allow_insecure_loopback: bool
    credential_account: str

    def __post_init__(self) -> None:
        binding_id = str(self.binding_public_id or "")
        organization_id = str(self.organization_public_id or "")
        project_id = str(self.project_public_id or "")
        if _BINDING_ID.fullmatch(binding_id) is None:
            raise ValueError("binding_public_id is invalid")
        if _PUBLIC_ID.fullmatch(organization_id) is None:
            raise ValueError("organization_public_id is invalid")
        if _PUBLIC_ID.fullmatch(project_id) is None:
            raise ValueError("project_public_id is invalid")
        if not isinstance(self.installation_id, UUID):
            raise TypeError("installation_id must be a UUID")
        if self.protocol_version != 1:
            raise ValueError("protocol_version is unsupported")
        host, port, loopback = _parse_target(self.grpc_target)
        if not isinstance(self.allow_insecure_loopback, bool):
            raise TypeError("allow_insecure_loopback must be a boolean")
        if self.allow_insecure_loopback and not loopback:
            raise ValueError("insecure transport is legal only for a loopback target")
        expected_account = f"binding:{binding_id}"
        if self.credential_account != expected_account:
            raise ValueError("credential_account does not match the binding")
        canonical_target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        object.__setattr__(self, "binding_public_id", binding_id)
        object.__setattr__(self, "organization_public_id", organization_id)
        object.__setattr__(self, "project_public_id", project_id)
        object.__setattr__(self, "grpc_target", canonical_target)


_REST_BINDING_ID = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")
_RUNTIME_HOST_ID = re.compile(r"^rth_[A-Za-z0-9_-]{1,72}$")


def parse_rest_base_url(value: str, *, allow_insecure_loopback: bool) -> str:
    raw = str(value or "").strip()
    if not raw or "://" not in raw:
        raise ValueError("runtime_base_url must be an absolute http(s) URL")
    if any(character.isspace() for character in raw):
        raise ValueError("runtime_base_url must not contain whitespace")
    parsed = urlsplit(raw)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("runtime_base_url must not contain user information")
    if parsed.query or parsed.fragment:
        raise ValueError("runtime_base_url must not contain query or fragment")
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError("runtime_base_url must use https or loopback http with a host")
    try:
        _ = parsed.port
    except ValueError as error:
        raise ValueError("runtime_base_url port is invalid") from error
    if parsed.scheme == "http":
        try:
            address = ipaddress.ip_address(parsed.hostname)
            loopback = address.is_loopback
        except ValueError:
            loopback = False
        if not loopback or not allow_insecure_loopback:
            raise ValueError("http runtime_base_url requires loopback and allow_insecure_loopback")
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


@dataclass(frozen=True, slots=True)
class RestBindingConfig:
    binding_public_id: str
    host_id: str
    host_public_id: str
    organization_public_id: str
    project_public_id: str
    installation_id: UUID
    runtime_base_url: str
    allow_insecure_loopback: bool
    credential_account: str

    def __post_init__(self) -> None:
        binding_id = str(self.binding_public_id or "")
        if _REST_BINDING_ID.fullmatch(binding_id) is None:
            raise ValueError("binding_public_id is invalid")
        if _RUNTIME_HOST_ID.fullmatch(str(self.host_public_id or "")) is None:
            raise ValueError("host_public_id is invalid")
        if not str(self.host_id or "").strip():
            raise ValueError("host_id is required")
        if _PUBLIC_ID.fullmatch(str(self.organization_public_id or "")) is None:
            raise ValueError("organization_public_id is invalid")
        if _PUBLIC_ID.fullmatch(str(self.project_public_id or "")) is None:
            raise ValueError("project_public_id is invalid")
        if not isinstance(self.installation_id, UUID):
            raise TypeError("installation_id must be a UUID")
        if not isinstance(self.allow_insecure_loopback, bool):
            raise TypeError("allow_insecure_loopback must be a boolean")
        canonical = parse_rest_base_url(
            self.runtime_base_url,
            allow_insecure_loopback=self.allow_insecure_loopback,
        )
        expected_account = f"binding:{binding_id}"
        if self.credential_account != expected_account:
            raise ValueError("credential_account does not match the binding")
        object.__setattr__(self, "binding_public_id", binding_id)
        object.__setattr__(self, "runtime_base_url", canonical)
