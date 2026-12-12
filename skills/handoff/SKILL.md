---
name: dev-handoff
description: "Generate low-token (<= 4,000 tokens) coding-session handoff briefs (.handoff/HANDOFF.md) via a two-stage local CLI pipeline (prepare -> delta.json -> assemble) with deterministic Git/symbol probing, transcript dehydration, 3-tier rolling working memory, and scoped pitfall TTL lifecycle."
---

# Antigravity Dev Handoff Skill (`antigravity-dev-helper`)

Generate crisp, bounded (≤ 4,000 tokens) developer handoff briefs so multi-session coding tasks carry forward decisions, unresolved errors, and scoped pitfalls without bloating context or triggering 160k full-repo blind scans in the next session.

**Zero third-party dependencies** — pure Python 3 standard library. **Zero `agy` CLI or RPC dependencies.**

## When to Trigger

Trigger this skill whenever the user asks to:
- "总结当前开发对话 / 生成交接包 / 生成 HANDOFF.md"
- "给下一轮开发打包上下文 / 做开发会话交接"
- "Summarize this coding session for handoff / generate dev handoff"
- "整理本轮踩坑和进度，准备开新对话继续写"

## Core Red Lines

1. **NEVER read a raw 50k–200k `transcript_full.jsonl` directly into context.** Always run `prepare` first so Python dehydrates the transcript and produces `.handoff/pending_brief.md`.
2. **NEVER overwrite or delete sleeping `file` pitfalls or `pinned: true` entries.** Only emit incremental `pitfall_ops` (`add` / `merge` / `retire`) in `delta.json`; the Python CLI handles deterministic merging, path activation, and 4-round TTL archiving.
3. **NEVER pollute target repo `git status`.** `.handoff/` is automatically written into `<workspace>/.git/info/exclude`.
4. **NEVER auto-send to a new conversation.** Output the generated `.handoff/HANDOFF.md` link and summary so the user can review and paste it into a new session.

---

## Execution SOP (3-Step Two-Stage Pipeline)

### Step 1: Run `prepare` (Deterministic Probe + Transcript Dehydration)

- **Windows (REQUIRED)**: Directly invoke the plugin's bundled Python wrapper `../../scripts/run_python.cmd` (relative to this `SKILL.md`) — do **not** waste turns probing `PATH` or `where python`:
  ```powershell
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" prepare --workspace "<workspace_root>" [--conv-id "<uuid>"]
  ```
- **macOS / Linux**:
  ```bash
  python3 -X utf8 "<plugin_root>/cli/main.py" prepare --workspace "<workspace_root>" [--conv-id "<uuid>"]
  ```
- **Conversation ID resolution**:
  - Omit `--conv-id` to automatically use the current conversation (`ANTIGRAVITY_CONVERSATION_ID`).
  - If summarizing another local conversation whose UUID is unknown, locate it first with:
    ```powershell
    & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" search --query "<keyword>"
    ```
  - Pass `--full` if re-summarizing the same conversation from Step 0 instead of incremental steps.

`prepare` writes `<workspace>/.handoff/pending_brief.md` and `<workspace>/.handoff/pending_meta.json`, and prints compression ratio + estimated brief tokens.

---

### Step 2: Read `pending_brief.md` & Author `.handoff/delta.json`

Read **only** `<workspace>/.handoff/pending_brief.md`, then write valid UTF-8 JSON to `<workspace>/.handoff/delta.json` matching this exact schema:

```json
{
  "round_hot": "What changed this round, key technical decisions, and any unresolved errors (<= 1,000 tokens).",
  "promoted_warm": "Compressed summary of Previous Hot (<= 500 tokens); null on Round 1.",
  "merged_cold": "For Round >= 3, merge Previous Cold + Previous Warm into capped milestones (1-2 sentences/round, <= 450 tokens); empty string on R1-R2.",
  "updated_plan": {
    "completed": ["Short phase title only (no Hot duplication), e.g. Phase 0~2: Core CLI & Skill"],
    "current_task": "Exact task currently in progress or next up",
    "next_steps": ["Concrete next step 1", "Concrete next step 2"]
  },
  "pitfall_ops": {
    "add": [
      {
        "scope": "global | file",
        "files": ["relative/path/or/dir/"],
        "rule": "One sentence: what NOT to do + why / correct approach."
      }
    ],
    "merge": [
      {
        "replace_ids": ["p_02", "p_05"],
        "scope": "file",
        "files": ["relative/path.py"],
        "rule": "Merged concise rule."
      }
    ],
    "retire": [
      {
        "id": "p_03",
        "reason": "Now enforced by code/tests; no longer needs prompt memory."
      }
    ]
  },
  "focus_files": [
    { "path": "relative/path.py", "reason": "One-line entry point for next session" }
  ]
}
```

#### Strict Authoring Rules for `delta.json`

1. **Three-Tier Rolling Discipline**:
   - **Round 1 (`R1`)**: Write `round_hot`; set `promoted_warm: null`, `merged_cold: ""`.
   - **Round 2 (`R2`)**: Compress Previous Hot (R1) into `promoted_warm` (≤ 500 tok); keep `merged_cold: ""`.
   - **Round 3+ (`R3+`)**: Rewrite `Previous Cold + Previous Warm` into a bounded `merged_cold` (1–2 sentences per early round, ≤ 450 tok) so history never grows linearly.
2. **Pitfall Hygiene (Strict Anti-Bloat)**:
   - **Retire code-enforced traps immediately**: If a trap is now guarded by a helper function, schema check, or passing unit test — or was only a one-off debug typo — emit it in `pitfall_ops.retire`.
   - **Keep only implicit traps**: Retain only host-environment quirks, protocol traps, or non-obvious invariants that an AI would predictably break by intuition.
   - **Scope correctly**: Use `scope: "global"` sparingly (hard cap **4** across the whole repo; use `merge` if adding a 5th) and reserve it **only** for permanent cross-cutting red lines — never mix phase-specific implementation plans (which belong in `updated_plan.next_steps`) into a `global` pitfall. Bind file/module-specific rules to `scope: "file"` with exact workspace-relative paths or directory prefixes (`cli/`).
   - **Never touch unrelated sleeping items**: Leave unmentioned `file` pitfalls alone — `assemble` keeps them dormant at 0 tokens and auto-archives them after 4 inactive rounds (unless `pinned: true`).
3. **Plan `completed` Conciseness**: Keep each item in `updated_plan.completed` to a single short phase/milestone title (e.g. `"Phase 0~2: Core CLI engine & two-stage Skill"`). Do **not** repeat technical implementation details already captured in `round_hot`, which naturally decays across rounds.
4. **Focus Files**: List at most **4–6** high-value workspace-relative paths for the next session's narrow-read entry points.

---

### Step 3: Run `assemble` & Report

Run `assemble` to atomically roll `state.json`, archive full prior `Hot` to `.handoff/archive/round_XX.md`, apply pitfall activation/TTL archiving (`pitfalls_archive.md`), and render `.handoff/HANDOFF.md` (≤ 4,000 tokens):

```powershell
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" assemble --workspace "<workspace_root>"
```

Finally, report concisely to the user:
- Clickable link to `<workspace>/.handoff/HANDOFF.md` (and archived `round_XX.md` / `pitfalls_archive.md` if generated)
- Current round (`Round N`) and token breakdown (`total_tokens_est <= 4,000`, `trim_applied`)
- Dehydration compression ratio from `prepare`
- Pitfall summary: active injected count vs sleeping `file` count vs newly archived count
- Reminder that they can paste `.handoff/HANDOFF.md` directly into a new coding session (never auto-sent).

---

## Managing Pitfalls Directly (Optional CLI)

Users can pin/unpin/add/retire pitfalls at any time without running a full handoff:

```powershell
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" pitfall list --workspace "<workspace_root>"
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" pitfall pin --workspace "<workspace_root>" --id p_01
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" pitfall add --workspace "<workspace_root>" --scope global --pinned --rule "..."
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" render --workspace "<workspace_root>"
```
