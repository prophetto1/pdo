from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.auth.local_runtime import require_local_runtime_session
from app.workspace_files import repo_root


router = APIRouter(tags=["platform"])


@router.get("/api/platform")
async def get_platform():
    """Return the server's platform so the web UI can match path formats."""
    return JSONResponse({"platform": sys.platform})


@router.post("/api/open-path")
async def open_path(
    body: dict,
    request: Request,
    _session: dict = Depends(require_local_runtime_session),
):
    """Open a file or directory in the native file manager (operator + repo-bound)."""
    path = body.get("path", "")
    if not path:
        return JSONResponse({"error": "no path"}, status_code=400)

    p = Path(path)
    # Confine to repo working tree (absolute or relative under root).
    try:
        root = repo_root().resolve()
        candidate = p if p.is_absolute() else (root / p)
        candidate = candidate.resolve()
        if candidate != root and root not in candidate.parents:
            return JSONResponse({"error": "path outside workspace"}, status_code=403)
        p = candidate
    except Exception as exc:
        return JSONResponse({"error": f"invalid path: {exc}"}, status_code=400)
    try:
        if sys.platform == "win32":
            if p.is_file():
                subprocess.Popen(["explorer", "/select,", str(p)])
            elif p.is_dir():
                subprocess.Popen(["explorer", str(p)])
            else:
                return JSONResponse({"error": "path not found"}, status_code=404)
        elif sys.platform == "darwin":
            if p.is_file():
                subprocess.Popen(["open", "-R", str(p)])
            elif p.is_dir():
                subprocess.Popen(["open", str(p)])
            else:
                return JSONResponse({"error": "path not found"}, status_code=404)
        else:
            if p.is_file():
                subprocess.Popen(["xdg-open", str(p.parent)])
            elif p.is_dir():
                subprocess.Popen(["xdg-open", str(p)])
            else:
                return JSONResponse({"error": "path not found"}, status_code=404)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

    return JSONResponse({"ok": True})
