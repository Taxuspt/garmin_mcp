"""Strict checks for tool arguments that name a Garmin record or a day.

Several of these values end up in a Garmin URL path, and the HTTP library
normalises a path before sending it, so a value holding path or query syntax
would change which request is made. Tools check them before talking to Garmin.
Error messages do not repeat a rejected value.
"""
import datetime
import re
from typing import Union

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Garmin's own ids are 32 hex characters (with or without dashes) and FatSecret
# ids are digits; the allowlist is wider than both but holds no URL syntax.
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NUMERIC_RE = re.compile(r"[0-9]{1,20}")


def validate_date(value: str, field: str = "date") -> str:
    """Return ``value`` if it is an existing day written as YYYY-MM-DD."""
    # fullmatch, because match() with $ lets a trailing newline through.
    # fromisoformat rejects dates that don't exist (2026-02-30) but on 3.11+
    # also accepts other ISO forms (20261014), so it can't replace the regex.
    if isinstance(value, str) and _DATE_RE.fullmatch(value):
        try:
            datetime.date.fromisoformat(value)
            return value
        except ValueError:
            pass
    raise ValueError(f"Invalid {field}: expected YYYY-MM-DD")


def validate_id(value: str, field: str) -> str:
    """Return ``value`` if it is safe to use as a record id."""
    if isinstance(value, str) and _ID_RE.fullmatch(value):
        return value
    raise ValueError(f"Invalid {field}: expected letters, digits, '-' or '_'")


def numeric_id(value: Union[int, str], field: str) -> int:
    """Return a numeric id, given as an int or a string of digits, as an int."""
    if _NUMERIC_RE.fullmatch(str(value)):
        return int(value)
    raise ValueError(f"Invalid {field}: expected digits")
