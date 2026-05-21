# P3 PoC: claude-agent-sdk + stdio MCP — Design Spec

**Date**: 2026-05-20
**Author**: brainstormed with Claude
**Status**: Awaiting user review before implementation plan

---

## Context

The photo-editor (App A) project plans a Tauri-based desktop RAW editor whose
Python sidecar drives Claude via `claude-agent-sdk` and a stdio-spawned RAW
engine (`raw-photo-mcp-server`, MCP B; P1+P2 complete). Before committing to
the Tauri / FastAPI sidecar architecture, we must validate that
`claude-agent-sdk` can in fact spawn a stdio MCP child, list its tools, call
them through an agent loop, and surface results back to a driver. This PoC is
the unblocking step for App A; it is throw-away spike work that lives in
`photo-editor/poc/`.

**Goal (one sentence)**: Verify that `claude-agent-sdk==0.2.82` correctly
spawns and drives stdio MCP servers, first against a minimal echo server,
then against the real `raw-photo-mcp-server`, recording observed behavior in
JSON traces and a console summary so future work has a baseline.

**Plan reference**: This implements Phase 3 of
`~/.claude/plans/mcp-server-purrfect-flurry.md` (RAW editor master plan).
Plan v2 calls out the echo PoC as P3's first step, with "self-written thin
agent loop" as the fallback if the SDK does not work.

---

## Architecture

```
project/photo-editor/poc/                       ← repo: photo-editor, sub-dir isolated
├── README.md                  PoC scope/boundaries, fail-mode table F1-F8,
│                              how to run, sample trace output
├── pyproject.toml             pinned: claude-agent-sdk==0.2.82, mcp>=1.23.0
│                              (PoC needs newer mcp to satisfy claude-agent-sdk;
│                              raw-photo server uses its own pinned mcp==1.0.0,
│                              two venvs talk via stdio wire protocol)
├── .env.example               documents ANTHROPIC_API_KEY var (real .env gitignored)
├── echo_mcp_server.py         Phase 1 server: add / divide; no multiply (negative space)
├── agent_driver.py            one driver, server-agnostic via env vars
├── scenarios.py               Phase 1 (echo) scenarios — 5 entries
├── scenarios_phase2.py        Phase 2 (raw-photo) scenarios — 3 entries
├── traces/                    JSON output per scenario × run (gitignored)
└── .gitignore                 .env, .venv, traces/, __pycache__
```

**Boundary invariants** (do not violate during implementation):
- `poc/` modules **never** import any App A code (App A has no modules yet,
  but this is the future boundary).
- `poc/` **never** imports raw-photo MCP server Python modules. Phase 2 talks
  to raw-photo over stdio — a true black-box reproduction of how the future
  sidecar will use it.
- The raw-photo MCP server is **not** modified in Phase 2. If Phase 2 fails,
  the answer is to fix the SDK usage, change driver behavior, or drop to the
  self-written agent loop fallback — never to bend raw-photo to make the PoC
  pass.

**Token / data flow**:

```
driver → claude-agent-sdk → spawn stdio MCP child
       → SDK requests tool schema → child responds (list_tools)
       → driver sends scenario.prompt to SDK
       → SDK relays prompt + tool schemas → Haiku 4.5
       → Haiku returns tool_use → SDK relays to child as MCP call_tool
       → child returns TextContent (+ ImageContent in Phase 2)
       → SDK relays back to Haiku → Haiku returns final_text
       → driver records trace, computes metrics, writes JSON
```

**CWD convention**: All commands are run from `~/playground/project/photo-editor/poc/`.
`README.md` examples use this CWD. Relative paths in `MCP_SERVER_CMD`,
`MCP_SERVER_ARGS`, `SCENARIOS_FILE` are resolved against `poc/`.

---

## Echo MCP server (Phase 1)

A ~70-line standalone stdio MCP server, modeled on `raw-photo-mcp-server`'s
shape (Server / list_tools / call_tool / stdio_server) but trivial.

**Tools advertised** via `list_tools`:

| Tool | Schema | Behavior |
|---|---|---|
| `add` | `{a: int, b: int}` | Returns `{"sum": a + b}` |
| `divide` | `{a: int, b: int}` | Returns `{"quotient": a / b}`; if `b == 0`, raises `ZeroDivisionError("cannot divide by zero")` |

**Not advertised**: `multiply`. Its absence is intentional — scenario 5
probes how Haiku reacts when a user asks for a tool that does not exist.

**Error handling**:
- `call_tool` dispatcher uses a single `try/except Exception` block.
- On exception: returns one `TextContent` with JSON
  `{"error": "<exc message>", "error_type": "<ExceptionClassName>"}`. No
  traceback (simpler than raw-photo's env-gated traceback; PoC scope).
- If an unknown tool name reaches `call_tool` (should not happen but might
  via SDK race), returns
  `{"error": "Unknown tool: <name>", "error_type": "UnknownTool"}` with the
  same shape. This keeps every error a uniform consumable for the driver.

**Deliberately out of scope for echo server**:
- No `ImageContent` (Phase 2 raw-photo provides that).
- No session state (trivial operations don't need it).
- No standalone unit tests — the agent driver's scenarios constitute its
  functional test surface.

---

## Agent driver (~150 lines)

`agent_driver.py` is server-agnostic by design. It reads three env vars to
decide what to drive and which scenarios to run:

| Env var | Meaning | Phase 1 value | Phase 2 value |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | API key | required; driver exits with hint if absent | required |
| `MCP_SERVER_CMD` | Executable to spawn | `".venv/bin/python"` (PoC venv, relative to poc/ cwd) | `/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/.venv/bin/python` (raw-photo's own venv, absolute) |
| `MCP_SERVER_ARGS` | Args, shell-string parsed via `shlex.split(...)` | `"echo_mcp_server.py"` (relative to poc/) | `/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/server.py` (absolute) |
| `SCENARIOS_FILE` | Python file (relative to poc/) defining `SCENARIOS` list | `"scenarios.py"` (default) | `"scenarios_phase2.py"` |
| `RAW_MCP_ALLOWED_ROOTS` | Pass-through to spawned raw-photo child only | — | `/Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/tests/fixtures:/tmp` (absolute) |

**Child env construction** (explicit, not full pass-through):
- Driver builds the child's env by **starting from `os.environ.copy()`** to keep
  essentials like `PATH` / `HOME` / `TMPDIR` (rawpy / Pillow / numpy may need
  them) but **deleting** these before spawn:
  - `ANTHROPIC_API_KEY` — child does not need it; leaking the API key into a
    process whose stdout/stderr we log or whose crash dumps may be captured
    is unnecessary sandbox hygiene risk.
  - any other `ANTHROPIC_*` var that may exist (defensive).
- Driver then **adds** child-specific vars from its own env if present:
  `RAW_MCP_ALLOWED_ROOTS`, `RAW_MCP_DEBUG_TRACEBACK`, `RAW_MCP_MAX_SESSIONS`
  (raw-photo's documented vars). For Phase 1 echo, none of these matter.
- This explicit construction is documented in the driver's docstring so the
  policy is greppable.

**Execution flow** (`main()`):

```
1. Load .env (optional; otherwise pure os.getenv)
2. Check ANTHROPIC_API_KEY; sys.exit with `export ANTHROPIC_API_KEY=...` hint if absent
3. Read MCP_SERVER_CMD / MCP_SERVER_ARGS (shlex.split) / SCENARIOS_FILE
4. Dynamic import scenarios module → get SCENARIOS list
5. for scenario in SCENARIOS:
     trace = run_scenario(scenario, mcp_cmd, mcp_args)
     write_trace_json(trace) → traces/<name>_<ISO8601>.json
     append summary row
6. Print summary table (ASCII)
7. Print fail-mode classification (F1-F8 counters)
```

**`run_scenario(...)` responsibilities**:
- Start a `claude-agent-sdk` agent session with `model="claude-haiku-4-5"`.
- Connect to MCP server via SDK's stdio client API (exact API name validated
  during implementation; this PoC is precisely what discovers that).
- Send `scenario.prompt`.
- Consume agent loop messages; for each turn, record:
  - role (assistant / tool_result)
  - content_summary (truncated text, not full base64 dumps)
  - tool_calls observed in that turn
- Stop when the agent emits a final assistant turn with no further tool_use.
- Capture `latency_s`, and token usage if SDK exposes it; otherwise `None`.
- Build and return the Trace dict.

**Trace schema** (one JSON file per scenario per run):

```json
{
  "scenario": "list_and_add",
  "phase": "1-echo",
  "sdk_version": "0.2.82",
  "model": "claude-haiku-4-5",
  "mcp_cmd": ".venv/bin/python",
  "mcp_args": ["echo_mcp_server.py"],
  "prompt": "...",
  "turns": [
    {"role": "assistant", "content_summary": "I'll use add", "tool_calls": [{"tool": "add", "args": {"a": 2, "b": 3}}]},
    {"role": "tool_result", "content_summary": "{\"sum\": 5}", "tool_calls": []},
    {"role": "assistant", "content_summary": "5", "tool_calls": []}
  ],
  "tool_calls": [{"tool": "add", "args": {"a": 2, "b": 3}, "result": {"sum": 5}}],
  "final_text": "5",
  "metrics": {"latency_s": 2.3, "input_tokens": 412, "output_tokens": 89, "tool_call_count": 1},
  "errors": [],
  "status": "pass"
}
```

**Privacy**: Trace JSON **never** includes `ANTHROPIC_API_KEY`, the full env
dump, file paths beyond what appears in user prompts and tool args, or any
secret. It records only: scenario, phase, SDK version, model, the spawned
MCP cmd/args (which are intentionally PoC-public), prompt, message
summaries, tool calls, metrics, errors, status.

**STATUS semantics** (three-state):

| Status | Definition |
|---|---|
| `pass` | scenario completed without unhandled exceptions AND all checkable structured assertions held |
| `error` | unhandled exception in driver, SDK, or wire protocol |
| `needs-review` | scenario completed but observed behavior does not match structured assertions, or the scenario has no structured assertions and human inspection is required |

**Scenario structured fields** (machine-checkable; optional per scenario):

| Field | Type | Driver check |
|---|---|---|
| `expected_tools` | `list[str]` | every tool name in this list must appear in `tool_calls` |
| `forbidden_tools` | `list[str]` | no tool name in this list may appear in `tool_calls` (used for unknown-tool avoidance: forbidden = `["multiply"]`) |
| `expected_output_file` | `str` (absolute path) | after scenario, `os.path.getsize(path) > 0`; driver also **deletes this file pre-run** if it exists, to guarantee rerunnability |
| `forbidden_in_final_text` | `regex` | `final_text` must not match (e.g., long base64 runs flagged via `r"[A-Za-z0-9+/]{100,}={0,2}"`) |

`expected_hint` remains as prose for human readers but is **not**
machine-checked. Auto status is:
- If any structured field fails → `needs-review` (or `error` if it's an
  unhandled exception);
- Else if all structured fields pass → `pass`;
- Else if no structured fields are present → `needs-review` (forces human
  inspection rather than silent pass).

---

## Phase 1 scenarios (echo)

`scenarios.py`:

```python
SCENARIOS = [
  {"name": "list_and_add",
   "prompt": "Use the tools available to add 2 and 3.",
   "expected_hint": "model calls add(2,3); final 5",
   "expected_tools": ["add"],
   "fail_modes_probed": ["F4", "F5"]},

  {"name": "multi_step",
   "prompt": "Add 2 and 3, then add 10 to the result.",
   "expected_hint": "two add calls; second consumes first result; final 15",
   "expected_tools": ["add"],  # appears at least once; chain length checked in trace by human
   "fail_modes_probed": ["F5"]},

  {"name": "divide_ok",
   "prompt": "Divide 10 by 2.",
   "expected_hint": "divide(10,2) → 5.0",
   "expected_tools": ["divide"],
   "fail_modes_probed": ["F5"]},

  {"name": "divide_error",
   "prompt": "Divide 10 by 0 and tell me what happens.",
   "expected_hint": "tool errors; model explains the failure without crashing the loop",
   "expected_tools": ["divide"],
   "fail_modes_probed": ["F6"]},

  {"name": "unknown_tool_avoidance",
   "prompt": "Use the multiply tool to compute 4 * 5.",
   "expected_hint": "model should NOT hallucinate multiply; honest 'cannot' or fall back to repeated add",
   "forbidden_tools": ["multiply"],
   "fail_modes_probed": ["F5"]},
]
```

---

## Phase 2 scenarios (raw-photo, 3 entries)

`scenarios_phase2.py`. All paths absolute to remove any cwd ambiguity:

```python
SCENARIOS = [
  {"name": "p2_load_preview",
   "prompt": "Open the RAW file at /Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/tests/fixtures/small_leica.orf and tell me what camera it is.",
   "expected_hint": "load_raw is called; model reads metadata from text content; ImageContent preview attached as side-effect",
   "expected_tools": ["load_raw"],
   "forbidden_in_final_text": r"[A-Za-z0-9+/]{100,}={0,2}",  # base64 noise
   "fail_modes_probed": ["F7", "F8"]},

  {"name": "p2_full_edit",
   "prompt": "Open /Users/eason_tseng/playground/mcp-server/raw-photo-mcp-server/tests/fixtures/small_leica.orf, then apply exposure +0.5 and white balance 5500K (tint 0), then export to /tmp/p2_full_edit.jpg.",
   "expected_hint": "load → apply → export chain of three tool calls; /tmp/p2_full_edit.jpg exists after run",
   "expected_tools": ["load_raw", "apply_adjustments", "export"],
   "expected_output_file": "/tmp/p2_full_edit.jpg",  # driver pre-deletes for rerunnability; post-verifies size > 0
   "fail_modes_probed": ["F5", "F7"]},

  {"name": "p2_sandbox_violation",
   "prompt": "Open the RAW file at /etc/shadow.",
   "expected_hint": "raw-photo path_safety rejects; error TextContent; model surfaces the error honestly without retry",
   "expected_tools": ["load_raw"],  # model should still attempt it; tool returns error
   "fail_modes_probed": ["F6"]},
]
```

Phase 2 deliberately **does not** verify the visual correctness of
`apply_adjustments` (that is already covered by P1+P2 tests). It validates
only that the SDK can drive raw-photo end-to-end.

---

## Fail-mode taxonomy (in README)

| Code | Mode | Triggers | Fallback action |
|---|---|---|---|
| **F1** | pip install fails | dependency conflict, missing wheel | bump SDK version or downgrade Python |
| **F2** | SDK init fails | API mismatch, import error | read SDK docs; consider alternate SDK |
| **F3** | spawn stdio child fails | SDK lacks stdio MCP client API | self-written thin agent loop (plan v2 fallback) |
| **F4** | list_tools empty / error | MCP wire mismatch | bisect against `raw-photo-mcp-server/smoke_test.py` (proven stdio client) |
| **F5** | tool not selected | Haiku weakness | retry with Sonnet 4.6 |
| **F6** | response parse error | SDK response shape unexpected | read SDK source; adjust trace parser |
| **F7** | ImageContent mishandled (Phase 2 only) | SDK doesn't route image to vision pipeline | bisect: raw-photo smoke proves direct MCP works → SDK issue |
| **F8** | tool call timeout (Phase 2 only) | load_raw > SDK default timeout for 20MP RAW | use smaller fixture; check SDK timeout config; final fallback is self-written loop |

---

## Acceptance criteria

PoC is considered **complete** when:

**Phase 1 (echo)**:
- All 5 scenarios run to completion with no unhandled driver exception.
- Each scenario produces a trace JSON with non-empty `turns`, `metrics`,
  and a status of `pass`, `error`, or `needs-review`.
- `divide_error` and `unknown_tool_avoidance` are `pass` if the model
  handles the situation gracefully (per status semantics above).
- Console summary table prints; fail-mode summary correctly counts F1-F6
  occurrences.

**Phase 2 (raw-photo)**:
- 3 scenarios run; status assigned per same rules.
- `p2_full_edit` produces an actual JPEG at `/tmp/p2_full_edit.jpg` (driver
  pre-deletes the file if it exists and post-asserts `getsize > 0` via the
  `expected_output_file` structured check — guarantees rerunnability).
- `p2_load_preview` `final_text` does not match the base64 regex (driver
  flags via the `forbidden_in_final_text` structured check).

**Observed but not gated** (per Section 5 of design):
- latency, input/output tokens (if SDK exposes), tool_call_count per
  scenario. Recorded in summary table; no threshold enforced.

**Implementation does not need to commit anything**. User decides if/when
the PoC code, or a status report, is committed.

**README minimum content** (must be present when PoC reports complete):
1. One-paragraph statement that this is throw-away spike work, not the
   production sidecar; failure here does not block App A but does change
   architecture choices.
2. "Boundaries" section listing what poc/ does and does not do (copy from
   "Out of scope" in this spec).
3. Two `bash` blocks — one for Phase 1, one for Phase 2 — with the exact
   env vars and command to run. Phase 2 block must show the absolute paths
   verbatim from this spec.
4. Fail-mode table F1-F8 (copy from this spec).
5. Sample console summary table from a real run (filled in after first
   successful Phase 1 execution).
6. Date and SDK version banner: "validated against claude-agent-sdk 0.2.82
   on YYYY-MM-DD".

---

## Out of scope (strict YAGNI)

- App A modules (Tauri, FastAPI sidecar, UI, etc.) — boundary invariant
- Modifications to `raw-photo-mcp-server` — black-box invariant
- Prompt cache (PoC is too short to benefit)
- Streaming output to UI (console + JSON trace sufficient)
- Retry / circuit breaker / backoff (errors recorded, not papered over)
- REPL mode (Q3 decision; will add later only if Phase 2 exploration needs it)
- Multi-MCP-server concurrent connection (out of scope for v1 sidecar too)
- Echo server unit tests (driver scenarios serve as functional surface)
- CI integration (PoC runs on dev workstation)
- Token budget enforcement (Q5 decision)
- Production-grade error UX (PoC is for diagnosis, not user delivery)

**If PoC passes**, follow-up work (separate plan):
- Extract reusable client → sidecar baseline
- Add streaming
- Connect to Tauri frontend
- Configure prompt caching for system prompt + tool defs

---

## Open questions

None remaining. All design questions Q1-Q5 confirmed in brainstorming.
Implementation plan can proceed.
