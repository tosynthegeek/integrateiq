from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from integrateiq.modules.triggers.timing import ScheduleTrigger

START = datetime(2028, 2, 28, 23, 59, tzinfo=UTC)


def schedule(**fields: Any) -> ScheduleTrigger:
    return ScheduleTrigger.model_validate({"type": "schedule", **fields})


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"interval_seconds": True},
        {"interval_seconds": 59},
        {"interval_seconds": 31_536_001},
        {"cron": "0 0 0 * * *"},
        {"cron": "*/0 * * * *"},
        {"cron": "0 12 31 2 *"},
        {"cron": "60 0 * * *"},
        {"cron": "@daily"},
        {"cron": "* * * * *", "interval_seconds": 60},
        {"interval_seconds": 60, "timezone": "Africa/Lagos"},
        {"interval_seconds": 60, "overlap_policy": "replace"},
        {"interval_seconds": 60, "missed_run_policy": "all"},
        {"interval_seconds": 60, "event": {"price": 1.5}},
        {"interval_seconds": 60, "event": {"memo": "x" * 65536}},
    ],
)
def test_reject_invalid_timer(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        schedule(**fields)


def test_interval_keeps_anchor_across_long_outage() -> None:
    rule = schedule(interval_seconds=61)
    due = rule.after(START.replace(microsecond=500))
    assert due == START + timedelta(seconds=61, microseconds=500)
    latest = due + timedelta(seconds=61 * 1_000_000)
    following = latest + timedelta(seconds=61)
    assert rule.window(due, following - timedelta(microseconds=1)) == (
        latest,
        following,
    )
    assert rule.window(due, latest) == (latest, following)
    with pytest.raises(ValueError):
        rule.window(due, START)


def test_cron_matches_exact_boundary_in_utc_and_leap_years() -> None:
    rule = schedule(cron="0 0 29 2 *")
    due = rule.after(START.astimezone(timezone(timedelta(hours=1))))
    assert due == datetime(2028, 2, 29, tzinfo=UTC)
    following = due.replace(year=2032)
    assert rule.window(due, due) == (due, following)
    assert rule.window(due, following) == (following, due.replace(year=2036))


def test_cron_skips_empty_days_and_preserves_minutes() -> None:
    rule = schedule(cron="*/15 8-9 * * 1-5")
    friday = datetime(2026, 12, 18, 9, 45, tzinfo=UTC)
    monday = datetime(2026, 12, 21, 8, tzinfo=UTC)
    assert rule.after(friday) == monday
    assert rule.window(friday, monday + timedelta(minutes=29, seconds=59)) == (
        monday + timedelta(minutes=15),
        monday + timedelta(minutes=30),
    )
