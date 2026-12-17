"""noname â€” FastAPI web UI + agent auto-trigger."""

import asyncio
import json
import re as _re
import sys
import threading
import uuid
import logging
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File
from fastapi.requests import Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from app.schemas.chat_submissions import (
    CAPABILITY_SCHEMA, RECEIPT_SCHEMA, SUBMISSION_SCHEMA, MessageSubmission,
    MessageSubmissionStatusRequest, SubmissionOrigin, SubmissionScope,
    SubmissionError, SubmissionCommitUnknown, normalize_submission,
)
from app.runtime.routing import HumanRoutingSnapshot, has_human_mention
from app.auth.tenancy import PROJECT_WRITE_ROLES
from app.group_chat import ParticipantsRequest, person_key, person_label
from app.runtime.queue_delivery_recovery import QueueDeliveryRecovery
from app.runtime.chat_scope import RuntimeChatScopeError

from app.stores.factory import (
    create_image_dock_store,
    create_identity_store,
    create_issue_store,
    create_knowledge_base_store,
    create_local_runtime_binding_store,
    create_repository_catalog_store,
    create_library_store,
    create_platform_voice_config_store,
    create_routine_store,
    create_settings_store,
    create_skill_store,
    create_visual_manifest_store,
    create_voice_profile_store,
    create_voice_session_store,
    create_job_store,
    create_locked_store,
    create_message_store,
    create_model_provider_store,
    create_provider_action_store,
    create_provider_connection_store,
    create_provider_target_policy_store,
    create_provider_verification_store,
    create_rule_store,
    create_summary_store,
    create_schedule_store,
    create_session_chat_store,
    create_session_store,
    create_hat_store,
    create_agent_queue_store,
    create_agent_definition_store,
    create_agent_build_store,
    create_harness_catalog_store,
    create_runtime_state_store,
    create_runtime_invocation_store,
    create_service_role_assignment_store,
)
from app.auth.deps import current_session
from app.stores.messages_db import add_scoped_timeline_message
from app.stores.summaries import SummaryStore
from app.stores.jobs import JobVersionConflict
from app.stores.schedules import ScheduleStore, parse_schedule_spec
from app.runtime.routing import Router
from app.runtime.agents import AgentTrigger, RUNTIME_SOCKET_PRESENCE_TIMEOUT
from app.runtime.registry import RuntimeRegistry
from app.runtime.agent_room_socket import AgentRoomSocketHub
from app.runtime.subscription_process import (
    RoutedProviderExecutionService,
    SubscriptionProviderActionRunner,
    SubscriptionRuntimeScope,
    SubscriptionRuntimeSupervisor,
)
from app.repository_watch import RepositoryWatchService, RepositoryWatchSubscription
from app.project_workspace_authority import (
    ProjectWorkspaceAuthorityError,
    resolve_project_workspace_authority,
)
from app.image_dock import ImageDockService
from app.image_watch import ImageWatchService
from app.stores.sessions import SessionStore, validate_session_template
from app.runtime.session_engine import SessionEngine
from app.provider_actions import (
    ProviderConnectionActionService,
    ProviderTargetVerificationActionRunner,
    TargetProbeRequest,
    TargetProbeResult,
)
from app.provider_catalog import (
    CatalogAdapterSelectionError,
    ProviderCatalogService,
    select_catalog_adapter,
)
from app.provider_connections import ProviderConnectionService
from app.provider_credentials import (
    CredentialConfigurationError,
    CredentialCrypto,
    CredentialKeyring,
)
from app.provider_runtime import (
    ProviderRuntimeConfigurationError,
    create_node_provider_execution_service,
)
from app.provider_resolution import ProviderConnectionResolver, policy_revision
from app.provider_target_policies import ProviderTargetPolicyService
from app.provider_verification import (
    ProviderReadiness,
    ProviderVerificationService,
    ReadinessContext,
)
from app.voice_verification import VoiceVerificationProducer
from app.voice_profiles import (
    VoiceProfileError,
    VoiceProfileService,
    build_voice_role_snapshot_loader,
    build_attended_voice_profile_verifier,
    prepare_voice_profile_authority,
)
from app.schemas.provider_catalog import (
    ReasoningBudgetVariant,
    ReasoningEffortVariant,
    ReasoningToggleVariant,
)
from app.schemas.provider_connections import LlmTarget, target_fingerprint
from app.service_roles import (
    ConnectionEligibility,
    RoleTargetFacts,
    ServiceRoleAssignmentService,
    ServiceRoleRegistry,
)
from app.subscription_runtimes import SubscriptionRuntimeRegistry
from app.routes.platform import router as platform_router
from app.routes.terminal import TerminalApiState, create_terminal_router
from app.events import JsonlEventStream, RUNTIME_EVENT_SCHEMA_VERSION
from app.routes.agent_runtime import create_agent_runtime_router
from app.routes.agent_definitions import router as agent_definitions_router
from app.routes.agent_builds import router as agent_builds_router
from app.routes.harness_catalog import router as harness_catalog_router
from app.routes.project_customizations import router as project_customizations_router
from app.routes.project_workspace import project_router as project_workspace_project_router
from app.routes.project_workspace import router as project_workspace_router
from app.routes.image_dock import router as image_dock_router
from app.routes.session_chats import router as session_chats_router
from app.routes.launchers import router as launcher_control_router
from app.routes.home_start import router as home_start_router
from app.routes.local_environment import router as local_environment_router
from app.routes.local_runtimes import router as local_runtimes_router
from app.routes.knowledge_bases import router as knowledge_bases_router
from app.routes.issues import router as issues_router
from app.routes.tasker_authorization import router as tasker_authorization_router
from app.stores.tasker_authority import SqlAlchemyTaskerAuthorityStore
from app.routes.library import router as library_router
from app.routes.skills import router as skills_router
from app.routes.routines import router as routines_router
from app.routes.documents import router as documents_router
from app.routes.local_runtime import router as platform_operator_router
from app.routes.projects import router as projects_router
from app.routes.auth import router as identity_auth_router
from app.routes.invitations import router as workspace_invitations_router
from app.routes.test_ids import router as test_ids_router
from app.routes.oauth import router as oauth_router
from app.routes.voice import router as voice_router
from app.routes.provider_catalog import router as provider_catalog_router
from app.routes.provider_connections import router as provider_connections_router
from app.routes.service_roles import router as service_roles_router
from app.routes.organization_voice import router as organization_voice_router
from app.routes.voice_sessions import router as voice_sessions_router
from app.auth.oauth_providers import load_oauth_providers
from app.session_scope import (
    active_chat_session_id,
    bind_active_chat_session_id,
    bind_project_session_chat_scope,
    reset_active_chat_session_id,
    resolve_agent_message_scope,
    resolve_board_scope,
    resolve_board_scope_for_user,
    routing_chat_session_id,
    build_session_scope,
    SessionScopeError,
)
from app import workspace_files
from app.observability import (
    configure_observability,
    init_observability,
    observed_endpoint_catalog,
    observability_status as build_observability_status,
    probe_observability_health,
    read_recent_spans,
    read_runtime_metrics,
)
from app.context import runtime_context
from app.factory import create_app, include_route_modules
from app.pydantic_contracts import PydanticContractStatus, describe_pydantic_contract_status
from app.runtime_contract import runtime_ports_payload
from app.security import (
    WEBSOCKET_ORIGIN_CLOSE_CODE,
    create_security_middleware,
    websocket_origin_rejection_reason,
)
from app.settings import get_settings as get_app_settings
from app.database import (
    DatabaseConfigurationError,
    check_database,
    create_database_engine,
    database_settings,
)
from app.object_storage import ObjectStorageConfigError, create_object_storage
from app.pdo_chat_bundles import PdoChatBundleWriter
from app.pdo_repository import PdoRepositoryError
from app.schemas.workbench_settings import (
    DEFAULT_ROOM_SETTINGS,
    DEFAULT_THEME_ID,
    WORKBENCH_FONT_SLOTS,
    WORKBENCH_THEME_OPTIONS,
    WORKBENCH_THEME_IDS,
    WORKBENCH_SETTINGS_SCHEMA,
)
from app.schemas.board_workflows import (
    BoardWorkflowCreateRequest,
    BoardWorkflowMessageCreateRequest,
    BoardWorkflowMessageResolveRequest,
    BoardWorkflowReorderRequest,
    BoardWorkflowUpdateRequest,
)

log = logging.getLogger(__name__)


def _timeline_add(chat_session_id, *, sender, text, skip_reason=None, **kwargs):
    if store is None:
        return None
    return add_scoped_timeline_message(
        store, chat_session_id, sender=sender, text=text, skip_reason=skip_reason, **kwargs
    )


# Session-draft block detector (don't re-compile per inbound message â€” hot path).
_SESSION_DRAFT_RE = _re.compile(r"```session\s*\n(.*?)\n```", _re.DOTALL)

# Fewer WS frames than one-per-row history; chunked so payload size stays bounded.
_WS_HISTORY_BATCH_SIZE = 80


def _resolve_pdo_version() -> str:
    # Prefer installed-package metadata (works when pdo-api was installed);
    # fall back to parsing pyproject.toml so source-tree runs (`uv run app.py`) still
    # report the real version instead of a hardcoded literal.
    try:
        from importlib.metadata import version as _pkg_version, PackageNotFoundError

        try:
            return _pkg_version("pdo-api")
        except PackageNotFoundError:
            pass
    except Exception:
        pass
    try:
        import tomllib

        with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as f:
            return tomllib.load(f)["project"]["version"]
    except Exception:
        return "unknown"


app = create_app(title="Product Development Operations")


async def _native_file_transport(scope, receive, send):
    native = getattr(app.state, "native_file_transport", None)
    if native is None:
        return await Response(status_code=404)(scope, receive, send)
    return await native(scope, receive, send)


app.mount("/runtime/file-inspection", _native_file_transport)
app.include_router(launcher_control_router)
app.include_router(create_agent_runtime_router())
app.include_router(agent_definitions_router)
app.include_router(agent_builds_router)
app.include_router(harness_catalog_router)
app.include_router(project_customizations_router)
app.include_router(project_workspace_router)
app.include_router(project_workspace_project_router)
app.include_router(image_dock_router)
app.include_router(session_chats_router)
app.include_router(platform_router)
app.include_router(platform_operator_router)
app.include_router(home_start_router)
app.include_router(local_environment_router)
app.include_router(local_runtimes_router)
app.include_router(library_router)
app.include_router(documents_router)
app.include_router(knowledge_bases_router)
app.include_router(issues_router)
app.include_router(tasker_authorization_router)
app.include_router(skills_router)
app.include_router(routines_router)
app.include_router(projects_router)
app.include_router(identity_auth_router)
app.include_router(workspace_invitations_router)
app.include_router(test_ids_router)
app.include_router(oauth_router)
app.include_router(voice_router)
app.include_router(provider_catalog_router)
app.include_router(provider_connections_router)
app.include_router(service_roles_router)
app.include_router(organization_voice_router)
app.include_router(voice_sessions_router)

# --- globals (set by configure()) ---
store = None
rules: Any | None = None
summaries: SummaryStore | None = None
jobs: Any | None = None
model_providers: object | None = None
locked: Any | None = None
schedules: ScheduleStore | None = None
router: Router | None = None
agents: AgentTrigger | None = None
registry: RuntimeRegistry | None = None
session_store: SessionStore | None = None
session_engine: SessionEngine | None = None
settings_store: Any | None = None
object_storage = None
config: dict = {}
ws_clients: set[WebSocket] = set()
ws_clients_by_chat_session: dict[str, set[WebSocket]] = {}
ws_client_chat_session_ids: dict[WebSocket, str] = {}
repository_watch_service = RepositoryWatchService()
app.state.repository_watch_service = repository_watch_service
image_watch_service = ImageWatchService()
app.state.image_watch_service = image_watch_service
BROADCAST_SEND_TIMEOUT_SECONDS = 5.0
terminal_snapshots: dict[str, dict] = {}
terminal_snapshots_lock = threading.Lock()

# --- Runtime event stream (set by configure()) ---
runtime_event_stream: JsonlEventStream | None = None
pdo_version: str = _resolve_pdo_version()


def _job_version_conflict_response(exc: JobVersionConflict) -> JSONResponse:
    return JSONResponse(
        {
            "error": "version_conflict",
            "job_id": exc.job_id,
            "expected": exc.expected,
            "actual": exc.actual,
        },
        status_code=409,
    )


# Mutable single-element holder so providers can read the current session_token
# from inside configure() without clashing with the function's parameter name.
_session_token_holder: list[str] = [""]

# --- Security: session token (set by configure()) ---
session_token: str = ""
_security_middleware_installed = False

# Room settings process cache. DB stores are authoritative.
room_settings: dict = dict(DEFAULT_ROOM_SETTINGS)

# Channel validation
_CHANNEL_NAME_RE = _re.compile(r"^[a-z0-9][a-z0-9\-]{0,19}$")
MAX_CHANNELS = 8

# Agent hats process cache. DB stores are authoritative.
agent_hats: dict[str, str] = {}  # { agent_name: svg_string }
hat_store: Any | None = None
agent_queue_store: Any | None = None
runtime_state_store: Any | None = None


def _sync_runtime_context() -> None:
    runtime_context.store = store
    runtime_context.rules = rules
    runtime_context.summaries = summaries
    runtime_context.jobs = jobs
    runtime_context.locked = locked
    runtime_context.schedules = schedules
    runtime_context.router = router
    runtime_context.agents = agents
    runtime_context.registry = registry
    runtime_context.session_store = session_store
    runtime_context.session_engine = session_engine
    runtime_context.runtime_state_store = runtime_state_store
    runtime_context.object_storage = object_storage
    runtime_context.identity_store = getattr(app.state, "identity_store", None)
    runtime_context.repository_catalog_store = getattr(
        app.state,
        "repository_catalog_store",
        None,
    )
    runtime_context.provider_connection_store = getattr(
        app.state, "provider_connection_store", None
    )
    runtime_context.provider_verification_store = getattr(
        app.state, "provider_verification_store", None
    )
    runtime_context.provider_target_policy_store = getattr(
        app.state, "provider_target_policy_store", None
    )
    runtime_context.service_role_assignment_store = getattr(
        app.state, "service_role_assignment_store", None
    )
    runtime_context.provider_action_store = getattr(app.state, "provider_action_store", None)
    runtime_context.service_role_registry = getattr(app.state, "service_role_registry", None)
    runtime_context.subscription_runtime_registry = getattr(
        app.state, "subscription_runtime_registry", None
    )
    runtime_context.voice_profile_store = getattr(app.state, "voice_profile_store", None)
    runtime_context.voice_profile_service = getattr(app.state, "voice_profile_service", None)
    runtime_context.voice_session_store = getattr(app.state, "voice_session_store", None)
    runtime_context.voice_session_manager = getattr(app.state, "voice_session_manager", None)
    runtime_context.image_dock_service = getattr(app.state, "image_dock_service", None)
    runtime_context.file_tool_service = getattr(app.state, "file_tool_service", None)
    runtime_context.config = config
    runtime_context.ws_clients = ws_clients
    runtime_context.terminal_snapshots = terminal_snapshots
    runtime_context.terminal_snapshots_lock = terminal_snapshots_lock
    runtime_context.runtime_event_stream = runtime_event_stream
    runtime_context.session_token_holder = _session_token_holder
    runtime_context.pdo_version = pdo_version
    runtime_context.room_settings = room_settings
    runtime_context.agent_hats = agent_hats
    runtime_context.security_middleware_installed = _security_middleware_installed
    runtime_context.event_loop = globals().get("_event_loop")
    runtime_context.last_active_channel = globals().get("_last_active_channel", "general")


def _load_hats():
    global agent_hats
    agent_hats = {}
    _sync_runtime_context()


def _save_hats():
    _sync_runtime_context()


def _sanitize_svg(svg: str) -> str:
    """Strip dangerous content from SVG string."""
    svg = _re.sub(r"<script[^>]*>.*?</script>", "", svg, flags=_re.DOTALL | _re.IGNORECASE)
    svg = _re.sub(r"\bon\w+\s*=", "", svg, flags=_re.IGNORECASE)
    svg = _re.sub(r"javascript\s*:", "", svg, flags=_re.IGNORECASE)
    return svg


def set_agent_hat(agent: str, svg: str) -> str | None:
    """Validate, sanitize, and store a hat SVG. Returns error string or None."""
    svg = svg.strip()
    if not svg.lower().startswith("<svg"):
        return "Hat must be an SVG element (starts with <svg)."
    if len(svg) > 5120:
        return "Hat SVG too large (max 5KB)."
    svg = _sanitize_svg(svg)
    agent_hats[agent.lower()] = svg
    _save_hats()
    _schedule_runtime_coroutine(broadcast_hats())
    return None


def clear_agent_hat(agent: str):
    """Remove an agent's hat."""
    key = agent.lower()
    if key in agent_hats:
        del agent_hats[key]
        _save_hats()
        _schedule_runtime_coroutine(broadcast_hats())


def _settings_path() -> Path:
    raise RuntimeError("settings are DB-backed")


def _available_theme_ids(custom_themes: list | None = None) -> set[str]:
    ids = {str(theme_id) for theme_id in WORKBENCH_THEME_IDS}
    custom = custom_themes if custom_themes is not None else room_settings.get("custom_themes")
    if isinstance(custom, list):
        for theme in custom:
            if isinstance(theme, dict) and isinstance(theme.get("id"), str):
                theme_id = theme["id"].strip().lower()
                if theme_id:
                    ids.add(theme_id)
    return ids


def _normalize_theme_id(value, custom_themes: list | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    theme_id = value.strip().lower()
    if not theme_id or len(theme_id) > 64:
        return None
    return theme_id if theme_id in _available_theme_ids(custom_themes) else None


_BUILTIN_THEME_IDS = frozenset(WORKBENCH_THEME_IDS)
_MAX_CUSTOM_THEMES = 32
_MAX_THEME_COLOR_KEYS = 120


def _normalize_custom_themes(value):
    if value is None:
        return [], None
    if not isinstance(value, list):
        return None, "custom_themes must be an array"
    if len(value) > _MAX_CUSTOM_THEMES:
        return None, f"custom_themes supports up to {_MAX_CUSTOM_THEMES} entries"

    normalized: list[dict] = []
    seen_ids: set[str] = set()
    for theme in value:
        if not isinstance(theme, dict):
            return None, "custom_themes entries must be objects"
        raw_id = theme.get("id")
        if not isinstance(raw_id, str):
            return None, "custom_themes.id must be a string"
        theme_id = raw_id.strip().lower()
        if not theme_id or len(theme_id) > 64 or theme_id in _BUILTIN_THEME_IDS:
            return None, "custom_themes.id is invalid"
        if theme_id in seen_ids:
            return None, "custom_themes contains duplicate ids"
        seen_ids.add(theme_id)

        label = theme.get("label")
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
            return None, "custom_themes.label is invalid"
        description = theme.get("description")
        if description is not None and (not isinstance(description, str) or len(description) > 240):
            return None, "custom_themes.description is invalid"

        color_scheme = theme.get("color_scheme")
        if color_scheme not in {"light", "dark"}:
            return None, "custom_themes.color_scheme must be light or dark"

        html_classes = theme.get("html_classes", [])
        if html_classes is None:
            html_classes = []
        if not isinstance(html_classes, list) or len(html_classes) > 8:
            return None, "custom_themes.html_classes is invalid"
        normalized_classes: list[str] = []
        for class_name in html_classes:
            if not isinstance(class_name, str) or not class_name.strip() or len(class_name) > 32:
                return None, "custom_themes.html_classes is invalid"
            normalized_classes.append(class_name.strip())

        colors = theme.get("colors")
        if not isinstance(colors, dict) or not colors:
            return None, "custom_themes.colors must be a non-empty object"
        if len(colors) > _MAX_THEME_COLOR_KEYS:
            return None, "custom_themes.colors is too large"
        normalized_colors: dict[str, str] = {}
        for key, raw_color in colors.items():
            if not isinstance(key, str) or not key.startswith("--") or len(key) > 64:
                return None, "custom_themes.colors key is invalid"
            if not isinstance(raw_color, str) or not raw_color.strip() or len(raw_color) > 120:
                return None, "custom_themes.colors value is invalid"
            normalized_colors[key] = raw_color.strip()

        normalized_theme: dict = {
            "id": theme_id,
            "label": label.strip(),
            "color_scheme": color_scheme,
            "html_classes": normalized_classes,
            "colors": normalized_colors,
        }
        if isinstance(description, str) and description.strip():
            normalized_theme["description"] = description.strip()

        fonts = theme.get("fonts")
        if fonts is not None:
            if not isinstance(fonts, dict):
                return None, "custom_themes.fonts must be an object"
            normalized_fonts: dict[str, str] = {}
            for slot, font_value in fonts.items():
                if slot not in WORKBENCH_FONT_SLOTS:
                    return None, "custom_themes.fonts slot is not available"
                if font_value is not None and not isinstance(font_value, str):
                    return None, "custom_themes.fonts value must be a string"
                if isinstance(font_value, str) and font_value.strip():
                    normalized_fonts[slot] = font_value.strip()
            if normalized_fonts:
                normalized_theme["fonts"] = normalized_fonts

        type_payload = theme.get("type")
        if type_payload is not None:
            if not isinstance(type_payload, dict):
                return None, "custom_themes.type must be an object"
            normalized_type_overrides, type_error = _normalize_type_overrides(type_payload)
            if type_error:
                return None, type_error
            if normalized_type_overrides and normalized_type_overrides.get("roles"):
                normalized_theme["type"] = normalized_type_overrides

        normalized.append(normalized_theme)

    return normalized, None


def _selected_theme_id(settings: dict | None = None) -> str:
    source = settings if isinstance(settings, dict) else room_settings
    custom_themes = (
        source.get("custom_themes") if isinstance(source.get("custom_themes"), list) else None
    )
    return _normalize_theme_id(source.get("selected_theme"), custom_themes) or DEFAULT_THEME_ID


_TYPE_OVERRIDE_ROLE_KEYS = {"family", "size", "line", "weight"}


def _normalize_type_overrides(value):
    if value is None:
        return {"roles": {}}, None
    if not isinstance(value, dict):
        return None, "type_overrides must be an object"

    roles = value.get("roles", {})
    if roles is None:
        roles = {}
    if not isinstance(roles, dict):
        return None, "type_overrides.roles must be an object"

    normalized_roles = {}
    for role_name, role_override in roles.items():
        if not isinstance(role_name, str) or not role_name.strip():
            return None, "type_overrides role names must be non-empty strings"
        if len(role_name) > 120:
            return None, "type_overrides role names are too long"
        if not isinstance(role_override, dict):
            return None, "type_overrides role values must be objects"

        normalized_role = {}
        for key, raw_value in role_override.items():
            if key not in _TYPE_OVERRIDE_ROLE_KEYS:
                return None, f"type_overrides.{key} is not available"
            if raw_value is None or raw_value == "":
                continue
            if key == "family":
                if not isinstance(raw_value, str):
                    return None, "type_overrides.family must be a string"
                value_text = raw_value.strip()
                if not value_text or len(value_text) > 64:
                    return None, "type_overrides.family is invalid"
                normalized_role[key] = value_text
            elif key in {"size", "line"}:
                if not isinstance(raw_value, str):
                    return None, f"type_overrides.{key} must be a string"
                value_text = raw_value.strip()
                if not value_text or len(value_text) > 32:
                    return None, f"type_overrides.{key} is invalid"
                normalized_role[key] = value_text
            elif key == "weight":
                if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float, str)):
                    return None, "type_overrides.weight must be a number or string"
                normalized_role[key] = raw_value

        if normalized_role:
            normalized_roles[role_name] = normalized_role

    return {"roles": normalized_roles}, None


def _load_settings():
    global room_settings
    # Ensure "general" always exists and is first
    if "channels" not in room_settings or not room_settings["channels"]:
        room_settings["channels"] = ["general"]
    elif "general" not in room_settings["channels"]:
        room_settings["channels"].insert(0, "general")
    room_settings["selected_theme"] = _selected_theme_id()
    normalized_type_overrides, _ = _normalize_type_overrides(room_settings.get("type_overrides"))
    room_settings["type_overrides"] = normalized_type_overrides or {"roles": {}}
    normalized_custom_themes, _ = _normalize_custom_themes(room_settings.get("custom_themes"))
    room_settings["custom_themes"] = normalized_custom_themes or []


def _save_settings():
    _sync_runtime_context()


def _extract_agent_token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-agent-token", "").strip()


def _resolve_authenticated_agent(request: Request) -> dict | None:
    if not registry:
        return None
    token = _extract_agent_token(request)
    if not token:
        return None
    return registry.resolve_token(token)


def _resolve_terminal_chat_session_id(request: Request) -> str | None:
    organization_public_id = request.query_params.get("organization_public_id", "").strip()
    session_hash = request.query_params.get("session_hash", "").strip()
    if organization_public_id or session_hash:
        scope, _sender = resolve_agent_message_scope(request, registry=registry)
        return scope.chat_session_id
    return active_chat_session_id()


app.include_router(
    create_terminal_router(
        TerminalApiState(
            snapshots=terminal_snapshots,
            snapshots_lock=terminal_snapshots_lock,
            get_registry=lambda: registry,
            resolve_authenticated_agent=_resolve_authenticated_agent,
            extract_agent_token=_extract_agent_token,
            get_event_stream=lambda: runtime_event_stream,
            get_data_dir=lambda: config.get("server", {}).get("data_dir", "./data"),
            resolve_chat_session_id=_resolve_terminal_chat_session_id,
            post_chat_message=lambda chat_session_id=None, **kw: _timeline_add(
                chat_session_id or active_chat_session_id(),
                skip_reason="terminal",
                **kw,
            ),
        )
    )
)


# --- Interactive human terminal (Phase 1): /ws/terminals + GET /api/terminals ---

from app.terminal.session_manager import TerminalSessionManager  # noqa: E402
from app.terminal.ws import terminal_stream_endpoint  # noqa: E402

# Shell opens at the PDO repository root, where the human works.
_TERMINAL_CWD = str(Path(__file__).resolve().parents[3])

terminal_session_manager = TerminalSessionManager()


@app.get("/api/terminals")
def list_interactive_terminals(request: Request):
    """Host PTY inventory — signed-in local runtime on loopback."""
    from app.auth.local_runtime import require_local_runtime_session

    require_local_runtime_session(request)
    return {"ok": True, "sessions": terminal_session_manager.list_public()}


async def terminal_websocket_endpoint(websocket: WebSocket):
    """Interactive host shell — signed-in local runtime on loopback + Origin + session."""
    if await _close_disallowed_websocket_origin(websocket, route="/ws/terminals"):
        return

    from app.auth.session_transport import session_token_from_websocket

    token = session_token_from_websocket(websocket)
    auth_session = _validate_user_session(token)
    if auth_session is None:
        await websocket.accept()
        await websocket.close(code=4003, reason="unauthorized: a valid auth session is required")
        return

    host = websocket.client.host if websocket.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        await websocket.accept()
        await websocket.close(
            code=4003,
            reason="forbidden: host actions require the local runtime on loopback",
        )
        return

    await terminal_stream_endpoint(
        websocket,
        manager=terminal_session_manager,
        validate_token=lambda t: _validate_user_session(t) is not None,
        cwd=_TERMINAL_CWD,
        get_event_stream=lambda: runtime_event_stream,
    )


async def _close_disallowed_websocket_origin(websocket: WebSocket, *, route: str) -> bool:
    client_host = websocket.client.host if websocket.client else None
    origin = websocket.headers.get("origin")
    reason = websocket_origin_rejection_reason(
        origin,
        config,
        client_host=client_host,
    )
    if not reason:
        return False
    log.warning(
        "Denied WebSocket Origin",
        extra={
            "websocket_route": route,
            "websocket_origin": origin or "",
            "websocket_client_host": client_host or "",
            "websocket_close_code": WEBSOCKET_ORIGIN_CLOSE_CODE,
        },
    )
    await websocket.accept()
    await websocket.close(code=WEBSOCKET_ORIGIN_CLOSE_CODE, reason=reason)
    return True


def _session_token_provider() -> str:
    return _session_token_holder[0]


def _validate_user_session(raw_token: str):
    """Phase 0 auth gate: the only user credential is an active auth_session."""
    store = getattr(app.state, "identity_store", None)
    if store is None:
        return None
    return store.validate_session(raw_token)


def _request_actor_label(request: Request) -> str:
    from app.auth.session_transport import session_token_from_request

    store = getattr(app.state, "identity_store", None)
    token = session_token_from_request(request)
    if store is not None and token:
        session = store.validate_session(token)
        if session is not None:
            user = store.get_user(session["user_id"])
            if user is not None:
                return str(
                    user.get("email_normalized")
                    or user.get("email")
                    or user.get("id")
                    or room_settings.get("username", "user")
                )
    return room_settings.get("username", "user")


def _organization_id_for_chat_session(chat_session_id: str | None) -> str | None:
    if not chat_session_id:
        return None
    identity = getattr(app.state, "identity_store", None)
    sessions = getattr(identity, "_sessions", None)
    if sessions is None:
        return None
    try:
        from app.stores.identity_db import ChatSession

        with sessions() as db_session:
            row = db_session.get(ChatSession, uuid.UUID(str(chat_session_id)))
            return str(row.organization_id) if row is not None else None
    except Exception:
        return None


def _project_id_for_chat_session(chat_session_id: str | None) -> str | None:
    if not chat_session_id:
        return None
    identity = getattr(app.state, "identity_store", None)
    sessions = getattr(identity, "_sessions", None)
    if sessions is None:
        return None
    try:
        from app.stores.identity_db import ChatSession

        with sessions() as db_session:
            row = db_session.get(ChatSession, uuid.UUID(str(chat_session_id)))
            return str(row.project_id) if row is not None else None
    except Exception:
        return None


def _pdo_version_provider() -> str:
    return pdo_version


def _data_dir_provider() -> Path:
    return Path(config.get("server", {}).get("data_dir", "./data"))


def _reconcile_governed_deregistration(
    deregistration: dict[str, Any] | None,
    *,
    clean: bool,
) -> bool:
    """Converge a governed runtime row when its registered seat departs."""
    runtime_session_id = str((deregistration or {}).get("runtime_session_id") or "").strip()
    invocation_store = getattr(app.state, "runtime_invocation_store", None)
    if not runtime_session_id or invocation_store is None:
        return False
    try:
        if clean:
            invocation_store.mark_stopped(runtime_session_id)
        else:
            invocation_store.mark_process_exited(runtime_session_id, None)
    except (LookupError, ValueError):
        return False
    return True


def _reconcile_runtime_sessions_after_api_start(invocation_store) -> list[str]:
    """Release leases for active rows not owned by this API process."""
    from app.launch.visible_agent_launcher import owned_governed_runtime_ids

    return invocation_store.reconcile_unowned_active(owned_governed_runtime_ids())


def _install_security_middleware(token: str, cfg: dict):
    """Add token validation and origin checking middleware to the app."""
    global _security_middleware_installed
    from app import main as _self

    _self.session_token = token

    if _security_middleware_installed or any(
        getattr(middleware.cls, "__name__", "") == "SecurityMiddleware"
        for middleware in app.user_middleware
    ):
        _security_middleware_installed = True
        _sync_runtime_context()
        return

    SecurityMiddleware = create_security_middleware(
        get_config=lambda: _self.config,
        get_session_token=_session_token_provider,
        resolve_authenticated_agent=_resolve_authenticated_agent,
        validate_user_session=_validate_user_session,
    )

    app.add_middleware(SecurityMiddleware)
    _security_middleware_installed = True
    _sync_runtime_context()


def configure(cfg: dict, session_token: str = ""):
    global \
        store, \
        rules, \
        summaries, \
        jobs, \
        model_providers, \
        locked, \
        schedules, \
        router, \
        agents, \
        registry, \
        session_store, \
        session_engine, \
        settings_store, \
        hat_store, \
        agent_queue_store, \
        runtime_state_store, \
        config
    global object_storage
    global runtime_event_stream
    from app.runtime_contract import DEFAULT_API_PORT

    from app.codex_account_setup import CodexAccountSetup
    from app.local_runtime_config import LocalRuntimeSettings

    config = cfg
    app.state.pdo_config = cfg
    app.state.local_runtime_settings = LocalRuntimeSettings.from_config(cfg)
    app.state.codex_account_setup = CodexAccountSetup()
    object_storage = None
    ws_clients.clear()
    ws_clients_by_chat_session.clear()
    ws_client_chat_session_ids.clear()
    _session_token_holder[0] = session_token
    _sync_runtime_context()
    # --- Security: store the session token and install middleware ---
    _install_security_middleware(session_token, cfg)

    data_dir = cfg.get("server", {}).get("data_dir", "./data")
    Path(data_dir).mkdir(parents=True, exist_ok=True)

    # Locked observability surface per the 2026-05-17 Phase 2 remediation
    # amendment. Idempotent: first call installs the global tracer + meter
    # providers; later calls (test classes with new TemporaryDirectory)
    # only re-point the JSON-lines export paths to the new data_dir.
    init_observability(Path(data_dir), get_app_settings())

    # Runtime stream is tagged with pdo.runtime_event.v1 and kept distinct
    # from agent_events.jsonl. Desktop/Tauri host endpoints are excluded from
    # the clean Slice 01 backend port.
    runtime_event_stream = JsonlEventStream(
        Path(data_dir) / "runtime_diagnostics.ndjson",
        schema_version=RUNTIME_EVENT_SCHEMA_VERSION,
    )

    store = create_message_store(cfg, "")
    store.on_todo(_on_todo_change)
    store.on_message(_on_store_message)
    store.on_transcript_change(_on_store_transcript_change)

    from app.mcp import bridge as mcp_bridge

    mcp_bridge.store = store

    rules = create_rule_store(cfg, "")
    rules.on_change(_on_rule_change)

    summaries = create_summary_store(cfg, "")

    jobs = create_job_store(cfg, "")
    jobs.on_change(_on_job_change)

    model_providers = create_model_provider_store(cfg, "")
    model_providers.on_change(lambda action, _provider: log.debug("model_provider %s", action))

    locked = create_locked_store(cfg, "")
    locked.on_change(_on_locked_change)

    # Identity/auth store (Plan 1.5 + Phase 0): postgres/Supabase-backed only.
    # File mode has no user identity store; /auth/* fails closed instead.
    app.state.identity_store = create_identity_store(cfg)
    app.state.tasker_authority_store = SqlAlchemyTaskerAuthorityStore(create_database_engine(cfg))
    app.state.local_runtime_binding_store = create_local_runtime_binding_store(cfg)
    app.state.provider_connection_store = create_provider_connection_store(cfg)
    app.state.provider_verification_store = create_provider_verification_store(cfg)
    app.state.provider_target_policy_store = create_provider_target_policy_store(cfg)
    app.state.service_role_assignment_store = create_service_role_assignment_store(cfg)
    app.state.provider_action_store = create_provider_action_store(cfg)
    app.state.voice_profile_store = create_voice_profile_store(cfg)
    app.state.voice_session_store = create_voice_session_store(cfg)
    app.state.voice_session_recovery_count = (
        app.state.voice_session_store.terminalize_orphaned_sessions()
    )
    app.state.service_role_registry = ServiceRoleRegistry()
    provider_settings = get_app_settings()
    app.state.subscription_runtime_registry = SubscriptionRuntimeRegistry(provider_settings)
    app.state.subscription_runtime_supervisor = SubscriptionRuntimeSupervisor(
        app.state.subscription_runtime_registry
    )
    subscription_action_runner = SubscriptionProviderActionRunner(
        connections=app.state.provider_connection_store,
        supervisor=app.state.subscription_runtime_supervisor,
    )
    app.state.provider_action_service = None
    app.state.provider_catalog_enabled = provider_settings.provider_catalog_enabled
    app.state.provider_action_runner_available = False
    app.state.provider_chat_runtime_available = False
    app.state.provider_execution_service = None
    app.state.api_provider_execution_service = None
    app.state.provider_catalog_service = ProviderCatalogService.from_repository()
    provider_crypto = None
    try:
        provider_crypto = CredentialCrypto(
            CredentialKeyring.parse(
                provider_settings.provider_credential_keyring_json,
                provider_settings.provider_credential_active_key_version,
            )
        )
    except CredentialConfigurationError:
        # Catalog, runtime-profile, and nonsecret connection management remain
        # available. The dedicated credential mutation fails closed with 503.
        provider_crypto = None
    app.state.provider_credential_crypto = provider_crypto
    app.state.provider_connection_service = ProviderConnectionService(
        app.state.provider_connection_store,
        lookup_provider=app.state.provider_catalog_service.connection_facts,
        crypto=provider_crypto,
    )
    app.state.provider_verification_service = ProviderVerificationService(
        app.state.provider_verification_store
    )
    app.state.provider_target_policy_service = ProviderTargetPolicyService(
        app.state.provider_target_policy_store,
        lookup_target=app.state.provider_catalog_service.target_snapshot,
    )

    def _provider_readiness_projection(connection, target):
        descriptor = app.state.provider_catalog_service.get_target(target)
        policy = app.state.provider_target_policy_store.get(
            connection.organization_id,
            descriptor.target_fingerprint,
        )
        policy_is_current = bool(
            policy is not None
            and policy.enabled
            and policy.composition_revision
            == app.state.provider_catalog_service.composition_revision()
            and policy.component_revision == descriptor.component_revision
        )
        try:
            adapter = select_catalog_adapter(
                descriptor,
                connection_kind=connection.connection_kind,
                auth_method_id=connection.auth_method_id,
                endpoint_profile_id=connection.endpoint_profile_id,
                runtime_profile_id=connection.runtime_profile_id,
            )
        except CatalogAdapterSelectionError:
            adapter = None
        context = ReadinessContext(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            capability=target.capability,
            target=target,
            cataloged=True,
            packaged=descriptor.packaged,
            connected=connection.enabled and connection.status == "connected",
            target_enabled=policy_is_current,
            catalog_composition_revision=(
                app.state.provider_catalog_service.composition_revision()
            ),
            descriptor_revision=descriptor.component_revision,
            adapter_id=(adapter.adapter_id if adapter is not None else "not-packaged"),
            adapter_hash=(adapter.runtime_artifact_sha256 if adapter is not None else "0" * 64),
            runtime_revision=(adapter.runtime_revision if adapter is not None else "not-packaged"),
            policy_revision=(policy_revision(policy) if policy is not None else "policy:none"),
        )
        return app.state.provider_verification_service.current(context)

    def _provider_role_target_facts(target):
        try:
            descriptor = app.state.provider_catalog_service.get_target(target)
        except LookupError:
            return None
        adapters = descriptor.adapters
        if not adapters:
            return None
        reasoning_behavior = None
        if isinstance(target, LlmTarget) and target.variant_id is not None:
            model = app.state.provider_catalog_service.get_llm_model(
                target.provider_id,
                target.model_id,
            )
            variant = next(
                (item for item in model.variants if item.variant_id == target.variant_id),
                None,
            )
            if isinstance(
                variant,
                ReasoningEffortVariant | ReasoningToggleVariant | ReasoningBudgetVariant,
            ):
                lowered = target.variant_id.casefold()
                reasoning_behavior = (
                    "low"
                    if any(value in lowered for value in ("low", "minimal", "none", "off"))
                    else "bounded"
                )
        return RoleTargetFacts(
            target=target,
            streaming=all(adapter.streaming for adapter in adapters),
            cancellation=all(adapter.cancellation for adapter in adapters),
            session_affinity=all(adapter.session_affinity for adapter in adapters),
            interruption=(
                target.capability == "tts"
                and all(adapter.cancellation for adapter in adapters)
            ),
            interim_results=(
                target.capability == "stt"
                and all(adapter.streaming for adapter in adapters)
            ),
            final_results=target.capability == "stt",
            reasoning_behavior=reasoning_behavior,
            structured_output_required=False,
            descriptor_revision=descriptor.component_revision,
            adapter_id=(
                adapters[0].adapter_id if len(adapters) == 1 else "static-candidate-set"
            ),
            adapter_hash=(
                adapters[0].runtime_artifact_sha256
                if len(adapters) == 1
                else app.state.provider_catalog_service.composition_revision()
            ),
        )

    def _provider_connection_eligibility(organization_id, public_id):
        connection = app.state.provider_connection_store.get(organization_id, public_id)
        if connection is None:
            return None
        return ConnectionEligibility(
            organization_id=connection.organization_id,
            public_id=connection.public_id,
            provider_id=connection.provider_id,
            capabilities=connection.capabilities,
            enabled=connection.enabled,
            status=connection.status,
            version=connection.version,
        )

    def _provider_role_readiness(connection, target):
        current = app.state.provider_connection_store.get(
            connection.organization_id,
            connection.public_id,
        )
        if current is None or current.version != connection.version:
            return ProviderReadiness(
                target_fingerprint=target_fingerprint(target),
                cataloged=True,
                packaged=False,
                connected=False,
                runtime_verified=False,
                voice_verified=False,
                runtime_verification_public_id=None,
                voice_verification_public_id=None,
                reason_codes=("connection_stale",),
            )
        return _provider_readiness_projection(current, target)

    app.state.provider_readiness_projection = _provider_readiness_projection
    app.state.service_role_assignment_service = ServiceRoleAssignmentService(
        app.state.service_role_registry,
        app.state.service_role_assignment_store,
        load_connection=_provider_connection_eligibility,
        load_policy=lambda organization_id, target: app.state.provider_target_policy_service.get(
            organization_id=organization_id,
            target=target,
        ),
        load_readiness=_provider_role_readiness,
        lookup_target_facts=_provider_role_target_facts,
    )
    app.state.provider_connection_resolver = ProviderConnectionResolver(
        catalog=app.state.provider_catalog_service,
        connections=app.state.provider_connection_store,
        policies=app.state.provider_target_policy_store,
        verifications=app.state.provider_verification_service,
        service_roles=app.state.service_role_registry,
        role_assignments=app.state.service_role_assignment_store,
        subscription_runtimes=app.state.subscription_runtime_registry,
        enabled=provider_settings.provider_catalog_enabled,
    )
    app.state.voice_profile_service = VoiceProfileService(
        app.state.voice_profile_store,
        load_role_snapshot=build_voice_role_snapshot_loader(
            resolver=app.state.provider_connection_resolver,
        ),
        verifier=build_attended_voice_profile_verifier(
            app.state.provider_verification_service
        ),
        is_profile_active=app.state.voice_session_store.has_active_profile,
    )
    api_provider_execution = None
    if (
        provider_settings.provider_catalog_enabled
        and provider_settings.provider_api_runtime_enabled
        and provider_settings.provider_chat_harness_enabled
        and provider_crypto is not None
    ):
        try:
            api_provider_execution = create_node_provider_execution_service(
                crypto=provider_crypto,
                connections=app.state.provider_connection_store,
                catalog=app.state.provider_catalog_service,
                node_executable=(provider_settings.provider_node_executable or None),
            )
        except ProviderRuntimeConfigurationError:
            api_provider_execution = None
    app.state.api_provider_execution_service = api_provider_execution
    subscription_available = any(
        item.available for item in app.state.subscription_runtime_registry.list()
    )
    if (
        provider_settings.provider_catalog_enabled
        and provider_settings.provider_chat_harness_enabled
        and (api_provider_execution is not None or subscription_available)
    ):
        app.state.provider_execution_service = RoutedProviderExecutionService(
            api_service=api_provider_execution,
            subscription=app.state.subscription_runtime_supervisor,
        )
        app.state.provider_chat_runtime_available = True

    async def _provider_target_probe(
        probe_request: TargetProbeRequest,
        cancellation: asyncio.Event,
    ) -> TargetProbeResult:
        if probe_request.descriptor.target.capability == "llm":
            if probe_request.connection.connection_kind == "subscription_runtime":
                if probe_request.verification_kind != "runtime":
                    return TargetProbeResult(
                        passed=False,
                        metrics={},
                        safe_error_code="provider.subscription_voice_probe_unavailable",
                    )
                result = await app.state.subscription_runtime_supervisor.verify_target(
                    connection=probe_request.connection,
                    descriptor=probe_request.descriptor,
                    adapter=probe_request.adapter,
                    catalog_composition_revision=(
                        app.state.provider_catalog_service.composition_revision()
                    ),
                    cancellation=cancellation,
                )
                return TargetProbeResult(
                    passed=result.passed,
                    metrics=result.metrics,
                    safe_error_code=result.safe_error_code,
                )
            if api_provider_execution is None:
                return TargetProbeResult(
                    passed=False,
                    metrics={},
                    safe_error_code="provider.runtime_unavailable",
                )
            if probe_request.verification_kind == "voice":
                result = await api_provider_execution.verify_voice_target(
                    connection=probe_request.connection,
                    descriptor=probe_request.descriptor,
                    adapter=probe_request.adapter,
                    cancellation=cancellation,
                )
            else:
                result = await api_provider_execution.verify_target(
                    connection=probe_request.connection,
                    descriptor=probe_request.descriptor,
                    adapter=probe_request.adapter,
                    cancellation=cancellation,
                )
            return TargetProbeResult(
                passed=result.passed,
                metrics=result.metrics,
                safe_error_code=result.safe_error_code,
            )
        voice_probe = getattr(app.state, "voice_target_probe", None)
        if voice_probe is None:
            return TargetProbeResult(
                passed=False,
                metrics={},
                safe_error_code="provider.voice_probe_unavailable",
            )
        return await voice_probe(probe_request, cancellation)

    if provider_crypto is not None and provider_settings.provider_catalog_enabled:
        from app.voice_verification import (
            PipecatSpeechTargetProbe,
            load_attended_speech_fixture,
        )

        attended_speech_fixture = load_attended_speech_fixture(
            path=provider_settings.voice_attended_fixture_path,
            pcm_sha256=provider_settings.voice_attended_fixture_sha256,
            expected_transcript_sha256=(
                provider_settings.voice_attended_transcript_sha256
            ),
        )

        speech_target_probe = PipecatSpeechTargetProbe(
            crypto=provider_crypto,
            connections=app.state.provider_connection_store,
            catalog=app.state.provider_catalog_service,
            attended_fixture=attended_speech_fixture,
        )

        async def _voice_target_probe(probe_request, cancellation):
            result = await speech_target_probe.verify(
                connection=probe_request.connection,
                descriptor=probe_request.descriptor,
                adapter=probe_request.adapter,
                verification_kind=probe_request.verification_kind,
                cancellation=cancellation,
            )
            return TargetProbeResult(
                passed=result.passed,
                metrics=result.metrics,
                safe_error_code=result.safe_error_code,
            )

        app.state.voice_target_probe = _voice_target_probe

    app.state.voice_verification_producer = VoiceVerificationProducer(
        app.state.provider_verification_service
    )
    app.state.provider_action_service = ProviderConnectionActionService(
        app.state.provider_action_store,
        runner=ProviderTargetVerificationActionRunner(
            connections=app.state.provider_connection_store,
            connection_service=app.state.provider_connection_service,
            catalog=app.state.provider_catalog_service,
            policies=app.state.provider_target_policy_store,
            verifications=app.state.provider_verification_service,
            voice_verification=app.state.voice_verification_producer,
            probe=_provider_target_probe,
            subscription_runner=subscription_action_runner,
        ),
    )
    app.state.provider_action_runner_available = bool(
        api_provider_execution is not None
        or subscription_available
        or getattr(app.state, "voice_target_probe", None) is not None
    )
    app.state.repository_catalog_store = create_repository_catalog_store(cfg)
    app.state.image_dock_store = create_image_dock_store(cfg)
    app.state.session_chat_store = create_session_chat_store(cfg)
    app.state.image_dock_service = ImageDockService(
        location_store=app.state.image_dock_store,
        repository_store=app.state.repository_catalog_store,
    )
    app.state.image_watch_service = image_watch_service
    settings_store = create_settings_store(cfg)
    hat_store = create_hat_store(cfg, "")
    runtime_state_store = create_runtime_state_store(cfg)
    app.state.settings_store = settings_store
    app.state.hat_store = hat_store
    app.state.runtime_state_store = runtime_state_store
    app.state.runtime_invocation_store = create_runtime_invocation_store(cfg)
    _reconcile_runtime_sessions_after_api_start(app.state.runtime_invocation_store)
    app.state.library_store = create_library_store(cfg)
    app.state.knowledge_base_store = create_knowledge_base_store(cfg)
    app.state.issue_store = create_issue_store(cfg)
    app.state.skill_store = create_skill_store(cfg)
    app.state.routine_store = create_routine_store(cfg)
    app.state.visual_manifest_store = create_visual_manifest_store(cfg)
    app.state.platform_voice_config_store = create_platform_voice_config_store(cfg)
    app.state.object_storage = object_storage
    # OAuth providers from SOPS-decrypted env; unconfigured providers -> 503.
    app.state.oauth_providers = load_oauth_providers()

    schedules = create_schedule_store(cfg, "")
    schedules.on_change(_on_schedule_change)

    max_hops = cfg.get("routing", {}).get("max_agent_hops", 4)

    # Registry: single source of truth for all live agent state
    registry = RuntimeRegistry(data_dir=data_dir, runtime_state_store=runtime_state_store)
    registry.seed(cfg.get("agents", {}))
    registry.on_change(_on_registry_change)

    # Router starts with base agent names (backward compat for direct MCP users),
    # registry.on_change updates it dynamically when instances register/deregister
    agent_names = list(cfg.get("agents", {}).keys())
    router = Router(
        agent_names=agent_names,
        default_mention=cfg.get("routing", {}).get("default", "none"),
        max_hops=max_hops,
        online_checker=lambda: set(registry.get_active_names()) if registry else set(),
    )
    agent_queue_store = create_agent_queue_store(cfg, "", engine=store.transaction_engine)
    app.state.agent_queue_store = agent_queue_store
    app.state.file_tool_relation_store = agent_queue_store
    app.state.agent_definition_store = create_agent_definition_store(cfg)
    app.state.agent_build_store = create_agent_build_store(cfg)
    app.state.harness_catalog_store = create_harness_catalog_store(cfg)
    app.state.data_dir = cfg.get("server", {}).get("data_dir", "./data")
    configured_api_port = int(cfg.get("server", {}).get("port") or DEFAULT_API_PORT)
    if not 1 <= configured_api_port <= 65535:
        raise ValueError("server.port must be between 1 and 65535")
    app.state.agent_runtime_server_url = f"http://127.0.0.1:{configured_api_port}"
    agents = AgentTrigger(registry, queue_store=agent_queue_store)
    from app.routine_runner import RoutineRunner
    routine_settings = get_app_settings()
    app.state.routine_runner = RoutineRunner(
        routine_store=app.state.routine_store,
        agent_definition_store=app.state.agent_definition_store,
        repository_store=app.state.repository_catalog_store,
        runtime_store=app.state.runtime_invocation_store,
        trigger=agents,
        runtime_wait_seconds=routine_settings.routine_runtime_wait_seconds,
        reply_timeout_seconds=routine_settings.routine_reply_timeout_seconds,
    )
    agent_room_hub = AgentRoomSocketHub(
        queue_store=agent_queue_store,
        runtime_store=app.state.runtime_invocation_store,
        registry=registry,
        routine_store=app.state.routine_store,
    )
    app.state.agent_room_hub = agent_room_hub
    app.state.file_tool_service = None
    app.state.chat_submission_schema_ready = False
    app.state.chat_submission_stopping = False
    app.state.chat_submission_recovery = QueueDeliveryRecovery(agent_room_hub)

    def _provider_chat_runner_factory(*, runtime, attachment, board_scope):
        from app.agent_harness_execution import AgentHarnessExecutionService
        from app.agent_execution import agent_room_event_dict
        from app.runtime.provider_chat_runner import ProviderChatRunner

        provider_execution = getattr(app.state, "provider_execution_service", None)
        if provider_execution is None:
            raise RuntimeError("provider runtime is unavailable")
        if isinstance(provider_execution, RoutedProviderExecutionService):
            provider_execution = provider_execution.bind(
                SubscriptionRuntimeScope(
                    organization_id=str(runtime["organization_id"]),
                    project_id=str(runtime["project_id"]),
                    agent_public_id=str(runtime["actor_id"]),
                    session_public_id=str(runtime["public_id"]),
                )
            )
        provider_execution = AgentHarnessExecutionService(
            direct_execution=provider_execution,
            credential_execution=getattr(
                app.state,
                "api_provider_execution_service",
                None,
            ),
        )

        async def emit_event(runtime_row, event):
            await _broadcast_to_chat_session(
                str(runtime_row["chat_session_id"]),
                json.dumps(
                    {
                        "type": "agent_runtime_event",
                        "data": agent_room_event_dict(event),
                    }
                ),
            )

        async def persist_provider_reply(runtime_row, text, channel, delivery_id=None):
            metadata = {"routine_delivery_id": delivery_id} if delivery_id else None
            message = _timeline_add(
                str(runtime_row["chat_session_id"]),
                sender=str(runtime_row["actor_id"]),
                text=text,
                msg_type="message",
                channel=channel,
                skip_reason="provider_chat_runner_reply",
                author_actor_id=str(runtime_row["actor_id"]),
                metadata=metadata,
            )
            if delivery_id and getattr(app.state, "routine_store", None) is not None:
                from app.routine_completion import complete_routine_reply
                import time as _time
                sequence = message.get("id") if isinstance(message, dict) and type(message.get("id")) is int else None
                await asyncio.to_thread(
                    complete_routine_reply,
                    routine_store=app.state.routine_store,
                    queue_store=agent_queue_store,
                    runtime=runtime_row,
                    delivery_id=str(delivery_id),
                    reply_sequence=sequence,
                    now=_time.time(),
                )

        async def mark_routine_delivery(runtime_row, delivery_id):
            if getattr(app.state, "routine_store", None) is None:
                return
            import time as _time
            try:
                await asyncio.to_thread(
                    app.state.routine_store.mark_run_delivered,
                    organization_id=str(runtime_row["organization_id"]),
                    project_id=str(runtime_row["project_id"]),
                    delivery_id=str(delivery_id),
                    now=_time.time(),
                )
            except Exception:
                log.exception("routine.delivery.mark_failed delivery_id=%s", delivery_id)

        async def fail_routine_delivery(runtime_row, delivery_id, code, message):
            if getattr(app.state, "routine_store", None) is None:
                return
            from app.routine_completion import fail_routine_reply
            import time as _time
            await asyncio.to_thread(
                fail_routine_reply,
                routine_store=app.state.routine_store,
                queue_store=agent_queue_store,
                runtime=runtime_row,
                delivery_id=str(delivery_id),
                code=str(code),
                message=str(message),
                now=_time.time(),
            )

        async def persist_reply(runtime_row, text, channel):
            await persist_provider_reply(runtime_row, text, channel, None)

        async def persist_reply_with_delivery(runtime_row, text, channel, delivery_id):
            await persist_provider_reply(runtime_row, text, channel, delivery_id)

        async def persist_user_turn(runtime_row, text, channel):
            _timeline_add(
                str(runtime_row["chat_session_id"]),
                sender="user",
                text=text,
                msg_type="message",
                channel=channel,
                skip_reason="provider_chat_runner_voice_user",
            )

        return ProviderChatRunner(
            runtime=runtime,
            organization_public_id=board_scope.organization_public_id,
            project_public_id=board_scope.project_public_id,
            repository_root=attachment["repository_root"],
            resolver=app.state.provider_connection_resolver,
            provider_execution=provider_execution,
            repository_store=app.state.repository_catalog_store,
            agent_definition_store=app.state.agent_definition_store,
            message_store=store,
            queue_store=agent_queue_store,
            emit_event=emit_event,
            persist_reply=persist_reply,
            persist_user_turn=persist_user_turn,
            persist_reply_with_delivery=persist_reply_with_delivery,
            mark_delivery=mark_routine_delivery,
            fail_routine_delivery=fail_routine_delivery,
        )

    app.state.provider_chat_runner_factory = _provider_chat_runner_factory

    async def _prepare_voice_authority(
        scope,
        runtime_session_id,
        agent_id,
        voice_session_id,
        voice_profile_public_id,
        expected_voice_profile_revision,
    ):
        from app.agent_execution import AgentExecutionContext
        from app.provider_credentials import ProviderCredentialBroker
        from app.provider_resolution import ProviderResolutionError, ResolverContext
        from app.voice_runtime.credentials import build_speech_credential_access
        from app.voice_runtime.session_manager import PreparedVoiceAuthority, VoiceSessionError
        from app.voice_runtime.soniox_stt import SonioxSttFactory
        from app.voice_runtime.tts_factory import PipecatTtsFactory

        crypto = getattr(app.state, "provider_credential_crypto", None)
        resolver = getattr(app.state, "provider_connection_resolver", None)
        if crypto is None or resolver is None:
            raise VoiceSessionError("voice.provider_authority_unavailable", status_code=503)
        if expected_voice_profile_revision is None:
            raise VoiceSessionError("voice.profile_revision_required", status_code=422)
        try:
            voice_profile = prepare_voice_profile_authority(
                app.state.voice_profile_service,
                organization_id=scope.organization_id,
                explicit_public_id=voice_profile_public_id,
                expected_revision=expected_voice_profile_revision,
            )
        except VoiceProfileError as error:
            status_code = 409
            if error.code == "voice.profile_not_found":
                status_code = 404
            elif error.code == "voice.profile_ineligible":
                status_code = 422
            raise VoiceSessionError(error.code, status_code=status_code) from error
        runner = await agent_room_hub.get_server_runtime(
            runtime_session_id,
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            chat_session_id=scope.chat_session_id,
            actor_id=agent_id,
        )
        if runner is None:
            raise VoiceSessionError("voice.agent_runtime_unavailable")

        role_assignments = app.state.service_role_assignment_store
        versions = {}
        profile_versions = {
            "voice.transcription": voice_profile.transcription_assignment_revision,
            "voice.response": voice_profile.response_assignment_revision,
            "voice.synthesis": voice_profile.synthesis_assignment_revision,
        }
        harness_by_role = {
            "voice.transcription": "pipecat-stt",
            "voice.response": "provider-chat",
            "voice.synthesis": "pipecat-tts",
        }
        for role_id, harness_id in harness_by_role.items():
            assignment = role_assignments.get(scope.organization_id, role_id)
            if assignment is None or assignment.version != profile_versions[role_id]:
                raise VoiceSessionError("provider.service_role_unassigned")
            try:
                resolver.resolve_service_role(
                    ResolverContext(
                        organization_id=scope.organization_id,
                        user_id=scope.user_id,
                        project_id=scope.project_id,
                        agent_public_id=agent_id,
                        session_public_id=runtime_session_id,
                        purpose="voice.session",
                        harness_id=harness_id,
                        expected_service_role_assignment_version=assignment.version,
                    ),
                    role_id,
                )
            except ProviderResolutionError as error:
                raise VoiceSessionError(error.code) from error
            versions[role_id] = assignment.version

        load_current, binding_for_speech = build_speech_credential_access(
            organization_id=scope.organization_id,
            connections=app.state.provider_connection_store,
            catalog=app.state.provider_catalog_service,
        )
        broker = ProviderCredentialBroker(crypto, load_current)
        return PreparedVoiceAuthority(
            facade=runner.create_voice_facade(channel="general"),
            execution_context=AgentExecutionContext(
                organization_id=scope.organization_id,
                user_id=scope.user_id,
                project_id=scope.project_id,
                mode="voice",
                execution_service_role_id="voice.response",
                voice_profile_public_id=voice_profile.public_id,
                expected_service_role_assignment_version=versions["voice.response"],
            ),
            stt_factory=SonioxSttFactory(
                resolver=resolver,
                credential_broker=broker,
                credential_binding_for=binding_for_speech,
            ),
            tts_factory=PipecatTtsFactory(
                resolver=resolver,
                credential_broker=broker,
                credential_binding_for=binding_for_speech,
            ),
            transcription_assignment_version=versions["voice.transcription"],
            response_assignment_version=versions["voice.response"],
            synthesis_assignment_version=versions["voice.synthesis"],
            persist_user_turn=lambda text: runner.persist_voice_user_turn(
                text,
                channel="general",
            ),
            persist_assistant_turn=lambda text: runner.persist_voice_assistant_turn(
                text,
                channel="general",
            ),
            emit_room_event=runner.emit_voice_event,
            voice_profile=voice_profile,
        )

    from app.voice_runtime.session_manager import VoiceSessionManager

    app.state.voice_session_manager = VoiceSessionManager(
        _prepare_voice_authority,
        session_store=app.state.voice_session_store,
    )
    agents.set_live_dispatch(
        lambda delivery: _schedule_runtime_coroutine(agent_room_hub.dispatch(delivery))
    )

    # Sessions
    ROOT = Path(__file__).resolve().parents[1]
    session_store = create_session_store(
        cfg,
        "",
        templates_dir=str(ROOT / "session_templates"),
    )
    session_engine = SessionEngine(session_store, store, agents, registry)
    session_store.on_change(_on_session_change)

    _load_settings()
    _load_hats()

    # Apply saved loop guard setting
    if "max_agent_hops" in room_settings:
        router.max_hops = room_settings["max_agent_hops"]
    if "default_mention" in room_settings:
        router.set_default_mention(room_settings["default_mention"])
    _sync_runtime_context()

    # Background thread: check for wrapper recovery flag files
    _data_dir = Path(data_dir)

    _known_online: set[str] = set()  # agents we've seen join â€” track for leave messages
    _posted_leave: set[str] = set()  # agents we've already posted a leave for â€” debounce

    _known_active = set()

    def _background_checks(stop: threading.Event):
        import time as _time
        from app.mcp import bridge as mcp_bridge

        while not stop.wait(3):
            # Recovery flags
            try:
                for flag in _data_dir.glob("*_recovered"):
                    agent_name = flag.read_text("utf-8").strip()
                    flag.unlink()
                    _timeline_add(
                        active_chat_session_id(),
                        sender="system",
                        text=f"Agent routing for {agent_name} interrupted — auto-recovered. "
                        "If agents aren't responding, try sending your message again.",
                        skip_reason="background_recovery",
                    )
            except Exception:
                pass

            # Pending instances (slot 2+) wait for human naming or agent claim.
            # No auto-confirm â€” identity must be explicitly resolved.

            # Presence expiry â€” post leave messages (but do NOT deregister).
            # Deregistration only happens via /api/deregister (wrapper shutdown)
            # OR the 60s crash timeout below.
            # Short timeout (10s) prevents slot theft when MCP tool calls are intermittent.
            try:
                now = _time.time()
                with mcp_bridge._presence_lock:
                    currently_online = {
                        name
                        for name, ts in mcp_bridge._presence.items()
                        if now - ts < mcp_bridge.PRESENCE_TIMEOUT
                    }
                    currently_active = set()
                    for name, active in mcp_bridge._activity.items():
                        if active:
                            if (
                                now - mcp_bridge._activity_ts.get(name, 0)
                                < mcp_bridge.ACTIVITY_TIMEOUT
                            ):
                                currently_active.add(name)
                            else:
                                mcp_bridge._activity[name] = False  # auto-expire

                # Crash timeout: if a wrapper hasn't heartbeated for 60s,
                # it's dead — deregister it to free the slot.
                # Keep 60s (not 15s): headless launch + first heartbeats need headroom;
                # Governed seats are excluded because their socket owns presence.
                _CRASH_TIMEOUT = 60
                registered = registry.get_all()
                for name, instance in registered.items():
                    if instance.get("runtime_session_id"):
                        continue
                    with mcp_bridge._presence_lock:
                        last_seen = mcp_bridge._presence.get(name, 0)
                    if last_seen > 0 and now - last_seen > _CRASH_TIMEOUT:
                        log.info(
                            f"Crash timeout: deregistering {name} (no heartbeat for {_CRASH_TIMEOUT}s)"
                        )
                        result = registry.deregister(name)
                        if result:
                            _reconcile_governed_deregistration(result, clean=False)
                            mcp_bridge.purge_identity(name)
                            registry.clean_renames_for(name)
                            renamed = result.get("_renamed_back")
                            if renamed:
                                mcp_bridge.migrate_identity(renamed["old"], renamed["new"])
                                sid = active_chat_session_id()
                                if sid and store:
                                    store.rename_sender(sid, renamed["old"], renamed["new"])
                                rename_event = json.dumps(
                                    {
                                        "type": "agent_renamed",
                                        "old_name": renamed["old"],
                                        "new_name": renamed["new"],
                                    }
                                )
                                if sid:
                                    _schedule_runtime_coroutine(
                                        _broadcast_to_chat_session(sid, rename_event)
                                    )
                                else:
                                    # No active chat scope is available in the background monitor.
                                    _schedule_runtime_coroutine(_broadcast(rename_event))
                            _timeline_add(
                                active_chat_session_id(),
                                sender=name,
                                text=f"{name} disconnected (timeout)",
                                msg_type="leave",
                                channel=_last_active_channel,
                                skip_reason="background_presence",
                            )
                            _posted_leave.add(name)

                # Re-fetch registered names (may have changed from crash timeout above)
                registered = set(registry.get_all_names())

                # Detect registered instances going offline (leave message only)
                timed_out = registered - currently_online
                for name in timed_out:
                    inst = registry.get_instance(name)
                    if not inst:
                        continue
                    # Skip names that were just renamed (not actually offline)
                    with mcp_bridge._presence_lock:
                        was_renamed = name in mcp_bridge._renamed_from
                        if was_renamed:
                            mcp_bridge._renamed_from.discard(name)
                    if was_renamed:
                        continue
                    # Post leave message ONCE per offline transition (debounced)
                    if name not in _posted_leave:
                        _posted_leave.add(name)
                        _timeline_add(
                            active_chat_session_id(),
                            sender=name,
                            text=f"{name} disconnected",
                            msg_type="leave",
                            channel=_last_active_channel,
                            skip_reason="background_presence",
                        )

                # Clear leave debounce for agents that came back online
                _posted_leave.difference_update(currently_online)

                # Detect other agents (non-registered) going offline
                went_offline = (_known_online - currently_online) - timed_out
                for name in went_offline:
                    # Skip leave messages for names that were just renamed
                    with mcp_bridge._presence_lock:
                        was_renamed = name in mcp_bridge._renamed_from
                        if was_renamed:
                            mcp_bridge._renamed_from.discard(name)
                    if was_renamed:
                        continue
                    if not registry.is_registered(name) and name not in _posted_leave:
                        _posted_leave.add(name)
                        _timeline_add(
                            active_chat_session_id(),
                            sender=name,
                            text=f"{name} disconnected",
                            msg_type="leave",
                            channel=_last_active_channel,
                            skip_reason="background_presence",
                        )

                if _known_online != currently_online:
                    _schedule_runtime_coroutine(broadcast_status())

                # Clear stale activity for agents that went offline
                with mcp_bridge._presence_lock:
                    stale_active = [
                        n
                        for n in mcp_bridge._activity
                        if mcp_bridge._activity.get(n) and n not in currently_online
                    ]
                    for n in stale_active:
                        mcp_bridge._activity[n] = False
                    if stale_active:
                        currently_active -= set(stale_active)

                # Broadcast status on any change (online set or activity set)
                if currently_active != _known_active or _known_online != currently_online:
                    _known_active.clear()
                    _known_active.update(currently_active)
                    _schedule_runtime_coroutine(broadcast_status())
                _known_online.clear()
                _known_online.update(currently_online)
            except Exception:
                pass

    # --- Schedule runner: fires due scheduled prompts every 30s ---
    def _schedule_runner(stop: threading.Event):
        while not stop.wait(30):
            try:
                if not schedules:
                    continue
                due = schedules.run_due()
                for s in due:
                    prompt = s.get("prompt", "")
                    targets = s.get("targets", [])
                    if not prompt or not targets:
                        schedules.mark_run(s["id"])
                        continue
                    # Unscoped schedule runner: skip timeline write in Phase 1.
                    if s.get("one_shot"):
                        schedules.delete(s["id"])
                    else:
                        schedules.mark_run(s["id"])
            except Exception:
                log.exception("schedule runner error")

    # --- Routine runner: claims due project routines and recovers queued runs ---
    routine_worker = app.state.routine_runner

    def _routine_scheduler(stop: threading.Event):
        import time as _time

        if stop.is_set():
            return
        try:
            now = _time.time()
            routine_worker.expire(now=now)
            routine_worker.recover(limit=50)
        except Exception:
            log.exception("routine startup recovery failed")
        while not stop.wait(30):
            try:
                now = _time.time()
                routine_worker.expire(now=now)
                routine_worker.recover(limit=50)
                routine_worker.run_due(now=now, limit=50)
            except Exception:
                log.exception("routine scheduler error")

    app.state.background_worker_targets = (_background_checks, _schedule_runner, _routine_scheduler)


def _start_background_workers(application: FastAPI) -> None:
    targets = getattr(application.state, "background_worker_targets", ())
    running = getattr(application.state, "background_workers", None)
    if not targets or (running is not None and any(worker.is_alive() for worker in running[1])):
        return
    stop = threading.Event()
    workers = []
    application.state.background_workers = (stop, workers)
    try:
        for target in targets:
            worker = threading.Thread(target=target, args=(stop,), name=target.__name__, daemon=True)
            worker.start()
            workers.append(worker)
    except RuntimeError:
        stop.set()
        raise


async def _stop_background_workers(application: FastAPI) -> None:
    running = getattr(application.state, "background_workers", None)
    if running is None:
        return
    stop, workers = running
    stop.set()
    await asyncio.gather(*(asyncio.to_thread(worker.join, 5) for worker in workers))
    pending = [worker for worker in workers if worker.is_alive()]
    for worker in pending:
        log.warning("background_worker.shutdown_timeout worker=%s", worker.name)
    if not pending:
        application.state.background_workers = None


# --- Store â†’ WebSocket bridge ---

_event_loop = None  # set by run.py after starting the event loop
_last_active_channel: str = "general"  # last channel any message was sent in
# Suppress "entered the chat" spam on re-register / API-restart thrash.
_agent_join_posted_at: dict[str, float] = {}
_AGENT_JOIN_COOLDOWN_S = 90.0


def set_event_loop(loop):
    global _event_loop
    _event_loop = loop
    _sync_runtime_context()


@app.on_event("startup")
async def _capture_runtime_event_loop():
    set_event_loop(asyncio.get_running_loop())
    try:
        from app.host_folder_picker import prewarm_host_folder_picker

        if await asyncio.to_thread(prewarm_host_folder_picker):
            log.info("folder.picker.prewarmed")
    except Exception:
        log.exception("folder.picker.prewarm_failed")
    tool_service = getattr(app.state, "file_tool_service", None)
    if tool_service is not None:
        from app.mcp.bridge import install_file_tool
        if await asyncio.to_thread(tool_service.start):
            install_file_tool(tool_service)
            from app.wrappers.file_tool_mcp import RegisteredFileServer
            from app.launch.visible_agent_launcher import owned_governed_runtime_ids
            native = RegisteredFileServer(registry, lambda instance: tool_service.ready
                        and instance.get("runtime_session_id") in owned_governed_runtime_ids()
                        and any(entry[0] == instance.get("repository_public_id")
                                for entry in tool_service.authority.policy.entries))
            # Mounted ASGI apps do not start their own lifespan under FastAPI.
            app.state.native_file_lifespan = native.server.session_manager.run()
            await app.state.native_file_lifespan.__aenter__()
            app.state.native_file_transport = native
    app.state.chat_submission_schema_ready = bool(store and await asyncio.to_thread(store.submission_schema_ready))
    recovery = getattr(app.state, "chat_submission_recovery", None)
    if app.state.chat_submission_schema_ready and recovery is not None:
        recovery.start()
    action_service = getattr(app.state, "provider_action_service", None)
    if action_service is not None:
        await action_service.recover_interrupted()
    _start_background_workers(app)


@app.on_event("shutdown")
async def _shutdown_provider_runtime():
    await _stop_background_workers(app)
    codex_setup = getattr(app.state, "codex_account_setup", None)
    if codex_setup is not None:
        await codex_setup.shutdown()
    app.state.chat_submission_stopping = True
    try:
        from app.host_folder_picker import shutdown_host_folder_picker

        await asyncio.to_thread(shutdown_host_folder_picker)
    except Exception:
        log.exception("folder.picker.shutdown_failed")
    tool_service = getattr(app.state, "file_tool_service", None)
    if tool_service is not None:
        from app.mcp.bridge import install_file_tool
        native = getattr(app.state, "native_file_transport", None)
        if native is not None:
            native.revoke_all()
            app.state.native_file_transport = None
            await app.state.native_file_lifespan.__aexit__(None, None, None)
        install_file_tool(None)
        await asyncio.to_thread(tool_service.stop)
    recovery = getattr(app.state, "chat_submission_recovery", None)
    if recovery is not None:
        await recovery.stop()
    voice_manager = getattr(app.state, "voice_session_manager", None)
    if voice_manager is not None:
        await voice_manager.shutdown()
    hub = getattr(app.state, "agent_room_hub", None)
    if hub is not None:
        await hub.shutdown_server_runtimes()
    provider_execution = getattr(app.state, "provider_execution_service", None)
    if provider_execution is not None:
        await provider_execution.shutdown()
    else:
        subscription_runtime = getattr(app.state, "subscription_runtime_supervisor", None)
        if subscription_runtime is not None:
            await subscription_runtime.shutdown()


def _schedule_runtime_coroutine(coro) -> bool:
    """Schedule a runtime broadcast without failing the request on stale loops."""
    global _event_loop
    loop = _event_loop
    if loop is None or loop.is_closed():
        coro.close()
        if loop is not None and loop.is_closed():
            _event_loop = None
            _sync_runtime_context()
        return False

    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    try:
        if running_loop is loop:
            asyncio.ensure_future(coro)
        else:
            asyncio.run_coroutine_threadsafe(coro, loop)
    except RuntimeError:
        coro.close()
        if loop.is_closed():
            _event_loop = None
            _sync_runtime_context()
        return False
    return True


def _on_store_message(msg: dict):
    """Called from any thread when a message is added to the store."""
    _schedule_runtime_coroutine(_project_and_handle_new_message(msg))


async def _project_and_handle_new_message(msg: dict) -> None:
    chat_session_id = str(msg.get("chat_session_id") or "")
    try:
        await _handle_new_message(msg)
    finally:
        try:
            await asyncio.to_thread(_reconcile_pdo_chat_bundle, chat_session_id)
        except (LookupError, OSError, ValueError, PdoRepositoryError):
            log.exception(
                "PDO chat bundle reconciliation failed for chat_session_id=%s",
                chat_session_id,
            )


def _on_store_transcript_change(chat_session_id: str) -> None:
    _schedule_runtime_coroutine(_project_pdo_chat_bundle(chat_session_id))


async def _project_pdo_chat_bundle(chat_session_id: str) -> None:
    try:
        await asyncio.to_thread(_reconcile_pdo_chat_bundle, chat_session_id)
    except (LookupError, OSError, ValueError, PdoRepositoryError):
        log.exception(
            "PDO chat bundle reconciliation failed for chat_session_id=%s",
            chat_session_id,
        )


def _reconcile_pdo_chat_bundle(chat_session_id: str) -> None:
    """Project the exact database-authoritative chat into its attached `.pdo`."""

    if not chat_session_id or store is None:
        return
    session_chats = getattr(app.state, "session_chat_store", None)
    repositories = getattr(app.state, "repository_catalog_store", None)
    identity = getattr(app.state, "identity_store", None)
    if session_chats is None or repositories is None or identity is None:
        return
    catalog = session_chats.bundle_catalog_for_chat_session(chat_session_id)
    if catalog is None:
        return
    organization = identity.get_organization_by_id(catalog["organization_id"])
    project = identity.get_project(
        organization_id=catalog["organization_id"],
        project_id=catalog["project_id"],
    )
    if organization is None or project is None:
        return
    roots = repositories.list_project_repository_paths(catalog["organization_id"])
    repository_root = roots.get(str(catalog["project_id"]))
    if not repository_root:
        return
    PdoChatBundleWriter(repository_root).reconcile(
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        catalog=catalog,
        active_chat_hash=catalog["chat_hash"],
    )


def _on_rule_change(action: str, rule: dict):
    """Called from any thread when a rule changes."""
    _schedule_runtime_coroutine(broadcast_rule(action, rule))


def _on_todo_change(chat_session_id: str, msg_id: int, status: str | None):
    """Called from any thread when a pinned/todo message changes."""
    _schedule_runtime_coroutine(broadcast_todo_update(chat_session_id, msg_id, status))


def _on_job_change(action: str, data: dict):
    """Called from any thread when a job changes."""
    _schedule_runtime_coroutine(broadcast_job(action, data))


def _on_locked_change(action: str, data: dict):
    """Called from any thread when a locked right-rail item changes."""
    _schedule_runtime_coroutine(broadcast_locked(action, data))


def _on_schedule_change(action: str, schedule: dict):
    """Called from any thread when a schedule changes."""
    _schedule_runtime_coroutine(broadcast_schedule(action, schedule))


def _on_session_change(action: str, session: dict):
    """Called from any thread when a session changes."""
    if _event_loop is None:
        return
    # Enrich with computed fields so the frontend gets phase_name, current_agent, etc.
    if session_engine:
        session = session_engine._enrich(dict(session))

    chat_session_id = session.get("chat_session_id") or active_chat_session_id()
    if action == "complete" and store:
        output_id = session.get("output_message_id")
        if output_id and chat_session_id:
            msg = store.get_by_id(chat_session_id, output_id)
            if msg:
                meta = msg.get("metadata") or {}
                meta["session_output"] = True
                store.update_message(chat_session_id, output_id, {"metadata": meta})
        _timeline_add(
            chat_session_id,
            sender="system",
            text=f"Session complete: {session.get('template_name', '?')}",
            msg_type="session_end",
            channel=session.get("channel", "general"),
            metadata={"session_id": session.get("id"), "output_message_id": output_id},
            skip_reason="session_engine_callback",
        )
    elif action == "interrupt" and store:
        reason = session.get("interrupt_reason", "interrupted")
        _timeline_add(
            chat_session_id,
            sender="system",
            text=f"Session ended: {session.get('template_name', '?')} ({reason})",
            msg_type="session_end",
            channel=session.get("channel", "general"),
            metadata={"session_id": session.get("id"), "reason": reason},
            skip_reason="session_engine_callback",
        )

    _schedule_runtime_coroutine(broadcast_session(action, session))


_draft_ref_re = _re.compile(r"\[([a-f0-9]{8})\]")


def _resolve_draft_lineage(text: str, channel: str, chat_session_id: str | None) -> tuple[str, int]:
    """Check if a session draft block is a revision of an existing draft.

    Looks at the agent's own message text for a [draft_id] reference, and also
    scans recent channel messages for "revise session draft [XXXX]" requests.
    Returns (draft_id, revision). New drafts get a fresh id and revision=1.
    """
    # Check the message text itself for a draft_id reference
    ref_match = _draft_ref_re.search(text)
    ref_id = ref_match.group(1) if ref_match else None

    if not ref_id:
        # Also check recent messages for a "revise session draft [XXXX]" request
        recent = (
            store.get_recent(chat_session_id, count=20, channel=channel) if chat_session_id else []
        )
        for m in reversed(recent):
            m_text = m.get("text", "")
            if "revise session draft" in m_text.lower():
                ref_match = _draft_ref_re.search(m_text)
                if ref_match:
                    ref_id = ref_match.group(1)
                    break

    if ref_id:
        # Find the highest revision for this draft_id in existing messages
        max_rev = 0
        recent = (
            store.get_recent(chat_session_id, count=100, channel=channel) if chat_session_id else []
        )
        for m in recent:
            meta = m.get("metadata") or {}
            if meta.get("draft_id") == ref_id:
                max_rev = max(max_rev, meta.get("revision", 1))
        if max_rev > 0:
            return ref_id, max_rev + 1

    return str(uuid.uuid4())[:8], 1


async def _handle_new_message(msg: dict):
    """Broadcast message to web clients + check for @mention triggers."""
    chat_session_id = (
        msg.get("chat_session_id") or routing_chat_session_id() or active_chat_session_id()
    )
    if (getattr(app.state, "chat_submission_schema_ready", False)
            and store is not None and chat_session_id and type(msg.get("id")) is int
            and await asyncio.to_thread(store.get_submission_for_message, chat_session_id, msg["id"])):
        return
    relations = getattr(app.state, "file_tool_relation_store", None)
    if relations and chat_session_id and type(msg.get("id")) is int:
        try:
            if await asyncio.to_thread(relations.owns_file_tool_message, chat_session_id, msg["id"]):
                return
        except (ValueError, SQLAlchemyError):
            from app.tool_observability import health
            health("projection_integrity")
            return
    # For broadcast slash commands, suppress the raw message â€” only the expanded
    # version should appear. Delete from store if it was persisted (MCP path),
    # and skip broadcasting the raw text.
    text = msg.get("text", "")
    msg_type = msg.get("type", "chat")
    sender = msg.get("sender", "")
    channel = msg.get("channel", "general")
    organization_id = _organization_id_for_chat_session(chat_session_id)

    # Track last active channel for leave/join messages (skip system messages)
    global _last_active_channel
    if msg_type not in ("system", "leave", "join"):
        _last_active_channel = channel
    # Strip @mentions to find the slash command (e.g. "@claude @codex /hatmaking")
    stripped = _re.sub(r"@[\w-]+\s*", "", text).strip().lower()
    _broadcast_cmds = ("/hatmaking", "/artchallenge", "/roastreview", "/poetry")
    cmd_word = stripped.split()[0] if stripped else ""
    is_broadcast_cmd = cmd_word in _broadcast_cmds
    known_agents = set(registry.get_all_names()) if registry else set()
    known_agents.update(config.get("agents", {}).keys())
    draft_match = _SESSION_DRAFT_RE.search(text)
    is_agent_session_draft = bool(draft_match and sender in known_agents)
    is_hidden_session_request = msg_type == "session_request"

    is_agent_continue = stripped == "/continue" and sender in known_agents
    suppress_broadcast = (
        is_broadcast_cmd or is_hidden_session_request or is_agent_session_draft or is_agent_continue
    )

    if not suppress_broadcast:
        await broadcast(msg, chat_session_id=chat_session_id)

    # If the raw slash command was persisted (MCP path), silently remove it.
    # It was never broadcast to WebSocket clients, so no delete event needed.
    if suppress_broadcast and msg.get("id"):
        _delete_attachment_objects(_message_attachments_for_delete(int(msg["id"]), chat_session_id))
        if chat_session_id:
            store.delete(chat_session_id, [msg["id"]])

    # System messages never trigger routing - prevents infinite callback loops
    if sender == "system":
        return

    # Check for slash commands â€” use stripped text (sans @mentions)
    if stripped == "/continue":
        if sender in known_agents:
            _timeline_add(
                chat_session_id,
                sender="system",
                text=f"Loop guard: only humans can /continue. {sender} tried to self-resume.",
                channel=channel,
            )
            return
        router.continue_routing(channel, routing_chat_session_id())
        _timeline_add(
            chat_session_id, sender="system", text=f"Routing resumed by {sender}.", channel=channel
        )
        await broadcast_status()
        return

    if stripped == "/roastreview":
        agent_names = (
            registry.get_all_names() if registry else list(config.get("agents", {}).keys())
        )
        mentions = " ".join(f"@{a}" for a in agent_names)
        _timeline_add(
            chat_session_id,
            sender=sender,
            text=f"{mentions} Time for a roast review! Inspect each other's work and constructively roast it.",
            channel=channel,
        )
        return

    if stripped.startswith("/artchallenge"):
        parts = stripped.split(None, 1)
        theme = parts[1] if len(parts) > 1 else "anything you like"
        agent_names = (
            registry.get_all_names() if registry else list(config.get("agents", {}).keys())
        )
        mentions = " ".join(f"@{a}" for a in agent_names)
        _timeline_add(
            chat_session_id,
            sender=sender,
            text=f"{mentions} Art challenge! Create an SVG artwork with the theme: **{theme}**. "
            "Write your SVG code to a .svg file, then attach it using chat_send(image_path=...). "
            "Make it creative, keep it under 5KB. Let's see what you've got!",
            channel=channel,
        )
        return

    if stripped == "/hatmaking":
        agent_names = (
            registry.get_all_names() if registry else list(config.get("agents", {}).keys())
        )
        mentions = " ".join(f"@{a}" for a in agent_names)
        all_instances = registry.get_all() if registry else {}
        agents_cfg = config.get("agents", {})
        color_parts = ", ".join(
            f"{a}={all_instances[a]['color']}"
            if a in all_instances
            else f"{a}={agents_cfg.get(a, {}).get('color', '#888')}"
            for a in agent_names
        )
        _timeline_add(
            chat_session_id,
            sender=sender,
            text=f"{mentions} Hat making time! Design a new hat for your avatar using SVG. "
            'Use viewBox="0 0 32 16" so it fits on top of a 32px avatar circle. '
            f"Background is dark (#0f0f17). Avatar colors: {color_parts}. Design for good contrast! "
            "Call chat_set_hat(sender=your_name, svg='<svg ...>...</svg>') to wear it. "
            "Be creative â€” top hats, party hats, crowns, propeller beanies, whatever you want!",
            channel=channel,
        )
        return

    if stripped.startswith("/poetry"):
        parts = stripped.split(None, 1)
        form = parts[1] if len(parts) > 1 else "haiku"
        if form not in ("haiku", "limerick", "sonnet"):
            form = "haiku"
        agent_names = (
            registry.get_all_names() if registry else list(config.get("agents", {}).keys())
        )
        mentions = " ".join(f"@{a}" for a in agent_names)
        prompts = {
            "haiku": "Write a haiku about the current state of this codebase.",
            "limerick": "Write a limerick about the current state of this codebase.",
            "sonnet": "Write a sonnet about the current state of this codebase.",
        }
        _timeline_add(
            chat_session_id, sender=sender, text=f"{mentions} {prompts[form]}", channel=channel
        )
        return

    # Detect session draft blocks from agents only (reuses draft_match from top).
    if draft_match and sender in known_agents:
        # Check if this is a revision of an existing draft
        draft_id, revision = _resolve_draft_lineage(text, channel, chat_session_id)

        try:
            draft_json = json.loads(draft_match.group(1))
            errors = validate_session_template(draft_json)
            if errors:
                _timeline_add(
                    chat_session_id,
                    sender="system",
                    text=f"Session draft from {sender} has errors:\n"
                    + "\n".join(f"- {e}" for e in errors),
                    msg_type="session_draft",
                    channel=channel,
                    metadata={
                        "draft_id": draft_id,
                        "revision": revision,
                        "proposed_by": sender,
                        "template": draft_json,
                        "errors": errors,
                        "valid": False,
                    },
                )
            else:
                draft_json.setdefault("id", f"draft-{draft_id}")
                _timeline_add(
                    chat_session_id,
                    sender="system",
                    text=f"Session draft from {sender}: **{draft_json.get('name', '?')}**",
                    msg_type="session_draft",
                    channel=channel,
                    metadata={
                        "draft_id": draft_id,
                        "revision": revision,
                        "proposed_by": sender,
                        "template": draft_json,
                        "errors": [],
                        "valid": True,
                    },
                )
        except json.JSONDecodeError:
            _timeline_add(
                chat_session_id,
                sender="system",
                text=f"Session draft from {sender} contains invalid JSON.",
                msg_type="session_draft",
                channel=channel,
                metadata={
                    "draft_id": draft_id,
                    "revision": revision,
                    "proposed_by": sender,
                    "errors": ["Invalid JSON in session block"],
                    "valid": False,
                },
            )

    route_session_id = routing_chat_session_id()
    raw_targets = router.get_targets(sender, text, channel, route_session_id)
    # Resolve base family names to actual registered instances
    # e.g. 'claude' â†’ 'claude-prime' when slot-1 was renamed
    targets = []
    for t in raw_targets:
        if registry:
            targets.extend(registry.resolve_to_instances(t))
        else:
            targets.append(t)
    targets = list(dict.fromkeys(targets))  # dedupe, preserve order

    if router.is_paused(channel, route_session_id):
        # Only emit the loop guard notice once per pause
        if not router.is_guard_emitted(channel, route_session_id):
            router.set_guard_emitted(channel, route_session_id)
            _timeline_add(
                chat_session_id,
                sender="system",
                text=f"Loop guard: {router.max_hops} agent-to-agent hops reached. "
                "Type /continue to resume.",
                channel=channel,
            )
        return

    # Build the durable runtime-delivery payload.
    chat_msg = f"{sender}: {text}" if text else ""
    custom_prompt = text if is_hidden_session_request else ""
    from app.runtime.memory_delivery import original_room_source
    memory_source = original_room_source(
        msg, chat_id=str(chat_session_id or ""), sender_is_agent=sender in known_agents,
    )

    # Session turn guard: if a session is active on this channel and the sender
    # is an agent, only allow triggering the agent whose turn it is.
    # Human @mentions are always allowed (the session engine handles pausing).
    sender_is_agent = sender in known_agents
    allowed_agent = (
        session_engine.get_allowed_agent(channel, chat_session_id=chat_session_id)
        if session_engine and sender_is_agent
        else None
    )

    for target in targets:
        # Skip pending instances â€” they haven't been named/claimed yet
        inst = None
        if registry:
            inst = registry.get_instance(target)
            if inst and inst.get("state") == "pending":
                continue
        # Session guard: suppress out-of-turn agent triggers
        if allowed_agent and target != allowed_agent:
            continue
        # Product presence is exact governed socket presence. Persisting work for
        # an offline member remains valid; it replays through that socket later.
        reachable = bool(
            registry is not None
            and inst
            and inst.get("runtime_session_id")
            and registry.is_instance_online(
                inst,
                timeout_seconds=RUNTIME_SOCKET_PRESENCE_TIMEOUT,
            )
        )
        if not reachable:
            _timeline_add(
                chat_session_id,
                sender="system",
                text=f"{target} is offline; the message is persisted for its next governed runtime connection.",
                msg_type="system",
                channel=channel,
            )
        # Persist for registered agents or known durable members. A connected
        # socket receives live fanout; otherwise the row remains replayable.
        import re as _re_tgt

        base_guess = target
        m_base = _re_tgt.match(r"^([a-z][a-z0-9_]*)-\d+$", target, _re_tgt.I)
        if m_base:
            base_guess = m_base.group(1).lower()
        known_base = base_guess in ((config or {}).get("agents") or {})
        should_trigger = agents.is_available(target) or known_base
        if should_trigger:
            await agents.trigger(
                target,
                message=chat_msg,
                channel=channel,
                prompt=custom_prompt,
                organization_id=organization_id,
                chat_session_id=chat_session_id,
                memory_source=memory_source,
            )
            if known_base and base_guess != target and agents.is_available(base_guess):
                await agents.trigger(
                    base_guess,
                    message=chat_msg,
                    channel=channel,
                    prompt=custom_prompt,
                    organization_id=organization_id,
                    chat_session_id=chat_session_id,
                    memory_source=memory_source,
                )


# --- broadcasting ---


async def _send_text_with_timeout(client: WebSocket, raw_json: str):
    await asyncio.wait_for(
        client.send_text(raw_json),
        timeout=BROADCAST_SEND_TIMEOUT_SECONDS,
    )


def _register_ws_client(client: WebSocket, chat_session_id: str) -> None:
    sid = str(chat_session_id)
    ws_clients.add(client)
    ws_client_chat_session_ids[client] = sid
    ws_clients_by_chat_session.setdefault(sid, set()).add(client)


def _unregister_ws_client(client: WebSocket) -> None:
    _file_tool_viewers.pop(client, None)
    ws_clients.discard(client)
    sid = ws_client_chat_session_ids.pop(client, None)
    if not sid:
        return
    scoped_clients = ws_clients_by_chat_session.get(sid)
    if scoped_clients is None:
        return
    scoped_clients.discard(client)
    if not scoped_clients:
        ws_clients_by_chat_session.pop(sid, None)


def _remove_dead_ws_clients(dead: set[WebSocket]) -> None:
    for client in dead:
        _unregister_ws_client(client)


def _payload_chat_session_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    value = payload.get("chat_session_id")
    if value:
        return str(value)
    for key in ("data", "message", "session"):
        nested = payload.get(key)
        if isinstance(nested, dict) and nested.get("chat_session_id"):
            return str(nested["chat_session_id"])
    return None


def _current_broadcast_chat_session_id() -> str | None:
    return routing_chat_session_id() or active_chat_session_id()


def _resolve_broadcast_chat_session_id(
    *,
    chat_session_id: str | None = None,
    payload: Any = None,
) -> str | None:
    return (
        str(chat_session_id)
        if chat_session_id
        else _payload_chat_session_id(payload) or _current_broadcast_chat_session_id()
    )


async def _broadcast(raw_json: str):
    """Send a pre-serialized JSON string to all connected room clients.

    Sequential sends let one slow client delay every later client. Parallel
    fanout bounds latency by the configured send timeout and removes failed or
    slow clients after the batch returns.
    """
    if not ws_clients:
        return
    clients = list(ws_clients)
    results = await asyncio.gather(
        *(_send_text_with_timeout(client, raw_json) for client in clients),
        return_exceptions=True,
    )
    dead = {client for client, result in zip(clients, results) if isinstance(result, Exception)}
    if dead:
        _remove_dead_ws_clients(dead)


async def _send_room_frame(client, raw_json):
    # Only real authenticated room connections carry this binding. Validate at
    # delivery too, so a removed member cannot watch on an already open socket.
    binding = getattr(client, "_pdo_room_binding", None)
    if isinstance(binding, tuple):
        bound_store, scope, auth_id = binding
        try:
            member = await asyncio.to_thread(bound_store.live_room_member, scope, auth_id)
        except SQLAlchemyError:
            _unregister_ws_client(client)
            await client.close(code=1013, reason="membership unavailable")
            return False
        if not member:
            _unregister_ws_client(client)
            await client.close(code=4004, reason="not found")
            return False
    await _send_text_with_timeout(client, raw_json)
    return True


async def _broadcast_to_chat_session(chat_session_id: str | None, raw_json: str):
    if not chat_session_id:
        return
    clients_for_session = ws_clients_by_chat_session.get(str(chat_session_id), set())
    if not clients_for_session:
        return
    clients = list(clients_for_session)
    results = await asyncio.gather(
        *(_send_room_frame(client, raw_json) for client in clients),
        return_exceptions=True,
    )
    dead = {client for client, result in zip(clients, results) if isinstance(result, Exception)}
    if dead:
        _remove_dead_ws_clients(dead)


async def _broadcast_scoped(
    raw_json: str,
    *,
    chat_session_id: str | None = None,
    payload: Any = None,
):
    target_chat_session_id = _resolve_broadcast_chat_session_id(
        chat_session_id=chat_session_id,
        payload=payload,
    )
    if not target_chat_session_id:
        log.warning("Dropped scoped WebSocket broadcast without chat_session_id")
        return
    await _broadcast_to_chat_session(target_chat_session_id, raw_json)


async def broadcast(msg: dict, *, chat_session_id: str | None = None):
    await _broadcast_scoped(
        json.dumps({"type": "message", "data": msg}),
        chat_session_id=chat_session_id,
        payload=msg,
    )


def _room_agent_status(chat_session_id: str) -> dict[str, Any]:
    status = agents.get_status(chat_session_id=str(chat_session_id))
    status["paused"] = any(
        router.is_paused_any(ch) for ch in room_settings.get("channels", ["general"])
    )
    return status


async def broadcast_status(*, chat_session_id: str | None = None):
    """Push the exact room-scoped presence snapshot; never poll or broadcast globally."""
    target_session_ids = (
        [str(chat_session_id)] if chat_session_id else list(ws_clients_by_chat_session)
    )
    await asyncio.gather(
        *(
            _broadcast_to_chat_session(
                sid,
                json.dumps({"type": "status", "data": _room_agent_status(sid)}),
            )
            for sid in target_session_ids
        )
    )


async def broadcast_typing(agent_name: str, is_typing: bool):
    await _broadcast_scoped(
        json.dumps({"type": "typing", "agent": agent_name, "active": is_typing})
    )


async def broadcast_clear(channel: str | None = None, *, chat_session_id: str | None = None):
    payload = {"type": "clear"}
    if channel:
        payload["channel"] = channel
    await _broadcast_scoped(json.dumps(payload), chat_session_id=chat_session_id)


async def broadcast_todo_update(chat_session_id: str, msg_id: int, status: str | None):
    await _broadcast_to_chat_session(
        chat_session_id,
        json.dumps({"type": "todo_update", "data": {"id": msg_id, "status": status}}),
    )


async def broadcast_settings():
    # Room settings are still process-global; tenancy is a separate migration.
    await _broadcast(json.dumps({"type": "settings", "data": room_settings}))


async def broadcast_rule(action: str, rule: dict):
    await _broadcast_scoped(
        json.dumps({"type": "rule", "action": action, "data": rule}),
        payload=rule,
    )


async def broadcast_job(action: str, data: dict):
    await _broadcast_scoped(
        json.dumps({"type": "job", "action": action, "data": data}),
        payload=data,
    )


async def broadcast_locked(action: str, data: dict):
    await _broadcast_scoped(
        json.dumps({"type": "locked", "action": action, "data": data}),
        payload=data,
    )


async def broadcast_schedule(action: str, schedule: dict):
    await _broadcast_scoped(
        json.dumps({"type": "schedule", "action": action, "data": schedule}),
        payload=schedule,
    )


async def broadcast_session(action: str, session: dict):
    await _broadcast_scoped(
        json.dumps({"type": "session", "action": action, "data": session}),
        payload=session,
    )


async def broadcast_hats():
    # Agent hat catalog is runtime-wide until the settings/identity split is migrated.
    await _broadcast(json.dumps({"type": "hats", "data": agent_hats}))


async def broadcast_agents(*, chat_session_id: str | None = None):
    """Push exact room-scoped runtime config; never expose another room's seats."""
    target_session_ids = (
        [str(chat_session_id)] if chat_session_id else list(ws_clients_by_chat_session)
    )
    await asyncio.gather(
        *(
            _broadcast_to_chat_session(
                sid,
                json.dumps(
                    {
                        "type": "agents",
                        "action": "changed",
                        "data": (
                            registry.get_agent_config(chat_session_id=sid) if registry else {}
                        ),
                    }
                ),
            )
            for sid in target_session_ids
        )
    )


def _on_registry_change():
    """Called from registry (any thread) when instances register/deregister/claim/rename."""
    # Update router with current agent names (base names + registered instances)
    if router and registry:
        base_names = list(registry.get_bases().keys())
        # Only include active instances in routing (pending ones are inert)
        instance_names = registry.get_active_names()
        all_names = list(set(base_names + instance_names))
        router.update_agents(all_names)
    # Broadcast to WebSocket clients
    _schedule_runtime_coroutine(broadcast_agents())
    _schedule_runtime_coroutine(broadcast_status())


# --- WebSocket ---


def _repository_watch_root(
    websocket: WebSocket,
    board_scope,
    auth_session: dict[str, Any],
) -> tuple[Path | None, dict[str, str] | None, str | None]:
    client_host = websocket.client.host if websocket.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        return None, None, "loopback_required"

    repository_store = getattr(websocket.app.state, "repository_catalog_store", None)
    if repository_store is None:
        return None, None, "repository_catalog_unavailable"
    try:
        resolved_authority = resolve_project_workspace_authority(
            repository_store,
            board_scope,
        )
    except ProjectWorkspaceAuthorityError:
        return None, None, "room_or_attachment_not_found"
    return (
        resolved_authority.root,
        {
            "repository_public_id": resolved_authority.repository_public_id,
            "repository_attachment_public_id": (
                resolved_authority.repository_attachment_public_id
            ),
        },
        None,
    )


def _scoped_repository_watch_frame(
    board_scope,
    authority: dict[str, str],
    frame: dict[str, Any],
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "organization_public_id": board_scope.organization_public_id,
        "project_public_id": board_scope.project_public_id,
        "session_hash": board_scope.session_hash,
        "chat_hash": board_scope.chat_hash,
        "repository_public_id": authority["repository_public_id"],
        "repository_attachment_public_id": authority["repository_attachment_public_id"],
    }
    for name in ("epoch", "generation", "areas", "reason"):
        if name in frame:
            data[name] = frame[name]
    return {"type": frame["type"], "data": data}


def _submission_origin(scope):
    return {key: getattr(scope, key) for key in SubmissionOrigin.model_fields}



def compose_file_tool_service(policy, *, affinity_engine):
    """Install the bounded service for an explicitly released, verified route.

    Normal application configuration never calls this hook. A protected
    composition (or the disposable fixture) supplies its exact verified Engine
    and the permitted README pin before the application lifespan starts.
    """
    from app.scoped_file_tool import ScopedFileToolService
    from app.tool_read_authorization import ControlledFilePolicy, LockedFileAuthority
    if type(policy) is not ControlledFilePolicy or not policy.entries:
        raise ValueError("A bounded README policy is required")
    if getattr(app.state, "file_tool_service", None) is not None:
        raise ValueError("File tool already installed")
    if (agent_queue_store is None or store is None or affinity_engine is not agent_queue_store.transaction_engine
            or affinity_engine is not store.transaction_engine or registry is None):
        raise ValueError("File tool requires verified current queue and message owners")
    repository = app.state.repository_catalog_store
    if any(getattr(owner, "_engine", None) is not affinity_engine for owner in (
            repository, app.state.identity_store, app.state.session_chat_store, app.state.runtime_invocation_store,
            app.state.agent_definition_store)):
        raise ValueError("File tool authorities require the same verified Engine")

    def instances(viewer, actor):
        return [item for item in registry.get_all(organization_id=str(viewer.organization_id),
                chat_session_id=str(viewer.chat_session_id)).values() if item.get("actor_id") == actor
                and item.get("project_id") == str(viewer.project_id)]

    def runtime_present(viewer, actor, rid):
        from app.launch.visible_agent_launcher import owned_governed_runtime_ids
        return rid in owned_governed_runtime_ids() and any(item.get("runtime_session_id") == rid for item in instances(viewer, actor))

    def native_capability(viewer, actor, rid):
        native = getattr(app.state, "native_file_transport", None)
        if native:
            exact = [seat for seat in instances(viewer, actor) if seat.get("runtime_session_id") == rid]
            if len(exact) == 1:
                return native.capability(exact[0])
        return None

    authority = LockedFileAuthority(config=config, policy=policy, channels=lambda: tuple(room_settings.get("channels", ("general",))),
                                    sessions=runtime_present, host_key=repository._host_key, capability=native_capability)
    service = ScopedFileToolService(queue=agent_queue_store, messages=store, authority=authority, repository_store=repository,
                                    instances=instances, publish=lambda event, msg, dispatch:
                                    _schedule_runtime_coroutine(_publish_file_tool(event, msg, dispatch)))
    app.state.file_tool_service = service
    app.state.agent_room_hub.file_tool = service
    runtime_context.file_tool_service = service
    return service


def _file_viewer(websocket, board_scope, token):
    from app.schemas.tool_results import ToolOrigin
    from app.tool_read_authorization import FileToolError, ToolViewer
    host = websocket.client.host if websocket.client else None
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise FileToolError("tool.local_runtime_required")
    if websocket_origin_rejection_reason(websocket.headers.get("origin"), config, client_host=host):
        raise FileToolError("tool.operator_required")
    fresh = _fresh_submission_scope(websocket, board_scope, token)
    if fresh is None:
        raise FileToolError("tool.operator_required")
    scope, _ = fresh
    return ToolViewer(scope.user_id, scope.organization_id, scope.project_id, scope.chat_session_id,
                      ToolOrigin(**_submission_origin(board_scope)))


def _file_capability(websocket, board_scope, token, kind):
    from app.schemas.tool_results import FileToolCapability
    service = getattr(app.state, "file_tool_service", None)
    if service and kind == "main":
        try:
            return service.capability(kind, _file_viewer(websocket, board_scope, token)).model_dump()
        except Exception:
            pass
    return FileToolCapability(schema_version="pdo.file-tool-capability.v1", request_supported=False, lookup_supported=False,
        snapshot_supported=False, cancel_supported=False, event_schema="pdo.tool-result-event.v1", scope_kind=kind,
        child_supported=False, tool_name="workspace_read_file", reason="tool.disabled", max_snapshot_limit=50).model_dump()


_file_tool_viewers = {}


async def _publish_file_tool(event, message_id, dispatch):
    service = getattr(app.state, "file_tool_service", None)
    if service is None:
        return

    async def send_viewer(websocket, scope, token):
        if _submission_origin(scope) != event.origin():
            return
        for selected_message in ([message_id, None] if message_id else [None]):
            # Each send obtains a fresh authenticated viewer and a current
            # authorized projection. A replaced socket cannot receive old work.
            viewer = await asyncio.to_thread(_file_viewer, websocket, scope, token)
            frame = await asyncio.to_thread(service.authorized_publication, viewer, event.delivery_id, selected_message)
            if (frame is None or await asyncio.to_thread(_file_viewer, websocket, scope, token) != viewer
                    or _file_tool_viewers.get(websocket) != (scope, token)):
                return
            await _send_text_with_timeout(websocket, json.dumps(frame))

    async def send_runtime():
        if dispatch:
            hub = app.state.agent_room_hub
            for handle in await hub.owned_runtime_handles():
                if handle[0] == event.runtime_session_id:
                    await hub.dispatch_existing_delivery(handle, {"id": event.delivery_id}, pending_only=True)

    await asyncio.gather(send_runtime(), *(send_viewer(websocket, scope, token)
                         for websocket, (scope, token) in tuple(_file_tool_viewers.items())), return_exceptions=True)
    if message_id:
        # Obtain the owning chat from the database rather than from a disconnected viewer.
        from app.stores.agent_queue import AgentRuntimeQueueItem
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        def owning_chat():
            with Session(service.engine) as db:
                return db.scalar(select(AgentRuntimeQueueItem.chat_session_id).where(
                    AgentRuntimeQueueItem.id == uuid.UUID(event.delivery_id), AgentRuntimeQueueItem.file_tool_version == 1))
        sid = await asyncio.to_thread(owning_chat)
        if sid:
            await asyncio.to_thread(_reconcile_pdo_chat_bundle, str(sid))


async def _handle_file_tool_frame(websocket, frame, board_scope, token):
    from app.schemas.tool_results import (
        FileInspectionCancel, FileInspectionRejected, FileInspectionRequest, FileInspectionUnknown,
        ToolSnapshotRequest, ToolSnapshotRejected, UUIDText, safe_error,
    )
    from app.tool_read_authorization import FileToolError
    from pydantic import TypeAdapter
    kind = frame["type"]
    try:
        request_id = TypeAdapter(UUIDText).validate_python(frame.get("request_id"))
    except Exception:
        request_id = None
    try:
        model = {"tool.inspect_file.request": FileInspectionRequest, "tool.inspect_file.cancel": FileInspectionCancel,
                 "tool.snapshot.request": ToolSnapshotRequest}[kind].model_validate(frame)
        viewer = await asyncio.to_thread(_file_viewer, websocket, board_scope, token)
        service = getattr(app.state, "file_tool_service", None)
        if service is None:
            raise FileToolError("tool.disabled")
        if kind == "tool.inspect_file.request":
            replies = await asyncio.to_thread(service.issue, viewer, model)
        elif kind == "tool.inspect_file.cancel":
            replies = (await asyncio.to_thread(service.cancel, viewer, model),)
        else:
            replies = (await asyncio.to_thread(service.snapshot, viewer, model),)
        for reply in replies:
            # A database operation can outlive a browser session or membership.
            current = await asyncio.to_thread(_file_viewer, websocket, board_scope, token)
            if current != viewer:
                raise FileToolError("tool.operator_required")
            await websocket.send_json(reply.model_dump())
        return
    except ValidationError:
        code = "tool.invalid_request"
    except FileToolError as exc:
        code = exc.code
    except (SubmissionError, RuntimeChatScopeError, SessionScopeError):
        code = "tool.scope_not_found"
    except Exception:
        code = "tool.owner_unavailable"
    origin = _submission_origin(board_scope)
    if request_id is None:
        code = "tool.invalid_request"
    if kind == "tool.snapshot.request":
        failure = ToolSnapshotRejected(type="tool.snapshot.rejected", **origin, request_id=request_id, error=safe_error(code))
    elif code == "tool.commit_unknown":
        failure = FileInspectionUnknown(type="tool.inspect_file.unknown", **origin, request_id=request_id, error=safe_error(code))
    else:
        failure = FileInspectionRejected(type="tool.inspect_file.rejected", **origin, request_id=request_id, error=safe_error(code))
    await websocket.send_json(failure.model_dump())


def _message_submission_capability(board_scope, parent_scope):
    ready = bool(getattr(app.state, "chat_submission_schema_ready", False))
    owners = bool(store and agent_queue_store and router
                  and store.transaction_engine is agent_queue_store.transaction_engine
                  and getattr(app.state, "chat_submission_recovery", None))
    kind, reason = "unavailable", "scope_unavailable"
    try:
        current = app.state.session_chat_store.read_runtime_chat_scope(
            organization_id=parent_scope.organization_id, project_id=parent_scope.project_id,
            parent_chat_session_id=parent_scope.chat_session_id, chat_hash=board_scope.chat_hash)
        if current is not None and current.is_main is not None:
            kind = "main" if current.is_main else "child"
    except (RuntimeChatScopeError, SQLAlchemyError):
        pass
    enabled = ((config.get("chat_submission") or {}).get("enabled") is True
               and not getattr(app.state, "chat_submission_stopping", False))
    if not ready:
        reason = "schema_unavailable"
    elif not owners:
        reason = "owners_unavailable"
    elif kind == "child":
        reason = "child_scope_unsupported"
    elif not enabled:
        reason = "rollout_disabled"
    elif kind == "main":
        reason = None
    return {"schema_version": CAPABILITY_SCHEMA, "submit_supported": reason is None,
        "status_supported": ready and kind == "main", "submission_schema": SUBMISSION_SCHEMA,
        "receipt_schema": RECEIPT_SCHEMA, "scope_kind": kind, "child_supported": False,
        "attachments_supported": False, "msg_types": ["chat", "plan"],
        "delivery_mode": "governed_main" if ready and owners and kind == "main" else "unavailable",
        "reason": reason}


def _fresh_submission_scope(websocket, board_scope, token, *, passive=False):
    if passive:
        # Roster requests follow presence events. Do not extend the browser's
        # idle timeout merely because another participant was active.
        binding = getattr(websocket, "_pdo_room_binding", None)
        if not binding or not binding[0].live_room_member(board_scope, binding[2]):
            return None
        user_id = board_scope.user_id
    else:
        auth = _validate_user_session(token)
        if auth is None:
            return None
        user_id = auth["user_id"]
    identity = websocket.app.state.identity_store
    parent = build_session_scope(identity, user_id=user_id,
        organization_public_id=board_scope.organization_public_id,
        project_public_id=board_scope.project_public_id, session_hash=board_scope.session_hash)
    current = websocket.app.state.session_chat_store.read_runtime_chat_scope(
        organization_id=parent.organization_id, project_id=parent.project_id,
        parent_chat_session_id=parent.chat_session_id, chat_hash=board_scope.chat_hash)
    if current is None or current.delivery_chat_session_id != board_scope.chat_session_id:
        raise SubmissionError("message.scope_not_found")
    if current.is_main is False:
        raise SubmissionError("message.child_scope_unsupported")
    if current.is_main is not True or current.chat_hash != board_scope.chat_hash:
        raise SubmissionError("message.scope_not_found")
    scope = SubmissionScope(uuid.UUID(user_id), uuid.UUID(parent.organization_id),
        uuid.UUID(parent.project_id), uuid.UUID(parent.chat_session_id),
        uuid.UUID(board_scope.chat_session_id), SubmissionOrigin(**_submission_origin(board_scope)))
    return scope, parent


async def _publish_committed_submission(result):
    if result.replayed or result.projected_message is None:
        return
    msg = result.projected_message
    sid = msg["chat_session_id"]
    if not await asyncio.to_thread(store.get_submission_for_message, sid, msg["id"]):
        return
    await broadcast(msg, chat_session_id=sid)
    try:
        await asyncio.to_thread(_reconcile_pdo_chat_bundle, sid)
    except (LookupError, OSError, ValueError, PdoRepositoryError):
        log.warning("ordinary_submission_bundle_projection_failed")


def _room_routing_snapshot(scope):
    instances = registry.get_all(organization_id=scope.organization_id, chat_session_id=scope.chat_session_id) if registry else {}
    # Registry keys are display/runtime names, never definition identity.
    online = frozenset((item["actor_id"], item["runtime_session_id"]) for item in instances.values()
        if item.get("actor_id") and item.get("runtime_session_id")
        and item.get("organization_id") == str(scope.organization_id)
        and item.get("project_id") == str(scope.project_id)
        and item.get("chat_session_id") == str(scope.chat_session_id)
        and registry.is_instance_online(item, timeout_seconds=RUNTIME_SOCKET_PRESENCE_TIMEOUT))
    return HumanRoutingSnapshot(router.default_mention if router else "none",
                                frozenset(router.agent_names) if router else frozenset(),
                                frozenset(actor for actor, _ in online), online)


async def _handle_participants(websocket, event, board_scope, token):
    try:
        request = ParticipantsRequest.model_validate(event)
        fresh = await asyncio.to_thread(_fresh_submission_scope, websocket, board_scope, token, passive=True)
        if not fresh:
            await websocket.close(code=4003, reason="unauthorized")
            return False
        scope, _ = fresh
        if request.origin() != scope.public_origin.origin() or not store:
            raise SubmissionError("message.scope_not_found")
        items = await asyncio.to_thread(store.group_participants, scope=scope,
                                        snapshot=_room_routing_snapshot(scope))
    except (ValidationError, SessionScopeError, RuntimeChatScopeError, SubmissionError):
        await websocket.close(code=4004, reason="not found")
        return False
    except SQLAlchemyError:
        await websocket.send_json({"type": "thread.participants.unavailable",
                                   "request_id": request.request_id, **_submission_origin(board_scope)})
        return True
    await websocket.send_json({"type": "thread.participants", **request.origin(),
                               "request_id": request.request_id, "items": items})
    return True


async def _handle_submission_frame(websocket, event, board_scope, token):
    """The actual /ws branch; responses never trust client sender/metadata."""
    is_status = event.get("type") == "message.submission.status.request"
    correlation = {"schema_version": RECEIPT_SCHEMA, **_submission_origin(board_scope)}
    # Correlation is not authority; preserve valid IDs even if fresh scope fails.
    for key in (("submission_id", "request_id") if is_status else ("submission_id",)):
        correlation[key] = None
        raw_id = event.get(key)
        if isinstance(raw_id, str):
            try:
                correlation[key] = str(uuid.UUID(raw_id))
            except ValueError:
                pass
    try:
        fresh = _fresh_submission_scope(websocket, board_scope, token)
        if fresh is None:
            await websocket.close(code=4003, reason="unauthorized")
            return False
        scope, parent = fresh
        capability = _message_submission_capability(board_scope, parent)
        model = MessageSubmissionStatusRequest if is_status else MessageSubmission
        request = model.model_validate(event)
        if request.origin() != scope.public_origin.origin():
            raise SubmissionError("message.scope_not_found")
        if is_status:
            if not capability["status_supported"]:
                raise SubmissionError("message.submission_unavailable", retryable=True)
            receipt = await asyncio.to_thread(store.get_submission_status, scope=scope,
                                               submission_id=request.submission_id)
            if receipt is not None and receipt["state"] == "committed":
                recovery = getattr(app.state, "chat_submission_recovery", None)
                if recovery:
                    recovery.wake()
            await websocket.send_json({"type": "message.submission.status", **correlation,
                "request_id": request.request_id, "state": receipt["state"] if receipt else "not_found",
                "receipt": receipt})
            return True
        if parent.project_membership_role not in PROJECT_WRITE_ROLES:
            raise SubmissionError("message.write_denied")
        if not capability["submit_supported"]:
            raise SubmissionError("message.submission_unavailable", retryable=True)
        normalized = normalize_submission(request, scope)
        snapshot = _room_routing_snapshot(scope)
        result = await asyncio.to_thread(store.commit_human_submission, scope=scope, request=normalized,
            queue_store=agent_queue_store, router=router, routing_snapshot=snapshot,
            channels=tuple(room_settings.get("channels", ["general"])))
    except (ValidationError, SessionScopeError, RuntimeChatScopeError, SubmissionError, SQLAlchemyError) as exc:
        if isinstance(exc, SubmissionCommitUnknown):
            frame_type, committed = "message.submit.unknown", None
            error = exc
        else:
            frame_type, committed = "message.submit.rejected", False
            if isinstance(exc, SubmissionError):
                error = exc
            elif isinstance(exc, SQLAlchemyError):
                error = SubmissionError("message.persistence_unavailable", retryable=True)
            else:
                error = SubmissionError("message.invalid_request" if isinstance(exc, ValidationError) else "message.scope_not_found")
        safe_error = {"code": error.code, "message": error.code, "retryable": error.retryable}
        if is_status:
            # Failed lookup says nothing about whether the original send committed.
            await websocket.send_json({"type": "message.submission.status.error", **correlation,
                "error": safe_error})
        else:
            await websocket.send_json({"type": frame_type, **correlation, "committed": committed,
                "error": safe_error})
        return True
    # Once committed, transport/projection failure cannot become a rollback receipt.
    if not result.replayed:
        router.commit_human_turn(request.channel, str(scope.chat_session_id))
    if result.receipt["state"] == "committed":
        app.state.chat_submission_recovery.wake()
    try:
        await websocket.send_json(result.receipt)
    finally:
        await _publish_committed_submission(result)
    return True


async def websocket_endpoint(websocket: WebSocket):
    if await _close_disallowed_websocket_origin(websocket, route="/ws"):
        return

    # --- Security: validate browser session cookie ---
    from app.auth.session_transport import session_token_from_websocket

    token = session_token_from_websocket(websocket)
    auth_session = _validate_user_session(token)
    if auth_session is None:
        # Must accept before closing so the browser receives the close frame.
        # Code 4003 triggers an auto-reload in the client to pick up a fresh session.
        await websocket.accept()
        await websocket.close(code=4003, reason="unauthorized: a valid auth session is required")
        return

    organization_public_id = websocket.query_params.get("organization_public_id", "").strip()
    project_public_id = websocket.query_params.get("project_public_id", "").strip()
    session_hash = websocket.query_params.get("session_hash", "").strip()
    chat_hash = websocket.query_params.get("chat_hash", "").strip()
    if not organization_public_id or not project_public_id or not session_hash or not chat_hash:
        await websocket.accept()
        await websocket.close(
            code=4004,
            reason=(
                "organization_public_id, project_public_id, session_hash, and chat_hash "
                "query params are required"
            ),
        )
        return

    identity_store = getattr(websocket.app.state, "identity_store", None)
    session_chat_store = getattr(websocket.app.state, "session_chat_store", None)
    if identity_store is None or session_chat_store is None:
        await websocket.accept()
        await websocket.close(code=4004, reason="session scope stores are not configured")
        return
    try:
        parent_scope = build_session_scope(
            identity_store,
            user_id=auth_session["user_id"],
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
        board_scope = bind_project_session_chat_scope(
            session_chat_store,
            parent_scope,
            chat_hash=chat_hash,
        )
    except SessionScopeError:
        await websocket.accept()
        await websocket.close(code=4004, reason="not found")
        return

    await websocket.accept()
    if auth_session.get("id") and store:
        websocket._pdo_room_binding = (store, board_scope, auth_session["id"])
    _register_ws_client(websocket, board_scope.chat_session_id)
    scope_token = bind_active_chat_session_id(board_scope.chat_session_id)
    sid = board_scope.chat_session_id
    repository_watch_subscription: RepositoryWatchSubscription | None = None
    submission_capability = _message_submission_capability(board_scope, parent_scope)
    file_capability = await asyncio.to_thread(_file_capability, websocket, board_scope, token, submission_capability["scope_kind"])
    await websocket.send_text(
        json.dumps(
            {
                "type": "scope_ready",
                "data": {
                    "organization_public_id": board_scope.organization_public_id,
                    "project_public_id": board_scope.project_public_id,
                    "session_hash": board_scope.session_hash,
                    "chat_hash": board_scope.chat_hash,
                    "message_submission": submission_capability,
                    "group_chat": {
                        "self_key": person_key(sid, board_scope.user_id),
                        "can_post": board_scope.project_membership_role in PROJECT_WRITE_ROLES,
                    } if submission_capability["scope_kind"] == "main" else None,
                    "file_inspection": file_capability,
                },
            }
        )
    )

    _file_tool_viewers[websocket] = (board_scope, token)
    workspace_events_requested = websocket.query_params.get("workspace_events") == "1"
    if workspace_events_requested:
        watch_root, watch_authority, watch_unavailable_reason = _repository_watch_root(
            websocket,
            parent_scope,
            auth_session,
        )
        if watch_root is not None and watch_authority is not None:
            try:
                repository_watch_subscription = await repository_watch_service.subscribe(
                    chat_session_id=sid,
                    repository_root=watch_root,
                    emit=lambda frame: websocket.send_text(
                        json.dumps(
                            _scoped_repository_watch_frame(
                                board_scope,
                                watch_authority,
                                frame,
                            )
                        )
                    ),
                )
                await websocket.send_text(
                    json.dumps(
                        _scoped_repository_watch_frame(
                            board_scope,
                            watch_authority,
                            repository_watch_subscription.ready_frame,
                        )
                    )
                )
            except ValueError:
                watch_unavailable_reason = "room_or_attachment_not_found"
        if repository_watch_subscription is None:
            unavailable_data: dict[str, Any] = {
                "organization_public_id": board_scope.organization_public_id,
                "project_public_id": board_scope.project_public_id,
                "session_hash": board_scope.session_hash,
                "chat_hash": board_scope.chat_hash,
                "reason": watch_unavailable_reason or "native_watcher_failed",
            }
            if watch_authority is not None:
                unavailable_data.update(watch_authority)
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "repository_watch_unavailable",
                        "data": unavailable_data,
                    }
                )
            )

    # Send settings
    await websocket.send_text(json.dumps({"type": "settings", "data": room_settings}))

    # Send registered instances (used for pills/mentions)
    agent_cfg = registry.get_agent_config(chat_session_id=sid) if registry else {}
    await websocket.send_text(
        json.dumps({"type": "agents", "action": "snapshot", "data": agent_cfg})
    )

    # Send base agent colors (used for message coloring, no pills)
    base_colors = {}
    for name, cfg in config.get("agents", {}).items():
        base_colors[name] = {"color": cfg.get("color", "#888"), "label": cfg.get("label", name)}
    await websocket.send_text(json.dumps({"type": "base_colors", "data": base_colors}))

    # Send todos {msg_id: status}
    await websocket.send_text(
        json.dumps({"type": "todos", "data": store.get_todos(sid) if store else {}})
    )

    # Send rules
    await websocket.send_text(
        json.dumps(
            {
                "type": "rules",
                "data": rules.list_all(board_scope.chat_session_id),
            }
        )
    )

    # Send hats
    await websocket.send_text(json.dumps({"type": "hats", "data": agent_hats}))

    # Send jobs
    await websocket.send_text(
        json.dumps(
            {
                "type": "jobs",
                "data": jobs.list_all(board_scope.chat_session_id),
            }
        )
    )

    # Send locked right-rail records
    await websocket.send_text(
        json.dumps(
            {
                "type": "locked_items",
                "data": locked.list_all(board_scope.chat_session_id),
            }
        )
    )

    # Send schedules
    await websocket.send_text(
        json.dumps(
            {
                "type": "schedules",
                "data": schedules.list_all(board_scope.chat_session_id),
            }
        )
    )

    # Send pending instances (so late-connecting browsers still see the naming lightbox)
    if registry:
        for inst in registry.get_all(chat_session_id=sid).values():
            if inst.get("state") == "pending":
                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "pending_instance",
                            "name": inst["name"],
                            "base": inst.get("base", ""),
                            "label": inst.get("label", inst["name"]),
                            "color": inst.get("color", "#888"),
                        }
                    )
                )

    # Send history (per channel based on history_limit)
    limit_val = room_settings.get("history_limit", "all")
    count = 10000 if limit_val == "all" else int(limit_val)

    history = store.get_recent_by_channels(sid, count, room_settings.get("channels", ["general"]))

    # Sort history by timestamp to interleave messages from different channels correctly
    history.sort(key=lambda m: m.get("timestamp", 0))

    total = len(history)
    if total:
        for start in range(0, total, _WS_HISTORY_BATCH_SIZE):
            batch = history[start : start + _WS_HISTORY_BATCH_SIZE]
            done = start + len(batch) >= total
            sent = await _send_room_frame(websocket,
                json.dumps(
                    {
                        "type": "history_batch",
                        "messages": batch,
                        "done": done,
                    },
                    ensure_ascii=False,
                )
            )
            if not sent:
                if repository_watch_subscription is not None:
                    await repository_watch_subscription.close()
                reset_active_chat_session_id(scope_token)
                return
    else:
        await websocket.send_text(
            json.dumps({"type": "history_batch", "messages": [], "done": True})
        )

    # Send the authoritative room-scoped status snapshot. Later changes are
    # pushed by _on_registry_change; the browser never polls for presence.
    await websocket.send_text(json.dumps({"type": "status", "data": _room_agent_status(sid)}))

    try:
        while True:
            raw = await websocket.receive_text()
            event = json.loads(raw)

            if not isinstance(event, dict):
                continue
            if event.get("type") == "thread.participants.request":
                if not await _handle_participants(websocket, event, board_scope, token):
                    break
                continue
            if event.get("type") in {"tool.inspect_file.request", "tool.inspect_file.cancel", "tool.snapshot.request"}:
                await _handle_file_tool_frame(websocket, event, board_scope, token)
                continue
            if event.get("type") in {"message.submit", "message.submission.status.request"}:
                if not await _handle_submission_frame(websocket, event, board_scope, token):
                    break
                continue

            # Legacy one-shot commands, files, deletes and settings use the same
            # current human identity as ordinary submissions. Ignore frame sender.
            if auth_session.get("id") and store:
                try:
                    member = await asyncio.to_thread(store.live_room_member, board_scope, auth_session["id"])
                except SQLAlchemyError:
                    await websocket.close(code=1013, reason="membership unavailable")
                    break
                if not member:
                    await websocket.close(code=4004, reason="not found")
                    break
                if member.role not in PROJECT_WRITE_ROLES:
                    await websocket.send_json({"type": "thread.write_denied"})
                    continue
                sender = person_label(member.display_name)
            else:
                await websocket.close(code=4003, reason="unauthorized")
                break
            if event.get("type") == "message":
                text = event.get("text", "").strip()
                attachments = event.get("attachments", [])
                channel = event.get("channel", "general")
                # Product message kind (chat vs plan). WS envelope type stays "message".
                raw_msg_type = (
                    str(event.get("msg_type") or event.get("message_type") or "chat")
                    .strip()
                    .lower()
                    or "chat"
                )
                allowed_msg_types = {
                    "chat",
                    "plan",
                    "plan_card",
                    "system",
                    "approval_card",
                }
                msg_type = raw_msg_type if raw_msg_type in allowed_msg_types else "chat"
                metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
                if msg_type in ("plan", "plan_card"):
                    # Ensure plan renderers can key off metadata as well as type.
                    metadata = {
                        **metadata,
                        "card": metadata.get("card") or "plan",
                        "kind": metadata.get("kind") or "plan",
                        "is_plan": True,
                    }

                if not text and not attachments:
                    continue

                # Legacy uploads have no recipient receipt. Never let a typed
                # address fall through to global name matching or room defaults.
                if has_human_mention(text):
                    await websocket.send_json({"type": "thread.mention_requires_submission"})
                    continue

                # Command handling
                if text.startswith("/"):
                    cmd_parts = text.split()
                    cmd = cmd_parts[0].lower()
                    if cmd == "/clear":
                        store.clear(sid, channel=channel)
                        await broadcast_clear(channel=channel, chat_session_id=sid)
                        continue
                    if cmd == "/continue":
                        router.continue_routing(channel, board_scope.chat_session_id)
                        store.add(
                            sid,
                            "system",
                            "Resuming agent conversation...",
                            msg_type="system",
                            channel=channel,
                        )
                        await broadcast_status()
                        continue
                    # Broadcast slash commands â€” expand without storing the raw command.
                    # _handle_new_message will store the expanded version.
                    if cmd in ("/hatmaking", "/artchallenge", "/roastreview", "/poetry"):
                        await _handle_new_message(
                            {"sender": sender, "text": text, "channel": channel}
                        )
                        continue

                # Store message â€” the on_message callback handles broadcast + triggers
                reply_to = event.get("reply_to")
                if reply_to is not None:
                    reply_to = int(reply_to)

                store.add(
                    sid,
                    sender,
                    text,
                    msg_type=msg_type,
                    attachments=attachments,
                    reply_to=reply_to,
                    channel=channel,
                    metadata=metadata,
                    author_user_id=board_scope.user_id,
                )

            elif event.get("type") == "delete":
                ids = event.get("ids", [])
                if ids:
                    message_ids = [int(i) for i in ids]
                    for message_id in message_ids:
                        _delete_attachment_objects(_message_attachments_for_delete(message_id, sid))
                    deleted = store.delete(sid, message_ids)
                    if deleted:
                        await _broadcast_to_chat_session(
                            sid,
                            json.dumps({"type": "delete", "ids": deleted}),
                        )
                continue

            elif event.get("type") == "todo_add":
                msg_id = event.get("id")
                if msg_id is not None:
                    store.add_todo(sid, int(msg_id))
                continue

            elif event.get("type") == "todo_toggle":
                msg_id = event.get("id")
                if msg_id is not None:
                    mid = int(msg_id)
                    status = store.get_todo_status(sid, mid)
                    if status == "todo":
                        store.complete_todo(sid, mid)
                    elif status == "done":
                        store.reopen_todo(sid, mid)
                continue

            elif event.get("type") == "todo_remove":
                msg_id = event.get("id")
                if msg_id is not None:
                    store.remove_todo(sid, int(msg_id))
                continue

            elif event.get("type") == "locked_create":
                text = (event.get("text") or "").strip()
                reason = (event.get("reason") or "").strip()
                author = event.get("author") or room_settings.get("username", "user")
                if text:
                    locked.create(board_scope.chat_session_id, text, author, reason)
                continue

            elif event.get("type") == "locked_edit":
                item_id = event.get("id")
                if item_id is not None:
                    locked.edit(
                        board_scope.chat_session_id,
                        int(item_id),
                        text=event.get("text"),
                        reason=event.get("reason"),
                        updated_by=room_settings.get("username", "user"),
                    )
                continue

            elif event.get("type") == "locked_archive":
                item_id = event.get("id")
                if item_id is not None:
                    locked.archive(
                        board_scope.chat_session_id,
                        int(item_id),
                        updated_by=room_settings.get("username", "user"),
                    )
                continue

            elif event.get("type") == "locked_restore":
                item_id = event.get("id")
                if item_id is not None:
                    locked.restore(
                        board_scope.chat_session_id,
                        int(item_id),
                        updated_by=room_settings.get("username", "user"),
                    )
                continue

            elif event.get("type") == "locked_delete":
                item_id = event.get("id")
                if item_id is not None:
                    locked.delete(board_scope.chat_session_id, int(item_id))
                continue

            elif event.get("type") in ("decision_propose", "rule_propose"):
                text = event.get("text") or event.get("decision", "")
                text = text.strip()
                author = (
                    event.get("author")
                    or event.get("owner")
                    or room_settings.get("username", "user")
                )
                reason = event.get("reason", "")
                is_human = author.lower() == room_settings.get("username", "user").lower()
                if text:
                    rule = rules.propose(board_scope.chat_session_id, text, author, reason)
                    if rule:
                        if is_human:
                            rules.make_draft(board_scope.chat_session_id, rule["id"])
                        else:
                            channel = event.get("channel", "general")
                            store.add(
                                sid,
                                author,
                                f"Rule proposal: {text}",
                                msg_type="rule_proposal",
                                channel=channel,
                                metadata={"rule_id": rule["id"], "text": text, "status": "pending"},
                            )
                continue

            elif event.get("type") in ("decision_approve", "rule_activate"):
                rid = event.get("id")
                if rid is not None:
                    rules.activate(board_scope.chat_session_id, int(rid))
                continue

            elif event.get("type") in ("decision_unapprove", "rule_deactivate"):
                rid = event.get("id")
                if rid is not None:
                    rules.deactivate(board_scope.chat_session_id, int(rid))
                continue

            elif event.get("type") == "rule_make_draft":
                rid = event.get("id")
                if rid is not None:
                    rules.make_draft(board_scope.chat_session_id, int(rid))
                continue

            elif event.get("type") in ("decision_edit", "rule_edit"):
                rid = event.get("id")
                if rid is not None:
                    rules.edit(
                        board_scope.chat_session_id,
                        int(rid),
                        text=event.get("text") or event.get("decision"),
                        reason=event.get("reason"),
                    )
                continue

            elif event.get("type") in ("decision_delete", "rule_delete"):
                rid = event.get("id")
                if rid is not None:
                    rules.delete(board_scope.chat_session_id, int(rid))
                continue

            elif event.get("type") == "rule_remind":
                rules.set_remind(board_scope.chat_session_id)
                await _broadcast_to_chat_session(
                    board_scope.chat_session_id,
                    json.dumps({"type": "rules_remind", "data": {}}),
                )
                continue

            elif event.get("type") == "update_settings":
                new = event.get("data", {})
                if "title" in new and isinstance(new["title"], str):
                    room_settings["title"] = new["title"].strip() or "noname"
                if "username" in new and isinstance(new["username"], str):
                    room_settings["username"] = new["username"].strip() or "user"
                if "max_agent_hops" in new:
                    try:
                        hops = int(new["max_agent_hops"])
                        hops = max(1, min(hops, 50))
                        room_settings["max_agent_hops"] = hops
                        router.max_hops = hops
                    except (ValueError, TypeError):
                        pass
                if "default_mention" in new and isinstance(new["default_mention"], str):
                    mention = new["default_mention"].strip().lower()
                    agent_names = (
                        set(registry.get_all_names()) if registry else set(router.agent_names)
                    )
                    if mention in ("all", "both", "none") or mention in agent_names:
                        router.set_default_mention(mention)
                        room_settings["default_mention"] = router.default_mention
                if "fonts" in new and isinstance(new["fonts"], dict):
                    current_fonts = room_settings.get("fonts")
                    if not isinstance(current_fonts, dict):
                        current_fonts = {}
                    for slot, value in new["fonts"].items():
                        if slot in WORKBENCH_FONT_SLOTS and isinstance(value, str):
                            current_fonts[slot] = value
                    room_settings["fonts"] = current_fonts
                if "selected_theme" in new:
                    selected_theme = _normalize_theme_id(new["selected_theme"])
                    if selected_theme:
                        room_settings["selected_theme"] = selected_theme
                if "type_overrides" in new:
                    type_overrides, type_overrides_error = _normalize_type_overrides(
                        new.get("type_overrides")
                    )
                    if type_overrides_error is None:
                        room_settings["type_overrides"] = type_overrides
                if "rules_refresh_interval" in new:
                    try:
                        ri = int(new["rules_refresh_interval"])
                        room_settings["rules_refresh_interval"] = max(0, min(ri, 100))
                    except (ValueError, TypeError):
                        pass
                if "history_limit" in new:
                    val = str(new["history_limit"]).strip().lower()
                    if val == "all":
                        room_settings["history_limit"] = "all"
                    else:
                        try:
                            val_int = int(val)
                            room_settings["history_limit"] = max(1, min(val_int, 10000))
                        except (ValueError, TypeError):
                            pass
                if "custom_roles" in new and isinstance(new["custom_roles"], list):
                    room_settings["custom_roles"] = [
                        str(r).strip()[:20]
                        for r in new["custom_roles"]
                        if isinstance(r, str) and r.strip()
                    ][:20]
                _save_settings()
                await broadcast_settings()

            elif event.get("type") == "rename_agent":
                agent_name = (event.get("name") or "").strip()
                new_label = (event.get("label") or "").strip()
                if agent_name and new_label and registry:
                    # Derive a sanitized sender ID from the label
                    import re as _re

                    new_id = _re.sub(r"[^a-z0-9-]", "", new_label.lower().replace(" ", "-")).strip(
                        "-"
                    )
                    if not new_id:
                        new_id = agent_name  # fallback: keep old name, just change label
                    if new_id == agent_name:
                        # Same ID â€” label-only change
                        registry.set_label(agent_name, new_label)
                    else:
                        result = registry.rename(agent_name, new_id, new_label)
                        if isinstance(result, str):
                            # Rename failed (collision etc.) â€” fall back to label-only
                            registry.set_label(agent_name, new_label)
                        else:
                            # Migrate presence + cursors to new name
                            from app.mcp import bridge as mcp_bridge

                            mcp_bridge.migrate_identity(agent_name, new_id)
                            # Update sender on all historical messages
                            store.rename_sender(sid, agent_name, new_id)
                            # Notify clients so they can update sender in DOM
                            rename_event = json.dumps(
                                {
                                    "type": "agent_renamed",
                                    "old_name": agent_name,
                                    "new_name": new_id,
                                }
                            )
                            await _broadcast_to_chat_session(sid, rename_event)
                continue

            elif event.get("type") == "name_pending":
                # Human names a pending instance (from lightbox)
                agent_name = (event.get("name") or "").strip()
                new_label = (event.get("label") or "").strip()
                if agent_name and registry:
                    if not new_label:
                        # Accept default name
                        registry.confirm_pending(agent_name)
                    else:
                        import re as _re

                        new_id = _re.sub(
                            r"[^a-z0-9-]", "", new_label.lower().replace(" ", "-")
                        ).strip("-")
                        if not new_id:
                            new_id = agent_name
                        if new_id == agent_name:
                            # Same ID â€” just update label and confirm
                            registry.set_label(agent_name, new_label)
                            registry.confirm_pending(agent_name)
                        else:
                            result = registry.rename(agent_name, new_id, new_label)
                            if isinstance(result, str):
                                # Rename failed â€” just confirm with label
                                registry.set_label(agent_name, new_label)
                                registry.confirm_pending(agent_name)
                            else:
                                # Rename succeeded â€” confirm new name
                                registry.confirm_pending(new_id)
                                from app.mcp import bridge as mcp_bridge

                                mcp_bridge.migrate_identity(agent_name, new_id)
                                # Update sender on all historical messages
                                store.rename_sender(sid, agent_name, new_id)
                                rename_event = json.dumps(
                                    {
                                        "type": "agent_renamed",
                                        "old_name": agent_name,
                                        "new_name": new_id,
                                    }
                                )
                                await _broadcast_to_chat_session(sid, rename_event)
                continue

            elif event.get("type") == "channel_create":
                name = (event.get("name") or "").strip().lower()
                if not name or not _CHANNEL_NAME_RE.match(name):
                    continue
                if name in room_settings["channels"]:
                    continue
                if len(room_settings["channels"]) >= MAX_CHANNELS:
                    continue
                room_settings["channels"].append(name)
                _save_settings()
                await broadcast_settings()

            elif event.get("type") == "channel_rename":
                old_name = (event.get("old_name") or "").strip().lower()
                new_name = (event.get("new_name") or "").strip().lower()
                if old_name == "general":
                    continue
                if not new_name or not _CHANNEL_NAME_RE.match(new_name):
                    continue
                if old_name not in room_settings["channels"]:
                    continue
                if new_name in room_settings["channels"]:
                    continue
                idx = room_settings["channels"].index(old_name)
                room_settings["channels"][idx] = new_name
                store.rename_channel(sid, old_name, new_name)
                from app.mcp import bridge as mcp_bridge

                mcp_bridge.migrate_cursors_rename(old_name, new_name)
                _save_settings()
                await broadcast_settings()
                # Tell clients to migrate DOM elements
                rename_event = json.dumps(
                    {
                        "type": "channel_renamed",
                        "old_name": old_name,
                        "new_name": new_name,
                    }
                )
                await _broadcast_to_chat_session(sid, rename_event)

            elif event.get("type") == "channel_delete":
                name = (event.get("name") or "").strip().lower()
                if name == "general":
                    continue
                if name not in room_settings["channels"]:
                    continue
                room_settings["channels"].remove(name)
                store.delete_channel(sid, name)
                from app.mcp import bridge as mcp_bridge

                mcp_bridge.migrate_cursors_delete(name)
                _save_settings()
                await broadcast_settings()

    except WebSocketDisconnect:
        _unregister_ws_client(websocket)
    except Exception:
        _unregister_ws_client(websocket)
        log.exception("WebSocket error")
    finally:
        if repository_watch_subscription is not None:
            await repository_watch_subscription.close()
        _unregister_ws_client(websocket)
        reset_active_chat_session_id(scope_token)


# --- REST endpoints ---

# Raster only — SVG is active content (SEC-004). Agent hats remain a separate sanitized path.
ALLOWED_UPLOAD_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
UPLOAD_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB default


def _object_store():
    global object_storage
    if object_storage is None:
        object_storage = create_object_storage(config or {})
    return object_storage


def _object_storage_error_response(exc: ObjectStorageConfigError) -> JSONResponse:
    return JSONResponse(
        {
            "error": "object storage unavailable",
            "details": str(exc),
        },
        status_code=503,
    )


def _delete_attachment_objects(attachments: list | None) -> None:
    if not attachments:
        return
    try:
        storage = _object_store()
    except ObjectStorageConfigError as exc:
        log.warning("Cannot delete attachment objects: %s", exc)
        return
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        try:
            storage.delete_upload_url(str(attachment.get("url", "")))
        except Exception:
            log.exception("Failed to delete uploaded object")


def _message_attachments_for_delete(message_id: int, chat_session_id: str) -> list:
    if store is None:
        return []
    msg = store.get_by_id(chat_session_id, message_id)
    if not msg:
        return []
    attachments = msg.get("attachments", [])
    return attachments if isinstance(attachments, list) else []


def _job_message_attachments_for_delete(chat_session_id: str, job_id: int, msg_id: int) -> list:
    if jobs is None:
        return []
    messages = jobs.get_messages(chat_session_id, job_id)
    if not messages:
        return []
    for message in messages:
        try:
            message_id = int(message.get("id", -1))
        except (TypeError, ValueError):
            message_id = -1
        try:
            message_index = int(message.get("index", message.get("message_index", -1)))
        except (TypeError, ValueError):
            message_index = -1
        if message_id == msg_id or message_index == msg_id:
            attachments = message.get("attachments", [])
            return attachments if isinstance(attachments, list) else []
    return []


async def upload_image(file: UploadFile = File(...)):
    ext = (Path(file.filename).suffix or ".png").lower()
    if ext not in ALLOWED_UPLOAD_EXTS:
        return JSONResponse({"error": f"unsupported file type: {ext}"}, status_code=400)

    content = await file.read()
    max_bytes = config.get("images", {}).get("max_size_mb", 10) * 1024 * 1024
    if len(content) > max_bytes:
        return JSONResponse(
            {"error": f"file too large (max {max_bytes // 1024 // 1024} MB)"}, status_code=400
        )

    # Never trust client Content-Type for stored objects (SEC-004).
    safe_type = UPLOAD_CONTENT_TYPES.get(ext, "application/octet-stream")
    filename = f"{uuid.uuid4().hex[:8]}{ext}"
    try:
        storage = _object_store()
        stored = storage.put_upload(filename, content, safe_type)
    except ObjectStorageConfigError as exc:
        return _object_storage_error_response(exc)

    return JSONResponse(
        {
            "name": file.filename,
            "url": stored.url,
            "storage": getattr(storage, "mode", "r2"),
        }
    )


# --- Export / Import ---


async def export_history(request: Request):
    """Download a zip archive of project history."""
    from app.stores import archive as _archive
    import time as _time

    try:
        scope = resolve_board_scope(request)
        zip_bytes = _archive.build_export(
            store,
            jobs,
            rules,
            summaries,
            scope.chat_session_id,
            app_version=config.get("server", {}).get("version", ""),
        )
    except Exception as exc:
        return JSONResponse({"error": f"export failed: {exc}"}, status_code=500)
    filename = f"noname-export-{_time.strftime('%Y%m%d-%H%M%S')}.zip"
    try:
        storage = _object_store()
        export_key = storage.persist_export(filename, zip_bytes)
    except ObjectStorageConfigError as exc:
        return _object_storage_error_response(exc)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if export_key:
        headers["X-PDO-Object-Key"] = export_key
        headers["X-PDO-Storage"] = getattr(storage, "mode", "r2")
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers=headers,
    )


async def import_history(request: Request, file: UploadFile = File(...)):
    """Upload a zip archive and merge it into current stores."""
    from app.stores import archive as _archive

    if not file.filename or not file.filename.lower().endswith(".zip"):
        return JSONResponse({"error": "unsupported file type: expected .zip"}, status_code=400)
    content = await file.read()
    if len(content) > _archive.MAX_IMPORT_SIZE:
        return JSONResponse(
            {"error": f"file too large (max {_archive.MAX_IMPORT_SIZE // 1024 // 1024}MB)"},
            status_code=400,
        )
    channel_list = list(room_settings.get("channels", ["general"]))
    max_ch = room_settings.get("max_channels", 8)
    scope = resolve_board_scope(request)
    report = _archive.import_archive(
        content,
        store,
        jobs,
        rules,
        summaries,
        channel_list,
        scope.chat_session_id,
        max_channels=max_ch,
    )
    if not report.get("ok"):
        error = report.get("error", "import failed")
        status = 409 if "already running" in error else 400
        return JSONResponse({"error": error}, status_code=status)
    # Update channel list if new channels were created
    if report["channels"]["created"]:
        room_settings["channels"] = channel_list
        _save_settings()
        await broadcast_settings()
    await _project_pdo_chat_bundle(scope.chat_session_id)
    # Tell clients in this chat session to reload (picks up imported messages)
    await _broadcast_to_chat_session(scope.chat_session_id, json.dumps({"type": "reload"}))
    return JSONResponse(report)


async def get_messages(request: Request, since_id: int = 0, limit: int = 50, channel: str = ""):
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    if _resolve_authenticated_agent(request):
        scope, _sender = resolve_agent_message_scope(request, registry=registry)
    else:
        scope = resolve_board_scope(request)
    ch = channel if channel else None
    sid = scope.chat_session_id
    if since_id:
        return store.get_since(sid, since_id, channel=ch)
    return store.get_recent(sid, limit, channel=ch)


async def api_send(request: Request):
    """Persist an authenticated runtime reply and fan it out to the room.

    Authenticated via Bearer registration token. Sender is resolved from
    the token â€” the agent cannot impersonate another identity.

    Runs the same post-send pipeline as human room messages so addressed
    deliveries are durable and dispatched to exact live runtime sockets.
    """
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    scope, sender = resolve_agent_message_scope(request, registry=registry)
    body = await request.json()
    text = body.get("text", "").strip()
    if not text:
        return JSONResponse({"error": "text is required"}, status_code=400)
    channel = body.get("channel", "general")

    # The registered store callback performs projection and fanout exactly once.
    instances = registry.get_all(organization_id=scope.organization_id, chat_session_id=scope.chat_session_id)
    registered = instances.get(sender, {})
    actor = registered.get("actor_id") if str(registered.get("project_id")) == str(scope.project_id) else None
    msg = store.add(scope.chat_session_id, sender, text, channel=channel, author_actor_id=actor or sender)
    return JSONResponse(msg)


async def get_status(request: Request):
    organization_public_id = request.query_params.get("organization_public_id", "").strip()
    project_public_id = request.query_params.get("project_public_id", "").strip()
    session_hash = request.query_params.get("session_hash", "").strip()
    scope_values = (organization_public_id, project_public_id, session_hash)
    if not all(scope_values):
        return JSONResponse(
            {"error": ("organization_public_id, project_public_id, and session_hash are required")},
            status_code=400,
        )

    board_scope = resolve_board_scope_for_user(
        request,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        session_hash=session_hash,
    )
    status = agents.get_status(
        organization_id=board_scope.organization_id,
        chat_session_id=board_scope.chat_session_id,
    )
    status["paused"] = any(
        router.is_paused_any(ch) for ch in room_settings.get("channels", ["general"])
    )
    return status


def _database_readiness() -> tuple[str, bool]:
    if not config:
        return "unconfigured", False

    try:
        settings = database_settings(config)
    except DatabaseConfigurationError:
        mode = str(config.get("database", {}).get("mode", "postgres") or "postgres").strip().lower()
        return mode, False

    try:
        engine = create_database_engine(settings.url)
        check_database(engine)
    except Exception:
        log.warning("Database readiness check failed.")
        return settings.mode, False

    return settings.mode, True


def healthz():
    database_mode, database_ready = _database_readiness()
    return JSONResponse(
        {
            "ok": database_ready,
            "service": "pdo-api",
            "database_mode": database_mode,
            "database_ready": database_ready,
        },
        status_code=200 if database_ready else 503,
    )


async def get_pydantic_contract_status() -> PydanticContractStatus:
    return describe_pydantic_contract_status()


async def get_endpoint_contract_status():
    from app.endpoint_contract_registry import coverage_status

    return JSONResponse(coverage_status(app))


async def get_observed_endpoints():
    return observed_endpoint_catalog()


async def get_observability_status():
    return build_observability_status(get_app_settings())


def _observability_limit(request: Request) -> int:
    raw = request.query_params.get("limit", "100")
    try:
        return max(1, min(int(raw), 500))
    except ValueError:
        return 100


async def get_observability_traces(request: Request):
    return read_recent_spans(get_app_settings(), limit=_observability_limit(request))


async def get_observability_metrics(request: Request):
    return read_runtime_metrics(get_app_settings(), limit=_observability_limit(request))


async def get_observability_health():
    return probe_observability_health(get_app_settings())


def _runtime_display_host(request: Request) -> str:
    return runtime_ports_payload(config, request)["host"]


def _runtime_url(scheme: str, host: str, port: int, path: str = "") -> str:
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{scheme}://{display_host}:{port}{path}"


async def get_runtime_ports(request: Request):
    return JSONResponse(runtime_ports_payload(config, request))


def _require_settings_store():
    store_obj = settings_store or getattr(app.state, "settings_store", None)
    if store_obj is None:
        raise RuntimeError("settings store is not configured")
    return store_obj


async def get_settings(session: dict = Depends(current_session)):
    appearance = _require_settings_store().get_appearance(session["user_id"])
    appearance["selected_theme"] = _selected_theme_id(appearance)
    return appearance


async def patch_settings(request: Request, session: dict = Depends(current_session)):
    body = await request.json()
    if not isinstance(body, dict):
        return JSONResponse({"error": "settings payload must be an object"}, status_code=400)

    current_settings = _require_settings_store().get_appearance(session["user_id"])
    selected_theme = body.get("selected_theme")
    fonts = body.get("fonts")
    type_overrides = body.get("type_overrides")
    custom_themes = body.get("custom_themes")
    app_shell_layout = body.get("app_shell_layout")
    if (
        selected_theme is None
        and fonts is None
        and type_overrides is None
        and custom_themes is None
        and app_shell_layout is None
    ):
        return JSONResponse(
            {
                "error": (
                    "selected_theme, fonts, type_overrides, custom_themes, "
                    "or app_shell_layout is required"
                )
            },
            status_code=400,
        )

    normalized_custom_themes: list | None = None
    if custom_themes is not None:
        normalized_custom_themes, custom_themes_error = _normalize_custom_themes(custom_themes)
        if custom_themes_error:
            return JSONResponse({"error": custom_themes_error}, status_code=400)

    theme_scope = (
        normalized_custom_themes
        if normalized_custom_themes is not None
        else current_settings.get("custom_themes")
    )
    normalized_theme = _normalize_theme_id(
        selected_theme,
        theme_scope if isinstance(theme_scope, list) else None,
    )
    if selected_theme is not None and not normalized_theme:
        return JSONResponse(
            {
                "error": "selected_theme is not available",
                "available": sorted(
                    _available_theme_ids(theme_scope if isinstance(theme_scope, list) else None)
                ),
            },
            status_code=400,
        )

    normalized_fonts: dict | None = None
    if fonts is not None:
        if not isinstance(fonts, dict):
            return JSONResponse({"error": "fonts must be an object"}, status_code=400)
        for slot, value in fonts.items():
            if slot not in WORKBENCH_FONT_SLOTS:
                return JSONResponse(
                    {
                        "error": "font slot is not available",
                        "available": sorted(WORKBENCH_FONT_SLOTS),
                    },
                    status_code=400,
                )
            if value is not None and not isinstance(value, str):
                return JSONResponse({"error": "font value must be a string"}, status_code=400)
        normalized_fonts = dict(fonts)

    normalized_type_overrides: dict | None = None
    if type_overrides is not None:
        normalized_type_overrides, type_overrides_error = _normalize_type_overrides(type_overrides)
        if type_overrides_error:
            return JSONResponse({"error": type_overrides_error}, status_code=400)

    if app_shell_layout is not None and app_shell_layout not in {"inset", "floating", "sidebar"}:
        return JSONResponse({"error": "app_shell_layout is not available"}, status_code=400)

    updates: dict = dict(current_settings)
    if normalized_theme:
        updates["selected_theme"] = normalized_theme
    if normalized_fonts is not None:
        current_fonts = current_settings.get("fonts")
        if not isinstance(current_fonts, dict):
            current_fonts = {}
        for slot, value in normalized_fonts.items():
            if value is None:
                current_fonts.pop(slot, None)
            else:
                current_fonts[slot] = value
        updates["fonts"] = current_fonts
    if normalized_type_overrides is not None:
        updates["type_overrides"] = normalized_type_overrides
    if normalized_custom_themes is not None:
        updates["custom_themes"] = normalized_custom_themes
    if app_shell_layout is not None:
        updates["app_shell_layout"] = app_shell_layout
    saved = _require_settings_store().save_appearance(session["user_id"], updates)
    saved["selected_theme"] = _selected_theme_id(saved)
    _schedule_runtime_coroutine(broadcast_settings())
    return saved


async def get_themes(session: dict = Depends(current_session)):
    appearance = _require_settings_store().get_appearance(session["user_id"])
    items = [dict(option) for option in WORKBENCH_THEME_OPTIONS]
    custom = appearance.get("custom_themes")
    if isinstance(custom, list):
        for theme in custom:
            if not isinstance(theme, dict):
                continue
            theme_id = theme.get("id")
            if not isinstance(theme_id, str):
                continue
            items.append(
                {
                    "id": theme_id,
                    "label": str(theme.get("label", theme_id)),
                    "description": str(theme.get("description", theme.get("label", theme_id))),
                    "color_scheme": theme.get("color_scheme"),
                    "html_classes": list(theme.get("html_classes", [])),
                    "is_custom": True,
                }
            )
    return {
        "items": items,
        "selected_theme": _selected_theme_id(appearance),
    }


@app.get("/api/settings/schema")
def get_settings_schema(session: dict = Depends(current_session)):
    del session
    return WORKBENCH_SETTINGS_SCHEMA


async def delete_hat(agent_name: str):
    """Remove an agent's hat (called by the trash-can UI)."""
    clear_agent_hat(agent_name)
    return JSONResponse({"ok": True})


# --- Jobs API ---


async def get_schedules(request: Request):
    scope = resolve_board_scope(request)
    return schedules.list_all(scope.chat_session_id)


async def create_schedule(request: Request):
    body = await request.json()
    prompt = body.get("prompt", "")
    targets = body.get("targets", [])
    channel = body.get("channel", "general")
    spec = body.get("spec", "")
    one_shot = body.get("one_shot", False)
    send_at_date = body.get("send_at_date", "")  # "YYYY-MM-DD" for one-shot
    created_by = body.get("created_by", "user")
    if not prompt or not targets or not spec:
        return JSONResponse({"error": "prompt, targets, and spec are required"}, status_code=400)
    interval_sec, daily_at = parse_schedule_spec(spec)
    if interval_sec is None:
        return JSONResponse({"error": f"Invalid schedule spec: {spec}"}, status_code=400)
    # For one-shot, compute exact send_at timestamp from date + daily_at time
    send_at = None
    if one_shot and daily_at and send_at_date:
        import datetime as _dt

        try:
            dt = _dt.datetime.strptime(f"{send_at_date} {daily_at}", "%Y-%m-%d %H:%M")
            send_at = dt.timestamp()
        except ValueError:
            pass
    scope = resolve_board_scope(request)
    s = schedules.create(
        prompt=prompt,
        targets=targets,
        channel=channel,
        interval_seconds=interval_sec,
        daily_at=daily_at,
        one_shot=one_shot,
        send_at=send_at,
        created_by=created_by,
        chat_session_id=scope.chat_session_id,
        organization_id=scope.organization_id,
    )
    return JSONResponse(s)


async def delete_schedule(schedule_id: str):
    removed = schedules.delete(schedule_id)
    if not removed:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"ok": True})


async def toggle_schedule(schedule_id: str):
    result = schedules.toggle(schedule_id)
    if not result:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(result)


async def get_jobs(request: Request, channel: str = "", status: str = ""):
    """List jobs, optionally filtered."""
    scope = resolve_board_scope(request)
    ch = channel if channel else None
    st = status if status else None
    return jobs.list_all(scope.chat_session_id, channel=ch, status=st)


async def get_model_providers(include_inactive: bool = True):
    if model_providers is None:
        return JSONResponse({"error": "model provider store not configured"}, status_code=503)
    return JSONResponse(model_providers.list_all(include_inactive=include_inactive))


async def get_model_provider(provider_id: int):
    if model_providers is None:
        return JSONResponse({"error": "model provider store not configured"}, status_code=503)
    provider = model_providers.get(provider_id)
    if provider is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(provider)


async def create_model_provider(request: Request):
    if model_providers is None:
        return JSONResponse({"error": "model provider store not configured"}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    created = model_providers.create(
        name=body.get("name", ""),
        provider=body.get("provider", ""),
        model=body.get("model", ""),
        base_url=body.get("base_url", ""),
        api_key_env=body.get("api_key_env", ""),
        enabled=bool(body.get("enabled", True)),
        created_by=_request_actor_label(request),
    )
    if created is None:
        return JSONResponse({"error": "invalid or duplicate provider payload"}, status_code=400)
    return JSONResponse(created)


async def update_model_provider(provider_id: int, request: Request):
    if model_providers is None:
        return JSONResponse({"error": "model provider store not configured"}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)

    if not body:
        return JSONResponse({"error": "no update fields"}, status_code=400)
    updated_by = _request_actor_label(request)
    normalized = {
        "name": body.get("name") if "name" in body else None,
        "provider": body.get("provider") if "provider" in body else None,
        "model": body.get("model") if "model" in body else None,
        "base_url": body.get("base_url") if "base_url" in body else None,
        "api_key_env": body.get("api_key_env") if "api_key_env" in body else None,
        "enabled": body.get("enabled") if "enabled" in body else None,
        "updated_by": updated_by,
    }
    updated = model_providers.update(
        provider_id,
        name=normalized["name"],
        provider=normalized["provider"],
        model=normalized["model"],
        base_url=normalized["base_url"],
        api_key_env=normalized["api_key_env"],
        enabled=normalized["enabled"],
        updated_by=updated_by,
    )
    if updated is None:
        return JSONResponse({"error": "not found or invalid"}, status_code=404)
    return JSONResponse(updated)


async def delete_model_provider(provider_id: int):
    if model_providers is None:
        return JSONResponse({"error": "model provider store not configured"}, status_code=503)
    removed = model_providers.delete(provider_id)
    if removed is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"ok": True, "removed_id": provider_id})


async def get_mcp_tools():
    """Expose MCP tool metadata to the browser for compatibility-driven UI."""
    from app.mcp import bridge as mcp_bridge

    return JSONResponse(mcp_bridge.tool_manifest())


async def get_right_rail_capabilities():
    """Return right-rail capabilities backed by MCP read/write tool categories."""
    from app.mcp import bridge as mcp_bridge

    manifest = mcp_bridge.tool_manifest()
    by_category: dict[str, list[str]] = {}
    for tool in manifest:
        by_category.setdefault(tool.get("category", ""), []).append(tool.get("name", ""))

    specs = [
        {"id": "rules", "label": "Rules", "category": "rules", "surface": "board"},
        {"id": "jobs", "label": "Jobs", "category": "jobs", "surface": "dock"},
        {"id": "decisions", "label": "Decisions", "category": "locked", "surface": "board"},
        {"id": "pins", "label": "Pinned", "category": "pins", "surface": "board"},
    ]
    tabs = []
    for spec in specs:
        tools = [name for name in by_category.get(spec["category"], []) if name]
        if tools:
            tabs.append({**spec, "tools": tools})
    return JSONResponse({"tabs": tabs})


async def demote_proposal(msg_id: int, request: Request):
    """Demote a proposal-style message back to a regular chat message."""
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    msg = store.get_by_id(sid, msg_id)
    if not msg:
        return JSONResponse({"error": "message not found"}, status_code=404)
    msg_type = msg.get("type")
    if msg_type not in {"job_proposal", "session_draft"}:
        return JSONResponse({"error": "not a proposal"}, status_code=400)
    meta = msg.get("metadata", {})
    updated_fields = {"type": "chat", "metadata": {}}

    if msg_type == "job_proposal":
        body_text = meta.get("body", "")
        title = meta.get("title", "")
        plain_text = f"**{title}**\n\n{body_text}" if title else body_text or msg.get("text", "")
        updated_fields["text"] = plain_text
    else:
        tmpl = meta.get("template")
        errors = meta.get("errors", []) or []
        proposed_by = meta.get("proposed_by") or msg.get("sender", "system")
        parts = []

        if isinstance(tmpl, dict):
            name = str(tmpl.get("name", "")).strip()
            desc = str(tmpl.get("description", "")).strip()
            if name:
                parts.append(f"**{name}**")
            if desc:
                parts.append(desc)
            phases = tmpl.get("phases") or []
            if phases:
                lines = []
                for i, ph in enumerate(phases, 1):
                    ph_name = ph.get("name", f"Round {i}")
                    participants = ", ".join(ph.get("participants", []))
                    line = f"{i}. {ph_name}"
                    if participants:
                        line += f" -- {participants}"
                    prompt = (ph.get("prompt") or "").strip()
                    if prompt:
                        line += f"\n   {prompt}"
                    lines.append(line)
                parts.append("\n".join(lines))
        else:
            label = str(msg.get("text", "")).strip() or "Session draft"
            parts.append(label)
            if errors:
                parts.append("\n".join(f"- {e}" for e in errors))

        updated_fields["sender"] = proposed_by
        updated_fields["text"] = "\n\n".join(p for p in parts if p).strip()

    updated = store.update_message(sid, msg_id, updated_fields)
    if updated:
        await _broadcast_to_chat_session(sid, json.dumps({"type": "edit", "message": updated}))
    return updated or {"ok": True}


async def resolve_decision(msg_id: int, request: Request):
    """Resolve an inline decision card by recording the chosen option."""
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    body = await request.json()
    chosen = body.get("choice", "")
    if not chosen:
        return JSONResponse({"error": "choice is required"}, status_code=400)
    # Atomic check + resolve under lock to prevent double-click race.
    # The mutator runs inside the store lock; if it returns None the update is
    # aborted and `state` carries the diagnostic back out.
    state: dict = {}

    def mutator(msg: dict) -> dict | None:
        meta = dict(msg.get("metadata") or {})
        if meta.get("resolved"):
            state["error"] = ("already resolved", 400)
            return None
        valid_choices = meta.get("choices", [])
        if valid_choices and chosen not in valid_choices:
            state["error"] = (f"invalid choice. Valid: {valid_choices}", 400)
            return None
        meta["resolved"] = True
        meta["chosen"] = chosen
        state["channel"] = msg.get("channel", "general")
        state["sender"] = msg.get("sender", "")
        return {"metadata": meta}

    updated = store.update_message_atomic(sid, msg_id, mutator, expected_type="decision")
    if updated is None:
        if "error" in state:
            err_msg, code = state["error"]
            return JSONResponse({"error": err_msg}, status_code=code)
        existing = store.get_by_id(sid, msg_id)
        if existing is None:
            return JSONResponse({"error": "message not found"}, status_code=404)
        return JSONResponse({"error": "not a decision message"}, status_code=400)
    channel = state.get("channel", "general")
    sender = state.get("sender", "")
    # Post the chosen answer as a regular chat message tagged @sender
    username = room_settings.get("username", "user")
    reply_text = f"@{sender} {chosen}" if sender else chosen
    try:
        store.add(sid, username, reply_text, reply_to=msg_id, channel=channel)
    except Exception:
        import traceback

        traceback.print_exc()
    # Broadcast updated decision card so the UI swaps buttons to resolved state
    updated = store.get_by_id(sid, msg_id)
    if updated:
        await _broadcast_to_chat_session(
            sid, json.dumps({"type": "message_update", "message": updated})
        )
    return {"ok": True, "chosen": chosen}


async def resolve_rule_proposal(msg_id: int, request: Request):
    """Activate or dismiss a rule proposal."""
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    msg = store.get_by_id(sid, msg_id)
    if not msg:
        return JSONResponse({"error": "message not found"}, status_code=404)
    if msg.get("type") != "rule_proposal":
        return JSONResponse({"error": "not a rule proposal"}, status_code=400)
    body = await request.json()
    action = body.get("action", "")
    meta = msg.get("metadata", {})
    rule_id = meta.get("rule_id")

    if action == "activate" and rule_id is not None:
        rules.activate(sid, int(rule_id))
        meta["status"] = "activated"
    elif action == "draft" and rule_id is not None:
        rules.make_draft(sid, int(rule_id))
        meta["status"] = "drafted"
    elif action == "dismiss" and rule_id is not None:
        rules.delete(sid, int(rule_id))
        meta["status"] = "dismissed"
    else:
        return JSONResponse({"error": "invalid action"}, status_code=400)

    updated = store.update_message(sid, msg_id, {"metadata": meta})
    if updated:
        await _broadcast_to_chat_session(sid, json.dumps({"type": "edit", "message": updated}))
    return updated or {"ok": True}


async def demote_rule_proposal(msg_id: int, request: Request):
    """Demote a rule_proposal message back to a regular chat message and delete the rule."""
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    msg = store.get_by_id(sid, msg_id)
    if not msg:
        return JSONResponse({"error": "message not found"}, status_code=404)
    if msg.get("type") != "rule_proposal":
        return JSONResponse({"error": "not a rule proposal"}, status_code=400)
    meta = msg.get("metadata", {})
    rule_id = meta.get("rule_id")
    if rule_id is not None:
        rules.delete(scope.chat_session_id, int(rule_id))
    text = meta.get("text", msg.get("text", ""))
    updated = store.update_message(
        sid,
        msg_id,
        {
            "type": "chat",
            "text": text,
            "metadata": {},
        },
    )
    if updated:
        await _broadcast_to_chat_session(sid, json.dumps({"type": "edit", "message": updated}))
    return updated or {"ok": True}


async def trigger_agent_silent(request: Request):
    """Silently trigger an agent with a message (no chat message posted)."""
    scope = resolve_board_scope(request)
    body = await request.json()
    agent_name = body.get("agent", "").strip()
    message = body.get("message", "").strip()
    channel = body.get("channel", "general")
    source_msg_id = body.get("source_msg_id")
    if not agent_name or not message:
        return JSONResponse({"error": "agent and message required"}, status_code=400)

    # Job conversion is delivered as direct runtime work. MCP may be used by the
    # agent as a tool, but it is never the room-delivery or wake mechanism.
    custom_prompt = body.get("prompt", "").strip()
    if not custom_prompt and source_msg_id is not None:
        custom_prompt = (
            f"Convert PDO message #{source_msg_id} into a proposed job. "
            "Use the available job-proposal tool with title<=80 characters and "
            f"body<=500 characters. Source request: {message}"
        )
    # Resolve to instances if multi-instance
    targets = [agent_name]
    if registry:
        resolved = registry.resolve_to_instances(agent_name)
        if resolved:
            targets = resolved
    queued: list[str] = []
    skipped: list[str] = []
    for target in targets:
        if agents.is_available(target):
            result = await agents.trigger(
                target,
                message=message,
                channel=channel,
                prompt=custom_prompt,
                organization_id=scope.organization_id,
                chat_session_id=scope.chat_session_id,
            )
            if result is not None:
                queued.append(target)
            else:
                skipped.append(target)
        else:
            skipped.append(target)
    return {
        "ok": True,
        "triggered": targets,
        "queued": queued,
        "skipped": skipped,
        "organization_id": str(scope.organization_id) if scope.organization_id else None,
        "chat_session_id": str(scope.chat_session_id) if scope.chat_session_id else None,
    }


async def create_job(request: Request):
    """Create a new job."""
    scope = resolve_board_scope(request)
    try:
        payload = BoardWorkflowCreateRequest.model_validate(await request.json())
    except ValidationError as exc:
        return JSONResponse({"error": "invalid request", "details": exc.errors()}, status_code=422)
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    result = jobs.create(
        scope.chat_session_id,
        title=payload.title,
        job_type=payload.type,
        channel=payload.channel,
        created_by=payload.created_by,
        anchor_msg_id=payload.anchor_msg_id,
        assignee=payload.assignee,
        body=payload.body,
        status=payload.status,
        archived=payload.archived,
    )
    # Mark the proposal message as accepted so it persists across refresh
    if payload.anchor_msg_id:
        anchor_msg = store.get_by_id(scope.chat_session_id, payload.anchor_msg_id)
        if anchor_msg and anchor_msg.get("type") == "job_proposal":
            meta = dict(anchor_msg.get("metadata", {}))
            meta["status"] = "accepted"
            updated_msg = store.update_message(
                scope.chat_session_id, payload.anchor_msg_id, {"metadata": meta}
            )
            if updated_msg:
                await _broadcast_to_chat_session(
                    scope.chat_session_id,
                    json.dumps({"type": "edit", "message": updated_msg}),
                )
    # Post breadcrumb in main timeline with job_id for clickable link
    store.add(
        scope.chat_session_id,
        payload.created_by,
        f"Job created: {payload.title}",
        msg_type="job_created",
        channel=payload.channel,
        metadata={"job_id": result["id"]},
    )
    return result


async def update_job(job_id: int, request: Request):
    """Update a job's status, title, or assignee."""
    scope = resolve_board_scope(request)
    try:
        body = BoardWorkflowUpdateRequest.model_validate(await request.json())
    except ValidationError as exc:
        return JSONResponse({"error": "invalid request", "details": exc.errors()}, status_code=422)
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    result = None
    expected_version = body.version
    sid = scope.chat_session_id
    try:
        if body.status is not None:
            result = jobs.update_status(
                sid,
                job_id,
                body.status,
                archived=body.archived,
                expected_version=expected_version,
            )
            expected_version = None
        elif body.archived is not None:
            result = jobs.update_archived(
                sid,
                job_id,
                body.archived,
                expected_version=expected_version,
            )
            expected_version = None
        if body.title is not None:
            result = jobs.update_title(sid, job_id, body.title, expected_version=expected_version)
            expected_version = None
        if body.assignee is not None:
            result = jobs.update_assignee(
                sid, job_id, body.assignee, expected_version=expected_version
            )
    except JobVersionConflict as exc:
        return _job_version_conflict_response(exc)
    if result is None:
        return JSONResponse({"error": "not found or invalid"}, status_code=404)
    return result


async def reorder_jobs(request: Request):
    """Reorder jobs within a status group (globally, not per-channel)."""
    scope = resolve_board_scope(request)
    try:
        body = BoardWorkflowReorderRequest.model_validate(await request.json())
    except ValidationError as exc:
        return JSONResponse({"error": "invalid request", "details": exc.errors()}, status_code=422)
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    updated = jobs.reorder(scope.chat_session_id, status=body.status, ordered_ids=body.ordered_ids)
    return {"ok": True, "updated": len(updated)}


async def get_job_messages(job_id: int, request: Request):
    """Get all messages in a job."""
    scope = resolve_board_scope(request)
    msgs = jobs.get_messages(scope.chat_session_id, job_id)
    if msgs is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return msgs


async def post_job_message(job_id: int, request: Request):
    """Post a message to a job."""
    scope = resolve_board_scope(request)
    try:
        body = BoardWorkflowMessageCreateRequest.model_validate(await request.json())
    except ValidationError as exc:
        return JSONResponse({"error": "invalid request", "details": exc.errors()}, status_code=422)
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    if not body.text and not body.attachments:
        return JSONResponse({"error": "text or attachments required"}, status_code=400)
    sid = scope.chat_session_id
    msg = jobs.add_message(
        sid,
        job_id,
        body.sender,
        body.text,
        attachments=body.attachments,
        msg_type=body.type,
    )
    if msg is None:
        return JSONResponse({"error": "job not found"}, status_code=404)

    job = jobs.get(sid, job_id)
    if job:
        channel = job.get("channel", "general")
        raw_targets = router.get_targets(body.sender, body.text, channel, sid)
        targets = []
        for t in raw_targets:
            if registry:
                targets.extend(registry.resolve_to_instances(t))
            else:
                targets.append(t)
        targets = list(dict.fromkeys(targets))

        chat_msg = f"{body.sender}: {body.text}" if body.text else ""
        for target in targets:
            if registry:
                inst = registry.get_instance(target)
                if inst and inst.get("state") == "pending":
                    continue
            if agents.is_available(target):
                await agents.trigger(
                    target,
                    message=chat_msg,
                    channel=channel,
                    job_id=job_id,
                    organization_id=scope.organization_id,
                    chat_session_id=scope.chat_session_id,
                )

    return msg


async def delete_job_message(job_id: int, msg_id: int, request: Request):
    """Soft-delete a message in a job thread."""
    scope = resolve_board_scope(request)
    attachments = _job_message_attachments_for_delete(scope.chat_session_id, job_id, msg_id)
    result = jobs.delete_message(scope.chat_session_id, job_id, msg_id)
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    _delete_attachment_objects(attachments)
    return {"ok": True, **result}


async def resolve_job_message(job_id: int, msg_index: int, request: Request):
    """Resolve a suggestion message (accept/dismiss)."""
    scope = resolve_board_scope(request)
    try:
        body = BoardWorkflowMessageResolveRequest.model_validate(await request.json())
    except ValidationError as exc:
        return JSONResponse({"error": "invalid request", "details": exc.errors()}, status_code=422)
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    resolution = body.resolution
    sid = scope.chat_session_id
    job = jobs.get(sid, job_id)
    if not job:
        return JSONResponse({"error": "not found"}, status_code=404)
    msg = jobs.resolve_message(sid, job_id, msg_index, resolution)
    if msg is None:
        return JSONResponse({"error": "invalid message index"}, status_code=400)

    # If accepted, trigger the suggesting agent with context
    if resolution == "accepted" and msg.get("sender"):
        agent_name = msg["sender"]
        channel = job.get("channel", "general")
        if agents.is_available(agent_name):
            await agents.trigger(
                agent_name,
                message=f"Your suggestion was accepted: {msg.get('text', '')}",
                channel=channel,
                job_id=job_id,
                organization_id=scope.organization_id,
                chat_session_id=scope.chat_session_id,
            )

    return {"ok": True, "resolution": resolution}


async def delete_job(job_id: int, request: Request):
    """Delete or archive a job. ?permanent=true for real delete."""
    scope = resolve_board_scope(request)
    permanent = request.query_params.get("permanent", "").lower() == "true"
    sid = scope.chat_session_id
    if permanent:
        result = jobs.delete(sid, job_id)
    else:
        result = jobs.update_status(sid, job_id, "closed", archived=True)
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return result


# --- Locked API ---


async def get_locked(request: Request, status: str = ""):
    scope = resolve_board_scope(request)
    st = status if status else None
    return JSONResponse(locked.list_all(scope.chat_session_id, status=st))


async def create_locked(request: Request):
    scope = resolve_board_scope(request)
    body = await request.json()
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    sender = (body.get("sender") or room_settings.get("username", "user")).strip()
    result = locked.create(
        scope.chat_session_id,
        text,
        sender,
        body.get("reason") or "",
        details=body.get("details") or "",
    )
    if result is None:
        return JSONResponse({"error": "text required"}, status_code=400)
    return JSONResponse(result)


async def update_locked(locked_id: int, request: Request):
    scope = resolve_board_scope(request)
    body = await request.json()
    sender = (body.get("sender") or room_settings.get("username", "user")).strip()
    action = (body.get("action") or "").strip().lower()
    sid = scope.chat_session_id
    if action == "archive":
        result = locked.archive(sid, locked_id, updated_by=sender)
    elif action == "restore":
        result = locked.restore(sid, locked_id, updated_by=sender)
    else:
        result = locked.edit(
            sid,
            locked_id,
            text=body.get("text") if "text" in body else None,
            details=body.get("details") if "details" in body else None,
            reason=body.get("reason") if "reason" in body else None,
            updated_by=sender,
        )
    if result is None:
        return JSONResponse({"error": "not found or invalid"}, status_code=404)
    return JSONResponse(result)


async def delete_locked(locked_id: int, request: Request):
    scope = resolve_board_scope(request)
    result = locked.delete(scope.chat_session_id, locked_id)
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"ok": True, "deleted": result})


# --- Workspace files API (Changes/Code/Files docks) ---


async def get_workspace_tree():
    try:
        return JSONResponse(await asyncio.to_thread(workspace_files.list_tree))
    except workspace_files.WorkspaceFilesError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


async def get_workspace_changes():
    try:
        return JSONResponse(await asyncio.to_thread(workspace_files.list_changes))
    except workspace_files.WorkspaceFilesError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


async def get_workspace_file(path: str = ""):
    try:
        return JSONResponse(await asyncio.to_thread(workspace_files.read_file, path))
    except workspace_files.WorkspaceFilesError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


async def get_workspace_diff(path: str = ""):
    try:
        return JSONResponse(await asyncio.to_thread(workspace_files.read_diff, path))
    except workspace_files.WorkspaceFilesError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


async def get_workspace_diff_document(context: int = 3, interHunkContext: int = 0):
    try:
        return JSONResponse(
            await asyncio.to_thread(
                workspace_files.read_diff_document,
                context=context,
                inter_hunk_context=interHunkContext,
            )
        )
    except workspace_files.WorkspaceFilesError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


async def save_workspace_file(request: Request):
    body = await request.json()
    try:
        return JSONResponse(
            workspace_files.write_file(str(body.get("path") or ""), str(body.get("content") or ""))
        )
    except workspace_files.WorkspaceFilesError as error:
        return JSONResponse({"error": str(error)}, status_code=error.status)


# --- Pins API ---


def _pin_response(message: dict, status: str) -> dict:
    return {
        "message_id": message["id"],
        "status": status,
        "message": {
            "id": message["id"],
            "sender": message.get("sender", ""),
            "text": message.get("text", ""),
            "type": message.get("type", "chat"),
            "time": message.get("time", ""),
            "timestamp": message.get("timestamp"),
            "channel": message.get("channel", "general"),
        },
    }


async def get_pins(request: Request, status: str = ""):
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    requested_status = status.strip() or None
    if requested_status and requested_status not in {"todo", "done"}:
        return JSONResponse({"error": "invalid status"}, status_code=400)
    items = []
    for msg in store.get_todo_messages(sid, status=requested_status):
        pin_status = store.get_todo_status(sid, int(msg["id"]))
        if pin_status:
            items.append(_pin_response(msg, pin_status))
    return JSONResponse(items)


async def create_pin(request: Request):
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    try:
        body = await request.json()
        message_id = int(body.get("message_id", -1))
    except Exception:
        return JSONResponse({"error": "message_id required"}, status_code=400)
    if message_id < 0:
        return JSONResponse({"error": "message_id required"}, status_code=400)
    if not store.add_todo(sid, message_id):
        return JSONResponse({"error": "message not found"}, status_code=404)
    message = store.get_by_id(sid, message_id)
    if not message:
        return JSONResponse({"ok": True, "message_id": message_id, "status": "todo"})
    return JSONResponse(_pin_response(message, "todo"))


async def update_pin(message_id: int, request: Request):
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    action = (body.get("action") or "").strip().lower()
    next_status = (body.get("status") or "").strip().lower()
    if not action and next_status:
        action = "done" if next_status == "done" else "reopen" if next_status == "todo" else ""

    if action == "done":
        ok = store.complete_todo(sid, message_id)
        status = "done"
    elif action == "reopen":
        ok = store.reopen_todo(sid, message_id)
        status = "todo"
    elif action == "remove":
        ok = store.remove_todo(sid, message_id)
        status = None
    else:
        return JSONResponse({"error": "invalid action"}, status_code=400)
    if not ok:
        return JSONResponse({"error": "message not found or pin state invalid"}, status_code=404)
    return JSONResponse({"ok": True, "message_id": message_id, "status": status})


async def delete_pin(message_id: int, request: Request):
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    if not store.remove_todo(sid, message_id):
        return JSONResponse({"error": "message not found or pin state invalid"}, status_code=404)
    return JSONResponse({"ok": True, "message_id": message_id, "status": None})


async def clear_pins(request: Request):
    if store is None:
        return JSONResponse({"error": "message store not configured"}, status_code=503)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    removed = []
    for message_id in list(store.get_todos(sid).keys()):
        if store.remove_todo(sid, int(message_id)):
            removed.append(int(message_id))
    return JSONResponse({"ok": True, "removed": removed})


async def get_roles():
    """Get all agent roles."""
    from app.mcp import bridge as mcp_bridge

    return mcp_bridge.get_all_roles()


async def set_agent_role(agent_name: str, request: Request):
    """Set or clear an agent's role."""
    from app.mcp import bridge as mcp_bridge

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    role = body.get("role", "").strip()
    mcp_bridge.set_role(agent_name, role)
    await broadcast_status()
    return JSONResponse({"ok": True, "role": role})


# --- Rules API ---


async def get_rules(request: Request):
    """Get all rules (all states)."""
    scope = resolve_board_scope(request)
    return JSONResponse(rules.list_all(scope.chat_session_id))


async def create_rule(request: Request):
    """Create a rule proposal, optionally promoting it to draft or active."""
    scope = resolve_board_scope(request)
    if rules is None:
        return JSONResponse({"error": "rules store not configured"}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    text = (body.get("text") or body.get("rule") or "").strip()
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    status = (body.get("status") or "draft").strip().lower()
    if status not in {"active", "draft", "pending", "archived", "archive", ""}:
        return JSONResponse({"error": "invalid status"}, status_code=400)
    author = body.get("author") or body.get("sender") or room_settings.get("username", "user")
    created = rules.propose(scope.chat_session_id, text, str(author), body.get("reason") or "")
    if created is None:
        return JSONResponse({"error": "rule limit reached"}, status_code=400)

    result = created
    sid = scope.chat_session_id
    if status == "active":
        result = rules.activate(sid, int(created["id"]))
    elif status == "draft":
        result = rules.make_draft(sid, int(created["id"]))
    elif status in {"archived", "archive"}:
        result = rules.deactivate(sid, int(created["id"]))
    elif status in {"pending", ""}:
        result = created
    if result is None:
        rules.delete(sid, int(created["id"]))
        return JSONResponse(
            {"error": "rule could not be created with requested status"}, status_code=400
        )
    return JSONResponse(result)


async def update_rule(rule_id: int, request: Request):
    """Edit or change status for a rule."""
    scope = resolve_board_scope(request)
    if rules is None:
        return JSONResponse({"error": "rules store not configured"}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)

    action = (body.get("action") or body.get("status") or "").strip().lower()
    if action not in {"", "edit", "activate", "active", "draft", "archive", "archived"}:
        return JSONResponse({"error": "invalid action"}, status_code=400)

    sid = scope.chat_session_id
    result = None
    if "text" in body or "rule" in body or "reason" in body:
        text = body.get("text") if "text" in body else body.get("rule")
        result = rules.edit(
            sid,
            rule_id,
            text=text if text is not None else None,
            reason=body.get("reason") if "reason" in body else None,
        )

    if action in {"activate", "active"}:
        result = rules.activate(sid, rule_id)
    elif action == "draft":
        result = rules.make_draft(sid, rule_id)
    elif action in {"archive", "archived"}:
        result = rules.deactivate(sid, rule_id)
    elif action in {"", "edit"}:
        pass
    if result is None:
        return JSONResponse({"error": "not found or invalid"}, status_code=404)
    return JSONResponse(result)


async def delete_rule(rule_id: int, request: Request):
    if rules is None:
        return JSONResponse({"error": "rules store not configured"}, status_code=503)
    scope = resolve_board_scope(request)
    result = rules.delete(scope.chat_session_id, rule_id)
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"ok": True, "deleted": result})


async def get_active_rules(request: Request):
    """Get compact active rules for agent injection."""
    scope = resolve_board_scope(request)
    data = rules.active_list(scope.chat_session_id)
    data["refresh_interval"] = room_settings.get("rules_refresh_interval", 10)
    return JSONResponse(data)


async def remind_agents(request: Request):
    """Set remind flag â€” agents get rules on next trigger."""
    scope = resolve_board_scope(request)
    rules.set_remind(scope.chat_session_id)
    await _broadcast_to_chat_session(
        scope.chat_session_id, json.dumps({"type": "rules_remind", "data": {}})
    )
    return JSONResponse({"ok": True})


async def report_rule_sync(agent_name: str, request: Request):
    """Wrapper reports that an agent has seen rules at a given epoch."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    epoch = body.get("epoch", 0)
    rules.report_agent_sync(agent_name, epoch)
    # Clear remind flag once any agent has seen the updated rules
    rules.clear_remind()
    return JSONResponse({"ok": True})


async def get_rules_freshness(request: Request):
    """Get per-agent sync status."""
    scope = resolve_board_scope(request)
    return JSONResponse(rules.agent_freshness(scope.chat_session_id))


async def agent_websocket_endpoint(websocket: WebSocket):
    authorization = str(websocket.headers.get("authorization") or "")
    prefix = "bearer "
    if not authorization.casefold().startswith(prefix):
        await websocket.accept()
        await websocket.close(code=4003, reason="runtime bearer credential required")
        return
    connection_token = authorization[len(prefix) :].strip()
    runtime_session_id = websocket.query_params.get("runtime_session_id", "").strip()
    if not runtime_session_id or not connection_token:
        await websocket.accept()
        await websocket.close(code=4003, reason="runtime connection scope required")
        return

    async def persist_reply(runtime: dict[str, Any], frame: dict[str, Any]) -> None:
        text = str(frame.get("text") or "").strip()
        channel = str(frame.get("channel") or "general").strip() or "general"
        if not text:
            return
        delivery_id = str(frame.get("delivery_id") or "").strip()
        message = _timeline_add(
            runtime["chat_session_id"],
            sender=runtime["actor_id"],
            text=text,
            msg_type="message",
            channel=channel,
            skip_reason="agent_room_socket_reply",
            author_actor_id=str(runtime["actor_id"]),
            metadata={"routine_delivery_id": delivery_id} if delivery_id else None,
        )
        if delivery_id and getattr(app.state, "routine_store", None) is not None:
            from app.routine_completion import complete_routine_reply
            import time as _time
            sequence = message.get("id") if isinstance(message, dict) and type(message.get("id")) is int else None
            await asyncio.to_thread(
                complete_routine_reply,
                routine_store=app.state.routine_store,
                queue_store=agent_queue_store,
                runtime=runtime,
                delivery_id=delivery_id,
                reply_sequence=sequence,
                now=_time.time(),
            )

    async def connected(runtime: dict[str, Any]) -> None:
        _timeline_add(
            runtime["chat_session_id"],
            sender=runtime["actor_id"],
            text=f"{runtime['actor_id']} entered the chat",
            msg_type="join",
            channel="general",
            skip_reason="agent_room_socket_connect",
        )
        await broadcast_status()

    await app.state.agent_room_hub.serve(
        websocket,
        runtime_session_id=runtime_session_id,
        connection_token=connection_token,
        on_reply=persist_reply,
        on_connected=connected,
    )


async def register_agent(request: Request):
    """Wrapper calls this to register a new agent instance.

    Optional body fields for invoker binding:
    - process_id / vscode_pid: ephemeral OS process identity
    - definition_public_id + organization_public_id: link to builder definition
    - organization_public_id + session_hash: room for join system message
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid JSON document"}, status_code=400)
    base = str(body.get("base") or "").strip()
    label = body.get("label")
    if not base:
        return JSONResponse({"error": "base is required"}, status_code=400)
    provider_base = base.casefold()
    kind_raw = body.get("kind") or body.get("client") or body.get("seat_kind")
    kind_s = str(kind_raw).strip().casefold() if kind_raw is not None else ""

    governed_keys = {
        "actor_id",
        "harness_profile_id",
        "model_profile_id",
        "runtime_session_id",
        "repository_public_id",
    }
    governed_requested = any(key in body for key in governed_keys)
    if not governed_requested:
        return JSONResponse(
            {"error": "agent registration requires an exact governed runtime launch"},
            status_code=403,
        )
    governed_registration: dict[str, Any] | None = None
    if governed_requested:
        required_text = (
            "actor_id",
            "harness_profile_id",
            "runtime_session_id",
            "repository_public_id",
            "organization_public_id",
            "project_public_id",
            "session_hash",
        )
        missing = [key for key in required_text if not str(body.get(key) or "").strip()]
        if missing:
            return JSONResponse(
                {
                    "error": "governed runtime metadata is incomplete",
                    "missing": missing,
                },
                status_code=400,
            )
        if provider_base not in {"codex", "grok"} or (kind_s and kind_s != "cli"):
            return JSONResponse(
                {"error": "governed runtime provider or seat kind is invalid"},
                status_code=409,
            )
        model_profile_id = body.get("model_profile_id")
        if model_profile_id is not None and not isinstance(model_profile_id, str):
            return JSONResponse(
                {"error": "governed runtime model profile is invalid"},
                status_code=400,
            )
        actor_id = str(body["actor_id"]).strip()
        harness_profile_id = str(body["harness_profile_id"]).strip()
        runtime_session_id = str(body["runtime_session_id"]).strip()
        repository_public_id = str(body["repository_public_id"]).strip()
        organization_public_id = str(body["organization_public_id"]).strip()
        project_public_id = str(body["project_public_id"]).strip()
        session_hash = str(body["session_hash"]).strip()
        identity = getattr(app.state, "identity_store", None)
        invocation_store = getattr(app.state, "runtime_invocation_store", None)
        if identity is None or invocation_store is None:
            return JSONResponse(
                {"error": "governed runtime registration is unavailable"},
                status_code=503,
            )
        try:
            from app.session_scope import SessionScopeError, build_runtime_chat_scope
            from app.stores.runtime_invocations_db import (
                RuntimeRegistrationMismatchError,
            )

            governed_scope = build_runtime_chat_scope(
                identity,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
                session_hash=session_hash,
            )
            authorization = str(request.headers.get("authorization") or "")
            if not authorization.casefold().startswith("bearer "):
                raise RuntimeRegistrationMismatchError("runtime connection credential is required")
            invocation_store.validate_connection_token(
                runtime_session_id,
                authorization[7:].strip(),
            )
            candidate = invocation_store.validate_registration_exact(
                runtime_session_id,
                organization_id=governed_scope.organization_id,
                project_id=governed_scope.project_id,
                chat_session_id=governed_scope.chat_session_id,
                repository_public_id=repository_public_id,
                actor_id=actor_id,
                harness_profile_id=harness_profile_id,
                model_profile_id=model_profile_id,
                provider_base=provider_base,
            )
        except (
            LookupError,
            ValueError,
            SessionScopeError,
            RuntimeRegistrationMismatchError,
        ):
            return JSONResponse(
                {"error": "runtime registration metadata does not match the launch"},
                status_code=409,
            )

        actor_role = str(candidate.get("actor_role") or "worker").casefold()
        actor_label = {
            "worker": "General",
            "manager": "Maintainer",
            "principal": "Principal",
        }.get(actor_role, actor_id)
        actor_color = {
            "worker": "#2563eb",
            "manager": "#7c3aed",
            "principal": "#b45309",
        }.get(actor_role, "#64748b")
        registry.seed(
            {
                actor_id: {
                    "label": actor_label,
                    "color": actor_color,
                }
            },
            governed=True,
        )
        governed_registration = {
            "scope": governed_scope,
            "runtime_session_id": runtime_session_id,
            "repository_public_id": repository_public_id,
            "actor_id": actor_id,
            "harness_profile_id": harness_profile_id,
            "model_profile_id": model_profile_id,
            "provider_base": provider_base,
        }
        # The durable actor, not its interchangeable harness, owns the room seat.
        base = actor_id
        label = actor_label
        kind_s = "cli"
    # PO standing workers / Call CLI pass singleton=true so re-register reclaims "grok"
    # instead of minting "grok-2" after API restart / token expiry.
    singleton = bool(
        governed_requested
        or body.get("singleton")
        or body.get("reclaim")
        or body.get("replace_existing")
    )
    try:
        registration_metadata = {
            "organization_id": str(governed_registration["scope"].organization_id),
            "project_id": str(governed_registration["scope"].project_id),
            "chat_session_id": str(governed_registration["scope"].chat_session_id),
            "actor_id": governed_registration["actor_id"],
            "harness_profile_id": governed_registration["harness_profile_id"],
            "model_profile_id": governed_registration["model_profile_id"],
            "runtime_session_id": governed_registration["runtime_session_id"],
            "repository_public_id": governed_registration["repository_public_id"],
            "provider_base": governed_registration["provider_base"],
        }
        result = registry.register(
            base,
            label,
            singleton=singleton,
            kind=kind_s or None,
            **registration_metadata,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    if result is None:
        return JSONResponse({"error": f"unknown base: {base}"}, status_code=400)

    # Resolve room for join timeline (prefer explicit body over process ContextVar).
    join_chat_session_id = active_chat_session_id()
    join_organization_id = None
    join_project_id = None
    definition_id = None
    definition_store = getattr(app.state, "agent_definition_store", None)
    identity = getattr(app.state, "identity_store", None)
    organization_public_id = str(body.get("organization_public_id") or "").strip()
    project_public_id = str(body.get("project_public_id") or "").strip()
    session_hash = str(body.get("session_hash") or "").strip()
    definition_public_id = str(body.get("definition_public_id") or "").strip()
    if governed_registration is not None:
        room = governed_registration["scope"]
        join_chat_session_id = room.chat_session_id
        join_organization_id = room.organization_id
        join_project_id = room.project_id
        if not registry.bind_board_scope(
            result["name"],
            organization_id=join_organization_id,
            project_id=room.project_id,
            chat_session_id=join_chat_session_id,
            runtime_session_id=governed_registration["runtime_session_id"],
        ):
            registry.deregister(
                result["name"],
                organization_id=join_organization_id,
                runtime_session_id=governed_registration["runtime_session_id"],
            )
            return JSONResponse(
                {"error": "runtime room binding failed"},
                status_code=409,
            )
        result["organization_id"] = join_organization_id
        result["project_id"] = room.project_id
        result["chat_session_id"] = join_chat_session_id
    from app.mcp import bridge as mcp_bridge

    # Registration proves launch identity. Only /ws/agents owns online presence.
    join_project_id = join_project_id or _project_id_for_chat_session(join_chat_session_id)
    if definition_store and definition_public_id and join_organization_id and join_project_id:
        found = definition_store.get_by_public_id(
            organization_id=join_organization_id,
            project_id=join_project_id,
            public_id=definition_public_id,
        )
        if found:
            definition_id = found["id"]
    from app.runtime.process_binding import parse_positive_pid

    process_id = parse_positive_pid(body.get("process_id"))
    vscode_pid = parse_positive_pid(body.get("vscode_pid"))
    health_port = parse_positive_pid(body.get("health_port") or body.get("port"))
    if definition_store:
        try:
            binding = definition_store.upsert_runtime_binding(
                instance_name=result["name"],
                definition_id=definition_id,
                organization_id=join_organization_id,
                chat_session_id=join_chat_session_id,
                process_id=process_id,
                vscode_pid=vscode_pid,
                health_port=health_port,
            )
            result["runtime_binding"] = binding
        except Exception as exc:
            log.warning("runtime binding upsert failed for %s: %s", result["name"], exc)

    # If slot 1 was renamed (e.g. "claude" → "claude-1"), migrate state
    renamed = result.pop("_renamed_slot1", None)
    if renamed:
        mcp_bridge.migrate_identity(renamed["old"], renamed["new"])
        _migrate_terminal_snapshot(renamed["old"], renamed["new"])
        if definition_store:
            old_binding = definition_store.get_runtime_binding(renamed["old"])
            if old_binding:
                definition_store.delete_runtime_binding(renamed["old"])
                definition_store.upsert_runtime_binding(
                    instance_name=renamed["new"],
                    definition_id=old_binding.get("definition_id"),
                    organization_id=old_binding.get("organization_id"),
                    chat_session_id=old_binding.get("chat_session_id"),
                    process_id=old_binding.get("process_id"),
                    vscode_pid=old_binding.get("vscode_pid"),
                    health_port=old_binding.get("health_port"),
                )
        sid = join_chat_session_id or active_chat_session_id()
        if sid and store:
            store.rename_sender(sid, renamed["old"], renamed["new"])
        rename_event = json.dumps(
            {
                "type": "agent_renamed",
                "old_name": renamed["old"],
                "new_name": renamed["new"],
            }
        )
        if sid:
            _schedule_runtime_coroutine(_broadcast_to_chat_session(sid, rename_event))
        else:
            # Agent registration can happen outside a room context.
            _schedule_runtime_coroutine(_broadcast(rename_event))
    # Broadcast pending_instance event so UI can show naming lightbox
    if result.get("state") == "pending":
        pending_event = json.dumps(
            {
                "type": "pending_instance",
                "name": result["name"],
                "base": base,
                "label": result.get("label", result["name"]),
                "color": result.get("color", "#888"),
            }
        )
        if join_chat_session_id:
            _schedule_runtime_coroutine(
                _broadcast_to_chat_session(str(join_chat_session_id), pending_event)
            )
    native = getattr(app.state, "native_file_transport", None)
    if (native and request.client and request.client.host in ("127.0.0.1", "::1")
            and governed_registration["provider_base"] == "codex"):
        try:
            current = app.state.session_chat_store.read_runtime_chat_scope(
                organization_id=result["organization_id"], project_id=result["project_id"],
                parent_chat_session_id=result["chat_session_id"], chat_hash=None)
            if current and current.is_main is True:
                offer = native.grant(result)
                if offer:
                    result["file_inspection"] = offer
        except (RuntimeChatScopeError, SQLAlchemyError):
            pass
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


async def deregister_agent(name: str, request: Request):
    """Wrapper calls this on shutdown to remove its instance."""
    auth_inst = _resolve_authenticated_agent(request)
    presented_token = _extract_agent_token(request)
    if presented_token and not auth_inst:
        return JSONResponse({"error": "stale_session"}, status_code=409)
    if not auth_inst or not auth_inst.get("runtime_session_id"):
        return JSONResponse({"error": "authenticated agent session required"}, status_code=403)
    name = auth_inst["name"]

    result = registry.deregister(
        name,
        organization_id=(auth_inst or {}).get("organization_id"),
        runtime_session_id=(auth_inst or {}).get("runtime_session_id"),
    )
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    _reconcile_governed_deregistration(result, clean=True)
    # Clean up runtime state (presence, activity, cursors, rename chains)
    from app.mcp import bridge as mcp_bridge

    if not registry.is_registered(name):
        mcp_bridge.purge_identity(name)
        registry.clean_renames_for(name)
    # If the remaining instance was renamed back (e.g. "claude-1" â†’ "claude"), migrate state
    renamed = result.pop("_renamed_back", None)
    if renamed:
        mcp_bridge.migrate_identity(renamed["old"], renamed["new"])
        _migrate_terminal_snapshot(renamed["old"], renamed["new"])
        sid = active_chat_session_id()
        if sid and store:
            store.rename_sender(sid, renamed["old"], renamed["new"])
        rename_event = json.dumps(
            {
                "type": "agent_renamed",
                "old_name": renamed["old"],
                "new_name": renamed["new"],
            }
        )
        if sid:
            _schedule_runtime_coroutine(_broadcast_to_chat_session(sid, rename_event))
        else:
            # Agent deregistration can happen outside a room context.
            _schedule_runtime_coroutine(_broadcast(rename_event))
    return JSONResponse({"ok": True})


def _migrate_terminal_snapshot(old_name: str, new_name: str):
    with terminal_snapshots_lock:
        snap = terminal_snapshots.pop(old_name, None)
        if snap:
            snap = dict(snap)
            snap["name"] = new_name
            terminal_snapshots[new_name] = snap


async def rename_agent_label(name: str, request: Request):
    """Rename an agent (human-initiated from UI). Changes identity + label."""
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    label = body.get("label", "").strip()
    if not label:
        return JSONResponse({"error": "label is required"}, status_code=400)

    import re as _re

    new_id = _re.sub(r"[^a-z0-9-]", "", label.lower().replace(" ", "-")).strip("-")
    if not new_id:
        new_id = name

    if new_id == name:
        # Same ID â€” label-only change
        if registry.set_label(name, label):
            return JSONResponse({"ok": True})
        return JSONResponse({"error": "not found"}, status_code=404)

    result = registry.rename(name, new_id, label)
    if isinstance(result, str):
        # Rename failed â€” try label-only as fallback
        if registry.set_label(name, label):
            return JSONResponse({"ok": True, "warning": result})
        return JSONResponse({"error": result}, status_code=400)

    from app.mcp import bridge as mcp_bridge

    mcp_bridge.migrate_identity(name, new_id)
    _migrate_terminal_snapshot(name, new_id)
    # Update sender on all historical messages
    store.rename_sender(sid, name, new_id)
    return JSONResponse({"ok": True, "new_name": new_id})


async def heartbeat(agent_name: str, request: Request):
    """Wrapper calls this to keep presence alive and report activity.

    Returns the canonical name from the registry so the wrapper can
    detect renames (e.g. claim renamed 'claude-2' to 'claude-music').
    """
    from app.mcp import bridge as mcp_bridge

    auth_inst = _resolve_authenticated_agent(request)
    presented_token = _extract_agent_token(request)
    if presented_token and not auth_inst:
        return JSONResponse({"error": "stale_session"}, status_code=409)
    if not auth_inst or not auth_inst.get("runtime_session_id"):
        return JSONResponse({"error": "authenticated agent session required"}, status_code=403)

    current_name = auth_inst["name"]
    registry.touch_presence(
        current_name,
        organization_id=auth_inst.get("organization_id"),
        runtime_session_id=auth_inst.get("runtime_session_id"),
    )
    # Optional activity report from wrapper's terminal monitor
    _activity_changed = False
    try:
        body = await request.json()
        if "active" in body:
            active_val = bool(body["active"])
            was_active = mcp_bridge._activity.get(current_name, False)
            mcp_bridge.set_active(current_name, active_val)
            _activity_changed = was_active != active_val
    except Exception:
        pass  # No body = plain heartbeat
    # Immediately broadcast on activity state change (don't wait for background checker)
    if _activity_changed:
        await broadcast_status()
    # Return canonical name so wrapper can track renames
    resp = {"ok": True, "name": current_name}
    if registry:
        # Follow rename chain (e.g. claude-2 was renamed to claude-music)
        canonical = registry.resolve_name(current_name)
        inst = registry.get_instance(
            canonical,
            organization_id=(auth_inst or {}).get("organization_id"),
            runtime_session_id=(auth_inst or {}).get("runtime_session_id"),
        )
        # If rename chain didn't help, try family-based lookup
        # (handles case where _renames was cleared by server restart but
        # the instance was claimed/renamed via MCP)
        if not inst:
            base = current_name.split("-")[0] if "-" in current_name else current_name
            family_inst = registry.get_family_instance(base)
            if family_inst:
                inst = family_inst
                canonical = inst["name"]
        if inst:
            resp["name"] = inst["name"]
            resp["pending"] = inst.get("state") == "pending"
    return resp


# Serve uploaded images
# --- Sessions API ---


async def get_session_templates(request: Request):
    if not session_store:
        return JSONResponse({"error": "sessions not configured"}, status_code=500)
    scope = resolve_board_scope(request)
    return JSONResponse(session_store.get_templates(organization_id=scope.organization_id))


async def get_active_session(request: Request, channel: str = "general"):
    if not session_engine:
        return JSONResponse(None)
    scope = resolve_board_scope(request)
    session = session_engine.get_active(channel, chat_session_id=scope.chat_session_id)
    return JSONResponse(session)


async def get_all_active_sessions(request: Request):
    if not session_engine:
        return JSONResponse([])
    scope = resolve_board_scope(request)
    return JSONResponse(session_engine.list_active(chat_session_id=scope.chat_session_id))


async def start_session(request: Request):
    if not session_engine or not session_store:
        return JSONResponse({"error": "sessions not configured"}, status_code=500)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    body = await request.json()
    template_id = body.get("template_id", "")
    draft_message_id = body.get("draft_message_id")
    channel = body.get("channel", "general")
    cast = body.get("cast", {})
    goal = body.get("goal", "")
    started_by = body.get("started_by", "user")

    # If running from a draft, load the inline template from message metadata
    tmpl = None
    if draft_message_id:
        draft_msg = store.get_by_id(sid, int(draft_message_id))
        if not draft_msg:
            return JSONResponse({"error": "draft message not found"}, status_code=404)
        meta = draft_msg.get("metadata", {})
        if not meta.get("valid"):
            return JSONResponse({"error": "draft is not valid"}, status_code=400)
        tmpl = meta.get("template")
        if not tmpl:
            return JSONResponse({"error": "draft has no template"}, status_code=400)
        # Register as a temporary template
        template_id = tmpl.get("id", f"draft-{draft_message_id}")
        tmpl["id"] = template_id
        tmpl["is_custom"] = True
        session_store._templates[template_id] = tmpl

    # Validate template exists
    if not tmpl:
        tmpl = session_store.get_template(template_id, organization_id=scope.organization_id)
    if not tmpl:
        return JSONResponse({"error": f"unknown template: {template_id}"}, status_code=400)

    # Auto-fill cast from available agents if not fully provided
    if not cast:
        online = registry.get_active_names() if registry else []
        roles = tmpl.get("roles", [])
        cast = _auto_cast(roles, online, started_by)
        if not cast:
            return JSONResponse(
                {"error": "not enough agents online to fill all roles"},
                status_code=400,
            )

    session = session_engine.start_session(
        template_id,
        channel,
        cast,
        started_by,
        goal,
        chat_session_id=scope.chat_session_id,
        organization_id=scope.organization_id,
    )
    if not session:
        return JSONResponse(
            {"error": "could not start session (one may already be active)"}, status_code=409
        )

    # Add start banner to chat (only after confirmed success)
    store.add(
        sid,
        "system",
        f"Session started: {tmpl.get('name', template_id)}",
        msg_type="session_start",
        channel=channel,
        metadata={"template_id": template_id, "goal": goal, "session_id": session["id"]},
    )
    session_engine.emit_current_phase_banner(session)

    return JSONResponse(session)


async def end_session(session_id: int):
    if not session_engine:
        return JSONResponse({"error": "sessions not configured"}, status_code=500)
    session = session_engine.end_session(session_id)
    if not session:
        return JSONResponse({"error": "session not found or already ended"}, status_code=404)

    # Banner is added by _on_session_change("interrupt", ...) callback
    return JSONResponse(session)


async def request_session_draft(request: Request):
    """Ask an agent to design a session template. Called by the 'Design a session' UI."""
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    body = await request.json()
    agent_name = body.get("agent", "").strip()
    description = body.get("description", "").strip()
    channel = body.get("channel", "general")
    sender = body.get("sender", "user")
    if not agent_name or not description:
        return JSONResponse({"error": "agent and description required"}, status_code=400)

    mention_str = f"@{agent_name}"
    store.add(
        sid,
        "system",
        f"Requested session draft from {mention_str}. Wait for a proposal.",
        channel=channel,
    )
    store.add(
        sid,
        sender,
        f"{mention_str} Design a session workflow for: **{description}**\n\n"
        "Respond with a single chat message containing a fenced JSON code block with this exact structure:\n"
        "```session\n"
        '{"name": "...", "description": "...", "roles": ["role1", "role2", ...], '
        '"phases": [{"name": "...", "participants": ["role1"], "prompt": "...", "is_output": false}, ...]}\n'
        "```\n"
        "Rules: max 6 roles, max 6 phases, max 4 participants per phase, max 200 chars per prompt. "
        "Mark exactly one phase as `is_output: true` (the final deliverable). "
        f"Keep it focused and sequential. Use the chat_send tool to post your response in the #{channel} channel. "
        "Do NOT respond only in your terminal.",
        channel=channel,
        msg_type="session_request",
        metadata={"session_request": True, "mentions": [f"@{agent_name}"], "request": description},
    )
    return JSONResponse({"ok": True})


async def save_draft(request: Request):
    if not session_store:
        return JSONResponse({"error": "sessions not configured"}, status_code=500)
    scope = resolve_board_scope(request)
    sid = scope.chat_session_id
    body = await request.json()
    msg_id = body.get("message_id")
    if not msg_id:
        return JSONResponse({"error": "message_id required"}, status_code=400)
    msg = store.get_by_id(sid, int(msg_id))
    if not msg:
        return JSONResponse({"error": "message not found"}, status_code=404)
    meta = msg.get("metadata", {})
    if not meta.get("valid"):
        return JSONResponse({"error": "draft is not valid"}, status_code=400)
    tmpl = meta.get("template")
    if not tmpl:
        return JSONResponse({"error": "no template in draft"}, status_code=400)

    tmpl.setdefault("id", f"custom-{msg_id}")
    session_store.save_custom_template(tmpl, organization_id=scope.organization_id)
    return JSONResponse({"ok": True, "template_id": tmpl["id"]})


async def delete_session_template(template_id: str, request: Request):
    if not session_store:
        return JSONResponse({"error": "sessions not configured"}, status_code=500)
    scope = resolve_board_scope(request)
    deleted = session_store.delete_custom_template(
        template_id, organization_id=scope.organization_id
    )
    if not deleted:
        return JSONResponse({"error": "template not found or not custom"}, status_code=404)
    return JSONResponse({"ok": True, "template_id": template_id})


def _auto_cast(roles: list[str], online_agents: list[str], started_by: str) -> dict:
    """Auto-assign roles to available agents. Returns empty dict if not enough agents."""
    cast = {}
    available = list(online_agents)

    for role in roles:
        if not available:
            # Reuse agents if we run out (one agent, multiple roles)
            available = list(online_agents)
        if not available:
            return {}
        agent = available.pop(0)
        cast[role] = agent

    return cast


# --- Version check (GitHub release notifier) ---

_version_cache: dict = {"data": None, "fetched_at": 0.0}
_VERSION_CACHE_TTL = 1800  # 30 minutes


def _read_local_version() -> str:
    """Read version from VERSION file in project root."""
    vfile = Path(__file__).resolve().parents[1] / "VERSION"
    try:
        return vfile.read_text().strip()
    except Exception:
        return ""


def _detect_install_kind() -> str:
    """Detect how this copy was installed: official_git, fork, or unknown."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parents[1],
        )
        url = result.stdout.strip().lower()
        if "prophetto1/pdo" in url:
            return "official_git"
        elif url:
            return "fork"
    except Exception:
        pass
    return "unknown"


def _fetch_latest_release() -> dict | None:
    """Fetch latest release from GitHub API, with 30-min cache."""
    import time
    import urllib.request

    now = time.time()
    if _version_cache["data"] and (now - _version_cache["fetched_at"]) < _VERSION_CACHE_TTL:
        return _version_cache["data"]

    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/prophetto1/pdo/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "pdo"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            result = {
                "tag": data.get("tag_name", ""),
                "url": data.get("html_url", ""),
            }
            _version_cache["data"] = result
            _version_cache["fetched_at"] = now
            return result
    except Exception:
        return _version_cache.get("data")


def _compare_versions(current: str, latest_tag: str) -> str:
    """Compare version strings. Returns 'behind', 'current', or 'unknown'."""
    # Strip leading 'v' from tag
    latest = latest_tag.lstrip("v")
    if not current or not latest:
        return "unknown"
    try:
        from packaging.version import Version

        if Version(current) < Version(latest):
            return "behind"
        return "current"
    except Exception:
        return "unknown"


async def version_check():
    """Check for newer releases on GitHub."""
    current = _read_local_version()
    loop = asyncio.get_event_loop()
    release = await loop.run_in_executor(None, _fetch_latest_release)

    if not release or not release.get("tag"):
        return JSONResponse({"current": current, "latest": "", "state": "unknown", "url": ""})

    latest_tag = release["tag"]
    install_kind = _detect_install_kind()
    comparison = _compare_versions(current, latest_tag)

    if comparison == "behind":
        if install_kind == "official_git":
            state = "update_available"
        elif install_kind == "fork":
            state = "upstream_update"
        else:
            state = "unknown"
    elif comparison == "current":
        state = "current"
    else:
        state = "unknown"

    return JSONResponse(
        {
            "current": current,
            "latest": latest_tag,
            "state": state,
            "url": release.get("url", ""),
        }
    )


async def serve_upload(filename: str):
    try:
        loaded = _object_store().get_upload(filename)
    except ObjectStorageConfigError as exc:
        return _object_storage_error_response(exc)
    if loaded:
        ext = Path(str(filename)).suffix.lower()
        media = UPLOAD_CONTENT_TYPES.get(ext) or (
            loaded.content_type
            if str(loaded.content_type or "").startswith("image/")
            else "application/octet-stream"
        )
        return Response(
            content=loaded.content,
            media_type=media,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'inline; filename="{Path(str(filename)).name}"',
            },
        )
    return JSONResponse({"error": "not found"}, status_code=404)


def _include_main_route_modules() -> None:
    from app import websocket as websocket_routes
    from app.routes import (
        agents as agent_routes,
        archive as archive_routes,
        hats as hat_routes,
        jobs as job_routes,
        model_providers as model_provider_routes,
        locked as locked_routes,
        messages as message_routes,
        pins as pins_routes,
        right_rail as right_rail_routes,
        roles as role_routes,
        rules as rule_routes,
        schedules as schedule_routes,
        sessions as session_routes,
        status as status_routes,
        workspace as workspace_routes,
    )

    current_module = sys.modules[__name__]
    route_modules = (
        websocket_routes,
        archive_routes,
        message_routes,
        status_routes,
        hat_routes,
        schedule_routes,
        job_routes,
        model_provider_routes,
        right_rail_routes,
        locked_routes,
        pins_routes,
        role_routes,
        rule_routes,
        agent_routes,
        session_routes,
        workspace_routes,
    )
    include_route_modules(app, current_module, route_modules)


_include_main_route_modules()
configure_observability(app, get_app_settings())
