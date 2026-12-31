"""Pool swim lap analysis and training-data CSS estimates.

Pure functions over Garmin's raw splits (get_activity_splits: lapDTOs with
nested lengthDTOs). Nothing here calls Garmin.

A lap with distance is one continuous swim between rests; a lap with zero
distance is a rest. Lengths carry the detected stroke (FREESTYLE, DRILL, ...),
strokes and SWOLF.

Two recording quirks are handled:
- Distance corrections. When the watch undercounts lengths, the swimmer can add
  a drill entry at the end with the missing distance. Garmin records it as
  lengths that are impossibly fast (live: 175 m in 1 s). Such drill lengths
  count toward the recorded distance, but never toward pace, SWOLF or CSS.
  Impossibly fast lengths of any other stroke are treated as glitches.
  A drill length faster than any real drill (live: 25 m in 14 s with no heart
  rate, entered mid-session) is a correction too.
- Missed lengths. A length that takes much longer than the others in its lap
  usually hides an uncounted length (two lengths recorded as one). A one- or
  two-length lap has nothing to compare with inside the lap, so a length with
  about twice the session's usual strokes and time is flagged too (live: 25 m
  in 60 s with 24 strokes, against 11 strokes and 28 s). The lap is flagged,
  the missing distance is estimated, and the lap is left out of CSS estimates
  and effort paces, because its pace is wrong.

Distances are in metres; a yard pool's lengths are 22.86 m, so the effort
thresholds below accept 100, 150 and 300 yard repeats.
"""
import math
import statistics

MAX_PLAUSIBLE_SPEED = 2.2      # m/s; faster than any human, so not a real swim
MAX_PLAUSIBLE_DRILL_SPEED = 1.2  # m/s (1:23/100 m); drills are far slower
MISSED_LENGTH_RATIO = 1.6      # a length this much slower than the lap median
MIN_CSS_EFFORT_M = 90          # 100 m or 100 yd (91.44 m); shorter efforts are too sprint-biased
PREFERRED_EFFORT_M = 135       # 150 m or 150 yd (137.16 m)
MIN_FIT_LONGEST_EFFORT_M = 270 # 300 m or 300 yd; the critical-speed fit needs one long effort
FIT_AGREEMENT = 1.12           # fit efforts must predict a CSS within 12% of the best one
MAX_D_PRIME_M = 60.0           # swimmers' D' is about 10-40 m; more means the efforts disagree
SHORT_EFFORT_BIAS = 1.05       # a 100 m effort's Riegel CSS is this much too fast, at least
RIEGEL_EXPONENT = 1.05         # fatigue exponent for recreational swimmers
RIEGEL_RANGE = (1.03, 1.08)    # 1.03: Riegel's swimming world-record fit; 1.08: steep fade


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def pace_per_100m(distance_m, seconds):
    if not distance_m or not seconds or distance_m <= 0 or seconds <= 0:
        return None
    return round(seconds * 100.0 / distance_m, 1)


def format_pace(seconds_per_100m):
    if seconds_per_100m is None:
        return None
    minutes, seconds = divmod(round(seconds_per_100m), 60)
    return f"{minutes}:{seconds:02d}/100m"


def _length(length):
    distance = _num(length.get("distance")) or 0.0
    duration = _num(length.get("duration")) or 0.0
    stroke = length.get("swimStroke")
    too_fast = distance > 0 and (duration <= 0 or distance / duration > MAX_PLAUSIBLE_SPEED)
    if not too_fast:
        kind = "swim" if distance > 0 and stroke is not None else "idle"
    else:
        kind = "correction" if stroke == "DRILL" else "glitch"
    if kind == "swim" and stroke == "DRILL" and duration > 0 and distance / duration > MAX_PLAUSIBLE_DRILL_SPEED:
        kind = "correction"
    return {
        "distance_m": distance, "duration_s": duration, "stroke": stroke, "kind": kind,
        "strokes": _num(length.get("totalNumberOfStrokes")),
        "swolf": _num(length.get("averageSWOLF")),
    }


def session_reference(splits: dict) -> dict:
    """Median strokes and time of one length, per stroke, over the whole swim."""
    by_stroke: dict = {}
    for lap in (splits or {}).get("lapDTOs") or []:
        for length in (_length(x) for x in lap.get("lengthDTOs") or []):
            if length["kind"] == "swim" and length["strokes"]:
                by_stroke.setdefault(length["stroke"], []).append(length)
    return {stroke: (statistics.median(x["strokes"] for x in lengths),
                     statistics.median(x["duration_s"] for x in lengths))
            for stroke, lengths in by_stroke.items() if len(lengths) >= 8}


def _missed_count(length, median_s):
    return max(1, round(length["duration_s"] / median_s) - 1) if median_s > 0 else 1


def _classify_lap(lap, reference=None):
    """Lengths of one lap, split into swum, correction and glitch lengths, and
    the number of lengths the watch probably missed."""
    lengths = [_length(x) for x in lap.get("lengthDTOs") or []]
    swum = [x for x in lengths if x["kind"] == "swim"]
    corrections = [x for x in lengths if x["kind"] == "correction"]
    glitches = [x for x in lengths if x["kind"] == "glitch"]
    missed = 0
    flagged = set()
    if len(swum) >= 3:
        median = statistics.median(x["duration_s"] for x in swum)
        for i, x in enumerate(swum):
            if x["duration_s"] > MISSED_LENGTH_RATIO * median:
                flagged.add(i)
                missed += _missed_count(x, median)
    for i, x in enumerate(swum):
        ref = (reference or {}).get(x["stroke"])
        if i in flagged or not ref or not x["strokes"]:
            continue
        ref_strokes, ref_seconds = ref
        if x["strokes"] >= MISSED_LENGTH_RATIO * ref_strokes and x["duration_s"] >= MISSED_LENGTH_RATIO * ref_seconds:
            missed += _missed_count(x, ref_seconds)
    return swum, corrections, glitches, missed


def analyze_laps(splits: dict, include_lengths: bool = False) -> dict:
    """Per-lap pace, strokes and SWOLF, plus totals by stroke and workout step."""
    laps_out, by_stroke, by_step = [], {}, {}
    swim_m = swim_s = rest_s = correction_m = 0.0
    swolf_sum = swolf_count = 0.0
    glitch_laps, correction_laps, missed_laps = [], [], []
    missed_m = 0.0
    reference = session_reference(splits)
    for lap in (splits or {}).get("lapDTOs") or []:
        index = lap.get("lapIndex")
        swum, corrections, glitches, missed = _classify_lap(lap, reference)
        if corrections:
            correction_m += sum(x["distance_m"] for x in corrections)
            correction_laps.append(index)
            laps_out.append({"lap_number": index, "type": "distance_correction",
                             "distance_m": sum(x["distance_m"] for x in corrections)})
        if glitches:
            glitch_laps.append(index)
        lap_duration = _num(lap.get("duration")) or 0.0
        if not swum:
            if not corrections and not glitches and (_num(lap.get("distance")) or 0) == 0:
                rest_s += lap_duration
                laps_out.append({"lap_number": index, "type": "rest", "duration_s": round(lap_duration, 1),
                                 "workout_step_index": lap.get("wktStepIndex")})
            continue
        distance = sum(x["distance_m"] for x in swum)
        seconds = sum(x["duration_s"] for x in swum)
        strokes = [x["strokes"] for x in swum if x["strokes"] is not None]
        swolfs = [x["swolf"] for x in swum if x["swolf"]]
        mix = {}
        for x in swum:
            mix[x["stroke"]] = mix.get(x["stroke"], 0) + 1
        entry = {
            "lap_number": index, "type": "swim",
            "distance_m": distance, "duration_s": round(seconds, 1),
            "pace_s_per_100m": pace_per_100m(distance, seconds),
            "pace": format_pace(pace_per_100m(distance, seconds)),
            "stroke": next(iter(mix)) if len(mix) == 1 else mix,
            "strokes_per_length": round(sum(strokes) / len(strokes), 1) if strokes else None,
            "avg_swolf": round(sum(swolfs) / len(swolfs), 1) if swolfs else None,
            "avg_hr_bpm": lap.get("averageHR"),
            "workout_step_index": lap.get("wktStepIndex"),
        }
        if missed:
            entry["possible_missed_length"] = True
            entry["estimated_missed_m"] = missed * swum[0]["distance_m"]
            missed_m += entry["estimated_missed_m"]
            missed_laps.append(index)
        if include_lengths:
            entry["lengths"] = [{k: x[k] for k in ("distance_m", "duration_s", "stroke", "strokes", "swolf")}
                                for x in swum]
        laps_out.append(entry)
        swim_m += distance
        swim_s += seconds
        swolf_sum += sum(swolfs)
        swolf_count += len(swolfs)
        for x in swum:
            agg = by_stroke.setdefault(x["stroke"], {"distance_m": 0.0, "duration_s": 0.0})
            agg["distance_m"] += x["distance_m"]
            agg["duration_s"] += x["duration_s"]
        step = lap.get("wktStepIndex")
        if step is not None:
            agg = by_step.setdefault(step, {"workout_step_index": step, "reps": 0, "distance_m": 0.0, "duration_s": 0.0})
            agg["reps"] += 1
            agg["distance_m"] += distance
            agg["duration_s"] += seconds

    for agg in list(by_stroke.values()) + list(by_step.values()):
        agg["pace_s_per_100m"] = pace_per_100m(agg["distance_m"], agg["duration_s"])
        agg["pace"] = format_pace(agg["pace_s_per_100m"])
        agg["duration_s"] = round(agg["duration_s"], 1)
    return {
        "summary": {
            "recorded_distance_m": swim_m + correction_m,
            "swim_distance_m": swim_m, "distance_correction_m": correction_m,
            "swim_time_s": round(swim_s, 1), "rest_time_s": round(rest_s, 1),
            "moving_pace_s_per_100m": pace_per_100m(swim_m, swim_s),
            "moving_pace": format_pace(pace_per_100m(swim_m, swim_s)),
            "avg_swolf": round(swolf_sum / swolf_count, 1) if swolf_count else None,
            "by_stroke": by_stroke,
            "distance_correction_laps": correction_laps,
            "excluded_glitch_laps": sorted(set(glitch_laps)),
            "possible_missed_length_laps": missed_laps,
            "estimated_missed_m": missed_m,
        },
        "by_workout_step": sorted(by_step.values(), key=lambda x: x["workout_step_index"]),
        "laps": laps_out,
    }


def continuous_efforts(splits: dict, stroke: str = "FREESTYLE", exclude_steps=None) -> list[dict]:
    """Clean continuous single-stroke swims (one lap each) for CSS estimates.

    exclude_steps: workout step indexes to leave out, such as steps swum with
    fins or a pull buoy (see equipment_step_indexes).
    """
    efforts = []
    exclude_steps = set(exclude_steps or ())
    reference = session_reference(splits)
    for lap in (splits or {}).get("lapDTOs") or []:
        if lap.get("wktStepIndex") is not None and lap.get("wktStepIndex") in exclude_steps:
            continue
        swum, corrections, glitches, missed = _classify_lap(lap, reference)
        if not swum or glitches or missed or any(x["stroke"] != stroke for x in swum):
            continue
        distance = sum(x["distance_m"] for x in swum)
        seconds = sum(x["duration_s"] for x in swum)
        if distance > 0 and seconds > 0:
            efforts.append({"distance_m": distance, "duration_s": round(seconds, 1),
                            "lap_number": lap.get("lapIndex"), "avg_hr_bpm": lap.get("averageHR")})
    return efforts


def riegel_css(distance_m, seconds, exponent=RIEGEL_EXPONENT):
    """CSS pace (s/100 m) from one effort: predict T200 and T400 with Riegel's
    T2 = T1 * (D2 / D1) ** k, then apply the CSS test formula (T400 - T200) / 2."""
    t400 = seconds * (400.0 / distance_m) ** exponent
    t200 = seconds * (200.0 / distance_m) ** exponent
    return (t400 - t200) / 2.0


def _riegel_estimate(effort):
    d, t = effort["distance_m"], effort["duration_s"]
    central = riegel_css(d, t)
    fast, slow = (riegel_css(d, t, k) for k in RIEGEL_RANGE)
    return {"css_seconds_per_100m": round(central, 1), "css_pace": format_pace(central),
            "range_seconds_per_100m": [round(fast, 1), round(slow, 1)],
            "range_pace": [format_pace(fast), format_pace(slow)]}


def _critical_speed_fit(points):
    n = len(points)
    ts = [p["duration_s"] for p in points]
    ds = [p["distance_m"] for p in points]
    mt, md = sum(ts) / n, sum(ds) / n
    sxx = sum((t - mt) ** 2 for t in ts)
    sxy = sum((t - mt) * (d - md) for t, d in zip(ts, ds))
    if sxx == 0 or sxy <= 0:
        return None
    cs = sxy / sxx
    d_prime = md - cs * mt
    ss_tot = sum((d - md) ** 2 for d in ds)
    ss_res = sum((d - (cs * t + d_prime)) ** 2 for t, d in zip(ts, ds))
    return {"css_speed_mps": round(cs, 4), "css_seconds_per_100m": round(100.0 / cs, 1),
            "css_pace": format_pace(100.0 / cs), "d_prime_m": round(d_prime, 1),
            "r_squared": round(1 - ss_res / ss_tot, 4) if ss_tot else None, "points": n}


def _effort_css(effort):
    return riegel_css(effort["distance_m"], effort["duration_s"])


def _best_riegel_effort(efforts):
    """The effort that predicts the fastest CSS.

    Efforts of 150 m or more are preferred, because shorter ones overestimate
    CSS. A shorter effort still wins when, even allowing for that bias, it
    predicts a faster CSS: then the long efforts were not hard ones.
    """
    if not efforts:
        return None
    best = min(efforts, key=_effort_css)
    long_enough = [e for e in efforts if e["distance_m"] >= PREFERRED_EFFORT_M]
    if not long_enough:
        return best
    best_long = min(long_enough, key=_effort_css)
    return best if _effort_css(best) * SHORT_EFFORT_BIAS < _effort_css(best_long) else best_long


def _agreeing_points(points):
    """Fit points whose own Riegel CSS is close to the best one: an easy long swim
    next to hard short ones would otherwise drag the fitted CS down."""
    if not points:
        return []
    best = min(_effort_css(p) for p in points)
    return [p for p in points if _effort_css(p) <= best * FIT_AGREEMENT]


def estimate_css(activities: list[dict]) -> dict:
    """Estimate CSS from training laps, with every method's assumptions stated.

    activities: [{"activity_id", "date", "splits"}].

    1. critical_speed_fit (preferred): distance = CS * time + D' over the best
       effort at each distance. Needs two distances and one of 300 m or more.
    2. riegel_extrapolation: from the session's best effort of 100 m or more,
       predict 200 m and 400 m times with Riegel's fatigue law and apply the CSS
       test formula. Works with ordinary 100-200 m repeats, so it can be tracked
       session by session (per_activity). Assumes that effort was close to the
       swimmer's best for its distance.
    """
    per_activity, all_efforts, best_by_distance = [], [], {}
    for activity in activities:
        efforts = [e for e in continuous_efforts(activity.get("splits"), exclude_steps=activity.get("exclude_steps"))
                   if e["distance_m"] >= MIN_CSS_EFFORT_M]
        for effort in efforts:
            tagged = {**effort, "activity_id": activity.get("activity_id"), "date": activity.get("date")}
            all_efforts.append(tagged)
            key = effort["distance_m"]
            if key not in best_by_distance or effort["duration_s"] < best_by_distance[key]["duration_s"]:
                best_by_distance[key] = tagged
        best = _best_riegel_effort(efforts)
        if best:
            per_activity.append({"activity_id": activity.get("activity_id"), "date": activity.get("date"),
                                 "best_effort": {k: best[k] for k in ("distance_m", "duration_s", "lap_number", "avg_hr_bpm")},
                                 **_riegel_estimate(best)})

    caveats = [
        "Estimated from training laps, not a CSS test (continuous 400 m and 200 m, CSS = (T400 - T200) / 2). "
        "Efforts that were not near-maximal make the estimate slower than a tested CSS.",
        "Only clean continuous freestyle laps count: drills, mixed strokes, distance corrections, laps "
        "with a possible missed length and workout steps swum with equipment (fins, pull buoy, paddles) "
        "are left out.",
    ]
    result = {"activities_considered": len(activities), "per_activity": per_activity, "caveats": caveats}

    all_points = sorted(best_by_distance.values(), key=lambda x: x["distance_m"])
    points = _agreeing_points(all_points)
    fit = None
    if len(points) >= 2 and points[-1]["distance_m"] >= MIN_FIT_LONGEST_EFFORT_M:
        fit = _critical_speed_fit(points)
        if fit and not 0 <= fit["d_prime_m"] <= MAX_D_PRIME_M:
            result["critical_speed_fit_rejected"] = {
                **fit, "reason": f"D' of {fit['d_prime_m']} m is outside 0-{MAX_D_PRIME_M:g} m, so the efforts "
                                 "were not equally hard."}
            fit = None
        if fit:
            fit["efforts_used"] = points
            result["critical_speed_fit"] = fit
    dropped = [p for p in all_points if p not in points]
    if dropped:
        result["fit_efforts_left_out"] = [
            {**{k: p[k] for k in ("distance_m", "duration_s", "activity_id", "date")},
             "reason": "its own CSS estimate is more than 12% slower than the best effort's, so it was not a hard effort"}
            for p in dropped]

    best = _best_riegel_effort(all_efforts)
    if best:
        riegel = {"exponent": RIEGEL_EXPONENT, "exponent_range": list(RIEGEL_RANGE),
                  "source_effort": best, **_riegel_estimate(best)}
        result["riegel_extrapolation"] = riegel
        if best["distance_m"] < PREFERRED_EFFORT_M:
            caveats.append("The best effort is only 100 m: short efforts overestimate CSS (studies report up to "
                           "about 9% too fast). A 150-200 m effort gives a sounder estimate.")

    if fit:
        result.update(status="estimated", method_used="critical_speed_fit",
                      css_seconds_per_100m=fit["css_seconds_per_100m"], css_pace=fit["css_pace"])
        if fit["points"] == 2:
            caveats.append("Only two distances: the fit passes through both exactly, so r_squared says nothing.")
    elif best:
        result.update(status="estimated", method_used="riegel_extrapolation",
                      css_seconds_per_100m=riegel["css_seconds_per_100m"], css_pace=riegel["css_pace"],
                      css_range_pace=riegel["range_pace"])
        caveats.append(f"Riegel exponent {RIEGEL_EXPONENT} (range {RIEGEL_RANGE[0]}-{RIEGEL_RANGE[1]}): 1.03 comes from "
                       "swimming world records; recreational swimmers fade more. The range shows what that choice changes.")
    else:
        result.update(status="insufficient_data",
                      message="No clean continuous freestyle lap of 100 m (or 100 yd) or more was found.")
    return result


def _block_key(block, key):
    return block.get(key) if isinstance(block, dict) else None



def step_equipment(step: dict) -> str | None:
    """The swim equipment of a step (fins, pull_buoy, ...), or None."""
    key = _block_key(step.get("equipmentType"), "equipmentTypeKey")
    if key:
        return None if key == "none" else key
    from garmin_mcp.swimming import EQUIPMENT
    value = _num(_block_key(step.get("equipmentType"), "equipmentTypeId"))
    return EQUIPMENT.get(int(value)) or f"equipment_{int(value)}" if value else None


def equipment_step_indexes(workout: dict) -> set[int]:
    """Watch step indexes of the steps swum with equipment."""
    return {i for i, step in fit_step_index(workout).items() if step_equipment(step)}


def fit_step_index(workout: dict) -> dict[int, dict]:
    """Map a lap's wktStepIndex to the workout step it was swum under.

    The watch numbers steps as the FIT file lists them: a repeat comes after
    its children ("repeat from step N"), not before as in Garmin Connect's
    JSON. Verified against a real swim on 2026-12-28.
    """
    index: dict[int, dict] = {}
    counter = 0

    def walk(steps):
        nonlocal counter
        for step in steps or []:
            if not isinstance(step, dict):
                continue
            if step.get("type") == "RepeatGroupDTO" or step.get("workoutSteps"):
                walk(step.get("workoutSteps"))
                counter += 1  # the repeat marker itself
                continue
            index[counter] = step
            counter += 1

    for segment in workout.get("workoutSegments") or []:
        walk(segment.get("workoutSteps"))
    return index



def find_workout_id(activity: object, depth: int = 0) -> int | None:
    """The structured workout an activity followed, if Garmin recorded it."""
    if depth > 3 or not isinstance(activity, dict):
        return None
    for key in ("associatedWorkoutId", "workoutId"):
        value = activity.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    for value in activity.values():
        if isinstance(value, dict):
            found = find_workout_id(value, depth + 1)
            if found:
                return found
    return None
