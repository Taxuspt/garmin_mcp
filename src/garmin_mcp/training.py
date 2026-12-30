"""
Training and performance functions for Garmin Connect MCP Server
"""

import json
import datetime
import math
import re
from typing import Any, Dict, List, Literal, Optional, Tuple, Union
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garmin_mcp.ids import validate_date
from garmin_mcp.tool_deadline import ToolDeadlineExceeded, partial_range
from .write_errors import WriteTracker

# The garmin_client will be set by the main file
garmin_client = None

# Cache for activity type mapping
_activity_type_cache: Optional[Dict[int, str]] = None


# Bounds for power-zone writes. FTP covers everything from a beginner's
# running power to a track sprinter's; floors allow zone 7 at ~150% of the
# highest accepted FTP.
_FTP_MIN_WATTS = 30
_FTP_MAX_WATTS = 2000
_POWER_FLOOR_MAX_WATTS = 3000


def _normalize_power_zone_sport(sport: str) -> str:
    """Convert a caller-friendly sport name to Garmin's uppercase sport key."""
    if not isinstance(sport, str):
        raise ValueError("sport must be a Garmin sport key such as CYCLING or RUNNING")
    normalized = sport.strip().upper().replace("-", "_").replace(" ", "_")
    if not re.fullmatch(r"[A-Z][A-Z_]*", normalized):
        raise ValueError("sport must be a Garmin sport key such as CYCLING or RUNNING")
    return normalized


def _power_zone_count(config: Dict[str, Any]) -> int:
    """Return how many consecutive zoneNFloor fields a sport object carries."""
    count = 0
    while f"zone{count + 1}Floor" in config:
        count += 1
    return count


def _power_zone_summary(config: Dict[str, Any]) -> Dict[str, Any]:
    """The fields set_power_zones can change, for previews and read-back checks."""
    count = _power_zone_count(config)
    return {
        "functionalThresholdPower": config.get("functionalThresholdPower"),
        "zone_floors": [config.get(f"zone{zone}Floor") for zone in range(1, count + 1)],
    }


def _is_whole_number(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_power_zone_update(
    functional_threshold_power: Optional[int],
    zone_floors: Optional[List[int]],
    zone_count: int,
) -> None:
    """Validate the requested FTP and zone floors before any write."""
    if functional_threshold_power is not None and (
        not _is_whole_number(functional_threshold_power)
        or not _FTP_MIN_WATTS <= functional_threshold_power <= _FTP_MAX_WATTS
    ):
        raise ValueError(
            f"functional_threshold_power must be an integer from {_FTP_MIN_WATTS} "
            f"to {_FTP_MAX_WATTS} watts"
        )
    if zone_floors is None:
        return
    if zone_count == 0:
        raise ValueError("this sport's power-zone profile has no zone floors to update")
    if len(zone_floors) != zone_count:
        raise ValueError(
            f"zone_floors must contain exactly {zone_count} values, one per zone "
            f"(Z1..Z{zone_count}), got {len(zone_floors)}"
        )
    if any(
        not _is_whole_number(floor) or not 0 <= floor <= _POWER_FLOOR_MAX_WATTS
        for floor in zone_floors
    ):
        raise ValueError(
            f"zone floors must be integer watts from 0 to {_POWER_FLOOR_MAX_WATTS}"
        )
    if any(lower >= upper for lower, upper in zip(zone_floors, zone_floors[1:])):
        raise ValueError("zone floors must be strictly increasing")


def _find_power_zone_config(zones: Any, sport_key: str) -> Optional[Dict[str, Any]]:
    """Return the sport object matching ``sport_key`` from get_power_zones()."""
    if not isinstance(zones, list):
        # Not a ValueError: a bad Garmin response is not a caller input error.
        raise RuntimeError("Garmin returned an unexpected power-zone response")
    return next(
        (
            zone for zone in zones
            if isinstance(zone, dict)
            and str(zone.get("sport") or "").upper() == sport_key
        ),
        None,
    )


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client, _activity_type_cache
    garmin_client = client
    _activity_type_cache = None  # Reset cache when client changes


def _as_dict(value: Any) -> Dict[str, Any]:
    """Return a dict for Garmin sections that may be null or another shape."""
    return value if isinstance(value, dict) else {}


def _device_id(value: Any) -> Optional[str]:
    """Normalize Garmin device IDs for comparing map keys with device records."""
    return str(value) if value is not None else None


def _primary_device_id(devices: Any) -> Optional[str]:
    """Return the verified primary tracker ID, or unknown when unavailable."""
    if not isinstance(devices, list):
        return None
    return next(
        (
            _device_id(device.get("deviceId"))
            for device in devices
            if isinstance(device, dict) and device.get("primaryDevice") is True
        ),
        None,
    )


def _select_training_device(
    latest_data: Any, devices: Any
) -> Tuple[Dict[str, Any], Optional[str], Optional[str], Optional[bool]]:
    """Select one status record and describe whether it is the primary tracker.

    Garmin keys ``latestTrainingStatusData`` by device ID.  The device endpoint
    identifies the primary activity tracker with ``primaryDevice``.  If that
    endpoint is unavailable, retain the historical primary-training-device
    selection but mark tracker identity unknown; callers must not manufacture a
    cross-device load in that case.
    """
    latest = latest_data if isinstance(latest_data, dict) else {}
    entries = [
        (key, value)
        for key, value in latest.items()
        if isinstance(value, dict) and value
    ]
    if not entries:
        return {}, None, None, None

    # A failed lookup is deliberately different from an empty, valid response:
    # in both cases the primary tracker is unknown, so never infer ``False``.
    device_records = (
        [device for device in devices if isinstance(device, dict)]
        if isinstance(devices, list)
        else []
    )
    primary = next(
        (device for device in device_records if device.get("primaryDevice") is True),
        None,
    )
    primary_id = _device_id(primary.get("deviceId")) if primary else None

    selected_key, selected = entries[0]
    if primary_id is not None:
        matched_primary = False
        for key, value in entries:
            record_id = _device_id(value.get("deviceId")) or _device_id(key)
            if record_id == primary_id:
                selected_key, selected = key, value
                matched_primary = True
                break
        # The primary tracker may be absent from this day's status map.  Use
        # Garmin's explicit primary-training marker before insertion order.
        if not matched_primary:
            for key, value in entries:
                if value.get("primaryTrainingDevice") is True:
                    selected_key, selected = key, value
                    break
    else:
        for key, value in entries:
            if value.get("primaryTrainingDevice") is True:
                selected_key, selected = key, value
                break

    reporting_id = _device_id(selected.get("deviceId")) or _device_id(selected_key)
    metadata = next(
        (
            device
            for device in device_records
            if _device_id(device.get("deviceId")) == reporting_id
        ),
        None,
    )
    reporting_name = (
        metadata.get("displayName") or metadata.get("productDisplayName")
        if metadata
        else None
    )
    is_primary = (
        reporting_id == primary_id
        if primary_id is not None and reporting_id is not None
        else None
    )
    return selected, reporting_id, reporting_name, is_primary


def _tracker_acute_load(
    readiness: Any, date: str, tracker_id: Optional[str]
) -> Tuple[Optional[float], Optional[str]]:
    """Extract acute load only from an identified tracker/date readiness row.

    Training Readiness can return rows for several devices.  An undated row,
    or a row without ``deviceId``, cannot establish that it belongs to the
    verified primary tracker and is therefore rejected rather than guessed.
    """
    if tracker_id is None:
        return None, "tracker_id_unavailable"
    candidates = readiness if isinstance(readiness, list) else [readiness]
    matching = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_id = _device_id(candidate.get("deviceId"))
        if (
            candidate_id == tracker_id
            and candidate.get("calendarDate") == date
            and candidate.get("acuteLoad") is not None
        ):
            matching.append(candidate)
    if not matching:
        return None, "readiness_device_or_date_mismatch"
    if len(matching) > 1:
        matching.sort(
            key=lambda item: str(
                item.get("timestampLocal") or item.get("timestamp") or ""
            )
        )
    return matching[-1]["acuteLoad"], None


# The fitnessstats "calories" metric is stored pre-multiplied by this factor
# (verified empirically: activity kcal totals from get_activity/get_stats
# times exactly 4.19 reproduce the raw sum/avg/min/max here). It doesn't match
# either standard kJ/kcal constant (4.184 thermochemical, 4.1868 IT), so this
# is a Garmin-side unit quirk specific to this endpoint's "calories" field,
# not a general kJ conversion.
_PROGRESS_CALORIES_FACTOR = 4.19


def _convert_progress_metric(metric: str, value: Optional[float]) -> Optional[float]:
    """Convert a raw progress-summary stat value to its documented unit."""
    if value is None or metric != "calories":
        return value
    return value / _PROGRESS_CALORIES_FACTOR


# Garmin returns the lactate threshold speed in cm/ms, not seconds/meter:
# Garmin Connect's web app converts it with CmPerMsToMps = 10 before showing
# the pace (a raw 0.3888878 is 3.889 m/s, shown as 4:17 min/km). Inverting
# looked plausible only near ~0.32, where 1/x and 10x are both ~3.1-3.2 m/s.
_CM_PER_MS_TO_MPS = 10


def _lactate_threshold_speed_mps(value: Optional[float]) -> Optional[float]:
    """Convert a raw lactate threshold speed to m/s."""
    if not value:
        return None
    return value * _CM_PER_MS_TO_MPS


def _extract_vo2_measurements(data: Any) -> Dict[str, float]:
    """Find all VO2 max values by sport in known Garmin response shapes."""
    if isinstance(data, list):
        measurements: Dict[str, float] = {}
        for item in data:
            for sport, value in _extract_vo2_measurements(item).items():
                measurements.setdefault(sport, value)
        return measurements

    data = _as_dict(data)
    # Garmin uses "generic" for its running/non-cycling VO2 max series.
    # Prefer "PreciseValue" fields: vo2MaxValue is rounded to 0.5 while the
    # Connect web chart and training status report the 0.1-precision estimate.
    candidate_paths = (
        (("vo2MaxRunning",), "running"),
        (("vo2MaxCycling",), "cycling"),
        (("vo2Max",), "running"),
        (("vo2MaxPreciseValue",), "running"),
        (("vo2MaxValue",), "running"),
        (("generic", "vo2MaxPreciseValue"), "running"),
        (("generic", "vo2MaxValue"), "running"),
        (("cycling", "vo2MaxPreciseValue"), "cycling"),
        (("cycling", "vo2MaxValue"), "cycling"),
        (("mostRecentVO2Max", "generic", "vo2MaxPreciseValue"), "running"),
        (("mostRecentVO2Max", "generic", "vo2MaxValue"), "running"),
        (("mostRecentVO2Max", "cycling", "vo2MaxPreciseValue"), "cycling"),
        (("mostRecentVO2Max", "cycling", "vo2MaxValue"), "cycling"),
        (("userData", "vo2MaxRunning"), "running"),
        (("userData", "vo2MaxCycling"), "cycling"),
    )

    measurements = {}
    for path, sport in candidate_paths:
        current: Any = data
        for key in path:
            current = _as_dict(current).get(key)
        if (
            sport not in measurements
            and isinstance(current, (int, float))
            and not isinstance(current, bool)
            and math.isfinite(current)
        ):
            measurements[sport] = float(current)
    return measurements


def _extract_dated_vo2_measurements(data: Any) -> Dict[str, Dict[str, float]]:
    """Index max-metrics range values by calendar date and sport."""
    by_date: Dict[str, Dict[str, float]] = {}

    def collect(item: Any) -> None:
        if isinstance(item, list):
            for nested_item in item:
                collect(nested_item)
            return

        item = _as_dict(item)
        measurements = _extract_vo2_measurements(item)
        sections = _as_dict(item.get("mostRecentVO2Max")) or item
        for sport, value in measurements.items():
            section_name = "generic" if sport == "running" else "cycling"
            section = _as_dict(sections.get(section_name))
            calendar_date = (
                section.get("calendarDate") or sections.get("calendarDate")
                or item.get("calendarDate")
            )
            if isinstance(calendar_date, str):
                by_date.setdefault(calendar_date, {}).setdefault(sport, value)

    collect(data)
    return by_date


def _get_max_metrics_range(
    client: Any, start_date: str, end_date: str
) -> Tuple[bool, Any]:
    """Fetch max metrics for a range when the Garmin client supports it."""
    connectapi = getattr(client, "connectapi", None)
    metrics_url = getattr(client, "garmin_connect_metrics_url", None)
    if not callable(connectapi) or not isinstance(metrics_url, str) or not metrics_url:
        return False, None

    return True, connectapi(f"{metrics_url}/{start_date}/{end_date}")


def _is_fatal_trend_error(exc: Exception) -> bool:
    """Stop endpoint fallbacks for authentication, rate limits, or outages.

    garminconnect 0.3.2 wraps all HTTP statuses in connection errors, carrying
    the status in the message rather than on a response object.
    """
    if isinstance(exc, (GarminConnectAuthenticationError, GarminConnectTooManyRequestsError)):
        return True
    match = re.search(r"\bAPI Error (\d{3})\b", str(exc))
    status = int(match.group(1)) if match else None
    if status is not None:
        return status in (401, 429) or status >= 500
    return isinstance(exc, GarminConnectConnectionError)


def _is_forbidden_error(exc: Exception) -> bool:
    """True when Garmin rejected the call with HTTP 403 Forbidden."""
    text = str(exc).lower()
    return "403" in text or "forbidden" in text


def _first_present(mapping: Any, *keys: str) -> Any:
    """Return the first non-None value for keys on a mapping-like object."""
    data = _as_dict(mapping)
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value
    return None


def _activity_id_matches(item: Any, activity_id: int) -> bool:
    """Compare Garmin activityId values that may arrive as int or str."""
    raw = _as_dict(item).get("activityId")
    try:
        return int(raw) == int(activity_id)
    except (TypeError, ValueError):
        return str(raw) == str(activity_id)


def _as_activity_list(payload: Any) -> List[Dict[str, Any]]:
    """Normalize activity-search payloads to a list of dicts."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    data = _as_dict(payload)
    for key in ("activityList", "activities"):
        nested = data.get(key)
        if isinstance(nested, list):
            return [item for item in nested if isinstance(item, dict)]
    return []


def _lookup_activity_in_list(client: Any, activity_id: int, limit: int = 100):
    """Find an activity in the list-search endpoint, which often works when details 403.

    Garmin's `/activity-service/activity/{id}` endpoint returns HTTP 403 for some
    valid, recently synced activities. The list search used by get_activities
    still includes aerobic/anaerobic training effect on those same records.
    """
    url = getattr(
        client,
        "garmin_connect_activities",
        "/activitylist-service/activities/search/activities",
    )
    connectapi = getattr(client, "connectapi", None)
    search_attempts: List[Dict[str, str]] = [
        {"activityIds": str(activity_id), "start": "0", "limit": "1"},
        {"start": "0", "limit": str(limit)},
    ]
    if callable(connectapi):
        for params in search_attempts:
            try:
                payload = connectapi(url, params=params)
            except Exception:
                continue
            match = next(
                (
                    item
                    for item in _as_activity_list(payload)
                    if _activity_id_matches(item, activity_id)
                ),
                None,
            )
            if match is not None:
                return match

    get_activities = getattr(client, "get_activities", None)
    if callable(get_activities):
        try:
            payload = get_activities(0, limit)
        except Exception:
            payload = None
        return next(
            (
                item
                for item in _as_activity_list(payload)
                if _activity_id_matches(item, activity_id)
            ),
            None,
        )
    return None


def _minutes_to_hours(value: Any) -> Optional[float]:
    """Convert Garmin recovery minutes to hours, or None if missing/invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0 or not math.isfinite(value):
        return None
    return round(value / 60.0, 1)


def _curate_training_effect(
    activity: Any, activity_id: int, source: str
) -> Dict[str, Any]:
    """Pull training-effect fields from either details or list-search shapes."""
    activity = _as_dict(activity)
    summary = _as_dict(activity.get("summaryDTO"))
    aerobic = _first_present(
        summary, "trainingEffect", "aerobicTrainingEffect"
    )
    if aerobic is None:
        aerobic = _first_present(activity, "aerobicTrainingEffect", "trainingEffect")
    anaerobic = _first_present(summary, "anaerobicTrainingEffect")
    if anaerobic is None:
        anaerobic = _first_present(activity, "anaerobicTrainingEffect")
    label = _first_present(summary, "trainingEffectLabel")
    if label is None:
        label = _first_present(activity, "trainingEffectLabel", "aerobicTrainingEffectMessage")
    recovery = _first_present(summary, "recoveryTime")
    if recovery is None:
        recovery = _first_present(activity, "recoveryTime")
    load = _first_present(summary, "activityTrainingLoad")
    if load is None:
        load = _first_present(activity, "activityTrainingLoad")
    performance = _first_present(summary, "performanceCondition")
    if performance is None:
        performance = _first_present(activity, "performanceCondition")
    curated = {
        "activity_id": activity_id,
        "source": source,
        "training_effect": aerobic,
        "aerobic_effect": aerobic,
        "anaerobic_effect": anaerobic,
        "training_effect_label": label,
        "recovery_time_hours": _minutes_to_hours(recovery),
        "training_load": load,
        "performance_condition": performance,
    }
    return {key: value for key, value in curated.items() if value is not None}


def _build_vo2_trend_series(
    history: List[Dict[str, Any]], end_date: datetime.date
) -> List[Dict[str, Any]]:
    """Expand sparse max-metrics days into a dense daily series.

    Garmin's max-metrics endpoint records an entry only on days with a VO2 max
    recompute (after an activity), while the Connect web chart carries each
    value forward until the next one. Emit the carried-forward days too so the
    series matches the chart instead of collapsing to recompute days.
    """
    series: List[Dict[str, Any]] = []
    if not history:
        return series

    measured = {entry["date"]: entry for entry in history}
    current = datetime.date.fromisoformat(min(measured))
    last: Optional[Dict[str, Any]] = None
    while current <= end_date:
        entry = measured.get(current.isoformat())
        if entry is not None:
            last = {
                "date": entry["date"],
                "vo2_max": entry["vo2_max"],
                "source": entry["source"],
            }
            series.append(last)
        elif last is not None:
            series.append(
                {
                    "date": current.isoformat(),
                    "vo2_max": last["vo2_max"],
                    "source": last["source"],
                    "carried_forward": True,
                }
            )
        current += datetime.timedelta(days=1)
    return series


def _get_activity_type_mapping() -> Dict[int, str]:
    """Get or build a cached mapping of activity type IDs to names"""
    global _activity_type_cache
    if _activity_type_cache is not None:
        return _activity_type_cache

    try:
        activity_types = garmin_client.get_activity_types()
        _activity_type_cache = {
            at.get("typeId"): at.get("typeKey", "unknown")
            for at in activity_types
            if at.get("typeId") is not None
        }
    except Exception:
        return {}

    return _activity_type_cache


def _map_contributor(
    contributor: Dict[str, Any], activity_type_mapping: Dict[int, str]
) -> Dict[str, Any]:
    """Map a contributor dict to include human-readable activity type"""
    activity_type_id = contributor.get("activityTypeId")
    group = contributor.get("group")
    contribution = contributor.get("contribution")

    result: Dict[str, Any] = {
        "contribution_percent": round(contribution, 2) if contribution else None
    }

    if activity_type_id is not None:
        result["activity_type"] = activity_type_mapping.get(
            activity_type_id, f"unknown_{activity_type_id}"
        )
        result["activity_type_id"] = activity_type_id
    elif group is not None:
        # Group categories when activityTypeId is None
        # TODO: Find a proper mapping for these groups
        group_names = {
            0: "running (?)",
            1: "biking (?)",
            8: "Other Activities",
        }
        result["group"] = group_names.get(group, f"group_{group}")

    return result


def register_tools(app):
    """Register all training-related tools with the MCP server app"""

    @app.tool()
    async def get_progress_summary_between_dates(
        start_date: str, end_date: str, metric: str
    ) -> str:
        """Get progress summary for a metric between dates

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
            metric: Metric to get progress for (e.g., "elevationGain", "duration", "distance", "movingDuration", "calories")

        Note: "calories" values are returned in kcal. Garmin's underlying
        endpoint stores this metric pre-scaled by ~4.19; this tool undoes
        that scaling before returning.
        """
        try:
            summary_data = garmin_client.get_progress_summary_between_dates(
                start_date, end_date, metric
            )

            if not summary_data:
                return f"No progress summary found for {metric} between {start_date} and {end_date}."

            # The API returns a list with one item containing stats by activity type
            if isinstance(summary_data, list) and len(summary_data) > 0:
                data = summary_data[0]
            else:
                return f"Unexpected response format from API"

            # Curate to essential fields only. `date` and `countOfActivities`
            # from the raw response are dropped/replaced below: Garmin's
            # fitnessstats endpoint echoes today's date regardless of the
            # queried range, and its countOfActivities matches neither the
            # true activity count nor the per-type counts in `stats`.
            curated = {
                "metric": metric,
                "start_date": start_date,
                "end_date": end_date,
                "stats_by_activity_type": {},
            }

            # Parse stats by activity type. `or {}` guards against an explicit
            # null `stats` (Garmin sends null for empty sections), which would
            # otherwise raise "'NoneType' object has no attribute 'items'".
            stats = data.get("stats") or {}
            for activity_type, activity_stats in stats.items():
                if metric in activity_stats:
                    metric_data = activity_stats[metric]
                    if metric_data and metric_data.get("count", 0) > 0:
                        curated["stats_by_activity_type"][activity_type] = {
                            "count": metric_data.get("count"),
                            "sum": _convert_progress_metric(metric, metric_data.get("sum")),
                            "avg": _convert_progress_metric(metric, metric_data.get("avg")),
                            "min": _convert_progress_metric(metric, metric_data.get("min")),
                            "max": _convert_progress_metric(metric, metric_data.get("max")),
                        }

            curated["count_of_activities"] = sum(
                v["count"] for v in curated["stats_by_activity_type"].values()
            )

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving progress summary: {str(e)}"

    @app.tool()
    async def get_hill_score(start_date: str, end_date: str) -> str:
        """Get hill score data between dates

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        try:
            hill_score_data = garmin_client.get_hill_score(start_date, end_date)

            if not hill_score_data:
                return f"No hill score data found between {start_date} and {end_date}."

            # Parse the period average and max score
            period_avg_score = hill_score_data.get("periodAvgScore", {})
            avg_score = (
                next(iter(period_avg_score.values())) if period_avg_score else None
            )

            # Select the most recent score independently of upstream ordering.
            daily_scores = [
                score for score in (hill_score_data.get("hillScoreDTOList") or [])
                if isinstance(score, dict)
            ]
            latest_score = max(
                daily_scores, key=lambda score: str(score.get("calendarDate") or ""),
                default={},
            )

            # Curate to essential fields only
            curated = {
                "start_date": start_date,
                "end_date": end_date,
                "period_avg_score": avg_score,
                "max_score": hill_score_data.get("maxScore"),
                # Latest daily score
                "latest_date": latest_score.get("calendarDate"),
                "latest_overall_score": latest_score.get("overallScore"),
                "latest_strength_score": latest_score.get("strengthScore"),
                "latest_endurance_score": latest_score.get("enduranceScore"),
                "latest_classification_id": latest_score.get(
                    "hillScoreClassificationId"
                ),
                # Daily scores over the period
                "daily_scores": [
                    {
                        "date": score.get("calendarDate"),
                        "overall": score.get("overallScore"),
                        "strength": score.get("strengthScore"),
                        "endurance": score.get("enduranceScore"),
                    }
                    for score in daily_scores
                ],
            }

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving hill score data: {str(e)}"

    @app.tool()
    async def get_endurance_score(start_date: str, end_date: str) -> str:
        """Get endurance score data between dates

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        try:
            endurance_data = garmin_client.get_endurance_score(start_date, end_date)
            if not endurance_data:
                return f"No endurance score data found between {start_date} and {end_date}."

            # Get activity type mapping for human-readable names
            activity_type_mapping = _get_activity_type_mapping()

            # Extract the current endurance score DTO
            score_dto = endurance_data.get("enduranceScoreDTO") or {}

            # Map classification number to label
            classification_labels = {
                1: "recreational",
                2: "intermediate",
                3: "trained",
                4: "well_trained",
                5: "expert",
                6: "superior",
                7: "elite",
            }
            classification_id = score_dto.get("classification")
            classification_label = (
                classification_labels.get(
                    classification_id, f"level_{classification_id}"
                )
                if classification_id is not None
                else None
            )

            # Process contributors with activity type names
            raw_contributors = score_dto.get("contributors") or []
            contributors = (
                [_map_contributor(c, activity_type_mapping) for c in raw_contributors]
                if raw_contributors
                else None
            )

            # Process weekly breakdown from groupMap
            group_map = endurance_data.get("groupMap") or {}
            weekly_breakdown = []
            for week_date, week_data in sorted(group_map.items()):
                week_data = week_data or {}
                week_contributors = [
                    _map_contributor(c, activity_type_mapping)
                    for c in week_data.get("enduranceContributorDTOList") or []
                ]
                weekly_breakdown.append(
                    {
                        "week_start": week_date,
                        "avg_score": week_data.get("groupAverage"),
                        "max_score": week_data.get("groupMax"),
                        "contributors": (
                            week_contributors if week_contributors else None
                        ),
                    }
                )

            # Curate to essential fields
            curated = {
                "start_date": start_date,
                "end_date": end_date,
                # Period summary
                "period_avg_score": endurance_data.get("avg"),
                "period_max_score": endurance_data.get("max"),
                # Current/latest endurance score
                "current_score": score_dto.get("overallScore"),
                "current_date": score_dto.get("calendarDate"),
                "classification": classification_label,
                "classification_id": classification_id,
                # Classification thresholds for context
                "thresholds": (
                    {
                        "intermediate": score_dto.get(
                            "classificationLowerLimitIntermediate"
                        ),
                        "trained": score_dto.get("classificationLowerLimitTrained"),
                        "well_trained": score_dto.get(
                            "classificationLowerLimitWellTrained"
                        ),
                        "expert": score_dto.get("classificationLowerLimitExpert"),
                        "superior": score_dto.get("classificationLowerLimitSuperior"),
                        "elite": score_dto.get("classificationLowerLimitElite"),
                    }
                    if score_dto.get("classificationLowerLimitTrained")
                    else None
                ),
                # Contributors breakdown with activity names
                "contributors": contributors,
                # Weekly breakdown
                "weekly_breakdown": weekly_breakdown if weekly_breakdown else None,
            }

            # Remove None values recursively
            def remove_none(obj):
                if isinstance(obj, dict):
                    return {k: remove_none(v) for k, v in obj.items() if v is not None}
                elif isinstance(obj, list):
                    return [remove_none(item) for item in obj]
                return obj

            curated = remove_none(curated)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving endurance score data: {str(e)}"

    @app.tool()
    async def get_training_effect(activity_id: int) -> str:
        """Get training effect data for a specific activity.

        Uses activity details first. If Garmin returns HTTP 403 for that
        endpoint (seen on valid, recent activities), falls back to activity
        list search, which still includes aerobic/anaerobic training effect.

        Args:
            activity_id: ID of the activity to retrieve training effect for
        """
        try:
            activity_id = int(activity_id)
        except (TypeError, ValueError):
            return f"Invalid activity ID: {activity_id}"

        source = "activity_details"
        detail_error: Optional[Exception] = None
        try:
            activity = garmin_client.get_activity(activity_id)
        except Exception as e:
            if not _is_forbidden_error(e):
                return f"Error retrieving training effect data: {e}"
            activity = None
            detail_error = e

        if not activity:
            source = "activity_list"
            try:
                activity = _lookup_activity_in_list(garmin_client, activity_id)
            except Exception as e:
                return f"Error retrieving training effect data: {e}"
            if not activity:
                if detail_error is not None:
                    return (
                        "Error retrieving training effect data: Garmin returned HTTP 403 "
                        f"for activity {activity_id} details, and the activity was not "
                        "found in recent activity search."
                    )
                return f"No activity found with ID {activity_id}."

        return json.dumps(
            _curate_training_effect(activity, activity_id, source), indent=2
        )

    @app.tool()
    async def get_hrv_data(date: str, return_timeseries: bool = False) -> str:
        """Get Heart Rate Variability (HRV) data

        Args:
            date: Date in YYYY-MM-DD format
            return_timeseries: If True, include detailed 5-minute HRV readings (can be large)
        """
        try:
            hrv_data = garmin_client.get_hrv_data(date)
            if not hrv_data:
                return f"No HRV data found for {date}."

            # Extract the summary from hrvSummary key.
            # Use `x.get(key) or {}` rather than `x.get(key, {})`: Garmin sends
            # an explicit null for sections the user has no data in, and a
            # default only applies when the key is absent. Same pattern as
            # get_training_status.
            summary = hrv_data.get("hrvSummary") or {}
            baseline = summary.get("baseline") or {}

            # Curate to essential fields only
            curated = {
                "date": summary.get("calendarDate") or date,
                # Current HRV values
                "last_night_avg_hrv_ms": summary.get("lastNightAvg"),
                "last_night_5min_high_hrv_ms": summary.get("lastNight5MinHigh"),
                # Weekly average
                "weekly_avg_hrv_ms": summary.get("weeklyAvg"),
                # Baseline thresholds
                "baseline_balanced_low_ms": baseline.get("balancedLow"),
                "baseline_balanced_upper_ms": baseline.get("balancedUpper"),
                "baseline_low_upper_ms": baseline.get("lowUpper"),
                # Status and feedback
                "status": summary.get("status"),
                "feedback": summary.get("feedbackPhrase"),
                # Sleep window timestamps
                "sleep_start": hrv_data.get("sleepStartTimestampLocal"),
                "sleep_end": hrv_data.get("sleepEndTimestampLocal"),
            }

            # Optionally include the detailed HRV readings timeseries
            if return_timeseries:
                readings = [
                    reading for reading in (hrv_data.get("hrvReadings") or [])
                    if isinstance(reading, dict)
                ]
                curated["hrv_readings"] = [
                    {
                        "time": r.get("readingTimeLocal"),
                        "hrv_ms": r.get("hrvValue"),
                    }
                    for r in readings
                ]
                curated["readings_count"] = len(readings)

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving HRV data: {str(e)}"

    @app.tool()
    async def get_fitnessage_data(date: str, details: bool = False) -> str:
        """Get fitness age data

        Args:
            date: Date in YYYY-MM-DD format
            details: If True, include component breakdown (BMI, RHR, vigorous activity)
                     with targets and improvement suggestions
        """
        try:
            fitness_age = garmin_client.get_fitnessage_data(date)
            if not fitness_age:
                return f"No fitness age data found for {date}."

            # Calculate age difference
            chrono_age = fitness_age.get("chronologicalAge")
            fit_age = fitness_age.get("fitnessAge")
            age_diff = None
            if chrono_age is not None and fit_age is not None:
                age_diff = round(chrono_age - fit_age, 1)

            # Curate to essential fields
            curated = {
                "date": date,
                "fitness_age_years": round(fit_age, 1) if fit_age else None,
                "chronological_age_years": chrono_age,
                "age_difference_years": age_diff,
                "achievable_fitness_age_years": (
                    round(fitness_age.get("achievableFitnessAge"), 1)
                    if fitness_age.get("achievableFitnessAge")
                    else None
                ),
                "previous_fitness_age_years": (
                    round(fitness_age.get("previousFitnessAge"), 1)
                    if fitness_age.get("previousFitnessAge")
                    else None
                ),
                "last_updated": fitness_age.get("lastUpdated"),
            }

            # Optionally include component details
            if details:
                components = fitness_age.get("components", {})
                curated_components = {}

                for comp_name, comp_data in components.items():
                    if not isinstance(comp_data, dict):
                        continue

                    comp_info = {"value": comp_data.get("value")}

                    # Add target and improvement info if present
                    if comp_data.get("targetValue") is not None:
                        comp_info["target"] = comp_data.get("targetValue")
                    if comp_data.get("improvementValue") is not None:
                        comp_info["improvement_needed"] = comp_data.get("improvementValue")
                    if comp_data.get("potentialAge") is not None:
                        comp_info["potential_age_if_improved"] = round(
                            comp_data.get("potentialAge"), 1
                        )
                    if comp_data.get("priority") is not None:
                        comp_info["priority"] = comp_data.get("priority")
                    if comp_data.get("stale") is not None:
                        comp_info["stale"] = comp_data.get("stale")
                    if comp_data.get("lastMeasurementDate") is not None:
                        comp_info["last_measurement"] = comp_data.get("lastMeasurementDate")

                    curated_components[comp_name] = comp_info

                if curated_components:
                    curated["components"] = curated_components

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving fitness age data: {str(e)}"

    @app.tool()
    async def get_training_status(date: str) -> str:
        """Get training status with curated metrics

        Returns comprehensive training status including load, VO2 max, recovery,
        and training readiness indicators.

        Args:
            date: Date in YYYY-MM-DD format
        """
        try:
            status = _as_dict(garmin_client.get_training_status(date))
            if not status:
                return f"No training status data found for {date}."

            # Extract from nested structure
            # Use `_as_dict()` for nested Garmin sections so null or non-dict
            # values are treated as missing instead of causing attribute errors.
            recent_status = _as_dict(status.get("mostRecentTrainingStatus"))
            latest_data = _as_dict(recent_status.get("latestTrainingStatusData"))

            try:
                devices = garmin_client.get_devices()
            except Exception:
                devices = None
            device_data, reporting_id, reporting_name, is_primary_tracker = (
                _select_training_device(latest_data, devices)
            )

            acwr_data = _as_dict(device_data.get("acuteTrainingLoadDTO"))

            # VO2 Max data
            most_recent_vo2 = _as_dict(status.get("mostRecentVO2Max"))
            vo2_data = _as_dict(most_recent_vo2.get("generic"))
            cycling_vo2_data = _as_dict(most_recent_vo2.get("cycling"))

            # Training load balance
            load_balance = _as_dict(status.get("mostRecentTrainingLoadBalance"))
            load_map = _as_dict(load_balance.get("metricsTrainingLoadBalanceDTOMap"))
            load_data: Dict[str, Any] = {}
            load_device_id: Optional[str] = None
            # Load-balance is also device-keyed. Never attach the first
            # available record to a different reporting device.
            if reporting_id is None:
                # A day can have Load Focus without a training-status snapshot.
                # Select its own device and retain that ID as provenance.
                load_data, load_device_id, _, _ = _select_training_device(load_map, devices)
            else:
                for key, data in load_map.items():
                    if not isinstance(data, dict) or not data:
                        continue
                    candidate_id = _device_id(data.get("deviceId")) or _device_id(key)
                    if candidate_id == reporting_id:
                        load_data = data
                        load_device_id = candidate_id
                        break

            # Curate to essential fields only - remove userIds
            curated = {
                "date": device_data.get("calendarDate", date),
                "reporting_device_id": int(reporting_id)
                if reporting_id and reporting_id.isdigit()
                else reporting_id,
                "reporting_device_name": reporting_name,
                "load_device_id": int(load_device_id)
                if load_device_id and load_device_id.isdigit()
                else load_device_id,
                # Training status
                "training_status": device_data.get("trainingStatus"),
                "training_status_feedback": device_data.get(
                    "trainingStatusFeedbackPhrase"
                ),
                "sport": device_data.get("sport"),
                "fitness_trend": device_data.get("fitnessTrend"),
                # VO2 Max
                "vo2_max": vo2_data.get("vo2MaxValue"),
                "vo2_max_precise": vo2_data.get("vo2MaxPreciseValue"),
                "cycling_vo2_max": cycling_vo2_data.get("vo2MaxValue"),
                "cycling_vo2_max_precise": cycling_vo2_data.get("vo2MaxPreciseValue"),
                # Monthly training load
                "monthly_load_aerobic_low": load_data.get("monthlyLoadAerobicLow"),
                "monthly_load_aerobic_high": load_data.get("monthlyLoadAerobicHigh"),
                "monthly_load_anaerobic": load_data.get("monthlyLoadAnaerobic"),
                "training_balance_feedback": load_data.get(
                    "trainingBalanceFeedbackPhrase"
                ),
            }

            if is_primary_tracker is not False:
                curated.update(
                    {
                        "acute_load": acwr_data.get("dailyTrainingLoadAcute"),
                        "chronic_load": acwr_data.get("dailyTrainingLoadChronic"),
                        "load_ratio": acwr_data.get("dailyAcuteChronicWorkloadRatio"),
                        "acwr_status": acwr_data.get("acwrStatus"),
                        "acwr_percent": acwr_data.get("acwrPercent"),
                        "optimal_chronic_load_min": acwr_data.get("minTrainingLoadChronic"),
                        "optimal_chronic_load_max": acwr_data.get("maxTrainingLoadChronic"),
                    }
                )
            else:
                try:
                    readiness = garmin_client.get_training_readiness(date)
                    acute_load, readiness_reason = _tracker_acute_load(
                        readiness, date, _primary_device_id(devices)
                    )
                except Exception:
                    acute_load, readiness_reason = None, "readiness_unavailable"
                if acute_load is not None:
                    curated["acute_load"] = acute_load
                    curated["acute_load_source"] = "training_readiness"
                elif readiness_reason is not None:
                    curated["acute_load_source"] = "unavailable"
                    curated["acute_load_unavailable_reason"] = readiness_reason

            if not load_data and any(
                isinstance(data, dict) and data for data in load_map.values()
            ):
                curated["load_source"] = "unavailable"
                curated["load_unavailable_reason"] = "load_device_mismatch"

            curated = {k: v for k, v in curated.items() if v is not None}
            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving training status data: {str(e)}"

    @app.tool()
    async def get_cycling_ftp() -> str:
        """Get the latest cycling Functional Threshold Power (FTP) data.

        Returns the most recent cycling FTP estimate available from Garmin.
        """
        try:
            ftp_data = garmin_client.get_cycling_ftp()
            if isinstance(ftp_data, list):
                ftp_data = next((item for item in ftp_data if isinstance(item, dict)), None)

            if not ftp_data:
                return "No cycling FTP data found"

            curated = {
                "sport": ftp_data.get("sport"),
                "functional_threshold_power_watts": ftp_data.get(
                    "functionalThresholdPower"
                ),
                "calendar_date": ftp_data.get("calendarDate"),
                "is_stale": ftp_data.get("isStale"),
                "biometric_source_type": ftp_data.get("biometricSourceType"),
            }

            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving cycling FTP data: {str(e)}"

    @app.tool()
    async def get_power_zones(sport: Optional[str] = None) -> str:
        """Get the user's saved power training zones and FTP per sport.

        Garmin stores one power-zone profile per sport (for example CYCLING
        and RUNNING), each with its functional threshold power
        (functionalThresholdPower, watts) and the floor of every zone
        (zone1Floor, zone2Floor, ...). With no sport, this returns every
        profile; pass a sport key to return just that one.

        Args:
            sport: Optional Garmin sport key such as cycling or running.
        """
        try:
            if sport is None:
                zones = garmin_client.get_power_zones()
                if not zones:
                    return "No power zones found"
                return json.dumps(zones, indent=2)

            sport_key = _normalize_power_zone_sport(sport)
            zones = garmin_client.get_power_zones_for_sport(sport_key)
            if not zones:
                return f"No power zones found for sport {sport_key}"
            return json.dumps(zones, indent=2)
        except Exception as e:
            return f"Error retrieving power zones: {str(e)}"

    @app.tool()
    async def set_power_zones(
        sport: str,
        functional_threshold_power: Optional[int] = None,
        zone_floors: Optional[List[int]] = None,
        scale_floors: bool = False,
        confirm: bool = False,
    ) -> str:
        """Set the FTP and/or power-zone floors for one sport.

        WARNING: This mutates the user's Garmin Connect account configuration.
        Call once with confirm=false (the default) to preview the before/after
        values, then call again with confirm=true to write them.

        Garmin stores power zones per sport. The saved profiles are read
        first and sent back with only the requested sport's fields changed,
        so every other sport and every field you do not change is preserved.
        Zone floors are absolute watts (zone1Floor..zoneNFloor, the same
        convention as the BPM floors of heart-rate zones), not percentages of
        FTP. This tool does not recalculate the floors when the FTP changes:
        pass zone_floors too if they should move with it, or set scale_floors
        to move them proportionally. The change affects
        future activities only; recorded activities keep the zones they were
        recorded with.

        After writing, the profile is read back. The result says verified=true
        when Garmin returns the submitted values, or verified=false with the
        mismatching fields (or the confirmation error) when the write was
        accepted but could not be confirmed, including when another sport's
        profile changed or disappeared. For an FTP-only update only the FTP
        is checked; floors Garmin changed on its own are reported as
        floor_changes. Re-read with get_power_zones
        before another update in that case.

        Args:
            sport: Garmin sport key whose zones to change, e.g. cycling.
            functional_threshold_power: New FTP in watts (30 to 2000).
            zone_floors: Strictly increasing floor of each zone in watts,
                         [Z1, Z2, ...], one value per zone the sport's profile
                         has (Garmin normally uses seven).
            scale_floors: Scale the saved floors proportionally to the FTP
                         change (new floor = old floor * new FTP / current
                         FTP, rounded half-up to whole watts; neighbouring
                         floors that round together are bumped to stay
                         strictly increasing). The saved floors must already
                         be strictly increasing: a flat or decreasing saved
                         profile is rejected, so pass zone_floors explicitly
                         for it. Requires functional_threshold_power and
                         cannot be combined with zone_floors. Default false
                         leaves the floors unchanged.
            confirm: Set true after reviewing the preview to write the change.
        """
        if (
            functional_threshold_power is None
            and zone_floors is None
            and not scale_floors
        ):
            return (
                "No fields to update — supply functional_threshold_power, "
                "zone_floors, scale_floors, or a combination."
            )

        tracker = WriteTracker("set_power_zones", "Error updating power zones")
        try:
            sport_key = _normalize_power_zone_sport(sport)
            zones = garmin_client.get_power_zones()
            current = _find_power_zone_config(zones, sport_key)
            if current is None:
                available = sorted(
                    str(zone.get("sport"))
                    for zone in zones
                    if isinstance(zone, dict) and zone.get("sport")
                )
                return (
                    f"No power-zone profile found for sport {sport_key}. "
                    f"Available sports: {', '.join(available) or 'none'}."
                )

            zone_count = _power_zone_count(current)
            scale_ratio: Optional[float] = None
            if scale_floors:
                if zone_floors is not None:
                    raise ValueError("pass either zone_floors or scale_floors, not both")
                if functional_threshold_power is None:
                    raise ValueError(
                        "scale_floors needs functional_threshold_power: it scales the "
                        "saved floors to the new FTP"
                    )
                current_ftp = current.get("functionalThresholdPower")
                if not _is_whole_number(current_ftp) or current_ftp <= 0:
                    raise ValueError(
                        "cannot scale zone floors: the saved profile has no usable "
                        "functionalThresholdPower; pass zone_floors explicitly"
                    )
                if zone_count == 0:
                    raise ValueError(
                        "this sport's power-zone profile has no zone floors to scale"
                    )
                scale_ratio = functional_threshold_power / current_ftp
                scaled: List[int] = []
                previous_saved: Optional[int] = None
                for zone in range(1, zone_count + 1):
                    floor = current.get(f"zone{zone}Floor")
                    if not _is_whole_number(floor):
                        raise ValueError(
                            f"cannot scale zone floors: zone{zone}Floor is not a whole "
                            "number of watts; pass zone_floors explicitly"
                        )
                    if previous_saved is not None and floor <= previous_saved:
                        # Scaling preserves order, so a flat or decreasing saved
                        # profile would come back as fabricated consecutive watts
                        # (0, 1, 2, ...). Reject it and ask for explicit floors
                        # instead of bumping.
                        raise ValueError(
                            f"cannot scale zone floors: the saved profile is not "
                            f"strictly increasing (zone{zone - 1}Floor="
                            f"{previous_saved}, zone{zone}Floor={floor}); pass "
                            "zone_floors explicitly"
                        )
                    previous_saved = floor
                    # Exact integer round-half-up: float drift could otherwise move a
                    # floor by a watt at .5 boundaries versus the documented formula.
                    value = (
                        2 * floor * functional_threshold_power + current_ftp
                    ) // (2 * current_ftp)
                    if scaled and value <= scaled[-1]:
                        # A small ratio can collapse neighbouring floors; keep them
                        # strictly increasing so the written profile stays valid.
                        value = scaled[-1] + 1
                    scaled.append(value)
                if scaled and scaled[-1] > _POWER_FLOOR_MAX_WATTS:
                    raise ValueError(
                        f"scaled zone floors exceed {_POWER_FLOOR_MAX_WATTS} W; "
                        "pass zone_floors explicitly"
                    )
                zone_floors = scaled
            _validate_power_zone_update(functional_threshold_power, zone_floors, zone_count)

            updated = dict(current)
            if functional_threshold_power is not None:
                updated["functionalThresholdPower"] = functional_threshold_power
            if zone_floors is not None:
                for zone, floor in enumerate(zone_floors, start=1):
                    updated[f"zone{zone}Floor"] = floor

            before = _power_zone_summary(current)
            after = _power_zone_summary(updated)
            if before == after:
                return json.dumps({
                    "status": "no_change",
                    "sport": sport_key,
                    "current": before,
                    "message": "The requested values match the saved profile; nothing was written.",
                }, indent=2)

            updated["changeState"] = "CHANGED"

            if not confirm:
                preview = {
                    "status": "needs_confirmation",
                    "sport": sport_key,
                    "before": before,
                    "after": after,
                    "message": (
                        "This changes the account's power zones for future activities. "
                        "Call again with confirm=true to proceed."
                    ),
                }
                if functional_threshold_power is not None and zone_floors is None:
                    preview["note"] = (
                        "Only the FTP changes; the zone floors stay at their current watt values."
                    )
                elif scale_floors:
                    preview["note"] = (
                        f"Zone floors scale with the FTP change (x{scale_ratio:g}, "
                        f"whole watts, kept strictly increasing): "
                        f"{before['zone_floors']} -> {after['zone_floors']}."
                    )
                return json.dumps(preview, indent=2)

            # The endpoint is PUT .../powerZones/all and was only verified
            # with the full list, so send every profile just read with only
            # the target sport replaced; a one-sport list might replace the
            # whole collection.
            others_before = {
                str(zone.get("sport")).upper(): _power_zone_summary(zone)
                for zone in zones
                if isinstance(zone, dict) and zone.get("sport") and zone is not current
            }
            payload = [updated if zone is current else zone for zone in zones]
            tracker.sending()
            garmin_client.update_power_zones(payload)
            tracker.committed()

            try:
                saved_zones = garmin_client.get_power_zones()
                confirmed = _find_power_zone_config(saved_zones, sport_key)
                if confirmed is None:
                    raise ValueError(f"No {sport_key} power-zone profile was present on read-back")
            except Exception as e:
                return json.dumps({
                    "status": "success",
                    "write_committed": True,
                    "verified": False,
                    "sport": sport_key,
                    "message": "Garmin accepted the update, but the saved profile could not be confirmed. Re-read the profile before another update.",
                    "confirmation_error": str(e),
                    "submitted_configuration": updated,
                }, indent=2)

            other_sport_changes = {}
            for other_key, other_before in others_before.items():
                other_saved = _find_power_zone_config(saved_zones, other_key)
                other_after = (
                    _power_zone_summary(other_saved) if other_saved is not None else None
                )
                if other_after != other_before:
                    other_sport_changes[other_key] = {
                        "before": other_before,
                        "saved": other_after,
                    }
            if other_sport_changes:
                return json.dumps({
                    "status": "success",
                    "write_committed": True,
                    "verified": False,
                    "sport": sport_key,
                    "message": "Garmin accepted the update, but other sports' power zones changed or disappeared. Re-read all profiles with get_power_zones and restore them if needed.",
                    "other_sport_changes": other_sport_changes,
                    "saved_configuration": confirmed,
                }, indent=2)

            saved = _power_zone_summary(confirmed)
            ftp_only = zone_floors is None
            if ftp_only:
                mismatch = (
                    saved["functionalThresholdPower"] != after["functionalThresholdPower"]
                )
            else:
                mismatch = saved != after
            if mismatch:
                return json.dumps({
                    "status": "success",
                    "write_committed": True,
                    "verified": False,
                    "sport": sport_key,
                    "message": "Garmin accepted the update, but the saved values differ from the submitted ones. Re-read the profile before another update.",
                    "submitted": after,
                    "saved": saved,
                    "saved_configuration": confirmed,
                }, indent=2)
            result = {
                "status": "success",
                "write_committed": True,
                "verified": True,
                "sport": sport_key,
                "before": before,
                "saved_configuration": confirmed,
            }
            if ftp_only and saved["zone_floors"] != after["zone_floors"]:
                result["floor_changes"] = {
                    "submitted": after["zone_floors"],
                    "saved": saved["zone_floors"],
                    "note": "Garmin changed the zone floors after the FTP update.",
                }
            return json.dumps(result, indent=2)
        except ValueError as e:
            if tracker.sent:
                return tracker.error(e)
            return f"Invalid power-zone settings: {str(e)}"
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def get_lactate_threshold(
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> str:
        """Get lactate threshold data

        Returns lactate threshold information, which is the exercise intensity at
        which lactate starts to accumulate in the blood. This is a key metric for
        endurance training.

        Args:
            start_date: Start date in YYYY-MM-DD format (optional; give with
                end_date for history, omit both for latest)
            end_date: End date in YYYY-MM-DD format (optional; give with
                start_date for history, omit both for latest)
        """
        # A lone date would otherwise fall through to the latest-values query
        # and silently ignore the requested range.
        if bool(start_date) != bool(end_date):
            return (
                "Provide both start_date and end_date for lactate threshold "
                "history, or omit both for the latest values."
            )
        try:
            # Call API with appropriate parameters
            if start_date and end_date:
                threshold = garmin_client.get_lactate_threshold(
                    latest=False,
                    start_date=start_date,
                    end_date=end_date,
                )
            else:
                threshold = garmin_client.get_lactate_threshold(latest=True)

            if not threshold:
                if start_date and end_date:
                    return f"No lactate threshold data found between {start_date} and {end_date}"
                return "No lactate threshold data found"

            # Handle different response formats based on query type
            if start_date and end_date:
                # Historical range format: {speed: [...], heart_rate: [...], power: [...]}
                curated = {
                    "start_date": start_date,
                    "end_date": end_date,
                }

                # Process speed history
                speed_history = threshold.get("speed", [])
                if speed_history:
                    curated["speed_history"] = [
                        {
                            "date": entry.get("from"),
                            "speed_mps": _lactate_threshold_speed_mps(entry.get("value")),
                            "series": entry.get("series"),
                        }
                        for entry in speed_history
                    ]

                # Process heart rate history. garminconnect returns it under
                # "heart_rate"; accept the camelCase key too.
                hr_history = threshold.get("heart_rate") or threshold.get("heartRate")
                if hr_history:
                    curated["heart_rate_history"] = [
                        {
                            "date": entry.get("from"),
                            "heart_rate_bpm": entry.get("value"),
                            "series": entry.get("series"),
                        }
                        for entry in hr_history
                    ]

                # Process power history
                power_history = threshold.get("power", [])
                if power_history:
                    curated["power_history"] = [
                        {
                            "date": entry.get("from"),
                            "power_watts": entry.get("value"),
                            "series": entry.get("series"),
                        }
                        for entry in power_history
                    ]
            else:
                # Latest format: {speed_and_heart_rate: {...}, power: {...}}
                speed_hr = threshold.get("speed_and_heart_rate", {})
                power = threshold.get("power", {})

                raw_speed = speed_hr.get("speed")
                curated = {
                    # Speed and heart rate data
                    "lactate_threshold_speed_mps": _lactate_threshold_speed_mps(raw_speed),
                    "lactate_threshold_heart_rate_bpm": speed_hr.get("heartRate"),
                    "heart_rate_cycling_bpm": speed_hr.get("heartRateCycling"),
                    "speed_hr_date": speed_hr.get("calendarDate"),
                    # Power data
                    "functional_threshold_power_watts": power.get(
                        "functionalThresholdPower"
                    ),
                    "weight_kg": power.get("weight"),
                    "power_to_weight": power.get("powerToWeight"),
                    "sport": power.get("sport"),
                    "power_date": power.get("calendarDate"),
                    "is_stale": power.get("isStale"),
                }

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving lactate threshold data: {str(e)}"

    @app.tool()
    async def request_reload(date: str) -> str:
        """Request reload of epoch data

        Args:
            date: Date in YYYY-MM-DD format
        """
        try:
            validate_date(date, "date")
            result = garmin_client.request_reload(date)
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error requesting data reload: {str(e)}"

    @app.tool()
    async def get_training_load_trend(start_date: str, end_date: str) -> str:
        """Get Garmin's daily acute and chronic training load over a date range.

        Returns, per day, Garmin's acute load (`atl`, the 7-day load), chronic load (`ctl`), their
        difference (`tsb` = ctl - atl), and Garmin's Acute:Chronic Workload Ratio (`acwr`,
        `acwr_status`). These are Garmin's dailyTrainingLoadAcute/Chronic values, not TrainingPeaks
        CTL/ATL: they are on Garmin's weekly load scale, so `tsb` is not comparable to TrainingPeaks
        TSB and TSB form thresholds do not apply. Use `acwr`/`acwr_status` (and the optimal chronic
        load range) to judge whether load is building steadily or spiking.

        Days on which the device produced no new training-status record are omitted rather than
        filled with the previous day's values. If that device is not the primary tracker, such a
        day still returns the tracker's own acute load when there is one.

        Recommended range: 4-8 weeks. Maximum: 90 days.
        Empty days are skipped; a failed daily request returns an error.
        If the time limit is reached, returns the days read so far with
        continue_from, the start_date for the next call.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        MAX_DAYS = 90
        try:
            start = datetime.date.fromisoformat(start_date)
            end = datetime.date.fromisoformat(end_date)
        except ValueError as e:
            return f"Invalid date format: {e}. Use YYYY-MM-DD."

        days = (end - start).days + 1
        if days > MAX_DAYS:
            return f"Date range too large ({days} days). Maximum is {MAX_DAYS} days."
        if days < 1:
            return "end_date must be on or after start_date."

        trend = []
        partial: Dict[str, Any] = {}
        try:
            devices = garmin_client.get_devices()
        except Exception as e:
            if _is_fatal_trend_error(e):
                return f"Error retrieving training load device data: {e}"
            devices = None
        current = start
        while current <= end:
            date_str = current.isoformat()
            try:
                data = garmin_client.get_training_status(date_str)
                if data:
                    # latestTrainingStatusData is a dict keyed by device ID, not
                    # the DTO directly. Pick the primary training device when
                    # available, fall back to the first device. Use `or {}` to
                    # coalesce explicit nulls (Garmin returns None for sections
                    # the user has no data in, which breaks chained `.get`).
                    recent_status = data.get("mostRecentTrainingStatus") or {}
                    latest_data = recent_status.get("latestTrainingStatusData") or {}
                    status_data, reporting_id, reporting_name, is_primary_tracker = (
                        _select_training_device(latest_data, devices)
                    )
                    # mostRecentTrainingStatus is the latest record as of
                    # date_str. When the device did not sync or recompute that
                    # day, the record carries an earlier calendarDate; drop it
                    # instead of relabelling yesterday's values as today's. The
                    # tracker's readiness load, read below, has its own date.
                    record_date = status_data.get("calendarDate")
                    is_stale = isinstance(record_date, str) and record_date[:10] != date_str
                    if is_stale:
                        data = status_data = {}
                        reporting_id = reporting_name = None
                    atl_dto = status_data.get("acuteTrainingLoadDTO") or {}
                    most_recent_vo2 = data.get("mostRecentVO2Max") or {}
                    vo2_data = most_recent_vo2.get("generic") or {}
                    entry: Dict[str, Any] = {"date": date_str}
                    if reporting_id is not None:
                        entry["reporting_device_id"] = (
                            int(reporting_id) if reporting_id.isdigit() else reporting_id
                        )
                    if reporting_name is not None:
                        entry["reporting_device_name"] = reporting_name
                    atl = atl_dto.get("dailyTrainingLoadAcute")
                    ctl = atl_dto.get("dailyTrainingLoadChronic")
                    acwr = atl_dto.get("dailyAcuteChronicWorkloadRatio")
                    if is_primary_tracker is False:
                        try:
                            readiness = garmin_client.get_training_readiness(date_str)
                            atl, readiness_reason = _tracker_acute_load(
                                readiness, date_str, _primary_device_id(devices)
                            )
                        except Exception as e:
                            if _is_fatal_trend_error(e) or isinstance(
                                e, ToolDeadlineExceeded
                            ):
                                raise
                            atl, readiness_reason = None, "readiness_unavailable"
                            entry["readiness_error"] = str(e)
                        ctl = None
                        acwr = None
                        if atl is not None:
                            entry["atl_source"] = "training_readiness"
                        elif not is_stale or "readiness_error" in entry:
                            entry["atl_source"] = "unavailable"
                            entry["atl_unavailable_reason"] = readiness_reason
                    if atl is not None:
                        entry["atl"] = round(atl, 1)
                    if ctl is not None:
                        entry["ctl"] = round(ctl, 1)
                    if atl is not None and ctl is not None:
                        entry["tsb"] = round(ctl - atl, 1)
                    if acwr is not None:
                        entry["acwr"] = round(acwr, 2)
                    acwr_status = atl_dto.get("acwrStatus")
                    if acwr_status and is_primary_tracker is not False:
                        entry["acwr_status"] = acwr_status
                    acwr_pct = atl_dto.get("acwrPercent")
                    if acwr_pct is not None and is_primary_tracker is not False:
                        entry["acwr_percent"] = acwr_pct
                    chronic_min = atl_dto.get("minTrainingLoadChronic")
                    if chronic_min is not None and is_primary_tracker is not False:
                        entry["optimal_chronic_load_min"] = round(chronic_min, 1)
                    chronic_max = atl_dto.get("maxTrainingLoadChronic")
                    if chronic_max is not None and is_primary_tracker is not False:
                        entry["optimal_chronic_load_max"] = round(chronic_max, 1)
                    # Device data now has training status fields flattened — no
                    # longer wrapped in a trainingStatusDTO sub-object.
                    ts_phrase = status_data.get("trainingStatusFeedbackPhrase")
                    if ts_phrase:
                        entry["training_status"] = ts_phrase
                    ts_code = status_data.get("trainingStatus")
                    if ts_code is not None:
                        entry["training_status_code"] = ts_code
                    fitness_trend = status_data.get("fitnessTrend")
                    if fitness_trend is not None:
                        entry["fitness_trend"] = fitness_trend
                    vo2 = vo2_data.get("vo2MaxValue")
                    if vo2 is not None:
                        entry["vo2_max"] = round(vo2, 1)
                    if len(entry) > 1:  # has more than just date
                        trend.append(entry)
            except Exception as e:
                if isinstance(e, ToolDeadlineExceeded) and current > start:
                    partial = partial_range(date_str, end_date)
                    break
                return f"Error retrieving training load data for {date_str}: {e}"
            current += datetime.timedelta(days=1)

        if not trend and not partial:
            return f"No training load data found between {start_date} and {end_date}."

        return json.dumps({
            "start_date": start_date,
            "end_date": end_date,
            "days_with_data": len(trend),
            **partial,
            "trend": trend,
        }, indent=2)

    @app.tool()
    async def get_training_load_balance(date: str) -> str:
        """Get Garmin's Load Focus — the distribution of the trailing-month
        training load across Aerobic Low, Aerobic High, and Anaerobic intensity
        bands, plus the system's feedback phrase (e.g. AEROBIC_HIGH_SHORTAGE,
        BALANCED, ANAEROBIC_SHORTAGE).

        Use this to assess whether the athlete's training mix is balanced or
        deficient in a particular intensity band. Each band reports its load
        alongside Garmin's target range; a `status` of "below", "within", or
        "above" is computed from the load relative to that range.

        Garmin reports Load Focus per device. The primary activity tracker's
        record is used when it can be identified; `load_device_id` and
        `load_device_name` say which device the numbers came from.

        Args:
            date: Date in YYYY-MM-DD format
        """
        try:
            data = garmin_client.get_training_status(date)
        except Exception as e:
            return f"Error retrieving training load balance: {str(e)}"

        if not data:
            return f"No training load balance data found for {date}."

        # Same `or {}` pattern as the rest of this module: Garmin returns
        # explicit None for sections the user has no data in, which breaks
        # chained .get with a default arg.
        load_balance = data.get("mostRecentTrainingLoadBalance") or {}
        load_map = load_balance.get("metricsTrainingLoadBalanceDTOMap") or {}

        # Device-keyed like the status map: select with the same helper as
        # get_training_status (primary tracker, then Garmin's primary-training
        # marker) rather than whichever device happens to come first.
        try:
            devices = garmin_client.get_devices()
        except Exception:
            devices = None
        load_data, load_device_id, load_device_name, _ = _select_training_device(
            load_map, devices
        )

        if not load_data:
            return f"No training load balance data found for {date}."

        def _band(load_key: str, min_key: str, max_key: str) -> Optional[Dict[str, Any]]:
            load = load_data.get(load_key)
            tmin = load_data.get(min_key)
            tmax = load_data.get(max_key)
            if load is None and tmin is None and tmax is None:
                return None
            band: Dict[str, Any] = {}
            if load is not None:
                band["load"] = round(load, 1)
            if tmin is not None:
                band["target_min"] = tmin
            if tmax is not None:
                band["target_max"] = tmax
            if load is not None and tmin is not None and tmax is not None:
                if load < tmin:
                    band["status"] = "below"
                elif load > tmax:
                    band["status"] = "above"
                else:
                    band["status"] = "within"
            return band

        result: Dict[str, Any] = {
            "date": load_data.get("calendarDate", date),
        }
        if load_device_id is not None:
            result["load_device_id"] = (
                int(load_device_id) if load_device_id.isdigit() else load_device_id
            )
        if load_device_name is not None:
            result["load_device_name"] = load_device_name
        feedback = load_data.get("trainingBalanceFeedbackPhrase")
        if feedback:
            result["feedback"] = feedback

        aerobic_low = _band(
            "monthlyLoadAerobicLow",
            "monthlyLoadAerobicLowTargetMin",
            "monthlyLoadAerobicLowTargetMax",
        )
        if aerobic_low:
            result["aerobic_low"] = aerobic_low

        aerobic_high = _band(
            "monthlyLoadAerobicHigh",
            "monthlyLoadAerobicHighTargetMin",
            "monthlyLoadAerobicHighTargetMax",
        )
        if aerobic_high:
            result["aerobic_high"] = aerobic_high

        anaerobic = _band(
            "monthlyLoadAnaerobic",
            "monthlyLoadAnaerobicTargetMin",
            "monthlyLoadAnaerobicTargetMax",
        )
        if anaerobic:
            result["anaerobic"] = anaerobic

        return json.dumps(result, indent=2)

    @app.tool()
    async def get_hrv_trend(start_date: str, end_date: str) -> str:
        """Get HRV (Heart Rate Variability) trend over a date range.

        Returns daily HRV values and weekly rolling averages. Single-day HRV is too noisy
        to act on — use this tool to identify baseline shifts that signal accumulated fatigue
        or recovery. A drop of >10ms from the 7-day baseline warrants reducing training load.

        Recommended range: 7-21 days. Maximum: 30 days.
        Empty days are skipped; a failed daily request returns an error.
        If the time limit is reached, returns the days read so far with
        continue_from, the start_date for the next call.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        MAX_DAYS = 30
        try:
            start = datetime.date.fromisoformat(start_date)
            end = datetime.date.fromisoformat(end_date)
        except ValueError as e:
            return f"Invalid date format: {e}. Use YYYY-MM-DD."

        days = (end - start).days + 1
        if days > MAX_DAYS:
            return f"Date range too large ({days} days). Maximum is {MAX_DAYS} days."
        if days < 1:
            return "end_date must be on or after start_date."

        trend = []
        partial: Dict[str, Any] = {}
        current = start
        while current <= end:
            date_str = current.isoformat()
            try:
                data = garmin_client.get_hrv_data(date_str)
                if data:
                    hrv_summary = data.get("hrvSummary") or {}
                    entry: Dict[str, Any] = {"date": date_str}
                    last_night = hrv_summary.get("lastNightAvg")
                    weekly_avg = hrv_summary.get("weeklyAvg")
                    status = hrv_summary.get("status")
                    feedback = hrv_summary.get("feedbackPhrase")
                    high_hrv = hrv_summary.get("lastNight5MinHigh")
                    if last_night is not None:
                        entry["last_night_avg_hrv_ms"] = round(last_night, 1)
                    if weekly_avg is not None:
                        entry["weekly_avg_hrv_ms"] = round(weekly_avg, 1)
                    if high_hrv is not None:
                        entry["last_night_5min_high_hrv_ms"] = round(high_hrv, 1)
                    if status:
                        entry["status"] = status
                    if feedback:
                        entry["feedback"] = feedback
                    if len(entry) > 1:
                        trend.append(entry)
            except Exception as e:
                if isinstance(e, ToolDeadlineExceeded) and current > start:
                    partial = partial_range(date_str, end_date)
                    break
                return f"Error retrieving HRV data for {date_str}: {e}"
            current += datetime.timedelta(days=1)

        if not trend and not partial:
            return f"No HRV data found between {start_date} and {end_date}."

        # Compute the period average from the available nightly values
        hrv_values = [e.get("last_night_avg_hrv_ms") for e in trend if e.get("last_night_avg_hrv_ms") is not None]
        rolling_avg = None
        if hrv_values:
            rolling_avg = round(sum(hrv_values) / len(hrv_values), 1)

        return json.dumps({
            "start_date": start_date,
            "end_date": end_date,
            "days_with_data": len(trend),
            **partial,
            "period_avg_hrv_ms": rolling_avg,
            "trend": trend,
        }, indent=2)

    @app.tool()
    async def get_vo2max_trend(
        start_date: str,
        end_date: str,
        sport: Literal["auto", "running", "cycling", "both"] = "auto",
    ) -> str:
        """Get VO2 max trend over a date range.

        Returns daily VO2 max estimates from Garmin's FirstBeat algorithm. Use this to track
        whether training is producing fitness gains over weeks or months. Flat or declining
        VO2 max over 4+ weeks suggests insufficient training stimulus or overreaching.

        Note: VO2 max estimates are smoothed and update gradually — daily changes of <0.5
        are within normal noise. Focus on the 4-6 week trend direction.

        Garmin records a new VO2 max value only on days with a recompute (after an
        activity). Days in between carry the last known value forward and are marked
        with "carried_forward": true, matching the trend chart in Garmin Connect.
        Dated status values retain their measurement date. data_points counts
        displayed days, including carried-forward values. latest_measured_date
        is the last recompute day, which can fall before start_date.

        If historical values are unavailable, the current profile estimate is returned
        separately and is not represented as a historical trend point.
        Endpoint-specific failures remain visible in request_errors when a
        fallback succeeds. Authentication, rate-limit, and connection failures
        stop the request.
        If the time limit is reached, returns the days read so far with
        continue_from, the start_date for the next call.

        Garmin keeps separate running and cycling VO2 max series. The
        response's "sport" says which one the trend is. "auto" (default)
        returns running whenever the range has any running value and cycling
        otherwise; "both" returns each series under "sports".

        Recommended range: 4-12 weeks. Maximum: 90 days.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
            sport: "auto" (default), "running", "cycling", or "both"
        """
        MAX_DAYS = 90
        try:
            start = datetime.date.fromisoformat(start_date)
            end = datetime.date.fromisoformat(end_date)
        except ValueError as e:
            return f"Invalid date format: {e}. Use YYYY-MM-DD."

        days = (end - start).days + 1
        if days > MAX_DAYS:
            return f"Date range too large ({days} days). Maximum is {MAX_DAYS} days."
        if days < 1:
            return "end_date must be on or after start_date."

        histories: Dict[str, List[Dict[str, Any]]] = {
            "running": [],
            "cycling": [],
        }
        request_errors = []
        partial: Dict[str, Any] = {}

        def add_measurements(measurement_date, measurements, source):
            for sport, vo2 in measurements.items():
                if not any(entry["date"] == measurement_date for entry in histories[sport]):
                    histories[sport].append({
                        "date": measurement_date,
                        "vo2_max": round(vo2, 1),
                        "source": source,
                    })

        range_measurements: Optional[Dict[str, Dict[str, float]]] = None
        try:
            range_supported, range_data = _get_max_metrics_range(
                garmin_client, start_date, end_date
            )
            if range_supported:
                range_measurements = _extract_dated_vo2_measurements(range_data)
        except Exception as e:
            if _is_fatal_trend_error(e):
                return f"Error retrieving VO2 max data: {e}"
            request_errors.append({"source": "get_max_metrics", "error": str(e)})
            # The range endpoint exists but failed. Continue with training status
            # without retrying the same max-metrics endpoint once per day.
            range_measurements = {}

        current = start
        while current <= end:
            date_str = current.isoformat()
            measurements: Dict[str, float] = {}
            source = None

            if range_measurements is not None:
                measurements = range_measurements.get(date_str, {})
                if measurements:
                    source = "get_max_metrics"
                method_names = ("get_training_status",) if not measurements else ()
            else:
                method_names = ("get_training_status", "get_max_metrics")

            for method_name in method_names:
                method = getattr(garmin_client, method_name, None)
                if not callable(method):
                    continue
                try:
                    payload = method(date_str)
                    measurements = _extract_vo2_measurements(payload)
                    dated_measurements = _extract_dated_vo2_measurements(payload)
                    if dated_measurements:
                        dated_sports = set()
                        for measurement_date, values in dated_measurements.items():
                            dated_sports.update(values)
                            if measurement_date <= date_str:
                                add_measurements(measurement_date, values, method_name)
                        # mostRecentVO2Max may repeat an earlier measurement;
                        # its own date, rather than the requested date, is authoritative.
                        measurements = {
                            sport: value for sport, value in measurements.items()
                            if sport not in dated_sports
                        }
                        if not measurements:
                            break
                except Exception as e:
                    if isinstance(e, ToolDeadlineExceeded) and current > start:
                        partial = partial_range(date_str, end_date)
                        break
                    if _is_fatal_trend_error(e) or isinstance(e, ToolDeadlineExceeded):
                        return f"Error retrieving VO2 max data for {date_str}: {e}"
                    request_errors.append({"source": method_name, "date": date_str, "error": str(e)})
                    continue
                if not measurements:
                    continue
                source = method_name
                break

            if partial:
                # Carry values forward only up to the last day that was read.
                end = current - datetime.timedelta(days=1)
                break
            add_measurements(date_str, measurements, source)
            current += datetime.timedelta(days=1)

        def summarize(series_sport):
            series = _build_vo2_trend_series(histories[series_sport], end)
            trend = [entry for entry in series if entry["date"] >= start_date]
            # The last real recompute, which can precede the range when the
            # whole range is carried forward.
            measured = [entry for entry in series if not entry.get("carried_forward")]
            first_vo2 = trend[0]["vo2_max"] if trend else None
            latest_vo2 = trend[-1]["vo2_max"] if trend else None
            change = (
                round(latest_vo2 - first_vo2, 1)
                if (first_vo2 is not None and latest_vo2 is not None)
                else None
            )
            return {
                "data_points": len(trend),
                "first_vo2_max": first_vo2,
                "latest_vo2_max": latest_vo2,
                "latest_measured_date": measured[-1]["date"] if measured else None,
                "change": change,
                "trend": trend,
            }

        if sport == "auto":
            # A runner who also rides usually has more cycling recomputes, so
            # coverage alone would hide the running series.
            selected_sports = [
                "cycling"
                if histories["cycling"] and not histories["running"]
                else "running"
            ]
        elif sport == "both":
            selected_sports = ["running", "cycling"]
        else:
            selected_sports = [sport]
        summaries = {name: summarize(name) for name in selected_sports}

        current_estimate = None
        current_sport = None
        if not partial and not any(summary["trend"] for summary in summaries.values()):
            try:
                profile = garmin_client.get_user_profile()
            except Exception as e:
                if _is_fatal_trend_error(e):
                    return f"Error retrieving VO2 max data: {e}"
                request_errors.append({"source": "get_user_profile", "error": str(e)})
                profile = None

            profile_measurements = _extract_vo2_measurements(profile)
            if sport in ("running", "cycling"):
                profile_measurements = {
                    name: value for name, value in profile_measurements.items()
                    if name == sport
                }
            if profile_measurements:
                current_sport = (
                    "running" if "running" in profile_measurements else "cycling"
                )
                current_estimate = profile_measurements[current_sport]
            else:
                if request_errors:
                    return f"Error retrieving VO2 max data: {request_errors[-1]['error']}"
                sport_label = "" if sport in ("auto", "both") else f"{sport} "
                return f"No {sport_label}VO2 max data found between {start_date} and {end_date}."

        response: Dict[str, Any] = {
            "start_date": start_date,
            "end_date": end_date,
            **partial,
        }
        if sport == "both":
            response["sport"] = "both"
            response["sports"] = summaries
        else:
            response.update(summaries[selected_sports[0]])
            if summaries[selected_sports[0]]["trend"] or sport != "auto":
                response["sport"] = selected_sports[0]
        if request_errors:
            response["request_errors"] = request_errors

        if current_estimate is not None:
            response["current_vo2_max_estimate"] = {
                "vo2_max": round(current_estimate, 1),
                "sport": current_sport,
                "source": "get_user_profile",
            }
            response["note"] = (
                "Historical VO2 max values were not available from Garmin; "
                "returning the current profile estimate separately."
            )

        return json.dumps(response, indent=2)

    @app.tool()
    async def get_respiration_trend(start_date: str, end_date: str) -> str:
        """Get overnight respiration rate trend over a date range.

        Elevated resting respiration rate (compared to personal baseline) is an early
        warning sign for overreaching, illness, or poor recovery. Use this alongside HRV
        trend for a complete recovery picture.

        Recommended range: 7-21 days. Maximum: 30 days.
        Empty days are skipped; a failed daily request returns an error.
        If the time limit is reached, returns the days read so far with
        continue_from, the start_date for the next call.

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
        """
        MAX_DAYS = 30
        try:
            start = datetime.date.fromisoformat(start_date)
            end = datetime.date.fromisoformat(end_date)
        except ValueError as e:
            return f"Invalid date format: {e}. Use YYYY-MM-DD."

        days = (end - start).days + 1
        if days > MAX_DAYS:
            return f"Date range too large ({days} days). Maximum is {MAX_DAYS} days."
        if days < 1:
            return "end_date must be on or after start_date."

        trend = []
        partial: Dict[str, Any] = {}
        current = start
        while current <= end:
            date_str = current.isoformat()
            try:
                data = garmin_client.get_respiration_data(date_str)
                if data:
                    entry: Dict[str, Any] = {"date": date_str}
                    avg_waking = data.get("avgWakingRespirationValue")
                    avg_sleep = data.get("avgSleepRespirationValue")
                    high_sleep = data.get("highestRespirationValue")
                    low_sleep = data.get("lowestRespirationValue")
                    if avg_waking is not None:
                        entry["avg_waking_breaths_per_min"] = round(avg_waking, 1)
                    if avg_sleep is not None:
                        entry["avg_sleep_breaths_per_min"] = round(avg_sleep, 1)
                    if high_sleep is not None:
                        entry["highest_breaths_per_min"] = round(high_sleep, 1)
                    if low_sleep is not None:
                        entry["lowest_breaths_per_min"] = round(low_sleep, 1)
                    if len(entry) > 1:
                        trend.append(entry)
            except Exception as e:
                if isinstance(e, ToolDeadlineExceeded) and current > start:
                    partial = partial_range(date_str, end_date)
                    break
                return f"Error retrieving respiration data for {date_str}: {e}"
            current += datetime.timedelta(days=1)

        if not trend and not partial:
            return f"No respiration data found between {start_date} and {end_date}."

        sleep_values = [e["avg_sleep_breaths_per_min"] for e in trend if "avg_sleep_breaths_per_min" in e]
        avg_sleep_overall = round(sum(sleep_values) / len(sleep_values), 1) if sleep_values else None

        return json.dumps({
            "start_date": start_date,
            "end_date": end_date,
            "days_with_data": len(trend),
            **partial,
            "period_avg_sleep_breaths_per_min": avg_sleep_overall,
            "trend": trend,
        }, indent=2)

    @app.tool()
    async def get_running_tolerance(date: str) -> str:
        """Get Running Tolerance for a single day.

        Returns Garmin's running load capacity model: how much running load the
        athlete can currently absorb (tolerance), the intensity-adjusted load
        their recent runs have produced (acute load), and the raw distance behind
        that load. All three are expressed in km so they're directly comparable —
        `load_ratio` (acute_load_km / distance_km) quantifies how much intensity
        is inflating the cost of each kilometer run.

        Args:
            date: Date in YYYY-MM-DD format
        """
        try:
            data = garmin_client.get_running_tolerance(date, date, aggregation="daily")
        except Exception as e:
            return f"Error retrieving running tolerance data: {str(e)}"

        if not data:
            return f"No running tolerance data found for {date}."

        entry = data[0]
        tolerance = entry.get("acuteTolerance")
        acute_load = entry.get("acuteImpactLoad")
        distance = entry.get("acuteDistance")

        curated: Dict[str, Any] = {"date": entry.get("calendarDate", date)}
        if tolerance is not None:
            curated["tolerance_km"] = round(tolerance / 1000, 2)
        if acute_load is not None:
            curated["acute_load_km"] = round(acute_load / 1000, 2)
        if distance is not None:
            curated["distance_km"] = round(distance / 1000, 2)
        if acute_load is not None and distance:
            curated["load_ratio"] = round(acute_load / distance, 2)
        feedback = entry.get("runningToleranceFeedBackPhrase")
        if feedback:
            curated["feedback_phrase"] = feedback

        return json.dumps(curated, indent=2)

    @app.tool()
    async def get_running_tolerance_trend(
        start_date: str,
        end_date: str,
        aggregation: Literal["daily", "weekly"] = "weekly",
    ) -> str:
        """Get Running Tolerance trend over a date range.

        Running Tolerance moves slowly — its value is in the trajectory, not any
        single day. Returns, per period: tolerance_km (current load capacity),
        acute_load_km (intensity-adjusted load), distance_km (actual distance
        run), and load_ratio (acute_load_km / distance_km — how much intensity
        inflates the cost of each kilometer). Weekly aggregation (default) gives
        a compact multi-month view; daily gives day-to-day resolution for a
        shorter window.

        Recommended range: 4-12 weeks. Maximum: 90 days for daily aggregation,
        366 days for weekly (this endpoint returns the whole range in one call,
        so the limit protects output size, not request volume).

        Args:
            start_date: Start date in YYYY-MM-DD format
            end_date: End date in YYYY-MM-DD format
            aggregation: "daily" or "weekly" (default "weekly")
        """
        try:
            start = datetime.date.fromisoformat(start_date)
            end = datetime.date.fromisoformat(end_date)
        except ValueError as e:
            return f"Invalid date format: {e}. Use YYYY-MM-DD."

        days = (end - start).days + 1
        if days < 1:
            return "end_date must be on or after start_date."

        max_days = 90 if aggregation == "daily" else 366
        if days > max_days:
            return (
                f"Date range too large ({days} days). Maximum is {max_days} "
                f"days for {aggregation} aggregation."
            )

        try:
            data = garmin_client.get_running_tolerance(
                start_date, end_date, aggregation=aggregation
            )
        except Exception as e:
            return f"Error retrieving running tolerance trend: {str(e)}"

        if not data:
            return f"No running tolerance data found between {start_date} and {end_date}."

        trend = []
        for entry in data:
            if aggregation == "daily":
                tolerance = entry.get("acuteTolerance")
                acute_load = entry.get("acuteImpactLoad")
                distance = entry.get("acuteDistance")
            else:
                tolerance = entry.get("tolerance")
                acute_load = entry.get("totalImpactLoad")
                distance = entry.get("totalDistance")

            point: Dict[str, Any] = {"date": entry.get("calendarDate")}
            if tolerance is not None:
                point["tolerance_km"] = round(tolerance / 1000, 2)
            if acute_load is not None:
                point["acute_load_km"] = round(acute_load / 1000, 2)
            if distance is not None:
                point["distance_km"] = round(distance / 1000, 2)
            if acute_load is not None and distance:
                point["load_ratio"] = round(acute_load / distance, 2)

            if aggregation == "daily":
                feedback = entry.get("runningToleranceFeedBackPhrase")
                if feedback:
                    point["feedback_phrase"] = feedback
            else:
                if entry.get("startOfWeek") is not None:
                    point["start_of_week"] = entry.get("startOfWeek")
                if entry.get("endOfWeek") is not None:
                    point["end_of_week"] = entry.get("endOfWeek")
                if entry.get("weekIndex") is not None:
                    point["week_index"] = entry.get("weekIndex")

            trend.append(point)

        # The daily aggregation is not returned in chronological order by the API.
        trend.sort(key=lambda p: p.get("date") or "")

        tolerance_values = [p["tolerance_km"] for p in trend if "tolerance_km" in p]
        first_tolerance = tolerance_values[0] if tolerance_values else None
        latest_tolerance = tolerance_values[-1] if tolerance_values else None
        change = (
            round(latest_tolerance - first_tolerance, 2)
            if first_tolerance is not None and latest_tolerance is not None
            else None
        )

        return json.dumps({
            "start_date": start_date,
            "end_date": end_date,
            "aggregation": aggregation,
            "data_points": len(trend),
            "first_tolerance_km": first_tolerance,
            "latest_tolerance_km": latest_tolerance,
            "tolerance_change_km": change,
            "trend": trend,
        }, indent=2)

    @app.tool()
    async def get_acclimation(date: str) -> str:
        """Get heat and altitude acclimation status for a given date.

        Garmin tracks how adapted the athlete currently is to training in heat
        and at altitude. heat_acclimation_percent runs 0-100 and decays without
        continued exposure; use it to judge readiness for a warm-weather race.

        heat_trend reports Garmin's own label (e.g. ACCLIMATIZED). The
        previous_* fields hold the prior reading so direction of travel is
        visible without a second call.

        VO2 max is not returned here; use get_training_status or get_vo2max_trend.

        Args:
            date: Date in YYYY-MM-DD format
        """
        try:
            data = garmin_client.get_max_metrics(date)
        except Exception as e:
            return f"Error retrieving acclimation data: {str(e)}"

        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict):
            return f"No acclimation data found for {date}."

        acc = _as_dict(data.get("heatAltitudeAcclimation"))
        if not acc:
            return (
                f"No acclimation data found for {date}. Garmin populates this only "
                "after outdoor activities in heat or at altitude."
            )

        result: Dict[str, Any] = {"date": acc.get("calendarDate", date)}

        for out_key, in_key in (
            ("heat_acclimation_percent", "heatAcclimationPercentage"),
            ("previous_heat_acclimation_percent", "previousHeatAcclimationPercentage"),
            ("heat_trend", "heatTrend"),
            ("heat_acclimation_date", "heatAcclimationDate"),
            ("previous_heat_acclimation_date", "previousHeatAcclimationDate"),
            ("altitude_acclimation_meters", "altitudeAcclimation"),
            ("previous_altitude_acclimation_meters", "previousAltitudeAcclimation"),
            ("altitude_trend", "altitudeTrend"),
            ("current_altitude_meters", "currentAltitude"),
        ):
            value = acc.get(in_key)
            if value is not None:
                result[out_key] = value

        heat = result.get("heat_acclimation_percent")
        prev = result.get("previous_heat_acclimation_percent")
        if isinstance(heat, (int, float)) and isinstance(prev, (int, float)):
            result["heat_acclimation_change"] = round(heat - prev, 1)

        return json.dumps(result, indent=2)

    return app
