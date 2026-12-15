from __future__ import annotations

import asyncio
import socket
import struct
import sys

import pytest
from uvicorn.importer import import_from_string


@pytest.mark.skipif(sys.platform != "win32", reason="Windows AcceptEx regression")
def test_windows_api_loop_survives_peer_reset_waiting_for_accept(monkeypatch):
    from app import cli

    async def exchange():
        loop = asyncio.get_running_loop()
        errors = []
        allocated = []
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        original_get_socket = loop._proactor._get_accept_socket

        def track_socket(family):
            conn = original_get_socket(family)
            allocated.append(conn)
            return conn

        monkeypatch.setattr(loop._proactor, "_get_accept_socket", track_socket)

        async def echo(reader, writer):
            try:
                if await reader.read(4):
                    writer.write(b"pong")
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        address = server.sockets[0].getsockname()
        first = None
        try:
            # Keep the loop on this thread until both connects complete. The
            # first fills pending AcceptEx; the reset waits in the listen queue.
            first = socket.create_connection(address, timeout=2)
            with socket.create_connection(address, timeout=2) as reset:
                reset.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0)
                )
            await asyncio.sleep(0.1)
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(*address), timeout=3
            )
            try:
                writer.write(b"ping")
                await writer.drain()
                assert await asyncio.wait_for(reader.readexactly(4), timeout=3) == b"pong"
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            if first is not None:
                first.close()
            server.close()
            await asyncio.wait_for(server.wait_closed(), timeout=3)
            await asyncio.sleep(0.05)
        assert errors == []
        assert len(allocated) >= 3
        assert all(conn.fileno() == -1 for conn in allocated)

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_supports_provider_subprocess_pipes():
    from app import cli

    async def exchange():
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(b"PDO subprocess ready"), timeout=5
            )
            assert process.returncode == 0
            assert stdout == b"PDO subprocess ready"
            assert stderr == b""
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())


def test_non_windows_api_keeps_uvicorn_auto_loop(monkeypatch):
    from app import cli

    monkeypatch.setattr(cli.sys, "platform", "linux")

    assert cli._uvicorn_loop_factory_path() == "auto"
