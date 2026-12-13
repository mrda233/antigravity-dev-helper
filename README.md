# antigravity-dev-helper (Dev 助手)

Lightweight local working-memory & low-token handoff engine for multi-session coding in **Antigravity 2.0**, paired with a native MCP App (**Dev 助手**) interactive card gallery and workbench.

## Architecture Principles

- **Pure Local Working Memory**: Zero cloud services, zero vector databases. All state lives in human-readable `.handoff/state.json`, `.handoff/HANDOFF.md`, and `.handoff/archive/` inside each workspace, automatically hidden from Git via `.git/info/exclude` (zero `.gitignore` pollution).
- **Zero Main-Chat Context Pollution**:
  - Zero `agy` CLI or Language Server RPC dependencies.
  - The MCP server exposes **only 1 entry tool** (`open_dev_handoff`) to the main conversation; all 13 panel CRUD/dashboard/host-env tools (`list_packs`, `get_dashboard`, `set_workspace`, `save_handoff`, `rerender_handoff`, `mutate_pitfall`, `copy_handoff`, `read_archive`, `reset_handoff`, `open_handoff_folder`, `get_host_env`, `mutate_host_env`, `mutate_repo_git_identity`) strictly declare `visibility: ["app"]`.
  - Loading a handoff pack into a new session never auto-sends or relies on fragile DOM injection (uses official `updateModelContext()` + clipboard fallback).
- **Two-Stage Local Pipeline (`prepare` → `delta.json` → `assemble`)**:
  1. `prepare`: Deterministic Python 3 stdlib probing (Git branch/HEAD/recent commits/expanded dirty status/diff stat, tech stack & commands, 2-level tree, changed-file AST/regex symbol skeletons) + transcript dehydration (`>= 75%` compression, `<= 28k` token gate, preserving user intent & last unresolved error) → writes `.handoff/pending_brief.md`.
  2. Agent (via `skills/handoff/SKILL.md`): Reads only `.handoff/pending_brief.md` and authors structured `.handoff/delta.json`.
  3. `assemble`: Validates `delta.json`, executes 3-tier rolling memory (`Hot` → `Warm` → `Cold`, archiving full prior `Hot` to `.handoff/archive/round_XX.md`), runs deterministic pitfall activation & 4-round TTL auto-archiving (`pitfalls_archive.md`), and renders `<= 4,000` token `.handoff/HANDOFF.md`.
- **Dual-Budget Isolation (`<= 4,000` Core + `<= 500` Host Env = `<= 4,500` Total)**:
  - Core project sections (`Section 0~4` without Host Env) enforce a strict `<= 4,000` token ceiling via deterministic progressive trimming (`2L tree` → `symbol skeletons` → `compact Git/Plan` → `Cold` → `Warm` → `Hot tail` only as last resort), **never** trimming Section 0 anti-blind-scan guardrails or Section 3 active pitfalls.
  - Persistent cross-project Host Env (`~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` + live auto-detection for Python, Git proxy/GCM, Java, C++, etc.) gets an **independent `<= 500` token budget** inside Section 1 — completely immune to rolling compression and never stealing tokens from project memory.
  - Git commit identity follows strict precedence: **Repo Local (`.git/config`) > Profile Default (`env_profile.json`) > Git Global**. Both Host Env entries and Repo-Local Git identity can be managed via CLI or natural language.
- **Scoped Pitfall Lifecycle**:
  - `global` pitfalls (hard cap: 4, one-in-one-out, pinned items protected) stay active across rounds.
  - `file` pitfalls activate deterministically only when matching `changed_files ∪ focus_files` (0 token while sleeping), refresh `last_active_round` on wakeup, and auto-archive to `.handoff/archive/pitfalls_archive.md` after 4 inactive rounds unless pinned.
- **Optional Reserved External API Switch**: Set `HANDOFF_API_URL` + `HANDOFF_API_KEY` (and optional `HANDOFF_API_MODEL`) to enable one-shot `auto` summarization against any OpenAI-compatible endpoint (e.g. DeepSeek), with automatic CLI-only fallback.

## Native MCP App: Dev 助手 (v0.2.0)

Registered via `mcp_config.json` with dual UI entry points (`aux_pane` side pane + `global` sidebar):

- **Step 1 — Card Gallery Home**: Auto-discovers workspaces from recent history, `~/.gemini/config/projects/*.json`, and plugin folders containing `.handoff/`. Each card displays the real Antigravity conversation title (decoded via `agyhub_summaries_proto.pb`), Round / Git branch badges, a Token budget gauge with an 80% warning tick, and one-click copy. Includes a **「本机环境」** modal button in both Gallery and Detail views.
- **Persistent Host Env Modal (「本机环境」)**: Visual editor for `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` with a live `<= 500` token budget bar, one-click auto-detect, default vs. repo-local Git identity override (`Repo Local > Profile Default > Git Global`), multi-language entry CRUD (`always` or `stack:java` / `stack:cpp` / etc.), and live Section 1 Markdown preview.
- **Step 2 — Detail Workbench**:
  - **Handoff Editor**: Markdown preview & inline edit (`Ctrl+S` to save), one-click **Re-render from `state.json`**, and **Mount / Copy** for new-session continuation.
  - **Pitfall Manager**: Distinguishes Active vs. Sleeping pitfalls with remaining TTL, plus one-click Pin/Unpin, Add, and Archive.
  - **Archive & Maintenance**: Read-only viewer for `round_XX.md` and `pitfalls_archive.md`, open `.handoff/` folder, and safe backup-before-reset.
  - **Navigation**: `Esc` or in-page back buttons return to the card gallery; `--host-top-inset` reserves top safe area in global view.

## Workflow Usage

### 1. Generate / Roll a Handoff Pack (Skill)
In an active coding conversation, invoke the `dev-handoff` skill (or ask the agent to generate a dev handoff). The agent runs `prepare`, distills `.handoff/pending_brief.md` into `.handoff/delta.json`, and runs `assemble` to produce `.handoff/HANDOFF.md` (`<= 4,000` tokens).

### 2. Continue in a Fresh Session
Open **Dev 助手** from the sidebar / side pane, copy (or mount) the target workspace's `HANDOFF.md`, and paste it into the new conversation. Section 0 instructs the new agent to align in 3–5 lines first and perform narrow line-sliced reads only, avoiding full-repo blind scans.

### 3. CLI Reference (Windows)

Always invoke via `scripts\run_python.cmd` on Windows (automatically resolves a real Python 3 interpreter, skips the Microsoft Store `WindowsApps` stub, enables `-X utf8`, and propagates non-zero exit codes):

```powershell
# Two-stage primary pipeline
scripts\run_python.cmd cli\main.py prepare --workspace <path> [--conv-id <uuid>] [--transcript <jsonl>]
scripts\run_python.cmd cli\main.py assemble --workspace <path> [--delta <path>\.handoff\delta.json]

# Deterministic probing & transcript dehydration
scripts\run_python.cmd cli\main.py probe --workspace <path>
scripts\run_python.cmd cli\main.py dehydrate --conv-id <uuid> [--max-tokens 28000]

# Re-render HANDOFF.md from existing state.json + live probe
scripts\run_python.cmd cli\main.py render --workspace <path> [--max-tokens 4000]

# Pitfall management (list | pin | unpin | add | retire)
scripts\run_python.cmd cli\main.py pitfall list --workspace <path>
scripts\run_python.cmd cli\main.py pitfall pin --workspace <path> --id p_01

# Persistent cross-project Host Env profile (independent <= 500 token budget)
scripts\run_python.cmd cli\main.py env-profile show --workspace <path>
scripts\run_python.cmd cli\main.py env-profile init --workspace <path>
scripts\run_python.cmd cli\main.py env-profile set --category "Java" --value "JDK 21 @ D:\jdk-21" --scope "stack:java" --render
scripts\run_python.cmd cli\main.py env-profile set-git-identity --name "User" --email "user@example.com" --render

# Repo-local Git commit identity override (takes precedence over profile default)
scripts\run_python.cmd cli\main.py git-identity show --workspace <path>
scripts\run_python.cmd cli\main.py git-identity set --workspace <path> --name "Work" --email "dev@corp.com" --render
scripts\run_python.cmd cli\main.py git-identity reset --workspace <path> --render

# Search local Antigravity conversations by title
scripts\run_python.cmd cli\main.py search --query <keyword>
```

## Edge-Case Resilience

Verified by isolated unit & stress tests (`tests/test_handoff_engine.py`, `tests/test_mcp_server.py`, `tests/test_cli_smoke.py`):

- **Non-Git & Empty Workspaces**: Cleanly skips Git operations without creating `.git/`, renders explicit non-Git and `(empty workspace)` markers, and supports full R1→R5 rolling & MCP dashboard rendering.
- **Corrupted JSON / JSONL Recovery**: Malformed or type-corrupted `state.json`, `pending_meta.json`, `prefs.json`, and broken/non-object JSONL transcript lines degrade safely; invalid `delta.json` returns structured JSON error output with exit code `1`.
- **Extreme Budget Stress**: Oversized Git status/diff/plan payloads and >300 KB single-turn transcripts are deterministically bounded within `max_tokens` while preserving Section 0 guardrails, active pitfalls, and unresolved error tracebacks.

## Running Tests

```powershell
scripts\run_python.cmd -m unittest discover -s tests -v
```

## Layout

```text
antigravity-dev-helper/
├── plugin.json                 # Plugin manifest ("Dev 助手", v0.2.0)
├── mcp_config.json             # Local stdio MCP App server registration
├── assets/
│   └── logo.svg                # Blue-cyan gradient terminal icon
├── scripts/
│   ├── run_python.cmd          # Windows real-Python3 wrapper (UTF-8 + exit code)
│   └── mcp_server.py           # Pure-stdlib JSON-RPC 2.0 MCP App backend
├── skills/
│   └── handoff/
│       └── SKILL.md            # Two-stage dev-handoff Skill protocol
├── cli/
│   ├── main.py                 # CLI entrypoint (prepare/assemble/probe/dehydrate/render/pitfall/env-profile/git-identity/search/auto)
│   ├── token_utils.py          # Token estimator, atomic I/O, .git/info/exclude guard
│   ├── env_probe.py            # Git, stack (Python/Node/Go/Rust/Java/C++), 2L tree, symbol probe
│   ├── env_profile.py          # User-level persistent Host Env profile & Git identity precedence engine
│   ├── chat_dehydrator.py      # Transcript reader, protobuf title decoder & dehydrator
│   ├── rolling_engine.py       # 3-tier Hot/Warm/Cold rolling state machine
│   ├── pitfall_manager.py      # Global/file pitfall activation, cap & 4-round TTL
│   ├── handoff_builder.py      # Section 0~4 renderer & dual-budget (4,000 core + 500 host env) gate
│   └── prompts/
│       └── rolling_summary.txt # Structured delta.json prompt contract
├── ui/
│   ├── handoff_app.html        # Self-contained bundled MCP App UI (ext-apps)
│   └── src/
│       ├── template.html       # UI HTML/CSS source
│       └── app.js              # Card gallery & detail workbench source
└── tests/
    ├── test_cli_smoke.py       # Module/CLI smoke checks
    ├── test_handoff_engine.py  # Phase 1, 2 & 4 rolling/pitfall/budget/edge-case stress tests
    └── test_mcp_server.py      # MCP protocol, visibility redline & stdio subprocess tests
```
