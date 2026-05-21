"""stdio-client smoke for echo_mcp_server. Independent of claude-agent-sdk."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


HERE = Path(__file__).resolve().parent


async def _run_one(tool: str, args: dict) -> dict:
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(HERE / "echo_mcp_server.py")],
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()
            result = await session.call_tool(tool, args)
            assert result.content, "no content returned"
            return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_add_returns_sum():
    out = await _run_one("add", {"a": 2, "b": 3})
    assert out == {"sum": 5}


@pytest.mark.asyncio
async def test_divide_ok_returns_quotient():
    out = await _run_one("divide", {"a": 10, "b": 2})
    assert out == {"quotient": 5.0}


@pytest.mark.asyncio
async def test_divide_by_zero_returns_error_envelope():
    out = await _run_one("divide", {"a": 10, "b": 0})
    assert out["error_type"] == "ZeroDivisionError"
    assert "zero" in out["error"].lower()


@pytest.mark.asyncio
async def test_list_tools_returns_exactly_add_and_divide():
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(HERE / "echo_mcp_server.py")],
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert names == {"add", "divide"}
