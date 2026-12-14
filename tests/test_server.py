import asyncio
import base64
from datetime import date
from threading import Barrier, get_ident
from unittest.mock import Mock, call, patch

import pytest
import requests
from garmin_personal_api import BearerToken, HttpError
from mcp import Client
from pydantic import SecretStr

from garmin_personal_mcp.models import Activities, ActivityDetails, DailySummary
from garmin_personal_mcp.sdk import GarminReader
from garmin_personal_mcp.server import create_server
from garmin_personal_mcp.service import GarminData, GarminError, GarminService

DAY = date(2026, 1, 2)
DATE = DAY.isoformat()
KEY = "secret-api-key"
TOKEN = "secret-bearer-token"


@pytest.fixture
def sdk(tmp_path):
    cache_file = tmp_path / "token.json"
    service = GarminService(GarminReader(SecretStr(KEY), cache_file))
    with (
        patch(
            "garmin_personal_mcp.sdk.PersonalApiAuthenticator", autospec=True
        ) as auth,
        patch(
            "garmin_personal_mcp.sdk.GarminPersonalApiClient", autospec=True
        ) as client,
    ):
        obtain = auth.return_value.__enter__.return_value.obtain_token
        obtain.return_value = BearerToken(TOKEN, 9999999999)
        yield service, obtain, client.return_value.__enter__.return_value
        if obtain.called:
            assert auth.call_args.kwargs["bearer_token_cache_file"] == cache_file
            assert auth.call_args.kwargs["timeout"] > 0
        if client.called:
            assert client.call_args.kwargs["timeout"] > 0
            assert client.call_args.kwargs["session"].max_redirects == 0


def http_error(status, method="GET"):
    return HttpError(status_code=status, method=method, url=KEY, response_text=TOKEN)


@pytest.mark.parametrize(
    "dated_rows", [[], [{"calendarDate": DATE, "sleepTimeSeconds": 28800}]]
)
def test_sleep_skips_undated_placeholders(sdk, dated_rows):
    service, _, client = sdk
    client.get_daily_sleep_summaries.return_value = [
        *dated_rows,
        {"calendarDate": None, "sleepTimeSeconds": None, "deviceRemCapable": False},
    ]

    async def exercise():
        async with Client(create_server(service)) as session:
            result = await session.call_tool(
                "get_sleep", {"start_date": DATE, "end_date": "2026-01-03"}
            )
            assert not result.is_error
            assert [row["date"] for row in result.structured_content["days"]] == [
                row["calendarDate"] for row in dated_rows
            ]

    asyncio.run(exercise())


def test_zone_search_matches_id_and_prefers_local_day(sdk):
    service, _, client = sdk
    client.get_activity.return_value = {
        "activityId": 42,
        "summaryDTO": {
            "startTimeLocal": "2026-01-02T00:30:00.000",
            "startTimeGMT": "2026-01-01T22:30:00.000",
        },
    }
    client.search_activities.return_value = [
        {"activityId": 43, "hrTimeInZone_2": 999},
        {"activityId": 42, "hrTimeInZone_1": 0, "hrTimeInZone_2": 12.5},
    ]
    details = service.activity(42)
    assert details.heart_rate_zone_seconds == {"zone_1": 0, "zone_2": 12.5}
    assert details.power_zone_seconds is None
    client.search_activities.assert_called_once_with(
        start_date=DAY, end_date=DAY, start=0, limit=99
    )


def test_unmatched_search_preserves_details_without_borrowing_zones(sdk):
    service, _, client = sdk
    client.get_activity.return_value = {
        "activityId": 42,
        "summaryDTO": {"startTimeGMT": "2026-01-02T01:00:00", "duration": 600},
    }
    client.search_activities.return_value = [{"activityId": 43, "hrTimeInZone_1": 300}]
    details = service.activity(42)
    assert details.duration_seconds == 600
    assert details.heart_rate_zone_seconds is None
    client.search_activities.assert_called_once_with(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3), start=0, limit=99
    )


def test_zone_lookup_rate_limit_fails_entire_tool_call(sdk):
    service, _, client = sdk
    client.get_activity.return_value = {
        "activityId": 42,
        "summaryDTO": {"startTimeLocal": "2026-01-02T11:00:00", "averageHR": 143},
    }
    client.search_activities.side_effect = http_error(429)

    async def exercise():
        async with Client(create_server(service)) as session:
            result = await session.call_tool(
                "get_activity_details", {"activity_id": 42}
            )
            assert result.is_error
            assert result.structured_content is None
            assert "rate limit" in str(result.content)
            assert TOKEN not in str(result)

    asyncio.run(exercise())
    assert client.search_activities.call_count == 1


def test_zone_lookup_checks_only_the_first_page():
    data = Mock(spec=GarminData)
    data.activity.return_value = ActivityDetails(activityId=42, local_date=DAY)
    data.activities.return_value = Activities(
        activities=[{"activityId": 43}], next_offset=1
    )
    details = GarminService(data).activity(42)
    assert details.heart_rate_zone_seconds is None
    data.activities.assert_called_once_with(DAY, DAY, 0, 99)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_sleep", {"start_date": "2026-02-30"}),
        ("get_hrv", {"start_date": DATE, "end_date": "2026-02-02"}),
        ("get_stress", {"start_date": DATE, "end_date": "2026-01-01"}),
        ("get_activities", {"start_date": DATE, "end_date": DATE, "limit": 100}),
        ("get_activities", {"start_date": DATE, "end_date": "2026-01-01"}),
        ("get_activity_details", {"activity_id": "../profile"}),
        ("get_activity_details", {"activity_id": 0}),
    ],
)
def test_invalid_input_never_authenticates(sdk, tool, args):
    service, obtain, _ = sdk

    async def exercise():
        async with Client(create_server(service)) as session:
            assert (await session.call_tool(tool, args)).is_error

    asyncio.run(exercise())
    obtain.assert_not_called()


def test_refresh_and_no_data(sdk):
    service, obtain, client = sdk
    client.get_daily_summaries.side_effect = [http_error(401), None]
    assert service.daily(DailySummary, DAY, None).days == []
    assert obtain.call_args_list == [
        call(KEY, force_refresh=False),
        call(KEY, force_refresh=True),
    ]


def test_refresh_and_transient_retries_have_independent_limits(sdk):
    service, obtain, client = sdk
    client.get_daily_summaries.side_effect = [
        http_error(503),
        http_error(401),
        requests.Timeout(),
        http_error(401),
    ]
    with patch("garmin_personal_mcp.sdk.sleep") as sleep:
        with pytest.raises(GarminError, match="denied"):
            service.daily(DailySummary, DAY, None)
    assert sleep.call_args_list == [call(0.5), call(1.0)]
    assert [attempt.kwargs["force_refresh"] for attempt in obtain.call_args_list] == [
        False,
        False,
        True,
        False,
    ]


def test_malformed_detail_is_sanitized_before_zone_search(sdk):
    service, _, client = sdk
    client.get_activity.return_value = {"activityId": TOKEN, "summaryDTO": {}}
    with pytest.raises(GarminError, match="Unable to read") as failure:
        service.activity(42)
    assert TOKEN not in str(failure.value)
    client.search_activities.assert_not_called()


def test_real_sdk_renews_expired_token_and_reuses_fresh_one(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_PERSONAL_API_BASE_URL", "https://example.org")
    service = GarminService(GarminReader(SecretStr(KEY), tmp_path / "token.json"))

    def token(expiry):
        payload = base64.urlsafe_b64encode(f'{{"exp":{expiry}}}'.encode()).decode()
        return f"header.{payload}.signature"

    expired, fresh = token(0), token(9999999999)
    with (
        patch(
            "requests.Session.post", side_effect=[Mock(text=expired), Mock(text=fresh)]
        ) as post,
        patch("requests.Session.get") as get,
    ):
        get.return_value.json.return_value = {"data": []}
        for _ in range(3):
            service.daily(DailySummary, DAY, None)
        assert post.call_count == 2
        assert [
            item.kwargs["headers"]["Authorization"] for item in get.call_args_list
        ] == [f"Bearer {expired}", f"Bearer {fresh}", f"Bearer {fresh}"]
        for request in post.call_args_list + get.call_args_list:
            assert request.args[0].startswith("https://personal.connectapi.garmin.com/")
            assert request.kwargs["timeout"] == 10


@pytest.mark.parametrize(
    ("failure", "message", "attempts"),
    [
        (http_error(401), "denied", 2),
        (http_error(403), "denied", 1),
        (http_error(429), "rate limit", 1),
        (http_error(404), "find", 1),
        (ValueError(KEY + TOKEN), "response", 1),
    ],
)
def test_safe_mcp_errors(sdk, caplog, failure, message, attempts):
    service, obtain, client = sdk
    client.get_activity.side_effect = failure

    async def exercise():
        async with Client(create_server(service)) as session:
            result = await session.call_tool(
                "get_activity_details", {"activity_id": 123}
            )
            assert result.is_error and message in str(result.content)
            for secret in (KEY, TOKEN):
                assert secret not in str(result) + caplog.text

    asyncio.run(exercise())
    assert obtain.call_count == attempts


def test_auth_failure_stops_before_read(sdk):
    service, obtain, client = sdk
    obtain.side_effect = http_error(401, "POST")
    with pytest.raises(GarminError, match="denied"):
        service.activity(42)
    assert obtain.call_count == 1
    client.get_activity.assert_not_called()


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_mcp_runs_overlapping_reads_in_worker_threads(sdk, mode):
    service, _, client = sdk
    event_loop_thread = get_ident()
    both_reading = Barrier(2, timeout=5)

    def read(*args):
        assert get_ident() != event_loop_thread
        both_reading.wait()
        return {"data": []}

    client.get_daily_summaries.side_effect = read

    async def exercise():
        async with Client(create_server(service), mode=mode) as session:
            results = await asyncio.gather(
                session.call_tool("get_daily_summary", {"start_date": DATE}),
                session.call_tool("get_stress", {"start_date": DATE}),
            )
            assert all(result.structured_content == {"days": []} for result in results)

    asyncio.run(exercise())


def test_backoff_is_bounded(sdk):
    service, _, client = sdk
    client.get_daily_summaries.side_effect = requests.Timeout(KEY)
    with patch("garmin_personal_mcp.sdk.sleep") as sleep:
        with pytest.raises(GarminError, match="temporarily"):
            service.daily(DailySummary, DAY, None)
        assert sleep.call_args_list == [call(0.5), call(1.0)]
    assert client.get_daily_summaries.call_count == 3


def test_recovers_from_transient_http_failure(sdk):
    service, _, client = sdk
    client.get_daily_summaries.side_effect = [http_error(503), {"data": []}]
    with patch("garmin_personal_mcp.sdk.sleep"):
        assert service.daily(DailySummary, DAY, None).days == []
    assert client.get_daily_summaries.call_count == 2
