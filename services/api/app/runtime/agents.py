"""Agent trigger queue backed by the API database."""

import logging
import time

from app.session_scope import active_chat_session_id

log = logging.getLogger(__name__)

RUNTIME_SOCKET_PRESENCE_TIMEOUT = 10.0


class AgentTrigger:
    def __init__(self, registry, queue_store=None, live_dispatch=None):
        self._registry = registry
        self._queue = queue_store
        self._live_dispatch = live_dispatch

    def set_live_dispatch(self, callback) -> None:
        self._live_dispatch = callback

    def is_available(self, name: str) -> bool:
        # Registered is enough to enqueue @mentions; presence is for UI liveness.
        return self._registry.is_registered(name)

    def get_status(
        self,
        *,
        organization_id: str | None = None,
        chat_session_id: str | None = None,
    ) -> dict:
        from app.mcp.bridge import get_role, is_active

        instances = self._registry.get_all(
            organization_id=organization_id,
            chat_session_id=chat_session_id,
        )
        return {
            name: {
                # Governed Online requires the exact connected runtime socket.
                "available": (
                    self._registry.is_instance_online(
                        info,
                        timeout_seconds=RUNTIME_SOCKET_PRESENCE_TIMEOUT,
                    )
                    if info.get("runtime_session_id")
                    else False
                ),
                "busy": is_active(name),
                "label": info["label"],
                "color": info["color"],
                "role": get_role(name),
                "kind": info.get("kind") or "",
                "base": info.get("base") or name,
            }
            for name, info in instances.items()
        }

    async def trigger(
        self,
        agent_name: str,
        message: str = "",
        channel: str = "general",
        job_id: int | None = None,
        **kwargs,
    ):
        return self.trigger_sync(
            agent_name, message=message, channel=channel, job_id=job_id, **kwargs
        )

    def trigger_sync(
        self,
        agent_name: str,
        message: str = "",
        channel: str = "general",
        job_id: int | None = None,
        **kwargs,
    ):
        if self._queue is None:
            log.warning("No agent queue store configured; trigger for @%s was not enqueued", agent_name)
            return None

        chat_session_id = kwargs.get("chat_session_id") or active_chat_session_id()
        organization_id = kwargs.get("organization_id")
        if not chat_session_id or not organization_id:
            log.warning(
                "No workspace/chat scope for @%s trigger; backend queue enqueue skipped",
                agent_name,
            )
            return None

        entry = {
            "sender": message.split(":")[0].strip() if ":" in message else "?",
            "text": message,
            "time": time.strftime("%H:%M:%S"),
            "channel": channel,
        }
        custom_prompt = kwargs.get("prompt", "")
        if isinstance(custom_prompt, str) and custom_prompt.strip():
            entry["prompt"] = custom_prompt.strip()
        if job_id is not None:
            entry["job_id"] = job_id
        # Only the persisted-message callback supplies this evidence. Callers
        # without it (legacy, job and silent triggers) remain non-capturing.
        from app.runtime.memory_delivery import delivery_memory_source
        source = delivery_memory_source({"memory_source": kwargs.get("memory_source")},
                                        chat_id=str(chat_session_id))
        if source is not None:
            entry["memory_source"] = source

        queued = self._queue.enqueue(
            organization_id=organization_id,
            chat_session_id=chat_session_id,
            agent_name=agent_name,
            payload=entry,
            channel=channel,
            delivery_id=kwargs.get("delivery_id"),
        )
        if self._live_dispatch is not None and queued and queued.get("status") in {"pending", "delivered"}:
            try:
                self._live_dispatch(queued)
            except Exception:
                log.exception("Live dispatch failed for @%s; delivery remains replayable", agent_name)
        log.info("Queued @%s trigger through DB queue (ch=%s, job=%s)", agent_name, channel, job_id)
        return queued
