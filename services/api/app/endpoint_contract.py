"""Endpoint contract metadata for the PDO FastAPI runtime."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI
from fastapi.routing import APIRoute


EndpointAuth = Literal[
    "public",
    "platform-operator",
    "user-bearer",
    "service-bearer",
    # Phase 0 auth unification: user-session* values validate PDO auth sessions.
    "user-session",
    "user-session-or-agent-bearer",
    "user-session-or-local-agent-bearer",
    # Legacy launcher-token values remain only for the heuristic fallback path,
    # which the registry coverage gate keeps at zero live routes.
    "session",
    "session-or-local-agent-bearer",
    "session-or-agent-bearer",
    "local-or-agent-bearer",
    "runtime-connection-bearer",
]
EndpointProxy = Literal[
    "api",
    "observability",
    "uploads",
    "direct-backend",
]
EndpointSurface = Literal[
    "agent-runtime",
    "api-docs",
    "archive",
    "board",
    "identity",
    "knowledge-base",
    "contract-status",
    "home-start",
    "launcher",
    "library",
    "mcp",
    "observability",
    "platform",
    "platform-operator",
    "projects",
    "runtime-topology",
    "settings",
    "system-health",
    "terminal",
    "theme",
    "upload-assets",
    "version",
    "voice",
]


SAFE_METHODS = frozenset({"DELETE", "GET", "PATCH", "POST", "PUT"})
IGNORED_FASTAPI_ROUTES = frozenset(
    {
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/openapi.json"),
        ("GET", "/redoc"),
    }
)
ROUTE_TOKEN_PATTERN = re.compile(r"\{[^/{}]+\}")


@dataclass(frozen=True)
class EndpointPolicy:
    auth: EndpointAuth
    proxy: EndpointProxy
    surface: EndpointSurface


@dataclass(frozen=True)
class EndpointDefinition:
    method: str
    path: str
    route_name: str
    area: str
    operation: str
    purpose: str
    span_name: str
    auth: EndpointAuth
    proxy: EndpointProxy
    surface: EndpointSurface
    # Registry-backed contract metadata (defaults apply only to the heuristic
    # fallback path, which the registry coverage gate drives to zero).
    scope: str = "global"
    canonical_status: str = "legacy"
    data_owner: str = "unclassified"
    request_model: str = "untyped"
    response_model: str = "untyped"

    def to_observability_dict(self) -> dict[str, str]:
        return {
            "area": self.area,
            "auth": self.auth,
            "canonical_status": self.canonical_status,
            "data_owner": self.data_owner,
            "method": self.method,
            "operation": self.operation,
            "path": self.path,
            "proxy": self.proxy,
            "purpose": self.purpose,
            "request_model": self.request_model,
            "response_model": self.response_model,
            "route_name": self.route_name,
            "scope": self.scope,
            "span_name": self.span_name,
            "surface": self.surface,
        }


def endpoint_definitions_for_app(app: FastAPI) -> list[EndpointDefinition]:
    definitions: list[EndpointDefinition] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods or set()):
            if method not in SAFE_METHODS or (method, route.path) in IGNORED_FASTAPI_ROUTES:
                continue
            definitions.append(endpoint_definition_from_route(method, route.path, route.name))
    return sorted(definitions, key=lambda endpoint: (endpoint.path, endpoint.method))


def endpoint_definition_from_route(method: str, path: str, route_name: str) -> EndpointDefinition:
    safe_method = method.upper()
    # Registry-first: explicit contracts are authoritative; the path-prefix
    # heuristic below survives only as a fallback for not-yet-contracted
    # routes (which the registry coverage test drives to zero).
    from app.endpoint_contract_registry import contract_for

    contract = contract_for(safe_method, path)
    if contract is not None:
        policy = EndpointPolicy(contract.auth, contract.proxy, contract.surface)
        extra = {
            "scope": contract.scope,
            "canonical_status": contract.canonical_status,
            "data_owner": contract.data_owner,
            "request_model": contract.request_model,
            "response_model": contract.response_model,
        }
    else:
        policy = endpoint_policy_for_path(safe_method, path)
        extra = {}
    area = _area_for_path(path)
    operation = _operation_for_route(safe_method, path)
    noun = _noun_for_path(path)
    return EndpointDefinition(
        method=safe_method,
        path=path,
        route_name=route_name,
        area=area,
        operation=operation,
        purpose=_purpose_for_route(route_name, safe_method, path),
        span_name=f"pdo.api.{noun}.{operation}",
        auth=policy.auth,
        proxy=policy.proxy,
        surface=policy.surface,
        **extra,
    )


def endpoint_policy_for_path(method: str, path: str) -> EndpointPolicy:
    if path == "/healthz":
        return EndpointPolicy("public", "direct-backend", "system-health")
    if path.startswith("/schemas/"):
        return EndpointPolicy("public", "direct-backend", "contract-status")
    if path.startswith("/observability/"):
        return EndpointPolicy("platform-operator", "observability", "observability")
    if path.startswith("/uploads/"):
        return EndpointPolicy("public", "uploads", "upload-assets")
    if path in {
        "/auth/signup",
        "/auth/login",
        "/auth/local-owner/setup-status",
        "/auth/local-owner/setup",
    } or path.startswith("/auth/oauth/"):
        return EndpointPolicy("public", "api", "identity")
    if path.startswith("/auth/") or path.startswith("/api/user/"):
        return EndpointPolicy("user-session", "api", "identity")
    if path.startswith("/api/o/") and path.endswith("/invitations"):
        return EndpointPolicy("user-session", "api", "identity")
    if path.startswith("/api/o/") and "/projects" in path:
        return EndpointPolicy("user-session", "api", "projects")
    if path.startswith("/api/o/") and "/library/" in path:
        return EndpointPolicy("user-session", "api", "library")
    if path.startswith("/api/o/") and "/knowledge-bases" in path:
        return EndpointPolicy("user-session", "api", "knowledge-base")
    if path.startswith("/api/runtime/"):
        return EndpointPolicy("public", "api", "runtime-topology")
    if path == "/api/roles" or path.startswith("/api/roles/"):
        return EndpointPolicy("user-session-or-local-agent-bearer", "api", "agent-runtime")
    if path.startswith("/api/launchers/"):
        return EndpointPolicy("user-session", "api", "launcher")
    if path.startswith("/api/workspace/"):
        return EndpointPolicy("platform-operator", "api", "agent-runtime")
    if path in {"/api/terminals"}:
        return EndpointPolicy("platform-operator", "api", "agent-runtime")
    if path.startswith(("/api/git/", "/api/repositories", "/api/conversations", "/api/suggested-tasks")):
        return EndpointPolicy("user-session", "api", "home-start")
    if path in {"/api/register"}:
        return EndpointPolicy("runtime-connection-bearer", "api", "agent-runtime")
    if path.startswith(("/api/deregister/", "/api/heartbeat/")):
        return EndpointPolicy("local-or-agent-bearer", "api", "agent-runtime")
    if path in {"/api/messages", "/api/send"} or path.startswith(("/api/rules/", "/api/terminal/")):
        return EndpointPolicy("user-session-or-agent-bearer", "api", _surface_for_api_path(path))
    if path.startswith("/api/settings"):
        return EndpointPolicy("user-session", "api", "settings")
    if path.startswith("/api/themes"):
        return EndpointPolicy("user-session", "api", "theme")
    if path.startswith("/api/version_check"):
        return EndpointPolicy("user-session", "api", "version")
    if path.startswith("/api/local-runtime"):
        # Path renamed from /api/platform-operator; the typed policy literal for
        # this surface is still named for its historical authority label.
        return EndpointPolicy("user-session", "api", "platform-operator")
    if path.startswith("/api/open-path"):
        return EndpointPolicy("platform-operator", "api", "platform")
    if path.startswith("/api/platform"):
        return EndpointPolicy("user-session", "api", "platform")
    if path.startswith(("/api/upload", "/api/export", "/api/import")):
        return EndpointPolicy("user-session", "api", "archive")
    if path.startswith("/api/mcp/"):
        return EndpointPolicy("user-session", "api", "mcp")
    return EndpointPolicy("user-session", "api", _surface_for_api_path(path))


def identify_endpoint(
    definitions: list[EndpointDefinition],
    method: str,
    path: str,
) -> EndpointDefinition | None:
    safe_method = method.upper()
    if safe_method not in SAFE_METHODS:
        return None
    for endpoint in definitions:
        if endpoint.method == safe_method and _template_matches_path(endpoint.path, path):
            return endpoint
    return None


def _surface_for_api_path(path: str) -> EndpointSurface:
    parts = _static_path_parts(path)
    area = parts[1] if len(parts) > 1 and parts[0] == "api" else ""
    if area in {"jobs", "locked", "model-providers", "pins", "rules", "schedules", "sessions"}:
        return "board"
    if area in {"terminal"}:
        return "terminal"
    if area in {"trigger-agent", "register", "deregister", "poll", "label", "heartbeat"}:
        return "agent-runtime"
    if area in {"messages", "send", "hat"}:
        return "agent-runtime"
    if area in {"right-rail"}:
        return "board"
    return "agent-runtime"


def _purpose_for_route(route_name: str, method: str, path: str) -> str:
    if route_name:
        words = route_name.replace("_", " ")
        return f"{words[0].upper()}{words[1:]}."
    return f"{_operation_for_route(method, path).title()} {path}."


def _area_for_path(path: str) -> str:
    parts = _static_path_parts(path)
    if not parts:
        return "root"
    if parts[0] == "api" and len(parts) > 1:
        return parts[1]
    return parts[0]


def _noun_for_path(path: str) -> str:
    parts = [
        part.replace("-", "_")
        for part in _static_path_parts(path)
        if part not in {"api"}
    ]
    return ".".join(parts) if parts else "root"


def _static_path_parts(path: str) -> list[str]:
    return [
        part
        for part in path.strip("/").split("/")
        if part and not (part.startswith("{") and part.endswith("}"))
    ]


def _operation_for_route(method: str, path: str) -> str:
    if method == "DELETE":
        return "delete"
    if method == "PATCH":
        return "update"
    if method == "POST":
        lowered = path.lower()
        if lowered.endswith("/restore"):
            return "restore"
        if lowered.endswith("/reorder"):
            return "reorder"
        if lowered.endswith("/toggle"):
            return "toggle"
        if lowered.endswith("/send"):
            return "send"
        if lowered.endswith("/publish"):
            return "publish"
        return "create"
    if method == "PUT":
        return "save"
    if method == "GET":
        parts = _static_path_parts(path)
        if path.endswith("/endpoints") or (parts and parts[-1].endswith("s")):
            return "list"
        return "read"
    return method.lower()


def _template_matches_path(template: str, path: str) -> bool:
    parts: list[str] = []
    cursor = 0
    for match in ROUTE_TOKEN_PATTERN.finditer(template):
        parts.append(re.escape(template[cursor:match.start()]))
        parts.append("[^/]+")
        cursor = match.end()
    parts.append(re.escape(template[cursor:]))
    regex = "^" + "".join(parts) + "$"
    return re.match(regex, path) is not None
