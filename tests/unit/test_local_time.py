"""Local-time handling for writes when the server runs in another zone (#422)."""

import datetime
import json
import time

import pytest
from garminconnect import Garmin
from garminconnect.fit import FitEncoder
from mcp.server.fastmcp import FastMCP
from unittest.mock import Mock

from garmin_mcp import data_management, devices
from garmin_mcp.local_time import format_epoch_ms, resolve_local_time


@pytest.fixture
def utc_host(monkeypatch):
    """Run the test as if the server host's zone were UTC (e.g. Docker)."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def client():
    client = Mock()
    client.add_body_composition.return_value = {}
    client.set_blood_pressure.return_value = {}
    data_management.configure(client)
    devices.configure(client)
    return client


async def _call(module, tool, args):
    app = module.register_tools(FastMCP("t"))
    result = await app.call_tool(tool, args)
    return result[0][0].text


def _fit_instant(iso):
    """The UTC instant garminconnect writes for a timestamp string.

    garminconnect parses it with fromisoformat, attaches the Garmin profile's
    zone only when it is naive, and encodes datetime.timestamp(). The tools
    must always send an offset, so a naive string here is a bug.
    """
    dt = datetime.datetime.fromisoformat(iso)
    assert dt.tzinfo is not None, f"timestamp sent without a UTC offset: {iso}"
    seconds = FitEncoder.timestamp(None, dt)
    return datetime.datetime.fromtimestamp(seconds + 631065600, datetime.timezone.utc)


@pytest.mark.asyncio
async def test_body_composition_date_lands_on_users_day(utc_host, client, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/Los_Angeles")

    await _call(data_management, "add_body_composition", {"date": "2026-10-12", "weight": 70.0})

    sent = client.add_body_composition.call_args.args[0]
    # Noon in Los Angeles, not midnight UTC (17:00 the previous day in LA).
    assert _fit_instant(sent) == datetime.datetime(2026, 10, 12, 19, 0, tzinfo=datetime.timezone.utc)


@pytest.mark.asyncio
async def test_body_composition_accepts_local_timestamp(utc_host, client, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "Europe/Berlin")

    await _call(data_management, "add_body_composition", {"date": "2026-10-12T07:30", "weight": 70.0})

    sent = client.add_body_composition.call_args.args[0]
    assert _fit_instant(sent) == datetime.datetime(2026, 10, 12, 5, 30, tzinfo=datetime.timezone.utc)


@pytest.mark.asyncio
async def test_blood_pressure_timestamp_in_users_zone(utc_host, client, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/New_York")

    await _call(data_management, "set_blood_pressure", {
        "systolic": 120, "diastolic": 80, "pulse": 60, "timestamp": "2026-10-12T07:15:00",
    })

    kwargs = client.set_blood_pressure.call_args.kwargs
    assert kwargs["timestamp"] == "2026-10-12T07:15:00-04:00"


@pytest.mark.asyncio
async def test_blood_pressure_library_sends_local_and_gmt_times(utc_host, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/New_York")
    client = Garmin.__new__(Garmin)
    client.garmin_connect_set_blood_pressure_endpoint = "/bloodpressure"
    client.client = Mock()
    client.client.post.return_value.json.return_value = {}
    data_management.configure(client)

    await _call(data_management, "set_blood_pressure", {
        "systolic": 120, "diastolic": 80, "pulse": 60, "timestamp": "2026-11-02T18:36:00",
    })

    payload = client.client.post.call_args.kwargs["json"]
    assert payload["measurementTimestampLocal"].startswith("2026-11-02T18:36:00")
    assert payload["measurementTimestampGMT"].startswith("2026-11-02T23:36:00")


@pytest.mark.asyncio
async def test_blood_pressure_now_uses_configured_zone(client, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/New_York")
    before = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    await _call(data_management, "set_blood_pressure", {"systolic": 120, "diastolic": 80, "pulse": 60})
    after = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    sent = datetime.datetime.fromisoformat(client.set_blood_pressure.call_args.kwargs["timestamp"])
    assert sent.utcoffset() in (datetime.timedelta(hours=-4), datetime.timedelta(hours=-5))
    assert before <= sent.astimezone(datetime.timezone.utc) <= after


@pytest.mark.asyncio
async def test_invalid_garmin_tz_is_reported(client, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "Mars/Olympus")

    text = await _call(data_management, "add_body_composition", {"date": "2026-10-12", "weight": 70.0})

    assert "GARMIN_TZ" in text
    client.add_body_composition.assert_not_called()


def test_last_upload_time_has_an_offset(utc_host, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "Asia/Tokyo")
    # 2026-10-12T00:00:00Z
    assert format_epoch_ms(1791763200000) == "2026-10-12T09:00:00+09:00"
    monkeypatch.delenv("GARMIN_TZ")
    assert format_epoch_ms(1791763200000) == "2026-10-12T00:00:00+00:00"


def test_offset_in_input_is_kept(utc_host, monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/Los_Angeles")
    dt = resolve_local_time("2026-10-12T07:00:00+02:00")
    assert dt.utcoffset() == datetime.timedelta(hours=2)
    assert _fit_instant(dt.isoformat()) == datetime.datetime(
        2026, 10, 12, 5, 0, tzinfo=datetime.timezone.utc
    )


@pytest.mark.parametrize("host_zone", ["UTC", "America/Los_Angeles", "Asia/Tokyo"])
def test_unzoned_input_and_fit_encoding_do_not_depend_on_host(host_zone, monkeypatch):
    monkeypatch.delenv("GARMIN_TZ", raising=False)
    with monkeypatch.context() as host:
        host.setenv("TZ", host_zone)
        time.tzset()
        try:
            expected = datetime.datetime(2026, 11, 2, 18, 36, tzinfo=datetime.timezone.utc)
            dt = resolve_local_time("2026-11-02T18:36:00")
            assert dt == expected
            assert _fit_instant(dt.isoformat()) == expected
            assert resolve_local_time("2026-11-02") == datetime.datetime(
                2026, 11, 2, 12, tzinfo=datetime.timezone.utc
            )
        finally:
            host.undo()
            time.tzset()


def test_zone_offsets_follow_seasons_and_explicit_offsets_override(monkeypatch):
    monkeypatch.setenv("GARMIN_TZ", "America/New_York")
    assert resolve_local_time("2026-07-01T12:00").utcoffset() == datetime.timedelta(hours=-4)
    assert resolve_local_time("2026-11-02T18:36").utcoffset() == datetime.timedelta(hours=-5)
    assert resolve_local_time("2026-11-02T18:36:00Z").utcoffset() == datetime.timedelta(0)
    assert resolve_local_time("2026-11-02T18:36:00+02:00").utcoffset() == datetime.timedelta(hours=2)


def test_dst_rollback_instants_stay_distinct(monkeypatch):
    """Both occurrences of a repeated wall time encode their own instant."""
    monkeypatch.setenv("GARMIN_TZ", "America/Los_Angeles")
    for hour in (8, 9):
        instant = datetime.datetime(2026, 11, 1, hour, 30, tzinfo=datetime.timezone.utc)
        dt = resolve_local_time(instant.isoformat())
        assert _fit_instant(dt.isoformat(timespec="seconds")) == instant


@pytest.mark.asyncio
async def test_body_composition_never_writes_wrong_dst_occurrence(client, monkeypatch):
    monkeypatch.delenv("GARMIN_TZ", raising=False)
    with monkeypatch.context() as host:
        host.setenv("TZ", "America/Los_Angeles")
        time.tzset()
        try:
            for hour in (8, 9):
                client.add_body_composition.reset_mock()
                text = await _call(data_management, "add_body_composition", {
                    "date": f"2026-11-01T{hour:02d}:30:00Z", "weight": 70.0,
                })
                sent = client.add_body_composition.call_args.args[0]
                assert _fit_instant(sent) == datetime.datetime(
                    2026, 11, 1, hour, 30, tzinfo=datetime.timezone.utc
                ), text
        finally:
            host.undo()
            time.tzset()


def test_host_fallback_uses_the_offset_of_the_given_date(monkeypatch):
    """Not today's offset, which is wrong on the other side of a DST change."""
    monkeypatch.delenv("GARMIN_TZ", raising=False)
    client = Mock()
    # What garminconnect returns when it can't read the profile.
    client.now.side_effect = lambda: datetime.datetime.now().astimezone()
    with monkeypatch.context() as host:
        host.setenv("TZ", "America/New_York")
        time.tzset()
        try:
            for value, hours in (("2026-07-01T12:00", -4), ("2026-12-01T12:00", -5)):
                dt = resolve_local_time(value, client)
                assert dt.utcoffset() == datetime.timedelta(hours=hours)
        finally:
            host.undo()
            time.tzset()


def test_bad_date_is_rejected(monkeypatch):
    monkeypatch.delenv("GARMIN_TZ", raising=False)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        resolve_local_time("10/12/2026")


@pytest.fixture
def weight_client():
    from garmin_mcp import weight_management

    client = Mock()
    client.add_weigh_in.return_value = {}
    weight_management.configure(client)
    return weight_management, client


@pytest.mark.asyncio
async def test_weigh_in_keeps_callers_offset_when_zone_is_unknown(utc_host, weight_client):
    module, client = weight_client

    out = json.loads(await _call(module, "add_weigh_in", {
        "weight": 80.0, "timestamp": "2026-11-02T07:05:00-05:00"
    }))

    sent = client.add_weigh_in.call_args.kwargs["timestamp"]
    assert sent == "2026-11-02T07:05:00-05:00"
    assert out["timestamp_local"] == "2026-11-02T07:05:00-05:00"
    assert out["timestamp_gmt"] == "2026-11-02T12:05:00+00:00"


@pytest.mark.asyncio
async def test_weigh_in_unzoned_timestamp_uses_garmin_tz(utc_host, weight_client, monkeypatch):
    module, client = weight_client
    monkeypatch.setenv("GARMIN_TZ", "America/New_York")

    await _call(module, "add_weigh_in", {"weight": 80.0, "timestamp": "2026-11-02T07:05:00"})

    sent = datetime.datetime.fromisoformat(client.add_weigh_in.call_args.kwargs["timestamp"])
    assert sent.utcoffset() == datetime.timedelta(hours=-5)


@pytest.mark.asyncio
async def test_weigh_in_payload_has_users_wall_time(utc_host, weight_client):
    """Through the real library: local wall time stays, GMT is converted."""
    module, _ = weight_client
    garmin = Garmin()
    garmin.client = Mock()
    garmin.client.post.return_value.json.return_value = {}
    module.configure(garmin)

    await _call(module, "add_weigh_in", {"weight": 80.0, "timestamp": "2026-11-02T07:05:00-05:00"})

    payload = garmin.client.post.call_args.kwargs["json"]
    assert payload["dateTimestamp"] == "2026-11-02T07:05:00.000"
    assert payload["gmtTimestamp"] == "2026-11-02T12:05:00.000"


def _real_client(module, profile_zone):
    """The real library with only its HTTP client mocked."""
    garmin = Garmin()
    garmin.display_name = "tester"
    garmin.client = Mock()
    garmin.client.connectapi.return_value = {"timeZone": profile_zone}
    garmin.client.post.return_value.json.return_value = {}
    module.configure(garmin)
    return garmin


WEIGH_IN_TOOLS = [
    ("add_weigh_in", "timestamp"),
    ("add_weigh_in_with_timestamps", "date_timestamp"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, param", WEIGH_IN_TOOLS)
async def test_weigh_in_unzoned_timestamp_uses_profile_zone(utc_host, weight_client, tool, param):
    module, _ = weight_client
    garmin = _real_client(module, "America/New_York")

    for wall, gmt in [
        ("2026-12-24T21:00:00", "2026-12-25T02:00:00"),
        ("2026-07-01T21:00:00", "2026-07-02T01:00:00"),  # DST
    ]:
        out = json.loads(await _call(module, tool, {"weight": 80.0, param: wall}))
        payload = garmin.client.post.call_args.kwargs["json"]
        assert payload["dateTimestamp"] == f"{wall}.000"
        assert payload["gmtTimestamp"] == f"{gmt}.000"
        assert out["timestamp_gmt"] == f"{gmt}+00:00"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, param", WEIGH_IN_TOOLS)
async def test_weigh_in_without_timestamp_is_now_in_profile_zone(utc_host, weight_client, tool, param):
    module, _ = weight_client
    # UTC+14 all year, so the wall time always differs from the host's.
    garmin = _real_client(module, "Pacific/Kiritimati")

    await _call(module, tool, {"weight": 80.0})

    payload = garmin.client.post.call_args.kwargs["json"]
    local = datetime.datetime.fromisoformat(payload["dateTimestamp"])
    gmt = datetime.datetime.fromisoformat(payload["gmtTimestamp"])
    assert local - gmt == datetime.timedelta(hours=14)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    assert abs(now - gmt) < datetime.timedelta(minutes=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, param", WEIGH_IN_TOOLS)
async def test_garmin_tz_and_offset_override_profile_zone(utc_host, weight_client, monkeypatch, tool, param):
    module, _ = weight_client
    garmin = _real_client(module, "Asia/Tokyo")
    monkeypatch.setenv("GARMIN_TZ", "America/Los_Angeles")

    await _call(module, tool, {"weight": 80.0, param: "2026-11-02T07:05:00-05:00"})
    payload = garmin.client.post.call_args.kwargs["json"]
    assert payload["dateTimestamp"] == "2026-11-02T04:05:00.000"
    assert payload["gmtTimestamp"] == "2026-11-02T12:05:00.000"

    await _call(module, tool, {"weight": 80.0, param: "2026-11-02T07:05:00"})
    assert garmin.client.post.call_args.kwargs["json"]["gmtTimestamp"] == "2026-11-02T15:05:00.000"
    garmin.client.connectapi.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, param", WEIGH_IN_TOOLS)
@pytest.mark.parametrize("source", ["profile", "GARMIN_TZ"])
async def test_weigh_in_offset_is_recorded_on_the_users_day(
    utc_host, weight_client, monkeypatch, source, tool, param
):
    """02:00Z on the 25th is 21:00 on the 24th in New York."""
    module, _ = weight_client
    if source == "GARMIN_TZ":
        monkeypatch.setenv("GARMIN_TZ", "America/New_York")
        garmin = _real_client(module, "Asia/Tokyo")
    else:
        garmin = _real_client(module, "America/New_York")

    for sent in ("2026-12-25T02:00:00Z", "2026-12-25T03:00:00+01:00"):
        out = json.loads(await _call(module, tool, {"weight": 80.0, param: sent}))
        payload = garmin.client.post.call_args.kwargs["json"]
        assert payload["dateTimestamp"] == "2026-12-24T21:00:00.000"
        assert payload["gmtTimestamp"] == "2026-12-25T02:00:00.000"
        assert out["timestamp_local"] == "2026-12-24T21:00:00-05:00"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, param", WEIGH_IN_TOOLS)
async def test_weigh_in_keeps_offset_if_profile_cannot_be_read(utc_host, weight_client, tool, param):
    """The host's zone must not replace the offset the caller gave."""
    module, _ = weight_client
    garmin = _real_client(module, "America/New_York")
    garmin.client.connectapi.side_effect = Exception("unavailable")

    await _call(module, tool, {"weight": 80.0, param: "2026-12-24T21:00:00-05:00"})

    payload = garmin.client.post.call_args.kwargs["json"]
    assert payload["dateTimestamp"] == "2026-12-24T21:00:00.000"
    assert payload["gmtTimestamp"] == "2026-12-25T02:00:00.000"


@pytest.mark.asyncio
async def test_weigh_in_with_both_timestamps_is_sent_unchanged(utc_host, weight_client):
    """A traveller can record the local time of where they are."""
    module, _ = weight_client
    garmin = _real_client(module, "America/New_York")

    await _call(module, "add_weigh_in_with_timestamps", {
        "weight": 80.0,
        "date_timestamp": "2026-12-24T22:00:00",
        "gmt_timestamp": "2026-12-25T06:00:00",
    })

    payload = garmin.client.post.call_args.kwargs["json"]
    assert payload["dateTimestamp"] == "2026-12-24T22:00:00.000"
    assert payload["gmtTimestamp"] == "2026-12-25T06:00:00.000"


BP = {"systolic": 120, "diastolic": 80, "pulse": 60}


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [
    "2026-12-24T21:00:00",        # read in the profile's zone
    "2026-12-25T02:00:00Z",       # converted to it
    "2026-12-25T03:00:00+01:00",
])
async def test_blood_pressure_is_recorded_on_the_users_day(utc_host, sent):
    garmin = _real_client(data_management, "America/New_York")

    await _call(data_management, "set_blood_pressure", {**BP, "timestamp": sent})

    payload = garmin.client.post.call_args.kwargs["json"]
    assert payload["measurementTimestampLocal"] == "2026-12-24T21:00:00.000"
    assert payload["measurementTimestampGMT"] == "2026-12-25T02:00:00.000"


@pytest.mark.asyncio
async def test_blood_pressure_without_timestamp_is_now_in_profile_zone(utc_host):
    # UTC+14 all year, so the wall time always differs from the host's.
    garmin = _real_client(data_management, "Pacific/Kiritimati")

    await _call(data_management, "set_blood_pressure", BP)

    payload = garmin.client.post.call_args.kwargs["json"]
    local = datetime.datetime.fromisoformat(payload["measurementTimestampLocal"])
    gmt = datetime.datetime.fromisoformat(payload["measurementTimestampGMT"])
    assert local - gmt == datetime.timedelta(hours=14)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    assert abs(now - gmt) < datetime.timedelta(minutes=1)


@pytest.mark.asyncio
async def test_blood_pressure_keeps_offset_if_profile_cannot_be_read(utc_host):
    garmin = _real_client(data_management, "America/New_York")
    garmin.client.connectapi.side_effect = Exception("unavailable")

    await _call(data_management, "set_blood_pressure", {
        **BP, "timestamp": "2026-12-24T21:00:00-05:00"
    })

    payload = garmin.client.post.call_args.kwargs["json"]
    assert payload["measurementTimestampLocal"] == "2026-12-24T21:00:00.000"
    assert payload["measurementTimestampGMT"] == "2026-12-25T02:00:00.000"


@pytest.mark.asyncio
@pytest.mark.parametrize("date, utc", [
    ("2026-10-12", (2026, 10, 11, 22, 0)),           # noon on the user's day
    ("2026-10-12T07:30", (2026, 10, 11, 17, 30)),
    ("2026-10-12T07:30:00Z", (2026, 10, 12, 7, 30)),  # same instant
])
async def test_body_composition_uses_profile_zone(utc_host, monkeypatch, date, utc):
    garmin = _real_client(data_management, "Pacific/Kiritimati")
    upload = Mock(return_value={})
    monkeypatch.setattr(garmin, "add_body_composition", upload)

    await _call(data_management, "add_body_composition", {"date": date, "weight": 70.0})

    assert _fit_instant(upload.call_args.args[0]) == datetime.datetime(
        *utc, tzinfo=datetime.timezone.utc
    )
