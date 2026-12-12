# antigravity-dev-helper

Lightweight local working-memory & low-token handoff engine for multi-session coding in Antigravity 2.0.

## Architecture Principles

- **Pure Local Working Memory**: Zero cloud services, zero vector databases; human-readable `.handoff/state.json` & `.handoff/HANDOFF.md` per workspace (auto-excluded via `.git/info/exclude`).
- **Zero Main-Chat Context Pollution**: No always-on MCP tool schemas registered in the main conversation; zero `agy` CLI or Language Server RPC dependencies.
- **Two-Stage Local Pipeline (`prepare` → `delta.json` → `assemble`)**:
  1. `prepare`: Deterministic Python 3 stdlib probing (Git, tech stack, 2-level tree, changed-file symbol skeletons) + transcript dehydration (`>= 75%` compression, `<= 28k` token gate) → writes `.handoff/pending_brief.md`.
  2. Agent (via `skills/handoff/SKILL.md`): Reads only `.handoff/pending_brief.md` and outputs structured `.handoff/delta.json`.
  3. `assemble`: Validates `delta.json`, executes 3-tier rolling (`Hot` → `Warm` → `Cold`, archiving full prior `Hot` to `.handoff/archive/round_XX.md`), runs deterministic pitfall activation & 4-round TTL auto-archiving (`pitfalls_archive.md`), and renders `<= 4,000` token `.handoff/HANDOFF.md`.
- **Optional Reserved External API Switch**: Set `HANDOFF_API_URL` + `HANDOFF_API_KEY` (and optional `HANDOFF_API_MODEL`) to enable one-shot `auto` summarization against any OpenAI-compatible endpoint (e.g. DeepSeek), with automatic CLI-only fallback.

## CLI Usage (Windows)

```powershell
scripts\run_python.cmd cli\main.py prepare --workspace <path> [--conv-id <uuid>]
scripts\run_python.cmd cli\main.py assemble --workspace <path> [--delta <path>\.handoff\delta.json]
scripts\run_python.cmd cli\main.py probe --workspace <path>
scripts\run_python.cmd cli\main.py dehydrate --conv-id <uuid>
scripts\run_python.cmd cli\main.py render --workspace <path>
scripts\run_python.cmd cli\main.py pitfall list --workspace <path>
scripts\run_python.cmd cli\main.py search --query <keyword>
```

## Layout

```text
antigravity-dev-helper/
├── plugin.json
├── scripts/
│   └── run_python.cmd
├── skills/
│   └── handoff/
│       └── SKILL.md
├── cli/
│   ├── main.py
│   ├── token_utils.py
│   ├── env_probe.py
│   ├── chat_dehydrator.py
│   ├── rolling_engine.py
│   ├── pitfall_manager.py
│   ├── handoff_builder.py
│   └── prompts/
│       └── rolling_summary.txt
└── tests/
    ├── test_cli_smoke.py
    └── test_handoff_engine.py
```
