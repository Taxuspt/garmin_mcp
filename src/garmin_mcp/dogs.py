"""
Dog tools for Garmin Connect MCP Server.

Garmin Connect lets a user keep dog profiles (Settings -> Dogs) and record
which dogs joined an activity. These tools wrap the DogsMixin added in
python-garminconnect 0.3.21 and the activity list's dog filter.

Only reads and tagging activities with dogs are exposed. Creating, editing,
retiring or deleting dog profiles is left to the Garmin Connect app.
"""
import json
from typing import Any, Dict, List, Optional, Union

garmin_client = None

# Presigned photo links expire after about a day and carry a signature in the
# query string; there is no reason to hand them to an LLM.
_DROPPED_DOG_FIELDS = {"profileImageUrl", "profileImageUrlLarge", "profileImageUrlMedium", "profileImageUrlSmall"}


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


def _curate_dog(dog: Dict[str, Any]) -> Dict[str, Any]:
    curated = {k: v for k, v in dog.items() if k not in _DROPPED_DOG_FIELDS}
    weight = dog.get("weight")
    if isinstance(weight, (int, float)):
        curated["weight_kg"] = round(weight / 1000, 1)
    return curated


def _dog_ids() -> List[int]:
    return [
        int(dog["id"])
        for dog in garmin_client.get_dogs() or []
        if isinstance(dog, dict) and dog.get("id") is not None
    ]


def register_tools(app):
    """Register dog tools with the MCP server app"""

    @app.tool()
    async def get_dogs(status: Optional[str] = None) -> str:
        """List the dog profiles on the account.

        Returns each dog's id (used by get_dog_activities, get_dog_stats and
        set_activity_dogs), name, breed, gender, birthdate, weight and status.
        Garmin stores weight in grams; weight_kg is added for convenience.

        Args:
            status: "active" or "retired"; omit for all dogs
        """
        try:
            dogs = garmin_client.get_dogs(status)
            if not dogs:
                return "No dogs found"
            curated = [_curate_dog(d) for d in dogs if isinstance(d, dict)]
            return json.dumps({"count": len(curated), "dogs": curated}, indent=2)
        except ValueError as e:
            return f"Invalid input: {str(e)}"
        except Exception as e:
            return f"Error retrieving dogs: {str(e)}"

    @app.tool()
    async def get_dog_stats(
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        dog_ids: Optional[List[int]] = None,
    ) -> str:
        """Get statistics of activities done with dogs.

        Without dates, returns lifetime totals (activity count, distance in
        meters, duration in seconds). With start_date and end_date, returns
        per-day stats for the given dogs, or all dogs when dog_ids is omitted.

        Args:
            start_date: Start date in YYYY-MM-DD format (with end_date)
            end_date: End date in YYYY-MM-DD format (with start_date)
            dog_ids: Dog ids from get_dogs; defaults to all dogs
        """
        try:
            if start_date is None and end_date is None:
                data = garmin_client.get_dog_lifetime_stats()
                if not data:
                    return "No dog activity stats found"
                return json.dumps(data, indent=2)
            if not start_date or not end_date:
                return "Give both start_date and end_date, or neither for lifetime totals"
            ids = list(dog_ids) if dog_ids else _dog_ids()
            if not ids:
                return "No dogs found"
            data = garmin_client.get_dog_stats(ids, start_date, end_date)
            if not data:
                return f"No dog activity stats found between {start_date} and {end_date}"
            return json.dumps(data, indent=2)
        except ValueError as e:
            return f"Invalid input: {str(e)}"
        except Exception as e:
            return f"Error retrieving dog stats: {str(e)}"

    @app.tool()
    async def get_dog_activities(
        dog_id: Optional[int] = None, start: int = 0, limit: int = 20
    ) -> str:
        """List activities recorded with a dog, newest first.

        Garmin's activity search is updated asynchronously: an activity tagged
        with set_activity_dogs can take a few seconds to appear here.

        Args:
            dog_id: Only activities with this dog (id from get_dogs); omit for any dog
            start: Starting index for pagination (default 0)
            limit: Maximum number of activities (default 20, max 100)
        """
        try:
            limit = max(1, min(int(limit), 100))
            params: Dict[str, Any] = {"hasDog": "true", "start": max(0, int(start)), "limit": limit}
            if dog_id is not None:
                params["dogProfileId"] = int(dog_id)
            items = garmin_client.connectapi(garmin_client.garmin_connect_activities, params=params)
            if not items:
                return "No activities with dogs found"
            activities = []
            for a in items:
                if not isinstance(a, dict):
                    continue
                type_info = a.get("activityType") or {}
                activity = {
                    "id": a.get("activityId"),
                    "name": a.get("activityName"),
                    "type": type_info.get("typeKey"),
                    "start_time": a.get("startTimeLocal"),
                    "distance_meters": a.get("distance"),
                    "duration_seconds": a.get("duration"),
                    "avg_hr_bpm": a.get("averageHR"),
                }
                activities.append({k: v for k, v in activity.items() if v is not None})
            return json.dumps(
                {"count": len(activities), "start": params["start"], "activities": activities},
                indent=2,
            )
        except Exception as e:
            return f"Error retrieving dog activities: {str(e)}"

    @app.tool()
    async def set_activity_dogs(
        activity_id: Union[int, str], dog_ids: List[int]
    ) -> str:
        """Set which dogs joined an activity.

        Replaces the activity's whole dog list; pass [] to remove all dogs.
        Only the dog fields are sent, the rest of the activity is unchanged.
        To add one dog while keeping others, read the current list with
        get_dog_activities or get_activity first.

        Args:
            activity_id: ID of the activity
            dog_ids: Dog ids from get_dogs; [] removes all dogs
        """
        try:
            ids = list(dict.fromkeys(int(i) for i in dog_ids))
            if ids:
                known = set(_dog_ids())
                unknown = [i for i in ids if i not in known]
                if unknown:
                    return (
                        f"Unknown dog id(s): {unknown}. "
                        f"Dogs on this account: {sorted(known)}"
                    )
            garmin_client.set_activity_dogs(activity_id, ids)
            return json.dumps(
                {
                    "success": True,
                    "activity_id": str(activity_id),
                    "dog_ids": ids,
                    "message": "Dogs updated" if ids else "Dogs removed from activity",
                },
                indent=2,
            )
        except ValueError as e:
            return f"Invalid input: {str(e)}"
        except Exception as e:
            return f"Error updating activity dogs: {str(e)}"

    return app
