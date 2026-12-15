"""Narrow binding-credential storage backed by the operating-system keyring."""

from __future__ import annotations

import re
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError

KEYRING_SERVICE_NAME = "PDO Local Runtime"
_BINDING_ID = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")
_CREDENTIAL = re.compile(r"^[A-Za-z0-9_-]{40,128}$")
_REGISTRATION_ID = re.compile(r"^rtreg_[A-Za-z0-9_-]{1,64}$")


class BindingCredentialError(RuntimeError):
    def __init__(self, binding_public_id: str, operation: str) -> None:
        self.binding_public_id = binding_public_id
        self.operation = operation
        self.code = "credential_store_failed"
        super().__init__(
            f"binding credential {operation} failed for {binding_public_id}; "
            "revoke any orphaned server binding and enroll again"
        )


class BindingCredentialStore(Protocol):
    def set(self, binding_public_id: str, credential: str) -> str: ...

    def get(self, binding_public_id: str) -> str | None: ...

    def delete(self, binding_public_id: str) -> None: ...


def _binding_id(value: str) -> str:
    normalized = str(value or "")
    if _BINDING_ID.fullmatch(normalized) is None:
        raise BindingCredentialError("invalid_binding", "validation")
    return normalized


def credential_account(binding_public_id: str) -> str:
    return f"binding:{_binding_id(binding_public_id)}"


def registration_credential_account(runtime_registration_public_id: str) -> str:
    registration_id = str(runtime_registration_public_id or "")
    if _REGISTRATION_ID.fullmatch(registration_id) is None:
        raise BindingCredentialError("invalid_registration", "validation")
    return f"registration:{registration_id}"


class KeyringBindingCredentialStore:
    def __init__(self, *, backend=keyring) -> None:
        self._backend = backend

    def __repr__(self) -> str:
        return f"{type(self).__name__}(service={KEYRING_SERVICE_NAME!r})"

    def set(self, binding_public_id: str, credential: str) -> str:
        binding_id = _binding_id(binding_public_id)
        raw_credential = str(credential or "")
        if _CREDENTIAL.fullmatch(raw_credential) is None:
            raise BindingCredentialError(binding_id, "validation")
        account = credential_account(binding_id)
        try:
            self._backend.set_password(KEYRING_SERVICE_NAME, account, raw_credential)
        except Exception:  # noqa: BLE001 - backend exceptions are untrusted and normalized
            raise BindingCredentialError(binding_id, "write") from None
        return account

    def get(self, binding_public_id: str) -> str | None:
        binding_id = _binding_id(binding_public_id)
        account = credential_account(binding_id)
        try:
            credential = self._backend.get_password(KEYRING_SERVICE_NAME, account)
        except Exception:  # noqa: BLE001 - backend exceptions are untrusted and normalized
            raise BindingCredentialError(binding_id, "read") from None
        if credential is None:
            return None
        if _CREDENTIAL.fullmatch(credential) is None:
            raise BindingCredentialError(binding_id, "read")
        return credential

    def set_registration(self, runtime_registration_public_id: str, refresh_token: str) -> str:
        account = registration_credential_account(runtime_registration_public_id)
        raw = str(refresh_token or "")
        if _CREDENTIAL.fullmatch(raw) is None:
            raise BindingCredentialError(runtime_registration_public_id, "validation")
        try:
            self._backend.set_password(KEYRING_SERVICE_NAME, account, raw)
        except Exception:  # noqa: BLE001 - backend exceptions are untrusted
            raise BindingCredentialError(runtime_registration_public_id, "write") from None
        return account

    def get_registration(self, runtime_registration_public_id: str) -> str | None:
        account = registration_credential_account(runtime_registration_public_id)
        try:
            value = self._backend.get_password(KEYRING_SERVICE_NAME, account)
        except Exception:  # noqa: BLE001 - backend exceptions are untrusted
            raise BindingCredentialError(runtime_registration_public_id, "read") from None
        if value is None:
            return None
        if _CREDENTIAL.fullmatch(value) is None:
            raise BindingCredentialError(runtime_registration_public_id, "read")
        return value

    def delete_registration(self, runtime_registration_public_id: str) -> None:
        account = registration_credential_account(runtime_registration_public_id)
        try:
            self._backend.delete_password(KEYRING_SERVICE_NAME, account)
        except PasswordDeleteError:
            return
        except Exception:  # noqa: BLE001 - backend exceptions are untrusted
            raise BindingCredentialError(runtime_registration_public_id, "delete") from None

    def delete(self, binding_public_id: str) -> None:
        binding_id = _binding_id(binding_public_id)
        account = credential_account(binding_id)
        try:
            self._backend.delete_password(KEYRING_SERVICE_NAME, account)
        except PasswordDeleteError:
            return
        except Exception:  # noqa: BLE001 - backend exceptions are untrusted and normalized
            raise BindingCredentialError(binding_id, "delete") from None
