"""Host workspace reads allow other HTTP requests to complete during filesystem work."""

import asyncio
import threading

import httpx
import pytest
from fastapi import FastAPI

from app import main


READ_HANDLERS = [
    ("get_workspace_tree", "list_tree"),
    ("get_workspace_changes", "list_changes"),
    ("get_workspace_file", "read_file"),
    ("get_workspace_diff", "read_diff"),
    ("get_workspace_diff_document", "read_diff_document"),
]


@pytest.mark.parametrize("handler_name,reader_name", READ_HANDLERS)
def test_workspace_read_allows_concurrent_http_request(monkeypatch, handler_name, reader_name):
    entered = threading.Event()
    released = threading.Event()

    def blocking_read(*args, **kwargs):
        entered.set()
        assert released.wait(timeout=3), "filesystem work blocked the HTTP event loop"
        return {"ok": True}

    monkeypatch.setattr(main.workspace_files, reader_name, blocking_read)
    app = FastAPI()
    app.get("/workspace")(getattr(main, handler_name))

    @app.get("/other-request")
    async def other_request():
        return {"responsive": True}

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            pending = asyncio.create_task(client.get("/workspace"))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                response = await client.get("/other-request")
                assert response.json() == {"responsive": True}
            finally:
                released.set()
            assert (await pending).json() == {"ok": True}

    asyncio.run(exercise())


@pytest.mark.parametrize("handler_name,reader_name", READ_HANDLERS)
def test_workspace_read_preserves_domain_error(monkeypatch, handler_name, reader_name):
    def denied_read(*args, **kwargs):
        raise main.workspace_files.WorkspaceFilesError("read denied", status=403)

    monkeypatch.setattr(main.workspace_files, reader_name, denied_read)
    response = asyncio.run(getattr(main, handler_name)())
    assert response.status_code == 403
    assert response.body == b'{"error":"read denied"}'
