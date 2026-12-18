import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402

from app import main as app_module  # noqa: E402
from conftest import pdo_test_configure  # noqa: E402


def _headers():
    return conftest.session_headers()


class ThemeSettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pdo_test_configure(self.tmp.name, session_token="theme-test-token")
        self.client = TestClient(app_module.app)

    def tearDown(self):
        self.client.close()

    def test_theme_catalog_lists_tokenized_themes(self):
        response = self.client.get("/api/themes", headers=_headers())

        self.assertEqual(response.status_code, 200)
        body = response.json()
        theme_ids = [theme["id"] for theme in body["items"]]
        self.assertEqual(theme_ids, ["day", "night"])
        self.assertEqual(body["selected_theme"], "night")
        self.assertEqual(body["items"][0]["html_classes"], [])
        self.assertEqual(body["items"][1]["html_classes"], ["dark"])

    def test_patch_settings_persists_selected_theme(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={"selected_theme": "day"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["selected_theme"], "day")
        settings_path = Path(self.tmp.name) / "settings.json"
        self.assertFalse(settings_path.exists())
        saved = self.client.get("/api/settings", headers=_headers())
        self.assertEqual(saved.json()["selected_theme"], "day")

    def test_patch_settings_rejects_retired_theme_ids(self):
        for theme_id in ("catppuccin", "ember", "graphite"):
            response = self.client.patch(
                "/api/settings",
                headers=_headers(),
                json={"selected_theme": theme_id},
            )
            self.assertEqual(response.status_code, 400, theme_id)
            self.assertEqual(response.json()["error"], "selected_theme is not available")

    def test_patch_settings_persists_fonts(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={"fonts": {"ui": "geist", "mono": "ibm-plex-mono"}},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fonts"], {"ui": "geist", "mono": "ibm-plex-mono"})
        settings_path = Path(self.tmp.name) / "settings.json"
        self.assertFalse(settings_path.exists())
        saved = self.client.get("/api/settings", headers=_headers())
        self.assertEqual(saved.json()["fonts"], {"ui": "geist", "mono": "ibm-plex-mono"})

    def test_patch_settings_persists_type_overrides(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={
                "type_overrides": {
                    "roles": {
                        "display.title": {
                            "family": "space-grotesk",
                            "size": "32px",
                            "line": "38px",
                            "weight": 650,
                        },
                    },
                },
            },
        )

        self.assertEqual(response.status_code, 200)
        expected = {
            "roles": {
                "display.title": {
                    "family": "space-grotesk",
                    "size": "32px",
                    "line": "38px",
                    "weight": 650,
                },
            },
        }
        self.assertEqual(response.json()["type_overrides"], expected)
        settings_path = Path(self.tmp.name) / "settings.json"
        self.assertFalse(settings_path.exists())
        saved = self.client.get("/api/settings", headers=_headers())
        self.assertEqual(saved.json()["type_overrides"], expected)

    def test_patch_settings_persists_app_shell_layout(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={"app_shell_layout": "sidebar"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["app_shell_layout"], "sidebar")
        saved = self.client.get("/api/settings", headers=_headers())
        self.assertEqual(saved.json()["app_shell_layout"], "sidebar")

    def test_patch_settings_rejects_unknown_type_override_key(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={
                "type_overrides": {
                    "roles": {
                        "display.title": {
                            "shadow": "large",
                        },
                    },
                },
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "type_overrides.shadow is not available")

    def test_patch_settings_rejects_unknown_font_slot(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={"fonts": {"bogus": "whatever"}},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "font slot is not available")

    def test_patch_settings_schema(self):
        response = self.client.get("/api/settings/schema", headers=_headers())

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["required"], ["selected_theme"])
        self.assertIn("selected_theme", body["properties"])
        self.assertIn("app_shell_layout", body["properties"])
        self.assertIn("fonts", body["properties"])
        self.assertIn("type_overrides", body["properties"])
        self.assertNotIn("font", body["properties"])
        self.assertNotIn("contrast", body["properties"])

    def test_patch_settings_rejects_unknown_theme(self):
        response = self.client.patch(
            "/api/settings",
            headers=_headers(),
            json={"selected_theme": "solarized"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "selected_theme is not available")
        current = self.client.get("/api/settings", headers=_headers())
        self.assertEqual(current.json()["selected_theme"], "night")


if __name__ == "__main__":
    unittest.main()
