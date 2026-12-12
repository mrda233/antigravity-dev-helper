# -*- coding: utf-8 -*-
"""
Module D: Scoped pitfall lifecycle engine.

Enforces all four anti-bloat rules deterministically:
  1. Incremental `add` / `merge` / `retire` merge without clobbering sleeping `file` pitfalls or `pinned` flags.
  2. `global` (hard cap 4, always injected) vs `file` (dormant 0 tokens until relative path/prefix matches
     `focus_files ∪ env_probe.changed_files`).
  3. 4-round TTL auto-archiving: unpinned items with `current_round - last_active_round >= ttl_rounds`
     are moved from state.json to `.handoff/archive/pitfalls_archive.md`.
  4. Hard injection cap: <= 8 active pitfalls total and <= 350 tokens in HANDOFF.md.
"""

from __future__ import annotations

import copy
import datetime
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .token_utils import estimate_tokens, normalize_rel_path

MAX_GLOBAL_PITFALLS = 4
MAX_ACTIVE_PITFALLS = 8
MAX_PITFALL_SECTION_TOKENS = 350
DEFAULT_TTL_ROUNDS = 4

_ID_NUM_RE = re.compile(r"^p_(\d+)$", re.I)


def _norm_files(files: Iterable[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for f in files or []:
        n = normalize_rel_path(str(f))
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _norm_rule_key(rule: str) -> str:
    return re.sub(r"\s+", " ", (rule or "").strip()).lower()


def _next_pitfall_id(existing: List[Dict[str, Any]], used_ids: Set[str]) -> str:
    max_num = 0
    for item in existing:
        m = _ID_NUM_RE.match(str(item.get("id") or ""))
        if m:
            max_num = max(max_num, int(m.group(1)))
    for uid in used_ids:
        m = _ID_NUM_RE.match(uid)
        if m:
            max_num = max(max_num, int(m.group(1)))
    cand = max_num + 1
    while f"p_{cand:02d}" in used_ids:
        cand += 1
    new_id = f"p_{cand:02d}"
    used_ids.add(new_id)
    return new_id


def _path_matches_any(rule_files: List[str], targets: Set[str]) -> bool:
    """Deterministic relative path or directory-prefix matching (zero vector search)."""
    if not rule_files or not targets:
        return False
    for rf in rule_files:
        rf_clean = rf.rstrip("/")
        if not rf_clean:
            continue
        is_dir_prefix = rf.endswith("/")
        for tgt in targets:
            if not is_dir_prefix and tgt == rf_clean:
                return True
            if tgt.startswith(rf_clean + "/"):
                return True
            if is_dir_prefix and tgt == rf_clean:
                return True
    return False


def format_pitfall_line(p: Dict[str, Any]) -> str:
    pin_badge = "[PIN] " if p.get("pinned") else ""
    scope = p.get("scope", "file")
    if scope == "global":
        tag = "[global]"
    else:
        files = p.get("files") or []
        tag = f"[file: {', '.join(files[:3])}]" if files else "[file]"
    return f"- **{p.get('id', '?')}** {pin_badge}{tag}: {p.get('rule', '').strip()}"


def select_active_pitfalls(
    pitfalls: List[Dict[str, Any]],
    changed_and_focus_files: Iterable[str],
    max_global: int = MAX_GLOBAL_PITFALLS,
    max_total: int = MAX_ACTIVE_PITFALLS,
    max_tokens: int = MAX_PITFALL_SECTION_TOKENS,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Deterministically choose which pitfalls get injected into HANDOFF.md:
      - Up to `max_global` global items (pinned first, then most recently active)
      - Path-matched `file` items (pinned first, then most recently active), up to `max_total`
      - Enforce `<= max_tokens` by dropping lowest-priority non-pinned file items first.

    Returns:
      (active_pitfalls, sleeping_file_count)
    """
    targets = set(_norm_files(changed_and_focus_files))

    globals_list = [p for p in pitfalls if p.get("scope") == "global"]
    file_list = [p for p in pitfalls if p.get("scope") != "global"]

    globals_list.sort(
        key=lambda p: (bool(p.get("pinned")), int(p.get("last_active_round", 0)), int(p.get("created_round", 0))),
        reverse=True,
    )
    selected_globals = globals_list[:max_global]

    matched_files = [p for p in file_list if _path_matches_any(p.get("files") or [], targets)]
    sleeping_count = len(file_list) - len(matched_files)

    matched_files.sort(
        key=lambda p: (bool(p.get("pinned")), int(p.get("last_active_round", 0)), int(p.get("created_round", 0))),
        reverse=True,
    )
    remaining_slots = max(0, max_total - len(selected_globals))
    selected = selected_globals + matched_files[:remaining_slots]

    # Enforce hard token budget (<= 350 tokens)
    def _section_tokens(items: List[Dict[str, Any]]) -> int:
        if not items:
            return 0
        return estimate_tokens("\n".join(format_pitfall_line(x) for x in items))

    while len(selected) > 1 and _section_tokens(selected) > max_tokens:
        # Drop lowest-priority unpinned file item first, then lowest-priority unpinned global, then last item
        drop_idx = -1
        for i in range(len(selected) - 1, -1, -1):
            if selected[i].get("scope") != "global" and not selected[i].get("pinned"):
                drop_idx = i
                break
        if drop_idx < 0:
            for i in range(len(selected) - 1, -1, -1):
                if not selected[i].get("pinned"):
                    drop_idx = i
                    break
        if drop_idx < 0:
            drop_idx = len(selected) - 1
        selected.pop(drop_idx)

    return selected, sleeping_count


def apply_pitfall_ops(
    existing: List[Dict[str, Any]],
    pitfall_ops: Optional[Dict[str, Any]],
    current_round: int,
    changed_and_focus_files: Iterable[str],
    ttl_rounds: int = DEFAULT_TTL_ROUNDS,
    allow_retire_pinned: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], int]:
    """
    Apply incremental `pitfall_ops` (`retire` -> `merge` -> `add`), enforce global cap (4),
    activate matched `file` pitfalls (refreshing `last_active_round`), and auto-archive
    unpinned items inactive for `>= ttl_rounds`.

    Returns:
      (updated_pitfalls, active_for_handoff, newly_archived, sleeping_file_count)
    """
    ops = pitfall_ops if isinstance(pitfall_ops, dict) else {}
    items: List[Dict[str, Any]] = [copy.deepcopy(p) for p in (existing or []) if isinstance(p, dict)]
    for p in items:
        p["scope"] = "global" if p.get("scope") == "global" else "file"
        p["files"] = [] if p["scope"] == "global" else _norm_files(p.get("files") or [])
        p["pinned"] = bool(p.get("pinned", False))
        p["created_round"] = int(p.get("created_round", max(1, current_round)))
        p["last_active_round"] = int(p.get("last_active_round", p["created_round"]))

    used_ids: Set[str] = {str(p.get("id")) for p in items if p.get("id")}
    newly_archived: List[Dict[str, Any]] = []

    def _archive_item(item: Dict[str, Any], reason: str) -> None:
        rec = copy.deepcopy(item)
        rec["archived_round"] = current_round
        rec["archive_reason"] = reason or "retired"
        newly_archived.append(rec)

    # 1. RETIRE (protect pinned items unless explicitly allowed via manual CLI)
    retire_ops = ops.get("retire") or []
    retire_map: Dict[str, str] = {}
    for op in retire_ops:
        if isinstance(op, dict) and op.get("id"):
            retire_map[str(op["id"]).strip()] = str(op.get("reason") or "Retired by model").strip()

    if retire_map:
        kept: List[Dict[str, Any]] = []
        for p in items:
            pid = str(p.get("id") or "")
            if pid in retire_map and (allow_retire_pinned or not p.get("pinned")):
                _archive_item(p, retire_map[pid])
            else:
                kept.append(p)
        items = kept

    # 2. MERGE
    for op in ops.get("merge") or []:
        if not isinstance(op, dict):
            continue
        replace_ids = {str(x).strip() for x in (op.get("replace_ids") or []) if str(x).strip()}
        rule = str(op.get("rule") or "").strip()
        if not replace_ids or not rule:
            continue
        matched = [p for p in items if str(p.get("id") or "") in replace_ids]
        if not matched:
            continue
        items = [p for p in items if str(p.get("id") or "") not in replace_ids]
        scope = "global" if op.get("scope") == "global" else "file"
        files = [] if scope == "global" else _norm_files(
            op.get("files") or [f for m in matched for f in (m.get("files") or [])]
        )
        merged_id = str(matched[0].get("id") or _next_pitfall_id(items, used_ids))
        items.append({
            "id": merged_id,
            "scope": scope,
            "files": files,
            "rule": rule,
            "pinned": any(bool(m.get("pinned")) for m in matched),
            "created_round": min(int(m.get("created_round", current_round)) for m in matched),
            "last_active_round": current_round,
        })

    # 3. ADD (deduplicate against existing rule texts)
    existing_rule_keys = {_norm_rule_key(p.get("rule", "")) for p in items}
    for op in ops.get("add") or []:
        if not isinstance(op, dict):
            continue
        rule = str(op.get("rule") or "").strip()
        if not rule:
            continue
        rk = _norm_rule_key(rule)
        if rk in existing_rule_keys:
            continue
        scope = "global" if op.get("scope") == "global" else "file"
        files = [] if scope == "global" else _norm_files(op.get("files") or [])
        if scope == "file" and not files:
            # Guard: a file-scoped pitfall without paths can never match; promote only if valid, else skip
            continue
        pid = _next_pitfall_id(items, used_ids)
        items.append({
            "id": pid,
            "scope": scope,
            "files": files,
            "rule": rule,
            "pinned": False,
            "created_round": current_round,
            "last_active_round": current_round,
        })
        existing_rule_keys.add(rk)

    # 4. Enforce global hard cap (MAX_GLOBAL_PITFALLS = 4) via One-In, One-Out
    globals_now = [p for p in items if p["scope"] == "global"]
    if len(globals_now) > MAX_GLOBAL_PITFALLS:
        unpinned_globals = sorted(
            [p for p in globals_now if not p["pinned"]],
            key=lambda p: (p["last_active_round"], p["created_round"], p["id"]),
        )
        excess = len(globals_now) - MAX_GLOBAL_PITFALLS
        to_evict = {p["id"] for p in unpinned_globals[:excess]}
        if to_evict:
            kept = []
            for p in items:
                if p["id"] in to_evict:
                    _archive_item(p, f"Global pitfall cap ({MAX_GLOBAL_PITFALLS}) exceeded; oldest unpinned archived.")
                else:
                    kept.append(p)
            items = kept

    # 5. Deterministic activation & last_active_round refresh
    targets = set(_norm_files(changed_and_focus_files))
    for p in items:
        if p["scope"] == "global":
            p["last_active_round"] = current_round
        elif _path_matches_any(p.get("files") or [], targets):
            p["last_active_round"] = current_round

    # 6. TTL Auto-Archiving (current_round - last_active_round >= ttl_rounds, exempt if pinned)
    surviving: List[Dict[str, Any]] = []
    for p in items:
        inactive_rounds = current_round - int(p.get("last_active_round", current_round))
        if not p.get("pinned") and inactive_rounds >= ttl_rounds:
            _archive_item(
                p,
                f"Auto-archived after {inactive_rounds} inactive rounds (TTL={ttl_rounds}, last active R{p['last_active_round']}).",
            )
        else:
            surviving.append(p)

    # 7. Select active items for HANDOFF.md
    active_for_handoff, sleeping_count = select_active_pitfalls(surviving, targets)
    return surviving, active_for_handoff, newly_archived, sleeping_count


def append_pitfalls_archive(archive_path: Path, newly_archived: List[Dict[str, Any]], current_round: int) -> None:
    """Append retired / TTL-expired pitfalls to `.handoff/archive/pitfalls_archive.md`."""
    if not newly_archived:
        return
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    header_needed = not archive_path.is_file() or archive_path.stat().st_size == 0
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    lines: List[str] = []
    if header_needed:
        lines.append("# Pitfalls Archive")
        lines.append("")
        lines.append("> Retired or TTL-expired pitfalls moved out of active `.handoff/state.json`.")
        lines.append("")

    lines.append(f"## Archived at Round {current_round} ({ts})")
    for p in newly_archived:
        scope = p.get("scope", "file")
        files_str = f" ({', '.join(p.get('files') or [])})" if scope == "file" and p.get("files") else ""
        reason = p.get("archive_reason") or "retired"
        lines.append(
            f"- **{p.get('id', '?')}** `[{scope}{files_str}]` (R{p.get('created_round', '?')}..R{p.get('last_active_round', '?')}): "
            f"{p.get('rule', '').strip()} — *Reason: {reason}*"
        )
    lines.append("")

    with open(archive_path, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
