# -*- coding: utf-8 -*-
"""
Zero-dependency stdio MCP Server for antigravity-dev-helper (SEP-1865 MCP App).

Design red lines:
  - Expose ONLY ONE entrypoint tool (`open_dev_handoff`) to the host/model so the
    side pane (`aux_pane`) and sidebar (`global`) entrypoints work with minimal noise.
  - Mark ALL internal data/mutation tools with `_meta.ui.visibility = ["app"]`
    so the model never sees them (zero standing tool bloat).
  - Never auto-send handoff text to any chat; rely on `app.updateModelContext()`
    in conversation views and native OS clipboard (`copy_handoff`) as fallback.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT_DEFAULT = SCRIPT_DIR.parent
if str(PLUGIN_ROOT_DEFAULT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT_DEFAULT))

from cli import (  # noqa: E402
    __version__,
    chat_dehydrator,
    env_probe,
    env_profile,
    handoff_builder,
    pitfall_manager,
    pitfalls_store,
    rolling_engine,
    token_utils,
)

APP_URI = "ui://dev-handoff/panel.html"
SERVER_INFO = {"name": "antigravity-dev-helper", "version": __version__}
MAX_RECENT_WORKSPACES = 16
PACK_ACCENTS = ("#60a5fa", "#34d399", "#a78bfa", "#f59e0b", "#38bdf8", "#f472b6")
DEFAULT_CLI_TIMEOUT_SEC = 45.0
MAX_CLI_TIMEOUT_SEC = 180.0
PREPARE_INLINE_MAX_BYTES = 3072  # 3 KB hard cap to prevent host output.txt truncation


def _truncate_utf8_bytes(text: str, max_bytes: int, suffix: str = "...") -> str:
    """Truncate text so its UTF-8 byte length is strictly <= max_bytes."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    if max_bytes <= 0:
        return ""
    suf_bytes = suffix.encode("utf-8")
    if len(suf_bytes) >= max_bytes:
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    cut = raw[: max_bytes - len(suf_bytes)].decode("utf-8", errors="ignore")
    return cut + suffix


def _send(msg: Dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def copy_text_to_clipboard(text: str) -> Tuple[bool, str]:
    """
    Write UTF-8 text to the OS clipboard reliably without flashing console windows.
    - Windows: native Win32 CF_UNICODETEXT via ctypes (handles full Unicode & long text).
    - macOS: pbcopy; Linux: wl-copy / xclip / xsel.
    """
    if os.name == "nt":
        try:
            from ctypes import wintypes

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.EmptyClipboard.argtypes = []
            user32.EmptyClipboard.restype = wintypes.BOOL
            user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
            user32.SetClipboardData.restype = wintypes.HANDLE
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = wintypes.BOOL

            kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
            kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.restype = wintypes.BOOL
            kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalFree.restype = wintypes.HGLOBAL

            norm = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
            utf16_bytes = norm.encode("utf-16-le") + b"\x00\x00"

            opened = False
            for _ in range(5):
                if user32.OpenClipboard(None):
                    opened = True
                    break
                time.sleep(0.025)
            if not opened:
                raise OSError("OpenClipboard busy")

            h_mem = None
            try:
                user32.EmptyClipboard()
                h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(utf16_bytes))
                if not h_mem:
                    raise MemoryError("GlobalAlloc failed")
                ptr = kernel32.GlobalLock(h_mem)
                if not ptr:
                    kernel32.GlobalFree(h_mem)
                    h_mem = None
                    raise MemoryError("GlobalLock failed")
                try:
                    ctypes.memmove(ptr, utf16_bytes, len(utf16_bytes))
                finally:
                    kernel32.GlobalUnlock(h_mem)
                if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                    kernel32.GlobalFree(h_mem)
                    h_mem = None
                    raise OSError("SetClipboardData failed")
                # Ownership transfers to OS once SetClipboardData succeeds
                h_mem = None
                return True, "win32"
            finally:
                user32.CloseClipboard()
                if h_mem:
                    kernel32.GlobalFree(h_mem)
        except Exception as exc:
            return False, f"win32_error: {exc}"

    cmds = (
        [["pbcopy"]]
        if sys.platform == "darwin"
        else [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    )
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, input=(text or "").encode("utf-8"), check=True, timeout=3)
            if proc.returncode == 0:
                return True, cmd[0]
        except Exception:
            continue
    return False, "no_clipboard_cmd"


class DevHandoffServer:
    def __init__(self, plugin_root: Path, data_dir: Path) -> None:
        self.plugin_root = Path(plugin_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.prefs_path = self.data_dir / "panel_prefs.json"
        self.env_profile_path = self.data_dir / env_profile.PROFILE_FILENAME

    def _get_html_path(self) -> Path:
        override = os.environ.get("DEV_HANDOFF_APP_HTML", "").strip()
        if override:
            p = Path(override)
            if p.is_file():
                return p
        return self.plugin_root / "ui" / "handoff_app.html"

    def _load_prefs(self) -> Dict[str, Any]:
        default = {"last_workspace": "", "recent_workspaces": []}
        if not self.prefs_path.is_file():
            return default
        try:
            raw = json.loads(self.prefs_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return default
            recent = [str(x) for x in (raw.get("recent_workspaces") or []) if isinstance(x, str) and x.strip()]
            return {
                "last_workspace": str(raw.get("last_workspace") or "").strip(),
                "recent_workspaces": recent[:MAX_RECENT_WORKSPACES],
            }
        except Exception:
            return default

    def _save_prefs(self, prefs: Dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        token_utils.atomic_write_text(
            self.prefs_path,
            json.dumps(prefs, ensure_ascii=False, indent=2) + "\n",
        )

    def _record_workspace(self, ws: Path) -> Dict[str, Any]:
        ws_str = str(ws.resolve())
        prefs = self._load_prefs()
        recent = [p for p in prefs["recent_workspaces"] if os.path.normcase(p) != os.path.normcase(ws_str)]
        recent.insert(0, ws_str)
        prefs["last_workspace"] = ws_str
        prefs["recent_workspaces"] = recent[:MAX_RECENT_WORKSPACES]
        self._save_prefs(prefs)
        return prefs

    def _resolve_workspace(self, requested: Optional[str] = None) -> Optional[Path]:
        if requested and str(requested).strip():
            cand = Path(str(requested).strip()).expanduser()
            if cand.is_dir():
                return cand.resolve()
            return None

        prefs = self._load_prefs()
        candidates: List[str] = []

        if prefs.get("last_workspace"):
            candidates.append(prefs["last_workspace"])
        candidates.extend(prefs.get("recent_workspaces") or [])

        for env_key in ("ANTIGRAVITY_WORKSPACE", "WORKSPACE_FOLDER", "INIT_CWD"):
            val = os.environ.get(env_key, "").strip()
            if val:
                candidates.append(val)

        if (self.plugin_root / ".handoff").is_dir():
            candidates.append(str(self.plugin_root))

        for raw in candidates:
            try:
                p = Path(raw).expanduser()
                if p.is_dir():
                    return p.resolve()
            except Exception:
                continue
        return None

    def _uri_to_local_path(self, uri: str) -> Optional[Path]:
        raw = str(uri or "").strip()
        if not raw:
            return None
        if raw.lower().startswith("file://"):
            parsed = urlparse(raw)
            decoded = unquote(parsed.path or "")
            if os.name == "nt" and len(decoded) >= 3 and decoded[0] == "/" and decoded[2] == ":":
                decoded = decoded[1:]
            raw = decoded
        try:
            p = Path(raw).expanduser()
            return p.resolve() if p.is_dir() else None
        except Exception:
            return None

    def _pick_accent(self, key: str) -> str:
        digest = hashlib.md5((key or "default").encode("utf-8", errors="ignore")).digest()
        return PACK_ACCENTS[digest[0] % len(PACK_ACCENTS)]

    def _resolve_conversation_title(
        self,
        state: Dict[str, Any],
        ws: Path,
        pb_summaries: Dict[str, Dict[str, Any]],
    ) -> Tuple[str, str]:
        cid = str(state.get("last_conv_id") or "").strip().lower()
        if cid and cid in pb_summaries:
            pb_title = (pb_summaries[cid].get("title") or "").strip()
            if pb_title:
                return pb_title, "pb"
        saved_title = str(state.get("last_conv_title") or "").strip()
        if saved_title:
            return saved_title, "state"
        cur_task = str((state.get("plan") or {}).get("current_task") or "").strip()
        if cur_task:
            return cur_task, "task"
        cur_round = int(state.get("current_round", 0))
        return f"{ws.name} · Round {cur_round}", "fallback"

    def _discover_pack_workspaces(self, include_ws: Optional[Path] = None) -> List[Path]:
        prefs = self._load_prefs()
        raw_paths: List[Path] = []

        def _try_add(p: Optional[Path], require_handoff: bool = False) -> None:
            if p is None:
                return
            try:
                rp = p.resolve()
                if not rp.is_dir():
                    return
                if require_handoff:
                    hdir = rp / ".handoff"
                    if not ((hdir / "HANDOFF.md").is_file() or (hdir / "state.json").is_file()):
                        return
                raw_paths.append(rp)
            except Exception:
                return

        if include_ws is not None:
            _try_add(include_ws, require_handoff=False)

        if prefs.get("last_workspace"):
            _try_add(Path(prefs["last_workspace"]), require_handoff=False)
        for rp in prefs.get("recent_workspaces") or []:
            _try_add(Path(rp), require_handoff=False)

        for env_key in ("ANTIGRAVITY_WORKSPACE", "WORKSPACE_FOLDER", "INIT_CWD"):
            val = os.environ.get(env_key, "").strip()
            if val:
                _try_add(Path(val), require_handoff=True)

        projects_dir = chat_dehydrator.PROJECTS_DIR
        if projects_dir.is_dir():
            try:
                for jf in projects_dir.glob("*.json"):
                    try:
                        data = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
                    except Exception:
                        continue
                    res_list = (data.get("projectResources") or {}).get("resources") or []
                    if isinstance(res_list, list):
                        for item in res_list:
                            if isinstance(item, dict) and item.get("folderUri"):
                                _try_add(self._uri_to_local_path(item["folderUri"]), require_handoff=True)
            except Exception:
                pass

        plugins_dir = Path.home() / ".gemini" / "config" / "plugins"
        if plugins_dir.is_dir():
            try:
                for child in plugins_dir.iterdir():
                    if child.is_dir():
                        _try_add(child, require_handoff=True)
            except Exception:
                pass

        _try_add(self.plugin_root, require_handoff=True)

        deduped: List[Path] = []
        seen = set()
        for p in raw_paths:
            key = os.path.normcase(str(p))
            if key not in seen:
                seen.add(key)
                deduped.append(p)
        return deduped

    def _quick_git_head(self, ws: Path) -> Tuple[str, str]:
        if not (ws / ".git").exists():
            return "", ""
        ok_b, branch = env_probe._run_git(ws, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=1.5)
        ok_h, head = env_probe._run_git(ws, ["rev-parse", "--short", "HEAD"], timeout=1.5)
        return (branch if ok_b else ""), (head if ok_h else "")

    def _build_pack_card(self, ws: Path, pb_summaries: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        hdir = rolling_engine.handoff_dir(ws)
        handoff_file = hdir / "HANDOFF.md"
        state_file = hdir / "state.json"
        handoff_exists = handoff_file.is_file()
        state_exists = state_file.is_file()
        state = rolling_engine.load_state(ws) if state_exists else rolling_engine.default_state(ws)

        handoff_md = ""
        mtime = int(state.get("updated_at", 0) or 0)
        if handoff_exists:
            try:
                handoff_md = handoff_file.read_text(encoding="utf-8", errors="replace")
                mtime = max(mtime, int(handoff_file.stat().st_mtime))
            except Exception:
                pass
        elif state_exists:
            try:
                mtime = max(mtime, int(state_file.stat().st_mtime))
            except Exception:
                pass

        total_tokens = token_utils.estimate_tokens(handoff_md) if handoff_md else 0
        max_tokens = handoff_builder.DEFAULT_MAX_TOKENS
        token_pct = int(round((total_tokens / max_tokens) * 100)) if max_tokens > 0 else 0

        conv_title, conv_source = self._resolve_conversation_title(state, ws, pb_summaries)
        pitfalls = list(state.get("pitfalls") or [])
        global_cnt = sum(1 for p in pitfalls if p.get("scope") == "global")
        pinned_cnt = sum(1 for p in pitfalls if p.get("pinned"))
        branch, head = self._quick_git_head(ws)
        cur_task = str((state.get("plan") or {}).get("current_task") or "").strip()

        return {
            "id": str(ws),
            "workspace_root": str(ws),
            "workspace_name": ws.name or str(ws),
            "conversation_id": str(state.get("last_conv_id") or "").strip().lower(),
            "conversation_title": conv_title,
            "conversation_title_source": conv_source,
            "current_round": int(state.get("current_round", 0)),
            "updated_at": mtime,
            "handoff_exists": handoff_exists,
            "state_exists": state_exists,
            "total_tokens_est": total_tokens,
            "max_tokens": max_tokens,
            "token_pct": token_pct,
            "within_budget": total_tokens <= max_tokens,
            "git_branch": branch,
            "git_head": head,
            "current_task": cur_task,
            "pitfall_total": len(pitfalls),
            "pitfall_global": global_cnt,
            "pitfall_pinned": pinned_cnt,
            "accent": self._pick_accent(ws.name or str(ws)),
        }

    def _build_pack_list(self, include_ws: Optional[Path] = None) -> List[Dict[str, Any]]:
        try:
            pb_summaries = chat_dehydrator.load_pb_summaries()
        except Exception:
            pb_summaries = {}
        workspaces = self._discover_pack_workspaces(include_ws=include_ws)
        cards = [self._build_pack_card(ws, pb_summaries) for ws in workspaces]
        cards.sort(key=lambda c: (1 if c["handoff_exists"] else 0, c["updated_at"]), reverse=True)
        return cards

    def _list_archives(self, ws: Path) -> List[Dict[str, Any]]:
        arch_dir = rolling_engine.handoff_dir(ws) / "archive"
        if not arch_dir.is_dir():
            return []
        entries: List[Dict[str, Any]] = []
        for fp in sorted(arch_dir.iterdir(), key=lambda p: p.name.lower(), reverse=True):
            if not fp.is_file() or fp.suffix.lower() not in (".md", ".txt", ".json"):
                continue
            try:
                st = fp.stat()
                entries.append({
                    "name": fp.name,
                    "size_bytes": st.st_size,
                    "updated_at": int(st.st_mtime),
                    "kind": "pitfalls" if fp.name == "pitfalls_archive.md" else "round",
                })
            except Exception:
                continue
        return entries

    def _build_dashboard(self, ws: Optional[Path]) -> Dict[str, Any]:
        prefs = self._load_prefs()
        recent_clean: List[Dict[str, Any]] = []
        seen_norm = set()
        raw_recent = list(prefs.get("recent_workspaces") or [])
        if ws is not None:
            raw_recent.insert(0, str(ws))
        elif (self.plugin_root / ".handoff").is_dir():
            raw_recent.append(str(self.plugin_root))

        for raw in raw_recent:
            norm_k = os.path.normcase(raw)
            if norm_k in seen_norm:
                continue
            seen_norm.add(norm_k)
            p = Path(raw)
            if p.is_dir():
                recent_clean.append({
                    "path": str(p.resolve()),
                    "name": p.name or str(p),
                    "has_handoff": (p / ".handoff" / "HANDOFF.md").is_file() or (p / ".handoff" / "state.json").is_file(),
                })

        if ws is None:
            return {
                "workspace_root": "",
                "workspace_name": "",
                "conversation_id": "",
                "conversation_title": "",
                "has_workspace": False,
                "handoff_exists": False,
                "state_exists": False,
                "handoff_path": "",
                "handoff_markdown": "",
                "current_round": 0,
                "updated_at": 0,
                "total_tokens_est": 0,
                "max_tokens": handoff_builder.DEFAULT_MAX_TOKENS,
                "within_budget": True,
                "git": {"is_git_repo": False, "branch": "", "head_commit": "", "dirty_count": 0},
                "stack": [],
                "plan": {"completed": [], "current_task": "", "next_steps": []},
                "pitfalls": [],
                "pitfall_stats": {"active": 0, "sleeping": 0, "global_count": 0, "global_cap": pitfall_manager.MAX_GLOBAL_PITFALLS},
                "archives": [],
                "recent_workspaces": recent_clean[:MAX_RECENT_WORKSPACES],
                "packs": self._build_pack_list(include_ws=None),
            }

        hdir = rolling_engine.handoff_dir(ws)
        state_file = hdir / "state.json"
        handoff_file = hdir / "HANDOFF.md"
        state_exists = state_file.is_file()
        handoff_exists = handoff_file.is_file()

        state = rolling_engine.load_state(ws)
        probe_data = env_probe.probe_workspace(ws)
        cur_round = int(state.get("current_round", 0))
        try:
            pb_summaries = chat_dehydrator.load_pb_summaries()
        except Exception:
            pb_summaries = {}
        conv_title, _ = self._resolve_conversation_title(state, ws, pb_summaries)

        handoff_md = ""
        if handoff_exists:
            try:
                handoff_md = handoff_file.read_text(encoding="utf-8")
            except Exception:
                handoff_md = ""

        total_tokens = token_utils.estimate_tokens(handoff_md) if handoff_md else 0

        focus_paths = [f["path"] for f in (state.get("focus_files") or []) if isinstance(f, dict) and f.get("path")]
        targets = focus_paths + list(probe_data.get("changed_files") or [])
        all_pitfalls = list(state.get("pitfalls") or [])
        active_list, sleeping_count = pitfall_manager.select_active_pitfalls(all_pitfalls, targets)
        active_ids = {p.get("id") for p in active_list}

        enriched_pitfalls: List[Dict[str, Any]] = []
        global_count = 0
        for p in all_pitfalls:
            scope = p.get("scope", "file")
            if scope == "global":
                global_count += 1
            last_act = int(p.get("last_active_round", cur_round))
            inactive = max(0, cur_round - last_act) if cur_round > 0 else 0
            ttl_rem = None if p.get("pinned") else max(0, pitfall_manager.DEFAULT_TTL_ROUNDS - inactive)
            enriched_pitfalls.append({
                "id": p.get("id", ""),
                "scope": scope,
                "files": list(p.get("files") or []),
                "rule": p.get("rule", ""),
                "pinned": bool(p.get("pinned", False)),
                "created_round": int(p.get("created_round", 0)),
                "last_active_round": last_act,
                "status": "active" if p.get("id") in active_ids else "sleeping",
                "inactive_rounds": inactive,
                "ttl_remaining": ttl_rem,
            })

        enriched_pitfalls.sort(
            key=lambda x: (
                0 if x["status"] == "active" else 1,
                0 if x["scope"] == "global" else 1,
                0 if x["pinned"] else 1,
                x["id"],
            )
        )

        git_info = probe_data.get("git") or {}
        return {
            "workspace_root": str(ws),
            "workspace_name": ws.name or str(ws),
            "conversation_id": str(state.get("last_conv_id") or "").strip().lower(),
            "conversation_title": conv_title,
            "has_workspace": True,
            "handoff_exists": handoff_exists,
            "state_exists": state_exists,
            "handoff_path": str(handoff_file),
            "handoff_markdown": handoff_md,
            "current_round": cur_round,
            "updated_at": int(state.get("updated_at", 0)),
            "total_tokens_est": total_tokens,
            "max_tokens": handoff_builder.DEFAULT_MAX_TOKENS,
            "within_budget": total_tokens <= handoff_builder.DEFAULT_MAX_TOKENS,
            "git": {
                "is_git_repo": bool(git_info.get("is_git_repo")),
                "branch": git_info.get("branch", ""),
                "head_commit": git_info.get("head_commit", ""),
                "dirty_count": int(git_info.get("status_total", 0)),
            },
            "stack": list((probe_data.get("tech_stack") or {}).get("stacks") or []),
            "plan": state.get("plan") or {"completed": [], "current_task": "", "next_steps": []},
            "pitfalls": enriched_pitfalls,
            "pitfall_stats": {
                "active": len(active_list),
                "sleeping": sleeping_count,
                "global_count": global_count,
                "global_cap": pitfall_manager.MAX_GLOBAL_PITFALLS,
            },
            "archives": self._list_archives(ws),
            "recent_workspaces": recent_clean[:MAX_RECENT_WORKSPACES],
            "packs": self._build_pack_list(include_ws=ws),
        }

    def _rerender_workspace(self, ws: Path, state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        st = state if state is not None else rolling_engine.load_state(ws)
        probe_data = env_probe.probe_workspace(ws)
        probe_data["host_env"] = env_profile.resolve_host_env(
            ws,
            tech_stack=probe_data.get("tech_stack"),
            is_git_repo=bool((probe_data.get("git") or {}).get("is_git_repo")),
            profile_path=self.env_profile_path,
        )
        focus_paths = [f["path"] for f in (st.get("focus_files") or []) if isinstance(f, dict) and f.get("path")]
        targets = focus_paths + list(probe_data.get("changed_files") or [])
        active_pitfalls, sleeping_cnt = pitfall_manager.select_active_pitfalls(st.get("pitfalls") or [], targets)
        built = handoff_builder.build_handoff_markdown(
            state=st,
            probe_data=probe_data,
            active_pitfalls=active_pitfalls,
            sleeping_pitfalls_count=sleeping_cnt,
            workspace_root=ws,
            host_env=probe_data["host_env"],
        )
        handoff_builder.write_handoff_file(ws, built["markdown"])
        return built

    def _build_host_env_payload(self, ws: Optional[Path] = None) -> Dict[str, Any]:
        prof = env_profile.load_profile(self.env_profile_path)
        has_ws = ws is not None and ws.is_dir()
        tech_stack: Dict[str, Any] = {}
        is_git_repo = False
        if has_ws and ws is not None:
            try:
                probe_data = env_probe.probe_workspace(ws)
                tech_stack = probe_data.get("tech_stack") or {}
                is_git_repo = bool((probe_data.get("git") or {}).get("is_git_repo"))
            except Exception:
                pass
        target_ws = ws if (has_ws and ws is not None) else self.plugin_root
        resolved = env_profile.resolve_host_env(
            target_ws,
            tech_stack=tech_stack,
            is_git_repo=is_git_repo if has_ws else False,
            profile=prof,
            profile_path=self.env_profile_path,
        )
        rendered = env_profile.render_host_env_markdown(
            resolved,
            max_tokens=handoff_builder.DEFAULT_HOST_ENV_BUDGET,
        )
        active_ids = {str(it.get("id") or "") for it in (resolved.get("active_items") or [])}
        enriched_entries: List[Dict[str, Any]] = []
        for e in prof.get("entries") or []:
            item = dict(e)
            item["is_active"] = bool(e.get("enabled", True)) and (str(e.get("id") or "") in active_ids)
            enriched_entries.append(item)

        rt_git = (resolved.get("runtime") or {}).get("git") or {}
        return {
            "profile_path": str(self.env_profile_path),
            "profile_exists": self.env_profile_path.is_file(),
            "auto_detect": bool(prof.get("auto_detect", True)),
            "git_identity_default": prof.get("git_identity_default") or {"name": "", "email": ""},
            "entries": enriched_entries,
            "workspace_root": str(ws) if (has_ws and ws is not None) else "",
            "workspace_name": (ws.name or str(ws)) if (has_ws and ws is not None) else "",
            "has_workspace": has_ws,
            "is_git_repo": is_git_repo,
            "detected_stacks": list(tech_stack.get("stacks") or []),
            "git_identity": {
                "effective": resolved.get("git_identity") or {"source": "unset", "name": "", "email": "", "display": ""},
                "repo_local": rt_git.get("identity_local") or {"name": "", "email": ""},
                "profile_default": prof.get("git_identity_default") or {"name": "", "email": ""},
                "git_global": rt_git.get("identity_effective") or {"name": "", "email": ""},
            },
            "preview": {
                "active_count": len(resolved.get("active_items") or []),
                "sleeping_count": int(resolved.get("sleeping_count", 0)),
                "tokens_est": int(rendered["tokens_est"]),
                "budget": handoff_builder.DEFAULT_HOST_ENV_BUDGET,
                "trimmed": bool(rendered["trimmed"]),
                "markdown": rendered["markdown"],
            },
        }

    # ---- MCP Tool Handlers ----

    def tool_open_dev_handoff(self, args: Dict[str, Any]) -> Dict[str, Any]:
        req_ws = args.get("workspace")
        ws = self._resolve_workspace(req_ws)
        if ws is not None and req_ws:
            self._record_workspace(ws)
        dash = self._build_dashboard(ws)
        pack_cnt = len(dash.get("packs") or [])
        if dash["has_workspace"]:
            summary = (
                f"Dev Handoff 面板已就绪（共发现 {pack_cnt} 个交接包；当前：{dash['workspace_name']} · "
                f"Round {dash['current_round']} · ~{dash['total_tokens_est']} / {dash['max_tokens']} tokens）。"
            )
        else:
            summary = f"Dev Handoff 面板已就绪（共发现 {pack_cnt} 个交接包）。"
        return {
            "content": [{"type": "text", "text": summary}],
            "structuredContent": dash,
        }

    def tool_list_packs(self, args: Dict[str, Any]) -> Dict[str, Any]:
        packs = self._build_pack_list()
        return {
            "content": [{"type": "text", "text": f"found {len(packs)} handoff packs"}],
            "structuredContent": {"packs": packs},
        }

    def tool_get_dashboard(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        dash = self._build_dashboard(ws)
        return {
            "content": [{"type": "text", "text": "ok"}],
            "structuredContent": dash,
        }

    def tool_set_workspace(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = str(args.get("workspace") or "").strip()
        if not raw:
            return {"isError": True, "content": [{"type": "text", "text": "请输入有效的工作区目录路径。"}]}
        cand = Path(raw).expanduser()
        if not cand.is_dir():
            return {"isError": True, "content": [{"type": "text", "text": f"目录不存在：{raw}"}]}
        ws = cand.resolve()
        self._record_workspace(ws)
        dash = self._build_dashboard(ws)
        return {
            "content": [{"type": "text", "text": f"已切换到工作区：{ws}"}],
            "structuredContent": dash,
        }

    def tool_save_handoff(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先选择有效的工作区目录。"}]}
        markdown = args.get("markdown")
        if not isinstance(markdown, str):
            return {"isError": True, "content": [{"type": "text", "text": "markdown 内容无效。"}]}
        out_path = handoff_builder.write_handoff_file(ws, markdown)
        self._record_workspace(ws)
        dash = self._build_dashboard(ws)
        return {
            "content": [{"type": "text", "text": f"已保存 {out_path}（~{dash['total_tokens_est']} tokens）"}],
            "structuredContent": dash,
        }

    def tool_rerender_handoff(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先选择有效的工作区目录。"}]}
        built = self._rerender_workspace(ws)
        dash = self._build_dashboard(ws)
        dash["trim_applied"] = built.get("trim_applied", "none")
        return {
            "content": [{"type": "text", "text": f"已按最新 Git/State 重渲 HANDOFF.md（~{built['total_tokens_est']} tokens）"}],
            "structuredContent": dash,
        }

    def tool_mutate_pitfall(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先选择有效的工作区目录。"}]}

        action = str(args.get("action") or "").strip().lower()
        auto_render = bool(args.get("auto_render", True))
        state = rolling_engine.load_state(ws)
        pitfalls = list(state.get("pitfalls") or [])
        cur_round = max(1, int(state.get("current_round", 1)))
        notice = ""

        if action == "toggle_pin":
            pid = str(args.get("id") or "").strip()
            found = None
            for p in pitfalls:
                if p.get("id") == pid:
                    p["pinned"] = not bool(p.get("pinned", False))
                    found = p
                    break
            if found is None:
                return {"isError": True, "content": [{"type": "text", "text": f"未找到避坑条目：{pid}"}]}
            state["pitfalls"] = pitfalls
            rolling_engine.save_state(ws, state)
            notice = f"{pid} 已{'置顶 Pin（永不过期）' if found['pinned'] else '取消 Pin'}"

        elif action == "add":
            scope = str(args.get("scope") or "file").strip().lower()
            if scope not in ("global", "file"):
                scope = "file"
            rule = str(args.get("rule") or "").strip()
            if not rule:
                return {"isError": True, "content": [{"type": "text", "text": "避坑规则内容不能为空。"}]}
            raw_files = args.get("files") or []
            if isinstance(raw_files, str):
                raw_files = [x.strip() for x in raw_files.replace("，", ",").split(",") if x.strip()]
            norm_files = [token_utils.normalize_rel_path(str(f), ws) for f in raw_files if str(f).strip()]
            if scope == "file" and not norm_files:
                return {"isError": True, "content": [{"type": "text", "text": "file 级避坑必须指定至少一个相对路径或目录前缀。"}]}

            updated, _, archived, _ = pitfall_manager.apply_pitfall_ops(
                existing=pitfalls,
                pitfall_ops={"add": [{"scope": scope, "files": norm_files, "rule": rule}]},
                current_round=cur_round,
                changed_and_focus_files=norm_files,
                ttl_rounds=999999,
            )
            if args.get("pinned") and updated:
                target_key = pitfall_manager._norm_rule_key(rule)
                for p in reversed(updated):
                    if pitfall_manager._norm_rule_key(p.get("rule", "")) == target_key:
                        p["pinned"] = True
                        break
            state["pitfalls"] = updated
            if state.get("current_round", 0) == 0:
                state["current_round"] = 1
            rolling_engine.save_state(ws, state)
            if archived:
                pitfall_manager.append_pitfalls_archive(
                    rolling_engine.handoff_dir(ws) / "archive" / "pitfalls_archive.md",
                    archived,
                    cur_round,
                )
            notice = f"已添加 {scope} 避坑规则" + (f"（同时归档 {len(archived)} 条超限规则）" if archived else "")

        elif action == "archive":
            pid = str(args.get("id") or "").strip()
            reason = str(args.get("reason") or "Manual panel archive").strip()
            updated, _, archived, _ = pitfall_manager.apply_pitfall_ops(
                existing=pitfalls,
                pitfall_ops={"retire": [{"id": pid, "reason": reason}]},
                current_round=cur_round,
                changed_and_focus_files=[],
                ttl_rounds=999999,
                allow_retire_pinned=True,
            )
            if not archived:
                return {"isError": True, "content": [{"type": "text", "text": f"未找到可归档的避坑条目：{pid}"}]}
            state["pitfalls"] = updated
            rolling_engine.save_state(ws, state)
            pitfall_manager.append_pitfalls_archive(
                rolling_engine.handoff_dir(ws) / "archive" / "pitfalls_archive.md",
                archived,
                cur_round,
            )
            notice = f"已将 {pid} 归档至 pitfalls_archive.md"

        else:
            return {"isError": True, "content": [{"type": "text", "text": f"不支持的避坑操作：{action}"}]}

        if auto_render and (rolling_engine.handoff_dir(ws) / "HANDOFF.md").is_file():
            self._rerender_workspace(ws, state=state)

        dash = self._build_dashboard(ws)
        dash["notice"] = notice
        return {
            "content": [{"type": "text", "text": notice}],
            "structuredContent": dash,
        }

    def tool_copy_handoff(self, args: Dict[str, Any]) -> Dict[str, Any]:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            ws = self._resolve_workspace(args.get("workspace"))
            if ws is None:
                return {"isError": True, "content": [{"type": "text", "text": "没有可复制的交接包内容。"}]}
            hf = rolling_engine.handoff_dir(ws) / "HANDOFF.md"
            if not hf.is_file():
                return {"isError": True, "content": [{"type": "text", "text": "当前工作区尚未生成 HANDOFF.md。"}]}
            text = hf.read_text(encoding="utf-8")

        copied, method = copy_text_to_clipboard(text)
        est_tokens = token_utils.estimate_tokens(text)
        return {
            "content": [{"type": "text", "text": f"copied={copied} ({method}), ~{est_tokens} tokens"}],
            "structuredContent": {
                "copied": copied,
                "method": method,
                "est_tokens": est_tokens,
                "text": text,
            },
        }

    def tool_read_archive(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先选择有效的工作区目录。"}]}
        filename = str(args.get("filename") or "").strip()
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            return {"isError": True, "content": [{"type": "text", "text": "无效的归档文件名。"}]}
        arch_dir = (rolling_engine.handoff_dir(ws) / "archive").resolve()
        target = (arch_dir / filename).resolve()
        if not str(target).startswith(str(arch_dir)) or not target.is_file():
            return {"isError": True, "content": [{"type": "text", "text": f"归档文件不存在：{filename}"}]}
        content = target.read_text(encoding="utf-8", errors="replace")
        return {
            "content": [{"type": "text", "text": f"loaded archive {filename}"}],
            "structuredContent": {
                "filename": filename,
                "content": content,
                "est_tokens": token_utils.estimate_tokens(content),
            },
        }

    def tool_reset_handoff(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先选择有效的工作区目录。"}]}
        keep_archives = bool(args.get("keep_archives", True))
        hdir = rolling_engine.handoff_dir(ws)
        backup_name = ""
        if hdir.is_dir():
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            if keep_archives:
                backup_dir = hdir / "archive" / f"reset_{ts}"
                moved_any = False
                for fname in ("state.json", "HANDOFF.md"):
                    src = hdir / fname
                    if src.is_file():
                        backup_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, backup_dir / fname)
                        src.unlink()
                        moved_any = True
                for tmp_name in ("pending_brief.md", "pending_meta.json", "delta.json"):
                    src = hdir / tmp_name
                    if src.is_file():
                        src.unlink()
                if moved_any:
                    backup_name = f"archive/reset_{ts}"
            else:
                shutil.rmtree(hdir, ignore_errors=True)

        dash = self._build_dashboard(ws)
        msg = "已重置当前工作区交接状态" + (f"（旧记录已备份至 .handoff/{backup_name}）" if backup_name else "")
        dash["notice"] = msg
        return {
            "content": [{"type": "text", "text": msg}],
            "structuredContent": dash,
        }

    def tool_open_handoff_folder(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先选择有效的工作区目录。"}]}
        target_dir = rolling_engine.handoff_dir(ws)
        if not target_dir.is_dir():
            target_dir = ws
        try:
            if os.name == "nt":
                os.startfile(str(target_dir))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target_dir)])
            else:
                subprocess.Popen(["xdg-open", str(target_dir)])
            return {
                "content": [{"type": "text", "text": f"opened: {target_dir}"}],
                "structuredContent": {"opened": True, "path": str(target_dir)},
            }
        except Exception as exc:
            return {
                "content": [{"type": "text", "text": str(exc)}],
                "structuredContent": {"opened": False, "path": str(target_dir)},
            }

    def tool_get_host_env(self, args: Dict[str, Any]) -> Dict[str, Any]:
        req_ws = args.get("workspace")
        ws = self._resolve_workspace(req_ws) if req_ws else None
        payload = self._build_host_env_payload(ws)
        return {
            "content": [{"type": "text", "text": f"host_env: {len(payload['entries'])} entries, ~{payload['preview']['tokens_est']}/{payload['preview']['budget']} tokens"}],
            "structuredContent": payload,
        }

    def tool_mutate_host_env(self, args: Dict[str, Any]) -> Dict[str, Any]:
        req_ws = args.get("workspace")
        ws = self._resolve_workspace(req_ws) if req_ws else None
        action = str(args.get("action") or "").strip().lower()
        auto_render = bool(args.get("auto_render", True))
        prof = env_profile.load_profile(self.env_profile_path)
        notice = ""

        if action == "upsert":
            category = str(args.get("category") or "").strip()
            value = str(args.get("value") or "").strip()
            if not category or not value:
                return {"isError": True, "content": [{"type": "text", "text": "环境分类与描述内容均不能为空。"}]}
            entry_id = str(args.get("id") or "").strip() or None
            scope = str(args.get("scope") or "always").strip() or "always"
            pinned = args.get("pinned") if isinstance(args.get("pinned"), bool) else None
            enabled = args.get("enabled") if isinstance(args.get("enabled"), bool) else None
            try:
                prof, entry, op = env_profile.upsert_entry(
                    prof,
                    category=category,
                    value=value,
                    entry_id=entry_id,
                    scope=scope,
                    pinned=pinned,
                    enabled=enabled,
                )
            except ValueError as exc:
                return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            env_profile.save_profile(prof, self.env_profile_path)
            notice = f"已{'更新' if op == 'updated' else '新增'}本机环境条目「{entry['category']}」"

        elif action == "remove":
            eid = str(args.get("id") or "").strip()
            prof, removed = env_profile.remove_entry(prof, eid)
            if not removed:
                return {"isError": True, "content": [{"type": "text", "text": f"未找到本机环境条目：{eid}"}]}
            env_profile.save_profile(prof, self.env_profile_path)
            notice = f"已删除本机环境条目「{removed['category']}」"

        elif action == "toggle_enabled":
            eid = str(args.get("id") or "").strip()
            cur = next((e for e in (prof.get("entries") or []) if e.get("id") == eid), None)
            if cur is None:
                return {"isError": True, "content": [{"type": "text", "text": f"未找到本机环境条目：{eid}"}]}
            new_val = not bool(cur.get("enabled", True))
            prof, target = env_profile.set_entry_flag(prof, eid, enabled=new_val)
            env_profile.save_profile(prof, self.env_profile_path)
            notice = f"「{target['category']}」已{'启用' if new_val else '停用'}"

        elif action == "toggle_pin":
            eid = str(args.get("id") or "").strip()
            cur = next((e for e in (prof.get("entries") or []) if e.get("id") == eid), None)
            if cur is None:
                return {"isError": True, "content": [{"type": "text", "text": f"未找到本机环境条目：{eid}"}]}
            new_val = not bool(cur.get("pinned", False))
            prof, target = env_profile.set_entry_flag(prof, eid, pinned=new_val)
            env_profile.save_profile(prof, self.env_profile_path)
            notice = f"「{target['category']}」已{'置顶 Pin' if new_val else '取消 Pin'}"

        elif action == "set_git_default":
            name = str(args.get("name") or "").strip()
            email = str(args.get("email") or "").strip()
            prof["git_identity_default"] = {"name": name, "email": email}
            env_profile.save_profile(prof, self.env_profile_path)
            if name or email:
                notice = f"已保存本机默认 Git 身份：{name} <{email}>".strip()
            else:
                notice = "已清空本机默认 Git 身份（将回退至 Git 全局配置）"

        elif action == "toggle_auto_detect":
            val = args.get("auto_detect")
            prof["auto_detect"] = bool(val) if isinstance(val, bool) else (not bool(prof.get("auto_detect", True)))
            env_profile.save_profile(prof, self.env_profile_path)
            notice = f"自动运行时探测已{'开启' if prof['auto_detect'] else '关闭'}"

        elif action == "detect_init":
            target_ws = ws if (ws is not None and ws.is_dir()) else self.plugin_root
            is_git = (target_ws / ".git").exists()
            rt = env_profile.probe_host_runtime(target_ws, is_git_repo=is_git)
            force = bool(args.get("force", False))
            existing_ids = {e["id"] for e in (prof.get("entries") or [])}
            added: List[str] = []

            eff_git = (rt.get("git") or {}).get("identity_effective") or {}
            cur_gid = prof.get("git_identity_default") or {}
            if (not cur_gid.get("name") and eff_git.get("name")) or force:
                prof["git_identity_default"] = {
                    "name": eff_git.get("name") or cur_gid.get("name") or "",
                    "email": eff_git.get("email") or cur_gid.get("email") or "",
                }

            py_rt = rt.get("python") or {}
            if py_rt.get("executable") and ("env_python" not in existing_ids or force):
                stub_note = "系统默认 python 指向 WindowsApps 空壳，" if py_rt.get("is_windowsapps_stub") else ""
                prof, _, _ = env_profile.upsert_entry(
                    prof,
                    category="Python",
                    value=f"{stub_note}本机真实可用解释器为 {py_rt['executable']}",
                    entry_id="env_python",
                    scope="always",
                    pinned=True,
                )
                added.append("Python")

            git_rt = rt.get("git") or {}
            if (git_rt.get("proxy") or "manager" in (git_rt.get("credential_helper") or "").lower()) and (
                "env_git_push" not in existing_ids or force
            ):
                parts: List[str] = []
                if git_rt.get("proxy"):
                    parts.append(f"代理 {git_rt['proxy']}（后台推送带 -c http.proxy={git_rt['proxy']}）")
                if "manager" in (git_rt.get("credential_helper") or "").lower():
                    parts.append("凭证助手 GCM（后台推送带 GCM_INTERACTIVE=never 避免卡死）")
                prof, _, _ = env_profile.upsert_entry(
                    prof,
                    category="Git 推送",
                    value="；".join(parts),
                    entry_id="env_git_push",
                    scope="always",
                    pinned=True,
                )
                added.append("Git 推送")

            env_profile.save_profile(prof, self.env_profile_path)
            notice = f"自动探测完成，新增/写入 {len(added)} 项（{', '.join(added)}）" if added else "自动探测完成，现有条目已覆盖全部探测项"

        else:
            return {"isError": True, "content": [{"type": "text", "text": f"不支持的本机环境操作：{action}"}]}

        dash = None
        if auto_render and ws is not None and (rolling_engine.handoff_dir(ws) / "HANDOFF.md").is_file():
            self._rerender_workspace(ws)
            dash = self._build_dashboard(ws)

        payload = self._build_host_env_payload(ws)
        payload["notice"] = notice
        if dash is not None:
            payload["dashboard"] = dash
        return {
            "content": [{"type": "text", "text": notice}],
            "structuredContent": payload,
        }

    def tool_mutate_repo_git_identity(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ws = self._resolve_workspace(args.get("workspace"))
        if ws is None:
            return {"isError": True, "content": [{"type": "text", "text": "请先打开一个有效的 Git 工作区。"}]}

        action = str(args.get("action") or "").strip().lower()
        auto_render = bool(args.get("auto_render", True))
        if action == "set":
            name = str(args.get("name") or "").strip() or None
            email = str(args.get("email") or "").strip() or None
            res = env_profile.set_repo_git_identity(ws, name=name, email=email)
            if not res.get("ok"):
                return {"isError": True, "content": [{"type": "text", "text": str(res.get("error") or "设置项目 Git 身份失败")}]}
            notice = f"已设置当前仓库局部 Git 身份：{res['effective_identity'].get('display') or ''}"
        elif action == "reset":
            res = env_profile.reset_repo_git_identity(ws)
            if not res.get("ok"):
                return {"isError": True, "content": [{"type": "text", "text": str(res.get("error") or "重置项目 Git 身份失败")}]}
            notice = "已清除当前仓库局部 Git 身份，恢复为本机默认"
        else:
            return {"isError": True, "content": [{"type": "text", "text": f"不支持的 Git 身份操作：{action}"}]}

        dash = None
        if auto_render and (rolling_engine.handoff_dir(ws) / "HANDOFF.md").is_file():
            self._rerender_workspace(ws)
            dash = self._build_dashboard(ws)

        payload = self._build_host_env_payload(ws)
        payload["notice"] = notice
        if dash is not None:
            payload["dashboard"] = dash
        return {
            "content": [{"type": "text", "text": notice}],
            "structuredContent": payload,
        }

    def _run_app_bootstrap(self, args: Dict[str, Any], *, write_file: bool) -> Dict[str, Any]:
        raw_ws = str(
            args.get("workspace") if args.get("workspace") is not None else (args.get("workspace_dir") or "")
        ).strip()
        if write_file and not raw_ws:
            return {"isError": True, "content": [{"type": "text", "text": "写入 bootstrap.md 必须先填写有效的项目目录路径。"}]}

        cli_args = ["bootstrap"]
        if raw_ws:
            cand = Path(raw_ws).expanduser()
            if not cand.is_dir():
                return {"isError": True, "content": [{"type": "text", "text": f"项目目录不存在：{raw_ws}"}]}
            ws_res = cand.resolve()
            self._record_workspace(ws_res)
            cli_args.extend(["--workspace", str(ws_res)])

        raw_tags = args.get("tags")
        clean_tags = pitfalls_store.normalize_tags([raw_tags] if isinstance(raw_tags, str) else raw_tags)
        if clean_tags:
            cli_args.append("--tags")
            cli_args.extend(clean_tags)
        if args.get("max_items") is not None:
            cli_args.extend(["--max-items", str(int(args["max_items"]))])
        if args.get("project_brief"):
            cli_args.append(f"--project-brief={str(args['project_brief'])}")
        if write_file:
            cli_args.append("--write-file")

        ok, data = self._run_cli_subprocess(cli_args, timeout_sec=DEFAULT_CLI_TIMEOUT_SEC)
        if not ok:
            return {
                "isError": True,
                "content": [{"type": "text", "text": str(data.get("error") or "生成启动包失败")}],
                "structuredContent": data,
            }

        summary = (
            f"已写入 {data['written_path']}"
            if write_file and data.get("written_path")
            else f"bootstrap: {data.get('matched_count', 0)} items, {data.get('byte_size', 0)} bytes"
        )
        return {
            "content": [{"type": "text", "text": summary}],
            "structuredContent": data,
        }

    def tool_app_bootstrap_preview(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return self._run_app_bootstrap(args, write_file=False)

    def tool_app_bootstrap_write(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return self._run_app_bootstrap(args, write_file=True)

    def tool_app_pitfalls_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw_tags = args.get("tags")
        res = pitfalls_store.list_pitfalls(
            tags=[raw_tags] if isinstance(raw_tags, str) else raw_tags,
            data_dir=self.data_dir,
        )
        return {
            "content": [{"type": "text", "text": f"pitfalls: {res['total_pitfalls']} total"}],
            "structuredContent": res,
        }

    def tool_app_pitfalls_upsert(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pid = str(args.get("id") or "").strip()
        rule = str(args.get("rule") or "").strip()
        raw_tags = args.get("tags")
        tags = [raw_tags] if isinstance(raw_tags, str) else raw_tags
        try:
            op_res = pitfalls_store.promote_pitfall(
                pitfall_id=pid,
                tags=tags or [],
                rule=rule,
                why=str(args.get("why") or ""),
                severity=str(args.get("severity") or "high"),
                source_project=str(args.get("source_project") or ""),
                data_dir=self.data_dir,
            )
        except ValueError as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        listed = pitfalls_store.list_pitfalls(data_dir=self.data_dir)
        payload = {
            **op_res,
            "items": listed["items"],
            "available_tags": listed["available_tags"],
            "notice": f"已{'更新' if op_res['operation'] == 'updated' else '新增'}踩坑条目「{pid}」",
        }
        return {
            "content": [{"type": "text", "text": payload["notice"]}],
            "structuredContent": payload,
        }

    def tool_app_pitfalls_delete(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pid = str(args.get("id") or "").strip()
        try:
            del_res = pitfalls_store.delete_pitfall(self.data_dir, pid)
        except ValueError as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        if not del_res.get("deleted"):
            return {"isError": True, "content": [{"type": "text", "text": f"未找到踩坑条目：{pid}"}]}
        listed = pitfalls_store.list_pitfalls(data_dir=self.data_dir)
        payload = {
            **del_res,
            "items": listed["items"],
            "available_tags": listed["available_tags"],
            "notice": f"已删除踩坑条目「{pid}」",
        }
        return {
            "content": [{"type": "text", "text": payload["notice"]}],
            "structuredContent": payload,
        }

    def _run_cli_subprocess(
        self,
        cli_args: List[str],
        timeout_sec: float = DEFAULT_CLI_TIMEOUT_SEC,
    ) -> Tuple[bool, Dict[str, Any]]:
        """
        Invoke `cli/main.py` in an isolated child Python 3 process (using this server's
        real `sys.executable`) with a hard wall-clock timeout so a hung Git call or
        corrupt filesystem can never stall the long-lived stdio MCP server.
        """
        safe_timeout = max(0.5, min(float(timeout_sec), MAX_CLI_TIMEOUT_SEC))
        cmd = [sys.executable, "-X", "utf8", str(self.plugin_root / "cli" / "main.py"), *cli_args]
        env = os.environ.copy()
        env[env_profile.DATA_DIR_ENV_VAR] = str(self.data_dir)
        env["PYTHONUTF8"] = "1"
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.plugin_root),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=safe_timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return False, {
                "ok": False,
                "timed_out": True,
                "timeout_sec": safe_timeout,
                "error": f"CLI subprocess timed out after {safe_timeout:.1f}s and was terminated cleanly.",
            }
        except Exception as exc:
            return False, {
                "ok": False,
                "error": f"Failed to spawn CLI subprocess: {exc}",
            }

        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        parsed: Optional[Dict[str, Any]] = None
        if stdout:
            try:
                obj = json.loads(stdout)
                if isinstance(obj, dict):
                    parsed = obj
            except Exception:
                parsed = None

        if proc.returncode != 0:
            if parsed is not None:
                parsed.setdefault("ok", False)
                parsed["returncode"] = proc.returncode
                return False, parsed
            err_msg = stderr or stdout or f"CLI exited with code {proc.returncode}"
            return False, {"ok": False, "returncode": proc.returncode, "error": err_msg}

        if parsed is None:
            return False, {
                "ok": False,
                "error": f"Unexpected non-JSON CLI output: {(stdout or stderr)[:400]}",
            }
        return True, parsed

    def _build_prepare_slim_payload(
        self,
        ws: Path,
        cli_data: Dict[str, Any],
        max_bytes: int = PREPARE_INLINE_MAX_BYTES,
    ) -> Tuple[str, Dict[str, Any]]:
        """
        Build a strictly <= 3 KB UTF-8 inline response for `dev_handoff_run(action='prepare')`.
        Disk artifacts (`pending_brief.md` & `pending_meta.json`) remain full-fidelity for
        `assemble` and offline fallback, while the live session receives only the minimal
        context needed to author `delta` in a single follow-up `assemble` call.
        """
        state = rolling_engine.load_state(ws)
        meta = rolling_engine.load_pending_meta(ws) or {}
        probe_data = meta.get("probe_data") if isinstance(meta.get("probe_data"), dict) else {}

        hdir = rolling_engine.handoff_dir(ws)
        brief_path = Path(str(cli_data.get("brief_path") or (hdir / rolling_engine.PENDING_BRIEF_NAME)))
        meta_path = Path(str(cli_data.get("meta_path") or (hdir / rolling_engine.PENDING_META_NAME)))
        brief_chars = brief_path.stat().st_size if brief_path.is_file() else 0
        brief_toks = int(cli_data.get("brief_tokens_est") or 0)
        target_round = int(cli_data.get("target_round") or (int(state.get("current_round", 0)) + 1))

        metrics = cli_data.get("dehydration_metrics") or {}
        comp_pct = round(float(metrics.get("compression_ratio", 0.0)) * 100, 1)

        mem = state.get("memory") or {}
        cold_text = str(mem.get("cold") or "").strip()
        warm_text = str(mem.get("warm") or "").strip()
        hot_text = str(mem.get("hot") or "").strip()

        plan = state.get("plan") or {}
        completed_list = [str(x).strip() for x in (plan.get("completed") or []) if str(x).strip()]
        current_task = str(plan.get("current_task") or "").strip()
        next_steps = [str(x).strip() for x in (plan.get("next_steps") or []) if str(x).strip()]

        raw_changed = probe_data.get("changed_files") or []
        changed_files = [str(p).strip() for p in raw_changed if isinstance(p, str) and p.strip()]

        focus_paths = [
            str(f.get("path") or "").strip()
            for f in (state.get("focus_files") or [])
            if isinstance(f, dict) and str(f.get("path") or "").strip()
        ]
        active_pitfalls_raw, sleeping_count = pitfall_manager.select_active_pitfalls(
            state.get("pitfalls") or [],
            list(changed_files) + focus_paths,
        )
        active_pitfalls = [
            {"id": str(p.get("id") or "?"), "rule": str(p.get("rule") or "").strip()}
            for p in active_pitfalls_raw
        ]

        delta_hint = (
            "delta keys: round_hot, promoted_warm, merged_cold, "
            "updated_plan{completed,current_task,next_steps}, "
            "pitfall_ops{add,merge,retire}, focus_files[{path,reason}] | "
            "assemble optional: promote_pitfalls[{id,tags,rule,why,severity,source_project}]"
        )

        def _render(
            cold_val: str,
            warm_val: str,
            hot_val: str,
            comp_items: List[str],
            pit_items: List[Dict[str, str]],
            chg_items: List[str],
            chg_extra: int,
        ) -> str:
            lines: List[str] = [
                f"[prepare ok] inline_ready=true | target_round=R{target_round} | compression={comp_pct}% | brief=~{brief_toks} tok",
                f"offline_fallback: brief_path={brief_path} | meta_path={meta_path}",
                f"Cold: {cold_val or '(empty)'}",
                f"Warm: {warm_val or '(empty)'}",
                f"Hot: {hot_val or '(empty)'}",
                f"Plan.completed: {json.dumps(comp_items, ensure_ascii=False)}",
                f"Plan.current_task: {current_task or '(none)'}",
                f"Plan.next_steps: {json.dumps(next_steps, ensure_ascii=False)}",
            ]
            if pit_items:
                pit_lines = [f"  - {p['id']}: {p['rule']}" for p in pit_items]
                sleep_note = f" (+{sleeping_count} sleeping)" if sleeping_count else ""
                lines.append(f"Active Pitfalls ({len(pit_items)}{sleep_note}):")
                lines.extend(pit_lines)
            else:
                sleep_note = f" ({sleeping_count} sleeping)" if sleeping_count else ""
                lines.append(f"Active Pitfalls: (none){sleep_note}")

            if chg_items:
                chg_str = ", ".join(chg_items)
                if chg_extra > 0:
                    chg_str += f", ...(+{chg_extra})"
                lines.append(f"Git Changed/Untracked ({len(changed_files)}): {chg_str}")
            else:
                lines.append("Git Changed/Untracked: (clean)")

            lines.append(delta_hint)
            return "\n".join(lines)

        cur_cold = cold_text
        cur_warm = warm_text
        cur_hot = hot_text
        cur_completed = list(completed_list)
        cur_pitfalls = [dict(p) for p in active_pitfalls]
        cur_changed = list(changed_files)
        cur_changed_extra = 0
        trimmed_stages: List[str] = []

        text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        def _over() -> bool:
            return len(text_out.encode("utf-8")) > max_bytes

        # 1. Priority 1: truncate Cold first while preserving Warm / Hot / Plan
        if _over() and cur_cold:
            trimmed_stages.append("cold")
            excess = len(text_out.encode("utf-8")) - max_bytes
            cold_bytes = len(cur_cold.encode("utf-8"))
            target_cold = max(0, cold_bytes - excess - 24)
            cur_cold = (
                _truncate_utf8_bytes(cur_cold, target_cold, suffix="...(truncated)")
                if target_cold >= 32
                else "(truncated; see brief_path)"
            )
            text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        # 2. Priority 2: cap changed_files path list
        for cap in (15, 8, 4):
            if _over() and len(cur_changed) > cap:
                if "changed_files" not in trimmed_stages:
                    trimmed_stages.append("changed_files")
                cur_changed = changed_files[:cap]
                cur_changed_extra = len(changed_files) - cap
                text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        # 3. Priority 3: shorten active pitfall rule text (keep every id)
        for rule_cap in (120, 70):
            if _over() and cur_pitfalls:
                if "pitfall_rules" not in trimmed_stages:
                    trimmed_stages.append("pitfall_rules")
                cur_pitfalls = [
                    {"id": p["id"], "rule": _truncate_utf8_bytes(p["rule"], rule_cap, suffix="...")}
                    for p in cur_pitfalls
                ]
                text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        # 4. Priority 4: trim older Plan.completed entries
        for comp_cap in (4, 2):
            if _over() and len(cur_completed) > comp_cap:
                if "plan_completed" not in trimmed_stages:
                    trimmed_stages.append("plan_completed")
                cur_completed = ["..."] + completed_list[-comp_cap:]
                text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        # 5. Priority 5 (extreme fallback): trim Warm tail, then Hot tail
        if _over() and cur_warm:
            trimmed_stages.append("warm")
            excess = len(text_out.encode("utf-8")) - max_bytes
            target_warm = max(80, len(cur_warm.encode("utf-8")) - excess - 24)
            cur_warm = _truncate_utf8_bytes(cur_warm, target_warm, suffix="...(truncated)")
            text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        if _over() and cur_hot:
            trimmed_stages.append("hot")
            excess = len(text_out.encode("utf-8")) - max_bytes
            target_hot = max(120, len(cur_hot.encode("utf-8")) - excess - 24)
            cur_hot = _truncate_utf8_bytes(cur_hot, target_hot, suffix="...(truncated)")
            text_out = _render(cur_cold, cur_warm, cur_hot, cur_completed, cur_pitfalls, cur_changed, cur_changed_extra)

        # 6. Absolute byte-cap guarantee
        if _over():
            trimmed_stages.append("hard_cap")
            text_out = _truncate_utf8_bytes(text_out, max_bytes, suffix="...")

        slim_bytes = len(text_out.encode("utf-8"))
        structured = {
            "ok": True,
            "inline_ready": True,
            "target_round": target_round,
            "compression_pct": comp_pct,
            "brief_path": str(brief_path),
            "meta_path": str(meta_path),
            "brief_chars": brief_chars,
            "brief_tokens_est": brief_toks,
            "slim_bytes": slim_bytes,
            "slim_max_bytes": max_bytes,
            "trimmed": trimmed_stages,
            "previous_memory": {
                "cold": cur_cold,
                "warm": cur_warm,
                "hot": cur_hot,
            },
            "previous_plan": {
                "completed": cur_completed,
                "current_task": current_task,
                "next_steps": next_steps,
            },
            "active_pitfalls": cur_pitfalls,
            "sleeping_pitfalls_count": sleeping_count,
            "changed_files": cur_changed,
            "changed_files_total": len(changed_files),
            "dehydration_metrics": {
                "compression_ratio": metrics.get("compression_ratio", 0.0),
                "dehydrated_tokens_est": metrics.get("dehydrated_tokens_est", 0),
                "rounds_count": metrics.get("rounds_count", 0),
            },
        }
        return text_out, structured

    def tool_dev_handoff_run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Single lazy-loaded main-chat MCP tool for zero-sandbox, zero-approval handoff execution:
          - prepare         : Probe + dehydrate -> persists pending_brief.md & pending_meta.json, returns <=3KB slim inline context
          - assemble        : Atomically persists delta.json first, rolls state & renders HANDOFF.md, optionally batch-promotes pitfalls
          - render          : Re-render HANDOFF.md from existing state.json + live probe
          - probe           : Run deterministic workspace/Git/stack/host_env probe
          - search          : Search local Antigravity conversations by title keyword
          - env_profile     : Manage user-level persistent Host Env profile (show|init|set|set-git-identity|remove|enable|disable|pin|unpin)
          - git_identity    : Inspect/set/reset repo-local Git commit identity override (show|set|reset)
          - bootstrap       : Generate <=12KB Project Bootstrap Pack (host fingerprint + global & tag-matched pitfalls)
          - promote_pitfall : Upsert a cross-project pitfall into PLUGIN_DATA/pitfalls.json
          - list_pitfalls   : List cross-project pitfalls from PLUGIN_DATA/pitfalls.json
        """
        action = str(args.get("action") or "").strip().lower()
        try:
            timeout_sec = float(args.get("timeout_sec", DEFAULT_CLI_TIMEOUT_SEC))
        except Exception:
            timeout_sec = DEFAULT_CLI_TIMEOUT_SEC

        def _require_ws() -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
            raw_ws = str(args.get("workspace") or "").strip()
            if not raw_ws:
                return None, {"isError": True, "content": [{"type": "text", "text": f"action='{action}' requires an explicit 'workspace' directory path."}]}
            cand = Path(raw_ws).expanduser()
            if not cand.is_dir():
                return None, {"isError": True, "content": [{"type": "text", "text": f"Workspace directory does not exist: {raw_ws}"}]}
            ws_res = cand.resolve()
            self._record_workspace(ws_res)
            return ws_res, None

        if action == "prepare":
            ws, err = _require_ws()
            if err is not None or ws is None:
                return err  # type: ignore[return-value]
            cli_args = ["prepare", "--workspace", str(ws)]
            if args.get("conv_id"):
                cli_args.extend(["--conv-id", str(args["conv_id"]).strip()])
            if args.get("transcript"):
                cli_args.extend(["--transcript", str(args["transcript"]).strip()])
            if args.get("after_step") is not None:
                cli_args.extend(["--after-step", str(int(args["after_step"]))])
            if args.get("full"):
                cli_args.append("--full")
            if args.get("max_tokens") is not None:
                cli_args.extend(["--max-tokens", str(int(args["max_tokens"]))])

            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": str(data.get("error") or "prepare failed")}],
                    "structuredContent": data,
                }

            text_out, slim_data = self._build_prepare_slim_payload(ws, data)
            return {
                "content": [{"type": "text", "text": text_out}],
                "structuredContent": slim_data,
            }

        if action == "assemble":
            ws, err = _require_ws()
            if err is not None or ws is None:
                return err  # type: ignore[return-value]
            hdir = rolling_engine.handoff_dir(ws)
            delta_path = (
                Path(str(args["delta_path"])).expanduser().resolve()
                if args.get("delta_path")
                else (hdir / rolling_engine.DELTA_FILE_NAME)
            )
            delta_persisted = False

            if "delta" in args and args["delta"] is not None:
                raw_delta = args["delta"]
                if isinstance(raw_delta, str):
                    try:
                        parsed_delta = json.loads(raw_delta)
                    except Exception as exc:
                        return {
                            "isError": True,
                            "content": [{"type": "text", "text": f"Invalid delta JSON string: {exc}"}],
                        }
                elif isinstance(raw_delta, dict):
                    parsed_delta = raw_delta
                else:
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "Invalid 'delta' argument: must be a JSON object or JSON object string."}],
                    }
                if not isinstance(parsed_delta, dict):
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "Invalid 'delta' argument: root must be a JSON object."}],
                    }
                # Always persist delta.json atomically on disk BEFORE assembling (audit trail & retry safety)
                hdir.mkdir(parents=True, exist_ok=True)
                token_utils.ensure_git_exclude(ws)
                token_utils.atomic_write_text(
                    delta_path,
                    json.dumps(parsed_delta, ensure_ascii=False, indent=2) + "\n",
                )
                delta_persisted = True
            elif not delta_path.is_file():
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": f"delta.json not found at {delta_path}. Pass 'delta' object or write delta.json first."}],
                }

            cli_args = ["assemble", "--workspace", str(ws), "--delta", str(delta_path)]
            if args.get("conv_id"):
                cli_args.extend(["--conv-id", str(args["conv_id"]).strip()])
            if args.get("ttl_rounds") is not None:
                cli_args.extend(["--ttl-rounds", str(int(args["ttl_rounds"]))])
            if args.get("max_tokens") is not None:
                cli_args.extend(["--max-tokens", str(int(args["max_tokens"]))])
            if args.get("host_env_budget") is not None:
                cli_args.extend(["--host-env-budget", str(int(args["host_env_budget"]))])
            if args.get("no_guardrails"):
                cli_args.append("--no-guardrails")
            if args.get("use_cached_probe"):
                cli_args.append("--use-cached-probe")
            if args.get("dry_run"):
                cli_args.append("--dry-run")

            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            data["delta_path"] = str(delta_path)
            data["delta_persisted"] = delta_persisted
            if not ok:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": str(data.get("error") or "assemble failed")}],
                    "structuredContent": data,
                }

            promoted_note = ""
            raw_promote = args.get("promote_pitfalls")
            if raw_promote is not None and raw_promote != [] and not args.get("dry_run"):
                batch_res = pitfalls_store.promote_pitfalls_batch(
                    raw_promote,
                    default_source_project=ws.name,
                    data_dir=self.data_dir,
                )
                data["promoted_pitfalls"] = batch_res
                p_warns = batch_res.get("warnings") or []
                promoted_note = f" | promoted={batch_res.get('succeeded', 0)}"
                if p_warns:
                    promoted_note += f" (warnings={len(p_warns)}: {p_warns[0]})"

            summary = (
                f"[assemble ok] Round {data.get('current_round', '?')} | "
                f"core={data.get('core_tokens_est', 0)}/4000 + host_env={data.get('host_env_tokens_est', 0)}/{data.get('host_env_budget', 500)} "
                f"= {data.get('total_tokens_est', 0)}/{data.get('total_max_tokens', 4500)} tok | "
                f"trim={data.get('trim_applied', 'none')} | "
                f"pitfalls={data.get('active_pitfalls_count', 0)} active / {data.get('sleeping_pitfalls_count', 0)} sleeping / "
                f"{data.get('newly_archived_pitfalls_count', 0)} archived{promoted_note} | "
                f"handoff={data.get('handoff_path', '')}"
            )
            return {
                "content": [{"type": "text", "text": summary}],
                "structuredContent": data,
            }

        if action == "render":
            ws, err = _require_ws()
            if err is not None or ws is None:
                return err  # type: ignore[return-value]
            cli_args = ["render", "--workspace", str(ws)]
            if args.get("max_tokens") is not None:
                cli_args.extend(["--max-tokens", str(int(args["max_tokens"]))])
            if args.get("host_env_budget") is not None:
                cli_args.extend(["--host-env-budget", str(int(args["host_env_budget"]))])
            if args.get("no_guardrails"):
                cli_args.append("--no-guardrails")
            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {"isError": True, "content": [{"type": "text", "text": str(data.get("error") or "render failed")}], "structuredContent": data}
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data}

        if action == "probe":
            ws, err = _require_ws()
            if err is not None or ws is None:
                return err  # type: ignore[return-value]
            ok, data = self._run_cli_subprocess(["probe", "--workspace", str(ws)], timeout_sec=timeout_sec)
            if not ok:
                return {"isError": True, "content": [{"type": "text", "text": str(data.get("error") or "probe failed")}], "structuredContent": data}
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data}

        if action == "search":
            cli_args = ["search"]
            if args.get("query"):
                cli_args.extend(["--query", str(args["query"])])
            if args.get("limit") is not None:
                cli_args.extend(["--limit", str(int(args["limit"]))])
            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {"isError": True, "content": [{"type": "text", "text": str(data.get("error") or "search failed")}], "structuredContent": data}
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data}

        if action == "env_profile":
            subaction = str(args.get("subaction") or "show").strip().lower()
            valid_sub = ("show", "init", "set", "set-git-identity", "remove", "enable", "disable", "pin", "unpin")
            if subaction not in valid_sub:
                return {"isError": True, "content": [{"type": "text", "text": f"Invalid env_profile subaction '{subaction}'. Expected one of {valid_sub}."}]}
            cli_args = ["env-profile", subaction]
            if args.get("workspace"):
                cli_args.extend(["--workspace", str(Path(str(args["workspace"])).expanduser().resolve())])
            if args.get("id"):
                cli_args.extend(["--id", str(args["id"]).strip()])
            if args.get("category"):
                cli_args.extend(["--category", str(args["category"]).strip()])
            if args.get("value"):
                cli_args.extend(["--value", str(args["value"]).strip()])
            if args.get("scope"):
                cli_args.extend(["--scope", str(args["scope"]).strip()])
            if args.get("pinned") is True:
                cli_args.append("--pinned")
            elif args.get("pinned") is False:
                cli_args.append("--no-pinned")
            if args.get("disabled"):
                cli_args.append("--disabled")
            if args.get("name") is not None:
                cli_args.extend(["--name", str(args["name"])])
            if args.get("email") is not None:
                cli_args.extend(["--email", str(args["email"])])
            if args.get("force"):
                cli_args.append("--force")
            if args.get("render"):
                cli_args.append("--render")
            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {"isError": True, "content": [{"type": "text", "text": str(data.get("error") or "env_profile failed")}], "structuredContent": data}
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data}

        if action == "git_identity":
            ws, err = _require_ws()
            if err is not None or ws is None:
                return err  # type: ignore[return-value]
            subaction = str(args.get("subaction") or "show").strip().lower()
            valid_sub = ("show", "set", "reset")
            if subaction not in valid_sub:
                return {"isError": True, "content": [{"type": "text", "text": f"Invalid git_identity subaction '{subaction}'. Expected one of {valid_sub}."}]}
            cli_args = ["git-identity", subaction, "--workspace", str(ws)]
            if args.get("name") is not None:
                cli_args.extend(["--name", str(args["name"])])
            if args.get("email") is not None:
                cli_args.extend(["--email", str(args["email"])])
            if args.get("render"):
                cli_args.append("--render")
            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {"isError": True, "content": [{"type": "text", "text": str(data.get("error") or "git_identity failed")}], "structuredContent": data}
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data}

        if action == "bootstrap":
            # Keep Schema concise on `workspace`, while accepting `workspace_dir` alias internally
            raw_ws = str(
                args.get("workspace") if args.get("workspace") is not None else (args.get("workspace_dir") or "")
            ).strip()
            cli_args = ["bootstrap"]
            if raw_ws:
                cand = Path(raw_ws).expanduser()
                if not cand.is_dir():
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Workspace directory does not exist: {raw_ws}"}],
                    }
                ws_res = cand.resolve()
                self._record_workspace(ws_res)
                cli_args.extend(["--workspace", str(ws_res)])

            raw_tags = args.get("tags")
            clean_tags = pitfalls_store.normalize_tags([raw_tags] if isinstance(raw_tags, str) else raw_tags)
            if clean_tags:
                cli_args.append("--tags")
                cli_args.extend(clean_tags)
            if args.get("max_items") is not None:
                cli_args.extend(["--max-items", str(int(args["max_items"]))])
            if args.get("write_file"):
                cli_args.append("--write-file")

            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": str(data.get("error") or "bootstrap failed")}],
                    "structuredContent": data,
                }
            pack_md = str(data.get("bootstrap_markdown") or "")
            if data.get("written_path"):
                text_out = f"[bootstrap written: {data['written_path']}]\n\n{pack_md}"
            else:
                text_out = pack_md
            return {
                "content": [{"type": "text", "text": text_out}],
                "structuredContent": data,
            }

        if action == "promote_pitfall":
            pid = str(args.get("id") or "").strip()
            rule = str(args.get("rule") or "").strip()
            raw_tags = args.get("tags")
            clean_tags = pitfalls_store.normalize_tags([raw_tags] if isinstance(raw_tags, str) else raw_tags)
            if not pid or not rule or not clean_tags:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": "action='promote_pitfall' requires non-empty 'id', 'tags', and 'rule'."}],
                }
            cli_args = [
                "promote-pitfall",
                f"--id={pid}",
                f"--rule={rule}",
                "--tags",
                *clean_tags,
            ]
            if args.get("why") is not None:
                cli_args.append(f"--why={str(args['why'])}")
            if args.get("severity") is not None:
                cli_args.append(f"--severity={str(args['severity']).strip().lower()}")
            if args.get("source_project") is not None:
                cli_args.append(f"--source-project={str(args['source_project'])}")

            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": str(data.get("error") or "promote_pitfall failed")}],
                    "structuredContent": data,
                }
            return {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "structuredContent": data,
            }

        if action == "list_pitfalls":
            cli_args = ["list-pitfalls"]
            raw_tags = args.get("tags")
            clean_tags = pitfalls_store.normalize_tags([raw_tags] if isinstance(raw_tags, str) else raw_tags)
            if clean_tags:
                cli_args.append("--tags")
                cli_args.extend(clean_tags)
            ok, data = self._run_cli_subprocess(cli_args, timeout_sec=timeout_sec)
            if not ok:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": str(data.get("error") or "list_pitfalls failed")}],
                    "structuredContent": data,
                }
            return {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "structuredContent": data,
            }

        return {
            "isError": True,
            "content": [{"type": "text", "text": f"Unsupported action '{action}'. Expected one of: prepare, assemble, render, probe, search, env_profile, git_identity, bootstrap, promote_pitfall, list_pitfalls."}],
        }

    # ---- JSON-RPC 2.0 Dispatcher ----

    def list_tools_payload(self) -> List[Dict[str, Any]]:
        app_only = {"ui": {"visibility": ["app"]}}
        return [
            {
                "name": "open_dev_handoff",
                "title": "Dev 助手",
                "description": "Open the Dev Handoff side pane to browse handoff cards, inspect/edit HANDOFF.md, manage scoped pitfalls, and attach or copy context.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string", "description": "Optional target workspace directory path."},
                    },
                },
                "_meta": {
                    "ui": {"resourceUri": APP_URI},
                    "com.google.antigravity/ui": {
                        "entrypoints": [
                            {"type": "aux_pane", "title": "Dev 助手"},
                            {"type": "global", "title": "Dev 助手"},
                        ]
                    },
                },
            },
            {
                "name": "dev_handoff_run",
                "title": "Run Dev Handoff Pipeline",
                "description": (
                    "Lazy MCP runner for dev-handoff without terminal sandbox retries: "
                    "prepare (persists pending_brief.md & pending_meta.json, returns <=3KB slim inline context with inline_ready=true), "
                    "assemble (atomically persists delta.json first, rolls 3-tier memory + pitfall TTL, renders HANDOFF.md, and optionally batch-upserts promote_pitfalls), "
                    "render, probe, search, env_profile, git_identity, "
                    "bootstrap (<=12KB new-project fingerprint + global/tag pitfalls), promote_pitfall, and list_pitfalls."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "prepare",
                                "assemble",
                                "render",
                                "probe",
                                "search",
                                "env_profile",
                                "git_identity",
                                "bootstrap",
                                "promote_pitfall",
                                "list_pitfalls",
                            ],
                            "description": "Pipeline action to execute.",
                        },
                        "workspace": {"type": "string", "description": "Target workspace root path."},
                        "conv_id": {"type": "string", "description": "Antigravity conversation UUID (optional for prepare/assemble)."},
                        "transcript": {"type": "string", "description": "Explicit transcript JSONL path (optional for prepare)."},
                        "after_step": {"type": "integer", "description": "Incremental step_index watermark (optional for prepare)."},
                        "full": {"type": "boolean", "description": "Read full transcript ignoring watermark (optional for prepare)."},
                        "delta": {
                            "type": "object",
                            "description": "Structured delta.json object for assemble (atomically persisted to .handoff/delta.json before assembling).",
                        },
                        "delta_path": {"type": "string", "description": "Optional custom delta.json path for assemble."},
                        "promote_pitfalls": {
                            "type": "array",
                            "description": "Optional batch of cross-project pitfalls to upsert into global PLUGIN_DATA/pitfalls.json during assemble.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "string"},
                                    "tags": {"type": "array", "items": {"type": "string"}},
                                    "rule": {"type": "string"},
                                    "why": {"type": "string"},
                                    "severity": {"type": "string", "enum": ["critical", "high", "normal"]},
                                    "source_project": {"type": "string"},
                                },
                                "required": ["id", "tags", "rule"],
                            },
                        },
                        "subaction": {"type": "string", "description": "Subaction for env_profile (show|init|set|set-git-identity|remove|enable|disable|pin|unpin) or git_identity (show|set|reset)."},
                        "id": {"type": "string", "description": "Entry ID for env_profile or kebab/snake-case pitfall ID for promote_pitfall."},
                        "category": {"type": "string", "description": "Category label for env_profile set."},
                        "value": {"type": "string", "description": "Environment description for env_profile set."},
                        "scope": {"type": "string", "description": "Scope for env_profile set ('always' or 'stack:java', etc.)."},
                        "pinned": {"type": "boolean", "description": "Pin flag for env_profile set."},
                        "disabled": {"type": "boolean", "description": "Disabled flag for env_profile set."},
                        "name": {"type": "string", "description": "Git user.name for env_profile set-git-identity or git_identity set."},
                        "email": {"type": "string", "description": "Git user.email for env_profile set-git-identity or git_identity set."},
                        "force": {"type": "boolean", "description": "Overwrite existing entries on env_profile init."},
                        "render": {"type": "boolean", "description": "Immediately re-render HANDOFF.md after env_profile or git_identity change."},
                        "query": {"type": "string", "description": "Title substring filter for search."},
                        "limit": {"type": "integer", "description": "Max results for search."},
                        "max_tokens": {"type": "integer", "description": "Optional token budget override."},
                        "host_env_budget": {"type": "integer", "description": "Optional Host Env budget override (default 500)."},
                        "timeout_sec": {"type": "number", "description": "Subprocess timeout in seconds (default 45, max 180)."},
                        "dry_run": {"type": "boolean", "description": "Dry-run assemble without mutating state.json / HANDOFF.md."},
                        "tags": {"type": "array", "items": {"type": "string"}, "description": "Scene/stack tags for bootstrap, promote_pitfall, or list_pitfalls."},
                        "max_items": {"type": "integer", "description": "Max pitfall items for bootstrap (default 15)."},
                        "write_file": {"type": "boolean", "description": "Write <workspace>/.antigravity/bootstrap.md during bootstrap."},
                        "rule": {"type": "string", "description": "Actionable single-sentence rule for promote_pitfall."},
                        "why": {"type": "string", "description": "Brief root cause for promote_pitfall."},
                        "severity": {"type": "string", "enum": ["critical", "high", "normal"], "description": "Severity for promote_pitfall (default high)."},
                        "source_project": {"type": "string", "description": "Source project name for promote_pitfall."},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "list_packs",
                "title": "List Handoff Packs",
                "description": "Internal app tool: discover local workspaces with .handoff/ packs and resolve conversation titles.",
                "inputSchema": {"type": "object", "properties": {}},
                "_meta": app_only,
            },
            {
                "name": "get_dashboard",
                "title": "Get Handoff Dashboard",
                "description": "Internal app tool: fetch workspace HANDOFF.md, token budget, pitfalls, archives, and pack cards.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"workspace": {"type": "string"}},
                },
                "_meta": app_only,
            },
            {
                "name": "set_workspace",
                "title": "Set Target Workspace",
                "description": "Internal app tool: switch and persist active workspace path for the handoff panel.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"workspace": {"type": "string"}},
                    "required": ["workspace"],
                },
                "_meta": app_only,
            },
            {
                "name": "save_handoff",
                "title": "Save HANDOFF.md",
                "description": "Internal app tool: atomically save edited HANDOFF.md and keep .git/info/exclude protected.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "markdown": {"type": "string"},
                    },
                    "required": ["markdown"],
                },
                "_meta": app_only,
            },
            {
                "name": "rerender_handoff",
                "title": "Re-render HANDOFF.md",
                "description": "Internal app tool: rebuild HANDOFF.md from state.json and fresh deterministic Git/code probe.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"workspace": {"type": "string"}},
                },
                "_meta": app_only,
            },
            {
                "name": "mutate_pitfall",
                "title": "Mutate Pitfall",
                "description": "Internal app tool: add, toggle_pin, or archive a scoped pitfall and optionally re-render HANDOFF.md.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "action": {"type": "string", "enum": ["add", "toggle_pin", "archive"]},
                        "id": {"type": "string"},
                        "scope": {"type": "string", "enum": ["global", "file"]},
                        "files": {"type": "array", "items": {"type": "string"}},
                        "rule": {"type": "string"},
                        "pinned": {"type": "boolean"},
                        "reason": {"type": "string"},
                        "auto_render": {"type": "boolean"},
                    },
                    "required": ["action"],
                },
                "_meta": app_only,
            },
            {
                "name": "copy_handoff",
                "title": "Copy Handoff to Clipboard",
                "description": "Internal app tool: write HANDOFF.md text to native OS clipboard without auto-sending.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "text": {"type": "string"},
                    },
                },
                "_meta": app_only,
            },
            {
                "name": "read_archive",
                "title": "Read Archive File",
                "description": "Internal app tool: read a markdown archive file under .handoff/archive/.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                    "required": ["filename"],
                },
                "_meta": app_only,
            },
            {
                "name": "reset_handoff",
                "title": "Reset Workspace Handoff",
                "description": "Internal app tool: backup and reset .handoff/state.json and HANDOFF.md.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "keep_archives": {"type": "boolean"},
                    },
                },
                "_meta": app_only,
            },
            {
                "name": "open_handoff_folder",
                "title": "Open Handoff Folder",
                "description": "Internal app tool: open .handoff directory in the OS file manager.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"workspace": {"type": "string"}},
                },
                "_meta": app_only,
            },
            {
                "name": "get_host_env",
                "title": "Get Persistent Host Env Profile",
                "description": "Internal app tool: fetch user-level env_profile.json, repo/default Git identity precedence, and <=500 token live preview.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"workspace": {"type": "string"}},
                },
                "_meta": app_only,
            },
            {
                "name": "mutate_host_env",
                "title": "Mutate Persistent Host Env Profile",
                "description": "Internal app tool: upsert/remove/toggle/detect entries or default Git identity in env_profile.json and optionally re-render HANDOFF.md.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "action": {
                            "type": "string",
                            "enum": ["upsert", "remove", "toggle_enabled", "toggle_pin", "set_git_default", "detect_init", "toggle_auto_detect"],
                        },
                        "id": {"type": "string"},
                        "category": {"type": "string"},
                        "value": {"type": "string"},
                        "scope": {"type": "string"},
                        "pinned": {"type": "boolean"},
                        "enabled": {"type": "boolean"},
                        "name": {"type": "string"},
                        "email": {"type": "string"},
                        "auto_detect": {"type": "boolean"},
                        "force": {"type": "boolean"},
                        "auto_render": {"type": "boolean"},
                    },
                    "required": ["action"],
                },
                "_meta": app_only,
            },
            {
                "name": "mutate_repo_git_identity",
                "title": "Mutate Repo-Local Git Identity",
                "description": "Internal app tool: set or reset repo-local .git/config user.name/email override (takes priority over profile default).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace": {"type": "string"},
                        "action": {"type": "string", "enum": ["set", "reset"]},
                        "name": {"type": "string"},
                        "email": {"type": "string"},
                        "auto_render": {"type": "boolean"},
                    },
                    "required": ["action", "workspace"],
                },
                "_meta": app_only,
            },
            {
                "name": "app_bootstrap_preview",
                "title": "Preview Project Bootstrap Pack",
                "description": "Internal app tool: generate <=12KB Project Bootstrap Pack preview from live host fingerprint and global/tag-matched pitfalls.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "workspace": {"type": "string"},
                        "project_brief": {"type": "string"},
                        "max_items": {"type": "integer"},
                    },
                },
                "_meta": app_only,
            },
            {
                "name": "app_bootstrap_write",
                "title": "Write Project Bootstrap Pack",
                "description": "Internal app tool: atomically write <workspace>/.antigravity/bootstrap.md and exclude it in .git/info/exclude.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "workspace": {"type": "string"},
                        "project_brief": {"type": "string"},
                        "max_items": {"type": "integer"},
                    },
                    "required": ["workspace"],
                },
                "_meta": app_only,
            },
            {
                "name": "app_pitfalls_list",
                "title": "List Global Pitfalls",
                "description": "Internal app tool: list all cross-project pitfalls and deduplicated tags from PLUGIN_DATA/pitfalls.json.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tags": {"type": "array", "items": {"type": "string"}},
                    },
                },
                "_meta": app_only,
            },
            {
                "name": "app_pitfalls_upsert",
                "title": "Upsert Global Pitfall",
                "description": "Internal app tool: create or update a pitfall in PLUGIN_DATA/pitfalls.json.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "severity": {"type": "string", "enum": ["critical", "high", "normal"]},
                        "rule": {"type": "string"},
                        "why": {"type": "string"},
                        "source_project": {"type": "string"},
                    },
                    "required": ["id", "tags", "rule"],
                },
                "_meta": app_only,
            },
            {
                "name": "app_pitfalls_delete",
                "title": "Delete Global Pitfall",
                "description": "Internal app tool: delete a pitfall by ID from PLUGIN_DATA/pitfalls.json.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                    },
                    "required": ["id"],
                },
                "_meta": app_only,
            },
        ]

    def process_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process a single JSON-RPC request and return the response dict (or None for notifications)."""
        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if req_id is None:
            return None

        if method == "initialize":
            proto = params.get("protocolVersion") or "2025-03-26"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": SERVER_INFO,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "resources": [
                        {
                            "uri": APP_URI,
                            "name": "Dev Handoff 面板",
                            "description": "Lightweight card-based panel for HANDOFF.md preview/edit, token budget, scoped pitfall lifecycle, and safe context loading.",
                            "mimeType": "text/html;profile=mcp-app",
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            }

        if method == "resources/read":
            uri = params.get("uri")
            if uri != APP_URI:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"}}
            html_path = self._get_html_path()
            if not html_path.is_file():
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": f"UI HTML not found: {html_path}"}}
            html_text = html_path.read_text(encoding="utf-8")
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {
                            "uri": APP_URI,
                            "mimeType": "text/html;profile=mcp-app",
                            "text": html_text,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                },
            }

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools_payload()}}

        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments") or {}
            dispatch = {
                "open_dev_handoff": self.tool_open_dev_handoff,
                "dev_handoff_run": self.tool_dev_handoff_run,
                "list_packs": self.tool_list_packs,
                "get_dashboard": self.tool_get_dashboard,
                "set_workspace": self.tool_set_workspace,
                "save_handoff": self.tool_save_handoff,
                "rerender_handoff": self.tool_rerender_handoff,
                "mutate_pitfall": self.tool_mutate_pitfall,
                "copy_handoff": self.tool_copy_handoff,
                "read_archive": self.tool_read_archive,
                "reset_handoff": self.tool_reset_handoff,
                "open_handoff_folder": self.tool_open_handoff_folder,
                "get_host_env": self.tool_get_host_env,
                "mutate_host_env": self.tool_mutate_host_env,
                "mutate_repo_git_identity": self.tool_mutate_repo_git_identity,
                "app_bootstrap_preview": self.tool_app_bootstrap_preview,
                "app_bootstrap_write": self.tool_app_bootstrap_write,
                "app_pitfalls_list": self.tool_app_pitfalls_list,
                "app_pitfalls_upsert": self.tool_app_pitfalls_upsert,
                "app_pitfalls_delete": self.tool_app_pitfalls_delete,
            }
            handler = dispatch.get(name)
            if not handler:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
            try:
                res = handler(args)
                return {"jsonrpc": "2.0", "id": req_id, "result": res}
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Tool error: {exc}"}],
                    },
                }

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def handle_request(self, msg: Dict[str, Any]) -> None:
        resp = self.process_message(msg)
        if resp is not None:
            _send(resp)


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity Dev Handoff MCP App Server")
    parser.add_argument("--plugin-root", default=str(PLUGIN_ROOT_DEFAULT))
    parser.add_argument("--data-dir", default=None)
    args, _ = parser.parse_known_args()

    plugin_root = Path(args.plugin_root).resolve()
    data_dir = (
        Path(args.data_dir).resolve()
        if args.data_dir
        else Path.home() / ".gemini" / "antigravity" / "plugin_data" / "antigravity-dev-helper"
    )
    server = DevHandoffServer(plugin_root, data_dir)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        server.handle_request(msg)


if __name__ == "__main__":
    main()
