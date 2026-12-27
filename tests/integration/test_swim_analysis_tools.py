import json
from unittest.mock import Mock
import pytest
from mcp.server.fastmcp import FastMCP
from garmin_mcp import workouts, workout_builders
from garmin_mcp.swimming import pool_template


async def invoke(app, name, args):
    result = await app.call_tool(name, args)
    return json.loads(result[0][0].text)


@pytest.mark.asyncio
async def test_create_and_lint():
    client = Mock()
    client.upload_workout.return_value = {"workoutId": 42, "workoutName": "Swim"}
    client.get_workout_by_id.return_value = pool_template()
    workouts.configure(client)
    workout_builders.configure(client)
    app = FastMCP("swimming")
    workouts.register_tools(app)
    workout_builders.register_tools(app)
    result = await invoke(app, "create_swim_workout", {"name": "Swim", "steps": pool_template()["workoutSegments"][0]["workoutSteps"], "css_seconds_per_100m": 120})
    assert result["workout_id"] == 42
    assert client.upload_workout.call_args.args[0]["poolLength"] == 25
    result = await invoke(app, "validate_workout_structure", {"workout_id": 42, "expected_distance_m": 1000})
    assert result["valid"]
    assert result["totals"]["total_distance_m"] == 1000
    client.get_workout_by_id.side_effect = RuntimeError("API unavailable")
    result = await invoke(app, "validate_workout_structure", {"workout_id": 42})
    assert not result["valid"]
    assert "API unavailable" in result["error"]


@pytest.mark.asyncio
async def test_create_swim_workout_description_targets_and_warnings():
    client = Mock()
    client.upload_workout.return_value = {"workoutId": 7, "workoutName": "W"}
    workout_builders.configure(client)
    app = FastMCP("swim-new")
    workout_builders.register_tools(app)
    steps = [
        {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
         "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"}, "endConditionValue": 100,
         "stroke": "free", "css_percent": 80},
        {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
         "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"}, "endConditionValue": 50,
         "strokeType": {"strokeTypeId": 42}},
    ]
    result = await invoke(app, "create_swim_workout", {"name": "W", "steps": steps, "css_seconds_per_100m": 100,
                                                       "description": "notes"})
    assert result["status"] == "success"
    assert any("strokeTypeId 42" in w for w in result["warnings"])
    payload = client.upload_workout.call_args.args[0]
    assert payload["description"] == "notes"
    first = payload["workoutSegments"][0]["workoutSteps"][0]
    assert first["targetValueOne"] == pytest.approx(0.8)
    assert first["strokeType"]["strokeTypeKey"] == "free"


@pytest.mark.asyncio
async def test_validate_allows_trailing_rest_and_checks_strokes():
    workout = pool_template()
    workout["workoutSegments"][0]["workoutSteps"][0]["strokeType"] = {"strokeTypeId": 6, "strokeTypeKey": "fly"}
    client = Mock()
    client.get_workout_by_id.return_value = workout
    workouts.configure(client)
    app = FastMCP("lint")
    workouts.register_tools(app)
    result = await invoke(app, "validate_workout_structure", {"workout_id": 1, "allow_trailing_rest": True})
    assert not result["valid"]
    assert "STROKETYPE_MISMATCH" in {i["code"] for i in result["issues"]}


@pytest.mark.asyncio
async def test_get_workout_types():
    client = Mock()
    client.get_workout_types.return_value = {"workoutStrokeTypes": [
        {"strokeTypeId": 4, "strokeTypeKey": "drill"}, {"strokeTypeId": 11, "strokeTypeKey": "new_stroke"}]}
    workouts.configure(client)
    app = FastMCP("types")
    workouts.register_tools(app)
    result = await invoke(app, "get_workout_types", {})
    assert result["types"]["workoutStrokeTypes"][0]["strokeTypeKey"] == "drill"
    diff = result["differences_from_bundled_map"]["workoutStrokeTypes"]
    assert diff["added"] == {"11": "new_stroke"}
    assert "6" in diff["removed"]  # the stub list leaves out the other strokes
    client.get_workout_types.side_effect = RuntimeError("boom")
    raw = await app.call_tool("get_workout_types", {})
    assert "Error retrieving workout types: boom" in raw[0][0].text


def test_pool_workout_stored_by_garmin_has_no_spurious_warnings():
    # Live 1806624577: segment poolLength null, workout poolLength 25.
    from garmin_mcp.workout_analysis import analyze_workout
    workout = pool_template()
    workout["workoutSegments"][0]["poolLength"] = None
    codes = {i["code"] for i in analyze_workout(workout)["issues"]}
    assert "SEGMENT_POOL_LENGTH" not in codes
