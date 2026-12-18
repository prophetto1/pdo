"""Regression checks for local cutover, interruption and data preservation. No live service is used."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import release
import runtime
import update


class RecoveryTests(unittest.TestCase):
    def scenario(self, *, database_changed, accepts_new_writes):
        old = {"legacy": True, "database": "original"}
        new = {"release": {"slot": "a"}, "database": "copy" if database_changed else "original"}
        tx = {"previous": old, "next": new, "phase": "starting-candidate", "before_api": "unchanged"}
        with ExitStack() as stack:
            def replace(name, **kwargs):
                return stack.enter_context(patch(name, **kwargs))
            finish = replace("update.finish", side_effect=[RuntimeError("network interruption"), {"result": "promoted"}])
            replace("runtime.stop_owned")
            fingerprint = replace("update.fingerprint", return_value="changed" if accepts_new_writes else "unchanged")
            start = replace("update.start")
            replace("update.write")
            replace("update.close_transaction")
            replace("update.status")
            update.recover({}, tx)
            return start.call_args.args[1], finish.call_count, fingerprint.call_count

    def test_never_rewind_after_writes_to_new_database(self):
        active, finishes, _ = self.scenario(database_changed=True, accepts_new_writes=True)
        self.assertEqual(active["database"], "copy")
        self.assertEqual(finishes, 2)

    def test_failed_start_with_untouched_copy_can_return_to_original(self):
        active, _, _ = self.scenario(database_changed=True, accepts_new_writes=False)
        self.assertEqual(active["database"], "original")

    def test_same_database_preserved_on_failed_release(self):
        active, _, reads = self.scenario(database_changed=False, accepts_new_writes=True)
        self.assertEqual(active["database"], "original")
        self.assertEqual(reads, 0)

    def test_only_allowlisted_installation_database_names(self):
        from database import identity
        self.assertEqual(identity("pdo_local_dev_20261204_abcd1234ef56"), "pdo_local_dev_20261204_abcd1234ef56")
        for name in ("postgres", "pdo_prod", "pdo_local_dev_2026-other", ""):
            with self.assertRaises(RuntimeError):
                identity(name)

    def test_preparation_rejects_arbitrary_slot_paths(self):
        from release import slot_root
        with self.assertRaises(RuntimeError):
            slot_root("../production")

    @unittest.skipUnless(os.name == "nt", "Windows process identity probe")
    def test_missing_process_identity_is_normal(self):
        self.assertIsNone(runtime.process_identity(999999))


class ManagedTelemetryTests(unittest.TestCase):
    def test_managed_api_opts_in_to_batched_jsonl(self):
        with TemporaryDirectory() as private, ExitStack() as stack:
            stack.enter_context(patch("runtime.slot_root", return_value=Path(private)))
            stack.enter_context(patch("runtime.url", return_value="postgresql://fixture.invalid/pdo"))
            stack.enter_context(patch("runtime.run", return_value="{}"))
            stack.enter_context(patch.dict(os.environ, {"PDO_OTEL_JSONL_BATCH_ENABLED": "false"}))
            env = runtime.environment(
                {"runtime_directory": private, "node_executable": str(Path(private) / "node.exe")},
                {"slot": "a"},
                "fixture",
            )
        self.assertEqual(env["OTEL_TRACES_EXPORTER"], "jsonl")
        self.assertEqual(env["PDO_OTEL_JSONL_BATCH_ENABLED"], "true")


class LocalSourceTests(unittest.TestCase):
    def test_unpushed_commit_can_be_selected_and_transferred_without_workspace_edits(self):
        with TemporaryDirectory() as private:
            root = Path(private)
            primary, slot = root / "primary", root / "slot"
            release.run(["git", "init", "--quiet", "-b", "main", primary])
            commit = ["git", "-c", "user.name=Local test", "-c", "user.email=test@localhost",
                      "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m"]
            release.run([*commit, "Published baseline"], cwd=primary)
            published = release.tip(primary)
            release.run(["git", "clone", "--quiet", "--local", primary, slot])
            release.run([*commit, "Local API revision"], cwd=primary)
            local = release.tip(primary)
            self.assertNotEqual(published, local)
            draft = primary / "unsaved-to-git.txt"
            draft.write_text("working frontend input", encoding="utf8")
            release.fetch_primary(slot, local, primary)
            self.assertEqual(release.run(["git", "rev-parse", "FETCH_HEAD"], cwd=slot), local)
            self.assertEqual(release.run(["git", "rev-parse", "refs/remotes/origin/main"], cwd=slot), published)
            self.assertEqual(release.tip(primary), local)
            self.assertEqual(draft.read_text(encoding="utf8"), "working frontend input")
            release.run(["git", "switch", "--quiet", "-c", "other"], cwd=primary)
            with self.assertRaisesRegex(RuntimeError, "primary checkout must be on local main"):
                release.tip(primary)

    def test_compiled_fallback_preserves_database_and_release_artifact(self):
        artifact = {"commit": "local", "slot": "a", "schema": "0058"}
        original = {"release": {**artifact, "web_mode": release.WEB_MODE}, "database": "retained"}
        fallback = update.compiled_fallback(original)
        self.assertEqual(fallback, {"release": artifact, "database": "retained"})
        self.assertEqual(original["release"]["web_mode"], release.WEB_MODE)

    def test_normal_frontend_edits_do_not_trigger_an_api_restart(self):
        owner = {"api_commit": "local", "web_mode": release.WEB_MODE,
                 "web_root": str(release.PRIMARY / "apps/web")}
        with patch("runtime.api_ready", return_value=True), patch("runtime.port_open", return_value=True), \
             patch("runtime.http", return_value=json.dumps(owner).encode()) as http:
            runtime.attest({"commit": "local", "web_mode": release.WEB_MODE})
            http.assert_called_once_with("/__pdo_local_runtime.json", 8800)


if __name__ == "__main__":
    unittest.main()
