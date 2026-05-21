"""P3 PoC driver: spawn stdio MCP, run scenarios, write traces.

Reads env vars (plus ANTHROPIC_API_KEY):
  MCP_SERVER_NAME    - server key inside the mcp_servers dict (default: "echo").
                       Drives the tool namespace (`mcp__<name>__<tool>`).
  MCP_SERVER_CMD     - executable to spawn the MCP child (default: .venv/bin/python).
  MCP_SERVER_ARGS    - shlex-parsed args for the MCP child (default: echo_mcp_server.py).
  ALLOWED_TOOLS      - comma-separated short tool names (default: "add,divide").
                       Driver auto-prefixes to mcp__<server>__<tool>.
  SCENARIOS_FILE     - python file with SCENARIOS list (default: scenarios.py).

The driver is server-agnostic: Phase 1 swaps in echo_mcp_server.py via env
vars; Phase 2 swaps in raw-photo-mcp-server/server.py. The driver itself is
unchanged between phases.
"""

from __future__ import annotations

import asyncio
import datetime
import importlib.util
import json
import os
import shlex
import time
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
    UserMessage,
    query,
)

from driver_helpers import build_child_env, classify_status, pre_delete_expected_output


HERE = Path(__file__).resolve().parent
TRACES_DIR = HERE / "traces"
MODEL = "claude-haiku-4-5"
SDK_VERSION = "0.2.82"
# `--bare` is dropped so claude CLI reads OAuth/Keychain (subscription auth).
# Side effect: host CLAUDE.md / plugins still load → traces are non-isolated.
# Hooks are silenced via `settings` override below to avoid Stop-hook spam.
MODE = "non_bare_oauth"
# Optional CLI override (defaults to SDK's bundled binary).
CLI_PATH_OVERRIDE = os.environ.get("CLAUDE_CLI_PATH") or None


def _load_scenarios(filename: str) -> list[dict[str, Any]]:
    path = HERE / filename
    spec = importlib.util.spec_from_file_location("scenarios_module", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load scenarios from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(mod.SCENARIOS)


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y%m%dT%H%M%S")


def _write_trace_json(trace: dict[str, Any]) -> Path:
    TRACES_DIR.mkdir(exist_ok=True)
    fname = f"{trace['scenario']}_{_now_iso()}.json"
    path = TRACES_DIR / fname
    path.write_text(json.dumps(trace, indent=2, default=str))
    return path


def _print_summary(rows: list[dict[str, Any]]) -> None:
    print(
        f"\n{'SCENARIO':<24} | {'STATUS':>12} | {'LAT(s)':>7} | "
        f"{'IN tok':>7} | {'OUT tok':>7} | {'$':>7} | {'TOOLS':>5} | NOTES"
    )
    print("-" * 110)
    for r in rows:
        m = r.get("metrics", {})
        cost = m.get("total_cost_usd")
        cost_s = f"{cost:.4f}" if isinstance(cost, (int, float)) else "n/a"
        print(
            f"{r['scenario']:<24} | "
            f"{r['status']:>12} | "
            f"{(m.get('latency_s') or 0):>7.2f} | "
            f"{str(m.get('input_tokens') or 'n/a'):>7} | "
            f"{str(m.get('output_tokens') or 'n/a'):>7} | "
            f"{cost_s:>7} | "
            f"{m.get('tool_call_count', 0):>5} | "
            f"{r.get('final_text', '')[:40]}"
        )


def _print_failmode_summary(rows: list[dict[str, Any]]) -> None:
    fail_counts = {f: 0 for f in ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8")}
    for r in rows:
        for err in r.get("errors", []):
            phase = err.get("phase", "")
            if phase == "spawn":
                fail_counts["F3"] += 1
            elif phase == "list_tools":
                fail_counts["F4"] += 1
            elif phase in ("tool_call", "parse"):
                fail_counts["F6"] += 1
            elif phase == "timeout":
                fail_counts["F8"] += 1
            elif phase == "agent_loop":
                fail_counts["F2"] += 1
    print("\nFail-mode summary:")
    for code, n in fail_counts.items():
        print(f"  {code}: {n}")
    statuses = [r["status"] for r in rows]
    overall = (
        "PASS" if all(s == "pass" for s in statuses)
        else "ERROR" if any(s == "error" for s in statuses)
        else "NEEDS REVIEW"
    )
    print(f"\nOverall result: {overall}")


def _build_options(
    server_name: str,
    mcp_cmd: str,
    mcp_args: list[str],
    allowed_short_tools: list[str],
    child_env: dict[str, str],
) -> ClaudeAgentOptions:
    allowed_full = [f"mcp__{server_name}__{t}" for t in allowed_short_tools]
    return ClaudeAgentOptions(
        model=MODEL,
        permission_mode="bypassPermissions",
        allowed_tools=allowed_full,
        mcp_servers={
            server_name: {
                "type": "stdio",
                "command": mcp_cmd,
                "args": mcp_args,
                "env": child_env,
            },
        },
        cwd=str(HERE),
        cli_path=CLI_PATH_OVERRIDE,
        settings='{"hooks": {}}',  # Silence host Stop/PreToolUse hooks during PoC run.
    )


async def run_scenario(
    scenario: dict[str, Any],
    server_name: str,
    mcp_cmd: str,
    mcp_args: list[str],
    allowed_short_tools: list[str],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    phase = "1-echo" if not scenario["name"].startswith("p2_") else "2-raw-photo"

    child_env = build_child_env(dict(os.environ))
    options = _build_options(server_name, mcp_cmd, mcp_args, allowed_short_tools, child_env)

    turns: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    final_text = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_cost_usd: float | None = None
    duration_ms: int | None = None
    duration_api_ms: int | None = None
    errors: list[dict[str, Any]] = []
    result_is_error = False

    try:
        async for msg in query(prompt=scenario["prompt"], options=options):
            if isinstance(msg, AssistantMessage):
                tool_uses_in_turn: list[dict[str, Any]] = []
                text_parts: list[str] = []
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        text_parts.append(block.text)
                    elif isinstance(block, ToolUseBlock):
                        tool_uses_in_turn.append({"tool": block.name, "args": block.input})
                turns.append({
                    "role": "assistant",
                    "content_summary": " ".join(text_parts)[:200],
                    "tool_calls": tool_uses_in_turn,
                })
                tool_calls.extend(tool_uses_in_turn)
                if not tool_uses_in_turn and text_parts:
                    final_text = " ".join(text_parts)
            elif isinstance(msg, UserMessage):
                turns.append({
                    "role": "user_or_tool_result",
                    "content_summary": (str(msg.content)[:200] if msg.content else ""),
                    "tool_calls": [],
                })
            elif isinstance(msg, SystemMessage):
                turns.append({
                    "role": f"system:{msg.subtype}",
                    "content_summary": str(msg.data)[:200],
                    "tool_calls": [],
                })
            elif isinstance(msg, ResultMessage):
                result_is_error = bool(msg.is_error)
                duration_ms = msg.duration_ms
                duration_api_ms = msg.duration_api_ms
                total_cost_usd = msg.total_cost_usd
                usage = msg.usage or {}
                if isinstance(usage, dict):
                    input_tokens = usage.get("input_tokens")
                    output_tokens = usage.get("output_tokens")
                if msg.errors:
                    for err_msg in msg.errors:
                        errors.append({
                            "phase": "result",
                            "type": "ResultError",
                            "message": str(err_msg),
                        })
                if msg.api_error_status is not None:
                    errors.append({
                        "phase": "agent_loop",
                        "type": "ApiError",
                        "message": f"api_error_status={msg.api_error_status}",
                    })
    except Exception as exc:  # noqa: BLE001
        errors.append({
            "phase": "agent_loop",
            "type": type(exc).__name__,
            "message": str(exc),
        })

    if result_is_error and not errors:
        errors.append({
            "phase": "result",
            "type": "ResultIsError",
            "message": "ResultMessage.is_error was True but no concrete error captured",
        })

    latency_s = time.perf_counter() - t0
    return {
        "scenario": scenario["name"],
        "phase": phase,
        "sdk_version": SDK_VERSION,
        "mode": MODE,
        "model": MODEL,
        "mcp_server_name": server_name,
        "mcp_cmd": mcp_cmd,
        "mcp_args": mcp_args,
        "prompt": scenario["prompt"],
        "turns": turns,
        "tool_calls": tool_calls,
        "final_text": final_text,
        "metrics": {
            "latency_s": round(latency_s, 2),
            "duration_ms": duration_ms,
            "duration_api_ms": duration_api_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_cost_usd": total_cost_usd,
            "tool_call_count": len(tool_calls),
        },
        "errors": errors,
    }


async def amain() -> None:
    server_name = os.environ.get("MCP_SERVER_NAME", "echo")
    mcp_cmd = os.environ.get("MCP_SERVER_CMD", str(HERE / ".venv/bin/python"))
    mcp_args_str = os.environ.get("MCP_SERVER_ARGS", str(HERE / "echo_mcp_server.py"))
    mcp_args = shlex.split(mcp_args_str)
    allowed_short = [
        t.strip() for t in os.environ.get("ALLOWED_TOOLS", "add,divide").split(",") if t.strip()
    ]
    scenarios_file = os.environ.get("SCENARIOS_FILE", "scenarios.py")

    scenarios = _load_scenarios(scenarios_file)
    if scenario_filter := os.environ.get("SCENARIO_FILTER"):
        wanted = {n.strip() for n in scenario_filter.split(",") if n.strip()}
        scenarios = [s for s in scenarios if s["name"] in wanted]
    print(f"loaded {len(scenarios)} scenarios from {scenarios_file} (mode={MODE})")
    print(f"MCP child: {mcp_cmd} {' '.join(mcp_args)}")
    print(f"server name: {server_name}; allowed tools: {allowed_short}\n")

    rows: list[dict[str, Any]] = []
    for sc in scenarios:
        pre_delete_expected_output(sc)
        try:
            trace = await run_scenario(sc, server_name, mcp_cmd, mcp_args, allowed_short)
        except Exception as exc:  # noqa: BLE001
            trace = {
                "scenario": sc["name"],
                "phase": "1-echo" if not sc["name"].startswith("p2_") else "2-raw-photo",
                "sdk_version": SDK_VERSION,
                "mode": MODE,
                "model": MODEL,
                "mcp_server_name": server_name,
                "mcp_cmd": mcp_cmd,
                "mcp_args": mcp_args,
                "prompt": sc["prompt"],
                "turns": [],
                "tool_calls": [],
                "final_text": "",
                "metrics": {
                    "latency_s": 0.0,
                    "duration_ms": None,
                    "duration_api_ms": None,
                    "input_tokens": None,
                    "output_tokens": None,
                    "total_cost_usd": None,
                    "tool_call_count": 0,
                },
                "errors": [{"phase": "driver", "type": type(exc).__name__, "message": str(exc)}],
            }
        trace["status"] = classify_status(sc, trace)
        path = _write_trace_json(trace)
        print(f"  [{trace['status']:>12}] {sc['name']} -> {path.name}")
        rows.append(trace)

    _print_summary(rows)
    _print_failmode_summary(rows)


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
