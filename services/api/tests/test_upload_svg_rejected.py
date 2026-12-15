"""SEC-004 / TASK-007: chat image upload rejects SVG (active content)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace



def test_svg_not_in_allowed_upload_extensions():
    """Gate lives on ALLOWED_UPLOAD_EXTS — import without configure."""
    # Importing main pulls FastAPI app; avoid configure (needs DB/env).
    from app import main as app_module

    assert ".svg" not in app_module.ALLOWED_UPLOAD_EXTS
    assert ".png" in app_module.ALLOWED_UPLOAD_EXTS
    assert ".jpg" in app_module.ALLOWED_UPLOAD_EXTS


def test_upload_image_rejects_svg_extension_without_storage(monkeypatch, tmp_path):
    from app import main as app_module

    # Minimal config so upload_image can run the extension check first.
    app_module.config = {
        "images": {"max_size_mb": 10},
        "server": {"data_dir": str(tmp_path)},
    }
    app_module.object_storage = None

    async def _read():
        return b'<svg onload="alert(1)"></svg>'

    upload = SimpleNamespace(
        filename="evil.svg",
        content_type="image/svg+xml",
        read=_read,
    )
    response = asyncio.run(app_module.upload_image(upload))
    assert response.status_code == 400
    payload = json.loads(response.body.decode("utf-8"))
    assert "unsupported" in payload["error"].lower()
