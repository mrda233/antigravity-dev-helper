# -*- coding: utf-8 -*-
"""
Module E: HANDOFF.md assembler, <= 4,000 token hard budget gate,
and automatic `.git/info/exclude` guard.

Section structure:
  - Section 0: 会话执行纪律（防盲扫 + 反盲猜，~200 tokens, never trimmed when enabled)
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

from . import env_probe, env_profile, pitfall_manager
from .token_utils import (
    atomic_write_text,
    ensure_git_exclude,
    estimate_tokens,
    normalize_rel_path,
    truncate_to_token_budget,
)

DEFAULT_MAX_TOKENS = 4000
DEFAULT_HOST_ENV_BUDGET = env_profile.DEFAULT_HOST_ENV_BUDGET
DEFAULT_TOTAL_MAX_TOKENS = DEFAULT_MAX_TOKENS + DEFAULT_HOST_ENV_BUDGET
BUDGET_ENV = 600
BUDGET_COLD = 450
BUDGET_WARM = 500
BUDGET_HOT = 1000
BUDGET_PITFALLS = 350
BUDGET_PLAN = 500

SECTION_0_GUARDRAILS = """## 0. 会话执行纪律（防盲扫 + 反盲猜，必读）

- **防盲扫**：下方 **环境与 Git 快照** 由本地 CLI 实时核验，视为可信基准；**严禁**为了“确认进度”全仓扫描目录，或重读与当前任务无关的已完成模块。
- **反盲猜（全会话常态）**：进入具体改动或调用任何函数、CLI、接口前，必须先用精准搜索定位并**完整读取其定义、签名与返回值**；宁可多花 1 轮精准读取，严禁凭摘要、半截切片或记忆盲猜参数与字段。
- **按需对齐**：用户首轮指令已明确时，遵守上述纪律直接执行；仅在目标模糊或涉及高风险操作时，先用 3~5 行复述目标与拟修改范围确认。早期轮次完整记录与已归档避坑条目保存在 `.handoff/archive/`，仅在遇到跨轮回归或显式溯源需求时按需查阅。"""


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except Exception:
        return default


def _short_str(text: str, max_chars: int) -> str:
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 3)].rstrip() + "..."


def _render_section_1(
    probe_data: Dict[str, Any],
    tree_line_limit: int = 36,
    compact_git: bool = False,
) -> str:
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
            commit_cap = 3 if compact_git else 5
            lines.append("- **Recent Commits**:")
            for c in git["recent_commits"][:commit_cap]:
                c_txt = _short_str(str(c), 96) if compact_git else str(c)
                lines.append(f"  - `{c_txt}`")
        if git.get("status_short"):
            st_cap = 5 if compact_git else 15
            st = [
                (_short_str(str(ln), 90) if compact_git else str(ln))
                for ln in git["status_short"][:st_cap]
            ]
            extra = git.get("status_total", len(git["status_short"])) - len(st)
            st_block = "\n".join(st) + (f"\n... (+{extra} more)" if extra > 0 else "")
            lines.append(f"- **Working Tree**:\n```text\n{st_block}\n```")
        else:
            lines.append("- **Working Tree**: clean")
        if git.get("diff_stat"):
            if compact_git:
                diff_cnt = len(git["diff_stat"].splitlines())
                lines.append(f"- **Diff Stat**: ({diff_cnt} lines omitted for token budget)")
            else:
                diff_lines = git["diff_stat"].splitlines()[:12]
                lines.append("- **Diff Stat**:\n```text\n" + "\n".join(diff_lines) + "\n```")
    else:
        lines.append("- **Git**: not a Git repository (skipped)")

    if not tree:
        lines.append("- **Shallow Tree (2L)**: (empty workspace)")
    elif tree_line_limit > 0:
        shown = tree[:tree_line_limit]
        rem = len(tree) - len(shown)
        tree_str = "\n".join(shown) + (f"\n... (+{rem} entries omitted)" if rem > 0 else "")
        lines.append(f"- **Shallow Tree (2L)**:\n```text\n{tree_str}\n```")
    else:
        lines.append(f"- **Shallow Tree (2L)**: ({len(tree)} entries omitted for token budget)")

    rendered = "\n".join(lines)
    if estimate_tokens(rendered) > BUDGET_ENV and tree_line_limit > 8:
        return _render_section_1(probe_data, tree_line_limit=max(0, tree_line_limit // 2), compact_git=compact_git)
    return rendered


def _render_section_2(
    state: Dict[str, Any],
    cold_budget: int = BUDGET_COLD,
    warm_budget: int = BUDGET_WARM,
    hot_budget: int = BUDGET_HOT,
) -> str:
    mem = state.get("memory") or {}
    cur_round = _safe_int(state.get("current_round"), 0)
    cold = (mem.get("cold") or "").strip() if isinstance(mem.get("cold"), str) else ""
    warm = (mem.get("warm") or "").strip() if isinstance(mem.get("warm"), str) else ""
    hot = (mem.get("hot") or "").strip() if isinstance(mem.get("hot"), str) else ""

    lines: List[str] = [f"## 2. 三层滚动工作记忆（Round {cur_round}）", ""]
    if cold and cold_budget > 0:
        cold_fit = truncate_to_token_budget(cold, cold_budget, suffix="\n... [see .handoff/archive/]")
        lines.append(f"### Cold（早期里程碑）\n{cold_fit}\n")
    if warm and warm_budget > 0:
        warm_fit = truncate_to_token_budget(warm, warm_budget, suffix="\n... [see .handoff/archive/]")
        lines.append(f"### Warm（上轮定型摘要）\n{warm_fit}\n")
    if hot:
        hot_fit = truncate_to_token_budget(hot, max(80, hot_budget), suffix="\n... [trimmed]")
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
    compact_plan: bool = False,
) -> str:
    plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
    focus_files = state.get("focus_files") if isinstance(state.get("focus_files"), list) else []
    raw_completed = plan.get("completed") if isinstance(plan.get("completed"), list) else []
    completed = [str(x).strip() for x in raw_completed if str(x).strip()]
    current_task = str(plan.get("current_task") or "").strip()
    raw_next = plan.get("next_steps") if isinstance(plan.get("next_steps"), list) else []
    next_steps = [str(x).strip() for x in raw_next if str(x).strip()]

    # Build symbol lookup from probe_data, plus on-demand extraction for focus_files
    sym_map: Dict[str, List[Dict[str, Any]]] = {}
    for entry in probe_data.get("file_symbols") or []:
        if not isinstance(entry, dict):
            continue
        p = normalize_rel_path(entry.get("path", ""))
        if p:
            sym_map[p] = list(entry.get("symbols") or [])

    ws = Path(workspace_root).resolve() if workspace_root else Path(probe_data.get("workspace_root") or ".").resolve()
    git_info = probe_data.get("git") if isinstance(probe_data.get("git"), dict) else {}
    diff_line_ranges = git_info.get("diff_line_ranges") if isinstance(git_info.get("diff_line_ranges"), dict) else {}

    lines: List[str] = ["## 4. 当前 Plan 与本轮焦点入口", ""]
    if completed:
        done_cap = 4 if compact_plan else 6
        recent_done = completed[-done_cap:]
        if compact_plan:
            recent_done = [_short_str(item, 48) for item in recent_done]
        omitted = len(completed) - len(recent_done)
        prefix = f"（前 {omitted} 项已略）" if omitted > 0 else ""
        lines.append(f"- **已完成{prefix}**: " + "；".join(recent_done))
    lines.append(f"- **当前任务**: {(_short_str(current_task, 140) if compact_plan else current_task) or '（待定）'}")
    if next_steps:
        step_cap = 3 if compact_plan else 5
        lines.append("- **下一步**:")
        for idx, step in enumerate(next_steps[:step_cap], 1):
            step_txt = _short_str(step, 96) if compact_plan else step
            lines.append(f"  {idx}. {step_txt}")

    lines.append("- **焦点文件与符号骨架**:")
    targets: List[Dict[str, str]] = []
    seen = set()
    focus_cap = 4 if compact_plan else 6
    for ff in focus_files[:focus_cap]:
        if isinstance(ff, dict):
            p = normalize_rel_path(str(ff.get("path", "")))
            reason_raw = str(ff.get("reason") or "")
        elif isinstance(ff, str):
            p = normalize_rel_path(ff)
            reason_raw = ""
        else:
            continue
        if p and p not in seen:
            seen.add(p)
            targets.append({
                "path": p,
                "reason": _short_str(reason_raw, 64) if compact_plan else reason_raw.strip(),
            })
    if not targets:
        for entry in (probe_data.get("file_symbols") or [])[:4]:
            if not isinstance(entry, dict):
                continue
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
            file_diff_ranges = diff_line_ranges.get(p)
            if syms is None and (ws / p).is_file():
                syms = env_probe.extract_file_symbols(ws / p, changed_lines=file_diff_ranges)
            if syms and max_syms_per_file > 0:
                selected_syms = env_probe.select_priority_symbols(
                    syms,
                    max_symbols=max_syms_per_file,
                    changed_lines=file_diff_ranges,
                )
                sym_tags = ", ".join(
                    f"`{s['name']}`(L{s['start_line']}-L{s['end_line']})"
                    for s in selected_syms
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
    host_env_budget: int = DEFAULT_HOST_ENV_BUDGET,
    include_guardrails: bool = True,
    host_env: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Assemble `HANDOFF.md` with strict dual-budget isolation:
      - Core handoff (Section 0~4 without Host Env): strictly <= `max_tokens` (default 4,000)
      - Persistent Host Env sub-block (in Section 1): independent <= `host_env_budget` (default 500),
        NEVER trimmed by core overflow and NEVER stealing budget from core sections.
      - Combined total: strictly <= `max_tokens + host_env_budget` (default 4,500; <= `max_tokens`
        when no Host Env entries are active).
    """
    cur_round = _safe_int(state.get("current_round"), 0)
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    header = f"# DevHandoff — Round {cur_round} ({ts})"

    resolved_host_env = host_env if host_env is not None else (probe_data.get("host_env") if isinstance(probe_data, dict) else None)
    host_env_rendered = env_profile.render_host_env_markdown(resolved_host_env, max_tokens=max(0, int(host_env_budget)))
    host_env_md = host_env_rendered["markdown"]
    host_env_toks = host_env_rendered["tokens_est"]
    host_env_trimmed = bool(host_env_rendered["trimmed"])

    # Trim parameters progressively tightened only if core total > max_tokens
    trim_stages = [
        {"tree": 36, "syms": 8, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "c_git": False, "c_plan": False, "label": "none"},
        {"tree": 14, "syms": 8, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "c_git": False, "c_plan": False, "label": "tree_reduced"},
        {"tree": 0, "syms": 8, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "c_git": False, "c_plan": False, "label": "tree_omitted"},
        {"tree": 0, "syms": 3, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "c_git": False, "c_plan": False, "label": "symbols_reduced"},
        {"tree": 0, "syms": 0, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "c_git": False, "c_plan": False, "label": "symbols_omitted"},
        {"tree": 0, "syms": 0, "cold": BUDGET_COLD, "warm": BUDGET_WARM, "c_git": True, "c_plan": True, "label": "git_and_plan_compacted"},
        {"tree": 0, "syms": 0, "cold": 220, "warm": BUDGET_WARM, "c_git": True, "c_plan": True, "label": "cold_trimmed"},
        {"tree": 0, "syms": 0, "cold": 120, "warm": 260, "c_git": True, "c_plan": True, "label": "cold_and_warm_trimmed"},
    ]

    sec0 = SECTION_0_GUARDRAILS if include_guardrails else ""
    sec3 = _render_section_3(active_pitfalls, sleeping_count=sleeping_pitfalls_count)

    chosen_sec1 = ""
    chosen_sec2 = ""
    chosen_sec4 = ""
    chosen_core_md = ""
    chosen_breakdown: Dict[str, int] = {}
    trim_applied = "none"

    for stage in trim_stages:
        sec1 = _render_section_1(probe_data, tree_line_limit=stage["tree"], compact_git=stage["c_git"])
        sec2 = _render_section_2(state, cold_budget=stage["cold"], warm_budget=stage["warm"])
        sec4 = _render_section_4(
            state,
            probe_data,
            workspace_root=workspace_root,
            max_syms_per_file=stage["syms"],
            compact_plan=stage["c_plan"],
        )

        core_parts = [header]
        if sec0:
            core_parts.append(sec0)
        core_parts.extend([sec1, sec2, sec3, sec4])
        core_candidate = "\n\n".join(core_parts).strip() + "\n"

        core_toks = estimate_tokens(core_candidate)
        chosen_sec1 = sec1
        chosen_sec2 = sec2
        chosen_sec4 = sec4
        chosen_core_md = core_candidate
        chosen_breakdown = {
            "section_0_guardrails": estimate_tokens(sec0),
            "section_1_env_git": estimate_tokens(sec1),
            "host_env": host_env_toks,
            "section_2_memory": estimate_tokens(sec2),
            "section_3_pitfalls": estimate_tokens(sec3),
            "section_4_plan_focus": estimate_tokens(sec4),
            "core_tokens_est": core_toks,
            "total_tokens_est": core_toks,
        }
        trim_applied = stage["label"]
        if core_toks <= max_tokens:
            break

    # Final hard-cap safety net on core sections (<= max_tokens):
    # progressively shrink Cold -> Warm -> Hot tail while NEVER trimming Section 0, Host Env, or Section 3.
    if chosen_breakdown["core_tokens_est"] > max_tokens:
        sec1 = _render_section_1(probe_data, tree_line_limit=0, compact_git=True)
        sec4 = _render_section_4(
            state,
            probe_data,
            workspace_root=workspace_root,
            max_syms_per_file=0,
            compact_plan=True,
        )
        fixed_parts = [header] + ([sec0] if sec0 else []) + [sec1, sec3, sec4]
        fixed_toks = estimate_tokens("\n\n".join(fixed_parts)) + 24
        avail_sec2 = max(120, max_tokens - fixed_toks)

        # Allocate remaining Section 2 budget prioritizing Hot > Warm > Cold
        hot_b = min(BUDGET_HOT, max(100, avail_sec2 - 20))
        rem = max(0, avail_sec2 - hot_b - 20)
        warm_b = min(200, rem) if rem >= 40 else 0
        rem = max(0, rem - warm_b)
        cold_b = min(100, rem) if rem >= 40 else 0

        sec2 = _render_section_2(state, cold_budget=cold_b, warm_budget=warm_b, hot_budget=hot_b)
        core_parts = [header] + ([sec0] if sec0 else []) + [sec1, sec2, sec3, sec4]
        chosen_core_md = "\n\n".join(core_parts).strip() + "\n"

        # One extra tightening pass on Hot tail if section headers pushed slightly over max_tokens
        if estimate_tokens(chosen_core_md) > max_tokens:
            over = estimate_tokens(chosen_core_md) - max_tokens + 16
            sec2 = _render_section_2(
                state,
                cold_budget=0,
                warm_budget=0,
                hot_budget=max(80, hot_b - over),
            )
            core_parts = [header] + ([sec0] if sec0 else []) + [sec1, sec2, sec3, sec4]
            chosen_core_md = "\n\n".join(core_parts).strip() + "\n"

        chosen_sec1 = sec1
        chosen_sec2 = sec2
        chosen_sec4 = sec4
        core_toks = estimate_tokens(chosen_core_md)
        chosen_breakdown["section_1_env_git"] = estimate_tokens(sec1)
        chosen_breakdown["section_2_memory"] = estimate_tokens(sec2)
        chosen_breakdown["section_4_plan_focus"] = estimate_tokens(sec4)
        chosen_breakdown["core_tokens_est"] = core_toks
        trim_applied = "hard_cap_enforced"

    # Combine core sections + independent Host Env block (inside Section 1)
    effective_total_cap = max_tokens + (max(0, int(host_env_budget)) if host_env_md else 0)
    if host_env_md:
        sec1_combined = f"{chosen_sec1}\n\n{host_env_md}"
        final_parts = [header] + ([sec0] if sec0 else []) + [sec1_combined, chosen_sec2, sec3, chosen_sec4]
        chosen_md = "\n\n".join(final_parts).strip() + "\n"
        # Guard against rare 1~4 token join-boundary rounding overflow beyond effective_total_cap
        if estimate_tokens(chosen_md) > effective_total_cap:
            over_total = estimate_tokens(chosen_md) - effective_total_cap + 4
            tight_host_budget = max(24, host_env_toks - over_total)
            host_env_rendered = env_profile.render_host_env_markdown(resolved_host_env, max_tokens=tight_host_budget)
            host_env_md = host_env_rendered["markdown"]
            host_env_toks = host_env_rendered["tokens_est"]
            host_env_trimmed = True
            sec1_combined = f"{chosen_sec1}\n\n{host_env_md}" if host_env_md else chosen_sec1
            final_parts = [header] + ([sec0] if sec0 else []) + [sec1_combined, chosen_sec2, sec3, chosen_sec4]
            chosen_md = "\n\n".join(final_parts).strip() + "\n"
    else:
        chosen_md = chosen_core_md

    core_toks_final = chosen_breakdown["core_tokens_est"]
    total_toks_final = estimate_tokens(chosen_md)
    chosen_breakdown["host_env"] = host_env_toks
    chosen_breakdown["total_tokens_est"] = total_toks_final

    within_budget = (
        core_toks_final <= max_tokens
        and host_env_toks <= max(0, int(host_env_budget))
        and total_toks_final <= effective_total_cap
    )

    return {
        "markdown": chosen_md,
        "token_breakdown": chosen_breakdown,
        "core_tokens_est": core_toks_final,
        "host_env_tokens_est": host_env_toks,
        "host_env_budget": max(0, int(host_env_budget)),
        "host_env_trimmed": host_env_trimmed,
        "total_tokens_est": total_toks_final,
        "total_max_tokens": max_tokens + max(0, int(host_env_budget)),
        "within_budget": within_budget,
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
