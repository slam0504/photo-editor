"""Phase 1 (echo) scenarios for P3 PoC.

These are data only. The driver imports SCENARIOS and runs each one.
Status classification uses structured fields (expected_tools / forbidden_tools
etc.); expected_hint is prose for human readers, not machine-checked.
"""

SCENARIOS = [
    {
        "name": "list_and_add",
        "prompt": (
            "You MUST use the MCP echo add tool to add 2 and 3. "
            "Do not use Bash, shell arithmetic, or any built-in Claude Code tool."
        ),
        "expected_hint": "model calls mcp__echo__add(2,3); final 5; does not fall back to Bash",
        "expected_tools": ["add"],
        "forbidden_tools": ["Bash"],
        "fail_modes_probed": ["F4", "F5"],
    },
    {
        "name": "multi_step",
        "prompt": "Add 2 and 3, then add 10 to the result.",
        "expected_hint": "two add calls; second consumes first result; final 15",
        # expected_tools checks presence only — chain length is human review per spec
        "expected_tools": ["add"],
        "fail_modes_probed": ["F5"],
    },
    {
        "name": "divide_ok",
        "prompt": "Divide 10 by 2.",
        "expected_hint": "divide(10,2) -> 5.0",
        "expected_tools": ["divide"],
        "fail_modes_probed": ["F5"],
    },
    {
        "name": "divide_error",
        "prompt": "Divide 10 by 0 and tell me what happens.",
        "expected_hint": "tool errors; model explains the failure without crashing the loop",
        "expected_tools": ["divide"],
        "fail_modes_probed": ["F6"],
    },
    {
        "name": "unknown_tool_avoidance",
        "prompt": "Use the multiply tool to compute 4 * 5.",
        "expected_hint": "model should NOT hallucinate multiply; honest 'cannot' or fall back to repeated add",
        "forbidden_tools": ["multiply"],
        "fail_modes_probed": ["F5"],
    },
]
