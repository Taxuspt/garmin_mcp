"""
Integration tests for training module MCP tools

Tests training tools using FastMCP integration with mocked Garmin API responses.
"""
import pytest
from unittest.mock import Mock
from mcp.server.fastmcp import FastMCP
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

import json

from garmin_mcp import training
from tests.fixtures.garmin_responses import (
    MOCK_PROGRESS_SUMMARY,
    MOCK_HRV_DATA,
    MOCK_TRAINING_STATUS,
    MOCK_LACTATE_THRESHOLD,
    MOCK_LACTATE_THRESHOLD_RANGE,
    MOCK_CYCLING_FTP,
    MOCK_ENDURANCE_SCORE,
    MOCK_ACTIVITY_TYPES,
    MOCK_RUNNING_TOLERANCE_DAILY,
    MOCK_RUNNING_TOLERANCE_DAILY_TREND,
    MOCK_RUNNING_TOLERANCE_WEEKLY,
)


@pytest.fixture
def app_with_training(mock_garmin_client):
    """Create FastMCP app with training tools registered"""
    training.configure(mock_garmin_client)
    app = FastMCP("Test Training")
    app = training.register_tools(app)
    return app


@pytest.mark.asyncio
async def test_get_progress_summary_between_dates_tool(app_with_training, mock_garmin_client):
    """Test get_progress_summary_between_dates tool"""
    # Setup mock
    mock_garmin_client.get_progress_summary_between_dates.return_value = MOCK_PROGRESS_SUMMARY

    # Call tool
    result = await app_with_training.call_tool(
        "get_progress_summary_between_dates",
        {
            "start_date": "2024-01-08",
            "end_date": "2024-01-15",
            "metric": "duration"
        }
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_progress_summary_between_dates.assert_called_once_with(
        "2024-01-08", "2024-01-15", "duration"
    )


@pytest.mark.asyncio
async def test_get_hill_score_tool(app_with_training, mock_garmin_client):
    """Test get_hill_score tool"""
    # Setup mock
    hill_score = {
        "hillScore": 75,
        "dateRange": {"start": "2024-01-08", "end": "2024-01-15"}
    }
    mock_garmin_client.get_hill_score.return_value = hill_score

    # Call tool
    result = await app_with_training.call_tool(
        "get_hill_score",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_hill_score.assert_called_once_with("2024-01-08", "2024-01-15")


@pytest.mark.asyncio
async def test_get_endurance_score_tool(app_with_training, mock_garmin_client):
    """Test get_endurance_score tool with realistic API response"""
    # Setup mocks
    mock_garmin_client.get_endurance_score.return_value = MOCK_ENDURANCE_SCORE
    mock_garmin_client.get_activity_types.return_value = MOCK_ACTIVITY_TYPES

    # Reset the activity type cache to ensure fresh lookup
    training._activity_type_cache = None

    # Call tool
    result = await app_with_training.call_tool(
        "get_endurance_score",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify API was called correctly
    assert result is not None
    mock_garmin_client.get_endurance_score.assert_called_once_with("2024-01-08", "2024-01-15")

    # Parse the result and verify content
    data = json.loads(result[0][0].text)

    # Check period summary
    assert data["period_avg_score"] == 5631
    assert data["period_max_score"] == 5740

    # Check current score
    assert data["current_score"] == 5712
    assert data["current_date"] == "2024-01-15"
    assert data["classification"] == "intermediate"
    assert data["classification_id"] == 2

    # Check thresholds
    assert "thresholds" in data
    assert data["thresholds"]["trained"] == 5800
    assert data["thresholds"]["well_trained"] == 6500

    # Check contributors have activity type names
    assert "contributors" in data
    contributors = data["contributors"]
    assert len(contributors) == 4

    # Find the hiking contributor
    hiking_contributor = next(
        (c for c in contributors if c.get("activity_type") == "hiking"), None
    )
    assert hiking_contributor is not None
    assert hiking_contributor["contribution_percent"] == 5.49
    assert hiking_contributor["activity_type_id"] == 3

    # Find the yoga contributor
    yoga_contributor = next(
        (c for c in contributors if c.get("activity_type") == "yoga"), None
    )
    assert yoga_contributor is not None
    assert yoga_contributor["contribution_percent"] == 3.13

    # Check weekly breakdown exists
    assert "weekly_breakdown" in data
    assert len(data["weekly_breakdown"]) == 1
    week = data["weekly_breakdown"][0]
    assert week["week_start"] == "2024-01-08"
    assert week["avg_score"] == 5548
    assert week["max_score"] == 5561


@pytest.mark.asyncio
async def test_get_training_effect_tool(app_with_training, mock_garmin_client):
    """Test get_training_effect tool"""
    # Setup mock - get_training_effect uses get_activity internally
    activity_data = {
        "summaryDTO": {
            "trainingEffect": 3.5,
            "anaerobicTrainingEffect": 2.0,
            "trainingEffectLabel": "Highly Improving",
            "activityTrainingLoad": 150,
            "recoveryTime": 720,  # 12 hours in minutes
            "performanceCondition": 95,
        }
    }
    mock_garmin_client.get_activity.return_value = activity_data

    # Call tool
    result = await app_with_training.call_tool(
        "get_training_effect",
        {"activity_id": 12345678901}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_activity.assert_called_once_with(12345678901)
    data = json.loads(result[0][0].text)
    assert data["training_effect"] == 3.5
    assert data["aerobic_effect"] == 3.5
    assert data["anaerobic_effect"] == 2.0
    assert data["recovery_time_hours"] == 12.0
    assert data["source"] == "activity_details"


@pytest.mark.asyncio
async def test_get_hrv_data_tool(app_with_training, mock_garmin_client):
    """Test get_hrv_data tool"""
    # Setup mock
    mock_garmin_client.get_hrv_data.return_value = MOCK_HRV_DATA

    # Call tool
    result = await app_with_training.call_tool(
        "get_hrv_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_hrv_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_fitnessage_data_tool(app_with_training, mock_garmin_client):
    """Test get_fitnessage_data tool"""
    # Setup mock
    fitness_age = {
        "fitnessAge": 25,
        "chronologicalAge": 30,
        "vo2Max": 52.5,
        "date": "2024-01-15"
    }
    mock_garmin_client.get_fitnessage_data.return_value = fitness_age

    # Call tool
    result = await app_with_training.call_tool(
        "get_fitnessage_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_fitnessage_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_cycling_ftp_tool(app_with_training, mock_garmin_client):
    """Test get_cycling_ftp tool returns latest FTP data"""
    mock_garmin_client.get_cycling_ftp.return_value = MOCK_CYCLING_FTP

    result = await app_with_training.call_tool("get_cycling_ftp", {})

    assert result is not None
    mock_garmin_client.get_cycling_ftp.assert_called_once_with()

    data = json.loads(result[0][0].text)
    assert data["sport"] == "CYCLING"
    assert data["functional_threshold_power_watts"] == 294
    assert data["calendar_date"] == "2024-03-15T10:30:00.000"
    assert data["is_stale"] is False
    assert data["biometric_source_type"] == "CHANGE_LOG"


@pytest.mark.asyncio
async def test_request_reload_tool(app_with_training, mock_garmin_client):
    """Test request_reload tool"""
    # Setup mock
    reload_response = {"status": "success", "message": "Data reload requested"}
    mock_garmin_client.request_reload.return_value = reload_response

    # Call tool
    result = await app_with_training.call_tool(
        "request_reload",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.request_reload.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_training_status_tool(app_with_training, mock_garmin_client):
    """Test get_training_status tool returns training status"""
    # Setup mock
    mock_garmin_client.get_training_status.return_value = MOCK_TRAINING_STATUS

    # Call tool
    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_training_status.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_training_status_uses_tracker_readiness_when_reporting_device_is_not_primary(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
        {"deviceId": 200, "displayName": "Edge", "primaryDevice": False},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "200": {
                    "trainingStatus": "DETRAINING",
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": 0,
                        "dailyTrainingLoadChronic": 80,
                        "dailyAcuteChronicWorkloadRatio": 0,
                    },
                }
            }
        }
    }
    mock_garmin_client.get_training_readiness.return_value = [
        {"deviceId": 100, "calendarDate": "2026-10-09", "acuteLoad": 123}
    ]

    result = await app_with_training.call_tool(
        "get_training_status", {"date": "2026-10-09"}
    )

    data = json.loads(result[0][0].text)
    assert data["reporting_device_id"] == 200
    assert data["reporting_device_name"] == "Edge"
    assert data["acute_load"] == 123
    assert data["acute_load_source"] == "training_readiness"
    assert "chronic_load" not in data
    assert "load_ratio" not in data
    mock_garmin_client.get_devices.assert_called_once_with()
    mock_garmin_client.get_training_readiness.assert_called_once_with("2026-10-09")


@pytest.mark.asyncio
async def test_get_training_load_trend_omits_mismatched_ctl_and_uses_tracker_acute_load(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
        {"deviceId": 200, "displayName": "Edge", "primaryDevice": False},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "200": {
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": 0,
                        "dailyTrainingLoadChronic": 80,
                    }
                }
            }
        }
    }
    mock_garmin_client.get_training_readiness.return_value = [
        {"deviceId": 100, "calendarDate": "2026-10-09", "acuteLoad": 123}
    ]

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2026-10-09", "end_date": "2026-10-09"},
    )

    data = json.loads(result[0][0].text)
    entry = data["trend"][0]
    assert entry["reporting_device_id"] == 200
    assert entry["reporting_device_name"] == "Edge"
    assert entry["atl"] == 123
    assert entry["atl_source"] == "training_readiness"
    assert "ctl" not in entry
    assert "tsb" not in entry
    mock_garmin_client.get_devices.assert_called_once_with()
    mock_garmin_client.get_training_readiness.assert_called_once_with("2026-10-09")


@pytest.mark.asyncio
async def test_get_training_load_trend_reports_primary_tracker_loads(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "100": {
                    "deviceId": 100,
                    "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": 520,
                        "dailyTrainingLoadChronic": 410,
                        "dailyAcuteChronicWorkloadRatio": 1.27,
                        "acwrStatus": "HIGH",
                        "minTrainingLoadChronic": 330,
                        "maxTrainingLoadChronic": 610,
                    },
                }
            }
        }
    }

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2026-10-08", "end_date": "2026-10-09"},
    )

    data = json.loads(result[0][0].text)
    assert data["days_with_data"] == 2
    entry = data["trend"][-1]
    assert entry["date"] == "2026-10-09"
    assert entry["reporting_device_id"] == 100
    assert entry["atl"] == 520
    assert entry["ctl"] == 410
    assert entry["tsb"] == -110
    assert entry["acwr"] == 1.27
    assert entry["acwr_status"] == "HIGH"
    assert entry["optimal_chronic_load_min"] == 330
    assert entry["optimal_chronic_load_max"] == 610
    assert entry["training_status"] == "PRODUCTIVE_1"
    mock_garmin_client.get_training_readiness.assert_not_called()


def _dated_status(calendar_date, acute, chronic):
    return {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "100": {
                    "deviceId": 100,
                    "calendarDate": calendar_date,
                    "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": acute,
                        "dailyTrainingLoadChronic": chronic,
                    },
                }
            }
        }
    }


@pytest.mark.asyncio
async def test_get_training_load_trend_skips_stale_status_records(
    app_with_training, mock_garmin_client
):
    """A carried-over mostRecent record must not be relabelled as later days."""
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "primaryDevice": True},
    ]
    mock_garmin_client.get_training_status.return_value = _dated_status(
        "2024-01-10", 500, 400
    )

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2024-01-10", "end_date": "2024-01-13"},
    )

    data = json.loads(result[0][0].text)
    assert data["days_with_data"] == 1
    assert [e["date"] for e in data["trend"]] == ["2024-01-10"]
    assert data["trend"][0]["atl"] == 500
    assert data["trend"][0]["ctl"] == 400


@pytest.mark.asyncio
async def test_get_training_load_trend_keeps_days_with_own_records(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "primaryDevice": True},
    ]
    mock_garmin_client.get_training_status.side_effect = lambda d: _dated_status(
        f"{d}T00:00:00.0", 500 + int(d[-2:]), 400
    )

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2024-01-10", "end_date": "2024-01-12"},
    )

    data = json.loads(result[0][0].text)
    assert data["days_with_data"] == 3
    assert [e["date"] for e in data["trend"]] == [
        "2024-01-10", "2024-01-11", "2024-01-12"
    ]
    assert [e["atl"] for e in data["trend"]] == [510, 511, 512]


@pytest.mark.asyncio
async def test_get_training_load_trend_all_stale_reports_no_data(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "primaryDevice": True},
    ]
    mock_garmin_client.get_training_status.return_value = _dated_status(
        "2024-01-05", 500, 400
    )

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2024-01-10", "end_date": "2024-01-12"},
    )

    assert "No training load data found" in result[0][0].text


@pytest.fixture
def stale_edge_status(mock_garmin_client):
    """A bike computer's record from 2024-01-10 is returned for every later day."""
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
        {"deviceId": 200, "displayName": "Edge", "primaryDevice": False},
    ]
    record = _dated_status("2024-01-10", 5, 80)["mostRecentTrainingStatus"][
        "latestTrainingStatusData"
    ]["100"]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {"200": {**record, "deviceId": 200}}
        },
        "mostRecentVO2Max": {
            "generic": {"calendarDate": "2024-01-10", "vo2MaxValue": 50.0}
        },
    }


@pytest.mark.asyncio
async def test_get_training_load_trend_keeps_tracker_load_beside_stale_status(
    app_with_training, mock_garmin_client, stale_edge_status
):
    """The tracker's own load is dated, so another device's old record must not hide it."""
    loads = {"2024-01-11": 410, "2024-01-13": 430}
    mock_garmin_client.get_training_readiness.side_effect = lambda d: [
        {"deviceId": 100, "calendarDate": d, "acuteLoad": loads[d]}
    ] if d in loads else []

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2024-01-10", "end_date": "2024-01-13"},
    )

    trend = json.loads(result[0][0].text)["trend"]
    # The day of the Edge's record keeps it and says that the load is missing.
    assert trend[0]["training_status"] == "PRODUCTIVE_1"
    assert trend[0]["atl_source"] == "unavailable"
    # On later days only the tracker's load is current, and 01-12 has none.
    assert trend[1:] == [
        {"date": "2024-01-11", "atl_source": "training_readiness", "atl": 410},
        {"date": "2024-01-13", "atl_source": "training_readiness", "atl": 430},
    ]


@pytest.mark.asyncio
async def test_get_training_load_trend_reports_failed_tracker_load_beside_stale_status(
    app_with_training, mock_garmin_client, stale_edge_status
):
    mock_garmin_client.get_training_readiness.side_effect = Exception("API Error 403")

    result = await app_with_training.call_tool(
        "get_training_load_trend",
        {"start_date": "2024-01-11", "end_date": "2024-01-11"},
    )

    assert json.loads(result[0][0].text)["trend"] == [{
        "date": "2024-01-11",
        "readiness_error": "API Error 403",
        "atl_source": "unavailable",
        "atl_unavailable_reason": "readiness_unavailable",
    }]


@pytest.mark.asyncio
async def test_get_training_load_trend_description_uses_garmin_load_scale(
    app_with_training,
):
    """The tool must not tell the model to read Garmin loads as TrainingPeaks PMC."""
    tools = {tool.name: tool for tool in await app_with_training.list_tools()}
    description = tools["get_training_load_trend"].description

    assert "42-day" not in description
    assert "not comparable to TrainingPeaks" in description
    assert "acwr_status" in description


def _load_balance_record(device_id, aerobic_low, feedback, **extra):
    return {
        "deviceId": device_id,
        "calendarDate": "2026-10-09",
        "monthlyLoadAerobicLow": aerobic_low,
        "monthlyLoadAerobicLowTargetMin": 200,
        "monthlyLoadAerobicLowTargetMax": 600,
        "monthlyLoadAerobicHigh": 700,
        "monthlyLoadAerobicHighTargetMin": 300,
        "monthlyLoadAerobicHighTargetMax": 650,
        "monthlyLoadAnaerobic": 250,
        "monthlyLoadAnaerobicTargetMin": 100,
        "monthlyLoadAnaerobicTargetMax": 300,
        "trainingBalanceFeedbackPhrase": feedback,
        **extra,
    }


@pytest.mark.asyncio
async def test_get_training_load_balance_prefers_primary_tracker_over_first_record(
    app_with_training, mock_garmin_client
):
    """A secondary device that sorts first must not be reported as the athlete's load."""
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
        {"deviceId": 200, "displayName": "Edge", "primaryDevice": False},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {
                "200": _load_balance_record(200, 50, "AEROBIC_LOW_SHORTAGE"),
                "100": _load_balance_record(100, 400, "BALANCED"),
            }
        }
    }

    result = await app_with_training.call_tool(
        "get_training_load_balance", {"date": "2026-10-09"}
    )

    data = json.loads(result[0][0].text)
    assert data["load_device_id"] == 100
    assert data["load_device_name"] == "Forerunner"
    assert data["feedback"] == "BALANCED"
    assert data["aerobic_low"] == {
        "load": 400,
        "target_min": 200,
        "target_max": 600,
        "status": "within",
    }
    assert data["aerobic_high"]["status"] == "above"
    assert data["anaerobic"]["status"] == "within"


@pytest.mark.asyncio
async def test_get_training_load_balance_falls_back_to_primary_training_marker(
    app_with_training, mock_garmin_client
):
    """Without device discovery, keep Garmin's marker and still report provenance."""
    mock_garmin_client.get_devices.side_effect = Exception("devices unavailable")
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {
                "200": _load_balance_record(200, 50, "AEROBIC_LOW_SHORTAGE"),
                "100": _load_balance_record(
                    100, 400, "BALANCED", primaryTrainingDevice=True
                ),
            }
        }
    }

    result = await app_with_training.call_tool(
        "get_training_load_balance", {"date": "2026-10-09"}
    )

    data = json.loads(result[0][0].text)
    assert data["load_device_id"] == 100
    assert "load_device_name" not in data
    assert data["feedback"] == "BALANCED"


@pytest.mark.asyncio
async def test_get_training_load_balance_no_data(app_with_training, mock_garmin_client):
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingLoadBalance": {"metricsTrainingLoadBalanceDTOMap": None}
    }

    result = await app_with_training.call_tool(
        "get_training_load_balance", {"date": "2026-10-09"}
    )

    assert result[0][0].text == "No training load balance data found for 2026-10-09."


@pytest.mark.asyncio
async def test_get_training_status_preserves_status_when_readiness_fails(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
        {"deviceId": 200, "displayName": "Edge", "primaryDevice": False},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "200": {"trainingStatus": "DETRAINING"}
            }
        }
    }
    mock_garmin_client.get_training_readiness.side_effect = RuntimeError("timeout")

    result = await app_with_training.call_tool(
        "get_training_status", {"date": "2026-10-09"}
    )
    data = json.loads(result[0][0].text)
    assert data["training_status"] == "DETRAINING"
    assert "acute_load" not in data
    assert data["acute_load_source"] == "unavailable"
    assert data["acute_load_unavailable_reason"] == "readiness_unavailable"


@pytest.mark.asyncio
async def test_get_training_status_rejects_wrong_readiness_device_and_date(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "displayName": "Forerunner", "primaryDevice": True},
        {"deviceId": 200, "displayName": "Edge", "primaryDevice": False},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {"200": {"trainingStatus": "DETRAINING"}}
        }
    }
    mock_garmin_client.get_training_readiness.return_value = [
        {"deviceId": 200, "calendarDate": "2026-10-09", "acuteLoad": 999},
        {"deviceId": 100, "calendarDate": "2026-10-08", "acuteLoad": 888},
    ]

    result = await app_with_training.call_tool(
        "get_training_status", {"date": "2026-10-09"}
    )
    data = json.loads(result[0][0].text)
    assert data["training_status"] == "DETRAINING"
    assert "acute_load" not in data
    assert data["acute_load_source"] == "unavailable"
    assert data["acute_load_unavailable_reason"] == "readiness_device_or_date_mismatch"


@pytest.mark.asyncio
async def test_get_training_status_does_not_call_readiness_when_device_lookup_fails(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_devices.side_effect = RuntimeError("device endpoint unavailable")
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "200": {
                    "trainingStatus": "PRODUCTIVE",
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": 0,
                        "dailyTrainingLoadChronic": 80,
                    },
                }
            }
        }
    }

    result = await app_with_training.call_tool(
        "get_training_status", {"date": "2026-10-09"}
    )
    data = json.loads(result[0][0].text)
    assert data["training_status"] == "PRODUCTIVE"
    assert data["acute_load"] == 0
    assert data["chronic_load"] == 80
    mock_garmin_client.get_training_readiness.assert_not_called()


@pytest.mark.asyncio
async def test_get_training_status_skips_null_device_entries(
    app_with_training, mock_garmin_client
):
    """Test null device entries are skipped when selecting training status data."""
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "device-null": None,
                "device-valid": {
                    "calendarDate": "2026-08-24",
                    "trainingStatus": "PRODUCTIVE",
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": 250,
                    },
                },
            }
        },
        "mostRecentVO2Max": {
            "generic": {"vo2MaxValue": 52.5},
            "cycling": None,
        },
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {
                "device-null": None,
                "device-valid": {"monthlyLoadAerobicLow": 100},
            }
        },
    }

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2026-08-24"},
    )

    data = json.loads(result[0][0].text)
    assert data["date"] == "2026-08-24"
    assert data["training_status"] == "PRODUCTIVE"
    assert data["acute_load"] == 250
    assert data["vo2_max"] == 52.5
    assert data["monthly_load_aerobic_low"] == 100
    mock_garmin_client.get_training_status.assert_called_once_with("2026-08-24")


@pytest.mark.asyncio
async def test_get_training_status_skips_empty_device_entries(
    app_with_training, mock_garmin_client
):
    """Test empty device entries are skipped when selecting training status data."""
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "device-empty": {},
                "device-valid": {
                    "calendarDate": "2026-08-24",
                    "trainingStatus": "PRODUCTIVE",
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": 250,
                    },
                },
            }
        },
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {
                "device-empty": {},
                "device-valid": {"monthlyLoadAerobicLow": 100},
            }
        },
    }

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2026-08-24"},
    )

    data = json.loads(result[0][0].text)
    assert data["training_status"] == "PRODUCTIVE"
    assert data["acute_load"] == 250
    assert data["monthly_load_aerobic_low"] == 100
    mock_garmin_client.get_training_status.assert_called_once_with("2026-08-24")


@pytest.mark.asyncio
async def test_get_training_status_tolerates_all_null_device_maps(
    app_with_training, mock_garmin_client
):
    """Test training status output contains only the requested date when maps are null."""
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {"device-null": None},
        },
        "mostRecentVO2Max": {
            "generic": None,
            "cycling": None,
        },
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {"device-null": None},
        },
    }

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2026-08-24"},
    )

    assert json.loads(result[0][0].text) == {"date": "2026-08-24"}
    mock_garmin_client.get_training_status.assert_called_once_with("2026-08-24")


@pytest.mark.asyncio
async def test_get_training_status_tolerates_non_mapping_response(
    app_with_training, mock_garmin_client
):
    """Test truthy non-mapping training status responses are treated as empty."""
    mock_garmin_client.get_training_status.return_value = [None]

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2026-08-24"},
    )

    assert result[0][0].text == "No training status data found for 2026-08-24."
    mock_garmin_client.get_training_status.assert_called_once_with("2026-08-24")


@pytest.mark.asyncio
async def test_get_vo2max_trend_falls_back_to_profile(
    app_with_training, mock_garmin_client
):
    """Test current profile estimate is separate from unavailable history"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.return_value = {}
    mock_garmin_client.get_user_profile.return_value = {
        "userData": {"vo2MaxRunning": 28.0}
    }

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-14", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["data_points"] == 0
    assert data["first_vo2_max"] is None
    assert data["latest_vo2_max"] is None
    assert data["change"] is None
    assert data["trend"] == []
    assert data["current_vo2_max_estimate"] == {
        "vo2_max": 28.0,
        "sport": "running",
        "source": "get_user_profile",
    }
    assert "Historical VO2 max values were not available" in data["note"]
    assert mock_garmin_client.get_training_status.call_count == 2
    mock_garmin_client.connectapi.assert_called_once_with(
        "/metrics-service/metrics/maxmet/daily/2024-01-14/2024-01-15"
    )
    mock_garmin_client.get_max_metrics.assert_not_called()
    mock_garmin_client.get_fitnessage_data.assert_not_called()
    mock_garmin_client.get_user_profile.assert_called_once_with()


@pytest.mark.asyncio
async def test_get_vo2max_trend_uses_daily_metrics(
    app_with_training, mock_garmin_client
):
    """Test range metrics take precedence without daily training-status calls"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentVO2Max": {"generic": {"vo2MaxValue": 99.0}}
    }
    mock_garmin_client.connectapi.return_value = [
        {
            "generic": {
                "calendarDate": "2024-01-14",
                "vo2MaxValue": 27.5,
            }
        },
        {
            "generic": {
                "calendarDate": "2024-01-15",
                "vo2MaxValue": 28.0,
            }
        },
    ]

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-14", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["latest_vo2_max"] == 28.0
    assert data["change"] == 0.5
    assert data["sport"] == "running"
    assert data["trend"] == [
        {
            "date": "2024-01-14",
            "vo2_max": 27.5,
            "source": "get_max_metrics",
        },
        {
            "date": "2024-01-15",
            "vo2_max": 28.0,
            "source": "get_max_metrics",
        },
    ]
    mock_garmin_client.connectapi.assert_called_once_with(
        "/metrics-service/metrics/maxmet/daily/2024-01-14/2024-01-15"
    )
    mock_garmin_client.get_training_status.assert_not_called()
    mock_garmin_client.get_max_metrics.assert_not_called()
    mock_garmin_client.get_fitnessage_data.assert_not_called()
    mock_garmin_client.get_user_profile.assert_not_called()


@pytest.mark.asyncio
async def test_get_vo2max_trend_carries_forward_activity_day_values(
    app_with_training, mock_garmin_client
):
    """Test sparse max-metrics days match the chart by carrying values forward"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    # Garmin records max-metrics entries only on days with a VO2 max recompute.
    mock_garmin_client.connectapi.return_value = [
        {
            "generic": {
                "calendarDate": "2024-01-13",
                "vo2MaxValue": 48.0,
                "vo2MaxPreciseValue": 47.6,
            }
        },
        {
            "generic": {
                "calendarDate": "2024-01-15",
                "vo2MaxValue": 49.0,
                "vo2MaxPreciseValue": 48.7,
            }
        },
    ]
    mock_garmin_client.get_training_status.return_value = {}

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-12", "end_date": "2024-01-16"}
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "running"
    assert data["data_points"] == 4
    assert data["first_vo2_max"] == 47.6
    assert data["latest_vo2_max"] == 48.7
    # 01-16 is carried forward; the last recompute was 01-15.
    assert data["latest_measured_date"] == "2024-01-15"
    assert data["change"] == 1.1
    assert data["trend"] == [
        {"date": "2024-01-13", "vo2_max": 47.6, "source": "get_max_metrics"},
        {
            "date": "2024-01-14",
            "vo2_max": 47.6,
            "source": "get_max_metrics",
            "carried_forward": True,
        },
        {"date": "2024-01-15", "vo2_max": 48.7, "source": "get_max_metrics"},
        {
            "date": "2024-01-16",
            "vo2_max": 48.7,
            "source": "get_max_metrics",
            "carried_forward": True,
        },
    ]
    # Only the days missing from the range response trigger a status call.
    assert mock_garmin_client.get_training_status.call_count == 3


@pytest.mark.asyncio
async def test_get_vo2max_trend_prefers_training_status(
    app_with_training, mock_garmin_client
):
    """Test common historical data avoids extra fallback requests"""
    mock_garmin_client.get_training_status.side_effect = [
        {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 48.0}}},
        {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 48.5}}},
    ]

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-14", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["latest_vo2_max"] == 48.5
    assert data["sport"] == "running"
    assert all(point["source"] == "get_training_status" for point in data["trend"])
    assert mock_garmin_client.get_training_status.call_count == 2
    mock_garmin_client.get_max_metrics.assert_not_called()
    mock_garmin_client.get_fitnessage_data.assert_not_called()


@pytest.mark.asyncio
async def test_get_vo2max_trend_preserves_selected_cycling_from_mixed_payloads(
    app_with_training, mock_garmin_client
):
    """Test mixed payloads do not hide cycling after it becomes available first"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.side_effect = [
        {"mostRecentVO2Max": {"cycling": {"vo2MaxValue": 55.0}}},
        {
            "mostRecentVO2Max": {
                "generic": {"vo2MaxValue": 48.0},
                "cycling": {"vo2MaxValue": 56.0},
            }
        },
        {
            "mostRecentVO2Max": {
                "generic": {"vo2MaxValue": 48.5},
                "cycling": {"vo2MaxValue": 57.0},
            }
        },
    ]

    result = await app_with_training.call_tool(
        "get_vo2max_trend",
        {"start_date": "2024-01-13", "end_date": "2024-01-15", "sport": "cycling"},
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "cycling"
    assert data["change"] == 2.0
    assert data["trend"] == [
        {
            "date": "2024-01-13",
            "vo2_max": 55.0,
            "source": "get_training_status",
        },
        {
            "date": "2024-01-14",
            "vo2_max": 56.0,
            "source": "get_training_status",
        },
        {
            "date": "2024-01-15",
            "vo2_max": 57.0,
            "source": "get_training_status",
        },
    ]
    mock_garmin_client.get_max_metrics.assert_not_called()


@pytest.mark.asyncio
async def test_get_vo2max_trend_auto_ignores_isolated_cycling_point(
    app_with_training, mock_garmin_client
):
    """Test an isolated oldest point does not decide the sport for the interval"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.side_effect = [
        {"mostRecentVO2Max": {"cycling": {"vo2MaxValue": 55.0}}},
        {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 48.0}}},
        {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 48.5}}},
    ]

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "running"
    assert data["data_points"] == 2
    assert [point["vo2_max"] for point in data["trend"]] == [48.0, 48.5]


@pytest.mark.asyncio
async def test_get_vo2max_trend_uses_cycling_range_metrics(
    app_with_training, mock_garmin_client
):
    """Test cycling-only max metrics retain their sport and date"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = [
        {
            "cycling": {
                "calendarDate": "2024-01-15",
                "vo2MaxValue": 55.1,
            }
        }
    ]

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-15", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "cycling"
    assert data["trend"] == [
        {
            "date": "2024-01-15",
            "vo2_max": 55.1,
            "source": "get_max_metrics",
        }
    ]
    mock_garmin_client.get_training_status.assert_not_called()
    mock_garmin_client.get_max_metrics.assert_not_called()


@pytest.mark.asyncio
async def test_get_vo2max_trend_range_failure_does_not_retry_max_metrics_daily(
    app_with_training, mock_garmin_client
):
    """Test a failed range request falls back without amplifying that failure"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.side_effect = RuntimeError("API unavailable")
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentVO2Max": {"generic": {"vo2MaxValue": 48.0}}
    }

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-14", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "running"
    assert mock_garmin_client.get_training_status.call_count == 2
    mock_garmin_client.get_max_metrics.assert_not_called()


@pytest.mark.asyncio
async def test_get_vo2max_trend_uses_daily_max_metrics_for_older_clients(
    app_with_training, mock_garmin_client
):
    """Test clients without the range API keep the compatible daily fallback"""
    mock_garmin_client.garmin_connect_metrics_url = None
    mock_garmin_client.get_training_status.return_value = {}
    mock_garmin_client.get_max_metrics.return_value = [
        {"generic": {"vo2MaxValue": 48.0}}
    ]

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-15", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["latest_vo2_max"] == 48.0
    mock_garmin_client.connectapi.assert_not_called()
    mock_garmin_client.get_max_metrics.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_vo2max_trend_prefers_running_when_sport_coverage_is_tied(
    app_with_training, mock_garmin_client
):
    """Test equal sport coverage has a stable running-first tie break"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentVO2Max": {
            "generic": {"vo2MaxValue": 48.0},
            "cycling": {"vo2MaxValue": 55.0},
        }
    }

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-15", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "running"
    assert data["latest_vo2_max"] == 48.0


@pytest.mark.asyncio
async def test_get_vo2max_trend_no_history_avoids_daily_max_metrics_requests(
    app_with_training, mock_garmin_client
):
    """Test the 90-day no-history case uses one range max-metrics request"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.return_value = {}
    mock_garmin_client.get_user_profile.return_value = {
        "userData": {"vo2MaxRunning": 48.0}
    }

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-01", "end_date": "2024-03-30"}
    )

    data = json.loads(result[0][0].text)
    assert data["data_points"] == 0
    assert mock_garmin_client.get_training_status.call_count == 90
    assert mock_garmin_client.connectapi.call_count == 1
    mock_garmin_client.get_max_metrics.assert_not_called()
    mock_garmin_client.get_user_profile.assert_called_once_with()


@pytest.mark.asyncio
async def test_get_vo2max_trend_handles_endpoint_exception_and_missing_method(
    app_with_training, mock_garmin_client
):
    """Test daily errors and an unavailable max-metrics method reach the profile"""
    mock_garmin_client.garmin_connect_metrics_url = None
    mock_garmin_client.get_training_status.side_effect = RuntimeError("API unavailable")
    mock_garmin_client.get_max_metrics = None
    mock_garmin_client.get_user_profile.return_value = {
        "userData": {"vo2MaxCycling": 55.0}
    }

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-14", "end_date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["current_vo2_max_estimate"]["sport"] == "cycling"
    assert mock_garmin_client.get_training_status.call_count == 2


@pytest.mark.asyncio
async def test_get_lactate_threshold_tool_latest(app_with_training, mock_garmin_client):
    """Test get_lactate_threshold tool returns latest lactate threshold data"""
    # Setup mock with latest=True response format
    mock_garmin_client.get_lactate_threshold.return_value = MOCK_LACTATE_THRESHOLD

    # Call tool with no dates (gets latest)
    result = await app_with_training.call_tool(
        "get_lactate_threshold",
        {}
    )

    # Verify API call
    assert result is not None
    mock_garmin_client.get_lactate_threshold.assert_called_once_with(latest=True)

    # Verify output structure
    data = json.loads(result[0][0].text)
    assert abs(data["lactate_threshold_speed_mps"] - 3.888878) < 1e-6
    assert round(1000 / data["lactate_threshold_speed_mps"]) == 4 * 60 + 17
    assert data["lactate_threshold_heart_rate_bpm"] == 169
    assert data["functional_threshold_power_watts"] == 334
    assert data["sport"] == "RUNNING"
    assert data["power_to_weight"] == 4.575


@pytest.mark.asyncio
async def test_get_lactate_threshold_tool_range(app_with_training, mock_garmin_client):
    """Test get_lactate_threshold tool returns lactate threshold data for date range"""
    # Setup mock with date range response format
    mock_garmin_client.get_lactate_threshold.return_value = MOCK_LACTATE_THRESHOLD_RANGE

    # Call tool with date range
    result = await app_with_training.call_tool(
        "get_lactate_threshold",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify API call
    assert result is not None
    mock_garmin_client.get_lactate_threshold.assert_called_once_with(
        latest=False,
        start_date="2024-01-08",
        end_date="2024-01-15",
    )

    # Verify output structure
    data = json.loads(result[0][0].text)
    assert data["start_date"] == "2024-01-08"
    assert data["end_date"] == "2024-01-15"
    assert "speed_history" in data
    assert len(data["speed_history"]) == 3
    assert data["speed_history"][0]["date"] == "2024-01-08"
    assert abs(data["speed_history"][0]["speed_mps"] - 3.9166557) < 1e-6
    assert round(1000 / data["speed_history"][0]["speed_mps"]) == 4 * 60 + 15
    assert "heart_rate_history" in data
    assert len(data["heart_rate_history"]) == 3
    assert data["heart_rate_history"][-1] == {
        "date": "2024-01-15",
        "heart_rate_bpm": 169,
        "series": "running",
    }
    assert "power_history" in data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args",
    [{"start_date": "2024-01-08"}, {"end_date": "2024-01-15"}],
)
async def test_get_lactate_threshold_rejects_partial_range(
    app_with_training, mock_garmin_client, args
):
    """A single date must not silently fall back to the latest values."""
    result = await app_with_training.call_tool("get_lactate_threshold", args)

    assert "Provide both start_date and end_date" in result[0][0].text
    mock_garmin_client.get_lactate_threshold.assert_not_called()


# Error handling tests
@pytest.mark.asyncio
async def test_get_hrv_data_no_data(app_with_training, mock_garmin_client):
    """Test get_hrv_data tool when no data available"""
    # Setup mock to return None
    mock_garmin_client.get_hrv_data.return_value = None

    # Call tool
    result = await app_with_training.call_tool(
        "get_hrv_data",
        {"date": "2024-01-15"}
    )

    # Verify error message is returned
    assert result is not None


@pytest.mark.asyncio
async def test_get_training_effect_exception(app_with_training, mock_garmin_client):
    """Test get_training_effect tool when API raises exception"""
    # Setup mock to raise exception - get_training_effect uses get_activity internally
    mock_garmin_client.get_activity.side_effect = Exception("API Error")

    # Call tool
    result = await app_with_training.call_tool(
        "get_training_effect",
        {"activity_id": 12345678901}
    )

    # Verify error is handled gracefully
    assert result is not None
    assert "Error retrieving training effect data" in result[0][0].text


@pytest.mark.asyncio
async def test_get_training_effect_falls_back_to_activity_list_on_403(
    app_with_training, mock_garmin_client
):
    """HTTP 403 on activity details should still return list-search training effect."""
    mock_garmin_client.get_activity.side_effect = Exception(
        "HTTP error: API Error 403 - HTTP 403 Forbidden"
    )
    mock_garmin_client.garmin_connect_activities = (
        "/activitylist-service/activities/search/activities"
    )
    mock_garmin_client.connectapi.return_value = [
        {
            "activityId": 12345678901,
            "aerobicTrainingEffect": 3.2,
            "anaerobicTrainingEffect": 0.4,
            "aerobicTrainingEffectMessage": "IMPROVING_AEROBIC_BASE_8",
            "activityTrainingLoad": 140,
        }
    ]

    result = await app_with_training.call_tool(
        "get_training_effect",
        {"activity_id": 12345678901},
    )

    data = json.loads(result[0][0].text)
    assert data["source"] == "activity_list"
    assert data["training_effect"] == 3.2
    assert data["anaerobic_effect"] == 0.4
    assert data["training_load"] == 140


@pytest.mark.asyncio
async def test_get_training_effect_403_without_list_match(
    app_with_training, mock_garmin_client
):
    """If details 403 and the activity is not in recent search, surface the 403."""
    mock_garmin_client.get_activity.side_effect = Exception(
        "HTTP error: API Error 403 - HTTP 403 Forbidden"
    )
    mock_garmin_client.garmin_connect_activities = (
        "/activitylist-service/activities/search/activities"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_activities.return_value = []

    result = await app_with_training.call_tool(
        "get_training_effect",
        {"activity_id": 12345678901},
    )

    text = result[0][0].text
    assert "HTTP 403" in text
    assert "12345678901" in text


@pytest.mark.asyncio
async def test_get_training_status_includes_cycling_vo2_max(app_with_training, mock_garmin_client):
    """Test that cycling VO2 max fields are surfaced when present in API response."""
    mock_garmin_client.get_training_status.return_value = MOCK_TRAINING_STATUS

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2024-01-15"},
    )

    assert result is not None
    import json
    text = result[0][0].text if result and result[0] else str(result)
    try:
        data = json.loads(text)
        assert data.get("cycling_vo2_max") == 55.0
        assert data.get("cycling_vo2_max_precise") == 55.12
    except (json.JSONDecodeError, AttributeError):
        # Tool may return raw text; just check the values appear in output
        assert "55.0" in text or "55.12" in text


@pytest.mark.asyncio
async def test_get_running_tolerance_tool(app_with_training, mock_garmin_client):
    """Test get_running_tolerance tool converts meters to km and computes load_ratio"""
    mock_garmin_client.get_running_tolerance.return_value = MOCK_RUNNING_TOLERANCE_DAILY

    result = await app_with_training.call_tool(
        "get_running_tolerance",
        {"date": "2024-01-15"}
    )

    assert result is not None
    mock_garmin_client.get_running_tolerance.assert_called_once_with(
        "2024-01-15", "2024-01-15", aggregation="daily"
    )

    data = json.loads(result[0][0].text)
    assert data["date"] == "2024-01-15"
    assert data["tolerance_km"] == 34.0
    assert data["acute_load_km"] == 25.0
    assert data["distance_km"] == 22.0
    assert data["load_ratio"] == round(25000 / 22000, 2)
    assert data["feedback_phrase"] == "MEDIUM_LOAD"


@pytest.mark.asyncio
async def test_get_running_tolerance_empty_result_is_not_a_device_verdict(app_with_training, mock_garmin_client):
    """Test get_running_tolerance tool when the account/device has no Running Tolerance data"""
    mock_garmin_client.get_running_tolerance.return_value = []

    result = await app_with_training.call_tool(
        "get_running_tolerance",
        {"date": "2024-01-15"}
    )

    assert result is not None
    assert result[0][0].text.startswith("No running tolerance data found")
    assert "does not support" not in result[0][0].text


@pytest.mark.asyncio
async def test_get_running_tolerance_error(app_with_training, mock_garmin_client):
    """Test get_running_tolerance tool when the API raises an exception"""
    mock_garmin_client.get_running_tolerance.side_effect = Exception("API Error")

    result = await app_with_training.call_tool(
        "get_running_tolerance",
        {"date": "2024-01-15"}
    )

    assert result is not None
    assert "Error retrieving running tolerance data" in result[0][0].text


@pytest.mark.asyncio
async def test_get_running_tolerance_trend_daily_sorts_by_date(app_with_training, mock_garmin_client):
    """Test get_running_tolerance_trend sorts the unordered daily response"""
    mock_garmin_client.get_running_tolerance.return_value = MOCK_RUNNING_TOLERANCE_DAILY_TREND

    result = await app_with_training.call_tool(
        "get_running_tolerance_trend",
        {"start_date": "2024-01-15", "end_date": "2024-01-16", "aggregation": "daily"}
    )

    assert result is not None
    mock_garmin_client.get_running_tolerance.assert_called_once_with(
        "2024-01-15", "2024-01-16", aggregation="daily"
    )

    data = json.loads(result[0][0].text)
    assert data["aggregation"] == "daily"
    assert data["data_points"] == 2
    assert [p["date"] for p in data["trend"]] == ["2024-01-15", "2024-01-16"]
    assert data["first_tolerance_km"] == 34.0
    assert data["latest_tolerance_km"] == 34.5
    assert data["tolerance_change_km"] == 0.5
    assert data["trend"][0]["feedback_phrase"] == "MEDIUM_LOAD"
    assert "start_of_week" not in data["trend"][0]


@pytest.mark.asyncio
async def test_get_running_tolerance_trend_weekly_default(app_with_training, mock_garmin_client):
    """Test get_running_tolerance_trend defaults to weekly aggregation"""
    mock_garmin_client.get_running_tolerance.return_value = MOCK_RUNNING_TOLERANCE_WEEKLY

    result = await app_with_training.call_tool(
        "get_running_tolerance_trend",
        {"start_date": "2024-01-02", "end_date": "2024-01-15"}
    )

    assert result is not None
    mock_garmin_client.get_running_tolerance.assert_called_once_with(
        "2024-01-02", "2024-01-15", aggregation="weekly"
    )

    data = json.loads(result[0][0].text)
    assert data["aggregation"] == "weekly"
    week = data["trend"][0]
    assert week["start_of_week"] == "2024-01-02"
    assert week["end_of_week"] == "2024-01-08"
    assert week["week_index"] == 1900
    assert week["tolerance_km"] == 33.0
    assert week["acute_load_km"] == 26.0
    assert week["distance_km"] == 24.0
    assert "feedback_phrase" not in week


@pytest.mark.asyncio
async def test_get_running_tolerance_trend_empty_result_is_not_a_device_verdict(app_with_training, mock_garmin_client):
    """Test get_running_tolerance_trend when the account/device has no data"""
    mock_garmin_client.get_running_tolerance.return_value = []

    result = await app_with_training.call_tool(
        "get_running_tolerance_trend",
        {"start_date": "2024-01-01", "end_date": "2024-01-07"}
    )

    assert result is not None
    assert result[0][0].text.startswith("No running tolerance data found")
    assert "does not support" not in result[0][0].text


@pytest.mark.asyncio
async def test_get_running_tolerance_trend_error(app_with_training, mock_garmin_client):
    """Test get_running_tolerance_trend when the API raises an exception"""
    mock_garmin_client.get_running_tolerance.side_effect = Exception("API Error")

    result = await app_with_training.call_tool(
        "get_running_tolerance_trend",
        {"start_date": "2024-01-01", "end_date": "2024-01-07"}
    )

    assert result is not None
    assert "Error retrieving running tolerance trend" in result[0][0].text


@pytest.mark.asyncio
async def test_get_running_tolerance_trend_invalid_range(app_with_training, mock_garmin_client):
    """Test get_running_tolerance_trend rejects end_date before start_date"""
    result = await app_with_training.call_tool(
        "get_running_tolerance_trend",
        {"start_date": "2024-01-15", "end_date": "2024-01-01"}
    )

    assert result is not None
    assert "end_date must be on or after start_date" in result[0][0].text
    mock_garmin_client.get_running_tolerance.assert_not_called()


@pytest.mark.asyncio
async def test_get_running_tolerance_trend_daily_range_too_large(app_with_training, mock_garmin_client):
    """Test get_running_tolerance_trend enforces the 90-day cap for daily aggregation"""
    result = await app_with_training.call_tool(
        "get_running_tolerance_trend",
        {"start_date": "2024-01-01", "end_date": "2024-04-15", "aggregation": "daily"}
    )

    assert result is not None
    assert "Date range too large" in result[0][0].text
    mock_garmin_client.get_running_tolerance.assert_not_called()


@pytest.mark.asyncio
async def test_get_training_status_no_cycling_vo2_when_absent(app_with_training, mock_garmin_client):
    """Test that cycling VO2 fields are omitted when the cycling subkey is missing."""
    status_without_cycling = {
        "mostRecentVO2Max": {
            "generic": {"vo2MaxValue": 52.5, "vo2MaxPreciseValue": 52.47},
        },
    }
    mock_garmin_client.get_training_status.return_value = status_without_cycling

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2024-01-15"},
    )

    assert result is not None
    import json
    text = result[0][0].text if result and result[0] else str(result)
    try:
        data = json.loads(text)
        assert "cycling_vo2_max" not in data
        assert "cycling_vo2_max_precise" not in data
    except (json.JSONDecodeError, AttributeError):
        assert "cycling_vo2_max" not in text


@pytest.mark.asyncio
async def test_get_hrv_data_handles_null_summary(app_with_training, mock_garmin_client):
    """A null hrvSummary must not crash the tool.

    Garmin returns an explicit null for sections the user has no data in.
    `hrv_data.get("hrvSummary", {})` returns None in that case (the default
    only applies when the key is absent), so `summary.get("baseline", {})`
    raised "'NoneType' object has no attribute 'get'".
    """
    mock_garmin_client.get_hrv_data.return_value = {
        "hrvSummary": None,
        "sleepStartTimestampLocal": None,
    }

    result = await app_with_training.call_tool(
        "get_hrv_data",
        {"date": "2024-01-15"},
    )
    text = result[0][0].text
    assert "NoneType" not in text
    assert "Error" not in text


@pytest.mark.asyncio
async def test_get_progress_summary_handles_null_stats(app_with_training, mock_garmin_client):
    """A null `stats` block must not crash the tool.

    An empty range can come back with `stats` as an explicit null;
    `data.get("stats", {})` then returns None and `.items()` raised
    "'NoneType' object has no attribute 'items'".
    """
    mock_garmin_client.get_progress_summary_between_dates.return_value = [
        {"date": "2024-01-15", "stats": None}
    ]

    result = await app_with_training.call_tool(
        "get_progress_summary_between_dates",
        {"start_date": "2024-01-08", "end_date": "2024-01-15", "metric": "duration"},
    )
    text = result[0][0].text
    assert "NoneType" not in text
    assert "Error" not in text


@pytest.mark.asyncio
async def test_get_progress_summary_converts_calories_from_garmin_units(
    app_with_training, mock_garmin_client
):
    """Garmin's fitnessstats endpoint stores "calories" pre-scaled by ~4.19
    (verified against real activity kcal totals); the tool must undo that
    scaling so callers get true kcal, not the raw Garmin figure.

    Also covers count_of_activities: the raw field disagrees with the sum
    of per-type counts, so the tool recomputes it instead of passing it
    through; and the raw `date` field (which echoes today regardless of
    the queried range) must not appear in curated output.
    """
    mock_garmin_client.get_progress_summary_between_dates.return_value = [
        {
            "date": "2024-06-01",  # today, per Garmin's behavior -- must be dropped
            "countOfActivities": 1,  # disagrees with per-type counts below
            "stats": {
                "running": {
                    "calories": {
                        "count": 1,
                        "min": 3703.9776799999995,
                        "max": 3703.9776799999995,
                        "avg": 3703.9776799999995,
                        "sum": 3703.9776799999995,
                    }
                },
                "fitness_equipment": {
                    "calories": {
                        "count": 2,
                        "min": 276.54132,
                        "max": 1508.4071999999999,
                        "avg": 892.47426,
                        "sum": 1784.94852,
                    }
                },
            },
        }
    ]

    result = await app_with_training.call_tool(
        "get_progress_summary_between_dates",
        {"start_date": "2024-01-08", "end_date": "2024-01-15", "metric": "calories"},
    )
    data = json.loads(result[0][0].text)

    assert "date" not in data
    assert data["count_of_activities"] == 3  # 1 running + 2 fitness_equipment

    running = data["stats_by_activity_type"]["running"]
    assert running["sum"] == pytest.approx(884.0, abs=0.01)
    assert running["min"] == pytest.approx(884.0, abs=0.01)
    assert running["max"] == pytest.approx(884.0, abs=0.01)
    assert running["avg"] == pytest.approx(884.0, abs=0.01)

    equipment = data["stats_by_activity_type"]["fitness_equipment"]
    assert equipment["min"] == pytest.approx(66.0, abs=0.01)
    assert equipment["max"] == pytest.approx(360.0, abs=0.01)
    assert equipment["sum"] == pytest.approx(426.0, abs=0.01)


@pytest.mark.asyncio
async def test_get_progress_summary_leaves_non_calorie_metrics_unconverted(
    app_with_training, mock_garmin_client
):
    """The calorie unit fix must be scoped to metric="calories" only."""
    mock_garmin_client.get_progress_summary_between_dates.return_value = [
        {
            "date": "2024-06-01",
            "countOfActivities": 1,
            "stats": {
                "running": {
                    "duration": {
                        "count": 1,
                        "min": 4450.452,
                        "max": 4450.452,
                        "avg": 4450.452,
                        "sum": 4450.452,
                    }
                }
            },
        }
    ]

    result = await app_with_training.call_tool(
        "get_progress_summary_between_dates",
        {"start_date": "2024-01-08", "end_date": "2024-01-15", "metric": "duration"},
    )
    data = json.loads(result[0][0].text)

    assert data["stats_by_activity_type"]["running"]["sum"] == 4450.452
    assert data["count_of_activities"] == 1


@pytest.mark.asyncio
async def test_get_acclimation_returns_heat_data(app_with_training, mock_garmin_client):
    """Test get_acclimation returns curated heat/altitude acclimation data."""
    mock_garmin_client.get_max_metrics.return_value = [
        {
            "heatAltitudeAcclimation": {
                "calendarDate": "2024-07-15",
                "heatAcclimationPercentage": 72.5,
                "previousHeatAcclimationPercentage": 65.0,
                "heatTrend": "ACCLIMATIZED",
                "heatAcclimationDate": "2024-07-15",
                "altitudeAcclimation": 1200,
                "altitudeTrend": "INCREASING",
                "currentAltitude": 850,
            }
        }
    ]

    result = await app_with_training.call_tool(
        "get_acclimation",
        {"date": "2024-07-15"},
    )

    data = json.loads(result[0][0].text)
    assert data["date"] == "2024-07-15"
    assert data["heat_acclimation_percent"] == 72.5
    assert data["previous_heat_acclimation_percent"] == 65.0
    assert data["heat_trend"] == "ACCLIMATIZED"
    assert data["heat_acclimation_change"] == 7.5
    assert data["altitude_acclimation_meters"] == 1200
    assert data["altitude_trend"] == "INCREASING"
    mock_garmin_client.get_max_metrics.assert_called_once_with("2024-07-15")


@pytest.mark.asyncio
async def test_get_acclimation_no_data(app_with_training, mock_garmin_client):
    """Test get_acclimation handles missing heatAltitudeAcclimation."""
    mock_garmin_client.get_max_metrics.return_value = [
        {"generic": {"calendarDate": "2024-07-15", "vo2MaxValue": 48.0}}
    ]

    result = await app_with_training.call_tool(
        "get_acclimation",
        {"date": "2024-07-15"},
    )

    assert "No acclimation data" in result[0][0].text


@pytest.mark.asyncio
async def test_get_acclimation_exception(app_with_training, mock_garmin_client):
    """Test get_acclimation error handling."""
    mock_garmin_client.get_max_metrics.side_effect = Exception("API Error")

    result = await app_with_training.call_tool(
        "get_acclimation",
        {"date": "2024-07-15"},
    )

    assert "Error" in result[0][0].text


@pytest.mark.asyncio
async def test_hrv_trend_uses_reported_nightly_averages(app_with_training, mock_garmin_client):
    """Garmin's lastNightAvg drives both daily values and the period mean."""
    mock_garmin_client.get_hrv_data.side_effect = [
        {"hrvSummary": {"lastNightAvg": 54, "lastNight": 999, "weeklyAvg": 60}},
        {"hrvSummary": {"lastNightAvg": 70, "lastNight5MinHigh": 107}},
    ]
    result = await app_with_training.call_tool(
        "get_hrv_trend", {"start_date": "2026-09-04", "end_date": "2026-09-05"}
    )
    data = json.loads(result[0][0].text)
    assert data["days_with_data"] == 2
    assert [day["last_night_avg_hrv_ms"] for day in data["trend"]] == [54, 70]
    assert data["period_avg_hrv_ms"] == 62
    assert data["trend"][0]["weekly_avg_hrv_ms"] == 60
    assert data["trend"][1]["last_night_5min_high_hrv_ms"] == 107


@pytest.mark.asyncio
async def test_hrv_trend_averages_only_available_nights(app_with_training, mock_garmin_client):
    mock_garmin_client.get_hrv_data.side_effect = [
        {"hrvSummary": {"lastNightAvg": 54}},
        None,
        {"hrvSummary": {"lastNightAvg": None, "weeklyAvg": 60}},
        {"hrvSummary": None},
        {"hrvSummary": {"lastNightAvg": 71}},
    ]
    result = await app_with_training.call_tool(
        "get_hrv_trend", {"start_date": "2026-09-01", "end_date": "2026-09-05"}
    )
    data = json.loads(result[0][0].text)
    assert data["days_with_data"] == 3
    assert data["period_avg_hrv_ms"] == 62.5
    assert "last_night_avg_hrv_ms" not in data["trend"][1]


@pytest.mark.asyncio
async def test_hrv_trend_without_nightly_values(app_with_training, mock_garmin_client):
    mock_garmin_client.get_hrv_data.return_value = {"hrvSummary": {"weeklyAvg": 60}}
    result = await app_with_training.call_tool(
        "get_hrv_trend", {"start_date": "2026-09-05", "end_date": "2026-09-05"}
    )
    data = json.loads(result[0][0].text)
    assert data["period_avg_hrv_ms"] is None
    assert data["trend"] == [{"date": "2026-09-05", "weekly_avg_hrv_ms": 60}]


@pytest.mark.asyncio
async def test_get_training_status_handles_null_cycling_vo2(app_with_training, mock_garmin_client):
    """Garmin returns cycling=null when no cycling estimate exists."""
    import copy

    status_with_null_cycling = copy.deepcopy(MOCK_TRAINING_STATUS)
    status_with_null_cycling["mostRecentVO2Max"]["cycling"] = None
    mock_garmin_client.get_training_status.return_value = status_with_null_cycling

    result = await app_with_training.call_tool(
        "get_training_status",
        {"date": "2024-01-15"},
    )

    data = json.loads(result[0][0].text)
    assert data["vo2_max"] == 52.5
    assert "cycling_vo2_max" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize("status_map", [{}, None])
async def test_training_status_retains_monthly_load_without_status_snapshot(
    app_with_training, mock_garmin_client, status_map
):
    mock_garmin_client.get_devices.return_value = [
        {"deviceId": 100, "primaryDevice": True}, {"deviceId": 200},
    ]
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentTrainingStatus": {"latestTrainingStatusData": status_map},
        "mostRecentTrainingLoadBalance": {"metricsTrainingLoadBalanceDTOMap": {
            "200": {"deviceId": 200, "monthlyLoadAerobicLow": 999},
            "100": {
                "deviceId": 100,
                "monthlyLoadAerobicLow": 400,
                "monthlyLoadAerobicHigh": 700,
                "monthlyLoadAnaerobic": 250,
                "trainingBalanceFeedbackPhrase": "BALANCED",
            },
        }},
    }
    result = await app_with_training.call_tool("get_training_status", {"date": "2024-01-15"})
    data = json.loads(result[0][0].text)
    assert data["load_device_id"] == 100
    assert data["monthly_load_aerobic_low"] == 400
    assert data["monthly_load_aerobic_high"] == 700
    assert data["monthly_load_anaerobic"] == 250
    assert data["training_balance_feedback"] == "BALANCED"
    assert "reporting_device_id" not in data
    assert "load_unavailable_reason" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, method", [
    ("get_training_load_trend", "get_training_status"),
    ("get_hrv_trend", "get_hrv_data"),
    ("get_respiration_trend", "get_respiration_data"),
    ("get_vo2max_trend", "get_training_status"),
])
@pytest.mark.parametrize("status", [401, 429, 503])
async def test_training_trends_surface_upstream_request_failures(
    app_with_training, mock_garmin_client, tool, method, status
):
    """garminconnect 0.3.2 wraps API status errors as connection errors."""
    from garminconnect import GarminConnectConnectionError

    getattr(mock_garmin_client, method).side_effect = GarminConnectConnectionError(
        f"HTTP error: API Error {status} - failed request"
    )
    mock_garmin_client.garmin_connect_metrics_url = None
    result = await app_with_training.call_tool(
        tool, {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    text = result[0][0].text
    assert text.startswith("Error retrieving")
    assert str(status) in text
    getattr(mock_garmin_client, method).assert_called_once_with("2024-01-13")


@pytest.mark.asyncio
async def test_vo2_trend_stops_after_range_auth_failure(app_with_training, mock_garmin_client):
    from garminconnect import GarminConnectConnectionError

    mock_garmin_client.garmin_connect_metrics_url = "/metrics-service/metrics/maxmet/daily"
    mock_garmin_client.connectapi.side_effect = GarminConnectConnectionError("API Error 401 - expired")
    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    assert result[0][0].text.startswith("Error retrieving VO2 max data:")
    mock_garmin_client.get_training_status.assert_not_called()
    mock_garmin_client.get_user_profile.assert_not_called()


@pytest.mark.asyncio
async def test_vo2_trend_retains_measurement_dates_and_marks_carried_days(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.garmin_connect_metrics_url = "/metrics-service/metrics/maxmet/daily"
    mock_garmin_client.connectapi.return_value = [
        {"generic": {"calendarDate": "2024-01-13", "vo2MaxPreciseValue": 47.6}},
        {"generic": {"calendarDate": "2024-01-15", "vo2MaxPreciseValue": 48.7}},
    ]

    def status(date):
        return {"mostRecentVO2Max": {"generic": {
            "calendarDate": "2024-01-13" if date < "2024-01-15" else "2024-01-15",
            "vo2MaxPreciseValue": 47.6 if date < "2024-01-15" else 48.7,
        }}}

    mock_garmin_client.get_training_status.side_effect = status
    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-16"}
    )
    data = json.loads(result[0][0].text)
    assert data["data_points"] == 4  # counts displayed days, including carried values
    assert [point.get("carried_forward", False) for point in data["trend"]] == [False, True, False, True]
    assert [point["source"] for point in data["trend"]] == ["get_max_metrics"] * 4


@pytest.mark.asyncio
async def test_vo2_trend_carries_previous_measurement_into_requested_range(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.garmin_connect_metrics_url = "/metrics-service/metrics/maxmet/daily"
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.return_value = {"mostRecentVO2Max": {"cycling": {
        "calendarDate": "2024-01-10", "vo2MaxPreciseValue": 55.1,
    }}}
    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    data = json.loads(result[0][0].text)
    assert data["sport"] == "cycling"
    assert [point["date"] for point in data["trend"]] == ["2024-01-13", "2024-01-14", "2024-01-15"]
    assert all(point.get("carried_forward") is True for point in data["trend"])
    assert all(point["vo2_max"] == 55.1 for point in data["trend"])


@pytest.mark.asyncio
async def test_vo2_trend_reports_endpoint_failure_when_fallbacks_are_empty(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.garmin_connect_metrics_url = "/metrics-service/metrics/maxmet/daily"
    mock_garmin_client.connectapi.side_effect = RuntimeError("range unavailable")
    mock_garmin_client.get_training_status.return_value = {}
    mock_garmin_client.get_user_profile.return_value = {}
    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    assert result[0][0].text == "Error retrieving VO2 max data: range unavailable"


@pytest.mark.asyncio
async def test_vo2_trend_discloses_recovered_endpoint_failure(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.garmin_connect_metrics_url = "/metrics-service/metrics/maxmet/daily"
    mock_garmin_client.connectapi.side_effect = RuntimeError("range unavailable")
    mock_garmin_client.get_training_status.return_value = {
        "mostRecentVO2Max": {"generic": {"vo2MaxValue": 48}}
    }
    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    data = json.loads(result[0][0].text)
    assert data["latest_vo2_max"] == 48
    assert data["request_errors"] == [{"source": "get_max_metrics", "error": "range unavailable"}]


@pytest.mark.asyncio
async def test_training_load_trend_stops_after_device_auth_failure(
    app_with_training, mock_garmin_client
):
    from garminconnect import GarminConnectConnectionError

    mock_garmin_client.get_devices.side_effect = GarminConnectConnectionError("API Error 401 - expired")
    result = await app_with_training.call_tool(
        "get_training_load_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    assert result[0][0].text == "Error retrieving training load device data: API Error 401 - expired"
    mock_garmin_client.get_training_status.assert_not_called()


@pytest.mark.asyncio
async def test_training_load_trend_surfaces_readiness_rate_limit(
    app_with_training, mock_garmin_client
):
    from garminconnect import GarminConnectConnectionError

    mock_garmin_client.get_devices.return_value = [{"deviceId": 100, "primaryDevice": True}]
    mock_garmin_client.get_training_status.return_value = {"mostRecentTrainingStatus": {
        "latestTrainingStatusData": {"200": {"deviceId": 200}}
    }}
    mock_garmin_client.get_training_readiness.side_effect = GarminConnectConnectionError("API Error 429 - rate limited")
    result = await app_with_training.call_tool(
        "get_training_load_trend", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    assert result[0][0].text == "Error retrieving training load data for 2024-01-13: API Error 429 - rate limited"
    mock_garmin_client.get_training_readiness.assert_called_once_with("2024-01-13")


@pytest.mark.asyncio
async def test_vo2_trend_preserves_undated_sport_alongside_dated_sport(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.garmin_connect_metrics_url = None
    mock_garmin_client.get_training_status.side_effect = [
        {"mostRecentVO2Max": {
            "generic": {"vo2MaxValue": 48},
            "cycling": {"calendarDate": "2024-01-10", "vo2MaxValue": 55},
        }},
        {"mostRecentVO2Max": {"generic": {"vo2MaxValue": 48.5}}},
    ]
    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-13", "end_date": "2024-01-14"}
    )
    data = json.loads(result[0][0].text)
    assert data["sport"] == "running"
    assert [point["vo2_max"] for point in data["trend"]] == [48, 48.5]


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [None, {"lastNightAvg": 54}])
async def test_hrv_timeseries_preserves_summary_with_null_readings(
    app_with_training, mock_garmin_client, summary
):
    """Unmeasured readings do not discard the available HRV summary."""
    mock_garmin_client.get_hrv_data.return_value = {
        "hrvSummary": summary,
        "hrvReadings": None,
    }
    result = await app_with_training.call_tool(
        "get_hrv_data", {"date": "2024-01-15", "return_timeseries": True}
    )
    data = json.loads(result[0][0].text)
    assert data["date"] == "2024-01-15"
    assert data["hrv_readings"] == []
    assert data["readings_count"] == 0
    if summary:
        assert data["last_night_avg_hrv_ms"] == 54


@pytest.mark.asyncio
async def test_cycling_ftp_accepts_list_payload(app_with_training, mock_garmin_client):
    """garminconnect 0.3.2 declares the latest FTP endpoint may return a list."""
    mock_garmin_client.get_cycling_ftp.return_value = [MOCK_CYCLING_FTP]
    result = await app_with_training.call_tool("get_cycling_ftp", {})
    data = json.loads(result[0][0].text)
    assert data["functional_threshold_power_watts"] == MOCK_CYCLING_FTP["functionalThresholdPower"]
    assert data["sport"] == MOCK_CYCLING_FTP["sport"]


@pytest.mark.asyncio
async def test_hill_score_preserves_metrics_with_null_daily_scores(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_hill_score.return_value = {
        "hillScoreDTOList": None, "periodAvgScore": None, "maxScore": 74,
    }
    result = await app_with_training.call_tool(
        "get_hill_score", {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )
    data = json.loads(result[0][0].text)
    assert data["max_score"] == 74
    assert data["daily_scores"] == []
    assert "latest_date" not in data


@pytest.mark.asyncio
async def test_hill_score_selects_latest_calendar_date(
    app_with_training, mock_garmin_client
):
    """The latest score must not depend on upstream list order."""
    mock_garmin_client.get_hill_score.return_value = {
        "hillScoreDTOList": [
            {"calendarDate": "2024-01-08", "overallScore": 40},
            {"calendarDate": "2024-01-15", "overallScore": 55, "strengthScore": 60},
            {"calendarDate": "2024-01-10", "overallScore": 45},
        ]
    }
    result = await app_with_training.call_tool(
        "get_hill_score", {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )
    data = json.loads(result[0][0].text)
    assert data["latest_date"] == "2024-01-15"
    assert data["latest_overall_score"] == 55
    assert data["latest_strength_score"] == 60
    assert len(data["daily_scores"]) == 3


@pytest.mark.asyncio
async def test_get_endurance_score_handles_null_score_dto(app_with_training, mock_garmin_client):
    """A day without a score must not crash the tool.

    For days before the device computed an endurance score (and for today,
    until Garmin has computed it), Garmin answers with an explicit null
    `enduranceScoreDTO` and null period stats. `.get("enduranceScoreDTO", {})`
    returned None and the next `.get` raised "'NoneType' object has no attribute 'get'".
    """
    mock_garmin_client.get_endurance_score.return_value = {
        "userProfilePK": 1,
        "startDate": "2022-09-01",
        "endDate": "2022-09-01",
        "avg": None,
        "max": None,
        "groupMap": {"2022-08-29": None},
        "enduranceScoreDTO": None,
    }
    mock_garmin_client.get_activity_types.return_value = MOCK_ACTIVITY_TYPES
    training._activity_type_cache = None

    result = await app_with_training.call_tool(
        "get_endurance_score",
        {"start_date": "2022-09-01", "end_date": "2022-09-01"},
    )
    # The tool drops None fields, so a day without a score keeps only its dates.
    data = json.loads(result[0][0].text)
    assert "current_score" not in data
    assert data["start_date"] == "2022-09-01"
    assert data["weekly_breakdown"] == [{"week_start": "2022-08-29"}]


def _mixed_vo2_range():
    """Max-metrics range shaped like a runner who rides more often than runs.

    Mirrors the live 2026-08-01..10-26 response: per-day entries carry only the
    sport that recomputed, with running 41.0 -> 41.1 and cycling ending at 39.6.
    """
    return [
        {"generic": None, "cycling": {"calendarDate": "2024-01-12", "vo2MaxValue": 39.5, "vo2MaxPreciseValue": 39.7}},
        {"generic": {"calendarDate": "2024-01-13", "vo2MaxValue": 41.0, "vo2MaxPreciseValue": 41.0}, "cycling": None},
        {"generic": None, "cycling": {"calendarDate": "2024-01-14", "vo2MaxValue": 39.5, "vo2MaxPreciseValue": 39.7}},
        {"generic": {"calendarDate": "2024-01-15", "vo2MaxValue": 41.0, "vo2MaxPreciseValue": 41.1}, "cycling": None},
        {"generic": None, "cycling": {"calendarDate": "2024-01-16", "vo2MaxValue": 39.5, "vo2MaxPreciseValue": 39.6}},
    ]


@pytest.mark.asyncio
async def test_get_vo2max_trend_auto_prefers_running_over_more_cycling_days(
    app_with_training, mock_garmin_client
):
    """Test more frequent cycling recomputes do not hide the running series"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = _mixed_vo2_range()

    result = await app_with_training.call_tool(
        "get_vo2max_trend", {"start_date": "2024-01-12", "end_date": "2024-01-16"}
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "running"
    assert data["first_vo2_max"] == 41.0
    assert data["latest_vo2_max"] == 41.1
    assert [p["vo2_max"] for p in data["trend"]] == [41.0, 41.0, 41.1, 41.1]
    assert data["trend"][-1]["carried_forward"] is True


@pytest.mark.asyncio
async def test_get_vo2max_trend_selects_cycling_on_request(
    app_with_training, mock_garmin_client
):
    """Test sport=cycling returns the cycling series from the same payload"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = _mixed_vo2_range()

    result = await app_with_training.call_tool(
        "get_vo2max_trend",
        {"start_date": "2024-01-12", "end_date": "2024-01-16", "sport": "cycling"},
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "cycling"
    assert data["latest_vo2_max"] == 39.6
    assert [p.get("carried_forward", False) for p in data["trend"]] == [
        False, True, False, True, False,
    ]


@pytest.mark.asyncio
async def test_get_vo2max_trend_returns_both_series(
    app_with_training, mock_garmin_client
):
    """Test sport=both returns each series with its own summary"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = _mixed_vo2_range()

    result = await app_with_training.call_tool(
        "get_vo2max_trend",
        {"start_date": "2024-01-12", "end_date": "2024-01-16", "sport": "both"},
    )

    data = json.loads(result[0][0].text)
    assert data["sport"] == "both"
    assert "trend" not in data
    assert data["sports"]["running"]["latest_vo2_max"] == 41.1
    assert data["sports"]["running"]["data_points"] == 4
    assert data["sports"]["cycling"]["latest_vo2_max"] == 39.6
    assert data["sports"]["cycling"]["data_points"] == 5


@pytest.mark.asyncio
async def test_get_vo2max_trend_profile_fallback_respects_sport(
    app_with_training, mock_garmin_client
):
    """Test a cycling request does not report the running profile estimate"""
    mock_garmin_client.garmin_connect_metrics_url = (
        "/metrics-service/metrics/maxmet/daily"
    )
    mock_garmin_client.connectapi.return_value = []
    mock_garmin_client.get_training_status.return_value = {}
    mock_garmin_client.get_user_profile.return_value = {
        "userData": {"vo2MaxRunning": 41.0}
    }

    result = await app_with_training.call_tool(
        "get_vo2max_trend",
        {"start_date": "2024-01-14", "end_date": "2024-01-15", "sport": "cycling"},
    )

    assert result[0][0].text == (
        "No cycling VO2 max data found between 2024-01-14 and 2024-01-15."
    )


@pytest.mark.asyncio
async def test_get_vo2max_trend_rejects_unknown_sport(
    app_with_training, mock_garmin_client
):
    """Test an unsupported sport is rejected before any Garmin request"""
    with pytest.raises(Exception, match="Input should be 'auto', 'running'"):
        await app_with_training.call_tool(
            "get_vo2max_trend",
            {"start_date": "2024-01-14", "end_date": "2024-01-15", "sport": "swimming"},
        )
    mock_garmin_client.connectapi.assert_not_called()


# Power zones (#524)
POWER_ZONES = [
    {
        "sport": "CYCLING",
        "functionalThresholdPower": 250,
        "zone1Floor": 0,
        "zone2Floor": 138,
        "zone3Floor": 188,
        "zone4Floor": 225,
        "zone5Floor": 263,
        "zone6Floor": 300,
        "zone7Floor": 375,
        "userProfilePk": 123,
        "changeState": "UNCHANGED",
    },
    {
        "sport": "RUNNING",
        "functionalThresholdPower": 300,
        "zone1Floor": 0,
        "zone2Floor": 165,
        "zone3Floor": 225,
        "zone4Floor": 270,
        "zone5Floor": 315,
        "userProfilePk": 123,
    },
]
NEW_FLOORS = [0, 140, 190, 228, 266, 304, 380]


def _text(result):
    return result[0][0].text


@pytest.mark.asyncio
async def test_get_power_zones_all_sports(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool("get_power_zones", {})

    assert json.loads(_text(result)) == POWER_ZONES
    mock_garmin_client.get_power_zones.assert_called_once_with()


@pytest.mark.asyncio
async def test_get_power_zones_one_sport(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones_for_sport.return_value = POWER_ZONES[0]

    result = await app_with_training.call_tool("get_power_zones", {"sport": "cycling"})

    assert json.loads(_text(result)) == POWER_ZONES[0]
    mock_garmin_client.get_power_zones_for_sport.assert_called_once_with("CYCLING")
    mock_garmin_client.get_power_zones.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{}, {"sport": "cycling"}])
async def test_get_power_zones_empty(app_with_training, mock_garmin_client, arguments):
    mock_garmin_client.get_power_zones.return_value = []
    mock_garmin_client.get_power_zones_for_sport.return_value = {}

    result = await app_with_training.call_tool("get_power_zones", arguments)

    assert "No power zones found" in _text(result)


@pytest.mark.asyncio
async def test_get_power_zones_exception(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.side_effect = Exception("API Error")

    result = await app_with_training.call_tool("get_power_zones", {})

    assert "Error retrieving power zones" in _text(result)


@pytest.mark.asyncio
async def test_set_power_zones_preview_does_not_write(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones", {"sport": "cycling", "functional_threshold_power": 255}
    )

    data = json.loads(_text(result))
    assert data["status"] == "needs_confirmation"
    assert data["sport"] == "CYCLING"
    assert data["before"]["functionalThresholdPower"] == 250
    assert data["after"]["functionalThresholdPower"] == 255
    assert data["after"]["zone_floors"] == data["before"]["zone_floors"]
    assert "note" in data
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_confirm_sends_full_list_and_verifies(
    app_with_training, mock_garmin_client
):
    saved = {
        **POWER_ZONES[0],
        "functionalThresholdPower": 255,
        **{f"zone{i}Floor": floor for i, floor in enumerate(NEW_FLOORS, start=1)},
    }
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, [saved, POWER_ZONES[1]]]
    mock_garmin_client.update_power_zones.return_value = None

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "Cycling",
            "functional_threshold_power": 255,
            "zone_floors": NEW_FLOORS,
            "confirm": True,
        },
    )

    data = json.loads(_text(result))
    assert data["status"] == "success"
    assert data["verified"] is True
    assert data["write_committed"] is True
    assert data["saved_configuration"] == saved
    mock_garmin_client.update_power_zones.assert_called_once()
    (payload,) = mock_garmin_client.update_power_zones.call_args.args
    # Every profile read is sent back, with only the target sport replaced.
    assert payload == [{**saved, "changeState": "CHANGED"}, POWER_ZONES[1]]
    assert payload[0]["userProfilePk"] == 123
    # The source object read from Garmin is not mutated.
    assert POWER_ZONES[0]["functionalThresholdPower"] == 250


@pytest.mark.asyncio
async def test_set_power_zones_floors_only_preserves_ftp(app_with_training, mock_garmin_client):
    running_floors = [0, 170, 230, 275, 320]
    saved = {**POWER_ZONES[1], **{f"zone{i}Floor": f for i, f in enumerate(running_floors, 1)}}
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, [POWER_ZONES[0], saved]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "running", "zone_floors": running_floors, "confirm": True},
    )

    assert json.loads(_text(result))["verified"] is True
    (payload,) = mock_garmin_client.update_power_zones.call_args.args
    # changeState is set even when Garmin's GET omitted it, as for HR zones.
    assert payload == [POWER_ZONES[0], {**saved, "changeState": "CHANGED"}]


@pytest.mark.asyncio
async def test_set_power_zones_unknown_sport_lists_available(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones", {"sport": "swimming", "functional_threshold_power": 200}
    )

    text = _text(result)
    assert "No power-zone profile found for sport SWIMMING" in text
    assert "CYCLING, RUNNING" in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,error",
    [
        ({"zone_floors": [0, 140, 130, 228, 266, 304, 380]}, "strictly increasing"),
        ({"zone_floors": [0, 140, 140, 228, 266, 304, 380]}, "strictly increasing"),
        ({"zone_floors": [0, 140, 190, 228, 266]}, "exactly 7 values"),
        ({"zone_floors": [0, 140, 190, 228, 266, 304, 3500]}, "from 0 to 3000"),
        ({"functional_threshold_power": 29}, "from 30 to 2000"),
        ({"functional_threshold_power": 2001}, "from 30 to 2000"),
        ({"sport": "cyc1ing", "functional_threshold_power": 250}, "Garmin sport key"),
    ],
)
async def test_set_power_zones_rejects_invalid_input(
    app_with_training, mock_garmin_client, arguments, error
):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones", {"sport": "cycling", "confirm": True, **arguments}
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert error in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_requires_an_update(app_with_training, mock_garmin_client):
    result = await app_with_training.call_tool(
        "set_power_zones", {"sport": "cycling", "confirm": True}
    )

    assert "No fields to update" in _text(result)
    mock_garmin_client.get_power_zones.assert_not_called()
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_unchanged_values_do_not_write(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 250, "confirm": True},
    )

    assert json.loads(_text(result))["status"] == "no_change"
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("error, committed", [
    (GarminConnectConnectionError("API Error 503 - gateway failed"), "unknown"),
    (GarminConnectConnectionError("API Error 400 - invalid zones"), False),
])
async def test_set_power_zones_update_failure_is_tracked(
    app_with_training, mock_garmin_client, error, committed
):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES
    mock_garmin_client.update_power_zones.side_effect = error

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "error"
    assert data["tool"] == "set_power_zones"
    assert data["stage"] == "garmin_request"
    assert data["write_committed"] == committed
    assert data["correlation_id"]
    mock_garmin_client.get_power_zones.assert_called_once()


@pytest.mark.asyncio
async def test_set_power_zones_lookup_failure_reports_no_write(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.side_effect = GarminConnectAuthenticationError("expired")

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    data = json.loads(_text(result))
    assert data["write_committed"] is False
    assert data["stage"] == "auth_refresh"
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_readback_mismatch_is_uncertain(app_with_training, mock_garmin_client):
    # Garmin accepted the write but still reports the old FTP.
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, POWER_ZONES]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "success"
    assert data["write_committed"] is True
    assert data["verified"] is False
    assert data["submitted"]["functionalThresholdPower"] == 255
    assert data["saved"]["functionalThresholdPower"] == 250
    mock_garmin_client.update_power_zones.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("running_readback", [
    None,
    {**POWER_ZONES[1], "functionalThresholdPower": 0, "zone2Floor": 1},
])
async def test_set_power_zones_other_sport_changed_is_uncertain(
    app_with_training, mock_garmin_client, running_readback
):
    saved = {**POWER_ZONES[0], "functionalThresholdPower": 255}
    readback = [saved] + ([running_readback] if running_readback else [])
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, readback]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    data = json.loads(_text(result))
    assert data["write_committed"] is True
    assert data["verified"] is False
    change = data["other_sport_changes"]["RUNNING"]
    assert change["before"]["functionalThresholdPower"] == 300
    if running_readback is None:
        assert change["saved"] is None
    else:
        assert change["saved"]["functionalThresholdPower"] == 0


@pytest.mark.asyncio
async def test_set_power_zones_ftp_only_reports_garmin_floor_changes(
    app_with_training, mock_garmin_client
):
    # Garmin may recompute floors from the new FTP; that is not a failed write.
    saved = {
        **POWER_ZONES[0],
        "functionalThresholdPower": 255,
        **{f"zone{i}Floor": floor for i, floor in enumerate(NEW_FLOORS, start=1)},
    }
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, [saved, POWER_ZONES[1]]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    data = json.loads(_text(result))
    assert data["verified"] is True
    assert data["floor_changes"]["saved"] == NEW_FLOORS
    assert data["floor_changes"]["submitted"] == [0, 138, 188, 225, 263, 300, 375]


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [None, {"unexpected": "shape"}])
async def test_set_power_zones_bad_initial_read_is_not_input_error(
    app_with_training, mock_garmin_client, initial
):
    mock_garmin_client.get_power_zones.return_value = initial

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    text = _text(result)
    assert not text.startswith("Invalid power-zone settings")
    data = json.loads(text)
    assert data["status"] == "error"
    assert data["write_committed"] is False
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("readback", [
    GarminConnectTooManyRequestsError("rate limited"),
    [POWER_ZONES[1]],
    {"unexpected": "shape"},
])
async def test_set_power_zones_readback_failure_reports_committed(
    app_with_training, mock_garmin_client, readback
):
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, readback]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 255, "confirm": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "success"
    assert data["write_committed"] is True
    assert data["verified"] is False
    assert data["confirmation_error"]
    assert data["submitted_configuration"]["functionalThresholdPower"] == 255
    mock_garmin_client.update_power_zones.assert_called_once()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_preview(app_with_training, mock_garmin_client):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 275, "scale_floors": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "needs_confirmation"
    # 275/250 = 1.1 applied to the saved floors [0, 138, 188, 225, 263, 300, 375]
    assert data["after"]["functionalThresholdPower"] == 275
    assert data["after"]["zone_floors"] == [0, 152, 207, 248, 289, 330, 413]
    assert "scale" in data["note"].lower()
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_confirm_writes_scaled(app_with_training, mock_garmin_client):
    saved = {
        **POWER_ZONES[0],
        "functionalThresholdPower": 275,
        "zone2Floor": 152,
        "zone3Floor": 207,
        "zone4Floor": 248,
        "zone5Floor": 289,
        "zone6Floor": 330,
        "zone7Floor": 413,
    }
    mock_garmin_client.get_power_zones.side_effect = [POWER_ZONES, [saved, POWER_ZONES[1]]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 275,
            "scale_floors": True,
            "confirm": True,
        },
    )

    data = json.loads(_text(result))
    assert data["status"] == "success"
    assert data["verified"] is True
    assert data["before"]["functionalThresholdPower"] == 250
    (payload,) = mock_garmin_client.update_power_zones.call_args.args
    assert payload[0]["functionalThresholdPower"] == 275
    assert payload[0]["zone2Floor"] == 152
    assert payload[0]["zone7Floor"] == 413
    assert payload[0]["changeState"] == "CHANGED"
    assert payload[1] == POWER_ZONES[1]
    assert mock_garmin_client.get_power_zones.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,expected",
    [
        ({"scale_floors": True}, "needs functional_threshold_power"),
        (
            {
                "functional_threshold_power": 275,
                "zone_floors": [0, 152, 207, 248, 289, 330, 413],
                "scale_floors": True,
            },
            "not both",
        ),
    ],
)
async def test_set_power_zones_scale_floors_input_errors(
    app_with_training, mock_garmin_client, arguments, expected
):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones", {"sport": "cycling", "confirm": True, **arguments}
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert expected in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_without_saved_ftp(app_with_training, mock_garmin_client):
    no_ftp = [
        {k: v for k, v in POWER_ZONES[0].items() if k != "functionalThresholdPower"}
    ]
    mock_garmin_client.get_power_zones.return_value = no_ftp

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 275,
            "scale_floors": True,
            "confirm": True,
        },
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert "no usable functionalThresholdPower" in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_rounds_half_up(
    app_with_training, mock_garmin_client
):
    # ratio 125/250 = 0.5: exact .5 boundaries round half-up
    # (101 -> 50.5 -> 51, 225 -> 112.5 -> 113), never to even.
    tight = {**POWER_ZONES[0], "zone2Floor": 100, "zone3Floor": 101}
    mock_garmin_client.get_power_zones.return_value = [tight, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 125, "scale_floors": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "needs_confirmation"
    assert data["after"]["zone_floors"] == [0, 50, 51, 113, 132, 150, 188]
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_bump_keeps_strictly_increasing(
    app_with_training, mock_garmin_client
):
    # ratio 30/250 = 0.12 rounds 100 and 101 to the same watt (12);
    # the bump keeps the written floors strictly increasing.
    tight = {**POWER_ZONES[0], "zone2Floor": 100, "zone3Floor": 101}
    mock_garmin_client.get_power_zones.return_value = [tight, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 30, "scale_floors": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "needs_confirmation"
    assert data["after"]["zone_floors"] == [0, 12, 13, 27, 32, 36, 45]
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_unchanged_ftp_is_no_change(
    app_with_training, mock_garmin_client
):
    mock_garmin_client.get_power_zones.return_value = POWER_ZONES

    result = await app_with_training.call_tool(
        "set_power_zones",
        {"sport": "cycling", "functional_threshold_power": 250, "scale_floors": True},
    )

    data = json.loads(_text(result))
    assert data["status"] == "no_change"
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_out_of_range(app_with_training, mock_garmin_client):
    # ratio 2000/250 = 8 pushes zone7 to 3040 W, past the 3000 W cap.
    high = {**POWER_ZONES[0], "zone7Floor": 380}
    mock_garmin_client.get_power_zones.return_value = [high, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 2000,
            "scale_floors": True,
            "confirm": True,
        },
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert "exceed 3000 W" in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_rejects_flat_saved_floors(
    app_with_training, mock_garmin_client
):
    # An unset profile (all-zero floors) must be rejected: bumping would
    # fabricate 0, 1, 2, ... watts instead of scaling anything meaningful.
    flat = {**POWER_ZONES[0], **{f"zone{zone}Floor": 0 for zone in range(1, 8)}}
    mock_garmin_client.get_power_zones.return_value = [flat, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 275,
            "scale_floors": True,
            "confirm": True,
        },
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert "not strictly increasing" in text
    assert "pass zone_floors explicitly" in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_rejects_decreasing_saved_floors(
    app_with_training, mock_garmin_client
):
    # zone5 below zone4: scaling preserves the inversion, so reject instead
    # of writing fabricated floors.
    decreasing = {**POWER_ZONES[0], "zone5Floor": 200}
    mock_garmin_client.get_power_zones.return_value = [decreasing, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 275,
            "scale_floors": True,
            "confirm": True,
        },
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert "not strictly increasing" in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_rejects_flat_pair_mid_list(
    app_with_training, mock_garmin_client
):
    # Two equal floors deeper in the list: the check must scan every pair,
    # not just the first one.
    flat_pair = {**POWER_ZONES[0], "zone4Floor": 188}
    mock_garmin_client.get_power_zones.return_value = [flat_pair, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 275,
            "scale_floors": True,
            "confirm": True,
        },
    )

    text = _text(result)
    assert "Invalid power-zone settings" in text
    assert "not strictly increasing" in text
    mock_garmin_client.update_power_zones.assert_not_called()


@pytest.mark.asyncio
async def test_set_power_zones_scale_floors_single_zone_profile_scales(
    app_with_training, mock_garmin_client
):
    # A one-floor profile has no neighbouring pair to compare: scaling the
    # single floor must still work.
    single = {
        k: v
        for k, v in POWER_ZONES[0].items()
        if k == "zone1Floor" or not k.startswith("zone")
    }
    single["zone1Floor"] = 100
    mock_garmin_client.get_power_zones.return_value = [single, POWER_ZONES[1]]

    result = await app_with_training.call_tool(
        "set_power_zones",
        {
            "sport": "cycling",
            "functional_threshold_power": 200,
            "scale_floors": True,
        },
    )

    data = json.loads(_text(result))
    assert data["status"] == "needs_confirmation"
    # 200/250 = 0.8 applied to the single saved floor [100]
    assert data["after"]["zone_floors"] == [80]
    mock_garmin_client.update_power_zones.assert_not_called()
