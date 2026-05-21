# claude-agent-sdk 0.2.82 — Discovered API surface

Validated: 2026-05-21
PoC commit base: pre-Task 3 (after Task 1 reinstall with `mcp>=1.23.0`)

---

## Architecture surprise — read first

`claude-agent-sdk` 0.2.82 is **not** a direct Anthropic API client. It is a
thin wrapper that spawns the `claude` CLI binary as a subprocess and
communicates with it over stdio JSON-RPC. The CLI then talks to the
Anthropic API and (separately) spawns any MCP servers declared in
`--mcp-config`.

Concretely, the runtime topology for the PoC is **two-layer subprocess**:

```
poc/agent_driver.py
  └── spawns: claude CLI (2.1.145) via subprocess (transport: subprocess_cli)
       ├── HTTPS → api.anthropic.com (Haiku 4.5)
       └── spawns: echo_mcp_server.py (stdio MCP child)
```

Evidence:
- `claude_agent_sdk._internal.transport.subprocess_cli.py:307-332` builds
  `cmd = [..., "--mcp-config", json.dumps({"mcpServers": servers_for_cli})]`
  and execs the CLI.
- Top-level `CLINotFoundError` exception in the SDK confirms the CLI
  dependency.
- `ClaudeAgentOptions.cli_path` field lets callers override the CLI binary.
- `permission_mode` docstring references "CLI prompts for dangerous tools".

Implication for the PoC:
- The PoC depends on `claude` being installed on PATH (or `cli_path`
  pointing at it). Local box: `/Users/eason_tseng/.local/bin/claude`
  version 2.1.145 — verified.
- Auth: the CLI handles Anthropic auth. The PoC initially considered
  `--bare` + `ANTHROPIC_API_KEY`, but final observed runs used
  non-bare OAuth/subscription mode to avoid API credit top-up. This
  keeps the PoC cheap but introduces the non-bare trade-offs documented
  below.
- This is **not** an F-failure. The plan's "spawn stdio MCP child" still
  works — it just happens inside the CLI process, not inside the PoC
  process. The wire-protocol semantics are unchanged.

### Conclusion to carry into the README / project plan

What this PoC actually validates is the **"SDK → Claude CLI → MCP stdio"
pipeline**, not a pure-Python `SDK ↔ Anthropic API` integration. The
distinction matters for App A's downstream packaging story:

- If shipping App A to users who cannot be required to install Claude
  Code CLI (e.g. non-developer photographers), this SDK path is not
  viable as-is and the team needs either (a) a self-written thin agent
  loop talking directly to Anthropic Messages API, or (b) a different
  SDK route that doesn't depend on the CLI binary.
- For the PoC's own scope (validate stdio MCP wiring works end-to-end
  with raw-photo server), this is fine — flagging it now so the App A
  packaging discussion isn't ambushed by the dependency later.

---

## Non-bare OAuth mode (Phase 1 smoke, observed 2026-05-21)

Phase 1 was eventually run in **non_bare_oauth** mode (driver's `MODE`
constant) because the team did not want to top up Anthropic API credit
for the PoC. `--bare` and subscription OAuth are mutually exclusive on
claude CLI 2.1.x — `--bare` is documented as "Anthropic auth is strictly
ANTHROPIC_API_KEY or apiKeyHelper via --settings (OAuth and keychain are
never read)". So the driver was changed to:

- Drop `extra_args={"bare": None}`
- Pass `settings='{"hooks": {}}'` to ephemeral-override host hooks
  (silences user-level Stop/PreToolUse hooks without touching
  `~/.claude/settings.json`)

### Observed behavior — what changes vs `--bare` mode

1. **Built-in Claude Code tools are loaded into the agent's tool
   namespace.** A run's `system:init` shows e.g.
   `'tools': ['Task', 'AskUserQuestion', 'Bash', ...]` alongside the
   `mcp__<server>__*` tools. The agent may freely choose any of them.

2. **`allowed_tools` observed as additive, not exclusive** in this run
   (until later disproven by direct testing). Setting
   `allowed_tools=["mcp__echo__add", "mcp__echo__divide"]` did not
   prevent the agent from picking `Bash` to compute `echo $((2 + 3))`
   when the prompt only said "use the tools available to add 2 and 3".

3. **Plugin-managed SessionStart hooks still fire** even with
   `settings='{"hooks": {}}'`. The override appears to replace
   user-level hooks but does not disable plugins that register their
   own SessionStart hooks. Trace will contain `system:hook_started`
   and `system:hook_response` events at the head — these are not
   errors, just pollution.

4. **`total_cost_usd` is notional, not billed.** The CLI computes the
   number as if the run went through the API endpoint, but
   subscription auth means no credit is charged. Do not use this
   number for production cost estimation in this mode. Phase 2 and
   any production budgeting must re-measure under `--bare` + API key.

5. **Latency is higher.** Phase 1 forced-prompt smoke: ~30s for one
   scenario with 3 tool calls. `--bare` baseline (previous run) was
   ~5-7s. Extra time spent on plugin init and broader system prompt.

### To force MCP tool invocation in non-bare mode

Prompt engineering must be explicit. The Phase 1 `list_and_add` scenario
was rewritten as:

> You MUST use the MCP echo add tool to add 2 and 3. Do not use Bash,
> shell arithmetic, or any built-in Claude Code tool.

Combined with `forbidden_tools: ["Bash"]` in the scenario, the run then
called `mcp__echo__add` instead of `Bash`. Without this prompt
constraint, the agent's natural choice was `Bash`.

App A implication: any production prompt that wants the agent to use a
specific raw-photo MCP tool (e.g. `mcp__raw_photo__decode`) must
explicitly forbid `Bash` and the other built-in tools, or accept the
agent may bypass MCP. This is a non-trivial prompt-engineering
constraint for App A's UX design.

### Phase 1 conclusion split

- **Registration observed:** `echo_mcp_server.py` spawns successfully;
  the CLI registers `mcp__echo__add` / `mcp__echo__divide` in the
  agent's tool namespace; `system:init` lists them; tool list is
  non-empty. **This is verified.**
- **Invocation verified under prompt-constrained non_bare_oauth mode:**
  with the forced prompt above and `forbidden_tools=["Bash"]`, the
  agent invokes `mcp__echo__add` and receives the expected result
  back through the stdio bridge. **This is verified once,
  prompt-bound, not as default behavior.**

What is **not** verified:
- Default behavior (without prompt forcing) of MCP tool invocation
- Behavior under `--bare` mode (would require API key — not run in
  this PoC)
- Behavior with raw-photo MCP server (Phase 2) — see Phase 2 section
  below for what Phase 2 did/did not verify

---

## Phase 2 raw-photo (observed 2026-05-21)

Phase 2 swapped in `raw-photo-mcp-server` (at
`/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/`) via env
vars (`MCP_SERVER_CMD`, `MCP_SERVER_ARGS`, `ALLOWED_TOOLS`,
`RAW_MCP_ALLOWED_ROOTS`, `SCENARIOS_FILE=scenarios_phase2.py`,
`MCP_SERVER_NAME=rawphoto`). 3 scenarios attempted. Driver code did
not change between Phase 1 and Phase 2 — only env-var config and
the scenario file.

### Verified (stable, reproducible)

- **raw-photo MCP registration via the SDK is functional.** With the
  driver's `mcp_servers={"rawphoto": {...}}` config, the CLI spawns
  the raw-photo MCP child process and the namespace
  `mcp__rawphoto__*` appears in the agent's tool set.
- **`mcp__rawphoto__load_raw` invocation succeeded end-to-end on
  `p2_load_preview`**: tool called, RAW file read, EXIF returned,
  agent's `final_text` correctly identified the camera ("Leica V-LUX
  (Typ 114)").
- **`ImageContent` payload does not bleed into `final_text` on this
  path.** `p2_load_preview`'s `forbidden_in_final_text` regex
  (100+ consecutive base64-chars) did not hit. Protocol-level
  unknown #1 (stdio ImageContent base64 leak) is at least
  not-broken on this one verified path.
- **Cold-start wait *can* succeed** when the agent is patient:
  `p2_load_preview` issued 4 × `WaitForMcpServers` + 1 ×
  `ListMcpResourcesTool` before retrying `load_raw` successfully
  (~87 s total).

### Not stably verified (reproducible but inconsistent)

- **Multi-tool chained edit/export (`p2_full_edit`):** 2/2 attempts
  failed at the cold-start step. Agent called
  `WaitForMcpServers` twice, called `load_raw` once and saw the
  not-ready response, then gave up rather than waiting more. No
  `apply_adjustments` or `export` was ever attempted.
  `/tmp/p2_full_edit.jpg` was never written.
- **Sandbox violation error path (`p2_sandbox_violation`):** agent
  emitted 0 tool calls in the run. It read the scenario prompt's
  "do not retry" clause, concluded the MCP tool was "not
  available," and answered in `final_text` without exercising
  `WaitForMcpServers` at all. The actual `path_safety` rejection
  path inside raw-photo MCP was never reached.
- **Long-running tool call vs SDK timeout** (protocol-level unknown
  #2 from Phase 1's "Phase 2 真正該驗 protocol-level unknowns"
  list): not verified, because no Phase 2 run successfully
  invoked `apply_adjustments` / `export` (the ~5 s tool calls that
  would have probed this).
- **Agent's MCP-readiness wait strategy:** observed varying
  between 4 waits, 2 waits, and 0 waits across the three
  scenarios. Same SDK, same MCP server, same model — only the
  prompt differs. Behavior is non-deterministic and
  prompt-sensitive.

### Architectural implication for App A

`claude-agent-sdk` + non-bare-OAuth + Haiku 4.5 + a cold MCP
server **cannot delegate MCP-readiness / retry / cold-start
handling to the LLM**. The agent's patience is determined
in-context by prompt phrasing (a "do not retry" intended for
path/tool fallback was interpreted by Haiku as "do not retry the
readiness wait either"). For App A's production sidecar:

- The driver/sidecar layer must **explicitly pre-warm** the MCP
  server before passing control to the agent loop, or
- **Explicitly wait for readiness** in the driver and only invoke
  the SDK once the MCP child is verified up, or
- **Control retries from outside the LLM** (driver-level loop on
  initial-readiness failure).

Prompt is auxiliary for tool *routing* (already exercised in
Phase 1) — it is **not** a reliable control plane for
infrastructure-level concerns like cold-start, retries, or
readiness. Treat prompt's "must use tool X" as best-effort, not
as a guarantee.

### Phase 2 incidental gotcha: MCP server name normalization

The driver passed `MCP_SERVER_NAME=raw_photo` (underscore); the
CLI/SDK appears to expose the server under a normalized name
`raw-photo` (hyphen) — Haiku then called
`WaitForMcpServers({"servers": ["raw-photo"]})` and got back
`"Unknown ... raw-photo"` because the registered key was
`raw_photo`. Workaround used: rename to single-token `rawphoto`
(no underscore, no hyphen). Where this normalization happens
inside the CLI/SDK is not documented; if mixing case or
separators in MCP server names, expect surprises.

---

## Entry point

```python
from claude_agent_sdk import query, ClaudeAgentOptions
```

`query()` is an async generator. Signature (abridged):

```python
async def query(
    *,
    prompt: str | AsyncIterable[dict],
    options: ClaudeAgentOptions | None = None,
    transport: Transport | None = None,
) -> AsyncIterator[UserMessage | AssistantMessage | SystemMessage
                  | ResultMessage | StreamEvent | RateLimitEvent]
```

For the PoC we use `prompt: str` (single-shot) and ignore the streaming
prompt mode. `transport` stays default (= `SubprocessCLITransport`).

`ClaudeSDKClient` exists for long-lived sessions with interrupts; PoC
does not need it.

## How to register a stdio MCP server

```python
from claude_agent_sdk import query, ClaudeAgentOptions

options = ClaudeAgentOptions(
    model="claude-haiku-4-5",
    permission_mode="bypassPermissions",   # required: do not prompt for MCP tool calls
    allowed_tools=["mcp__echo__add", "mcp__echo__divide"],
    mcp_servers={
        "echo": {
            "type": "stdio",
            "command": ".venv/bin/python",
            "args": ["echo_mcp_server.py"],
            "env": {},
        },
    },
    cwd="/Users/eason_tseng/playground/project/photo-editor/poc",
)
```

Key shape: `mcp_servers` is `dict[str, McpStdioServerConfig | McpSSEServerConfig
| McpHttpServerConfig | McpSdkServerConfig]`. Each TypedDict carries a
`type` discriminator. Our case is `"stdio"` with `command`, `args`, `env`.

The SDK serializes this to `--mcp-config '{"mcpServers": {"echo": {...}}}'`
and execs the CLI. So **whatever the CLI accepts in `--mcp-config` is
what the SDK accepts**.

### Tool naming convention

Inside the agent's tool namespace, MCP tools are referenced as
`mcp__<server>__<tool>`. Server name comes from the `mcp_servers` dict
key; tool name comes from the MCP server's own tool registration. So:

- server key `"echo"` + tool `"add"` → `"mcp__echo__add"`
- server key `"raw_photo"` + tool `"load_raw"` → `"mcp__raw_photo__load_raw"`

`allowed_tools` must use this fully qualified form; otherwise the CLI
won't whitelist them and Haiku will either skip the tool or get blocked.

## How to send prompt and iterate messages

```python
async def run_scenario(prompt: str, options: ClaudeAgentOptions) -> list:
    messages: list = []
    async for msg in query(prompt=prompt, options=options):
        messages.append(msg)
        # See classification logic in driver_helpers.classify_status
    return messages
```

The async iterator yields messages in arrival order. Final message of a
successful run is a `ResultMessage` with `is_error=False`. On failure it
is still a `ResultMessage`, but `is_error=True` and `errors` may be
populated.

## Message and content-block shapes

### Top-level messages (from `query()`)

| Type | Key attributes used by PoC |
|---|---|
| `UserMessage` | `content: str | list[block]`, `tool_use_result: dict | None` (set when CLI replays a tool result back into the loop) |
| `AssistantMessage` | `content: list[TextBlock | ThinkingBlock | ToolUseBlock | ToolResultBlock | ...]`, `model`, `usage: dict | None`, `stop_reason`, `error` |
| `SystemMessage` | `subtype: str`, `data: dict` — startup / init / mcp-server-loaded notices |
| `ResultMessage` | `is_error: bool`, `duration_ms`, `duration_api_ms`, `num_turns`, `total_cost_usd`, `usage`, `model_usage`, `errors: list[str] | None`, `permission_denials`, `api_error_status: int | None`, `result: str | None` |
| `StreamEvent` | partial-message events, suppressed unless `include_partial_messages=True` |
| `RateLimitEvent` | rate-limit notices; PoC just logs and continues |

### Content blocks

| Type | Attributes |
|---|---|
| `TextBlock` | `text: str` |
| `ThinkingBlock` | `thinking: str`, `signature: str` |
| `ToolUseBlock` | `id: str`, `name: str` (e.g. `"mcp__echo__add"`), `input: dict` |
| `ToolResultBlock` | `tool_use_id: str`, `content: str | list[dict] | None`, `is_error: bool | None` |

### Detecting a tool call in PoC

Iterate `assistant_msg.content` for `ToolUseBlock` instances. The block's
`name` field is what `assertions.expected_tools` matches against.

### Distinguishing "final assistant turn" vs "expects another tool round"

In `query()` mode each agent turn that calls a tool generates an
`AssistantMessage` (with `ToolUseBlock`s), the SDK replays the result as
a `UserMessage` with `tool_use_result`, and the loop continues. The end
of the conversation is signaled by `ResultMessage` (always last). So:

- Iterate until you see `ResultMessage` — that is the terminator.
- The last `AssistantMessage` before `ResultMessage` carries the final
  text answer in its `TextBlock`s.

## Token usage exposure

**Exposed** (good — plan's "Not exposed" fallback path not needed):

- `ResultMessage.usage: dict[str, Any] | None` — top-level usage for the
  whole run. Shape mirrors Anthropic Messages API usage object
  (`input_tokens`, `output_tokens`, `cache_*`, etc.). Need to verify
  exact key names against a real Phase 1 trace.
- `ResultMessage.model_usage: dict[str, Any] | None` — per-model
  breakdown (Haiku 4.5 + any auxiliary models the CLI uses).
- `ResultMessage.total_cost_usd: float | None` — pre-computed cost,
  saves PoC from doing rate math.
- `ResultMessage.duration_ms` / `duration_api_ms` — wall-clock vs
  API-time, useful for separating tool latency from API latency.
- `AssistantMessage.usage: dict | None` — per-turn usage.

PoC trace can record these directly. No need to write `None` placeholders.

## Notes / Gotchas

1. **Permissions must be bypassed for MCP tool calls.** Default mode
   prompts interactively (which deadlocks PoC). Use
   `permission_mode="bypassPermissions"` plus an explicit `allowed_tools`
   list as defense-in-depth.

2. **CLAUDE.md auto-discovery pollutes the prompt.** Without
   intervention, the CLI auto-loads any CLAUDE.md it finds in `cwd` and
   ancestors. For PoC reproducibility, consider passing
   `extra_args={"bare": None}` to inject `--bare` (skips CLAUDE.md /
   hooks / plugin sync / auto-memory / keychain reads). Tradeoffs: also
   skips skills, and **forces ANTHROPIC_API_KEY/apiKeyHelper-only auth**
   (OAuth/subscription is disabled). See the "Non-bare OAuth mode"
   section above for the trade-off this PoC actually took.

3. **`--mcp-config` JSON shape.** SDK emits
   `{"mcpServers": {<name>: <McpStdioServerConfig dict>}}`. If you ever
   need to bypass the SDK and call the CLI directly, this is the exact
   JSON to feed it.

4. **`env` inheritance.** The `env` dict in `McpStdioServerConfig` is
   what the CLI passes to the MCP child. Anything not listed is **not**
   inherited by default from the SDK's own env — confirm whether
   `RAW_MCP_ALLOWED_ROOTS` needs to be explicitly forwarded in Phase 2.

5. **CLI must be on PATH.** If `claude` is missing, the SDK raises
   `CLINotFoundError`. Override with `ClaudeAgentOptions.cli_path` if
   needed (e.g. CI environments).

6. **Anthropic auth.** Two routes, mutually exclusive with `--bare`:
   - With `--bare`: `ANTHROPIC_API_KEY` env var or `apiKeyHelper` via
     `--settings` is required. OAuth/keychain is skipped.
   - Without `--bare`: CLI reads OAuth from the macOS Keychain (or
     `~/.claude/.credentials.json` on other platforms) if available,
     fallback to `ANTHROPIC_API_KEY` env var. Subscription auth works
     this route.
   The SDK passes the parent process's `os.environ` through to the
   spawned CLI; it does not handle credentials directly.

7. **No retry/backoff in SDK.** Rate-limit events surface as
   `RateLimitEvent`; it's PoC's job to decide whether to retry. For the
   8 scenarios, just log and let the run fail (loud F-mode signal).

8. **`load_timeout_ms=60000` default.** This is the CLI handshake
   timeout, not the per-tool-call timeout. For Phase 2 `load_raw` on a
   big RAW, watch for F8 (tool timeout from the CLI's MCP layer, not
   from the SDK).

---

## Quick reference: PoC `agent_driver.py` skeleton

Based on the above, the driver's hot path is:

```python
import os
from claude_agent_sdk import (
    query, ClaudeAgentOptions,
    AssistantMessage, ResultMessage, ToolUseBlock, TextBlock,
)

async def run_one(scenario, allowed_tools, server_config):
    options = ClaudeAgentOptions(
        model="claude-haiku-4-5",
        permission_mode="bypassPermissions",
        allowed_tools=allowed_tools,
        mcp_servers={"echo": server_config},
        cwd=os.environ.get("POC_CWD"),
        extra_args={"bare": None},  # optional: skip CLAUDE.md
    )
    tool_calls, final_text, result = [], "", None
    async for msg in query(prompt=scenario.prompt, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, ToolUseBlock):
                    tool_calls.append({"name": block.name, "input": block.input})
                elif isinstance(block, TextBlock):
                    final_text = block.text  # last one wins
        elif isinstance(msg, ResultMessage):
            result = msg
    return tool_calls, final_text, result
```

Task 5 will turn this into the full driver with classify_status + trace
serialization. Task 6 wires it to Phase 1 scenarios.
