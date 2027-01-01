"""
Course management functions for Garmin Connect MCP Server.

Adds support for uploading GPX files as Garmin Connect Courses, listing courses,
getting detailed course waypoints/metadata, downloading course GPX files, and deleting courses.
"""

import base64
import binascii
import datetime
from decimal import Decimal
import io
import json
import math
import os
import pathlib
import sys
from typing import Any, Dict, Optional
from xml.sax.saxutils import escape

from garmin_mcp.activity_analysis import _resolve_download_dir

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


def _gpx_decimal(value: Any) -> str:
    """GPX uses xsd:decimal; expand exponent notation without rounding."""
    return format(Decimal(str(value)), "f")


def _first_present(data: Dict[str, Any], primary: str, fallback: str) -> Any:
    """Use the primary API field when present, including an explicit zero."""
    value = data.get(primary)
    return data.get(fallback) if value is None else value


_EARTH_RADIUS_M = 6371000.0

# Upper bound for an inline (base64) GPX upload.
_MAX_GPX_BYTES = 10 * 1024 * 1024


def _course_activity(course: Dict[str, Any]) -> Optional[str]:
    """The course's activity type key.

    The course list has an activityType object; a single course has only
    activityTypePk.
    """
    activity_type = course.get("activityType")
    if isinstance(activity_type, dict) and activity_type.get("typeKey"):
        return activity_type["typeKey"]
    return _ACTIVITY_TYPE_NAMES.get(course.get("activityTypePk"))


def _course_point_type(point: Dict[str, Any]) -> Optional[str]:
    """The course point's type; Garmin returns it as coursePointType."""
    return point.get("coursePointType") or point.get("pointType")


def _haversine(p1: Dict[str, float], p2: Dict[str, float]) -> float:
    lat1, lon1 = math.radians(p1["latitude"]), math.radians(p1["longitude"])
    lat2, lon2 = math.radians(p2["latitude"]), math.radians(p2["longitude"])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _initial_bearing(p1: Dict[str, float], p2: Dict[str, float]) -> float:
    lat1, lat2 = math.radians(p1["latitude"]), math.radians(p2["latitude"])
    dlon = math.radians(p2["longitude"] - p1["longitude"])
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    initial_bearing = math.atan2(x, y)
    initial_bearing = math.degrees(initial_bearing)
    return (initial_bearing + 360) % 360


# Garmin Connect activity typeIds (see get_activity_types) for the course
# types the Course Creator offers.  Courses have no walking or generic cycling
# type: the apps show those as "Other", so walking is saved as hiking and
# cycling as road_biking, the Creator's choices for them.
_ACTIVITY_TYPE_IDS = {
    "running": 1,
    "cycling": 10,  # road_biking
    "hiking": 3,
    "walking": 3,  # hiking
    "trail_running": 6,
    "obstacle_run": 154,
    "mountain_biking": 5,
    "road_biking": 10,
    "gravel_cycling": 143,
    "other": 4,
}


# The same typeIds by name, for reading courses. Ones saved with the walking
# and generic cycling types exist too, although new ones are not.
_ACTIVITY_TYPE_NAMES = {
    1: "running",
    2: "cycling",
    3: "hiking",
    4: "other",
    5: "mountain_biking",
    6: "trail_running",
    9: "walking",
    10: "road_biking",
    143: "gravel_cycling",
    154: "obstacle_run",
}


# Garmin Connect course visibility values (course-service `rulePK`) that
# set_course_privacy may write. rulePK 4 ("group") is deliberately not
# settable: a course's userGroupPk may be null, and what Garmin does with
# group visibility in that case is untested. It stays in the names map so a
# course that is already group-visible is reported accurately.
_COURSE_PRIVACY_RULES = {
    "public": 1,
    "private": 2,
}
_COURSE_PRIVACY_NAMES = {1: "public", 2: "private", 4: "group"}


def _build_course_payload(
    parsed_skeleton: Dict[str, Any],
    course_name: str,
    activity_type_id: int,
    description: Optional[str] = None,
) -> Dict[str, Any]:
    geo_points = parsed_skeleton.get("geoPoints", [])
    if not geo_points:
        raise ValueError("GPX parsed skeleton contains no geoPoints")

    total_distance = 0.0
    for i in range(1, len(geo_points)):
        total_distance += _haversine(geo_points[i - 1], geo_points[i])

    for p in geo_points:
        if p.get("elevation") is None:
            p["elevation"] = 0.0

    lats = [p["latitude"] for p in geo_points]
    lons = [p["longitude"] for p in geo_points]

    bbox = {
        "center": {
            "latitude": (min(lats) + max(lats)) / 2,
            "longitude": (min(lons) + max(lons)) / 2,
        },
        "lowerLeft": {"latitude": min(lats), "longitude": min(lons)},
        "upperRight": {"latitude": max(lats), "longitude": max(lons)},
        "lowerLeftLatIsSet": True,
        "lowerLeftLongIsSet": True,
        "upperRightLatIsSet": True,
        "upperRightLongIsSet": True,
    }

    start_point = {
        "latitude": geo_points[0]["latitude"],
        "longitude": geo_points[0]["longitude"],
        "elevation": geo_points[0].get("elevation") or 0.0,
        "distance": None,
        "timestamp": None,
    }

    bearing = _initial_bearing(geo_points[0], geo_points[-1])

    return {
        "courseName": course_name,
        "description": description,
        "openStreetMap": False,
        "matchedToSegments": False,
        "userProfilePk": None,
        "userGroupPk": None,
        "rulePK": 2,  # private
        "geoRoutePk": None,
        "sourceTypeId": 3,  # GPX
        "sourcePk": None,
        "distanceMeter": total_distance,
        "elevationGainMeter": 0.0,
        "elevationLossMeter": 0.0,
        "startPoint": start_point,
        "coursePoints": [],
        "boundingBox": bbox,
        "hasShareableEvent": False,
        "hasTurnDetectionDisabled": False,
        "activityTypePk": activity_type_id,
        "virtualPartnerId": None,
        "includeLaps": False,
        "elapsedSeconds": None,
        "startBearing": bearing,
        "endBearing": None,
        "geoPoints": geo_points,
    }


def _resolve_gpx_output_path(course_id: int, output_path: Optional[str] = None) -> str:
    """Resolve the destination file path for downloading a course GPX.

    A directory output_path gets {course_id}.gpx; a file output_path must end
    in .gpx so the tool cannot overwrite arbitrary files. Without output_path,
    use the same directory as download_activity_file (GARMIN_FIT_DOWNLOAD_DIR,
    then the one saved by set_fit_download_dir), falling back to ./courses.
    """
    if output_path:
        p = os.path.abspath(os.path.expanduser(output_path))
        if os.path.isdir(p) or output_path.endswith("/") or output_path.endswith("\\"):
            return os.path.join(p, f"{course_id}.gpx")
        if not p.lower().endswith(".gpx"):
            raise ValueError(
                f"output_path must be a directory or a .gpx file, got: {output_path}"
            )
        return p

    base_dir = _resolve_download_dir(None) or os.path.abspath("./courses")
    return os.path.join(base_dir, f"{course_id}.gpx")


def _course_preview(client: Any, course_id: int) -> Dict[str, Any]:
    """Build a compact preview of a course before deleting it."""
    preview: Dict[str, Any] = {"course_id": course_id}

    course = None
    try:
        course = client.client.connectapi(f"/course-service/course/{course_id}")
    except Exception:
        course = None

    if not (isinstance(course, dict) and course):
        # Fall back to the course list if the details call fails.
        try:
            items = client.client.connectapi("/course-service/course")
        except Exception:
            items = None
        if not isinstance(items, list):
            return preview
        course = next(
            (
                item
                for item in items
                if isinstance(item, dict) and str(item.get("courseId")) == str(course_id)
            ),
            None,
        )
        if course is None:
            return preview

    preview.update(
        {
            "name": course.get("courseName"),
            "activity": _course_activity(course),
            "distance_m": course.get("distanceInMeters") or course.get("distanceMeter"),
            "created": course.get("createdDateFormatted"),
        }
    )
    return {key: value for key, value in preview.items() if value is not None}


def register_tools(app):
    """Register course management tools"""

    @app.tool()
    async def get_courses() -> str:
        """List all courses saved on Garmin Connect.

        Returns a curated list of courses with id, name, distance, activity type
        and creation date.
        """
        try:
            data = garmin_client.client.connectapi("/course-service/course")

            if not isinstance(data, list):
                return json.dumps(data, indent=2)

            curated = [
                {
                    "course_id": c.get("courseId"),
                    "name": c.get("courseName"),
                    "distance_m": c.get("distanceInMeters"),
                    "elevation_gain_m": c.get("elevationGainInMeters"),
                    "elevation_loss_m": c.get("elevationLossInMeters"),
                    "activity": (c.get("activityType") or {}).get("typeKey"),
                    "has_pace_band": c.get("hasPaceBand"),
                    "created": c.get("createdDateFormatted"),
                }
                for c in data
            ]
            return json.dumps({"count": len(curated), "courses": curated}, indent=2)
        except Exception as e:
            return f"Error listing courses: {str(e)}"

    @app.tool()
    async def get_course_details(course_id: int) -> str:
        """Get full details of a Garmin Connect course by ID.

        Returns course metadata, elevation gain/loss, total distance,
        and all custom course waypoints (shops, water, food, campgrounds, hazards).

        Args:
            course_id: ID of the course (from get_courses).
        """
        try:
            data = garmin_client.client.connectapi(f"/course-service/course/{course_id}")
            if not isinstance(data, dict):
                return json.dumps(data, indent=2)

            course_points = [
                {
                    "name": cp.get("name"),
                    "type": _course_point_type(cp),
                    "lat": cp.get("lat"),
                    "lon": cp.get("lon"),
                    "distance_m": cp.get("distance"),
                }
                for cp in (data.get("coursePoints") or [])
            ]
            geo_points = data.get("geoPoints") or []

            result = {
                "course_id": data.get("courseId"),
                "name": data.get("courseName"),
                "distance_m": _first_present(data, "distanceInMeters", "distanceMeter"),
                "elevation_gain_m": _first_present(
                    data, "elevationGainInMeters", "elevationGainMeter"
                ),
                "elevation_loss_m": _first_present(
                    data, "elevationLossInMeters", "elevationLossMeter"
                ),
                "activity": _course_activity(data),
                "waypoints_count": len(course_points),
                "waypoints": course_points,
                "geo_points_count": len(geo_points),
                "url": f"https://connect.{garmin_client.client.domain}/modern/course/{course_id}",
            }
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error fetching course details: {str(e)}"

    @app.tool()
    async def download_course_gpx(
        course_id: int,
        output_path: Optional[str] = None,
    ) -> str:
        """Download a Garmin Connect course as a GPX file.

        The GPX is rebuilt from the course's track points (lat/lon/elevation)
        and course points (as waypoints); it is not the originally uploaded file.

        Args:
            course_id: ID of the course to download.
            output_path: Optional destination directory (saved as {course_id}.gpx)
                or file path ending in .gpx; any other file path is rejected.
                Defaults to the download_activity_file directory
                (GARMIN_FIT_DOWNLOAD_DIR, then set_fit_download_dir), else
                ./courses/{course_id}.gpx.
        """
        try:
            target_path = _resolve_gpx_output_path(course_id, output_path)

            data = garmin_client.client.connectapi(f"/course-service/course/{course_id}")
            if not isinstance(data, dict) or not data.get("geoPoints"):
                return f"Error: course {course_id} not found or missing geoPoints."

            os.makedirs(os.path.dirname(target_path), exist_ok=True)

            name = data.get("courseName") or f"Garmin Course {course_id}"
            geo_points = data.get("geoPoints") or []
            course_points = data.get("coursePoints") or []

            lines = [
                "<?xml version='1.0' encoding='UTF-8'?>",
                "<gpx version='1.1' creator='GarminConnectMCP' xmlns='http://www.topografix.com/GPX/1/1'>",
                "  <metadata>",
                f"    <name>{escape(name)}</name>",
                "  </metadata>",
            ]
            for cp in course_points:
                lat, lon = cp.get("lat"), cp.get("lon")
                if lat is not None and lon is not None:
                    cp_type = _course_point_type(cp)
                    cp_name = cp.get("name") or cp_type or "Waypoint"
                    lines.append(f"  <wpt lat='{_gpx_decimal(lat)}' lon='{_gpx_decimal(lon)}'>")
                    lines.append(f"    <name>{escape(cp_name)}</name>")
                    lines.append(f"    <type>{escape(cp_type or 'GENERIC')}</type>")
                    lines.append("  </wpt>")

            lines.append("  <trk>")
            lines.append(f"    <name>{escape(name)}</name>")
            lines.append("    <trkseg>")
            for p in geo_points:
                lat = p.get("latitude")
                lon = p.get("longitude")
                ele = p.get("elevation")
                if lat is not None and lon is not None:
                    ele_tag = f"<ele>{_gpx_decimal(ele)}</ele>" if ele is not None else ""
                    lines.append(f"      <trkpt lat='{_gpx_decimal(lat)}' lon='{_gpx_decimal(lon)}'>{ele_tag}</trkpt>")
            lines.append("    </trkseg>")
            lines.append("  </trk>")
            lines.append("</gpx>")

            with open(target_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))

            return json.dumps(
                {
                    "status": "success",
                    "course_id": course_id,
                    "name": name,
                    "gpx_path": target_path,
                    "waypoints_count": len(course_points),
                    "track_points_count": len(geo_points),
                },
                indent=2,
            )
        except Exception as e:
            return f"Error downloading course GPX: {str(e)}"

    @app.tool()
    async def upload_course(
        gpx_path: Optional[str] = None,
        course_name: Optional[str] = None,
        activity_type: str = "running",
        description: Optional[str] = None,
        gpx_base64: Optional[str] = None,
    ) -> str:
        """Upload a GPX file as a Garmin Connect Course.

        The course can then be loaded onto the watch (sync or "Send to Device")
        and used as a navigation course or to build a PacePro strategy.

        Pass exactly one of gpx_path or gpx_base64.

        Args:
            gpx_path: Absolute path to the .gpx file on disk.
            course_name: Override the course name. Defaults to the name parsed
                from the GPX file. Max 128 characters; Garmin rejects longer.
            activity_type: One of running, trail_running, obstacle_run, hiking,
                road_biking, gravel_cycling, mountain_biking or other, the
                Course Creator's types. walking is saved as hiking and cycling
                as road_biking, since courses have neither. Defaults to running.
            description: Optional description shown on the course detail page.
                Max 512 characters; Garmin rejects longer.
            gpx_base64: The GPX file's contents, base64-encoded, for clients
                that cannot place a file on the server's disk.
        """
        try:
            if (gpx_path is None) == (gpx_base64 is None):
                return "Error: pass exactly one of gpx_path or gpx_base64."

            if gpx_base64 is not None:
                try:
                    gpx_bytes = base64.b64decode(gpx_base64, validate=True)
                except (binascii.Error, ValueError):
                    return "Error: gpx_base64 is not valid base64."
                if len(gpx_bytes) > _MAX_GPX_BYTES:
                    return f"Error: GPX is over {_MAX_GPX_BYTES // (1024 * 1024)} MB."
                if b"<gpx" not in gpx_bytes[:4096]:
                    return "Error: gpx_base64 does not decode to a GPX document."
                file_name = "course.gpx"
            else:
                _p = pathlib.Path(gpx_path)
                if _p.suffix.lower() != ".gpx":
                    return f"Error: only .gpx files are allowed, got: {_p.suffix or '(no extension)'}"
                gpx_path = str(_p.resolve())
                if not os.path.isfile(gpx_path):
                    return f"Error: GPX file not found: {gpx_path}"
                file_name = os.path.basename(gpx_path)

            activity_type_id = _ACTIVITY_TYPE_IDS.get(activity_type.lower())
            if activity_type_id is None:
                return (
                    f"Error: unknown activity_type '{activity_type}'. "
                    f"Supported: {', '.join(sorted(_ACTIVITY_TYPE_IDS))}."
                )

            if gpx_path is not None:
                with open(gpx_path, "rb") as f:
                    gpx_bytes = f.read()

            # Step 1: parse the GPX server-side
            parsed = garmin_client.client.post(
                "connectapi",
                "/course-service/course/import",
                files={
                    "file": (
                        file_name,
                        io.BytesIO(gpx_bytes),
                        "application/gpx+xml",
                    )
                },
                api=True,
            )

            effective_name = (
                course_name
                or parsed.get("courseName")
                or os.path.splitext(file_name)[0]
            )

            # Step 2: build the create payload and save
            payload = _build_course_payload(
                parsed,
                course_name=effective_name,
                activity_type_id=activity_type_id,
                description=description,
            )

            saved = garmin_client.client.post(
                "connectapi", "/course-service/course", json=payload, api=True,
            )
            return json.dumps(
                {
                    "status": "success",
                    "course_id": saved.get("courseId"),
                    "name": saved.get("courseName"),
                    "distance_m": saved.get("distanceMeter"),
                    "elevation_gain_m": saved.get("elevationGainMeter"),
                    "elevation_loss_m": saved.get("elevationLossMeter"),
                    "activity_type_id": saved.get("activityTypePk"),
                    "url": f"https://connect.{garmin_client.client.domain}/modern/course/{saved.get('courseId')}",
                },
                indent=2,
            )

        except Exception as e:
            return f"Error uploading course: {str(e)}"

    @app.tool()
    async def delete_course(course_id: int, confirm: bool = False) -> str:
        """Delete a course from Garmin Connect.

        This cannot be undone. Call once with confirm=false (the default) to
        preview the course, then call again with confirm=true to delete it.

        Args:
            course_id: ID of the course to delete (get IDs from get_courses).
            confirm: Must be true to actually delete. Default false returns a preview.
        """
        try:
            preview = _course_preview(garmin_client, course_id)
            if not confirm:
                return json.dumps(
                    {
                        "status": "needs_confirmation",
                        "course": preview,
                        "message": (
                            "This permanently deletes the course from Garmin Connect "
                            "and cannot be undone. Call again with confirm=true to proceed."
                        ),
                    },
                    indent=2,
                )

            garmin_client.client.delete(
                "connectapi", f"/course-service/course/{course_id}"
            )
            print(
                "delete_course: deleted course "
                f"{course_id} name={preview.get('name')!r} "
                f"at {datetime.datetime.now(datetime.timezone.utc).isoformat()}",
                file=sys.stderr,
            )
            return json.dumps(
                {
                    "status": "success",
                    "course_id": course_id,
                    "course": preview,
                    "message": f"Course {course_id} deleted",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error deleting course: {str(e)}"

    @app.tool()
    async def set_course_privacy(
        course_id: int, visibility: str, confirm: bool = False
    ) -> str:
        """Set a Garmin Connect course's visibility (public or private).

        Garmin stores course visibility as `rulePK` on the course record
        (1 = public, 2 = private). This reads the full course, changes only
        that field, and writes it back, so the track and any course points
        (e.g. aid stations) are preserved.

        Making a course public can reveal where someone lives, so changing
        to "public" requires confirm=true: call once with confirm=false
        (the default) to preview, then again with confirm=true to apply.
        Changing to "private" needs no confirmation.

        Args:
            course_id: ID of the course (from get_courses).
            visibility: "public" or "private".
            confirm: Must be true to make the course public. Default false
                returns a preview for "public".
        """
        try:
            rule_pk = _COURSE_PRIVACY_RULES.get(visibility.strip().lower())
            if rule_pk is None:
                return (
                    f"Error: unknown visibility '{visibility}'. "
                    "Supported: public, private."
                )

            data = garmin_client.client.connectapi(f"/course-service/course/{course_id}")
            if not isinstance(data, dict) or not data.get("courseId"):
                return f"Error: course {course_id} not found."

            before_pk = data.get("rulePK")
            before = _COURSE_PRIVACY_NAMES.get(before_pk, str(before_pk))
            if before_pk == rule_pk:
                return json.dumps(
                    {
                        "status": "success",
                        "course_id": course_id,
                        "name": data.get("courseName"),
                        "visibility": before,
                        "rule_pk": before_pk,
                        "message": f"Course {course_id} is already {before}; nothing changed.",
                    },
                    indent=2,
                )

            if rule_pk == _COURSE_PRIVACY_RULES["public"] and not confirm:
                return json.dumps(
                    {
                        "status": "needs_confirmation",
                        "course_id": course_id,
                        "name": data.get("courseName"),
                        "visibility_before": before,
                        "visibility_requested": "public",
                        "message": (
                            "Making this course public lets anyone see its "
                            "track, which can reveal where someone lives. "
                            "Call again with confirm=true to proceed."
                        ),
                    },
                    indent=2,
                )

            data["rulePK"] = rule_pk
            garmin_client.client.put(
                "connectapi",
                f"/course-service/course/{course_id}",
                json=data,
                api=True,
            )

            verify = garmin_client.client.connectapi(f"/course-service/course/{course_id}")
            after_pk = verify.get("rulePK") if isinstance(verify, dict) else None
            if after_pk != rule_pk:
                return json.dumps(
                    {
                        "status": "error",
                        "course_id": course_id,
                        "name": data.get("courseName"),
                        "visibility_requested": visibility.strip().lower(),
                        "rule_pk_before": before_pk,
                        "rule_pk_after": after_pk,
                        "message": "PUT did not change rulePK; visibility may not have been applied.",
                    },
                    indent=2,
                )
            return json.dumps(
                {
                    "status": "success",
                    "course_id": course_id,
                    "name": verify.get("courseName"),
                    "visibility_before": before,
                    "visibility": _COURSE_PRIVACY_NAMES.get(after_pk, str(after_pk)),
                    "rule_pk": after_pk,
                    "distance_m": verify.get("distanceMeter"),
                    "waypoints_count": len(verify.get("coursePoints") or []),
                    "url": f"https://connect.{garmin_client.client.domain}/modern/course/{course_id}",
                },
                indent=2,
            )
        except Exception as e:
            return f"Error setting course privacy: {str(e)}"

    return app
