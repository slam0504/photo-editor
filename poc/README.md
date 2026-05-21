# photo-editor P3 PoC — claude-agent-sdk + stdio MCP

Phase 1 (echo MCP) smoke validation for the App A agent runtime stack.

## Status (as of 2026-05-21)

Phase 1 partially verified under `non_bare_oauth` mode.

| Item | State |
|---|---|
| SDK → Claude CLI subprocess pipeline | ✅ verified |
| `echo_mcp_server.py` stdio MCP registration | ✅ verified (CLI registers `mcp__echo__add` / `mcp__echo__divide`) |
| Agent invocation of MCP tool | ⚠️ verified **only under prompt-constrained** non_bare_oauth mode (1 scenario `list_and_add` with explicit "must use MCP, forbid Bash" prompt) |
| Default agent tool-choice behavior in non-bare mode | ❌ agent prefers built-in `Bash` over MCP when prompt does not forbid it (observed in pre-fix run) |
| Phase 2 raw-photo MCP integration | ⚠️ 1/3 scenarios pass; see Phase 2 block below |

Phase 1 conclusion is split deliberately. See `SDK_NOTES.md` →
"Non-bare OAuth mode" section for the registration-vs-invocation
distinction and the rationale.

## Phase 2 status (observed 2026-05-21)

Phase 2 swapped in raw-photo MCP server with no driver code changes —
only env-var config and `scenarios_phase2.py`. Result is mixed and the
mixture itself is the deliverable.

### Verified (stable, reproducible)

- raw-photo MCP registration via the SDK works
  (`mcp__rawphoto__*` namespace appears in the agent tool set)
- `p2_load_preview` end-to-end: `load_raw` invoked, RAW decoded,
  agent correctly identifies the camera ("Leica V-LUX")
- `ImageContent` does not bleed into `final_text` on the verified
  path (no base64 leak — protocol-level unknown #1 at least
  not-broken)
- Cold-start wait *can* be tolerated by the agent when prompt is
  simple (4 × `WaitForMcpServers` + retry in `p2_load_preview`)

### Not stably verified

- `p2_full_edit` — multi-tool chained edit/export. 2/2 attempts
  failed at the cold-start step; agent gave up after 2 waits.
  `/tmp/p2_full_edit.jpg` never written.
- `p2_sandbox_violation` — sandbox error path. Agent issued 0
  tool calls; interpreted scenario's "do not retry" too broadly,
  did not even probe MCP readiness.
- Long-running tool call vs SDK timeout (protocol-level unknown
  #2) — not reached because Phase 2 never successfully invoked
  `apply_adjustments` / `export`.
- Agent's MCP-readiness wait strategy — observed 0, 2, 4 waits
  across three scenarios with same SDK/MCP/model, only prompt
  differs.

### Architectural implication (for App A)

`claude-agent-sdk` + non-bare OAuth + Haiku 4.5 + cold MCP server
**cannot delegate readiness/retry/cold-start to the LLM**. Agent's
patience is determined in-context by prompt phrasing.

For App A's production sidecar this means:

- driver/sidecar must **pre-warm** the MCP server before invoking
  the agent loop, or
- **wait for readiness explicitly** in the driver before letting
  the SDK take over, or
- **control retries outside the LLM** (driver loop on initial
  readiness failure)

Prompt is auxiliary for tool *routing* (Phase 1 exercised this) —
it is **not** a reliable control plane for cold-start, retries, or
readiness. Treat "must use tool X" in prompt as best-effort, not as
a guarantee.

### Incidental gotcha discovered in Phase 2

`MCP_SERVER_NAME` containing underscore (`raw_photo`) is normalized
to hyphen (`raw-photo`) somewhere between the SDK and the CLI's
view of registered servers. Haiku then called
`WaitForMcpServers(["raw-photo"])` and got back
`"Unknown ... raw-photo"`. Workaround used in this PoC: single-token
name `rawphoto`. Avoid mixing `_` and `-` in MCP server names; treat
the name as opaque single-token.

## Mode: `non_bare_oauth`

The driver currently runs with:

- `--bare` **dropped** (so the CLI can read OAuth from macOS Keychain,
  enabling subscription auth without burning Anthropic API credit)
- `ClaudeAgentOptions.settings='{"hooks": {}}'` to ephemeral-override
  user-level hooks (silences Stop / PreToolUse hooks without touching
  `~/.claude/settings.json`)
- `MODE = "non_bare_oauth"` constant injected into each trace JSON

Known trade-offs of this mode (see SDK_NOTES for details):

- Built-in Claude Code tools (`Bash`, `Task`, `AskUserQuestion`, ...)
  remain in the agent's tool namespace. `allowed_tools` is observed to
  be additive, not exclusive.
- Plugin-managed SessionStart hooks still fire and appear at the head
  of each trace as `system:hook_*` events. Not errors, just noise.
- `total_cost_usd` reported by the CLI is **notional** under
  subscription auth — the number is what the run would cost on the API
  endpoint, but no credit is actually charged.
- Latency is higher than `--bare` mode (~30s vs ~5-7s for the simple
  `list_and_add` scenario).

If you need a clean reproducible baseline (e.g. for Phase 2 raw-photo
benchmarks or production cost estimation), switch back to `--bare` mode
and pay Anthropic API credit. The current PoC explicitly chose the
non_bare_oauth trade-off to avoid the credit top-up.

## How to run

```bash
cd /Users/eason_tseng/playground/project/photo-editor/poc

# Phase 1 smoke (single scenario, ~30s):
SCENARIO_FILTER=list_and_add .venv/bin/python agent_driver.py

# Full Phase 1 (5 scenarios; subscription quota burn ~minutes):
.venv/bin/python agent_driver.py

# Phase 2 smoke (raw-photo MCP, single scenario):
rm -f /tmp/p2_full_edit.jpg
MCP_SERVER_NAME=rawphoto \
MCP_SERVER_CMD=/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/.venv/bin/python \
MCP_SERVER_ARGS=/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/server.py \
ALLOWED_TOOLS=load_raw,analyze_raw,apply_adjustments,export,discard_session \
RAW_MCP_ALLOWED_ROOTS=/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/tests/fixtures:/tmp \
SCENARIOS_FILE=scenarios_phase2.py \
SCENARIO_FILTER=p2_load_preview \
.venv/bin/python agent_driver.py

# Optional overrides:
CLAUDE_CLI_PATH=/path/to/claude       # default: SDK-bundled CLI
SCENARIO_FILTER=name1,name2           # default: all scenarios
MCP_SERVER_NAME=...                   # default: echo; use single-token name (no _ or -)
MCP_SERVER_CMD=...                    # default: poc/.venv/bin/python
MCP_SERVER_ARGS=...                   # default: poc/echo_mcp_server.py
ALLOWED_TOOLS=add,divide              # default: add,divide
SCENARIOS_FILE=scenarios.py           # default: scenarios.py
```

Traces are written to `traces/<scenario>_<timestamp>.json`.

## Files

- `agent_driver.py` — main driver; spawns SDK + iterates scenarios
- `driver_helpers.py` — pure helpers (env build, status classify, pre-delete)
- `echo_mcp_server.py` — toy MCP server exposing `add` / `divide` for Phase 1
- `scenarios.py` — Phase 1 scenarios (data only)
- `scenarios_phase2.py` — Phase 2 raw-photo scenarios (data only; prompt-constrained + forbidden_tools)
- `test_driver_helpers.py` — unit tests for helpers (no SDK / network)
- `test_echo_smoke.py` — smoke test for the MCP server itself
- `SDK_NOTES.md` — discovered SDK API surface + Phase 1 observed behavior
- `traces/` — per-run JSON traces
- `.env.example` — env-var template (only needed if running in --bare mode)
