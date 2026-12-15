"""Shared routine-reply completion boundary for both server reply ingresses."""

from __future__ import annotations

import logging
from typing import Any, Mapping

from app.routine_observability import record_run_outcome, routine_span
from app.stores.routines_db import SqlAlchemyRoutineStore


log = logging.getLogger(__name__)


def complete_routine_reply(
    *,
    routine_store: SqlAlchemyRoutineStore | None,
    queue_store: Any | None = None,
    runtime: Mapping[str, Any],
    delivery_id: str | None,
    reply_sequence: int | None,
    now: float,
) -> dict[str, Any] | None:
    """Complete exactly one routine run after its reply is durable in the room."""

    if routine_store is None or not delivery_id or not isinstance(reply_sequence, int):
        return None
    try:
        organization_id = str(runtime["organization_id"])
        project_id = str(runtime["project_id"])
    except KeyError:
        log.warning("routine.reply.unmatched delivery_id=%s reason=runtime_scope", delivery_id)
        return None
    target_chat_session_id = str(runtime.get("chat_session_id") or "").strip()
    agent_public_id = str(runtime.get("actor_id") or "").strip()
    if not target_chat_session_id or not agent_public_id:
        log.warning("routine.reply.unmatched delivery_id=%s reason=room_agent_scope", delivery_id)
        return None
    if queue_store is not None:
        delivery = queue_store.get_delivery_for_runtime(delivery_id, runtime)
        if delivery is None or not str(delivery.get("channel") or "").startswith("routine:"):
            log.warning("routine.reply.unmatched delivery_id=%s reason=queue_scope", delivery_id)
            return None
    with routine_span(
        "routine.run.complete",
        delivery_id=delivery_id,
        reply_sequence=reply_sequence,
    ):
        completed = routine_store.mark_run_completed_by_delivery(
            organization_id=organization_id,
            project_id=project_id,
            delivery_id=delivery_id,
            reply_sequence=reply_sequence,
            now=now,
            target_chat_session_id=target_chat_session_id,
            agent_public_id=agent_public_id,
        )
    if completed is None:
        log.info("routine.reply.unmatched delivery_id=%s reason=not_queued", delivery_id)
    else:
        log.info("routine.run.completed run_id=%s reply_sequence=%s", delivery_id, reply_sequence)
        record_run_outcome(
            status="completed",
            trigger=str(completed.get("trigger") or "schedule"),
        )
    return completed


def fail_routine_reply(
    *,
    routine_store: SqlAlchemyRoutineStore | None,
    queue_store: Any | None = None,
    runtime: Mapping[str, Any],
    delivery_id: str | None,
    code: str,
    message: str,
    now: float,
) -> dict[str, Any] | None:
    """Mark a queued routine run failed without claiming a successful reply."""

    if routine_store is None or not delivery_id:
        return None
    try:
        organization_id = str(runtime["organization_id"])
        project_id = str(runtime["project_id"])
    except KeyError:
        log.warning("routine.failure.unmatched delivery_id=%s reason=runtime_scope", delivery_id)
        return None
    target_chat_session_id = str(runtime.get("chat_session_id") or "").strip()
    agent_public_id = str(runtime.get("actor_id") or "").strip()
    if not target_chat_session_id or not agent_public_id:
        log.warning("routine.failure.unmatched delivery_id=%s reason=room_agent_scope", delivery_id)
        return None
    if queue_store is not None:
        delivery = queue_store.get_delivery_for_runtime(delivery_id, runtime)
        if delivery is None or not str(delivery.get("channel") or "").startswith("routine:"):
            log.warning("routine.failure.unmatched delivery_id=%s reason=queue_scope", delivery_id)
            return None
    failed = routine_store.mark_run_failed(
        organization_id=organization_id,
        project_id=project_id,
        run_id=delivery_id,
        code=code,
        message=message,
        now=now,
        target_chat_session_id=target_chat_session_id,
        agent_public_id=agent_public_id,
    )
    if failed is not None:
        log.warning(
            "routine.run.failed run_id=%s code=%s source=provider",
            delivery_id,
            code,
        )
        record_run_outcome(
            status="failed",
            trigger=str(failed.get("trigger") or "schedule"),
        )
    return failed
