from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.auth.local_runtime import require_local_runtime_session
from app.platform_voice_config import PlatformVoiceConfigUpdate, default_config, response_from_record
from app.visual_manifest import load_bundled_visual_manifest, validate_visual_manifest


router = APIRouter(tags=["local-runtime"])


class SaveVisualManifestRequest(BaseModel):
    manifest: dict[str, Any]


def _identity_store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def _visual_manifest_store(request: Request):
    store = getattr(request.app.state, "visual_manifest_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="visual manifest store is not configured")
    return store


def _platform_voice_config_store(request: Request):
    store = getattr(request.app.state, "platform_voice_config_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="platform voice config store is not configured")
    return store


@router.get("/api/local-runtime/access")
async def get_local_runtime_access(
    request: Request,
    session: dict = Depends(require_local_runtime_session),
):
    """Compatibility access probe for the signed-in local runtime.

    The platform-operator role no longer exists. This endpoint reports whether
    the caller is the signed-in user's local runtime on loopback so older web
    clients can keep their honest host-action gate without an operator row.
    """
    store = _identity_store(request)
    user = store.get_user(session["user_id"])
    email = str(user.get("email_normalized") or "") if user else ""
    return JSONResponse(
        {
            "scope": "local-runtime",
            "allowed": True,
            "email": email,
        }
    )


@router.get("/api/local-runtime/voice/config")
async def get_platform_operator_voice_config(
    request: Request,
    _session: dict = Depends(require_local_runtime_session),
):
    store = getattr(request.app.state, "platform_voice_config_store", None)
    if store is None:
        return JSONResponse(
            response_from_record(
                config=default_config(),
                source="default",
                revision_id=None,
                updated_at=None,
                updated_by_user_id=None,
            )
        )
    return JSONResponse(store.get_effective_config())


@router.put("/api/local-runtime/voice/config")
async def save_platform_operator_voice_config(
    payload: PlatformVoiceConfigUpdate,
    request: Request,
    session: dict = Depends(require_local_runtime_session),
):
    store = _platform_voice_config_store(request)
    try:
        saved = store.save_config(payload, updated_by_user_id=session["user_id"])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(saved)


@router.get("/api/local-runtime/visual-manifest")
async def get_platform_operator_visual_manifest(
    request: Request,
    _session: dict = Depends(require_local_runtime_session),
):
    store = getattr(request.app.state, "visual_manifest_store", None)
    if store is not None:
        latest = store.get_latest_revision()
        if latest is not None:
            return JSONResponse(
                {
                    "scope": "local-runtime",
                    "source": "revision",
                    "revision_id": latest["revision_id"],
                    "created_at": latest["created_at"],
                    "created_by_user_id": latest["created_by_user_id"],
                    "manifest": latest["manifest"],
                }
            )

    try:
        manifest = load_bundled_visual_manifest()
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return JSONResponse(
        {
            "scope": "local-runtime",
            "source": "bundled",
            "revision_id": None,
            "created_at": None,
            "created_by_user_id": None,
            "manifest": manifest,
        }
    )


@router.put("/api/local-runtime/visual-manifest")
async def save_platform_operator_visual_manifest(
    payload: SaveVisualManifestRequest,
    request: Request,
    session: dict = Depends(require_local_runtime_session),
):
    errors = validate_visual_manifest(payload.manifest)
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})

    store = _visual_manifest_store(request)
    saved = store.create_revision(
        manifest=payload.manifest,
        created_by_user_id=session["user_id"],
    )
    return JSONResponse(
        {
            "scope": "local-runtime",
            "source": "revision",
            "revision_id": saved["revision_id"],
            "created_at": saved["created_at"],
            "created_by_user_id": saved["created_by_user_id"],
            "manifest": saved["manifest"],
        }
    )
