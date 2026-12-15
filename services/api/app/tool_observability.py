"""Finite file-tool diagnostics. Public references and fault classes only."""
import logging

_log = logging.getLogger("pdo.tool")
_EVENTS = frozenset(("accepted", "call_observed", "terminal", "recovered", "deadline_late"))
_HEALTH = frozenset(("schema_unready", "affinity_unproved", "ownership_lost", "cleanup_uncertain", "sequence_exhausted",
                     "projection_backlog", "projection_integrity", "shutdown_unsettled", "clock_regression"))


def diagnostic(kind, event):
    if kind not in _EVENTS:
        raise ValueError("unknown file-tool diagnostic")
    _log.info("pdo.tool.%s", kind, extra={"pdo_tool": {
        **event.origin(), "inspection_request_id": event.inspection_request_id, "source_message_id": event.source_message_id,
        "source_message_uid": event.source_message_uid, "agent_public_id": event.agent_public_id,
        "runtime_session_id": event.runtime_session_id, "delivery_id": event.delivery_id, "tool_call_id": event.tool_call_id,
        "status": event.status, "version": event.sequence, "reason": event.error.code if event.error else None,
    }})


def health(reason):
    if reason not in _HEALTH:
        raise ValueError("unknown file-tool health reason")
    _log.warning("pdo.tool.health", extra={"pdo_tool": {"reason": reason}})
