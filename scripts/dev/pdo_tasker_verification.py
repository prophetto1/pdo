"""Exercise PDO Tasker with disposable Supabase Dev data and separate database roles."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, unquote, urlsplit
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "services" / "api"
TASKER = ROOT / "apps" / "tasker-api"
WEB = ROOT / "apps" / "web"
sys.path.insert(0, str(API))

from app.auth.passwords import hash_password  # noqa: E402
from app.database import normalize_database_url  # noqa: E402
from app.stores.identity_db import SqlAlchemyIdentityStore  # noqa: E402
from scripts import pdo_test_run_receipt as lane_receipt  # noqa: E402

API_ORIGIN = "http://127.0.0.1:8846"
TASKER_ORIGIN = "http://127.0.0.1:8845"
WEB_ORIGIN = "http://127.0.0.1:8806"
TASKER_PORTS = (8845, 8846, 8847, 8848, 8806)
AUTHORITIES = (
    "resolve_project_access_v1(uuid,uuid,text,uuid,text,text,boolean)",
    "check_credential_v1(uuid,text,uuid)",
    "resolve_assignee_v1(uuid,uuid,uuid)",
    "resolve_notification_recipients_v1(uuid,uuid,uuid[])",
)
SUPABASE_CA_URL = "https://supabase-downloads.s3-ap-southeast-1.amazonaws.com/prod/ssl/prod-ca-2021.crt"
SUPABASE_CA_FINGERPRINT = "807025ad50d4ed219d2c9c7d299c004f824eb00cf7f65afef607d07b72e6cafa"


def _secret_values(env: dict | None = None) -> list[str]:
    env = os.environ if env is None else env
    values: set[str] = set()
    for key, value in env.items():
        if not isinstance(value, str) or len(value) < 8:
            continue
        upper = key.upper()
        if any(token in upper for token in ("DATABASE_URL", "ADMIN_URL", "PASSWORD", "SECRET", "TOKEN", "API_KEY")):
            values.add(value)
            try:
                parsed = urlsplit(value)
                if parsed.password:
                    values.add(parsed.password)
                    values.add(unquote(parsed.password))
            except Exception:
                pass
    return sorted((value for value in values if len(value) >= 8), key=len, reverse=True)


def _redact(text: str, secrets: list[str] | None = None) -> str:
    return lane_receipt.redact_sensitive_text(str(text), secrets)


def _fail(message: str) -> RuntimeError:
    return RuntimeError(message)


def development_project(env: dict | None = None) -> str:
    env = os.environ if env is None else env
    try:
        test_host = urlsplit(env["PDO_TEST_DATABASE_ADMIN_URL"]).hostname
        dev_host = urlsplit(env["PDO_DEV_DATABASE_URL"]).hostname
        prod_host = urlsplit(env["PDO_PROD_DATABASE_URL"]).hostname
    except Exception:
        raise _fail("Tasker role provisioning requires the isolated Supabase development project.") from None
    match = re.fullmatch(r"db\.([a-z0-9]{20})\.supabase\.co", test_host or "")
    if not match or test_host != dev_host or test_host == prod_host:
        raise _fail("Tasker role provisioning requires the isolated Supabase development project.")
    if match[1] != lane_receipt.WINDOWS_DEV_PROJECT_REF:
        raise _fail("Tasker role provisioning requires the isolated Supabase development project.")
    return match[1]


def role_names(database: str) -> tuple[str, str]:
    match = re.fullmatch(r"pdo_test_tasker_\d{14}_([a-f0-9]{12})", database)
    if not match:
        raise RuntimeError("Tasker verification requires a named disposable database.")
    return f"pdo_tasker_migrate_{match[1]}", f"pdo_tasker_runtime_{match[1]}"


def _http_error_body_text(exc: HTTPError) -> str:
    try:
        raw = exc.read()
        if isinstance(raw, bytes):
            return raw[:65536].decode("utf-8", errors="replace")
        if isinstance(raw, str):
            return raw[:65536]
    except Exception:
        return ""
    return ""


def _proven_terminal_sql_failure(exc: HTTPError, sql: str) -> bool:
    code = int(getattr(exc, "code", 0) or 0)
    if code not in (400, 422):
        return False
    body = _http_error_body_text(exc).strip()
    if not body:
        return False
    parts: list[str] = []
    try:
        parsed = json.loads(body)
    except Exception:
        parsed = None
    def _collect(value):
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                _collect(item)
        elif isinstance(value, list):
            for item in value:
                _collect(item)
    if parsed is not None:
        _collect(parsed)
    else:
        parts.append(body)
    joined = " ".join(parts)
    if not re.search(r"(?i)(sqlstate\s*[0-9a-z]{5}|\b(?:error|fatal)\s*:)", joined):
        return False
    targets: list[str] = []
    create_or_drop = re.search(r"(?i)\b(?:CREATE|DROP)\s+ROLE\s+\"?([A-Za-z_][A-Za-z0-9_]*)\"?", sql)
    if create_or_drop:
        targets.append(create_or_drop.group(1))
    grant_match = re.search(r"(?i)\bGRANT\s+\"?([A-Za-z_][A-Za-z0-9_]*)\"?\s+TO\s+\"?([A-Za-z_][A-Za-z0-9_]*)\"?", sql)
    if grant_match:
        targets.extend([grant_match.group(1), grant_match.group(2)])
    if not targets:
        return False
    lowered = joined.lower()
    if not any(target and target.lower() in lowered for target in targets):
        return False
    operation = "CREATE" if create_or_drop and create_or_drop.group(0).upper().startswith("CREATE") else ("DROP" if create_or_drop else "GRANT")
    if operation == "DROP" and "already exists" in lowered:
        return False
    if operation == "CREATE" and ("cannot be dropped" in lowered or "depends on" in lowered):
        return False
    return True


def manage_dev_roles_result(sql: str) -> dict:
    endpoint = f"https://api.supabase.com/v1/projects/{development_project()}/database/query"
    request = Request(endpoint, data=json.dumps({"query": sql}).encode(), headers={
        "Authorization": f"Bearer {os.environ['SUPABASE_ACCESS_TOKEN']}",
        "Content-Type": "application/json",
    }, method="POST")
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.load(response)
            return {
                "status": "settled_success",
                "http_status": int(getattr(response, "status", 200) or 200),
                "response": payload,
            }
    except HTTPError as exc:
        code = int(exc.code)
        # Only an explicit server-returned terminal SQL failure for this exact
        # operation is settled; transport/rate-limit/unproven 4xx stay ambiguous.
        if _proven_terminal_sql_failure(exc, sql):
            return {"status": "settled_failure", "http_status": code, "error_type": "HTTPError"}
        return {"status": "ambiguous", "http_status": code, "error_type": "HTTPError"}
    except (URLError, TimeoutError, OSError):
        return {"status": "ambiguous", "error_type": "network_or_timeout"}
    except Exception as exc:
        return {"status": "ambiguous", "error_type": type(exc).__name__}


def manage_dev_roles(sql: str):
    result = manage_dev_roles_result(sql)
    if result.get("status") == "settled_success":
        return result.get("response")
    if result.get("status") == "settled_failure":
        raise RuntimeError(f"Development role provisioning returned HTTP {result.get('http_status')}.") from None
    raise RuntimeError("Development role provisioning outcome is ambiguous.") from None


def supabase_ca_file(directory: Path) -> Path:
    with urlopen(SUPABASE_CA_URL, timeout=15) as response:
        pem = response.read(16_384).decode("ascii")
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    if fingerprint != SUPABASE_CA_FINGERPRINT:
        raise RuntimeError("The downloaded Supabase database CA did not match the pinned certificate.")
    path = directory / "supabase-prod-ca-2021.crt"
    path.write_text(pem, encoding="ascii")
    return path


# ---------------- Windows lane target validation, identity and role custody ----------------

def validate_windows_tasker_target(database: str, fixture_url: str, env: dict | None = None, *, run_dir: Path | None = None) -> dict:
    env = dict(os.environ if env is None else env)
    role_names(database)
    if (env.get(lane_receipt.LANE_ENV) or "").strip() != lane_receipt.WINDOWS_DEV_POOLER_LANE:
        raise _fail("Tasker Windows lane target validation requires the windows-dev-pooler lane.")
    raw_run_dir = str(run_dir) if run_dir is not None else (env.get(lane_receipt.RUN_DIR_ENV) or "").strip()
    if not raw_run_dir:
        raise _fail("Tasker Windows lane target validation requires a run receipt directory.")
    run_dir_path = Path(raw_run_dir)
    try:
        receipt = lane_receipt.load_receipt(run_dir_path)
    except Exception:
        raise _fail("Tasker Windows lane receipt is unavailable.") from None
    run_id = (env.get(lane_receipt.RUN_ID_ENV) or "").strip()
    if not run_id or run_id != str(receipt.get("run_id") or ""):
        raise _fail("Tasker Windows lane run identity does not match the receipt.")
    if receipt.get("lane") != lane_receipt.WINDOWS_DEV_POOLER_LANE or receipt.get("selection") != "harness:tasker":
        raise _fail("Tasker Windows lane receipt lane or selection is invalid.")
    tasker_entries = [
        (name, entry) for name, entry in receipt.get("databases", {}).items()
        if isinstance(entry, dict) and entry.get("purpose") == "tasker"
    ]
    if len(tasker_entries) != 1:
        raise _fail("Tasker Windows lane requires exactly one tasker receipt database entry.")
    name, entry = tasker_entries[0]
    if name != database or entry.get("state") != "tagged" or entry.get("tag") != lane_receipt.expected_tag(receipt):
        raise _fail("Tasker Windows lane receipt database entry is not the active owned target.")
    try:
        project_ref = development_project(env)
    except Exception:
        raise _fail("Tasker Windows lane requires the isolated PDO Dev admin input.") from None
    ca_path = run_dir_path / lane_receipt.CA_NAME
    try:
        lane_receipt.validate_ca_file(ca_path)
    except Exception:
        raise _fail("Tasker Windows lane requires this run's verified pinned CA.") from None
    direct_admin = (env.get(lane_receipt.ADMIN_URL_ENV) or "").strip()
    if not direct_admin:
        raise _fail("Tasker Windows lane requires the existing direct Dev admin input.")
    try:
        if (urlsplit(direct_admin).hostname or "").lower() == lane_receipt.WINDOWS_DEV_POOLER_HOST:
            raise _fail("Tasker Windows lane requires direct admin input, not a pooler admin URL.")
        derived_admin = lane_receipt.derive_pooler_admin_url(direct_admin, ca_path)
        lane_receipt.validate_windows_dev_pooler_admin_url(derived_admin)
        lane_receipt.validate_windows_dev_pooler_test_url(fixture_url, run_dir=run_dir_path)
    except RuntimeError as exc:
        if str(exc).startswith("Tasker Windows lane"):
            raise
        raise _fail("Tasker Windows lane admin or fixture URL validation failed.") from None
    except Exception:
        raise _fail("Tasker Windows lane admin or fixture URL validation failed.") from None
    try:
        admin_parts = urlsplit(derived_admin)
        fixture_parts = urlsplit(fixture_url.strip())
        if fixture_parts.scheme.lower() not in {"postgresql", "postgresql+psycopg2"}:
            raise _fail("Tasker Windows lane fixture URL scheme is invalid.")
        if (fixture_parts.hostname or "").lower() != lane_receipt.WINDOWS_DEV_POOLER_HOST or fixture_parts.port != 5432:
            raise _fail("Tasker Windows lane fixture URL target is invalid.")
        admin_username = admin_parts.username or ""
        fixture_username = fixture_parts.username or ""
        if admin_username != f"{lane_receipt.WINDOWS_DEV_PROJECT_REF}" and not admin_username.endswith("." + lane_receipt.WINDOWS_DEV_PROJECT_REF):
            raise _fail("Tasker Windows lane admin role binding is invalid.")
        if fixture_username != admin_username:
            raise _fail("Tasker Windows lane fixture URL role does not match the derived admin role.")
        if fixture_parts.path != f"/{database}":
            raise _fail("Tasker Windows lane fixture URL path does not match the exact receipt database.")
        if unquote(fixture_parts.password or "") != unquote(admin_parts.password or "") or not fixture_parts.password:
            raise _fail("Tasker Windows lane fixture URL credential does not match the derived admin input.")
        admin_query = parse_qsl(admin_parts.query, keep_blank_values=True)
        fixture_query = parse_qsl(fixture_parts.query, keep_blank_values=True)
        if len(admin_query) != len(dict(admin_query)) or len(fixture_query) != len(dict(fixture_query)):
            raise _fail("Tasker Windows lane URL query has duplicate keys.")
        admin_dict = dict(admin_query)
        fixture_dict = dict(fixture_query)
        expected_keys = {"sslmode", "sslrootcert", "channel_binding"}
        if set(admin_dict) != expected_keys or set(fixture_dict) != expected_keys:
            raise _fail("Tasker Windows lane URL must bind exactly the approved TLS parameters.")
        if fixture_dict.get("sslmode") != "verify-full" or fixture_dict.get("channel_binding") != "prefer":
            raise _fail("Tasker Windows lane fixture URL TLS binding is invalid.")
        if fixture_dict.get("sslrootcert") != admin_dict.get("sslrootcert"):
            raise _fail("Tasker Windows lane fixture URL CA path does not match the derived admin input.")
        if Path(fixture_dict.get("sslrootcert", "")).resolve() != ca_path.resolve():
            raise _fail("Tasker Windows lane fixture URL CA path is not this run's pinned CA.")
        if not admin_username.endswith("." + project_ref):
            raise _fail("Tasker Windows lane derived admin role does not target the approved project.")
    except RuntimeError:
        raise
    except Exception:
        raise _fail("Tasker Windows lane URL component binding is malformed.") from None
    admin_base_role = admin_username.split(".")[0]
    return {
        "run_dir": run_dir_path,
        "database_name": database,
        "selection": "harness:tasker",
        "project_ref": project_ref,
        "admin_base_role": admin_base_role,
        "admin_url": derived_admin,
        "fixture_url": fixture_url.strip(),
        "ca_file": ca_path,
        "receipt_path": lane_receipt.receipt_path(run_dir_path),
        "role_state_path": lane_receipt.role_state_path(run_dir_path),
    }


def _client_tls_active(connection) -> bool:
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
    return getattr(info, "ssl_in_use", False) is True


def _normalized_connection_role(value: object, project_ref: str) -> str:
    raw = str(value or "")
    suffix = "." + project_ref
    if raw.endswith(suffix):
        return raw[: -len(suffix)]
    return raw


def verify_connection_identity(connection, *, database: str, admin_role: str, project_ref: str) -> dict:
    if not _client_tls_active(connection):
        raise _fail("Tasker connection does not have active client TLS.")
    row = connection.execute(
        text(
            "SELECT current_database(), current_user, session_user, "
            "(SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()) AS backend_ssl"
        )
    ).mappings().first()
    if row is None:
        raise _fail("Tasker connection identity query returned no row.")
    current_database = str(row.get("current_database") or "")
    current_user = _normalized_connection_role(row.get("current_user"), project_ref)
    session_user = _normalized_connection_role(row.get("session_user"), project_ref)
    if current_database != database or current_user != admin_role or session_user != admin_role:
        raise _fail("Tasker connection database or role identity does not match the validated target.")
    return {
        "client_ssl_in_use": True,
        "backend_ssl": bool(row.get("backend_ssl")),
        "database": current_database,
        "current_user": current_user,
        "session_user": session_user,
    }


def _first_sql_identity(context: dict) -> dict:
    engine = None
    try:
        engine = create_engine(make_url(normalize_database_url(context["fixture_url"])), hide_parameters=True)
        with engine.connect() as connection:
            return verify_connection_identity(
                connection,
                database=context["database_name"],
                admin_role=context["admin_base_role"],
                project_ref=context["project_ref"],
            )
    except RuntimeError:
        raise
    except Exception:
        raise _fail("Tasker connection identity/TLS validation failed.") from None
    finally:
        if engine is not None:
            engine.dispose()


@contextmanager
def _admin_connection(admin_url: str):
    engine = create_engine(make_url(normalize_database_url(admin_url)), hide_parameters=True)
    try:
        with engine.connect() as connection:
            yield connection
    finally:
        engine.dispose()


def _catalog_role_rows(connection, names: list[str]) -> dict:
    rows = connection.execute(
        text(
            "SELECT rolname, shobj_description(oid, 'pg_authid') AS role_tag, "
            "rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, "
            "rolinherit, rolvaliduntil FROM pg_roles WHERE rolname = ANY(:names)"
        ),
        {"names": list(names)},
    ).mappings().all()
    return {str(row["rolname"]): dict(row) for row in rows}


def _catalog_database_exists(connection, database: str) -> bool:
    return bool(connection.execute(
        text("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = :name)"),
        {"name": database},
    ).scalar())


def _parse_utc(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except Exception:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _role_attributes_match(row: dict, kind: str, expected_valid_until: str | None = None) -> bool:
    if not bool(row.get("rolcanlogin")):
        return False
    for attr in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolbypassrls"):
        if bool(row.get(attr)):
            return False
    expected_inherit = kind == "migration"
    if bool(row.get("rolinherit")) != expected_inherit:
        return False
    actual_until = _parse_utc(row.get("rolvaliduntil"))
    if actual_until is None:
        return False
    if expected_valid_until:
        expected = _parse_utc(expected_valid_until)
        if expected is None or abs((actual_until - expected).total_seconds()) > 5:
            return False
    else:
        now = datetime.now(UTC)
        if actual_until <= now or actual_until > now + timedelta(hours=3):
            return False
    return True


def _classify_role_row(row: dict | None, entry: dict) -> str:
    if row is None:
        return "absent"
    if row.get("role_tag") != entry.get("owner_tag"):
        return "foreign"
    if not _role_attributes_match(row, entry.get("kind", ""), entry.get("valid_until")):
        return "unverifiable"
    return "owned"


def _role_create_sql(role: str, kind: str, password: str, expiration: str, owner_tag: str) -> str:
    inherit = "INHERIT" if kind == "migration" else "NOINHERIT"
    return (
        f"CREATE ROLE {role} LOGIN {inherit} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS\n"
        f"  PASSWORD '{password}' VALID UNTIL '{expiration}';\n"
        f"COMMENT ON ROLE {role} IS '{owner_tag}';\n"
    )


def _grant_migration_to_admin_sql(migration: str, admin_name: str) -> str:
    return f'GRANT {migration} TO "{admin_name}" WITH INHERIT TRUE, SET TRUE;'


def _role_specs_with_expiration(database: str, expiration: str, state: str = "intent") -> list[dict]:
    migration, runtime = role_names(database)
    return [
        {"name": migration, "kind": "migration", "state": state, "valid_until": expiration},
        {"name": runtime, "kind": "runtime", "state": state, "valid_until": expiration},
    ]


def _verify_admin_connection(admin, context: dict) -> dict:
    admin_url = context.get("admin_url")
    admin_base_role = context.get("admin_base_role")
    project_ref = context.get("project_ref")
    if not admin_url or not admin_base_role or not project_ref:
        raise _fail("Tasker admin connection identity context is incomplete.")
    try:
        admin_database = urlsplit(admin_url).path.lstrip("/")
    except Exception:
        admin_database = ""
    if admin_database not in {"postgres", "pdo_test"}:
        raise _fail("Tasker admin connection does not target a canonical base database.")
    return verify_connection_identity(
        admin,
        database=admin_database,
        admin_role=admin_base_role,
        project_ref=project_ref,
    )


def initialize_tasker_role_custody(database: str, env: dict, context: dict) -> dict:
    run_dir = context["run_dir"]
    names = list(role_names(database))
    with _admin_connection(context["admin_url"]) as admin:
        _verify_admin_connection(admin, context)
        rows = _catalog_role_rows(admin, names)
    now = lane_receipt.utc_now()
    if rows:
        specs = _role_specs_with_expiration(database, (datetime.now(UTC) + timedelta(hours=2)).isoformat(), state="blocked_preexisting_role")
        per_role_absence = {}
        for spec in specs:
            present = spec["name"] in rows
            spec["reason_code"] = "preexisting_deterministic_role"
            spec["initial_absence_verified"] = not present
            spec["initial_absence_verified_at"] = None if present else now
            per_role_absence[spec["name"]] = not present
        lane_receipt.init_role_state(
            run_dir,
            database,
            purpose="tasker",
            roles=specs,
            diagnostic_initial_database_snapshot={"state": "tagged", "initial_absence_verified": per_role_absence},
        )
        raise _fail("Tasker role provisioning found a pre-existing deterministic role; refused role DDL.")
    expiration = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    specs = _role_specs_with_expiration(database, expiration, state="intent")
    per_role_absence = {}
    for spec in specs:
        spec["initial_absence_verified"] = True
        spec["initial_absence_verified_at"] = now
        per_role_absence[spec["name"]] = True
    return lane_receipt.init_role_state(
        run_dir,
        database,
        purpose="tasker",
        roles=specs,
        initial_absence_verified_at=now,
        diagnostic_initial_database_snapshot={"state": "tagged", "initial_absence_verified": per_role_absence},
    )


def _create_one_role_windows(run_dir: Path, database: str, admin_connection, role_entry: dict, password: str) -> bool:
    name = role_entry["name"]
    if role_entry.get("state") != "intent":
        raise _fail("Tasker role creation requires a persisted intent state.")
    lane_receipt.set_role_state(run_dir, name, "creating")
    result = manage_dev_roles_result(
        _role_create_sql(name, role_entry["kind"], password, role_entry["valid_until"], role_entry["owner_tag"])
    )
    rows = _catalog_role_rows(admin_connection, [name])
    classification = _classify_role_row(rows.get(name), role_entry)
    if classification == "owned":
        lane_receipt.set_role_state(run_dir, name, "present_verified", attributes_verified=True)
        return True
    if classification == "foreign":
        lane_receipt.set_role_state(run_dir, name, "blocked_foreign_role", reason_code="foreign_or_missing_role_tag")
        return False
    if classification == "unverifiable":
        lane_receipt.set_role_state(run_dir, name, "blocked_unverifiable_role", reason_code="role_attributes_unverifiable")
        return False
    lane_receipt.set_role_state(
        run_dir,
        name,
        "create_ambiguous",
        reason_code=f"create_outcome_{result.get('status', 'unknown')}",
        create_response=result.get("status", "unknown"),
    )
    return False


def _reconcile_uncreated_intents(run_dir: Path, database: str, admin_connection) -> None:
    state = lane_receipt.load_role_state(run_dir)
    names = [name for name, entry in state["roles"].items() if entry.get("state") == "intent"]
    if not names:
        return
    rows = _catalog_role_rows(admin_connection, names)
    for name in names:
        entry = lane_receipt.load_role_state(run_dir)["roles"][name]
        classification = _classify_role_row(rows.get(name), entry)
        if classification == "absent":
            lane_receipt.set_role_state(run_dir, name, "never_created", catalog_absence_verified=True)
        elif classification == "foreign":
            lane_receipt.set_role_state(run_dir, name, "blocked_foreign_role", reason_code="foreign_or_missing_role_tag")
        else:
            lane_receipt.set_role_state(run_dir, name, "blocked_unverifiable_role", reason_code="unexpected_role_during_reconciliation")


def _run_capture_redacted(arguments: list[str], cwd: Path, env: dict, secrets: list[str], *, log_path: Path | None = None, stage: str = "command") -> subprocess.CompletedProcess:
    try:
        completed = subprocess.run(arguments, cwd=cwd, env=env, capture_output=True, text=True, timeout=1800)
    except Exception as exc:
        raise _fail(f"Tasker {stage} failed to run ({type(exc).__name__}).") from None
    safe_stdout = _redact(completed.stdout or "", secrets)
    safe_stderr = _redact(completed.stderr or "", secrets)
    if log_path is not None:
        log_path.write_text(safe_stdout + safe_stderr, encoding="utf-8")
    if completed.returncode != 0:
        raise _fail(f"Tasker {stage} command exited with status {completed.returncode}.")
    return completed


def provision_tasker_windows(database: str, fixture_url: str, env: dict, ca_file: Path, context: dict) -> dict:
    run_dir = context["run_dir"]
    state = lane_receipt.load_role_state(run_dir)
    migration, runtime = role_names(database)
    passwords = {migration: secrets.token_urlsafe(32), runtime: secrets.token_urlsafe(32)}
    secrets_list = _secret_values(env) + list(passwords.values())
    with _admin_connection(context["admin_url"]) as admin:
        _verify_admin_connection(admin, context)
        for role_name in (migration, runtime):
            entry = lane_receipt.load_role_state(run_dir)["roles"][role_name]
            created = _create_one_role_windows(run_dir, database, admin, entry, passwords[role_name])
            if not created:
                _reconcile_uncreated_intents(run_dir, database, admin)
                raise _fail("Tasker role provisioning failed before grants or migration.")
    state = lane_receipt.load_role_state(run_dir)
    if any(state["roles"][name].get("state") != "present_verified" for name in (migration, runtime)):
        raise _fail("Tasker role provisioning did not verify both owned roles.")
    grant_result = manage_dev_roles_result(_grant_migration_to_admin_sql(migration, context["admin_base_role"]))
    if grant_result.get("status") != "settled_success":
        raise _fail("Tasker role migration-owner grant did not settle successfully.")
    base_url = make_url(normalize_database_url(fixture_url))
    if base_url.database != database or (base_url.host or "").lower() != lane_receipt.WINDOWS_DEV_POOLER_HOST:
        raise _fail("Tasker role provisioning received the wrong fixture database URL.")
    engine = create_engine(base_url, hide_parameters=True)
    try:
        with engine.begin() as admin:
            verify_connection_identity(
                admin,
                database=database,
                admin_role=context["admin_base_role"],
                project_ref=context["project_ref"],
            )
            admin.execute(text(f"CREATE SCHEMA tasker AUTHORIZATION {migration}"))
            admin.execute(text("REVOKE ALL ON SCHEMA tasker FROM PUBLIC"))
            admin.execute(text(f"GRANT USAGE ON SCHEMA public TO {migration}, {runtime}"))
            for table in ("users", "organizations", "projects", "auth_sessions"):
                admin.execute(text(f"GRANT REFERENCES (id) ON public.{table} TO {migration}"))
        env["PDO_TASKER_MIGRATION_DATABASE_URL"] = _node_database_url(
            base_url, migration, passwords[migration], ca_file, pooler_project_ref=context["project_ref"]
        )
        env["PDO_TASKER_DATABASE_URL"] = _node_database_url(
            base_url, runtime, passwords[runtime], ca_file, pooler_project_ref=context["project_ref"]
        )
        evidence = Path(env.get("PDO_TASKER_EVIDENCE_DIR") or "")
        migration_log = evidence / "migration.log" if env.get("PDO_TASKER_EVIDENCE_DIR") else None
        _run_capture_redacted(["node", "dist/migrate.js"], TASKER, env, secrets_list, log_path=migration_log, stage="Tasker migration")
        # The serving role gets Tasker data, four exact definer functions and
        # the project metadata required by donor list/detail/support routes.
        public_fields = {
            "users": "id,email_normalized,display_name",
            "organizations": "id,public_id,status",
            "projects": "id,organization_id,project_public_id,name,description,status,created_at,updated_at,archived_at",
            "organization_memberships": "id,organization_id,user_id,role,status",
            "project_memberships": "id,organization_id,project_id,user_id,role,status",
        }
        with engine.begin() as admin:
            verify_connection_identity(
                admin,
                database=database,
                admin_role=context["admin_base_role"],
                project_ref=context["project_ref"],
            )
            admin.execute(text(f"GRANT USAGE ON SCHEMA tasker, tasker_authority TO {runtime}"))
            admin.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA tasker TO {runtime}"))
            admin.execute(text(f"REVOKE INSERT, UPDATE, DELETE ON tasker.__drizzle_migrations FROM {runtime}"))
            for function in AUTHORITIES:
                admin.execute(text(f"GRANT EXECUTE ON FUNCTION tasker_authority.{function} TO {runtime}"))
            for table, fields in public_fields.items():
                admin.execute(text(f"GRANT SELECT ({fields}) ON public.{table} TO {runtime}"))
    finally:
        engine.dispose()
    env.pop("PDO_TASKER_MIGRATION_DATABASE_URL", None)
    return lane_receipt.load_role_state(run_dir)


def _node_database_url(base, username: str, password: str, ca_file: Path, *, pooler_project_ref: str | None = None) -> str:
    host = base.host
    database_username = username
    query = f"sslmode=verify-full&sslrootcert={quote(str(ca_file), safe='')}"
    if pooler_project_ref:
        database_username = f"{username}.{pooler_project_ref}"
        query += "&channel_binding=prefer"
    return (
        f"postgresql://{database_username}:{quote(password)}@{host}:{base.port or 5432}/{base.database}"
        f"?{query}"
    )


# ---------------- Legacy direct role provisioning (preserved behavior) ----------------

def provision_tasker(database: str, fixture_url: str, env: dict, ca_file: Path):
    migration, runtime = role_names(database)
    base_url = make_url(normalize_database_url(fixture_url))
    if base_url.database != database or base_url.host != urlsplit(os.environ["PDO_TEST_DATABASE_ADMIN_URL"]).hostname:
        raise RuntimeError("Tasker role provisioning received the wrong database URL.")
    migration_password, runtime_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    engine = create_engine(base_url, hide_parameters=True)
    with engine.connect() as admin:
        admin_name = admin.scalar(text("SELECT current_user"))
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", admin_name):
        raise RuntimeError("Unexpected disposable database administrator.")
    expiration = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    manage_dev_roles(f"""
        CREATE ROLE {migration} LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
          PASSWORD '{migration_password}' VALID UNTIL '{expiration}';
        CREATE ROLE {runtime} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
          PASSWORD '{runtime_password}' VALID UNTIL '{expiration}';
        GRANT {migration} TO "{admin_name}" WITH INHERIT TRUE, SET TRUE;
    """)
    with engine.begin() as admin:
        admin.execute(text(f"CREATE SCHEMA tasker AUTHORIZATION {migration}"))
        admin.execute(text("REVOKE ALL ON SCHEMA tasker FROM PUBLIC"))
        admin.execute(text(f"GRANT USAGE ON SCHEMA public TO {migration}, {runtime}"))
        for table in ("users", "organizations", "projects", "auth_sessions"):
            admin.execute(text(f"GRANT REFERENCES (id) ON public.{table} TO {migration}"))
    env["PDO_TASKER_MIGRATION_DATABASE_URL"] = _node_database_url(base_url, migration, migration_password, ca_file)
    env["PDO_TASKER_DATABASE_URL"] = _node_database_url(base_url, runtime, runtime_password, ca_file)
    subprocess.run(["node", "dist/migrate.js"], cwd=TASKER, env=env, check=True)

    # The serving role gets Tasker data, four exact definer functions and
    # the project metadata required by donor list/detail/support routes.
    public_fields = {
        "users": "id,email_normalized,display_name",
        "organizations": "id,public_id,status",
        "projects": "id,organization_id,project_public_id,name,description,status,created_at,updated_at,archived_at",
        "organization_memberships": "id,organization_id,user_id,role,status",
        "project_memberships": "id,organization_id,project_id,user_id,role,status",
    }
    with engine.begin() as admin:
        admin.execute(text(f"GRANT USAGE ON SCHEMA tasker, tasker_authority TO {runtime}"))
        admin.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA tasker TO {runtime}"))
        admin.execute(text(f"REVOKE INSERT, UPDATE, DELETE ON tasker.__drizzle_migrations FROM {runtime}"))
        for function in AUTHORITIES:
            admin.execute(text(f"GRANT EXECUTE ON FUNCTION tasker_authority.{function} TO {runtime}"))
        for table, fields in public_fields.items():
            admin.execute(text(f"GRANT SELECT ({fields}) ON public.{table} TO {runtime}"))
    engine.dispose()
    env.pop("PDO_TASKER_MIGRATION_DATABASE_URL")


def seed(env: dict):
    identity = SqlAlchemyIdentityStore(env["PDO_DATABASE_URL"])
    password = secrets.token_urlsafe(24)
    users = {
        role: identity.create_user(email=f"{role}@pdo-tasker.test", display_name=f"Tasker {role.title()}")
        for role in ("owner", "viewer", "outsider")
    }
    for role, user in users.items():
        identity.add_password_credential(
            user_id=user["id"],
            email_normalized=f"{role}@pdo-tasker.test",
            password_hash=hash_password(password),
        )
    owner = users["owner"]
    org = identity.create_organization(name="PDO Tasker Verification", created_by_user_id=owner["id"])
    for role in ("owner", "viewer"):
        identity.add_membership(organization_id=org["id"], user_id=users[role]["id"],
                                role="owner" if role == "owner" else "member")
    project = identity.create_project(organization_id=org["id"], created_by_user_id=owner["id"], name="Tasker browser proof")
    other_org = identity.create_organization(name="Another organization", created_by_user_id=users["outsider"]["id"])
    identity.add_membership(organization_id=other_org["id"], user_id=users["outsider"]["id"], role="owner")
    other_project = identity.create_project(organization_id=other_org["id"], created_by_user_id=users["outsider"]["id"],
                                            name="Another project")
    for role in ("owner", "viewer"):
        identity.ensure_project_membership(organization_id=org["id"], project_id=project["id"],
                                          user_id=users[role]["id"], role=role)
    env.update({
        "PDO_TASKER_TEST_PASSWORD": password,
        "PDO_TASKER_TEST_ORGANIZATION": org["public_id"],
        "PDO_TASKER_TEST_PROJECT": project["project_public_id"],
        "PDO_TASKER_TEST_OTHER_ORGANIZATION": other_org["public_id"],
        "PDO_TASKER_TEST_OTHER_PROJECT": other_project["public_id"],
    })


def wait_for(url: str, process, label: str):
    deadline = time.monotonic() + 90
    last_status = "unreachable"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{label} exited before readiness.")
        try:
            with urlopen(url, timeout=5) as response:
                if response.status == 200:
                    return
        except HTTPError as error:
            last_status = str(error.code)
        except (URLError, TimeoutError):
            pass
        time.sleep(1)
    raise RuntimeError(f"{label} never became ready ({last_status}).")


def stop(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _port_available(port: int) -> bool:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def assert_tasker_ports_free(ports: tuple[int, ...] = TASKER_PORTS) -> None:
    occupied = [str(port) for port in ports if not _port_available(port)]
    if occupied:
        raise _fail("Tasker verification requires free loopback ports 8845,8846,8847,8848,8806.")


def remaining_listener_ports(ports: tuple[int, ...] = TASKER_PORTS) -> list[int]:
    return [port for port in ports if not _port_available(port)]


def _validate_windows_evidence_dir(env: dict, run_dir: Path) -> Path:
    raw = (env.get("PDO_TASKER_EVIDENCE_DIR") or "").strip()
    if not raw:
        raise _fail("Windows Tasker lane requires an explicit fresh per-run PDO_TASKER_EVIDENCE_DIR.")
    evidence = Path(raw)
    try:
        resolved = evidence.resolve()
        run_resolved = run_dir.resolve()
        relative = resolved.relative_to(run_resolved)
    except Exception:
        raise _fail("Windows Tasker lane evidence directory must be inside the wrapper-created run directory.") from None
    if not relative.parts or resolved == run_resolved:
        raise _fail("Windows Tasker lane evidence directory must be a fresh subdirectory inside the run directory.")
    local_app_data = env.get("LOCALAPPDATA") or os.environ.get("LOCALAPPDATA") or ""
    if local_app_data:
        shared_default = (Path(local_app_data) / "PDO" / "tasker-pilot" / "verification").resolve()
        if resolved == shared_default:
            raise _fail("Windows Tasker lane refuses the shared default evidence directory.")
    if evidence.exists():
        raise _fail("Windows Tasker lane refuses a pre-existing or reused evidence directory.")
    return evidence


def _spawn_redacted_process(label: str, arguments: list[str], folder: Path, process_env: dict, evidence: Path, secrets_list: list[str]):
    log_path = evidence / f"{label}.log"
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        arguments,
        cwd=folder,
        env=process_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    def pump():
        try:
            if process.stdout is not None:
                for line in process.stdout:
                    log_handle.write(_redact(line, secrets_list))
                    log_handle.flush()
        finally:
            log_handle.close()

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    return process, reader


def _verify_direct(database: str):
    role_names(database)
    env = os.environ.copy()
    fixture_url = env["PDO_TEST_DATABASE_URL"]
    evidence = Path(env.get("PDO_TASKER_EVIDENCE_DIR") or Path(os.environ["LOCALAPPDATA"])
                    / "PDO" / "tasker-pilot" / "verification")
    evidence.mkdir(parents=True, exist_ok=True)
    env.update({
        "PDO_DATABASE_URL": fixture_url,
        "PDO_MIGRATION_DATABASE_URL": fixture_url,
        "PDO_INTERNAL_OPEN": "0",
        "PDO_SINGLE_OWNER": "0",
        "PDO_ALLOWED_ORIGINS": WEB_ORIGIN,
        "PDO_TASKER_BRIDGE_SECRET": secrets.token_urlsafe(36),
        "PDO_TASKER_AUTHORITY_ORIGIN": API_ORIGIN,
        "PDO_TASKER_PUBLIC_ORIGIN": TASKER_ORIGIN,
        "PDO_TASKER_WEB_ORIGIN": WEB_ORIGIN,
        "PDO_TASKER_MOVE_ENABLED": "1",
        "PDO_TASKER_TELEMETRY": "console",
        "VITE_PDO_TASKER_ORIGIN": TASKER_ORIGIN,
        "VITE_PDO_API_ORIGIN": API_ORIGIN,
        "PDO_E2E_BASE_URL": WEB_ORIGIN,
        "PDO_TASKER_EVIDENCE_DIR": str(evidence),
    })
    secrets_list = _secret_values(env)
    try:
        if env.pop("PDO_TASKER_BROWSER_ONLY", "") != "1":
            subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_tasker_authorization.py",
                            "tests/test_auth_session_tenancy.py"], cwd=API, env=env, check=True)
        provision_tasker(database, fixture_url, env, supabase_ca_file(evidence))
        for key in ("SUPABASE_ACCESS_TOKEN", "PDO_DEV_DATABASE_URL", "PDO_PROD_DATABASE_URL", "PDO_TEST_DATABASE_ADMIN_URL"):
            env.pop(key, None)
        seed(env)
        with ExitStack() as cleanup:
            def launch(label, arguments, folder, process_env=env):
                process, reader = _spawn_redacted_process(label, arguments, folder, process_env, evidence, secrets_list)
                def cleanup_process(p=process, r=reader):
                    stop(p)
                    r.join(timeout=15)
                cleanup.callback(cleanup_process)
                return process

            api = launch("pdo-api", [sys.executable, "-m", "app.cli", "--port", "8846", "--mcp-http-port",
                                     "8847", "--mcp-sse-port", "8848", "--data-dir", str(evidence / "api-data"),
                                     "--upload-dir", str(evidence / "uploads")], API)
            tasker_env = {key: value for key, value in env.items()
                          if not key.startswith(("PDO_DATABASE_", "PDO_MIGRATION_", "PDO_TEST_", "PDO_TASKER_TEST_"))}
            engine = launch("tasker", ["node", "dist/pdo-server.js"], TASKER, tasker_env)
            web_env = {key: value for key, value in env.items()
                       if not key.startswith(("PDO_DATABASE_", "PDO_TASKER_", "PDO_MIGRATION_", "PDO_TEST_"))}
            browser = launch("pdo-web", ["node", "node_modules/vite/bin/vite.js", "--host",
                                         "127.0.0.1", "--port", "8806", "--strictPort"], WEB, web_env)
            wait_for(f"{API_ORIGIN}/healthz", api, "PDO API")
            wait_for(f"{TASKER_ORIGIN}/ready", engine, "PDO Tasker")
            wait_for(WEB_ORIGIN, browser, "PDO web")
            subprocess.run(["node", "node_modules/@playwright/test/cli.js", "test", "tests/e2e/pdo-tasker.spec.ts",
                            "--workers=1", "--trace=off", "--reporter=line",
                            f"--output={evidence / 'playwright'}"], cwd=ROOT, env=env, check=True)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"Verification command exited with status {error.returncode}.") from None


def _verify_windows(database: str):
    role_names(database)
    env = dict(os.environ)
    fixture_url = env.get("PDO_TEST_DATABASE_URL", "").strip()
    if not fixture_url:
        raise _fail("Windows Tasker lane requires PDO_TEST_DATABASE_URL.")
    context = validate_windows_tasker_target(database, fixture_url, env)
    assert_tasker_ports_free()
    env["PDO_TASKER_PORT"] = "8845"
    env["PDO_TASKER_LISTEN_ALL"] = "0"
    env["PDO_INTERNAL_OPEN"] = "0"
    env["PDO_SINGLE_OWNER"] = "0"
    env["PDO_ALLOWED_ORIGINS"] = WEB_ORIGIN
    env["PDO_TASKER_BRIDGE_SECRET"] = secrets.token_urlsafe(36)
    env["PDO_TASKER_AUTHORITY_ORIGIN"] = API_ORIGIN
    env["PDO_TASKER_PUBLIC_ORIGIN"] = TASKER_ORIGIN
    env["PDO_TASKER_WEB_ORIGIN"] = WEB_ORIGIN
    env["PDO_TASKER_MOVE_ENABLED"] = "1"
    env["PDO_TASKER_TELEMETRY"] = "console"
    env["VITE_PDO_TASKER_ORIGIN"] = TASKER_ORIGIN
    env["VITE_PDO_API_ORIGIN"] = API_ORIGIN
    env["PDO_E2E_BASE_URL"] = WEB_ORIGIN
    secrets_list = _secret_values(env)
    # First validate the fresh evidence directory before any SQL/database operation.
    evidence = _validate_windows_evidence_dir(env, context["run_dir"])
    evidence.mkdir(parents=True, exist_ok=False)
    env["PDO_TASKER_EVIDENCE_DIR"] = str(evidence)
    context["evidence_dir"] = str(evidence)
    # First SQL operation is the validated fixture connection identity/TLS check.
    _first_sql_identity(context)
    initialize_tasker_role_custody(database, env, context)
    child_env = env.copy()
    child_env.update({
        "PDO_TEST_DATABASE_URL": fixture_url,
        "PDO_DATABASE_URL": fixture_url,
        "PDO_MIGRATION_DATABASE_URL": fixture_url,
        "PDO_TEST_DATABASE_LANE": lane_receipt.WINDOWS_DEV_POOLER_LANE,
        "PDO_TASKER_PORT": "8845",
        "PDO_TASKER_LISTEN_ALL": "0",
    })
    for key in ("SUPABASE_ACCESS_TOKEN", "PDO_TEST_DATABASE_ADMIN_URL", "PDO_DEV_DATABASE_URL", "PDO_PROD_DATABASE_URL"):
        child_env.pop(key, None)
    try:
        if child_env.pop("PDO_TASKER_BROWSER_ONLY", "") != "1":
            _run_capture_redacted(
                [sys.executable, "-m", "pytest", "-q", "tests/test_tasker_authorization.py", "tests/test_auth_session_tenancy.py"],
                API,
                child_env,
                secrets_list,
                log_path=evidence / "early-pytest.log",
                stage="early pytest",
            )
        provision_tasker_windows(database, fixture_url, env, context["ca_file"], context)
    except Exception as exc:
        safe_reason = _redact(str(exc), secrets_list)
        raise _fail(f"Tasker Windows verification failed: {safe_reason}") from None
    env.update({
        "PDO_DATABASE_URL": fixture_url,
        "PDO_MIGRATION_DATABASE_URL": fixture_url,
        "PDO_TASKER_PORT": "8845",
        "PDO_TASKER_LISTEN_ALL": "0",
    })
    for key in ("SUPABASE_ACCESS_TOKEN", "PDO_DEV_DATABASE_URL", "PDO_PROD_DATABASE_URL", "PDO_TEST_DATABASE_ADMIN_URL"):
        env.pop(key, None)
    secrets_list = _secret_values(env)
    processes: dict[str, subprocess.Popen] = {}
    readers: list[threading.Thread] = []
    failure = None
    try:
        seed(env)
        with ExitStack() as cleanup:
            def launch(label, arguments, folder, process_env=env):
                process, reader = _spawn_redacted_process(label, arguments, folder, process_env, evidence, secrets_list)
                processes[label] = process
                readers.append(reader)
                def cleanup_process(p=process, r=reader):
                    stop(p)
                    r.join(timeout=15)
                cleanup.callback(cleanup_process)
                return process

            api = launch("pdo-api", [sys.executable, "-m", "app.cli", "--port", "8846", "--mcp-http-port",
                                     "8847", "--mcp-sse-port", "8848", "--data-dir", str(evidence / "api-data"),
                                     "--upload-dir", str(evidence / "uploads")], API)
            tasker_env = {key: value for key, value in env.items()
                          if not key.startswith(("PDO_DATABASE_", "PDO_MIGRATION_", "PDO_TEST_", "PDO_TASKER_TEST_"))}
            tasker_env["PDO_TASKER_PORT"] = "8845"
            tasker_env["PDO_TASKER_LISTEN_ALL"] = "0"
            engine = launch("tasker", ["node", "dist/pdo-server.js"], TASKER, tasker_env)
            web_env = {key: value for key, value in env.items()
                       if not key.startswith(("PDO_DATABASE_", "PDO_TASKER_", "PDO_MIGRATION_", "PDO_TEST_"))}
            browser = launch("pdo-web", ["node", "node_modules/vite/bin/vite.js", "--host",
                                         "127.0.0.1", "--port", "8806", "--strictPort"], WEB, web_env)
            wait_for(f"{API_ORIGIN}/healthz", api, "PDO API")
            wait_for(f"{TASKER_ORIGIN}/ready", engine, "PDO Tasker")
            wait_for(WEB_ORIGIN, browser, "PDO web")
            _run_capture_redacted(
                ["node", "node_modules/@playwright/test/cli.js", "test", "tests/e2e/pdo-tasker.spec.ts",
                 "--workers=1", "--trace=off", "--reporter=line", f"--output={evidence / 'playwright'}"],
                ROOT,
                env,
                secrets_list,
                log_path=evidence / "playwright.log",
                stage="Playwright",
            )
    except Exception as exc:
        failure = exc
    finally:
        remaining = remaining_listener_ports()
        for reader in readers:
            reader.join(timeout=10)
        exit_states = {label: (process.poll() is not None) for label, process in processes.items()}
        cleanup_record = {
            "ports": list(TASKER_PORTS),
            "remaining_listeners": remaining,
            "processes_exited": exit_states,
            "evidence_dir": str(evidence),
            "run_dir": str(context["run_dir"]),
            "role_state_path": str(context["role_state_path"]),
        }
        lane_receipt._write_json_atomic(evidence / "tasker-cleanup.json", cleanup_record)
        if remaining and failure is None:
            failure = _fail("Tasker cleanup left loopback listeners open.")
    if failure is not None:
        safe_reason = _redact(str(failure), secrets_list)
        if isinstance(failure, RuntimeError) and str(failure).startswith(("Tasker ", "Verification ", "Tasker connection", "Windows Tasker")):
            raise RuntimeError(safe_reason) from None
        raise _fail(f"Tasker Windows verification failed: {safe_reason}") from None


def verify(database: str):
    lane = (os.environ.get(lane_receipt.LANE_ENV) or "").strip().lower()
    if lane == lane_receipt.WINDOWS_DEV_POOLER_LANE:
        _verify_windows(database)
    else:
        _verify_direct(database)


# ---------------- Windows role cleanup recovery (public always-locking entry) ----------------

def _cleanup_admin_context(run_dir: Path) -> tuple[str, Path]:
    raw = (os.environ.get(lane_receipt.ADMIN_URL_ENV) or "").strip()
    if not raw:
        raise _fail("Tasker cleanup requires the existing direct Dev admin input.")
    ca_path = run_dir / lane_receipt.CA_NAME
    if not ca_path.is_file():
        raise _fail("Tasker cleanup requires this run's pinned CA file.")
    try:
        lane_receipt.validate_ca_file(ca_path)
        if (urlsplit(raw).hostname or "").lower() == lane_receipt.WINDOWS_DEV_POOLER_HOST:
            raise _fail("Tasker cleanup requires direct admin input, not a pooler admin URL.")
        derived = lane_receipt.derive_pooler_admin_url(raw, ca_path)
        lane_receipt.validate_windows_dev_pooler_admin_url(derived)
    except RuntimeError as exc:
        if str(exc).startswith("Tasker cleanup"):
            raise
        raise _fail("Tasker cleanup admin input validation failed.") from None
    except Exception:
        raise _fail("Tasker cleanup admin input validation failed.") from None
    return derived, ca_path


def _role_state_entry(run_dir: Path, name: str) -> dict:
    return dict(lane_receipt.load_role_state(run_dir)["roles"][name])


def _reconcile_and_drop_roles(admin, run_dir: Path, database: str, expected_names: list[str], initial_rows: dict, drop_runner=None):
    if drop_runner is None:
        drop_runner = manage_dev_roles_result
    rows = {name: initial_rows.get(name) for name in expected_names}
    for name in ("pdo_tasker_runtime", "pdo_tasker_migrate"):
        expected_name = next((item for item in expected_names if item.startswith(name + "_")), None)
        if not expected_name:
            continue
        role_name = expected_name
        entry = _role_state_entry(run_dir, role_name)
        state = entry.get("state")
        row = rows.get(role_name)
        classification = _classify_role_row(row, entry)
        should_drop = False
        if state in ("never_created", "dropped_verified_absent"):
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, state, catalog_absence_verified=True, last_checked_at=lane_receipt.utc_now())
            else:
                lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="terminal_role_present_in_catalog")
            continue
        if state == "blocked_preexisting_role" or (isinstance(state, str) and state.startswith("blocked_")):
            # No destructive cleanup or automatic terminalization for blocked roles.
            continue
        if state == "intent":
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "never_created", catalog_absence_verified=True)
            elif classification == "foreign":
                lane_receipt.set_role_state(run_dir, role_name, "blocked_foreign_role", reason_code="unexpected_role_before_dispatch")
            else:
                lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="unexpected_role_before_dispatch")
            continue
        if state in ("creating", "create_ambiguous"):
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "create_ambiguous", reason_code="create_outcome_unknown_absent")
                continue
            elif classification == "owned":
                lane_receipt.set_role_state(run_dir, role_name, "present_verified", attributes_verified=True)
                entry = _role_state_entry(run_dir, role_name)
                should_drop = True
            elif classification == "foreign":
                lane_receipt.set_role_state(run_dir, role_name, "blocked_foreign_role", reason_code="foreign_or_missing_role_tag")
                continue
            else:
                lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="role_attributes_unverifiable")
                continue
        elif state == "present_verified":
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "dropped_verified_absent", catalog_absence_verified=True)
                continue
            if classification != "owned":
                lane_receipt.set_role_state(
                    run_dir, role_name,
                    "blocked_foreign_role" if classification == "foreign" else "blocked_unverifiable_role",
                    reason_code="drop_ownership_not_verified",
                )
                continue
            should_drop = True
        elif state == "dropping":
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "dropped_verified_absent", catalog_absence_verified=True)
            elif classification == "owned":
                lane_receipt.set_role_state(run_dir, role_name, "drop_ambiguous", reason_code="drop_outcome_unknown_present")
            else:
                lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="drop_ownership_unverifiable")
            continue
        elif state == "drop_failed":
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "dropped_verified_absent", catalog_absence_verified=True)
                continue
            if classification != "owned":
                lane_receipt.set_role_state(
                    run_dir, role_name,
                    "blocked_foreign_role" if classification == "foreign" else "blocked_unverifiable_role",
                    reason_code="drop_retry_ownership_unverifiable",
                )
                continue
            should_drop = True
        elif state == "drop_ambiguous":
            if classification == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "dropped_verified_absent", catalog_absence_verified=True)
            elif classification == "owned":
                # Unknown drop outcome with role present: leave pending and never re-drop.
                continue
            else:
                lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="drop_ambiguous_foreign_tag")
            continue
        else:
            continue
        if should_drop:
            lane_receipt.set_role_state(run_dir, role_name, "dropping")
            result = drop_runner(f"DROP ROLE {role_name}")
            after_rows = _catalog_role_rows(admin, [role_name])
            rows[role_name] = after_rows.get(role_name)
            after = _classify_role_row(rows[role_name], entry)
            if after == "absent":
                lane_receipt.set_role_state(run_dir, role_name, "dropped_verified_absent", catalog_absence_verified=True)
            elif after == "owned":
                status = result.get("status")
                if status == "settled_failure":
                    lane_receipt.set_role_state(
                        run_dir, role_name, "drop_failed",
                        reason_code="drop_settled_failure",
                        settled_drop_failure=True,
                        drop_response=status,
                    )
                elif status == "ambiguous":
                    lane_receipt.set_role_state(run_dir, role_name, "drop_ambiguous", reason_code="drop_outcome_ambiguous", drop_response=status)
                else:
                    lane_receipt.set_role_state(run_dir, role_name, "drop_failed", reason_code="drop_response_present_after_success", drop_response=status)
            else:
                lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="post_drop_tag_or_attributes_changed")
    return rows


def cleanup_tasker_roles(run_dir: Path, database: str) -> tuple[int, dict]:
    run_dir = Path(run_dir)
    lock = lane_receipt.LiveRunLock(run_dir)
    try:
        lock.acquire(blocking=False)
    except lane_receipt.RunLockBusy:
        return 1, {"status": "blocked_handoff", "reason": "active_run_lock_held", "databases": []}
    try:
        try:
            receipt = lane_receipt.load_receipt(run_dir)
            entry = receipt.get("databases", {}).get(database)
            if not isinstance(entry, dict):
                return 1, {"status": "refused", "reason": "database_not_in_receipt"}
            expected = lane_receipt.expected_tag(receipt)
            if receipt.get("lane") != lane_receipt.WINDOWS_DEV_POOLER_LANE or entry.get("purpose") != "tasker" or entry.get("tag") != expected:
                return 1, {"status": "refused", "reason": "receipt_identity_mismatch"}
            if entry.get("state") not in lane_receipt.TERMINAL_STATES:
                return 1, {"status": "blocked_handoff", "reason": "database_not_terminal", "database_state": entry.get("state")}
            try:
                state = lane_receipt.load_role_state(run_dir)
                lane_receipt.validate_role_state_identity(state, receipt)
            except Exception:
                return 1, {"status": "refused", "reason": "role_state_identity_mismatch"}
            if state.get("database_name") != database or state.get("selection") != "harness:tasker":
                return 1, {"status": "refused", "reason": "role_state_identity_mismatch"}
            expected_names = list(role_names(database))
            if set(state.get("roles", {}).keys()) != set(expected_names):
                return 1, {"status": "refused", "reason": "role_state_role_set_mismatch"}
            try:
                admin_url, _ca_path = _cleanup_admin_context(run_dir)
            except Exception as exc:
                return 1, {"status": "blocked_handoff", "reason": "admin_input_invalid", "error_type": type(exc).__name__}
            try:
                admin_parts = urlsplit(admin_url)
                admin_username = admin_parts.username or ""
                if "." not in admin_username:
                    raise _fail("Tasker admin role binding is invalid.")
                admin_base_role, project_ref = admin_username.rsplit(".", 1)
                if project_ref != lane_receipt.WINDOWS_DEV_PROJECT_REF or not admin_base_role:
                    raise _fail("Tasker admin role binding is invalid.")
            except Exception as exc:
                return 1, {"status": "blocked_handoff", "reason": "admin_input_invalid", "error_type": type(exc).__name__}
            with _admin_connection(admin_url) as admin:
                _verify_admin_connection(admin, {
                    "admin_url": admin_url,
                    "admin_base_role": admin_base_role,
                    "project_ref": project_ref,
                })
                if _catalog_database_exists(admin, database):
                    return 1, {"status": "blocked_handoff", "reason": "database_catalog_present"}
                initial_rows = _catalog_role_rows(admin, expected_names)
                try:
                    _reconcile_and_drop_roles(admin, run_dir, database, expected_names, initial_rows)
                except Exception as exc:
                    return 1, {"status": "blocked_handoff", "reason": "role_cleanup_error", "error_type": type(exc).__name__}
                final_rows = _catalog_role_rows(admin, expected_names)
                for role_name, row in final_rows.items():
                    if row is not None:
                        current = _role_state_entry(run_dir, role_name)
                        if current.get("state") in lane_receipt.ROLE_TERMINAL_STATES:
                            lane_receipt.set_role_state(run_dir, role_name, "blocked_unverifiable_role", reason_code="role_present_at_final_check")
            verify = lane_receipt.verify_role_state(run_dir)
            binding = lane_receipt.role_state_terminal_binding(run_dir)
            success = bool(
                verify.get("terminal")
                and binding.get("roles_terminal")
                and binding.get("database_terminal")
                and binding.get("terminal_digest")
            )
            database_outcome = {
                "state": entry.get("state"),
                "terminal": True,
                "catalog_absent": True,
                "receipt_sha256": binding.get("database_receipt_sha256"),
            }
            role_outcome = {
                "status": "terminal" if verify.get("terminal") else "blocked_handoff",
                "terminal": bool(verify.get("terminal")),
                "roles": verify.get("roles", {}),
                "pending": verify.get("pending", {}),
                "role_state_path": str(lane_receipt.role_state_path(run_dir)),
                "role_state_sha256": binding.get("role_state_sha256"),
                "database_receipt_sha256": binding.get("database_receipt_sha256"),
                "terminal_digest": binding.get("terminal_digest"),
                "expected_roles_catalog_absent": all(final_rows.get(name) is None for name in expected_names),
            }
            result = {
                "schema_version": lane_receipt.HARNESS_RESULT_SCHEMA,
                "phase": "role_cleanup",
                "outcome": "complete" if success else "failed",
                "status": "terminal" if success else "blocked_handoff",
                "run_id": state.get("run_id"),
                "lane": state.get("lane"),
                "selection": state.get("selection"),
                "database_name": database,
                "run_dir": str(run_dir),
                "receipt_path": str(lane_receipt.receipt_path(run_dir)),
                "tasker_evidence_dir": str(run_dir / "tasker-evidence") if (run_dir / "tasker-evidence").exists() else None,
                "database_outcome": database_outcome,
                "role_outcome": role_outcome,
                "cleanup": {
                    "attempted": True,
                    "database_state": entry.get("state"),
                    "role_state": "terminal" if success else "pending_or_blocked",
                    "secondary_failure": None,
                },
                "primary_failure": None if success else {
                    "stage": "role_cleanup",
                    "error_type": "ReceiptError",
                    "return_code": None,
                    "reason": _redact("role cleanup requires exact terminal catalog proof"),
                },
                "terminal_digest": binding.get("terminal_digest"),
                "database_receipt_sha256_final": binding.get("database_receipt_sha256"),
                "role_state_sha256": binding.get("role_state_sha256"),
                "finished_at": lane_receipt.utc_now(),
            }
            try:
                lane_receipt._write_json_atomic(run_dir / "tasker-role-cleanup-result.json", result)
            except Exception as exc:
                write_failure = {
                    "stage": "result",
                    "error_type": type(exc).__name__,
                    "return_code": None,
                    "reason": _redact("role cleanup result could not be durably written"),
                }
                result["outcome"] = "failed"
                result["status"] = "blocked_handoff"
                result["primary_failure"] = write_failure
                result["terminal_digest"] = None
                return 1, result
            return (0 if success else 1), result
        except Exception as exc:
            return 1, {"status": "blocked_handoff", "reason": "role_cleanup_error", "error_type": type(exc).__name__}
    finally:
        lock.release()


def _read_result_document(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        raw = Path(path).read_text(encoding="utf-8-sig")
        payload = json.loads(raw)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _result_identity(payload: dict | None) -> dict | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("schema_version") != lane_receipt.HARNESS_RESULT_SCHEMA:
        return None
    lane = payload.get("lane")
    selection = payload.get("selection")
    run_id = payload.get("run_id")
    database_name = payload.get("database_name")
    if lane != lane_receipt.WINDOWS_DEV_POOLER_LANE:
        return None
    if selection != "harness:tasker":
        return None
    if not isinstance(run_id, str) or not run_id:
        return None
    if not isinstance(database_name, str) or not database_name:
        return None
    return {"lane": lane, "selection": selection, "run_id": run_id, "database_name": database_name}


def _valid_sha256(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _same_path(left, right) -> bool:
    try:
        return os.path.normcase(str(Path(left).resolve(strict=False))) == os.path.normcase(str(Path(right).resolve(strict=False)))
    except Exception:
        return False


def _safe_failure(payload, default_stage: str, default_reason: str) -> dict:
    value = payload if isinstance(payload, dict) else {}
    stage = value.get("stage") if isinstance(value.get("stage"), str) and value.get("stage") else default_stage
    error_type = value.get("error_type") if isinstance(value.get("error_type"), str) and value.get("error_type") else "ReceiptError"
    return_code = value.get("return_code") if isinstance(value.get("return_code"), int) else None
    reason = value.get("reason") if isinstance(value.get("reason"), str) and value.get("reason") else default_reason
    return {
        "stage": _redact(str(stage))[:80],
        "error_type": _redact(str(error_type))[:120],
        "return_code": return_code,
        "reason": _redact(str(reason))[:500],
    }


def _actual_run_terminal_proof(wrapper_identity: dict, wrapper_run_dir: str) -> dict | None:
    run_dir = Path(wrapper_run_dir)
    if not run_dir.is_dir():
        return None
    lock = lane_receipt.LiveRunLock(run_dir)
    try:
        lock.acquire(blocking=False)
    except lane_receipt.RunLockBusy:
        return None
    try:
        receipt = lane_receipt.load_receipt(run_dir)
        state = lane_receipt.load_role_state(run_dir)
        identity = lane_receipt.validate_role_state_identity(state, receipt)
        if identity.get("run_id") != wrapper_identity["run_id"]:
            return None
        if identity.get("lane") != wrapper_identity["lane"]:
            return None
        if identity.get("selection") != wrapper_identity["selection"]:
            return None
        if identity.get("database_name") != wrapper_identity["database_name"]:
            return None
        binding = lane_receipt.role_state_terminal_binding(run_dir)
        actual_receipt_sha = hashlib.sha256(lane_receipt.receipt_path(run_dir).read_bytes()).hexdigest()
        actual_role_state_sha = hashlib.sha256(lane_receipt.role_state_path(run_dir).read_bytes()).hexdigest()
        if binding.get("database_receipt_sha256") != actual_receipt_sha:
            return None
        if binding.get("role_state_sha256") != actual_role_state_sha:
            return None
        return {
            "run_dir": run_dir,
            "binding": binding,
            "receipt_sha256": actual_receipt_sha,
            "role_state_sha256": actual_role_state_sha,
        }
    except Exception:
        return None
    finally:
        lock.release()


def _safe_cleanup_attempt(payload) -> dict | None:
    if not isinstance(payload, dict):
        return None
    exit_code = payload.get("exit_code") if isinstance(payload.get("exit_code"), int) else None
    return {
        "schema_version": _redact(str(payload.get("schema_version") or ""))[:80],
        "stage": _redact(str(payload.get("stage") or "role_cleanup"))[:80],
        "exit_code": exit_code,
        "status": (_redact(str(payload.get("status") or ""))[:80] or None),
        "reason": (_redact(str(payload.get("reason") or ""))[:300] or None),
        "stdout_sanitized": _redact(str(payload.get("stdout_sanitized") or ""))[:4000],
        "stderr_sanitized": _redact(str(payload.get("stderr_sanitized") or ""))[:4000],
    }


def combine_harness_result(wrapper_result_path: Path, cleanup_result_path: Path | None, output_path: Path, cleanup_attempt_path: Path | None = None) -> tuple[int, dict]:
    wrapper = _read_result_document(Path(wrapper_result_path))
    wrapper_identity = _result_identity(wrapper)
    output_path = Path(output_path)
    cleanup_attempt = _read_result_document(cleanup_attempt_path) if cleanup_attempt_path is not None else None
    safe_attempt = _safe_cleanup_attempt(cleanup_attempt)

    def _write_failed(reason: str, *, wrapper_payload: dict | None = None, primary_failure: dict | None = None, role_cleanup_failure: dict | None = None, cleanup_payload: dict | None = None) -> tuple[int, dict]:
        base = wrapper_payload if isinstance(wrapper_payload, dict) else {}
        base_cleanup = base.get("cleanup") if isinstance(base.get("cleanup"), dict) else {}
        failed_cleanup = dict(base_cleanup)
        failed_cleanup["role_state"] = (cleanup_payload or {}).get("cleanup", {}).get("role_state") if isinstance(cleanup_payload, dict) and isinstance((cleanup_payload or {}).get("cleanup"), dict) else None
        failed_cleanup["role_cleanup"] = (cleanup_payload or {}).get("cleanup") if isinstance(cleanup_payload, dict) and isinstance((cleanup_payload or {}).get("cleanup"), dict) else None
        failed = {
            "schema_version": lane_receipt.HARNESS_RESULT_SCHEMA,
            "phase": "combined",
            "purpose": base.get("purpose", "tasker"),
            "lane": base.get("lane"),
            "run_id": base.get("run_id"),
            "database_name": base.get("database_name"),
            "selection": base.get("selection"),
            "outcome": "failed",
            "primary_failure": primary_failure or _safe_failure(None, "combine_result", reason),
            "role_cleanup_failure": role_cleanup_failure,
            "database_outcome": base.get("database_outcome"),
            "role_outcome": (cleanup_payload or {}).get("role_outcome") if isinstance(cleanup_payload, dict) else None,
            "cleanup": failed_cleanup,
            "terminal_digest": None,
            "database_receipt_sha256_final": None,
            "role_state_sha256": None,
            "role_cleanup_result_path": str(cleanup_result_path) if cleanup_result_path and isinstance(cleanup_payload, dict) else None,
            "wrapper_result_path": str(wrapper_result_path),
            "run_dir": base.get("run_dir"),
            "receipt_path": base.get("receipt_path"),
            "tasker_evidence_dir": base.get("tasker_evidence_dir") or (str(Path(base.get("run_dir", "")) / "tasker-evidence") if isinstance(base.get("run_dir"), str) and base.get("run_dir") else None),
            "cleanup_attempt": safe_attempt,
            "body_completed": base.get("body_completed"),
            "body_stdout_captured": base.get("body_stdout_captured"),
            "started_at": base.get("started_at"),
            "finished_at": (cleanup_payload or {}).get("finished_at") if isinstance(cleanup_payload, dict) else base.get("finished_at"),
        }
        try:
            lane_receipt._write_json_atomic(output_path, failed)
        except Exception:
            return 1, {"outcome": "failed", "reason": "combined_result_write_failed"}
        return 1, failed

    if wrapper is None or wrapper_identity is None:
        return _write_failed("wrapper result malformed or identity mismatch")
    wrapper_run_dir = wrapper.get("run_dir")
    if not isinstance(wrapper_run_dir, str) or not wrapper_run_dir:
        return _write_failed("wrapper result run_dir missing", wrapper_payload=wrapper)
    if wrapper.get("phase") != "database" or wrapper.get("purpose") != "tasker":
        return _write_failed("wrapper result phase or purpose mismatch", wrapper_payload=wrapper)

    wrapper_outcome_complete = wrapper.get("outcome") == "complete"
    wrapper_primary = None
    if wrapper.get("primary_failure") is not None:
        wrapper_primary = _safe_failure(wrapper.get("primary_failure"), "phase_a", "wrapper database phase failed")
    wrapper_terminal_sha = wrapper.get("receipt_sha256_after_terminal")
    actual = _actual_run_terminal_proof(wrapper_identity, wrapper_run_dir)
    wrapper_validation_failure = None
    if wrapper_outcome_complete:
        if wrapper_primary is not None:
            wrapper_validation_failure = _safe_failure(None, "combine_result", "complete wrapper result carried a primary failure")
        elif not bool((wrapper.get("database_outcome") or {}).get("terminal")):
            wrapper_validation_failure = _safe_failure(None, "combine_result", "complete wrapper result lacks terminal database proof")
        elif actual is None:
            wrapper_validation_failure = _safe_failure(None, "combine_result", "complete wrapper result does not match exact latest receipt and role ledger")
        elif not _valid_sha256(wrapper_terminal_sha) or wrapper_terminal_sha != actual["receipt_sha256"]:
            wrapper_validation_failure = _safe_failure(None, "combine_result", "wrapper terminal receipt digest does not match latest exact run")
    else:
        if wrapper_primary is None:
            wrapper_primary = _safe_failure(None, "phase_a", "wrapper database phase failed")
        if wrapper_terminal_sha is not None:
            if not _valid_sha256(wrapper_terminal_sha):
                wrapper_validation_failure = _safe_failure(None, "combine_result", "wrapper terminal receipt digest malformed")
            elif actual is not None and wrapper_terminal_sha != actual["receipt_sha256"]:
                wrapper_validation_failure = _safe_failure(None, "combine_result", "wrapper terminal receipt digest does not match latest exact run")

    cleanup = _read_result_document(cleanup_result_path) if cleanup_result_path is not None else None
    cleanup_identity = _result_identity(cleanup)
    cleanup_same_run = False
    cleanup_reason = "role cleanup result missing or unreadable"
    cleanup_role_outcome = None
    cleanup_complete_document = False
    cleanup_proof_valid = False
    if cleanup is not None and cleanup_identity is not None and cleanup_result_path is not None:
        cleanup_run_dir = cleanup.get("run_dir")
        cleanup_expected_path = Path(wrapper_run_dir) / "tasker-role-cleanup-result.json"
        if cleanup.get("phase") != "role_cleanup":
            cleanup_reason = "role cleanup phase mismatch"
        elif cleanup_identity != wrapper_identity:
            cleanup_reason = "role cleanup run identity does not match wrapper result"
        elif not isinstance(cleanup_run_dir, str) or not cleanup_run_dir or not _same_path(cleanup_run_dir, wrapper_run_dir):
            cleanup_reason = "role cleanup run directory does not match wrapper result"
        elif not _same_path(cleanup_result_path, cleanup_expected_path):
            cleanup_reason = "role cleanup result path does not match exact run"
        else:
            cleanup_same_run = True
            cleanup_role_outcome = cleanup.get("role_outcome") if isinstance(cleanup.get("role_outcome"), dict) else None
            cleanup_complete_document = bool(
                cleanup.get("outcome") == "complete"
                and cleanup.get("status") == "terminal"
                and isinstance(cleanup_role_outcome, dict)
                and cleanup_role_outcome.get("terminal") is True
            )
            if cleanup_complete_document and actual is not None:
                binding = actual["binding"]
                cleanup_proof_valid = bool(
                    _valid_sha256(cleanup.get("database_receipt_sha256_final"))
                    and cleanup.get("database_receipt_sha256_final") == actual["receipt_sha256"]
                    and _valid_sha256(cleanup.get("role_state_sha256"))
                    and cleanup.get("role_state_sha256") == actual["role_state_sha256"]
                    and _valid_sha256(cleanup.get("terminal_digest"))
                    and cleanup.get("terminal_digest") == binding.get("terminal_digest")
                    and binding.get("terminal_digest")
                    and binding.get("roles_terminal") is True
                    and binding.get("database_terminal") is True
                    and cleanup_role_outcome.get("database_receipt_sha256") == actual["receipt_sha256"]
                    and cleanup_role_outcome.get("role_state_sha256") == actual["role_state_sha256"]
                    and cleanup_role_outcome.get("terminal_digest") == binding.get("terminal_digest")
                    and cleanup_role_outcome.get("expected_roles_catalog_absent") is True
                )
            if not cleanup_complete_document:
                cleanup_reason = "role cleanup did not reach terminal proof"
            elif not cleanup_proof_valid:
                cleanup_reason = "role cleanup proof does not match exact latest database receipt and role ledger"
    cleanup_failure = None
    attempt_nonzero = bool(
        safe_attempt is not None
        and (
            (safe_attempt.get("exit_code") is not None and safe_attempt.get("exit_code") != 0)
            or safe_attempt.get("status") in {"blocked_handoff", "refused"}
            or safe_attempt.get("reason") in {"active_run_lock_held", "admin_input_invalid", "database_not_terminal", "database_catalog_present"}
        )
    )
    if attempt_nonzero:
        cleanup_same_run = False
        cleanup_role_outcome = None
        cleanup_complete_document = False
        cleanup_proof_valid = False
        cleanup_reason = safe_attempt.get("reason") or safe_attempt.get("status") or "role cleanup attempt refused or nonzero"
    if not cleanup_proof_valid:
        if cleanup_same_run and isinstance(cleanup, dict) and cleanup.get("primary_failure") is not None:
            cleanup_failure = _safe_failure(cleanup.get("primary_failure"), "role_cleanup", cleanup_reason)
        else:
            effective_reason = cleanup_reason
            if safe_attempt is not None and attempt_nonzero:
                effective_reason = safe_attempt.get("reason") or safe_attempt.get("status") or cleanup_reason
            cleanup_failure = _safe_failure(None, "role_cleanup", effective_reason)
            if safe_attempt is not None and isinstance(safe_attempt.get("exit_code"), int):
                cleanup_failure["return_code"] = safe_attempt["exit_code"]

    if wrapper_validation_failure is not None:
        primary_failure = wrapper_validation_failure if wrapper_outcome_complete else (wrapper_primary or wrapper_validation_failure)
        role_cleanup_failure = cleanup_failure
    elif wrapper_outcome_complete:
        primary_failure = cleanup_failure if not cleanup_proof_valid else None
        role_cleanup_failure = None
    else:
        primary_failure = wrapper_primary
        role_cleanup_failure = cleanup_failure if not cleanup_proof_valid else None

    success = bool(
        wrapper_outcome_complete
        and wrapper_validation_failure is None
        and cleanup_proof_valid
        and actual is not None
        and actual["binding"].get("terminal_digest")
    )
    combined_terminal_digest = actual["binding"]["terminal_digest"] if cleanup_proof_valid and wrapper_validation_failure is None and actual is not None else None
    wrapper_cleanup_map = wrapper.get("cleanup") if isinstance(wrapper.get("cleanup"), dict) else {}
    cleanup_detail_map = cleanup.get("cleanup") if cleanup_same_run and isinstance(cleanup, dict) and isinstance(cleanup.get("cleanup"), dict) else None
    result_cleanup = dict(wrapper_cleanup_map)
    result_cleanup["role_state"] = (cleanup_detail_map or {}).get("role_state")
    result_cleanup["role_cleanup"] = cleanup_detail_map
    result = {
        "schema_version": lane_receipt.HARNESS_RESULT_SCHEMA,
        "phase": "combined",
        "purpose": wrapper.get("purpose", "tasker"),
        "lane": wrapper_identity["lane"],
        "run_id": wrapper_identity["run_id"],
        "database_name": wrapper_identity["database_name"],
        "selection": wrapper_identity["selection"],
        "outcome": "complete" if success else "failed",
        "primary_failure": primary_failure,
        "role_cleanup_failure": role_cleanup_failure,
        "database_outcome": wrapper.get("database_outcome"),
        "role_outcome": cleanup_role_outcome if cleanup_same_run else None,
        "cleanup": result_cleanup,
        "terminal_digest": combined_terminal_digest,
        "database_receipt_sha256_final": actual["receipt_sha256"] if cleanup_proof_valid and actual is not None else None,
        "role_state_sha256": actual["role_state_sha256"] if cleanup_proof_valid and actual is not None else None,
        "role_cleanup_result_path": str(cleanup_result_path) if cleanup_same_run and cleanup_result_path is not None else None,
        "wrapper_result_path": str(wrapper_result_path),
        "run_dir": wrapper_run_dir,
        "receipt_path": wrapper.get("receipt_path") or str(Path(wrapper_run_dir) / "receipt.json"),
        "tasker_evidence_dir": (cleanup.get("tasker_evidence_dir") if cleanup_same_run and isinstance(cleanup, dict) else None) or str(Path(wrapper_run_dir) / "tasker-evidence"),
        "cleanup_attempt": safe_attempt,
        "body_completed": wrapper.get("body_completed"),
        "body_stdout_captured": wrapper.get("body_stdout_captured"),
        "started_at": wrapper.get("started_at"),
        "finished_at": (cleanup.get("finished_at") if cleanup_same_run and isinstance(cleanup, dict) else None) or wrapper.get("finished_at"),
    }
    try:
        lane_receipt._write_json_atomic(output_path, result)
    except Exception:
        return 1, {"outcome": "failed", "reason": "combined_result_write_failed"}
    return (0 if success else 1), result


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("database")
    p_cleanup = sub.add_parser("cleanup")
    p_cleanup.add_argument("database")
    p_cleanup_run = sub.add_parser("cleanup-run")
    p_cleanup_run.add_argument("--run-dir", required=True)
    p_cleanup_run.add_argument("--database", required=True)
    p_combine = sub.add_parser("combine-result")
    p_combine.add_argument("--wrapper-result", required=True)
    p_combine.add_argument("--cleanup-result", default="")
    p_combine.add_argument("--cleanup-attempt-json", default="")
    p_combine.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.action == "verify":
        verify(args.database)
        return 0
    if args.action == "cleanup":
        roles = role_names(args.database)
        manage_dev_roles(f"DROP ROLE IF EXISTS {roles[1]}; DROP ROLE IF EXISTS {roles[0]};")
        return 0
    if args.action == "cleanup-run":
        code, result = cleanup_tasker_roles(Path(args.run_dir), args.database)
        print(json.dumps(result, sort_keys=True))
        return code
    if args.action == "combine-result":
        cleanup_path = Path(args.cleanup_result) if args.cleanup_result else None
        cleanup_attempt_path = Path(args.cleanup_attempt_json) if args.cleanup_attempt_json else None
        code, result = combine_harness_result(
            Path(args.wrapper_result), cleanup_path, Path(args.output), cleanup_attempt_path
        )
        print(json.dumps({"outcome": result.get("outcome"), "terminal_digest": result.get("terminal_digest")}, sort_keys=True))
        return code
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
