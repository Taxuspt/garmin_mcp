import pytest
from garmin_mcp import swim_enums
from garmin_mcp.swim_enums import EQUIPMENT_TYPES, STROKE_TYPES, check_enum_block, equipment_block, stroke_block
from garmin_mcp.workouts import _normalize_workout_steps
from garmin_mcp.workout_analysis import analyze_workout
from garmin_mcp.workout_templates import WORKOUT_STRUCTURE_REFERENCE


def wrap(step):
    return {"workoutSegments": [{"workoutSteps": [step]}]}


@pytest.mark.parametrize("ident,key", list(STROKE_TYPES.items()))
def test_every_stroke_round_trips(ident, key):
    step = {"strokeType": {"strokeTypeId": ident, "strokeTypeKey": key}}
    warnings = []
    _normalize_workout_steps(wrap(step), warnings)
    assert warnings == []
    assert stroke_block(ident) == {"strokeTypeId": ident, "strokeTypeKey": key, "displayOrder": ident}


@pytest.mark.parametrize("ident,key", list(EQUIPMENT_TYPES.items()))
def test_every_equipment_round_trips(ident, key):
    step = {"equipmentType": {"equipmentTypeId": ident, "equipmentTypeKey": key}}
    warnings = []
    _normalize_workout_steps(wrap(step), warnings)
    assert warnings == []
    assert equipment_block(ident)["equipmentTypeKey"] == key


def test_account_verified_ids():
    assert STROKE_TYPES[1] == "any_stroke"
    assert STROKE_TYPES[4] == "drill"


def test_missing_or_null_key_is_filled():
    # The deployed validator raised "1 requires 'fins', got None" here.
    for block in ({"equipmentTypeId": 1}, {"equipmentTypeId": 1, "equipmentTypeKey": None}):
        step = {"equipmentType": dict(block)}
        _normalize_workout_steps(wrap(step))
        assert step["equipmentType"] == {"equipmentTypeId": 1, "equipmentTypeKey": "fins", "displayOrder": 1}


def test_key_only_fills_id():
    step = {"strokeType": {"strokeTypeKey": "drill"}}
    _normalize_workout_steps(wrap(step))
    assert step["strokeType"]["strokeTypeId"] == 4


@pytest.mark.parametrize("field,block", [
    ("strokeType", {"strokeTypeId": 4, "strokeTypeKey": "free"}),
    ("strokeType", {"strokeTypeId": 9, "strokeTypeKey": "drill"}),
    ("equipmentType", {"equipmentTypeId": 1, "equipmentTypeKey": "pull_buoy"}),
])
def test_inconsistent_pair_rejected(field, block):
    with pytest.raises(ValueError, match="MISMATCH|is"):
        _normalize_workout_steps(wrap({field: block}))


def test_unknown_id_warns_and_passes():
    step = {"strokeType": {"strokeTypeId": 42, "strokeTypeKey": "underwater"}}
    warnings = []
    _normalize_workout_steps(wrap(step), warnings)
    assert len(warnings) == 1 and "strokeTypeId 42" in warnings[0]
    assert step["strokeType"]["strokeTypeKey"] == "underwater"


def test_lint_reports_same_findings_without_repairing():
    block = {"strokeTypeId": 6, "strokeTypeKey": "back"}
    issues = check_enum_block("strokeType", block, "s", repair=False)
    assert issues[0]["severity"] == "error"
    workout = {"workoutSegments": [{"workoutSteps": [
        {"stepOrder": 1, "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 50,
         "strokeType": {"strokeTypeId": 42}}]}]}
    result = analyze_workout(workout)
    assert result["valid"]
    assert any(i["code"] == "UNKNOWN_STROKETYPE" for i in result["issues"])


def test_aliases():
    assert stroke_block("Freestyle")["strokeTypeId"] == 6
    assert equipment_block("buoy")["equipmentTypeKey"] == "pull_buoy"
    with pytest.raises(ValueError):
        stroke_block("doggy")


def test_reference_uses_the_shared_map():
    fields = WORKOUT_STRUCTURE_REFERENCE["swimming_fields"]
    assert fields["strokeType"] == {str(k): v for k, v in STROKE_TYPES.items()}
    assert fields["equipmentType"] == {str(k): v for k, v in EQUIPMENT_TYPES.items()}
    assert "filled in" in fields["equipment_shape"]


def test_full_garmin_dictionary_is_wired_in():
    from garmin_mcp import garmin_workout_types as gwt
    from garmin_mcp import workouts
    assert STROKE_TYPES[7] == "individual_medley" and STROKE_TYPES[10] == "reverse_individual_medley_by_round"
    assert workouts.END_CONDITION_TYPE_IDS["repetition.swim.css.offset"] == 16
    assert workouts.KNOWN_TARGET_TYPE_IDS[17] == frozenset(["swim.css.offset"])
    assert gwt.DRILL_TYPES == {1: "kick", 2: "pull", 3: "drill"}


@pytest.mark.parametrize("field,block", [
    ("stepType", {"stepTypeId": 8, "stepTypeKey": "main"}),
    ("drillType", {"drillTypeId": 1, "drillTypeKey": "kick"}),
])
def test_newer_dictionary_entries_accepted(field, block):
    warnings = []
    _normalize_workout_steps(wrap({field: block}), warnings)
    assert warnings == []


def test_drill_type_mismatch_and_fill():
    with pytest.raises(ValueError):
        _normalize_workout_steps(wrap({"drillType": {"drillTypeId": 1, "drillTypeKey": "pull"}}))
    step = {"drillType": {"drillTypeId": 2}}
    _normalize_workout_steps(wrap(step))
    assert step["drillType"]["drillTypeKey"] == "pull"


def test_sport_type_checked_and_filled():
    workout = {"sportType": {"sportTypeId": 4}, "workoutSegments": [{"sportType": {"sportTypeKey": "swimming"}, "workoutSteps": []}]}
    _normalize_workout_steps(workout)
    assert workout["sportType"]["sportTypeKey"] == "swimming"
    assert workout["workoutSegments"][0]["sportType"]["sportTypeId"] == 4
    with pytest.raises(ValueError, match="sportTypeId 4 is 'swimming'"):
        _normalize_workout_steps({"sportType": {"sportTypeId": 4, "sportTypeKey": "running"}, "workoutSegments": []})
    warnings = []
    _normalize_workout_steps({"sportType": {"sportTypeId": 99}, "workoutSegments": []}, warnings)
    assert "not in Garmin's dictionary" in warnings[0]


def test_portuguese_aliases():
    from garmin_mcp.swim_enums import drill_block
    assert stroke_block("bruços")["strokeTypeKey"] == "breaststroke"
    assert equipment_block("barbatanas")["equipmentTypeKey"] == "fins"
    assert drill_block("pernas")["drillTypeKey"] == "kick"


def test_upload_validator_checks_swim_instruction():
    from garmin_mcp.workouts import _normalize_workout_steps
    def workout(value):
        return {"sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"}, "workoutSegments": [{"workoutSteps": [{
            "type": "ExecutableStepDTO", "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"}, "endConditionValue": 100,
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            "secondaryTargetType": {"workoutTargetTypeId": 18, "workoutTargetTypeKey": "swim.instruction"},
            "secondaryTargetValueOne": value}]}]}
    warnings = []
    _normalize_workout_steps(workout(4.0), warnings)
    assert warnings == []
    _normalize_workout_steps(workout(42), warnings)
    assert any("swim instruction 42" in w for w in warnings)
    with pytest.raises(ValueError):
        _normalize_workout_steps(workout("hard"), [])


def test_curated_step_names_the_swim_instruction():
    from garmin_mcp.workouts import _curate_workout_step
    step = {"stepOrder": 1, "stepType": {"stepTypeKey": "interval"},
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            "secondaryTargetType": {"workoutTargetTypeId": 18, "workoutTargetTypeKey": "swim.instruction"},
            "secondaryTargetValueOne": 4.0}
    assert _curate_workout_step(step)["swim_instruction"] == "moderate"


def test_curated_step_shows_watch_css_offset():
    from garmin_mcp.workouts import _curate_workout_step
    step = {"stepOrder": 1, "stepType": {"stepTypeKey": "interval"},
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            "secondaryTargetType": {"workoutTargetTypeId": 17, "workoutTargetTypeKey": "swim.css.offset"},
            "secondaryTargetValueOne": -3.0, "secondaryTargetValueTwo": 0.0}
    assert _curate_workout_step(step)["watch_css_offset_s_per_100m"] == -3.0
