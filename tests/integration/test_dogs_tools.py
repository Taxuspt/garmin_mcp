"""Integration tests for the dog tools."""
import json

import pytest
from mcp.server.fastmcp import FastMCP

from garmin_mcp import dogs

MOCK_DOGS = [
    {
        "id": 668589,
        "name": "Shira",
        "primaryBreed": {"id": 202, "name": "SAMOYED", "species": "dog"},
        "gender": "female",
        "weight": 21000,
        "birthdate": "2021-04-20",
        "status": "active",
        "profileImageUrl": "https://example.invalid/photo.png?X-Amz-Signature=abc",
    }
]


@pytest.fixture
def app_with_dogs(mock_garmin_client):
    dogs.configure(mock_garmin_client)
    app = FastMCP("Test Dogs")
    return dogs.register_tools(app)


def _text(result):
    return result[0][0].text


@pytest.mark.asyncio
async def test_get_dogs_curates_profiles(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dogs.return_value = MOCK_DOGS

    data = json.loads(_text(await app_with_dogs.call_tool("get_dogs", {})))

    assert data["count"] == 1
    dog = data["dogs"][0]
    assert dog["name"] == "Shira"
    assert dog["weight_kg"] == 21.0
    assert dog["primaryBreed"]["name"] == "SAMOYED"
    assert "profileImageUrl" not in dog
    mock_garmin_client.get_dogs.assert_called_once_with(None)


@pytest.mark.asyncio
async def test_get_dogs_empty(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dogs.return_value = []
    assert _text(await app_with_dogs.call_tool("get_dogs", {})) == "No dogs found"


@pytest.mark.asyncio
async def test_get_dogs_error(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dogs.side_effect = Exception("API Error")
    assert "Error retrieving dogs" in _text(await app_with_dogs.call_tool("get_dogs", {}))


@pytest.mark.asyncio
async def test_get_dog_stats_lifetime(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dog_lifetime_stats.return_value = {"countOfActivities": 3}

    data = json.loads(_text(await app_with_dogs.call_tool("get_dog_stats", {})))

    assert data["countOfActivities"] == 3
    mock_garmin_client.get_dog_stats.assert_not_called()


@pytest.mark.asyncio
async def test_get_dog_stats_range_defaults_to_all_dogs(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dogs.return_value = MOCK_DOGS
    mock_garmin_client.get_dog_stats.return_value = [{"date": "2026-12-20", "countOfActivities": 1}]

    result = await app_with_dogs.call_tool(
        "get_dog_stats", {"start_date": "2026-12-15", "end_date": "2026-12-21"}
    )

    assert json.loads(_text(result))[0]["countOfActivities"] == 1
    mock_garmin_client.get_dog_stats.assert_called_once_with([668589], "2026-12-15", "2026-12-21")


@pytest.mark.asyncio
async def test_get_dog_stats_needs_both_dates(app_with_dogs, mock_garmin_client):
    result = await app_with_dogs.call_tool("get_dog_stats", {"start_date": "2026-12-15"})
    assert "both start_date and end_date" in _text(result)


@pytest.mark.asyncio
async def test_get_dog_activities_filters_by_dog(app_with_dogs, mock_garmin_client):
    mock_garmin_client.garmin_connect_activities = "/activitylist-service/activities/search/activities"
    mock_garmin_client.connectapi.return_value = [
        {
            "activityId": 1,
            "activityName": "Walk with Shira",
            "activityType": {"typeKey": "walking"},
            "distance": 3000.0,
        }
    ]

    data = json.loads(
        _text(await app_with_dogs.call_tool("get_dog_activities", {"dog_id": 668589, "limit": 500}))
    )

    assert data["activities"][0]["name"] == "Walk with Shira"
    _, kwargs = mock_garmin_client.connectapi.call_args
    assert kwargs["params"] == {"hasDog": "true", "start": 0, "limit": 100, "dogProfileId": 668589}


@pytest.mark.asyncio
async def test_get_dog_activities_error(app_with_dogs, mock_garmin_client):
    mock_garmin_client.connectapi.side_effect = Exception("API Error")
    result = await app_with_dogs.call_tool("get_dog_activities", {})
    assert "Error retrieving dog activities" in _text(result)


@pytest.mark.asyncio
async def test_set_activity_dogs(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dogs.return_value = MOCK_DOGS
    mock_garmin_client.set_activity_dogs.return_value = None

    result = await app_with_dogs.call_tool(
        "set_activity_dogs", {"activity_id": 12345678901, "dog_ids": [668589, 668589]}
    )

    assert json.loads(_text(result))["dog_ids"] == [668589]
    mock_garmin_client.set_activity_dogs.assert_called_once_with(12345678901, [668589])


@pytest.mark.asyncio
async def test_set_activity_dogs_empty_list_removes_without_lookup(app_with_dogs, mock_garmin_client):
    result = await app_with_dogs.call_tool(
        "set_activity_dogs", {"activity_id": 12345678901, "dog_ids": []}
    )

    assert json.loads(_text(result))["message"] == "Dogs removed from activity"
    mock_garmin_client.get_dogs.assert_not_called()
    mock_garmin_client.set_activity_dogs.assert_called_once_with(12345678901, [])


@pytest.mark.asyncio
async def test_set_activity_dogs_rejects_unknown_dog(app_with_dogs, mock_garmin_client):
    mock_garmin_client.get_dogs.return_value = MOCK_DOGS

    result = await app_with_dogs.call_tool(
        "set_activity_dogs", {"activity_id": 12345678901, "dog_ids": [42]}
    )

    assert "Unknown dog id(s): [42]" in _text(result)
    mock_garmin_client.set_activity_dogs.assert_not_called()


@pytest.mark.asyncio
async def test_set_activity_dogs_error(app_with_dogs, mock_garmin_client):
    mock_garmin_client.set_activity_dogs.side_effect = Exception("API Error")
    result = await app_with_dogs.call_tool(
        "set_activity_dogs", {"activity_id": 12345678901, "dog_ids": []}
    )
    assert "Error updating activity dogs" in _text(result)
