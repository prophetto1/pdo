"""Visual manifest bundled default + lightweight validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parent.parent

_REQUIRED_ROOT_KEYS = ("version", "id", "label", "fonts", "typography", "presets", "css")


def bundled_manifest_path() -> Path | None:
    for candidate in (
        SERVICE_ROOT / "schemas" / "visual.manifest.json",
        REPO_ROOT / "apps" / "web" / "src" / "config" / "visual.manifest.json",
    ):
        if candidate.is_file():
            return candidate
    return None


def load_bundled_visual_manifest() -> dict[str, Any]:
    path = bundled_manifest_path()
    if path is None:
        raise FileNotFoundError("bundled visual.manifest.json is not available")
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("bundled visual manifest must be a JSON object")
    return payload


def validate_visual_manifest(payload: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["manifest must be an object"]

    for key in _REQUIRED_ROOT_KEYS:
        if key not in payload:
            errors.append(f"missing required field: {key}")

    if payload.get("version") != 1:
        errors.append("version must be 1")

    presets = payload.get("presets")
    if not isinstance(presets, list) or not presets:
        errors.append("presets must be a non-empty array")

    css = payload.get("css")
    if not isinstance(css, dict):
        errors.append("css must be an object")
    else:
        sections = css.get("sections")
        if not isinstance(sections, list) or not sections:
            errors.append("css.sections must be a non-empty array")
        else:
            for index, section in enumerate(sections):
                if not isinstance(section, dict):
                    errors.append(f"css.sections[{index}] must be an object")
                    continue
                if not str(section.get("id") or "").strip():
                    errors.append(f"css.sections[{index}].id is required")
                if "content" not in section or not isinstance(section.get("content"), str):
                    errors.append(f"css.sections[{index}].content must be a string")

    return errors
