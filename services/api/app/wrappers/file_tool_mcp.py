"""One native Codex file tool, bound to the current governed registration."""
from __future__ import annotations

from dataclasses import dataclass, field
from collections import OrderedDict
import hashlib
import re
import secrets
import threading

from mcp.server.fastmcp import Context
from starlette.datastructures import Headers
from starlette.responses import Response


NATIVE_MOUNT = "/runtime/file-inspection"
NATIVE_PATH = NATIVE_MOUNT + "/mcp"
NATIVE_SERVER = "pdo-file-inspection"
TOKEN_ENV = "PDO_NATIVE_FILE_INSPECTION_BEARER"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_GENERATION = ("identity_id", "epoch", "runtime_session_id", "actor_id",
               "organization_id", "project_id", "chat_session_id", "repository_public_id")


@dataclass(frozen=True)
class NativeFileOffer:
    upstream: str
    credential: str = field(repr=False)

    @classmethod
    def from_registration(cls, registration, upstream, registered_upstream):
        from app.launch.visible_agent_launcher import _trusted_local_server_url, VisibleAgentLaunchError
        offer = registration.get("file_inspection")
        if (registration.get("provider_base") != "codex" or registration.get("kind") != "cli"
                or not all(registration.get(key) for key in _GENERATION)
                or not isinstance(offer, dict) or set(offer) != {"schema", "credential"}
                or offer["schema"] != "pdo.native-file-mcp.v1" or type(offer["credential"]) is not str
                or not _TOKEN.fullmatch(offer["credential"]) or offer["credential"] == registration.get("token")):
            return None
        try:
            origin = _trusted_local_server_url(upstream)
            if origin != _trusted_local_server_url(registered_upstream):
                return None
        except VisibleAgentLaunchError:
            return None
        return cls(origin, offer["credential"])

    def configuration(self):
        return {"url": self.upstream + NATIVE_PATH, "bearer_token_env_var": TOKEN_ENV,
                "enabled_tools": ["workspace_read_file"], "tool_timeout_sec": 10}


class RegisteredFileServer:
    """Stateless MCP transport with a distinct credential domain and one installed tool."""

    def __init__(self, registry, eligible):
        from app.mcp import bridge
        self.registry = registry
        self.eligible = eligible
        self._grants = {}
        self._outcomes = OrderedDict()
        self._lock = threading.Lock()
        self.enabled = True
        self.server = bridge.RoomMCP(NATIVE_SERVER, stateless_http=True, json_response=True,
                                     max_request_body_size=16384, log_level="ERROR")

        async def workspace_read_file(delivery_id: str, tool_call_id: str, ctx: Context) -> str:
            """Read the selected workspace file for this authorized delivery and tool call."""
            token = bridge._extract_agent_token(ctx)
            return await bridge.read_for_registered_instance(
                delivery_id, tool_call_id, lambda: self.resolve(token))

        self.server.add_tool(workspace_read_file)
        self.asgi = self.server.streamable_http_app()

    def _current(self, bound):
        name, identity = bound
        current = self.registry.get_instance(name, organization_id=identity[4], runtime_session_id=identity[2])
        if (current and tuple(current.get(key) for key in _GENERATION) == identity
                and current.get("kind") == "cli" and current.get("provider_base") == "codex"
                and current.get("state") == "active" and self.eligible(current)):
            return current
        return None

    def grant(self, instance):
        identity = tuple(instance.get(key) for key in _GENERATION)
        if not all(identity):
            return None
        bound = (instance["name"], identity)
        with self._lock:
            self._outcomes[identity] = False
            self._outcomes.move_to_end(identity)
            if len(self._outcomes) > 256:
                self._outcomes.popitem(last=False)
            if not self.enabled or self._current(bound) is None:
                return None
            # Only the hash of an independent 256-bit credential is kept here.
            self._grants = {k:v for k,v in self._grants.items()
                            if v != bound and self._current(v) is not None}
            if len(self._grants) >= 64:
                return None
            token = secrets.token_urlsafe(32)
            self._grants[hashlib.sha256(token.encode()).digest()] = bound
            self._outcomes[identity] = True
            return {"schema": "pdo.native-file-mcp.v1", "credential": token}

    def capability(self, instance):
        # Only this server's actual registration decision for this exact ACP
        # generation is evidence. Ordinary silence or a missing ACK is unknown.
        with self._lock:
            return self._outcomes.get(tuple(instance.get(key) for key in _GENERATION))

    def resolve(self, token):
        if type(token) is not str or not _TOKEN.fullmatch(token):
            return None
        key = hashlib.sha256(token.encode()).digest()
        with self._lock:
            bound = self._grants.get(key)
            if not self.enabled or bound is None:
                return None
            current = self._current(bound)
            if current is None:
                self._grants.pop(key, None)
            return current

    def revoke_all(self):
        with self._lock:
            self.enabled = False
            self._grants.clear()
            self._outcomes.clear()

    async def __call__(self, scope, receive, send):
        auth = Headers(scope=scope).get("authorization", "")
        if (scope.get("type") != "http" or (scope.get("client") or (None,))[0] not in ("127.0.0.1", "::1")
                or not auth.startswith("Bearer ") or self.resolve(auth[7:]) is None):
            return await Response(status_code=401)(scope, receive, send)
        return await self.asgi(scope, receive, send)
