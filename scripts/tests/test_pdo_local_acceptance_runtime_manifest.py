import copy
from pathlib import Path
import tempfile
import unittest

from pdo_local_acceptance_runtime_manifest import (
    ADD_AGENT,
    ADD_AGENT_FILES,
    MAIN_HASH_FIELDS,
    REQUIRED_TASKER_FILES,
    TASKER,
    capture,
    compare,
)


class RuntimeInputManifestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.main_manifest = {
            "git_head": "1" * 40,
            **{field: str(index) * 64 for index, field in enumerate(MAIN_HASH_FIELDS, 2)},
            "files": [{"path": "pnpm-lock.yaml", "sha256": "5" * 64}],
        }
        self.optional = TASKER / "dist/chunks/helper.js"
        for path in (*REQUIRED_TASKER_FILES, *(ADD_AGENT / name for name in ADD_AGENT_FILES), self.optional):
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(str(path).encode("utf-8") + b"\r\n")

    def snapshot(self):
        return capture(self.root, self.main_manifest)

    def test_repeated_capture_matches_and_lists_required_inputs(self):
        before = self.snapshot()
        after = self.snapshot()
        self.assertEqual(before, after)
        self.assertTrue(compare(before, after)["match"])
        self.assertEqual(len(before["files"]), len(ADD_AGENT_FILES) + len(REQUIRED_TASKER_FILES) + 1)
        self.assertEqual(before["candidate"]["pnpm_lockfile_sha256"], "5" * 64)

    def test_reports_missing_extra_and_raw_byte_drift(self):
        before = self.snapshot()
        (self.root / self.optional).unlink()
        extra = TASKER / "drizzle/9999_unexpected.sql"
        (self.root / extra).write_text("select 1", encoding="utf-8")
        changed = ADD_AGENT / ADD_AGENT_FILES[0]
        original = (self.root / changed).read_bytes()
        (self.root / changed).write_bytes(original.replace(b"\r\n", b"\n"))
        result = compare(before, self.snapshot())
        self.assertFalse(result["match"])
        self.assertFalse(result["candidate_changed"])
        self.assertEqual(result["missing"], [self.optional.as_posix()])
        self.assertEqual(result["extra"], [extra.as_posix()])
        self.assertEqual(result["changed"], [changed.as_posix()])

    def test_missing_required_runtime_inputs_fail_capture(self):
        required_add_agent = self.root / ADD_AGENT / ADD_AGENT_FILES[0]
        original = required_add_agent.read_bytes()
        required_add_agent.unlink()
        with self.assertRaises(FileNotFoundError):
            self.snapshot()
        required_add_agent.write_bytes(original)
        (self.root / REQUIRED_TASKER_FILES[0]).unlink()
        with self.assertRaisesRegex(ValueError, "required Tasker input missing"):
            self.snapshot()

    def test_main_manifest_change_invalidates_matching_runtime_bytes(self):
        before = self.snapshot()
        self.main_manifest = copy.deepcopy(self.main_manifest)
        self.main_manifest[MAIN_HASH_FIELDS[0]] = "9" * 64
        after = self.snapshot()
        self.assertEqual(before["runtime_inputs_sha256"], after["runtime_inputs_sha256"])
        self.assertTrue(compare(before, after)["candidate_changed"])
        self.assertFalse(compare(before, after)["match"])

    def test_corrupt_reference_manifest_is_rejected(self):
        before = self.snapshot()
        before["files"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "failed integrity check"):
            compare(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
