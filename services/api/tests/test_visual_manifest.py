from app.visual_manifest import load_bundled_visual_manifest, validate_visual_manifest


def test_load_bundled_visual_manifest_returns_object():
    manifest = load_bundled_visual_manifest()
    assert isinstance(manifest, dict)
    assert manifest.get("version") == 1
    assert isinstance(manifest.get("presets"), list)


def test_validate_visual_manifest_accepts_bundled_default():
    manifest = load_bundled_visual_manifest()
    assert validate_visual_manifest(manifest) == []


def test_validate_visual_manifest_rejects_empty_object():
    errors = validate_visual_manifest({})
    assert any("missing required field" in error for error in errors)


def test_validate_visual_manifest_rejects_invalid_presets():
    manifest = load_bundled_visual_manifest()
    manifest["presets"] = []
    errors = validate_visual_manifest(manifest)
    assert "presets must be a non-empty array" in errors
