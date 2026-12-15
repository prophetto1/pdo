# Personal profile and password self-service under PDO's existing identity authority.

from __future__ import annotations

from contextlib import contextmanager
import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.auth import throttle
from app.auth.bootstrap import build_account_payload
from app.auth.deps import _identity_store, current_session
from app.auth.session_transport import clear_session_cookies, verify_csrf
from app.auth.single_owner import single_owner_enabled
from app.stores.identity_db import PersonalAccountError


class PersonalAccountRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError:
                # Validation details can contain the submitted password or key.
                raise HTTPException(422, "Check the account fields and try again.") from None
            except PersonalAccountError as error:
                errors = {
                    "wrong_password": (400, "The current password is incorrect."),
                    "unchanged_password": (400, "Choose a different new password."),
                    "email_unavailable": (409, "That sign-in email is unavailable."),
                    "email_managed": (
                        403,
                        "This sign-in email is managed by your administrator or sign-in provider.",
                    ),
                    "managed_account": (403, "Your organization manages this test account."),
                    "inactive": (401, "Sign in again to continue."),
                    "busy": (409, "Another account change is in progress. Try again."),
                }
                status, message = errors[str(error)]
                raise HTTPException(status, message) from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(route_class=PersonalAccountRoute)


class AccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileEdit(AccountInput):
    display_name: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    current_password: SecretStr | None = None


class PasswordCheck(AccountInput):
    current_password: SecretStr


class PasswordChange(PasswordCheck):
    new_password: SecretStr


class PasswordRecovery(AccountInput):
    email: str = Field(min_length=3, max_length=320)
    recovery_key: SecretStr
    new_password: SecretStr


def _email_address(value: str) -> str:
    email = value.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise HTTPException(422, "Enter a valid sign-in email address.")
    return email


def _password(value: SecretStr, *, new: bool = False) -> str:
    password = value.get_secret_value()
    if not (8 if new else 1) <= len(password) <= 200:
        raise HTTPException(
            422,
            "Use 8 to 200 characters for your new password."
            if new
            else "Enter your current password.",
        )
    return password


def _check_limit(store, identifier):
    retry = throttle.retry_after_seconds(store, identifier)
    if retry is not None:
        raise HTTPException(
            429, "Too many attempts. Try again later.", headers={"Retry-After": str(retry)}
        )


@contextmanager
def _reauthentication(store, session):
    identifier = "account-change:" + session["user_id"]
    _check_limit(store, identifier)
    try:
        yield
    except PersonalAccountError as error:
        if str(error) == "wrong_password":
            throttle.note_login_failure(store, identifier)
        raise
    throttle.note_login_success(store, identifier)


@router.get("/api/user/account/security")
def account_security(request: Request, session=Depends(current_session)):
    return _identity_store(request).personal_account_security(
        session["user_id"],
        single_owner=single_owner_enabled(request),
        reserved_emails=set(),
    )


@router.patch("/api/user/account")
def edit_account(payload: ProfileEdit, request: Request, session=Depends(current_session)):
    store = _identity_store(request)
    name = payload.display_name.strip() if payload.display_name is not None else None
    if name == "" or (name is None and payload.email is None):
        raise HTTPException(422, "Enter a display name or a sign-in email.")
    email = _email_address(payload.email) if payload.email is not None else None
    if email is not None and email != (store.get_user(session["user_id"]) or {}).get(
        "email_normalized"
    ):
        with _reauthentication(store, session):
            password = _password(payload.current_password) if payload.current_password else ""
            user = store.edit_personal_profile(
                session,
                display_name=name,
                email=email,
                current_password=password,
                single_owner=single_owner_enabled(request),
                reserved_emails=set(),
            )
    else:
        user = store.edit_personal_profile(
            session,
            display_name=name,
            email=None,
            current_password=None,
            single_owner=False,
            reserved_emails=set(),
        )
    return build_account_payload(store, session=session, user=user)


@router.post("/api/user/account/password")
def change_password(payload: PasswordChange, request: Request, session=Depends(current_session)):
    store = _identity_store(request)
    with _reauthentication(store, session):
        store.change_personal_password(
            session,
            current_password=_password(payload.current_password),
            new_password=_password(payload.new_password, new=True),
        )
    return {"ok": True}


@router.post("/api/user/account/recovery-key")
def issue_recovery_key(payload: PasswordCheck, request: Request, session=Depends(current_session)):
    store = _identity_store(request)
    with _reauthentication(store, session):
        key = store.replace_personal_recovery_key(
            session, current_password=_password(payload.current_password)
        )
    return {"recovery_key": key}


@router.post("/auth/reset-password")
def reset_password(payload: PasswordRecovery, request: Request, response: Response):
    verify_csrf(request)
    email = _email_address(payload.email)
    identifier = "account-recovery:" + email
    store = _identity_store(request)
    _check_limit(store, identifier)
    key = payload.recovery_key.get_secret_value()
    password = _password(payload.new_password, new=True)
    try:
        redeemed = len(key) <= 120 and store.reset_personal_password(
            email=email, recovery_key=key, new_password=password
        )
    except PersonalAccountError as error:
        # A concurrent account change is private until the submitted key is verified.
        if str(error) not in {"busy", "inactive", "managed_account"}:
            raise
        redeemed = False
    if not redeemed:
        throttle.note_login_failure(store, identifier)
        raise HTTPException(400, "The email or recovery key is incorrect.")
    throttle.note_login_success(store, identifier)
    throttle.note_login_success(store, email)
    clear_session_cookies(response, request)
    return {"ok": True}
