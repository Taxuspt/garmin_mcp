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
- Missed lengths. A length that takes much longer than the others in its lap
  usually hides an uncounted length (two lengths recorded as one). The lap is
  flagged and left out of CSS estimates, because its pace is wrong.
"""
import math
import statistics

MAX_PLAUSIBLE_SPEED = 2.2      # m/s; faster than any human, so not a real swim
MISSED_LENGTH_RATIO = 1.6      # a length this much slower than the lap median
MIN_CSS_EFFORT_M = 100         # shorter efforts are too sprint-biased
MIN_FIT_LONGEST_EFFORT_M = 300 # the critical-speed fit needs one long effort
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
    return {
        "distance_m": distance, "duration_s": duration, "stroke": stroke, "kind": kind,
        "strokes": _num(length.get("totalNumberOfStrokes")),
        "swolf": _num(length.get("averageSWOLF")),
    }


def _classify_lap(lap):
    """Lengths of one lap, split into swum, correction and glitch lengths."""
    lengths = [_length(x) for x in lap.get("lengthDTOs") or []]
    swum = [x for x in lengths if x["kind"] == "swim"]
    corrections = [x for x in lengths if x["kind"] == "correction"]
    glitches = [x for x in lengths if x["kind"] == "glitch"]
    missed = False
    if len(swum) >= 3:
        median = statistics.median(x["duration_s"] for x in swum)
        missed = any(x["duration_s"] > MISSED_LENGTH_RATIO * median for x in swum)
    return swum, corrections, glitches, missed


def analyze_laps(splits: dict, include_lengths: bool = False) -> dict:
    """Per-lap pace, strokes and SWOLF, plus totals by stroke and workout step."""
    laps_out, by_stroke, by_step = [], {}, {}
    swim_m = swim_s = rest_s = correction_m = 0.0
    swolf_sum = swolf_count = 0.0
    glitch_laps, correction_laps, missed_laps = [], [], []
    for lap in (splits or {}).get("lapDTOs") or []:
        index = lap.get("lapIndex")
        swum, corrections, glitches, missed = _classify_lap(lap)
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
        },
        "by_workout_step": sorted(by_step.values(), key=lambda x: x["workout_step_index"]),
        "laps": laps_out,
    }


def continuous_efforts(splits: dict, stroke: str = "FREESTYLE") -> list[dict]:
    """Clean continuous single-stroke swims (one lap each) for CSS estimates."""
    efforts = []
    for lap in (splits or {}).get("lapDTOs") or []:
        swum, corrections, glitches, missed = _classify_lap(lap)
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


def _best_riegel_effort(efforts):
    """The effort that predicts the fastest CSS, preferring 150 m or more."""
    if not efforts:
        return None
    long_enough = [e for e in efforts if e["distance_m"] >= 150] or efforts
    return min(long_enough, key=lambda e: riegel_css(e["distance_m"], e["duration_s"]))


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
        efforts = [e for e in continuous_efforts(activity.get("splits")) if e["distance_m"] >= MIN_CSS_EFFORT_M]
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
        "Only clean continuous freestyle laps count: drills, mixed strokes, distance corrections and laps "
        "with a possible missed length are left out.",
    ]
    result = {"activities_considered": len(activities), "per_activity": per_activity, "caveats": caveats}

    points = sorted(best_by_distance.values(), key=lambda x: x["distance_m"])
    fit = None
    if len(points) >= 2 and points[-1]["distance_m"] >= MIN_FIT_LONGEST_EFFORT_M:
        fit = _critical_speed_fit(points)
        if fit:
            fit["efforts_used"] = points
            result["critical_speed_fit"] = fit

    best = _best_riegel_effort(all_efforts)
    if best:
        riegel = {"exponent": RIEGEL_EXPONENT, "exponent_range": list(RIEGEL_RANGE),
                  "source_effort": best, **_riegel_estimate(best)}
        result["riegel_extrapolation"] = riegel
        if best["distance_m"] < 150:
            caveats.append("The best effort is only 100 m: short efforts overestimate CSS (studies report up to "
                           "about 9% too fast). A 150-200 m effort gives a sounder estimate.")

    if fit:
        result.update(status="estimated", method_used="critical_speed_fit",
                      css_seconds_per_100m=fit["css_seconds_per_100m"], css_pace=fit["css_pace"])
        if fit["points"] == 2:
            caveats.append("Only two distances: the fit passes through both exactly, so r_squared says nothing.")
        if fit["d_prime_m"] < 0:
            caveats.append("D' is negative: the short efforts were relatively slow, so CS is overestimated.")
    elif best:
        result.update(status="estimated", method_used="riegel_extrapolation",
                      css_seconds_per_100m=riegel["css_seconds_per_100m"], css_pace=riegel["css_pace"],
                      css_range_pace=riegel["range_pace"])
        caveats.append(f"Riegel exponent {RIEGEL_EXPONENT} (range {RIEGEL_RANGE[0]}-{RIEGEL_RANGE[1]}): 1.03 comes from "
                       "swimming world records; recreational swimmers fade more. The range shows what that choice changes.")
    else:
        result.update(status="insufficient_data",
                      message=f"No clean continuous freestyle lap of {MIN_CSS_EFFORT_M} m or more was found.")
    return result
