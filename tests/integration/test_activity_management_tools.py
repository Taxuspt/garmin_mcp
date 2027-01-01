"""
Integration tests for activity_management module MCP tools

Tests activity management tools using FastMCP integration with mocked Garmin API responses.
"""
import json
import pytest
from unittest.mock import Mock
from garminconnect import GarminConnectConnectionError
from mcp.server.fastmcp import FastMCP

from garmin_mcp import activity_management
from tests.fixtures.garmin_responses import (
    MOCK_ACTIVITIES,
    MOCK_ACTIVITY_DETAILS,
    MOCK_ACTIVITY_SPLITS,
    MOCK_SWIM_ACTIVITY_SPLITS,
    MOCK_ACTIVITY_COUNT,
    MOCK_ACTIVITY_TYPES,
)


@pytest.fixture
def app_with_activity_management(mock_garmin_client):
    """Create FastMCP app with activity_management tools registered"""
    activity_management.configure(mock_garmin_client)
    app = FastMCP("Test Activity Management")
    app = activity_management.register_tools(app)
    return app


@pytest.mark.asyncio
async def test_get_activities_by_date_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activities_by_date tool returns activities in date range"""
    # Tool now calls connectapi directly with explicit pagination params
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    assert result is not None
    mock_garmin_client.connectapi.assert_called_once_with(
        mock_garmin_client.garmin_connect_activities,
        params={
            "startDate": "2024-01-08",
            "endDate": "2024-01-15",
            "start": "0",
            "limit": "100",
        },
    )


@pytest.mark.asyncio
async def test_get_activities_by_date_handles_null_activity_type(
    app_with_activity_management, mock_garmin_client
):
    """Older or partial activity records can contain activityType=null."""
    mock_garmin_client.connectapi.return_value = [
        {"activityId": 123, "activityName": "Untyped activity", "activityType": None}
    ]

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"},
    )

    data = json.loads(result[0][0].text)
    assert data["activities"] == [{"id": 123, "name": "Untyped activity"}]


@pytest.mark.asyncio
async def test_get_activities_by_date_with_type(app_with_activity_management, mock_garmin_client):
    """Test get_activities_by_date tool with activity type filter"""
    filtered_activities = [MOCK_ACTIVITIES[0]]  # Only running activities
    mock_garmin_client.connectapi.return_value = filtered_activities

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-08", "end_date": "2024-01-15", "activity_type": "running"}
    )

    assert result is not None
    mock_garmin_client.connectapi.assert_called_once_with(
        mock_garmin_client.garmin_connect_activities,
        params={
            "startDate": "2024-01-08",
            "endDate": "2024-01-15",
            "start": "0",
            "limit": "100",
            "activityType": "running",
        },
    )


@pytest.mark.asyncio
async def test_get_activities_fordate_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activities_fordate tool returns activities for specific date"""
    # Setup mock
    mock_garmin_client.get_activities_fordate.return_value = {
        "ActivitiesForDay": {"payload": [MOCK_ACTIVITIES[0]]},
    }

    # Call tool
    result = await app_with_activity_management.call_tool(
        "get_activities_fordate",
        {"date": "2024-01-15"}
    )

    # Verify
    data = json.loads(result[0][0].text)
    assert data["count"] == 1
    assert data["activities"][0]["id"] == 12345678901
    assert data["activities"][0]["event_type"] == "race"
    mock_garmin_client.get_activities_fordate.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_activity_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity tool returns activity details by ID"""
    # Setup mock
    mock_garmin_client.get_activity.return_value = MOCK_ACTIVITY_DETAILS

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": activity_id}
    )

    # Verify
    data = json.loads(result[0][0].text)
    assert data["distance_meters"] == 5000.0
    assert data["duration_seconds"] == 1800.0
    assert data["calories"] == 350
    assert data["avg_hr_bpm"] == 145
    assert data["elevation_gain_meters"] == 50.5
    assert data["lap_count"] == 2
    mock_garmin_client.get_activity.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_get_activity_handles_null_nested_sections(
    app_with_activity_management, mock_garmin_client
):
    """Partial activity payloads should still produce a minimal summary."""
    mock_garmin_client.get_activity.return_value = {
        "activityId": 123,
        "summaryDTO": None,
        "activityTypeDTO": None,
        "metadataDTO": None,
    }

    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": 123},
    )

    data = json.loads(result[0][0].text)
    assert data == {"id": 123}


@pytest.mark.asyncio
async def test_get_activity_accepts_string_id(app_with_activity_management, mock_garmin_client):
    """Test get_activity accepts large IDs serialized as strings

    Some MCP clients stringify large numeric IDs in tool call arguments
    (Zod schema receives string instead of integer). The tool must coerce
    to int internally so the underlying Garmin call still gets an integer.
    Regression test for the 'Expected number, received string' bug.
    """
    mock_garmin_client.get_activity.return_value = MOCK_ACTIVITY_DETAILS

    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": "22833209898"}  # string, not int
    )

    assert result is not None
    # Library must have been called with an int, not a string
    mock_garmin_client.get_activity.assert_called_once_with(22833209898)


@pytest.mark.asyncio
async def test_set_activity_name_tool(app_with_activity_management, mock_garmin_client):
    """Test set_activity_name tool updates activity name"""
    activity_id = 12345678901
    mock_garmin_client.set_activity_name.return_value = {}

    result = await app_with_activity_management.call_tool(
        "set_activity_name",
        {"activity_id": activity_id, "activity_name": "Morning Run - Easy"},
    )

    assert result is not None
    mock_garmin_client.set_activity_name.assert_called_once_with(
        activity_id, "Morning Run - Easy"
    )

    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["activity_id"] == activity_id
    assert data["activity_name"] == "Morning Run - Easy"


@pytest.mark.asyncio
async def test_set_activity_name_tool_rejects_blank_name(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_name tool rejects blank names"""
    result = await app_with_activity_management.call_tool(
        "set_activity_name",
        {"activity_id": 12345678901, "activity_name": "   "},
    )

    assert result is not None
    mock_garmin_client.set_activity_name.assert_not_called()
    assert result[0][0].text == "Activity name cannot be empty"


# ── Activity write tools ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_set_activity_type_tool(app_with_activity_management, mock_garmin_client):
    """Test set_activity_type resolves the type key and calls the library"""
    mock_garmin_client.get_activity_types.return_value = MOCK_ACTIVITY_TYPES
    mock_garmin_client.set_activity_type.return_value = {}

    result = await app_with_activity_management.call_tool(
        "set_activity_type",
        {"activity_id": 12345678901, "type_key": "hiking"},
    )

    mock_garmin_client.set_activity_type.assert_called_once_with(
        12345678901, 3, "hiking", 17
    )
    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["type_key"] == "hiking"


@pytest.mark.asyncio
async def test_set_activity_type_rejects_unknown_key(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_type rejects an unknown type key without calling the API"""
    mock_garmin_client.get_activity_types.return_value = MOCK_ACTIVITY_TYPES

    result = await app_with_activity_management.call_tool(
        "set_activity_type",
        {"activity_id": 12345678901, "type_key": "moonwalking"},
    )

    mock_garmin_client.set_activity_type.assert_not_called()
    assert "Unknown activity type 'moonwalking'" in result[0][0].text


@pytest.mark.asyncio
async def test_set_activity_description_tool(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_description PUTs the description in a partial DTO"""
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.client.put.return_value = {}

    result = await app_with_activity_management.call_tool(
        "set_activity_description",
        {"activity_id": 12345678901, "description": "Felt strong. New shoes."},
    )

    mock_garmin_client.client.put.assert_called_once_with(
        "connectapi",
        "/activity-service/activity/12345678901",
        json={"activityId": 12345678901, "description": "Felt strong. New shoes."},
        api=True,
    )
    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["description"] == "Felt strong. New shoes."


@pytest.mark.asyncio
async def test_set_activity_event_type_tool(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_event_type resolves the key and PUTs eventTypeDTO"""
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.connectapi.return_value = [
        {"typeId": 1, "typeKey": "race", "sortOrder": 5},
        {"typeId": 4, "typeKey": "training", "sortOrder": 7},
    ]
    mock_garmin_client.client.put.return_value = {}

    result = await app_with_activity_management.call_tool(
        "set_activity_event_type",
        {"activity_id": 12345678901, "event_type": "race"},
    )

    mock_garmin_client.client.put.assert_called_once_with(
        "connectapi",
        "/activity-service/activity/12345678901",
        json={
            "activityId": 12345678901,
            "eventTypeDTO": {"typeId": 1, "typeKey": "race", "sortOrder": 5},
        },
        api=True,
    )
    data = json.loads(result[0][0].text)
    assert data["event_type"] == "race"


@pytest.mark.asyncio
async def test_set_activity_event_type_rejects_unknown(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_event_type rejects an unknown event type"""
    mock_garmin_client.connectapi.return_value = [
        {"typeId": 1, "typeKey": "race", "sortOrder": 5},
    ]

    result = await app_with_activity_management.call_tool(
        "set_activity_event_type",
        {"activity_id": 12345678901, "event_type": "wedding"},
    )

    mock_garmin_client.client.put.assert_not_called()
    assert "Unknown event type 'wedding'" in result[0][0].text


@pytest.mark.asyncio
async def test_set_perceived_effort_tool(
    app_with_activity_management, mock_garmin_client
):
    """Test set_perceived_effort sends a partial summaryDTO with RPE×10"""
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.client.put.return_value = {}

    result = await app_with_activity_management.call_tool(
        "set_perceived_effort",
        {"activity_id": 12345678901, "rpe": 7},
    )

    # Only the changed field is sent; Garmin merges it (7 -> 70)
    mock_garmin_client.client.put.assert_called_once_with(
        "connectapi",
        "/activity-service/activity/12345678901",
        json={
            "activityId": 12345678901,
            "summaryDTO": {"directWorkoutRpe": 70},
        },
        api=True,
    )
    data = json.loads(result[0][0].text)
    assert data["rpe"] == 7


@pytest.mark.asyncio
async def test_set_perceived_effort_rejects_out_of_range(
    app_with_activity_management, mock_garmin_client
):
    """Test set_perceived_effort rejects values outside 0-10"""
    result = await app_with_activity_management.call_tool(
        "set_perceived_effort",
        {"activity_id": 12345678901, "rpe": 11},
    )

    mock_garmin_client.client.put.assert_not_called()
    assert result[0][0].text == "rpe must be between 0 and 10"


@pytest.mark.asyncio
async def test_set_activity_feel_tool(app_with_activity_management, mock_garmin_client):
    """Test set_activity_feel sends a partial summaryDTO with the feel value"""
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.client.put.return_value = {}

    result = await app_with_activity_management.call_tool(
        "set_activity_feel",
        {"activity_id": 12345678901, "feel": 75},
    )

    mock_garmin_client.client.put.assert_called_once_with(
        "connectapi",
        "/activity-service/activity/12345678901",
        json={
            "activityId": 12345678901,
            "summaryDTO": {"directWorkoutFeel": 75},
        },
        api=True,
    )
    data = json.loads(result[0][0].text)
    assert data["feel"] == 75


@pytest.mark.asyncio
async def test_set_activity_feel_rejects_invalid_value(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_feel rejects values not on the 5-point scale"""
    result = await app_with_activity_management.call_tool(
        "set_activity_feel",
        {"activity_id": 12345678901, "feel": 60},
    )

    mock_garmin_client.client.put.assert_not_called()
    assert result[0][0].text == "feel must be one of 0, 25, 50, 75, 100"


def _mock_pool_swim(mock_garmin_client, lengths=41, distance=1025.0):
    mock_garmin_client.get_activity.return_value = {
        "activityId": 25195865154,
        "activityName": "Pool Swim",
        "activityTypeDTO": {"typeKey": "lap_swimming"},
        "summaryDTO": {
            "distance": distance,
            "numberOfActiveLengths": lengths,
            "poolLength": 25.0,
            "unitOfPoolLength": {"unitKey": "meter"},
        },
    }
    mock_garmin_client.get_activity_splits.return_value = {
        "activityId": 25195865154,
        "lapDTOs": [
            {
                "lapIndex": 1,
                "distance": distance,
                "numberOfActiveLengths": lengths,
                "lengthDTOs": [{"lengthIndex": i + 1} for i in range(lengths)],
            }
        ],
    }


def _mock_pool_swim_write(mock_garmin_client, saved_summary):
    """Mock a 41-length swim whose summary is ``saved_summary`` after the PUT."""
    _mock_pool_swim(mock_garmin_client)
    before = mock_garmin_client.get_activity.return_value
    mock_garmin_client.get_activity.side_effect = [
        before, {**before, "summaryDTO": saved_summary}
    ]
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.client.put.return_value = {}


@pytest.mark.asyncio
async def test_set_pool_swim_length_count_previews_without_writing(
    app_with_activity_management, mock_garmin_client
):
    _mock_pool_swim(mock_garmin_client)

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40},
    )

    data = json.loads(result[0][0].text)
    assert data["confirmation_required"] is True
    assert data["current_active_lengths"] == 41
    assert data["requested_active_lengths"] == 40
    assert data["effective_pool_length_meters"] == 25.0
    assert data["target_distance_meters"] == 1000.0
    assert data["lengths_delta"] == -1
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_set_pool_swim_length_count_updates_count_and_distance(
    app_with_activity_management, mock_garmin_client
):
    _mock_pool_swim_write(
        mock_garmin_client, {"numberOfActiveLengths": 40, "distance": 1000.0}
    )

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40, "confirm": True},
    )

    mock_garmin_client.client.put.assert_called_once_with(
        "connectapi",
        "/activity-service/activity/25195865154",
        json={
            "activityId": 25195865154,
            "summaryDTO": {"numberOfActiveLengths": 40, "distance": 1000.0},
        },
        api=True,
    )
    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["changed"] is True
    assert data["verified"] is True
    assert data["saved"] == {"active_lengths": 40, "distance_meters": 1000.0}
    assert mock_garmin_client.get_activity.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "saved_summary",
    [
        {"numberOfActiveLengths": 41, "distance": 1025.0},
        {"numberOfActiveLengths": 41, "distance": 1000.0},
        {"numberOfActiveLengths": 40, "distance": 1025.0},
        {"distance": 1000.0},
        {"numberOfActiveLengths": 40},
    ],
    ids=["ignored", "count-ignored", "distance-ignored", "no-count", "no-distance"],
)
async def test_set_pool_swim_length_count_reports_read_back_mismatch(
    app_with_activity_management, mock_garmin_client, saved_summary
):
    _mock_pool_swim_write(mock_garmin_client, saved_summary)

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["success"] is False
    assert data["write_committed"] is True
    assert data["verified"] is False
    assert "not confirmed" in data["message"]
    assert data["requested_active_lengths"] == 40
    assert data["target_distance_meters"] == 1000.0
    assert data["saved"] == {
        "active_lengths": saved_summary.get("numberOfActiveLengths"),
        "distance_meters": saved_summary.get("distance"),
    }
    mock_garmin_client.client.put.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_back", [Exception("API Error 503"), {}])
async def test_set_pool_swim_length_count_reports_failed_read_back(
    app_with_activity_management, mock_garmin_client, read_back
):
    _mock_pool_swim_write(mock_garmin_client, {})
    before = mock_garmin_client.get_activity.return_value
    mock_garmin_client.get_activity.side_effect = [before, read_back]

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["success"] is False
    assert data["write_committed"] is True
    assert data["verified"] is False
    assert "not confirmed" in data["message"]
    assert data["confirmation_error"]
    mock_garmin_client.client.put.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, committed", [(400, False), (503, "unknown")]
)
async def test_set_pool_swim_length_count_reports_failed_put(
    app_with_activity_management, mock_garmin_client, status, committed
):
    _mock_pool_swim(mock_garmin_client)
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.client.put.side_effect = GarminConnectConnectionError(
        f"API Error {status} - rejected"
    )

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["status"] == "error"
    assert data["upstream_status"] == status
    assert data["write_committed"] == committed
    assert "success" not in data
    mock_garmin_client.client.put.assert_called_once()
    mock_garmin_client.get_activity.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit, distance, expected",
    [
        ("meter", 1025.0, {
            "current_total_pace": "2:00 /100m",
            "new_total_pace": "2:03 /100m",
            "current_moving_pace": "1:40 /100m",
            "new_moving_pace": "1:42 /100m",
            "garmin_stored_pace": "1:40 /100m",
        }),
        # 41 lengths of a 25 yd pool
        ("yard", 937.26, {
            "current_total_pace": "2:00 /100yd",
            "new_total_pace": "2:03 /100yd",
            "current_moving_pace": "1:40 /100yd",
            "new_moving_pace": "1:42 /100yd",
            "garmin_stored_pace": "1:31 /100yd",
        }),
    ],
)
async def test_set_pool_swim_length_count_previews_pace(
    app_with_activity_management, mock_garmin_client, unit, distance, expected
):
    _mock_pool_swim(mock_garmin_client, distance=distance)
    mock_garmin_client.get_activity.return_value["summaryDTO"].update(
        duration=1230.0, movingDuration=1025.0, averageSpeed=1.0,
        unitOfPoolLength={"unitKey": unit},
    )

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40},
    )

    assert json.loads(result[0][0].text)["pace"] == expected
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_set_pool_swim_length_count_reports_saved_pace(
    app_with_activity_management, mock_garmin_client
):
    """A stored pace Garmin did not recalculate is shown, not treated as failure"""
    _mock_pool_swim_write(
        mock_garmin_client,
        {"numberOfActiveLengths": 40, "distance": 1000.0, "averageSpeed": 1.0},
    )

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["verified"] is True
    assert data["saved"]["garmin_stored_pace"] == "1:40 /100m"
    assert "pace" not in data  # this mock has no times or speed before the write


@pytest.mark.asyncio
async def test_set_pool_swim_length_count_infers_count_from_splits(
    app_with_activity_management, mock_garmin_client
):
    _mock_pool_swim(mock_garmin_client)
    del mock_garmin_client.get_activity.return_value["summaryDTO"]["numberOfActiveLengths"]

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40},
    )

    data = json.loads(result[0][0].text)
    assert data["current_active_lengths"] == 41
    assert data["split_active_lengths"] == 41
    assert data["target_distance_meters"] == 1000.0


@pytest.mark.asyncio
async def test_set_pool_swim_length_count_rejects_non_pool_activity(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity.return_value = {
        "activityId": 1,
        "activityTypeDTO": {"typeKey": "open_water_swimming"},
        "summaryDTO": {"distance": 1000.0},
    }

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 1, "active_lengths": 40, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["status"] == "error"
    assert data["write_committed"] is False
    assert "not a pool swim" in data["message"]
    mock_garmin_client.get_activity_splits.assert_not_called()
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_set_pool_swim_length_count_is_noop_at_requested_count(
    app_with_activity_management, mock_garmin_client
):
    _mock_pool_swim(mock_garmin_client, lengths=40, distance=1000.0)

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count",
        {"activity_id": 25195865154, "active_lengths": 40, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["changed"] is False
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit, pool_length, old_distance, target",
    [
        ("meter", 25.0, 1025.0, 1000.0),
        ("yard", 25.0, 937.26, 914.4),
        ("yard", 22.86, 937.26, 914.4),
    ],
)
async def test_set_pool_swim_length_count_repairs_stale_distance(
    app_with_activity_management, mock_garmin_client, unit, pool_length,
    old_distance, target,
):
    """A matching count is not a no-op while the old distance is still saved"""
    _mock_pool_swim_write(
        mock_garmin_client, {"numberOfActiveLengths": 40, "distance": target}
    )
    _mock_pool_swim(mock_garmin_client, lengths=40, distance=old_distance)
    before = mock_garmin_client.get_activity.return_value
    before["summaryDTO"].update(
        poolLength=pool_length, unitOfPoolLength={"unitKey": unit}
    )
    after = {
        **before, "summaryDTO": {"numberOfActiveLengths": 40, "distance": target}
    }
    mock_garmin_client.get_activity.side_effect = [before, before, after]
    args = {"activity_id": 25195865154, "active_lengths": 40}

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count", args
    )
    preview = json.loads(result[0][0].text)
    assert preview["confirmation_required"] is True
    assert preview["lengths_delta"] == 0
    assert preview["current_distance_meters"] == old_distance
    assert preview["target_distance_meters"] == target
    mock_garmin_client.client.put.assert_not_called()

    result = await app_with_activity_management.call_tool(
        "set_pool_swim_length_count", {**args, "confirm": True}
    )
    assert json.loads(result[0][0].text)["verified"] is True
    assert mock_garmin_client.client.put.call_args.kwargs["json"]["summaryDTO"] == {
        "numberOfActiveLengths": 40, "distance": target,
    }


@pytest.mark.asyncio
async def test_get_activity_splits_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_splits tool returns activity splits"""
    # Setup mock
    mock_garmin_client.get_activity_splits.return_value = MOCK_ACTIVITY_SPLITS

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_splits",
        {"activity_id": activity_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_splits.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_get_activity_splits_elevation_fields(app_with_activity_management, mock_garmin_client):
    """Test get_activity_splits tool includes elevation gain and loss"""
    import json

    # Setup mock
    mock_garmin_client.get_activity_splits.return_value = MOCK_ACTIVITY_SPLITS

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_splits",
        {"activity_id": activity_id}
    )

    # Parse and verify elevation fields
    data = json.loads(result[0][0].text)
    assert "laps" in data
    assert len(data["laps"]) == 2

    # First lap elevation
    assert data["laps"][0]["elevation_gain_meters"] == 25.5
    assert data["laps"][0]["elevation_loss_meters"] == 10.2

    # Second lap elevation
    assert data["laps"][1]["elevation_gain_meters"] == 15.0
    assert data["laps"][1]["elevation_loss_meters"] == 30.8


@pytest.mark.asyncio
async def test_get_activity_splits_includes_swim_lengths(app_with_activity_management, mock_garmin_client):
    """Test get_activity_splits tool preserves swim lap and nested length data."""
    import json

    mock_garmin_client.get_activity_splits.return_value = MOCK_SWIM_ACTIVITY_SPLITS

    result = await app_with_activity_management.call_tool(
        "get_activity_splits",
        {"activity_id": 22526515067}
    )

    data = json.loads(result[0][0].text)
    assert data["activity_id"] == 22526515067
    assert data["lap_count"] == 1
    assert data["laps"][0]["start_time_gmt"] == "2026-04-14T17:19:08.0"
    assert "start_time" not in data["laps"][0]
    assert data["laps"][0]["avg_swim_cadence"] == 22.0
    assert data["laps"][0]["active_length_count"] == 92
    assert data["laps"][0]["total_strokes"] == 1104
    assert data["laps"][0]["avg_strokes"] == 12.0
    assert data["laps"][0]["avg_swolf"] == 45.0
    assert data["laps"][0]["moving_duration_seconds"] == 2995.565
    assert data["laps"][0]["elapsed_duration_seconds"] == 2995.565
    assert data["laps"][0]["avg_moving_speed_mps"] == 0.67566553875138
    assert data["laps"][0]["bmr_calories"] == 85.0
    assert data["laps"][0]["avg_stroke_distance"] == 0.0
    assert data["laps"][0]["workout_step_index"] == 0
    assert len(data["laps"][0]["lengths"]) == 2
    assert data["laps"][0]["lengths"][0]["length_number"] == 1
    assert data["laps"][0]["lengths"][0]["start_time_gmt"] == "2026-04-14T17:19:08.0"
    assert "start_time" not in data["laps"][0]["lengths"][0]
    assert data["laps"][0]["lengths"][0]["distance_meters"] == 22.0
    assert data["laps"][0]["lengths"][0]["duration_seconds"] == 31.0
    assert data["laps"][0]["lengths"][0]["stroke"] == "FREESTYLE"


@pytest.mark.asyncio
async def test_get_activity_typed_splits_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_typed_splits tool returns typed splits"""
    # Setup mock
    typed_splits = {
        "runSplits": MOCK_ACTIVITY_SPLITS["lapDTOs"],
        "swimSplits": []
    }
    mock_garmin_client.get_activity_typed_splits.return_value = typed_splits

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_typed_splits",
        {"activity_id": activity_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_typed_splits.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_get_activity_split_summaries_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_split_summaries tool returns split summaries"""
    # Setup mock
    split_summaries = {
        "totalDistance": 5000.0,
        "totalDuration": 1800.0,
        "avgSpeed": 2.78,
        "avgHR": 145
    }
    mock_garmin_client.get_activity_split_summaries.return_value = split_summaries

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_split_summaries",
        {"activity_id": activity_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_split_summaries.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_get_activity_weather_metric_converts_to_celsius(
    app_with_activity_management, mock_garmin_client
):
    """Garmin returns Fahrenheit; a metric account must see Celsius."""
    import json as json_module

    # Raw Garmin payload is Fahrenheit (no unit field), e.g. 57 F for Erfurt.
    mock_garmin_client.get_activity_weather.return_value = {
        "temp": 57, "apparentTemp": 57, "dewPoint": 50, "relativeHumidity": 77,
        "windSpeed": 8,
    }
    mock_garmin_client.get_unit_system.return_value = "metric"

    result = await app_with_activity_management.call_tool(
        "get_activity_weather", {"activity_id": 23651251274}
    )
    data = json_module.loads(result[0][0].text)
    assert data["temperature_unit"] == "C"
    assert data["temperature"] == 13.9   # 57 F -> 13.9 C, not the raw 57
    assert data["apparent_temperature"] == 13.9
    assert data["dew_point"] == 10.0      # 50 F -> 10 C
    # Wind is already metric — labeled km/h, NOT converted.
    assert data["wind_speed"] == 8
    assert data["wind_speed_unit"] == "km/h"


@pytest.mark.asyncio
async def test_get_activity_weather_statute_us_keeps_fahrenheit(
    app_with_activity_management, mock_garmin_client
):
    """A statute_us account keeps the raw Fahrenheit values."""
    import json as json_module

    mock_garmin_client.get_activity_weather.return_value = {
        "temp": 57, "dewPoint": 50, "windSpeed": 8,
    }
    mock_garmin_client.get_unit_system.return_value = "statute_us"

    result = await app_with_activity_management.call_tool(
        "get_activity_weather", {"activity_id": 1}
    )
    data = json_module.loads(result[0][0].text)
    assert data["temperature_unit"] == "F"
    assert data["temperature"] == 57      # unchanged
    assert data["dew_point"] == 50
    assert data["wind_speed"] == 8
    assert data["wind_speed_unit"] == "mph"
    mock_garmin_client.get_activity_weather.assert_called_once_with(1)


@pytest.mark.asyncio
async def test_get_activity_hr_in_timezones_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_hr_in_timezones tool returns HR zone data"""
    # Setup mock
    hr_zones = {
        "zones": [
            {"zone": 1, "timeInZone": 300, "percentageInZone": 16.7},
            {"zone": 2, "timeInZone": 600, "percentageInZone": 33.3},
            {"zone": 3, "timeInZone": 900, "percentageInZone": 50.0}
        ]
    }
    mock_garmin_client.get_activity_hr_in_timezones.return_value = hr_zones

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_hr_in_timezones",
        {"activity_id": activity_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_hr_in_timezones.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_get_activity_gear_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_gear tool returns gear data"""
    # Setup mock
    gear_data = {
        "gearId": 123,
        "displayName": "Running Shoes - Nike",
        "gearTypeName": "SHOE"
    }
    mock_garmin_client.get_activity_gear.return_value = gear_data

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_gear",
        {"activity_id": activity_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_gear.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_get_activity_exercise_sets_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_exercise_sets tool returns exercise sets for strength training"""
    # Setup mock
    exercise_sets = {
        "exercises": [
            {
                "exerciseName": "Bench Press",
                "sets": [
                    {"setNumber": 1, "weight": 80.0, "reps": 10},
                    {"setNumber": 2, "weight": 80.0, "reps": 8},
                    {"setNumber": 3, "weight": 80.0, "reps": 6}
                ]
            }
        ]
    }
    mock_garmin_client.get_activity_exercise_sets.return_value = exercise_sets

    # Call tool
    activity_id = 12345678901
    result = await app_with_activity_management.call_tool(
        "get_activity_exercise_sets",
        {"activity_id": activity_id}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_exercise_sets.assert_called_once_with(activity_id)


@pytest.mark.asyncio
async def test_set_activity_exercise_sets_tool(
    app_with_activity_management, mock_garmin_client
):
    """Test set_activity_exercise_sets PUTs the full set list in Garmin's wire format"""
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    mock_garmin_client.client.put.return_value = None

    result = await app_with_activity_management.call_tool(
        "set_activity_exercise_sets",
        {
            "activity_id": 12345678901,
            "sets": [
                {"category": "deadlift", "exercise_name": "barbell_deadlift",
                 "reps": 5, "weight_kg": 152.5, "duration_seconds": 40,
                 "rest_seconds": 180},
                {"category": "BENCH_PRESS", "reps": 8, "weight_lb": 135},
                {"category": "PULL_UP", "exercise_name": "PULL_UP", "reps": 10},
            ],
        },
    )

    mock_garmin_client.client.put.assert_called_once_with(
        "connectapi",
        "/activity-service/activity/12345678901/exerciseSets",
        json={
            "activityId": 12345678901,
            "exerciseSets": [
                {"setType": "ACTIVE",
                 "exercises": [{"category": "DEADLIFT", "name": "BARBELL_DEADLIFT",
                                "probability": 100}],
                 "repetitionCount": 5, "weight": 152500, "duration": 40},
                {"setType": "REST", "exercises": [], "repetitionCount": None,
                 "weight": -1, "duration": 180},
                {"setType": "ACTIVE",
                 "exercises": [{"category": "BENCH_PRESS", "name": None,
                                "probability": 100}],
                 "repetitionCount": 8, "weight": 61235, "duration": None},
                {"setType": "ACTIVE",
                 "exercises": [{"category": "PULL_UP", "name": None,
                                "probability": 100}],
                 "repetitionCount": 10, "weight": -1, "duration": None},
            ],
        },
        api=True,
    )
    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["sets_written"] == 3


@pytest.mark.asyncio
async def test_set_activity_exercise_sets_keep_timing(
    app_with_activity_management, mock_garmin_client
):
    """Test keep_timing relabels recorded sets in place, keeping timing and rests"""
    mock_garmin_client.garmin_connect_activity = "/activity-service/activity"
    unknown = [{"category": "UNKNOWN", "name": None, "probability": 99.6}]
    mock_garmin_client.get_activity_exercise_sets.return_value = {
        "activityId": 12345678901,
        "exerciseSets": [
            {"setType": "ACTIVE", "exercises": unknown, "repetitionCount": 4,
             "weight": 0.0, "duration": 192.1, "startTime": "2026-10-08T08:21:23.0",
             "messageIndex": 0},
            {"setType": "REST", "exercises": [], "repetitionCount": None,
             "weight": None, "duration": 90.5, "startTime": "2026-10-08T08:24:35.0",
             "messageIndex": 1},
            {"setType": "ACTIVE", "exercises": unknown, "repetitionCount": 6,
             "weight": 0.0, "duration": 130.0, "startTime": "2026-10-08T08:26:06.0",
             "messageIndex": 2},
        ],
    }

    result = await app_with_activity_management.call_tool(
        "set_activity_exercise_sets",
        {
            "activity_id": 12345678901,
            "keep_timing": True,
            "sets": [
                {"category": "DEADLIFT", "exercise_name": "RACK_PULL", "reps": 4,
                 "weight_kg": 120, "duration_seconds": 999},
                {"category": "SQUAT", "reps": 6},
            ],
        },
    )

    sent = mock_garmin_client.client.put.call_args.kwargs["json"]["exerciseSets"]
    assert [s["setType"] for s in sent] == ["ACTIVE", "REST", "ACTIVE"]
    assert [s["duration"] for s in sent] == [192.1, 90.5, 130.0]
    assert sent[0]["startTime"] == "2026-10-08T08:21:23.0"
    assert sent[0]["exercises"] == [
        {"category": "DEADLIFT", "name": "RACK_PULL", "probability": 100}
    ]
    assert (sent[0]["repetitionCount"], sent[0]["weight"]) == (4, 120000)
    assert (sent[2]["exercises"][0]["category"], sent[2]["weight"]) == ("SQUAT", -1)
    assert json.loads(result[0][0].text)["success"] is True


@pytest.mark.asyncio
async def test_set_activity_exercise_sets_keep_timing_rejects_count_mismatch(
    app_with_activity_management, mock_garmin_client
):
    """Test keep_timing refuses to write when set counts differ"""
    mock_garmin_client.get_activity_exercise_sets.return_value = {
        "exerciseSets": [{"setType": "ACTIVE", "exercises": []}]
    }

    result = await app_with_activity_management.call_tool(
        "set_activity_exercise_sets",
        {"activity_id": 12345678901, "keep_timing": True,
         "sets": [{"category": "SQUAT"}, {"category": "SQUAT"}]},
    )

    assert "has 1 active sets, got 2" in result[0][0].text
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sets, error",
    [
        ([], "sets cannot be empty"),
        ([{"reps": 5}], "set 1: category is required"),
        ([{"category": "SQUAT", "weight_kg": 100, "weight_lb": 220}],
         "set 1: give weight_kg or weight_lb, not both"),
        ([{"category": "SQUAT", "reps": 5.5}], "set 1: reps must be"),
    ],
)
async def test_set_activity_exercise_sets_rejects_bad_input(
    app_with_activity_management, mock_garmin_client, sets, error
):
    """Test set_activity_exercise_sets validates before writing anything"""
    result = await app_with_activity_management.call_tool(
        "set_activity_exercise_sets", {"activity_id": 12345678901, "sets": sets}
    )

    assert error in result[0][0].text
    mock_garmin_client.client.put.assert_not_called()


@pytest.mark.asyncio
async def test_count_activities_tool(app_with_activity_management, mock_garmin_client):
    """Test count_activities tool returns total activity count"""
    # Setup mock
    mock_garmin_client.count_activities.return_value = MOCK_ACTIVITY_COUNT

    # Call tool
    result = await app_with_activity_management.call_tool(
        "count_activities",
        {}
    )

    # Verify
    assert result is not None
    mock_garmin_client.count_activities.assert_called_once()


@pytest.mark.asyncio
async def test_get_activities_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activities tool returns paginated activities"""
    # Setup mock
    mock_garmin_client.get_activities.return_value = MOCK_ACTIVITIES

    # Call tool
    result = await app_with_activity_management.call_tool(
        "get_activities",
        {"start": 0, "limit": 20}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activities.assert_called_once_with(0, 20)


@pytest.mark.asyncio
async def test_get_activities_rejects_negative_start(
    app_with_activity_management, mock_garmin_client
):
    """The Garmin client contract requires a non-negative activity offset."""
    result = await app_with_activity_management.call_tool(
        "get_activities",
        {"start": -1, "limit": 20},
    )

    assert "start must be non-negative" in result[0][0].text
    mock_garmin_client.get_activities.assert_not_called()


@pytest.mark.asyncio
async def test_get_activity_types_tool(app_with_activity_management, mock_garmin_client):
    """Test get_activity_types tool returns available activity types"""
    # Setup mock
    mock_garmin_client.get_activity_types.return_value = MOCK_ACTIVITY_TYPES

    # Call tool
    result = await app_with_activity_management.call_tool(
        "get_activity_types",
        {}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity_types.assert_called_once()


@pytest.mark.asyncio
async def test_get_activities_includes_event_type(app_with_activity_management, mock_garmin_client):
    """Test get_activities returns event_type field for each activity"""
    mock_garmin_client.get_activities.return_value = MOCK_ACTIVITIES

    result = await app_with_activity_management.call_tool(
        "get_activities",
        {"start": 0, "limit": 20}
    )

    data = json.loads(result[0][0].text)
    assert data["activities"][0]["event_type"] == "race"
    assert data["activities"][1]["event_type"] == "training"


_TYPES_WITH_SUBTYPES = [
    {"typeId": 17, "typeKey": "all"},
    {"typeId": 1, "typeKey": "running", "parentTypeId": 17},
    {"typeId": 29, "typeKey": "fitness_equipment", "parentTypeId": 17},
    {"typeId": 13, "typeKey": "strength_training", "parentTypeId": 29},
    {"typeId": 30, "typeKey": "elliptical", "parentTypeId": 29},
]


@pytest.mark.asyncio
async def test_get_activities_by_date_sub_type_searches_parent_and_filters(
    app_with_activity_management, mock_garmin_client
):
    """Garmin rejects sub types (HTTP 400); search the parent and filter."""
    mock_garmin_client.get_activity_types.return_value = _TYPES_WITH_SUBTYPES
    mock_garmin_client.connectapi.return_value = [
        {"activityId": 1, "activityName": "Força", "activityType": {"typeKey": "strength_training"}},
        {"activityId": 2, "activityName": "Elíptica", "activityType": {"typeKey": "elliptical"}},
    ]

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2026-12-14", "end_date": "2026-12-28",
         "activity_type": "strength_training", "page_size": 2},
    )

    data = json.loads(result[0][0].text)
    params = mock_garmin_client.connectapi.call_args.kwargs["params"]
    assert params["activityType"] == "fitness_equipment"
    assert params["activitySubType"] == "strength_training"
    assert [a["id"] for a in data["activities"]] == [1]
    assert data["count"] == 1
    # The raw page was full, so there may be more matches further on.
    assert data["has_more"] is True and data["next_page"] == 1
    assert data["type_filter"]["searched_parent_type"] == "fitness_equipment"


@pytest.mark.asyncio
async def test_get_activities_by_date_sub_type_empty_page_keeps_paging(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity_types.return_value = _TYPES_WITH_SUBTYPES
    mock_garmin_client.connectapi.return_value = [
        {"activityId": 2, "activityType": {"typeKey": "elliptical"}},
    ]

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2026-12-14", "end_date": "2026-12-28",
         "activity_type": "strength_training", "page_size": 1},
    )

    data = json.loads(result[0][0].text)
    assert data["activities"] == [] and data["count"] == 0
    assert data["has_more"] is True


@pytest.mark.asyncio
async def test_get_activities_by_date_top_level_type_sent_as_is(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity_types.return_value = _TYPES_WITH_SUBTYPES
    mock_garmin_client.connectapi.return_value = []

    await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2026-12-14", "end_date": "2026-12-28", "activity_type": "running"},
    )

    params = mock_garmin_client.connectapi.call_args.kwargs["params"]
    assert params["activityType"] == "running"
    assert "activitySubType" not in params


@pytest.mark.asyncio
async def test_get_activities_by_date_type_list_failure_sends_key(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity_types.side_effect = Exception("down")
    mock_garmin_client.connectapi.return_value = []

    await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2026-12-14", "end_date": "2026-12-28",
         "activity_type": "strength_training"},
    )

    params = mock_garmin_client.connectapi.call_args.kwargs["params"]
    assert params["activityType"] == "strength_training"


@pytest.mark.asyncio
async def test_get_activities_by_date_includes_event_type(app_with_activity_management, mock_garmin_client):
    """Test get_activities_by_date returns event_type field for each activity"""
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["activities"][0]["event_type"] == "race"
    assert data["activities"][1]["event_type"] == "training"


@pytest.mark.asyncio
async def test_get_activities_omits_event_type_when_absent(app_with_activity_management, mock_garmin_client):
    """Test that event_type is omitted gracefully when not present in the API response"""
    activity_without_event_type = {
        "activityId": 99999,
        "activityName": "Old Activity",
        "activityType": {"typeKey": "running", "typeId": 1},
        "startTimeLocal": "2024-01-01 08:00:00",
        "duration": 1200.0,
    }
    mock_garmin_client.get_activities.return_value = [activity_without_event_type]

    result = await app_with_activity_management.call_tool(
        "get_activities",
        {"start": 0, "limit": 20}
    )

    data = json.loads(result[0][0].text)
    assert "event_type" not in data["activities"][0]


@pytest.mark.asyncio
async def test_get_activity_includes_event_type(app_with_activity_management, mock_garmin_client):
    """Test get_activity detail view returns event_type field"""
    mock_garmin_client.get_activity.return_value = MOCK_ACTIVITY_DETAILS

    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": 12345678901}
    )

    data = json.loads(result[0][0].text)
    assert data["event_type"] == "race"


@pytest.mark.asyncio
async def test_get_activity_includes_description(app_with_activity_management, mock_garmin_client):
    """Test get_activity surfaces the free-text description field.

    Regression: the detail view previously never extracted 'description', so a
    description set via set_activity_description could be written but not read
    back through this tool.
    """
    mock_garmin_client.get_activity.return_value = MOCK_ACTIVITY_DETAILS

    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": 12345678901}
    )

    data = json.loads(result[0][0].text)
    assert data["description"] == "Felt strong throughout. New shoes."


@pytest.mark.asyncio
async def test_get_activity_event_type_uses_event_type_dto(
    app_with_activity_management, mock_garmin_client
):
    """Test get_activity reads event type from eventTypeDTO, not eventType.

    Regression: the single-activity detail endpoint returns eventTypeDTO (the
    list endpoint returns eventType). The detail tool read the wrong key, so
    event_type was always missing from get_activity against the real API.
    """
    mock_garmin_client.get_activity.return_value = {
        "activityId": 1,
        "activityName": "Race",
        "eventTypeDTO": {"typeKey": "race", "typeId": 1},
        "eventType": None,  # the wrong key the detail API does not populate
        "summaryDTO": {},
    }

    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": 1}
    )

    data = json.loads(result[0][0].text)
    assert data["event_type"] == "race"


# Error handling tests
@pytest.mark.asyncio
async def test_get_activities_by_date_no_data(app_with_activity_management, mock_garmin_client):
    """Test get_activities_by_date tool when no activities found returns empty JSON"""
    mock_garmin_client.connectapi.return_value = []

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    assert result is not None
    data = json.loads(result[0][0].text)
    assert data["count"] == 0
    assert data["has_more"] is False
    assert data["activities"] == []


@pytest.mark.asyncio
async def test_get_activity_exception(app_with_activity_management, mock_garmin_client):
    """Test get_activity tool when API raises exception"""
    # Setup mock to raise exception
    mock_garmin_client.get_activity.side_effect = Exception("API Error")

    # Call tool
    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": 12345678901}
    )

    # Verify error is handled gracefully
    assert result is not None
    # Should return error message, not crash


@pytest.mark.asyncio
async def test_get_activity_not_found(app_with_activity_management, mock_garmin_client):
    """Test get_activity tool when activity doesn't exist"""
    # Setup mock to return None
    mock_garmin_client.get_activity.return_value = None

    # Call tool
    result = await app_with_activity_management.call_tool(
        "get_activity",
        {"activity_id": 99999999999}
    )

    # Verify helpful message is returned
    assert result is not None
    # Should indicate activity not found


@pytest.mark.asyncio
async def test_set_activity_name_exception(app_with_activity_management, mock_garmin_client):
    """Test set_activity_name tool when API raises exception"""
    mock_garmin_client.set_activity_name.side_effect = Exception("API Error")

    result = await app_with_activity_management.call_tool(
        "set_activity_name",
        {"activity_id": 12345678901, "activity_name": "Morning Run"},
    )

    assert result is not None
    assert result[0][0].text == "Error updating activity name: API Error"


# ── Pagination tests ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_activities_by_date_pagination_metadata_first_page(
    app_with_activity_management, mock_garmin_client
):
    """Test that pagination metadata is included on the first page"""
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-01", "end_date": "2024-01-31"}
    )

    data = json.loads(result[0][0].text)
    assert data["page"] == 0
    assert data["page_size"] == 100
    assert data["count"] == len(MOCK_ACTIVITIES)
    assert "date_range" in data
    assert data["date_range"]["start"] == "2024-01-01"
    assert data["date_range"]["end"] == "2024-01-31"


@pytest.mark.asyncio
async def test_get_activities_by_date_has_more_when_full_page(
    app_with_activity_management, mock_garmin_client
):
    """Test has_more=True and next_page present when a full page is returned"""
    # Return exactly page_size activities to simulate a full page
    page_size = 3
    full_page = [MOCK_ACTIVITIES[0], MOCK_ACTIVITIES[1], MOCK_ACTIVITIES[0]]
    mock_garmin_client.connectapi.return_value = full_page

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-01", "end_date": "2024-12-31", "page_size": page_size}
    )

    data = json.loads(result[0][0].text)
    assert data["has_more"] is True
    assert data["next_page"] == 1
    assert data["count"] == page_size


@pytest.mark.asyncio
async def test_get_activities_by_date_no_more_on_partial_page(
    app_with_activity_management, mock_garmin_client
):
    """Test has_more=False and no next_page when fewer than page_size results returned"""
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES  # 2 activities < page_size 100

    result = await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-01", "end_date": "2024-01-31"}
    )

    data = json.loads(result[0][0].text)
    assert data["has_more"] is False
    assert "next_page" not in data


@pytest.mark.asyncio
async def test_get_activities_by_date_second_page_offset(
    app_with_activity_management, mock_garmin_client
):
    """Test that page=1 sends the correct start offset to the Garmin API"""
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES

    await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-01", "end_date": "2024-12-31", "page": 1, "page_size": 50}
    )

    mock_garmin_client.connectapi.assert_called_once_with(
        mock_garmin_client.garmin_connect_activities,
        params={
            "startDate": "2024-01-01",
            "endDate": "2024-12-31",
            "start": "50",   # page=1 * page_size=50
            "limit": "50",
        },
    )


@pytest.mark.asyncio
async def test_get_activities_by_date_page_size_capped_at_200(
    app_with_activity_management, mock_garmin_client
):
    """Test that page_size is silently capped at 200"""
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES

    await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-01", "end_date": "2024-12-31", "page_size": 999}
    )

    call_params = mock_garmin_client.connectapi.call_args[1]["params"]
    assert call_params["limit"] == "200"


@pytest.mark.asyncio
async def test_get_activities_by_date_default_page_size_is_100(
    app_with_activity_management, mock_garmin_client
):
    """Test that the default page_size of 100 is used when not specified"""
    mock_garmin_client.connectapi.return_value = MOCK_ACTIVITIES

    await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2024-01-01", "end_date": "2024-01-31"}
    )

    call_params = mock_garmin_client.connectapi.call_args[1]["params"]
    assert call_params["limit"] == "100"
    assert call_params["start"] == "0"


# --- create_manual_activity --------------------------------------------------

@pytest.mark.asyncio
async def test_create_manual_activity_success(app_with_activity_management, mock_garmin_client):
    """Test create_manual_activity returns success with the API response."""
    mock_garmin_client.create_manual_activity.return_value = {"activityId": 999}

    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {
            "type_key": "yoga",
            "date": "2024-03-01",
            "duration_minutes": 60,
        },
    )

    assert result is not None
    data = json.loads(result[0][0].text)
    assert data["success"] is True
    assert data["activity"] == {"activityId": 999}

    mock_garmin_client.create_manual_activity.assert_called_once_with(
        start_datetime="2024-03-01T09:00:00.000",
        time_zone="UTC",
        type_key="yoga",
        distance_km=0.0,
        duration_min=60,
        activity_name="Yoga",
    )


@pytest.mark.asyncio
async def test_create_manual_activity_custom_fields(app_with_activity_management, mock_garmin_client):
    """Test create_manual_activity forwards all optional fields."""
    mock_garmin_client.create_manual_activity.return_value = {"activityId": 123}

    await app_with_activity_management.call_tool(
        "create_manual_activity",
        {
            "type_key": "strength_training",
            "date": "2024-03-15",
            "duration_minutes": 45,
            "start_time": "07:30",
            "activity_name": "Morning Weights",
            "distance_km": 0.0,
            "time_zone": "Europe/Lisbon",
        },
    )

    mock_garmin_client.create_manual_activity.assert_called_once_with(
        start_datetime="2024-03-15T07:30:00.000",
        time_zone="Europe/Lisbon",
        type_key="strength_training",
        distance_km=0.0,
        duration_min=45,
        activity_name="Morning Weights",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("args, garmin_tz, expected", [
    ({"time_zone": "Europe/Lisbon"}, "Asia/Tokyo", "Europe/Lisbon"),
    ({}, "Asia/Tokyo", "Asia/Tokyo"),
    ({}, None, "America/New_York"),
])
async def test_create_manual_activity_time_zone_order(
    app_with_activity_management, mock_garmin_client, monkeypatch, args, garmin_tz, expected
):
    """The argument, then GARMIN_TZ, then the Garmin profile; never plain UTC."""
    if garmin_tz:
        monkeypatch.setenv("GARMIN_TZ", garmin_tz)
    mock_garmin_client.get_user_timezone.return_value = "America/New_York"
    mock_garmin_client.create_manual_activity.return_value = {}

    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 30, **args},
    )

    assert mock_garmin_client.create_manual_activity.call_args.kwargs["time_zone"] == expected
    assert json.loads(result[0][0].text)["time_zone"] == expected


@pytest.mark.asyncio
async def test_create_manual_activity_asks_for_an_unknown_zone(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_user_timezone.return_value = None

    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 30},
    )

    data = json.loads(result[0][0].text)
    assert "Pass time_zone" in data["message"]
    assert data["write_committed"] is False
    mock_garmin_client.create_manual_activity.assert_not_called()


@pytest.mark.asyncio
async def test_create_manual_activity_default_name_from_type_key(
    app_with_activity_management, mock_garmin_client
):
    """Test that activity_name defaults to a prettified type_key when omitted."""
    mock_garmin_client.create_manual_activity.return_value = {}

    await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "indoor_cycling", "date": "2024-04-01", "duration_minutes": 30},
    )

    call_kwargs = mock_garmin_client.create_manual_activity.call_args[1]
    assert call_kwargs["activity_name"] == "Indoor Cycling"


@pytest.mark.asyncio
async def test_create_manual_activity_rejects_zero_duration(
    app_with_activity_management, mock_garmin_client
):
    """Test that duration_minutes <= 0 is rejected before calling the API."""
    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 0},
    )
    assert "Error" in result[0][0].text
    mock_garmin_client.create_manual_activity.assert_not_called()


@pytest.mark.asyncio
async def test_create_manual_activity_rejects_empty_type_key(
    app_with_activity_management, mock_garmin_client
):
    """Test that an empty type_key is rejected before calling the API."""
    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "  ", "date": "2024-03-01", "duration_minutes": 30},
    )
    assert "Error" in result[0][0].text
    mock_garmin_client.create_manual_activity.assert_not_called()


@pytest.mark.asyncio
async def test_create_manual_activity_exception(app_with_activity_management, mock_garmin_client):
    """Test that API exceptions are returned as error strings."""
    mock_garmin_client.create_manual_activity.side_effect = Exception("Garmin API error")

    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 60},
    )
    assert "Error" in result[0][0].text
    assert "Garmin API error" in result[0][0].text


@pytest.mark.asyncio
async def test_create_manual_activity_strips_type_before_payload_and_default_name(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.create_manual_activity.return_value = {"activityId": 999}
    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": " yoga ", "date": "2024-03-01", "duration_minutes": 30},
    )

    assert json.loads(result[0][0].text)["success"] is True
    kwargs = mock_garmin_client.create_manual_activity.call_args.kwargs
    assert kwargs["type_key"] == "yoga"
    assert kwargs["activity_name"] == "Yoga"


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    {"date": "2024-02-30"},
    {"date": "03/01/2024"},
    {"date": "2024-3-1"},
    {"start_time": "09:00:00"},
    {"start_time": "9:00"},
    {"start_time": "24:00"},
    {"distance_km": -1},
])
async def test_create_manual_activity_rejects_invalid_timestamp_or_distance(
    app_with_activity_management, mock_garmin_client, invalid
):
    mock_garmin_client.create_manual_activity.return_value = {"activityId": 999}
    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 30, **invalid},
    )

    assert "Error" in result[0][0].text
    assert next(iter(invalid)) in result[0][0].text
    mock_garmin_client.create_manual_activity.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected_committed", [
    ("read_timeout", "unknown"),
    ("server_error", "unknown"),
    ("rejected", False),
    ("connect_timeout", False),
])
async def test_create_manual_activity_reports_write_commit_uncertainty(
    app_with_activity_management, mock_garmin_client, failure, expected_committed
):
    import requests
    from garminconnect import GarminConnectConnectionError

    errors = {
        "read_timeout": requests.exceptions.ReadTimeout("read timed out"),
        "server_error": GarminConnectConnectionError("HTTP error: API Error 503 - gateway"),
        "rejected": GarminConnectConnectionError("HTTP error: API Error 400 - invalid request"),
        "connect_timeout": requests.exceptions.ConnectTimeout("connection timed out"),
    }
    mock_garmin_client.create_manual_activity.side_effect = errors[failure]
    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 30},
    )

    data = json.loads(result[0][0].text)
    assert data["status"] == "error"
    assert data["write_committed"] == expected_committed
    if expected_committed == "unknown":
        assert "before retrying" in data["hint"]
    mock_garmin_client.create_manual_activity.assert_called_once()


@pytest.mark.asyncio
async def test_create_manual_activity_reports_committed_write_if_response_cannot_serialize(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.create_manual_activity.return_value = object()
    result = await app_with_activity_management.call_tool(
        "create_manual_activity",
        {"type_key": "yoga", "date": "2024-03-01", "duration_minutes": 30},
    )

    data = json.loads(result[0][0].text)
    assert data["write_committed"] is True
    assert data["stage"] == "response_parse"


@pytest.mark.asyncio
async def test_get_activity_splits_wrapped_lap_distance_is_nulled(app_with_activity_management, mock_garmin_client):
    """Garmin's splits API passes a wrapped negative lap distance through; null and flag it.

    Live value: a zero-length fenix 8 lap recorded -4 cm, which the splits
    API returns as distance 42949672.0.
    """
    import json

    mock_garmin_client.get_activity_splits.return_value = {
        "activityId": 24687347098,
        "lapDTOs": [
            {"lapIndex": 4, "distance": 680.96, "duration": 301.797},
            {"lapIndex": 5, "distance": 42949672.0, "duration": 0.0},
        ],
    }

    result = await app_with_activity_management.call_tool(
        "get_activity_splits", {"activity_id": 24687347098}
    )

    data = json.loads(result[0][0].text)
    assert data["laps"][0]["distance_meters"] == 680.96
    assert "distance_invalid" not in data["laps"][0]
    assert "distance_meters" not in data["laps"][1]
    assert data["laps"][1]["distance_invalid"] is True
    assert data["laps"][1]["duration_seconds"] == 0.0


@pytest.mark.asyncio
async def test_delete_activity_requires_confirmation(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity.return_value = {
        "activityId": 12345678901,
        "activityName": "Morning Run",
        "activityTypeDTO": {"typeKey": "running"},
        "summaryDTO": {
            "startTimeLocal": "2024-01-15 07:00:00",
            "distance": 5000.0,
            "duration": 1800.0,
        },
    }

    result = await app_with_activity_management.call_tool(
        "delete_activity",
        {"activity_id": 12345678901},
    )

    data = json.loads(result[0][0].text)
    assert data["status"] == "needs_confirmation"
    assert data["activity"]["name"] == "Morning Run"
    mock_garmin_client.delete_activity.assert_not_called()


@pytest.mark.asyncio
async def test_delete_activity_with_confirm(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity.return_value = {
        "activityId": 12345678901,
        "activityName": "Morning Run",
        "activityTypeDTO": {"typeKey": "running"},
        "summaryDTO": {"startTimeLocal": "2024-01-15 07:00:00"},
    }
    mock_garmin_client.delete_activity.return_value = None

    result = await app_with_activity_management.call_tool(
        "delete_activity",
        {"activity_id": 12345678901, "confirm": True},
    )

    data = json.loads(result[0][0].text)
    assert data["status"] == "deleted"
    assert data["activity"]["activity_id"] == 12345678901
    mock_garmin_client.delete_activity.assert_called_once_with(12345678901)


@pytest.mark.asyncio
async def test_delete_activity_exception(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity.return_value = {"activityName": "Morning Run"}
    mock_garmin_client.delete_activity.side_effect = Exception("Garmin API error")

    result = await app_with_activity_management.call_tool(
        "delete_activity",
        {"activity_id": 12345678901, "confirm": True},
    )

    assert "Error deleting activity" in result[0][0].text
    assert "Garmin API error" in result[0][0].text


@pytest.mark.asyncio
async def test_get_activities_by_date_reads_the_type_list_once(
    app_with_activity_management, mock_garmin_client
):
    # Review on #575: the type list was downloaded again on every filtered call.
    mock_garmin_client.get_activity_types.return_value = _TYPES_WITH_SUBTYPES
    mock_garmin_client.connectapi.return_value = []
    for page in (0, 1):
        await app_with_activity_management.call_tool(
            "get_activities_by_date",
            {"start_date": "2026-12-14", "end_date": "2026-12-28",
             "activity_type": "strength_training", "page": page},
        )
    await app_with_activity_management.call_tool(
        "get_activities_by_date",
        {"start_date": "2026-12-14", "end_date": "2026-12-28", "activity_type": "running"},
    )
    assert mock_garmin_client.get_activity_types.call_count == 1


@pytest.mark.asyncio
async def test_get_activities_by_date_type_list_failure_is_not_cached(
    app_with_activity_management, mock_garmin_client
):
    mock_garmin_client.get_activity_types.side_effect = [Exception("down"), _TYPES_WITH_SUBTYPES]
    mock_garmin_client.connectapi.return_value = []
    args = {"start_date": "2026-12-14", "end_date": "2026-12-28", "activity_type": "strength_training"}
    await app_with_activity_management.call_tool("get_activities_by_date", args)
    await app_with_activity_management.call_tool("get_activities_by_date", args)
    params = mock_garmin_client.connectapi.call_args.kwargs["params"]
    assert params["activityType"] == "fitness_equipment"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, args", [
    ("get_activities", {}),
    ("get_activities_by_date", {"start_date": "2024-01-15", "end_date": "2024-01-15"}),
    ("get_activities_fordate", {"date": "2024-01-15"}),
])
async def test_activity_lists_give_local_and_gmt_start_times(
    app_with_activity_management, mock_garmin_client, tool, args
):
    timed = {
        "activityId": 1,
        "startTimeLocal": "2024-01-15 21:00:00",
        "startTimeGMT": "2024-01-16 02:00:00",
    }
    untimed = {"activityId": 2, "startTimeLocal": "2024-01-15 07:00:00"}
    activities = [timed, untimed]
    mock_garmin_client.get_activities.return_value = activities
    mock_garmin_client.connectapi.return_value = activities
    mock_garmin_client.get_activities_fordate.return_value = {
        "ActivitiesForDay": {"payload": activities}
    }

    result = await app_with_activity_management.call_tool(tool, args)

    first, second = json.loads(result[0][0].text)["activities"]
    assert first["start_time"] == "2024-01-15 21:00:00"
    assert first["start_time_gmt"] == "2024-01-16 02:00:00"
    assert "start_time_gmt" not in second
