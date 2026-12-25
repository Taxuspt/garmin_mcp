"""
Integration tests for the calendar_events module MCP tools.

Covers get_calendar_events using FastMCP integration with a mocked Garmin
client. No real Garmin account or network access is used.
"""
import copy
import json

import pytest
from garminconnect import GarminConnectTooManyRequestsError
from mcp.server.fastmcp import FastMCP

from garmin_mcp import calendar_events


@pytest.fixture
def app_with_calendar_events(mock_garmin_client):
    """Create a FastMCP app with the calendar event tools registered."""
    calendar_events.configure(mock_garmin_client)
    app = FastMCP("Test Calendar Events")
    app = calendar_events.register_tools(app)
    return app


def _result_text(result):
    """Extract the text payload from a FastMCP call_tool result."""
    return result[0][0].text


def _race(date, title="Some Marathon", uuid="uuid-1", **overrides):
    """Build a raw calendar event item as Garmin returns it."""
    item = {
        "itemType": "event",
        "activityTypeId": 1,
        "title": title,
        "date": date,
        "url": "https://www.ahotu.com/event/some-marathon",
        "isRace": True,
        "shareableEventUuid": uuid,
        "completionTarget": {"value": 42195.0, "unit": "meter", "unitType": "distance"},
        "shareableEvent": True,
        "subscribed": True,
    }
    item.update(overrides)
    return item


def _month(*items):
    return {"calendarItems": list(items)}


# --- get_calendar_events --------------------------------------------------

@pytest.mark.asyncio
async def test_get_calendar_events_curates_fields(
    app_with_calendar_events, mock_garmin_client
):
    """A race is curated into a compact shape with its distance and start time."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race(
            "2026-10-17",
            title="Gyeongju Marathon",
            eventTimeLocal={"startTimeHhMm": "08:00", "timeZoneId": "Asia/Seoul"},
            primaryEvent=True,
            location="KR",
        )
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["count"] == 1
    event = data["events"][0]
    assert event["title"] == "Gyeongju Marathon"
    assert event["date"] == "2026-10-17"
    assert event["is_race"] is True
    assert event["primary_event"] is True
    assert event["distance_meters"] == 42195.0
    assert event["start_time_local"] == "08:00"
    assert event["time_zone"] == "Asia/Seoul"
    assert event["location"] == "KR"
    assert event["event_uuid"] == "uuid-1"


@pytest.mark.asyncio
async def test_get_calendar_events_requests_the_month_one_indexed(
    app_with_calendar_events, mock_garmin_client
):
    """The library takes a 1-indexed month and handles Garmin's 0-indexing itself."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month()

    await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    mock_garmin_client.get_scheduled_workouts.assert_called_once_with(2026, 10)


@pytest.mark.asyncio
async def test_get_calendar_events_walks_months_across_a_year_boundary(
    app_with_calendar_events, mock_garmin_client
):
    """A range spanning December to January requests both months, in order."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month()

    await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-12-20", "end_date": "2027-01-10"}
    )

    requested = [
        call.args for call in mock_garmin_client.get_scheduled_workouts.call_args_list
    ]
    assert requested == [(2026, 12), (2027, 1)]


@pytest.mark.asyncio
async def test_get_calendar_events_clips_to_the_requested_range(
    app_with_calendar_events, mock_garmin_client
):
    """Events outside the range are dropped even though Garmin returns whole months."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-03", title="Too Early", uuid="uuid-early"),
        _race("2026-10-17", title="In Range", uuid="uuid-mid"),
        _race("2026-10-31", title="Too Late", uuid="uuid-late"),
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-10", "end_date": "2026-10-20"}
    )

    data = json.loads(_result_text(result))
    assert [event["title"] for event in data["events"]] == ["In Range"]


@pytest.mark.asyncio
async def test_get_calendar_events_ignores_non_event_items(
    app_with_calendar_events, mock_garmin_client
):
    """Workouts, weigh-ins and training plans share the feed and are skipped."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17", title="Gyeongju Marathon"),
        {"itemType": "fbtAdaptiveWorkout", "title": "Base", "date": "2026-10-15"},
        {"itemType": "weight", "date": "2026-10-16", "weight": 70100.0},
        {
            "itemType": "trainingPlan",
            "title": "Gyeongju Marathon Plan",
            "date": "2026-10-17",
        },
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["count"] == 1
    assert data["events"][0]["title"] == "Gyeongju Marathon"


@pytest.mark.asyncio
async def test_get_calendar_events_deduplicates_across_months(
    app_with_calendar_events, mock_garmin_client
):
    """An event repeated in two monthly responses is reported once."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-11-15", title="MBN Seoul Marathon", uuid="uuid-seoul")
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-11-01", "end_date": "2026-12-31"}
    )

    data = json.loads(_result_text(result))
    assert mock_garmin_client.get_scheduled_workouts.call_count == 2
    assert data["count"] == 1


@pytest.mark.asyncio
async def test_get_calendar_events_sorts_by_date(
    app_with_calendar_events, mock_garmin_client
):
    """Events are returned oldest first regardless of Garmin's ordering."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17", title="Later", uuid="uuid-later"),
        _race("2026-10-03", title="Earlier", uuid="uuid-earlier"),
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert [event["date"] for event in data["events"]] == ["2026-10-03", "2026-10-17"]


@pytest.mark.asyncio
async def test_get_calendar_events_handles_missing_completion_target(
    app_with_calendar_events, mock_garmin_client
):
    """An event without a distance goal reports None rather than failing."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17", completionTarget=None)
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["events"][0]["distance_meters"] is None


@pytest.mark.asyncio
async def test_get_calendar_events_ignores_non_distance_target(
    app_with_calendar_events, mock_garmin_client
):
    """A duration goal is not reported as a distance."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race(
            "2026-10-17",
            completionTarget={"value": 3600.0, "unit": "second", "unitType": "time"},
        )
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["events"][0]["distance_meters"] is None


@pytest.mark.asyncio
async def test_get_calendar_events_converts_mile_distance_to_meters(
    app_with_calendar_events, mock_garmin_client
):
    """A mile completion target is reported in meters."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race(
            "2026-10-17",
            completionTarget={"value": 1.0, "unit": "mile", "unitType": "distance"},
        )
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    assert json.loads(_result_text(result))["events"][0]["distance_meters"] == 1609.344


@pytest.mark.asyncio
async def test_get_calendar_events_normalises_blank_location(
    app_with_calendar_events, mock_garmin_client
):
    """Garmin sends an empty location string for many events; report None."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(_race("2026-10-17", location=""))

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["events"][0]["location"] is None


@pytest.mark.asyncio
async def test_get_calendar_events_enriches_custom_event_goal(
    app_with_calendar_events, mock_garmin_client
):
    """A custom event uses its numeric id to fetch the user's time goal."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race(
            "2026-10-17",
            id=12345,
            shareableEventUuid=None,
            completionTarget={
                "value": 5.0,
                "unit": "kilometer",
                "unitType": "distance",
            },
        )
    )
    mock_garmin_client.connectapi.return_value = {
        "eventCustomization": {
            "customGoal": {
                "value": 1800.0,
                "unit": "second",
                "unitType": "time",
            }
        }
    }

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    event = json.loads(_result_text(result))["events"][0]
    assert event["distance_meters"] == 5000.0
    assert event["goal_time_seconds"] == 1800.0
    mock_garmin_client.connectapi.assert_called_once_with(
        "/calendar-service/event/12345"
    )


@pytest.mark.asyncio
async def test_get_calendar_events_enriches_shareable_event_goal(
    app_with_calendar_events, mock_garmin_client
):
    """A subscribed event uses its shareable UUID to fetch the time goal."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17", id=None, uuid="shareable-uuid")
    )
    mock_garmin_client.connectapi.return_value = {
        "eventCustomization": {
            "customGoal": {
                "value": 14400.0,
                "unit": "second",
                "unitType": "time",
            }
        }
    }

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    event = json.loads(_result_text(result))["events"][0]
    assert event["distance_meters"] == 42195.0
    assert event["goal_time_seconds"] == 14400.0
    mock_garmin_client.connectapi.assert_called_once_with(
        "/calendar-service/event/shareable-uuid/shareable"
    )


@pytest.mark.asyncio
async def test_get_calendar_events_ignores_non_time_custom_goal(
    app_with_calendar_events, mock_garmin_client
):
    """Only second-based time goals are exposed as goal_time_seconds."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17")
    )
    mock_garmin_client.connectapi.return_value = {
        "eventCustomization": {
            "customGoal": {
                "value": 10.0,
                "unit": "kilometer",
                "unitType": "distance",
            }
        }
    }

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    assert json.loads(_result_text(result))["events"][0]["goal_time_seconds"] is None


@pytest.mark.asyncio
async def test_get_calendar_events_skips_detail_without_event_identity(
    app_with_calendar_events, mock_garmin_client
):
    """An event with neither id nor UUID remains usable without a detail call."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17", id=None, shareableEventUuid=None)
    )

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    event = json.loads(_result_text(result))["events"][0]
    assert event["goal_time_seconds"] is None
    mock_garmin_client.connectapi.assert_not_called()


@pytest.mark.asyncio
async def test_get_calendar_events_keeps_event_when_detail_fetch_fails(
    app_with_calendar_events, mock_garmin_client
):
    """A missing detail response does not make the calendar list fail."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month(
        _race("2026-10-17")
    )
    mock_garmin_client.connectapi.side_effect = Exception("detail unavailable")

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["count"] == 1
    assert data["events"][0]["distance_meters"] == 42195.0
    assert data["events"][0]["goal_time_seconds"] is None


@pytest.mark.asyncio
async def test_get_calendar_events_empty(app_with_calendar_events, mock_garmin_client):
    """A month with no events returns count 0 and an empty list."""
    mock_garmin_client.get_scheduled_workouts.return_value = _month()

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["count"] == 0
    assert data["events"] == []


@pytest.mark.asyncio
async def test_get_calendar_events_handles_null_payload(
    app_with_calendar_events, mock_garmin_client
):
    """A null month response is treated as no events, not an error."""
    mock_garmin_client.get_scheduled_workouts.return_value = None

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    data = json.loads(_result_text(result))
    assert data["count"] == 0


@pytest.mark.asyncio
async def test_get_calendar_events_rejects_reversed_range(
    app_with_calendar_events, mock_garmin_client
):
    """An end date before the start date is refused without calling Garmin."""
    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-31", "end_date": "2026-10-01"}
    )

    assert "start_date must be on or before end_date" in _result_text(result)
    mock_garmin_client.get_scheduled_workouts.assert_not_called()


@pytest.mark.asyncio
async def test_get_calendar_events_rejects_bad_date_format(
    app_with_calendar_events, mock_garmin_client
):
    """A malformed date is reported clearly without calling Garmin."""
    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "10/01/2026", "end_date": "2026-10-31"}
    )

    assert "Invalid start_date" in _result_text(result)
    mock_garmin_client.get_scheduled_workouts.assert_not_called()


@pytest.mark.asyncio
async def test_get_calendar_events_error_is_caught(
    app_with_calendar_events, mock_garmin_client
):
    """A client error is surfaced as a clean message, not a traceback."""
    mock_garmin_client.get_scheduled_workouts.side_effect = Exception("boom")

    result = await app_with_calendar_events.call_tool(
        "get_calendar_events", {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    )

    assert "Error retrieving calendar events" in _result_text(result)


# --- creating and changing events and notes ---------------------------------

STORED_EVENT = {
    "id": 5,
    "eventName": "Half",
    "date": "2027-09-12",
    "eventType": "running",
    "race": True,
    "completionTarget": {"value": 21097.5, "unit": "meter", "unitType": "distance"},
    "eventTimeLocal": {"startTimeHhMm": "09:00", "timeZoneId": "Europe/Vilnius"},
    "eventCustomization": {
        "customGoal": {"value": 6300.0, "unit": "second", "unitType": "time"},
        "isPrimaryEvent": True,
        "trainingPlanId": 9,
    },
    "eventOrganizer": True,
    "courseId": 77,
}
STORED_NOTE = {"id": 3, "noteName": "Travel", "content": "no run", "date": "2027-09-11"}


@pytest.fixture
def edit_app(mock_garmin_client):
    mock_garmin_client.get_calendar_event.side_effect = lambda _id: copy.deepcopy(STORED_EVENT)
    mock_garmin_client.connectapi.side_effect = lambda _path: dict(STORED_NOTE)
    calendar_events.configure(mock_garmin_client)
    return calendar_events.register_tools(FastMCP("Test Calendar Editing"))


async def _text(app, tool, args):
    return (await app.call_tool(tool, args))[0][0].text


@pytest.mark.asyncio
async def test_create_event(edit_app, mock_garmin_client):
    mock_garmin_client.create_calendar_event.side_effect = lambda event: {**event, "id": 5}
    args = {
        "name": "Half",
        "date": "2027-09-12",
        "sport": "running",
        "distance_meters": 21097.5,
        "goal_time_seconds": 6300,
        "priority": "primary",
        "start_time": "09:00",
        "time_zone": "Europe/Vilnius",
    }
    event = json.loads(await _text(edit_app, "create_calendar_event", args))["event"]
    assert event["event_id"] == 5
    assert event["distance_meters"] == 21097.5
    assert event["goal_time_seconds"] == 6300
    assert event["priority"] == "primary"
    sent = mock_garmin_client.create_calendar_event.call_args.args[0]
    assert sent["eventPrivacy"]["label"] == "PRIVATE"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra, message",
    [
        ({"date": "12.09.2027"}, "expected YYYY-MM-DD"),
        ({"start_time": "09:00"}, "must be set together"),
        ({"start_time": "9am", "time_zone": "Europe/Vilnius"}, "expected HH:MM"),
        ({"start_time": "09:00", "time_zone": "Vilnius"}, "expected an IANA timezone"),
        ({"name": " "}, "name must not be empty"),
    ],
)
async def test_create_event_rejects_bad_input(edit_app, mock_garmin_client, extra, message):
    args = {"name": "Half", "date": "2027-09-12", "sport": "running", **extra}
    result = json.loads(await _text(edit_app, "create_calendar_event", args))
    assert message in result["message"]
    assert result["write_committed"] is False
    mock_garmin_client.create_calendar_event.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, message",
    [
        ({"start_time": ""}, "expected HH:MM"),
        ({"time_zone": ""}, "expected an IANA timezone"),
        ({"name": ""}, "name must not be empty"),
    ],
)
async def test_update_event_rejects_blank_fields(edit_app, mock_garmin_client, change, message):
    result = json.loads(await _text(edit_app, "update_calendar_event", {"event_id": 5, **change}))
    assert message in result["message"]
    mock_garmin_client.update_calendar_event.assert_not_called()


@pytest.mark.asyncio
async def test_events_with_the_same_title_and_date_are_both_listed(edit_app, mock_garmin_client):
    """Private events have no UUID, so duplicates differ only by ID."""
    items = [
        {"itemType": "event", "id": id_, "title": "Half", "date": "2027-09-12"}
        for id_ in (5, 6, 5)
    ]
    mock_garmin_client.get_scheduled_workouts.return_value = {"calendarItems": items}
    args = {"start_date": "2027-09-01", "end_date": "2027-09-30"}
    data = json.loads(await _text(edit_app, "get_calendar_events", args))
    assert [event["event_id"] for event in data["events"]] == [5, 6]


@pytest.mark.asyncio
async def test_update_event_changes_only_given_fields(edit_app, mock_garmin_client):
    await _text(edit_app, "update_calendar_event", {"event_id": 5, "goal_time_seconds": 0})
    event_id, sent = mock_garmin_client.update_calendar_event.call_args.args
    assert event_id == 5
    assert sent["eventCustomization"] == {
        "customGoal": None,
        "isPrimaryEvent": True,
        "trainingPlanId": 9,
    }
    assert {k: v for k, v in sent.items() if k != "eventCustomization"} == {
        k: v for k, v in STORED_EVENT.items() if k != "eventCustomization"
    }


@pytest.mark.asyncio
async def test_update_event_refuses_subscribed_event(edit_app, mock_garmin_client):
    mock_garmin_client.get_calendar_event.side_effect = lambda _id: {
        **STORED_EVENT,
        "eventOrganizer": False,
    }
    result = await _text(edit_app, "update_calendar_event", {"event_id": 5, "name": "x"})
    assert "was not created by the user" in result
    mock_garmin_client.update_calendar_event.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, id_", [("event", 5), ("note", 3)])
async def test_delete_needs_confirmation(edit_app, mock_garmin_client, kind, id_):
    tool = f"delete_calendar_{kind}"
    preview = json.loads(await _text(edit_app, tool, {f"{kind}_id": id_}))
    assert preview["status"] == "needs_confirmation"
    getattr(mock_garmin_client, tool).assert_not_called()

    done = json.loads(await _text(edit_app, tool, {f"{kind}_id": id_, "confirm": True}))
    assert done["status"] == "success"
    getattr(mock_garmin_client, tool).assert_called_once_with(id_)


@pytest.mark.asyncio
async def test_get_notes(edit_app, mock_garmin_client):
    items = [
        {"itemType": "note", "id": 3, "date": "2027-09-11"},
        {"itemType": "note", "id": 4, "date": "2027-09-30"},
        {"itemType": "workout", "id": 5, "date": "2027-09-11"},
    ]
    mock_garmin_client.get_scheduled_workouts.return_value = {"calendarItems": items}
    args = {"start_date": "2027-09-01", "end_date": "2027-09-15"}
    data = json.loads(await _text(edit_app, "get_calendar_notes", args))
    assert data["notes"] == [
        {"note_id": 3, "date": "2027-09-11", "title": "Travel", "text": "no run"}
    ]


@pytest.mark.asyncio
async def test_get_notes_lists_a_note_it_cannot_read(edit_app, mock_garmin_client):
    def fetch(path):
        if path.endswith("/4"):
            raise RuntimeError("API Error 404")
        return dict(STORED_NOTE)

    mock_garmin_client.connectapi.side_effect = fetch
    items = [
        {"itemType": "note", "id": 3, "date": "2027-09-11", "title": "Travel"},
        {"itemType": "note", "id": 4, "date": "2027-09-12", "title": "Massage"},
    ]
    mock_garmin_client.get_scheduled_workouts.return_value = {"calendarItems": items}
    args = {"start_date": "2027-09-01", "end_date": "2027-09-15"}
    data = json.loads(await _text(edit_app, "get_calendar_notes", args))
    assert data["count"] == 2
    assert data["notes"][0]["text"] == "no run"
    unread = data["notes"][1]
    assert (unread["note_id"], unread["date"], unread["title"]) == (4, "2027-09-12", "Massage")
    assert "API Error 404" in unread["error"]


@pytest.mark.asyncio
async def test_get_notes_stops_requesting_when_rate_limited(edit_app, mock_garmin_client):
    def fetch(path):
        if path.endswith("/3"):
            return dict(STORED_NOTE)
        raise GarminConnectTooManyRequestsError("Rate limit exceeded")

    mock_garmin_client.connectapi.side_effect = fetch
    items = [
        {"itemType": "note", "id": id_, "date": f"2027-09-{id_:02d}", "title": f"Note {id_}"}
        for id_ in (3, 4, 5, 6)
    ]
    mock_garmin_client.get_scheduled_workouts.return_value = {"calendarItems": items}
    args = {"start_date": "2027-09-01", "end_date": "2027-09-15"}
    data = json.loads(await _text(edit_app, "get_calendar_notes", args))
    assert mock_garmin_client.connectapi.call_count == 2
    assert data["notes"][0]["text"] == "no run"
    assert [note["title"] for note in data["notes"][1:]] == ["Note 4", "Note 5", "Note 6"]
    assert all("Rate limit exceeded" in note["error"] for note in data["notes"][1:])


@pytest.mark.asyncio
async def test_get_notes_limits_the_date_range(edit_app, mock_garmin_client):
    args = {"start_date": "2020-01-01", "end_date": "2027-01-01"}
    assert "Maximum is 366 days" in await _text(edit_app, "get_calendar_notes", args)
    mock_garmin_client.get_scheduled_workouts.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool, args, stored_title, message",
    [
        (
            "create_calendar_note",
            {"date": "2027-09-11", "title": " "},
            "Travel",
            "title must not be empty",
        ),
        ("update_calendar_note", {"note_id": 3, "title": ""}, "Travel", "title must not be empty"),
        ("update_calendar_note", {"note_id": 3, "text": "new"}, None, "Note 3 has no title"),
    ],
)
async def test_note_without_a_title_is_not_sent(
    edit_app, mock_garmin_client, tool, args, stored_title, message
):
    mock_garmin_client.connectapi.side_effect = lambda _path: {
        **STORED_NOTE,
        "noteName": stored_title,
    }
    result = json.loads(await _text(edit_app, tool, args))
    assert message in result["message"]
    assert result["write_committed"] is False
    getattr(mock_garmin_client, tool).assert_not_called()


@pytest.mark.asyncio
async def test_create_note(edit_app, mock_garmin_client):
    mock_garmin_client.create_calendar_note.return_value = STORED_NOTE
    args = {"date": "2027-09-11", "title": "Travel", "text": "no run"}
    data = json.loads(await _text(edit_app, "create_calendar_note", args))
    assert data["note"]["note_id"] == 3


@pytest.mark.asyncio
async def test_update_note_keeps_other_fields(edit_app, mock_garmin_client):
    await _text(edit_app, "update_calendar_note", {"note_id": 3, "date": "2027-09-10"})
    mock_garmin_client.update_calendar_note.assert_called_once_with(
        3, "2027-09-10", "Travel", "no run"
    )
