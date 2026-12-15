"""Prepare one of two private laptop release checkouts. Never check out product main in place."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from datetime import datetime, timezone

ROOT = Path(os.environ["LOCALAPPDATA"]) / "PDO" / "localhost-delivery"
SLOTS = ROOT.parent / "ld"
# Existing slots retain the canonical origin for identification. Releases transfer over the local filesystem.
REMOTE = "https://github.com/prophetto1/platform-operations.git"
PRIMARY = Path(__file__).resolve().parents[3]
WEB_MODE = "primary-worktree"
DEFAULT_PROFILE = ROOT.parent / "development-adoption-20261203" / "runtime-profile.json"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    temp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(args, *, cwd=None, env=None, timeout=600, label=None):
    args = [str(a) for a in args]
    if label:
        path = ROOT / "logs" / (label + ".log")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as output:
            result = subprocess.run(args, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                                    timeout=timeout, creationflags=FLAGS, stdin=subprocess.DEVNULL)
        require(result.returncode == 0, label + " failed (see local operator log)")
        return ""
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=timeout,
                            creationflags=FLAGS, stdin=subprocess.DEVNULL)
    require(result.returncode == 0, Path(args[0]).name + " " + str(args[1]) + " failed")
    return result.stdout.decode("utf-8", "replace").strip()


def tip(primary=PRIMARY):
    require(run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=primary) == "refs/heads/main",
            "primary checkout must be on local main")
    commit = run(["git", "rev-parse", "--verify", "refs/heads/main^{commit}"], cwd=primary)
    require(re.fullmatch(r"[a-f0-9]{40}", commit), "cannot identify local main")
    return commit


def fetch_primary(repo, commit, primary=PRIMARY):
    require(re.fullmatch(r"[a-f0-9]{40}", commit), "invalid local revision")
    run(["git", "merge-base", "--is-ancestor", commit, "refs/heads/main"], cwd=primary)
    run(["git", "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", primary, commit],
        cwd=repo, timeout=180)
    require(run(["git", "rev-parse", "FETCH_HEAD"], cwd=repo) == commit,
            "slot received a different local main commit")


def slot_root(slot):
    require(slot in ("a", "b"), "invalid release slot")
    return SLOTS / slot


def prepare(slot, commit, profile):
    require(re.fullmatch(r"[a-f0-9]{40}", commit), "invalid revision")
    base = slot_root(slot)
    repo = base / "src"
    base.mkdir(parents=True, exist_ok=True)
    config = "services/api/config.toml"
    overlay = base / "overlay.json"
    if not repo.exists():
        run(["git", "-c", "core.longpaths=true", "clone", "--quiet", "--no-checkout", "--local",
             PRIMARY, repo], timeout=450)
        run(["git", "remote", "set-url", "origin", REMOTE], cwd=repo)
        run(["git", "config", "core.longpaths", "true"], cwd=repo)
        run(["git", "config", "core.autocrlf", "false"], cwd=repo)
        run(["git", "checkout", "--detach", "--quiet", "HEAD"], cwd=repo)
    require(run(["git", "remote", "get-url", "origin"], cwd=repo) == REMOTE, "unexpected slot remote")
    if overlay.exists():
        require(sha((repo / config).read_bytes()) == read(overlay)["config_sha256"],
                "operator checkout config changed outside deployment")
        run(["git", "restore", "--worktree", "--", config], cwd=repo)
        overlay.unlink()
    require(not run(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=repo),
            "unrecognized edits in isolated release checkout")
    fetch_primary(repo, commit)
    run(["git", "checkout", "--quiet", "--detach", commit], cwd=repo)
    require(run(["git", "rev-parse", "HEAD"], cwd=repo) == commit, "staging revision mismatch")
    # This installation already opted into ordinary chat. Carry precisely the local delta,
    # or fail the build if a future committed config conflicts.
    oldrepo = Path(profile["repository_root"])
    delta = subprocess.check_output(["git", "diff", "--binary", "--", config], cwd=oldrepo, creationflags=FLAGS)
    if delta:
        patch = base / "installation-config.patch"
        patch.write_bytes(delta)
        if subprocess.run(["git", "apply", "--reverse", "--check", str(patch)], cwd=repo,
                          capture_output=True, creationflags=FLAGS).returncode:
            run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=repo)
    write(overlay, {"config_sha256": sha((repo / config).read_bytes())})
    settings = oldrepo / "services/api/config.local.toml"
    local = repo / "services/api/config.local.toml"
    if settings.exists():
        shutil.copyfile(settings, local)
    elif local.exists():
        raise RuntimeError("previous machine config is absent at its operator source")
    node = Path(profile["node_executable"])
    env = dict(os.environ, PATH=str(node.parent) + os.pathsep + os.environ["PATH"], CI="true",
               UV_PROJECT_ENVIRONMENT=str(base / "api-env"), VITE_PDO_API_ORIGIN="http://127.0.0.1:8840")
    pnpm = shutil.which("pnpm.cmd", path=env["PATH"])
    require(pnpm, "pnpm unavailable")
    api = repo / "services/api"
    run(["uv", "sync", "--locked", "--project", api, "--python", profile["python_executable"]],
        env=env, cwd=api, timeout=900, label="prepare-python-" + slot)
    run([pnpm, "install", "--frozen-lockfile"], cwd=repo, env=env, timeout=900, label="prepare-node-" + slot)
    run([pnpm, "--dir", "apps/web", "run", "typecheck:all"], cwd=repo, env=env,
        timeout=600, label="typecheck-" + slot)
    run([pnpm, "--dir", "apps/web", "run", "build"], cwd=repo, env=env, timeout=900, label="build-" + slot)
    dist = repo / "apps/web/dist"
    html = (dist / "index.html").read_text(encoding="utf-8")
    entries = re.findall(r'<script\b[^>]*\btype="module"[^>]*\bsrc="(/assets/[^"]+\.js)"', html)
    require(len(entries) == 1 and ".." not in entries[0], "build must reference one real JS entry")
    exe = base / "api-env/Scripts/python.exe"
    heads = run([exe, "-m", "alembic", "heads"], cwd=api)
    match = re.fullmatch(r"([a-zA-Z0-9_]+) \(head\)", heads)
    require(match, "exactly one migration head required")
    proof = {"commit": commit, "slot": slot, "built_utc": now(), "entry": entries[0],
             "entry_sha256": sha((dist / entries[0][1:]).read_bytes()), "schema": match[1]}
    write(dist / "release.json", proof)
    write(base / "prepared.json", proof)
    return proof
