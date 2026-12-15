"""Receipt, lock, lane-input, manifest and recovery helpers for the Windows Dev test lane.

No credentials are printed. Database DDL helpers are only used for explicitly
receipted disposable databases; default direct and ci-container lanes do not
enter this module's receipt lifecycle.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import ssl
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlparse, urlunparse, urlunsplit

REPO_ROOT = Path(__file__).resolve().parents[3]

WINDOWS_DEV_POOLER_LANE = "windows-dev-pooler"
WINDOWS_DEV_PROJECT_REF = "sziabjtbrpduyuydcfog"
WINDOWS_DEV_POOLER_HOST = "aws-1-ca-central-1.pooler.supabase.com"
ADD_AGENT_DIRECT_HOST = "db.sziabjtbrpduyuydcfog.supabase.co"
ADD_AGENT_PURPOSE = "add_agent_openagents"
ADD_AGENT_DATABASE_PATTERN = re.compile(r"^pdo_test_add_agent_[a-z0-9_]{1,40}$")
ADD_AGENT_FIXTURE_DATABASE_PATTERN = re.compile(r"^pdo_test_add_agent_openag_[a-z0-9_]{1,32}$")
ADD_AGENT_NORMAL_PREFIX = "/pdo_test_add_agent_"
ADD_AGENT_FIXTURE_PREFIX = "/pdo_test_add_agent_openag_"
ROLE_STATE_NAME = "tasker-role-state.json"
ROLE_STATE_SCHEMA = "pdo.harness-role-state.v1"
ROLE_STATE_TERMINAL_DOMAIN = b"pdo.harness-role-state-terminal.v1\0"
HARNESS_RESULT_SCHEMA = "pdo.harness-result.v1"
ROLE_STATES = {
    "intent",
    "creating",
    "create_ambiguous",
    "present_verified",
    "never_created",
    "dropping",
    "drop_failed",
    "drop_ambiguous",
    "dropped_verified_absent",
    "blocked_preexisting_role",
    "blocked_foreign_role",
    "blocked_unverifiable_role",
}
ROLE_TERMINAL_STATES = {"never_created", "dropped_verified_absent"}
ROLE_SAFE_FIELDS = {
    "initial_absence_verified_at",
    "initial_absence_verified",
    "present_verified_at",
    "dropped_verified_absent_at",
    "last_checked_at",
    "last_error_type",
    "reason_code",
    "catalog_absence_verified",
    "valid_until",
    "attributes_verified",
    "settled_drop_failure",
    "create_response",
    "drop_response",
}
SUPABASE_CA_URL = "https://supabase-downloads.s3-ap-southeast-1.amazonaws.com/prod/ssl/prod-ca-2021.crt"
SUPABASE_CA_FINGERPRINT = "807025ad50d4ed219d2c9c7d299c004f824eb00cf7f65afef607d07b72e6cafa"

LANE_ENV = "PDO_TEST_DATABASE_LANE"
ADMIN_URL_ENV = "PDO_TEST_DATABASE_ADMIN_URL"
RUN_DIR_ENV = "PDO_TEST_RUN_DIR"
RUN_ID_ENV = "PDO_TEST_RUN_ID"
RECEIPT_NAME = "receipt.json"
UPDATE_LOCK_NAME = "receipt.update.lock"
LIVE_LOCK_NAME = "live.lock"
CA_NAME = "supabase-prod-ca-2021.crt"
COLLECTION_NAME = "collection.json"
RESULT_NAME = "result.json"

TEST_DATABASE_PREFIX = "pdo_test_"
PROTECTED_DATABASE_NAMES = {"pdo_prod", "pdo_dev", "pdo_test", "postgres", "template0", "template1"}
DATABASE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
TEST_DATABASE_NAME_PATTERN = re.compile(r"^pdo_test_[a-z0-9_]{1,54}$")
MIGRATION_FAMILY_PATTERN = re.compile(
    r"^pdo_test_(chat_submission|selected_chat|voice_profiles|file_tool)_[0-9a-f]{32}$"
)
ROLE_PATTERN = re.compile(r"^pdo_[a-z0-9_]*test[a-z0-9_]*$")
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
MANIFEST_ROOTS = ("apps", "packages", "services", "scripts", "tests", "governance")
MANIFEST_ROOT_FILES = ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", ".gitattributes")
GENERATED_TEST_INPUTS = ("packages/provider-runtime/.test-dist/pdo-provider-runtime.mjs",)
TERMINAL_STATES = {"never_created", "dropped_verified_absent"}


class ReceiptError(RuntimeError):
    pass


class RunLockBusy(ReceiptError):
    pass


class BlockedHandoff(ReceiptError):
    def __init__(self, reason: str, name: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.name = name


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _write_json_atomic(path: Path, payload: dict) -> None:
    _write_bytes_atomic(path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))


@contextmanager
def _file_mutex(path: Path, *, blocking: bool = True, timeout: float = 30.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if not blocking:
                        raise RunLockBusy("lock is held") from exc
                    if time.monotonic() >= deadline:
                        raise ReceiptError("timed out waiting for receipt lock") from exc
                    time.sleep(0.02)
            try:
                yield
            finally:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            if blocking:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            else:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise RunLockBusy("lock is held") from exc
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


class LiveRunLock:
    """Exclusive live-run/recovery lock. The PowerShell runner holds the same file with FileShare.None."""

    def __init__(self, run_dir: Path):
        self.path = Path(run_dir) / LIVE_LOCK_NAME
        self._handle = None

    def acquire(self, *, blocking: bool = False, timeout: float = 0.0) -> None:
        if self._handle is not None:
            return
        try:
            handle = open(self.path, "a+b")
        except PermissionError as exc:
            raise RunLockBusy("live run lock held by another process") from exc
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                deadline = time.monotonic() + timeout
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if not blocking or time.monotonic() >= deadline:
                            raise RunLockBusy("live run lock held by another process") from exc
                        time.sleep(0.05)
            else:
                import fcntl

                if blocking:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                else:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as exc:
                        raise RunLockBusy("live run lock held by another process") from exc
            self._handle = handle
        except Exception:
            handle.close()
            raise

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def receipt_path(run_dir: Path) -> Path:
    return Path(run_dir) / RECEIPT_NAME


@contextmanager
def receipt_update_lock(run_dir: Path, *, timeout: float = 30.0):
    with _file_mutex(Path(run_dir) / UPDATE_LOCK_NAME, blocking=True, timeout=timeout):
        yield


def load_receipt(run_dir: Path) -> dict:
    path = receipt_path(run_dir)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ReceiptError(f"receipt missing or unreadable: {path.name}") from exc


def _validate_run_id(run_id: str) -> str:
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise ReceiptError("unsafe run id")
    return run_id


def _normalize_receipt_entry(entry: dict) -> dict:
    if not isinstance(entry, dict) or not entry.get("name"):
        raise ReceiptError("malformed receipt database entry")
    entry.setdefault("tag", entry.get("tag") or "")
    return entry


def mutate_receipt(run_dir: Path, mutator) -> dict:
    with receipt_update_lock(run_dir):
        receipt = load_receipt(run_dir)
        mutator(receipt)
        receipt["updated_at"] = utc_now()
        _write_json_atomic(receipt_path(run_dir), receipt)
        return receipt


def init_run(run_dir: Path, run_id: str, lane: str, selection: str = "") -> dict:
    run_dir = Path(run_dir)
    run_id = _validate_run_id(run_id)
    if lane != WINDOWS_DEV_POOLER_LANE:
        raise ReceiptError("receipt run init requires windows-dev-pooler lane")
    run_dir.mkdir(parents=True, exist_ok=True)
    with receipt_update_lock(run_dir):
        path = receipt_path(run_dir)
        if path.exists():
            existing = load_receipt(run_dir)
            if existing.get("databases"):
                raise ReceiptError("receipt already has database entries")
            return existing
        receipt = {
            "schema_version": "pdo.test-run-receipt.v1",
            "run_id": run_id,
            "lane": lane,
            "selection": selection,
            "started_at": utc_now(),
            "updated_at": utc_now(),
            "databases": {},
        }
        _write_json_atomic(path, receipt)
        return receipt


def require_run_dir() -> Path:
    raw = os.environ.get(RUN_DIR_ENV, "").strip()
    if not raw:
        raise ReceiptError(f"{RUN_DIR_ENV} is required for the windows-dev-pooler receipt lifecycle")
    run_dir = Path(raw)
    if not receipt_path(run_dir).is_file():
        raise ReceiptError("run receipt does not exist")
    return run_dir


def _run_id(receipt: dict) -> str:
    return _validate_run_id(str(receipt.get("run_id") or ""))


def expected_tag(receipt: dict) -> str:
    return f"pdo-test-run:{_run_id(receipt)}"


def register_database_intent(run_dir: Path, name: str, purpose: str = "") -> dict:
    def apply(receipt: dict):
        databases = receipt.setdefault("databases", {})
        if name in databases and databases[name].get("state") not in TERMINAL_STATES:
            raise ReceiptError(f"database already active in this receipt: {name}")
        if name in databases and databases[name].get("state") in TERMINAL_STATES:
            raise ReceiptError(f"database name already used in this receipt: {name}")
        databases[name] = {
            "name": name,
            "purpose": purpose,
            "state": "creating",
            "tag": expected_tag(receipt),
            "created_requested_at": utc_now(),
        }
    return mutate_receipt(run_dir, apply)["databases"][name]


def mark_database(run_dir: Path, name: str, state: str, **fields) -> dict:
    def apply(receipt: dict):
        databases = receipt.setdefault("databases", {})
        if name not in databases:
            raise ReceiptError(f"database not present in run receipt: {name}")
        entry = _normalize_receipt_entry(databases[name])
        entry["state"] = state
        entry["state_updated_at"] = utc_now()
        entry.update(fields)
    mutate_receipt(run_dir, apply)
    return get_database_entry(run_dir, name)


def get_database_entry(run_dir: Path, name: str) -> dict:
    with receipt_update_lock(run_dir):
        receipt = load_receipt(run_dir)
        entry = receipt.get("databases", {}).get(name)
        if entry is None:
            raise ReceiptError(f"database is not in this run receipt: {name}")
        return dict(_normalize_receipt_entry(entry))

def list_receipt_databases(run_dir: Path) -> dict:
    with receipt_update_lock(run_dir):
        receipt = load_receipt(run_dir)
        return {name: dict(entry) for name, entry in receipt.get("databases", {}).items()}


def nonterminal_databases(run_dir: Path) -> dict:
    return {
        name: entry for name, entry in list_receipt_databases(run_dir).items()
        if entry.get("state") not in TERMINAL_STATES
    }


# ---------------- Tasker role custody in one subordinate atomic file ----------------

def role_state_path(run_dir: Path) -> Path:
    return Path(run_dir) / ROLE_STATE_NAME


def tasker_role_specs(database_name: str) -> list[dict]:
    match = re.fullmatch(r"pdo_test_tasker_\d{14}_([a-f0-9]{12})", database_name or "")
    if not match:
        raise ReceiptError("Tasker role state requires the exact disposable Tasker database name")
    suffix = match.group(1)
    return [
        {"name": f"pdo_tasker_migrate_{suffix}", "kind": "migration"},
        {"name": f"pdo_tasker_runtime_{suffix}", "kind": "runtime"},
    ]


def _sanitize_role_metadata(value):
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, dict):
        return {str(key): _sanitize_role_metadata(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_role_metadata(item) for item in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_sensitive_text(str(value))


def _validate_role_state_document(state: dict) -> None:
    if not isinstance(state, dict) or state.get("schema_version") != ROLE_STATE_SCHEMA:
        raise ReceiptError("role state schema is invalid")
    for field in ("run_id", "lane", "selection", "database_name", "purpose", "expected_tag"):
        if not isinstance(state.get(field), str):
            raise ReceiptError("role state stable identity is incomplete")
    roles = state.get("roles")
    if not isinstance(roles, dict):
        raise ReceiptError("role state roles map is invalid")
    for name, entry in roles.items():
        if not isinstance(entry, dict) or entry.get("name") != name:
            raise ReceiptError("role state role entry is malformed")
        if not re.fullmatch(r"^pdo_tasker_(migrate|runtime)_[a-f0-9]{12}$", name):
            raise ReceiptError("role state role name is invalid")
        kind = entry.get("kind")
        if kind not in {"migration", "runtime"}:
            raise ReceiptError("role state role kind is invalid")
        expected_kind = "migration" if name.startswith("pdo_tasker_migrate_") else "runtime"
        if kind != expected_kind:
            raise ReceiptError("role state role kind does not match its name")
        if entry.get("state") not in ROLE_STATES:
            raise ReceiptError("role state contains an unsupported role state")
        if entry.get("database_name") != state["database_name"] or entry.get("owner_run_id") != state["run_id"]:
            raise ReceiptError("role state entry identity does not match its header")


def load_role_state(run_dir: Path) -> dict:
    path = role_state_path(run_dir)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ReceiptError(f"role state missing or unreadable: {path.name}") from exc
    _validate_role_state_document(state)
    return state


def validate_role_state_identity(role_state: dict, receipt: dict) -> dict:
    """Compare only stable identity fields; never compare raw DB state or digest."""
    _validate_role_state_document(role_state)
    database_name = role_state["database_name"]
    if role_state["run_id"] != receipt.get("run_id") or role_state["lane"] != receipt.get("lane"):
        raise ReceiptError("role state run identity does not match the receipt")
    if role_state["selection"] != receipt.get("selection", ""):
        raise ReceiptError("role state selection does not match the receipt")
    entry = receipt.get("databases", {}).get(database_name)
    if not isinstance(entry, dict):
        raise ReceiptError("role state database is absent from the fresh receipt")
    if entry.get("purpose") != role_state["purpose"]:
        raise ReceiptError("role state database purpose does not match the receipt")
    expected = expected_tag(receipt)
    if role_state["expected_tag"] != expected or entry.get("tag") != expected:
        raise ReceiptError("role state ownership tag does not match the receipt")
    for role in role_state["roles"].values():
        if role.get("database_name") != database_name or role.get("owner_run_id") != role_state["run_id"]:
            raise ReceiptError("role state entry identity does not match the database")
        if role.get("owner_tag") != f"{expected}:role:{role.get('kind')}":
            raise ReceiptError("role state ownership tag is invalid")
    return {
        "run_id": role_state["run_id"],
        "lane": role_state["lane"],
        "selection": role_state["selection"],
        "database_name": database_name,
        "purpose": role_state["purpose"],
        "expected_tag": expected,
    }


def _copy_role_safe_fields(entry: dict, fields: dict) -> None:
    for key, value in fields.items():
        if key not in ROLE_SAFE_FIELDS:
            raise ReceiptError(f"unsupported role state field: {key}")
        entry[key] = _sanitize_role_metadata(value)


def init_role_state(
    run_dir: Path,
    database_name: str,
    *,
    purpose: str = "tasker",
    roles: list[dict] | None = None,
    initial_absence_verified_at: str | None = None,
    diagnostic_initial_database_snapshot: dict | None = None,
) -> dict:
    run_dir = Path(run_dir)
    with receipt_update_lock(run_dir):
        receipt = load_receipt(run_dir)
        if receipt.get("lane") != WINDOWS_DEV_POOLER_LANE:
            raise ReceiptError("role state requires the windows-dev-pooler receipt lane")
        entry = receipt.get("databases", {}).get(database_name)
        if not isinstance(entry, dict):
            raise ReceiptError("role state database entry is missing from the receipt")
        if entry.get("state") != "tagged":
            raise ReceiptError("role state requires the live tagged nonterminal database entry")
        if entry.get("purpose") != purpose:
            raise ReceiptError("role state database purpose does not match the receipt entry")
        expected = expected_tag(receipt)
        if entry.get("tag") != expected:
            raise ReceiptError("role state database ownership tag does not match")
        path = role_state_path(run_dir)
        if path.exists():
            raise ReceiptError("role state already exists")
        specs = roles if roles is not None else tasker_role_specs(database_name)
        roles_doc = {}
        for spec in specs:
            name = str(spec.get("name") or "")
            kind = str(spec.get("kind") or "")
            match = re.fullmatch(r"^pdo_tasker_(migrate|runtime)_[a-f0-9]{12}$", name)
            expected_kind = "migration" if match and match.group(1) == "migrate" else "runtime"
            if not match or kind != expected_kind:
                raise ReceiptError("role state role specification is invalid")
            role_state = str(spec.get("state") or "intent")
            if role_state not in ROLE_STATES:
                raise ReceiptError("role state initial state is invalid")
            role_entry = {
                "name": name,
                "kind": kind,
                "database_name": database_name,
                "project_ref": WINDOWS_DEV_PROJECT_REF,
                "owner_run_id": receipt["run_id"],
                "owner_tag": f"{expected}:role:{kind}",
                "state": role_state,
                "state_updated_at": utc_now(),
                "initial_absence_verified_at": spec.get("initial_absence_verified_at", initial_absence_verified_at),
                "initial_absence_verified": spec.get("initial_absence_verified"),
                "present_verified_at": None,
                "dropped_verified_absent_at": None,
            }
            for key in ROLE_SAFE_FIELDS:
                if key in spec and (key not in role_entry or key == "initial_absence_verified_at"):
                    role_entry[key] = _sanitize_role_metadata(spec[key])
            roles_doc[name] = role_entry
        state = {
            "schema_version": ROLE_STATE_SCHEMA,
            "run_id": receipt["run_id"],
            "lane": receipt["lane"],
            "selection": receipt.get("selection", ""),
            "database_name": database_name,
            "purpose": purpose,
            "expected_tag": expected,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "roles": roles_doc,
        }
        if diagnostic_initial_database_snapshot is not None:
            state["diagnostic_initial_database_snapshot"] = _sanitize_role_metadata(
                diagnostic_initial_database_snapshot
            )
        _validate_role_state_document(state)
        _write_json_atomic(path, state)
        return state


def mutate_role_state(run_dir: Path, mutator) -> dict:
    with receipt_update_lock(run_dir):
        state = load_role_state(run_dir)
        mutator(state)
        state["updated_at"] = utc_now()
        _validate_role_state_document(state)
        _write_json_atomic(role_state_path(run_dir), state)
        return state


def set_role_state(run_dir: Path, role_name: str, state: str, **fields) -> dict:
    if state not in ROLE_STATES:
        raise ReceiptError("unsupported role state")
    def apply(document: dict):
        roles = document.get("roles", {})
        if role_name not in roles:
            raise ReceiptError("role is not present in this role-state file")
        entry = roles[role_name]
        entry["state"] = state
        entry["state_updated_at"] = utc_now()
        _copy_role_safe_fields(entry, fields)
        if state == "present_verified" and not entry.get("present_verified_at"):
            entry["present_verified_at"] = utc_now()
        if state == "dropped_verified_absent":
            entry["dropped_verified_absent_at"] = utc_now()
    document = mutate_role_state(run_dir, apply)
    return dict(document["roles"][role_name])


def verify_role_state(run_dir: Path) -> dict:
    state = load_role_state(run_dir)
    roles = {name: dict(entry) for name, entry in state["roles"].items()}
    pending = {
        name: entry.get("state")
        for name, entry in roles.items()
        if entry.get("state") not in ROLE_TERMINAL_STATES
    }
    return {
        "schema_version": state["schema_version"],
        "run_id": state["run_id"],
        "lane": state["lane"],
        "selection": state["selection"],
        "database_name": state["database_name"],
        "purpose": state["purpose"],
        "roles": roles,
        "pending": pending,
        "terminal": not pending,
        "role_terminal": not pending,
    }


def role_state_terminal_binding(
    run_dir: Path,
    *,
    database_receipt_digest: str | None = None,
) -> dict:
    run_dir = Path(run_dir)
    state = load_role_state(run_dir)
    receipt = load_receipt(run_dir)
    identity = validate_role_state_identity(state, receipt)
    roles_terminal = all(
        entry.get("state") in ROLE_TERMINAL_STATES for entry in state["roles"].values()
    )
    entry = receipt.get("databases", {}).get(state["database_name"], {})
    database_terminal = entry.get("state") in TERMINAL_STATES
    receipt_bytes = receipt_path(run_dir).read_bytes()
    actual_receipt_digest = hashlib.sha256(receipt_bytes).hexdigest()
    if database_receipt_digest is not None and database_receipt_digest != actual_receipt_digest:
        raise ReceiptError("database receipt digest does not match the fresh receipt")
    role_state_bytes = role_state_path(run_dir).read_bytes()
    role_state_digest = hashlib.sha256(role_state_bytes).hexdigest()
    terminal_digest = None
    if roles_terminal and database_terminal:
        terminal_digest = hashlib.sha256(
            ROLE_STATE_TERMINAL_DOMAIN
            + role_state_bytes
            + b"\0"
            + actual_receipt_digest.encode("ascii")
        ).hexdigest()
    return {
        "schema_version": state["schema_version"],
        "identity": identity,
        "roles_terminal": roles_terminal,
        "database_terminal": database_terminal,
        "database_state": entry.get("state"),
        "role_state_path": str(role_state_path(run_dir)),
        "role_state_sha256": role_state_digest,
        "database_receipt_sha256": actual_receipt_digest,
        "terminal_digest": terminal_digest,
        "pending_roles": {
            name: role.get("state")
            for name, role in state["roles"].items()
            if role.get("state") not in ROLE_TERMINAL_STATES
        },
    }


# ---------------- pinned CA and derived Dev URL ----------------

def certificate_der_sha256(pem: str) -> str:
    try:
        der = ssl.PEM_cert_to_DER_cert(pem)
    except Exception as exc:
        raise ReceiptError("CA material is not a PEM certificate") from exc
    return hashlib.sha256(der).hexdigest()


def validate_ca_file(path: Path) -> Path:
    path = Path(path)
    try:
        pem = path.read_text(encoding="ascii")
    except Exception as exc:
        raise ReceiptError("pinned CA file is unavailable") from exc
    if certificate_der_sha256(pem) != SUPABASE_CA_FINGERPRINT:
        raise ReceiptError("CA certificate does not match the pinned Supabase Root 2021 fingerprint")
    return path


def ensure_pinned_ca(run_dir: Path, *, urlopen_impl=None) -> Path:
    run_dir = Path(run_dir)
    path = run_dir / CA_NAME
    if path.exists():
        return validate_ca_file(path)
    if urlopen_impl is None:
        from urllib.request import urlopen as urlopen_impl
    with urlopen_impl(SUPABASE_CA_URL, timeout=15) as response:
        pem = response.read(16_384).decode("ascii")
    if certificate_der_sha256(pem) != SUPABASE_CA_FINGERPRINT:
        raise ReceiptError("downloaded Supabase database CA did not match the pinned certificate")
    _write_bytes_atomic(path, pem.encode("ascii"))
    return validate_ca_file(path)


def _single_query(parsed) -> dict:
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if any(not value for _key, value in pairs):
        raise ReceiptError("database URL has an empty query value")
    keys = [key for key, _value in pairs]
    if len(keys) != len(set(keys)):
        raise ReceiptError("database URL has duplicate query keys")
    return dict(pairs)


def validate_windows_dev_pooler_admin_url(raw: str) -> str:
    parsed = urlparse(raw.strip())
    if parsed.scheme.lower() not in {"postgresql", "postgresql+psycopg2"}:
        raise ReceiptError("lane URL must be a PostgreSQL URL")
    if (parsed.hostname or "").lower() != WINDOWS_DEV_POOLER_HOST or parsed.port != 5432:
        raise ReceiptError("lane URL must target the approved PDO Dev session pooler")
    if parsed.fragment:
        raise ReceiptError("lane URL must not contain a fragment")
    if not parsed.password:
        raise ReceiptError("lane URL credential is incomplete")
    username = parsed.username or ""
    parts = username.split(".")
    if len(parts) != 2 or not ROLE_PATTERN.fullmatch(parts[0]) or parts[1] != WINDOWS_DEV_PROJECT_REF:
        raise ReceiptError("lane URL must use the scoped test role on the approved PDO Dev project")
    database_name = parsed.path.lstrip("/")
    if database_name not in {"postgres", "pdo_test"}:
        raise ReceiptError("lane admin URL must target a canonical base database")
    query = _single_query(parsed)
    if set(query) != {"sslmode", "sslrootcert", "channel_binding"}:
        raise ReceiptError("lane URL must bind exactly the approved TLS parameters")
    if query.get("sslmode") != "verify-full" or query.get("channel_binding") != "prefer":
        raise ReceiptError("lane URL must use verify-full TLS with channel_binding=prefer")
    ca_path = Path(query.get("sslrootcert", ""))
    validate_ca_file(ca_path)
    if os.environ.get(RUN_DIR_ENV, "").strip():
        try:
            expected_ca = (Path(os.environ[RUN_DIR_ENV]) / CA_NAME).resolve()
        except Exception:
            expected_ca = None
        if expected_ca is not None and ca_path.resolve() != expected_ca:
            raise ReceiptError("lane URL CA path must be this run's verified pinned CA")
    return parsed.geturl()


def validate_windows_dev_pooler_test_url(raw: str, *, run_dir: Path | None = None) -> str:
    parsed = urlparse(raw.strip())
    if parsed.scheme.lower() not in {"postgresql", "postgresql+psycopg2"}:
        raise ReceiptError("lane test URL must be a PostgreSQL URL")
    if (parsed.hostname or "").lower() != WINDOWS_DEV_POOLER_HOST or parsed.port != 5432:
        raise ReceiptError("lane test URL must target the approved PDO Dev session pooler")
    if parsed.fragment or not parsed.password:
        raise ReceiptError("lane test URL credential or fragment is invalid")
    username = parsed.username or ""
    parts = username.split(".")
    if len(parts) != 2 or not ROLE_PATTERN.fullmatch(parts[0]) or parts[1] != WINDOWS_DEV_PROJECT_REF:
        raise ReceiptError("lane test URL must use the scoped test role on the approved PDO Dev project")
    database_name = parsed.path.lstrip("/")
    if database_name in PROTECTED_DATABASE_NAMES or not TEST_DATABASE_NAME_PATTERN.fullmatch(database_name):
        raise ReceiptError("lane test URL must target a disposable pdo_test_* database")
    query = _single_query(parsed)
    if set(query) != {"sslmode", "sslrootcert", "channel_binding"}:
        raise ReceiptError("lane test URL must bind exactly the approved TLS parameters")
    if query.get("sslmode") != "verify-full" or query.get("channel_binding") != "prefer":
        raise ReceiptError("lane test URL must use verify-full TLS with channel_binding=prefer")
    validate_ca_file(Path(query.get("sslrootcert", "")))
    expected_run_dir = run_dir
    if expected_run_dir is None and os.environ.get(RUN_DIR_ENV, "").strip():
        expected_run_dir = Path(os.environ[RUN_DIR_ENV])
    if expected_run_dir is not None:
        expected_ca = (Path(expected_run_dir) / CA_NAME).resolve()
        if Path(query.get("sslrootcert", "")).resolve() != expected_ca:
            raise ReceiptError("lane test URL CA path must be this run's verified pinned CA")
    return parsed.geturl()


def _parse_add_agent_url(database_url: str):
    if not isinstance(database_url, str) or not database_url.strip():
        raise ReceiptError("Add Agent target URL is required")
    try:
        parsed = urlparse(database_url.strip())
        _ = parsed.hostname
        _ = parsed.port
        return parsed
    except Exception:
        raise ReceiptError("Add Agent target URL is malformed") from None


def validate_add_agent_target(database_url: str, *, fixture_mode: bool = False) -> dict:
    """Read-only Add Agent target validation; never opens a connection or SQL."""
    lane = (os.environ.get(LANE_ENV, "") or "").strip().lower()
    if lane not in ("", "direct", WINDOWS_DEV_POOLER_LANE):
        raise ReceiptError("unsupported Add Agent database lane")
    parsed = _parse_add_agent_url(database_url)
    if fixture_mode:
        if os.environ.get("PDO_ADD_AGENT_QA_MODE") != "fixture":
            raise ReceiptError("fixture target validation requires fixture QA mode")
        if os.environ.get("PDO_E2E_REAL_PROVIDER") != "0":
            raise ReceiptError("fixture target validation requires the real provider disabled")
    if lane == WINDOWS_DEV_POOLER_LANE:
        try:
            run_dir_raw = os.environ.get(RUN_DIR_ENV, "").strip()
            if not run_dir_raw:
                raise ReceiptError("pooler target validation requires a run receipt directory")
            run_dir = Path(run_dir_raw)
            receipt = load_receipt(run_dir)
            run_id = os.environ.get(RUN_ID_ENV, "").strip()
            if not run_id or run_id != str(receipt.get("run_id") or ""):
                raise ReceiptError("pooler target run identity does not match the receipt")
            if receipt.get("lane") != WINDOWS_DEV_POOLER_LANE:
                raise ReceiptError("pooler target receipt lane is invalid")
            add_agent_entries = [
                (name, entry) for name, entry in receipt.get("databases", {}).items()
                if isinstance(entry, dict) and entry.get("purpose") == ADD_AGENT_PURPOSE
            ]
            if len(add_agent_entries) != 1:
                raise ReceiptError("pooler target requires exactly one Add Agent receipt entry")
            name, entry = add_agent_entries[0]
            if entry.get("state") != "tagged" or entry.get("tag") != expected_tag(receipt):
                raise ReceiptError("pooler target receipt entry is not the active owned tagged entry")
            pattern = ADD_AGENT_FIXTURE_DATABASE_PATTERN if fixture_mode else ADD_AGENT_DATABASE_PATTERN
            if not pattern.fullmatch(name):
                raise ReceiptError("pooler target database name is not an Add Agent disposable name")
            if parsed.path != f"/{name}":
                raise ReceiptError("pooler target URL path does not match the exact receipt database")
            validate_windows_dev_pooler_test_url(database_url, run_dir=run_dir)
        except ReceiptError:
            raise
        except Exception:
            raise ReceiptError("Add Agent target URL is malformed") from None
        return {"lane": WINDOWS_DEV_POOLER_LANE, "database_name": name, "mode": "fixture" if fixture_mode else "verify"}
    # Preserve the historical direct guards exactly: host plus corresponding prefix
    # (and fixture-mode flags above); do not narrow with scheme/name-length/regex checks.
    if (parsed.hostname or "").lower() != ADD_AGENT_DIRECT_HOST:
        raise ReceiptError("Add Agent target must use the approved direct Dev host or pooler lane")
    prefix = ADD_AGENT_FIXTURE_PREFIX if fixture_mode else ADD_AGENT_NORMAL_PREFIX
    if not parsed.path.startswith(prefix):
        raise ReceiptError("Add Agent target database path is not an approved disposable database")
    return {"lane": "direct", "database_name": parsed.path.lstrip("/"), "mode": "fixture" if fixture_mode else "verify"}


def derive_pooler_admin_url(direct_admin_url: str, ca_path: Path) -> str:
    raw = direct_admin_url.strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"postgresql", "postgresql+psycopg2"}:
        raise ReceiptError("existing Dev input must be a PostgreSQL URL")
    if parsed.port not in (None, 5432):
        raise ReceiptError("existing Dev input port is not supported")
    host_match = re.fullmatch(r"db\.([a-z0-9]{20})\.supabase\.co", (parsed.hostname or "").lower())
    if not host_match or host_match.group(1) != WINDOWS_DEV_PROJECT_REF:
        raise ReceiptError("existing Dev input does not target the approved PDO Dev project")
    if parsed.fragment:
        raise ReceiptError("existing Dev input must not contain a fragment")
    if parsed.path.lstrip("/") not in {"postgres", "pdo_test"}:
        raise ReceiptError("existing Dev input must target a canonical base database")
    if not parsed.password:
        raise ReceiptError("existing Dev input credential is incomplete")
    username = parsed.username or ""
    if "." in username or not ROLE_PATTERN.fullmatch(username):
        raise ReceiptError("existing Dev input must use the scoped test role")
    direct_query = _single_query(parsed)
    if any(key in direct_query for key in ("host", "port", "dbname", "service", "passfile")):
        raise ReceiptError("existing Dev input contains forbidden connection overrides")
    if "sslmode" not in direct_query or "channel_binding" not in direct_query:
        raise ReceiptError("existing Dev input lacks required direct TLS parameters")
    userinfo, separator, _hostport = parsed.netloc.rpartition("@")
    if not separator:
        raise ReceiptError("existing Dev input credential is malformed")
    _raw_user, colon, raw_password = userinfo.partition(":")
    if not colon or not raw_password:
        raise ReceiptError("existing Dev input credential is malformed")
    derived_userinfo = f"{username}.{WINDOWS_DEV_PROJECT_REF}:{raw_password}"
    ca_text = str(ca_path)
    query = (
        "sslmode=verify-full"
        f"&sslrootcert={ca_text}"
        "&channel_binding=prefer"
    )
    derived = urlunsplit((
        "postgresql",
        f"{derived_userinfo}@{WINDOWS_DEV_POOLER_HOST}:5432",
        "/postgres",
        query,
        "",
    ))
    return validate_windows_dev_pooler_admin_url(derived)


def resolve_lane_admin_url(raw_admin_url: str, run_dir: Path) -> str:
    ca_path = ensure_pinned_ca(run_dir)
    parsed = urlparse(raw_admin_url.strip())
    if (parsed.hostname or "").lower() == WINDOWS_DEV_POOLER_HOST:
        return validate_windows_dev_pooler_admin_url(raw_admin_url)
    return derive_pooler_admin_url(raw_admin_url, ca_path)


# ---------------- database lifecycle (windows-dev-pooler lane only) ----------------

def _validate_receipt_database_name(name: str) -> str:
    if name in PROTECTED_DATABASE_NAMES or not TEST_DATABASE_NAME_PATTERN.fullmatch(name):
        raise ReceiptError("refusing unsafe disposable database name")
    return name


def _database_row(connection, name: str):
    from sqlalchemy import text

    return connection.execute(
        text(
            "SELECT pg_get_userbyid(datdba) AS owner, "
            "shobj_description(oid, 'pg_database') AS tag "
            "FROM pg_database WHERE datname = :name"
        ),
        {"name": name},
    ).mappings().first()


def _drop_with_retry(connection, quoted_name: str, *, attempts: int = 5) -> bool:
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    for attempt in range(1, attempts + 1):
        try:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": quoted_name.strip('"')},
            )
            connection.execute(text(f"DROP DATABASE IF EXISTS {quoted_name} WITH (FORCE)"))
            return True
        except SQLAlchemyError:
            if attempt >= attempts:
                raise
            time.sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))
    return False


def _engine(admin_url: str):
    from sqlalchemy import create_engine

    return create_engine(
        admin_url,
        isolation_level="AUTOCOMMIT",
        future=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 10},
    )


def create_lane_database(base_url: str, database_name: str, *, purpose: str = "") -> None:
    from sqlalchemy import text

    run_dir = require_run_dir()
    name = _validate_receipt_database_name(database_name)
    admin_url = resolve_lane_admin_url(base_url, run_dir)
    receipt = load_receipt(run_dir)
    register_database_intent(run_dir, name, purpose)
    engine = _engine(admin_url)
    try:
        with engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
            ).scalar()
            if exists:
                mark_database(run_dir, name, "blocked_handoff", blocked_reason="create_name_already_exists")
                raise BlockedHandoff("create_name_already_exists", name)
            quoted = connection.dialect.identifier_preparer.quote(name)
            connection.execute(text(f"CREATE DATABASE {quoted}"))
            tag = expected_tag(receipt)
            if not re.fullmatch(r"pdo-test-run:[A-Za-z0-9][A-Za-z0-9._-]{0,95}", tag):
                raise ReceiptError("unsafe database tag")
            connection.execute(text(f"COMMENT ON DATABASE {quoted} IS '{tag}'"))
        mark_database(run_dir, name, "tagged", tag=expected_tag(receipt), tagged_at=utc_now())
    finally:
        engine.dispose()


def _assert_owned(entry: dict, owner: str, tag: str | None, current_role: str, run_tag: str) -> None:
    if owner != current_role:
        raise BlockedHandoff("owner_mismatch", entry["name"])
    if tag is None:
        raise BlockedHandoff("ambiguous_untagged_post_create", entry["name"])
    if tag != run_tag or entry.get("tag") != run_tag:
        raise BlockedHandoff("foreign_tag", entry["name"])


def drop_lane_database(base_url: str, database_name: str) -> str:
    from sqlalchemy import text

    run_dir = require_run_dir()
    name = _validate_receipt_database_name(database_name)
    entry = get_database_entry(run_dir, name)
    receipt = load_receipt(run_dir)
    run_tag = expected_tag(receipt)
    admin_url = resolve_lane_admin_url(base_url, run_dir)
    engine = _engine(admin_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET lock_timeout = '10s'"))
            current_role = connection.execute(text("SELECT current_user")).scalar_one()
            row = _database_row(connection, name)
            if row is None:
                if entry.get("state") in {"tagged", "dropping", "creating"}:
                    mark_database(run_dir, name, "dropped_verified_absent", dropped_at=utc_now())
                return "absent_verified"
            _assert_owned(entry, str(row["owner"]), row["tag"], str(current_role), run_tag)
            mark_database(run_dir, name, "dropping", dropping_at=utc_now())
            quoted = connection.dialect.identifier_preparer.quote(name)
            _drop_with_retry(connection, quoted)
            still = connection.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = :name)"), {"name": name}
            ).scalar()
            if still:
                mark_database(run_dir, name, "blocked_handoff", blocked_reason="drop_retry_exhausted")
                raise BlockedHandoff("drop_retry_exhausted", name)
            mark_database(run_dir, name, "dropped_verified_absent", dropped_at=utc_now())
            return "dropped_verified_absent"
    except BlockedHandoff as exc:
        try:
            mark_database(run_dir, name, "blocked_handoff", blocked_reason=exc.reason)
        except ReceiptError:
            pass
        raise
    finally:
        engine.dispose()


def verify_run_receipt(run_dir: Path) -> dict:
    entries = list_receipt_databases(run_dir)
    pending = {name: entry.get("state") for name, entry in entries.items() if entry.get("state") not in TERMINAL_STATES}
    receipt = load_receipt(run_dir)
    return {
        "run_id": receipt.get("run_id"),
        "databases": entries,
        "pending": pending,
        "terminal": not pending,
    }


def recover_receipt(receipt_file: Path) -> tuple[int, dict]:
    receipt_file = Path(receipt_file)
    run_dir = receipt_file.parent
    if receipt_file.name != RECEIPT_NAME:
        return 1, {"status": "refused", "reason": "receipt_path_must_name_receipt.json"}
    lock = LiveRunLock(run_dir)
    try:
        lock.acquire(blocking=False)
    except RunLockBusy:
        return 1, {"status": "blocked_handoff", "reason": "active_run_lock_held", "databases": []}
    try:
        receipt = load_receipt(run_dir)
        try:
            admin_url = resolve_lane_admin_url(os.environ.get(ADMIN_URL_ENV, ""), run_dir)
        except Exception as exc:
            return 1, {"status": "refused", "reason": "invalid_lane_input", "error_type": type(exc).__name__}
        summary = []
        failed = False
        engine = _engine(admin_url)
        try:
            with engine.connect() as connection:
                current_role = connection.execute(text_select_current_user()).scalar_one()
                for name, raw_entry in sorted(receipt.get("databases", {}).items()):
                    try:
                        safe_name = _validate_receipt_database_name(name)
                    except ReceiptError:
                        summary.append({"name": name, "status": "blocked_handoff", "reason": "unsafe_receipt_name"})
                        failed = True
                        continue
                    entry = dict(raw_entry)
                    state = entry.get("state")
                    if state in TERMINAL_STATES:
                        summary.append({"name": safe_name, "status": "terminal", "state": state})
                        continue
                    row = _database_row(connection, safe_name)
                    if row is None:
                        if state == "creating":
                            target_state = "never_created"
                        elif state in {"tagged", "dropping"}:
                            target_state = "dropped_verified_absent"
                        else:
                            target_state = "dropped_verified_absent"
                        mark_database(run_dir, safe_name, target_state, dropped_at=utc_now())
                        summary.append({"name": safe_name, "status": "terminal", "state": target_state})
                        continue
                    try:
                        _assert_owned(entry, str(row["owner"]), row["tag"], str(current_role), expected_tag(receipt))
                        mark_database(run_dir, safe_name, "dropping", dropping_at=utc_now())
                        quoted = connection.dialect.identifier_preparer.quote(safe_name)
                        _drop_with_retry(connection, quoted)
                        still = connection.execute(
                            text_exists_database(), {"name": safe_name}
                        ).scalar()
                        if still:
                            raise BlockedHandoff("drop_retry_exhausted", safe_name)
                        mark_database(run_dir, safe_name, "dropped_verified_absent", dropped_at=utc_now())
                        summary.append({"name": safe_name, "status": "terminal", "state": "dropped_verified_absent"})
                    except BlockedHandoff as exc:
                        mark_database(run_dir, safe_name, "blocked_handoff", blocked_reason=exc.reason)
                        summary.append({"name": safe_name, "status": "blocked_handoff", "reason": exc.reason})
                        failed = True
                    except Exception as exc:
                        failed = True
                        summary.append({"name": safe_name, "status": "blocked_handoff", "reason": f"cleanup_error:{type(exc).__name__}"})
        finally:
            engine.dispose()
        return (1 if failed else 0), {
            "status": "blocked_handoff" if failed else "terminal",
            "run_id": receipt.get("run_id"),
            "databases": summary,
        }
    except Exception as exc:
        return 1, {"status": "refused", "reason": "recovery_error", "error_type": type(exc).__name__}
    finally:
        lock.release()


def text_select_current_user():
    from sqlalchemy import text

    return text("SELECT current_user")


def text_exists_database():
    from sqlalchemy import text

    return text("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = :name)")


def validate_lane_input() -> dict:
    out = {}
    try:
        raw = os.environ.get(ADMIN_URL_ENV, "").strip()
        out["admin_input_present"] = bool(raw)
        parsed = urlparse(raw) if raw else None
        if parsed is not None:
            match = re.fullmatch(r"db\.([a-z0-9]{20})\.supabase\.co", (parsed.hostname or "").lower())
            out["exact_dev_project_host"] = bool(match and match.group(1) == WINDOWS_DEV_PROJECT_REF)
            out["scoped_test_role_name"] = bool(
                parsed.username and "." not in parsed.username and ROLE_PATTERN.fullmatch(parsed.username)
            )
            out["credential_secret_present"] = bool(parsed.password)
            out["admin_db_path_canonical"] = parsed.path.lstrip("/") in {"postgres", "pdo_test"}
            out["direct_port_ok"] = parsed.port in (None, 5432)
            out["direct_admin_tls_sslmode_present"] = "sslmode" in dict(parse_qsl(parsed.query, keep_blank_values=False))
            out["direct_admin_channel_binding_present"] = "channel_binding" in dict(parse_qsl(parsed.query, keep_blank_values=False))
            dev_raw = os.environ.get("PDO_DEV_DATABASE_URL", "").strip()
            prod_raw = os.environ.get("PDO_PROD_DATABASE_URL", "").strip()
            dev_host = urlparse(dev_raw).hostname if dev_raw else None
            prod_host = urlparse(prod_raw).hostname if prod_raw else None
            out["test_host_matches_dev_host"] = bool(parsed.hostname and dev_host and parsed.hostname == dev_host)
            out["test_host_distinct_from_prod"] = bool(parsed.hostname and (not prod_host or parsed.hostname != prod_host))
            run_dir_raw = os.environ.get(RUN_DIR_ENV, "").strip()
            if run_dir_raw:
                run_dir = Path(run_dir_raw)
                run_dir.mkdir(parents=True, exist_ok=True)
                ca = ensure_pinned_ca(run_dir)
                out["ca_pinned_and_materialized"] = validate_ca_file(ca) == ca
                derived = derive_pooler_admin_url(raw, ca)
                out["in_memory_derivation_valid"] = bool(derived)
            else:
                out["ca_pinned_and_materialized"] = False
                out["in_memory_derivation_valid"] = False
    except Exception as exc:
        out["error_type"] = type(exc).__name__
    required = [
        "admin_input_present", "exact_dev_project_host", "scoped_test_role_name",
        "credential_secret_present", "admin_db_path_canonical", "direct_port_ok",
        "direct_admin_tls_sslmode_present", "direct_admin_channel_binding_present",
        "test_host_matches_dev_host", "test_host_distinct_from_prod",
        "ca_pinned_and_materialized", "in_memory_derivation_valid",
    ]
    out["all_pass"] = all(out.get(key) is True for key in required)
    return out


# ---------------- source manifest, collection and final result ----------------

def _git_executable() -> str:
    configured = os.environ.get("PDO_GIT_EXE", "").strip()
    if configured:
        return configured
    for candidate in (r"C:/Program Files/Git/cmd/git.exe", r"C:/Program Files/Git/bin/git.exe"):
        if Path(candidate).is_file():
            return candidate
    return "git"


def _git(repo_root: Path, args: list[str], *, text_output: bool = True):
    import subprocess

    result = subprocess.run(
        [_git_executable(), "-C", str(repo_root), *args],
        capture_output=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise ReceiptError(f"git {' '.join(args[:2])} failed with exit code {result.returncode}")
    return result.stdout.decode("utf-8") if text_output else result.stdout


def _hash_file(path: Path, relative_path: str | None = None) -> dict:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    canonical_path = relative_path if relative_path is not None else path.as_posix()
    return {"path": canonical_path, "size": size, "sha256": digest.hexdigest()}


def compute_lane_manifests(repo_root: Path | None = None) -> dict:
    repo_root = Path(repo_root or REPO_ROOT)
    paths = [root for root in MANIFEST_ROOTS if (repo_root / root).exists()] + list(MANIFEST_ROOT_FILES)
    raw = _git(repo_root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths], text_output=False)
    relative_paths = sorted({entry.decode("utf-8") for entry in raw.split(b"\0") if entry})
    files = []
    for rel in relative_paths:
        if rel.startswith("dod/") or "/__pycache__/" in f"/{rel}/" or rel.endswith(".pyc"):
            continue
        file_path = repo_root / rel
        if not file_path.is_file():
            continue
        files.append(_hash_file(file_path, rel))
    head = _git(repo_root, ["rev-parse", "HEAD"]).strip()
    status = _git(
        repo_root,
        ["status", "--porcelain=v1", "--untracked-files=all", "--", *paths],
    )
    full_payload = {
        "schema": "pdo.candidate-source-manifest.v1",
        "git_head": head,
        "scope_roots": list(MANIFEST_ROOTS),
        "root_files": list(MANIFEST_ROOT_FILES),
        "files": files,
    }
    full_digest = hashlib.sha256(
        json.dumps(full_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    api_files = [
        entry for entry in files
        if entry["path"].startswith("services/api/")
        or entry["path"] in {
            "package.json",
            "scripts/dev/run-api-tests-on-postgres.ps1",
            "scripts/dev/supabase-test-database.ps1",
            "scripts/dev/api-uv-env.ps1",
        }
    ]
    if not any(entry["path"].startswith("services/api/") for entry in api_files):
        raise ReceiptError("declared API evidence source scope is empty")
    api_payload = {
        "schema": "pdo.api-evidence-source-manifest.v1",
        "git_head": head,
        "files": api_files,
    }
    api_digest = hashlib.sha256(
        json.dumps(api_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    generated_entries = []
    for rel in GENERATED_TEST_INPUTS:
        generated_path = repo_root / rel
        if generated_path.is_file():
            entry = _hash_file(generated_path, rel)
            entry["present"] = True
            generated_entries.append(entry)
        else:
            generated_entries.append({"path": rel, "present": False, "size": None, "sha256": None})
    generated_payload = {
        "schema": "pdo.generated-test-inputs.v1",
        "entries": generated_entries,
    }
    generated_digest = hashlib.sha256(
        json.dumps(generated_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "api_evidence_manifest_sha256": api_digest,
        "full_candidate_manifest_sha256": full_digest,
        "generated_test_inputs_sha256": generated_digest,
        "generated_test_inputs": generated_payload,
        "git_head": head,
        "git_status_sha256": hashlib.sha256(status.encode("utf-8")).hexdigest(),
        "file_count": len(files),
        "api_file_count": len(api_files),
        "files": files,
        "api_files": api_files,
    }


def write_manifest(repo_root: Path, output_path: Path) -> dict:
    manifest = compute_lane_manifests(repo_root)
    _write_json_atomic(Path(output_path), manifest)
    return manifest


def _hash_file_bytes(path: Path) -> tuple[str, int]:
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def finalize_result(
    run_dir: Path,
    *,
    selection: str,
    pytest_started: bool,
    pytest_finished: bool,
    pytest_exit_code: int | None,
    start_manifest_path: Path,
    end_manifest_path: Path,
    junit_path: Path,
    db_receipt_finalized: bool,
    failure_stage: str = "",
) -> dict:
    run_dir = Path(run_dir)
    receipt = load_receipt(run_dir)
    start = json.loads(Path(start_manifest_path).read_text(encoding="utf-8"))
    end = json.loads(Path(end_manifest_path).read_text(encoding="utf-8"))
    collection_path = run_dir / COLLECTION_NAME
    collection = None
    if collection_path.is_file():
        try:
            collection = json.loads(collection_path.read_text(encoding="utf-8"))
        except Exception:
            collection = None
    phase = "complete" if (pytest_started and pytest_finished and pytest_exit_code is not None and Path(junit_path).is_file()) else "incomplete"
    junit_sha = junit_size = None
    expected_test_count = observed_failures = observed_errors = 0
    if Path(junit_path).is_file():
        junit_sha, junit_size = _hash_file_bytes(Path(junit_path))
        import xml.etree.ElementTree as ET

        try:
            root = ET.parse(junit_path).getroot()
            suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
            cases = [case for suite in suites for case in suite.iter("testcase")]
            expected_test_count = sum(int(suite.get("tests", "0")) for suite in suites)
            observed_failures = sum(1 for case in cases if case.find("failure") is not None)
            observed_errors = sum(1 for case in cases if case.find("error") is not None)
        except Exception:
            pass
    collection_complete = bool(
        collection is not None
        and collection.get("selection") == selection
        and collection.get("node_count") == len(collection.get("nodes", []))
        and collection.get("node_count") == expected_test_count
    )
    result = {
        "run_id": receipt.get("run_id"),
        "lane": receipt.get("lane"),
        "phase": phase,
        "selection": selection,
        "pytest_started": bool(pytest_started),
        "pytest_finished": bool(pytest_finished),
        "collection_complete": collection_complete,
        "receipt_finalized": True,
        "db_receipt_finalized": bool(db_receipt_finalized),
        "pytest_exit_code": pytest_exit_code,
        "collected_test_count": collection.get("node_count") if collection else None,
        "executed_test_count": expected_test_count if Path(junit_path).is_file() else None,
        "expected_test_count": expected_test_count if Path(junit_path).is_file() else None,
        "observed_failures": observed_failures,
        "observed_errors": observed_errors,
        "junit_sha256": junit_sha,
        "junit_size": junit_size,
        "api_evidence_manifest_sha256": start.get("api_evidence_manifest_sha256"),
        "full_candidate_manifest_sha256": start.get("full_candidate_manifest_sha256"),
        "generated_test_inputs_sha256": start.get("generated_test_inputs_sha256"),
        "start_manifest_sha256": _hash_file_bytes(Path(start_manifest_path))[0],
        "end_manifest_sha256": _hash_file_bytes(Path(end_manifest_path))[0],
        "db_receipt_sha256": None,
        "db_receipt_run_id": receipt.get("run_id"),
        "db_receipt_lane": receipt.get("lane"),
        "db_receipt_selection": receipt.get("selection"),
        "db_receipt_schema_version": receipt.get("schema_version"),
        "ready_for_classification": bool(
            phase == "complete"
            and collection_complete
            and collection.get("selected_node_count_ok", True)
            and start.get("api_evidence_manifest_sha256") == end.get("api_evidence_manifest_sha256")
            and start.get("full_candidate_manifest_sha256") == end.get("full_candidate_manifest_sha256")
            and start.get("generated_test_inputs_sha256") == end.get("generated_test_inputs_sha256")
        ),
    }
    try:
        result["db_receipt_sha256"] = _hash_file_bytes(receipt_path(run_dir))[0]
    except Exception:
        result["ready_for_classification"] = False
    if failure_stage:
        result["failure_stage"] = failure_stage
    _write_json_atomic(run_dir / RESULT_NAME, result)
    return result


_POSTGRES_URL_PATTERN = re.compile(r"postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^\s\"'<>]+", re.IGNORECASE)
_SENSITIVE_ENV_TOKENS = ("DATABASE_URL", "ADMIN_URL", "PASSWORD", "SECRET", "TOKEN", "API_KEY")


def _sensitive_values() -> list[str]:
    values: set[str] = set()
    from urllib.parse import unquote

    for name, value in os.environ.items():
        if len(value) < 8:
            continue
        upper = name.upper()
        if any(token in upper for token in _SENSITIVE_ENV_TOKENS):
            values.add(value)
            parsed = urlparse(value)
            if parsed.password:
                values.add(parsed.password)
                values.add(unquote(parsed.password))
    return sorted((value for value in values if len(value) >= 8), key=len, reverse=True)


def redact_sensitive_text(text: str, secrets: list[str] | None = None) -> str:
    if not text:
        return text
    redacted = _POSTGRES_URL_PATTERN.sub("[REDACTED_DATABASE_URL]", text)
    for secret in (secrets if secrets is not None else _sensitive_values()):
        if len(secret) >= 8:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def redact_text_file(input_path: Path, output_path: Path) -> dict:
    raw = Path(input_path).read_bytes().decode("utf-8", errors="replace")
    safe = redact_sensitive_text(raw)
    _write_bytes_atomic(Path(output_path), safe.encode("utf-8"))
    return {"status": "redacted", "bytes": len(safe.encode("utf-8"))}


def redact_stdio_base64() -> int:
    raw_b64 = sys.stdin.buffer.read()
    try:
        raw = base64.b64decode(raw_b64.strip(), validate=True)
    except Exception:
        return 2
    safe = redact_sensitive_text(raw.decode("utf-8", errors="replace"))
    sys.stdout.buffer.write(base64.b64encode(safe.encode("utf-8")))
    sys.stdout.buffer.flush()
    return 0


def _sanitize_junit_root(root: ET.Element, secrets: list[str] | None = None) -> None:
    for element in root.iter():
        for attr in ("message", "type"):
            if attr in element.attrib:
                element.attrib[attr] = redact_sensitive_text(element.attrib[attr], secrets)
        if element.text:
            element.text = redact_sensitive_text(element.text, secrets)
        if element.tail:
            element.tail = redact_sensitive_text(element.tail, secrets)


def sanitize_junit_file(junit_path: Path, secrets: list[str] | None = None) -> None:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    if root is None:
        raise ValueError("JUnit document has no root element")
    _sanitize_junit_root(root, secrets)
    tree.write(junit_path, encoding="utf-8", xml_declaration=True)


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_bytes(data)
    os.replace(temp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(text, encoding="utf-8", errors="replace")
    os.replace(temp, path)


def redact_artifacts(
    junit_path: Path,
    raw_stdout_path: Path,
    safe_stdout_path: Path,
    raw_stderr_path: Path,
    safe_stderr_path: Path,
) -> dict:
    secrets = _sensitive_values()
    raw_stdout = raw_stdout_path.read_bytes().decode("utf-8", errors="replace") if raw_stdout_path.is_file() else ""
    raw_stderr = raw_stderr_path.read_bytes().decode("utf-8", errors="replace") if raw_stderr_path.is_file() else ""
    safe_stdout = redact_sensitive_text(raw_stdout, secrets)
    safe_stderr = redact_sensitive_text(raw_stderr, secrets)
    _write_text_atomic(safe_stdout_path, safe_stdout)
    _write_text_atomic(safe_stderr_path, safe_stderr)
    summary = {
        "status": "complete",
        "junit_redacted": False,
        "junit_malformed": False,
        "stdout_bytes": len(safe_stdout.encode("utf-8")),
        "stderr_bytes": len(safe_stderr.encode("utf-8")),
        "raw_logs_removed": False,
    }
    if junit_path.is_file():
        raw_junit_bytes = junit_path.read_bytes()
        raw_junit_sha = hashlib.sha256(raw_junit_bytes).hexdigest()
        raw_junit_text = raw_junit_bytes.decode("utf-8", errors="replace")
        try:
            root = ET.fromstring(raw_junit_bytes)
        except ET.ParseError as exc:
            # Seal the interrupted path: no raw JUnit or raw logs remain, and
            # only redacted evidence plus a diagnostic receipt are retained.
            interrupted_path = junit_path.with_name(
                junit_path.stem + ".interrupted.redacted" + junit_path.suffix
            )
            redacted_interrupted = redact_sensitive_text(raw_junit_text, secrets)
            _write_text_atomic(interrupted_path, redacted_interrupted)
            junit_path.unlink()
            interruption_receipt_path = junit_path.with_name("junit-redaction-interruption.json")
            interruption = {
                "status": "interrupted_malformed_junit",
                "error_type": type(exc).__name__,
                "error_message": redact_sensitive_text(str(exc), secrets),
                "raw_junit_path": str(junit_path),
                "raw_junit_sha256": raw_junit_sha,
                "raw_junit_size": len(raw_junit_bytes),
                "junit_redacted_diagnostic_path": str(interrupted_path),
                "junit_redacted_diagnostic_sha256": _hash_file_bytes(interrupted_path)[0],
                "junit_path_removed": not junit_path.exists(),
                "raw_logs_removed": False,
                "classification_expected": "incomplete_or_NO-GO",
                "generated_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            summary.update({
                "status": "interrupted_malformed_junit",
                "junit_malformed": True,
                "junit_interrupted_redacted_path": str(interrupted_path),
                "junit_interruption_receipt_path": str(interruption_receipt_path),
                "junit_error_type": type(exc).__name__,
                "raw_junit_sha256": raw_junit_sha,
            })
            # Raw logs are removed below once the sealed redacted evidence exists.
            _write_bytes_atomic(
                interruption_receipt_path,
                (json.dumps(interruption, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )
        else:
            _sanitize_junit_root(root, secrets)
            xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            _write_bytes_atomic(junit_path, xml_bytes)
            summary["junit_redacted"] = True
    if raw_stdout_path.resolve() != safe_stdout_path.resolve() and raw_stdout_path.is_file():
        raw_stdout_path.unlink()
    if raw_stderr_path.resolve() != safe_stderr_path.resolve() and raw_stderr_path.is_file():
        raw_stderr_path.unlink()
    summary["raw_logs_removed"] = (
        not raw_stdout_path.exists() and not raw_stderr_path.exists()
    )
    if summary["status"] == "interrupted_malformed_junit":
        # Update the interruption receipt with final raw-log cleanup state.
        receipt_path = Path(summary["junit_interruption_receipt_path"])
        interruption = json.loads(receipt_path.read_text(encoding="utf-8"))
        interruption["raw_logs_removed"] = summary["raw_logs_removed"]
        _write_bytes_atomic(
            receipt_path,
            (json.dumps(interruption, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
    return summary


def _cli() -> int:
    parser = argparse.ArgumentParser(description="PDO Windows Dev test lane receipt helper")
    sub = parser.add_subparsers(dest="command", required=True)
    p_init = sub.add_parser("init")
    p_init.add_argument("--run-dir", required=True)
    p_init.add_argument("--run-id", required=True)
    p_init.add_argument("--lane", default=WINDOWS_DEV_POOLER_LANE)
    p_init.add_argument("--selection", default="")
    p_derive = sub.add_parser("derive-url")
    p_derive.add_argument("--database-name", required=True)
    p_validate = sub.add_parser("validate-lane")
    p_validate.add_argument("--run-dir", required=True)
    p_manifest = sub.add_parser("write-manifest")
    p_manifest.add_argument("--repo-root", required=True)
    p_manifest.add_argument("--output", required=True)
    p_final = sub.add_parser("finalize-result")
    p_final.add_argument("--run-dir", required=True)
    p_final.add_argument("--selection", required=True)
    p_final.add_argument("--pytest-started", required=True)
    p_final.add_argument("--pytest-finished", required=True)
    p_final.add_argument("--pytest-exit-code", required=True)
    p_final.add_argument("--start-manifest", required=True)
    p_final.add_argument("--end-manifest", required=True)
    p_final.add_argument("--junit", required=True)
    p_final.add_argument("--db-receipt-finalized", required=True)
    p_final.add_argument("--failure-stage", default="")
    p_verify = sub.add_parser("verify-run")
    p_verify.add_argument("--run-dir", required=True)
    p_verify_roles = sub.add_parser("verify-roles")
    p_verify_roles.add_argument("--run-dir", required=True)
    p_recover = sub.add_parser("recover")
    p_recover.add_argument("--receipt", required=True)
    p_redact_text = sub.add_parser("redact-text")
    p_redact_text.add_argument("--input", required=True)
    p_redact_text.add_argument("--output", required=True)
    sub.add_parser("redact-stdio")
    p_redact = sub.add_parser("redact-artifacts")
    p_redact.add_argument("--junit", required=True)
    p_redact.add_argument("--raw-stdout", required=True)
    p_redact.add_argument("--safe-stdout", required=True)
    p_redact.add_argument("--raw-stderr", required=True)
    p_redact.add_argument("--safe-stderr", required=True)
    args = parser.parse_args()

    try:
        if args.command == "init":
            receipt = init_run(Path(args.run_dir), args.run_id, args.lane, args.selection)
            print(json.dumps({"status": "initialized", "run_id": receipt["run_id"]}))
            return 0
        if args.command == "derive-url":
            run_dir = require_run_dir()
            name = _validate_receipt_database_name(args.database_name)
            admin = resolve_lane_admin_url(os.environ.get(ADMIN_URL_ENV, ""), run_dir)
            parsed = urlparse(admin)
            test_url = urlunparse(parsed._replace(path=f"/{name}"))
            validate_windows_dev_pooler_test_url(test_url)
            print(test_url)
            return 0
        if args.command == "validate-lane":
            os.environ[RUN_DIR_ENV] = str(Path(args.run_dir))
            result = validate_lane_input()
            print(json.dumps(result, sort_keys=True))
            return 0 if result.get("all_pass") else 1
        if args.command == "write-manifest":
            manifest = write_manifest(Path(args.repo_root), Path(args.output))
            print(json.dumps({
                "api_evidence_manifest_sha256": manifest["api_evidence_manifest_sha256"],
                "full_candidate_manifest_sha256": manifest["full_candidate_manifest_sha256"],
                "file_count": manifest["file_count"],
            }, sort_keys=True))
            return 0
        if args.command == "finalize-result":
            result = finalize_result(
                Path(args.run_dir),
                selection=args.selection,
                pytest_started=args.pytest_started.lower() == "true",
                pytest_finished=args.pytest_finished.lower() == "true",
                pytest_exit_code=None if args.pytest_exit_code.lower() in {"none", ""} else int(args.pytest_exit_code),
                start_manifest_path=Path(args.start_manifest),
                end_manifest_path=Path(args.end_manifest),
                junit_path=Path(args.junit),
                db_receipt_finalized=args.db_receipt_finalized.lower() == "true",
                failure_stage=args.failure_stage,
            )
            print(json.dumps({"phase": result["phase"], "ready_for_classification": result["ready_for_classification"]}))
            return 0
        if args.command == "verify-run":
            summary = verify_run_receipt(Path(args.run_dir))
            print(json.dumps(summary, sort_keys=True))
            return 0 if summary["terminal"] else 1
        if args.command == "verify-roles":
            summary = verify_role_state(Path(args.run_dir))
            print(json.dumps(summary, sort_keys=True))
            return 0 if summary["terminal"] else 1
        if args.command == "recover":
            code, summary = recover_receipt(Path(args.receipt))
            print(json.dumps(summary, sort_keys=True))
            return code
        if args.command == "redact-text":
            summary = redact_text_file(Path(args.input), Path(args.output))
            print(json.dumps(summary, sort_keys=True))
            return 0
        if args.command == "redact-stdio":
            return redact_stdio_base64()
        if args.command == "redact-artifacts":
            summary = redact_artifacts(
                Path(args.junit),
                Path(args.raw_stdout),
                Path(args.safe_stdout),
                Path(args.raw_stderr),
                Path(args.safe_stderr),
            )
            print(json.dumps(summary, sort_keys=True))
            return 0 if summary.get("status") == "complete" else 2
    except BlockedHandoff as exc:
        print(json.dumps({"status": "blocked_handoff", "reason": exc.reason, "database": exc.name}, sort_keys=True))
        return 1
    except Exception as exc:
        print(json.dumps({"status": "error", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
