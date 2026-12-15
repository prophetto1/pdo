"""One lifespan adapter for existing ordinary queue rows; no new queue or routing."""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)


class QueueDeliveryRecovery:
    def __init__(self, hub, *, interval=1.0, shutdown_timeout=5.0):
        self.hub = hub
        self.interval = interval
        self.shutdown_timeout = shutdown_timeout
        self._event = asyncio.Event()
        self._stopped = False
        self._timer = None
        self._drains: dict[str, asyncio.Task] = {}
        self._unsettled: set[asyncio.Task] = set()
        self.shutdown_unsettled = 0

    def start(self):
        if self._timer is not None or self._stopped:
            return
        self._timer = asyncio.create_task(self._run(), name="ordinary-queue-recovery")

    def wake(self):
        if not self._stopped:
            self._event.set()

    @staticmethod
    def _collect(task):
        if not task.cancelled():
            try:
                task.result()
            except Exception:
                log.warning("ordinary_recovery_drain_failed")

    async def cycle(self):
        for handle in await self.hub.owned_runtime_handles():
            if self._stopped:
                return
            rid = handle[0]
            existing = self._drains.get(rid)
            if existing is None or existing.done():
                if existing is not None:
                    self._collect(existing)
                self._drains[rid] = asyncio.create_task(self.hub.drain_pending(handle),
                                                       name="ordinary-queue-drain")
            await asyncio.sleep(0)

    async def _run(self):
        while not self._stopped:
            try:
                await self.cycle()
                await asyncio.wait_for(self._event.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                return
            except Exception:
                log.warning("ordinary_recovery_cycle_failed")
            finally:
                self._event.clear()

    async def stop(self):
        self._stopped = True
        self._event.set()
        await self.hub.dispose_recovery()
        tasks = {task for task in [self._timer, *self._drains.values()] if task is not None}
        for task in tasks:
            task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=self.shutdown_timeout)
            for task in done:
                self._collect(task)
            self._unsettled.update(pending)
            self.shutdown_unsettled = len(pending)
            for task in pending:
                task.add_done_callback(self._collect)
                task.add_done_callback(self._unsettled.discard)
            if pending:
                log.warning("ordinary_recovery_shutdown_timeout unsettled=%d", len(pending))
        # This bounded wait does not stop an underlying provider or fence its
        # old reply callback. Whole provider/API shutdown remains the R14 owner.
