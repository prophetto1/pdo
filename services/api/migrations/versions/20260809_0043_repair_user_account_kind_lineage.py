"""repair and validate the user account-kind migration lineage

Revision ID: 20260809_0043
Revises: 20260808_0042
"""

from __future__ import annotations

import re
from typing import NamedTuple

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection


revision = "20260809_0043"
down_revision = "20260808_0042"
branch_labels = None
depends_on = None


_TABLE = "users"
_ACCOUNT_KIND_CHECK = "ck_users_account_kind"
_TEST_ID_CHECK = "ck_users_test_id_public_id"
_TEST_ID_UNIQUE = "uq_users_test_id_public_id"
_COMPLETE = "complete"
_OBSERVED_PARTIAL = "observed-partial"


class _Constraint(NamedTuple):
    kind: str
    definition: str


def _compact_sql(definition: str) -> str:
    compact = re.sub(r"\s+", "", definition.lower().replace('"', ""))
    compact = compact.replace("::charactervarying::text", "::text")
    compact = compact.replace("::charactervarying", "::text")
    compact = compact.replace("::varchar::text", "::text")
    compact = compact.replace("::varchar", "::text")
    compact = compact.replace("]::text[]", "]")
    return compact


def _constraints(connection: Connection) -> dict[str, _Constraint]:
    rows = connection.execute(
        sa.text(
            """
            select constraint_record.conname,
                   constraint_record.contype,
                   pg_get_constraintdef(constraint_record.oid, true)
              from pg_constraint constraint_record
             where constraint_record.conrelid = 'public.users'::regclass
               and constraint_record.conname in (
                   'ck_users_account_kind',
                   'ck_users_test_id_public_id',
                   'uq_users_test_id_public_id'
               )
             order by constraint_record.conname
            """
        )
    )
    return {
        str(name): _Constraint(kind=str(kind), definition=str(definition))
        for name, kind, definition in rows
    }


def _is_varchar(column: dict[str, object], *, length: int) -> bool:
    column_type = column["type"]
    return isinstance(column_type, sa.String) and column_type.length == length


def _has_human_default(column: dict[str, object]) -> bool:
    default = str(column.get("default") or "")
    compact = _compact_sql(default).strip("()")
    return compact in {"'human'", "'human'::text"}


def _is_account_kind_check(constraint: _Constraint | None) -> bool:
    if constraint is None or constraint.kind != "c":
        return False
    return _compact_sql(constraint.definition) == (
        "check(account_kind::text=any(array['human'::text,'test'::text]))"
    )


def _is_test_id_check(constraint: _Constraint | None) -> bool:
    if constraint is None or constraint.kind != "c":
        return False
    return _compact_sql(constraint.definition) == (
        "check(account_kind::text='test'::textandtest_id_public_idisnotnullor"
        "account_kind::text='human'::textandtest_id_public_idisnull)"
    )


def _is_test_id_unique(constraint: _Constraint | None) -> bool:
    if constraint is None or constraint.kind != "u":
        return False
    return _compact_sql(constraint.definition) == "unique(test_id_public_id)"


def _classify_schema(connection: Connection) -> str:
    inspector = sa.inspect(connection)
    if not inspector.has_table(_TABLE, schema="public"):
        raise RuntimeError("User account-kind lineage repair blocked: public.users is missing")

    columns = {
        str(column["name"]): column for column in inspector.get_columns(_TABLE, schema="public")
    }
    account_kind = columns.get("account_kind")
    if account_kind is None:
        raise RuntimeError("User account-kind lineage repair blocked: account_kind is missing")
    if not _is_varchar(account_kind, length=16):
        raise RuntimeError(
            "User account-kind lineage repair blocked: account_kind is not varchar(16)"
        )
    if bool(account_kind["nullable"]):
        raise RuntimeError("User account-kind lineage repair blocked: account_kind is nullable")
    if not _has_human_default(account_kind):
        raise RuntimeError(
            "User account-kind lineage repair blocked: account_kind default is not human"
        )

    invalid_account_kinds = connection.execute(
        sa.text(
            "select count(*) from users "
            "where account_kind is null or account_kind not in ('human', 'test')"
        )
    ).scalar_one()
    if invalid_account_kinds:
        raise RuntimeError(
            "User account-kind lineage repair blocked: invalid account_kind rows exist"
        )

    constraints = _constraints(connection)
    if not _is_account_kind_check(constraints.get(_ACCOUNT_KIND_CHECK)):
        raise RuntimeError(
            "User account-kind lineage repair blocked: account_kind check is missing or unexpected"
        )

    test_id = columns.get("test_id_public_id")
    if test_id is None:
        unexpected = sorted(
            name for name in (_TEST_ID_CHECK, _TEST_ID_UNIQUE) if name in constraints
        )
        if unexpected:
            raise RuntimeError(
                "User account-kind lineage repair blocked: test-id constraints exist "
                "without test_id_public_id"
            )
        return _OBSERVED_PARTIAL

    if not _is_varchar(test_id, length=32):
        raise RuntimeError(
            "User account-kind lineage repair blocked: test_id_public_id is not varchar(32)"
        )
    if not bool(test_id["nullable"]):
        raise RuntimeError(
            "User account-kind lineage repair blocked: test_id_public_id is not nullable"
        )
    if test_id.get("default") is not None:
        raise RuntimeError(
            "User account-kind lineage repair blocked: test_id_public_id has an unexpected default"
        )
    if not _is_test_id_check(constraints.get(_TEST_ID_CHECK)):
        raise RuntimeError(
            "User account-kind lineage repair blocked: test-id check is missing or unexpected"
        )
    if not _is_test_id_unique(constraints.get(_TEST_ID_UNIQUE)):
        raise RuntimeError(
            "User account-kind lineage repair blocked: test-id uniqueness is missing or unexpected"
        )

    invalid_test_ids = connection.execute(
        sa.text(
            """
            select count(*)
              from users
             where (account_kind = 'test' and test_id_public_id is null)
                or (account_kind = 'human' and test_id_public_id is not null)
            """
        )
    ).scalar_one()
    if invalid_test_ids:
        raise RuntimeError("User account-kind lineage repair blocked: invalid test-id rows exist")
    return _COMPLETE


def _assert_complete(connection: Connection) -> None:
    state = _classify_schema(connection)
    if state != _COMPLETE:
        raise RuntimeError(
            "User account-kind lineage repair blocked: repair did not produce the complete schema"
        )


def upgrade() -> None:
    connection = op.get_bind()
    state = _classify_schema(connection)
    if state == _OBSERVED_PARTIAL:
        op.add_column(
            _TABLE,
            sa.Column("test_id_public_id", sa.String(length=32), nullable=True),
        )
        op.create_unique_constraint(
            _TEST_ID_UNIQUE,
            _TABLE,
            ["test_id_public_id"],
        )
        op.create_check_constraint(
            _TEST_ID_CHECK,
            _TABLE,
            "(account_kind = 'test' AND test_id_public_id IS NOT NULL) OR "
            "(account_kind = 'human' AND test_id_public_id IS NULL)",
        )
    _assert_complete(connection)


def downgrade() -> None:
    # Revision 0042 declares the complete schema. A downgrade to that intended
    # state must not recreate the historically observed partial database.
    _assert_complete(op.get_bind())
