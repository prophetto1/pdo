"""Actual hub/adapter/transport tests with no external process or network."""
import asyncio
from contextlib import ExitStack
import copy
import json
import os
import threading
import unittest
from unittest.mock import Mock, patch

from app.runtime.agent_room_socket import AgentRoomSocketHub
from app.runtime.queue_delivery_recovery import QueueDeliveryRecovery
from app.wrappers import room_socket


RUNTIME = dict(public_id="runtime", actor_id="agent", organization_id="org", project_id="project",
    chat_session_id="main", repository_id="repo", repository_attachment_id="attachment",
    project_session_id="catalog", selected_chat_session_id="main", status="online")


class Queue:
    def __init__(self):
        self.rows = [dict(id="delivery", agent_name="agent", organization_id="org", chat_session_id="main",
                         status="pending", channel="general", payload={"text": "hello"})]
        self.read_entered = threading.Event()
        self.read_release = threading.Event()
        self.read_release.set()
    def pending_or_active(self, *args, **kwargs):
        return [copy.deepcopy(r) for r in self.rows if r["status"] in {"pending", "delivered"}]
    def pending_submissions(self, *args, **kwargs):
        return [copy.deepcopy(r) for r in self.rows if r["status"] == "pending"]
    def get_delivery_for_runtime(self, item_id, runtime, *, pending_only=False):
        self.read_entered.set()
        if not self.read_release.wait(2):
            raise AssertionError("test read barrier timed out")
        return next((copy.deepcopy(r) for r in self.rows if r["id"] == item_id and
                     r["status"] in ({"pending"} if pending_only else {"pending", "delivered"})), None)
    def mark_delivered_exact(self, item_id, **kwargs):
        for row in self.rows:
            if row["id"] == item_id and row["status"] == "pending":
                row["status"] = "delivered"


class Socket:
    def __init__(self): self.frames = []
    async def send_json(self, frame): self.frames.append(frame)


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for target in ("subprocess.Popen", "subprocess.run", "socket.create_connection"):
            self.stack.enter_context(patch(target, side_effect=AssertionError("forbidden external I/O")))
        self.queue, self.socket = Queue(), Socket()
        self.runtime = copy.deepcopy(RUNTIME)
        self.runtimes = Mock(get_by_public_id=lambda _id: copy.deepcopy(self.runtime))
        self.hub = AgentRoomSocketHub(queue_store=self.queue, runtime_store=self.runtimes, registry=Mock())
        self.hub._connections["runtime"] = (self.socket, copy.deepcopy(self.runtime))
        self.hub._advance_generation("runtime")

    async def test_pending_pump_reuses_existing_delivery_and_legacy_dispatch(self):
        handle = (await self.hub.owned_runtime_handles())[0]
        await self.hub.drain_pending(handle)
        self.assertEqual(self.socket.frames[0]["delivery_id"], "delivery")
        self.assertEqual(len(self.queue.rows), 1)
        self.queue.rows[0]["status"] = "pending"
        self.assertTrue(await self.hub.dispatch(self.queue.rows[0]))

    async def test_ack_cannot_be_resent_by_a_queued_continuation(self):
        self.queue.rows[0]["status"] = "acked"
        self.assertFalse(await self.hub.dispatch(self.queue.rows[0]))
        self.assertEqual(self.socket.frames, [])

    async def test_replaced_connection_invalidates_old_drain_awaiting_io(self):
        self.queue.read_release.clear()
        handle = (await self.hub.owned_runtime_handles())[0]
        task = asyncio.create_task(self.hub.dispatch_existing_delivery(handle, self.queue.rows[0]))
        self.assertTrue(await asyncio.to_thread(self.queue.read_entered.wait, 1))
        replacement = Socket()
        async with self.hub._lock:
            self.hub._connections["runtime"] = (replacement, copy.deepcopy(self.runtime))
            self.hub._advance_generation("runtime")
        self.queue.read_release.set()
        self.assertFalse(await task)
        self.assertEqual(self.socket.frames, [])
        self.assertEqual(replacement.frames, [])

    async def test_replaced_provider_drain_awaiting_io_cannot_continue(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls, replacement_calls = [], []
        async def old_delivery(row):
            calls.append(row["id"])
            entered.set()
            await release.wait()
            return True
        async def new_delivery(row):
            replacement_calls.append(row["id"])
            return True
        self.queue.rows.append(dict(self.queue.rows[0], id="later"))
        self.hub._connections.clear()
        self.hub._server_runtimes["runtime"] = (copy.deepcopy(self.runtime), Mock(handle_delivery=old_delivery))
        handle = (await self.hub.owned_runtime_handles())[0]
        task = asyncio.create_task(self.hub.drain_pending(handle))
        await entered.wait()
        async with self.hub._lock:
            self.hub._server_runtimes["runtime"] = (copy.deepcopy(self.runtime), Mock(handle_delivery=new_delivery))
            self.hub._advance_generation("runtime")
        release.set()
        await task
        self.assertEqual(calls, ["delivery"])
        self.assertEqual(replacement_calls, [])
        self.assertEqual(self.queue.rows[1]["status"], "pending")

    async def test_stop_during_queue_io_denies_new_external_dispatch(self):
        self.queue.read_release.clear()
        task = asyncio.create_task(self.hub.dispatch(self.queue.rows[0]))
        self.assertTrue(await asyncio.to_thread(self.queue.read_entered.wait, 1))
        self.runtime["status"] = "stopping"
        self.queue.read_release.set()
        self.assertFalse(await task)
        self.assertEqual(self.socket.frames, [])

    async def test_stopping_runtime_denies_new_dispatch(self):
        self.runtime["status"] = "stopping"
        self.assertFalse(await self.hub.dispatch(self.queue.rows[0]))
        self.assertEqual(self.socket.frames, [])

    async def test_provider_inflight_is_not_rescheduled(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def deliver(row):
            calls.append(row["id"])
            entered.set()
            await release.wait()
            self.queue.rows[0]["status"] = "acked"
            return True
        self.hub._connections.clear()
        self.hub._server_runtimes["runtime"] = (copy.deepcopy(self.runtime), Mock(handle_delivery=deliver))
        recovery = QueueDeliveryRecovery(self.hub)
        await recovery.cycle()
        await entered.wait()
        await recovery.cycle()
        await recovery.cycle()
        self.assertEqual(calls, ["delivery"])
        release.set()
        await asyncio.gather(*recovery._drains.values())
        await recovery.stop()
        self.assertEqual(self.queue.rows[0]["status"], "acked")

    async def test_disposed_timer_and_late_drain_start_no_continuation(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def deliver(row):
            calls.append(row["id"])
            entered.set()
            await release.wait()
            return True
        self.queue.rows.append(dict(self.queue.rows[0], id="later"))
        self.hub._connections.clear()
        self.hub._server_runtimes["runtime"] = (copy.deepcopy(self.runtime), Mock(handle_delivery=deliver))
        handle = (await self.hub.owned_runtime_handles())[0]
        task = asyncio.create_task(self.hub.drain_pending(handle))
        await entered.wait()
        await self.hub.dispose_recovery()
        release.set()
        await task
        await self.hub.drain_pending(handle)
        self.assertEqual(calls, ["delivery"])

    async def test_owned_drain_timeout_reports_without_terminal_claim(self):
        release, entered = asyncio.Event(), asyncio.Event()
        async def stubborn(_handle):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        hub = Mock(owned_runtime_handles=Mock(), dispose_recovery=Mock())
        async def handles(): return [("runtime",)]
        async def dispose(): return None
        hub.owned_runtime_handles = handles
        hub.dispose_recovery = dispose
        hub.drain_pending = stubborn
        recovery = QueueDeliveryRecovery(hub, shutdown_timeout=0.01)
        await recovery.cycle()
        await entered.wait()
        with self.assertLogs("app.runtime.queue_delivery_recovery", level="WARNING") as captured:
            await recovery.stop()
        self.assertEqual(recovery.shutdown_unsettled, 1)
        self.assertIn("ordinary_recovery_shutdown_timeout", captured.output[0])
        await recovery.cycle()
        self.assertEqual(len(recovery._drains), 1)
        release.set()
        await asyncio.gather(*recovery._unsettled)


class EndTransport(BaseException):
    pass


class TransportTests(unittest.TestCase):
    def run_frames(self, ids):
        output, calls = [], []
        iterator = iter(ids)
        class Wire:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def recv(self, **kwargs):
                try:
                    identity = next(iterator)
                except StopIteration:
                    raise EndTransport()
                return json.dumps({"type": "room.message", "delivery_id": identity,
                                   "message": {"text": "text", "queue_id": "forged"}})
            def send(self, raw): output.append(json.loads(raw))
        with patch.dict(os.environ, {"PDO_RUNTIME_SESSION_ID": "synthetic", "PDO_RUNTIME_CONNECTION_TOKEN": "synthetic"}), \
             patch.object(room_socket, "connect", return_value=Wire()):
            with self.assertRaises(EndTransport):
                room_socket.run_agent_room_socket(8840, lambda message: calls.append(message["queue_id"]))
        return calls, output

    def test_completed_wrapper_delivery_is_acked_without_second_callback(self):
        calls, frames = self.run_frames(["one", "one"])
        self.assertEqual(calls, ["one"])
        self.assertEqual([f["delivery_id"] for f in frames], ["one", "one"])

    def test_completed_cache_survives_ack_failure_and_socket_reconnect(self):
        attempts, calls, acknowledgements = [], [], []
        class Wire:
            def __init__(self, first): self.first, self.sent = first, False
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def recv(self, **kwargs):
                if self.sent:
                    raise EndTransport()
                self.sent = True
                return json.dumps({"type": "room.message", "delivery_id": "same",
                                   "message": {"text": "hello"}})
            def send(self, raw):
                frame = json.loads(raw)
                if frame["type"] == "room.ack":
                    if self.first:
                        raise RuntimeError("synthetic lost ACK")
                    acknowledgements.append(frame["delivery_id"])
        def connect(*args, **kwargs):
            attempts.append(1)
            return Wire(len(attempts) == 1)
        with patch.dict(os.environ, {"PDO_RUNTIME_SESSION_ID": "synthetic", "PDO_RUNTIME_CONNECTION_TOKEN": "synthetic"}), \
             patch.object(room_socket, "connect", side_effect=connect), patch.object(room_socket.time, "sleep"):
            with self.assertRaises(EndTransport):
                room_socket.run_agent_room_socket(8840, lambda message: calls.append(message["queue_id"]))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(calls, ["same"])
        self.assertEqual(acknowledgements, ["same"])

    def test_transport_cache_is_bounded_and_envelope_id_wins(self):
        ids = [str(i) for i in range(2049)]
        calls, _ = self.run_frames(ids + ["0", "2048"])
        self.assertEqual(len(calls), 2050)
        self.assertNotIn("forged", calls)


if __name__ == "__main__":
    unittest.main()
