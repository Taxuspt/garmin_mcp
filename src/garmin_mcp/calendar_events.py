"""
Calendar event (race) and note functions for Garmin Connect MCP Server
"""
import json
import re
from datetime import date
from typing import Annotated, Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import Field

from garmin_mcp.request_errors import should_stop
from garmin_mcp.write_errors import WriteTracker

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Event types Garmin accepts; it answers others, such as triathlon, with HTTP 500.
EventSport = Literal[
    "running",
    "trail_running",
    "cycling",
    "mountain_biking",
    "gravel_cycling",
    "swimming",
    "multi_sport",
    "hiking",
    "walking",
]
EventPriority = Literal["primary", "supporting", "none"]

# get_calendar_notes sends one request per month and one per note.
MAX_NOTE_RANGE_DAYS = 366

# The garmin_client will be set by the main file
garmin_client = None

# Garmin's calendar-service groups every calendar entry under an itemType.
# Races the user added or subscribed to arrive as "event"; workouts, weigh-ins
# and badges share the same feed and are ignored here.
EVENT_ITEM_TYPE = "event"
NOTE_ITEM_TYPE = "note"

# Garmin's calendar-service sends completionTarget.unit as one of these
# strings (Connect's custom-event picker: meter, kilometer, yard, mile).
# Always report meters; unknown units become None.
_DISTANCE_UNIT_TO_METERS = {
    "meter": 1.0,
    "kilometer": 1000.0,
    "yard": 0.9144,
    "mile": 1609.344,
}


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


def _validate_date(value: str, field: str = "date") -> date:
    if not _DATE_RE.match(value):
        raise ValueError(f"Invalid {field} '{value}': expected YYYY-MM-DD")
    return date.fromisoformat(value)


def _require_text(value: Optional[str], message: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)


def _validate_time_zone(value: str) -> None:
    try:
        ZoneInfo(value)
    except (ValueError, OSError, KeyError):
        # ZoneInfoNotFoundError is a KeyError; a directory name is an OSError.
        raise ValueError(
            f"Invalid time_zone '{value}': expected an IANA timezone such as Europe/Vilnius"
        ) from None


def _month_range(start: date, end: date):
    """Yield (year, month) pairs covering start..end inclusive."""
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _fetch_month(year: int, month: int) -> List[Dict[str, Any]]:
    """Return the raw calendar items for one month.

    Despite its name, the library's get_scheduled_workouts returns the whole
    calendar feed for a month, events included. It takes a 1-indexed month and
    converts it to the 0-indexed month Garmin's calendar-service expects.
    """
    data = garmin_client.get_scheduled_workouts(year, month)
    if not isinstance(data, dict):
        return []
    items = data.get("calendarItems")
    return items if isinstance(items, list) else []


def _as_dict(value: Any) -> Dict[str, Any]:
    """Return a dict for Garmin fields that may be null or another shape."""
    return value if isinstance(value, dict) else {}


def _target_distance_meters(item: Dict[str, Any]) -> Optional[float]:
    """Return the event's distance goal, if it is expressed as a distance."""
    target = _as_dict(item.get("completionTarget"))
    if target.get("unitType") != "distance":
        return None
    value = target.get("value")
    scale = _DISTANCE_UNIT_TO_METERS.get(target.get("unit"))
    if not isinstance(value, (int, float)) or isinstance(value, bool) or scale is None:
        return None
    return float(value) * scale


def _fetch_event_detail(item: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch the event detail payload, which contains the custom goal."""
    event_id = item.get("id")
    event_uuid = _clean_str(item.get("shareableEventUuid"))
    if isinstance(event_id, (int, str)) and not isinstance(event_id, bool):
        path = f"/calendar-service/event/{event_id}"
    elif event_uuid:
        path = f"/calendar-service/event/{event_uuid}/shareable"
    else:
        return {}

    return _as_dict(garmin_client.connectapi(path))


def _curate_events(items: List[Dict[str, Any]]) -> tuple[List[Dict[str, Any]], int]:
    """Curate events with their details; also count the details not read.

    Event-detail availability must not make the calendar list unusable, but
    the caller has to know that a missing goal time may just be unread. After
    a rate limit or outage the remaining details are not requested.
    """
    events = []
    unread = 0
    stopped = False
    for item in items:
        detail: Dict[str, Any] = {}
        if stopped:
            unread += 1
        else:
            try:
                detail = _fetch_event_detail(item)
            except Exception as e:
                unread += 1
                stopped = should_stop(e)
        events.append(_curate_event(item, detail))
    return events, unread


def _goal_time_seconds(detail: Dict[str, Any]) -> Optional[float]:
    """Return the user's custom event goal when Garmin stores it as time."""
    customization = _as_dict(detail.get("eventCustomization"))
    goal = _as_dict(customization.get("customGoal"))
    value = goal.get("value")
    if (
        goal.get("unitType") != "time"
        or goal.get("unit") != "second"
        or not isinstance(value, (int, float))
        or isinstance(value, bool)
    ):
        return None
    return float(value)


def _clean_str(value: Any) -> Optional[str]:
    """Return a trimmed string, or None for the blanks Garmin sends."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


def _curate_event(
    item: Dict[str, Any], detail: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Curate one raw calendar event into a compact shape."""
    event_time = _as_dict(item.get("eventTimeLocal"))
    return {
        "event_id": item.get("id"),
        "title": item.get("title"),
        "date": item.get("date"),
        "is_race": bool(item.get("isRace")),
        "primary_event": bool(item.get("primaryEvent")),
        "subscribed": bool(item.get("subscribed")),
        "distance_meters": _target_distance_meters(item),
        "goal_time_seconds": _goal_time_seconds(detail or {}),
        "start_time_local": event_time.get("startTimeHhMm"),
        "time_zone": event_time.get("timeZoneId"),
        "location": _clean_str(item.get("location")),
        "url": item.get("url"),
        "event_uuid": item.get("shareableEventUuid"),
    }


def _apply_event_fields(
    event: Dict[str, Any],
    *,
    name: Optional[str],
    date: Optional[str],
    sport: Optional[str],
    distance_meters: Optional[float],
    goal_time_seconds: Optional[int],
    priority: Optional[str],
    start_time: Optional[str],
    time_zone: Optional[str],
    location: Optional[str],
    note: Optional[str],
) -> None:
    """Set the given fields on a Garmin event object, leaving the rest alone."""
    if date is not None:
        _validate_date(date)
    if name is not None:
        _require_text(name, "name must not be empty")
    if start_time is not None and not _TIME_RE.match(start_time):
        raise ValueError(f"Invalid start_time '{start_time}': expected HH:MM")
    if time_zone is not None:
        _validate_time_zone(time_zone)
    for key, value in (
        ("eventName", name),
        ("date", date),
        ("eventType", sport),
        ("location", location),
        ("note", note),
    ):
        if value is not None:
            event[key] = value

    if distance_meters is not None:
        # Garmin rounds to two decimals, so kilometers would turn a half
        # marathon into 21.1 km.
        event["completionTarget"] = {
            "value": distance_meters,
            "unit": "meter",
            "unitType": "distance",
        }

    if start_time is not None or time_zone is not None:
        current = _as_dict(event.get("eventTimeLocal"))
        start_time = start_time or current.get("startTimeHhMm")
        time_zone = time_zone or current.get("timeZoneId")
        if not start_time or not time_zone:
            raise ValueError("start_time and time_zone must be set together")
        event["eventTimeLocal"] = {"startTimeHhMm": start_time, "timeZoneId": time_zone}

    customization = dict(_as_dict(event.get("eventCustomization")))
    if goal_time_seconds is not None:
        customization["customGoal"] = (
            {"value": goal_time_seconds, "unit": "second", "unitType": "time"}
            if goal_time_seconds
            else None
        )
    if priority is not None:
        customization["isPrimaryEvent"] = priority == "primary"
        customization["isTrainingEvent"] = priority == "supporting"
    event["eventCustomization"] = customization


def _own_event(event_id: int) -> Dict[str, Any]:
    """Return the full event, refusing public events the user only joined."""
    event = garmin_client.get_calendar_event(event_id)
    if not event:
        raise ValueError(f"No calendar event with ID {event_id}")
    if event.get("eventOrganizer") is False:
        raise ValueError(f"Event {event_id} was not created by the user and cannot be changed")
    return event


def _curate_event_detail(event: Dict[str, Any]) -> Dict[str, Any]:
    """Curate the event object that the single-event endpoints return."""
    customization = _as_dict(event.get("eventCustomization"))
    event_time = _as_dict(event.get("eventTimeLocal"))
    priority = "none"
    if customization.get("isPrimaryEvent"):
        priority = "primary"
    elif customization.get("isTrainingEvent"):
        priority = "supporting"
    return {
        "event_id": event.get("id"),
        "title": event.get("eventName"),
        "date": event.get("date"),
        "sport": event.get("eventType"),
        "is_race": bool(event.get("race")),
        "priority": priority,
        "distance_meters": _target_distance_meters(event),
        "goal_time_seconds": _goal_time_seconds(event),
        "start_time_local": event_time.get("startTimeHhMm"),
        "time_zone": event_time.get("timeZoneId"),
        "location": _clean_str(event.get("location")),
        "note": _clean_str(event.get("note")),
    }


def _fetch_note(note_id: int) -> Dict[str, Any]:
    note = garmin_client.connectapi(f"/calendar-service/note/{note_id}")
    if not note:
        raise ValueError(f"No calendar note with ID {note_id}")
    return note


def _read_notes(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return the curated notes behind calendar feed items.

    The feed has the ID, date and title but not the text. When a note itself
    cannot be read, report those, so one note does not hide the others. After a
    rate limit or outage, the remaining notes are not requested.
    """
    notes = []
    stop_error = None
    for item in items:
        error: Optional[Exception] = stop_error
        if error is None:
            try:
                notes.append(_curate_note(_fetch_note(item["id"])))
                continue
            except Exception as e:
                error = e
                if should_stop(e):
                    stop_error = e
        notes.append(
            {
                "note_id": item["id"],
                "date": item.get("date"),
                "title": item.get("title"),
                "text": None,
                "error": f"Could not read the note text: {error}",
            }
        )
    return notes


def _curate_note(note: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "note_id": note.get("id"),
        "date": note.get("date"),
        "title": note.get("noteName"),
        "text": _clean_str(note.get("content")),
    }


def _needs_confirmation(kind: str, preview: Dict[str, Any]) -> str:
    return json.dumps(
        {
            "status": "needs_confirmation",
            kind: preview,
            "message": (
                f"This permanently deletes the {kind} from Garmin Connect and "
                "cannot be undone. Call again with confirm=true to proceed."
            ),
        },
        indent=2,
        ensure_ascii=False,
    )


def register_tools(app):
    """Register all calendar event tools with the MCP server app"""

    @app.tool()
    async def get_calendar_events(start_date: str, end_date: str) -> str:
        """Get races and events on the Garmin Connect calendar between two dates

        Returns calendar entries the user added or subscribed to in Garmin
        Connect, such as upcoming races. Use this to answer questions about
        which events or races are scheduled.

        These entries are not returned by get_scheduled_workouts, which covers
        only workouts, nor by get_goals. This is the only tool that exposes
        them.

        Each event reports its distance in meters when Garmin stores one,
        the user's custom goal time in seconds when set, the local start
        time when the organiser published it, and two flags: is_race marks
        the entry as a race rather than a general event, and primary_event
        marks the goal race that an active training plan targets. Goal time
        comes from a per-event detail request; a warning says when some of
        those could not be read.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        try:
            start = _validate_date(start_date, "start_date")
            end = _validate_date(end_date, "end_date")
            if start > end:
                return "start_date must be on or before end_date."

            items: List[Dict[str, Any]] = []
            seen = set()
            for year, month in _month_range(start, end):
                for item in _fetch_month(year, month):
                    if not isinstance(item, dict):
                        continue
                    if item.get("itemType") != EVENT_ITEM_TYPE:
                        continue
                    # The first and last month of the range extend past it.
                    day = item.get("date")
                    if not isinstance(day, str) or not start_date <= day <= end_date:
                        continue
                    # Multi-month responses can repeat an event at the seams.
                    # Private events have no UUID; two of them can share a
                    # title and date, so tell those apart by ID.
                    key = (
                        item.get("shareableEventUuid") or item.get("id"),
                        item.get("title"),
                        day,
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append(item)

            events, unread = _curate_events(items)
            events.sort(key=lambda event: (event["date"], event["title"] or ""))

            curated = {
                "count": len(events),
                "date_range": {"start": start_date, "end": end_date},
                "events": events,
            }
            if unread:
                curated["warning"] = (
                    f"Details of {unread} event(s) could not be read, so a goal "
                    "time may be missing. Try again later."
                )
            return json.dumps(curated, indent=2, ensure_ascii=False)
        except ValueError as e:
            return str(e)
        except Exception as e:
            return f"Error retrieving calendar events: {str(e)}"

    @app.tool()
    async def create_calendar_event(
        name: str,
        date: str,
        sport: EventSport,
        distance_meters: Annotated[Optional[float], Field(gt=0)] = None,
        goal_time_seconds: Annotated[Optional[int], Field(gt=0)] = None,
        is_race: bool = True,
        priority: EventPriority = "none",
        start_time: Optional[str] = None,
        time_zone: Optional[str] = None,
        location: Optional[str] = None,
        note: Optional[str] = None,
    ) -> str:
        """Add a race or other event to the Garmin Connect calendar

        The event is private. Use create_calendar_note for a plain reminder.

        Args:
            name: Event name
            date: Event date in YYYY-MM-DD format
            sport: Sport of the event; use multi_sport for a triathlon
            distance_meters: Event distance in meters
            goal_time_seconds: Finish time to aim for, in seconds
            is_race: False for an event that is not a race
            priority: primary is the one goal race that training plans target,
                supporting is a race on the way to it
            start_time: Local start time, HH:MM; needs time_zone
            time_zone: IANA timezone of the start time, e.g. Europe/Vilnius
            location: Where the event takes place
            note: Free text
        """
        tracker = WriteTracker("create_calendar_event", "Error creating calendar event")
        try:
            event = {
                "eventPrivacy": {
                    "label": "PRIVATE",
                    "isShareable": False,
                    "isDiscoverable": False,
                },
                "race": is_race,
            }
            _apply_event_fields(
                event,
                name=name,
                date=date,
                sport=sport,
                distance_meters=distance_meters,
                goal_time_seconds=goal_time_seconds,
                priority=priority,
                start_time=start_time,
                time_zone=time_zone,
                location=location,
                note=note,
            )
            tracker.sending()
            created = garmin_client.create_calendar_event(event)
            tracker.committed()
            return json.dumps(
                {"status": "success", "event": _curate_event_detail(created)},
                indent=2,
                ensure_ascii=False,
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def update_calendar_event(
        event_id: int,
        name: Optional[str] = None,
        date: Optional[str] = None,
        sport: Optional[EventSport] = None,
        distance_meters: Annotated[Optional[float], Field(gt=0)] = None,
        goal_time_seconds: Annotated[Optional[int], Field(ge=0)] = None,
        is_race: Optional[bool] = None,
        priority: Optional[EventPriority] = None,
        start_time: Optional[str] = None,
        time_zone: Optional[str] = None,
        location: Optional[str] = None,
        note: Optional[str] = None,
    ) -> str:
        """Change a race or other event on the Garmin Connect calendar

        Only the fields you pass change. Works on events the user created, not
        on public events they subscribed to.

        Args:
            event_id: ID of the event (from get_calendar_events)
            name: Event name
            date: Event date in YYYY-MM-DD format
            sport: Sport of the event
            distance_meters: Event distance in meters
            goal_time_seconds: Finish time to aim for, in seconds; 0 removes it
            is_race: Whether the event is a race
            priority: primary, supporting or none
            start_time: Local start time, HH:MM
            time_zone: IANA timezone of the start time, e.g. Europe/Vilnius
            location: Where the event takes place
            note: Free text; an empty string removes it
        """
        tracker = WriteTracker("update_calendar_event", "Error updating calendar event")
        try:
            # Garmin replaces the whole event, so change the stored one.
            event = _own_event(event_id)
            if is_race is not None:
                event["race"] = is_race
            _apply_event_fields(
                event,
                name=name,
                date=date,
                sport=sport,
                distance_meters=distance_meters,
                goal_time_seconds=goal_time_seconds,
                priority=priority,
                start_time=start_time,
                time_zone=time_zone,
                location=location,
                note=note,
            )
            tracker.sending()
            garmin_client.update_calendar_event(event_id, event)
            tracker.committed()
            return json.dumps(
                {"status": "success", "event": _curate_event_detail(event)},
                indent=2,
                ensure_ascii=False,
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def delete_calendar_event(event_id: int, confirm: bool = False) -> str:
        """Delete a race or other event from the Garmin Connect calendar

        This cannot be undone. Call once with confirm=false (the default) to
        preview the event, then call again with confirm=true to delete it.

        Args:
            event_id: ID of the event (from get_calendar_events)
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        tracker = WriteTracker("delete_calendar_event", "Error deleting calendar event")
        try:
            event = _curate_event_detail(_own_event(event_id))
            if not confirm:
                return _needs_confirmation("event", event)
            tracker.sending()
            garmin_client.delete_calendar_event(event_id)
            tracker.committed()
            return json.dumps(
                {"status": "success", "deleted": event}, indent=2, ensure_ascii=False
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def get_calendar_notes(start_date: str, end_date: str) -> str:
        """Get the notes on the Garmin Connect calendar between two dates

        Maximum range: 366 days per call.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        try:
            start = _validate_date(start_date, "start_date")
            end = _validate_date(end_date, "end_date")
            if start > end:
                return "start_date must be on or before end_date."
            days = (end - start).days + 1
            if days > MAX_NOTE_RANGE_DAYS:
                return (
                    f"Date range too large ({days} days). "
                    f"Maximum is {MAX_NOTE_RANGE_DAYS} days."
                )
            # Months overlap at the seams, so key the notes by ID.
            items = {}
            for year, month in _month_range(start, end):
                for item in _fetch_month(year, month):
                    if not isinstance(item, dict) or item.get("itemType") != NOTE_ITEM_TYPE:
                        continue
                    if start_date <= (item.get("date") or "") <= end_date:
                        items[item["id"]] = item
            notes = _read_notes(sorted(items.values(), key=lambda i: i["date"]))
            return json.dumps(
                {"count": len(notes), "notes": notes}, indent=2, ensure_ascii=False
            )
        except ValueError as e:
            return str(e)
        except Exception as e:
            return f"Error retrieving calendar notes: {str(e)}"

    @app.tool()
    async def create_calendar_note(date: str, title: str, text: str = "") -> str:
        """Add a note to a day on the Garmin Connect calendar

        Args:
            date: Date in YYYY-MM-DD format
            title: Note title, shown on the calendar
            text: Note text
        """
        tracker = WriteTracker("create_calendar_note", "Error creating calendar note")
        try:
            _validate_date(date)
            _require_text(title, "title must not be empty")
            tracker.sending()
            note = garmin_client.create_calendar_note(date, title, text)
            tracker.committed()
            return json.dumps(
                {"status": "success", "note": _curate_note(note)},
                indent=2,
                ensure_ascii=False,
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def update_calendar_note(
        note_id: int,
        date: Optional[str] = None,
        title: Optional[str] = None,
        text: Optional[str] = None,
    ) -> str:
        """Change or move a note on the Garmin Connect calendar

        Only the fields you pass change.

        Args:
            note_id: ID of the note (from get_calendar_notes)
            date: New date in YYYY-MM-DD format
            title: New title
            text: New text; an empty string removes it
        """
        tracker = WriteTracker("update_calendar_note", "Error updating calendar note")
        try:
            if date is not None:
                _validate_date(date)
            note = _fetch_note(note_id)
            for key, value in (("date", date), ("noteName", title), ("content", text)):
                if value is not None:
                    note[key] = value
            _require_text(
                note.get("noteName"),
                "title must not be empty"
                if title is not None
                else f"Note {note_id} has no title and cannot be saved without one; pass title too",
            )
            tracker.sending()
            garmin_client.update_calendar_note(
                note_id, note["date"], note["noteName"], note.get("content") or ""
            )
            tracker.committed()
            return json.dumps(
                {"status": "success", "note": _curate_note(note)},
                indent=2,
                ensure_ascii=False,
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def delete_calendar_note(note_id: int, confirm: bool = False) -> str:
        """Delete a note from the Garmin Connect calendar

        This cannot be undone. Call once with confirm=false (the default) to
        preview the note, then call again with confirm=true to delete it.

        Args:
            note_id: ID of the note (from get_calendar_notes)
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        tracker = WriteTracker("delete_calendar_note", "Error deleting calendar note")
        try:
            note = _curate_note(_fetch_note(note_id))
            if not confirm:
                return _needs_confirmation("note", note)
            tracker.sending()
            garmin_client.delete_calendar_note(note_id)
            tracker.committed()
            return json.dumps(
                {"status": "success", "deleted": note}, indent=2, ensure_ascii=False
            )
        except Exception as e:
            return tracker.error(e)

    return app
