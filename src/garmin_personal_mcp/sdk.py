"""Translate official Garmin SDK responses into typed service data."""

from collections.abc import Callable
from datetime import date
from pathlib import Path
from threading import Lock
from time import sleep

import requests
from garmin_personal_api import GarminPersonalApiClient, HttpError, PersonalApiAuthenticator
from garmin_personal_api.constants import DEFAULT_BASE_URL
from pydantic import SecretStr

from .models import HRV, Activities, ActivityDetails, DailyMetric, Days, Sleep
from .service import GarminError

TIMEOUT = 10
TRANSIENT = {408, 500, 502, 503, 504}
RETRY_DELAYS = (0.5, 1.0)
ACCESS_DENIED = "Garmin denied access. Check the Personal API key."
HTTP_ERRORS = {
    401: ACCESS_DENIED,
    403: ACCESS_DENIED,
    404: "Garmin could not find the requested data.",
    429: "Garmin rate limit reached. Try again later.",
}


def sdk_session() -> requests.Session:
    """Keep Garmin credentials on the SDK's configured origin."""
    session = requests.Session()
    session.trust_env = False
    session.max_redirects = 0
    return session


class GarminReader:
    """Read Garmin metrics using a shared token cache and per-request SDK clients."""

    def __init__(self, key: SecretStr, cache_file: Path) -> None:
        self.key = key
        self.cache_file = cache_file
        self.cache_lock = Lock()

    def daily[T: DailyMetric](self, metric: type[T], start: date, end: date) -> Days[T]:
        """Normalize the three response formats for daily Garmin metrics."""

        def fetch_days(client: GarminPersonalApiClient) -> Days[T]:
            if metric is Sleep:
                rows = client.get_daily_sleep_summaries(start, end)
                if isinstance(rows, list):
                    # Garmin can include a placeholder with a null date for an unsynced day.
                    rows = [
                        row
                        for row in rows
                        if not (isinstance(row, dict) and "calendarDate" in row and row["calendarDate"] is None)
                    ]
            elif metric is HRV:
                response = client.get_daily_hrv_summaries(start, end)
                rows = response["hrvSummaries"] if response is not None else None
            else:
                response = client.get_daily_summaries(start, end)
                rows = response["data"] if response is not None else None
            return Days[metric](days=[] if rows is None else rows)

        return self._read_with_retry(fetch_days)

    def activities(self, start: date, end: date, offset: int, limit: int) -> Activities:
        """Fetch and normalize a single search page."""

        def fetch_page(client: GarminPersonalApiClient) -> Activities:
            rows = client.search_activities(start_date=start, end_date=end, start=offset, limit=limit)
            return Activities.from_garmin(rows, offset, limit)

        return self._read_with_retry(fetch_page)

    def activity(self, activity_id: int) -> ActivityDetails:
        """Fetch one activity by ID."""

        def fetch_details(client: GarminPersonalApiClient) -> ActivityDetails:
            return ActivityDetails.from_garmin(client.get_activity(activity_id))

        return self._read_with_retry(fetch_details)

    def _client(self, force_refresh: bool) -> GarminPersonalApiClient:
        """Serialize access to the SDK cache, then release the lock before reading data."""
        with (
            self.cache_lock,
            PersonalApiAuthenticator(
                timeout=TIMEOUT,
                session=sdk_session(),
                bearer_token_cache_file=self.cache_file,
            ) as auth,
        ):
            auth.base_url = DEFAULT_BASE_URL
            token = auth.obtain_token(self.key.get_secret_value(), force_refresh=force_refresh)

        client = GarminPersonalApiClient(token.access_token, timeout=TIMEOUT, session=sdk_session())
        client.base_url = DEFAULT_BASE_URL
        return client

    def _read_with_retry[T](
        self,
        operation: Callable[[GarminPersonalApiClient], T],
    ) -> T:
        """Allow one bearer refresh and two independent transient retries per read."""
        delays = iter(RETRY_DELAYS)
        refreshed = False
        force_refresh = False
        while True:
            try:
                with self._client(force_refresh) as client:
                    return operation(client)
            except HttpError as error:
                status = error.status_code
                if status == 401 and error.method == "GET" and not refreshed:
                    refreshed = True
                    force_refresh = True
                    continue
                if status not in TRANSIENT:
                    message = HTTP_ERRORS.get(status, "Garmin rejected the request.")
                    raise GarminError(message) from None
            except (requests.Timeout, requests.ConnectionError):
                pass
            except Exception:
                # SDK and validation exceptions may contain raw response data.
                raise GarminError("Unable to read the Garmin response.") from None

            delay = next(delays, None)
            if delay is None:
                raise GarminError("Garmin is temporarily unavailable. Try again later.") from None
            sleep(delay)
            force_refresh = False
