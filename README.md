[简体中文](#简体中文) | [English](#english)

# 简体中文

## antigravity-dev-helper（Dev 助手）

[![Python](https://img.shields.io/badge/Python-3.x-blue.svg)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-brightgreen.svg)](#安装与使用)
[![Antigravity](https://img.shields.io/badge/Antigravity-2.0%20MCP%20App-06b6d4.svg)](#原生-mcp-appdev-助手-v030)

专为 **Google Antigravity 2.0** 打造的轻量级本地多轮开发工作记忆与低 Token 交接包引擎，内置原生 MCP App（**Dev 助手**）卡片库与交互工作台。纯 Python 3 标准库实现、零第三方依赖，帮助你把动辄 50k–200k Token 的长开发对话稳定压缩为结构化 `.handoff/HANDOFF.md`，让新会话**不盲扫全仓、不丢失关键决策与本机环境、不重复踩坑**。

### 核心架构原则

- **纯本地工作记忆（零云端 / 零向量库）**：
  - 项目状态统一保存在目标工作区内的 `.handoff/state.json`、`.handoff/HANDOFF.md` 与 `.handoff/archive/`，自动写入 `.git/info/exclude` 隐藏，**绝不污染目标仓库的 `git status` 或 `.gitignore`**。
- **零主对话上下文污染**：
  - 彻底脱离 `agy` CLI 与 Language Server RPC 依赖。
  - MCP Server 向主对话**仅暴露 2 个懒加载工具**：`open_dev_handoff`（面板入口）与 `dev_handoff_run`（免沙箱/免审批快速通道，支持 `prepare`/`assemble`/`env_profile`/`git_identity`/`bootstrap`/`promote_pitfall`/`list_pitfalls`，其中 `prepare` 在 `≤ 40k` 字符 / `≤ 14k` Token 内直接内联返回脱水 brief、`assemble` 先原子落盘 `delta.json` 留痕并带子进程超时保护）；其余 18 个面板内部 CRUD / 看板 / 本机环境 / 新项目启动包与全局踩坑库工具（`list_packs`、`get_dashboard`、`set_workspace`、`save_handoff`、`rerender_handoff`、`mutate_pitfall`、`copy_handoff`、`read_archive`、`reset_handoff`、`open_handoff_folder`、`get_host_env`、`mutate_host_env`、`mutate_repo_git_identity`、`app_bootstrap_preview`、`app_bootstrap_write`、`app_pitfalls_list`、`app_pitfalls_upsert`、`app_pitfalls_delete`）全部严格声明 `visibility: ["app"]`。
  - 载入交接包仅使用官方 `updateModelContext()` 挂载或写入系统剪贴板，**严禁自动发送消息或脆弱 DOM 注入**。
- **两段式本地流水线（`prepare` → `delta.json` → `assemble`）**：
  1. **`prepare`**：纯 Python 确定性探测（Git 分支/HEAD/近期提交/展开的脏文件状态/diff stat、技术栈与常用命令、2 层过滤目录树、近期变更文件 AST/正则符号骨架）+ 对话日志脱水（`≥ 75%` 压缩率、`≤ 28k` Token 门控，保留用户意图与末尾未解决报错）→ 生成 `.handoff/pending_brief.md`。
  2. **Agent 提炼（通过 `skills/handoff/SKILL.md`）**：仅读取精简后的 `.handoff/pending_brief.md`，严格保持与用户对话一致的语言（中文对话全程输出简体中文），生成结构化 `.handoff/delta.json`。
  3. **`assemble`**：校验 `delta.json`，执行三层滚动记忆（`Hot` → `Warm` → `Cold`，自动归档完整上轮 `Hot` 至 `.handoff/archive/round_XX.md`）、避坑规则按路径激活与 4 轮 TTL 自动归档（`pitfalls_archive.md`），最终渲染 `.handoff/HANDOFF.md`。
- **双轨独立预算隔离（核心 `≤ 4,000` + 本机环境 `≤ 500` = 总计 `≤ 4,500` Token）**：
  - **核心项目交接（`Section 0~4`）严格封顶 `≤ 4,000` Token**：超限时按确定性顺序渐进裁剪（`2 层目录树` → `符号骨架` → `精简 Git/Plan` → `Cold` → `Warm` → 万不得已才裁剪 `Hot` 尾部），**永不裁切** `Section 0` 会话执行纪律（防盲扫 + 反盲猜）与 `Section 3` 当前激活避坑段。
  - **跨项目本机常驻环境独立 `≤ 500` Token 槽位**：持久化在插件用户数据目录 `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json`（绝不进任何业务仓库），支持实时自动探测与手动固化 Python、Git 代理/GCM、Java（JDK/Maven/Gradle）、C++（MSVC/CMake/vcpkg）、Node、Rust、Docker 等环境；支持 `scope: "always"`（全项目常驻）与 `scope: "stack:java"` / `"stack:cpp"`（按技术栈自动唤醒，无关仓库占 0 Token），**彻底免疫滚动压缩，绝不挤占核心 4,000 Token 预算**。
  - **Git 提交身份严格优先级**：**当前仓库局部 `.git/config` > `env_profile.json` 本机默认 > Git 全局配置**。本机环境条目与仓库局部 Git 身份均支持**自然语言指令、CLI 与可视化面板**三种管理方式。
- **新项目启动包（Bootstrap）与跨项目全局踩坑库（Pitfalls Store）**：
  - 在 `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/pitfalls.json` 维护跨项目复用的通用避坑经验（首次初始化自动写入高频种子条目，损坏时自动备份自愈），按 `severity` 与场景/技术栈 `tags` 精准过滤。
  - 一键生成 `≤ 12 KB` 的 **新项目启动包**（本机环境指纹 + 精选跨项目避坑 + 可选一句项目简介），支持直接复制粘贴进全新项目的首轮对话，或原子写入 `<workspace>/.antigravity/bootstrap.md` 并自动写入 `.git/info/exclude` 隐藏。
- **作用域避坑生命周期（防膨胀）**：
  - `global` 避坑（硬上限 4 条，仅存跨模块永久红线，Pin 条目受保护）跨轮常驻。
  - `file` 避坑仅在相对路径/目录前缀命中 `changed_files ∪ focus_files` 时确定性唤醒（休眠期占 0 Token），唤醒刷新 `last_active_round`，连续 4 轮未激活且未 Pin 时自动归档至 `.handoff/archive/pitfalls_archive.md`。
- **工作区被删降级兜底 & 可选外部 API 开关**：
  - 当旧对话绑定的工作区已被删除导致命令行受阻时，`SKILL.md` 指导 Agent 读取 `env_profile.json` 并按标准中文 5 段式手动生成降级交接包。
  - 预留可选环境变量 `HANDOFF_API_URL` + `HANDOFF_API_KEY`（及 `HANDOFF_API_MODEL`），可用于 `auto` 一步式调用任意 OpenAI 兼容接口，未配置或失败时自动回退纯本地快照。

---

### 原生 MCP App：Dev 助手 (v0.3.0)

通过 `mcp_config.json` 注册为双入口原生面板（`aux_pane` 侧边栏 + `global` 全局导航栏）：

- **Step 1 — 卡片库主页**：自动发现最近访问工作区、`~/.gemini/config/projects/*.json` 与包含 `.handoff/` 的插件目录；卡片展示真实 Antigravity 对话标题（解析自 `agyhub_summaries_proto.pb`）、Round / Git 分支徽章、带 80% 警戒线的 Token 预算条与一键复制；顶部提供 **「本机环境」** 与 **「全局踩坑库」** 快捷入口，并内置置顶的 **「新项目启动包」** 卡片。
- **「新项目启动包」卡片 & 「全局踩坑库管理」弹窗**：
  - **新项目启动包**：按场景/技术栈标签（如 `antigravity-mcp`、`mcp-app-ui`、`python-stdlib`）实时筛选，生成 `≤ 12 KB` 启动包预览，支持一键复制或写入目标工作区 `.antigravity/bootstrap.md`（自动隐藏于 `.git/info/exclude`）。
  - **全局踩坑库管理**：可视化浏览、按标签筛选、新增、编辑与删除 `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/pitfalls.json` 中的跨项目避坑规则。
- **「本机环境」可视化编辑弹窗**：
  - 顶部实时展示 `~当前 / 500 tok` 独立预算进度条 + 一键 **「自动探测」**；
  - 可视化编辑 **本机默认 Git 身份** 与 **当前仓库局部 Git 身份覆盖（`.git/config`，优先于本机默认）**，支持一键恢复默认；
  - 支持多语言环境条目的新增、就地编辑、Pin 置顶、停用/启用、二次确认删除（内置 Python / Git 推送 / Java / C++ / Node / Rust / Go / Docker / 代理预设与 `always` / `stack:*` 作用域选择），URL 凭据自动脱敏，底部可展开 **Section 1 实时注入预览**；在详情页保存后自动重渲当前仓库 `HANDOFF.md`。
- **Step 2 — 详情工作台**：
  - **交接包预览与编辑**：Markdown 渲染预览 + 行内编辑（`Ctrl+S` 保存）、一键从 `state.json` 重渲、安全挂载（`updateModelContext`）或一键写入系统剪贴板；
  - **避坑库管理**：区分激活/休眠状态与剩余 TTL，支持一键 Pin/取消 Pin、新增与归档；
  - **历史归档与维护**：只读查阅 `round_XX.md` 与 `pitfalls_archive.md`、打开 `.handoff/` 目录、重置前自动备份。
  - **导航兼容**：`Esc` 或页内「返回主页」按钮返回卡片库；`--host-top-inset` 自动预留全局视图顶部安全区。

---

### 安装与使用

#### 1. 安装插件
将本仓库放置于 Antigravity 插件目录（例如 `~/.gemini/config/plugins/antigravity-dev-helper`）并在 Antigravity 插件管理中启用即可（无需 `pip install`，纯 Python 3 标准库运行）。

#### 2. 生成 / 滚动交接包（自然语言）
在开发对话中直接说：
- *“总结当前开发对话，生成交接包 / HANDOFF.md”*
- *“整理本轮进度和踩坑，准备开新对话继续写”*

Agent 会自动触发 `dev-handoff` 技能执行 `prepare` → 编写 `delta.json` → `assemble`，输出 `.handoff/HANDOFF.md` 链接与双轨 Token 统计。

#### 3. 自然语言管理本机常驻环境与 Git 身份
- *“把本机 Java JDK 21 路径 `D:\jdk-21` 记到常驻环境，只在 Java 项目生效”*
- *“把本机 C++ 编译器 MSVC 2022 + CMake 3.30 加到本机常驻环境”*
- *“这个仓库的 Git 提交身份改用 `WorkName <dev@corp.com>`”*
- *“把这个仓库的 Git 身份恢复成本机默认”*

#### 4. 新对话低 Token 续写
从侧边栏或全局导航打开 **Dev 助手**，点击目标项目的 **一键复制**（或侧边栏 **挂载到下条消息**），粘贴进新对话即可。`Section 0` 会约束新会话防盲扫、反盲猜（调用或修改前先精准定位并完整读取定义、签名与返回值），同时避免盲扫全仓。

#### 5. CLI 命令速查（Windows）

Windows 下请统一通过插件自带的 `scripts\run_python.cmd` 调用（自动跳过 Microsoft Store `WindowsApps` 空壳、启用 `-X utf8` 并正确透传退出码）：

```powershell
# 核心两段式流水线
scripts\run_python.cmd cli\main.py prepare --workspace <path> [--conv-id <uuid>] [--transcript <jsonl>]
scripts\run_python.cmd cli\main.py assemble --workspace <path> [--delta <path>\.handoff\delta.json]

# 确定性环境探测与长日志脱水
scripts\run_python.cmd cli\main.py probe --workspace <path>
scripts\run_python.cmd cli\main.py dehydrate --conv-id <uuid> [--max-tokens 28000]

# 从现有 state.json + 实时探针重渲 HANDOFF.md
scripts\run_python.cmd cli\main.py render --workspace <path> [--max-tokens 4000] [--host-env-budget 500]

# 避坑管理 (list | pin | unpin | add | retire)
scripts\run_python.cmd cli\main.py pitfall list --workspace <path>
scripts\run_python.cmd cli\main.py pitfall pin --workspace <path> --id p_01

# 跨项目本机常驻环境档案（独立 <= 500 Token 预算）
scripts\run_python.cmd cli\main.py env-profile show --workspace <path>
scripts\run_python.cmd cli\main.py env-profile init --workspace <path>
scripts\run_python.cmd cli\main.py env-profile set --category "Java" --value "JDK 21 @ D:\jdk-21" --scope "stack:java" --render
scripts\run_python.cmd cli\main.py env-profile set-git-identity --name "User" --email "user@example.com" --render

# 仓库局部 Git 提交身份覆盖（优先级高于本机默认）
scripts\run_python.cmd cli\main.py git-identity show --workspace <path>
scripts\run_python.cmd cli\main.py git-identity set --workspace <path> --name "Work" --email "dev@corp.com" --render
scripts\run_python.cmd cli\main.py git-identity reset --workspace <path> --render

# 新项目启动包与跨项目全局踩坑库（<= 12KB 启动包 + PLUGIN_DATA/pitfalls.json）
scripts\run_python.cmd cli\main.py bootstrap --tags antigravity-mcp python-stdlib --max-items 15 [--project-brief "<目标>"] [--workspace <path> --write-file]
scripts\run_python.cmd cli\main.py list-pitfalls [--tags antigravity-mcp]
scripts\run_python.cmd cli\main.py promote-pitfall --id <unique-id> --tags <tag1> <tag2> --rule "<一条可执行规则>" [--why "<原因>"] [--severity high]

# 按标题关键词检索本地 Antigravity 对话
scripts\run_python.cmd cli\main.py search --query <keyword>
```

---

### 边界容错与单测验证

已通过 38 组隔离单元测试与边界压测（`tests/test_handoff_engine.py`、`tests/test_mcp_server.py`、`tests/test_bootstrap.py`、`tests/test_cli_smoke.py`）：

- **非 Git 与空工作区**：优雅跳过 Git 命令且不创建 `.git/`，显式标注非 Git 与 `(empty workspace)`，支持完整 R1→R5 滚动与 MCP 看板渲染。
- **损坏 JSON / JSONL 容错**：格式错误或字段类型损坏的 `state.json`、`env_profile.json`、`pending_meta.json`、`prefs.json` 及坏行 JSONL 均安全降级；非法 `delta.json` 返回结构化 JSON 报错与非零退出码。
- **极端预算压测**：超大 Git 状态/Plan（>5k Token）叠加 500 Token 本机环境、以及 >300 KB 超大单轮日志均严格受控于 `4,000 + 500 <= 4,500` 双轨上限，且始终保底 `Section 0`、`Host Env`、`Section 3` 与末尾未解决报错。

运行全量测试：

```powershell
scripts\run_python.cmd -m unittest discover -s tests -v
```

---

### 目录结构

```text
antigravity-dev-helper/
├── plugin.json                 # 插件清单（"Dev 助手", v0.3.0）
├── mcp_config.json             # 本地 stdio MCP App 服务注册配置
├── assets/
│   └── logo.svg                # 蓝青渐变终端图标
├── scripts/
│   ├── run_python.cmd          # Windows 真实 Python 3 包装脚本（UTF-8 + 退出码透传）
│   └── mcp_server.py           # 纯标准库 JSON-RPC 2.0 MCP App 后端服务
├── skills/
│   └── handoff/
│       └── SKILL.md            # dev-handoff 两段式交接、语言保真与自然语言环境管理协议
├── cli/
│   ├── main.py                 # CLI 主入口 (prepare/assemble/probe/dehydrate/render/pitfall/env-profile/git-identity/bootstrap/promote-pitfall/list-pitfalls/search/auto)
│   ├── token_utils.py          # Token 估算、原子写入（含 fsync）、.git/info/exclude 守护
│   ├── env_probe.py            # Git、技术栈 (Python/Node/Go/Rust/Java/C++)、2L 目录树与符号优先级探测
│   ├── env_profile.py          # 跨项目本机常驻环境档案与 Git 身份优先级引擎
│   ├── pitfalls_store.py       # 跨项目全局踩坑库 (PLUGIN_DATA/pitfalls.json) 与 <=12KB 新项目启动包引擎
│   ├── chat_dehydrator.py      # 对话日志读取、Protobuf 标题解码与高压缩脱水器
│   ├── rolling_engine.py       # 三层 Hot/Warm/Cold 滚动状态机
│   ├── pitfall_manager.py      # Global/File 避坑激活、硬上限与 4 轮 TTL 自动归档
│   ├── handoff_builder.py      # Section 0~4 渲染与 4,000 核心 + 500 本机环境双轨门控
│   └── prompts/
│       └── rolling_summary.txt # 结构化 delta.json 提炼提示词契约
├── ui/
│   ├── handoff_app.html        # 自包含打包产物（MCP ext-apps 单文件面板 UI）
│   └── src/
│       ├── template.html       # 面板 HTML/CSS 源码（含本机环境编辑弹窗）
│       └── app.js              # 卡片库、详情工作台与本机环境弹窗交互源码
└── tests/
    ├── test_bootstrap.py       # 新项目启动包、全局踩坑库与 5 个 app 私有工具测试
    ├── test_cli_smoke.py       # 模块与 CLI 冒烟测试
    ├── test_handoff_engine.py  # 滚动记忆、避坑生命周期、双轨预算与边界压测套件
    └── test_mcp_server.py      # MCP 协议、visibility 红线、本机环境工具与 stdio 子进程测试
```

---

# English

## antigravity-dev-helper (Dev Assistant)

Lightweight local working-memory & low-token handoff engine for multi-session coding in **Antigravity 2.0**, paired with a native MCP App (**Dev 助手**) interactive card gallery and workbench.

### Architecture Principles

- **Pure Local Working Memory**: Zero cloud services, zero vector databases. All state lives in human-readable `.handoff/state.json`, `.handoff/HANDOFF.md`, and `.handoff/archive/` inside each workspace, automatically hidden from Git via `.git/info/exclude` (zero `.gitignore` pollution).
- **Zero Main-Chat Context Pollution**:
  - Zero `agy` CLI or Language Server RPC dependencies.
  - The MCP server exposes **only 2 lazy-loaded tools** to the main conversation: `open_dev_handoff` (panel entrypoint) and `dev_handoff_run` (zero-sandbox, timeout-protected runner for `prepare`/`assemble`/`env_profile`/`git_identity`/`bootstrap`/`promote_pitfall`/`list_pitfalls` that inlines `pending_brief.md` within threshold and atomically persists `delta.json` before assembling); all 18 panel CRUD/dashboard/host-env/bootstrap/pitfalls tools (`list_packs`, `get_dashboard`, `set_workspace`, `save_handoff`, `rerender_handoff`, `mutate_pitfall`, `copy_handoff`, `read_archive`, `reset_handoff`, `open_handoff_folder`, `get_host_env`, `mutate_host_env`, `mutate_repo_git_identity`, `app_bootstrap_preview`, `app_bootstrap_write`, `app_pitfalls_list`, `app_pitfalls_upsert`, `app_pitfalls_delete`) strictly declare `visibility: ["app"]`.
  - Loading a handoff pack into a new session never auto-sends or relies on fragile DOM injection (uses official `updateModelContext()` + clipboard fallback).
- **Two-Stage Local Pipeline (`prepare` → `delta.json` → `assemble`)**:
  1. `prepare`: Deterministic Python 3 stdlib probing (Git branch/HEAD/recent commits/expanded dirty status/diff stat, tech stack & commands, 2-level tree, changed-file AST/regex symbol skeletons) + transcript dehydration (`>= 75%` compression, `<= 28k` token gate, preserving user intent & last unresolved error) → writes `.handoff/pending_brief.md`.
  2. Agent (via `skills/handoff/SKILL.md`): Reads only `.handoff/pending_brief.md`, preserves the user's conversation language, and authors structured `.handoff/delta.json`.
  3. `assemble`: Validates `delta.json`, executes 3-tier rolling memory (`Hot` → `Warm` → `Cold`, archiving full prior `Hot` to `.handoff/archive/round_XX.md`), runs deterministic pitfall activation & 4-round TTL auto-archiving (`pitfalls_archive.md`), and renders `.handoff/HANDOFF.md`.
- **Dual-Budget Isolation (`<= 4,000` Core + `<= 500` Host Env = `<= 4,500` Total)**:
  - Core project sections (`Section 0~4` without Host Env) enforce a strict `<= 4,000` token ceiling via deterministic progressive trimming (`2L tree` → `symbol skeletons` → `compact Git/Plan` → `Cold` → `Warm` → `Hot tail` only as last resort), **never** trimming Section 0 anti-blind-scan & anti-guesswork guardrails or Section 3 active pitfalls.
  - Persistent cross-project Host Env (`~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` + live auto-detection for Python, Git proxy/GCM, Java, C++, etc.) gets an **independent `<= 500` token budget** inside Section 1 — completely immune to rolling compression and never stealing tokens from project memory.
  - Git commit identity follows strict precedence: **Repo Local (`.git/config`) > Profile Default (`env_profile.json`) > Git Global**. Both Host Env entries and Repo-Local Git identity can be managed via natural language, CLI, or the MCP App modal.
- **New-Project Bootstrap Pack & Global Pitfalls Store**:
  - Persists reusable cross-project lessons in `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/pitfalls.json` (auto-seeded on first run, self-healing backup on corruption), filtered by `severity` and stack/scene `tags`.
  - Generates a `<= 12 KB` **Project Bootstrap Pack** (live host fingerprint + prioritized cross-project pitfalls + optional one-line brief) ready to copy into a brand-new project's first chat or atomically write to `<workspace>/.antigravity/bootstrap.md` (hidden via `.git/info/exclude`).
- **Scoped Pitfall Lifecycle**:
  - `global` pitfalls (hard cap: 4, one-in-one-out, pinned items protected) stay active across rounds.
  - `file` pitfalls activate deterministically only when matching `changed_files ∪ focus_files` (0 token while sleeping), refresh `last_active_round` on wakeup, and auto-archive to `.handoff/archive/pitfalls_archive.md` after 4 inactive rounds unless pinned.
- **Optional Reserved External API Switch**: Set `HANDOFF_API_URL` + `HANDOFF_API_KEY` (and optional `HANDOFF_API_MODEL`) to enable one-shot `auto` summarization against any OpenAI-compatible endpoint (e.g. DeepSeek), with automatic CLI-only fallback.

### Native MCP App: Dev 助手 (v0.3.0)

Registered via `mcp_config.json` with dual UI entry points (`aux_pane` side pane + `global` sidebar):

- **Step 1 — Card Gallery Home**: Auto-discovers workspaces from recent history, `~/.gemini/config/projects/*.json`, and plugin folders containing `.handoff/`. Each card displays the real Antigravity conversation title (decoded via `agyhub_summaries_proto.pb`), Round / Git branch badges, a Token budget gauge with an 80% warning tick, and one-click copy. Includes **「本机环境」** and **「全局踩坑库」** modal buttons plus a pinned **「新项目启动包」** card.
- **Project Bootstrap Card & Global Pitfalls Manager Modal**: Filter cross-project pitfalls by scene/stack tags, preview/copy a `<= 12 KB` bootstrap pack or write `.antigravity/bootstrap.md` (excluded from Git), and manage `PLUGIN_DATA/pitfalls.json` entries visually (list, filter, upsert, delete).
- **Persistent Host Env Modal (「本机环境」)**: Visual editor for `~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json` with a live `<= 500` token budget bar, one-click auto-detect, default vs. repo-local Git identity override (`Repo Local > Profile Default > Git Global`), multi-language entry CRUD (`always` or `stack:java` / `stack:cpp` / etc.), and live Section 1 Markdown preview.
- **Step 2 — Detail Workbench**:
  - **Handoff Editor**: Markdown preview & inline edit (`Ctrl+S` to save), one-click **Re-render from `state.json`**, and **Mount / Copy** for new-session continuation.
  - **Pitfall Manager**: Distinguishes Active vs. Sleeping pitfalls with remaining TTL, plus one-click Pin/Unpin, Add, and Archive.
  - **Archive & Maintenance**: Read-only viewer for `round_XX.md` and `pitfalls_archive.md`, open `.handoff/` folder, and safe backup-before-reset.
  - **Navigation**: `Esc` or in-page back buttons return to the card gallery; `--host-top-inset` reserves top safe area in global view.

### Workflow Usage

1. **Generate / Roll a Handoff Pack (Skill)**: In an active coding conversation, invoke `dev-handoff` (or ask the agent to generate a dev handoff). The agent runs `prepare`, distills `.handoff/pending_brief.md` into `.handoff/delta.json`, and runs `assemble` to produce `.handoff/HANDOFF.md` (`<= 4,000` core + `<= 500` host env tokens).
2. **Continue in a Fresh Session**: Open **Dev 助手** from the sidebar / side pane, copy (or mount) the target workspace's `HANDOFF.md`, and paste it into the new conversation.
3. **CLI Reference (Windows)**: Always invoke via `scripts\run_python.cmd` (automatically skips the WindowsApps stub, enables `-X utf8`, and propagates exit codes):

```powershell
# Two-stage primary pipeline
scripts\run_python.cmd cli\main.py prepare --workspace <path> [--conv-id <uuid>] [--transcript <jsonl>]
scripts\run_python.cmd cli\main.py assemble --workspace <path> [--delta <path>\.handoff\delta.json]

# Deterministic probing & transcript dehydration
scripts\run_python.cmd cli\main.py probe --workspace <path>
scripts\run_python.cmd cli\main.py dehydrate --conv-id <uuid> [--max-tokens 28000]

# Re-render HANDOFF.md from existing state.json + live probe
scripts\run_python.cmd cli\main.py render --workspace <path> [--max-tokens 4000] [--host-env-budget 500]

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

# New-project bootstrap pack & cross-project global pitfalls store (<= 12KB pack + PLUGIN_DATA/pitfalls.json)
scripts\run_python.cmd cli\main.py bootstrap --tags antigravity-mcp python-stdlib --max-items 15 [--project-brief "<goal>"] [--workspace <path> --write-file]
scripts\run_python.cmd cli\main.py list-pitfalls [--tags antigravity-mcp]
scripts\run_python.cmd cli\main.py promote-pitfall --id <unique-id> --tags <tag1> <tag2> --rule "<actionable rule>" [--why "<reason>"] [--severity high]

# Search local Antigravity conversations by title
scripts\run_python.cmd cli\main.py search --query <keyword>
```

### Edge-Case Resilience & Tests

Verified by 38 isolated unit & stress tests (`tests/test_handoff_engine.py`, `tests/test_mcp_server.py`, `tests/test_bootstrap.py`, `tests/test_cli_smoke.py`):

- **Non-Git & Empty Workspaces**: Cleanly skips Git operations without creating `.git/`, renders explicit non-Git and `(empty workspace)` markers, and supports full R1→R5 rolling & MCP dashboard rendering.
- **Corrupted JSON / JSONL Recovery**: Malformed `state.json`, `env_profile.json`, `pending_meta.json`, `prefs.json`, and broken JSONL transcript lines degrade safely; invalid `delta.json` returns structured JSON error output with exit code `1`.
- **Dual-Budget Stress**: Oversized Git status/diff/plan payloads + 500-token Host Env + >300 KB single-turn transcripts stay deterministically bounded within `4,000 + 500 <= 4,500` tokens while preserving Section 0 guardrails, Host Env, active pitfalls, and unresolved error tracebacks.

```powershell
scripts\run_python.cmd -m unittest discover -s tests -v
```
