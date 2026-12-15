"""Test-only administration for the disposable local-runtime acceptance database."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.database import create_database_engine, dispose_cached_database_engines
from app.local_runtime_bindings import LocalRuntimeBindingService
from app.local_runtime_gateway.frames import MAX_DIAGNOSTIC_BYTES
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from pdo.local_runtime.v1 import control_pb2
from tests.postgres_support import validate_disposable_supabase_test_database_url


_ACCEPTANCE_OPT_IN = "PDO_LOCAL_RUNTIME_ACCEPTANCE"
_TEST_DATABASE_URL = "PDO_TEST_DATABASE_URL"
_BINDING_ID_PATTERN = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")
_SAFE_REASON = "acceptance revoked"
_DIAGNOSTIC_PAYLOAD = b"foundation-acceptance-echo"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-runtime-acceptance-admin",
        description="Administer only an explicitly opted-in disposable acceptance database.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    seed = commands.add_parser("seed")
    seed.add_argument("--output-mode", choices=("secret-only",), required=True)

    diagnostic = commands.add_parser("enqueue-diagnostic")
    diagnostic.add_argument("--binding-id", type=_binding_id, required=True)
    diagnostic.add_argument("--request-id", type=_request_id, required=True)

    revoke = commands.add_parser("revoke")
    revoke.add_argument("--binding-id", type=_binding_id, required=True)

    state = commands.add_parser("assert-state")
    state.add_argument("--binding-id", type=_binding_id, required=True)
    return parser


def _binding_id(value: str) -> str:
    normalized = str(value)
    if not _BINDING_ID_PATTERN.fullmatch(normalized):
        raise argparse.ArgumentTypeError("binding ID is invalid")
    return normalized


def _request_id(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (AttributeError, TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("request ID is invalid") from error


def _binding_scope(engine: Engine, binding_id: str) -> dict[str, str]:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT b.organization_id, b.project_id, b.created_by_user_id, "
                "o.public_id AS organization_public_id, "
                "p.public_id AS project_public_id "
                "FROM local_runtime_bindings b "
                "JOIN organizations o ON o.id = b.organization_id "
                "JOIN projects p ON p.id = b.project_id "
                "WHERE b.public_id = :binding_id"
            ),
            {"binding_id": binding_id},
        ).mappings().one_or_none()
    if row is None:
        raise RuntimeError("acceptance binding is unavailable")
    return {key: str(value) for key, value in row.items()}


def _service(engine: Engine) -> LocalRuntimeBindingService:
    return LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(engine))


def _seed(args: argparse.Namespace, engine: Engine) -> None:
    if args.output_mode != "secret-only":
        raise RuntimeError("acceptance output mode is invalid")
    identity = SqlAlchemyIdentityStore(engine)
    nonce = uuid.uuid4().hex
    user = identity.create_user(
        email=f"local-runtime-acceptance-{nonce}@example.test",
        display_name="Local runtime acceptance",
    )
    organization = identity.create_organization(
        name=f"Local runtime acceptance {nonce[:8]}",
        created_by_user_id=user["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Foundation acceptance",
    )
    grant = _service(engine).create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    print(grant.enrollment_secret)


def _enqueue_diagnostic(args: argparse.Namespace, engine: Engine) -> None:
    if len(_DIAGNOSTIC_PAYLOAD) > MAX_DIAGNOSTIC_BYTES:
        raise AssertionError("fixed diagnostic payload exceeds the protocol limit")
    _binding_scope(engine, args.binding_id)
    frame = control_pb2.ServerFrame(
        diagnostic_request=control_pb2.DiagnosticRequest(
            request_id=args.request_id,
            echo_payload=_DIAGNOSTIC_PAYLOAD,
        )
    )
    row = _service(engine).enqueue_server_frame(
        binding_public_id=args.binding_id,
        message_id=str(uuid.uuid4()),
        frame_kind="diagnostic_request",
        serialized_frame=frame.SerializeToString(),
    )
    _safe_json(
        {
            "binding_id": row.binding_public_id,
            "message_id": row.message_id,
            "request_id": args.request_id,
            "sequence": row.sequence,
            "status": "diagnostic_enqueued",
        }
    )


def _revoke(args: argparse.Namespace, engine: Engine) -> None:
    scope = _binding_scope(engine, args.binding_id)
    view = _service(engine).revoke_binding(
        organization_id=scope["organization_id"],
        project_id=scope["project_id"],
        binding_public_id=args.binding_id,
        actor_user_id=scope["created_by_user_id"],
        reason=_SAFE_REASON,
    )
    _safe_json(
        {
            "binding_id": view.binding_public_id,
            "status": view.status,
        }
    )


def _assert_state(args: argparse.Namespace, engine: Engine) -> None:
    scope = _binding_scope(engine, args.binding_id)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT b.status, b.last_accepted_client_sequence, "
                "b.last_accepted_client_message_id, "
                "b.last_acknowledged_server_sequence, b.next_server_sequence, "
                "(b.last_connected_at IS NOT NULL) AS ever_connected, "
                "(b.last_seen_at IS NOT NULL) AS ever_seen, "
                "(b.last_disconnected_at IS NOT NULL) AS ever_disconnected, "
                "(SELECT count(*) FROM local_runtime_client_receipts r "
                " WHERE r.binding_id = b.id) AS client_receipt_count, "
                "(SELECT count(*) FROM local_runtime_server_frames f "
                " WHERE f.binding_id = b.id) AS server_frame_count, "
                "(SELECT count(*) FROM local_runtime_server_frames f "
                " WHERE f.binding_id = b.id AND f.acknowledged_at IS NOT NULL) "
                " AS acknowledged_server_frame_count, "
                "(SELECT count(*) FROM local_runtime_server_frames f "
                " WHERE f.binding_id = b.id AND f.acknowledged_at IS NULL) "
                " AS pending_server_frame_count, "
                "(SELECT count(*) FROM local_runtime_server_frames f "
                " WHERE f.binding_id = b.id AND f.frame_kind = 'diagnostic_request') "
                " AS diagnostic_frame_count, "
                "(SELECT count(*) FROM local_runtime_server_frames f "
                " WHERE f.binding_id = b.id AND f.frame_kind = 'revoke_notice') "
                " AS revoke_frame_count "
                "FROM local_runtime_bindings b WHERE b.public_id = :binding_id"
            ),
            {"binding_id": args.binding_id},
        ).mappings().one()
    result = {
        "binding_id": args.binding_id,
        "organization_id": scope["organization_public_id"],
        "project_id": scope["project_public_id"],
        **{key: value for key, value in row.items()},
    }
    _safe_json(result)


def _safe_json(value: dict[str, object]) -> None:
    print(json.dumps(value, separators=(",", ":"), sort_keys=True))


def _dispatch(args: argparse.Namespace, engine: Engine) -> None:
    handlers = {
        "seed": _seed,
        "enqueue-diagnostic": _enqueue_diagnostic,
        "revoke": _revoke,
        "assert-state": _assert_state,
    }
    handlers[args.command](args, engine)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if os.environ.get(_ACCEPTANCE_OPT_IN) != "1":
        print("ACCEPTANCE_ADMIN_DISABLED", file=sys.stderr)
        return 1
    try:
        database_url = validate_disposable_supabase_test_database_url(
            os.environ.get(_TEST_DATABASE_URL, "")
        )
        engine = create_database_engine(database_url)
        _dispatch(args, engine)
        return 0
    except Exception:
        print("ACCEPTANCE_ADMIN_ERROR", file=sys.stderr)
        return 1
    finally:
        dispose_cached_database_engines(os.environ.get(_TEST_DATABASE_URL))


if __name__ == "__main__":
    raise SystemExit(main())
