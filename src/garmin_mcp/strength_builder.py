"""Structured strength sessions: warmup, rounds of several exercises, cooldown.

create_strength_workout emits one exercise per step with its own rest. Home and
gym sessions are usually circuits instead: two to four exercises done back to
back, a rest at the end of each round, some steps by time (planks, carries) and
a load on others. build_strength_session_json builds that shape in the same
DTO format Garmin Connect's own editor saves.
"""
from typing import Any, Dict, List, Optional

KILOGRAM = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
STRENGTH = {"sportTypeId": 5, "sportTypeKey": "strength_training"}
MAX_ROUNDS = 50


def _positive_number(value: Any, field: str, where: str, integer: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{where}: {field} must be a positive number")
    if integer and int(value) != value:
        raise ValueError(f"{where}: {field} must be a whole number")
    return float(value)


def _text(value: Any, field: str, where: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: {field} must be a non-empty string")
    return value.strip()


def _timed_step(step_type_id: int, key: str, seconds: Any, description: Optional[str], where: str) -> dict:
    step = {
        "type": "ExecutableStepDTO",
        "stepType": {"stepTypeId": step_type_id, "stepTypeKey": key},
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": _positive_number(seconds, "seconds", where),
        "targetType": dict(NO_TARGET),
    }
    if description:
        step["description"] = description
    return step


def _exercise_step(ex: Dict[str, Any], where: str) -> dict:
    if not isinstance(ex, dict):
        raise ValueError(f"{where}: expected an object")
    reps, seconds = ex.get("reps"), ex.get("seconds")
    if (reps is None) == (seconds is None):
        raise ValueError(f"{where}: give exactly one of reps or seconds")
    per_side = ex.get("per_side", False)
    if not isinstance(per_side, bool):
        raise ValueError(f"{where}: per_side must be true or false")
    factor = 2 if per_side else 1

    as_text = ex.get("as_text", False)
    if not isinstance(as_text, bool):
        raise ValueError(f"{where}: as_text must be true or false")
    identifier = None if as_text else _text(ex.get("exercise_name"), "exercise_name", where)
    category = None if as_text else _text(ex.get("category"), "category", where)
    name = _text(ex.get("name"), "name", where)
    description = _text(ex.get("description"), "description", where)
    band = _text(ex.get("band"), "band", where)

    if reps is not None:
        amount = _positive_number(reps, "reps", where, integer=True)
        condition = {"conditionTypeId": 10, "conditionTypeKey": "reps"}
        summary = f"{int(amount)} reps"
    else:
        amount = _positive_number(seconds, "seconds", where)
        condition = {"conditionTypeId": 2, "conditionTypeKey": "time"}
        summary = f"{amount:g} s"
    if per_side:
        summary += " per side"

    if name:
        # Catalog queries are often lowercase ("goblet squat"); the watch shows
        # this text, so start it with a capital and leave the rest as typed.
        name = name[:1].upper() + name[1:]
    label = description or name or (identifier.replace("_", " ").capitalize() if identifier else None)
    if not label:
        raise ValueError(f"{where}: give exercise_name, name or description")
    if not description:
        label = f"{label}: {summary}"
    # Garmin has no field for band resistance; keep it where the watch shows it.
    if band:
        label = f"{label} [band {band}]"

    step = {
        "type": "ExecutableStepDTO",
        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
        "description": label,
        "endCondition": condition,
        "endConditionValue": amount * factor,
        "targetType": dict(NO_TARGET),
    }
    if category:
        step["category"] = category.upper()
    if identifier:
        step["exerciseName"] = identifier.upper()
    if ex.get("weight_kg") is not None:
        step["weightValue"] = _positive_number(ex["weight_kg"], "weight_kg", where)
        step["weightUnit"] = dict(KILOGRAM)
    return step


def _number_steps(steps: List[dict], start: int = 1) -> int:
    order = start
    for step in steps:
        step["stepOrder"] = order
        order += 1
        if "workoutSteps" in step:
            order = _number_steps(step["workoutSteps"], order)
    return order


def iter_exercises(blocks: List[Dict[str, Any]]):
    """Yield (block_index, exercise_index, exercise) for every exercise."""
    for b, blk in enumerate(blocks or []):
        if isinstance(blk, dict):
            for e, ex in enumerate(blk.get("exercises") or []):
                yield b, e, ex


def build_strength_session_json(
    name: str,
    blocks: List[Dict[str, Any]],
    description: Optional[str] = None,
    warmup_seconds: Optional[float] = None,
    warmup_description: Optional[str] = None,
    cooldown_seconds: Optional[float] = None,
    cooldown_description: Optional[str] = None,
) -> dict:
    """Build a strength workout made of rounds.

    Each block is {"rounds", "rest_seconds", "exercises"}. A block with more
    than one round is a repeat group whose last step is the rest, so the rest
    comes at the end of every round, the last one included. A single-round
    block emits its exercises flat, followed by its rest.

    Each exercise has exactly one of reps or seconds; per_side doubles the
    value (Garmin counts one total); weight_kg sets the load; band is written
    into the description, since Garmin has no field for band resistance.
    category and exercise_name are Garmin catalog identifiers, sent as given.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-empty string")
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("blocks must be a non-empty list")

    steps: List[dict] = []
    if warmup_seconds is not None:
        steps.append(_timed_step(1, "warmup", warmup_seconds, _text(warmup_description, "warmup_description", "warmup"), "warmup"))

    for b, blk in enumerate(blocks):
        where = f"blocks[{b}]"
        if not isinstance(blk, dict):
            raise ValueError(f"{where}: expected an object")
        rounds = blk.get("rounds", 1)
        if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= MAX_ROUNDS:
            raise ValueError(f"{where}: rounds must be a whole number from 1 to {MAX_ROUNDS}")
        exercises = blk.get("exercises")
        if not isinstance(exercises, list) or not exercises:
            raise ValueError(f"{where}: exercises must be a non-empty list")
        rest = blk.get("rest_seconds", 0)
        if isinstance(rest, bool) or not isinstance(rest, (int, float)) or rest < 0:
            raise ValueError(f"{where}: rest_seconds must be a non-negative number")

        children = [_exercise_step(ex, f"{where}.exercises[{e}]") for e, ex in enumerate(exercises)]
        if rest > 0:
            children.append(_timed_step(5, "rest", rest, None, where))
        if rounds == 1:
            steps.extend(children)
        else:
            steps.append({
                "type": "RepeatGroupDTO",
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": rounds,
                "smartRepeat": False,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": float(rounds),
                "workoutSteps": children,
            })

    if cooldown_seconds is not None:
        steps.append(_timed_step(2, "cooldown", cooldown_seconds, _text(cooldown_description, "cooldown_description", "cooldown"), "cooldown"))
    _number_steps(steps)

    workout = {
        "workoutName": name.strip(),
        "sportType": dict(STRENGTH),
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": dict(STRENGTH),
            "workoutSteps": steps,
        }],
    }
    text = _text(description, "description", "workout")
    if text:
        workout["description"] = text
    return workout
