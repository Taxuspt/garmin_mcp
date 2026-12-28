"""
User Profile functions for Garmin Connect MCP Server
"""
import json
import datetime
import re
from typing import Any, Dict, List, Optional, Union

from .write_errors import WriteTracker

# The garmin_client will be set by the main file
garmin_client = None

_HEART_RATE_ZONES_URL = "/biometric-service/heartRateZones"
_HEART_RATE_ZONE_METHODS = {
    "HR_MAX": "HR_MAX",
    "MAX_HR": "HR_MAX",
    "MAXHR": "HR_MAX",
    "%MAX_HR": "HR_MAX",
    "HR_RESERVE": "HR_RESERVE",
    "HRR": "HR_RESERVE",
    "KARVONEN": "HR_RESERVE",
    "%HRR": "HR_RESERVE",
    "LACTATE_THRESHOLD": "LACTATE_THRESHOLD",
    "LTHR": "LACTATE_THRESHOLD",
    "%LTHR": "LACTATE_THRESHOLD",
    # Garmin does not persist a distinct custom-method value. The setter uses
    # this local sentinel, sends HR_MAX, and relies on the explicit BPM floors.
    "CUSTOM": "CUSTOM_BPM",
    "CUSTOM_BPM": "CUSTOM_BPM",
    "BPM": "CUSTOM_BPM",
}


def _normalize_hr_zone_sport(sport: str) -> str:
    """Convert a caller-friendly sport name to Garmin's uppercase sport key."""
    normalized = sport.strip().upper().replace("-", "_").replace(" ", "_")
    if normalized == "GENERIC":
        normalized = "DEFAULT"
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", normalized):
        raise ValueError("sport must be a non-empty Garmin sport key such as DEFAULT, RUNNING, or CYCLING")
    return normalized


def _normalize_hr_zone_method(method: str) -> str:
    """Convert supported calculation-method aliases to Garmin's API value."""
    normalized = method.strip().upper().replace("-", "_").replace(" ", "_")
    try:
        return _HEART_RATE_ZONE_METHODS[normalized]
    except KeyError as exc:
        raise ValueError(
            "calculation_method must be one of max_hr, hrr/karvonen, lthr, or custom_bpm"
        ) from exc


def _validate_heart_rate_zone_config(config: Dict[str, Any]) -> None:
    """Validate the merged configuration before sending an account-level write."""
    numeric_fields = {
        "maxHeartRateUsed": "max_hr",
        "restingHeartRateUsed": "resting_hr",
        "lactateThresholdHeartRateUsed": "lactate_threshold_hr",
    }
    for api_name, public_name in numeric_fields.items():
        value = config.get(api_name)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 < value <= 300
        ):
            raise ValueError(f"{public_name} must be an integer BPM value from 1 to 300")

    max_hr = config.get("maxHeartRateUsed")
    if (
        not isinstance(max_hr, int)
        or isinstance(max_hr, bool)
        or not 0 < max_hr <= 300
    ):
        raise ValueError("the current or supplied max_hr must be an integer BPM value from 1 to 300")

    resting_hr = config.get("restingHeartRateUsed")
    if resting_hr is not None and resting_hr >= max_hr:
        raise ValueError("resting_hr must be lower than max_hr")

    lactate_threshold_hr = config.get("lactateThresholdHeartRateUsed")
    if lactate_threshold_hr is not None and lactate_threshold_hr > max_hr:
        raise ValueError("lactate_threshold_hr must not exceed max_hr")

    boundaries = [config.get(f"zone{zone}Floor") for zone in range(1, 6)]
    if any(
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 < value <= 300
        for value in boundaries
    ):
        raise ValueError("all five zone boundaries must be integer BPM values from 1 to 300")
    if any(lower >= upper for lower, upper in zip(boundaries, boundaries[1:])):
        raise ValueError("zone boundaries must be strictly monotonically increasing")
    if boundaries[-1] > max_hr:
        raise ValueError("zone boundaries must not exceed max_hr")


def _get_heart_rate_zone_configs() -> List[Dict[str, Any]]:
    """Read the saved per-sport zone configuration from Garmin Connect."""
    zones = garmin_client.connectapi(_HEART_RATE_ZONES_URL)
    if not isinstance(zones, list):
        raise ValueError("Garmin returned an unexpected heart-rate-zone response")
    return zones


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


def register_tools(app):
    """Register all user profile tools with the MCP server app"""

    @app.tool()
    async def get_server_version() -> str:
        """Report which build of this MCP server is running.

        Returns the package version, the git commit SHA (from the container's
        GARMIN_MCP_GIT_SHA build argument, or the source checkout), and the
        garminconnect, mcp and Python versions. Local only: never calls Garmin.
        """
        from garmin_mcp.version_info import server_version
        return json.dumps(server_version(), indent=2)

    @app.tool()
    async def get_full_name() -> str:
        """Get user's full name from profile"""
        try:
            full_name = garmin_client.get_full_name()
            return json.dumps({"full_name": full_name}, indent=2)
        except Exception as e:
            return f"Error retrieving user's full name: {str(e)}"

    @app.tool()
    async def get_unit_system() -> str:
        """Get user's preferred unit system from profile"""
        try:
            unit_system = garmin_client.get_unit_system()
            return json.dumps({"unit_system": unit_system}, indent=2)
        except Exception as e:
            return f"Error retrieving unit system: {str(e)}"
    
    @app.tool()
    async def get_user_profile() -> str:
        """Get user profile information"""
        try:
            profile = garmin_client.get_user_profile()
            if not profile:
                return "No user profile information found."
            return json.dumps(profile, indent=2)
        except Exception as e:
            return f"Error retrieving user profile: {str(e)}"

    @app.tool()
    async def get_userprofile_settings() -> str:
        """Get user profile settings"""
        try:
            settings = garmin_client.get_userprofile_settings()
            if not settings:
                return "No user profile settings found."
            return json.dumps(settings, indent=2)
        except Exception as e:
            return f"Error retrieving user profile settings: {str(e)}"

    @app.tool()
    async def get_heart_rate_zones(sport: Optional[str] = None) -> str:
        """Get the user's saved heart-rate training-zone configuration.

        Garmin stores a generic DEFAULT profile plus optional sport-specific
        overrides such as RUNNING and CYCLING. With no sport, this returns every
        saved profile; pass a sport key to return just that profile.

        Args:
            sport: Optional Garmin sport key (for example default, running, or
                   cycling). "generic" is accepted as an alias for DEFAULT.
        """
        try:
            zones = _get_heart_rate_zone_configs()
            if sport is None:
                if not zones:
                    return "No configured heart-rate zones found."
                return json.dumps(zones, indent=2)

            sport_key = _normalize_hr_zone_sport(sport)
            configured = next((zone for zone in zones if zone.get("sport") == sport_key), None)
            if configured is None:
                return f"No configured heart-rate zones found for sport {sport_key}."
            return json.dumps(configured, indent=2)
        except Exception as e:
            return f"Error retrieving heart-rate zones: {str(e)}"

    @app.tool()
    async def set_heart_rate_zones(
        sport: str,
        max_hr: Optional[int] = None,
        resting_hr: Optional[int] = None,
        lactate_threshold_hr: Optional[int] = None,
        calculation_method: Optional[str] = None,
        zone_boundaries: Optional[List[int]] = None,
    ) -> str:
        """Set an account-level heart-rate training-zone configuration for one sport.

        WARNING: This mutates the user's Garmin Connect account configuration.
        Garmin stores zones per sport, so DEFAULT (the generic fallback),
        RUNNING, CYCLING, and other sport profiles are independent. Only the
        requested sport is written; omitted values are read from that sport's
        current configuration and preserved.

        This change affects future activity recording and zone-based training.
        It does NOT retroactively re-slice already-recorded activities: their
        heart-rate zone boundaries were baked in when those activities were
        recorded.

        The calculation method may be max_hr (% maximum heart rate), hrr or
        karvonen (% heart-rate reserve), lthr (% lactate-threshold heart rate),
        or custom_bpm. Manual zone_boundaries are only accepted with the
        custom_bpm method. Garmin's API does not persist a separate CUSTOM enum:
        direct-BPM zones are sent and read back with trainingMethod=HR_MAX while
        the explicit zone floors remain authoritative.
        Changing the method or reference heart rates preserves the existing
        zone floors; this tool does not calculate new percentage-based floors.

        The tool performs a read-modify-write and then re-fetches the requested
        sport. Its result is the configuration Garmin actually saved, not the
        request payload. If verification fails after Garmin accepts the write,
        it reports success with write_committed=true, a confirmation_error, and
        the submitted_configuration. Re-read the profile before another update.

        Args:
            sport: Garmin sport key, e.g. default/generic, running, or cycling.
            max_hr: Maximum heart rate in BPM.
            resting_hr: Resting heart rate in BPM. Supplying it disables Garmin's
                        resting-HR auto-update for this zone profile.
            lactate_threshold_hr: Lactate-threshold heart rate (LTHR) in BPM.
            calculation_method: max_hr, hrr/karvonen, lthr, or custom_bpm.
            zone_boundaries: Five strictly increasing BPM floors [Z1, Z2, Z3,
                             Z4, Z5]. Every floor must be at most max_hr.
        """
        supplied = (
            max_hr,
            resting_hr,
            lactate_threshold_hr,
            calculation_method,
            zone_boundaries,
        )
        if all(value is None for value in supplied):
            return (
                "No fields to update — supply at least one of max_hr, resting_hr, "
                "lactate_threshold_hr, calculation_method, or zone_boundaries."
            )

        tracker = WriteTracker("set_heart_rate_zones", "Error updating heart-rate zones")
        try:
            sport_key = _normalize_hr_zone_sport(sport)
            zones = _get_heart_rate_zone_configs()
            current = next((zone for zone in zones if zone.get("sport") == sport_key), None)

            if current is None:
                default = next((zone for zone in zones if zone.get("sport") == "DEFAULT"), None)
                if default is None:
                    return (
                        f"Could not read current heart-rate zones for {sport_key}, and no "
                        "DEFAULT profile is available to inherit — cannot apply update."
                    )
                current = dict(default)
                current["sport"] = sport_key
            else:
                current = dict(current)

            if max_hr is not None:
                current["maxHeartRateUsed"] = max_hr
            if resting_hr is not None:
                current["restingHeartRateUsed"] = resting_hr
                current["restingHrAutoUpdateUsed"] = False
            if lactate_threshold_hr is not None:
                current["lactateThresholdHeartRateUsed"] = lactate_threshold_hr
            normalized_method = None
            if calculation_method is not None:
                normalized_method = _normalize_hr_zone_method(calculation_method)
                current["trainingMethod"] = (
                    "HR_MAX" if normalized_method == "CUSTOM_BPM" else normalized_method
                )
            if zone_boundaries is not None:
                if len(zone_boundaries) != 5:
                    raise ValueError("zone_boundaries must contain exactly five BPM floors")
                for zone, floor in enumerate(zone_boundaries, start=1):
                    current[f"zone{zone}Floor"] = floor

            if zone_boundaries is not None and normalized_method != "CUSTOM_BPM":
                raise ValueError(
                    "manual zone_boundaries require calculation_method='custom_bpm'"
                )
            if normalized_method == "CUSTOM_BPM" and zone_boundaries is None:
                raise ValueError(
                    "calculation_method='custom_bpm' requires all five zone_boundaries"
                )

            current["changeState"] = "CHANGED"
            _validate_heart_rate_zone_config(current)

            # Garmin's endpoint accepts an array of changed sport profiles and
            # responds with 204 No Content. Track acceptance before attempting
            # the separate read-back of the saved configuration.
            tracker.sending()
            garmin_client.client.request(
                "PUT",
                "connectapi",
                _HEART_RATE_ZONES_URL,
                json=[current],
                api=True,
            )
            tracker.committed()

            try:
                confirmed_zones = _get_heart_rate_zone_configs()
                confirmed = next(
                    (zone for zone in confirmed_zones if zone.get("sport") == sport_key),
                    None,
                )
                if confirmed is None:
                    raise ValueError(f"No {sport_key} heart-rate zone profile was present on read-back")
            except Exception as e:
                return json.dumps({
                    "status": "success",
                    "write_committed": True,
                    "message": "Garmin accepted the update, but the saved profile could not be confirmed. Re-read the profile before another update.",
                    "confirmation_error": str(e),
                    "submitted_configuration": current,
                }, indent=2)
            return json.dumps(confirmed, indent=2)
        except ValueError as e:
            if tracker.sent:
                return tracker.error(e)
            return f"Invalid heart-rate zone settings: {str(e)}"
        except Exception as e:
            return tracker.error(e)

    return app
