"""Repository-local PDO control-plane initialization and agent persistence.

PostgreSQL owns tenancy, authorization, bindings, and platform lifecycle state.
The attached repository's ``.pdo`` directory owns repository-local agent
configuration, instructions, private memory, and operational resources.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import secrets
import sqlite3
import stat
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from app.agent_capabilities import resolve_agent_runtime, validate_persisted_agent_runtime
from app.agent_harnesses import agent_harness_runtime
from app.agent_identity.home import _ensure_personal_db
from app.local_directory_identity import (
    LocalDirectoryIdentityError,
    directory_object_identity,
)
from app.schemas.pdo_repository import (
    PdoAgentManifestV1,
    PdoFleetManifestV1,
    PdoRepositoryManifestV1,
)

PDO_DIRECTORY_NAME = ".pdo"
REPOSITORY_MANIFEST_NAME = "manifest.json"
FLEET_MANIFEST_NAME = "fleet.json"
ADAPTER_NAME = "Invoke-PdoAgent.ps1"
REPOSITORY_SCHEMA_VERSION = 1
AGENT_SCHEMA_VERSION = 1
FLEET_SCHEMA_VERSION = 1
PDO_PROJECT_DIRECTORIES = (
    "agents",
    "sessions",
    "customizations",
)
_LAZY_PROJECT_DIRECTORIES = frozenset({"agents", "sessions", "customizations"})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_SAFE_AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,79}$")
_SAFE_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_SAFE_PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{0,119}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_JSON_BYTES = 1_048_576
_ROOT_LOCKS: dict[str, threading.RLock] = {}
_ROOT_LOCKS_GUARD = threading.Lock()
_PDO_IGNORE_BODY = (
    b"agents/*/memory.db\n"
    b"agents/*/memory.db-*\n"
    b"agents/*/backups/\n"
    b"sessions/\n"
    b".control/\n"
    b"*.tmp\n"
    b"*.lock\n"
)


class PdoRepositoryError(RuntimeError):
    """Typed, non-secret failure while reading or writing repository PDO state."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class PdoAgentBundle:
    agent_id: str
    name: str
    manifest_path: Path
    instructions_path: Path
    memory_db_path: Path
    manifest: dict[str, Any]


@dataclass(frozen=True)
class PdoRepositoryState:
    repository_root: Path
    pdo_root: Path
    manifest: dict[str, Any]
    agents: tuple[PdoAgentBundle, ...]
    created: bool


@dataclass(frozen=True)
class PdoRepositoryInspection:
    status: Literal["uninitialized", "ready", "invalid"]
    agent_count: int = 0
    error_code: str | None = None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _root_lock(repository_root: Path) -> threading.RLock:
    key = os.path.normcase(str(repository_root))
    with _ROOT_LOCKS_GUARD:
        lock = _ROOT_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ROOT_LOCKS[key] = lock
        return lock


def _resolve_repository_root(repository_root: str | Path) -> Path:
    try:
        root = Path(repository_root).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise PdoRepositoryError(
            "pdo_repository_unavailable",
            "The attached repository root is unavailable.",
        ) from exc
    if not root.is_dir():
        raise PdoRepositoryError(
            "pdo_repository_unavailable",
            "The attached repository root is not a directory.",
        )
    return root


def _is_link_or_junction(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PdoRepositoryError("pdo_path_unsafe", f"{path.name} is unsafe.") from exc
    if stat.S_ISLNK(metadata.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag and int(getattr(metadata, "st_file_attributes", 0)) & reparse_flag:
        return True
    is_junction = getattr(path, "is_junction", None)
    try:
        return bool(callable(is_junction) and is_junction())
    except OSError as exc:
        raise PdoRepositoryError("pdo_path_unsafe", f"{path.name} is unsafe.") from exc


def _assert_local_directory(path: Path, *, label: str) -> None:
    if _is_link_or_junction(path) or (path.exists() and not path.is_dir()):
        raise PdoRepositoryError(
            "pdo_path_unsafe",
            f"{label} must be a real directory inside the attached repository.",
        )


def _assert_within(parent: Path, candidate: Path, *, label: str) -> Path:
    try:
        resolved_parent = parent.resolve(strict=True)
        resolved_candidate = candidate.resolve(strict=False)
        common = Path(os.path.commonpath((str(resolved_parent), str(resolved_candidate))))
    except (OSError, RuntimeError, ValueError) as exc:
        raise PdoRepositoryError("pdo_path_unsafe", f"{label} is not a safe path.") from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(resolved_parent)):
        raise PdoRepositoryError(
            "pdo_path_unsafe",
            f"{label} escapes the attached repository.",
        )
    return resolved_candidate


def _read_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        if _is_link_or_junction(path):
            raise PdoRepositoryError("pdo_path_unsafe", f"{label} is unsafe.")
        if not path.is_file() or path.stat().st_size <= 0:
            raise PdoRepositoryError("pdo_manifest_invalid", f"{label} is missing.")
        if path.stat().st_size > _MAX_JSON_BYTES:
            raise PdoRepositoryError("pdo_manifest_invalid", f"{label} is too large.")
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except PdoRepositoryError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PdoRepositoryError("pdo_manifest_invalid", f"{label} is invalid.") from exc
    if not isinstance(payload, dict):
        raise PdoRepositoryError("pdo_manifest_invalid", f"{label} must be a JSON object.")
    return payload


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode(
        "utf-8"
    )


def agent_manifest_bytes(bundle: PdoAgentBundle) -> bytes:
    """Return the exact validated manifest bytes used by the DB index."""
    try:
        return bundle.manifest_path.read_bytes()
    except OSError as exc:
        raise PdoRepositoryError(
            "pdo_agent_state_invalid",
            "The agent manifest is unavailable for indexing.",
        ) from exc


def agent_manifest_sha256(bundle: PdoAgentBundle) -> str:
    """Return the digest of the validated manifest bytes used by the DB index."""

    return hashlib.sha256(agent_manifest_bytes(bundle)).hexdigest()


def _create_file(path: Path, body: bytes) -> None:
    try:
        with path.open("xb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise PdoRepositoryError(
            "pdo_write_conflict",
            f"PDO state already exists at {path.name}.",
        ) from exc
    except OSError as exc:
        raise PdoRepositoryError(
            "pdo_write_failed",
            f"PDO could not create {path.name}.",
        ) from exc


def _replace_json(path: Path, payload: dict[str, Any]) -> None:
    _replace_bytes(path, _json_bytes(payload))


def _replace_bytes(path: Path, body: bytes) -> None:
    temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        _create_file(temp, body)
        os.replace(temp, path)
    except PdoRepositoryError:
        raise
    except OSError as exc:
        raise PdoRepositoryError(
            "pdo_write_failed",
            f"PDO could not update {path.name}.",
        ) from exc
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def _validate_repository_manifest(
    payload: dict[str, Any],
    *,
    organization_public_id: str,
    project_public_id: str,
) -> None:
    try:
        PdoRepositoryManifestV1.model_validate(payload)
    except ValidationError as exc:
        raise PdoRepositoryError(
            "pdo_manifest_invalid",
            "The repository PDO manifest is incompatible.",
        ) from exc
    required = {
        "schema_version": REPOSITORY_SCHEMA_VERSION,
        "kind": "pdo.repository",
        "organization_public_id": organization_public_id,
        "project_public_id": project_public_id,
    }
    for key, expected in required.items():
        if payload.get(key) != expected:
            code = (
                "pdo_project_binding_mismatch"
                if key in {"organization_public_id", "project_public_id"}
                else "pdo_manifest_invalid"
            )
            raise PdoRepositoryError(code, "The repository PDO manifest is incompatible.")
    repository_id = str(payload.get("repository_id") or "")
    if not _SAFE_ID_RE.fullmatch(repository_id):
        raise PdoRepositoryError(
            "pdo_manifest_invalid",
            "The repository PDO manifest has an invalid repository ID.",
        )


def _validate_agent_manifest(
    payload: dict[str, Any],
    *,
    expected_agent_id: str,
    organization_public_id: str,
    project_public_id: str,
) -> dict[str, Any]:
    try:
        validated = PdoAgentManifestV1.model_validate(payload)
    except ValidationError as exc:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "An agent manifest is incompatible.",
        ) from exc
    if payload.get("schema_version") != AGENT_SCHEMA_VERSION or payload.get("kind") != "pdo.agent":
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent manifest is incompatible.")
    if payload.get("agent_id") != expected_agent_id:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid", "An agent manifest ID does not match its directory."
        )
    if (
        payload.get("organization_public_id") != organization_public_id
        or payload.get("project_public_id") != project_public_id
    ):
        raise PdoRepositoryError(
            "pdo_agent_scope_mismatch",
            "An agent manifest does not match the attached project.",
        )
    name = str(payload.get("name") or "")
    if not _SAFE_AGENT_NAME_RE.fullmatch(name):
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent manifest name is invalid.")
    role = str(payload.get("role") or "").strip().casefold()
    if role not in {"worker", "manager", "principal"}:
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent manifest role is invalid.")
    agent_type = str(payload.get("agent_type") or "").strip().casefold()
    if not _SAFE_AGENT_NAME_RE.fullmatch(agent_type):
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent manifest type is invalid.")
    if (
        not str(payload.get("provider") or "").strip()
        or not str(payload.get("model") or "").strip()
    ):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "An agent manifest provider or model is invalid.",
        )
    if not _SAFE_PROFILE_ID_RE.fullmatch(validated.connection_id):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "An agent connection identity is invalid.",
        )
    if not _SAFE_PROFILE_ID_RE.fullmatch(validated.harness_id):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "An agent harness identity is invalid.",
        )
    harness = payload.get("harness")
    if not isinstance(harness, dict):
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent harness is invalid.")
    if not all(
        isinstance(harness.get(key), str) and str(harness.get(key)).strip()
        for key in ("cli_base", "launch_profile_id", "transport")
    ):
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent harness is incomplete.")
    if str(harness.get("transport")).strip().casefold() not in {"console", "pty"}:
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "An agent transport is invalid.")
    try:
        validate_persisted_agent_runtime(
            provider_id=validated.provider.strip().casefold(),
            connection_id=validated.connection_id.strip().casefold(),
            connection_kind=validated.connection_kind,
            model_id=validated.model.strip(),
            variant_id=validated.variant_id,
            harness_id=validated.harness_id.strip().casefold(),
            cli_base=validated.harness.cli_base.strip().casefold(),
            launch_profile_id=validated.harness.launch_profile_id.strip(),
            transport=validated.harness.transport,
        )
    except ValueError as exc:
        raise PdoRepositoryError(
            "pdo_agent_runtime_mapping_invalid",
            "An agent runtime mapping is not recognized by this server.",
        ) from exc
    if str(payload.get("lifecycle_state") or "").strip().casefold() not in {
        "draft",
        "published",
        "archived",
    }:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "An agent lifecycle state is invalid.",
        )
    for key in ("permissions", "capabilities", "tools", "skills", "restrictions"):
        values = payload.get(key, []) if key in {"skills", "restrictions"} else payload.get(key)
        if not isinstance(values, list) or not all(
            isinstance(value, str) and bool(value.strip()) and len(value.strip()) <= 160
            for value in values
        ):
            raise PdoRepositoryError(
                "pdo_agent_manifest_invalid",
                f"An agent manifest {key} contract is invalid.",
            )
    paths = payload.get("paths")
    if not isinstance(paths, dict) or paths != {
        "instructions": "instructions.md",
        "memory": "memory.db",
        "hooks": "hooks",
        "backups": "backups",
    }:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid", "An agent manifest path contract is invalid."
        )
    normalized = dict(payload)
    normalized.setdefault("connection_id", validated.connection_id)
    normalized.setdefault("connection_kind", validated.connection_kind)
    normalized.setdefault("harness_id", validated.harness_id)
    normalized.setdefault("variant_id", validated.variant_id)
    normalized.setdefault("voice_profile_public_id", validated.voice_profile_public_id)
    normalized.setdefault("skills", [])
    normalized.setdefault("restrictions", [])
    return normalized


def _validate_fleet_manifest(
    payload: dict[str, Any],
    *,
    repository_id: str,
) -> None:
    try:
        PdoFleetManifestV1.model_validate(payload)
    except ValidationError as exc:
        raise PdoRepositoryError(
            "pdo_manifest_invalid",
            "The PDO fleet manifest is invalid.",
        ) from exc
    if payload.get("repository_id") != repository_id:
        raise PdoRepositoryError(
            "pdo_manifest_invalid",
            "The PDO fleet manifest is bound to a different repository.",
        )
    seen: set[str] = set()
    for entry in payload["agents"]:
        agent_id = str(entry["agent_id"])
        if agent_id in seen or entry != {
            "agent_id": agent_id,
            "manifest": f"agents/{agent_id}/agent.json",
            "memory": f"agents/{agent_id}/memory.db",
            "instructions": f"agents/{agent_id}/instructions.md",
        }:
            raise PdoRepositoryError(
                "pdo_manifest_invalid",
                "The PDO fleet manifest contains an invalid agent entry.",
            )
        seen.add(agent_id)


def _discover_agents(
    pdo_root: Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    allow_incomplete_agent_id: str | None = None,
) -> tuple[PdoAgentBundle, ...]:
    agents_root = pdo_root / "agents"
    _assert_local_directory(agents_root, label="The PDO agents directory")
    if not agents_root.exists():
        return ()
    bundles: list[PdoAgentBundle] = []
    for agent_root in sorted(agents_root.iterdir(), key=lambda item: item.name.casefold()):
        if not agent_root.is_dir() or agent_root.name.startswith("."):
            continue
        if _is_link_or_junction(agent_root) or not _SAFE_AGENT_ID_RE.fullmatch(agent_root.name):
            raise PdoRepositoryError("pdo_agent_path_unsafe", "An agent directory is unsafe.")
        _assert_within(agents_root, agent_root, label="The agent directory")
        if (agent_root / ".provisioning").exists():
            if agent_root.name == allow_incomplete_agent_id:
                continue
            raise PdoRepositoryError(
                "pdo_agent_provisioning_incomplete",
                "An agent has an incomplete repository-local provisioning record.",
            )
        manifest_path = agent_root / "agent.json"
        payload = _read_json(manifest_path, label="The agent manifest")
        payload = _validate_agent_manifest(
            payload,
            expected_agent_id=agent_root.name,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
        )
        instructions_path = agent_root / "instructions.md"
        memory_db_path = agent_root / "memory.db"
        for item, label in (
            (instructions_path, "The agent instructions"),
            (memory_db_path, "The agent memory database"),
        ):
            _assert_within(agent_root, item, label=label)
            if not item.is_file() or item.is_symlink():
                raise PdoRepositoryError(
                    "pdo_agent_state_invalid", f"{label} is missing or unsafe."
                )
        for relative, label in (("hooks", "The agent hooks"), ("backups", "The agent backups")):
            directory = agent_root / relative
            _assert_local_directory(directory, label=label)
            _assert_within(agent_root, directory, label=label)
            if not directory.is_dir():
                raise PdoRepositoryError(
                    "pdo_agent_state_invalid", f"{label} is missing or unsafe."
                )
        bundles.append(
            PdoAgentBundle(
                agent_id=agent_root.name,
                name=str(payload["name"]),
                manifest_path=manifest_path,
                instructions_path=instructions_path,
                memory_db_path=memory_db_path,
                manifest=payload,
            )
        )
    return tuple(bundles)


def ensure_pdo_repository(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    repair_derived_state: bool = False,
    _allow_incomplete_agent_id: str | None = None,
) -> PdoRepositoryState:
    """Create or validate the canonical repository-local PDO skeleton.

    ``repair_derived_state`` is reserved for explicit operator lifecycle
    events. It may rebuild ``fleet.json`` from fully validated agent bundles,
    but it never repairs source manifests or project-scoped durable state.
    """

    root = _resolve_repository_root(repository_root)
    organization_public_id = str(organization_public_id or "").strip()
    project_public_id = str(project_public_id or "").strip()
    if not organization_public_id or not project_public_id:
        raise PdoRepositoryError(
            "pdo_project_scope_required", "Organization and project scope are required."
        )

    with _root_lock(root):
        pdo_root = root / PDO_DIRECTORY_NAME
        _assert_local_directory(pdo_root, label="The repository PDO directory")
        created = not pdo_root.exists()
        if created:
            try:
                pdo_root.mkdir()
            except OSError as exc:
                raise PdoRepositoryError(
                    "pdo_write_failed",
                    "PDO could not initialize the repository control plane.",
                ) from exc
        _assert_within(root, pdo_root, label="The repository PDO directory")

        manifest_path = pdo_root / REPOSITORY_MANIFEST_NAME
        existing_items = [
            item for item in pdo_root.iterdir() if item.name != REPOSITORY_MANIFEST_NAME
        ]
        if _is_link_or_junction(manifest_path):
            raise PdoRepositoryError("pdo_path_unsafe", "The repository PDO manifest is unsafe.")
        if manifest_path.exists():
            manifest = _read_json(manifest_path, label="The repository PDO manifest")
            _validate_repository_manifest(
                manifest,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
            )
        else:
            if existing_items:
                raise PdoRepositoryError(
                    "pdo_manifest_missing",
                    "The existing non-empty .pdo directory has no valid root manifest.",
                )
            now = _utc_now()
            manifest = {
                "schema_version": REPOSITORY_SCHEMA_VERSION,
                "kind": "pdo.repository",
                "repository_id": f"repo_{uuid.uuid4().hex}",
                "organization_public_id": organization_public_id,
                "project_public_id": project_public_id,
                "created_at": now,
                "updated_at": now,
            }
            _create_file(manifest_path, _json_bytes(manifest))
            created = True

        for relative in PDO_PROJECT_DIRECTORIES:
            directory = pdo_root / relative
            _assert_local_directory(directory, label=f"The PDO {relative} directory")
            directory.mkdir(exist_ok=True)
            _assert_within(pdo_root, directory, label=f"The PDO {relative} directory")

        legacy_runtime = pdo_root / "runtime"
        if os.name == "nt" and legacy_runtime.is_dir():
            try:
                from app.workspace_mutations_windows import (
                    WorkspaceMutationError,
                    harden_workspace_runtime_boundary,
                )

                harden_workspace_runtime_boundary(legacy_runtime)
            except (OSError, WorkspaceMutationError) as exc:
                raise PdoRepositoryError(
                    "pdo_runtime_security_unavailable",
                    "PDO could not protect the legacy repository runtime boundary.",
                ) from exc

        fleet_path = pdo_root / FLEET_MANIFEST_NAME
        if _is_link_or_junction(fleet_path):
            raise PdoRepositoryError("pdo_path_unsafe", "The PDO fleet manifest is unsafe.")
        fleet: dict[str, Any] | None = None
        if fleet_path.exists():
            fleet = _read_json(fleet_path, label="The PDO fleet manifest")
            _validate_fleet_manifest(
                fleet,
                repository_id=str(manifest["repository_id"]),
            )
        elif any((pdo_root / "agents").iterdir()) and not repair_derived_state:
            raise PdoRepositoryError(
                "pdo_manifest_missing",
                "The PDO fleet manifest is missing for an existing agent set.",
            )

        ignore_path = pdo_root / ".gitignore"
        if _is_link_or_junction(ignore_path):
            raise PdoRepositoryError("pdo_path_unsafe", "The PDO ignore file is unsafe.")

        agents = _discover_agents(
            pdo_root,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            allow_incomplete_agent_id=_allow_incomplete_agent_id,
        )
        expected_fleet_agents = [_fleet_entry(bundle) for bundle in agents]
        if fleet is None:
            fleet = {
                "schema_version": FLEET_SCHEMA_VERSION,
                "kind": "pdo.fleet",
                "repository_id": manifest["repository_id"],
                "agents": expected_fleet_agents,
            }
            _create_file(fleet_path, _json_bytes(fleet))
        elif repair_derived_state and fleet["agents"] != expected_fleet_agents:
            fleet["agents"] = expected_fleet_agents
            _replace_json(fleet_path, fleet)

        if not ignore_path.exists():
            _create_file(ignore_path, _PDO_IGNORE_BODY)

        return PdoRepositoryState(
            repository_root=root,
            pdo_root=pdo_root,
            manifest=manifest,
            agents=agents,
            created=created,
        )


def read_pdo_repository_identity(
    repository_root: str | Path,
) -> tuple[str, str] | None:
    """Read a pre-existing PDO project identity without creating or repairing it."""

    root = _resolve_repository_root(repository_root)
    pdo_root = root / PDO_DIRECTORY_NAME
    if not pdo_root.exists():
        return None
    _assert_local_directory(pdo_root, label="The repository PDO directory")
    _assert_within(root, pdo_root, label="The repository PDO directory")
    if not any(pdo_root.iterdir()):
        return None
    manifest_path = pdo_root / REPOSITORY_MANIFEST_NAME
    if not manifest_path.exists():
        raise PdoRepositoryError(
            "pdo_manifest_missing",
            "The existing non-empty .pdo directory has no valid root manifest.",
        )
    manifest = _read_json(manifest_path, label="The repository PDO manifest")
    organization_public_id = str(manifest.get("organization_public_id") or "")
    project_public_id = str(manifest.get("project_public_id") or "")
    _validate_repository_manifest(
        manifest,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    return organization_public_id, project_public_id


def _validate_retargetable_pdo_state(
    root: Path,
    current: tuple[str, str],
) -> None:
    """Fail unless the current identity owns only an empty canonical scaffold."""

    pdo_root = root / PDO_DIRECTORY_NAME
    manifest_path = pdo_root / REPOSITORY_MANIFEST_NAME
    manifest = _read_json(manifest_path, label="The repository PDO manifest")
    _validate_repository_manifest(
        manifest,
        organization_public_id=current[0],
        project_public_id=current[1],
    )
    allowed_root_entries = {
        REPOSITORY_MANIFEST_NAME,
        FLEET_MANIFEST_NAME,
        ".gitignore",
        *PDO_PROJECT_DIRECTORIES,
    }
    has_unknown_root_state = any(
        item.name not in allowed_root_entries for item in pdo_root.iterdir()
    )
    has_project_state = False
    for relative in PDO_PROJECT_DIRECTORIES:
        directory = pdo_root / relative
        _assert_local_directory(directory, label=f"The PDO {relative} directory")
        _assert_within(pdo_root, directory, label=f"The PDO {relative} directory")
        if directory.exists() and any(directory.iterdir()):
            has_project_state = True
            break
    if has_unknown_root_state or has_project_state:
        raise PdoRepositoryError(
            "pdo_retarget_requires_migration",
            "The existing PDO control plane contains project-scoped state and needs explicit migration.",
        )

    fleet_path = pdo_root / FLEET_MANIFEST_NAME
    if fleet_path.exists():
        fleet = _read_json(fleet_path, label="The PDO fleet manifest")
        _validate_fleet_manifest(
            fleet,
            repository_id=str(manifest["repository_id"]),
        )
    ignore_path = pdo_root / ".gitignore"
    if ignore_path.exists() and (
        _is_link_or_junction(ignore_path) or not ignore_path.is_file()
    ):
        raise PdoRepositoryError("pdo_path_unsafe", "The PDO ignore file is unsafe.")


def validate_pdo_repository_retargetable(
    repository_root: str | Path,
) -> tuple[str, str] | None:
    """Read-only validation for an explicit empty-scaffold adoption plan."""

    root = _resolve_repository_root(repository_root)
    with _root_lock(root):
        current = read_pdo_repository_identity(root)
        if current is not None:
            _validate_retargetable_pdo_state(root, current)
        return current


def retarget_pdo_repository_identity(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    expected_current_identity: tuple[str, str] | list[str] | None = None,
    expected_root_object_identity: str | None = None,
) -> tuple[str, str]:
    """Retarget only an empty canonical scaffold left by a deleted project."""

    organization_public_id = str(organization_public_id or "").strip()
    project_public_id = str(project_public_id or "").strip()
    if not organization_public_id or not project_public_id:
        raise PdoRepositoryError(
            "pdo_project_scope_required",
            "Organization and project scope are required.",
        )
    expected_source: tuple[str, str] | None = None
    if expected_current_identity is not None:
        if len(expected_current_identity) != 2:
            raise PdoRepositoryError(
                "pdo_retarget_identity_changed",
                "The PDO identity changed after folder review.",
            )
        expected_source = (
            str(expected_current_identity[0] or "").strip(),
            str(expected_current_identity[1] or "").strip(),
        )
        if not all(expected_source):
            raise PdoRepositoryError(
                "pdo_retarget_identity_changed",
                "The PDO identity changed after folder review.",
            )
    root = _resolve_repository_root(repository_root)
    with _root_lock(root):
        if expected_root_object_identity is not None:
            expected_root = str(expected_root_object_identity or "").strip()
            try:
                actual_root = directory_object_identity(root)
            except LocalDirectoryIdentityError as exc:
                raise PdoRepositoryError(
                    "pdo_retarget_identity_changed",
                    "The project folder changed after review.",
                ) from exc
            if not expected_root or actual_root != expected_root:
                raise PdoRepositoryError(
                    "pdo_retarget_identity_changed",
                    "The project folder changed after review.",
                )
        current = read_pdo_repository_identity(root)
        if current is not None and current == (organization_public_id, project_public_id):
            return current
        if expected_source is not None and current != expected_source:
            raise PdoRepositoryError(
                "pdo_retarget_identity_changed",
                "The PDO identity changed after folder review.",
            )
        if current is None:
            return organization_public_id, project_public_id

        _validate_retargetable_pdo_state(root, current)
        pdo_root = root / PDO_DIRECTORY_NAME
        manifest_path = pdo_root / REPOSITORY_MANIFEST_NAME
        manifest = _read_json(manifest_path, label="The repository PDO manifest")

        # Prepare every derivable support path under the old identity first.
        # If an I/O failure occurs, the durable project identity is unchanged.
        prepared = ensure_pdo_repository(
            root,
            organization_public_id=current[0],
            project_public_id=current[1],
            repair_derived_state=True,
        )
        manifest = dict(prepared.manifest)
        manifest["organization_public_id"] = organization_public_id
        manifest["project_public_id"] = project_public_id
        manifest["updated_at"] = _utc_now()
        _validate_repository_manifest(
            manifest,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
        )
        _replace_json(manifest_path, manifest)
    return organization_public_id, project_public_id


def load_pdo_repository_state(
    repository_root: str | Path,
    *,
    require_repository_adapter: bool = False,
) -> PdoRepositoryState:
    """Read and fully validate existing PDO state without mutating it."""

    root = _resolve_repository_root(repository_root)
    pdo_root = root / PDO_DIRECTORY_NAME
    identity = read_pdo_repository_identity(root)
    if identity is None:
        raise PdoRepositoryError(
            "pdo_manifest_missing",
            "The repository PDO control plane is not initialized.",
        )
    organization_public_id, project_public_id = identity
    manifest = _read_json(
        pdo_root / REPOSITORY_MANIFEST_NAME,
        label="The repository PDO manifest",
    )
    for relative in PDO_PROJECT_DIRECTORIES:
        directory = pdo_root / relative
        _assert_local_directory(directory, label=f"The PDO {relative} directory")
        _assert_within(pdo_root, directory, label=f"The PDO {relative} directory")
        if not directory.is_dir():
            # Git cannot preserve empty directories, and some product roots
            # were added after repositories were attached. Read-only validation
            # must preserve an empty root; the fleet check below distinguishes
            # a harmless zero-agent repository from missing declared agents.
            if relative in _LAZY_PROJECT_DIRECTORIES and not directory.exists():
                continue
            raise PdoRepositoryError(
                "pdo_manifest_invalid",
                f"The PDO {relative} directory is missing.",
            )
    fleet_path = pdo_root / FLEET_MANIFEST_NAME
    if not fleet_path.exists():
        raise PdoRepositoryError(
            "pdo_fleet_manifest_missing",
            "The derived PDO fleet manifest is missing.",
        )
    fleet = _read_json(fleet_path, label="The PDO fleet manifest")
    _validate_fleet_manifest(
        fleet,
        repository_id=str(manifest["repository_id"]),
    )
    agents_root = pdo_root / "agents"
    if not agents_root.exists() and fleet["agents"]:
        raise PdoRepositoryError(
            "pdo_manifest_invalid",
            "The PDO agents directory is missing.",
        )
    if require_repository_adapter:
        adapter = pdo_root / ADAPTER_NAME
        if _is_link_or_junction(adapter) or not adapter.is_file() or adapter.stat().st_size <= 0:
            raise PdoRepositoryError(
                "pdo_manifest_invalid",
                "The PDO invocation adapter is missing or unsafe.",
            )
    agents = _discover_agents(
        pdo_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    if fleet["agents"] != [_fleet_entry(bundle) for bundle in agents]:
        raise PdoRepositoryError(
            "pdo_fleet_out_of_sync",
            "The PDO fleet index does not match its agent bundles.",
        )
    return PdoRepositoryState(
        repository_root=root,
        pdo_root=pdo_root,
        manifest=manifest,
        agents=agents,
        created=False,
    )


def inspect_pdo_repository(repository_root: str | Path) -> PdoRepositoryInspection:
    """Read and fully validate an existing PDO control plane without repairing it."""

    try:
        root = _resolve_repository_root(repository_root)
        pdo_root = root / PDO_DIRECTORY_NAME
        if not pdo_root.exists():
            return PdoRepositoryInspection(status="uninitialized")
        _assert_local_directory(pdo_root, label="The repository PDO directory")
        _assert_within(root, pdo_root, label="The repository PDO directory")
        if not any(pdo_root.iterdir()):
            return PdoRepositoryInspection(status="uninitialized")
        state = load_pdo_repository_state(root)
        return PdoRepositoryInspection(status="ready", agent_count=len(state.agents))
    except (OSError, PdoRepositoryError) as exc:
        return PdoRepositoryInspection(
            status="invalid",
            error_code=(
                exc.code if isinstance(exc, PdoRepositoryError) else "pdo_repository_unavailable"
            ),
        )


def is_pdo_repository_initialized(repository_root: str | Path) -> bool:
    """Return whether the complete existing PDO control plane validates."""

    return inspect_pdo_repository(repository_root).status == "ready"


def _fleet_entry(bundle: PdoAgentBundle) -> dict[str, str]:
    agent_id = bundle.agent_id
    return {
        "agent_id": agent_id,
        "manifest": f"agents/{agent_id}/agent.json",
        "memory": f"agents/{agent_id}/memory.db",
        "instructions": f"agents/{agent_id}/instructions.md",
    }


def discover_agent_bundles(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    repair_index: bool = False,
) -> tuple[PdoAgentBundle, ...]:
    """Validate and return every isolated agent bundle in one attached repository."""

    state = ensure_pdo_repository(
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    bundles = _discover_agents(
        state.pdo_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    with _root_lock(state.repository_root):
        fleet_path = state.pdo_root / FLEET_MANIFEST_NAME
        fleet = _read_json(fleet_path, label="The PDO fleet manifest")
        expected = [_fleet_entry(bundle) for bundle in bundles]
        if fleet.get("agents") != expected:
            if repair_index:
                fleet["agents"] = expected
                _replace_json(fleet_path, fleet)
            else:
                raise PdoRepositoryError(
                    "pdo_fleet_index_stale",
                    "The PDO fleet index does not match the repository agents.",
                )
    return bundles


def update_agent_bundle_lifecycle(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    agent_id: str,
    lifecycle_state: str,
) -> PdoAgentBundle:
    """Update the PDO-owned lifecycle field without replacing any other manifest content."""

    lifecycle_state = str(lifecycle_state or "").strip().casefold()
    if lifecycle_state not in {"draft", "published", "archived"}:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent lifecycle state is invalid.",
        )
    state = ensure_pdo_repository(
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    with _root_lock(state.repository_root):
        bundle = next(
            (
                candidate
                for candidate in _discover_agents(
                    state.pdo_root,
                    organization_public_id=organization_public_id,
                    project_public_id=project_public_id,
                )
                if candidate.agent_id == agent_id
            ),
            None,
        )
        if bundle is None:
            raise PdoRepositoryError("pdo_agent_not_found", "The repository agent was not found.")
        if bundle.manifest.get("lifecycle_state") == lifecycle_state:
            return bundle
        manifest = dict(bundle.manifest)
        manifest["lifecycle_state"] = lifecycle_state
        manifest["updated_at"] = _utc_now()
        _replace_json(bundle.manifest_path, manifest)
        return next(
            candidate
            for candidate in _discover_agents(
                state.pdo_root,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
            )
            if candidate.agent_id == agent_id
        )


def update_agent_bundle_runtime_binding(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    agent_id: str,
    expected_manifest_sha256: str,
    provider: str,
    connection_id: str,
    connection_kind: str,
    model: str,
    variant_id: str | None,
    harness_id: str,
) -> PdoAgentBundle:
    """Compare-and-replace one repository-authoritative provider binding.

    Only the server-derived runtime fields change. The expected hash is checked
    while holding the repository writer lock, and the validated manifest is
    atomically replaced so readers observe either the old or the new binding.
    """

    expected_hash = str(expected_manifest_sha256 or "").strip()
    if _SHA256_RE.fullmatch(expected_hash) is None:
        raise PdoRepositoryError(
            "pdo_agent_manifest_hash_invalid",
            "The expected agent manifest hash is invalid.",
        )
    provider_value = str(provider or "").strip().casefold()
    connection_id_value = str(connection_id or "").strip().casefold()
    connection_kind_value = str(connection_kind or "").strip().casefold()
    model_value = str(model or "").strip()
    variant_value = str(variant_id or "").strip().casefold() or None
    harness_value = str(harness_id or "").strip().casefold()
    if (
        not provider_value
        or not model_value
        or _SAFE_PROFILE_ID_RE.fullmatch(connection_id_value) is None
        or _SAFE_PROFILE_ID_RE.fullmatch(harness_value) is None
    ):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent runtime binding is invalid.",
        )
    try:
        if harness_value == "codex-native":
            runtime = resolve_agent_runtime(
                provider_id=provider_value,
                connection_id=connection_id_value,
                model_id=model_value,
                harness_id=harness_value,
            )
            if connection_kind_value != runtime.connection_kind or variant_value is not None:
                raise ValueError("native subscription binding does not match its runtime")
            cli_base, launch_profile_id, transport = (
                runtime.cli_base, runtime.launch_profile_id, runtime.transport
            )
        else:
            if connection_kind_value not in {"api", "subscription_runtime", "gateway", "local_runtime"}:
                raise ValueError("unsupported provider connection kind")
            cli_base, launch_profile_id, transport = agent_harness_runtime(harness_value)
    except ValueError as error:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent runtime binding is not supported.",
        ) from error

    state = ensure_pdo_repository(
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    with _root_lock(state.repository_root):
        bundle = next(
            (
                candidate
                for candidate in _discover_agents(
                    state.pdo_root,
                    organization_public_id=organization_public_id,
                    project_public_id=project_public_id,
                )
                if candidate.agent_id == agent_id
            ),
            None,
        )
        if bundle is None:
            raise PdoRepositoryError("pdo_agent_not_found", "The repository agent was not found.")
        current_hash = agent_manifest_sha256(bundle)
        if not secrets.compare_digest(current_hash, expected_hash):
            raise PdoRepositoryError(
                "pdo_agent_manifest_stale",
                "The agent manifest changed and must be reviewed before updating.",
            )

        manifest = dict(bundle.manifest)
        manifest.update(
            {
                "provider": provider_value,
                "connection_id": connection_id_value,
                "connection_kind": connection_kind_value,
                "model": model_value,
                "variant_id": variant_value,
                "harness_id": harness_value,
                "harness": {
                    "cli_base": cli_base,
                    "launch_profile_id": launch_profile_id,
                    "transport": transport,
                },
                "updated_at": _utc_now(),
            }
        )
        _validate_agent_manifest(
            manifest,
            expected_agent_id=agent_id,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
        )
        _replace_json(bundle.manifest_path, manifest)
        return next(
            candidate
            for candidate in _discover_agents(
                state.pdo_root,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
            )
            if candidate.agent_id == agent_id
        )


def restore_agent_bundle_manifest(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    agent_id: str,
    expected_current_sha256: str,
    previous_manifest_bytes: bytes,
) -> PdoAgentBundle:
    """CAS-restore exact manifest bytes after a failed index reconciliation."""

    current_hash = str(expected_current_sha256 or "").strip()
    if _SHA256_RE.fullmatch(current_hash) is None:
        raise PdoRepositoryError(
            "pdo_agent_manifest_hash_invalid",
            "The current agent manifest hash is invalid.",
        )
    if not previous_manifest_bytes or len(previous_manifest_bytes) > _MAX_JSON_BYTES:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The prior agent manifest bytes are invalid.",
        )
    try:
        previous = json.loads(previous_manifest_bytes.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The prior agent manifest bytes are invalid.",
        ) from exc
    if not isinstance(previous, dict):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The prior agent manifest must be a JSON object.",
        )
    _validate_agent_manifest(
        previous,
        expected_agent_id=agent_id,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )

    state = ensure_pdo_repository(
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )
    with _root_lock(state.repository_root):
        bundle = next(
            (
                candidate
                for candidate in _discover_agents(
                    state.pdo_root,
                    organization_public_id=organization_public_id,
                    project_public_id=project_public_id,
                )
                if candidate.agent_id == agent_id
            ),
            None,
        )
        if bundle is None:
            raise PdoRepositoryError("pdo_agent_not_found", "The repository agent was not found.")
        if not secrets.compare_digest(agent_manifest_sha256(bundle), current_hash):
            raise PdoRepositoryError(
                "pdo_agent_manifest_compensation_conflict",
                "The agent manifest changed before the failed update could be restored.",
            )
        _replace_bytes(bundle.manifest_path, previous_manifest_bytes)
        return next(
            candidate
            for candidate in _discover_agents(
                state.pdo_root,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
            )
            if candidate.agent_id == agent_id
        )


def _normalize_string_list(values: list[str] | tuple[str, ...] | None, *, label: str) -> list[str]:
    normalized: list[str] = []
    for raw in values or ():
        value = str(raw or "").strip()
        if not value:
            continue
        if len(value) > 160:
            raise PdoRepositoryError(
                "pdo_agent_manifest_invalid",
                f"The agent {label} value is too long.",
            )
        if value not in normalized:
            normalized.append(value)
    return normalized


def provision_agent_bundle(
    repository_root: str | Path,
    *,
    organization_public_id: str,
    project_public_id: str,
    agent_id: str,
    name: str,
    label: str,
    description: str,
    provider: str,
    model: str,
    variant_id: str | None = None,
    connection_id: str = "legacy",
    connection_kind: Literal[
        "subscription",
        "api",
        "legacy",
        "subscription_runtime",
        "gateway",
        "local_runtime",
    ] = "legacy",
    harness_id: str = "legacy",
    voice_profile_public_id: str | None = None,
    cli_base: str,
    launch_profile_id: str,
    transport: str,
    lifecycle_state: str,
    instruction_text: str | None,
    role: str = "worker",
    agent_type: str = "project-agent",
    permissions: list[str] | tuple[str, ...] | None = None,
    capabilities: list[str] | tuple[str, ...] | None = None,
    tools: list[str] | tuple[str, ...] | None = None,
    skills: list[str] | tuple[str, ...] | None = None,
    restrictions: list[str] | tuple[str, ...] | None = None,
) -> PdoAgentBundle:
    """Create one isolated repository-local agent bundle and index it."""

    agent_id = str(agent_id or "").strip()
    name = str(name or "").strip().casefold()
    organization_public_id = str(organization_public_id or "").strip()
    project_public_id = str(project_public_id or "").strip()
    if not _SAFE_AGENT_ID_RE.fullmatch(agent_id):
        raise PdoRepositoryError("pdo_agent_id_invalid", "The agent ID is invalid.")
    if not _SAFE_AGENT_NAME_RE.fullmatch(name):
        raise PdoRepositoryError("pdo_agent_name_invalid", "The agent name is invalid.")
    role = str(role or "").strip().casefold()
    if role not in {"worker", "manager", "principal"}:
        raise PdoRepositoryError("pdo_agent_role_invalid", "The agent role is invalid.")
    agent_type = str(agent_type or "").strip().casefold()
    if not _SAFE_AGENT_NAME_RE.fullmatch(agent_type):
        raise PdoRepositoryError("pdo_agent_type_invalid", "The agent type is invalid.")
    permission_values = _normalize_string_list(permissions, label="permission")
    capability_values = _normalize_string_list(capabilities, label="capability")
    tool_values = _normalize_string_list(tools, label="tool")
    skill_values = _normalize_string_list(skills, label="skill")
    restriction_values = _normalize_string_list(restrictions, label="restriction")
    label_value = str(label or name).strip() or name
    description_value = str(description or "").strip()
    provider_value = str(provider or "").strip().casefold()
    connection_id_value = str(connection_id or "").strip().casefold()
    connection_kind_value = str(connection_kind or "").strip().casefold()
    model_value = str(model or "").strip()
    variant_id_value = str(variant_id or "").strip().casefold() or None
    harness_id_value = str(harness_id or "").strip().casefold()
    voice_profile_value = str(voice_profile_public_id or "").strip() or None
    cli_base_value = str(cli_base or "").strip().casefold()
    launch_profile_value = str(launch_profile_id or "").strip()
    transport_value = str(transport or "").strip().casefold()
    lifecycle_value = str(lifecycle_state or "draft").strip().casefold()
    if not organization_public_id or not project_public_id:
        raise PdoRepositoryError(
            "pdo_project_scope_required",
            "Organization and project scope are required.",
        )
    if not provider_value or not model_value:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent provider and model are required.",
        )
    if not _SAFE_PROFILE_ID_RE.fullmatch(connection_id_value):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent connection identity is invalid.",
        )
    if connection_kind_value not in {
        "subscription",
        "api",
        "legacy",
        "subscription_runtime",
        "gateway",
        "local_runtime",
    }:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent connection kind is invalid.",
        )
    if not _SAFE_PROFILE_ID_RE.fullmatch(harness_id_value):
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent harness identity is invalid.",
        )
    if not cli_base_value or not launch_profile_value:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent harness configuration is required.",
        )
    if transport_value not in {"console", "pty"}:
        raise PdoRepositoryError("pdo_agent_manifest_invalid", "The agent transport is invalid.")
    if lifecycle_value not in {"draft", "published", "archived"}:
        raise PdoRepositoryError(
            "pdo_agent_manifest_invalid",
            "The agent lifecycle state is invalid.",
        )
    instruction_body = str(instruction_text or "").strip()
    if instruction_body:
        instruction_body += "\n"
    manifest_contract = {
        "schema_version": AGENT_SCHEMA_VERSION,
        "kind": "pdo.agent",
        "agent_id": agent_id,
        "name": name,
        "label": label_value,
        "description": description_value,
        "role": role,
        "agent_type": agent_type,
        "provider": provider_value,
        "connection_id": connection_id_value,
        "connection_kind": connection_kind_value,
        "model": model_value,
        "variant_id": variant_id_value,
        "harness_id": harness_id_value,
        "voice_profile_public_id": voice_profile_value,
        "harness": {
            "cli_base": cli_base_value,
            "launch_profile_id": launch_profile_value,
            "transport": transport_value,
        },
        "permissions": permission_values,
        "capabilities": capability_values,
        "tools": tool_values,
        "skills": skill_values,
        "restrictions": restriction_values,
        "lifecycle_state": lifecycle_value,
        "organization_public_id": organization_public_id,
        "project_public_id": project_public_id,
        "paths": {
            "instructions": "instructions.md",
            "memory": "memory.db",
            "hooks": "hooks",
            "backups": "backups",
        },
    }

    # Validate the complete durable contract before initializing ``.pdo`` or
    # publishing any agent/fleet bytes. The post-write discovery below remains
    # a defense-in-depth check for filesystem races and unsafe paths.
    preflight_now = _utc_now()
    _validate_agent_manifest(
        {
            **manifest_contract,
            "created_at": preflight_now,
            "updated_at": preflight_now,
        },
        expected_agent_id=agent_id,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
    )

    state = ensure_pdo_repository(
        repository_root,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        _allow_incomplete_agent_id=agent_id,
    )
    with _root_lock(state.repository_root):
        agent_root = state.pdo_root / "agents" / agent_id
        _assert_within(state.pdo_root / "agents", agent_root, label="The agent directory")
        if agent_root.exists():
            _assert_local_directory(agent_root, label="The agent directory")
            provisioning_marker = agent_root / ".provisioning"
            if not provisioning_marker.exists():
                existing = next(
                    (
                        item
                        for item in _discover_agents(
                            state.pdo_root,
                            organization_public_id=organization_public_id,
                            project_public_id=project_public_id,
                        )
                        if item.agent_id == agent_id
                    ),
                    None,
                )
                existing_contract = (
                    {key: existing.manifest.get(key) for key in manifest_contract}
                    if existing is not None
                    else None
                )
                try:
                    existing_instructions = (
                        existing.instructions_path.read_text(encoding="utf-8")
                        if existing is not None
                        else None
                    )
                except (OSError, UnicodeError):
                    existing_instructions = None
                if (
                    existing is None
                    or existing_contract != manifest_contract
                    or existing_instructions != instruction_body
                ):
                    raise PdoRepositoryError(
                        "pdo_agent_conflict",
                        "The agent ID already belongs to different repository state.",
                    )
                return existing

            if provisioning_marker.is_symlink():
                raise PdoRepositoryError(
                    "pdo_agent_path_unsafe",
                    "The agent provisioning record is unsafe.",
                )
            provisioning = _read_json(
                provisioning_marker,
                label="The agent provisioning record",
            )
            if provisioning.get("agent_id") != agent_id:
                raise PdoRepositoryError(
                    "pdo_agent_conflict",
                    "The incomplete agent record belongs to a different identity.",
                )
            now = _utc_now()
            manifest_path = agent_root / "agent.json"
            if manifest_path.exists():
                manifest = _read_json(manifest_path, label="The agent manifest")
                _validate_agent_manifest(
                    manifest,
                    expected_agent_id=agent_id,
                    organization_public_id=organization_public_id,
                    project_public_id=project_public_id,
                )
                if {key: manifest.get(key) for key in manifest_contract} != manifest_contract:
                    raise PdoRepositoryError(
                        "pdo_agent_conflict",
                        "The incomplete agent manifest conflicts with the requested state.",
                    )
            else:
                manifest = {
                    **manifest_contract,
                    "created_at": now,
                    "updated_at": now,
                }
                _create_file(manifest_path, _json_bytes(manifest))
            for relative in ("hooks", "backups"):
                directory = agent_root / relative
                _assert_local_directory(directory, label=f"The agent {relative} directory")
                directory.mkdir(exist_ok=True)
                _assert_within(agent_root, directory, label=f"The agent {relative} directory")
            instructions_path = agent_root / "instructions.md"
            if instructions_path.exists():
                try:
                    existing_instructions = instructions_path.read_text(encoding="utf-8")
                except (OSError, UnicodeError) as exc:
                    raise PdoRepositoryError(
                        "pdo_agent_state_invalid",
                        "The incomplete agent instructions are invalid.",
                    ) from exc
                if existing_instructions != instruction_body:
                    raise PdoRepositoryError(
                        "pdo_agent_conflict",
                        "The incomplete agent instructions conflict with the requested state.",
                    )
            else:
                _create_file(instructions_path, instruction_body.encode("utf-8"))
            memory_path = agent_root / "memory.db"
            if memory_path.is_symlink() or (memory_path.exists() and not memory_path.is_file()):
                raise PdoRepositoryError(
                    "pdo_agent_path_unsafe",
                    "The incomplete agent memory path is unsafe.",
                )
            try:
                _ensure_personal_db(memory_path)
                provisioning_marker.unlink()
            except (OSError, sqlite3.Error) as exc:
                raise PdoRepositoryError(
                    "pdo_agent_write_failed",
                    "PDO could not resume the repository-local agent bundle.",
                ) from exc
        else:
            now = _utc_now()
            manifest = {
                **manifest_contract,
                "created_at": now,
                "updated_at": now,
            }
            try:
                # Windows hosts can deny a populated directory rename. Publish in
                # the final create-new directory under an explicit recovery marker;
                # no pre-existing bytes are ever replaced.
                agent_root.mkdir(parents=False, exist_ok=False)
                provisioning_marker = agent_root / ".provisioning"
                _create_file(
                    provisioning_marker,
                    _json_bytes({"agent_id": agent_id, "started_at": now}),
                )
                (agent_root / "hooks").mkdir()
                (agent_root / "backups").mkdir()
                _create_file(agent_root / "agent.json", _json_bytes(manifest))
                _create_file(agent_root / "instructions.md", instruction_body.encode("utf-8"))
                _ensure_personal_db(agent_root / "memory.db")
                provisioning_marker.unlink()
            except PdoRepositoryError:
                raise
            except (OSError, sqlite3.Error) as exc:
                raise PdoRepositoryError(
                    "pdo_agent_write_failed",
                    "PDO could not persist the repository-local agent bundle.",
                ) from exc

        fleet_path = state.pdo_root / FLEET_MANIFEST_NAME
        fleet = _read_json(fleet_path, label="The PDO fleet manifest")
        entries = fleet.get("agents")
        if not isinstance(entries, list):
            raise PdoRepositoryError("pdo_manifest_invalid", "The PDO fleet manifest is invalid.")
        if not any(isinstance(item, dict) and item.get("agent_id") == agent_id for item in entries):
            entries.append(
                _fleet_entry(
                    PdoAgentBundle(
                        agent_id=agent_id,
                        name=name,
                        manifest_path=agent_root / "agent.json",
                        instructions_path=agent_root / "instructions.md",
                        memory_db_path=agent_root / "memory.db",
                        manifest=manifest,
                    )
                )
            )
            entries.sort(key=lambda item: str(item.get("agent_id") or "").casefold())
            _replace_json(fleet_path, fleet)

        created = next(
            item
            for item in _discover_agents(
                state.pdo_root,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
            )
            if item.agent_id == agent_id
        )
        return created


__all__ = [
    "PDO_DIRECTORY_NAME",
    "PDO_PROJECT_DIRECTORIES",
    "PdoAgentBundle",
    "PdoRepositoryInspection",
    "PdoRepositoryError",
    "PdoRepositoryState",
    "agent_manifest_bytes",
    "agent_manifest_sha256",
    "discover_agent_bundles",
    "ensure_pdo_repository",
    "is_pdo_repository_initialized",
    "inspect_pdo_repository",
    "load_pdo_repository_state",
    "provision_agent_bundle",
    "read_pdo_repository_identity",
    "retarget_pdo_repository_identity",
    "validate_pdo_repository_retargetable",
    "restore_agent_bundle_manifest",
    "update_agent_bundle_lifecycle",
    "update_agent_bundle_runtime_binding",
]
