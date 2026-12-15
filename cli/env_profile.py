# -*- coding: utf-8 -*-
"""
Module F: User-level persistent host environment profile (`env_profile.json`)
and deterministic host runtime auto-detection.

Design goals:
  - Lives in plugin user data dir (`~/.gemini/antigravity/plugin_data/antigravity-dev-helper/env_profile.json`,
    overridable via `DEV_HANDOFF_DATA_DIR` for isolated testing) so it NEVER pollutes any repo.
  - General-purpose multi-environment entries (Python, Git, Java, C++, Node, Rust, Docker, Proxy, etc.)
    with `scope`: `"always"` (default, injected in every workspace) or `"stack:<tags>"` (auto-activated
    only when matching workspace tech stacks are detected).
  - Independent token budget (`DEFAULT_HOST_ENV_BUDGET = 500` tokens) completely isolated from the
    4,000-token core handoff budget (total <= 4,500 tokens).
  - Git identity precedence:
      1. Repo local `.git/config` (`git config --local`) — ALWAYS wins when set
      2. User profile `git_identity_default` (`env_profile.json`)
      3. Effective / global `git config`
  - Strict secret redaction on proxy URLs (`user:pass@` -> `***@`).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .token_utils import atomic_write_text, estimate_tokens, truncate_to_token_budget

DATA_DIR_ENV_VAR = "DEV_HANDOFF_DATA_DIR"
PROFILE_FILENAME = "env_profile.json"
DEFAULT_HOST_ENV_BUDGET = 500
MAX_ENTRIES = 24

_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+:[^/\s@]+@)")
_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Canonical aliases so `stack:cpp` matches `C/C++` / `CMake`, `stack:js` matches `Node/JS`, etc.
_STACK_ALIASES: Dict[str, Set[str]] = {
    "python": {"python", "py"},
    "java": {"java", "jvm", "maven", "gradle", "kotlin"},
    "cpp": {"cpp", "c++", "c/c++", "c", "cmake", "msvc", "mingw", "vcpkg", "meson"},
    "c": {"c", "c/c++", "cpp", "c++", "cmake"},
    "node": {"node", "node/js", "js", "javascript", "ts", "typescript", "npm", "pnpm", "yarn", "bun"},
    "ts": {"ts", "typescript", "node", "node/js"},
    "rust": {"rust", "cargo"},
    "go": {"go", "golang"},
    "docker": {"docker", "container"},
}


def redact_secrets(text: str) -> str:
    """Redact credentials embedded in URLs (e.g. http://user:pass@host -> http://***@host)."""
    if not text:
        return ""
    return _URL_CREDS_RE.sub(r"\1***@", str(text))


def get_data_dir() -> Path:
    override = os.environ.get(DATA_DIR_ENV_VAR, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".gemini" / "antigravity" / "plugin_data" / "antigravity-dev-helper").resolve()


def get_profile_path() -> Path:
    return get_data_dir() / PROFILE_FILENAME


def default_profile() -> Dict[str, Any]:
    return {
        "version": 1,
        "auto_detect": True,
        "git_identity_default": {
            "name": "",
            "email": "",
        },
        "entries": [],
    }


def _slugify_id(category: str, existing_ids: Set[str]) -> str:
    base = _SLUG_RE.sub("_", (category or "env").strip().lower()).strip("_")
    if not base:
        base = "item"
    if not base.startswith("env_"):
        base = f"env_{base}"
    if base not in existing_ids:
        return base
    idx = 2
    while f"{base}_{idx}" in existing_ids:
        idx += 1
    return f"{base}_{idx}"


def _normalize_scope(scope: str) -> str:
    raw = (scope or "always").strip().lower()
    if not raw or raw in ("always", "global", "all", "*"):
        return "always"
    if raw.startswith("stack:"):
        tags = [t.strip() for t in raw[6:].split(",") if t.strip()]
        return "stack:" + ",".join(tags) if tags else "always"
    # Bare stack list (e.g. "java" or "cpp,c") -> normalize to stack:<tags>
    tags = [t.strip() for t in raw.split(",") if t.strip()]
    return "stack:" + ",".join(tags) if tags else "always"


def _sanitize_entry(raw: Any, fallback_idx: int) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    val = str(raw.get("value") or "").strip()
    if not val:
        return None
    cat = str(raw.get("category") or "Env").strip() or "Env"
    eid = str(raw.get("id") or f"env_{fallback_idx:02d}").strip()
    if not eid:
        eid = f"env_{fallback_idx:02d}"
    scope = _normalize_scope(str(raw.get("scope") or "always"))
    pinned = bool(raw.get("pinned", False))
    enabled = bool(raw.get("enabled", True))
    try:
        updated_at = int(raw.get("updated_at", 0))
    except Exception:
        updated_at = 0
    return {
        "id": eid,
        "category": cat,
        "scope": scope,
        "pinned": pinned,
        "enabled": enabled,
        "value": redact_secrets(val),
        "updated_at": updated_at,
    }


def load_profile(profile_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load user-level `env_profile.json` defensively (never crashes on missing/corrupt/sandbox-denied file)."""
    path = Path(profile_path) if profile_path else get_profile_path()
    prof = default_profile()
    if not path.exists():
        return prof
    try:
        import json

        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return prof
    except Exception:
        return prof

    prof["version"] = int(raw.get("version", 1)) if isinstance(raw.get("version"), int) else 1
    prof["auto_detect"] = bool(raw.get("auto_detect", True))

    git_id = raw.get("git_identity_default")
    if isinstance(git_id, dict):
        prof["git_identity_default"] = {
            "name": str(git_id.get("name") or "").strip(),
            "email": str(git_id.get("email") or "").strip(),
        }

    entries: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    raw_entries = raw.get("entries")
    if isinstance(raw_entries, list):
        for idx, item in enumerate(raw_entries, start=1):
            clean = _sanitize_entry(item, idx)
            if clean and clean["id"] not in seen_ids:
                seen_ids.add(clean["id"])
                entries.append(clean)
                if len(entries) >= MAX_ENTRIES:
                    break
    prof["entries"] = entries
    return prof


def save_profile(profile: Dict[str, Any], profile_path: Optional[Path] = None) -> Path:
    import json

    path = Path(profile_path) if profile_path else get_profile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Re-sanitize before writing
    clean = default_profile()
    clean["version"] = 1
    clean["auto_detect"] = bool(profile.get("auto_detect", True))
    gid = profile.get("git_identity_default") or {}
    clean["git_identity_default"] = {
        "name": str(gid.get("name") or "").strip(),
        "email": str(gid.get("email") or "").strip(),
    }
    seen: Set[str] = set()
    entries: List[Dict[str, Any]] = []
    for idx, item in enumerate(profile.get("entries") or [], start=1):
        c = _sanitize_entry(item, idx)
        if c and c["id"] not in seen:
            seen.add(c["id"])
            entries.append(c)
            if len(entries) >= MAX_ENTRIES:
                break
    clean["entries"] = entries
    atomic_write_text(path, json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
    return path


def upsert_entry(
    profile: Dict[str, Any],
    category: str,
    value: str,
    entry_id: Optional[str] = None,
    scope: str = "always",
    pinned: Optional[bool] = None,
    enabled: Optional[bool] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
    """Create or update an entry by `entry_id` (or auto-slugged from `category`)."""
    val = redact_secrets((value or "").strip())
    if not val:
        raise ValueError("Environment entry value cannot be empty")
    cat = (category or "Env").strip() or "Env"
    norm_scope = _normalize_scope(scope)
    entries = list(profile.get("entries") or [])
    existing_ids = {str(e.get("id") or "") for e in entries}

    target_id = (entry_id or "").strip()
    if not target_id:
        # Check if an entry with matching slug already exists; otherwise create slug
        slug = _SLUG_RE.sub("_", cat.lower()).strip("_") or "item"
        cand = slug if slug.startswith("env_") else f"env_{slug}"
        target_id = cand

    now_ts = int(time.time())
    for idx, e in enumerate(entries):
        if e.get("id") == target_id:
            updated = dict(e)
            updated["category"] = cat
            updated["value"] = val
            updated["scope"] = norm_scope
            if pinned is not None:
                updated["pinned"] = bool(pinned)
            if enabled is not None:
                updated["enabled"] = bool(enabled)
            updated["updated_at"] = now_ts
            entries[idx] = updated
            new_prof = dict(profile)
            new_prof["entries"] = entries
            return new_prof, updated, "updated"

    if len(entries) >= MAX_ENTRIES:
        raise ValueError(f"Maximum host environment entries ({MAX_ENTRIES}) reached; remove or merge an existing entry first.")

    if target_id in existing_ids:
        target_id = _slugify_id(cat, existing_ids)

    new_entry = {
        "id": target_id,
        "category": cat,
        "scope": norm_scope,
        "pinned": bool(pinned) if pinned is not None else (norm_scope == "always"),
        "enabled": bool(enabled) if enabled is not None else True,
        "value": val,
        "updated_at": now_ts,
    }
    entries.append(new_entry)
    new_prof = dict(profile)
    new_prof["entries"] = entries
    return new_prof, new_entry, "added"


def remove_entry(profile: Dict[str, Any], entry_id: str) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    entries = list(profile.get("entries") or [])
    removed = None
    kept: List[Dict[str, Any]] = []
    for e in entries:
        if e.get("id") == entry_id:
            removed = e
        else:
            kept.append(e)
    new_prof = dict(profile)
    new_prof["entries"] = kept
    return new_prof, removed


def set_entry_flag(
    profile: Dict[str, Any],
    entry_id: str,
    *,
    enabled: Optional[bool] = None,
    pinned: Optional[bool] = None,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    entries = list(profile.get("entries") or [])
    target = None
    for idx, e in enumerate(entries):
        if e.get("id") == entry_id:
            updated = dict(e)
            if enabled is not None:
                updated["enabled"] = bool(enabled)
            if pinned is not None:
                updated["pinned"] = bool(pinned)
            updated["updated_at"] = int(time.time())
            entries[idx] = updated
            target = updated
            break
    new_prof = dict(profile)
    new_prof["entries"] = entries
    return new_prof, target


# ---------------------------------------------------------------------------
# Deterministic Host Runtime Auto-Detection
# ---------------------------------------------------------------------------

def _run_git_cfg(workspace: Path, args: Sequence[str], timeout: float = 3.0) -> Tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        return False, proc.stderr.strip()
    except Exception as exc:
        return False, str(exc)


def _detect_windows_system_proxy() -> str:
    """Read Windows HKCU Internet Settings proxy if enabled (read-only, stdlib winreg)."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg  # type: ignore

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            server_str = str(server or "").strip()
            if not server_str:
                return ""
            # Handle per-protocol strings like "http=127.0.0.1:7897;https=127.0.0.1:7897"
            if "=" in server_str:
                parts = dict(
                    p.split("=", 1) for p in server_str.split(";") if "=" in p
                )
                chosen = (parts.get("https") or parts.get("http") or next(iter(parts.values()), "")).strip()
            else:
                chosen = server_str
            if chosen and "://" not in chosen:
                chosen = f"http://{chosen}"
            return redact_secrets(chosen)
    except Exception:
        return ""


def probe_host_runtime(workspace: Path, is_git_repo: bool = True) -> Dict[str, Any]:
    """
    Deterministically probe current host runtime facts (Python executable,
    WindowsApps stub warning, Git local/effective identity, proxy, credential helper).
    """
    ws = Path(workspace).resolve()
    bare_py = shutil.which("python") or ""
    py_stub = "windowsapps" in bare_py.lower()
    py_exe = sys.executable or ""

    git_local_name = ""
    git_local_email = ""
    git_eff_name = ""
    git_eff_email = ""
    git_proxy = ""
    proxy_source = ""
    cred_helper = ""

    if is_git_repo and ws.is_dir():
        ok, v = _run_git_cfg(ws, ["config", "--local", "--get", "user.name"])
        if ok:
            git_local_name = v
        ok, v = _run_git_cfg(ws, ["config", "--local", "--get", "user.email"])
        if ok:
            git_local_email = v
        ok, v = _run_git_cfg(ws, ["config", "--get", "user.name"])
        if ok:
            git_eff_name = v
        ok, v = _run_git_cfg(ws, ["config", "--get", "user.email"])
        if ok:
            git_eff_email = v
        ok, v = _run_git_cfg(ws, ["config", "--get", "https.proxy"])
        if ok and v:
            git_proxy = redact_secrets(v)
            proxy_source = "git_config"
        else:
            ok, v = _run_git_cfg(ws, ["config", "--get", "http.proxy"])
            if ok and v:
                git_proxy = redact_secrets(v)
                proxy_source = "git_config"
        ok, v = _run_git_cfg(ws, ["config", "--get", "credential.helper"])
        if ok and v:
            cred_helper = v

    if not git_proxy:
        for env_k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            ev = os.environ.get(env_k, "").strip()
            if ev:
                git_proxy = redact_secrets(ev)
                proxy_source = f"env:{env_k}"
                break

    if not git_proxy:
        win_proxy = _detect_windows_system_proxy()
        if win_proxy:
            git_proxy = win_proxy
            proxy_source = "windows_system"

    return {
        "python": {
            "executable": py_exe,
            "bare_python": bare_py,
            "is_windowsapps_stub": py_stub,
        },
        "git": {
            "identity_local": {"name": git_local_name, "email": git_local_email},
            "identity_effective": {"name": git_eff_name, "email": git_eff_email},
            "proxy": git_proxy,
            "proxy_source": proxy_source,
            "credential_helper": cred_helper,
        },
    }


def _extract_workspace_stack_tokens(tech_stack: Optional[Dict[str, Any]]) -> Set[str]:
    tokens: Set[str] = set()
    if not isinstance(tech_stack, dict):
        return tokens
    raw_items: List[str] = []
    for key in ("stacks", "package_managers", "markers"):
        vals = tech_stack.get(key)
        if isinstance(vals, list):
            raw_items.extend(str(v) for v in vals)
    for item in raw_items:
        low = item.strip().lower()
        if not low:
            continue
        tokens.add(low)
        for tok in re.split(r"[\s/,()\-]+", low):
            if tok:
                tokens.add(tok)
    # Expand canonical aliases
    expanded = set(tokens)
    for canon, aliases in _STACK_ALIASES.items():
        if tokens & aliases:
            expanded.add(canon)
            expanded.update(aliases)
    return expanded


def _entry_matches_workspace(entry: Dict[str, Any], stack_tokens: Set[str]) -> bool:
    if not entry.get("enabled", True):
        return False
    scope = _normalize_scope(str(entry.get("scope") or "always"))
    if scope == "always":
        return True
    if scope.startswith("stack:"):
        wanted = [t.strip().lower() for t in scope[6:].split(",") if t.strip()]
        for w in wanted:
            aliases = _STACK_ALIASES.get(w, {w})
            if stack_tokens & aliases:
                return True
        return False
    return True


def _format_identity(name: str, email: str) -> str:
    n = (name or "").strip()
    e = (email or "").strip()
    if n and e:
        return f"{n} <{e}>"
    if n:
        return n
    if e:
        return f"<{e}>"
    return ""


def _format_git_c_flags(name: str, email: str) -> str:
    """Build copy-pasteable `git -c user.name=... -c user.email=...` flags."""
    parts: List[str] = []
    n = (name or "").strip()
    e = (email or "").strip()

    def _fmt_val(val: str) -> str:
        if any(ch.isspace() or ch in "\"'" for ch in val):
            escaped = val.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'
        return val

    if n:
        parts.append(f"-c user.name={_fmt_val(n)}")
    if e:
        parts.append(f"-c user.email={_fmt_val(e)}")
    return " ".join(parts)


def resolve_git_identity(
    runtime_git: Dict[str, Any],
    profile: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Resolve effective Git commit identity with strict precedence:
      1. Repo local `.git/config` (`git config --local`)
      2. User `env_profile.json` `git_identity_default`
      3. Global / effective `git config`

    Also reports `gitconfig_active` indicating whether Git's own effective config
    (`.git/config` or `~/.gitconfig`) already resolves to this exact complete identity.
    """
    loc = runtime_git.get("identity_local") or {}
    eff = runtime_git.get("identity_effective") or {}
    prof_def = profile.get("git_identity_default") or {}

    loc_name = str(loc.get("name") or "").strip()
    loc_email = str(loc.get("email") or "").strip()
    prof_name = str(prof_def.get("name") or "").strip()
    prof_email = str(prof_def.get("email") or "").strip()
    eff_name = str(eff.get("name") or "").strip()
    eff_email = str(eff.get("email") or "").strip()

    def _is_gitconfig_active(target_name: str, target_email: str) -> bool:
        if not (eff_name and eff_email):
            return False
        if target_name and eff_name != target_name:
            return False
        if target_email and eff_email != target_email:
            return False
        return True

    if loc_name or loc_email:
        name = loc_name or prof_name or eff_name
        email = loc_email or prof_email or eff_email
        return {
            "source": "repo_local",
            "name": name,
            "email": email,
            "display": _format_identity(name, email),
            "gitconfig_active": _is_gitconfig_active(name, email),
        }

    if prof_name or prof_email:
        name = prof_name or eff_name
        email = prof_email or eff_email
        return {
            "source": "profile_default",
            "name": name,
            "email": email,
            "display": _format_identity(name, email),
            "gitconfig_active": _is_gitconfig_active(name, email),
        }

    if eff_name or eff_email:
        return {
            "source": "git_global",
            "name": eff_name,
            "email": eff_email,
            "display": _format_identity(eff_name, eff_email),
            "gitconfig_active": _is_gitconfig_active(eff_name, eff_email),
        }

    return {"source": "unset", "name": "", "email": "", "display": "", "gitconfig_active": False}


def resolve_host_env(
    workspace: Path,
    tech_stack: Optional[Dict[str, Any]] = None,
    is_git_repo: bool = True,
    profile: Optional[Dict[str, Any]] = None,
    runtime: Optional[Dict[str, Any]] = None,
    profile_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Merge user `env_profile.json` + live `probe_host_runtime()` into active host env items
    ready for Section 1 rendering under the independent 500-token budget.
    """
    prof = profile if profile is not None else load_profile(profile_path=profile_path)
    rt = runtime if runtime is not None else probe_host_runtime(workspace, is_git_repo=is_git_repo)
    stack_tokens = _extract_workspace_stack_tokens(tech_stack)

    active_items: List[Dict[str, Any]] = []
    sleeping_count = 0
    covered_categories: Set[str] = set()

    # 1. Git Identity (always resolved by strict Repo-Local > Profile-Default > Git-Global precedence)
    git_id = resolve_git_identity(rt.get("git") or {}, prof)
    if is_git_repo and git_id["display"]:
        gitconfig_active = bool(git_id.get("gitconfig_active", False))
        c_flags = _format_git_c_flags(git_id.get("name", ""), git_id.get("email", ""))
        if git_id["source"] == "repo_local":
            label = "Git 身份（项目局部优先）"
            if gitconfig_active:
                note = f"`{git_id['display']}`（已写入当前仓库 `.git/config` 生效，直接 `git commit` 即可，无需重复传参）"
            else:
                note = f"`{git_id['display']}`（仓库 `.git/config` 未完整生效，执行 git commit 时必须显式带 `{c_flags}`）"
        elif git_id["source"] == "profile_default":
            label = "Git 身份（本机默认）"
            if gitconfig_active:
                note = f"`{git_id['display']}`（已在本机/仓库 gitconfig 中生效，直接 `git commit` 即可，无需重复传参）"
            else:
                note = f"`{git_id['display']}`（仅存于插件常驻配置，尚未写入本机/仓库 gitconfig，执行 git commit 时必须显式带 `{c_flags}`）"
        else:
            label = "Git 身份（Git 全局）"
            if gitconfig_active:
                note = f"`{git_id['display']}`（已在全局 `~/.gitconfig` 生效，直接 `git commit` 即可，无需重复传参）"
            else:
                note = f"`{git_id['display']}`（全局 `~/.gitconfig` 未完整生效，执行 git commit 时必须显式带 `{c_flags}`）"
        active_items.append({
            "id": "__git_identity__",
            "category": label,
            "value": note,
            "scope": "always",
            "pinned": True,
            "priority": 100,
            "origin": git_id["source"],
        })

    # 2. User-configured entries from env_profile.json
    for e in prof.get("entries") or []:
        if not e.get("enabled", True):
            continue
        if _entry_matches_workspace(e, stack_tokens):
            scope = _normalize_scope(str(e.get("scope") or "always"))
            prio = 80 if e.get("pinned") else (60 if scope == "always" else 40)
            active_items.append({
                "id": e["id"],
                "category": e["category"],
                "value": redact_secrets(e["value"]),
                "scope": scope,
                "pinned": bool(e.get("pinned")),
                "priority": prio,
                "origin": "profile",
            })
            cat_low = e["category"].strip().lower()
            covered_categories.add(cat_low)
            if "python" in cat_low:
                covered_categories.add("python")
            if "git" in cat_low:
                covered_categories.add("git")
        else:
            sleeping_count += 1

    # 3. Auto-detected runtime fallbacks (only when user profile did not already cover that category)
    if prof.get("auto_detect", True):
        py_rt = rt.get("python") or {}
        py_exe = str(py_rt.get("executable") or "").strip()
        if "python" not in covered_categories and py_exe and (
            py_rt.get("is_windowsapps_stub") or "python" in stack_tokens
        ):
            stub_hint = "（系统裸 `python` 指向 WindowsApps 空壳，勿直接调用）" if py_rt.get("is_windowsapps_stub") else ""
            active_items.append({
                "id": "__auto_python__",
                "category": "Python (自动探测)",
                "value": f"`{py_exe}`{stub_hint}",
                "scope": "always",
                "pinned": False,
                "priority": 20,
                "origin": "auto_detect",
            })

        git_rt = rt.get("git") or {}
        proxy = str(git_rt.get("proxy") or "").strip()
        cred = str(git_rt.get("credential_helper") or "").strip()
        if is_git_repo and "git" not in covered_categories and (proxy or "manager" in cred.lower()):
            parts: List[str] = []
            if proxy:
                parts.append(f"代理 `{proxy}`（来源: {git_rt.get('proxy_source') or 'auto'}；后台推送建议带 `-c http.proxy={proxy}`）")
            if "manager" in cred.lower():
                parts.append("凭证助手 GCM（非交互推送建议设 `GCM_INTERACTIVE=never` 避免卡死）")
            if parts:
                active_items.append({
                    "id": "__auto_git_push__",
                    "category": "Git 推送 (自动探测)",
                    "value": "；".join(parts),
                    "scope": "always",
                    "pinned": False,
                    "priority": 20,
                    "origin": "auto_detect",
                })

    # Stable sort by priority descending while preserving insertion order within same priority
    active_items.sort(key=lambda x: int(x.get("priority", 0)), reverse=True)

    return {
        "profile_path": str(profile_path or get_profile_path()),
        "git_identity": git_id,
        "active_items": active_items,
        "sleeping_count": sleeping_count,
        "runtime": rt,
    }


def render_host_env_markdown(
    resolved: Optional[Dict[str, Any]],
    max_tokens: int = DEFAULT_HOST_ENV_BUDGET,
) -> Dict[str, Any]:
    """
    Render the Host Env sub-block strictly within `max_tokens` (default 500 tokens).
    Returns empty markdown when no active items exist so callers incur 0 token overhead.
    """
    if not isinstance(resolved, dict) or max_tokens <= 0:
        return {"markdown": "", "tokens_est": 0, "included_count": 0, "omitted_count": 0, "trimmed": False}

    items = list(resolved.get("active_items") or [])
    if not items:
        return {"markdown": "", "tokens_est": 0, "included_count": 0, "omitted_count": 0, "trimmed": False}

    header = "### 本机常驻环境（跨项目，独立预算 ≤ 500 tok）"
    lines: List[str] = [header]
    included = 0
    omitted = 0
    trimmed = False

    # Leave a tiny 10-token safety cushion for omission footer / join newlines
    effective_cap = max(32, max_tokens - 6)

    for idx, item in enumerate(items):
        cat = str(item.get("category") or "Env").strip()
        val = redact_secrets(str(item.get("value") or "").strip())
        if not val:
            continue
        scope = str(item.get("scope") or "always")
        scope_tag = f" `[{scope}]`" if scope.startswith("stack:") else ""
        line = f"- **{cat}**{scope_tag}: {val}"
        cand = "\n".join(lines + [line])
        if estimate_tokens(cand) <= effective_cap:
            lines.append(line)
            included += 1
        elif included == 0:
            # Always include at least the highest-priority item truncated cleanly
            rem_tok = max(24, effective_cap - estimate_tokens(header) - 8)
            clipped = truncate_to_token_budget(line, rem_tok, suffix="...")
            lines.append(clipped)
            included += 1
            omitted = len(items) - (idx + 1)
            trimmed = True
            break
        else:
            omitted = len(items) - idx
            trimmed = True
            break

    if omitted > 0:
        footer = f"- *(其余 {omitted} 条本机环境因 {max_tokens} token 独立上限已折叠)*"
        if estimate_tokens("\n".join(lines + [footer])) <= max_tokens:
            lines.append(footer)

    md = "\n".join(lines)
    # Absolute safety net: never exceed max_tokens
    if estimate_tokens(md) > max_tokens:
        md = truncate_to_token_budget(md, max_tokens, suffix="...")
        trimmed = True

    return {
        "markdown": md,
        "tokens_est": estimate_tokens(md),
        "included_count": included,
        "omitted_count": omitted,
        "trimmed": trimmed,
    }


def set_repo_git_identity(
    workspace: Path,
    name: Optional[str] = None,
    email: Optional[str] = None,
) -> Dict[str, Any]:
    """Set repo-local `.git/config` user.name and/or user.email (takes precedence over profile default)."""
    ws = Path(workspace).resolve()
    ok_repo, inside = _run_git_cfg(ws, ["rev-parse", "--is-inside-work-tree"])
    if not ok_repo or inside.lower() != "true":
        return {"ok": False, "error": f"Not a Git repository: {ws}"}

    changed: Dict[str, str] = {}
    if name is not None and name.strip():
        ok, err = _run_git_cfg(ws, ["config", "--local", "user.name", name.strip()])
        if not ok:
            return {"ok": False, "error": f"Failed to set local user.name: {err}"}
        changed["name"] = name.strip()
    if email is not None and email.strip():
        ok, err = _run_git_cfg(ws, ["config", "--local", "user.email", email.strip()])
        if not ok:
            return {"ok": False, "error": f"Failed to set local user.email: {err}"}
        changed["email"] = email.strip()

    if not changed:
        return {"ok": False, "error": "Provide at least --name or --email"}

    rt = probe_host_runtime(ws, is_git_repo=True)
    resolved = resolve_git_identity(rt["git"], load_profile())
    return {"ok": True, "workspace": str(ws), "updated": changed, "effective_identity": resolved}


def reset_repo_git_identity(workspace: Path) -> Dict[str, Any]:
    """Unset repo-local `.git/config` user.name / user.email so the repo falls back to profile default."""
    ws = Path(workspace).resolve()
    ok_repo, inside = _run_git_cfg(ws, ["rev-parse", "--is-inside-work-tree"])
    if not ok_repo or inside.lower() != "true":
        return {"ok": False, "error": f"Not a Git repository: {ws}"}

    unset_keys: List[str] = []
    for key in ("user.name", "user.email"):
        ok, _ = _run_git_cfg(ws, ["config", "--local", "--get", key])
        if ok:
            _run_git_cfg(ws, ["config", "--local", "--unset-all", key])
            unset_keys.append(key)

    rt = probe_host_runtime(ws, is_git_repo=True)
    resolved = resolve_git_identity(rt["git"], load_profile())
    return {"ok": True, "workspace": str(ws), "unset": unset_keys, "effective_identity": resolved}
