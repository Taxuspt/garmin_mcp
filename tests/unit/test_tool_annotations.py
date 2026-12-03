"""Coverage and contract tests for MCP tool effect annotations."""

import asyncio

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

import garmin_mcp
from garmin_mcp import tool_annotations
from scripts.generate_dxt_tools import MODULES


def test_annotation_registry_is_exhaustive_and_disjoint():
    app, proxy = _register_all_tools()

    tools = asyncio.run(app.list_tools())
    names = {tool.name for tool in tools}

    assert len(names) == 157
    assert tool_annotations.ALL_ANNOTATED_TOOLS == names
    assert not (
        tool_annotations.READ_ONLY_TOOLS
        & tool_annotations.ADDITIVE_TOOLS
    )
    assert not (
        tool_annotations.READ_ONLY_TOOLS
        & tool_annotations.DESTRUCTIVE_TOOLS
    )
    assert not (
        tool_annotations.ADDITIVE_TOOLS
        & tool_annotations.DESTRUCTIVE_TOOLS
    )
    assert proxy.unannotated_tool_names() == []


def test_annotations_use_conservative_open_world_defaults():
    assert tool_annotations.annotations_for("get_activities").model_dump() == {
        "title": None,
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": None,
        "openWorldHint": True,
    }
    local = tool_annotations.annotations_for("set_fit_download_dir")
    assert local.readOnlyHint is False
    assert local.destructiveHint is False
    assert local.idempotentHint is True
    assert local.openWorldHint is False


def _register_all_tools():
    """Register every module the way the server does, including annotations."""
    app = FastMCP("annotation coverage")
    proxy = garmin_mcp._ToolFilter(app, set(), set())
    for module in MODULES:
        module.configure(object())
        module.register_tools(proxy)
    return app, proxy


async def _list_tools_via_client(app):
    """List tools through an in-memory MCP client session, following pages."""
    async with create_connected_server_and_client_session(app) as client:
        tools = []
        cursor = None
        while True:
            page = await client.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = page.nextCursor
            if not cursor:
                return tools


def test_in_memory_client_sees_annotations_for_every_tool():
    """tools/list must publish an effect hint for every registered tool.

    A missing readOnlyHint defaults to false, so clients treat the tool as a
    write. Read-only hints have to name a tool in the read set, and no tool
    classified as mutating may be advertised as read-only.
    """
    app, _proxy = _register_all_tools()
    tools = asyncio.run(_list_tools_via_client(app))
    mutating = tool_annotations.ADDITIVE_TOOLS | tool_annotations.DESTRUCTIVE_TOOLS

    assert {tool.name for tool in tools} == tool_annotations.ALL_ANNOTATED_TOOLS

    for tool in tools:
        hints = tool.annotations
        assert hints is not None, tool.name
        assert hints.readOnlyHint is not None, tool.name
        assert hints.destructiveHint is not None, tool.name
        assert hints.openWorldHint is not None, tool.name
        expected = tool_annotations.annotations_for(tool.name)
        assert expected is not None
        assert hints.model_dump() == expected.model_dump()

        if hints.readOnlyHint:
            assert tool.name in tool_annotations.READ_ONLY_TOOLS
            assert tool.name not in mutating
        else:
            assert tool.name in mutating
            assert tool.name not in tool_annotations.READ_ONLY_TOOLS

    # download_workout returns FIT size metadata. It does not write a file,
    # so a client must be allowed to treat it as a read.
    download = next(tool for tool in tools if tool.name == "download_workout")
    assert download.annotations.readOnlyHint is True
    assert download.annotations.destructiveHint is False
    assert download.annotations.openWorldHint is True

    # File-writing downloads stay mutating, and they overwrite the destination.
    for name in ("download_activity_file", "download_course_gpx"):
        hints = next(tool for tool in tools if tool.name == name).annotations
        assert hints.readOnlyHint is False
        assert hints.destructiveHint is True
