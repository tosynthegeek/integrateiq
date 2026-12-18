"""UTC recurrence rules shared by publication and timer dispatch."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Self

from cronsim import CronSim, CronSimError
from pydantic import Field, model_validator

from integrateiq.modules.mapping.rules import Rule
from integrateiq.modules.triggers import inputs


class ScheduleTrigger(Rule):
    type: Literal["schedule"]
    timezone: Literal["UTC"] = "UTC"
    interval_seconds: int | None = Field(default=None, ge=60, le=31_536_000)
    cron: str | None = Field(default=None, max_length=100, pattern=r"^[0-9*,/ -]+$")
    missed_run_policy: Literal["latest", "skip"] = "latest"
    overlap_policy: Literal["forbid", "allow"] = "forbid"
    enabled: bool = True
    event: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_schedule(self) -> Self:
        if (self.interval_seconds is None) == (self.cron is None):
            raise ValueError("Choose one interval or cron expression")
        if self.cron is not None:
            if len(self.cron.split()) != 5:
                raise ValueError("Cron requires five numeric fields")
            try:
                self.after(datetime(2000, 1, 1, tzinfo=UTC))
            except CronSimError, StopIteration, OverflowError:
                raise ValueError("Invalid UTC cron expression") from None
        # Scheduled input lives in the published definition. Keep submissions
        # inline so the timer never performs external I/O under a row lock.
        raw = inputs.encode(self.event)
        if len(raw) > inputs.INLINE_LIMIT:
            raise ValueError("Scheduled input exceeds the inline limit")
        inputs.decode(raw)
        return self

    def after(self, instant: datetime) -> datetime:
        instant = instant.astimezone(UTC)
        if self.interval_seconds is not None:
            return instant + timedelta(seconds=self.interval_seconds)
        assert self.cron is not None
        return next(CronSim(self.cron, instant))

    def window(self, due: datetime, now: datetime) -> tuple[datetime, datetime]:
        """Find the latest due and first future occurrence without walking a backlog."""
        due, now = due.astimezone(UTC), now.astimezone(UTC)
        if now < due:
            raise ValueError("Schedule is not due")
        if self.interval_seconds is not None:
            interval = timedelta(seconds=self.interval_seconds)
            latest = due + ((now - due) // interval) * interval
            return latest, latest + interval
        assert self.cron is not None
        # Reverse iteration is exclusive. Include an exact minute boundary.
        latest = next(CronSim(self.cron, now + timedelta(microseconds=1), reverse=True))
        return latest, self.after(now)
