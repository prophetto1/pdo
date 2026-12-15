"""Dispatch and recovery for project routines.

The runner does not launch a runtime and does not create a room. It enqueues a
delivery into the project room; the existing governed runtime path owns actual
execution. A run is completed elsewhere, only by a correlated room reply.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Mapping

from app.routine_observability import record_run_outcome, routine_span
from app.runtime.agents import AgentTrigger
from app.stores.agent_definitions_db import SqlAlchemyAgentDefinitionStore
from app.stores.repository_catalog_db import SqlAlchemyRepositoryCatalogStore
from app.stores.routines_db import SqlAlchemyRoutineStore
from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore


log = logging.getLogger(__name__)


def _now() -> float:
    return datetime.now(UTC).timestamp()


class RoutineRunner:
    def __init__(
        self,
        *,
        routine_store: SqlAlchemyRoutineStore,
        agent_definition_store: SqlAlchemyAgentDefinitionStore,
        repository_store: SqlAlchemyRepositoryCatalogStore,
        runtime_store: SqlAlchemyRuntimeInvocationStore,
        trigger: AgentTrigger,
        runtime_wait_seconds: int,
        reply_timeout_seconds: int,
    ) -> None:
        self._routines = routine_store
        self._agents = agent_definition_store
        self._repositories = repository_store
        self._runtimes = runtime_store
        self._trigger = trigger
        self._runtime_wait_seconds = max(60, int(runtime_wait_seconds))
        self._reply_timeout_seconds = max(60, int(reply_timeout_seconds))

    def dispatch_run(self, *, routine: Mapping[str, Any], run: Mapping[str, Any]) -> dict[str, Any]:
        now = _now()
        organization_id = str(routine["organization_id"])
        project_id = str(routine["project_id"])
        routine_id = str(routine["id"])
        run_id = str(run["id"])

        current = self._routines.get(
            organization_id=organization_id,
            project_id=project_id,
            routine_id=routine_id,
        )
        if current is None:
            return self._fail(
                run,
                organization_id=organization_id,
                project_id=project_id,
                routine_id=routine_id,
                run_id=run_id,
                now=now,
                code="routine.project_unavailable",
                message="the routine project is unavailable",
            )
        if current.get("status") == "cancelled":
            return self._fail(
                run,
                organization_id=organization_id,
                project_id=project_id,
                routine_id=routine_id,
                run_id=run_id,
                now=now,
                code="routine.cancelled",
                message="routine was cancelled",
                pause=False,
            )
        current_run = self._routines.get_run(
            organization_id=organization_id,
            project_id=project_id,
            routine_id=routine_id,
            run_id=run_id,
        )
        if current_run is None or current_run.get("status") != "queued":
            return current_run or dict(run)

        if run.get("status") != "queued":
            return dict(run)
        if routine.get("status") == "cancelled":
            failed = self._routines.mark_run_failed(
                organization_id=organization_id,
                project_id=project_id,
                run_id=run_id,
                code="routine.cancelled",
                message="routine was cancelled",
                now=now,
            )
            record_run_outcome(status="failed", trigger=str(run.get("trigger") or "schedule"))
            return failed or dict(run)

        agent_public_id = str(run["agent_public_id"])
        agent = self._agents.get_by_public_id(
            organization_id=organization_id,
            project_id=project_id,
            public_id=agent_public_id,
        )
        if agent is None or agent.get("lifecycle_state") != "published":
            message = "the routine owner agent is unavailable"
            log.warning("routine.run.failed run_id=%s routine_id=%s code=routine.agent_unavailable", run_id, routine_id)
            failed = self._routines.mark_run_failed(
                organization_id=organization_id,
                project_id=project_id,
                run_id=run_id,
                code="routine.agent_unavailable",
                message=message,
                now=now,
            )
            self._routines.set_last_error(
                organization_id=organization_id,
                project_id=project_id,
                routine_id=routine_id,
                message=message,
                now=now,
                pause=True,
            )
            record_run_outcome(status="failed", trigger=str(run.get("trigger") or "schedule"))
            return failed or dict(run)

        target_chat_session_id = str(run["target_chat_session_id"])
        room = self._repositories.resolve_project_room(
            organization_id=organization_id,
            project_id=project_id,
            chat_session_id=target_chat_session_id,
        )
        if room is None:
            message = "the routine target project room is unavailable"
            log.warning("routine.run.failed run_id=%s routine_id=%s code=routine.target_room_unavailable", run_id, routine_id)
            failed = self._routines.mark_run_failed(
                organization_id=organization_id,
                project_id=project_id,
                run_id=run_id,
                code="routine.target_room_unavailable",
                message=message,
                now=now,
            )
            self._routines.set_last_error(
                organization_id=organization_id,
                project_id=project_id,
                routine_id=routine_id,
                message=message,
                now=now,
                pause=True,
            )
            record_run_outcome(status="failed", trigger=str(run.get("trigger") or "schedule"))
            return failed or dict(run)

        active_runtime = self._runtimes.find_active_runtime(
            organization_id=organization_id,
            project_id=project_id,
            chat_session_id=target_chat_session_id,
            actor_id=str(agent["public_id"]),
        )
        waiting_reason = "" if active_runtime is not None else "agent_runtime_offline"
        expires_at = now + (
            self._reply_timeout_seconds if active_runtime is not None else self._runtime_wait_seconds
        )

        try:
            queued = self._trigger.trigger_sync(
                str(agent["public_id"]),
                message=f"Routine: {routine['name']}\n\n{run['prompt']}",
                channel=str(run["channel"]),
                prompt=str(run["prompt"]),
                organization_id=organization_id,
                chat_session_id=target_chat_session_id,
                delivery_id=run_id,
            )
        except Exception:
            log.exception("routine.queue.rejected run_id=%s routine_id=%s error_code=routine.queue_unavailable", run_id, routine_id)
            queued = None

        if queued is None:
            message = "the routine delivery could not be enqueued"
            failed = self._routines.mark_run_failed(
                organization_id=organization_id,
                project_id=project_id,
                run_id=run_id,
                code="routine.queue_unavailable",
                message=message,
                now=now,
            )
            log.warning("routine.run.failed run_id=%s routine_id=%s code=routine.queue_unavailable", run_id, routine_id)
            record_run_outcome(status="failed", trigger=str(run.get("trigger") or "schedule"))
            return failed or dict(run)
        if queued.get("status") not in {"pending", "delivered"}:
            message = "the routine delivery is no longer eligible"
            failed = self._routines.mark_run_failed(
                organization_id=organization_id,
                project_id=project_id,
                run_id=run_id,
                code="routine.cancelled",
                message=message,
                now=now,
            )
            record_run_outcome(status="failed", trigger=str(run.get("trigger") or "schedule"))
            return failed or dict(run)

        dispatched = self._routines.mark_run_dispatched(
            organization_id=organization_id,
            project_id=project_id,
            run_id=run_id,
            now=now,
            expires_at=expires_at,
            waiting_reason=waiting_reason,
        )
        log.info(
            "routine.run.queued run_id=%s routine_id=%s trigger=%s channel=%s",
            run_id,
            routine_id,
            run.get("trigger"),
            run.get("channel"),
        )
        if waiting_reason:
            log.info(
                "routine.run.waiting run_id=%s routine_id=%s waiting_reason=%s",
                run_id,
                routine_id,
                waiting_reason,
            )
        record_run_outcome(
            status="queued",
            trigger=str(run.get("trigger") or "schedule"),
        )
        return dispatched or dict(run)

    def _fail(
        self,
        run: Mapping[str, Any],
        *,
        organization_id: str,
        project_id: str,
        routine_id: str,
        run_id: str,
        now: float,
        code: str,
        message: str,
        pause: bool = True,
    ) -> dict[str, Any]:
        failed = self._routines.mark_run_failed(
            organization_id=organization_id,
            project_id=project_id,
            run_id=run_id,
            code=code,
            message=message,
            now=now,
        )
        if pause:
            self._routines.set_last_error(
                organization_id=organization_id,
                project_id=project_id,
                routine_id=routine_id,
                message=message,
                now=now,
                pause=True,
            )
        record_run_outcome(
            status="failed",
            trigger=str(run.get("trigger") or "schedule"),
        )
        return failed or dict(run)


    def run_due(self, *, now: float, limit: int = 50) -> list[dict[str, Any]]:
        dispatched: list[dict[str, Any]] = []
        with routine_span("routine.run.claim") as span:
            claimed = self._routines.claim_due(now=now, limit=limit)
            span.set_attribute("claimed_count", len(claimed))
        for item in claimed:
            log.info(
                "routine.run.claimed run_id=%s routine_id=%s scheduled_for=%s",
                item["run"]["id"],
                item["routine"]["id"],
                item["run"].get("scheduled_for"),
            )
            try:
                with routine_span(
                    "routine.run.dispatch",
                    run_id=str(item["run"]["id"]),
                    routine_id=str(item["routine"]["id"]),
                    trigger=str(item["run"].get("trigger") or "schedule"),
                ):
                    dispatched.append(self.dispatch_run(routine=item["routine"], run=item["run"]))
            except Exception:
                log.exception(
                    "routine.run.dispatch_failed run_id=%s routine_id=%s",
                    item["run"]["id"],
                    item["routine"]["id"],
                )
                dispatched.append(
                    self._fail(
                        item["run"],
                        organization_id=str(item["routine"]["organization_id"]),
                        project_id=str(item["routine"]["project_id"]),
                        routine_id=str(item["routine"]["id"]),
                        run_id=str(item["run"]["id"]),
                        now=now,
                        code="routine.dispatch_failed",
                        message="the routine run could not be dispatched",
                    )
                )
        return dispatched

    def recover(self, *, limit: int = 100) -> list[dict[str, Any]]:
        dispatched: list[dict[str, Any]] = []
        for _ in range(10):
            with routine_span("routine.run.claim"):
                recovered = self._routines.recover_queued(limit=limit)
            failed_count = 0
            for item in recovered:
                try:
                    with routine_span(
                        "routine.run.dispatch",
                        run_id=str(item["run"]["id"]),
                        routine_id=str(item["routine"]["id"]),
                        trigger=str(item["run"].get("trigger") or "schedule"),
                    ):
                        result = self.dispatch_run(routine=item["routine"], run=item["run"])
                except Exception:
                    log.exception(
                        "routine.run.recovery_dispatch_failed run_id=%s routine_id=%s",
                        item["run"]["id"],
                        item["routine"]["id"],
                    )
                    result = self._fail(
                        item["run"],
                        organization_id=str(item["routine"]["organization_id"]),
                        project_id=str(item["routine"]["project_id"]),
                        routine_id=str(item["routine"]["id"]),
                        run_id=str(item["run"]["id"]),
                        now=_now(),
                        code="routine.dispatch_failed",
                        message="the routine run could not be recovered",
                    )
                if result.get("status") == "failed":
                    failed_count += 1
                dispatched.append(result)
            log.info(
                "routine.scheduler.recover recovered_count=%s failed_count=%s",
                len(recovered),
                failed_count,
            )
            if not recovered or len(recovered) < limit:
                break
        return dispatched


    def expire(self, *, now: float) -> list[dict[str, Any]]:
        with routine_span("routine.run.timeout") as span:
            expired = self._routines.expire_runs(
                now=now,
                runtime_wait_seconds=self._runtime_wait_seconds,
                reply_timeout_seconds=self._reply_timeout_seconds,
            )
            span.set_attribute("expired_count", len(expired))
        for item in expired:
            log.warning(
                "routine.run.expired run_id=%s routine_id=%s error_code=%s",
                item["id"],
                item["routine_id"],
                item["error_code"],
            )
            record_run_outcome(
                status="failed",
                trigger=str(item.get("trigger") or "schedule"),
            )
        return expired
