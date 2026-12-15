"""Record the executable inputs outside PDO's main candidate source manifest."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


SCHEMA = "pdo.local-acceptance-runtime-inputs.v1"
ADD_AGENT = Path("dod/status/platform/evidence/ACT-20270108-pdo-openagents-add-agent-integration")
ADD_AGENT_FILES = (
    "run-add-agent-live.ps1",
    "playwright.add-agent-live.config.ts",
    "dev-account-fixture.py",
    "verify-add-agent-db.py",
)
TASKER = Path("apps/tasker-api")
TASKER_DIRS = (TASKER / "dist", TASKER / "drizzle")
REQUIRED_TASKER_FILES = (
    TASKER / "dist/migrate.js",
    TASKER / "dist/pdo-server.js",
    TASKER / "drizzle/meta/_journal.json",
)
TASKER_BUILD = "corepack pnpm --filter @product-development-operations/tasker-api run build"
MAIN_HASH_FIELDS = (
    "full_candidate_manifest_sha256",
    "api_evidence_manifest_sha256",
    "generated_test_inputs_sha256",
)


def checked_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"linked acceptance input: {path}")
    return info


def tree_files(directory: Path):
    if not stat.S_ISDIR(checked_stat(directory).st_mode):
        raise ValueError(f"expected acceptance input directory: {directory}")
    for child in directory.iterdir():
        info = checked_stat(child)
        if stat.S_ISDIR(info.st_mode):
            yield from tree_files(child)
        elif stat.S_ISREG(info.st_mode):
            yield child
        else:
            raise ValueError(f"unexpected acceptance input type: {child}")


def file_record(root: Path, path: Path) -> dict:
    before = checked_stat(path)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"expected acceptance input file: {path}")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    after = checked_stat(path)
    if (
        before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise ValueError(f"acceptance input changed during read: {path}")
    return {"path": path.relative_to(root).as_posix(), "bytes": before.st_size, "sha256": digest}


def require_hex(value: str, length: int) -> str:
    if not isinstance(value, str) or re.fullmatch(f"[0-9a-f]{{{length}}}", value) is None:
        raise ValueError("invalid candidate fingerprint")
    return value


def candidate_binding(candidate: dict) -> dict:
    identity = {"git_head": require_hex(candidate["git_head"], 40)}
    identity.update({key: require_hex(candidate[key], 64) for key in MAIN_HASH_FIELDS})
    lockfiles = [entry["sha256"] for entry in candidate["files"] if entry["path"] == "pnpm-lock.yaml"]
    if len(lockfiles) != 1:
        raise ValueError("main manifest must contain exactly one pnpm-lock.yaml")
    identity["pnpm_lockfile_sha256"] = require_hex(lockfiles[0], 64)
    return identity


def manifest_digest(files: list[dict]) -> str:
    encoded = json.dumps(files, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(SCHEMA.encode("ascii") + b"\0" + encoded).hexdigest()


def capture(root: Path, candidate: dict) -> dict:
    paths = [root / ADD_AGENT / name for name in ADD_AGENT_FILES]
    for tree in TASKER_DIRS:
        paths.extend(tree_files(root / tree))
    for required in REQUIRED_TASKER_FILES:
        if root / required not in paths:
            raise ValueError(f"required Tasker input missing: {required.as_posix()}")
    files = sorted((file_record(root, path) for path in paths), key=lambda entry: entry["path"])
    return {
        "schema": SCHEMA,
        "candidate": candidate_binding(candidate),
        "tasker_build": TASKER_BUILD,
        "files": files,
        "runtime_inputs_sha256": manifest_digest(files),
    }


def compare(expected: dict, actual: dict) -> dict:
    if expected["schema"] != SCHEMA or expected["tasker_build"] != TASKER_BUILD:
        raise ValueError("invalid reference acceptance input manifest")
    if expected["runtime_inputs_sha256"] != manifest_digest(expected["files"]):
        raise ValueError("reference acceptance input manifest failed integrity check")

    before = {entry["path"]: entry for entry in expected["files"]}
    after = {entry["path"]: entry for entry in actual["files"]}
    if list(before) != sorted(before) or len(before) != len(expected["files"]):
        raise ValueError("reference acceptance inputs are not in canonical order")
    drift = {
        "candidate_changed": expected["candidate"] != actual["candidate"],
        "missing": sorted(before.keys() - after.keys()),
        "extra": sorted(after.keys() - before.keys()),
        "changed": sorted(path for path in before.keys() & after.keys() if before[path] != after[path]),
    }
    return {"match": not any(drift.values()), **drift}


def write_receipt(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            json.dump(document, handle, indent=2, sort_keys=True)
            handle.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--main-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare-to", type=Path)
    args = parser.parse_args()

    try:
        root = args.repo_root.resolve(strict=True)
        destination = args.output.resolve()
        if destination.is_relative_to(root):
            raise ValueError("write acceptance manifests outside the source checkout")
        if destination in {args.main_manifest.resolve(), args.compare_to and args.compare_to.resolve()}:
            raise ValueError("manifest output cannot overwrite a reference input")
        manifest = capture(root, json.loads(args.main_manifest.read_text(encoding="utf-8")))
        if args.compare_to:
            reference = json.loads(args.compare_to.read_text(encoding="utf-8"))
            manifest["comparison"] = compare(reference, manifest)
        write_receipt(destination, manifest)
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"acceptance runtime inputs: {error}", file=sys.stderr)
        return 1

    if args.compare_to and not manifest["comparison"]["match"]:
        print("acceptance runtime inputs differ from the reference", file=sys.stderr)
        return 1
    print(f"acceptance runtime inputs {len(manifest['files'])} files {manifest['runtime_inputs_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
