"""delete_blood_pressure: preview, version lookup by local date, verified delete.

Response shapes are from a live reading written and deleted on 2026-12-08.
Garmin files a reading under its local date, and DELETE with the wrong date
answers {} without deleting anything.
"""

import json
from unittest.mock import Mock

import pytest
import requests
from mcp.server.fastmcp import FastMCP

from garmin_mcp import data_management

VERSION = 1796765346734
READING = {
    "version": VERSION,
    "systolic": 121,
    "diastolic": 81,
    "pulse": 61,
    "multiMeasurement": False,
    "notes": "garmin_mcp live test - delete",
    "sourceType": "MANUAL",
    "measurementTimestampLocal": "2026-12-01T21:00:00.0",
    "measurementTimestampGMT": "2026-12-02T02:00:00.0",
    "category": "STAGE_1_HIGH",
    "categoryName": "STAGE_1_HIGH",
}


def _bp_response(day, readings):
    summaries = [{
        "startDate": day, "endDate": day, "numOfMeasurements": len(readings),
        "category": "STAGE_1_HIGH", "categoryName": "STAGE_1_HIGH",
        "measurements": readings,
    }] if readings else []
    return {"from": day, "until": day, "measurementSummaries": summaries,
            "categoryStats": None}


@pytest.fixture
def client():
    client = Mock()
    client.delete_blood_pressure.return_value = {}
    data_management.configure(client)
    return client


async def _call(args):
    app = data_management.register_tools(FastMCP("t"))
    result = await app.call_tool("delete_blood_pressure", args)
    text = result[0][0].text
    try:
        return json.loads(text)
    except ValueError:
        return text


@pytest.mark.asyncio
async def test_preview_lists_readings_and_deletes_nothing(client):
    client.get_blood_pressure.return_value = _bp_response("2026-12-01", [READING])

    out = await _call({"date": "2026-12-01"})

    assert out["status"] == "needs_confirmation"
    assert out["readings"][0]["version"] == VERSION
    assert out["readings"][0]["measurementTimestampLocal"] == "2026-12-01T21:00:00.0"
    client.get_blood_pressure.assert_called_once_with("2026-12-01", "2026-12-01")
    client.delete_blood_pressure.assert_not_called()


@pytest.mark.asyncio
async def test_preview_of_gmt_date_points_at_local_date(client):
    # The 21:00 EST reading is 02:00 GMT on 12-02, but it is filed under 12-01.
    client.get_blood_pressure.return_value = _bp_response("2026-12-02", [])

    out = await _call({"date": "2026-12-02"})

    assert out["status"] == "nothing_to_delete"
    assert "local date" in out["message"]


@pytest.mark.asyncio
async def test_confirm_requires_version(client):
    client.get_blood_pressure.return_value = _bp_response("2026-12-01", [READING])

    out = await _call({"date": "2026-12-01", "confirm": True})

    assert "version is required" in out
    client.delete_blood_pressure.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_version_is_not_deleted(client):
    client.get_blood_pressure.return_value = _bp_response("2026-12-01", [READING])

    out = await _call({"date": "2026-12-01", "version": 123, "confirm": True})

    assert out["status"] == "not_found"
    client.delete_blood_pressure.assert_not_called()


@pytest.mark.asyncio
async def test_confirmed_delete_uses_local_date_and_verifies(client):
    client.get_blood_pressure.side_effect = [
        _bp_response("2026-12-01", [READING]),
        _bp_response("2026-12-01", []),
    ]

    out = await _call({"date": "2026-12-01", "version": VERSION, "confirm": True})

    assert out["status"] == "deleted"
    assert out["reading"]["systolic"] == 121
    client.delete_blood_pressure.assert_called_once_with(str(VERSION), "2026-12-01")


@pytest.mark.asyncio
async def test_silent_noop_delete_is_reported(client):
    # Garmin answers {} but the reading is still there afterwards.
    client.get_blood_pressure.return_value = _bp_response("2026-12-01", [READING])

    out = await _call({"date": "2026-12-01", "version": VERSION, "confirm": True})

    assert out["status"] == "not_deleted"


@pytest.mark.asyncio
async def test_invalid_date(client):
    out = await _call({"date": "12/01/2026"})

    assert "Invalid date" in json.dumps(out)
    client.get_blood_pressure.assert_not_called()


@pytest.mark.asyncio
async def test_api_error(client):
    client.get_blood_pressure.side_effect = Exception("API Error")

    out = await _call({"date": "2026-12-01"})

    assert out["message"].startswith("Error deleting blood pressure reading")
    assert out["write_committed"] is False


@pytest.mark.asyncio
async def test_failed_reread_is_deleted_but_unverified(client, capsys):
    client.get_blood_pressure.side_effect = [
        _bp_response("2026-12-01", [READING]),
        Exception("API Error 503"),
    ]

    out = await _call({"date": "2026-12-01", "version": VERSION, "confirm": True})

    assert out["status"] == "deleted_unverified"
    assert out["reading"]["version"] == VERSION
    assert "API Error 503" in out["message"]
    assert f"deleted version {VERSION}" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_delete_timeout_may_have_committed(client):
    client.get_blood_pressure.return_value = _bp_response("2026-12-01", [READING])
    client.delete_blood_pressure.side_effect = requests.exceptions.ReadTimeout("timed out")

    out = await _call({"date": "2026-12-01", "version": VERSION, "confirm": True})

    assert out["write_committed"] == "unknown"
