"""Project-scoped routine routes."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status

from app.auth.session_transport import verify_csrf
from app.auth.tenancy import ProjectContext, resolve_project_context
from app.product_routes import organization_project_session_url
from app.routine_schedule import RoutineScheduleError, normalize_schedule
from app.routine_observability import record_run_outcome, routine_span
from app.routine_runner import RoutineRunner
from app.schemas.routines import (
    ProjectRoutineCreateRequest,
    ProjectRoutineDecisionRequest,
    ProjectRoutineUpdateRequest,
)
from app.stores.agent_definitions_db import SqlAlchemyAgentDefinitionStore
from app.stores.repository_catalog_db import SqlAlchemyRepositoryCatalogStore
from app.stores.routines_db import (
    DEFAULT_ROUTINE_STATUSES,
    ROUTINE_STATUSES,
    RoutineCancellationBusy,
    SqlAlchemyRoutineStore,
)
from app.stores.runtime_protocol_db import RuntimeProtocolError, SqlAlchemyRuntimeProtocolStore


router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/routines",
    tags=["project-routines"],
)
log = logging.getLogger(__name__)


def _routine_store(request: Request) -> SqlAlchemyRoutineStore:
    store = getattr(request.app.state, "routine_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "routine.store_unavailable", "message": "Routine store is not configured."},
        )
    return store


def _agent_store(request: Request) -> SqlAlchemyAgentDefinitionStore:
    store = getattr(request.app.state, "agent_definition_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "routine.agent_store_unavailable", "message": "Agent store is not configured."},
        )
    return store


def _repository_store(request: Request) -> SqlAlchemyRepositoryCatalogStore:
    store = getattr(request.app.state, "repository_catalog_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "routine.repository_store_unavailable", "message": "Repository store is not configured."},
        )
    return store


def _runner(request: Request) -> RoutineRunner:
    runner = getattr(request.app.state, "routine_runner", None)
    if runner is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "routine.runner_unavailable", "message": "Routine runner is not configured."},
        )
    return runner


def _detail(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def _require_routine_id(routine_id: str) -> str:
    try:
        return str(uuid.UUID(str(routine_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found") from exc


def _require_editor(ctx: ProjectContext) -> None:
    if ctx.project_membership_role == "viewer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_detail("routine.forbidden", "Project editor access is required."),
        )


def _resolve_agent(request: Request, ctx: ProjectContext, public_id: str) -> dict[str, Any]:
    agent = _agent_store(request).get_by_public_id(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        public_id=public_id,
    )
    if agent is None or agent.get("lifecycle_state") != "published":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_detail("routine.agent_unavailable", "The project agent is not published."),
        )
    return agent


def _resolve_room(
    request: Request,
    ctx: ProjectContext,
    target_chat_session_id: str | None,
) -> dict[str, Any]:
    try:
        room = _repository_store(request).resolve_project_room(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            chat_session_id=target_chat_session_id,
        )
    except ValueError:
        room = None
    if room is None:
        code = "routine.target_room_unavailable" if target_chat_session_id else "routine.target_room_required"
        message = (
            "The requested project room is unavailable."
            if target_chat_session_id
            else "This project has no active room with a repository attachment."
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_detail(code, message))
    return room


def _schedule(value: Any) -> dict[str, Any]:
    try:
        return normalize_schedule(value.model_dump() if hasattr(value, "model_dump") else value)
    except RoutineScheduleError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_detail(exc.code, "The routine schedule is invalid."),
        ) from exc


def _room_payload(ctx: ProjectContext, record: dict[str, Any]) -> dict[str, Any] | None:
    session_hash = record.get("target_session_hash")
    if not session_hash:
        return None
    return {
        "session_hash": session_hash,
        "title": record.get("target_room_title"),
        "url": organization_project_session_url(
            session_hash,
            ctx.organization_public_id,
            ctx.project_public_id,
        ),
    }


def _primary_room_payload(request: Request, ctx: ProjectContext) -> dict[str, Any] | None:
    room = _repository_store(request).resolve_project_room(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
    )
    if room is None:
        return None
    return _room_payload(
        ctx,
        {
            "target_session_hash": room["session_hash"],
            "target_room_title": room["title"],
        },
    )


def _public_routine(ctx: ProjectContext, routine: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": routine["id"],
        "name": routine["name"],
        "instructions": routine["instructions"],
        "agent": routine["agent"],
        "target_room": _room_payload(ctx, routine),
        "schedule": routine["schedule"],
        "status": routine["status"],
        "next_run_at": routine["next_run_at"],
        "last_run_at": routine["last_run_at"],
        "last_error": routine["last_error"],
        "created_at": routine["created_at"],
        "updated_at": routine["updated_at"],
    }


def _public_run(ctx: ProjectContext, run: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": run["id"],
        "status": run["status"],
        "waiting_reason": run["waiting_reason"],
        "trigger": run["trigger"],
        "error_code": run["error_code"],
        "error": run["error"],
        "scheduled_for": run["scheduled_for"],
        "created_at": run["created_at"],
        "dispatched_at": run["dispatched_at"],
        "delivered_at": run["delivered_at"],
        "completed_at": run["completed_at"],
        "expires_at": run["expires_at"],
        "target_room": _room_payload(ctx, run),
        "delivery_id": run["delivery_id"],
    }


@router.get("")
def list_routines(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
    status_filter: str | None = Query(default=None, alias="status"),
) -> dict[str, Any]:
    if status_filter is None:
        statuses = DEFAULT_ROUTINE_STATUSES
    elif status_filter == "all":
        statuses = ROUTINE_STATUSES
    elif status_filter in ROUTINE_STATUSES:
        statuses = (status_filter,)
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_detail("routine.status_invalid", "status must be active, paused, cancelled, or all."),
        )
    rows = _routine_store(request).list_for_project(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        statuses=statuses,
    )
    return {
        "items": [_public_routine(ctx, row) for row in rows],
        "primary_room": _primary_room_payload(request, ctx),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_routine(
    request: Request,
    body: ProjectRoutineCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    _require_editor(ctx)
    name = body.name.strip()
    instructions = body.instructions.strip()
    if not name or not instructions:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_detail("routine.content_required", "A routine name and instructions are required."),
        )
    agent = _resolve_agent(request, ctx, body.agent_public_id)
    schedule = _schedule(body.schedule)
    room = _resolve_room(request, ctx, body.target_chat_session_id)
    try:
        routine = _routine_store(request).create(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            target_chat_session_id=room["chat_session_id"],
            agent_definition=agent,
            name=name,
            instructions=instructions,
            schedule=schedule,
            created_by_user_id=ctx.user_id,
            runtime_dispatch_mode=body.runtime_dispatch_mode,
            team_id=body.team_id,
            phases=body.phases,
            overlap_policy=body.overlap_policy,
            completion_rule=body.completion_rule,
        )
    except ValueError as exc:
        code = str(exc)
        if code in {
            "routine.cloud_dispatch_disabled",
            "routine.workspace_unapproved",
            "routine.dispatch_mode_invalid",
            "routine.flow_invalid",
            "routine.team_required",
            "routine.team_invalid",
            "routine.cloud_inbox_requires_flow",
        }:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT if code not in {
                    "routine.flow_invalid",
                    "routine.team_required",
                    "routine.team_invalid",
                    "routine.cloud_inbox_requires_flow",
                } else status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_detail(code, "The routine dispatch or flow contract is not available."),
            ) from exc
        raise
    log.info(
        "routine.created routine_id=%s organization_id=%s project_id=%s agent_public_id=%s schedule_kind=%s target_chat_session_id=%s",
        routine["id"],
        ctx.organization_id,
        ctx.project_id,
        agent["public_id"],
        schedule["kind"],
        room["chat_session_id"],
    )
    return _public_routine(ctx, routine)


@router.get("/{routine_id}")
def get_routine(
    request: Request,
    routine_id: str,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    routine_id = _require_routine_id(routine_id)
    routine = _routine_store(request).get(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        routine_id=routine_id,
    )
    if routine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found")
    result = _public_routine(ctx, routine)
    result["recent_runs"] = [
        _public_run(ctx, run)
        for run in _routine_store(request).list_runs(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            routine_id=routine_id,
            limit=20,
        )
    ]
    return result


@router.patch("/{routine_id}")
def update_routine(
    request: Request,
    routine_id: str,
    body: ProjectRoutineUpdateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    _require_editor(ctx)
    routine_id = _require_routine_id(routine_id)
    store = _routine_store(request)
    current = store.get(organization_id=ctx.organization_id, project_id=ctx.project_id, routine_id=routine_id)
    if current is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found")
    if current["status"] == "cancelled":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_detail("routine.cancelled", "A cancelled routine cannot be edited."),
        )
    fields: dict[str, Any] = {}
    provided = body.model_dump(exclude_unset=True)
    if "name" in provided:
        if provided["name"] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_detail("routine.content_required", "A routine name is required."),
            )
        fields["name"] = str(provided["name"]).strip()
    if "instructions" in provided:
        if provided["instructions"] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_detail("routine.content_required", "Routine instructions are required."),
            )
        fields["instructions"] = str(provided["instructions"]).strip()
    if ("name" in provided and not fields.get("name")) or (
        "instructions" in provided and not fields.get("instructions")
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_detail("routine.content_required", "A routine name and instructions are required."),
        )
    if "agent_public_id" in provided:
        if provided["agent_public_id"] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_detail("routine.agent_required", "An owner agent is required."),
            )
        fields["agent_definition"] = _resolve_agent(request, ctx, provided["agent_public_id"])
    if "target_chat_session_id" in provided and provided["target_chat_session_id"] is not None:
        fields["target_chat_session_id"] = _resolve_room(
            request, ctx, provided["target_chat_session_id"]
        )["chat_session_id"]
    if "schedule" in provided and provided["schedule"] is not None:
        fields["schedule"] = _schedule(body.schedule)
    if "status" in provided:
        if provided["status"] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_detail("routine.status_invalid", "A routine status is required."),
            )
        fields["status"] = provided["status"]
    if "runtime_dispatch_mode" in provided and provided["runtime_dispatch_mode"] is not None:
        fields["runtime_dispatch_mode"] = provided["runtime_dispatch_mode"]
    if "phases" in provided and provided["phases"] is not None:
        fields["phases"] = provided["phases"]
    if "team_id" in provided and provided["team_id"] is not None:
        fields["team_id"] = provided["team_id"]
    if "overlap_policy" in provided and provided["overlap_policy"] is not None:
        fields["overlap_policy"] = provided["overlap_policy"]
    if "completion_rule" in provided and provided["completion_rule"] is not None:
        fields["completion_rule"] = provided["completion_rule"]
    if not fields:
        return _public_routine(ctx, current)
    try:
        updated = store.update(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            routine_id=routine_id,
            fields=fields,
        )
    except ValueError as exc:
        if str(exc) == "routine.cancelled":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_detail("routine.cancelled", "A cancelled routine cannot be edited."),
            ) from exc
        if str(exc) in {
            "routine.cloud_dispatch_disabled",
            "routine.workspace_unapproved",
            "routine.dispatch_mode_invalid",
        }:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_detail(str(exc), "The routine dispatch or workspace contract is not available."),
            ) from exc
        if str(exc) in {
            "routine.team_required",
            "routine.team_invalid",
            "routine.flow_invalid",
            "routine.cloud_inbox_requires_flow",
        }:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_detail(str(exc), "The routine team or flow contract is invalid."),
            ) from exc
        raise
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found")
    log.info(
        "routine.updated routine_id=%s organization_id=%s project_id=%s fields_changed=%s status=%s",
        updated["id"],
        ctx.organization_id,
        ctx.project_id,
        ",".join(sorted(fields)),
        updated["status"],
    )
    return _public_routine(ctx, updated)


@router.delete("/{routine_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_routine(
    request: Request,
    routine_id: str,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> Response:
    _require_editor(ctx)
    routine_id = _require_routine_id(routine_id)
    try:
        cancelled = _routine_store(request).cancel(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            routine_id=routine_id,
            cancelled_by_user_id=ctx.user_id,
        )
    except RoutineCancellationBusy as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_detail("routine.cancel_busy", "The routine is updating. Try cancelling again."),
        ) from exc
    if not cancelled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found")
    log.info(
        "routine.cancelled routine_id=%s organization_id=%s project_id=%s",
        routine_id,
        ctx.organization_id,
        ctx.project_id,
    )
    record_run_outcome(status="cancelled", trigger="cancel")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{routine_id}/run", status_code=status.HTTP_202_ACCEPTED)
def run_routine_now(
    request: Request,
    routine_id: str,
    ctx: ProjectContext = Depends(resolve_project_context),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    _require_editor(ctx)
    routine_id = _require_routine_id(routine_id)
    store = _routine_store(request)
    routine = store.get(organization_id=ctx.organization_id, project_id=ctx.project_id, routine_id=routine_id)
    if routine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found")
    raw_key = str(idempotency_key or "").strip()
    if len(raw_key) > 80:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_detail("routine.idempotency_key_invalid", "Idempotency-Key must be at most 80 characters."),
        )
    key = raw_key or uuid.uuid4().hex
    run = store.create_manual_run(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        routine_id=routine_id,
        request_key=key,
    )
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_detail("routine.cancelled", "A cancelled routine cannot run."),
        )
    if not run.get("replayed"):
        with routine_span(
            "routine.run.dispatch",
            run_id=str(run["id"]),
            routine_id=routine_id,
            trigger=str(run.get("trigger") or "manual"),
        ):
            _runner(request).dispatch_run(routine=routine, run=run)
    # Dispatch can race with cancellation. The receipt is the saved run and room.
    saved_run = store.get_run(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        routine_id=routine_id,
        run_id=run["id"],
    )
    if saved_run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine run not found")
    return _public_run(ctx, saved_run)


@router.get("/{routine_id}/runs")
def list_routine_runs(
    request: Request,
    routine_id: str,
    ctx: ProjectContext = Depends(resolve_project_context),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, list[dict[str, Any]]]:
    routine_id = _require_routine_id(routine_id)
    store = _routine_store(request)
    routine = store.get(organization_id=ctx.organization_id, project_id=ctx.project_id, routine_id=routine_id)
    if routine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine not found")
    rows = store.list_runs(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        routine_id=routine_id,
        limit=limit,
    )
    return {"items": [_public_run(ctx, run) for run in rows]}


def _runtime_protocol_store(request: Request) -> SqlAlchemyRuntimeProtocolStore:
    store = getattr(request.app.state, "runtime_protocol_store", None)
    if isinstance(store, SqlAlchemyRuntimeProtocolStore):
        return store
    routine_store = _routine_store(request)
    store = SqlAlchemyRuntimeProtocolStore(routine_store._engine)
    request.app.state.runtime_protocol_store = store
    return store


@router.post("/{routine_id}/runs/{run_id}/decisions", status_code=status.HTTP_201_CREATED)
def record_routine_run_decision(
    request: Request,
    routine_id: str,
    run_id: str,
    body: ProjectRoutineDecisionRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    _require_editor(ctx)
    verify_csrf(request)
    routine_id = _require_routine_id(routine_id)
    try:
        run_uuid = str(uuid.UUID(str(run_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine run not found") from exc
    try:
        return _runtime_protocol_store(request).record_decision(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            routine_id=routine_id,
            run_id=run_uuid,
            actor_kind="human",
            actor_user_id=ctx.user_id,
            actor_id=ctx.user_id,
            actor_role=ctx.project_membership_role,
            outcome=body.outcome,
            basis_refs=body.basis_refs,
            supersedes_id=body.supersedes_id,
        )
    except RuntimeProtocolError as exc:
        if exc.code == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Routine run not found") from exc
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
