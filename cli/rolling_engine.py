# -*- coding: utf-8 -*-
"""
Module C: 3-tier rolling memory state machine (Hot / Warm / Cold), two-stage
`prepare` -> `delta.json` -> `assemble` workflow, and optional reserved
OpenAI-compatible external API switch (`HANDOFF_API_URL` + `HANDOFF_API_KEY`).

Pure Python 3 standard library. Zero `agy` CLI or Language Server RPC dependencies.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import pitfall_manager
from .token_utils import atomic_write_text, ensure_git_exclude, estimate_tokens, normalize_rel_path

HANDOFF_DIR_NAME = ".handoff"
STATE_FILE_NAME = "state.json"
PENDING_BRIEF_NAME = "pending_brief.md"
PENDING_META_NAME = "pending_meta.json"
DELTA_FILE_NAME = "delta.json"
PROMPT_TEMPLATE_PATH = Path(__file__).resolve().parent / "prompts" / "rolling_summary.txt"


def handoff_dir(workspace_root: Path) -> Path:
    return Path(workspace_root).resolve() / HANDOFF_DIR_NAME


def default_state(workspace_root: Path) -> Dict[str, Any]:
    return {
        "version": 2,
        "workspace_root": str(Path(workspace_root).resolve()),
        "current_round": 0,
        "last_conv_id": "",
        "last_step_index": -1,
        "last_commit": "",
        "updated_at": 0,
        "memory": {
            "cold": "",
            "warm": "",
            "hot": "",
        },
        "plan": {
            "completed": [],
            "current_task": "",
            "next_steps": [],
        },
        "pitfalls": [],
        "focus_files": [],
    }


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except Exception:
        return default


def load_state(workspace_root: Path) -> Dict[str, Any]:
    state_path = handoff_dir(workspace_root) / STATE_FILE_NAME
    if not state_path.is_file():
        return default_state(workspace_root)
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default_state(workspace_root)
    except Exception:
        return default_state(workspace_root)

    base = default_state(workspace_root)
    base["version"] = _safe_int(data.get("version"), 2)
    base["current_round"] = max(0, _safe_int(data.get("current_round"), 0))
    base["last_conv_id"] = str(data.get("last_conv_id") or "").strip() if isinstance(data.get("last_conv_id"), str) else ""
    base["last_step_index"] = _safe_int(data.get("last_step_index"), -1)
    base["last_commit"] = str(data.get("last_commit") or "").strip() if isinstance(data.get("last_commit"), str) else ""
    base["updated_at"] = max(0, _safe_int(data.get("updated_at"), 0))

    raw_mem = data.get("memory") if isinstance(data.get("memory"), dict) else {}
    base["memory"] = {
        tier: (raw_mem.get(tier) if isinstance(raw_mem.get(tier), str) else "")
        for tier in ("cold", "warm", "hot")
    }

    raw_plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
    raw_completed = raw_plan.get("completed") if isinstance(raw_plan.get("completed"), list) else []
    raw_next = raw_plan.get("next_steps") if isinstance(raw_plan.get("next_steps"), list) else []
    base["plan"] = {
        "completed": [str(x).strip() for x in raw_completed if isinstance(x, str) and x.strip()],
        "current_task": raw_plan.get("current_task").strip() if isinstance(raw_plan.get("current_task"), str) else "",
        "next_steps": [str(x).strip() for x in raw_next if isinstance(x, str) and x.strip()],
    }

    raw_pitfalls = data.get("pitfalls") if isinstance(data.get("pitfalls"), list) else []
    clean_pitfalls: List[Dict[str, Any]] = []
    for p in raw_pitfalls:
        if not isinstance(p, dict):
            continue
        rule = p.get("rule")
        if not isinstance(rule, str) or not rule.strip():
            continue
        scope = "global" if p.get("scope") == "global" else "file"
        raw_files = p.get("files") if isinstance(p.get("files"), list) else []
        clean_pitfalls.append({
            "id": str(p.get("id") or f"p_{len(clean_pitfalls) + 1:02d}"),
            "scope": scope,
            "files": [] if scope == "global" else [normalize_rel_path(str(f)) for f in raw_files if isinstance(f, str) and f.strip()],
            "rule": rule.strip(),
            "pinned": bool(p.get("pinned", False)),
            "created_round": max(0, _safe_int(p.get("created_round"), base["current_round"])),
            "last_active_round": max(0, _safe_int(p.get("last_active_round"), base["current_round"])),
        })
    base["pitfalls"] = clean_pitfalls

    raw_focus = data.get("focus_files") if isinstance(data.get("focus_files"), list) else []
    clean_focus: List[Dict[str, str]] = []
    seen_ff = set()
    for item in raw_focus:
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
            rel = normalize_rel_path(item["path"])
            if rel and rel not in seen_ff:
                seen_ff.add(rel)
                reason = item.get("reason") if isinstance(item.get("reason"), str) else ""
                clean_focus.append({"path": rel, "reason": reason.strip()})
        elif isinstance(item, str) and item.strip():
            rel = normalize_rel_path(item)
            if rel and rel not in seen_ff:
                seen_ff.add(rel)
                clean_focus.append({"path": rel, "reason": ""})
    base["focus_files"] = clean_focus
    return base


def save_state(workspace_root: Path, state: Dict[str, Any]) -> Path:
    hdir = handoff_dir(workspace_root)
    hdir.mkdir(parents=True, exist_ok=True)
    ensure_git_exclude(workspace_root)
    state_path = hdir / STATE_FILE_NAME
    atomic_write_text(state_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    return state_path


def _load_prompt_template() -> str:
    if PROMPT_TEMPLATE_PATH.is_file():
        return PROMPT_TEMPLATE_PATH.read_text(encoding="utf-8").strip()
    return "Distill the coding session into valid JSON matching the delta.json schema."


# ---------------------------------------------------------------------------
# Stage 1: prepare -> write `.handoff/pending_brief.md` + `pending_meta.json`
# ---------------------------------------------------------------------------

def write_pending_brief(
    workspace_root: Path,
    state: Dict[str, Any],
    probe_data: Dict[str, Any],
    dehydrated: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Write `.handoff/pending_brief.md` (compact context for the Agent or external API)
    and `.handoff/pending_meta.json` (metadata reused by `assemble`).
    """
    ws = Path(workspace_root).resolve()
    hdir = handoff_dir(ws)
    hdir.mkdir(parents=True, exist_ok=True)
    ensure_git_exclude(ws)

    cur_round = int(state.get("current_round", 0))
    next_round = cur_round + 1
    mem = state.get("memory") or {}
    plan = state.get("plan") or {}
    pitfalls = state.get("pitfalls") or []
    git = probe_data.get("git") or {}
    stack = probe_data.get("tech_stack") or {}

    lines: List[str] = [
        f"# Pending Handoff Brief — Target Round {next_round}",
        "",
        f"- **Workspace**: `{ws}`",
        f"- **Previous Round**: `R{cur_round}` -> **Next Round**: `R{next_round}`",
        f"- **Git**: branch=`{git.get('branch') or 'N/A'}`, head=`{git.get('head_commit') or 'N/A'}`",
        f"- **Conversation**: `{dehydrated.get('conv_id') or 'manual'}` (steps={dehydrated.get('total_steps', 0)}, "
        f"compression={round(dehydrated.get('compression_ratio', 0.0) * 100, 1)}%, "
        f"~{dehydrated.get('dehydrated_tokens_est', 0)} tokens)",
        "",
    ]

    # Rolling transition instruction for the Agent
    if next_round == 1:
        lines.append("> **Rolling Rule (R1)**: First round. Write `round_hot` (<= 1,000 tok); set `promoted_warm: null` and `merged_cold: \"\"`.")
    elif next_round == 2:
        lines.append("> **Rolling Rule (R2)**: Compress Previous Hot (R1) into `promoted_warm` (<= 500 tok); keep `merged_cold: \"\"`; write new `round_hot` (<= 1,000 tok).")
    else:
        lines.append(
            f"> **Rolling Rule (R{next_round})**: Merge Previous Cold + Previous Warm into capped `merged_cold` (1-2 sentences/round, <= 450 tok); "
            "compress Previous Hot into `promoted_warm` (<= 500 tok); write new `round_hot` (<= 1,000 tok)."
        )
    lines.append("")

    # Previous working memory
    lines.append("## 1. Previous Working Memory (`state.json`)")
    lines.append(f"### Previous Cold\n{mem.get('cold') or '(empty)'}\n")
    lines.append(f"### Previous Warm\n{mem.get('warm') or '(empty)'}\n")
    lines.append(f"### Previous Hot\n{mem.get('hot') or '(empty)'}\n")

    lines.append("### Previous Plan")
    lines.append(f"- Completed: {json.dumps(plan.get('completed') or [], ensure_ascii=False)}")
    lines.append(f"- Current Task: {plan.get('current_task') or '(none)'}")
    lines.append(f"- Next Steps: {json.dumps(plan.get('next_steps') or [], ensure_ascii=False)}")
    lines.append("")

    # Existing pitfalls table (so model knows IDs for merge/retire without deleting sleeping items)
    lines.append("## 2. Existing Pitfalls Table (Active + Sleeping)")
    if pitfalls:
        for p in pitfalls:
            pin = "PINNED" if p.get("pinned") else "unpinned"
            files_s = ",".join(p.get("files") or []) if p.get("scope") == "file" else "*"
            lines.append(
                f"- `{p.get('id')}` | scope=`{p.get('scope')}` | files=`{files_s}` | {pin} | "
                f"last_active=R{p.get('last_active_round', '?')} | {p.get('rule', '')}"
            )
    else:
        lines.append("(none)")
    lines.append("")

    # Live env snapshot
    lines.append("## 3. Live Environment & Git Probe")
    if stack.get("stacks"):
        lines.append(f"- Tech Stack: {', '.join(stack['stacks'])}")
    if stack.get("commands"):
        cmd_s = "; ".join(f"{k}=`{v}`" for k, v in stack["commands"].items())
        lines.append(f"- Commands: {cmd_s}")
    if git.get("recent_commits"):
        lines.append("- Recent Commits:\n" + "\n".join(f"  - {c}" for c in git["recent_commits"]))
    if git.get("status_short"):
        lines.append("- Git Status:\n```text\n" + "\n".join(git["status_short"]) + "\n```")
    if git.get("diff_stat"):
        lines.append("- Diff Stat:\n```text\n" + git["diff_stat"] + "\n```")
    if probe_data.get("changed_files"):
        lines.append(f"- Changed Files: {', '.join(probe_data['changed_files'][:20])}")
    host_env = probe_data.get("host_env")
    if isinstance(host_env, dict) and host_env.get("active_items"):
        lines.append("- Persistent Host Env (auto-injected into Section 1 with independent <=500 tok budget; DO NOT duplicate in round_hot or pitfall_ops):")
        for item in (host_env.get("active_items") or [])[:12]:
            lines.append(f"  - {item.get('category', 'Env')}: {item.get('value', '')}")
    lines.append("")

    # Dehydrated conversation
    lines.append("## 4. Dehydrated Session Transcript")
    lines.append(dehydrated.get("text") or "(no transcript turns captured)")
    lines.append("")

    # Prompt & JSON output contract
    lines.append("## 5. Required `delta.json` Output Contract")
    lines.append("Write ONLY valid JSON to `.handoff/delta.json` following these rules:")
    lines.append("")
    lines.append(_load_prompt_template())
    lines.append("")

    brief_text = "\n".join(lines)
    brief_path = hdir / PENDING_BRIEF_NAME
    meta_path = hdir / PENDING_META_NAME

    atomic_write_text(brief_path, brief_text)

    meta = {
        "prepared_at": int(time.time()),
        "workspace_root": str(ws),
        "target_round": next_round,
        "conv_id": dehydrated.get("conv_id") or "",
        "last_step_index": int(dehydrated.get("last_step_index", -1)),
        "source_path": dehydrated.get("source_path") or "",
        "dehydration_metrics": {
            "raw_chars": dehydrated.get("raw_chars", 0),
            "dehydrated_chars": dehydrated.get("dehydrated_chars", 0),
            "raw_tokens_est": dehydrated.get("raw_tokens_est", 0),
            "dehydrated_tokens_est": dehydrated.get("dehydrated_tokens_est", 0),
            "compression_ratio": dehydrated.get("compression_ratio", 0.0),
            "budget_trimmed": bool(dehydrated.get("budget_trimmed", False)),
            "rounds_count": dehydrated.get("rounds_count", 0),
            "touched_files": dehydrated.get("touched_files") or [],
        },
        "probe_data": probe_data,
    }
    atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")

    return {
        "brief_path": str(brief_path),
        "meta_path": str(meta_path),
        "delta_path": str(hdir / DELTA_FILE_NAME),
        "brief_tokens_est": estimate_tokens(brief_text),
        "target_round": next_round,
        "dehydration_metrics": meta["dehydration_metrics"],
    }


def load_pending_meta(workspace_root: Path) -> Optional[Dict[str, Any]]:
    meta_path = handoff_dir(workspace_root) / PENDING_META_NAME
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Stage 2 (Optional Reserved): External OpenAI-compatible API switch
# ---------------------------------------------------------------------------

def has_external_api_config() -> bool:
    """Return True only when both HANDOFF_API_URL and HANDOFF_API_KEY env vars are set."""
    return bool(os.environ.get("HANDOFF_API_URL", "").strip() and os.environ.get("HANDOFF_API_KEY", "").strip())


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    s = (raw_text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start >= 0 and end > start:
        s = s[start : end + 1]
    parsed = json.loads(s)
    if not isinstance(parsed, dict):
        raise ValueError("Model response JSON is not an object")
    return parsed


def call_external_llm_api(
    brief_text: str,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    timeout: float = 60.0,
    retries: int = 1,
) -> Dict[str, Any]:
    """
    Optional reserved OpenAI-compatible API caller (e.g. DeepSeek / OpenAI).
    Activated ONLY when explicitly invoked with HANDOFF_API_URL + HANDOFF_API_KEY.
    Retries once on invalid JSON before raising.
    """
    url = (api_url or os.environ.get("HANDOFF_API_URL") or "").strip()
    key = (api_key or os.environ.get("HANDOFF_API_KEY") or "").strip()
    mdl = (model or os.environ.get("HANDOFF_API_MODEL") or "deepseek-chat").strip()
    if not url or not key:
        raise RuntimeError("HANDOFF_API_URL and HANDOFF_API_KEY must be set to use external API mode.")

    if not url.endswith("/chat/completions"):
        url = url.rstrip("/") + "/chat/completions"

    system_prompt = _load_prompt_template()
    payload = {
        "model": mdl,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": brief_text},
        ],
    }

    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body)
            content = data["choices"][0]["message"]["content"]
            return validate_delta( _extract_json_object(content) )
        except (urllib.error.URLError, json.JSONDecodeError, KeyError, IndexError, ValueError) as exc:
            last_err = exc
            if attempt >= retries:
                break
    raise RuntimeError(f"External LLM API call failed after {retries + 1} attempts: {last_err}")


def build_fallback_delta(state: Dict[str, Any], probe_data: Dict[str, Any], dehydrated: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic safe fallback delta if external API is unavailable or fails."""
    old_mem = state.get("memory") or {}
    old_plan = state.get("plan") or {}
    cur_round = int(state.get("current_round", 0))
    next_round = cur_round + 1
    changed = (probe_data.get("changed_files") or [])[:5]
    err = dehydrated.get("last_unresolved_error")
    err_note = f"\nUnresolved error ({err.get('source', '')}):\n{err.get('trace', '')[:600]}" if err else ""

    hot = (
        f"[CLI Fallback R{next_round}] Touched files: {', '.join(changed) if changed else 'none'}."
        f" Dehydrated turns: {dehydrated.get('rounds_count', 0)}.{err_note}"
    )
    promoted = old_mem.get("hot") or None if next_round >= 2 else None
    merged_cold = old_mem.get("cold") or ""
    if next_round >= 3 and old_mem.get("warm"):
        merged_cold = (merged_cold + "\n" + old_mem["warm"]).strip()

    return {
        "round_hot": hot,
        "promoted_warm": promoted,
        "merged_cold": merged_cold,
        "updated_plan": {
            "completed": list(old_plan.get("completed") or []),
            "current_task": old_plan.get("current_task") or "Continue from CLI fallback snapshot",
            "next_steps": list(old_plan.get("next_steps") or []),
        },
        "pitfall_ops": {"add": [], "merge": [], "retire": []},
        "focus_files": [{"path": p, "reason": "Recently modified"} for p in changed[:4]],
    }


# ---------------------------------------------------------------------------
# Stage 3: assemble -> validate delta, archive old Hot, roll 3 tiers & pitfalls
# ---------------------------------------------------------------------------

def validate_delta(delta: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and normalize `delta.json` produced by the Agent or external API."""
    if not isinstance(delta, dict):
        raise ValueError("delta.json root must be a JSON object")

    round_hot = str(delta.get("round_hot") or "").strip()
    if not round_hot:
        raise ValueError("delta.json missing non-empty 'round_hot'")

    promoted_raw = delta.get("promoted_warm")
    promoted_warm = str(promoted_raw).strip() if promoted_raw is not None and str(promoted_raw).strip() else None

    merged_cold = str(delta.get("merged_cold") or "").strip()

    raw_plan = delta.get("updated_plan") if isinstance(delta.get("updated_plan"), dict) else {}
    updated_plan = {
        "completed": [str(x).strip() for x in (raw_plan.get("completed") or []) if str(x).strip()],
        "current_task": str(raw_plan.get("current_task") or "").strip(),
        "next_steps": [str(x).strip() for x in (raw_plan.get("next_steps") or []) if str(x).strip()],
    }

    raw_ops = delta.get("pitfall_ops") if isinstance(delta.get("pitfall_ops"), dict) else {}
    pitfall_ops = {
        "add": list(raw_ops.get("add") or []),
        "merge": list(raw_ops.get("merge") or []),
        "retire": list(raw_ops.get("retire") or []),
    }

    focus_files: List[Dict[str, str]] = []
    seen_ff = set()
    for item in delta.get("focus_files") or []:
        if isinstance(item, dict) and item.get("path"):
            p = normalize_rel_path(str(item["path"]))
            if p and p not in seen_ff:
                seen_ff.add(p)
                focus_files.append({"path": p, "reason": str(item.get("reason") or "").strip()})
        elif isinstance(item, str) and item.strip():
            p = normalize_rel_path(item)
            if p and p not in seen_ff:
                seen_ff.add(p)
                focus_files.append({"path": p, "reason": ""})

    return {
        "round_hot": round_hot,
        "promoted_warm": promoted_warm,
        "merged_cold": merged_cold,
        "updated_plan": updated_plan,
        "pitfall_ops": pitfall_ops,
        "focus_files": focus_files,
    }


def _archive_round_hot(workspace_root: Path, round_num: int, state: Dict[str, Any]) -> Optional[Path]:
    old_hot = (state.get("memory") or {}).get("hot") or ""
    if not old_hot.strip() or round_num < 1:
        return None
    archive_dir = handoff_dir(workspace_root) / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    out_path = archive_dir / f"round_{round_num:02d}.md"
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    plan = state.get("plan") or {}
    content = "\n".join([
        f"# Round {round_num:02d} Archived Hot Memory",
        "",
        f"- **Archived At**: {ts}",
        f"- **Commit**: `{state.get('last_commit') or 'N/A'}`",
        f"- **Conversation**: `{state.get('last_conv_id') or 'N/A'}`",
        f"- **Task Snapshot**: {plan.get('current_task') or '(none)'}",
        "",
        "## Full Hot Summary",
        "",
        old_hot.strip(),
        "",
    ])
    atomic_write_text(out_path, content)
    return out_path


def apply_delta_and_roll(
    workspace_root: Path,
    state: Dict[str, Any],
    delta_raw: Dict[str, Any],
    probe_data: Dict[str, Any],
    conv_id: str = "",
    last_step_index: int = -1,
    ttl_rounds: int = pitfall_manager.DEFAULT_TTL_ROUNDS,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Execute deterministic 3-tier memory roll (R1 -> R2 -> R3+), archive old Hot,
    apply pitfall lifecycle ops & TTL archiving, and persist `.handoff/state.json`.
    """
    ws = Path(workspace_root).resolve()
    delta = validate_delta(delta_raw)

    old_round = int(state.get("current_round", 0))
    next_round = old_round + 1
    old_mem = state.get("memory") or {}
    old_cold = (old_mem.get("cold") or "").strip()
    old_warm = (old_mem.get("warm") or "").strip()
    old_hot = (old_mem.get("hot") or "").strip()

    archived_round_path: Optional[Path] = None
    if next_round >= 2 and old_hot and not dry_run:
        archived_round_path = _archive_round_hot(ws, old_round, state)

    if next_round == 1:
        new_cold = ""
        new_warm = ""
        new_hot = delta["round_hot"]
    elif next_round == 2:
        new_cold = ""
        new_warm = delta["promoted_warm"] or old_hot
        new_hot = delta["round_hot"]
    else:
        # R3+: merge old Cold + old Warm into capped Cold; demote old Hot to Warm; store new Hot
        if delta["merged_cold"]:
            new_cold = delta["merged_cold"]
        else:
            new_cold = "\n".join(x for x in (old_cold, old_warm) if x).strip()
        new_warm = delta["promoted_warm"] or old_hot
        new_hot = delta["round_hot"]

    # Deterministic pitfall lifecycle (match against focus_files U env_probe.changed_files)
    focus_paths = [f["path"] for f in delta["focus_files"]]
    changed_paths = list(probe_data.get("changed_files") or [])
    activation_paths = focus_paths + changed_paths

    updated_pitfalls, active_pitfalls, newly_archived, sleeping_count = pitfall_manager.apply_pitfall_ops(
        existing=state.get("pitfalls") or [],
        pitfall_ops=delta["pitfall_ops"],
        current_round=next_round,
        changed_and_focus_files=activation_paths,
        ttl_rounds=ttl_rounds,
    )

    pitfalls_archive_path = handoff_dir(ws) / "archive" / "pitfalls_archive.md"
    if newly_archived and not dry_run:
        pitfall_manager.append_pitfalls_archive(pitfalls_archive_path, newly_archived, next_round)

    git = probe_data.get("git") or {}
    new_state: Dict[str, Any] = {
        "version": 2,
        "workspace_root": str(ws),
        "current_round": next_round,
        "last_conv_id": conv_id or state.get("last_conv_id") or "",
        "last_step_index": last_step_index if last_step_index >= 0 else int(state.get("last_step_index", -1)),
        "last_commit": git.get("head_commit") or state.get("last_commit") or "",
        "updated_at": int(time.time()),
        "memory": {
            "cold": new_cold,
            "warm": new_warm,
            "hot": new_hot,
        },
        "plan": delta["updated_plan"],
        "pitfalls": updated_pitfalls,
        "focus_files": delta["focus_files"],
    }

    if not dry_run:
        save_state(ws, new_state)

    return {
        "state": new_state,
        "active_pitfalls": active_pitfalls,
        "sleeping_pitfalls_count": sleeping_count,
        "newly_archived_pitfalls": newly_archived,
        "archived_round_path": str(archived_round_path) if archived_round_path else "",
        "pitfalls_archive_path": str(pitfalls_archive_path) if newly_archived else "",
    }
