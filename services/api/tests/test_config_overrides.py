"""Tests for PDO_* environment overrides.

These tests exercise load_config() directly (not through run.py) because
wrappers also call load_config(), and the core guarantee is that the
same env vars produce the same config regardless of entry point.
"""

import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config as config_loader  # noqa: E402


ENV_VARS = [
    "PDO_DATA_DIR",
    "PDO_PORT",
    "PDO_MCP_HTTP_PORT",
    "PDO_MCP_SSE_PORT",
    "PDO_UPLOAD_DIR",
    "PDO_OBJECT_STORAGE_MODE",
    "PDO_OBJECT_STORAGE_KEY_PREFIX",
    "PDO_R2_BUCKET",
    "PDO_R2_ACCOUNT_ID",
    "PDO_R2_ACCESS_KEY_ID",
    "PDO_R2_SECRET_ACCESS_KEY",
    "PDO_R2_ENDPOINT_URL",
]


class ConfigOverrideTests(unittest.TestCase):
    def setUp(self):
        # Snapshot and clear all override env vars so tests don't interfere.
        self._saved = {k: os.environ.get(k) for k in ENV_VARS}
        for k in ENV_VARS:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_no_env_vars_uses_config_toml_values(self):
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["server"]["port"], 8840)
        self.assertEqual(config["server"]["data_dir"], "./data")

    def test_port_env_var_overrides_config(self):
        os.environ["PDO_PORT"] = "8310"
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["server"]["port"], 8310)

    def test_mcp_ports_env_vars_override_config(self):
        os.environ["PDO_MCP_HTTP_PORT"] = "8311"
        os.environ["PDO_MCP_SSE_PORT"] = "8312"
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["mcp"]["http_port"], 8311)
        self.assertEqual(config["mcp"]["sse_port"], 8312)

    def test_data_dir_absolute_path_preserved(self):
        abs_path = str(Path("/tmp/test-pdo").resolve())
        os.environ["PDO_DATA_DIR"] = abs_path
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["server"]["data_dir"], abs_path)

    def test_data_dir_relative_path_resolves_to_cwd(self):
        # Relative path should resolve against CWD, not the PDO install.
        os.environ["PDO_DATA_DIR"] = "./my-project-data"
        config = config_loader.load_config(ROOT)
        expected = str((Path.cwd() / "my-project-data").resolve())
        self.assertEqual(config["server"]["data_dir"], expected)

    def test_upload_dir_relative_path_resolves_to_cwd(self):
        os.environ["PDO_UPLOAD_DIR"] = "./my-uploads"
        config = config_loader.load_config(ROOT)
        expected = str((Path.cwd() / "my-uploads").resolve())
        self.assertEqual(config["images"]["upload_dir"], expected)

    def test_empty_env_var_does_not_override(self):
        os.environ["PDO_PORT"] = ""
        config = config_loader.load_config(ROOT)
        # Empty value is ignored, default stays
        self.assertEqual(config["server"]["port"], 8840)

    def test_object_storage_env_vars_override_config(self):
        os.environ["PDO_OBJECT_STORAGE_MODE"] = "r2"
        os.environ["PDO_OBJECT_STORAGE_KEY_PREFIX"] = "pdo-test"
        os.environ["PDO_R2_BUCKET"] = "pdo-r2-dev"
        os.environ["PDO_R2_ACCOUNT_ID"] = "account-id"
        os.environ["PDO_R2_ACCESS_KEY_ID"] = "access-key"
        os.environ["PDO_R2_SECRET_ACCESS_KEY"] = "secret-key"
        os.environ["PDO_R2_ENDPOINT_URL"] = "https://example.r2.cloudflarestorage.com"

        config = config_loader.load_config(ROOT)

        self.assertEqual(config["object_storage"]["mode"], "r2")
        self.assertEqual(config["object_storage"]["key_prefix"], "pdo-test")
        self.assertEqual(config["r2"]["bucket"], "pdo-r2-dev")
        self.assertEqual(config["r2"]["account_id"], "account-id")
        self.assertEqual(config["r2"]["access_key_id"], "access-key")
        self.assertEqual(config["r2"]["secret_access_key"], "secret-key")
        self.assertEqual(
            config["r2"]["endpoint_url"],
            "https://example.r2.cloudflarestorage.com",
        )

    def test_invalid_int_env_var_warns_and_keeps_default(self):
        os.environ["PDO_PORT"] = "not-a-number"
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["server"]["port"], 8840)

    def test_all_overrides_applied_together(self):
        abs_data = str(Path("/tmp/proj-a/.pdo").resolve())
        abs_uploads = str(Path("/tmp/proj-a/uploads").resolve())
        os.environ["PDO_DATA_DIR"] = abs_data
        os.environ["PDO_PORT"] = "8310"
        os.environ["PDO_MCP_HTTP_PORT"] = "8311"
        os.environ["PDO_MCP_SSE_PORT"] = "8312"
        os.environ["PDO_UPLOAD_DIR"] = abs_uploads
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["server"]["data_dir"], abs_data)
        self.assertEqual(config["server"]["port"], 8310)
        self.assertEqual(config["mcp"]["http_port"], 8311)
        self.assertEqual(config["mcp"]["sse_port"], 8312)
        self.assertEqual(config["images"]["upload_dir"], abs_uploads)

    def test_agents_section_unchanged_by_overrides(self):
        os.environ["PDO_PORT"] = "8310"
        config = config_loader.load_config(ROOT)
        # Agent definitions must be untouched by path/port overrides
        self.assertIn("claude", config["agents"])
        self.assertEqual(config["agents"]["claude"]["command"], "claude")

    def test_config_local_home_section_overrides_home_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_text(
                """
[server]
port = 8840

[home]
local_repository_roots = ["../.."]
""".strip(),
                encoding="utf-8",
            )
            (root / "config.local.toml").write_text(
                """
[home]
local_repository_roots = ["E:/workspace", "P:/workspace"]
""".strip(),
                encoding="utf-8",
            )

            config = config_loader.load_config(root)

        self.assertEqual(
            config["home"]["local_repository_roots"],
            ["E:/workspace", "P:/workspace"],
        )

    def test_production_fly_config_enables_ordinary_chat(self):
        with (ROOT / "fly.prod.toml").open("rb") as manifest:
            fly = tomllib.load(manifest)
        overlays = [
            entry["raw_value"]
            for entry in fly["files"]
            if entry["guest_path"] == "/app/services/api/config.local.toml"
        ]
        self.assertEqual(len(overlays), 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_bytes((ROOT / "config.toml").read_bytes())
            base = config_loader.load_config(root)
            self.assertFalse(base.get("chat_submission", {}).get("enabled", False))
            (root / "config.local.toml").write_text(overlays[0], encoding="utf-8")
            effective = config_loader.load_config(root)
            self.assertIs(effective.get("chat_submission", {}).get("enabled"), True)

    def test_local_chat_rollout_accepts_only_the_boolean_enabled_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_text("[chat_submission]\nenabled = true\n", encoding="utf-8")
            for setting, expected in (
                ("", True),
                ("unrelated = true", True),
                ("enabled = false", False),
                ('enabled = "true"', False),
                ("enabled = 1", False),
            ):
                with self.subTest(setting=setting):
                    (root / "config.local.toml").write_text(f"[chat_submission]\n{setting}\n", encoding="utf-8")
                    effective = config_loader.load_config(root)
                    self.assertEqual(effective["chat_submission"], {"enabled": expected})


class CliOverrideExtractionTests(unittest.TestCase):
    """apply_cli_overrides() extracts CLI flags into env vars.

    This is the shared helper used by run.py, wrapper.py, and wrapper_api.py
    so the same flags produce the same config regardless of entry point.
    """

    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in ENV_VARS}
        for k in ENV_VARS:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_space_separated_flags_set_env_vars(self):
        argv = ["run.py", "--port", "8310", "--data-dir", "./foo"]
        config_loader.apply_cli_overrides(argv)
        self.assertEqual(os.environ["PDO_PORT"], "8310")
        self.assertEqual(os.environ["PDO_DATA_DIR"], "./foo")

    def test_equals_form_flags_set_env_vars(self):
        argv = ["run.py", "--port=8310", "--data-dir=./foo"]
        config_loader.apply_cli_overrides(argv)
        self.assertEqual(os.environ["PDO_PORT"], "8310")
        self.assertEqual(os.environ["PDO_DATA_DIR"], "./foo")

    def test_missing_flags_do_not_touch_env(self):
        argv = ["run.py"]
        config_loader.apply_cli_overrides(argv)
        for env in ENV_VARS:
            self.assertNotIn(env, os.environ)

    def test_overrides_flow_through_to_load_config(self):
        argv = ["run.py", "--port", "8315", "--mcp-http-port", "8316"]
        config_loader.apply_cli_overrides(argv)
        config = config_loader.load_config(ROOT)
        self.assertEqual(config["server"]["port"], 8315)
        self.assertEqual(config["mcp"]["http_port"], 8316)

    def test_all_five_flags_extracted(self):
        argv = [
            "run.py",
            "--data-dir", "/tmp/proj",
            "--port", "8310",
            "--mcp-http-port", "8311",
            "--mcp-sse-port", "8312",
            "--upload-dir", "/tmp/proj-uploads",
        ]
        config_loader.apply_cli_overrides(argv)
        self.assertEqual(os.environ["PDO_DATA_DIR"], "/tmp/proj")
        self.assertEqual(os.environ["PDO_PORT"], "8310")
        self.assertEqual(os.environ["PDO_MCP_HTTP_PORT"], "8311")
        self.assertEqual(os.environ["PDO_MCP_SSE_PORT"], "8312")
        self.assertEqual(os.environ["PDO_UPLOAD_DIR"], "/tmp/proj-uploads")

    def test_pass_through_separator_ignores_later_flags(self):
        # `-- --port 9999` belongs to the agent CLI, not PDO.
        # Flags AFTER `--` must NOT leak into the env.
        argv = [
            "wrapper.py", "claude",
            "--port", "8310",
            "--",
            "--port", "9999",
            "--data-dir", "/agent-arg",
        ]
        config_loader.apply_cli_overrides(argv)
        self.assertEqual(os.environ["PDO_PORT"], "8310")
        self.assertNotIn("PDO_DATA_DIR", os.environ)

    def test_pass_through_alone_ignores_everything(self):
        # If PDO flags appear only after `--`, none are applied.
        argv = [
            "wrapper.py", "claude",
            "--",
            "--port", "9999",
            "--data-dir", "/agent-arg",
        ]
        config_loader.apply_cli_overrides(argv)
        self.assertNotIn("PDO_PORT", os.environ)
        self.assertNotIn("PDO_DATA_DIR", os.environ)


if __name__ == "__main__":
    unittest.main()
