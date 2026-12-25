"""add_hydration_data converts a UTC offset to the user's wall time.

Garmin stores only timestampLocal for hydration. Checked live on 2026-12-25:
21:00+00:00 was recorded as 21:00 instead of 17:00 EDT.
"""

import json
from unittest.mock import Mock

import pytest
from garminconnect import Garmin
from mcp.server.fastmcp import FastMCP

from garmin_mcp import data_management


@pytest.fixture
def garmin():
    """The real library with only its HTTP client mocked."""
    garmin = Garmin()
    garmin.display_name = "tester"
    garmin.client = Mock()
    garmin.client.connectapi.return_value = {"timeZone": "America/New_York"}
    garmin.client.put.return_value.json.return_value = {}
    data_management.configure(garmin)
    return garmin


async def _add(cdate, timestamp):
    app = data_management.register_tools(FastMCP("t"))
    result = await app.call_tool("add_hydration_data", {
        "value_in_ml": 250, "cdate": cdate, "timestamp": timestamp,
    })
    return json.loads(result[0][0].text)


def _sent(garmin):
    payload = garmin.client.put.call_args.kwargs["json"]
    return payload["calendarDate"], payload["timestampLocal"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cdate, timestamp, local", [
    ("2026-10-26", "2026-10-26T21:00:00+00:00", "2026-10-26T17:00:00.000"),  # EDT
    ("2026-12-24", "2026-12-24T21:00:00Z", "2026-12-24T16:00:00.000"),  # EST
    ("2026-12-24", "2026-12-24T21:00:00.500-05:00", "2026-12-24T21:00:00.500"),
    # An evening drink in New York is already tomorrow in UTC.
    ("2026-12-24", "2026-12-25T02:00:00+00:00", "2026-12-24T21:00:00.000"),
])
async def test_offset_is_converted_to_profile_zone(garmin, cdate, timestamp, local):
    await _add(cdate, timestamp)

    assert _sent(garmin) == (cdate, local)


@pytest.mark.asyncio
async def test_garmin_tz_overrides_profile_zone(garmin, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/Los_Angeles")

    await _add("2026-12-24", "2026-12-24T21:00:00+00:00")

    assert _sent(garmin) == ("2026-12-24", "2026-12-24T13:00:00.000")


@pytest.mark.asyncio
async def test_time_without_offset_is_unchanged(garmin):
    await _add("2026-12-24", "2026-12-24T21:00:00.000")

    assert _sent(garmin) == ("2026-12-24", "2026-12-24T21:00:00.000")
    garmin.client.connectapi.assert_not_called()


@pytest.mark.asyncio
async def test_utc_date_is_rejected_with_the_local_time(garmin):
    out = await _add("2026-12-25", "2026-12-25T02:00:00+00:00")

    assert out["write_committed"] is False
    assert "2026-12-24T21:00:00-05:00" in out["message"]
    garmin.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_bad_timestamp_is_rejected(garmin):
    out = await _add("2026-12-24", "9pm")

    assert out["write_committed"] is False
    garmin.client.put.assert_not_called()
