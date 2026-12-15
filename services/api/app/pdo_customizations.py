"""Safe, project-local customization inventory derived from validated ``.pdo`` state.

This module returns metadata only. It never reads customization file bodies or
opens per-agent memory databases. PostgreSQL remains outside this content path.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
from typing import Literal, NoReturn

from app.pdo_repository import (
    PdoAgentBundle,
    PdoRepositoryError,
    load_pdo_repository_state,
)

CustomizationSectionId = Literal[
    "overview",
    "agents",
    "skills",
    "instructions",
    "memory",
    "hooks",
    "mcp",
    "plugins",
    "tools",
    "harness",
]
CustomizationOrigin = Literal["pdo-agent", "pdo-project", "agent-declaration"]

CUSTOMIZATION_SECTION_IDS: tuple[CustomizationSectionId, ...] = (
    "overview",
    "agents",
    "skills",
    "instructions",
    "memory",
    "hooks",
    "mcp",
    "plugins",
    "tools",
    "harness",
)
_SECTION_LABELS: dict[CustomizationSectionId, str] = {
    "overview": "Overview",
    "agents": "Agents",
    "skills": "Skills",
    "instructions": "Instructions",
    "memory": "Memory",
    "hooks": "Hooks",
    "mcp": "MCP Servers",
    "plugins": "Plugins",
    "tools": "Tools",
    "harness": "Harness",
}
_UNSUPPORTED_MESSAGES: dict[CustomizationSectionId, str] = {
    "mcp": "PDO does not yet define a canonical project-local MCP server schema.",
    "plugins": "PDO does not yet define a canonical project-local plugin schema.",
}
_MAX_CUSTOMIZATION_ITEMS = 1000
_MAX_CUSTOMIZATION_DEPTH = 8
_MAX_CUSTOMIZATION_SCAN_NODES = 5000


def _raise_limit_exceeded(detail: str) -> NoReturn:
    raise PdoRepositoryError("pdo_customization_limit_exceeded", detail)


def _bounded_items(
    items: tuple[ProjectCustomizationItem, ...],
) -> tuple[ProjectCustomizationItem, ...]:
    if len(items) > _MAX_CUSTOMIZATION_ITEMS:
        _raise_limit_exceeded("The project customization inventory is too large.")
    return items


@dataclass(frozen=True)
class ProjectCustomizationItem:
    id: str
    name: str
    description: str
    group: str
    origin: CustomizationOrigin
    relative_path: str | None = None
    agent_public_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectCustomizationSection:
    id: CustomizationSectionId
    label: str
    supported: bool
    can_create: bool
    can_update: bool
    can_delete: bool
    items: tuple[ProjectCustomizationItem, ...]
    message: str | None = None

    @property
    def count(self) -> int:
        return len(self.items)


def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(callable(is_junction) and is_junction())
    except OSError as exc:
        raise PdoRepositoryError(
            "pdo_customization_path_unsafe",
            "A project customization path is unsafe.",
        ) from exc


def _assert_within_pdo(pdo_root: Path, candidate: Path) -> Path:
    try:
        resolved_root = pdo_root.resolve(strict=True)
        resolved_candidate = candidate.resolve(strict=True)
        common = Path(os.path.commonpath((str(resolved_root), str(resolved_candidate))))
    except (OSError, RuntimeError, ValueError) as exc:
        raise PdoRepositoryError(
            "pdo_customization_path_unsafe",
            "A project customization path is unsafe.",
        ) from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(resolved_root)):
        raise PdoRepositoryError(
            "pdo_customization_path_unsafe",
            "A project customization path escapes the project PDO directory.",
        )
    return resolved_candidate


def _safe_files(pdo_root: Path, source_root: Path) -> tuple[Path, ...]:
    """Return bounded regular files without following any indirection."""

    if _is_link_or_junction(source_root):
        raise PdoRepositoryError(
            "pdo_customization_path_unsafe",
            "A project customization path is unsafe.",
        )
    if not source_root.exists():
        _assert_within_pdo(pdo_root, source_root.parent)
        return ()
    _assert_within_pdo(pdo_root, source_root)
    stack: list[tuple[Path, int]] = [(source_root, 0)]
    files: list[Path] = []
    scanned_nodes = 0
    while stack:
        directory, depth = stack.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda path: path.name.casefold())
        except OSError as exc:
            raise PdoRepositoryError(
                "pdo_repository_unavailable",
                "Project customization metadata is unavailable.",
            ) from exc
        child_directories: list[Path] = []
        for path in entries:
            scanned_nodes += 1
            if scanned_nodes > _MAX_CUSTOMIZATION_SCAN_NODES:
                _raise_limit_exceeded(
                    "The project customization tree contains too many entries."
                )
            if _is_link_or_junction(path):
                raise PdoRepositoryError(
                    "pdo_customization_path_unsafe",
                    "A project customization path is unsafe.",
                )
            _assert_within_pdo(pdo_root, path)
            try:
                mode = path.lstat().st_mode
            except OSError as exc:
                raise PdoRepositoryError(
                    "pdo_repository_unavailable",
                    "Project customization metadata is unavailable.",
                ) from exc
            if stat.S_ISDIR(mode):
                if depth >= _MAX_CUSTOMIZATION_DEPTH:
                    _raise_limit_exceeded("The project customization tree is too deep.")
                child_directories.append(path)
                continue
            if not stat.S_ISREG(mode):
                raise PdoRepositoryError(
                    "pdo_customization_path_unsafe",
                    "A project customization path is not a regular file.",
                )
            files.append(path)
            if len(files) > _MAX_CUSTOMIZATION_ITEMS:
                _raise_limit_exceeded(
                    "The project customization inventory is too large."
                )
        for child in reversed(child_directories):
            stack.append((child, depth + 1))
    return tuple(sorted(files, key=lambda path: path.relative_to(pdo_root).as_posix().casefold()))


def _relative_path(pdo_root: Path, path: Path) -> str:
    _assert_within_pdo(pdo_root, path)
    return path.relative_to(pdo_root).as_posix()


def _agent_label(bundle: PdoAgentBundle) -> str:
    return str(bundle.manifest.get("label") or bundle.manifest.get("name") or bundle.agent_id)


def _stable_declaration_id(kind: str, value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"declared-{kind}:{digest}"


def _declared_items(
    bundles: tuple[PdoAgentBundle, ...],
    *,
    field: Literal["skills", "tools"],
) -> tuple[ProjectCustomizationItem, ...]:
    declared_by: dict[str, set[str]] = {}
    for bundle in bundles:
        for raw in bundle.manifest.get(field, []):
            value = str(raw).strip()
            if value:
                agent_ids = declared_by.get(value)
                if agent_ids is None:
                    if len(declared_by) >= _MAX_CUSTOMIZATION_ITEMS:
                        _raise_limit_exceeded(
                            "The project customization inventory is too large."
                        )
                    agent_ids = set()
                    declared_by[value] = agent_ids
                agent_ids.add(bundle.agent_id)
    kind = "skill" if field == "skills" else "tool"
    items = []
    for name, agent_ids in declared_by.items():
        ordered_ids = tuple(sorted(agent_ids))
        noun = "agent" if len(ordered_ids) == 1 else "agents"
        items.append(
            ProjectCustomizationItem(
                id=_stable_declaration_id(kind, name),
                name=name,
                description=f"Declared by {len(ordered_ids)} project {noun}",
                group="Agent declarations",
                origin="agent-declaration",
                agent_public_ids=ordered_ids,
            )
        )
    return tuple(sorted(items, key=lambda item: (item.name.casefold(), item.id)))


def _section(
    section_id: CustomizationSectionId,
    items: tuple[ProjectCustomizationItem, ...] = (),
    *,
    supported: bool = True,
    can_create: bool = False,
    message: str | None = None,
) -> ProjectCustomizationSection:
    return ProjectCustomizationSection(
        id=section_id,
        label=_SECTION_LABELS[section_id],
        supported=supported,
        can_create=can_create,
        can_update=False,
        can_delete=False,
        items=items,
        message=message,
    )


def read_project_customization_sections(
    repository_root: str | Path,
) -> tuple[ProjectCustomizationSection, ...]:
    """Read every supported section from one already-initialized project ``.pdo``."""

    state = load_pdo_repository_state(repository_root)
    pdo_root = state.pdo_root
    bundles = state.agents
    if len(bundles) > _MAX_CUSTOMIZATION_ITEMS:
        _raise_limit_exceeded("The project customization inventory is too large.")

    agents = _section(
        "agents",
        tuple(
            ProjectCustomizationItem(
                id=f"agent:{bundle.agent_id}",
                name=_agent_label(bundle),
                description=(
                    f"{bundle.manifest['role']} · "
                    f"{bundle.manifest['provider']}/{bundle.manifest['model']}"
                ),
                group=(
                    "Project"
                    if bundle.manifest.get("lifecycle_state") == "published"
                    else "Drafts"
                ),
                origin="pdo-agent",
                relative_path=_relative_path(pdo_root, bundle.manifest_path),
                agent_public_ids=(bundle.agent_id,),
            )
            for bundle in bundles
        ),
        can_create=True,
    )

    project_skills = tuple(
        ProjectCustomizationItem(
            id=f"project-skill:{_relative_path(pdo_root, path)}",
            name=path.parent.relative_to(pdo_root / "skills").as_posix(),
            description=f"Project skill at {_relative_path(pdo_root, path)}",
            group="Project",
            origin="pdo-project",
            relative_path=_relative_path(pdo_root, path),
        )
        for path in _safe_files(pdo_root, pdo_root / "skills")
        if path.name.casefold() == "skill.md"
    )
    skills = _section(
        "skills",
        _bounded_items(
            tuple(
                sorted(
                    (*project_skills, *_declared_items(bundles, field="skills")),
                    key=lambda item: (item.name.casefold(), item.origin, item.id),
                )
            )
        ),
    )

    instructions = _section(
        "instructions",
        tuple(
            ProjectCustomizationItem(
                id=f"instructions:{bundle.agent_id}",
                name=_agent_label(bundle),
                description=f"Instructions for {_agent_label(bundle)}",
                group="Agents",
                origin="pdo-agent",
                relative_path=_relative_path(pdo_root, bundle.instructions_path),
                agent_public_ids=(bundle.agent_id,),
            )
            for bundle in bundles
        ),
    )

    memory = _section(
        "memory",
        tuple(
            ProjectCustomizationItem(
                id=f"memory:{bundle.agent_id}",
                name=_agent_label(bundle),
                description=f"Private memory home for {_agent_label(bundle)}",
                group="Agents",
                origin="pdo-agent",
                relative_path=_relative_path(pdo_root, bundle.memory_db_path),
                agent_public_ids=(bundle.agent_id,),
            )
            for bundle in bundles
        ),
    )

    hooks = _section(
        "hooks",
        tuple(
            ProjectCustomizationItem(
                id=f"hook:{_relative_path(pdo_root, path)}",
                name=path.relative_to(pdo_root / "hooks").as_posix(),
                description="Project hook resource",
                group="Project",
                origin="pdo-project",
                relative_path=_relative_path(pdo_root, path),
            )
            for path in _safe_files(pdo_root, pdo_root / "hooks")
        ),
    )

    mcp = _section(
        "mcp",
        supported=False,
        message=_UNSUPPORTED_MESSAGES["mcp"],
    )
    plugins = _section(
        "plugins",
        supported=False,
        message=_UNSUPPORTED_MESSAGES["plugins"],
    )
    tools = _section("tools", _declared_items(bundles, field="tools"))
    harness = _section(
        "harness",
        tuple(
            ProjectCustomizationItem(
                id=f"harness:{bundle.agent_id}",
                name=_agent_label(bundle),
                description=(
                    f"{bundle.manifest['harness']['cli_base']} · "
                    f"{bundle.manifest['harness']['launch_profile_id']} · "
                    f"{bundle.manifest['harness']['transport']}"
                ),
                group="Agents",
                origin="pdo-agent",
                relative_path=_relative_path(pdo_root, bundle.manifest_path),
                agent_public_ids=(bundle.agent_id,),
            )
            for bundle in bundles
        ),
    )

    detail_sections = (
        agents,
        skills,
        instructions,
        memory,
        hooks,
        mcp,
        plugins,
        tools,
        harness,
    )
    overview = _section(
        "overview",
        tuple(
            ProjectCustomizationItem(
                id=f"overview:{section.id}",
                name=section.label,
                description=(
                    section.message
                    if not section.supported and section.message
                    else f"{section.count} configured"
                ),
                group="Project",
                origin="pdo-project",
            )
            for section in detail_sections
        ),
    )
    return (overview, *detail_sections)


def read_project_customization_section(
    repository_root: str | Path,
    section: CustomizationSectionId | str,
) -> ProjectCustomizationSection:
    """Read one section without changing repository state."""

    if section not in CUSTOMIZATION_SECTION_IDS:
        raise PdoRepositoryError(
            "pdo_customization_section_not_found",
            "The requested project customization section does not exist.",
        )
    return next(
        candidate
        for candidate in read_project_customization_sections(repository_root)
        if candidate.id == section
    )
