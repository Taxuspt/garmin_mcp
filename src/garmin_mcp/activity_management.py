"""
Activity Management functions for Garmin Connect MCP Server
"""
import json
import datetime
import sys
from typing import Any, Dict, List, Optional, Union

from garmin_mcp.ids import numeric_id
from garmin_mcp.local_time import user_timezone_name
from garmin_mcp.write_errors import WriteTracker

# FIT stores lap distance as uint32 centimetres. A device that writes a small
# negative distance (seen on zero-length laps at a lap/stop boundary) wraps it
# to just under 2**32 / 100 m, e.g. -4 cm -> 42,949,672.92 m. Garmin's own
# splits API passes the wrapped value through unchanged.
_UINT32_DISTANCE_WRAP_M = 2**32 / 100
_MAX_WRAPPED_NEGATIVE_M = 1000.0


def sanitize_lap_distance(value):
    """Return ``value``, or None if it is a wrapped-around negative distance."""
    if (
        isinstance(value, (int, float))
        and _UINT32_DISTANCE_WRAP_M - _MAX_WRAPPED_NEGATIVE_M <= value <= _UINT32_DISTANCE_WRAP_M
    ):
        return None
    return value

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client, _activity_types_cache
    garmin_client = client
    _activity_types_cache = None


# Garmin's activity search accepts only top-level activity types (parent "all",
# typeId 17). A sub type such as strength_training (parent fitness_equipment)
# is rejected with HTTP 400 "Activity type cannot be an activity sub type".
_ALL_ACTIVITY_TYPES_ID = 17
_activity_types_cache: Optional[list] = None


def _resolve_activity_filter(client: Any, type_key: str) -> Optional[Dict[str, Any]]:
    """Return the parent type to search with when ``type_key`` is a sub type.

    None means the key can be sent as is: it is top level, unknown, or the type
    list could not be read (Garmin then reports its own error).
    """
    global _activity_types_cache
    types = _activity_types_cache
    if types is None:
        try:
            types = client.get_activity_types()
        except Exception:
            return None
        if not isinstance(types, list):
            return None
        _activity_types_cache = types
    by_id = {t.get("typeId"): t for t in types if isinstance(t, dict)}
    match = next(
        (t for t in by_id.values() if t.get("typeKey") == type_key), None
    )
    if not match:
        return None
    parent_id = match.get("parentTypeId")
    if parent_id in (None, _ALL_ACTIVITY_TYPES_ID):
        return None
    parent = by_id.get(parent_id)
    if not parent or not parent.get("typeKey"):
        return None
    return {"parent_type_key": parent["typeKey"], "type_id": match.get("typeId")}


def _activity_preview(client: Any, activity_id: int) -> Dict[str, Any]:
    """Build a compact preview of an activity before deleting it."""
    preview: Dict[str, Any] = {"activity_id": activity_id}

    activity = None
    try:
        activity = client.get_activity(activity_id)
    except Exception:
        activity = None

    if isinstance(activity, dict) and activity:
        summary = activity.get("summaryDTO")
        summary = summary if isinstance(summary, dict) else {}
        type_dto = activity.get("activityTypeDTO")
        type_dto = type_dto if isinstance(type_dto, dict) else {}
        preview.update(
            {
                "name": activity.get("activityName"),
                "type": type_dto.get("typeKey"),
                "start_time": summary.get("startTimeLocal") or activity.get("startTimeLocal"),
                "distance_meters": summary.get("distance") or activity.get("distance"),
                "duration_seconds": summary.get("duration") or activity.get("duration"),
            }
        )
        return {key: value for key, value in preview.items() if value is not None}

    get_activities = getattr(client, "get_activities", None)
    if not callable(get_activities):
        return preview
    try:
        items = get_activities(0, 50)
    except Exception:
        items = None
    if not isinstance(items, list):
        return preview
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("activityId")) != str(activity_id):
            continue
        type_info = item.get("activityType")
        type_info = type_info if isinstance(type_info, dict) else {}
        preview.update(
            {
                "name": item.get("activityName"),
                "type": type_info.get("typeKey"),
                "start_time": item.get("startTimeLocal"),
                "distance_meters": item.get("distance"),
                "duration_seconds": item.get("duration"),
            }
        )
        break
    return {key: value for key, value in preview.items() if value is not None}


def _put_activity_update(activity_id: int, payload: Dict[str, Any]) -> Any:
    """Send a partial activity update via PUT to the activity-service endpoint.

    Garmin's activity endpoint accepts a partial ActivityDTO keyed by
    activityId, so callers only include the top-level fields they want to
    change. This mirrors how the library's set_activity_name works.
    """
    url = f"{garmin_client.garmin_connect_activity}/{activity_id}"
    body = {"activityId": activity_id, **payload}
    return garmin_client.client.put("connectapi", url, json=body, api=True)


def _update_activity_summary(activity_id: int, fields: Dict[str, Any]) -> Any:
    """Update fields nested in an activity's summaryDTO.

    Garmin merges a partial summaryDTO into the stored summary, so we send only
    the fields being changed and the other recorded metrics are preserved.

    We deliberately avoid a read-modify-write. The full summaryDTO returned by
    get_activity contains a complete GPS coordinate pair (startLatitude and
    startLongitude); PUTting both halves of a coordinate together is rejected by
    the endpoint with a 400. Each field is individually writable, so it is the
    coordinate pair specifically that trips validation, and a minimal update
    sidesteps it.
    """
    return _put_activity_update(activity_id, {"summaryDTO": fields})


def _positive_number(value: Any) -> Optional[float]:
    """Return a finite positive float, otherwise None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0 or number == float("inf") or number != number:
        return None
    return number


# Slack for float storage and centimetre rounding, far below one pool length.
_SWIM_DISTANCE_TOLERANCE_M = 0.05


def _swim_pace(distance_m: Any, seconds: Any, unit_key: Any) -> Optional[str]:
    """Format pace as m:ss per 100 m, or per 100 yd for a yard pool."""
    distance_m = _positive_number(distance_m)
    seconds = _positive_number(seconds)
    if distance_m is None or seconds is None:
        return None
    yards = str(unit_key or "").lower().startswith("yard")
    pace = round(seconds / distance_m * (91.44 if yards else 100))
    return f"{pace // 60}:{pace % 60:02d} /100{'yd' if yards else 'm'}"


def _pool_swim_paces(
    summary: Dict[str, Any], old_distance: float, new_distance: float
) -> Dict[str, str]:
    """Average paces before and after a distance change; swim time is unchanged.

    Total pace includes rest at the wall and moving pace does not. Garmin's
    stored average speed is reported separately because this tool does not
    write it, so it may or may not follow the new distance.
    """
    unit = (summary.get("unitOfPoolLength") or {}).get("unitKey")
    total, moving = summary.get("duration"), summary.get("movingDuration")
    paces = {
        "current_total_pace": _swim_pace(old_distance, total, unit),
        "new_total_pace": _swim_pace(new_distance, total, unit),
        "current_moving_pace": _swim_pace(old_distance, moving, unit),
        "new_moving_pace": _swim_pace(new_distance, moving, unit),
        "garmin_stored_pace": _swim_pace(summary.get("averageSpeed"), 1, unit),
    }
    return {key: value for key, value in paces.items() if value is not None}


def _saved_pool_swim_summary(activity_id: int) -> Dict[str, Any]:
    """Read back the summary fields written by set_pool_swim_length_count."""
    activity = garmin_client.get_activity(activity_id) or {}
    summary = activity.get("summaryDTO")
    if not summary:
        raise ValueError(f"activity {activity_id} had no summary on read-back")
    saved = {
        "active_lengths": summary.get("numberOfActiveLengths"),
        "distance_meters": summary.get("distance"),
    }
    unit = (summary.get("unitOfPoolLength") or {}).get("unitKey")
    pace = _swim_pace(summary.get("averageSpeed"), 1, unit)
    if pace is not None:
        saved["garmin_stored_pace"] = pace
    return saved


def _effective_pool_length(
    summary: Dict[str, Any], distance: float, lengths: int
) -> float:
    """Return the pool length in metres, not trusting a mismatched distance.

    Distance / count is the most precise source while the two agree. If they
    are off by half a length or more (for example Garmin saved a new count but
    kept the old distance), use the pool length stored on the activity.
    """
    derived = distance / lengths
    stored = _positive_number(summary.get("poolLength"))
    if stored is None:
        return derived
    # Accept metres, centimetres, or yards for a yard pool.
    candidates = [stored, stored / 100]
    unit = (summary.get("unitOfPoolLength") or {}).get("unitKey")
    if str(unit or "").lower().startswith("yard"):
        candidates.append(stored * 0.9144)
    nominal = min(candidates, key=lambda value: abs(value - derived))
    if abs(distance - nominal * lengths) < nominal / 2:
        return derived
    return nominal


def _pool_swim_state(activity_id: int) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Return a pool swim's current length state and its raw summaryDTO."""
    activity = garmin_client.get_activity(activity_id) or {}
    summary = activity.get("summaryDTO") or {}
    activity_type = (activity.get("activityTypeDTO") or {}).get("typeKey")
    if activity_type not in {"lap_swimming", "pool_swimming"}:
        raise ValueError(
            f"activity {activity_id} is {activity_type or 'an unknown type'}, not a pool swim"
        )

    splits = garmin_client.get_activity_splits(activity_id) or {}
    laps = splits.get("lapDTOs") or []
    split_lengths = sum(
        int(lap.get("numberOfActiveLengths") or 0)
        for lap in laps
        if isinstance(lap, dict)
    )
    nested_lengths = sum(
        len(lap.get("lengthDTOs") or [])
        for lap in laps
        if isinstance(lap, dict)
    )

    summary_lengths = summary.get("numberOfActiveLengths")
    try:
        summary_lengths = int(summary_lengths) if summary_lengths is not None else 0
    except (TypeError, ValueError):
        summary_lengths = 0
    current_lengths = summary_lengths or split_lengths or nested_lengths
    if current_lengths <= 0:
        raise ValueError(f"activity {activity_id} has no active pool lengths")

    distance = _positive_number(summary.get("distance"))
    if distance is None:
        lap_distances = [
            sanitize_lap_distance(lap.get("distance"))
            for lap in laps
            if isinstance(lap, dict)
        ]
        valid_distances = [
            value for value in (_positive_number(v) for v in lap_distances)
            if value is not None
        ]
        distance = sum(valid_distances) or None
    if distance is None:
        raise ValueError(f"activity {activity_id} has no usable swim distance")

    pool_length_meters = _effective_pool_length(summary, distance, current_lengths)
    if not 1 <= pool_length_meters <= 150:
        raise ValueError(
            f"activity {activity_id} implies an invalid pool length of "
            f"{pool_length_meters:.3f} m"
        )

    return {
        "activity_id": activity_id,
        "name": activity.get("activityName"),
        "type": activity_type,
        "current_active_lengths": current_lengths,
        "summary_active_lengths": summary_lengths or None,
        "split_active_lengths": split_lengths or None,
        "nested_length_records": nested_lengths or None,
        "current_distance_meters": distance,
        "effective_pool_length_meters": pool_length_meters,
        "pool_length": summary.get("poolLength"),
        "pool_length_unit": (summary.get("unitOfPoolLength") or {}).get("unitKey"),
    }, summary


def _build_exercise_sets(sets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert friendly set dicts into Garmin's exerciseSets wire format.

    Mirrors what the Garmin Connect web editor sends: weight in grams with -1
    meaning unweighted, the exercise name nulled when it equals the category,
    and rest as a separate REST set following the active set it belongs to.
    """
    out: List[Dict[str, Any]] = []
    for i, s in enumerate(sets, start=1):
        category = str(s.get("category") or "").strip().upper()
        if not category:
            raise ValueError(f"set {i}: category is required")
        name = str(s.get("exercise_name") or "").strip().upper() or None

        if s.get("weight_kg") is not None and s.get("weight_lb") is not None:
            raise ValueError(f"set {i}: give weight_kg or weight_lb, not both")
        if s.get("weight_kg") is not None:
            kg = float(s["weight_kg"])
        elif s.get("weight_lb") is not None:
            kg = float(s["weight_lb"]) * 0.45359237
        else:
            kg = None
        if kg is not None and kg < 0:
            raise ValueError(f"set {i}: weight cannot be negative")

        reps = s.get("reps")
        if reps is not None and (int(reps) != reps or reps < 0):
            raise ValueError(f"set {i}: reps must be a non-negative whole number")

        out.append({
            "setType": "ACTIVE",
            "exercises": [{
                "category": category,
                "name": None if name == category else name,
                "probability": 100,
            }],
            "repetitionCount": None if reps is None else int(reps),
            "weight": -1 if kg is None else round(kg * 1000),
            "duration": s.get("duration_seconds"),
        })
        if s.get("rest_seconds"):
            out.append({
                "setType": "REST",
                "exercises": [],
                "repetitionCount": None,
                "weight": -1,
                "duration": s["rest_seconds"],
            })
    return out


def register_tools(app):
    """Register all activity management tools with the MCP server app"""

    @app.tool()
    async def get_activities_by_date(
        start_date: str,
        end_date: str,
        activity_type: str = "",
        page: int = 0,
        page_size: int = 100,
    ) -> str:
        """Get activities between specified dates with pagination support.

        For accounts with large activity histories, broad date ranges can return
        thousands of activities in a single response. Use page and page_size to
        retrieve activities in manageable chunks and avoid "result too large" errors.
        Activities are ordered newest-first.

        Pagination: when has_more is true the response includes next_page — pass
        that value as page on the next call to retrieve the following page. Repeat
        until has_more is false.

        Note: total_count for a date range is not available from the Garmin API
        without fetching all results. Use has_more / next_page to walk pages.

        Each activity includes an event_type field with values such as:
          - "race"          — explicitly tagged as a race by the user
          - "training"      — explicitly tagged as a training activity
          - "uncategorized" — no event type set; common for Peloton imports and
                              untagged outdoor runs. Distinct from "training":
                              filter for races with event_type == "race" rather
                              than excluding "training", since many non-race
                              activities appear as "uncategorized" not "training"
          - field absent    — API returned no eventType for this activity; not
                              observed in practice in any activity back to 2012
                              (oldest activities sampled on this account)

        start_time is the activity's local time; start_time_gmt is GMT (UTC).

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
            activity_type: Optional activity type filter (e.g., cycling, running,
                swimming, strength_training). Garmin's search only accepts top-level
                types; for a sub type such as strength_training or lap_swimming the
                tool searches its parent type and keeps only matching activities,
                so a page can hold fewer than page_size results (or none) while
                has_more is still true.
            page: Zero-based page number (default 0)
            page_size: Number of activities per page, max 200 (default 100)
        """
        try:
            # Clamp page_size to [1, 200]
            page_size = min(max(1, page_size), 200)
            start = page * page_size

            # Call the Garmin API directly with explicit pagination params.
            # The library's get_activities_by_date auto-fetches ALL matching
            # activities in a loop (hardcoded limit=20 per request), which causes
            # "Tool result is too large" errors on accounts with large histories.
            # Calling connectapi directly lets us fetch exactly one page at a time.
            params: Dict[str, Any] = {
                "startDate": start_date,
                "endDate": end_date,
                "start": str(start),
                "limit": str(page_size),
            }
            sub_type = None
            if activity_type:
                sub_type = _resolve_activity_filter(garmin_client, activity_type)
                params["activityType"] = (
                    sub_type["parent_type_key"] if sub_type else activity_type
                )
                if sub_type:
                    # The library's get_activities sends the sub type this way;
                    # the local filter below stays in case Garmin ignores it.
                    params["activitySubType"] = activity_type

            activities = garmin_client.connectapi(
                garmin_client.garmin_connect_activities,
                params=params,
            )
            raw_count = len(activities or [])
            if sub_type and activities:
                activities = [
                    a for a in activities
                    if (a.get("activityType") or {}).get("typeKey") == activity_type
                ]

            # has_more follows the raw page from Garmin: a sub-type filter can
            # empty a page that is not the last one.
            has_more = raw_count == page_size
            curated: Dict[str, Any] = {
                "count": len(activities or []),
                "page": page,
                "page_size": page_size,
                "has_more": has_more,
                "date_range": {"start": start_date, "end": end_date},
                "activities": [],
            }
            if sub_type:
                curated["type_filter"] = {
                    "requested": activity_type,
                    "searched_parent_type": sub_type["parent_type_key"],
                    "note": "Garmin only accepts top-level types as activityType; the sub type is "
                            "sent as activitySubType and also filtered here.",
                }
            if has_more:
                curated["next_page"] = page + 1
            if not activities:
                return json.dumps(curated, indent=2)

            for a in activities:
                activity = {
                    "id": a.get('activityId'),
                    "name": a.get('activityName'),
                    "type": (a.get('activityType') or {}).get('typeKey'),
                    "event_type": (a.get('eventType') or {}).get('typeKey'),
                    "start_time": a.get('startTimeLocal'),
                    "start_time_gmt": a.get('startTimeGMT'),
                    "distance_meters": a.get('distance'),
                    "duration_seconds": a.get('duration'),
                    "calories": a.get('calories'),
                    "avg_hr_bpm": a.get('averageHR'),
                    "max_hr_bpm": a.get('maxHR'),
                    "steps": a.get('steps'),
                    "elevation_gain_meters": a.get('elevationGain'),
                    "elevation_loss_meters": a.get('elevationLoss'),
                }
                # Remove None values
                activity = {k: v for k, v in activity.items() if v is not None}
                curated["activities"].append(activity)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activities by date: {str(e)}"

    @app.tool()
    async def get_activities_fordate(date: str) -> str:
        """Get activities for a specific date

        start_time is the activity's local time; start_time_gmt is GMT (UTC).

        Args:
            date: Date in YYYY-MM-DD format
        """
        try:
            data = garmin_client.get_activities_fordate(date)
            if not data:
                return f"No activities found for {date}"

            # Extract just the activities, not the embedded HR data
            activities_data = data.get('ActivitiesForDay') or {}
            payload = activities_data.get('payload') or []

            if not payload:
                return f"No activities found for {date}"

            curated = {
                "date": date,
                "count": len(payload),
                "activities": []
            }

            for a in payload:
                activity = {
                    "id": a.get('activityId'),
                    "name": a.get('activityName'),
                    "type": (a.get('activityType') or {}).get('typeKey'),
                    "event_type": (a.get('eventType') or {}).get('typeKey'),
                    "start_time": a.get('startTimeLocal'),
                    "start_time_gmt": a.get('startTimeGMT'),
                    "distance_meters": a.get('distance'),
                    "duration_seconds": a.get('duration'),
                    "calories": a.get('calories'),
                    "avg_hr_bpm": a.get('averageHR'),
                    "steps": a.get('steps'),
                    "lap_count": a.get('lapCount'),
                    "moderate_intensity_minutes": a.get('moderateIntensityMinutes'),
                    "vigorous_intensity_minutes": a.get('vigorousIntensityMinutes'),
                }
                # Remove None values
                activity = {k: v for k, v in activity.items() if v is not None}
                curated["activities"].append(activity)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activities for date: {str(e)}"

    @app.tool()
    async def get_activity(activity_id: Union[int, str]) -> str:
        """Get detailed information for a single activity.

        Returns a comprehensive summary including timing, distance, heart rate,
        elevation, training effect, and an event_type field. Common event_type
        values: "race", "training", "uncategorized" (no event type set by the
        user). The field is omitted when Garmin returns no eventTypeDTO.

        Args:
            activity_id: ID of the activity to retrieve
        """
        try:
            activity_id = int(activity_id)
            activity = garmin_client.get_activity(activity_id)
            if not activity:
                return f"No activity found with ID {activity_id}"

            # Extract summary data
            summary = activity.get('summaryDTO') or {}
            activity_type = activity.get('activityTypeDTO') or {}
            metadata = activity.get('metadataDTO') or {}

            curated = {
                "id": activity.get('activityId'),
                "name": activity.get('activityName'),
                "description": activity.get('description'),
                "type": activity_type.get('typeKey'),
                "event_type": (activity.get('eventTypeDTO') or {}).get('typeKey'),
                "parent_type": activity_type.get('parentTypeId'),

                # Timing
                "start_time_local": summary.get('startTimeLocal'),
                "start_time_gmt": summary.get('startTimeGMT'),
                "duration_seconds": summary.get('duration'),
                "moving_duration_seconds": summary.get('movingDuration'),
                "elapsed_duration_seconds": summary.get('elapsedDuration'),

                # Distance and speed
                "distance_meters": summary.get('distance'),
                "avg_speed_mps": summary.get('averageSpeed'),
                "max_speed_mps": summary.get('maxSpeed'),

                # Pool swimming
                "pool_length": summary.get('poolLength'),
                "pool_length_unit": (summary.get('unitOfPoolLength') or {}).get('unitKey'),
                "active_length_count": summary.get('numberOfActiveLengths'),

                # Heart rate
                "avg_hr_bpm": summary.get('averageHR'),
                "max_hr_bpm": summary.get('maxHR'),
                "min_hr_bpm": summary.get('minHR'),

                # Calories
                "calories": summary.get('calories'),
                "bmr_calories": summary.get('bmrCalories'),

                # Running metrics
                "avg_cadence": summary.get('averageRunCadence'),
                "max_cadence": summary.get('maxRunCadence'),
                "avg_stride_length_cm": summary.get('strideLength'),
                "avg_ground_contact_time_ms": summary.get('groundContactTime'),
                "avg_vertical_oscillation_cm": summary.get('verticalOscillation'),
                "steps": summary.get('steps'),

                # Power
                "avg_power_watts": summary.get('averagePower'),
                "max_power_watts": summary.get('maxPower'),
                "normalized_power_watts": summary.get('normalizedPower'),

                # Training effect
                "training_effect": summary.get('trainingEffect'),
                "anaerobic_training_effect": summary.get('anaerobicTrainingEffect'),
                "training_effect_label": summary.get('trainingEffectLabel'),
                "training_load": summary.get('activityTrainingLoad'),

                # Intensity minutes
                "moderate_intensity_minutes": summary.get('moderateIntensityMinutes'),
                "vigorous_intensity_minutes": summary.get('vigorousIntensityMinutes'),

                # Elevation
                "elevation_gain_meters": summary.get('elevationGain'),
                "elevation_loss_meters": summary.get('elevationLoss'),
                "max_elevation_meters": summary.get('maxElevation'),
                "min_elevation_meters": summary.get('minElevation'),

                # Recovery
                "recovery_hr_bpm": summary.get('recoveryHeartRate'),
                "body_battery_impact": summary.get('differenceBodyBattery'),

                # Workout feedback
                "workout_feel": summary.get('directWorkoutFeel'),
                "workout_rpe": summary.get('directWorkoutRpe'),

                # Metadata
                "lap_count": metadata.get('lapCount'),
                "has_splits": metadata.get('hasSplits'),
                "device_manufacturer": metadata.get('manufacturer'),
            }

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activity: {str(e)}"

    @app.tool()
    async def set_activity_name(activity_id: Union[int, str], activity_name: str) -> str:
        """Set or update the name of an activity.

        Args:
            activity_id: ID of the activity to update
            activity_name: New activity name. Max 200 characters; Garmin rejects longer.
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            activity_name = activity_name.strip()
            if not activity_name:
                return "Activity name cannot be empty"

            garmin_client.set_activity_name(activity_id, activity_name)

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "activity_name": activity_name,
                    "message": "Activity name successfully updated",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating activity name: {str(e)}"

    @app.tool()
    async def set_activity_type(activity_id: Union[int, str], type_key: str) -> str:
        """Change the activity type (sport) of an activity.

        Useful for reclassifying a mislabelled activity, e.g. flipping a run
        logged as 'trail_running' to 'running', or a 'treadmill_running' walk to
        'treadmill_walking'. Call get_activity_types to see all valid type keys.

        Args:
            activity_id: ID of the activity to update
            type_key: Target activity type key (e.g. 'running', 'trail_running',
                'treadmill_running', 'cycling', 'lap_swimming')
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            type_key = type_key.strip()

            types = garmin_client.get_activity_types() or []
            match = next((t for t in types if t.get("typeKey") == type_key), None)
            if not match:
                valid = ", ".join(
                    sorted(t.get("typeKey") for t in types if t.get("typeKey"))
                )
                return f"Unknown activity type '{type_key}'. Valid type keys: {valid}"

            garmin_client.set_activity_type(
                activity_id,
                match["typeId"],
                match["typeKey"],
                match.get("parentTypeId"),
            )

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "type_key": match["typeKey"],
                    "type_id": match["typeId"],
                    "message": "Activity type successfully updated",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating activity type: {str(e)}"

    @app.tool()
    async def set_activity_description(
        activity_id: Union[int, str], description: str
    ) -> str:
        """Set or update the free-text description (notes) of an activity.

        This is the notes field shown on the activity page — useful for
        recording how a session felt, kit used, conditions, niggles, etc.
        Pass an empty string to clear an existing description.

        Args:
            activity_id: ID of the activity to update
            description: New description text (empty string clears it).
                Max 2000 characters; Garmin rejects longer.
                Emoji and other non-BMP characters count as two.
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            _put_activity_update(activity_id, {"description": description})

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "description": description,
                    "message": "Activity description successfully updated",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating activity description: {str(e)}"

    @app.tool()
    async def set_activity_event_type(
        activity_id: Union[int, str], event_type: str
    ) -> str:
        """Set the event type of an activity.

        Event type categorises the activity's purpose. Valid keys:
        race, recreation, specialEvent, training, transportation, touring,
        geocaching, fitness, uncategorized.

        Args:
            activity_id: ID of the activity to update
            event_type: Target event type key (e.g. 'race', 'training')
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            event_type = event_type.strip()

            event_types = (
                garmin_client.connectapi("/activity-service/activity/eventTypes") or []
            )
            match = next(
                (e for e in event_types if e.get("typeKey") == event_type), None
            )
            if not match:
                valid = ", ".join(e.get("typeKey") for e in event_types if e.get("typeKey"))
                return f"Unknown event type '{event_type}'. Valid event types: {valid}"

            _put_activity_update(
                activity_id,
                {
                    "eventTypeDTO": {
                        "typeId": match["typeId"],
                        "typeKey": match["typeKey"],
                        "sortOrder": match.get("sortOrder"),
                    }
                },
            )

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "event_type": match["typeKey"],
                    "message": "Activity event type successfully updated",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating activity event type: {str(e)}"

    @app.tool()
    async def set_perceived_effort(
        activity_id: Union[int, str], rpe: float
    ) -> str:
        """Set the perceived effort (RPE) for an activity.

        Mirrors Garmin Connect's 'Perceived Effort' rating on a 0-10 scale,
        where 0 clears the rating. Internally Garmin stores this multiplied by
        10 (so RPE 7 is stored as 70); this tool handles the conversion.

        Args:
            activity_id: ID of the activity to update
            rpe: Perceived effort from 0 to 10 (0 clears the rating)
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            rpe = float(rpe)
            if not 0 <= rpe <= 10:
                return "rpe must be between 0 and 10"

            _update_activity_summary(
                activity_id, {"directWorkoutRpe": int(round(rpe * 10))}
            )

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "rpe": rpe,
                    "message": "Perceived effort successfully updated",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating perceived effort: {str(e)}"

    @app.tool()
    async def set_activity_feel(activity_id: Union[int, str], feel: int) -> str:
        """Set how an activity felt ('How did you feel?').

        Mirrors Garmin Connect's 5-point feel rating, stored as one of:
          0   = very tired / poor
          25  = tired
          50  = normal
          75  = good
          100 = strong
        Higher is better.

        Args:
            activity_id: ID of the activity to update
            feel: One of 0, 25, 50, 75, 100
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            feel = int(feel)
            if feel not in (0, 25, 50, 75, 100):
                return "feel must be one of 0, 25, 50, 75, 100"

            _update_activity_summary(activity_id, {"directWorkoutFeel": feel})

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "feel": feel,
                    "message": "Activity feel successfully updated",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating activity feel: {str(e)}"

    @app.tool()
    async def set_pool_swim_length_count(
        activity_id: Union[int, str],
        active_lengths: int,
        confirm: bool = False,
    ) -> str:
        """Set the active length count and derived distance of a pool swim.

        Garmin Connect calculates pool-swim distance as pool length multiplied
        by the number of active lengths. This tool preserves the activity's
        effective pool length and sets the summary's numberOfActiveLengths and
        distance together. One use case is fixing a watch-detected extra length:
        setting a 1,025 m swim in a 25 m pool from 41 to 40 lengths produces
        1,000 m.

        The first call should omit confirm (or pass false) to preview the exact
        change, including the current and new average pace. Show the user the
        count, distance and pace, and pass confirm=true only after they agree.
        Total pace includes rest and moving pace does not; garmin_stored_pace
        comes from Garmin's own average speed, which this tool does not write.
        This edits
        Garmin Connect's stored activity summary; it does not rewrite the
        original FIT file or delete an individual FIT length record.

        After writing, the activity is read back. The result says success=true
        and verified=true only when Garmin returns the requested count and
        distance. Otherwise it says success=false and verified=false with
        write_committed=true, plus the saved values or the read-back error.
        In that case check the activity before calling this tool again.

        Args:
            activity_id: ID of the pool-swimming activity to update
            active_lengths: Total number of active pool lengths to set
            confirm: Must be true to apply the change; false returns a preview
        """
        tracker = WriteTracker(
            "set_pool_swim_length_count",
            "Error updating pool swim length count",
            check_with="get_activity",
        )
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            active_lengths = int(active_lengths)
            if active_lengths <= 0:
                return "active_lengths must be a positive whole number"

            state, summary = _pool_swim_state(activity_id)
            old_lengths = state["current_active_lengths"]
            pool_length_meters = state["effective_pool_length_meters"]
            target_distance = round(pool_length_meters * active_lengths, 3)
            preview = {
                **{k: v for k, v in state.items() if v is not None},
                "requested_active_lengths": active_lengths,
                "target_distance_meters": target_distance,
                "lengths_delta": active_lengths - old_lengths,
            }
            paces = _pool_swim_paces(
                summary, state["current_distance_meters"], target_distance
            )
            if paces:
                preview["pace"] = paces

            distance_matches = (
                abs(state["current_distance_meters"] - target_distance)
                <= _SWIM_DISTANCE_TOLERANCE_M
            )
            if active_lengths == old_lengths and distance_matches:
                return json.dumps(
                    {
                        "success": True,
                        "changed": False,
                        **preview,
                        "message": (
                            "Pool swim already has the requested length count "
                            "and matching distance"
                        ),
                    },
                    indent=2,
                )

            if not confirm:
                return json.dumps(
                    {
                        "confirmation_required": True,
                        **preview,
                        "message": (
                            "Review the proposed length count, distance and pace, then call "
                            "again with confirm=true to apply it"
                        ),
                    },
                    indent=2,
                )

            tracker.sending()
            _update_activity_summary(
                activity_id,
                {
                    "numberOfActiveLengths": active_lengths,
                    "distance": target_distance,
                },
            )
            tracker.committed()

            unverified = {
                "success": False,
                "write_committed": True,
                "verified": False,
                **preview,
            }
            try:
                saved = _saved_pool_swim_summary(activity_id)
            except Exception as e:
                return json.dumps(
                    {
                        **unverified,
                        "message": (
                            "The write was sent and Garmin accepted it, but it is "
                            "not confirmed: the activity could not be read back. Check the activity with get_activity "
                            "before another update."
                        ),
                        "confirmation_error": str(e),
                    },
                    indent=2,
                )

            saved_lengths = _positive_number(saved["active_lengths"])
            saved_distance = _positive_number(saved["distance_meters"])
            if (
                saved_lengths != active_lengths
                or saved_distance is None
                or abs(saved_distance - target_distance) > _SWIM_DISTANCE_TOLERANCE_M
            ):
                return json.dumps(
                    {
                        **unverified,
                        "message": (
                            "The write was sent and Garmin accepted it, but it is "
                            "not confirmed: the saved count or distance differs "
                            "from the requested one. Check the "
                            "activity with get_activity before another update."
                        ),
                        "saved": saved,
                    },
                    indent=2,
                )

            return json.dumps(
                {
                    "success": True,
                    "changed": True,
                    "write_committed": True,
                    "verified": True,
                    **preview,
                    "saved": saved,
                    "message": "Pool swim length count and distance successfully set",
                    "note": (
                        "Garmin Connect summary updated; the original uploaded FIT file "
                        "is unchanged"
                    ),
                },
                indent=2,
            )
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def get_activity_splits(activity_id: Union[int, str]) -> str:
        """Get splits for an activity

        Lap and nested length start_time_gmt timestamps are GMT (UTC).

        Args:
            activity_id: ID of the activity to retrieve splits for
        """
        try:
            activity_id = int(activity_id)
            splits = garmin_client.get_activity_splits(activity_id)
            if not splits:
                return f"No splits found for activity with ID {activity_id}"

            # Curate the splits data
            laps = splits.get('lapDTOs') or []

            curated = {
                "activity_id": splits.get('activityId'),
                "lap_count": len(laps),
                "laps": []
            }

            for lap in laps:
                lap_data = {
                    "lap_number": lap.get('lapIndex'),
                    "start_time_gmt": lap.get('startTimeGMT'),
                    "distance_meters": lap.get('distance'),
                    "duration_seconds": lap.get('duration'),
                    "moving_duration_seconds": lap.get('movingDuration'),
                    "elapsed_duration_seconds": lap.get('elapsedDuration'),
                    "avg_speed_mps": lap.get('averageSpeed'),
                    "avg_moving_speed_mps": lap.get('averageMovingSpeed'),
                    "max_speed_mps": lap.get('maxSpeed'),
                    "avg_hr_bpm": lap.get('averageHR'),
                    "max_hr_bpm": lap.get('maxHR'),
                    "calories": lap.get('calories'),
                    "bmr_calories": lap.get('bmrCalories'),
                    "avg_cadence": lap.get('averageRunCadence'),
                    "avg_power_watts": lap.get('averagePower'),
                    "avg_swim_cadence": lap.get('averageSwimCadence'),
                    "active_length_count": lap.get('numberOfActiveLengths'),
                    "total_strokes": lap.get('totalNumberOfStrokes'),
                    "avg_strokes": lap.get('averageStrokes'),
                    "avg_swolf": lap.get('averageSWOLF'),
                    "avg_stroke_distance": lap.get('averageStrokeDistance'),
                    "intensity_type": lap.get('intensityType'),
                    "elevation_gain_meters": lap.get('elevationGain'),
                    "elevation_loss_meters": lap.get('elevationLoss'),
                    "workout_step_index": lap.get('wktStepIndex'),
                }
                if lap.get('distance') is not None and sanitize_lap_distance(lap.get('distance')) is None:
                    lap_data["distance_meters"] = None
                    lap_data["distance_invalid"] = True

                length_dtos = lap.get('lengthDTOs') or []
                if length_dtos:
                    lap_data["lengths"] = []
                    for length in length_dtos:
                        length_data = {
                            "length_number": length.get('lengthIndex'),
                            "start_time_gmt": length.get('startTimeGMT'),
                            "distance_meters": length.get('distance'),
                            "duration_seconds": length.get('duration'),
                            "avg_speed_mps": length.get('averageSpeed'),
                            "max_speed_mps": length.get('maxSpeed'),
                            "calories": length.get('calories'),
                            "avg_hr_bpm": length.get('averageHR'),
                            "max_hr_bpm": length.get('maxHR'),
                            "total_strokes": length.get('totalNumberOfStrokes'),
                            "avg_swolf": length.get('averageSWOLF'),
                            "stroke": length.get('swimStroke'),
                        }
                        length_data = {
                            k: v for k, v in length_data.items() if v is not None
                        }
                        lap_data["lengths"].append(length_data)

                # Remove None values
                lap_data = {k: v for k, v in lap_data.items() if v is not None}
                curated["laps"].append(lap_data)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activity splits: {str(e)}"

    @app.tool()
    async def get_activity_typed_splits(activity_id: Union[int, str]) -> str:
        """Get typed splits for an activity

        Args:
            activity_id: ID of the activity to retrieve typed splits for
        """
        try:
            activity_id = int(activity_id)
            typed_splits = garmin_client.get_activity_typed_splits(activity_id)
            if not typed_splits:
                return f"No typed splits found for activity with ID {activity_id}"

            return json.dumps(typed_splits, indent=2)
        except Exception as e:
            return f"Error retrieving activity typed splits: {str(e)}"

    @app.tool()
    async def get_activity_split_summaries(activity_id: Union[int, str]) -> str:
        """Get split summaries for an activity

        Args:
            activity_id: ID of the activity to retrieve split summaries for
        """
        try:
            activity_id = int(activity_id)
            split_summaries = garmin_client.get_activity_split_summaries(activity_id)
            if not split_summaries:
                return f"No split summaries found for activity with ID {activity_id}"

            return json.dumps(split_summaries, indent=2)
        except Exception as e:
            return f"Error retrieving activity split summaries: {str(e)}"

    @app.tool()
    async def get_activity_weather(activity_id: Union[int, str]) -> str:
        """Get weather data for an activity.

        Garmin's weather endpoint returns temperatures in Fahrenheit (from the
        weather-station source) with no unit indicator, regardless of account
        settings. This tool converts them to the account's display unit: metric
        accounts get Celsius, statute_us accounts keep Fahrenheit. The
        temperature_unit field ("F" or "C") states which unit was returned.

        Wind speed, unlike temperature, is already returned in the account's
        display unit (km/h for metric, mph for statute_us), so it is passed
        through unconverted and labeled via the wind_speed_unit field.

        Args:
            activity_id: ID of the activity to retrieve weather data for
        """
        try:
            activity_id = int(activity_id)
            weather = garmin_client.get_activity_weather(activity_id)
            if not weather:
                return f"No weather data found for activity with ID {activity_id}"

            # Garmin's activity-weather endpoint returns temperatures in
            # FAHRENHEIT (from the METAR/station source), regardless of the
            # account's measurement system — the payload carries no unit field.
            # (Confirmed: a metric account still gets °F here, e.g. temp 57.)
            # So convert the raw Fahrenheit values to the account's display unit.
            def _f_to_c(value):
                return round((value - 32) * 5 / 9, 1) if value is not None else None

            try:
                unit_system = garmin_client.get_unit_system()
            except Exception:
                unit_system = None

            raw_temp = weather.get('temp')
            raw_apparent = weather.get('apparentTemp')
            raw_dew = weather.get('dewPoint')

            if unit_system is not None and unit_system != "statute_us":
                # Metric (or non-US-statute) account → present in Celsius.
                temp_unit = "C"
                out_temp, out_apparent, out_dew = (
                    _f_to_c(raw_temp), _f_to_c(raw_apparent), _f_to_c(raw_dew)
                )
            else:
                # statute_us account (or unknown) → leave the raw Fahrenheit.
                temp_unit = "F" if unit_system == "statute_us" else None
                out_temp, out_apparent, out_dew = raw_temp, raw_apparent, raw_dew

            # Wind, unlike temperature, IS already returned in the account's
            # display unit (verified against a local weather station: metric
            # accounts get km/h, not mph). So don't convert it — just label it.
            wind_unit = "mph" if unit_system == "statute_us" else (
                "km/h" if unit_system is not None else None
            )

            weather_type_dto = weather.get('weatherTypeDTO') or {}
            station_dto = weather.get('weatherStationDTO') or {}

            curated = {
                "activity_id": activity_id,
                "temperature": out_temp,
                "temperature_unit": temp_unit,
                "apparent_temperature": out_apparent,
                "dew_point": out_dew,
                "humidity_percent": weather.get('relativeHumidity'),
                "wind_speed": weather.get('windSpeed'),
                "wind_speed_unit": wind_unit,
                "wind_direction_degrees": weather.get('windDirection'),
                "wind_direction_compass": weather.get('windDirectionCompassPoint'),
                "wind_gust": weather.get('windGust'),
                "weather_type": weather_type_dto.get('weatherTypeName'),
                "weather_description": weather_type_dto.get('desc') or weather_type_dto.get('weatherTypeDesc'),
                "location": weather.get('issueLocation'),
                "station_id": station_dto.get('id'),
                "station_name": station_dto.get('name'),
                "issue_time": weather.get('issueDate'),
            }

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activity weather data: {str(e)}"

    @app.tool()
    async def get_activity_hr_in_timezones(activity_id: Union[int, str]) -> str:
        """Get heart rate data in different time zones for an activity

        Args:
            activity_id: ID of the activity to retrieve heart rate time zone data for
        """
        try:
            activity_id = int(activity_id)
            hr_zones = garmin_client.get_activity_hr_in_timezones(activity_id)
            if not hr_zones:
                return f"No heart rate time zone data found for activity with ID {activity_id}"

            return json.dumps(hr_zones, indent=2)
        except Exception as e:
            return f"Error retrieving activity heart rate time zone data: {str(e)}"

    @app.tool()
    async def get_activity_power_in_timezones(activity_id: Union[int, str]) -> str:
        """Get power distribution across training zones for an activity.

        Returns time spent in each power zone with watt thresholds and duration.
        Requires a power meter. Zones are based on the athlete's FTP configured in Garmin Connect.

        Args:
            activity_id: ID of the activity to retrieve power zone data for
        """
        try:
            activity_id = int(activity_id)
            power_zones = garmin_client.get_activity_power_in_timezones(activity_id)
            if not power_zones:
                return f"No power zone data found for activity {activity_id}. Ensure the activity was recorded with a power meter."

            return json.dumps(power_zones, indent=2)
        except Exception as e:
            return f"Error retrieving activity power zone data: {str(e)}"

    @app.tool()
    async def get_activity_gear(activity_id: Union[int, str]) -> str:
        """Get gear data used for an activity

        Args:
            activity_id: ID of the activity to retrieve gear data for
        """
        try:
            activity_id = int(activity_id)
            gear = garmin_client.get_activity_gear(activity_id)
            if not gear:
                return f"No gear data found for activity with ID {activity_id}"

            return json.dumps(gear, indent=2)
        except Exception as e:
            return f"Error retrieving activity gear data: {str(e)}"

    @app.tool()
    async def get_activity_exercise_sets(activity_id: Union[int, str]) -> str:
        """Get exercise sets for strength training activities

        Args:
            activity_id: ID of the activity to retrieve exercise sets for
        """
        try:
            activity_id = int(activity_id)
            exercise_sets = garmin_client.get_activity_exercise_sets(activity_id)
            if not exercise_sets:
                return f"No exercise sets found for activity with ID {activity_id}"

            return json.dumps(exercise_sets, indent=2)
        except Exception as e:
            return f"Error retrieving activity exercise sets: {str(e)}"

    @app.tool()
    async def set_activity_exercise_sets(
        activity_id: Union[int, str],
        sets: List[Dict[str, Any]],
        keep_timing: bool = False,
    ) -> str:
        """Replace the exercise sets on a strength (or other rep-counting) activity.

        Writes Garmin's structured per-set data, the same grid the Garmin Connect
        "Edit sets" screen saves, so the sets feed Garmin's exercise history,
        volume and muscle-map charts. This OVERWRITES every existing set,
        including watch-detected sets and their recorded timing; to keep some,
        read them with get_activity_exercise_sets and include them in the list.

        When the watch already recorded the right sets but misidentified the
        exercises, pass keep_timing=True: the existing sets keep their start
        times, durations and rest periods, and only the exercise, reps and
        weight are replaced, in order. The number of sets must match the
        activity's recorded active sets, and duration_seconds/rest_seconds are
        ignored.

        Exercises must use Garmin's own keys. category is an exercise category
        (e.g. DEADLIFT, BENCH_PRESS, PULL_UP, SQUAT) and exercise_name an
        exercise within it (e.g. BARBELL_DEADLIFT, ROMANIAN_DEADLIFT). Garmin
        rejects anything else with "Invalid Category" or "Invalid Sub-Category",
        and rejects the whole request, so a typo leaves the activity unchanged.
        Valid keys, grouped by category, are in
        https://connect.garmin.com/web-data/exercises/Exercises.json

        Args:
            activity_id: ID of the activity to update
            sets: Active sets in the order performed. Each is a dict with:
                category (required): Garmin exercise category key
                exercise_name: Garmin exercise key within the category; omit to
                    record just the category
                reps: Repetition count; omit for timed exercises
                weight_kg or weight_lb: Load lifted; omit for bodyweight
                duration_seconds: Time under work for the set
                rest_seconds: Rest after this set, recorded as a REST set
            keep_timing: Keep the recorded set timing and rest periods,
                replacing only exercise, reps and weight (default False)
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
            if not sets:
                return "sets cannot be empty"
            exercise_sets = _build_exercise_sets(sets)

            if keep_timing:
                existing = (
                    garmin_client.get_activity_exercise_sets(activity_id) or {}
                ).get("exerciseSets") or []
                recorded = sum(s.get("setType") == "ACTIVE" for s in existing)
                if recorded != len(sets):
                    return (
                        f"keep_timing needs one set per recorded set: activity "
                        f"{activity_id} has {recorded} active sets, got {len(sets)}"
                    )
                new_active = iter(s for s in exercise_sets if s["setType"] == "ACTIVE")
                for s in existing:
                    if s.get("setType") == "ACTIVE":
                        new = next(new_active)
                        s.update(
                            exercises=new["exercises"],
                            repetitionCount=new["repetitionCount"],
                            weight=new["weight"],
                        )
                exercise_sets = existing

            url = f"{garmin_client.garmin_connect_activity}/{activity_id}/exerciseSets"
            garmin_client.client.put(
                "connectapi",
                url,
                json={"activityId": activity_id, "exerciseSets": exercise_sets},
                api=True,
            )

            return json.dumps(
                {
                    "success": True,
                    "activity_id": activity_id,
                    "sets_written": len(sets),
                    "message": "Activity exercise sets successfully replaced",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error updating activity exercise sets: {str(e)}"

    @app.tool()
    async def count_activities() -> str:
        """Get total count of activities in the user's Garmin account

        Returns the total number of activities recorded.
        """
        try:
            count = garmin_client.count_activities()
            if count is None:
                return "Unable to retrieve activity count"

            return json.dumps({
                "total_activities": count,
                "note": "Use get_activities() with pagination to retrieve activity details"
            }, indent=2)
        except Exception as e:
            return f"Error counting activities: {str(e)}"

    @app.tool()
    async def get_activities(start: int = 0, limit: int = 20) -> str:
        """Get activities with pagination support.

        Retrieves a paginated list of activities ordered newest-first. Use this
        for browsing through large activity lists when you do not need to filter
        by date range, or as a complement to get_activities_by_date.

        start_time is the activity's local time; start_time_gmt is GMT (UTC).

        Each activity includes an event_type field. Common values: "race",
        "training", "uncategorized" (no event type set by the user — common for
        Peloton imports and untagged runs). Filter for races with
        event_type == "race" rather than excluding "training", as many non-race
        activities appear as "uncategorized" rather than "training".

        Args:
            start: Starting index (default 0)
            limit: Maximum number of activities to return (default 20, max 100)
        """
        try:
            if start < 0:
                return "Error retrieving activities: start must be non-negative"
            # Cap limit at 100 for safety and performance
            limit = min(max(1, limit), 100)

            activities = garmin_client.get_activities(start, limit)
            if not activities:
                return f"No activities found at index {start}"

            # Curate the activity list
            curated = {
                "start": start,
                "limit": limit,
                "count": len(activities),
                "has_more": len(activities) == limit,
                "next_start": start + limit if len(activities) == limit else None,
                "activities": []
            }

            for a in activities:
                activity = {
                    "id": a.get('activityId'),
                    "name": a.get('activityName'),
                    "type": (a.get('activityType') or {}).get('typeKey'),
                    "event_type": (a.get('eventType') or {}).get('typeKey'),
                    "start_time": a.get('startTimeLocal'),
                    "start_time_gmt": a.get('startTimeGMT'),
                    "distance_meters": a.get('distance'),
                    "duration_seconds": a.get('duration'),
                    "moving_duration_seconds": a.get('movingDuration'),
                    "calories": a.get('calories'),
                    "avg_hr_bpm": a.get('averageHR'),
                    "max_hr_bpm": a.get('maxHR'),
                    "steps": a.get('steps'),
                    "elevation_gain_meters": a.get('elevationGain'),
                    "elevation_loss_meters": a.get('elevationLoss'),
                    "owner_display_name": a.get('ownerDisplayName'),
                }
                # Remove None values
                activity = {k: v for k, v in activity.items() if v is not None}
                curated["activities"].append(activity)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activities: {str(e)}"

    @app.tool()
    async def create_manual_activity(
        type_key: str,
        date: str,
        duration_minutes: int,
        start_time: str = "09:00",
        activity_name: str = "",
        distance_km: float = 0.0,
        time_zone: Optional[str] = None,
    ) -> str:
        """Log a manual activity in Garmin Connect — useful for activities done without a watch.

        The type_key must match a Garmin activity type. Use get_activity_types to see
        the full list. Common values: yoga, strength_training, meditation, indoor_cycling,
        pilates, bouldering, fitness_equipment.

        Args:
            type_key: Activity type key (e.g. "yoga", "strength_training")
            date: Date of the activity in YYYY-MM-DD format
            duration_minutes: Duration of the activity in minutes
            start_time: Start time as HH:MM (24-hour, default 09:00)
            activity_name: Optional title; defaults to the type_key if not provided
            distance_km: Distance in kilometres (default 0.0 for non-distance activities)
            time_zone: IANA time zone of date and start_time. Defaults to
                GARMIN_TZ if set, otherwise the Garmin profile's time zone

        If a write fails with write_committed="unknown", check whether the
        activity exists before retrying to avoid creating a duplicate.
        """
        tracker = WriteTracker("create_manual_activity", "Error creating manual activity")
        try:
            type_key = type_key.strip()
            if not type_key:
                return "Error: type_key is required"
            if duration_minutes <= 0:
                return "Error: duration_minutes must be greater than 0"
            if distance_km < 0:
                return "Error: distance_km must be non-negative"

            try:
                parsed_date = datetime.date.fromisoformat(date)
                if parsed_date.isoformat() != date:
                    raise ValueError
            except ValueError:
                return "Error: date must be a valid date in YYYY-MM-DD format"
            try:
                parsed_time = datetime.datetime.strptime(start_time, "%H:%M")
                if parsed_time.strftime("%H:%M") != start_time:
                    raise ValueError
            except ValueError:
                return "Error: start_time must be in HH:MM (24-hour) format"

            name = activity_name.strip() or type_key.replace("_", " ").title()
            start_datetime = f"{date}T{start_time}:00.000"
            time_zone = (time_zone or "").strip() or user_timezone_name(garmin_client)

            tracker.sending()
            result = garmin_client.create_manual_activity(
                start_datetime=start_datetime,
                time_zone=time_zone,
                type_key=type_key,
                distance_km=distance_km,
                duration_min=duration_minutes,
                activity_name=name,
            )
            tracker.committed()

            return json.dumps({
                "success": True,
                "time_zone": time_zone,
                "activity": result,
            }, indent=2)
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def delete_activity(
        activity_id: Union[int, str], confirm: bool = False
    ) -> str:
        """Permanently delete an activity from Garmin Connect.

        This cannot be undone. Call once with confirm=false (the default) to
        preview the activity, then call again with confirm=true to delete it.
        confirm=true is the scripting equivalent of a force flag.

        Args:
            activity_id: ID of the activity to delete
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        try:
            activity_id = numeric_id(activity_id, "activity_id")
        except (TypeError, ValueError):
            return "Invalid activity ID: expected digits"

        try:
            preview = _activity_preview(garmin_client, activity_id)
            if not confirm:
                return json.dumps(
                    {
                        "status": "needs_confirmation",
                        "activity": preview,
                        "message": (
                            "This permanently deletes the activity from Garmin Connect "
                            "and cannot be undone. Call again with confirm=true to proceed."
                        ),
                    },
                    indent=2,
                )

            garmin_client.delete_activity(activity_id)
            print(
                "delete_activity: deleted activity "
                f"{activity_id} name={preview.get('name')!r} "
                f"at {datetime.datetime.now(datetime.timezone.utc).isoformat()}",
                file=sys.stderr,
            )
            return json.dumps(
                {
                    "status": "deleted",
                    "activity": preview,
                    "message": f"Activity {activity_id} permanently deleted.",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error deleting activity: {str(e)}"

    @app.tool()
    async def get_activity_types() -> str:
        """Get all available activity types

        Returns a list of all activity types supported by Garmin Connect,
        useful for filtering activities by type.
        """
        try:
            activity_types = garmin_client.get_activity_types()
            if not activity_types:
                return "No activity types found"

            # Curate the activity types list
            curated = {
                "count": len(activity_types),
                "activity_types": []
            }

            for at in activity_types:
                activity_type = {
                    "type_id": at.get('typeId'),
                    "type_key": at.get('typeKey'),
                    "display_name": at.get('displayName'),
                    "parent_type_id": at.get('parentTypeId'),
                    "is_hidden": at.get('isHidden'),
                }
                # Remove None values
                activity_type = {k: v for k, v in activity_type.items() if v is not None}
                curated["activity_types"].append(activity_type)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving activity types: {str(e)}"

    return app
