import asyncio
import json

from mcp.server.fastmcp import FastMCP

from garmin_mcp import user_profile
from garmin_mcp.version_info import server_version


def test_build_arg_wins(monkeypatch):
    monkeypatch.setenv("GARMIN_MCP_GIT_SHA", "abc1234")
    info = server_version()
    assert info["git_sha"] == "abc1234"
    assert info["git_sha_source"] == "GARMIN_MCP_GIT_SHA"
    assert info["garminconnect_version"]


def test_unknown_build_arg_falls_back(monkeypatch):
    monkeypatch.setenv("GARMIN_MCP_GIT_SHA", "unknown")
    assert server_version()["git_sha_source"] in ("git checkout", "unavailable")


def test_tool_needs_no_garmin(monkeypatch):
    monkeypatch.setenv("GARMIN_MCP_GIT_SHA", "deadbeef")
    user_profile.configure(None)
    app = FastMCP("v")
    user_profile.register_tools(app)
    result = asyncio.run(app.call_tool("get_server_version", {}))
    assert json.loads(result[0][0].text)["git_sha"] == "deadbeef"
