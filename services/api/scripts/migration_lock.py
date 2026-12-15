"""Inspect and clear the Alembic migration advisory lock.

A session-level advisory lock taken over a pooled connection can outlive the client that
took it: Supabase terminates even port 5432 at Supavisor, so closing the client does not
end the backend that holds the lock. The next migration then waits out the statement
timeout and fails with a message about a timeout.

This makes the stale holder visible, and lets an operator clear it after confirming the
session is idle.

    pnpm run db:locks
    pnpm run db:locks -- --confirm <pid>
"""

from __future__ import annotations

import argparse
import os
import sys

import psycopg2

LOCK_ID = 7_241_009_003

HOLDERS_SQL = """
SELECT l.pid,
       a.state,
       a.usename,
       coalesce(a.application_name, '-') AS application,
       date_trunc('second', now() - a.query_start) AS last_query_age,
       left(regexp_replace(coalesce(a.query, ''), '\\s+', ' ', 'g'), 70) AS last_query
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'advisory'
  AND ((l.classid::bigint << 32) | l.objid::bigint) = %(lock_id)s
  AND a.pid <> pg_backend_pid()
ORDER BY l.pid
"""


def database_url() -> str:
    for name in ("PDO_MIGRATION_DATABASE_URL", "PDO_DATABASE_URL"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise SystemExit("PDO_MIGRATION_DATABASE_URL or PDO_DATABASE_URL is required")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect or clear the Alembic migration advisory lock.",
    )
    parser.add_argument(
        "--confirm",
        type=int,
        metavar="PID",
        help="Terminate the lock holder with this pid, only if its session is idle.",
    )
    args = parser.parse_args()

    connection = psycopg2.connect(database_url(), connect_timeout=15)
    try:
        with connection.cursor() as cursor:
            cursor.execute(HOLDERS_SQL, {"lock_id": LOCK_ID})
            rows = cursor.fetchall()
        connection.rollback()

        if not rows:
            print(f"migration lock {LOCK_ID}: free")
            return 0

        print(f"migration lock {LOCK_ID}: HELD by {len(rows)} session(s)")
        for pid, state, user, application, last_query_age, last_query in rows:
            print(
                f"  pid {pid}  state={state}  user={user}  app={application}  "
                f"since_last_query={last_query_age}"
            )
            print(f"      last query: {last_query}")

        if args.confirm is None:
            print("\nIf no migration is running, clear a stale holder with:")
            print("  pnpm run db:locks -- --confirm <pid>")
            return 1

        target = next((row for row in rows if row[0] == args.confirm), None)
        if target is None:
            print(f"\npid {args.confirm} does not hold the lock; nothing done")
            return 1

        pid, state = target[0], target[1]
        if state != "idle":
            print(
                f"\npid {pid} is {state}, not idle - refusing to terminate what may be "
                "an active migration"
            )
            return 1

        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(%(pid)s)", {"pid": pid})
            terminated = cursor.fetchone()[0]
        connection.commit()
        print(f"\nterminated pid {pid}: {terminated}")
        return 0 if terminated else 1
    finally:
        connection.close()


if __name__ == "__main__":
    sys.exit(main())
