"""Add immutable, typed file inspection provenance to the existing queue."""

from alembic import op
import sqlalchemy as sa

revision = "20261203_0057"
down_revision = "20261202_0056"
branch_labels = None
depends_on = None

TABLE = "agent_runtime_queue_items"

SCHEMA_SIGNATURE_SQL = """
    SELECT encode(sha256(convert_to(string_agg(kind || chr(31) || name || chr(31) || definition,
                 chr(30) ORDER BY kind COLLATE "C", name COLLATE "C"), 'UTF8')), 'hex')
    FROM (
      SELECT 'constraint' AS kind, conname::text AS name, pg_get_constraintdef(oid) AS definition
      FROM pg_constraint WHERE conrelid='agent_runtime_queue_items'::regclass AND conname=ANY(:constraints)
      UNION ALL
      SELECT 'index', c.relname::text, pg_get_indexdef(i.indexrelid)
      FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
      WHERE i.indrelid='agent_runtime_queue_items'::regclass AND c.relname=ANY(:indexes)
    ) AS shape
"""

TOOL_COLUMNS = (
    "file_tool_version", "file_tool_request_id", "file_tool_request_digest",
    "file_tool_original_issuer_user_id", "file_tool_issuer_user_id",
    "file_tool_original_source_message_db_id", "file_tool_source_message_db_id",
    "file_tool_source_message_uid", "file_tool_source_message_sequence", "file_tool_runtime_session_id",
)
TOOL_ENVELOPE = "(payload->'pdo_file_tool_v1')"
TOOL_STATE = f"({TOOL_ENVELOPE}->'state')"
TOOL_EVENTS = f"({TOOL_ENVELOPE}->'events')"
TOOL_ACTIVE = f"file_tool_version=1 AND {TOOL_STATE}->>'phase' IN ('pre_lease','active_lease')"
TOOL_PENDING = (f"file_tool_version=1 AND {TOOL_STATE}->>'phase'='terminal' "
                f"AND {TOOL_EVENTS}->-1->'projection'->>'status'='pending'")


def file_tool_checks():
    x, s, e = TOOL_ENVELOPE, TOOL_STATE, TOOL_EVENTS
    current = {"file_tool_issuer_user_id", "file_tool_source_message_db_id"}
    ordinary = " AND ".join(f"{key} IS NULL" for key in TOOL_COLUMNS)
    typed = " AND ".join(f"{key} IS NOT NULL" for key in TOOL_COLUMNS[1:] if key not in current)
    lease_keys = ("lease_id", "lease_owner_epoch", "lease_started_at", "lease_expires_at", "call_observed_at")
    keys = ("state_version", "accepted_at", "authorization_expires_at", "phase", "status", "next_deadline_at",
            *lease_keys, "terminal_reason")
    null_lease = " AND ".join(f"{s}->'{k}'='null'::jsonb" for k in lease_keys)
    def numeric(k):
        return f"({s}->>'{k}')::numeric"
    def number(k):
        return f"jsonb_typeof({s}->'{k}')='number'"
    auth, accepted = numeric("authorization_expires_at"), numeric("accepted_at")
    started, expires, observed = (numeric(k) for k in lease_keys[2:])
    uuid_pattern = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    lease = " AND ".join([
        *(f"{s}->>'{k}' ~ '{uuid_pattern}'" for k in lease_keys[:2]), *(number(k) for k in lease_keys[2:]),
        f"{started}>={accepted}", f"{observed}={started}",
        f"{expires}=least({auth},{started}+5)", f"{expires}>{started}",
    ])
    phase, status, reason = (f"{s}->>'{k}'" for k in ("phase", "status", "terminal_reason"))
    null_reason = f"{s}->'terminal_reason'='null'::jsonb"
    deadline = f"{s}->'next_deadline_at'"
    pre = (f"{phase}='pre_lease' AND {status}='queued' AND {null_lease} "
           f"AND {deadline}={s}->'authorization_expires_at' AND {null_reason}")
    active = (f"{phase}='active_lease' AND {status} IN ('starting','running') AND {lease} "
              f"AND {deadline}={s}->'lease_expires_at' AND {null_reason}")
    reasons = "('tool.authorization_expired','tool.authorization_revoked','tool.execution_interrupted','tool.unavailable','tool.read_failed')"
    terminal = (f"{phase}='terminal' AND {deadline}='null'::jsonb AND (({null_lease}) OR ({lease})) AND "
                f"(({status}='completed' AND {null_reason} AND ({lease})) OR "
                f"({status}='cancelled' AND {reason}='tool.cancelled') OR ({status}='failed' AND {reason} IN {reasons}))")
    predicates = {
        "ck_ft_current_identity": "(file_tool_issuer_user_id IS NULL OR file_tool_issuer_user_id=file_tool_original_issuer_user_id) "
                                  "AND (file_tool_source_message_db_id IS NULL OR file_tool_source_message_db_id=file_tool_original_source_message_db_id)",
        "ck_ft_scalar_identity": "file_tool_request_digest ~ '^[0-9a-f]{64}$' AND file_tool_source_message_sequence BETWEEN 0 AND 2147483647 "
                                 "AND file_tool_runtime_session_id ~ '^rt_[0-9a-f]{32}$' AND agent_name ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$' "
                                 "AND channel ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'",
        "ck_ft_envelope": (f"jsonb_typeof(payload)='object' AND NOT(payload ? 'pdo_submission_v1') AND jsonb_typeof({x})='object' "
                           f"AND {x}->>'schema'='pdo.file-tool-state.v1' AND jsonb_typeof({x}->'issuance')='object' AND jsonb_typeof({s})='object' "
                           f"AND jsonb_typeof({e})='array' AND jsonb_array_length({e}) BETWEEN 1 AND 4"),
        "ck_ft_query_state": " AND ".join([
            *(f"{s} ? '{k}'" for k in keys), number("state_version"), f"{s}->>'state_version' ~ '^[1-4]$'",
            f"{numeric('state_version')}=jsonb_array_length({e})", number("accepted_at"), number("authorization_expires_at"),
            f"{accepted}>=0", f"{auth}={accepted}+300", f"(({pre}) OR ({active}) OR ({terminal}))",
        ]),
    }
    return {"ck_ft_provenance": f"COALESCE(({ordinary}) OR (file_tool_version=1 AND {typed}),FALSE)",
            **{name: f"file_tool_version IS NULL OR COALESCE(({predicate}),FALSE)" for name, predicate in predicates.items()}}


# Each entry lists index name, key expressions, uniqueness and the exact partial predicate.
TOOL_INDEXES = (
    ("uq_ft_request", ("organization_id","chat_session_id","file_tool_original_issuer_user_id","file_tool_request_id"), True, "file_tool_version=1"),
    ("uq_ft_source", ("file_tool_original_source_message_db_id",), True, "file_tool_version=1"),
    ("uq_ft_source_uid", ("chat_session_id","file_tool_source_message_uid"), True, "file_tool_version=1"),
    ("uq_ft_call", (f"({TOOL_ENVELOPE}->'issuance'->>'tool_call_id')",), True, "file_tool_version=1"),
    ("uq_ft_active_runtime", ("file_tool_runtime_session_id",), True, TOOL_ACTIVE),
    ("ix_ft_due", (f"(({TOOL_STATE}->>'next_deadline_at')::numeric)", "id"), False, TOOL_ACTIVE),
    ("ix_ft_snapshot", ("organization_id","chat_session_id","created_at","id"), False, "file_tool_version=1"),
    ("ix_ft_source_fk", ("file_tool_source_message_db_id",), False, "file_tool_source_message_db_id IS NOT NULL AND file_tool_version=1"),
    ("ix_ft_issuer_fk", ("file_tool_issuer_user_id",), False, "file_tool_issuer_user_id IS NOT NULL AND file_tool_version=1"),
    ("ix_ft_projection_pending", ("created_at","id"), False, TOOL_PENDING),
)


GUARD = """
CREATE FUNCTION pdo_file_tool_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior jsonb := OLD.payload->'pdo_file_tool_v1';
    nextval jsonb := NEW.payload->'pdo_file_tool_v1';
    i integer;
BEGIN
    IF OLD.file_tool_version IS DISTINCT FROM NEW.file_tool_version THEN
        RAISE EXCEPTION 'immutable file tool version';
    END IF;
    IF OLD.file_tool_version IS NULL THEN RETURN NEW; END IF;
    IF (NEW.id,NEW.organization_id,NEW.chat_session_id,NEW.agent_name,NEW.channel,NEW.created_at,
        NEW.file_tool_request_id,NEW.file_tool_request_digest,NEW.file_tool_original_issuer_user_id,
        NEW.file_tool_original_source_message_db_id,NEW.file_tool_source_message_uid,
        NEW.file_tool_source_message_sequence,NEW.file_tool_runtime_session_id)
       IS DISTINCT FROM
       (OLD.id,OLD.organization_id,OLD.chat_session_id,OLD.agent_name,OLD.channel,OLD.created_at,
        OLD.file_tool_request_id,OLD.file_tool_request_digest,OLD.file_tool_original_issuer_user_id,
        OLD.file_tool_original_source_message_db_id,OLD.file_tool_source_message_uid,
        OLD.file_tool_source_message_sequence,OLD.file_tool_runtime_session_id)
       OR nextval->'issuance' IS DISTINCT FROM prior->'issuance'
       OR (NEW.file_tool_issuer_user_id IS NOT NULL AND OLD.file_tool_issuer_user_id IS DISTINCT FROM NEW.file_tool_issuer_user_id)
       OR (NEW.file_tool_source_message_db_id IS NOT NULL AND OLD.file_tool_source_message_db_id IS DISTINCT FROM NEW.file_tool_source_message_db_id)
    THEN RAISE EXCEPTION 'immutable file tool identity'; END IF;
    IF jsonb_array_length(nextval->'events') NOT BETWEEN jsonb_array_length(prior->'events') AND jsonb_array_length(prior->'events')+1
       OR ((prior->'state' IS DISTINCT FROM nextval->'state') IS DISTINCT FROM
           (jsonb_array_length(nextval->'events') > jsonb_array_length(prior->'events')))
       OR (prior->'state'->>'phase'='terminal' AND prior->'state' IS DISTINCT FROM nextval->'state')
    THEN RAISE EXCEPTION 'immutable file tool state'; END IF;
    FOR i IN 0 .. jsonb_array_length(prior->'events')-1 LOOP
        IF prior->'events'->i->'event' IS DISTINCT FROM nextval->'events'->i->'event'
           OR (prior->'events'->i->'projection' IS DISTINCT FROM nextval->'events'->i->'projection'
               AND (prior->'events'->i->'projection'->>'status' IS DISTINCT FROM 'pending'
                    OR COALESCE(nextval->'events'->i->'projection'->>'status','') NOT IN ('written','suppressed')))
        THEN RAISE EXCEPTION 'immutable file tool history'; END IF;
    END LOOP;
    RETURN NEW;
END
$$
"""


def upgrade():
    for name in TOOL_COLUMNS:
        if name == "file_tool_version":
            kind = sa.SmallInteger()
        elif name == "file_tool_source_message_sequence":
            kind = sa.Integer()
        elif name in ("file_tool_request_digest", "file_tool_runtime_session_id"):
            kind = sa.String(64)
        else:
            kind = sa.Uuid()
        op.add_column(TABLE, sa.Column(name, kind, nullable=True))
    op.create_foreign_key("fk_ft_current_issuer", TABLE, "users", ["file_tool_issuer_user_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_ft_current_source", TABLE, "chat_messages", ["file_tool_source_message_db_id"], ["id"], ondelete="SET NULL")
    for name, predicate in file_tool_checks().items():
        op.create_check_constraint(name, TABLE, sa.text(predicate))
    for name, keys, unique, predicate in TOOL_INDEXES:
        op.create_index(name, TABLE, [sa.text(key) for key in keys], unique=unique, postgresql_where=sa.text(predicate))
    op.execute(GUARD)
    op.execute(f"CREATE TRIGGER trg_file_tool_identity_guard BEFORE UPDATE ON {TABLE} FOR EACH ROW EXECUTE FUNCTION pdo_file_tool_identity_guard()")
    # PostgreSQL deparses expressions according to the installed major. Record
    # its exact definitions immediately after this migration creates each one.
    signature = op.get_bind().scalar(sa.text(SCHEMA_SIGNATURE_SQL), {
        "constraints": [*file_tool_checks(), "fk_ft_current_source", "fk_ft_current_issuer"],
        "indexes": [entry[0] for entry in TOOL_INDEXES]})
    if not signature or len(signature) != 64:
        raise RuntimeError("Unable to seal the migrated file inspection schema.")
    op.execute(f"COMMENT ON FUNCTION pdo_file_tool_identity_guard() IS 'pdo.file-tool.v1:{signature}'")


def downgrade():
    # Hold the same lock required by the DDL across the refusal check. An
    # issuance already in progress commits first; a later one cannot enter.
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {TABLE} WHERE file_tool_version IS NOT NULL)")):
        raise RuntimeError("File tool records still exist. Downgrade would erase their history.")
    op.execute(f"DROP TRIGGER trg_file_tool_identity_guard ON {TABLE}")
    op.execute("DROP FUNCTION pdo_file_tool_identity_guard()")
    for name, *_ in TOOL_INDEXES:
        op.drop_index(name, table_name=TABLE)
    for name in file_tool_checks():
        op.drop_constraint(name, TABLE, type_="check")
    for name in ("fk_ft_current_source", "fk_ft_current_issuer"):
        op.drop_constraint(name, TABLE, type_="foreignkey")
    # PostgreSQL drops same-table indexes and constraints implicitly with a
    # column. Refuse such unowned dependencies before any column is removed.
    residual = op.get_bind().scalar(sa.text("""
        SELECT EXISTS (SELECT 1 FROM pg_depend d
          JOIN pg_attribute a ON a.attrelid=d.refobjid AND a.attnum=d.refobjsubid
          WHERE d.refclassid='pg_class'::regclass AND a.attrelid='agent_runtime_queue_items'::regclass
          AND a.attname=ANY(:columns))
        """), {"columns": list(TOOL_COLUMNS)})
    if residual:
        raise RuntimeError("Unowned dependent objects prevent the file tool downgrade.")
    for name in reversed(TOOL_COLUMNS):
        op.drop_column(TABLE, name)
