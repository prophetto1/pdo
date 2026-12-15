"""One classified lifecycle for every operator-selected PDO project folder."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy.exc import SQLAlchemyError

from app.local_directory_identity import (
    LocalDirectoryIdentityError,
    lock_directory_object,
)
from app.pdo_repository import (
    PdoRepositoryError,
    discover_agent_bundles,
    ensure_pdo_repository,
    inspect_pdo_repository,
    read_pdo_repository_identity,
    retarget_pdo_repository_identity,
    validate_pdo_repository_retargetable,
)
from app.agent_harnesses import SERVER_OWNED_AGENT_HARNESS_IDS
from app.provider_resolution import ProviderResolutionError, resolve_persisted_agent_llm
from app.stores.repository_catalog_db import (
    ProjectFolderLifecycleClaimBusyError,
    ProjectRepositoryConflictError,
)


FolderLifecycleOperation = Literal[
    "create",
    "open",
    "reconnect",
    "initialize",
    "repair",
    "adopt",
    "blocked",
]
FolderLifecycleResultOperation = Literal[
    "created",
    "opened",
    "reconnected",
    "initialized",
    "repaired",
    "adopted",
]

_REPAIRABLE_PDO_ERRORS = {
    "pdo_fleet_out_of_sync",
    "pdo_fleet_manifest_missing",
}

PROJECT_CREATE_COMMAND_ENDPOINT = (
    "POST /api/o/{organization_public_id}/projects@folder-lifecycle-v1"
)
PROJECT_INITIALIZE_COMMAND_ENDPOINT = (
    "POST /api/o/{organization_public_id}/projects/"
    "{project_public_id}/initialize@folder-lifecycle-v1"
)
PROJECT_REPOSITORY_CONVERSATION_COMMAND_ENDPOINT = (
    "POST /api/o/{organization_public_id}/projects/{project_public_id}/"
    "local-repositories/{repository_id}/conversations@folder-lifecycle-v1"
)
LEGACY_REPOSITORY_CONVERSATION_COMMAND_ENDPOINT = (
    "POST /api/local-runtime/local-repositories/{repository_id}/"
    "conversations@open-only-v1"
)


class ProjectLifecycleError(RuntimeError):
    def __init__(self, code: str, detail: str, *, status_code: int = 409):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status_code = status_code


def _path_key(value: str | None) -> str | None:
    if not value:
        return None
    return os.path.normcase(os.path.normpath(value))


def _plan_token(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _project_summary(project: dict[str, Any] | None) -> dict[str, Any] | None:
    if project is None:
        return None
    return {
        "project_id": str(project["project_public_id"]),
        "name": str(project["name"]),
        "status": str(project["status"]),
    }


class ProjectFolderLifecyclePlanner:
    """Classify a folder using read-only filesystem and database inspection."""

    def __init__(self, *, identity_store: Any, repository_store: Any):
        self._identity_store = identity_store
        self._repository_store = repository_store

    def _blocked(
        self,
        *,
        local_state: dict[str, Any],
        pdo_status: str,
        pdo_error_code: str | None,
        identity: tuple[str, str] | None,
        project: dict[str, Any] | None,
        binding_state: dict[str, Any] | None,
        restore_access: bool,
        reason_code: str,
        message: str,
    ) -> dict[str, Any]:
        return self._finish_plan(
            operation="blocked",
            allowed=False,
            local_state=local_state,
            pdo_status=pdo_status,
            pdo_error_code=pdo_error_code,
            identity=identity,
            project=project,
            binding_state=binding_state,
            restore_access=restore_access,
            reason_code=reason_code,
            message=message,
        )

    def _finish_plan(
        self,
        *,
        operation: FolderLifecycleOperation,
        allowed: bool,
        local_state: dict[str, Any],
        pdo_status: str,
        pdo_error_code: str | None,
        identity: tuple[str, str] | None,
        project: dict[str, Any] | None,
        binding_state: dict[str, Any] | None,
        restore_access: bool,
        reason_code: str | None,
        message: str,
    ) -> dict[str, Any]:
        selected_path = str(local_state["path"])
        previous_path = (
            str(binding_state.get("bound_path"))
            if binding_state is not None and binding_state.get("bound_path")
            else None
        )
        project_public_id = (
            str(project["project_public_id"]) if project is not None else None
        )
        token_payload = {
            "schema_version": 1,
            "authority_scope": local_state.get("_token_scope"),
            "operation": operation,
            "allowed": allowed,
            "selected_path": _path_key(selected_path),
            "root_fingerprint": local_state.get("root_fingerprint"),
            "root_object_identity": local_state.get("root_object_identity"),
            "selected_repository_id": local_state.get("repository_id"),
            "selected_bound_project_id": local_state.get("bound_project_id"),
            "project_internal_id": project.get("id") if project is not None else None,
            "project_public_id": project_public_id,
            "binding_repository_id": (
                binding_state.get("repository_id") if binding_state is not None else None
            ),
            "binding_path": _path_key(previous_path),
            "binding_available": (
                bool(binding_state.get("available")) if binding_state is not None else None
            ),
            "pdo_status": pdo_status,
            "pdo_error_code": pdo_error_code,
            "pdo_identity": list(identity) if identity is not None else None,
            "restore_access": restore_access,
            "reason_code": reason_code,
            "lifecycle_claim": {
                "id": local_state.get("claim_id"),
                "project_id": local_state.get("claim_project_id"),
                "repository_id": local_state.get("claim_repository_id"),
                "user_id": local_state.get("claim_user_id"),
                "operation": local_state.get("claim_operation"),
                "command_endpoint": local_state.get("claim_command_endpoint"),
                "root_object_identity": local_state.get(
                    "claim_root_object_identity"
                ),
                "source_identity": local_state.get("claim_source_identity"),
                "state": local_state.get("claim_state"),
                "attempt_version": local_state.get("claim_attempt_version"),
                "lease_active": local_state.get("claim_lease_active"),
            },
        }
        return {
            "schema_version": 1,
            "operation": operation,
            "allowed": allowed,
            "restore_access": restore_access,
            "reason_code": reason_code,
            "message": message,
            "project": _project_summary(project),
            "selected_path": selected_path,
            "previous_path": previous_path,
            "root_object_identity": local_state.get("root_object_identity"),
            "claim_id": local_state.get("claim_id"),
            "claim_attempt_version": local_state.get("claim_attempt_version"),
            "pdo": {
                "status": pdo_status,
                "error_code": pdo_error_code,
                "organization_public_id": identity[0] if identity is not None else None,
                "project_public_id": identity[1] if identity is not None else None,
            },
            "plan_token": _plan_token(token_payload),
        }

    def plan(
        self,
        *,
        organization_id: str,
        organization_public_id: str,
        user_id: str,
        local_path: str,
        expected_project_public_id: str | None = None,
        command_endpoint: str = PROJECT_CREATE_COMMAND_ENDPOINT,
    ) -> dict[str, Any]:
        try:
            local_state = dict(
                self._repository_store.inspect_local_repository_lifecycle(
                organization_id,
                local_path,
                )
            )
        except ValueError as exc:
            raise ProjectLifecycleError(
                "project_folder_unavailable",
                str(exc),
                status_code=400,
            ) from exc

        local_state["_token_scope"] = {
            "organization_id": str(organization_id),
            "organization_public_id": str(organization_public_id),
            "executing_user_id": str(user_id),
            "expected_project_public_id": (
                str(expected_project_public_id)
                if expected_project_public_id is not None
                else None
            ),
            "command_endpoint": str(command_endpoint),
        }

        selected_path = str(local_state["path"])
        inspection = inspect_pdo_repository(selected_path)
        identity = None
        identity_error: PdoRepositoryError | None = None
        try:
            identity = read_pdo_repository_identity(selected_path)
        except PdoRepositoryError as exc:
            identity_error = exc

        expected_project = None
        if expected_project_public_id:
            expected_project = self._identity_store.get_project_by_public_id(
                organization_id=organization_id,
                project_public_id=expected_project_public_id,
            )
            if expected_project is None:
                raise ProjectLifecycleError(
                    "expected_project_not_found",
                    "The expected project no longer exists.",
                    status_code=404,
                )

        bound_project = None
        if local_state.get("bound_project_id"):
            bound_project = self._identity_store.get_project(
                organization_id=organization_id,
                project_id=local_state["bound_project_id"],
            )

        identity_project = None
        if identity is not None and identity[0] == organization_public_id:
            identity_project = self._identity_store.get_project_by_public_id(
                organization_id=organization_id,
                project_public_id=identity[1],
            )

        claim_project = None
        if local_state.get("claim_project_id"):
            claim_project = self._identity_store.get_project(
                organization_id=organization_id,
                project_id=local_state["claim_project_id"],
            )

        project = expected_project or bound_project or identity_project or claim_project
        binding_state = (
            self._repository_store.list_project_repository_states(organization_id).get(
                str(project["id"])
            )
            if project is not None
            else None
        )
        membership = (
            self._identity_store.get_project_membership(
                organization_id=organization_id,
                project_id=project["id"],
                user_id=user_id,
            )
            if project is not None
            else None
        )
        restore_access = bool(
            project is not None
            and (membership is None or membership.get("status") != "active")
        )

        def blocked(reason_code: str, message: str) -> dict[str, Any]:
            return self._blocked(
                local_state=local_state,
                pdo_status=inspection.status,
                pdo_error_code=(
                    identity_error.code if identity_error is not None else inspection.error_code
                ),
                identity=identity,
                project=project,
                binding_state=binding_state,
                restore_access=restore_access,
                reason_code=reason_code,
                message=message,
            )

        if local_state.get("claim_id"):
            if claim_project is None:
                return blocked(
                    "project_folder_claim_invalid",
                    "The pending project folder claim no longer has an active project.",
                )
            if local_state.get("claim_user_id") != str(user_id):
                return blocked(
                    "project_folder_claim_owned_by_another_user",
                    "Another operator owns the pending project folder operation.",
                )
            if local_state.get("claim_command_endpoint") != str(command_endpoint):
                return blocked(
                    "project_folder_claim_command_changed",
                    "The pending folder claim belongs to a different command entrypoint.",
                )
            if local_state.get("claim_root_object_identity") != local_state.get(
                "root_object_identity"
            ):
                return blocked(
                    "project_folder_object_changed",
                    "The selected folder object changed after the project claim was created.",
                )
            if local_state.get("claim_lease_active"):
                return blocked(
                    "project_folder_operation_in_progress",
                    "Another execution is currently completing this project folder operation.",
                )
            if (
                expected_project is not None
                and expected_project["id"] != claim_project["id"]
            ):
                return blocked(
                    "project_folder_claim_project_mismatch",
                    "The pending folder claim belongs to a different project.",
                )

        if identity is not None and identity[0] != organization_public_id:
            return blocked(
                "pdo_organization_mismatch",
                "The selected folder belongs to a different PDO organization.",
            )
        if (
            expected_project is not None
            and bound_project is not None
            and bound_project["id"] != expected_project["id"]
        ):
            return blocked(
                "repository_owned_by_another_project",
                "The selected folder is already bound to another project.",
            )
        if (
            expected_project is not None
            and identity is not None
            and identity[1] != expected_project["project_public_id"]
        ):
            return blocked(
                "pdo_project_binding_mismatch",
                "The selected folder belongs to a different PDO project.",
            )
        if (
            bound_project is not None
            and identity_project is not None
            and bound_project["id"] != identity_project["id"]
        ):
            return blocked(
                "repository_identity_conflict",
                "The repository binding and .pdo identity disagree.",
            )

        if project is None:
            if identity is not None:
                try:
                    validate_pdo_repository_retargetable(selected_path)
                except PdoRepositoryError as exc:
                    return blocked(exc.code, exc.detail)
                return self._finish_plan(
                    operation="adopt",
                    allowed=True,
                    local_state=local_state,
                    pdo_status=inspection.status,
                    pdo_error_code=inspection.error_code,
                    identity=identity,
                    project=None,
                    binding_state=None,
                    restore_access=False,
                    reason_code=None,
                    message=(
                        "This empty PDO scaffold references a project that no longer exists. "
                        "It can be adopted without replacing durable project state."
                    ),
                )
            if inspection.status == "invalid":
                return blocked(
                    identity_error.code if identity_error is not None else (
                        inspection.error_code or "pdo_repository_invalid"
                    ),
                    identity_error.detail if identity_error is not None else (
                        "The selected folder contains an invalid PDO control plane."
                    ),
                )
            return self._finish_plan(
                operation="create",
                allowed=True,
                local_state=local_state,
                pdo_status=inspection.status,
                pdo_error_code=inspection.error_code,
                identity=None,
                project=None,
                binding_state=None,
                restore_access=False,
                reason_code=None,
                message="Create a new project in this local folder.",
            )

        claim_source_identity = (
            tuple(local_state["claim_source_identity"])
            if local_state.get("claim_source_identity") is not None
            else None
        )
        if local_state.get("claim_operation") == "adopt":
            expected_target_identity = (
                organization_public_id,
                str(project["project_public_id"]),
            )
            if identity == claim_source_identity:
                try:
                    validate_pdo_repository_retargetable(selected_path)
                except PdoRepositoryError as exc:
                    return blocked(exc.code, exc.detail)
                return self._finish_plan(
                    operation="adopt",
                    allowed=True,
                    local_state=local_state,
                    pdo_status=inspection.status,
                    pdo_error_code=inspection.error_code,
                    identity=identity,
                    project=project,
                    binding_state=binding_state,
                    restore_access=False,
                    reason_code=None,
                    message=(
                        "Resume the reviewed empty-scaffold adoption for this project."
                    ),
                )
            if identity != expected_target_identity:
                return blocked(
                    "project_folder_claim_identity_changed",
                    "The folder identity changed after its adoption claim was created.",
                )

        expected_identity = (
            organization_public_id,
            str(project["project_public_id"]),
        )
        if identity is not None and identity != expected_identity:
            return blocked(
                "pdo_project_binding_mismatch",
                "The selected folder belongs to a different PDO project.",
            )

        selected_repository_id = local_state.get("repository_id")
        exact_binding = bool(
            binding_state is not None
            and (
                (
                    selected_repository_id
                    and selected_repository_id == binding_state.get("repository_id")
                )
                or _path_key(selected_path) == _path_key(binding_state.get("bound_path"))
            )
        )
        if binding_state is not None and not exact_binding:
            if binding_state.get("available"):
                return blocked(
                    "project_repository_copy_conflict",
                    "This project is already available from its current folder. Open that folder instead of reconnecting a copy.",
                )
            if identity != expected_identity:
                return blocked(
                    "pdo_recovery_identity_required",
                    "Select the existing folder for this project. Its matching .pdo identity is required.",
                )
            return self._finish_plan(
                operation="reconnect",
                allowed=True,
                local_state=local_state,
                pdo_status=inspection.status,
                pdo_error_code=inspection.error_code,
                identity=identity,
                project=project,
                binding_state=binding_state,
                restore_access=restore_access,
                reason_code=None,
                message=(
                    "The selected .pdo identity matches this project. Reconnecting will "
                    "preserve its repository, rooms, attachments, agents, and activity."
                ),
            )

        if inspection.status == "ready":
            operation: FolderLifecycleOperation = "open" if exact_binding else "initialize"
            message = (
                "Open this existing project from its verified local folder."
                if operation == "open"
                else "Attach this verified PDO folder and initialize the project room."
            )
        elif inspection.status == "uninitialized":
            operation = "initialize"
            message = "Initialize this local folder for the existing project and open it."
        elif (
            identity == expected_identity
            and inspection.error_code in _REPAIRABLE_PDO_ERRORS
        ):
            operation = "repair"
            message = "Repair only the derived PDO index for this project and open it."
        else:
            return blocked(
                identity_error.code if identity_error is not None else (
                    inspection.error_code or "pdo_repository_invalid"
                ),
                identity_error.detail if identity_error is not None else (
                    "The selected folder contains PDO state that cannot be repaired automatically."
                ),
            )

        return self._finish_plan(
            operation=operation,
            allowed=True,
            local_state=local_state,
            pdo_status=inspection.status,
            pdo_error_code=inspection.error_code,
            identity=identity,
            project=project,
            binding_state=binding_state,
            restore_access=restore_access,
            reason_code=None,
            message=message,
        )


class ProjectFolderLifecycleService:
    """Recompute and execute exactly one classified folder lifecycle command."""

    def __init__(
        self,
        *,
        identity_store: Any,
        repository_store: Any,
        reconcile_agents: Callable[..., None],
    ):
        self._identity_store = identity_store
        self._repository_store = repository_store
        self._reconcile_agents = reconcile_agents
        self._planner = ProjectFolderLifecyclePlanner(
            identity_store=identity_store,
            repository_store=repository_store,
        )

    def plan(self, **kwargs: Any) -> dict[str, Any]:
        return self._planner.plan(**kwargs)

    def execute(
        self,
        *,
        organization_id: str,
        organization_public_id: str,
        user_id: str,
        local_path: str,
        name: str,
        description: str,
        goals: str,
        expected_operation: str,
        plan_token: str,
        expected_project_public_id: str | None = None,
        command_endpoint: str = PROJECT_CREATE_COMMAND_ENDPOINT,
    ) -> dict[str, Any]:
        plan = self._planner.plan(
            organization_id=organization_id,
            organization_public_id=organization_public_id,
            user_id=user_id,
            local_path=local_path,
            expected_project_public_id=expected_project_public_id,
            command_endpoint=command_endpoint,
        )
        if not plan["allowed"]:
            raise ProjectLifecycleError(
                str(plan["reason_code"] or "project_folder_blocked"),
                str(plan["message"]),
            )
        if expected_operation != plan["operation"]:
            raise ProjectLifecycleError(
                "project_folder_plan_changed",
                "The project folder state changed after review. Review it again before continuing.",
            )
        if plan_token != plan["plan_token"]:
            raise ProjectLifecycleError(
                "project_folder_plan_changed",
                "The project folder state changed after review. Review it again before continuing.",
            )

        operation = str(plan["operation"])
        project = None
        if plan["project"] is not None:
            project = self._identity_store.get_project_by_public_id(
                organization_id=organization_id,
                project_public_id=plan["project"]["project_id"],
            )
        repository = None
        claim_id = plan.get("claim_id")
        claim_lease = None
        conversation = None
        pdo = None
        try:
            if project is None:
                source_pdo_identity = (
                    (
                        str(plan["pdo"]["organization_public_id"]),
                        str(plan["pdo"]["project_public_id"]),
                    )
                    if plan["pdo"]["organization_public_id"] is not None
                    and plan["pdo"]["project_public_id"] is not None
                    else None
                )
                claim = self._repository_store.create_or_resume_project_lifecycle_claim(
                    organization_id=organization_id,
                    user_id=user_id,
                    repository_path=plan["selected_path"],
                    expected_root_object_identity=plan["root_object_identity"],
                    operation=operation,
                    command_endpoint=command_endpoint,
                    source_pdo_identity=source_pdo_identity,
                    name=name,
                    description=description,
                    goals=goals,
                )
                claim_id = claim["claim_id"]
                repository = claim["repository"]
                project = self._identity_store.get_project(
                    organization_id=organization_id,
                    project_id=claim["project_id"],
                )
                if project is None:
                    raise ProjectRepositoryConflictError(
                        "durable lifecycle claim project is unavailable"
                    )
            else:
                repository = self._repository_store.register_local_repository(
                    organization_id,
                    user_id,
                    plan["selected_path"],
                    expected_root_object_identity=plan["root_object_identity"],
                )

            if repository is None or project is None:
                raise ProjectRepositoryConflictError(
                    "project folder lifecycle authority is incomplete"
                )
            if claim_id is not None:
                claim_lease = self._repository_store.lease_project_lifecycle_claim(
                    organization_id=organization_id,
                    user_id=user_id,
                    claim_public_id=claim_id,
                    project_id=project["id"],
                    repository_public_id=repository["id"],
                    command_endpoint=command_endpoint,
                    root_object_identity=plan["root_object_identity"],
                )

            with lock_directory_object(
                repository["path"],
                expected_identity=plan["root_object_identity"],
            ) as directory_guard:
                if claim_lease is not None:
                    if claim_lease["operation"] == "adopt":
                        retarget_pdo_repository_identity(
                            repository["path"],
                            organization_public_id=organization_public_id,
                            project_public_id=project["project_public_id"],
                            expected_current_identity=claim_lease[
                                "source_pdo_identity"
                            ],
                            expected_root_object_identity=plan[
                                "root_object_identity"
                            ],
                        )
                    ensure_pdo_repository(
                        repository["path"],
                        organization_public_id=organization_public_id,
                        project_public_id=project["project_public_id"],
                        repair_derived_state=True,
                    )
                    directory_guard.verify()

                conversation = self._repository_store.create_repository_conversation(
                    identity_store=self._identity_store,
                    organization_id=organization_id,
                    organization_public_id=organization_public_id,
                    user_id=user_id,
                    repository_public_id=repository["id"],
                    project_id=project["id"],
                    project_public_id=project["project_public_id"],
                    reuse_existing=True,
                    initialize_repository=claim_lease is None,
                    recover_unavailable=operation == "reconnect",
                    restore_project_membership=bool(plan["restore_access"]),
                    expected_root_object_identity=plan["root_object_identity"],
                    lifecycle_claim_public_id=(
                        claim_lease["claim_id"]
                        if claim_lease is not None
                        else None
                    ),
                    lifecycle_claim_lease_id=(
                        claim_lease["lease_id"]
                        if claim_lease is not None
                        else None
                    ),
                )
                directory_guard.verify()
                pdo = inspect_pdo_repository(repository["path"])
                if pdo.status != "ready":
                    raise PdoRepositoryError(
                        pdo.error_code or "pdo_repository_not_ready",
                        "The project PDO control plane was not ready after the lifecycle command.",
                    )
                try:
                    self._reconcile_agents(
                        organization_id=organization_id,
                        organization_public_id=organization_public_id,
                        project_id=project["id"],
                        project_public_id=project["project_public_id"],
                        user_id=user_id,
                        repository_root=repository["path"],
                    )
                except SQLAlchemyError as exc:
                    raise ProjectLifecycleError(
                        "project_index_commit_failed",
                        "The project and selected folder are attached. PDO could not finish "
                        "loading the folder's agents. The refreshed Open project action reuses "
                        "the existing project and will not create a duplicate.",
                        status_code=503,
                    ) from exc
                directory_guard.verify()
        except BaseException as exc:
            if claim_lease is not None:
                try:
                    self._repository_store.mark_project_lifecycle_claim_failed(
                        organization_id=organization_id,
                        claim_public_id=claim_lease["claim_id"],
                        lease_id=claim_lease["lease_id"],
                        error_code=str(
                            getattr(exc, "code", type(exc).__name__)
                        ),
                    )
                except Exception:
                    pass
            if isinstance(exc, ProjectFolderLifecycleClaimBusyError):
                raise ProjectLifecycleError(
                    "project_folder_operation_in_progress",
                    "Another execution is currently completing this project folder operation.",
                ) from exc
            if isinstance(exc, LocalDirectoryIdentityError):
                raise ProjectLifecycleError(
                    "project_folder_object_changed",
                    str(exc),
                ) from exc
            if isinstance(exc, ProjectRepositoryConflictError):
                raise ProjectLifecycleError(
                    "project_repository_conflict",
                    "The project folder binding changed while this operation was running. Review the folder again.",
                ) from exc
            raise

        result_operation: FolderLifecycleResultOperation = {
            "create": "created",
            "open": "opened",
            "reconnect": "reconnected",
            "initialize": "initialized",
            "repair": "repaired",
            "adopt": "adopted",
        }[operation]
        return {
            "operation": result_operation,
            "access_restored": bool(plan["restore_access"]),
            "project": project,
            "repository": repository,
            "conversation": conversation,
            "pdo": pdo,
            "repository_continuity": {
                "preserved": operation == "reconnect",
                "previous_path": plan["previous_path"],
                "current_path": repository["path"],
            },
        }


def reconcile_project_repository_agents(
    *,
    agent_store: Any,
    provider_connection_resolver: Any,
    organization_id: str,
    organization_public_id: str,
    project_id: str,
    project_public_id: str,
    user_id: str,
    repository_root: str,
) -> None:
    """Apply one provider-aware reconciliation contract for every lifecycle route."""

    bundles = discover_agent_bundles(
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        repair_index=True,
    )
    for bundle in bundles:
        if (
            str(bundle.manifest.get("harness_id") or "")
            not in SERVER_OWNED_AGENT_HARNESS_IDS
        ):
            continue
        if provider_connection_resolver is None:
            raise PdoRepositoryError(
                "provider.resolver_unavailable",
                "The provider resolver is unavailable for repository reconciliation.",
            )
        try:
            resolve_persisted_agent_llm(
                provider_connection_resolver,
                organization_id=organization_id,
                user_id=user_id,
                project_id=project_id,
                manifest=bundle.manifest,
                purpose="agent.reconcile",
            )
        except ProviderResolutionError as exc:
            raise PdoRepositoryError(
                exc.code,
                "A persisted provider target is no longer eligible for this project.",
            ) from exc
    agent_store.reconcile_repository_agents(
        organization_id=organization_id,
        project_id=project_id,
        bundles=bundles,
        created_by_user_id=user_id,
    )


__all__ = [
    "FolderLifecycleOperation",
    "FolderLifecycleResultOperation",
    "ProjectFolderLifecyclePlanner",
    "ProjectFolderLifecycleService",
    "ProjectLifecycleError",
    "reconcile_project_repository_agents",
]
