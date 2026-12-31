import pytest
from copy import deepcopy
from garmin_mcp.workout_analysis import analyze_workout


def swim():
    return {"sportType": {"sportTypeKey": "swimming"}, "workoutSegments": [{"workoutSteps": [
        {"stepOrder": 1, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 300},
        {"stepOrder": 2, "type": "RepeatGroupDTO", "numberOfIterations": 2, "workoutSteps": [
            {"stepOrder": 3, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 50},
            {"stepOrder": 4, "stepType": {"stepTypeKey": "rest"}, "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 25}
        ]}]}]}


def test_fixture_arithmetic():
    result = analyze_workout(swim(), 1000)
    assert result["totals"]["total_distance_m"] == 400
    assert result["totals"]["total_rest_s"] == 50
    assert not result["valid"]
    assert result["totals"]["computed_duration_s"] is None


def test_nested_and_lap():
    workout = swim()
    group = workout["workoutSegments"][0]["workoutSteps"][1]
    group["workoutSteps"] = [{"type": "RepeatGroupDTO", "stepOrder": 3, "numberOfIterations": 3,
                              "workoutSteps": deepcopy(group["workoutSteps"])}]
    for i, step in enumerate(group["workoutSteps"][0]["workoutSteps"], 4):
        step["stepOrder"] = i
    assert analyze_workout(workout)["totals"]["total_distance_m"] == 600
    group["workoutSteps"][0]["workoutSteps"][1]["endCondition"] = {"conditionTypeKey": "lap.button"}
    result = analyze_workout(workout)
    assert result["totals"]["open_ended_step_count"] == 6
    assert result["totals"]["total_rest_s"] == 0


def test_invalid_iterations_and_segment_pool():
    workout = swim()
    workout["workoutSegments"][0]["poolLength"] = 25
    workout["workoutSegments"][0]["workoutSteps"][1]["numberOfIterations"] = -1
    result = analyze_workout(workout)
    assert not result["valid"]
    assert {x["code"] for x in result["issues"]} >= {"INVALID_ITERATIONS", "SEGMENT_POOL_LENGTH"}


def test_null_segment_pool_length_is_not_flagged():
    # Garmin returns "poolLength": null on segments of stored workouts
    # (live: running 1785032779, and swim 1165954963 with 25 yd on the workout).
    swim_workout = swim()
    swim_workout["poolLength"] = 25.0
    swim_workout["workoutSegments"][0]["poolLength"] = None
    run_workout = {"sportType": {"sportTypeKey": "running"}, "poolLength": None, "workoutSegments": [{
        "sportType": {"sportTypeKey": "running"}, "poolLength": None, "workoutSteps": [
            {"stepOrder": 1, "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 600}]}]}
    for workout in (swim_workout, run_workout):
        codes = {x["code"] for x in analyze_workout(workout)["issues"]}
        assert "SEGMENT_POOL_LENGTH" not in codes


def test_trailing_rest_can_be_intentional():
    workout = {"poolLength": 25, "workoutSegments": [{"poolLength": None, "workoutSteps": [
        {"stepOrder": 1, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 100},
        {"stepOrder": 2, "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
         "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 30}]}]}
    by_code = lambda r: {i["code"]: i["severity"] for i in r["issues"]}
    assert by_code(analyze_workout(workout))["TRAILING_REST"] == "warning"
    assert by_code(analyze_workout(workout, allow_trailing_rest=True))["TRAILING_REST"] == "info"


def test_segment_pool_length_equal_to_workout_is_not_flagged():
    workout = {"poolLength": 25, "workoutSegments": [{"poolLength": 25, "workoutSteps": [
        {"stepOrder": 1, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 100}]}]}
    assert "SEGMENT_POOL_LENGTH" not in {i["code"] for i in analyze_workout(workout)["issues"]}
    workout["workoutSegments"][0]["poolLength"] = 50
    assert "SEGMENT_POOL_LENGTH" in {i["code"] for i in analyze_workout(workout)["issues"]}


def test_garmin_estimate_is_distance_plus_rest():
    # Live: W5 Treino 1 had 2200 m + 560 s rest and Garmin estimated 2760 m.
    workout = {"estimatedDistanceInMeters": 2760.0, "sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"},
               "workoutSegments": [{"workoutSteps": [
        {"stepOrder": 1, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 2200},
        {"stepOrder": 2, "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
         "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 560},
        {"stepOrder": 3, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 0}]}]}
    totals = analyze_workout(workout)["totals"]
    assert totals["garmin_estimated_distance_m"] == 2760.0
    assert totals["garmin_estimate_matches_distance_plus_rest"] is True
    # Review on #572: the 1 m per second of rest rule is a swim observation only.
    workout["sportType"] = {"sportTypeId": 1, "sportTypeKey": "running"}
    assert "garmin_estimate_matches_distance_plus_rest" not in analyze_workout(workout)["totals"]


def test_fixed_rest_counts_as_rest_not_open_ended():
    # Live 2026-12-28: 600 m with 2x20 s fixed.rest; Garmin estimated 600 m (fixed rest not added).
    from garmin_mcp.swimming import build_swim_json, distance_step, repeat
    fixed = {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
             "endCondition": {"conditionTypeId": 8, "conditionTypeKey": "fixed.rest"}, "endConditionValue": 20}
    workout = build_swim_json("t", [distance_step(100, "warmup"), repeat(2, [distance_step(100), fixed]),
                                    distance_step(300, "cooldown")], css_seconds_per_100m=100)
    workout["estimatedDistanceInMeters"] = 600.0
    totals = analyze_workout(workout)["totals"]
    assert totals["total_rest_s"] == 40
    assert totals["open_ended_step_count"] == 0
    assert totals["computed_duration_s"] == pytest.approx(640)
    assert totals["garmin_estimate_matches_distance_plus_rest"] is True
