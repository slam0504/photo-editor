"""Echo MCP server for P3 PoC.

Trivial stdio MCP server with add/divide tools. divide raises ZeroDivisionError
when b==0 to exercise the SDK's tool-error path. multiply is intentionally
absent — the unknown_tool_avoidance scenario probes how Haiku handles missing
tools.

This server shares no code with raw-photo MCP B.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool


server = Server("echo-mcp")


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="add",
            description="Add two integers and return the sum.",
            inputSchema={
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
        ),
        Tool(
            name="divide",
            description="Divide a by b and return the quotient. Raises if b is zero.",
            inputSchema={
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
        ),
    ]


def _handle_add(args: dict[str, Any]) -> dict[str, Any]:
    return {"sum": int(args["a"]) + int(args["b"])}


def _handle_divide(args: dict[str, Any]) -> dict[str, Any]:
    b = int(args["b"])
    if b == 0:
        raise ZeroDivisionError("cannot divide by zero")
    return {"quotient": int(args["a"]) / b}


_HANDLERS = {"add": _handle_add, "divide": _handle_divide}


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    try:
        handler = _HANDLERS.get(name)
        if handler is None:
            return [TextContent(type="text", text=json.dumps({
                "error": f"Unknown tool: {name}",
                "error_type": "UnknownTool",
            }))]
        result = handler(arguments)
        return [TextContent(type="text", text=json.dumps(result))]
    except Exception as exc:  # noqa: BLE001
        return [TextContent(type="text", text=json.dumps({
            "error": str(exc),
            "error_type": type(exc).__name__,
        }))]


async def amain() -> None:
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
