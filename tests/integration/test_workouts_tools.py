"""
Integration tests for workouts module MCP tools

Tests workout tools using FastMCP integration with mocked Garmin API responses.
"""
import pytest
import json
from unittest.mock import Mock, call

import garminconnect
import requests
from mcp.server.fastmcp import FastMCP

from garmin_mcp import workouts
from garmin_mcp.workouts import (
    _fix_repeat_group_step,
    _normalize_workout_steps,
    _validate_date,
)
from tests.fixtures.garmin_responses import (
    MOCK_WORKOUTS,
    MOCK_WORKOUT_DETAILS,
    MOCK_SWIM_WORKOUT_DETAILS,
)


@pytest.fixture
def app_with_workouts(mock_garmin_client):
    """Create FastMCP app with workouts tools registered"""
    # Default: pre-check used by schedule_* tools sees no existing schedule
    # so the POST path runs as before. Individual tests override this.
    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {"workoutScheduleSummariesScalar": []}
    }
    workouts.configure(mock_garmin_client)
    app = FastMCP("Test Workouts")
    app = workouts.register_tools(app)
    return app


def _running_workout_with_steps(steps, name="Validation Workout"):
    return {
        "workoutName": name,
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": steps,
        }],
    }


def _timed_interval_step(target_type):
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": 300,
        "targetType": target_type,
        "targetValueOne": 143,
        "targetValueTwo": 157,
    }


def _distance_pace_step_with_nested_bounds():
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
        "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"},
        "endConditionValue": 400,
        "targetType": {
            "workoutTargetTypeId": 6,
            "workoutTargetTypeKey": "pace.zone",
            "targetValueOne": 2.0833333,
            "targetValueTwo": 1.9607843,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["upload_workout", "upload_workouts", "schedule_workouts"])
@pytest.mark.parametrize("zone_value,include_null_zone", [(3, True), ("3", True), ("3", False)])
async def test_upload_repairs_null_hr_zone_and_numeric_strings(
    app_with_workouts, mock_garmin_client, tool_name, zone_value, include_null_zone
):
    """All upload paths treat an explicit null zone as missing."""
    step = _timed_interval_step({
        "workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"
    })
    step.update(targetValueOne=zone_value, targetValueTwo=None)
    if include_null_zone:
        step["zoneNumber"] = None
    payload = _running_workout_with_steps([step])
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}
    mock_garmin_client.client.post.return_value = Mock(status_code=200)
    arguments = {
        "upload_workout": {"workout_data": payload},
        "upload_workouts": {"workouts": [payload]},
        "schedule_workouts": {"schedules": [{
            "calendar_date": "2026-10-20", "workout_data": payload
        }]},
    }[tool_name]

    result = await app_with_workouts.call_tool(tool_name, arguments)

    data = json.loads(result[0][0].text)
    assert data.get("status", data.get("results", [{}])[0].get("status")) == "success"
    sent = mock_garmin_client.upload_workout.call_args.args[0]
    sent_step = sent["workoutSegments"][0]["workoutSteps"][0]
    assert sent_step["zoneNumber"] == 3
    assert "targetValueOne" not in sent_step
    assert "targetValueTwo" not in sent_step


@pytest.mark.asyncio
async def test_upload_backfills_explicit_null_repeat_count(app_with_workouts, mock_garmin_client):
    group = {
        "type": "RepeatGroupDTO", "numberOfIterations": None,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": 4, "workoutSteps": [],
    }
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}

    result = await app_with_workouts.call_tool(
        "upload_workout", {"workout_data": _running_workout_with_steps([group])}
    )

    assert json.loads(result[0][0].text)["status"] == "success"
    sent = mock_garmin_client.upload_workout.call_args.args[0]
    assert sent["workoutSegments"][0]["workoutSteps"][0]["numberOfIterations"] == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["upload_workout", "upload_workouts", "schedule_workouts"])
@pytest.mark.parametrize("end_condition", ["omit", None, {}])
async def test_upload_adds_iterations_end_condition_to_repeat_group(
    app_with_workouts, mock_garmin_client, tool_name, end_condition
):
    """A repeat group with only numberOfIterations gets the iterations endCondition."""
    group = {
        "type": "RepeatGroupDTO", "stepOrder": 1, "numberOfIterations": 5,
        "workoutSteps": [_timed_interval_step({
            "workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"
        })],
    }
    if end_condition != "omit":
        group["endCondition"] = end_condition
    payload = _running_workout_with_steps([group])
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}
    mock_garmin_client.client.post.return_value = Mock(status_code=200)
    arguments = {
        "upload_workout": {"workout_data": payload},
        "upload_workouts": {"workouts": [payload]},
        "schedule_workouts": {"schedules": [{
            "calendar_date": "2026-10-20", "workout_data": payload
        }]},
    }[tool_name]

    result = await app_with_workouts.call_tool(tool_name, arguments)

    data = json.loads(result[0][0].text)
    assert data.get("status", data.get("results", [{}])[0].get("status")) == "success"
    sent = mock_garmin_client.upload_workout.call_args.args[0]
    sent_group = sent["workoutSegments"][0]["workoutSteps"][0]
    assert sent_group["endCondition"] == {
        "conditionTypeId": 7, "conditionTypeKey": "iterations"
    }
    assert sent_group["endConditionValue"] == 5
    assert sent_group["numberOfIterations"] == 5


@pytest.mark.asyncio
async def test_upload_keeps_explicit_repeat_group_end_condition_value(
    app_with_workouts, mock_garmin_client
):
    """An existing endConditionValue on an iterations group is not overwritten."""
    group = {
        "type": "RepeatGroupDTO", "numberOfIterations": 3,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": 3, "workoutSteps": [],
    }
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}

    result = await app_with_workouts.call_tool(
        "upload_workout", {"workout_data": _running_workout_with_steps([group])}
    )

    assert json.loads(result[0][0].text)["status"] == "success"
    sent_group = mock_garmin_client.upload_workout.call_args.args[0][
        "workoutSegments"][0]["workoutSteps"][0]
    assert sent_group["endConditionValue"] == 3
    assert sent_group["numberOfIterations"] == 3


@pytest.mark.asyncio
async def test_upload_normalizes_string_condition_and_target_ids(app_with_workouts, mock_garmin_client):
    step = _timed_interval_step({
        "workoutTargetTypeId": "1", "workoutTargetTypeKey": "no.target"
    })
    step["endCondition"]["conditionTypeId"] = "2"
    mock_garmin_client.upload_workout.return_value = {"workoutId": 123}

    result = await app_with_workouts.call_tool(
        "upload_workout", {"workout_data": _running_workout_with_steps([step])}
    )

    assert json.loads(result[0][0].text)["status"] == "success"
    sent = mock_garmin_client.upload_workout.call_args.args[0]
    sent_step = sent["workoutSegments"][0]["workoutSteps"][0]
    assert sent_step["endCondition"]["conditionTypeId"] == 2
    assert sent_step["targetType"]["workoutTargetTypeId"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["segments", "steps", "nested_steps"])
async def test_upload_null_step_lists_have_a_field_error(app_with_workouts, mock_garmin_client, shape):
    payload = _running_workout_with_steps([])
    expected_path = "workoutSegments"
    if shape == "segments":
        payload["workoutSegments"] = None
    elif shape == "steps":
        payload["workoutSegments"][0]["workoutSteps"] = None
        expected_path += "[0].workoutSteps"
    else:
        payload["workoutSegments"][0]["workoutSteps"] = [{
            "type": "RepeatGroupDTO", "workoutSteps": None
        }]
        expected_path += "[0].workoutSteps[0].workoutSteps"

    result = await app_with_workouts.call_tool("upload_workout", {"workout_data": payload})

    assert f"{expected_path} must be a list" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_get_workouts_keeps_garmin_estimated_metrics(app_with_workouts, mock_garmin_client):
    mock_garmin_client.get_workouts.return_value = [{
        **MOCK_SWIM_WORKOUT_DETAILS, "estimatedDurationInSecs": 3600
    }]

    result = await app_with_workouts.call_tool("get_workouts", {})

    summary = json.loads(result[0][0].text)["workouts"][0]
    assert summary["estimated_duration_seconds"] == 3600
    assert summary["estimated_distance_meters"] == 3000.0


@pytest.mark.asyncio
@pytest.mark.parametrize("secondary", [False, True])
async def test_get_workout_pace_targets_include_mps_units(
    app_with_workouts, mock_garmin_client, secondary
):
    prefix = "secondary" if secondary else ""
    def target_field(name):
        return prefix + name[0].upper() + name[1:] if prefix else name
    step = {
        target_field("targetType"): {
            "workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"
        },
        target_field("targetValueOne"): 2.777,
        target_field("targetValueTwo"): 2.472,
        target_field("targetValueUnit"): None,
    }
    mock_garmin_client.get_workout_by_id.return_value = _running_workout_with_steps([step])

    result = await app_with_workouts.call_tool("get_workout_by_id", {"workout_id": 123})

    curated = json.loads(result[0][0].text)["segments"][0]["steps"][0]
    output_prefix = "secondary_" if secondary else ""
    assert curated[output_prefix + "target_value_unit"] == "meters_per_second"
    assert curated[output_prefix + "target_value_low"] == 2.777
    assert curated[output_prefix + "target_value_high"] == 2.472


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["schedule_workout", "schedule_workouts"])
@pytest.mark.parametrize("status_code", [201, 202, 204])
async def test_schedule_workout_accepts_all_success_statuses(
    app_with_workouts, mock_garmin_client, tool_name, status_code
):
    mock_garmin_client.client.post.return_value = Mock(status_code=status_code)
    schedule = {"workout_id": 123, "calendar_date": "2026-10-20"}
    arguments = schedule if tool_name == "schedule_workout" else {"schedules": [schedule]}

    result = await app_with_workouts.call_tool(tool_name, arguments)

    data = json.loads(result[0][0].text)
    assert data.get("status", data.get("results", [{}])[0].get("status")) == "success"
    mock_garmin_client.client.post.assert_called_once()


@pytest.mark.asyncio
async def test_get_workouts_tool(app_with_workouts, mock_garmin_client):
    """Test get_workouts tool returns all workouts"""
    # Setup mock
    mock_garmin_client.get_workouts.return_value = MOCK_WORKOUTS

    # Call tool
    result = await app_with_workouts.call_tool(
        "get_workouts",
        {}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_workouts.assert_called_once()


@pytest.mark.asyncio
async def test_get_workouts_pages_through_whole_library(app_with_workouts, mock_garmin_client):
    """get_workouts returns every workout, not just the library's first page of 100."""
    import json as json_module

    first_page = [{"workoutId": i, "workoutName": f"W{i}"} for i in range(100)]
    second_page = [{"workoutId": i, "workoutName": f"W{i}"} for i in range(100, 105)]
    mock_garmin_client.get_workouts.side_effect = [first_page, second_page]

    result = await app_with_workouts.call_tool("get_workouts", {})

    result_data = json_module.loads(result[0][0].text)
    assert result_data["count"] == 105
    assert result_data["workouts"][-1]["id"] == 104
    assert mock_garmin_client.get_workouts.call_args_list == [
        call(1, 100),
        call(101, 100),
    ]


@pytest.mark.asyncio
async def test_get_workouts_stops_when_garmin_repeats_a_page(
    app_with_workouts, mock_garmin_client
):
    """If Garmin ignores the offset, paging stops instead of looping forever."""
    import json as json_module

    page = [{"workoutId": i, "workoutName": f"W{i}"} for i in range(100)]
    mock_garmin_client.get_workouts.return_value = page

    result = await app_with_workouts.call_tool("get_workouts", {})

    result_data = json_module.loads(result[0][0].text)
    assert result_data["count"] == 100
    assert mock_garmin_client.get_workouts.call_count == 2


@pytest.mark.asyncio
async def test_get_workouts_handles_null_sport_type(app_with_workouts, mock_garmin_client):
    """An explicit null sportType on one workout must not fail the whole list."""
    import json as json_module

    mock_garmin_client.get_workouts.return_value = [
        {"workoutId": 1, "workoutName": "Easy Run", "sportType": {"sportTypeKey": "running"}},
        {"workoutId": 2, "workoutName": "Imported", "sportType": None},
    ]

    result = await app_with_workouts.call_tool("get_workouts", {})

    result_data = json_module.loads(result[0][0].text)
    assert result_data["count"] == 2
    assert result_data["workouts"][0]["sport"] == "running"
    assert result_data["workouts"][1]["name"] == "Imported"
    assert "sport" not in result_data["workouts"][1]


@pytest.mark.asyncio
async def test_get_workout_by_id_tool(app_with_workouts, mock_garmin_client):
    """Test get_workout_by_id tool returns specific workout with step details (numeric ID)"""
    import json as json_module

    # Setup mock
    mock_garmin_client.get_workout_by_id.return_value = MOCK_WORKOUT_DETAILS

    # Call tool with numeric ID (FastMCP passes numeric strings as int)
    workout_id = 123456
    result = await app_with_workouts.call_tool(
        "get_workout_by_id",
        {"workout_id": workout_id}
    )

    # Verify - tool converts to int for numeric IDs
    assert result is not None
    mock_garmin_client.get_workout_by_id.assert_called_once_with(123456)
    mock_garmin_client.connectapi.assert_not_called()

    # Parse the result and verify curation includes steps
    result_data = json_module.loads(result[0][0].text)
    assert result_data["id"] == 123456
    assert result_data["name"] == "5K Tempo Run"
    assert result_data["sport"] == "running"

    # Verify segments include steps
    assert "segments" in result_data
    segment = result_data["segments"][0]
    assert "steps" in segment
    assert segment["step_count"] == 3

    # Verify step details are curated correctly
    warmup_step = segment["steps"][0]
    assert warmup_step["type"] == "warmup"
    assert warmup_step["end_condition"] == "time"
    assert warmup_step["end_condition_value"] == 600.0

    # Verify interval step with target zone
    interval_step = segment["steps"][1]
    assert interval_step["type"] == "interval"
    assert interval_step["target_type"] == "pace.zone"
    assert interval_step["target_zone"] == 4


@pytest.mark.asyncio
async def test_get_workout_by_id_tool_keeps_target_units(app_with_workouts, mock_garmin_client):
    """Target units survive curation; without them a range in % FTP reads as watts"""
    import json as json_module

    # Shapes as Garmin Connect returns them for a workout uploaded with these targets
    power = {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone", "displayOrder": 2}
    cadence = {"workoutTargetTypeId": 3, "workoutTargetTypeKey": "cadence", "displayOrder": 3}
    percent = {"unitId": 253, "unitKey": "percent", "factor": 1.0}
    mock_garmin_client.get_workout_by_id.return_value = {
        "workoutId": 1,
        "workoutName": "Units",
        "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"},
        "poolLength": None,
        "poolLengthUnit": None,
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"},
            "workoutSteps": [
                {
                    "type": "ExecutableStepDTO",
                    "stepOrder": 1,
                    "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                    "targetType": power,
                    "targetValueOne": 76.0,
                    "targetValueTwo": 81.0,
                    "targetValueUnit": percent,
                    "secondaryTargetType": cadence,
                    "secondaryTargetValueOne": 85.0,
                    "secondaryTargetValueTwo": 95.0,
                    "secondaryTargetValueUnit": None,
                },
                {
                    "type": "ExecutableStepDTO",
                    "stepOrder": 2,
                    "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                    "targetType": cadence,
                    "targetValueOne": 85.0,
                    "targetValueTwo": 95.0,
                    "secondaryTargetType": power,
                    "secondaryTargetValueOne": 76.0,
                    "secondaryTargetValueTwo": 81.0,
                    "secondaryTargetValueUnit": percent,
                },
            ],
        }],
    }

    result = await app_with_workouts.call_tool("get_workout_by_id", {"workout_id": 1})

    result_data = json_module.loads(result[0][0].text)
    assert "pool_length" not in result_data
    power_first, cadence_first = result_data["segments"][0]["steps"]
    assert power_first["target_value_unit"] == "percent"
    assert "secondary_target_value_unit" not in power_first
    assert "target_value_unit" not in cadence_first
    assert cadence_first["secondary_target_value_unit"] == "percent"


@pytest.mark.asyncio
async def test_get_workout_by_id_tool_keeps_pool_length(app_with_workouts, mock_garmin_client):
    """Pool length is set on the workout, not the segment"""
    import json as json_module

    mock_garmin_client.get_workout_by_id.return_value = {
        "workoutId": 1,
        "workoutName": "Pool",
        "sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"},
        "poolLength": 50.0,
        "poolLengthUnit": {"unitId": 1, "unitKey": "meter", "factor": 100.0},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"},
            "poolLength": None,
            "poolLengthUnit": None,
            "workoutSteps": [],
        }],
    }

    result = await app_with_workouts.call_tool("get_workout_by_id", {"workout_id": 1})

    result_data = json_module.loads(result[0][0].text)
    assert result_data["pool_length"] == 50.0
    assert result_data["pool_length_unit"] == "meter"


@pytest.mark.asyncio
async def test_get_workout_by_id_tool_raw_returns_garmin_json(app_with_workouts, mock_garmin_client):
    """raw=True returns Garmin's workout JSON unchanged instead of the curated summary"""
    import json as json_module

    mock_garmin_client.get_workout_by_id.return_value = MOCK_WORKOUT_DETAILS

    result = await app_with_workouts.call_tool(
        "get_workout_by_id",
        {"workout_id": 123456, "raw": True}
    )

    assert json_module.loads(result[0][0].text) == MOCK_WORKOUT_DETAILS


@pytest.mark.asyncio
async def test_get_workout_by_id_handles_null_optional_sections(
    app_with_workouts, mock_garmin_client
):
    """Partial workout payloads may omit sport and step sections as null."""
    import copy
    import json as json_module

    workout_with_null_sections = copy.deepcopy(MOCK_WORKOUT_DETAILS)
    workout_with_null_sections["sportType"] = None
    workout_with_null_sections["workoutSegments"][0]["sportType"] = None
    workout_with_null_sections["workoutSegments"][0]["workoutSteps"] = None
    mock_garmin_client.get_workout_by_id.return_value = workout_with_null_sections

    result = await app_with_workouts.call_tool(
        "get_workout_by_id",
        {"workout_id": 123456},
    )

    data = json_module.loads(result[0][0].text)
    assert data["id"] == 123456
    assert data["segments"][0]["order"] == 1
    assert "sport" not in data["segments"][0]
    assert "steps" not in data["segments"][0]


@pytest.mark.asyncio
async def test_get_workout_by_id_tool_handles_swim_secondary_targets(
    app_with_workouts, mock_garmin_client
):
    """Test swim workouts with null primary targetType still expose secondary pace targets."""
    import json as json_module

    mock_garmin_client.get_workout_by_id.return_value = MOCK_SWIM_WORKOUT_DETAILS

    result = await app_with_workouts.call_tool(
        "get_workout_by_id",
        {"workout_id": 1528077786}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["id"] == 1528077786
    assert result_data["sport"] == "swimming"
    assert result_data["estimated_distance_meters"] == 3000.0

    segment = result_data["segments"][0]
    assert segment["step_count"] == 2

    warmup_step = segment["steps"][0]
    assert warmup_step["type"] == "warmup"
    assert warmup_step["secondary_target_type"] == "pace.zone"
    assert warmup_step["secondary_target_value_low"] == 0.45
    assert warmup_step["secondary_target_value_high"] == 0.6916667
    assert "target_type" not in warmup_step

    repeat_step = segment["steps"][1]
    assert repeat_step["type"] == "repeat"
    assert repeat_step["repeat_count"] == 2
    assert repeat_step["step_count"] == 2

    interval_step = repeat_step["steps"][0]
    assert interval_step["type"] == "interval"
    assert interval_step["secondary_target_type"] == "pace.zone"
    assert interval_step["secondary_target_value_low"] == 0.7751938
    assert interval_step["secondary_target_value_high"] == 0.8583333

    rest_step = repeat_step["steps"][1]
    assert rest_step["type"] == "rest"
    assert rest_step["end_condition"] == "fixed.rest"
    assert rest_step["end_condition_value"] == 60.0


@pytest.mark.asyncio
async def test_get_workout_by_id_tool_ignores_malformed_target_blocks(
    app_with_workouts, mock_garmin_client
):
    """Test malformed Garmin target blocks do not crash workout curation."""
    import json as json_module

    malformed_workout = {
        "workoutId": 123457,
        "workoutName": "Malformed Swim Workout",
        "sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"},
            "workoutSteps": [{
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"},
                "endConditionValue": 100.0,
                "targetType": "pace.zone",
                "secondaryTargetType": [],
            }]
        }],
    }
    mock_garmin_client.get_workout_by_id.return_value = malformed_workout

    result = await app_with_workouts.call_tool(
        "get_workout_by_id",
        {"workout_id": 123457}
    )

    result_data = json_module.loads(result[0][0].text)
    step = result_data["segments"][0]["steps"][0]
    assert step["type"] == "warmup"
    assert step["end_condition"] == "distance"
    assert step["end_condition_value"] == 100.0
    assert "target_type" not in step
    assert "secondary_target_type" not in step


@pytest.mark.asyncio
async def test_get_workout_by_uuid_tool(app_with_workouts, mock_garmin_client):
    """Test get_workout_by_id tool with UUID (training plan workout)"""
    import json as json_module

    # Setup mock for connectapi call (fbt-adaptive endpoint)
    mock_garmin_client.connectapi.return_value = {
        "workoutId": None,
        "workoutUuid": "d7a5491b-42a5-4d2d-ba38-4e414fc03caf",
        "workoutName": "Base",
        "description": "6:20/km",
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "estimatedDurationInSecs": 2160,
        "workoutPhrase": "AEROBIC_LOW_SHORTAGE_BASE",
        "trainingEffectLabel": "AEROBIC_BASE",
        "estimatedTrainingEffect": 2.3,
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": [{
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 2160.0,
                "targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"},
                "targetValueOne": 2.777,
                "targetValueTwo": 2.472
            }]
        }]
    }

    # Call tool with UUID (contains dashes)
    workout_uuid = "d7a5491b-42a5-4d2d-ba38-4e414fc03caf"
    result = await app_with_workouts.call_tool(
        "get_workout_by_id",
        {"workout_id": workout_uuid}
    )

    # Verify fbt-adaptive endpoint was called
    assert result is not None
    mock_garmin_client.connectapi.assert_called_once_with(
        f"workout-service/fbt-adaptive/{workout_uuid}"
    )
    mock_garmin_client.get_workout_by_id.assert_not_called()

    # Parse the result and verify training plan workout fields
    result_data = json_module.loads(result[0][0].text)
    assert result_data["uuid"] == workout_uuid
    assert result_data["name"] == "Base"
    assert result_data["sport"] == "running"
    assert result_data["workout_type"] == "AEROBIC_LOW_SHORTAGE_BASE"
    assert result_data["training_effect_label"] == "AEROBIC_BASE"
    assert result_data["estimated_training_effect"] == 2.3
    assert result_data["estimated_duration_seconds"] == 2160

    # Verify segments include steps
    assert "segments" in result_data
    segment = result_data["segments"][0]
    assert "steps" in segment
    assert segment["step_count"] == 1


@pytest.mark.asyncio
async def test_download_workout_tool(app_with_workouts, mock_garmin_client):
    """Test download_workout tool downloads workout data"""
    # Setup mock
    workout_data = {
        "workoutId": 123456,
        "workoutName": "5K Tempo Run",
        "data": "...workout file content..."
    }
    mock_garmin_client.download_workout.return_value = workout_data

    # Call tool
    workout_id = 123456
    result = await app_with_workouts.call_tool(
        "download_workout",
        {"workout_id": workout_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.download_workout.assert_called_once_with(workout_id)


@pytest.mark.asyncio
async def test_upload_workout_tool(app_with_workouts, mock_garmin_client):
    """Test upload_workout tool uploads new workout"""
    # Setup mock
    upload_response = {
        "workoutId": 123457,
        "workoutName": "New Workout"
    }
    mock_garmin_client.upload_workout.return_value = upload_response

    # Call tool - pass dict which is passed directly to API
    workout_data = {"workoutName": "New Workout", "sportType": {"sportTypeId": 1}}
    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    # Verify - dict is passed directly to the API
    assert result is not None
    mock_garmin_client.upload_workout.assert_called_once_with(workout_data)


@pytest.mark.asyncio
async def test_upload_workout_sport_type_ids_match_reference(app_with_workouts):
    """The sport type IDs upload_workout lists agree with the validated reference map."""
    import re
    from garmin_mcp.workout_templates import WORKOUT_STRUCTURE_REFERENCE

    tools = {tool.name: tool for tool in await app_with_workouts.list_tools()}
    description = tools["upload_workout"].description
    sport_line = description.split("Sport type IDs for workouts", 1)[1].splitlines()[1]
    pairs = re.findall(r"(\d+) = (\w+)", sport_line)

    assert ("12", "walking") in pairs
    reference = WORKOUT_STRUCTURE_REFERENCE["sportType_values"]
    for sport_type_id, sport_type_key in pairs:
        assert reference[sport_type_id]["sportTypeKey"] == sport_type_key


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["upload_workout", "upload_workouts", "schedule_workouts"])
async def test_workout_upload_tools_document_pace_units(app_with_workouts, tool_name):
    """Tools that accept raw target values say pace is in m/s, not min/km."""
    tools = {tool.name: tool for tool in await app_with_workouts.list_tools()}
    assert "3.333 m/s" in tools[tool_name].description


@pytest.mark.asyncio
async def test_upload_workout_passes_percent_ftp_range_through(app_with_workouts, mock_garmin_client):
    """A custom % FTP range reaches Garmin unchanged; without the unit it means watts"""
    import copy

    mock_garmin_client.upload_workout.return_value = {"workoutId": 1, "workoutName": "Sweet spot"}
    workout_data = {
        "workoutName": "Sweet spot",
        "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"},
            "workoutSteps": [{
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone"},
                "targetValueOne": 76.0,
                "targetValueTwo": 81.0,
                "targetValueUnit": {"unitKey": "percent"},
            }],
        }],
    }
    expected = copy.deepcopy(workout_data)

    await app_with_workouts.call_tool("upload_workout", {"workout_data": workout_data})

    mock_garmin_client.upload_workout.assert_called_once_with(expected)


@pytest.mark.asyncio
async def test_upload_workout_promotes_bounds_nested_inside_target_type(
    app_with_workouts, mock_garmin_client
):
    """Repair the exact payload shape that caused issue #210."""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210001,
        "workoutName": "Issue 210",
    }
    workout_data = _running_workout_with_steps(
        [_distance_pace_step_with_nested_bounds()],
        name="Issue 210",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"
    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]
    assert called_step["targetValueOne"] == 2.0833333
    assert called_step["targetValueTwo"] == 1.9607843
    assert "targetValueOne" not in called_step["targetType"]
    assert "targetValueTwo" not in called_step["targetType"]


@pytest.mark.asyncio
async def test_upload_workout_promotes_nested_bounds_inside_repeat_group(
    app_with_workouts, mock_garmin_client
):
    """Repair misplaced bounds recursively in the original nested shape."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210002,
        "workoutName": "Issue 210 Repeat",
    }
    workout_data = _running_workout_with_steps(
        [{
            "type": "RepeatGroupDTO",
            "stepOrder": 1,
            "numberOfIterations": 3,
            "endCondition": {
                "conditionTypeId": 7,
                "conditionTypeKey": "iterations",
            },
            "endConditionValue": 3,
            "workoutSteps": [_distance_pace_step_with_nested_bounds()],
        }],
        name="Issue 210 Repeat",
    )

    await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]["workoutSteps"][0]
    assert called_step["targetValueOne"] == 2.0833333
    assert called_step["targetValueTwo"] == 1.9607843
    assert set(called_step["targetType"]) == {
        "workoutTargetTypeId",
        "workoutTargetTypeKey",
    }


@pytest.mark.asyncio
async def test_upload_workout_rejects_conflicting_nested_and_step_bounds(
    app_with_workouts, mock_garmin_client
):
    """Do not guess when malformed and canonical fields disagree."""
    step = _distance_pace_step_with_nested_bounds()
    step["targetValueOne"] = 2.5
    workout_data = _running_workout_with_steps(
        [step],
        name="Conflicting Pace Bounds",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    message = result[0][0].text
    assert (
        "workoutSegments[0].workoutSteps[0].targetValueOne=2.5 conflicts with "
        "workoutSegments[0].workoutSteps[0].targetType.targetValueOne="
        "2.0833333"
    ) in message
    assert "keep only the step-level targetValueOne" in message
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_promotes_zone_nested_inside_target_type(
    app_with_workouts, mock_garmin_client
):
    """Garmin drops zoneNumber inside targetType, so move it to the step."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210005,
        "workoutName": "Nested HR Zone",
    }
    step = _distance_pace_step_with_nested_bounds()
    step["targetType"] = {
        "workoutTargetTypeId": 4,
        "workoutTargetTypeKey": "heart.rate.zone",
        "zoneNumber": 3,
    }
    workout_data = _running_workout_with_steps(
        [step],
        name="Nested HR Zone",
    )

    await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]
    assert called_step["zoneNumber"] == 3
    assert "zoneNumber" not in called_step["targetType"]


@pytest.mark.asyncio
async def test_upload_workout_promotes_nested_hr_zone_value_before_hr_fix(
    app_with_workouts, mock_garmin_client
):
    """Pin the order: move a mistaken HR value first, then convert it to a zone."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210006,
        "workoutName": "Nested HR Target Value",
    }
    step = _distance_pace_step_with_nested_bounds()
    step["targetType"] = {
        "workoutTargetTypeId": 4,
        "workoutTargetTypeKey": "heart.rate.zone",
        "targetValueOne": 3,
    }
    workout_data = _running_workout_with_steps(
        [step],
        name="Nested HR Target Value",
    )

    await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]
    assert called_step["zoneNumber"] == 3
    assert "targetValueOne" not in called_step
    assert "targetValueOne" not in called_step["targetType"]


@pytest.mark.asyncio
async def test_upload_workout_promotes_bounds_nested_inside_secondary_target_type(
    app_with_workouts, mock_garmin_client
):
    """Secondary target bounds have the same Garmin step-level shape."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210007,
        "workoutName": "Nested Secondary Pace",
    }
    step = _distance_pace_step_with_nested_bounds()
    step["targetType"] = None
    step["secondaryTargetType"] = {
        "workoutTargetTypeId": 6,
        "workoutTargetTypeKey": "pace.zone",
        "secondaryTargetValueOne": 0.45,
        "secondaryTargetValueTwo": 0.6916667,
    }
    workout_data = _running_workout_with_steps(
        [step],
        name="Nested Secondary Pace",
    )

    await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]
    assert called_step["secondaryTargetValueOne"] == 0.45
    assert called_step["secondaryTargetValueTwo"] == 0.6916667
    assert "secondaryTargetValueOne" not in called_step["secondaryTargetType"]
    assert "secondaryTargetValueTwo" not in called_step["secondaryTargetType"]


@pytest.mark.asyncio
async def test_upload_workout_rejects_zone_mixed_with_custom_range(
    app_with_workouts, mock_garmin_client
):
    """Do not guess whether a named zone or custom range should win."""
    step = _distance_pace_step_with_nested_bounds()
    step["zoneNumber"] = 3
    workout_data = _running_workout_with_steps(
        [step],
        name="Ambiguous Pace Target",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data},
    )

    message = result[0][0].text
    assert "mixes zoneNumber=3 with custom range fields" in message
    assert "use either a named zone or a custom range" in message
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_fixes_hr_zone_target(app_with_workouts, mock_garmin_client):
    """Test upload_workout converts targetValueOne to zoneNumber for HR zone targets"""
    import json as json_module

    upload_response = {"workoutId": 123458, "workoutName": "HR Zone Workout"}
    mock_garmin_client.upload_workout.return_value = upload_response

    # Simulate the common LLM mistake: using targetValueOne instead of zoneNumber
    workout_data = {
        "workoutName": "HR Zone Workout",
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": [{
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600,
                "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                "targetValueOne": 3,
            }]
        }]
    }

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    # Verify the data sent to Garmin API was fixed
    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    step = called_data["workoutSegments"][0]["workoutSteps"][0]
    assert step["zoneNumber"] == 3
    assert "targetValueOne" not in step
    assert "targetValueTwo" not in step

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"


@pytest.mark.asyncio
async def test_upload_workout_fixes_hr_zone_in_repeat_group(app_with_workouts, mock_garmin_client):
    """Test upload_workout fixes HR zone targets inside RepeatGroupDTO"""
    import json as json_module

    upload_response = {"workoutId": 123459, "workoutName": "Repeat HR Zone"}
    mock_garmin_client.upload_workout.return_value = upload_response

    workout_data = {
        "workoutName": "Repeat HR Zone",
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSteps": [{
                "type": "RepeatGroupDTO",
                "stepOrder": 1,
                "numberOfIterations": 2,
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 1,
                        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 600,
                        "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                        "targetValueOne": 3,
                        "targetValueTwo": 3,
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 2,
                        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 240,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                    }
                ]
            }]
        }]
    }

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    # Verify nested step was fixed
    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    interval_step = called_data["workoutSegments"][0]["workoutSteps"][0]["workoutSteps"][0]
    assert interval_step["zoneNumber"] == 3
    assert "targetValueOne" not in interval_step
    assert "targetValueTwo" not in interval_step

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"


@pytest.mark.asyncio
async def test_upload_workout_rejects_mismatched_end_condition_id(
    app_with_workouts, mock_garmin_client
):
    """Reject payloads Garmin would reinterpret using conditionTypeId."""
    workout_data = _running_workout_with_steps([{
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
        "endCondition": {"conditionTypeId": 4, "conditionTypeKey": "heart.rate"},
        "endConditionValue": 145.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }])

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert result is not None
    message = result[0][0].text
    assert "Error uploading workout" in message
    assert "conditionTypeKey 'heart.rate' requires conditionTypeId 6" in message
    assert "got 4 (calories)" in message
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_rejects_target_type_mismatch(app_with_workouts, mock_garmin_client):
    """Reject targetType IDs that Garmin would reinterpret as another target."""
    workout_data = _running_workout_with_steps(
        [_timed_interval_step({"workoutTargetTypeId": 6, "workoutTargetTypeKey": "heart.rate"})],
        name="Bad HR Target",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert "targetType mismatch" in result[0][0].text
    # ID 6 is valid for 'pace.zone' (running) and 'power.between' (cycling), not 'heart.rate'
    assert "workoutTargetTypeId 6 is one of" in result[0][0].text
    assert "not 'heart.rate'" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_accepts_heart_rate_end_condition_id(
    app_with_workouts, mock_garmin_client
):
    """Accept the canonical Garmin id/key pair for heart-rate end conditions."""
    workout_data = _running_workout_with_steps([{
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
        "endCondition": {"conditionTypeId": 6, "conditionTypeKey": "heart.rate"},
        "endConditionValue": 145.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }])
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 123460,
        "workoutName": "Validation Workout",
    }

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert result is not None
    mock_garmin_client.upload_workout.assert_called_once_with(workout_data)


@pytest.mark.asyncio
async def test_upload_workout_accepts_custom_hr_range(app_with_workouts, mock_garmin_client):
    """Custom HR bpm ranges use heart.rate.zone with targetValueOne/targetValueTwo."""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 123460,
        "workoutName": "Custom HR Range",
    }
    workout_data = _running_workout_with_steps(
        [_timed_interval_step({"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"})],
        name="Custom HR Range",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    step = called_data["workoutSegments"][0]["workoutSteps"][0]
    assert step["targetValueOne"] == 143
    assert step["targetValueTwo"] == 157
    assert "zoneNumber" not in step

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"


@pytest.mark.asyncio
async def test_upload_workout_rejects_nested_end_condition_mismatch(
    app_with_workouts, mock_garmin_client
):
    """Validate nested RepeatGroupDTO workout steps before upload."""
    workout_data = _running_workout_with_steps([{
        "type": "RepeatGroupDTO",
        "stepOrder": 1,
        "numberOfIterations": 2,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "workoutSteps": [{
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
            "endCondition": {"conditionTypeId": 4, "conditionTypeKey": "heart.rate"},
            "endConditionValue": 145.0,
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
        }],
    }])

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert result is not None
    message = result[0][0].text
    assert "workoutSegments[0].workoutSteps[0].workoutSteps[0]" in message
    assert "conditionTypeKey 'heart.rate' requires conditionTypeId 6" in message
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_rejects_nested_target_type_mismatch(app_with_workouts, mock_garmin_client):
    """Reject mismatched targetType blocks inside RepeatGroupDTO steps."""
    bad_step = _timed_interval_step({"workoutTargetTypeId": 6, "workoutTargetTypeKey": "heart.rate"})
    workout_data = _running_workout_with_steps(
        [{
            "type": "RepeatGroupDTO",
            "stepOrder": 1,
            "numberOfIterations": 2,
            "workoutSteps": [bad_step],
        }],
        name="Nested Bad HR Target",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert "workoutSegments[0].workoutSteps[0].workoutSteps[0].targetType mismatch" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_rejects_missing_end_condition_id(
    app_with_workouts, mock_garmin_client
):
    """Return a local validation error instead of Garmin's id=0 API error."""
    workout_data = _running_workout_with_steps([{
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
        "endCondition": {"conditionTypeKey": "heart.rate"},
        "endConditionValue": 145.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }])

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert result is not None
    message = result[0][0].text
    assert "conditionTypeKey 'heart.rate' requires conditionTypeId 6" in message
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_rejects_secondary_target_type_mismatch(app_with_workouts, mock_garmin_client):
    """Reject mismatched secondaryTargetType blocks before Garmin reinterprets them."""
    step = _timed_interval_step(None)
    step["secondaryTargetType"] = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "heart.rate"}
    step["secondaryTargetValueOne"] = 143
    step["secondaryTargetValueTwo"] = 157
    workout_data = _running_workout_with_steps(
        [step],
        name="Bad Secondary HR Target",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert "secondaryTargetType mismatch" in result[0][0].text
    # ID 6 is valid for 'pace.zone' (running) and 'power.between' (cycling), not 'heart.rate'
    assert "workoutTargetTypeId 6 is one of" in result[0][0].text
    assert "not 'heart.rate'" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_workout_accepts_secondary_target_type_with_null_primary(
    app_with_workouts, mock_garmin_client
):
    """Swim-style secondary targets may use targetType null."""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 123461,
        "workoutName": "Secondary Pace Target",
    }
    step = _timed_interval_step(None)
    step["secondaryTargetType"] = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"}
    step["secondaryTargetValueOne"] = 0.45
    step["secondaryTargetValueTwo"] = 0.6916667
    workout_data = _running_workout_with_steps([step], name="Secondary Pace Target")

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    called_step = called_data["workoutSegments"][0]["workoutSteps"][0]
    assert called_step["targetType"] is None
    assert called_step["secondaryTargetType"]["workoutTargetTypeKey"] == "pace.zone"

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"


@pytest.mark.asyncio
async def test_upload_workout_rejects_nested_secondary_target_type_mismatch(
    app_with_workouts, mock_garmin_client
):
    """Reject mismatched secondaryTargetType blocks inside RepeatGroupDTO steps."""
    bad_step = _timed_interval_step(None)
    bad_step["secondaryTargetType"] = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "heart.rate"}
    workout_data = _running_workout_with_steps(
        [{
            "type": "RepeatGroupDTO",
            "stepOrder": 1,
            "numberOfIterations": 2,
            "workoutSteps": [bad_step],
        }],
        name="Nested Bad Secondary HR Target",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert (
        "workoutSegments[0].workoutSteps[0].workoutSteps[0].secondaryTargetType mismatch"
        in result[0][0].text
    )
    mock_garmin_client.upload_workout.assert_not_called()


# ---------------------------------------------------------------------------
# Cycling power target tests (Issue #155)
# ---------------------------------------------------------------------------

def _cycling_workout_with_steps(steps, name="Cycling Validation Workout"):
    return {
        "workoutName": name,
        "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"},
            "workoutSteps": steps,
        }],
    }


@pytest.mark.asyncio
async def test_upload_cycling_workout_power_between_accepted(app_with_workouts, mock_garmin_client):
    """Cycling absolute watt range (power.between) uses workoutTargetTypeId 6.

    Fix for Issue #155: power.between must use ID 6, not ID 2.
    ID 6 is valid for both 'pace.zone' (running) and 'power.between' (cycling).
    """
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 200001,
        "workoutName": "Cycling Power Between Test",
    }
    workout_data = _cycling_workout_with_steps(
        [{
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
            "endConditionValue": 600.0,
            "targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "power.between"},
            "targetValueOne": 200,
            "targetValueTwo": 250,
        }],
        name="Cycling Power Between Test",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"
    assert result_data["workout_id"] == 200001

    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    step = called_data["workoutSegments"][0]["workoutSteps"][0]
    assert step["targetType"]["workoutTargetTypeId"] == 6
    assert step["targetType"]["workoutTargetTypeKey"] == "power.between"
    assert step["targetValueOne"] == 200
    assert step["targetValueTwo"] == 250


@pytest.mark.asyncio
async def test_upload_cycling_workout_power_zone_accepted(app_with_workouts, mock_garmin_client):
    """Cycling zone-based power (power.zone) uses workoutTargetTypeId 2 with zoneNumber."""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 200002,
        "workoutName": "Cycling Power Zone Test",
    }
    workout_data = _cycling_workout_with_steps(
        [{
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
            "endConditionValue": 1200.0,
            "targetType": {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone"},
            "zoneNumber": 3,
        }],
        name="Cycling Power Zone Test",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"

    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    step = called_data["workoutSegments"][0]["workoutSteps"][0]
    assert step["targetType"]["workoutTargetTypeId"] == 2
    assert step["targetType"]["workoutTargetTypeKey"] == "power.zone"
    assert step["zoneNumber"] == 3


@pytest.mark.asyncio
async def test_upload_cycling_workout_wrong_id_for_power_between_rejected(
    app_with_workouts, mock_garmin_client
):
    """Using workoutTargetTypeId 2 with key 'power.between' is the root cause of Issue #155.

    Garmin silently treats ID 2 as 'power.zone' regardless of the key string, so
    the stored workout comes back as target_type='power.zone' instead of 'power.between'.
    The validator catches this mismatch before upload.
    """
    workout_data = _cycling_workout_with_steps(
        [{
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
            "endConditionValue": 600.0,
            "targetType": {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.between"},
            "targetValueOne": 200,
            "targetValueTwo": 250,
        }],
        name="Bad Power Between",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert "targetType mismatch" in result[0][0].text
    # ID 2 maps to 'power.zone' only (single key) so the error names it directly
    assert "workoutTargetTypeId 2 is 'power.zone', not 'power.between'" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_cycling_workout_wrong_id_for_power_zone_rejected(
    app_with_workouts, mock_garmin_client
):
    """Using workoutTargetTypeId 6 with key 'power.zone' is a mismatch.

    ID 6 is valid for 'pace.zone' and 'power.between' only, not 'power.zone'.
    """
    workout_data = _cycling_workout_with_steps(
        [{
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
            "endConditionValue": 600.0,
            "targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "power.zone"},
            "zoneNumber": 3,
        }],
        name="Bad Power Zone",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    assert "targetType mismatch" in result[0][0].text
    # ID 6 has two valid keys (pace.zone, power.between) so the error lists both
    assert "workoutTargetTypeId 6 is one of" in result[0][0].text
    assert "not 'power.zone'" in result[0][0].text
    mock_garmin_client.upload_workout.assert_not_called()


@pytest.mark.asyncio
async def test_upload_cycling_workout_power_between_in_repeat_group(
    app_with_workouts, mock_garmin_client
):
    """power.between targets inside RepeatGroupDTO steps are accepted."""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 200003,
        "workoutName": "Cycling Intervals Power Between",
    }
    workout_data = _cycling_workout_with_steps(
        [
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            },
            {
                "type": "RepeatGroupDTO",
                "stepOrder": 2,
                "numberOfIterations": 4,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": 4.0,
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 1,
                        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 300.0,
                        "targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "power.between"},
                        "targetValueOne": 250,
                        "targetValueTwo": 300,
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 2,
                        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 120.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                    },
                ],
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 3,
                "stepType": {"stepTypeId": 2, "stepTypeKey": "cooldown"},
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            },
        ],
        name="Cycling Intervals Power Between",
    )

    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": workout_data}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"

    called_data = mock_garmin_client.upload_workout.call_args[0][0]
    interval_step = called_data["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
    assert interval_step["targetType"]["workoutTargetTypeId"] == 6
    assert interval_step["targetType"]["workoutTargetTypeKey"] == "power.between"
    assert interval_step["targetValueOne"] == 250
    assert interval_step["targetValueTwo"] == 300


@pytest.mark.asyncio
async def test_get_scheduled_workouts_tool(app_with_workouts, mock_garmin_client):
    """Test get_scheduled_workouts tool - uses GraphQL query"""
    import json as json_module

    # Setup mock for GraphQL query - matches actual API response structure
    graphql_response = {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "workoutUuid": "abc-123-def",
                    "workoutId": 123456,
                    "workoutName": "5K Tempo Run",
                    "workoutType": "running",
                    "scheduleDate": "2024-01-15",
                    "tpPlanName": "5K Training Plan",
                    "associatedActivityId": None,
                    "estimatedDurationInSecs": 1800,
                    "estimatedDistanceInMeters": 5000.0
                }
            ]
        }
    }
    mock_garmin_client.query_garmin_graphql.return_value = graphql_response

    # Call tool
    result = await app_with_workouts.call_tool(
        "get_scheduled_workouts",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify curation extracts correct fields
    result_data = json_module.loads(result[0][0].text)
    assert result_data["count"] == 1
    workout = result_data["scheduled_workouts"][0]
    assert workout["name"] == "5K Tempo Run"
    assert workout["sport"] == "running"
    assert workout["completed"] is False
    assert workout["training_plan"] == "5K Training Plan"
    assert workout["estimated_duration_seconds"] == 1800

    # Verify
    assert result is not None
    mock_garmin_client.query_garmin_graphql.assert_called_once()


@pytest.mark.asyncio
async def test_get_scheduled_workouts_preserves_manual_shape_and_adds_plan_ids(
    app_with_workouts,
    mock_garmin_client,
):
    """Shared curation enriches plan entries without changing manual entries."""
    import json as json_module

    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "scheduledWorkoutId": 1001,
                    "workoutUuid": None,
                    "workoutId": 2001,
                    "workoutName": "Manual Ride",
                    "workoutType": "cycling",
                    "scheduleDate": "2024-01-15",
                    "associatedActivityId": None,
                    "trainingPlanId": None,
                    "fbtAdaptivePlanId": None,
                    "tpType": None,
                },
                {
                    "scheduledWorkoutId": None,
                    "workoutUuid": "abc-123-def",
                    "workoutId": None,
                    "workoutName": "Coach Ride",
                    "workoutType": "cycling",
                    "scheduleDate": "2024-01-16",
                    "associatedActivityId": None,
                    "trainingPlanId": 3001,
                    "fbtAdaptivePlanId": 3001,
                    "tpType": None,
                },
            ]
        }
    }

    result = await app_with_workouts.call_tool(
        "get_scheduled_workouts",
        {"start_date": "2024-01-15", "end_date": "2024-01-16"},
    )

    scheduled = json_module.loads(result[0][0].text)["scheduled_workouts"]
    assert scheduled[0] == {
        "date": "2024-01-15",
        "scheduled_workout_id": 1001,
        "workout_id": 2001,
        "name": "Manual Ride",
        "sport": "cycling",
        "completed": False,
    }
    assert scheduled[1]["training_plan_id"] == 3001
    assert scheduled[1]["fbt_adaptive_plan_id"] == 3001
    assert "tp_type" not in scheduled[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name",
    ["get_garmin_coach_workouts", "get_training_plan_workouts"],
)
async def test_get_garmin_coach_workout_tools(
    app_with_workouts,
    mock_garmin_client,
    tool_name,
):
    """Both the explicit Coach tool and legacy training-plan tool use GraphQL."""
    import json as json_module

    # Setup mock for GraphQL query - matches actual API response structure
    graphql_response = {
        "data": {
            "trainingPlanScalar": {
                "trainingPlanWorkoutScheduleDTOS": [
                    {
                        "trainingPlanId": 12345,
                        "planName": "5K Training Plan",
                        "trainingPlanClassification": "FBT_ADAPTIVE",
                        "trainingPlanDetailsDTO": {
                            "athletePlanId": 12345,
                            "workoutsPerWeek": 4,
                            "remainingAtpWorkoutsForWeek": 2,
                            "trainingType": "RUNNING",
                            "registrationDate": "2024-01-01",
                            "planCompleted": False,
                            "athleteRace": {
                                "raceName": "City 5K",
                                "raceDay": "2024-03-10",
                            },
                        },
                        "workoutScheduleSummaries": [
                            {
                                "workoutUuid": "abc-123-def",
                                "workoutId": None,
                                "workoutName": "Base Run",
                                "workoutType": "running",
                                "scheduleDate": "2024-01-15",
                                "tpPlanName": "5K Training Plan",
                                "associatedActivityId": None,
                                "estimatedDurationInSecs": 1800,
                                "trainingPlanId": 12345,
                                "fbtAdaptivePlanId": 12345,
                                "tpType": None,
                            },
                            {
                                "workoutUuid": "xyz-456-ghi",
                                "workoutId": None,
                                "workoutName": "Strength",
                                "workoutType": "strength_training",
                                "scheduleDate": "2024-01-15",
                                "tpPlanName": "5K Training Plan",
                                "associatedActivityId": 987654,
                                "estimatedDurationInSecs": 1200,
                                "trainingPlanId": 12345,
                                "fbtAdaptivePlanId": 12345,
                                "tpType": None,
                            }
                        ]
                    }
                ]
            }
        }
    }
    mock_garmin_client.query_garmin_graphql.return_value = graphql_response

    # Call tool
    result = await app_with_workouts.call_tool(
        tool_name,
        {"calendar_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.query_garmin_graphql.assert_called_once()

    # Verify curation extracts correct fields
    result_data = json_module.loads(result[0][0].text)
    assert result_data["date"] == "2024-01-15"
    assert result_data["training_plans"] == ["5K Training Plan"]
    assert result_data["plans"] == [
        {
            "name": "5K Training Plan",
            "training_plan_id": 12345,
            "classification": "FBT_ADAPTIVE",
            "training_type": "RUNNING",
            "race_name": "City 5K",
            "race_day": "2024-03-10",
            "workouts_per_week": 4,
            "remaining_workouts_this_week": 2,
            "registration_date": "2024-01-01",
            "plan_completed": False,
        }
    ]
    assert result_data["count"] == 2

    # Verify workouts are curated correctly
    workouts = result_data["workouts"]
    assert workouts[0]["name"] == "Base Run"
    assert workouts[0]["sport"] == "running"
    assert workouts[0]["completed"] is False
    assert workouts[0]["training_plan_id"] == 12345
    assert workouts[0]["fbt_adaptive_plan_id"] == 12345
    assert "tp_type" not in workouts[0]

    # Supplemental strength remains owned by the adaptive running plan.
    assert workouts[1]["name"] == "Strength"
    assert workouts[1]["sport"] == "strength_training"
    assert workouts[1]["training_plan_id"] == 12345
    assert workouts[1]["fbt_adaptive_plan_id"] == 12345
    assert workouts[1]["completed"] is True
    assert workouts[1]["activity_id"] == 987654


@pytest.mark.asyncio
async def test_get_garmin_coach_workouts_stp_numeric_ids(
    app_with_workouts,
    mock_garmin_client,
):
    """Strength-plan entries preserve numeric IDs and their STP type."""
    import json as json_module

    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "trainingPlanScalar": {
                "trainingPlanWorkoutScheduleDTOS": [
                    {
                        "trainingPlanId": 67890,
                        "planName": "Push, Pull, Legs",
                        "trainingPlanClassification": "STP",
                        "trainingPlanDetailsDTO": {
                            "athletePlanId": 67890,
                            "trainingType": "STRENGTH",
                        },
                        "workoutScheduleSummaries": [
                            {
                                "scheduledWorkoutId": 111,
                                "workoutUuid": None,
                                "workoutId": 222,
                                "workoutName": "Leg Day",
                                "workoutType": "strength_training",
                                "scheduleDate": "2024-01-15",
                                "tpPlanName": "Push, Pull, Legs",
                                "associatedActivityId": None,
                                "trainingPlanId": 67890,
                                "fbtAdaptivePlanId": None,
                                "tpType": "STP",
                            }
                        ],
                    }
                ]
            }
        }
    }

    result = await app_with_workouts.call_tool(
        "get_garmin_coach_workouts",
        {"calendar_date": "2024-01-15"},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["training_plans"] == ["Push, Pull, Legs"]
    assert result_data["plans"] == [
        {
            "name": "Push, Pull, Legs",
            "training_plan_id": 67890,
            "classification": "STP",
            "training_type": "STRENGTH",
        }
    ]
    workout = result_data["workouts"][0]
    assert workout["workout_id"] == 222
    assert "workout_uuid" not in workout
    assert workout["training_plan_id"] == 67890
    assert workout["tp_type"] == "STP"
    assert "fbt_adaptive_plan_id" not in workout


@pytest.mark.asyncio
async def test_get_garmin_coach_workouts_includes_rest_days(
    app_with_workouts,
    mock_garmin_client,
):
    """Rest days remain counted even when Garmin omits name and sport."""
    import json as json_module

    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "trainingPlanScalar": {
                "trainingPlanWorkoutScheduleDTOS": [
                    {
                        "trainingPlanId": 12345,
                        "planName": "Adaptive Plan",
                        "trainingPlanClassification": "FBT_ADAPTIVE",
                        "trainingPlanDetailsDTO": {"trainingType": "CYCLING"},
                        "workoutScheduleSummaries": [
                            {
                                "workoutUuid": "rest-123",
                                "workoutId": None,
                                "workoutName": None,
                                "workoutType": None,
                                "scheduleDate": "2024-01-15",
                                "associatedActivityId": None,
                                "trainingPlanId": 12345,
                                "fbtAdaptivePlanId": 12345,
                                "tpType": None,
                                "isRestDay": True,
                            }
                        ],
                    }
                ]
            }
        }
    }

    result = await app_with_workouts.call_tool(
        "get_garmin_coach_workouts",
        {"calendar_date": "2024-01-15"},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["count"] == 1
    rest_day = result_data["workouts"][0]
    assert rest_day["workout_uuid"] == "rest-123"
    assert rest_day["is_rest_day"] is True
    assert rest_day["training_plan_id"] == 12345
    assert rest_day["fbt_adaptive_plan_id"] == 12345
    assert "name" not in rest_day
    assert "sport" not in rest_day


@pytest.mark.asyncio
async def test_get_garmin_coach_workouts_handles_malformed_plan_entries(
    app_with_workouts,
    mock_garmin_client,
):
    """Unexpected nullable/scalar plan entries do not break the whole result."""
    import json as json_module

    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "trainingPlanScalar": {
                "trainingPlanWorkoutScheduleDTOS": [
                    None,
                    {
                        "planName": "Adaptive Plan",
                        "trainingPlanDetailsDTO": [],
                        "workoutScheduleSummaries": [
                            None,
                            {
                                "workoutUuid": "abc-123",
                                "workoutName": "Base Run",
                                "workoutType": "running",
                                "scheduleDate": "2024-01-15",
                                "associatedActivityId": None,
                            },
                        ],
                    },
                ]
            }
        }
    }

    result = await app_with_workouts.call_tool(
        "get_garmin_coach_workouts",
        {"calendar_date": "2024-01-15"},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["training_plans"] == ["Adaptive Plan"]
    assert result_data["count"] == 1
    assert result_data["workouts"][0]["workout_uuid"] == "abc-123"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (None, "No training plan data found or error querying data."),
        (
            {"data": None},
            "No training plan data found or error querying data.",
        ),
        (
            {"data": {"trainingPlanScalar": None}},
            "No training plan workouts scheduled for 2024-01-15.",
        ),
        (
            {
                "data": {
                    "trainingPlanScalar": {
                        "trainingPlanWorkoutScheduleDTOS": [],
                    }
                }
            },
            "No training plan workouts scheduled for 2024-01-15.",
        ),
        (
            {
                "data": {
                    "trainingPlanScalar": {
                        "trainingPlanWorkoutScheduleDTOS": [None],
                    }
                }
            },
            "No training plan workouts scheduled for 2024-01-15.",
        ),
    ],
)
async def test_get_garmin_coach_workouts_handles_missing_plan_data(
    app_with_workouts,
    mock_garmin_client,
    response,
    expected,
):
    """Missing, null, empty, or wholly malformed plan data is handled."""
    mock_garmin_client.query_garmin_graphql.return_value = response

    result = await app_with_workouts.call_tool(
        "get_garmin_coach_workouts",
        {"calendar_date": "2024-01-15"},
    )

    assert result[0][0].text == expected


@pytest.mark.asyncio
async def test_get_garmin_coach_workouts_rejects_invalid_date(
    app_with_workouts,
    mock_garmin_client,
):
    """Invalid dates are rejected before a GraphQL request is made."""
    result = await app_with_workouts.call_tool(
        "get_garmin_coach_workouts",
        {"calendar_date": "2024-01-15-invalid"},
    )

    assert result[0][0].text == (
        "Error retrieving Garmin Coach workouts: Invalid calendar_date: "
        "expected YYYY-MM-DD"
    )
    mock_garmin_client.query_garmin_graphql.assert_not_called()


@pytest.mark.asyncio
async def test_get_training_plan_workouts_no_active_plan(
    app_with_workouts, mock_garmin_client
):
    """Test get_training_plan_workouts handles Garmin's null no-plan response"""
    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {"trainingPlanScalar": None}
    }

    result = await app_with_workouts.call_tool(
        "get_training_plan_workouts",
        {"calendar_date": "2024-01-15"},
    )

    assert result[0][0].text == "No training plan workouts scheduled for 2024-01-15."
    mock_garmin_client.query_garmin_graphql.assert_called_once()


@pytest.mark.asyncio
async def test_get_training_plan_workouts_null_schedule_summaries(
    app_with_workouts, mock_garmin_client
):
    """Test get_training_plan_workouts handles completed plans with null schedules"""
    import json as json_module

    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "trainingPlanScalar": {
                "trainingPlanWorkoutScheduleDTOS": [
                    {
                        "planName": "Completed Garmin Run Coach Plan",
                        "workoutScheduleSummaries": None,
                    }
                ]
            }
        }
    }

    result = await app_with_workouts.call_tool(
        "get_training_plan_workouts",
        {"calendar_date": "2024-01-15"},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["training_plans"] == ["Completed Garmin Run Coach Plan"]
    assert result_data["count"] == 0
    assert result_data["workouts"] == []


# Delete workout tests
@pytest.mark.asyncio
async def test_delete_workout_requires_confirmation(app_with_workouts, mock_garmin_client):
    """Test delete_workout returns a preview unless confirm=true"""
    import json as json_module

    mock_garmin_client.get_workout_by_id.return_value = {
        "workoutId": 123456,
        "workoutName": "Easy Run",
        "sportType": {"sportTypeKey": "running"},
    }

    result = await app_with_workouts.call_tool(
        "delete_workout",
        {"workout_id": 123456}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "needs_confirmation"
    assert result_data["workout"]["name"] == "Easy Run"
    mock_garmin_client.delete_workout.assert_not_called()


@pytest.mark.asyncio
async def test_delete_workout_success(app_with_workouts, mock_garmin_client):
    """Test delete_workout tool when the library call succeeds"""
    import json as json_module

    # The MCP tool now delegates to garmin_client.delete_workout(id)
    # (high-level method). Success is signalled by absence of exception.
    mock_garmin_client.delete_workout.return_value = {}
    mock_garmin_client.get_workout_by_id.return_value = {
        "workoutId": 123456,
        "workoutName": "Easy Run",
        "sportType": {"sportTypeKey": "running"},
    }

    workout_id = 123456
    result = await app_with_workouts.call_tool(
        "delete_workout",
        {"workout_id": workout_id, "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"
    assert result_data["workout_id"] == 123456
    assert "deleted successfully" in result_data["message"]
    mock_garmin_client.delete_workout.assert_called_once_with(workout_id)


@pytest.mark.asyncio
async def test_delete_workout_failure(app_with_workouts, mock_garmin_client):
    """Test delete_workout tool when the library raises (e.g. 404)"""
    import json as json_module

    mock_garmin_client.delete_workout.side_effect = Exception("API Error 404")
    mock_garmin_client.get_workout_by_id.return_value = {"workoutId": 999999}

    workout_id = 999999
    result = await app_with_workouts.call_tool(
        "delete_workout",
        {"workout_id": workout_id, "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    assert result_data["workout_id"] == 999999
    assert "404" in result_data["message"]


@pytest.mark.asyncio
async def test_delete_workout_exception(app_with_workouts, mock_garmin_client):
    """Test delete_workout tool with a network-level exception"""
    import json as json_module

    mock_garmin_client.delete_workout.side_effect = Exception("Network error")
    mock_garmin_client.get_workout_by_id.return_value = {"workoutId": 123456}

    result = await app_with_workouts.call_tool(
        "delete_workout",
        {"workout_id": 123456, "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    assert "Network error" in result_data["message"]


@pytest.mark.asyncio
async def test_delete_workout_handles_null_sport_type(app_with_workouts, mock_garmin_client):
    """A workout whose sportType is null can still be previewed and deleted."""
    import json as json_module

    mock_garmin_client.delete_workout.return_value = {}
    mock_garmin_client.get_workout_by_id.return_value = {
        "workoutId": 123456,
        "workoutName": "Imported",
        "sportType": None,
    }

    result = await app_with_workouts.call_tool(
        "delete_workout",
        {"workout_id": 123456, "confirm": True}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"
    assert result_data["workout"]["name"] == "Imported"
    mock_garmin_client.delete_workout.assert_called_once_with(123456)


# Error handling tests
@pytest.mark.asyncio
async def test_get_workouts_no_data(app_with_workouts, mock_garmin_client):
    """Test get_workouts tool when no workouts found"""
    # Setup mock to return None
    mock_garmin_client.get_workouts.return_value = None

    # Call tool
    result = await app_with_workouts.call_tool(
        "get_workouts",
        {}
    )

    # Verify error message is returned
    assert result is not None


@pytest.mark.asyncio
async def test_upload_workout_exception(app_with_workouts, mock_garmin_client):
    """Test upload_workout tool when upload fails"""
    # Setup mock to raise exception
    mock_garmin_client.upload_workout.side_effect = Exception("Upload failed")

    # Call tool with valid workout data
    result = await app_with_workouts.call_tool(
        "upload_workout",
        {"workout_data": {}}
    )

    # Verify error is handled gracefully
    assert result is not None


# delete_workouts tests
@pytest.mark.asyncio
async def test_delete_workouts_requires_confirmation(app_with_workouts, mock_garmin_client):
    """Test delete_workouts returns a preview unless confirm=true"""
    import json as json_module

    mock_garmin_client.get_workout_by_id.return_value = {
        "workoutId": 123456,
        "workoutName": "Easy Run",
        "sportType": {"sportTypeKey": "running"},
    }

    result = await app_with_workouts.call_tool(
        "delete_workouts",
        {"workout_ids": [123456]}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "needs_confirmation"
    assert result_data["total"] == 1
    assert result_data["workouts"][0]["name"] == "Easy Run"
    mock_garmin_client.delete_workout.assert_not_called()


@pytest.mark.asyncio
async def test_delete_workouts_single(app_with_workouts, mock_garmin_client):
    """Test delete_workouts with a single workout ID"""
    import json as json_module

    mock_garmin_client.delete_workout.return_value = {}
    mock_garmin_client.get_workout_by_id.return_value = {"workoutId": 123456}

    result = await app_with_workouts.call_tool(
        "delete_workouts",
        {"workout_ids": [123456], "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 0
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][0]["workout_id"] == 123456


@pytest.mark.asyncio
async def test_delete_workouts_multiple(app_with_workouts, mock_garmin_client):
    """Test delete_workouts with multiple workout IDs"""
    import json as json_module

    mock_garmin_client.delete_workout.return_value = {}
    mock_garmin_client.get_workout_by_id.side_effect = [
        {"workoutId": 111},
        {"workoutId": 222},
        {"workoutId": 333},
    ]

    result = await app_with_workouts.call_tool(
        "delete_workouts",
        {"workout_ids": [111, 222, 333], "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 3
    assert result_data["succeeded"] == 3
    assert result_data["failed"] == 0
    assert mock_garmin_client.delete_workout.call_count == 3


@pytest.mark.asyncio
async def test_delete_workouts_partial_failure(app_with_workouts, mock_garmin_client):
    """Test delete_workouts when some deletions fail"""
    import json as json_module

    mock_garmin_client.delete_workout.side_effect = [
        {},
        Exception("API Error 404"),
    ]
    mock_garmin_client.get_workout_by_id.side_effect = [
        {"workoutId": 111},
        {"workoutId": 999},
    ]

    result = await app_with_workouts.call_tool(
        "delete_workouts",
        {"workout_ids": [111, 999], "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "error"
    assert "404" in result_data["results"][1]["message"]


@pytest.mark.asyncio
async def test_delete_workouts_exception(app_with_workouts, mock_garmin_client):
    """Test delete_workouts when an exception is raised"""
    import json as json_module

    mock_garmin_client.delete_workout.side_effect = Exception("Network error")
    mock_garmin_client.get_workout_by_id.return_value = {"workoutId": 123456}

    result = await app_with_workouts.call_tool(
        "delete_workouts",
        {"workout_ids": [123456], "confirm": True}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "error"
    assert "Network error" in result_data["results"][0]["message"]


# upload_workouts tests
@pytest.mark.asyncio
async def test_upload_workouts_single(app_with_workouts, mock_garmin_client):
    """Test upload_workouts with a single workout"""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {"workoutId": 111, "workoutName": "Easy Run"}

    result = await app_with_workouts.call_tool(
        "upload_workouts",
        {"workouts": [{"workoutName": "Easy Run", "sportType": {"sportTypeId": 1, "sportTypeKey": "running"}}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 0
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][0]["workout_id"] == 111
    assert result_data["results"][0]["name"] == "Easy Run"
    mock_garmin_client.upload_workout.assert_called_once()


@pytest.mark.asyncio
async def test_upload_workouts_promotes_bounds_nested_inside_target_type(
    app_with_workouts, mock_garmin_client
):
    """Batch uploads use the same issue #210 repair as upload_workout."""
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210003,
        "workoutName": "Issue 210 Batch",
    }
    workout_data = _running_workout_with_steps(
        [_distance_pace_step_with_nested_bounds()],
        name="Issue 210 Batch",
    )

    await app_with_workouts.call_tool(
        "upload_workouts",
        {"workouts": [workout_data]},
    )

    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]
    assert called_step["targetValueOne"] == 2.0833333
    assert called_step["targetValueTwo"] == 1.9607843
    assert "targetValueOne" not in called_step["targetType"]
    assert "targetValueTwo" not in called_step["targetType"]


@pytest.mark.asyncio
async def test_upload_workouts_multiple(app_with_workouts, mock_garmin_client):
    """Test upload_workouts with multiple workouts"""
    import json as json_module

    mock_garmin_client.upload_workout.side_effect = [
        {"workoutId": 111, "workoutName": "Easy Run"},
        {"workoutId": 222, "workoutName": "Tempo Run"},
        {"workoutId": 333, "workoutName": "Long Run"},
    ]

    workouts = [
        {"workoutName": "Easy Run"},
        {"workoutName": "Tempo Run"},
        {"workoutName": "Long Run"},
    ]
    result = await app_with_workouts.call_tool("upload_workouts", {"workouts": workouts})

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 3
    assert result_data["succeeded"] == 3
    assert result_data["failed"] == 0
    assert mock_garmin_client.upload_workout.call_count == 3


@pytest.mark.asyncio
async def test_upload_workouts_partial_failure(app_with_workouts, mock_garmin_client):
    """Test upload_workouts when some uploads fail"""
    import json as json_module

    mock_garmin_client.upload_workout.side_effect = [
        {"workoutId": 111, "workoutName": "Easy Run"},
        Exception("API error"),
    ]

    workouts = [
        {"workoutName": "Easy Run"},
        {"workoutName": "Bad Workout"},
    ]
    result = await app_with_workouts.call_tool("upload_workouts", {"workouts": workouts})

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "error"
    assert "API error" in result_data["results"][1]["message"]
    assert result_data["results"][1]["name"] == "Bad Workout"


@pytest.mark.asyncio
async def test_upload_workouts_reports_end_condition_validation_error(
    app_with_workouts, mock_garmin_client
):
    """Batch uploads reject only the invalid workout and keep valid uploads."""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 111,
        "workoutName": "Valid HR Workout",
    }

    valid = _running_workout_with_steps([{
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
        "endCondition": {"conditionTypeId": 6, "conditionTypeKey": "heart.rate"},
        "endConditionValue": 145.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }], name="Valid HR Workout")
    invalid = _running_workout_with_steps([{
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
        "endCondition": {"conditionTypeId": 4, "conditionTypeKey": "heart.rate"},
        "endConditionValue": 145.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }], name="Invalid HR Workout")

    result = await app_with_workouts.call_tool(
        "upload_workouts",
        {"workouts": [valid, invalid]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "error"
    assert result_data["results"][1]["name"] == "Invalid HR Workout"
    assert "conditionTypeKey 'heart.rate' requires conditionTypeId 6" in result_data["results"][1]["message"]
    mock_garmin_client.upload_workout.assert_called_once_with(valid)


@pytest.mark.asyncio
async def test_upload_workouts_rejects_target_type_mismatch(app_with_workouts, mock_garmin_client):
    """Batch uploads reject malformed targetType blocks before calling Garmin."""
    import json as json_module

    good_workout = _running_workout_with_steps(
        [_timed_interval_step({"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"})],
        name="Good HR Range",
    )
    bad_workout = _running_workout_with_steps(
        [_timed_interval_step({"workoutTargetTypeId": 6, "workoutTargetTypeKey": "heart.rate"})],
        name="Bad HR Target",
    )
    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 111,
        "workoutName": "Good HR Range",
    }

    result = await app_with_workouts.call_tool(
        "upload_workouts",
        {"workouts": [good_workout, bad_workout]},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "error"
    assert "targetType mismatch" in result_data["results"][1]["message"]
    mock_garmin_client.upload_workout.assert_called_once_with(good_workout)


# schedule_workouts tests
@pytest.mark.asyncio
async def test_schedule_workouts_single(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts with a single workout"""
    import json as json_module
    from unittest.mock import MagicMock

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_garmin_client.client.post.return_value = mock_response

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456, "calendar_date": "2024-01-15"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 0
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][0]["workout_id"] == 123456
    assert result_data["results"][0]["scheduled_date"] == "2024-01-15"
    mock_garmin_client.client.post.assert_called_once_with(
        "connectapi", "workout-service/schedule/123456", json={"date": "2024-01-15"}
    )


@pytest.mark.asyncio
async def test_schedule_workouts_multiple(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts with multiple workouts"""
    import json as json_module
    from unittest.mock import MagicMock

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_garmin_client.client.post.return_value = mock_response

    schedules = [
        {"workout_id": 111, "calendar_date": "2024-01-15"},
        {"workout_id": 222, "calendar_date": "2024-01-17"},
        {"workout_id": 333, "calendar_date": "2024-01-19"},
    ]
    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": schedules}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 3
    assert result_data["succeeded"] == 3
    assert result_data["failed"] == 0
    assert mock_garmin_client.client.post.call_count == 3


@pytest.mark.asyncio
async def test_schedule_workouts_partial_failure(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts when some workouts fail"""
    import json as json_module
    from unittest.mock import MagicMock
    from garminconnect import GarminConnectConnectionError

    ok_response = MagicMock()
    ok_response.status_code = 200
    # garminconnect 0.3.2 raises for HTTP >= 400; it never returns a 404 Response.
    mock_garmin_client.client.post.side_effect = [
        ok_response, GarminConnectConnectionError("API Error 404 - Workout not found")
    ]

    schedules = [
        {"workout_id": 111, "calendar_date": "2024-01-15"},
        {"workout_id": 999, "calendar_date": "2024-01-17"},
    ]
    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": schedules}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "error"
    assert "API Error 404 - Workout not found" in result_data["results"][1]["message"]


@pytest.mark.asyncio
async def test_schedule_workouts_missing_fields(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts with missing required fields"""
    import json as json_module

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456}]}  # missing calendar_date
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "failed"
    assert "Missing required field" in result_data["results"][0]["message"]
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_rejects_invalid_date(app_with_workouts, mock_garmin_client):
    """A malformed calendar_date is rejected up front, without calling the API."""
    import json as json_module

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456, "calendar_date": "not-a-date"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "failed"
    assert "YYYY-MM-DD" in result_data["results"][0]["message"]
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_invalid_date_skips_inline_upload(
    app_with_workouts, mock_garmin_client
):
    """A bad date on an inline item is rejected before any upload is attempted."""
    import json as json_module

    inline_data = _running_workout_with_steps([_timed_interval_step(
        {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}
    )])
    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_data": inline_data, "calendar_date": "2024/02/01"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "failed"
    assert "YYYY-MM-DD" in result_data["results"][0]["message"]
    mock_garmin_client.upload_workout.assert_not_called()
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workout_rejects_invalid_date(app_with_workouts, mock_garmin_client):
    """The single-workout scheduler rejects a malformed date without an API call."""
    import json as json_module

    result = await app_with_workouts.call_tool(
        "schedule_workout",
        {"workout_id": 123456, "calendar_date": "01-15-2024"}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    assert result_data["workout_id"] == 123456
    assert "YYYY-MM-DD" in result_data["message"]
    mock_garmin_client.client.post.assert_not_called()
    mock_garmin_client.query_garmin_graphql.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_exception(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts when an exception is raised"""
    import json as json_module

    mock_garmin_client.client.post.side_effect = Exception("Network error")

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456, "calendar_date": "2024-01-15"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "error"
    assert "Network error" in result_data["results"][0]["message"]


@pytest.mark.asyncio
async def test_schedule_workouts_idempotent(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts is a no-op when workout is already scheduled

    The schedule endpoint on Garmin is NOT idempotent — a second POST creates
    a duplicate calendar entry. The MCP tool pre-checks via GraphQL and skips
    the POST when the same workout_id is already on that date.
    """
    import json as json_module

    # GraphQL pre-check returns an existing schedule for this workout/date
    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "workoutId": 123456,
                    "scheduleDate": "2024-01-15",
                    "workoutName": "Easy Run",
                }
            ]
        }
    }

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456, "calendar_date": "2024-01-15"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 0
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][0]["idempotent"] is True
    # Critically: the schedule POST must NOT be called
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_string_workout_id_is_idempotent(
    app_with_workouts, mock_garmin_client
):
    """A string workout_id still matches Garmin's int workoutId in the pre-check."""
    import json as json_module

    mock_garmin_client.query_garmin_graphql.return_value = {
        "data": {
            "workoutScheduleSummariesScalar": [
                {"workoutId": 123456, "scheduleDate": "2024-01-15"}
            ]
        }
    }

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": "123456", "calendar_date": "2024-01-15"}]}
    )

    result_data = json_module.loads(result[0][0].text)
    entry = result_data["results"][0]
    assert entry["status"] == "success"
    assert entry["idempotent"] is True
    assert entry["workout_id"] == 123456
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_non_string_date_keeps_earlier_results(
    app_with_workouts, mock_garmin_client
):
    """A non-string date fails its own item instead of aborting the batch."""
    import json as json_module
    from unittest.mock import MagicMock

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_garmin_client.client.post.return_value = mock_response

    schedules = [
        {"workout_id": 111, "calendar_date": "2024-01-15"},
        {"workout_id": 222, "calendar_date": 20240117},
    ]
    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": schedules}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "failed"
    assert "YYYY-MM-DD" in result_data["results"][1]["message"]
    mock_garmin_client.client.post.assert_called_once_with(
        "connectapi", "workout-service/schedule/111", json={"date": "2024-01-15"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("calendar_date", ["2024-02-30", "2024-13-01", "2024-01-15\n"])
async def test_schedule_workouts_rejects_nonexistent_or_padded_date(
    app_with_workouts, mock_garmin_client, calendar_date
):
    """Dates that only look like YYYY-MM-DD are rejected before any API call."""
    import json as json_module
    from unittest.mock import MagicMock

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_garmin_client.client.post.return_value = mock_response

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456, "calendar_date": calendar_date}]}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["results"][0]["status"] == "failed"
    assert "YYYY-MM-DD" in result_data["results"][0]["message"]
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_inline_upload(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts with inline workout_data uploads-and-schedules in one call"""
    import json as json_module
    from unittest.mock import MagicMock

    upload_result = {"workoutId": 999001, "workoutName": "Easy Run"}
    mock_garmin_client.upload_workout.return_value = upload_result

    schedule_response = MagicMock()
    schedule_response.status_code = 200
    mock_garmin_client.client.post.return_value = schedule_response

    inline_data = {"workoutName": "Easy Run", "sportType": {"sportTypeId": 1, "sportTypeKey": "running"}}
    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_data": inline_data, "calendar_date": "2024-02-01"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 0
    entry = result_data["results"][0]
    assert entry["status"] == "success"
    assert entry["workout_id"] == 999001
    assert entry["scheduled_date"] == "2024-02-01"
    assert entry["workout_name"] == "Easy Run"
    mock_garmin_client.upload_workout.assert_called_once_with(inline_data)
    mock_garmin_client.client.post.assert_called_once_with(
        "connectapi", "workout-service/schedule/999001", json={"date": "2024-02-01"}
    )


@pytest.mark.asyncio
async def test_schedule_workouts_inline_promotes_nested_target_bounds(
    app_with_workouts, mock_garmin_client
):
    """The issue #210 schedule_workouts path repairs bounds before upload."""
    from unittest.mock import MagicMock

    mock_garmin_client.upload_workout.return_value = {
        "workoutId": 210004,
        "workoutName": "Issue 210 Inline",
    }
    schedule_response = MagicMock()
    schedule_response.status_code = 200
    mock_garmin_client.client.post.return_value = schedule_response
    inline_data = _running_workout_with_steps(
        [_distance_pace_step_with_nested_bounds()],
        name="Issue 210 Inline",
    )

    await app_with_workouts.call_tool(
        "schedule_workouts",
        {
            "schedules": [{
                "workout_data": inline_data,
                "calendar_date": "2024-02-01",
            }]
        },
    )

    called_step = mock_garmin_client.upload_workout.call_args[0][0][
        "workoutSegments"
    ][0]["workoutSteps"][0]
    assert called_step["targetValueOne"] == 2.0833333
    assert called_step["targetValueTwo"] == 1.9607843
    assert "targetValueOne" not in called_step["targetType"]
    assert "targetValueTwo" not in called_step["targetType"]


@pytest.mark.asyncio
async def test_schedule_workouts_inline_upload_rejects_end_condition_mismatch(
    app_with_workouts, mock_garmin_client
):
    """Inline workout_data follows the same validation as upload_workout."""
    import json as json_module

    inline_data = _running_workout_with_steps([{
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
        "endCondition": {"conditionTypeId": 4, "conditionTypeKey": "heart.rate"},
        "endConditionValue": 145.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }], name="Invalid Inline HR Workout")

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_data": inline_data, "calendar_date": "2024-02-01"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "error"
    assert "conditionTypeKey 'heart.rate' requires conditionTypeId 6" in result_data["results"][0]["message"]
    mock_garmin_client.upload_workout.assert_not_called()
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_rejects_inline_target_type_mismatch(app_with_workouts, mock_garmin_client):
    """Inline workout_data uses the same targetType validation as upload_workout."""
    import json as json_module

    inline_data = _running_workout_with_steps(
        [_timed_interval_step({"workoutTargetTypeId": 6, "workoutTargetTypeKey": "heart.rate"})],
        name="Bad Inline HR Target",
    )

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_data": inline_data, "calendar_date": "2024-02-01"}]},
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "error"
    assert "targetType mismatch" in result_data["results"][0]["message"]
    mock_garmin_client.upload_workout.assert_not_called()
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_mixed_inline_and_id(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts mixing inline workout_data and existing workout_id"""
    import json as json_module
    from unittest.mock import MagicMock

    upload_result = {"workoutId": 999002, "workoutName": "Tempo Run"}
    mock_garmin_client.upload_workout.return_value = upload_result

    schedule_response = MagicMock()
    schedule_response.status_code = 200
    mock_garmin_client.client.post.return_value = schedule_response

    inline_data = {"workoutName": "Tempo Run", "sportType": {"sportTypeId": 1, "sportTypeKey": "running"}}
    schedules = [
        {"workout_id": 111, "calendar_date": "2024-02-05"},
        {"workout_data": inline_data, "calendar_date": "2024-02-07"},
    ]
    result = await app_with_workouts.call_tool("schedule_workouts", {"schedules": schedules})

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 2
    assert result_data["failed"] == 0
    assert result_data["results"][0]["workout_id"] == 111
    assert result_data["results"][1]["workout_id"] == 999002


@pytest.mark.asyncio
async def test_schedule_workouts_missing_both_id_and_data(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts fails when neither workout_id nor workout_data is provided"""
    import json as json_module

    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"calendar_date": "2024-02-01"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert "workout_id" in result_data["results"][0]["message"] or "workout_data" in result_data["results"][0]["message"]
    mock_garmin_client.client.post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_workouts_inline_upload_no_id_returned(app_with_workouts, mock_garmin_client):
    """Test schedule_workouts fails gracefully when upload returns no workout_id"""
    import json as json_module

    mock_garmin_client.upload_workout.return_value = {"workoutName": "Bad Response"}

    inline_data = {"workoutName": "Bad Response"}
    result = await app_with_workouts.call_tool(
        "schedule_workouts",
        {"schedules": [{"workout_data": inline_data, "calendar_date": "2024-02-01"}]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 1
    assert result_data["succeeded"] == 0
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "failed"
    mock_garmin_client.client.post.assert_not_called()


# ---------------------------------------------------------------------------
# Date validation helper tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["2024-02-30", "2024-13-01", "2024-01-15\n", "20240115", 20240115, None],
)
def test_validate_date_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="expected YYYY-MM-DD"):
        _validate_date(value, "calendar_date")


def test_validate_date_accepts_leap_day():
    assert _validate_date("2024-02-29", "calendar_date") == "2024-02-29"


# ---------------------------------------------------------------------------
# Target/repeat normalization helper tests
# ---------------------------------------------------------------------------


def test_nested_target_conflict_does_not_partially_mutate_step():
    step = _distance_pace_step_with_nested_bounds()
    step["targetValueOne"] = 2.5
    workout_data = _running_workout_with_steps([step])

    with pytest.raises(ValueError, match="targetValueOne=.*conflicts"):
        _normalize_workout_steps(workout_data)

    assert step["targetValueOne"] == 2.5
    assert "targetValueTwo" not in step
    assert step["targetType"]["targetValueOne"] == 2.0833333
    assert step["targetType"]["targetValueTwo"] == 1.9607843


def test_nested_target_conflict_does_not_mutate_earlier_workout_step():
    first_step = _distance_pace_step_with_nested_bounds()
    second_step = _distance_pace_step_with_nested_bounds()
    second_step["targetValueOne"] = 2.5
    workout_data = _running_workout_with_steps([first_step, second_step])

    with pytest.raises(ValueError, match="targetValueOne=.*conflicts"):
        _normalize_workout_steps(workout_data)

    assert "targetValueOne" not in first_step
    assert first_step["targetType"]["targetValueOne"] == 2.0833333
    assert first_step["targetType"]["targetValueTwo"] == 1.9607843


def test_nested_target_fields_promote_single_bound_and_deduplicate_equal_value():
    step = {
        "targetValueOne": 2.0833333,
        "targetType": {
            "targetValueOne": 2.0833333,
            "targetValueTwo": 1.9607843,
        },
    }
    workout_data = _running_workout_with_steps([step])

    _normalize_workout_steps(workout_data)

    assert step["targetValueOne"] == 2.0833333
    assert step["targetValueTwo"] == 1.9607843
    assert step["targetType"] == {}


def test_nested_null_target_field_is_removed_without_injecting_step_null():
    step = {"targetType": {"targetValueOne": None}}
    workout_data = _running_workout_with_steps([step])

    _normalize_workout_steps(workout_data)

    assert step == {"targetType": {}}


def test_nested_value_replaces_explicit_step_null():
    step = {
        "targetValueOne": None,
        "targetType": {"targetValueOne": 2.0833333},
    }
    workout_data = _running_workout_with_steps([step])

    _normalize_workout_steps(workout_data)

    assert step["targetValueOne"] == 2.0833333
    assert step["targetType"] == {}


@pytest.mark.parametrize("target_type", [None, "pace.zone", []])
def test_nested_target_repair_ignores_missing_or_non_dict_target_type(
    target_type,
):
    step = {} if target_type is None else {"targetType": target_type}
    original = step.copy()
    workout_data = _running_workout_with_steps([step])

    _normalize_workout_steps(workout_data)

    assert step == original


def test_fix_repeat_group_adds_missing_condition_type_id():
    """Adds conditionTypeId:7 when conditionTypeKey is 'iterations' but id is absent."""
    step = {
        "type": "RepeatGroupDTO",
        "numberOfIterations": 5,
        "endCondition": {"conditionTypeKey": "iterations"},
        "endConditionValue": 5,
        "workoutSteps": [],
    }
    _fix_repeat_group_step(step)
    assert step["endCondition"]["conditionTypeId"] == 7
    assert step["endCondition"]["conditionTypeKey"] == "iterations"


def test_fix_repeat_group_leaves_existing_condition_type_id_unchanged():
    """Does not overwrite conditionTypeId when already present."""
    step = {
        "type": "RepeatGroupDTO",
        "numberOfIterations": 3,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": 3,
        "workoutSteps": [],
    }
    _fix_repeat_group_step(step)
    assert step["endCondition"]["conditionTypeId"] == 7


def test_fix_repeat_group_backfills_number_of_iterations_from_end_condition_value():
    """numberOfIterations is set from endConditionValue when missing."""
    step = {
        "type": "RepeatGroupDTO",
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": 4,
        "workoutSteps": [],
    }
    _fix_repeat_group_step(step)
    assert step["numberOfIterations"] == 4


def test_fix_repeat_group_adds_missing_end_condition_in_nested_group():
    """A nested repeat group without endCondition also gets the iterations one."""
    inner = {"type": "RepeatGroupDTO", "numberOfIterations": 2, "workoutSteps": []}
    outer = {
        "type": "RepeatGroupDTO",
        "numberOfIterations": 3,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": 3,
        "workoutSteps": [inner],
    }
    _fix_repeat_group_step(outer)
    assert inner["endCondition"] == {"conditionTypeId": 7, "conditionTypeKey": "iterations"}
    assert inner["endConditionValue"] == 2


def test_fix_repeat_group_leaves_non_iterations_end_condition_alone():
    """A repeat group with another explicit condition is left for validation."""
    step = {
        "type": "RepeatGroupDTO",
        "numberOfIterations": 2,
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "workoutSteps": [],
    }
    _fix_repeat_group_step(step)
    assert step["endCondition"] == {"conditionTypeId": 2, "conditionTypeKey": "time"}
    assert "endConditionValue" not in step


def test_fix_repeat_group_does_not_modify_non_repeat_steps():
    """Steps that are not RepeatGroupDTO are not modified."""
    step = {
        "type": "ExecutableStepDTO",
        "endCondition": {"conditionTypeKey": "time"},
        "endConditionValue": 300.0,
    }
    _fix_repeat_group_step(step)
    assert "conditionTypeId" not in step["endCondition"]


def test_fix_repeat_group_recurses_into_nested_repeat_groups():
    """Nested RepeatGroupDTOs inside another are also fixed."""
    inner = {
        "type": "RepeatGroupDTO",
        "numberOfIterations": 2,
        "endCondition": {"conditionTypeKey": "iterations"},
        "endConditionValue": 2,
        "workoutSteps": [],
    }
    outer = {
        "type": "RepeatGroupDTO",
        "numberOfIterations": 3,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": 3,
        "workoutSteps": [inner],
    }
    _fix_repeat_group_step(outer)
    assert inner["endCondition"]["conditionTypeId"] == 7


# unschedule_workout tests
@pytest.mark.asyncio
async def test_unschedule_workout_success(app_with_workouts, mock_garmin_client):
    """Test unschedule_workout tool when the library call succeeds"""
    import json as json_module

    # The SDK's unschedule_workout returns {} (a dict), not a Response;
    # success is signalled by the absence of an exception.
    mock_garmin_client.unschedule_workout.return_value = {}

    scheduled_workout_id = 1677275789
    result = await app_with_workouts.call_tool(
        "unschedule_workout",
        {"scheduled_workout_id": scheduled_workout_id}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"
    assert result_data["scheduled_workout_id"] == scheduled_workout_id
    assert "removed from calendar" in result_data["message"]
    mock_garmin_client.unschedule_workout.assert_called_once_with(scheduled_workout_id)


@pytest.mark.asyncio
async def test_unschedule_workout_error(app_with_workouts, mock_garmin_client):
    """Test unschedule_workout tool surfaces failures from the library"""
    import json as json_module

    mock_garmin_client.unschedule_workout.side_effect = Exception("Network error")

    result = await app_with_workouts.call_tool(
        "unschedule_workout",
        {"scheduled_workout_id": 999}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    assert result_data["scheduled_workout_id"] == 999
    assert "Network error" in result_data["message"]


# reschedule_workout tests
SCHEDULED_ENTRY = {
    "workoutScheduleId": 1677275789,
    "calendarDate": "2024-01-15",
    "workout": {
        "workoutId": 123456,
        "workoutName": "5K Tempo Run",
        "workoutSegments": [{"segmentOrder": 1}],
    },
    "ownerId": 80653452,
    "createdDate": "2024-01-10T08:00:00.0",
}


@pytest.mark.asyncio
async def test_reschedule_workout_success(app_with_workouts, mock_garmin_client):
    """The entry is PUT back with the new date and only the workout reference"""
    import json as json_module

    mock_garmin_client.get_scheduled_workout_by_id.return_value = SCHEDULED_ENTRY
    mock_garmin_client.client.put.return_value = Mock(status_code=200)

    result = await app_with_workouts.call_tool(
        "reschedule_workout",
        {"scheduled_workout_id": 1677275789, "calendar_date": "2024-01-17"}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "success"
    assert result_data["previous_date"] == "2024-01-15"
    assert result_data["scheduled_date"] == "2024-01-17"
    assert result_data["workout_id"] == 123456
    mock_garmin_client.get_scheduled_workout_by_id.assert_called_once_with(1677275789)
    args, kwargs = mock_garmin_client.client.put.call_args
    assert args == ("connectapi", "workout-service/schedule/1677275789")
    assert kwargs["json"] == {
        "workoutScheduleId": 1677275789,
        "calendarDate": "2024-01-17",
        "workout": {"workoutId": 123456},
        "ownerId": 80653452,
        "createdDate": "2024-01-10T08:00:00.0",
    }


@pytest.mark.asyncio
async def test_reschedule_workout_invalid_date(app_with_workouts, mock_garmin_client):
    """A malformed date is rejected before anything is read or sent"""
    import json as json_module

    result = await app_with_workouts.call_tool(
        "reschedule_workout",
        {"scheduled_workout_id": 1677275789, "calendar_date": "2024-02-30"}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    mock_garmin_client.get_scheduled_workout_by_id.assert_not_called()
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_reschedule_workout_not_found(app_with_workouts, mock_garmin_client):
    """Nothing is sent when the calendar entry doesn't exist"""
    import json as json_module

    mock_garmin_client.get_scheduled_workout_by_id.return_value = None

    result = await app_with_workouts.call_tool(
        "reschedule_workout",
        {"scheduled_workout_id": 999, "calendar_date": "2024-01-17"}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    assert "not found" in result_data["message"]
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_reschedule_workout_error(app_with_workouts, mock_garmin_client):
    """A failed PUT is reported, not raised"""
    import json as json_module

    mock_garmin_client.get_scheduled_workout_by_id.return_value = SCHEDULED_ENTRY
    mock_garmin_client.client.put.side_effect = Exception("API Error 400")

    result = await app_with_workouts.call_tool(
        "reschedule_workout",
        {"scheduled_workout_id": 1677275789, "calendar_date": "2024-01-17"}
    )

    result_data = json_module.loads(result[0][0].text)
    assert result_data["status"] == "failed"
    assert "400" in result_data["message"]


# unschedule_workouts (batch) tests
@pytest.mark.asyncio
async def test_unschedule_workouts_multiple(app_with_workouts, mock_garmin_client):
    """Test unschedule_workouts batch tool with multiple ids"""
    import json as json_module

    mock_garmin_client.unschedule_workout.return_value = {}

    result = await app_with_workouts.call_tool(
        "unschedule_workouts",
        {"scheduled_workout_ids": [111, 222, 333]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 3
    assert result_data["succeeded"] == 3
    assert result_data["failed"] == 0
    assert mock_garmin_client.unschedule_workout.call_count == 3


@pytest.mark.asyncio
async def test_unschedule_workouts_partial_failure(app_with_workouts, mock_garmin_client):
    """Test unschedule_workouts batch tool when some calls fail"""
    import json as json_module

    mock_garmin_client.unschedule_workout.side_effect = [
        {},
        Exception("API Error 404"),
    ]

    result = await app_with_workouts.call_tool(
        "unschedule_workouts",
        {"scheduled_workout_ids": [111, 999]}
    )

    assert result is not None
    result_data = json_module.loads(result[0][0].text)
    assert result_data["total"] == 2
    assert result_data["succeeded"] == 1
    assert result_data["failed"] == 1
    assert result_data["results"][0]["status"] == "success"
    assert result_data["results"][1]["status"] == "error"
    assert "404" in result_data["results"][1]["message"]


@pytest.mark.asyncio
async def test_get_scheduled_workouts_exposes_scheduled_id(app_with_workouts, mock_garmin_client):
    """get_scheduled_workouts surfaces the calendar-entry id for unscheduling"""
    import json as json_module

    graphql_response = {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "scheduledWorkoutId": 555,
                    "workoutUuid": None,
                    "workoutId": 123456,
                    "workoutName": "5K Tempo Run",
                    "workoutType": "running",
                    "scheduleDate": "2024-01-15",
                    "associatedActivityId": None,
                }
            ]
        }
    }
    mock_garmin_client.query_garmin_graphql.return_value = graphql_response

    result = await app_with_workouts.call_tool(
        "get_scheduled_workouts",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    result_data = json_module.loads(result[0][0].text)
    workout = result_data["scheduled_workouts"][0]
    assert workout["scheduled_workout_id"] == 555
    assert workout["workout_id"] == 123456


@pytest.mark.asyncio
@pytest.mark.parametrize("response, expected", [
    ({"errors": [{"message": "upstream timeout"}], "data": None}, "upstream timeout"),
    ({"errors": [{"message": "bad range"}]}, "bad range"),
    (
        {
            "errors": [{"message": "scalar failed"}],
            "data": {"workoutScheduleSummariesScalar": None},
        },
        "scalar failed",
    ),
    ({"data": None}, "without data"),
    (None, "unexpected GraphQL response"),
])
async def test_get_scheduled_workouts_reports_graphql_errors(
    app_with_workouts, mock_garmin_client, response, expected
):
    """A failed query must not read as an empty calendar."""
    mock_garmin_client.query_garmin_graphql.return_value = response

    result = await app_with_workouts.call_tool(
        "get_scheduled_workouts",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"},
    )

    text = result[0][0].text
    assert text.startswith("Error retrieving scheduled workouts:")
    assert expected in text


@pytest.mark.asyncio
async def test_get_scheduled_workouts_empty_list_is_not_an_error(
    app_with_workouts, mock_garmin_client
):
    result = await app_with_workouts.call_tool(
        "get_scheduled_workouts",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"},
    )
    assert result[0][0].text == (
        "No workouts scheduled between 2024-01-08 and 2024-01-15."
    )


@pytest.mark.asyncio
async def test_get_scheduled_workouts_keeps_rows_with_partial_error(
    app_with_workouts, mock_garmin_client
):
    mock_garmin_client.query_garmin_graphql.return_value = {
        "errors": [{"message": "partial failure"}],
        "data": {"workoutScheduleSummariesScalar": [
            {"workoutId": 123456, "scheduleDate": "2024-01-15"}
        ]},
    }

    result = await app_with_workouts.call_tool(
        "get_scheduled_workouts",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"},
    )

    data = json.loads(result[0][0].text)
    assert data["count"] == 1
    assert "partial failure" in data["warning"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, arguments", [
    ("schedule_workout", {"workout_id": 123456, "calendar_date": "2024-01-15"}),
    (
        "schedule_workouts",
        {"schedules": [{"workout_id": 123456, "calendar_date": "2024-01-15"}]},
    ),
])
async def test_schedule_tools_warn_when_duplicate_check_fails(
    app_with_workouts, mock_garmin_client, tool, arguments
):
    mock_garmin_client.query_garmin_graphql.return_value = {
        "errors": [{"message": "upstream timeout"}], "data": None
    }
    mock_garmin_client.client.post.return_value = Mock(
        status_code=200, json=Mock(return_value={"workoutScheduleId": 555})
    )

    result = await app_with_workouts.call_tool(tool, arguments)

    data = json.loads(result[0][0].text)
    entry = data["results"][0] if tool == "schedule_workouts" else data
    assert entry["status"] == "success"
    assert "upstream timeout" in entry["warning"]
    mock_garmin_client.client.post.assert_called_once()


# --- editing workouts and training plans ------------------------------------

PLAN = {
    "trainingPlanId": 48,
    "name": "5K",
    "trainingSubType": {"subTypeKey": "5k"},
    "trainingLevel": {"levelKey": "Beginner"},
    "durationInWeeks": 12,
    "startDate": "2027-08-02T00:00:00.0",
    "endDate": "2027-10-24T00:00:00.0",
}


async def _text(app, tool, args):
    return (await app.call_tool(tool, args))[0][0].text


@pytest.mark.asyncio
async def test_update_workout(app_with_workouts, mock_garmin_client):
    step = {
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": 60.0,
    }
    workout = _running_workout_with_steps([step], name="Edited")
    args = {"workout_id": 7, "workout_data": workout}
    assert json.loads(await _text(app_with_workouts, "update_workout", args))["name"] == "Edited"
    assert mock_garmin_client.update_workout.call_args.args[0] == 7


@pytest.mark.asyncio
async def test_update_workout_rejects_partial_data(app_with_workouts, mock_garmin_client):
    args = {"workout_id": 7, "workout_data": {"workoutName": "Only a name"}}
    assert "complete workout" in await _text(app_with_workouts, "update_workout", args)
    mock_garmin_client.update_workout.assert_not_called()


def _repeat_workout(iterations, value):
    step = {
        "type": "ExecutableStepDTO",
        "stepOrder": 2,
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": 60.0,
    }
    group = {
        "type": "RepeatGroupDTO",
        "stepOrder": 1,
        "numberOfIterations": iterations,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": value,
        "workoutSteps": [step],
    }
    return _running_workout_with_steps([group], name="Intervals")


@pytest.mark.asyncio
async def test_update_workout_rejects_another_workouts_data(app_with_workouts, mock_garmin_client):
    args = {"workout_id": 222, "workout_data": {**_repeat_workout(6, 6.0), "workoutId": 111}}
    result = json.loads(await _text(app_with_workouts, "update_workout", args))
    assert "workout_data is workout 111, not 222" in result["message"]
    assert result["write_committed"] is False
    mock_garmin_client.update_workout.assert_not_called()


@pytest.mark.asyncio
async def test_update_workout_rejects_conflicting_iterations(app_with_workouts, mock_garmin_client):
    args = {"workout_id": 7, "workout_data": _repeat_workout(6, 4.0)}
    result = json.loads(await _text(app_with_workouts, "update_workout", args))
    assert "numberOfIterations 6 but endConditionValue 4.0" in result["message"]
    mock_garmin_client.update_workout.assert_not_called()

    args = {"workout_id": 7, "workout_data": {**_repeat_workout(6, 6.0), "workoutId": 7}}
    result = json.loads(await _text(app_with_workouts, "update_workout", args))
    assert result["status"] == "success"


@pytest.mark.asyncio
async def test_copy_workout_rejects_a_blank_name(app_with_workouts, mock_garmin_client):
    args = {"workout_id": 7, "name": " "}
    result = json.loads(await _text(app_with_workouts, "copy_workout", args))
    assert result["write_committed"] is False
    mock_garmin_client.copy_workout.assert_not_called()


@pytest.mark.asyncio
async def test_copy_workout(app_with_workouts, mock_garmin_client):
    mock_garmin_client.copy_workout.return_value = {"workoutId": 8, "workoutName": "Copy"}
    args = {"workout_id": 7, "name": "Copy"}
    assert json.loads(await _text(app_with_workouts, "copy_workout", args))["workout_id"] == 8


@pytest.mark.asyncio
async def test_search_training_plans(app_with_workouts, mock_garmin_client):
    mock_garmin_client.search_training_plans.return_value = {"trainingPlanList": [PLAN]}
    data = json.loads(await _text(app_with_workouts, "search_training_plans", {"goal": "5k"}))
    assert data["plans"][0]["goal"] == "5k"
    mock_garmin_client.search_training_plans.assert_called_once_with(
        1, 100, categories="STATIC", types="Running", subTypes="5k"
    )


@pytest.mark.asyncio
async def test_search_training_plans_without_a_goal(app_with_workouts, mock_garmin_client):
    mock_garmin_client.search_training_plans.return_value = {"trainingPlanList": [PLAN] * 100}
    data = json.loads(await _text(app_with_workouts, "search_training_plans", {}))
    assert "Only the first 100 plans" in data["note"]
    mock_garmin_client.search_training_plans.assert_called_once_with(
        1, 100, categories="STATIC", types="Running"
    )


@pytest.fixture
def http(app_with_workouts):
    """A real garminconnect client whose HTTP session is mocked."""
    client = garminconnect.Garmin(retry_min_wait=0, retry_max_wait=0)
    client.client.di_token = "token"
    client.client._token_expires_soon = lambda: False
    client.client._api_session = Mock()
    workouts.configure(client)
    return client.client._api_session.request


@pytest.mark.asyncio
async def test_schedule_training_plan(app_with_workouts, http):
    http.return_value = Mock(status_code=200, json=lambda: PLAN)
    args = {"plan_id": 4, "start_date": "2027-08-02"}
    data = json.loads(await _text(app_with_workouts, "schedule_training_plan", args))
    assert data["plan"]["end_date"] == "2027-10-24"
    method, url = http.call_args.args
    assert method == "GET"
    assert url.endswith("/trainingplan-service/trainingplan/schedule/4")
    assert http.call_args.kwargs["params"] == {"startDate": "2027-08-02"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        {"side_effect": requests.exceptions.ReadTimeout("timed out")},
        {"side_effect": requests.exceptions.ConnectionError("connection dropped")},
        {"return_value": Mock(status_code=503, json=dict)},
    ],
)
async def test_schedule_training_plan_is_sent_once(app_with_workouts, http, failure):
    """Garmin schedules on a GET, which garminconnect would otherwise retry."""
    http.configure_mock(**failure)
    args = {"plan_id": 4, "start_date": "2027-08-02"}
    result = json.loads(await _text(app_with_workouts, "schedule_training_plan", args))
    assert http.call_count == 1
    assert result["write_committed"] == "unknown"
    assert "get_training_plans" in result["hint"]


@pytest.mark.asyncio
async def test_get_training_plans(app_with_workouts, mock_garmin_client):
    mock_garmin_client.get_training_plans.return_value = {"trainingPlanList": [PLAN]}
    data = json.loads(await _text(app_with_workouts, "get_training_plans", {}))
    assert data["plans"][0]["plan_id"] == 48
    mock_garmin_client.get_training_plans.assert_called_once_with(limit=50)


@pytest.mark.asyncio
async def test_delete_training_plan(app_with_workouts, mock_garmin_client):
    mock_garmin_client.get_training_plans.return_value = {"trainingPlanList": [PLAN]}
    preview = json.loads(await _text(app_with_workouts, "delete_training_plan", {"plan_id": 48}))
    assert preview["status"] == "needs_confirmation"
    missing = await _text(app_with_workouts, "delete_training_plan", {"plan_id": 4, "confirm": True})
    assert "No scheduled training plan" in missing
    mock_garmin_client.delete_training_plan.assert_not_called()

    await _text(app_with_workouts, "delete_training_plan", {"plan_id": 48, "confirm": True})
    mock_garmin_client.delete_training_plan.assert_called_once_with(48)


# Review on #572: unknown properties warn, null keys are filled, warnings are never dropped.

def _hr_zone_end_step(**end_condition_extra):
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": 1,
        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time", **end_condition_extra},
        "endConditionValue": 60.0,
    }


@pytest.mark.asyncio
async def test_upload_accepts_end_condition_zone_with_a_warning(app_with_workouts, mock_garmin_client):
    mock_garmin_client.upload_workout.return_value = {"workoutId": 1, "workoutName": "Z"}
    workout = _running_workout_with_steps([_hr_zone_end_step(endConditionZone={"zoneNumber": 2})])
    data = json.loads(await _text(app_with_workouts, "upload_workout", {"workout_data": workout}))
    sent = mock_garmin_client.upload_workout.call_args.args[0]
    assert sent["workoutSegments"][0]["workoutSteps"][0]["endCondition"]["endConditionZone"] == {"zoneNumber": 2}
    assert any("endConditionZone" in w for w in data["warnings"])


def test_null_keys_are_filled_and_unknown_ids_warn():
    step = {
        "type": "ExecutableStepDTO", "stepOrder": 1,
        "stepType": {"stepTypeId": 3, "stepTypeKey": None},
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": None},
        "endConditionValue": 60.0,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": None},
    }
    workout = _running_workout_with_steps([step])
    warnings = []
    _normalize_workout_steps(workout, warnings)
    assert step["stepType"]["stepTypeKey"] == "interval"
    assert step["endCondition"]["conditionTypeKey"] == "time"
    assert step["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert warnings == []

    odd = {"type": "ExecutableStepDTO", "stepOrder": 1, "stepType": {"stepTypeId": 99},
           "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"}, "endConditionValue": 60.0,
           "targetType": {"workoutTargetTypeId": 98}}
    warnings = []
    _normalize_workout_steps(_running_workout_with_steps([odd]), warnings)
    assert any("stepTypeId 99" in w for w in warnings)
    assert any("workoutTargetTypeId 98" in w for w in warnings)


@pytest.mark.asyncio
async def test_schedule_workouts_inline_data_keeps_warnings(app_with_workouts, mock_garmin_client):
    response = Mock(status_code=200)
    response.json.return_value = {}
    mock_garmin_client.client.post.return_value = response
    mock_garmin_client.upload_workout.return_value = {"workoutId": 5, "workoutName": "Z"}
    workout = _running_workout_with_steps([_hr_zone_end_step(endConditionZone={"zoneNumber": 2})])
    data = json.loads(await _text(app_with_workouts, "schedule_workouts",
                                  {"schedules": [{"workout_data": workout, "calendar_date": "2027-01-04"}]}))
    assert any("endConditionZone" in w for w in data["results"][0]["warnings"])


@pytest.mark.asyncio
async def test_update_workout_keeps_warnings(app_with_workouts, mock_garmin_client):
    workout = _running_workout_with_steps([_hr_zone_end_step(endConditionZone={"zoneNumber": 2})])
    data = json.loads(await _text(app_with_workouts, "update_workout", {"workout_id": 7, "workout_data": workout}))
    assert data["status"] == "success"
    assert any("endConditionZone" in w for w in data["warnings"])
