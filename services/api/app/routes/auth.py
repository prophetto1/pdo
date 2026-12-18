"""Identity auth routes (Plan 1.5 T4): signup, login, logout.

Authn happens here at the route layer (argon2 + revocable bearer sessions on
``auth_sessions``), not in the legacy x-session-token middleware. Login errors
are uniform — the response never reveals whether the email exists.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import logging
import os
import re
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.exc import IntegrityError

from app.auth import account_management, throttle
from app.auth.bootstrap import (
    build_account_payload,
    build_active_organization_payload,
    build_session_payload,
    public_organization_membership,
)
from app.auth.deps import current_session
from app.auth.issue_hosted_owner_activation import PRODUCTION_ORIGIN, hosted_owner_target
from app.auth.passwords import hash_password, verify_password
from app.auth.tokens import hash_token
from app.auth.session_transport import (
    bind_browser_session,
    clear_session_cookies,
    session_token_from_request,
    session_tokens_for_logout,
    verify_csrf,
)
from app.auth.single_owner import single_owner_enabled
from app.product_routes import (
    organization_project_session_chat_url,
    organization_project_session_url,
)
from app.stores.identity_db import (
    CredentialChangedDuringLogin,
    OrganizationCreationError,
    SingleOwnerSetupConflict,
)

router = APIRouter()
router.include_router(account_management.router)
log = logging.getLogger(__name__)


def register_routes(main_module) -> None:  # handlers are local to this module
    return None


class SignupRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=200)

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str) -> str:
        candidate = value.strip()
        local, _, domain = candidate.partition("@")
        if not local or not domain or " " in candidate:
            raise ValueError("not a valid email address")
        return candidate


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=200)


class LocalOwnerSetupRequest(SignupRequest):
    pass


class LocalOwnerSetupStatus(BaseModel):
    setup_required: bool


class ActiveOrganizationRequest(BaseModel):
    organization_public_id: str = Field(min_length=1, max_length=80)


class CreateOrganizationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    expected_organization_public_id: str = Field(min_length=1, max_length=80)


class CreatedOrganizationMembership(BaseModel):
    public_id: str
    name: str
    tier: str
    role: str


class CreateOrganizationResponse(BaseModel):
    organization: CreatedOrganizationMembership


class ActiveContextRequest(BaseModel):
    organization_public_id: str = Field(min_length=1, max_length=80)
    project_public_id: str = Field(min_length=1, max_length=80)
    session_hash: str = Field(min_length=1, max_length=120)
    chat_hash: str | None = Field(default=None, min_length=1, max_length=80)


class UserAccountUser(BaseModel):
    id: str
    email: str
    display_name: str
    status: str
    created_at: datetime


class UserAccountOrganization(BaseModel):
    public_id: str
    name: str
    tier: str


class UserAccountProject(BaseModel):
    id: str
    project_id: str
    name: str
    is_default: bool


class UserAccountChatSession(BaseModel):
    session_hash: str
    chat_hash: str | None = None
    title: str
    mode: str
    project_id: str


class UserAccount(BaseModel):
    user: UserAccountUser
    organization: UserAccountOrganization | None = None
    project: UserAccountProject | None = None
    chat_session: UserAccountChatSession | None = None
    default_route: str | None = None


def _store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def _bearer_token(request: Request) -> str:
    return session_token_from_request(request)


def _bind_browser_session(
    response: Response, request: Request, payload: dict[str, Any]
) -> dict[str, Any]:
    return bind_browser_session(response, request, payload)


# --- Local-mode bootstrap (Phase 0 auth plan v2, Task 0) ---

LOCAL_OWNER_EMAIL = "owner@local.pdo"
LEGACY_LOCAL_ORGANIZATION_PUBLIC_ID = "local"
INTERNAL_ORGANIZATION_NAME = "PDO Internal Organization"


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _runtime_mode(request: Request) -> str:
    explicit = str(
        getattr(request.app.state, "runtime_mode", "")
        or os.environ.get("PDO_RUNTIME_MODE", "")
    ).strip().lower()
    if explicit:
        return explicit
    # Unknown mode is not local. Only a loopback client may fall back to the
    # local runtime; a network-reachable request fails closed at the caller.
    return "local" if _is_loopback(request) else "unknown"


def _internal_open_enabled() -> bool:
    """Internal PDO mode: auto-provision owner@local.pdo and skip login UI.

    Env PDO_INTERNAL_OPEN overrides config.toml [auth].internal_open.
    """
    env = os.environ.get("PDO_INTERNAL_OPEN", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    try:
        from app import main as main_mod

        cfg = getattr(main_mod, "config", None) or {}
        return bool((cfg.get("auth") or {}).get("internal_open", False))
    except Exception:
        return False


def _hosted_owner_activation_enabled() -> bool:
    """Hosted first-owner activation grant.

    Decoupled from single_owner: the database grant row is the authority, so
    opening multi-tenant signup does not disable the production bootstrap.
    """
    env = os.environ.get("PDO_HOSTED_OWNER_ACTIVATION", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    try:
        from app import main as main_mod

        cfg = getattr(main_mod, "config", None) or {}
        return bool((cfg.get("auth") or {}).get("hosted_owner_activation", True))
    except Exception:
        return True


def _require_local_owner_setup_access(request: Request) -> None:
    if _runtime_mode(request) != "local":
        raise HTTPException(status_code=403, detail="local owner setup is local-mode only")
    if not _is_loopback(request):
        raise HTTPException(status_code=403, detail="local owner setup requires a loopback client")
    if not single_owner_enabled(request):
        raise HTTPException(status_code=403, detail="single-owner setup is disabled")


def _default_organization_for_user(store, user_id: str) -> dict[str, Any]:
    organizations = store.list_organizations_for_user(user_id)
    if not organizations:
        raise HTTPException(status_code=401, detail="invalid credentials")
    return organizations[0]


def _local_owner_organization(store, user: dict[str, Any]) -> dict[str, Any] | None:
    organizations = store.list_organizations_for_user(user["id"])
    for organization in organizations:
        if organization.get("status") == "active":
            if organization.get("public_id") == LEGACY_LOCAL_ORGANIZATION_PUBLIC_ID:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "legacy local organization public id is not browser-safe; "
                        "reissue it through an explicit migration before minting a local session"
                    ),
                )
            return organization
    return None


def _ensure_internal_owner_and_organization(store) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create owner@local.pdo + organization when internal_open is on (idempotent)."""
    user = store.find_user_by_email(LOCAL_OWNER_EMAIL)
    if user is None:
        user = store.create_user(email=LOCAL_OWNER_EMAIL, display_name="PDO Internal")
    organization = _local_owner_organization(store, user)
    if organization is None:
        organization = store.create_organization(
            name=INTERNAL_ORGANIZATION_NAME,
            created_by_user_id=user["id"],
        )
        store.add_membership(
            organization_id=organization["id"],
            user_id=user["id"],
            role="owner",
        )
    return user, organization


@router.post("/auth/local-session")
def local_session(request: Request, response: Response) -> dict[str, Any]:
    """Mint the local owner's session on a loopback runtime with internal-open enabled."""
    if _runtime_mode(request) != "local":
        raise HTTPException(status_code=403, detail="local bootstrap is local-mode only")
    if not _is_loopback(request):
        raise HTTPException(status_code=403, detail="local bootstrap requires a loopback client")
    if not _internal_open_enabled():
        raise HTTPException(
            status_code=403,
            detail="passwordless local session is disabled; sign in with the account password",
        )
    store = _store(request)
    user, organization = _ensure_internal_owner_and_organization(store)
    payload = build_session_payload(store, user=user, organization=organization)
    return _bind_browser_session(response, request, payload)


@router.get(
    "/auth/local-owner/setup-status",
    response_model=LocalOwnerSetupStatus,
)
def local_owner_setup_status(request: Request) -> dict[str, bool]:
    _require_local_owner_setup_access(request)
    state = _store(request).single_owner_setup_state()
    if state["status"] == "ambiguous":
        raise HTTPException(
            status_code=409,
            detail="single-owner setup cannot continue with multiple active owners",
        )
    return {"setup_required": bool(state["setup_required"])}


@router.post("/auth/local-owner/setup")
def setup_local_owner(
    payload: LocalOwnerSetupRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    _require_local_owner_setup_access(request)
    store = _store(request)
    try:
        configured = store.configure_single_owner_credentials(
            email=payload.email,
            display_name=payload.display_name,
            password_hash=hash_password(payload.password),
        )
    except SingleOwnerSetupConflict as exc:
        if exc.reason == "ambiguous":
            detail = "single-owner setup cannot continue with multiple active owners"
        elif exc.reason == "already_configured":
            detail = "local owner setup is already complete"
        else:
            detail = "local owner setup conflicts with an existing account"
        raise HTTPException(status_code=409, detail=detail) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="local owner setup conflicts with an existing account",
        ) from exc

    session_payload = build_session_payload(
        store,
        user=configured["user"],
        organization=configured["organization"],
    )
    return _bind_browser_session(response, request, session_payload)


@router.post("/auth/signup", status_code=201)
def signup(payload: SignupRequest, request: Request, response: Response) -> dict[str, Any]:
    if single_owner_enabled(request):
        raise HTTPException(status_code=403, detail="self-service signup is disabled")
    store = _store(request)
    try:
        user = store.create_user(email=payload.email, display_name=payload.display_name)
    except IntegrityError:
        # S1: one human = one email, enforced by the DB.
        raise HTTPException(status_code=409, detail="email is already registered")
    store.add_password_credential(
        user_id=user["id"],
        email_normalized=user["email_normalized"],
        password_hash=hash_password(payload.password),
    )
    owner_label = payload.display_name.strip() or user["email_normalized"].split("@")[0]
    organization = store.create_organization(
        name=f"{owner_label}'s organization", created_by_user_id=user["id"]
    )
    store.add_membership(organization_id=organization["id"], user_id=user["id"], role="owner")
    session_payload = build_session_payload(store, user=user, organization=organization)
    return _bind_browser_session(response, request, session_payload)


@router.post("/auth/login")
def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    store = _store(request)
    invalid = HTTPException(status_code=401, detail="invalid credentials")
    scheme, _, activation = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "pdo-owner-activation":
        unavailable = HTTPException(status_code=403, detail="owner activation is unavailable")
        if (not hosted_owner_target() or not _hosted_owner_activation_enabled()
                or request.headers.get("origin") != PRODUCTION_ORIGIN
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", activation)):
            raise unavailable
        verify_csrf(request)
        digest = hash_token(activation)
        if not store.hosted_owner_grant_is_valid(digest):
            raise unavailable
        try:
            setup = LocalOwnerSetupRequest(email=payload.email, password=payload.password)
        except ValidationError:
            raise HTTPException(status_code=422, detail="Enter a valid email and a password of at least eight characters.") from None
        try:
            store.configure_single_owner_credentials(email=setup.email, display_name="",
                                                     password_hash=hash_password(setup.password),
                                                     hosted_grant_digest=digest)
        except (SingleOwnerSetupConflict, IntegrityError):
            raise unavailable from None
        # Before this first credential existed, guesses for its email could have filled the login throttle.
        throttle.note_login_success(store, payload.email)

    retry_after = throttle.retry_after_seconds(store, payload.email)
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="too many login attempts",
            headers={"Retry-After": str(retry_after)},
        )

    def _failed(reason: str) -> HTTPException:
        log.warning(
            "auth.login_rejected reason=%s",
            reason,
            extra={"auth_login_rejection": {"reason": reason}},
        )
        throttle.note_login_failure(store, payload.email)
        return invalid

    credential = store.find_password_credential(payload.email)
    if credential is None or not credential.get("password_hash"):
        raise _failed("credential_missing")
    if not verify_password(credential["password_hash"], payload.password):
        raise _failed("password_mismatch")
    user = store.get_user(credential["user_id"])
    if user is None or user.get("status") != "active":
        raise _failed("user_missing_or_inactive")
    throttle.note_login_success(store, payload.email)
    organization = _default_organization_for_user(store, user["id"])
    try:
        session_payload = build_session_payload(
            store,
            user=user,
            organization=organization,
            expected_password_credential_id=credential["id"],
            expected_password_hash=credential["password_hash"],
        )
    except CredentialChangedDuringLogin:
        raise _failed("credential_changed_before_session")
    return _bind_browser_session(response, request, session_payload)


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    verify_csrf(request)
    revoked = False
    for raw_token in session_tokens_for_logout(request):
        if _store(request).revoke_session(raw_token):
            revoked = True
    clear_session_cookies(response, request)
    return {"revoked": revoked}


@router.get("/api/user/account", response_model=UserAccount)
def user_account(
    request: Request, session: dict[str, Any] = Depends(current_session)
) -> dict[str, Any]:
    """The session decides whose account this is — any client-supplied
    user id (query, header, body) is ignored by construction."""
    store = _store(request)
    user = store.get_user(session["user_id"])
    if user is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    organization = store.active_organization_for_session(session, user_id=user["id"])
    if organization is not None and organization.get("public_id") == LEGACY_LOCAL_ORGANIZATION_PUBLIC_ID:
        raise HTTPException(
            status_code=409,
            detail=(
                "legacy local organization public id is not browser-safe; reissue it "
                "through an explicit migration before using this session"
            ),
        )
    return build_account_payload(store, session=session, user=user)


@router.get("/api/user/organizations")
def user_organizations(
    request: Request, session: dict[str, Any] = Depends(current_session)
) -> dict[str, Any]:
    store = _store(request)
    organizations = store.list_organizations_for_user(session["user_id"])
    return {
        "organizations": [public_organization_membership(organization) for organization in organizations],
        "create_organization_from": store.organization_creation_source_for_session(
            session, user_id=session["user_id"]
        ),
    }


@router.post("/api/user/organizations", status_code=201, response_model=CreateOrganizationResponse)
def create_organization(
    payload: CreateOrganizationRequest,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=200),
) -> dict[str, Any]:
    cleaned_name = payload.name.strip()
    if not cleaned_name or len(cleaned_name) > 240:
        raise HTTPException(status_code=422, detail="organization name is required")
    expected_organization_public_id = payload.expected_organization_public_id.strip()
    if not expected_organization_public_id:
        raise HTTPException(status_code=422, detail="expected organization is required")
    stripped_key = idempotency_key.strip()
    if not stripped_key:
        raise HTTPException(status_code=422, detail="Idempotency-Key is required")
    store = _store(request)
    name_fingerprint = hashlib.sha256(cleaned_name.encode("utf-8")).hexdigest()
    idempotency_key_hash = hashlib.sha256(stripped_key.encode("utf-8")).hexdigest()
    try:
        organization = store.create_organization_for_owner(
            actor_user_id=session["user_id"],
            auth_session_id=session["id"],
            expected_organization_public_id=expected_organization_public_id,
            name=cleaned_name,
            name_fingerprint=name_fingerprint,
            idempotency_key_hash=idempotency_key_hash,
        )
    except OrganizationCreationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"organization": public_organization_membership(organization)}


@router.patch("/api/user/active-organization")
def set_active_organization(
    payload: ActiveOrganizationRequest,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
) -> dict[str, Any]:
    store = _store(request)
    organization = store.set_active_organization_for_token(
        _bearer_token(request),
        organization_public_id=payload.organization_public_id,
    )
    if organization is None:
        raise HTTPException(status_code=404, detail="organization not found")
    user = store.get_user(session["user_id"])
    if user is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    response_payload = build_active_organization_payload(
        store,
        user=user,
        organization=organization,
    )
    if "project" not in response_payload:
        return response_payload
    context = store.set_active_context_for_token(
        _bearer_token(request),
        organization_public_id=organization["public_id"],
        project_public_id=response_payload["project"]["project_id"],
        session_hash=response_payload["chat_session"]["session_hash"],
    )
    if context is None:
        raise HTTPException(status_code=409, detail="active organization context is unavailable")
    return response_payload


@router.patch("/api/user/active-context", response_model=UserAccount)
def set_active_context(
    payload: ActiveContextRequest,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
) -> dict[str, Any]:
    store = _store(request)
    context = store.set_active_context_for_token(
        _bearer_token(request),
        organization_public_id=payload.organization_public_id,
        project_public_id=payload.project_public_id,
        session_hash=payload.session_hash,
        chat_hash=payload.chat_hash,
    )
    if context is None:
        raise HTTPException(status_code=404, detail="project conversation not found")
    user = store.get_user(session["user_id"])
    if user is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    organization = context["organization"]
    project = context["project"]
    chat_session = context["chat_session"]
    child_chat = context.get("project_session_chat")
    return {
        "user": {
            "id": user["id"],
            "email": user["email_normalized"],
            "display_name": user["display_name"],
            "status": user["status"],
            "created_at": user["created_at"],
        },
        "organization": {
            "public_id": organization["public_id"],
            "name": organization["name"],
            "tier": organization["tier"],
        },
        "project": {
            "id": project["project_public_id"],
            "project_id": project["project_public_id"],
            "name": project["name"],
            "is_default": project["is_default"],
        },
        "chat_session": {
            "session_hash": chat_session["session_hash"],
            "chat_hash": child_chat["chat_hash"] if child_chat else None,
            "title": child_chat["title"] if child_chat else chat_session["title"],
            "mode": child_chat["mode"] if child_chat else chat_session["mode"],
            "project_id": project["project_public_id"],
        },
        "default_route": (
            organization_project_session_chat_url(
                chat_session["session_hash"],
                child_chat["chat_hash"],
                organization["public_id"],
                project["project_public_id"],
            )
            if child_chat
            else organization_project_session_url(
                chat_session["session_hash"],
                organization["public_id"],
                project["project_public_id"],
            )
        ),
    }
