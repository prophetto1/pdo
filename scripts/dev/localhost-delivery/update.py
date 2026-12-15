"""Serve the primary local web working tree and promote checked local main commits on this host."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import msvcrt
import time
from pathlib import Path

import database as db
import runtime
from host_layout import finish_web, preserve_host_paths
from release import DEFAULT_PROFILE, PRIMARY, ROOT, WEB_MODE, now, prepare, read, require, run, slot_root, tip, write

CURRENT = ROOT / "active.json"
JOURNAL = ROOT / "transaction.json"


@contextmanager
def locked():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "update.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def status(result, **more):
    event = {"utc": now(), "result": result, **more}
    write(ROOT / "status.json", event)
    with (ROOT / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event) + "\n")
    return event


def fingerprint(profile, name):
    with closing(db.connect(profile, name)) as con:
        con.autocommit = False
        con.set_session(readonly=True, isolation_level="REPEATABLE READ")
        _, rows, seq = db.inventory(con)
    return hashlib.sha256(json.dumps([rows, seq], sort_keys=True).encode()).hexdigest()


def stop(profile, state):
    if state.get("legacy"):
        runtime.legacy(profile, "Stop")
    else:
        runtime.stop_owned()


def start(profile, state):
    if state.get("legacy"):
        runtime.legacy(profile, "Start")
        require(runtime.api_ready() and runtime.port_open(8800), "recovery checkout failed readiness")
    else:
        runtime.launch(profile, state["release"], state["database"])


def close_transaction(transaction, result):
    transaction["finished_utc"] = now()
    transaction["outcome"] = result
    evidence = ROOT / "history" / (transaction["id"] + ".json")
    write(evidence, transaction)
    JOURNAL.unlink(missing_ok=True)


def finish(profile, transaction):
    new = transaction["next"]
    runtime.attest(new["release"], initial=True)
    require(db.schema(profile, new["database"]) == new["release"]["schema"], "live schema mismatch")
    write(CURRENT, new)
    close_transaction(transaction, "promoted")
    return status("promoted", commit=new["release"]["commit"], slot=new["release"]["slot"],
                  database=new["database"], schema=new["release"]["schema"])


def recover(profile, transaction):
    old = transaction["previous"]
    if transaction["phase"] == "starting-candidate":
        new = transaction["next"]
        try:
            return finish(profile, transaction)
        except (OSError, ValueError, RuntimeError):
            pass
        runtime.stop_owned()
        same_database = old["database"] == new["database"]
        unchanged = (same_database or fingerprint(profile, new["database"]) == transaction["before_api"])
        if not unchanged:
            # The new database may already contain user activity. Always retain that database.
            transaction["next"] = new = compiled_fallback(new)
            write(JOURNAL, transaction)
            start(profile, new)
            return finish(profile, transaction)
    elif old.get("legacy"):
        # The old manager safely handles an interrupted stop and verifies its saved process identities.
        runtime.legacy(profile, "Stop")
    else:
        runtime.stop_owned()
    old = compiled_fallback(old)
    start(profile, old)
    write(CURRENT, old)
    close_transaction(transaction, "restored previous runtime")
    return status("restored previous runtime", database=old["database"])


def compiled_fallback(state):
    if state.get("release", {}).get("web_mode") != WEB_MODE:
        return state
    release = dict(state["release"])
    del release["web_mode"]
    return {**state, "release": release}


def prepared(profile, slot, commit):
    path = slot_root(slot) / "prepared.json"
    cached = read(path) if path.exists() else None
    if cached and cached["commit"] == commit:
        repo = slot_root(slot) / "src"
        require(run(["git", "rev-parse", "HEAD"], cwd=repo) == commit, "cached source revision mismatch")
        # A failed prior build cannot be promoted through an obsolete preparation record.
        require(run(["git", "diff", "--name-only", "--", ".", ":(exclude)services/api/config.toml"], cwd=repo) == ""
                and not run(["git", "diff", "--cached", "--name-only"], cwd=repo), "cached checkout changed")
        require(hashlib.sha256((repo / "services/api/config.toml").read_bytes()).hexdigest() ==
                read(slot_root(slot) / "overlay.json")["config_sha256"], "cached product configuration changed")
        web = repo / "apps/web/dist"
        require(hashlib.sha256((web / cached["entry"][1:]).read_bytes()).hexdigest() == cached["entry_sha256"]
                and read(web / "release.json") == cached, "cached web artifact mismatch")
    else:
        cached = prepare(slot, commit, profile)
    preserve_host_paths(profile, cached)
    finish_web(cached)
    return cached


def synchronize():
    with locked() as owned:
        if not owned:
            return {"result": "another check is running"}
        return synchronize_locked()


def synchronize_locked():
    """Reconcile once while the caller owns the installation lock."""
    profile = read(DEFAULT_PROFILE)
    runtime.ensure_postgres(profile)
    if JOURNAL.exists():
        return recover(profile, read(JOURNAL))
    old = read(CURRENT) if CURRENT.exists() else {"legacy": True, "database": db.credentials(profile)["database"]}
    # Recover the last working installation before consulting a changing primary checkout.
    if not old.get("legacy"):
        try:
            runtime.attest(old["release"])
        except (OSError, ValueError, RuntimeError):
            db.idle(profile, old["database"])
            runtime.stop_owned()
            try:
                start(profile, old)
            except (OSError, ValueError, RuntimeError):
                fallback = compiled_fallback(old)
                if fallback is old:
                    raise
                runtime.stop_owned()
                start(profile, fallback)
                write(CURRENT, fallback)
                return status("restored last compiled frontend", commit=fallback["release"]["commit"])
            status("restarted installed runtime", commit=old["release"]["commit"])
    commit = tip()
    active = old.get("release", {})
    if active.get("commit") == commit and active.get("web_mode") == WEB_MODE:
        return status("current", commit=commit, database=old["database"], web_mode=WEB_MODE)
    if active.get("commit") == commit:
        slot = active["slot"]
        artifact = read(slot_root(slot) / "prepared.json")
        require(artifact == compiled_fallback(old)["release"], "active compiled fallback changed")
    else:
        slot = "b" if active.get("slot") == "a" else "a"
        artifact = prepared(profile, slot, commit)
    candidate = {**artifact, "web_mode": WEB_MODE}
    # Resolve actual primary dependencies and configuration while the last good site is available.
    run([profile["node_executable"], Path(__file__).with_name("web-dev.mjs"), PRIMARY / "apps/web",
         slot_root(slot) / "prepared.json", "8800", "--check"], timeout=60)
    if tip() != commit:
        return status("local main advanced during preparation; next poll will build it", commit=commit)
    db.idle(profile, old["database"])
    old_schema = db.schema(profile, old["database"])
    if old_schema != candidate["schema"]:
        # Refuse a downgrade/divergent revision before interrupting any running services.
        base = slot_root(slot)
        migration_path = run([base / "api-env/Scripts/python.exe", "-m", "alembic", "history",
                              "-r", old_schema + ":" + candidate["schema"]], cwd=base / "src/services/api")
        require(old_schema in migration_path and candidate["schema"] in migration_path,
                "installed database is not an ancestor of the candidate")
        # Exercise all original-column and sequence reads before any interruption.
        fingerprint(profile, old["database"])
    require(not profile.get("memory_runtime_launcher") and not profile.get("memory_access_file"),
            "current memory binding requires its operator launcher")
    # Check secrets and effective config while the previous site is available.
    runtime.environment(profile, candidate, old["database"])
    tx = {"id": now().replace(":", "-") + "-" + commit[:10], "started_utc": now(),
          "phase": "stopping-previous", "previous": old, "candidate": candidate}
    write(JOURNAL, tx)
    try:
        stop(profile, old)
        require(not any(runtime.port_open(p) for p in runtime.PORTS), "old service ports are still used")
        database = old["database"] if old_schema == candidate["schema"] else db.copy_database(
            profile, old["database"], candidate, tx)
        if database != old["database"]:
            tx["before_api"] = fingerprint(profile, database)
        tx["phase"] = "starting-candidate"
        tx["next"] = {"release": candidate, "database": database}
        write(JOURNAL, tx)
        start(profile, tx["next"])
        return finish(profile, tx)
    except Exception as error:
        tx["error"] = type(error).__name__ + ": " + str(error).splitlines()[0][:200]
        write(JOURNAL, tx)
        recover(profile, tx)
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["once", "watch", "status"])
    options = p.parse_args()
    if options.action == "status":
        print(json.dumps(read(ROOT / "status.json"), indent=2))
        return
    while True:
        try:
            result = synchronize()
        except Exception as error:
            # Never include DSNs, environment, or database rows in public-facing status.
            text = str(error).splitlines()[0] if isinstance(error, RuntimeError) else type(error).__name__
            result = status("check failed; retry pending", error=text[:220])
            if options.action == "once":
                print(json.dumps(result))
                raise SystemExit(1)
        if options.action == "once":
            print(json.dumps(result))
            return
        time.sleep(90)


if __name__ == "__main__":
    main()
