---
name: dev-handoff
description: "Generate low-token coding-session handoff briefs (.handoff/HANDOFF.md, <= 4,000 core tokens + independent <= 500 host-env tokens = <= 4,500 total) via a 2-call MCP fast path (prepare -> assemble with optional batch promote_pitfalls), deterministic Git/symbol probing, persistent cross-project Host Env & repo-local Git identity management, 3-tier rolling memory, and scoped pitfall TTL lifecycle."
---

# Antigravity Dev Handoff Skill (`antigravity-dev-helper`)

Generate bounded developer handoff briefs (**≤ 4,000** core + **≤ 500** independent Host Env = **≤ 4,500** total tokens). Pure Python 3 stdlib, zero `agy` CLI / RPC dependencies.

## When to Trigger

- **Session Handoff**: "总结当前开发对话 / 生成交接包 / 生成 HANDOFF.md / 打包上下文准备开新对话 / Summarize coding session for handoff".
- **Host Env / Git Identity**: "把本机 Python/Java/C++/Node/Git 代理记到常驻环境"、"查看/更新/删除/探测本机环境"、"这个仓库 Git 身份改成 xxx / 恢复默认".
- **Bootstrap & Global Pitfalls**: 冷启动新项目生成启动包 (`bootstrap`)，或将跨项目经验沉淀到全局避坑库 (`promote_pitfall`).

## Core Red Lines

1. **NEVER read raw `transcript_full.jsonl`.** Always run `prepare` first.
2. **NEVER overwrite/delete sleeping `file` pitfalls or `pinned: true` entries.** Only emit incremental `pitfall_ops` (`add`/`merge`/`retire`).
3. **NEVER pollute target repo `git status`.** `.handoff/` is auto-added to `.git/info/exclude`.
4. **NEVER auto-send to a new conversation.** Output the `.handoff/HANDOFF.md` link and stats for the user to review/paste.
5. **STRICT Language Fidelity.** Write all narrative fields in `delta` (and any degraded fallback brief) in the exact language of the user's conversation (Simplified Chinese for Chinese sessions; keep identifiers, paths, commands, and raw errors verbatim).

---

## Fast-Path SOP (Live Session = Exactly 2 MCP Tool Calls)

Always prefer lazy MCP tool `dev_handoff_run` on server `antigravity-dev-helper_handoff` (zero sandbox retries, zero approval popups, timeout-protected).

### Three Hard Fast-Path Guardrails (MUST OBEY)

1. **No Redundant File Reads After `prepare`**: In a live session, once `prepare` returns `inline_ready: true` (≤ 3 KB slim context), **NEVER** read `output.txt`, `pending_meta.json`, or `pending_brief.md`. Only read `pending_brief.md` when summarizing an **offline/other `conv_id`** or when the current session context was truncated by the host.
2. **Batch Global Pitfall Promotion Inside `assemble`**: If this round produced reusable cross-project pitfalls, attach them directly in `assemble`'s `promote_pitfalls` array — **NEVER** spend an extra turn calling standalone `action="promote_pitfall"`.
3. **No Post-`assemble` Re-Read**: Once `[assemble ok]` returns, report directly from its returned stats — **NEVER** call `read_file` on `.handoff/HANDOFF.md` to re-verify.

### Call 1: `prepare` (Deterministic Probe + Dehydration -> ≤ 3 KB Inline Context)

Call `call_mcp_tool` (`antigravity-dev-helper_handoff` / `dev_handoff_run`):

```json
{
  "action": "prepare",
  "workspace": "<workspace_root>",
  "conv_id": "<current_conversation_id>"
}
```

- Always pass `conv_id` explicitly from `<user_information>` (the MCP server is long-lived). Pass `"full": true` only when re-summarizing from Step 0.
- `prepare` persists full `pending_brief.md` & `pending_meta.json` on disk (offline fallback) and returns a **≤ 3 KB** inline payload containing `inline_ready: true`, previous `Cold/Warm/Hot/Plan`, active pitfalls (`id` + rule), changed/untracked file paths, and the `delta` key hint.

### Call 2: `assemble` (Persist `delta.json` + Roll State + Optional `promote_pitfalls`)

Directly construct `delta` from the live conversation + `prepare`'s inline context, and submit in a single `dev_handoff_run` call:

```json
{
  "action": "assemble",
  "workspace": "<workspace_root>",
  "conv_id": "<current_conversation_id>",
  "delta": {
    "round_hot": "Uncommitted intent, key decisions, unresolved errors, next-round blockers (<=1,000 tok).",
    "promoted_warm": "Compressed Previous Hot (<=500 tok); null on R1.",
    "merged_cold": "R3+: merge Previous Cold+Warm (1-2 sentences/round, <=450 tok); \"\" on R1-R2.",
    "updated_plan": {
      "completed": ["Short milestone title only (no Hot duplication)"],
      "current_task": "Exact task in progress or next up",
      "next_steps": ["Concrete next step 1", "Concrete next step 2"]
    },
    "pitfall_ops": {
      "add": [{"scope": "global|file", "files": ["rel/path/"], "rule": "One sentence: avoid X + correct approach."}],
      "merge": [{"replace_ids": ["p_02", "p_05"], "scope": "file", "files": ["rel/path.py"], "rule": "Merged rule."}],
      "retire": [{"id": "p_03", "reason": "Now enforced by code/tests."}]
    },
    "focus_files": [{"path": "rel/path.py", "reason": "One-line entry point (max 4-6 files)"}]
  },
  "promote_pitfalls": [
    {"id": "kebab-id", "tags": ["antigravity-mcp"], "severity": "high", "rule": "...", "why": "..."}
  ]
}
```

*(Omit `promote_pitfalls` when there are no new cross-project lessons to promote.)*

#### `delta` Authoring Rules

- **3-Tier Rolling**: `R1` -> `promoted_warm: null, merged_cold: ""`; `R2` -> compress R1 Hot into `promoted_warm`, `merged_cold: ""`; `R3+` -> cap `merged_cold` (≤ 450 tok).
- **Pitfall Hygiene**: Immediately `retire` code/test-enforced or one-off traps; keep only non-obvious implicit traps. `global` cap is **4** (permanent cross-cutting red lines only, never phase plans); bind module rules to `scope: "file"` with workspace-relative paths/prefixes. Never touch unrelated sleeping items.
- **No Duplication**: Keep `updated_plan.completed` to short milestone titles (no Hot repetition). Never duplicate Persistent Host Env facts (auto-injected in Section 1 under its own ≤ 500 tok budget).

#### Report Directly From `[assemble ok]` (Do NOT Re-Read `HANDOFF.md`)

Reply concisely with: clickable link to `<workspace>/.handoff/HANDOFF.md`, `Round N`, dual-budget stats (`core/4000 + host_env/500 = total/4500`, `trim_applied`), dehydration compression %, pitfall counts (active/sleeping/archived, plus `promoted=N` if any), and a reminder to paste into a new session.

*(CLI fallback only if MCP is unavailable: run `scripts\run_python.cmd cli\main.py prepare --workspace "<ws>"` -> write `.handoff/delta.json` -> run `assemble`.)*

---

## Other `dev_handoff_run` Actions (Natural-Language Management)

- **Persistent Host Env (`action="env_profile"`)**: `subaction` in `show | init | set | set-git-identity | remove | enable | disable | pin | unpin`. Default `scope="always"`; use `scope="stack:java"` / `stack:cpp` / `stack:node` / `stack:rust` for stack-scoped toolchains. Pass `"render": true` to refresh `HANDOFF.md`. Never store raw secrets.
- **Repo-Local Git Identity (`action="git_identity"`)**: Precedence **Repo Local (`.git/config`) > Profile Default (`env_profile.json`) > Git Global**. `subaction` in `show | set | reset` with `workspace`, `name`, `email`, `"render": true`.
- **New-Project Bootstrap & Global Pitfalls (`PLUGIN_DATA/pitfalls.json`)**:
  - `{"action": "bootstrap", "workspace": "<ws>", "tags": ["antigravity-mcp", "python-stdlib"], "write_file": true}` (≤ 12 KB pack; auto-excluded in `.git/info/exclude`).
  - Standalone `{"action": "promote_pitfall", "id": "...", "tags": [...], "rule": "...", "why": "...", "severity": "high"}` (outside handoff; during handoff use `assemble.promote_pitfalls`) and `{"action": "list_pitfalls", "tags": [...]}`.
- **Conversation Search**: `{"action": "search", "query": "<keyword>"}`.

---

## Degraded Fallback (Deleted Workspace & Both MCP/CLI Unavailable)

First try `dev_handoff_run` with the real target `workspace` and `conv_id` (MCP runs outside the chat's deleted cwd). Only if both MCP and `run_command` fail: read `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` (if accessible) and output a bounded (≤ 4,500 tok) manual brief in the user's conversation language following the 5 standard sections (`0. 会话执行纪律`, `1. 环境与目标工作区说明`, `2. 滚动工作记忆`, `3. 当前激活避坑段`, `4. 当前 Plan、下一步与焦点文件`).
