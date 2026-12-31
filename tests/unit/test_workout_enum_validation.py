import pytest
from garmin_mcp.workouts import _normalize_workout_steps


@pytest.mark.parametrize("field,value", [
    ("strokeType", {"strokeTypeId": 6, "strokeTypeKey": "backstroke"}),
    ("equipmentType", {"equipmentTypeId": 1, "equipmentTypeKey": "pull_buoy"}),
    ("stepType", {"stepTypeId": 5, "stepTypeKey": "interval"}),
])
def test_bad_enum(field, value):
    with pytest.raises(ValueError):
        _normalize_workout_steps({"workoutSegments": [{"workoutSteps": [{field: value}]}]})


@pytest.mark.parametrize("field,value,prop", [
    ("targetType", {"workoutTargetTypeId": 1, "workoutTypeKey_ignore": ""}, "workoutTypeKey_ignore"),
    ("equipmentType", {"equipmentTypeId": 2, "unknown": True}, "unknown"),
])
def test_unknown_property_warns_and_is_kept(field, value, prop):
    warnings = []
    workout = {"workoutSegments": [{"workoutSteps": [{field: dict(value)}]}]}
    _normalize_workout_steps(workout, warnings)
    assert prop in workout["workoutSegments"][0]["workoutSteps"][0][field]
    assert any(prop in w for w in warnings)
