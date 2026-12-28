"""
Workout template resources for Garmin MCP Server

Provides MCP resources with valid workout JSON structures that clients can
read and use as templates for creating custom workouts via upload_workout.
"""
import json

from garmin_mcp import garmin_workout_types, swim_enums

# =============================================================================
# WORKOUT TEMPLATES
# =============================================================================

SIMPLE_RUN_TEMPLATE = {
    "workoutName": "Simple Run",
    "description": "Basic run workout: warmup, run, cooldown",
    "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
    "workoutSegments": [{
        "segmentOrder": 1,
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSteps": [
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                "description": "Warmup 5 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 300.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 2,
                "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                "description": "Run 20 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 1200.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 3,
                "stepType": {"stepTypeId": 2, "stepTypeKey": "cooldown"},
                "description": "Cooldown 5 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 300.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            }
        ]
    }]
}

INTERVAL_RUNNING_TEMPLATE = {
    "workoutName": "Interval Run",
    "description": "Interval workout with repeat groups: warmup, 6x(400m fast + 2min recovery), cooldown",
    "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
    "workoutSegments": [{
        "segmentOrder": 1,
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSteps": [
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                "description": "Warmup 10 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            },
            {
                "type": "RepeatGroupDTO",
                "stepOrder": 2,
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": 6,
                "smartRepeat": False,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": 6.0,
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 3,
                        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                        "description": "Fast 400m",
                        "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"},
                        "endConditionValue": 400.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 4,
                        "stepType": {"stepTypeId": 4, "stepTypeKey": "recovery"},
                        "description": "Recovery 2 min",
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 120.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
                    }
                ]
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 5,
                "stepType": {"stepTypeId": 2, "stepTypeKey": "cooldown"},
                "description": "Cooldown 10 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            }
        ]
    }]
}

TEMPO_RUN_TEMPLATE = {
    "workoutName": "Tempo Run",
    "description": "Tempo workout: warmup, 20min at tempo pace (HR zone 4), cooldown",
    "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
    "workoutSegments": [{
        "segmentOrder": 1,
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSteps": [
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                "description": "Warmup 10 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 2,
                "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                "description": "Tempo 20 min - HR Zone 4",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 1200.0,
                "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                "zoneNumber": 4
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 3,
                "stepType": {"stepTypeId": 2, "stepTypeKey": "cooldown"},
                "description": "Cooldown 10 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 600.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            }
        ]
    }]
}

STRENGTH_CIRCUIT_TEMPLATE = {
    "workoutName": "Strength Circuit",
    "description": "Warmup, 3 sets of bench press (10 reps) and pull-ups (8 reps) with 2 min rest, cooldown",
    "sportType": {"sportTypeId": 5, "sportTypeKey": "strength_training"},
    "workoutSegments": [{
        "segmentOrder": 1,
        "sportType": {"sportTypeId": 5, "sportTypeKey": "strength_training"},
        "workoutSteps": [
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 1,
                "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup"},
                "description": "Warmup 5 min",
                "endCondition": {"conditionTypeId": 1, "conditionTypeKey": "lap.button"},
                "endConditionValue": 10.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                "category": "CARDIO",
                "exerciseName": ""
            },
            {
                "type": "RepeatGroupDTO",
                "stepOrder": 2,
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": 3,
                "smartRepeat": False,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": 3.0,
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 3,
                        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                        "description": "Bench Press 10 reps",
                        "endCondition": {"conditionTypeId": 10, "conditionTypeKey": "reps"},
                        "endConditionValue": 10.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                        "category": "BENCH_PRESS",
                        "exerciseName": "BARBELL_BENCH_PRESS"
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 4,
                        "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
                        "description": "Rest 2 min",
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 120.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
                    }
                ]
            },
            {
                "type": "RepeatGroupDTO",
                "stepOrder": 5,
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": 3,
                "smartRepeat": False,
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": 3.0,
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 6,
                        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                        "description": "Pull-ups 8 reps",
                        "endCondition": {"conditionTypeId": 10, "conditionTypeKey": "reps"},
                        "endConditionValue": 8.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
                        "category": "PULL_UP",
                        "exerciseName": "PULL_UP"
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 7,
                        "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
                        "description": "Rest 2 min",
                        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                        "endConditionValue": 120.0,
                        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
                    }
                ]
            },
            {
                "type": "ExecutableStepDTO",
                "stepOrder": 8,
                "stepType": {"stepTypeId": 2, "stepTypeKey": "cooldown"},
                "description": "Cooldown stretch 5 min",
                "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                "endConditionValue": 300.0,
                "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
            }
        ]
    }]
}

# Reference documentation for workout structure
WORKOUT_STRUCTURE_REFERENCE = {
    "description": "Reference guide for Garmin workout JSON structure",
    "step_types": {
        "ExecutableStepDTO": "Regular workout step (warmup, interval, cooldown, recovery, rest)",
        "RepeatGroupDTO": (
            "Repeat group containing nested steps with numberOfIterations. Give it "
            "stepType 6 (repeat) and endCondition 7 (iterations) with "
            "endConditionValue equal to numberOfIterations."
        )
    },
    "stepOrder": (
        "One depth-first counter over the whole workout (1, 2, 3, ...). A "
        "RepeatGroupDTO takes the next number and its nested steps continue the "
        "count from there (group 2, children 3 and 4, next top-level step 5). "
        "Never restart at 1 inside a group."
    ),
    "stepType_values": {
        "1": {"stepTypeKey": "warmup", "description": "Warmup phase"},
        "2": {"stepTypeKey": "cooldown", "description": "Cooldown phase"},
        "3": {"stepTypeKey": "interval", "description": "Work/effort interval (use for exercises in strength workouts)"},
        "4": {"stepTypeKey": "recovery", "description": "Recovery between intervals (active recovery)"},
        "5": {"stepTypeKey": "rest", "description": "Complete rest (use for rest between sets in strength workouts)"},
        "6": {"stepTypeKey": "repeat", "description": "Repeat group step type (used internally by RepeatGroupDTO)"}
    },
    "endCondition_values": {
        "1": {"conditionTypeKey": "lap.button", "description": "Manual lap press (use for warmup/cooldown in strength workouts)"},
        "2": {"conditionTypeKey": "time", "description": "Duration in seconds"},
        "3": {"conditionTypeKey": "distance", "description": "Distance in meters"},
        "4": {"conditionTypeKey": "calories", "description": "Calories in kcal"},
        "5": {"conditionTypeKey": "power", "description": "Power in watts"},
        "6": {"conditionTypeKey": "heart.rate", "description": "Heart rate in bpm"},
        "7": {"conditionTypeKey": "iterations", "description": "Number of iterations (used internally by RepeatGroupDTO)"},
        "8": {"conditionTypeKey": "fixed.rest", "description": "Fixed rest duration"},
        "9": {"conditionTypeKey": "fixed.repetition", "description": "Fixed repetition count"},
        "10": {"conditionTypeKey": "reps", "description": "Number of repetitions (use for strength exercises)"},
        "11": {"conditionTypeKey": "training.peaks.tss", "description": "TrainingPeaks TSS"}
    },
    "targetType_values": {
        "1": {"workoutTargetTypeKey": "no.target", "description": "No specific target"},
        "2": {"workoutTargetTypeKey": "power.zone", "description": "Cycling power zone 1-7 (use zoneNumber; based on FTP %), or a custom % FTP range (targetValueOne/targetValueTwo as percentages with targetValueUnit {\"unitKey\": \"percent\"}). Do NOT use for absolute watt targets."},
        "4": {"workoutTargetTypeKey": "heart.rate.zone", "description": "Heart rate zone (use zoneNumber 1-5 for named zones, or targetValueOne/targetValueTwo for custom bpm range)"},
        "6 (running/swim)": {
            "workoutTargetTypeKey": "pace.zone",
            "description": (
                "Pace zone for running or swimming (use zoneNumber, or "
                "step-level targetValueOne/targetValueTwo in m/s for a "
                "custom range)"
            ),
        },
        "6 (cycling)": {"workoutTargetTypeKey": "power.between", "description": "Cycling absolute watt range (use targetValueOne=low_watts, targetValueTwo=high_watts). Use this instead of power.zone when targeting specific watts, NOT zone numbers."}
    },
    "sportType_values": {
        "1": {"sportTypeKey": "running"},
        "2": {"sportTypeKey": "cycling"},
        "3": {"sportTypeKey": "other"},
        "4": {"sportTypeKey": "swimming"},
        "5": {"sportTypeKey": "strength_training"},
        "6": {"sportTypeKey": "cardio_training"},
        "7": {"sportTypeKey": "yoga"},
        "8": {"sportTypeKey": "pilates"},
        "9": {"sportTypeKey": "hiit"},
        "11": {"sportTypeKey": "mobility"},
        "12": {"sportTypeKey": "walking"},
        "13": {"sportTypeKey": "rucking"}
    },
    "strength_training_fields": {
        "description": "Additional fields for strength training workout steps (ExecutableStepDTO)",
        "category": "Exercise category (e.g., BENCH_PRESS, PULL_UP, CURL, SHOULDER_PRESS, ROW, SQUAT, DEADLIFT, TRICEPS_EXTENSION, PLANK, LUNGE, CARDIO)",
        "exerciseName": "Specific exercise name (e.g., BARBELL_BENCH_PRESS, PULL_UP, DUMBBELL_BICEPS_CURL, DUMBBELL_SHOULDER_PRESS, BENT_OVER_ROW_WITH_DUMBELL, BODY_WEIGHT_DIP)",
        "weightValue": "Weight value as number (e.g., 24.0)",
        "weightUnit": "Weight unit object: {\"unitId\": 8, \"unitKey\": \"kilogram\", \"factor\": 1000.0}"
    }
}


WORKOUT_STRUCTURE_REFERENCE["swimming_fields"] = {
    "sportType": {"sportTypeId": 4, "sportTypeKey": "swimming"},
    "poolLength": "Set on workout only; segment-level values are discarded by Garmin.",
    "poolLengthUnit": {"unitId": 1, "unitKey": "meter", "factor": 100},
    "distance": "endCondition ID 3 / distance; endConditionValue in meters; preferredEndConditionUnit uses the meter object above.",
    "lap_rest": {"endCondition": {"conditionTypeId": 1, "conditionTypeKey": "lap.button"}, "endConditionValue": None},
    **swim_enums.reference(),
    "garmin_dictionary": ("Every ID/key map (steps, sports, end conditions, targets, strokes, equipment, drill and "
                          "swim instruction types) is Garmin's own list, snapshot " + garmin_workout_types.SNAPSHOT_DATE +
                          "; get_workout_types shows the live list and any differences."),
    "css": ("create_swim_workout css_seconds_per_100m is an absolute pace: 120 becomes pace.zone ID 6 at 0.833333 m/s "
            "on distance steps that have no target of their own. A step's own targetType is never overwritten."),
    "step_shorthands": {
        "pace_seconds_per_100m": "Absolute pace, number or [fast, slow] range; becomes pace.zone speeds.",
        "css_percent": "Percent of CSS speed (not effort), number or range: 70 at CSS 120 s = 120/0.70 = 171 s/100 m. Needs css_seconds_per_100m.",
        "css_offset_seconds": "Seconds per 100 m added to CSS, number or range: +5 at CSS 115 s = 120 s/100 m. Needs css_seconds_per_100m.",
        "watch_css_offset_seconds": ("Seconds per 100 m from the CSS set on the watch (swim.css.offset): "
                                     "+5 slower, -3 faster. No css_seconds_per_100m needed; follows the watch's CSS."),
        "apply_css": "false keeps a distance step without the CSS default.",
        "drill_type": "kick, pull or drill; sets drillType and, unless given, stroke drill (4).",
        "effort": ("Perceived effort for prescriptions like '@70%': a percentage (60 easy, 70 moderate, 80 hard, "
                   "85 very hard, 90+ all out) or a name. Writes Garmin's swim.instruction secondary target; "
                   "no pace alerts, no CSS default."),
        "stroke": "Name or ID instead of a strokeType block (free, back, breast, fly, drill, any, im, mixed).",
        "equipment": "Name or ID instead of an equipmentType block (fins, kickboard, paddles, pull_buoy, snorkel).",
    },
    "pace_zone_values": "targetValueOne is the slower speed, targetValueTwo the faster, both in m/s.",
    "estimates": ("Garmin estimated_distance_meters has matched distance + 1 m per second of rest on stored pool workouts; "
                  "total_distance_m sums distance steps only."),
}


def register_resources(app):
    """Register workout template resources with the MCP server app"""

    @app.resource("workout://templates/swim-pool")
    async def get_swim_pool_template() -> str:
        """1000 m pool workout with drills, repetitions, strokes and rests."""
        from garmin_mcp.swimming import pool_template
        return json.dumps(pool_template(), indent=2)

    @app.resource("workout://templates/simple-run")
    async def get_simple_run_template() -> str:
        """Simple run workout template (warmup, run, cooldown)

        A basic running workout structure suitable for easy runs.
        Modify the endConditionValue to adjust durations.
        """
        return json.dumps(SIMPLE_RUN_TEMPLATE, indent=2)

    @app.resource("workout://templates/interval-running")
    async def get_interval_template() -> str:
        """Interval running workout template with repeat groups

        Demonstrates RepeatGroupDTO for interval training.
        Includes 6x400m intervals with 2min recovery.
        """
        return json.dumps(INTERVAL_RUNNING_TEMPLATE, indent=2)

    @app.resource("workout://templates/tempo-run")
    async def get_tempo_template() -> str:
        """Tempo run workout template with heart rate zone target

        Demonstrates targeting a specific heart rate zone.
        20min tempo block at HR zone 4.
        """
        return json.dumps(TEMPO_RUN_TEMPLATE, indent=2)

    @app.resource("workout://templates/strength-circuit")
    async def get_strength_template() -> str:
        """Strength training circuit template

        Warmup, 3 sets of bench press (10 reps) and 3 sets of pull-ups (8 reps),
        with 2 min rest after each set, then cooldown.
        """
        return json.dumps(STRENGTH_CIRCUIT_TEMPLATE, indent=2)

    @app.resource("workout://reference/structure")
    async def get_structure_reference() -> str:
        """Reference guide for workout JSON structure

        Documents valid values for step types, conditions, targets, and sports.
        Use this to understand what values are valid in workout definitions.
        """
        return json.dumps(WORKOUT_STRUCTURE_REFERENCE, indent=2)

    return app
