"""
Integration tests for health_wellness module MCP tools

Tests all 22 health and wellness tools using FastMCP integration with mocked Garmin API responses.
"""
import datetime
import json
from zoneinfo import ZoneInfo

import pytest
from unittest.mock import Mock
from mcp.server.fastmcp import FastMCP
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garmin_mcp import health_wellness
from tests.fixtures.garmin_responses import (
    MOCK_STATS,
    MOCK_USER_SUMMARY,
    MOCK_BODY_COMPOSITION,
    MOCK_STEPS_DATA,
    MOCK_DAILY_STEPS,
    MOCK_TRAINING_READINESS,
    MOCK_BODY_BATTERY,
    MOCK_BODY_BATTERY_EVENTS,
    MOCK_BLOOD_PRESSURE,
    MOCK_FLOORS,
    MOCK_RHR_DAY,
    MOCK_HEART_RATES,
    MOCK_HYDRATION_DATA,
    MOCK_SLEEP_DATA,
    MOCK_STRESS_DATA,
    MOCK_RESPIRATION_DATA,
    MOCK_SPO2_DATA,
    MOCK_LIFESTYLE_LOGGING_DATA,
    MOCK_WEEKLY_STEPS,
    MOCK_WEEKLY_STRESS,
    MOCK_WEEKLY_INTENSITY_MINUTES,
    MOCK_MORNING_TRAINING_READINESS,
)


@pytest.fixture
def app_with_health_wellness(mock_garmin_client):
    """Create FastMCP app with health_wellness tools registered"""
    health_wellness.configure(mock_garmin_client)
    app = FastMCP("Test Health Wellness")
    app = health_wellness.register_tools(app)
    return app


@pytest.mark.asyncio
async def test_get_stats_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_stats tool returns daily activity stats"""
    # Setup mock
    mock_garmin_client.get_stats.return_value = MOCK_STATS

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_stats",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_stats.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_stats_range_tool(app_with_health_wellness, mock_garmin_client):
    """Curates calories + steps into one per-day entry and flags today as partial.

    Response shapes mirror what Garmin's /usersummary-service/stats/daily
    actually returns: one CALORIES call and one STEPS call, each with a
    "values" list keyed by calendarDate; a day with no device data (e.g. a
    future date) is simply absent from that list rather than null/zeroed.
    """
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    yesterday = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
    calories_resp = {
        "values": [
            {
                "calendarDate": yesterday,
                "values": {"restingCalories": 2081, "totalCalories": 2656, "activeCalories": 575},
            },
            {
                "calendarDate": today,
                "values": {"restingCalories": 1393, "totalCalories": 1900, "activeCalories": 507},
            },
        ]
    }
    steps_resp = {
        "values": [
            {"calendarDate": yesterday, "values": {"totalSteps": 9238}},
            # today has no STEPS entry yet -- still has_data via calories
        ]
    }
    mock_garmin_client.connectapi.side_effect = [calories_resp, steps_resp]

    result = await app_with_health_wellness.call_tool(
        "get_stats_range",
        {"start_date": yesterday, "end_date": today},
    )

    data = json.loads(result[0][0].text)
    days = {d["date"]: d for d in data["days"]}

    past_day = days[yesterday]
    assert past_day["total_calories"] == 2656
    assert past_day["active_calories"] == 575
    assert past_day["resting_calories"] == 2081
    assert past_day["steps"] == 9238
    assert past_day["has_data"] is True
    assert past_day["is_partial"] is False

    today_entry = days[today]
    assert today_entry["total_calories"] == 1900
    assert today_entry["steps"] is None  # no STEPS entry for today yet
    assert today_entry["has_data"] is True
    assert today_entry["is_partial"] is True


# These zones are 26 hours apart, so they never share a calendar date and at
# least one of them is on a different date than the host.
@pytest.fixture(params=["Etc/GMT-14", "Etc/GMT+12"])
def user_zone(request):
    return ZoneInfo(request.param)


@pytest.fixture(params=["GARMIN_TZ", "profile"])
def user_today(request, user_zone, monkeypatch, mock_garmin_client):
    """Today's date for a user whose zone differs from the host's."""
    if request.param == "GARMIN_TZ":
        monkeypatch.setenv("GARMIN_TZ", str(user_zone))
    else:
        mock_garmin_client.now = lambda: datetime.datetime.now(user_zone)
    return datetime.datetime.now(user_zone).date()


@pytest.mark.asyncio
async def test_get_stats_range_flags_the_users_today_as_partial(
    app_with_health_wellness, mock_garmin_client, user_today
):
    days = [(user_today + datetime.timedelta(days=n)).isoformat() for n in (-1, 0)]
    mock_garmin_client.connectapi.side_effect = [
        {"values": [{"calendarDate": d, "values": {"totalCalories": 2000}} for d in days]},
        {"values": []},
    ]

    result = await app_with_health_wellness.call_tool(
        "get_stats_range", {"start_date": days[0], "end_date": days[1]}
    )

    data = json.loads(result[0][0].text)
    assert [d["is_partial"] for d in data["days"]] == [False, True]


@pytest.mark.asyncio
async def test_get_energy_balance_excludes_the_users_partial_today(
    app_with_health_wellness, mock_garmin_client, user_today
):
    yesterday = (user_today - datetime.timedelta(days=1)).isoformat()
    today = user_today.isoformat()
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([(yesterday, 2000, 5), (today, 400, 1)]),
        _energy_balance_calories_resp([(yesterday, 2600), (today, 900)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance", {"start_date": yesterday, "end_date": today}
    )

    data = json.loads(result[0][0].text)
    assert data["intake"]["mean_calories_per_day"] == 2000
    assert data["intake"]["days_excluded_partial"] == 1
    assert data["expenditure_garmin"]["mean_total_calories_per_day"] == 2600


@pytest.mark.asyncio
async def test_get_recovery_time_remaining_defaults_to_the_users_today(
    app_with_health_wellness, mock_garmin_client, user_today
):
    mock_garmin_client.get_training_readiness.return_value = []
    mock_garmin_client.get_morning_training_readiness.return_value = None
    mock_garmin_client.get_activities.return_value = [
        {"beginTimestamp": 1767225600000, "duration": 3600, "recoveryTime": 600}
    ]

    result = await app_with_health_wellness.call_tool("get_recovery_time_remaining", {})

    mock_garmin_client.get_training_readiness.assert_called_once_with(user_today.isoformat())
    # The activity estimate is only offered when the date counts as today.
    assert json.loads(result[0][0].text)["source"] == "recent_activity"


@pytest.mark.asyncio
async def test_get_stats_range_with_invalid_garmin_tz_uses_the_host_date(
    app_with_health_wellness, mock_garmin_client, monkeypatch
):
    monkeypatch.setenv("GARMIN_TZ", "Not/AZone")
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    mock_garmin_client.connectapi.side_effect = [
        {"values": [{"calendarDate": today, "values": {"totalCalories": 900}}]},
        {"values": []},
    ]

    result = await app_with_health_wellness.call_tool(
        "get_stats_range", {"start_date": today, "end_date": today}
    )

    assert json.loads(result[0][0].text)["days"][0]["is_partial"] is True


@pytest.mark.asyncio
async def test_get_stats_range_no_data_day(app_with_health_wellness, mock_garmin_client):
    """A day absent from both CALORIES and STEPS responses is has_data: false with nulls."""
    mock_garmin_client.connectapi.side_effect = [
        {"values": [{"calendarDate": "2024-01-14", "values": {"restingCalories": 2081, "totalCalories": 2656, "activeCalories": 575}}]},
        {"values": [{"calendarDate": "2024-01-14", "values": {"totalSteps": 9238}}]},
    ]

    result = await app_with_health_wellness.call_tool(
        "get_stats_range",
        {"start_date": "2024-01-14", "end_date": "2024-01-15"},
    )

    data = json.loads(result[0][0].text)
    days = {d["date"]: d for d in data["days"]}
    missing_day = days["2024-01-15"]
    assert missing_day["has_data"] is False
    assert missing_day["total_calories"] is None
    assert missing_day["active_calories"] is None
    assert missing_day["resting_calories"] is None
    assert missing_day["steps"] is None


@pytest.mark.asyncio
async def test_get_stats_range_rejects_oversized_range(app_with_health_wellness, mock_garmin_client):
    """The tool enforces Garmin's own 28-day cap before making a request."""
    result = await app_with_health_wellness.call_tool(
        "get_stats_range",
        {"start_date": "2024-01-01", "end_date": "2024-03-01"},
    )
    assert "too large" in result[0][0].text
    mock_garmin_client.connectapi.assert_not_called()


@pytest.mark.asyncio
async def test_get_stats_range_rejects_inverted_range(app_with_health_wellness, mock_garmin_client):
    result = await app_with_health_wellness.call_tool(
        "get_stats_range",
        {"start_date": "2024-01-15", "end_date": "2024-01-01"},
    )
    assert "end_date must be on or after start_date" in result[0][0].text
    mock_garmin_client.connectapi.assert_not_called()


@pytest.mark.asyncio
async def test_get_stats_range_error(app_with_health_wellness, mock_garmin_client):
    mock_garmin_client.connectapi.side_effect = Exception("API error")
    result = await app_with_health_wellness.call_tool(
        "get_stats_range",
        {"start_date": "2024-01-14", "end_date": "2024-01-15"},
    )
    assert "Error retrieving stats range" in result[0][0].text


def _energy_balance_intake_resp(days):
    """Build a /nutrition-service/food/logs/range-shaped response.

    days: list of (mealDate, calories_or_None, item_count) -- calories_or_None
    is None for an unlogged day, matching Garmin's real behavior of omitting
    dailyNutritionContent entirely rather than sending a null/zero.
    """
    summaries = []
    for date_str, calories, item_count in days:
        entry = {"mealDate": date_str, "mealDetails": [{"loggedFoods": [{}] * item_count}]}
        if calories is not None:
            entry["dailyNutritionContent"] = {"calories": calories}
        summaries.append(entry)
    return {"dailyNutritionSummaries": summaries}


def _energy_balance_calories_resp(days):
    """Build a /usersummary-service/stats/daily-shaped CALORIES response.

    days: list of (calendarDate, totalCalories) tuples.
    """
    return {
        "values": [
            {"calendarDate": date_str, "values": {"totalCalories": total}}
            for date_str, total in days
        ]
    }


@pytest.mark.asyncio
async def test_get_energy_balance_derives_tdee(app_with_health_wellness, mock_garmin_client):
    """Full happy path: 2 qualifying body-comp readings 24 days apart (clears
    the >=21-day span gate) yield a derived TDEE.

    Values verified by an independent script, not hand arithmetic (weight
    80.0->79.0 kg, body fat 20.0%->18.75%):
      fat_kg: 16.0 -> 14.8125 (change -1.1875), lean_kg: 64.0 -> 64.1875
      (change +0.1875) -- both span-independent for exactly 2 readings.
      implied_deficit = -(-1.1875/24*7700 + 0.1875/24*1800) = 366.927
      measured_tdee = 2000 + 366.927 = 2366.927
    """
    intake_resp = _energy_balance_intake_resp([
        ("2024-01-01", None, 0),  # unlogged -- excluded from mean
        ("2024-01-02", 2000, 5),
        ("2024-01-03", 2000, 4),
    ])
    calories_resp = _energy_balance_calories_resp([
        ("2024-01-01", 2500),
        ("2024-01-02", 2500),
        # 2024-01-03 absent -- no device data that day, excluded from mean
    ])
    mock_garmin_client.connectapi.side_effect = [intake_resp, calories_resp]
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {"calendarDate": "2024-01-01", "weight": 80000.0, "bodyFat": 20.0},
            {"calendarDate": "2024-01-25", "weight": 79000.0, "bodyFat": 18.75},
            # weight-only manual entry -- skipped, no bodyFat
            {"calendarDate": "2024-01-05", "weight": 79500.0, "bodyFat": None},
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-03"},
    )
    data = json.loads(result[0][0].text)

    assert data["intake"]["days_included"] == 2
    assert data["intake"]["days_excluded_unlogged"] == 1
    assert data["intake"]["mean_calories_per_day"] == 2000.0
    assert data["intake"]["low_item_count_dates"] == []

    assert data["expenditure_garmin"]["days_included"] == 2
    assert data["expenditure_garmin"]["days_excluded"] == 1
    assert data["expenditure_garmin"]["mean_total_calories_per_day"] == 2500.0

    bc = data["body_composition"]
    assert bc["first_reading_date"] == "2024-01-01"
    assert bc["last_reading_date"] == "2024-01-25"
    assert bc["days_between_readings"] == 24
    assert bc["observed_first_weight_kg"] == 80.0
    assert bc["observed_last_weight_kg"] == 79.0
    assert bc["observed_first_body_fat_percent"] == 20.0
    assert bc["observed_last_body_fat_percent"] == 18.75
    # Exactly 2 readings -- the fitted line passes through both exactly.
    assert bc["fitted_first_weight_kg"] == 80.0
    assert bc["fitted_last_weight_kg"] == 79.0
    assert bc["weight_change_kg"] == -1.0
    assert bc["fat_mass_change_kg"] == pytest.approx(-1.1875, abs=0.001)
    assert bc["lean_mass_change_kg"] == pytest.approx(0.1875, abs=0.001)
    assert "gate_note" not in data

    derived = data["derived"]
    assert derived["implied_deficit_kcal_per_day"] == pytest.approx(366.927, abs=0.1)
    assert derived["composition_derived_tdee_kcal_per_day"] == pytest.approx(2366.927, abs=0.1)
    assert derived["garmin_tdee_kcal_per_day"] == 2500.0
    # Exactly 2 readings -- no residual variance to estimate uncertainty from.
    assert derived["implied_deficit_uncertainty_kcal_per_day"] is None
    assert "assumptions" in data
    assert data["assumptions"]["fat_kcal_per_kg"] == 7700


@pytest.mark.asyncio
async def test_get_energy_balance_excludes_partial_and_no_data_days(
    app_with_health_wellness, mock_garmin_client
):
    """The current (partial) day and a day with no device data are both
    excluded from the expenditure mean -- exercises the two branches of
    get_stats_range's has_data/is_partial exclusion logic that the earlier
    fixed-2024-date tests never touched (since "today" never equals a
    hardcoded past date).
    """
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    no_device_data_date = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
    complete_date = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=2)).isoformat()

    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([
            (complete_date, 2000, 5),
            (no_device_data_date, 2000, 5),
            (today, 400, 1),  # breakfast only; do not include in a daily mean
        ]),
        # no_device_data_date has no entry at all -- absent from Garmin's response
        _energy_balance_calories_resp([
            (complete_date, 2600),
            (today, 9999),  # partial-day accumulator -- must not enter the mean
        ]),
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": complete_date, "end_date": today},
    )
    data = json.loads(result[0][0].text)

    assert data["intake"]["days_included"] == 2
    assert data["intake"]["days_excluded_unlogged"] == 0
    assert data["intake"]["days_excluded_partial"] == 1
    assert data["intake"]["mean_calories_per_day"] == 2000.0
    assert today not in data["intake"]["low_item_count_dates"]
    assert data["expenditure_garmin"]["days_included"] == 1
    assert data["expenditure_garmin"]["days_excluded"] == 2
    assert data["expenditure_garmin"]["mean_total_calories_per_day"] == 2600.0


@pytest.mark.asyncio
async def test_get_energy_balance_partial_intake_does_not_bias_derived_tdee(
    app_with_health_wellness, mock_garmin_client
):
    today = datetime.datetime.now(datetime.timezone.utc).date()
    start = today - datetime.timedelta(days=24)
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([
            (start.isoformat(), 2000, 5),
            (today.isoformat(), 400, 1),
        ]),
        _energy_balance_calories_resp([(start.isoformat(), 2500)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {"calendarDate": start.isoformat(), "weight": 80000, "bodyFat": 20},
            {"calendarDate": today.isoformat(), "weight": 80000, "bodyFat": 20},
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": start.isoformat(), "end_date": today.isoformat()},
    )
    data = json.loads(result[0][0].text)
    assert data["derived"]["composition_derived_tdee_kcal_per_day"] == 2000
    assert data["derived"]["difference_kcal_per_day"] == 500


@pytest.mark.asyncio
async def test_get_energy_balance_excludes_future_days_from_both_means(
    app_with_health_wellness, mock_garmin_client
):
    today = datetime.datetime.now(datetime.timezone.utc).date()
    start = today - datetime.timedelta(days=2)
    yesterday = today - datetime.timedelta(days=1)
    tomorrow = today + datetime.timedelta(days=1)
    end = today + datetime.timedelta(days=2)
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([
            (start.isoformat(), 2000, 5),
            (today.isoformat(), 400, 1),
            (tomorrow.isoformat(), 9000, 1),
        ]),
        _energy_balance_calories_resp([
            (start.isoformat(), 2500),
            (yesterday.isoformat(), 2600),
            (today.isoformat(), 300),
            (tomorrow.isoformat(), 9000),
        ]),
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance", {"start_date": start.isoformat(), "end_date": end.isoformat()}
    )
    data = json.loads(result[0][0].text)
    intake = data["intake"]
    assert intake["mean_calories_per_day"] == 2000
    assert intake["days_included"] == 1
    assert intake["days_excluded_unlogged"] == 1
    assert intake["days_excluded_partial"] == 1
    assert intake["days_excluded_future"] == 2
    assert intake["low_item_count_dates"] == []
    expenditure = data["expenditure_garmin"]
    assert expenditure["mean_total_calories_per_day"] == 2550
    assert expenditure["days_included"] == 2
    assert expenditure["days_excluded"] == 3
    assert expenditure["days_excluded_future"] == 2
    assert expenditure["days_included"] + expenditure["days_excluded"] == data["days_requested"]


@pytest.mark.asyncio
async def test_get_energy_balance_future_only_does_not_treat_planned_data_as_usable(
    app_with_health_wellness, mock_garmin_client
):
    tomorrow = (datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=1)).isoformat()
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([(tomorrow, 2000, 5)]),
        _energy_balance_calories_resp([(tomorrow, 2500)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance", {"start_date": tomorrow, "end_date": tomorrow}
    )
    assert "No usable data found" in result[0][0].text


@pytest.mark.asyncio
async def test_get_energy_balance_surfaces_low_item_count_days(
    app_with_health_wellness, mock_garmin_client
):
    """Partially-logged days (nonzero but low item_count) stay in the intake
    mean but are called out in low_item_count_dates, per the tool's own
    documented contract -- they are not silently excluded or blended in
    without a trace.
    """
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([
            ("2024-01-01", 2000, 5),
            ("2024-01-02", 800, 1),  # breakfast-only -- low confidence, still counted
            ("2024-01-03", None, 0),  # fully unlogged -- excluded entirely
        ]),
        _energy_balance_calories_resp([]),
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-03"},
    )
    data = json.loads(result[0][0].text)

    assert data["intake"]["days_included"] == 2  # both logged days, including the low-count one
    assert data["intake"]["days_excluded_unlogged"] == 1
    assert data["intake"]["low_item_count_dates"] == ["2024-01-02"]
    assert data["intake"]["mean_calories_per_day"] == 1400.0  # (2000+800)/2, unaffected


@pytest.mark.asyncio
async def test_get_energy_balance_fits_trend_across_multiple_readings(
    app_with_health_wellness, mock_garmin_client
):
    """With more than 2 body-composition readings, the trend is fit by
    least-squares regression across all of them, and an uncertainty band on
    the deficit is returned -- both were previously impossible with the
    endpoint-difference approach.
    """
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([("2024-01-01", 2000, 5)]),
        _energy_balance_calories_resp([("2024-01-01", 2600)]),
    ]
    # Weight declines perfectly linearly across 5 readings 6 days apart
    # (span 24 days, clearing the >=21-day gate and keeping readings spread
    # out rather than clustered), at a constant body-fat % -- fat_kg
    # (weight_kg * constant) is then also exactly linear, so the fit has
    # zero residual and the standard error should come out as (numerically)
    # zero, not just "small". A varying body-fat % would make fat_kg a
    # product of two linear terms -- which is quadratic, not linear -- and
    # give a nonzero residual on its own, which would defeat the point of
    # this specific check.
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {"calendarDate": "2024-01-01", "weight": 80000.0, "bodyFat": 20.0},
            {"calendarDate": "2024-01-07", "weight": 79500.0, "bodyFat": 20.0},
            {"calendarDate": "2024-01-13", "weight": 79000.0, "bodyFat": 20.0},
            {"calendarDate": "2024-01-19", "weight": 78500.0, "bodyFat": 20.0},
            {"calendarDate": "2024-01-25", "weight": 78000.0, "bodyFat": 20.0},
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-25"},
    )
    data = json.loads(result[0][0].text)

    bc = data["body_composition"]
    assert bc["readings_used"] == 5
    assert bc["days_between_readings"] == 24
    assert "gate_note" not in data
    # weight declines exactly 500g / 6 days -> 2.0 kg over the 24-day span
    assert bc["weight_change_kg"] == pytest.approx(-2.0, abs=0.01)
    assert bc["fitted_first_weight_kg"] == pytest.approx(80.0, abs=0.01)
    assert bc["fitted_last_weight_kg"] == pytest.approx(78.0, abs=0.01)

    derived = data["derived"]
    # A perfectly linear fit has zero residual, so the standard error is 0,
    # not None -- distinct from the exactly-2-readings case.
    assert derived["implied_deficit_uncertainty_kcal_per_day"] == pytest.approx(0.0, abs=0.01)
    assert "uncertainty_note" not in derived


@pytest.mark.asyncio
async def test_get_energy_balance_gates_out_short_span(app_with_health_wellness, mock_garmin_client):
    """3 readings spanning only 18 days (offsets 0, 17, 18) is the exact
    pathological case from the review that found this gate necessary: two
    readings a day apart near the far end, one anchor at the start. Without
    a gate, this produced a physiologically nonsensical TDEE with a
    deceptively tight uncertainty band, because the close pair's near-zero
    residual made the fit look precise. body_composition is still returned
    (it's directly checkable against the raw readings) but derived is not.
    """
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([("2024-01-01", 2000, 5)]),
        _energy_balance_calories_resp([("2024-01-01", 2600)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {"calendarDate": "2024-01-01", "weight": 90000.0, "bodyFat": 28.0},
            {"calendarDate": "2024-01-18", "weight": 91000.0, "bodyFat": 27.5},
            {"calendarDate": "2024-01-19", "weight": 89670.0, "bodyFat": 28.3},
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-19"},
    )
    data = json.loads(result[0][0].text)

    assert "body_composition" in data
    assert data["body_composition"]["readings_used"] == 3
    assert "derived" not in data
    assert "assumptions" not in data
    assert "18 days" in data["gate_note"]


@pytest.mark.asyncio
async def test_get_energy_balance_gates_out_clustered_leverage(
    app_with_health_wellness, mock_garmin_client
):
    """3 readings spanning 23 days (clears the span requirement on its own)
    but two of them fall within 48h of each other at the far end, so that
    pair holds more than half the fit's statistical leverage -- the second,
    independent failure mode the span check alone does not catch.
    """
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([("2024-01-01", 2000, 5)]),
        _energy_balance_calories_resp([("2024-01-01", 2600)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {"calendarDate": "2024-01-01", "weight": 90000.0, "bodyFat": 28.0},
            {"calendarDate": "2024-01-23", "weight": 89000.0, "bodyFat": 27.5},
            {"calendarDate": "2024-01-24", "weight": 88670.0, "bodyFat": 27.3},
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-24"},
    )
    data = json.loads(result[0][0].text)

    assert "derived" not in data
    assert "cluster" in data["gate_note"]


@pytest.mark.asyncio
async def test_get_energy_balance_daily_weigh_ins_are_not_one_cluster(
    app_with_health_wellness, mock_garmin_client
):
    """28 daily smart-scale readings are each within 48h of a neighbor, but
    not of each other -- they must not chain into one cluster holding all of
    the fit's leverage, which would suppress derived for the most common
    (and best-conditioned) weigh-in pattern there is.
    """
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([("2024-01-01", 2000, 5)]),
        _energy_balance_calories_resp([("2024-01-01", 2600)]),
    ]
    start = datetime.date(2024, 1, 1)
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {
                "calendarDate": (start + datetime.timedelta(days=i)).isoformat(),
                "weight": 80000.0 - 50.0 * i,  # 50 g/day, perfectly linear
                "bodyFat": 20.0,
            }
            for i in range(28)
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-28"},
    )
    data = json.loads(result[0][0].text)

    assert data["body_composition"]["readings_used"] == 28
    assert "gate_note" not in data
    # 50 g/day of loss at a constant 20% body fat: 10 g fat + 40 g lean per day
    assert data["derived"]["implied_deficit_kcal_per_day"] == pytest.approx(
        0.010 * 7700 + 0.040 * 1800, abs=0.1
    )


def test_body_comp_gate_regular_weigh_ins_pass():
    """Daily and every-other-day weigh-ins clear the clustering gate."""
    assert health_wellness._body_comp_gate_failure(list(range(28))) is None
    assert health_wellness._body_comp_gate_failure(list(range(0, 29, 2))) is None


def test_body_comp_gate_still_catches_a_dense_cluster():
    """A burst of readings inside 48h plus one distant reading is still
    gated -- including when the burst does not start at the first reading."""
    assert "cluster" in health_wellness._body_comp_gate_failure([0, 1, 2, 25])
    assert "cluster" in health_wellness._body_comp_gate_failure([0, 22, 23])
    assert "cluster" in health_wellness._body_comp_gate_failure([0, 23, 24, 25])


@pytest.mark.asyncio
async def test_get_energy_balance_uncertainty_formula_is_pinned(
    app_with_health_wellness, mock_garmin_client
):
    """Pins the exact uncertainty formula documented in the tool's docstring:
    implied_deficit_kcal_per_day and its uncertainty are the slope and
    standard error of a single regression of
    -(fat_kg * 7700 + lean_kg * 1800) against day offset -- not two
    separately-fit slopes combined after the fact. Expected values were
    computed by an independent script implementing exactly that formula
    (see the test file history), not derived from this tool's own code.
    """
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([("2024-01-01", 2000, 5)]),
        _energy_balance_calories_resp([("2024-01-01", 2600)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [
            {"calendarDate": "2024-01-01", "weight": 90000.0, "bodyFat": 28.0},
            {"calendarDate": "2024-01-09", "weight": 89300.0, "bodyFat": 27.6},
            {"calendarDate": "2024-01-16", "weight": 88900.0, "bodyFat": 27.5},
            {"calendarDate": "2024-01-24", "weight": 88000.0, "bodyFat": 27.0},
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-24"},
    )
    data = json.loads(result[0][0].text)

    bc = data["body_composition"]
    # weight_change_kg is rounded to 2dp, fat/lean to 3dp, by the tool itself.
    assert bc["weight_change_kg"] == pytest.approx(-1.942, abs=0.005)
    assert bc["fat_mass_change_kg"] == pytest.approx(-1.373, abs=0.0005)
    assert bc["lean_mass_change_kg"] == pytest.approx(-0.568, abs=0.0005)

    derived = data["derived"]
    assert derived["implied_deficit_kcal_per_day"] == pytest.approx(504.289, abs=0.1)
    assert derived["implied_deficit_uncertainty_kcal_per_day"] == pytest.approx(55.664, abs=0.1)
    assert derived["composition_derived_tdee_kcal_per_day"] == pytest.approx(2504.289, abs=0.1)


@pytest.mark.asyncio
async def test_get_energy_balance_single_body_comp_reading(app_with_health_wellness, mock_garmin_client):
    """With only 1 qualifying reading, no TDEE is derived -- just a note."""
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([("2024-01-01", 2000, 3)]),
        _energy_balance_calories_resp([("2024-01-01", 2500)]),
    ]
    mock_garmin_client.get_body_composition.return_value = {
        "dateWeightList": [{"calendarDate": "2024-01-01", "weight": 80000.0, "bodyFat": 20.0}]
    }

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-01"},
    )
    data = json.loads(result[0][0].text)
    assert "derived" not in data
    assert "body_composition_note" in data


@pytest.mark.asyncio
async def test_get_energy_balance_chunks_expenditure_over_28_days(
    app_with_health_wellness, mock_garmin_client
):
    """A range longer than the stats endpoint's 28-day cap is split into chunks."""
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([]),
        _energy_balance_calories_resp([("2024-01-01", 2500)]),  # chunk 1
        _energy_balance_calories_resp([("2024-02-05", 2600)]),  # chunk 2
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-02-05"},  # 36 days
    )
    data = json.loads(result[0][0].text)
    assert mock_garmin_client.connectapi.call_count == 3
    assert data["expenditure_garmin"]["days_included"] == 2
    assert data["expenditure_garmin"]["mean_total_calories_per_day"] == 2550.0


@pytest.mark.asyncio
async def test_get_energy_balance_rejects_oversized_range(app_with_health_wellness, mock_garmin_client):
    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-04-01"},
    )
    assert "too large" in result[0][0].text
    mock_garmin_client.connectapi.assert_not_called()


@pytest.mark.asyncio
async def test_get_energy_balance_rejects_inverted_range(app_with_health_wellness, mock_garmin_client):
    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-15", "end_date": "2024-01-01"},
    )
    assert "end_date must be on or after start_date" in result[0][0].text
    mock_garmin_client.connectapi.assert_not_called()


@pytest.mark.asyncio
async def test_get_energy_balance_no_usable_data(app_with_health_wellness, mock_garmin_client):
    mock_garmin_client.connectapi.side_effect = [
        _energy_balance_intake_resp([]),
        _energy_balance_calories_resp([]),
    ]
    mock_garmin_client.get_body_composition.return_value = {"dateWeightList": []}

    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-03"},
    )
    assert "No usable data found" in result[0][0].text


@pytest.mark.asyncio
async def test_get_energy_balance_error(app_with_health_wellness, mock_garmin_client):
    mock_garmin_client.connectapi.side_effect = Exception("API error")
    result = await app_with_health_wellness.call_tool(
        "get_energy_balance",
        {"start_date": "2024-01-01", "end_date": "2024-01-03"},
    )
    assert "Error retrieving energy balance data" in result[0][0].text


@pytest.mark.asyncio
async def test_get_user_summary_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_user_summary tool returns user summary data"""
    # Setup mock
    mock_garmin_client.get_user_summary.return_value = MOCK_USER_SUMMARY

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_user_summary",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_user_summary.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_body_composition_single_date(app_with_health_wellness, mock_garmin_client):
    """Test get_body_composition tool with single date"""
    # Setup mock
    mock_garmin_client.get_body_composition.return_value = MOCK_BODY_COMPOSITION

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_body_composition",
        {"start_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_body_composition.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_body_composition_date_range(app_with_health_wellness, mock_garmin_client):
    """Test get_body_composition tool with date range"""
    # Setup mock
    mock_garmin_client.get_body_composition.return_value = MOCK_BODY_COMPOSITION

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_body_composition",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_body_composition.assert_called_once_with("2024-01-08", "2024-01-15")


@pytest.mark.asyncio
async def test_get_stats_and_body_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_stats_and_body tool returns combined data"""
    # Setup mock
    combined_data = {**MOCK_STATS, **MOCK_BODY_COMPOSITION}
    mock_garmin_client.get_stats_and_body.return_value = combined_data

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_stats_and_body",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_stats_and_body.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_steps_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_steps_data tool returns steps data"""
    # Setup mock
    mock_garmin_client.get_steps_data.return_value = MOCK_STEPS_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_steps_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_steps_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_daily_steps_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_daily_steps tool returns steps for date range"""
    # Setup mock
    mock_garmin_client.get_daily_steps.return_value = MOCK_DAILY_STEPS

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_daily_steps",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_daily_steps.assert_called_once_with("2024-01-08", "2024-01-15")


@pytest.mark.asyncio
async def test_get_training_readiness_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_training_readiness tool returns readiness data"""
    # Setup mock
    mock_garmin_client.get_training_readiness.return_value = MOCK_TRAINING_READINESS

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_training_readiness",
        {"date": "2024-01-15"}
    )

    # Verify -- one curated entry per snapshot, in API order
    data = json.loads(result[0][0].text)
    assert [entry["context"] for entry in data] == [
        "AFTER_WAKEUP_RESET",
        "AFTER_POST_EXERCISE_RESET",
    ]
    morning = data[0]
    assert morning["date"] == "2024-01-15"
    assert morning["score"] == 62
    assert morning["level"] == "MODERATE"
    assert morning["feedback"] == "WELL_RECOVERED"
    assert morning["sleep_score"] == 81
    assert morning["recovery_time_hours"] == 5.5
    assert morning["acute_load"] == 310
    assert morning["hrv_weekly_avg"] == 58
    assert data[1]["score"] == 38
    assert data[1]["recovery_time_hours"] == 18.0
    assert "sleep_score" not in data[1]
    mock_garmin_client.get_training_readiness.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_body_battery_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_body_battery tool returns battery data"""
    # Setup mock
    mock_garmin_client.get_body_battery.return_value = MOCK_BODY_BATTERY

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_body_battery",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_body_battery.assert_called_once_with("2024-01-08", "2024-01-15")


@pytest.mark.asyncio
async def test_get_body_battery_events_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_body_battery_events tool returns battery events"""
    # Setup mock
    mock_garmin_client.get_body_battery_events.return_value = MOCK_BODY_BATTERY_EVENTS

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_body_battery_events",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_body_battery_events.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_blood_pressure_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_blood_pressure tool returns blood pressure data"""
    # Setup mock
    mock_garmin_client.get_blood_pressure.return_value = MOCK_BLOOD_PRESSURE

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_blood_pressure",
        {"start_date": "2024-01-08", "end_date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_blood_pressure.assert_called_once_with("2024-01-08", "2024-01-15")


@pytest.mark.asyncio
async def test_get_floors_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_floors tool returns floors climbed data"""
    # Setup mock
    mock_garmin_client.get_floors.return_value = MOCK_FLOORS

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_floors",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_floors.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_rhr_day_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_rhr_day tool returns resting heart rate"""
    # Setup mock
    mock_garmin_client.get_rhr_day.return_value = MOCK_RHR_DAY

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_rhr_day",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_rhr_day.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_heart_rates_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_heart_rates tool returns heart rate data"""
    # Setup mock
    mock_garmin_client.get_heart_rates.return_value = MOCK_HEART_RATES

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_heart_rates",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_heart_rates.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_heart_rates_summary_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_heart_rates_summary tool returns lightweight heart rate summary"""
    # Setup mock
    mock_garmin_client.get_heart_rates.return_value = MOCK_HEART_RATES

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_heart_rates_summary",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    # Note: get_heart_rates_summary calls get_heart_rates internally
    mock_garmin_client.get_heart_rates.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_heart_rates_summary_ignores_unavailable_samples(
    app_with_health_wellness, mock_garmin_client
):
    """Sparse heart-rate samples can contain null readings that are not data."""
    mock_garmin_client.get_heart_rates.return_value = {
        "calendarDate": "2024-01-15",
        "heartRateValues": [None, [1705320060000, 60]],
    }

    result = await app_with_health_wellness.call_tool(
        "get_heart_rates_summary", {"date": "2024-01-15"}
    )

    summary = json.loads(result[0][0].text)
    assert summary["avg_heart_rate_bpm"] == 60.0
    assert summary["data_points_count"] == 1


@pytest.mark.asyncio
async def test_get_hydration_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_hydration_data tool returns hydration data"""
    # Setup mock
    mock_garmin_client.get_hydration_data.return_value = MOCK_HYDRATION_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_hydration_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_hydration_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_sleep_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_sleep_data tool returns sleep data"""
    # Setup mock
    mock_garmin_client.get_sleep_data.return_value = MOCK_SLEEP_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_sleep_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_sleep_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_sleep_summary_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_sleep_summary tool returns lightweight sleep summary"""
    # Setup mock
    mock_garmin_client.get_sleep_data.return_value = MOCK_SLEEP_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary",
        {"date": "2024-01-15"}
    )

    # Verify
    summary = json.loads(result[0][0].text)
    assert summary["resting_heart_rate_bpm"] == 55
    assert summary["restless_moments_count"] == 15
    assert summary["avg_spo2_percent"] == 96
    assert summary["lowest_spo2_percent"] == 93
    # Note: get_sleep_summary calls get_sleep_data internally
    mock_garmin_client.get_sleep_data.assert_called_once_with("2024-01-15")



@pytest.mark.asyncio
async def test_get_sleep_summary_range_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_sleep_summary_range returns one curated summary per night"""
    # Setup mock: return sleep data for each of the 3 requested nights
    mock_garmin_client.get_sleep_data.side_effect = lambda date: {
        **MOCK_SLEEP_DATA,
        "dailySleepDTO": {**MOCK_SLEEP_DATA["dailySleepDTO"], "calendarDate": date},
    }

    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary_range",
        {"start_date": "2024-01-13", "end_date": "2024-01-15"},
    )

    assert result is not None
    data = json.loads(result[0][0].text)
    assert data["start_date"] == "2024-01-13"
    assert data["end_date"] == "2024-01-15"
    assert data["nights_requested"] == 3
    assert data["nights_returned"] == 3
    assert [n["date"] for n in data["nights"]] == [
        "2024-01-13",
        "2024-01-14",
        "2024-01-15",
    ]
    # Each night should carry the same curated fields as get_sleep_summary
    assert data["nights"][0]["sleep_score"] == 85
    assert data["nights"][0]["sleep_hours"] == 8.0
    assert mock_garmin_client.get_sleep_data.call_count == 3


@pytest.mark.asyncio
async def test_get_sleep_summary_range_skips_nights_without_data(
    app_with_health_wellness, mock_garmin_client
):
    """Nights with no Garmin data are skipped without losing available nights."""

    def side_effect(date):
        if date == "2024-01-14":
            return None
        return MOCK_SLEEP_DATA

    mock_garmin_client.get_sleep_data.side_effect = side_effect

    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary_range",
        {"start_date": "2024-01-13", "end_date": "2024-01-15"},
    )

    data = json.loads(result[0][0].text)
    assert data["nights_requested"] == 3
    assert data["nights_returned"] == 2
    assert data["nights"][0]["date"] == "2024-01-13"
    assert data["nights"][1]["date"] == "2024-01-15"


@pytest.mark.asyncio
async def test_get_sleep_summary_range_rejects_invalid_dates(
    app_with_health_wellness, mock_garmin_client
):
    """Malformed dates and inverted ranges return a clear error, no API calls"""
    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary_range",
        {"start_date": "not-a-date", "end_date": "2024-01-15"},
    )
    assert "Invalid date format" in result[0][0].text

    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary_range",
        {"start_date": "2024-01-15", "end_date": "2024-01-13"},
    )
    assert "end_date must be on or after start_date" in result[0][0].text

    mock_garmin_client.get_sleep_data.assert_not_called()


@pytest.mark.asyncio
async def test_get_sleep_summary_range_enforces_max_days(
    app_with_health_wellness, mock_garmin_client
):
    """Ranges over 90 days are rejected before making any API calls"""
    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary_range",
        {"start_date": "2024-01-01", "end_date": "2024-04-15"},  # 106 days
    )
    assert "too large" in result[0][0].text
    mock_garmin_client.get_sleep_data.assert_not_called()


@pytest.mark.asyncio
async def test_get_stress_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_stress_data tool returns stress data"""
    # Setup mock
    mock_garmin_client.get_stress_data.return_value = MOCK_STRESS_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_stress_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_stress_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_stress_summary_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_stress_summary tool returns lightweight stress summary"""
    # Setup mock
    mock_garmin_client.get_stress_data.return_value = MOCK_STRESS_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_stress_summary",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    # Note: get_stress_summary calls get_stress_data internally
    mock_garmin_client.get_stress_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_respiration_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_respiration_data tool returns respiration data"""
    # Setup mock
    mock_garmin_client.get_respiration_data.return_value = MOCK_RESPIRATION_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_respiration_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_respiration_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_respiration_summary_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_respiration_summary tool returns lightweight respiration summary"""
    # Setup mock
    mock_garmin_client.get_respiration_data.return_value = MOCK_RESPIRATION_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_respiration_summary",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    # Note: get_respiration_summary calls get_respiration_data internally
    mock_garmin_client.get_respiration_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_spo2_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_spo2_data tool returns SpO2 data"""
    # Setup mock
    mock_garmin_client.get_spo2_data.return_value = MOCK_SPO2_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_spo2_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_spo2_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_all_day_stress_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_all_day_stress tool returns all-day stress data"""
    # Setup mock
    mock_garmin_client.get_all_day_stress.return_value = MOCK_STRESS_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_all_day_stress",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_all_day_stress.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_all_day_events_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_all_day_events tool returns daily wellness events"""
    # Setup mock
    mock_events = {"events": [{"type": "STRESS", "timestamp": 1705276800000}]}
    mock_garmin_client.get_all_day_events.return_value = mock_events

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_all_day_events",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_all_day_events.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_lifestyle_logging_data_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_lifestyle_logging_data tool returns lifestyle logging data"""
    # Setup mock
    mock_garmin_client.get_lifestyle_logging_data.return_value = MOCK_LIFESTYLE_LOGGING_DATA

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_lifestyle_logging_data",
        {"date": "2024-01-15"}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_lifestyle_logging_data.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_weekly_steps_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_weekly_steps tool returns weekly step data"""
    # Setup mock
    mock_garmin_client.get_weekly_steps.return_value = MOCK_WEEKLY_STEPS

    # Call tool with end_date and weeks parameters
    result = await app_with_health_wellness.call_tool(
        "get_weekly_steps",
        {"end_date": "2024-01-10", "weeks": 4}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_weekly_steps.assert_called_once_with("2024-01-10", 4)


@pytest.mark.asyncio
async def test_get_weekly_steps_tool_default_weeks(app_with_health_wellness, mock_garmin_client):
    """Test get_weekly_steps tool with default weeks parameter"""
    mock_garmin_client.get_weekly_steps.return_value = MOCK_WEEKLY_STEPS

    result = await app_with_health_wellness.call_tool(
        "get_weekly_steps",
        {"end_date": "2024-01-10"}
    )

    assert result is not None
    mock_garmin_client.get_weekly_steps.assert_called_once_with("2024-01-10", 4)


@pytest.mark.asyncio
async def test_get_weekly_stress_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_weekly_stress tool returns weekly stress data"""
    # Setup mock
    mock_garmin_client.get_weekly_stress.return_value = MOCK_WEEKLY_STRESS

    # Call tool with end_date and weeks parameters
    result = await app_with_health_wellness.call_tool(
        "get_weekly_stress",
        {"end_date": "2024-01-10", "weeks": 4}
    )

    # Verify
    assert result is not None
    mock_garmin_client.get_weekly_stress.assert_called_once_with("2024-01-10", 4)


@pytest.mark.asyncio
async def test_get_weekly_intensity_minutes_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_weekly_intensity_minutes tool returns weekly intensity data"""
    # Setup mock
    mock_garmin_client.get_weekly_intensity_minutes.return_value = MOCK_WEEKLY_INTENSITY_MINUTES

    # Call tool with end_date and weeks parameters
    result = await app_with_health_wellness.call_tool(
        "get_weekly_intensity_minutes",
        {"end_date": "2024-01-10", "weeks": 2}
    )

    # Verify - weeks=2 means start_date is 13 days back (2*7-1=13)
    # From 2024-01-10, 13 days back is 2023-12-28
    assert result is not None
    mock_garmin_client.get_weekly_intensity_minutes.assert_called_once_with("2023-12-28", "2024-01-10")


@pytest.mark.asyncio
async def test_get_weekly_intensity_minutes_counts_vigorous_double(
    app_with_health_wellness, mock_garmin_client
):
    """total_minutes is compared against weekly_goal, and Garmin counts each
    vigorous minute twice toward that goal, so the total must too."""
    mock_garmin_client.get_weekly_intensity_minutes.return_value = MOCK_WEEKLY_INTENSITY_MINUTES

    result = await app_with_health_wellness.call_tool(
        "get_weekly_intensity_minutes",
        {"end_date": "2024-01-14", "weeks": 2}
    )

    data = json.loads(result[0][0].text)
    latest = data["weekly_data"][0]
    assert latest["week_start"] == "2024-01-08"
    assert latest["weekly_goal"] == 150
    # Raw minutes are reported unweighted
    assert latest["moderate_minutes"] == 120
    assert latest["vigorous_minutes"] == 45
    # 120 + 2 * 45, not the raw sum 165
    assert latest["total_minutes"] == 210
    # 90 + 2 * 30 = 150 -- exactly at goal; the raw sum (120) would read as short
    assert data["weekly_data"][1]["total_minutes"] == 150


@pytest.mark.asyncio
async def test_get_weekly_intensity_minutes_tool_default_weeks(app_with_health_wellness, mock_garmin_client):
    """Test get_weekly_intensity_minutes tool with default weeks parameter"""
    # Setup mock
    mock_garmin_client.get_weekly_intensity_minutes.return_value = MOCK_WEEKLY_INTENSITY_MINUTES

    # Call tool with only end_date (weeks defaults to 4)
    result = await app_with_health_wellness.call_tool(
        "get_weekly_intensity_minutes",
        {"end_date": "2024-01-10"}
    )

    # Verify - weeks=4 means start_date is 27 days back (4*7-1=27)
    # From 2024-01-10, 27 days back is 2023-12-14
    assert result is not None
    mock_garmin_client.get_weekly_intensity_minutes.assert_called_once_with("2023-12-14", "2024-01-10")


@pytest.mark.asyncio
async def test_get_morning_training_readiness_tool(app_with_health_wellness, mock_garmin_client):
    """Test get_morning_training_readiness tool returns morning readiness data"""
    # Setup mock
    mock_garmin_client.get_morning_training_readiness.return_value = MOCK_MORNING_TRAINING_READINESS

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_morning_training_readiness",
        {"date": "2024-01-15"}
    )

    # Verify -- the score, level and factors come through, not just the date
    data = json.loads(result[0][0].text)
    assert data["date"] == "2024-01-15"
    assert data["context"] == "AFTER_WAKEUP_RESET"
    assert data["score"] == 62
    assert data["level"] == "MODERATE"
    assert data["feedback"] == "WELL_RECOVERED"
    assert data["sleep_score"] == 81
    assert data["recovery_time_hours"] == 5.5
    assert data["hrv_weekly_avg"] == 58
    assert data["hrv_factor_feedback"] == "GOOD"
    assert data["acute_load"] == 310
    mock_garmin_client.get_morning_training_readiness.assert_called_once_with("2024-01-15")


@pytest.mark.asyncio
async def test_get_morning_training_readiness_recovery_reached_zero(
    app_with_health_wellness, mock_garmin_client
):
    """A drained clock still reads 0 h."""
    mock_garmin_client.get_morning_training_readiness.return_value = {
        **MOCK_MORNING_TRAINING_READINESS,
        "recoveryTime": 1,
        "recoveryTimeChangePhrase": "REACHED_ZERO",
    }

    result = await app_with_health_wellness.call_tool(
        "get_morning_training_readiness",
        {"date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["recovery_time_hours"] == 0.0


@pytest.mark.asyncio
async def test_get_morning_training_readiness_keeps_value_behind_stale_reached_zero(
    app_with_health_wellness, mock_garmin_client
):
    """#491: a post-workout snapshot keeps REACHED_ZERO from before the reset."""
    mock_garmin_client.get_morning_training_readiness.return_value = {
        **MOCK_MORNING_TRAINING_READINESS,
        "inputContext": "AFTER_POST_EXERCISE_RESET",
        "recoveryTime": 1222,
        "recoveryTimeFactorPercent": 67,
        "recoveryTimeChangePhrase": "REACHED_ZERO",
    }

    result = await app_with_health_wellness.call_tool(
        "get_morning_training_readiness",
        {"date": "2024-01-15"}
    )

    data = json.loads(result[0][0].text)
    assert data["recovery_time_hours"] == 20.4


# Error handling tests
@pytest.mark.asyncio
async def test_get_steps_data_no_data(app_with_health_wellness, mock_garmin_client):
    """Test get_steps_data tool when no data is available"""
    # Setup mock to return None
    mock_garmin_client.get_steps_data.return_value = None

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_steps_data",
        {"date": "2024-01-15"}
    )

    # Verify error message is returned
    assert result is not None
    # The tool should return a helpful message when no data is found


@pytest.mark.asyncio
async def test_get_sleep_data_exception(app_with_health_wellness, mock_garmin_client):
    """Test get_sleep_data tool when API raises exception"""
    # Setup mock to raise exception
    mock_garmin_client.get_sleep_data.side_effect = Exception("API Error")

    # Call tool
    result = await app_with_health_wellness.call_tool(
        "get_sleep_data",
        {"date": "2024-01-15"}
    )

    # Verify error is handled gracefully
    assert result is not None
    # The tool should return an error message, not crash


@pytest.mark.asyncio
async def test_get_sleep_summary_handles_null_sleep_scores(app_with_health_wellness, mock_garmin_client):
    """A present sleep record with a null sleepScores block must not crash.

    `daily_sleep.get('sleepScores', {})` returns None when Garmin sends an
    explicit null, so the chained `.get('overall', {}).get('value')` raised
    "'NoneType' object has no attribute 'get'".
    """
    mock_garmin_client.get_sleep_data.return_value = {
        "dailySleepDTO": {
            "sleepTimeSeconds": 28800,
            "deepSleepSeconds": 7200,
            "lightSleepSeconds": 14400,
            "remSleepSeconds": 7200,
            "awakeSleepSeconds": 0,
            "sleepScores": None,
        },
    }

    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary",
        {"date": "2024-01-15"},
    )
    text = result[0][0].text
    assert "NoneType" not in text
    assert "Error" not in text
    assert "28800" in text  # the rest of the summary still surfaces


@pytest.mark.asyncio
async def test_get_sleep_summary_handles_null_sleep_phases(app_with_health_wellness, mock_garmin_client):
    """A night with a total duration but null phase breakdowns must not crash.

    The phase keys are always written into `summary` (as None when Garmin omits
    the breakdown), so `summary.get('deep_sleep_seconds', 0)` never falls back
    to the 0 default and the percentage math raised
    "unsupported operand type(s) for /: 'NoneType' and 'int'".
    """
    mock_garmin_client.get_sleep_data.return_value = {
        "dailySleepDTO": {
            "sleepTimeSeconds": 28800,
            "deepSleepSeconds": None,
            "lightSleepSeconds": None,
            "remSleepSeconds": None,
            "awakeSleepSeconds": None,
            "sleepScores": {"overall": {"value": 85, "qualifierKey": "GOOD"}},
        },
    }

    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary",
        {"date": "2024-01-15"},
    )
    text = result[0][0].text
    assert "NoneType" not in text
    assert "Error" not in text
    data = json.loads(text)
    # The night still reports what Garmin did send ...
    assert data["sleep_seconds"] == 28800
    assert data["sleep_hours"] == 8.0
    assert data["sleep_score"] == 85
    # ... and unmeasured phases are omitted rather than reported as 0%.
    assert "deep_sleep_percent" not in data
    assert "light_sleep_percent" not in data
    assert "rem_sleep_percent" not in data


@pytest.mark.asyncio
async def test_get_sleep_summary_handles_partial_sleep_phases(app_with_health_wellness, mock_garmin_client):
    """A night with only some phases measured reports percentages for those."""
    mock_garmin_client.get_sleep_data.return_value = {
        "dailySleepDTO": {
            "sleepTimeSeconds": 28800,
            "deepSleepSeconds": 7200,
            "lightSleepSeconds": None,
            "remSleepSeconds": None,
            "awakeSleepSeconds": 0,
        },
    }

    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary",
        {"date": "2024-01-15"},
    )
    text = result[0][0].text
    assert "NoneType" not in text
    data = json.loads(text)
    assert data["deep_sleep_percent"] == 25.0
    assert "light_sleep_percent" not in data
    assert "rem_sleep_percent" not in data


@pytest.mark.asyncio
async def test_get_body_battery_handles_null_activity_events(app_with_health_wellness, mock_garmin_client):
    """A day whose bodyBatteryActivityEvent is an explicit null must not crash.

    `day.get('bodyBatteryActivityEvent', [])` returns None when the key is
    present but null, so `for event in ...` raised
    "'NoneType' object is not iterable".
    """
    mock_garmin_client.get_body_battery.return_value = [
        {
            "date": "2024-01-15",
            "charged": 100,
            "drained": 20,
            "bodyBatteryActivityEvent": None,
            "bodyBatteryDynamicFeedbackEvent": None,
        }
    ]

    result = await app_with_health_wellness.call_tool(
        "get_body_battery",
        {"start_date": "2024-01-15", "end_date": "2024-01-15"},
    )
    text = result[0][0].text
    assert "NoneType" not in text
    assert "Error" not in text
    assert "100" in text


@pytest.mark.asyncio
async def test_get_recovery_time_remaining_from_readiness(
    app_with_health_wellness, mock_garmin_client
):
    mock_garmin_client.get_training_readiness.return_value = [
        {
            "calendarDate": "2026-09-12",
            "timestampLocal": "2026-09-12T08:00:00",
            "recoveryTime": 720,
            "score": 64,
            "level": "MODERATE",
            "recoveryTimeChangePhrase": "NO_CHANGE_SLEEP",
        }
    ]

    result = await app_with_health_wellness.call_tool(
        "get_recovery_time_remaining",
        {"date": "2026-09-12"},
    )

    data = json.loads(result[0][0].text)
    assert data["remaining_hours"] == 12.0
    assert data["recovery_score"] == 64
    assert data["state"] == "recovering"
    assert data["source"] == "training_readiness"
    mock_garmin_client.get_training_readiness.assert_called_once_with("2026-09-12")


@pytest.mark.asyncio
async def test_get_recovery_time_remaining_ignores_stale_reached_zero_phrase(
    app_with_health_wellness, mock_garmin_client
):
    """#491: the watch showed ~20 h after a swim while the MCP reported 0.0."""
    mock_garmin_client.get_training_readiness.return_value = [
        {
            "calendarDate": "2026-10-31",
            "timestampLocal": "2026-10-31T17:35:03",
            "inputContext": "AFTER_POST_EXERCISE_RESET",
            "recoveryTime": 1222,
            "recoveryTimeFactorPercent": 67,
            "recoveryTimeChangePhrase": "REACHED_ZERO",
            "score": 61,
            "level": "MODERATE",
        }
    ]

    result = await app_with_health_wellness.call_tool(
        "get_recovery_time_remaining",
        {"date": "2026-10-31"},
    )

    data = json.loads(result[0][0].text)
    assert data["remaining_hours"] == 20.4
    assert data["state"] == "recovering"
    assert data["change_phrase"] == "REACHED_ZERO"


@pytest.mark.asyncio
async def test_get_recovery_time_remaining_unavailable(
    app_with_health_wellness, mock_garmin_client
):
    mock_garmin_client.get_training_readiness.return_value = []
    mock_garmin_client.get_morning_training_readiness.return_value = None
    mock_garmin_client.get_activities.return_value = []

    result = await app_with_health_wellness.call_tool(
        "get_recovery_time_remaining",
        {"date": "2026-09-12"},
    )

    data = json.loads(result[0][0].text)
    assert data["state"] == "unavailable"
    assert data["remaining_hours"] is None


@pytest.mark.asyncio
async def test_recovery_time_surfaces_failed_requests_instead_of_empty_sources(
    app_with_health_wellness, mock_garmin_client
):
    from garminconnect import GarminConnectConnectionError

    error = GarminConnectConnectionError("HTTP error: API Error 401 - expired")
    mock_garmin_client.get_training_readiness.side_effect = error
    mock_garmin_client.get_morning_training_readiness.side_effect = error
    mock_garmin_client.get_activities.side_effect = error
    result = await app_with_health_wellness.call_tool("get_recovery_time_remaining", {})
    assert result[0][0].text.startswith("Error retrieving recovery time remaining:")
    assert "401 - expired" in result[0][0].text
    assert "snapshots were empty" not in result[0][0].text


@pytest.mark.asyncio
async def test_get_stats_preserves_zero_floors(app_with_health_wellness, mock_garmin_client):
    """A measured zero is distinct from a missing floors measurement."""
    mock_garmin_client.get_stats.return_value = {
        "calendarDate": "2024-01-15",
        "totalSteps": 0,
        "floorsAscended": 0.0,
        "floorsDescended": 0,
    }
    result = await app_with_health_wellness.call_tool("get_stats", {"date": "2024-01-15"})
    data = json.loads(result[0][0].text)
    assert data["floors_ascended"] == 0.0
    assert data["floors_descended"] == 0
    assert data["total_steps"] == 0


@pytest.mark.asyncio
async def test_get_training_readiness_accepts_single_snapshot(
    app_with_health_wellness, mock_garmin_client
):
    """garminconnect 0.3.2 supports a single dictionary as well as a list."""
    mock_garmin_client.get_training_readiness.return_value = {
        "calendarDate": "2024-01-15",
        "score": 62,
        "level": "MODERATE",
        "recoveryTime": 330,
    }
    result = await app_with_health_wellness.call_tool(
        "get_training_readiness", {"date": "2024-01-15"}
    )
    assert json.loads(result[0][0].text) == [{
        "date": "2024-01-15", "score": 62, "level": "MODERATE", "recovery_time_hours": 5.5,
    }]


@pytest.mark.asyncio
async def test_get_body_battery_preserves_events_with_null_duration(
    app_with_health_wellness, mock_garmin_client
):
    """An unmeasured duration must not discard the other events or days."""
    mock_garmin_client.get_body_battery.return_value = [
        {"date": "2024-01-14", "charged": 70, "bodyBatteryActivityEvent": []},
        {
            "date": "2024-01-15",
            "charged": 80,
            "bodyBatteryActivityEvent": [
                {"eventType": "SLEEP", "durationInMilliseconds": None, "bodyBatteryImpact": 50},
                {"eventType": "ACTIVITY", "durationInMilliseconds": 0},
                {"eventType": "REST", "durationInMilliseconds": 120000},
            ],
        },
    ]
    result = await app_with_health_wellness.call_tool(
        "get_body_battery", {"start_date": "2024-01-14", "end_date": "2024-01-15"}
    )
    data = json.loads(result[0][0].text)
    assert [day["charged"] for day in data] == [70, 80]
    events = data[1]["events"]
    assert events[0]["type"] == "SLEEP"
    assert events[0]["body_battery_impact"] == 50
    assert "duration_minutes" not in events[0]
    assert events[1]["duration_minutes"] == 0
    assert events[2]["duration_minutes"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, arguments", [
    ("get_sleep_summary", {"date": "2024-01-15"}),
    ("get_sleep_summary_range", {"start_date": "2024-01-15", "end_date": "2024-01-15"}),
])
@pytest.mark.parametrize("metric, expected", [
    ("resting_heart_rate_bpm", 49),
    ("restless_moments_count", 0),
    ("avg_spo2_percent", 95),
    ("lowest_spo2_percent", 89),
])
async def test_sleep_summaries_accept_top_level_metrics_and_uppercase_spo2(
    app_with_health_wellness, mock_garmin_client, tool, arguments, metric, expected
):
    """Retain physiology supplied outside dailySleepDTO and with SPO2 casing."""
    mock_garmin_client.get_sleep_data.return_value = {
        "dailySleepDTO": {"sleepTimeSeconds": 25200},
        "restingHeartRate": 49,
        "restlessMomentsCount": 0,
        "wellnessSpO2SleepSummaryDTO": {"averageSPO2": 95, "lowestSPO2": 89},
    }
    result = await app_with_health_wellness.call_tool(tool, arguments)
    data = json.loads(result[0][0].text)
    summary = data["nights"][0] if tool.endswith("range") else data
    assert summary[metric] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    Exception("transient API error"),
    GarminConnectAuthenticationError("expired"),
    GarminConnectTooManyRequestsError("rate limited"),
    GarminConnectConnectionError("HTTP error: API Error 401 - expired"),
    GarminConnectConnectionError("HTTP error: API Error 429 - rate limited"),
])
async def test_sleep_summary_range_surfaces_request_failures(
    app_with_health_wellness, mock_garmin_client, error
):
    """Authentication and transport failures are errors, rather than absent sleep."""
    mock_garmin_client.get_sleep_data.side_effect = error
    result = await app_with_health_wellness.call_tool(
        "get_sleep_summary_range", {"start_date": "2024-01-13", "end_date": "2024-01-15"}
    )
    text = result[0][0].text
    assert text.startswith("Error retrieving sleep data for 2024-01-13:")
    assert str(error) in text
    mock_garmin_client.get_sleep_data.assert_called_once_with("2024-01-13")


@pytest.mark.asyncio
async def test_training_readiness_empty_dictionary_remains_no_data(
    app_with_health_wellness, mock_garmin_client
):
    mock_garmin_client.get_training_readiness.return_value = {}
    result = await app_with_health_wellness.call_tool("get_training_readiness", {"date": "2024-01-15"})
    assert result[0][0].text == "No training readiness data found for 2024-01-15"


def _lifestyle_day(date, filled=True):
    """dailyLog response in the shape the live API returns (2026-11)."""
    if not filled:
        return {
            "calendarDate": date,
            "dailyLogsReport": [
                {"behaviourId": 2, "name": "Morning Caffeine", "category": "LIFESTYLE",
                 "measurementType": "QUANTITY", "calendarDate": date,
                 "details": [{"subTypeId": 1, "subTypeName": "COFFEE"},
                             {"subTypeId": 2, "subTypeName": "TEA"}]},
                {"behaviourId": 35, "name": "Illness", "category": "LIFE_STATUS",
                 "measurementType": "NONE", "calendarDate": date},
            ],
        }
    return {
        "calendarDate": date,
        "dailyLogsReport": [
            {"behaviourId": 1, "name": "Alcohol", "category": "LIFESTYLE",
             "measurementType": "QUANTITY", "calendarDate": date, "logStatus": "NO"},
            {"behaviourId": 2, "name": "Morning Caffeine", "category": "LIFESTYLE",
             "measurementType": "QUANTITY", "calendarDate": date, "logStatus": "YES",
             "details": [{"subTypeId": 1, "subTypeName": "COFFEE", "amount": 2}]},
            {"behaviourId": 100001, "name": "Evening Stretching", "category": "CUSTOM",
             "measurementType": "NONE", "calendarDate": date, "logStatus": "YES"},
        ],
    }


@pytest.mark.asyncio
async def test_get_lifestyle_logging_range_compacts_days(app_with_health_wellness, mock_garmin_client):
    """Only YES behaviours with amounts are kept; unfilled days go to not_logged"""
    mock_garmin_client.get_lifestyle_logging_data.side_effect = lambda d: _lifestyle_day(
        d, filled=d != "2026-11-14"
    )

    result = await app_with_health_wellness.call_tool(
        "get_lifestyle_logging_range",
        {"start_date": "2026-11-13", "end_date": "2026-11-14"},
    )
    data = json.loads(result[0][0].text if isinstance(result, tuple) else result[0].text)

    assert data["not_logged"] == ["2026-11-14"]
    assert data["days"] == [
        {
            "date": "2026-11-13",
            "yes": [
                {"name": "Morning Caffeine", "category": "LIFESTYLE", "amounts": {"COFFEE": 2}},
                {"name": "Evening Stretching", "category": "CUSTOM"},
            ],
        }
    ]
    assert mock_garmin_client.get_lifestyle_logging_data.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", [{"amount": 3}, {"subTypeName": None, "amount": 3}])
async def test_get_lifestyle_logging_range_amount_without_sub_type(
    app_with_health_wellness, mock_garmin_client, detail
):
    """A quantity without a sub-type is reported as "amount", not "null\""""
    mock_garmin_client.get_lifestyle_logging_data.return_value = {
        "dailyLogsReport": [
            {"name": "Water", "category": "CUSTOM", "logStatus": "YES", "details": [detail]}
        ]
    }

    result = await app_with_health_wellness.call_tool(
        "get_lifestyle_logging_range",
        {"start_date": "2026-11-13", "end_date": "2026-11-13"},
    )
    data = json.loads(result[0][0].text if isinstance(result, tuple) else result[0].text)

    assert data["days"][0]["yes"][0]["amounts"] == {"amount": 3}


@pytest.mark.asyncio
async def test_get_lifestyle_logging_range_include_no(app_with_health_wellness, mock_garmin_client):
    """include_no adds the behaviours explicitly marked NO"""
    mock_garmin_client.get_lifestyle_logging_data.side_effect = _lifestyle_day

    result = await app_with_health_wellness.call_tool(
        "get_lifestyle_logging_range",
        {"start_date": "2026-11-13", "end_date": "2026-11-13", "include_no": True},
    )
    data = json.loads(result[0][0].text if isinstance(result, tuple) else result[0].text)

    assert data["days"][0]["no"] == ["Alcohol"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start, end, message",
    [
        ("2026-11-14", "2026-11-13", "must not be before"),
        ("2026-01-01", "2026-12-31", "at most 90 days"),
        ("14/11/2026", "2026-11-14", "YYYY-MM-DD"),
    ],
)
async def test_get_lifestyle_logging_range_rejects_bad_ranges(
    app_with_health_wellness, mock_garmin_client, start, end, message
):
    """Invalid ranges are rejected before any API call"""
    result = await app_with_health_wellness.call_tool(
        "get_lifestyle_logging_range", {"start_date": start, "end_date": end}
    )
    text = result[0][0].text if isinstance(result, tuple) else result[0].text

    assert message in text
    mock_garmin_client.get_lifestyle_logging_data.assert_not_called()


@pytest.mark.asyncio
async def test_get_lifestyle_logging_range_exception(app_with_health_wellness, mock_garmin_client):
    """A failed request stops the range and names the failed date"""
    mock_garmin_client.get_lifestyle_logging_data.side_effect = [
        _lifestyle_day("2026-11-13"),
        Exception("API Error"),
    ]

    result = await app_with_health_wellness.call_tool(
        "get_lifestyle_logging_range",
        {"start_date": "2026-11-13", "end_date": "2026-11-14"},
    )
    text = result[0][0].text if isinstance(result, tuple) else result[0].text

    assert text == "Error retrieving lifestyle logging data for 2026-11-14: API Error"


LIFESTYLE_DATE = "2026-11-13"


class _LifestyleLog:
    """Garmin's behaviours and daily log, in the shapes the live API returns."""

    def __init__(self, client):
        self.entries = {1: {"logStatus": "NO"}, 35: {}, 100002: {}}
        self.writes = []
        client.get_lifestyle_behaviors.side_effect = self.behaviors
        client.get_lifestyle_logging_data.side_effect = self.daily_log
        client.log_lifestyle_behavior.side_effect = self.log
        client.clear_lifestyle_behavior_log.side_effect = self.clear

    def behaviors(self, date):
        return [
            {"behaviourId": 1, "name": "Alcohol", "category": "LIFESTYLE",
             "measurementType": "QUANTITY", "tracked": True,
             "subTypes": [{"subTypeId": 4, "name": "BEER"}, {"subTypeId": 5, "name": "WINE"}]},
            {"behaviourId": 35, "name": "Illness", "category": "LIFE_STATUS",
             "measurementType": "NONE", "tracked": True, "subTypes": None},
            {"behaviourId": 100002, "name": "Glasses of water", "category": "CUSTOM",
             "measurementType": "QUANTITY", "tracked": True, "subTypes": None},
            {"behaviourId": 7, "name": "Travel", "category": "LIFESTYLE",
             "measurementType": "NONE", "tracked": False, "subTypes": None},
        ]

    def daily_log(self, date):
        return {
            "calendarDate": date,
            "dailyLogsReport": [{"behaviourId": i, **e} for i, e in self.entries.items()],
        }

    def log(self, behavior_id, date, logged, amount, sub_type_amounts):
        self.writes.append(("log", behavior_id, date))
        entry = {"logStatus": "YES" if logged else "NO"}
        if amount is not None:
            entry["details"] = [{"amount": amount}]
        elif sub_type_amounts:
            entry["details"] = [
                {"subTypeId": int(k), "subTypeName": "", "amount": v}
                for k, v in sub_type_amounts.items()
            ]
        self.entries[behavior_id] = entry

    def clear(self, behavior_id, date):
        self.writes.append(("clear", behavior_id, date))
        self.entries[behavior_id] = {}


@pytest.fixture
def lifestyle(mock_garmin_client):
    return _LifestyleLog(mock_garmin_client)


async def _lifestyle_call(app, tool, **arguments):
    result = await app.call_tool(tool, {"date": LIFESTYLE_DATE, **arguments})
    return result[0][0].text if isinstance(result, tuple) else result[0].text


@pytest.mark.asyncio
async def test_get_lifestyle_behaviors(app_with_health_wellness, lifestyle):
    """Tracked behaviours come with their type and sub-type IDs"""
    tracked = json.loads(await _lifestyle_call(app_with_health_wellness, "get_lifestyle_behaviors"))
    every = json.loads(
        await _lifestyle_call(app_with_health_wellness, "get_lifestyle_behaviors", tracked_only=False)
    )

    assert tracked[0] == {
        "behavior_id": 1, "name": "Alcohol", "category": "LIFESTYLE",
        "type": "QUANTITY", "tracked": True,
        "sub_types": [{"sub_type_id": 4, "name": "BEER"}, {"sub_type_id": 5, "name": "WINE"}],
    }
    assert [b["behavior_id"] for b in tracked] == [1, 35, 100002]
    assert [b["behavior_id"] for b in every] == [1, 35, 100002, 7]


@pytest.mark.asyncio
async def test_get_lifestyle_behaviors_none_tracked(app_with_health_wellness, mock_garmin_client):
    """Untracked behaviors exist, so the message must not say there are none."""
    mock_garmin_client.get_lifestyle_behaviors.return_value = [
        {"behaviorId": 1, "name": "Example", "tracked": False}
    ]

    text = await _lifestyle_call(app_with_health_wellness, "get_lifestyle_behaviors")
    assert "are tracked on" in text
    assert "tracked_only=false" in text

    mock_garmin_client.get_lifestyle_behaviors.return_value = []
    text = await _lifestyle_call(app_with_health_wellness, "get_lifestyle_behaviors")
    assert "No lifestyle behaviors found" in text


@pytest.mark.asyncio
async def test_get_lifestyle_behaviors_exception(app_with_health_wellness, mock_garmin_client):
    mock_garmin_client.get_lifestyle_behaviors.side_effect = Exception("API Error")

    text = await _lifestyle_call(app_with_health_wellness, "get_lifestyle_behaviors")

    assert text == "Error retrieving lifestyle behaviors: API Error"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments, before, saved",
    [
        ({"behavior_id": 35, "logged": True}, "NOT_RECORDED", {"status": "YES"}),
        ({"behavior_id": "35", "logged": False}, "NOT_RECORDED", {"status": "NO"}),
        ({"behavior_id": 100002, "logged": True, "amount": 3}, "NOT_RECORDED",
         {"status": "YES", "amounts": {"amount": 3}}),
        ({"behavior_id": 1, "logged": True, "sub_type_amounts": {"4": 2, "5": 1}}, "NO",
         {"status": "YES", "amounts": {"4": 2, "5": 1}}),
    ],
)
async def test_log_lifestyle_behavior_reads_back(
    app_with_health_wellness, lifestyle, arguments, before, saved
):
    """A yes, a no and both kinds of count are saved, and nothing else changes"""
    others = {i: e for i, e in lifestyle.entries.items() if i != int(arguments["behavior_id"])}

    data = json.loads(
        await _lifestyle_call(app_with_health_wellness, "log_lifestyle_behavior", **arguments)
    )

    assert data["verified"] is True
    assert data["before"] == {"status": before}
    assert data["saved"] == saved
    assert lifestyle.writes == [("log", int(arguments["behavior_id"]), LIFESTYLE_DATE)]
    assert others.items() <= lifestyle.entries.items()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"behavior_id": 999, "logged": True}, "No behavior with ID 999"),
        ({"behavior_id": 7, "logged": True}, "Travel is not tracked"),
        ({"behavior_id": 35, "logged": True, "amount": 1}, "takes no amount"),
        ({"behavior_id": 35, "logged": False, "amount": 1}, "only be given with logged=true"),
        ({"behavior_id": 100002, "logged": True}, "give amount"),
        ({"behavior_id": 1, "logged": True}, "give sub_type_amounts"),
        ({"behavior_id": 1, "logged": True, "amount": 2}, "give sub_type_amounts"),
        ({"behavior_id": 1, "logged": True, "sub_type_amounts": {"9": 1}}, "no sub-type 9"),
    ],
)
async def test_log_lifestyle_behavior_refuses_before_writing(
    app_with_health_wellness, lifestyle, arguments, message
):
    data = json.loads(
        await _lifestyle_call(app_with_health_wellness, "log_lifestyle_behavior", **arguments)
    )

    assert message in data["message"]
    assert data["write_committed"] is False
    assert lifestyle.writes == []


@pytest.mark.asyncio
async def test_log_lifestyle_behavior_failed_write(
    app_with_health_wellness, lifestyle, mock_garmin_client
):
    """A timeout after sending may have saved the entry, and is not repeated"""
    mock_garmin_client.log_lifestyle_behavior.side_effect = TimeoutError("timed out")

    data = json.loads(
        await _lifestyle_call(
            app_with_health_wellness, "log_lifestyle_behavior", behavior_id=35, logged=True
        )
    )

    assert data["write_committed"] == "unknown"
    assert "get_lifestyle_logging_data" in data["hint"]
    mock_garmin_client.log_lifestyle_behavior.assert_called_once()


@pytest.mark.asyncio
async def test_log_lifestyle_behavior_unconfirmed(
    app_with_health_wellness, lifestyle, mock_garmin_client
):
    """An accepted write is not reported as failed or as verified without proof"""
    log = lifestyle.daily_log(LIFESTYLE_DATE)
    mock_garmin_client.get_lifestyle_logging_data.side_effect = [log, log, log, Exception("down")]

    differs = json.loads(
        await _lifestyle_call(
            app_with_health_wellness, "log_lifestyle_behavior", behavior_id=35, logged=True
        )
    )
    unread = json.loads(
        await _lifestyle_call(
            app_with_health_wellness, "log_lifestyle_behavior", behavior_id=35, logged=True
        )
    )

    assert (differs["write_committed"], differs["verified"]) == (True, False)
    assert differs["saved"] == {"status": "NOT_RECORDED"}
    assert (unread["write_committed"], unread["verified"]) == (True, False)
    assert unread["confirmation_error"] == "down"


@pytest.mark.asyncio
async def test_clear_lifestyle_behavior_log(app_with_health_wellness, lifestyle):
    """Clearing previews first and ends in "not recorded", not in a no"""
    tool = "clear_lifestyle_behavior_log"

    preview = json.loads(await _lifestyle_call(app_with_health_wellness, tool, behavior_id=1))
    assert preview["status"] == "needs_confirmation"
    assert preview["entry"] == {"status": "NO"}
    assert lifestyle.writes == []

    done = json.loads(
        await _lifestyle_call(app_with_health_wellness, tool, behavior_id=1, confirm=True)
    )
    assert done["verified"] is True
    assert done["saved"] == {"status": "NOT_RECORDED"}

    again = await _lifestyle_call(app_with_health_wellness, tool, behavior_id=1, confirm=True)
    assert again == f"Alcohol has no entry on {LIFESTYLE_DATE}."
    assert lifestyle.writes == [("clear", 1, LIFESTYLE_DATE)]


@pytest.mark.asyncio
async def test_clear_lifestyle_behavior_log_exception(
    app_with_health_wellness, lifestyle, mock_garmin_client
):
    mock_garmin_client.clear_lifestyle_behavior_log.side_effect = Exception("API Error")

    data = json.loads(
        await _lifestyle_call(
            app_with_health_wellness, "clear_lifestyle_behavior_log", behavior_id=1, confirm=True
        )
    )

    assert data["message"] == "Error clearing lifestyle behavior: API Error"
