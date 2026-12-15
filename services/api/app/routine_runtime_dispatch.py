"""Cloud-inbox routine scheduler publication.

Owns the production routine-runner boundary for immutable ``cloud_inbox`` runs.
The legacy room path remains in RoutineRunner/RoutineStore untouched; this
module proves readiness inside one locked transaction before making an eligible
attempt visible to runtime hosts.
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any, Mapping

from sqlalchemy import and_, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.stores.identity_db import Organization, Project
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.repository_catalog_db import PlatformRepository, ProjectRepositoryBinding
from app.stores.routines_db import (
    ProjectRoutine,
    ProjectRoutineArtifact,
    ProjectRoutineHandoff,
    ProjectRoutineRun,
    ProjectRoutineRunStage,
    SqlAlchemyRoutineStore,
)
from app.stores.runtime_protocol_db import (
    ProjectRoutineStageAttempt,
    SqlAlchemyRuntimeProtocolStore,
    lock_run_mutation_serialization,
)


CLOUD_INBOX = "cloud_inbox"
LEGACY_ROOM = "legacy_room"
DISPATCH_VERSION = 1


def cloud_dispatch_enabled() -> bool:
    """Server-owned rollout gate; default closed until target custody is wired."""
    return str(os.environ.get("PDO_ROUTINE_CLOUD_INBOX_DISPATCH", "")).strip().lower() in {"1", "true", "yes", "on"}


def resolve_run_dispatch_mode(run: ProjectRoutineRun | Mapping[str, Any]) -> tuple[str, str]:
    """Return (mode, error_code). Missing marker on old runs is legacy; explicit invalid is held."""
    if isinstance(run, ProjectRoutineRun):
        snapshot = run.snapshot if isinstance(run.snapshot, dict) else {}
    elif isinstance(run, Mapping):
        snapshot = run.get("snapshot")
        if not isinstance(snapshot, dict):
            snapshot = {}
            if "runtime_dispatch" in run:
                snapshot["runtime_dispatch"] = run.get("runtime_dispatch")
    else:
        snapshot = {}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    if "runtime_dispatch" not in snapshot:
        return LEGACY_ROOM, ""
    marker = snapshot.get("runtime_dispatch")
    if not isinstance(marker, dict):
        return "invalid", "routine.dispatch_mode_invalid"
    mode = marker.get("mode")
    version = marker.get("version")
    if mode not in (LEGACY_ROOM, CLOUD_INBOX) or type(version) is not int or version != DISPATCH_VERSION:
        return "invalid", "routine.dispatch_mode_invalid"
    return mode, ""


def normalize_required_inputs(rules: Any) -> list[dict[str, Any]]:
    if rules is None:
        return []
    if not isinstance(rules, list):
        raise ValueError("routine.flow_invalid")
    normalized: list[dict[str, Any]] = []
    for raw in rules:
        if not isinstance(raw, dict):
            raise ValueError("routine.flow_invalid")
        sender = str(raw.get("from_agent_public_id") or "").strip()[:80]
        marker = str(raw.get("marker") or "").strip()[:160]
        if not sender and not marker:
            raise ValueError("routine.flow_invalid")
        started = raw.get("required_after_stage_start", True)
        if started is not True:
            raise ValueError("routine.flow_invalid")
        timeout = raw.get("timeout_seconds")
        if timeout is not None and (type(timeout) is not int or not (1 <= timeout <= 86400)):
            raise ValueError("routine.flow_invalid")
        normalized.append(
            {
                "from_agent_public_id": sender,
                "marker": marker,
                "required_after_stage_start": True,
                "action_required": True,
                "timeout_seconds": timeout,
            }
        )
    return normalized


def _stage_prompt(stage_snapshot: Mapping[str, Any], artifacts: list[dict[str, Any]], required_inputs: list[dict[str, Any]]) -> str:
    instructions = str(stage_snapshot.get("instructions") or stage_snapshot.get("stage_name") or "").strip()
    pieces = [
        f"Stage {stage_snapshot.get('phase_key')}/{stage_snapshot.get('stage_key')} ({stage_snapshot.get('agent_public_id')})",
        instructions,
    ]
    if artifacts:
        pieces.append("Upstream artifacts:")
        for artifact in artifacts:
            content = str(artifact.get("content") or "")
            if len(content) > 4000:
                content = content[:4000] + "\n[truncated]"
            pieces.append(
                f"- {artifact.get('logical_path')} (stage={artifact.get('stage_key')}, sha256={artifact.get('sha256')})\n{content}"
            )
    if required_inputs:
        selectors = []
        for rule in required_inputs:
            parts = []
            if rule.get("from_agent_public_id"):
                parts.append(f"from {rule['from_agent_public_id']}")
            if rule.get("marker"):
                parts.append(f"marker {rule['marker']}")
            selectors.append(" ".join(parts))
        pieces.append(
            "Required peer input: You may check your cloud inbox during work with routine_peer_read/pdo_inbox. "
            "Required input(s): "
            + "; ".join(selectors)
            + ". Peer input must be Received and acted on during this attempt; cite the message id or marker in your saved artifact."
        )
    return "\n\n".join(part for part in pieces if part)


def _has_approved_workspace(session, organization_id: uuid.UUID, project_id: uuid.UUID) -> bool:
    return bool(
        session.scalar(
            select(ProjectRepositoryBinding.id)
            .join(
                PlatformRepository,
                and_(
                    PlatformRepository.id == ProjectRepositoryBinding.repository_id,
                    PlatformRepository.organization_id == ProjectRepositoryBinding.organization_id,
                ),
            )
            .where(
                ProjectRepositoryBinding.organization_id == organization_id,
                ProjectRepositoryBinding.project_id == project_id,
                PlatformRepository.status == "ready",
                PlatformRepository.canonical_root != "",
                PlatformRepository.root_fingerprint != "",
            )
            .limit(1)
        )
    )


def _retry_or_fail_stage(session, stage: ProjectRoutineRunStage, run: ProjectRoutineRun, attempt: ProjectRoutineStageAttempt, *, code: str, now: float) -> None:
    attempt.status = "expired" if attempt.status == "eligible" else "failed"
    attempt.updated_at = now
    attempt.completed_at = now
    stage.error_code = code
    stage.error = "cloud runtime wait deadline reached"
    stage.waiting_reason = code
    stage.updated_at = now
    run.updated_at = now


def publish_ready_cloud_stages(
    engine,
    *,
    now: float,
    limit: int = 100,
    organization_id: str | uuid.UUID | None = None,
    project_id: str | uuid.UUID | None = None,
    run_id: str | uuid.UUID | None = None,
    runtime_wait_seconds: int = 300,
) -> list[dict[str, Any]]:
    """Publish eligible attempts for ready cloud_inbox stages from one tick.

    Bounded pass over eligible stages; a future not_before row is filtered out,
    locked/unavailable candidates are skipped so later eligible runs continue.
    """
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    results: list[dict[str, Any]] = []
    if not cloud_dispatch_enabled():
        return results
    seen_stage_ids: set[uuid.UUID] = set()
    for _ in range(max(1, min(int(limit), 200))):
        published = False
        with sessions() as session:
            try:
                filters = [
                    ProjectRoutineRunStage.status == "ready",
                    ProjectRoutineRun.status.in_(("queued", "running", "waiting")),
                    ProjectRoutineRun.snapshot["runtime_dispatch"]["mode"].astext == CLOUD_INBOX,
                    or_(ProjectRoutineRunStage.not_before.is_(None), ProjectRoutineRunStage.not_before <= now),
                ]
                if organization_id is not None:
                    filters.append(ProjectRoutineRun.organization_id == uuid.UUID(str(organization_id)))
                if project_id is not None:
                    filters.append(ProjectRoutineRun.project_id == uuid.UUID(str(project_id)))
                if run_id is not None:
                    filters.append(ProjectRoutineRun.id == uuid.UUID(str(run_id)))
                if seen_stage_ids:
                    filters.append(ProjectRoutineRunStage.id.notin_(seen_stage_ids))
                stage = session.scalar(
                    select(ProjectRoutineRunStage)
                    .join(ProjectRoutineRun, ProjectRoutineRun.id == ProjectRoutineRunStage.run_id)
                    .where(*filters)
                    .order_by(
                        ProjectRoutineRunStage.phase_order.asc(),
                        ProjectRoutineRunStage.stage_order.asc(),
                        ProjectRoutineRunStage.created_at.asc(),
                    )
                    .limit(1)
                    .with_for_update(of=ProjectRoutineRunStage, skip_locked=True)
                )
                if stage is None:
                    session.rollback()
                    break
                run = session.get(ProjectRoutineRun, stage.run_id)
                if run is None:
                    session.rollback()
                    break
                try:
                    session.execute(
                        text("SELECT id FROM project_routine_runs WHERE id=:run_id FOR UPDATE NOWAIT"),
                        {"run_id": run.id},
                    )
                except OperationalError as exc:
                    if getattr(getattr(exc, "orig", None), "pgcode", None) == "55P03":
                        session.rollback()
                        results.append({"result": "deferred_locked", "stage_id": str(stage.id)})
                        seen_stage_ids.add(stage.id)
                        continue
                    raise
                run = session.get(ProjectRoutineRun, run.id, populate_existing=True)
                if run is None:
                    session.rollback()
                    seen_stage_ids.add(stage.id)
                    continue
                mode, error_code = resolve_run_dispatch_mode(run)
                if mode == "invalid":
                    session.rollback()
                    results.append({"result": "held", "error_code": error_code, "stage_id": str(stage.id)})
                    seen_stage_ids.add(stage.id)
                    continue
                if mode != CLOUD_INBOX or run.status not in ("queued", "running", "waiting"):
                    session.rollback()
                    seen_stage_ids.add(stage.id)
                    continue
                # Re-read stage locked fields + mode after run lock acquired.
                fields = session.execute(
                    text(
                        "SELECT status, current_attempt_id, next_attempt_number, not_before, "
                        "stage_snapshot, required_inputs, phase_order, phase_key, stage_key, "
                        "routine_id FROM project_routine_run_stages WHERE id=:id FOR UPDATE"
                    ),
                    {"id": stage.id},
                ).mappings().first()
                if fields is None or fields["status"] != "ready":
                    session.rollback()
                    seen_stage_ids.add(stage.id)
                    continue
                if fields["not_before"] is not None and float(fields["not_before"]) > now:
                    session.rollback()
                    seen_stage_ids.add(stage.id)
                    continue
                if fields["current_attempt_id"] is not None:
                    current = session.get(ProjectRoutineStageAttempt, fields["current_attempt_id"])
                    if current is not None and current.status in ("eligible", "leased", "running"):
                        session.rollback()
                        results.append({"result": "reused", "stage_id": str(stage.id), "attempt_id": str(current.id)})
                        seen_stage_ids.add(stage.id)
                        continue
                routine = session.get(ProjectRoutine, fields["routine_id"])
                project = session.get(Project, run.project_id)
                organization = session.get(Organization, run.organization_id)
                if (
                    routine is None
                    or routine.status != "active"
                    or project is None
                    or project.status != "active"
                    or project.archived_at is not None
                    or organization is None
                    or organization.status != "active"
                ):
                    session.rollback()
                    break
                snapshot = dict(fields["stage_snapshot"] or {})
                required_raw = snapshot.get("required_inputs")
                if required_raw is None:
                    required_raw = fields["required_inputs"] or []
                required_inputs = normalize_required_inputs(required_raw)
                stage_timeout = snapshot.get("timeout_seconds")
                fallback_timeout = (
                    int(stage_timeout)
                    if isinstance(stage_timeout, int) and stage_timeout > 0
                    else max(1, int(runtime_wait_seconds or 300))
                )
                required_inputs = [
                    {
                        **rule,
                        "timeout_seconds": int(rule["timeout_seconds"])
                        if isinstance(rule.get("timeout_seconds"), int) and rule["timeout_seconds"] > 0
                        else fallback_timeout,
                    }
                    for rule in required_inputs
                ]
                # Phase join proof: all required stages in strictly earlier phases
                # must be terminal complete/skipped; same-phase siblings stay parallel.
                earlier = session.scalars(
                    select(ProjectRoutineRunStage).where(
                        ProjectRoutineRunStage.run_id == run.id,
                        ProjectRoutineRunStage.phase_order < int(fields["phase_order"]),
                    )
                ).all()
                earlier_unfinished = False
                for sibling in earlier:
                    sibling_snapshot = sibling.stage_snapshot or {}
                    if bool(sibling_snapshot.get("required", True)) and sibling.status not in ("completed", "skipped"):
                        earlier_unfinished = True
                        break
                if earlier_unfinished:
                    session.rollback()
                    seen_stage_ids.add(stage.id)
                    continue
                if not _has_approved_workspace(session, run.organization_id, run.project_id):
                    session.execute(
                        text(
                            "UPDATE project_routine_run_stages SET waiting_reason='workspace_unapproved', "
                            "updated_at=:now WHERE id=:id"
                        ),
                        {"now": now, "id": stage.id},
                    )
                    session.execute(
                        text(
                            "UPDATE project_routine_runs SET status='waiting', updated_at=:now "
                            "WHERE id=:id AND status IN ('queued','running','waiting')"
                        ),
                        {"now": now, "id": run.id},
                    )
                    session.commit()
                    results.append({"result": "waiting_workspace_unapproved", "stage_id": str(stage.id)})
                    seen_stage_ids.add(stage.id)
                    continue
                agent_public_id = str(snapshot.get("agent_public_id") or "").strip()
                if not agent_public_id:
                    session.rollback()
                    seen_stage_ids.add(stage.id)
                    continue
                published_agent = session.scalar(
                    select(AgentDefinition.id).where(
                        AgentDefinition.organization_id == run.organization_id,
                        AgentDefinition.project_id == run.project_id,
                        AgentDefinition.public_id == agent_public_id,
                        AgentDefinition.lifecycle_state == "published",
                    )
                )
                if published_agent is None:
                    session.rollback()
                    results.append({"result": "skipped_agent_unavailable", "stage_id": str(stage.id)})
                    seen_stage_ids.add(stage.id)
                    continue
                artifacts = [
                    {
                        "id": str(artifact.id),
                        "stage_key": artifact.stage_key,
                        "logical_path": artifact.logical_path,
                        "version": artifact.version,
                        "sha256": artifact.sha256,
                        "content": artifact.content,
                    }
                    for artifact in session.scalars(
                        select(ProjectRoutineArtifact)
                        .join(ProjectRoutineRunStage, ProjectRoutineRunStage.id == ProjectRoutineArtifact.run_stage_id)
                        .where(
                            ProjectRoutineArtifact.organization_id == run.organization_id,
                            ProjectRoutineArtifact.project_id == run.project_id,
                            ProjectRoutineArtifact.run_id == run.id,
                            ProjectRoutineRunStage.phase_order < int(fields["phase_order"]),
                            ProjectRoutineArtifact.visibility.in_(("run", "project", "phase")),
                        )
                        .order_by(
                            ProjectRoutineRunStage.phase_order.asc(),
                            ProjectRoutineRunStage.stage_order.asc(),
                            ProjectRoutineArtifact.created_at.asc(),
                        )
                    ).all()
                ]
                attempt_number = int(fields["next_attempt_number"] or 1)
                timeout = snapshot.get("timeout_seconds")
                wait_seconds = int(timeout) if isinstance(timeout, int) and timeout > 0 else 300
                attempt = ProjectRoutineStageAttempt(
                    organization_id=run.organization_id,
                    project_id=run.project_id,
                    run_id=run.id,
                    routine_id=routine.id,
                    run_stage_id=stage.id,
                    stage_key=fields["stage_key"],
                    agent_public_id=agent_public_id,
                    attempt_number=attempt_number,
                    status="eligible",
                    fence=0,
                    lease_seconds=120,
                    context={
                        "organization_id": str(run.organization_id),
                        "project_id": str(run.project_id),
                        "routine_id": str(routine.id),
                        "run_id": str(run.id),
                        "run_stage_id": str(stage.id),
                        "stage_key": fields["stage_key"],
                        "phase_key": fields["phase_key"],
                        "stage_name": snapshot.get("stage_name") or stage.stage_name,
                        "instructions": snapshot.get("instructions") or "",
                        "input_refs": list(snapshot.get("input_refs") or []),
                        "output_contract": dict(snapshot.get("output_contract") or {}),
                        "required": bool(snapshot.get("required", True)),
                        "visibility": "run",
                        "agent_public_id": agent_public_id,
                        "room_session_id": str(run.target_chat_session_id),
                        "attempt_id": None,
                        "attempt_number": attempt_number,
                        "dispatch_mode": CLOUD_INBOX,
                        "required_inputs": required_inputs,
                        "upstream_artifact_refs": [
                            {
                                "id": artifact["id"],
                                "stage_key": artifact["stage_key"],
                                "logical_path": artifact["logical_path"],
                                "version": artifact["version"],
                                "sha256": artifact["sha256"],
                            }
                            for artifact in artifacts
                        ],
                        "prompt": _stage_prompt(snapshot, artifacts, required_inputs),
                        "resume": {
                            "run_id": str(run.id),
                            "run_stage_id": str(stage.id),
                            "stage_key": fields["stage_key"],
                            "phase_key": fields["phase_key"],
                            "attempt_number": attempt_number,
                            "routine_id": str(routine.id),
                        },
                    },
                    created_at=now,
                    updated_at=now,
                    eligible_expires_at=now + wait_seconds,
                )
                session.add(attempt)
                session.flush()
                attempt.context = {**attempt.context, "attempt_id": str(attempt.id), "resume": {**attempt.context["resume"], "attempt_id": str(attempt.id)}}
                session.execute(
                    text(
                        "UPDATE project_routine_run_stages SET current_attempt_id=:attempt_id, "
                        "next_attempt_number=:next_number, required_inputs=CAST(:required AS jsonb), "
                        "status='waiting', waiting_reason='runtime_eligible', updated_at=:now WHERE id=:id"
                    ),
                    {
                        "attempt_id": attempt.id,
                        "next_number": attempt_number + 1,
                        "required": json.dumps(required_inputs),
                        "now": now,
                        "id": stage.id,
                    },
                )
                handoff = session.scalar(
                    select(ProjectRoutineHandoff).where(
                        ProjectRoutineHandoff.run_id == run.id,
                        ProjectRoutineHandoff.target_phase_key == fields["phase_key"],
                        ProjectRoutineHandoff.kind == "phase_ready",
                        ProjectRoutineHandoff.state == "pending",
                    )
                )
                if handoff is not None:
                    handoff.state = "accepted"
                    handoff.updated_at = now
                run.updated_at = now
                SqlAlchemyRoutineStore(engine)._append_run_event(
                    session,
                    run,
                    "stage.attempt_published",
                    payload={
                        "attempt_id": str(attempt.id),
                        "attempt_number": attempt_number,
                        "stage_key": fields["stage_key"],
                        "mode": CLOUD_INBOX,
                        "required_input_count": len(required_inputs),
                    },
                    stage_key=fields["stage_key"],
                    now=now,
                )
                session.commit()
                results.append({"result": "published", "stage_id": str(stage.id), "attempt_id": str(attempt.id)})
                published = True
            except OperationalError as exc:
                session.rollback()
                if getattr(getattr(exc, "orig", None), "pgcode", None) == "55P03":
                    results.append({"result": "deferred_locked"})
                    break
                raise
            except Exception:
                session.rollback()
                raise
        if not published:
            break
    return results


def expire_cloud_waiting_attempts(engine, *, now: float, limit: int = 100) -> list[dict[str, Any]]:
    """Expire unclaimed eligible cloud attempts without a lease at their deadline."""
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    expired: list[dict[str, Any]] = []
    if not cloud_dispatch_enabled():
        return expired
    routine_store = SqlAlchemyRoutineStore(engine)
    with sessions() as session:
        candidates = list(
            session.scalars(
                select(ProjectRoutineStageAttempt)
                .join(ProjectRoutineRun, ProjectRoutineRun.id == ProjectRoutineStageAttempt.run_id)
                .where(
                    ProjectRoutineStageAttempt.status == "eligible",
                    ProjectRoutineStageAttempt.eligible_expires_at.is_not(None),
                    ProjectRoutineStageAttempt.eligible_expires_at <= now,
                    ProjectRoutineRun.snapshot["runtime_dispatch"]["mode"].astext == CLOUD_INBOX,
                )
                .order_by(ProjectRoutineStageAttempt.created_at.asc())
                .limit(max(1, min(limit, 200)))
            ).all()
        )
        for attempt in candidates:
            try:
                lock_run_mutation_serialization(session, attempt.run_id)
                locked_attempt = session.scalar(
                    select(ProjectRoutineStageAttempt)
                    .where(ProjectRoutineStageAttempt.id == attempt.id)
                    .with_for_update()
                )
                stage = session.scalar(
                    select(ProjectRoutineRunStage).where(ProjectRoutineRunStage.id == attempt.run_stage_id).with_for_update()
                )
                run = session.scalar(
                    select(ProjectRoutineRun).where(ProjectRoutineRun.id == attempt.run_id).with_for_update()
                )
                if (
                    locked_attempt is None
                    or stage is None
                    or run is None
                    or locked_attempt.status != "eligible"
                    or locked_attempt.eligible_expires_at is None
                    or float(locked_attempt.eligible_expires_at) > now
                ):
                    session.rollback()
                    continue
                attempt = locked_attempt
                # Retain the protocol's expired attempt status even when the
                # stage retries or the run is already terminal from a sibling.
                attempt.status = "expired"
                attempt.updated_at = now
                attempt.completed_at = now
                if run.status not in ("queued", "running", "waiting") or stage.status in (
                    "completed",
                    "failed",
                    "cancelled",
                    "skipped",
                ):
                    session.commit()
                    expired.append({"attempt_id": str(attempt.id), "result": "expired_duplicate_skipped"})
                    continue
                stage.attempt = max(int(stage.attempt or 0), int(attempt.attempt_number))
                routine_store.apply_fail_flow_stage_in_session(
                    session,
                    stage=stage,
                    run=run,
                    code="routine.runtime_unavailable",
                    message="cloud runtime host was unavailable before the eligible attempt deadline",
                    now=now,
                )
                session.commit()
                expired.append({"attempt_id": str(attempt.id), "result": "expired_runtime_unavailable"})
            except Exception:
                session.rollback()
                raise
    return expired


def expire_cloud_required_input_waits(engine, *, now: float, limit: int = 100) -> list[dict[str, Any]]:
    """Apply the earliest-unmet required-input deadline for started cloud attempts."""
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    expired: list[dict[str, Any]] = []
    if not cloud_dispatch_enabled():
        return expired
    protocol_store = SqlAlchemyRuntimeProtocolStore(engine)
    routine_store = SqlAlchemyRoutineStore(engine)
    with sessions() as session:
        candidates = list(
            session.scalars(
                select(ProjectRoutineStageAttempt)
                .join(ProjectRoutineRun, ProjectRoutineRun.id == ProjectRoutineStageAttempt.run_id)
                .where(
                    ProjectRoutineStageAttempt.status.in_(("leased", "running")),
                    ProjectRoutineStageAttempt.started_at.is_not(None),
                    ProjectRoutineStageAttempt.required_input_deadline_at.is_not(None),
                    ProjectRoutineStageAttempt.required_input_deadline_at <= now,
                    ProjectRoutineRun.snapshot["runtime_dispatch"]["mode"].astext == CLOUD_INBOX,
                )
                .order_by(ProjectRoutineStageAttempt.required_input_deadline_at.asc())
                .limit(max(1, min(limit, 200)))
            ).all()
        )
        for attempt in candidates:
            try:
                lock_run_mutation_serialization(session, attempt.run_id)
                locked_attempt = session.scalar(
                    select(ProjectRoutineStageAttempt)
                    .where(ProjectRoutineStageAttempt.id == attempt.id)
                    .with_for_update()
                )
                stage = session.scalar(
                    select(ProjectRoutineRunStage).where(ProjectRoutineRunStage.id == attempt.run_stage_id).with_for_update()
                )
                run = session.scalar(
                    select(ProjectRoutineRun).where(ProjectRoutineRun.id == attempt.run_id).with_for_update()
                )
                if (
                    locked_attempt is None
                    or stage is None
                    or run is None
                    or locked_attempt.status not in ("leased", "running")
                    or locked_attempt.started_at is None
                    or locked_attempt.required_input_deadline_at is None
                    or float(locked_attempt.required_input_deadline_at) > now
                ):
                    session.rollback()
                    continue
                missing = protocol_store.required_inputs_missing(session, locked_attempt)
                if not missing:
                    locked_attempt.required_input_deadline_at = None
                    locked_attempt.updated_at = now
                    session.commit()
                    continue
                deadlines = []
                for rule in missing:
                    if not isinstance(rule, dict) or "timeout_seconds" not in rule:
                        continue
                    timeout = rule.get("timeout_seconds")
                    if isinstance(timeout, int) and timeout > 0:
                        deadlines.append(float(locked_attempt.started_at) + timeout)
                earliest = min(deadlines) if deadlines else float(locked_attempt.started_at) + 300.0
                if earliest > now:
                    locked_attempt.required_input_deadline_at = earliest
                    locked_attempt.updated_at = now
                    session.commit()
                    continue
                locked_attempt.status = "failed"
                locked_attempt.updated_at = now
                locked_attempt.completed_at = now
                stage.attempt = max(int(stage.attempt or 0), int(locked_attempt.attempt_number))
                routine_store.apply_fail_flow_stage_in_session(
                    session,
                    stage=stage,
                    run=run,
                    code="routine.required_input_timeout",
                    message="required peer input was not received and acted on before deadline",
                    now=now,
                )
                session.commit()
                expired.append({"attempt_id": str(locked_attempt.id), "result": "expired_required_input_timeout"})
            except Exception:
                session.rollback()
                raise
    return expired
