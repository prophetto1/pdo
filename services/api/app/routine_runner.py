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
        if current_run is not None and self._routines.run_has_stages(run_id):
            return self._dispatch_flow_run(routine=current, run=current_run)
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

    def _dispatch_flow_run(
        self,
        *,
        routine: Mapping[str, Any],
        run: Mapping[str, Any],
    ) -> dict[str, Any]:
        from app.routine_runtime_dispatch import (
            CLOUD_INBOX,
            LEGACY_ROOM,
            publish_ready_cloud_stages,
            resolve_run_dispatch_mode,
        )

        now = _now()
        organization_id = str(routine["organization_id"])
        project_id = str(routine["project_id"])
        mode, mode_error = resolve_run_dispatch_mode(run)
        if mode == "invalid":
            log.warning(
                "routine.run.dispatch_mode_invalid run_id=%s code=%s",
                run.get("id"),
                mode_error,
            )
            return dict(run)
        if mode == CLOUD_INBOX:
            publish_ready_cloud_stages(
                self._routines._engine,
                now=now,
                limit=100,
                organization_id=organization_id,
                project_id=project_id,
                run_id=str(run["id"]),
                runtime_wait_seconds=self._runtime_wait_seconds,
            )
            current = self._routines.get_run(
                organization_id=organization_id,
                project_id=project_id,
                routine_id=str(routine["id"]),
                run_id=str(run["id"]),
            )
            return current or dict(run)
        if mode != LEGACY_ROOM:
            return dict(run)
        claimed = self._routines.claim_ready_flow_stages(
            now=now,
            limit=100,
            organization_id=organization_id,
            project_id=project_id,
            run_id=run["id"],
        )
        target_run_id = str(run["id"])
        result: dict[str, Any] = dict(run)
        for item in claimed:
            if (
                str(item["run"]["id"]) != target_run_id
                or str(item["routine"]["organization_id"]) != organization_id
                or str(item["routine"]["project_id"]) != project_id
            ):
                raise RuntimeError("routine.stage_claim_scope_mismatch")
            result = self._dispatch_claimed_stage(item, now=now)
        if result.get("id") == target_run_id:
            return result
        current = self._routines.get_run(
            organization_id=str(routine["organization_id"]),
            project_id=str(routine["project_id"]),
            routine_id=str(routine["id"]),
            run_id=target_run_id,
        )
        return current or dict(run)

    def _dispatch_claimed_stage(self, item: Mapping[str, Any], *, now: float) -> dict[str, Any]:
        routine = item["routine"]
        run = item["run"]
        stage = item["stage"]
        organization_id = str(routine["organization_id"])
        project_id = str(routine["project_id"])
        routine_id = str(routine["id"])
        run_id = str(run["id"])
        stage_id = str(stage["id"])
        delivery_id = str(stage["delivery_id"])
        agent_public_id = str(stage["agent_public_id"])

        current = self._routines.get(
            organization_id=organization_id,
            project_id=project_id,
            routine_id=routine_id,
        )
        if current is None or current.get("status") == "cancelled":
            return self._fail_flow_item(
                item,
                code="routine.cancelled",
                message="routine was cancelled",
                now=now,
            )
        agent = self._agents.get_by_public_id(
            organization_id=organization_id,
            project_id=project_id,
            public_id=agent_public_id,
        )
        if agent is None or agent.get("lifecycle_state") != "published":
            return self._fail_flow_item(
                item,
                code="routine.agent_unavailable",
                message="the stage agent is unavailable or unpublished",
                now=now,
            )
        room = self._repositories.resolve_project_room(
            organization_id=organization_id,
            project_id=project_id,
            chat_session_id=str(run["target_chat_session_id"]),
        )
        if room is None:
            return self._fail_flow_item(
                item,
                code="routine.target_room_unavailable",
                message="the routine target project room is unavailable",
                now=now,
            )
        active_runtime = self._runtimes.find_active_runtime(
            organization_id=organization_id,
            project_id=project_id,
            chat_session_id=str(run["target_chat_session_id"]),
            actor_id=agent_public_id,
        )
        waiting_reason = "" if active_runtime is not None else "agent_runtime_offline"
        timeout_seconds = int(self._reply_timeout_seconds)
        flow_stage_timeout = self._stage_timeout(stage)
        if flow_stage_timeout is not None:
            timeout_seconds = flow_stage_timeout
        expires_at = now + (timeout_seconds if active_runtime is not None else self._runtime_wait_seconds)
        prior_artifacts = self._routines.list_input_artifacts(
            organization_id=organization_id,
            project_id=project_id,
            run_id=run_id,
            before_phase_order=int(stage.get("phase_order") or 0),
        )
        prompt = self._stage_prompt(stage, prior_artifacts)
        try:
            queued = self._trigger.trigger_sync(
                agent_public_id,
                message=f"Routine: {routine['name']}\n\n{prompt}",
                channel=str(run["channel"]),
                prompt=prompt,
                organization_id=organization_id,
                chat_session_id=str(run["target_chat_session_id"]),
                delivery_id=delivery_id,
            )
        except Exception:
            log.exception(
                "routine.stage.queue_rejected run_id=%s stage_key=%s error_code=routine.queue_unavailable",
                run_id,
                stage.get("stage_key"),
            )
            queued = None
        if queued is None:
            return self._fail_flow_item(
                item,
                code="routine.queue_unavailable",
                message="the stage delivery could not be enqueued",
                now=now,
            )
        if queued.get("status") not in {"pending", "delivered"}:
            return self._fail_flow_item(
                item,
                code="routine.cancelled",
                message="the stage delivery is no longer eligible",
                now=now,
            )
        dispatched = self._routines.mark_stage_dispatched(
            organization_id=organization_id,
            project_id=project_id,
            run_id=run_id,
            stage_id=stage_id,
            delivery_id=delivery_id,
            now=now,
            expires_at=expires_at,
            waiting_reason=waiting_reason,
        )
        log.info(
            "routine.stage.dispatched run_id=%s routine_id=%s stage_key=%s attempt=%s delivery_id=%s waiting_reason=%s",
            run_id,
            routine_id,
            stage.get("stage_key"),
            stage.get("attempt"),
            delivery_id,
            waiting_reason,
        )
        return dispatched or dict(run)

    def _fail_flow_item(
        self,
        item: Mapping[str, Any],
        *,
        code: str,
        message: str,
        now: float,
    ) -> dict[str, Any]:
        routine = item["routine"]
        run = item["run"]
        stage = item["stage"]
        outcome = self._routines.fail_flow_stage(
            organization_id=str(routine["organization_id"]),
            project_id=str(routine["project_id"]),
            run_id=str(run["id"]),
            stage_id=str(stage["id"]),
            code=code,
            message=message,
            now=now,
        )
        return outcome or dict(run)

    @staticmethod
    def _stage_timeout(stage: Mapping[str, Any]) -> int | None:
        raw = stage.get("timeout_seconds")
        if type(raw) is int and 30 <= raw <= 86400:
            return raw
        return None

    @staticmethod
    def _stage_prompt(stage: Mapping[str, Any], artifacts: list[dict[str, Any]]) -> str:
        instructions = str(stage.get("instructions") or stage.get("stage_name") or "").strip()
        pieces = [f"Stage {stage.get('phase_key')}/{stage.get('stage_key')} ({stage.get('agent_public_id')})", instructions]
        if artifacts:
            pieces.append("Upstream artifacts:")
            for artifact in artifacts:
                content = str(artifact.get("content") or "")
                if len(content) > 4000:
                    content = content[:4000] + "\n[truncated]"
                pieces.append(
                    f"- {artifact.get('logical_path')} (stage={artifact.get('stage_key')}, sha256={artifact.get('sha256')})\n{content}"
                )
        return "\n\n".join(part for part in pieces if part)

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
        try:
            from app.routine_runtime_dispatch import (
                expire_cloud_required_input_waits,
                expire_cloud_waiting_attempts,
                publish_ready_cloud_stages,
            )

            publish_ready_cloud_stages(
                self._routines._engine, now=now, limit=limit, runtime_wait_seconds=self._runtime_wait_seconds
            )
            expire_cloud_waiting_attempts(self._routines._engine, now=now, limit=limit)
            expire_cloud_required_input_waits(self._routines._engine, now=now, limit=limit)
        except Exception:
            log.exception("routine.cloud_tick_failed")
        return dispatched

    def recover(self, *, limit: int = 100, now: float | None = None) -> list[dict[str, Any]]:
        dispatched: list[dict[str, Any]] = []
        recover_now = _now() if now is None else float(now)
        recover_replies = getattr(self._routines, "recover_flow_replies", None)
        if recover_replies is not None:
            try:
                with routine_span("routine.recover"):
                    dispatched.extend(recover_replies(now=recover_now, limit=limit))
            except Exception:
                log.exception("routine.reply.recovery_failed")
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
        for _ in range(10):
            try:
                pending_stages = self._routines.claim_ready_flow_stages(now=recover_now, limit=limit)
            except Exception:
                log.exception("routine.stage.recovery_claim_failed")
                break
            if not pending_stages:
                break
            for item in pending_stages:
                try:
                    with routine_span(
                        "routine.run.dispatch",
                        run_id=str(item["run"]["id"]),
                        routine_id=str(item["routine"]["id"]),
                        trigger=str(item["run"].get("trigger") or "schedule"),
                    ):
                        dispatched.append(self._dispatch_claimed_stage(item, now=recover_now))
                except Exception:
                    log.exception(
                        "routine.stage.recovery_dispatch_failed run_id=%s stage_key=%s",
                        item["run"]["id"],
                        item["stage"].get("stage_key"),
                    )
                    dispatched.append(
                        self._fail_flow_item(
                            item,
                            code="routine.dispatch_failed",
                            message="the stage run could not be recovered",
                            now=recover_now,
                        )
                    )
            log.info("routine.scheduler.recover_stages recovered_count=%s", len(pending_stages))
            if len(pending_stages) < limit:
                break
        try:
            from app.routine_runtime_dispatch import (
                expire_cloud_required_input_waits,
                expire_cloud_waiting_attempts,
                publish_ready_cloud_stages,
            )

            publish_ready_cloud_stages(
                self._routines._engine, now=recover_now, limit=limit, runtime_wait_seconds=self._runtime_wait_seconds
            )
            expire_cloud_waiting_attempts(self._routines._engine, now=recover_now, limit=limit)
            expire_cloud_required_input_waits(self._routines._engine, now=recover_now, limit=limit)
        except Exception:
            log.exception("routine.cloud_recover_failed")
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
