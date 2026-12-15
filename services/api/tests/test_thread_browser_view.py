from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.deps import current_session
from app.auth.local_runtime import require_local_runtime_session
from app.routes.thread_browser import conversation, router
from app.runtime.thread_browser import ControlConflict, TabUnavailable, publish_local_browser_tab
from app.session_scope import SessionScope
from tests.test_project_write_role_gate import _ScopeStore


class RecordedTab:
    def __init__(self):
        self.clicks = []

    def thread_frame(self):
        return "recorded"

    def thread_click(self, x, y):
        self.clicks.append((x, y))


class ThreadBrowserTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.scope = SessionScope(
            user_id="owner", organization_id="org", organization_public_id="org-public", membership_role="owner",
            project_id="project-a", project_public_id="alpha", project_membership_role="owner",
            chat_session_id="session-id", session_hash="room", chat_hash="main",
        )
        self.app.dependency_overrides[conversation] = lambda: self.scope
        self.app.dependency_overrides[require_local_runtime_session] = lambda: {"user_id": self.scope.user_id}
        self.client = self.enterContext(TestClient(self.app))
        self.registry = self.app.state.thread_browsers
        self.now = 100
        self.registry._clock = lambda: self.now
        self.driver = RecordedTab()
        self.published = self.enterContext(self.registry.publish(self.scope, self.driver, "Preview", "Local runtime"))
        self.route = "/api/o/org-public/projects/alpha/sessions/room/chats/main/browser-tabs"
        self.tab = self.route + "/" + self.published.id
        self.token = "a" * 32

    def control(self, action, token=None):
        return self.client.post(self.tab + "/control", json={"action": action, "token": token or self.token})

    def click(self, token=None, **coords):
        return self.client.post(self.tab + "/click", json={"token": token or self.token, **coords})

    def test_observe_takeover_return_and_reopen_same_runtime_target(self):
        before = self.client.get(self.tab + "/frame")
        self.assertEqual(before.json()["controller"], "runtime")
        self.assertEqual(before.headers["cache-control"], "private, no-store")
        self.assertEqual(self.control("claim").json()["controller"], "you")
        self.assertEqual(self.control("renew").status_code, 200)
        with self.assertRaises(ControlConflict):
            self.published.runtime_click(.5, .5)
        self.assertEqual(self.click(x=.2, y=.4).status_code, 204)
        self.assertEqual(self.control("release").json()["controller"], "runtime")
        self.published.runtime_click(.5, .5)
        self.assertEqual(self.driver.clicks, [(.2, .4), (.5, .5)])
        self.assertEqual(self.client.get(self.route).json()["items"][0]["id"], before.json()["id"])

    def test_competing_views_and_expired_lease_cannot_act(self):
        self.control("claim").raise_for_status()
        other = "b" * 32
        self.assertEqual(self.control("claim", other).status_code, 409)
        self.assertEqual(self.control("release", other).status_code, 409)
        self.assertEqual(self.click(other, x=0, y=0).status_code, 409)
        self.now += self.published.lease_seconds
        self.assertEqual(self.control("renew").status_code, 409)
        self.assertEqual(self.click(x=0, y=0).status_code, 409)
        self.published.runtime_click(.1, .2)
        self.assertEqual(self.driver.clicks, [(.1, .2)])

    def test_other_user_viewer_and_invalid_coordinates(self):
        self.control("claim").raise_for_status()
        self.assertEqual(self.click(x=-1, y=0).status_code, 422)
        self.scope = self.scope.model_copy(update={"user_id": "another"})
        self.assertEqual(self.control("renew").status_code, 409)
        self.scope = self.scope.model_copy(update={"user_id": "owner", "project_membership_role": "viewer"})
        self.assertEqual(self.client.get(self.tab + "/frame").status_code, 200)
        self.assertFalse(self.client.get(self.route).json()["can_control"])

        # Exercise the production project write dependency before tab lookup.
        self.app.dependency_overrides.pop(conversation)
        self.app.state.identity_store = _ScopeStore("viewer")
        self.app.dependency_overrides[current_session] = lambda: {"user_id": self.scope.user_id}
        response = self.click(x=0, y=0)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "project write access denied")
        self.assertEqual(self.driver.clicks, [])

    def test_exact_tab_identity_is_scoped_for_all_reads_and_writes(self):
        original = self.scope
        for field in ("organization_id", "project_id", "chat_session_id", "chat_hash"):
            with self.subTest(field=field):
                self.scope = original.model_copy(update={field: "another"})
                self.assertEqual(self.client.get(self.route).json()["items"], [])
                self.assertEqual(self.client.get(self.tab + "/frame").status_code, 404)
                self.assertEqual(self.control("claim").status_code, 404)
                self.assertEqual(self.click(x=0, y=0).status_code, 404)
        self.assertEqual(self.driver.clicks, [])

    def test_runtime_shutdown_revokes_handles_and_ends_a_claim(self):
        self.control("claim").raise_for_status()
        self.registry.close()
        self.assertEqual(self.client.get(self.tab + "/frame").status_code, 404)
        with self.assertRaises(TabUnavailable):
            self.published.runtime_click(.1, .2)

    def test_only_runtime_publishes_a_bound_local_target(self):
        self.assertEqual(self.client.post(self.route, json={}).status_code, 405)
        with self.assertRaises(ValueError), publish_local_browser_tab(
            self.registry, self.scope, runtime_name="Local", title="Preview",
            process=Mock(args=[], poll=lambda: None), profile=Path("unowned"), target_id="a" * 32,
        ):
            self.fail("Unowned profile accepted")

    def test_a_surviving_physical_target_stays_with_its_original_conversation(self):
        other = self.scope.model_copy(update={"project_id": "other"})
        running = [True]
        def alive():
            return running[0]
        with self.registry.bind_target(self.scope, "physical-target", alive):
            for owner in (self.scope, other):
                with self.assertRaises(ControlConflict), self.registry.bind_target(owner, "physical-target", alive):
                    self.fail("A second publisher acquired the same live page")
        with self.assertRaises(ControlConflict), self.registry.bind_target(other, "physical-target", alive):
            self.fail("A surviving page changed project after unpublishing")
        with self.registry.bind_target(self.scope, "physical-target", alive):
            running[0] = False
        with self.assertRaises(TabUnavailable), self.registry.bind_target(self.scope, "physical-target", alive):
            self.fail("A dead process retained a usable tab")
