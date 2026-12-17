"""Entry point - starts PDO API/WebSocket plus MCP servers."""

import argparse
import asyncio
import inspect
import logging
import os
import socket
import struct
import sys
import threading
import time
import weakref
from pathlib import Path

# Ensure the service directory is on the import path.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

logger = logging.getLogger(__name__)

_ListenerSafeIocpProactor = None
_windows_events = None
_IocpProactorBase = None
_overlapped = None
_WINDOWS_LISTENER_IMPORT_PROBLEM = "Windows Proactor listener repair is unavailable"

_WINDOWS_PROACTOR_REQUIRED_METHODS = {
    "accept": ("self", "listener"),
    "set_loop": ("self", "loop"),
    "_register": ("self", "ov", "obj", "callback"),
    "_register_with_iocp": ("self", "obj"),
    "_get_accept_socket": ("self", "family"),
    "_stop_serving": ("self", "obj"),
}
_WINDOWS_START_SERVING_PARAMETERS = (
    "self",
    "protocol_factory",
    "sock",
    "sslcontext",
    "server",
    "backlog",
    "ssl_handshake_timeout",
    "ssl_shutdown_timeout",
)


if sys.platform == "win32":
    try:
        from asyncio import windows_events as _windows_events  # type: ignore[attr-defined]
        _IocpProactorBase = getattr(_windows_events, "IocpProactor", None)
        _overlapped = getattr(_windows_events, "_overlapped", None)
    except Exception as exc:  # pragma: no cover - exercised only on broken runtimes
        _windows_events = None
        _IocpProactorBase = None
        _overlapped = None
        _WINDOWS_LISTENER_IMPORT_PROBLEM = (
            f"optional private asyncio.windows_events import failed: {exc}"
        )
    else:
        if _IocpProactorBase is None:
            _WINDOWS_LISTENER_IMPORT_PROBLEM = (
                "asyncio.windows_events.IocpProactor is unavailable"
            )
        elif _overlapped is None:
            _WINDOWS_LISTENER_IMPORT_PROBLEM = (
                "asyncio.windows_events._overlapped is unavailable"
            )

    if _IocpProactorBase is not None and _overlapped is not None:
        try:
            class _ListenerSafeIocpProactor(_IocpProactorBase):
                """Keep the listener alive across recoverable AcceptEx peer resets.

                Only ``accept`` is overridden; every other operation, transport,
                shutdown, and subprocess-pipe path stays on the installed
                Proactor implementation.
                """

                def accept(self, listener):
                    self._register_with_iocp(listener)
                    loop = self._loop
                    if loop is None:
                        raise RuntimeError("listener proactor has no event loop")
                    outer = loop.create_future()
                    state = {"inner": None, "conn": None}

                    def close_conn(conn):
                        if conn is not None and conn.fileno() != -1:
                            conn.close()

                    def is_stopped():
                        stopped = getattr(self, "_stopped_serving", None)
                        if stopped is None:
                            return True
                        try:
                            return listener in stopped
                        except TypeError:
                            return True

                    def recoverable(exc):
                        if not isinstance(exc, OSError):
                            return False
                        code = getattr(exc, "winerror", None)
                        if code is None:
                            code = getattr(exc, "errno", None)
                        if code not in (64, 10053, 10054, 1236):
                            return False
                        if listener.fileno() == -1:
                            return False
                        if loop.is_closed() or outer.done():
                            return False
                        if self._loop is None or self._loop.is_closed():
                            return False
                        return not is_stopped()

                    def on_inner_done(inner):
                        state["inner"] = None
                        conn = state.get("conn")
                        state["conn"] = None
                        if inner.cancelled():
                            close_conn(conn)
                            if not outer.done():
                                outer.cancel()
                            return
                        exc = inner.exception()
                        if exc is None:
                            try:
                                result = inner.result()
                            except Exception as result_exc:  # pragma: no cover
                                close_conn(conn)
                                if not outer.done():
                                    outer.set_exception(result_exc)
                                return
                            result_conn = (
                                result[0]
                                if isinstance(result, tuple) and result
                                else conn
                            )
                            if outer.done() or outer.cancelled():
                                close_conn(result_conn)
                                return
                            outer.set_result(result)
                            return
                        close_conn(conn)
                        if not outer.done() and recoverable(exc):
                            arm()
                            return
                        if not outer.done():
                            outer.set_exception(exc)

                    def on_outer_done(fut):
                        if not fut.cancelled():
                            return
                        inner = state.get("inner")
                        state["inner"] = None
                        if inner is not None and not inner.done():
                            inner.cancel()
                        conn = state.get("conn")
                        state["conn"] = None
                        close_conn(conn)

                    def arm():
                        if outer.done() or outer.cancelled():
                            return
                        if (
                            loop.is_closed()
                            or self._loop is None
                            or listener.fileno() == -1
                            or is_stopped()
                        ):
                            if not outer.done():
                                outer.set_exception(OSError("listener is closed or stopped"))
                            return
                        windows_events = _windows_events
                        overlapped = _overlapped
                        conn = None
                        try:
                            if windows_events is None or overlapped is None:
                                raise RuntimeError("Windows Proactor hooks are unavailable")
                            conn = self._get_accept_socket(listener.family)
                            state["conn"] = conn
                            ov = overlapped.Overlapped(windows_events.NULL)
                            ov.AcceptEx(listener.fileno(), conn.fileno())

                            def finish_accept(trans, key, ov):
                                ov.getresult()
                                buf = struct.pack("@P", listener.fileno())
                                conn.setsockopt(
                                    socket.SOL_SOCKET,
                                    overlapped.SO_UPDATE_ACCEPT_CONTEXT,
                                    buf,
                                )
                                conn.settimeout(listener.gettimeout())
                                return conn, conn.getpeername()

                            inner = self._register(ov, listener, finish_accept)
                            state["inner"] = inner
                            inner.add_done_callback(on_inner_done)
                        except Exception as exc:
                            state["conn"] = None
                            close_conn(conn)
                            if not outer.done():
                                outer.set_exception(exc)

                    outer.add_done_callback(on_outer_done)
                    arm()
                    return outer

        except Exception as exc:  # pragma: no cover - broken runtime shape
            _ListenerSafeIocpProactor = None
            _WINDOWS_LISTENER_IMPORT_PROBLEM = (
                f"Windows listener proactor subclass unavailable: {exc}"
            )


def _windows_proactor_compatibility_problem() -> str | None:
    """Return why the private Proactor hook contract is incompatible, if so."""
    if sys.platform != "win32":
        return "not running on Windows"
    if (
        _windows_events is None
        or _IocpProactorBase is None
        or _overlapped is None
        or _ListenerSafeIocpProactor is None
    ):
        return _WINDOWS_LISTENER_IMPORT_PROBLEM
    loop_cls = getattr(asyncio, "ProactorEventLoop", None)
    if loop_cls is None:
        return "asyncio.ProactorEventLoop is unavailable"
    try:
        if "proactor" not in inspect.signature(loop_cls.__init__).parameters:
            return "ProactorEventLoop.__init__ no longer accepts proactor"
        proactor_events = getattr(asyncio, "proactor_events", None)
        if proactor_events is None:
            import asyncio.proactor_events as proactor_events  # type: ignore[no-redef]
        start_sig = inspect.signature(
            getattr(proactor_events.BaseProactorEventLoop, "_start_serving")  # type: ignore[attr-defined]
        )
        missing_start = [
            name
            for name in _WINDOWS_START_SERVING_PARAMETERS
            if name not in start_sig.parameters
        ]
        if missing_start:
            return (
                "BaseProactorEventLoop._start_serving signature changed: missing "
                + ", ".join(missing_start)
            )
        for name, required in _WINDOWS_PROACTOR_REQUIRED_METHODS.items():
            method = getattr(_IocpProactorBase, name, None)
            if not callable(method):
                return f"IocpProactor.{name} is unavailable"
            params = inspect.signature(method).parameters
            missing = [param for param in required if param not in params]
            if missing:
                return (
                    f"IocpProactor.{name} signature changed: missing "
                    + ", ".join(missing)
                )
        for symbol in ("Overlapped", "SO_UPDATE_ACCEPT_CONTEXT"):
            if not hasattr(_overlapped, symbol):
                return f"asyncio.windows_events._overlapped.{symbol} is unavailable"
        if not hasattr(_windows_events, "NULL"):
            return "asyncio.windows_events.NULL is unavailable"
    except Exception as exc:
        return f"Proactor hook inspection failed: {type(exc).__name__}: {exc}"
    return None


def windows_proactor_event_loop_factory() -> asyncio.AbstractEventLoop:
    """Support asynchronous subprocess pipes for Windows provider runtimes."""
    if sys.platform != "win32":
        return asyncio.ProactorEventLoop()

    problem = _windows_proactor_compatibility_problem()
    if problem is not None:
        logger.warning(
            "PDO Windows listener compatibility fallback on Python %s: %s; "
            "using stock ProactorEventLoop",
            sys.version.split()[0],
            problem,
        )
        return asyncio.ProactorEventLoop()

    proactor = None
    try:
        assert _ListenerSafeIocpProactor is not None
        proactor = _ListenerSafeIocpProactor()
        if not isinstance(getattr(proactor, "_stopped_serving", None), weakref.WeakSet):
            raise RuntimeError("IocpProactor instance is missing _stopped_serving WeakSet")
        return asyncio.ProactorEventLoop(proactor=proactor)
    except Exception as exc:
        if proactor is not None:
            try:
                proactor.close()
            except Exception:
                pass
        logger.warning(
            "PDO Windows listener compatibility fallback on Python %s: %s; "
            "using stock ProactorEventLoop",
            sys.version.split()[0],
            exc,
        )
        return asyncio.ProactorEventLoop()


def _uvicorn_loop_factory_path() -> str:
    if sys.platform == "win32":
        return "app.cli:windows_proactor_event_loop_factory"
    return "auto"


def _parse_args():
    parser = argparse.ArgumentParser(
        description="Start PDO API/WebSocket plus MCP servers.",
        epilog="Flags override config.toml for this invocation. The same flags "
        "are also accepted by wrapper.py and wrapper_api.py so a launcher "
        "can isolate per-project instances by passing matching values to "
        "each process.",
    )
    parser.add_argument("--data-dir", default=None, help="Override server.data_dir (path)")
    parser.add_argument("--port", default=None, help="Override server.port (int)")
    parser.add_argument("--mcp-http-port", default=None, help="Override mcp.http_port (int)")
    parser.add_argument("--mcp-sse-port", default=None, help="Override mcp.sse_port (int)")
    parser.add_argument("--upload-dir", default=None, help="Override images.upload_dir (path)")
    parser.add_argument(
        "--allow-network",
        action="store_true",
        help="Allow binding to non-localhost hosts (with confirmation).",
    )
    return parser.parse_args()

def main():
    if os.environ.get("PDO_DEV_DATABASE_READONLY_VERIFY_FILE") is not None:
        try:
            from app.dev_database_readonly_verification import run_readonly_verification_cli

            exit_code = run_readonly_verification_cli()
        except Exception:
            sys.stderr.write("unexpected_failure\n")
            exit_code = 2
        sys.exit(exit_code)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # Parse flags for --help support; the actual env propagation happens via
    # the shared app.config.apply_cli_overrides helper so run.py and the
    # wrappers use identical extraction logic.
    _parse_args()

    from app.config import apply_cli_overrides, load_config

    apply_cli_overrides()

    config_path = ROOT / "config.toml"
    if not config_path.exists():
        print(f"Error: {config_path} not found")
        sys.exit(1)

    config = load_config(ROOT)

    from app.runtime_contract import resolve_session_token_from_env

    session_contract = resolve_session_token_from_env()
    session_token = session_contract.token
    session_token_source = session_contract.source

    from app.lifecycle import register_cli_startup
    from app.main import app, configure, set_event_loop

    configure(config, session_token=session_token)

    host = config.get("server", {}).get("host", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1"):
        mcp_host = os.environ.get("PDO_MCP_HOST", "") or host
        os.environ["PDO_MCP_HOST"] = mcp_host

    from app.context import runtime_context
    from app.main import session_engine
    from app.mcp import bridge as mcp_bridge

    mcp_bridge.bind_runtime_context(runtime_context)

    data_dir = ROOT / config.get("server", {}).get("data_dir", "./data")
    mcp_bridge.configure_event_stream(data_dir / "agent_events.jsonl")

    http_port = config.get("mcp", {}).get("http_port", 8841)
    sse_port = config.get("mcp", {}).get("sse_port", 8842)
    mcp_bridge.mcp_http.settings.port = http_port
    mcp_bridge.mcp_sse.settings.port = sse_port

    threading.Thread(target=mcp_bridge.run_http_server, daemon=True).start()
    threading.Thread(target=mcp_bridge.run_sse_server, daemon=True).start()
    time.sleep(0.5)
    logging.getLogger(__name__).info(
        "MCP streamable-http on port %d, SSE on port %d",
        http_port,
        sse_port,
    )

    register_cli_startup(app, set_loop=set_event_loop, get_session_engine=lambda: session_engine)

    import uvicorn

    port = config.get("server", {}).get("port", 8840)

    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"\n  !! SECURITY WARNING: binding to {host} !!")
        print("  This exposes PDO to your local network.")
        print()
        print("  Risks:")
        print("  - No TLS: traffic is plaintext")
        print("  - Anyone on your network can reach the API and WebSocket server")
        print("  - Anyone with the session token can trigger agent/tool actions")
        print()
        print("  Only use this on a trusted home network. Never on public/shared WiFi.")
        if "--allow-network" not in sys.argv:
            print("  Pass --allow-network to start anyway, or set host to 127.0.0.1.\n")
            sys.exit(1)

        confirm = os.environ.get("PDO_ACCEPT_NETWORK_RISK", "").strip()
        if confirm != "YES":
            try:
                confirm = input("  Type YES to accept these risks and start: ").strip()
            except (EOFError, KeyboardInterrupt):
                confirm = ""
        if confirm != "YES":
            print("  Aborted.\n")
            sys.exit(1)

    print("\n  Product Development Operations (PDO)")
    print(f"  API/WS:   http://{host}:{port}")
    print(f"  MCP HTTP: http://{host}:{http_port}/mcp  (Claude, Codex)")
    print(f"  MCP SSE:  http://{host}:{sse_port}/sse   (Gemini)")
    print(f"  Data:     {data_dir}")
    print("  Agents auto-trigger on @mention")
    print(f"\n  Session token: {session_token_source}\n")

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="info",
        loop=_uvicorn_loop_factory_path(),
    )


if __name__ == "__main__":
    main()
