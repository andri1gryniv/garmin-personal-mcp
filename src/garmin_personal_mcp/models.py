"""Project Garmin responses onto the documented metrics exposed to MCP."""

from datetime import UTC, datetime
from datetime import date as CalendarDate
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


def utc(value: datetime) -> datetime:
    """Convert a Garmin GMT timestamp to UTC, treating a missing offset as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


Timestamp = Annotated[datetime, AfterValidator(utc)]


class Metric(BaseModel):
    """Map nested Garmin camelCase fields to snake_case names in MCP schemas."""

    model_config = ConfigDict(
        json_schema_mode_override="serialization", allow_inf_nan=False
    )


class DailyMetric(Metric):
    """A measurement grouped by the calendar date Garmin assigns to it."""

    date: CalendarDate = Field(validation_alias="calendarDate")


class DailySummary(DailyMetric):
    """Garmin daily steps, calories burned in kcal and resting heart rate in bpm."""

    steps: int | None = Field(
        None, validation_alias=AliasPath("movement", "steps", "value")
    )
    total_kcal: int | None = Field(
        None, validation_alias=AliasPath("calories", "burnedTotal")
    )
    active_kcal: int | None = Field(
        None, validation_alias=AliasPath("calories", "burnedActive")
    )
    resting_heart_rate_bpm: int | None = Field(
        None, validation_alias=AliasPath("heartRate", "restingValue")
    )


class Sleep(DailyMetric):
    """Garmin sleep window in UTC, stage durations in seconds and overall score."""

    start_utc: Timestamp | None = Field(None, validation_alias="sleepStartTimestampGMT")
    end_utc: Timestamp | None = Field(None, validation_alias="sleepEndTimestampGMT")
    duration_seconds: int | None = Field(None, validation_alias="sleepTimeSeconds")
    deep_seconds: int | None = Field(None, validation_alias="deepSleepSeconds")
    light_seconds: int | None = Field(None, validation_alias="lightSleepSeconds")
    rem_seconds: int | None = Field(None, validation_alias="remSleepSeconds")
    awake_seconds: int | None = Field(None, validation_alias="awakeSleepSeconds")
    score: int | None = Field(
        None, validation_alias=AliasPath("sleepScores", "overall", "value")
    )


class HRV(DailyMetric):
    """Overnight and weekly HRV in milliseconds, with Garmin's HRV status."""

    overnight_average_ms: int | None = Field(None, validation_alias="lastNightAvg")
    highest_five_minute_average_ms: int | None = Field(
        None, validation_alias="lastNight5MinHigh"
    )
    weekly_average_ms: int | None = Field(None, validation_alias="weeklyAvg")
    status: str | None = None


class BodyBattery(DailyMetric):
    """Body Battery levels, charge and drain in points from Garmin's daily summary."""

    minimum: int | None = Field(
        None, validation_alias=AliasPath("bodyBattery", "minValue")
    )
    maximum: int | None = Field(
        None, validation_alias=AliasPath("bodyBattery", "maxValue")
    )
    latest: int | None = Field(
        None, validation_alias=AliasPath("bodyBattery", "latestValue")
    )
    charged: int | None = Field(
        None, validation_alias=AliasPath("bodyBattery", "chargedValue")
    )
    drained: int | None = Field(
        None, validation_alias=AliasPath("bodyBattery", "drainedValue")
    )


SecondsFromMillis = Annotated[float, AfterValidator(lambda value: value / 1000)]


class Stress(DailyMetric):
    """Garmin daily stress levels (0–100) and seconds spent in each stress band."""

    average_level: int | None = Field(
        None, validation_alias=AliasPath("stress", "avgLevel")
    )
    maximum_level: int | None = Field(
        None, validation_alias=AliasPath("stress", "maxLevel")
    )
    rest_seconds: SecondsFromMillis | None = Field(
        None, validation_alias=AliasPath("stress", "restDurationInMillis")
    )
    low_seconds: SecondsFromMillis | None = Field(
        None, validation_alias=AliasPath("stress", "lowStressDurationInMillis")
    )
    medium_seconds: SecondsFromMillis | None = Field(
        None, validation_alias=AliasPath("stress", "mediumStressDurationInMillis")
    )
    high_seconds: SecondsFromMillis | None = Field(
        None, validation_alias=AliasPath("stress", "highStressDurationInMillis")
    )


class Days[T: DailyMetric](Metric):
    """Daily records for the requested range, empty when Garmin returns no data."""

    days: list[T]


class Activity(Metric):
    """Garmin activity with UTC start, distance in meters and duration in seconds."""

    activity_id: int = Field(validation_alias="activityId")
    name: str | None = Field(None, validation_alias="activityName")
    activity_type: str | None = Field(
        None, validation_alias=AliasPath("activityType", "typeKey")
    )
    start_utc: Timestamp | None = Field(None, validation_alias="startTimeGMT")
    distance_m: float | None = Field(None, validation_alias="distance")
    duration_seconds: float | None = Field(None, validation_alias="duration")
    calories_kcal: float | None = Field(None, validation_alias="calories")
    average_heart_rate_bpm: float | None = Field(None, validation_alias="averageHR")
    max_heart_rate_bpm: float | None = Field(None, validation_alias="maxHR")
    heart_rate_zone_seconds: dict[str, float] | None = Field(
        None, description="Recorded seconds by heart rate zone (zone_1 through zone_5)."
    )
    power_zone_seconds: dict[str, float] | None = Field(
        None, description="Recorded seconds by power zone (zone_1 through zone_7)."
    )

    @model_validator(mode="before")
    @classmethod
    def group_zones(cls, data: object) -> object:
        """Group Garmin's numbered durations while preserving fractional and zero values."""
        if not isinstance(data, dict):
            return data

        def durations(prefix: str, count: int) -> dict[str, float] | None:
            recorded = {}
            for number in range(1, count + 1):
                seconds = data.get(f"{prefix}TimeInZone_{number}")
                if seconds is not None:
                    recorded[f"zone_{number}"] = seconds
            return recorded or None

        return {
            **data,
            "heart_rate_zone_seconds": durations("hr", 5),
            "power_zone_seconds": durations("power", 7),
        }


class Activities(Metric):
    """Garmin search results with a zero-based offset for the next page."""

    activities: list[Activity]
    next_offset: int | None

    @classmethod
    def from_garmin(cls, rows: object, offset: int, limit: int) -> Self:
        """A full page may have a successor, even when the total count is unknown."""
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise ValueError("Expected a list of activities.")
        return cls(
            activities=rows, next_offset=offset + limit if len(rows) == limit else None
        )


class ActivityDetails(Activity):
    """Garmin activity details with elevation in meters, speed in m/s and power in watts."""

    moving_seconds: float | None = Field(None, validation_alias="movingDuration")
    elapsed_seconds: float | None = Field(None, validation_alias="elapsedDuration")
    elevation_gain_m: float | None = Field(None, validation_alias="elevationGain")
    elevation_loss_m: float | None = Field(None, validation_alias="elevationLoss")
    average_speed_m_s: float | None = Field(None, validation_alias="averageSpeed")
    max_speed_m_s: float | None = Field(None, validation_alias="maxSpeed")
    average_power_w: float | None = Field(None, validation_alias="averagePower")
    max_power_w: float | None = Field(None, validation_alias="maxPower")
    aerobic_training_effect: float | None = Field(
        None, validation_alias="trainingEffect"
    )
    anaerobic_training_effect: float | None = Field(
        None, validation_alias="anaerobicTrainingEffect"
    )
    steps: int | None = None
    local_date: CalendarDate | None = Field(None, exclude=True, repr=False)

    @classmethod
    def from_garmin(cls, response: object) -> Self:
        """Flatten the detail endpoint's summary and retain the local day for zone lookup."""
        if not isinstance(response, dict):
            raise ValueError("Expected an activity detail object.")
        summary = response.get("summaryDTO") or {}
        local_start = summary.get("startTimeLocal") or response.get("startTimeLocal")
        return cls.model_validate(
            {
                **response,
                **summary,
                "activityId": response["activityId"],
                "activityType": response.get("activityTypeDTO"),
                "local_date": _local_date(local_start),
            }
        )


def _local_date(value: object) -> CalendarDate | None:
    """Allow the service to fall back to UTC when the local timestamp is unusable."""
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            return None
    return None
