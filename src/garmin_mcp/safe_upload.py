"""Workout uploads that survive a dropped connection without creating duplicates.

Garmin sometimes closes an idle keep-alive connection just as a request goes
out ("Remote end closed connection without response", seen live on
2026-12-28). Nothing tells the client whether the workout was created. So when
the connection drops, look for a workout with the same name created in the
last few minutes. If there is one, return it. If not, upload once more.

Read timeouts are not retried: Garmin may still be processing the first
request, so a second upload could create a duplicate.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

import requests

logger = logging.getLogger(__name__)

RECENT_WINDOW = timedelta(minutes=10)
CHECK_DELAYS_S = (2.0, 3.0)
_LOOKUP_LIMIT = 30


def _is_dropped_connection(exc: BaseException) -> bool:
    if isinstance(exc, requests.exceptions.Timeout) and not isinstance(exc, requests.exceptions.ConnectTimeout):
        return False
    return isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError))


def _created_recently(created: object, now: datetime) -> bool:
    if not isinstance(created, str):
        return False
    try:
        stamp = datetime.fromisoformat(created.replace("Z", "")[:26])
    except ValueError:
        return False
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
    # Garmin's createdDate carries no zone; accept UTC or the server's local time.
    references = (now.astimezone(timezone.utc).replace(tzinfo=None), now.astimezone().replace(tzinfo=None))
    return any(-timedelta(minutes=1) <= ref - stamp <= RECENT_WINDOW for ref in references)


def find_recent_workout(client, name: str, now: datetime | None = None) -> list[dict]:
    """Workouts named ``name`` created within RECENT_WINDOW, newest first."""
    now = now or datetime.now(timezone.utc)
    try:
        workouts = client.get_workouts(0, _LOOKUP_LIMIT, order_by="CREATED_DATE", order_seq="DESC")
    except TypeError:  # older clients without the ordering keywords
        workouts = client.get_workouts(0, _LOOKUP_LIMIT)
    if not isinstance(workouts, list):
        return []
    found = [w for w in workouts if isinstance(w, dict) and w.get("workoutName") == name
             and _created_recently(w.get("createdDate"), now)]
    return sorted(found, key=lambda w: w.get("workoutId") or 0, reverse=True)


def upload_workout_safely(client, payload, sleep=time.sleep, now=None) -> dict:
    """Upload ``payload``; after a dropped connection, recover or retry once.

    Returns Garmin's response. After a recovery or retry it also carries
    ``upload_recovery``: what happened, for the tool to report.
    """
    try:
        return client.upload_workout(payload)
    except Exception as exc:
        name = payload.get("workoutName") if isinstance(payload, dict) else None
        if not name or not _is_dropped_connection(exc):
            raise
        first_error = exc
    logger.warning("Workout upload lost its connection (%s); checking whether %r was created", first_error, name)
    for delay in CHECK_DELAYS_S:
        sleep(delay)
        try:
            found = find_recent_workout(client, name, now)
        except Exception as lookup_error:  # cannot tell; do not risk a duplicate
            raise first_error from lookup_error
        if found:
            newest = found[0]
            note = {"action": "recovered", "reason": str(first_error)[:200],
                    "message": "The connection dropped, but Garmin had created the workout; no retry was sent."}
            if len(found) > 1:
                note["other_recent_ids"] = [w.get("workoutId") for w in found[1:]]
            return {"workoutId": newest.get("workoutId"), "workoutName": newest.get("workoutName"),
                    "upload_recovery": note}
    result = client.upload_workout(payload)
    note = {"action": "retried", "reason": str(first_error)[:200],
            "message": "The connection dropped and no workout with this name had been created; uploaded once more."}
    if isinstance(result, dict):
        return {**result, "upload_recovery": note}
    return result
