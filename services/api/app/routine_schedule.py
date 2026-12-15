"""Project routine schedule normalization and next-run calculation.

Routines are not per-message schedules. This module is deliberately independent
of the chat `ScheduleStore`: it supports IANA timezones, weekday sets, DST gap
handling, and one-next-run calculation.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class RoutineScheduleError(ValueError):
    """A routine schedule is invalid or cannot resolve a future run."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _integer(value: Any, *, code: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or value < minimum or value > maximum:
        raise RoutineScheduleError(code)
    return value


def _timezone(value: Any) -> str:
    name = str(value or "UTC").strip()
    if not name:
        raise RoutineScheduleError("routine.schedule_timezone_invalid")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RoutineScheduleError("routine.schedule_timezone_invalid") from exc
    return name


def _days(value: Any) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise RoutineScheduleError("routine.schedule_days_invalid")
    normalized: list[int] = []
    for item in value:
        day = _integer(item, code="routine.schedule_days_invalid", minimum=0, maximum=6)
        if day not in normalized:
            normalized.append(day)
    return normalized


def normalize_schedule(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize an interval or daily schedule.

    The returned shape is the same for both kinds so callers can store it
    without reinterpreting frontend field presence.
    """

    if not isinstance(payload, Mapping):
        raise RoutineScheduleError("routine.schedule_invalid")
    kind = str(payload.get("kind") or "").strip().lower()
    if kind == "interval":
        interval = _integer(
            payload.get("interval_minutes"),
            code="routine.schedule_interval_invalid",
            minimum=1,
            maximum=1440,
        )
        return {
            "kind": "interval",
            "interval_minutes": interval,
            "hour": None,
            "minute": None,
            "days": [],
            "timezone": _timezone(payload.get("timezone", "UTC")),
        }
    if kind == "daily":
        hour = _integer(
            payload.get("hour"),
            code="routine.schedule_daily_time_invalid",
            minimum=0,
            maximum=23,
        )
        minute = _integer(
            payload.get("minute"),
            code="routine.schedule_daily_time_invalid",
            minimum=0,
            maximum=59,
        )
        return {
            "kind": "daily",
            "interval_minutes": None,
            "hour": hour,
            "minute": minute,
            "days": _days(payload.get("days")),
            "timezone": _timezone(payload.get("timezone")),
        }
    raise RoutineScheduleError("routine.schedule_kind_invalid")


def _valid_local_candidate(naive: datetime, zone: ZoneInfo) -> datetime | None:
    """Return the first valid local wall-clock minute at or after ``naive``.

    A DST spring-forward gap removes local times. Python's ``zoneinfo`` maps a
    nonexistent 02:30 to 03:30 when round-tripped, but the product policy is the
    first valid minute after the gap (03:00), so probe minute by minute.
    """

    for offset in range(0, 181):
        candidate = naive + timedelta(minutes=offset)
        aware = candidate.replace(tzinfo=zone)
        roundtrip = aware.astimezone(UTC).astimezone(zone)
        if roundtrip.replace(tzinfo=None) == candidate:
            # fold=0 selects the earlier occurrence for an ambiguous time.
            return aware.replace(fold=0)
    return None


def _next_daily_run(schedule: Mapping[str, Any], now: datetime) -> float:
    zone = ZoneInfo(str(schedule["timezone"]))
    local_now = now.astimezone(zone)
    allowed = set(schedule.get("days") or [])
    desired_time = time(int(schedule["hour"]), int(schedule["minute"]))
    for day_offset in range(0, 9):
        target_date: date = local_now.date() + timedelta(days=day_offset)
        # Python weekday: Monday=0; PDO routine days: Sunday=0.
        pdo_weekday = (target_date.weekday() + 1) % 7
        if allowed and pdo_weekday not in allowed:
            continue
        naive = datetime.combine(target_date, desired_time)
        candidate = _valid_local_candidate(naive, zone)
        if candidate is None:
            continue
        if candidate > local_now:
            return candidate.astimezone(UTC).timestamp()
    raise RoutineScheduleError("routine.schedule_no_future_run")


def compute_next_run(
    schedule: Mapping[str, Any],
    now: datetime,
    last_run: datetime | None = None,
) -> float:
    """Return the next UTC epoch for a normalized schedule.

    Interval cadence is measured from the dispatch time (``now``), not from the
    last reply. ``last_run`` is accepted for callers that need to explain a
    schedule but does not change the next interval boundary.
    """

    if now.tzinfo is None:
        raise RoutineScheduleError("routine.schedule_now_naive")
    normalized = normalize_schedule(schedule)
    if normalized["kind"] == "interval":
        return (now.astimezone(UTC) + timedelta(minutes=normalized["interval_minutes"])).timestamp()
    return _next_daily_run(normalized, now.astimezone(UTC))


def latest_due_slot(schedule: Mapping[str, Any], due_at: float, now: datetime) -> float:
    """Return the most recent missed occurrence at or after ``due_at``.

    A routine that was offline for several intervals must create one catch-up
    run for the most recent missed slot, not a replay of every slot. Daily
    schedules walk backward over their eligible local dates.
    """

    if now.tzinfo is None:
        raise RoutineScheduleError("routine.schedule_now_naive")
    normalized = normalize_schedule(schedule)
    due = datetime.fromtimestamp(float(due_at), UTC)
    if due > now.astimezone(UTC):
        return due.timestamp()
    if normalized["kind"] == "interval":
        interval_seconds = float(normalized["interval_minutes"]) * 60.0
        missed = int((now.astimezone(UTC).timestamp() - due.timestamp()) // interval_seconds)
        return due.timestamp() + (missed * interval_seconds)

    zone = ZoneInfo(str(normalized["timezone"]))
    local_now = now.astimezone(zone)
    allowed = set(normalized.get("days") or [])
    desired_time = time(int(normalized["hour"]), int(normalized["minute"]))
    latest: datetime | None = None
    for day_offset in range(0, 10):
        target_date: date = local_now.date() - timedelta(days=day_offset)
        pdo_weekday = (target_date.weekday() + 1) % 7
        if allowed and pdo_weekday not in allowed:
            continue
        candidate = _valid_local_candidate(
            datetime.combine(target_date, desired_time),
            zone,
        )
        if candidate is None or candidate > local_now:
            continue
        if candidate.astimezone(UTC) >= due:
            latest = candidate
            break
    return latest.astimezone(UTC).timestamp() if latest is not None else due.timestamp()



def next_daily_run(schedule: Mapping[str, Any], now: datetime) -> float:
    """Public daily-only helper used by focused scheduler tests."""

    normalized = normalize_schedule(schedule)
    if normalized["kind"] != "daily":
        raise RoutineScheduleError("routine.schedule_kind_invalid")
    if now.tzinfo is None:
        raise RoutineScheduleError("routine.schedule_now_naive")
    return _next_daily_run(normalized, now.astimezone(UTC))
