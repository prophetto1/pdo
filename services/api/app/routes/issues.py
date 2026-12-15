"""Project-scoped issue board and issue routes.

The route surface is adapted from OpenAgents' issue router at
https://github.com/openagents-org/openagents/tree/4d8890c382ae0951ee29090ace8d292232099a3c
(Apache-2.0), with PDO's project context, PostgreSQL store, and ownership rules.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.schemas.issues import (
    ProjectIssueBoardCreateRequest,
    ProjectIssueBoardUpdateRequest,
    ProjectIssueCommentCreateRequest,
    ProjectIssueCreateRequest,
    ProjectIssueUpdateRequest,
    IssueStatus,
)
from app.stores.issues_db import SqlAlchemyIssueStore


router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/issues",
    tags=["project-issues"],
)


def _issue_store(request: Request) -> SqlAlchemyIssueStore:
    store = getattr(request.app.state, "issue_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Issue store is not configured",
        )
    return store


def _normalize_value(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _validate_assignee(
    request: Request,
    ctx: ProjectContext,
    assignee_user_id: str | None,
) -> str | None:
    normalized = _normalize_value(assignee_user_id)
    if normalized is None:
        return None
    try:
        uuid.UUID(normalized)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="assignee_user_id must be a UUID",
        ) from exc
    identity_store = request.app.state.identity_store
    membership = identity_store.get_project_membership(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        user_id=normalized,
    )
    if membership is None or membership.get("status") != "active":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="assignee_user_id must be an active project member",
        )
    return normalized


def _bad_request(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("")
def list_issues(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
    status_filter: IssueStatus | None = Query(default=None, alias="status"),
    assignee_user_id: str | None = None,
    board_id: str | None = None,
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    store = _issue_store(request)
    try:
        items = store.list_issues(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            status=status_filter,
            assignee_user_id=_normalize_value(assignee_user_id),
            board_id=_normalize_value(board_id),
            search=search,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"items": items, "limit": limit, "offset": offset}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_issue(
    request: Request,
    payload: ProjectIssueCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    assignee = _validate_assignee(request, ctx, payload.assignee_user_id)
    try:
        return store.create_issue(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            created_by_user_id=ctx.user_id,
            title=payload.title,
            description=payload.description,
            status=payload.status,
            assignee_user_id=assignee,
            due_date=payload.due_date,
            board_id=_normalize_value(payload.board_id),
            labels=payload.labels,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc


@router.get("/boards")
def list_boards(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    return {
        "items": store.list_boards(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
        )
    }


@router.post("/boards", status_code=status.HTTP_201_CREATED)
def create_board(
    request: Request,
    payload: ProjectIssueBoardCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    try:
        return store.create_board(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            created_by_user_id=ctx.user_id,
            name=payload.name,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc


@router.patch("/boards/{board_id}")
def rename_board(
    request: Request,
    board_id: uuid.UUID,
    payload: ProjectIssueBoardUpdateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    try:
        board = store.rename_board(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            board_id=board_id,
            name=payload.name,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if board is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    return board


@router.delete("/boards/{board_id}")
def delete_board(
    request: Request,
    board_id: uuid.UUID,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    if not store.delete_board(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        board_id=board_id,
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    return {"id": str(board_id), "deleted": True}


@router.get("/{issue_id}")
def get_issue(
    request: Request,
    issue_id: uuid.UUID,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    issue = store.get_issue(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        issue_id=issue_id,
    )
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    return issue


@router.patch("/{issue_id}")
def update_issue(
    request: Request,
    issue_id: uuid.UUID,
    payload: ProjectIssueUpdateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    updates = payload.model_dump(exclude_unset=True)
    if "assignee_user_id" in updates:
        updates["assignee_user_id"] = _validate_assignee(
            request,
            ctx,
            updates["assignee_user_id"],
        )
    if "board_id" in updates:
        updates["board_id"] = _normalize_value(updates["board_id"])
    try:
        issue = store.update_issue(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            issue_id=issue_id,
            updates=updates,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if issue is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    return issue


@router.post("/{issue_id}/comments", status_code=status.HTTP_201_CREATED)
def create_comment(
    request: Request,
    issue_id: uuid.UUID,
    payload: ProjectIssueCommentCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    store = _issue_store(request)
    try:
        comment = store.add_comment(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            issue_id=issue_id,
            author_user_id=ctx.user_id,
            content=payload.content,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if comment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")
    return comment
