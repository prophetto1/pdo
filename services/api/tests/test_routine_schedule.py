from datetime import UTC, datetime

import pytest

from app.routine_schedule import (
    RoutineScheduleError,
    compute_next_run,
    latest_due_slot,
    normalize_schedule,
    next_daily_run,
)


def test_interval_next_run_is_from_dispatch_time() -> None:
    schedule = normalize_schedule({"kind": "interval", "interval_minutes": 30})
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    assert compute_next_run(schedule, now) == datetime(
        2026, 12, 10, 12, 30, tzinfo=UTC
    ).timestamp()


def test_daily_uses_iana_timezone() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 9,
            "minute": 0,
            "days": [],
            "timezone": "America/Phoenix",
        }
    )
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)  # 05:00 Phoenix
    assert compute_next_run(schedule, now) == datetime(
        2026, 12, 10, 16, 0, tzinfo=UTC
    ).timestamp()


def test_daily_weekday_set_skips_weekend() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 9,
            "minute": 0,
            "days": [1, 2, 3, 4, 5],
            "timezone": "America/Phoenix",
        }
    )
    # Friday 2026-12-11 16:00 UTC is 09:00 Phoenix; the next run is Monday.
    now = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)
    assert compute_next_run(schedule, now) == datetime(
        2026, 12, 14, 16, 0, tzinfo=UTC
    ).timestamp()


def test_empty_days_means_every_day() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 9,
            "minute": 0,
            "days": [],
            "timezone": "America/Phoenix",
        }
    )
    now = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)  # Friday 09:00 Phoenix
    assert next_daily_run(schedule, now) == datetime(
        2026, 12, 12, 16, 0, tzinfo=UTC
    ).timestamp()


def test_dst_spring_forward_gap_resolves_to_first_valid_minute() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 2,
            "minute": 30,
            "days": [],
            "timezone": "America/New_York",
        }
    )
    now = datetime(2026, 3, 8, 5, 0, tzinfo=UTC)  # 00:00 EST
    assert compute_next_run(schedule, now) == datetime(
        2026, 3, 8, 7, 0, tzinfo=UTC
    ).timestamp()  # 03:00 EDT


def test_dst_fall_back_ambiguous_time_uses_earlier_utc_instant() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 1,
            "minute": 30,
            "days": [],
            "timezone": "America/New_York",
        }
    )
    now = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)  # 00:00 EDT
    assert compute_next_run(schedule, now) == datetime(
        2026, 11, 1, 5, 30, tzinfo=UTC
    ).timestamp()  # 01:30 EDT, fold=0


def test_missed_daily_slot_advances_to_next_future_run() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 9,
            "minute": 0,
            "days": [],
            "timezone": "America/Phoenix",
        }
    )
    now = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)  # 11:00 Phoenix
    assert compute_next_run(schedule, now) == datetime(
        2026, 12, 11, 16, 0, tzinfo=UTC
    ).timestamp()


def test_latest_due_slot_uses_most_recent_interval() -> None:
    schedule = normalize_schedule({"kind": "interval", "interval_minutes": 15})
    due = datetime(2026, 12, 10, 12, 0, tzinfo=UTC).timestamp()
    now = datetime(2026, 12, 10, 13, 7, tzinfo=UTC)
    assert latest_due_slot(schedule, due, now) == datetime(
        2026, 12, 10, 13, 0, tzinfo=UTC
    ).timestamp()


def test_latest_due_slot_uses_most_recent_daily_slot() -> None:
    schedule = normalize_schedule(
        {
            "kind": "daily",
            "hour": 9,
            "minute": 0,
            "days": [],
            "timezone": "America/Phoenix",
        }
    )
    due = datetime(2026, 12, 7, 16, 0, tzinfo=UTC).timestamp()
    now = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)  # 11:00 Phoenix
    assert latest_due_slot(schedule, due, now) == datetime(
        2026, 12, 10, 16, 0, tzinfo=UTC
    ).timestamp()



@pytest.mark.parametrize(
    "payload, code",
    [
        ({"kind": "interval", "interval_minutes": 0}, "routine.schedule_interval_invalid"),
        ({"kind": "interval", "interval_minutes": 1441}, "routine.schedule_interval_invalid"),
        ({"kind": "daily", "hour": 24, "minute": 0}, "routine.schedule_daily_time_invalid"),
        ({"kind": "daily", "hour": 9, "minute": 60}, "routine.schedule_daily_time_invalid"),
        (
            {"kind": "daily", "hour": 9, "minute": 0, "days": [7]},
            "routine.schedule_days_invalid",
        ),
        (
            {"kind": "daily", "hour": 9, "minute": 0, "timezone": "Not/AZone"},
            "routine.schedule_timezone_invalid",
        ),
        ({"kind": "weekly", "hour": 9, "minute": 0}, "routine.schedule_kind_invalid"),
    ],
)
def test_invalid_schedule_combinations_are_rejected(payload: dict, code: str) -> None:
    with pytest.raises(RoutineScheduleError, match=code):
        normalize_schedule(payload)
