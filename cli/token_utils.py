# -*- coding: utf-8 -*-
"""
Zero-dependency token estimation & path normalization utilities for antigravity-dev-helper.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Optional

_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")


def estimate_tokens(text: Optional[str]) -> int:
    """
    Conservative token estimator for mixed CJK + English/code text (stdlib only).
    - CJK characters: ~0.72 tokens/char (1 token per ~1.39 chars)
    - Non-CJK characters: ~0.27 tokens/char (1 token per ~3.7 chars)
    """
    if not text:
        return 0
    cjk_count = len(_CJK_RE.findall(text))
    other_count = len(text) - cjk_count
    est = int(math.ceil(cjk_count * 0.72 + other_count / 3.7))
    return max(1, est)


def truncate_to_token_budget(text: str, max_tokens: int, suffix: str = "\n... [truncated]") -> str:
    """Trim text cleanly by lines (or chars as fallback) to fit within `max_tokens`."""
    if not text or max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text

    suffix_toks = estimate_tokens(suffix)
    target = max(1, max_tokens - suffix_toks)

    lines = text.splitlines()
    kept = []
    used = 0
    for line in lines:
        lt = estimate_tokens(line + "\n")
        if used + lt > target:
            break
        kept.append(line)
        used += lt

    if kept:
        return "\n".join(kept).rstrip() + suffix

    # Single giant line fallback: binary search character cutoff
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= target:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + suffix


def normalize_rel_path(path_str: str, workspace_root: Optional[Path] = None) -> str:
    """Normalize a file or directory path to forward-slash workspace-relative POSIX form."""
    if not path_str:
        return ""
    raw = path_str.strip().strip("\"'")
    if not raw:
        return ""
    trailing_slash = raw.endswith("/") or raw.endswith("\\")

    # Convert to workspace-relative if absolute and inside workspace_root
    if workspace_root is not None:
        try:
            p = Path(raw)
            if p.is_absolute():
                rel = p.resolve().relative_to(workspace_root.resolve())
                raw = rel.as_posix()
        except Exception:
            pass

    norm = raw.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = re.sub(r"/{2,}", "/", norm)
    if trailing_slash and norm and not norm.endswith("/"):
        norm += "/"
    return norm


def ensure_git_exclude(workspace_root: Path, entry: str = ".handoff/") -> bool:
    """
    Idempotently add `entry` (default `.handoff/`) to `<git_dir>/info/exclude`
    so `.handoff/` never pollutes the target repository's `git status` or `.gitignore`.
    Handles both standard `.git/` directories and worktree/submodule `.git` files.
    """
    ws = Path(workspace_root).resolve()
    dot_git = ws / ".git"
    git_dir: Optional[Path] = None

    if dot_git.is_dir():
        git_dir = dot_git
    elif dot_git.is_file():
        try:
            txt = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if txt.lower().startswith("gitdir:"):
                raw_dir = txt.split(":", 1)[1].strip()
                cand = Path(raw_dir)
                git_dir = cand if cand.is_absolute() else (ws / cand).resolve()
        except Exception:
            return False

    if git_dir is None or not git_dir.is_dir():
        return False

    info_dir = git_dir / "info"
    exclude_path = info_dir / "exclude"
    try:
        info_dir.mkdir(parents=True, exist_ok=True)
        existing = exclude_path.read_text(encoding="utf-8", errors="replace") if exclude_path.is_file() else ""
        lines = [ln.strip() for ln in existing.splitlines()]
        normalized_target = entry.rstrip("/")
        if any(ln.rstrip("/") == normalized_target for ln in lines if ln and not ln.startswith("#")):
            return True
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        addition = f"{prefix}# antigravity-dev-helper local working memory\n{entry}\n"
        with open(exclude_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(addition)
        return True
    except Exception:
        return False


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text to disk using temp file + flush + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
