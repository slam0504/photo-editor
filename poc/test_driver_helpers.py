"""Unit tests for driver_helpers — no SDK or API needed."""

from __future__ import annotations

import os
import re

import pytest


# --- build_child_env -------------------------------------------------------

def test_build_child_env_strips_anthropic_api_key():
    from driver_helpers import build_child_env
    parent = {"PATH": "/usr/bin", "HOME": "/x", "ANTHROPIC_API_KEY": "secret"}
    child = build_child_env(parent)
    assert "ANTHROPIC_API_KEY" not in child
    assert child["PATH"] == "/usr/bin"
    assert child["HOME"] == "/x"


def test_build_child_env_strips_all_anthropic_prefix_vars():
    from driver_helpers import build_child_env
    parent = {
        "ANTHROPIC_API_KEY": "k1",
        "ANTHROPIC_BASE_URL": "u1",
        "ANTHROPIC_LOG_LEVEL": "debug",
        "PATH": "/usr/bin",
    }
    child = build_child_env(parent)
    assert not any(k.startswith("ANTHROPIC_") for k in child)
    assert child["PATH"] == "/usr/bin"


def test_build_child_env_preserves_raw_mcp_vars():
    from driver_helpers import build_child_env
    parent = {
        "RAW_MCP_ALLOWED_ROOTS": "/tmp:/Users/x/Pictures",
        "RAW_MCP_DEBUG_TRACEBACK": "1",
        "ANTHROPIC_API_KEY": "secret",
    }
    child = build_child_env(parent)
    assert child["RAW_MCP_ALLOWED_ROOTS"] == "/tmp:/Users/x/Pictures"
    assert child["RAW_MCP_DEBUG_TRACEBACK"] == "1"
    assert "ANTHROPIC_API_KEY" not in child


def test_build_child_env_does_not_mutate_input():
    from driver_helpers import build_child_env
    parent = {"ANTHROPIC_API_KEY": "secret", "PATH": "/usr/bin"}
    _ = build_child_env(parent)
    assert parent["ANTHROPIC_API_KEY"] == "secret"


# --- classify_status -------------------------------------------------------

def _trace(tool_calls=None, final_text="", errors=None):
    return {
        "tool_calls": tool_calls or [],
        "final_text": final_text,
        "errors": errors or [],
    }


def test_classify_status_errors_become_error():
    from driver_helpers import classify_status
    scenario = {"expected_tools": ["add"]}
    trace = _trace(errors=[{"phase": "spawn", "type": "ConnectionRefusedError", "message": "x"}])
    assert classify_status(scenario, trace) == "error"


def test_classify_status_expected_tools_present_passes():
    from driver_helpers import classify_status
    scenario = {"expected_tools": ["add"]}
    trace = _trace(tool_calls=[{"tool": "add", "args": {"a": 2, "b": 3}}])
    assert classify_status(scenario, trace) == "pass"


def test_classify_status_expected_tool_missing_needs_review():
    from driver_helpers import classify_status
    scenario = {"expected_tools": ["divide"]}
    trace = _trace(tool_calls=[{"tool": "add", "args": {}}])
    assert classify_status(scenario, trace) == "needs-review"


def test_classify_status_forbidden_tool_used_needs_review():
    from driver_helpers import classify_status
    scenario = {"forbidden_tools": ["multiply"]}
    trace = _trace(tool_calls=[{"tool": "multiply", "args": {}}])
    assert classify_status(scenario, trace) == "needs-review"


def test_classify_status_expected_short_matches_namespaced_actual():
    from driver_helpers import classify_status
    scenario = {"expected_tools": ["add"]}
    trace = _trace(tool_calls=[{"tool": "mcp__echo__add", "args": {}}])
    assert classify_status(scenario, trace) == "pass"


def test_classify_status_expected_namespaced_exact_match():
    from driver_helpers import classify_status
    scenario = {"expected_tools": ["mcp__echo__add"]}
    trace = _trace(tool_calls=[{"tool": "mcp__echo__add", "args": {}}])
    assert classify_status(scenario, trace) == "pass"


def test_classify_status_forbidden_bash_built_in_match():
    from driver_helpers import classify_status
    scenario = {"expected_tools": ["add"], "forbidden_tools": ["Bash"]}
    trace = _trace(tool_calls=[{"tool": "Bash", "args": {}}])
    assert classify_status(scenario, trace) == "needs-review"


def test_classify_status_forbidden_tool_absent_passes():
    from driver_helpers import classify_status
    scenario = {"forbidden_tools": ["multiply"]}
    trace = _trace(tool_calls=[{"tool": "add", "args": {}}])
    assert classify_status(scenario, trace) == "pass"


def test_classify_status_expected_output_file_missing_needs_review(tmp_path):
    from driver_helpers import classify_status
    scenario = {"expected_output_file": str(tmp_path / "does-not-exist.jpg")}
    trace = _trace()
    assert classify_status(scenario, trace) == "needs-review"


def test_classify_status_expected_output_file_present_passes(tmp_path):
    from driver_helpers import classify_status
    out = tmp_path / "out.jpg"
    out.write_bytes(b"x" * 100)
    scenario = {"expected_output_file": str(out)}
    trace = _trace()
    assert classify_status(scenario, trace) == "pass"


def test_classify_status_forbidden_regex_match_needs_review():
    from driver_helpers import classify_status
    scenario = {"forbidden_in_final_text": r"[A-Za-z0-9+/]{100,}={0,2}"}
    trace = _trace(final_text="ZmluZSwgbm8gYmFzZTY0IGhlcmU=" + "A" * 200)
    assert classify_status(scenario, trace) == "needs-review"


def test_classify_status_no_structured_fields_needs_review():
    from driver_helpers import classify_status
    scenario = {"name": "x", "prompt": "y"}  # no structured fields
    trace = _trace(tool_calls=[{"tool": "add", "args": {}}])
    assert classify_status(scenario, trace) == "needs-review"


# --- pre_delete_expected_output -------------------------------------------

def test_pre_delete_removes_existing_file(tmp_path):
    from driver_helpers import pre_delete_expected_output
    out = tmp_path / "old.jpg"
    out.write_bytes(b"stale")
    scenario = {"expected_output_file": str(out)}
    pre_delete_expected_output(scenario)
    assert not out.exists()


def test_pre_delete_no_op_when_file_absent(tmp_path):
    from driver_helpers import pre_delete_expected_output
    target = tmp_path / "absent.jpg"
    scenario = {"expected_output_file": str(target)}
    pre_delete_expected_output(scenario)  # should not raise
    assert not target.exists()


def test_pre_delete_no_op_when_field_absent():
    from driver_helpers import pre_delete_expected_output
    pre_delete_expected_output({"name": "no-field"})  # should not raise
