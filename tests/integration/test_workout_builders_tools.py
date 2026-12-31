"""
Integration tests for high-level workout builder tools (workout_builders.py).
"""
import json

import pytest
from garminconnect import GarminConnectConnectionError
from mcp.server.fastmcp import FastMCP
from unittest.mock import MagicMock

from garmin_mcp import exercise_catalog, workouts, workout_builders


@pytest.fixture
def app_with_builders(mock_garmin_client):
    """FastMCP app with workout_builders registered.

    Also configures `workouts` because workout_builders.schedule_week reuses
    the `_check_already_scheduled` helper defined there, which reads from the
    `garmin_client` module-level global in workouts.py. Both modules must
    point at the same mock for the helper to see the right state.
    """
    # Default: pre-check finds no existing schedules so the POST path runs.
    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {"workoutScheduleSummariesScalar": []}
    }
    workouts.configure(mock_garmin_client)
    workout_builders.configure(mock_garmin_client)
    app = FastMCP("Test Workout Builders")
    app = workout_builders.register_tools(app)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name,arguments,field", [
    ("create_run_workout", {"run_seconds": 0}, "run_seconds"),
    ("create_run_workout", {"run_seconds": -1}, "run_seconds"),
    ("create_run_workout", {"warmup_min": -1}, "warmup_min"),
    ("create_run_workout", {"cooldown_min": -1}, "cooldown_min"),
    ("create_run_interval_workout", {"warmup_min": -1}, "warmup_min"),
    ("create_run_interval_workout", {"cooldown_min": -1}, "cooldown_min"),
    ("create_walk_run_workout", {"run_seconds": 0}, "run_seconds"),
    ("create_walk_run_workout", {"walk_seconds": 0}, "walk_seconds"),
    ("create_walk_run_workout", {"repeats": 0}, "repeats"),
    ("create_walk_run_workout", {"warmup_min": -1}, "warmup_min"),
    ("create_walk_run_workout", {"cooldown_min": -1}, "cooldown_min"),
    ("create_z2_walk_workout", {"duration_min": 0}, "duration_min"),
    ("create_z2_walk_workout", {"duration_min": -1}, "duration_min"),
    ("create_strength_workout", {"exercises": [{"name": "Squat", "sets": 0}]}, "sets"),
    ("create_strength_workout", {"exercises": [{"name": "Squat", "sets": -1}]}, "sets"),
    ("create_strength_workout", {"exercises": [{"name": "Squat", "reps": 0}]}, "reps"),
    ("create_strength_workout", {"exercises": [{"name": "Squat", "reps": -1}]}, "reps"),
    ("create_strength_workout", {"exercises": [{"name": "Squat", "rest_seconds": -1}]}, "rest_seconds"),
])
async def test_builders_reject_invalid_counts_and_durations_before_upload(
    app_with_builders, mock_garmin_client, tool_name, arguments, field
):
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}
    defaults = {
        "create_run_workout": {"run_seconds": 300, "warmup_min": 5, "cooldown_min": 5},
        "create_run_interval_workout": {
            "repeats": 3, "rep_seconds": 60, "recovery_seconds": 60,
            "warmup_min": 5, "cooldown_min": 5,
        },
        "create_walk_run_workout": {
            "run_seconds": 60, "walk_seconds": 60, "repeats": 3,
            "warmup_min": 5, "cooldown_min": 5,
        },
        "create_z2_walk_workout": {"duration_min": 30, "hr_min": 110, "hr_max": 130},
        "create_strength_workout": {"exercises": [{"name": "Squat", "reps": 5}]},
    }

    result = await app_with_builders.call_tool(
        tool_name, {"name": "Invalid workout", **defaults[tool_name], **arguments}
    )

    assert "Error creating" in result[0][0].text
    assert field in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


def _flatten_steps(steps):
    """Steps in depth-first order, repeat groups before their children."""
    flat = []
    for step in steps:
        flat.append(step)
        flat.extend(_flatten_steps(step.get("workoutSteps", [])))
    return flat


_FRAMED_BUILDER_ARGS = [
    ("create_run_workout", {"run_seconds": 1800}),
    ("create_run_interval_workout", {"repeats": 3, "rep_seconds": 60, "recovery_seconds": 60}),
    ("create_walk_run_workout", {"run_seconds": 60, "walk_seconds": 60, "repeats": 3}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name,arguments", _FRAMED_BUILDER_ARGS)
@pytest.mark.parametrize("warmup_min,cooldown_min", [(0, 0), (0, 8), (10, 0)])
async def test_zero_warmup_or_cooldown_omits_that_step(
    app_with_builders, mock_garmin_client, tool_name, arguments, warmup_min, cooldown_min
):
    mock_garmin_client.upload_workout.return_value = {"workoutId": 1}
    await app_with_builders.call_tool(tool_name, {
        "name": "Easy", "warmup_min": warmup_min, "cooldown_min": cooldown_min, **arguments,
    })

    payload = mock_garmin_client.upload_workout.call_args[0][0]
    top = payload["workoutSegments"][0]["workoutSteps"]
    flat = _flatten_steps(top)
    keys = [s["stepType"]["stepTypeKey"] for s in top]

    assert not [s for s in flat if s.get("endConditionValue") == 0.0]
    assert ("warmup" in keys) == (warmup_min > 0)
    assert ("cooldown" in keys) == (cooldown_min > 0)
    if warmup_min:
        assert keys[0] == "warmup"
        assert top[0]["endConditionValue"] == float(warmup_min * 60)
    if cooldown_min:
        assert keys[-1] == "cooldown"
        assert top[-1]["endConditionValue"] == float(cooldown_min * 60)
    assert [s["stepOrder"] for s in flat] == list(range(1, len(flat) + 1))
    assert ("warmup" in payload["description"]) == (warmup_min > 0)
    assert ("cooldown" in payload["description"]) == (cooldown_min > 0)


def test_build_run_json_no_warmup_numbers_run_first():
    workout = workout_builders.build_run_json("x", 600, 0, 0)
    steps = workout["workoutSegments"][0]["workoutSteps"]

    assert len(steps) == 1
    assert steps[0]["stepType"]["stepTypeKey"] == "interval"
    assert steps[0]["stepOrder"] == 1
    assert workout["description"] == "10m run Z3"


def test_build_walk_run_json_no_warmup_renumbers_group_and_children():
    workout = workout_builders.build_walk_run_json("x", 60, 60, 3, 0, 5)
    steps = workout["workoutSegments"][0]["workoutSteps"]

    assert [s["stepType"]["stepTypeKey"] for s in steps] == ["repeat", "cooldown"]
    assert steps[0]["stepOrder"] == 1
    assert [c["stepOrder"] for c in steps[0]["workoutSteps"]] == [2, 3]
    assert steps[1]["stepOrder"] == 4
    assert workout["description"] == "3x(60s run / 60s walk) Z3 + 5m cooldown"


def test_build_run_interval_json_keeps_default_numbering_with_warmup():
    workout = workout_builders.build_run_interval_json("x", 4, 60, 0, 12, 8)
    steps = workout["workoutSegments"][0]["workoutSteps"]

    assert [s["stepOrder"] for s in _flatten_steps(steps)] == [1, 2, 3, 4]
    assert steps[-1]["stepType"]["stepTypeKey"] == "cooldown"
    assert workout["description"] == "12m warmup + 4x(1m Z4) + 8m cooldown"


@pytest.mark.asyncio
@pytest.mark.parametrize("bounds", [
    {"recovery_hr_min": 120}, {"recovery_hr_max": 140},
    {"recovery_hr_min": 140, "recovery_hr_max": 120},
    {"recovery_hr_min": 120, "recovery_hr_max": 140},
])
async def test_zero_recovery_rejects_unused_hr_bounds(app_with_builders, mock_garmin_client, bounds):
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}
    result = await app_with_builders.call_tool("create_run_interval_workout", {
        "name": "Strides", "repeats": 6, "rep_seconds": 20,
        "recovery_seconds": 0, "warmup_min": 10, "cooldown_min": 5, **bounds,
    })

    assert "Error creating run interval workout" in result[0][0].text
    assert "recovery_hr_" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("workout_id", [None, "abc", 0, -1])
async def test_schedule_week_invalid_id_names_field_and_continues(
    app_with_builders, mock_garmin_client, workout_id
):
    response = MagicMock(status_code=200)
    mock_garmin_client.client.post.return_value = response

    result = await app_with_builders.call_tool("schedule_week", {"week": [
        {"date": "2026-10-20", "workout_id": workout_id},
        {"date": "2026-10-21", "workout_id": 123},
    ]})

    entries = json.loads(result[0][0].text)["scheduled"]
    assert entries[0]["status"] == "failed"
    assert "workout_id" in entries[0]["message"]
    assert entries[1]["status"] == "scheduled"
    mock_garmin_client.client.post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [201, 202, 204])
async def test_schedule_week_accepts_success_statuses(app_with_builders, mock_garmin_client, status_code):
    response = MagicMock(status_code=status_code)
    response.json.return_value = {}
    mock_garmin_client.client.post.return_value = response

    result = await app_with_builders.call_tool("schedule_week", {
        "week": [{"date": "2026-10-20", "workout_id": 123}]
    })

    entry = json.loads(result[0][0].text)["scheduled"][0]
    assert entry["status"] == "scheduled"


@pytest.mark.asyncio
async def test_schedule_week_keeps_returned_calendar_entry_id(app_with_builders, mock_garmin_client):
    response = MagicMock(status_code=200)
    response.json.return_value = {"workoutScheduleId": 456, "workoutId": 123}
    mock_garmin_client.client.post.return_value = response

    result = await app_with_builders.call_tool("schedule_week", {
        "week": [{"date": "2026-10-20", "workout_id": 123}]
    })

    entry = json.loads(result[0][0].text)["scheduled"][0]
    assert entry["status"] == "scheduled"
    assert entry["scheduled_workout_id"] == 456


@pytest.mark.asyncio
async def test_schedule_week_empty_success_body_still_succeeds(app_with_builders, mock_garmin_client):
    response = MagicMock(status_code=200)
    response.json.side_effect = ValueError("No JSON body")
    mock_garmin_client.client.post.return_value = response

    result = await app_with_builders.call_tool("schedule_week", {
        "week": [{"date": "2026-10-20", "workout_id": 123}]
    })

    entry = json.loads(result[0][0].text)["scheduled"][0]
    assert entry["status"] == "scheduled"


@pytest.mark.asyncio
async def test_schedule_week_uses_client_post_not_garth(
    app_with_builders, mock_garmin_client
):
    """schedule_week must route through garmin_client.client.post

    Regression: garminconnect 0.3.2 removed the `.garth` attribute. The old
    code called `garmin_client.garth.post(...)` which raises AttributeError.
    This test pins the fix.
    """
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_garmin_client.client.post.return_value = mock_response

    result = await app_with_builders.call_tool(
        "schedule_week",
        {"week": [{"date": "2026-05-12", "workout_id": 1234567890}]},
    )

    assert result is not None
    payload = json.loads(result[0][0].text)
    assert payload["status"] == "complete"
    assert payload["scheduled"][0]["status"] == "scheduled"
    assert payload["scheduled"][0]["workout_id"] == 1234567890
    # Must call .client.post, never .garth.*
    mock_garmin_client.client.post.assert_called_once()


@pytest.mark.asyncio
async def test_schedule_week_is_idempotent(
    app_with_builders, mock_garmin_client
):
    """schedule_week skips the POST when the workout is already scheduled.

    Matches the idempotency behaviour of schedule_workout / schedule_workouts.
    """
    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "workoutId": 1234567890,
                    "scheduleDate": "2026-05-12",
                    "workoutName": "Easy Run",
                }
            ]
        }
    }

    result = await app_with_builders.call_tool(
        "schedule_week",
        {"week": [{"date": "2026-05-12", "workout_id": 1234567890}]},
    )

    assert result is not None
    payload = json.loads(result[0][0].text)
    assert payload["status"] == "complete"
    assert payload["scheduled"][0]["status"] == "already_scheduled"
    assert payload["scheduled"][0]["idempotent"] is True
    # Critically: no POST happened
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_week_partial_idempotency(
    app_with_builders, mock_garmin_client
):
    """Mixed week: some entries already scheduled, others new.

    Verifies the pre-check runs per-item, not once for the whole batch.
    """
    def graphql_side_effect(query):
        # Return existing schedule only for 2026-05-12
        if "2026-05-12" in query["query"]:
            return {
                "data": {
                    "workoutScheduleSummariesScalar": [
                        {
                            "workoutId": 111,
                            "scheduleDate": "2026-05-12",
                            "workoutName": "Easy Run",
                        }
                    ]
                }
            }
        return {"data": {"workoutScheduleSummariesScalar": []}}

    mock_garmin_client.query_garmin_graphql.side_effect = graphql_side_effect

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_garmin_client.client.post.return_value = mock_response

    result = await app_with_builders.call_tool(
        "schedule_week",
        {
            "week": [
                {"date": "2026-05-12", "workout_id": 111},  # already scheduled
                {"date": "2026-05-14", "workout_id": 222},  # new
            ]
        },
    )

    payload = json.loads(result[0][0].text)
    scheduled = payload["scheduled"]
    assert scheduled[0]["status"] == "already_scheduled"
    assert scheduled[1]["status"] == "scheduled"
    # Only the new one triggered the POST
    assert mock_garmin_client.client.post.call_count == 1


@pytest.mark.asyncio
async def test_schedule_week_keeps_results_when_an_item_fails(
    app_with_builders, mock_garmin_client
):
    """A failing item must not discard the items already scheduled around it.

    garminconnect 0.3.2 raises GarminConnectConnectionError for HTTP >= 400
    instead of returning the response, so a 404 arrives as an exception.
    """
    ok_response = MagicMock()
    ok_response.status_code = 200
    mock_garmin_client.client.post.side_effect = [
        ok_response,
        GarminConnectConnectionError("API Error 404 - workout not found"),
        ok_response,
    ]

    result = await app_with_builders.call_tool(
        "schedule_week",
        {
            "week": [
                {"date": "2026-05-12", "workout_id": 111},
                {"date": "2026-05-13", "workout_id": 222},
                {"date": "2026-05-14", "workout_id": 333},
            ]
        },
    )

    payload = json.loads(result[0][0].text)
    scheduled = payload["scheduled"]
    assert [s["status"] for s in scheduled] == ["scheduled", "error", "scheduled"]
    assert scheduled[1]["workout_id"] == 222
    assert "API Error 404" in scheduled[1]["message"]
    assert mock_garmin_client.client.post.call_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_date", ["10/14/2026", "2026-02-30"])
async def test_schedule_week_rejects_invalid_date(
    app_with_builders, mock_garmin_client, bad_date
):
    """An invalid date is reported for that item and never POSTed to Garmin."""
    ok_response = MagicMock()
    ok_response.status_code = 200
    mock_garmin_client.client.post.return_value = ok_response

    result = await app_with_builders.call_tool(
        "schedule_week",
        {"week": [{"date": bad_date, "workout_id": 111}]},
    )

    payload = json.loads(result[0][0].text)
    assert payload["scheduled"][0]["status"] == "failed"
    assert "YYYY-MM-DD" in payload["scheduled"][0]["message"]
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_week_missing_date_does_not_abort_batch(
    app_with_builders, mock_garmin_client
):
    """An entry without a date fails on its own; the rest of the week still runs."""
    ok_response = MagicMock()
    ok_response.status_code = 200
    mock_garmin_client.client.post.return_value = ok_response

    result = await app_with_builders.call_tool(
        "schedule_week",
        {
            "week": [
                {"workout_id": 111},
                {"date": "2026-05-14", "workout_id": 222},
            ]
        },
    )

    payload = json.loads(result[0][0].text)
    scheduled = payload["scheduled"]
    assert scheduled[0]["status"] == "failed"
    assert scheduled[1]["status"] == "scheduled"
    mock_garmin_client.client.post.assert_called_once_with(
        "connectapi", "workout-service/schedule/222", json={"date": "2026-05-14"}
    )


@pytest.mark.asyncio
async def test_create_run_workout_success(app_with_builders, mock_garmin_client):
    """create_run_workout uploads the workout and returns the workout_id."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 9876543210,
        "workoutName": "Step 8 - 30min continuous",
    }

    result = await app_with_builders.call_tool(
        "create_run_workout",
        {
            "name": "Step 8 - 30min continuous",
            "run_seconds": 1800,
            "warmup_min": 5,
            "cooldown_min": 5,
            "hr_zone": "Z3",
        },
    )

    assert result is not None
    payload = json.loads(result[0][0].text)
    assert payload["status"] == "success"
    assert payload["workout_id"] == 9876543210
    mock_garmin_client.upload_workout.assert_called_once()


@pytest.mark.asyncio
async def test_create_run_workout_custom_hr_range(app_with_builders, mock_garmin_client):
    """hr_min/hr_max on the tool call produce a custom bpm-range target, not a zoneNumber."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 1111111111,
        "workoutName": "Base run - 7/20",
    }

    result = await app_with_builders.call_tool(
        "create_run_workout",
        {
            "name": "Base run - 7/20",
            "run_seconds": 1440,
            "warmup_min": 5,
            "cooldown_min": 5,
            "hr_min": 136,
            "hr_max": 148,
        },
    )

    assert result is not None
    payload = json.loads(result[0][0].text)
    assert payload["status"] == "success"

    uploaded_json = mock_garmin_client.upload_workout.call_args[0][0]
    interval_step = uploaded_json["workoutSegments"][0]["workoutSteps"][1]
    assert interval_step["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone"
    assert interval_step["targetValueOne"] == 136.0
    assert interval_step["targetValueTwo"] == 148.0
    assert "zoneNumber" not in interval_step


@pytest.mark.asyncio
async def test_create_run_workout_exception(app_with_builders, mock_garmin_client):
    """create_run_workout returns an error string when the API raises an exception."""
    mock_garmin_client.upload_workout.side_effect = Exception("Upload failed")

    result = await app_with_builders.call_tool(
        "create_run_workout",
        {
            "name": "Step 8 - 30min continuous",
            "run_seconds": 1800,
            "warmup_min": 5,
            "cooldown_min": 5,
        },
    )

    assert result is not None
    assert "Error" in result[0][0].text
    assert "Upload failed" in result[0][0].text


@pytest.mark.asyncio
async def test_create_run_interval_workout_success(app_with_builders, mock_garmin_client):
    """create_run_interval_workout uploads the workout and returns the workout_id."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 2222222222,
        "workoutName": "Threshold 3x6min",
    }

    result = await app_with_builders.call_tool(
        "create_run_interval_workout",
        {
            "name": "Threshold 3x6min",
            "repeats": 3,
            "rep_seconds": 360,
            "recovery_seconds": 180,
            "warmup_min": 12,
            "cooldown_min": 8,
            "hr_min": 172,
            "hr_max": 180,
        },
    )

    assert result is not None
    payload = json.loads(result[0][0].text)
    assert payload["status"] == "success"
    assert payload["workout_id"] == 2222222222
    mock_garmin_client.upload_workout.assert_called_once()

    uploaded_json = mock_garmin_client.upload_workout.call_args[0][0]
    steps = uploaded_json["workoutSegments"][0]["workoutSteps"]
    assert steps[0]["stepType"]["stepTypeKey"] == "warmup"
    assert steps[1]["type"] == "RepeatGroupDTO"
    assert steps[1]["numberOfIterations"] == 3
    assert steps[2]["stepType"]["stepTypeKey"] == "cooldown"


@pytest.mark.asyncio
async def test_create_run_interval_workout_exception(app_with_builders, mock_garmin_client):
    """create_run_interval_workout returns an error string when the API raises an exception."""
    mock_garmin_client.upload_workout.side_effect = Exception("Upload failed")

    result = await app_with_builders.call_tool(
        "create_run_interval_workout",
        {
            "name": "Threshold 3x6min",
            "repeats": 3,
            "rep_seconds": 360,
            "recovery_seconds": 180,
            "warmup_min": 12,
            "cooldown_min": 8,
        },
    )

    assert result is not None
    assert "Error" in result[0][0].text
    assert "Upload failed" in result[0][0].text


@pytest.mark.asyncio
async def test_create_run_interval_workout_rejects_single_recovery_bound(
    app_with_builders, mock_garmin_client
):
    """A lone recovery_hr_min is an error, not silently dropped from the upload."""
    result = await app_with_builders.call_tool(
        "create_run_interval_workout",
        {
            "name": "Threshold 3x6min",
            "repeats": 3,
            "rep_seconds": 360,
            "recovery_seconds": 180,
            "warmup_min": 12,
            "cooldown_min": 8,
            "hr_min": 172,
            "hr_max": 180,
            "recovery_hr_min": 120,
        },
    )

    text = result[0][0].text
    assert "Error creating run interval workout" in text
    assert "recovery_hr_min and recovery_hr_max must both be provided together" in text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_create_strength_resolution_uploads_canonical_pair(
    app_with_builders, mock_garmin_client, monkeypatch
):
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", lambda exercises: {
        "status": "ready",
        "resolved_exercises": [{**exercises[0], "category": "CRUNCH", "exercise_name": "REVERSE_CRUNCH"}],
    })
    mock_garmin_client.upload_workout.return_value = {"workoutId": 42, "workoutName": "Core"}
    result = await app_with_builders.call_tool("create_strength_workout", {
        "name": "Core", "resolve_exercises": True,
        "exercises": [{"name": "Reverse Crunch", "sets": 3, "reps": 10}],
    })
    assert json.loads(result[0][0].text)["status"] == "success"
    repeat_group = mock_garmin_client.upload_workout.call_args.args[0]["workoutSegments"][0]["workoutSteps"][0]
    step = repeat_group["workoutSteps"][0]
    assert (step["category"], step["exerciseName"]) == ("CRUNCH", "REVERSE_CRUNCH")
    assert step["description"].startswith("Reverse Crunch:")


@pytest.mark.asyncio
async def test_create_strength_resolution_blocks_entire_upload(
    app_with_builders, mock_garmin_client, monkeypatch
):
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", lambda exercises: {
        "status": "needs_review", "resolved_exercises": [],
        "unresolved_items": [{"index": 0, "status": "ambiguous", "alternatives": []}],
    })
    result = await app_with_builders.call_tool("create_strength_workout", {
        "name": "Core", "resolve_exercises": True, "exercises": [{"name": "raise"}],
    })
    assert json.loads(result[0][0].text)["status"] == "needs_review"
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_create_strength_catalog_outage_uses_legacy_upload(
    app_with_builders, mock_garmin_client, monkeypatch
):
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", lambda exercises: {
        "status": "catalog_unavailable", "resolved_exercises": [],
    })
    mock_garmin_client.upload_workout.return_value = {"workoutId": 43, "workoutName": "Legacy"}
    result = await app_with_builders.call_tool("create_strength_workout", {
        "name": "Legacy", "resolve_exercises": True,
        "exercises": [{"name": "Custom movement", "sets": 1, "reps": 2}],
    })
    payload = json.loads(result[0][0].text)
    assert payload["status"] == "success" and "catalog unavailable" in payload["warning"].lower()
    mock_garmin_client.upload_workout.assert_called_once()


@pytest.mark.asyncio
async def test_create_strength_default_does_not_resolve(
    app_with_builders, mock_garmin_client, monkeypatch
):
    resolve = MagicMock(side_effect=AssertionError("catalog should not load"))
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", resolve)
    mock_garmin_client.upload_workout.return_value = {"workoutId": 44, "workoutName": "Legacy"}
    await app_with_builders.call_tool("create_strength_workout", {
        "name": "Legacy", "exercises": [{"name": "Custom", "sets": 1, "reps": 2}],
    })
    resolve.assert_not_called()
    mock_garmin_client.upload_workout.assert_called_once()


@pytest.mark.asyncio
async def test_schedule_week_warns_when_duplicate_check_fails(
    app_with_builders, mock_garmin_client
):
    mock_garmin_client.query_garmin_graphql.return_value = {
        "errors": [{"message": "upstream timeout"}], "data": None
    }
    mock_garmin_client.client.post.return_value = MagicMock(
        status_code=200, json=MagicMock(return_value={"workoutScheduleId": 555})
    )

    result = await app_with_builders.call_tool(
        "schedule_week", {"week": [{"date": "2024-01-15", "workout_id": 123456}]}
    )

    entry = json.loads(result[0][0].text)["scheduled"][0]
    assert entry["status"] == "scheduled"
    assert "upstream timeout" in entry["warning"]


_SESSION_BLOCKS = [
    {"rounds": 2, "rest_seconds": 45, "exercises": [
        {"name": "goblet squat", "reps": 10, "weight_kg": 12},
        {"exercise_name": "SIDE_PLANK", "category": "PLANK", "seconds": 30, "per_side": True},
    ]},
]


@pytest.mark.asyncio
async def test_create_strength_session_resolves_and_uploads(
    app_with_builders, mock_garmin_client, monkeypatch
):
    def resolve(queries):
        assert queries == [
            {"name": "goblet squat"},
            {"exercise_name": "SIDE_PLANK", "category": "PLANK"},
        ]
        return {"status": "ready", "items": [
            {"index": 0, "status": "matched",
             "resolved_exercise": {"category": "SQUAT", "exercise_name": "GOBLET_SQUAT"}},
            {"index": 1, "status": "exact",
             "resolved_exercise": {"category": "PLANK", "exercise_name": "SIDE_PLANK"}},
        ]}
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", resolve)
    mock_garmin_client.upload_workout.return_value = {"workoutId": 77, "workoutName": "Força"}

    result = await app_with_builders.call_tool("create_strength_session", {
        "name": "Força", "blocks": json.loads(json.dumps(_SESSION_BLOCKS)),
        "warmup_seconds": 300, "description": "Notas",
    })

    data = json.loads(result[0][0].text)
    assert data["status"] == "success" and data["workout_id"] == 77
    payload = mock_garmin_client.upload_workout.call_args.args[0]
    assert payload["description"] == "Notas"
    group = payload["workoutSegments"][0]["workoutSteps"][1]
    squat = group["workoutSteps"][0]
    assert (squat["category"], squat["exerciseName"]) == ("SQUAT", "GOBLET_SQUAT")
    assert squat["weightValue"] == 12.0
    assert group["workoutSteps"][1]["endConditionValue"] == 60.0
    # Review on #238: the result says what each step was resolved to.
    assert [(x["path"], x["category"], x["exercise_name"]) for x in data["exercises"]] == [
        ("blocks[0].exercises[0]", "SQUAT", "GOBLET_SQUAT"), ("blocks[0].exercises[1]", "PLANK", "SIDE_PLANK")]


@pytest.mark.asyncio
async def test_create_strength_session_as_text_step_skips_the_catalog(
    app_with_builders, mock_garmin_client, monkeypatch
):
    seen = []
    def resolve(queries):
        seen.append(queries)
        return {"status": "ready", "items": [
            {"index": 0, "status": "exact",
             "resolved_exercise": {"category": "PLANK", "exercise_name": "SIDE_PLANK"}}]}
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", resolve)
    mock_garmin_client.upload_workout.return_value = {"workoutId": 78, "workoutName": "F"}
    blocks = [{"exercises": [{"name": "bird dog", "reps": 10, "as_text": True},
                             {"exercise_name": "SIDE_PLANK", "category": "PLANK", "seconds": 30}]}]
    data = json.loads((await app_with_builders.call_tool(
        "create_strength_session", {"name": "F", "blocks": blocks}))[0][0].text)
    assert data["status"] == "success"
    assert seen == [[{"exercise_name": "SIDE_PLANK", "category": "PLANK"}]]
    text_step = mock_garmin_client.upload_workout.call_args.args[0]["workoutSegments"][0]["workoutSteps"][0]
    assert text_step["description"] == "Bird dog: 10 reps"
    assert "category" not in text_step and "exerciseName" not in text_step


@pytest.mark.asyncio
async def test_create_strength_session_needs_review_uploads_nothing(
    app_with_builders, mock_garmin_client, monkeypatch
):
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises", lambda q: {
        "status": "needs_review",
        "items": [],
        "unresolved_items": [{"index": 0, "status": "ambiguous", "confidence": 0.6,
                              "alternatives": [{"category": "SQUAT", "exercise_name": "GOBLET_SQUAT"}]}],
    })

    result = await app_with_builders.call_tool("create_strength_session", {
        "name": "Força", "blocks": json.loads(json.dumps(_SESSION_BLOCKS)),
    })

    data = json.loads(result[0][0].text)
    assert data["status"] == "needs_review"
    assert data["unresolved"][0]["path"] == "blocks[0].exercises[0]"
    assert data["unresolved"][0]["input"] == {"name": "goblet squat"}
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_create_strength_session_catalog_unavailable_warns(
    app_with_builders, mock_garmin_client, monkeypatch
):
    monkeypatch.setattr(exercise_catalog, "resolve_strength_exercises",
                        lambda q: {"status": "catalog_unavailable"})
    mock_garmin_client.upload_workout.return_value = {"workoutId": 78, "workoutName": "Força"}

    result = await app_with_builders.call_tool("create_strength_session", {
        "name": "Força", "blocks": json.loads(json.dumps(_SESSION_BLOCKS)),
    })

    data = json.loads(result[0][0].text)
    assert data["workout_id"] == 78 and "catalog unavailable" in data["warning"]


@pytest.mark.asyncio
async def test_create_strength_session_invalid_input(app_with_builders, mock_garmin_client):
    result = await app_with_builders.call_tool("create_strength_session", {
        "name": "Força", "resolve_exercises": False,
        "blocks": [{"exercises": [{"name": "x", "reps": 5, "seconds": 5}]}],
    })

    assert "Invalid strength session" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_create_strength_session_upload_error(app_with_builders, mock_garmin_client):
    mock_garmin_client.upload_workout.side_effect = Exception("API down")

    result = await app_with_builders.call_tool("create_strength_session", {
        "name": "Força", "resolve_exercises": False,
        "blocks": [{"exercises": [{"name": "x", "reps": 5}]}],
    })

    assert "Error creating strength session" in result[0][0].text
