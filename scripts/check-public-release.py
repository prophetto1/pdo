from pathlib import PurePosixPath
import subprocess

entries = subprocess.check_output(["git", "ls-files", "-z"]).decode("utf-8").split("\0")
private_roots = {"dod", "governance", "gates", "secrets", "memory", "TODOS", ".hermes", ".hermes-tmp", ".cursor"}
violations = []
for entry in filter(None, entries):
    path = PurePosixPath(entry)
    if (
        path.parts[0] in private_roots
        or path.name in {"WORKER-ACCESS.md", ".sops.yaml", "auth-creds.json"}
        or path.name.startswith(".env")
        or path.suffix in {".sqlite", ".sqlite3", ".db", ".pem", ".key"}
    ):
        violations.append(entry)
if violations:
    raise SystemExit("Private or credential paths in the public tree:\n" + "\n".join(violations))
print("Public source tree passed the private-path check.")
