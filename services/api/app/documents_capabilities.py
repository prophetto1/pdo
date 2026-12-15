"""Short-lived Ed25519 capabilities for the Papra-backed Documents service."""

from __future__ import annotations

import base64
import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Final, Iterable

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.auth.tenancy import ProjectContext


DOCUMENT_OPERATION_LIST: Final = "documents:list"
DOCUMENT_OPERATION_READ: Final = "documents:read"
DOCUMENT_OPERATION_DOWNLOAD: Final = "documents:download"
DOCUMENT_OPERATION_CREATE: Final = "documents:create"
DOCUMENT_OPERATION_TRASH: Final = "documents:trash"
DOCUMENT_OPERATION_RESTORE: Final = "documents:restore"
DOCUMENT_OPERATION_DELETE: Final = "documents:delete"

READ_OPERATIONS: Final = frozenset(
    {
        DOCUMENT_OPERATION_LIST,
        DOCUMENT_OPERATION_READ,
        DOCUMENT_OPERATION_DOWNLOAD,
    }
)
WRITE_OPERATIONS: Final = frozenset(
    {
        DOCUMENT_OPERATION_CREATE,
        DOCUMENT_OPERATION_TRASH,
        DOCUMENT_OPERATION_RESTORE,
        DOCUMENT_OPERATION_DELETE,
    }
)
DOCUMENT_OPERATIONS: Final = READ_OPERATIONS | WRITE_OPERATIONS
DESTRUCTIVE_OPERATIONS: Final = frozenset(
    {
        DOCUMENT_OPERATION_TRASH,
        DOCUMENT_OPERATION_RESTORE,
        DOCUMENT_OPERATION_DELETE,
    }
)

DEFAULT_ISSUER: Final = "pdo"
DEFAULT_AUDIENCE: Final = "pdo-papra-documents"
DEFAULT_KEY_ID: Final = "pdo-documents-local"
MAX_READ_TTL_SECONDS: Final = 120
MAX_DESTRUCTIVE_TTL_SECONDS: Final = 30
JWT_TYPE: Final = "pdo-documents+jwt"


class DocumentsCapabilityConfigurationError(RuntimeError):
    """Raised when the capability signer is absent or invalid."""


class DocumentsCapabilityAuthorizationError(ValueError):
    """Raised when requested operations exceed the PDO membership role."""


@dataclass(frozen=True)
class DocumentsCapabilitySettings:
    private_key_pem: str
    issuer: str = DEFAULT_ISSUER
    audience: str = DEFAULT_AUDIENCE
    key_id: str = DEFAULT_KEY_ID

    @classmethod
    def from_environment(cls) -> "DocumentsCapabilitySettings":
        private_key_pem = os.getenv("PDO_DOCUMENTS_CAPABILITY_PRIVATE_KEY", "").strip()
        if not private_key_pem:
            raise DocumentsCapabilityConfigurationError(
                "PDO Documents capability signing is not configured"
            )
        return cls(
            private_key_pem=private_key_pem.replace("\\n", "\n"),
            issuer=os.getenv("PDO_DOCUMENTS_CAPABILITY_ISSUER", DEFAULT_ISSUER).strip()
            or DEFAULT_ISSUER,
            audience=os.getenv(
                "PDO_DOCUMENTS_CAPABILITY_AUDIENCE", DEFAULT_AUDIENCE
            ).strip()
            or DEFAULT_AUDIENCE,
            key_id=os.getenv("PDO_DOCUMENTS_CAPABILITY_KEY_ID", DEFAULT_KEY_ID).strip()
            or DEFAULT_KEY_ID,
        )


@dataclass(frozen=True)
class IssuedDocumentsCapability:
    token: str
    expires_at_epoch_seconds: int
    operations: tuple[str, ...]


def allowed_operations_for_role(role: str) -> frozenset[str]:
    if role in {"owner", "editor"}:
        return DOCUMENT_OPERATIONS
    if role == "viewer":
        return READ_OPERATIONS
    return frozenset()


def normalize_requested_operations(
    requested: Iterable[str], *, project_membership_role: str
) -> tuple[str, ...]:
    operations = tuple(sorted(set(requested)))
    if not operations:
        raise DocumentsCapabilityAuthorizationError(
            "at least one document operation is required"
        )
    unknown = set(operations) - DOCUMENT_OPERATIONS
    allowed = allowed_operations_for_role(project_membership_role)
    unauthorized = set(operations) - allowed
    if unknown or unauthorized:
        raise DocumentsCapabilityAuthorizationError(
            "requested document operation is not authorized"
        )
    return operations


def issue_documents_capability(
    *,
    context: ProjectContext,
    requested_operations: Iterable[str],
    settings: DocumentsCapabilitySettings,
    now_epoch_seconds: int | None = None,
) -> IssuedDocumentsCapability:
    operations = normalize_requested_operations(
        requested_operations,
        project_membership_role=context.project_membership_role,
    )
    issued_at = int(time.time()) if now_epoch_seconds is None else int(now_epoch_seconds)
    ttl_seconds = (
        MAX_DESTRUCTIVE_TTL_SECONDS
        if DESTRUCTIVE_OPERATIONS.intersection(operations)
        else MAX_READ_TTL_SECONDS
    )
    expires_at = issued_at + ttl_seconds
    header = {
        "alg": "EdDSA",
        "kid": settings.key_id,
        "typ": JWT_TYPE,
    }
    claims = {
        "iss": settings.issuer,
        "aud": settings.audience,
        "sub": context.user_id,
        "iat": issued_at,
        "nbf": issued_at,
        "exp": expires_at,
        "jti": str(uuid.uuid4()),
        "pdo_organization_id": context.organization_id,
        "pdo_organization_public_id": context.organization_public_id,
        "pdo_project_id": context.project_id,
        "pdo_project_public_id": context.project_public_id,
        "operations": list(operations),
    }
    signing_input = b".".join(
        (
            _base64url(_canonical_json(header)),
            _base64url(_canonical_json(claims)),
        )
    )
    private_key = _load_private_key(settings.private_key_pem)
    signature = private_key.sign(signing_input)
    token = b".".join((signing_input, _base64url(signature))).decode("ascii")
    return IssuedDocumentsCapability(
        token=token,
        expires_at_epoch_seconds=expires_at,
        operations=operations,
    )


def _load_private_key(pem: str) -> Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    except (TypeError, ValueError) as error:
        raise DocumentsCapabilityConfigurationError(
            "PDO Documents capability signing key is invalid"
        ) from error
    if not isinstance(key, Ed25519PrivateKey):
        raise DocumentsCapabilityConfigurationError(
            "PDO Documents capability signing key must be Ed25519"
        )
    return key


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _base64url(value: bytes) -> bytes:
    return base64.urlsafe_b64encode(value).rstrip(b"=")
