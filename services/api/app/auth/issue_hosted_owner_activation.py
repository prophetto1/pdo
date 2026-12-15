"""Install a first-owner grant digest from private operator stdin on the production API."""

import os
import re
import sys

from app.stores.identity_db import SingleOwnerSetupConflict, SqlAlchemyIdentityStore

PRODUCTION_APP = "pdo-leg10bench-api"
PRODUCTION_ORIGIN = "https://pdo101.pages.dev"


def hosted_owner_target() -> bool:
    return (os.environ.get("FLY_APP_NAME") == PRODUCTION_APP
            and os.environ.get("PDO_PUBLIC_WEB_ORIGIN") == PRODUCTION_ORIGIN)


def main() -> int:
    if len(sys.argv) != 1 or not hosted_owner_target() or sys.stdin.isatty():
        print("Supply the grant digest through private stdin on the dedicated PDO app.", file=sys.stderr)
        return 1
    digest = sys.stdin.buffer.read(68).removesuffix(b"\n").removesuffix(b"\r")
    if not re.fullmatch(rb"[0-9a-f]{64}", digest):
        print("Expected one lowercase SHA-256 digest.", file=sys.stderr)
        return 1
    try:
        store = SqlAlchemyIdentityStore(os.environ["PDO_DATABASE_URL"])
        store.issue_hosted_owner_activation(digest.decode("ascii"))
    except SingleOwnerSetupConflict:
        print("First-owner activation is unavailable for the current ownership state.", file=sys.stderr)
        return 1
    except Exception:
        print("Could not record the owner grant in the production identity store.", file=sys.stderr)
        return 1
    print("Registered a private first-owner grant valid for 15 minutes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
