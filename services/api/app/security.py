"""Security middleware helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

WEBSOCKET_ORIGIN_CLOSE_CODE = 4008
_LOCAL_ORIGINLESS_WEBSOCKET_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def normalize_origin(origin: str | None) -> str | None:
    if not origin:
        return None
    normalized = origin.strip().rstrip("/")
    return normalized or None


def build_allowed_origins(config: dict[str, Any]) -> set[str]:
    port = _configured_port(config, "server", "port", 8840)
    frontend_cfg = config.get("frontend", {})
    frontend_host = frontend_cfg.get("dev_host", "127.0.0.1")
    frontend_port = _configured_port(config, "frontend", "dev_port", 8800)
    allowed_origins = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://127.0.0.1:{frontend_port}",
        f"http://localhost:{frontend_port}",
    }
    if frontend_host not in ("127.0.0.1", "localhost"):
        allowed_origins.add(f"http://{frontend_host}:{frontend_port}")
    for origin in config.get("security", {}).get("allowed_origins", []):
        normalized = normalize_origin(origin) if isinstance(origin, str) else None
        if normalized:
            allowed_origins.add(normalized)
    return allowed_origins


def allowed_cors_origin(origin: str | None, config: dict[str, Any]) -> str | None:
    normalized = normalize_origin(origin)
    if not normalized:
        return None
    return normalized if normalized in build_allowed_origins(config) else None


def websocket_origin_rejection_reason(
    origin: str | None,
    config: dict[str, Any],
    *,
    client_host: str | None = None,
) -> str | None:
    normalized = normalize_origin(origin)
    if normalized and normalized in build_allowed_origins(config):
        return None
    if not normalized and (client_host or "") in _LOCAL_ORIGINLESS_WEBSOCKET_CLIENTS:
        return None
    if not normalized:
        return "forbidden: websocket origin header is required"
    return "forbidden: websocket origin not allowed"


def create_security_middleware(
    *,
    get_config: Callable[[], dict[str, Any]],
    get_session_token: Callable[[], str],
    resolve_authenticated_agent: Callable[[Request], dict[str, Any] | None],
    validate_user_session: Callable[[str], Any | None] | None = None,
):
    class SecurityMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            path = request.url.path
            current_cfg = get_config()
            origin = request.headers.get("origin")
            cors_origin = allowed_cors_origin(origin, current_cfg)

            if origin and not cors_origin:
                return JSONResponse({"error": "forbidden: origin not allowed"}, status_code=403)

            if request.method == "OPTIONS" and cors_origin:
                return _cors_preflight(cors_origin)

            # Uploads use random filenames and have path-traversal protection.
            # Frontend HTML and static assets are owned by apps/web, not this API.
            if path == "/healthz" or path == "/" or path.startswith(
                ("/uploads/", "/schemas/")
            ):
                return await _with_cors(call_next, request, cors_origin)

            # Identity + workspace-scoped endpoints authenticate at the route
            # layer (revocable bearer sessions + the tenancy dependency); the
            # legacy x-session-token gate does not apply to them.
            if path.startswith(("/auth/", "/api/user/", "/w/")):
                return await _with_cors(call_next, request, cors_origin)

            # These two Tasker service calls enforce a separate credential at the route.
            if (request.method, path) in {
                ("POST", "/api/tasker/authorization-codes/redeem"),
                ("GET", "/api/tasker/authority/ready"),
            }:
                return await _with_cors(call_next, request, cors_origin)

            if path == "/api/roles" or path.startswith("/api/roles/"):
                client_ip = request.client.host if request.client else ""
                if client_ip in ("127.0.0.1", "::1", "localhost") or resolve_authenticated_agent(request):
                    return await _with_cors(call_next, request, cors_origin)

            # Registration validates its per-runtime bearer against the exact
            # durable launch. Do not gate it behind a shared remote secret.
            if path == "/api/register":
                return await _with_cors(call_next, request, cors_origin)

            if path.startswith(("/api/deregister/", "/api/heartbeat/")):
                client_ip = request.client.host if request.client else ""
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    if not resolve_authenticated_agent(request):
                        return _forbidden(
                            f"remote agent request requires a valid bearer token. Source {client_ip} is not allowed."
                        )
                return await _with_cors(call_next, request, cors_origin)

            # The mounted file server authenticates its own loopback, runtime-bound bearer.
            if path == "/runtime/file-inspection/mcp" or path.startswith("/api/runtime/"):
                return await _with_cors(call_next, request, cors_origin)

            auth_header = request.headers.get("authorization", "")
            if auth_header.lower().startswith("bearer ") and (
                path in ("/api/messages", "/api/send")
                or path.startswith(("/api/rules/", "/api/terminal/"))
            ):
                if resolve_authenticated_agent(request):
                    return await _with_cors(call_next, request, cors_origin)

            # Browser/user session gate: only the canonical HttpOnly session cookie can authenticate user routes. Agent/runtime bearer lanes are handled above by explicit route family.
            from app.auth.session_transport import session_token_from_request, verify_csrf

            req_token = session_token_from_request(request)
            session = validate_user_session(req_token) if (validate_user_session and req_token) else None
            if session is None:
                return JSONResponse(
                    {"error": "unauthorized: a valid auth session is required"},
                    status_code=401,
                )
            try:
                verify_csrf(request)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

            return await _with_cors(call_next, request, cors_origin)

    return SecurityMiddleware


def _configured_port(config: dict[str, Any], section: str, key: str, fallback: int) -> int:
    try:
        return int(config.get(section, {}).get(key, fallback))
    except (TypeError, ValueError):
        return fallback


def _forbidden(reason: str):
    return JSONResponse({"error": f"forbidden: {reason}"}, status_code=403)


async def _with_cors(call_next, request: Request, origin: str | None):
    response = await call_next(request)
    # On a direct Pages -> Fly request, the Pages document cannot read the
    # API-host CSRF cookie. Echo the existing token so the allowed browser
    # origin can hydrate its in-memory double-submit header after a reload.
    from app.auth.session_transport import CSRF_HEADER_NAME, csrf_token_from_request

    csrf_token = csrf_token_from_request(request)
    if csrf_token and CSRF_HEADER_NAME not in response.headers:
        response.headers[CSRF_HEADER_NAME] = csrf_token
    _add_cors_headers(response, origin)
    return response


def _cors_preflight(origin: str) -> Response:
    response = Response(status_code=204)
    _add_cors_headers(response, origin)
    response.headers["Access-Control-Allow-Methods"] = (
        "GET,POST,PUT,PATCH,DELETE,OPTIONS"
    )
    response.headers["Access-Control-Allow-Headers"] = (
        "authorization,content-type,idempotency-key,x-agent-token,"
        "x-agent-remote-token,x-csrf-token,prefer"
    )
    response.headers["Access-Control-Max-Age"] = "600"
    return response


def _add_cors_headers(response: Response, origin: str | None) -> None:
    if not origin:
        return
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Access-Control-Expose-Headers"] = "X-CSRF-Token"
    response.headers["Vary"] = "Origin"
