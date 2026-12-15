"""Home start route surface."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from app.auth.local_runtime import require_local_runtime_session
from app.auth.session_transport import session_token_from_request
from app.auth.tenancy import (
    ProjectContext,
    require_project_write_role,
    resolve_organization_context,
    resolve_project_context,
)
from app.agent_harnesses import (
    SERVER_OWNED_AGENT_HARNESS_IDS,
    agent_harness_definition,
    agent_harness_runtime,
    agent_harness_supports_endpoint,
)
from app.context import runtime_context
from app.host_folder_picker import (
    FolderPickCancelled,
    FolderPickUnavailable,
    pick_host_folder,
)
from app.pdo_repository import PdoRepositoryError, discover_agent_bundles
from app.project_lifecycle import (
    ProjectFolderLifecycleService,
    ProjectLifecycleError,
    reconcile_project_repository_agents,
)
from app.provider_resolution import ProviderResolutionError, resolve_persisted_agent_llm
from app.product_routes import organization_project_session_url
from app.schemas.runtime_invocations import (
    RoomInvocationRequest,
    RoomInvocationStopRequest,
)
from app.schemas.home_start import (
    BranchPage,
    ConversationCreateRequest,
    ConversationCreateResponse,
    ConversationPage,
    ConversationSummary,
    ConversationUpdateRequest,
    LocalFolderPickResponse,
    LocalRepositoryPage,
    LocalRepositoryRegisterRequest,
    LocalRepositorySummary,
    RepositoryPage,
    SuggestedTaskPage,
)
from app.stores.factory import create_home_start_store, create_repository_catalog_store
from app.stores.repository_catalog_db import (
    ConversationRuntimeActiveError,
    ProjectRepositoryConflictError,
    RepositoryAttachmentCommitError,
    SessionChatProjectOwnershipError,
)
from app.stores.session_chats_db import SessionChatError
from app.runtime.chat_scope import RuntimeChatScopeError, RuntimeRoomScope, delivery_chat_session_id
from app.session_scope import resolve_board_scope_for_user


router = APIRouter(tags=["home-start"])
_STORE_CACHE: tuple[tuple[Any, ...], Any] | None = None
_REPOSITORY_STORE_CACHE: tuple[tuple[Any, ...], Any] | None = None


class _RuntimeOwnershipUnconfirmed(RuntimeError):
    """A launched process could not be durably recorded or confirmed stopped."""


async def _load_invocation_options_off_loop(repository_root: str | Path) -> dict:
    from app.runtime_invocation import load_invocation_options

    return await run_in_threadpool(load_invocation_options, repository_root)


async def _load_room_invocation_options(
    request: Request,
    *,
    repository_root: str | Path,
    organization_id: str,
    organization_public_id: str,
    project_id: str,
    project_public_id: str,
    user_id: str,
) -> dict[str, Any]:
    from app.runtime_invocation import add_provider_chat_invocation_options

    options = await _load_invocation_options_off_loop(repository_root)
    bundles = await run_in_threadpool(
        discover_agent_bundles,
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        repair_index=False,
    )
    resolver = getattr(request.app.state, "provider_connection_resolver", None)
    reason_codes: dict[str, str | None] = {}
    for bundle in bundles:
        if (
            str(bundle.manifest.get("harness_id") or "")
            not in SERVER_OWNED_AGENT_HARNESS_IDS
        ):
            continue
        if resolver is None:
            reason_codes[bundle.agent_id] = "provider.resolver_unavailable"
            continue
        try:
            plan = resolve_persisted_agent_llm(
                resolver,
                organization_id=organization_id,
                user_id=user_id,
                project_id=project_id,
                manifest=bundle.manifest,
                purpose="agent.reconcile",
            )
        except ProviderResolutionError as exc:
            reason_codes[bundle.agent_id] = exc.code
        else:
            harness = agent_harness_definition(
                str(bundle.manifest.get("harness_id") or "")
            )
            if plan is None:
                reason_codes[bundle.agent_id] = "provider.binding_unavailable"
            elif plan.auth_kind not in harness.connection_kinds:
                reason_codes[bundle.agent_id] = "harness.connection_kind_incompatible"
            elif not agent_harness_supports_endpoint(
                harness.harness_id,
                plan.endpoint_profile_id,
            ):
                reason_codes[bundle.agent_id] = "harness.endpoint_incompatible"
            elif (
                harness.executable is not None
                and shutil.which(harness.executable) is None
            ):
                reason_codes[bundle.agent_id] = "harness.cli_not_found"
            else:
                reason_codes[bundle.agent_id] = None
    return add_provider_chat_invocation_options(
        options,
        bundles,
        binding_reason_codes=reason_codes,
        runtime_available=bool(
            getattr(request.app.state, "provider_chat_runtime_available", False)
        ),
    )


def _store():
    global _STORE_CACHE
    cfg = runtime_context.config or {}
    data_dir = Path(cfg.get("server", {}).get("data_dir", "./data"))
    database = cfg.get("database", {})
    key = (
        str(data_dir),
        str(database.get("mode", "file")),
        str(database.get("url", "")),
    )
    if _STORE_CACHE is None or _STORE_CACHE[0] != key:
        _STORE_CACHE = (
            key,
            create_home_start_store(cfg, str(data_dir / "home_start.json")),
        )
    return _STORE_CACHE[1]


def _repository_store(request: Request):
    configured = getattr(request.app.state, "repository_catalog_store", None)
    if configured is not None:
        return configured
    global _REPOSITORY_STORE_CACHE
    cfg = runtime_context.config or {}
    database = cfg.get("database", {})
    roots = tuple(cfg.get("home", {}).get("local_repository_roots", []))
    key = (
        str(database.get("mode", "")),
        str(database.get("url", "")),
        roots,
    )
    if _REPOSITORY_STORE_CACHE is None or _REPOSITORY_STORE_CACHE[0] != key:
        _REPOSITORY_STORE_CACHE = (key, create_repository_catalog_store(cfg))
    return _REPOSITORY_STORE_CACHE[1]


def _require_local_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="local repository control requires the loopback runtime",
        )


def _project_lifecycle_service(request: Request) -> ProjectFolderLifecycleService:
    agent_store = getattr(request.app.state, "agent_definition_store", None)
    if agent_store is None:
        raise HTTPException(
            status_code=503,
            detail="agent definition store is not configured",
        )
    return ProjectFolderLifecycleService(
        identity_store=_identity_store(request),
        repository_store=_repository_store(request),
        reconcile_agents=lambda **kwargs: reconcile_project_repository_agents(
            agent_store=agent_store,
            provider_connection_resolver=getattr(
                request.app.state,
                "provider_connection_resolver",
                None,
            ),
            **kwargs,
        ),
    )


def _identity_store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def _session_token(request: Request) -> str:
    return session_token_from_request(request)


def _runtime_invocation_store(request: Request):
    store = getattr(request.app.state, "runtime_invocation_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="runtime invocation store is not configured")
    return store


def _resolve_room_attachment(
    request: Request,
    *,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
):
    scope = resolve_board_scope_for_user(
        request,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        session_hash=session_hash,
    )
    try:
        attachment = _repository_store(request).resolve_attached_repository(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            chat_session_id=scope.chat_session_id,
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "room_or_attachment_not_found",
                "message": "The requested room has no available repository attachment.",
            },
        ) from exc
    return scope, attachment


def _invocation_failure(exc: Exception) -> HTTPException:
    from app.runtime_invocation import InvocationContractError

    if isinstance(exc, InvocationContractError):
        return HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        )
    return HTTPException(
        status_code=500,
        detail={
            "code": "launch_failed",
            "message": "The runtime could not be launched.",
        },
    )


def _select_invocation_option(
    options: dict[str, Any],
    *,
    actor_id: str,
    harness_profile_id: str,
    model_profile_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    actor = next(
        (item for item in options.get("actors", []) if str(item.get("actor_id") or "") == actor_id),
        None,
    )
    if actor is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "actor_not_available", "message": "Actor is not available."},
        )
    harness = next(
        (
            item
            for item in actor.get("harnesses", [])
            if str(item.get("harness_profile_id") or "") == harness_profile_id
        ),
        None,
    )
    if harness is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "harness_not_available", "message": "Harness is not available."},
        )
    if not harness.get("available"):
        raise HTTPException(
            status_code=409,
            detail={
                "code": str(harness.get("blocked_code") or "harness_not_available"),
                "message": str(harness.get("blocked_reason") or "Harness is not available."),
            },
        )
    models = harness.get("models") if isinstance(harness.get("models"), list) else []
    if not any(item.get("model_profile_id") == model_profile_id for item in models):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "native_model_profile_missing",
                "message": "The selected native model profile is unavailable.",
            },
        )
    return actor, harness


def _runtime_session_public(
    row: dict[str, Any],
    repository_public_id: str,
    *,
    registration_deadline_ms: int | None = None,
    room_scope: RuntimeRoomScope | None = None,
    organization_public_id: str | None = None,
    project_public_id: str | None = None,
) -> dict[str, Any]:
    result = {
        "runtime_session_id": row["public_id"],
        "repository_id": repository_public_id,
        "actor_id": row["actor_id"],
        "actor_slot": row.get("actor_slot"),
        "actor_role": row.get("actor_role"),
        "harness_profile_id": row["harness_profile_id"],
        "model_profile_id": row.get("model_profile_id"),
        "status": row["status"],
        "failure_code": row.get("failure_code"),
        "failure_detail": row.get("failure_detail"),
        "created_at": row.get("created_at"),
        "started_at": row.get("started_at"),
        "stopped_at": row.get("stopped_at"),
        "agent_public_id": None,
        "scope_kind": room_scope.scope_kind if room_scope else "legacy_unknown",
        "origin": _runtime_origin(room_scope, organization_public_id, project_public_id),
    }
    if (
        row.get("harness_profile_id") in SERVER_OWNED_AGENT_HARNESS_IDS
        and row.get("provider_id")
    ):
        result["active_runtime_binding"] = {
            "provider": row["provider_id"],
            "model": row.get("provider_model_id"),
            "variant_id": row.get("provider_variant_id"),
            "target_fingerprint": row.get("target_fingerprint"),
        }
    if registration_deadline_ms is not None:
        result["registration_deadline_ms"] = int(registration_deadline_ms)
    return result


def _runtime_origin(room_scope, organization_public_id, project_public_id):
    if room_scope is None:
        return None
    return {
        "organization_public_id": organization_public_id,
        "project_public_id": project_public_id,
        "session_hash": room_scope.session_hash,
        "chat_hash": room_scope.chat_hash,
    }


def _invocation_chat_scope(request, scope, chat_hash, *, require_open=True):
    store = getattr(request.app.state, "session_chat_store", None)
    if store is None:
        if chat_hash is not None:
            raise HTTPException(status_code=503, detail="session chat store is unavailable")
        return RuntimeRoomScope(str(scope.chat_session_id), None, str(scope.chat_session_id), scope.session_hash, None, None)
    try:
        result = store.read_runtime_chat_scope(
            organization_id=scope.organization_id, project_id=scope.project_id,
            parent_chat_session_id=scope.chat_session_id, chat_hash=chat_hash, require_open=require_open,
        )
    except RuntimeChatScopeError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": "Runtime chat mapping is invalid."}) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="runtime chat scope not found")
    return result


def _persisted_invocation_scope(request, scope, runtime):
    store = getattr(request.app.state, "session_chat_store", None)
    if store is None:
        if runtime.get("project_session_id") is not None or runtime.get("selected_chat_session_id") is not None:
            raise HTTPException(status_code=503, detail="session chat store is unavailable")
        return RuntimeRoomScope(str(scope.chat_session_id), None, str(scope.chat_session_id), scope.session_hash, None, None)
    try:
        return store.read_persisted_runtime_scope(runtime)
    except RuntimeChatScopeError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": "Runtime chat mapping is invalid."}) from exc


def _public_runtime(request, scope, row, repository_public_id, **kwargs):
    return _runtime_session_public(row, repository_public_id,
        room_scope=_persisted_invocation_scope(request, scope, row),
        organization_public_id=scope.organization_public_id,
        project_public_id=scope.project_public_id, **kwargs)


def _record_wrapper_pid_or_compensate(
    invocation_store: Any,
    *,
    runtime_session_id: str,
    wrapper_pid: int,
) -> dict[str, Any]:
    """Persist process ownership or stop the exact process that already started."""
    try:
        return invocation_store.record_wrapper_pid(runtime_session_id, wrapper_pid)
    except Exception:
        try:
            from app.launch.visible_agent_launcher import stop_governed_agent

            stop_governed_agent(runtime_session_id)
        except Exception as stop_error:
            raise _RuntimeOwnershipUnconfirmed(
                "Runtime PID persistence failed and process stop could not be confirmed."
            ) from stop_error
        raise


async def _start_server_owned_provider_chat(
    request: Request,
    *,
    scope: Any,
    attachment: dict[str, Any],
    actor: dict[str, Any],
    runtime: dict[str, Any],
) -> dict[str, Any]:
    """Resolve, bind, and register one in-process provider-backed room seat."""

    from app.launch.pdo_launcher import build_command

    harness_id = str(runtime.get("harness_profile_id") or "")
    if harness_id not in SERVER_OWNED_AGENT_HARNESS_IDS:
        raise RuntimeError("provider runtime harness is invalid")
    harness_definition = agent_harness_definition(harness_id)
    if harness_definition.executable is None:
        profile = build_command("agent.provider-runtime")
        if (
            profile.kind != "server-owned-provider"
            or profile.visible_terminal
            or profile.allow_browser_start
        ):
            raise RuntimeError("provider runtime launch profile is invalid")
    elif shutil.which(harness_definition.executable) is None:
        raise RuntimeError("provider harness executable is unavailable")
    bundles = await run_in_threadpool(
        discover_agent_bundles,
        attachment["repository_root"],
        organization_public_id=scope.organization_public_id,
        project_public_id=scope.project_public_id,
        repair_index=False,
    )
    matches = [
        bundle
        for bundle in bundles
        if bundle.agent_id == runtime["actor_id"]
        and str(bundle.manifest.get("harness_id") or "") == harness_id
    ]
    if len(matches) != 1:
        raise RuntimeError("provider agent authority is unavailable")
    resolver = getattr(request.app.state, "provider_connection_resolver", None)
    runner_factory = getattr(request.app.state, "provider_chat_runner_factory", None)
    if resolver is None or runner_factory is None:
        raise RuntimeError("provider runtime is unavailable")
    plan = resolve_persisted_agent_llm(
        resolver,
        organization_id=scope.organization_id,
        user_id=scope.user_id,
        project_id=scope.project_id,
        manifest=matches[0].manifest,
        purpose="agent.launch",
        session_public_id=runtime["public_id"],
    )
    if plan is None or plan.auth_kind not in {"api", "subscription_runtime"}:
        raise RuntimeError("provider runtime binding is unavailable")
    if plan.auth_kind not in harness_definition.connection_kinds:
        raise RuntimeError("provider harness connection kind is unavailable")
    if not agent_harness_supports_endpoint(harness_id, plan.endpoint_profile_id):
        raise RuntimeError("provider harness endpoint is unavailable")
    invocation_store = _runtime_invocation_store(request)
    runtime = invocation_store.mark_provider_launching(
        runtime["public_id"],
        actor_slot=actor.get("slot"),
        actor_role=actor.get("role"),
        connection_public_id=plan.connection_public_id,
        connection_version=plan.connection_version,
        catalog_composition_revision=plan.catalog_composition_revision,
        target_fingerprint=plan.target_fingerprint,
        provider_id=plan.target.provider_id,
        provider_model_id=plan.target.model_id,
        provider_variant_id=plan.target.variant_id,
        provider_adapter_id=plan.adapter_id,
        provider_adapter_hash=plan.adapter_hash,
        readiness_verification_public_id=plan.readiness_verification_public_id,
        provider_runtime_profile_id=plan.runtime_profile_id,
        provider_runtime_revision=plan.runtime_revision,
        provider_auth_kind=plan.auth_kind,
    )
    registry = getattr(request.app.state, "agent_room_hub", None)
    runtime_registry = runtime_context.registry
    if registry is None or runtime_registry is None:
        raise RuntimeError("provider room runtime is unavailable")
    actor_id = str(runtime["actor_id"])
    runtime_registry.seed(
        {
            actor_id: {
                "label": str(actor.get("label") or actor_id),
                "color": "#2563eb",
            }
        },
        governed=True,
    )
    registration = runtime_registry.register(
        actor_id,
        str(actor.get("label") or actor_id),
        singleton=True,
        kind="bridge",
        organization_id=str(runtime["organization_id"]),
        project_id=str(runtime["project_id"]),
        chat_session_id=str(runtime["chat_session_id"]),
        actor_id=actor_id,
        harness_profile_id=harness_id,
        model_profile_id=None,
        runtime_session_id=str(runtime["public_id"]),
        repository_public_id=str(attachment["repository_public_id"]),
        provider_base=agent_harness_runtime(harness_id)[0],
    )
    if registration is None:
        raise RuntimeError("provider room seat registration failed")
    instance_name = str(registration["name"])
    runtime_registry.set_socket_connected(
        instance_name,
        connected=True,
        organization_id=str(runtime["organization_id"]),
        runtime_session_id=str(runtime["public_id"]),
    )
    try:
        runtime = invocation_store.mark_server_owned_online(
            runtime["public_id"],
            runtime_instance_name=instance_name,
        )
        runner = runner_factory(runtime=runtime, attachment=attachment, board_scope=scope)
        await request.app.state.agent_room_hub.register_server_runtime(runtime, runner)
    except BaseException:
        runtime_registry.deregister(
            instance_name,
            organization_id=str(runtime["organization_id"]),
            runtime_session_id=str(runtime["public_id"]),
        )
        try:
            invocation_store.mark_process_exited(str(runtime["public_id"]), None)
        except (LookupError, ValueError):
            pass
        raise
    return runtime


async def _stop_server_owned_provider_chat(
    request: Request,
    runtime: dict[str, Any],
) -> bool:
    stopped = await request.app.state.agent_room_hub.stop_server_runtime(
        str(runtime["public_id"])
    )
    instance_name = str(runtime.get("runtime_instance_name") or runtime.get("actor_id") or "")
    if instance_name and runtime_context.registry is not None:
        runtime_context.registry.set_socket_connected(
            instance_name,
            connected=False,
            organization_id=str(runtime["organization_id"]),
            runtime_session_id=str(runtime["public_id"]),
        )
        runtime_context.registry.deregister(
            instance_name,
            organization_id=str(runtime["organization_id"]),
            runtime_session_id=str(runtime["public_id"]),
        )
    return stopped


def _release_finished_registration(runtime: dict[str, Any]) -> None:
    """A delayed process callback may only remove its own terminal runtime's seat."""
    if not _is_terminal_runtime_status(runtime.get("status", "")):
        return
    name = runtime.get("runtime_instance_name") or runtime.get("actor_id")
    organization_id = runtime.get("organization_id")
    runtime_id = runtime.get("public_id")
    registry = runtime_context.registry
    if registry is not None and name and organization_id and runtime_id:
        registry.deregister(
            str(name), organization_id=str(organization_id), runtime_session_id=str(runtime_id)
        )


def _expire_unregistered_runtime(
    invocation_store: Any,
    runtime_session_id: str,
) -> bool:
    """Claim a still-launching runtime and retain its lease until stop succeeds."""
    try:
        invocation_store.mark_registration_stopping(runtime_session_id)
    except (LookupError, ValueError):
        return False

    try:
        from app.launch.visible_agent_launcher import (
            RuntimeProcessUnownedError,
            stop_governed_agent,
        )

        stop_governed_agent(runtime_session_id)
    except RuntimeProcessUnownedError:
        invocation_store.mark_process_unowned(runtime_session_id)
    except Exception:
        try:
            invocation_store.mark_stop_failed(
                runtime_session_id,
                detail="Registration deadline expired; process stop could not be confirmed.",
            )
        except (LookupError, ValueError):
            # An exact process-exit callback can already have settled the row.
            pass
    else:
        _release_finished_registration(invocation_store.mark_stopped(runtime_session_id))
    return True


def _reconcile_runtime_process_exit(
    invocation_store: Any,
    runtime_session_id: str,
    returncode: int | None,
) -> bool:
    """Converge the durable row after the exact owned process terminates."""
    try:
        runtime = invocation_store.mark_process_exited(runtime_session_id, returncode)
    except (LookupError, ValueError):
        return False
    _release_finished_registration(runtime)
    _notify_file_tool_runtime(runtime_session_id, "runtime_exit")
    return True


def _notify_file_tool_runtime(runtime_session_id, action):
    from app.context import get_runtime_context
    service = getattr(get_runtime_context(), "file_tool_service", None)
    if service:
        service.runtime_ended(runtime_session_id, action)


def _mark_runtime_process_unowned(
    invocation_store: Any,
    runtime_session_id: str,
) -> dict[str, Any]:
    """Retain the durable actor lease without trusting a recovered PID."""
    return invocation_store.mark_process_unowned(runtime_session_id)


def _is_terminal_runtime_status(status: str) -> bool:
    return str(status) in {"failed", "stopped"}


def _identity_context(
    request: Request, *, organization_public_id: str | None = None,
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    store = _identity_store(request)
    session = store.validate_session(_session_token(request))
    if session is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    user = store.get_user(session["user_id"])
    if user is None or user.get("status") != "active":
        raise HTTPException(status_code=401, detail="invalid or expired session")
    if organization_public_id is not None:
        organization = resolve_organization_context(organization_public_id, request, session)
        return store, user, {"id": organization.organization_id, "public_id": organization.organization_public_id}
    workspace = store.active_organization_for_session(session, user_id=user["id"])
    if workspace is None:
        raise HTTPException(status_code=403, detail="no active workspace")
    return store, user, workspace


def _require_conversation_project_access(
    identity_store: Any,
    *,
    organization_id: str,
    user_id: str,
    session_hash: str,
) -> dict[str, Any]:
    chat_session = identity_store.get_chat_session_by_hash(
        organization_id=organization_id,
        session_hash=session_hash,
    )
    if chat_session is None or not chat_session.get("project_id"):
        raise HTTPException(status_code=404, detail="conversation not found")
    membership = identity_store.get_project_membership(
        organization_id=organization_id,
        project_id=chat_session["project_id"],
        user_id=user_id,
    )
    if membership is None or membership.get("status") != "active":
        raise HTTPException(status_code=404, detail="conversation not found")
    return chat_session


def _message_store(request: Request):
    from app import main as main_module

    message_store = main_module.store
    if message_store is None:
        raise HTTPException(status_code=503, detail="message store is not configured")
    return message_store


def _conversation_summary(
    *,
    identity_store,
    organization_id: str,
    session_hash: str,
    organization_public_id: str,
    chat_session: dict[str, Any],
    home_conversation: dict[str, Any] | None,
) -> dict[str, Any]:
    project = identity_store.get_project(
        organization_id=organization_id,
        project_id=chat_session.get("project_id"),
    )
    if project is None:
        raise RuntimeError("conversation has no active project")
    project_id = project["project_public_id"]
    title = str(chat_session.get("title") or "").strip()
    if not title and home_conversation is not None:
        title = str(home_conversation.get("title") or "").strip()
    if not title:
        title = "New Conversation"
    url = organization_project_session_url(
        session_hash,
        organization_public_id,
        project_id,
    )
    if home_conversation is not None:
        return {
            **home_conversation,
            "id": session_hash,
            "title": title,
            "project_id": project_id,
            "url": url,
        }
    return {
        "id": session_hash,
        "title": title,
        "project_id": project_id,
        "selected_repository": None,
        "selected_branch": None,
        "git_provider": None,
        "status": str(chat_session.get("status") or "ready"),
        "url": url,
        "created_at": str(chat_session.get("created_at") or ""),
        "updated_at": str(chat_session.get("updated_at") or ""),
    }


def _home_conversations_by_session_hash(
    organization_id: str,
    session_hashes: list[str],
) -> dict[str, dict[str, Any]]:
    store = _store()
    if hasattr(store, "get_conversations"):
        return store.get_conversations(organization_id, session_hashes)
    return {
        session_hash: conversation
        for session_hash in session_hashes
        if (conversation := store.get_conversation(organization_id, session_hash)) is not None
    }


@router.get(
    "/api/local-runtime/local-repositories",
    response_model=LocalRepositoryPage,
)
async def list_local_repositories(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    _require_local_runtime(request)
    _identity_store, _user, workspace = _identity_context(request)
    return _repository_store(request).list_local_repositories(workspace["id"])


@router.post(
    "/api/local-runtime/local-repositories",
    response_model=LocalRepositorySummary,
    status_code=201,
)
async def register_local_repository(
    request: Request,
    body: LocalRepositoryRegisterRequest,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    _require_local_runtime(request)
    _identity_store, user, workspace = _identity_context(request)
    try:
        return _repository_store(request).register_local_repository(
            workspace["id"],
            user["id"],
            body.path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/api/local-runtime/local-repositories/pick-folder",
    response_model=LocalFolderPickResponse,
)
async def pick_local_working_folder(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    """Open a host OS folder dialog and return the selected absolute path."""
    _require_local_runtime(request)
    _identity_context(request)
    try:
        path = await run_in_threadpool(
            pick_host_folder,
            title="Select or create a project folder",
        )
    except FolderPickCancelled:
        return LocalFolderPickResponse(path=None, cancelled=True)
    except FolderPickUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return LocalFolderPickResponse(path=path, cancelled=False)


@router.post(
    "/api/local-runtime/local-repositories/{repository_id}/conversations",
    response_model=ConversationCreateResponse,
)
async def create_local_repository_conversation(
    request: Request,
    repository_id: str,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    _require_local_runtime(request)
    identity_store, user, workspace = _identity_context(request)
    try:
        repository_path = _repository_store(request).get_available_local_repository_path(
            workspace["id"],
            repository_id,
        )
        if not repository_path:
            raise LookupError("local repository not found on this runtime host")
        lifecycle = _project_lifecycle_service(request)
        plan = lifecycle.plan(
            organization_id=workspace["id"],
            organization_public_id=workspace["public_id"],
            user_id=user["id"],
            local_path=repository_path,
        )
        execution = lifecycle.execute(
            organization_id=workspace["id"],
            organization_public_id=workspace["public_id"],
            user_id=user["id"],
            local_path=repository_path,
            name="General",
            description="",
            goals="",
            expected_operation=plan["operation"],
            plan_token=plan["plan_token"],
        )
        conversation = execution["conversation"]
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProjectLifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    except RepositoryAttachmentCommitError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "repository_attachment_commit_failed",
                "message": "The repository attachment was not committed. Retry the operation.",
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "conversation_id": conversation["id"],
        "status": conversation["status"],
        "url": conversation["url"],
        "conversation": conversation,
    }


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}"
    "/local-repositories/{repository_id}/conversations",
    response_model=ConversationCreateResponse,
)
async def attach_local_repository_to_project(
    request: Request,
    repository_id: str,
    recover_unavailable: bool = Query(default=False),
    ctx: ProjectContext = Depends(resolve_project_context),
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    _require_local_runtime(request)
    try:
        repository_path = _repository_store(request).get_available_local_repository_path(
            ctx.organization_id,
            repository_id,
        )
        if not repository_path:
            raise LookupError("local repository not found on this runtime host")
        project = _identity_store(request).get_project(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
        )
        if project is None:
            raise LookupError("project not found")
        lifecycle = _project_lifecycle_service(request)
        plan = lifecycle.plan(
            organization_id=ctx.organization_id,
            organization_public_id=ctx.organization_public_id,
            user_id=ctx.user_id,
            local_path=repository_path,
            expected_project_public_id=ctx.project_public_id,
        )
        if plan["operation"] == "reconnect" and not recover_unavailable:
            raise ProjectLifecycleError(
                "project_folder_reconnect_confirmation_required",
                "Confirm recovery before reconnecting an unavailable project folder.",
            )
        execution = lifecycle.execute(
            organization_id=ctx.organization_id,
            organization_public_id=ctx.organization_public_id,
            user_id=ctx.user_id,
            local_path=repository_path,
            name=project["name"],
            description=project["description"],
            goals=project["goals"],
            expected_operation=plan["operation"],
            expected_project_public_id=ctx.project_public_id,
            plan_token=plan["plan_token"],
        )
        conversation = execution["conversation"]
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except ProjectLifecycleError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    except RepositoryAttachmentCommitError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "repository_attachment_commit_failed",
                "message": "The repository attachment was not committed. Retry the operation.",
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "conversation_id": conversation["id"],
        "status": conversation["status"],
        "url": conversation["url"],
        "conversation": conversation,
    }


@router.get("/api/local-runtime/room-invocation-options")
async def get_room_invocation_options(
    request: Request,
    organization_public_id: str = Query(min_length=1),
    project_public_id: str = Query(min_length=1),
    session_hash: str = Query(min_length=1),
    chat_hash: str | None = Query(default=None, min_length=1, max_length=240),
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    """Return safe actor → harness → model options for one attached room."""
    _require_local_runtime(request)
    scope, attachment = _resolve_room_attachment(
        request,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        session_hash=session_hash,
    )
    room_scope = _invocation_chat_scope(request, scope, chat_hash)
    try:
        options = await _load_room_invocation_options(
            request,
            repository_root=attachment["repository_root"],
            organization_id=scope.organization_id,
            organization_public_id=scope.organization_public_id,
            project_id=scope.project_id,
            project_public_id=scope.project_public_id,
            user_id=scope.user_id,
        )
    except Exception as exc:
        raise _invocation_failure(exc) from exc
    sessions = _runtime_invocation_store(request).list_for_room(
        organization_id=scope.organization_id,
        project_id=scope.project_id,
        chat_session_id=scope.chat_session_id,
        repository_attachment_id=attachment["repository_attachment_id"],
    )
    # All harnesses remain main-only until versioned memory/runtime consumers
    # have their separate release. Main availability keeps its existing owner.
    for actor in options["actors"]:
        for harness in actor.get("harnesses", []):
            harness["selected_chat"] = {"supported": False, "memory_binding_version": None,
                "blocked_code": "runtime.selected_chat_unsupported"}
    return {
        "origin": _runtime_origin(room_scope, scope.organization_public_id, scope.project_public_id),
        "scope_kind": room_scope.scope_kind,
        "capabilities": {"runtime_room_scope_version": 2, "stable_live_ids_version": 0},
        "repository": {
            "id": attachment["repository_public_id"],
            "name": attachment["repository_name"],
            "continuity_status": options["continuity_status"],
        },
        "actors": options["actors"],
        "runtime_sessions": [
            _public_runtime(request, scope, row, attachment["repository_public_id"]) for row in sessions
            if delivery_chat_session_id(row) == room_scope.delivery_chat_session_id
        ],
    }


@router.post("/api/local-runtime/room-invocations", status_code=202)
async def create_room_invocation(
    request: Request,
    body: RoomInvocationRequest,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    """Persist and launch one exact repository actor runtime."""
    from app.launch.visible_agent_launcher import start_governed_agent
    from app.runtime_invocation import (
        resolve_adapter_launch_plan,
    )
    from app.stores.runtime_invocations_db import ActorRuntimeActiveError

    _require_local_runtime(request)
    scope, attachment = _resolve_room_attachment(
        request,
        organization_public_id=body.organization_public_id,
        project_public_id=body.project_public_id,
        session_hash=body.session_hash,
    )
    room_scope = _invocation_chat_scope(request, scope, body.chat_hash)
    if room_scope.is_main is False:
        raise HTTPException(status_code=409, detail={
            "code": "runtime.selected_chat_unsupported",
            "message": "This runtime supports the main chat only.",
        })
    try:
        options = await _load_room_invocation_options(
            request,
            repository_root=attachment["repository_root"],
            organization_id=scope.organization_id,
            organization_public_id=scope.organization_public_id,
            project_id=scope.project_id,
            project_public_id=scope.project_public_id,
            user_id=scope.user_id,
        )
    except Exception as exc:
        raise _invocation_failure(exc) from exc
    actor, selected_harness = _select_invocation_option(
        options,
        actor_id=body.actor_id,
        harness_profile_id=body.harness_profile_id,
        model_profile_id=body.model_profile_id,
    )
    server_owned_harness = bool(selected_harness.get("server_owned"))
    provider_base = (
        agent_harness_runtime(body.harness_profile_id)[0]
        if server_owned_harness
        else ("codex" if body.harness_profile_id == "codex" else "grok")
    )
    invocation_store = _runtime_invocation_store(request)
    try:
        runtime = invocation_store.create_resolving(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            repository_id=attachment["repository_id"],
            repository_attachment_id=attachment["repository_attachment_id"],
            chat_session_id=scope.chat_session_id,
            actor_id=body.actor_id,
            harness_profile_id=body.harness_profile_id,
            model_profile_id=body.model_profile_id,
            provider_base=provider_base,
            created_by_user_id=scope.user_id,
            project_session_id=room_scope.project_session_id,
            selected_chat_session_id=room_scope.delivery_chat_session_id if room_scope.project_session_id else None,
        )
    except RuntimeChatScopeError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": "Runtime chat mapping changed."}) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="runtime chat scope not found") from exc
    except ActorRuntimeActiveError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "actor_runtime_active",
                "message": "This actor already has an active runtime. Stop it before starting another.",
            },
        ) from exc

    runtime_session_id = runtime["public_id"]
    runtime_connection_token = str(runtime.pop("_connection_token"))
    try:
        if server_owned_harness:
            del runtime_connection_token
            runtime = await _start_server_owned_provider_chat(
                request,
                scope=scope,
                attachment=attachment,
                actor=actor,
                runtime=runtime,
            )
            return _public_runtime(request, scope, runtime, attachment["repository_public_id"])
        plan = resolve_adapter_launch_plan(
            attachment["repository_root"],
            repository_public_id=attachment["repository_public_id"],
            actor_id=body.actor_id,
            harness_profile_id=body.harness_profile_id,
            model_profile_id=body.model_profile_id,
            runtime_session_id=runtime_session_id,
            organization_public_id=scope.organization_public_id,
            project_public_id=scope.project_public_id,
            session_hash=scope.session_hash,
            memory_organization_id=str(runtime["organization_id"]),
            memory_project_id=str(runtime["project_id"]),
            memory_chat_id=str(runtime["chat_session_id"]),
        )
        # Publish the exact launch contract before process creation. The wrapper
        # can register immediately, so marking this afterward creates a real
        # resolving -> registration race.
        runtime = invocation_store.mark_launching(
            runtime_session_id,
            actor_slot=plan.actor_slot or actor.get("slot"),
            actor_role=plan.actor_role or actor.get("role"),
            provider_base=plan.provider_base,
            wrapper_pid=None,
        )
        launch_environment = dict(plan.environment)
        launch_environment["PDO_RUNTIME_CONNECTION_TOKEN"] = runtime_connection_token
        launch = start_governed_agent(
            provider_base=plan.provider_base,
            provider_executable=plan.provider_executable,
            project_dir=plan.project_dir,
            provider_args=plan.provider_args,
            adapter_env=launch_environment,
            organization_public_id=scope.organization_public_id,
            project_public_id=scope.project_public_id,
            session_hash=scope.session_hash,
            actor_id=plan.actor_id,
            harness_profile_id=plan.harness_profile_id,
            model_profile_id=plan.model_profile_id,
            runtime_session_id=runtime_session_id,
            repository_public_id=attachment["repository_public_id"],
            headless=body.headless,
            server_url=getattr(request.app.state, "agent_runtime_server_url", None),
            on_registration_deadline=lambda requested_runtime_id: _expire_unregistered_runtime(
                invocation_store,
                requested_runtime_id,
            ),
            on_exit=lambda requested_runtime_id, returncode: _reconcile_runtime_process_exit(
                invocation_store,
                requested_runtime_id,
                returncode,
            ),
        )
        runtime = _record_wrapper_pid_or_compensate(
            invocation_store,
            runtime_session_id=runtime_session_id,
            wrapper_pid=int(launch["pid"]),
        )
    except Exception as exc:
        failure = _invocation_failure(exc)
        try:
            if isinstance(exc, _RuntimeOwnershipUnconfirmed):
                invocation_store.mark_process_unowned(runtime_session_id)
            else:
                invocation_store.mark_failed(
                    runtime_session_id,
                    code=str(failure.detail.get("code") or "runtime_launch_failed"),
                    detail=str(failure.detail.get("message") or "Runtime launch failed."),
                )
        except Exception:
            pass
        raise failure from exc
    return _public_runtime(
        request, scope, runtime,
        attachment["repository_public_id"],
        registration_deadline_ms=int(launch["registration_deadline_ms"]),
    )


@router.post("/api/local-runtime/room-invocations/{runtime_session_id}/stop")
async def stop_room_invocation(
    request: Request,
    runtime_session_id: str,
    body: RoomInvocationStopRequest,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
):
    """Stop only a runtime owned by this exact room attachment."""
    from app.launch.visible_agent_launcher import (
        RuntimeProcessUnownedError,
        RuntimeStopError,
        stop_governed_agent,
    )

    _require_local_runtime(request)
    scope, attachment = _resolve_room_attachment(
        request,
        organization_public_id=body.organization_public_id,
        project_public_id=body.project_public_id,
        session_hash=body.session_hash,
    )
    invocation_store = _runtime_invocation_store(request)
    runtime = invocation_store.get_owned(
        runtime_session_id,
        organization_id=scope.organization_id,
        project_id=scope.project_id,
        repository_id=attachment["repository_id"],
        repository_attachment_id=attachment["repository_attachment_id"],
        chat_session_id=scope.chat_session_id,
    )
    if runtime is None:
        raise HTTPException(status_code=404, detail="runtime session not found")
    persisted_scope = _persisted_invocation_scope(request, scope, runtime)
    if body.chat_hash is not None and (persisted_scope is None or persisted_scope.chat_hash != body.chat_hash):
        raise HTTPException(status_code=404, detail="runtime session not found")
    if _is_terminal_runtime_status(runtime["status"]):
        _release_finished_registration(runtime)
        return _public_runtime(request, scope, runtime, attachment["repository_public_id"])
    try:
        invocation_store.mark_stopping(runtime_session_id)
        if runtime.get("provider_base") == "provider-runtime":
            if not await _stop_server_owned_provider_chat(request, runtime):
                raise RuntimeProcessUnownedError(
                    "server-owned provider runtime is not owned by this API process"
                )
        else:
            stop_governed_agent(runtime_session_id)
    except RuntimeProcessUnownedError as exc:
        _mark_runtime_process_unowned(invocation_store, runtime_session_id)
        raise HTTPException(
            status_code=409,
            detail={
                "code": "runtime_process_unowned",
                "message": "This API process no longer owns the runtime process handle.",
            },
        ) from exc
    except RuntimeStopError as exc:
        runtime = invocation_store.mark_stop_failed(
            runtime_session_id,
            detail="The runtime process tree could not be stopped.",
        )
        raise HTTPException(
            status_code=409,
            detail={"code": "stop_failed", "message": runtime["failure_detail"]},
        ) from exc
    runtime = invocation_store.mark_stopped(runtime_session_id)
    _release_finished_registration(runtime)
    await run_in_threadpool(_notify_file_tool_runtime, runtime_session_id, "stop")
    return _public_runtime(request, scope, runtime, attachment["repository_public_id"])


@router.get("/api/repositories", response_model=RepositoryPage)
async def list_repositories(
    request: Request,
    provider: str = Query(default="github", min_length=1),
):
    _identity_store, _user, workspace = _identity_context(request)
    return _store().list_repositories(workspace["id"], provider=provider)


@router.get("/api/repositories/search", response_model=RepositoryPage)
async def search_repositories(
    request: Request,
    query: str = Query(default=""),
    provider: str = Query(default="github", min_length=1),
):
    _identity_store, _user, workspace = _identity_context(request)
    return _store().list_repositories(workspace["id"], query=query, provider=provider)


@router.get("/api/git/repositories/search", response_model=RepositoryPage)
async def search_git_repositories(
    request: Request,
    provider: str = Query(min_length=1),
    query: str = Query(default=""),
    page_id: str | None = Query(default=None),
    limit: int = Query(default=30, gt=0, le=100),
    installation_id: str | None = Query(default=None),
):
    _identity_store, _user, workspace = _identity_context(request)
    del page_id, limit, installation_id
    return _store().list_repositories(workspace["id"], query=query, provider=provider)


@router.get("/api/repositories/{repository:path}/branches", response_model=BranchPage)
async def list_repository_branches(
    request: Request,
    repository: str,
    provider: str = Query(default="github", min_length=1),
):
    _identity_store, _user, workspace = _identity_context(request)
    return _store().list_branches(workspace["id"], repository, provider=provider)


@router.get("/api/git/branches/search", response_model=BranchPage)
async def search_git_branches(
    request: Request,
    provider: str = Query(min_length=1),
    repository: str = Query(min_length=1),
    query: str = Query(default=""),
    page_id: str | None = Query(default=None),
    limit: int = Query(default=30, gt=0, le=100),
):
    _identity_store, _user, workspace = _identity_context(request)
    del page_id, limit
    page = _store().list_branches(workspace["id"], repository, provider=provider)
    if query:
        needle = query.strip().lower()
        page["items"] = [
            item for item in page["items"] if needle in str(item.get("name", "")).lower()
        ]
    return page


@router.get("/api/conversations/recent", response_model=ConversationPage)
async def list_recent_conversations(
    request: Request,
    limit: int = Query(default=10, gt=0, le=50),
    archived: bool = Query(default=False),
    page_id: str | None = Query(default=None),
):
    identity_store, user, workspace = _identity_context(request)
    page = identity_store.list_recent_chat_sessions(
        organization_id=workspace["id"],
        user_id=user["id"],
        limit=limit,
        archived=archived,
        page_id=page_id,
    )
    session_hashes = [str(chat_session["session_hash"]) for chat_session in page["items"]]
    home_conversations = _home_conversations_by_session_hash(
        workspace["id"],
        session_hashes,
    )
    items = [
        _conversation_summary(
            identity_store=identity_store,
            organization_id=workspace["id"],
            session_hash=str(chat_session["session_hash"]),
            organization_public_id=workspace["public_id"],
            chat_session=chat_session,
            home_conversation=home_conversations.get(str(chat_session["session_hash"])),
        )
        for chat_session in page["items"]
    ]
    return {"items": items, "next_page_id": page["next_page_id"]}


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/recent",
    response_model=ConversationPage,
)
async def list_project_recent_conversations(
    request: Request,
    limit: int = Query(default=10, gt=0, le=50),
    archived: bool = Query(default=False),
    page_id: str | None = Query(default=None),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    identity_store = request.app.state.identity_store
    page = identity_store.list_recent_chat_sessions(
        organization_id=ctx.organization_id,
        user_id=ctx.user_id,
        project_id=ctx.project_id,
        limit=limit,
        archived=archived,
        page_id=page_id,
    )
    session_hashes = [str(chat_session["session_hash"]) for chat_session in page["items"]]
    home_conversations = _home_conversations_by_session_hash(
        ctx.organization_id,
        session_hashes,
    )
    items = [
        _conversation_summary(
            identity_store=identity_store,
            organization_id=ctx.organization_id,
            session_hash=str(chat_session["session_hash"]),
            organization_public_id=ctx.organization_public_id,
            chat_session=chat_session,
            home_conversation=home_conversations.get(str(chat_session["session_hash"])),
        )
        for chat_session in page["items"]
    ]
    return {"items": items, "next_page_id": page["next_page_id"]}


@router.get("/api/conversations/{session_hash}", response_model=ConversationSummary)
async def get_conversation(request: Request, session_hash: str):
    identity_store, user, workspace = _identity_context(request)
    chat_session = _require_conversation_project_access(
        identity_store,
        organization_id=workspace["id"],
        user_id=user["id"],
        session_hash=session_hash,
    )
    home_conversation = _store().get_conversation(workspace["id"], session_hash)
    return _conversation_summary(
        identity_store=identity_store,
        organization_id=workspace["id"],
        session_hash=session_hash,
        organization_public_id=workspace["public_id"],
        chat_session=chat_session,
        home_conversation=home_conversation,
    )


def _require_conversation_in_project_context(
    identity_store,
    *,
    ctx: ProjectContext,
    session_hash: str,
) -> dict[str, Any]:
    chat_session = identity_store.get_chat_session_by_hash(
        organization_id=ctx.organization_id,
        session_hash=session_hash,
    )
    if chat_session is None or chat_session.get("project_id") != ctx.project_id:
        raise HTTPException(status_code=404, detail="not found")
    return chat_session


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}",
    response_model=ConversationSummary,
)
async def get_project_conversation(
    request: Request,
    session_hash: str,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    identity_store = request.app.state.identity_store
    chat_session = _require_conversation_in_project_context(
        identity_store,
        ctx=ctx,
        session_hash=session_hash,
    )
    home_conversation = _store().get_conversation(ctx.organization_id, session_hash)
    return _conversation_summary(
        identity_store=identity_store,
        organization_id=ctx.organization_id,
        session_hash=session_hash,
        organization_public_id=ctx.organization_public_id,
        chat_session=chat_session,
        home_conversation=home_conversation,
    )


async def _update_conversation_for_scope(
    request: Request,
    *,
    session_hash: str,
    body: ConversationUpdateRequest,
    identity_store,
    user_id: str,
    organization_id: str,
    organization_public_id: str,
    source_project_id: str | None,
):
    if source_project_id is None:
        chat_session = _require_conversation_project_access(
            identity_store,
            organization_id=organization_id,
            user_id=user_id,
            session_hash=session_hash,
        )
    else:
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=organization_id,
            session_hash=session_hash,
        )
        if chat_session is None or chat_session.get("project_id") != source_project_id:
            raise HTTPException(status_code=404, detail="not found")
    source_membership = identity_store.get_project_membership(
        organization_id=organization_id,
        project_id=chat_session["project_id"],
        user_id=user_id,
    )
    if source_membership is None or source_membership.get("status") != "active":
        raise HTTPException(status_code=404, detail="not found")
    require_project_write_role(request, source_membership.get("role") or "")
    if "project_id" in body.model_fields_set:
        if body.project_id is None:
            raise HTTPException(
                status_code=422,
                detail="A project is required to move a conversation",
            )
        else:
            project = identity_store.get_project_by_public_id(
                organization_id=organization_id,
                project_public_id=body.project_id,
            )
            if project is None:
                raise HTTPException(status_code=404, detail="not found")
            membership = identity_store.get_project_membership(
                organization_id=organization_id,
                project_id=project["id"],
                user_id=user_id,
            )
            if membership is None or membership.get("status") != "active":
                raise HTTPException(status_code=404, detail="not found")
            require_project_write_role(request, membership.get("role") or "")
        try:
            moved = _repository_store(request).move_conversation_to_project(
                organization_id=organization_id,
                organization_public_id=organization_public_id,
                session_hash=session_hash,
                user_id=user_id,
                project_id=project["id"],
                project_public_id=project["project_public_id"],
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="not found") from exc
        except ConversationRuntimeActiveError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conversation_runtime_active",
                    "message": "Stop the active agent runtime before moving this conversation.",
                },
            ) from exc
        except SessionChatProjectOwnershipError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "session_chat_project_owned",
                    "message": str(exc),
                },
            ) from exc
        except ProjectRepositoryConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "project_repository_conflict",
                    "message": str(exc),
                },
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not moved:
            raise HTTPException(status_code=404, detail="conversation not found")
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=organization_id,
            session_hash=session_hash,
        )
        if chat_session is None:
            raise HTTPException(status_code=404, detail="conversation not found")
    if body.archived is not None or body.title is not None:
        session_chat_store = getattr(request.app.state, "session_chat_store", None)
        chat_project_id = chat_session["project_id"]
        chat_session = None
        try:
            if session_chat_store is not None:
                chat_session = session_chat_store.update_chat_session_metadata(
                    organization_id=organization_id, project_id=chat_project_id,
                    chat_session_hash=session_hash, title=body.title, archived=body.archived,
                )
            if chat_session is None:
                chat_session = identity_store.update_chat_session_metadata_for_member(
                    organization_id=organization_id, project_id=chat_project_id,
                    user_id=user_id, session_hash=session_hash, title=body.title, archived=body.archived,
                )
        except (SessionChatError, RuntimeChatScopeError) as exc:
            status = 409 if exc.code in {
                "last_open_chat_required", "open_chat_limit", "chat.runtime_active", "runtime.chat_mapping_invalid",
            } else 422
            raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)}) from exc
        if chat_session is None:
            raise HTTPException(status_code=404, detail="not found")
    elif chat_session is None:
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=organization_id,
            session_hash=session_hash,
        )
        if chat_session is None:
            raise HTTPException(status_code=404, detail="conversation not found")
    home_conversation = _store().get_conversation(organization_id, session_hash)
    return _conversation_summary(
        identity_store=identity_store,
        organization_id=organization_id,
        session_hash=session_hash,
        organization_public_id=organization_public_id,
        chat_session=chat_session,
        home_conversation=home_conversation,
    )


@router.patch("/api/conversations/{session_hash}", response_model=ConversationSummary)
async def update_conversation(
    request: Request,
    session_hash: str,
    body: ConversationUpdateRequest,
):
    identity_store, user, workspace = _identity_context(request)
    return await _update_conversation_for_scope(
        request,
        session_hash=session_hash,
        body=body,
        identity_store=identity_store,
        user_id=user["id"],
        organization_id=workspace["id"],
        organization_public_id=workspace["public_id"],
        source_project_id=None,
    )


@router.patch(
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}",
    response_model=ConversationSummary,
)
async def update_project_conversation(
    request: Request,
    session_hash: str,
    body: ConversationUpdateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    return await _update_conversation_for_scope(
        request,
        session_hash=session_hash,
        body=body,
        identity_store=request.app.state.identity_store,
        user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        organization_public_id=ctx.organization_public_id,
        source_project_id=ctx.project_id,
    )


@router.post("/api/conversations", response_model=ConversationCreateResponse)
async def create_conversation(request: Request, body: ConversationCreateRequest):
    if body.require_project_binding and (
        not body.organization_public_id or not body.project_id or body.repository is not None
    ):
        raise HTTPException(
            status_code=422,
            detail="A bound room requires an organization and project and uses their existing folder",
        )
    identity_store, user, workspace = _identity_context(request, organization_public_id=body.organization_public_id)
    if body.project_id is None:
        raise HTTPException(
            status_code=422,
            detail="A project is required to create a conversation",
        )
    project = identity_store.get_project_by_public_id(
        organization_id=workspace["id"],
        project_public_id=body.project_id,
    )
    if project is None:
        raise HTTPException(status_code=404, detail="not found")
    membership = identity_store.get_project_membership(
        organization_id=workspace["id"],
        project_id=project["id"],
        user_id=user["id"],
    )
    if membership is None or membership["status"] != "active":
        raise HTTPException(status_code=404, detail="not found")

    repository = body.repository.model_dump(by_alias=True) if body.repository is not None else None
    if repository is None:
        try:
            conversation = _repository_store(request).create_bound_project_conversation(
                organization_id=workspace["id"],
                organization_public_id=workspace["public_id"],
                user_id=user["id"],
                project_id=project["id"],
                project_public_id=project["project_public_id"],
                require_existing_binding=body.require_project_binding,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="not found") from exc
        except PdoRepositoryError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": exc.code, "message": exc.detail},
            ) from exc
        except RepositoryAttachmentCommitError as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "repository_attachment_commit_failed",
                    "message": "The repository attachment was not committed. Retry the operation.",
                },
            ) from exc
        except ValueError as exc:
            if body.require_project_binding:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "pdo_repository_unavailable",
                        "message": "This project's folder is unavailable. Ask a platform operator to locate it.",
                    },
                ) from exc
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if conversation is None and body.require_project_binding:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "pdo_repository_not_attached",
                    "message": "This project needs an attached folder before you can start a chat.",
                },
            )
        if conversation is not None:
            return {
                "conversation_id": conversation["id"],
                "status": conversation["status"],
                "url": conversation["url"],
                "conversation": conversation,
            }

    try:
        conversation = _store().create_conversation(
            identity_store=identity_store,
            message_store=_message_store(request),
            organization_id=workspace["id"],
            organization_public_id=workspace["public_id"],
            user_id=user["id"],
            repository=repository,
            initial_message=body.initial_message,
            project_id=project["id"],
            suggested_task=body.suggested_task,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "conversation_id": conversation["id"],
        "status": conversation["status"],
        "url": conversation["url"],
        "conversation": conversation,
    }


@router.get("/api/suggested-tasks", response_model=SuggestedTaskPage)
async def list_suggested_tasks(request: Request):
    _identity_context(request)
    return _store().list_suggested_tasks()
