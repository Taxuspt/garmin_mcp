"""Integration tests for the jet_lag module MCP tools, with a mocked Garmin client."""
import json
from datetime import date

import pytest
from mcp.server.fastmcp import FastMCP

from garmin_mcp import jet_lag

OUTBOUND = {
    "origin": "Vilnius, Lithuania",
    "origin_timezone": "Europe/Vilnius",
    "departure": "2026-10-20T10:00",
    "destination": "Tokyo, Japan",
    "destination_timezone": "Asia/Tokyo",
    "arrival": "2026-10-21T08:30",
}
# After the October clock change, so Vilnius is +02:00 here and +03:00 above.
RETURN = {
    "origin": "Tokyo, Japan",
    "origin_timezone": "+09:00",
    "departure": "2026-10-30T11:00",
    "destination": "Vilnius, Lithuania",
    "destination_timezone": "Europe/Vilnius",
    "arrival": "2026-10-30T20:00",
}
TRIP = {
    "tripId": 7,
    "startDate": "2026-10-20",
    "endDate": "2026-10-30",
    "flights": [
        {
            "flightId": 70,
            "originLocation": "Vilnius, Lithuania",
            "destinationLocation": "Tokyo, Japan",
        }
    ],
}


@pytest.fixture
def app(mock_garmin_client):
    jet_lag.configure(mock_garmin_client)
    return jet_lag.register_tools(FastMCP("Test Jet Lag"))


async def _call(app, tool, args):
    return (await app.call_tool(tool, args))[0][0].text


@pytest.mark.asyncio
async def test_get_trips(app, mock_garmin_client):
    mock_garmin_client.get_jetlag_trips.return_value = [TRIP]
    data = json.loads(await _call(app, "get_jet_lag_trips", {}))
    assert data["count"] == 1
    assert data["trips"][0]["trip_id"] == 7
    assert "status" not in data["trips"][0]


@pytest.mark.asyncio
async def test_get_status(app, mock_garmin_client):
    mock_garmin_client.get_jetlag_status.return_value = {
        "calendarDate": "2026-10-21",
        "severity": 4,
        "severityPercentage": 70,
        "bodyClockDifference": -330,
        "suggestions": [
            {
                "guidanceType": "LHA_JET_LAG_NOTIFICATION_TYPE_LIGHT_EXPOSE",
                "guidanceStartTime": "2026-10-21T08:00:00.0",
                "guidanceEndTime": "2026-10-21T10:00:00.0",
            }
        ],
    }
    data = json.loads(await _call(app, "get_jet_lag_status", {"date": "2026-10-21"}))
    assert data["severity"] == "significant"
    assert data["body_clock_difference_hours"] == -5.5
    assert data["guidance"][0]["advice"] == "seek light"


@pytest.mark.asyncio
async def test_get_status_empty(app, mock_garmin_client, monkeypatch):
    """The message names the day that was read when date defaults to today."""
    monkeypatch.setattr(jet_lag, "user_today", lambda client: date(2026, 10, 21))
    mock_garmin_client.get_jetlag_status.return_value = {}

    text = await _call(app, "get_jet_lag_status", {})

    assert text == "No jet lag data for 2026-10-21."
    mock_garmin_client.get_jetlag_status.assert_called_once_with("2026-10-21")


@pytest.mark.asyncio
async def test_add_trip_resolves_offsets_and_dates(app, mock_garmin_client):
    mock_garmin_client.add_jetlag_trip.return_value = TRIP
    result = await _call(app, "add_jet_lag_trip", {"flights": [OUTBOUND, RETURN]})
    assert json.loads(result)["status"] == "success"
    start, end, flights = mock_garmin_client.add_jetlag_trip.call_args.args
    assert (start, end) == ("2026-10-20", "2026-10-30")
    assert flights[0] == {
        "originLocation": "Vilnius, Lithuania",
        "originTimezone": "+03:00",
        "originTimestamp": "2026-10-20T10:00:00.00",
        "destinationLocation": "Tokyo, Japan",
        "destinationTimezone": "+09:00",
        "destinationTimestamp": "2026-10-21T08:30:00.00",
    }
    assert flights[1]["destinationTimezone"] == "+02:00"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flights, message",
    [
        ([], "at least one flight"),
        ([{**OUTBOUND, "origin_timezone": "Vilnius"}], "origin_timezone"),
        ([{**OUTBOUND, "departure": "2026-10-20"}], "departure"),
        ([{**OUTBOUND, "departure": "2026-10-20T10:00+03:00"}], "without a UTC offset"),
        ([{**OUTBOUND, "arrival": "2026-10-20T11:00"}], "arrives before it departs"),
        ([RETURN, OUTBOUND], "departs before the previous flight arrives"),
        ([{**OUTBOUND, "origin": " "}], "flights[0].origin must not be empty"),
        ([{**OUTBOUND, "destination": ""}], "flights[0].destination must not be empty"),
        ([{**OUTBOUND, "destination_timezone": "+15:00"}], "between -12:00 and +14:00"),
    ],
)
async def test_add_trip_rejects_bad_flights(app, mock_garmin_client, flights, message):
    result = json.loads(await _call(app, "add_jet_lag_trip", {"flights": flights}))
    assert message in result["message"]
    assert result["write_committed"] is False
    mock_garmin_client.add_jetlag_trip.assert_not_called()


@pytest.mark.asyncio
async def test_add_trip_that_lands_on_an_earlier_date(app, mock_garmin_client):
    """An eastbound flight over the date line arrives the local day before."""
    mock_garmin_client.add_jetlag_trip.return_value = TRIP
    flight = {
        "origin": "Tokyo, Japan",
        "origin_timezone": "Asia/Tokyo",
        "departure": "2026-10-21T00:05",
        "destination": "Los Angeles, USA",
        "destination_timezone": "America/Los_Angeles",
        "arrival": "2026-10-20T18:00",
    }
    result = json.loads(await _call(app, "add_jet_lag_trip", {"flights": [flight]}))
    assert result["status"] == "success"
    start, end, _ = mock_garmin_client.add_jetlag_trip.call_args.args
    assert (start, end) == ("2026-10-20", "2026-10-21")


@pytest.mark.asyncio
async def test_update_trip_keeps_flight_ids(app, mock_garmin_client):
    mock_garmin_client.get_jetlag_trips.return_value = [TRIP]
    await _call(app, "update_jet_lag_trip", {"trip_id": 7, "flights": [OUTBOUND, RETURN]})
    trip_id, _, _, flights = mock_garmin_client.update_jetlag_trip.call_args.args
    assert trip_id == 7
    assert flights[0]["flightId"] == 70
    assert "flightId" not in flights[1]


STORED_FLIGHTS = [
    {
        "flightId": 70,
        "originLocation": "Vilnius, Lithuania",
        "originTimestamp": "2026-10-20T10:00:00.0",
        "destinationLocation": "Tokyo, Japan",
    },
    {
        "flightId": 71,
        "originLocation": "Tokyo, Japan",
        "originTimestamp": "2026-10-30T11:00:00.0",
        "destinationLocation": "Vilnius, Lithuania",
    },
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flights, expected_ids",
    [
        ([RETURN], [71]),  # outbound removed
        (  # a flight inserted in the middle
            [
                OUTBOUND,
                {
                    **RETURN,
                    "departure": "2026-10-25T09:00",
                    "destination": "Osaka, Japan",
                    "destination_timezone": "+09:00",
                    "arrival": "2026-10-25T10:15",
                },
                RETURN,
            ],
            [70, None, 71],
        ),
        (  # the return moved a day later
            [
                OUTBOUND,
                {**RETURN, "departure": "2026-10-31T11:00", "arrival": "2026-10-31T20:00"},
            ],
            [70, 71],
        ),
    ],
)
async def test_update_trip_matches_flight_ids_by_flight(
    app, mock_garmin_client, flights, expected_ids
):
    mock_garmin_client.get_jetlag_trips.return_value = [{**TRIP, "flights": STORED_FLIGHTS}]
    await _call(app, "update_jet_lag_trip", {"trip_id": 7, "flights": flights})
    sent = mock_garmin_client.update_jetlag_trip.call_args.args[3]
    assert [flight.get("flightId") for flight in sent] == expected_ids


@pytest.mark.asyncio
async def test_update_trip_does_not_depend_on_a_read_back(app, mock_garmin_client):
    """Only the lookup before the update may read; a later read could fail."""
    mock_garmin_client.get_jetlag_trips.side_effect = [[TRIP], RuntimeError("read-back failed")]
    result = json.loads(
        await _call(app, "update_jet_lag_trip", {"trip_id": 7, "flights": [OUTBOUND]})
    )
    assert result["status"] == "success"
    assert result["trip"]["trip_id"] == 7
    assert result["trip"]["end_date"] == "2026-10-21"
    assert result["trip"]["flights"][0]["destination"] == "Tokyo, Japan"


@pytest.mark.asyncio
async def test_update_unknown_trip(app, mock_garmin_client):
    mock_garmin_client.get_jetlag_trips.return_value = []
    result = await _call(app, "update_jet_lag_trip", {"trip_id": 8, "flights": [OUTBOUND]})
    assert "No jet lag trip with ID 8" in result
    mock_garmin_client.update_jetlag_trip.assert_not_called()


@pytest.mark.asyncio
async def test_delete_trip_needs_confirmation(app, mock_garmin_client):
    mock_garmin_client.get_jetlag_trips.return_value = [TRIP]
    preview = json.loads(await _call(app, "delete_jet_lag_trip", {"trip_id": 7}))
    assert preview["status"] == "needs_confirmation"
    mock_garmin_client.delete_jetlag_trip.assert_not_called()

    done = json.loads(await _call(app, "delete_jet_lag_trip", {"trip_id": 7, "confirm": True}))
    assert done["status"] == "success"
    mock_garmin_client.delete_jetlag_trip.assert_called_once_with(7)
