"""Pool workout construction with explicit, account-verified Garmin DTO IDs."""
import math
from copy import deepcopy
from garminconnect.workout import SwimmingWorkout

from garmin_mcp.swim_enums import (
    EQUIPMENT_TYPES, MAX_WATCH_CSS_OFFSET_S, STROKE_TYPES, SWIM_CSS_OFFSET_TARGET, SWIM_INSTRUCTION_TARGET, drill_block, effort_instruction_id, equipment_block,
    stroke_block,
)

METER = {"unitId": 1, "unitKey": "meter", "factor": 100}
SPORT = {"sportTypeId": 4, "sportTypeKey": "swimming"}
PACE_TARGET = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"}
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}

# Kept as aliases so older imports keep working; the maps live in swim_enums.
STROKES = STROKE_TYPES
EQUIPMENT = EQUIPMENT_TYPES

# Builder-only step fields. They are turned into Garmin fields and removed
# before upload.
SHORTHAND_FIELDS = ("pace_seconds_per_100m", "css_percent", "css_offset_seconds", "apply_css",
                    "stroke", "equipment", "drill_type", "effort", "watch_css_offset_seconds")


def _positive(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be a finite positive number, got {value!r}")
    return float(value)


def _pair(value, label):
    """A number or a [a, b] range, as a sorted (low, high) tuple."""
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise ValueError(f"{label} range must have exactly two values")
        a, b = (_positive(v, label) for v in value)
        return (min(a, b), max(a, b))
    v = _positive(value, label)
    return (v, v)


def css_speed(css_seconds_per_100m, percent=100.0):
    """Speed in m/s for a percentage of CSS speed (70 = 70% of CSS speed)."""
    return percent / 100.0 * 100.0 / css_seconds_per_100m


def _is_unset_target(step):
    target = step.get("targetType")
    if target is None:
        return True
    if not isinstance(target, dict):
        return False
    return target.get("workoutTargetTypeId") in (None, 1) and target.get("workoutTargetTypeKey") in (None, "no.target")


def _apply_shorthands(step, path, css_seconds_per_100m):
    """Turn builder shorthands into Garmin fields on one executable step."""
    if "stroke" in step:
        if "strokeType" in step:
            raise ValueError(f"{path}: give stroke or strokeType, not both")
        step["strokeType"] = stroke_block(step.pop("stroke"))
    if "equipment" in step:
        if "equipmentType" in step:
            raise ValueError(f"{path}: give equipment or equipmentType, not both")
        step["equipmentType"] = equipment_block(step.pop("equipment"))

    if "drill_type" in step:
        if "drillType" in step:
            raise ValueError(f"{path}: give drill_type or drillType, not both")
        step["drillType"] = drill_block(step.pop("drill_type"))
        step.setdefault("strokeType", stroke_block("drill"))

    effort = step.pop("effort", None)
    watch_offset = step.pop("watch_css_offset_seconds", None)
    if effort is not None and watch_offset is not None:
        raise ValueError(f"{path}: give effort or watch_css_offset_seconds, not both")
    if effort is not None or watch_offset is not None:
        name = "effort" if effort is not None else "watch_css_offset_seconds"
        if step.get("secondaryTargetType") is not None:
            raise ValueError(f"{path}: give {name} or secondaryTargetType, not both")
        if any(step.get(f) is not None for f in ("pace_seconds_per_100m", "css_percent", "css_offset_seconds")):
            raise ValueError(f"{path}: {name} is the step's target; do not combine it with a pace shorthand")
        if not _is_unset_target(step):
            raise ValueError(f"{path}: {name} cannot be combined with an explicit targetType")
        if effort is not None:
            step["secondaryTargetType"] = dict(SWIM_INSTRUCTION_TARGET)
            step["secondaryTargetValueOne"] = effort_instruction_id(effort)
        else:
            if isinstance(watch_offset, bool) or not isinstance(watch_offset, (int, float)) or \
                    not math.isfinite(watch_offset):
                raise ValueError(f"{path}.watch_css_offset_seconds must be a number of seconds per 100 m")
            if abs(watch_offset) > MAX_WATCH_CSS_OFFSET_S:
                raise ValueError(f"{path}.watch_css_offset_seconds must be within ±{MAX_WATCH_CSS_OFFSET_S} s/100 m")
            step["secondaryTargetType"] = dict(SWIM_CSS_OFFSET_TARGET)
            step["secondaryTargetValueOne"] = float(watch_offset)
            step["secondaryTargetValueTwo"] = 0.0
        if not isinstance(step.pop("apply_css", True), bool):
            raise ValueError(f"{path}.apply_css must be true or false")
        step.setdefault("targetType", dict(NO_TARGET))
        return

    pace = step.pop("pace_seconds_per_100m", None)
    percent = step.pop("css_percent", None)
    offset = step.pop("css_offset_seconds", None)
    apply_css = step.pop("apply_css", True)
    if not isinstance(apply_css, bool):
        raise ValueError(f"{path}.apply_css must be true or false")
    given = [n for n, v in (("pace_seconds_per_100m", pace), ("css_percent", percent),
                            ("css_offset_seconds", offset)) if v is not None]
    if len(given) > 1:
        raise ValueError(f"{path}: give only one of {given}, not both")
    explicit = bool(given)
    if explicit and not _is_unset_target(step):
        raise ValueError(f"{path}: a pace shorthand cannot be combined with an explicit targetType")
    is_distance = (step.get("endCondition") or {}).get("conditionTypeId") == 3 or \
        (step.get("endCondition") or {}).get("conditionTypeKey") == "distance"

    speeds = None
    if pace is not None:
        slow_pace, fast_pace = _pair(pace, f"{path}.pace_seconds_per_100m")[::-1]
        speeds = (100.0 / slow_pace, 100.0 / fast_pace)
    elif percent is not None:
        if css_seconds_per_100m is None:
            raise ValueError(f"{path}.css_percent needs css_seconds_per_100m on the workout")
        low, high = _pair(percent, f"{path}.css_percent")
        if low < 20 or high > 200:
            raise ValueError(f"{path}.css_percent must be between 20 and 200 (percent of CSS speed, "
                             "e.g. 95, not 0.95)")
        speeds = (css_speed(css_seconds_per_100m, low), css_speed(css_seconds_per_100m, high))
    elif offset is not None:
        if css_seconds_per_100m is None:
            raise ValueError(f"{path}.css_offset_seconds needs css_seconds_per_100m on the workout")
        offsets = offset if isinstance(offset, (list, tuple)) else [offset, offset]
        if len(offsets) != 2 or any(isinstance(o, bool) or not isinstance(o, (int, float))
                                    or not math.isfinite(o) for o in offsets):
            raise ValueError(f"{path}.css_offset_seconds must be a number or a [a, b] pair of seconds")
        paces = sorted(css_seconds_per_100m + o for o in offsets)
        if paces[0] <= 0:
            raise ValueError(f"{path}.css_offset_seconds makes the pace zero or negative")
        speeds = (100.0 / paces[1], 100.0 / paces[0])
    elif css_seconds_per_100m is not None and apply_css and is_distance and _is_unset_target(step):
        speeds = (css_speed(css_seconds_per_100m),) * 2

    if speeds is not None:
        # Garmin stores pace.zone as speeds in m/s, slower first.
        step["targetType"] = dict(PACE_TARGET)
        step["targetValueOne"], step["targetValueTwo"] = speeds
    else:
        step.setdefault("targetType", dict(NO_TARGET))


def build_swim_json(name, steps, pool_length_m=25, css_seconds_per_100m=None, description=None, warnings=None):
    """Validate with SwimmingWorkout while overriding its incorrect sport default.

    CSS is an absolute pace (seconds per 100 m), not an offset from the
    device's configured CSS. It becomes the default pace target for distance
    steps that have no target of their own; an explicit no.target counts as
    none, so set apply_css false to keep a step without a pace target. A step
    keeps any other targetType of its own,
    and can set pace_seconds_per_100m (absolute, number or [fast, slow]) or
    css_percent (percent of CSS speed, number or range) or css_offset_seconds
    (seconds per 100 m added to CSS, number or range; +5 = 5 s slower)
    instead. Set apply_css false on a distance step to leave it without a
    pace target. drill_type (kick, pull, drill) sets a drillType block and,
    unless given, stroke drill. effort (a percentage such as 70, or a name
    such as "moderate") sets Garmin's swim instruction instead of a pace;
    such a step never gets the CSS default. watch_css_offset_seconds (+5 =
    5 s/100 m slower, -3 = faster) targets the CSS set on the watch instead
    of an absolute pace, so it follows the watch when CSS changes.

    Non-fatal findings (unknown stroke IDs, lint warnings) are appended to
    warnings when a list is given.
    """
    for value, label in ((pool_length_m, "Pool length"), (css_seconds_per_100m, "CSS pace")):
        if value is not None:
            _positive(value, label)
    if not isinstance(name, str) or not name.strip() or not steps:
        raise ValueError("Name and steps are required")
    if description is not None and not isinstance(description, str):
        raise ValueError("description must be a string")

    def clone(items):
        result = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"Each step must be an object, got {item!r}")
            step = deepcopy(item)
            if "workoutSteps" in step:
                step["workoutSteps"] = clone(step["workoutSteps"])
            result.append(step)
        return result
    steps = clone(steps)

    def assign(items, order=1, path="steps"):
        for i, step in enumerate(items):
            p = f"{path}[{i}]"
            step["stepOrder"] = order
            order += 1
            if step.get("type") == "RepeatGroupDTO":
                stray = [f for f in SHORTHAND_FIELDS if f in step]
                if stray:
                    raise ValueError(f"{p}: {stray} belong on the steps inside the repeat")
                order = assign(step.get("workoutSteps", []), order, p + ".workoutSteps")
            else:
                step.setdefault("type", "ExecutableStepDTO")
                _apply_shorthands(step, p, css_seconds_per_100m)
        return order
    assign(steps)

    fields = dict(workoutName=name, sportType=SPORT, estimatedDurationInSecs=0,
                  poolLength=pool_length_m, poolLengthUnit=METER,
                  workoutSegments=[{"segmentOrder": 1, "sportType": SPORT, "workoutSteps": steps}])
    if description:
        fields["description"] = description
    workout = SwimmingWorkout(**fields).to_dict()
    if description:
        workout["description"] = description
    from garmin_mcp.workouts import _normalize_workout_steps, _validate_end_condition_steps, _validate_target_type_steps
    from garmin_mcp.workout_analysis import analyze_workout
    _normalize_workout_steps(workout, warnings)
    _validate_end_condition_steps(workout)
    _validate_target_type_steps(workout)
    result = analyze_workout(workout)
    if not result["valid"]:
        raise ValueError(str([x for x in result["issues"] if x["severity"] == "error"]))
    if warnings is not None:
        seen = set(warnings)
        for found in result["issues"]:
            text = f"{found['path']}: {found['message']}"
            if found["severity"] == "warning" and text not in seen:
                warnings.append(text)
    return workout


def distance_step(distance, kind="interval", stroke=6, equipment=None):
    step = {"type": "ExecutableStepDTO",
            "stepType": {"stepTypeId": {"warmup": 1, "interval": 3, "cooldown": 2, "recovery": 4}[kind], "stepTypeKey": kind},
            "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"}, "endConditionValue": distance,
            "preferredEndConditionUnit": METER, "strokeType": stroke_block(stroke)}
    if equipment is not None:
        step["equipmentType"] = equipment_block(equipment)
    return step


def rest_step(seconds=None):
    """Time rest, or a lap-button rest when seconds is None."""
    if seconds is None:
        return {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
                "endCondition": {"conditionTypeId": 1, "conditionTypeKey": "lap.button"}}
    return {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
            "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"}, "endConditionValue": seconds}


def repeat(n, steps):
    return {"type": "RepeatGroupDTO", "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
            "numberOfIterations": n, "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
            "endConditionValue": n, "workoutSteps": steps}


def pool_template():
    drill = distance_step(50, stroke=4, equipment=2)
    drill["description"] = "50 m drill with kickboard"
    return build_swim_json("Pool 1000 m", [distance_step(200, "warmup"),
        repeat(2, [drill, distance_step(50), rest_step(20)]), repeat(4, [distance_step(100), rest_step(20)]),
        distance_step(200, "cooldown")])
