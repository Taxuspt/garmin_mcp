"""
Data management functions for Garmin Connect MCP Server
"""
import json
import math
import sys
import datetime
from typing import Any, Dict, List, Optional, Union

from garmin_mcp.ids import validate_date
from garmin_mcp.local_time import resolve_local_time, user_timezone
from garmin_mcp.write_errors import WriteTracker

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


def _hydration_wall_time(timestamp: str, cdate: str) -> str:
    """Convert a timestamp with a UTC offset to the user's local wall time.

    Garmin stores only a local time for hydration, and garminconnect drops the
    offset without converting. A timestamp without an offset is already local.
    """
    try:
        taken_at = datetime.datetime.fromisoformat(timestamp)
    except ValueError:
        return timestamp  # garminconnect reports the bad format
    if taken_at.tzinfo is None:
        return timestamp

    local = taken_at.astimezone(user_timezone() or garmin_client.now().tzinfo)
    if local.date().isoformat() != cdate:
        raise ValueError(
            f"timestamp {timestamp} is {local.isoformat()} in the user's time "
            f"zone, which is not on cdate {cdate}: use the local date"
        )
    return local.replace(tzinfo=None).isoformat(timespec="milliseconds")


def register_tools(app):
    """Register all data management tools with the MCP server app"""
    
    @app.tool()
    async def add_body_composition(
        date: str,
        weight: float,
        percent_fat: Optional[float] = None,
        percent_hydration: Optional[float] = None,
        visceral_fat_mass: Optional[float] = None,
        bone_mass: Optional[float] = None,
        muscle_mass: Optional[float] = None,
        basal_met: Optional[float] = None,
        active_met: Optional[float] = None,
        physique_rating: Optional[int] = None,
        metabolic_age: Optional[float] = None,
        visceral_fat_rating: Optional[int] = None,
        bmi: Optional[float] = None
    ) -> str:
        """Add body composition data
        
        Dates, and times without an offset, are read in GARMIN_TZ (IANA name)
        if set, otherwise in the Garmin profile's time zone.

        Args:
            date: Date (YYYY-MM-DD, recorded at 12:00 in that zone) or timestamp
                (YYYY-MM-DDTHH:MM[:SS], optionally with a UTC offset)
            weight: Weight in kg
            percent_fat: Body fat percentage
            percent_hydration: Hydration percentage
            visceral_fat_mass: Visceral fat mass in kg (not grams)
            bone_mass: Bone mass in kg (not grams)
            muscle_mass: Muscle mass in kg (not grams)
            basal_met: Basal metabolic rate in kcal/day
            active_met: Active metabolic rate in kcal/day
            physique_rating: Physique rating
            metabolic_age: Metabolic age
            visceral_fat_rating: Visceral fat rating
            bmi: Body Mass Index
        """
        tracker = WriteTracker("add_body_composition", "Error adding body composition data")
        try:
            # garminconnect 0.3.2 writes these as FIT uint16 values scaled by
            # 100. 0xFFFF is the invalid-value sentinel, not a numeric mass.
            for field, value in {
                "weight": weight, "visceral_fat_mass": visceral_fat_mass,
                "bone_mass": bone_mass, "muscle_mass": muscle_mass,
            }.items():
                if value is not None and (
                    not math.isfinite(value) or not 0 <= value < 655.35
                ):
                    raise ValueError(
                        f"{field} must be a finite value in kg (not grams), "
                        "at least 0 and below 655.35 for FIT encoding"
                    )
            # Send an explicit UTC offset: garminconnect (>= 0.3.17) keeps an
            # aware timestamp as-is, while a naive one would be read in the
            # Garmin profile's zone and could be ambiguous across a DST change.
            send = garmin_client.add_body_composition  # waits for the login
            measured_at = resolve_local_time(date, garmin_client)
            tracker.sending()
            result = send(
                measured_at.isoformat(timespec="seconds"),
                weight=weight,
                percent_fat=percent_fat,
                percent_hydration=percent_hydration,
                visceral_fat_mass=visceral_fat_mass,
                bone_mass=bone_mass,
                muscle_mass=muscle_mass,
                basal_met=basal_met,
                active_met=active_met,
                physique_rating=physique_rating,
                metabolic_age=metabolic_age,
                visceral_fat_rating=visceral_fat_rating,
                bmi=bmi
            )
            tracker.committed()
            return json.dumps(result, indent=2)
        except Exception as e:
            return tracker.error(e)
    
    @app.tool()
    async def set_blood_pressure(
        systolic: int,
        diastolic: int,
        pulse: int,
        notes: Optional[str] = None,
        timestamp: Optional[str] = None
    ) -> str:
        """Set blood pressure values
        
        Args:
            systolic: Systolic pressure (top number)
            diastolic: Diastolic pressure (bottom number)
            pulse: Pulse rate
            notes: Optional notes
            timestamp: When the reading was taken, as YYYY-MM-DDTHH:MM[:SS]
                with an optional UTC offset. Without an offset it is read in
                GARMIN_TZ if set, otherwise in the Garmin profile's time zone.
                With one, it is converted to that zone, which sets the day the
                reading is recorded on. Defaults to now.
        """
        tracker = WriteTracker("set_blood_pressure", "Error setting blood pressure values")
        try:
            send = garmin_client.set_blood_pressure  # waits for the login
            measured_at = resolve_local_time(timestamp, garmin_client)
            # garminconnect keeps the offset-aware wall time as local and
            # converts it to GMT itself.
            tracker.sending()
            result = send(
                systolic, diastolic, pulse,
                timestamp=measured_at.isoformat(timespec="seconds"),
                notes=notes,
            )
            tracker.committed()
            return json.dumps(result, indent=2)
        except Exception as e:
            return tracker.error(e)
    
    @app.tool()
    async def delete_blood_pressure(
        date: str, version: Optional[int] = None, confirm: bool = False
    ) -> str:
        """Permanently delete one blood pressure reading.

        This cannot be undone. Call once with confirm=false (the default) to
        list the readings on the date, each with its version. Then call again
        with that version and confirm=true to delete one reading.

        Args:
            date: The reading's LOCAL calendar date (the date part of its
                measurementTimestampLocal), YYYY-MM-DD. Garmin files readings
                under their local date, not their GMT date.
            version: The reading's version, from the preview or from
                get_blood_pressure. Required with confirm=true.
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        def readings_on(day):
            data = garmin_client.get_blood_pressure(day, day) or {}
            return [
                m
                for summary in data.get("measurementSummaries") or []
                for m in summary.get("measurements") or []
            ]

        def describe(m):
            return {
                key: m.get(key)
                for key in (
                    "version", "systolic", "diastolic", "pulse", "notes",
                    "sourceType", "measurementTimestampLocal",
                    "measurementTimestampGMT",
                )
            }

        tracker = WriteTracker("delete_blood_pressure", "Error deleting blood pressure reading")
        try:
            validate_date(date, "date")
            readings = readings_on(date)
            if not confirm:
                return json.dumps({
                    "status": "needs_confirmation" if readings else "nothing_to_delete",
                    "date": date,
                    "readings": [describe(m) for m in readings],
                    "message": (
                        "Deleting a reading is permanent and cannot be undone. "
                        "Call again with the reading's version and confirm=true."
                        if readings else
                        f"No blood pressure readings are filed under {date}. "
                        "Use the reading's local date."
                    ),
                }, indent=2)

            if version is None:
                return "version is required with confirm=true: call with confirm=false to list the readings."
            target = next((m for m in readings if m.get("version") == version), None)
            if target is None:
                return json.dumps({
                    "status": "not_found",
                    "date": date,
                    "version": version,
                    "readings": [describe(m) for m in readings],
                    "message": (
                        f"No reading with version {version} is filed under {date}; "
                        "nothing was deleted. Check the version, and use the "
                        "reading's local date."
                    ),
                }, indent=2)

            send = garmin_client.delete_blood_pressure
            tracker.sending()
            send(str(version), date)
            tracker.committed()
            # Garmin answers {} even when the date doesn't match and nothing
            # is deleted, so confirm the reading is gone.
            try:
                remaining = readings_on(date)
            except Exception as e:
                print(
                    f"delete_blood_pressure: deleted version {version} on {date} "
                    f"at {datetime.datetime.now(datetime.timezone.utc).isoformat()}, "
                    f"unverified: {e}",
                    file=sys.stderr,
                )
                return json.dumps({
                    "status": "deleted_unverified",
                    "date": date,
                    "reading": describe(target),
                    "message": (
                        "Garmin accepted the deletion, but re-reading the day to "
                        f"confirm it failed: {e}. Call again with confirm=false "
                        "to check that the reading is gone."
                    ),
                }, indent=2)
            if any(m.get("version") == version for m in remaining):
                return json.dumps({
                    "status": "not_deleted",
                    "date": date,
                    "reading": describe(target),
                    "message": "Garmin accepted the request but the reading is still there.",
                }, indent=2)
            print(
                f"delete_blood_pressure: deleted version {version} on {date} "
                f"at {datetime.datetime.now(datetime.timezone.utc).isoformat()}",
                file=sys.stderr,
            )
            return json.dumps({
                "status": "deleted",
                "date": date,
                "reading": describe(target),
                "message": "Blood pressure reading permanently deleted.",
            }, indent=2)
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def add_hydration_data(
        value_in_ml: int,
        cdate: str,
        timestamp: str
    ) -> str:
        """Add hydration data
        
        Args:
            value_in_ml: Amount of liquid in milliliters
            cdate: The user's local date, in YYYY-MM-DD format
            timestamp: Timestamp in YYYY-MM-DDThh:mm:ss.sss format, with an
                optional UTC offset. Without an offset it is the user's local
                time. With one, it is converted to GARMIN_TZ if set, otherwise
                to the Garmin profile's time zone.
        """
        tracker = WriteTracker("add_hydration_data", "Error adding hydration data")
        try:
            validate_date(cdate, "cdate")
            send = garmin_client.add_hydration_data  # waits for the login
            timestamp = _hydration_wall_time(timestamp, cdate)
            tracker.sending()
            result = send(
                value_in_ml=value_in_ml,
                cdate=cdate,
                timestamp=timestamp
            )
            tracker.committed()
            return json.dumps(result, indent=2)
        except Exception as e:
            return tracker.error(e)

    return app
