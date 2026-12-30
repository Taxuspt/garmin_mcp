"""
Data management functions for Garmin Connect MCP Server
"""
import json
import math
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
        
        Times without an offset use GARMIN_TZ (IANA name) if set,
        otherwise UTC. Supply an offset or GARMIN_TZ for the user's local time.

        Args:
            date: Date (YYYY-MM-DD, recorded at 12:00 in GARMIN_TZ or UTC) or timestamp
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
            measured_at = resolve_local_time(date)
            send = garmin_client.add_body_composition  # waits for the login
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
                with an optional UTC offset. Without an offset, GARMIN_TZ is
                used if set, otherwise UTC. Defaults to now in that zone.
        """
        tracker = WriteTracker("set_blood_pressure", "Error setting blood pressure values")
        try:
            measured_at = resolve_local_time(timestamp)
            # garminconnect keeps the offset-aware wall time as local and
            # converts it to GMT itself.
            send = garmin_client.set_blood_pressure  # waits for the login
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
