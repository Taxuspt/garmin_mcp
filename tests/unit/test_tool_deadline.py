"""One tool call has an overall time limit, however many requests it makes."""
import datetime
import json
import threading
import time
from unittest.mock import Mock

import pytest
from mcp.server.fastmcp import FastMCP

import garmin_mcp
from garmin_mcp import (
    _GarminProxy,
    _PendingGarminClient,
    _resolve_call_timeout,
    _resolve_tool_timeout,
    _ToolFilter,
    health_wellness,
    training,
)
from garmin_mcp.tool_deadline import ToolDeadlineExceeded, remaining, tool_deadline
from garmin_mcp.write_errors import WriteTracker


@pytest.fixture(autouse=True)
def no_grace(monkeypatch):
    monkeypatch.setattr(garmin_mcp, "_MIN_REQUEST_TIME", 0.0)


def test_requests_are_unlimited_outside_a_tool_call():
    assert remaining() is None
    with tool_deadline(0):
        assert remaining() is None


def test_no_request_is_sent_after_the_deadline():
    client = Mock()
    with tool_deadline(0.01):
        time.sleep(0.02)
        with pytest.raises(ToolDeadlineExceeded, match="was not sent") as caught:
            _GarminProxy(client, timeout=5).get_stats()
    assert caught.value.sent is False
    client.get_stats.assert_not_called()


@pytest.mark.parametrize("call_timeout", [0, 30])
def test_a_request_is_cut_off_at_the_deadline(call_timeout):
    release = threading.Event()
    client = Mock()
    client.get_stats.side_effect = lambda: release.wait(30)
    try:
        started = time.monotonic()
        with tool_deadline(0.05), pytest.raises(ToolDeadlineExceeded) as caught:
            _GarminProxy(client, timeout=call_timeout).get_stats()
        assert time.monotonic() - started < 5
        assert caught.value.sent is True
        assert "first check whether it was saved" in str(caught.value)
    finally:
        release.set()


def test_the_request_limit_still_applies_within_a_tool_call():
    release = threading.Event()
    client = Mock()
    client.get_stats.side_effect = lambda: release.wait(30)
    try:
        with tool_deadline(30), pytest.raises(TimeoutError, match="GARMIN_MCP_CALL_TIMEOUT") as caught:
            _GarminProxy(client, timeout=0.05).get_stats()
        assert not isinstance(caught.value, ToolDeadlineExceeded)
    finally:
        release.set()


def test_a_request_sent_near_the_deadline_gets_time_to_finish(monkeypatch):
    """Otherwise a write that would succeed is reported as uncertain."""
    monkeypatch.setattr(garmin_mcp, "_MIN_REQUEST_TIME", 10.0)
    client = Mock()
    client.upload.side_effect = lambda: time.sleep(0.2) or "saved"
    with tool_deadline(0.05):
        assert _GarminProxy(client, timeout=90).upload() == "saved"


def test_login_wait_respects_the_deadline():
    started = time.monotonic()
    with tool_deadline(0.05), pytest.raises(RuntimeError, match="login did not finish"):
        _PendingGarminClient(timeout=30).get_stats
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("sent, committed", [(False, False), (True, "unknown")])
def test_write_outcome_after_the_deadline(sent, committed):
    tracker = WriteTracker("t", "Error")
    tracker.sending()
    data = json.loads(tracker.error(ToolDeadlineExceeded("late", sent=sent)))
    assert data["write_committed"] == committed


async def test_registered_tools_run_under_the_deadline(monkeypatch):
    monkeypatch.setenv("GARMIN_MCP_TOOL_TIMEOUT", "50")
    app = _ToolFilter(FastMCP("t"), set(), set())

    @app.tool()
    async def show_remaining() -> str:
        """Report the time left."""
        return str(remaining())

    first = float((await app.call_tool("show_remaining", {}))[0].text)
    second = float((await app.call_tool("show_remaining", {}))[0].text)
    assert 40 < first <= 50
    assert 40 < second <= 50  # each call gets its own limit
    assert remaining() is None


@pytest.mark.parametrize("call, tool, expected", [
    (None, None, 180.0),
    ("30", None, 180.0),
    ("300", None, 300.0),  # never shorter than one request may take
    ("0", None, 0.0),  # limits were turned off before this one existed
    ("0", "60", 60.0),
    (None, "0", 0.0),
    (None, "-1", 0.0),
    (None, "bogus", 180.0),
])
def test_resolve_tool_timeout(monkeypatch, call, tool, expected):
    for name, value in (("CALL", call), ("TOOL", tool)):
        monkeypatch.delenv(f"GARMIN_MCP_{name}_TIMEOUT", raising=False)
        if value is not None:
            monkeypatch.setenv(f"GARMIN_MCP_{name}_TIMEOUT", value)
    assert _resolve_tool_timeout() == expected


@pytest.mark.parametrize("value", ["inf", "nan", "1e30"])
def test_unusable_timeouts_fall_back_to_the_default(monkeypatch, value):
    """Regression: inf broke every call with OverflowError."""
    monkeypatch.setenv("GARMIN_MCP_CALL_TIMEOUT", value)
    assert _resolve_call_timeout() == 90.0


def _until_deadline(days, value):
    """Answer for ``days`` days, then behave as the proxy does when out of time."""
    calls = []

    def fetch(date):
        calls.append(date)
        if len(calls) > days:
            raise ToolDeadlineExceeded("ran out of time", sent=False)
        return value(date)

    fetch.calls = calls
    return fetch


def _status(date):
    return {"mostRecentTrainingStatus": {"latestTrainingStatusData": {"1": {
        "calendarDate": date, "acuteTrainingLoadDTO": {"dailyTrainingLoadAcute": 100},
    }}}}


RANGE_TOOLS = [
    (health_wellness, "get_sleep_summary_range", "get_sleep_data",
     lambda d: {"dailySleepDTO": {"calendarDate": d, "sleepTimeSeconds": 28800}}, "nights"),
    (health_wellness, "get_lifestyle_logging_range", "get_lifestyle_logging_data",
     lambda d: None, "not_logged"),
    (training, "get_training_load_trend", "get_training_status", _status, "trend"),
    (training, "get_hrv_trend", "get_hrv_data",
     lambda d: {"hrvSummary": {"lastNightAvg": 50}}, "trend"),
    (training, "get_vo2max_trend", "get_training_status",
     lambda d: {"mostRecentVO2Max": {"generic": {"calendarDate": d, "vo2MaxValue": 50.0}}}, "trend"),
    (training, "get_respiration_trend", "get_respiration_data",
     lambda d: {"avgSleepRespirationValue": 14}, "trend"),
]


async def _range(module, tool, method, fetch):
    client = Mock()
    client.get_devices.return_value = []
    client.garmin_connect_metrics_url = None
    setattr(client, method, fetch)
    module.configure(client)
    app = module.register_tools(FastMCP("t"))
    result = await app.call_tool(tool, {"start_date": "2026-03-01", "end_date": "2026-03-20"})
    return result[0][0].text


@pytest.mark.parametrize("module, tool, method, value, key", RANGE_TOOLS, ids=[t[1] for t in RANGE_TOOLS])
async def test_range_tools_return_the_days_read(module, tool, method, value, key):
    fetch = _until_deadline(5, value)

    data = json.loads(await _range(module, tool, method, fetch))

    assert len(fetch.calls) == 6
    assert len(data[key]) == 5
    assert data["incomplete"] is True
    assert data["continue_from"] == "2026-03-06"
    assert "start_date=2026-03-06" in data["warning"]


@pytest.mark.parametrize("module, tool, method, value, key", RANGE_TOOLS, ids=[t[1] for t in RANGE_TOOLS])
async def test_range_tools_fail_if_nothing_was_read(module, tool, method, value, key):
    """continue_from equal to start_date would invite an endless loop."""
    text = await _range(module, tool, method, _until_deadline(0, value))
    assert text.startswith("Error")
    assert "ran out of time" in text


@pytest.mark.parametrize("module, tool, method, value, key", RANGE_TOOLS, ids=[t[1] for t in RANGE_TOOLS])
async def test_complete_ranges_are_not_marked_incomplete(module, tool, method, value, key):
    data = json.loads(await _range(module, tool, method, _until_deadline(99, value)))
    assert "incomplete" not in data


async def test_partial_range_without_data_is_not_reported_as_no_data():
    fetch = _until_deadline(3, lambda d: None)
    data = json.loads(await _range(training, "get_hrv_trend", "get_hrv_data", fetch))
    assert (data["days_with_data"], data["continue_from"]) == (0, "2026-03-04")


async def test_a_slow_range_ends_at_the_deadline_end_to_end(monkeypatch):
    """Through the real registration and proxy: the reproduction in the bug report."""
    monkeypatch.setenv("GARMIN_MCP_TOOL_TIMEOUT", "0.5")
    client = Mock()
    client.get_hrv_data.side_effect = lambda d: time.sleep(0.1) or {
        "hrvSummary": {"lastNightAvg": 50}
    }
    training.configure(_GarminProxy(client, timeout=30))
    app = training.register_tools(_ToolFilter(FastMCP("t"), set(), set()))
    end = datetime.date(2026, 3, 1) + datetime.timedelta(days=29)

    started = time.monotonic()
    result = await app.call_tool(
        "get_hrv_trend", {"start_date": "2026-03-01", "end_date": end.isoformat()}
    )
    elapsed = time.monotonic() - started

    data = json.loads(result[0].text)
    assert elapsed < 2.5  # 30 days take 3 s without the limit
    assert data["incomplete"] is True
    assert 1 <= data["days_with_data"] < 10
