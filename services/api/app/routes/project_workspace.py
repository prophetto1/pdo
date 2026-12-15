"""Workspace routes for one exact project conversation attachment."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect

from app import workspace_files
from app.auth.local_runtime import require_local_runtime_session
from app.auth.tenancy import ProjectContext, resolve_project_context
from app.project_workspace_authority import (
    ProjectWorkspaceAuthority,
    ProjectWorkspaceAuthorityError,
    WORKSPACE_AUTHORITY_HTTP_ERRORS,
    assert_project_workspace_authority,
    authority_http_exception,
    resolve_project_repository_custody,
    resolve_request_project_workspace_authority,
)
from app.schemas.project_workspace import (
    ProjectWorkspaceCapabilitiesResponse,
    ProjectWorkspaceChangesResponse,
    ProjectWorkspaceCreateRequest,
    ProjectWorkspaceDeleteRequest,
    ProjectWorkspaceDiffResponse,
    ProjectWorkspaceFileResponse,
    ProjectWorkspaceMutationResponse,
    ProjectWorkspaceRenameRequest,
    ProjectWorkspaceSaveRequest,
    ProjectWorkspaceTreeResponse,
    WorkspaceCapabilitiesResponse,
    WorkspaceChangesResponse,
    WorkspaceCleanupRequest,
    WorkspaceCreateRequest,
    WorkspaceDiffResponse,
    WorkspaceFileResponse,
    WorkspaceKeepCurrentRequest,
    WorkspaceMutationResponse,
    WorkspaceSaveRequest,
    WorkspaceTreeResponse,
)
from app.session_scope import SessionScope, resolve_session_scope
from app.workspace_mutations import (
    MAX_IMPORT_BYTES,
    MAX_TEXT_BYTES,
    WorkspaceMutationError,
    WorkspaceMutationService,
)


MAX_MUTATION_JSON_BYTES = (MAX_TEXT_BYTES * 6) + (64 * 1024)


def _json_body_too_large() -> HTTPException:
    return HTTPException(
        status_code=413,
        detail={
            "code": "workspace_request_too_large",
            "message": "The workspace mutation request is too large.",
        },
    )


class WorkspaceJsonBodyLimitRoute(APIRoute):
    """Bound JSON bodies before FastAPI asks Pydantic to parse them."""

    def get_route_handler(self):
        original_handler = super().get_route_handler()

        async def limited_handler(request: Request):
            content_type = request.headers.get("content-type", "").split(";", 1)[0]
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and content_type.casefold() == "application/json":
                raw_length = request.headers.get("content-length")
                if raw_length is not None:
                    try:
                        declared_size = int(raw_length)
                    except ValueError as error:
                        raise HTTPException(
                            status_code=400,
                            detail={
                                "code": "workspace_request_invalid",
                                "message": "The workspace mutation content length is invalid.",
                            },
                        ) from error
                    if declared_size < 0:
                        raise HTTPException(
                            status_code=400,
                            detail={
                                "code": "workspace_request_invalid",
                                "message": "The workspace mutation content length is invalid.",
                            },
                        )
                    if declared_size > MAX_MUTATION_JSON_BYTES:
                        raise _json_body_too_large()

                chunks: list[bytes] = []
                received_size = 0
                async for chunk in request.stream():
                    received_size += len(chunk)
                    if received_size > MAX_MUTATION_JSON_BYTES:
                        raise _json_body_too_large()
                    chunks.append(chunk)
                # Starlette reuses this cached body when FastAPI performs model parsing.
                request._body = b"".join(chunks)  # noqa: SLF001
            return await original_handler(request)

        return limited_handler


router = APIRouter(
    prefix=(
        "/api/o/{organization_public_id}/projects/{project_public_id}"
        "/conversations/{session_hash}/workspace"
    ),
    tags=["project-workspace"],
    route_class=WorkspaceJsonBodyLimitRoute,
)

_DEFAULT_MUTATION_SERVICE: WorkspaceMutationService | None = None


def require_local_project_workspace_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "loopback_runtime_required",
                "message": "Project workspace access requires the loopback runtime.",
            },
        )


def _repository_authority(
    request: Request,
    scope: SessionScope,
) -> ProjectWorkspaceAuthority:
    return resolve_request_project_workspace_authority(request, scope)


def _read(
    request: Request,
    scope: SessionScope,
    reader: Callable[..., dict[str, Any]],
    *args: Any,
) -> dict[str, Any]:
    authority = _repository_authority(request, scope)
    try:
        payload = reader(*args, root=authority.root)
    except workspace_files.WorkspaceFilesError as exc:
        raise HTTPException(
            status_code=exc.status,
            detail=exc.safe_detail(),
        ) from exc
    return {
        "repository_public_id": authority.repository_public_id,
        "repository_attachment_public_id": authority.repository_attachment_public_id,
        **payload,
    }


project_router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/workspace",
    tags=["project-workspace"],
    route_class=WorkspaceJsonBodyLimitRoute,
)


def _project_custody_authority(
    request: Request,
    ctx: ProjectContext,
) -> ProjectWorkspaceAuthority:
    store = getattr(request.app.state, "repository_catalog_store", None)
    if store is None:
        failure = WORKSPACE_AUTHORITY_HTTP_ERRORS.unavailable
        raise HTTPException(
            status_code=failure.status,
            detail={
                "code": failure.code,
                "message": WORKSPACE_AUTHORITY_HTTP_ERRORS.store_unavailable_message
                or failure.message,
            },
        )
    try:
        custody = resolve_project_repository_custody(
            store,
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
        )
    except ProjectWorkspaceAuthorityError as exc:
        raise authority_http_exception(exc, WORKSPACE_AUTHORITY_HTTP_ERRORS) from exc
    return ProjectWorkspaceAuthority(
        root=custody.root,
        repository_id=custody.repository_id,
        repository_public_id=custody.repository_public_id,
        repository_attachment_public_id="",
        project_repository_binding_id=custody.project_repository_binding_id,
        organization_id=custody.organization_id,
        organization_public_id=custody.organization_public_id,
        project_id=custody.project_id,
        project_public_id=custody.project_public_id,
        is_git=custody.is_git,
    )


def _read_project(
    request: Request,
    ctx: ProjectContext,
    reader: Callable[..., dict[str, Any]],
    *args: Any,
) -> dict[str, Any]:
    authority = _project_custody_authority(request, ctx)
    try:
        payload = reader(*args, root=authority.root)
    except workspace_files.WorkspaceFilesError as exc:
        raise HTTPException(
            status_code=exc.status,
            detail=exc.safe_detail(),
        ) from exc
    return {
        "repository_public_id": authority.repository_public_id,
        "project_repository_binding_id": authority.project_repository_binding_id,
        **payload,
    }


def _require_project_editor(ctx: ProjectContext) -> None:
    if ctx.project_membership_role == "viewer":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "project_write_forbidden",
                "message": "This project is read-only for this account.",
            },
        )


def _project_mutation_result(
    authority: ProjectWorkspaceAuthority,
    payload: dict[str, Any],
) -> dict[str, Any]:
    return {
        "repository_public_id": authority.repository_public_id,
        "project_repository_binding_id": authority.project_repository_binding_id,
        **payload,
    }


def _assert_project_mutation_authority(
    authority: ProjectWorkspaceAuthority,
    *,
    repository_public_id: str,
    project_repository_binding_id: str,
) -> None:
    if (
        repository_public_id != authority.repository_public_id
        or project_repository_binding_id != authority.project_repository_binding_id
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "workspace_authority_changed",
                "message": "The project working folder changed before the mutation began.",
            },
        )


@project_router.get("/tree", response_model=ProjectWorkspaceTreeResponse, response_model_exclude_none=True)
def get_project_tree(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    return _read_project(request, ctx, workspace_files.list_tree)


@project_router.get("/changes", response_model=ProjectWorkspaceChangesResponse, response_model_exclude_none=True)
def get_project_changes(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    return _read_project(request, ctx, workspace_files.list_changes)


@project_router.get("/file", response_model=ProjectWorkspaceFileResponse, response_model_exclude_none=True)
def get_project_file(
    request: Request,
    path: str = "",
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    return _read_project(request, ctx, workspace_files.read_file, path)


@project_router.get("/diff", response_model=ProjectWorkspaceDiffResponse, response_model_exclude_none=True)
def get_project_diff(
    request: Request,
    path: str = "",
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    return _read_project(request, ctx, workspace_files.read_diff, path)


@project_router.get(
    "/capabilities",
    response_model=ProjectWorkspaceCapabilitiesResponse,
    response_model_exclude_none=True,
)
def get_project_capabilities(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    authority = _project_custody_authority(request, ctx)
    try:
        mutation = _mutation_service(request).capabilities(authority)
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, {"mutation": mutation})


@project_router.post(
    "/file",
    response_model=ProjectWorkspaceMutationResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
def create_project_file(
    body: ProjectWorkspaceCreateRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_project_editor(ctx)
    authority = _project_custody_authority(request, ctx)
    _assert_project_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        project_repository_binding_id=body.project_repository_binding_id,
    )
    try:
        payload = _mutation_service(request).create_file(
            authority,
            parent=body.parent,
            name=body.name,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, payload)


@project_router.post(
    "/directory",
    response_model=ProjectWorkspaceMutationResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
def create_project_directory(
    body: ProjectWorkspaceCreateRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_project_editor(ctx)
    authority = _project_custody_authority(request, ctx)
    _assert_project_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        project_repository_binding_id=body.project_repository_binding_id,
    )
    try:
        payload = _mutation_service(request).create_directory(
            authority,
            parent=body.parent,
            name=body.name,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, payload)


@project_router.put(
    "/file",
    response_model=ProjectWorkspaceMutationResponse,
    response_model_exclude_none=True,
)
def save_project_file(
    body: ProjectWorkspaceSaveRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_project_editor(ctx)
    authority = _project_custody_authority(request, ctx)
    _assert_project_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        project_repository_binding_id=body.project_repository_binding_id,
    )
    try:
        payload = _mutation_service(request).save_file(
            authority,
            path=body.path,
            content=body.content,
            expected_revision=body.expected_revision,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, payload)


@project_router.patch(
    "/entry",
    response_model=ProjectWorkspaceMutationResponse,
    response_model_exclude_none=True,
)
def rename_project_entry(
    body: ProjectWorkspaceRenameRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_project_editor(ctx)
    authority = _project_custody_authority(request, ctx)
    _assert_project_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        project_repository_binding_id=body.project_repository_binding_id,
    )
    try:
        payload = _mutation_service(request).rename_entry(
            authority,
            path=body.path,
            new_name=body.new_name,
            expected_revision=body.expected_revision,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, payload)


@project_router.delete(
    "/entry",
    response_model=ProjectWorkspaceMutationResponse,
    response_model_exclude_none=True,
)
def delete_project_entry(
    body: ProjectWorkspaceDeleteRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_project_editor(ctx)
    authority = _project_custody_authority(request, ctx)
    _assert_project_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        project_repository_binding_id=body.project_repository_binding_id,
    )
    try:
        payload = _mutation_service(request).delete_entry(
            authority,
            path=body.path,
            expected_revision=body.expected_revision,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, payload)


@project_router.post(
    "/import",
    response_model=ProjectWorkspaceMutationResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
async def import_project_file(
    request: Request,
    parent: str = Query(default=""),
    name: str = Query(...),
    repository_public_id: str = Query(...),
    project_repository_binding_id: str = Query(...),
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_project_editor(ctx)
    if request.headers.get("content-type", "").strip().casefold() != "application/octet-stream":
        raise HTTPException(
            status_code=415,
            detail={
                "code": "workspace_import_content_type",
                "message": "Add Files requires an application/octet-stream body.",
            },
        )
    raw_length = request.headers.get("content-length")
    declared_size: int | None = None
    if raw_length is not None:
        try:
            declared_size = int(raw_length)
        except ValueError as error:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "workspace_import_failed",
                    "message": "The import content length is invalid.",
                },
            ) from error
        if declared_size < 0:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "workspace_import_failed",
                    "message": "The import content length is invalid.",
                },
            )
        if declared_size > MAX_IMPORT_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "workspace_import_too_large",
                    "message": "The imported file is too large.",
                },
            )
    authority = _project_custody_authority(request, ctx)
    _assert_project_mutation_authority(
        authority,
        repository_public_id=repository_public_id,
        project_repository_binding_id=project_repository_binding_id,
    )
    try:
        transaction = await asyncio.to_thread(
            _mutation_service(request).begin_import,
            authority,
            parent=parent,
            name=name,
            declared_size=declared_size,
        )
        try:
            async for chunk in request.stream():
                if chunk:
                    await asyncio.to_thread(transaction.write, chunk)
            payload = await asyncio.to_thread(transaction.commit)
        except (ClientDisconnect, asyncio.CancelledError):
            await asyncio.to_thread(transaction.abort)
            raise
        except BaseException:
            await asyncio.to_thread(transaction.abort)
            raise
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _project_mutation_result(authority, payload)


def _mutation_service(request: Request) -> WorkspaceMutationService:
    injected = getattr(request.app.state, "workspace_mutation_service", None)
    if injected is not None:
        return injected
    global _DEFAULT_MUTATION_SERVICE
    if _DEFAULT_MUTATION_SERVICE is None:
        _DEFAULT_MUTATION_SERVICE = WorkspaceMutationService()
    return _DEFAULT_MUTATION_SERVICE


def _mutation_result(
    authority: ProjectWorkspaceAuthority,
    payload: dict[str, Any],
) -> dict[str, Any]:
    return {
        "repository_public_id": authority.repository_public_id,
        "repository_attachment_public_id": authority.repository_attachment_public_id,
        **payload,
    }


def _assert_mutation_authority(
    authority: ProjectWorkspaceAuthority,
    *,
    repository_public_id: str,
    repository_attachment_public_id: str,
) -> None:
    assert_project_workspace_authority(
        authority,
        repository_public_id=repository_public_id,
        repository_attachment_public_id=repository_attachment_public_id,
    )


def _domain_error(error: WorkspaceMutationError) -> HTTPException:
    return HTTPException(status_code=error.status, detail=error.safe_detail())


def _prefers_tree_stream(accept: str) -> bool:
    """Streaming is explicit opt-in; preserve JSON as the default/tie choice.

    RFC 9110 12.4.2: q=0 declines a representation. Match media types, not
    substrings in other types/parameters; quoted commas do not split a range.
    """
    stream_quality = 0.0
    json_ranges: list[tuple[int, float]] = []
    for match in re.finditer(r'(?:[^,\"]|\"(?:[^\"\\]|\\.)*\")+', accept):
        parts = re.findall(r'(?:[^;\"]|\"(?:[^\"\\]|\\.)*\")+', match.group())
        if not parts:
            continue
        media = parts[0].strip().lower()
        weights = [part.partition('=')[2].strip() for part in parts[1:]
                   if part.partition('=')[0].strip().lower() == 'q']
        quality = 1.0
        if weights:
            quality = (float(weights[0]) if len(weights) == 1
                       and re.fullmatch(r'(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)', weights[0]) else 0.0)
        if media == 'application/x-ndjson':
            stream_quality = max(stream_quality, quality)
        elif media in {'application/json', 'application/*', '*/*'}:
            json_ranges.append(({'application/json': 2, 'application/*': 1, '*/*': 0}[media], quality))
    specificity, json_quality = max(json_ranges, default=(-1, 0.0))
    return stream_quality > 0 and (stream_quality > json_quality
                                  or (stream_quality == json_quality and specificity < 2))


@router.get("/tree", response_model=WorkspaceTreeResponse)
def get_project_workspace_tree(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    if _prefers_tree_stream(','.join(request.headers.getlist('accept'))):
        from app.workspace_tree_stream import tree_stream_response

        authority = _repository_authority(request, scope)
        return tree_stream_response(request, authority, lambda: _repository_authority(request, scope))
    return _read(request, scope, workspace_files.list_tree)


@router.get("/changes", response_model=WorkspaceChangesResponse)
def get_project_workspace_changes(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    return _read(request, scope, workspace_files.list_changes)


@router.get("/file", response_model=WorkspaceFileResponse)
def get_project_workspace_file(
    request: Request,
    path: str = "",
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    return _read(request, scope, workspace_files.read_file, path)


@router.get("/diff", response_model=WorkspaceDiffResponse)
def get_project_workspace_diff(
    request: Request,
    path: str = "",
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    return _read(request, scope, workspace_files.read_diff, path)


@router.get("/capabilities", response_model=WorkspaceCapabilitiesResponse)
def get_project_workspace_capabilities(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    try:
        mutation = _mutation_service(request).capabilities(authority)
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, {"mutation": mutation})


@router.post(
    "/file",
    response_model=WorkspaceMutationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_project_workspace_file(
    body: WorkspaceCreateRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        repository_attachment_public_id=body.repository_attachment_public_id,
    )
    try:
        payload = _mutation_service(request).create_file(
            authority,
            parent=body.parent,
            name=body.name,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.put("/file", response_model=WorkspaceMutationResponse)
def save_project_workspace_file(
    body: WorkspaceSaveRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        repository_attachment_public_id=body.repository_attachment_public_id,
    )
    try:
        payload = _mutation_service(request).save_file(
            authority,
            path=body.path,
            content=body.content,
            expected_revision=body.expected_revision,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.post(
    "/directory",
    response_model=WorkspaceMutationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_project_workspace_directory(
    body: WorkspaceCreateRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        repository_attachment_public_id=body.repository_attachment_public_id,
    )
    try:
        payload = _mutation_service(request).create_directory(
            authority,
            parent=body.parent,
            name=body.name,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.post(
    "/import",
    response_model=WorkspaceMutationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_project_workspace_file(
    request: Request,
    parent: str = Query(default=""),
    name: str = Query(...),
    repository_public_id: str = Query(...),
    repository_attachment_public_id: str = Query(...),
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    if request.headers.get("content-type", "").strip().casefold() != "application/octet-stream":
        raise HTTPException(
            status_code=415,
            detail={
                "code": "workspace_import_content_type",
                "message": "Add Files requires an application/octet-stream body.",
            },
        )
    raw_length = request.headers.get("content-length")
    declared_size: int | None = None
    if raw_length is not None:
        try:
            declared_size = int(raw_length)
        except ValueError as error:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "workspace_import_failed",
                    "message": "The import content length is invalid.",
                },
            ) from error
        if declared_size < 0:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "workspace_import_failed",
                    "message": "The import content length is invalid.",
                },
            )
        if declared_size > MAX_IMPORT_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "workspace_import_too_large",
                    "message": "The imported file is too large.",
                },
            )

    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=repository_public_id,
        repository_attachment_public_id=repository_attachment_public_id,
    )
    try:
        transaction = await asyncio.to_thread(
            _mutation_service(request).begin_import,
            authority,
            parent=parent,
            name=name,
            declared_size=declared_size,
        )
        try:
            async for chunk in request.stream():
                if chunk:
                    await asyncio.to_thread(transaction.write, chunk)
            payload = await asyncio.to_thread(transaction.commit)
        except (ClientDisconnect, asyncio.CancelledError):
            await asyncio.to_thread(transaction.abort)
            raise
        except BaseException:
            await asyncio.to_thread(transaction.abort)
            raise
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.get(
    "/recovery/{recovery_id}",
    response_model=WorkspaceMutationResponse,
)
def inspect_project_workspace_recovery(
    recovery_id: str,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    try:
        payload = _mutation_service(request).inspect_recovery(
            authority,
            recovery_id=recovery_id,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.post(
    "/recovery/{recovery_id}/restore",
    response_model=WorkspaceMutationResponse,
)
def restore_project_workspace_recovery(
    recovery_id: str,
    request: Request,
    repository_public_id: str = Query(...),
    repository_attachment_public_id: str = Query(...),
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=repository_public_id,
        repository_attachment_public_id=repository_attachment_public_id,
    )
    try:
        payload = _mutation_service(request).restore_recovery(
            authority,
            recovery_id=recovery_id,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.post(
    "/recovery/{recovery_id}/keep-current",
    response_model=WorkspaceMutationResponse,
)
def keep_current_project_workspace_recovery(
    recovery_id: str,
    body: WorkspaceKeepCurrentRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        repository_attachment_public_id=body.repository_attachment_public_id,
    )
    try:
        payload = _mutation_service(request).keep_current(
            authority,
            recovery_id=recovery_id,
            expected_current_revision=body.expected_current_revision,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)


@router.post(
    "/recovery/{recovery_id}/cleanup",
    response_model=WorkspaceMutationResponse,
)
def cleanup_project_workspace_recovery(
    recovery_id: str,
    body: WorkspaceCleanupRequest,
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    _local_runtime: None = Depends(require_local_project_workspace_runtime),
    scope: SessionScope = Depends(resolve_session_scope),
):
    authority = _repository_authority(request, scope)
    _assert_mutation_authority(
        authority,
        repository_public_id=body.repository_public_id,
        repository_attachment_public_id=body.repository_attachment_public_id,
    )
    try:
        payload = _mutation_service(request).cleanup_recovery(
            authority,
            recovery_id=recovery_id,
            expected_current_revision=body.expected_current_revision,
        )
    except WorkspaceMutationError as error:
        raise _domain_error(error) from error
    return _mutation_result(authority, payload)
