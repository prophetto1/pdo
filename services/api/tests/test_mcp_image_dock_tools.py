from __future__ import annotations

import base64
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

from app.image_dock import ImageContent, ImageDockError, ImageItem, ImageLocation
from mcp.server.fastmcp import Image


class _IdentityStore:
    def validate_session(self, token: str):
        return {"user_id": "user-1"} if token == "session-token" else None

    def get_organization_by_public_id(self, organization_public_id: str):
        if organization_public_id == "organization-public":
            return {
                "id": "organization-internal",
                "public_id": organization_public_id,
                "status": "active",
            }
        return None

    def get_organization_by_id(self, organization_id: str):
        if organization_id == "organization-internal":
            return {
                "id": organization_id,
                "public_id": "organization-public",
                "status": "active",
            }
        return None

    def get_membership(self, *, organization_id: str, user_id: str):
        if (organization_id, user_id) == ("organization-internal", "user-1"):
            return {"role": "owner", "status": "active"}
        return None

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        if (organization_id, project_public_id) == (
            "organization-internal",
            "project-public",
        ):
            return {
                "id": "project-internal",
                "project_public_id": project_public_id,
                "status": "active",
            }
        return None

    def get_project(self, *, organization_id: str, project_id: str):
        if (organization_id, project_id) == (
            "organization-internal",
            "project-internal",
        ):
            return {
                "id": project_id,
                "project_public_id": "project-public",
                "status": "active",
            }
        return None

    def get_project_membership(self, *, organization_id: str, project_id: str, user_id: str):
        if (organization_id, project_id, user_id) == (
            "organization-internal",
            "project-internal",
            "user-1",
        ):
            return {"role": "editor", "status": "active"}
        return None

    def get_chat_session_by_hash(self, *, organization_id: str, session_hash: str):
        if (organization_id, session_hash) == (
            "organization-internal",
            "session-public",
        ):
            return {
                "id": "77777777-7777-4777-8777-777777777777",
                "session_hash": session_hash,
                "project_id": "project-internal",
                "created_by_user_id": "user-1",
                "status": "active",
            }
        return None

    def get_chat_session_by_id(
        self,
        *,
        organization_id: str,
        project_id: str,
        chat_session_id: str,
    ):
        if (organization_id, project_id, chat_session_id) == (
            "organization-internal",
            "project-internal",
            "77777777-7777-4777-8777-777777777777",
        ):
            return {
                "id": chat_session_id,
                "session_hash": "session-public",
                "project_id": project_id,
                "created_by_user_id": "user-1",
                "status": "active",
            }
        return None


class _Registry:
    def resolve_token(self, token: str):
        if token != "agent-token":
            return None
        return {
            "name": "codex",
            "organization_id": "organization-internal",
            "project_id": "project-internal",
            "chat_session_id": "77777777-7777-4777-8777-777777777777",
        }


class _ImageService:
    def __init__(self, image_path: Path) -> None:
        self.image_path = image_path
        self.scopes = []

    def _location(self, scope) -> ImageLocation:
        return ImageLocation(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            host_key="host-1",
            source="override",
            location_kind="external",
            availability="available",
            display_name="screenshots",
            stored_path=r"E:\private\screenshots",
            root=self.image_path.parent,
            resettable=True,
            location_id="location-1",
            directory_fingerprint="fingerprint-1",
        )

    def _item(self) -> ImageItem:
        return ImageItem(
            image_id="opaque-image-id",
            name="screen-01.png",
            media_type="image/png",
            byte_size=self.image_path.stat().st_size,
            modified_at=self.image_path.stat().st_mtime,
            readable=True,
            path=self.image_path,
        )

    def list_session_images(self, scope):
        self.scopes.append(scope)
        return self._location(scope), [self._item()]

    def resolve_session_image(self, scope, image_id: str) -> ImageContent:
        self.scopes.append(scope)
        if image_id != "opaque-image-id":
            raise ImageDockError(
                "image_not_found",
                "The requested image is no longer available.",
                status=404,
            )
        item = self._item()
        return ImageContent(
            image_id=item.image_id,
            name=item.name,
            media_type=item.media_type,
            mcp_format="png",
            byte_size=item.byte_size,
            data=item.path.read_bytes(),
        )


def _context(*, include_token: bool = True, include_public_scope: bool = True):
    headers = {}
    if include_public_scope:
        headers.update({
            "x-pdo-organization-public-id": "organization-public",
            "x-pdo-project-public-id": "project-public",
            "x-pdo-session-hash": "session-public",
        })
    if include_token:
        headers["authorization"] = "Bearer agent-token"
    request = SimpleNamespace(
        headers=headers,
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace()),
    )
    return SimpleNamespace(request_context=SimpleNamespace(request=request))


def _configured_bridge(tmp_path: Path):
    from app.mcp import bridge as mcp_bridge

    bridge = importlib.reload(mcp_bridge)
    image_bytes = b"\x89PNG\r\n\x1a\nagent-readable"
    image_path = tmp_path / "screen-01.png"
    image_path.write_bytes(image_bytes)
    service = _ImageService(image_path)
    bridge.bind_runtime_context(
        SimpleNamespace(
            store=None,
            rules=None,
            summaries=None,
            jobs=None,
            locked=None,
            room_settings={},
            registry=_Registry(),
            config={},
            object_storage=None,
            router=None,
            agents=None,
            runtime_state_store=None,
            identity_store=_IdentityStore(),
            image_dock_service=service,
        )
    )
    return bridge, service, image_bytes


def test_image_list_uses_exact_authenticated_scope_without_leaking_host_path(tmp_path: Path) -> None:
    bridge, service, _image_bytes = _configured_bridge(tmp_path)

    result = json.loads(bridge.image_list(_context()))

    assert result["location"]["display_name"] == "screenshots"
    assert result["location"]["display_path"] is None
    assert result["items"] == [
        {
            "image_id": "opaque-image-id",
            "name": "screen-01.png",
            "media_type": "image/png",
            "byte_size": 22,
            "modified_at": result["items"][0]["modified_at"],
            "readable": True,
        }
    ]
    assert r"E:\private" not in json.dumps(result)
    scope = service.scopes[-1]
    assert (
        scope.organization_id,
        scope.project_id,
        scope.chat_session_id,
    ) == (
        "organization-internal",
        "project-internal",
        "77777777-7777-4777-8777-777777777777",
    )

    bare_runtime_result = json.loads(bridge.image_list(_context(include_public_scope=False)))
    assert bare_runtime_result["items"][0]["image_id"] == "opaque-image-id"


def test_image_read_returns_real_mcp_image_content(tmp_path: Path) -> None:
    bridge, _service, image_bytes = _configured_bridge(tmp_path)

    result = bridge.image_read("opaque-image-id", _context())

    assert isinstance(result, Image)
    content = result.to_image_content()
    assert content.mimeType == "image/png"
    assert base64.b64decode(content.data) == image_bytes


def test_image_tools_fail_closed_without_scope_or_for_unknown_id(tmp_path: Path) -> None:
    bridge, service, _image_bytes = _configured_bridge(tmp_path)

    assert json.loads(bridge.image_list(_context(include_token=False)))["error"]["code"] == (
        "image_scope_required"
    )
    assert service.scopes == []
    assert json.loads(bridge.image_read("missing", _context()))["error"]["code"] == (
        "image_not_found"
    )


def test_image_tools_reject_human_session_or_mismatched_runtime_binding(tmp_path: Path) -> None:
    bridge, service, _image_bytes = _configured_bridge(tmp_path)
    human_context = _context(include_token=False)
    human_context.request_context.request.headers["x-session-token"] = "session-token"

    assert json.loads(bridge.image_list(human_context))["error"]["code"] == (
        "image_scope_required"
    )

    mismatched_context = _context()
    mismatched_context.request_context.request.headers["x-pdo-project-public-id"] = "other-project"
    assert json.loads(bridge.image_list(mismatched_context))["error"]["code"] == (
        "image_scope_required"
    )
    assert service.scopes == []


def test_image_tools_are_registered_as_read_only_capabilities(tmp_path: Path) -> None:
    bridge, _service, _image_bytes = _configured_bridge(tmp_path)

    image_tools = {
        entry["name"]: entry
        for entry in bridge.tool_manifest()
        if entry["category"] == "images"
    }

    assert set(image_tools) == {"image_list", "image_read"}
    assert {entry["side_effect"] for entry in image_tools.values()} == {"read_only"}
    assert {entry["identity_required"] for entry in image_tools.values()} == {True}
