"""Finite response-owned tree worker with bounded buffering and cancellation."""
from __future__ import annotations

import asyncio
import json
import queue
import threading
from collections.abc import Callable

import anyio
from fastapi import HTTPException, Request
from starlette.responses import StreamingResponse

from app import workspace_files
from app.project_workspace_authority import ProjectWorkspaceAuthority
from app.schemas.project_workspace import WorkspaceTreeStreamFrame


class _OwnedTreeResponse(StreamingResponse):
    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # ASGI 2.4 may raise while sending a yielded chunk. Explicitly close
            # our generator then, rather than leaving worker cleanup to GC.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


def tree_stream_response(
    request: Request,
    authority: ProjectWorkspaceAuthority,
    recheck_authority: Callable[[], ProjectWorkspaceAuthority],
) -> StreamingResponse:
    stop = threading.Event()
    done = threading.Event()
    pending: queue.Queue[dict] = queue.Queue(maxsize=2)

    def put(value: dict) -> None:
        while not stop.is_set():
            try:
                pending.put(value, timeout=0.025)
                return
            except queue.Full:
                continue
        raise workspace_files.WorkspaceTreeCancelled()

    def work() -> None:
        counts = {"file_count": 0, "directory_count": 0}
        try:
            for page in workspace_files.iter_tree_pages(root=authority.root, cancel_event=stop):
                counts = {"file_count": page["file_count"], "directory_count": page["directory_count"]}
                put({"kind": "page", **page,
                     "sort_keys": {path: path.casefold() for path in page["files"] + page["directories"]}})
            put({"kind": "complete", "root": authority.root.name, "files": [], "directories": [], **counts})
        except workspace_files.WorkspaceTreeCancelled:
            pass
        except Exception:
            # Never forward OS/Git exception text or absolute paths into a stream.
            try:
                put({"kind": "error", "root": authority.root.name, "files": [], "directories": [],
                     **counts, "error": {"code": "workspace_tree_failed", "message": "The repository tree could not be fully read."}})
            except workspace_files.WorkspaceTreeCancelled:
                pass
        finally:
            done.set()

    async def body():
        worker = threading.Thread(target=work, name="pdo-workspace-tree", daemon=True)
        sequence = 0
        worker.start()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    value = pending.get_nowait()
                except queue.Empty:
                    if done.is_set():
                        break
                    await asyncio.sleep(0.01)
                    continue
                try:
                    current = await asyncio.to_thread(recheck_authority)
                    if (current.repository_public_id != authority.repository_public_id
                            or current.repository_attachment_public_id != authority.repository_attachment_public_id
                            or current.root != authority.root):
                        raise HTTPException(status_code=409)
                except HTTPException:
                    value = {"kind": "error", "root": authority.root.name, "files": [], "directories": [],
                             "file_count": value["file_count"], "directory_count": value["directory_count"],
                             "error": {"code": "workspace_authority_changed", "message": "Repository access changed. Refresh the workspace."}}
                frame = WorkspaceTreeStreamFrame(
                    protocol="pdo.workspace.tree.v1", sequence=sequence,
                    repository_public_id=authority.repository_public_id,
                    repository_attachment_public_id=authority.repository_attachment_public_id, **value,
                )
                yield (json.dumps(frame.model_dump(exclude_none=True), ensure_ascii=False) + "\n").encode("utf-8")
                sequence += 1
                if value["kind"] in {"complete", "error"}:
                    break
        finally:
            stop.set()
            # Shield cleanup from response cancellation; never abandon this worker.
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(worker.join)

    return _OwnedTreeResponse(body(), media_type="application/x-ndjson",
                              headers={"Cache-Control": "no-store", "Vary": "Accept"})
