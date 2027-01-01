"""
Device-related functions for Garmin Connect MCP Server
"""

import json
import datetime
from typing import Any, Dict, List, Optional, Union

from garmin_mcp.local_time import format_epoch_ms
from garmin_mcp.write_errors import WriteTracker

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


# Queue items the user sent; the rest, such as settings changes and software
# updates, are Garmin's own.
_USER_MESSAGE_TYPES = {"courses", "workouts"}


def _device_name(device: Dict[str, Any]) -> str:
    return f"{device.get('productDisplayName') or 'device'} ({device.get('deviceId')})"


def _default_course_device(devices: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The device to send a course to when the user named none.

    The most recently used device can be a scale, so it only counts when it
    takes courses.
    """
    capable = [d for d in devices if d.get("courseCapable") and d.get("deviceId")]
    if not capable:
        raise ValueError("no device that supports courses was found; see get_devices")
    if len(capable) == 1:
        return capable[0]
    last_used = (garmin_client.get_device_last_used() or {}).get("userDeviceId")
    for device in capable:
        if device["deviceId"] == last_used:
            return device
    names = ", ".join(_device_name(d) for d in capable)
    raise ValueError(f"several devices support courses, pass device_id: {names}")


def register_tools(app):
    """Register all device-related tools with the MCP server app"""

    @app.tool()
    async def get_devices() -> str:
        """Get all Garmin devices associated with the user account"""
        try:
            devices = garmin_client.get_devices()
            if not devices:
                return "No devices found."

            # Curate device list - remove 200+ capability flags, keep only essential info
            curated = []
            for device in devices:
                # Extract only essential device information
                device_info = {
                    "device_id": device.get("deviceId"),
                    "device_name": device.get("displayName")
                    or device.get("productDisplayName"),
                    "model": device.get("partNumber"),
                    "manufacturer": device.get("manufacturerName"),
                    "serial_number": device.get("serialNumber"),
                    "software_version": device.get("softwareVersionString"),
                    "status": device.get("deviceStatusName"),
                    "last_sync_time": device.get("lastSyncTime"),
                    "battery_status": device.get("batteryStatus"),
                }

                # Add optional metadata if present
                if device.get("deviceType"):
                    device_info["device_type"] = device.get("deviceType")
                if device.get("primaryDevice") is not None:
                    device_info["is_primary"] = device.get("primaryDevice")

                # Remove None values
                device_info = {k: v for k, v in device_info.items() if v is not None}
                curated.append(device_info)

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving devices: {str(e)}"

    @app.tool()
    async def get_device_last_used() -> str:
        """Get information about the last used Garmin device"""
        try:
            device = garmin_client.get_device_last_used()
            if not device:
                return "No last used device found."

            # Curate to essential device information
            curated = {
                "user_device_id": device.get("userDeviceId"),
                "device_name": device.get("lastUsedDeviceName"),
                "device_key": device.get("lastUsedDeviceApplicationKey"),
                "user_profile_id": device.get("userProfileNumber"),
            }

            # Format last upload time if available
            upload_time_ms = device.get("lastUsedDeviceUploadTime")
            if upload_time_ms:
                # Explicit offset: a bare host-local time is silently UTC on
                # a UTC server.
                curated["last_upload_time"] = format_epoch_ms(upload_time_ms)

            # Add image URL if available
            if device.get("imageUrl"):
                curated["image_url"] = device.get("imageUrl")

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving last used device: {str(e)}"

    @app.tool()
    async def get_device_settings(device_id: Optional[Union[int, str]] = None) -> str:
        """Get settings for a specific Garmin device

        Returns device configuration including time/date format, units,
        activity tracking settings, and alarm information.

        Args:
            device_id: Device ID (optional; defaults to the most recently used
                device when omitted; can be obtained from get_devices or
                get_device_last_used)
        """
        try:
            if device_id is None:
                last_used = garmin_client.get_device_last_used()
                if not last_used:
                    return (
                        "No default device found. Pass device_id explicitly or "
                        "register a device with Garmin Connect."
                    )

                device_id = last_used.get("userDeviceId")
                if not device_id:
                    return "Default device has no userDeviceId. Pass device_id explicitly."

            settings = garmin_client.get_device_settings(device_id)
            if not settings:
                return f"No settings found for device ID {device_id}."

            # Curate device settings
            curated = {
                "device_id": settings.get("deviceId"),
                "time_format": settings.get("timeFormat"),
                "date_format": settings.get("dateFormat"),
                "measurement_units": settings.get("measurementUnits"),
            }

            # Sound/vibration settings
            if settings.get("keyTonesEnabled") is not None:
                curated["key_tones_enabled"] = settings.get("keyTonesEnabled")
            if settings.get("keyVibrationEnabled") is not None:
                curated["key_vibration_enabled"] = settings.get("keyVibrationEnabled")
            if settings.get("alertTonesEnabled") is not None:
                curated["alert_tones_enabled"] = settings.get("alertTonesEnabled")

            # Activity tracking settings
            activity_tracking = settings.get("activityTracking", {})
            if activity_tracking:
                tracking_info = {}
                if activity_tracking.get("moveAlertEnabled") is not None:
                    tracking_info["move_alert_enabled"] = activity_tracking.get(
                        "moveAlertEnabled"
                    )
                if activity_tracking.get("pulseOxSleepTrackingEnabled") is not None:
                    tracking_info["pulse_ox_sleep_tracking"] = activity_tracking.get(
                        "pulseOxSleepTrackingEnabled"
                    )
                if activity_tracking.get("highHrAlertEnabled") is not None:
                    tracking_info["high_hr_alert_enabled"] = activity_tracking.get(
                        "highHrAlertEnabled"
                    )
                if activity_tracking.get("lowHrAlertEnabled") is not None:
                    tracking_info["low_hr_alert_enabled"] = activity_tracking.get(
                        "lowHrAlertEnabled"
                    )
                if tracking_info:
                    curated["activity_tracking"] = tracking_info

            # Alarm count
            alarms = settings.get("alarms", [])
            if alarms:
                enabled_alarms = [a for a in alarms if a.get("alarmMode") == "ON"]
                curated["alarm_count"] = len(alarms)
                curated["enabled_alarm_count"] = len(enabled_alarms)

            # Remove None values
            curated = {k: v for k, v in curated.items() if v is not None}

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving device settings: {str(e)}"

    @app.tool()
    async def get_primary_training_device() -> str:
        """Get information about the primary training device

        Returns details about the device designated as primary for training
        metrics, along with other wearable devices on the account.
        """
        try:
            data = garmin_client.get_primary_training_device()
            if not data:
                return "No primary training device found."

            # Extract primary device ID
            primary_device = data.get("PrimaryTrainingDevice") or {}
            primary_device_id = primary_device.get("deviceId")

            # Get primary training devices list
            primary_training_devices = data.get("PrimaryTrainingDevices") or {}
            primary_devices = primary_training_devices.get("deviceWeights") or []

            curated = {
                "primary_device_id": primary_device_id,
            }

            # Curate the list of training-capable devices
            if primary_devices:
                devices_list = []
                for device in primary_devices:
                    device_info = {
                        "device_id": device.get("deviceId"),
                        "display_name": device.get("displayName"),
                        "is_primary_wearable": device.get("primaryWearableDevice"),
                        "primary_training_capable": device.get("primaryTrainingCapable"),
                    }
                    if device.get("imageUrl"):
                        device_info["image_url"] = device.get("imageUrl")
                    devices_list.append(device_info)
                curated["training_devices"] = devices_list
                curated["training_device_count"] = len(devices_list)

            # Add wearable device count
            wearable_data = data.get("WearableDevices") or {}
            if wearable_data.get("wearableDeviceCount"):
                curated["wearable_device_count"] = wearable_data.get(
                    "wearableDeviceCount"
                )

            return json.dumps(curated, indent=2)
        except Exception as e:
            return f"Error retrieving primary training device: {str(e)}"

    @app.tool()
    async def get_device_solar_data(device_id: Union[int, str], date: str) -> str:
        """Get solar data for a specific device

        Returns a per-day summary of solar charging for devices with solar panels
        (e.g., Instinct Solar, Fenix Solar): activity time gained from solar, and
        the average/peak solar utilization and minutes with solar input across the
        day's per-minute readings. Only applicable to solar-capable devices.

        Args:
            device_id: Device ID (can be obtained from get_devices)
            date: Date in YYYY-MM-DD format
        """
        no_solar = (
            f"No solar data available for device ID {device_id} on {date}. "
            "This device may not have solar capabilities."
        )
        try:
            solar_data = garmin_client.get_device_solar_data(device_id, date)
            if not solar_data:
                return f"No solar data found for device ID {device_id} on {date}."

            # Check if there's actual data in the response
            daily_data = solar_data.get("solarDailyDataDTOs") or []
            if not daily_data:
                return no_solar

            # Curate solar data from the daily DTOs. solarInputReadings is a
            # per-minute series (~1440 entries a day), so summarise it rather
            # than returning it.
            curated_days = []
            for day_data in daily_data:
                readings = day_data.get("solarInputReadings") or []
                utilization = [
                    r["solarUtilization"]
                    for r in readings
                    if r.get("solarUtilization") is not None
                ]
                gained_ms = day_data.get("totalActivityTimeGainedMs")
                curated_day = {
                    "date": day_data.get("localConnectDate"),
                    "activity_time_gained_minutes": (
                        round(gained_ms / 60000, 1) if gained_ms is not None else None
                    ),
                    "solar_utilization_avg_pct": (
                        round(sum(utilization) / len(utilization), 2)
                        if utilization
                        else None
                    ),
                    "solar_utilization_max_pct": max(utilization) if utilization else None,
                    "minutes_with_solar_input": (
                        sum(1 for u in utilization if u > 0) if utilization else None
                    ),
                }
                # Remove None values
                curated_day = {k: v for k, v in curated_day.items() if v is not None}
                curated_days.append(curated_day)

            return json.dumps(
                {"device_id": device_id, "solar_data": curated_days}, indent=2
            )
        except Exception as e:
            # garminconnect raises this when the response has no
            # deviceSolarInput, which is what a non-solar device returns.
            if "No device solar input data received" in str(e):
                return no_solar
            return f"Error retrieving solar data: {str(e)}"

    def _format_alarm_time(minutes: int) -> str:
        """Convert minutes from midnight to HH:MM format"""
        if minutes is None:
            return None
        hours = minutes // 60
        mins = minutes % 60
        return f"{hours:02d}:{mins:02d}"

    @app.tool()
    async def get_device_alarms() -> str:
        """Get alarms from all Garmin devices

        Returns all configured alarms with their schedules, sounds, and enabled status.
        """
        try:
            alarms = garmin_client.get_device_alarms()
            if not alarms:
                return "No device alarms found."

            # Curate alarm data
            curated = []
            for alarm in alarms:
                # Convert time from minutes to HH:MM
                alarm_time_minutes = alarm.get("alarmTime")
                alarm_time = _format_alarm_time(alarm_time_minutes)

                alarm_info = {
                    "alarm_id": alarm.get("alarmId"),
                    "time": alarm_time,
                    "time_minutes": alarm_time_minutes,
                    "enabled": alarm.get("alarmMode") == "ON",
                    "days": alarm.get("alarmDays", []),
                    "sound": alarm.get("alarmSound"),
                }

                # Add backlight setting
                if alarm.get("backlight"):
                    alarm_info["backlight"] = alarm.get("backlight")

                # Add message if present
                if alarm.get("alarmMessage"):
                    alarm_info["message"] = alarm.get("alarmMessage")

                curated.append(alarm_info)

            # Sort by time
            curated.sort(key=lambda x: x.get("time_minutes") or 0)

            # Summary
            enabled_count = sum(1 for a in curated if a.get("enabled"))

            return json.dumps(
                {
                    "total_alarms": len(curated),
                    "enabled_alarms": enabled_count,
                    "alarms": curated,
                },
                indent=2,
            )
        except Exception as e:
            return f"Error retrieving device alarms: {str(e)}"

    @app.tool()
    async def push_workout_to_device(
        workout_id: int, device_id: Optional[int] = None
    ) -> str:
        """Send a workout from the workout library to a Garmin device

        Queues the workout in Garmin Connect's device message queue, the same
        as "Send to Device" in the Garmin Connect app. The watch picks it up
        at its next sync with Garmin Connect (phone app or Wi-Fi), so it does
        not appear on the watch immediately. Scheduling a workout does not
        need this: scheduled workouts reach the watch's calendar on their own.

        Success means Garmin queued the workout, not that the watch accepted it.
        A watch that does not support the workout's sport (walking, on some
        models) never shows it, and no error is reported.

        Each call queues another copy, so do not push the same workout twice.

        Args:
            workout_id: ID of the workout to send (from get_workouts or upload_workout)
            device_id: Device ID (optional; defaults to the most recently used
                device; can be obtained from get_devices or get_device_last_used)
        """
        try:
            if device_id is None:
                last_used = garmin_client.get_device_last_used()
                device_id = (last_used or {}).get("userDeviceId")
                if not device_id:
                    return json.dumps({
                        "status": "failed",
                        "workout_id": workout_id,
                        "message": (
                            "No default device found. Pass device_id explicitly "
                            "(see get_devices)."
                        ),
                    }, indent=2)

            # Garmin's message queue shows this name on the device.
            workout = garmin_client.get_workout_by_id(workout_id) or {}
            workout_name = workout.get("workoutName") or f"Workout {workout_id}"

            payload = [{
                "deviceId": device_id,
                "messageUrl": f"workout-service/workout/FIT/{workout_id}",
                "messageType": "workouts",
                "groupName": None,
                "messageName": workout_name,
                "priority": 1,
                "fileType": "FIT",
                "metaDataId": workout_id,
            }]
            url = "device-service/devicemessage/messages"
            response = garmin_client.client.post("connectapi", url, json=payload)

            if response.status_code in (200, 204):
                return json.dumps({
                    "status": "success",
                    "workout_id": workout_id,
                    "workout_name": workout_name,
                    "device_id": device_id,
                    "message": (
                        f"Queued workout {workout_id} for device {device_id}; "
                        "a compatible device receives it at its next sync"
                    ),
                }, indent=2)
            return json.dumps({
                "status": "failed",
                "workout_id": workout_id,
                "device_id": device_id,
                "http_status": response.status_code,
                "message": f"Failed to push workout: HTTP {response.status_code}",
            }, indent=2)
        except Exception as e:
            return json.dumps({
                "status": "failed",
                "workout_id": workout_id,
                "device_id": device_id,
                "message": f"Failed to push workout: {str(e)}",
            }, indent=2)

    @app.tool()
    async def push_course_to_device(
        course_id: int, device_id: Optional[int] = None
    ) -> str:
        """Send a course to a Garmin device

        Queues the course in Garmin Connect's device message queue, the same
        as "Send to Device" on a course in Garmin Connect. The watch picks it
        up at its next sync with Garmin Connect (phone app or Wi-Fi), so it
        does not appear on the watch immediately. The course goes with its
        elevation and course points.

        Each call queues another copy, so do not push the same course twice.

        Args:
            course_id: ID of the course to send (from get_courses or upload_course)
            device_id: Device ID from get_devices (optional; defaults to the
                most recently used device if it takes courses, or else to the
                only one that does)
        """
        tracker = WriteTracker(
            "push_course_to_device",
            "Error pushing course",
            check_with="get_device_message_queue",
        )
        try:
            # The device says whether it takes courses and in which format.
            devices = garmin_client.get_devices() or []
            if device_id is None:
                device = _default_course_device(devices)
                device_id = device["deviceId"]
            else:
                device = next(
                    (d for d in devices if str(d.get("deviceId")) == str(device_id)), None
                )
                if device is None:
                    raise ValueError(f"no device with ID {device_id}; see get_devices")
                if not device.get("courseCapable"):
                    raise ValueError(f"{_device_name(device)} does not support courses")
            file_type = device.get("courseFileType") or "FIT"

            # Garmin's message queue shows this name on the device.
            course = garmin_client.client.connectapi(
                f"/course-service/course/{course_id}"
            ) or {}
            course_name = course.get("courseName") or f"Course {course_id}"

            payload = [{
                "deviceId": device_id,
                "messageUrl": (
                    f"course-service/course/{file_type.lower()}/{course_id}/"
                    f"{device_id}?elevation=true"
                ),
                "messageType": "courses",
                "groupName": None,
                "messageName": course_name,
                "priority": 0,
                "fileType": file_type,
                "metaDataId": course_id,
            }]
            tracker.sending()
            garmin_client.client.post(
                "connectapi", "device-service/devicemessage/messages", json=payload
            )
            tracker.committed()
            return json.dumps({
                "status": "success",
                "course_id": course_id,
                "course_name": course_name,
                "device_id": device_id,
                "device_name": device.get("productDisplayName"),
                "message": (
                    f"Queued course {course_id} for {_device_name(device)}; "
                    "it arrives on the device at its next sync"
                ),
            }, indent=2)
        except Exception as e:
            return tracker.error(e)

    @app.tool()
    async def get_device_message_queue(device_id: Optional[int] = None) -> str:
        """List what Garmin Connect is waiting to send to your devices

        Workouts and courses sent with push_workout_to_device or
        push_course_to_device (or "Send to Device" in the apps) wait here
        until the device next syncs. An item that is not listed is not
        waiting, which alone does not tell whether it was delivered, removed
        or never queued. Garmin's own items, such as settings changes and software
        updates, are listed too.

        Args:
            device_id: Only list items for this device (optional)
        """
        try:
            data = garmin_client.client.connectapi(
                "/device-service/devicemessage/messages"
            ) or {}
            items = []
            for message in data.get("messages") or []:
                if device_id is not None and message.get("deviceId") != device_id:
                    continue
                meta = message.get("metaData") or {}
                items.append({
                    "message_id": message.get("messageId"),
                    "device_id": message.get("deviceId"),
                    "device_name": message.get("deviceName") or meta.get("deviceName"),
                    "type": message.get("messageType"),
                    "name": meta.get("messageName"),
                    "file_type": meta.get("fileType"),
                    "item_id": meta.get("metaDataId"),
                })
            return json.dumps(
                {
                    "pending_count": len(items),
                    "pending": items,
                    "message": (
                        "Nothing is waiting"
                        + (f" for device {device_id}." if device_id is not None else ".")
                        if not items
                        else "These arrive on the device at its next sync."
                    ),
                },
                indent=2,
            )
        except Exception as e:
            return f"Error retrieving device message queue: {str(e)}"

    @app.tool()
    async def remove_device_message(message_id: int, confirm: bool = False) -> str:
        """Take a workout or course off the queue before it reaches the device

        Use it to cancel a push sent twice or by mistake. Garmin's own items,
        such as settings changes, cannot be removed. Items that already
        reached the device are no longer in the queue and cannot be pulled
        back this way. Call once with confirm=false (the default) to preview,
        then again with confirm=true to remove it.

        Args:
            message_id: ID of the queued item (from get_device_message_queue)
            confirm: Must be true to actually remove. Default false returns a preview.
        """
        tracker = WriteTracker(
            "remove_device_message",
            "Error removing device message",
            check_with="get_device_message_queue",
        )
        try:
            data = garmin_client.client.connectapi(
                "/device-service/devicemessage/messages"
            ) or {}
            message = next(
                (m for m in data.get("messages") or [] if m.get("messageId") == message_id),
                None,
            )
            if message is None:
                return json.dumps({
                    "status": "not_found",
                    "message_id": message_id,
                    "message": (
                        "No queued item with this ID; it may already have "
                        "reached the device."
                    ),
                }, indent=2)
            meta = message.get("metaData") or {}
            preview = {
                "message_id": message_id,
                "device_id": message.get("deviceId"),
                "device_name": message.get("deviceName") or meta.get("deviceName"),
                "type": message.get("messageType"),
                "name": meta.get("messageName"),
            }
            if message.get("messageType") not in _USER_MESSAGE_TYPES:
                raise ValueError(
                    f"item {message_id} is a {message.get('messageType')!r} item of Garmin's "
                    "own; only workouts and courses can be removed"
                )
            if not confirm:
                return json.dumps({
                    "status": "needs_confirmation",
                    "item": preview,
                    "message": "Call again with confirm=true to take this off the queue.",
                }, indent=2)

            tracker.sending()
            garmin_client.client.delete(
                "connectapi", f"/device-service/devicemessage/message/{message_id}"
            )
            tracker.committed()
            return json.dumps({
                "status": "success",
                "item": preview,
                "message": f"Removed {preview['name']!r} from the queue",
            }, indent=2)
        except Exception as e:
            return tracker.error(e)

    return app
