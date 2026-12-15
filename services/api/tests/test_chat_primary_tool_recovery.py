"""Current origin, strict durable event history and real room branch tests."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from app.runtime.tool_deadlines import ToolState
from app.schemas.tool_results import FileInspectionRequest, FileToolEnvelope, ToolOrigin, event_uuid
from app.scoped_file_tool import _page_token, _parse_page_token
from app.tool_read_authorization import FileToolError
from tests.test_chat_primary_file_authorization import ORIGIN, event_dict, request_dict


def queued_envelope():
    now = 1700000000.0
    request = FileInspectionRequest.model_validate(request_dict())
    event = event_dict()
    call = event["tool_call_id"]
    event.update(sequence=1, status="queued", resource=None, occurred_at=datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00","Z"),
                 inspection_request_id=request.request_id, event_id=event_uuid(event["delivery_id"], call, 1))
    return {"schema":"pdo.file-tool-state.v1","issuance":{"tool_call_id":call,"project_id":str(uuid.uuid4()),
            "project_session_id":str(uuid.uuid4()),"origin":ORIGIN,"request":request.model_dump(),"repository_id":str(uuid.uuid4()),
            "repository_attachment_id":str(uuid.uuid4())},"state":asdict(ToolState.accepted(now)), "events":[{"event":event,
            "projection":{"status":"suppressed","reason":"nonterminal","message_db_id":None,"message_uid":None,"message_sequence":None}}]}


class FileToolRecoveryTests(unittest.TestCase):
    def test_strict_stored_provenance_and_timestamp(self):
        valid = queued_envelope()
        self.assertEqual(FileToolEnvelope.model_validate(valid).events[0].event.sequence,1)
        for key, value in (("event_id",str(uuid.uuid4())),("inspection_request_id",str(uuid.uuid4())),("sequence",2),
                          ("occurred_at","2000-01-01T00:00:00Z")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                edited = deepcopy(valid)
                edited["events"][0]["event"][key] = value
                FileToolEnvelope.model_validate(edited)

    def test_keyset_cursor_binds_all_four_origin_fields(self):
        origin = ToolOrigin(**ORIGIN)
        upper, after = [24.0,str(uuid.uuid4())], [12.0,str(uuid.uuid4())]
        token = _page_token(origin, upper, after)
        self.assertEqual(_parse_page_token(token,origin),((24.0,uuid.UUID(upper[1])),(12.0,uuid.UUID(after[1]))))
        for key in ORIGIN:
            other = ToolOrigin(**(ORIGIN|{key:"other"}))
            with self.assertRaises(FileToolError):
                _parse_page_token(token,other)


class FileToolWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_viewer_does_not_delay_another_viewer_or_runtime(self):
        import asyncio
        from app import main
        from app.schemas.tool_results import FileToolEnvelope
        event=FileToolEnvelope.model_validate(queued_envelope()).events[0].event
        slow,fast=Mock(),Mock()
        arrived=asyncio.Event()
        sent=asyncio.Event()
        async def stall(_):
            await asyncio.Future()
        slow.send_text=stall
        async def receive(_):
            arrived.set()
        fast.send_text=receive
        hub=SimpleNamespace(owned_runtime_handles=AsyncMock(return_value=[(event.runtime_session_id,)]))
        async def send(*args,**kwargs):
            sent.set()
        hub.dispatch_existing_delivery=send
        scope=SimpleNamespace(**ORIGIN)
        service=SimpleNamespace(authorized_publication=lambda *_:{"type":"tool.event","data":event.model_dump()})
        with patch.object(main.app.state,"file_tool_service",service,create=True),patch.object(main.app.state,"agent_room_hub",hub,create=True), \
             patch.dict(main._file_tool_viewers,{slow:(scope,"slow"),fast:(scope,"fast")},clear=True), \
             patch.object(main,"_file_viewer",return_value=Mock()),patch.object(main,"BROADCAST_SEND_TIMEOUT_SECONDS",0.2):
            task=asyncio.create_task(main._publish_file_tool(event,None,True))
            await asyncio.wait_for(asyncio.gather(arrived.wait(),sent.wait()),0.15)
            self.assertFalse(task.done())
            await asyncio.wait_for(task,1)

    async def test_actual_hub_projection_and_governed_wrapper_validation(self):
        import json
        import os
        from contextlib import contextmanager
        from app.runtime.agent_room_socket import AgentRoomSocketHub
        from app.wrappers import room_socket
        from app.schemas.tool_results import ResultIdentity,RuntimeToolRequest
        from unittest.mock import MagicMock
        env=FileToolEnvelope.model_validate(queued_envelope())
        event=env.events[0].event
        row=RuntimeToolRequest(schema_version=1,tool_name="workspace_read_file",inspection_request_id=event.inspection_request_id,
            resource=env.issuance.request.resource, **{k:getattr(event,k) for k in ResultIdentity.model_fields})
        hub=object.__new__(AgentRoomSocketHub)
        hub.file_tool=Mock()
        outbound=SimpleNamespace(send_json=AsyncMock())
        await hub._send_delivery(outbound,{"public_id":event.runtime_session_id,"actor_id":event.agent_public_id},
              {"id":event.delivery_id,"channel":"general","payload":{"sender":"user","text":"Inspect selected file"},
               "file_tool_request":row.model_dump()})
        wire=outbound.send_json.await_args.args[0]
        bad=deepcopy(wire)
        bad["agent_id"]="other-actor"
        ordinary=deepcopy(wire)
        ordinary.pop("tool_request")
        ordinary["event_id"]=ordinary["delivery_id"]=str(uuid.uuid4())
        ordinary["message"]["_validated_file_tool"]=["untrusted","marker"]
        ready={"protocol":room_socket.PROTOCOL_VERSION,"type":"runtime.ready","agent_id":event.agent_public_id,
               "runtime_session_id":event.runtime_session_id}
        socket=MagicMock()
        socket.recv.side_effect=[json.dumps(item) for item in (ready,bad,ordinary,wire,wire)]+[KeyboardInterrupt()]
        @contextmanager
        def connect(*args,**kwargs):
            yield socket
        delivered=[]
        with patch.dict(os.environ,{"PDO_ACTOR_ID":event.agent_public_id,"PDO_RUNTIME_SESSION_ID":event.runtime_session_id,
                        "PDO_RUNTIME_CONNECTION_TOKEN":"fixture-socket","PDO_SERVER_URL":"http://127.0.0.1:9010"}), \
             patch.object(room_socket,"connect",connect), self.assertRaises(KeyboardInterrupt):
            room_socket.run_agent_room_socket(9010,delivered.append)
        self.assertEqual(len(delivered),2)
        self.assertNotIn("_validated_file_tool",delivered[0])
        self.assertEqual(delivered[1]["_validated_file_tool"],(event.delivery_id,event.tool_call_id))
        self.assertNotIn("pdo_file_tool_v1",json.dumps(wire))

    async def test_disabled_unknown_and_invalid_have_separate_frames(self):
        from app import main
        from app.schemas.tool_results import FileInspectionUnknown, FileInspectionRejected
        scope = SimpleNamespace(**ORIGIN)
        websocket = SimpleNamespace(send_json=AsyncMock())
        request = request_dict()
        with patch.object(main, "_file_viewer", return_value=Mock()), patch.object(main.app.state,"file_tool_service",None,create=True):
            await main._handle_file_tool_frame(websocket,request,scope,"synthetic")
        denied = FileInspectionRejected.model_validate(websocket.send_json.await_args.args[0])
        self.assertEqual(denied.error.code, "tool.disabled")
        with patch.object(main,"_file_viewer", return_value=Mock()), patch.object(main.app.state,"file_tool_service",Mock(
                issue=Mock(side_effect=FileToolError("tool.commit_unknown"))),create=True):
            await main._handle_file_tool_frame(websocket,request,scope,"synthetic")
        unknown = FileInspectionUnknown.model_validate(websocket.send_json.await_args.args[0])
        self.assertEqual(unknown.request_id,request["request_id"])
        await main._handle_file_tool_frame(websocket,{**request,"request_id":4},scope,"synthetic")
        failure = FileInspectionRejected.model_validate(websocket.send_json.await_args.args[0])
        self.assertIsNone(failure.request_id)
        self.assertEqual(failure.error.code,"tool.invalid_request")
