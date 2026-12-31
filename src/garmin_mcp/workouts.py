"""
Workout-related functions for Garmin Connect MCP Server
"""
import json
import sys
import datetime
from garmin_mcp.ids import validate_date as _validate_date, validate_id
from garmin_mcp.workout_analysis import analyze_workout
from garmin_mcp.swim_enums import ENUM_FIELDS, check_css_offset_target, check_enum_block, check_instruction_target
from garmin_mcp.garmin_workout_types import (
    CONDITION_TYPES, DRILL_TYPES, EQUIPMENT_TYPES, SPORT_TYPES, STEP_TYPES, STROKE_TYPES, SWIM_INSTRUCTION_TYPES,
    TARGET_TYPES,
    SNAPSHOT_DATE, compare_with_live,
)
from garmin_mcp.write_errors import WriteTracker
from typing import Any, Dict, List, Literal, Optional, Union

# The garmin_client will be set by the main file
garmin_client = None


def _schedule_response_id(response: Any) -> Optional[str]:
    """Preserve a calendar-entry ID when Garmin returns one, never a template ID.

    Adapted from PR #295. Parsing is optional: a successful POST with no JSON
    body remains successful. Only known response envelopes are traversed, not
    arbitrary nested workout objects whose ``id`` could name a template.
    """
    try:
        payload = response.json()
    except (ValueError, TypeError, AttributeError):
        return None

    def find(value, depth=0):
        if depth > 8:
            return None
        if isinstance(value, list):
            for item in value:
                found = find(item, depth + 1)
                if found is not None:
                    return found
            return None
        if not isinstance(value, dict):
            return None
        keys = ["workoutScheduleId", "scheduledWorkoutId", "scheduled_workout_id", "scheduleId"]
        if not any(key in value for key in ("workoutId", "workout_id")):
            keys.append("id")
        for key in keys:
            candidate = value.get(key)
            if isinstance(candidate, bool):
                continue
            if isinstance(candidate, int) or (isinstance(candidate, str) and candidate.strip()):
                return str(candidate)
        for key in ("data", "result"):
            found = find(value.get(key), depth + 1)
            if found is not None:
                return found
        return None

    return find(payload)

END_CONDITION_TYPE_IDS = {key: ident for ident, key in CONDITION_TYPES.items()}
END_CONDITION_TYPE_KEYS = {
    condition_id: condition_key
    for condition_key, condition_id in END_CONDITION_TYPE_IDS.items()
}

# Garmin's full target dictionary (garmin_workout_types). Unknown target type
# IDs are allowed so a target Garmin adds later is not blocked.
KNOWN_TARGET_TYPE_IDS = {ident: frozenset([key]) for ident, key in TARGET_TYPES.items()}
# ID 6 is sport-context-dependent here:
#   - running / swimming: "pace.zone"
#   - cycling: "power.between" (absolute watt range, uses targetValueOne/targetValueTwo)
# Garmin's dictionary lists only "pace.zone" for ID 6.
KNOWN_TARGET_TYPE_IDS[6] = frozenset(["pace.zone", "power.between"])

# Reverse map: workoutTargetTypeKey -> workoutTargetTypeId (each key maps to exactly one ID).
KNOWN_TARGET_TYPE_KEYS = {
    key: target_id
    for target_id, keys in KNOWN_TARGET_TYPE_IDS.items()
    for key in keys
}

def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


_TARGET_FIELD_LAYOUTS = {
    'targetType': {
        'bounds': ('targetValueOne', 'targetValueTwo'),
        'zone': 'zoneNumber',
    },
    'secondaryTargetType': {
        'bounds': ('secondaryTargetValueOne', 'secondaryTargetValueTwo'),
        'zone': 'secondaryZoneNumber',
    },
}


def _iter_step_tree(step: dict, path: str):
    """Yield a workout step and every nested step with its request path."""
    if not isinstance(step, dict):
        raise ValueError(f"{path} must be an object")
    yield step, path
    nested_steps = step.get('workoutSteps', [])
    if not isinstance(nested_steps, list):
        raise ValueError(f"{path}.workoutSteps must be a list")
    for index, nested in enumerate(nested_steps):
        yield from _iter_step_tree(
            nested,
            f"{path}.workoutSteps[{index}]",
        )


def _iter_workout_steps(workout_data: dict):
    """Yield every workout step with a stable request path."""
    segments = workout_data.get('workoutSegments', [])
    if not isinstance(segments, list):
        raise ValueError("workoutSegments must be a list")
    for segment_index, segment in enumerate(segments):
        segment_path = f"workoutSegments[{segment_index}]"
        if not isinstance(segment, dict):
            raise ValueError(f"{segment_path} must be an object")
        steps = segment.get('workoutSteps', [])
        if not isinstance(steps, list):
            raise ValueError(f"{segment_path}.workoutSteps must be a list")
        for step_index, step in enumerate(steps):
            path = (
                f"workoutSegments[{segment_index}]"
                f".workoutSteps[{step_index}]"
            )
            yield from _iter_step_tree(step, path)


def _validate_nested_target_fields(step: dict, path: str) -> None:
    """Reject conflicting or ambiguous target fields before any repair."""
    for target_field, layout in _TARGET_FIELD_LAYOUTS.items():
        target_type = step.get(target_field)
        if not isinstance(target_type, dict):
            continue

        fields = (*layout['bounds'], layout['zone'])
        for field in fields:
            nested_value = target_type.get(field)
            if (
                nested_value is not None
                and step.get(field) is not None
                and step[field] != nested_value
            ):
                raise ValueError(
                    f"{path}.{field}={step[field]!r} conflicts with "
                    f"{path}.{target_field}.{field}={nested_value!r}; "
                    f"keep only the step-level {field}"
                )

        zone_field = layout['zone']
        zone_value = step.get(zone_field)
        if zone_value is None:
            zone_value = target_type.get(zone_field)

        bound_values = []
        for field in layout['bounds']:
            value = step.get(field)
            if value is None:
                value = target_type.get(field)
            if value is not None:
                bound_values.append((field, value))

        if zone_value is not None and bound_values:
            bounds = ", ".join(
                f"{field}={value!r}"
                for field, value in bound_values
            )
            raise ValueError(
                f"{path} mixes {zone_field}={zone_value!r} with custom "
                f"range fields ({bounds}); use either a named zone or a "
                f"custom range"
            )


def _move_nested_target_fields(step: dict) -> None:
    """Move target fields to the step level, where Garmin reads them."""
    for target_field, layout in _TARGET_FIELD_LAYOUTS.items():
        target_type = step.get(target_field)
        if not isinstance(target_type, dict):
            continue

        fields = (*layout['bounds'], layout['zone'])
        for field in fields:
            if field not in target_type:
                continue
            value = target_type.pop(field)
            if value is not None and step.get(field) is None:
                step[field] = value


def _fix_hr_zone_step(step: dict) -> None:
    """Fix a common mistake where HR zone targets use targetValueOne instead of zoneNumber.

    When targetType is heart.rate.zone and a named zone is intended, Garmin expects
    zoneNumber (1-5). If targetValueOne is set to a small integer (1-5) and zoneNumber
    is missing, this is almost certainly a zone number, not an absolute HR value.

    Custom HR bpm ranges (e.g. targetValueOne=105, targetValueTwo=143) are left
    unchanged — these are legitimate custom heart rate targets in Garmin Connect.
    """
    target_type = step.get('targetType')
    target_key = (
        target_type.get('workoutTargetTypeKey', '')
        if isinstance(target_type, dict)
        else ''
    )

    if target_key == 'heart.rate.zone' and step.get('zoneNumber') is None:
        zone = step.get('targetValueOne')
        try:
            zone = float(zone)
        except (TypeError, ValueError):
            zone = None
        if zone is not None and zone.is_integer() and 1 <= zone <= 5:
            step['zoneNumber'] = int(zone)
            step.pop('targetValueOne', None)
            step.pop('targetValueTwo', None)

    # Recurse into nested steps (RepeatGroupDTO)
    for nested in step.get('workoutSteps', []):
        _fix_hr_zone_step(nested)


def _fix_repeat_group_step(step: dict) -> None:
    """Ensure RepeatGroupDTO steps have a valid endCondition and numberOfIterations.

    The Garmin API silently corrupts a RepeatGroupDTO when conditionTypeId is
    missing from its endCondition — it falls back to an unrelated condition type
    (observed: "heart.rate") and drops numberOfIterations entirely.

    This function:
    - Adds the "iterations" endCondition (conditionTypeId 7) when the group has
      no endCondition, or one with neither conditionTypeKey nor conditionTypeId.
    - Adds conditionTypeId: 7 ("iterations") when conditionTypeKey is "iterations"
      but conditionTypeId is absent.
    - Backfills numberOfIterations from endConditionValue when the former is missing,
      and endConditionValue from numberOfIterations for an iterations group.
    - Recurses into nested workoutSteps so nested repeat groups are also fixed.
    """
    if step.get('type') != 'RepeatGroupDTO':
        for nested in step.get('workoutSteps', []):
            _fix_repeat_group_step(nested)
        return

    end_condition = step.get('endCondition')
    if end_condition is None or (
        isinstance(end_condition, dict)
        and end_condition.get('conditionTypeKey') is None
        and end_condition.get('conditionTypeId') is None
    ):
        end_condition = {'conditionTypeId': 7, 'conditionTypeKey': 'iterations'}
        step['endCondition'] = end_condition
    elif isinstance(end_condition, dict):
        if (
            end_condition.get('conditionTypeKey') == 'iterations'
            and 'conditionTypeId' not in end_condition
        ):
            end_condition['conditionTypeId'] = 7

    if step.get('numberOfIterations') is None:
        value = step.get('endConditionValue')
        if value is not None:
            step['numberOfIterations'] = int(value)

    if (
        step.get('endConditionValue') is None
        and step.get('numberOfIterations') is not None
        and isinstance(end_condition, dict)
        and end_condition.get('conditionTypeKey') == 'iterations'
    ):
        step['endConditionValue'] = step['numberOfIterations']

    for nested in step.get('workoutSteps', []):
        _fix_repeat_group_step(nested)


def _warn(warnings: Optional[list], message: str) -> None:
    if warnings is not None and message not in warnings:
        warnings.append(message)


def _validate_enum_blocks(step: dict, path: str, warnings: Optional[list] = None) -> None:
    """Check the controlled enum blocks of one step against Garmin's dictionary.

    In every block (stepType, endCondition, targetType, secondaryTargetType,
    strokeType, equipmentType, drillType) a key that contradicts a known ID
    raises; a missing or null key is filled in from a known ID; an unknown ID
    and an unknown property add a warning and are sent unchanged, so blocks
    read back from Garmin (for example endConditionZone) still upload.
    """
    canonical = {
        "stepType": ("stepTypeId", "stepTypeKey", STEP_TYPES),
        "endCondition": ("conditionTypeId", "conditionTypeKey", END_CONDITION_TYPE_KEYS),
        "targetType": ("workoutTargetTypeId", "workoutTargetTypeKey", TARGET_TYPES),
        "secondaryTargetType": ("workoutTargetTypeId", "workoutTargetTypeKey", TARGET_TYPES),
    }
    for field, (id_field, key_field, known) in canonical.items():
        block = step.get(field)
        if not isinstance(block, dict):
            continue
        ident = block.get(id_field)
        if isinstance(ident, str) and ident.strip().isdigit():
            ident = int(ident)
        if key_field in block and block[key_field] is None:
            del block[key_field]
        if isinstance(ident, int) and not isinstance(ident, bool):
            if ident in known and known[ident] is not None and key_field not in block:
                block[key_field] = known[ident]
            elif ident not in known and block.get(key_field) not in set(known.values()):
                _warn(warnings, f"{path}.{field}: {id_field} {ident} is not in Garmin's dictionary snapshot; "
                                "sent unchanged")
    mappings = {
        "stepType": ("stepTypeId", "stepTypeKey", STEP_TYPES),
        "strokeType": ("strokeTypeId", "strokeTypeKey", STROKE_TYPES),
        "equipmentType": ("equipmentTypeId", "equipmentTypeKey", EQUIPMENT_TYPES),
        "drillType": ("drillTypeId", "drillTypeKey", DRILL_TYPES),
        "endCondition": ("conditionTypeId", "conditionTypeKey", END_CONDITION_TYPE_KEYS),
    }
    for field in ("targetType", "secondaryTargetType", *mappings):
        value = step.get(field)
        if value is None:
            continue
        if not isinstance(value, dict):
            continue
        if field in _TARGET_FIELD_LAYOUTS:
            allowed = {"workoutTargetTypeId", "workoutTargetTypeKey", "displayOrder"}
            layout = _TARGET_FIELD_LAYOUTS[field]
            allowed.update((*layout["bounds"], layout["zone"]))
        else:
            id_field, key_field, mapping = mappings[field]
            allowed = {id_field, key_field, "displayOrder", "displayable"}
            ident, key = value.get(id_field), value.get(key_field)
            if isinstance(ident, str) and ident.isdigit():
                ident = int(ident)
            if field == "endCondition":
                mapping = {}  # Existing validator provides canonical error messages.
            if field in ENUM_FIELDS:
                for found in check_enum_block(field, value, path):
                    if found["severity"] == "error":
                        raise ValueError(f"{found['path']}: {found['message']}")
                    if warnings is not None:
                        warnings.append(f"{found['path']}: {found['message']}")
                mapping = {}  # check_enum_block has handled the id/key pair.
            if key_field in value and ident in mapping and key != mapping[ident]:
                raise ValueError(f"{path}.{field} mismatch: {ident!r} requires {mapping[ident]!r}, got {key!r}")
            reverse = {v: k for k, v in mapping.items()}
            if key_field in value and key in reverse and ident is not None and ident != reverse[key]:
                raise ValueError(f"{path}.{field} mismatch: {key!r} requires {reverse[key]}")
        unknown = set(value) - allowed
        if unknown:
            _warn(warnings, f"{path}.{field}: properties {sorted(unknown)} are not checked; sent unchanged")
    for found in check_instruction_target(step, path) + check_css_offset_target(step, path):
        if found["severity"] == "error":
            raise ValueError(f"{found['path']}: {found['message']}")
        if warnings is not None:
            warnings.append(f"{found['path']}: {found['message']}")


def _check_sport_types(workout_data: dict, warnings: Optional[list] = None) -> None:
    """Check workout and segment sportType blocks against Garmin's dictionary.

    A key that contradicts a known ID raises; a missing key is filled in; an
    unknown ID adds a warning.
    """
    if not isinstance(workout_data, dict):
        return
    blocks = [("sportType", workout_data.get("sportType"))]
    for index, segment in enumerate(workout_data.get("workoutSegments") or []):
        if isinstance(segment, dict):
            blocks.append((f"workoutSegments[{index}].sportType", segment.get("sportType")))
    reverse = {key: ident for ident, key in SPORT_TYPES.items()}
    for path, block in blocks:
        if not isinstance(block, dict):
            continue
        ident, key = block.get("sportTypeId"), block.get("sportTypeKey")
        if isinstance(ident, str) and ident.strip().isdigit():
            ident = int(ident)
            block["sportTypeId"] = ident
        if ident in SPORT_TYPES:
            if key is not None and key != SPORT_TYPES[ident]:
                raise ValueError(f"{path} mismatch: sportTypeId {ident} is {SPORT_TYPES[ident]!r}, not {key!r}")
            block["sportTypeKey"] = SPORT_TYPES[ident]
        elif ident is None and key in reverse:
            block["sportTypeId"] = reverse[key]
        elif key in reverse and ident is not None:
            raise ValueError(f"{path} mismatch: sportTypeKey {key!r} is sportTypeId {reverse[key]}, not {ident}")
        elif warnings is not None and (ident is not None or key is not None):
            warnings.append(f"{path}: sport {ident!r}/{key!r} is not in Garmin's dictionary snapshot")


def _normalize_workout_steps(workout_data: dict, warnings: Optional[list] = None) -> None:
    """Repair recoverable step-shape mistakes before validation and upload.

    Non-fatal findings (such as an unmapped stroke ID) are appended to
    warnings when a list is given.
    """
    steps = list(_iter_workout_steps(workout_data))

    _check_sport_types(workout_data, warnings)

    # Preflight the complete workout so a later conflict cannot leave an
    # earlier step partially repaired.
    for step, path in steps:
        _validate_enum_blocks(step, path, warnings)
        _validate_nested_target_fields(step, path)
    for step, _ in steps:
        _move_nested_target_fields(step)

    # These helpers recurse, so invoke them only for top-level steps.
    for segment in workout_data.get('workoutSegments', []):
        for step in segment.get('workoutSteps', []):
            _fix_hr_zone_step(step)
            _fix_repeat_group_step(step)


def _validate_end_condition_step(step: dict, path: str) -> None:
    """Reject endCondition id/key pairs Garmin would silently reinterpret."""
    end_condition = step.get('endCondition')
    if isinstance(end_condition, dict):
        condition_key = end_condition.get('conditionTypeKey')
        condition_id = end_condition.get('conditionTypeId')

        if isinstance(condition_id, str):
            try:
                condition_id = int(condition_id)
            except (TypeError, ValueError):
                raise ValueError(f"{path}.endCondition.conditionTypeId must be numeric")
            end_condition['conditionTypeId'] = condition_id

        expected_id = END_CONDITION_TYPE_IDS.get(condition_key)
        expected_key = END_CONDITION_TYPE_KEYS.get(condition_id)

        if expected_id is not None:
            if condition_id is None:
                raise ValueError(
                    f"{path}.endCondition conditionTypeKey '{condition_key}' "
                    f"requires conditionTypeId {expected_id}"
                )
            if condition_id != expected_id:
                actual = expected_key or "unknown"
                raise ValueError(
                    f"{path}.endCondition conditionTypeKey '{condition_key}' "
                    f"requires conditionTypeId {expected_id}, got {condition_id} "
                    f"({actual})"
                )
        elif expected_key is not None and condition_key is not None:
            raise ValueError(
                f"{path}.endCondition conditionTypeId {condition_id} "
                f"requires conditionTypeKey '{expected_key}', got '{condition_key}'"
            )

    for index, nested in enumerate(step.get('workoutSteps', [])):
        _validate_end_condition_step(nested, f"{path}.workoutSteps[{index}]")


def _validate_end_condition_steps(workout_data: dict) -> None:
    """Validate all workout step endCondition blocks before upload."""
    for segment_index, segment in enumerate(workout_data.get('workoutSegments', [])):
        for step_index, step in enumerate(segment.get('workoutSteps', [])):
            path = f"workoutSegments[{segment_index}].workoutSteps[{step_index}]"
            _validate_end_condition_step(step, path)


def _validate_target_type_block(step: dict, path: str, target_field: str) -> None:
    """Reject a target type id/key pair Garmin would silently reinterpret."""
    target_type = step.get(target_field)
    if isinstance(target_type, dict):
        target_key = target_type.get('workoutTargetTypeKey')
        target_id = target_type.get('workoutTargetTypeId')

        if target_id is not None:
            try:
                target_id = int(target_id)
            except (TypeError, ValueError):
                raise ValueError(f"{path}.{target_field}.workoutTargetTypeId must be numeric")
            target_type['workoutTargetTypeId'] = target_id

        valid_keys = KNOWN_TARGET_TYPE_IDS.get(target_id)
        if valid_keys is not None and target_key is not None and target_key not in valid_keys:
            if len(valid_keys) == 1:
                (only_key,) = valid_keys
                raise ValueError(
                    f"{path}.{target_field} mismatch: workoutTargetTypeId {target_id} is "
                    f"{only_key!r}, not {target_key!r}"
                )
            else:
                valid_list = ", ".join(sorted(repr(k) for k in valid_keys))
                raise ValueError(
                    f"{path}.{target_field} mismatch: workoutTargetTypeId {target_id} is "
                    f"one of ({valid_list}), not {target_key!r}"
                )

        expected_id = KNOWN_TARGET_TYPE_KEYS.get(target_key)
        if expected_id is not None and target_id is not None and target_id != expected_id:
            raise ValueError(
                f"{path}.{target_field} mismatch: workoutTargetTypeKey {target_key!r} "
                f"requires workoutTargetTypeId {expected_id}, not {target_id}"
            )


def _validate_target_type_step(step: dict, path: str) -> None:
    """Reject targetType id/key pairs Garmin would silently reinterpret."""
    _validate_target_type_block(step, path, 'targetType')
    _validate_target_type_block(step, path, 'secondaryTargetType')

    for index, nested in enumerate(step.get('workoutSteps', [])):
        _validate_target_type_step(nested, f"{path}.workoutSteps[{index}]")


def _validate_target_type_steps(workout_data: dict) -> None:
    """Walk all workout steps and validate known targetType id/key pairs."""
    for segment_index, segment in enumerate(workout_data.get('workoutSegments', [])):
        for step_index, step in enumerate(segment.get('workoutSteps', [])):
            path = f"workoutSegments[{segment_index}].workoutSteps[{step_index}]"
            _validate_target_type_step(step, path)


def _require_positive_id(value: int, field: str) -> None:
    if value <= 0:
        raise ValueError(f"Invalid {field} {value}: expected a positive number")


def _validate_repeat_iterations(workout_data: dict) -> None:
    """Reject repeat groups whose two iteration counts disagree.

    Garmin stores the count of an iterations group in both numberOfIterations
    and endConditionValue, so editing only one of them is ambiguous.
    """
    for step, path in _iter_workout_steps(workout_data):
        end_condition = step.get('endCondition')
        if (
            step.get('type') != 'RepeatGroupDTO'
            or not isinstance(end_condition, dict)
            or 'iterations' not in (
                end_condition.get('conditionTypeKey'),
                END_CONDITION_TYPE_KEYS.get(end_condition.get('conditionTypeId')),
            )
        ):
            continue
        iterations = step.get('numberOfIterations')
        value = step.get('endConditionValue')
        if None not in (iterations, value) and iterations != value:
            raise ValueError(
                f"{path} has numberOfIterations {iterations} but endConditionValue "
                f"{value}; set both to the same count"
            )


def _curate_workout_summary(workout: dict) -> dict:
    """Extract essential workout metadata for list views"""
    sport_type = workout.get('sportType') or {}

    summary = {
        "id": workout.get('workoutId'),
        "name": workout.get('workoutName'),
        "sport": sport_type.get('sportTypeKey'),
        "provider": workout.get('workoutProvider'),
        "created_date": workout.get('createdDate'),
        "updated_date": workout.get('updatedDate'),
    }

    # Add optional fields if present
    if workout.get('description'):
        summary['description'] = workout.get('description')

    duration = workout.get('estimatedDurationInSecs')
    if duration is None:
        duration = workout.get('estimatedDuration')
    if duration is not None:
        summary['estimated_duration_seconds'] = duration

    distance = workout.get('estimatedDistanceInMeters')
    if distance is None:
        distance = workout.get('estimatedDistance')
    if distance is not None:
        summary['estimated_distance_meters'] = distance

    # Remove None values
    return {k: v for k, v in summary.items() if v is not None}


# garminconnect's get_workouts returns a single page (start=0, limit=100 by
# default), so one call silently drops the rest of a larger library.
_WORKOUTS_PAGE_SIZE = 100


def _get_all_workouts(client: Any) -> List[Dict[str, Any]]:
    """Page through get_workouts until a short page and return every workout."""
    workouts: List[Dict[str, Any]] = []
    seen_ids = set()
    # Garmin's start is 1-based (0 is treated as 1), so start=0 then
    # start=100 would overlap by one workout.
    start = 1
    while True:
        page = client.get_workouts(start, _WORKOUTS_PAGE_SIZE)
        if not isinstance(page, list):
            break
        # Skipping workouts already seen keeps an overlapping page from
        # duplicating entries, and stops the loop if the offset is ignored.
        new = [
            w for w in page
            if isinstance(w, dict) and w.get('workoutId') not in seen_ids
        ]
        if not new:
            break
        workouts.extend(new)
        seen_ids.update(w.get('workoutId') for w in new)
        if len(page) < _WORKOUTS_PAGE_SIZE:
            break
        start += _WORKOUTS_PAGE_SIZE
    return workouts


def _workout_preview(client: Any, workout_id: int) -> Dict[str, Any]:
    """Build a compact preview of a workout before deleting it."""
    preview: Dict[str, Any] = {"workout_id": workout_id}

    workout = None
    try:
        workout = client.get_workout_by_id(workout_id)
    except Exception:
        workout = None

    if isinstance(workout, dict) and workout:
        summary = _curate_workout_summary(workout)
        preview.update(
            {
                "name": summary.get("name"),
                "sport": summary.get("sport"),
                "provider": summary.get("provider"),
                "updated_date": summary.get("updated_date"),
            }
        )
        return {key: value for key, value in preview.items() if value is not None}

    get_workouts = getattr(client, "get_workouts", None)
    if not callable(get_workouts):
        return preview
    try:
        items = _get_all_workouts(client)
    except Exception:
        return preview

    if not isinstance(items, list):
        return preview
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("workoutId") == workout_id:
            summary = _curate_workout_summary(item)
            preview.update(
                {
                    "name": summary.get("name"),
                    "sport": summary.get("sport"),
                    "provider": summary.get("provider"),
                    "updated_date": summary.get("updated_date"),
                }
            )
            break
    return {key: value for key, value in preview.items() if value is not None}


def _curate_step_target(
    curated: dict,
    step: dict,
    target_field: str,
    value_one_field: str,
    value_two_field: str,
    zone_field: str,
    unit_field: str,
    prefix: str = "",
) -> None:
    """Curate a workout target block, handling Garmin null target payloads safely."""
    target_type = step.get(target_field)
    if not isinstance(target_type, dict):
        target_type = {}
    target_key = target_type.get('workoutTargetTypeKey')

    if not target_key or target_key == 'no.target':
        return

    curated[f'{prefix}target_type'] = target_key

    if step.get(value_one_field) is not None:
        curated[f'{prefix}target_value_low'] = step.get(value_one_field)
    if step.get(value_two_field) is not None:
        curated[f'{prefix}target_value_high'] = step.get(value_two_field)
    if step.get(zone_field) is not None:
        curated[f'{prefix}target_zone'] = step.get(zone_field)
    # Without the unit, a power range in % FTP reads the same as one in watts
    unit = step.get(unit_field)
    if isinstance(unit, dict) and unit.get('unitKey'):
        curated[f'{prefix}target_value_unit'] = unit.get('unitKey')
    elif target_key == 'pace.zone' and (
        step.get(value_one_field) is not None or step.get(value_two_field) is not None
    ):
        curated[f'{prefix}target_value_unit'] = 'meters_per_second'


def _curate_workout_step(step: dict) -> dict:
    """Extract essential workout step information"""
    step_type = step.get('stepType') or {}
    end_condition = step.get('endCondition') or {}

    curated = {
        "order": step.get('stepOrder'),
        "type": step_type.get('stepTypeKey'),  # warmup, interval, cooldown, rest, recover
    }

    # Description
    if step.get('description'):
        curated['description'] = step.get('description')

    # End condition (duration/distance/lap press)
    if end_condition.get('conditionTypeKey'):
        curated['end_condition'] = end_condition.get('conditionTypeKey')
    if step.get('endConditionValue'):
        # Value meaning depends on condition type (seconds for time, meters for distance)
        curated['end_condition_value'] = step.get('endConditionValue')

    # Primary target (heart rate, pace, power, etc.)
    _curate_step_target(
        curated,
        step,
        target_field='targetType',
        value_one_field='targetValueOne',
        value_two_field='targetValueTwo',
        zone_field='zoneNumber',
        unit_field='targetValueUnit',
    )

    # Any sport can have one, e.g. swim pace or cadence alongside bike power.
    _curate_step_target(
        curated,
        step,
        target_field='secondaryTargetType',
        value_one_field='secondaryTargetValueOne',
        value_two_field='secondaryTargetValueTwo',
        zone_field='secondaryZoneNumber',
        unit_field='secondaryTargetValueUnit',
        prefix='secondary_',
    )
    secondary = step.get('secondaryTargetType')
    if isinstance(secondary, dict) and secondary.get('workoutTargetTypeKey') == 'swim.instruction':
        try:
            curated['swim_instruction'] = SWIM_INSTRUCTION_TYPES.get(int(step.get('secondaryTargetValueOne')))
        except (TypeError, ValueError):
            pass
    if isinstance(secondary, dict) and secondary.get('workoutTargetTypeKey') == 'swim.css.offset':
        curated['watch_css_offset_s_per_100m'] = step.get('secondaryTargetValueOne')
    # Swim stroke / equipment / drill info (Garmin returns these as nested dicts;
    # previously dropped entirely -- strokeType/equipmentType/drillType are real
    # fields Garmin provides for swim steps, unrelated to secondaryTargetValueOne).
    stroke_type = step.get('strokeType')
    if isinstance(stroke_type, dict) and stroke_type.get('strokeTypeKey'):
        curated['stroke_type'] = stroke_type.get('strokeTypeKey')
    equipment_type = step.get('equipmentType')
    if isinstance(equipment_type, dict) and equipment_type.get('equipmentTypeKey'):
        curated['equipment_type'] = equipment_type.get('equipmentTypeKey')
    drill_type = step.get('drillType')
    if isinstance(drill_type, dict) and drill_type.get('drillTypeKey'):
        curated['drill_type'] = drill_type.get('drillTypeKey')
    # Strength training exercise info
    if step.get('category'):
        curated['category'] = step.get('category')
    if step.get('exerciseName'):
        curated['exercise_name'] = step.get('exerciseName')
    if step.get('weightValue') is not None:
        curated['weight_value'] = step.get('weightValue')
        weight_unit = step.get('weightUnit', {})
        if weight_unit and weight_unit.get('unitKey'):
            curated['weight_unit'] = weight_unit.get('unitKey')

    # Repeat info for repeat steps
    if step.get('type') == 'RepeatGroupDTO':
        curated['repeat_count'] = step.get('numberOfIterations')
        nested_steps = step.get('workoutSteps', [])
        if nested_steps:
            curated['steps'] = [_curate_workout_step(s) for s in nested_steps]
            curated['step_count'] = len(nested_steps)

    return {k: v for k, v in curated.items() if v is not None}


def _curate_workout_segment(segment: dict) -> dict:
    """Extract essential segment information including workout steps"""
    sport_type = segment.get('sportType') or {}

    curated = {
        "order": segment.get('segmentOrder'),
        "sport": sport_type.get('sportTypeKey'),
    }

    # Estimated metrics
    if segment.get('estimatedDurationInSecs'):
        curated['estimated_duration_seconds'] = segment.get('estimatedDurationInSecs')
    if segment.get('estimatedDistanceInMeters'):
        curated['estimated_distance_meters'] = segment.get('estimatedDistanceInMeters')

    # Workout steps - the actual content of the segment
    steps = segment.get('workoutSteps', [])
    if steps:
        curated['steps'] = [_curate_workout_step(s) for s in steps]
        curated['step_count'] = len(steps)

    return {k: v for k, v in curated.items() if v is not None}


def _curate_workout_details(workout: dict) -> dict:
    """Extract detailed workout information with segments

    Handles both regular workouts (from get_workout_by_id) and training plan workouts
    (from fbt-adaptive endpoint) which use slightly different field names.
    """
    sport_type = workout.get('sportType') or {}

    details = {
        "id": workout.get('workoutId'),
        "uuid": workout.get('workoutUuid'),
        "name": workout.get('workoutName'),
        "sport": sport_type.get('sportTypeKey') if sport_type else None,
        "provider": workout.get('workoutProvider'),
        "created_date": workout.get('createdDate'),
        "updated_date": workout.get('updatedDate'),
    }

    # Optional fields
    if workout.get('description'):
        details['description'] = workout.get('description')

    # Handle both field name variants (regular vs training plan workouts)
    duration = workout.get('estimatedDuration') or workout.get('estimatedDurationInSecs')
    if duration:
        details['estimated_duration_seconds'] = duration

    distance = workout.get('estimatedDistance') or workout.get('estimatedDistanceInMeters')
    if distance:
        details['estimated_distance_meters'] = distance

    if workout.get('avgTrainingSpeed'):
        details['avg_training_speed_mps'] = workout.get('avgTrainingSpeed')

    if workout.get('poolLength'):
        details['pool_length'] = workout.get('poolLength')
        pool_unit = workout.get('poolLengthUnit')
        if isinstance(pool_unit, dict) and pool_unit.get('unitKey'):
            details['pool_length_unit'] = pool_unit.get('unitKey')

    # Training plan specific fields
    if workout.get('workoutPhrase'):
        details['workout_type'] = workout.get('workoutPhrase')

    if workout.get('trainingEffectLabel'):
        details['training_effect_label'] = workout.get('trainingEffectLabel')

    if workout.get('estimatedTrainingEffect'):
        details['estimated_training_effect'] = workout.get('estimatedTrainingEffect')

    # Curate segments with workout steps
    segments = workout.get('workoutSegments', [])
    if segments:
        details['segments'] = [_curate_workout_segment(seg) for seg in segments]
        details['segment_count'] = len(segments)

    details.update(analyze_workout(workout)["totals"])
    # Garmin estimated_distance_meters is independent of step distance totals.
    return {k: v for k, v in details.items() if v is not None}


def _curate_scheduled_workout(scheduled: dict) -> dict:
    """Extract essential scheduled workout information from GraphQL response"""
    # GraphQL response has workout data at top level (not nested)
    # Completed is determined by presence of associatedActivityId
    is_completed = scheduled.get('associatedActivityId') is not None

    summary = {
        "date": scheduled.get('scheduleDate'),
        # Calendar-entry id (distinct from workout_id). Pass this to
        # unschedule_workout to remove the entry from the calendar.
        "scheduled_workout_id": scheduled.get('scheduledWorkoutId'),
        "workout_uuid": scheduled.get('workoutUuid'),
        "workout_id": scheduled.get('workoutId'),
        "training_plan_id": scheduled.get('trainingPlanId'),
        "fbt_adaptive_plan_id": scheduled.get('fbtAdaptivePlanId'),
        "tp_type": scheduled.get('tpType'),
        "name": scheduled.get('workoutName'),
        "sport": scheduled.get('workoutType'),
        "completed": is_completed,
    }

    # Training plan info
    if scheduled.get('tpPlanName'):
        summary['training_plan'] = scheduled.get('tpPlanName')

    # Workout type description (e.g., "AEROBIC_LOW_SHORTAGE_BASE", "ANAEROBIC_SPEED", "LONG_WORKOUT")
    # This describes the intent/type of the workout from Garmin Coach
    if scheduled.get('workoutPhrase'):
        summary['workout_type'] = scheduled.get('workoutPhrase')

    # Rest day and race day flags
    if scheduled.get('isRestDay'):
        summary['is_rest_day'] = True
    if scheduled.get('race'):
        summary['is_race_day'] = True

    # Optional fields
    if scheduled.get('estimatedDurationInSecs'):
        summary['estimated_duration_seconds'] = scheduled.get('estimatedDurationInSecs')

    if scheduled.get('estimatedDistanceInMeters'):
        summary['estimated_distance_meters'] = scheduled.get('estimatedDistanceInMeters')

    # If completed, include the activity ID
    if is_completed:
        summary['activity_id'] = scheduled.get('associatedActivityId')

    # Remove None values
    return {k: v for k, v in summary.items() if v is not None}


def _graphql_error_text(result) -> str | None:
    """Return the error text of a GraphQL response, or None if it has data.

    Garmin can answer HTTP 200 with an "errors" list and "data": null, so an
    empty result alone does not mean that nothing is scheduled.
    """
    if not isinstance(result, dict):
        return "Garmin returned an unexpected GraphQL response"
    errors = result.get("errors")
    if errors:
        if not isinstance(errors, list):
            errors = [errors]
        return "Garmin GraphQL error: " + "; ".join(
            str(e.get("message") or e) if isinstance(e, dict) else str(e)
            for e in errors
        )
    if not isinstance(result.get("data"), dict):
        return "Garmin returned a GraphQL response without data"
    return None


def _check_already_scheduled(
    workout_id: int, calendar_date: str
) -> tuple[bool, str | None]:
    """Return (already scheduled, warning if the check could not be completed).

    Used to make schedule_workout / schedule_workouts idempotent. The Garmin
    schedule endpoint is not idempotent: a second POST creates a second
    calendar entry on the same day. Querying first avoids the duplicate.
    """
    try:
        _validate_date(calendar_date, "calendar_date")
        query = {
            "query": (
                f'query{{workoutScheduleSummariesScalar('
                f'startDate:"{calendar_date}", endDate:"{calendar_date}")}}'
            )
        }
        result = garmin_client.query_garmin_graphql(query)
        error = _graphql_error_text(result)
        data = result.get("data") if isinstance(result, dict) else None
        existing = (data or {}).get("workoutScheduleSummariesScalar") or []
        for entry in existing:
            if (
                entry.get("workoutId") == workout_id
                and entry.get("scheduleDate") == calendar_date
            ):
                return True, None
    except Exception as e:
        error = str(e)
    if error is None:
        return False, None
    # Do not block a legitimate scheduling attempt when the pre-check fails,
    # but tell the caller that a duplicate was not ruled out.
    return False, (
        f"Could not check for an existing entry ({error}). "
        "Check the calendar for a duplicate."
    )


def _get_garmin_coach_workouts(calendar_date: str) -> str:
    """Return curated workouts from the active Garmin Coach/training plan."""
    _validate_date(calendar_date, "calendar_date")
    query = {
        "query": (
            f'query{{trainingPlanScalar(calendarDate:"{calendar_date}", '
            f'lang:"en-US", firstDayOfWeek:"monday")}}'
        )
    }
    result = garmin_client.query_garmin_graphql(query)

    if not isinstance(result, dict) or not isinstance(result.get("data"), dict):
        return "No training plan data found or error querying data."

    plan_data = result["data"].get("trainingPlanScalar") or {}
    if not isinstance(plan_data, dict):
        return "No training plan data found or error querying data."

    training_plans = plan_data.get("trainingPlanWorkoutScheduleDTOS") or []
    if not isinstance(training_plans, list) or not training_plans:
        return f"No training plan workouts scheduled for {calendar_date}."

    all_workouts = []
    plan_names = []
    plans = []
    valid_plan_count = 0
    for plan in training_plans:
        if not isinstance(plan, dict):
            continue
        valid_plan_count += 1

        plan_name = plan.get("planName")
        if plan_name and plan_name not in plan_names:
            plan_names.append(plan_name)

        plan_details = plan.get("trainingPlanDetailsDTO")
        if not isinstance(plan_details, dict):
            plan_details = {}
        athlete_race = plan_details.get("athleteRace")
        if not isinstance(athlete_race, dict):
            athlete_race = {}
        plan_summary = {
            "name": plan_name,
            "training_plan_id": plan.get("trainingPlanId"),
            "classification": plan.get("trainingPlanClassification"),
            "training_type": plan_details.get("trainingType"),
            "race_name": athlete_race.get("raceName"),
            "race_day": athlete_race.get("raceDay"),
            "workouts_per_week": plan_details.get("workoutsPerWeek"),
            "remaining_workouts_this_week": plan_details.get("remainingAtpWorkoutsForWeek"),
            "registration_date": plan_details.get("registrationDate"),
            "plan_completed": plan_details.get("planCompleted"),
        }
        plan_summary = {
            key: value for key, value in plan_summary.items()
            if value is not None
        }
        if plan_summary:
            plans.append(plan_summary)

        workout_summaries = plan.get("workoutScheduleSummaries") or []
        if not isinstance(workout_summaries, list):
            continue
        all_workouts.extend(
            _curate_scheduled_workout(workout)
            for workout in workout_summaries
            if isinstance(workout, dict)
        )

    if valid_plan_count == 0:
        return f"No training plan workouts scheduled for {calendar_date}."

    curated = {
        "date": calendar_date,
        "training_plans": plan_names if plan_names else None,
        "plans": plans if plans else None,
        "count": len(all_workouts),
        "workouts": all_workouts,
    }
    return json.dumps(
        {key: value for key, value in curated.items() if value is not None},
        indent=2,
    )


def _scheduled_training_plans() -> List[Dict[str, Any]]:
    """Return the user's scheduled plans, asking for as many as the web app does."""
    result = garmin_client.get_training_plans(limit=50) or {}
    return result.get("trainingPlanList") or []


def _curate_training_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Curate a catalogue or scheduled training plan."""
    curated = {
        "plan_id": plan.get("trainingPlanId"),
        "name": plan.get("name"),
        "description": plan.get("description"),
        "goal": (plan.get("trainingSubType") or {}).get("subTypeKey"),
        "level": (plan.get("trainingLevel") or {}).get("levelKey"),
        "weeks": plan.get("durationInWeeks"),
        "workouts_per_week": plan.get("avgWeeklyWorkouts"),
        "start_date": (plan.get("startDate") or "")[:10] or None,
        "end_date": (plan.get("endDate") or "")[:10] or None,
    }
    return {key: value for key, value in curated.items() if value is not None}


def register_tools(app):
    """Register all workout-related tools with the MCP server app"""

    @app.tool()
    async def get_workouts() -> str:
        """Get all workouts with curated summary list

        Returns a count and list of workout summaries with essential metadata only.
        For detailed workout information including segments, use get_workout_by_id.
        """
        try:
            workouts = _get_all_workouts(garmin_client)
            if not workouts:
                return "No workouts found."

            # Curate the workout list
            curated = {
                "count": len(workouts),
                "workouts": [_curate_workout_summary(w) for w in workouts]
            }

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving workouts: {str(e)}"

    @app.tool()
    async def get_workout_by_id(workout_id: Union[int, str], raw: bool = False) -> str:
        """Get detailed information for a specific workout

        Returns workout details including segments and step structure.

        Accepts either:
        - Numeric workout ID (from get_workouts, get_scheduled_workouts, or
          training-plan families that expose workout_id)
        - Workout UUID (from adaptive Garmin Coach/training-plan workouts)

        Rest-day UUIDs can resolve to a minimal record without a workout name
        or segments.

        Pace target values are speeds in meters per second. target_value_low
        and target_value_high preserve Garmin's targetValueOne/targetValueTwo
        order; they are not sorted by magnitude.

        Args:
            workout_id: Workout ID (numeric) or UUID (for training plan workouts)
            raw: Return Garmin's full workout JSON (the DTO format upload_workout
                describes) instead of the simplified summary, which leaves fields out.
        """
        try:
            workout_id_str = validate_id(str(workout_id), "workout_id")
            # Detect if this is a UUID (contains dashes) or numeric ID
            is_uuid = '-' in workout_id_str

            if is_uuid:
                # Training plan / Garmin Coach workout - use fbt-adaptive endpoint
                url = f"workout-service/fbt-adaptive/{workout_id_str}"
                workout = garmin_client.connectapi(url)
            else:
                # Regular workout - use standard endpoint
                workout = garmin_client.get_workout_by_id(int(workout_id_str))

            if not workout:
                return f"No workout found with ID {workout_id_str}."

            if raw:
                return json.dumps(workout, indent=2)

            # Return curated details with segments
            curated = _curate_workout_details(workout)
            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving workout: {str(e)}"

    @app.tool()
    async def validate_workout_structure(workout_id: int, expected_distance_m: Optional[float] = None,
                                         allow_trailing_rest: bool = False) -> str:
        """Lint a stored workout without modifying it. Returns JSON issues and step totals.

        expected_distance_m optionally checks the intended distance; a mismatch
        is an error. allow_trailing_rest marks an intentional final rest as
        "info" instead of a warning. Stroke and equipment IDs are checked
        against the same map the upload validator uses.

        Duration is unknown for open steps or distance steps without a pace
        target. Garmin's estimated_distance_meters is not a step sum: on pool
        workouts it has matched distance plus 1 m per second of rest, reported
        as garmin_estimate_matches_distance_plus_rest.
        """
        try:
            workout = garmin_client.get_workout_by_id(workout_id)
            if not workout:
                return json.dumps({"valid": False, "error": "Workout not found"})
            return json.dumps(analyze_workout(workout, expected_distance_m, allow_trailing_rest), indent=2)
        except Exception as e:
            return json.dumps({"valid": False, "error": str(e)})

    @app.tool()
    async def get_workout_types() -> str:
        """List Garmin's workout dictionaries: step, end condition, target,
        sport, stroke and equipment types with their IDs and keys.

        This is Garmin's own list (GET /workout-service/workout/types), the
        source to check an ID against before using it in a workout.
        differences_from_bundled_map lists IDs Garmin added, removed or renamed
        since the snapshot the validators use; empty means they agree.
        """
        try:
            types = garmin_client.get_workout_types()
            if not types:
                return "No workout types returned."
            return json.dumps({
                "differences_from_bundled_map": compare_with_live(types),
                "bundled_snapshot_date": SNAPSHOT_DATE,
                "types": types,
            }, indent=2)
        except Exception as e:
            return f"Error retrieving workout types: {str(e)}"

    @app.tool()
    async def download_workout(workout_id: int) -> str:
        """Download a workout as a FIT file

        Downloads the workout in FIT format. The binary data cannot be returned
        directly through the MCP interface, but this confirms the workout is available.

        Args:
            workout_id: ID of the workout to download
        """
        try:
            workout_data = garmin_client.download_workout(workout_id)
            if not workout_data:
                return f"No workout data found for workout with ID {workout_id}."

            # Return information about the download
            data_size = len(workout_data) if isinstance(workout_data, (bytes, bytearray)) else 0
            return json.dumps({
                "workout_id": workout_id,
                "format": "FIT",
                "size_bytes": data_size,
                "message": "Workout data is available in FIT format. Use Garmin Connect API to save to file."
            }, indent=2)
        except Exception as e:
            return f"Error downloading workout: {str(e)}"

    @app.tool()
    async def upload_workout(workout_data: dict) -> str:
        """Upload a workout from JSON data

        Creates a new workout in Garmin Connect from structured workout data.

        IMPORTANT: Step types must use Garmin's DTO format:
        - Use "ExecutableStepDTO" for regular steps (warmup, interval, cooldown, recovery)
        - Use "RepeatGroupDTO" for repeat/interval groups with numberOfIterations.
          Always include endCondition with conditionTypeId 7 and conditionTypeKey
          "iterations"; omitting conditionTypeId causes the API to silently corrupt
          the repeat count.
        - stepOrder is one depth-first counter over the whole workout: a repeat
          group takes the next number and its nested steps continue from there
          (group 2, children 3 and 4, cooldown 5). Do not restart at 1 inside a group.

        IMPORTANT: Heart rate targets come in two forms:
        - Named zone (e.g. Zone 2): set targetType to "heart.rate.zone" and use "zoneNumber" (1-5).
          Do NOT put the zone number in targetValueOne.
        - Custom HR range (e.g. 105-143 bpm): set targetType to "heart.rate.zone" and use
          "targetValueOne" (low bpm) / "targetValueTwo" (high bpm). Do NOT set "zoneNumber".
          This matches Garmin Connect's "Custom" heart rate target.
        For non-HR targets (pace, power, cadence), use targetValueOne/targetValueTwo directly.
        Pace targets are speeds in meters per second, not min/km:
        5:00/km = 1000 m / 300 s = 3.333 m/s.
        Target values are fields on the workout step, alongside targetType; do not put
        targetValueOne, targetValueTwo, or zoneNumber inside the targetType object.
        Use either zoneNumber or targetValueOne/targetValueTwo, not both. Garmin silently
        discards a custom range when a named zone is also present.

        Note: a safety check converts targetValueOne 1-5 to zoneNumber when zoneNumber is missing,
        to catch the common mistake of putting a zone index in targetValueOne. Typical bpm values
        (e.g. 105, 143) are not affected.

        IMPORTANT: Target type IDs and keys must match Garmin's canonical mapping.
        Garmin treats workoutTargetTypeId as authoritative, so mismatches are rejected
        before upload.  Known mappings:
        - workoutTargetTypeId 1  -> "no.target"
        - workoutTargetTypeId 2  -> "power.zone"  (cycling power zone 1-7, use zoneNumber)
        - workoutTargetTypeId 4  -> "heart.rate.zone"
        - workoutTargetTypeId 6  -> "pace.zone" (running/swim) OR "power.between" (cycling)

        IMPORTANT: For cycling power targets use the correct target type:
        - Power zone (zone 1-7 based on FTP %): use workoutTargetTypeId 2, key "power.zone",
          and "zoneNumber" (1-7).
        - Custom % FTP range (e.g. 76-81% FTP): use workoutTargetTypeId 2, key "power.zone",
          "targetValueOne"/"targetValueTwo" as percentages and
          "targetValueUnit": {"unitKey": "percent"}. Garmin Connect shows it as
          "Custom Power 76-81% FTP" with the matching watts.
        - Absolute watt range (e.g. 200-250 W): use workoutTargetTypeId 6, key "power.between",
          and "targetValueOne" (low watts) / "targetValueTwo" (high watts).
        Using workoutTargetTypeId 2 with key "power.between" is a silent Garmin bug: the
        workout uploads but Garmin stores it as "power.zone" and the intent is lost.

        Use {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"} with
        targetValueOne/targetValueTwo for custom heart-rate ranges.

        IMPORTANT: Sport type IDs for workouts (different from activity API!):
        - 1 = running, 2 = cycling, 5 = strength_training, 6 = cardio_training, 12 = walking
        Some watches do not accept walking workouts (reported on a Forerunner 265S). Nothing
        fails, but the workout never appears on the watch; use running with no target instead.

        IMPORTANT: End condition IDs and keys must match Garmin's canonical mapping.
        Garmin treats conditionTypeId as authoritative, so mismatches such as
        {"conditionTypeId": 4, "conditionTypeKey": "heart.rate"} are rejected before
        upload because Garmin would interpret them as "calories". Use
        {"conditionTypeId": 6, "conditionTypeKey": "heart.rate"} for heart-rate
        end conditions.

        **Available Templates:**
        Instead of building workout JSON from scratch, you can use these MCP resources as starting points:
        - workout://templates/simple-run - Basic warmup/run/cooldown structure
        - workout://templates/interval-running - Interval training with repeat groups
        - workout://templates/tempo-run - Tempo run with heart rate zone targets
        - workout://templates/strength-circuit - Strength training with exercises, reps, rest
        - workout://reference/structure - Complete JSON structure reference with all fields

        Access these resources using your MCP client's resource reading capability, modify the template
        as needed, and pass the resulting JSON as the workout_data parameter.

        **Strength training workouts** require these additional fields on each exercise step:
        - "category": exercise category (e.g. "BENCH_PRESS", "PULL_UP", "CURL", "SHOULDER_PRESS",
          "ROW", "SQUAT", "DEADLIFT", "TRICEPS_EXTENSION", "PLANK", "LUNGE", "CARDIO")
        - "exerciseName": specific exercise (e.g. "BARBELL_BENCH_PRESS", "PULL_UP",
          "DUMBBELL_BICEPS_CURL", "DUMBBELL_SHOULDER_PRESS", "BENT_OVER_ROW_WITH_DUMBELL",
          "BODY_WEIGHT_DIP", "BARBELL_SQUAT", "BARBELL_DEADLIFT")
        - "weightValue" (optional): weight as number (e.g. 24.0)
        - "weightUnit" (optional): {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
        Use endCondition reps (conditionTypeId: 10) for exercises, rest (stepTypeId: 5) between sets.

        Example strength exercise step:
        {
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
            "endCondition": {"conditionTypeId": 10, "conditionTypeKey": "reps"},
            "endConditionValue": 10.0,
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
            "category": "BENCH_PRESS",
            "exerciseName": "BARBELL_BENCH_PRESS",
            "weightValue": 60.0,
            "weightUnit": {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
        }

        Example running workout with HR zone target:
        {
            "workoutName": "My Workout",
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
            "workoutSegments": [{
                "segmentOrder": 1,
                "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
                "workoutSteps": [{
                    "type": "ExecutableStepDTO",
                    "stepOrder": 1,
                    "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
                    "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
                    "endConditionValue": 1200.0,
                    "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"},
                    "zoneNumber": 3
                }]
            }]
        }

        Args:
            workout_data: Dictionary containing workout structure (name, sport type, segments, etc.)
        """
        try:
            warnings: list = []
            _normalize_workout_steps(workout_data, warnings)
            _validate_end_condition_steps(workout_data)
            _validate_target_type_steps(workout_data)

            # Pass dict directly - library handles conversion
            result = garmin_client.upload_workout(workout_data)

            # Curate the response
            if isinstance(result, dict):
                curated = {
                    "status": "success",
                    "workout_id": result.get('workoutId'),
                    "name": result.get('workoutName'),
                    "message": "Workout uploaded successfully",
                    "warnings": warnings or None,
                }
                # Remove None values
                curated = {k: v for k, v in curated.items() if v is not None}
                return json.dumps(curated, indent=2)

            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error uploading workout: {str(e)}"

    @app.tool()
    async def upload_workouts(workouts: list[dict]) -> str:
        """Upload multiple workouts from JSON data in a single call

        Creates multiple new workouts in Garmin Connect. Each item in the list
        uses the same structure as upload_workout.
        Some watches do not accept walking workouts; see the sport type IDs in
        upload_workout.

        IMPORTANT: Step types must use Garmin's DTO format:
        - Use "ExecutableStepDTO" for regular steps (warmup, interval, cooldown, recovery)
        - Use "RepeatGroupDTO" for repeat/interval groups with numberOfIterations.
          Always include endCondition with conditionTypeId 7 and conditionTypeKey
          "iterations"; omitting conditionTypeId causes the API to silently corrupt
          the repeat count.
        - stepOrder is one depth-first counter over the whole workout: a repeat
          group takes the next number and its nested steps continue from there
          (group 2, children 3 and 4, cooldown 5). Do not restart at 1 inside a group.

        IMPORTANT: For named heart rate zone targets, use "zoneNumber" (1-5), NOT targetValueOne/targetValueTwo.
        For custom heart-rate ranges, use targetType {"workoutTargetTypeId": 4,
        "workoutTargetTypeKey": "heart.rate.zone"} with targetValueOne/targetValueTwo.
        Target values belong on the workout step, alongside targetType, not inside it.
        For cycling power zone targets (zone-based), use workoutTargetTypeId 2, key "power.zone".
        For cycling absolute watt range targets, use workoutTargetTypeId 6, key "power.between",
        with targetValueOne (low watts) and targetValueTwo (high watts).
        Pace targets use targetValueOne/targetValueTwo in meters per second, not
        min/km: 5:00/km = 1000 m / 300 s = 3.333 m/s.
        Target type IDs and keys must match Garmin's canonical mapping.

        IMPORTANT: End condition IDs and keys must match Garmin's canonical mapping.
        Garmin treats conditionTypeId as authoritative, so mismatches are rejected before upload.

        Args:
            workouts: List of workout dictionaries, each containing workout structure
                      (name, sport type, segments, etc.) — same format as upload_workout.
        """
        results = []
        for workout_data in workouts:
            try:
                warnings: list = []
                _normalize_workout_steps(workout_data, warnings)
                _validate_end_condition_steps(workout_data)
                _validate_target_type_steps(workout_data)
                result = garmin_client.upload_workout(workout_data)
                if isinstance(result, dict):
                    entry = {
                        "status": "success",
                        "workout_id": result.get('workoutId'),
                        "name": result.get('workoutName'),
                        "message": "Workout uploaded successfully",
                        "warnings": warnings or None,
                    }
                    results.append({k: v for k, v in entry.items() if v is not None})
                else:
                    results.append({"status": "success", "message": "Workout uploaded successfully"})
            except Exception as e:
                results.append({
                    "status": "error",
                    "name": workout_data.get('workoutName'),
                    "message": f"Error uploading workout: {str(e)}"
                })

        total = len(results)
        succeeded = sum(1 for r in results if r["status"] == "success")
        return json.dumps({
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "results": results
        }, indent=2)

    @app.tool()
    async def delete_workout(workout_id: int, confirm: bool = False) -> str:
        """Delete a workout from Garmin Connect

        Permanently removes a workout from your Garmin Connect workout library.
        This cannot be undone. Call once with confirm=false (the default) to
        preview the workout, then call again with confirm=true to delete it.

        Args:
            workout_id: ID of the workout to delete (get IDs from get_workouts)
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        try:
            preview = _workout_preview(garmin_client, workout_id)
            if not confirm:
                return json.dumps(
                    {
                        "status": "needs_confirmation",
                        "workout": preview,
                        "message": (
                            "This permanently deletes the workout from Garmin Connect "
                            "and cannot be undone. Call again with confirm=true to proceed."
                        ),
                    },
                    indent=2,
                )

            # Use the high-level garminconnect method. In garminconnect 0.3.2,
            # client.delete(..., api=True) returns resp.json() (a dict), not a
            # Response, so checking response.status_code raises AttributeError.
            # Delegate to the library and rely on exceptions to signal failure.
            garmin_client.delete_workout(workout_id)
            print(
                "delete_workout: deleted workout "
                f"{workout_id} name={preview.get('name')!r} "
                f"at {datetime.datetime.now(datetime.timezone.utc).isoformat()}",
                file=sys.stderr,
            )
            return json.dumps({
                "status": "success",
                "workout_id": workout_id,
                "workout": preview,
                "message": f"Workout {workout_id} deleted successfully"
            }, indent=2)
        except Exception as e:
            return json.dumps({
                "status": "failed",
                "workout_id": workout_id,
                "message": f"Failed to delete workout: {str(e)}"
            }, indent=2)

    @app.tool()
    async def delete_workouts(workout_ids: list[int], confirm: bool = False) -> str:
        """Delete multiple workouts from Garmin Connect in a single call

        Permanently removes multiple workouts from your Garmin Connect workout library.
        This cannot be undone. Call once with confirm=false (the default) to
        preview the workouts, then call again with confirm=true to delete them.

        Args:
            workout_ids: List of workout IDs to delete (get IDs from get_workouts)
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        previews = [_workout_preview(garmin_client, workout_id) for workout_id in workout_ids]
        if not confirm:
            return json.dumps(
                {
                    "status": "needs_confirmation",
                    "total": len(workout_ids),
                    "workouts": previews,
                    "message": (
                        "This permanently deletes these workouts from Garmin Connect "
                        "and cannot be undone. Call again with confirm=true to proceed."
                    ),
                },
                indent=2,
            )

        results = []
        for workout_id, preview in zip(workout_ids, previews):
            try:
                # See note in delete_workout: high-level call avoids the
                # garminconnect 0.3.2 dict-vs-Response trap.
                garmin_client.delete_workout(workout_id)
                print(
                    "delete_workouts: deleted workout "
                    f"{workout_id} name={preview.get('name')!r} "
                    f"at {datetime.datetime.now(datetime.timezone.utc).isoformat()}",
                    file=sys.stderr,
                )
                results.append({
                    "status": "success",
                    "workout_id": workout_id,
                    "workout": preview,
                    "message": f"Workout {workout_id} deleted successfully"
                })
            except Exception as e:
                results.append({
                    "status": "error",
                    "workout_id": workout_id,
                    "message": f"Error deleting workout: {str(e)}"
                })

        total = len(results)
        succeeded = sum(1 for r in results if r["status"] == "success")
        return json.dumps({
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "results": results
        }, indent=2)

    @app.tool()
    async def get_scheduled_workouts(start_date: str, end_date: str) -> str:
        """Get scheduled workouts between two dates with curated summary list

        Returns workouts that have been scheduled on the Garmin Connect calendar,
        including their scheduled dates and completion status.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        try:
            _validate_date(start_date, "start_date")
            _validate_date(end_date, "end_date")
            # Query for scheduled workouts using GraphQL
            query = {
                "query": f'query{{workoutScheduleSummariesScalar(startDate:"{start_date}", endDate:"{end_date}")}}'
            }
            result = garmin_client.query_garmin_graphql(query)

            error = _graphql_error_text(result)
            data = result.get("data") if isinstance(result, dict) else None
            scheduled = (data or {}).get("workoutScheduleSummariesScalar") or []

            if error and not scheduled:
                return f"Error retrieving scheduled workouts: {error}"
            if not scheduled:
                return f"No workouts scheduled between {start_date} and {end_date}."

            # Curate the scheduled workout list
            curated = {
                "count": len(scheduled),
                "date_range": {"start": start_date, "end": end_date},
                "scheduled_workouts": [_curate_scheduled_workout(s) for s in scheduled]
            }
            if error:
                curated["warning"] = f"The list may be incomplete. {error}"

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving scheduled workouts: {str(e)}"

    @app.tool()
    async def get_garmin_coach_workouts(calendar_date: str) -> str:
        """Get Garmin Coach workouts around the given date

        Returns workouts from the active Garmin Coach/training plan, including
        plan metadata, workout identifiers, dates, sport, duration, completion
        status, rest days, race days, and workout intent when Garmin provides
        them. Adaptive plans expose only Garmin's currently generated window,
        typically the current week; future dates may return no workouts even
        while a plan is active. The count includes rest-day entries.

        Garmin's standalone Daily Suggested Workouts are generated on compatible
        devices. As of July 31, 2026, no supported or known Garmin Connect
        web/API endpoint, including those exposed by this project's
        python-garminconnect dependency, returns the device's upcoming DSW
        schedule. This tool returns Garmin Coach/training-plan workouts and does
        not synthesize device-generated suggestions.

        This is the preferred tool for Garmin Coach requests. The legacy
        get_training_plan_workouts tool returns the same data; do not call both.

        Adaptive Coach plans typically expose workout_uuid; other plan families
        may expose numeric workout_id. Pass whichever identifier is present to
        get_workout_by_id. Rest-day UUIDs may return minimal detail without
        workout segments.

        Args:
            calendar_date: Reference date in YYYY-MM-DD format (returns week's workouts)
        """
        try:
            return _get_garmin_coach_workouts(calendar_date)
        except Exception as e:
            return f"Error retrieving Garmin Coach workouts: {str(e)}"

    @app.tool()
    async def get_training_plan_workouts(calendar_date: str) -> str:
        """Compatibility alias for get_garmin_coach_workouts

        Prefer get_garmin_coach_workouts for new requests. This legacy tool
        returns the same Garmin Coach/training-plan data; do not call both for
        one request. Adaptive plans expose only Garmin's currently generated
        window, typically the current week; future dates may return no workouts
        even while a plan is active.

        Adaptive training plans typically expose workout_uuid; other plan
        families may expose numeric workout_id. Pass whichever identifier is
        present to get_workout_by_id. The returned count includes rest days.

        Args:
            calendar_date: Reference date in YYYY-MM-DD format (returns week's workouts)
        """
        try:
            return _get_garmin_coach_workouts(calendar_date)
        except Exception as e:
            return f"Error retrieving training plan workouts: {str(e)}"

    @app.tool()
    async def schedule_workout(workout_id: int, calendar_date: str) -> str:
        """Schedule a workout to a specific calendar date

        This adds an existing workout from your Garmin workout library
        to your Garmin Connect calendar on the specified date.
        When Garmin includes a calendar-entry ID in the POST response,
        it is returned as scheduled_workout_id (distinct from workout_id).

        Idempotent: if the workout is already scheduled for that date, this
        is a no-op that reports success without creating a duplicate entry.

        Args:
            workout_id: ID of the workout to schedule (get IDs from get_workouts)
            calendar_date: Date to schedule the workout in YYYY-MM-DD format
        """
        try:
            _validate_date(calendar_date, "calendar_date")
        except ValueError as e:
            return json.dumps({
                "status": "failed",
                "workout_id": workout_id,
                "scheduled_date": calendar_date,
                "message": str(e),
            }, indent=2)

        try:
            already_scheduled, check_warning = _check_already_scheduled(
                workout_id, calendar_date
            )
            if already_scheduled:
                return json.dumps({
                    "status": "success",
                    "workout_id": workout_id,
                    "scheduled_date": calendar_date,
                    "idempotent": True,
                    "message": (
                        f"Workout {workout_id} already scheduled for "
                        f"{calendar_date} — no action taken"
                    )
                }, indent=2)

            url = f"workout-service/schedule/{workout_id}"
            response = garmin_client.client.post("connectapi", url, json={"date": calendar_date})

            if 200 <= response.status_code < 300:
                entry = {
                    "status": "success",
                    "workout_id": workout_id,
                    "scheduled_date": calendar_date,
                    "message": f"Successfully scheduled workout {workout_id} for {calendar_date}"
                }
                scheduled_id = _schedule_response_id(response)
                if scheduled_id is not None:
                    entry["scheduled_workout_id"] = scheduled_id
                if check_warning:
                    entry["warning"] = check_warning
                return json.dumps(entry, indent=2)
            else:
                return json.dumps({
                    "status": "failed",
                    "workout_id": workout_id,
                    "scheduled_date": calendar_date,
                    "http_status": response.status_code,
                    "message": f"Failed to schedule workout: HTTP {response.status_code}"
                }, indent=2)
        except Exception as e:
            return f"Error scheduling workout: {str(e)}"

    @app.tool()
    async def schedule_workouts(schedules: list[dict]) -> str:
        """Schedule multiple workouts to specific calendar dates

        This adds workouts to your Garmin Connect calendar in a single call.
        Each item can either reference an existing workout by ID, or provide
        inline workout_data to upload-and-schedule in one step.
        Successful POST results include scheduled_workout_id when Garmin's
        response supplies a calendar-entry ID; no extra request is made.

        Args:
            schedules: List of workout schedules, each with:
                - calendar_date (str): Date to schedule the workout in YYYY-MM-DD format (required)
                - workout_id (int): ID of an existing workout to schedule (required unless workout_data is provided)
                - workout_data (dict): Inline workout JSON to upload first, then schedule (optional).
                  When provided, workout_id is not required. Uses the same structure and
                  target-value rules as upload_workout; pace targets are in m/s, not
                  min/km (5:00/km = 3.333 m/s).

        Examples:
            Schedule existing workouts by ID:
            [{"workout_id": 123456, "calendar_date": "2024-01-15"},
             {"workout_id": 789012, "calendar_date": "2024-01-17"}]

            Upload and schedule inline:
            [{"calendar_date": "2024-01-15", "workout_data": {"workoutName": "Easy Run", ...}},
             {"workout_id": 789012, "calendar_date": "2024-01-17"}]
        """
        results = []
        for item in schedules:
            workout_id = item.get("workout_id")
            calendar_date = item.get("calendar_date")
            workout_data = item.get("workout_data")

            if calendar_date is None:
                results.append({
                    "status": "failed",
                    "workout_id": workout_id,
                    "scheduled_date": calendar_date,
                    "message": "Missing required field: calendar_date"
                })
                continue

            try:
                _validate_date(calendar_date, "calendar_date")
            except ValueError as e:
                results.append({
                    "status": "failed",
                    "workout_id": workout_id,
                    "scheduled_date": calendar_date,
                    "message": str(e),
                })
                continue

            if workout_id is None and workout_data is None:
                results.append({
                    "status": "failed",
                    "workout_id": None,
                    "scheduled_date": calendar_date,
                    "message": "Missing required fields: provide either workout_id or workout_data"
                })
                continue

            try:
                workout_name = None

                entry_warnings: list = []
                if workout_data is not None:
                    # Upload the workout first, then use the returned ID to schedule
                    _normalize_workout_steps(workout_data, entry_warnings)
                    _validate_end_condition_steps(workout_data)
                    _validate_target_type_steps(workout_data)
                    upload_result = garmin_client.upload_workout(workout_data)
                    if not isinstance(upload_result, dict) or upload_result.get('workoutId') is None:
                        results.append({
                            "status": "failed",
                            "scheduled_date": calendar_date,
                            "message": "Upload succeeded but no workout_id returned"
                        })
                        continue
                    workout_id = upload_result['workoutId']
                    workout_name = upload_result.get('workoutName')

                # Garmin reports workoutId as an int; a string id ("123")
                # would never match in the pre-check and get double-booked.
                workout_id = int(workout_id)

                already_scheduled, check_warning = _check_already_scheduled(
                    workout_id, calendar_date
                )
                if already_scheduled:
                    entry = {
                        "status": "success",
                        "workout_id": workout_id,
                        "scheduled_date": calendar_date,
                        "idempotent": True,
                        "message": (
                            f"Workout {workout_id} already scheduled for "
                            f"{calendar_date} — no action taken"
                        )
                    }
                    if workout_name:
                        entry["workout_name"] = workout_name
                    if entry_warnings:
                        entry["warnings"] = entry_warnings
                    results.append(entry)
                    continue

                url = f"workout-service/schedule/{workout_id}"
                response = garmin_client.client.post("connectapi", url, json={"date": calendar_date})

                if 200 <= response.status_code < 300:
                    entry = {
                        "status": "success",
                        "workout_id": workout_id,
                        "scheduled_date": calendar_date,
                        "message": f"Successfully scheduled workout {workout_id} for {calendar_date}"
                    }
                    scheduled_id = _schedule_response_id(response)
                    if scheduled_id is not None:
                        entry["scheduled_workout_id"] = scheduled_id
                    if check_warning:
                        entry["warning"] = check_warning
                    if workout_name:
                        entry["workout_name"] = workout_name
                    if entry_warnings:
                        entry["warnings"] = entry_warnings
                    results.append(entry)
                else:
                    results.append({
                        "status": "failed",
                        "workout_id": workout_id,
                        "scheduled_date": calendar_date,
                        "http_status": response.status_code,
                        "message": f"Failed to schedule workout: HTTP {response.status_code}"
                    })
            except Exception as e:
                results.append({
                    "status": "error",
                    "workout_id": workout_id,
                    "scheduled_date": calendar_date,
                    "message": f"Error scheduling workout: {str(e)}"
                })

        total = len(results)
        succeeded = sum(1 for r in results if r["status"] == "success")
        return json.dumps({
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "results": results
        }, indent=2)

    @app.tool()
    async def reschedule_workout(scheduled_workout_id: int, calendar_date: str) -> str:
        """Move a scheduled workout to another date on the Garmin Connect calendar

        Moves the existing calendar entry in place, so its id stays the same
        and no duplicate entry is created. Prefer this over unschedule +
        schedule. Safe to repeat: moving an entry to the date it is already
        on changes nothing.

        IMPORTANT: scheduled_workout_id is the calendar-entry id, which is
        different from the workout's id. Get it from get_scheduled_workouts
        (the "scheduled_workout_id" field), not from get_workouts.

        Args:
            scheduled_workout_id: Calendar-entry id from get_scheduled_workouts
            calendar_date: New date in YYYY-MM-DD format
        """
        try:
            _validate_date(calendar_date, "calendar_date")
        except ValueError as e:
            return json.dumps({
                "status": "failed",
                "scheduled_workout_id": scheduled_workout_id,
                "scheduled_date": calendar_date,
                "message": str(e),
            }, indent=2)

        try:
            # Garmin's schedule PUT takes the whole entry back with the new
            # date, and only the workout reference rather than the workout.
            current = garmin_client.get_scheduled_workout_by_id(scheduled_workout_id)
            if not current:
                return json.dumps({
                    "status": "failed",
                    "scheduled_workout_id": scheduled_workout_id,
                    "message": f"Scheduled workout {scheduled_workout_id} not found",
                }, indent=2)
            workout = current.get("workout") or {}
            payload = {
                **current,
                "calendarDate": calendar_date,
                "workout": {"workoutId": workout.get("workoutId")} if workout else None,
            }

            url = f"workout-service/schedule/{scheduled_workout_id}"
            response = garmin_client.client.put("connectapi", url, json=payload)

            if response.status_code in (200, 204):
                return json.dumps({
                    "status": "success",
                    "scheduled_workout_id": scheduled_workout_id,
                    "workout_id": workout.get("workoutId"),
                    "previous_date": current.get("calendarDate"),
                    "scheduled_date": calendar_date,
                    "message": (
                        f"Moved scheduled workout {scheduled_workout_id} "
                        f"to {calendar_date}"
                    ),
                }, indent=2)
            return json.dumps({
                "status": "failed",
                "scheduled_workout_id": scheduled_workout_id,
                "scheduled_date": calendar_date,
                "http_status": response.status_code,
                "message": f"Failed to reschedule workout: HTTP {response.status_code}",
            }, indent=2)
        except Exception as e:
            return json.dumps({
                "status": "failed",
                "scheduled_workout_id": scheduled_workout_id,
                "scheduled_date": calendar_date,
                "message": f"Failed to reschedule workout: {str(e)}",
            }, indent=2)

    @app.tool()
    async def unschedule_workout(scheduled_workout_id: int) -> str:
        """Remove a scheduled workout from the Garmin Connect calendar

        Deletes a calendar entry without deleting the underlying workout
        template — the workout stays in your library and can be re-scheduled.

        IMPORTANT: scheduled_workout_id is the calendar-entry id, which is
        different from the workout's id. Get it from get_scheduled_workouts
        (the "scheduled_workout_id" field), not from get_workouts.

        Note: the scheduled-workouts listing is an eventually-consistent index.
        If you just scheduled this workout, allow a moment before unscheduling
        so the id is available.

        Args:
            scheduled_workout_id: Calendar-entry id from get_scheduled_workouts
        """
        try:
            # Delegate to the high-level garminconnect method. Its client.delete
            # returns a dict ({}), not a Response, so we rely on exceptions to
            # signal failure rather than checking a status code — same pattern
            # as delete_workout.
            garmin_client.unschedule_workout(scheduled_workout_id)
            return json.dumps({
                "status": "success",
                "scheduled_workout_id": scheduled_workout_id,
                "message": f"Scheduled workout {scheduled_workout_id} removed from calendar"
            }, indent=2)
        except Exception as e:
            return json.dumps({
                "status": "failed",
                "scheduled_workout_id": scheduled_workout_id,
                "message": f"Failed to unschedule workout: {str(e)}"
            }, indent=2)

    @app.tool()
    async def unschedule_workouts(scheduled_workout_ids: list[int]) -> str:
        """Remove multiple scheduled workouts from the Garmin Connect calendar

        Deletes multiple calendar entries in a single call. The underlying
        workout templates are left intact in your library.

        IMPORTANT: each id is a calendar-entry id (the "scheduled_workout_id"
        field from get_scheduled_workouts), not a workout id.

        Args:
            scheduled_workout_ids: List of calendar-entry ids from get_scheduled_workouts
        """
        results = []
        for scheduled_workout_id in scheduled_workout_ids:
            try:
                # See note in unschedule_workout: high-level call returns a dict,
                # so rely on exceptions to signal failure.
                garmin_client.unschedule_workout(scheduled_workout_id)
                results.append({
                    "status": "success",
                    "scheduled_workout_id": scheduled_workout_id,
                    "message": f"Scheduled workout {scheduled_workout_id} removed from calendar"
                })
            except Exception as e:
                results.append({
                    "status": "error",
                    "scheduled_workout_id": scheduled_workout_id,
                    "message": f"Error unscheduling workout: {str(e)}"
                })

        total = len(results)
        succeeded = sum(1 for r in results if r["status"] == "success")
        return json.dumps({
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "results": results
        }, indent=2)

    @app.tool()
    async def update_workout(workout_id: int, workout_data: dict) -> str:
        """Replace a workout in the library, keeping its ID and calendar dates

        Garmin replaces the whole workout, so start from
        get_workout_by_id(workout_id, raw=true), change what is needed and send
        all of it back. The format rules of upload_workout apply.

        Args:
            workout_id: ID of the workout to change (from get_workouts)
            workout_data: The complete workout in Garmin's JSON format
        """
        tracker = WriteTracker("update_workout", "Error updating workout")
        try:
            _require_positive_id(workout_id, "workout_id")
            if not workout_data.get("workoutSegments"):
                raise ValueError(
                    "workout_data must be the complete workout, including workoutSegments"
                )
            # garminconnect overwrites workoutId in the data with workout_id.
            data_id = workout_data.get("workoutId")
            if data_id is not None and str(data_id) != str(workout_id):
                raise ValueError(
                    f"workout_data is workout {data_id}, not {workout_id}; "
                    "use copy_workout to make a new workout from it"
                )
            warnings: list = []
            _normalize_workout_steps(workout_data, warnings)
            _validate_end_condition_steps(workout_data)
            _validate_target_type_steps(workout_data)
            _validate_repeat_iterations(workout_data)
            tracker.sending()
            garmin_client.update_workout(workout_id, workout_data)
            tracker.committed()
            result = {
                "status": "success",
                "workout_id": workout_id,
                "name": workout_data.get("workoutName"),
            }
            if warnings:
                result["warnings"] = warnings
            return json.dumps(result, indent=2)
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def copy_workout(workout_id: int, name: str) -> str:
        """Copy a workout in the library under a new name

        Args:
            workout_id: ID of the workout to copy (from get_workouts)
            name: Name of the copy
        """
        tracker = WriteTracker("copy_workout", "Error copying workout")
        try:
            _require_positive_id(workout_id, "workout_id")
            if not name.strip():
                raise ValueError("name must not be empty")
            tracker.sending()
            copy = garmin_client.copy_workout(workout_id, name)
            tracker.committed()
            return json.dumps(
                {
                    "status": "success",
                    "workout_id": copy.get("workoutId"),
                    "name": copy.get("workoutName"),
                },
                indent=2,
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def search_training_plans(
        goal: Optional[Literal["5k", "10k", "HalfMarathon", "Marathon", "RunningOther"]] = None,
    ) -> str:
        """Find Garmin's ready-made running plans for schedule_training_plan

        Adaptive Garmin Coach plans are not listed, because they can only be
        started in Garmin Connect.

        Args:
            goal: Only plans for this goal (default: all)
        """
        try:
            filters = {"categories": "STATIC", "types": "Running"}
            if goal:
                filters["subTypes"] = goal
            limit = 100
            result = garmin_client.search_training_plans(1, limit, **filters) or {}
            plans = [_curate_training_plan(p) for p in result.get("trainingPlanList") or []]
            found = {"count": len(plans), "plans": plans}
            if len(plans) >= limit:
                found["note"] = f"Only the first {limit} plans are shown; set goal to narrow them."
            return json.dumps(found, indent=2)
        except Exception as e:
            return f"Error searching training plans: {str(e)}"

    @app.tool()
    async def get_training_plans() -> str:
        """Get the training plans the user has scheduled, with their dates"""
        try:
            plans = [_curate_training_plan(p) for p in _scheduled_training_plans()]
            return json.dumps({"count": len(plans), "plans": plans}, indent=2)
        except Exception as e:
            return f"Error retrieving training plans: {str(e)}"

    @app.tool()
    async def schedule_training_plan(plan_id: int, start_date: str) -> str:
        """Put a ready-made training plan on the calendar

        Adds every workout of the plan to the calendar, usually several a week
        for months. delete_training_plan removes them all again.

        Args:
            plan_id: ID of the plan (from search_training_plans)
            start_date: First day of the plan in YYYY-MM-DD format
        """
        tracker = WriteTracker(
            "schedule_training_plan",
            "Error scheduling training plan",
            check_with="get_training_plans",
        )
        try:
            _validate_date(start_date)
            _require_positive_id(plan_id, "plan_id")
            tracker.sending()
            # Garmin schedules the plan on a GET. The library's own method goes
            # through its connectapi(), which retries a GET after a timeout or
            # 5xx and could schedule the plan again, so send it once here.
            plan = garmin_client.client.request(
                "GET",
                "connectapi",
                f"/trainingplan-service/trainingplan/schedule/{plan_id}",
                params={"startDate": start_date},
            ).json()
            tracker.committed()
            return json.dumps(
                {"status": "success", "plan": _curate_training_plan(plan)}, indent=2
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def delete_training_plan(plan_id: int, confirm: bool = False) -> str:
        """Remove a scheduled training plan and its workouts from the calendar

        This cannot be undone. Call once with confirm=false (the default) to
        preview the plan, then call again with confirm=true to delete it.

        Args:
            plan_id: ID of the scheduled plan (from get_training_plans), not the
                ID from search_training_plans
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        tracker = WriteTracker("delete_training_plan", "Error deleting training plan")
        try:
            plan = next(
                (
                    _curate_training_plan(p)
                    for p in _scheduled_training_plans()
                    if p.get("trainingPlanId") == plan_id
                ),
                None,
            )
            if plan is None:
                raise ValueError(f"No scheduled training plan with ID {plan_id}")
            if not confirm:
                return json.dumps(
                    {
                        "status": "needs_confirmation",
                        "plan": plan,
                        "message": (
                            "This removes the plan and its workouts from the calendar "
                            "and cannot be undone. Call again with confirm=true to proceed."
                        ),
                    },
                    indent=2,
                )
            tracker.sending()
            garmin_client.delete_training_plan(plan_id)
            tracker.committed()
            return json.dumps({"status": "success", "deleted": plan}, indent=2)
        except Exception as e:
            return tracker.error(e)

    return app
