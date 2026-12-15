from __future__ import annotations

import builtins
import hashlib
import json
from pathlib import Path

import pytest

from app.voice_runtime.neutts import (
    NEUTTS_ASSET_MANIFEST_NAME,
    NEUTTS_ASSET_RELATIVE_ROOT,
    NEUTTS_LOCAL_SERVICE_ID,
    NeuTtsAssetError,
    load_neutts_asset_bundle,
    probe_neutts_local,
)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _write_asset_tree(data_dir: Path) -> tuple[Path, dict[str, object]]:
    root = data_dir / NEUTTS_ASSET_RELATIVE_ROOT
    values = {
        "backbone/model.gguf": b"reviewed-backbone",
        "codec/config.json": b'{"reviewed":true}',
        "reference/voice.wav": b"RIFF-reviewed-reference",
        "reference/voice.txt": b"These are the reviewed reference words.",
        "licenses/neutts.txt": b"Reviewed test license.",
    }
    for locator, value in values.items():
        path = root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)

    files = []
    roles = {
        "backbone/model.gguf": ("backbone-model", "backbone"),
        "codec/config.json": ("codec-config", "codec"),
        "reference/voice.wav": ("reference-audio", "reference_audio"),
        "reference/voice.txt": ("reference-text", "reference_text"),
        "licenses/neutts.txt": ("neutts-license", "license"),
    }
    for locator, (asset_id, role) in roles.items():
        value = values[locator]
        files.append(
            {
                "asset_id": asset_id,
                "role": role,
                "relative_locator": locator,
                "sha256": _sha256(value),
                "size_bytes": len(value),
                "license_spdx": "LicenseRef-reviewed-neutts",
                "license_reviewed": True,
                "license_asset_id": None if role == "license" else "neutts-license",
            }
        )
    manifest: dict[str, object] = {
        "schema_version": "pdo.neutts-assets.v1",
        "protocol_version": 1,
        "model_id": "neutts-air-q4-gguf",
        "voice_id": "pdo-neutts-reference-v1",
        "backbone_directory": "backbone",
        "codec_directory": "codec",
        "reference_audio_asset_id": "reference-audio",
        "reference_text_asset_id": "reference-text",
        "sample_rate": 24000,
        "channels": 1,
        "sample_width_bytes": 2,
        "minimum_available_memory_mb": 512,
        "license_review_revision": "reviewed-test-r1",
        "files": files,
    }
    (root / NEUTTS_ASSET_MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )
    return root, manifest


def _rewrite_manifest(root: Path, manifest: dict[str, object]) -> None:
    (root / NEUTTS_ASSET_MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )


def test_absent_assets_report_one_public_reason_and_exact_prerequisites(tmp_path: Path) -> None:
    result = probe_neutts_local(
        data_dir=tmp_path,
        package_probe=lambda _name: False,
        executable_probe=lambda _name: None,
        memory_probe=lambda: 0,
    )

    assert result.service_id == NEUTTS_LOCAL_SERVICE_ID
    assert result.packaged is False
    assert result.runtime_verified is False
    assert result.reason_code == "local_worker_missing"
    assert result.prerequisites == (
        "server_owned_asset_manifest",
        "sha256_verified_backbone",
        "sha256_verified_codec",
        "reviewed_reference_voice",
        "reviewed_asset_licenses",
        "neutts_python_package",
        "espeak_ng",
        "minimum_memory",
    )
    assert str(tmp_path) not in result.detail
    assert "neuphonic.cloud" not in result.detail.lower()


def test_valid_custody_is_packaged_but_still_requires_runtime_probe(tmp_path: Path) -> None:
    data_dir = tmp_path / "server-data"
    _write_asset_tree(data_dir)

    result = probe_neutts_local(
        data_dir=data_dir,
        package_probe=lambda name: name == "neutts",
        executable_probe=lambda name: "reviewed-executable" if name == "espeak-ng" else None,
        memory_probe=lambda: 8192,
    )

    assert result.packaged is True
    assert result.runtime_verified is False
    assert result.reason_code == "runtime_probe_required"
    assert result.prerequisites == ("bounded_worker_runtime_probe",)


def test_asset_bundle_verifies_hashes_roles_and_reference_shape(tmp_path: Path) -> None:
    data_dir = tmp_path / "server-data"
    root, _manifest = _write_asset_tree(data_dir)

    bundle = load_neutts_asset_bundle(data_dir)

    assert bundle.root == root.resolve()
    assert bundle.manifest.model_id == "neutts-air-q4-gguf"
    assert bundle.manifest.voice_id == "pdo-neutts-reference-v1"
    assert bundle.backbone_directory == (root / "backbone").resolve()
    assert bundle.codec_directory == (root / "codec").resolve()
    assert len(bundle.files) == 5


def test_corrupt_asset_hash_fails_closed_without_path_disclosure(tmp_path: Path) -> None:
    data_dir = tmp_path / "server-data"
    root, _manifest = _write_asset_tree(data_dir)
    (root / "backbone" / "model.gguf").write_bytes(b"changed-after-review")

    with pytest.raises(NeuTtsAssetError, match="^local_worker_missing$") as captured:
        load_neutts_asset_bundle(data_dir)

    assert str(root) not in str(captured.value)


def test_manifest_path_traversal_is_rejected_before_filesystem_use(tmp_path: Path) -> None:
    data_dir = tmp_path / "server-data"
    root, manifest = _write_asset_tree(data_dir)
    files = manifest["files"]
    assert isinstance(files, list)
    files[0]["relative_locator"] = "../outside.gguf"
    _rewrite_manifest(root, manifest)

    with pytest.raises(NeuTtsAssetError, match="^local_worker_missing$"):
        load_neutts_asset_bundle(data_dir)


def test_symlinked_asset_is_rejected_even_when_hash_matches(tmp_path: Path) -> None:
    data_dir = tmp_path / "server-data"
    root, manifest = _write_asset_tree(data_dir)
    external = tmp_path / "outside.txt"
    external.write_bytes(b"reviewed-looking-external-content")
    target = root / "reference" / "voice.txt"
    target.unlink()
    try:
        target.symlink_to(external)
    except OSError:
        pytest.skip("this host does not permit test symlink creation")
    files = manifest["files"]
    assert isinstance(files, list)
    reference = next(item for item in files if item["asset_id"] == "reference-text")
    reference["sha256"] = _sha256(external.read_bytes())
    reference["size_bytes"] = external.stat().st_size
    _rewrite_manifest(root, manifest)

    with pytest.raises(NeuTtsAssetError, match="^local_worker_missing$"):
        load_neutts_asset_bundle(data_dir)


def test_preflight_never_imports_neutts_or_launches_a_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "server-data"
    _write_asset_tree(data_dir)
    imported: list[str] = []
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "neutts" or name.startswith("neutts."):
            imported.append(name)
            raise AssertionError("NeuTTS must not be imported during readiness preflight")
        return original_import(name, *args, **kwargs)

    def forbidden_process(*_args, **_kwargs):
        raise AssertionError("NeuTTS readiness must not launch a process")

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr("subprocess.run", forbidden_process)
    monkeypatch.setattr("subprocess.Popen", forbidden_process)

    result = probe_neutts_local(
        data_dir=data_dir,
        package_probe=lambda _name: True,
        executable_probe=lambda _name: "reviewed-executable",
        memory_probe=lambda: 8192,
    )

    assert result.reason_code == "runtime_probe_required"
    assert imported == []
