# -*- coding: utf-8 -*-
"""
Module B: Antigravity coding-session transcript reader & dehydrator.

Pure Python 3 standard library.
Read-only reference-aligned with antigravity-roleplay-helper/scripts/adapters.py for
Antigravity native log reading (transcript_full.jsonl / transcript.jsonl / .db + protobuf
metadata) and system/thinking tag stripping, specialized for coding sessions:
  - Pairs PLANNER_RESPONSE tool_calls with subsequent GENERIC tool outputs
  - Folds bulky tool outputs (read_file, grep, list_dir, passing builds) to 1-line stubs
  - Strips thinking/reasoning blocks & system prompt boilerplate
  - Preserves user instructions verbatim, agent decisions/edits, and last unresolved error (<= 30 lines)
  - Hard input budget gate <= 28,000 tokens (folds middle resolved rounds first)
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .token_utils import estimate_tokens, normalize_rel_path, truncate_to_token_budget

BASE_DIR = Path.home() / ".gemini"
ANTIGRAVITY_DATA_DIR = Path(
    os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or (BASE_DIR / "antigravity")
)
BRAIN_DIR = ANTIGRAVITY_DATA_DIR / "brain"
CONVERSATIONS_DIR = ANTIGRAVITY_DATA_DIR / "conversations"
PROJECTS_DIR = BASE_DIR / "config" / "projects"
PB_PATH = ANTIGRAVITY_DATA_DIR / "agyhub_summaries_proto.pb"

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

SYSTEM_LOG_LINE_PATTERNS = [
    re.compile(r"^\s*Created At:\s*\d{4}-\d{2}-\d{2}T.*$"),
    re.compile(r"^\s*Completed At:\s*\d{4}-\d{2}-\d{2}T.*$"),
    re.compile(r"^\s*Task id\s+\"[^\"]+\"\s+finished.*$", re.I),
    re.compile(r"^\s*Log:\s*file:///.*$", re.I),
]

NOISE_TOOLS = {
    "update_steps",
    "update_focus",
    "manage_task",
    "list_plugin_accounts",
}

READ_TOOLS = {
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "read_resource",
}

EDIT_TOOLS = {
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}

SEARCH_TOOLS = {
    "grep_search",
    "grep",
    "find_by_name",
    "list_dir",
    "list_resources",
    "search_web",
}

CMD_TOOLS = {
    "run_command",
    "command_status",
}

ERROR_MARKER_RE = re.compile(
    r"(?:Traceback \(most recent call last\)|^ERROR\b|^FAIL(?:ED)?\b|Exception:|Error:|fatal:|AssertionError|SyntaxError|TypeError|ModuleNotFoundError|Command exited with code [1-9])",
    re.I | re.M,
)


# ---------------------------------------------------------------------------
# Protobuf metadata & native conversation discovery
# ---------------------------------------------------------------------------

def _decode_varint(buf: bytes, offset: int) -> Tuple[int, int]:
    result = 0
    shift = 0
    while offset < len(buf):
        b = buf[offset]
        offset += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not (b & 0x80):
            break
    return result, offset


def _parse_protobuf(buf: bytes, offset: int = 0, limit: Optional[int] = None) -> Dict[int, List[Any]]:
    if limit is None:
        limit = len(buf)
    fields: Dict[int, List[Any]] = {}
    while offset < limit:
        tag_wire, offset = _decode_varint(buf, offset)
        if offset > limit:
            break
        wire_type = tag_wire & 0x07
        field_num = tag_wire >> 3
        if wire_type == 0:
            val, offset = _decode_varint(buf, offset)
            fields.setdefault(field_num, []).append(val)
        elif wire_type == 1:
            offset += 8
        elif wire_type == 2:
            length, offset = _decode_varint(buf, offset)
            val = buf[offset : offset + length]
            offset += length
            fields.setdefault(field_num, []).append(val)
        elif wire_type == 5:
            offset += 4
        else:
            break
    return fields


def load_pb_summaries() -> Dict[str, Dict[str, Any]]:
    if not PB_PATH.is_file():
        return {}
    try:
        pb_data = PB_PATH.read_bytes()
    except Exception:
        return {}

    summaries: Dict[str, Dict[str, Any]] = {}
    root = _parse_protobuf(pb_data)
    for block in root.get(1, []):
        if not isinstance(block, bytes):
            continue
        try:
            entry = _parse_protobuf(block)
            if 1 not in entry or not isinstance(entry[1][0], bytes):
                continue
            cid = entry[1][0].decode("ascii", errors="ignore").strip().lower()
            if not UUID_RE.match(cid):
                continue
            title = ""
            project_id = None
            if 2 in entry and isinstance(entry[2][0], bytes):
                sub = _parse_protobuf(entry[2][0])
                if 1 in sub and isinstance(sub[1][0], bytes):
                    title = sub[1][0].decode("utf-8", errors="ignore").strip()
                if 4 in sub and isinstance(sub[4][0], bytes):
                    cand = sub[4][0].decode("ascii", errors="ignore").strip().lower()
                    if UUID_RE.match(cand):
                        project_id = cand
            summaries[cid] = {"title": title, "project_id": project_id}
        except Exception:
            continue
    return summaries


def discover_conversations(search_query: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """Return sorted list of local Antigravity conversations (newest first)."""
    pb_summaries = load_pb_summaries()
    all_cids = set()

    if CONVERSATIONS_DIR.is_dir():
        try:
            for p in CONVERSATIONS_DIR.iterdir():
                if p.suffix == ".db" and UUID_RE.match(p.stem.lower()):
                    all_cids.add(p.stem.lower())
        except Exception:
            pass

    if BRAIN_DIR.is_dir():
        try:
            for p in BRAIN_DIR.iterdir():
                cid = p.name.lower()
                if not p.is_dir() or not UUID_RE.match(cid):
                    continue
                logs_dir = p / ".system_generated" / "logs"
                for fn in ("transcript_full.jsonl", "transcript.jsonl"):
                    try:
                        if (logs_dir / fn).is_file():
                            all_cids.add(cid)
                            break
                    except Exception:
                        continue
        except Exception:
            pass

    q = (search_query or "").strip().lower()
    rows: List[Dict[str, Any]] = []
    for cid in all_cids:
        meta = pb_summaries.get(cid, {})
        title = (meta.get("title") or "").strip() or "(Untitled)"
        if q and q not in title.lower() and q not in cid:
            continue
        mtime = 0.0
        for p in (
            BRAIN_DIR / cid / ".system_generated" / "logs" / "transcript_full.jsonl",
            BRAIN_DIR / cid / ".system_generated" / "logs" / "transcript.jsonl",
            CONVERSATIONS_DIR / f"{cid}.db",
        ):
            try:
                if p.is_file():
                    mtime = max(mtime, p.stat().st_mtime)
            except Exception:
                continue
        updated = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M") if mtime > 0 else "Unknown"
        rows.append({"id": cid, "title": title, "updated": updated, "mtime": mtime})

    rows.sort(key=lambda r: r["mtime"], reverse=True)
    return rows[:limit]


def resolve_transcript_path(conv_id: Optional[str] = None, prefer_full: bool = True) -> Optional[Path]:
    """
    Locate transcript_full.jsonl or transcript.jsonl for a conversation UUID.
    Falls back to ANTIGRAVITY_CONVERSATION_ID env var if conv_id is omitted.
    """
    cid = (conv_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip().lower()
    if not cid:
        return None
    logs_dir = BRAIN_DIR / cid / ".system_generated" / "logs"
    candidates = (
        ("transcript_full.jsonl", "transcript.jsonl")
        if prefer_full
        else ("transcript.jsonl", "transcript_full.jsonl")
    )
    for name in candidates:
        p = logs_dir / name
        try:
            if p.is_file():
                return p
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Text cleaning & code-block compaction
# ---------------------------------------------------------------------------

def clean_text(text: str, strip_think: bool = True) -> str:
    """Strip <think>/<thought> blocks, system wrappers, and noisy metadata tags."""
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")

    if strip_think:
        for tag in ("think", "thought", "thinking", "reasoning"):
            s = re.sub(r"<" + tag + r"\b[^>]*>.*?</" + tag + r">", "", s, flags=re.DOTALL | re.I)
        s = re.sub(r"<think\b[^>]*>.*$", "", s, flags=re.DOTALL | re.I)
        s = re.sub(
            r"<details\b[^>]*>\s*<summary\b[^>]*>\s*(?:Thought|Thinking|思考过程|思考)[^<]*</summary>.*?</details>",
            "",
            s,
            flags=re.DOTALL | re.I,
        )

    for tag in (
        "SYSTEM_MESSAGE",
        "ADDITIONAL_METADATA",
        "USER_SETTINGS_CHANGE",
        "EPHEMERAL_MESSAGE",
        "user_information",
    ):
        s = re.sub(r"<" + tag + r"\b[^>]*>.*?</" + tag + r">", "", s, flags=re.DOTALL | re.I)

    s = re.sub(r"</?USER_REQUEST>", "", s, flags=re.I)
    s = re.sub(r"<RULE\[[^\]]*\]>.*?</RULE\[[^\]]*\]>", "", s, flags=re.DOTALL | re.I)

    kept = []
    for ln in s.split("\n"):
        if any(pat.match(ln) for pat in SYSTEM_LOG_LINE_PATTERNS):
            continue
        kept.append(ln)
    s = "\n".join(kept)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _compact_large_code_fences(text: str, max_fence_lines: int = 24) -> str:
    """Fold very long fenced code blocks inside assistant prose while preserving explanation."""
    def _repl(match: re.Match) -> str:
        lang = (match.group(1) or "").strip()
        body = match.group(2)
        lines = body.splitlines()
        if len(lines) <= max_fence_lines:
            return match.group(0)
        head = "\n".join(lines[:6])
        return f"```{lang}\n{head}\n... [CODE BLOCK folded: {len(lines)} lines total]\n```"

    return re.sub(r"```([^\n`]*)\n(.*?)```", _repl, text, flags=re.DOTALL)


def _cap_huge_user_paste(text: str, max_chars: int = 3200) -> str:
    """Keep user instructions verbatim; only cap colossal pasted dumps while preserving head+tail."""
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.65)
    tail_len = max_chars - head_len
    omitted = len(text) - max_chars
    return f"{text[:head_len].rstrip()}\n\n... [user paste truncated: {omitted} chars omitted] ...\n\n{text[-tail_len:].lstrip()}"


# ---------------------------------------------------------------------------
# Tool call + GENERIC result folding
# ---------------------------------------------------------------------------

def _unquote_arg(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                parsed = json.loads(s)
                if isinstance(parsed, str):
                    return parsed
            except Exception:
                pass
        return s
    return str(val)


def _short_path(raw_path: str, workspace_root: Optional[Path] = None) -> str:
    if not raw_path:
        return "?"
    norm = normalize_rel_path(raw_path, workspace_root=workspace_root)
    if re.match(r"^[A-Za-z]:/", norm) or norm.startswith("/"):
        parts = [p for p in norm.split("/") if p]
        return "/".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else norm)
    return norm


def _extract_error_tail(output: str, max_lines: int = 30) -> str:
    cleaned = clean_text(output, strip_think=False)
    lines = [ln.rstrip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return ""
    anchor = -1
    for i, ln in enumerate(lines):
        if re.search(r"Traceback \(most recent call last\)|^FAIL:|^ERROR:|Command exited with code [1-9]", ln, re.I):
            anchor = i
    if anchor >= 0 and len(lines) - anchor <= max_lines + 10:
        selected = lines[anchor : anchor + max_lines]
    else:
        selected = lines[-max_lines:]
    return "\n".join(selected)


def _fold_tool_invocation(
    tool_name: str,
    args: Dict[str, Any],
    result_text: str,
    workspace_root: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    """
    Fold one (tool_call, tool_result) pair into a single-line stub.

    Returns:
      (stub_line_or_None, touched_rel_path_or_None, error_event_or_None)
    """
    name = (tool_name or "").strip()
    if name in NOISE_TOOLS:
        return None, None, None

    res_clean = clean_text(result_text or "", strip_think=False)
    res_lines = res_clean.splitlines()

    if name in READ_TOOLS:
        raw_path = _unquote_arg(args.get("Path") or args.get("AbsolutePath") or args.get("Uri") or "")
        sp = _short_path(raw_path, workspace_root)
        m_lines = re.search(r"Showing lines \d+-\d+ of (\d+)", res_clean)
        line_cnt = int(m_lines.group(1)) if m_lines else len(res_lines)
        return f"[READ {sp} ({line_cnt} lines)]", None, None

    if name in EDIT_TOOLS:
        raw_path = _unquote_arg(args.get("Path") or args.get("TargetFile") or "")
        sp = _short_path(raw_path, workspace_root)
        failed = bool(re.search(r"\b(?:error|failed|not found)\b", res_clean[:300], re.I))
        verb = "WRITE" if "write" in name else "EDIT"
        status = "FAILED" if failed else "ok"
        err = {"source": f"{name} {sp}", "trace": _extract_error_tail(res_clean, 20)} if failed else None
        return f"[{verb} {sp} -> {status}]", (sp if not failed else None), err

    if name in SEARCH_TOOLS:
        q = _unquote_arg(args.get("query") or args.get("Query") or args.get("Pattern") or args.get("DirectoryPath") or "")
        q_short = (q[:48] + "...") if len(q) > 48 else q
        return f"[SEARCH {name}({q_short}) -> {len(res_lines)} lines]", None, None

    if name in CMD_TOOLS:
        summary = _unquote_arg(args.get("toolSummary") or "")
        cmd_raw = _unquote_arg(args.get("CommandLine") or "")
        label = summary or (cmd_raw[:64] + ("..." if len(cmd_raw) > 64 else "")) or "command"

        m_rc = re.search(r"Command exited with code\s+(-?\d+)", res_clean)
        rc = int(m_rc.group(1)) if m_rc else None
        has_err = (rc is not None and rc != 0) or (rc is None and bool(ERROR_MARKER_RE.search(res_clean)))

        m_test = re.search(r"(Ran \d+ tests? in [0-9.]+s.*|\d+ passed(?:, \d+ failed)?)", res_clean)
        extra = f" | {m_test.group(1).strip()}" if m_test else ""

        if has_err:
            code_str = f"exit {rc}" if rc is not None else "error"
            stub = f"[CMD {label} -> FAILED ({code_str}){extra}]"
            return stub, None, {"source": label, "cmd": cmd_raw[:120], "trace": _extract_error_tail(res_clean, 30)}
        else:
            code_str = f"exit {rc}" if rc is not None else "ok"
            stub = f"[CMD {label} -> OK ({code_str}){extra}]"
            return stub, None, {"resolved_by": label}

    return f"[TOOL {name} -> {len(res_clean)} chars]", None, None


# ---------------------------------------------------------------------------
# JSONL & SQLite Readers
# ---------------------------------------------------------------------------

def _read_jsonl_steps(path: Path, after_step: int = -1) -> Tuple[List[Dict[str, Any]], int, int]:
    steps: List[Dict[str, Any]] = []
    raw_chars = 0
    max_step = after_step

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for idx, line in enumerate(f):
            if not line.strip():
                continue
            raw_chars += len(line)
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            step_idx = obj.get("step_index")
            if not isinstance(step_idx, int):
                step_idx = idx
            if step_idx <= after_step:
                continue
            max_step = max(max_step, step_idx)
            steps.append(obj)

    return steps, raw_chars, max_step


def _read_sqlite_fallback(db_path: Path) -> Tuple[List[Dict[str, Any]], int, int]:
    """Fallback reader for Antigravity conversations/<cid>.db if transcript JSONL is absent."""
    if not db_path.is_file():
        return [], 0, -1
    steps: List[Dict[str, Any]] = []
    raw_chars = 0
    max_step = -1
    try:
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("SELECT idx, step_type, step_payload FROM steps ORDER BY CAST(idx AS INTEGER) ASC")
        rows = cur.fetchall()
        conn.close()
    except Exception:
        return [], 0, -1

    for idx, stype, payload in rows:
        if not payload:
            continue
        raw_chars += len(payload)
        s_idx = int(idx)
        max_step = max(max_step, s_idx)
        fields = _parse_protobuf(payload)
        stype_int = int(stype)
        if stype_int == 14 and 19 in fields:
            text = ""
            for f19 in fields[19]:
                sub = _parse_protobuf(f19)
                if 2 in sub and isinstance(sub[2][0], bytes):
                    text = sub[2][0].decode("utf-8", errors="ignore")
                    break
                if 3 in sub and isinstance(sub[3][0], bytes):
                    sub3 = _parse_protobuf(sub[3][0])
                    if 1 in sub3 and isinstance(sub3[1][0], bytes):
                        text = sub3[1][0].decode("utf-8", errors="ignore")
                        break
            if text.strip():
                steps.append({
                    "step_index": s_idx,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": text,
                })
        elif stype_int == 15 and 20 in fields:
            text = ""
            for f20 in fields[20]:
                sub = _parse_protobuf(f20)
                if 1 in sub and isinstance(sub[1][0], bytes):
                    text = sub[1][0].decode("utf-8", errors="ignore")
                elif 8 in sub and isinstance(sub[8][0], bytes):
                    text = sub[8][0].decode("utf-8", errors="ignore")
                if text.strip():
                    break
            if text.strip():
                steps.append({
                    "step_index": s_idx,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "content": text,
                    "tool_calls": [],
                })
    return steps, raw_chars, max_step


# ---------------------------------------------------------------------------
# Main Dehydration Pipeline
# ---------------------------------------------------------------------------

def _group_and_dehydrate_steps(
    steps: List[Dict[str, Any]],
    workspace_root: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], List[str], Optional[Dict[str, Any]]]:
    rounds: List[Dict[str, Any]] = []
    cur_round: Optional[Dict[str, Any]] = None
    pending_tools: List[Dict[str, Any]] = []
    touched_files: List[str] = []
    seen_touched = set()
    last_unresolved_error: Optional[Dict[str, Any]] = None

    def _ensure_round() -> Dict[str, Any]:
        nonlocal cur_round
        if cur_round is None:
            cur_round = {"round_idx": len(rounds) + 1, "user": "", "actions": [], "assistant": []}
            rounds.append(cur_round)
        return cur_round

    for step in steps:
        tp = step.get("type")
        src = step.get("source")

        if tp == "USER_INPUT" and src == "USER_EXPLICIT":
            pending_tools.clear()
            raw = step.get("content") or ""
            m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, flags=re.DOTALL)
            req = m.group(1).strip() if m else raw
            cleaned = clean_text(req, strip_think=True)
            if cleaned:
                cur_round = {
                    "round_idx": len(rounds) + 1,
                    "user": _cap_huge_user_paste(cleaned),
                    "actions": [],
                    "assistant": [],
                }
                rounds.append(cur_round)

        elif tp == "PLANNER_RESPONSE" and src == "MODEL":
            r = _ensure_round()
            for pt in pending_tools:
                stub, tf, _ = _fold_tool_invocation(pt.get("name", ""), pt.get("args") or {}, "", workspace_root)
                if stub:
                    r["actions"].append(stub)
                if tf and tf not in seen_touched:
                    seen_touched.add(tf)
                    touched_files.append(tf)
            pending_tools.clear()

            raw_resp = step.get("content") or ""
            cleaned_resp = clean_text(raw_resp, strip_think=True)
            if cleaned_resp:
                r["assistant"].append(_compact_large_code_fences(cleaned_resp))

            tcs = step.get("tool_calls") or []
            if isinstance(tcs, list):
                for tc in tcs:
                    if isinstance(tc, dict):
                        pending_tools.append(tc)

        elif tp == "GENERIC" and src == "MODEL":
            r = _ensure_round()
            res_text = step.get("content") or ""
            if pending_tools:
                tc = pending_tools.pop(0)
                stub, tf, err_ev = _fold_tool_invocation(
                    tc.get("name", ""),
                    tc.get("args") or {},
                    res_text,
                    workspace_root,
                )
                if stub:
                    r["actions"].append(stub)
                if tf and tf not in seen_touched:
                    seen_touched.add(tf)
                    touched_files.append(tf)
                if err_ev:
                    if "trace" in err_ev:
                        last_unresolved_error = err_ev
                    elif "resolved_by" in err_ev and last_unresolved_error is not None:
                        last_unresolved_error = None
            else:
                cleaned_g = clean_text(res_text, strip_think=False)
                if ERROR_MARKER_RE.search(cleaned_g):
                    last_unresolved_error = {
                        "source": "background/tool output",
                        "trace": _extract_error_tail(cleaned_g, 30),
                    }
                    r["actions"].append("[TOOL_OUT -> ERROR captured]")

    if pending_tools and cur_round is not None:
        for pt in pending_tools:
            stub, tf, _ = _fold_tool_invocation(pt.get("name", ""), pt.get("args") or {}, "", workspace_root)
            if stub:
                cur_round["actions"].append(stub)
            if tf and tf not in seen_touched:
                seen_touched.add(tf)
                touched_files.append(tf)

    return rounds, touched_files, last_unresolved_error


def _render_round(r: Dict[str, Any], ultra_compact: bool = False) -> str:
    parts = [f"### Turn {r['round_idx']}"]
    if r["user"]:
        if ultra_compact:
            first_line = r["user"].splitlines()[0][:180]
            parts.append(f"USER: {first_line}" + ("..." if len(r["user"]) > 180 else ""))
        else:
            parts.append(f"USER:\n{r['user']}")
    if r["actions"]:
        if ultra_compact:
            parts.append(f"TOOLS: {len(r['actions'])} calls (middle turn folded)")
        else:
            compact_actions: List[str] = []
            for act in r["actions"]:
                if compact_actions and compact_actions[-1] == act:
                    continue
                compact_actions.append(act)
            parts.append("TOOLS:\n" + "\n".join(f"- {a}" for a in compact_actions))
    if r["assistant"]:
        joined = "\n\n".join(r["assistant"])
        if ultra_compact:
            summary_line = re.sub(r"\s+", " ", joined)[:220]
            parts.append(f"ASSISTANT: {summary_line}" + ("..." if len(joined) > 220 else ""))
        else:
            parts.append(f"ASSISTANT:\n{joined}")
    return "\n".join(parts)


def _apply_budget_gate(
    rounds: List[Dict[str, Any]],
    error_block: str,
    max_tokens: int,
) -> Tuple[str, bool]:
    rendered = [_render_round(r, ultra_compact=False) for r in rounds]
    full_text = "\n\n".join(rendered) + error_block
    if estimate_tokens(full_text) <= max_tokens:
        return full_text.strip(), False

    n = len(rounds)
    if n > 6:
        for idx in range(2, n - 4):
            rendered[idx] = _render_round(rounds[idx], ultra_compact=True)
            cand = "\n\n".join(rendered) + error_block
            if estimate_tokens(cand) <= max_tokens:
                return cand.strip(), True

    for idx in range(1, max(1, n - 2)):
        rendered[idx] = _render_round(rounds[idx], ultra_compact=True)
        cand = "\n\n".join(rendered) + error_block
        if estimate_tokens(cand) <= max_tokens:
            return cand.strip(), True

    error_toks = estimate_tokens(error_block)
    budget_for_turns = max(120, max_tokens - error_toks - 60)
    tail_keep: List[str] = []
    used = 0
    for block in reversed(rendered):
        bt = estimate_tokens(block)
        if used + bt <= budget_for_turns or not tail_keep:
            tail_keep.append(block)
            used += bt
        else:
            break
    tail_keep.reverse()
    omitted_n = len(rendered) - len(tail_keep)
    prefix = f"[... {omitted_n} earlier turns omitted to enforce {max_tokens} token budget ...]\n\n" if omitted_n > 0 else ""
    out = (prefix + "\n\n".join(tail_keep) + error_block).strip()

    # Final hard-cap safety net for oversized single-turn transcripts while preserving error_block
    if estimate_tokens(out) > max_tokens and rounds:
        compact_tail = _render_round(rounds[-1], ultra_compact=True)
        cand = (prefix + compact_tail + error_block).strip()
        if estimate_tokens(cand) <= max_tokens:
            return cand, True
        avail = max(40, max_tokens - error_toks - estimate_tokens(prefix) - 16)
        trimmed_turn = truncate_to_token_budget(compact_tail, avail, suffix="\n... [turn trimmed for budget]")
        return (prefix + trimmed_turn + error_block).strip(), True

    return out, True


def dehydrate_transcript(
    transcript_path: Optional[Path] = None,
    conv_id: Optional[str] = None,
    after_step: int = -1,
    max_tokens: int = 28000,
    workspace_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Read and dehydrate an Antigravity conversation transcript.

    Supports either an explicit `transcript_path` (.jsonl) or `conv_id` (resolved to
    transcript_full.jsonl / transcript.jsonl / .db fallback).
    """
    resolved_path = Path(transcript_path) if transcript_path else resolve_transcript_path(conv_id, prefer_full=True)
    source_kind = "jsonl"

    if resolved_path and resolved_path.is_file():
        steps, raw_chars, last_step = _read_jsonl_steps(resolved_path, after_step=after_step)
    elif conv_id:
        db_path = CONVERSATIONS_DIR / f"{conv_id.strip().lower()}.db"
        steps, raw_chars, last_step = _read_sqlite_fallback(db_path)
        resolved_path = db_path if db_path.is_file() else None
        source_kind = "sqlite"
    else:
        steps, raw_chars, last_step = [], 0, after_step

    rounds, touched_files, last_err = _group_and_dehydrate_steps(steps, workspace_root=workspace_root)

    error_block = ""
    if last_err and last_err.get("trace"):
        error_block = (
            f"\n\n### Last Unresolved Error ({last_err.get('source', 'unknown')})\n"
            f"```text\n{last_err['trace']}\n```"
        )

    dehydrated_text, budget_trimmed = _apply_budget_gate(rounds, error_block, max_tokens=max_tokens)

    dehydrated_chars = len(dehydrated_text)
    raw_tokens_est = max(1, int(raw_chars / 3.5)) if raw_chars > 0 else 0
    dehydrated_tokens_est = estimate_tokens(dehydrated_text)
    compression_ratio = (
        round(1.0 - (dehydrated_chars / raw_chars), 4) if raw_chars > 0 else 0.0
    )

    return {
        "source_path": str(resolved_path) if resolved_path else "",
        "source_kind": source_kind,
        "conv_id": (conv_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip().lower(),
        "total_steps": len(steps),
        "last_step_index": last_step,
        "rounds_count": len(rounds),
        "touched_files": touched_files,
        "last_unresolved_error": last_err,
        "raw_chars": raw_chars,
        "dehydrated_chars": dehydrated_chars,
        "raw_tokens_est": raw_tokens_est,
        "dehydrated_tokens_est": dehydrated_tokens_est,
        "compression_ratio": compression_ratio,
        "budget_trimmed": budget_trimmed,
        "text": dehydrated_text,
    }
