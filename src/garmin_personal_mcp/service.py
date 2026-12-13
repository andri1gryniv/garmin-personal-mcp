"""Validate date ranges and enrich activity details with zone durations."""

from datetime import date, timedelta
from typing import Protocol

from .models import Activities, Activity, ActivityDetails, DailyMetric, Days


class GarminError(Exception):
    """Only safe, fixed messages may cross the MCP boundary."""


class GarminData(Protocol):
    """The typed reads needed by the service."""

    def daily[T: DailyMetric](
        self, metric: type[T], start: date, end: date
    ) -> Days[T]: ...

    def activities(
        self, start: date, end: date, offset: int, limit: int
    ) -> Activities: ...

    def activity(self, activity_id: int) -> ActivityDetails: ...


class GarminService:
    """Provide daily and activity data for the read-only MCP tools."""

    def __init__(self, data: GarminData) -> None:
        self._data = data

    def daily[T: DailyMetric](
        self, metric: type[T], start: date, end: date | None
    ) -> Days[T]:
        """Read up to 31 inclusive calendar days."""
        end = end or start
        if not 0 <= (end - start).days < 31:
            raise GarminError(
                "Use an inclusive range of 1–31 days, earliest date first."
            )
        return self._data.daily(metric, start, end)

    def activities(self, start: date, end: date, offset: int, limit: int) -> Activities:
        """Return one page of activities in Garmin's local date range."""
        if end < start:
            raise GarminError("end_date must be on or after start_date.")
        return self._data.activities(start, end, offset, limit)

    def activity(self, activity_id: int) -> ActivityDetails:
        """Add zone durations from the matching activity summary."""
        details = self._data.activity(activity_id)
        summary = self._find_activity_summary(details)
        if summary is not None:
            details.heart_rate_zone_seconds = summary.heart_rate_zone_seconds
            details.power_zone_seconds = summary.power_zone_seconds
        return details

    def _find_activity_summary(self, details: ActivityDetails) -> Activity | None:
        """Check one page for the matching summary, using adjacent dates for UTC starts."""
        if details.local_date:
            start = end = details.local_date
        elif details.start_utc:
            day = details.start_utc.date()
            start, end = day - timedelta(days=1), day + timedelta(days=1)
        else:
            return None

        page = self.activities(start, end, offset=0, limit=99)
        for activity in page.activities:
            if activity.activity_id == details.activity_id:
                return activity
        return None
