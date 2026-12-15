from __future__ import annotations

import pytest
from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.testclient import TestClient

from app.auth.session_transport import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    clear_session_cookies,
    csrf_token_from_request,
    session_token_from_request,
    session_token_from_websocket,
    set_session_cookies,
    verify_csrf,
)


def _client() -> TestClient:
    app = FastAPI()

    @app.get("/session-token")
    def session_token(request: Request):
        return {"token": session_token_from_request(request)}

    @app.post("/csrf")
    def csrf(request: Request):
        verify_csrf(request)
        return {"ok": True}

    @app.websocket("/ws")
    async def websocket_token(websocket: WebSocket):
        token = session_token_from_websocket(websocket)
        await websocket.accept()
        await websocket.send_json({"token": token})
        await websocket.close()

    return TestClient(app)


def _transport_request(scheme, headers):
    return Request(
        {
            "type": "http",
            "scheme": scheme,
            "server": ("api.example.test", 443),
            "path": "/auth/login",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        }
    )


@pytest.mark.parametrize(
    ("scheme", "headers", "hosted"),
    [
        ("http", {"Sec-Fetch-Site": "cross-site"}, False),
        ("https", {}, False),
        ("https", {"Sec-Fetch-Site": "same-origin"}, False),
        ("https", {"Sec-Fetch-Site": "cross-site"}, True),
        ("https", {"Origin": "https://web.example.org"}, True),
        ("http", {"X-Forwarded-Proto": "https", "Sec-Fetch-Site": "cross-site"}, True),
    ],
)
def test_session_issuance_selects_the_cookie_jar(scheme, headers, hosted):
    request = _transport_request(scheme, headers)
    response = Response()
    csrf = set_session_cookies(response, request, session_token="session")
    cookies = response.headers.getlist("set-cookie")
    names = ("__Host-pdo_session", "__Host-pdo_csrf") if hosted else ("pdo_session", "pdo_csrf")
    assert len(cookies) == 2
    assert cookies[0].startswith(names[0] + "=session;") and "HttpOnly" in cookies[0]
    assert cookies[1].startswith(names[1] + "=" + csrf + ";") and "HttpOnly" not in cookies[1]
    secure = scheme == "https" or headers.get("X-Forwarded-Proto") == "https"
    for cookie in cookies:
        assert "Path=/" in cookie and "Domain=" not in cookie
        assert "Max-Age=1209600" in cookie
        assert ("; Secure" in cookie) == secure
        assert ("SameSite=none" in cookie) == secure
        assert ("SameSite=lax" in cookie) == (not secure)
        assert ("; Partitioned" in cookie) == hosted
    assert response.headers[CSRF_HEADER_NAME] == csrf


@pytest.mark.parametrize("reverse", [True, False])
def test_coexisting_sessions_and_csrf_choose_the_same_pair_in_either_order(reverse):
    parts = [
        "pdo_session=old",
        "pdo_csrf=old-csrf",
        "__Host-pdo_session=new",
        "__Host-pdo_csrf=new-csrf",
    ]
    if reverse:
        parts.reverse()
    cookies = "; ".join(parts)
    assert csrf_token_from_request(_transport_request("https", {"Cookie": cookies})) == "new-csrf"
    client = _client()
    assert client.get("/session-token", headers={"Cookie": cookies}).json() == {"token": "new"}
    with client.websocket_connect("/ws", headers={"Cookie": cookies}) as websocket:
        assert websocket.receive_json() == {"token": "new"}
    assert (
        client.post("/csrf", headers={"Cookie": cookies, CSRF_HEADER_NAME: "new-csrf"}).status_code
        == 200
    )
    assert (
        client.post("/csrf", headers={"Cookie": cookies, CSRF_HEADER_NAME: "old-csrf"}).status_code
        == 403
    )
    assert client.post("/csrf", headers={"Cookie": cookies}).status_code == 403
    unmatched = {
        "Cookie": "__Host-pdo_session=new; pdo_csrf=old-csrf",
        CSRF_HEADER_NAME: "old-csrf",
    }
    assert client.post("/csrf", headers=unmatched).status_code == 403


def test_empty_hosted_session_uses_the_legacy_session_and_its_csrf():
    cookies = "__Host-pdo_session=; __Host-pdo_csrf=unused; pdo_session=legacy; pdo_csrf=legacy-csrf"
    headers = {"Cookie": cookies}
    client = _client()
    assert client.get("/session-token", headers=headers).json() == {"token": "legacy"}
    assert csrf_token_from_request(_transport_request("https", headers)) == "legacy-csrf"
    assert client.post("/csrf", headers=headers).status_code == 403
    assert client.post("/csrf", headers={**headers, CSRF_HEADER_NAME: "unused"}).status_code == 403
    assert client.post("/csrf", headers={**headers, CSRF_HEADER_NAME: "legacy-csrf"}).status_code == 200


def test_secure_rotation_and_logout_expire_the_correct_jars():
    request = _transport_request(
        "https",
        {
            "Sec-Fetch-Site": "cross-site",
            "Cookie": "pdo_session=old; pdo_csrf=old-csrf; __Host-pdo_session=current; __Host-pdo_csrf=current-csrf",
        },
    )
    response = Response()
    set_session_cookies(response, request, session_token="next")
    rotated = response.headers.getlist("set-cookie")
    assert all("Max-Age=0" in cookie and "Partitioned" not in cookie for cookie in rotated[:-2])
    assert {cookie.split("=", 1)[0] for cookie in rotated[:-2]} == {
        "pdo_session",
        "pdo_csrf",
        "__Host-pdo_session",
        "__Host-pdo_csrf",
    }
    assert all("Partitioned" in cookie and "Max-Age=1209600" in cookie for cookie in rotated[-2:])
    response = Response()
    clear_session_cookies(response, request)
    cleared = response.headers.getlist("set-cookie")
    assert len(cleared) == 6
    assert all("Max-Age=0" in cookie and "Secure" in cookie for cookie in cleared)
    assert {cookie.split("=", 1)[0] for cookie in cleared if "Partitioned" in cookie} == {
        "__Host-pdo_session",
        "__Host-pdo_csrf",
    }
    assert {cookie.split("=", 1)[0] for cookie in cleared if "Partitioned" not in cookie} == {
        "pdo_session",
        "pdo_csrf",
        "__Host-pdo_session",
        "__Host-pdo_csrf",
    }


def test_request_session_uses_cookie_only() -> None:
    client = _client()
    response = client.get(
        "/session-token?token=query-token",
        headers={
            "Authorization": "Bearer bearer-token",
            "X-Session-Token": "legacy-header-token",
            "Cookie": f"{SESSION_COOKIE_NAME}=cookie-token",
        },
    )
    assert response.status_code == 200
    assert response.json() == {"token": "cookie-token"}


def test_request_session_rejects_header_query_and_bearer_fallbacks() -> None:
    client = _client()
    for headers, path in [
        ({"X-Session-Token": "legacy-header-token"}, "/session-token"),
        ({"Authorization": "Bearer bearer-token"}, "/session-token"),
        ({}, "/session-token?token=query-token"),
    ]:
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.json() == {"token": ""}


def test_websocket_session_uses_cookie_only() -> None:
    client = _client()
    with client.websocket_connect(
        "/ws?token=query-token",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}=cookie-token"},
    ) as websocket:
        assert websocket.receive_json() == {"token": "cookie-token"}

    with client.websocket_connect("/ws?token=query-token") as websocket:
        assert websocket.receive_json() == {"token": ""}


def test_cookie_session_unsafe_method_rejects_missing_csrf_cookie() -> None:
    client = _client()
    response = client.post(
        "/csrf",
        headers={
            "Cookie": f"{SESSION_COOKIE_NAME}=cookie-token",
            CSRF_HEADER_NAME: "csrf-token",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "csrf verification failed"


def test_cookie_session_unsafe_method_rejects_missing_csrf_header() -> None:
    client = _client()
    response = client.post(
        "/csrf",
        headers={
            "Cookie": f"{SESSION_COOKIE_NAME}=cookie-token; {CSRF_COOKIE_NAME}=csrf-token",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "csrf verification failed"


def test_cookie_session_unsafe_method_rejects_mismatched_csrf_token() -> None:
    client = _client()
    response = client.post(
        "/csrf",
        headers={
            "Cookie": f"{SESSION_COOKIE_NAME}=cookie-token; {CSRF_COOKIE_NAME}=csrf-token",
            CSRF_HEADER_NAME: "different-token",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "csrf verification failed"


def test_cookie_session_unsafe_method_accepts_matching_csrf_token() -> None:
    client = _client()
    response = client.post(
        "/csrf",
        headers={
            "Cookie": f"{SESSION_COOKIE_NAME}=cookie-token; {CSRF_COOKIE_NAME}=csrf-token",
            CSRF_HEADER_NAME: "csrf-token",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
