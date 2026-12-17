"""Hosted named agents in an authorized project. No operator, device or local repository dependency."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.agent_builds import AgentBuild, AgentBuildList, AgentBuildReceipt, BuildError, CreateAgentBuild, EditAgentBuild
from app.auth.tenancy import ProjectContext, resolve_project_context
from app.object_storage import object_storage_for_request
from app.stores.agent_builds_db import AgentBuildStore


class BuildDetail(BaseModel):
    code: str
    message: str
    current_revision: UUID | None = None


class BuildProblem(BaseModel):
    detail: BuildDetail


_ERRORS = {
    "sign_in_required": (401, "Sign in to view project agents."),
    "forbidden": (403, "You cannot change agents in this project."),
    "not_found": (404, "The project or agent is unavailable."),
    "invalid": (422, "Check the agent name, handle, role and setup."),
    "setup_changed": (409, "The setup changed. Choose an available project setup again."),
    "stale": (409, "Someone saved a newer revision. Review it before editing again."),
    "handle_taken": (409, "This handle is taken. Choose another handle."),
    "operation_reused": (409, "This save request already belongs to another change."),
    "conflict": (409, "The project changed. Check the roster and try again."),
    "storage_unavailable": (503, "Cloud storage is unavailable. Please retry."),
    "setup_writes_paused": (503, "Saving agents with a confirmed setup is temporarily paused. Please retry."),
    "invalid_build": (503, "The saved definition could not be verified. No unverified version was opened."),
    "unavailable": (503, "The database could not confirm this request. Please retry."),
}
_HEADERS = {"Cache-Control": "private, no-store"}


class BuildRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def respond(request: Request) -> Response:
            revision = None
            try:
                result = await handle(request)
                result.headers.update(_HEADERS)
                return result
            except RequestValidationError:
                code = "invalid"
            except HTTPException as error:
                code = {401: "sign_in_required", 403: "forbidden", 404: "not_found"}.get(error.status_code)
                if not code:
                    raise
            except BuildError as error:
                code, revision = error.code, error.revision
            except SQLAlchemyError:
                code = "unavailable"
            status, message = _ERRORS[code]
            body = BuildProblem(detail=BuildDetail(code="agent_build." + code, message=message,
                                                    current_revision=revision))
            return JSONResponse(body.model_dump(mode="json"), status_code=status, headers=_HEADERS)

        return respond


router = APIRouter(tags=["agent-builds"], route_class=BuildRoute, responses={
    status: {"model": BuildProblem} for status in (401, 403, 404, 409, 422, 503)
})
_ROOT = "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions"
_LIST = _ROOT + "/builds"
_DETAIL = _ROOT + "/{agent_public_id}/build"


def _store(request: Request) -> AgentBuildStore:
    return request.app.state.agent_build_store


@router.get(_LIST, response_model=AgentBuildList)
def list_builds(ctx: ProjectContext = Depends(resolve_project_context),
                store: AgentBuildStore = Depends(_store)) -> AgentBuildList:
    return store.list_builds(ctx)


@router.post(_LIST, response_model=AgentBuildReceipt, status_code=201)
def create_build(request: Request, change: CreateAgentBuild, ctx: ProjectContext = Depends(resolve_project_context),
                 store: AgentBuildStore = Depends(_store)) -> AgentBuildReceipt:
    return store.save(ctx, change, lambda: object_storage_for_request(request))


@router.get(_DETAIL, response_model=AgentBuild)
def read_build(request: Request, agent_public_id: str, ctx: ProjectContext = Depends(resolve_project_context),
               store: AgentBuildStore = Depends(_store)) -> AgentBuild:
    return store.read(ctx, agent_public_id, lambda: object_storage_for_request(request))


@router.put(_DETAIL, response_model=AgentBuildReceipt)
def edit_build(request: Request, agent_public_id: str, change: EditAgentBuild,
               ctx: ProjectContext = Depends(resolve_project_context),
               store: AgentBuildStore = Depends(_store)) -> AgentBuildReceipt:
    return store.save(ctx, change.root, lambda: object_storage_for_request(request), agent_public_id)
