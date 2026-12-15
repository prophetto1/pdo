#!/usr/bin/env python3
"""Generate PDO's finite speech catalog and pinned Pipecat TTS inventory.

The generator is intentionally build-time only. It reads committed metadata and
reviewed implementation bytes; it never imports a provider module or performs a
network request.  The executable provider catalog remains finite: the broader
Pipecat inventory is descriptive custody metadata until a reviewed static adapter
is explicitly packaged.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "services/api/app/catalogs"
MODELS_MANIFEST = REPO_ROOT / "packages/provider-catalog/generated/manifest.json"
PIPECAT_CUSTODY = REPO_ROOT / "services/api/third_party/pipecat"
TTS_SOURCE_INVENTORY = PIPECAT_CUSTODY / "tts-services.source.json"
TTS_CATALOG_PROVENANCE = PIPECAT_CUSTODY / "TTS_CATALOG_PROVENANCE.json"
PIPECAT_DOCS_LICENSE = PIPECAT_CUSTODY / "LICENSE.docs.txt"
TTS_CONSTRUCTOR_CASES = (
    REPO_ROOT / "services/api/tests/fixtures/voice/tts-service-constructor-cases.v1.json"
)
PIPECAT_VERSION = "1.7.0"
PIPECAT_COMMIT = "c49bf69df42f235c125a2602fbfe8aec005b02e9"
PIPECAT_LATER_COMMIT = "e4b50d0f9f00e456b7ea96c70186cf19edbf883d"
PIPECAT_DOCS_COMMIT = "e8320e5e57089ac3cd04b8981671b02c5158d6fd"
PIPECAT_REPOSITORY = "https://github.com/pipecat-ai/pipecat"
PIPECAT_DOCS_REPOSITORY = "https://github.com/pipecat-ai/pipecat-docs"
INVENTORY_SCHEMA_VERSION = "pdo.pipecat-tts-inventory.v1"
EXPECTED_RELEASE_MODULES = 34
EXPECTED_RELEASE_CONCRETE_CLASSES = 49
EXPECTED_LATER_MODULES = 35
EXPECTED_DOC_PAGES = 51
EXPECTED_EXTERNAL_IDENTITIES = 54
EXPECTED_PDO_LOCAL_IDENTITIES = 1
_NON_CONCRETE_TTS_CLASSES = frozenset({"AzureBaseTTSService", "GoogleBaseTTSService"})
_DOCS_ONLY_IDENTITIES = frozenset(
    {
        "deepdub",
        "floe",
        "gandr",
        "gnani",
        "hakim",
        "lokutor",
        "murf",
        "quickdial",
        "respeecher",
        "rumik",
        "simplismart",
        "slng",
        "sonex",
        "supertonic",
        "tts-cache",
        "typecast",
        "upliftai",
        "voiceai",
        "xtts-vllm",
    }
)
_SOURCE_VARIANT_IDENTITIES = frozenset(
    {"deepgram.flux", "deepgram.sagemaker", "nvidia.sagemaker"}
)
_INTEGRATION_DISPOSITIONS = frozenset(
    {
        "factory_mapped",
        "upstream_unreleased",
        "community_review_required",
        "addon_not_provider",
        "deprecated",
        "rejected",
        "not_live_compatible",
    }
)
RUNTIME_SOURCES = {
    "pipecat.soniox.stt": (
        "services/api/app/voice_runtime/contracts.py",
        "services/api/app/voice_runtime/service_factory.py",
        "services/api/app/voice_runtime/soniox.py",
    ),
    "pipecat.cartesia.tts": (
        "services/api/app/voice_runtime/cartesia.py",
        "services/api/app/voice_runtime/contracts.py",
        "services/api/app/voice_runtime/service_factory.py",
    ),
}
VOICE_IDS = (
    "71a7ad14-091c-4e8e-a314-022ece01c121",
    "7cf0e2b1-8daf-4fe4-89ad-f6039398f359",
    "c45bc5ec-dc68-4feb-8829-6e6b2748095d",
)


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _stable_bytes(payload: object) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _git_bytes(repository: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repository.resolve()), *arguments],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"pinned Git read failed: {detail or arguments[0]}")
    return result.stdout


def _git_text(repository: Path, *arguments: str) -> str:
    return _git_bytes(repository, *arguments).decode("utf-8")


def _git_object_exists(repository: Path, revision: str) -> None:
    _git_bytes(repository, "cat-file", "-e", f"{revision}^{{commit}}")


def _git_paths(repository: Path, revision: str, prefix: str) -> list[str]:
    return sorted(
        value
        for value in _git_text(
            repository,
            "ls-tree",
            "-r",
            "--name-only",
            revision,
            "--",
            prefix,
        ).splitlines()
        if value
    )


def _git_blob(repository: Path, revision: str, source_path: str) -> dict[str, str]:
    payload = _git_bytes(repository, "show", f"{revision}:{source_path}")
    return {
        "git_blob": _git_text(repository, "rev-parse", f"{revision}:{source_path}").strip(),
        "sha256": _sha256_bytes(payload),
    }


def _source_identity(source_path: str) -> tuple[str, str]:
    prefix = "src/pipecat/services/"
    suffix = "/tts.py"
    if not source_path.startswith(prefix) or not source_path.endswith(suffix):
        raise RuntimeError(f"unexpected Pipecat TTS source path: {source_path}")
    raw = source_path[len(prefix) : -len(suffix)].replace("/", ".")
    return raw.replace("_", "-"), raw


def _docs_identity(source_path: str) -> tuple[str, str]:
    raw = Path(source_path).stem
    return raw.replace("_", "-"), raw


def _class_bases(node: ast.ClassDef) -> list[str]:
    output: list[str] = []
    for base in node.bases:
        try:
            output.append(ast.unparse(base))
        except Exception:
            output.append("unknown")
    return output


def _constructor_parameters(node: ast.ClassDef) -> list[str]:
    constructor = next(
        (
            item
            for item in node.body
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and item.name == "__init__"
        ),
        None,
    )
    if constructor is None:
        return []
    parameters = [
        argument.arg
        for argument in [
            *constructor.args.posonlyargs,
            *constructor.args.args,
            *constructor.args.kwonlyargs,
        ]
        if argument.arg not in {"self", "cls"}
    ]
    if constructor.args.vararg is not None:
        parameters.append(f"*{constructor.args.vararg.arg}")
    if constructor.args.kwarg is not None:
        parameters.append(f"**{constructor.args.kwarg.arg}")
    return parameters


def _adapter_kind(
    identity_id: str,
    class_name: str,
    bases: list[str],
    class_source: str,
) -> str:
    lowered = class_source.casefold()
    if identity_id.endswith(".flux"):
        return "flux"
    if identity_id.endswith(".sagemaker"):
        return "sagemaker"
    if "nonjson" in class_name.casefold():
        return "non_json_http"
    if "http" in class_name.casefold():
        return "http"
    if identity_id in {"kokoro", "piper", "pocket-tts", "xtts"}:
        return "local"
    if any("Websocket" in base for base in bases) or "websocket" in lowered:
        return "websocket"
    if "grpc" in lowered:
        return "provider_sdk"
    if "aiohttp" in lowered or ".post(" in lowered or "httpx" in lowered:
        return "http"
    return "provider_sdk"


def _constructor_disposition(identity_id: str, class_name: str) -> tuple[str, str]:
    if identity_id == "cartesia" and class_name == "CartesiaTTSService":
        return "factory_mapped", "voice.factory_mapped"
    if identity_id == "xtts":
        return "deprecated", "voice.adapter_deprecated"
    if identity_id == "speechify":
        return "upstream_unreleased", "voice.upstream_unreleased"
    if identity_id.endswith(".sagemaker"):
        return "not_live_compatible", "voice.external_endpoint_not_approved"
    return "rejected", "voice.adapter_not_approved"


def _source_classes(identity_id: str, source_path: str, source: str) -> list[dict[str, object]]:
    tree = ast.parse(source, filename=source_path)
    module_name = source_path.removeprefix("src/").removesuffix(".py").replace("/", ".")
    classes: list[dict[str, object]] = []
    for node in tree.body:
        if (
            not isinstance(node, ast.ClassDef)
            or not node.name.endswith("TTSService")
            or node.name in _NON_CONCRETE_TTS_CLASSES
        ):
            continue
        bases = _class_bases(node)
        class_source = ast.get_source_segment(source, node) or ""
        disposition, reason_code = _constructor_disposition(identity_id, node.name)
        row: dict[str, object] = {
            "adapter_kind": _adapter_kind(identity_id, node.name, bases, class_source),
            "bases": bases,
            "class_name": node.name,
            "constructor_parameters": _constructor_parameters(node),
            "disposition": disposition,
            "fully_qualified_name": f"{module_name}.{node.name}",
            "reason_code": reason_code,
        }
        if disposition == "factory_mapped":
            row["adapter_id"] = "pipecat.cartesia.tts"
            row["service_id"] = "cartesia.websocket-tts"
        classes.append(row)
    return sorted(classes, key=lambda item: str(item["fully_qualified_name"]).encode("utf-8"))


def _docs_facts(source_path: str, source: str) -> dict[str, object]:
    title_match = re.search(r'^sidebarTitle:\s*["\']?([^"\'\n]+)', source, re.MULTILINE)
    if title_match is None:
        title_match = re.search(r'^title:\s*["\']?([^"\'\n]+)', source, re.MULTILINE)
    display_name = (title_match.group(1) if title_match else Path(source_path).stem).strip()
    display_name = re.sub(r"\s+Text-to-Speech$", "", display_name, flags=re.IGNORECASE)
    maintainer_match = re.search(r'maintainer="([^"]+)"', source)
    setup_match = re.search(
        r"(?:uv add|pip install)\s+([^\n`]+)",
        source,
        re.IGNORECASE,
    )
    return {
        "community_maintained": "CommunityMaintained" in source,
        "display_name": display_name[:128],
        "maintainer": (maintainer_match.group(1) if maintainer_match else "pipecat-ai")[:128],
        "setup_reference": setup_match.group(0).strip()[:300] if setup_match else None,
    }


def _dependency_profiles(identity_id: str, optional_dependencies: set[str]) -> list[str]:
    candidates = [identity_id.split(".", 1)[0]]
    if identity_id.endswith(".sagemaker"):
        candidates.append("sagemaker")
    return sorted({item for item in candidates if item in optional_dependencies})


def _identity_disposition(identity_id: str, *, release_present: bool) -> tuple[str, str, str]:
    if identity_id == "cartesia":
        return "factory_mapped", "core", "voice.factory_mapped"
    if identity_id == "speechify":
        return "upstream_unreleased", "upstream_unreleased", "voice.upstream_unreleased"
    if identity_id == "tts-cache":
        return "addon_not_provider", "addon", "voice.addon_not_provider"
    if identity_id == "xtts":
        return "deprecated", "deprecated", "voice.adapter_deprecated"
    if not release_present:
        return (
            "community_review_required",
            "community",
            "voice.community_review_required",
        )
    if identity_id.endswith(".sagemaker"):
        return (
            "not_live_compatible",
            "rejected",
            "voice.external_endpoint_not_approved",
        )
    return "rejected", "rejected", "voice.adapter_not_approved"


def _build_pinned_inventory(pipecat_repo: Path, docs_repo: Path) -> dict[str, object]:
    _git_object_exists(pipecat_repo, PIPECAT_COMMIT)
    _git_object_exists(pipecat_repo, PIPECAT_LATER_COMMIT)
    _git_object_exists(docs_repo, PIPECAT_DOCS_COMMIT)

    release_paths = [
        value
        for value in _git_paths(pipecat_repo, PIPECAT_COMMIT, "src/pipecat/services")
        if value.endswith("/tts.py")
    ]
    later_paths = [
        value
        for value in _git_paths(pipecat_repo, PIPECAT_LATER_COMMIT, "src/pipecat/services")
        if value.endswith("/tts.py")
    ]
    docs_paths = [
        value
        for value in _git_paths(
            docs_repo,
            PIPECAT_DOCS_COMMIT,
            "api-reference/server/services/tts",
        )
        if value.endswith(".mdx")
    ]
    release_by_id = {_source_identity(path)[0]: path for path in release_paths}
    later_by_id = {_source_identity(path)[0]: path for path in later_paths}
    docs_by_id = {_docs_identity(path)[0]: path for path in docs_paths}
    identities = sorted(set(later_by_id) | set(docs_by_id), key=lambda value: value.encode())

    if len(release_paths) != EXPECTED_RELEASE_MODULES:
        raise RuntimeError("Pipecat release TTS module count drifted")
    if len(later_paths) != EXPECTED_LATER_MODULES:
        raise RuntimeError("Pipecat later-source TTS module count drifted")
    if len(docs_paths) != EXPECTED_DOC_PAGES:
        raise RuntimeError("Pipecat docs TTS page count drifted")
    if len(identities) != EXPECTED_EXTERNAL_IDENTITIES:
        raise RuntimeError("Pipecat TTS identity count drifted")
    if set(docs_by_id) - set(later_by_id) != _DOCS_ONLY_IDENTITIES:
        raise RuntimeError("Pipecat docs-only TTS identities drifted")
    if set(later_by_id) - set(docs_by_id) != _SOURCE_VARIANT_IDENTITIES:
        raise RuntimeError("Pipecat source-only TTS variants drifted")

    pyproject = tomllib.loads(_git_text(pipecat_repo, "show", f"{PIPECAT_COMMIT}:pyproject.toml"))
    optional_dependencies = set(pyproject.get("project", {}).get("optional-dependencies", {}))
    rows: list[dict[str, object]] = []
    release_class_count = 0
    for identity_id in identities:
        release_path = release_by_id.get(identity_id)
        later_path = later_by_id.get(identity_id)
        docs_path = docs_by_id.get(identity_id)
        source_path = release_path or later_path
        source_text = (
            _git_text(
                pipecat_repo,
                "show",
                f"{PIPECAT_COMMIT if release_path else PIPECAT_LATER_COMMIT}:{source_path}",
            )
            if source_path
            else ""
        )
        classes = _source_classes(identity_id, source_path, source_text) if source_path else []
        if release_path:
            release_class_count += len(classes)
        docs_text = (
            _git_text(docs_repo, "show", f"{PIPECAT_DOCS_COMMIT}:{docs_path}")
            if docs_path
            else ""
        )
        docs_facts = _docs_facts(docs_path, docs_text) if docs_path else None
        disposition, tier, reason_code = _identity_disposition(
            identity_id,
            release_present=release_path is not None,
        )
        if disposition not in _INTEGRATION_DISPOSITIONS:
            raise RuntimeError(f"unknown integration disposition: {disposition}")
        display_name = (
            str(docs_facts["display_name"])
            if docs_facts is not None
            else identity_id.replace(".", " ").replace("-", " ").title()
        )
        aliases = sorted(
            {
                *([_source_identity(source_path)[1]] if source_path else []),
                *([_docs_identity(docs_path)[1]] if docs_path else []),
            },
            key=lambda value: value.encode(),
        )
        row: dict[str, object] = {
            "aliases": aliases,
            "classes": classes,
            "dependency_profiles": _dependency_profiles(identity_id, optional_dependencies),
            "display_name": display_name,
            "docs_present": docs_path is not None,
            "factory_adapter_ids": ["pipecat.cartesia.tts"]
            if identity_id == "cartesia"
            else [],
            "factory_mapped": identity_id == "cartesia",
            "identity_id": identity_id,
            "identity_kind": "addon" if identity_id == "tts-cache" else "provider",
            "integration_disposition": disposition,
            "later_source_present": later_path is not None,
            "maintainer": (
                str(docs_facts["maintainer"])
                if docs_facts is not None
                else "pipecat-ai"
            ),
            "packaged": identity_id == "cartesia",
            "reason_code": reason_code,
            "release_present": release_path is not None,
            "tier": tier,
        }
        if release_path:
            row["release_source"] = {
                "path": release_path,
                **_git_blob(pipecat_repo, PIPECAT_COMMIT, release_path),
            }
        if later_path:
            row["later_source"] = {
                "path": later_path,
                **_git_blob(pipecat_repo, PIPECAT_LATER_COMMIT, later_path),
            }
        if docs_path and docs_facts is not None:
            row["docs_source"] = {
                "community_maintained": docs_facts["community_maintained"],
                "git_blob": _git_blob(docs_repo, PIPECAT_DOCS_COMMIT, docs_path)["git_blob"],
                "path": docs_path,
                "setup_reference": docs_facts["setup_reference"],
                "sha256": _git_blob(docs_repo, PIPECAT_DOCS_COMMIT, docs_path)["sha256"],
            }
        rows.append(row)

    if release_class_count != EXPECTED_RELEASE_CONCRETE_CLASSES:
        raise RuntimeError("Pipecat release concrete TTS class count drifted")

    pdo_local = [
        {
            "aliases": ["neutts.local"],
            "classes": [
                {
                    "adapter_id": "pdo.neutts.local.tts",
                    "adapter_kind": "supervised_local_worker",
                    "class_name": "PdoNeuTTSService",
                    "disposition": "factory_mapped",
                    "fully_qualified_name": (
                        "app.voice_runtime.neutts_service.PdoNeuTTSService"
                    ),
                    "reason_code": "voice.local_worker_missing",
                    "service_id": "neutts.local",
                }
            ],
            "dependency_profiles": ["neutts-local"],
            "display_name": "NeuTTS Local",
            "docs_present": False,
            "factory_adapter_ids": ["pdo.neutts.local.tts"],
            "factory_mapped": True,
            "identity_id": "neutts.local",
            "identity_kind": "pdo_local",
            "integration_disposition": "factory_mapped",
            "later_source_present": False,
            "maintainer": "pdo",
            "packaged": False,
            "reason_code": "voice.local_worker_missing",
            "release_present": False,
            "tier": "pdo_local",
        }
    ]
    payload: dict[str, object] = {
        "counts": {
            "docs_pages": len(docs_paths),
            "external_identities": len(rows),
            "later_modules": len(later_paths),
            "pdo_local_identities": len(pdo_local),
            "release_concrete_classes": release_class_count,
            "release_modules": len(release_paths),
        },
        "identities": rows,
        "pins": {
            "docs_commit": PIPECAT_DOCS_COMMIT,
            "docs_repository": PIPECAT_DOCS_REPOSITORY,
            "later_source_commit": PIPECAT_LATER_COMMIT,
            "release_commit": PIPECAT_COMMIT,
            "release_tag": f"v{PIPECAT_VERSION}",
            "source_repository": PIPECAT_REPOSITORY,
        },
        "pdo_local_identities": pdo_local,
        "schema_version": INVENTORY_SCHEMA_VERSION,
    }
    payload["inventory_preimage_sha256"] = _sha256_bytes(_stable_bytes(payload))
    return payload


def _git_revision_facts(repository: Path, revision: str) -> dict[str, str]:
    return {
        "commit": revision,
        "commit_timestamp": _git_text(repository, "show", "-s", "--format=%cI", revision).strip(),
        "tree": _git_text(repository, "rev-parse", f"{revision}^{{tree}}").strip(),
    }


def refresh_custody(pipecat_repo: Path, docs_repo: Path) -> None:
    inventory = _build_pinned_inventory(pipecat_repo, docs_repo)
    inventory_bytes = _stable_bytes(inventory)
    constructor_cases = {
        "cases": [
            {
                "adapter_id": constructor.get("adapter_id"),
                "adapter_kind": constructor["adapter_kind"],
                "disposition": constructor["disposition"],
                "fully_qualified_name": constructor["fully_qualified_name"],
                "identity_id": identity["identity_id"],
                "reason_code": constructor["reason_code"],
                "service_id": constructor.get("service_id"),
            }
            for identity in inventory["identities"]
            if isinstance(identity, dict) and identity.get("release_present") is True
            for constructor in identity["classes"]
            if isinstance(constructor, dict)
        ],
        "release_commit": PIPECAT_COMMIT,
        "schema_version": "pdo.pipecat-tts-constructor-cases.v1",
    }
    constructor_cases["preimage_sha256"] = _sha256_bytes(_stable_bytes(constructor_cases))
    constructor_bytes = _stable_bytes(constructor_cases)
    docs_license = _git_bytes(docs_repo, "show", f"{PIPECAT_DOCS_COMMIT}:LICENSE")
    if not docs_license.endswith(b"\n"):
        docs_license += b"\n"
    provenance = {
        "counts": inventory["counts"],
        "docs": {
            **_git_revision_facts(docs_repo, PIPECAT_DOCS_COMMIT),
            "license_git_blob": _git_text(
                docs_repo,
                "rev-parse",
                f"{PIPECAT_DOCS_COMMIT}:LICENSE",
            ).strip(),
            "license_sha256": _sha256_bytes(docs_license),
            "repository": PIPECAT_DOCS_REPOSITORY,
        },
        "integration": "metadata_only_no_copied_implementation",
        "later_source": {
            **_git_revision_facts(pipecat_repo, PIPECAT_LATER_COMMIT),
            "repository": PIPECAT_REPOSITORY,
        },
        "release": {
            **_git_revision_facts(pipecat_repo, PIPECAT_COMMIT),
            "repository": PIPECAT_REPOSITORY,
            "tag": f"v{PIPECAT_VERSION}",
        },
        "schema_version": 1,
        "constructor_cases_sha256": _sha256_bytes(constructor_bytes),
        "source_artifact_sha256": _sha256_bytes(inventory_bytes),
    }
    PIPECAT_CUSTODY.mkdir(parents=True, exist_ok=True)
    TTS_SOURCE_INVENTORY.write_bytes(inventory_bytes)
    TTS_CATALOG_PROVENANCE.write_bytes(_stable_bytes(provenance))
    PIPECAT_DOCS_LICENSE.write_bytes(docs_license)
    TTS_CONSTRUCTOR_CASES.parent.mkdir(parents=True, exist_ok=True)
    TTS_CONSTRUCTOR_CASES.write_bytes(constructor_bytes)


def _load_inventory() -> tuple[dict[str, object], str]:
    try:
        payload = json.loads(TTS_SOURCE_INVENTORY.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("pinned Pipecat TTS custody inventory is unavailable") from error
    if not isinstance(payload, dict) or payload.get("schema_version") != INVENTORY_SCHEMA_VERSION:
        raise RuntimeError("pinned Pipecat TTS custody inventory has an invalid schema")
    counts = payload.get("counts")
    expected_counts = {
        "docs_pages": EXPECTED_DOC_PAGES,
        "external_identities": EXPECTED_EXTERNAL_IDENTITIES,
        "later_modules": EXPECTED_LATER_MODULES,
        "pdo_local_identities": EXPECTED_PDO_LOCAL_IDENTITIES,
        "release_concrete_classes": EXPECTED_RELEASE_CONCRETE_CLASSES,
        "release_modules": EXPECTED_RELEASE_MODULES,
    }
    if counts != expected_counts:
        raise RuntimeError("pinned Pipecat TTS custody inventory count drift")
    identities = payload.get("identities")
    pdo_local = payload.get("pdo_local_identities")
    if not isinstance(identities, list) or not isinstance(pdo_local, list):
        raise RuntimeError("pinned Pipecat TTS custody identities are invalid")
    if len({str(item.get("identity_id")) for item in identities if isinstance(item, dict)}) != len(
        identities
    ):
        raise RuntimeError("pinned Pipecat TTS custody identities are duplicated")
    for item in [*identities, *pdo_local]:
        if not isinstance(item, dict) or item.get("integration_disposition") not in (
            _INTEGRATION_DISPOSITIONS
        ):
            raise RuntimeError("pinned Pipecat TTS custody disposition is invalid")
    preimage = dict(payload)
    recorded_preimage = preimage.pop("inventory_preimage_sha256", None)
    if recorded_preimage != _sha256_bytes(_stable_bytes(preimage)):
        raise RuntimeError("pinned Pipecat TTS custody preimage hash drift")
    inventory_sha256 = _sha256_bytes(TTS_SOURCE_INVENTORY.read_bytes())
    try:
        provenance = json.loads(TTS_CATALOG_PROVENANCE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Pipecat TTS catalog provenance is unavailable") from error
    if provenance.get("source_artifact_sha256") != inventory_sha256:
        raise RuntimeError("Pipecat TTS catalog provenance hash drift")
    if provenance.get("constructor_cases_sha256") != _sha256_bytes(
        TTS_CONSTRUCTOR_CASES.read_bytes()
    ):
        raise RuntimeError("Pipecat TTS constructor-case custody hash drift")
    docs = provenance.get("docs")
    if not isinstance(docs, dict) or docs.get("license_sha256") != _sha256_bytes(
        PIPECAT_DOCS_LICENSE.read_bytes()
    ):
        raise RuntimeError("Pipecat docs license custody hash drift")
    return payload, inventory_sha256


def _schema_hash() -> str:
    payload = json.loads(MODELS_MANIFEST.read_text(encoding="utf-8"))
    value = payload.get("descriptor_schema_hash")
    if not isinstance(value, str) or len(value) != 64:
        raise RuntimeError("Models.dev manifest has no valid descriptor schema hash")
    return value


def _canonical_runtime_bytes(payload: bytes) -> bytes:
    """Keep source fingerprints stable across Git LF and CRLF materialization."""

    return payload.replace(b"\r\n", b"\n")


def _runtime_hash(paths: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for repo_path in sorted(paths):
        source = REPO_ROOT / repo_path
        digest.update(repo_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_canonical_runtime_bytes(source.read_bytes()))
        digest.update(b"\0")
    return digest.hexdigest()


def _provenance(source_path: str) -> dict[str, str]:
    return {
        "revision": PIPECAT_COMMIT,
        "source": "pipecat",
        "source_path": source_path,
    }


def build_artifacts() -> tuple[dict[str, object], dict[str, object]]:
    schema_hash = _schema_hash()
    _inventory, inventory_sha256 = _load_inventory()
    catalog_revision = (
        f"pdo-voice-catalog:v2:pipecat-{PIPECAT_VERSION}:tts-{inventory_sha256[:16]}"
    )
    services: dict[str, object] = {
        "credential_schemas": [
            {
                "fields": [
                    {
                        "field_id": "api_key",
                        "help": "Organization-scoped Cartesia API key used only inside the credential broker callback.",
                        "input_kind": "secret",
                        "label": "API key",
                        "required": True,
                    }
                ],
                "provenance": _provenance("src/pipecat/services/cartesia/tts.py"),
                "schema_id": "cartesia.api-key.v1",
                "version": 1,
            },
            {
                "fields": [
                    {
                        "field_id": "api_key",
                        "help": "Organization-scoped Soniox API key used only inside the credential broker callback.",
                        "input_kind": "secret",
                        "label": "API key",
                        "required": True,
                    }
                ],
                "provenance": _provenance("src/pipecat/services/soniox/stt.py"),
                "schema_id": "soniox.api-key.v1",
                "version": 1,
            },
        ],
        "providers": [
            {
                "auth_methods": [
                    {
                        "auth_method_id": "cartesia.api-key",
                        "connection_kinds": ["api_key"],
                        "credential_schema_id": "cartesia.api-key.v1",
                        "credential_schema_version": 1,
                        "provenance": _provenance("src/pipecat/services/cartesia/tts.py"),
                    }
                ],
                "capabilities": ["tts"],
                "connection_kinds": ["api_key"],
                "declared_environment_names": ["CARTESIA_API_KEY"],
                "display_name": "Cartesia",
                "documentation_url": "https://docs.cartesia.ai/",
                "provenance": _provenance("src/pipecat/services/cartesia/tts.py"),
                "provider_id": "cartesia",
            },
            {
                "auth_methods": [
                    {
                        "auth_method_id": "soniox.api-key",
                        "connection_kinds": ["api_key"],
                        "credential_schema_id": "soniox.api-key.v1",
                        "credential_schema_version": 1,
                        "provenance": _provenance("src/pipecat/services/soniox/stt.py"),
                    }
                ],
                "capabilities": ["stt"],
                "connection_kinds": ["api_key"],
                "declared_environment_names": ["SONIOX_API_KEY"],
                "display_name": "Soniox",
                "documentation_url": "https://soniox.com/docs/",
                "provenance": _provenance("src/pipecat/services/soniox/stt.py"),
                "provider_id": "soniox",
            },
        ],
        "schema_hash": schema_hash,
        "schema_version": "pdo.provider-catalog.v1",
        "source_revision": catalog_revision,
        "stt_models": [
            {
                "audio_inputs": ["pcm_s16le"],
                "capability": "stt",
                "interim_results": True,
                "languages": ["en"],
                "model_id": "stt-rt-v5",
                "provenance": _provenance("src/pipecat/services/soniox/stt.py"),
                "provider_id": "soniox",
                "realtime": True,
                "service_id": "soniox.streaming-stt",
                "typed_settings": [
                    {
                        "allowed_values": ["en"],
                        "default_value": "en",
                        "help": "Closed initial transcription language for the live PDO voice path.",
                        "kind": "enum",
                        "label": "Language",
                        "required": False,
                        "setting_id": "language",
                    }
                ],
            }
        ],
        "tts_services": [
            {
                "audio_outputs": ["pcm_s16le"],
                "capability": "tts",
                "interruption": True,
                "model_ids": ["sonic-3.5"],
                "provenance": _provenance("src/pipecat/services/cartesia/tts.py"),
                "provider_id": "cartesia",
                "service_id": "cartesia.websocket-tts",
                "streaming": True,
                "tier": "hosted",
                "typed_settings": [
                    {
                        "default_value": 1.0,
                        "help": "Finite Cartesia generation speed for live conversational speech.",
                        "kind": "number",
                        "label": "Speed",
                        "maximum": 1.5,
                        "minimum": 0.6,
                        "required": False,
                        "setting_id": "speed",
                    }
                ],
                "voice_ids": list(VOICE_IDS),
            }
        ],
        "tts_voices": [
            {
                "capability": "tts",
                "languages": ["en"],
                "model_ids": ["sonic-3.5"],
                "provenance": _provenance("examples/foundational/22-natural-conversation.py"),
                "provider_id": "cartesia",
                "service_id": "cartesia.websocket-tts",
                "status": "active",
                "traits": ["conversational", "streaming"],
                "voice_id": voice_id,
            }
            for voice_id in VOICE_IDS
        ],
    }
    runtime_hashes = {
        adapter_id: _runtime_hash(paths) for adapter_id, paths in RUNTIME_SOURCES.items()
    }
    runtime_revision = "pdo-voice-runtime:v2:" + hashlib.sha256(
        (
            inventory_sha256
            + "".join(runtime_hashes[key] for key in sorted(runtime_hashes))
        ).encode("ascii")
    ).hexdigest()
    runtime: dict[str, object] = {
        "adapters": [
            {
                "adapter_id": "pipecat.cartesia.tts",
                "auth_method_ids": ["cartesia.api-key"],
                "cancellation": True,
                "capability": "tts",
                "connection_kinds": ["api_key"],
                "dependency_revision": f"pipecat:{PIPECAT_VERSION}",
                "model_ids": ["sonic-3.5"],
                "provider_ids": ["cartesia"],
                "runtime_artifact_sha256": runtime_hashes["pipecat.cartesia.tts"],
                "runtime_revision": runtime_revision,
                "service_ids": ["cartesia.websocket-tts"],
                "session_affinity": True,
                "streaming": True,
                "voice_ids": list(VOICE_IDS),
            },
            {
                "adapter_id": "pipecat.soniox.stt",
                "auth_method_ids": ["soniox.api-key"],
                "cancellation": True,
                "capability": "stt",
                "connection_kinds": ["api_key"],
                "dependency_revision": f"pipecat:{PIPECAT_VERSION}",
                "model_ids": ["stt-rt-v5"],
                "provider_ids": ["soniox"],
                "runtime_artifact_sha256": runtime_hashes["pipecat.soniox.stt"],
                "runtime_revision": runtime_revision,
                "service_ids": ["soniox.streaming-stt"],
                "session_affinity": True,
                "streaming": True,
            },
        ],
        "schema_hash": schema_hash,
        "schema_version": "pdo.provider-catalog.v1",
        "source_revision": runtime_revision,
    }
    return services, runtime


def _encoded(payload: dict[str, object]) -> bytes:
    return _stable_bytes(payload)


def write_artifacts(output_dir: Path) -> None:
    services, runtime = build_artifacts()
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "voice-services.v1.json").write_bytes(_encoded(services))
    (output_dir / "voice-runtime-manifest.v1.json").write_bytes(_encoded(runtime))


def check_artifacts() -> int:
    with TemporaryDirectory(prefix="pdo-voice-catalog-") as temp:
        generated = Path(temp)
        write_artifacts(generated)
        mismatches = []
        for name in ("voice-services.v1.json", "voice-runtime-manifest.v1.json"):
            expected = DEFAULT_OUTPUT / name
            if not expected.is_file() or expected.read_bytes() != (generated / name).read_bytes():
                mismatches.append(name)
        if mismatches:
            print("voice catalog drift: " + ", ".join(mismatches), file=sys.stderr)
            return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--refresh-custody", action="store_true")
    parser.add_argument("--pipecat-repo", type=Path)
    parser.add_argument("--docs-repo", type=Path)
    args = parser.parse_args()
    if args.refresh_custody:
        if args.check:
            parser.error("--refresh-custody cannot be combined with --check")
        if args.pipecat_repo is None or args.docs_repo is None:
            parser.error("--refresh-custody requires --pipecat-repo and --docs-repo")
        refresh_custody(args.pipecat_repo, args.docs_repo)
    elif args.pipecat_repo is not None or args.docs_repo is not None:
        parser.error("donor repository paths are valid only with --refresh-custody")
    if args.check:
        return check_artifacts()
    write_artifacts(args.output_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
