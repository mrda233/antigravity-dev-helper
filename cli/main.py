# -*- coding: utf-8 -*-
"""
CLI entrypoint for antigravity-dev-helper (two-stage local workflow).

Primary two-stage commands (zero agy CLI / RPC dependency):
  - prepare    : Probe env/Git/symbols + dehydrate transcript -> `.handoff/pending_brief.md`
  - assemble   : Read `.handoff/delta.json` + roll 3-tier memory + pitfall TTL -> `.handoff/HANDOFF.md`

Utility & optional commands:
  - probe      : Run deterministic workspace environment & Git probe
  - dehydrate  : Dehydrate a conversation transcript and report compression ratio
  - render     : Re-render `.handoff/HANDOFF.md` from existing `state.json` + live probe
  - pitfall    : Manage pitfalls in `state.json` (list / pin / unpin / add / retire)
  - search     : Search local Antigravity conversations by title keyword
  - auto       : Optional one-shot pipeline using reserved HANDOFF_API_URL + HANDOFF_API_KEY env vars
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Allow running directly as `python path/to/cli/main.py` from any working directory
if __package__ in (None, ""):
    _PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent)
    if _PLUGIN_ROOT not in sys.path:
        sys.path.insert(0, _PLUGIN_ROOT)
    from cli import __version__
    from cli import chat_dehydrator, env_probe, handoff_builder, pitfall_manager, rolling_engine
    from cli.token_utils import ensure_git_exclude, normalize_rel_path
else:
    from . import __version__
    from . import chat_dehydrator, env_probe, handoff_builder, pitfall_manager, rolling_engine
    from .token_utils import ensure_git_exclude, normalize_rel_path


def _emit(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def _cmd_search(args: argparse.Namespace) -> int:
    rows = chat_dehydrator.discover_conversations(search_query=args.query, limit=args.limit)
    _emit({"ok": True, "count": len(rows), "conversations": rows})
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    data = env_probe.probe_workspace(ws)
    _emit({"ok": True, "probe": data})
    return 0


def _cmd_dehydrate(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve() if args.workspace else None
    res = chat_dehydrator.dehydrate_transcript(
        transcript_path=args.transcript,
        conv_id=args.conv_id,
        after_step=args.after_step,
        max_tokens=args.max_tokens,
        workspace_root=ws,
    )
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(res["text"], encoding="utf-8")
    summary = {k: v for k, v in res.items() if k != "text"}
    if args.print_text:
        summary["text"] = res["text"]
    _emit({"ok": True, "dehydrated": summary})
    return 0


def _cmd_prepare(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    state = rolling_engine.load_state(ws)
    probe_data = env_probe.probe_workspace(ws)

    # Incremental read if same conversation as last round (unless --full requested)
    after_step = args.after_step
    resolved_conv = (args.conv_id or "").strip().lower()
    if after_step is None:
        if not args.full and resolved_conv and resolved_conv == (state.get("last_conv_id") or "").lower():
            after_step = int(state.get("last_step_index", -1))
        else:
            after_step = -1

    dehydrated = chat_dehydrator.dehydrate_transcript(
        transcript_path=args.transcript,
        conv_id=args.conv_id,
        after_step=after_step,
        max_tokens=args.max_tokens,
        workspace_root=ws,
    )

    prep = rolling_engine.write_pending_brief(ws, state, probe_data, dehydrated)
    _emit({
        "ok": True,
        "stage": "prepare",
        "workspace": str(ws),
        "git_exclude_ok": ensure_git_exclude(ws),
        **prep,
    })
    return 0


def _cmd_assemble(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    hdir = rolling_engine.handoff_dir(ws)
    delta_path = Path(args.delta) if args.delta else (hdir / rolling_engine.DELTA_FILE_NAME)

    if not delta_path.is_file():
        _emit({
            "ok": False,
            "error": f"delta.json not found at {delta_path}. Run `prepare` and author delta.json first.",
        })
        return 1

    try:
        delta_raw = json.loads(delta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _emit({"ok": False, "error": f"Failed to parse delta JSON ({delta_path}): {exc}"})
        return 1

    if not isinstance(delta_raw, dict):
        _emit({"ok": False, "error": f"Invalid delta JSON ({delta_path}): root must be a JSON object"})
        return 1

    state = rolling_engine.load_state(ws)
    meta = rolling_engine.load_pending_meta(ws) or {}
    # Always refresh live probe on assemble unless --use-cached-probe
    probe_data = meta.get("probe_data") if (args.use_cached_probe and meta.get("probe_data")) else env_probe.probe_workspace(ws)

    conv_id = args.conv_id or meta.get("conv_id") or ""
    last_step = int(meta.get("last_step_index", -1))

    try:
        roll = rolling_engine.apply_delta_and_roll(
            workspace_root=ws,
            state=state,
            delta_raw=delta_raw,
            probe_data=probe_data,
            conv_id=conv_id,
            last_step_index=last_step,
            ttl_rounds=args.ttl_rounds,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        _emit({"ok": False, "error": f"Invalid delta.json schema ({delta_path}): {exc}"})
        return 1

    built = handoff_builder.build_handoff_markdown(
        state=roll["state"],
        probe_data=probe_data,
        active_pitfalls=roll["active_pitfalls"],
        sleeping_pitfalls_count=roll["sleeping_pitfalls_count"],
        workspace_root=ws,
        max_tokens=args.max_tokens,
        include_guardrails=not args.no_guardrails,
    )

    handoff_path = ""
    if not args.dry_run:
        handoff_path = str(handoff_builder.write_handoff_file(ws, built["markdown"]))

    _emit({
        "ok": True,
        "stage": "assemble",
        "workspace": str(ws),
        "current_round": roll["state"]["current_round"],
        "handoff_path": handoff_path,
        "state_path": str(hdir / rolling_engine.STATE_FILE_NAME) if not args.dry_run else "",
        "archived_round_path": roll["archived_round_path"],
        "pitfalls_archive_path": roll["pitfalls_archive_path"],
        "newly_archived_pitfalls_count": len(roll["newly_archived_pitfalls"]),
        "active_pitfalls_count": built["active_pitfalls_count"],
        "sleeping_pitfalls_count": built["sleeping_pitfalls_count"],
        "total_tokens_est": built["total_tokens_est"],
        "within_budget": built["within_budget"],
        "trim_applied": built["trim_applied"],
        "token_breakdown": built["token_breakdown"],
    })
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    state = rolling_engine.load_state(ws)
    probe_data = env_probe.probe_workspace(ws)

    focus_paths = [f["path"] for f in (state.get("focus_files") or []) if isinstance(f, dict) and f.get("path")]
    targets = focus_paths + list(probe_data.get("changed_files") or [])
    active_pitfalls, sleeping_cnt = pitfall_manager.select_active_pitfalls(state.get("pitfalls") or [], targets)

    built = handoff_builder.build_handoff_markdown(
        state=state,
        probe_data=probe_data,
        active_pitfalls=active_pitfalls,
        sleeping_pitfalls_count=sleeping_cnt,
        workspace_root=ws,
        max_tokens=args.max_tokens,
        include_guardrails=not args.no_guardrails,
    )
    out_path = str(handoff_builder.write_handoff_file(ws, built["markdown"]))
    _emit({
        "ok": True,
        "stage": "render",
        "handoff_path": out_path,
        "current_round": state.get("current_round", 0),
        "total_tokens_est": built["total_tokens_est"],
        "within_budget": built["within_budget"],
        "trim_applied": built["trim_applied"],
        "token_breakdown": built["token_breakdown"],
        "active_pitfalls_count": len(active_pitfalls),
        "sleeping_pitfalls_count": sleeping_cnt,
    })
    return 0


def _cmd_pitfall(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    state = rolling_engine.load_state(ws)
    pitfalls = list(state.get("pitfalls") or [])
    cur_round = max(1, int(state.get("current_round", 1)))

    if args.action == "list":
        _emit({"ok": True, "count": len(pitfalls), "pitfalls": pitfalls})
        return 0

    if args.action in ("pin", "unpin"):
        if not args.pitfall_id:
            _emit({"ok": False, "error": "--id is required for pin/unpin"})
            return 1
        found = False
        for p in pitfalls:
            if p.get("id") == args.pitfall_id:
                p["pinned"] = args.action == "pin"
                found = True
                break
        if not found:
            _emit({"ok": False, "error": f"Pitfall '{args.pitfall_id}' not found"})
            return 1
        state["pitfalls"] = pitfalls
        rolling_engine.save_state(ws, state)
        _emit({"ok": True, "action": args.action, "id": args.pitfall_id})
        return 0

    if args.action == "add":
        if not args.rule:
            _emit({"ok": False, "error": "--rule is required for add"})
            return 1
        norm_files = [normalize_rel_path(f, ws) for f in (args.files or [])]
        if args.scope == "file" and not norm_files:
            _emit({"ok": False, "error": "--files is required when --scope file"})
            return 1
        updated, _, archived, _ = pitfall_manager.apply_pitfall_ops(
            existing=pitfalls,
            pitfall_ops={"add": [{"scope": args.scope, "files": norm_files, "rule": args.rule}]},
            current_round=cur_round,
            changed_and_focus_files=norm_files,
            ttl_rounds=999999,  # manual add does not expire unrelated items
        )
        if args.pinned and updated:
            updated[-1]["pinned"] = True
        state["pitfalls"] = updated
        rolling_engine.save_state(ws, state)
        if archived:
            pitfall_manager.append_pitfalls_archive(
                rolling_engine.handoff_dir(ws) / "archive" / "pitfalls_archive.md",
                archived,
                cur_round,
            )
        _emit({"ok": True, "action": "add", "pitfall": updated[-1] if updated else None})
        return 0

    if args.action == "retire":
        if not args.pitfall_id:
            _emit({"ok": False, "error": "--id is required for retire"})
            return 1
        updated, _, archived, _ = pitfall_manager.apply_pitfall_ops(
            existing=pitfalls,
            pitfall_ops={"retire": [{"id": args.pitfall_id, "reason": args.reason or "Manual CLI retire"}]},
            current_round=cur_round,
            changed_and_focus_files=[],
            ttl_rounds=999999,
            allow_retire_pinned=True,
        )
        if not archived:
            _emit({"ok": False, "error": f"Pitfall '{args.pitfall_id}' not found"})
            return 1
        state["pitfalls"] = updated
        rolling_engine.save_state(ws, state)
        pitfall_manager.append_pitfalls_archive(
            rolling_engine.handoff_dir(ws) / "archive" / "pitfalls_archive.md",
            archived,
            cur_round,
        )
        _emit({"ok": True, "action": "retire", "archived": archived})
        return 0

    return 1


def _cmd_auto(args: argparse.Namespace) -> int:
    """
    Optional one-shot command using reserved HANDOFF_API_URL + HANDOFF_API_KEY env vars.
    Falls back cleanly to deterministic CLI snapshot if API is unconfigured or fails.
    """
    ws = Path(args.workspace).resolve()
    state = rolling_engine.load_state(ws)
    probe_data = env_probe.probe_workspace(ws)
    dehydrated = chat_dehydrator.dehydrate_transcript(
        transcript_path=args.transcript,
        conv_id=args.conv_id,
        after_step=-1,
        max_tokens=args.dehydrate_max_tokens,
        workspace_root=ws,
    )
    prep = rolling_engine.write_pending_brief(ws, state, probe_data, dehydrated)
    brief_text = Path(prep["brief_path"]).read_text(encoding="utf-8")

    mode_used = "external_api"
    api_error = ""
    if rolling_engine.has_external_api_config():
        try:
            delta = rolling_engine.call_external_llm_api(brief_text, model=args.model)
        except Exception as exc:
            mode_used = "cli_fallback"
            api_error = str(exc)
            delta = rolling_engine.build_fallback_delta(state, probe_data, dehydrated)
    else:
        mode_used = "cli_fallback"
        api_error = "HANDOFF_API_URL / HANDOFF_API_KEY not configured; used deterministic CLI fallback."
        delta = rolling_engine.build_fallback_delta(state, probe_data, dehydrated)

    delta_path = Path(prep["delta_path"])
    delta_path.write_text(json.dumps(delta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    roll = rolling_engine.apply_delta_and_roll(
        workspace_root=ws,
        state=state,
        delta_raw=delta,
        probe_data=probe_data,
        conv_id=dehydrated.get("conv_id") or "",
        last_step_index=int(dehydrated.get("last_step_index", -1)),
        ttl_rounds=args.ttl_rounds,
    )
    built = handoff_builder.build_handoff_markdown(
        state=roll["state"],
        probe_data=probe_data,
        active_pitfalls=roll["active_pitfalls"],
        sleeping_pitfalls_count=roll["sleeping_pitfalls_count"],
        workspace_root=ws,
        max_tokens=args.max_tokens,
        include_guardrails=not args.no_guardrails,
    )
    handoff_path = str(handoff_builder.write_handoff_file(ws, built["markdown"]))

    _emit({
        "ok": True,
        "stage": "auto",
        "mode_used": mode_used,
        "api_note": api_error,
        "current_round": roll["state"]["current_round"],
        "handoff_path": handoff_path,
        "total_tokens_est": built["total_tokens_est"],
        "within_budget": built["within_budget"],
    })
    return 0


# ---------------------------------------------------------------------------
# Argument Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="antigravity-dev-helper",
        description="Local two-stage working-memory & <=4k token handoff CLI for Antigravity.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # prepare
    p_prep = sub.add_parser("prepare", help="Stage 1: Probe workspace + dehydrate transcript -> .handoff/pending_brief.md")
    p_prep.add_argument("--workspace", type=Path, default=Path.cwd(), help="Target workspace root.")
    p_prep.add_argument("--conv-id", type=str, default=None, help="Antigravity conversation UUID (defaults to ANTIGRAVITY_CONVERSATION_ID).")
    p_prep.add_argument("--transcript", type=Path, default=None, help="Explicit path to transcript(.jsonl).")
    p_prep.add_argument("--after-step", type=int, default=None, help="Explicit incremental step_index watermark.")
    p_prep.add_argument("--full", action="store_true", help="Ignore last_step_index watermark and read full transcript.")
    p_prep.add_argument("--max-tokens", type=int, default=28000, help="Hard input token budget for dehydration.")
    p_prep.set_defaults(func=_cmd_prepare)

    # assemble
    p_asm = sub.add_parser("assemble", help="Stage 2: Read delta.json, roll 3 tiers + pitfall TTL, render .handoff/HANDOFF.md")
    p_asm.add_argument("--workspace", type=Path, default=Path.cwd(), help="Target workspace root.")
    p_asm.add_argument("--delta", type=Path, default=None, help="Path to delta.json (default: <workspace>/.handoff/delta.json).")
    p_asm.add_argument("--conv-id", type=str, default=None, help="Override conversation UUID recorded in state.json.")
    p_asm.add_argument("--ttl-rounds", type=int, default=pitfall_manager.DEFAULT_TTL_ROUNDS, help="Inactive rounds before auto-archiving unpinned pitfalls.")
    p_asm.add_argument("--max-tokens", type=int, default=handoff_builder.DEFAULT_MAX_TOKENS, help="Hard token budget for HANDOFF.md.")
    p_asm.add_argument("--no-guardrails", action="store_true", help="Omit Section 0 anti-blind-scan discipline.")
    p_asm.add_argument("--use-cached-probe", action="store_true", help="Reuse probe_data from pending_meta.json instead of re-probing.")
    p_asm.add_argument("--dry-run", action="store_true", help="Compute state transition without writing files.")
    p_asm.set_defaults(func=_cmd_assemble)

    # probe
    p_probe = sub.add_parser("probe", help="Run deterministic environment, Git, shallow tree, and symbol probe.")
    p_probe.add_argument("--workspace", type=Path, default=Path.cwd(), help="Target workspace root.")
    p_probe.set_defaults(func=_cmd_probe)

    # dehydrate
    p_dehy = sub.add_parser("dehydrate", help="Dehydrate an Antigravity transcript and print compression stats.")
    p_dehy.add_argument("--workspace", type=Path, default=None, help="Optional workspace root for relative path shortening.")
    p_dehy.add_argument("--conv-id", type=str, default=None, help="Antigravity conversation UUID.")
    p_dehy.add_argument("--transcript", type=Path, default=None, help="Explicit path to transcript(.jsonl).")
    p_dehy.add_argument("--after-step", type=int, default=-1, help="Only include steps with step_index > after-step.")
    p_dehy.add_argument("--max-tokens", type=int, default=28000, help="Hard input token budget gate.")
    p_dehy.add_argument("--out", type=Path, default=None, help="Optional output file for dehydrated text.")
    p_dehy.add_argument("--print-text", action="store_true", help="Include dehydrated text in JSON output.")
    p_dehy.set_defaults(func=_cmd_dehydrate)

    # render
    p_ren = sub.add_parser("render", help="Re-render .handoff/HANDOFF.md from existing state.json + live probe.")
    p_ren.add_argument("--workspace", type=Path, default=Path.cwd(), help="Target workspace root.")
    p_ren.add_argument("--max-tokens", type=int, default=handoff_builder.DEFAULT_MAX_TOKENS, help="Hard token budget.")
    p_ren.add_argument("--no-guardrails", action="store_true", help="Omit Section 0 guardrails.")
    p_ren.set_defaults(func=_cmd_render)

    # pitfall
    p_pit = sub.add_parser("pitfall", help="Inspect or manage pitfalls in .handoff/state.json.")
    p_pit.add_argument("action", choices=("list", "pin", "unpin", "add", "retire"), help="Pitfall action.")
    p_pit.add_argument("--workspace", type=Path, default=Path.cwd(), help="Target workspace root.")
    p_pit.add_argument("--id", dest="pitfall_id", type=str, default=None, help="Pitfall ID (e.g. p_01).")
    p_pit.add_argument("--scope", choices=("global", "file"), default="file", help="Scope for 'add'.")
    p_pit.add_argument("--files", nargs="*", default=[], help="Relative file/prefix paths for 'file' scope.")
    p_pit.add_argument("--rule", type=str, default=None, help="Rule text for 'add'.")
    p_pit.add_argument("--pinned", action="store_true", help="Mark newly added pitfall as pinned.")
    p_pit.add_argument("--reason", type=str, default="", help="Reason for 'retire'.")
    p_pit.set_defaults(func=_cmd_pitfall)

    # search
    p_search = sub.add_parser("search", help="Search local Antigravity conversations by title keyword.")
    p_search.add_argument("--query", type=str, default="", help="Substring keyword filter.")
    p_search.add_argument("--limit", type=int, default=20, help="Max results.")
    p_search.set_defaults(func=_cmd_search)

    # auto (optional reserved external API switch)
    p_auto = sub.add_parser("auto", help="Optional one-shot pipeline using HANDOFF_API_URL + HANDOFF_API_KEY env vars.")
    p_auto.add_argument("--workspace", type=Path, default=Path.cwd(), help="Target workspace root.")
    p_auto.add_argument("--conv-id", type=str, default=None, help="Antigravity conversation UUID.")
    p_auto.add_argument("--transcript", type=Path, default=None, help="Explicit path to transcript(.jsonl).")
    p_auto.add_argument("--model", type=str, default=None, help="Optional model override (defaults to HANDOFF_API_MODEL).")
    p_auto.add_argument("--ttl-rounds", type=int, default=pitfall_manager.DEFAULT_TTL_ROUNDS)
    p_auto.add_argument("--max-tokens", type=int, default=handoff_builder.DEFAULT_MAX_TOKENS)
    p_auto.add_argument("--dehydrate-max-tokens", type=int, default=28000)
    p_auto.add_argument("--no-guardrails", action="store_true")
    p_auto.set_defaults(func=_cmd_auto)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
