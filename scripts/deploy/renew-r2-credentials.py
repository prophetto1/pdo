"""Supply temporary Cloudflare R2 credentials to the dedicated production PDO app."""

import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "api"))

from app.object_storage import (  # noqa: E402
    PRODUCTION_FLY_APP as APP,
    PRODUCTION_R2_BUCKET as BUCKET,
    PRODUCTION_R2_PREFIX as PREFIX,
    R2ObjectStorage,
)

TTL = 7 * 24 * 3600
RENEW_AFTER = 4 * 24 * 3600
LEASE = "PDO_R2_SEVEN_DAY_LEASE_V1"
TOKEN = "PDO_R2_SESSION_TOKEN"
SUPPLIED = {LEASE, TOKEN, "PDO_R2_ACCESS_KEY_ID", "PDO_R2_SECRET_ACCESS_KEY",
            "PDO_R2_ACCOUNT_ID", "PDO_R2_ENDPOINT_URL"}
STATIC = {"PDO_R2_BUCKET", "PDO_OBJECT_STORAGE_KEY_PREFIX"}
FLY_METADATA = f"https://api.machines.dev/v1/apps/{APP}/secrets"


class SupplyError(RuntimeError):
    pass


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, bearer=None, body=None):
    headers = {"Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers=headers)
    try:
        with build_opener(RefuseRedirects()).open(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as error:
        raise SupplyError(f"Provider request returned HTTP {error.code}.") from None
    except (URLError, ValueError, TimeoutError):
        raise SupplyError("Provider returned an unavailable or invalid response.") from None


def run_command(args, *, stdin=None):
    # Fly only needs its own credential. Minted credentials travel in the import's stdin.
    child_env = {key: value for key, value in os.environ.items()
                 if key not in {"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "PDO_R2_PARENT_ACCESS_KEY_ID"}}
    result = subprocess.run(args, cwd=ROOT, env=child_env, input=stdin or "", text=True,
                            capture_output=True, timeout=360)
    if result.returncode:
        # Provider stderr can contain request details. Never relay it to Actions.
        raise SupplyError(f"{Path(args[0]).name} {args[1]} failed (exit {result.returncode}).")
    return result.stdout.strip()


def fly_json(*args):
    return json.loads(run_command(["flyctl", *args, "--app", APP, "--json"]))


def secret_statuses():
    return {entry["name"]: entry.get("status") for entry in fly_json("secrets", "list")}


def collect_status():
    metadata = request_json(FLY_METADATA, os.environ["FLY_API_TOKEN"])["secrets"]
    return secret_statuses(), {entry["name"]: entry.get("updated_at") for entry in metadata}


def require_isolated_renewal(status):
    if STATIC.intersection(status) or any(s != "Deployed" for key, s in status.items() if key not in SUPPLIED):
        raise SupplyError("Complete the separate pending Fly secret change before renewing production Files.")


def lease_is_fresh(statuses, timestamps, now):
    if not SUPPLIED.issubset(statuses):
        return False
    try:
        # Fly stamps the marker and fresh session token in the same bulk import. A partial
        # change or older credential without this seven-day supply receipt requires a new grant.
        dates = [datetime.fromisoformat(timestamps[key].replace("Z", "+00:00"))
                 for key in (LEASE, TOKEN, "PDO_R2_SECRET_ACCESS_KEY")]
        if any(date.tzinfo is None for date in dates):
            return False
        stamped = [date.timestamp() for date in dates]
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return max(stamped) - min(stamped) <= 60 and 0 <= now - min(stamped) < RENEW_AFTER and max(stamped) <= now + 60


def mint(account, parent_id, bearer):
    if not bearer:
        raise SupplyError("Cloudflare credential supply requires its API token.")
    if not re.fullmatch(r"[a-f0-9]{32}", account) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", parent_id):
        raise SupplyError("Invalid Cloudflare account or parent key identifier.")
    body = {"bucket": BUCKET, "parentAccessKeyId": parent_id, "permission": "object-read-write",
            "prefixes": [PREFIX + "/"], "ttlSeconds": TTL}
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/r2/temp-access-credentials"
    result = request_json(url, bearer, body)
    if result.get("success") is not True:
        raise SupplyError("Cloudflare declined the scoped grant.")
    creds = result.get("result") or {}
    # Fly imports dotenv. Accept the credential alphabet, never delimiters or another line.
    fields = ("accessKeyId", "secretAccessKey", "sessionToken")
    if not all(isinstance(creds.get(k), str) and re.fullmatch(r"[A-Za-z0-9+/=._:-]+", creds[k]) for k in fields):
        raise SupplyError("Cloudflare returned incomplete or malformed temporary credentials.")
    return creds


def verify_object(storage):
    key = storage.build_key(".pdo-release-checks", secrets.token_hex(20))
    payload = secrets.token_bytes(32)
    try:
        storage.put_object_bytes(key, payload)
        stat = storage.head_object(key)
        if stat is None or stat.byte_size != len(payload) or storage.read_object(key) != payload:
            raise SupplyError("PDO Files credential failed the private write/read verification.")
    finally:
        storage.delete_object(key)
    if storage.head_object(key) is not None:
        raise SupplyError("PDO Files credential failed the cleanup verification.")


def stage():
    started = time.time()
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    credentials = mint(account, os.environ["PDO_R2_PARENT_ACCESS_KEY_ID"], os.environ["CLOUDFLARE_API_TOKEN"])
    endpoint = f"https://{account}.r2.cloudflarestorage.com"
    storage = R2ObjectStorage(bucket=BUCKET, account_id=account, endpoint_url=endpoint,
                              key_prefix=PREFIX, access_key_id=credentials["accessKeyId"],
                              secret_access_key=credentials["secretAccessKey"], session_token=credentials["sessionToken"])
    verify_object(storage)
    if not 0 <= time.time() - started <= 300:
        raise SupplyError("Credential verification exceeded its issuance window.")
    assignments = {
        "PDO_R2_ACCOUNT_ID": account, "PDO_R2_ENDPOINT_URL": endpoint,
        "PDO_R2_ACCESS_KEY_ID": credentials["accessKeyId"],
        "PDO_R2_SECRET_ACCESS_KEY": credentials["secretAccessKey"], TOKEN: credentials["sessionToken"],
        LEASE: str(int(started + TTL)),
    }
    value = "".join(f"{name}={secret}\n" for name, secret in assignments.items())
    run_command(["flyctl", "secrets", "import", "--stage", "--app", APP], stdin=value)


def ensure_activated():
    for attempt in range(12):
        status = secret_statuses()
        if all(status.get(name) == "Deployed" for name in SUPPLIED):
            return
        if attempt < 11:
            time.sleep(5)
    raise SupplyError("Fly has not activated all PDO Files credentials.")


def ensure_healthy():
    for attempt in range(7):
        try:
            health = request_json(f"https://{APP}.fly.dev/healthz")
            if (health.get("service") == "pdo-api" and health.get("ok") is True
                    and health.get("database_mode") == "postgres" and health.get("database_ready") is True):
                return
        except SupplyError:
            pass
        if attempt < 6:
            time.sleep(5)
    raise SupplyError("PDO API is not ready after credential renewal.")


def supply(mode):
    if mode not in {"stage", "renew", "verify"}:
        raise SupplyError("Expected stage, renew or verify.")
    if os.environ.get("GITHUB_REF") != "refs/heads/main" or not os.environ.get("FLY_API_TOKEN"):
        raise SupplyError("Expected the checked main branch and the dedicated Fly deployment token.")
    if mode == "verify":
        ensure_activated()
        return
    verify_script = str(ROOT / "scripts" / "deploy" / "verify-fly-production.mjs")
    volume = run_command(["node", verify_script, "before"])
    status, timestamps = collect_status()
    if STATIC.intersection(status):
        raise SupplyError("A Fly secret overrides the production bucket or prefix. Reconcile its binding first.")
    if mode == "renew":
        machines = [machine for machine in fly_json("machines", "list") if machine["state"] != "destroyed"]
        config_env = machines[0]["config"].get("env", {}) if len(machines) == 1 else {}
        if config_env.get("PDO_R2_BUCKET") != BUCKET or config_env.get("PDO_OBJECT_STORAGE_KEY_PREFIX") != PREFIX:
            raise SupplyError("Deploy the checked main release with the scoped Files configuration first.")
        digest = machines[0]["image_ref"]["digest"]
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise SupplyError("Could not identify the deployed PDO image.")
    fresh = lease_is_fresh(status, timestamps, time.time())
    if fresh and (mode == "stage" or all(status.get(name) == "Deployed" for name in SUPPLIED)):
        print("The existing PDO Files grant has ample validity.")
        return
    if mode == "renew":
        require_isolated_renewal(status)
    if not fresh:
        stage()
        print("Verified and staged the scoped PDO Files grant.")
    if mode == "renew":
        # A manual operator can stage an unrelated change while R2 is verifying the fixture.
        pending = secret_statuses()
        require_isolated_renewal(pending)
        if not SUPPLIED.issubset(pending):
            raise SupplyError("Fly must report all staged Files secrets before renewal.")
        run_command(["flyctl", "secrets", "deploy", "--app", APP])
        image = f"registry.fly.io/{APP}@{digest}"
        run_command(["node", verify_script, "after", volume, image])
        ensure_activated()
        ensure_healthy()
        print("PDO Files credentials renewed on the same production image and volume.")


if __name__ == "__main__":
    try:
        supply(sys.argv[1] if len(sys.argv) == 2 else "")
    except SupplyError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        # SDK errors, subprocess exceptions and failed requests may contain sensitive payloads or URLs.
        print(f"PDO Files supply failed ({type(error).__name__}). Check the production bindings and retry.", file=sys.stderr)
        sys.exit(1)
