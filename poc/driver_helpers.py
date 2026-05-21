"""Pure helper functions for agent_driver.

These are SDK-free and API-free so they can be unit-tested without
network access or API keys. The driver glues them together with the
discovered claude-agent-sdk API.
"""

from __future__ import annotations

import os
import re
from typing import Any


def build_child_env(parent_env: dict[str, str]) -> dict[str, str]:
    """Construct env for the spawned MCP child.

    Strategy: copy parent env (so PATH / HOME / TMPDIR / venv prefixes etc.
    propagate for rawpy / Pillow / numpy), then strip every ANTHROPIC_* key.
    The MCP child never needs the API key; leaking it into a process whose
    stdout/stderr we log or whose crash dumps may be captured is unnecessary
    sandbox-hygiene risk.

    RAW_MCP_* vars (used by raw-photo MCP B) are not stripped — they pass
    through normally since they are inherited from the parent env.
    """
    env = dict(parent_env)
    for key in list(env.keys()):
        if key.startswith("ANTHROPIC_"):
            del env[key]
    return env


def _tool_matches(actual_tools: set[str], expected: str) -> bool:
    """Match expected tool name against actuals, allowing MCP namespace prefix.

    'add' matches both 'add' and 'mcp__echo__add'; 'mcp__echo__add' only
    matches itself. Symmetric matcher used by both expected and forbidden
    checks so scenarios can stay server-agnostic.
    """
    if expected in actual_tools:
        return True
    suffix = f"__{expected}"
    return any(a.endswith(suffix) for a in actual_tools)


def classify_status(scenario: dict[str, Any], trace: dict[str, Any]) -> str:
    """Three-state status: pass / error / needs-review.

    Rules (in order):
      1. trace.errors non-empty                  -> error
      2. any structured-field check fails        -> needs-review
      3. no structured fields present at all     -> needs-review (fail-safe)
      4. all checkable assertions passed         -> pass
    """
    if trace.get("errors"):
        return "error"

    structured_checks_present = False

    expected_tools = scenario.get("expected_tools")
    if expected_tools is not None:
        structured_checks_present = True
        actual = {tc["tool"] for tc in trace.get("tool_calls", [])}
        if not all(_tool_matches(actual, e) for e in expected_tools):
            return "needs-review"

    forbidden = scenario.get("forbidden_tools")
    if forbidden is not None:
        structured_checks_present = True
        actual = {tc["tool"] for tc in trace.get("tool_calls", [])}
        if any(_tool_matches(actual, f) for f in forbidden):
            return "needs-review"

    expected_file = scenario.get("expected_output_file")
    if expected_file is not None:
        structured_checks_present = True
        try:
            if os.path.getsize(expected_file) <= 0:
                return "needs-review"
        except FileNotFoundError:
            return "needs-review"

    forbidden_re = scenario.get("forbidden_in_final_text")
    if forbidden_re is not None:
        structured_checks_present = True
        if re.search(forbidden_re, trace.get("final_text", "")):
            return "needs-review"

    if not structured_checks_present:
        return "needs-review"

    return "pass"


def pre_delete_expected_output(scenario: dict[str, Any]) -> None:
    """If scenario.expected_output_file exists, delete it.

    Called before each scenario to guarantee rerunnability — raw-photo's
    export refuses to overwrite unless force=True, so a leftover file from
    the previous run would cause the next run to fail for the wrong reason.
    """
    path = scenario.get("expected_output_file")
    if path and os.path.exists(path):
        os.unlink(path)
