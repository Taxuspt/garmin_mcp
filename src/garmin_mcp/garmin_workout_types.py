"""Garmin's workout dictionaries: every ID/key pair a workout DTO can use.

Snapshot of GET /workout-service/workout/types (the endpoint behind
get_workout_types and garminconnect's get_workout_types()) as returned on
2026-12-23. Every ID that was also read back from stored workouts on a real
account matches it: strokes 0-6, equipment 0-5, step types 1-6, end
conditions 1-3 and 7, targets 1, 2, 4 and 6.

The validators use these maps so that a wrong ID/key pair is caught before
upload and a missing key is filled in. An ID outside the snapshot is uploaded
with a warning, because Garmin adds entries over time; get_workout_types
reports the differences between the live list and this snapshot.
"""

SNAPSHOT_DATE = "2026-12-28"

STEP_TYPES = {
    1: "warmup", 2: "cooldown", 3: "interval", 4: "recovery",
    5: "rest", 6: "repeat", 7: "other", 8: "main",
}

# displayOrder differs from the ID for sports, so it is not derived.
SPORT_TYPES = {
    1: "running", 2: "cycling", 3: "other", 4: "swimming", 5: "strength_training",
    6: "cardio_training", 7: "yoga", 8: "pilates", 9: "hiit", 10: "multi_sport",
    11: "mobility", 13: "rucking",
}

CONDITION_TYPES = {
    1: "lap.button", 2: "time", 3: "distance", 4: "calories", 5: "power",
    6: "heart.rate", 7: "iterations", 8: "fixed.rest", 9: "fixed.repetition",
    10: "reps", 11: "training.peaks.tss", 12: "repetition.time",
    13: "time.at.valid.cda", 14: "power.last.lap", 15: "max.power.last.lap",
    16: "repetition.swim.css.offset", 17: "velocity.loss", 18: "custom.velocity",
    19: "vbt.velocity.zone", 20: "velocity.min", 21: "peak.velocity.min",
    22: "peak.velocity.loss", 23: "custom.peak.velocity", 24: "power.loss",
}

INTENSITY_TYPES = {1: "active", 2: "rest", 3: "warmup", 4: "cooldown"}

TARGET_TYPES = {
    1: "no.target", 2: "power.zone", 3: "cadence", 4: "heart.rate.zone",
    5: "speed.zone", 6: "pace.zone", 7: "grade", 8: "heart.rate.lap",
    9: "power.lap", 10: "power.3s", 11: "power.10s", 12: "power.30s",
    13: "speed.lap", 14: "swim.stroke", 15: "resistance", 16: "power.curve",
    17: "swim.css.offset", 18: "swim.instruction", 19: "instruction",
    20: "velocity.loss", 21: "custom.velocity", 22: "vbt.velocity.zone",
    23: "power.loss", 24: "velocity.min", 25: "peak.velocity.min",
    26: "peak.velocity.loss", 27: "custom.peak.velocity", 28: "reps",
}

STROKE_TYPES = {
    0: None,                        # not set: the swimmer chooses
    1: "any_stroke",
    2: "backstroke",
    3: "breaststroke",
    4: "drill",
    5: "fly",
    6: "free",
    7: "individual_medley",
    8: "mixed",
    9: "individual_medley_by_round",
    10: "reverse_individual_medley_by_round",
}

EQUIPMENT_TYPES = {0: None, 1: "fins", 2: "kickboard", 3: "paddles", 4: "pull_buoy", 5: "snorkel"}

DRILL_TYPES = {1: "kick", 2: "pull", 3: "drill"}

SWIM_INSTRUCTION_TYPES = {
    1: "recovery", 2: "very_easy", 3: "easy", 4: "moderate", 5: "hard",
    6: "very_hard", 7: "all_out", 8: "fast", 9: "ascend", 10: "descend",
}

# Live response key -> (id field, key field, bundled map)
LIVE_LISTS = {
    "workoutStepTypes": ("stepTypeId", "stepTypeKey", STEP_TYPES),
    "workoutSportTypes": ("sportTypeId", "sportTypeKey", SPORT_TYPES),
    "workoutConditionTypes": ("conditionTypeId", "conditionTypeKey", CONDITION_TYPES),
    "workoutIntensityTypes": ("intensityTypeId", "intensityTypeKey", INTENSITY_TYPES),
    "workoutTargetTypes": ("workoutTargetTypeId", "workoutTargetTypeKey", TARGET_TYPES),
    "workoutEquipmentTypes": ("equipmentTypeId", "equipmentTypeKey", EQUIPMENT_TYPES),
    "workoutStrokeTypes": ("strokeTypeId", "strokeTypeKey", STROKE_TYPES),
    "workoutSwimInstructionTypes": ("instructionTypeId", "instructionTypeKey", SWIM_INSTRUCTION_TYPES),
    "workoutDrillTypes": ("drillTypeId", "drillTypeKey", DRILL_TYPES),
}


def compare_with_live(live: dict) -> dict:
    """Differences between Garmin's live dictionaries and this snapshot."""
    differences = {}
    for list_name, (id_field, key_field, bundled) in LIVE_LISTS.items():
        entries = live.get(list_name) if isinstance(live, dict) else None
        if not isinstance(entries, list):
            continue
        live_map = {e.get(id_field): e.get(key_field) for e in entries if isinstance(e, dict)}
        known = {k: v for k, v in bundled.items() if v is not None}
        added = {i: k for i, k in live_map.items() if i not in known}
        removed = {i: k for i, k in known.items() if i not in live_map}
        changed = {i: {"bundled": known[i], "live": k} for i, k in live_map.items()
                   if i in known and known[i] != k}
        if added or removed or changed:
            differences[list_name] = {"added": added, "removed": removed, "changed": changed}
    return differences
