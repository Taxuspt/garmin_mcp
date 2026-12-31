import json
from unittest.mock import Mock

import pytest
from mcp.server.fastmcp import FastMCP

from garmin_mcp import activity_analysis
from garmin_mcp.swim_analysis import analyze_laps, continuous_efforts, estimate_css, format_pace, riegel_css


def lap(index, lengths, step=None, duration=None):
    lengths = [{"distance": 25.0, "duration": d, "swimStroke": s, "totalNumberOfStrokes": 10, "averageSWOLF": d + 10}
               for d, s in lengths]
    return {"lapIndex": index, "distance": 25.0 * len(lengths), "wktStepIndex": step,
            "duration": duration if duration is not None else sum(x["duration"] for x in lengths),
            "lengthDTOs": lengths}


def rest(index, seconds, step=None):
    return {"lapIndex": index, "distance": 0.0, "duration": seconds, "wktStepIndex": step,
            "lengthDTOs": [{"distance": 0.0, "duration": seconds, "swimStroke": None}]}


def swim(index, metres, pace_s_per_100m, stroke="FREESTYLE", step=None):
    per_length = pace_s_per_100m / 4
    return lap(index, [(per_length, stroke)] * int(metres // 25), step)


def test_lap_analysis_paces_rests_and_steps():
    splits = {"lapDTOs": [swim(1, 100, 120, step=0), rest(2, 20, step=1),
                          swim(3, 100, 100, step=2), rest(4, 20, step=3), swim(5, 100, 110, step=2),
                          swim(6, 50, 160, stroke="DRILL", step=4)]}
    result = analyze_laps(splits)
    summary = result["summary"]
    assert summary["swim_distance_m"] == 350
    assert summary["rest_time_s"] == 40
    assert summary["by_stroke"]["DRILL"]["pace"] == "2:40/100m"
    step2 = next(x for x in result["by_workout_step"] if x["workout_step_index"] == 2)
    assert (step2["reps"], step2["distance_m"], step2["pace_s_per_100m"]) == (2, 200, 105.0)
    assert result["laps"][0]["strokes_per_length"] == 10
    assert result["laps"][1] == {"lap_number": 2, "type": "rest", "duration_s": 20, "workout_step_index": 1}


def test_manual_distance_correction_counts_distance_not_pace():
    # Live: the swimmer adds a drill with the missing distance; Garmin records 175 m in 1 s.
    correction = lap(9, [(0.15, "DRILL")] * 7)
    result = analyze_laps({"lapDTOs": [swim(1, 100, 100), correction]})
    summary = result["summary"]
    assert summary["recorded_distance_m"] == 275
    assert summary["swim_distance_m"] == 100
    assert summary["distance_correction_m"] == 175
    assert summary["moving_pace"] == "1:40/100m"
    assert summary["distance_correction_laps"] == [9]
    assert continuous_efforts({"lapDTOs": [correction]}) == []


def test_fast_non_drill_lengths_are_glitches():
    glitch = lap(3, [(0.2, "FREESTYLE")] * 2)
    summary = analyze_laps({"lapDTOs": [swim(1, 100, 100), glitch]})["summary"]
    assert summary["excluded_glitch_laps"] == [3]
    assert summary["recorded_distance_m"] == 100


def test_possible_missed_length_is_flagged_and_not_a_css_effort():
    # Four lengths recorded but one took twice as long: likely 125 m counted as 100 m.
    suspicious = lap(2, [(25, "FREESTYLE"), (25, "FREESTYLE"), (50, "FREESTYLE"), (25, "FREESTYLE")])
    result = analyze_laps({"lapDTOs": [suspicious]})
    assert result["laps"][0]["possible_missed_length"] is True
    assert result["summary"]["possible_missed_length_laps"] == [2]
    assert continuous_efforts({"lapDTOs": [suspicious]}) == []


def test_mixed_or_drill_laps_are_not_css_efforts():
    mixed = lap(1, [(25, "FREESTYLE"), (30, "BACKSTROKE"), (25, "FREESTYLE"), (25, "FREESTYLE")])
    assert continuous_efforts({"lapDTOs": [mixed, swim(2, 100, 100, stroke="DRILL")]}) == []


def test_css_fit_recovers_a_known_critical_speed():
    # Efforts generated from CS 0.9 m/s and D' 20 m: t = (d - 20) / 0.9.
    def effort(index, metres):
        seconds = (metres - 20) / 0.9
        return lap(index, [(seconds / (metres / 25), "FREESTYLE")] * int(metres / 25))
    splits = {"lapDTOs": [effort(1, 100), effort(2, 200), effort(3, 400)]}
    result = estimate_css([{"activity_id": 1, "date": "2026-12-01", "splits": splits}])
    assert result["method_used"] == "critical_speed_fit"
    fit = result["critical_speed_fit"]
    assert fit["css_speed_mps"] == pytest.approx(0.9, abs=1e-3)
    assert result["css_seconds_per_100m"] == pytest.approx(111.1, abs=0.1)
    assert fit["d_prime_m"] == pytest.approx(20, abs=0.1)


def test_two_point_fit_equals_classic_test():
    slow = {"lapDTOs": [swim(1, 200, 120), swim(2, 400, 108)]}
    fast = {"lapDTOs": [swim(1, 200, 100)]}
    result = estimate_css([{"activity_id": 1, "splits": slow}, {"activity_id": 2, "splits": fast}])
    used = {p["distance_m"]: p["activity_id"] for p in result["critical_speed_fit"]["efforts_used"]}
    assert used == {200: 2, 400: 1}
    assert result["css_seconds_per_100m"] == pytest.approx((432 - 200) / 2, abs=0.1)


def test_riegel_from_short_training_efforts():
    # Live 26/12: best continuous 150 m in 163.4 s, no effort of 300 m.
    splits = {"lapDTOs": [swim(1, 100, 104), swim(2, 150, 163.4 / 1.5)]}
    result = estimate_css([{"activity_id": 1, "date": "2026-12-26", "splits": splits}])
    assert result["status"] == "estimated"
    assert result["method_used"] == "riegel_extrapolation"
    assert "critical_speed_fit" not in result
    assert result["riegel_extrapolation"]["source_effort"]["distance_m"] == 150  # 150 m preferred over 100 m
    expected = 163.4 * ((400 / 150) ** 1.05 - (200 / 150) ** 1.05) / 2
    assert result["css_seconds_per_100m"] == pytest.approx(expected, abs=0.1)
    fast, slow = result["riegel_extrapolation"]["range_seconds_per_100m"]
    assert fast < result["css_seconds_per_100m"] < slow


def test_riegel_matches_classic_test_for_a_riegel_swimmer():
    # A swimmer who follows Riegel exactly: CSS from 200 m equals (T400 - T200) / 2.
    t200 = 200.0
    t400 = t200 * 2 ** 1.05
    assert riegel_css(200, t200) == pytest.approx((t400 - t200) / 2)


def test_per_activity_trend_and_100m_warning():
    a = {"activity_id": 1, "date": "2026-12-01", "splits": {"lapDTOs": [swim(1, 100, 100)]}}
    b = {"activity_id": 2, "date": "2026-12-08", "splits": {"lapDTOs": [swim(1, 100, 95)]}}
    result = estimate_css([a, b])
    assert [x["activity_id"] for x in result["per_activity"]] == [1, 2]
    assert result["per_activity"][1]["css_seconds_per_100m"] < result["per_activity"][0]["css_seconds_per_100m"]
    assert any("only 100 m" in c for c in result["caveats"])


def test_no_clean_effort():
    splits = {"lapDTOs": [swim(1, 50, 90), swim(2, 100, 100, stroke="DRILL")]}
    assert estimate_css([{"activity_id": 1, "splits": splits}])["status"] == "insufficient_data"


def test_format_pace():
    assert format_pace(115) == "1:55/100m"
    assert format_pace(None) is None


def _app(client):
    activity_analysis.configure(client)
    app = FastMCP("swim-analysis")
    activity_analysis.register_tools(app)
    return app


@pytest.mark.asyncio
async def test_analyze_swim_activity_tool():
    client = Mock()
    client.get_activity_splits.return_value = {"lapDTOs": [swim(1, 100, 100), rest(2, 15)]}
    result = await _app(client).call_tool("analyze_swim_activity", {"activity_id": 5})
    data = json.loads(result[0][0].text)
    assert data["summary"]["moving_pace"] == "1:40/100m"
    client.get_activity_splits.side_effect = RuntimeError("down")
    result = await _app(client).call_tool("analyze_swim_activity", {"activity_id": 5})
    assert "Error analysing swim activity: down" in result[0][0].text


@pytest.mark.asyncio
async def test_estimate_css_tool_filters_pool_swims_and_reports_failures():
    client = Mock()
    client.get_activities.return_value = [
        {"activityId": 1, "activityType": {"typeKey": "lap_swimming"}, "startTimeLocal": "2026-12-20 08:00:00"},
        {"activityId": 2, "activityType": {"typeKey": "open_water_swimming"}},
        {"activityId": 3, "activityType": {"typeKey": "lap_swimming"}, "startTimeLocal": "2026-12-22 08:00:00"},
    ]
    def splits(activity_id):
        if activity_id == 3:
            raise RuntimeError("timeout")
        return {"lapDTOs": [swim(1, 200, 100), swim(2, 400, 110)]}
    client.get_activity_splits.side_effect = splits
    result = await _app(client).call_tool("estimate_css", {"num_activities": 5})
    data = json.loads(result[0][0].text)
    assert data["status"] == "estimated"
    assert data["activities_considered"] == 1
    assert data["failed_activities"] == [{"activity_id": 3, "error": "timeout"}]
    assert [c.args[0] for c in client.get_activity_splits.call_args_list] == [1, 3]
    client.get_activities.return_value = []
    result = await _app(client).call_tool("estimate_css", {})
    assert result[0][0].text == "No lap_swimming activities found."



def _step(key, equipment_id=0):
    return {"type": "ExecutableStepDTO", "stepType": {"stepTypeKey": key},
            "equipmentType": {"equipmentTypeId": equipment_id}}


def _equipment_workout():
    # FIT numbering: 0 warmup (fins), 1 swim, 2 rest, 3 repeat marker, 4 cooldown.
    return {"workoutSegments": [{"workoutSteps": [
        _step("warmup", 1),
        {"type": "RepeatGroupDTO", "workoutSteps": [_step("interval"), _step("rest")]},
        _step("cooldown"),
    ]}]}


def test_fit_step_index_puts_repeat_after_children():
    from garmin_mcp.swim_analysis import fit_step_index
    index = fit_step_index(_equipment_workout())
    assert sorted(index) == [0, 1, 2, 4]
    assert index[2]["stepType"]["stepTypeKey"] == "rest"
    assert index[4]["stepType"]["stepTypeKey"] == "cooldown"


def test_equipment_step_indexes():
    from garmin_mcp.swim_analysis import equipment_step_indexes, step_equipment
    assert equipment_step_indexes(_equipment_workout()) == {0}
    assert step_equipment({"equipmentType": {"equipmentTypeId": 4}}) == "pull_buoy"
    assert step_equipment({"equipmentType": {"equipmentTypeId": 0}}) is None


def test_find_workout_id():
    from garmin_mcp.swim_analysis import find_workout_id
    assert find_workout_id({"metadataDTO": {"associatedWorkoutId": 77}}) == 77
    assert find_workout_id({"summaryDTO": {"distance": 1}}) is None

@pytest.mark.parametrize("hundred_s, four_hundred_s, expected", [
    # Review on #573: hard 100s plus an easy 400 must not give a CSS slower than the 400 itself.
    (90, 480, riegel_css(100, 90)),
    # An easy 100 next to a hard 400: D' comes out negative, so the fit is rejected.
    (120, 400, riegel_css(400, 400)),
])
def test_fit_needs_equally_hard_efforts(hundred_s, four_hundred_s, expected):
    splits = {"lapDTOs": [swim(1, 100, hundred_s), swim(2, 400, four_hundred_s / 4)]}
    result = estimate_css([{"activity_id": 1, "splits": splits}])
    assert result["method_used"] == "riegel_extrapolation"
    assert result["css_seconds_per_100m"] == pytest.approx(expected, abs=0.1)
    assert result["css_seconds_per_100m"] < four_hundred_s / 4 or hundred_s > 100
    assert "critical_speed_fit" not in result


def test_fit_still_used_for_a_genuine_test_set():
    # Hard 100 (85 s), 200 (180 s) and 400 (380 s): Riegel estimates within 12% of each other.
    splits = {"lapDTOs": [swim(1, 100, 85), swim(2, 200, 90), swim(3, 400, 95)]}
    result = estimate_css([{"activity_id": 1, "splits": splits}])
    assert result["method_used"] == "critical_speed_fit"
    assert 0 <= result["critical_speed_fit"]["d_prime_m"] <= 60


def test_equipment_steps_are_left_out_of_css():
    # Live 31/12: the fastest 200 m was the warm-up with fins at heart rate 104.
    splits = {"lapDTOs": [swim(1, 200, 100, step=0), swim(2, 200, 112, step=2)]}
    with_fins = estimate_css([{"activity_id": 1, "splits": splits}])
    without = estimate_css([{"activity_id": 1, "splits": splits, "exclude_steps": {0}}])
    assert with_fins["riegel_extrapolation"]["source_effort"]["lap_number"] == 1
    assert without["riegel_extrapolation"]["source_effort"]["lap_number"] == 2


def test_single_length_with_double_strokes_is_a_missed_length():
    # Live 31/12: 25 m in 60 s with 24 strokes, against about 11 strokes and 28 s.
    def length(seconds, strokes):
        return {"distance": 25.0, "duration": seconds, "swimStroke": "FREESTYLE",
                "totalNumberOfStrokes": strokes, "averageSWOLF": seconds + strokes}
    laps = [{"lapIndex": i, "distance": 50.0, "duration": 56.0, "lengthDTOs": [length(28, 11), length(28, 12)]}
            for i in range(1, 6)]
    laps.append({"lapIndex": 6, "distance": 25.0, "duration": 59.8, "lengthDTOs": [length(59.8, 24)]})
    summary = analyze_laps({"lapDTOs": laps})["summary"]
    assert summary["possible_missed_length_laps"] == [6]
    assert summary["estimated_missed_m"] == 25
    assert [e["lap_number"] for e in continuous_efforts({"lapDTOs": laps})] == [1, 2, 3, 4, 5]


def test_slow_easy_length_with_normal_strokes_is_not_missed():
    def length(seconds, strokes):
        return {"distance": 25.0, "duration": seconds, "swimStroke": "FREESTYLE", "totalNumberOfStrokes": strokes}
    laps = [{"lapIndex": i, "distance": 50.0, "duration": 56.0, "lengthDTOs": [length(28, 11), length(28, 12)]}
            for i in range(1, 6)]
    laps.append({"lapIndex": 6, "distance": 25.0, "duration": 50.0, "lengthDTOs": [length(50, 12)]})
    assert analyze_laps({"lapDTOs": laps})["summary"]["possible_missed_length_laps"] == []


def test_impossibly_fast_drill_is_a_correction():
    # Live 31/12: a 25 m drill entered mid-session, recorded in 14.4 s with no heart rate.
    result = analyze_laps({"lapDTOs": [swim(1, 100, 100), lap(2, [(14.4, "DRILL")]), lap(3, [(36.0, "DRILL")])]})
    assert result["summary"]["distance_correction_laps"] == [2]
    assert result["summary"]["by_stroke"]["DRILL"]["distance_m"] == 25


def test_yard_pool_repeats_count():
    yard = 22.86
    lengths = [{"distance": yard, "duration": 22.0, "swimStroke": "FREESTYLE", "totalNumberOfStrokes": 10}] * 4
    splits = {"lapDTOs": [{"lapIndex": 1, "distance": yard * 4, "duration": 88.0, "lengthDTOs": lengths}]}
    assert estimate_css([{"activity_id": 1, "splits": splits}])["status"] == "estimated"


@pytest.mark.asyncio
async def test_estimate_css_reports_rate_limit_and_stops():
    client = Mock()
    client.get_activities.return_value = [
        {"activityId": i, "activityType": {"typeKey": "lap_swimming"}} for i in (1, 2, 3)]
    client.get_activity_splits.side_effect = RuntimeError("429 Client Error: Too Many Requests")
    data = json.loads((await _app(client).call_tool("estimate_css", {}))[0][0].text)
    assert data["status"] == "fetch_failed"
    assert "rate limit" in data["message"]
    assert client.get_activity_splits.call_count == 1


@pytest.mark.asyncio
async def test_estimate_css_tool_excludes_equipment_steps():
    workout = {"workoutSegments": [{"workoutSteps": [_step("warmup", 1), _step("interval")]}]}
    client = Mock()
    client.get_activities.return_value = [
        {"activityId": 1, "activityType": {"typeKey": "lap_swimming"}, "workoutId": 9}]
    client.get_activity_splits.return_value = {"lapDTOs": [swim(1, 200, 100, step=0), swim(2, 200, 112, step=1)]}
    client.get_workout_by_id.return_value = workout
    data = json.loads((await _app(client).call_tool("estimate_css", {}))[0][0].text)
    assert data["riegel_extrapolation"]["source_effort"]["lap_number"] == 2
    client.get_workout_by_id.assert_called_once_with(9)
