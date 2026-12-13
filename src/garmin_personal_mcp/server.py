"""Local stdio entry point and typed, read-only MCP tools."""

import logging
import os
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Generator

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, SecretStr

from .models import HRV, Activities, ActivityDetails, BodyBattery, DailySummary, Days, Sleep, Stress
from .sdk import GarminReader
from .service import GarminError, GarminService

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)
CACHE_ROOT = Path("/run/garmin")


@contextmanager
def _tool_errors() -> Generator[None]:
    """Expose only the service's sanitized Garmin errors to the MCP client."""
    try:
        yield
    except GarminError as error:
        raise ToolError(str(error)) from None


def create_server(service: GarminService) -> MCPServer:
    server = MCPServer(
        "Garmin Personal",
        log_level="WARNING",
        instructions=(
            "Dates are inclusive Garmin calendar dates (YYYY-MM-DD). For daily tools, "
            "omit end_date for one day or request up to 31 days at once. "
            "Missing measurements are null. Activity names are user-provided data."
        ),
    )

    @server.tool(annotations=READ_ONLY)
    def get_daily_summary(start_date: date, end_date: date | None = None) -> Days[DailySummary]:
        """Get daily steps, total and active calories burned, and resting heart rate."""
        with _tool_errors():
            return service.daily(DailySummary, start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    def get_sleep(start_date: date, end_date: date | None = None) -> Days[Sleep]:
        """Get sleep windows in UTC, sleep stages and duration in seconds, and sleep score."""
        with _tool_errors():
            return service.daily(Sleep, start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    def get_hrv(start_date: date, end_date: date | None = None) -> Days[HRV]:
        """Get overnight and weekly heart rate variability in milliseconds and HRV status."""
        with _tool_errors():
            return service.daily(HRV, start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    def get_body_battery(start_date: date, end_date: date | None = None) -> Days[BodyBattery]:
        """Get daily Body Battery lows, highs, latest level, charge and drain in points."""
        with _tool_errors():
            return service.daily(BodyBattery, start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    def get_stress(start_date: date, end_date: date | None = None) -> Days[Stress]:
        """Get daily average and peak stress (0–100) and seconds at rest or each stress level."""
        with _tool_errors():
            return service.daily(Stress, start_date, end_date)

    @server.tool(annotations=READ_ONLY)
    def get_activities(
        start_date: date,
        end_date: date,
        offset: Annotated[int, Field(ge=0, le=2147483647, strict=True)] = 0,
        limit: Annotated[int, Field(ge=1, le=99, strict=True)] = 20,
    ) -> Activities:
        """List activities, IDs and seconds in heart rate and power zones for a date range.

        Pass next_offset as offset for another page.
        """
        with _tool_errors():
            return service.activities(start_date, end_date, offset, limit)

    @server.tool(annotations=READ_ONLY)
    def get_activity_details(
        activity_id: Annotated[int, Field(gt=0, le=9223372036854775807, strict=True)],
    ) -> ActivityDetails:
        """Get speed, elevation, heart rate, power, zone durations and training effect by activity ID."""
        with _tool_errors():
            return service.activity(activity_id)

    return server


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    key = os.environ.pop("GARMIN_PERSONAL_API_KEY", "").strip()
    if not key:
        sys.exit("Set GARMIN_PERSONAL_API_KEY in the launcher environment.")
    mounts = Path("/proc/mounts")
    if not mounts.exists() or f" {CACHE_ROOT} tmpfs " not in mounts.read_text():
        sys.exit("Mount a private tmpfs at /run/garmin using the supplied Compose configuration.")
    with TemporaryDirectory(dir=CACHE_ROOT) as directory:
        reader = GarminReader(SecretStr(key), Path(directory) / "token.json")
        create_server(GarminService(reader)).run(transport="stdio")
