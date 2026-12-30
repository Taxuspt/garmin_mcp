"""Tools that make many requests stop once Garmin refuses or is unreachable.

Regression: these loops recorded each failure and carried on, so one rate
limit was followed by up to 49 more requests.
"""
import json
from unittest.mock import Mock, patch

import pytest
import requests
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectNotFoundError,
    GarminConnectTooManyRequestsError,
)
from mcp.server.fastmcp import FastMCP

from garmin_mcp import (
    _GarminProxy,
    activity_analysis,
    calendar_events,
    gear_management,
    workout_builders,
    workouts,
)
from garmin_mcp.request_errors import should_stop

RATE_LIMIT = GarminConnectTooManyRequestsError("Rate limit exceeded")
BAD_ITEM = GarminConnectConnectionError("API Error 500 - bad item")


def _chained(exc, cause):
    exc.__cause__ = cause
    return exc


@pytest.mark.parametrize("exc, stop", [
    (RATE_LIMIT, True),
    (GarminConnectAuthenticationError("expired"), True),
    (GarminConnectConnectionError("HTTP error: API Error 429 - slow down"), True),
    (GarminConnectConnectionError("API Error 401"), True),
    (GarminConnectConnectionError("API Error 503 - gateway"), True),
    (GarminConnectConnectionError("connection reset"), True),
    (requests.exceptions.ReadTimeout("read timed out"), True),
    (requests.exceptions.ConnectionError("refused"), True),
    (TimeoutError("abandoned"), True),
    (_chained(RuntimeError("x"), requests.exceptions.ConnectionError("refused")), True),
    (BAD_ITEM, False),
    (GarminConnectNotFoundError("API Error 404 - gone"), False),
    (GarminConnectConnectionError("API Error 400 - activity 4290429"), False),
    (ValueError("workout 429 is invalid"), False),
])
def test_which_errors_stop_a_loop(exc, stop):
    assert should_stop(exc) is stop


@pytest.mark.parametrize("status, stop", [(429, True), (401, True), (503, True), (404, False)])
def test_classification_survives_the_proxy(status, stop):
    client = Mock()
    client.get_stats.side_effect = GarminConnectConnectionError(f"API Error {status} - no")
    with pytest.raises(GarminConnectConnectionError) as caught:
        _GarminProxy(client, timeout=5).get_stats()
    assert should_stop(caught.value) is stop


@pytest.fixture
def client(mock_garmin_client):
    mock_garmin_client.get_workout_by_id.side_effect = lambda id_: {
        "workoutId": id_, "workoutName": f"W{id_}"
    }
    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {"workoutScheduleSummariesScalar": []}
    }
    mock_garmin_client.client.post.return_value = Mock(status_code=200, json=lambda: {})
    return mock_garmin_client


async def _call(client, module, tool, args):
    module.configure(client)
    result = await module.register_tools(FastMCP("t")).call_tool(tool, args)
    return result[0][0].text


def _then(error, *before):
    """Side effect: the given results, then ``error`` for every later call."""
    results = list(before)

    def effect(*_args, **_kwargs):
        if results:
            return results.pop(0)
        raise error

    return effect


DAYS = ["2027-01-04", "2027-01-05", "2027-01-06", "2027-01-07"]
BATCHES = [
    (workouts, "upload_workouts", {"workouts": [{"workoutName": str(n)} for n in range(4)]},
     lambda c: c.upload_workout, {"workoutId": 1}),
    (workouts, "delete_workouts", {"workout_ids": [1, 2, 3, 4], "confirm": True},
     lambda c: c.delete_workout, {}),
    (workouts, "unschedule_workouts", {"scheduled_workout_ids": [1, 2, 3, 4]},
     lambda c: c.unschedule_workout, {}),
    (workouts, "schedule_workouts",
     {"schedules": [{"workout_id": 7, "calendar_date": d} for d in DAYS]},
     lambda c: c.client.post, Mock(status_code=200, json=lambda: {})),
]


@pytest.mark.parametrize("module, tool, args, method, ok", BATCHES, ids=lambda v: v if isinstance(v, str) else "")
async def test_batch_write_stops_and_reports_the_rest(client, module, tool, args, method, ok):
    method(client).side_effect = _then(RATE_LIMIT, ok)

    data = json.loads(await _call(client, module, tool, args))

    assert method(client).call_count == 2
    assert [r["status"] for r in data["results"]] == [
        "success", "error", "not_attempted", "not_attempted"
    ]
    assert (data["total"], data["succeeded"], data["failed"], data["not_attempted"]) == (4, 1, 1, 2)


@pytest.mark.parametrize("module, tool, args, method, ok", BATCHES, ids=lambda v: v if isinstance(v, str) else "")
async def test_batch_write_continues_past_one_bad_item(client, module, tool, args, method, ok):
    method(client).side_effect = [BAD_ITEM, ok, ok, ok]

    data = json.loads(await _call(client, module, tool, args))

    assert (data["total"], data["succeeded"], data["failed"]) == (4, 3, 1)
    assert "not_attempted" not in data


async def test_schedule_week_stops(client):
    client.client.post.side_effect = _then(RATE_LIMIT, Mock(status_code=200, json=lambda: {}))

    week = [{"date": d, "workout_id": 7} for d in DAYS]
    data = json.loads(await _call(client, workout_builders, "schedule_week", {"week": week}))

    assert client.client.post.call_count == 2
    assert data["status"] == "stopped_early"
    assert [r["status"] for r in data["scheduled"]] == [
        "scheduled", "error", "not_attempted", "not_attempted"
    ]


@pytest.mark.parametrize("status", [401, 429, 503])
async def test_schedules_stop_on_a_returned_error_status(client, status):
    client.client.post.return_value = Mock(status_code=status)

    schedules = [{"workout_id": 7, "calendar_date": d} for d in DAYS]
    data = json.loads(await _call(client, workouts, "schedule_workouts", {"schedules": schedules}))
    assert (data["failed"], data["not_attempted"]) == (1, 3)

    week = [{"date": d, "workout_id": 7} for d in DAYS]
    data = json.loads(await _call(client, workout_builders, "schedule_week", {"week": week}))
    assert data["status"] == "stopped_early"
    assert client.client.post.call_count == 2


@pytest.mark.parametrize("error", [
    RATE_LIMIT, GarminConnectConnectionError("API Error 503 - gateway"), TimeoutError("abandoned"),
])
async def test_schedule_is_not_sent_when_the_duplicate_check_cannot_run(client, error):
    client.query_garmin_graphql.side_effect = error

    schedules = [{"workout_id": 7, "calendar_date": d} for d in DAYS]
    data = json.loads(await _call(client, workouts, "schedule_workouts", {"schedules": schedules}))

    assert client.query_garmin_graphql.call_count == 1
    client.client.post.assert_not_called()
    assert (data["failed"], data["not_attempted"]) == (1, 3)


async def test_failed_inline_schedule_says_the_workout_was_uploaded(client):
    client.upload_workout.return_value = {"workoutId": 55, "workoutName": "Easy"}
    client.client.post.side_effect = RATE_LIMIT

    schedules = [{"calendar_date": DAYS[0], "workout_data": {"workoutName": "Easy"}}]
    data = json.loads(await _call(client, workouts, "schedule_workouts", {"schedules": schedules}))

    entry = data["results"][0]
    assert (entry["status"], entry["workout_id"], entry["uploaded"]) == ("error", 55, True)
    assert "second copy" in entry["hint"]


@pytest.mark.parametrize("confirm", [False, True])
async def test_delete_workouts_stops_when_previews_are_refused(client, confirm):
    client.get_workout_by_id.side_effect = RATE_LIMIT

    args = {"workout_ids": [1, 2, 3, 4], "confirm": confirm}
    data = json.loads(await _call(client, workouts, "delete_workouts", args))

    assert data["status"] == "failed"
    assert client.get_workout_by_id.call_count == 1
    client.get_workouts.assert_not_called()
    client.delete_workout.assert_not_called()


async def test_calendar_keeps_events_but_flags_unread_details(client):
    client.get_scheduled_workouts.side_effect = lambda _year, month: {"calendarItems": [
        {"itemType": "event", "id": month * 10 + n, "title": f"Race {month}-{n}",
         "date": f"2027-{month:02d}-0{n}"} for n in (1, 2, 3)
    ]}
    client.connectapi.side_effect = _then(RATE_LIMIT)

    args = {"start_date": "2027-01-01", "end_date": "2027-02-28"}
    data = json.loads(await _call(client, calendar_events, "get_calendar_events", args))

    assert client.connectapi.call_count == 1
    assert data["count"] == 6
    assert "Details of 6 event(s) could not be read" in data["warning"]


async def test_power_curve_stops_and_flags_the_partial_result(client):
    client.get_activities.return_value = [
        {"activityId": n, "activityType": {"typeKey": "cycling"}} for n in range(1, 21)
    ]
    client.download_activity.side_effect = _then(RATE_LIMIT, b"ride")

    with (
        patch.object(activity_analysis, "fitparse"),
        patch.object(activity_analysis, "_extract_fit_bytes", return_value=b""),
        patch.object(activity_analysis, "_compute_power_duration_curve", return_value={"20min": 250}),
    ):
        text = await _call(client, activity_analysis, "get_power_duration_curve", {})

    data = json.loads(text)
    assert client.download_activity.call_count == 2
    assert (data["activities_analyzed"], data["activities_skipped"]) == (1, 1)
    assert data["activities_not_attempted"] == 18
    assert "Incomplete" in data["warning"]


async def test_gear_stats_stop(client):
    client.get_device_last_used.return_value = {"userProfileNumber": 1}
    client.get_gear.return_value = [
        {"uuid": str(n) * 32, "gearStatusName": "active"} for n in range(1, 5)
    ]
    client.connectapi.return_value = []
    client.get_gear_defaults.return_value = []
    client.get_gear_stats.side_effect = RATE_LIMIT

    data = json.loads(await _call(client, gear_management, "get_gear", {}))

    assert client.get_gear_stats.call_count == 1
    assert len(data["gear"]) == 4
    assert all("Rate limit exceeded" in g["stats_error"] for g in data["gear"])
