# -*- coding: utf-8 -*-
"""
Cross-project global pitfalls store (`PLUGIN_DATA/pitfalls.json`) and
New-Project Bootstrap Pack generator (`bootstrap`, `promote_pitfall`, `list_pitfalls`).

Design notes:
  - Orthogonal to `cli/pitfall_manager.py`:
      * `cli/pitfall_manager.py` manages per-project `.handoff/state.json` pitfalls
        with file-path matching and 4-round TTL auto-archiving.
      * `cli/pitfalls_store.py` manages user-level cross-project pitfalls in
        `PLUGIN_DATA/pitfalls.json` (via `env_profile.get_data_dir()`, overridable
        by `DEV_HANDOFF_DATA_DIR`), plus compact <= 12 KB project bootstrap packs.
  - Pure Python 3 standard library.
  - Atomic writes via `token_utils.atomic_write_text` (`tmp + flush + fsync + os.replace`).
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from . import env_probe, env_profile, token_utils

PITFALLS_FILENAME = "pitfalls.json"
MAX_BOOTSTRAP_BYTES = 12 * 1024  # 12 KB hard cap
DEFAULT_MAX_ITEMS = 15
VALID_SEVERITIES = ("critical", "high", "normal")
_SEVERITY_RANK: Dict[str, int] = {"critical": 3, "high": 2, "normal": 1}
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


SEED_ITEMS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "atomic-write",
        "tags": ["global"],
        "severity": "critical",
        "rule": "所有持久化 JSON/状态文件必须使用 tmp + flush + fsync + os.replace 原子写入。",
        "why": "防止进程异常中断导致状态文件损坏或半写入。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "zero-deps-scope-guard",
        "tags": ["global"],
        "severity": "high",
        "rule": "优先使用纯语言标准库，严禁擅自重构与当前需求无关的既有逻辑。",
        "why": "降低跨环境部署失败率并避免引入隐蔽回归。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "mcp-stdio-nonblock",
        "tags": ["antigravity-mcp", "python-stdlib"],
        "severity": "critical",
        "rule": "mcp_server.py 严禁在主线程同步阻塞等待长耗时网络或子进程 IO，必须走子进程/后台线程并配置强超时。",
        "why": "会卡死单线程 stdio 导致整个宿主工具链无响应。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "mcp-single-entry-cap",
        "tags": ["antigravity-mcp"],
        "severity": "high",
        "rule": "禁止向主对话暴露多余顶层 MCP 工具，面板内部工具设 visibility=['app']，单次返回载荷须设体积截断护栏。",
        "why": "防止常驻 Schema 膨胀及超大返回值撑爆上下文。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "mcp-tool-name-64-cap",
        "tags": ["antigravity-mcp"],
        "severity": "critical",
        "rule": "MCP 工具全名 mcp_<plugin>_<serverKey>_<tool> 总长度必须严格 <= 64 字符；mcp_config.json 的 server key 须使用 2~4 字母短名（如 tr / rp）。",
        "why": "超长工具名会被宿主静默置为 parameters: null 并禁用调用入口。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "plugin-skill-path-layout",
        "tags": ["antigravity-mcp"],
        "severity": "high",
        "rule": "Antigravity 插件技能文档必须置于 skills/<skill_name>/SKILL.md，严禁直接放在插件根目录。",
        "why": "根目录下的 SKILL.md 不会被宿主 GetAllPlugins 自动发现与注册。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "ui-syntax-check",
        "tags": ["mcp-app-ui"],
        "severity": "high",
        "rule": "侧边栏采用单文件零 CDN HTML 并通过 visibility=['app'] 通信，修改后必跑脚本校验标签闭合与 JS 语法。",
        "why": "防止 CSP 拦截外链或脚本语法错误导致前端白屏。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "llm-cache-prefix",
        "tags": ["llm-cache"],
        "severity": "high",
        "rule": "长对话或批处理任务冻结开局前缀以命中 KV Cache，禁止在正文与工具参数中双倍重复输出同一载荷。",
        "why": "前缀抖动会击穿缓存，双倍输出浪费上下文配额。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
    {
        "id": "python-stdlib-win-utf8",
        "tags": ["python-stdlib"],
        "severity": "high",
        "rule": "所有文件读写显式指定 encoding='utf-8'，urllib.request 必配显式超时，Windows 路径拼接使用 pathlib 并跳过空壳 python。",
        "why": "避免 Windows GBK 默认编码乱码、网络永久挂起与 WindowsApps 空壳报错。",
        "source_project": "antigravity-dev-helper",
        "added_at": "2026-12-15",
    },
)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_today_date() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def get_pitfalls_path(data_dir: Optional[Union[str, Path]] = None) -> Path:
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir).expanduser().resolve() / PITFALLS_FILENAME
    return env_profile.get_data_dir() / PITFALLS_FILENAME


def _resolve_store_path(
    pitfalls_path: Optional[Path] = None,
    data_dir: Optional[Union[str, Path]] = None,
) -> Path:
    if pitfalls_path is not None:
        return Path(pitfalls_path)
    return get_pitfalls_path(data_dir)


def normalize_tags(tags: Optional[Iterable[Any]]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in tags or []:
        if raw is None:
            continue
        for part in str(raw).split(","):
            t = part.strip().lower()
            if t and t not in seen:
                seen.add(t)
                out.append(t)
    return out


def default_store() -> Dict[str, Any]:
    return {
        "version": 1,
        "updated_at": _utc_now_iso(),
        "items": [dict(item, tags=list(item["tags"])) for item in SEED_ITEMS],
    }


def _sanitize_item(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip()
    rule = str(raw.get("rule") or "").strip()
    if not pid or not _ID_RE.match(pid) or not rule:
        return None
    tags = normalize_tags(raw.get("tags") if isinstance(raw.get("tags"), list) else [])
    if not tags:
        return None
    sev = str(raw.get("severity") or "normal").strip().lower()
    if sev not in VALID_SEVERITIES:
        sev = "normal"
    why = str(raw.get("why") or "").strip()
    source_project = str(raw.get("source_project") or "").strip()
    added_at = str(raw.get("added_at") or "").strip() or _utc_today_date()
    return {
        "id": pid,
        "tags": tags,
        "severity": sev,
        "rule": rule,
        "why": why,
        "source_project": source_project,
        "added_at": added_at,
    }


def save_store(store: Dict[str, Any], pitfalls_path: Optional[Path] = None) -> Path:
    path = Path(pitfalls_path) if pitfalls_path else get_pitfalls_path()
    clean_items: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for raw in store.get("items") or []:
        item = _sanitize_item(raw)
        if item and item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            clean_items.append(item)
    payload = {
        "version": 1,
        "updated_at": str(store.get("updated_at") or _utc_now_iso()),
        "items": clean_items,
    }
    token_utils.atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def _backup_corrupt_file(path: Path) -> Path:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.corrupt.{ts}")
    idx = 2
    while backup.exists():
        backup = path.with_name(f"{path.name}.corrupt.{ts}.{idx}")
        idx += 1
    try:
        os.replace(path, backup)
    except Exception:
        shutil.copyfile(path, backup)
    return backup


def load_store(pitfalls_path: Optional[Path] = None) -> Tuple[Dict[str, Any], List[str], bool]:
    """
    Load `PLUGIN_DATA/pitfalls.json`.
    - If missing: initialize with `SEED_ITEMS` and persist atomically.
    - If corrupted JSON or invalid root schema: back up to `pitfalls.json.corrupt.<timestamp>`,
      emit a clear warning, and recover cleanly with `SEED_ITEMS`.
    Returns: `(store_dict, warnings, initialized_new)`.
    """
    path = Path(pitfalls_path) if pitfalls_path else get_pitfalls_path()
    warnings: List[str] = []

    if not path.exists():
        seed = default_store()
        save_store(seed, path)
        return seed, warnings, True

    try:
        raw_text = path.read_text(encoding="utf-8")
        raw = json.loads(raw_text)
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            raise ValueError("pitfalls.json root must be a JSON object with an 'items' list")
    except Exception as exc:
        backup = _backup_corrupt_file(path)
        warnings.append(
            f"pitfalls.json was corrupted ({exc}); backed up to '{backup.name}' and fell back to default seed."
        )
        seed = default_store()
        save_store(seed, path)
        return seed, warnings, True

    items: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for entry in raw.get("items") or []:
        clean = _sanitize_item(entry)
        if clean and clean["id"] not in seen_ids:
            seen_ids.add(clean["id"])
            items.append(clean)

    store = {
        "version": int(raw.get("version", 1)) if isinstance(raw.get("version"), int) else 1,
        "updated_at": str(raw.get("updated_at") or _utc_now_iso()),
        "items": items,
    }
    return store, warnings, False


def _validate_pitfall_record(
    pitfall_id: Any,
    tags: Any,
    rule: Any,
    why: Any = "",
    severity: Any = "high",
    source_project: Any = "",
) -> Dict[str, Any]:
    pid = str(pitfall_id or "").strip()
    if not pid or not _ID_RE.match(pid):
        raise ValueError(
            "Invalid pitfall 'id': must be non-empty and contain only letters, digits, '-' or '_'."
        )

    clean_rule = str(rule or "").strip()
    if not clean_rule:
        raise ValueError("Pitfall 'rule' must be non-empty.")

    clean_tags = normalize_tags(tags if not isinstance(tags, str) else [tags])
    if not clean_tags:
        raise ValueError("Pitfall 'tags' must contain at least 1 non-empty tag.")

    sev = str(severity if severity is not None else "high").strip().lower() or "high"
    if sev not in VALID_SEVERITIES:
        raise ValueError(f"Invalid pitfall 'severity' ({sev}); expected one of {VALID_SEVERITIES}.")

    return {
        "id": pid,
        "tags": clean_tags,
        "severity": sev,
        "rule": clean_rule,
        "why": str(why or "").strip(),
        "source_project": str(source_project or "").strip(),
        "added_at": _utc_today_date(),
    }


def promote_pitfall(
    pitfall_id: str,
    tags: Iterable[Any],
    rule: str,
    why: str = "",
    severity: str = "high",
    source_project: str = "",
    pitfalls_path: Optional[Path] = None,
    data_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Create or update (upsert by `id`) a pitfall in global `PLUGIN_DATA/pitfalls.json`.
    """
    new_record = _validate_pitfall_record(
        pitfall_id=pitfall_id,
        tags=tags,
        rule=rule,
        why=why,
        severity=severity,
        source_project=source_project,
    )
    pid = new_record["id"]

    path = _resolve_store_path(pitfalls_path, data_dir)
    store, warnings, _ = load_store(path)
    items = list(store.get("items") or [])

    operation = "created"
    replaced = False
    for idx, existing in enumerate(items):
        if existing.get("id") == pid:
            items[idx] = new_record
            operation = "updated"
            replaced = True
            break
    if not replaced:
        items.append(new_record)

    store["items"] = items
    store["updated_at"] = _utc_now_iso()
    saved_path = save_store(store, path)

    return {
        "ok": True,
        "operation": operation,
        "id": pid,
        "total_pitfalls": len(items),
        "pitfalls_path": str(saved_path),
        "warnings": warnings,
    }


def promote_pitfalls_batch(
    entries: Any,
    *,
    default_source_project: str = "",
    pitfalls_path: Optional[Path] = None,
    data_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Batch upsert cross-project pitfalls into `PLUGIN_DATA/pitfalls.json` with a single
    atomic write (`save_store`). Invalid individual entries are skipped with warnings
    so valid entries still persist cleanly.
    """
    if not isinstance(entries, list):
        return {
            "ok": False,
            "attempted": 0,
            "succeeded": 0,
            "created": [],
            "updated": [],
            "warnings": ["promote_pitfalls must be a JSON array of pitfall objects."],
            "pitfalls_path": str(_resolve_store_path(pitfalls_path, data_dir)),
        }

    path = _resolve_store_path(pitfalls_path, data_dir)
    store, warnings, _ = load_store(path)
    items = list(store.get("items") or [])
    id_to_idx = {str(it.get("id") or ""): i for i, it in enumerate(items)}

    created: List[str] = []
    updated: List[str] = []
    attempted = len(entries)

    for idx, raw in enumerate(entries):
        if not isinstance(raw, dict):
            warnings.append(f"promote_pitfalls[{idx}]: entry must be a JSON object.")
            continue
        try:
            rec = _validate_pitfall_record(
                pitfall_id=raw.get("id"),
                tags=raw.get("tags"),
                rule=raw.get("rule"),
                why=raw.get("why") or "",
                severity=raw.get("severity") if raw.get("severity") is not None else "high",
                source_project=raw.get("source_project") or default_source_project,
            )
        except ValueError as exc:
            warnings.append(f"promote_pitfalls[{idx}]: {exc}")
            continue

        pid = rec["id"]
        if pid in id_to_idx:
            items[id_to_idx[pid]] = rec
            if pid not in created and pid not in updated:
                updated.append(pid)
        else:
            id_to_idx[pid] = len(items)
            items.append(rec)
            created.append(pid)

    succeeded = len(created) + len(updated)
    saved_path = path
    if succeeded > 0:
        store["items"] = items
        store["updated_at"] = _utc_now_iso()
        saved_path = save_store(store, path)

    return {
        "ok": True,
        "attempted": attempted,
        "succeeded": succeeded,
        "created": created,
        "updated": updated,
        "total_pitfalls": len(items),
        "pitfalls_path": str(saved_path),
        "warnings": warnings,
    }


def delete_pitfall(
    data_dir: Optional[Union[str, Path]] = None,
    pitfall_id: str = "",
    *,
    pitfalls_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Delete a pitfall by `id` from `PLUGIN_DATA/pitfalls.json` and persist atomically.
    """
    pid = str(pitfall_id or "").strip()
    if not pid:
        raise ValueError("Pitfall 'id' must be non-empty.")

    path = _resolve_store_path(pitfalls_path, data_dir)
    store, warnings, _ = load_store(path)
    items = list(store.get("items") or [])
    kept = [it for it in items if it.get("id") != pid]
    deleted = len(kept) < len(items)

    if deleted:
        store["items"] = kept
        store["updated_at"] = _utc_now_iso()
        path = save_store(store, path)

    return {
        "ok": True,
        "deleted": deleted,
        "id": pid,
        "total_pitfalls": len(kept),
        "pitfalls_path": str(path),
        "warnings": warnings,
    }


def list_pitfalls(
    tags: Optional[Iterable[Any]] = None,
    pitfalls_path: Optional[Path] = None,
    data_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    path = _resolve_store_path(pitfalls_path, data_dir)
    store, warnings, initialized = load_store(path)
    items = list(store.get("items") or [])
    req_tags = set(normalize_tags(tags if not isinstance(tags, str) else [tags]))

    avail_set: Set[str] = set()
    for it in items:
        avail_set.update(it.get("tags") or [])
    available_tags = sorted(avail_set, key=lambda t: (0 if t == "global" else 1, t))

    if req_tags:
        filtered = [it for it in items if set(it.get("tags") or []) & req_tags]
    else:
        filtered = items

    return {
        "ok": True,
        "initialized": initialized,
        "total_pitfalls": len(items),
        "matched_count": len(filtered),
        "available_tags": available_tags,
        "items": filtered,
        "pitfalls_path": str(path),
        "warnings": warnings,
    }


def _probe_environment_fingerprint(workspace: Optional[Union[str, Path]]) -> Dict[str, Any]:
    os_label = f"{platform.system()}-{platform.release()}"
    py_ver = platform.python_version()

    ws_path: Optional[Path] = None
    if workspace is not None and str(workspace).strip():
        cand = Path(str(workspace)).expanduser()
        if not cand.is_dir():
            raise ValueError(f"Workspace directory does not exist: {workspace}")
        ws_path = cand.resolve()

    if ws_path is not None:
        git_info = env_probe._probe_git(ws_path)
        is_git = bool(git_info.get("is_git_repo"))
        tech_stack = env_probe._probe_tech_stack(ws_path)
        rt = env_profile.probe_host_runtime(ws_path, is_git_repo=is_git)
        if is_git:
            branch = git_info.get("branch") or "(detached)"
            dirty_cnt = len(git_info.get("dirty_files") or [])
            git_summary = f"{branch} (dirty: {dirty_cnt})" if dirty_cnt else f"{branch} (clean)"
        else:
            git_summary = "(not a git repo)"
        ws_label = str(ws_path)
        stacks = ", ".join(tech_stack.get("stacks") or [])
    else:
        # No workspace provided: host OS & Python only, skip directory & Git probes
        rt = env_profile.probe_host_runtime(Path.cwd(), is_git_repo=False)
        ws_label = "(not provided)"
        git_summary = "(skipped: no workspace)"
        stacks = ""

    py_rt = rt.get("python") or {}
    py_exe = str(py_rt.get("executable") or sys.executable or "").strip()
    py_label = f"{py_ver} ({py_exe})"
    if py_rt.get("is_windowsapps_stub"):
        py_label += " [bare `python` is WindowsApps stub]"

    git_rt = rt.get("git") or {}
    proxy = str(git_rt.get("proxy") or "").strip()

    return {
        "os": os_label,
        "python": py_label,
        "workspace_path": ws_path,
        "workspace": ws_label,
        "git_branch": git_summary,
        "stacks": stacks,
        "proxy": proxy,
    }


def _format_pitfall_line(item: Dict[str, Any]) -> str:
    sev = str(item.get("severity") or "normal").upper()
    pid = str(item.get("id") or "?")
    rule = str(item.get("rule") or "").strip()
    why = str(item.get("why") or "").strip()
    if why:
        return f"- [{sev}] ({pid}) {rule} — {why}"
    return f"- [{sev}] ({pid}) {rule}"


def _render_bootstrap_markdown(
    fingerprint: Dict[str, Any],
    available_tags: List[str],
    req_tags: List[str],
    global_items: List[Dict[str, Any]],
    matched_items: List[Dict[str, Any]],
    omitted_count: int = 0,
    warnings: Optional[List[str]] = None,
    project_brief: str = "",
) -> str:
    lines: List[str] = ["## Project Bootstrap Pack", ""]

    if project_brief:
        lines.append(f"> 本次项目目标：{project_brief}")
        lines.append("")

    if warnings:
        for w in warnings:
            lines.append(f"> [WARNING] {w}")
        lines.append("")

    lines.append("### 1. Environment Fingerprint")
    lines.append(f"os: {fingerprint['os']}")
    lines.append(f"python: {fingerprint['python']}")
    lines.append(f"workspace: {fingerprint['workspace']}")
    lines.append(f"git_branch: {fingerprint['git_branch']}")
    if fingerprint.get("stacks"):
        lines.append(f"detected_stacks: {fingerprint['stacks']}")
    if fingerprint.get("proxy"):
        lines.append(f"proxy: {fingerprint['proxy']}")
    lines.append(f"available_tags: {', '.join(available_tags) if available_tags else 'global'}")
    lines.append("")

    lines.append("### 2. Global Red Lines")
    if global_items:
        for item in global_items:
            lines.append(_format_pitfall_line(item))
    else:
        lines.append("- (none)")
    lines.append("")

    tags_label = ", ".join(req_tags) if req_tags else "none"
    lines.append(f"### 3. Matched Pitfalls (tags: {tags_label})")
    if matched_items:
        for item in matched_items:
            lines.append(_format_pitfall_line(item))
    else:
        lines.append("- (no tag-specific pitfalls matched; pass `tags` to include stack rules)")

    if omitted_count > 0:
        lines.append("")
        lines.append(
            f"... ({omitted_count} lower-priority pitfall(s) omitted to stay within 12 KB cap)"
        )

    return "\n".join(lines).rstrip() + "\n"


def generate_bootstrap(
    tags: Optional[Iterable[Any]] = None,
    workspace: Optional[Union[str, Path]] = None,
    max_items: int = DEFAULT_MAX_ITEMS,
    write_file: bool = False,
    pitfalls_path: Optional[Path] = None,
    project_brief: str = "",
    data_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Assemble a compact (<= 12 KB) Project Bootstrap Pack combining live environment
    fingerprint + global red lines + tag-matched pitfalls.
    """
    path = _resolve_store_path(pitfalls_path, data_dir)
    store, warnings, initialized = load_store(path)
    all_items = list(store.get("items") or [])

    clean_brief = re.sub(r"\s+", " ", str(project_brief or "")).strip()
    fingerprint = _probe_environment_fingerprint(workspace)
    ws_path: Optional[Path] = fingerprint["workspace_path"]

    if write_file and ws_path is None:
        raise ValueError("write_file=True requires an explicit existing 'workspace' directory.")

    req_tags = normalize_tags(tags if not isinstance(tags, str) else [tags])
    req_tag_set = set(req_tags)

    avail_set: Set[str] = set()
    for it in all_items:
        avail_set.update(it.get("tags") or [])
    available_tags = sorted(avail_set, key=lambda t: (0 if t == "global" else 1, t))

    # Filter: always include `global`, plus any item intersecting `req_tags`
    matched: List[Tuple[int, Dict[str, Any]]] = []
    for idx, it in enumerate(all_items):
        it_tags = set(it.get("tags") or [])
        if "global" in it_tags or (req_tag_set and (it_tags & req_tag_set)):
            matched.append((idx, it))

    # Sort: `global` first -> severity (critical > high > normal) -> added_at desc -> original order
    matched.sort(
        key=lambda pair: (
            1 if "global" in (pair[1].get("tags") or []) else 0,
            _SEVERITY_RANK.get(str(pair[1].get("severity") or "normal"), 1),
            str(pair[1].get("added_at") or ""),
            -pair[0],
        ),
        reverse=True,
    )

    cap = max(0, int(max_items)) if max_items is not None else DEFAULT_MAX_ITEMS
    deduped: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for _, it in matched:
        pid = str(it.get("id") or "")
        if pid and pid not in seen_ids:
            seen_ids.add(pid)
            deduped.append(it)
            if len(deduped) >= cap:
                break

    global_items = [it for it in deduped if "global" in (it.get("tags") or [])]
    matched_items = [it for it in deduped if "global" not in (it.get("tags") or [])]

    omitted_count = max(0, len(matched) - len(deduped))
    markdown = _render_bootstrap_markdown(
        fingerprint=fingerprint,
        available_tags=available_tags,
        req_tags=req_tags,
        global_items=global_items,
        matched_items=matched_items,
        omitted_count=0,
        warnings=warnings,
        project_brief=clean_brief,
    )

    # Enforce strict <= 12 KB byte cap by dropping lowest-priority entries from tail
    byte_omitted = 0
    while len(markdown.encode("utf-8")) > MAX_BOOTSTRAP_BYTES and (matched_items or global_items):
        if matched_items:
            matched_items.pop()
        else:
            global_items.pop()
        byte_omitted += 1
        markdown = _render_bootstrap_markdown(
            fingerprint=fingerprint,
            available_tags=available_tags,
            req_tags=req_tags,
            global_items=global_items,
            matched_items=matched_items,
            omitted_count=byte_omitted,
            warnings=warnings,
            project_brief=clean_brief,
        )

    # Hard safety net if headers/warnings alone still exceed 12 KB
    encoded = markdown.encode("utf-8")
    if len(encoded) > MAX_BOOTSTRAP_BYTES:
        notice = "\n... [truncated to 12 KB]\n"
        budget = max(0, MAX_BOOTSTRAP_BYTES - len(notice.encode("utf-8")))
        clipped = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
        markdown = clipped + notice

    written_path: Optional[str] = None
    git_exclude_ok: Optional[bool] = None
    if write_file and ws_path is not None:
        out_path = ws_path / ".antigravity" / "bootstrap.md"
        token_utils.atomic_write_text(out_path, markdown)
        written_path = str(out_path)
        git_exclude_ok = token_utils.ensure_git_exclude(ws_path, ".antigravity/bootstrap.md")

    included_count = len(global_items) + len(matched_items)
    byte_size = len(markdown.encode("utf-8"))
    truncated = (omitted_count + byte_omitted) > 0
    result: Dict[str, Any] = {
        "ok": True,
        "initialized": initialized,
        "pitfalls_path": str(path),
        "available_tags": available_tags,
        "requested_tags": req_tags,
        "project_brief": clean_brief,
        "has_workspace": ws_path is not None,
        "workspace": str(ws_path) if ws_path is not None else "",
        "included_count": included_count,
        "matched_count": included_count,
        "omitted_count": omitted_count + byte_omitted,
        "byte_truncated": byte_omitted > 0,
        "truncated": truncated,
        "bytes_len": byte_size,
        "byte_size": byte_size,
        "warnings": warnings,
        "bootstrap_markdown": markdown,
        "text": markdown,
    }
    if written_path is not None:
        result["written_path"] = written_path
        result["git_exclude_ok"] = bool(git_exclude_ok)
    return result


def build_bootstrap_pack(
    tags: Optional[Iterable[Any]] = None,
    workspace: Optional[Union[str, Path]] = None,
    project_brief: str = "",
    max_items: int = DEFAULT_MAX_ITEMS,
    write_file: bool = False,
    pitfalls_path: Optional[Path] = None,
    data_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Public alias for `generate_bootstrap` exposing `project_brief` and UI-aligned keys."""
    return generate_bootstrap(
        tags=tags,
        workspace=workspace,
        max_items=max_items,
        write_file=write_file,
        pitfalls_path=pitfalls_path,
        project_brief=project_brief,
        data_dir=data_dir,
    )
