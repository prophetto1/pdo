"""Workspace Knowledge Base routes."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.auth.tenancy import (
    OrganizationContext,
    ProjectContext,
    resolve_organization_context,
    resolve_project_context,
)
from app.stores.knowledge_bases_db import SqlAlchemyKnowledgeBaseStore


router = APIRouter(tags=["knowledge-base"])


class KnowledgeBaseCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)


class KnowledgeBaseDocumentCreateRequest(BaseModel):
    asset_id: str = Field(min_length=1, max_length=80)
    title: str | None = Field(default=None, max_length=255)


class KnowledgeEntryCreateRequest(BaseModel):
    kind: Literal["folder", "entry"] = "entry"
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(default="", max_length=200_000)
    slug: str | None = Field(default=None, max_length=160)
    parent_path: str = Field(default="", max_length=1024)
    visibility: Literal["private", "organization"] = "private"


class KnowledgeEntryUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    content: str | None = Field(default=None, max_length=200_000)
    slug: str | None = Field(default=None, max_length=160)
    parent_path: str | None = Field(default=None, max_length=1024)
    status: Literal["active", "archived"] | None = None
    visibility: Literal["private", "organization"] | None = None


def _knowledge_base_store(request: Request) -> SqlAlchemyKnowledgeBaseStore:
    store = getattr(request.app.state, "knowledge_base_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="knowledge base store is not configured")
    return store


@router.get("/api/o/{organization_public_id}/knowledge-bases")
def list_knowledge_bases(
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, list[dict[str, Any]]]:
    return {
        "items": _knowledge_base_store(request).list_knowledge_bases(
            organization_id=ctx.organization_id,
        )
    }


@router.post("/api/o/{organization_public_id}/knowledge-bases", status_code=status.HTTP_201_CREATED)
def create_knowledge_base(
    payload: KnowledgeBaseCreateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    try:
        return _knowledge_base_store(request).create_knowledge_base(
            organization_id=ctx.organization_id,
            created_by_user_id=ctx.user_id,
            name=payload.name,
            description=payload.description,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/o/{organization_public_id}/knowledge-bases/{knowledge_base_id}")
def get_knowledge_base_detail(
    knowledge_base_id: str,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    detail = _knowledge_base_store(request).get_knowledge_base_detail(
        organization_id=ctx.organization_id,
        knowledge_base_id=knowledge_base_id,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return detail


@router.post(
    "/api/o/{organization_public_id}/knowledge-bases/{knowledge_base_id}/documents",
    status_code=status.HTTP_201_CREATED,
)
def add_knowledge_base_document(
    knowledge_base_id: str,
    payload: KnowledgeBaseDocumentCreateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    try:
        document = _knowledge_base_store(request).add_knowledge_base_document(
            organization_id=ctx.organization_id,
            knowledge_base_id=knowledge_base_id,
            asset_id=payload.asset_id,
            created_by_user_id=ctx.user_id,
            title=payload.title,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if document is None:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return document


PROJECT_KB_PREFIX = (
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases"
)


@router.get(PROJECT_KB_PREFIX)
def list_project_knowledge_bases(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
    search: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    return {
        "items": _knowledge_base_store(request).list_knowledge_bases(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            include_organization_wide=True,
            search=search,
        )
    }


@router.post(PROJECT_KB_PREFIX, status_code=status.HTTP_201_CREATED)
def create_project_knowledge_base(
    payload: KnowledgeBaseCreateRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        return _knowledge_base_store(request).create_knowledge_base(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            created_by_user_id=ctx.user_id,
            name=payload.name,
            description=payload.description,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}")
def get_project_knowledge_base_detail(
    knowledge_base_id: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    detail = _knowledge_base_store(request).get_knowledge_base_detail(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        knowledge_base_id=knowledge_base_id,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return detail


@router.post(
    f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}/documents",
    status_code=status.HTTP_201_CREATED,
)
def add_project_knowledge_base_document(
    knowledge_base_id: str,
    payload: KnowledgeBaseDocumentCreateRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        document = _knowledge_base_store(request).add_knowledge_base_document(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            knowledge_base_id=knowledge_base_id,
            asset_id=payload.asset_id,
            created_by_user_id=ctx.user_id,
            title=payload.title,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if document is None:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return document


@router.get(f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}/entries")
def list_project_knowledge_entries(
    knowledge_base_id: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
    parent_path: str | None = None,
    kind: Literal["folder", "entry"] | None = None,
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    try:
        items = _knowledge_base_store(request).list_knowledge_entries(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            knowledge_base_id=knowledge_base_id,
            parent_path=parent_path,
            kind=kind,
            search=search,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if items is None:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return {"items": items, "limit": limit, "offset": offset}


@router.post(
    f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}/entries",
    status_code=status.HTTP_201_CREATED,
)
def create_project_knowledge_entry(
    knowledge_base_id: str,
    payload: KnowledgeEntryCreateRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        entry = _knowledge_base_store(request).create_knowledge_entry(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            knowledge_base_id=knowledge_base_id,
            created_by_user_id=ctx.user_id,
            kind=payload.kind,
            title=payload.title,
            content=payload.content,
            slug=payload.slug,
            parent_path=payload.parent_path,
            visibility=payload.visibility,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return entry


@router.get(f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}/entries/{{entry_id}}")
def get_project_knowledge_entry(
    knowledge_base_id: str,
    entry_id: uuid.UUID,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    entry = _knowledge_base_store(request).get_knowledge_entry(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        knowledge_base_id=knowledge_base_id,
        entry_id=entry_id,
    )
    if entry is None:
        raise HTTPException(status_code=404, detail="knowledge entry not found")
    return entry


@router.patch(f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}/entries/{{entry_id}}")
def update_project_knowledge_entry(
    knowledge_base_id: str,
    entry_id: uuid.UUID,
    payload: KnowledgeEntryUpdateRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        entry = _knowledge_base_store(request).update_knowledge_entry(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            knowledge_base_id=knowledge_base_id,
            entry_id=entry_id,
            updates=payload.model_dump(exclude_unset=True),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail="knowledge entry not found")
    return entry


@router.delete(f"{PROJECT_KB_PREFIX}/{{knowledge_base_id}}/entries/{{entry_id}}")
def delete_project_knowledge_entry(
    knowledge_base_id: str,
    entry_id: uuid.UUID,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        deleted = _knowledge_base_store(request).delete_knowledge_entry(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            knowledge_base_id=knowledge_base_id,
            entry_id=entry_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="knowledge entry not found")
    return {"id": str(entry_id), "deleted": True}
