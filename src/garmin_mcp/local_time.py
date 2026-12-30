"""Interpret the user's local times for Garmin writes.

Write tools hand garminconnect timestamps with an explicit UTC offset, so the
instant never depends on the server host's zone (in Docker or a remote HTTP
deployment the host usually runs in UTC while the user doesn't). GARMIN_TZ (an IANA name such as "America/Los_Angeles") says which zone the
user's local times are in. Without it, tools that pass their client to
resolve_local_time use the Garmin profile's zone; the others default to UTC.
"""

import datetime
import os
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Noon reduces the chance that a date-only entry falls on an adjacent day
# when the user's time zone is unknown, but cannot guarantee it worldwide.
DATE_ONLY_TIME = datetime.time(12, 0)


def user_timezone() -> Optional[datetime.tzinfo]:
    """The zone named by GARMIN_TZ, or None when it is not configured."""
    name = (os.getenv("GARMIN_TZ") or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(
            f"GARMIN_TZ={name!r} is not a valid IANA time zone "
            "(e.g. 'America/Los_Angeles')"
        ) from e


def read_timezone() -> Optional[datetime.tzinfo]:
    """GARMIN_TZ for reads, or None (the host's zone) when unset or invalid."""
    try:
        return user_timezone()
    except ValueError:
        return None


def user_today(client, now: Optional[datetime.datetime] = None) -> datetime.date:
    """The user's current date, or their date at ``now`` (an aware datetime).

    Their zone is GARMIN_TZ if set and valid, otherwise the Garmin profile's
    (the library falls back to the host's zone if it can't read the profile).
    """
    zone = read_timezone() or client.now().tzinfo
    return (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(zone).date()


def user_timezone_name(client) -> str:
    """The IANA name of the user's zone, for endpoints that need a name.

    There is no fallback to the host's zone: it often has no IANA name, and a
    guess would silently record the wrong instant.
    """
    configured = user_timezone()
    if configured is not None:
        return str(configured)
    name = client.get_user_timezone()
    if isinstance(name, str) and name:
        return name
    raise ValueError(
        "The time zone is unknown: GARMIN_TZ is not set and the Garmin profile's "
        "time zone could not be read. Pass time_zone (e.g. 'America/Los_Angeles')"
    )


def resolve_local_time(value: Optional[str], client=None) -> datetime.datetime:
    """Parse a user date or timestamp into an aware datetime.

    - "YYYY-MM-DD": that day at DATE_ONLY_TIME in the user's zone.
    - "YYYY-MM-DDTHH:MM[:SS]": wall-clock time in the user's zone.
    - A timestamp with an offset (or "Z") keeps its instant. With a client it
      is converted to the user's zone, because Garmin files the entry under the
      local date; without one, or if that zone is unknown, it keeps its offset.
    - None or an empty string: now in the user's zone.

    The user's zone is GARMIN_TZ if set. Otherwise it is the Garmin profile's
    zone when a garminconnect client is given (the library falls back to the
    host's zone if it can't read the profile), or UTC without a client.
    """
    configured_tz = user_timezone()

    def zone():
        # Looked up only when needed: the first client.now() reads the profile.
        if configured_tz is not None:
            return configured_tz
        return client.now().tzinfo if client is not None else datetime.timezone.utc

    if value is None or not str(value).strip():
        return datetime.datetime.now(zone())

    text = str(value).strip().replace("Z", "+00:00")
    try:
        if len(text) == 10:
            dt = datetime.datetime.combine(
                datetime.date.fromisoformat(text), DATE_ONLY_TIME
            )
        else:
            dt = datetime.datetime.fromisoformat(text)
    except ValueError as e:
        raise ValueError(
            f"Invalid date/time {value!r}: use YYYY-MM-DD or "
            "YYYY-MM-DDTHH:MM[:SS] (optionally with a UTC offset)"
        ) from e

    if dt.tzinfo is None:
        user_zone = zone()
        if client is None or isinstance(user_zone, ZoneInfo):
            return dt.replace(tzinfo=user_zone)
        # The library's fallback is the host's offset right now, which can be
        # an hour off on the other side of a DST change.
        return dt.astimezone()
    if client is not None:
        user_zone = zone()
        # GARMIN_TZ and the profile give a ZoneInfo. Anything else is the
        # library's fallback to the host's zone, a worse guess than the offset.
        if isinstance(user_zone, ZoneInfo):
            dt = dt.astimezone(user_zone)
    return dt


def format_epoch_ms(epoch_ms: float) -> str:
    """ISO 8601 with an explicit offset, in GARMIN_TZ or the host's zone."""
    tz = read_timezone()
    dt = datetime.datetime.fromtimestamp(epoch_ms / 1000.0, tz)
    if tz is None:
        dt = dt.astimezone()
    return dt.isoformat(timespec="seconds")
