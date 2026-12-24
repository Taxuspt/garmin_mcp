from garmin_mcp.workouts import _curate_workout_step


def test_repeat_group_reports_skip_last_rest():
    group = {"type": "RepeatGroupDTO", "stepOrder": 1, "numberOfIterations": 3,
             "skipLastRestStep": True, "workoutSteps": []}
    curated = _curate_workout_step(group)
    assert curated["repeat_count"] == 3
    assert curated["skip_last_rest"] is True


def test_repeat_group_omits_skip_last_rest_when_unset():
    for value in (None, False):
        group = {"type": "RepeatGroupDTO", "stepOrder": 1, "numberOfIterations": 3,
                 "skipLastRestStep": value, "workoutSteps": []}
        assert "skip_last_rest" not in _curate_workout_step(group)
