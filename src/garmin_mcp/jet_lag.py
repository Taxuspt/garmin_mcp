"""
Jet Lag Adviser functions for Garmin Connect MCP Server
"""
import json
from datetime import datetime, timedelta
from typing import Annotated, Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from pydantic import Field
from typing_extensions import TypedDict

from garmin_mcp.local_time import user_today
from garmin_mcp.write_errors import WriteTracker

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


_SEVERITY = {
    0: "guidance not available",
    1: "none",
    2: "mild",
    3: "moderate",
    4: "significant",
    5: "severe",
}

_GUIDANCE = {
    "LHA_JET_LAG_NOTIFICATION_TYPE_ACTIVITIES": "be active",
    "LHA_JET_LAG_NOTIFICATION_TYPE_LIGHT_AVOID": "avoid light",
    "LHA_JET_LAG_NOTIFICATION_TYPE_LIGHT_AVOID_END": "avoid light ends",
    "LHA_JET_LAG_NOTIFICATION_TYPE_LIGHT_EXPOSE": "seek light",
    "LHA_JET_LAG_NOTIFICATION_TYPE_SLEEP": "sleep",
}

_TIMEZONE_HELP = "IANA timezone such as 'Europe/Vilnius', or a UTC offset such as '+02:00'"

# The offsets garminconnect accepts.
_MIN_OFFSET = timedelta(hours=-12)
_MAX_OFFSET = timedelta(hours=14)


class Flight(TypedDict):
    """One flight leg of a trip. All times are local to the place."""

    origin: Annotated[str, Field(description="Departure city, e.g. 'Vilnius, Lithuania'")]
    origin_timezone: Annotated[str, Field(description=_TIMEZONE_HELP)]
    departure: Annotated[str, Field(description="Local departure time, YYYY-MM-DDTHH:MM")]
    destination: Annotated[str, Field(description="Arrival city, e.g. 'Tokyo, Japan'")]
    destination_timezone: Annotated[str, Field(description=_TIMEZONE_HELP)]
    arrival: Annotated[str, Field(description="Local arrival time, YYYY-MM-DDTHH:MM")]


def _local_time(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is not None or ":" not in value:
        raise ValueError(
            f"{field} must be a local time such as '2026-10-04T15:20' "
            f"without a UTC offset, got {value!r}"
        )
    return parsed


def _city(value: str, field: str) -> str:
    city = value.strip()
    if not city:
        raise ValueError(f"{field} must not be empty")
    return city


def _utc_offset(timezone: str, when: datetime, field: str) -> timedelta:
    """UTC offset of an IANA timezone (or a literal offset) at a local time."""
    timezone = timezone.strip()
    try:
        if timezone[:1] in ("+", "-"):
            zone = datetime.strptime(timezone, "%z").tzinfo
        else:
            zone = ZoneInfo(timezone)
        offset = when.replace(tzinfo=zone).utcoffset()
    except (ValueError, OSError, KeyError):
        # ZoneInfoNotFoundError is a KeyError; a directory name is an OSError.
        raise ValueError(f"{field} must be an {_TIMEZONE_HELP}, got {timezone!r}") from None
    if not _MIN_OFFSET <= offset <= _MAX_OFFSET:
        raise ValueError(f"{field} must be between -12:00 and +14:00, got {timezone!r}")
    return offset


def _format_offset(offset: timedelta) -> str:
    minutes = int(offset.total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _build_flights(flights: List[Flight]) -> List[Dict[str, Any]]:
    """Turn the tool's flights into Garmin's, checking that they are in order."""
    if not flights:
        raise ValueError("flights must hold at least one flight")
    result = []
    previous_arrival = None
    for index, flight in enumerate(flights):
        name = f"flights[{index}]"
        departure = _local_time(flight["departure"], f"{name}.departure")
        arrival = _local_time(flight["arrival"], f"{name}.arrival")
        origin_offset = _utc_offset(
            flight["origin_timezone"], departure, f"{name}.origin_timezone"
        )
        destination_offset = _utc_offset(
            flight["destination_timezone"], arrival, f"{name}.destination_timezone"
        )
        departure_utc = departure - origin_offset
        arrival_utc = arrival - destination_offset
        if arrival_utc <= departure_utc:
            raise ValueError(f"{name} arrives before it departs; check times and timezones")
        if previous_arrival is not None and departure_utc < previous_arrival:
            raise ValueError(f"{name} departs before the previous flight arrives")
        previous_arrival = arrival_utc
        result.append(
            {
                "originLocation": _city(flight["origin"], f"{name}.origin"),
                "originTimezone": _format_offset(origin_offset),
                "originTimestamp": departure.strftime("%Y-%m-%dT%H:%M:%S.00"),
                "destinationLocation": _city(flight["destination"], f"{name}.destination"),
                "destinationTimezone": _format_offset(destination_offset),
                "destinationTimestamp": arrival.strftime("%Y-%m-%dT%H:%M:%S.00"),
            }
        )
    return result


def _trip_dates(flights: List[Dict[str, Any]]) -> tuple:
    """Earliest and latest local date of the trip.

    Not simply the first departure and the last arrival: a flight east across
    the date line can land on an earlier local date than it left, and
    garminconnect refuses a start date after the end date.
    """
    dates = [
        flight[key][:10]
        for flight in flights
        for key in ("originTimestamp", "destinationTimestamp")
    ]
    return min(dates), max(dates)


def _keep_flight_ids(flights: List[Dict[str, Any]], existing: List[Dict[str, Any]]) -> None:
    """Copy each stored flight's flightId to the same flight in the new list.

    A flight is the same when its cities and departure match, or else its
    cities alone, so a flight can move in time without losing its ID. A flight
    that matches nothing stays without an ID and Garmin creates it.
    """

    def route(flight):
        return tuple(
            str(flight.get(key) or "").strip().casefold()
            for key in ("originLocation", "destinationLocation")
        )

    def route_and_departure(flight):
        # To the minute, because the stored seconds can be formatted differently.
        return route(flight), str(flight.get("originTimestamp") or "")[:16]

    remaining = [flight for flight in existing if flight.get("flightId") is not None]
    for identity in (route_and_departure, route):
        for flight in flights:
            if "flightId" in flight:
                continue
            match = next((old for old in remaining if identity(old) == identity(flight)), None)
            if match is not None:
                flight["flightId"] = match["flightId"]
                remaining.remove(match)


def _curate_status(status: Dict[str, Any]) -> Dict[str, Any]:
    severity = status.get("severity")
    difference = status.get("bodyClockDifference")
    curated = {
        "date": status.get("calendarDate"),
        "severity": _SEVERITY.get(severity, severity),
        "severity_percent": status.get("severityPercentage"),
        "body_clock_difference_hours": (
            round(difference / 60, 1) if difference is not None else None
        ),
        "guidance": [
            {
                "advice": _GUIDANCE.get(item.get("guidanceType"), item.get("guidanceType")),
                "start": item.get("guidanceStartTime"),
                "end": item.get("guidanceEndTime"),
            }
            for item in status.get("suggestions") or []
        ],
    }
    return {key: value for key, value in curated.items() if value is not None}


def _curate_trip(trip: Dict[str, Any]) -> Dict[str, Any]:
    curated = {
        "trip_id": trip.get("tripId"),
        "start_date": trip.get("startDate"),
        "end_date": trip.get("endDate"),
        "flights": [
            {
                "origin": flight.get("originLocation"),
                "origin_timezone": flight.get("originTimezone"),
                "departure": flight.get("originTimestamp"),
                "destination": flight.get("destinationLocation"),
                "destination_timezone": flight.get("destinationTimezone"),
                "arrival": flight.get("destinationTimestamp"),
            }
            for flight in trip.get("flights") or []
        ],
    }
    if isinstance(trip.get("dailyStatus"), dict):
        curated["status"] = _curate_status(trip["dailyStatus"])
    return curated


def _find_trip(trip_id: int) -> Dict[str, Any]:
    for trip in garmin_client.get_jetlag_trips() or []:
        if str(trip.get("tripId")) == str(trip_id):
            return trip
    raise ValueError(f"No jet lag trip with ID {trip_id}; see get_jet_lag_trips")


def register_tools(app):
    """Register all Jet Lag Adviser tools with the MCP server app"""

    @app.tool()
    async def get_jet_lag_trips() -> str:
        """Get the trips and flights in Garmin's Jet Lag Adviser.

        Garmin deletes a trip by itself once it is over and the body clock has
        adjusted, so past trips are not listed.
        """
        try:
            trips = garmin_client.get_jetlag_trips() or []
            return json.dumps(
                {"count": len(trips), "trips": [_curate_trip(trip) for trip in trips]},
                indent=2,
            )
        except Exception as e:
            return f"Error retrieving jet lag trips: {str(e)}"

    @app.tool()
    async def get_jet_lag_status(date: Optional[str] = None) -> str:
        """Get jet lag severity and the day's light, sleep and activity guidance.

        Garmin has this only from a few days before a trip until the body
        clock has adjusted after it.

        Args:
            date: Date in YYYY-MM-DD format (default: today)
        """
        try:
            date = date or user_today(garmin_client).isoformat()
            status = garmin_client.get_jetlag_status(date)
            if not status:
                return f"No jet lag data for {date}."
            return json.dumps(_curate_status(status), indent=2)
        except Exception as e:
            return f"Error retrieving jet lag status: {str(e)}"

    @app.tool()
    async def add_jet_lag_trip(flights: List[Flight]) -> str:
        """Add a trip to Garmin's Jet Lag Adviser.

        Each flight is one leg, so enter a connection as two flights. Include
        the return flight in the same trip. Garmin refuses a trip whose dates
        overlap another one; change that trip with update_jet_lag_trip instead.

        Args:
            flights: Every flight leg of the trip in order, outbound and return.
        """
        tracker = WriteTracker("add_jet_lag_trip", "Error adding jet lag trip")
        try:
            payload = _build_flights(flights)
            start_date, end_date = _trip_dates(payload)
            tracker.sending()
            trip = garmin_client.add_jetlag_trip(start_date, end_date, payload)
            tracker.committed()
            return json.dumps({"status": "success", "trip": _curate_trip(trip)}, indent=2)
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def update_jet_lag_trip(trip_id: int, flights: List[Flight]) -> str:
        """Replace the flights of a trip in Garmin's Jet Lag Adviser.

        The new list replaces the old one, so send every flight of the trip,
        including the ones that do not change.

        Args:
            trip_id: ID of the trip (from get_jet_lag_trips).
            flights: All flights of the trip in order.
        """
        tracker = WriteTracker("update_jet_lag_trip", "Error updating jet lag trip")
        try:
            payload = _build_flights(flights)
            start_date, end_date = _trip_dates(payload)
            # Garmin updates a flight in place when its flightId is kept.
            _keep_flight_ids(payload, _find_trip(trip_id).get("flights") or [])
            tracker.sending()
            garmin_client.update_jetlag_trip(trip_id, start_date, end_date, payload)
            tracker.committed()
            # Garmin answers with an empty body, so report what was sent.
            updated = {
                "tripId": trip_id,
                "startDate": start_date,
                "endDate": end_date,
                "flights": payload,
            }
            return json.dumps({"status": "success", "trip": _curate_trip(updated)}, indent=2)
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def delete_jet_lag_trip(trip_id: int, confirm: bool = False) -> str:
        """Delete a trip from Garmin's Jet Lag Adviser.

        This also stops its guidance and cannot be undone. Call once with
        confirm=false (the default) to preview the trip, then call again with
        confirm=true to delete it.

        Args:
            trip_id: ID of the trip (from get_jet_lag_trips).
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        tracker = WriteTracker("delete_jet_lag_trip", "Error deleting jet lag trip")
        try:
            trip = _curate_trip(_find_trip(trip_id))
            if not confirm:
                return json.dumps(
                    {
                        "status": "needs_confirmation",
                        "trip": trip,
                        "message": (
                            "This permanently deletes the trip and its jet lag guidance. "
                            "Call again with confirm=true to proceed."
                        ),
                    },
                    indent=2,
                )
            tracker.sending()
            garmin_client.delete_jetlag_trip(trip_id)
            tracker.committed()
            return json.dumps({"status": "success", "deleted": trip}, indent=2)
        except Exception as e:
            return tracker.error(e)

    return app
