#!/usr/bin/env python3
"""Apply PDO Prod migrations inside the exact Fly release image."""

import os
import subprocess
from urllib.parse import urlsplit

PRODUCTION_PROJECT = "gvwcldnpbkezugmolhsn"


def verify_target(variable: str, pooler_ports: tuple[int, ...]) -> None:
    try:
        target = urlsplit(os.environ.get(variable, ""))
        hostname = target.hostname or ""
        username = target.username or ""
        port = target.port or 5432
    except ValueError:
        raise SystemExit(f"{variable} is invalid.") from None

    direct = hostname == f"db.{PRODUCTION_PROJECT}.supabase.co" and port == 5432
    pooled = (
        hostname.endswith(".pooler.supabase.com")
        and username.endswith(f".{PRODUCTION_PROJECT}")
        and port in pooler_ports
    )
    if not (direct or pooled):
        raise SystemExit(f"{variable} must target the PDO Supabase Prod project.")


def main() -> None:
    verify_target("PDO_DATABASE_URL", pooler_ports=(5432, 6543))
    verify_target("PDO_MIGRATION_DATABASE_URL", pooler_ports=(5432,))
    subprocess.run(["alembic", "upgrade", "head"], check=True)
    subprocess.run(["alembic", "current", "--check-head"], check=True)
    print("Verified PDO Prod is at the Alembic head in this release image.", flush=True)


if __name__ == "__main__":
    main()
