"""Ids and dates are checked before any request reaches Garmin.

Covers every tool that changes something and takes a string, plus the read-only
tools that place a string into a URL path they build themselves.
"""
import asyncio
import functools
import json
from unittest.mock import Mock

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from garmin_mcp import tool_annotations
from scripts.generate_dxt_tools import MODULES

DATE = "2026-01-15"
HEX_ID = "08b27145e29d41479e36d8d3788fcccf"
UUID = "d7a5491b-42a5-4d2d-ba38-4e414fc03caf"

FOOD = {"food_id": HEX_ID, "serving_id": "4132350"}
MEAL = {"meal_date": DATE, "meal_time": "12:00:00"}
MACROS = {"calories": 100, "carbs": 1, "protein": 1, "fat": 1}

# (tool, checked parameter, other arguments that make the call valid)
GUARDED = [
    ("add_hydration_data", "cdate", {"value_in_ml": 100, "timestamp": f"{DATE}T12:00:00"}),
    ("add_gear_to_activity", "gear_uuid", {"activity_id": 1}),
    ("remove_gear_from_activity", "gear_uuid", {"activity_id": 1}),
    ("create_manual_activity", "date", {"type_key": "yoga", "duration_minutes": 30}),
    ("delete_activity", "activity_id", {"confirm": True}),
    ("download_activity_file", "activity_id", {"output_dir": "unused"}),
    ("set_activity_name", "activity_id", {"activity_name": "Run"}),
    ("set_activity_type", "activity_id", {"type_key": "running"}),
    ("set_activity_description", "activity_id", {"description": "easy"}),
    ("set_activity_event_type", "activity_id", {"event_type": "race"}),
    ("set_perceived_effort", "activity_id", {"rpe": 5}),
    ("set_activity_feel", "activity_id", {"feel": 50}),
    ("set_pool_swim_length_count", "activity_id", {"active_lengths": 40}),
    ("set_activity_exercise_sets", "activity_id", {"sets": [{"category": "SQUAT"}]}),
    ("delete_blood_pressure", "date", {"version": 1, "confirm": True}),
    ("delete_blood_pressure", "date", {"confirm": False}),
    ("delete_custom_food", "food_id", {"confirm": True}),
    ("delete_custom_food", "food_id", {"confirm": False}),
    ("update_custom_food", "food_id", {"serving_id": "1", "food_name": "x", "calories": 1}),
    ("update_custom_food", "serving_id", {"food_id": HEX_ID, "food_name": "x", "calories": 1}),
    ("log_custom_food", "food_id", {**MEAL, "serving_id": "1"}),
    ("log_custom_food", "serving_id", {**MEAL, "food_id": HEX_ID}),
    ("log_custom_food", "meal_date", {**FOOD, "meal_time": "12:00:00"}),
    ("log_custom_food", "meal_time", {**FOOD, "meal_date": DATE}),
    ("log_food", "meal_date", {"meal_time": "12:00:00", "name": "x", **MACROS}),
    ("log_food", "meal_time", {"meal_date": DATE, "name": "x", **MACROS}),
    ("upsert_and_log", "meal_date", {"meal_time": "12:00:00", "food_name": "x", "calories": 1}),
    ("upsert_and_log", "meal_time", {"meal_date": DATE, "food_name": "x", "calories": 1}),
    ("delete_food_log", "log_id", {"meal_date": DATE, "confirm": True}),
    ("delete_food_log", "meal_date", {"log_id": HEX_ID, "confirm": True}),
    ("delete_food_log", "meal_date", {"log_id": HEX_ID, "confirm": False}),
    ("set_nutrition_daily_settings", "date", {"calorie_goal": 2000}),
    ("set_nutrition_daily_settings", "target_date", {"date": DATE, "calorie_goal": 2000}),
    ("delete_weigh_ins", "date", {"confirm": True}),
    ("delete_weigh_ins", "date", {"confirm": False}),
    ("request_reload", "date", {}),
    ("log_lifestyle_behavior", "behavior_id", {"date": DATE, "logged": True}),
    ("log_lifestyle_behavior", "date", {"behavior_id": 1, "logged": True}),
    ("clear_lifestyle_behavior_log", "behavior_id", {"date": DATE, "confirm": True}),
    ("clear_lifestyle_behavior_log", "date", {"behavior_id": 1, "confirm": True}),
    ("schedule_workout", "calendar_date", {"workout_id": 1}),
    ("reschedule_workout", "calendar_date", {"scheduled_workout_id": 1}),
    ("create_calendar_event", "date", {"name": "x", "sport": "running"}),
    ("create_calendar_note", "date", {"title": "x"}),
    ("update_calendar_note", "date", {"note_id": 1}),
    ("schedule_training_plan", "start_date", {"plan_id": 1}),
    # read-only, but the value becomes part of a URL path built here
    ("get_nutrition_daily_food_log", "date", {}),
    ("get_nutrition_daily_meals", "date", {}),
    ("get_nutrition_daily_settings", "date", {}),
    ("get_workout_by_id", "workout_id", {}),
]

# String parameters of writing tools that never become part of a URL: free text,
# names, units, body values and local file paths. Listed per tool, so a new
# parameter of the same name on another tool has to be classified again.
NOT_ADDRESSES = {
    # accepts a date or a timestamp, parsed locally and written into a FIT body
    ("add_body_composition", "date"),
    ("add_hydration_data", "timestamp"),
    ("add_weigh_in", "timestamp"),
    ("add_weigh_in", "unit_key"),
    ("add_weigh_in_with_timestamps", "date_timestamp"),
    ("add_weigh_in_with_timestamps", "gmt_timestamp"),
    ("add_weigh_in_with_timestamps", "unit_key"),
    ("create_calendar_event", "location"),
    ("create_calendar_event", "name"),
    ("create_calendar_event", "note"),
    ("create_calendar_event", "priority"),
    ("create_calendar_event", "sport"),
    ("create_calendar_event", "start_time"),
    ("create_calendar_event", "time_zone"),
    ("create_calendar_note", "text"),
    ("create_calendar_note", "title"),
    ("copy_workout", "name"),
    ("create_course_from_waypoints", "activity_type"),
    ("create_course_from_waypoints", "course_name"),
    ("create_course_from_waypoints", "description"),
    ("create_course_from_waypoints", "route_type"),
    ("create_custom_food", "brand_name"),
    ("create_custom_food", "food_name"),
    ("create_custom_food", "serving_unit"),
    ("create_manual_activity", "activity_name"),
    ("create_manual_activity", "start_time"),
    ("create_manual_activity", "time_zone"),
    ("create_manual_activity", "type_key"),
    ("create_round_trip_course", "activity_type"),
    ("create_round_trip_course", "course_name"),
    ("create_round_trip_course", "description"),
    ("create_round_trip_course", "direction"),
    ("create_round_trip_course", "route_type"),
    ("create_run_interval_workout", "hr_zone"),
    ("create_run_interval_workout", "name"),
    ("create_run_workout", "hr_zone"),
    ("create_run_workout", "name"),
    ("create_strength_workout", "name"),
    ("create_swim_workout", "name"),
    ("create_walk_run_workout", "hr_zone"),
    ("create_walk_run_workout", "name"),
    ("create_z2_walk_workout", "name"),
    ("download_activity_file", "format"),
    ("download_activity_file", "output_dir"),
    ("download_course_gpx", "output_path"),
    ("log_custom_food", "source"),
    ("log_food", "name"),
    ("set_activity_description", "description"),
    ("set_activity_event_type", "event_type"),
    ("set_activity_name", "activity_name"),
    ("set_activity_type", "type_key"),
    ("set_blood_pressure", "notes"),
    ("set_blood_pressure", "timestamp"),
    # looked up in a fixed list of names
    ("set_course_privacy", "visibility"),
    ("set_fit_download_dir", "path"),
    ("set_heart_rate_zones", "calculation_method"),
    ("set_heart_rate_zones", "sport"),
    ("set_power_zones", "sport"),
    # checked after the event is read, then sent in the request body
    ("update_calendar_event", "date"),
    ("update_calendar_event", "location"),
    ("update_calendar_event", "name"),
    ("update_calendar_event", "note"),
    ("update_calendar_event", "priority"),
    ("update_calendar_event", "sport"),
    ("update_calendar_event", "start_time"),
    ("update_calendar_event", "time_zone"),
    ("update_calendar_note", "text"),
    ("update_calendar_note", "title"),
    ("update_custom_food", "brand_name"),
    ("update_custom_food", "food_name"),
    ("update_custom_food", "serving_unit"),
    ("upload_course", "activity_type"),
    ("upload_course", "course_name"),
    ("upload_course", "description"),
    ("upload_course", "gpx_base64"),
    ("upload_course", "gpx_path"),
    ("upsert_and_log", "brand_name"),
    ("upsert_and_log", "food_name"),
    ("upsert_and_log", "serving_unit"),
}

BAD_VALUES = [
    "1/../../x", "..", "../a/1", "1/2", "1?a=b",
    "1#a", "1%2F2", "1\\2", "1 2", " 1", f"{DATE}\n", f"{DATE}/..", "",
]


@functools.lru_cache(maxsize=None)
def _registered_app():
    # Registering every tool is slow; the client is swapped per test instead.
    app = FastMCP("id validation")
    for module in MODULES:
        module.register_tools(app)
    return app


def _build_app(client):
    for module in MODULES:
        module.configure(client)
    return _registered_app()


async def _call(app, tool, args):
    try:
        return await app.call_tool(tool, args)
    except ToolError as exc:  # rejected by the input schema
        return exc


@pytest.mark.parametrize("value", BAD_VALUES)
@pytest.mark.parametrize(
    "tool,param,args", GUARDED, ids=[f"{t}-{p}-{i}" for i, (t, p, _) in enumerate(GUARDED)]
)
@pytest.mark.asyncio
async def test_unsafe_value_sends_nothing_to_garmin(tool, param, args, value):
    client = Mock()

    await _call(_build_app(client), tool, {**args, param: value})

    assert client.mock_calls == []


@pytest.mark.parametrize("value", BAD_VALUES)
@pytest.mark.parametrize(
    "tool,args",
    [
        ("schedule_workouts", lambda v: {"schedules": [{"workout_id": 1, "calendar_date": v}]}),
        ("schedule_week", lambda v: {"week": [{"workout_id": 1, "date": v}]}),
    ],
)
@pytest.mark.asyncio
async def test_unsafe_date_in_a_list_sends_nothing_to_garmin(tool, args, value):
    client = Mock()

    await _call(_build_app(client), tool, args(value))

    assert client.mock_calls == []


def test_every_string_parameter_of_a_writing_tool_is_classified():
    tools = asyncio.run(_build_app(Mock()).list_tools())
    guarded = {(tool, param) for tool, param, _ in GUARDED}
    unclassified = []
    for tool in tools:
        if tool.name in tool_annotations.READ_ONLY_TOOLS:
            continue
        for param, schema in tool.inputSchema.get("properties", {}).items():
            types = [schema.get("type")] + [s.get("type") for s in schema.get("anyOf", [])]
            if "string" not in types:
                continue
            if (tool.name, param) not in guarded and (tool.name, param) not in NOT_ADDRESSES:
                unclassified.append((tool.name, param))

    assert unclassified == []


@pytest.mark.parametrize(
    "tool,args",
    [
        ("add_gear_to_activity", {"activity_id": 1, "gear_uuid": HEX_ID}),
        ("remove_gear_from_activity", {"activity_id": 1, "gear_uuid": UUID}),
        ("delete_custom_food", {"food_id": HEX_ID, "confirm": True}),
        ("delete_food_log", {"log_id": HEX_ID, "meal_date": DATE, "confirm": True}),
        ("set_activity_name", {"activity_id": "22833209898", "activity_name": "Run"}),
        ("get_nutrition_daily_meals", {"date": DATE}),
        ("get_workout_by_id", {"workout_id": UUID}),
        ("get_workout_by_id", {"workout_id": "123456"}),
        ("get_nutrition_daily_food_log", {"date": DATE}),
        ("get_nutrition_daily_settings", {"date": DATE}),
        ("set_nutrition_daily_settings", {"date": DATE, "calorie_goal": 2000}),
    ],
)
@pytest.mark.asyncio
async def test_real_looking_values_reach_garmin(tool, args):
    client = Mock()
    client.client.delete.return_value = {}
    client.connectapi.return_value = {"meals": []}
    client.get_workout_by_id.return_value = {"workoutId": 123456}
    client.add_gear_to_activity.return_value = {}
    client.remove_gear_from_activity.return_value = {}

    await _call(_build_app(client), tool, args)

    assert client.mock_calls != []


@pytest.mark.asyncio
async def test_rejected_write_is_reported_as_not_committed():
    client = Mock()

    result = await _build_app(client).call_tool(
        "delete_custom_food", {"food_id": "a/b", "confirm": True}
    )

    error = json.loads(result[0][0].text)
    assert error["write_committed"] is False
    assert "a/b" not in result[0][0].text
