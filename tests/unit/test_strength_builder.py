import pytest

from garmin_mcp.strength_builder import build_strength_session_json
from garmin_mcp.workout_analysis import analyze_workout


def _session(**overrides):
    args = dict(
        name="Terça | Força",
        description="Notas",
        warmup_seconds=300,
        warmup_description="Aquecimento 5 min",
        cooldown_seconds=240,
        blocks=[
            {"rounds": 2, "rest_seconds": 45, "exercises": [
                {"exercise_name": "SCAPULAR_RETRACTION", "category": "SHRUG", "reps": 5},
                {"exercise_name": "L_SIT", "category": "CORE", "seconds": 12},
            ]},
            {"rounds": 3, "rest_seconds": 60, "exercises": [
                {"exercise_name": "goblet_squat", "category": "squat", "reps": 10, "weight_kg": 12},
                {"exercise_name": "BANDED_FACE_PULLS", "category": "ROW", "reps": 15, "band": "15 kg",
                 "description": "Face pulls"},
                {"exercise_name": "SIDE_PLANK", "category": "PLANK", "seconds": 30, "per_side": True},
            ]},
        ],
    )
    args.update(overrides)
    return build_strength_session_json(**args)


def test_rounds_become_repeat_groups_with_rest_last():
    w = _session()
    steps = w["workoutSegments"][0]["workoutSteps"]
    assert [s["stepType"]["stepTypeKey"] for s in steps] == ["warmup", "repeat", "repeat", "cooldown"]
    main = steps[2]
    assert main["numberOfIterations"] == 3
    assert main["endCondition"] == {"conditionTypeId": 7, "conditionTypeKey": "iterations"}
    assert main["workoutSteps"][-1]["stepType"]["stepTypeKey"] == "rest"
    assert main["workoutSteps"][-1]["endConditionValue"] == 60.0
    assert w["description"] == "Notas"
    assert steps[0]["description"] == "Aquecimento 5 min"


def test_step_orders_are_one_depth_first_counter():
    steps = _session()["workoutSegments"][0]["workoutSteps"]
    orders = []

    def walk(items):
        for s in items:
            orders.append(s["stepOrder"])
            walk(s.get("workoutSteps", []))
    walk(steps)
    assert orders == list(range(1, len(orders) + 1))


def test_exercise_fields():
    main = _session()["workoutSegments"][0]["workoutSteps"][2]["workoutSteps"]
    squat, face, plank = main[0], main[1], main[2]
    assert squat["exerciseName"] == "GOBLET_SQUAT" and squat["category"] == "SQUAT"
    assert squat["weightValue"] == 12.0 and squat["weightUnit"]["unitKey"] == "kilogram"
    assert squat["endCondition"]["conditionTypeKey"] == "reps" and squat["endConditionValue"] == 10.0
    assert face["description"] == "Face pulls [band 15 kg]"
    assert plank["endCondition"]["conditionTypeKey"] == "time"
    assert plank["endConditionValue"] == 60.0
    assert plank["description"] == "Side plank: 30 s per side"


def test_single_round_block_is_flat():
    w = _session(warmup_seconds=None, cooldown_seconds=None, blocks=[
        {"rest_seconds": 30, "exercises": [{"exercise_name": "PUSH_UP", "category": "PUSH_UP", "reps": 10}]},
        {"exercises": [{"name": "dead hang", "seconds": 20}]},
    ])
    steps = w["workoutSegments"][0]["workoutSteps"]
    assert [s["type"] for s in steps] == ["ExecutableStepDTO"] * 3
    assert steps[1]["stepType"]["stepTypeKey"] == "rest"
    assert steps[2]["description"] == "Dead hang: 20 s"
    assert "category" not in steps[2] and "exerciseName" not in steps[2]


@pytest.mark.parametrize("exercise,message", [
    ({"exercise_name": "PUSH_UP", "reps": 10, "seconds": 5}, "exactly one of reps or seconds"),
    ({"exercise_name": "PUSH_UP"}, "exactly one of reps or seconds"),
    ({"exercise_name": "PUSH_UP", "reps": 2.5}, "whole number"),
    ({"exercise_name": "PUSH_UP", "reps": 0}, "positive"),
    ({"exercise_name": "PUSH_UP", "reps": 5, "weight_kg": -1}, "weight_kg"),
    ({"reps": 5}, "exercise_name, name or description"),
    ({"exercise_name": "PUSH_UP", "reps": 5, "per_side": "yes"}, "per_side"),
])
def test_invalid_exercise(exercise, message):
    with pytest.raises(ValueError, match=message):
        _session(blocks=[{"exercises": [exercise]}])


@pytest.mark.parametrize("block,message", [
    ({"rounds": 0, "exercises": [{"name": "x", "reps": 1}]}, "rounds"),
    ({"rounds": True, "exercises": [{"name": "x", "reps": 1}]}, "rounds"),
    ({"rounds": 2, "exercises": []}, "exercises"),
    ({"rest_seconds": -5, "exercises": [{"name": "x", "reps": 1}]}, "rest_seconds"),
])
def test_invalid_block(block, message):
    with pytest.raises(ValueError, match=message):
        _session(blocks=[block])


def test_lint_counts_reps_and_not_open_ended():
    result = analyze_workout(_session())
    totals = result["totals"]
    assert result["valid"]
    assert totals["open_ended_step_count"] == 0
    # 2x5 scapular + 3x(10 squat + 15 face pulls)
    assert totals["total_reps"] == 10 + 3 * 25
    assert totals["total_rest_s"] == 2 * 45 + 3 * 60
    assert totals["computed_duration_s"] is None


def test_name_label_starts_with_capital_and_description_is_kept_as_typed():
    w = _session(warmup_seconds=None, cooldown_seconds=None, blocks=[{"exercises": [
        {"name": "goblet squat", "reps": 10},
        {"name": "RDL with kettlebell", "reps": 8},
        {"name": "goblet squat", "reps": 10, "description": "agachamento à cadeira"},
    ]}])
    steps = w["workoutSegments"][0]["workoutSteps"]
    assert [s["description"] for s in steps] == [
        "Goblet squat: 10 reps", "RDL with kettlebell: 8 reps", "agachamento à cadeira",
    ]
