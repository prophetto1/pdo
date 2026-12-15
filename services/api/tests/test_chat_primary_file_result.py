"""Isolated installed MCP transport and real temporary workspace reader checks."""
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import Mock, patch

from app.mcp import bridge
from app.schemas.tool_results import FileInspectionRequest, FileToolIssuance, ToolOrigin
from app.scoped_file_tool import ReadTicket, ScopedFileToolService
from app.tool_read_authorization import FileToolError, ToolViewer
from tests.test_chat_primary_file_authorization import ORIGIN, request_dict


class ToolResultTests(unittest.TestCase):
    def test_transport_rejects_unknown_fields_before_dispatch(self):
        from mcp.server.fastmcp.exceptions import ToolError
        args = {"delivery_id":str(uuid.uuid4()),"tool_call_id":str(uuid.uuid4()),"path":"README.md"}
        with patch.object(bridge, "_authenticated_instance", side_effect=AssertionError("not reached")) as resolver:
            with self.assertRaises(ToolError):
                asyncio.run(bridge.mcp_http.call_tool("workspace_read_file", args))
            self.assertFalse(resolver.called)

    def test_registered_service_requires_authenticated_instance_and_only_two_ids(self):
        args = {"delivery_id":str(uuid.uuid4()),"tool_call_id":str(uuid.uuid4())}
        service = Mock(ready=True)
        bridge.install_file_tool(service)
        self.addCleanup(bridge.install_file_tool, None)
        self.assertIn("workspace_read_file", {item["name"] for item in bridge.tool_manifest()})
        with patch.object(bridge, "_authenticated_instance", return_value=None):
            empty = json.loads(asyncio.run(bridge.workspace_read_file(**args, ctx=None)))
        self.assertEqual(empty["error"]["code"],"tool.actor_unavailable")
        service.read.assert_not_called()
        with patch.object(bridge, "_authenticated_instance", return_value={"runtime_session_id":"synthetic"}) as actual:
            service.read.return_value = {"event":{"status":"completed"}}
            real = json.loads(asyncio.run(bridge.workspace_read_file(**args, ctx=None)))
        self.assertEqual(real, service.read.return_value)
        self.assertEqual(service.read.call_args.args[:2], (args,actual.return_value))
        self.assertTrue(callable(service.read.call_args.args[2]))
        bridge.install_file_tool(None)
        self.assertNotIn("workspace_read_file", {item["name"] for item in bridge.tool_manifest()})

    def test_real_temporary_reader_only_after_start_and_no_content_if_finish_loses(self):
        with TemporaryDirectory(prefix="pdo-contract-read-") as name:
            root = Path(name)
            data = b"PDO synthetic workspace test\n"
            (root / "README.md").write_bytes(data)
            req = request_dict()
            req["resource"]["expected_revision"] = hashlib.sha256(data).hexdigest()
            request = FileInspectionRequest.model_validate(req)
            origin = ToolOrigin(**ORIGIN)
            ids = [uuid.uuid4() for _ in range(7)]
            viewer = ToolViewer(*ids[:4],origin)
            issuance = FileToolIssuance(tool_call_id=str(ids[4]), project_id=str(viewer.project_id),
                                        project_session_id=str(uuid.uuid4()), origin=origin, request=request,
                                        repository_id=str(ids[5]),repository_attachment_id=str(ids[6]))
            context = dict(organization_id=str(viewer.organization_id),project_id=str(viewer.project_id),
                           chat_session_id=str(viewer.chat_session_id), repository_public_id=request.resource.repository_public_id,
                           repository_attachment_public_id=request.resource.repository_attachment_public_id,
                           repository_id=issuance.repository_id, repository_attachment_id=issuance.repository_attachment_id,
                           project_repository_binding_id=str(uuid.uuid4()), repository_root=name)
            calls = []
            def resolve(**scope):
                calls.append("resolve")
                self.assertEqual(scope, {k:context[k] for k in ("organization_id","project_id","chat_session_id")})
                return context
            service = object.__new__(ScopedFileToolService)
            service._require_ready = Mock()
            service.repository = SimpleNamespace(resolve_attached_repository=resolve)
            ticket = ReadTicket(str(uuid.uuid4()), issuance.tool_call_id, str(uuid.uuid4()), str(uuid.uuid4()), 2, 100)
            def transition(delivery,action,**kw):
                calls.append(action)
                if action == "start":
                    return SimpleNamespace(), ticket, issuance, viewer
                self.assertEqual(kw["resource"].revision,request.resource.expected_revision)
                raise FileToolError("tool.commit_unknown")
            service._step = transition
            with self.assertRaisesRegex(FileToolError,"tool.commit_unknown"):
                service._start_and_read(ticket,{})
            self.assertEqual(calls,["start","resolve","complete"])
            calls.clear()
            service._step = Mock(side_effect=FileToolError("tool.authorization_revoked"))
            with self.assertRaises(FileToolError):
                service._start_and_read(ticket,{})
            self.assertFalse(calls)
