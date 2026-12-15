from __future__ import annotations

import asyncio
import logging
import socket
import struct
import sys
import threading
import time
import weakref

import pytest
from uvicorn.importer import import_from_string


async def _reply_pong(reader, writer):
    try:
        if await reader.read(64):
            writer.write(b"pong")
            await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


def _track_accept_sockets(loop, monkeypatch):
    allocated = []
    original_get_socket = loop._proactor._get_accept_socket

    def track_socket(family):
        conn = original_get_socket(family)
        allocated.append(conn)
        return conn

    monkeypatch.setattr(loop._proactor, "_get_accept_socket", track_socket)
    return allocated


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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_selects_repaired_proactor():
    from app import cli

    assert cli._windows_proactor_compatibility_problem() is None
    loop = cli.windows_proactor_event_loop_factory()
    try:
        assert type(loop) is asyncio.ProactorEventLoop
        assert type(loop._proactor) is cli._ListenerSafeIocpProactor
        assert isinstance(loop._proactor._stopped_serving, weakref.WeakSet)
        assert loop._proactor.accept.__func__ is cli._ListenerSafeIocpProactor.accept
    finally:
        loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_factory_falls_back_for_incompatible_hooks(
    monkeypatch, caplog
):
    from app import cli

    class BrokenIocpProactor:
        pass

    monkeypatch.setattr(cli, "_IocpProactorBase", BrokenIocpProactor)
    with caplog.at_level(logging.WARNING, logger="app.cli"):
        loop = cli.windows_proactor_event_loop_factory()
    try:
        assert type(loop) is asyncio.ProactorEventLoop
        assert type(loop._proactor) is not cli._ListenerSafeIocpProactor
        messages = [record.getMessage() for record in caplog.records]
        assert any(
            "compatibility fallback" in message
            and "IocpProactor" in message
            and sys.version.split()[0] in message
            for message in messages
        )
    finally:
        loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_factory_falls_back_when_instance_state_missing(
    monkeypatch, caplog
):
    from app import cli

    original = cli._ListenerSafeIocpProactor
    assert original is not None

    class MissingStateProactor(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._stopped_serving = None

    monkeypatch.setattr(cli, "_ListenerSafeIocpProactor", MissingStateProactor)
    with caplog.at_level(logging.WARNING, logger="app.cli"):
        loop = cli.windows_proactor_event_loop_factory()
    try:
        assert type(loop._proactor) is not MissingStateProactor
        assert type(loop._proactor).__name__ == "IocpProactor"
        assert any(
            "_stopped_serving" in record.getMessage()
            for record in caplog.records
        )
    finally:
        loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_listener_problem_reports_missing_private_import(monkeypatch):
    from app import cli

    monkeypatch.setattr(cli, "_overlapped", None)
    problem = cli._windows_proactor_compatibility_problem()
    assert problem is not None
    assert "_overlapped" in problem or "unavailable" in problem


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_handles_ordinary_traffic(monkeypatch):
    from app import cli

    async def exchange():
        loop = asyncio.get_running_loop()
        errors = []
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        allocated = _track_accept_sockets(loop, monkeypatch)
        server = await asyncio.start_server(_reply_pong, "127.0.0.1", 0)
        address = server.sockets[0].getsockname()
        listener = server.sockets[0]
        try:
            async def roundtrip(payload):
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(*address), timeout=3
                )
                try:
                    writer.write(payload)
                    await writer.drain()
                    return await asyncio.wait_for(
                        reader.readexactly(4), timeout=3
                    )
                finally:
                    writer.close()
                    await writer.wait_closed()

            for index in range(4):
                assert await roundtrip(f"seq-{index}".encode()) == b"pong"
            payloads = [f"concurrent-{index}".encode() for index in range(3)]
            assert await asyncio.gather(*(roundtrip(p) for p in payloads)) == [
                b"pong"
            ] * 3
            assert listener.fileno() != -1
        finally:
            server.close()
            await asyncio.wait_for(server.wait_closed(), timeout=3)
            await asyncio.sleep(0.05)
        assert listener.fileno() == -1
        assert errors == []
        assert allocated and all(conn.fileno() == -1 for conn in allocated)

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_clean_idempotent_listener_shutdown(monkeypatch):
    from app import cli

    async def exchange():
        loop = asyncio.get_running_loop()
        errors = []
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        allocated = _track_accept_sockets(loop, monkeypatch)
        server = await asyncio.start_server(_reply_pong, "127.0.0.1", 0)
        address = server.sockets[0].getsockname()
        listener = server.sockets[0]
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
        server.close()
        await asyncio.wait_for(server.wait_closed(), timeout=3)
        assert listener.fileno() == -1
        server.close()
        await asyncio.wait_for(server.wait_closed(), timeout=3)
        await asyncio.sleep(0.05)
        assert errors == []
        assert allocated and all(conn.fileno() == -1 for conn in allocated)

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_recovers_reset_and_supports_provider_pipe(monkeypatch):
    from app import cli

    async def exchange():
        loop = asyncio.get_running_loop()
        errors = []
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        allocated = _track_accept_sockets(loop, monkeypatch)
        server = await asyncio.start_server(_reply_pong, "127.0.0.1", 0)
        address = server.sockets[0].getsockname()
        listener = server.sockets[0]
        first = None
        try:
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
                assert (
                    await asyncio.wait_for(reader.readexactly(4), timeout=3)
                    == b"pong"
                )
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
        assert listener.fileno() == -1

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
                process.communicate(b"PDO provider pipe"), timeout=5
            )
            assert process.returncode == 0
            assert stdout == b"PDO provider pipe"
            assert stderr == b""
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        await asyncio.sleep(0.05)
        assert errors == []
        assert allocated and all(conn.fileno() == -1 for conn in allocated)

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_cancelled_accept_closes_attempt_socket(monkeypatch):
    from app import cli

    async def exchange():
        loop = asyncio.get_running_loop()
        errors = []
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        allocated = _track_accept_sockets(loop, monkeypatch)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        try:
            future = loop._proactor.accept(listener)
            await asyncio.sleep(0.05)
            assert len(allocated) == 1
            future.cancel()
            await asyncio.sleep(0.05)
            assert future.cancelled()
            assert len(allocated) == 1
            assert allocated[0].fileno() == -1
        finally:
            listener.close()
        await asyncio.sleep(0.05)
        assert errors == []

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_repaired_loop_uvicorn_prebound_listener_lifecycle(monkeypatch):
    import uvicorn
    from app import cli

    allocated = []
    original_get_socket = cli._ListenerSafeIocpProactor._get_accept_socket

    def track_socket(self, family):
        conn = original_get_socket(self, family)
        allocated.append(conn)
        return conn

    monkeypatch.setattr(
        cli._ListenerSafeIocpProactor, "_get_accept_socket", track_socket
    )

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                else:
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "http":
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/plain")],
                }
            )
            await send({"type": "http.response.body", "body": b"ok"})

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    address = listener.getsockname()
    first = socket.create_connection(address, timeout=2)
    with socket.create_connection(address, timeout=2) as reset:
        reset.setsockopt(
            socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0)
        )
    config = uvicorn.Config(
        app,
        host=address[0],
        port=address[1],
        log_level="error",
        access_log=False,
        loop=cli._uvicorn_loop_factory_path(),
        lifespan="on",
        timeout_graceful_shutdown=2,
    )
    server = uvicorn.Server(config)
    server_errors = []

    def run_server():
        try:
            server.run(sockets=[listener])
        except BaseException as exc:  # pragma: no cover
            server_errors.append(exc)

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            if not thread.is_alive():
                break
            time.sleep(0.02)
        assert server.started, f"uvicorn did not start: {server_errors!r}"
        time.sleep(0.2)
        server_listener = server.servers[0].sockets[0]
        assert server_listener.fileno() != -1
        assert server.servers[0].is_serving()
        with socket.create_connection(address, timeout=2) as after:
            after.sendall(
                b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
            )
            response = after.recv(200)
        assert response.startswith(b"HTTP/1.1 200")
    finally:
        try:
            first.close()
        except OSError:
            pass
        server.should_exit = True
        thread.join(timeout=5)
        try:
            listener.close()
        except OSError:
            pass
    assert not thread.is_alive()
    assert server_errors == []
    assert allocated and all(conn.fileno() == -1 for conn in allocated)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API event loop")
def test_windows_api_loop_fatal_listener_exits_without_retry_spin(monkeypatch):
    from app import cli

    async def exchange():
        loop = asyncio.get_running_loop()
        errors = []
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        allocated = []
        original_get_socket = loop._proactor._get_accept_socket

        def closed_socket(family):
            conn = original_get_socket(family)
            allocated.append(conn)
            conn.close()
            return conn

        monkeypatch.setattr(loop._proactor, "_get_accept_socket", closed_socket)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        try:
            future = loop._proactor.accept(listener)
            with pytest.raises(OSError):
                await asyncio.wait_for(future, timeout=2)
            await asyncio.sleep(0.05)
            assert len(allocated) == 1
            assert allocated[0].fileno() == -1
        finally:
            listener.close()
        assert errors == []

    factory = import_from_string(cli._uvicorn_loop_factory_path())
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(exchange())
