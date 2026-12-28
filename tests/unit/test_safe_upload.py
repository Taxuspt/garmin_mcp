"""Uploads after a dropped connection: recover, retry once, never duplicate."""
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
import requests

from garmin_mcp.safe_upload import find_recent_workout, upload_workout_safely

NOW = datetime(2026, 12, 28, 17, 0, tzinfo=timezone.utc)
PAYLOAD = {"workoutName": "Treino"}
DROP = requests.exceptions.ConnectionError("('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")


def client_with(upload, listing=()):
    client = MagicMock()
    client.upload_workout.side_effect = upload
    client.get_workouts.return_value = list(listing)
    return client


def test_plain_success_needs_no_lookup():
    client = client_with([{"workoutId": 1, "workoutName": "Treino"}])
    assert upload_workout_safely(client, PAYLOAD, sleep=lambda s: None, now=NOW) == {"workoutId": 1, "workoutName": "Treino"}
    client.get_workouts.assert_not_called()


def test_dropped_connection_recovers_created_workout_without_retry():
    listing = [{"workoutId": 9, "workoutName": "Treino", "createdDate": "2026-12-28T16:59:40.0"},
               {"workoutId": 3, "workoutName": "Treino", "createdDate": "2026-12-27T21:40:00.0"}]
    client = client_with([DROP], listing)
    result = upload_workout_safely(client, PAYLOAD, sleep=lambda s: None, now=NOW)
    assert result["workoutId"] == 9 and result["upload_recovery"]["action"] == "recovered"
    assert client.upload_workout.call_count == 1


def test_dropped_connection_retries_once_when_nothing_was_created():
    old = [{"workoutId": 3, "workoutName": "Treino", "createdDate": "2026-12-27T21:40:00.0"}]
    client = client_with([DROP, {"workoutId": 10, "workoutName": "Treino"}], old)
    result = upload_workout_safely(client, PAYLOAD, sleep=lambda s: None, now=NOW)
    assert result["workoutId"] == 10 and result["upload_recovery"]["action"] == "retried"
    assert client.upload_workout.call_count == 2 and client.get_workouts.call_count == 2


def test_second_failure_is_raised():
    client = client_with([DROP, DROP])
    with pytest.raises(requests.exceptions.ConnectionError):
        upload_workout_safely(client, PAYLOAD, sleep=lambda s: None, now=NOW)
    assert client.upload_workout.call_count == 2


@pytest.mark.parametrize("error", [requests.exceptions.ReadTimeout("slow"), ValueError("bad"),
                                   requests.exceptions.HTTPError("API Error 400")])
def test_other_errors_are_not_retried(error):
    client = client_with([error])
    with pytest.raises(type(error)):
        upload_workout_safely(client, PAYLOAD, sleep=lambda s: None, now=NOW)
    client.get_workouts.assert_not_called()


def test_failed_lookup_raises_original_error_without_retry():
    client = client_with([DROP])
    client.get_workouts.side_effect = RuntimeError("listing down")
    with pytest.raises(requests.exceptions.ConnectionError):
        upload_workout_safely(client, PAYLOAD, sleep=lambda s: None, now=NOW)
    assert client.upload_workout.call_count == 1


def test_recent_match_accepts_local_time_and_ignores_other_names():
    listing = [{"workoutId": 5, "workoutName": "Outro", "createdDate": "2026-12-28T16:59:00.0"},
               {"workoutId": 6, "workoutName": "Treino", "createdDate": "2026-12-28T16:55:00.0"},
               {"workoutId": 7, "workoutName": "Treino", "createdDate": None}]
    client = client_with([], listing)
    assert [w["workoutId"] for w in find_recent_workout(client, "Treino", NOW)] == [6]


