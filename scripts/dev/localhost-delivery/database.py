"""Fork only the operator's loopback database when published code needs a newer schema."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import uuid
from urllib.parse import quote

import psycopg2
from psycopg2 import sql

from release import ROOT, now, read, require, run, slot_root, write

ROLE = "pdo_runtime_local"
PORT = 55439
ACTIVE = ("resolving", "launching", "online", "reconnecting", "stopping", "stop_failed")


def identity(name):
    require(re.fullmatch(r"pdo_local_dev_\d{8}(?:_[a-f0-9]{12})?", name), "unexpected DB identity")
    return name


def credentials(profile):
    k = read(profile["credentials_file"])
    require(k["user"] == ROLE and profile["postgres_port"] == PORT, "unexpected database installation")
    identity(k["database"])
    return k


def connect(profile, name, *, admin=False):
    k = credentials(profile)
    user, password = k["user"], k["password"]
    if admin:
        user = "pdo_recovery"
        password = (Path(profile["postgres_cluster"]).parent / "local-rehearsal-password.txt").read_text(
            encoding="utf-8-sig").strip()
    con = psycopg2.connect(host="127.0.0.1", port=PORT, user=user, password=password,
                           dbname="postgres" if name == "postgres" and admin else identity(name), connect_timeout=5)
    con.autocommit = True
    with con.cursor() as cur:
        cur.execute("SELECT current_database(), current_user, host(inet_server_addr()), inet_server_port()")
        require(cur.fetchone() == (name, user, "127.0.0.1", PORT), "DB connection identity mismatch")
    return con


def url(profile, name):
    return "postgresql://" + ROLE + ":" + quote(credentials(profile)["password"], safe="") + (
        "@127.0.0.1:" + str(PORT) + "/" + identity(name))


def query(con, statement, params=()):
    with con.cursor() as cur:
        cur.execute(statement, params)
        return cur.fetchall() if cur.description else []


def schema(profile, name):
    with closing(connect(profile, name)) as con:
        rows = query(con, "SELECT version_num FROM pdo_alembic_version")
        require(len(rows) == 1, "expected one local database version")
        return rows[0][0]


def idle(profile, name):
    with closing(connect(profile, name)) as con:
        require(query(con, "SELECT count(*) FROM agent_runtime_sessions WHERE status IN %s", (ACTIVE,))[0][0] == 0,
                "active agent runtime; update deferred")


def inventory(con, columns=None):
    cols = dict(query(con, "SELECT c.table_name,array_agg(c.column_name::text ORDER BY c.ordinal_position) "
        "FROM information_schema.columns c JOIN information_schema.tables t USING(table_schema,table_name) "
        "WHERE c.table_schema='public' AND t.table_type='BASE TABLE' AND c.table_name<>'pdo_alembic_version' "
        "GROUP BY c.table_name ORDER BY c.table_name"))
    rows = {}
    for table, keep in (columns if columns is not None else cols).items():
        require(table in cols and set(keep) <= set(cols[table]), "migration removed existing columns in " + table)
        selected = sql.SQL(",").join(map(sql.Identifier, keep))
        statement = sql.SQL("SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(h,'' ORDER BY "
            "h COLLATE \"C\"),''),'UTF8')),'hex') FROM (SELECT encode(sha256(convert_to(to_jsonb(t)::text,"
            "'UTF8')),'hex') h FROM (SELECT {} FROM public.{}) t) s").format(selected, sql.Identifier(table))
        rows[table] = list(query(con, statement)[0])
    seq = {}
    for (seqname,) in query(con, "SELECT sequencename FROM pg_sequences WHERE schemaname='public' ORDER BY 1"):
        seq[seqname] = list(query(con, sql.SQL("SELECT last_value,is_called FROM public.{}").format(
            sql.Identifier(seqname)))[0])
    return cols, rows, seq


def acl(con, name):
    return query(con, "SELECT e.grantee::regrole::text,e.privilege_type,e.is_grantable FROM pg_database d,"
        " LATERAL aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) e WHERE d.datname=%s ORDER BY 1,2,3",
        (name,))


def copy_database(profile, original, candidate, progress):
    """Called while both API and UI are stopped. Keep the source untouched and available for recovery."""
    idle(profile, original)
    target = "pdo_local_dev_" + now()[:10].replace("-", "") + "_" + uuid.uuid4().hex[:12]
    with closing(connect(profile, original)) as source:
        source.autocommit = False
        source.set_session(readonly=True, isolation_level="REPEATABLE READ")
        cols, before, sequences = inventory(source)
    with closing(connect(profile, "postgres", admin=True)) as admin:
        require(query(admin, "SELECT count(*) FROM pg_stat_activity WHERE datname=%s", (original,))[0][0] == 0,
                "another database client is using this installation")
        db = query(admin, "SELECT pg_get_userbyid(datdba),datconnlimit FROM pg_database WHERE datname=%s", (original,))
        require(db == [(ROLE, -1)], "unsupported local DB owner or connection limit")
        require(not query(admin, "SELECT 1 FROM pg_db_role_setting WHERE setdatabase="
                                 "(SELECT oid FROM pg_database WHERE datname=%s)", (original,)), "database settings require review")
        grants = acl(admin, original)
        require(all(g in (ROLE, "-") and not grantable for g, _, grantable in grants), "unexpected database grantees")
        query(admin, sql.SQL("CREATE DATABASE {} WITH TEMPLATE {} OWNER {}").format(
            sql.Identifier(target), sql.Identifier(identity(original)), sql.Identifier(ROLE)))
        # CREATE DATABASE does not inherit database-level connection ACLs.
        query(admin, sql.SQL("REVOKE ALL PRIVILEGES ON DATABASE {} FROM PUBLIC").format(sql.Identifier(target)))
        for grantee, privilege, _ in grants:
            if grantee == "-":
                require(privilege in ("CONNECT", "CREATE", "TEMPORARY"), "unknown database privilege")
                query(admin, sql.SQL("GRANT {} ON DATABASE {} TO PUBLIC").format(sql.SQL(privilege), sql.Identifier(target)))
        require(acl(admin, target) == grants, "database grants differ from original")
    progress["retained_database"] = original
    progress["candidate_database"] = target
    write(ROOT / "transaction.json", progress)
    env = dict(os.environ, PDO_DATABASE_URL=url(profile, target), DATABASE_URL=url(profile, target),
               PDO_MIGRATION_DATABASE_URL=url(profile, target), PDO_DATABASE_MODE="postgres")
    base = slot_root(candidate["slot"])
    run([base / "api-env/Scripts/python.exe", "-m", "alembic", "upgrade", candidate["schema"]],
        cwd=base / "src/services/api", env=env, label="migration-" + target)
    require(schema(profile, target) == candidate["schema"], "wrong migrated revision")
    with closing(connect(profile, target)) as dest:
        _, after, afterseq = inventory(dest, cols)
    require(after == before and all(afterseq.get(k) == v for k, v in sequences.items()),
            "retained records or sequences changed; original preserved")
    check = {"source": original, "candidate": target, "schema": candidate["schema"],
             "tables_compared": len(cols), "sequences_compared": len(sequences),
             "all_original_values_match": True, "acl_preserved": True,
             "counts": {k: v[0] for k, v in before.items() if k in ("users","projects","chat_messages","chat_sessions")}}
    write(ROOT / ("migration-" + target + ".json"), check)
    return target
