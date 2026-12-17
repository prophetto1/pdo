"""Verification-only read-only PDO Dev database probe.

This module is entered from ``app.cli`` only when the isolated verification
receipt environment variable is present. It must never configure the product
application, start workers/listeners/migrations/recovery, or write to the
database. It validates the already-derived Dev verify-full pooler URL, opens
the existing SQLAlchemy/psycopg2 engine path with layered read-only guards,
runs the existing read-only application query and the real ``/healthz``
handler in-process, and writes one scrubbed atomic JSON receipt.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import unquote, unquote_plus, urlsplit

ENV_VAR = "PDO_DEV_DATABASE_READONLY_VERIFY_FILE"
PDO_DEV_DATABASE_MODE_ENV = "PDO_DATABASE_MODE"
PDO_DEV_DATABASE_URL_ENV = "PDO_DATABASE_URL"

PROJECT_REF = "sziabjtbrpduyuydcfog"
EXPECTED_ROLE = "pdo_dev_app"
EXPECTED_QUALIFIED_ROLE = f"{EXPECTED_ROLE}.{PROJECT_REF}"
EXPECTED_DATABASE = "postgres"
EXPECTED_POOLER_HOST = "aws-1-ca-central-1.pooler.supabase.com"
EXPECTED_POOLER_PORT = 5432
EXPECTED_SERVICE = "pdo-api"

PINNED_SUPABASE_CA_FILE_SHA256 = (
    "1dcaafbf6fda7f21e34ff35825c1a1354408ea11e5839157e690af851c73453a"
)
PINNED_SUPABASE_CA_FINGERPRINT256 = (
    "807025ad50d4ed219d2c9c7d299c004f824eb00cf7f65afef607d07b72e6cafa"
)

FAILURE_CLASSES = (
    "invalid_request",
    "target_rejected",
    "tls_rejected",
    "database_unavailable",
    "read_only_guard_failed",
    "identity_mismatch",
    "query_failed",
    "readiness_failed",
    "unexpected_failure",
)
_FAILURE_CLASS_SET = frozenset(FAILURE_CLASSES)

SUCCESS_RECEIPT_KEYS = frozenset(
    {
        "ok",
        "failure_class",
        "client_ssl_in_use",
        "current_user",
        "session_user",
        "database",
        "transaction_read_only",
        "application_query",
        "health",
    }
)
FAILURE_RECEIPT_KEYS = frozenset({"ok", "failure_class"})
HEALTH_FIELDS = ("status", "ok", "service", "database_ready", "database_mode")

_FORBIDDEN_ENV_EXACT = frozenset(
    {
        "PDO_DEV_DATABASE_URL",
        "PDO_DEV_DATABASE_SOURCE",
        "PDO_DEV_DATABASE_IDENTITY_VERIFY_FILE",
        "PDO_MIGRATION_DATABASE_URL",
        "PDO_PROD_DATABASE_URL",
        "PDO_TEST_DATABASE_URL",
        "PDO_TEST_DATABASE_ADMIN_URL",
        "SUPABASE_ACCESS_TOKEN",
        "SUPABASE_SERVICE_ROLE_KEY",
        "PGPASSWORD",
        "PGPASSFILE",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGSSLROOTCERT",
        "PGSSLMODE",
        "PGCHANNELBINDING",
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGOPTIONS",
    }
)
_FORBIDDEN_ENV_PREFIXES = ("INFISICAL_", "PDO_DEV_INFISICAL_", "SOPS_AGE_")
_GUARD_ATTRIBUTE = "_pdo_dev_readonly_guard_handlers"
_PDO_REPO_ROOT = Path(__file__).resolve().parents[3]


class ReadonlyVerificationError(Exception):
    """Failure carrying exactly one approved, scrubbed failure class."""

    def __init__(self, failure_class: str):
        safe_class = failure_class if failure_class in _FAILURE_CLASS_SET else "unexpected_failure"
        super().__init__(safe_class)
        self.failure_class = safe_class


class ReadonlyGuardError(ReadonlyVerificationError):
    """Raised when any layered read-only guard fails closed."""

    def __init__(self):
        super().__init__("read_only_guard_failed")


@dataclass(frozen=True)
class ReadonlyVerificationRequest:
    receipt_path: Path
    database_url: str
    database_mode: str
    ca_path: Path


def pinned_supabase_ca_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app_data:
        raise ReadonlyVerificationError("target_rejected")
    return Path(local_app_data) / "PDO" / "development-supabase" / "supabase-prod-ca-2021.crt"


def normalize_fingerprint256(value: object) -> str:
    if not isinstance(value, str):
        raise ReadonlyVerificationError("target_rejected")
    normalized = value.strip().replace(":", "").lower()
    if len(normalized) != 64 or any(ch not in "0123456789abcdef" for ch in normalized):
        raise ReadonlyVerificationError("target_rejected")
    return normalized


def _path_key(value: os.PathLike[str] | str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(value))))


def verify_pinned_supabase_ca(ca_path: os.PathLike[str] | str) -> dict[str, str]:
    """Verify only the pinned Supabase Dev CA path, file hash, and fingerprint."""
    try:
        raw_value = os.fspath(ca_path)
        if not isinstance(raw_value, str) or not raw_value or "\x00" in raw_value:
            raise ReadonlyVerificationError("target_rejected")
        if not os.path.isabs(raw_value):
            raise ReadonlyVerificationError("target_rejected")
        pinned = pinned_supabase_ca_path()
        if _path_key(raw_value) != _path_key(pinned):
            raise ReadonlyVerificationError("target_rejected")
        path = Path(raw_value)
        if not path.is_file():
            raise ReadonlyVerificationError("target_rejected")
        data = path.read_bytes()
        file_sha256 = hashlib.sha256(data).hexdigest()
        if file_sha256 != PINNED_SUPABASE_CA_FILE_SHA256:
            raise ReadonlyVerificationError("target_rejected")
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes

        certificate = x509.load_pem_x509_certificate(data)
        fingerprint256 = normalize_fingerprint256(
            certificate.fingerprint(hashes.SHA256()).hex()
        )
        if fingerprint256 != PINNED_SUPABASE_CA_FINGERPRINT256:
            raise ReadonlyVerificationError("target_rejected")
        return {
            "ca_path": str(path),
            "file_sha256": file_sha256,
            "fingerprint256": fingerprint256,
        }
    except ReadonlyVerificationError:
        raise
    except Exception:
        raise ReadonlyVerificationError("target_rejected") from None


def validate_canonical_dev_url(url: object) -> dict[str, str]:
    """Validate the exact canonical Dev verify-full session-pooler URL."""
    try:
        if not isinstance(url, str) or not url or url != url.strip():
            raise ReadonlyVerificationError("target_rejected")
        if "#" in url or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in url):
            raise ReadonlyVerificationError("target_rejected")
        parsed = urlsplit(url)
        if parsed.scheme != "postgresql":
            raise ReadonlyVerificationError("target_rejected")
        if parsed.fragment != "":
            raise ReadonlyVerificationError("target_rejected")
        if parsed.username is None or parsed.password is None:
            raise ReadonlyVerificationError("target_rejected")
        username = unquote(parsed.username)
        password = unquote(parsed.password)
        if username != EXPECTED_QUALIFIED_ROLE or not password:
            raise ReadonlyVerificationError("target_rejected")
        hostname = parsed.hostname
        port = parsed.port
        if hostname != EXPECTED_POOLER_HOST or port != EXPECTED_POOLER_PORT:
            raise ReadonlyVerificationError("target_rejected")
        if parsed.path != f"/{EXPECTED_DATABASE}":
            raise ReadonlyVerificationError("target_rejected")
        raw_query = parsed.query
        if not raw_query:
            raise ReadonlyVerificationError("target_rejected")
        query: dict[str, str] = {}
        for pair in raw_query.split("&"):
            if not pair or pair.count("=") != 1:
                raise ReadonlyVerificationError("target_rejected")
            raw_key, raw_value = pair.split("=", 1)
            if not raw_key or not raw_value:
                raise ReadonlyVerificationError("target_rejected")
            key = unquote_plus(raw_key)
            if key in query:
                raise ReadonlyVerificationError("target_rejected")
            query[key] = unquote_plus(raw_value)
        if set(query) != {"sslmode", "sslrootcert", "channel_binding"}:
            raise ReadonlyVerificationError("target_rejected")
        if query.get("sslmode") != "verify-full":
            raise ReadonlyVerificationError("target_rejected")
        if query.get("channel_binding") != "prefer":
            raise ReadonlyVerificationError("target_rejected")
        ca_value = query.get("sslrootcert")
        if not ca_value or not os.path.isabs(ca_value):
            raise ReadonlyVerificationError("target_rejected")
        pinned = pinned_supabase_ca_path()
        if _path_key(ca_value) != _path_key(pinned):
            raise ReadonlyVerificationError("target_rejected")
        ca = verify_pinned_supabase_ca(ca_value)
        return {
            "url": url,
            "ca_path": ca["ca_path"],
            "ca_file_sha256": ca["file_sha256"],
            "ca_fingerprint256": ca["fingerprint256"],
        }
    except ReadonlyVerificationError:
        raise
    except Exception:
        raise ReadonlyVerificationError("target_rejected") from None


def validate_receipt_path(raw_path: object) -> Path:
    try:
        if not isinstance(raw_path, str) or not raw_path or raw_path != raw_path.strip():
            raise ReadonlyVerificationError("invalid_request")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
            raise ReadonlyVerificationError("invalid_request")
        path = Path(raw_path)
        if not path.is_absolute() or path.name in ("", ".", "..") or ".." in path.parts:
            raise ReadonlyVerificationError("invalid_request")
        if path.exists() or path.is_symlink():
            raise ReadonlyVerificationError("invalid_request")
        repo_root_key = _path_key(_PDO_REPO_ROOT)
        path_key_value = _path_key(path)
        if path_key_value == repo_root_key or path_key_value.startswith(repo_root_key + os.sep):
            raise ReadonlyVerificationError("invalid_request")
        parent = path.parent
        if not parent.exists() or not parent.is_dir():
            raise ReadonlyVerificationError("invalid_request")
        return path
    except ReadonlyVerificationError:
        raise
    except Exception:
        raise ReadonlyVerificationError("invalid_request") from None


def validate_readonly_request(env: Mapping[str, object]) -> ReadonlyVerificationRequest:
    if not isinstance(env, Mapping):
        raise ReadonlyVerificationError("invalid_request")
    receipt_path = validate_receipt_path(env.get(ENV_VAR))
    for key in env:
        if not isinstance(key, str):
            raise ReadonlyVerificationError("invalid_request")
        if key in _FORBIDDEN_ENV_EXACT or key.startswith(_FORBIDDEN_ENV_PREFIXES):
            raise ReadonlyVerificationError("invalid_request")
    if env.get(PDO_DEV_DATABASE_MODE_ENV) != "postgres":
        raise ReadonlyVerificationError("invalid_request")
    raw_url = env.get(PDO_DEV_DATABASE_URL_ENV)
    if not isinstance(raw_url, str) or not raw_url:
        raise ReadonlyVerificationError("invalid_request")
    target = validate_canonical_dev_url(raw_url)
    return ReadonlyVerificationRequest(
        receipt_path=receipt_path,
        database_url=raw_url,
        database_mode="postgres",
        ca_path=Path(target["ca_path"]),
    )


def normalize_connection_role(value: object, project_ref: str = PROJECT_REF) -> str:
    raw = str(value or "")
    suffix = "." + project_ref
    if raw.endswith(suffix):
        return raw[: -len(suffix)]
    return raw


def _client_tls_active(connection: Any) -> bool:
    raw = getattr(connection, "connection", None)
    if raw is None:
        raw = connection
    driver = getattr(raw, "driver_connection", None)
    if driver is None:
        nested = getattr(raw, "connection", None)
        driver = nested if nested is not None else raw
    info = getattr(driver, "info", None)
    if info is None:
        info = getattr(raw, "info", None)
    # Raw driver info.ssl_in_use must be exactly True; a backend view is not a substitute.
    ssl_in_use = getattr(info, "ssl_in_use", False)
    return ssl_in_use is True


def _normalize_transaction_readonly_value(value: object) -> str | None:
    if value is True:
        return "on"
    if value is False or value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized in ("on", "true", "1"):
        return "on"
    return None


def _exception_chain(error: BaseException):
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        for attribute in ("orig", "__cause__", "__context__"):
            candidate = getattr(current, attribute, None)
            if isinstance(candidate, BaseException):
                pending.append(candidate)


def _has_guard_error(error: BaseException) -> bool:
    return any(
        isinstance(item, ReadonlyGuardError)
        or (isinstance(item, ReadonlyVerificationError) and item.failure_class == "read_only_guard_failed")
        for item in _exception_chain(error)
    )


def _has_tls_error(error: BaseException) -> bool:
    parts = " ".join(str(item).lower() for item in _exception_chain(error))
    tokens = (
        "sslrootcert",
        "certificate verify failed",
        "self-signed certificate",
        "unable to get local issuer",
        "certificate has expired",
        "does not match host name",
        "hostname mismatch",
        "ip address mismatch",
        "server certificate",
        "ssl error",
        "sslmode",
        "channel binding",
        " tls ",
    )
    return any(token in parts for token in tokens)


def _is_operational_error(error: BaseException) -> bool:
    for item in _exception_chain(error):
        name = type(item).__name__
        if name in ("OperationalError", "InterfaceError"):
            return True
    return False


def failure_class_for_connection_exception(error: BaseException) -> str:
    for item in _exception_chain(error):
        if isinstance(item, ReadonlyVerificationError):
            return item.failure_class
    if _has_guard_error(error):
        return "read_only_guard_failed"
    if _has_tls_error(error):
        return "tls_rejected"
    if _is_operational_error(error):
        return "database_unavailable"
    return "unexpected_failure"


def verify_connection_readonly(connection: Any) -> dict[str, str]:
    """Run only read-only TLS/role/transaction/application checks on a connection."""
    if not _client_tls_active(connection):
        raise ReadonlyVerificationError("tls_rejected")
    try:
        from sqlalchemy import text
    except Exception:
        raise ReadonlyVerificationError("unexpected_failure") from None

    try:
        readonly_value = connection.execute(text("SHOW transaction_read_only")).scalar()
    except Exception as error:
        if _has_guard_error(error):
            raise ReadonlyGuardError() from None
        raise ReadonlyVerificationError("query_failed") from None
    transaction_readonly = _normalize_transaction_readonly_value(readonly_value)
    if transaction_readonly != "on":
        raise ReadonlyGuardError()

    try:
        row = (
            connection.execute(
                text("SELECT current_database(), current_user, session_user")
            )
            .mappings()
            .first()
        )
    except Exception as error:
        if _has_guard_error(error):
            raise ReadonlyGuardError() from None
        raise ReadonlyVerificationError("query_failed") from None
    if row is None:
        raise ReadonlyVerificationError("identity_mismatch")
    database = str(row.get("current_database") or "")
    current_user = normalize_connection_role(row.get("current_user"))
    session_user = normalize_connection_role(row.get("session_user"))
    if (
        database != EXPECTED_DATABASE
        or current_user != EXPECTED_ROLE
        or session_user != EXPECTED_ROLE
    ):
        raise ReadonlyVerificationError("identity_mismatch")

    try:
        organizations_count = connection.execute(
            text("SELECT count(*) FROM organizations")
        ).scalar()
    except Exception as error:
        if _has_guard_error(error):
            raise ReadonlyGuardError() from None
        raise ReadonlyVerificationError("query_failed") from None
    if (
        isinstance(organizations_count, bool)
        or not isinstance(organizations_count, int)
        or organizations_count < 0
    ):
        raise ReadonlyVerificationError("query_failed")

    return {
        "client_ssl_in_use": True,
        "current_user": current_user,
        "session_user": session_user,
        "database": database,
        "transaction_read_only": transaction_readonly,
        "application_query": "ok",
    }


def verify_engine_readonly(engine: Any) -> dict[str, str]:
    try:
        with engine.connect() as connection:
            return verify_connection_readonly(connection)
    except ReadonlyVerificationError:
        raise
    except Exception as error:
        raise ReadonlyVerificationError(
            failure_class_for_connection_exception(error)
        ) from None


def _readonly_state_confirmed(connection: Any) -> bool:
    flag = getattr(connection, "readonly", None)
    if flag is True:
        return True
    if flag is False:
        return False
    cursor = connection.cursor()
    try:
        cursor.execute("SHOW transaction_read_only")
        row = cursor.fetchone()
    finally:
        close = getattr(cursor, "close", None)
        if callable(close):
            close()
    if not row or _normalize_transaction_readonly_value(row[0]) != "on":
        return False
    rollback = getattr(connection, "rollback", None)
    if not callable(rollback):
        return False
    rollback()
    return True


def _guard_connect(dbapi_connection: Any, connection_record: Any) -> None:
    del connection_record
    try:
        set_session = getattr(dbapi_connection, "set_session", None)
        if not callable(set_session):
            raise ReadonlyGuardError()
        set_session(readonly=True, autocommit=False)
        flag = getattr(dbapi_connection, "readonly", None)
        if flag is False:
            raise ReadonlyGuardError()
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SHOW transaction_read_only")
            row = cursor.fetchone()
        finally:
            close = getattr(cursor, "close", None)
            if callable(close):
                close()
        if not row or _normalize_transaction_readonly_value(row[0]) != "on":
            raise ReadonlyGuardError()
        rollback = getattr(dbapi_connection, "rollback", None)
        if not callable(rollback):
            raise ReadonlyGuardError()
        rollback()
    except ReadonlyGuardError:
        raise
    except Exception:
        raise ReadonlyGuardError() from None


def _guard_checkout(dbapi_connection: Any, connection_record: Any, connection_proxy: Any) -> None:
    del connection_record, connection_proxy
    try:
        if not _readonly_state_confirmed(dbapi_connection):
            raise ReadonlyGuardError()
    except ReadonlyGuardError:
        raise
    except Exception:
        raise ReadonlyGuardError() from None


def _guard_begin(connection: Any) -> None:
    try:
        exec_driver_sql = getattr(connection, "exec_driver_sql", None)
        if not callable(exec_driver_sql):
            raise ReadonlyGuardError()
        exec_driver_sql("SET TRANSACTION READ ONLY")
    except ReadonlyGuardError:
        raise
    except Exception:
        raise ReadonlyGuardError() from None


def get_readonly_guard_handlers(engine: Any) -> dict[str, Any] | None:
    handlers = getattr(engine, _GUARD_ATTRIBUTE, None)
    if isinstance(handlers, dict):
        return dict(handlers)
    return None


def is_readonly_guarded(engine: Any) -> bool:
    handlers = get_readonly_guard_handlers(engine)
    if handlers is None:
        return False
    try:
        from sqlalchemy import event

        return all(
            event.contains(engine, event_name, handlers[event_name])
            for event_name in ("connect", "checkout", "begin")
        )
    except Exception:
        return False


def install_readonly_guards(engine: Any) -> None:
    """Attach layered session/pool/transaction read-only guards to the engine."""
    try:
        dialect = getattr(engine, "dialect", None)
        if getattr(dialect, "name", None) != "postgresql" or getattr(dialect, "driver", None) != "psycopg2":
            raise ReadonlyGuardError()
        if get_readonly_guard_handlers(engine) is not None:
            if not is_readonly_guarded(engine):
                raise ReadonlyGuardError()
            return
        from sqlalchemy import event

        handlers = {
            "connect": _guard_connect,
            "checkout": _guard_checkout,
            "begin": _guard_begin,
        }
        attached: list[str] = []
        try:
            for event_name, handler in handlers.items():
                event.listen(engine, event_name, handler)
                attached.append(event_name)
            for event_name, handler in handlers.items():
                if not event.contains(engine, event_name, handler):
                    raise ReadonlyGuardError()
        except Exception:
            for event_name in attached:
                try:
                    event.remove(engine, event_name, handlers[event_name])
                except Exception:
                    pass
            raise ReadonlyGuardError() from None
        setattr(engine, _GUARD_ATTRIBUTE, handlers)
    except ReadonlyGuardError:
        raise
    except Exception:
        raise ReadonlyGuardError() from None


def build_success_receipt(
    probe: Mapping[str, Any], health: Mapping[str, Any]
) -> dict[str, object]:
    return {
        "ok": True,
        "failure_class": None,
        "client_ssl_in_use": True,
        "current_user": EXPECTED_ROLE,
        "session_user": EXPECTED_ROLE,
        "database": EXPECTED_DATABASE,
        "transaction_read_only": "on",
        "application_query": "ok",
        "health": {
            "status": int(health["status"]),
            "ok": True,
            "service": EXPECTED_SERVICE,
            "database_ready": True,
            "database_mode": "postgres",
        },
    }


def build_failure_receipt(failure_class: str) -> dict[str, object]:
    safe_class = failure_class if failure_class in _FAILURE_CLASS_SET else "unexpected_failure"
    return {"ok": False, "failure_class": safe_class}


def write_receipt_atomic(path: Path, payload: Mapping[str, object]) -> None:
    if not isinstance(payload, Mapping):
        raise ValueError("receipt payload must be a mapping")
    keys = frozenset(payload)
    if payload.get("ok") is True:
        if keys != SUCCESS_RECEIPT_KEYS:
            raise ValueError("success receipt keys must match the fixed contract")
    elif payload.get("ok") is False:
        if keys != FAILURE_RECEIPT_KEYS:
            raise ValueError("failure receipt keys must match the fixed contract")
    else:
        raise ValueError("receipt payload must carry boolean ok")
    path = Path(path)
    encoded = json.dumps(dict(payload), sort_keys=True, separators=(",", ":")) + "\n"
    temp_path: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
        )
        temp_path = Path(temp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


def _probe_healthz(main_module: Any, config: dict[str, object], engine: Any, settings_url: str) -> dict[str, object]:
    try:
        main_factory = getattr(main_module, "create_database_engine", None)
        if callable(main_factory):
            main_cached = main_factory(settings_url)
            if main_cached is not engine or not is_readonly_guarded(main_cached):
                raise ReadonlyGuardError()
        import httpx
        from fastapi import FastAPI

        verification_app = FastAPI()
        verification_app.add_api_route("/healthz", main_module.healthz, methods=["GET"])

        async def _call_healthz():
            transport = httpx.ASGITransport(app=verification_app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://readonly-verification.invalid",
            ) as client:
                return await client.get("/healthz")

        response = asyncio.run(_call_healthz())
    except ReadonlyVerificationError:
        raise
    except Exception:
        raise ReadonlyVerificationError("readiness_failed") from None
    if response.status_code != 200:
        raise ReadonlyVerificationError("readiness_failed")
    try:
        body = response.json()
    except Exception:
        raise ReadonlyVerificationError("readiness_failed") from None
    if (
        not isinstance(body, dict)
        or body.get("ok") is not True
        or body.get("service") != EXPECTED_SERVICE
        or body.get("database_ready") is not True
        or body.get("database_mode") != "postgres"
    ):
        raise ReadonlyVerificationError("readiness_failed")
    return {
        "status": 200,
        "ok": True,
        "service": EXPECTED_SERVICE,
        "database_ready": True,
        "database_mode": "postgres",
    }


def _execute_probe(request: ReadonlyVerificationRequest) -> tuple[dict[str, str], dict[str, object]]:
    from app import database as database_module

    config: dict[str, object] = {
        "database": {"mode": "postgres", "url": request.database_url}
    }
    engine = None
    try:
        try:
            engine = database_module.create_database_engine(config)
        except Exception as error:
            if type(error).__name__ == "DatabaseConfigurationError":
                raise ReadonlyVerificationError("target_rejected") from None
            raise ReadonlyVerificationError(
                failure_class_for_connection_exception(error)
            ) from None
        install_readonly_guards(engine)
        settings = database_module.database_settings(config)
        cached = database_module.create_database_engine(settings.url)
        if cached is not engine or not is_readonly_guarded(cached):
            raise ReadonlyGuardError()
        probe = verify_engine_readonly(engine)
        from app import main as main_module

        previous_config = getattr(main_module, "config", {})
        main_module.config = config
        try:
            health = _probe_healthz(main_module, config, engine, settings.url)
        finally:
            main_module.config = previous_config
        return probe, health
    finally:
        if engine is not None:
            try:
                database_module.dispose_cached_database_engines(request.database_url)
            except Exception:
                pass


def _emit_failure(failure_class: str) -> None:
    safe_class = failure_class if failure_class in _FAILURE_CLASS_SET else "unexpected_failure"
    sys.stderr.write(f"{safe_class}\n")


def _try_failure_receipt(path: Path, failure_class: str) -> None:
    try:
        write_receipt_atomic(path, build_failure_receipt(failure_class))
    except Exception:
        pass


def run_readonly_verification(env: Mapping[str, object] | None = None) -> int:
    source_env = dict(os.environ if env is None else env)
    try:
        receipt_path = validate_receipt_path(source_env.get(ENV_VAR))
    except ReadonlyVerificationError:
        _emit_failure("invalid_request")
        return 2
    try:
        request = validate_readonly_request(source_env)
    except ReadonlyVerificationError as error:
        _try_failure_receipt(receipt_path, error.failure_class)
        _emit_failure(error.failure_class)
        return 2
    except Exception:
        _try_failure_receipt(receipt_path, "unexpected_failure")
        _emit_failure("unexpected_failure")
        return 2
    try:
        probe, health = _execute_probe(request)
        payload = build_success_receipt(probe, health)
        write_receipt_atomic(request.receipt_path, payload)
        return 0
    except ReadonlyVerificationError as error:
        _try_failure_receipt(receipt_path, error.failure_class)
        _emit_failure(error.failure_class)
        return 2
    except Exception:
        _try_failure_receipt(receipt_path, "unexpected_failure")
        _emit_failure("unexpected_failure")
        return 2


def run_readonly_verification_cli() -> int:
    return run_readonly_verification()
