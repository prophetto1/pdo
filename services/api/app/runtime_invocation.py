"""Resolve repository-owned actor state through a platform-owned launch adapter.

The selected repository owns the ``.pdo`` manifests, instructions, and memory.
Product Development Operations executes only its installed adapter code against
that data, validates the emitted plan, replaces the provisional runtime
identifier, and passes a narrow command contract to the wrapper/PTY owner.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app.agent_harnesses import (
    SERVER_OWNED_AGENT_HARNESS_IDS,
    agent_harness_definition,
)
from app.pdo_repository import PdoRepositoryError, load_pdo_repository_state


ADAPTER_TIMEOUT_SECONDS = 30
ADAPTER_OUTPUT_LIMIT_BYTES = 1_048_576
INSTRUCTION_OUTPUT_LIMIT_BYTES = 1_048_576
_PLATFORM_ADAPTER_TEMPLATE = Path(__file__).with_name("pdo_templates") / "Invoke-PdoAgent.ps1"
_ADAPTER_PROCESS_ENV_ALLOWLIST = frozenset(
    {
        "appdata",
        "comspec",
        "home",
        "homedrive",
        "homepath",
        "lang",
        "lc_all",
        "lc_ctype",
        "localappdata",
        "path",
        "pathext",
        "programdata",
        "programfiles",
        "programfiles(x86)",
        "programw6432",
        "systemroot",
        "temp",
        "tmp",
        "tmpdir",
        "userprofile",
        "windir",
    }
)
_ACTOR_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SAFE_PROFILE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

ALLOWED_ADAPTER_ENV = frozenset(
    {
        "PDO_REPO_ID",
        "PDO_REPO_ROOT",
        "PDO_AGENT_SLOT",
        "PDO_ACTOR_ID",
        "PDO_AGENT_ID",
        "PDO_AGENT_ROLE",
        "PDO_HARNESS_PROFILE",
        "PDO_AGENT_HARNESS",
        "PDO_RUNTIME_ID",
        "JWC_AGENT_ID",
        "JWC_AGENT_ROLE",
        "JWC_AGENT_PROFILE",
        "JWC_PERMISSION_PROFILE",
        "JWC_AGENT_HARNESS",
        "JWC_RUNTIME_ID",
        "CODEX_AGENT_ID",
        "CODEX_AGENT_ROLE",
        "CODEX_AGENT_PROFILE",
        "CODEX_PERMISSION_PROFILE",
        "CODEX_RUNTIME_ID",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
    }
)

_RUNTIME_ALIAS_KEYS = frozenset({"PDO_RUNTIME_ID", "JWC_RUNTIME_ID", "CODEX_RUNTIME_ID"})
_SUPPORTED_HARNESSES = ("codex", "grok-build")
_CODEX_PROFILE_BY_ROLE = {
    "worker": "agent-general",
    "manager": "agent-maintainer",
    "principal": "agent-principal",
}
_INVOCATION_OPTIONS_CACHE_TTL_SECONDS = 10
_INVOCATION_OPTIONS_CACHE_MAX_ENTRIES = 64
_INVOCATION_OPTIONS_CACHE_LOCK = threading.Lock()
_INVOCATION_OPTIONS_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


class InvocationContractError(RuntimeError):
    """A typed, scrubbed failure safe for an operator API response."""

    def __init__(self, code: str, detail: str, *, status_code: int = 409):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status_code = status_code


@dataclass(frozen=True)
class ValidatedLaunchPlan:
    actor_id: str
    actor_slot: str | None
    actor_role: str | None
    harness_profile_id: str
    model_profile_id: str | None
    provider_base: str
    provider_executable: Path
    project_dir: Path
    provider_args: tuple[str, ...]
    environment: dict[str, str]


def add_provider_chat_invocation_options(
    options: dict[str, Any],
    bundles: Any,
    *,
    binding_reason_codes: dict[str, str | None],
    runtime_available: bool,
) -> dict[str, Any]:
    """Add fixed-manifest provider-backed choices without adding a model selector.

    The browser can select the harness but cannot override the persisted
    provider, connection, model, or variant. The current resolver result is a
    display/readiness fact only; launch must resolve again to close TOCTOU.
    """

    result = deepcopy(options)
    actors = result.get("actors")
    if not isinstance(actors, list):
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository invocation options are invalid.",
        )
    actors_by_id = {
        str(actor.get("actor_id") or ""): actor for actor in actors if isinstance(actor, dict)
    }
    for bundle in bundles:
        manifest = bundle.manifest
        harness_id = str(manifest.get("harness_id") or "")
        if harness_id not in SERVER_OWNED_AGENT_HARNESS_IDS:
            continue
        harness_definition = agent_harness_definition(harness_id)
        actor = actors_by_id.get(bundle.agent_id)
        if actor is None:
            actor = {
                "actor_id": bundle.agent_id,
                "slot": bundle.agent_id,
                "role": str(manifest.get("role") or "worker"),
                "label": str(manifest.get("label") or bundle.agent_id),
                "continuity_status": "existing",
                "harnesses": [],
            }
            actors.append(actor)
            actors_by_id[bundle.agent_id] = actor
        harnesses = actor.get("harnesses")
        if not isinstance(harnesses, list):
            raise InvocationContractError(
                "PDO_incompatible",
                "Repository actor harness options are invalid.",
            )
        if any(
            str(item.get("harness_profile_id") or "") == harness_id
            for item in harnesses
            if isinstance(item, dict)
        ):
            raise InvocationContractError(
                "PDO_incompatible",
                "Repository actor repeats its persisted provider harness.",
            )
        binding_reason = binding_reason_codes.get(bundle.agent_id)
        available = binding_reason is None and runtime_available
        blocked_code = (
            binding_reason
            if binding_reason is not None
            else (None if runtime_available else "provider.runtime_not_implemented")
        )
        model_label = str(manifest.get("model") or "")
        variant_id = str(manifest.get("variant_id") or "").strip() or None
        if variant_id is not None:
            model_label = f"{model_label} ({variant_id})"
        harnesses.append(
            {
                "harness_profile_id": harness_id,
                "label": harness_definition.label,
                "server_owned": True,
                "available": available,
                "blocked_code": blocked_code,
                "blocked_reason": (
                    None
                    if available
                    else "The persisted provider binding or provider runtime is unavailable."
                ),
                "models": [
                    {
                        "model_profile_id": None,
                        "label": model_label,
                        "default": True,
                    }
                ],
                "capabilities": {
                    "conversation": True,
                    "tools": False,
                    "delegation": False,
                    "director": False,
                },
            }
        )
    return result


def _same_path(left: str | Path, right: str | Path) -> bool:
    return os.path.normcase(os.path.normpath(str(left))) == os.path.normcase(
        os.path.normpath(str(right))
    )


def _is_within(path: str | Path, parent: str | Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
    except (OSError, ValueError):
        return False
    return True


def _opened_file_final_path(stream: Any) -> Path:
    """Resolve an already-open file handle without reopening its pathname."""

    descriptor = stream.fileno()
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        get_final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        get_final_path.argtypes = (
            wintypes.HANDLE,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        )
        get_final_path.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32_768)
        written = get_final_path(
            msvcrt.get_osfhandle(descriptor),
            buffer,
            len(buffer),
            0,
        )
        if written == 0 or written >= len(buffer):
            raise OSError(ctypes.get_last_error(), "Could not resolve the open file handle")
        final_path = buffer.value
        if final_path.startswith("\\\\?\\UNC\\"):
            final_path = "\\\\" + final_path[8:]
        elif final_path.startswith("\\\\?\\"):
            final_path = final_path[4:]
        return Path(final_path)

    descriptor_link = Path(f"/proc/self/fd/{descriptor}")
    try:
        return Path(os.readlink(descriptor_link))
    except OSError as exc:
        raise OSError("Safe open-handle path validation is unavailable") from exc


def _read_canonical_instruction_file(
    instruction_path: Path,
    *,
    agent_root: Path,
) -> str:
    """Read only the canonical regular file represented by one stable handle."""

    expected_lexical = os.path.normcase(os.path.abspath(instruction_path))
    agent_root_lexical = os.path.normcase(os.path.abspath(agent_root))
    try:
        with instruction_path.open("rb") as stream:
            opened_stat = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened_stat.st_mode) or opened_stat.st_nlink != 1:
                raise OSError("The instruction handle is not a private regular file")
            opened_path = _opened_file_final_path(stream)
            opened_lexical = os.path.normcase(os.path.abspath(opened_path))
            if opened_lexical != expected_lexical or not _is_within(
                opened_lexical,
                agent_root_lexical,
            ):
                raise OSError("The instruction handle escaped the repository agent root")
            instruction_bytes = stream.read(INSTRUCTION_OUTPUT_LIMIT_BYTES + 1)
    except OSError as exc:
        raise InvocationContractError(
            "PDO_incompatible",
            "Codex repository instructions are unavailable.",
        ) from exc
    if len(instruction_bytes) > INSTRUCTION_OUTPUT_LIMIT_BYTES:
        raise InvocationContractError(
            "PDO_incompatible",
            "Codex repository instructions are too large.",
        )
    try:
        return instruction_bytes.decode("utf-8").strip()
    except UnicodeError as exc:
        raise InvocationContractError(
            "PDO_incompatible",
            "Codex repository instructions are unavailable.",
        ) from exc


def _platform_adapter_path() -> Path:
    template_root = _PLATFORM_ADAPTER_TEMPLATE.parent.resolve(strict=True)
    try:
        adapter = _PLATFORM_ADAPTER_TEMPLATE.resolve(strict=True)
        if (
            _PLATFORM_ADAPTER_TEMPLATE.is_symlink()
            or not adapter.is_file()
            or adapter.stat().st_size <= 0
            or not _is_within(adapter, template_root)
        ):
            raise InvocationContractError(
                "PDO_incompatible",
                "The platform continuity adapter is missing or unsafe.",
            )
    except OSError as exc:
        raise InvocationContractError(
            "PDO_incompatible",
            "The platform continuity adapter is unavailable.",
        ) from exc
    return adapter


def _adapter_process_environment() -> dict[str, str]:
    """Return only non-secret host variables required to start the adapter."""

    return {
        key: value
        for key, value in os.environ.items()
        if key.casefold() in _ADAPTER_PROCESS_ENV_ALLOWLIST
    }


def _validate_repository_runtime_state(repository_root: Path) -> None:
    try:
        load_pdo_repository_state(
            repository_root,
            require_repository_adapter=False,
        )
    except (OSError, PdoRepositoryError) as exc:
        raise InvocationContractError(
            "PDO_incompatible",
            "The repository continuity documents are invalid or unsafe.",
        ) from exc


def _continuity_revision(repository_root: Path, adapter: Path) -> str:
    """Fingerprint adapter, fleet, and agent manifests for cache invalidation."""

    digest = hashlib.sha256()
    pdo_root = repository_root / ".pdo"
    paths = [adapter, pdo_root / "fleet.json"]
    agents_root = pdo_root / "agents"
    if agents_root.is_dir():
        paths.extend(sorted(agents_root.glob("*/agent.json"), key=lambda item: str(item)))
    for path in paths:
        try:
            relative = path.relative_to(repository_root).as_posix()
        except ValueError:
            relative = str(path)
        digest.update(relative.encode("utf-8", errors="surrogatepass"))
        digest.update(b"\0")
        try:
            with path.open("rb") as handle:
                while chunk := handle.read(65_536):
                    digest.update(chunk)
        except OSError:
            digest.update(b"<missing>")
        digest.update(b"\0")
    return digest.hexdigest()


def _powershell_executable() -> str:
    executable = shutil.which("pwsh") or shutil.which("powershell")
    if not executable:
        raise InvocationContractError(
            "PDO_incompatible",
            "PowerShell is unavailable for the repository continuity adapter.",
        )
    return executable


def _run_json_command(
    repository_root: Path,
    adapter_args: list[str],
) -> dict[str, Any]:
    root = repository_root.resolve(strict=True)
    _validate_repository_runtime_state(root)
    adapter = _platform_adapter_path()
    argv = [
        _powershell_executable(),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(adapter),
        "-RepositoryRoot",
        str(root),
        *adapter_args,
    ]
    try:
        completed = subprocess.run(
            argv,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ADAPTER_TIMEOUT_SECONDS,
            shell=False,
            check=False,
            env=_adapter_process_environment(),
        )
    except subprocess.TimeoutExpired as exc:
        raise InvocationContractError(
            "PDO_adapter_timeout",
            "Repository continuity adapter timed out.",
        ) from exc
    except OSError as exc:
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository continuity adapter could not be started.",
        ) from exc

    stdout = str(completed.stdout or "")
    if len(stdout.encode("utf-8", errors="replace")) > ADAPTER_OUTPUT_LIMIT_BYTES:
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository continuity adapter returned too much data.",
        )
    if completed.returncode != 0:
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository continuity adapter rejected the request.",
        )
    try:
        payload = json.loads(stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository continuity adapter returned invalid JSON.",
        ) from exc
    if not isinstance(payload, dict):
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository continuity adapter returned an invalid document.",
        )
    return payload


def _validate_actor_inventory(actor: Any, repository_root: Path) -> dict[str, str]:
    if not isinstance(actor, dict):
        raise InvocationContractError("PDO_incompatible", "Repository actor entry is invalid.")
    actor_id = str(actor.get("actorId") or "").strip()
    slot = str(actor.get("slot") or "").strip()
    role = str(actor.get("role") or "").strip().casefold()
    if not _ACTOR_ID_RE.fullmatch(actor_id) or not _SAFE_PROFILE_RE.fullmatch(slot):
        raise InvocationContractError("PDO_incompatible", "Repository actor identity is invalid.")
    if role not in {"worker", "manager", "principal"}:
        raise InvocationContractError("PDO_incompatible", "Repository actor role is invalid.")
    if not _same_path(actor.get("repoRoot", ""), repository_root):
        raise InvocationContractError(
            "PDO_incompatible", "Repository actor root does not match the attachment."
        )
    expected_memory_db = repository_root / ".pdo" / "agents" / actor_id / "memory.db"
    if not _same_path(str(actor.get("memoryDb") or ""), expected_memory_db):
        raise InvocationContractError(
            "PDO_incompatible", "Repository actor continuity path is invalid."
        )

    default_label = {
        "worker": "General",
        "manager": "Maintainer",
        "principal": "Principal",
    }[role]
    label = str(actor.get("hostRole") or default_label).strip() or default_label
    return {"actor_id": actor_id, "slot": slot, "role": role, "label": label}


def load_invocation_options(repository_root: str | Path) -> dict[str, Any]:
    """Return the safe actor/harness tree for an already attached repository."""
    try:
        root = Path(repository_root).resolve(strict=True)
    except OSError as exc:
        raise InvocationContractError(
            "repository_unavailable",
            "The attached repository is unavailable on this host.",
        ) from exc
    _validate_repository_runtime_state(root)
    adapter = _platform_adapter_path()
    cache_key = (
        os.path.normcase(str(root)),
        _continuity_revision(root, adapter),
    )
    now = time.monotonic()
    with _INVOCATION_OPTIONS_CACHE_LOCK:
        cached = _INVOCATION_OPTIONS_CACHE.get(cache_key)
        if cached is not None and cached[0] > now:
            return deepcopy(cached[1])
        for key, (expires_at, _value) in list(_INVOCATION_OPTIONS_CACHE.items()):
            if expires_at <= now:
                _INVOCATION_OPTIONS_CACHE.pop(key, None)
    inventory = _run_json_command(root, ["-List"])
    if not _same_path(inventory.get("repoRoot", ""), root):
        raise InvocationContractError(
            "PDO_incompatible",
            "Repository continuity adapter root does not match the attachment.",
        )
    repo_id = str(inventory.get("repoId") or "").strip()
    if not repo_id:
        raise InvocationContractError(
            "PDO_incompatible", "Repository continuity adapter has no repo ID."
        )

    harnesses = inventory.get("harnessProfiles")
    if not isinstance(harnesses, list):
        raise InvocationContractError(
            "PDO_incompatible", "Repository harness profiles are invalid."
        )
    normalized_harnesses = [str(item or "").strip().casefold() for item in harnesses]
    if any(item not in _SUPPORTED_HARNESSES for item in normalized_harnesses):
        raise InvocationContractError(
            "PDO_incompatible", "Repository defines an unsupported harness profile."
        )
    if len(set(normalized_harnesses)) != len(normalized_harnesses):
        raise InvocationContractError("PDO_incompatible", "Repository repeats a harness profile.")

    raw_actors = inventory.get("actors")
    if not isinstance(raw_actors, list):
        raise InvocationContractError("PDO_incompatible", "Repository actors are invalid.")
    actors: list[dict[str, Any]] = []
    seen_actor_ids: set[str] = set()
    for raw_actor in raw_actors:
        actor = _validate_actor_inventory(raw_actor, root)
        if actor["actor_id"] in seen_actor_ids:
            raise InvocationContractError(
                "PDO_incompatible", "Repository repeats an actor identity."
            )
        seen_actor_ids.add(actor["actor_id"])
        actor_harnesses: list[dict[str, Any]] = []
        for harness in normalized_harnesses:
            available = False
            blocked_code: str | None = None
            blocked_reason: str | None = None
            try:
                _probe_adapter_contract(
                    root, actor_id=actor["actor_id"], harness_profile_id=harness,
                )
                available = True
            except InvocationContractError as exc:
                blocked_code = exc.code
                blocked_reason = exc.detail

            if harness == "grok-build" and not available:
                blocked_code = "continuity_adapter_unproven"
                blocked_reason = "Actor-scoped Grok Build continuity is not proven."
            models = (
                [
                    {
                        "model_profile_id": None,
                        "label": "Default",
                        "default": True,
                    }
                ]
                if available and harness == "codex"
                else []
            )
            actor_harnesses.append(
                {
                    "harness_profile_id": harness,
                    "label": "Codex" if harness == "codex" else "Grok Build",
                    "available": available,
                    "blocked_code": blocked_code,
                    "blocked_reason": blocked_reason,
                    "models": models,
                }
            )
        actors.append(
            {
                **actor,
                "continuity_status": "existing",
                "harnesses": actor_harnesses,
            }
        )
    result = {"continuity_status": "compatible", "actors": actors}
    with _INVOCATION_OPTIONS_CACHE_LOCK:
        if len(_INVOCATION_OPTIONS_CACHE) >= _INVOCATION_OPTIONS_CACHE_MAX_ENTRIES:
            oldest_key = min(
                _INVOCATION_OPTIONS_CACHE,
                key=lambda key: _INVOCATION_OPTIONS_CACHE[key][0],
            )
            _INVOCATION_OPTIONS_CACHE.pop(oldest_key, None)
        _INVOCATION_OPTIONS_CACHE[cache_key] = (
            now + _INVOCATION_OPTIONS_CACHE_TTL_SECONDS,
            deepcopy(result),
        )
    return result


def _validate_environment(
    raw_environment: Any,
    *,
    repository_root: Path,
    expected_memory_db: Any,
    actor_id: str,
    harness_profile_id: str,
    runtime_session_id: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    repository_public_id: str,
    model_profile_id: str | None,
) -> dict[str, str]:
    if not isinstance(raw_environment, dict):
        raise InvocationContractError("PDO_incompatible", "Adapter environment is invalid.")
    environment: dict[str, str] = {}
    for raw_key, raw_value in raw_environment.items():
        key = str(raw_key or "").strip()
        if key not in ALLOWED_ADAPTER_ENV:
            raise InvocationContractError(
                "PDO_incompatible", "Adapter environment contains a forbidden key."
            )
        if key.endswith("RUNTIME_ID") and key not in _RUNTIME_ALIAS_KEYS:
            raise InvocationContractError("PDO_incompatible", "Adapter runtime alias is forbidden.")
        if not isinstance(raw_value, (str, int, float, bool)):
            raise InvocationContractError(
                "PDO_incompatible", "Adapter environment value is invalid."
            )
        environment[key] = str(raw_value)

    for key in ("PDO_ACTOR_ID", "PDO_AGENT_ID"):
        if environment.get(key) != actor_id:
            raise InvocationContractError(
                "PDO_incompatible", "Adapter actor environment does not match."
            )
    if environment.get("PDO_HARNESS_PROFILE") != harness_profile_id:
        raise InvocationContractError(
            "PDO_incompatible", "Adapter harness environment does not match."
        )
    if not _same_path(environment.get("PDO_REPO_ROOT", ""), repository_root):
        raise InvocationContractError(
            "PDO_incompatible", "Adapter repository environment does not match."
        )
    for key in _RUNTIME_ALIAS_KEYS:
        if key in environment:
            environment[key] = runtime_session_id
    environment.update(
        {
            "PDO_ORGANIZATION_PUBLIC_ID": organization_public_id,
            "PDO_PROJECT_PUBLIC_ID": project_public_id,
            "PDO_SESSION_HASH": session_hash,
            "PDO_ACTOR_ID": actor_id,
            "PDO_HARNESS_PROFILE_ID": harness_profile_id,
            "PDO_MODEL_PROFILE_ID": model_profile_id or "",
            "PDO_RUNTIME_SESSION_ID": runtime_session_id,
            "PDO_REPOSITORY_PUBLIC_ID": repository_public_id,
        }
    )
    return environment


def _materialize_developer_instructions(
    raw_value: str,
    *,
    repository_root: Path,
    actor_id: str,
    actor_role: str | None,
) -> str:
    parsed_value: Any = None
    try:
        parsed_value = ast.literal_eval(raw_value)
    except (SyntaxError, ValueError):
        pass
    candidate_path = parsed_value if isinstance(parsed_value, str) else raw_value
    expected_path = repository_root / ".pdo" / "agents" / actor_id / "instructions.md"
    candidate = Path(candidate_path)
    expected_lexical = os.path.normcase(os.path.abspath(expected_path))
    candidate_lexical = os.path.normcase(os.path.abspath(candidate))
    protected_paths = (
        repository_root / ".pdo",
        repository_root / ".pdo" / "agents",
        repository_root / ".pdo" / "agents" / actor_id,
        expected_path,
    )
    is_instruction_path = (
        candidate.is_absolute()
        and candidate_lexical == expected_lexical
        and not any(
            path.is_symlink() or bool(getattr(os.path, "isjunction", lambda _path: False)(path))
            for path in protected_paths
        )
    )
    if is_instruction_path:
        instruction_text = _read_canonical_instruction_file(
            expected_path,
            agent_root=repository_root / ".pdo" / "agents" / actor_id,
        )
        if not instruction_text:
            raise InvocationContractError(
                "PDO_incompatible",
                "Codex repository instructions are empty.",
            )
        role = str(actor_role or "worker").strip().casefold() or "worker"
        return (
            f"You are durable actor {actor_id}, role {role}. "
            "Your repository-local instructions follow.\n\n"
            f"{instruction_text}"
        )
    raise InvocationContractError(
        "PDO_incompatible",
        "Codex identity instruction does not match the actor.",
    )


def _validate_codex_arguments(
    raw_arguments: Any,
    *,
    repository_root: Path,
    actor_id: str,
    actor_role: str | None,
    model_profile_id: str | None,
) -> tuple[str, ...]:
    if not isinstance(raw_arguments, list) or not all(
        isinstance(item, str) for item in raw_arguments
    ):
        raise InvocationContractError("PDO_incompatible", "Codex arguments are invalid.")
    if model_profile_id is not None:
        raise InvocationContractError(
            "native_model_profile_missing",
            "This Codex adapter currently exposes only its native default model.",
        )

    arguments = tuple(raw_arguments)
    normalized_arguments = list(arguments)
    normalized_role = str(actor_role or "worker").strip().casefold() or "worker"
    expected_profile = _CODEX_PROFILE_BY_ROLE.get(normalized_role)
    if expected_profile is None:
        raise InvocationContractError(
            "PDO_incompatible",
            "Codex actor role has no approved native profile.",
        )
    index = 0
    seen: set[str] = set()
    # Repository data cannot select an executable, environment or MCP server.
    # The runtime owner injects its scoped bridge after this validation.
    config_prefixes = {"developer_instructions="}
    required_configs = set(config_prefixes)
    while index < len(arguments):
        flag = arguments[index]
        if flag in {"-p", "--profile"}:
            if "profile" in seen or index + 1 >= len(arguments):
                raise InvocationContractError(
                    "PDO_incompatible", "Codex profile arguments are invalid."
                )
            profile = arguments[index + 1]
            if not _SAFE_PROFILE_RE.fullmatch(profile):
                raise InvocationContractError("PDO_incompatible", "Codex profile is invalid.")
            if profile not in {"default", expected_profile}:
                raise InvocationContractError(
                    "PDO_incompatible",
                    "Codex profile does not match the actor role.",
                )
            normalized_arguments[index + 1] = expected_profile
            seen.add("profile")
            index += 2
            continue
        if flag == "--enable":
            if "hooks" in seen or index + 1 >= len(arguments) or arguments[index + 1] != "hooks":
                raise InvocationContractError(
                    "PDO_incompatible", "Codex hooks arguments are invalid."
                )
            seen.add("hooks")
            index += 2
            continue
        if flag in {"-C", "--cd"}:
            if (
                "cwd" in seen
                or index + 1 >= len(arguments)
                or not _same_path(arguments[index + 1], repository_root)
            ):
                raise InvocationContractError(
                    "PDO_incompatible", "Codex working directory does not match the attachment."
                )
            seen.add("cwd")
            index += 2
            continue
        if flag in {"-c", "--config"}:
            if index + 1 >= len(arguments):
                raise InvocationContractError(
                    "PDO_incompatible", "Codex config argument is incomplete."
                )
            value = arguments[index + 1]
            prefix = next(
                (candidate for candidate in config_prefixes if value.startswith(candidate)), None
            )
            if prefix is None or prefix in seen:
                raise InvocationContractError(
                    "PDO_incompatible", "Codex config override is not approved."
                )
            if prefix == "developer_instructions=":
                developer_instructions = _materialize_developer_instructions(
                    value[len(prefix) :],
                    repository_root=repository_root,
                    actor_id=actor_id,
                    actor_role=actor_role,
                )
                normalized_arguments[index + 1] = f"{prefix}{json.dumps(developer_instructions)}"
            seen.add(prefix)
            index += 2
            continue
        if flag in {"-a", "--ask-for-approval"}:
            if (
                "approval" in seen
                or index + 1 >= len(arguments)
                or arguments[index + 1] not in {"untrusted", "on-request", "native"}
            ):
                raise InvocationContractError(
                    "PDO_incompatible", "Codex approval policy is not approved."
                )
            if arguments[index + 1] == "native":
                from app.wrappers.acpx_backend import _load_codex_profile
                try:
                    native = _load_codex_profile(expected_profile, os.environ)
                    approval = native.get("approval_policy", "on-request")
                    sandbox = native.get("sandbox_mode")
                    if approval not in {"never", "on-request", "untrusted", "on-failure"}:
                        raise ValueError()
                    if sandbox is not None and sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
                        raise ValueError()
                except ValueError:
                    raise InvocationContractError("PDO_incompatible", "The native Codex role configuration is unavailable.") from None
                normalized_arguments[index + 1] = approval
                if sandbox is not None:
                    normalized_arguments.extend(["-c", "sandbox_mode=" + json.dumps(sandbox)])
            seen.add("approval")
            index += 2
            continue
        raise InvocationContractError("PDO_incompatible", "Codex argument is not approved.")

    required = {"profile", "hooks", "cwd", "approval", *required_configs}
    if not required.issubset(seen):
        raise InvocationContractError(
            "continuity_adapter_unproven", "Codex actor continuity launch contract is incomplete."
        )
    return tuple(normalized_arguments)


def _validate_grok_arguments(
    raw_arguments: Any,
    *,
    repository_root: Path,
    actor_id: str,
    model_profile_id: str | None,
) -> tuple[str, ...]:
    del raw_arguments, repository_root, actor_id, model_profile_id
    raise InvocationContractError(
        "continuity_adapter_unproven",
        "Actor-scoped Grok Build continuity is not proven.",
    )


def _validate_adapter_contract(
    payload: dict[str, Any],
    *,
    repository_root: str | Path,
    repository_public_id: str,
    actor_id: str,
    harness_profile_id: str,
    model_profile_id: str | None,
    runtime_session_id: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
) -> ValidatedLaunchPlan:
    root = Path(repository_root).resolve()
    actor_id = str(actor_id or "").strip()
    harness = str(harness_profile_id or "").strip().casefold()
    if harness not in _SUPPORTED_HARNESSES:
        raise InvocationContractError("PDO_incompatible", "Harness profile is not supported.")
    if str(payload.get("actorId") or "") != actor_id:
        raise InvocationContractError(
            "PDO_incompatible", "Adapter actor does not match the request."
        )
    if str(payload.get("harnessProfile") or "").casefold() != harness:
        raise InvocationContractError(
            "PDO_incompatible", "Adapter harness does not match the request."
        )
    if not _same_path(payload.get("repoRoot", ""), root) or not _same_path(
        payload.get("workingDirectory", ""), root
    ):
        raise InvocationContractError(
            "PDO_incompatible", "Adapter working directory does not match the attachment."
        )
    expected_memory_db = root / ".pdo" / "agents" / actor_id / "memory.db"
    if not _same_path(payload.get("memoryDb", ""), expected_memory_db):
        raise InvocationContractError(
            "continuity_adapter_unproven", "Adapter continuity path does not match the actor."
        )

    adapter = str(payload.get("harnessAdapter") or "").strip().casefold()
    expected_adapter = "codex" if harness == "codex" else "grok"
    if adapter != expected_adapter:
        raise InvocationContractError(
            "PDO_incompatible", "Adapter provider does not match the harness."
        )
    executable_raw = str(payload.get("executable") or "").strip()
    executable = Path(executable_raw)
    if not executable.is_absolute() or not executable.is_file():
        raise InvocationContractError(
            "PDO_incompatible", "Adapter provider executable is unavailable."
        )
    expected_leaves = {"codex.exe", "codex.cmd"} if adapter == "codex" else {"grok.exe"}
    if executable.name.casefold() not in expected_leaves:
        raise InvocationContractError(
            "PDO_incompatible", "Adapter provider executable is not approved."
        )

    if adapter == "codex":
        arguments = _validate_codex_arguments(
            payload.get("arguments"),
            repository_root=root,
            actor_id=actor_id,
            actor_role=str(payload.get("role") or "").strip() or None,
            model_profile_id=model_profile_id,
        )
    else:
        arguments = _validate_grok_arguments(
            payload.get("arguments"),
            repository_root=root,
            actor_id=actor_id,
            model_profile_id=model_profile_id,
        )
    environment = _validate_environment(
        payload.get("environment"),
        repository_root=root,
        expected_memory_db=payload.get("memoryDb"),
        actor_id=actor_id,
        harness_profile_id=harness,
        runtime_session_id=runtime_session_id,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        session_hash=session_hash,
        repository_public_id=repository_public_id,
        model_profile_id=model_profile_id,
    )
    return ValidatedLaunchPlan(
        actor_id=actor_id,
        actor_slot=str(payload.get("slot") or "").strip() or None,
        actor_role=str(payload.get("role") or "").strip() or None,
        harness_profile_id=harness,
        model_profile_id=model_profile_id,
        provider_base=adapter,
        provider_executable=executable,
        project_dir=root,
        provider_args=arguments,
        environment=environment,
    )


def validate_adapter_launch_plan(
    payload: dict[str, Any],
    *,
    repository_root: str | Path,
    repository_public_id: str,
    actor_id: str,
    harness_profile_id: str,
    model_profile_id: str | None,
    runtime_session_id: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    memory_organization_id: str | None = None,
    memory_project_id: str | None = None,
    memory_chat_id: str | None = None,
) -> ValidatedLaunchPlan:
    # Real launches always compose the authorized memory binding after the
    # platform command contract passes. Capability discovery uses the pure
    # contract validator directly and cannot mint a runtime capability.
    plan = _validate_adapter_contract(
        payload, repository_root=repository_root, repository_public_id=repository_public_id,
        actor_id=actor_id, harness_profile_id=harness_profile_id, model_profile_id=model_profile_id,
        runtime_session_id=runtime_session_id, organization_public_id=organization_public_id,
        project_public_id=project_public_id, session_hash=session_hash,
    )
    root, actor_id, adapter = plan.project_dir, plan.actor_id, plan.provider_base
    expected_memory_db = root / ".pdo" / "agents" / actor_id / "memory.db"
    environment, arguments = dict(plan.environment), plan.provider_args
    if adapter == "codex" and os.environ.get("PDO_LIA_MEMORY_COMMAND", "").strip():
        from app.private_memory_mcp import BINDING_ENV, BRIDGE_ENV_KEYS, issue_binding
        from app.product_memory import ProductMemoryError

        try:
            state = load_pdo_repository_state(root)
            if (state.manifest["organization_public_id"] != organization_public_id
                    or state.manifest["project_public_id"] != project_public_id
                    or not any(bundle.agent_id == actor_id and bundle.memory_db_path == expected_memory_db
                               for bundle in state.agents)):
                raise ValueError()
            access_file = os.environ["PDO_LIA_MEMORY_ACCESS_FILE"]
            environment[BINDING_ENV] = issue_binding({
                "version": 1, "organization_id": memory_organization_id,
                "project_id": memory_project_id, "chat_id": memory_chat_id,
                "actor_id": actor_id, "organization_public_id": organization_public_id,
                "project_public_id": project_public_id,
                "repository_id": state.manifest["repository_id"],
                "repository_root": str(root), "database": str(expected_memory_db),
                "runtime_id": runtime_session_id,
            }, access_file=access_file)
            for key in ("PDO_LIA_MEMORY_ACCESS_FILE", "PDO_LIA_MEMORY_COMMAND", "TSX_TSCONFIG_PATH"):
                if os.environ.get(key):
                    environment[key] = os.environ[key]
        except (KeyError, ValueError, PdoRepositoryError, ProductMemoryError):
            raise InvocationContractError("continuity_adapter_unproven", "The authorized private memory binding is unavailable.") from None
        memory_config = {
            "command": str(Path(sys.executable).resolve()),
            "args": [str(Path(__file__).with_name("private_memory_mcp.py").resolve())],
            "env_vars": list(BRIDGE_ENV_KEYS), "startup_timeout_sec": 120,
            "tool_timeout_sec": 180, "required": True,
        }
        arguments += tuple(item for key, value in memory_config.items()
                           for item in ("-c", "mcp_servers.agent-private-memory." + key + "=" + json.dumps(value)))
    return replace(plan, provider_args=arguments, environment=environment)


def _probe_adapter_contract(repository_root: Path, *, actor_id: str, harness_profile_id: str) -> None:
    """Read-only launcher availability; never a memory grant or launch plan."""
    if harness_profile_id == "grok-build":
        _validate_grok_arguments([], repository_root=repository_root, actor_id=actor_id, model_profile_id=None)
    payload = _run_json_command(
        repository_root, ["-Actor", actor_id, "-HarnessProfile", harness_profile_id, "-BuildLaunchOnly"],
    )
    _validate_adapter_contract(
        payload, repository_root=repository_root, repository_public_id="options-probe",
        actor_id=actor_id, harness_profile_id=harness_profile_id, model_profile_id=None,
        runtime_session_id="options-probe", organization_public_id="options-probe",
        project_public_id="options-probe", session_hash="options-probe",
    )


def resolve_adapter_launch_plan(
    repository_root: str | Path,
    *,
    repository_public_id: str,
    actor_id: str,
    harness_profile_id: str,
    model_profile_id: str | None,
    runtime_session_id: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    memory_organization_id: str | None = None,
    memory_project_id: str | None = None,
    memory_chat_id: str | None = None,
) -> ValidatedLaunchPlan:
    root = Path(repository_root).resolve()
    harness = str(harness_profile_id or "").strip().casefold()
    if harness == "grok-build":
        raise InvocationContractError(
            "continuity_adapter_unproven",
            "Actor-scoped Grok Build continuity is not proven.",
        )
    if model_profile_id is not None:
        raise InvocationContractError(
            "native_model_profile_missing",
            "The selected native model profile is unavailable.",
        )
    payload = _run_json_command(
        root,
        [
            "-Actor",
            actor_id,
            "-HarnessProfile",
            harness,
            "-BuildLaunchOnly",
        ],
    )
    return validate_adapter_launch_plan(
        payload,
        repository_root=root,
        repository_public_id=repository_public_id,
        actor_id=actor_id,
        harness_profile_id=harness,
        model_profile_id=model_profile_id,
        runtime_session_id=runtime_session_id,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        session_hash=session_hash,
        memory_organization_id=memory_organization_id,
        memory_project_id=memory_project_id,
        memory_chat_id=memory_chat_id,
    )
