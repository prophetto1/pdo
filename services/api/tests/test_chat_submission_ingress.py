"""Isolated actual ingress tests. No product configure, database or conftest."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import unittest
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.websockets import WebSocketDisconnect

from app import main
from app.runtime.chat_scope import RuntimeRoomScope
from app.runtime.routing import HumanRoutingSnapshot, Router, classify_ordinary_input
from app.schemas.chat_submissions import (
    CommittedSubmission, MessageSubmission, SubmissionCommitUnknown, SubmissionError,
    SubmissionOrigin, SubmissionScope, normalize_submission,
)


ORIGIN = dict(organization_public_id="org-fixture", project_public_id="project-fixture",
              session_hash="parent-fixture", chat_hash="main-fixture")


def request(**changes):
    return MessageSubmission.model_validate(dict(type="message.submit", submission_id=str(uuid.uuid4()),
        text="hello", channel="general", **ORIGIN) | changes)


def status_request(**changes):
    return dict(type="message.submission.status.request", schema_version="pdo.message-submission.v1",
                submission_id=str(uuid.uuid4()), request_id=str(uuid.uuid4()), **ORIGIN) | changes


class SubmissionContractTests(unittest.TestCase):
    def test_strict_types_and_no_client_authority(self):
        for extra in ({"sender": "system"}, {"metadata": {}}, {"reply_to": True}, {"text": 3}):
            with self.assertRaises(ValidationError):
                request(**extra)

    def test_normalized_digest_preserves_interior_and_rejects_attachments(self):
        scope = SubmissionScope(*(uuid.UUID(int=x) for x in (1, 2, 3, 4, 4)), SubmissionOrigin(**ORIGIN))
        a = normalize_submission(request(text="  a  b  "), scope)
        b = normalize_submission(request(text="a  b"), scope)
        self.assertEqual(a.payload_sha256, b.payload_sha256)
        self.assertNotEqual(a.payload_sha256, normalize_submission(request(text="a b"), scope).payload_sha256)
        with self.assertRaisesRegex(SubmissionError, "attachments_not_supported"):
            normalize_submission(request(attachments=[{"url": "file:///private"}]), scope)

    def test_human_planning_never_mutates_or_guesses_an_alias(self):
        router = Router(["worker"], default_mention="none")
        snapshot = HumanRoutingSnapshot("none", frozenset({"worker", "missing"}), frozenset({"agent-id"}))
        self.assertEqual(router.plan_human_targets("@worker hello", snapshot=snapshot, eligible_aliases={"worker": ("agent-id",)}), ["agent-id"])
        self.assertEqual(router._channels, {})
        with self.assertRaisesRegex(SubmissionError, "recipient_unavailable"):
            router.plan_human_targets("@missing hello", snapshot=snapshot, eligible_aliases={"worker": ("agent-id",)})
        self.assertEqual(classify_ordinary_input("@worker /clear"), "command")
        self.assertEqual(classify_ordinary_input("/tmp/readme"), "ordinary")


USER, ORG, PROJECT, MAIN, CHILD, CATALOG = [str(uuid.UUID(int=i)) for i in range(1, 7)]


class Identity:
    valid = True
    member = True
    def validate_session(self, token):
        return {"user_id": USER} if self.valid and token == "synthetic" else None
    def get_organization_by_public_id(self, value):
        return {"id": ORG, "public_id": ORIGIN["organization_public_id"], "status": "active"}
    def get_membership(self, **kwargs):
        return {"status": "active", "role": "owner"} if self.member else None
    def get_project_by_public_id(self, **kwargs):
        return {"id": PROJECT, "project_public_id": ORIGIN["project_public_id"], "status": "active"}
    def get_project_membership(self, **kwargs):
        return {"status": "active", "role": "editor"}
    def get_chat_session_by_hash(self, **kwargs):
        return {"id": MAIN, "project_id": PROJECT, "session_hash": ORIGIN["session_hash"], "status": "active", "archived_at": None}


class Catalog:
    child = False
    def resolve_chat(self, **kwargs):
        return {"chat_session_id": CHILD if self.child else MAIN, "chat_hash": ORIGIN["chat_hash"]}
    def read_runtime_chat_scope(self, **kwargs):
        return RuntimeRoomScope(MAIN, CATALOG, CHILD if self.child else MAIN,
            ORIGIN["session_hash"], ORIGIN["chat_hash"], not self.child)


class SubmissionWebSocketTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.app = FastAPI()
        self.app.add_api_websocket_route("/ws", main.websocket_endpoint)
        self.identity, self.catalog = Identity(), Catalog()
        self.app.state.identity_store = self.identity
        self.app.state.session_chat_store = self.catalog
        self.app.state.chat_submission_schema_ready = True
        self.app.state.chat_submission_stopping = False
        self.recovery = self.app.state.chat_submission_recovery = Mock()
        engine = object()
        self.store = Mock(transaction_engine=engine)
        self.store.get_todos.return_value = {}
        self.store.get_recent_by_channels.return_value = []
        self.store.get_submission_for_message.return_value = None
        self.queue = Mock(transaction_engine=engine)
        self.router = Router(["worker"], default_mention="none")
        board = SimpleNamespace(list_all=lambda *_: [])
        for name, value in dict(app=self.app, store=self.store, agent_queue_store=self.queue,
                registry=None, router=self.router, config={"chat_submission": {"enabled": True}},
                room_settings={"channels": ["general"], "history_limit": "all"},
                rules=board, jobs=board, locked=board, schedules=board, agent_hats={}).items():
            self.stack.enter_context(patch.object(main, name, value))
        self.stack.enter_context(patch.object(main, "_room_agent_status", return_value={}))
        self.stack.enter_context(patch.object(main, "_close_disallowed_websocket_origin", AsyncMock(return_value=False)))
        # These owners are not required by an isolated ASGI handler. A call is a failure.
        for target in ("app.main.configure", "subprocess.Popen", "subprocess.run", "socket.create_connection",
                       "app.main._reconcile_pdo_chat_bundle", "app.runtime.agents.AgentTrigger.trigger_sync"):
            self.stack.enter_context(patch(target, side_effect=AssertionError("forbidden side effect")))
        self.client = self.stack.enter_context(TestClient(self.app))
        self.client.cookies.set("pdo_session", "synthetic")

    def connect(self):
        from urllib.parse import urlencode
        socket = self.stack.enter_context(self.client.websocket_connect("/ws?" + urlencode(ORIGIN)))
        ready = socket.receive_json()
        while socket.receive_json()["type"] != "status":
            pass
        return socket, ready["data"]["message_submission"]

    def accepted(self, req, *, replayed=False, deleted=False):
        receipt = {"type": "message.submit.accepted", "schema_version": "pdo.message-receipt.v1",
            **ORIGIN, "submission_id": req.submission_id, "state": "deleted" if deleted else "committed",
            "source_message_id": 0, "source_message_uid": str(uuid.uuid4()), "deliveries": [],
            "committed_at": "2026-12-03T00:00:00+00:00"}
        return CommittedSubmission(receipt, None if deleted else str(uuid.uuid4()), None, (), replayed)

    def test_authenticated_author_and_origin_are_server_owned(self):
        req = request()
        self.store.commit_human_submission.return_value = self.accepted(req)
        ws, cap = self.connect()
        self.assertTrue(cap["submit_supported"])
        ws.send_json(req.model_dump())
        reply = ws.receive_json()
        self.assertEqual(reply["type"], "message.submit.accepted")
        self.assertEqual(self.store.commit_human_submission.call_args.kwargs["scope"].user_id, uuid.UUID(USER))
        self.recovery.wake.assert_called_once()

    def test_all_uses_stable_governed_identity_and_never_name_or_foreign_fallback(self):
        own = dict(actor_id="stable-agent", runtime_session_id="runtime-owned",
                   organization_id=ORG, project_id=PROJECT, chat_session_id=MAIN)
        instances = {"different-display-name": own,
            "foreign-project": own | {"actor_id": "foreign-project", "project_id": CHILD},
            "foreign-chat": own | {"actor_id": "foreign-chat", "chat_session_id": CHILD},
            "foreign-org": own | {"actor_id": "foreign-org", "organization_id": CHILD},
            "legacy-alias": own | {"actor_id": "", "runtime_session_id": ""},
            "missing-runtime": own | {"actor_id": "missing-runtime", "runtime_session_id": ""}}
        registry = Mock(get_all=Mock(return_value=instances), is_instance_online=Mock(return_value=True),
                        get_agent_config=Mock(return_value={}))
        with patch.object(main, "registry", registry):
            ws, _ = self.connect()
            for mention in ("all", "both"):
                req = request(text="@" + mention + " hello")
                def commit(**kwargs):
                    snapshot = kwargs["routing_snapshot"]
                    self.assertEqual(snapshot.online_actor_ids, frozenset({"stable-agent"}))
                    targets = self.router.plan_human_targets(req.text, snapshot=snapshot,
                        eligible_aliases={key: (key,) for key in ("stable-agent", "foreign-project", "legacy-alias")})
                    self.assertEqual(targets, ["stable-agent"])
                    return self.accepted(req)
                self.store.commit_human_submission.side_effect = commit
                ws.send_json(req.model_dump())
                self.assertEqual(ws.receive_json()["type"], "message.submit.accepted")

    def test_capability_missing_schema_or_disabled_fails_closed(self):
        for flag in ("schema", "enabled"):
            self.app.state.chat_submission_schema_ready = flag != "schema"
            main.config["chat_submission"]["enabled"] = flag != "enabled"
            ws, cap = self.connect()
            self.assertFalse(cap["submit_supported"])
            ws.send_json(request().model_dump())
            self.assertEqual(ws.receive_json()["error"]["code"], "message.submission_unavailable")
        self.store.commit_human_submission.assert_not_called()

    def test_explicit_main_allowed_child_denied(self):
        self.catalog.child = True
        ws, cap = self.connect()
        self.assertFalse(cap["child_supported"])
        ws.send_json(request().model_dump())
        self.assertEqual(ws.receive_json()["error"]["code"], "message.child_scope_unsupported")
        self.store.commit_human_submission.assert_not_called()

    def test_revoked_auth_and_foreign_scope_leak_no_receipt(self):
        ws, _ = self.connect()
        ws.send_json(request(project_public_id="foreign").model_dump())
        self.assertEqual(ws.receive_json()["error"]["code"], "message.scope_not_found")
        self.identity.member = False
        ws.send_json(request().model_dump())
        self.assertEqual(ws.receive_json()["error"]["code"], "message.scope_not_found")
        self.identity.valid = False
        ws.send_json(request().model_dump())
        with self.assertRaises(WebSocketDisconnect) as caught:
            ws.receive_json()
        self.assertEqual(caught.exception.code, 4003)
        self.store.commit_human_submission.assert_not_called()

    def test_ambiguous_commit_reports_unknown(self):
        self.store.commit_human_submission.side_effect = SubmissionCommitUnknown()
        ws, _ = self.connect()
        ws.send_json(request().model_dump())
        reply = ws.receive_json()
        self.assertEqual(reply["type"], "message.submit.unknown")
        self.assertIsNone(reply["committed"])

    def test_deleted_retry_creates_no_wake_or_new_work(self):
        req = request()
        self.store.commit_human_submission.return_value = self.accepted(req, replayed=True, deleted=True)
        ws, _ = self.connect()
        ws.send_json(req.model_dump())
        self.assertEqual(ws.receive_json()["state"], "deleted")
        self.recovery.wake.assert_not_called()
        self.assertEqual(self.router._channels, {})

    def test_status_rechecks_access_and_has_no_content(self):
        self.store.get_submission_status.return_value = None
        ws, _ = self.connect()
        ws.send_json(dict(type="message.submission.status.request", schema_version="pdo.message-submission.v1",
                         submission_id=str(uuid.uuid4()), request_id=str(uuid.uuid4()), **ORIGIN))
        reply = ws.receive_json()
        self.assertEqual(reply["state"], "not_found")
        self.assertNotIn("text", reply)
        self.store.commit_human_submission.assert_not_called()

    def assert_status_error(self, reply, *, request_id, submission_id, code, retryable=False):
        self.assertEqual(reply, {"type": "message.submission.status.error",
            "schema_version": "pdo.message-receipt.v1", **ORIGIN,
            "request_id": request_id, "submission_id": submission_id,
            "error": {"code": code, "message": code, "retryable": retryable}})
        # Exact shape excludes committed, receipt, state, prompt and exception details.

    def assert_status_read_only(self):
        self.store.commit_human_submission.assert_not_called()
        self.assertEqual(self.queue.method_calls, [])
        self.assertEqual(self.router._channels, {})

    def test_status_database_error_does_not_assert_original_outcome(self):
        ws, _ = self.connect()
        query = status_request()
        self.store.get_submission_status.side_effect = SQLAlchemyError("private database diagnostic")
        ws.send_json(query)
        self.assert_status_error(ws.receive_json(), request_id=query["request_id"],
            submission_id=query["submission_id"], code="message.persistence_unavailable", retryable=True)
        self.assert_status_read_only()

    def test_status_scope_database_failure_keeps_canonical_correlation(self):
        ws, _ = self.connect()
        query = status_request(request_id="AABBCCDD-0000-0000-0000-000000000001",
                               submission_id="AABBCCDD-0000-0000-0000-000000000002")
        with patch.object(self.identity, "get_membership", side_effect=SQLAlchemyError("private scope diagnostic")):
            ws.send_json(query)
            self.assert_status_error(ws.receive_json(), request_id=query["request_id"].lower(),
                submission_id=query["submission_id"].lower(), code="message.persistence_unavailable", retryable=True)
        self.store.get_submission_status.assert_not_called()
        self.assert_status_read_only()

    def test_status_early_scope_denial_keeps_only_valid_correlation(self):
        ws, _ = self.connect()
        self.identity.member = False
        valid = "AABBCCDD-0000-0000-0000-000000000003"
        for request_id, submission_id, expected_request, expected_submission in (
            (valid, valid, valid.lower(), valid.lower()),
            ("bad-request", valid, None, valid.lower()),
            (valid, "bad-submission", valid.lower(), None),
            (None, True, None, None),
        ):
            with self.subTest(request_id=request_id, submission_id=submission_id):
                ws.send_json(status_request(request_id=request_id, submission_id=submission_id))
                self.assert_status_error(ws.receive_json(), request_id=expected_request,
                    submission_id=expected_submission, code="message.scope_not_found")
        self.store.get_submission_status.assert_not_called()
        self.assert_status_read_only()

    def test_status_foreign_origin_never_overrides_socket_or_discloses_receipt(self):
        ws, _ = self.connect()
        self.store.get_submission_status.return_value = {"state": "committed", "private": "foreign receipt"}
        for field in ORIGIN:
            with self.subTest(field=field):
                query = status_request(**{field: "foreign"})
                ws.send_json(query)
                self.assert_status_error(ws.receive_json(), request_id=query["request_id"],
                    submission_id=query["submission_id"], code="message.scope_not_found")
        self.store.get_submission_status.assert_not_called()
        self.assert_status_read_only()

    def test_status_unavailable_capability_preserves_uncertainty(self):
        ws, _ = self.connect()
        self.app.state.chat_submission_schema_ready = False
        query = status_request()
        ws.send_json(query)
        self.assert_status_error(ws.receive_json(), request_id=query["request_id"],
            submission_id=query["submission_id"], code="message.submission_unavailable", retryable=True)
        self.store.get_submission_status.assert_not_called()
        self.assert_status_read_only()

    def test_status_validation_errors_keep_independently_valid_ids(self):
        ws, _ = self.connect()
        valid = "AABBCCDD-0000-0000-0000-000000000004"
        cases = [
            ({"request_id": "invalid", "submission_id": valid}, None, valid.lower()),
            ({"request_id": valid, "submission_id": 42}, valid.lower(), None),
            ({"request_id": True, "submission_id": None}, None, None),
            ({"request_id": valid, "submission_id": valid, "metadata": {"text": "private prompt"}}, valid.lower(), valid.lower()),
        ]
        for changes, expected_request, expected_submission in cases:
            with self.subTest(changes=changes):
                ws.send_json(status_request(**changes))
                self.assert_status_error(ws.receive_json(), request_id=expected_request,
                    submission_id=expected_submission, code="message.invalid_request")
        self.store.get_submission_status.assert_not_called()
        self.assert_status_read_only()

    def test_status_success_states_remain_available_when_submit_disabled(self):
        main.config["chat_submission"]["enabled"] = False
        ws, capability = self.connect()
        self.assertFalse(capability["submit_supported"])
        self.assertTrue(capability["status_supported"])
        req = request()
        for state in ("committed", "deleted", "not_found"):
            with self.subTest(state=state):
                receipt = None if state == "not_found" else self.accepted(req, deleted=state == "deleted").receipt
                self.store.get_submission_status.return_value = receipt
                query = status_request(submission_id=req.submission_id)
                ws.send_json(query)
                self.assertEqual(ws.receive_json(), {"type": "message.submission.status",
                    "schema_version": "pdo.message-receipt.v1", **ORIGIN, "request_id": query["request_id"],
                    "submission_id": req.submission_id, "state": state, "receipt": receipt})
        self.recovery.wake.assert_called_once()
        self.assert_status_read_only()

    def test_status_auth_expiry_closes_without_receipt_or_error_disclosure(self):
        ws, _ = self.connect()
        self.identity.valid = False
        ws.send_json(status_request())
        with self.assertRaises(WebSocketDisconnect) as caught:
            ws.receive_json()
        self.assertEqual(caught.exception.code, 4003)
        self.store.get_submission_status.assert_not_called()
        self.assert_status_read_only()

    def test_committed_original_lookup_can_fail_then_succeed_with_same_id(self):
        req = request()
        committed = self.accepted(req)
        self.store.commit_human_submission.return_value = committed
        ws, _ = self.connect()
        ws.send_json(req.model_dump())
        self.assertEqual(ws.receive_json(), committed.receipt)
        channels_before = dict(self.router._channels)
        self.store.get_submission_status.side_effect = [SQLAlchemyError("private lookup diagnostic"), committed.receipt]
        queries = [status_request(submission_id=req.submission_id) for _ in range(2)]
        ws.send_json(queries[0])
        self.assert_status_error(ws.receive_json(), request_id=queries[0]["request_id"],
            submission_id=req.submission_id, code="message.persistence_unavailable", retryable=True)
        ws.send_json(queries[1])
        reply = ws.receive_json()
        self.assertEqual(reply["type"], "message.submission.status")
        self.assertEqual(reply["request_id"], queries[1]["request_id"])
        self.assertEqual(reply["submission_id"], req.submission_id)
        self.assertEqual(reply["state"], "committed")
        self.assertEqual(reply["receipt"], committed.receipt)
        self.assertEqual([call.kwargs["submission_id"] for call in self.store.get_submission_status.call_args_list], [req.submission_id]*2)
        self.store.commit_human_submission.assert_called_once()
        self.assertEqual(self.queue.method_calls, [])
        self.assertEqual(self.router._channels, channels_before)

    def test_submit_rejection_keeps_current_request_contract(self):
        ws, _ = self.connect()
        req = request(attachments=[{"url": "https://example.invalid/x"}])
        ws.send_json(req.model_dump())
        reply = ws.receive_json()
        self.assertEqual(reply["type"], "message.submit.rejected")
        self.assertIs(reply["committed"], False)
        self.assertEqual(reply["submission_id"], req.submission_id)
        self.assertNotIn("request_id", reply)
        self.assert_status_read_only()

    def test_legacy_bypass_uses_receipt_lookup_and_missing_schema_preserves_old_path(self):
        import asyncio
        message = dict(chat_session_id=MAIN, id=0, text="hello",
                       metadata={"pdo_submission_v1": {"receipt_id": "forged"}})
        with patch.object(main, "_organization_id_for_chat_session", side_effect=AssertionError("legacy path reached")):
            self.store.get_submission_for_message.return_value = "real-fk-receipt"
            asyncio.run(main._handle_new_message(message))
            self.store.get_submission_for_message.return_value = None
            with self.assertRaisesRegex(AssertionError, "legacy path reached"):
                asyncio.run(main._handle_new_message(message))
            self.app.state.chat_submission_schema_ready = False
            self.store.get_submission_for_message.reset_mock()
            with self.assertRaisesRegex(AssertionError, "legacy path reached"):
                asyncio.run(main._handle_new_message(message))
            self.store.get_submission_for_message.assert_not_called()

    def test_attachments_and_extra_metadata_rejected_before_mutation(self):
        ws, _ = self.connect()
        ws.send_json(request(attachments=[{"url": "https://example.invalid/x"}]).model_dump())
        self.assertEqual(ws.receive_json()["error"]["code"], "message.attachments_not_supported")
        ws.send_json(request().model_dump() | {"metadata": {"pdo_submission_v1": {}}})
        self.assertEqual(ws.receive_json()["error"]["code"], "message.invalid_request")
        self.store.commit_human_submission.assert_not_called()


if __name__ == "__main__":
    unittest.main()
