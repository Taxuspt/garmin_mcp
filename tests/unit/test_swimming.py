import pytest
from garmin_mcp.swimming import build_swim_json, distance_step, pool_template, repeat, rest_step
from garmin_mcp.workout_analysis import analyze_workout


def steps_of(workout):
    return workout["workoutSegments"][0]["workoutSteps"]


def test_template_and_css():
    payload = pool_template()
    assert analyze_workout(payload)["totals"]["total_distance_m"] == 1000
    assert payload["poolLength"] == 25
    assert payload["sportType"]["sportTypeId"] == 4
    payload = build_swim_json("CSS", steps_of(payload), css_seconds_per_100m=120)
    assert steps_of(payload)[0]["targetValueOne"] == pytest.approx(100/120)
    assert analyze_workout(payload)["totals"]["computed_duration_s"] == pytest.approx(1320)


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_invalid_css(value):
    with pytest.raises(ValueError):
        build_swim_json("test", [{}], css_seconds_per_100m=value)


def test_global_css_does_not_overwrite_explicit_target():
    own = distance_step(100)
    own.update(targetType={"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"},
               targetValueOne=0.7, targetValueTwo=0.75)
    out = steps_of(build_swim_json("t", [own, distance_step(100)], css_seconds_per_100m=100))
    assert (out[0]["targetValueOne"], out[0]["targetValueTwo"]) == (0.7, 0.75)
    assert out[1]["targetValueOne"] == pytest.approx(1.0)


@pytest.mark.parametrize("percent", [60, 70, 80, 90])
def test_css_percent(percent):
    step = {**distance_step(100), "css_percent": percent}
    out = steps_of(build_swim_json("t", [step], css_seconds_per_100m=120))[0]
    expected = 100 / (120 / (percent / 100))
    assert out["targetValueOne"] == out["targetValueTwo"] == pytest.approx(expected)
    assert "css_percent" not in out


def test_css_percent_range_and_absolute_pace():
    a = {**distance_step(100), "css_percent": [80, 70]}
    b = {**distance_step(100), "pace_seconds_per_100m": [120, 110]}
    out = steps_of(build_swim_json("t", [a, b], css_seconds_per_100m=120))
    assert out[0]["targetValueOne"] == pytest.approx(0.7 * 100 / 120)   # slower first
    assert out[0]["targetValueTwo"] == pytest.approx(0.8 * 100 / 120)
    assert out[1]["targetValueOne"] == pytest.approx(100 / 120)
    assert out[1]["targetValueTwo"] == pytest.approx(100 / 110)


def test_css_percent_needs_css_and_no_conflicts():
    with pytest.raises(ValueError, match="needs css"):
        build_swim_json("t", [{**distance_step(100), "css_percent": 70}])
    with pytest.raises(ValueError, match="not both"):
        build_swim_json("t", [{**distance_step(100), "css_percent": 70, "pace_seconds_per_100m": 100}],
                        css_seconds_per_100m=100)
    explicit = {**distance_step(100), "pace_seconds_per_100m": 100,
                "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}}
    with pytest.raises(ValueError, match="explicit targetType"):
        build_swim_json("t", [explicit])


def test_apply_css_false_and_shorthand_strokes():
    drill = distance_step(50)
    drill.pop("strokeType")
    drill.update(stroke="drill", equipment="fins", apply_css=False)
    out = steps_of(build_swim_json("t", [drill], css_seconds_per_100m=100))[0]
    assert out["targetType"]["workoutTargetTypeId"] == 1
    assert out["strokeType"] == {"strokeTypeId": 4, "strokeTypeKey": "drill", "displayOrder": 4}
    assert out["equipmentType"]["equipmentTypeKey"] == "fins"
    assert not {"stroke", "equipment", "apply_css"} & set(out)


def test_drill_and_any_stroke_steps():
    assert distance_step(25, stroke=4)["strokeType"]["strokeTypeKey"] == "drill"
    assert distance_step(25, stroke=1)["strokeType"]["strokeTypeKey"] == "any_stroke"


def test_shorthand_inside_repeat_and_on_repeat():
    inner = {**distance_step(100), "css_percent": 90}
    out = steps_of(build_swim_json("t", [repeat(3, [inner, rest_step(15)])], css_seconds_per_100m=100))
    assert out[0]["workoutSteps"][0]["targetValueOne"] == pytest.approx(0.9)
    with pytest.raises(ValueError, match="inside the repeat"):
        build_swim_json("t", [{**repeat(2, [distance_step(50)]), "css_percent": 80}], css_seconds_per_100m=100)


def test_description_propagates():
    workout = build_swim_json("t", [distance_step(100)], description="Foco no catch")
    assert workout["description"] == "Foco no catch"
    assert "description" not in build_swim_json("t", [distance_step(100)])


def test_warnings_collected():
    warnings = []
    build_swim_json("t", [distance_step(100), rest_step(20)], warnings=warnings)
    assert any("Segment ends with rest" in w for w in warnings)


def test_expected_distance_mismatch_is_still_an_error():
    result = analyze_workout(build_swim_json("t", [distance_step(100)]), expected_distance_m=200)
    assert not result["valid"]
    assert result["issues"][-1]["code"] == "DISTANCE_MISMATCH"


def test_css_offset_seconds():
    a = {**distance_step(100), "css_offset_seconds": 5}
    b = {**distance_step(100), "css_offset_seconds": [-3, 10]}
    out = steps_of(build_swim_json("t", [a, b], css_seconds_per_100m=115))
    assert out[0]["targetValueOne"] == pytest.approx(100 / 120)
    assert out[1]["targetValueOne"] == pytest.approx(100 / 125)   # slower first
    assert out[1]["targetValueTwo"] == pytest.approx(100 / 112)
    with pytest.raises(ValueError, match="needs css"):
        build_swim_json("t", [{**distance_step(100), "css_offset_seconds": 5}])
    with pytest.raises(ValueError, match="only one"):
        build_swim_json("t", [{**distance_step(100), "css_offset_seconds": 5, "css_percent": 80}],
                        css_seconds_per_100m=100)


def test_drill_type_shorthand_sets_drill_stroke():
    kick = distance_step(50)
    kick.pop("strokeType")
    kick.update(drill_type="kick", equipment="kickboard")
    out = steps_of(build_swim_json("t", [kick]))[0]
    assert out["drillType"] == {"drillTypeId": 1, "drillTypeKey": "kick", "displayOrder": 1}
    assert out["strokeType"]["strokeTypeKey"] == "drill"


@pytest.mark.parametrize("effort,instruction", [
    (40, 1), (55, 2), (60, 3), (65, 3), (70, 4), (80, 5), (85, 6), (90, 7), (100, 7),
    ("70%", 4), ("moderado", 4), ("fácil", 3), ("forte", 5), ("máximo", 7), ("all_out", 7),
])
def test_effort_becomes_swim_instruction(effort, instruction):
    step = {**distance_step(100), "effort": effort}
    out = steps_of(build_swim_json("t", [step], css_seconds_per_100m=115))[0]
    assert out["secondaryTargetType"]["workoutTargetTypeId"] == 18
    assert out["secondaryTargetType"]["workoutTargetTypeKey"] == "swim.instruction"
    assert out["secondaryTargetValueOne"] == instruction
    # Effort is the step's target: no CSS default pace on top of it.
    assert out["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert "targetValueOne" not in out
    assert "effort" not in out


def test_effort_inside_repeat_and_other_steps_keep_css():
    steps = [distance_step(200, "warmup"), repeat(4, [{**distance_step(100), "effort": 80}, rest_step(20)])]
    out = steps_of(build_swim_json("t", steps, css_seconds_per_100m=115))
    assert out[0]["targetValueOne"] == pytest.approx(100 / 115)
    assert out[1]["workoutSteps"][0]["secondaryTargetValueOne"] == 5


@pytest.mark.parametrize("bad", [{"effort": 120}, {"effort": "sleepy"}, {"effort": True},
                                 {"effort": 70, "css_percent": 90}, {"effort": 70, "pace_seconds_per_100m": 100}])
def test_effort_rejects_bad_values_and_mixes(bad):
    with pytest.raises(ValueError):
        build_swim_json("t", [{**distance_step(100), **bad}], css_seconds_per_100m=115)


def test_lint_checks_swim_instruction_value():
    step = {**distance_step(100), "effort": 70}
    workout = build_swim_json("t", [step])
    assert not [i for i in analyze_workout(workout)["issues"] if "INSTRUCTION" in i["code"]]
    steps_of(workout)[0]["secondaryTargetValueOne"] = 42
    codes = [i["code"] for i in analyze_workout(workout)["issues"]]
    assert "UNKNOWN_SWIM_INSTRUCTION" in codes


@pytest.mark.parametrize("offset", [5, -3, 0, 2.5])
def test_watch_css_offset_target(offset):
    step = {**distance_step(100), "watch_css_offset_seconds": offset}
    # Live 2026-12-28: Garmin stored +5, -3 and 0 exactly in this shape.
    out = steps_of(build_swim_json("t", [step], css_seconds_per_100m=115))[0]
    assert out["secondaryTargetType"] == {"workoutTargetTypeId": 17, "workoutTargetTypeKey": "swim.css.offset",
                                          "displayOrder": 17}
    assert out["secondaryTargetValueOne"] == offset
    assert out["secondaryTargetValueTwo"] == 0
    assert out["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert "targetValueOne" not in out and "watch_css_offset_seconds" not in out


@pytest.mark.parametrize("bad", [
    {"watch_css_offset_seconds": "5"}, {"watch_css_offset_seconds": 90}, {"watch_css_offset_seconds": float("nan")},
    {"watch_css_offset_seconds": 5, "effort": 70}, {"watch_css_offset_seconds": 5, "css_offset_seconds": 5},
    {"watch_css_offset_seconds": 5, "targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"}},
])
def test_watch_css_offset_rejects_bad_values_and_mixes(bad):
    with pytest.raises(ValueError):
        build_swim_json("t", [{**distance_step(100), **bad}], css_seconds_per_100m=115)


def test_lint_checks_css_offset_value():
    workout = build_swim_json("t", [{**distance_step(100), "watch_css_offset_seconds": 5}])
    assert not [i for i in analyze_workout(workout)["issues"] if "CSS_OFFSET" in i["code"]]
    steps_of(workout)[0]["secondaryTargetValueOne"] = 200
    assert "LARGE_SWIM_CSS_OFFSET" in [i["code"] for i in analyze_workout(workout)["issues"]]


def test_css_percent_written_as_a_fraction_is_rejected():
    # Review on #572: 0.95 would be 0.95% of CSS speed, about 3.5 hours per 100 m.
    import pytest
    from garmin_mcp.swimming import build_swim_json, distance_step
    with pytest.raises(ValueError, match="between 20 and 200"):
        build_swim_json("W", [{**distance_step(100), "css_percent": 0.95}], css_seconds_per_100m=110)
