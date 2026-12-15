"""Local HTTP/SSE provider fixture for the supervised runtime tests."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal


@dataclass(slots=True)
class FakeProviderServer:
    mode: Literal["success", "slow", "redirect"] = "success"
    delay_seconds: float = 0.0
    requests: list[dict[str, object]] = field(default_factory=list)
    _server: ThreadingHTTPServer | None = field(default=None, init=False, repr=False)
    _thread: threading.Thread | None = field(default=None, init=False, repr=False)

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("fake provider server is not running")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> FakeProviderServer:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802 - stdlib callback name
                size = int(self.headers.get("content-length", "0"))
                body = self.rfile.read(size)
                try:
                    payload = json.loads(body)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = None
                owner.requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("authorization"),
                        "payload": payload,
                    }
                )
                if owner.mode == "redirect":
                    self.send_response(302)
                    self.send_header("location", "/redirect-target")
                    self.send_header("content-length", "0")
                    self.end_headers()
                    return
                if owner.delay_seconds:
                    time.sleep(owner.delay_seconds)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("cache-control", "no-store")
                self.send_header("connection", "close")
                self.end_headers()
                if owner.mode == "slow":
                    time.sleep(max(owner.delay_seconds, 2.0))
                    return
                chunks = (
                    'data: {"choices":[{"delta":{"content":"Hello "},"finish_reason":null}],"usage":null}\n\n',
                    'data: {"choices":[{"delta":{"content":"PDO"},"finish_reason":"stop"}],"usage":{"prompt_tokens":2,"completion_tokens":2,"total_tokens":4}}\n\n',
                    "data: [DONE]\n\n",
                )
                for chunk in chunks:
                    try:
                        self.wfile.write(chunk.encode("utf-8"))
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        break

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="pdo-fake-provider",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)

