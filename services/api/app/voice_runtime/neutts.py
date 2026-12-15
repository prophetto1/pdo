"""Custody and readiness boundary for PDO's private NeuTTS Local worker."""

from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import shutil
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.voice_runtime.contracts import VoiceRuntimeReadiness


NEUTTS_LOCAL_SERVICE_ID: Literal["neutts.local"] = "neutts.local"
NEUTTS_MODEL_ID: Literal["neutts-air-q4-gguf"] = "neutts-air-q4-gguf"
NEUTTS_VOICE_ID: Literal["pdo-neutts-reference-v1"] = "pdo-neutts-reference-v1"
NEUTTS_PROTOCOL_VERSION: Literal[1] = 1
NEUTTS_SAMPLE_RATE: Literal[24000] = 24000
NEUTTS_ASSET_RELATIVE_ROOT = Path("runtime-assets") / "neutts"
NEUTTS_ASSET_MANIFEST_NAME = "manifest.v1.json"
_MAX_MANIFEST_BYTES = 256 * 1024
_MAX_REFERENCE_TEXT_BYTES = 64 * 1024
_STABLE_ID = re.compile(r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_REQUIRED_PREREQUISITES = (
    "server_owned_asset_manifest",
    "sha256_verified_backbone",
    "sha256_verified_codec",
    "reviewed_reference_voice",
    "reviewed_asset_licenses",
    "neutts_python_package",
    "espeak_ng",
    "minimum_memory",
    "supervised_worker_protocol_v1",
)

PackageProbe = Callable[[str], bool]
ExecutableProbe = Callable[[str], str | None]
MemoryProbe = Callable[[], int]
BundleLoader = Callable[[Path], "NeuTtsAssetBundle"]


class NeuTtsAssetError(RuntimeError):
    """Safe asset-custody failure; never includes a host path or content."""


class NeuTtsAssetFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_strip_whitespace=True)

    asset_id: str = Field(min_length=1, max_length=128)
    role: Literal["backbone", "codec", "reference_audio", "reference_text", "license"]
    relative_locator: str = Field(min_length=1, max_length=512)
    sha256: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(gt=0, le=8 * 1024 * 1024 * 1024)
    license_spdx: str = Field(min_length=1, max_length=128)
    license_reviewed: Literal[True]
    license_asset_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_asset(self) -> Self:
        if _STABLE_ID.fullmatch(self.asset_id) is None:
            raise ValueError("asset_id is invalid")
        if _SHA256.fullmatch(self.sha256) is None:
            raise ValueError("asset sha256 is invalid")
        locator = PurePosixPath(self.relative_locator)
        if (
            locator.is_absolute()
            or not locator.parts
            or any(part in {"", ".", ".."} for part in locator.parts)
            or "\\" in self.relative_locator
        ):
            raise ValueError("asset locator is invalid")
        if self.role == "license" and self.license_asset_id is not None:
            raise ValueError("license assets cannot reference another license asset")
        if self.role != "license" and self.license_asset_id is None:
            raise ValueError("non-license assets require a reviewed license asset")
        return self


class NeuTtsAssetManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_strip_whitespace=True)

    schema_version: Literal["pdo.neutts-assets.v1"]
    protocol_version: Literal[1]
    model_id: Literal["neutts-air-q4-gguf"]
    voice_id: Literal["pdo-neutts-reference-v1"]
    backbone_directory: str = Field(min_length=1, max_length=256)
    codec_directory: str = Field(min_length=1, max_length=256)
    reference_audio_asset_id: str = Field(min_length=1, max_length=128)
    reference_text_asset_id: str = Field(min_length=1, max_length=128)
    sample_rate: Literal[24000]
    channels: Literal[1]
    sample_width_bytes: Literal[2]
    minimum_available_memory_mb: int = Field(ge=512, le=131072)
    license_review_revision: str = Field(min_length=1, max_length=256)
    files: tuple[NeuTtsAssetFile, ...] = Field(min_length=5, max_length=4096)

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        files = {item.asset_id: item for item in self.files}
        if len(files) != len(self.files):
            raise ValueError("asset ids must be unique")
        for directory in (self.backbone_directory, self.codec_directory):
            locator = PurePosixPath(directory)
            if (
                locator.is_absolute()
                or not locator.parts
                or any(part in {"", ".", ".."} for part in locator.parts)
                or "\\" in directory
            ):
                raise ValueError("asset directory is invalid")
        reference_audio = files.get(self.reference_audio_asset_id)
        reference_text = files.get(self.reference_text_asset_id)
        if reference_audio is None or reference_audio.role != "reference_audio":
            raise ValueError("reference audio asset is invalid")
        if reference_text is None or reference_text.role != "reference_text":
            raise ValueError("reference text asset is invalid")
        license_ids = {item.asset_id for item in self.files if item.role == "license"}
        if not license_ids:
            raise ValueError("at least one reviewed license asset is required")
        if any(
            item.role != "license" and item.license_asset_id not in license_ids
            for item in self.files
        ):
            raise ValueError("asset references an unknown reviewed license")
        backbone_prefix = PurePosixPath(self.backbone_directory).parts
        codec_prefix = PurePosixPath(self.codec_directory).parts
        if not any(
            item.role == "backbone"
            and PurePosixPath(item.relative_locator).parts[: len(backbone_prefix)]
            == backbone_prefix
            for item in self.files
        ):
            raise ValueError("backbone directory has no reviewed files")
        if not any(
            item.role == "codec"
            and PurePosixPath(item.relative_locator).parts[: len(codec_prefix)] == codec_prefix
            for item in self.files
        ):
            raise ValueError("codec directory has no reviewed files")
        return self


@dataclass(frozen=True, slots=True)
class NeuTtsAssetBundle:
    root: Path
    manifest: NeuTtsAssetManifest
    backbone_directory: Path
    codec_directory: Path
    reference_audio: Path
    reference_text: Path
    files: tuple[Path, ...]


def neutts_asset_root(data_dir: Path) -> Path:
    """Return the one server-owned NeuTTS asset root below PDO's data directory."""

    return data_dir.resolve() / NEUTTS_ASSET_RELATIVE_ROOT


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_asset_path(root: Path, relative_locator: str) -> Path:
    parts = PurePosixPath(relative_locator).parts
    candidate = root.joinpath(*parts)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as error:
        raise NeuTtsAssetError("local_worker_missing") from error
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise NeuTtsAssetError("local_worker_missing") from error
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise NeuTtsAssetError("local_worker_missing")
    if not resolved.is_file():
        raise NeuTtsAssetError("local_worker_missing")
    return resolved


def load_neutts_asset_bundle(data_dir: Path) -> NeuTtsAssetBundle:
    """Validate the complete finite manifest and every asset hash without importing NeuTTS."""

    root = neutts_asset_root(data_dir)
    try:
        root = root.resolve(strict=True)
    except OSError as error:
        raise NeuTtsAssetError("local_worker_missing") from error
    if not root.is_dir() or root.is_symlink():
        raise NeuTtsAssetError("local_worker_missing")
    manifest_path = root / NEUTTS_ASSET_MANIFEST_NAME
    if (
        not manifest_path.is_file()
        or manifest_path.is_symlink()
        or manifest_path.stat().st_size > _MAX_MANIFEST_BYTES
    ):
        raise NeuTtsAssetError("local_worker_missing")
    try:
        manifest = NeuTtsAssetManifest.model_validate_json(
            manifest_path.read_bytes(),
            strict=True,
        )
    except (OSError, ValueError) as error:
        raise NeuTtsAssetError("local_worker_missing") from error

    resolved_by_id: dict[str, Path] = {}
    for asset in manifest.files:
        resolved = _safe_asset_path(root, asset.relative_locator)
        try:
            size = resolved.stat().st_size
        except OSError as error:
            raise NeuTtsAssetError("local_worker_missing") from error
        if size != asset.size_bytes or _hash_file(resolved) != asset.sha256:
            raise NeuTtsAssetError("local_worker_missing")
        resolved_by_id[asset.asset_id] = resolved

    reference_text = resolved_by_id[manifest.reference_text_asset_id]
    if reference_text.stat().st_size > _MAX_REFERENCE_TEXT_BYTES:
        raise NeuTtsAssetError("local_worker_missing")
    try:
        reference_value = reference_text.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as error:
        raise NeuTtsAssetError("local_worker_missing") from error
    if not reference_value or "\x00" in reference_value:
        raise NeuTtsAssetError("local_worker_missing")

    backbone = root.joinpath(*PurePosixPath(manifest.backbone_directory).parts).resolve()
    codec = root.joinpath(*PurePosixPath(manifest.codec_directory).parts).resolve()
    if not backbone.is_dir() or not codec.is_dir():
        raise NeuTtsAssetError("local_worker_missing")
    return NeuTtsAssetBundle(
        root=root,
        manifest=manifest,
        backbone_directory=backbone,
        codec_directory=codec,
        reference_audio=resolved_by_id[manifest.reference_audio_asset_id],
        reference_text=reference_text,
        files=tuple(resolved_by_id[key] for key in sorted(resolved_by_id)),
    )


def _default_package_probe(package_name: str) -> bool:
    try:
        return importlib.util.find_spec(package_name) is not None
    except Exception:
        return False


def _default_executable_probe(executable: str) -> str | None:
    try:
        return shutil.which(executable)
    except Exception:
        return None


def _default_memory_probe() -> int:
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_physical", ctypes.c_ulonglong),
                ("available_physical", ctypes.c_ulonglong),
                ("total_page_file", ctypes.c_ulonglong),
                ("available_page_file", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended_virtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return 0
        return int(status.available_physical // (1024 * 1024))
    try:
        pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return 0
    return int(pages * page_size // (1024 * 1024))


def _unavailable(detail: str, prerequisites: tuple[str, ...]) -> VoiceRuntimeReadiness:
    return VoiceRuntimeReadiness(
        service_id=NEUTTS_LOCAL_SERVICE_ID,
        packaged=False,
        runtime_verified=False,
        reason_code="local_worker_missing",
        detail=detail,
        prerequisites=prerequisites,
    )


def probe_neutts_local(
    *,
    data_dir: Path = Path("data"),
    package_probe: PackageProbe = _default_package_probe,
    executable_probe: ExecutableProbe = _default_executable_probe,
    memory_probe: MemoryProbe = _default_memory_probe,
    bundle_loader: BundleLoader = load_neutts_asset_bundle,
) -> VoiceRuntimeReadiness:
    """Report exact local prerequisites without importing NeuTTS or launching a process."""

    missing: list[str] = []
    try:
        bundle = bundle_loader(data_dir)
    except Exception:
        bundle = None
        missing.extend(_REQUIRED_PREREQUISITES[:5])
    try:
        package_present = bool(package_probe("neutts"))
    except Exception:
        package_present = False
    if not package_present:
        missing.append("neutts_python_package")
    try:
        executable_present = bool(executable_probe("espeak-ng"))
    except Exception:
        executable_present = False
    if not executable_present:
        missing.append("espeak_ng")
    minimum_memory = bundle.manifest.minimum_available_memory_mb if bundle is not None else 4096
    try:
        available_memory = memory_probe()
    except Exception:
        available_memory = 0
    if available_memory < minimum_memory:
        missing.append("minimum_memory")
    worker_path = Path(__file__).with_name("neutts_worker.py")
    if not worker_path.is_file():
        missing.append("supervised_worker_protocol_v1")
    missing = list(dict.fromkeys(missing))
    if missing:
        return _unavailable(
            "NeuTTS Local is unavailable until every reviewed local-worker prerequisite is present.",
            tuple(missing),
        )
    return VoiceRuntimeReadiness(
        service_id=NEUTTS_LOCAL_SERVICE_ID,
        packaged=True,
        runtime_verified=False,
        reason_code="runtime_probe_required",
        detail="NeuTTS Local assets passed custody preflight; a bounded worker runtime probe is required.",
        prerequisites=("bounded_worker_runtime_probe",),
    )
