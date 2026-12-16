"""Session-protected catalog configuration. No host calls or credential access."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.auth.tenancy import (
    OrganizationContext, ProjectContext, resolve_organization_context, resolve_project_context,
)
from app.harness_catalog import (
    CatalogChange, CatalogConflict, CatalogDenied, CatalogInvalidModel, CatalogItem, CatalogStorageUnavailable,
    HarnessCatalog, ProjectCatalogChange, ProjectRuntimeSetupSave, RuntimeSetupSave, find_option,
)
from app.object_storage import object_storage_for_request
from app.provider_catalog import CatalogTargetNotFoundError
from app.stores.harness_catalog_db import HarnessCatalogStore


class CatalogError(BaseModel):
    code: str
    message: str


class CatalogProblem(BaseModel):
    detail: CatalogError


_PROBLEMS = {
    401: ("sign_in_required", "Sign in to view this catalog."),
    403: ("forbidden", "You cannot make this change. Check your access and refresh."),
    404: ("not_found", "This catalog or setup is unavailable."),
    409: ("conflict", "The catalog changed. Refresh and try again."),
    422: ("invalid_change", "Check the requested setup and version."),
    503: ("unavailable", "Could not confirm this setup. Please retry."),
}


class CatalogRoute(APIRoute):
    """Use the same envelope for dependency, validation and version failures."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def respond(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError:
                status_code = 422
            except (CatalogStorageUnavailable, SQLAlchemyError):
                status_code = 503
            except HTTPException as error:
                if error.status_code not in _PROBLEMS:
                    raise
                status_code = error.status_code
            code, message = _PROBLEMS[status_code]
            problem = CatalogProblem(detail=CatalogError(code="harness_catalog." + code, message=message))
            return JSONResponse(problem.model_dump(), status_code=status_code,
                                headers={"Cache-Control": "private, no-store"})

        return respond


def _store(request: Request, response: Response) -> HarnessCatalogStore:
    response.headers["Cache-Control"] = "private, no-store"
    return request.app.state.harness_catalog_store


router = APIRouter(tags=["harness-catalog"], route_class=CatalogRoute, responses={
    401: {"model": CatalogProblem}, 403: {"model": CatalogProblem}, 404: {"model": CatalogProblem},
    422: {"model": CatalogProblem},
})
_ORG = "/api/o/{organization_public_id}/harness-catalog"
_PROJECT = "/api/o/{organization_public_id}/projects/{project_public_id}/harness-catalog"
_ITEM = "/{harness_id}/{provider_key}"
_ERRORS = {409: {"model": CatalogProblem}}
_SETUP_ERRORS = {**_ERRORS, 503: {"model": CatalogProblem}}


def _change(store: HarnessCatalogStore, ctx: OrganizationContext | ProjectContext,
            harness_id: str, provider_key: str, change: CatalogChange) -> CatalogItem:
    option = find_option(harness_id, provider_key)
    if option is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        return store.change(ctx, option, change)
    except CatalogDenied:
        raise HTTPException(status.HTTP_403_FORBIDDEN) from None
    except CatalogConflict:
        raise HTTPException(status.HTTP_409_CONFLICT) from None


@router.get(_ORG, response_model=HarnessCatalog)
def organization_harness_catalog(
    ctx: OrganizationContext = Depends(resolve_organization_context),
    store: HarnessCatalogStore = Depends(_store),
) -> HarnessCatalog:
    return store.read(ctx)


@router.put(_ORG + _ITEM, response_model=CatalogItem, responses=_ERRORS)
def change_organization_offer(
    harness_id: str, provider_key: str, change: CatalogChange,
    ctx: OrganizationContext = Depends(resolve_organization_context),
    store: HarnessCatalogStore = Depends(_store),
) -> CatalogItem:
    return _change(store, ctx, harness_id, provider_key, change)


@router.get(_PROJECT, response_model=HarnessCatalog)
def project_harness_catalog(
    ctx: ProjectContext = Depends(resolve_project_context),
    store: HarnessCatalogStore = Depends(_store),
) -> HarnessCatalog:
    return store.read(ctx)


@router.put(_PROJECT + _ITEM, response_model=CatalogItem, responses=_ERRORS)
def change_project_selection(
    harness_id: str, provider_key: str, change: ProjectCatalogChange,
    ctx: ProjectContext = Depends(resolve_project_context),
    store: HarnessCatalogStore = Depends(_store),
) -> CatalogItem:
    return _change(store, ctx, harness_id, provider_key, change)


def _confirm(request: Request, store: HarnessCatalogStore, ctx: OrganizationContext | ProjectContext,
             harness_id: str, provider_key: str, change: RuntimeSetupSave) -> CatalogItem:
    option = find_option(harness_id, provider_key)
    if option is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    def validate_model(provider: str, model: str) -> bool:
        try:
            entry = request.app.state.provider_catalog_service.get_llm_model(provider, model)
        except CatalogTargetNotFoundError:
            return False
        return entry.status in {"active", "preview"}

    try:
        return store.confirm(ctx, option, change, lambda: object_storage_for_request(request), validate_model)
    except CatalogDenied:
        raise HTTPException(status.HTTP_403_FORBIDDEN) from None
    except CatalogConflict:
        raise HTTPException(status.HTTP_409_CONFLICT) from None
    except CatalogInvalidModel:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT) from None


@router.put(_ORG + _ITEM + "/setup", response_model=CatalogItem, responses=_SETUP_ERRORS)
def save_organization_setup(
    request: Request, harness_id: str, provider_key: str, change: RuntimeSetupSave,
    ctx: OrganizationContext = Depends(resolve_organization_context),
    store: HarnessCatalogStore = Depends(_store),
) -> CatalogItem:
    return _confirm(request, store, ctx, harness_id, provider_key, change)


@router.put(_PROJECT + _ITEM + "/setup", response_model=CatalogItem, responses=_SETUP_ERRORS)
def confirm_project_setup(
    request: Request, harness_id: str, provider_key: str, change: ProjectRuntimeSetupSave,
    ctx: ProjectContext = Depends(resolve_project_context),
    store: HarnessCatalogStore = Depends(_store),
) -> CatalogItem:
    return _confirm(request, store, ctx, harness_id, provider_key, change)
