---
name: dev-handoff
description: "Generate low-token coding-session handoff briefs (.handoff/HANDOFF.md, <= 4,000 core tokens + independent <= 500 host-env tokens = <= 4,500 total) via a two-stage local CLI pipeline (prepare -> delta.json -> assemble) with deterministic Git/symbol probing, persistent cross-project Host Env profile & repo-local Git identity management via natural language, transcript dehydration, 3-tier rolling working memory, and scoped pitfall TTL lifecycle."
---

# Antigravity Dev Handoff Skill (`antigravity-dev-helper`)

Generate crisp, bounded developer handoff briefs (**≤ 4,000** core tokens + **≤ 500** independent persistent Host Env tokens = **≤ 4,500** total) so multi-session coding tasks carry forward decisions, unresolved errors, scoped pitfalls, and machine-level toolchains (Python/Git/Java/C++/Node/Proxy) without bloating context or triggering 160k full-repo blind scans in the next session.

**Zero third-party dependencies** — pure Python 3 standard library. **Zero `agy` CLI or RPC dependencies.**

## When to Trigger

Trigger this skill whenever the user asks to:
- "总结当前开发对话 / 生成交接包 / 生成 HANDOFF.md"
- "给下一轮开发打包上下文 / 做开发会话交接"
- "Summarize this coding session for handoff / generate dev handoff"
- "整理本轮踩坑和进度，准备开新对话继续写"
- **Natural-language Host Env management**:
  - "把本机 Python / Java / C++ / Node / Git 代理记到常驻环境 / 加进本机环境"
  - "查看 / 更新 / 删除 / 禁用本机常驻环境"
  - "自动探测并初始化本机环境档案"
- **Natural-language Git Identity management**:
  - "这个仓库/项目的 Git 提交身份改成 xxx <xxx@corp.com>"
  - "把当前项目的 Git 身份恢复成本机默认 / 查看当前生效的 Git 身份"
  - "把本机默认 Git 提交身份改成 xxx <xxx@example.com>"
- **New-Project Bootstrap & Cross-Project Pitfall Promotion**:
  - Starting a brand-new project or cold-booting a repo (`bootstrap` with scene `tags`)
  - Promoting a reusable lesson from debugging or handoff into the global pitfalls library (`promote_pitfall`)

## Core Red Lines

1. **NEVER read a raw 50k–200k `transcript_full.jsonl` directly into context.** Always run `prepare` first so Python dehydrates the transcript and produces `.handoff/pending_brief.md`.
2. **NEVER overwrite or delete sleeping `file` pitfalls or `pinned: true` entries.** Only emit incremental `pitfall_ops` (`add` / `merge` / `retire`) in `delta.json`; the Python CLI handles deterministic merging, path activation, and 4-round TTL archiving.
3. **NEVER pollute target repo `git status`.** `.handoff/` is automatically written into `<workspace>/.git/info/exclude`.
4. **NEVER auto-send to a new conversation.** Output the generated `.handoff/HANDOFF.md` link and summary so the user can review and paste it into a new session.
5. **ALWAYS match the user's conversation language (STRICT).** Every narrative field in `delta.json` — as well as any degraded manual fallback brief — MUST be written in the exact same language as the user's conversation (for Chinese sessions, use Simplified Chinese headings and prose; NEVER drift into English). Keep code identifiers, file paths, CLI/Git commands, and raw error messages verbatim.

---

## Execution SOP (Preferred Fast Path: MCP `dev_handoff_run`, 2–3 Turns)

**ALWAYS prefer the lazy MCP tool `dev_handoff_run` on server `antigravity-dev-helper_handoff`** whenever available — it runs in the plugin's long-lived real Python 3 process with **zero terminal sandbox retries, zero approval popups, hard subprocess timeout protection, and works even if the chat's bound workspace was deleted**. Fall back to the CLI commands below only if the MCP server is unavailable.

### Step 1: Run `prepare` (Deterministic Probe + Transcript Dehydration)

Call `call_mcp_tool` with:
- `ServerName`: `"antigravity-dev-helper_handoff"`
- `ToolName`: `"dev_handoff_run"`
- `Arguments`:
  ```json
  {
    "action": "prepare",
    "workspace": "<workspace_root>",
    "conv_id": "<current_conversation_id>"
  }
  ```
- **Conversation ID rule (IMPORTANT)**: Because the MCP server is a long-lived process, **always pass `conv_id`** explicitly using the current `Conversation ID` from `<user_information>` (or omit only if passing an explicit `transcript` path). To find another local conversation's UUID, call `dev_handoff_run` with `{"action": "search", "query": "<keyword>"}`. Pass `"full": true` to re-summarize from Step 0 instead of incremental steps.
- **Inline return vs threshold fallback**:
  - `prepare` always writes `<workspace>/.handoff/pending_brief.md` and `pending_meta.json` on disk.
  - When the brief is within the inline threshold (`<= 40,000` chars and `<= 14,000` tokens), `dev_handoff_run` returns `brief_inlined: true` with the full brief directly in the tool result — **skip `read_file(pending_brief.md)` and jump straight to Step 2/3!**
  - When `brief_inlined: false`, read `<workspace>/.handoff/pending_brief.md` via `read_file` in slices before assembling.

<details>
<summary>Fallback CLI (only if MCP <code>dev_handoff_run</code> is unavailable)</summary>

- **Windows**:
  ```powershell
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" prepare --workspace "<workspace_root>" [--conv-id "<uuid>"]
  ```
- **macOS / Linux**:
  ```bash
  python3 -X utf8 "<plugin_root>/cli/main.py" prepare --workspace "<workspace_root>" [--conv-id "<uuid>"]
  ```
</details>

---

### Step 2: Author Structured `delta` Object (Persisted to `.handoff/delta.json`)

Based **only** on the dehydrated `pending_brief.md` (either inlined from Step 1 or read via `read_file`), prepare a valid JSON object matching this exact schema:

```json
{
  "round_hot": "Uncommitted change intent, key technical decisions, unresolved errors, and next-round blockers (<= 1,000 tokens; avoid re-listing already-verified minutiae).",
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
3. **Hot Focus & Plan `completed` Deduplication**: Focus `round_hot` on uncommitted change intent, key architectural decisions, and next-round blockers rather than enumerating already-verified routine details. Keep each item in `updated_plan.completed` to a single short phase/milestone title (e.g. `"Phase 0~2: Core CLI engine & two-stage Skill"`) so Section 2 (`Hot`/`Warm`/`Cold`) and Section 4 (`completed`) never repeat the same narrative.
4. **Focus Files**: List at most **4–6** high-value workspace-relative paths for the next session's targeted entry points.
5. **Language Fidelity**: Write all prose fields (`round_hot`, `promoted_warm`, `merged_cold`, `updated_plan`, `pitfall_ops`, `focus_files.reason`) in the user's conversation language (Simplified Chinese for Chinese conversations; do not translate into English). Keep code identifiers, file paths, CLI commands, and original error messages verbatim.
6. **Do NOT Duplicate Persistent Host Env**: Machine-level facts already shown under `Persistent Host Env` in `pending_brief.md` (Python interpreter path, Git proxy/GCM, default/local Git identity, Java/C++ toolchains) are automatically injected into Section 1 under an independent `<= 500` token budget — do **not** repeat them in `round_hot` or `pitfall_ops`.

---

### Step 3: Run `assemble` (Auto-Persists `delta.json` First) & Report

Pass the structured `delta` object directly to `dev_handoff_run` — it **atomically writes `<workspace>/.handoff/delta.json` on disk first** (for auditability/retry), then rolls `state.json`, archives full prior `Hot` to `.handoff/archive/round_XX.md`, runs pitfall activation/TTL archiving (`pitfalls_archive.md`), and renders `.handoff/HANDOFF.md` (`<= 4,000` core + `<= 500` host env):

- `ServerName`: `"antigravity-dev-helper_handoff"`
- `ToolName`: `"dev_handoff_run"`
- `Arguments`:
  ```json
  {
    "action": "assemble",
    "workspace": "<workspace_root>",
    "conv_id": "<current_conversation_id>",
    "delta": { "...": "schema from Step 2" }
  }
  ```

*(Fallback CLI only if MCP is unavailable: write `<workspace>/.handoff/delta.json` via `write_file`, then run `& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" assemble --workspace "<workspace_root>"`.)*

Finally, report concisely to the user:
- Clickable link to `<workspace>/.handoff/HANDOFF.md` (and archived `round_XX.md` / `pitfalls_archive.md` if generated)
- Current round (`Round N`) and dual-budget breakdown (`core_tokens_est <= 4,000`, `host_env_tokens_est <= 500`, `total_tokens_est <= 4,500`, `trim_applied`)
- Dehydration compression ratio from `prepare`
- Pitfall summary: active injected count vs sleeping `file` count vs newly archived count
- Reminder that they can paste `.handoff/HANDOFF.md` directly into a new coding session (never auto-sent).

---

## Natural-Language Persistent Host Env & Git Identity Management

User-level cross-project environment facts live in `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` (never inside any target repo) and are injected into Section 1 with an **independent `<= 500` token budget** (isolated from the `<= 4,000` core handoff cap, never trimmed by rolling compression).

### 1. Managing Persistent Host Environment via Natural Language (`env-profile`)

When the user states available local toolchains, interpreters, proxies, compilers, or SDKs (e.g. Python, Git push proxy/GCM, Java JDK/Maven, C++ MSVC/CMake/vcpkg, Node/pnpm, Docker):

- **Scope selection**:
  - Default `--scope always` (injected in every workspace — best for Python, Git proxy/GCM, general terminal quirks, or whenever the user does not restrict to a language).
  - Use `--scope stack:java`, `--scope stack:cpp`, `--scope stack:node`, `--scope stack:rust`, etc. when the user explicitly scopes an environment to a specific language/toolchain (0 tokens when working in unrelated repos; auto-activated when matching project markers like `pom.xml` / `CMakeLists.txt` are detected).
- **Preferred MCP call** (`antigravity-dev-helper_handoff` / `dev_handoff_run`, zero sandbox retries):
  - Show: `{"action": "env_profile", "subaction": "show", "workspace": "<workspace_root>"}`
  - Auto-detect init: `{"action": "env_profile", "subaction": "init", "workspace": "<workspace_root>"}`
  - Add/update entry: `{"action": "env_profile", "subaction": "set", "category": "Java", "value": "JDK 21 @ D:\\jdk-21", "scope": "stack:java", "workspace": "<workspace_root>", "render": true}`
  - Set default Git identity: `{"action": "env_profile", "subaction": "set-git-identity", "name": "mrda233", "email": "2696615958@qq.com", "workspace": "<workspace_root>", "render": true}`
  - Remove / disable: `{"action": "env_profile", "subaction": "remove", "id": "env_java", "workspace": "<workspace_root>", "render": true}`
- **Fallback CLI commands** (if MCP unavailable; add `--render` when `.handoff/state.json` exists):
  ```powershell
  # Inspect current profile + resolved active preview & 500-token usage
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" env-profile show --workspace "<workspace_root>"

  # Auto-detect live Python / Git proxy / GCM / default Git identity and initialize profile
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" env-profile init --workspace "<workspace_root>"

  # Add or update any host environment entry (upsert by --id or slug of --category)
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" env-profile set --category "Java" --value "JDK 21 @ D:\jdk-21；Maven 镜像 https://maven.aliyun.com" --scope "stack:java" --workspace "<workspace_root>" --render

  # Set/update user-level default Git commit identity (used when a repo has no local override)
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" env-profile set-git-identity --name "mrda233" --email "2696615958@qq.com" --workspace "<workspace_root>" --render

  # Remove / enable / disable / pin / unpin an entry
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" env-profile remove --id env_java --workspace "<workspace_root>" --render
  & "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" env-profile disable --id env_java
  ```
- **Security**: Never store raw passwords, API keys, or tokens in `env_profile.json` (URL credentials are auto-redacted).

### 2. Managing Repo-Local Git Identity Override via Natural Language (`git-identity`)

Git commit identity follows strict precedence:
1. **Repo-local `.git/config`** (`git config --local`) — **ALWAYS wins** when set on a workspace.
2. **User profile default** (`env_profile.json` → `git_identity_default`).
3. **Git global config** (`~/.gitconfig`).

When the user asks to view, override, or reset the current repository's Git commit identity in natural language:
- **Preferred MCP call** (`antigravity-dev-helper_handoff` / `dev_handoff_run`):
  - Show: `{"action": "git_identity", "subaction": "show", "workspace": "<workspace_root>"}`
  - Set repo-local override: `{"action": "git_identity", "subaction": "set", "workspace": "<workspace_root>", "name": "Work Name", "email": "dev@corp.com", "render": true}`
  - Reset to profile default: `{"action": "git_identity", "subaction": "reset", "workspace": "<workspace_root>", "render": true}`
- **Fallback CLI**:
```powershell
# Inspect effective identity & precedence source (repo_local vs profile_default vs git_global)
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" git-identity show --workspace "<workspace_root>"

# Set a project-specific Git identity override (writes git config --local + refreshes HANDOFF.md)
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" git-identity set --workspace "<workspace_root>" --name "Work Name" --email "dev@corp.com" --render

# Reset project override so this repo falls back to env_profile.json default
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" git-identity reset --workspace "<workspace_root>" --render
```

---

## Degraded Fallback (When Bound Workspace Is Deleted / MCP & `run_command` Both Unavailable)

First, **try `dev_handoff_run`** passing the real target `workspace` and current `conv_id` — because the MCP server runs independently of the chat's deleted cwd, it usually succeeds with zero fallback needed!

Only if **both** MCP `dev_handoff_run` and `run_command` are unavailable:

1. **Do NOT drift into English** or invent an ad-hoc layout. Strictly keep the **user's conversation language** (for Chinese sessions, use Simplified Chinese headings and descriptions; keep paths, Git commands, branch/commit refs, and raw errors verbatim).
2. **Preserve Persistent Host Env**: Read `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` via `read_file` (if accessible) and include the active persistent environment entries (Python, Git proxy/identity, relevant toolchains) inside Section 1 so the next session never loses host environment setup.
3. Output a bounded (≤ 4,500 tokens: ≤ 4,000 core + ≤ 500 host env) manual handoff brief matching the standard 5-section structure (for Chinese sessions, use):
   - `## 0. 会话执行纪律（防盲扫 + 反盲猜，必读）`
   - `## 1. 环境与目标工作区说明`（明确标注原绑定工作区已删除、本次为手动降级生成，附上本机常驻环境与新会话需实时核验的 Git/目录项）
   - `## 2. 滚动工作记忆（Hot）`
   - `## 3. 当前激活避坑段（高优先级约束）`
   - `## 4. 当前 Plan、下一步与焦点文件`
4. Present the brief (or save it if a writable target path is available) so the user can paste it into a new session bound to the real target workspace.

---

## New-Project Bootstrap & Cross-Project Pitfall Promotion (`pitfalls.json`)

Cross-project pitfalls live in `PLUGIN_DATA/pitfalls.json` (shared across projects via `env_profile.get_data_dir()`, orthogonal to per-project `.handoff/state.json` TTL pitfalls):

- **Cold-start a new project (`bootstrap`)**: When starting a new repository or cold-booting a project, call `dev_handoff_run` with `{"action": "bootstrap", "workspace": "<workspace_root>", "tags": ["antigravity-mcp", "python-stdlib"]}` (omit `workspace` to probe host OS/Python only; pass `"write_file": true` to also write `<workspace>/.antigravity/bootstrap.md` and exclude it in `.git/info/exclude`). Output is capped at `<= 12 KB`.
- **Promote reusable lessons (`promote_pitfall`)**: After fixing a non-obvious bug or during Handoff when a lesson applies across future projects, call `dev_handoff_run` with `{"action": "promote_pitfall", "id": "kebab-case-id", "tags": ["python-stdlib"], "severity": "high", "rule": "...", "why": "...", "source_project": "<repo_name>"}` (upserts by `id`; query existing entries anytime via `{"action": "list_pitfalls"}`).

---

## Managing Pitfalls Directly (Optional CLI)

Users can pin/unpin/add/retire pitfalls at any time without running a full handoff:

```powershell
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" pitfall list --workspace "<workspace_root>"
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" pitfall pin --workspace "<workspace_root>" --id p_01
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" pitfall add --workspace "<workspace_root>" --scope global --pinned --rule "..."
& "<plugin_root>\scripts\run_python.cmd" "<plugin_root>\cli\main.py" render --workspace "<workspace_root>"
```
