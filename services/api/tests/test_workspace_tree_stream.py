"""Finite ROOT-T03 regressions: generated repositories, no DB or real account."""
from __future__ import annotations

import json
import asyncio
import inspect
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import workspace_files
from tests.test_project_workspace import _base, _client


class WorkspaceTreeStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory(prefix="pdo-tree-stream-tests-")
        cls.root = Path(cls.scratch.name).resolve()
        cls.large = cls.root / "large"
        cls.large.mkdir()
        subprocess.run(["git", "init", "-q", str(cls.large)], check=True, capture_output=True)
        cls.expected_files = set()
        cls.expected_directories = set()
        for group in range(90):
            directory = f"group-{group:03d}"
            (cls.large / directory).mkdir()
            cls.expected_directories.add(directory)
            for number in range(100):
                relative = f"{directory}/file-{number:03d}.txt"
                (cls.large / relative).touch()
                cls.expected_files.add(relative)
        (cls.large / "directory-only" / "nested").mkdir(parents=True)
        cls.expected_directories.update({"directory-only", "directory-only/nested"})
        (cls.large / ".gitignore").write_text("ignored/\n", encoding="utf-8")
        cls.expected_files.add(".gitignore")
        (cls.large / "ignored").mkdir()
        (cls.large / "ignored" / "not-visible.txt").touch()
        cls.small = cls.root / "small"
        cls.small.mkdir()
        (cls.small / "visible.txt").write_text("synthetic", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        # TemporaryDirectory owns only its generated subtree, never a checkout.
        cls.scratch.cleanup()

    def pages(self, root=None, cancel_event=None, page_size=128):
        implementation = getattr(workspace_files, "iter_tree_pages", None)
        self.assertTrue(callable(implementation), "Missing incremental repository reader")
        return implementation(root=root or self.large,
                              cancel_event=cancel_event or threading.Event(),
                              page_size=page_size)

    def test_git_pages_cover_every_eligible_row_once_beyond_old_limit(self):
        pages = list(self.pages())
        files = [f for page in pages for f in page["files"]]
        directories = [d for page in pages for d in page["directories"]]
        self.assertGreater(len(files) + len(directories), 8000)
        self.assertEqual(set(files), self.expected_files)
        self.assertEqual(set(directories), self.expected_directories)
        self.assertEqual(len(files), len(set(files)))
        self.assertEqual(len(directories), len(set(directories)))
        self.assertTrue(all(len(p["files"]) + len(p["directories"]) <= 128 for p in pages))
        self.assertIn("group-089/file-099.txt", files)

    def test_first_page_precedes_full_candidate_validation(self):
        checked = 0
        original = workspace_files.resolve_workspace_path

        def counted(*args, **kwargs):
            nonlocal checked
            checked += 1
            return original(*args, **kwargs)

        with patch.object(workspace_files, "resolve_workspace_path", side_effect=counted):
            iterator = self.pages()
            first = next(iterator)
            iterator.close()
        self.assertGreater(len(first["files"]) + len(first["directories"]), 0)
        self.assertLess(checked, 256, "First page must not validate the whole repository")

    def test_attached_non_git_keeps_directory_only_and_internal_policy(self):
        with tempfile.TemporaryDirectory(prefix="pdo-tree-plain-") as name:
            root = Path(name).resolve()
            (root / "empty" / "child").mkdir(parents=True)
            (root / ".pdo" / ".control").mkdir(parents=True)
            (root / ".pdo" / ".control" / "private.txt").touch()
            (root / "visible.txt").touch()
            pages = list(self.pages(root))
            self.assertEqual({f for p in pages for f in p["files"]}, {"visible.txt"})
            self.assertEqual({d for p in pages for d in p["directories"]},
                             {"empty", "empty/child", ".pdo"})

    def test_cancel_stops_validation_before_next_page(self):
        event = threading.Event()
        iterator = self.pages(cancel_event=event)
        next(iterator)
        event.set()
        error_type = getattr(workspace_files, "WorkspaceTreeCancelled", None)
        self.assertTrue(isinstance(error_type, type), "Missing explicit canceled-reader outcome")
        at = time.perf_counter()
        with self.assertRaises(error_type):
            next(iterator)
        self.assertLess(time.perf_counter() - at, 1)

    def test_cancel_terminates_and_reaps_owned_git_process(self):
        event = threading.Event()
        created = []
        original = subprocess.Popen

        def slow_git(*_args, **kwargs):
            child = original([sys.executable, "-B", "-c", "import time; time.sleep(30)"], **kwargs)
            created.append(child)
            threading.Timer(0.1, event.set).start()
            return child

        iterator = self.pages(cancel_event=event)
        error_type = getattr(workspace_files, "WorkspaceTreeCancelled", None)
        self.assertTrue(isinstance(error_type, type), "Missing explicit canceled-reader outcome")
        at = time.perf_counter()
        try:
            with patch.object(workspace_files.subprocess, "Popen", side_effect=slow_git):
                with self.assertRaises(error_type):
                    next(iterator)
            self.assertTrue(created, "Probe must exercise a real owned subprocess")
            self.assertTrue(all(child.poll() is not None for child in created))
            self.assertLess(time.perf_counter() - at, 1)
        finally:
            for child in created:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=2)

    def test_negotiated_endpoint_supplies_versioned_pages_and_completion(self):
        client, _store = _client({"chat-a": self.small})
        with client:
            response = client.get(f"{_base('project-a')}/tree",
                                  headers={"Accept": "application/x-ndjson"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/x-ndjson", response.headers["content-type"])
        frames = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([f["sequence"] for f in frames], list(range(len(frames))))
        self.assertTrue(all(f["protocol"] == "pdo.workspace.tree.v1" for f in frames))
        self.assertTrue(all(f["repository_public_id"] == "repository-chat-a" for f in frames))
        self.assertTrue(all(f["repository_attachment_public_id"] == "attachment-chat-a" for f in frames))
        self.assertEqual(frames[-1]["kind"], "complete")
        self.assertEqual(frames[-1]["file_count"], 1)
        self.assertEqual([p for frame in frames for p in frame["files"]], ["visible.txt"])
        self.assertEqual(frames[0]["sort_keys"], {"visible.txt": "visible.txt"})
        self.assertEqual(frames[-1]["sort_keys"], {})

    def test_legacy_json_shape_is_preserved(self):
        client, _store = _client({"chat-a": self.small})
        with client:
            response = client.get(f"{_base('project-a')}/tree")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "repository_public_id": "repository-chat-a",
            "repository_attachment_public_id": "attachment-chat-a",
            "root": "small", "files": ["visible.txt"], "directories": [], "truncated": False,
        })

    def test_accept_requires_an_exact_nonzero_stream_preference(self):
        cases = [
            ('application/json, application/x-ndjson;q=0', False),
            ('application/x-ndjson-not-the-type', False),
            ('text/plain;profile="application/x-ndjson"', False),
            ('*/*', False),
            ('application/json;q=1, application/x-ndjson;q=0.5', False),
            ('application/json;q=0.5, application/x-ndjson;q=1', True),
            ('Application/X-Ndjson;Q=0.1', True),
            ('application/x-ndjson;q=invalid', False),
            ('application/x-ndjson;q=0, */*;q=1', False),
        ]
        client, _store = _client({"chat-a": self.small})
        with client:
            for accept, streamed in cases:
                with self.subTest(accept=accept):
                    response = client.get(f"{_base('project-a')}/tree", headers={"Accept": accept})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual('application/x-ndjson' in response.headers['content-type'], streamed)
                    if not streamed:
                        self.assertEqual(response.json()['files'], ['visible.txt'])

    def test_foreign_attachment_is_denied_before_enumeration(self):
        client, _store = _client({"chat-a": self.small})
        with patch.object(workspace_files, "iter_tree_pages", create=True) as reader:
            with client:
                response = client.get(f"{_base('project-b')}/tree",
                                      headers={"Accept": "application/x-ndjson"})
            self.assertEqual(response.status_code, 404)
            reader.assert_not_called()
            self.assertNotIn("visible.txt", response.text)

    def test_non_loopback_still_denied(self):
        client, _store = _client({"chat-a": self.small})
        remote = TestClient(client.app, client=("203.0.113.10", 55123))
        try:
            response = remote.get(f"{_base('project-a')}/tree",
                                  headers={"Accept": "application/x-ndjson"})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["detail"]["code"], "loopback_runtime_required")
        finally:
            remote.close()
            client.close()

    def _asgi_exchange(self, *, send_failure=False, rebind=False):
        client, store = _client({"chat-a": self.large})
        finished = threading.Event()
        original = workspace_files.iter_tree_pages
        frames = []
        timings = {}

        def observed(*args, **kwargs):
            try:
                yield from original(*args, **kwargs)
            finally:
                finished.set()

        async def run():
            incoming = asyncio.Queue()
            await incoming.put({"type": "http.request", "body": b"", "more_body": False})

            async def receive():
                return await incoming.get()

            async def send(message):
                if message["type"] != "http.response.body" or not message.get("body"):
                    return
                for line in message["body"].decode().splitlines():
                    frame = json.loads(line)
                    frames.append(frame)
                    if frame["kind"] == "page" and "cancel_at" not in timings:
                        timings["cancel_at"] = time.perf_counter()
                        if rebind:
                            store.roots["chat-a"] = self.small
                        elif send_failure:
                            raise OSError("Synthetic disconnected transport")
                        else:
                            await incoming.put({"type": "http.disconnect"})

            scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4" if send_failure else "2.3"},
                     "http_version": "1.1", "method": "GET", "scheme": "http", "path": f"{_base('project-a')}/tree",
                     "raw_path": f"{_base('project-a')}/tree".encode(), "root_path": "", "query_string": b"",
                     "headers": [(b"host", b"testserver"), (b"accept", b"application/x-ndjson")],
                     "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 18861)}
            from starlette.requests import ClientDisconnect
            try:
                await asyncio.wait_for(client.app(scope, receive, send), timeout=5)
            except ClientDisconnect:
                if not send_failure:
                    raise
            timings["returned"] = time.perf_counter()
            timings["joined_before_return"] = finished.is_set()

        try:
            with patch.object(workspace_files, "iter_tree_pages", side_effect=observed):
                asyncio.run(run())
        finally:
            client.close()
        return frames, timings

    def test_actual_asgi_disconnect_stops_and_joins_reader_within_one_second(self):
        frames, timings = self._asgi_exchange()
        self.assertTrue(frames)
        self.assertTrue(timings["joined_before_return"])
        self.assertLess(timings["returned"] - timings["cancel_at"], 1)
        self.assertNotIn("complete", [f["kind"] for f in frames])

    def test_asgi_send_failure_also_disposes_worker_before_return(self):
        _frames, timings = self._asgi_exchange(send_failure=True)
        self.assertTrue(timings["joined_before_return"])
        self.assertLess(timings["returned"] - timings["cancel_at"], 1)

    def test_attachment_rebind_stops_old_stream_without_complete(self):
        frames, timings = self._asgi_exchange(rebind=True)
        self.assertTrue(timings["joined_before_return"])
        self.assertEqual([f["kind"] for f in frames], ["page", "error"])
        self.assertEqual(frames[-1]["error"]["code"], "workspace_authority_changed")

    def test_tracked_ignored_literal_names_and_missing_entries_preserve_policy(self):
        with tempfile.TemporaryDirectory(prefix="pdo-tree-policy-") as name:
            root = Path(name).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
            (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
            (root / "ignored").mkdir()
            (root / "ignored" / "tracked.txt").touch()
            (root / "gone.txt").touch()
            subprocess.run(["git", "-C", str(root), "add", "-f", "ignored/tracked.txt", "gone.txt"], check=True, capture_output=True)
            (root / "ignored" / "hidden.txt").touch()
            (root / "gone.txt").unlink()
            (root / "spaced café.txt").touch()
            pages = list(self.pages(root))
            self.assertEqual({f for p in pages for f in p["files"]}, {".gitignore", "ignored/tracked.txt", "spaced café.txt"})
            self.assertEqual({d for p in pages for d in p["directories"]}, {"ignored"})

    def test_partial_scan_error_is_explicit_and_does_not_expose_os_details(self):
        def broken(**_kwargs):
            yield {"root": "small", "files": ["visible.txt"], "directories": [], "file_count": 1, "directory_count": 0}
            raise OSError("private operating-system path must not be returned")
        client, _store = _client({"chat-a": self.small})
        with patch.object(workspace_files, "iter_tree_pages", side_effect=broken), client:
            response = client.get(f"{_base('project-a')}/tree", headers={"Accept": "application/x-ndjson"})
        frames = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([f["kind"] for f in frames], ["page", "error"])
        self.assertNotIn("private operating-system", response.text)
        self.assertEqual(frames[-1]["error"]["code"], "workspace_tree_failed")


class RetainedWorkspaceRegressions(unittest.TestCase):
    """Invoke the unchanged, dependency-free tests with their declared temp inputs.

    These are selected real test functions, not a claim that the DB-backed pytest
    suite ran. No pytest/product database guard is overridden or disabled.
    """


def _install_retained_tests():
    import pytest
    from tests import test_project_workspace as reads
    from tests import test_project_workspace_authority as authority
    from tests import test_project_workspace_mutations as mutations
    from tests import test_project_workspace_watch as watch
    selections = {
        reads: [
            "test_canonical_workspace_reads_exact_room_attachment_without_global_root",
            "test_canonical_workspace_shape_failure_and_attachment_failures_do_not_enumerate",
            "test_non_git_workspace_tree_and_changes_remain_usable",
            "test_git_workspace_tree_includes_nested_directory_only_branches",
            "test_non_git_workspace_does_not_require_git_binary",
            "test_link_detection_handles_python_311_windows_reparse_points",
            "test_explicit_root_reader_rejects_binary_and_oversized_content",
            "test_explicit_root_reader_rejects_invalid_utf8_without_replacement",
            "test_tree_sorting_is_casefolded_and_stable",
            "test_canonical_workspace_rejects_non_loopback_client",
        ],
        authority: [
            "test_exact_session_authority_contains_attachment_and_durable_custody",
            "test_exact_session_authority_rejects_unavailable_root",
            "test_project_custody_is_conversation_independent_and_exact",
            "test_authority_change_uses_the_callers_error_vocabulary",
            "test_shared_path_authority_accepts_a_valid_repository_path",
        ],
        mutations: [
            "test_scoped_mutation_routes_dispatch_typed_bodies_and_raw_stream",
            "test_import_staging_and_commit_run_off_the_async_route_loop",
            "test_import_rejects_wrong_content_type_and_declared_oversize_before_staging",
            "test_json_mutations_reject_declared_and_streamed_oversize_before_dispatch",
            "test_mutation_route_shape_errors_remain_422_and_foreign_attachment_is_404",
            "test_mutation_rejects_stale_attachment_authority_before_dispatch",
        ],
        watch: [
            "test_native_repository_watch_emits_bounded_path_free_room_frame",
            "test_watch_is_exact_room_shared_and_stops_after_last_subscriber",
            "test_same_room_can_overlap_old_and_new_attachment_roots",
            "test_git_index_event_invalidates_changes_without_leaking_metadata_path",
            "test_native_watch_failure_emits_unavailable_without_polling_fallback",
            "test_recreated_native_watch_uses_a_new_epoch",
            "test_repository_watch_wire_frame_binds_exact_public_authority",
        ],
    }
    for module, names in selections.items():
        for name in names:
            function = getattr(module, name)
            parameters = inspect.signature(function).parameters
            if set(parameters) - {"tmp_path", "monkeypatch"}:
                raise RuntimeError(f"Retained test fixture contract changed: {name}")

            def run(self, function=function, parameters=parameters):
                with tempfile.TemporaryDirectory(prefix="pdo-tree-retained-") as temporary, pytest.MonkeyPatch.context() as monkeypatch:
                    inputs = {"tmp_path": Path(temporary), "monkeypatch": monkeypatch}
                    function(**{key: inputs[key] for key in parameters})
            setattr(RetainedWorkspaceRegressions, name, run)


_install_retained_tests()


if __name__ == "__main__":
    unittest.main()
