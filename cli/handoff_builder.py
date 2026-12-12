# -*- coding: utf-8 -*-
"""
Module E: HANDOFF.md assembler, <= 4,000 token hard budget gate,
and automatic `.git/info/exclude` guard.

Section structure:
  - Section 0: 首轮反盲扫纪律 (~200 tokens, never trimmed when enabled)
  - Section 1: 环境与 Git 实时快照 (<= 600 tokens)
  - Section 2: 三层滚动工作记忆 (<= 1,950 tokens: Cold <= 450, Warm <= 500, Hot <= 1,000)
  - Section 3: 当前激活避坑段 (<= 350 tokens, never trimmed by global overflow)
  - Section 4: 当前 Plan 与本轮焦点入口 (<= 500 tokens)

Deterministic trim order when total > max_tokens (default 4,000):
  1. Reduce 2-level directory tree lines in Section 1
  2. Reduce per-file symbol skeleton count in Section 4
  3. Trim secondary lines in Cold memory (Section 2)
  4. Trim Warm memory tail only if still over budget
  NEVER trims Section 0 guardrails, unresolved errors in Hot, or Section 3 active pitfalls.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import env_probe, pitfall_manager
from .token_utils import (
    atomic_write_text,
    ensure_git_exclude,
    estimate_tokens,
    normalize_rel_path,
    truncate_to_token_budget,
)

DEFAULT_MAX_TOKENS = 4000
BUDGET_ENV = 600
BUDGET_COLD = 450
BUDGET_WARM = 500
BUDGET_HOT = 1000
BUDGET_PITFALLS = 350
BUDGET_PLAN = 500

SECTION_0_GUARDRAILS = """## 0. 首轮反盲扫纪律（必读）

- 下方 **环境与 Git 快照** 由本地 CLI 实时核验，视为可信基准；**严禁**为了“确认进度”全仓扫描目录或重读已完成模块。
- 首轮执行 **「先对齐、后窄读」**：先用 3~5 行复述当前目标与本轮拟修改文件清单（最多 3 个）；需要看代码时，仅允许按 Section 4 焦点文件行号切片读取或用精准搜索定位。
- 早期轮次完整记录与已归档避坑条目保存在 `.handoff/archive/`，仅在遇到跨轮回归或显式溯源需求时按需查阅。"""


def _render_section_1(probe_data: Dict[str, Any], tree_line_limit: int = 36) -> str:
    git = probe_data.get("git") or {}
    stack = probe_data.get("tech_stack") or {}
    tree = probe_data.get("shallow_tree") or []

    lines: List[str] = ["## 1. 环境与 Git 实时快照", ""]
    lines.append(f"- **Workspace**: `{probe_data.get('workspace_root', '')}`")
    if stack.get("stacks"):
        lines.append(f"- **Stack**: {', '.join(stack['stacks'])}")
    if stack.get("commands"):
        cmds = " | ".join(f"`{k}`: `{v}`" for k, v in list(stack["commands"].items())[:4])
        lines.append(f"- **Commands**: {cmds}")

    if git.get("is_git_repo"):
        branch = git.get("branch") or "HEAD"
        head = git.get("head_commit") or "unborn"
        lines.append(f"- **Git**: `{branch}` @ `{head}`")
        if git.get("recent_commits"):
            lines.append("- **Recent Commits**:")
            for c in git["recent_commits"][:5]:
                lines.append(f"  - `{c}`")
        if git.get("status_short"):
            st = git["status_short"][:15]
            extra = git.get("status_total", len(st)) - len(st)
            st_block = "\n".join(st) + (f"\n... (+{extra} more)" if extra > 0 else "")
            lines.append(f"- **Working Tree**:\n```text\n{st_block}\n```")
        else:
            lines.append("- **Working Tree**: clean")
        if git.get("diff_stat"):
            diff_lines = git["diff_stat"].splitlines()[:12]
            lines.append(f"- **Diff Stat**:\n```text\n" + "\n".join(diff_lines) + "\n```")
    else:
        lines.append("- **Git**: not a Git repository (skipped)")

    if tree_line_limit > 0 and tree:
        shown = tree[:tree_line_limit]
        rem = len(tree) - len(shown)
        tree_str = "\n".join(shown) + (f"\n... (+{rem} entries omitted)" if rem > 0 else "")
        lines.append(f"- **Shallow Tree (2L)**:\n```text\n{tree_str}\n```")
    elif tree:
        lines.append(f"- **Shallow Tree (2L)**: ({len(tree)} entries omitted for token budget)")

    rendered = "\n".join(lines)
    if estimate_tokens(rendered) > BUDGET_ENV and tree_line_limit > 8:
        return _render_section_1(probe_data, tree_line_limit=max(0, tree_line_limit // 2))
    return rendered


def _render_section_2(
    state: Dict[str, Any],
    cold_budget: int = BUDGET_COLD,
    warm_budget: int = BUDGET_WARM,
) -> str:
    mem = state.get("memory") or {}
    cur_round = int(state.get("current_round", 0))
    cold = (mem.get("cold") or "").strip()
    warm = (mem.get("warm") or "").strip()
    hot = (mem.get("hot") or "").strip()

    lines: List[str] = [f"## 2. 三层滚动工作记忆（Round {cur_round}）", ""]
    if cold:
        cold_fit = truncate_to_token_budget(cold, cold_budget, suffix="\n... [see .handoff/archive/]")
        lines.append(f"### Cold（早期里程碑）\n{cold_fit}\n")
    if warm:
        warm_fit = truncate_to_token_budget(warm, warm_budget, suffix="\n... [see .handoff/archive/]")
        lines.append(f"### Warm（上轮定型摘要）\n{warm_fit}\n")
    if hot:
        hot_fit = truncate_to_token_budget(hot, BUDGET_HOT, suffix="\n... [trimmed]")
        lines.append(f"### Hot（本轮改动细节与卡点）\n{hot_fit}")
    else:
        lines.append("### Hot\n(暂无本轮总结)")

    return "\n".join(lines).rstrip()


def _render_section_3(active_pitfalls: List[Dict[str, Any]], sleeping_count: int = 0) -> str:
    lines: List[str] = ["## 3. 当前激活避坑段（高优先级约束）", ""]
    if active_pitfalls:
        for p in active_pitfalls:
            lines.append(pitfall_manager.format_pitfall_line(p))
    else:
        lines.append("- （本轮无激活避坑条目）")
    if sleeping_count > 0:
        lines.append("")
        lines.append(f"> 注：另有 {sleeping_count} 条 `file` 级避坑处于休眠态（未触及相关路径，占 0 token）；已归档条目见 `.handoff/archive/pitfalls_archive.md`。")
    return "\n".join(lines)


def _render_section_4(
    state: Dict[str, Any],
    probe_data: Dict[str, Any],
    workspace_root: Optional[Path] = None,
    max_syms_per_file: int = 8,
) -> str:
    plan = state.get("plan") or {}
    focus_files = state.get("focus_files") or []
    completed = plan.get("completed") or []
    current_task = (plan.get("current_task") or "").strip()
    next_steps = plan.get("next_steps") or []

    # Build symbol lookup from probe_data, plus on-demand extraction for focus_files
    sym_map: Dict[str, List[Dict[str, Any]]] = {}
    for entry in probe_data.get("file_symbols") or []:
        p = normalize_rel_path(entry.get("path", ""))
        if p:
            sym_map[p] = list(entry.get("symbols") or [])

    ws = Path(workspace_root).resolve() if workspace_root else Path(probe_data.get("workspace_root") or ".").resolve()

    lines: List[str] = ["## 4. 当前 Plan 与本轮焦点入口", ""]
    if completed:
        recent_done = completed[-6:]
        omitted = len(completed) - len(recent_done)
        prefix = f"（前 {omitted} 项已略）" if omitted > 0 else ""
        lines.append(f"- **已完成{prefix}**: " + "；".join(recent_done))
    lines.append(f"- **当前任务**: {current_task or '（待定）'}")
    if next_steps:
        lines.append("- **下一步**:")
        for idx, step in enumerate(next_steps[:5], 1):
            lines.append(f"  {idx}. {step}")

    lines.append("- **焦点文件与符号骨架**:")
    targets: List[Dict[str, str]] = []
    seen = set()
    for ff in focus_files[:6]:
        p = normalize_rel_path(ff.get("path", ""))
        if p and p not in seen:
            seen.add(p)
            targets.append({"path": p, "reason": ff.get("reason", "")})
    if not targets:
        for entry in (probe_data.get("file_symbols") or [])[:4]:
            p = normalize_rel_path(entry.get("path", ""))
            if p and p not in seen:
                seen.add(p)
                targets.append({"path": p, "reason": "近期变更"})

    if not targets:
        lines.append("  - （无焦点源码文件）")
    else:
        for item in targets:
            p = item["path"]
            reason = f" — {item['reason']}" if item.get("reason") else ""
            syms = sym_map.get(p)
            if syms is None and (ws / p).is_file():
                syms = env_probe.extract_file_symbols(ws / p)
            if syms and max_syms_per_file > 0:
                sym_tags = ", ".join(
                    f"`{s['name']}`(L{s['start_line']}-L{s['end_line']})"
                    for s in syms[:max_syms_per_file]
                )
                lines.append(f"  - `{p}`{reason}\n    - 符号: {sym_tags}")
            else:
                lines.append(f"  - `{p}`{reason}")

    return "\n".join(lines)


def build_handoff_markdown(
    state: Dict[str, Any],
    probe_data: Dict[str, Any],
    active_pitfalls: List[Dict[str, Any]],
    sleeping_pitfalls_count: int = 0,
    workspace_root: Optional[Path] = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    include_guardrails: bool = True,
) -> Dict[str, Any]:
    """
    Assemble `HANDOFF.md` strictly within `max_tokens` (default 4,000) following the
    deterministic trim priority order.
    """
    cur_round = int(state.get("current_round", 0))
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    header = f"# DevHandoff — Round {cur_round} ({ts})"

    # Trim parameters progressively tightened only if total > max_tokens
    trim_stages = [
        {"tree": 36, "syms": 8, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "label": "none"},
        {"tree": 14, "syms": 8, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "label": "tree_reduced"},
        {"tree": 0, "syms": 8, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "label": "tree_omitted"},
        {"tree": 0, "syms": 3, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "label": "symbols_reduced"},
        {"tree": 0, "syms": 0, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "label": "symbols_omitted"},
        {"tree": 0, "syms": 0, "cold": 220, "warm": BUDGET_WARM, "label": "cold_trimmed"},
        {"tree": 0, "syms": 0, "cold": 120, "warm": 260, "label": "cold_and_warm_trimmed"},
    ]

    sec0 = SECTION_0_GUARDRAILS if include_guardrails else ""
    sec3 = _render_section_3(active_pitfalls, sleeping_count=sleeping_pitfalls_count)

    chosen_md = ""
    chosen_breakdown: Dict[str, int] = {}
    trim_applied = "none"

    for stage in trim_stages:
        sec1 = _render_section_1(probe_data, tree_line_limit=stage["tree"])
        sec2 = _render_section_2(state, cold_budget=stage["cold"], warm_budget=stage["warm"])
        sec4 = _render_section_4(
            state,
            probe_data,
            workspace_root=workspace_root,
            max_syms_per_file=stage["syms"],
        )

        parts = [header]
        if sec0:
            parts.append(sec0)
        parts.extend([sec1, sec2, sec3, sec4])
        candidate = "\n\n".join(parts).strip() + "\n"

        total_toks = estimate_tokens(candidate)
        chosen_md = candidate
        chosen_breakdown = {
            "section_0_guardrails": estimate_tokens(sec0),
            "section_1_env_git": estimate_tokens(sec1),
            "section_2_memory": estimate_tokens(sec2),
            "section_3_pitfalls": estimate_tokens(sec3),
            "section_4_plan_focus": estimate_tokens(sec4),
            "total_tokens_est": total_toks,
        }
        trim_applied = stage["label"]
        if total_toks <= max_tokens:
            break

    # Final hard-cap safety net on Section 2 Warm/Cold if custom low max_tokens was passed
    if chosen_breakdown["total_tokens_est"] > max_tokens:
        overshoot = chosen_breakdown["total_tokens_est"] - max_tokens + 20
        sec1 = _render_section_1(probe_data, tree_line_limit=0)
        sec2 = _render_section_2(
            state,
            cold_budget=max(40, 120 - overshoot // 2),
            warm_budget=max(60, 260 - overshoot),
        )
        sec4 = _render_section_4(state, probe_data, workspace_root=workspace_root, max_syms_per_file=0)
        parts = [header] + ([sec0] if sec0 else []) + [sec1, sec2, sec3, sec4]
        chosen_md = "\n\n".join(parts).strip() + "\n"
        chosen_breakdown["section_1_env_git"] = estimate_tokens(sec1)
        chosen_breakdown["section_2_memory"] = estimate_tokens(sec2)
        chosen_breakdown["section_4_plan_focus"] = estimate_tokens(sec4)
        chosen_breakdown["total_tokens_est"] = estimate_tokens(chosen_md)
        trim_applied = "hard_cap_enforced"

    return {
        "markdown": chosen_md,
        "token_breakdown": chosen_breakdown,
        "total_tokens_est": chosen_breakdown["total_tokens_est"],
        "within_budget": chosen_breakdown["total_tokens_est"] <= max_tokens,
        "max_tokens": max_tokens,
        "trim_applied": trim_applied,
        "active_pitfalls_count": len(active_pitfalls),
        "sleeping_pitfalls_count": sleeping_pitfalls_count,
    }


def write_handoff_file(workspace_root: Path, markdown: str) -> Path:
    """Persist `.handoff/HANDOFF.md` and guarantee `.handoff/` is in `.git/info/exclude`."""
    ws = Path(workspace_root).resolve()
    ensure_git_exclude(ws)
    out_path = ws / ".handoff" / "HANDOFF.md"
    atomic_write_text(out_path, markdown)
    return out_path
