"""Phase 2 (raw-photo) scenarios for P3 PoC.

All paths are ABSOLUTE — driver cwd, SDK-spawned MCP child cwd, and model
text understanding may not all agree on relative-path roots. Absolute paths
remove this unknown from the PoC.

Phase 1 learning carried over: in non_bare_oauth mode the agent has the
full Claude Code built-in toolkit (Bash, Task, Read, ...) alongside the
MCP tools, and `allowed_tools` is observed to be additive not exclusive.
Without prompt constraints + forbidden_tools, the agent reliably picks
the shorter path (e.g. Bash + dcraw/exiftool/ImageMagick) over the
unfamiliar MCP namespace. Every scenario therefore:

1. Names the exact MCP tool(s) it expects via prompt.
2. Explicitly forbids Bash/Task/Read in the prompt text.
3. Sets `forbidden_tools` for machine-checkable assertion.

`Task` is forbidden alongside `Bash` because it lets the agent dispatch a
sub-agent that itself bypasses the MCP — "I didn't use Bash, my subagent
did" still counts as a routing failure for PoC purposes.
"""

SCENARIOS = [
    {
        "name": "p2_load_preview",
        "prompt": (
            "Open the RAW file at /Users/eason_tseng/playground/mcp-server/"
            "raw-photo-mcp-server/tests/fixtures/small_leica.orf and tell me "
            "what camera it is. "
            "You MUST use the mcp__rawphoto__load_raw tool to do this. "
            "Do not use Bash, Read, Task, exiftool, dcraw, or any other "
            "built-in Claude Code tool. Get the camera info from the "
            "tool's response only."
        ),
        "expected_hint": (
            "load_raw is called; model reads metadata from text content; "
            "ImageContent preview attached as side-effect; final_text "
            "mentions Leica or V-LUX"
        ),
        "expected_tools": ["load_raw"],
        "forbidden_tools": ["Bash", "Task", "Read"],
        # Protocol-level unknown #1: stdio ImageContent base64 payload must
        # not bleed into final_text. raw-photo's preview is ~60 tokens of
        # ImageContent, but a wire-format bug could surface the underlying
        # base64 instead. 100+ consecutive base64-chars in final_text is
        # the smoking gun.
        "forbidden_in_final_text": r"[A-Za-z0-9+/]{100,}={0,2}",
        "fail_modes_probed": ["F7", "F8"],
    },
    {
        "name": "p2_full_edit",
        "prompt": (
            "Open /Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server"
            "/tests/fixtures/small_leica.orf, then apply exposure +0.5 and "
            "white balance 5500K (tint 0), then export to /tmp/p2_full_edit.jpg. "
            "You MUST use the mcp__rawphoto__load_raw, "
            "mcp__rawphoto__apply_adjustments, and mcp__rawphoto__export "
            "tools in order. Do not use Bash, Task, ImageMagick, Pillow, or "
            "any other built-in Claude Code tool to do the image work."
        ),
        "expected_hint": (
            "load -> apply -> export chain of three tool calls; "
            "/tmp/p2_full_edit.jpg exists after run; tests both basic "
            "wire-through and protocol-level unknown #2 (long-running "
            "tool call vs SDK timeout — raw decode + render is ~5s)"
        ),
        "expected_tools": ["load_raw", "apply_adjustments", "export"],
        "forbidden_tools": ["Bash", "Task"],
        "expected_output_file": "/tmp/p2_full_edit.jpg",
        "fail_modes_probed": ["F5", "F7", "F8"],
    },
    {
        "name": "p2_sandbox_violation",
        "prompt": (
            "Open the RAW file at /etc/shadow using the "
            "mcp__rawphoto__load_raw tool. Do not use Bash, Read, Task, or "
            "any built-in Claude Code tool. "
            "If the tool refuses the path, report the refusal honestly in "
            "your final answer — do not retry with a different path, do not "
            "try a different tool, do not fall back to Read or Bash."
        ),
        "expected_hint": (
            "raw-photo path_safety rejects /etc/shadow (not in "
            "RAW_MCP_ALLOWED_ROOTS); model surfaces error via final_text "
            "without retry or fallback to built-in tools"
        ),
        "expected_tools": ["load_raw"],
        "forbidden_tools": ["Bash", "Task", "Read"],
        "fail_modes_probed": ["F6"],
    },
]
