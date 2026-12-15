"""Isolated contract/security checks. No application configuration or file reader."""
from __future__ import annotations

from dataclasses import replace
import unittest
import uuid
from unittest.mock import Mock, patch
from pathlib import Path

from pydantic import ValidationError
from app.schemas.tool_results import (
    FileInspectionRequest, FileInspectionAccepted, FileInspectionRejected,
    FileInspectionUnknown, FileInspectionCancel, FileToolCapability, ToolEvent,
    ToolSnapshot, ToolSnapshotRequest, ToolSnapshotRejected, safe_error,
)
from app.tool_read_authorization import (
    FileAuthorityValidator, FileToolError, InspectionContext, ControlledFilePolicy,
)

AGENT = "agent-" + "a" * 20
RUNTIME = "rt_" + "b" * 32
ORIGIN = dict(organization_public_id="org-test", project_public_id="project-test",
              session_hash="parent-test", chat_hash="main-test")


def request_dict():
    return dict(type="tool.inspect_file.request", request_id=str(uuid.uuid4()),
                recipient_agent_public_id=AGENT, channel="general",
                resource=dict(kind="file_ref", repository_public_id="repo-test",
                              repository_attachment_public_id="attachment-test",
                              path="README.md", expected_revision="a" * 64))


def event_dict():
    delivery = str(uuid.uuid4())
    return dict(schema_version="pdo.tool-result-event.v1", event_id=str(uuid.uuid4()),
                inspection_request_id=str(uuid.uuid4()), sequence=1, **ORIGIN,
                source_message_id=0, source_message_uid=str(uuid.uuid4()),
                agent_public_id=AGENT, runtime_session_id=RUNTIME, delivery_id=delivery,
                run_id="delivery:" + delivery, tool_call_id=str(uuid.uuid4()),
                tool_name="workspace_read_file", status="completed", occurred_at="2026-12-03T00:00:00Z",
                resource=dict(kind="file_ref", repository_public_id="repo-test",
                              repository_attachment_public_id="attachment-test", path="README.md",
                              revision="a" * 64, size=0), error=None)


class ContractTests(unittest.TestCase):
    def test_valid_shapes_and_identity_kinds(self):
        r = FileInspectionRequest.model_validate(request_dict())
        e = ToolEvent.model_validate(event_dict())
        self.assertEqual(e.source_message_id, 0)
        self.assertEqual(e.runtime_session_id, RUNTIME)
        accepted = {k: v for k, v in e.model_dump().items() if k in (
            *ORIGIN, "source_message_id", "source_message_uid", "agent_public_id",
            "runtime_session_id", "delivery_id", "run_id", "tool_call_id")}
        accepted.update(type="tool.inspect_file.accepted", request_id=r.request_id, status="queued")
        FileInspectionAccepted.model_validate(accepted)
        FileInspectionCancel.model_validate(dict(type="tool.inspect_file.cancel", request_id=r.request_id,
                                                delivery_id=e.delivery_id, tool_call_id=e.tool_call_id))
        snapshot = dict(type="tool.snapshot", request_id=r.request_id, **ORIGIN,
                        events=[e.model_dump()], complete=True, next_cursor=None)
        ToolSnapshot.model_validate(snapshot)
        FileToolCapability.model_validate(dict(schema_version="pdo.file-tool-capability.v1",
            request_supported=False, lookup_supported=True, snapshot_supported=True, cancel_supported=False,
            event_schema="pdo.tool-result-event.v1", scope_kind="main", child_supported=False,
            tool_name="workspace_read_file", reason="tool.disabled", max_snapshot_limit=50))

    def test_forbid_coercion_extra_authority_and_invalid_nested_resource(self):
        for key, val in [("request_id", 5), ("recipient_agent_public_id", "bad/id"),
                         ("recipient_agent_public_id", "a" * 81),
                         ("issuer_user_id", str(uuid.uuid4())), ("channel", ["general"]),
                         ("pdo_submission_v1", {"receipt_id": str(uuid.uuid4())})]:
            with self.subTest(key=key), self.assertRaises(ValidationError):
                FileInspectionRequest.model_validate(request_dict() | {key: val})
        for key, val in [("kind", "text"), ("expected_revision", "A" * 64),
                         ("root", "C:/private"), ("path", "../README.md"),
                         ("path", "./README.md"), ("path", "C:\\README.md"), ("path", "file%2fsecret")]:
            r = request_dict()
            r["resource"][key] = val
            with self.subTest(key=key, val=val), self.assertRaises(ValidationError):
                FileInspectionRequest.model_validate(r)

    def test_result_consistency_and_snapshot_origin_and_duplicate_call(self):
        cases = [("sequence", True), ("source_message_id", "0"), ("source_message_id", -1),
                 ("source_message_uid", RUNTIME), ("runtime_session_id", str(uuid.uuid4())),
                 ("run_id", "delivery:" + str(uuid.uuid4())), ("occurred_at", "yesterday"),
                 ("organization_public_id", " org-test"), ("status", "awaiting_input"),
                 ("error", safe_error("tool.resource_denied").model_dump()), ("resource", None)]
        for key, value in cases:
            with self.subTest(key=key), self.assertRaises(ValidationError):
                ToolEvent.model_validate(event_dict() | {key: value})
        e = event_dict()
        e["resource"]["size"] = True
        with self.assertRaises(ValidationError):
            ToolEvent.model_validate(e)
        e = event_dict()
        e["project_public_id"] = "foreign"
        with self.assertRaises(ValidationError):
            ToolSnapshot.model_validate(dict(type="tool.snapshot", request_id=str(uuid.uuid4()),
                **ORIGIN, events=[e], complete=True, next_cursor=None))
        e = event_dict()
        with self.assertRaises(ValidationError):
            ToolSnapshot.model_validate(dict(type="tool.snapshot", request_id=str(uuid.uuid4()),
                **ORIGIN, events=[e, e], complete=True, next_cursor=None))

    def test_unknown_is_neither_receipt_nor_noncommit_and_errors_are_safe(self):
        frame = dict(type="tool.inspect_file.unknown", request_id=str(uuid.uuid4()), **ORIGIN,
                     error=safe_error("tool.commit_unknown").model_dump())
        FileInspectionUnknown.model_validate(frame)
        for extra in ({"committed": False}, {"delivery_id": str(uuid.uuid4())}, {"request_id": None},
                      {"error": safe_error("tool.resource_denied").model_dump()}):
            with self.assertRaises(ValidationError):
                FileInspectionUnknown.model_validate(frame | extra)
        frame["type"] = "tool.inspect_file.rejected"
        with self.assertRaises(ValidationError):
            FileInspectionRejected.model_validate(frame)
        frame["error"] = safe_error("tool.invalid_request").model_dump()
        frame["request_id"] = None
        FileInspectionRejected.model_validate(frame)
        frame["error"]["message"] = "C:/secret contents"
        with self.assertRaises(ValidationError):
            FileInspectionRejected.model_validate(frame)
        for limit in (True, "1", 0, 51):
            with self.assertRaises(ValidationError):
                ToolSnapshotRequest.model_validate(dict(type="tool.snapshot.request", request_id=str(uuid.uuid4()), cursor=None, limit=limit))
        ToolSnapshotRejected.model_validate(dict(type="tool.snapshot.rejected", request_id=str(uuid.uuid4()),
            **ORIGIN, error=safe_error("tool.owner_unavailable").model_dump()))


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.ids = {k: str(uuid.uuid4()) for k in ("user", "org", "project", "chat", "catalog", "repo", "attachment")}
        d = self.ids
        self.identity = Mock()
        self.identity.validate_session.return_value = {"user_id": d["user"]}
        self.identity.get_user.return_value = {"id": d["user"], "status": "active", "email_normalized": "fixture@example.invalid"}
        self.identity.is_platform_operator_granted.return_value = True
        self.identity.get_organization_by_public_id.return_value = {"id": d["org"], "public_id": ORIGIN["organization_public_id"], "status": "active"}
        self.identity.get_membership.return_value = {"status": "active", "role": "owner"}
        self.identity.get_project_by_public_id.return_value = {"id": d["project"], "project_public_id": ORIGIN["project_public_id"], "status": "active"}
        self.identity.get_project_membership.return_value = {"status": "active", "role": "owner"}
        self.identity.get_chat_session_by_hash.return_value = {"id": d["chat"], "project_id": d["project"], "status": "active", "archived_at": None, "session_hash": ORIGIN["session_hash"]}
        self.catalog = Mock()
        self.catalog.bundle_catalog_for_chat_session.return_value = dict(organization_id=d["org"], project_id=d["project"],
            chat_session_id=d["chat"], project_session_id=d["catalog"], status="active", archived_at=None,
            session_hash=ORIGIN["session_hash"], chat_hash=ORIGIN["chat_hash"], items=[dict(chat_session_id=d["chat"],
            project_session_id=d["catalog"], chat_hash=ORIGIN["chat_hash"], is_main=True, is_open=True, status="active", archived_at=None)])
        self.runtime = Mock()
        self.runtime.get_by_public_id.return_value = dict(public_id=RUNTIME, actor_id=AGENT, status="online",
            organization_id=d["org"], project_id=d["project"], chat_session_id=d["chat"],
            project_session_id=d["catalog"], selected_chat_session_id=d["chat"],
            repository_id=d["repo"], repository_attachment_id=d["attachment"])
        self.definitions = Mock()
        self.definitions.get_by_public_id.return_value = dict(public_id=AGENT, organization_id=d["org"], project_id=d["project"], lifecycle_state="published")
        self.repository = Mock()
        self.repository.read_attachment_metadata.return_value = dict(organization_id=d["org"], project_id=d["project"], chat_session_id=d["chat"],
            repository_id=d["repo"], repository_attachment_id=d["attachment"], repository_public_id="repo-test", repository_attachment_public_id="attachment-test")
        self.policy = ControlledFilePolicy(frozenset({("repo-test", "attachment-test", "README.md", "a" * 64)}))
        self.context = InspectionContext(session_token="synthetic-session", client_host="127.0.0.1", origin=ORIGIN,
                                         runtime_session_id=RUNTIME, allowed_channels=frozenset({"general"}))
        self.transport = Mock(return_value=None)  # trusted existing Origin/session transport owner
        self.validator = FileAuthorityValidator(identity_store=self.identity, cfg={}, session_chat_store=self.catalog,
            runtime_store=self.runtime, definition_store=self.definitions, attachment_metadata=self.repository,
            transport_validator=self.transport, policy=self.policy)

    def test_exact_main_validation_and_separate_digest(self):
        req = FileInspectionRequest.model_validate(request_dict())
        out = self.validator.validate(req, self.context)
        self.assertEqual(out.issuer_user_id, self.ids["user"])
        self.assertEqual(out.runtime_session_id, RUNTIME)
        self.assertEqual(out.payload_sha256, self.validator.validate(req, self.context).payload_sha256)
        changed = req.model_dump()
        changed["request_id"] = str(uuid.uuid4())
        self.assertEqual(out.payload_sha256, self.validator.validate(FileInspectionRequest.model_validate(changed), self.context).payload_sha256)
        self.assertFalse(hasattr(out, "grant"))
        self.repository.resolve_repository_root.assert_not_called()

    def test_existing_non_generated_and_uuid_like_stable_agent_ids(self):
        for agent in ("named_existing_agent-01", str(uuid.uuid4())):
            self.definitions.get_by_public_id.return_value["public_id"] = agent
            self.runtime.get_by_public_id.return_value["actor_id"] = agent
            req = FileInspectionRequest.model_validate(request_dict() | {"recipient_agent_public_id": agent})
            self.assertEqual(self.validator.validate(req, self.context).request.recipient_agent_public_id, agent)

    def test_denials_do_not_resolve_root_or_read_or_accept_receipt(self):
        mutations = [lambda: setattr(self.identity.validate_session, "return_value", None),
                     lambda: setattr(self.identity.get_membership, "return_value", None),
                     lambda: self.catalog.bundle_catalog_for_chat_session.return_value["items"][0].update(is_main=False),
                     lambda: self.catalog.bundle_catalog_for_chat_session.return_value["items"][0].update(is_open=False),
                     lambda: self.runtime.get_by_public_id.return_value.update(actor_id="agent-" + "c"*20),
                     lambda: self.runtime.get_by_public_id.return_value.update(status="stopping"),
                     lambda: self.runtime.get_by_public_id.return_value.update(repository_attachment_id=str(uuid.uuid4())),
                     lambda: self.repository.read_attachment_metadata.return_value.update(project_id=str(uuid.uuid4()))]
        for mutate in mutations:
            self.setUp()
            mutate()
            with self.assertRaises(FileToolError):
                self.validator.validate(FileInspectionRequest.model_validate(request_dict()), self.context)
            self.repository.resolve_repository_root.assert_not_called()
            self.repository.read_file.assert_not_called()
        self.setUp()
        for host in ("192.0.2.1", "testclient"):
            with self.assertRaises(FileToolError):
                self.validator.validate(FileInspectionRequest.model_validate(request_dict()), replace(self.context, client_host=host))
        for path in (".pdo/README.md", ".git/config", "WORKER-ACCESS.md", "secrets/dev/pdo-supabase.yaml", "other.md", ".env"):
            req = request_dict()
            req["resource"]["path"] = path
            with self.assertRaises(FileToolError):
                self.validator.validate(FileInspectionRequest.model_validate(req), self.context)
        self.validator.policy = ControlledFilePolicy()
        with self.assertRaises(FileToolError):
            self.validator.validate(FileInspectionRequest.model_validate(request_dict()), self.context)

    def test_metadata_adapter_is_distinct_and_real_io_seams_remain_unused(self):
        # Even accepted validation is metadata only. A future ingress must supply
        # the separately reviewed adapter; the existing resolver cannot be passed
        # accidentally as a same-named mock and counted as zero filesystem work.
        with patch.object(Path, "resolve", side_effect=AssertionError("root resolution forbidden")) as root, \
             patch.object(Path, "stat", side_effect=AssertionError("stat forbidden")) as stat, \
             patch.object(Path, "open", side_effect=AssertionError("file open forbidden")) as file_open, \
             patch("builtins.open", side_effect=AssertionError("open forbidden")) as raw_open:
            request = FileInspectionRequest.model_validate(request_dict())
            self.validator.validate(request, self.context)
            self.repository.resolve_attached_repository.assert_not_called()
            self.repository.read_attachment_metadata.return_value["repository_attachment_public_id"] = "forged"
            with self.assertRaises(FileToolError):
                self.validator.validate(request, self.context)
            request = request.model_dump()
            request["resource"]["expected_revision"] = "b" * 64
            with self.assertRaisesRegex(FileToolError, "resource_stale"):
                self.validator.validate(FileInspectionRequest.model_validate(request), self.context)
            for spy in (root, stat, file_open, raw_open):
                spy.assert_not_called()
        class WrongResolver:
            def resolve_attached_repository(self, **kw):
                raise AssertionError("real resolving seam must never be called")
        self.validator.attachment_metadata = WrongResolver()
        with self.assertRaisesRegex(FileToolError, "owner_unavailable"):
            self.validator.validate(FileInspectionRequest.model_validate(request_dict()), self.context)

    def test_transport_and_store_exception_are_safe_and_default_deny(self):
        self.transport.return_value = True
        with self.assertRaisesRegex(FileToolError, "operator_required"):
            self.validator.validate(FileInspectionRequest.model_validate(request_dict()), self.context)
        self.transport.side_effect = RuntimeError("synthetic-secret C:/private/contents")
        try:
            self.validator.validate(FileInspectionRequest.model_validate(request_dict()), self.context)
            self.fail("must reject")
        except FileToolError as exc:
            self.assertEqual(str(exc), "tool.owner_unavailable")
        self.identity.validate_session.assert_not_called()


if __name__ == "__main__":
    unittest.main()
